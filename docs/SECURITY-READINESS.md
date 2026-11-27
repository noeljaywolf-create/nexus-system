# Nexus Security Readiness Review

**Scope:** `C:\Users\hp\AppData\Local\Temp\opencode\nexus-system-push` (Nexus only).  
**Review type:** Static/local code and configuration review; no Altitude, no commits/pushes, no live data mutation, no package installation, no lockfile changes.  
**Date:** 2026-11-27

## Executive Summary

Nexus has meaningful baseline controls for a local-first/engineering MVP: PBKDF2 password hashing, HttpOnly SameSite session cookies, CSRF + origin/Sec-Fetch-Site checks, org-scoped RBAC, idempotency replay authorization, append-only audit/ledger triggers, parameterized SQL patterns, and an optional upload scanner hook. The codebase is **not production-security-ready** without additional operational controls. The main gaps are secrets/credential lifecycle management, backup encryption/retention, audit retention/export/governance, admin access hardening (MFA/SSO/password reset), incomplete malware-scanning posture by default, dependency/supply-chain governance, and deployment-hardening requirements that are documented but not enforced by the application.

## What Was Checked

| Area | Evidence reviewed | Safe local checks |
|---|---|---|
| Auth/session/CSRF/RBAC | `server.py`, `schema.sql`, `schema.postgres.sql`, `db.py`, `tests/test_security_hardening.py`, `tests/test_system.py` | Read-only code inspection; searched for auth/session/csrf/role patterns |
| Idempotency | `server.py`, `db.py`, `schema.sql`, `tests/test_financial_idempotency.py` | Read-only inspection |
| Upload scanning | `upload_scanner.py`, `document_store.py`, `server.py`, `docs/UPLOAD-SCANNER.md`, `tests/test_scanner_assistant_security_regression.py` | Read-only inspection |
| Assistant/provider boundaries | `ai_gateway.py`, `local_agent.py`, `server.py`, `docs/ASSISTANT.md`, assistant security tests | Read-only inspection |
| Dependencies/config/docs | `requirements.txt`, `package.json`, `render.yaml`, `render_start.py`, `README.md`, `PRODUCTION-COMPARISON.md`, `VERIFICATION.md`, `docs/*.md`, `.gitignore` | `python -m pip check` (no broken requirements); `python -m pip freeze` (environment inventory); `git ls-files` secret-pattern scan; dangerous-pattern scan (`shell=True`, `eval`, `exec`, `pickle`, `yaml.load`, `os.system`) - no matches |
| Audit/backup/admin/export | `server.py`, `manage.py`, `schema.sql`, `exports.py`, `README.md` | Read-only inspection |

## What Was Not Checked

- No dynamic penetration test, fuzzing run, or live HTTP exploitation against a running instance.
- No dependency vulnerability scan against CVE databases (no `pip-audit`, `safety`, SCA, or container scan executed).
- No PostgreSQL deployment/runtime configuration review beyond code and schema.
- No TLS/proxy/WAF/reverse-proxy configuration outside repository files.
- No secrets manager, KMS, backup storage, log pipeline, SIEM, or operational IAM configuration (not present in repo).
- No browser XSS audit against rendered DOM; stored payload handling was only inspected statically and via existing tests.
- No verification of vendored `web/vendor/pdfjs` integrity/CVE status beyond noting it is vendored and documented as needing review.

## Threat Model Summary

### Assets
- **Identity data:** user emails/names, password hashes, session tokens (hashed at rest), CSRF tokens, invitations.
- **Tenant business data:** projects, tasks, customers, suppliers, invoices, ledger entries, requisitions, contracts, assets, meetings, messages, attachments, documents.
- **Integrity-critical records:** audit log, ledger entries/lines, stock movements, approvals, document versions, workflow versions/runs.
- **Operational secrets/config:** `NEXUS_AI_API_KEY`, DB URLs/credentials, upload scanner executable config, deployment host/cookie settings.

