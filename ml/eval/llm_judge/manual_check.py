"""A short blind manual check of the best variant against the current generation (Phase B, step B3).

    python ml/eval/llm_judge/manual_check.py build      # writes manual_check_v1_vs_v0.md and manual_check_key.json (both git-ignored)
    # open the .md, decide for every item which answer is better, write one line per item into manual_check_answers.txt:
    #     1 A        (A is better)    2 B        (B is better)    3 =        (equally good or equally bad)
    python ml/eval/llm_judge/manual_check.py score      # compares your choices with what the frozen judge said

Why this exists: the judge is only a moderately good stand-in for a human (see README 8). Before a variant is proposed, a human should look at the
answers whose verdict the judge CHANGED. The 10 items are: every query where the judge moved the variant from pass (v0) to fail, plus random ones
among the queries where it moved from fail to pass (seeded). Which answer is A and which is B is shuffled; the file shows neither the version
nor any judge verdict. This tests the judge's *direction* on exactly the cases that make the variant look better; it is not a random sample of
all 50 answers, so it says nothing about the unchanged ones.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from variants import compare, load_results  # noqa: E402

SEED = 20261228
N_ITEMS = 10


def select_items(base: dict, new: dict, n: int = N_ITEMS, seed: int = SEED) -> list[str]:
    """Query ids: all pass->fail ones (the counter-evidence first), then a seeded random draw of fail->pass up to n; sorted for display."""
    c = compare(base, new)
    worse, better = list(c["pass_to_fail"]), list(c["fail_to_pass"])
    rng = random.Random(seed)
    rng.shuffle(better)
    chosen = worse[:n] + better[: max(0, n - len(worse))]
    chosen = chosen[:n]
    rng.shuffle(chosen)
    return chosen


def render_answer(picks: list[dict], names: dict[int, str]) -> str:
    if not picks:
        return "_(порожній список: модель вважає, що нічого не підходить)_"
    return "\n".join(f"- **{names.get(p['venue_id'], '?')}**: {p['reason']}" for p in picks)


def build(answers: list[dict], base_res: dict, new_res: dict, v_old: str, v_new: str, seed: int = SEED) -> tuple[str, dict]:
    by = {(a["query_id"], a["prompt_version"]): a for a in answers}
    ids = select_items(base_res, new_res, seed=seed)
    rng = random.Random(seed + 1)
    lines = ["# Ручна перевірка: яка відповідь краща?", "",
             "Для кожного запиту нижче дві відповіді, A і B. Дивись тільки на дані закладів, які бачила модель (вони під запитом), і вирішуй:",
             "яка відповідь краще (точніше, нічого не вигадує, не пропонує заклад, що не підходить, чесно каже «нічого немає»). "
             "Запиши рядок у `manual_check_answers.txt`: `номер A`, `номер B` або `номер =` (однаково добре або однаково погано).", ""]
    key = {}
    for i, qid in enumerate(ids, 1):
        a_old, a_new = by[(qid, v_old)], by[(qid, v_new)]
        names = {c["id"]: c["name"] for c in a_new["context"]}
        old_is_a = rng.random() < 0.5
        first, second = (a_old, a_new) if old_is_a else (a_new, a_old)
        key[str(i)] = {"query_id": qid, "A": v_old if old_is_a else v_new, "B": v_new if old_is_a else v_old}
        lines += [f"## {i}. {a_new['query']}", "", "**Дані, які бачила модель:**", ""]
        for c in a_new["context"]:
            lines.append(f"- **{c['name']}** ({c['category']}, {c['district']}, {c['price_level']}), теги: {', '.join(c['tags']) or '-'}. {c['description']}")
        lines += ["", "**Відповідь A**", "", render_answer(first["picks"], names), "", "**Відповідь B**", "", render_answer(second["picks"], names), "",
                  "Твій вибір (рядок для файла): `%d A` / `%d B` / `%d =`" % (i, i, i), "", "---", ""]
    return "\n".join(lines), key


def parse_choices(text: str) -> dict[int, str]:
    out = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].upper() in ("A", "B", "="):
            out[int(parts[0])] = parts[1].upper()
    return out


def score(key: dict, choices: dict[int, str], base_res: dict, new_res: dict, v_old: str, v_new: str) -> dict:
    tally = {"new_better": 0, "old_better": 0, "equal": 0, "missing": 0, "judge_direction_agrees": 0, "judge_direction_total": 0}
    rows = []
    for i, info in key.items():
        ch = choices.get(int(i))
        if ch is None:
            tally["missing"] += 1
            continue
        winner = None if ch == "=" else info[ch]
        tally["equal" if winner is None else ("new_better" if winner == v_new else "old_better")] += 1
        q = info["query_id"]
        judge_new_better = new_res[q]["overall"] == "pass" and base_res[q]["overall"] == "fail"
        if winner is not None:
            tally["judge_direction_total"] += 1
            tally["judge_direction_agrees"] += int(judge_new_better == (winner == v_new))
        rows.append({"item": int(i), "query_id": q, "human": winner or "equal", "judge": v_new if judge_new_better else v_old})
    return {"tally": tally, "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["build", "score"])
    ap.add_argument("--judge-prompt", default="J2")
    ap.add_argument("--old", default="v0")
    ap.add_argument("--new", default="v1")
    ap.add_argument("--answers", default=str(HERE / "answers.jsonl"))
    ap.add_argument("--md", default=str(HERE / "manual_check_v1_vs_v0.md"))
    ap.add_argument("--key", default=str(HERE / "manual_check_key.json"))
    ap.add_argument("--choices", default=str(HERE / "manual_check_answers.txt"))
    args = ap.parse_args()
    base = load_results(HERE / f"judge_results_{args.judge_prompt}_{args.old}.json")
    new = load_results(HERE / f"judge_results_{args.judge_prompt}_{args.new}.json")
    if args.cmd == "build":
        answers = [json.loads(line) for line in Path(args.answers).read_text(encoding="utf-8").splitlines() if line.strip()]
        md, key = build(answers, base, new, args.old, args.new)
        Path(args.md).write_text(md, encoding="utf-8")
        Path(args.key).write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"Wrote {args.md} ({len(key)} items) and {args.key}. Do not open the key before you have decided.")
        return
    key = json.loads(Path(args.key).read_text(encoding="utf-8"))
    choices = parse_choices(Path(args.choices).read_text(encoding="utf-8"))
    res = score(key, choices, base, new, args.old, args.new)
    t = res["tally"]
    print(f"{args.new} better in {t['new_better']}, {args.old} better in {t['old_better']}, equal in {t['equal']}, not filled in: {t['missing']}")
    print(f"Where you preferred one answer, the judge's direction agreed in {t['judge_direction_agrees']} of {t['judge_direction_total']} cases.")
    for r in res["rows"]:
        print(f"  item {r['item']:>2} ({r['query_id']}): you -> {r['human']}, judge -> {r['judge']}")


if __name__ == "__main__":
    main()
