"""Read-only readiness check before the dev-run. Changes nothing, calls no Gemini API.

    python ml/scripts/preflight.py

It tells you, in plain words: is the DEV connection string there and not production-looking, is the key there,
can it connect, is pgvector installed, was the migration applied, how many embeddings exist, how much of the Gemini
budget is spent. Every check prints OK / WARN / FAIL; the exit code is 1 if anything blocking failed.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import budget  # noqa: E402
import devguard  # noqa: E402

results: list[tuple[str, str, str]] = []


def say(level: str, title: str, detail: str = "") -> None:
    results.append((level, title, detail))
    print(f"[{level:4}] {title}" + (f" - {detail}" if detail else ""))


def main() -> int:
    devguard.load_ml_env()
    env_file = devguard.ENV_PATH
    say("OK" if env_file.exists() else "WARN", "ml/.env", "found" if env_file.exists() else
        "missing (values may still come from the PowerShell session)")

    dev_url = os.environ.get("DEV_DATABASE_URL", "")
    if not dev_url:
        say("FAIL", "DEV_DATABASE_URL", "not set: create the Neon DEV branch and put its string into ml/.env")
    else:
        problems = devguard.prod_problems(dev_url, os.environ.get("DATABASE_URL"), os.environ.get("PROD_DB_HOST_HINT"))
        if problems:
            say("FAIL", "DEV_DATABASE_URL looks like production", "; ".join(problems))
            dev_url = ""
        else:
            say("OK", "DEV_DATABASE_URL", f"target = {devguard.describe_target(dev_url)}  <- compare this host with "
                "the DEV branch in the Neon console")
            if not os.environ.get("PROD_DB_HOST_HINT") and not os.environ.get("DATABASE_URL"):
                say("WARN", "no production host to compare with",
                    "optional: add PROD_DB_HOST_HINT=<production HOST only, no password> to ml/.env so the guard can compare")

    say("OK" if os.environ.get("GEMINI_API_KEY") else "FAIL", "GEMINI_API_KEY",
        "set" if os.environ.get("GEMINI_API_KEY") else "not set: put it into ml/.env (never into git)")

    b = budget.status()
    say("OK" if b["used"] < b["cap"] else "FAIL", "Gemini budget", f"{b['used']} of {b['cap']} requests used")

    if dev_url:
        try:
            import psycopg

            with psycopg.connect(dev_url, prepare_threshold=None, connect_timeout=30) as conn:
                conn.execute("SET TRANSACTION READ ONLY")      # this script must not be able to write
                db = conn.execute("SELECT current_database()").fetchone()[0]
                n_venues = conn.execute("SELECT count(*) FROM venues").fetchone()[0]
                say("OK", "connection", f"database {db!r}, {n_venues} venues")
                avail = conn.execute("SELECT default_version FROM pg_available_extensions WHERE name='vector'").fetchone()
                inst = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()
                if inst:
                    say("OK", "pgvector extension", f"installed, version {inst[0]}")
                elif avail:
                    say("WARN", "pgvector extension", f"available ({avail[0]}) but not installed: run apply_migration.py")
                else:
                    say("FAIL", "pgvector extension", "not available on this server")
                has_table = conn.execute("SELECT to_regclass('venue_embeddings') IS NOT NULL").fetchone()[0]
                if not has_table:
                    say("WARN", "table venue_embeddings", "missing: run apply_migration.py")
                else:
                    n_emb = conn.execute("SELECT count(*) FROM venue_embeddings").fetchone()[0]
                    idx = conn.execute("SELECT 1 FROM pg_indexes WHERE indexname='venue_embeddings_hnsw_idx'").fetchone()
                    say("OK", "table venue_embeddings", f"{n_emb} embeddings for {n_venues} venues; "
                        f"HNSW index: {'yes' if idx else 'NO'}")
                    if n_emb != n_venues:
                        say("WARN", "embeddings vs venues", "counts differ: run build_embeddings.py")
                conn.rollback()
        except Exception as e:  # noqa: BLE001
            say("FAIL", "connection", f"{type(e).__name__}: {str(e).splitlines()[0][:160]}")

    fails = [r for r in results if r[0] == "FAIL"]
    print()
    print("READY: nothing blocks the next step." if not fails else
          f"NOT READY: {len(fails)} blocking item(s) above. Fix them and run preflight again.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