### Trust Boundaries
- Browser/client <-> Nexus HTTP API (`server.py` request parsing, auth, CSRF/origin, RBAC).
- Nexus <-> SQLite/Postgres database (`db.py`, schema constraints/triggers).
- Nexus <-> local filesystem/static web assets (`web/`, vendored PDF.js).
- Nexus <-> optional upload scanner subprocess (`upload_scanner.py`).
- Nexus <-> optional external/local AI provider (`ai_gateway.py`).
- Nexus <-> operator/deployment environment (env vars, Render/host/proxy, backup tooling).

### Primary Threats
- **Authentication/session abuse:** brute force, session theft/replay, CSRF/cross-origin mutation, host-header/DNS rebinding.
- **Authorization/tenant isolation failure:** cross-org IDOR, role escalation, replay of cached responses outside authorization.
- **Data integrity attacks/races:** duplicate financial transitions, idempotency misuse, concurrent mutation inconsistencies.
- **Malicious upload/content:** malware, parser bombs, macro-enabled Office files, unsafe preview/rendering, stored XSS through user content.
- **Secrets/config exposure:** leaked DB URLs/API keys, insecure cookie/host settings in deployment, sensitive data in logs/backups.
- **Supply chain/runtime compromise:** vulnerable Python/JS dependencies, unreviewed vendored PDF.js, unsafe scanner configuration.
- **Operational gaps:** missing backup encryption/retention, no audit export/retention controls, no MFA/SSO/admin access governance.

## Findings by Severity

### High

#### H1. No built-in malware scanning by default; uploads are accepted after format checks only
- **Evidence:** `upload_scanner.py:22-29,73-77` returns without scanning when `NEXUS_UPLOAD_SCAN_ARGV` is unset and `NEXUS_UPLOAD_SCAN_REQUIRED` is not `1`. `docs/UPLOAD-SCANNER.md:3-10` explicitly states default is no malware scanner. `document_store.py:103-104` and `server.py:625-626` scan only through this optional hook.
- **Impact:** Malicious files can be stored and later downloaded by authorized users if an operator does not configure scanning. This is a material risk for document/attachment workflows.
- **Recommendation:** For production, require `NEXUS_UPLOAD_SCAN_REQUIRED=1` and a vetted synchronous scanner or a staged quarantine+scan+promote design. Document approved scanner baselines, signature update responsibility, and failure handling. Consider content-type allowlists per workflow and sandboxed preview/download policies.
- **Status:** Gap / deployment-dependent control.

#### H2. Secrets management and rotation are environment-variable only; no secret lifecycle controls
- **Evidence:** AI keys read from env (`ai_gateway.py:16,36`). DB URL/env config (`db.py:19,28,536-548`, `server.py:34,1219`). Render/docs instruct env vars (`render.yaml:10-16`, `docs/RENDER.md`, `README.md:152-166`). `.gitignore:15-21` ignores `.env` files but there is no secret manager integration, rotation, auditing, or encryption-at-rest for config secrets.
- **Impact:** API keys/DB credentials can be overexposed through deployment consoles, process env leakage, operator error, or stale credentials. No rotation/revocation workflow is enforced by the app.
- **Recommendation:** Use a managed secrets store/KMS, inject short-lived credentials where possible, rotate `NEXUS_AI_*`/DB credentials regularly, restrict env access by role, and audit secret changes. Add startup validation/reporting for required production secrets without logging values.
- **Status:** Gap.

#### H3. Backup encryption, retention, and restore governance are incomplete
- **Evidence:** `manage.py:48-66` creates plain SQLite backup files with integrity check; no encryption, no retention/prune, no access control, no offsite/immutable backup policy. `manage.py:35-36` defers Postgres backups to operator `pg_dump` command. README lists backup utility but no encryption/retention controls (`README.md:44,116-117` not claiming encryption). Render free-tier storage is explicitly ephemeral (`docs/RENDER.md:35-45`).
- **Impact:** Backups may expose sensitive business/identity data at rest, be retained indefinitely, or be unavailable/tampered during recovery. SQLite deployment on ephemeral hosts risks data loss.
- **Recommendation:** Define backup policy: encrypted backups, restricted storage IAM, retention schedule, immutable/offsite copies, periodic restore tests, and documented RPO/RTO. For Postgres, use managed encrypted backups/PITR and credential-scoped dump access. For SQLite, encrypt backup artifacts and store outside app host.
- **Status:** Gap.

