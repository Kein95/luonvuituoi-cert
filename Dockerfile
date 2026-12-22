# Base image pinned by digest (python:3.11-slim).
FROM python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535 AS builder

ENV PIP_NO_CACHE_DIR=1

WORKDIR /app

# Build-only toolchain: compiled dependencies (and anything without a wheel)
# need these; they never enter the runtime image.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libjpeg-dev zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Install engine + CLI + pinned gunicorn into an isolated venv. CLI package
# pulls in luonvuitoi-cert as a transitive dep, so one install covers both.
COPY packages/core /app/_build/core
COPY packages/cli /app/_build/cli
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install /app/_build/core /app/_build/cli gunicorn==27.0.1 \
    && rm -rf /app/_build

# Runtime stage: no build toolchain, no curl, no pip cache.
FROM python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535

# WEB_CONCURRENCY defaults to 1: the default KV backend is 'local', which is
# only single-process safe. Running >1 worker requires a REST KV backend
# (KV_BACKEND=upstash|vercel-kv) — open_kv() hard-errors on local + multi-worker.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PROJECT_ROOT=/app/project \
    WEB_CONCURRENCY=1 \
    PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

# Placeholder so cold-starts don't crash before a volume is mounted.
RUN mkdir -p /app/project/data

# Real WSGI entrypoint committed to the repo; no more printf shim drift.
COPY wsgi.py /app/wsgi.py

# Run as a non-root user. Create /app writable dir for pycache under the user.
RUN groupadd --system app && useradd --system --gid app --home /app --no-create-home app \
    && chown -R app:app /app
USER app

EXPOSE 8000
# M4: /health is a cheap, dependency-free probe — no KV write, no rate-limit
# impact, no attack surface. Replaces the POST /api/captcha probe. curl is not
# in the runtime image, so probe with Python's stdlib.
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1

CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:8000 --workers ${WEB_CONCURRENCY:-1} --timeout 60 --access-logfile - wsgi:app"]
