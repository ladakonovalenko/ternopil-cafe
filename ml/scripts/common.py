"""Shared helpers for the notebooks: locate and load the data.

Real data lives in ml/data/ (produced by export_data.py, git-ignored).
If it is missing, we fall back to SYNTHETIC demo data and shout about it,
so nobody mistakes demo numbers for findings about the real site.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

ML_DIR = Path(__file__).resolve().parents[1]
REAL_DIR = ML_DIR / "data"
DEMO_DIR = ML_DIR / "data_demo"
LOCAL_TZ = "Europe/Kyiv"

sys.path.insert(0, str(Path(__file__).resolve().parent))  # so notebooks can import siblings


@dataclass
class Dataset:
    venues: pd.DataFrame
    reviews: pd.DataFrame
    page_views: pd.DataFrame  # hourly aggregates
    is_demo: bool
    data_dir: Path
    fig_dir: Path


def _use_demo() -> bool:
    return os.environ.get("ML_FORCE_DEMO") == "1" or not (REAL_DIR / "venues.csv").exists()


def banner(is_demo: bool) -> None:
    """Print/display a loud warning when running on synthetic data."""
    if not is_demo:
        print("Using REAL exported data from ml/data/")
        return
    message = (
        "DEMO MODE: ml/data/ not found, using SYNTHETIC data (ml/scripts/make_demo_data.py). "
        "Numbers and charts below are NOT findings about the real site."
    )
    try:
        from IPython.display import HTML, display

        display(HTML(f'<div style="background:#b00020;color:white;padding:10px;'
                     f'font-weight:bold;border-radius:6px">{message}</div>'))
    except ImportError:  # plain Python
        print("!" * 8, message)


def load_data() -> Dataset:
    """Load venues, reviews and hourly page views as tidy pandas DataFrames."""
    is_demo = _use_demo()
    if is_demo:
        from make_demo_data import main as make_demo

        data_dir = make_demo(DEMO_DIR)
        fig_dir = DEMO_DIR / "figures"  # never overwrite the real README figures
    else:
        data_dir = REAL_DIR
        fig_dir = ML_DIR / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    venues = pd.read_csv(data_dir / "venues.csv", parse_dates=["created_at"])
    venues["tag_list"] = venues["tags"].fillna("").map(lambda s: [t for t in s.split("|") if t])
    venues["n_tags"] = venues["tag_list"].map(len)
    for col in ("district", "price_level", "working_hours"):
        venues[col] = venues[col].fillna("").astype(str)

    reviews = pd.read_csv(data_dir / "reviews.csv", parse_dates=["created_at"])
    reviews["comment"] = reviews["comment"].fillna("").astype(str)

    page_views = pd.read_csv(data_dir / "page_views_hourly.csv", parse_dates=["hour_utc"])
    # utc=True also makes an EMPTY export (a fresh dev branch with no page views) a proper datetime column
    page_views["hour_utc"] = pd.to_datetime(page_views["hour_utc"], utc=True)
    page_views["hour_local"] = page_views["hour_utc"].dt.tz_convert(LOCAL_TZ)

    return Dataset(venues, reviews, page_views, is_demo, data_dir, fig_dir)


# ---------------------------------------------------------------------------------------------- gold-label matching
# The gold labels name venues the way the seed file (venues.json) spells them ("Kafe Druh"), while the live database
# uses the Ukrainian spelling ("Кафе Друг"). A plain name comparison therefore misses some venues; address, coordinates
# and a Ukrainian->Latin transliteration close the gap.
_UA_LAT = {"а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ye", "ж": "zh", "з": "z", "и": "y",
           "і": "i", "ї": "yi", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
           "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ь": "", "ю": "yu", "я": "ya"}


def norm_name(s) -> str:
    return "".join(ch for ch in str(s).casefold() if ch.isalnum())


def translit(s) -> str:
    return "".join(_UA_LAT.get(ch, ch) for ch in str(s).casefold())


def norm_address(s) -> str:
    return norm_name(str(s).casefold().replace("тернопіль", ""))


def name_similarity(a, b) -> float:
    import difflib
    plain = difflib.SequenceMatcher(None, norm_name(a), norm_name(b)).ratio()
    latin = difflib.SequenceMatcher(None, norm_name(translit(a)), norm_name(translit(b))).ratio()
    return max(plain, latin)


def match_venue(entry: dict, venues: pd.DataFrame) -> int | None:
    """Id of the venue a gold label refers to, or None. Order: unique exact name; unique venue within 40 m; among several
    neighbours the one with the same address, else the clearly most similar name (also compared transliterated);
    without coordinates: unique same address."""
    import numpy as np

    exact = venues[venues["name"].map(norm_name) == norm_name(entry["name"])]
    if len(exact) == 1:
        return int(exact["id"].iloc[0])
    pool = venues
    if {"lat", "lng"} <= set(venues.columns) and entry.get("lat") is not None:
        dlat = (venues["lat"] - entry["lat"]) * 111_000
        dlng = (venues["lng"] - entry["lng"]) * 111_000 * np.cos(np.radians(entry["lat"]))
        pool = venues[np.hypot(dlat, dlng) <= 40]
        if len(pool) == 1:
            return int(pool["id"].iloc[0])
    if len(pool) == 0:
        return None
    if entry.get("address"):
        same_addr = pool[pool["address"].map(norm_address) == norm_address(entry["address"])]
        if len(same_addr) == 1:
            return int(same_addr["id"].iloc[0])
        if len(same_addr) > 1:
            pool = same_addr
    if len(pool) > 1 and len(pool) < len(venues):
        sim = pool["name"].map(lambda n: name_similarity(n, entry["name"]))
        if sim.max() >= 0.6 and (sim == sim.max()).sum() == 1:
            return int(pool["id"].iloc[int(sim.values.argmax())])
    return None
