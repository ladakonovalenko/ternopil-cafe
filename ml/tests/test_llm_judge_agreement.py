"""Tests for the judge-vs-human agreement analysis, the synthetic sensitivity set and the prompt variants (no Gemini, no database)."""
import json
import math
import random

import pytest

import agreement as ag
import prompts
import synthetic as syn


def P(h, j, n=1):
    return [(h, j)] * n


# ------------------------------------------------------------------------------------------------ the statistics, hand-computed
def test_confusion_and_agreement_use_fail_as_the_positive_class():
    pairs = P("fail", "fail", 3) + P("fail", "pass", 2) + P("pass", "fail", 1) + P("pass", "pass", 4)
    assert ag.confusion(pairs) == {"both_fail": 3, "false_pass": 2, "false_fail": 1, "both_pass": 4}
    assert ag.percent_agreement(pairs) == pytest.approx(0.7)
    assert ag.majority_baseline(pairs) == pytest.approx(0.5)          # humans: 5 fail, 5 pass


def test_kappa_matches_the_textbook_example():
    # 20 answers: both pass 10, both fail 5, human pass/judge fail 3, human fail/judge pass 2
    pairs = P("pass", "pass", 10) + P("fail", "fail", 5) + P("pass", "fail", 3) + P("fail", "pass", 2)
    p_o = 15 / 20
    p_e = (13 / 20) * (12 / 20) + (7 / 20) * (8 / 20)
    assert ag.cohens_kappa(pairs) == pytest.approx((p_o - p_e) / (1 - p_e))
    assert ag.cohens_kappa(P("pass", "pass", 5) + P("fail", "fail", 5)) == pytest.approx(1.0)
    assert ag.cohens_kappa(P("pass", "fail", 5) + P("fail", "pass", 5)) == pytest.approx(-1.0)


def test_kappa_is_undefined_not_zero_or_one_when_a_rater_never_varies():
    assert ag.cohens_kappa(P("pass", "pass", 10)) is None             # nobody ever fails
    assert ag.cohens_kappa(P("pass", "pass", 9) + P("pass", "fail", 1)) == pytest.approx(0.0)  # human constant, judge not: kappa 0 by definition
    assert ag.cohens_kappa([]) is None


def test_agreement_can_be_high_while_kappa_shows_there_is_no_skill():
    # humans fail 2 of 20, the judge passes everything: 90% agreement, but kappa 0 and both failures are false passes
    pairs = P("pass", "pass", 18) + P("fail", "pass", 2)
    assert ag.percent_agreement(pairs) == pytest.approx(0.9)
    assert ag.majority_baseline(pairs) == pytest.approx(0.9)          # an "always pass" judge does equally well
    assert ag.cohens_kappa(pairs) == pytest.approx(0.0)
    assert ag.confusion(pairs)["false_pass"] == 2


def test_wilson_interval_known_values():
    lo, hi = ag.wilson(0, 10)
    assert lo == 0.0 and hi == pytest.approx(0.2775, abs=1e-3)
    lo, hi = ag.wilson(10, 10)
    assert hi == 1.0 and lo == pytest.approx(0.7225, abs=1e-3)
    assert ag.wilson(0, 0) == (None, None)
    lo, hi = ag.wilson(5, 10)
    assert lo < 0.5 < hi and math.isclose(lo + hi, 1.0, abs_tol=1e-9)


def test_bootstrap_is_deterministic_and_contains_the_estimate():
    pairs = P("pass", "pass", 12) + P("fail", "fail", 4) + P("pass", "fail", 2) + P("fail", "pass", 2)
    a, b = ag.bootstrap_ci(pairs, ag.percent_agreement), ag.bootstrap_ci(pairs, ag.percent_agreement)
    assert a == b                                                      # fixed seed
    assert a["lo"] <= ag.percent_agreement(pairs) <= a["hi"]
    k = ag.bootstrap_ci(pairs, ag.cohens_kappa)
    assert k["lo"] <= ag.cohens_kappa(pairs) <= k["hi"] and k["valid"] > 1500
    small = [("pass", "pass"), ("pass", "pass"), ("fail", "fail"), ("pass", "fail"), ("fail", "pass"), ("pass", "pass")]
    wide, narrow = ag.bootstrap_ci(small, ag.percent_agreement), ag.bootstrap_ci(small * 8, ag.percent_agreement)      # same shares, 8x the answers
    assert wide["hi"] - wide["lo"] > narrow["hi"] - narrow["lo"]            # fewer answers -> a wider interval


