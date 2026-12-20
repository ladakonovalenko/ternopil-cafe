"""Print the CV / LinkedIn line with YOUR real numbers (reads ml/data/gold_summary.json written by notebook 03).

    python ml/scripts/resume_line.py

The file exists only after a run with REAL Gemini embeddings; with the stand-in it is deliberately not written, so a line
with made-up numbers can never be produced. The wording keeps the honest caveats: labels drafted by an LLM and spot-checked
by you, wide confidence intervals, and a retrieval comparison that may show no real difference.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "data" / "gold_summary.json"


def fmt(d: dict, nd: int = 2) -> str:
    return f"{d['mean']:.{nd}f} (95% CI {d['lo']:.{nd}f}-{d['hi']:.{nd}f})"


def lines(s: dict) -> dict[str, str]:
    r5, p5, mrr = s["dense"]["R@5"], s["dense"]["P@5"], s["dense"]["MRR"]
    n = s["n_scored"]
    pd_ = s["paired_dense_minus_lexical"]["R@5"]
    better, worse = pd_["lo"] > 0, pd_["hi"] < 0
    verdict_en = ("dense retrieval is better than the baseline" if better else
                  "dense retrieval is WORSE than the baseline" if worse else
                  "no difference can be claimed at this sample size")
    verdict_ua = ("dense краще за бейзлайн" if better else
                  "dense ГІРШЕ за бейзлайн" if worse else
                  "за такої вибірки різницю довести не можна")
    vs_en = (f"; vs. a keyword (TF-IDF) baseline the difference in recall@5 is {pd_['mean']:+.2f} "
             f"(95% CI {pd_['lo']:+.2f} to {pd_['hi']:+.2f}): {verdict_en}")
    vs_ua = (f"; проти keyword-бейзлайну (TF-IDF) різниця recall@5 = {pd_['mean']:+.2f} "
             f"(95% ДІ {pd_['lo']:+.2f}…{pd_['hi']:+.2f}): {verdict_ua}")
    en = (f"Built semantic search + RAG (Gemini embeddings, pgvector) for a live venue-discovery site; evaluated on {n} "
          f"blind gold-labelled queries with bootstrap CIs: recall@5 = {fmt(r5)}, precision@5 = {fmt(p5)}, MRR = {fmt(mrr)}{vs_en}.")
    ua = (f"Реалізувала семантичний пошук + RAG (ембединги Gemini, pgvector) для живого сайту закладів; оцінка на {n} "
          f"gold-запитах із розміткою наосліп і bootstrap-інтервалами: recall@5 = {fmt(r5)}, precision@5 = {fmt(p5)}, "
          f"MRR = {fmt(mrr)}{vs_ua}.")
    lat = s.get("latency")
    if lat:
        ratio = lat["full_in_tokens_mean"] / max(lat["rag_in_tokens_mean"], 1)
        en += (f" Measured p50/p95 latency of the RAG request: {lat['rag_total_s']['p50']:.1f}/{lat['rag_total_s']['p95']:.1f} s; "
               f"prompt {ratio:.0f}x shorter than stuffing all venues.")
        ua += (f" Виміряна затримка RAG-запиту p50/p95: {lat['rag_total_s']['p50']:.1f}/{lat['rag_total_s']['p95']:.1f} с; "
               f"промпт у {ratio:.0f} разів коротший, ніж «усі заклади в промпті».")
    note = ("Labels: drafted by an LLM before any evaluation, spot-checked by me - say so if asked. Do not drop the confidence "
            "intervals; they are the honest part.")
    if worse:
        note = ("WARNING: dense retrieval scored significantly BELOW the keyword baseline on the gold set. Do not write that search "
                "'improved'; keep the numbers, say what you learned (see the error analysis in notebook 03) and use the "
                "honest sentence above.\n" + note)
    return {"EN": en, "UA": ua, "NOTE": note}


def main() -> None:
    if not PATH.exists():
        sys.exit(f"{PATH} not found. It is written by notebook 03 after a run with REAL Gemini embeddings (see DEV_RUN_GUIDE.md).")
    s = json.loads(PATH.read_text(encoding="utf-8"))
    if "gemini" not in s.get("embedding_model", ""):
        sys.exit("The summary does not come from Gemini embeddings; refusing to print a CV line.")
    for k, v in lines(s).items():
        print(f"\n[{k}]\n{v}")


if __name__ == "__main__":
    main()
