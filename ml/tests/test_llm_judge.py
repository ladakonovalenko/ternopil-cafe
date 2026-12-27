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


# ------------------------------------------------------------------------------------------------ backend fidelity
import argparse  # noqa: E402

import generate_answers as ga  # noqa: E402
import lj_common as lj  # noqa: E402
import prompts  # noqa: E402

SEMANTIC_SRC = prompts.SEMANTIC_PY.read_text(encoding="utf-8")


def test_prompt_construction_and_context_fields_still_match_the_backend():
    assert prompts.PROMPT_LINE in SEMANTIC_SRC, "the backend changed how it builds the RAG prompt: update lj_common.build_prompt"
    assert '("id", "name", "category", "district", "tags", "description", "address", "price_level")' in SEMANTIC_SRC
    assert prompts.CONTEXT_FIELDS == ("id", "name", "category", "district", "tags", "description", "address", "price_level")
    assert prompts.get_template("v0") == prompts.backend_constant("RAG_PROMPT") and "ТІЛЬКИ" in prompts.get_template("v0")
    rows = [{"id": 1, "name": "Кава", "tags": ["а", "б"]}]
    out = lj.build_prompt("T", rows, "запит")
    assert out == 'T\n\nЗнайдені заклади:\n[{"id": 1, "name": "Кава", "tags": ["а", "б"]}]\n\nЗапит користувача: запит'


def test_backend_parser_is_reused_not_copied():
    parse = lj.load_backend_function("parse_rag_answer")
    assert parse('[{"venue_id": 3, "reason": " ok "}, {"venue_id": 3, "reason": "dup"}, {"venue_id": 99, "reason": "invented"}]', {3, 4}) == [(3, "ok")]
    assert parse('```json\n[{"venue_id": 4, "reason": "x"}]\n```', {3, 4}) == [(4, "x")]
    assert parse("[]", {3}) == []
    with pytest.raises(Exception):
        parse("Не знайшла нічого", {3})


def test_parse_answer_reports_dropped_ids_and_how_the_user_would_see_it():
    ok = ga.parse_answer('[{"venue_id": 1, "reason": "a"}, {"venue_id": 7, "reason": "b"}]', {1, 2})
    assert ok["picks"] == [{"venue_id": 1, "reason": "a"}] and ok["dropped_ids"] == [7] and ok["parse_ok"] and ok["shown_as"] == "semantic_rag"
    empty = ga.parse_answer("[]", {1, 2})
    assert empty["picks"] == [] and empty["parse_ok"] and empty["shown_as"] == "semantic"          # empty -> plain retrieval, no reasons
    bad = ga.parse_answer("Вибач, не знайшла.", {1, 2})
    assert bad["picks"] == [] and not bad["parse_ok"] and bad["shown_as"] == "semantic"
    only_invented = ga.parse_answer('[{"venue_id": 9, "reason": "x"}]', {1})
    assert only_invented["picks"] == [] and only_invented["dropped_ids"] == [9] and only_invented["shown_as"] == "semantic"


# ------------------------------------------------------------------------------------------------ retrieval and data
def test_retrieve_is_cosine_top_k_with_id_tiebreak():
    np = pytest.importorskip("numpy")
    ids = [5, 2, 9, 1]
    m = np.array([[1, 0], [0, 1], [1, 0], [0.7071, 0.7071]], dtype=float)
    m /= np.linalg.norm(m, axis=1, keepdims=True)
    top = lj.retrieve([1.0, 0.0], ids, m, k=3)
    assert [i for i, _ in top] == [5, 9, 1]                     # 5 and 9 tie at 1.0: the lower id first; then 1 at 0.707
    assert top[0][1] == pytest.approx(1.0) and top[2][1] == pytest.approx(0.7071, abs=1e-3)
    assert [i for i, _ in lj.retrieve([0.0, 3.0], ids, m, k=1)] == [2]


