"""Тести /search/semantic — повністю офлайн: ні Gemini, ні Neon, ні pgvector.

Справжній SQL з `<=>` тут не виконується (у тестовому оточенні немає pgvector) —
замість цього підміняємо get_connection на фейк, що повертає готові рядки, і
перевіряємо логіку навколо: прапор, фолбек, фільтрацію вигаданих id, кеш.
"""
import json

import httpx
import pytest

import app.main as main_module
from app.models import SearchResultItem
from app.routers import search, semantic

ROWS = [
    {"id": 1, "name": "Кава Центр", "category": "кав'ярня", "district": "Центр", "tags": ["кава"],
     "description": "Кава", "address": "вул. А", "price_level": "$$", "score": 0.91},
    {"id": 2, "name": "Піца Дім", "category": "ресторан", "district": "Дружба", "tags": ["піца"],
     "description": "Піца", "address": "вул. Б", "price_level": "$$", "score": 0.55},
]


class FakeConn:
    def __init__(self, rows, error=None):
        self.rows, self.error, self.calls = rows, error, []

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        if self.error:
            raise self.error
        return self.rows

    async def close(self):
        pass


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("SEMANTIC_SEARCH_ENABLED", "true")
    semantic._CACHE.clear()

    async def _noop(request):
        return None

    monkeypatch.setattr(search, "check_rate_limit", _noop)


@pytest.fixture
def stubs(monkeypatch, enabled):
    """Підміняє всі зовнішні виклики; повертає лічильники викликів."""
    state = {"embed": 0, "generate": 0, "fallback": 0, "conn": FakeConn(ROWS), "gen_text": "[]"}

    async def fake_embed(text):
        state["embed"] += 1
        return [0.1] * 768

    async def fake_generate(prompt):
        state["generate"] += 1
        state["prompt"] = prompt
        return state["gen_text"]

    async def fake_conn():
        return state["conn"]

    async def fake_fallback(query):
        state["fallback"] += 1
        return [SearchResultItem(venue_id=7, name="Фолбек", reason="старий пошук")]

    monkeypatch.setattr(semantic, "embed_query", fake_embed)
    monkeypatch.setattr(semantic, "generate_text", fake_generate)
    monkeypatch.setattr(semantic, "get_connection", fake_conn)
    monkeypatch.setattr(search, "run_llm_search", fake_fallback)
    return state


