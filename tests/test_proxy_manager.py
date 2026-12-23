"""Offline unit tests for fetcher.proxy_manager."""

from __future__ import annotations

import importlib.util
import json
import pytest

from fetcher import proxy_manager as pm


@pytest.fixture(autouse=True)
def _reset_rotation() -> None:
    pm.reset_rotation_state()
    yield
    pm.reset_rotation_state()


class TestBuildProxyDict:
    @pytest.mark.parametrize("raw_url", [None, "", "   "])
    def test_empty_returns_none(self, raw_url: str | None) -> None:
        assert pm.build_proxy_dict(raw_url) is None

    def test_http_proxy_sets_both_schemes(self) -> None:
        result = pm.build_proxy_dict("http://proxy.example:8080")
        assert result == {
            "http": "http://proxy.example:8080",
            "https": "http://proxy.example:8080",
        }

    @pytest.mark.parametrize(
        "url",
        [
            "https://proxy.example:8443",
            "socks5://proxy.example:1080",
            "socks5h://proxy.example:1080",
            "http://[::1]:8080",
        ],
    )
    def test_supported_schemes_and_ipv6(self, url: str) -> None:
        result = pm.build_proxy_dict(url)
        assert result == {"http": url, "https": url}

    def test_percent_encodes_explicit_credentials(self) -> None:
        result = pm.build_proxy_dict(
            "http://proxy.example:8080",
            proxy_user="user@org",
            proxy_pass="p@ss:w/rd#1%20",
        )
        expected = "http://user%40org:p%40ss%3Aw%2Frd%231%2520@proxy.example:8080"
        assert result == {"http": expected, "https": expected}

    def test_user_without_password(self) -> None:
        result = pm.build_proxy_dict("http://proxy.example:8080", proxy_user="alice")
        assert result == {
            "http": "http://alice@proxy.example:8080",
            "https": "http://alice@proxy.example:8080",
        }

    def test_password_without_user_raises(self) -> None:
        with pytest.raises(ValueError, match="proxy_pass requires proxy_user"):
            pm.build_proxy_dict("http://proxy.example:8080", proxy_pass="secret")
        with pytest.raises(ValueError, match="proxy_pass requires proxy_user"):
            pm.build_proxy_dict("http://embedded@proxy.example:8080", proxy_pass="secret")

    def test_embedded_credentials_preserved_verbatim_without_double_encoding(self) -> None:
        url = "http://user%40org:p%40ss@proxy.example:8080"
        assert pm.build_proxy_dict(url) == {"http": url, "https": url}

    def test_explicit_user_overrides_embedded_credentials(self) -> None:
        result = pm.build_proxy_dict(
            "http://old:oldpass@proxy.example:8080",
            proxy_user="newuser",
            proxy_pass="newpass",
        )
        expected = "http://newuser:newpass@proxy.example:8080"
        assert result == {"http": expected, "https": expected}

    def test_country_placeholders_in_user_embedded_url_path_and_query(self) -> None:
        res_user = pm.build_proxy_dict(
            "http://proxy.example:8080",
            proxy_user="acct-{country}-{COUNTRY}",
            proxy_pass="pw:1",
            target_country="us",
        )
        assert res_user == {
            "http": "http://acct-us-US:pw%3A1@proxy.example:8080",
            "https": "http://acct-us-US:pw%3A1@proxy.example:8080",
        }

        res_embedded = pm.build_proxy_dict(
            "http://user-{country}:p%40ss@proxy.example:8080/gate/{COUNTRY}?cc={country}",
            target_country="gb",
        )
        expected = "http://user-gb:p%40ss@proxy.example:8080/gate/GB?cc=gb"
        assert res_embedded == {"http": expected, "https": expected}

        res_embedded_pass = pm.build_proxy_dict(
            "http://user:pw-{COUNTRY}@proxy.example:8080",
            target_country="de",
        )
        expected_pass = "http://user:pw-DE@proxy.example:8080"
        assert res_embedded_pass == {"http": expected_pass, "https": expected_pass}

        res_encoded_placeholder = pm.build_proxy_dict(
            "http://user-%7Bcountry%7D:p%40ss@proxy.example:8080",
            target_country="fr",
        )
        expected_enc = "http://user-fr:p%40ss@proxy.example:8080"
        assert res_encoded_placeholder == {"http": expected_enc, "https": expected_enc}

    def test_placeholder_without_country_raises(self) -> None:
        with pytest.raises(ValueError, match="target_country is empty"):
            pm.build_proxy_dict("http://proxy.example:8080", proxy_user="u-{country}")
        with pytest.raises(ValueError, match="target_country is empty"):
            pm.build_proxy_dict("http://u-{COUNTRY}:pw@proxy.example:8080")
        with pytest.raises(ValueError, match="target_country is empty"):
            pm.build_proxy_dict("http://proxy.example:8080?cc={country}")

    def test_target_country_without_placeholder_does_not_invent_suffix(self) -> None:
        result = pm.build_proxy_dict(
            "http://proxy.example:8080",
            proxy_user="plainuser",
            proxy_pass="plainpass",
            target_country="JP",
        )
        expected = "http://plainuser:plainpass@proxy.example:8080"
        assert result == {"http": expected, "https": expected}

    def test_fragment_is_dropped(self) -> None:
        result = pm.build_proxy_dict("http://proxy.example:8080/path#frag")
        assert result == {
            "http": "http://proxy.example:8080/path",
            "https": "http://proxy.example:8080/path",
        }

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"proxy_url": "ftp://proxy.example:21"},
            {"proxy_url": "http://:8080"},
            {"proxy_url": "http://proxy.example:99999"},
            {"proxy_url": "http://proxy.example:abc"},
            {"proxy_url": "http://proxy .example:8080"},
            {"proxy_url": "http://proxy.example:8080", "target_country": "USA"},
            {"proxy_url": "http://proxy.example:8080", "target_country": "1A"},
            {"proxy_url": 123},
        ],
    )
    def test_invalid_inputs_raise_value_error(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ValueError):
            pm.build_proxy_dict(**kwargs)  # type: ignore[arg-type]


