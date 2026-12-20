"""Generate a SYNTHETIC demo dataset with the same schema as export_data.py.

Why this exists
---------------
The notebooks are written for the real export in ml/data/. When that folder is
missing (fresh clone, CI, a reviewer without database access) they fall back to
this generator so that "Restart & Run All" still works end-to-end.

IMPORTANT: this data is made up. Venue names/categories/descriptions/prices/
coordinates come from the committed venues.json (public information), but
districts, tags, reviews and page views are SIMULATED with a fixed random seed.
Never quote numbers computed on it as findings about the real site — the
notebooks print a red banner whenever they run on demo data.

Usage:  python ml/scripts/make_demo_data.py          (writes ml/data_demo/)
"""

from __future__ import annotations

import csv
import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

ML_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = ML_DIR.parent
DEMO_DIR = ML_DIR / "data_demo"
SEED = 20261219

CENTER = (49.5535, 25.5948)  # approx. centre of Ternopil

# keyword found in the real description -> tag (gives tags a real, learnable link to text)
KEYWORD_TAGS = {
    "кав": "кава", "десерт": "десерти", "випіч": "випічка", "сніданк": "сніданки",
    "піц": "піца", "пив": "пиво", "коктейл": "коктейлі", "суші": "суші", "ролл": "суші",
    "паст": "паста", "італійськ": "італійська кухня", "грузинськ": "грузинська кухня",
    "українськ": "українська кухня", "бургер": "бургери", "стейк": "м'ясо", "м'яс": "м'ясо",
    "дит": "з дітьми", "собак": "pet-friendly", "тер": "літня тераса", "жив": "жива музика",
    "затишн": "затишно", "тих": "тихо", "вино": "вино",
}
CATEGORY_DEFAULT_TAGS = {
    "кав'ярня": ["кава"], "ресторан": ["повноцінні страви"], "бар": ["алкоголь"],
}
COMMENTS = [
    "Смачно і затишно", "Обслуговування швидке", "Трохи дорого, але варто",
    "Чудова кава, повернуся ще", "Гучно ввечері", "Люблю це місце", "Нормально, без захвату",
    "Великі порції", "Було тихо і спокійно", "Не сподобався сервіс", "", "", "",
]


def zone(lat: float, lng: float) -> str:
    """Synthetic 'district' from the direction relative to the centre."""
    d_lat, d_lng = lat - CENTER[0], (lng - CENTER[1]) * math.cos(math.radians(lat))
    if math.hypot(d_lat, d_lng) < 0.009:  # ~1 km
        return "Центр"
    if abs(d_lat) > abs(d_lng):
        return "Північ" if d_lat > 0 else "Південь"
    return "Схід" if d_lng > 0 else "Захід"


def build_venues(rng: random.Random) -> list[dict]:
    raw = json.loads((REPO_ROOT / "venues.json").read_text(encoding="utf-8"))
    venues = []
    for i, v in enumerate(raw, start=1):
        text = v["description"].lower()
        tags = [tag for kw, tag in KEYWORD_TAGS.items() if kw in text]
        tags += CATEGORY_DEFAULT_TAGS.get(v["category"], [])
        tags = sorted(set(tags))
        venues.append(
            {
                "id": i,
                "name": v["name"],
                "category": v["category"],
                "district": zone(v["lat"], v["lng"]),
                "tags": "|".join(tags),
                "description": v["description"],
                "address": v["address"],
                "lat": v["lat"],
                "lng": v["lng"],
                "price_level": v.get("price_level") or "",
                "working_hours": "",
                "n_images": len(v.get("image_urls") or []),
                "created_at": (
                    datetime(2026, 8, 1, tzinfo=timezone.utc) + timedelta(days=rng.randint(0, 40))
                ).isoformat(),
            }
        )
    return venues


