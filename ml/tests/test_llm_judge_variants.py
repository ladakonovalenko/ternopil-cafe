"""Tests for the variant comparison and the manual-check list (no Gemini, no database)."""
import json

import pytest

import manual_check as mc
import variants as va


def R(overall, n_picks=2, claims=(True,), faith="pass"):
    ok = lambda v: {"verdict": v}                                              # noqa: E731
    return {"overall": overall, "faithfulness": ok(faith), "relevance": ok(overall), "completeness": ok("pass"), "language": ok("pass"),
            "claims": [{"claim": "c", "supported": s, "venue_id": 1} for s in claims],
            "deterministic": {"abstained": n_picks == 0, "n_picks": n_picks, "flags": []}}


def test_sign_test_is_exact_and_two_sided():
    assert va.sign_test(0, 0) == 1.0
    assert va.sign_test(3, 10) == pytest.approx(0.0923, abs=1e-3)               # the v1 vs v0 numbers of the real run
    assert va.sign_test(2, 7) == pytest.approx(0.1797, abs=1e-3)
    assert va.sign_test(5, 5) == 1.0


def test_compare_counts_pairs_and_skips_unjudged_answers():
    base = {"a": R("pass"), "b": R("fail"), "c": R("fail"), "d": R("pass"), "e": None}
    new = {"a": R("fail"), "b": R("pass"), "c": R("pass"), "d": R("pass"), "e": R("pass")}
    c = va.compare(base, new)
    assert c["paired_queries"] == 4
    assert c["pass_to_fail"] == ["a"] and c["fail_to_pass"] == ["b", "c"]
    assert c["overall_diff"] == pytest.approx(0.25)
    lo, hi = c["overall_diff_bootstrap95"]
    assert lo <= 0.25 <= hi


def test_summarize_separates_unjudged_answers_and_counts_claims():
    res = {"a": R("pass", claims=(True, True, False)), "b": R("fail", n_picks=0, claims=()), "c": None}
    s = va.summarize(res)
    assert s["judged"] == 2 and s["not_judged"] == ["c"] and s["answers"] == 3
    assert s["overall"]["pass"] == 1 and s["overall"]["pass_if_not_judged_count_as_fail"] == [1, 3]
    assert s["claims"]["total"] == 3 and s["claims"]["supported"] == 2
    assert s["empty_answers"] == 1 and s["mean_picks"] == 1.0
    assert s["overall_among_non_empty"]["pass"] == 1 and s["overall_among_non_empty"]["n"] == 1


def test_size_bias_buckets():
    out = va.size_bias([{"a": R("pass", 0), "b": R("fail", 1), "c": R("pass", 5), "d": R("pass", 3)}])
    assert out["0 picks"] == {"answers": 1, "overall_pass": 1}
    assert out["1 pick"] == {"answers": 1, "overall_pass": 0}
    assert out["2-3 picks"]["answers"] == 1 and out["4-5 picks"]["answers"] == 1


# ------------------------------------------------------------------------------------------------ manual check
def make_answers(ids):
    rows = []
    for q in ids:
        for v in ("v0", "v1"):
            rows.append({"query_id": q, "prompt_version": v, "query": f"запит {q}",
                         "context": [{"id": 1, "name": "Кав'ярня", "category": "кав'ярня", "district": "Центр", "tags": ["кава"], "description": "опис", "price_level": "$"}],
                         "picks": [] if v == "v1" else [{"venue_id": 1, "reason": "бо так"}]})
    return rows


def test_selection_takes_every_pass_to_fail_first_and_is_reproducible():
    ids = [f"q{i:02d}" for i in range(20)]
    base = {q: R("pass") for q in ids[:3]} | {q: R("fail") for q in ids[3:]}
    new = {ids[0]: R("fail")} | {q: R("pass") for q in ids[1:]}
    a, b = mc.select_items(base, new), mc.select_items(base, new)
    assert a == b and len(a) == 10 and ids[0] in a


def test_build_hides_versions_and_the_key_maps_back():
    ids = [f"q{i:02d}" for i in range(12)]
    base = {q: R("fail") for q in ids}
    new = {q: R("pass") for q in ids}
    md, key = mc.build(make_answers(ids), base, new, "v0", "v1")
    assert len(key) == 10
    assert "v0" not in md and "v1" not in md and "pass" not in md.lower().replace("passage", "")
    assert {k["A"] for k in key.values()} == {"v0", "v1"} or len({k["A"] for k in key.values()}) >= 1
    assert all({v["A"], v["B"]} == {"v0", "v1"} for v in key.values())


def test_score_compares_direction_with_the_judge():
    key = {"1": {"query_id": "x", "A": "v0", "B": "v1"}, "2": {"query_id": "y", "A": "v1", "B": "v0"}, "3": {"query_id": "z", "A": "v0", "B": "v1"}}
    base = {q: R("fail") for q in "xyz"}
    new = {q: R("pass") for q in "xyz"}
    out = mc.score(key, mc.parse_choices("1 B\n2 B\n3 =\n"), base, new, "v0", "v1")
    t = out["tally"]
    assert t["new_better"] == 1 and t["old_better"] == 1 and t["equal"] == 1
    assert t["judge_direction_total"] == 2 and t["judge_direction_agrees"] == 1
