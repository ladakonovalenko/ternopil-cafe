"""Ендпоінт /search/semantic проти СПРАВЖНЬОГО Postgres з pgvector (пропускається без ML_TEST_DATABASE_URL).

Те саме, що ml/tests/test_pgvector_integration.py, але на рівні HTTP: реальна міграція, реальний SQL
через asyncpg, реальний порядок результатів. Підмінено лише виклики Gemini та rate-limit.
Працює в одноразовій схемі `apipgv_<random>` (видаляється в кінці); справжні таблиці не чіпає.
Використовуй пряме (не pooled) підключення — search_path зберігається на сесію.
"""
import os
import uuid
from pathlib import Path

import asyncpg
import httpx
import pytest

import app.main as main_module
from app import embedding_text as et
from app.routers import search, semantic

URL = os.environ.get("ML_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="ML_TEST_DATABASE_URL not set")

MIGRATION = (Path(__file__).resolve().parents[1] / "migration-pgvector.sql").read_text(encoding="utf-8")
DIM = et.EMBEDDING_DIMENSIONS


def unit(*head):
    return et.normalize(list(head) + [0.0] * (DIM - len(head)))


@pytest.fixture
async def schema(monkeypatch):
    name = f"apipgv_{uuid.uuid4().hex[:8]}"
    admin = await asyncpg.connect(URL, statement_cache_size=0)
    await admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
    await admin.execute(f"CREATE SCHEMA {name}")
    await admin.execute(f"SET search_path = {name}, public")
    await admin.execute(
        "CREATE TABLE venues (id SERIAL PRIMARY KEY, name TEXT, category TEXT, district TEXT, tags TEXT[],"
        " description TEXT, address TEXT, price_level TEXT)")
    await admin.execute(
        "INSERT INTO venues (name, category, district, tags, description, address, price_level) VALUES"
        " ('Кава', 'кав''ярня', 'Центр', '{кава}', 'd1', 'a1', '$'),"
        " ('Піца', 'ресторан', 'Центр', '{піца}', 'd2', 'a2', '$$'),"
        " ('Бар', 'бар', 'Схід', '{коктейлі}', 'd3', 'a3', '$$')")
    await admin.execute(MIGRATION)
    for vid, vec in {1: unit(1, 0), 2: unit(0, 1), 3: unit(1, 1)}.items():
        await admin.execute(
            "INSERT INTO venue_embeddings (venue_id, embedding, content_hash, model_name) VALUES ($1, $2::text::vector, $3, $4)",
            vid, et.vector_literal(vec), f"h{vid}", et.EMBEDDING_MODEL)

    async def conn_in_schema():
        c = await asyncpg.connect(URL, statement_cache_size=0)
        await c.execute(f"SET search_path = {name}, public")
        return c

    async def fake_embed(text):
        return unit(1, 0.2)

    async def noop(request):
        return None

    monkeypatch.setenv("SEMANTIC_SEARCH_ENABLED", "true")
    monkeypatch.setattr(semantic, "get_connection", conn_in_schema)
    monkeypatch.setattr(semantic, "embed_query", fake_embed)
    monkeypatch.setattr(search, "check_rate_limit", noop)
    semantic._CACHE.clear()
    yield name
    await admin.execute(f"DROP SCHEMA {name} CASCADE")
    await admin.close()


async def _get(**params):
    transport = httpx.ASGITransport(app=main_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.get("/search/semantic", params=params)


async def test_endpoint_returns_real_pgvector_neighbours_in_order(schema):
    r = await _get(q="кава зранку", k=3)
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "semantic"
    assert [x["venue_id"] for x in body["results"]] == [1, 3, 2]
    assert [x["name"] for x in body["results"]] == ["Кава", "Бар", "Піца"]
    assert body["results"][0]["score"] > body["results"][1]["score"] > body["results"][2]["score"]


async def test_k_limits_rows(schema):
    r = await _get(q="кава", k=1)
    assert [x["venue_id"] for x in r.json()["results"]] == [1]
