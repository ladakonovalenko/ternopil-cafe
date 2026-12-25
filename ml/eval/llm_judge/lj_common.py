"""Shared helpers for the LLM-judge tools: paths, data loading, local retrieval, prompt building, a Gemini wrapper with a budget.

Nothing here touches a database. Retrieval uses the snapshot that the dev-run already exported: ml/data/venues.csv and
ml/data/embeddings.parquet (the pgvector top-5 equalled this in-memory top-5 for 25 of 25 queries in notebook 03).

    python ml/eval/llm_judge/lj_common.py        # shows the request counter of this work (cap 400)
"""
from __future__ import annotations

import ast
import json
import math
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ML_DIR = HERE.parents[1]
REPO_DIR = ML_DIR.parent
sys.path.insert(0, str(ML_DIR / "scripts"))
sys.path.insert(0, str(HERE))

import budget  # noqa: E402
import prompts  # noqa: E402

DATA_DIR = ML_DIR / "data"
CACHE_DIR = DATA_DIR / "llm_judge"
QUERY_CACHE = DATA_DIR / "query_embeddings.json"              # the same cache notebook 03 uses (key: model|dims|text)
BUDGET_PATH = DATA_DIR / "gemini_budget_llm_judge.json"       # this work has its OWN counter; the dev-run counter is not touched
BUDGET_CAP = 400
GENERATOR_MODEL = "gemini-3.1-flash-lite"                      # what backend/app/routers/semantic.py uses
ANSWERS = HERE / "answers.jsonl"
HUMAN_LABELS = HERE / "human_labels.json"
SEMANTIC_PY = prompts.SEMANTIC_PY


# ------------------------------------------------------------------------------------------------ queries and answers
def load_queries(path: Path = HERE / "queries.json") -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))["queries"]


