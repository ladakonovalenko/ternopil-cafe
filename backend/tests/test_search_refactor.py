"""Страховка після виносу run_llm_search: поточний POST /search поводиться як раніше."""
import json
from types import SimpleNamespace

import httpx
import pytest

import app.main as main_module
from app.routers import search


class FakeConn:
    async def fetch(self, sql, *args):
        return [{"id": 1, "name": "Кава Центр", "category": "кав'ярня", "district": "Центр",
                 "tags": ["кава"], "description": "d", "address": "a", "price_level": "$$"}]

    async def close(self):
        pass


@pytest.fixture
def wired(monkeypatch):
    search._CACHE.clear()
    calls = {"gen": 0, "rate": 0}

    async def rate(request):
        calls["rate"] += 1

    async def conn():
        return FakeConn()

    def generate(model, contents):
        calls["gen"] += 1
        calls["prompt"] = contents
        return SimpleNamespace(text=json.dumps([{"venue_id": 1, "name": "Кава Центр", "reason": "кава"}]))

    monkeypatch.setattr(search, "check_rate_limit", rate)
    monkeypatch.setattr(search, "get_connection", conn)
    monkeypatch.setattr(search.client.models, "generate_content", generate)
    return calls


async def _post(q):
    transport = httpx.ASGITransport(app=main_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.post("/search", json={"query": q})


async def test_post_search_unchanged(wired):
    r = await _post("де кава")
    assert r.status_code == 200
    assert r.json() == {"results": [{"venue_id": 1, "name": "Кава Центр", "reason": "кава"}]}
    assert "Запит користувача: де кава" in wired["prompt"]
    assert wired["rate"] == 1


async def test_post_search_still_caches(wired):
    await _post("де кава")
    await _post("Де кава ")
    assert wired["gen"] == 1
    assert wired["rate"] == 2  # ліміт рахується на кожен запит, навіть закешований
