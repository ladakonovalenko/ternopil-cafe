"""Unit tests for the dev-run tools: devguard, budget, dev_latency helpers, smoke_semantic helpers, run_local_backend.

No database and no Gemini are used here (the end-to-end path is exercised by the rehearsal described in DEV_RUN_GUIDE).
"""
import json
import math
from pathlib import Path

import pytest

import budget
import dev_latency as dl
import devguard
import run_local_backend as rlb
import smoke_semantic as sm

PROD = "postgresql://owner:pw@ep-prod-1-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require"
DEV = "postgresql://owner:pw@ep-dev-2-pooler.eu-central-1.aws.neon.tech/neondb?sslmode=require"


# ---------------------------------------------------------------- devguard
def test_parse_env_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text('# c\nA=1\nB = "two words"\nexport C=\'x\'\nD=val # trailing\nbad line\n1X=no\n', encoding="utf-8")
    assert devguard.parse_env_file(f) == {"A": "1", "B": "two words", "C": "x", "D": "val"}


def test_prod_problems_same_string_same_host_and_hint():
    assert devguard.prod_problems(DEV, DEV)
    assert not devguard.prod_problems(DEV, PROD.replace("-pooler", ""))        # a different host: no reason to refuse
    assert devguard.prod_problems(PROD.replace("-pooler", ""), PROD)           # pooled vs direct of the SAME endpoint
    assert devguard.prod_problems(DEV, None, "ep-dev-2.eu-central-1.aws.neon.tech")
    assert not devguard.prod_problems(DEV, PROD, "ep-prod-1.eu-central-1.aws.neon.tech")
    assert devguard.prod_problems("")


def test_describe_target_hides_credentials_and_supports_socket_urls():
    assert "pw" not in devguard.describe_target(DEV) and "owner" not in devguard.describe_target(DEV)
    assert devguard.describe_target("postgresql://postgres:@/postgres?host=/tmp/pgdata") == "/tmp/pgdata/postgres"


def test_get_dev_url_refuses(monkeypatch):
    monkeypatch.setattr(devguard, "ENV_PATH", Path("/nonexistent/.env"))
    monkeypatch.setenv("DEV_DATABASE_URL", DEV)
    monkeypatch.setenv("DATABASE_URL", DEV)
    with pytest.raises(SystemExit):
        devguard.get_dev_url()
    monkeypatch.setenv("DATABASE_URL", PROD)
    assert devguard.get_dev_url() == DEV
    monkeypatch.delenv("DEV_DATABASE_URL")
    with pytest.raises(SystemExit):
        devguard.get_dev_url()


# ---------------------------------------------------------------- budget
def test_budget_counts_and_refuses_past_the_cap(tmp_path):
    p = tmp_path / "b.json"
    budget.check(10, p)
    assert budget.record(10, "a", p) == 10
    assert budget.record(0, "nothing", p) == 10
    s = budget.status(p)
    s["cap"] = 15
    p.write_text(json.dumps(s))
    budget.check(5, p)
    with pytest.raises(budget.BudgetExceeded):
        budget.check(6, p)


# ---------------------------------------------------------------- dev_latency helpers
def test_pctl():
    assert dl.pctl([1, 2, 3, 4, 5], 50) == 3
    assert dl.pctl([1, 2, 3, 4], 50) == 2.5
    assert dl.pctl([10], 95) == 10
    assert dl.pctl([0, 10], 95) == pytest.approx(9.5)
    assert math.isnan(dl.pctl([], 50))


def test_parse_ids_filters_and_tolerates_fences():
    assert dl.parse_ids('[{"venue_id": 3}, {"venue_id": 9}, {"venue_id": 3}]', {3, 4}) == [3]
    assert dl.parse_ids('```json\n[{"venue_id": "7", "reason": "x"}]\n```') == [7]
    with pytest.raises(Exception):
        dl.parse_ids("not json")


def test_prompts_use_the_backends_templates():
    rag = dl.grab_constant(dl.REPO_DIR / "backend" / "app" / "routers" / "semantic.py", "RAG_PROMPT")
    full = dl.grab_constant(dl.REPO_DIR / "backend" / "app" / "routers" / "search.py", "SYSTEM_PROMPT")
    assert "ЛИШЕ заклади" in rag and rag != full
    p = dl.rag_prompt(rag, [{"id": 1, "name": "Кава"}], "q?")
    assert p.endswith("Запит користувача: q?") and '"name": "Кава"' in p and "Знайдені заклади" in p
    assert "Список закладів" in dl.full_prompt(full, [{"id": 1}], "q?")


def test_summarize_shapes():
    e = lambda a, b, c, d: {"embed_s": a, "search_s": b, "rag": {"latency_s": c, "in_tokens": 600, "out_tokens": 50},
                            "full": {"latency_s": d, "in_tokens": 7000, "out_tokens": 90}}
    s = dl.summarize([e(0.2, 0.1, 1.0, 2.0), e(0.4, 0.3, 2.0, 4.0)])
    assert s["rag_total_s"]["p50"] == pytest.approx((1.3 + 2.7) / 2)
    assert s["rag_in_tokens_mean"] == 600 and s["full_in_tokens_mean"] == 7000
    assert s["embed_s"]["n"] == 2


