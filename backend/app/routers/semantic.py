"""GET /search/semantic — семантичний пошук (retrieval) і RAG-режим.

Увімкнено лише за прапором SEMANTIC_SEARCH_ENABLED=true (за замовчуванням вимкнено —
тоді ендпоінт відповідає 404, ніби його не існує).

Що саме покриває фолбек на поточний пошук:
  * помилка виклику Gemini для ембедингу запиту (квота, мережа, 5xx);
  * проблеми pgvector: розширення/таблиця відсутні, помилка SQL, порожня venue_embeddings.
Чого фолбек НЕ покриває: якщо недоступна сама БД — відповідь 500 (так само, як у старому
POST /search; перевірка rate-limit теж ходить у БД). Якщо Gemini повністю лежить, фолбек
(він теж викликає Gemini) завершиться тією ж помилкою 503/502, що й старий пошук.
У режимі rag помилка ГЕНЕРАЦІЇ не фолбечить, а віддає чистий retrieval (source="semantic").

Потік даних:
  запит → ембединг (RETRIEVAL_QUERY) → pgvector top-k за косинусною відстанню
        → [mode=rag] Gemini пише пояснення ЛИШЕ для знайдених k закладів
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from google.genai import types
from pydantic import BaseModel

from app import embedding_text as et
from app.database import get_connection
from app.routers import search as search_module

router = APIRouter(prefix="/search", tags=["search"])

GENERATION_MODEL = "gemini-3.1-flash-lite"  # та сама модель, що й у поточному пошуку
MAX_K = 10

# Кеш на 5 хвилин, як і в поточному пошуку (той самий компроміс: працює, поки
# serverless-контейнер "теплий"; гірший сценарій — зайвий виклик, а не діра в захисті).
_CACHE: dict[tuple, dict] = {}
_CACHE_TTL_SECONDS = 5 * 60


class SemanticItem(BaseModel):
    venue_id: int
    name: str
    reason: str = ""
    score: float | None = None  # косинусна схожість 0..1; None у фолбеку


class SemanticResponse(BaseModel):
    results: list[SemanticItem]
    source: Literal["semantic", "semantic_rag", "fallback"]


def is_enabled() -> bool:
    # Читаємо на кожен запит (а не при імпорті): прапор можна змінити без зміни коду,
    # а тести — перемикати його через monkeypatch.setenv.
    return os.environ.get("SEMANTIC_SEARCH_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def _embed_query_sync(text: str) -> list[float]:
    response = search_module.client.models.embed_content(
        model=et.EMBEDDING_MODEL,
        contents=[text],
        config=types.EmbedContentConfig(
            task_type=et.TASK_QUERY,
            output_dimensionality=et.EMBEDDING_DIMENSIONS,
        ),
    )
    return et.normalize(response.embeddings[0].values)


async def embed_query(text: str) -> list[float]:
    # SDK синхронний — виносимо в потік, щоб не блокувати event loop.
    return await asyncio.to_thread(_embed_query_sync, text)


def _generate_sync(prompt: str) -> str:
    return search_module.client.models.generate_content(
        model=GENERATION_MODEL, contents=prompt
    ).text


async def generate_text(prompt: str) -> str:
    return await asyncio.to_thread(_generate_sync, prompt)


RAG_PROMPT = """\
Ти — асистент сайту закладів Тернополя. Нижче — ЛИШЕ заклади, знайдені семантичним пошуком
за запитом користувача (вони вже відібрані за змістом). Вибери з них ті, що справді підходять
до запиту, і для кожного коротко (1 речення) поясни чому. Використовуй ТІЛЬКИ дані зі списку,
нічого не вигадуй. Якщо запит згадує район — не пропонуй заклади з іншого району.
Якщо жоден не підходить — поверни [].

