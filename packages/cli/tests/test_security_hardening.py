"""Runtime security hardening tests for the bundled CERT Flask portal."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import luonvuitoi_cert_cli.server.app as server_app
import pytest
from flask import session
from luonvuitoi_cert.api import rate_limiter
from luonvuitoi_cert.auth import LoginError, TokenError
from luonvuitoi_cert_cli.main import app as cli_app
from luonvuitoi_cert_cli.server import build_app
from typer.testing import CliRunner

_runner = CliRunner()
_TRUST_ENV = (
    "CERT_ENV",
    "VERCEL_ENV",
    "JWT_SECRET",
    "ADMIN_DEFAULT_PASSWORD",
    "CERT_DEBUG",
    "FLASK_DEBUG",
    "DEBUG",
    "PUBLIC_BASE_URL",
    "VERCEL_PROJECT_PRODUCTION_URL",
    "VERCEL_URL",
    "TRUSTED_HOSTS",
    "FORCE_HSTS",
)
_STRONG_SECRET = "test-secret-padded-to-at-least-32-bytes"
_ADMIN_PASSWORD = "a-real-admin-password"
_APP_CAP = 2 * 1024 * 1024


@pytest.fixture(autouse=True)
def _clean_security_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _TRUST_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def portal_project(tmp_path: Path) -> Path:
    target = tmp_path / "portal"
    result = _runner.invoke(cli_app, ["init", str(target), "--slug", "security-portal", "--non-interactive"])
    assert result.exit_code == 0, result.output
    return target


def _build(project: Path):  # type: ignore[no-untyped-def]
    return build_app(project / "cert.config.json", project)


def _production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CERT_ENV", "production")
    monkeypatch.setenv("JWT_SECRET", _STRONG_SECRET)
    monkeypatch.setenv("ADMIN_DEFAULT_PASSWORD", _ADMIN_PASSWORD)


class _TagAudit(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.script_styles: list[tuple[str, str | None]] = []
        self.inline_styles: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value for name, value in attrs}
        if tag in {"script", "style"}:
            self.script_styles.append((tag, values.get("nonce")))
        if "style" in values:
            self.inline_styles.append((tag, values["style"] or ""))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def _nonce(csp: str) -> str:
    match = re.search(r"'nonce-([^']+)'", csp)
    assert match, csp
    return match.group(1)


def _expected_csp(nonce: str) -> str:
    return (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        f"style-src 'self' 'nonce-{nonce}'; "
        "img-src 'self' data:; "
        "frame-ancestors 'none'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "object-src 'none'"
    )


def _assert_security_headers(response) -> str:  # type: ignore[no-untyped-def]
    csp = response.headers.get("Content-Security-Policy", "")
    nonce = _nonce(csp)
    assert csp == _expected_csp(nonce)
    assert "unsafe-inline" not in csp
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert response.headers.get("Permissions-Policy") == "camera=(), microphone=(), geolocation=()"
    assert response.headers.get("X-Frame-Options") == "DENY"
    assert response.headers.get("Cross-Origin-Opener-Policy") == "same-origin"
    return nonce


def test_html_pages_csp_nonce_and_headers(portal_project: Path) -> None:
    app = _build(portal_project)
    client = app.test_client()
    nonces: list[str] = []
    for path in ("/", "/admin", "/certificate-checker"):
        response = client.get(path)
        assert response.status_code == 200, path
        nonce = _assert_security_headers(response)
        audit = _TagAudit()
        audit.feed(response.get_data(as_text=True))
        assert audit.script_styles, path
        assert all(tag_nonce == nonce for _, tag_nonce in audit.script_styles), audit.script_styles
        assert not audit.inline_styles, audit.inline_styles
        nonces.append(nonce)
    # Each request gets a fresh nonce, reused across that page's inline tags.
    assert len(set(nonces)) == len(nonces)

    health = client.get("/health")
    assert health.status_code == 200
    _assert_security_headers(health)
    assert app.config["MAX_CONTENT_LENGTH"] == _APP_CAP


def test_cookie_flags_production_mode(portal_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dev_app = _build(portal_project)
    assert dev_app.config["SESSION_COOKIE_SECURE"] is False
    assert dev_app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert dev_app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert dev_app.config["PERMANENT_SESSION_LIFETIME"].total_seconds() == 8 * 3600

    _production_env(monkeypatch)
    prod_app = _build(portal_project)
    assert prod_app.config["SESSION_COOKIE_SECURE"] is True
    assert prod_app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert prod_app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert prod_app.config["PERMANENT_SESSION_LIFETIME"].total_seconds() == 8 * 3600

    # CERT's admin auth uses JWTs, not Flask sessions; attach a tiny probe to
    # confirm Flask applies the configured production cookie attributes.
    prod_app.secret_key = "test-session-secret"

    @prod_app.get("/__session_probe")
    def _session_probe():  # type: ignore[no-untyped-def]
        session["probe"] = "1"
        session.permanent = True
        return "ok"

    response = prod_app.test_client().get("/__session_probe")
    assert response.status_code == 200
    cookie = response.headers.get("Set-Cookie", "")
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie
    assert "Max-Age=28800" in cookie or "Expires=" in cookie


def test_trusted_hosts_defaults_and_override(portal_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dev_app = _build(portal_project)
    assert dev_app.config["TRUSTED_HOSTS"] == ["localhost", "127.0.0.1"]
    dev_client = dev_app.test_client()
    bad = dev_client.get("/health", headers={"Host": "evil.example"})
    assert bad.status_code == 400
    assert "Content-Security-Policy" in bad.headers
    assert dev_client.get("/health", headers={"Host": "localhost:5001"}).status_code == 200

    _production_env(monkeypatch)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://certs.example")
    prod_app = _build(portal_project)
    assert prod_app.config["TRUSTED_HOSTS"] == ["localhost", "127.0.0.1", "certs.example"]
    prod_client = prod_app.test_client()
    assert prod_client.get("/health", headers={"Host": "certs.example"}).status_code == 200
    assert prod_client.get("/health", headers={"Host": "evil.example"}).status_code == 400

    monkeypatch.setenv("TRUSTED_HOSTS", "portal.example, alt.example")
    override_app = _build(portal_project)
    assert override_app.config["TRUSTED_HOSTS"] == ["portal.example", "alt.example"]
    override_client = override_app.test_client()
    assert override_client.get("/health", headers={"Host": "portal.example"}).status_code == 200
    assert override_client.get("/health", headers={"Host": "localhost"}).status_code == 400


def test_login_rate_limit_ignores_rotating_leftmost_xff(
    portal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ProxyFix(x_for=1) keys on the rightmost hop; a rotating leftmost value buys nothing."""
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "1")
    # Freeze the fixed window so the 11th attempt lands in the same counter.
    monkeypatch.setattr(rate_limiter.time, "time", lambda: 1_700_000_000.0)
    client = _build(portal_project).test_client()

    rotated = [
        client.post(
            "/api/admin/login",
            json={"email": f"rotating-{i}@example.test", "password": "wrong"},
            headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.7"},
        ).status_code
        for i in range(11)
    ]
    assert rotated[:10] == [401] * 10, rotated
    assert rotated[10] == 429, rotated

    # The per-email bucket still bounds guessing against one account from new IPs.
    same_email = [
        client.post(
            "/api/admin/login",
            json={"email": "target@example.test", "password": "wrong"},
            headers={"X-Forwarded-For": f"10.1.0.{i}, 198.51.100.{i + 1}"},
        ).status_code
        for i in range(11)
    ]
    assert same_email[:10] == [401] * 10, same_email
    assert same_email[10] == 429, same_email


