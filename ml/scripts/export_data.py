"""Read-only export of TernopilCafes data for analysis (Phase 0).

What it does
------------
Reads the *development* Neon branch (never production) and writes three CSV
files plus a manifest into ml/data/ (git-ignored):

    venues.csv           one row per venue (tags joined with "|")
    reviews.csv          one row per review: NO author name, NO ip_hash,
                         NO edit_token; comment text is scrubbed
    page_views_hourly.csv  hourly aggregates: hour (UTC) x page key ->
                         views, unique visitors. No raw hashes leave the DB.
    export_manifest.json counts + timestamp (for reproducibility)

Safety rules enforced in code (not just promised in a README)
--------------------------------------------------------------
1. Only DEV_DATABASE_URL is read. DATABASE_URL (production) is never used;
   if both are set and equal, the script aborts.
2. The whole export runs inside a READ ONLY transaction, so Postgres itself
   rejects any INSERT/UPDATE/DELETE/DDL. We also verify that it really is on.
3. Personal columns are never SELECTed. After writing, we re-read every CSV
   header and abort if a forbidden column name slipped in.

Usage (PowerShell, from the repo root, venv active):
    python ml/scripts/export_data.py            # asks for confirmation
    python ml/scripts/export_data.py --yes      # no prompt
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ML_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ML_DIR / "data"

# Columns that must never appear in any exported file.
FORBIDDEN_COLUMNS = {"author_name", "ip_hash", "edit_token", "ip", "email"}

# ---------------------------------------------------------------------------
# Text scrubbing
# ---------------------------------------------------------------------------
# Review comments are free text: people sometimes write phone numbers, links or
# @handles. We mask the obvious patterns. This is best-effort — regexes cannot
# catch e.g. "my name is Olena Koval" — so ml/data/ stays git-ignored anyway.
# Order matters: e-mails must be masked before @handles (an e-mail contains "@").
_SCRUB_RULES = [
    (re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE), "<url>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"(?<!\w)@\w{3,}"), "<handle>"),
    # 9+ characters made of digits and separators, e.g. +380 67 123 45 67
    (re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d"), "<phone>"),
]


def scrub_text(text: str | None) -> str:
    """Mask URLs, e-mails, @handles and phone numbers; normalise whitespace."""
    if not text:
        return ""
    for pattern, replacement in _SCRUB_RULES:
        text = pattern.sub(replacement, text)
    # collapse newlines/tabs so every review stays on one CSV line
    return re.sub(r"\s+", " ", text).strip()


def contains_pii_pattern(text: str | None) -> bool:
    """True if any scrub rule would fire (used only for the manifest counter)."""
    return bool(text) and any(p.search(text) for p, _ in _SCRUB_RULES)


# ---------------------------------------------------------------------------
# SQL (all SELECT — the connection is READ ONLY anyway)
# ---------------------------------------------------------------------------
VENUES_SQL = """
SELECT id, name, category, district,
       COALESCE(array_to_string(tags, '|'), '') AS tags,
       description, address, lat, lng, price_level, working_hours,
       COALESCE(cardinality(image_urls), 0) AS n_images,
       avg_rating, reviews_count, created_at
FROM venues
ORDER BY id
"""

# author_name, ip_hash and edit_token are deliberately NOT selected.
REVIEWS_SQL = """
SELECT id AS review_id, venue_id, rating, comment, created_at
FROM reviews
ORDER BY id
"""

# Page key is derived inside SQL so that "unique visitors" is an exact
# COUNT(DISTINCT ip_hash) per (hour, page_key) — summing distincts after the
# fact would double count. ip_hash itself is never returned.
PAGE_VIEWS_SQL = """
WITH pv AS (
    SELECT created_at,
           ip_hash,
           CASE
               WHEN path ~ '[?&]venue=[0-9]+'
                   THEN 'venue:' || substring(path from '[?&]venue=([0-9]+)')
               WHEN path ~ '[?&]admin' THEN 'admin'
               WHEN path ~ '^/?($|\\?)' THEN 'home'
               ELSE 'other'
           END AS page_key
    FROM page_views
)
SELECT date_trunc('hour', created_at) AS hour_utc,
       page_key,
       COUNT(*) AS views,
       COUNT(DISTINCT ip_hash) AS visitors
FROM pv
GROUP BY 1, 2
ORDER BY 1, 2
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def describe_target(url: str) -> str:
    """Host + database name only — never the user or the password."""
    parsed = urlparse(url)
    return f"{parsed.hostname}/{parsed.path.lstrip('/')}"