async def _get(path, **params):
    transport = httpx.ASGITransport(app=main_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.get(path, params=params)


# ---------- прапор ----------

async def test_flag_off_by_default_returns_404(monkeypatch):
    monkeypatch.delenv("SEMANTIC_SEARCH_ENABLED", raising=False)
    r = await _get("/search/semantic", q="кава")
    assert r.status_code == 404


async def test_flag_off_does_not_touch_embedding_or_db(monkeypatch):
    monkeypatch.setenv("SEMANTIC_SEARCH_ENABLED", "false")

    async def boom(*a, **k):
        raise AssertionError("must not be called when the flag is off")

    monkeypatch.setattr(semantic, "embed_query", boom)
    monkeypatch.setattr(semantic, "get_connection", boom)
    assert (await _get("/search/semantic", q="кава")).status_code == 404


async def test_existing_endpoints_unaffected_by_flag(monkeypatch):
    monkeypatch.delenv("SEMANTIC_SEARCH_ENABLED", raising=False)
    assert (await _get("/health")).status_code == 200


# ---------- retrieval ----------

async def test_retrieve_returns_ranked_results_with_scores(stubs):
    r = await _get("/search/semantic", q="де випити кави", k=2)
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "semantic"
    assert [x["venue_id"] for x in body["results"]] == [1, 2]
    assert body["results"][0]["score"] == pytest.approx(0.91)
    assert stubs["generate"] == 0  # у режимі retrieve LLM не викликається


async def test_vector_is_sent_as_text_literal_with_k_and_model(stubs):
    await _get("/search/semantic", q="кава", k=3)
    sql, args = stubs["conn"].calls[0]
    assert "$1::text::vector" in sql
    assert args[0].startswith("[") and args[0].endswith("]")
    assert args[1] == 3
    assert args[2] == semantic.et.EMBEDDING_MODEL


async def test_k_is_validated(stubs):
    assert (await _get("/search/semantic", q="кава", k=0)).status_code == 422
    assert (await _get("/search/semantic", q="кава", k=999)).status_code == 422
    assert (await _get("/search/semantic", q="")).status_code == 422


async def test_second_identical_request_is_served_from_cache(stubs):
    await _get("/search/semantic", q="Кава", k=2)
    await _get("/search/semantic", q="  кава ", k=2)
    assert stubs["embed"] == 1


# ---------- фолбек ----------

async def test_falls_back_when_embedding_fails(stubs, monkeypatch):
    async def broken(text):
        raise RuntimeError("gemini down")

    monkeypatch.setattr(semantic, "embed_query", broken)
    r = await _get("/search/semantic", q="кава")
    assert r.status_code == 200
    assert r.json()["source"] == "fallback"
    assert r.json()["results"][0]["venue_id"] == 7
    assert stubs["fallback"] == 1


async def test_falls_back_when_pgvector_missing(stubs):
    stubs["conn"] = FakeConn([], error=RuntimeError('type "vector" does not exist'))
    r = await _get("/search/semantic", q="кава")
    assert r.json()["source"] == "fallback"


async def test_falls_back_when_embeddings_table_is_empty(stubs):
    stubs["conn"] = FakeConn([])
    r = await _get("/search/semantic", q="кава")
    assert r.json()["source"] == "fallback"


async def test_fallback_result_is_not_cached(stubs):
    stubs["conn"] = FakeConn([])
    await _get("/search/semantic", q="кава")
    stubs["conn"] = FakeConn(ROWS)  # pgvector "ожив"
    r = await _get("/search/semantic", q="кава")
    assert r.json()["source"] == "semantic"


# ---------- RAG ----------

async def test_rag_uses_only_retrieved_venues_in_prompt(stubs):
    stubs["gen_text"] = json.dumps([{"venue_id": 1, "reason": "Є кава."}])
    await _get("/search/semantic", q="кава", mode="rag")
    assert "Кава Центр" in stubs["prompt"] and "Піца Дім" in stubs["prompt"]


async def test_rag_drops_hallucinated_ids_and_takes_names_from_db(stubs):
    stubs["gen_text"] = json.dumps([
        {"venue_id": 999, "reason": "вигаданий заклад"},
        {"venue_id": 1, "reason": "Є кава.", "name": "Підроблена назва"},
    ])
    r = await _get("/search/semantic", q="кава", mode="rag")
    body = r.json()
    assert body["source"] == "semantic_rag"
    assert [x["venue_id"] for x in body["results"]] == [1]
    assert body["results"][0]["name"] == "Кава Центр"
    assert body["results"][0]["reason"] == "Є кава."


async def test_rag_strips_markdown_fence(stubs):
    stubs["gen_text"] = "```json\n" + json.dumps([{"venue_id": 2, "reason": "Піца."}]) + "\n```"
    r = await _get("/search/semantic", q="піца", mode="rag")
    assert [x["venue_id"] for x in r.json()["results"]] == [2]


@pytest.mark.parametrize("bad", ["not json at all", "[]", json.dumps([{"venue_id": 999, "reason": "x"}])])
async def test_rag_degrades_to_plain_retrieval_on_bad_generation(stubs, bad):
    stubs["gen_text"] = bad
    r = await _get("/search/semantic", q="кава", mode="rag")
    assert r.status_code == 200
    assert r.json()["source"] == "semantic"
    assert [x["venue_id"] for x in r.json()["results"]] == [1, 2]


async def test_rag_degrades_when_generation_raises(stubs, monkeypatch):
    async def broken(prompt):
        raise RuntimeError("503 overloaded")

    monkeypatch.setattr(semantic, "generate_text", broken)
    r = await _get("/search/semantic", q="кава", mode="rag")
    assert r.json()["source"] == "semantic"


def test_parse_rag_answer_deduplicates():
    out = semantic.parse_rag_answer(
        json.dumps([{"venue_id": 1, "reason": "a"}, {"venue_id": 1, "reason": "b"}]), {1}
    )
    assert out == [(1, "a")]


# ---------- чого фолбек НЕ покриває ----------

async def test_database_down_is_not_masked_by_fallback(stubs, monkeypatch):
    """Недоступна БД: retrieval падає -> фолбек теж ходить у БД і падає -> помилка (500), як у старому /search."""
    async def down():
        raise ConnectionError("database unreachable")

    async def real_fallback_hits_db(query):
        await down()

    monkeypatch.setattr(semantic, "get_connection", down)
    monkeypatch.setattr(search, "run_llm_search", real_fallback_hits_db)
    with pytest.raises(ConnectionError):
        await _get("/search/semantic", q="кава")
    assert stubs["fallback"] == 0  # підміна з fixture не викликалась: ми підставили "справжню" поведінку
