"""Tests for the LLM-as-judge tooling (ml/eval/llm_judge). No Gemini and no database are used."""
import json
from pathlib import Path

import pytest

import build_queries as bq

LJ = Path(__file__).resolve().parents[1] / "eval" / "llm_judge"


# ------------------------------------------------------------------------------------------------ queries and split
def test_queries_file_is_up_to_date_and_consistent():
    on_disk = json.loads((LJ / "queries.json").read_text(encoding="utf-8"))
    assert on_disk == bq.build(), "queries.json is stale: run python ml/eval/llm_judge/build_queries.py"
    qs = on_disk["queries"]
    assert len(qs) == 50 and len({q["id"] for q in qs}) == 50 and len({q["text"] for q in qs}) == 50
    assert sum(q["split"] == "dev" for q in qs) == 20 and sum(q["split"] == "test" for q in qs) == 30
    assert {q["kind"] for q in qs} == set(bq.KINDS)
    assert sum(q["source"] == "gold" for q in qs) == 25
    gold = {g["id"]: g["text"] for g in json.loads(bq.GOLD.read_text(encoding="utf-8"))["queries"]}
    assert all(gold[q["id"]] == q["text"] for q in qs if q["source"] == "gold")      # the gold texts are not altered


def test_split_is_deterministic_stratified_and_seed_dependent():
    items = bq.build()["queries"]
    a, b = bq.assign_split(items), bq.assign_split(list(reversed(items)))
    assert a == b                                              # independent of input order
    assert a == bq.assign_split(items)                         # and of the run
    assert a != bq.assign_split(items, seed=1)                 # but the seed matters
    for kind in bq.KINDS:                                      # every kind is in the test part; kinds with 4+ queries are in both
        members = [i["id"] for i in items if i["kind"] == kind]
        assert any(a[m] == "test" for m in members)
        if len(members) >= 4:
            assert any(a[m] == "dev" for m in members)
    kinds = [i["kind"] for i in items]
    assert 5 <= kinds.count("no_answer") <= 7 and 2 <= kinds.count("odd") <= 3
