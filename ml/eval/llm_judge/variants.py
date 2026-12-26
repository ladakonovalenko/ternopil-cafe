"""Compare generation prompt variants with the FROZEN judge (Phase B, step B3), and describe the current generation (B2).

    python ml/eval/llm_judge/variants.py --judge-prompt J2 --out ml/eval/llm_judge/reports/variants_J2.json

Reads judge_results_<judge>_<variant>.json for v0, v1, v2 and queries.json (kind and split). Nothing here calls a model or the database, and the
JSON written with --out holds only aggregates (counts, shares, intervals) and the ids of the changed queries: no answer text.

What it reports, for every variant:
  * the share of answers that pass each criterion and overall, with a Wilson 95% interval (answers whose generator output could not be parsed
    are not judged: they are counted separately and excluded from the shares; "if counted as a fail" is shown next to it),
  * how many answers are empty ("nothing fits"), the mean number of picks, claim-level support (supported claims / all claims),
  * paired comparison with v0 on the same queries: how many answers went pass -> fail and fail -> pass, an exact two-sided sign test and a
    paired bootstrap interval for the difference in the overall pass share,
  * overall pass by query kind, and a check of the judge's length/size bias: pass share by number of picks.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from agreement import wilson  # noqa: E402

VARIANTS = ("v0", "v1", "v2")
CRITERIA = (("faithfulness", "F"), ("relevance", "R"), ("completeness", "C"), ("language", "L"))
BOOT_SEED = 20261226


def load_results(path: Path) -> dict[str, dict]:
    """query_id -> the judge result, or None for an answer that was not judged (format error / unparseable generator output)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))["results"]
    return {aid.split(":")[0]: (None if "error" in r else r) for aid, r in data.items()}


