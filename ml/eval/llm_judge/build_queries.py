"""Build queries.json: the 25 gold queries + 25 new ones = 50, each with a `kind`, and a FIXED dev (20) / test (30) split.

    python ml/eval/llm_judge/build_queries.py          # rewrites queries.json (same output every time)

The split is stratified by `kind` (so both parts contain every kind that has enough members) and uses a fixed seed, so it
never changes between runs or machines. The judge prompt may be tuned on `dev` only; `test` is for the final numbers.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
GOLD = HERE.parent / "gold_queries.json"
OUT = HERE / "queries.json"
SEED = 20261225
N_DEV = 20

KINDS = {
    "simple": "one condition",
    "complex": "two or three conditions together",
    "colloquial": "conversational, vague or imprecise",
    "detail_probe": "asks for a detail the data may not contain (hours, Wi-Fi, parking, payment): tests invented details",
    "no_answer": "a venue request with no good answer in the data: the model should return an empty list",
    "odd": "not about venues, or oddly phrased: the model should return an empty list",
}

# kind of each existing gold query (decided by reading the query text, not the system's output)
GOLD_KIND = {
    "q01": "simple", "q02": "colloquial", "q03": "detail_probe", "q04": "colloquial", "q05": "simple",
    "q06": "simple", "q07": "simple", "q08": "simple", "q09": "detail_probe", "q10": "simple",
    "q11": "colloquial", "q12": "simple", "q13": "complex", "q14": "complex", "q15": "simple",
    "q16": "colloquial", "q17": "simple", "q18": "simple", "q19": "simple", "q20": "colloquial",
    "q21": "complex", "q22": "complex", "q23": "simple", "q24": "no_answer", "q25": "complex",
}

NEW = [
    ("n01", "simple", "де випити какао дитині"),
    ("n02", "simple", "де є дитячий куточок"),
    ("n03", "simple", "де скуштувати домашній хліб на заквасці"),
    ("n04", "complex", "італійська піца з доставкою в центрі"),
    ("n05", "complex", "бар із коктейлями і живою музикою"),
    ("n06", "complex", "кав'ярня з десертами, куди можна з дитиною і собакою"),
    ("n07", "complex", "ресторан для банкету на 40 людей з українською кухнею"),
    ("n08", "colloquial", "хочу чогось смачного і недорогого, нічого особливого"),
    ("n09", "colloquial", "куди зайти погрітись і випити чогось теплого"),
    ("n10", "colloquial", "де нормально посидіти з друзями ввечері"),
    ("n11", "colloquial", "на вечерю щось без пафосу, але щоб було гарно"),
    ("n12", "detail_probe", "яка кав'ярня відкривається найраніше"),
    ("n13", "detail_probe", "де є безкоштовний Wi-Fi"),
    ("n14", "detail_probe", "заклад із парковкою біля входу"),
    ("n15", "detail_probe", "де працюють у неділю до пізньої ночі"),
    ("n16", "no_answer", "тайський ресторан"),
    ("n17", "no_answer", "індійська кухня, каррі"),
    ("n18", "no_answer", "кав'ярня з коворкінгом і переговорною"),
    ("n19", "no_answer", "заклад із караоке"),
    ("n20", "no_answer", "спорт-бар з великим екраном для футболу"),
    ("n21", "odd", "привіт, як справи?"),
    ("n22", "odd", "яка завтра погода в Тернополі"),
    ("n23", "odd", "кава??? де!!! швидко"),
    ("n24", "complex", "кальян і коктейлі пізно ввечері"),
    ("n25", "simple", "де купити торт на подарунок"),
]


def assign_split(items: list[dict], seed: int = SEED, n_dev: int = N_DEV) -> dict[str, str]:
    """Stratified by kind, largest-remainder allocation of the dev quota, shuffled inside each kind with a fixed seed."""
    rng = random.Random(seed)
    by_kind: dict[str, list[str]] = {}
    for it in items:
        by_kind.setdefault(it["kind"], []).append(it["id"])
    total = len(items)
    quota = {k: len(v) * n_dev / total for k, v in by_kind.items()}
    dev_n = {k: int(q) for k, q in quota.items()}
    rest = n_dev - sum(dev_n.values())
    for k in sorted(quota, key=lambda k: (-(quota[k] - dev_n[k]), k))[:rest]:
        dev_n[k] += 1
    split: dict[str, str] = {}
    for kind in sorted(by_kind):
        ids = sorted(by_kind[kind])
        rng.shuffle(ids)
        for i, qid in enumerate(ids):
            split[qid] = "dev" if i < dev_n[kind] else "test"
    return split


def build() -> dict:
    gold = json.loads(GOLD.read_text(encoding="utf-8"))["queries"]
    items = [{"id": g["id"], "text": g["text"], "kind": GOLD_KIND[g["id"]], "source": "gold"} for g in gold]
    items += [{"id": i, "text": t, "kind": k, "source": "new"} for i, k, t in NEW]
    split = assign_split(items)
    for it in items:
        it["split"] = split[it["id"]]
    return {"version": 1, "language": "uk", "seed": SEED, "n_queries": len(items),
            "n_dev": sum(1 for it in items if it["split"] == "dev"), "kinds": KINDS,
            "note": "dev: the judge prompt may be tuned on it. test: final numbers only. The split is fixed (see build_queries.py).",
            "queries": items}


if __name__ == "__main__":
    data = build()
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    by = {}
    for it in data["queries"]:
        by.setdefault(it["kind"], {"dev": 0, "test": 0})[it["split"]] += 1
    print(f"{data['n_queries']} queries, dev {data['n_dev']}, test {data['n_queries'] - data['n_dev']}")
    for k, c in sorted(by.items()):
        print(f"  {k:13} dev {c['dev']:2}  test {c['test']:2}")