def read_jsonl(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append_jsonl(path: Path, row: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()


def answer_id(query_id: str, version: str) -> str:
    return f"{query_id}:{version}"


# ------------------------------------------------------------------------------------------------ backend code, reused
def load_backend_function(name: str, path: Path = SEMANTIC_PY):
    """Compile ONE function from a backend file (here: parse_rag_answer) so the real parsing logic is used, not a copy.

    The function must only need `json` (true for parse_rag_answer). Nothing else from the backend module is executed."""
    src = Path(path).read_text(encoding="utf-8")
    for node in ast.parse(src).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            ns: dict = {"json": json}
            exec(compile(ast.Module([node], []), str(path), "exec"), ns)    # noqa: S102 - our own repository file
            return ns[name]
    raise KeyError(name)


# ------------------------------------------------------------------------------------------------ data and retrieval
def load_venues(path: Path | None = None) -> list[dict]:
    """Venues as the generator sees them: the eight context fields, tags as a list (like the database array)."""
    import pandas as pd

    df = pd.read_csv(path or DATA_DIR / "venues.csv")
    out = []
    for r in df.to_dict("records"):
        def clean(v):
            return None if (v is None or (isinstance(v, float) and math.isnan(v)) or v == "") else v
        out.append({
            "id": int(r["id"]), "name": r["name"], "category": clean(r.get("category")), "district": clean(r.get("district")),
            "tags": [t for t in str(r.get("tags") if clean(r.get("tags")) else "").split("|") if t],
            "description": clean(r.get("description")), "address": clean(r.get("address")),
            "price_level": clean(r.get("price_level")),
        })
    return out


def load_embeddings(model: str, path: Path | None = None):
    """-> (ids list, unit-vector matrix) for one embedding model."""
    import numpy as np
    import pandas as pd

    df = pd.read_parquet(path or DATA_DIR / "embeddings.parquet")
    df = df[df["model_name"] == model].sort_values("venue_id")
    m = np.array([list(v) for v in df["embedding"]], dtype=float)
    m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)
    return [int(i) for i in df["venue_id"]], m


def retrieve(qvec, ids: list[int], matrix, k: int = 5) -> list[tuple[int, float]]:
    """Top-k by cosine similarity (unit vectors: a dot product); ties broken by the lower id. Same ranking as the pgvector query."""
    import numpy as np

    q = np.asarray(qvec, dtype=float)
    q = q / max(float(np.linalg.norm(q)), 1e-12)
    scores = matrix @ q
    order = sorted(range(len(ids)), key=lambda i: (-round(float(scores[i]), 12), ids[i]))[:k]
    return [(ids[i], float(scores[i])) for i in order]


def context_rows(top: list[tuple[int, float]], venues_by_id: dict[int, dict]) -> list[dict]:
    """The dicts that go into the prompt: exactly the context fields, in the backend's order."""
    return [{f: venues_by_id[vid][f] for f in prompts.CONTEXT_FIELDS} for vid, _ in top]


def build_prompt(template: str, rows: list[dict], query: str) -> str:
    """The same construction as semantic._apply_rag (a test checks the line is still in the backend)."""
    context = json.dumps(rows, ensure_ascii=False, default=str)
    return f"{template}\n\nЗнайдені заклади:\n{context}\n\nЗапит користувача: {query}"


def query_key(model: str, dims: int, text: str) -> str:
    return f"{model}|{dims}|{text}"


# ------------------------------------------------------------------------------------------------ Gemini with a budget
class DailyQuotaExceeded(budget.BudgetExceeded):
    """The free tier's PER-DAY limit of a model is used up. Retrying is pointless (the wait is hours), so the run stops cleanly:
    everything judged/generated so far is already cached and saved; the same command continues after the reset."""


def is_daily_quota_error(exc: Exception) -> bool:
    text = str(exc)
    return "429" in text and ("PerDay" in text or "per day" in text.lower())


class Gemini:
    """Counts EVERY request (retries too), refuses to pass `max_requests`, retries with a growing pause, has a per-request timeout.

    `last_s` is the duration of the last SUCCESSFUL call only (pauses and failed attempts are not latency)."""

    def __init__(self, client, max_requests: int, sleep: float = 2.0, sleep_fn=time.sleep):
        self.client, self.max_requests, self.sleep, self._sleep = client, max_requests, sleep, sleep_fn
        self.requests = 0
        self.last_s, self.last_retries = 0.0, 0

    def _call(self, fn, label: str):
        for attempt in range(1, 4):
            if self.requests >= self.max_requests:
                raise budget.BudgetExceeded(f"max {self.max_requests} requests for this run reached; stopping before more API calls")
            self.requests += 1
            print(f"    ... {label} (attempt {attempt}/3)", flush=True)
            t0 = time.perf_counter()
            try:
                out = fn()
                self.last_s, self.last_retries = time.perf_counter() - t0, attempt - 1
                return out
            except budget.BudgetExceeded:
                raise
            except Exception as e:  # noqa: BLE001 - any transient API error (503, 429, timeout) is retried
                print(f"    attempt {attempt}/3 failed: {type(e).__name__}: {str(e).splitlines()[0][:140]}")
                if is_daily_quota_error(e):
                    raise DailyQuotaExceeded(
                        "The free-tier DAILY limit of this model is used up (see the 429 above). Nothing is lost: finished work is saved and cached. "
                        "Run the same command again after the reset (midnight Pacific time = 10:00 in Kyiv in winter), or use another model with --model.") from e
                if attempt == 3:
                    raise
                self._sleep(self.sleep * 3 * 2 ** attempt)

    def generate(self, model: str, prompt: str, *, temperature: float | None = None, json_mode: bool = False, label: str = "generation") -> dict:
        from google.genai import types

        cfg = {}
        if temperature is not None:
            cfg["temperature"] = temperature
        if json_mode and not model.startswith("gemma"):        # JSON mode is not relied on for Gemma: the prompt asks for JSON and the parser extracts it
            cfg["response_mime_type"] = "application/json"
        config = types.GenerateContentConfig(**cfg) if cfg else None
        r = self._call(lambda: self.client.models.generate_content(model=model, contents=prompt, config=config), label)
        u = r.usage_metadata
        return {"text": r.text or "", "latency_s": self.last_s, "retries": self.last_retries,
                "in_tokens": int(getattr(u, "prompt_token_count", 0) or 0), "out_tokens": int(getattr(u, "candidates_token_count", 0) or 0)}


def make_client(api_key: str, timeout_s: float = 90.0):
    from google import genai
    from google.genai import types

    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=int(timeout_s * 1000)))


def budget_status() -> dict:
    budget.ensure(BUDGET_PATH, BUDGET_CAP)
    return budget.status(BUDGET_PATH)


if __name__ == "__main__":
    s = budget_status()
    print(f"LLM-judge work: {s['used']} of {s['cap']} Gemini requests used")
    for row in s["log"][-15:]:
        print(f"  {row['at']}  {row['n']:>3}  {row['label']}")
