"""Offline tests for build_embeddings: planning, batching, budget guard, parsing."""
from types import SimpleNamespace

import pytest

import build_embeddings as be

V = [
    {"id": 1, "name": "А", "category": "бар", "district": "", "tags": ["x"], "description": "d1"},
    {"id": 2, "name": "Б", "category": "кав'ярня", "district": "Центр", "tags": [], "description": "d2"},
]
MODEL = be.et.EMBEDDING_MODEL


def _hash(v):
    return be.et.content_hash(be.et.build_embedding_text(v))


def test_plan_embeds_everything_when_table_is_empty():
    plan = be.plan_work(V, {}, MODEL)
    assert [p[0] for p in plan.to_embed] == [1, 2] and plan.unchanged == 0


def test_plan_skips_unchanged_and_reembeds_changed_text_or_model():
    existing = {1: (_hash(V[0]), MODEL), 2: ("old-hash", MODEL)}
    plan = be.plan_work(V, existing, MODEL)
    assert [p[0] for p in plan.to_embed] == [2] and plan.unchanged == 1
    plan = be.plan_work(V, {1: (_hash(V[0]), "other-model"), 2: (_hash(V[1]), MODEL)}, MODEL)
    assert [p[0] for p in plan.to_embed] == [1]


def test_plan_force_and_stale():
    existing = {1: (_hash(V[0]), MODEL), 2: (_hash(V[1]), MODEL), 99: ("h", MODEL)}
    assert len(be.plan_work(V, existing, MODEL, force=True).to_embed) == 2
    assert be.plan_work(V, existing, MODEL).stale_ids == [99]


def test_parse_vector_text():
    assert be.parse_vector_text("[0.5,-1,2.25]") == [0.5, -1.0, 2.25]


class FakeClient:
    def __init__(self, fail_first=0):
        self.calls, self.fail_first = [], fail_first
        self.models = self

    def embed_content(self, model, contents, config):
        self.calls.append((model, list(contents), config.task_type, config.output_dimensionality))
        if self.fail_first > 0:
            self.fail_first -= 1
            raise RuntimeError("503")
        return SimpleNamespace(embeddings=[SimpleNamespace(values=[3.0, 4.0]) for _ in contents])


def _embed(client, texts, **kw):
    return be.embed_texts(client, texts, task_type="RETRIEVAL_DOCUMENT", model="m", dims=2,
                          _sleep=lambda s: None, **kw)


def test_embed_batches_normalises_and_uses_document_task():
    c = FakeClient()
    out = _embed(c, ["a", "b", "c"], batch_size=2)
    assert len(c.calls) == 2 and [len(x[1]) for x in c.calls] == [2, 1]
    assert c.calls[0][2] == "RETRIEVAL_DOCUMENT" and c.calls[0][3] == 2
    assert out[0] == pytest.approx([0.6, 0.8])


def test_retry_then_success_counts_every_request():
    c = FakeClient(fail_first=2)
    counter = {"requests": 0}
    _embed(c, ["a"], batch_size=5, counter=counter, max_requests=10)
    assert counter["requests"] == 3


def test_budget_guard_stops_before_exceeding():
    c = FakeClient()
    with pytest.raises(be.BudgetExceeded):
        _embed(c, ["a", "b", "c"], batch_size=1, max_requests=2)
    assert len(c.calls) == 2


def test_gives_up_after_retries():
    with pytest.raises(RuntimeError):
        _embed(FakeClient(fail_first=99), ["a"], retries=2, max_requests=10)
