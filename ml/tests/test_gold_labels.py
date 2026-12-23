"""Consistency checks for the gold evaluation set (offline, no network, no database)."""
import json
from pathlib import Path

ML = Path(__file__).resolve().parents[1]
VENUES = json.loads((ML.parent / "venues.json").read_text(encoding="utf-8"))
QUERIES = json.loads((ML / "eval" / "gold_queries.json").read_text(encoding="utf-8"))
LABELS = json.loads((ML / "eval" / "gold_labels.json").read_text(encoding="utf-8"))
RULE_QUERIES = json.loads((ML / "eval" / "queries.json").read_text(encoding="utf-8"))["queries"]


def test_every_query_has_labels_and_counts_match():
    ids = [q["id"] for q in QUERIES["queries"]]
    assert len(ids) == len(set(ids)) == QUERIES["n_queries"]
    assert 20 <= len(ids) <= 25
    assert set(ids) == set(LABELS["labels"])


def test_labelled_venues_exist_and_are_consistent_with_venues_json():
    by_name = {v["name"]: v for v in VENUES}
    for qid, lab in LABELS["labels"].items():
        strict = [e["name"] for e in lab["relevant"]]
        border = [e["name"] for e in lab["borderline"]]
        assert len(set(strict)) == len(strict), qid
        assert not set(strict) & set(border), f"{qid}: a venue cannot be both relevant and borderline"
        for e in lab["relevant"] + lab["borderline"]:
            v = by_name[e["name"]]                      # KeyError = a label points at an unknown venue
            assert (e["address"], e["lat"], e["lng"]) == (v["address"], v["lat"], v["lng"]), (qid, e["name"])
        assert lab["criterion"].strip(), qid


def test_a_few_queries_have_no_or_one_answer_by_design():
    sizes = {q: len(l["relevant"]) for q, l in LABELS["labels"].items()}
    assert sum(1 for n in sizes.values() if n == 0) >= 1          # at least one "nothing fits" query
    assert sum(1 for n in sizes.values() if n <= 1) <= 5


def test_overlap_with_rule_based_queries_is_flagged_and_limited():
    flagged = [q for q in QUERIES["queries"] if q["overlaps_rule_based"]]
    assert len(flagged) <= 5
    rule_texts = {q["query"].lower() for q in RULE_QUERIES}
    assert not {q["text"].lower() for q in QUERIES["queries"]} & rule_texts, "gold query copied verbatim from the rule-based set"


def test_no_personal_data_fields_in_the_label_files():
    text = json.dumps([QUERIES, LABELS], ensure_ascii=False).lower()
    for forbidden in ("author_name", "ip_hash", "edit_token", "comment", "password", "api_key"):
        assert forbidden not in text


def test_match_venue_handles_latin_vs_ukrainian_spelling_and_shared_addresses():
    import pandas as pd
    from common import match_venue, translit

    assert translit("Кафе Друг") == "kafe druh" and translit("Скаварідка") == "skavaridka" and translit("Тернозавр") == "ternozavr"
    venues = pd.DataFrame([
        {"id": 1, "name": "Кафе Друг", "address": "вул. 15-го Квітня, 2м, Тернопіль", "lat": 49.550789, "lng": 25.636434},
        {"id": 2, "name": "Сусідня кав'ярня", "address": "вул. 15-го Квітня, 2а, Тернопіль", "lat": 49.55080, "lng": 25.63640},
        {"id": 3, "name": "Тернозавр", "address": "вул. Об'їзна, 12, Тернопіль", "lat": 49.540924, "lng": 25.557197},
        {"id": 4, "name": "Інший заклад", "address": "вул. Об'їзна, 12, Тернопіль", "lat": 49.540930, "lng": 25.557190},   # same building
        {"id": 5, "name": "Скаварідка", "address": "вул. Валова, 1, Тернопіль", "lat": 49.552344, "lng": 25.592874},
        {"id": 6, "name": "Far away", "address": "вул. Інша, 1, Тернопіль", "lat": 49.60, "lng": 25.70},
    ])
    mk = lambda n, a, la, ln: {"name": n, "address": a, "lat": la, "lng": ln}
    assert match_venue(mk("Kafe Druh", "вул. 15-го Квітня, 2м, Тернопіль", 49.550789, 25.636434), venues) == 1   # same address wins over a closer name
    assert match_venue(mk("Ternozavr", "вул. Об'їзна, 12, Тернопіль", 49.540924, 25.557197), venues) == 3        # two venues, one building: transliteration decides
    assert match_venue(mk("Skavaridka", "вул. Валова, 1, Тернопіль", 49.552344, 25.592874), venues) == 5
    assert match_venue(mk("Кафе Друг", "x", 0, 0), venues) == 1                                                  # exact name
    assert match_venue(mk("Ghost", "вул. Ніде, 1, Тернопіль", 50.0, 26.0), venues) is None                        # nothing near