def _write_snapshot(tmp_path, n=6, dim=3):
    pd = pytest.importorskip("pandas")
    np = pytest.importorskip("numpy")
    import embedding_text as et
    rows = []
    for i in range(1, n + 1):
        rows.append({"id": i, "name": f"Заклад {i}", "category": "кав'ярня", "district": "" if i == 2 else "Центр",
                     "tags": "кава|десерти" if i != 3 else "", "description": f"Опис {i}", "address": f"вул. Тестова, {i}",
                     "lat": 49.5, "lng": 25.6, "price_level": "$$" if i % 2 else ""})
    pd.DataFrame(rows).to_csv(tmp_path / "venues.csv", index=False)
    rng = np.random.default_rng(1)
    emb = rng.normal(size=(n, dim))
    pd.DataFrame({"venue_id": list(range(1, n + 1)), "content_hash": ["h"] * n, "model_name": [et.EMBEDDING_MODEL] * n,
                  "embedding": [list(v) for v in emb]}).to_parquet(tmp_path / "embeddings.parquet", index=False)
    return emb


def test_load_venues_matches_the_database_shape(tmp_path):
    _write_snapshot(tmp_path)
    vs = {v["id"]: v for v in lj.load_venues(tmp_path / "venues.csv")}
    assert vs[1]["tags"] == ["кава", "десерти"] and vs[3]["tags"] == []             # tags: a list, like the database array
    assert vs[2]["district"] is None and vs[2]["price_level"] is None and vs[1]["price_level"] == "$$"
    assert list(vs[1]) == ["id", "name", "category", "district", "tags", "description", "address", "price_level"]
    assert isinstance(vs[1]["id"], int)


# ------------------------------------------------------------------------------------------------ the whole generation run (fake Gemini)
class FakeGemini:
    def __init__(self, client, max_requests, sleep):
        self.requests, self.calls = 0, []

    def generate(self, model, prompt, *, temperature=None, json_mode=False, label="generation"):
        self.requests += 1
        self.calls.append((model, prompt))
        reply = "[]" if "тайський" in prompt.split("Запит користувача:")[-1] else '[{"venue_id": 1, "reason": "Кава й десерти."}, {"venue_id": 999, "reason": "вигадка"}]'
        return {"text": reply, "latency_s": 0.01, "retries": 0, "in_tokens": 100, "out_tokens": 20}


def _args(tmp_path, **kw):
    base = dict(version="v0", k=5, only="", limit=0, redo="", sleep=0.0, timeout=5.0, max_requests=70,
                answers=str(tmp_path / "answers.jsonl"), dry_run=False, yes=True)
    base.update(kw)
    return argparse.Namespace(**base)


