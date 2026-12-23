"""Offline unit and CLI tests for analysis.sentiment (Phase 9)."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from analysis import sentiment
from db.database import get_connection, init_db, save_products_batch, save_reviews

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "reviews_sample.json"


def _seed_temp_db(db_path: Path, *, with_reviews: bool = True) -> Path:
    """Create a temp SQLite DB with 2 scrape runs (1 drop) and optional reviews."""
    with contextlib.closing(get_connection(db_path)) as conn:
        init_db(conn)
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/alpha_1/index.html",
                    "title": "Alpha Book",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "GB",
                    "price": 20.00,
                    "currency": "GBP",
                    "rating": 4,
                },
            ],
            target_country="GB",
            notes="run 1",
            captured_at="2026-01-10T10:00:00Z",
        )
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/alpha_1/index.html",
                    "title": "Alpha Book",
                    "category": "Travel",
                    "availability": "In stock",
                    "country": "GB",
                    "price": 17.50,
                    "currency": "GBP",
                    "rating": 5,
                },
            ],
            target_country="GB",
            notes="run 2",
            captured_at="2026-01-12T10:00:00Z",
        )
        if with_reviews:
            product_id = int(
                conn.execute(
                    "SELECT id FROM products WHERE source_url = ?",
                    ("https://books.toscrape.com/catalogue/alpha_1/index.html",),
                ).fetchone()["id"]
            )
            scored = sentiment.score_reviews(
                [
                    {
                        "reviewer": "Alice",
                        "rating": 5,
                        "text": "Amazing book, crisp pages and great value!",
                        "reviewed_at": "2026-01-12T12:00:00Z",
                    },
                    {
                        "reviewer": "Bob",
                        "rating": 1,
                        "text": "Arrived damaged with torn pages.",
                        "reviewed_at": "2026-01-12T13:00:00Z",
                    },
                ]
            )
            save_reviews(conn, product_id, scored)
    return db_path


def test_analyze_sentiment_polarity_rules_and_edge_cases() -> None:
    pos = sentiment.analyze_sentiment("Amazing book, loved it and great value!")
    assert pos["label"] == "positive"
    assert pos["score"] > sentiment.POSITIVE_THRESHOLD
    assert pos["model"] == "lexicon-v1"
    assert pos["tokens_scored"] >= 3
    assert pos["positive_hits"]
    assert 0.0 < pos["confidence"] <= 1.0

    neg = sentiment.analyze_sentiment("Terrible quality, broken and damaged.")
    assert neg["label"] == "negative"
    assert neg["score"] < sentiment.NEGATIVE_THRESHOLD
    assert neg["negative_hits"]

    neu = sentiment.analyze_sentiment("Delivered on Tuesday in a cardboard box.")
    assert neu["label"] == "neutral"
    assert neu["score"] == 0.0
    assert neu["confidence"] == 0.0
    assert neu["tokens_scored"] == 0

    negated_pos = sentiment.analyze_sentiment("Not good at all.")
    assert negated_pos["label"] == "negative"
    assert "not:good" in negated_pos["negative_hits"]

    negated_neg = sentiment.analyze_sentiment("Not bad at all.")
    assert negated_neg["label"] == "positive"
    assert "not:bad" in negated_neg["positive_hits"]

    plain = sentiment.analyze_sentiment("good")
    intensified = sentiment.analyze_sentiment("extremely good")
    diminished = sentiment.analyze_sentiment("slightly good")
    assert intensified["score"] > plain["score"] > diminished["score"] > 0.0

    contrast = sentiment.analyze_sentiment("great cover, but binding broke")
    assert contrast["label"] == "negative"

    ex1 = sentiment.analyze_sentiment("good!")
    ex3 = sentiment.analyze_sentiment("good!!!")
    ex6 = sentiment.analyze_sentiment("good!!!!!!")
    assert ex3["score"] > ex1["score"] > plain["score"]
    assert ex6["score"] == ex3["score"]

    curly = sentiment.analyze_sentiment("Don\u2019t\xa0recommend this edition.")
    assert curly["label"] == "negative"
    assert "not:recommend" in curly["negative_hits"]

    for broken in (None, "", "   ", 123, [], {}):
        res = sentiment.analyze_sentiment(broken)
        assert res == {
            "label": "neutral",
            "score": 0.0,
            "confidence": 0.0,
            "model": "lexicon-v1",
            "tokens_scored": 0,
            "positive_hits": [],
            "negative_hits": [],
        }


def test_score_reviews_immutable_and_db_compatible(tmp_path: Path) -> None:
    original_dict = {
        "reviewer": "Reader 1",
        "rating": 5,
        "text": "Wonderful and engaging read.",
        "reviewed_at": "2026-01-10T10:00:00Z",
    }
    raw_items: list[object] = [original_dict, "Terrible binding.", 42, None]

    scored = sentiment.score_reviews(raw_items)

    assert len(scored) == 2
    assert "sentiment_label" not in original_dict
    assert "sentiment_score" not in original_dict
    assert scored[0]["sentiment_label"] == "positive"
    assert scored[1] == {
        "text": "Terrible binding.",
        "sentiment_label": "negative",
        "sentiment_score": sentiment.analyze_sentiment("Terrible binding.")["score"],
    }

    db_path = tmp_path / "reviews.db"
    with contextlib.closing(get_connection(db_path)) as conn:
        init_db(conn)
        save_products_batch(
            conn,
            [
                {
                    "url": "https://books.toscrape.com/catalogue/item_1/index.html",
                    "title": "Item 1",
                    "country": "GB",
                    "price": 10.0,
                    "currency": "GBP",
                }
            ],
            captured_at="2026-01-10T10:00:00Z",
        )
        product_id = int(conn.execute("SELECT id FROM products").fetchone()["id"])
        first_insert = save_reviews(conn, product_id, scored)
        second_insert = save_reviews(conn, product_id, scored)
        assert first_insert == 2
        assert second_insert == 0


def test_summarize_sentiments_passthrough_rescore_and_empty() -> None:
    empty = sentiment.summarize_sentiments([])
    assert empty == {
        "total": 0,
        "positive": 0,
        "neutral": 0,
        "negative": 0,
        "positive_pct": 0.0,
        "neutral_pct": 0.0,
        "negative_pct": 0.0,
        "average_score": 0.0,
        "overall_label": "neutral",
        "model": "lexicon-v1",
    }

    batch = [
        {"text": "terrible", "sentiment_label": "positive", "sentiment_score": 0.9},
        {"text": "Delivered Tuesday.", "sentiment_label": "neutral", "sentiment_score": 1.5},
        {"text": "Poor quality", "sentiment_label": "negative", "sentiment_score": float("nan")},
        {"text": "Broken", "sentiment_label": "negative", "sentiment_score": True},
        "Plain factual note.",
        12345,
        None,
    ]
    summary = sentiment.summarize_sentiments(batch)
    assert summary["total"] == 5
    # First keeps pre-scored positive (0.9); second re-scores neutral (0.0);
    # third & fourth re-score negative; fifth is neutral.
    assert summary["positive"] == 1
    assert summary["neutral"] == 2
    assert summary["negative"] == 2
    assert summary["positive_pct"] == 20.0
    assert summary["neutral_pct"] == 40.0
    assert summary["negative_pct"] == 40.0
    assert summary["model"] == "lexicon-v1"


def test_generate_change_summary_window_currency_movers_and_hooks() -> None:
    now = datetime(2026, 1, 20, 12, 0, 0, tzinfo=timezone.utc)
    changes = [
        {
            "source_url": "https://example.com/old",
            "title": "Old Book",
            "country": "GB",
            "previous_price": 20.0,
            "previous_currency": "GBP",
            "latest_price": 5.0,
            "latest_currency": "GBP",
            "latest_captured_at": "2026-01-01T12:00:00Z",
            "delta": -15.0,
            "pct_change": -75.0,
        },
        {
            "source_url": "https://example.com/mismatch",
            "title": "Currency Shift",
            "country": "US",
            "previous_price": 10.0,
            "previous_currency": "GBP",
            "latest_price": 12.0,
            "latest_currency": "USD",
            "latest_captured_at": "2026-01-19T12:00:00Z",
            "delta": None,
            "pct_change": None,
        },
        *[
            {
                "source_url": f"https://example.com/drop-{idx}",
                "title": f"Drop {idx}",
                "country": "GB",
                "previous_price": 30.0,
                "previous_currency": "GBP",
                "latest_price": 30.0 - idx,
                "latest_currency": "GBP",
                "latest_captured_at": "2026-01-18T12:00:00Z",
                "delta": float(-idx),
                "pct_change": round((-idx / 30.0) * 100.0, 2),
            }
            for idx in (1, 2, 3, 4)
        ],
        *[
            {
                "source_url": f"https://example.com/inc-{idx}",
                "title": f"Inc {idx}",
                "country": "US",
                "previous_price": 20.0,
                "previous_currency": "USD",
                "latest_price": 20.0 + idx,
                "latest_currency": "USD",
                "latest_captured_at": "2026-01-19T10:00:00Z",
                "delta": float(idx),
                "pct_change": round((idx / 20.0) * 100.0, 2),
            }
            for idx in (1, 2, 3, 4)
        ],
        {
            "source_url": "https://example.com/flat",
            "title": "Flat Book",
            "country": "GB",
            "previous_price": 15.0,
            "previous_currency": "GBP",
            "latest_price": 15.0,
            "latest_currency": "GBP",
            "latest_captured_at": "2026-01-17T10:00:00Z",
            "delta": 0.0,
            "pct_change": 0.0,
        },
    ]
    rev_summary = sentiment.summarize_sentiments(["Amazing read!", "Damaged copy."])

    result = sentiment.generate_change_summary(
        changes,
        sentiment_summary=rev_summary,
        window_days=7,
        now_utc=now,
    )
    assert result["mode"] == "template"
    assert result["stats"] == {
        "total_pairs": 10,
        "excluded_outside_window": 1,
        "changed_count": 8,
        "drops_count": 4,
        "increases_count": 4,
        "unchanged_count": 1,
        "mismatched_currency_count": 1,
    }
    assert [d["title"] for d in result["top_drops"]] == ["Drop 4", "Drop 3", "Drop 2"]
    assert [i["title"] for i in result["top_increases"]] == ["Inc 4", "Inc 3", "Inc 2"]
    assert set(result["currency_breakdown"].keys()) == {"GBP", "USD"}
    assert "Review sentiment (2 review(s))" in result["summary_text"]
    assert "Skipped 1 mismatched-currency pair(s)" in result["summary_text"]

    all_time = sentiment.generate_change_summary(
        changes,
        window_days=None,
        now_utc=now,
    )
    assert all_time["stats"]["total_pairs"] == 11
    assert all_time["stats"]["excluded_outside_window"] == 0
    assert all_time["top_drops"][0]["title"] == "Old Book"

    empty_res = sentiment.generate_change_summary([], now_utc=now)
    assert "second scrape" in empty_res["summary_text"]
    assert empty_res["stats"]["total_pairs"] == 0

    llm_res = sentiment.generate_change_summary(
        changes,
        window_days=7,
        now_utc=now,
        llm_fn=lambda prompt: f"Custom summary ({len(prompt)} chars)",
    )
    assert llm_res["mode"] == "llm"
    assert llm_res["summary_text"].startswith("Custom summary (")
    assert "warning" not in llm_res

    def _boom(_prompt: str) -> str:
        raise RuntimeError("Upstream failed via http://alice:s3cr3t@proxy:8080")

    fallback_res = sentiment.generate_change_summary(
        changes,
        window_days=7,
        now_utc=now,
        llm_fn=_boom,
    )
    assert fallback_res["mode"] == "template-fallback"
    assert "alice:s3cr3t" not in fallback_res["warning"]
    assert "http://***@proxy:8080" in fallback_res["warning"]

    blank_res = sentiment.generate_change_summary(
        changes,
        window_days=7,
        now_utc=now,
        llm_fn=lambda _prompt: "   ",
    )
    assert blank_res["mode"] == "template-fallback"
    assert "warning" in blank_res

    for bad_window in (0, -3, True, False):
        with pytest.raises(ValueError):
            sentiment.generate_change_summary([], window_days=bad_window)  # type: ignore[arg-type]


def test_evaluate_predictions_on_synthetic_fixture_and_validation() -> None:
    samples = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    assert len(samples) == 18

    report = sentiment.evaluate_predictions(samples)
    assert report["model"] == "lexicon-v1"
    assert report["total"] == 18
    assert report["accuracy"] >= 0.70
    assert set(report["per_class"].keys()) == {"positive", "neutral", "negative"}
    assert set(report["confusion_matrix"].keys()) == {"positive", "neutral", "negative"}
    assert isinstance(report["misclassified"], list)
    assert report["correct"] + len(report["misclassified"]) == 18

    with pytest.raises(ValueError):
        sentiment.evaluate_predictions([])
    with pytest.raises(ValueError):
        sentiment.evaluate_predictions([{"text": "hi", "expected_label": "mixed"}])
    with pytest.raises(ValueError):
        sentiment.evaluate_predictions(["not-a-mapping"])  # type: ignore[list-item]


def test_cli_subcommands_and_error_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. score-text
    rc = sentiment.main(["score-text", "Good cover art, but the binding broke"])
    assert rc == 0
    out, err = capsys.readouterr()
    assert err == ""
    assert json.loads(out)["label"] == "negative"

    # 2. score-reviews from stdin
    monkeypatch.setattr(sys, "stdin", io.StringIO('[{"text": "Amazing book!"}]'))
    rc = sentiment.main(["score-reviews"])
    assert rc == 0
    out, err = capsys.readouterr()
    payload = json.loads(out)
    assert payload["summary"]["positive"] == 1
    assert "Scored reviews: 1" in err

    # 3. score-reviews from UTF-8-sig BOM file
    bom_file = tmp_path / "bom_reviews.json"
    bom_file.write_text(
        json.dumps([{"text": "Terrible quality."}, {"text": "Standard copy."}]),
        encoding="utf-8-sig",
    )
    rc = sentiment.main(["score-reviews", "--input", str(bom_file)])
    assert rc == 0
    out, _ = capsys.readouterr()
    assert json.loads(out)["summary"]["total"] == 2

    # 4. evaluate fixture
    rc = sentiment.main(["evaluate", "--input", str(FIXTURE_PATH)])
    assert rc == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["total"] == 18
    assert "Accuracy:" in err

    # 5. summarize on seeded DB (json, text, all-time)
    seeded = _seed_temp_db(tmp_path / "seeded.db", with_reviews=True)
    rc = sentiment.main(["summarize", "--db-path", str(seeded), "--all-time"])
    assert rc == 0
    out, _ = capsys.readouterr()
    summary_json = json.loads(out)
    assert summary_json["stats"]["drops_count"] == 1
    assert summary_json["sentiment_summary"]["total"] == 2

    rc = sentiment.main(
        ["summarize", "--db-path", str(seeded), "--all-time", "--format", "text"]
    )
    assert rc == 0
    out, _ = capsys.readouterr()
    assert "Alpha Book" in out
    assert "Review sentiment (2 review(s))" in out

    # 6. summarize on DB without reviews table
    no_reviews_db = _seed_temp_db(tmp_path / "no_reviews.db", with_reviews=False)
    with contextlib.closing(sqlite3.connect(no_reviews_db)) as conn:
        conn.execute("DROP TABLE reviews")
        conn.commit()
    rc = sentiment.main(["summarize", "--db-path", str(no_reviews_db), "--all-time"])
    assert rc == 0
    out, _ = capsys.readouterr()
    assert json.loads(out)["sentiment_summary"] is None

    # 7. error cases: missing DB, invalid JSON, non-list JSON, negative --days
    missing_db = tmp_path / "does_not_exist.db"
    rc = sentiment.main(["summarize", "--db-path", str(missing_db)])
    assert rc == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "not found" in err.lower()
    assert not missing_db.exists()

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid", encoding="utf-8")
    rc = sentiment.main(["score-reviews", "--input", str(bad_json)])
    assert rc == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Traceback" not in err

    obj_json = tmp_path / "obj.json"
    obj_json.write_text('{"text": "hi"}', encoding="utf-8")
    rc = sentiment.main(["score-reviews", "--input", str(obj_json)])
    assert rc == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "list" in err.lower()

    rc = sentiment.main(["summarize", "--db-path", str(seeded), "--days", "-1"])
    assert rc == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Traceback" not in err


def test_import_sentiment_has_no_data_or_log_side_effects(tmp_path: Path) -> None:
    target_db = tmp_path / "no_db.db"
    target_log = tmp_path / "no_log.log"
    data_before = sorted(p.name for p in (REPO_ROOT / "data").iterdir())
    logs_before = sorted(p.name for p in (REPO_ROOT / "logs").iterdir())

    proc = subprocess.run(
        [sys.executable, "-c", "import analysis.sentiment"],
        cwd=str(REPO_ROOT),
        env={
            "PATH": "",
            "SYSTEMROOT": str(Path("C:/Windows")),
            "DB_PATH": str(target_db),
            "LOG_PATH": str(target_log),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not target_db.exists()
    assert not target_log.exists()
    assert sorted(p.name for p in (REPO_ROOT / "data").iterdir()) == data_before
    assert sorted(p.name for p in (REPO_ROOT / "logs").iterdir()) == logs_before
