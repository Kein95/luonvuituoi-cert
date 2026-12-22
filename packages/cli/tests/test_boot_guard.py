"""Boot fail-fast guard tests for ``build_app`` (``CERT_ENV``)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from luonvuitoi_cert_cli.server import build_app

_STRONG_SECRET = "test-secret-padded-to-at-least-32-bytes"
_BOOT_ENV_VARS = (
    "CERT_ENV",
    "VERCEL_ENV",
    "JWT_SECRET",
    "ADMIN_DEFAULT_PASSWORD",
    "CERT_DEBUG",
    "FLASK_DEBUG",
    "DEBUG",
)


@pytest.fixture(autouse=True)
def _isolate_boot_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _BOOT_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def _boot(project: Path) -> object:
    return build_app(project / "cert.config.json", project)


def test_production_refuses_all_insecure_defaults_listing_each(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CERT_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "change-me-to-a-long-random-string-32-chars-min")
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", "change-me")
    monkeypatch.setenv("FLASK_DEBUG", "1")

    with pytest.raises(RuntimeError) as excinfo:
        _boot(minimal_project)
    message = str(excinfo.value)
    assert "Refusing to boot in production mode" in message
    assert "JWT_SECRET" in message
    assert "ADMIN_DEFAULT_PASSWORD" in message
    assert "FLASK_DEBUG" in message


@pytest.mark.parametrize("alias", ["production", "prod", "enforce"])
def test_production_aliases_all_fail_fast(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, alias: str
) -> None:
    monkeypatch.setenv("CERT_ENV", alias)
    monkeypatch.setenv("JWT_SECRET", "change-me")
    with pytest.raises(RuntimeError, match="Refusing to boot in production mode"):
        _boot(minimal_project)


def test_production_lists_missing_and_short_jwt_secret(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CERT_ENV", "production")
    with pytest.raises(RuntimeError) as missing:
        _boot(minimal_project)
    assert "JWT_SECRET is not set" in str(missing.value)

    monkeypatch.setenv("JWT_SECRET", "short-secret")
    with pytest.raises(RuntimeError) as short:
        _boot(minimal_project)
    assert "JWT_SECRET is too short" in str(short.value)


def test_production_rejects_debug_true_alone(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CERT_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", _STRONG_SECRET)
    monkeypatch.setenv("DEBUG", "true")
    with pytest.raises(RuntimeError, match="debug mode is enabled via DEBUG"):
        _boot(minimal_project)


def test_production_boots_with_safe_settings(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CERT_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", _STRONG_SECRET)
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", "a-real-admin-password")
    flask_app = _boot(minimal_project)
    client = flask_app.test_client()  # type: ignore[attr-defined]
    assert client.get("/health").status_code == 200


def test_vercel_production_implies_production_mode(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VERCEL_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", "change-me")
    with pytest.raises(RuntimeError, match="Refusing to boot in production mode"):
        _boot(minimal_project)


def test_development_logs_warnings_instead_of_raising(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("CERT_ENV", "development")
    monkeypatch.setenv("JWT_SECRET", "change-me")
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", "change-me")
    monkeypatch.setenv("CERT_DEBUG", "yes")
    caplog.set_level(logging.WARNING, logger="luonvuitoi_cert_cli.server.app")

    flask_app = _boot(minimal_project)
    assert flask_app is not None  # type: ignore[truthy-function]
    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "JWT_SECRET" in messages
    assert "ADMIN_DEFAULT_PASSWORD" in messages
    assert "CERT_DEBUG" in messages


def test_unknown_cert_env_fails_closed(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CERT_ENV", "staging")
    with pytest.raises(RuntimeError, match="Invalid CERT_ENV"):
        _boot(minimal_project)


def _set_locale(project: Path, locale: str) -> Path:
    cfg_path = project / "cert.config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["project"]["locale"] = locale
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


def test_boot_refuses_latin_only_font_in_vietnamese_locale(minimal_project: Path) -> None:
    """A Latin-only font (ReportLab Vera) must refuse to boot for locale vi."""
    _set_locale(minimal_project, "vi")
    with pytest.raises(RuntimeError) as excinfo:
        _boot(minimal_project)
    message = str(excinfo.value)
    assert "Refusing to boot" in message
    assert "assets/fonts/serif.ttf" in message
    assert "lacks glyphs" in message
    assert "'Ả', 'ả', 'Ạ'" in message  # first missing Vietnamese characters


def test_dev_command_refuses_latin_only_font_in_vietnamese_locale(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from luonvuitoi_cert_cli.main import app
    from typer.testing import CliRunner

    cfg_path = _set_locale(minimal_project, "vi")
    monkeypatch.setenv("JWT_SECRET", _STRONG_SECRET)
    result = CliRunner().invoke(
        app,
        ["dev", "--config", str(cfg_path), "--root", str(minimal_project)],
    )
    assert result.exit_code == 1, result.output
    assert "assets/fonts/serif.ttf" in result.output
    assert "lacks glyphs" in result.output


def test_development_warning_never_logs_secret_values_or_lengths(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    short_value = "".join(("short", "-value-", "12345"))
    placeholder_value = "".join(("change-me", "-SUPER-", "ADMIN"))
    monkeypatch.setenv("CERT_ENV", "development")
    monkeypatch.setenv("JWT_SECRET", short_value)
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", placeholder_value)
    caplog.set_level(logging.DEBUG, logger="luonvuitoi_cert_cli.server.app")

    flask_app = _boot(minimal_project)
    assert flask_app is not None  # type: ignore[truthy-function]
    logged = caplog.text
    assert short_value not in logged
    assert placeholder_value not in logged
    assert f"{len(short_value.encode('utf-8'))} bytes" not in logged
    assert "JWT_SECRET is too short" in logged