def test_generation_run_end_to_end_with_cache_budget_and_no_second_spend(tmp_path, monkeypatch):
    import embedding_text as et
    emb = _write_snapshot(tmp_path)
    monkeypatch.setattr(lj, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lj, "QUERY_CACHE", tmp_path / "query_embeddings.json")
    monkeypatch.setattr(lj, "BUDGET_PATH", tmp_path / "budget_lj.json")
    queries = lj.load_queries()
    vec = [float(x) for x in emb[0]]
    (tmp_path / "query_embeddings.json").write_text(json.dumps({lj.query_key(et.EMBEDDING_MODEL, et.EMBEDDING_DIMENSIONS, q["text"]): vec for q in queries}), encoding="utf-8")
    made = []
    factory = lambda c, n, s: made.append(FakeGemini(c, n, s)) or made[-1]       # noqa: E731

    assert ga.run(_args(tmp_path, dry_run=True), factory) == 0
    assert not (tmp_path / "answers.jsonl").exists() and not made                # a dry run writes and sends nothing

    assert ga.run(_args(tmp_path, only="q01,q24"), factory) == 0
    rows = lj.read_jsonl(tmp_path / "answers.jsonl")
    assert [r["answer_id"] for r in rows] == ["q01:v0", "q24:v0"]
    r = rows[0]
    assert r["retrieved"][0]["id"] == 1 and len(r["context"]) == 5 and list(r["context"][0]) == list(prompts.CONTEXT_FIELDS)
    assert r["picks"] == [{"venue_id": 1, "reason": "Кава й десерти."}] and r["dropped_ids"] == [999] and r["shown_as"] == "semantic_rag"
    assert r["prompt_sha256"] == prompts.sha(prompts.get_template("v0")) and r["generator_model"] == lj.GENERATOR_MODEL
    assert made[0].calls[0][0] == lj.GENERATOR_MODEL and "Знайдені заклади:" in made[0].calls[0][1]
    assert json.loads((tmp_path / "budget_lj.json").read_text(encoding="utf-8"))["used"] == 2     # only this work's counter moved
    assert json.loads((tmp_path / "budget_lj.json").read_text(encoding="utf-8"))["cap"] == 400

    assert ga.run(_args(tmp_path, only="q01,q24"), factory) == 0                   # nothing new: the cache prevents a second spend
    assert len(lj.read_jsonl(tmp_path / "answers.jsonl")) == 2 and len(made) == 1
    assert json.loads((tmp_path / "budget_lj.json").read_text(encoding="utf-8"))["used"] == 2

    assert ga.run(_args(tmp_path, only="q01", redo="q01"), factory) == 0           # --redo regenerates exactly that one
    assert [x["answer_id"] for x in lj.read_jsonl(tmp_path / "answers.jsonl")] == ["q24:v0", "q01:v0"]
    assert json.loads((tmp_path / "budget_lj.json").read_text(encoding="utf-8"))["used"] == 3


def test_plan_counts_embedding_batches_and_skips_finished_answers(tmp_path):
    import embedding_text as et
    qs = lj.load_queries()
    cache = tmp_path / "c.json"
    cache.write_text(json.dumps({lj.query_key(et.EMBEDDING_MODEL, et.EMBEDDING_DIMENSIONS, q["text"]): [0.0] for q in qs[:25]}), encoding="utf-8")
    p = ga.plan(qs, "v0", tmp_path / "none.jsonl", cache)
    assert len(p["missing_embeddings"]) == 25 and p["embed_requests"] == 1 and p["requests"] == 1 + 50      # the 25 gold queries are cached
    (tmp_path / "a.jsonl").write_text(json.dumps({"answer_id": "q01:v0", "query_id": "q01", "query": qs[0]["text"], "prompt_version": "v0"}) + "\n", encoding="utf-8")
    p2 = ga.plan(qs, "v0", tmp_path / "a.jsonl", cache)
    assert len(p2["todo"]) == 49
    assert len(ga.plan(qs, "v0", tmp_path / "a.jsonl", cache, redo="q01")["todo"]) == 50
    assert len(ga.plan(qs, "v1", tmp_path / "a.jsonl", cache)["todo"]) == 50         # another prompt version is a separate set of answers


def test_budget_ensure_creates_a_separate_counter_and_never_resets_it(tmp_path):
    import budget
    p = tmp_path / "b.json"
    budget.ensure(p, 400)
    assert budget.status(p)["cap"] == 400 and budget.status(p)["used"] == 0
    budget.record(5, "x", p)
    budget.ensure(p, 999)                                          # an existing file is left alone
    assert budget.status(p) == {"cap": 400, "used": 5, "log": budget.status(p)["log"]}
    with pytest.raises(budget.BudgetExceeded):
        budget.check(396, p)


# ------------------------------------------------------------------------------------------------ the blind labelling tool
import threading  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

import label  # noqa: E402


