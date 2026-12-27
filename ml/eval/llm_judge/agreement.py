"""How well does the LLM judge agree with the human labels? (Phase B, step B1) Plus what the human labels say about the generator (B2).

    python ml/eval/llm_judge/agreement.py human                       # B2: pass rates of the CURRENT generation, from the human labels only
    python ml/eval/llm_judge/agreement.py agree --results ml/eval/llm_judge/judge_results_J1_v0.json --split dev
    python ml/eval/llm_judge/agreement.py agree --results ... --split test --out ml/eval/llm_judge/reports/agreement_J3_test.json

Conventions (written down once so that every number below means the same thing):
* "positive" = fail. The judge exists to catch bad answers, so the confusion matrix is read from that side:
    - false pass  = the human says fail, the judge says pass   (the judge lets a bad answer through; the dangerous error)
    - false fail  = the human says pass, the judge says fail   (the judge is too strict; costs reading time)
* percent agreement = share of answers with the same verdict. It is inflated when almost everything passes, so the report also gives the
  "always pass" baseline (the share of the majority human label): agreement is only impressive when it beats that.
* Cohen's kappa = (p_o - p_e) / (1 - p_e): agreement beyond what two raters with the same pass rates would reach by chance.
  It is UNDEFINED when one rater uses a single label for every answer (p_e = 1); the report then says so instead of printing a number.
* 95% confidence intervals: percentile bootstrap over answers (resample the pairs with replacement, 2000 times, fixed seed). With 20-30 answers
  these intervals are wide; that is the honest size of the uncertainty, not a flaw of the method.
* overall = faithfulness AND relevance, derived the same way for the human and for the judge.
* Answers the judge returned a format error for are excluded and counted.

Nothing here calls a model or the database. The raw outputs (answers, labels, judge results, disagreements) are git-ignored; the JSON written with --out holds
only aggregate numbers plus a sha256 of the labels file, so a later change of the labels is visible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
CRITERIA = ("faithfulness", "relevance", "completeness", "language", "overall")
SEED = 20261226
N_BOOT = 2000


# ------------------------------------------------------------------------------------------------------------- basic statistics
def confusion(pairs: list[tuple[str, str]]) -> dict:
    """pairs = (human, judge) verdicts. Positive class = fail."""
    c = Counter(pairs)
    return {"both_fail": c[("fail", "fail")], "false_pass": c[("fail", "pass")],      # human fail, judge pass
            "false_fail": c[("pass", "fail")], "both_pass": c[("pass", "pass")]}


def percent_agreement(pairs: list[tuple[str, str]]) -> float | None:
    return sum(h == j for h, j in pairs) / len(pairs) if pairs else None


def cohens_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """None when undefined (empty input, or p_e = 1 because both raters use one and the same single label)."""
    n = len(pairs)
    if n == 0:
        return None
    p_o = sum(h == j for h, j in pairs) / n
    ch, cj = Counter(h for h, _ in pairs), Counter(j for _, j in pairs)
    p_e = sum(ch[k] / n * cj[k] / n for k in set(ch) | set(cj))
    if math.isclose(p_e, 1.0):
        return None
    return (p_o - p_e) / (1 - p_e)


def majority_baseline(pairs: list[tuple[str, str]]) -> float | None:
    """Agreement of a judge that always answers with the most common HUMAN label."""
    if not pairs:
        return None
    return max(Counter(h for h, _ in pairs).values()) / len(pairs)


def bootstrap_ci(pairs: list[tuple[str, str]], stat, n_boot: int = N_BOOT, seed: int = SEED) -> dict:
    """Percentile 95% interval of `stat` over resampled pairs; resamples where the statistic is undefined are skipped and counted."""
    if not pairs:
        return {"lo": None, "hi": None, "valid": 0, "n_boot": n_boot}
    rng = random.Random(seed)
    vals = []
    for _ in range(n_boot):
        s = stat([pairs[rng.randrange(len(pairs))] for _ in pairs])
        if s is not None:
            vals.append(s)
    if len(vals) < n_boot * 0.5:
        return {"lo": None, "hi": None, "valid": len(vals), "n_boot": n_boot}
    vals.sort()
    return {"lo": vals[int(0.025 * (len(vals) - 1))], "hi": vals[int(round(0.975 * (len(vals) - 1)))], "valid": len(vals), "n_boot": n_boot}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """Wilson 95% interval for a share k/n (better than the normal one for small n and shares near 0 or 1)."""
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


# ------------------------------------------------------------------------------------------------------------- loading
def load_labels(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))["labels"]


def load_answers(path: Path, version: str = "v0") -> dict[str, dict]:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    return {a["answer_id"]: a for a in rows if a["prompt_version"] == version}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def human_verdicts(label: dict) -> dict[str, str]:
    """The labelling tool stores `overall` too; it is recomputed here from the rubric rule so that the two sides are derived identically."""
    v = {c: label[c] for c in CRITERIA[:4]}
    v["overall"] = "pass" if v["faithfulness"] == "pass" and v["relevance"] == "pass" else "fail"
    return v


def judge_verdicts(result: dict) -> dict[str, str]:
    v = {c: result[c]["verdict"] for c in CRITERIA[:4]}
    v["overall"] = result["overall"]
    return v


# ------------------------------------------------------------------------------------------------------------- B1: agreement
def agreement_report(labels: dict, results: dict, answers: dict[str, dict], split: str) -> dict:
    ids = [i for i in sorted(answers) if (split == "all" or answers[i]["split"] == split) and i in labels]
    usable = [i for i in ids if i in results and "error" not in results[i]]
    excluded = [i for i in ids if i not in usable]
    out = {"split": split, "n_selected": len(ids), "n_used": len(usable), "excluded_format_errors_or_missing": excluded, "criteria": {}}
    for crit in CRITERIA:
        pairs = [(human_verdicts(labels[i])[crit], judge_verdicts(results[i])[crit]) for i in usable]
        kappa = cohens_kappa(pairs)
        h_fail = sum(h == "fail" for h, _ in pairs)
        j_fail = sum(j == "fail" for _, j in pairs)
        out["criteria"][crit] = {
            "n": len(pairs), "human_fail": h_fail, "judge_fail": j_fail,
            "percent_agreement": percent_agreement(pairs), "agreement_ci95": bootstrap_ci(pairs, percent_agreement),
            "always_pass_baseline": majority_baseline(pairs),
            "kappa": kappa, "kappa_ci95": bootstrap_ci(pairs, cohens_kappa),
            "kappa_note": (None if kappa is not None else "undefined: one of the raters uses a single label for every answer"),
            "confusion": confusion(pairs)}
    return out


def disagreements(labels: dict, results: dict, answers: dict[str, dict], split: str) -> list[dict]:
    rows = []
    for i in sorted(answers):
        a = answers[i]
        if (split != "all" and a["split"] != split) or i not in labels or i not in results or "error" in results[i]:
            continue
        hv, jv = human_verdicts(labels[i]), judge_verdicts(results[i])
        for crit in CRITERIA:
            if hv[crit] != jv[crit]:
                res = results[i]
                why = ("; ".join(f"«{c['claim']}» (venue {c['venue_id']}): {c['evidence']}" for c in res["claims"] if not c["supported"]) or "no unsupported claim"
                       ) if crit == "faithfulness" else res.get(crit, {}).get("reason", "") if crit != "overall" else ""
                rows.append({"answer_id": i, "split": a["split"], "kind": a["kind"], "query": a["query"], "criterion": crit,
                             "human": hv[crit], "judge": jv[crit], "human_comment": labels[i].get("comment", ""), "judge_reason": why,
                             "picks": [f"{p['venue_id']}: {p['reason']}" for p in a["picks"]]})
    return rows


def disagreements_markdown(rows: list[dict]) -> str:
    lines = ["# Disagreements between the human labels and the judge", ""]
    for r in rows:
        kind = "FALSE PASS (judge too lenient)" if r["human"] == "fail" else "FALSE FAIL (judge too strict)"
        lines += [f"## {r['answer_id']} · {r['criterion']} · {kind}", f"Query ({r['split']}, {r['kind']}): {r['query']}",
                  f"Human: {r['human']}" + (f" — «{r['human_comment']}»" if r["human_comment"] else ""), f"Judge: {r['judge']} — {r['judge_reason']}",
                  "Picks:", *[f"- {p}" for p in r["picks"]], ""]
    return "\n".join(lines)


# ------------------------------------------------------------------------------------------------------------- B2: what the labels say about the generator
def human_baseline(labels: dict, answers: dict[str, dict]) -> dict:
    out = {"n": 0, "splits": {}, "by_kind": {}, "overall_fail_ids": []}
    ids = [i for i in sorted(answers) if i in labels]
    groups = {"all": ids, "dev": [i for i in ids if answers[i]["split"] == "dev"], "test": [i for i in ids if answers[i]["split"] == "test"]}
    out["n"] = len(ids)
    for name, sel in groups.items():
        res = {"n": len(sel)}
        for crit in CRITERIA:
            k = sum(human_verdicts(labels[i])[crit] == "pass" for i in sel)
            lo, hi = wilson(k, len(sel))
            res[crit] = {"pass": k, "share": (k / len(sel) if sel else None), "wilson95": [lo, hi]}
        out["splits"][name] = res
    for kind in sorted({answers[i]["kind"] for i in ids}):
        sel = [i for i in ids if answers[i]["kind"] == kind]
        out["by_kind"][kind] = {"n": len(sel), **{c: sum(human_verdicts(labels[i])[c] == "pass" for i in sel) for c in CRITERIA}}
    out["overall_fail_ids"] = [i for i in ids if human_verdicts(labels[i])["overall"] == "fail"]
    out["empty_answers"] = {"n": sum(not answers[i]["picks"] for i in ids), "ids": [i for i in ids if not answers[i]["picks"]]}
    out["picks_per_answer_mean"] = sum(len(answers[i]["picks"]) for i in ids) / len(ids) if ids else None
    out["labels_overall_mismatch"] = [i for i in ids if labels[i].get("overall") != human_verdicts(labels[i])["overall"]]
    return out


# ------------------------------------------------------------------------------------------------------------- printing
def _f(x, nd=2):
    return "n/a" if x is None else f"{x:.{nd}f}"


def format_agreement(rep: dict) -> str:
    lines = [f"split={rep['split']}: {rep['n_used']} of {rep['n_selected']} answers used"
             + (f" (excluded: {', '.join(rep['excluded_format_errors_or_missing'])})" if rep["excluded_format_errors_or_missing"] else ""), "",
             f"{'criterion':13} {'n':>3} {'h.fail':>6} {'j.fail':>6} {'agree':>6} {'95% CI':>13} {'always-pass':>11} {'kappa':>6} {'95% CI':>14}   false-pass / false-fail"]
    for crit, r in rep["criteria"].items():
        a, k = r["agreement_ci95"], r["kappa_ci95"]
        c = r["confusion"]
        lines.append(f"{crit:13} {r['n']:>3} {r['human_fail']:>6} {r['judge_fail']:>6} {_f(r['percent_agreement']):>6} "
                     f"{'[' + _f(a['lo']) + ', ' + _f(a['hi']) + ']':>13} {_f(r['always_pass_baseline']):>11} {_f(r['kappa']):>6} "
                     f"{'[' + _f(k['lo']) + ', ' + _f(k['hi']) + ']':>14}   {c['false_pass']} / {c['false_fail']}")
        if r["kappa_note"]:
            lines.append(f"{'':13} kappa {r['kappa_note']}")
    return "\n".join(lines)


def format_human(rep: dict) -> str:
    lines = [f"Human labels, current generation (v0): {rep['n']} answers", ""]
    for name, s in rep["splits"].items():
        parts = [f"{c} {s[c]['pass']}/{s['n']} [{_f(s[c]['wilson95'][0])}-{_f(s[c]['wilson95'][1])}]" for c in CRITERIA]
        lines.append(f"{name:5} " + "  ".join(parts))
    lines += ["", f"empty answers: {rep['empty_answers']['n']} ({', '.join(rep['empty_answers']['ids'])})",
              f"mean picks per answer: {_f(rep['picks_per_answer_mean'])}", f"overall fail: {', '.join(rep['overall_fail_ids'])}",
              "by kind (pass counts):"]
    for kind, d in rep["by_kind"].items():
        lines.append(f"  {kind:13} n={d['n']:>2}  " + "  ".join(f"{c} {d[c]}" for c in CRITERIA))
    if rep["labels_overall_mismatch"]:
        lines.append(f"WARNING: stored overall differs from the rubric rule for {rep['labels_overall_mismatch']}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("human", "agree"):
        p = sub.add_parser(name)
        p.add_argument("--labels", default=str(HERE / "human_labels.json"))
        p.add_argument("--answers", default=str(HERE / "answers.jsonl"))
        p.add_argument("--answers-version", default="v0")
        p.add_argument("--out", default="")
    sub.choices["agree"].add_argument("--results", required=True)
    sub.choices["agree"].add_argument("--split", choices=["dev", "test", "all"], default="dev")
    sub.choices["agree"].add_argument("--disagreements", default="", help="write the disagreement list (markdown) here")
    args = ap.parse_args()

    labels, answers = load_labels(Path(args.labels)), load_answers(Path(args.answers), args.answers_version)
    if args.cmd == "human":
        rep = human_baseline(labels, answers)
        print(format_human(rep))
    else:
        data = json.loads(Path(args.results).read_text(encoding="utf-8"))
        rep = agreement_report(labels, data["results"], answers, args.split)
        rep["judge"] = data["meta"]
        print(format_agreement(rep))
        if args.disagreements:
            Path(args.disagreements).write_text(disagreements_markdown(disagreements(labels, data["results"], answers, args.split)), encoding="utf-8")
            print(f"\nDisagreements written to {args.disagreements}")
    if args.out:
        rep["labels_sha256"] = sha256_file(Path(args.labels))
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Saved {args.out}")


if __name__ == "__main__":
    sys.exit(main())
