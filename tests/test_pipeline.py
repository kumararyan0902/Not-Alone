"""Offline unit and integration tests for pipeline.py."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

import config
from db import database as db
from fetcher import fetcher as polite_fetcher
from fetcher import proxy_manager as pm
import pipeline

BASE_CAT_URL = "https://books.toscrape.com/catalogue/category/books/travel_2/index.html"


def _make_books_html(price_one: str, price_two: str = "£45.17") -> str:
    return f"""
    <html>
      <body>
        <article class="product_pod">
          <p class="star-rating Four"></p>
          <h3><a href="../../../its-only-the-himalayas_981/index.html"
                 title="It's Only the Himalayas">It's Only...</a></h3>
          <p class="price_color">{price_one}</p>
        </article>
        <article class="product_pod">
          <p class="star-rating Two"></p>
          <h3><a href="../../../full-moon-over-noahs-ark_811/index.html"
                 title="Full Moon over Noah's Ark">Full Moon...</a></h3>
          <p class="price_color">{price_two}</p>
        </article>
      </body>
    </html>
    """


@pytest.fixture(autouse=True)
def _reset_proxy_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    pm.reset_rotation_state()
    for key in (
        "PROXY_URL",
        "PROXY_USER",
        "PROXY_PASS",
        "PROXY_POOL",
        "DB_PATH",
        "TARGET_COUNTRY",
        "LOG_PATH",
    ):
        monkeypatch.delenv(key, raising=False)
    yield
    pm.reset_rotation_state()
    closed_ids: set[int] = set()
    for target in (polite_fetcher.logger, logging.getLogger("pipeline")):
        for handler in list(target.handlers):
            if getattr(handler, "_not_alone_handler", False):
                target.removeHandler(handler)
                if id(handler) not in closed_ids:
                    handler.close()
                    closed_ids.add(id(handler))


class TestPlanJobs:
    def test_normalizes_and_deduplicates_preserving_order(self) -> None:
        jobs = pipeline.plan_jobs(
            [
                "HTTPS://Books.ToScrape.com/catalogue/Page-1.html#top",
                {"url": "https://books.toscrape.com/catalogue/Page-1.html#other", "category": " Travel "},
                {"url": "https://books.toscrape.com/catalogue/Page-1.html", "country": "us"},
                "https://books.toscrape.com/catalogue/page-2.html",
            ],
            country="gb",
        )

        assert jobs == [
            {
                "url": "https://books.toscrape.com/catalogue/Page-1.html",
                "country": "GB",
                "category": None,
            },
            {
                "url": "https://books.toscrape.com/catalogue/Page-1.html",
                "country": "US",
                "category": None,
            },
            {
                "url": "https://books.toscrape.com/catalogue/page-2.html",
                "country": "GB",
                "category": None,
            },
        ]

    @pytest.mark.parametrize(
        "bad_targets,country",
        [
            ("https://books.toscrape.com/", "GB"),
            (b"https://books.toscrape.com/", "GB"),
            ([], "GB"),
            (["ftp://books.toscrape.com/file"], "GB"),
            (["https://books.toscrape.com/"], ""),
            ([{"url": "https://books.toscrape.com/", "country": "USA"}], "GB"),
            ([{"url": "https://books.toscrape.com/", "category": 123}], "GB"),
            ([123], "GB"),
        ],
    )
    def test_rejects_invalid_inputs(self, bad_targets: Any, country: str) -> None:
        with pytest.raises(ValueError):
            pipeline.plan_jobs(bad_targets, country=country)


class TestRunPipelineOffline:
    def test_blank_source_url_falls_back_to_url(self, tmp_path: Path) -> None:
        db_file = tmp_path / "blank_source.db"
        cfg = config.Settings(db_path=str(db_file), target_country="GB", log_path="")

        def clean_with_blank_source(records: Any, country: str, **kw: Any) -> list[dict[str, Any]]:
            return [
                {
                    "source_url": "   ",
                    "url": "https://books.toscrape.com/catalogue/fallback-1/index.html",
                    "title": "Fallback Book",
                    "price": 12.0,
                    "currency": "GBP",
                    "rating": 4,
                    "country": country,
                },
                {
                    "source_url": "",
                    "url": "https://books.toscrape.com/catalogue/fallback-2/index.html",
                    "title": "Fallback Book 2",
                    "price": 14.0,
                    "currency": "GBP",
                    "rating": 5,
                    "country": country,
                },
            ]

        summary = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg,
            fetch_fn=lambda url, **kw: _make_books_html("£12.00"),
            clean_fn=clean_with_blank_source,
        )
        assert summary["status"] == "completed"
        assert summary["saved_snapshots"] == 2

        conn = db.get_connection(db_file)
        try:
            saved_urls = sorted(
                row["source_url"] for row in db.get_price_history(conn)
            )
            assert saved_urls == [
                "https://books.toscrape.com/catalogue/fallback-1/index.html",
                "https://books.toscrape.com/catalogue/fallback-2/index.html",
            ]
        finally:
            conn.close()

    def test_availability_flows_from_card_to_db(self, tmp_path: Path) -> None:
        html = """
        <html><body>
          <article class="product_pod">
            <p class="star-rating Four"></p>
            <h3><a href="../../../in-stock_1/index.html" title="Available Book">Available</a></h3>
            <div class="product_price">
              <p class="price_color">£21.50</p>
              <p class="instock availability"><i class="icon-ok"></i>\n    In stock\n</p>
            </div>
          </article>
          <article class="product_pod">
            <p class="star-rating Two"></p>
            <h3><a href="../../../out-stock_2/index.html" title="Sold Out Book">Sold Out</a></h3>
            <div class="product_price">
              <p class="price_color">£19.00</p>
              <p class="outofstock availability">Out of stock</p>
            </div>
          </article>
        </body></html>
        """
        db_file = tmp_path / "availability.db"
        cfg = config.Settings(db_path=str(db_file), target_country="GB", log_path="")
        summary = pipeline.run_pipeline(
            [{"url": BASE_CAT_URL, "category": "Travel"}],
            settings=cfg,
            fetch_fn=lambda url, **kw: html,
        )
        assert summary["status"] == "completed"
        assert summary["saved_snapshots"] == 2

        conn = db.get_connection(db_file)
        try:
            avail_by_title = {
                row["title"]: row["availability"]
                for row in db.get_price_history(conn)
            }
            assert avail_by_title == {
                "Available Book": "In stock",
                "Sold Out Book": "Out of stock",
            }
        finally:
            conn.close()

    def test_two_run_end_to_end_tracks_price_change(self, tmp_path: Path) -> None:
        db_file = tmp_path / "two_run.db"
        cfg = config.Settings(db_path=str(db_file), target_country="GB", log_path="")
        html_by_run = [
            _make_books_html("£51.77", "£45.17"),
            _make_books_html("£49.77", "£45.17"),
        ]

        summary1 = pipeline.run_pipeline(
            [{"url": BASE_CAT_URL, "category": "Travel"}],
            settings=cfg,
            captured_at="2026-01-01T10:00:00Z",
            fetch_fn=lambda url, **kw: html_by_run[0],
        )
        summary2 = pipeline.run_pipeline(
            [{"url": BASE_CAT_URL, "category": "Travel"}],
            settings=cfg,
            captured_at="2026-01-02T10:00:00Z",
            fetch_fn=lambda url, **kw: html_by_run[1],
        )

        assert summary1["status"] == "completed"
        assert summary1["saved_snapshots"] == 2
        assert summary2["status"] == "completed"
        assert summary2["saved_snapshots"] == 2

        conn = db.get_connection(db_file)
        try:
            assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 2
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 4
            assert conn.execute("SELECT COUNT(*) FROM scrape_runs").fetchone()[0] == 2

            changes = db.get_price_changes(conn, changed_only=True)
            assert len(changes) == 1
            assert changes[0]["delta"] == -2.0
            assert changes[0]["pct_change"] == -3.86
        finally:
            conn.close()

    def test_category_enrichment_and_missing_url_record(self, tmp_path: Path) -> None:
        db_file = tmp_path / "cat.db"
        cfg = config.Settings(db_path=str(db_file), target_country="GB", log_path="")

        def fake_parse(html: str, base_url: str) -> list[dict[str, Any]]:
            return [
                {
                    "title": "Valid Book",
                    "price": "£10.00",
                    "rating": "Three",
                    "url": "https://books.toscrape.com/catalogue/valid_1/index.html",
                },
                {
                    "title": "Already Categorized",
                    "price": "£12.00",
                    "rating": "Five",
                    "url": "https://books.toscrape.com/catalogue/cat_2/index.html",
                    "category": "Fiction",
                },
                {
                    "title": "No URL Book",
                    "price": "£8.00",
                    "rating": "Two",
                    "url": None,
                },
            ]

        summary = pipeline.run_pipeline(
            [{"url": BASE_CAT_URL, "category": "Travel"}],
            settings=cfg,
            fetch_fn=lambda url, **kw: "<html></html>",
            parse_fn=fake_parse,
        )

        assert summary["status"] == "completed"
        assert summary["raw_records"] == 3
        assert summary["cleaned_records"] == 3
        assert summary["dropped_records"] == 1
        assert summary["saved_snapshots"] == 2

        conn = db.get_connection(db_file)
        try:
            rows = conn.execute("SELECT title, category FROM products ORDER BY title").fetchall()
            cats = {row["title"]: row["category"] for row in rows}
            assert cats == {
                "Already Categorized": "Fiction",
                "Valid Book": "Travel",
            }
        finally:
            conn.close()

    def test_proxy_pool_rotation_redaction_and_strict_country(self, tmp_path: Path) -> None:
        db_file = tmp_path / "pool.db"
        pool = (
            "US=http://u1:s1@us1.example:8080,"
            "US=http://u2:s2@us2.example:8080"
        )
        cfg = config.Settings(db_path=str(db_file), proxy_pool=pool, target_country="US", log_path="")
        seen_proxies: list[dict[str, str] | None] = []

        def fake_fetch(url: str, *, proxy: dict[str, str] | None = None, **kw: Any) -> str:
            seen_proxies.append(proxy)
            return _make_books_html("£20.00")

        summary = pipeline.run_pipeline(
            [
                "https://books.toscrape.com/catalogue/category/books/travel_2/index.html",
                "https://books.toscrape.com/catalogue/category/books/mystery_3/index.html",
                {"url": "https://books.toscrape.com/catalogue/category/books/art_25/index.html", "country": "JP"},
            ],
            settings=cfg,
            strict_country=True,
            fetch_fn=fake_fetch,
        )

        assert seen_proxies[0] == {
            "http": "http://u1:s1@us1.example:8080",
            "https": "http://u1:s1@us1.example:8080",
        }
        assert seen_proxies[1] == {
            "http": "http://u2:s2@us2.example:8080",
            "https": "http://u2:s2@us2.example:8080",
        }
        assert summary["status"] == "partial"
        assert summary["succeeded_jobs"] == 2
        assert summary["failed_jobs"] == 1
        assert summary["jobs"][0]["proxy"] == {
            "http": "http://***@us1.example:8080",
            "https": "http://***@us1.example:8080",
        }
        assert summary["jobs"][1]["proxy"] == {
            "http": "http://***@us2.example:8080",
            "https": "http://***@us2.example:8080",
        }
        serialized = json.dumps(summary)
        for secret in ("u1:s1", "u2:s2", "s1@", "s2@"):
            assert secret not in serialized
        assert "No proxy available for country JP" in summary["jobs"][2]["error"]

    def test_error_message_redacts_embedded_credentials(self, tmp_path: Path) -> None:
        cfg = config.Settings(db_path=str(tmp_path / "redact.db"), target_country="GB", log_path="")

        def boom(url: str, **kw: Any) -> str:
            raise RuntimeError("failed via http://alice:secret@proxy:8080")

        summary = pipeline.run_pipeline([BASE_CAT_URL], settings=cfg, fetch_fn=boom)

        assert summary["status"] == "failed"
        assert "alice" not in summary["jobs"][0]["error"]
        assert "secret" not in summary["jobs"][0]["error"]
        assert "http://***@proxy:8080" in summary["jobs"][0]["error"]
        assert "alice:secret" not in json.dumps(summary["errors"])

    def test_partial_and_all_failed_db_status_and_savepoint_rollback(self, tmp_path: Path) -> None:
        db_partial = tmp_path / "partial.db"
        cfg_partial = config.Settings(db_path=str(db_partial), target_country="GB", log_path="")
        url_bad = "https://books.toscrape.com/catalogue/category/books/bad_1/index.html"
        url_ok = "https://books.toscrape.com/catalogue/category/books/ok_2/index.html"

        def partial_fetch(url: str, **kw: Any) -> str:
            if url == url_bad:
                raise polite_fetcher.FetchHTTPError(
                    "HTTP 403 Forbidden",
                    url=url,
                    status_code=403,
                    label="Forbidden",
                    attempts=1,
                )
            return _make_books_html("£15.00", "£19.00")

        summary = pipeline.run_pipeline([url_bad, url_ok], settings=cfg_partial, fetch_fn=partial_fetch)
        assert summary["status"] == "partial"
        assert summary["succeeded_jobs"] == 1
        assert summary["failed_jobs"] == 1
        assert summary["saved_snapshots"] == 2

        conn = db.get_connection(db_partial)
        try:
            row = conn.execute("SELECT status FROM scrape_runs WHERE id = ?", (summary["run_id"],)).fetchone()
            assert row["status"] == "partial"
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 2
        finally:
            conn.close()

        # Mid-job savepoint rollback: first record valid, second record triggers ValueError.
        db_sp = tmp_path / "savepoint.db"
        cfg_sp = config.Settings(db_path=str(db_sp), target_country="GB", log_path="")

        def bad_clean(records: Any, country: str, **kw: Any) -> list[dict[str, Any]]:
            return [
                {"url": "https://books.toscrape.com/a", "title": "A", "price": 10.0, "currency": "GBP", "rating": 3, "country": country},
                {"url": "https://books.toscrape.com/b", "title": "B", "price": -5.0, "currency": "GBP", "rating": 3, "country": country},
            ]

        failed_summary = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_sp,
            fetch_fn=lambda url, **kw: "<html></html>",
            parse_fn=lambda html, base: [{}],
            clean_fn=bad_clean,
        )
        assert failed_summary["status"] == "failed"
        assert failed_summary["saved_snapshots"] == 0

        conn = db.get_connection(db_sp)
        try:
            row = conn.execute("SELECT status FROM scrape_runs WHERE id = ?", (failed_summary["run_id"],)).fetchone()
            assert row["status"] == "failed"
            assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0
        finally:
            conn.close()

    def test_configured_proxy_never_falls_back_to_direct(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        called = False

        def fail_if_called(*args: Any, **kwargs: Any) -> str:
            nonlocal called
            called = True
            raise AssertionError("fetch_fn must not be called without a selected proxy")

        # Non-matching country in pool with strict_country=False must still fail.
        cfg_pool = config.Settings(
            db_path=str(tmp_path / "no_fallback_pool.db"),
            proxy_pool="US=http://u:p@us1.example:8080",
            target_country="JP",
            log_path="",
        )
        res_pool = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_pool,
            strict_country=False,
            fetch_fn=fail_if_called,
        )
        assert not called
        assert res_pool["status"] == "failed"
        assert "No proxy available for country JP" in res_pool["jobs"][0]["error"]

        # Comment-only proxy pool must fail instead of going direct.
        cfg_comments = config.Settings(
            db_path=str(tmp_path / "no_fallback_comments.db"),
            proxy_pool="# disabled pool",
            target_country="GB",
            log_path="",
        )
        res_comments = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_comments,
            fetch_fn=fail_if_called,
        )
        assert not called
        assert res_comments["status"] == "failed"
        assert "Proxy pool is configured" in res_comments["jobs"][0]["error"]

        # Configured PROXY_URL yielding None must fail instead of going direct.
        monkeypatch.setattr(pipeline, "build_proxy_dict", lambda *a, **kw: None)
        cfg_url = config.Settings(
            db_path=str(tmp_path / "no_fallback_url.db"),
            proxy_url="http://proxy.example:8080",
            target_country="GB",
            log_path="",
        )
        res_url = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_url,
            fetch_fn=fail_if_called,
        )
        assert not called
        assert res_url["status"] == "failed"
        assert "Proxy URL is configured" in res_url["jobs"][0]["error"]

    def test_proxy_failover_only_on_network_error_and_bounded(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.WARNING, logger="pipeline")
        pool = (
            "GB=http://u1:pw1@gb1.example:8080,"
            "GB=http://u2:pw2@gb2.example:8080,"
            "GB=http://u3:pw3@gb3.example:8080,"
            "US=http://us:pwus@us1.example:8080"
        )
        cfg = config.Settings(
            db_path=str(tmp_path / "failover.db"),
            proxy_pool=pool,
            target_country="GB",
            log_path="",
        )
        seen: list[str] = []

        def flaky_fetch(url: str, *, proxy: dict[str, str] | None = None, **kw: Any) -> str:
            assert proxy is not None
            seen.append(proxy["https"])
            if len(seen) < 3:
                raise polite_fetcher.FetchNetworkError(
                    f"network down via {proxy['https']}",
                    url=url,
                    attempts=1,
                )
            return _make_books_html("£18.00")

        summary = pipeline.run_pipeline([BASE_CAT_URL], settings=cfg, fetch_fn=flaky_fetch)
        assert summary["status"] == "completed"
        assert summary["jobs"][0]["proxy_attempts"] == 3
        assert seen == [
            "http://u1:pw1@gb1.example:8080",
            "http://u2:pw2@gb2.example:8080",
            "http://u3:pw3@gb3.example:8080",
        ]
        assert not any("us1.example" in s for s in seen)
        assert summary["jobs"][0]["proxy"] == {
            "http": "http://***@gb3.example:8080",
            "https": "http://***@gb3.example:8080",
        }
        combined_logs = "\n".join(r.getMessage() for r in caplog.records) + json.dumps(summary)
        for secret in ("pw1", "pw2", "pw3", "pwus"):
            assert secret not in combined_logs

        # Bounded attempts even when pool has 5 eligible proxies.
        pm.reset_rotation_state()
        big_pool = ",".join(f"GB=http://gb{i}.example:8080" for i in range(1, 6))
        cfg_big = config.Settings(
            db_path=str(tmp_path / "failover_bound.db"),
            proxy_pool=big_pool,
            target_country="GB",
            log_path="",
        )
        big_seen: list[str] = []

        def always_net_err(url: str, *, proxy: dict[str, str] | None = None, **kw: Any) -> str:
            assert proxy is not None
            big_seen.append(proxy["https"])
            raise polite_fetcher.FetchNetworkError("timeout", url=url, attempts=1)

        bound_summary = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_big,
            max_proxy_attempts=3,
            fetch_fn=always_net_err,
        )
        assert bound_summary["status"] == "failed"
        assert len(big_seen) == 3

        # Do NOT switch proxies on HTTP 403, HTTP 429, or RobotsDisallowedError.
        for err_factory in (
            lambda u: polite_fetcher.FetchHTTPError("403", url=u, status_code=403, label="Forbidden", attempts=1),
            lambda u: polite_fetcher.FetchHTTPError("429", url=u, status_code=429, label="Too Many Requests", attempts=1),
            lambda u: polite_fetcher.RobotsDisallowedError("blocked", url=u, attempts=0),
        ):
            pm.reset_rotation_state()
            attempts: list[str] = []

            def fail_no_switch(url: str, *, proxy: dict[str, str] | None = None, **kw: Any) -> str:
                assert proxy is not None
                attempts.append(proxy["https"])
                raise err_factory(url)

            no_switch = pipeline.run_pipeline(
                [BASE_CAT_URL],
                settings=cfg,
                fetch_fn=fail_no_switch,
            )
            assert no_switch["status"] == "failed"
            assert len(attempts) == 1
            assert no_switch["jobs"][0]["proxy_attempts"] == 1

        # Network error switches to p2, then 403 stops without trying p3.
        pm.reset_rotation_state()
        mixed_seen: list[str] = []

        def net_then_403(url: str, *, proxy: dict[str, str] | None = None, **kw: Any) -> str:
            assert proxy is not None
            mixed_seen.append(proxy["https"])
            if len(mixed_seen) == 1:
                raise polite_fetcher.FetchNetworkError("reset", url=url, attempts=1)
            raise polite_fetcher.FetchHTTPError("403", url=url, status_code=403, label="Forbidden", attempts=1)

        mixed_summary = pipeline.run_pipeline([BASE_CAT_URL], settings=cfg, fetch_fn=net_then_403)
        assert mixed_summary["status"] == "failed"
        assert len(mixed_seen) == 2

    def test_pagination_same_origin_max_pages_cycle_and_atomic_save(
        self,
        tmp_path: Path,
    ) -> None:
        p1 = "https://books.toscrape.com/catalogue/category/books/fiction_10/index.html"
        p2 = "https://books.toscrape.com/catalogue/category/books/fiction_10/page-2.html"
        p3 = "https://books.toscrape.com/catalogue/category/books/fiction_10/page-3.html"

        def page_html(title: str, slug: str, price: str, next_href: str | None) -> str:
            pager = (
                f'<ul class="pager"><li class="next"><a href="{next_href}">next</a></li></ul>'
                if next_href
                else ""
            )
            return f"""
            <html><body>
              <article class="product_pod">
                <p class="star-rating Four"></p>
                <h3><a href="../../../{slug}/index.html" title="{title}">{title}</a></h3>
                <p class="price_color">{price}</p>
              </article>
              {pager}
            </body></html>
            """

        pages = {
            p1: page_html("Book One", "book-1", "£10.00", "page-2.html"),
            p2: page_html("Book Two", "book-2", "£11.00", "page-3.html"),
            p3: page_html("Book Three", "book-3", "£12.00", None),
        }

        # Follows all 3 pages and saves them together.
        db_all = tmp_path / "pages_all.db"
        cfg_all = config.Settings(db_path=str(db_all), target_country="GB", log_path="")
        summary_all = pipeline.run_pipeline(
            [{"url": p1, "category": "Fiction"}],
            settings=cfg_all,
            fetch_fn=lambda url, **kw: pages[url],
        )
        assert summary_all["status"] == "completed"
        assert summary_all["jobs"][0]["pages_fetched"] == 3
        assert summary_all["saved_snapshots"] == 3

        # Respects max_pages=2.
        db_cap = tmp_path / "pages_cap.db"
        cfg_cap = config.Settings(db_path=str(db_cap), target_country="GB", log_path="")
        summary_cap = pipeline.run_pipeline(
            [{"url": p1, "category": "Fiction"}],
            settings=cfg_cap,
            max_pages=2,
            fetch_fn=lambda url, **kw: pages[url],
        )
        assert summary_cap["status"] == "completed"
        assert summary_cap["jobs"][0]["pages_fetched"] == 2
        assert summary_cap["saved_snapshots"] == 2

        # Cross-origin next link is ignored.
        db_xo = tmp_path / "pages_xo.db"
        cfg_xo = config.Settings(db_path=str(db_xo), target_country="GB", log_path="")
        seen_xo: list[str] = []

        def fetch_xo(url: str, **kw: Any) -> str:
            seen_xo.append(url)
            return page_html("Book One", "book-1", "£10.00", "https://evil.example/page-2.html")

        summary_xo = pipeline.run_pipeline([p1], settings=cfg_xo, fetch_fn=fetch_xo)
        assert seen_xo == [p1]
        assert summary_xo["jobs"][0]["pages_fetched"] == 1
        assert summary_xo["saved_snapshots"] == 1

        # Cycle (page-2 -> index.html) stops cleanly without looping.
        db_cyc = tmp_path / "pages_cycle.db"
        cfg_cyc = config.Settings(db_path=str(db_cyc), target_country="GB", log_path="")
        cycle_pages = {
            p1: page_html("Book One", "book-1", "£10.00", "page-2.html"),
            p2: page_html("Book Two", "book-2", "£11.00", "index.html"),
        }
        summary_cyc = pipeline.run_pipeline(
            [p1],
            settings=cfg_cyc,
            max_pages=5,
            fetch_fn=lambda url, **kw: cycle_pages[url],
        )
        assert summary_cyc["jobs"][0]["pages_fetched"] == 2
        assert summary_cyc["saved_snapshots"] == 2

        # Failure on page 2 fails the entire job and saves 0 snapshots from page 1.
        db_fail = tmp_path / "pages_fail.db"
        cfg_fail = config.Settings(db_path=str(db_fail), target_country="GB", log_path="")

        def fetch_fail_p2(url: str, **kw: Any) -> str:
            if url == p2:
                raise polite_fetcher.FetchNetworkError("connection lost", url=url, attempts=1)
            return pages[url]

        summary_fail = pipeline.run_pipeline([p1], settings=cfg_fail, fetch_fn=fetch_fail_p2)
        assert summary_fail["status"] == "failed"
        assert summary_fail["saved_snapshots"] == 0
        conn = db.get_connection(db_fail)
        try:
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0
        finally:
            conn.close()

    def test_interrupted_run_marks_scrape_run_failed(self, tmp_path: Path) -> None:
        db_file = tmp_path / "interrupted.db"
        cfg = config.Settings(db_path=str(db_file), target_country="GB", log_path="")
        url_ok = "https://books.toscrape.com/catalogue/category/books/ok_1/index.html"
        url_boom = "https://books.toscrape.com/catalogue/category/books/boom_2/index.html"

        def interrupt_on_second(url: str, **kw: Any) -> str:
            if url == url_boom:
                raise KeyboardInterrupt("ctrl-c via http://alice:secret@proxy:8080")
            return _make_books_html("£14.00", "£16.00")

        with pytest.raises(KeyboardInterrupt):
            pipeline.run_pipeline(
                [url_ok, url_boom],
                settings=cfg,
                notes="batch-1",
                fetch_fn=interrupt_on_second,
            )

        conn = db.get_connection(db_file)
        try:
            run = conn.execute("SELECT * FROM scrape_runs").fetchone()
            assert run["status"] == "failed"
            assert run["finished_at"] is not None
            assert "KeyboardInterrupt" in run["notes"]
            assert "alice" not in run["notes"]
            assert "secret" not in run["notes"]
            assert "http://***@proxy:8080" in run["notes"]
            assert "succeeded=1" in run["notes"]
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 2
        finally:
            conn.close()

    def test_interrupted_mid_save_rolls_back_active_savepoint(self, tmp_path: Path) -> None:
        db_file = tmp_path / "interrupted_save.db"
        cfg = config.Settings(db_path=str(db_file), target_country="GB", log_path="")

        def interrupt_during_save(
            conn: Any,
            record: Any,
            **kw: Any,
        ) -> int:
            if "full-moon" in str(record.get("url", "")):
                raise KeyboardInterrupt("stopped mid-write")
            return db.save_product_snapshot(conn, record, **kw)

        original_save = pipeline.save_product_snapshot
        try:
            pipeline.save_product_snapshot = interrupt_during_save  # type: ignore[assignment]
            with pytest.raises(KeyboardInterrupt):
                pipeline.run_pipeline(
                    [BASE_CAT_URL],
                    settings=cfg,
                    fetch_fn=lambda url, **kw: _make_books_html("£14.00", "£16.00"),
                )
        finally:
            pipeline.save_product_snapshot = original_save

        conn = db.get_connection(db_file)
        try:
            run = conn.execute("SELECT * FROM scrape_runs").fetchone()
            assert run["status"] == "failed"
            assert run["finished_at"] is not None
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0
        finally:
            conn.close()

    def test_records_route_direct_and_proxy_on_snapshots(self, tmp_path: Path) -> None:
        db_file = tmp_path / "route.db"
        cfg_direct = config.Settings(db_path=str(db_file), target_country="GB", log_path="")
        direct_summary = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_direct,
            captured_at="2026-01-01T10:00:00Z",
            fetch_fn=lambda url, **kw: _make_books_html("£12.00"),
        )
        assert direct_summary["jobs"][0]["route"] == "direct"

        cfg_proxy = config.Settings(
            db_path=str(db_file),
            proxy_url="http://u:p@proxy.example:8080",
            target_country="US",
            log_path="",
        )
        proxy_summary = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_proxy,
            captured_at="2026-01-02T10:00:00Z",
            fetch_fn=lambda url, **kw: _make_books_html("£12.00"),
        )
        assert proxy_summary["jobs"][0]["route"] == "proxy"

        conn = db.get_connection(db_file)
        try:
            routes = [
                (row["run_id"], row["country"], row["route"])
                for row in db.get_price_history(conn)
            ]
            assert routes == [
                (direct_summary["run_id"], "GB", "direct"),
                (direct_summary["run_id"], "GB", "direct"),
                (proxy_summary["run_id"], "US", "proxy"),
                (proxy_summary["run_id"], "US", "proxy"),
            ]
        finally:
            conn.close()

    def test_zero_parsed_or_saved_records_fails_job(self, tmp_path: Path) -> None:
        db_parsed = tmp_path / "zero_parsed.db"
        cfg_parsed = config.Settings(db_path=str(db_parsed), target_country="GB", log_path="")
        summary_parsed = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_parsed,
            fetch_fn=lambda url, **kw: "<html><body><p>Nothing here</p></body></html>",
        )
        assert summary_parsed["status"] == "failed"
        assert summary_parsed["succeeded_jobs"] == 0
        assert summary_parsed["failed_jobs"] == 1
        assert summary_parsed["jobs"][0]["status"] == "failed"
        assert "Parsed 0 records" in summary_parsed["jobs"][0]["error"]

        db_saved = tmp_path / "zero_saved.db"
        cfg_saved = config.Settings(db_path=str(db_saved), target_country="GB", log_path="")
        summary_saved = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg_saved,
            fetch_fn=lambda url, **kw: "<html></html>",
            parse_fn=lambda html, base: [
                {"title": "No URL", "price": "£10.00", "rating": "Three", "url": None}
            ],
        )
        assert summary_saved["status"] == "failed"
        assert summary_saved["jobs"][0]["status"] == "failed"
        assert summary_saved["jobs"][0]["raw_records"] == 1
        assert summary_saved["jobs"][0]["saved_snapshots"] == 0
        assert "Saved 0 snapshots" in summary_saved["jobs"][0]["error"]

        conn = db.get_connection(db_saved)
        try:
            run = conn.execute("SELECT status FROM scrape_runs").fetchone()
            assert run["status"] == "failed"
            assert conn.execute("SELECT COUNT(*) FROM price_snapshots").fetchone()[0] == 0
        finally:
            conn.close()

    def test_dry_run_makes_no_calls_and_creates_no_db(self, tmp_path: Path) -> None:
        db_file = tmp_path / "never_created.db"
        cfg = config.Settings(
            db_path=str(db_file),
            proxy_url="http://bob:pw@proxy.example:8080",
            target_country="US",
            log_path="",
        )
        called = False

        def fail_if_called(*args: Any, **kwargs: Any) -> str:
            nonlocal called
            called = True
            raise AssertionError("fetch_fn must not be called in dry_run")

        summary = pipeline.run_pipeline(
            [BASE_CAT_URL],
            settings=cfg,
            dry_run=True,
            fetch_fn=fail_if_called,
        )

        assert not called
        assert not db_file.exists()
        assert summary["status"] == "dry_run"
        assert summary["run_id"] is None
        assert summary["jobs"][0]["proxy"] == {
            "http": "http://***@proxy.example:8080",
            "https": "http://***@proxy.example:8080",
        }
        assert "bob" not in json.dumps(summary)
        assert "pw@" not in json.dumps(summary)

    def test_session_lifecycle(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        class FakeSession:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        # Caller-supplied session must NOT be closed.
        caller_session = FakeSession()
        cfg = config.Settings(db_path=str(tmp_path / "sess1.db"), target_country="GB", log_path="")
        seen_sessions: list[Any] = []

        def fake_fetch_page(url: str, *, session: Any = None, **kw: Any) -> str:
            seen_sessions.append(session)
            return _make_books_html("£10.00")

        monkeypatch.setattr(pipeline, "fetch_page", fake_fetch_page)
        pipeline.run_pipeline([BASE_CAT_URL], settings=cfg, session=caller_session)  # type: ignore[arg-type]
        assert seen_sessions == [caller_session]
        assert not caller_session.closed

        # Pipeline-created session MUST be closed automatically.
        created: list[FakeSession] = []

        def fake_session_factory() -> FakeSession:
            sess = FakeSession()
            created.append(sess)
            return sess

        monkeypatch.setattr(pipeline.requests, "Session", fake_session_factory)
        cfg2 = config.Settings(db_path=str(tmp_path / "sess2.db"), target_country="GB", log_path="")
        pipeline.run_pipeline([BASE_CAT_URL], settings=cfg2)
        assert len(created) == 1
        assert created[0].closed


class TestPipelineCLI:
    def test_dry_run_and_log_file_none(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        db_file = tmp_path / "cli_dry.db"
        env_file = tmp_path / "missing.env"
        exit_code = pipeline.main(
            [
                "--dry-run",
                "--country",
                "GB",
                "--env-file",
                str(env_file),
                "--db-path",
                str(db_file),
                "--log-file",
                "none",
            ]
        )

        captured = capsys.readouterr()
        assert exit_code == 0
        payload = json.loads(captured.out)
        assert payload["status"] == "dry_run"
        assert payload["target_country"] == "GB"
        assert not db_file.exists()
        assert not any(
            isinstance(h, logging.FileHandler) for h in polite_fetcher.logger.handlers
        )

    def test_targets_file_utf8_sig_bom(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        targets_file = tmp_path / "targets.json"
        targets_file.write_text(
            json.dumps(
                [
                    {"url": BASE_CAT_URL, "country": "GB", "category": "Travel"},
                    "https://books.toscrape.com/catalogue/category/books/mystery_3/index.html",
                ]
            ),
            encoding="utf-8-sig",
        )
        exit_code = pipeline.main(
            [
                "--dry-run",
                "--targets-file",
                str(targets_file),
                "--country",
                "US",
                "--env-file",
                str(tmp_path / "missing.env"),
                "--log-file",
                "none",
            ]
        )
        captured = capsys.readouterr()
        assert exit_code == 0
        payload = json.loads(captured.out)
        assert payload["planned_jobs"] == 2
        assert payload["jobs"][0]["country"] == "GB"
        assert payload["jobs"][0]["category"] == "Travel"
        assert payload["jobs"][1]["country"] == "US"

    def test_partial_failure_exits_1_with_json_on_stdout(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        def fake_fetch_page(url: str, **kw: Any) -> str:
            if "bad_1" in url:
                raise RuntimeError("boom via http://u:p@host:8080")
            return _make_books_html("£11.00")

        monkeypatch.setattr(pipeline, "fetch_page", fake_fetch_page)
        exit_code = pipeline.main(
            [
                "--url",
                "https://books.toscrape.com/bad_1",
                "--url",
                BASE_CAT_URL,
                "--country",
                "GB",
                "--env-file",
                str(tmp_path / "missing.env"),
                "--db-path",
                str(tmp_path / "partial_cli.db"),
                "--log-file",
                "none",
            ]
        )
        captured = capsys.readouterr()
        assert exit_code == 1
        payload = json.loads(captured.out)
        assert payload["status"] == "partial"
        assert "u:p@" not in captured.out
        assert "http://***@host:8080" in captured.out

    def test_invalid_country_missing_and_non_list_targets_file_exit_2(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        env_file = str(tmp_path / "missing.env")

        code1 = pipeline.main(["--dry-run", "--country", "USA", "--env-file", env_file, "--log-file", "none"])
        out1 = capsys.readouterr()
        assert code1 == 2
        assert out1.out == ""
        assert "Traceback" not in out1.err

        code2 = pipeline.main(
            ["--dry-run", "--targets-file", str(tmp_path / "nope.json"), "--env-file", env_file, "--log-file", "none"]
        )
        out2 = capsys.readouterr()
        assert code2 == 2
        assert out2.out == ""
        assert "Traceback" not in out2.err

        bad_targets = tmp_path / "bad.json"
        bad_targets.write_text('{"url": "https://books.toscrape.com/"}', encoding="utf-8")
        code3 = pipeline.main(
            ["--dry-run", "--targets-file", str(bad_targets), "--env-file", env_file, "--log-file", "none"]
        )
        out3 = capsys.readouterr()
        assert code3 == 2
        assert out3.out == ""
        assert "Traceback" not in out3.err

        code4 = pipeline.main(
            ["--dry-run", "--max-pages", "0", "--env-file", env_file, "--log-file", "none"]
        )
        out4 = capsys.readouterr()
        assert code4 == 2
        assert out4.out == ""
        assert "Traceback" not in out4.err


    def test_module_cli_logs_pipeline_error_to_file(self, tmp_path: Path) -> None:
        db_file = tmp_path / "log_err.db"
        log_file = tmp_path / "pipeline.log"
        env_file = tmp_path / "missing.env"
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pipeline",
                "--url",
                BASE_CAT_URL,
                "--country",
                "JP",
                "--proxy-pool",
                "US=http://127.0.0.1:9",
                "--strict-country",
                "--env-file",
                str(env_file),
                "--db-path",
                str(db_file),
                "--log-file",
                str(log_file),
            ],
            cwd=str(config.REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert log_file.is_file()
        log_text = log_file.read_text(encoding="utf-8")
        assert "| ERROR | pipeline | Job failed for" in log_text
        assert "No proxy available for country JP" in log_text


def test_import_has_no_side_effects(tmp_path: Path) -> None:
    repo_root = str(config.REPO_ROOT)
    temp_db = tmp_path / "should_not_exist.db"
    temp_log = tmp_path / "should_not_exist.log"
    default_db = config.REPO_ROOT / "data" / "not_alone.db"
    default_log = config.REPO_ROOT / "logs" / "pipeline.log"

    def _sig(path: Path) -> tuple[bool, int, int]:
        if not path.exists():
            return (False, 0, 0)
        st = path.stat()
        return (True, int(st.st_mtime_ns), int(st.st_size))

    before_db = _sig(default_db)
    before_log = _sig(default_log)
    script = (
        "import logging, os, sys; "
        f"os.environ['DB_PATH'] = {str(temp_db)!r}; "
        f"os.environ['LOG_PATH'] = {str(temp_log)!r}; "
        f"sys.path.insert(0, {repo_root!r}); "
        "import config, pipeline; "
        "from fetcher import fetcher; "
        "assert len(logging.getLogger().handlers) == 0; "
        "assert len(fetcher.logger.handlers) == 0; "
        "assert len(logging.getLogger('pipeline').handlers) == 0"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}"
    assert not temp_db.exists()
    assert not temp_log.exists()
    assert _sig(default_db) == before_db
    assert _sig(default_log) == before_log