def get_dev_url() -> str:
    """Load DEV_DATABASE_URL from ml/.env and refuse anything that looks like prod."""
    from dotenv import load_dotenv

    load_dotenv(ML_DIR / ".env")
    dev_url = os.environ.get("DEV_DATABASE_URL")
    if not dev_url:
        sys.exit(
            "DEV_DATABASE_URL is not set. Copy ml/.env.example to ml/.env and "
            "paste the connection string of your Neon DEV branch."
        )
    prod_url = os.environ.get("DATABASE_URL")
    if prod_url and prod_url == dev_url:
        sys.exit(
            "DEV_DATABASE_URL equals DATABASE_URL (production). Refusing to run. "
            "Create a Neon branch and use its connection string."
        )
    return dev_url


def write_csv(path: Path, header: list[str], rows) -> int:
    """Write rows to CSV (UTF-8, no BOM) and return how many were written."""
    count = 0
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def assert_no_forbidden_columns(paths: list[Path]) -> None:
    """Last line of defence: re-read each CSV header and check it."""
    for path in paths:
        with path.open(encoding="utf-8", newline="") as f:
            header = next(csv.reader(f))
        leaked = FORBIDDEN_COLUMNS.intersection(h.lower() for h in header)
        if leaked:
            raise RuntimeError(f"{path.name} contains forbidden columns: {sorted(leaked)}")


def iso(value) -> str:
    return value.isoformat() if value is not None else ""


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def export_all(conn, out_dir: Path) -> dict:
    """Run the three SELECTs on an already READ ONLY connection and write files."""
    out_dir.mkdir(parents=True, exist_ok=True)

    with conn.cursor() as cur:
        # SET LOCAL works inside a transaction and — unlike a connection
        # "options" parameter — is accepted by Neon's pooled (pgbouncer) endpoint.
        cur.execute("SET LOCAL TIME ZONE 'UTC'")
        cur.execute("SHOW transaction_read_only")
        if cur.fetchone()[0] != "on":
            raise RuntimeError("Connection is not read-only — aborting.")

        # --- venues ---
        cur.execute(VENUES_SQL)
        venue_header = [d.name for d in cur.description]
        venue_rows = [
            [iso(v) if isinstance(v, datetime) else ("" if v is None else v) for v in row]
            for row in cur.fetchall()
        ]

        # --- reviews (comment is scrubbed) ---
        cur.execute(REVIEWS_SQL)
        review_header = [d.name for d in cur.description]
        review_rows, scrubbed = [], 0
        for review_id, venue_id, rating, comment, created_at in cur.fetchall():
            clean = scrub_text(comment)
            if contains_pii_pattern(comment):
                scrubbed += 1
            review_rows.append([review_id, venue_id, rating, clean, iso(created_at)])

        # --- page views (hourly aggregates) ---
        cur.execute(PAGE_VIEWS_SQL)
        pv_header = [d.name for d in cur.description]
        pv_rows = [[iso(h), key, views, visitors] for h, key, views, visitors in cur.fetchall()]

    venues_path = out_dir / "venues.csv"
    reviews_path = out_dir / "reviews.csv"
    pv_path = out_dir / "page_views_hourly.csv"
    n_venues = write_csv(venues_path, venue_header, venue_rows)
    n_reviews = write_csv(reviews_path, review_header, review_rows)
    n_pv = write_csv(pv_path, pv_header, pv_rows)
    assert_no_forbidden_columns([venues_path, reviews_path, pv_path])

    manifest = {
        "exported_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rows": {"venues": n_venues, "reviews": n_reviews, "page_views_hourly": n_pv},
        "venues_with_reviews": len({r[1] for r in review_rows}),
        "comments_changed_by_scrubbing": scrubbed,
        "first_hour_utc": pv_rows[0][0] if pv_rows else None,
        "last_hour_utc": pv_rows[-1][0] if pv_rows else None,
    }
    (out_dir / "export_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="output directory")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args()

    import psycopg

    dev_url = get_dev_url()
    print(f"Target: {describe_target(dev_url)}  (read-only export)")
    if not args.yes and input("This should be your DEV branch. Continue? [y/N] ").lower() != "y":
        sys.exit("Cancelled.")

    # prepare_threshold=None: no server-side prepared statements — they are
    # unreliable behind pgbouncer (same reason the backend uses
    # statement_cache_size=0 with asyncpg).
    with psycopg.connect(dev_url, prepare_threshold=None) as conn:
        conn.read_only = True  # next transaction starts as BEGIN READ ONLY
        manifest = export_all(conn, args.out)
        conn.rollback()  # nothing to commit; end the read-only transaction cleanly

    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"Files written to {args.out}")


if __name__ == "__main__":
    main()
