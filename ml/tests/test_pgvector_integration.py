"""Integration tests against a REAL Postgres with pgvector (skipped unless ML_TEST_DATABASE_URL is set).

What is verified, with the real files from the repo:
  * backend/migration-pgvector.sql runs (twice - it must be idempotent) and creates the HNSW cosine index;
  * build_embeddings.UPSERT_SQL / DUMP_SQL round-trip vectors;
  * the API's SEARCH_SQL really works through *asyncpg* with the vector passed as a text literal
    (`$1::text::vector`), returns neighbours in the right order with the right score, and respects model_name;
  * ON DELETE CASCADE removes embeddings of deleted venues.

Safety: everything happens in a throw-away schema `mlpgv_<random>` that is dropped at the end, and the search_path points
at that schema, so the real `venues` / `venue_embeddings` tables are never touched. The only database-wide effect is
`CREATE EXTENSION IF NOT EXISTS vector`, which the real migration does anyway.
Use a DIRECT (non-pooled) connection string: pgbouncer-style poolers do not keep session settings such as search_path.
"""
from __future__ import annotations

import asyncio
import math
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")
asyncpg = pytest.importorskip("asyncpg")

import build_embeddings as be  # noqa: E402

URL = os.environ.get("ML_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="ML_TEST_DATABASE_URL not set")

MIGRATION = (be.REPO_DIR / "backend" / "migration-pgvector.sql").read_text(encoding="utf-8")
DIM = be.et.EMBEDDING_DIMENSIONS
MODEL = be.et.EMBEDDING_MODEL


def unit_vec(*head: float) -> list[float]:
    """A DIM-dimensional unit vector whose first coordinates are `head` (rest zero)."""
    v = list(head) + [0.0] * (DIM - len(head))
    return be.et.normalize(v)


@pytest.fixture(scope="module")
def schema():
    name = f"mlpgv_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
        admin.execute(f"CREATE SCHEMA {name}")
        admin.execute(f"SET search_path = {name}, public")
        admin.execute(
            "CREATE TABLE venues (id SERIAL PRIMARY KEY, name TEXT, category TEXT, district TEXT, tags TEXT[],"
            " description TEXT, address TEXT, price_level TEXT)")
        admin.execute(
            "INSERT INTO venues (name, category, district, tags, description, address, price_level) VALUES"
            " ('Кава', 'кав''ярня', 'Центр', '{кава}', 'd1', 'a1', '$'),"
            " ('Піца', 'ресторан', 'Центр', '{піца}', 'd2', 'a2', '$$'),"
            " ('Бар',  'бар',      'Схід',  '{коктейлі}', 'd3', 'a3', '$$')")
        admin.execute(MIGRATION)  # the REAL migration, inside the throw-away schema
    yield name
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f"DROP SCHEMA {name} CASCADE")


def pg(schema):
    return psycopg.connect(URL, autocommit=True, prepare_threshold=None, options=f"-c search_path={schema},public")


async def aconn(schema):
    conn = await asyncpg.connect(URL, statement_cache_size=0)
    await conn.execute(f"SET search_path = {schema}, public")
    return conn


def seed(schema):
    vecs = {1: unit_vec(1, 0), 2: unit_vec(0, 1), 3: unit_vec(1, 1)}
    with pg(schema) as c:
        for vid, v in vecs.items():
            c.execute(be.UPSERT_SQL, (vid, be.et.vector_literal(v), f"hash{vid}", MODEL))
    return vecs


def test_migration_is_idempotent_and_creates_hnsw_cosine_index(schema):
    with pg(schema) as c:
        c.execute(MIGRATION)  # second run must not fail
        idx = c.execute("SELECT indexdef FROM pg_indexes WHERE schemaname = %s AND tablename = 'venue_embeddings'",
                        (schema,)).fetchall()
    defs = " ".join(r[0] for r in idx)
    assert "hnsw" in defs and "vector_cosine_ops" in defs


def test_upsert_and_dump_roundtrip_and_update(schema):
    vecs = seed(schema)
    with pg(schema) as c:
        rows = c.execute(be.DUMP_SQL).fetchall()
        assert [r[0] for r in rows] == [1, 2, 3]
        back = be.parse_vector_text(rows[2][3])
        assert len(back) == DIM and back[:2] == pytest.approx(vecs[3][:2], abs=1e-5)
        # same venue again with a new hash -> UPDATE, not a duplicate / error
        c.execute(be.UPSERT_SQL, (1, be.et.vector_literal(vecs[1]), "new-hash", MODEL))
        assert c.execute("SELECT content_hash FROM venue_embeddings WHERE venue_id = 1").fetchone()[0] == "new-hash"
        assert c.execute("SELECT count(*) FROM venue_embeddings").fetchone()[0] == 3


def test_search_sql_via_asyncpg_orders_by_cosine_and_scores_correctly(schema):
    seed(schema)
    q = unit_vec(1, 0.2)

    async def run():
        conn = await aconn(schema)
        try:
            return await conn.fetch(be.et.SEARCH_SQL, be.et.vector_literal(q), 3, MODEL)
        finally:
            await conn.close()

    rows = asyncio.run(run())
    assert [r["id"] for r in rows] == [1, 3, 2]  # (1,0) is closest to (1,0.2), then (1,1), then (0,1)
    expected = sum(a * b for a, b in zip(q, unit_vec(1, 0)))
    assert float(rows[0]["score"]) == pytest.approx(expected, abs=1e-5)
    assert all(0 <= float(r["score"]) <= 1 for r in rows)
    assert math.isclose(float(rows[0]["score"]), 1 - (1 - expected), abs_tol=1e-5)


def test_search_sql_filters_by_model_name(schema):
    seed(schema)

    async def run(model):
        conn = await aconn(schema)
        try:
            return await conn.fetch(be.et.SEARCH_SQL, be.et.vector_literal(unit_vec(1, 0)), 3, model)
        finally:
            await conn.close()

    assert asyncio.run(run("some-other-model")) == []


def test_deleting_a_venue_cascades_to_its_embedding(schema):
    seed(schema)
    with pg(schema) as c:
        c.execute("DELETE FROM venues WHERE id = 2")
        left = [r[0] for r in c.execute("SELECT venue_id FROM venue_embeddings ORDER BY 1").fetchall()]
    assert left == [1, 3]
