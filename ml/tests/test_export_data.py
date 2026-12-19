"""Tests for ml/scripts/export_data.py.

Unit tests always run. The integration test needs a throw-away Postgres and is
skipped unless ML_TEST_DATABASE_URL is set (it creates and drops its own schema,
and never touches anything else).
"""

import csv
import os
import uuid
from pathlib import Path

import pytest

import export_data as ed

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- scrub_text
@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Дзвоніть +380 67 123 45 67 після 18:00", "Дзвоніть <phone> після 18:00"),
        ("пишіть olena.k@gmail.com", "пишіть <email>"),
        ("інста @olena_koval дякую", "інста <handle> дякую"),
        ("меню https://example.com/menu?x=1 супер", "меню <url> супер"),
        ("смачно\n\nі  недорого", "смачно і недорого"),
        (None, ""),
        ("", ""),
    ],
)
def test_scrub_text_masks_pii(raw, expected):
    assert ed.scrub_text(raw) == expected


def test_scrub_text_keeps_normal_numbers():
    # prices, ratings and short ranges are NOT phone numbers
    assert ed.scrub_text("Кава 80-100 грн, оцінка 5/5, 20 хв") == "Кава 80-100 грн, оцінка 5/5, 20 хв"


def test_email_is_not_double_masked_as_handle():
    assert ed.scrub_text("a@b.com") == "<email>"


# ------------------------------------------------------ forbidden-column guard
def test_forbidden_column_guard(tmp_path):
    good = tmp_path / "good.csv"
    good.write_text("venue_id,rating\n1,5\n", encoding="utf-8")
    ed.assert_no_forbidden_columns([good])  # does not raise

    bad = tmp_path / "bad.csv"
    bad.write_text("venue_id,Author_Name\n1,Олег\n", encoding="utf-8")
    with pytest.raises(RuntimeError):
        ed.assert_no_forbidden_columns([bad])


def test_sql_never_selects_personal_columns():
    for sql in (ed.VENUES_SQL, ed.REVIEWS_SQL):
        for column in ("author_name", "edit_token", "ip_hash"):
            assert column not in sql.split("FROM")[0]
    # page_views uses ip_hash only inside COUNT(DISTINCT ...)
    final_select = ed.PAGE_VIEWS_SQL.split("SELECT date_trunc")[1]
    assert "COUNT(DISTINCT ip_hash)" in final_select
    assert final_select.count("ip_hash") == 1


def test_get_dev_url_refuses_production(monkeypatch):
    monkeypatch.setenv("DEV_DATABASE_URL", "postgresql://u:p@host/db")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@host/db")
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    with pytest.raises(SystemExit):
        ed.get_dev_url()


def test_describe_target_hides_credentials():
    text = ed.describe_target("postgresql://user:secret@ep-1.neon.tech/mydb?sslmode=require")
    assert text == "ep-1.neon.tech/mydb"
    assert "secret" not in text and "user" not in text


# -------------------------------------------------------------- integration
TEST_URL = os.environ.get("ML_TEST_DATABASE_URL")


@pytest.mark.skipif(not TEST_URL, reason="ML_TEST_DATABASE_URL not set")
def test_export_end_to_end(tmp_path):
    import psycopg

    schema = f"mltest_{uuid.uuid4().hex[:8]}"
    sql_files = ["schema.sql"] + [
        f"migration-{name}.sql"
        for name in ("working-hours", "review-edit-token", "rate-limits", "page-views")
    ]
    with psycopg.connect(TEST_URL, autocommit=True) as admin:
        admin.execute(f"CREATE SCHEMA {schema}")
        admin.execute(f"SET search_path = {schema}")
        for name in sql_files:
            admin.execute((REPO_ROOT / "backend" / name).read_text(encoding="utf-8"))
        admin.execute(
            "INSERT INTO venues (name, category, district, tags, description, address, "
            "avg_rating, reviews_count, image_urls) VALUES "
            "('Кава №1','кав''ярня','Центр','{тиха,кава}','опис','вул. А, 1',5.0,1,'{u1,u2}'),"
            "('Піца №2','ресторан',NULL,'{}','опис2','вул. Б, 2',0,0,'{}')"
        )
        admin.execute(
            "INSERT INTO reviews (venue_id, author_name, rating, comment, ip_hash, edit_token) "
            "VALUES (1,'СЕКРЕТНЕ_ІМЯ',5,'Дзвоніть +380671234567, @nick','SECRETHASH','SECRETTOKEN')"
        )
        admin.execute(
            "INSERT INTO page_views (path, ip_hash, created_at) VALUES "
            "('/','h1','2026-11-01 10:05+00'),('/','h1','2026-11-01 10:40+00'),"
            "('/','h2','2026-11-01 10:50+00'),('/?venue=1','h1','2026-11-01 10:55+00'),"
            "('/?admin','h3','2026-11-01 11:00+00'),('/some/page','h4','2026-11-01 11:10+00')"
        )
    try:
        with psycopg.connect(TEST_URL, prepare_threshold=None, options=f"-c search_path={schema}") as conn:
            conn.read_only = True
            manifest = ed.export_all(conn, tmp_path)

            # Postgres itself must reject writes on this connection.
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("UPDATE venues SET name = name WHERE false")
            conn.rollback()

        assert manifest["rows"] == {"venues": 2, "reviews": 1, "page_views_hourly": 4}
        assert manifest["comments_changed_by_scrubbing"] == 1

        # nothing personal anywhere in any exported file
        for path in tmp_path.iterdir():
            content = path.read_text(encoding="utf-8")
            for secret in ("СЕКРЕТНЕ_ІМЯ", "SECRETHASH", "SECRETTOKEN", "671234567", "@nick"):
                assert secret not in content, f"{secret} leaked into {path.name}"

        reviews = list(csv.DictReader((tmp_path / "reviews.csv").open(encoding="utf-8")))
        assert reviews[0]["comment"] == "Дзвоніть <phone>, <handle>"

        venues = list(csv.DictReader((tmp_path / "venues.csv").open(encoding="utf-8")))
        assert venues[0]["tags"] == "тиха|кава" and venues[0]["n_images"] == "2"
        assert venues[1]["district"] == ""

        pv = {
            (r["hour_utc"], r["page_key"]): (r["views"], r["visitors"])
            for r in csv.DictReader((tmp_path / "page_views_hourly.csv").open(encoding="utf-8"))
        }
        # 10:00 UTC: 3 home views from 2 distinct visitors; 1 venue view
        assert pv[("2026-11-01T10:00:00+00:00", "home")] == ("3", "2")
        assert pv[("2026-11-01T10:00:00+00:00", "venue:1")] == ("1", "1")
        assert pv[("2026-11-01T11:00:00+00:00", "admin")] == ("1", "1")
        assert pv[("2026-11-01T11:00:00+00:00", "other")] == ("1", "1")
    finally:
        with psycopg.connect(TEST_URL, autocommit=True) as admin:
            admin.execute(f"DROP SCHEMA {schema} CASCADE")
