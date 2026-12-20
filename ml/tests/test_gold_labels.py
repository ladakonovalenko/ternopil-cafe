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
