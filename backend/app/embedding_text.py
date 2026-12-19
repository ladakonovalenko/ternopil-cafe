"""Спільна логіка для ембедингів закладів — ЄДИНЕ джерело правди.

Модуль навмисно написаний лише на стандартній бібліотеці (жодних numpy/pandas),
щоб його могли імпортувати і бекенд (Vercel), і скрипт ml/scripts/build_embeddings.py.
Якщо текст для ембедингу будується по-різному при індексації і при пошуку —
вектори "роз'їжджаються" і якість падає непомітно, тому код тут один.
"""
from __future__ import annotations

import hashlib
import math
import os
from typing import Any, Iterable, Mapping, Sequence

# Модель і розмірність — з env, щоб можна було перейти на іншу без правки коду.
# gemini-embedding-001: текст, task_type, Matryoshka-обрізання (128–3072; 768 — рекомендований).
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "gemini-embedding-001")
EMBEDDING_DIMENSIONS = int(os.environ.get("EMBEDDING_DIMENSIONS", "768"))

TASK_DOCUMENT = "RETRIEVAL_DOCUMENT"  # для закладів при індексації
TASK_QUERY = "RETRIEVAL_QUERY"        # для запиту користувача

# $1 — вектор як ТЕКСТ ('[0.1,0.2,...]'), приведений на боці сервера: $1::text::vector.
# Чому текст, а не список: asyncpg не має кодека для типу `vector`, тому Python-список [0.1, 0.2]
# він не прийме (перевірено: DataError "expected str, got list"). Рядок-літерал приймається
# (працює і `$1::vector`, і `$1::text::vector`); подвійне приведення лише робить явним, що параметр —
# текст. Це найпростіше рішення без додаткових залежностей. Альтернатива: pip install pgvector і
# `await pgvector.asyncpg.register_vector(conn)` — тоді можна передавати список/numpy-масив напряму.
SEARCH_SQL = """
SELECT v.id, v.name, v.category, v.district, v.tags, v.description, v.address, v.price_level,
       1 - (e.embedding <=> $1::text::vector) AS score
FROM venue_embeddings e
JOIN venues v ON v.id = e.venue_id
WHERE e.model_name = $3
ORDER BY e.embedding <=> $1::text::vector
LIMIT $2
"""


def build_embedding_text(venue: Mapping[str, Any]) -> str:
    """Текст, який ми перетворюємо на вектор: назва + тип + район + теги + опис.

    Відгуки НЕ включаємо: їх мало (у більшості закладів 0–2) і вони змінюються
    постійно — це б змушувало перераховувати ембединги без користі.
    Ціновий рівень теж ні: "$$" для моделі — майже безглуздий токен.
    """
    tags = venue.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    parts = [
        f"Назва: {(venue.get('name') or '').strip()}",
        f"Тип: {(venue.get('category') or '').strip()}",
    ]
    district = (venue.get("district") or "").strip()
    if district:
        parts.append(f"Район: {district}")
    if tags:
        parts.append("Теги: " + ", ".join(str(t).strip() for t in tags))
    description = (venue.get("description") or "").strip()
    if description:
        parts.append(f"Опис: {description}")
    return "\n".join(parts)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(vec: Sequence[float]) -> list[float]:
    """L2-нормалізація. Після обрізання (MRL) до 768 вимірів Google радить
    нормалізувати вектор; для косинусної відстані це нешкідливо (вона не залежить від масштабу)."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return [float(x) for x in vec]
    return [float(x) / norm for x in vec]


def vector_literal(vec: Iterable[float]) -> str:
    """[0.1,0.2,...] — текстовий формат, який розуміє pgvector."""
    return "[" + ",".join(f"{float(x):.8g}" for x in vec) + "]"
