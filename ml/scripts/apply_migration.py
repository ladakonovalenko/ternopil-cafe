"""Apply backend/migration-pgvector.sql to the DEV database (DEV_DATABASE_URL) - no psql needed.

Same safety rules as the other scripts: reads only DEV_DATABASE_URL (from ml/.env), refuses to run if it equals
DATABASE_URL, shows the target and asks for confirmation. The migration is idempotent
(CREATE ... IF NOT EXISTS) and only adds: the `vector` extension, table `venue_embeddings`, one index.

Usage (PowerShell, repo root, venv active):
    python ml/scripts/apply_migration.py            # asks for confirmation
    python ml/scripts/apply_migration.py --yes
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

REPO_DIR = Path(__file__).resolve().parents[2]
MIGRATION = REPO_DIR / "backend" / "migration-pgvector.sql"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args()

    import psycopg
    from export_data import describe_target, get_dev_url

    url = get_dev_url()  # loads ml/.env, refuses production
    print(f"Target: {describe_target(url)}  (DEV branch)")
    print(f"File:   {MIGRATION.relative_to(REPO_DIR)}")
    if not args.yes and input("Apply this migration to the DEV database? [y/N] ").lower() != "y":
        sys.exit("Cancelled.")

    sql = MIGRATION.read_text(encoding="utf-8")
    with psycopg.connect(url, autocommit=True, prepare_threshold=None) as conn:
        conn.execute(sql)
        ext = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'").fetchone()
        idx = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'venue_embeddings' AND indexname = 'venue_embeddings_hnsw_idx'"
        ).fetchone()
        n = conn.execute("SELECT count(*) FROM venue_embeddings").fetchone()[0]
    print(f"OK. pgvector {ext[0] if ext else 'NOT INSTALLED'}; HNSW index: {'yes' if idx else 'NO'}; rows in venue_embeddings: {n}")
    if not ext or not idx:
        sys.exit("Migration ran but the checks above failed - look at the Neon logs.")


if __name__ == "__main__":
    main()
