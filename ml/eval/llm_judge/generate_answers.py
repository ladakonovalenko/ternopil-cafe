"""Generate the RAG answers for the 50 queries (Phase A, step A3). No database is used.

    python ml/eval/llm_judge/generate_answers.py --dry-run     # the plan and the request count; no API calls, nothing written
    python ml/eval/llm_judge/generate_answers.py               # about 51 requests (1 embedding batch + 50 generations)
    python ml/eval/llm_judge/generate_answers.py --limit 2     # a trial

What happens for every query: embed it (RETRIEVAL_QUERY; cached in ml/data/query_embeddings.json, shared with notebook 03, so the 25
gold queries cost nothing), take the top-5 venues by cosine similarity from the exported snapshot, build the backend's RAG prompt, call
`gemini-3.1-flash-lite`, parse with the BACKEND'S OWN parse_rag_answer (ids that were not retrieved are dropped), and append one line to
answers.jsonl with everything needed to judge it later (the exact context the model saw, the raw text, the picks, tokens, latency).

Finished answers are never repeated (cache by `query_id:prompt_version`), so re-running costs nothing. Every request counts against
the counter of this work (ml/data/gemini_budget_llm_judge.json, cap 400), retries included.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lj_common as lj  # noqa: E402
import prompts  # noqa: E402
from lj_common import budget  # noqa: E402

import build_embeddings as be  # noqa: E402  (ml/scripts; loads backend/app/embedding_text.py as `et`)
import devguard  # noqa: E402

et = be.et


def parse_answer(raw: str, allowed_ids: set[int], parser=None) -> dict:
    """What the API does with the model text, step by step. Returns picks, the dropped ids and whether it parsed."""
    parser = parser or lj.load_backend_function("parse_rag_answer")
    try:
        picks = [{"venue_id": vid, "reason": reason} for vid, reason in parser(raw, allowed_ids)]
        parse_ok = True
    except Exception:  # noqa: BLE001 - a malformed answer is a result too: the API then shows plain retrieval
        picks, parse_ok = [], False
    dropped: list[int] = []
    if parse_ok:
        try:
            text = (raw or "").strip()
            if text.startswith("```"):
                text = text.strip("`").removeprefix("json").strip()
            dropped = sorted({int(i["venue_id"]) for i in json.loads(text)} - allowed_ids)
        except Exception:  # noqa: BLE001
            pass
    return {"picks": picks, "parse_ok": parse_ok, "dropped_ids": dropped,
            "shown_as": "semantic_rag" if picks else "semantic"}          # empty or unparseable -> plain retrieval, no reasons


def make_answer(q: dict, version: str, template: str, top: list[tuple[int, float]], rows: list[dict], gen_result: dict,
                model: str, k: int, parser=None) -> dict:
    allowed = {r["id"] for r in rows}
    parsed = parse_answer(gen_result["text"], allowed, parser)
    return {
        "answer_id": lj.answer_id(q["id"], version), "query_id": q["id"], "query": q["text"], "kind": q["kind"], "split": q["split"],
        "prompt_version": version, "prompt_sha256": prompts.sha(template), "generator_model": model, "k": k,
        "retrieved": [{"id": vid, "score": round(score, 4)} for vid, score in top],
        "context": rows, "raw_output": gen_result["text"], **parsed,
        "latency_s": round(gen_result["latency_s"], 3), "retries": gen_result["retries"],
        "in_tokens": gen_result["in_tokens"], "out_tokens": gen_result["out_tokens"],
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def matches_redo(a: dict, redo: str) -> bool:
    return bool(redo) and (a["query_id"] == redo or redo.lower() in a["query"].lower())


def plan(queries: list[dict], version: str, answers_path: Path, qcache_path: Path, only: set[str] | None = None, limit: int = 0,
         redo: str = "") -> dict:
    rows = lj.read_jsonl(answers_path)
    existing = {a["answer_id"] for a in rows if not (a["prompt_version"] == version and matches_redo(a, redo))}
    chosen = [q for q in queries if (not only or q["id"] in only)]
    if limit:
        chosen = chosen[:limit]
    todo = [q for q in chosen if lj.answer_id(q["id"], version) not in existing]
    cache = json.loads(qcache_path.read_text(encoding="utf-8")) if qcache_path.exists() else {}
    missing = sorted({q["text"] for q in todo if lj.query_key(et.EMBEDDING_MODEL, et.EMBEDDING_DIMENSIONS, q["text"]) not in cache})
    embed_requests = -(-len(missing) // 25)
    return {"chosen": chosen, "todo": todo, "missing_embeddings": missing, "embed_requests": embed_requests,
            "requests": embed_requests + len(todo)}


def run(args, gemini_factory=None) -> int:
    devguard.load_ml_env()
    queries = lj.load_queries()
    version = args.version
    template = prompts.get_template(version)
    answers_path = Path(args.answers)
    p = plan(queries, version, answers_path, lj.QUERY_CACHE, set(args.only.split(",")) if args.only else None, args.limit, args.redo)

    print(f"{len(p['chosen'])} queries chosen, {len(p['chosen']) - len(p['todo'])} already answered ({version}), {len(p['todo'])} to generate.")
    print(f"New query embeddings needed: {len(p['missing_embeddings'])} ({p['embed_requests']} request(s)); generations: {len(p['todo'])}.")
    print(f"About {p['requests']} Gemini requests (+ retries) with model {lj.GENERATOR_MODEL}, prompt {version} ({prompts.sha(template)}).")
    for need in (lj.DATA_DIR / "venues.csv", lj.DATA_DIR / "embeddings.parquet"):
        if not need.exists():
            sys.exit(f"Missing {need}. It is produced by export_data.py and build_embeddings.py in the dev-run (git-ignored).")
    venues = {v["id"]: v for v in lj.load_venues()}
    ids, matrix = lj.load_embeddings(et.EMBEDDING_MODEL)
    if set(ids) != set(venues):
        sys.exit(f"venues.csv has {len(venues)} venues but embeddings.parquet has {len(ids)} for {et.EMBEDDING_MODEL}: re-run build_embeddings.py")
    print(f"Snapshot: {len(venues)} venues, {len(ids)} embeddings. No database is used.")
    s = lj.budget_status()
    print(f"Budget of this work: {s['used']} of {s['cap']} used, this run needs about {p['requests']}.")
    if args.dry_run:
        print("--dry-run: nothing was sent and nothing was written.")
        return 0
    if not p["todo"]:
        print("Nothing to do.")
        return 0
    try:
        budget.check(p["requests"], lj.BUDGET_PATH)
    except budget.BudgetExceeded as e:
        sys.exit(str(e))
    if p["requests"] > args.max_requests:
        sys.exit(f"Needs about {p['requests']} requests but --max-requests is {args.max_requests}.")
    if not args.yes and input("Send these requests to Gemini (no database is touched)? [y/N] ").lower() != "y":
        sys.exit("Cancelled.")

    if args.redo:                                         # forget the matching saved answers (after the confirmation), then regenerate them
        rows = lj.read_jsonl(answers_path)
        keep = [a for a in rows if not (a["prompt_version"] == version and matches_redo(a, args.redo))]
        answers_path.write_text("".join(json.dumps(a, ensure_ascii=False) + "\n" for a in keep), encoding="utf-8")
        print(f"--redo: {len(rows) - len(keep)} saved answer(s) forgotten")

    if gemini_factory is None:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            sys.exit("GEMINI_API_KEY is not set (put it in ml/.env; the old key was deleted, make a new one).")
        client = lj.make_client(key, args.timeout)
    else:
        client = None
    gem = (gemini_factory or (lambda c, n, sl: lj.Gemini(c, n, sl)))(client, args.max_requests, args.sleep)
    parser = lj.load_backend_function("parse_rag_answer")
    ok = True
    try:
        qvecs = embed_missing(client, gem, p, lj.QUERY_CACHE) if p["missing_embeddings"] else {}
        cache = json.loads(lj.QUERY_CACHE.read_text(encoding="utf-8")) if lj.QUERY_CACHE.exists() else {}
        for n, q in enumerate(p["todo"], 1):
            vec = cache[lj.query_key(et.EMBEDDING_MODEL, et.EMBEDDING_DIMENSIONS, q["text"])]
            top = lj.retrieve(vec, ids, matrix, args.k)
            rows = lj.context_rows(top, venues)
            res = gem.generate(lj.GENERATOR_MODEL, lj.build_prompt(template, rows, q["text"]), label=f"generate {q['id']}")
            ans = make_answer(q, version, template, top, rows, res, lj.GENERATOR_MODEL, args.k, parser)
            lj.append_jsonl(answers_path, ans)                          # progress is never lost
            print(f"[{n}/{len(p['todo'])}] {q['id']} {len(ans['picks'])} picks"
                  f"{'  (dropped ids ' + str(ans['dropped_ids']) + ')' if ans['dropped_ids'] else ''}"
                  f"{'  (UNPARSEABLE)' if not ans['parse_ok'] else ''} | {q['text'][:44]}")
            time.sleep(args.sleep)
    except budget.BudgetExceeded as e:
        ok = False
        print(str(e))
    finally:
        used = budget.record(gem.requests, f"llm_judge generate {version}", lj.BUDGET_PATH)
        print(f"Gemini requests this run: {gem.requests}. Total for this work: {used} of {lj.budget_status()['cap']}.")
    summarize(answers_path, version)
    return 0 if ok else 1


def embed_missing(client, gem, p: dict, qcache_path: Path) -> dict:
    cache = json.loads(qcache_path.read_text(encoding="utf-8")) if qcache_path.exists() else {}
    counter = {"requests": 0}
    try:
        vecs = be.embed_texts(client, p["missing_embeddings"], task_type=et.TASK_QUERY, model=et.EMBEDDING_MODEL,
                              dims=et.EMBEDDING_DIMENSIONS, batch_size=25, max_requests=3, counter=counter)
    finally:
        gem.requests += counter["requests"]                         # counted in the same total as the generations
    cache.update({lj.query_key(et.EMBEDDING_MODEL, et.EMBEDDING_DIMENSIONS, t): v for t, v in zip(p["missing_embeddings"], vecs)})
    qcache_path.write_text(json.dumps(cache), encoding="utf-8")
    print(f"Embedded {len(vecs)} new queries with {counter['requests']} request(s); cache: {qcache_path.name}")
    return cache


def summarize(answers_path: Path, version: str) -> None:
    rows = [a for a in lj.read_jsonl(answers_path) if a["prompt_version"] == version]
    if not rows:
        return
    empty = sum(1 for a in rows if not a["picks"])
    bad = sum(1 for a in rows if not a["parse_ok"])
    dropped = sum(1 for a in rows if a["dropped_ids"])
    print(f"\n{len(rows)} answers ({version}): {empty} empty (the model found nothing), {bad} unparseable, {dropped} with ids that were not retrieved")
    print(f"tokens: input mean {sum(a['in_tokens'] for a in rows) / len(rows):.0f}, output mean {sum(a['out_tokens'] for a in rows) / len(rows):.0f}")
    print(f"Saved {answers_path}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--version", default="v0", help="prompt version (v0 = the current backend prompt)")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--only", default="", help="comma-separated query ids")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--redo", default="", help="forget saved answers whose query id equals this or whose text contains it, then regenerate")
    ap.add_argument("--sleep", type=float, default=6.0, help="seconds between Gemini calls (the free tier allows about 10 requests per minute)")
    ap.add_argument("--timeout", type=float, default=90.0)
    ap.add_argument("--max-requests", type=int, default=70, help="hard cap for this run (retries count)")
    ap.add_argument("--answers", default=str(lj.ANSWERS))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    sys.exit(run(ap.parse_args()))


if __name__ == "__main__":
    main()
