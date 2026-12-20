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
