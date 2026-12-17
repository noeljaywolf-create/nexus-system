# MCP Security & Architecture Assessment — Nexus System (2026-12-17)

## Status
**NOT IMPLEMENTED / ARCHITECTURE ASSESSMENT ONLY**

No MCP server, MCP tool registry, or external tool-execution surface exists in this repository (searched `server.py`, `document_store.py`, `ai_gateway.py`, `local_agent.py`; no `mcp`/`webhook` endpoints). The existing "assistant" is a tenant-scoped chat endpoint with offline/local/external LLM modes and no business-action execution.

## Current relevant controls (evidence)
- Assistant default mode is offline; local/external are explicit opt-in (`/api/assistant/status` returns `default_mode=offline`).
- Assistant requests are session-authenticated and CSRF-protected (non-GET), and idempotency keys are rejected for assistant generation.
- Assistant code (`ai_gateway.py`, `local_agent.py`) does not execute business mutations; server routes assistant through normal API/service boundaries.
- No generic outbound URL fetch/webhook execution endpoints.

## Required MCP production design (before implementation)
| Requirement | Required control | Current status |
|---|---|---|
| Authenticated tool access | MCP server must require authenticated Nexus session/service token bound to user+org | NOT IMPLEMENTED |
| Tenant-scoped data access | Every tool call resolves org/user from server-side identity; never accept client-supplied tenant | PARTIAL (pattern exists in API) |
| Explicit permissions per tool | Tool manifest with RBAC/permission checks per tool and per action | NOT IMPLEMENTED |
| Read/write separation | Separate tool classes; write tools require explicit allowlist and confirmation policy | NOT IMPLEMENTED |
| Approval for sensitive actions | Financial/approval/permission changes require existing approval workflow + idempotency + audit | NOT IMPLEMENTED |
| Complete audit logs | Log tool name, caller, org, input hash/summary, result status, request ID; redact secrets | NOT IMPLEMENTED |
| Tool execution timeouts | Per-tool timeout/cancellation; fail closed | NOT IMPLEMENTED |
| Rate limits | Per-user/org/tool rate limits and concurrency caps | NOT IMPLEMENTED |
| Prompt injection protection | Treat tool/model output as untrusted; never execute instructions from retrieved content; allowlisted tools only | NOT IMPLEMENTED |
| No unrestricted DB access | No raw SQL tool; use typed service methods only | PASS by absence (no MCP) |
| No secret/other-tenant exposure | Secret redaction; tenant filters in every query; response minimization | PASS by absence; must be enforced when built |

## Recommendation
Do **not** expose MCP tools until the above controls are implemented and tested. First MCP release should be read-only, low-risk tools (e.g., list own projects/tasks) behind admin-enabled feature flag, with audit logs and rate limits, before any write-capable tools.
