#!/usr/bin/env python3
"""Run Nexus test suite on SQLite and optionally PostgreSQL."""
from __future__ import annotations
import argparse, os, subprocess, sys

def run(cmd, env, label):
    print(f"\n=== {label} ===")
    p = subprocess.run(cmd, env=env)
    return p.returncode == 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--postgres-url", default=os.environ.get("NEXUS_TEST_DATABASE_URL", ""))
    ap.add_argument("--skip-postgres", action="store_true", help="Explicitly run a SQLite-only matrix")
    args = ap.parse_args()
    if args.skip_postgres and args.postgres_url:
        ap.error("--skip-postgres conflicts with --postgres-url / NEXUS_TEST_DATABASE_URL")
    if not args.skip_postgres and not args.postgres_url:
        ap.error("PostgreSQL is required: supply --postgres-url or explicitly choose --skip-postgres")
    root = os.path.dirname(os.path.abspath(__file__))
    py = sys.executable
    cmd = [py, "-m", "unittest", "discover", "-s", os.path.join(root, "tests"), "-v"]
    ok = True
    env = os.environ.copy()
    for k in ("NEXUS_TEST_DATABASE_URL", "NEXUS_DATABASE_URL", "NEXUS_DB_URL", "NEXUS_MIGRATION_TEST_URL"):
        env.pop(k, None)
    ok &= run(cmd, env, "SQLite")
    if not args.skip_postgres and args.postgres_url:
        env2 = os.environ.copy()
        env2["NEXUS_TEST_DATABASE_URL"] = args.postgres_url
        env2["NEXUS_MIGRATION_TEST_URL"] = args.postgres_url
        ok &= run(cmd, env2, "PostgreSQL")
    elif not args.skip_postgres:
        print("\n=== PostgreSQL skipped (no --postgres-url / NEXUS_TEST_DATABASE_URL) ===")
    print("\nRESULT:", ("PASS (SQLite only; PostgreSQL explicitly excluded)" if args.skip_postgres else "PASS (SQLite + PostgreSQL)") if ok else "FAIL")
    return 0 if ok else 1

if __name__ == "__main__":
    raise SystemExit(main())