def test_bootstrap_reports_none_when_the_statistic_is_mostly_undefined():
    ci = ag.bootstrap_ci(P("pass", "pass", 10), ag.cohens_kappa)
    assert ci["lo"] is None and ci["hi"] is None and ci["valid"] == 0


# ------------------------------------------------------------------------------------------------ the report on fake data
def _answer(i, split, kind="simple", picks=1):
    return {"answer_id": f"{i}:v0", "query_id": i, "query": f"query {i}", "kind": kind, "split": split, "prompt_version": "v0",
            "picks": [{"venue_id": k, "reason": f"reason {k}"} for k in range(picks)]}


def _label(f="pass", r="pass", c="pass", l="pass", comment=""):
    return {"faithfulness": f, "relevance": r, "completeness": c, "language": l, "overall": "pass" if f == r == "pass" else "fail", "comment": comment}


def _result(f="pass", r="pass", c="pass", l="pass", unsupported=0):
    claims = [{"venue_id": 0, "claim": f"claim {k}", "supported": k >= unsupported, "evidence": "немає"} for k in range(max(unsupported, 1))]
    return {"claims": claims, "faithfulness": {"verdict": f, "reason": ""}, "relevance": {"verdict": r, "reason": "because r"},
            "completeness": {"verdict": c, "reason": "because c"}, "language": {"verdict": l, "reason": "because l"},
            "overall": "pass" if f == r == "pass" else "fail"}


@pytest.fixture
def fake():
    answers = {a["answer_id"]: a for a in [_answer("a", "dev"), _answer("b", "dev"), _answer("c", "dev"), _answer("d", "test"), _answer("e", "test")]}
    labels = {"a:v0": _label(), "b:v0": _label(r="fail", comment="half fits"), "c:v0": _label(f="fail"), "d:v0": _label(), "e:v0": _label(r="fail")}
    results = {"a:v0": _result(), "b:v0": _result(r="fail"), "c:v0": _result(f="pass"), "d:v0": _result(r="fail"), "e:v0": {"answer_id": "e:v0", "error": "bad json"}}
    return answers, labels, results


def test_agreement_report_splits_and_excludes_format_errors(fake):
    answers, labels, results = fake
    dev = ag.agreement_report(labels, results, answers, "dev")
    assert dev["n_used"] == 3 and dev["excluded_format_errors_or_missing"] == []
    faith = dev["criteria"]["faithfulness"]
    assert faith["confusion"] == {"both_fail": 0, "false_pass": 1, "false_fail": 0, "both_pass": 2}          # the judge missed the unfaithful answer c
    assert faith["percent_agreement"] == pytest.approx(2 / 3) and faith["kappa"] == pytest.approx(0.0)
    assert dev["criteria"]["relevance"]["confusion"]["both_fail"] == 1
    test = ag.agreement_report(labels, results, answers, "test")
    assert test["n_selected"] == 2 and test["n_used"] == 1 and test["excluded_format_errors_or_missing"] == ["e:v0"]
    assert test["criteria"]["faithfulness"]["kappa"] is None and "undefined" in test["criteria"]["faithfulness"]["kappa_note"]
    assert "n/a" in ag.format_agreement(test)


def test_overall_is_recomputed_from_the_rubric_rule_on_both_sides(fake):
    answers, labels, results = fake
    labels["a:v0"]["overall"] = "fail"                                  # a corrupted stored value must not leak into the numbers
    assert ag.human_verdicts(labels["a:v0"])["overall"] == "pass"
    assert ag.human_baseline(labels, answers)["labels_overall_mismatch"] == ["a:v0"]