def build_reviews(rng: random.Random, venues: list[dict]) -> list[dict]:
    """~40 venues get 3-10 reviews; rating depends a little on price/category + noise."""
    reviews, review_id = [], 1
    reviewed = rng.sample(venues, k=min(40, len(venues)))
    for v in reviewed:
        base = 3.9 + (0.3 if v["price_level"] == "$$$" else 0) + (0.2 if v["category"] == "кав'ярня" else 0)
        base += rng.uniform(-0.5, 0.5)  # venue-level quality we cannot observe
        for _ in range(rng.randint(3, 10)):
            rating = max(1, min(5, round(rng.gauss(base, 0.8))))
            created = datetime(2026, 9, 1, tzinfo=timezone.utc) + timedelta(
                days=rng.randint(0, 100), hours=rng.randint(0, 23)
            )
            reviews.append(
                {
                    "review_id": review_id,
                    "venue_id": v["id"],
                    "rating": rating,
                    "comment": rng.choice(COMMENTS),
                    "created_at": created.isoformat(),
                }
            )
            review_id += 1
    return reviews


def add_denormalised(venues: list[dict], reviews: list[dict]) -> None:
    """Mimic venues.avg_rating / reviews_count (maintained by the backend)."""
    by_venue: dict[int, list[int]] = {}
    for r in reviews:
        by_venue.setdefault(r["venue_id"], []).append(r["rating"])
    for v in venues:
        ratings = by_venue.get(v["id"], [])
        v["avg_rating"] = round(sum(ratings) / len(ratings), 1) if ratings else 0
        v["reviews_count"] = len(ratings)


def build_page_views(rng: random.Random, venues: list[dict], days: int = 75) -> list[dict]:
    """Hourly aggregates with daily/weekly seasonality and a growth trend."""
    hour_profile = [0.2, 0.1, 0.05, 0.05, 0.05, 0.1, 0.3, 0.6, 0.8, 0.9, 1.0, 1.1,
                    1.3, 1.2, 1.0, 1.0, 1.1, 1.3, 1.6, 1.9, 2.0, 1.7, 1.1, 0.5]
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    rows = []
    for day in range(days):
        weekday = (start + timedelta(days=day)).weekday()
        weekend = 1.35 if weekday in (4, 5) else 1.0
        trend = 1 + day / days  # traffic doubles over the period
        for hour in range(24):
            ts = start + timedelta(days=day, hours=hour)
            expected = 3.0 * hour_profile[hour] * weekend * trend
            views = max(0, round(rng.gauss(expected, math.sqrt(expected) + 0.5)))
            if views == 0:
                continue
            home = int(views * 0.8)
            parts = {"home": home}
            for _ in range(views - home):  # the rest: venue deep links / admin / other
                key = rng.choices(
                    [f"venue:{rng.choice(venues)['id']}", "admin", "other"], weights=[8, 1, 1]
                )[0]
                parts[key] = parts.get(key, 0) + 1
            for key, n in parts.items():
                if n:
                    rows.append(
                        {
                            "hour_utc": ts.isoformat(),
                            "page_key": key,
                            "views": n,
                            "visitors": max(1, int(n * rng.uniform(0.5, 0.95))),
                        }
                    )
    return rows


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main(out_dir: Path = DEMO_DIR) -> Path:
    rng = random.Random(SEED)
    out_dir.mkdir(parents=True, exist_ok=True)
    venues = build_venues(rng)
    reviews = build_reviews(rng, venues)
    add_denormalised(venues, reviews)
    page_views = build_page_views(rng, venues)

    write_csv(out_dir / "venues.csv", venues)
    write_csv(out_dir / "reviews.csv", reviews)
    write_csv(out_dir / "page_views_hourly.csv", page_views)
    (out_dir / "export_manifest.json").write_text(
        json.dumps({"DEMO": True, "note": "synthetic data, see make_demo_data.py"}, indent=2),
        encoding="utf-8",
    )
    return out_dir


if __name__ == "__main__":
    print(f"Demo data written to {main()}")
