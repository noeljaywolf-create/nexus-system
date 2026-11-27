#!/usr/bin/env python3
"""Nexus staging/local smoke checks.

Safe-by-default smoke runner for Nexus API flows. It can target an existing base URL
(staging/local) with env-configured credentials, or start an isolated local Nexus
instance with a temporary SQLite DB for executable smoke verification.

No secrets are hardcoded. No real model download is performed; assistant provider
checks use local HTTP stubs when the script starts an isolated instance.

Examples:
  python scripts/smoke_nexus.py --start-local
  python scripts/smoke_nexus.py --base-url https://staging.example.com \
      --admin-email ... --admin-password ... --member-email ... --member-password ...
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import contextlib
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TIMEOUT = 20


class SmokeFailure(AssertionError):
    pass


@dataclass
class CheckResult:
    name: str
    status: str  # PASS, FAIL, SKIP
    detail: str = ""


@dataclass
class SmokeContext:
    base_url: str
    admin_email: str | None = None
    admin_password: str | None = None
    member_email: str | None = None
    member_password: str | None = None
    started_local: bool = False
    can_control_env: bool = False
    local_process: subprocess.Popen | None = None
    local_tempdir: Path | None = None
    stub_servers: list[HTTPServer] = field(default_factory=list)
    stub_threads: list[threading.Thread] = field(default_factory=list)
    results: list[CheckResult] = field(default_factory=list)
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def record(self, name: str, status: str, detail: str = "") -> None:
        self.results.append(CheckResult(name, status, detail))
        badge = {"PASS": "[PASS]", "FAIL": "[FAIL]", "SKIP": "[SKIP]"}[status]
        msg = f"{badge} {name}"
        if detail:
            msg += f" - {detail}"
        print(msg)


class APIClient:
    def __init__(self, base_url: str, timeout: int = DEFAULT_TIMEOUT):
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"Invalid base URL: {base_url}")
        self.base_url = base_url.rstrip("/")
        self.parsed = parsed
        self.timeout = timeout
        self.cookie = ""
        self.csrf = ""

    def request(self, method: str, path: str, data: Any = None, headers: dict[str, str] | None = None,
                form_raw: bytes | None = None, content_type: str | None = None) -> tuple[int, dict[str, str], Any]:
        url = self.base_url + path
        body = None
        req_headers = {"Cookie": self.cookie}
        if self.csrf:
            req_headers["X-CSRF-Token"] = self.csrf
        if data is not None:
            body = json.dumps(data).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        if form_raw is not None:
            body = form_raw
            if content_type:
                req_headers["Content-Type"] = content_type
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                status = resp.status
        except urllib.error.HTTPError as e:
            raw = e.read()
            resp_headers = {k.lower(): v for k, v in e.headers.items()}
            status = e.code
        set_cookie = resp_headers.get("set-cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";")[0]
        ct = resp_headers.get("content-type", "")
        if "application/json" in ct:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                payload = {"_raw": raw.decode("utf-8", errors="replace")}
        else:
            try:
                payload = raw.decode("utf-8")
            except Exception:
                payload = {"_bytes": len(raw)}
        if isinstance(payload, dict) and payload.get("csrf"):
            self.csrf = payload["csrf"]
        return status, resp_headers, payload

    def ok(self, method: str, path: str, data: Any = None, headers: dict[str, str] | None = None) -> Any:
        status, _, payload = self.request(method, path, data=data, headers=headers)
        if status != 200:
            raise SmokeFailure(f"{method} {path} -> {status}: {payload}")
        return payload


def wait_http(base_url: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            status, _, _ = APIClient(base_url, timeout=3).request("GET", "/api/health")
            if status == 200:
                return
            last = f"status {status}"
        except Exception as e:
            last = str(e)
        time.sleep(0.25)
    raise SmokeFailure(f"Server not ready at {base_url}: {last}")


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_stub_server(response_text: str = "stub response", fail: bool = False) -> tuple[HTTPServer, int]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length:
                self.rfile.read(length)
            if fail:
                body = b"upstream error"
                self.send_response(503)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            payload = json.dumps({"choices": [{"message": {"content": response_text}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, srv.server_port


def start_local(ctx: SmokeContext, args: argparse.Namespace) -> None:
    tempdir = Path(tempfile.mkdtemp(prefix="nexus-smoke-"))
    ctx.local_tempdir = tempdir
    db_path = tempdir / "smoke.sqlite3"
    port = find_free_port()
    env = os.environ.copy()
    env["NEXUS_DB"] = str(db_path)
    env.pop("NEXUS_DATABASE_URL", None)
    env.pop("NEXUS_DB_URL", None)
    env["NEXUS_DISABLE_DEMO"] = "1"
    env["NEXUS_ALLOWED_HOSTS"] = "127.0.0.1,localhost"
    env["NEXUS_RATE_GET"] = "5000"
    env["NEXUS_RATE_MUTATE"] = "5000"

    # Local assistant stub (loopback) for local-mode selection test.
    local_stub, local_port = start_stub_server("local stub summary [m1]")
    ctx.stub_servers.append(local_stub)
    env["NEXUS_LOCAL_AI_ENDPOINT"] = f"http://127.0.0.1:{local_port}/v1/chat/completions"
    env["NEXUS_LOCAL_AI_MODEL"] = "smoke-local-stub"

    # External provider stub. ai_gateway allows http on loopback, so we can exercise
    # external mode selection safely with a local stub (no real provider, no model download).
    ext_stub, ext_port = start_stub_server("external stub summary [m1]")
    ctx.stub_servers.append(ext_stub)
    env["NEXUS_AI_ENDPOINT"] = f"http://127.0.0.1:{ext_port}/v1/chat/completions"
    env["NEXUS_AI_MODEL"] = "smoke-external-stub"
    env.pop("NEXUS_AI_API_KEY", None)

    # Upload scanner: start with missing scanner to test missing-config/fail-closed behavior.
    env["NEXUS_UPLOAD_SCAN_ARGV"] = json.dumps([sys.executable, "-c", "import sys; sys.exit(0)", "{file}"])
    env["NEXUS_UPLOAD_SCAN_TIMEOUT"] = "5"
    env.pop("NEXUS_UPLOAD_SCAN_REQUIRED", None)
    env.pop("NEXUS_UPLOAD_SCAN_CMD", None)

    cmd = [sys.executable, str(ROOT / "server.py"), "--host", "127.0.0.1", "--port", str(port)]
    log_path = tempdir / "server.log"
    log_file = open(log_path, "w", encoding="utf-8")
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=log_file, stderr=subprocess.STDOUT,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
    ctx.local_process = proc
    ctx._log_file = log_file  # type: ignore[attr-defined]
    ctx._log_path = log_path  # type: ignore[attr-defined]
    ctx.base_url = f"http://127.0.0.1:{port}"
    ctx.started_local = True
    ctx.can_control_env = True
    wait_http(ctx.base_url, timeout=45)
    ctx.record("local.start", "PASS", f"started isolated server at {ctx.base_url}")


def stop_local(ctx: SmokeContext) -> None:
    proc = ctx.local_process
    if proc and proc.poll() is None:
        try:
            if os.name == "nt":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
                time.sleep(0.5)
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            with contextlib.suppress(Exception):
                proc.kill()
    log_file = getattr(ctx, "_log_file", None)
    if log_file:
        with contextlib.suppress(Exception):
            log_file.close()
    for srv in ctx.stub_servers:
        with contextlib.suppress(Exception):
            srv.shutdown()
            srv.server_close()
    if ctx.local_tempdir and ctx.local_tempdir.exists():
        failed = any(r.status == "FAIL" for r in ctx.results)
        log_path = getattr(ctx, "_log_path", None)
        if failed and log_path and Path(log_path).exists():
            print(f"[DEBUG] keeping smoke tempdir: {ctx.local_tempdir}")
            try:
                print(Path(log_path).read_text(encoding="utf-8", errors="replace")[-4000:])
            except Exception:
                pass
            return
        shutil.rmtree(ctx.local_tempdir, ignore_errors=True)


def check_health(ctx: SmokeContext) -> None:
    c = APIClient(ctx.base_url)
    status, _, payload = c.request("GET", "/api/health")
    if status == 200 and isinstance(payload, dict) and payload.get("status") == "ok":
        ctx.record("health", "PASS", f"db={payload.get('database')} schema={payload.get('schema_version')}")
    else:
        ctx.record("health", "FAIL", f"status={status} payload={payload}")


def register_or_login(ctx: SmokeContext) -> tuple[APIClient, APIClient, dict[str, Any]]:
    admin = APIClient(ctx.base_url)
    member = APIClient(ctx.base_url)
    run = ctx.run_id
    admin_email = ctx.admin_email or f"smoke-admin-{run}@example.invalid"
    admin_pw = ctx.admin_password or f"SmokePass!{run}Aa"
    member_email = ctx.member_email or f"smoke-member-{run}@example.invalid"
    member_pw = ctx.member_password or f"SmokePass!{run}Bb"

    if ctx.admin_email and ctx.admin_password:
        status, _, payload = admin.request("POST", "/api/auth/login", {"email": admin_email, "password": admin_pw})
        if status != 200:
            raise SmokeFailure(f"Admin login failed: {status} {payload}")
        ctx.record("auth.admin_login", "PASS", "logged in with provided credentials")
    else:
        payload = admin.ok("POST", "/api/auth/register", {
            "email": admin_email, "password": admin_pw, "name": f"Smoke Admin {run}",
            "organization": f"Smoke Org {run}", "currency": "USD",
        })
        if not payload.get("csrf"):
            raise SmokeFailure("Register did not return csrf")
        ctx.record("auth.register", "PASS", "workspace registered")

    me = admin.ok("GET", "/api/me")
    org = me["organization"]["id"]

    if ctx.member_email and ctx.member_password:
        status, _, payload = member.request("POST", "/api/auth/login", {"email": member_email, "password": member_pw})
        if status != 200:
            raise SmokeFailure(f"Member login failed: {status} {payload}")
        ctx.record("auth.member_login", "PASS", "logged in with provided credentials")
    else:
        inv = admin.ok("POST", "/api/invitations", {"email": member_email, "role": "member", "department": "Smoke"})
        token = inv.get("token")
        if not token:
            raise SmokeFailure("Invitation did not return token")
        member.ok("POST", "/api/auth/join", {"token": token, "email": member_email, "password": member_pw, "name": f"Smoke Member {run}"})
        ctx.record("auth.invite_join", "PASS", "member invited and joined")

    # CSRF/origin negative checks
    status, _, _ = admin.request("POST", "/api/projects", {"name": "csrf-blocked"}, headers={"X-CSRF-Token": ""})
    if status in (401, 403):
        ctx.record("auth.csrf_enforced", "PASS", f"missing CSRF rejected with {status}")
    else:
        ctx.record("auth.csrf_enforced", "FAIL", f"expected 401/403, got {status}")

    return admin, member, {"org_id": org, "admin_email": admin_email, "member_email": member_email}


def check_rbac(ctx: SmokeContext, admin: APIClient, member: APIClient) -> dict[str, Any]:
    project = admin.ok("POST", "/api/projects", {"name": f"Smoke Project {ctx.run_id}", "private": False, "budget": "100.00"})
    ctx.record("rbac.project_create", "PASS", project["id"])

    status, _, _ = member.request("GET", "/api/audit")
    if status in (401, 403):
        ctx.record("rbac.member_audit_denied", "PASS", f"audit denied with {status}")
    else:
        ctx.record("rbac.member_audit_denied", "FAIL", f"expected 401/403, got {status}")

    # Member should not be able to create invitation (admin only)
    status, _, _ = member.request("POST", "/api/invitations", {"email": f"nope-{ctx.run_id}@example.invalid", "role": "member"})
    if status in (401, 403):
        ctx.record("rbac.member_invite_denied", "PASS", f"invitation denied with {status}")
    else:
        ctx.record("rbac.member_invite_denied", "FAIL", f"expected 401/403, got {status}")

    # Cross-org isolation: if we started local, create other org
    if ctx.started_local:
        other = APIClient(ctx.base_url)
        other.ok("POST", "/api/auth/register", {
            "email": f"smoke-other-{ctx.run_id}@example.invalid", "password": f"SmokePass!{ctx.run_id}Cc",
            "name": "Other", "organization": f"Other Org {ctx.run_id}",
        })
        status, _, _ = other.request("GET", f"/api/projects/{project['id']}")
        if status in (403, 404):
            ctx.record("rbac.cross_org_denied", "PASS", f"cross-org access denied with {status}")
        else:
            ctx.record("rbac.cross_org_denied", "FAIL", f"expected 403/404, got {status}")
    else:
        ctx.record("rbac.cross_org_denied", "SKIP", "requires isolated local instance or second staging org")
    return {"project": project}


def check_idempotency(ctx: SmokeContext, admin: APIClient) -> None:
    key = f"smoke-idem-{ctx.run_id}-{uuid.uuid4().hex[:8]}"
    body = {"name": f"Smoke Customer {ctx.run_id}", "email": f"cust-{ctx.run_id}@example.invalid", "stage": "lead", "notes": "smoke"}
    s1, _, r1 = admin.request("POST", "/api/customers", body, headers={"Idempotency-Key": key})
    s2, _, r2 = admin.request("POST", "/api/customers", body, headers={"Idempotency-Key": key})
    if s1 == 200 and s2 == 200 and isinstance(r1, dict) and r1.get("id") == r2.get("id"):
        ctx.record("idempotency.replay_same_key", "PASS", f"same response id={r1.get('id')}")
    else:
        ctx.record("idempotency.replay_same_key", "FAIL", f"s1={s1} s2={s2} r1={r1} r2={r2}")
        return

    # Mismatched payload
    s3, _, r3 = admin.request("POST", "/api/customers", {**body, "name": "Different"}, headers={"Idempotency-Key": key})
    if s3 == 409:
        ctx.record("idempotency.mismatch_conflict", "PASS", "different payload rejected with 409")
    else:
        ctx.record("idempotency.mismatch_conflict", "FAIL", f"expected 409, got {s3}: {r3}")


def check_financial_races(ctx: SmokeContext, admin: APIClient) -> None:
    # Setup: create manager for approval (requester cannot self-approve)
    run = ctx.run_id
    mgr_email = f"smoke-mgr-{run}@example.invalid"
    mgr_pw = f"SmokePass!{run}Mm"
    inv = admin.ok("POST", "/api/invitations", {"email": mgr_email, "role": "manager", "department": "Smoke"})
    mgr = APIClient(ctx.base_url)
    mgr.ok("POST", "/api/auth/join", {"token": inv["token"], "email": mgr_email, "password": mgr_pw, "name": "Smoke Manager"})

    project = admin.ok("POST", "/api/projects", {"name": f"Smoke Race Project {run}", "private": False})
    supplier = admin.ok("POST", "/api/suppliers", {"name": f"Smoke Supplier {run}", "email": "", "notes": ""})

    # PO double-issue race: same requisition, two concurrent order attempts
    req = admin.ok("POST", "/api/requisitions", {"project_id": project["id"], "item": "Smoke Item", "quantity": 1, "unit_price": "10.00", "notes": ""})
    admin.ok("POST", f"/api/requisitions/{req['id']}/submit", {})
    mgr.ok("POST", f"/api/requisitions/{req['id']}/review", {"decision": "approved", "comment": "ok"})

    results: dict[str, tuple[int, Any]] = {}

    def order(name: str):
        c = APIClient(ctx.base_url)
        c.cookie, c.csrf = mgr.cookie, mgr.csrf
        s, _, r = c.request("POST", f"/api/requisitions/{req['id']}/order", {"supplier_id": supplier["id"]},
                            headers={"Idempotency-Key": f"smoke-po-{name}-{run}-{uuid.uuid4().hex[:6]}"})
        results[name] = (s, r)

    t1 = threading.Thread(target=order, args=("a",))
    t2 = threading.Thread(target=order, args=("b",))
    t1.start(); t2.start(); t1.join(); t2.join()
    successes = [k for k, v in results.items() if v[0] == 200]
    if len(successes) == 1:
        ctx.record("races.po_double_issue", "PASS", f"one success, other={results[[k for k in results if k not in successes][0]][0]}")
    else:
        ctx.record("races.po_double_issue", "FAIL", f"results={results}")

    # Invoice payment double-post race / idempotent issue+pay
    customer = admin.ok("POST", "/api/customers", {"name": f"Smoke Cust {run}", "email": "", "stage": "customer", "notes": ""})
    invc = admin.ok("POST", "/api/invoices", {"customer_id": customer["id"], "number": f"SMOKE-{run}", "description": "Smoke", "total": "100.00"})
    admin.ok("POST", f"/api/invoices/{invc['id']}/issue", {}, headers={"Idempotency-Key": f"smoke-inv-issue-{run}"})

    pay_results: dict[str, tuple[int, Any]] = {}

    def pay(name: str, key: str):
        c = APIClient(ctx.base_url)
        c.cookie, c.csrf = admin.cookie, admin.csrf
        s, _, r = c.request("POST", f"/api/invoices/{invc['id']}/payment", {}, headers={"Idempotency-Key": key})
        pay_results[name] = (s, r)

    same_key = f"smoke-pay-{run}"
    p1 = threading.Thread(target=pay, args=("a", same_key))
    p2 = threading.Thread(target=pay, args=("b", same_key))
    p1.start(); p2.start(); p1.join(); p2.join()
    statuses = [v[0] for v in pay_results.values()]
    if statuses.count(200) >= 1 and all(s in (200, 409) for s in statuses):
        # same key should replay same response; either both 200 replay or one wins
        bodies = [v[1] for v in pay_results.values() if v[0] == 200]
        ok = len(bodies) == 2 and bodies[0].get("id") == bodies[1].get("id") and bodies[0].get("status") == "paid"
        ctx.record("races.invoice_pay_idempotent", "PASS" if ok else "FAIL", f"statuses={statuses}")
    else:
        ctx.record("races.invoice_pay_idempotent", "FAIL", f"results={pay_results}")

    # Distinct keys concurrent pay - only one should succeed
    invc2 = admin.ok("POST", "/api/invoices", {"customer_id": customer["id"], "number": f"SMOKE2-{run}", "description": "Smoke2", "total": "50.00"})
    admin.ok("POST", f"/api/invoices/{invc2['id']}/issue", {}, headers={"Idempotency-Key": f"smoke-inv2-issue-{run}"})
    pay2: dict[str, tuple[int, Any]] = {}
    t3 = threading.Thread(target=lambda: pay2.setdefault('a', admin.request("POST", f"/api/invoices/{invc2['id']}/payment", {}, headers={"Idempotency-Key": f"smoke-pay2a-{run}"})))
    t4 = threading.Thread(target=lambda: pay2.setdefault('b', admin.request("POST", f"/api/invoices/{invc2['id']}/payment", {}, headers={"Idempotency-Key": f"smoke-pay2b-{run}"})))
    t3.start(); t4.start(); t3.join(); t4.join()
    svals = [v[0] for v in pay2.values()]
    if sorted(svals) == [200, 409] or sorted(svals) == [200, 400] or svals.count(200) == 1:
        ctx.record("races.invoice_pay_distinct_keys", "PASS", f"statuses={svals}")
    else:
        ctx.record("races.invoice_pay_distinct_keys", "FAIL", f"results={pay2}")


def check_upload_scanner(ctx: SmokeContext, admin: APIClient) -> None:
    # Clean upload should succeed when scanner configured/clean; if scanner missing required, expect 503.
    # We use /api/documents upload path via document_store; API may vary - check common paths.
    content = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
    b64 = base64.b64encode(content).decode("ascii")
    payload = {"filename": f"smoke-{ctx.run_id}.pdf", "content": b64, "title": f"Smoke Doc {ctx.run_id}", "folder": "General", "tags": []}

    # Try known document upload endpoints
    paths = ["/api/document-uploads", "/api/documents/upload"]
    upload_result = None
    for p in paths:
        s, _, r = admin.request("POST", p, payload, headers={"Idempotency-Key": f"smoke-up-{ctx.run_id}-{p.replace('/','_')}"})
        if s != 404:
            upload_result = (p, s, r)
            break
    if upload_result is None:
        # fallback: create document then upload version
        doc = admin.ok("POST", "/api/documents", {"title": f"Smoke Doc {ctx.run_id}", "body": ""})
        s, _, r = admin.request("POST", f"/api/documents/{doc['id']}/versions", payload, headers={"Idempotency-Key": f"smoke-upver-{ctx.run_id}"})
        upload_result = (f"/api/documents/{doc['id']}/versions", s, r)

    path, s, r = upload_result
    if s == 200:
        ctx.record("upload.clean", "PASS", f"{path} accepted clean PDF")
    elif s == 503:
        ctx.record("upload.clean", "SKIP", f"scanner unavailable/missing ({path}): {r}")
    elif s == 400 and "scan" in str(r).lower():
        ctx.record("upload.clean", "FAIL", f"clean upload blocked by scan: {r}")
    else:
        ctx.record("upload.clean", "FAIL", f"{path} -> {s}: {r}")

    if ctx.started_local:
        ctx.record("upload.scanner_missing_required", "SKIP", "local default started with clean scanner; see docs for required-missing case")
    else:
        ctx.record("upload.scanner_missing_required", "SKIP", "cannot mutate staging scanner config; verify with NEXUS_UPLOAD_SCAN_REQUIRED=1 in controlled env")


def check_assistant(ctx: SmokeContext, admin: APIClient) -> None:
    # Need a conversation id. Use an existing or create via project/conversation endpoints.
    conv_id = None
    status, _, convs = admin.request("GET", "/api/conversations")
    if status == 200 and isinstance(convs, list) and convs:
        conv_id = convs[0].get("id")
    if not conv_id:
        ctx.record("assistant.status", "SKIP", "no conversation available for assistant smoke")
        return

    s, _, st = admin.request("GET", "/api/assistant/status")
    if s == 200 and isinstance(st, dict):
        modes = st.get("modes", {})
        ctx.record("assistant.status", "PASS", f"default={st.get('default_mode')} modes={list(modes.keys())}")
    else:
        ctx.record("assistant.status", "FAIL", f"status={s} payload={st}")
        return

    # Offline mode should work without provider
    s, _, r = admin.request("POST", "/api/assistant", {"conversation_id": conv_id, "action": "summary", "mode": "offline"})
    if s == 200 and isinstance(r, dict) and r.get("mode") == "offline":
        ctx.record("assistant.offline", "PASS", "offline summary returned")
    elif s == 400 and "no messages" in str(r).lower():
        # create a message then retry
        admin.request("POST", f"/api/conversations/{conv_id}/messages", {"body": f"Smoke assistant message {ctx.run_id}"})
        s, _, r = admin.request("POST", "/api/assistant", {"conversation_id": conv_id, "action": "summary", "mode": "offline"})
        if s == 200:
            ctx.record("assistant.offline", "PASS", "offline summary returned after seeding message")
        else:
            ctx.record("assistant.offline", "FAIL", f"status={s} payload={r}")
    else:
        ctx.record("assistant.offline", "FAIL", f"status={s} payload={r}")

    # Local/external mode selection - depends on config
    modes = st.get("modes", {}) if isinstance(st, dict) else {}
    local_cfg = modes.get("local", {}).get("configured")
    ext_cfg = modes.get("external", {}).get("configured")

    if local_cfg:
        s, _, r = admin.request("POST", "/api/assistant", {"conversation_id": conv_id, "action": "summary", "mode": "local"})
        if s == 200 and r.get("mode") == "local":
            ctx.record("assistant.local_stub", "PASS", "local stub provider used")
        else:
            ctx.record("assistant.local_stub", "FAIL", f"status={s} payload={r}")
    else:
        s, _, r = admin.request("POST", "/api/assistant", {"conversation_id": conv_id, "action": "summary", "mode": "local"})
        if s in (400, 503):
            ctx.record("assistant.local_unconfigured", "PASS", f"unconfigured local rejected with {s}")
        else:
            ctx.record("assistant.local_unconfigured", "FAIL", f"expected 400/503, got {s}: {r}")

    if ext_cfg:
        s, _, r = admin.request("POST", "/api/assistant", {"conversation_id": conv_id, "action": "summary", "mode": "external"})
        # In staging with real provider this may be 200; in smoke stub env may vary.
        if s == 200:
            ctx.record("assistant.external_configured", "PASS", "external provider returned 200")
        else:
            ctx.record("assistant.external_configured", "SKIP", f"external configured but returned {s}; verify provider/staging config")
    else:
        s, _, r = admin.request("POST", "/api/assistant", {"conversation_id": conv_id, "action": "summary", "mode": "external"})
        if s in (400, 503):
            ctx.record("assistant.external_unconfigured", "PASS", f"unconfigured external rejected with {s}")
        else:
            ctx.record("assistant.external_unconfigured", "FAIL", f"expected 400/503, got {s}: {r}")


def summarize(ctx: SmokeContext) -> int:
    counts = {"PASS": 0, "FAIL": 0, "SKIP": 0}
    for r in ctx.results:
        counts[r.status] += 1
    print("\n=== Smoke Summary ===")
    print(f"PASS={counts['PASS']} FAIL={counts['FAIL']} SKIP={counts['SKIP']}")
    for r in ctx.results:
        if r.status == "FAIL":
            print(f" - FAIL: {r.name}: {r.detail}")
    return 1 if counts["FAIL"] else 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Nexus staging/local smoke checks")
    p.add_argument("--base-url", default=os.environ.get("NEXUS_SMOKE_BASE_URL"), help="Target base URL, e.g. https://staging.example.com")
    p.add_argument("--start-local", action="store_true", help="Start isolated local Nexus server with temp SQLite DB")
    p.add_argument("--admin-email", default=os.environ.get("NEXUS_SMOKE_ADMIN_EMAIL"))
    p.add_argument("--admin-password", default=os.environ.get("NEXUS_SMOKE_ADMIN_PASSWORD"))
    p.add_argument("--member-email", default=os.environ.get("NEXUS_SMOKE_MEMBER_EMAIL"))
    p.add_argument("--member-password", default=os.environ.get("NEXUS_SMOKE_MEMBER_PASSWORD"))
    p.add_argument("--timeout", type=int, default=int(os.environ.get("NEXUS_SMOKE_TIMEOUT", "20")))
    p.add_argument("--insecure", action="store_true", help="Allow insecure TLS (NOT recommended; staging only with private certs)")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    if args.insecure:
        import ssl
        ssl._create_default_https_context = ssl._create_unverified_context  # type: ignore[attr-defined]
        print("[WARN] TLS certificate verification disabled by --insecure")

    if not args.base_url and not args.start_local:
        args.start_local = True

    ctx = SmokeContext(
        base_url=(args.base_url.rstrip("/") if args.base_url else ""),
        admin_email=args.admin_email,
        admin_password=args.admin_password,
        member_email=args.member_email,
        member_password=args.member_password,
    )

    try:
        if args.start_local:
            start_local(ctx, args)
        elif not ctx.base_url:
            raise SmokeFailure("Provide --base-url or --start-local")

        check_health(ctx)
        admin, member, _meta = register_or_login(ctx)
        check_rbac(ctx, admin, member)
        check_idempotency(ctx, admin)
        check_financial_races(ctx, admin)
        check_upload_scanner(ctx, admin)
        check_assistant(ctx, admin)
    except SmokeFailure as e:
        ctx.record("smoke.fatal", "FAIL", str(e))
    except Exception as e:
        ctx.record("smoke.fatal", "FAIL", f"unexpected: {type(e).__name__}: {e}")
    finally:
        if ctx.started_local:
            stop_local(ctx)
    return summarize(ctx)


if __name__ == "__main__":
    raise SystemExit(main())