### Medium

#### M1. Admin/operator access lacks enterprise hardening (MFA/SSO/password reset/account recovery)
- **Evidence:** README explicitly lists missing MFA/SSO/password reset/email verification (`README.md:169`). Auth is password-based (`server.py:70-82,962-1017`); register/join require >=12 chars (`server.py:984-988,1009`), but no complexity/MFA/recovery/email verification. Admin role controls invitations, people management, workflows, audit, demo workspace (`server.py:546-554,793-816,1058-1116`).
- **Impact:** Compromised admin credentials have high blast radius: user management, workflow/admin actions, audit visibility, and workspace data access.
- **Recommendation:** Add MFA/SSO for admins first, password reset with verified email/token controls, account recovery logging, admin session shortening/re-auth for sensitive actions, and optional IP/device restrictions for operator accounts.
- **Status:** Known gap.

#### M2. Audit log is append-only but lacks retention, export, integrity-verification tooling, and access governance
- **Evidence:** Audit table and immutability triggers in `schema.sql:49-51` (and PG schema equivalent). `server.py:355-359` writes audit entries; request ID included. `GET /api/audit` is admin-only and returns latest 500 rows only (`server.py:510-512`). No audit export endpoint; CSV exports cover business resources, not audit (`exports.py`). No retention/prune policy, no tamper-evident hash chain/signing, no external log shipping.
- **Impact:** Limited forensic capability for long-running production use; old audit evidence may be unavailable through API, and admins can view but not operationally export/manage audit through controlled workflows.
- **Recommendation:** Add audit export (admin-only, paginated, signed), retention/WORM/archive policy, external immutable log sink/SIEM forwarding, and periodic integrity checks. Consider hash chaining or signed checkpoints for tamper evidence.
- **Status:** Gap.

#### M3. Session/cookie security depends on deployment configuration; secure defaults are not fully enforced
- **Evidence:** Session cookie is `HttpOnly; SameSite=Strict; Path=/; Max-Age=...` and adds `Secure` only when `NEXUS_SECURE_COOKIE=='1'` (`server.py:958-960`). HSTS sent only when secure cookie env is enabled (`server.py:889-890`). Host allowlist defaults to localhost unless `NEXUS_ALLOWED_HOSTS` includes deployment host (`server.py:1035-1037`). Render startup sets secure cookie/disable demo and appends hostname (`render_start.py:7-13`, `render.yaml:13-16`).
- **Impact:** Misconfigured non-local deployments can expose sessions over HTTP or be unavailable due host checks; reverse-proxy deployments may incorrectly assume HTTPS enforcement.
- **Recommendation:** For production, require HTTPS at proxy and set `NEXUS_SECURE_COOKIE=1`; consider refusing non-loopback startup when secure cookie/allowed hosts are not configured. Document trusted proxy assumptions; add deployment preflight checks.
- **Status:** Deployment-dependent.

#### M4. Idempotency response bodies are persisted verbatim; retention is time-based only
- **Evidence:** `server.py:906-913,1074-1098` stores exact successful response body in `idempotency_keys`. Schema stores `body TEXT` (`schema.sql:85-89`). Pruning by age only (`server.py:106-124`, `NEXUS_IDEMPOTENCY_TTL_HOURS` default 72 in `server.py:40`).
- **Impact:** Cached responses may contain sensitive business data; compromise of DB/backups exposes replay cache. No size cap specific to cached body beyond normal response generation.
- **Recommendation:** Minimize cached payloads where possible, encrypt DB/backups, enforce max cached response size, and consider shorter TTL for sensitive endpoints. Ensure idempotency table is included in data-retention and access policies.
- **Status:** Risk to manage.

