# Code Review — LUONVUITUOI-CERT (full-codebase audit)

**Date:** 2026-06-01
**Scope:** Entire codebase (`packages/core` 6,097 LOC + `packages/cli` 1,483 LOC + templates/static/tests/CI/deploy). HEAD `146568d` on `main`, clean tree, == `origin/main`. Tagged `v1.0.0`.
**Emphasis:** Comprehensive — security + correctness + architecture + tests + production readiness.
**Method:** 11 module-slice reviewers → per-finding adversarial verification (refute + threat-model lenses) → cross-cutting critic. 85 agents, ~6.45M tokens. Highest-impact findings independently re-verified by the orchestrator against source.

---

## Executive summary

Engineering quality is **high**. Pure-handler core with two-layer SQL-injection defense (config-validated identifiers + parameterized values), atomic single-use `consume()` (Redis `GETDEL` / pop-under-lock), RSA-PSS with no alg-agility, allowlist RBAC consistently threaded with `kv=` JWT revocation, PII-redacting audit log, fail-closed KV error handling, current deps (no obvious CVE). Test suite is real and broad: **469 non-e2e + 48 e2e passing, mypy clean (67 files)** per the workflow run.

**Verdict: NOT safe to deploy publicly as-is.** Not because of any single critical bug, but a **cluster of seam-level issues** — each minor/important in isolation — that compound on a public PII portal. Fix the items in "Must fix before public launch" first.

Counts: 50 findings raised → **47 confirmed, 2 needs-judgment, 1 refuted**. Confirmed severity (post-verification): 0 critical-in-isolation, 13 important, 34 minor. The cross-cutting critic elevates the login-rate-limit gap to **Critical** on a public-deploy basis.

---

## Strengths (verified)

- **No SQL injection.** Every dynamic table/column name is config-derived and `_SQL_IDENT`-validated at config load *and* re-validated in `sqlite_schema`; all values are bound params. The one request-influenced identifier (`admin_update` `column`) is allowlisted against the config schema (`admin_update.py:87`) and PK change is refused (`:91`). *Orchestrator-verified.*
- **Atomic single-use tokens.** `RestKV.consume()` = Redis `GETDEL` (rest.py:101-104); `LocalFileKV.consume()` = pop-under-lock (local.py:105-114). CAPTCHA/OTP/magic-link genuinely single-use within a backend's concurrency domain. *Orchestrator-verified.*
- **Crypto is sound.** RSA-PSS/MGF1-SHA256, MAX_LENGTH salt, no PKCS#1v1.5, no in-payload `alg` (no downgrade/confusion surface). Verifier re-canonicalizes parsed payload before verify → neutralizes JSON malleability/field-reorder/extra-field injection. `project_slug` binding blocks cross-deployment key reuse.
- **Auth hardening.** PBKDF2-SHA256 200k iters + per-hash salt; `hmac.compare_digest` everywhere; unknown-user decoy verify; mandatory `JWT_SECRET` (no ephemeral fallback); JTI denylist revocation threaded through every privileged handler; allowlist RBAC (future roles default read-only); magic-link URL pinned to `PUBLIC_BASE_URL`; https-only SSRF guard on audit webhook; audit log records `value_length_delta`, never raw PII.
- **Input hygiene.** `validate_sbd` strict charset, `sanitize_filename` NFKC + strips path/control chars, 32 KB JSON body cap, Jinja `select_autoescape` on (with a test enforcing it). No dynamic-exec or unsafe-deserialization sinks in package code (confirmed absent: dynamic eval/exec, object-graph deserialization, shell-out, OS command exec). *Orchestrator-verified.*
- **Config subsystem.** `extra="forbid"` on every pydantic model, relative-path + safe-scheme validation, never echoes raw input into errors, thorough cross-field invariants (unique ids, results↔subjects, `public_fields ⊆ fields`).
- **Fail-closed.** No `KVError`/`Exception` handler in `app.py` → KV outage 500s rather than bypassing auth/rate-limit/gates. Prod debug off everywhere except `dev.py`.