class TestRedactionAndSocks:
    def test_redact_proxy_url_masks_credentials_and_preserves_ipv6(self) -> None:
        assert (
            pm.redact_proxy_url("http://alice:secret@proxy.example:8080/p?q=1")
            == "http://***@proxy.example:8080/p?q=1"
        )
        assert (
            pm.redact_proxy_url("http://alice:secret@[::1]:8080")
            == "http://***@[::1]:8080"
        )
        assert pm.redact_proxy_url("http://proxy.example:8080") == "http://proxy.example:8080"
        assert pm.redact_proxy_url("http://alice:secret@bad:99999") == "http://***@bad:99999"
        assert pm.redact_proxy_url("http://bad:99999") == "<invalid-proxy-url>"
        assert pm.redact_proxy_url(None) == "<invalid-proxy-url>"  # type: ignore[arg-type]

    def test_redact_proxy_dict_copies_without_mutating(self) -> None:
        assert pm.redact_proxy_dict(None) is None
        original = {
            "http": "http://u:pw@proxy.example:8080",
            "https": "http://u:pw@proxy.example:8080",
        }
        redacted = pm.redact_proxy_dict(original)
        assert redacted == {
            "http": "http://***@proxy.example:8080",
            "https": "http://***@proxy.example:8080",
        }
        assert original["http"] == "http://u:pw@proxy.example:8080"

    def test_check_socks_dependency_allows_none_and_http(self) -> None:
        pm.check_socks_dependency(None)
        pm.check_socks_dependency({"http": "http://proxy:8080", "https": "http://proxy:8080"})

    @pytest.mark.parametrize("scheme", ["socks5", "socks5h"])
    def test_check_socks_dependency_raises_when_pysocks_missing(
        self, monkeypatch: pytest.MonkeyPatch, scheme: str
    ) -> None:
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
        proxy = {
            "http": f"{scheme}://proxy.example:1080",
            "https": f"{scheme}://proxy.example:1080",
        }
        with pytest.raises(RuntimeError, match=r"requests\[socks\]"):
            pm.check_socks_dependency(proxy)


