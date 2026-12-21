"""``lvt-cert ingest`` loads a roster file into the project SQLite database.

Reads an Excel (``.xlsx`` / ``.xlsm``), CSV, or JSON roster using the same
readers as the core ``luonvuitoi_cert.ingest`` package, validates each row,
and upserts by SBD (``data_mapping.sbd_col``) into the round's table.

Default mode is an idempotent upsert: re-running the same file reports zero
adds / zero updates. ``--dry-run`` prints the diff report without creating or
touching the DB. ``--replace`` wipes the round table and re-inserts the file,
printing exact before/after counts; it refuses to run when the file has
invalid rows, and the output prints a backup reminder. Any invalid row makes
the command exit non-zero (valid rows are still applied in non-dry-run mode).
"""

from __future__ import annotations

from pathlib import Path

import typer

from luonvuitoi_cert_cli.commands._roster import load_roster_rows


def _echo_plan(plan, db_path: Path, max_reasons: int) -> None:  # type: ignore[no-untyped-def]
    typer.echo(f"Roster ingest plan: round={plan.round_id!r} table={plan.table!r}")
    typer.echo(f"  db:           {db_path}")
    typer.echo(f"  rows in file: {plan.rows_in_file}")
    typer.echo(f"  to add:       {plan.to_add}")
    typer.echo(f"  to update:    {plan.to_update}")
    typer.echo(f"  unchanged:    {plan.unchanged}")
    typer.echo(f"  invalid rows: {plan.invalid}")
    if plan.updates and max_reasons > 0:
        shown = plan.updates[:max_reasons]
        typer.echo(f"  updates (showing {len(shown)} of {len(plan.updates)}):")
        for update in shown:
            cols = ", ".join(sorted(update.changes))
            typer.echo(f"    - row {update.row} sbd={update.sbd!r}: {cols}")
        extra = len(plan.updates) - len(shown)
        if extra > 0:
            typer.echo(f"    ... and {extra} more updated row(s)")
    if plan.issues and max_reasons > 0:
        shown = plan.issues[:max_reasons]
        typer.echo(f"  invalid row reasons (showing {len(shown)} of {len(plan.issues)}):")
        for issue in shown:
            sbd = f" sbd={issue.sbd!r}" if issue.sbd else ""
            typer.echo(f"    - row {issue.row}{sbd}: {issue.reason}")
        extra = len(plan.issues) - len(shown)
        if extra > 0:
            typer.echo(f"    ... and {extra} more invalid row(s)")


def ingest(
    file_path: Path = typer.Argument(..., help="Roster file (.xlsx, .xlsm, .csv, .json)."),
    round_id: str = typer.Option("main", "--round", "-r", help="Round id in config.rounds."),
    config_path: Path = typer.Option(Path("cert.config.json"), "--config", "-c"),
    db_path: Path | None = typer.Option(
        None,
        "--db",
        help="SQLite DB path. Defaults to data/<project.slug>.db next to the config file.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print the diff report; write nothing (not even an empty DB)."
    ),
    replace: bool = typer.Option(
        False,
        "--replace",
        help="Delete all existing rows for the round, then insert the file's valid rows.",
    ),
    max_reasons: int = typer.Option(
        10, "--max-reasons", "-n", min=0, help="Show at most this many invalid-row/update reasons."
    ),
) -> None:
    from luonvuitoi_cert.config import load_config
    from luonvuitoi_cert.ingest import IngestError, apply_ingest_plan, plan_ingest

    config_file = config_path.expanduser().resolve()
    try:
        config = load_config(config_file)
    except Exception as e:  # noqa: BLE001
        typer.echo(f"ERR: can't load config {config_file}: {e}")
        raise typer.Exit(code=1) from e

    resolved_db = (
        db_path.expanduser()
        if db_path is not None
        else config_file.parent / "data" / f"{config.project.slug}.db"
    ).resolve()
    try:
        rows = load_roster_rows(file_path.expanduser().resolve())
        plan = plan_ingest(config, resolved_db, round_id, rows)
    except IngestError as e:
        typer.echo(f"ERR: {e}")
        raise typer.Exit(code=1) from e

    _echo_plan(plan, resolved_db, max_reasons)

    if dry_run:
        if replace:
            typer.echo(
                f"Replace plan: would delete {plan.before_count} existing row(s) and insert "
                f"{plan.valid} valid row(s) (before={plan.before_count}, after={plan.valid})."
            )
        else:
            typer.echo(f"Upsert plan: before={plan.before_count}, after={plan.before_count + plan.to_add}.")
        typer.echo("Dry run: no changes written.")
        if plan.invalid:
            typer.echo(f"ERR: {plan.invalid} invalid row(s) found; fix them before applying.")
            raise typer.Exit(code=1)
        return

    if replace:
        if plan.invalid:
            typer.echo(
                f"ERR: refusing --replace with {plan.invalid} invalid row(s) in the file; "
                "fix them first. Nothing was changed."
            )
            raise typer.Exit(code=1)
        typer.echo(
            f"Backup note: copy {resolved_db} to a safe location "
            f"(e.g. {resolved_db}.bak) before running --replace."
        )
        try:
            result = apply_ingest_plan(config, resolved_db, plan, replace=True)
        except IngestError as e:
            typer.echo(f"ERR: {e}")
            raise typer.Exit(code=1) from e
        typer.echo(
            f"Replace applied: before={result.before} deleted={result.deleted} "
            f"inserted={result.inserted} after={result.after}."
        )
        return

    try:
        result = apply_ingest_plan(config, resolved_db, plan, replace=False)
    except IngestError as e:
        typer.echo(f"ERR: {e}")
        raise typer.Exit(code=1) from e

    typer.echo(
        f"Applied: added={result.inserted} updated={result.updated} "
        f"unchanged={result.unchanged} invalid={plan.invalid}."
    )
    typer.echo(f"Row count in {plan.table!r}: before={result.before} after={result.after}.")
    if plan.invalid:
        typer.echo(
            f"ERR: {plan.invalid} invalid row(s) were skipped; valid rows were applied. "
            "Fix the invalid rows and re-run."
        )
        raise typer.Exit(code=1)
