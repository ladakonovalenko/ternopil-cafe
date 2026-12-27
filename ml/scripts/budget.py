"""A persistent counter of Gemini API requests for the whole dev-run (hard cap, default 300).

The cap is a promise made in the task: "no more than ~300 requests in total". Scripts call `check()` before they start
and `record()` after, so the number survives between runs and notebook restarts. The file lives in ml/data/ (git-ignored).

    python ml/scripts/budget.py          # show how many requests are used
"""
from __future__ import annotations

import json
import time
from pathlib import Path

ML_DIR = Path(__file__).resolve().parents[1]
BUDGET_PATH = ML_DIR / "data" / "gemini_budget.json"
DEFAULT_CAP = 300


class BudgetExceeded(RuntimeError):
    pass


def _load(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"cap": DEFAULT_CAP, "used": 0, "log": []}


def status(path: Path = BUDGET_PATH) -> dict:
    return _load(path)


def ensure(path: Path, cap: int) -> None:
    """Create a separate counter file with its own cap if it does not exist yet (an existing file is never changed)."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"cap": cap, "used": 0, "log": []}, ensure_ascii=False, indent=1), encoding="utf-8")


def check(n: int, path: Path = BUDGET_PATH) -> None:
    """Raise BudgetExceeded if `n` more requests would pass the cap."""
    s = _load(path)
    if s["used"] + n > s["cap"]:
        raise BudgetExceeded(f"{n} more requests would exceed the cap: {s['used']} of {s['cap']} already used "
                             f"({path}). Raise the cap deliberately by editing the file if you really must.")


def record(n: int, label: str, path: Path = BUDGET_PATH) -> int:
    """Add `n` requests actually made (retries included). Returns the new total. Never raises: it must always count."""
    if n <= 0:
        return _load(path)["used"]
    s = _load(path)
    s["used"] += n
    s["log"].append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "label": label, "n": n})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    return s["used"]


if __name__ == "__main__":
    s = status()
    print(f"Gemini requests used: {s['used']} of {s['cap']}")
    for row in s["log"][-15:]:
        print(f"  {row['at']}  {row['n']:>3}  {row['label']}")