#### M5. Dependency and supply-chain governance is insufficient for production
- **Evidence:** `requirements.txt` contains only stdlib note; runtime environment may include many packages (`pip freeze` showed `cryptography`, `requests`, `urllib3`, `pypdf`, etc., installed in environment but not pinned by repo requirements). `package.json` exists but dependency posture is unclear from this review; web vendor PDF.js is bundled (`web/vendor/pdfjs/*`, `README.md:172`, `THIRD_PARTY_NOTICES.md`).
- **Impact:** Vulnerable dependencies or outdated vendored libraries can introduce exploitable flaws. Unpinned/untracked runtime deps reduce reproducibility and auditability.
- **Recommendation:** Establish lockfiles/SBOM, pin direct/transitive dependencies, run SCA in CI (`pip-audit`/Dependabot/Renovate), define CVE patch SLA, and periodically update/review vendored PDF.js. Separate dev/test environment packages from production runtime requirements.
- **Status:** Gap.

### Low / Informational

#### L1. Process-local rate limiting is not sufficient for multi-instance deployments
- **Evidence:** In-memory `_RATE_BUCKETS` with thread lock (`server.py:44-59,1027-1030`). README notes process-local limit (`README.md:113,170`).
- **Impact:** Horizontal scaling or process restarts reset limits; distributed brute-force/API abuse can bypass per-process throttling.
- **Recommendation:** Use shared rate limiting (Redis/Postgres/gateway/WAF) and central auth throttling for production.
- **Status:** Known limitation.

#### L2. Upload scanner is an execution hook; operator misconfiguration can create availability or security risk
- **Evidence:** `upload_scanner.py` enforces argv JSON, no shell, executable checks, timeout bounds, and bounded cleanup (`upload_scanner.py:21-101`). Docs warn scanner is trusted operator config and not a sandbox (`docs/UPLOAD-SCANNER.md:17-54`).
- **Impact:** A malicious or unsafe scanner executable/configured binary could consume resources or behave unsafely within OS boundaries; scanner also reads uploaded content.
- **Recommendation:** Restrict scanner config to trusted admins/infra, use least-privilege service account/container, validate executable path ownership/permissions, monitor scan timeouts/failures, and treat scanner as sensitive data processor.
- **Status:** Controlled risk.

#### L3. Audit endpoint and error traces may expose operational details to admins/operators
- **Evidence:** `server.py:510-512` exposes recent audit rows to admins. Unhandled exceptions print traceback server-side (`server.py:1203-1206`), but responses are generic. DB label redaction for Postgres in startup logs (`server.py:1219-1229`).
- **Impact:** Admin audit access is expected but should be governed; server tracebacks in logs can expose internals if logs are broadly accessible.
- **Recommendation:** Restrict log access, centralize/redact logs, and define admin audit access policy. Keep generic client errors.
- **Status:** Informational.

## Control Coverage Snapshot

| Control | Status | Evidence | Notes |
|---|---|---|---|
| Password hashing | Present | `server.py:70-82` | PBKDF2-SHA256, 600k iterations, per-password salt. |
| Session management | Present | `server.py:935-960,1152-1158` | Random tokens, hashed in DB, expiry, org-bound session, logout/switch/delete. |
| CSRF | Present | `server.py:949,1049` | Non-GET requires `X-CSRF-Token`; origin and Sec-Fetch-Site checked. |
| RBAC / tenant isolation | Present | `server.py:176-354,393-421,793-816` | Role checks and org-scoped record access; request identity tied to active membership. |
| Idempotency | Present with caveats | `server.py:204-274,904-914,1072-1098`; `schema.sql:85-90` | Replay authorization gate exists; response bodies stored in DB. |
| Upload scanning | Optional / incomplete by default | `upload_scanner.py`, `document_store.py`, `server.py`, docs | No scan unless configured; can be made required. |
| Assistant/provider boundaries | Present | `ai_gateway.py`, `local_agent.py`, `server.py:1124-1151` | Local loopback validation, no redirect, provider errors sanitized, offline mode available. |
| Audit log | Present, operational gaps | `schema.sql:49-51`, `server.py:355-359,510-512` | Append-only, but no retention/export/SIEM governance. |
| Backup encryption/retention | Missing | `manage.py`, docs | SQLite backup plain file; Postgres delegated; no retention/encryption policy in code. |
| Secrets rotation | Missing | env var usage across code/docs | No rotation/KMS integration. |
| Dependency scanning | Missing process | `requirements.txt`, env `pip freeze` | No SCA evidence in repo; env has many untracked packages. |
| Admin access hardening | Missing MFA/SSO/reset | `README.md:169`, `server.py` auth flows | Admin has high privilege without stronger auth controls. |