class TestPoolAndRotation:
    def test_load_proxy_pool_parses_mixed_delimiters_and_comments(self) -> None:
        raw = """
        # Comment line
        US=http://us1.example:8080, GB=http://gb1.example:8080

        # Another comment
        http://global.example:8080?cc={country}
        """
        entries = pm.load_proxy_pool(raw)
        assert entries == [
            pm.ProxyEntry(url="http://us1.example:8080", country="US"),
            pm.ProxyEntry(url="http://gb1.example:8080", country="GB"),
            pm.ProxyEntry(url="http://global.example:8080?cc={country}", country=None),
        ]

    @pytest.mark.parametrize("bad", ["", "   ", "ZZZ=http://proxy:8080", {}, "US=", "ftp://p:21"])
    def test_parse_proxy_entry_rejects_malformed(self, bad: object) -> None:
        with pytest.raises(ValueError):
            pm.parse_proxy_entry(bad)  # type: ignore[arg-type]

    def test_round_robin_wraps_and_does_not_mutate_input(self) -> None:
        pool = [
            "http://p1.example:8080",
            "http://p2.example:8080",
            "http://p3.example:8080",
        ]
        snapshot = list(pool)
        picked = [pm.get_next_proxy(pool)["http"] for _ in range(5)]  # type: ignore[index]
        assert picked == [
            "http://p1.example:8080",
            "http://p2.example:8080",
            "http://p3.example:8080",
            "http://p1.example:8080",
            "http://p2.example:8080",
        ]
        assert pool == snapshot

    def test_independent_counters_per_country(self) -> None:
        pool = [
            "US=http://us1.example:8080",
            "US=http://us2.example:8080",
            "GB=http://gb1.example:8080",
            "GB=http://gb2.example:8080",
        ]
        assert pm.get_next_proxy(pool, "US")["http"] == "http://us1.example:8080"  # type: ignore[index]
        assert pm.get_next_proxy(pool, "GB")["http"] == "http://gb1.example:8080"  # type: ignore[index]
        assert pm.get_next_proxy(pool, "GB")["http"] == "http://gb2.example:8080"  # type: ignore[index]
        assert pm.get_next_proxy(pool, "US")["http"] == "http://us2.example:8080"  # type: ignore[index]

    def test_exact_country_preferred_over_global_and_fallback_behavior(self) -> None:
        pool = [
            "http://global-{country}:pw@gw.example:8080",
            "US=http://us1.example:8080",
        ]
        assert pm.get_next_proxy(pool, "US")["http"] == "http://us1.example:8080"  # type: ignore[index]
        fallback = pm.get_next_proxy(pool, "JP", allow_global_fallback=True)
        assert fallback == {
            "http": "http://global-jp:pw@gw.example:8080",
            "https": "http://global-jp:pw@gw.example:8080",
        }
        assert pm.get_next_proxy(pool, "JP", allow_global_fallback=False) is None

    def test_count_eligible_proxies_matches_selection_rules(self) -> None:
        pool = [
            "GB=http://gb1.example:8080",
            "GB=http://gb2.example:8080",
            "US=http://us1.example:8080",
            "http://global.example:8080",
        ]
        assert pm.count_eligible_proxies(pool, "GB") == 2
        assert pm.count_eligible_proxies(pool, "JP", allow_global_fallback=True) == 1
        assert pm.count_eligible_proxies(pool, "JP", allow_global_fallback=False) == 0
        assert pm.count_eligible_proxies(pool, "") == 4
        assert pm.count_eligible_proxies([], "GB") == 0

    def test_never_falls_back_to_different_country(self) -> None:
        pool = ["US=http://us1.example:8080", "GB=http://gb1.example:8080"]
        assert pm.get_next_proxy(pool, "JP", allow_global_fallback=True) is None

    def test_prebuilt_proxy_dicts_and_empty_pool(self) -> None:
        assert pm.get_next_proxy(None) is None
        assert pm.get_next_proxy([]) is None
        prebuilt = {
            "http": "http://prebuilt.example:8080",
            "https": "http://prebuilt.example:8080",
        }
        assert pm.get_next_proxy([prebuilt], "DE") == prebuilt

    def test_rotation_index_keys_contain_no_plaintext_credentials(self) -> None:
        pool = [
            pm.ProxyEntry(
                url="http://proxy.example:8080",
                country="US",
                user="supersecretuser",
                password="supersecretpassword",
            )
        ]
        pm.get_next_proxy(pool, "US")
        key_text = repr(list(pm._ROTATION_INDEX.keys()))
        assert "supersecretuser" not in key_text
        assert "supersecretpassword" not in key_text
        assert "proxy.example" not in key_text


class TestVerifyProxyIp:
    @pytest.mark.parametrize(
        ("body", "expected_ip"),
        [
            ('{"origin": "203.0.113.10"}', "203.0.113.10"),
            ('{"ip": "203.0.113.20"}', "203.0.113.20"),
        ],
    )
    def test_parses_origin_and_ip_and_redacts_proxy(
        self, body: str, expected_ip: str
    ) -> None:
        proxy = {
            "http": "http://alice:topsecret@proxy.example:8080",
            "https": "http://alice:topsecret@proxy.example:8080",
        }
        calls: list[dict[str, object]] = []

        def fake_fetcher(url: str, **kwargs: object) -> str:
            calls.append({"url": url, **kwargs})
            return body

        result = pm.verify_proxy_ip(proxy, fetcher_fn=fake_fetcher)
        assert result == {
            "echo_url": pm.DEFAULT_ECHO_URL,
            "proxy": {
                "http": "http://***@proxy.example:8080",
                "https": "http://***@proxy.example:8080",
            },
            "ip": expected_ip,
        }
        assert len(calls) == 1
        assert calls[0]["proxy"] == proxy

    @pytest.mark.parametrize("bad_body", ["not json", "[]", "{}", '{"origin": "   "}'])
    def test_raises_on_invalid_json_or_missing_ip(self, bad_body: str) -> None:
        with pytest.raises(ValueError):
            pm.verify_proxy_ip(fetcher_fn=lambda url, **kw: bad_body)