Поверни ВИКЛЮЧНО JSON-масив (без markdown):
[{"venue_id": 3, "reason": "..."}]
"""


def parse_rag_answer(raw: str, allowed_ids: set[int]) -> list[tuple[int, str]]:
    """Розбирає відповідь моделі і ВІДКИДАЄ id, яких не було серед знайдених —
    так модель фізично не може порекомендувати вигаданий заклад."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    parsed = json.loads(raw)
    out: list[tuple[int, str]] = []
    seen: set[int] = set()
    for item in parsed:
        vid = int(item["venue_id"])
        if vid in allowed_ids and vid not in seen:
            seen.add(vid)
            out.append((vid, str(item.get("reason", "")).strip()))
    return out


async def _retrieve(query_vec: list[float], k: int) -> list[dict]:
    conn = await get_connection()
    try:
        rows = await conn.fetch(et.SEARCH_SQL, et.vector_literal(query_vec), k, et.EMBEDDING_MODEL)
    finally:
        await conn.close()
    return [dict(r) for r in rows]


async def _apply_rag(query: str, rows: list[dict]) -> list[SemanticItem] | None:
    """None, якщо RAG не вдався — тоді віддаємо чистий retrieval."""
    context = json.dumps(
        [{k: r[k] for k in ("id", "name", "category", "district", "tags", "description", "address", "price_level")}
         for r in rows],
        ensure_ascii=False, default=str,
    )
    prompt = f"{RAG_PROMPT}\n\nЗнайдені заклади:\n{context}\n\nЗапит користувача: {query}"
    try:
        raw = await generate_text(prompt)
        picked = parse_rag_answer(raw, {r["id"] for r in rows})
    except Exception as e:  # noqa: BLE001 — будь-яка проблема генерації не повинна ламати пошук
        print(f"[semantic] RAG generation failed, using plain retrieval: {type(e).__name__}: {e}")
        return None
    by_id = {r["id"]: r for r in rows}
    # name і score беремо з БД, а не з відповіді моделі.
    return [
        SemanticItem(venue_id=vid, name=by_id[vid]["name"], reason=reason, score=float(by_id[vid]["score"]))
        for vid, reason in picked
    ]


@router.get("/semantic", response_model=SemanticResponse)
async def semantic_search(
    request: Request,
    q: str = Query(min_length=1, max_length=500),
    k: int = Query(default=5, ge=1, le=MAX_K),
    mode: Literal["retrieve", "rag"] = "retrieve",
):
    if not is_enabled():
        raise HTTPException(status_code=404, detail="Not Found")

    await search_module.check_rate_limit(request)  # спільний ліміт 10/хв з поточним пошуком

    cache_key = (q.strip().lower(), k, mode)
    cached = _CACHE.get(cache_key)
    if cached and (time.time() - cached["ts"]) < _CACHE_TTL_SECONDS:
        return cached["response"]

    try:
        query_vec = await embed_query(q)
        rows = await _retrieve(query_vec, k)
        if not rows:
            raise RuntimeError("venue_embeddings is empty or has no rows for this model")
    except Exception as e:  # noqa: BLE001
        # Ембединг не вдався / pgvector не встановлено / таблиця порожня → поточний пошук.
        # (Якщо БД недоступна, run_llm_search нижче теж впаде → 500, як у старому /search.)
        print(f"[semantic] falling back to LLM search: {type(e).__name__}: {e}")
        results = await search_module.run_llm_search(q)
        return SemanticResponse(
            results=[SemanticItem(venue_id=r.venue_id, name=r.name, reason=r.reason) for r in results],
            source="fallback",
        )

    items: list[SemanticItem] | None = None
    source = "semantic"
    if mode == "rag":
        items = await _apply_rag(q, rows)
        if items:
            source = "semantic_rag"
    if not items:
        items = [SemanticItem(venue_id=r["id"], name=r["name"], score=float(r["score"])) for r in rows]
        source = "semantic"

    response = SemanticResponse(results=items, source=source)
    _CACHE[cache_key] = {"response": response, "ts": time.time()}
    return response
