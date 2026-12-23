"""Measure the REAL pipeline on the gold queries against the DEV branch: query embedding -> pgvector -> generation,
and the old "all venues in the prompt" design for comparison.

    python ml/scripts/dev_latency.py --limit 2     # try 2 queries first (about 6 Gemini requests)
    python ml/scripts/dev_latency.py               # all 25 gold queries (about 75 requests)

For every gold query it makes 3 Gemini requests: embed the query (RETRIEVAL_QUERY, like the API), generate with the
RAG prompt on the pgvector top-k, generate with the all-venues prompt. The three parts of the RAG latency are timed
separately (embedding, pgvector incl. connection, generation) with time.perf_counter().

Safety: only DEV_DATABASE_URL (devguard refuses production-looking strings); the database is used READ ONLY
(BEGIN READ ONLY); nothing is written except local files in ml/data/. The request budget (budget.py, cap 300 for the whole
dev-run) is checked before the start and updated after. Progress is saved after every query, so a re-run continues
where it stopped and never repeats a finished query (no wasted requests).

Output: ml/data/dev_run.json (everything) and ml/data/llm_eval_gold.json (the format notebook 03 section 5b reads).
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import json
import math
import os
import sys
import time
from pathlib import Path

ML_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = ML_DIR.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import budget  # noqa: E402
import build_embeddings as be  # noqa: E402  (also loads backend/app/embedding_text.py as `et`)
import devguard  # noqa: E402

et = be.et
GENERATION_MODEL = "gemini-3.1-flash-lite"       # the same model the API uses
OUT = ML_DIR / "data" / "dev_run.json"
OUT_NOTEBOOK = ML_DIR / "data" / "llm_eval_gold.json"
FIELDS = "id, name, category, district, tags, description, address, price_level"


# ----------------------------------------------------------------------------------------------- pure helpers
def grab_constant(path: Path, name: str) -> str:
    """Read a string constant from a backend module WITHOUT importing it (importing needs fastapi and env vars)."""
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise KeyError(name)


def pctl(values: list[float], q: float) -> float:
    """Percentile with linear interpolation (q in 0..100). Empty -> nan."""
    xs = sorted(values)
    if not xs:
        return float("nan")
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def parse_ids(raw: str, allowed: set[int] | None = None) -> list[int]:
    """The same parsing the API does: strip ``` fences, JSON array of {"venue_id": ..}; keep only allowed, unique ids."""
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    out: list[int] = []
    for item in json.loads(raw):
        vid = int(item["venue_id"])
        if (allowed is None or vid in allowed) and vid not in out:
            out.append(vid)
    return out


def rag_prompt(template: str, rows: list[dict], query: str) -> str:
    ctx = json.dumps(rows, ensure_ascii=False, default=str)
    return f"{template}\n\nЗнайдені заклади:\n{ctx}\n\nЗапит користувача: {query}"


def full_prompt(template: str, rows: list[dict], query: str) -> str:
    return f"{template}\n\nСписок закладів:\n{json.dumps(rows, ensure_ascii=False, default=str)}\n\nЗапит користувача: {query}"


def summarize(entries: list[dict]) -> dict:
    """p50 / p95 / mean per component, plus mean tokens. `entries` = the per-query dicts written by this script."""
    def col(get):
        vals = [get(e) for e in entries]
        return [v for v in vals if v is not None]

    def stats(vals):
        return {"p50": pctl(vals, 50), "p95": pctl(vals, 95), "mean": sum(vals) / len(vals) if vals else float("nan"), "n": len(vals)}

    rag_total = [e["embed_s"] + e["search_s"] + e["rag"]["latency_s"] for e in entries]
    return {
        "embed_s": stats(col(lambda e: e["embed_s"])),
        "pgvector_s": stats(col(lambda e: e["search_s"])),
        "rag_generation_s": stats(col(lambda e: e["rag"]["latency_s"])),
        "rag_total_s": stats(rag_total),
        "full_generation_s": stats(col(lambda e: e["full"]["latency_s"])),
        "rag_in_tokens_mean": sum(e["rag"]["in_tokens"] for e in entries) / max(len(entries), 1),
        "full_in_tokens_mean": sum(e["full"]["in_tokens"] for e in entries) / max(len(entries), 1),
        "rag_out_tokens_mean": sum(e["rag"]["out_tokens"] for e in entries) / max(len(entries), 1),
        "full_out_tokens_mean": sum(e["full"]["out_tokens"] for e in entries) / max(len(entries), 1),
    }


# ----------------------------------------------------------------------------------------------- the run
class Gemini:
    """Thin wrapper: counts every request (retries too), refuses to pass --max-requests, retries with a pause."""

    def __init__(self, client, max_requests: int, sleep: float):
        self.client, self.max_requests, self.sleep, self.requests = client, max_requests, sleep, 0
        self.last_s, self.last_retries = 0.0, 0        # duration of the LAST SUCCESSFUL call only, and how many attempts failed before it

    def _call(self, fn, label: str = "request"):
        for attempt in range(1, 4):
            if self.requests >= self.max_requests:
                raise budget.BudgetExceeded(f"--max-requests {self.max_requests} reached; stopping before more API calls")
            self.requests += 1
            print(f"    ... {label} (attempt {attempt}/3)", flush=True)     # so a stuck call is visible, not silent
            t0 = time.perf_counter()
            try:
                out = fn()
                self.last_s, self.last_retries = time.perf_counter() - t0, attempt - 1     # backoff pauses and failed tries are NOT latency
                return out
            except budget.BudgetExceeded:
                raise
            except Exception as e:  # noqa: BLE001
                print(f"    attempt {attempt}/3 failed: {type(e).__name__}: {str(e).splitlines()[0][:140]}")
                if attempt == 3:
                    raise
                time.sleep(self.sleep * 3 * 2 ** attempt)

    def embed(self, text: str) -> list[float]:
        from google.genai import types

        r = self._call(lambda: self.client.models.embed_content(
            model=et.EMBEDDING_MODEL, contents=[text],
            config=types.EmbedContentConfig(task_type=et.TASK_QUERY, output_dimensionality=et.EMBEDDING_DIMENSIONS)),
            "query embedding")
        return et.normalize(r.embeddings[0].values)

    def generate(self, prompt: str, allowed: set[int], label: str = "generation") -> dict:
        r = self._call(lambda: self.client.models.generate_content(model=GENERATION_MODEL, contents=prompt), label)
        dt = self.last_s
        try:
            ids, parse_ok = parse_ids(r.text, allowed), True
        except Exception:  # noqa: BLE001 - a malformed answer is a result too: we count it, like the API's fallback
            ids, parse_ok = [], False
        u = r.usage_metadata
        return {"ids": ids, "parse_ok": parse_ok, "latency_s": dt, "retries": self.last_retries, "prompt_chars": len(prompt),
                "in_tokens": int(getattr(u, "prompt_token_count", 0) or 0),
                "out_tokens": int(getattr(u, "candidates_token_count", 0) or 0)}


async def run(args) -> int:
    import asyncpg

    url = devguard.get_dev_url()
    print(f"Target: {devguard.describe_target(url)}  (DEV branch; READ ONLY, no writes)")
    queries = [q["text"] for q in json.loads((ML_DIR / "eval" / "gold_queries.json").read_text(encoding="utf-8"))["queries"]]
    if args.limit:
        queries = queries[:args.limit]

    state = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {"meta": {}, "queries": {}}
    if args.redo:      # drop already-saved entries whose query contains this text, so they are measured again
        dropped = [q for q in list(state["queries"]) if args.redo.lower() in q.lower()]
        for q in dropped:
            del state["queries"][q]
        print(f"--redo: {len(dropped)} saved entr{'y' if len(dropped) == 1 else 'ies'} will be measured again")
    todo = [q for q in queries if q not in state["queries"]]
    need = 3 * len(todo)
    print(f"{len(queries)} gold queries, {len(queries) - len(todo)} already done, {len(todo)} to run = about {need} Gemini requests.")
    if todo:
        try:
            budget.check(need)
        except budget.BudgetExceeded as e:
            sys.exit(str(e))
        if need > args.max_requests:
            sys.exit(f"Needs about {need} requests but --max-requests is {args.max_requests}. Raise it deliberately.")
        if not os.environ.get("GEMINI_API_KEY"):
            sys.exit("GEMINI_API_KEY is not set (put it in ml/.env).")
        if not args.yes and input("Run this against the DEV database and Gemini? [y/N] ").lower() != "y":
            sys.exit("Cancelled.")

    rag_template = grab_constant(REPO_DIR / "backend" / "app" / "routers" / "semantic.py", "RAG_PROMPT")
    full_template = grab_constant(REPO_DIR / "backend" / "app" / "routers" / "search.py", "SYSTEM_PROMPT")

    # warm-up (Neon may wake a sleeping compute: that must not pollute the first query's timing) + all venues once
    t0 = time.perf_counter()
    conn = await asyncpg.connect(url, statement_cache_size=0)
    try:
        async with conn.transaction(readonly=True):
            venues = [dict(r) for r in await conn.fetch(f"SELECT {FIELDS} FROM venues ORDER BY id")]
    finally:
        await conn.close()
    state["meta"].update({"warmup_connect_and_fetch_s": time.perf_counter() - t0, "n_venues": len(venues),
                          "embedding_model": et.EMBEDDING_MODEL, "generation_model": GENERATION_MODEL, "k": args.k})
    print(f"warm-up connection + {len(venues)} venues fetched in {state['meta']['warmup_connect_and_fetch_s']:.2f}s (not counted)")
    all_ids = {v["id"] for v in venues}

    gem = None
    if todo:
        from google import genai
        from google.genai import types

        # a per-request timeout: without it a stalled connection blocks the whole run forever (and Ctrl+C cannot interrupt it on Windows)
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(timeout=int(args.timeout * 1000)))
        gem = Gemini(client, args.max_requests, args.sleep)
    try:
        for n, q in enumerate(todo, 1):
            e: dict = {"query": q}
            vec = gem.embed(q); e["embed_s"] = gem.last_s

            t = time.perf_counter()
            conn = await asyncpg.connect(url, statement_cache_size=0)      # like the API: a new connection per request
            e["connect_s"] = time.perf_counter() - t
            try:
                async with conn.transaction(readonly=True):
                    t2 = time.perf_counter()
                    rows = [dict(r) for r in await conn.fetch(et.SEARCH_SQL, et.vector_literal(vec), args.k, et.EMBEDDING_MODEL)]
                    e["query_s"] = time.perf_counter() - t2
            finally:
                await conn.close()
            e["search_s"] = time.perf_counter() - t                        # connection + query, what a request pays
            e["top_ids"] = [r["id"] for r in rows]
            e["top_scores"] = [round(float(r["score"]), 4) for r in rows]
            ctx = [{k: r[k] for k in ("id", "name", "category", "district", "tags", "description", "address", "price_level")} for r in rows]

            time.sleep(args.sleep)
            e["rag"] = gem.generate(rag_prompt(rag_template, ctx, q), {r["id"] for r in rows}, "RAG generation")
            time.sleep(args.sleep)
            e["full"] = gem.generate(full_prompt(full_template, venues, q), all_ids, "all-venues generation")
            time.sleep(args.sleep)
            state["queries"][q] = e
            OUT.parent.mkdir(parents=True, exist_ok=True)
            OUT.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")   # progress is never lost
            print(f"[{n}/{len(todo)}] embed {e['embed_s']:.2f}s | pgvector {e['search_s']:.3f}s | RAG gen {e['rag']['latency_s']:.2f}s "
                  f"({e['rag']['in_tokens']} tok) | all-venues gen {e['full']['latency_s']:.2f}s ({e['full']['in_tokens']} tok) | {q[:40]}")
    finally:
        if gem:
            used = budget.record(gem.requests, "dev_latency")
            print(f"Gemini requests: {gem.requests} now, {used} of {budget.status()['cap']} in total.")

    done = [state["queries"][q] for q in queries if q in state["queries"]]
    if done:
        state["meta"]["summary"] = summarize(done)
        OUT.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        print_summary(state["meta"]["summary"], len(done))
    if len(done) == len(queries) and not args.limit:         # the file notebook 03 (section 5b) reads
        keep = ("ids", "latency_s", "in_tokens", "out_tokens")
        OUT_NOTEBOOK.write_text(json.dumps({"full": [{k: state["queries"][q]["full"][k] for k in keep} for q in queries],
                                            "rag": [{k: state["queries"][q]["rag"][k] for k in keep} for q in queries]}), encoding="utf-8")
        print(f"Wrote {OUT_NOTEBOOK.name} for the notebook.")
    print(f"Saved {OUT}")
    return 0


def print_summary(s: dict, n: int) -> None:
    print(f"\nLatency over {n} queries (seconds): p50 / p95")
    for key, label in [("embed_s", "query embedding"), ("pgvector_s", "pgvector (connect + search)"),
                       ("rag_generation_s", "RAG generation"), ("rag_total_s", "RAG total"), ("full_generation_s", "all-venues generation")]:
        print(f"  {label:30} {s[key]['p50']:6.2f} / {s[key]['p95']:6.2f}")
    print(f"  input tokens, mean: RAG {s['rag_in_tokens_mean']:.0f}  vs  all venues {s['full_in_tokens_mean']:.0f}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--limit", type=int, default=0, help="only the first N gold queries (a trial run)")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--sleep", type=float, default=2.0, help="seconds between Gemini calls")
    p.add_argument("--timeout", type=float, default=90.0, help="seconds to wait for one Gemini response before giving up and retrying")
    p.add_argument("--max-requests", type=int, default=110, help="hard cap for this script (retries count)")
    p.add_argument("--redo", default="", help="measure again the saved queries that contain this text (e.g. ones whose timing included a retry pause)")
    p.add_argument("--yes", action="store_true")
    sys.exit(asyncio.run(run(p.parse_args())))


if __name__ == "__main__":
    main()