def test_gemini_wrapper_counts_retries_and_stops_at_the_cap():
    calls = {"n": 0}

    class Client:
        class models:  # noqa: N801
            @staticmethod
            def generate_content(model, contents):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("429")
                return type("R", (), {"text": '[{"venue_id": 1, "reason": "x"}]',
                                      "usage_metadata": type("U", (), {"prompt_token_count": 10, "candidates_token_count": 5})()})()
    g = dl.Gemini(Client(), max_requests=3, sleep=0.0)
    out = g.generate("p", {1})
    assert out["ids"] == [1] and g.requests == 2          # the failed attempt counted too
    g.generate("p", {1})
    with pytest.raises(budget.BudgetExceeded):
        g.generate("p", {1})                              # 4th request > cap of 3


def test_gemini_latency_excludes_retry_pause(monkeypatch):
    """A 503 then success: the recorded latency is the successful call only, never the failed try or the backoff pause."""
    import time as _t
    pauses = []
    monkeypatch.setattr(dl.time, "sleep", lambda s: pauses.append(s))      # no real waiting, but we see the backoff

    class Client:
        calls = 0

        class models:
            @staticmethod
            def generate_content(**kw):
                Client.calls += 1
                if Client.calls == 1:
                    raise RuntimeError("503 UNAVAILABLE")
                return type("R", (), {"text": '[{"venue_id": 1, "reason": "x"}]',
                                      "usage_metadata": type("U", (), {"prompt_token_count": 10, "candidates_token_count": 5})()})()
    g = dl.Gemini(Client(), max_requests=5, sleep=2.0)
    out = g.generate("p", {1})
    assert pauses == [12.0]                    # a 12 s pause happened ...
    assert out["retries"] == 1 and out["latency_s"] < 1.0      # ... and is not in the latency


# ---------------------------------------------------------------- smoke_semantic helpers
def test_smoke_refuses_non_local_hosts():
    sm.assert_local("http://127.0.0.1:8000")
    sm.assert_local("http://localhost:8000/")
    for bad in ("https://ternopilcafes.com", "https://ternopil-cafe-backend.vercel.app", "http://10.0.0.5:8000"):
        with pytest.raises(SystemExit):
            sm.assert_local(bad)


def test_smoke_queries_are_distinct_and_summary_counts():
    assert len(set(sm.QUERIES)) == len(sm.QUERIES) >= 10
    rows = [{"mode": "retrieve", "status": 200, "seconds": 0.4, "source": "semantic"},
            {"mode": "rag", "status": 200, "seconds": 2.0, "source": "semantic_rag"},
            {"mode": "rag", "status": 200, "seconds": 3.0, "source": "semantic"},
            {"mode": "rag", "status": 200, "seconds": 3.5, "source": "fallback"},
            {"mode": "rag", "status": 500, "seconds": 1.0, "source": None}]
    s = sm.summarize(rows)
    assert s["ok"] == 4 and s["by_source"]["fallback"] == 1 and s["by_source"]["http 500"] == 1
    assert s["rag_without_explanations"] == 1
    assert sm.estimated_requests("retrieve", "semantic") == 1 and sm.estimated_requests("rag", "semantic_rag") == 2


# ---------------------------------------------------------------- run_local_backend
def test_backend_env_gets_the_dev_url_only(monkeypatch):
    monkeypatch.setattr(devguard, "ENV_PATH", Path("/nonexistent/.env"))
    monkeypatch.setenv("DEV_DATABASE_URL", DEV)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("VERCEL_ENV", "production")
    env = rlb.build_env({"GEMINI_API_KEY": "k", "PATH": "x", "VERCEL_ENV": "production"})
    assert env["DATABASE_URL"] == DEV and env["SEMANTIC_SEARCH_ENABLED"] == "true" and "VERCEL_ENV" not in env
    monkeypatch.setenv("DATABASE_URL", DEV)
    with pytest.raises(SystemExit):
        rlb.build_env({"GEMINI_API_KEY": "k", "DATABASE_URL": DEV})


# ---------------------------------------------------------------- resume_line (dummy numbers, only to test the wording logic)
import resume_line as rl  # noqa: E402


def _summary(diff, mrr=None):
    m = lambda a, b, c: {"mean": a, "lo": b, "hi": c}
    paired = {"R@5": m(*diff)}
    if mrr:
        paired["MRR"] = m(*mrr)
    return {"embedding_model": "gemini-embedding-001", "n_scored": 24,
            "dense": {"R@5": m(.6, .5, .7), "P@5": m(.4, .3, .5), "MRR": m(.8, .7, .9)},
            "paired_dense_minus_lexical": paired, "latency": None}


def test_resume_line_never_overclaims():
    assert "no difference can be claimed" in rl.lines(_summary((.03, -.01, .07)))["EN"]
    assert "dense is better" in rl.lines(_summary((.08, .02, .14)))["EN"]
    both = rl.lines(_summary((.08, -.03, .2), mrr=(.22, .07, .38)))["EN"]          # the real result: recall unclear, ranking better
    assert "no difference can be claimed" in both and "ranks the first relevant venue higher" in both
    noise = rl.lines(_summary((.075, 4.6e-18, .16)))["EN"]                         # an interval edge of 1e-18 is not evidence
    assert "no difference can be claimed" in noise and "dense is better" not in noise
    worse = rl.lines(_summary((-.09, -.16, -.02)))
    assert "WORSE" in worse["EN"] and "WARNING" in worse["NOTE"] and "ГІРШЕ" in worse["UA"]
    assert "95% CI" in worse["EN"] and "24" in worse["EN"]


def test_resume_line_refuses_without_a_summary_file(monkeypatch, tmp_path):
    monkeypatch.setattr(rl, "PATH", tmp_path / "missing.json")
    with pytest.raises(SystemExit):
        rl.main()