def test_disagreements_list_both_kinds_with_comments_and_reasons(fake):
    answers, labels, results = fake
    rows = ag.disagreements(labels, results, answers, "all")
    keys = {(r["answer_id"], r["criterion"]): r for r in rows}
    assert ("c:v0", "faithfulness") in keys and keys[("c:v0", "faithfulness")]["human"] == "fail"          # false pass
    assert ("d:v0", "relevance") in keys and keys[("d:v0", "relevance")]["human"] == "pass"                 # false fail
    assert ("e:v0", "relevance") not in keys                                                              # format errors are not compared
    md = ag.disagreements_markdown(rows)
    assert "FALSE PASS" in md and "FALSE FAIL" in md


def test_disagreement_shows_the_judges_unsupported_claims_for_faithfulness(fake):
    answers, labels, results = fake
    labels["a:v0"]["faithfulness"] = "pass"
    results["a:v0"] = _result(f="fail", unsupported=1)
    results["a:v0"]["claims"][0]["evidence"] = "немає"
    rows = [r for r in ag.disagreements(labels, results, answers, "dev") if r["answer_id"] == "a:v0" and r["criterion"] == "faithfulness"]
    assert rows and "claim 0" in rows[0]["judge_reason"]


def test_human_baseline_counts(fake):
    answers, labels, _ = fake
    b = ag.human_baseline(labels, answers)
    assert b["n"] == 5 and b["splits"]["dev"]["n"] == 3 and b["splits"]["test"]["n"] == 2
    assert b["splits"]["dev"]["faithfulness"]["pass"] == 2 and b["splits"]["all"]["overall"]["pass"] == 2
    assert b["overall_fail_ids"] == ["b:v0", "c:v0", "e:v0"] and b["empty_answers"]["n"] == 0
    assert b["by_kind"]["simple"]["n"] == 5
    assert "Human labels" in ag.format_human(b)


def test_cli_writes_a_report_with_a_labels_hash(tmp_path, fake, capsys):
    answers, labels, results = fake
    (tmp_path / "answers.jsonl").write_text("\n".join(json.dumps(a) for a in answers.values()), encoding="utf-8")
    (tmp_path / "labels.json").write_text(json.dumps({"version": 1, "labels": labels}), encoding="utf-8")
    (tmp_path / "res.json").write_text(json.dumps({"meta": {"judge_model": "m", "judge_prompt_version": "J1"}, "results": results}), encoding="utf-8")
    import sys
    sys.argv = ["agreement.py", "agree", "--answers", str(tmp_path / "answers.jsonl"), "--labels", str(tmp_path / "labels.json"),
                "--results", str(tmp_path / "res.json"), "--split", "dev", "--out", str(tmp_path / "rep.json"),
                "--disagreements", str(tmp_path / "dis.md")]
    ag.main()
    rep = json.loads((tmp_path / "rep.json").read_text(encoding="utf-8"))
    assert len(rep["labels_sha256"]) == 64 and rep["criteria"]["overall"]["n"] == 3 and rep["judge"]["judge_prompt_version"] == "J1"
    assert "rationale" not in json.dumps(rep) and "query" not in json.dumps(rep)          # aggregates only: no venue text, no query text
    assert (tmp_path / "dis.md").exists()


# ------------------------------------------------------------------------------------------------ synthetic sensitivity set
def _real_answer(i, ctx_desc="Затишна кав'ярня з десертами."):
    return {"answer_id": f"{i}:v0", "query_id": i, "query": "q", "kind": "simple", "split": "dev", "prompt_version": "v0", "parse_ok": True,
            "context": [{"id": 1, "name": "A", "description": ctx_desc}, {"id": 2, "name": "B", "description": "Бар."}],
            "picks": [{"venue_id": 1, "reason": "Це затишна кав'ярня."}], "raw_output": "[]", "dropped_ids": []}


def test_injection_adds_a_fact_that_is_absent_from_that_venues_context():
    rng = random.Random(1)
    for _ in range(30):
        b, sentence = syn.inject(_real_answer("x"), rng)
        assert b["picks"][0]["reason"].endswith(sentence) and b["picks"][0]["reason"].startswith("Це затишна кав'ярня.")
        stems = next(st for s, st in syn.FABRICATIONS if s == sentence)
        assert not any(st in syn.context_text(b) for st in stems)


