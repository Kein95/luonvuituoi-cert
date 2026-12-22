# {{ project_name }}

A certificate portal scaffolded by [`lvt-cert init`](https://github.com/Kein95/luonvuituoi-cert).

## Quickstart

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # fill in JWT_SECRET + ADMIN_DEFAULT_PASSWORD
lvt-cert gen-keys           # RSA keypair for QR signing (only needed if QR is enabled)
lvt-cert seed               # generate 10 fake students into data/students.xlsx
lvt-cert dev                # local dev server at http://localhost:5000
```

## Structure

- `cert.config.json`: the single source of truth (project name, rounds, subjects, layout, features).
- `templates/`: your certificate PDF template(s). Each page corresponds to one (subject, result) cell per `cert.config.json#results`.
- `assets/fonts/`: bundled SIL OFL fonts (Pinyon Script for `script`, Lora for `serif`) with their licences and provenance README; both cover Vietnamese. `cert.config.json#fonts` points here.
- `data/`: SQLite + ingested Excel data lives here.
- `api/`: Vercel-compatible serverless entrypoints (see the deploy guide).

## Next steps

- Add your certificate template to `templates/` and update `cert.config.json#rounds[*].pdf` + `layout.fields` coordinates.
- Ingest your real roster (Excel/CSV/JSON): `lvt-cert ingest path/to/your.xlsx --dry-run` first, then `lvt-cert ingest path/to/your.xlsx` (idempotent upsert by SBD; `--replace` requires a clean file and a backup first).
- Deploy: `vercel deploy` (after customizing `vercel.json`) or build the Docker image.
