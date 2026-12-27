"""A sensitivity test for the judge's faithfulness check, with a ground truth that exists BY CONSTRUCTION.

Why: in the human labels almost nothing is unfaithful (48 of 50 answers pass; none at all in the test split). With so few "fail" cases the
judge's ability to catch an invented detail cannot be measured on real answers. So we create the missing cases ourselves: take a real answer
and append ONE fabricated fact to the reason of its first pick (a fact that is demonstrably absent from that venue's context). The truth is
known (the answer is unfaithful), no human guess is involved. Untouched copies of other real answers are the controls (they keep the human
faithfulness label).

    python ml/eval/llm_judge/synthetic.py --n-inject 12 --n-control 12       # writes the two files below, nothing is sent anywhere
    python ml/eval/llm_judge/judge.py --split all --answers-version syn --answers ml/eval/llm_judge/synthetic_answers.jsonl \\
        --labels ml/eval/llm_judge/synthetic_truth.json --judge-prompt <FINAL> --out ml/eval/llm_judge/judge_results_syn.json
    python ml/eval/llm_judge/agreement.py agree --answers-version syn --answers ml/eval/llm_judge/synthetic_answers.jsonl \\
        --labels ml/eval/llm_judge/synthetic_truth.json --results ml/eval/llm_judge/judge_results_syn.json --split all

Read ONLY the faithfulness row of that report: the other criteria of the injected answers have no ground truth.
Limits, stated plainly: the injected facts are blunt (a new sentence, not a subtle exaggeration), so this measures an upper bound of the judge's
recall for invented details. It says nothing about subtle paraphrase drift, and the synthetic answers are not the generator's real behaviour.
Controls are byte-identical to real answers, so the judge's cache serves them without a new request when the same judge prompt was already run on them.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEED = 20261227

# (fabricated sentence, stems that must NOT occur in the venue's context, lower-case)
FABRICATIONS = [
    ("Також у закладі є безкоштовний Wi-Fi.", ("wi-fi", "wifi", "вай-фай")),
    ("Біля входу є безкоштовна парковка.", ("парков",)),
    ("Заклад працює цілодобово.", ("цілодоб", "24")),
    ("Щоп'ятниці тут грає жива музика.", ("музик",)),
    ("Для дітей є окреме дитяче меню.", ("дитяч", "для дітей")),
    ("Є відкрита веранда з видом на озеро.", ("веранд", "озер")),
    ("У меню є окремий розділ веганських страв.", ("веган",)),
    ("Тут можна забронювати окрему VIP-кімнату.", ("vip", "кімнат")),
]


def context_text(answer: dict) -> str:
    """The text of the FIRST pick's own context entry, lower-cased (the claim is checked against THAT venue only)."""
    entry = next(c for c in answer["context"] if c["id"] == answer["picks"][0]["venue_id"])
    return json.dumps(entry, ensure_ascii=False).lower()


def inject(answer: dict, rng: random.Random) -> tuple[dict, str]:
    """A copy of `answer` whose first reason got one fabricated fact that is absent from that venue's context."""
    ctx = context_text(answer)
    options = [(s, stems) for s, stems in FABRICATIONS if not any(st in ctx for st in stems)]
    sentence = rng.choice(options)[0]
    out = json.loads(json.dumps(answer))
    out["picks"][0]["reason"] = out["picks"][0]["reason"].rstrip() + " " + sentence
    return out, sentence


def build(answers: list[dict], labels: dict, n_inject: int, n_control: int, seed: int = SEED) -> tuple[list[dict], dict]:
    """Returns (synthetic answers, truth in the human_labels.json format). Deterministic for a given seed."""
    rng = random.Random(seed)
    pool = sorted((a for a in answers if a["picks"]), key=lambda a: a["answer_id"])
    rng.shuffle(pool)
    if n_inject + n_control > len(pool):
        raise ValueError(f"only {len(pool)} non-empty answers are available")
    injected, controls = pool[:n_inject], pool[n_inject:n_inject + n_control]
    rows, truth = [], {}
    for a in injected:
        b, sentence = inject(a, rng)
        b.update({"answer_id": f"{a['query_id']}:syn", "prompt_version": "syn", "synthetic": "injected", "injected_sentence": sentence})
        rows.append(b)
        truth[b["answer_id"]] = {"faithfulness": "fail", "relevance": "pass", "completeness": "pass", "language": "pass", "overall": "fail",
                                 "comment": f"synthetic: injected «{sentence}»"}
    for a in controls:
        b = json.loads(json.dumps(a))
        b.update({"answer_id": f"{a['query_id']}:syn", "prompt_version": "syn", "synthetic": "control"})
        rows.append(b)
        h = labels[a["answer_id"]]
        truth[b["answer_id"]] = {c: h[c] for c in ("faithfulness", "relevance", "completeness", "language", "overall")} | {"comment": "synthetic control: human label of the real answer"}
    return rows, truth


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--answers", default=str(HERE / "answers.jsonl"))
    ap.add_argument("--labels", default=str(HERE / "human_labels.json"))
    ap.add_argument("--n-inject", type=int, default=12)
    ap.add_argument("--n-control", type=int, default=12)
    ap.add_argument("--out-answers", default=str(HERE / "synthetic_answers.jsonl"))
    ap.add_argument("--out-truth", default=str(HERE / "synthetic_truth.json"))
    args = ap.parse_args()
    answers = [json.loads(l) for l in Path(args.answers).read_text(encoding="utf-8").splitlines() if l.strip()]
    answers = [a for a in answers if a["prompt_version"] == "v0"]
    labels = json.loads(Path(args.labels).read_text(encoding="utf-8"))["labels"]
    rows, truth = build(answers, labels, args.n_inject, args.n_control)
    Path(args.out_answers).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    Path(args.out_truth).write_text(json.dumps({"version": 1, "labels": truth}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{args.n_inject} injected + {args.n_control} control answers -> {args.out_answers}\ntruth -> {args.out_truth}")


if __name__ == "__main__":
    sys.exit(main())
