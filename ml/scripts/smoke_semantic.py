"""Smoke test of GET /search/semantic against YOUR LOCAL backend (see run_local_backend.py).

    python ml/scripts/smoke_semantic.py                 # 12 queries x 2 modes (retrieve, rag), ~3-4 minutes
    python ml/scripts/smoke_semantic.py --show 3        # then print 3 saved examples in full

Why it is slow on purpose: the API allows 10 requests per minute per client (shared with the old search), so the
script waits --pause seconds (default 7) between requests. Every query is different, so the 5-minute response cache
never makes a timing look better than it is. It talks ONLY to a local address - never to Vercel or production.

Saved to ml/eval/smoke_results.json: query, mode, HTTP status, seconds, `source` and the list of venues
(id, name, score, reason). No personal data: the API returns only public venue information.
`source` tells you what really happened: "semantic" = pgvector only, "semantic_rag" = pgvector + LLM explanations,
"fallback" = the OLD search answered because embeddings/pgvector/Gemini-embedding failed (a problem to look at!).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

ML_DIR = Path(__file__).resolve().parents[1]
OUT = ML_DIR / "eval" / "smoke_results.json"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

QUERIES = [
    "тиха кав'ярня в центрі, де можна попрацювати",
    "де смачно поїсти піцу",
    "куди піти з собакою",
    "романтична вечеря на двох",
    "щось солодке до кави",
    "суші з доставкою",
    "місце, щоб відсвяткувати день народження",
    "крафтове пиво і закуски",
    "кава",                                   # one word
    "romantic dinner for two",                # another language
    "кафе з дитячим куточком",
    "купити телефон",                         # nothing to do with venues: RAG should return nothing relevant
]


def assert_local(base: str) -> None:
    host = (urlparse(base).hostname or "").lower()
    if host not in LOCAL_HOSTS:
        sys.exit(f"Refusing to call {host!r}: this smoke test talks only to a local backend ({sorted(LOCAL_HOSTS)}).")


def get_json(base: str, query: str, mode: str, k: int, timeout: float = 90.0) -> tuple[int, dict | None, float]:
    url = f"{base.rstrip('/')}/search/semantic?" + urllib.parse.urlencode({"q": query, "k": k, "mode": mode})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    dt = time.perf_counter() - t0
    try:
        return status, json.loads(body), dt
    except ValueError:
        return status, None, dt


def estimated_requests(mode: str, source: str | None) -> int:
    """Gemini requests the backend made for one call (an estimate for the shared budget): embedding + optional generation."""
    if source == "fallback":
        return 2                      # a failed/partial embedding attempt + the old search's generation
    return 1 if mode == "retrieve" else 2


def summarize(rows: list[dict]) -> dict:
    out: dict = {"calls": len(rows), "ok": sum(r["status"] == 200 for r in rows), "by_source": {}}
    for r in rows:
        key = r.get("source") or f"http {r['status']}"
        out["by_source"][key] = out["by_source"].get(key, 0) + 1
    for mode in ("retrieve", "rag"):
        ts = sorted(r["seconds"] for r in rows if r["mode"] == mode and r["status"] == 200)
        out[f"{mode}_median_s"] = ts[len(ts) // 2] if ts else None
    out["rag_without_explanations"] = sum(1 for r in rows if r["mode"] == "rag" and r.get("source") == "semantic")
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--base", default="http://127.0.0.1:8000")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--pause", type=float, default=7.0, help="seconds between requests (rate limit: 10 per minute)")
    p.add_argument("--show", type=int, default=0, help="print N saved examples (no requests) and exit")
    args = p.parse_args()

    if args.show:
        data = json.loads(OUT.read_text(encoding="utf-8"))
        for r in [x for x in data["results"] if x["mode"] == "rag" and x["status"] == 200][:args.show]:
            print(f"\n«{r['query']}»  [{r['mode']}, {r['seconds']:.2f}s, source={r['source']}]")
            for it in r["results"]:
                sc = f"{it['score']:.3f}" if it.get("score") is not None else "-"
                print(f"  {it['venue_id']:>4}  {it['name']}  score={sc}  {it['reason']}")
        return

    assert_local(args.base)
    status, body, _ = get_json(args.base, "тест", "retrieve", 1)
    if status == 404:
        sys.exit("404 from /search/semantic: the backend is running but SEMANTIC_SEARCH_ENABLED is not true. "
                 "Start it with ml/scripts/run_local_backend.py.")
    if status not in (200, 429):
        sys.exit(f"Backend answered HTTP {status} to the probe. Is run_local_backend.py running? Body: {body}")
    time.sleep(args.pause)

    rows, est = [], (1 if status == 200 else 0)          # the probe above made one embedding request too
    for q in QUERIES:
        for mode in ("retrieve", "rag"):
            status, body, dt = get_json(args.base, q, mode, args.k)
            if status == 429:
                print("  rate limit reached, waiting 65 s ...")
                time.sleep(65)
                status, body, dt = get_json(args.base, q, mode, args.k)
            source = (body or {}).get("source")
            est += estimated_requests(mode, source) if status == 200 else 0
            rows.append({"query": q, "mode": mode, "status": status, "seconds": round(dt, 3), "source": source,
                         "results": (body or {}).get("results", []) if status == 200 else [],
                         "error": None if status == 200 else str(body)[:200]})
            print(f"{mode:8} {status} {dt:6.2f}s {source or '-':13} {len(rows[-1]['results'])} results  | {q[:44]}")
            time.sleep(args.pause)

    summary = summarize(rows)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"meta": {"date": time.strftime("%Y-%m-%d %H:%M"), "base": args.base, "k": args.k,
                                        "pause_s": args.pause, "summary": summary,
                                        "note": "public venue data only; generated by ml/scripts/smoke_semantic.py"},
                               "results": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        import budget

        used = budget.record(est, "smoke_semantic (estimate)")
        print(f"Gemini requests (estimate): +{est}, {used} of {budget.status()['cap']} in total.")
    except Exception:  # noqa: BLE001 - the budget file is a convenience here
        pass
    print("\nSummary:", json.dumps(summary, ensure_ascii=False))
    if summary["by_source"].get("fallback"):
        print("WARNING: some calls fell back to the old search - look at the backend console for '[semantic] falling back'.")
    print(f"Saved {OUT}")


if __name__ == "__main__":
    main()