def _fake_answers(tmp_path, n=4):
    rows = []
    for i in range(1, n + 1):
        ctx = [{"id": j, "name": f"Заклад {j}", "category": "кав'ярня", "district": "Центр", "tags": ["кава"], "description": f"Опис {j}",
                "address": "вул. Тестова", "price_level": "$"} for j in range(1, 4)]
        picks = [] if i == 2 else [{"venue_id": 1, "reason": "Кава."}]
        rows.append({"answer_id": f"q{i:02d}:v0", "query_id": f"q{i:02d}", "query": f"запит {i}", "kind": "no_answer", "split": "test",
                     "prompt_version": "v0", "prompt_sha256": "abc", "generator_model": "m", "context": ctx, "raw_output": "RAW",
                     "parse_ok": True, "picks": picks, "dropped_ids": [9] if i == 1 else [], "shown_as": "semantic_rag"})
    rows.append({**rows[0], "answer_id": "q01:v1", "prompt_version": "v1"})                 # another prompt version must not appear
    p = tmp_path / "answers.jsonl"
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return p


def _serve(tmp_path):
    srv = label.create_server(_fake_answers(tmp_path), tmp_path / "human_labels.json", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _post(url, body, headers=None):
    h = {"Content-Type": "application/json", "X-Label-Tool": "1", **(headers or {})}
    req = urllib.request.Request(url + "/api/label", data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_label_tool_is_blind_shuffled_and_saves_progress(tmp_path):
    srv, url = _serve(tmp_path)
    try:
        state = json.loads(urllib.request.urlopen(url + "/api/state").read())
        assert state["total"] == 4 and len(state["items"]) == 4                        # only v0
        forbidden = {"kind", "split", "prompt_sha256", "generator_model", "judge", "verdict", "shown_as"}
        for it in state["items"]:
            assert not forbidden & set(it), "the labeller must not see kind, split or anything from a judge"
        order1 = [i["answer_id"] for i in state["items"]]
        assert sorted(order1) == ["q01:v0", "q02:v0", "q03:v0", "q04:v0"]
        assert order1 == [a["answer_id"] for a in label.shuffled(label.read_answers(tmp_path / "answers.jsonl"))]    # a fixed, reproducible order
        assert next(i for i in state["items"] if i["answer_id"] == "q01:v0")["dropped_count"] == 1
        assert next(i for i in state["items"] if i["answer_id"] == "q01:v0")["picks"] == [{"venue_id": 1, "name": "Заклад 1", "reason": "Кава."}]

        ok = {"answer_id": "q01:v0", "faithfulness": "pass", "relevance": "fail", "completeness": "pass", "language": "pass", "comment": "тераси немає"}
        assert _post(url, ok) == (200, {"saved": True, "labelled": 1})
        saved = json.loads((tmp_path / "human_labels.json").read_text(encoding="utf-8"))["labels"]["q01:v0"]
        assert saved["overall"] == "fail" and saved["comment"] == "тераси немає"      # overall = faithfulness and relevance
        assert _post(url, {**ok, "answer_id": "q03:v0", "relevance": "pass"})[0] == 200
        assert json.loads((tmp_path / "human_labels.json").read_text(encoding="utf-8"))["labels"]["q03:v0"]["overall"] == "pass"
        state2 = json.loads(urllib.request.urlopen(url + "/api/state").read())
        assert set(state2["labels"]) == {"q01:v0", "q03:v0"}                           # progress survives a reload
    finally:
        srv.shutdown()


def test_label_tool_rejects_bad_input_foreign_hosts_and_missing_header(tmp_path):
    srv, url = _serve(tmp_path)
    try:
        good = {"answer_id": "q01:v0", "faithfulness": "pass", "relevance": "pass", "completeness": "pass", "language": "pass"}
        assert _post(url, {**good, "relevance": "maybe"})[0] == 400
        assert _post(url, {**good, "answer_id": "nope"})[0] == 400
        assert _post(url, {k: v for k, v in good.items() if k != "language"})[0] == 400
        assert _post(url, good, headers={"X-Label-Tool": "0"})[0] == 403                  # a foreign web page cannot post labels
        assert _post(url, good, headers={"Host": "evil.example"})[0] == 403               # DNS-rebinding style Host
        assert not (tmp_path / "human_labels.json").exists()
        assert srv.server_address[0] == "127.0.0.1"                                       # never listens on the network
    finally:
        srv.shutdown()


def test_label_tool_never_touches_judge_files():
    code = (LJ / "label.py").read_text(encoding="utf-8").split('"""', 2)[2]               # the code after the docstring
    for forbidden in ("judge_results", "judge.py", "import judge", "judge_cache"):
        assert forbidden not in code and forbidden not in (LJ / "label_ui.html").read_text(encoding="utf-8")
    assert "answers.jsonl" in code and "human_labels.json" in code                          # the only data files it reads and writes


# ------------------------------------------------------------------------------------------------ the judge
import judge  # noqa: E402


def _answer(picks, parse_ok=True, dropped=(), raw="[]", ctx_names=("Карма Кава", "Skavaridka", "Flowering coffee gallery")):
    ctx = [{"id": i + 1, "name": n, "category": "кав'ярня", "district": "Центр", "tags": [], "description": f"опис {n}", "address": "a", "price_level": "$"}
           for i, n in enumerate(ctx_names)]
    return {"answer_id": "q99:v0", "query_id": "q99", "query": "куди з собакою", "kind": "simple", "split": "dev", "prompt_version": "v0",
            "context": ctx, "picks": picks, "parse_ok": parse_ok, "dropped_ids": list(dropped), "raw_output": raw, "shown_as": "semantic_rag"}


GOOD_JUDGE = {"claims": [{"venue_id": 1, "claim": "дружня до собак", "supported": True, "evidence": "дружня до собак"}],
              "relevance": {"verdict": "pass", "reason": "ok"}, "completeness": {"verdict": "pass", "reason": "ok"},
              "language": {"verdict": "pass", "reason": "ok"}}


def test_parse_judge_json_accepts_good_output_and_rejects_bad_shapes():
    out = judge.parse_judge_json("```json\n" + json.dumps(GOOD_JUDGE, ensure_ascii=False) + "\n```", {1})
    assert out["claims"][0]["supported"] is True and out["relevance"]["verdict"] == "pass"
    for bad in ("not json", "[]", json.dumps({**GOOD_JUDGE, "claims": "x"}),
                json.dumps({**GOOD_JUDGE, "relevance": {"verdict": "maybe"}}),
                json.dumps({**GOOD_JUDGE, "language": None}),
                json.dumps({**GOOD_JUDGE, "claims": [{"venue_id": 1, "claim": "x", "supported": "yes"}]}),
                json.dumps({**GOOD_JUDGE, "claims": [{"venue_id": 7, "claim": "x", "supported": True}]})):      # venue 7 is not in the answer
        with pytest.raises(judge.JudgeFormatError):
            judge.parse_judge_json(bad, {1})
    assert judge.parse_judge_json(json.dumps({**GOOD_JUDGE, "claims": []}), set())["claims"] == []              # an empty answer has no claims


def test_faithfulness_and_overall_follow_the_rubric_rule_not_the_models_opinion():
    base = judge.parse_judge_json(json.dumps(GOOD_JUDGE), {1})
    assert judge.derive_verdicts(base)["overall"] == "pass"
    unsupported = judge.parse_judge_json(json.dumps({**GOOD_JUDGE, "claims": GOOD_JUDGE["claims"] + [{"venue_id": 1, "claim": "є Wi-Fi", "supported": False, "evidence": "немає"}]}), {1})
    d = judge.derive_verdicts(unsupported)
    assert d["faithfulness"]["verdict"] == "fail" and "Wi-Fi" in d["faithfulness"]["reason"] and d["overall"] == "fail"
    bad_rel = judge.parse_judge_json(json.dumps({**GOOD_JUDGE, "relevance": {"verdict": "fail", "reason": "x"}}), {1})
    assert judge.derive_verdicts(bad_rel)["overall"] == "fail"
    bad_lang = judge.parse_judge_json(json.dumps({**GOOD_JUDGE, "language": {"verdict": "fail", "reason": "x"}}), {1})
    assert judge.derive_verdicts(bad_lang)["overall"] == "pass"                       # language and completeness are not part of overall


def test_deterministic_checks():
    cat = ["Карма Кава", "Skavaridka", "Flowering coffee gallery", "Trattoria Parmigiano", "Kul'tura", "Edes"]
    clean = judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "Дружня до собак."}]), cat)
    assert clean["flags"] == [] and clean["picks_in_context"] and not clean["abstained"]
    outside = judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "Краще, ніж Trattoria Parmigiano."}]), cat)
    assert "names_venue_outside_context" in outside["flags"] and outside["outside_names"] == ["Trattoria Parmigiano"]
    assert judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "Також є Skavaridka поруч."}]), cat)["flags"] == []     # a CONTEXT venue is fine
    assert "names_venue_outside_context" in judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "Edes? ні"}]), cat)["flags"]   # whole word, 4 letters: matched
    assert judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "Abc тут"}]), cat + ["Abc"])["flags"] == []                 # names under 4 letters are too ambiguous to match
    assert judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "Edesa нічого"}]), cat)["flags"] == []                      # only whole words
    long = judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "а" * 301}]))
    assert "reason_too_long" in long["flags"] and long["longest_reason_chars"] == 301
    assert "json_or_markup_in_reason" in judge.deterministic_checks(_answer([{"venue_id": 1, "reason": '{"venue_id": 1}'}]))["flags"]
    assert "identical_reasons" in judge.deterministic_checks(_answer([{"venue_id": 1, "reason": "x"}, {"venue_id": 2, "reason": "x"}]))["flags"]
    assert "returned_ids_not_retrieved" in judge.deterministic_checks(_answer([], dropped=[9]))["flags"]
    empty = judge.deterministic_checks(_answer([]))
    assert empty["abstained"] and empty["flags"] == []                                  # a deliberate [] is not a flag
    prose = judge.deterministic_checks(_answer([], parse_ok=False, raw="Вибач, нічого не знайшла."))
    assert prose["prose_instead_of_json"] and {"unparseable_output", "prose_instead_of_json"} <= set(prose["flags"]) and not prose["abstained"]
    assert "picked_from_empty_context" in judge.deterministic_checks({**_answer([{"venue_id": 1, "reason": "x"}]), "context": []})["flags"]


