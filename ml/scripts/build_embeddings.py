"""Build (or refresh) venue embeddings in the DEV database (Phase 3).

What it does
------------
1. Reads venues from DEV_DATABASE_URL (never production).
2. Builds the embedding text for each venue with the SAME function the backend
   uses (backend/app/embedding_text.py) and hashes it.
3. Compares with what is already in `venue_embeddings`; only venues whose text
   hash or embedding model changed are sent to Gemini.
4. Embeds them in batches (RETRIEVAL_DOCUMENT), with pauses and a hard cap on
   the number of API requests.
5. Upserts into `venue_embeddings` and writes a local cache
   ml/data/embeddings.parquet for the notebook (git-ignored).

Prerequisite: backend/migration-pgvector.sql has been run on the DEV branch.

Safety
------
* Only DEV_DATABASE_URL is used; aborts if it equals DATABASE_URL.
* Writes touch one table only: venue_embeddings.
* --dry-run makes no Gemini calls and no writes.
* --max-requests is a budget guard (retries count too).

Usage (PowerShell, from the repo root, venv active):
    python ml/scripts/build_embeddings.py --dry-run
    python ml/scripts/build_embeddings.py
    python ml/scripts/build_embeddings.py --force      # re-embed everything
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ML_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = ML_DIR.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))


def _load_backend_helpers():
    """Import backend/app/embedding_text.py by path (it is stdlib-only), so the
    indexing and the live search always build the text the same way."""
    path = REPO_DIR / "backend" / "app" / "embedding_text.py"
    spec = importlib.util.spec_from_file_location("embedding_text", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["embedding_text"] = module
    spec.loader.exec_module(module)
    return module


et = _load_backend_helpers()

VENUES_SQL = "SELECT id, name, category, district, tags, description FROM venues ORDER BY id"
EXISTING_SQL = "SELECT venue_id, content_hash, model_name FROM venue_embeddings"
UPSERT_SQL = """
INSERT INTO venue_embeddings (venue_id, embedding, content_hash, model_name, updated_at)
VALUES (%s, %s::vector, %s, %s, NOW())
ON CONFLICT (venue_id) DO UPDATE SET
    embedding = EXCLUDED.embedding,
    content_hash = EXCLUDED.content_hash,
    model_name = EXCLUDED.model_name,
    updated_at = NOW()