---

## Must fix before public launch

### C1 — No rate limit on `/api/admin/login` (credential brute-force) — CRITICAL
`app.py:400-427` calls `perform_login` with **no `check_rate_limit`** — the only public POST without one (captcha/verify/search/shipment-lookup/import all rate-limit). `perform_login` (`login.py:109-196`) has no internal throttle, no per-account attempt cap.
- Password mode (the **default**, `models.py:210`): unlimited guesses against a fixed admin credential.
- OTP mode: 6-digit code (10^6), 5-min TTL, single-use burns on wrong guess — **but** the request step can be replayed to mint fresh codes, enabling high-volume guessing within a window.
- Same `build_app` powers Vercel + Docker prod (`scaffolds/.../api/index.py:26`, `wsgi.py`).
- **Chains with NJ2** (scaffold ships `ADMIN_DEFAULT_PASSWORD=change-me`, no runtime guard) → unauthenticated full super-admin takeover out of the box.
- **Fix:** add `check_rate_limit(kv, 'admin_login', client_id, limit≈5, window=60)` at top of the login route, keyed on **both IP and lowercased email**; add a per-account verify-failure counter in KV that invalidates the OTP challenge after N failures. Add a 429 regression test.
- *2 slices independently flagged (api-endpoints-web-3, auth-rbac-jwt-1); critic elevated to Critical.*

### I2 — Global 32 KB `MAX_CONTENT_LENGTH` breaks bulk shipment import in prod — FUNCTIONAL BLOCKER
`app.py:175` sets `app.config['MAX_CONTENT_LENGTH']=32KB` globally. Werkzeug enforces pre-parse for every request, so `/api/admin/shipments/import` 413s any multi-MB carrier xlsx **before** its own 10 MB override (`app.py:492-494`) and content-length check run — they're dead code. Tests pass only because the fixture is a ~5 KB 2-row workbook. *Empirically reproduced by agent on Flask 3.1.3 / Werkzeug 3.1.8.* Breaks prod (same `build_app`), not just dev.
- **Fix:** drop the app-wide cap; enforce 32 KB inside `_json_body` (`validate_request_size`, already called) and let the import route apply its own 10 MB content-length check. Add an integration test uploading ~1 MB xlsx expecting 200/dry-run.
- *2 slices (api-endpoints-web-2, cli-dev-server-scaffold-1).*

### I3 — Public shipment lookup: no identity factor + not covered by freeze gate → SBD enumeration of PII — SECURITY
`lookup_shipment` (`shipment.py:118-159`) authorizes on format-valid SBD + CAPTCHA + 20/min only. It never reads `name`/DOB/phone and never calls `require_public_lookup`. Contrast `search_student` (`search.py:158-174`) which always requires an identity predicate, and is freeze-gated. SBDs are sequential exam numbers → solve-one-captcha-per-request lets an attacker walk SBDs and harvest each student's shipment status + allowlisted `public_fields` cohort-wide. The docstring **falsely** claims a "name + SBD … same gate as search". An operator "freeze" during embargo also does **not** stop this egress.
- **Fix:** add `require_public_lookup` (or a dedicated shipment gate) to `lookup_shipment`, and require a matching identity factor per `student_search.mode`. Correct the docstring. Tests: freeze→503, correct-SBD/wrong-name→reject.
- *shipment-1 + critic cross-cutting gap.*