def test_judge_prompt_contains_rubric_context_and_answer_but_not_kind_or_split():
    a = _answer([{"venue_id": 1, "reason": "Дружня до собак."}])
    pr = judge.build_judge_prompt("J1", a, "RUBRIC-TEXT-HERE")
    assert "RUBRIC-TEXT-HERE" in pr and "куди з собакою" in pr and "Дружня до собак." in pr and "Карма Кава" in pr
    assert '"kind"' not in pr and "simple" not in pr and "dev" not in pr.split("QUERY:")[1]
    assert judge.cache_key("J1", "m", a, "r") != judge.cache_key("J2", "m", a, "r") != judge.cache_key("J1", "m2", a, "r")


def test_models_listing_and_the_judge_cannot_be_the_generator(tmp_path):
    class M:
        def __init__(self, name, actions): self.name, self.supported_actions = name, actions
    class C:
        class models:
            @staticmethod
            def list(): return [M("models/gemini-3.5-flash", ["generateContent"]), M("models/gemini-embedding-001", ["embedContent"]), M("models/imagen-x", ["predict"])]
    assert judge.list_models(C) == ["gemini-3.5-flash"]
    args = argparse.Namespace(model=lj.GENERATOR_MODEL, list_models=False)
    with pytest.raises(SystemExit) as e:
        judge.run(args)
    assert "must not be the generator" in str(e.value)