## Actionable Readiness Checklist

### Before any production exposure (P0)
- [ ] **Require upload scanning**: set `NEXUS_UPLOAD_SCAN_REQUIRED=1`, configure approved `NEXUS_UPLOAD_SCAN_ARGV`, test failure/timeout behavior, and document scanner ownership. Evidence: `upload_scanner.py`, `docs/UPLOAD-SCANNER.md`.
- [ ] **Move secrets to managed secret store/KMS**; remove long-lived shared env secrets where possible; rotate DB and AI keys; restrict access and audit secret reads/changes.
- [ ] **Enforce HTTPS deployment controls**: `NEXUS_SECURE_COOKIE=1`, trusted `NEXUS_ALLOWED_HOSTS`, TLS termination policy, HSTS at edge as appropriate. Evidence: `server.py:889-891,931,958-960,1035-1037`.
- [ ] **Implement encrypted backups and retention** for SQLite/Postgres; define RPO/RTO; test restores; restrict backup storage access. Evidence: `manage.py:35-66`.
- [ ] **Run dependency vulnerability scanning** and produce SBOM/lockfile; patch or mitigate findings before release.

### Security hardening (P1)
- [ ] **Add MFA/SSO for admin/operator accounts**; implement password reset/email verification/account recovery with audit events.
- [ ] **Add audit export and retention policy**: paginated admin export, immutable external log sink, retention/WORM policy, integrity verification.
- [ ] **Harden rate limiting** with shared store/WAF/gateway rules; add alerting for auth abuse and scan failures.
- [ ] **Review vendored PDF.js** for CVEs and update cadence; add integrity checks in CI.
- [ ] **Add security-focused CI**: SAST, dependency audit, secret scanning, tests for authz/idempotency/upload/security headers.

### Operational governance (P2)
- [ ] **Define data classification/retention** for messages, attachments, documents, audit, idempotency cache, and backups.
- [ ] **Document incident response**: credential compromise, malicious upload, data leak, backup restore, scanner outage.
- [ ] **Least-privilege admin model**: separate operator/admin duties; review who can access audit exports, backups, secrets, and deployment env.
- [ ] **Pen test / browser security review** before public exposure, especially for stored/rendered content and PDF preview paths.

## Safe Checks Run

```text
python -m pip check
# Output: No broken requirements found.

python -m pip freeze
# Output: environment package inventory captured (includes cryptography, requests, urllib3, psycopg, pdf/doc packages, etc.)

git -C C:\Users\hp\AppData\Local\Temp\opencode\nexus-system-push ls-files | Select-String -Pattern '\.env$|secret|credential|\.pem$|\.key$|id_rsa'
# Output: no matches

Select-String -Path ...\*.py, ...\tests\*.py -Pattern 'shell=True|eval\(|exec\(|pickle\.|yaml\.load|os\.system\('
# Output: no matches
```

## Overall Assessment

**Readiness:** Not ready for production security sign-off as-is.  
**Suitable for:** controlled local/engineering/testing use with explicit deployment hardening.  
**Primary blockers:** upload scanning default posture, secrets lifecycle, backup encryption/retention, admin access hardening, audit governance/export, and dependency/supply-chain scanning/process.