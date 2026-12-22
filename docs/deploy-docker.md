# Deploy with Docker

Self-host when you want persistent SQLite instead of the Vercel `/tmp` dance, or when your deployment target doesn't have a serverless Python runtime.

## The bundled image

The repo root ships a `Dockerfile` that installs the core engine + gunicorn and serves the Flask app on port 8000. It is fine for small-org production: the default single gunicorn worker handles ~30 req/s on cheap hardware.

```bash
docker build -t my-portal:latest .
```

## Runtime

```bash
docker run --rm -p 8000:8000 \
  -e CERT_ENV=production \
  -e JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -e ADMIN_DEFAULT_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(24))')" \
  -e PUBLIC_BASE_URL="https://mycerts.example" \
  -e ALLOWED_ORIGINS="https://mycerts.example" \
  -e TRUST_PROXY_HEADERS=1 \
  -e FORCE_HSTS=1 \
  -v "$(pwd)/data:/app/project/data" \
  -v "$(pwd)/private_key.pem:/app/project/private_key.pem:ro" \
  my-portal:latest
```

### Env checklist

| Name | Why |
|------|-----|
| `CERT_ENV` | Set to `production` for a deploy. The boot guard then refuses to start on placeholder/short `JWT_SECRET`, placeholder `ADMIN_DEFAULT_PASSWORD`, or debug env vars, listing every violated setting. |
| `JWT_SECRET` | Required. At least 32 bytes; no ephemeral fallback. |
| `ADMIN_DEFAULT_PASSWORD` | Must not be the shipped `change-me` placeholder in production. |
| `PUBLIC_BASE_URL` | Pins magic-link + QR URLs. |
| `ALLOWED_ORIGINS` | CORS whitelist; scope down from `*` once the front-end origin is known. |
| `TRUST_PROXY_HEADERS=1` | Enable only when the Nginx/Caddy reverse proxy below is in place. Without a proxy rewriting `X-Forwarded-For`, leave at `0`; otherwise clients can spoof their IP and bypass rate limits. |
| `FORCE_HSTS=1` | Enable once the reverse proxy terminates TLS. |
| `WEB_CONCURRENCY` | Defaults to `1` (see `Dockerfile`). With `KV_BACKEND=local`, startup raises when `WEB_CONCURRENCY > 1` because the local file KV is not cross-process safe; switch to `upstash` or `vercel-kv` before scaling workers. |
| `GSHEET_WEBHOOK_URL` | Optional. Must be `https://…`. |

### Mounted volumes

- `data/`: persistent SQLite plus optional local KV store survives container restarts.
- `private_key.pem`: the QR signing key. Never bake this into the image.

### Container user

The image runs as non-root `app:app` (system UID/GID). If you bind-mount
`data/` from the host, ensure the directory is writable by that UID
(`chown $(id -u):$(id -g) data/` on the host works because the Docker
daemon maps host UIDs 1:1 by default).

## Healthcheck

`/health` returns `{"ok": true}` with no KV write, no DB read, no rate-limit
interaction. Dockerfile + compose healthcheck probes it every 30s.

## docker-compose

`docker-compose.yml` in the repo root is a reasonable starting point. Drop a `.env` alongside it and run `docker compose up -d`. Mount the project directory (config + templates + fonts) under `/app/project`; the entrypoint reads `cert.config.json` from there.

## Behind a reverse proxy

Gunicorn speaks plain HTTP; put Caddy or Nginx in front to terminate TLS. The
Nginx snippet below stays valid only together with `TRUST_PROXY_HEADERS=1`:
when it is set the app installs Werkzeug's `ProxyFix(x_for=1)`, which trusts
only the rightmost `X-Forwarded-For` entry — the hop appended by
`$proxy_add_x_forwarded_for` for the connecting client — and keys rate limits
and audit IPs on that address. Client-supplied entries to the left are ignored.
Without `TRUST_PROXY_HEADERS=1` the limiter keys on the proxy's own address (one
shared bucket). Never set the flag when the app is reachable directly: a direct
client could forge the rightmost entry.

```nginx
location / {
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_pass http://127.0.0.1:8000;
}
```

## Backups

Stop the container (or use SQLite's `.backup` command against a live DB), tar up `data/`, and ship it somewhere off-host. The DB is the only stateful artifact.

## Scaling

The default container runs one gunicorn worker; adding workers shares nothing in memory. Keep `WEB_CONCURRENCY=1` with `KV_BACKEND=local`. If you scale out, switch to a shared KV backend (`upstash` or `vercel-kv`) and set `ALLOWED_ORIGINS` accordingly:

- Rate limits + single-use CAPTCHA/OTP/magic-link tokens live in the configured KV backend; `local` is single-process only.
- SQLite writes serialize per database file, which is adequate for sub-second admin edits in one worker; do not point multiple containers at the same SQLite file on a network filesystem.
- The FontRegistry is per-process, so extra workers just re-register fonts on first request.

If you outgrow SQLite (~hundreds of writes/sec), swap the data layer to Postgres. The repository pattern in `luonvuitoi_cert.storage` is a small target for a new backend.