"""
DUMP_SQL = "SELECT venue_id, content_hash, model_name, embedding::text FROM venue_embeddings ORDER BY venue_id"


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Plan:
    to_embed: list[tuple[int, str, str]]  # (venue_id, text, hash)
    unchanged: int
    stale_ids: list[int]  # embeddings whose venue no longer exists (CASCADE normally removes them)


def plan_work(venues: list[dict], existing: dict[int, tuple[str, str]], model: str, force: bool = False) -> Plan:
    """Decide which venues need a (re-)embedding. `existing`: venue_id -> (hash, model)."""
    to_embed, unchanged = [], 0
    for v in venues:
        text = et.build_embedding_text(v)
        h = et.content_hash(text)
        if not force and existing.get(v["id"]) == (h, model):
            unchanged += 1
        else:
            to_embed.append((v["id"], text, h))
    live = {v["id"] for v in venues}
    return Plan(to_embed, unchanged, sorted(set(existing) - live))


def parse_vector_text(text: str) -> list[float]:
    """'[0.1,0.2]' (pgvector text output) -> [0.1, 0.2]."""
    return [float(x) for x in text.strip().strip("[]").split(",") if x.strip()]


def embed_texts(client, texts: list[str], *, task_type: str, model: str, dims: int,
                batch_size: int = 25, sleep: float = 2.0, max_requests: int = 20,
                retries: int = 3, _sleep=time.sleep, counter: dict | None = None) -> list[list[float]]:
    """Embed texts in batches. Every API call (including retries) counts against max_requests."""
    from google.genai import types

    counter = counter if counter is not None else {"requests": 0}
    out: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start:start + batch_size]
        for attempt in range(1, retries + 1):
            if counter["requests"] >= max_requests:
                raise BudgetExceeded(f"request budget of {max_requests} reached; stopping before more API calls")
            counter["requests"] += 1
            try:
                resp = client.models.embed_content(
                    model=model, contents=batch,
                    config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=dims),
                )
                vectors = [et.normalize(e.values) for e in resp.embeddings]
                if len(vectors) != len(batch):
                    raise RuntimeError(f"expected {len(batch)} embeddings, got {len(vectors)}")
                out.extend(vectors)
                break
            except BudgetExceeded:
                raise
            except Exception as e:  # noqa: BLE001 - retry any transient API error
                print(f"  batch {start // batch_size + 1}: attempt {attempt}/{retries} failed: {type(e).__name__}: {e}")
                if attempt == retries:
                    raise
                _sleep(sleep * 2 ** attempt)  # exponential backoff
        if start + batch_size < len(texts):
            _sleep(sleep)
    return out


def write_parquet(rows: list[tuple], path: Path) -> None:
    import pandas as pd

    df = pd.DataFrame(
        [{"venue_id": r[0], "content_hash": r[1], "model_name": r[2], "embedding": parse_vector_text(r[3])} for r in rows]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="show the plan; no API calls, no writes")
    parser.add_argument("--force", action="store_true", help="re-embed every venue")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    parser.add_argument("--batch-size", type=int, default=25)
    parser.add_argument("--sleep", type=float, default=2.0, help="seconds between batches")
    parser.add_argument("--max-requests", type=int, default=20, help="hard cap on Gemini API calls")
    parser.add_argument("--out", type=Path, default=ML_DIR / "data" / "embeddings.parquet")
    args = parser.parse_args()

    import psycopg
    from export_data import describe_target, get_dev_url

    dev_url = get_dev_url()  # loads ml/.env, refuses prod
    print(f"Target: {describe_target(dev_url)}  (DEV branch; writes only to venue_embeddings)")
    print(f"Model: {et.EMBEDDING_MODEL}, dimensions: {et.EMBEDDING_DIMENSIONS}")

    with psycopg.connect(dev_url, prepare_threshold=None) as conn:
        with conn.cursor() as cur:
            cur.execute(VENUES_SQL)
            cols = [d.name for d in cur.description]
            venues = [dict(zip(cols, row)) for row in cur.fetchall()]
            try:
                cur.execute(EXISTING_SQL)
            except psycopg.errors.UndefinedTable:
                conn.rollback()
                sys.exit("Table venue_embeddings does not exist. Run backend/migration-pgvector.sql on the DEV branch first.")
            existing = {r[0]: (r[1], r[2]) for r in cur.fetchall()}

        plan = plan_work(venues, existing, et.EMBEDDING_MODEL, args.force)
        n_req = -(-len(plan.to_embed) // args.batch_size)
        total_chars = sum(len(t) for _, t, _ in plan.to_embed)
        print(f"Venues: {len(venues)} | up to date: {plan.unchanged} | to embed: {len(plan.to_embed)} "
              f"(~{total_chars // 4} tokens, {n_req} API request(s))")
        if plan.stale_ids:
            print(f"Note: embeddings for deleted venues present: {plan.stale_ids}")
        if args.dry_run:
            print("Dry run: nothing sent, nothing written.")
            return

        if plan.to_embed:
            if n_req > args.max_requests:
                sys.exit(f"Needs {n_req} requests, --max-requests is {args.max_requests}. Raise it deliberately.")
            api_key = os.environ.get("GEMINI_API_KEY")
            if not api_key:
                sys.exit("GEMINI_API_KEY is not set (put it in ml/.env).")
            if not args.yes and input("Send these texts to Gemini and write to the DEV database? [y/N] ").lower() != "y":
                sys.exit("Cancelled.")
            from google import genai

            import budget

            try:
                budget.check(n_req)             # persistent cap for the whole dev-run (default 300)
            except budget.BudgetExceeded as e:
                sys.exit(str(e))
            client = genai.Client(api_key=api_key)
            counter = {"requests": 0}
            try:
                vectors = embed_texts(
                    client, [t for _, t, _ in plan.to_embed], task_type=et.TASK_DOCUMENT,
                    model=et.EMBEDDING_MODEL, dims=et.EMBEDDING_DIMENSIONS,
                    batch_size=args.batch_size, sleep=args.sleep, max_requests=args.max_requests, counter=counter,
                )
            finally:
                used = budget.record(counter["requests"], "build_embeddings")
                print(f"Gemini requests: {counter['requests']} now, {used} of {budget.status()['cap']} in total.")
            with conn.cursor() as cur:
                for (vid, _, h), vec in zip(plan.to_embed, vectors):
                    cur.execute(UPSERT_SQL, (vid, et.vector_literal(vec), h, et.EMBEDDING_MODEL))
            conn.commit()
            print(f"Upserted {len(vectors)} embedding(s).")
        else:
            print("Nothing to embed.")

        with conn.cursor() as cur:
            cur.execute(DUMP_SQL)
            rows = cur.fetchall()
        conn.rollback()

    write_parquet(rows, args.out)
    print(f"Cache for the notebook: {args.out} ({len(rows)} rows)")
    if len(rows) != len(venues):
        print(f"WARNING: {len(venues)} venues but {len(rows)} embeddings.")


if __name__ == "__main__":
    main()