def sign_test(b: int, c: int) -> float:
    """Exact two-sided sign test on the discordant pairs (b: worse, c: better); 1.0 when there are none."""
    n = b + c
    if n == 0:
        return 1.0
    k = max(b, c)
    tail = sum(math.comb(n, i) for i in range(k, n + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def paired_bootstrap_diff(pairs: list[tuple[int, int]], n_boot: int = 2000, seed: int = BOOT_SEED) -> tuple[float, float]:
    """Percentile 95% interval for mean(new) - mean(old) over resampled queries; pairs are (old, new) with 1 = pass."""
    rng = random.Random(seed)
    n = len(pairs)
    diffs = []
    for _ in range(n_boot):
        s = [pairs[rng.randrange(n)] for _ in range(n)]
        diffs.append((sum(p[1] for p in s) - sum(p[0] for p in s)) / n)
    diffs.sort()
    return diffs[int(0.025 * n_boot)], diffs[int(0.975 * n_boot) - 1]


def summarize(res: dict[str, dict | None]) -> dict:
    ok = {q: r for q, r in res.items() if r}
    n = len(ok)
    share = lambda k: (sum(1 for r in ok.values() if k(r)), n)           # noqa: E731
    out = {"answers": len(res), "judged": n, "not_judged": sorted(q for q, r in res.items() if not r)}
    for name, _ in CRITERIA:
        p, m = share(lambda r, name=name: r[name]["verdict"] == "pass")
        out[name] = {"pass": p, "n": m, "wilson95": [round(x, 3) for x in wilson(p, m)] if m else None}
    p, m = share(lambda r: r["overall"] == "pass")
    out["overall"] = {"pass": p, "n": m, "wilson95": [round(x, 3) for x in wilson(p, m)] if m else None,
                      "pass_if_not_judged_count_as_fail": [p, len(res)]}
    claims = [c for r in ok.values() for c in r["claims"]]
    sup = sum(1 for c in claims if c["supported"])
    out["claims"] = {"total": len(claims), "supported": sup, "per_answer": round(len(claims) / n, 2) if n else 0,
                     "support_wilson95": [round(x, 3) for x in wilson(sup, len(claims))] if claims else None}
    out["empty_answers"] = sum(1 for r in ok.values() if r["deterministic"]["abstained"])
    # an empty answer passes by construction when nothing fits, so also report the pass share among answers that recommend something
    full = [r for r in ok.values() if not r["deterministic"]["abstained"]]
    out["overall_among_non_empty"] = {"pass": sum(r["overall"] == "pass" for r in full), "n": len(full),
                                      "wilson95": [round(x, 3) for x in wilson(sum(r["overall"] == "pass" for r in full), len(full))] if full else None}
    out["mean_picks"] = round(sum(r["deterministic"]["n_picks"] for r in ok.values()) / n, 2) if n else 0
    out["deterministic_flags"] = {q: r["deterministic"]["flags"] for q, r in ok.items() if r["deterministic"]["flags"]}
    return out


def compare(base: dict[str, dict | None], new: dict[str, dict | None]) -> dict:
    worse, better, pairs = [], [], []
    for q in base:
        a, b = base[q], new.get(q)
        if not a or not b:
            continue
        pa, pb = int(a["overall"] == "pass"), int(b["overall"] == "pass")
        pairs.append((pa, pb))
        if pa and not pb:
            worse.append(q)
        if pb and not pa:
            better.append(q)
    lo, hi = paired_bootstrap_diff(pairs) if pairs else (0.0, 0.0)
    return {"paired_queries": len(pairs), "pass_to_fail": sorted(worse), "fail_to_pass": sorted(better),
            "sign_test_p": round(sign_test(len(worse), len(better)), 3),
            "overall_diff": round((sum(p[1] for p in pairs) - sum(p[0] for p in pairs)) / len(pairs), 3) if pairs else 0.0,
            "overall_diff_bootstrap95": [round(lo, 3), round(hi, 3)]}


def by_kind(res: dict[str, dict | None], kinds: dict[str, str]) -> dict:
    out: dict[str, list[int]] = {}
    for q, r in res.items():
        if not r:
            continue
        cell = out.setdefault(kinds[q], [0, 0])
        cell[0] += r["overall"] == "pass"
        cell[1] += 1
    return {k: v for k, v in sorted(out.items())}


def size_bias(all_results: list[dict[str, dict | None]]) -> dict:
    """Does the judge fail answers with more picks more often? (Claim-level checking and 'every pick must fit' give long answers more chances to fail.)"""
    buckets = {"0 picks": (0, 0), "1 pick": (1, 1), "2-3 picks": (2, 3), "4-5 picks": (4, 99)}
    out = {}
    for name, (lo, hi) in buckets.items():
        rows = [r for res in all_results for r in res.values() if r and lo <= r["deterministic"]["n_picks"] <= hi]
        out[name] = {"answers": len(rows), "overall_pass": sum(r["overall"] == "pass" for r in rows)}
    return out


def build_report(judge: str, results_dir: Path, queries_path: Path) -> dict:
    kinds = {q["id"]: q["kind"] for q in json.loads(Path(queries_path).read_text(encoding="utf-8"))["queries"]}
    res = {v: load_results(Path(results_dir) / f"judge_results_{judge}_{v}.json") for v in VARIANTS}
    rep = {"judge_prompt": judge, "variants": {v: summarize(res[v]) for v in VARIANTS},
           "vs_v0": {v: compare(res["v0"], res[v]) for v in VARIANTS[1:]},
           "overall_by_kind": {v: by_kind(res[v], kinds) for v in VARIANTS},
           "size_bias": size_bias([res[v] for v in VARIANTS])}
    return rep


def format_report(rep: dict) -> str:
    L = [f"judge prompt {rep['judge_prompt']}; shares are over the answers the judge saw (Wilson 95% in brackets)\n"]
    L.append(f"{'':16}" + "".join(f"{v:>22}" for v in VARIANTS))
    def cell(s): return f"{s['pass']}/{s['n']} [{s['wilson95'][0]:.2f}-{s['wilson95'][1]:.2f}]" if s["n"] else "n/a"
    for name in ("overall", "faithfulness", "relevance", "completeness", "language"):
        L.append(f"{name:16}" + "".join(f"{cell(rep['variants'][v][name]):>22}" for v in VARIANTS))
    L.append(f"{'non-empty only':16}" + "".join(f"{cell(rep['variants'][v]['overall_among_non_empty']):>22}" for v in VARIANTS))
    L.append(f"{'not judged':16}" + "".join(f"{len(rep['variants'][v]['not_judged']):>22}" for v in VARIANTS))
    L.append(f"{'empty answers':16}" + "".join(f"{rep['variants'][v]['empty_answers']:>22}" for v in VARIANTS))
    L.append(f"{'mean picks':16}" + "".join(f"{rep['variants'][v]['mean_picks']:>22}" for v in VARIANTS))
    L.append(f"{'claims ok':16}" + "".join(f"{rep['variants'][v]['claims']['supported']}/{rep['variants'][v]['claims']['total']}".rjust(22) for v in VARIANTS))
    L.append("")
    for v in VARIANTS[1:]:
        c = rep["vs_v0"][v]
        L.append(f"{v} vs v0 on {c['paired_queries']} paired queries: fail->pass {len(c['fail_to_pass'])}, pass->fail {len(c['pass_to_fail'])}, "
                 f"difference {c['overall_diff']:+.2f} (bootstrap 95% {c['overall_diff_bootstrap95'][0]:+.2f} to {c['overall_diff_bootstrap95'][1]:+.2f}), sign test p = {c['sign_test_p']}")
    L.append("\noverall pass by query kind (pass/judged):")
    kinds = sorted({k for v in VARIANTS for k in rep["overall_by_kind"][v]})
    for k in kinds:
        L.append(f"  {k:13}" + "".join(f"{rep['overall_by_kind'][v].get(k, [0, 0])[0]}/{rep['overall_by_kind'][v].get(k, [0, 0])[1]}".rjust(8) for v in VARIANTS))
    L.append("\njudge size check (all variants pooled), overall pass by number of picks:")
    for k, v in rep["size_bias"].items():
        L.append(f"  {k:10} {v['overall_pass']}/{v['answers']}")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--judge-prompt", default="J2")
    ap.add_argument("--results-dir", default=str(HERE))
    ap.add_argument("--queries", default=str(HERE / "queries.json"))
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    rep = build_report(args.judge_prompt, Path(args.results_dir), Path(args.queries))
    print(format_report(rep))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nSaved {args.out}")


if __name__ == "__main__":
    main()
