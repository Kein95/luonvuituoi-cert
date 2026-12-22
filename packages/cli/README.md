# luonvuitoi-cert-cli

`lvt-cert` (also installed as `luonvuitoi-cert`) scaffolds, populates, and runs
[LUONVUITUOI-CERT](https://github.com/Kein95/luonvuituoi-cert) certificate
portals. The CLI is a thin Typer layer over the pure handlers in
`luonvuitoi-cert`.

## Install

```bash
pip install luonvuitoi-cert-cli
```

For local development of the toolkit itself, install both packages editable:

```bash
pip install -e ./packages/core[dev] -e ./packages/cli
```

## Typical workflow

```bash
lvt-cert init ./my-portal --slug my-portal --non-interactive
cd my-portal
lvt-cert gen-keys                      # QR signing keypair (private key 0600)
lvt-cert seed --count 25 --seed 42     # synthetic demo roster: data/students.xlsx
lvt-cert ingest data/students.xlsx --dry-run
lvt-cert ingest data/students.xlsx
lvt-cert dev                           # http://127.0.0.1:5000
```

The committed config is validated by `CertConfig` at `init` time. The scaffold
ships SIL OFL fonts (Pinyon Script + Lora) that cover Vietnamese; replace the
generated `cert.config.json`, templates, and fonts with the real project before
deploying. Configured fonts must cover the locale alphabet or boot/render is
refused; see [quickstart](https://kein95.github.io/luonvuituoi-cert/quickstart/)
and [season rollout](https://kein95.github.io/luonvuituoi-cert/season-rollout/).

## Commands

| Command | Purpose |
|---------|---------|
| `lvt-cert init <path>` | Scaffold a new project from the bundled skeleton. `--name`, `--slug` (kebab-case), `--locale en\|vi`, `--non-interactive`. Refuses to write into a non-empty target. |
| `lvt-cert gen-keys` | Generate `private_key.pem` + `public_key.pem` for RSA-PSS QR signing. `--out`, `--key-size` (default 2048), `--force`. The private key is created with mode `0600` (where supported). |
| `lvt-cert seed` | Generate deterministic fake students with Faker into an Excel roster matching `data_mapping`. `--count`, `--locale`, `--output`, `--config`, `--seed`. Synthetic data only. |
| `lvt-cert ingest <file>` | Load an Excel/CSV/JSON roster into SQLite with validation, idempotent upsert by SBD, optional diff-only dry run, and exact-count replace. See below. |
| `lvt-cert import-shipments <file>` | Bulk-import a carrier Excel/CSV export into `shipment_history`. Dry run by default; pass `--commit` to write. `--carrier`, `--round`, `--json`, `--config`, `--db`. Requires a `features.shipment.import.profiles.<carrier>` profile. |
| `lvt-cert shipment draft add\|list\|cancel` | Manage carrier shipment drafts; requires an admin token (`--token` or `LVT_ADMIN_TOKEN`) and `JWT_SECRET`. |
| `lvt-cert shipment export` | Export selected drafts as a carrier-ready Excel file and hard-lock them as `exported`. |
| `lvt-cert dev` | Run the Flask app locally with `build_app()`. `--host` (default `127.0.0.1`), `--port` (default `5000`), `--config`, `--root`, `--debug`. |

Run `lvt-cert <command> --help` for all options.

## `lvt-cert ingest`

`ingest` reuses the core readers (`luonvuitoi_cert.ingest.read_excel`,
`read_csv`, `read_json`) and supports `.xlsx`, `.xlsm`, `.csv`, and `.json`
(a list of row objects or an object with a `rows` list keyed by your mapped
column names).

```bash
lvt-cert ingest data/students.xlsx
lvt-cert ingest data/students.xlsx --dry-run
lvt-cert ingest data/students.xlsx --replace
```

- **Default (idempotent upsert)** keyed on `data_mapping.sbd_col`: re-running
  the same file adds nothing and reports zero changes. Changed fields update
  the existing row; unchanged rows are untouched.
- **`--dry-run`** prints the plan (`to add`, `to update`, `unchanged`,
  `invalid rows`, plus the first `--max-reasons` update/invalid details) and
  writes nothing — it does not even create an empty SQLite file.
- **`--replace`** deletes all existing rows in the round table and inserts the
  file's valid rows. The command prints a backup reminder and exact counts:
  `before=<n> deleted=<n> inserted=<n> after=<n>`. It refuses to run when the
  file contains any invalid row, and it does not create a backup itself — copy
  the DB first.
- **Validation** runs before any write and reports row-level reasons (missing
  or malformed SBD, duplicates within the file). Valid rows are still applied
  in normal mode, but the command exits non-zero when any row is invalid.
- **Options**: `--round` (default `main`), `--config` (default
  `cert.config.json`), `--db` (default `data/<project.slug>.db` next to the
  config), `--max-reasons` (default 10, `0` hides detail lists).

Exit codes: `0` clean run; `1` config/read failure, invalid rows, or refused
`--replace`; `2` unsupported file suffix / bad CLI usage.

## Environment and safety

- `lvt-cert dev` uses the same `build_app()` as Docker and `wsgi.py`. Set
  `JWT_SECRET` (at least 32 bytes), a non-placeholder `ADMIN_DEFAULT_PASSWORD`,
  and leave `CERT_DEBUG` / `FLASK_DEBUG` / `DEBUG` off.
- In production mode (`CERT_ENV=production`, or `VERCEL_ENV=production` on
  Vercel), the app refuses to boot if those insecure defaults are present and
  lists every violation. Development mode only logs warnings.
- Use `lvt-cert seed` or other synthetic data in tests and demos. Never commit
  real student names, SBDs, or rosters (see the repo `CONTRIBUTING.md`).

## Related docs

- [Quickstart](https://kein95.github.io/luonvuituoi-cert/quickstart/)
- [Configuration reference](https://kein95.github.io/luonvuituoi-cert/config-reference/)
- [Season rollout checklist (VI)](https://kein95.github.io/luonvuituoi-cert/season-rollout/)
- [Deploy with Docker](https://kein95.github.io/luonvuituoi-cert/deploy-docker/)
