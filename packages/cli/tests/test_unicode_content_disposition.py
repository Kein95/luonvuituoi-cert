"""HTTP route tests: Vietnamese PDF/export filenames use RFC 5987 Content-Disposition."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import luonvuitoi_cert.api as handlers
import luonvuitoi_cert_cli.server.app as server_app
import pytest
from luonvuitoi_cert.api.download import DownloadResponse
from luonvuitoi_cert_cli.server import build_app


@pytest.fixture
def unicode_client(minimal_project, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.delenv("CERT_ENV", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    monkeypatch.setenv("JWT_SECRET", "test-secret-padded-to-at-least-32-bytes")
    flask_app = build_app(minimal_project / "cert.config.json", minimal_project)
    flask_app.testing = True
    return flask_app.test_client()


def test_download_route_sends_utf8_and_ascii_fallback(unicode_client, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    filename = "Chứng-chỉ-đặc-biệt-Đặng-Đào.pdf"
    fake = DownloadResponse(filename=filename, pdf_bytes=b"%PDF-1.4 fake")

    def fake_download(**kwargs):  # type: ignore[no-untyped-def]
        return fake

    monkeypatch.setattr(handlers, "download_certificate", fake_download)
    resp = unicode_client.post("/api/download", json={"mode": "student"})

    assert resp.status_code == 200
    header = resp.headers["Content-Disposition"]
    header.encode("latin-1")
    assert header == (
        'attachment; filename="Chung-chi-dac-biet-Dang-Dao.pdf"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )
    assert all(ord(ch) < 128 for ch in header)


def test_admin_export_route_sends_utf8_and_ascii_fallback(unicode_client, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    filename = "Đơn-hàng-đã-gửi-Đào.xlsx"
    fake_result = SimpleNamespace(
        filename=filename,
        file_bytes=b"fake-xlsx",
        batch_id="batch-001",
        row_count=3,
    )

    def fake_export(**kwargs):  # type: ignore[no-untyped-def]
        return fake_result

    monkeypatch.setattr(server_app, "draft_export", fake_export)
    resp = unicode_client.post("/api/admin/shipments/export", json={})

    assert resp.status_code == 200
    header = resp.headers["Content-Disposition"]
    header.encode("latin-1")
    assert header == (
        f"attachment; filename=\"Don-hang-da-gui-Dao.xlsx\"; filename*=UTF-8''{quote(filename, safe='')}"
    )
    assert all(ord(ch) < 128 for ch in header)


def _client_with_locale(project: Path, locale: str, monkeypatch) -> object:  # type: ignore[no-untyped-def]
    config_path = project / "cert.config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["project"]["locale"] = locale
    config_path.write_text(json.dumps(config), encoding="utf-8")
    if locale == "vi":
        # Minimal fixture ships ReportLab Vera (Latin-only); swap in the
        # Vietnamese-capable Lora face so the boot glyph guard passes.
        lora = (
            Path(__file__).resolve().parents[3]
            / "packages"
            / "cli"
            / "luonvuitoi_cert_cli"
            / "scaffolds"
            / "default"
            / "assets"
            / "fonts"
            / "Lora[wght].ttf"
        )
        shutil.copy2(lora, project / "assets" / "fonts" / "serif.ttf")
    monkeypatch.delenv("CERT_ENV", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    monkeypatch.setenv("JWT_SECRET", "test-secret-padded-to-at-least-32-bytes")
    flask_app = build_app(config_path, project)
    flask_app.testing = True
    return flask_app.test_client()


def test_unknown_path_returns_branded_404(unicode_client) -> None:  # type: ignore[no-untyped-def]
    resp = unicode_client.get("/this-page-does-not-exist")
    assert resp.status_code == 404
    assert resp.mimetype == "text/html"
    html = resp.get_data(as_text=True)
    assert "Boot Guard Probe" in html  # shared site header/footer brand
    assert "Page not found" in html  # localized 404 heading
    assert 'class="skip-link"' in html
    assert 'id="theme-toggle"' in html
    assert 'href="/"' in html and 'href="/certificate-checker"' in html
    assert "Werkzeug" not in html


def test_unknown_path_renders_vi_locale(minimal_project, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    client = _client_with_locale(minimal_project, "vi", monkeypatch)
    resp = client.get("/khong-ton-tai")
    assert resp.status_code == 404
    html = resp.get_data(as_text=True)
    assert '<html lang="vi">' in html
    assert "Không tìm thấy trang" in html
    assert 'href="/certificate-checker"' in html
    assert "Werkzeug" not in html


def test_unknown_api_path_returns_json_404(unicode_client) -> None:  # type: ignore[no-untyped-def]
    resp = unicode_client.get("/api/does-not-exist")
    assert resp.status_code == 404
    assert resp.is_json
    assert resp.get_json() == {"error": "not found"}
    assert "Werkzeug" not in resp.get_data(as_text=True)