class FakeJudgeGemini:
    def __init__(self, client, max_requests, sleep):
        self.requests, self.prompts = 0, []

    def generate(self, model, prompt, *, temperature=None, json_mode=False, label="x"):
        self.requests += 1
        self.prompts.append(prompt)
        assert temperature == 0 and json_mode                                         # the judge is deterministic and asks for JSON
        text = "this is not json" if "ЗЛАМАЙ" in prompt else json.dumps(GOOD_JUDGE, ensure_ascii=False)
        return {"text": text, "latency_s": 0.01, "retries": 0, "in_tokens": 500, "out_tokens": 100}


def _judge_args(tmp_path, **kw):
    base = dict(model="", list_models=False, answers=str(tmp_path / "answers.jsonl"), labels=str(tmp_path / "human_labels.json"), split="all",
                judge_prompt="J1", answers_version="v0", out=str(tmp_path / "out.json"), sleep=0.0, timeout=5.0, max_requests=50,
                allow_unlabelled=False, dry_run=False, yes=True)
    base.update(kw)
    return argparse.Namespace(**base)


def test_judge_refuses_before_labelling_then_runs_caches_and_does_not_cache_format_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(lj, "BUDGET_PATH", tmp_path / "b.json")
    monkeypatch.setattr(lj, "DATA_DIR", tmp_path)
    monkeypatch.setattr(judge, "CACHE", tmp_path / "jc.json")
    rows = [{**_answer([{"venue_id": 1, "reason": "Дружня до собак."}]), "answer_id": f"q0{i}:v0", "query": "ЗЛАМАЙ" if i == 3 else f"запит {i}"} for i in (1, 2, 3)]
    (tmp_path / "answers.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    made = []
    factory = lambda c, n, s: made.append(FakeJudgeGemini(c, n, s)) or made[-1]       # noqa: E731

    with pytest.raises(SystemExit) as e:                                                # no human labels yet -> refuses, sends nothing
        judge.run(_judge_args(tmp_path), factory)
    assert "no human label" in str(e.value) and not made

    labels = {"version": 1, "labels": {r["answer_id"]: {"faithfulness": "pass"} for r in rows}}
    (tmp_path / "human_labels.json").write_text(json.dumps(labels), encoding="utf-8")
    assert judge.run(_judge_args(tmp_path, dry_run=True), factory) == 0 and not made and not (tmp_path / "out.json").exists()

    assert judge.run(_judge_args(tmp_path), factory) == 0
    res = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert res["meta"]["judge_model"] == judge.DEFAULT_JUDGE_MODEL and res["meta"]["judge_prompt_version"] == "J1"
    assert res["results"]["q01:v0"]["overall"] == "pass" and res["results"]["q01:v0"]["deterministic"]["flags"] == []
    assert "error" in res["results"]["q03:v0"]                                          # the broken JSON is reported, not hidden
    assert made[0].requests == 3
    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["used"] == 3 and json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["cap"] == 400
    assert len(json.loads((tmp_path / "jc.json").read_text(encoding="utf-8"))) == 2     # only the 2 good judgements are cached

    assert judge.run(_judge_args(tmp_path), factory) == 0                               # second run: the 2 cached ones are free, only the failed one is retried
    assert made[1].requests == 1
    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["used"] == 4


# ------------------------------------------------------------------------------------------------ daily quota
def test_daily_quota_429_stops_at_once_and_a_transient_429_is_still_retried():
    import lj_common as lj

    calls = []

    class DailyClient:
        def fn(self):
            calls.append(1)
            raise RuntimeError("429 RESOURCE_EXHAUSTED. Quota exceeded ... GenerateRequestsPerDayPerProjectPerModel-FreeTier ... retry in 12h55m")

    g = lj.Gemini(DailyClient(), max_requests=10, sleep=0.0, sleep_fn=lambda s: None)
    with pytest.raises(lj.DailyQuotaExceeded):
        g._call(DailyClient().fn, "x")
    assert g.requests == 1                                      # no 3 wasted retries against the budget

    n = []

    def flaky():
        n.append(1)
        if len(n) < 3:
            raise RuntimeError("429 RESOURCE_EXHAUSTED per-minute limit, retry in 20s")
        return "ok"

    g2 = lj.Gemini(None, max_requests=10, sleep=0.0, sleep_fn=lambda s: None)
    assert g2._call(flaky, "y") == "ok" and g2.requests == 3    # a per-minute 429 is retried as before


# ------------------------------------------------------------------------------------------------ Gemma as the judge
def test_parser_extracts_json_surrounded_by_prose_and_gemma_gets_no_json_mode():
    import judge as jd
    import lj_common as lj

    good = ('{"claims": [{"venue_id": 1, "claim": "has a terrace", "supported": true, "evidence": "tag"}], '
            '"relevance": {"verdict": "pass", "reason": "ok"}, "completeness": {"verdict": "pass", "reason": "ok"}, "language": {"verdict": "pass", "reason": "ok"}}')
    assert jd.parse_judge_json(f"Here is my verdict:\n{good}\nHope it helps.", {1})["relevance"]["verdict"] == "pass"
    assert jd.parse_judge_json(f"```json\n{good}\n```", {1})["claims"][0]["supported"] is True

    seen = {}

    class R:
        text, usage_metadata = "{}", None

    class Models:
        def generate_content(self, model, contents, config):
            seen[model] = config
            return R()

    class Client:
        models = Models()

    g = lj.Gemini(Client(), max_requests=5, sleep=0.0, sleep_fn=lambda s: None)
    g.generate("gemma-4-31b-it", "p", temperature=0, json_mode=True)
    g.generate("gemini-3.5-flash", "p", temperature=0, json_mode=True)
    assert getattr(seen["gemma-4-31b-it"], "response_mime_type", None) is None
    assert seen["gemini-3.5-flash"].response_mime_type == "application/json"


def test_parser_accepts_camel_case_venue_key():
    import judge as jd

    text = ('{"claims": [{"venueId": 7, "claim": "works on Sunday", "supported": true, "evidence": "daily 10-22"}], '
            '"relevance": {"verdict": "pass", "reason": "ok"}, "completeness": {"verdict": "pass", "reason": "ok"}, "language": {"verdict": "pass", "reason": "ok"}}')
    assert jd.parse_judge_json(text, {7})["claims"][0]["venue_id"] == 7
    with pytest.raises(jd.JudgeFormatError):
        jd.parse_judge_json(text.replace("venueId", "venue"), {7})


def test_unparseable_generator_output_is_not_sent_to_the_judge_and_is_not_an_empty_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(lj, "BUDGET_PATH", tmp_path / "b.json")
    monkeypatch.setattr(lj, "DATA_DIR", tmp_path)
    monkeypatch.setattr(judge, "CACHE", tmp_path / "jc.json")
    good = {**_answer([{"venue_id": 1, "reason": "Дружня до собак."}]), "answer_id": "q01:v2", "query": "запит 1", "prompt_version": "v2"}
    broken = {**_answer([]), "answer_id": "q02:v2", "query": "запит 2", "prompt_version": "v2", "parse_ok": False, "raw_output": '[{"id": 1, "reason": "x"}]'}
    (tmp_path / "answers.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (good, broken)), encoding="utf-8")
    made = []
    factory = lambda c, n, s: made.append(FakeJudgeGemini(c, n, s)) or made[-1]       # noqa: E731
    args = _judge_args(tmp_path, answers_version="v2", allow_unlabelled=True)
    assert judge.run(args, factory) == 0
    res = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["results"]
    assert made[0].requests == 1 and "overall" in res["q01:v2"]
    assert "not parseable" in res["q02:v2"]["error"] and "overall" not in res["q02:v2"]