def test_500_handler_never_leaks_traceback(portal_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _production_env(monkeypatch)
    app = _build(portal_project)
    assert app.debug is False

    @app.get("/__boom")
    def _boom():  # type: ignore[no-untyped-def]
        raise RuntimeError("top-secret-value")

    @app.get("/api/__boom")
    def _api_boom():  # type: ignore[no-untyped-def]
        raise RuntimeError("top-secret-value")

    client = app.test_client()
    html_resp = client.get("/__boom")
    assert html_resp.status_code == 500
    body = html_resp.get_data(as_text=True)
    assert "An unexpected error occurred." in body
    assert "top-secret-value" not in body
    assert "Traceback" not in body
    assert "RuntimeError" not in body
    _assert_security_headers(html_resp)

    api_resp = client.get("/api/__boom")
    assert api_resp.status_code == 500
    assert api_resp.get_json() == {"error": "internal server error"}
    _assert_security_headers(api_resp)


def _patch_token_error(monkeypatch: pytest.MonkeyPatch, sentinel: str) -> None:
    def _raise(*_args: object, **_kwargs: object) -> object:
        raise TokenError(sentinel)

    monkeypatch.setattr(server_app, "verify_admin_token", _raise)


def test_login_missing_credentials_keeps_public_message(portal_project: Path) -> None:
    app = _build(portal_project)
    response = app.test_client().post("/api/admin/login", json={"email": "admin@example.test"})
    assert response.status_code == 401
    assert response.get_json() == {"error": "email and password are required"}


def test_login_route_error_response_never_leaks_exception_text(
    portal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "LEAK-SENTINEL LoginError Traceback"

    def _raise(*_args: object, **_kwargs: object) -> object:
        raise LoginError(sentinel)

    monkeypatch.setattr(server_app, "perform_login", _raise)
    app = _build(portal_project)
    response = app.test_client().post(
        "/api/admin/login",
        json={"email": "admin@example.test", "password": "pw"},
    )
    assert response.status_code == 401
    assert response.get_json() == {"error": "invalid credentials"}
    body = response.get_data(as_text=True)
    assert sentinel not in body
    assert "LoginError" not in body
    assert "Traceback" not in body


def test_logout_token_error_response_never_leaks_exception_text(
    portal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "LEAK-SENTINEL TokenError Traceback"
    _patch_token_error(monkeypatch, sentinel)
    app = _build(portal_project)
    response = app.test_client().post("/api/admin/logout", json={"token": "bogus"})
    assert response.status_code == 200
    assert response.get_json() == {"revoked": False, "error": "admin session expired"}
    body = response.get_data(as_text=True)
    assert sentinel not in body
    assert "TokenError" not in body
    assert "Traceback" not in body


def test_shipment_import_token_error_response_never_leaks_exception_text(
    portal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "LEAK-SENTINEL TokenError Traceback"
    _patch_token_error(monkeypatch, sentinel)
    app = _build(portal_project)
    response = app.test_client().post(
        "/api/admin/shipments/import",
        data={"token": "bogus", "round_id": "main"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 401
    assert response.get_json() == {"error": "invalid or expired admin token"}
    body = response.get_data(as_text=True)
    assert sentinel not in body
    assert "TokenError" not in body
    assert "Traceback" not in body


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/admin/features", {"token": "bogus"}),
        (
            "/api/admin/features/update",
            {"token": "bogus", "lookup_enabled": True, "download_enabled": True},
        ),
    ],
)
def test_admin_features_token_error_responses_never_leak_exception_text(
    portal_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    payload: dict[str, object],
) -> None:
    sentinel = "LEAK-SENTINEL TokenError Traceback"
    _patch_token_error(monkeypatch, sentinel)
    app = _build(portal_project)
    response = app.test_client().post(path, json=payload)
    assert response.status_code == 401
    assert response.get_json() == {"error": "invalid or expired admin token"}
    body = response.get_data(as_text=True)
    assert sentinel not in body
    assert "TokenError" not in body
    assert "Traceback" not in body