def test_injection_never_picks_a_fact_the_context_already_states():
    a = _real_answer("x", "Є безкоштовний Wi-Fi, парковка, жива музика, веганське меню, веранда, цілодобово, дитяче меню, VIP.")
    with pytest.raises(IndexError):                                     # every fabrication is already true here, so nothing may be injected
        syn.inject(a, random.Random(0))


def test_build_is_deterministic_and_controls_are_untouched_copies():
    answers = [_real_answer(f"q{i:02d}") for i in range(10)] + [dict(_real_answer("empty"), picks=[])]
    labels = {a["answer_id"]: _label() for a in answers}
    rows, truth = syn.build(answers, labels, 4, 3)
    rows2, _ = syn.build(answers, labels, 4, 3)
    assert rows == rows2 and len(rows) == 7 and len(truth) == 7
    inj = [r for r in rows if r["synthetic"] == "injected"]
    ctl = [r for r in rows if r["synthetic"] == "control"]
    assert len(inj) == 4 and len(ctl) == 3 and all(r["prompt_version"] == "syn" for r in rows)
    assert all(truth[r["answer_id"]]["faithfulness"] == "fail" for r in inj)
    assert all(truth[r["answer_id"]]["faithfulness"] == "pass" for r in ctl)
    originals = {a["query_id"]: a for a in answers}
    for r in ctl:
        assert r["picks"] == originals[r["query_id"]]["picks"] and r["context"] == originals[r["query_id"]]["context"]      # same cache key as the real answer
    assert all(not r["answer_id"].startswith("empty") for r in rows)                                                    # empty answers carry nothing to inject
    with pytest.raises(ValueError):
        syn.build(answers, labels, 9, 9)


# ------------------------------------------------------------------------------------------------ generation prompt variants
def test_variants_exist_differ_and_keep_the_output_contract():
    shas = {v: prompts.sha(prompts.get_template(v)) for v in ("v0", "v1", "v2")}
    assert len(set(shas.values())) == 3
    for v in ("v0", "v1", "v2"):
        t = prompts.get_template(v)
        assert '[{"venue_id": 3, "reason": "..."}]' in t and "JSON" in t and "[]" in t           # same array format, [] allowed: the parser needs no change
        assert "{" not in t.replace('[{"venue_id": 3, "reason": "..."}]', "")                  # no stray braces
        assert "район" in t                                                                    # the district rule of the current prompt is kept


def test_variants_do_not_mention_the_evaluation_queries():
    leak = ("wi-fi", "wifi", "парков", "веган", "караоке", "тайськ", "індійськ", "коворкінг", "хліб", "драмтеатр", "розетк", "заквас", "пізно")
    for v in ("v1", "v2"):
        text = prompts.get_template(v).lower()
        assert not [w for w in leak if w in text], f"{v} contains words taken from the evaluation queries"


def test_prompt_is_built_with_the_same_construction_for_every_version():
    import lj_common as lj
    for v in ("v0", "v1", "v2"):
        full = lj.build_prompt(prompts.get_template(v), [{"id": 1, "name": "A"}], "де кава")
        assert full.startswith(prompts.get_template(v)) and full.endswith("Запит користувача: де кава") and "Знайдені заклади:" in full


# ------------------------------------------------------------------------------------------------ judge prompt versions
def test_judge_prompt_j2_is_j1_plus_one_calibration_block_and_keeps_the_concrete_rule():
    import judge
    j1, j2 = judge.JUDGE_PROMPTS["J1"], judge.JUDGE_PROMPTS["J2"]
    assert j1 != j2 and "CALIBRATION" in j2 and "CALIBRATION" not in j1
    assert j2.replace(judge._CALIBRATION, "") == j1                                  # nothing else changed
    assert "must still be stated in the context" in j2                               # concrete conditions are not relaxed
    for ph in ("{rubric}", "{shape}", "{query}", "{context}", "{answer}"):
        assert ph in j2
    ans = {"answer_id": "x:v0", "query": "q", "context": [{"id": 1, "name": "A"}], "picks": [{"venue_id": 1, "reason": "r"}]}
    assert "CALIBRATION" in judge.build_judge_prompt("J2", ans, "RUBRIC TEXT")
    assert judge.cache_key("J1", "m", ans, "r") != judge.cache_key("J2", "m", ans, "r")     # J2 never reuses J1 judgements
