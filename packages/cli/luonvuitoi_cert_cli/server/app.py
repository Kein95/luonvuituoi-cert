"""Flask app builder for the local dev server.

Deliberately minimal: each route reads / parses the body, calls the matching
pure-function handler, and serializes the result. Everything the production
serverless handler would do (CORS, CSP, size caps) is also done here so dev
matches prod behavior within a single process.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse

from flask import Flask, Response, abort, g, jsonify, make_response, request
from luonvuitoi_cert import api as handlers
from luonvuitoi_cert.api.admin_list import AdminListError
from luonvuitoi_cert.api.admin_update import AdminUpdateError
from luonvuitoi_cert.api.security import content_disposition, get_allowed_origins
from luonvuitoi_cert.auth import (
    ActivityLog,
    AdminUserError,
    EmailError,
    LoginError,
    MissingCredentialsError,
    MissingEmailError,
    NullEmailProvider,
    ResendProvider,
    TokenError,
    perform_login,
    revoke_admin_token,
)
from luonvuitoi_cert.auth.activity_log import log_admin_action
from luonvuitoi_cert.auth.admin_db import Role
from luonvuitoi_cert.auth.tokens import MIN_SIGNING_BYTES, is_placeholder_secret, verify_admin_token
from luonvuitoi_cert.config import load_config
from luonvuitoi_cert.locale import load_locale
from luonvuitoi_cert.shipment import (
    BulkImportError,
    DraftError,
    bulk_import_shipments,
    draft_add,
    draft_cancel,
    draft_export,
    draft_list,
)
from luonvuitoi_cert.storage.kv import open_kv
from luonvuitoi_cert.ui import (
    StaticAssetError,
    read_static_asset,
    render_admin_page,
    render_certificate_checker_page,
    render_not_found_page,
    render_student_portal_page,
)

_LOGGER = logging.getLogger(__name__)

MAX_BODY_BYTES = 32 * 1024
# App-wide Werkzeug request cap. JSON routes still enforce the tighter
# ``MAX_BODY_BYTES`` in ``_json_body``; the carrier-import route raises its own
# per-request limit above legitimate multi-MB xlsx exports.
MAX_CONTENT_LENGTH = 2 * 1024 * 1024
SESSION_LIFETIME = timedelta(hours=8)
CAPTCHA_RATE_LIMIT = 30
CAPTCHA_RATE_WINDOW_SECONDS = 60
# /api/verify is public (third parties scan QR), and each call burns CPU on
# RSA-PSS signature verification. 60/min/IP stops brute-force signature probes
# and enumeration attacks without hurting legitimate verifiers.
VERIFY_RATE_LIMIT = 60
VERIFY_RATE_WINDOW_SECONDS = 60
# Login is the only public credential-guessing surface, so throttle it like the
# other public POSTs. Keyed on BOTH client IP and submitted email so neither IP
# rotation nor a fixed target bypasses the cap; bounds password brute-force and
# OTP-guess volume (<= limit attempts/min against the 6-digit space).
ADMIN_LOGIN_RATE_LIMIT = 10
ADMIN_LOGIN_RATE_WINDOW_SECONDS = 60
# Carrier exports are multi-MB xlsx. 10MB cap prevents memory spikes without
# hurting legitimate monthly dumps. Tunable via SHIPMENT_IMPORT_MAX_BYTES env.
SHIPMENT_IMPORT_MAX_BYTES_DEFAULT = 10 * 1024 * 1024
# Tight rate limit: file parse is expensive, admin drives manually anyway.
SHIPMENT_IMPORT_RATE_LIMIT = 5
SHIPMENT_IMPORT_RATE_WINDOW_SECONDS = 60
_ALLOWED_IMPORT_SUFFIXES = {".xlsx", ".xlsm", ".csv"}
_ADMIN_SESSION_EXPIRED_ERROR = "admin session expired"
_INVALID_ADMIN_TOKEN_ERROR = "invalid or expired admin token"


def _trust_proxy_headers() -> bool:
    """Whether the deploy sits behind a trusted reverse proxy.

    Only when the operator sets ``TRUST_PROXY_HEADERS=1`` (meaning Nginx /
    Caddy / Vercel / a known LB sits in front) does ``build_app`` install
    Werkzeug's ``ProxyFix(x_for=1)``. That trusts only the rightmost
    ``X-Forwarded-For`` hop appended by the proxy; anything the client put in
    the header to the left of it is ignored.
    """
    return os.getenv("TRUST_PROXY_HEADERS", "").strip().lower() in {"1", "true", "yes"}


def _client_id() -> str:
    """Key rate limits and audit rows on the peer address.

    Behind a trusted proxy ``ProxyFix(x_for=1)`` rewrites ``REMOTE_ADDR`` to
    the rightmost ``X-Forwarded-For`` entry (the hop the proxy appended for
    the connecting client); without it ``REMOTE_ADDR`` is the direct peer.
    ``_client_id`` never parses the header itself, so a client-controlled
    leftmost value cannot rotate the rate-limit bucket.
    """
    return request.remote_addr or "anon"


def _trusted_hosts(env: Mapping[str, str] | None = None, mode: str | None = None) -> list[str]:
    """Hosts accepted by Flask/Werkzeug for the ``Host`` header.

    ``TRUSTED_HOSTS`` (comma-separated) wins when set. Otherwise local dev
    defaults to localhost/127.0.0.1; production also trusts the deployed domain
    from ``PUBLIC_BASE_URL`` and Vercel's own URL variables. Keeping localhost
    lets container health probes and local production-mode checks keep working
    without having to special-case the probe.
    """
    source = os.environ if env is None else env
    raw = str(source.get("TRUSTED_HOSTS", "")).strip()
    if raw:
        return [host.strip().lower() for host in raw.split(",") if host.strip()]
    hosts = ["localhost", "127.0.0.1"]
    if (mode or _boot_mode(source)) == "production":
        for var in ("PUBLIC_BASE_URL", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
            value = str(source.get(var, "")).strip()
            if not value:
                continue
            parsed = urlparse(value if "://" in value else f"https://{value}")
            host = (parsed.hostname or "").lower()
            if host and host not in hosts:
                hosts.append(host)
    return hosts


def _resolve_email_provider():  # type: ignore[no-untyped-def]
    """Pick a real mailer when credentials are present; fall back to Null otherwise.

    C3 fix: ``build_app`` previously hard-coded ``NullEmailProvider`` which meant
    production Docker deploys silently dropped every OTP / magic-link message
    even with ``RESEND_API_KEY`` set. Now we inspect env and only fall back to
    Null when the key is missing, logging a warning so operators notice.
    """
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    # Accept both RESEND_FROM_ADDRESS and the .env.example variable CERT_EMAIL_FROM.
    from_addr = os.getenv("RESEND_FROM_ADDRESS", "").strip() or os.getenv("CERT_EMAIL_FROM", "").strip()
    if not api_key:
        _LOGGER.warning(
            "RESEND_API_KEY not set. OTP / magic-link emails will be swallowed. "
            "Set RESEND_API_KEY + RESEND_FROM_ADDRESS for production.",
        )
        return NullEmailProvider()
    if not from_addr:
        _LOGGER.warning(
            "RESEND_FROM_ADDRESS not set. Falling back to NullEmailProvider. "
            "Set a verified Resend sender address to enable real delivery.",
        )
        return NullEmailProvider()
    try:
        return ResendProvider(api_key=api_key, from_address=from_addr)
    except EmailError as e:
        _LOGGER.warning("ResendProvider init failed (%s). Using NullEmailProvider.", e)
        return NullEmailProvider()


def _public_base_url() -> str:
    """Prefer explicit PUBLIC_BASE_URL over the attacker-controllable Host header.

    Phase 11 review H5: using ``request.host_url`` bakes whatever the client
    claimed the Host was into magic-link emails and printed QR codes. Operators
    set ``PUBLIC_BASE_URL`` in .env to pin the trusted origin; the dev
    fallback still uses ``request.host_url`` because localhost is trusted.
    """
    explicit = os.getenv("PUBLIC_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    return request.host_url.rstrip("/")


def _json_body() -> dict:
    raw = request.get_data(cache=False) or b""
    if len(raw) > MAX_BODY_BYTES:
        abort(413)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise handlers.SecurityError(f"invalid JSON body: {e.msg}") from e
    if not isinstance(parsed, dict):
        raise handlers.SecurityError("request body must be a JSON object")
    return parsed


def _to_jsonable(value):  # type: ignore[no-untyped-def]
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return {k: _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_jsonable(v) for v in value]
    return value


_BOOT_PRODUCTION_ALIASES = frozenset({"production", "prod", "enforce"})
_BOOT_DEVELOPMENT_ALIASES = frozenset({"development", "dev", "test", "local"})
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_DEBUG_ENV_VARS = ("CERT_DEBUG", "FLASK_DEBUG", "DEBUG")


def _boot_mode(env: Mapping[str, str] | None = None) -> str:
    """Resolve the boot mode from ``CERT_ENV`` (fallback: Vercel env).

    ``production`` / ``prod`` / ``enforce`` map to production; ``development``
    / ``dev`` / ``test`` / ``local`` map to development. An unset ``CERT_ENV``
    defaults to development locally and production when Vercel says
    ``VERCEL_ENV=production``. Unknown values refuse to boot (fail closed).
    """
    source = os.environ if env is None else env
    raw = str(source.get("CERT_ENV", "")).strip().lower()
    if not raw:
        if str(source.get("VERCEL_ENV", "")).strip().lower() == "production":
            return "production"
        return "development"
    if raw in _BOOT_PRODUCTION_ALIASES:
        return "production"
    if raw in _BOOT_DEVELOPMENT_ALIASES:
        return "development"
    raise RuntimeError(
        f"Invalid CERT_ENV={raw!r}. Use 'production' (alias: prod, enforce) or "
        "'development' (alias: dev, test, local)."
    )


def _boot_security_issues(env: Mapping[str, str] | None = None) -> list[str]:
    """List every insecure-default violation, one human-readable line each."""
    source = os.environ if env is None else env
    issues: list[str] = []
    jwt = str(source.get("JWT_SECRET", "")).strip()
    if not jwt:
        issues.append(
            f"JWT_SECRET is not set (generate a random secret of at least {MIN_SIGNING_BYTES} bytes)"
        )
    elif is_placeholder_secret(jwt):
        issues.append("JWT_SECRET is still the shipped placeholder value (change-me...)")
    elif len(jwt.encode("utf-8")) < MIN_SIGNING_BYTES:
        # Never interpolate secret-derived data (even its byte length) into logs.
        issues.append(f"JWT_SECRET is too short (needs at least {MIN_SIGNING_BYTES} bytes)")
    admin_password = str(source.get("ADMIN_DEFAULT_PASSWORD", "")).strip()
    if admin_password and is_placeholder_secret(admin_password):
        issues.append("ADMIN_DEFAULT_PASSWORD is still the shipped placeholder value (change-me)")
    debug_vars = [
        name for name in _DEBUG_ENV_VARS if str(source.get(name, "")).strip().lower() in _TRUE_VALUES
    ]
    if debug_vars:
        issues.append(f"debug mode is enabled via {', '.join(debug_vars)} (must be off in production)")
    return issues


def _assert_boot_security(env: Mapping[str, str] | None = None) -> None:
    """Fail fast on insecure defaults in production; warn in development.

    A copy-.env-unedited deploy would otherwise sign admin JWTs with a
    public-repo secret and stand up a ``change-me`` super-admin. In production
    (``CERT_ENV=production``, or ``VERCEL_ENV=production`` on Vercel) every
    violated setting is listed in one RuntimeError; in development the same
    list is logged as warnings so local work stays frictionless.
    """
    mode = _boot_mode(env)
    issues = _boot_security_issues(env)
    if not issues:
        return
    if mode == "production":
        details = "\n".join(f"  - {issue}" for issue in issues)
        raise RuntimeError(
            "Refusing to boot in production mode with insecure defaults:\n"
            f"{details}\n"
            "Fix these settings (see .env.example / SECURITY.md) or set "
            "CERT_ENV=development for local work."
        )
    for issue in issues:
        _LOGGER.warning("Insecure development default (allowed only in development): %s", issue)


def build_app(config_path: Path, project_root: Path) -> Flask:
    _assert_boot_security()
    config = load_config(config_path)
    locale = load_locale(config.project.locale)
    kv = open_kv(config, project_root)
    db_path = project_root / "data" / f"{config.project.slug}.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    activity = ActivityLog(db_path, gsheet_webhook_url=os.getenv("GSHEET_WEBHOOK_URL"))
    mailer = _resolve_email_provider()

    app = Flask(__name__, static_folder=None)
    mode = _boot_mode()
    app.config.update(
        MAX_CONTENT_LENGTH=MAX_CONTENT_LENGTH,
        SESSION_COOKIE_SECURE=(mode == "production"),
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_HTTPONLY=True,
        PERMANENT_SESSION_LIFETIME=SESSION_LIFETIME,
        TRUSTED_HOSTS=_trusted_hosts(mode=mode),
    )
    if _trust_proxy_headers():
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)  # type: ignore[method-assign]

    @app.before_request
    def _assign_csp_nonce() -> None:  # type: ignore[no-untyped-def]
        g.csp_nonce = secrets.token_urlsafe(16)

    @app.context_processor
    def _inject_nonce():  # type: ignore[no-untyped-def]
        return {"csp_nonce": g.csp_nonce}

    # ── Error translators ─────────────────────────────────────────────
    @app.errorhandler(handlers.SecurityError)
    def _sec(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(handlers.RateLimitError)
    def _rl(e):  # type: ignore[no-untyped-def]
        resp = jsonify({"error": str(e)})
        resp.status_code = 429
        resp.headers["Retry-After"] = str(e.retry_after_seconds)
        return resp

    @app.errorhandler(handlers.SearchError)
    def _search(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 404

    @app.errorhandler(handlers.CaptchaError)
    def _captcha(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(handlers.FeatureDisabledError)
    def _feature_disabled(e):  # type: ignore[no-untyped-def]
        # 503 Service Unavailable conveys "temporarily off" better than 403;
        # clients and CDNs treat it as retry-after-ish, which matches intent.
        return jsonify({"error": str(e)}), 503

    @app.errorhandler(handlers.VerifyError)
    def _verify(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 501

    @app.errorhandler(handlers.ShipmentHandlerError)
    def _ship(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(AdminUpdateError)
    def _admin_update(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(AdminUserError)
    def _admin_user(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(AdminListError)
    def _admin_list_err(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(BulkImportError)
    def _bulk_import_err(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(DraftError)
    def _draft_err(e):  # type: ignore[no-untyped-def]
        return jsonify({"error": str(e)}), 400

    @app.errorhandler(404)
    def _not_found(e):  # type: ignore[no-untyped-def]
        if request.path.startswith("/api/"):
            return jsonify({"error": "not found"}), 404
        html = render_not_found_page(config=config, locale=locale, csp_nonce=g.csp_nonce)
        return Response(html, status=404, mimetype="text/html")

    @app.errorhandler(500)
    def _internal_error(e):  # type: ignore[no-untyped-def]
        # Generic error surface: never echo exception messages or tracebacks.
        # Server-side logging keeps the original cause available to operators.
        original = getattr(e, "original_exception", None)
        _LOGGER.error("Unhandled server error on %s %s", request.method, request.path, exc_info=original or e)
        if request.path.startswith("/api/"):
            return jsonify({"error": "internal server error"}), 500
        return Response(
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            "<title>Internal Server Error</title></head><body>"
            "<h1>Internal Server Error</h1><p>An unexpected error occurred.</p>"
            "</body></html>",
            status=500,
            mimetype="text/html",
        )

    # ── Pages ─────────────────────────────────────────────────────────
    @app.get("/health")
    def _health():  # type: ignore[no-untyped-def]
        # M4: dependency-free probe. No KV, no DB, no rate-limit. Container
        # healthchecks and k8s liveness probes can hit this cheaply.
        return jsonify({"ok": True}), 200

    @app.get("/")
    def _portal():  # type: ignore[no-untyped-def]
        return render_student_portal_page(config=config, locale=locale, csp_nonce=g.csp_nonce)

    @app.get("/admin")
    def _admin():  # type: ignore[no-untyped-def]
        return render_admin_page(config=config, locale=locale, csp_nonce=g.csp_nonce)

    @app.get("/certificate-checker")
    def _checker():  # type: ignore[no-untyped-def]
        return render_certificate_checker_page(config=config, locale=locale, csp_nonce=g.csp_nonce)

    @app.get("/static/<path:name>")
    def _static(name: str):  # type: ignore[no-untyped-def]
        # Serve files from the package's static/ directory. Path traversal is
        # blocked inside read_static_asset (regex on name + importlib.resources
        # constrains lookup to the package tree).
        try:
            data, content_type = read_static_asset(name)
        except StaticAssetError:
            return jsonify({"error": "not found"}), 404
        resp = make_response(data)
        resp.headers["Content-Type"] = content_type
        # Vendored assets are content-addressed by version; cache aggressively.
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    # ── API ───────────────────────────────────────────────────────────
    @app.post("/api/captcha")
    def _captcha_issue():  # type: ignore[no-untyped-def]
        # C2 fix: gate challenge minting so a bot can't fill the KV with
        # 300s-TTL entries unbounded (KV quota/memory DoS, pay-per-request bill).
        handlers.check_rate_limit(
            kv,
            "captcha",
            _client_id(),
            limit=CAPTCHA_RATE_LIMIT,
            window_seconds=CAPTCHA_RATE_WINDOW_SECONDS,
        )
        ch = handlers.issue_challenge(kv)
        return jsonify({"id": ch.id, "question": ch.question})

    @app.post("/api/search")
    def _search_student():  # type: ignore[no-untyped-def]
        params = _json_body()
        mode = "admin" if params.get("mode") == "admin" else "student"
        result = handlers.search_student(
            config=config, db_path=db_path, kv=kv, params=params, client_id=_client_id(), mode=mode
        )
        if mode == "admin":
            # Read-action audit: tokens reveal who looked up what SBD.
            try:
                decoded = verify_admin_token(str(params.get("token", "")).strip(), kv=kv)
                log_admin_action(
                    activity,
                    user_id=decoded.user_id,
                    user_email=decoded.email,
                    action="admin.search",
                    target_id=result.sbd,
                    ip=_client_id(),
                )
            except Exception:  # pragma: no cover, audit is best-effort
                pass
        return jsonify(
            {
                "sbd": result.sbd,
                "name": result.name,
                "fields": result.fields,
                "certificates": [_to_jsonable(c) for c in result.certificates],
            }
        )

    @app.post("/api/admin/list")
    def _admin_list():  # type: ignore[no-untyped-def]
        params = _json_body()
        resp = handlers.admin_list_students(
            config=config,
            db_path=db_path,
            activity=activity,
            params=params,
            client_ip=_client_id(),
            kv=kv,
        )
        return jsonify(
            {
                "total": resp.total,
                "truncated": resp.truncated,
                "rows": [
                    {
                        "sbd": r.sbd,
                        "name": r.name,
                        "round_id": r.round_id,
                        "round_label": r.round_label,
                        "fields": r.fields,
                    }
                    for r in resp.rows
                ],
            }
        )

    @app.post("/api/download")
    def _download():  # type: ignore[no-untyped-def]
        params = _json_body()
        mode = "admin" if params.get("mode") == "admin" else "student"
        base = _public_base_url()
        resp_obj = handlers.download_certificate(
            config=config,
            project_root=project_root,
            db_path=db_path,
            kv=kv,
            params=params,
            client_id=_client_id(),
            mode=mode,
            verify_url_builder=lambda blob: f"{base}/certificate-checker?blob={blob}",
        )
        if mode == "admin":
            # Audit admin-driven downloads so re-issues are traceable.
            try:
                decoded = verify_admin_token(str(params.get("token", "")).strip(), kv=kv)
                log_admin_action(
                    activity,
                    user_id=decoded.user_id,
                    user_email=decoded.email,
                    action="admin.download",
                    target_id=str(params.get("sbd", "")),
                    metadata={
                        "round_id": str(params.get("round_id", "")),
                        "subject_code": str(params.get("subject_code", "")),
                    },
                    ip=_client_id(),
                )
            except Exception:  # pragma: no cover, audit is best-effort
                pass
        flask_resp: Response = make_response(resp_obj.pdf_bytes)
        flask_resp.headers["Content-Type"] = resp_obj.content_type
        flask_resp.headers["Content-Disposition"] = content_disposition(resp_obj.filename)
        return flask_resp

    @app.post("/api/verify")
    def _verify_qr():  # type: ignore[no-untyped-def]
        # Rate-limit before decode + signature verify so an attacker can't
        # brute-force probe blobs or burn RSA-PSS CPU. No CAPTCHA here:
        # third-party verifiers (schools, employers) need one-shot scan UX.
        handlers.check_rate_limit(
            kv,
            "verify",
            _client_id(),
            limit=VERIFY_RATE_LIMIT,
            window_seconds=VERIFY_RATE_WINDOW_SECONDS,
        )
        params = _json_body()
        resp = handlers.verify_qr(config=config, project_root=project_root, blob=str(params.get("blob", "")))
        return jsonify(resp.to_json_safe())

    @app.post("/api/admin/login")
    def _login():  # type: ignore[no-untyped-def]
        params = _json_body()
        # Throttle the only public credential-guessing surface. Per-IP stops a
        # single host spraying many accounts; per-email stops IP rotation
        # against one target. Both run before perform_login so password and
        # OTP-guess volume are bounded regardless of auth_mode.
        client = _client_id()
        handlers.check_rate_limit(
            kv,
            "admin_login",
            client,
            limit=ADMIN_LOGIN_RATE_LIMIT,
            window_seconds=ADMIN_LOGIN_RATE_WINDOW_SECONDS,
        )
        email_id = str(params.get("email", "")).strip().lower()
        if email_id:
            handlers.check_rate_limit(
                kv,
                "admin_login_email",
                email_id,
                limit=ADMIN_LOGIN_RATE_LIMIT,
                window_seconds=ADMIN_LOGIN_RATE_WINDOW_SECONDS,
            )
        base = _public_base_url()
        try:
            result = perform_login(
                config,
                db_path=db_path,
                kv=kv,
                email_provider=mailer,
                params=params,
                activity=activity,
                ip=client,
                magic_link_builder=lambda token: f"{base}/admin?token={token}",
            )
        except MissingCredentialsError:
            # Fixed public messages only: caught-exception text can carry
            # internal detail (py/stack-trace-exposure).
            return jsonify({"error": MissingCredentialsError.public_message}), 401
        except MissingEmailError:
            return jsonify({"error": MissingEmailError.public_message}), 401
        except LoginError:
            # H2: narrow exception. Internal exceptions bubble to Flask's
            # default 500 (and get logged) rather than leaking to the client.
            return jsonify({"error": LoginError.public_message}), 401
        return jsonify(
            {
                "token": result.token,
                "challenge_issued": result.challenge_issued,
                # Role is surfaced so the admin UI can gate super-admin-only
                # controls without a separate /me round-trip.
                "role": result.user.role.value if result.user else None,
            }
        )

    @app.post("/api/admin/logout")
    def _logout():  # type: ignore[no-untyped-def]
        # M7: revoke the caller's JTI by storing it in the KV denylist with
        # TTL = remaining-life. verify_admin_token treats any hit as an
        # expired session, so follow-up requests with the same token bounce.
        params = _json_body()
        token_raw = str(params.get("token", "")).strip()
        try:
            decoded = verify_admin_token(token_raw)
            jti = revoke_admin_token(kv, token=token_raw)
            log_admin_action(
                activity,
                user_id=decoded.user_id,
                user_email=decoded.email,
                action="admin.logout",
                target_id=jti,
                ip=_client_id(),
            )
        except TokenError:
            # Already-invalid token: nothing to revoke, treat as 200 for
            # idempotency. The client side is signing out anyway.
            return jsonify({"revoked": False, "error": _ADMIN_SESSION_EXPIRED_ERROR}), 200
        return jsonify({"revoked": True, "jti": jti})

    @app.post("/api/shipment/upsert")
    def _shipment_upsert():  # type: ignore[no-untyped-def]
        params = _json_body()
        rec = handlers.upsert_shipment_record(
            config=config,
            db_path=db_path,
            activity=activity,
            params=params,
            client_ip=_client_id(),
            kv=kv,
        )
        return jsonify(asdict(rec))

    @app.post("/api/shipment/lookup")
    def _shipment_lookup():  # type: ignore[no-untyped-def]
        resp = handlers.lookup_shipment(
            config=config, db_path=db_path, kv=kv, params=_json_body(), client_id=_client_id()
        )
        return jsonify(asdict(resp))

    @app.post("/api/admin/shipments/import")
    def _admin_shipments_import():  # type: ignore[no-untyped-def]
        """Bulk-import carrier export. Multipart: file + token + form fields.

        Admin-only (viewer rejected). Rate-limited 5/min/IP. Temp-file cleanup
        in finally. Defaults to dry-run unless ``commit=true`` in form body,
        matching the CLI's safety default.
        """
        import tempfile

        # Rate-limit early, before reading the file body.
        handlers.check_rate_limit(
            kv,
            "shipment.import",
            _client_id(),
            limit=SHIPMENT_IMPORT_RATE_LIMIT,
            window_seconds=SHIPMENT_IMPORT_RATE_WINDOW_SECONDS,
        )
        # Raise the body cap for THIS route only. The app-wide MAX_CONTENT_LENGTH
        # (2 MB) is right for HTML/JSON requests but would 413 a multi-MB carrier
        # xlsx before this handler runs; Werkzeug honours the per-request override
        # set before the body is parsed (request.form / request.files below).
        max_bytes = int(os.getenv("SHIPMENT_IMPORT_MAX_BYTES", str(SHIPMENT_IMPORT_MAX_BYTES_DEFAULT)))
        request.max_content_length = max_bytes
        if request.content_length is not None and request.content_length > max_bytes:
            return jsonify({"error": f"file too large (>{max_bytes} bytes)"}), 413

        token_raw = str(request.form.get("token", "")).strip()
        round_id = str(request.form.get("round_id", "")).strip()
        carrier = request.form.get("carrier") or None
        commit_flag = str(request.form.get("commit", "false")).strip().lower() in {"1", "true", "yes"}

        try:
            token = verify_admin_token(token_raw, kv=kv)
        except TokenError:
            return jsonify({"error": _INVALID_ADMIN_TOKEN_ERROR}), 401
        if token.role not in (Role.ADMIN, Role.SUPER_ADMIN):
            return jsonify({"error": f"role {token.role.value!r} cannot import shipments"}), 403

        uploaded = request.files.get("file")
        if uploaded is None or not uploaded.filename:
            return jsonify({"error": "missing 'file' multipart field"}), 400
        suffix = Path(uploaded.filename).suffix.lower()
        if suffix not in _ALLOWED_IMPORT_SUFFIXES:
            return jsonify({"error": f"unsupported file type {suffix!r}; use .xlsx, .xlsm, or .csv"}), 400

        # Map the validated extension through literal branches so no
        # user-controlled value reaches the tempfile path expression
        # (py/path-injection).
        if suffix == ".xlsm":
            temp_suffix = ".xlsm"
        elif suffix == ".csv":
            temp_suffix = ".csv"
        else:
            temp_suffix = ".xlsx"

        import contextlib

        tmp = tempfile.NamedTemporaryFile(suffix=temp_suffix, delete=False)  # noqa: SIM115, handler needs path, not fd
        try:
            uploaded.save(tmp.name)
            tmp.close()
            stats = bulk_import_shipments(
                config=config,
                db_path=db_path,
                activity=activity,
                file_path=tmp.name,
                round_id=round_id,
                carrier=carrier,
                commit=commit_flag,
                admin_user_id=token.user_id,
                admin_email=token.email,
                client_ip=_client_id(),
            )
        finally:
            with contextlib.suppress(OSError):  # pragma: no cover
                Path(tmp.name).unlink(missing_ok=True)

        return jsonify(asdict(stats))

    @app.post("/api/admin/shipments/draft")
    def _admin_shipment_draft_add():  # type: ignore[no-untyped-def]
        """Create shipment drafts from a student filter."""
        params = _json_body()
        created = draft_add(
            config=config,
            db_path=db_path,
            activity=activity,
            params=params,
            kv=kv,
            client_ip=_client_id(),
        )
        return jsonify(
            {
                "created": len(created),
                "drafts": [
                    {"id": d.id, "sbd": d.sbd, "round_id": d.round_id, "status": d.status} for d in created
                ],
            }
        )

    @app.post("/api/admin/shipments/draft/list")
    def _admin_shipment_draft_list():  # type: ignore[no-untyped-def]
        """List drafts. POST (not GET) so body carries JWT + filters, matching CSRF posture."""
        params = _json_body()
        rows = draft_list(config=config, db_path=db_path, params=params, kv=kv)
        return jsonify(
            {
                "count": len(rows),
                "drafts": [
                    {
                        "id": r.id,
                        "round_id": r.round_id,
                        "sbd": r.sbd,
                        "status": r.status,
                        "carrier": r.carrier,
                        "batch_id": r.batch_id,
                        "tracking_code": r.tracking_code,
                        "exported_at": r.exported_at,
                        "promoted_at": r.promoted_at,
                        "updated_at": r.updated_at,
                    }
                    for r in rows
                ],
            }
        )

    @app.post("/api/admin/shipments/draft/cancel")
    def _admin_shipment_draft_cancel():  # type: ignore[no-untyped-def]
        params = _json_body()
        n = draft_cancel(
            config=config,
            db_path=db_path,
            activity=activity,
            params=params,
            kv=kv,
            client_ip=_client_id(),
        )
        return jsonify({"cancelled": n})

    @app.post("/api/admin/shipments/export")
    def _admin_shipment_export():  # type: ignore[no-untyped-def]
        """Export draft batch as carrier-ready Excel + HARD LOCK drafts."""
        params = _json_body()
        result = draft_export(
            config=config,
            db_path=db_path,
            activity=activity,
            params=params,
            kv=kv,
            client_ip=_client_id(),
        )
        flask_resp = make_response(result.file_bytes)
        flask_resp.headers["Content-Type"] = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        flask_resp.headers["Content-Disposition"] = content_disposition(result.filename)
        flask_resp.headers["X-Shipment-Batch-Id"] = result.batch_id
        flask_resp.headers["X-Shipment-Row-Count"] = str(result.row_count)
        return flask_resp

    @app.post("/api/admin/features")
    def _admin_features_read():  # type: ignore[no-untyped-def]
        """Read current public-surface gate state. Super-admin only, symmetric
        with write so the UI card only appears for users who can also save.
        Other admin roles can infer state from the public surface's 503 response.
        """
        params = _json_body()
        try:
            token = verify_admin_token(str(params.get("token", "")).strip(), kv=kv)
        except TokenError:
            return jsonify({"error": _INVALID_ADMIN_TOKEN_ERROR}), 401
        if token.role != Role.SUPER_ADMIN:
            return jsonify({"error": "super-admin role required"}), 403
        state = handlers.get_feature_state(kv)
        return jsonify(
            {
                "lookup_enabled": state.lookup_enabled,
                "download_enabled": state.download_enabled,
            }
        )

    @app.post("/api/admin/features/update")
    def _admin_features_update():  # type: ignore[no-untyped-def]
        """Flip gate state. Super-admin only. Guard the blast radius of a
        public freeze to the role that also owns user/role management.
        """
        params = _json_body()
        try:
            token = verify_admin_token(str(params.get("token", "")).strip(), kv=kv)
        except TokenError:
            return jsonify({"error": _INVALID_ADMIN_TOKEN_ERROR}), 401
        if token.role != Role.SUPER_ADMIN:
            return jsonify({"error": "super-admin role required"}), 403
        lookup = bool(params.get("lookup_enabled"))
        download = bool(params.get("download_enabled"))
        state = handlers.set_feature_state(kv, lookup_enabled=lookup, download_enabled=download)
        log_admin_action(
            activity,
            user_id=token.user_id,
            user_email=token.email,
            action="admin.features.update",
            target_id="public",
            metadata={
                "lookup_enabled": state.lookup_enabled,
                "download_enabled": state.download_enabled,
            },
            ip=_client_id(),
        )
        return jsonify(
            {
                "lookup_enabled": state.lookup_enabled,
                "download_enabled": state.download_enabled,
            }
        )

    @app.before_request
    def _cors_preflight():  # type: ignore[no-untyped-def]
        # C1 fix: handle OPTIONS preflight for /api/* before route matching so
        # cross-origin browsers can probe without seeing a 405.
        if request.method != "OPTIONS" or not request.path.startswith("/api/"):
            return None
        resp = make_response("", 204)
        _apply_cors_headers(resp)
        return resp

    def _apply_cors_headers(response: Response) -> None:  # type: ignore[no-untyped-def]
        """Echo a single allowed origin back, per ALLOWED_ORIGINS env config.

        C1 fix: previously the app advertised CORS support in its docstring but
        never emitted a single ``Access-Control-Allow-*`` header. We now read
        ``ALLOWED_ORIGINS`` (comma-separated, or ``*`` wildcard) and echo the
        caller's ``Origin`` back when it matches, never credentials, never ``*``
        with ``Allow-Credentials: true`` (invalid combo per spec).
        """
        origin = request.headers.get("Origin", "")
        if not origin:
            return
        allowed = get_allowed_origins()
        if "*" in allowed:
            response.headers["Access-Control-Allow-Origin"] = "*"
        elif origin in allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers.setdefault("Vary", "Origin")
        else:
            return
        response.headers.setdefault("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        response.headers.setdefault("Access-Control-Allow-Headers", "Content-Type, Authorization")
        response.headers.setdefault("Access-Control-Max-Age", "600")

    @app.after_request
    def _security_headers(response: Response) -> Response:  # type: ignore[no-untyped-def]
        # One helper applies the full header set to every response (HTML,
        # JSON, files, errors). Inline scripts/styles on every page carry the
        # per-request nonce; there is no 'unsafe-inline' anywhere. img-src
        # keeps data: for canvas/blob downloads (PNG/QR generation).
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            f"script-src 'self' 'nonce-{g.csp_nonce}'; "
            f"style-src 'self' 'nonce-{g.csp_nonce}'; "
            "img-src 'self' data:; "
            "frame-ancestors 'none'; "
            "base-uri 'none'; "
            "form-action 'self'; "
            "object-src 'none'"
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        # Opt-in HSTS: deploys behind HTTPS (FORCE_HSTS=1) get the header;
        # HTTP dev doesn't, so browsers don't cache a bad cert pin.
        if os.getenv("FORCE_HSTS", "").strip().lower() in {"1", "true", "yes"}:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.path.startswith("/api/"):
            _apply_cors_headers(response)
        return response

    return app
