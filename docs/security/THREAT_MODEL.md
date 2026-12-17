# Threat Model — Nexus System

## Assets
- Tenant business data: customers, projects, tasks, conversations/messages, documents, invoices/ledger, requisitions/POs, approvals, audit logs.
- Identity artifacts: passwords (hashed), session tokens (hashed server-side), CSRF tokens, invitations.
- Infrastructure trust: managed Postgres URL/credentials, Render/proxy config, optional LLM provider config, upload scanner config.

## Trust boundaries
1. Browser <-> HTTPS/reverse proxy <-> Nexus HTTP server.
2. Nexus <-> PostgreSQL (SQLite in local disposable mode).
3. Nexus <-> optional LLM provider (offline by default; explicit opt-in).
4. Uploaded files <-> parser/scanner <-> document store.
5. Admin/manager actions <-> financial/approval workflows.
6. Browser UI <-> API authorization (UI is never trusted as boundary).

## Adversaries and controls

| Adversary | Attack | Control | Residual risk / status |
|---|---|---|---|
| Unauthenticated user | Stolen/malformed session cookie | Server-side hashed session, expiry, membership active check, HttpOnly/SameSite/optional Secure cookie | PASS (local). Session fixation and real TLS proxy validation pending. |
| Cross-tenant user | IDOR on record IDs, forged `X-Org-Id` | Session-derived org; all service queries org-scoped; cross-org project read returned 404 | Application-layer isolation only; no DB RLS. Managed DB BLOCKED. |
| Malicious website | CSRF/DNS rebinding | CSRF token on non-GET, Origin check, Sec-Fetch-Site check, allowed Host list | Proxy header trust must be validated in deployment (BLOCKED). |
| Abusive client | Brute force/credential stuffing/rate-limit bypass | Per-email/IP login attempt windows; API rate limits; dummy hash for unknown emails | Needs WAF/proxy telemetry in real deployment (BLOCKED). |
| Tenant insider | Privilege escalation via role manipulation | RBAC checks in service actions, admin-only ops metrics, membership deactivation revokes sessions | Full endpoint/role matrix not exhaustively generated (NOT TESTED). |
| Malicious payload sender | SQLi/XSS/malformed JSON/oversized body | Parameterized SQL, typed validators, bounded JSON body, CSP and escaped rendering | Browser-based XSS execution test NOT TESTED. |
| Malicious uploader | Path traversal, malware, zip bombs | Filename restrictions, extension allowlist, optional arg-array scanner, auth-before-scan ordering, timeout/fail-closed options | Real scanner deployment/policy BLOCKED. |
| API client | Replay/double-submit/$3000 double-post | Atomic idempotency claim, fingerprint conflict, replay authorization, CAS status guards, UI stable intent keys | PASS locally; deployed concurrency monitoring pending. |
| Compromised LLM/provider config | Prompt injection/data exfiltration | Offline default; no automatic fallback; no business-action execution; assistant scoped by session tenant; no secrets in client | MCP tool surface not present; see MCP assessment. |
| Operator/proxy misconfiguration | Host header spoofing, cookie leak, secrets in logs | Allowed hosts, secure cookie flag, structured logs with request IDs only, `.gitignore`/`.env.example` placeholders | Must verify on Render (BLOCKED). |

## Data flow summary
- **Auth:** credentials -> argon/PBKDF2-style hash (implementation: `password_hash`) -> session token (hashed at rest) -> CSRF-bound API calls.
- **Tenancy:** `Handler.identity` derives `org_id` from session; `Service` enforces org on every query/write; UI cannot override.
- **Financial integrity:** idempotency keys + transactional completion + CAS/status guards + audit log.
- **Assistant:** local deterministic by default; optional external/local LLM mode explicit; reads only through service/API scope; never executes business actions.

## Key assumptions requiring production validation
- Reverse proxy forwards only trusted headers and terminates TLS correctly.
- Managed Postgres credentials are secret, TLS enforced, backups/PITR enabled.
- Upload scanner (if required by policy) is installed and fail-closed behavior is chosen deliberately.
- Deployed environment does not expose demo mode or debug endpoints.
