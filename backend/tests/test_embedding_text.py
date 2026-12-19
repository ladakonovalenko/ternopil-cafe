"""Чисті функції ембедингів — без мережі й без бази."""
import math

from app import embedding_text as et

VENUE = {
    "name": "Кава Центр",
    "category": "кав'ярня",
    "district": "Центр",
    "tags": ["кава", "десерти"],
    "description": "Затишне місце з авторською кавою.",
}


def test_text_contains_all_semantic_fields():
    text = et.build_embedding_text(VENUE)
    for part in ("Кава Центр", "кав'ярня", "Центр", "кава, десерти", "авторською кавою"):
        assert part in text


def test_text_skips_empty_optional_fields():
    text = et.build_embedding_text({"name": "X", "category": "бар", "district": None, "tags": None, "description": ""})
    assert "Район" not in text and "Теги" not in text and "Опис" not in text


def test_text_never_contains_personal_or_price_fields():
    text = et.build_embedding_text({**VENUE, "price_level": "$$$", "author_name": "Іван", "ip_hash": "abc"})
    assert "$$$" not in text and "Іван" not in text and "abc" not in text


def test_hash_is_stable_and_sensitive_to_changes():
    t = et.build_embedding_text(VENUE)
    assert et.content_hash(t) == et.content_hash(t)
    assert et.content_hash(t) != et.content_hash(t + " ")
    assert len(et.content_hash(t)) == 64  # влазить у VARCHAR(64)


def test_normalize_gives_unit_length_and_handles_zero():
    v = et.normalize([3.0, 4.0])
    assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0)
    assert et.normalize([0.0, 0.0]) == [0.0, 0.0]


def test_vector_literal_is_pgvector_text_format():
    assert et.vector_literal([0.5, -1, 2.25]) == "[0.5,-1,2.25]"


def test_search_sql_uses_text_cast_and_cosine_operator():
    assert "$1::text::vector" in et.SEARCH_SQL
    assert "<=>" in et.SEARCH_SQL
    assert "$3" in et.SEARCH_SQL  # фільтр за model_name
