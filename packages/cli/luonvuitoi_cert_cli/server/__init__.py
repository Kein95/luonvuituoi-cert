"""Flask transport layer wrapping the pure handlers from ``luonvuitoi_cert``.

``build_app`` is the single WSGI application used by **every** runtime:
``lvt-cert dev`` locally, gunicorn in the Docker image (``wsgi.py``), and the
Vercel serverless entrypoint (the scaffold's ``api/index.py``). All of them
import ``build_app`` from here, so this subpackage is a production dependency,
not a dev-only convenience. Keep it installed wherever the portal is served.
The handlers themselves live in ``luonvuitoi_cert`` and stay transport-agnostic.
"""

from __future__ import annotations

from pathlib import Path

from flask import Flask
from luonvuitoi_cert.config import load_config
from luonvuitoi_cert.engine.renderer import font_coverage_errors

import luonvuitoi_cert_cli.server.app as _server_app


def _assert_font_coverage(config_path: Path, project_root: Path) -> None:
    """Refuse to boot when a configured font lacks glyphs for the locale alphabet."""
    config = load_config(config_path)
    issues = font_coverage_errors(config, project_root)
    if not issues:
        return
    details = "\n".join(f"  - {issue}" for issue in issues)
    raise RuntimeError(
        f"Refusing to boot: configured fonts cannot render locale {config.project.locale!r}:\n"
        f"{details}\n"
        "Install a font with full coverage for the locale (see assets/fonts/README.md)."
    )


def build_app(config_path: Path, project_root: Path) -> Flask:
    """Build the Flask app after checking every configured font covers the locale.

    Wraps :func:`luonvuitoi_cert_cli.server.app.build_app` so every runtime
    (``lvt-cert dev``, Docker ``wsgi.py``, the Vercel scaffold entrypoint)
    refuses to serve when a font would draw blank boxes. Raises
    :class:`RuntimeError` naming the font file and its first missing characters.
    """
    _assert_font_coverage(config_path, project_root)
    # Resolve through the module at call time so monkeypatching
    # ``luonvuitoi_cert_cli.server.app.build_app`` keeps working.
    return _server_app.build_app(config_path, project_root)


__all__ = ["build_app"]