### I11 — Docker default = documented-unsafe combo, and `KV_BACKEND` env is INERT — PRODUCTION
`Dockerfile:7` `WEB_CONCURRENCY=2` + `docker-compose.yml:14` `KV_BACKEND=local` → default `docker compose up` runs 2 gunicorn workers over a per-process `threading.Lock` (`local.py:27`) sharing one JSON file → cross-process race loses single-use/rate-limit/denylist writes (only a **log warning** at `factory.py:59-64`, not a hard error). **Worse:** `open_kv` selects the backend from `config.features.kv_backend` (`factory.py:50`), **not** the `KV_BACKEND` env var — `build_app` passes the config object (`app.py:166`) and nothing reads `KV_BACKEND` from env. So the operator's intuitive fix (set `KV_BACKEND=upstash` in `.env`) does nothing; the advertised knob is wired to nothing. *Orchestrator-verified: `factory.py:50`, `app.py:166`, `docker-compose.yml:14`.*
- **Fix:** either make `open_kv` honor a `KV_BACKEND` env override (env wins over config), **or** set compose default `WEB_CONCURRENCY=1` for local KV and document backend as config-only. Add a startup assertion that **errors** (not warns) when workers>1 AND effective backend is local. Fix the `.env.example` comments that imply `KV_BACKEND` is the control.
- *tests-ci-deploy-4 + storage-kv-2 + critic (the "inert env" insight is the novel part).*

### I12 — Scaffold `.env.example` omits all hardening knobs (insecure-by-default for every new operator) — SECURITY/DEPLOY
`scaffolds/default/.env.example` ships only 6 keys; it **omits** `PUBLIC_BASE_URL`, `ALLOWED_ORIGINS`, `TRUST_PROXY_HEADERS`, `FORCE_HSTS` — all documented in the *root* `.env.example`. A scaffolded Vercel deploy therefore defaults to: magic-link/QR URLs built from the spoofable **Host header** (`app.py:133-136` → `request.host_url`) = real magic-link account-takeover vector; **wildcard CORS** (`security.py:14` `DEFAULT_ALLOWED_ORIGINS=('*',)`); no HSTS. The maintainer's own deploy is hardened; downstream operators inherit an insecure template.
- **Fix:** mirror the root `.env.example` hardening keys into the scaffold; consider flipping `DEFAULT_ALLOWED_ORIGINS` off `*` or warning when unset on a non-localhost host; consider refusing `request.host_url` fallback when `VERCEL` env is present and `PUBLIC_BASE_URL` unset.
- *cli-dev-server-scaffold-2 + critic. CORS-wildcard risk is lower because the app is cookieless (JWT in body, no `Allow-Credentials`); the Host-header magic-link poisoning is the real vector.*

---

## Should fix (Important)

| ID | Issue | File | Why it matters |
|----|-------|------|----------------|
| I4 | Draft promotion raises uncaught `IntegrityError` on re-send → rolls back the whole committed import (silent loss of all new history rows) | `bulk_import.py:383-394`; constraint `draft.py:55` | `except` only catches `OperationalError`; re-send is a supported lifecycle. **Data loss.** Fix: drop `status` from the UNIQUE index (partial index on active states), or demote prior `promoted` row, or catch `IntegrityError` per-row. |
| I5 | Result-filter column exclusion hardcoded to literal names, ignores configurable `data_mapping`/`extra_cols` → wrong students selected | `draft.py:182-189` (set at `:185`) | Default `name_col='name'` (not `'full_name'`), `extra_cols` never excluded → `result=GOLD` filter matches non-subject columns. Fix: derive subject set from `{s.db_col for s in config.subjects}`. |
| I6 | Rate limiter is non-atomic get-then-set → burst bypass | `rate_limiter.py:58-73` | Concurrent requests read same counter before any write; effective limit exceeded by up to (concurrency−1)/window. Bounded, not unlimited. Fix: atomic INCR+EXPIRE (add to KV contract like `consume()` was). |
| I7 | `gen-keys` writes `private_key.pem` with default umask (often 0644, world-readable) | `gen_keys.py:52` | The sole QR-signing secret; readable key = forge any "valid" cert. Hardening left to a manual `chmod` users forget. Fix: `os.open(..., 0o600)` atomically; update the printed reminder. |
| I8 | `JWT_SECRET` accepted with no min-length/strength check | `tokens.py:42-54` | Short/dictionary HS256 secret → offline crack from one captured admin JWT → forge `super-admin`. Gated behind operator misconfig. Fix: require ≥32 bytes, raise otherwise; document. |
| I9 | Vietnamese names silently render as missing glyphs when font lacks coverage | `renderer.py:80-92` | *Empirically reproduced:* Latin-only TTF drops tone marks, no error/log → silently wrong name on a Vietnamese PII cert (public student path). Fix: validate font cmap covers locale glyph set at config-load; fail loud. |
| I10 | Production Vercel entrypoint depends on the CLI package, contradicting documented layering | `scaffolds/.../api/index.py:18,26`; `server/__init__.py:1-6` | Docstrings say `server` is "dev-only"; in reality prod = same CLI Flask app. A future "slim CLI for dev" breaks prod. Fix: move `build_app` into core, or correct the docstrings (pick one source of truth). |
| I13 | CSP emitted only for `/admin`; `/` and `/certificate-checker` carry an inert nonce, no CSP | `app.py:709-732` (`:711`) | Two public PII pages reflect user input with zero CSP backstop. **No live XSS sink found today** (all sinks use `textContent`), so defense-in-depth, but the nonce is plumbed and unused. Fix: emit nonce-CSP on all 3 HTML routes; add e2e assert. |