class TestCLI:
    def test_build_uses_env_vars_and_redacts_secret(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("PROXY_URL", "http://proxy.example:8080")
        monkeypatch.setenv("PROXY_USER", "user-{country}")
        monkeypatch.setenv("PROXY_PASS", "TopSecret:99")
        monkeypatch.setenv("TARGET_COUNTRY", "us")

        code = pm.main(["build"])
        captured = capsys.readouterr()
        assert code == 0
        payload = json.loads(captured.out)
        assert payload == {
            "proxy": {
                "http": "http://***@proxy.example:8080",
                "https": "http://***@proxy.example:8080",
            },
            "country": "US",
        }
        assert "TopSecret" not in captured.out + captured.err
        assert "Proxy configured" in captured.err

    def test_build_direct_connection_when_env_empty(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        for var in ("PROXY_URL", "PROXY_USER", "PROXY_PASS", "TARGET_COUNTRY"):
            monkeypatch.delenv(var, raising=False)
        code = pm.main(["build"])
        captured = capsys.readouterr()
        assert code == 0
        assert json.loads(captured.out) == {"proxy": None, "country": None}
        assert "Direct connection" in captured.err

    def test_rotate_outputs_redacted_round_robin_and_strict_exit_3(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        pool = "US=http://u:pw@us1.example:8080,US=http://u:pw@us2.example:8080,GB=http://gb1.example:8080"
        code = pm.main(["rotate", "--pool", pool, "--country", "US", "--count", "3"])
        captured = capsys.readouterr()
        assert code == 0
        items = json.loads(captured.out)
        assert [item["http"] for item in items] == [
            "http://***@us1.example:8080",
            "http://***@us2.example:8080",
            "http://***@us1.example:8080",
        ]
        assert "pw" not in captured.out + captured.err

        code_missing = pm.main(
            ["rotate", "--pool", pool, "--country", "JP", "--strict-country"]
        )
        captured_missing = capsys.readouterr()
        assert code_missing == 3
        assert captured_missing.out == ""
        assert "No matching proxy" in captured_missing.err
        assert "Traceback" not in captured_missing.err

    def test_check_ip_success_fetch_error_and_missing_socks(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(
            pm,
            "verify_proxy_ip",
            lambda proxy, **kw: {
                "echo_url": kw["echo_url"],
                "proxy": pm.redact_proxy_dict(proxy),
                "ip": "203.0.113.55",
            },
        )
        code = pm.main(["check-ip", "--proxy-url", "http://u:pw@proxy.example:8080"])
        captured = capsys.readouterr()
        assert code == 0
        assert json.loads(captured.out)["ip"] == "203.0.113.55"
        assert "pw" not in captured.out

        def fail_fetch(proxy: object, **kw: object) -> dict[str, object]:
            raise RuntimeError("boom http://alice:supersecret@proxy.example:8080")

        monkeypatch.setattr(pm, "verify_proxy_ip", fail_fetch)
        # Ensure FetchError path returns exit 1 and scrubs credentials.
        from fetcher.fetcher import FetchError

        def fail_fetch_error(proxy: object, **kw: object) -> dict[str, object]:
            raise FetchError(
                "failed via http://alice:supersecret@proxy.example:8080",
                url="https://httpbin.org/ip",
            )

        monkeypatch.setattr(pm, "verify_proxy_ip", fail_fetch_error)
        code_err = pm.main(["check-ip"])
        captured_err = capsys.readouterr()
        assert code_err == 1
        assert captured_err.out == ""
        assert "supersecret" not in captured_err.err
        assert "***@proxy.example:8080" in captured_err.err
        assert "Traceback" not in captured_err.err

        monkeypatch.setattr(pm, "verify_proxy_ip", fail_fetch)
        code_socks = pm.main(["check-ip"])
        captured_socks = capsys.readouterr()
        assert code_socks == 3
        assert captured_socks.out == ""
        assert "supersecret" not in captured_socks.err
        assert "Traceback" not in captured_socks.err

    @pytest.mark.parametrize(
        "argv",
        [
            ["build", "--country", "USA"],
            ["rotate", "--pool", "http://p:8080", "--count", "0"],
            ["check-ip", "--timeout", "0"],
        ],
    )
    def test_invalid_cli_args_exit_2(
        self, argv: list[str], capsys: pytest.CaptureFixture[str]
    ) -> None:
        code = pm.main(argv)
        captured = capsys.readouterr()
        assert code == 2
        assert captured.out == ""
        assert "Traceback" not in captured.err
