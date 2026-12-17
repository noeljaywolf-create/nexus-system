# Load Test Report — Nexus System (2026-12-17)

## Status
**BLOCKED / NOT TESTED** — no realistic deployed environment, managed Postgres, or load-generation infrastructure was available. Local functional tests and smoke are not load tests and are not evidence of performance capacity.

## What was executed locally (not load evidence)
- Full Python suite: 128 tests / 15 skipped, clean rerun ~240s (single-threaded harness).
- Node UI regression: 10 tests, ~84s.
- Local smoke: 19 PASS / 0 FAIL / 1 SKIP.
- `/api/health`: HTTP 200 against local Postgres-backed server during earlier validation.

## Required load-test plan (to execute in staging)
Concurrency levels: 10, 50, 100, 250, 500 users (where infrastructure permits).

Endpoints/journeys:
- Login and session creation; CSRF token retrieval.
- Dashboard analytics aggregation.
- Conversation listing and search.
- Message send/reply/attachment flows.
- Assistant offline/local/external calls (separately).
- Order creation / inventory update / requisition approval.
- Document upload and download.
- Concurrent idempotent double-submits and distinct-key conflicts.

Measurements required:
- p50/p95/p99 latency, RPS, error rate.
- CPU, memory, Postgres connections, slow queries.
- Queue depth and worker throughput (if a worker service is introduced).

## Harness requirements
- Use real Postgres (not SQLite) with production-like index set and representative data volume.
- Run from a separate load generator host/process to avoid measuring harness overhead.
- Record exact command, config, data volume, and raw percentiles.
- Do not weaken auth, CSRF, rate limits, idempotency, or transaction boundaries to improve throughput.

## Acceptance
No `PASS` until executed. Current status: **NOT TESTED**.