---

## Needs your judgment

- **NJ1 — Admin email + IP forwarded to external GSheet webhook on every login success/failure** (`login.py:78-106` → `activity_log.py:126-155`). Mechanically true (PII leaves trust boundary to Google Sheets). The verifier noted the finding's "inconsistent with the M5 hardening" framing is partly inaccurate (M5 was about record PII, login email is arguably necessary audit context). **Decision:** is admin-email/IP egress to the webhook acceptable for your compliance posture? If not, redact/hash or drop failure-event emails (which may contain typos of real addresses).
- **NJ2 — Scaffold ships `JWT_SECRET=change-me-to-a-long-random-string-32-chars-min` (39 chars → passes the ≥32 guard) + `ADMIN_DEFAULT_PASSWORD=change-me`, no runtime guard rejecting placeholders.** Copy-`.env`-unedited boots a working portal signed with a public-repo secret + a `change-me` super-admin. Documented in SECURITY.md, but **this is the chain that makes C1 critical.** **Decision:** add a runtime guard that refuses to boot on the known placeholder values? (Recommended for a public PII/RBAC portal.)

## Refuted (do not action)
- "`verify_qr` echoes attacker payload even on invalid signature" — refuted (c88). It echoes the *attacker's own* input via `textContent` on the checker page; no data leak, no XSS sink. Not a vuln.

---

## Minor findings (34) — by theme

Full per-item detail (file:line, what/why/fix, verdicts) in the workflow output. Grouped:

- **Rate-limiter / KV robustness:** atomicity (= I6); `RestKV.scan_prefix` unescaped Redis glob metacharacters + COUNT-vs-limit over-fetch + no client `close()`/context-manager + `ttl_seconds<=0` silently persists forever (all `rest.py`; *zero production callers* for scan_prefix — YAGNI candidate); `LocalFileKV` cross-process non-atomicity doc over-claim (= part of I11).
- **engine-pdf hardening:** no off-page/overflow guard on field x/y (`renderer.py:80-92`); template PDF parsed with no size/object bound (operator-supplied, low risk); class-level font cache unbounded in long-lived multi-tenant process; inaccurate "pypdf 7+" comment (installed 6.10.2); template-page mutation-aliasing relies on undocumented `add_page` clone (correct today).
- **ingest hardening:** no size/row/decompression caps in any reader (**readers are NOT wired to any API — operator/CLI-only**, so hardening not active vuln); inner result-name keys not charset-validated; silent duplicate-header last-wins collision (data loss risk); json envelope-keys docstring drift (lists 3, code accepts 4).
- **shipment concurrency:** `draft_add` SELECT-then-INSERT race (uncaught `IntegrityError`, low likelihood); `draft_export` double-export race (SQLite write-locking makes unlikely); **carrier Excel export does not neutralize formula injection** (`=,+,-,@` → active formula on carrier's machine; bounded by admin-controlled ingest); export `Content-Disposition` filename not run through `sanitize_filename` (carrier key un-validated config).
- **auth (defense-in-depth):** user-enumeration timing claim inaccurate (real users incur synchronous email round-trip; decoy doesn't → latency oracle remains); `verify_admin_token` accepts missing `sub/email/iat/exp` claims (not exploitable — secret required — but degrades audit integrity).
- **crypto:** TTL-only revocation, no per-cert deny path (by design for public certs; document the key-rotation cost for mis-issuance).
- **architecture/quality:** duplicate `_iso_now` imported cross-module via private symbol (`bulk_import`/`draft`/`repository`); `build_app` 734-LOC monolith (genuine split candidate → Blueprints); inconsistent dataclass→JSON serialization (asdict vs hand-rolled vs `_to_jsonable`) → API drift risk; dead `_ = FIXED_COLUMNS` lint-placation; `bulk_import` full-table phone-index scan (won't scale). `config/models.py` (495) and `api/search.py` (225) exceed the 200-LOC guideline but are cohesive — leave; the two shipment files + `app.py` are the real split candidates.
- **CI/deploy:** no `--cov-fail-under` gate despite pytest-cov declared; CI ruff lints `packages`/`scripts` but `build-examples.yml` runs un-linted `examples/` (B007 at `prepare_demo.py:48`); compose healthcheck POSTs rate-limited `/api/captcha` (writes KV every 30s) instead of the dependency-free `/health` the Dockerfile already uses.

---

## Recommendations (process)

1. **Add the two missing rate-limit + identity-parity tests** — both gaps (C1, I3) were invisible because tests assert the controls only where they already exist (CSP on `/admin`, identity on search). Test the *absence* paths.
2. **Make insecure defaults loud:** boot-time guards for placeholder secrets (NJ2), workers>1+local-KV (I11), and scaffold env parity (I12). Posture currently lives in the maintainer's head + root config, not in shipped defaults.
3. **Add a `--cov-fail-under` gate** on security paths (consume/RBAC/rate-limit) so refactors can't silently drop coverage.
4. **Pick one source of truth** for the dev-vs-prod runtime story (I10) and the KV backend selection (I11).

---

## Assessment

**Ready to merge / deploy publicly? — With fixes (Must-fix C1, I2, I3, I11, I12 + decide NJ2).**

The core is well-engineered and the security primitives are correct; there are **no injection/IDOR/crypto/auth-logic vulnerabilities** in the handler layer. The blocking risk is a cluster of *seam* and *default-configuration* gaps that surface precisely on a real public deployment: the one unthrottled credential endpoint, two PII surfaces governed inconsistently, and a scaffold/Docker default posture weaker than the maintainer's own. Address those plus the 32 KB functional blocker and this is a solid v1.x.

---

## Open questions

1. **NJ2:** Add a runtime guard rejecting placeholder `JWT_SECRET`/`ADMIN_DEFAULT_PASSWORD`? (Recommended.)
2. **NJ1:** Is admin-email/IP egress to the GSheet webhook acceptable, or should login events be redacted?
3. **I3:** Is SBD-only shipment lookup an intentional product decision (the `models.py:347-353` comment hints it might be)? If yes, document the accepted enumeration risk; if no, add the identity factor.
4. **I11:** Should `KV_BACKEND` env override config, or should backend stay config-only (and the env knob be removed from docs/compose)?
5. **Scope:** Do you want me to implement the Must-fix set now (and in what order), or hand this to the planner for a phased fix plan?
