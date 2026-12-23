"""Offline unit tests for config.py."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import config

_CONFIG_ENV_KEYS = (
    "PROXY_URL",
    "PROXY_USER",
    "PROXY_PASS",
    "PROXY_POOL",
    "DB_PATH",
    "TARGET_COUNTRY",
    "LOG_PATH",
)


@pytest.fixture(autouse=True)
def _clear_config_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _CONFIG_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_defaults_when_env_missing_and_env_cleared(tmp_path: Path) -> None:
    missing_env = tmp_path / "does_not_exist.env"
    settings = config.load_settings(missing_env)

    assert settings.proxy_url == ""
    assert settings.proxy_user == ""
    assert settings.proxy_pass == ""
    assert settings.proxy_pool == ""
    assert settings.target_country == "GB"
    assert settings.db_path == str(config.REPO_ROOT / "data" / "not_alone.db")
    assert settings.log_path == str(config.REPO_ROOT / "logs" / "pipeline.log")


def test_env_example_documents_gb_default_and_log_path() -> None:
    env_example = (config.REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "TARGET_COUNTRY=GB" in env_example.splitlines()
    assert "LOG_PATH=logs/pipeline.log" in env_example.splitlines()


def test_loads_utf8_sig_bom_env_without_mutating_os_environ(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "PROXY_URL=http://proxy.example:8080",
                "PROXY_USER=alice",
                "PROXY_PASS=s3cr3t!",
                "PROXY_POOL=US=http://us1.example:8080,GB=http://gb1.example:8080",
                "TARGET_COUNTRY=gb",
                "DB_PATH=custom/history.db",
                "LOG_PATH=custom/run.log",
            ]
        )
        + "\n",
        encoding="utf-8-sig",
    )

    before_env = dict(os.environ)
    settings = config.load_settings(env_file)
    after_env = dict(os.environ)

    assert after_env == before_env
    assert settings.proxy_url == "http://proxy.example:8080"
    assert settings.proxy_user == "alice"
    assert settings.proxy_pass == "s3cr3t!"
    assert settings.target_country == "GB"
    assert settings.db_path == str(config.REPO_ROOT / "custom" / "history.db")
    assert settings.log_path == str(config.REPO_ROOT / "custom" / "run.log")
    assert "US=http://us1.example:8080" in settings.proxy_pool


def test_process_env_overrides_dotenv_including_explicit_empty_string(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "PROXY_URL=http://dotenv-proxy.example:8080",
                "PROXY_USER=dotenv_user",
                "PROXY_PASS=dotenv_pass",
                "TARGET_COUNTRY=GB",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PROXY_URL", "")
    monkeypatch.setenv("TARGET_COUNTRY", "de")

    settings = config.load_settings(env_file)

    assert settings.proxy_url == ""
    assert settings.proxy_user == "dotenv_user"
    assert settings.proxy_pass == "dotenv_pass"
    assert settings.target_country == "DE"


def test_relative_paths_resolve_from_repo_root_not_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DB_PATH=rel/test.db\nLOG_PATH=rel/test.log\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    settings = config.load_settings(env_file)

    assert settings.db_path == str(config.REPO_ROOT / "rel" / "test.db")
    assert settings.log_path == str(config.REPO_ROOT / "rel" / "test.log")


def test_memory_uri_and_log_path_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DB_PATH", ":memory:")
    monkeypatch.setenv("LOG_PATH", "NONE")
    settings = config.load_settings(tmp_path / "missing.env")

    assert settings.db_path == ":memory:"
    assert settings.log_path == ""

    monkeypatch.setenv("DB_PATH", "file:shared_mem?mode=memory&cache=shared")
    uri_settings = config.load_settings(tmp_path / "missing.env")
    assert uri_settings.db_path == "file:shared_mem?mode=memory&cache=shared"


def test_repr_and_to_safe_dict_redact_all_secrets() -> None:
    settings = config.Settings(
        proxy_url="http://bob:topsecret@proxy.example:8080/path",
        proxy_user="alice_secret_user",
        proxy_pass="mega_secret_pass",
        proxy_pool="US=http://u1:p1@us1.example:8080,GB=http://u2:p2@gb1.example:8080",
        db_path=":memory:",
        target_country="GB",
        log_path="",
    )

    rendered = repr(settings)
    for secret in ("bob", "topsecret", "alice_secret_user", "mega_secret_pass", "u1", "p1", "u2", "p2"):
        assert secret not in rendered

    safe = settings.to_safe_dict()
    assert safe == {
        "proxy_url": "http://***@proxy.example:8080/path",
        "proxy_user": "[REDACTED]",
        "proxy_pass": "[REDACTED]",
        "proxy_pool_count": 2,
        "db_path": ":memory:",
        "target_country": "GB",
        "log_path": "",
    }
    safe_str = str(safe)
    for secret in ("bob", "topsecret", "alice_secret_user", "mega_secret_pass", "u1", "p1", "u2", "p2"):
        assert secret not in safe_str


def test_validation_failures_raise_value_error_without_leaking_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing_env = tmp_path / "missing.env"

    monkeypatch.setenv("TARGET_COUNTRY", "USA")
    with pytest.raises(ValueError, match="TARGET_COUNTRY"):
        config.load_settings(missing_env)

    monkeypatch.delenv("TARGET_COUNTRY")
    monkeypatch.setenv("PROXY_PASS", "ultra_secret_pw")
    with pytest.raises(ValueError, match="PROXY_PASS requires PROXY_USER") as exc_info:
        config.load_settings(missing_env)
    assert "ultra_secret_pw" not in str(exc_info.value)

    monkeypatch.delenv("PROXY_PASS")
    monkeypatch.setenv("PROXY_URL", "http://alice:supersecret@proxy.example:badport")
    with pytest.raises(ValueError, match="Invalid PROXY_URL") as exc_info:
        config.load_settings(missing_env)
    assert "alice" not in str(exc_info.value)
    assert "supersecret" not in str(exc_info.value)

    monkeypatch.delenv("PROXY_URL")
    monkeypatch.setenv("PROXY_POOL", "US=ftp://carol:poolsecret@bad.example:8080")
    with pytest.raises(ValueError, match="Invalid PROXY_POOL") as exc_info:
        config.load_settings(missing_env)
    assert "carol" not in str(exc_info.value)
    assert "poolsecret" not in str(exc_info.value)


def test_country_template_placeholders_validate_with_target_country(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PROXY_URL", "http://gate.example:8080/session/{country}")
    monkeypatch.setenv("PROXY_USER", "acct-{COUNTRY}")
    monkeypatch.setenv("PROXY_PASS", "pw123")
    monkeypatch.setenv("TARGET_COUNTRY", "gb")

    settings = config.load_settings(tmp_path / "missing.env")
    assert settings.target_country == "GB"
    assert settings.proxy_user == "acct-{COUNTRY}"
    assert settings.to_safe_dict()["proxy_url"] == "http://gate.example:8080/session/{country}"
