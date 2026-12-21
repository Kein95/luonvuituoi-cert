"""Turn raw source rows into SQLite inserts for a single round.

Usage:

.. code-block:: python

    rows = read_excel(xlsx_path)
    result = ingest_rows(config, db_path, round_id="main", rows=rows)
    print(result.summary())

The orchestrator owns three concerns:

1. **Schema bootstrap**: calls :func:`build_schema` and runs the generated
   ``CREATE TABLE IF NOT EXISTS`` statements idempotently.
2. **Column projection**: drops source columns the config doesn't declare;
   fills missing declared columns with the empty string.
3. **Duplicate policy**: ``warn`` (default, records dup as a warning and
   keeps the first), ``skip`` (silent), or ``replace`` (overwrite).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from luonvuitoi_cert.api.security import SecurityError, clean_sbd, validate_sbd
from luonvuitoi_cert.config import CertConfig
from luonvuitoi_cert.ingest.base import IngestError, IngestResult
from luonvuitoi_cert.storage.sqlite_schema import build_schema

DuplicatePolicy = Literal["warn", "skip", "replace"]


@dataclass(slots=True)
class RowIssue:
    """One source row that failed validation, with a human-readable reason."""

    row: int
    sbd: str
    reason: str


@dataclass(slots=True)
class PlannedAddition:
    row: int
    sbd: str
    values: dict[str, str]


@dataclass(slots=True)
class PlannedUpdate:
    row: int
    sbd: str
    changes: dict[str, str]


@dataclass(slots=True)
class IngestPlan:
    """Diff between a source roster and the current roster table.

    ``source_rows`` holds every valid projected row (needed by ``--replace``);
    ``additions`` / ``updates`` split the subset that changes the DB.
    """

    round_id: str
    table: str
    rows_in_file: int
    before_count: int
    source_rows: list[PlannedAddition] = field(default_factory=list)
    additions: list[PlannedAddition] = field(default_factory=list)
    updates: list[PlannedUpdate] = field(default_factory=list)
    unchanged: int = 0
    issues: list[RowIssue] = field(default_factory=list)

    @property
    def to_add(self) -> int:
        return len(self.additions)

    @property
    def to_update(self) -> int:
        return len(self.updates)

    @property
    def invalid(self) -> int:
        return len(self.issues)

    @property
    def valid(self) -> int:
        return len(self.source_rows)


@dataclass(slots=True)
class IngestApplyResult:
    before: int
    after: int
    inserted: int
    updated: int
    unchanged: int
    deleted: int
    replaced: bool


def _coerce(value: Any) -> str:
    """Stringify a source-row cell without dropping falsy-but-meaningful values.

    The previous ``str(v or "")`` idiom swallowed ``0`` / ``False`` / ``0.0``,
    real data when the column is a score or a boolean flag. Only ``None`` is
    skipped; everything else is preserved as a stripped string.
    """
    if value is None:
        return ""
    return str(value).strip()


def _target_columns(config: CertConfig) -> list[str]:
    """Ordered list of column names expected in the DB, identical across rounds."""
    tables = build_schema(config)
    return [c.name for c in tables[0].columns]


def _find_round_table(config: CertConfig, round_id: str) -> str:
    for r in config.rounds:
        if r.id == round_id:
            return r.table
    raise IngestError(
        f"round_id {round_id!r} not found in config.rounds (available: {[r.id for r in config.rounds]})"
    )


def _apply_schema(conn: sqlite3.Connection, config: CertConfig) -> None:
    for t in build_schema(config):
        conn.execute(t.create_sql())
        conn.execute(t.unique_index_sql())


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table,),
    ).fetchone()
    return row is not None


def _count_rows(conn: sqlite3.Connection, table: str) -> int:
    row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    return int(row[0]) if row else 0


def _read_existing_roster(db_path: Path, table: str, sbd_col: str) -> dict[str, dict[str, str]]:
    """Read existing rows without creating or modifying the SQLite file.

    A dry-run against a missing DB must write nothing (not even an empty DB
    file), so callers check existence first and open read-only via URI.
    """
    if not db_path.exists():
        return {}
    uri = f"file:{quote(db_path.resolve().as_posix(), safe='/:')}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as conn:
            if not _table_exists(conn, table):
                return {}
            conn.row_factory = sqlite3.Row
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
    except sqlite3.DatabaseError as e:
        raise IngestError(f"cannot read existing database {db_path}: {e}") from e
    existing: dict[str, dict[str, str]] = {}
    for row in rows:
        # sqlite3.Row iterates cell values; .keys() is required to get column names.
        record = {key: ("" if row[key] is None else str(row[key])) for key in row.keys()}  # noqa: SIM118
        existing[record.get(sbd_col, "")] = record
    return existing


def plan_ingest(
    config: CertConfig,
    db_path: str | Path,
    round_id: str,
    rows: Iterable[Mapping[str, object]],
) -> IngestPlan:
    """Build a side-effect-free diff between ``rows`` and the round table.

    Validation is row-level: a missing/invalid SBD, or a duplicate SBD inside
    the same file, is recorded in ``issues`` and the row is skipped. Valid
    rows are projected through the same schema columns as :func:`ingest_rows`.
    """
    table = _find_round_table(config, round_id)
    columns = _target_columns(config)
    sbd_col = config.data_mapping.sbd_col
    source = list(rows)
    path = Path(db_path).expanduser().resolve()
    existing = _read_existing_roster(path, table, sbd_col)
    plan = IngestPlan(
        round_id=round_id,
        table=table,
        rows_in_file=len(source),
        before_count=len(existing),
    )
    seen: dict[str, int] = {}
    for idx, row in enumerate(source, start=1):
        raw_sbd = clean_sbd(row.get(sbd_col))
        if not raw_sbd:
            plan.issues.append(RowIssue(row=idx, sbd="", reason=f"missing {sbd_col!r}"))
            continue
        try:
            sbd = validate_sbd(raw_sbd)
        except SecurityError as e:
            plan.issues.append(RowIssue(row=idx, sbd=raw_sbd, reason=str(e)))
            continue
        first_row = seen.get(sbd)
        if first_row is not None:
            plan.issues.append(
                RowIssue(
                    row=idx,
                    sbd=sbd,
                    reason=f"duplicate {sbd_col} in file (first seen at row {first_row})",
                )
            )
            continue
        seen[sbd] = idx
        values = {col: _coerce(row.get(col)) for col in columns}
        values[sbd_col] = sbd
        hit = PlannedAddition(row=idx, sbd=sbd, values=values)
        plan.source_rows.append(hit)
        current = existing.get(sbd)
        if current is None:
            plan.additions.append(hit)
            continue
        changes = {
            col: value for col, value in values.items() if col != sbd_col and current.get(col, "") != value
        }
        if changes:
            plan.updates.append(PlannedUpdate(row=idx, sbd=sbd, changes=changes))
        else:
            plan.unchanged += 1
    return plan


def apply_ingest_plan(
    config: CertConfig,
    db_path: str | Path,
    plan: IngestPlan,
    *,
    replace: bool = False,
) -> IngestApplyResult:
    """Apply a plan built by :func:`plan_ingest`.

    Default mode upserts additions (a concurrent insert of the same SBD hits
    the unique constraint and is converged into an UPDATE instead of failing)
    and updates only changed columns for existing rows. ``replace`` deletes
    every existing row in the round table before inserting all valid source
    rows, and refuses to run when the plan contains invalid rows so a partial
    file can't wipe a good roster.
    """
    table = _find_round_table(config, plan.round_id)
    if table != plan.table:
        raise IngestError(f"plan targets table {plan.table!r} but round {plan.round_id!r} maps to {table!r}")
    if replace and plan.invalid:
        raise IngestError(
            f"refusing --replace: {plan.invalid} invalid row(s) in the source file; fix them first"
        )
    columns = _target_columns(config)
    sbd_col = config.data_mapping.sbd_col
    other_cols = [c for c in columns if c != sbd_col]
    quoted_cols = ", ".join(f'"{c}"' for c in columns)
    placeholders = ", ".join(["?"] * len(columns))
    insert_sql = f'INSERT INTO "{table}" ({quoted_cols}) VALUES ({placeholders})'

    path = Path(db_path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(str(path), timeout=30.0)) as conn, conn:
            _apply_schema(conn, config)
            before = _count_rows(conn, table)
            if replace:
                conn.execute(f'DELETE FROM "{table}"')
                for source_row in plan.source_rows:
                    conn.execute(insert_sql, [source_row.values[c] for c in columns])
                after = _count_rows(conn, table)
                if after != len(plan.source_rows):
                    raise IngestError(
                        f"replace parity check failed: inserted {len(plan.source_rows)} but table has {after}"
                    )
                return IngestApplyResult(
                    before=before,
                    after=after,
                    inserted=len(plan.source_rows),
                    updated=0,
                    unchanged=0,
                    deleted=before,
                    replaced=True,
                )
            set_all = ", ".join(f'"{c}" = ?' for c in other_cols)
            for addition in plan.additions:
                try:
                    conn.execute(insert_sql, [addition.values[c] for c in columns])
                except sqlite3.IntegrityError:
                    # Another writer inserted the same student between plan
                    # and apply: converge on one row instead of failing.
                    conn.execute(
                        f'UPDATE "{table}" SET {set_all} WHERE "{sbd_col}" = ?',
                        [addition.values[c] for c in other_cols] + [addition.sbd],
                    )
            for update in plan.updates:
                assignments = ", ".join(f'"{c}" = ?' for c in update.changes)
                conn.execute(
                    f'UPDATE "{table}" SET {assignments} WHERE "{sbd_col}" = ?',
                    [*update.changes.values(), update.sbd],
                )
            after = _count_rows(conn, table)
    except sqlite3.Error as e:
        raise IngestError(f"database write failed: {e}") from e
    return IngestApplyResult(
        before=before,
        after=after,
        inserted=len(plan.additions),
        updated=len(plan.updates),
        unchanged=plan.unchanged,
        deleted=0,
        replaced=False,
    )


def ingest_rows(
    config: CertConfig,
    db_path: str | Path,
    round_id: str,
    rows: Iterable[dict[str, object]],
    *,
    on_duplicate: DuplicatePolicy = "warn",
) -> IngestResult:
    """Insert ``rows`` into the round's table, honoring ``on_duplicate`` policy."""
    table = _find_round_table(config, round_id)
    columns = _target_columns(config)
    sbd_col = config.data_mapping.sbd_col
    placeholders = ", ".join(["?"] * len(columns))
    quoted_cols = ", ".join(f'"{c}"' for c in columns)

    if on_duplicate == "replace":
        sql = f'INSERT OR REPLACE INTO "{table}" ({quoted_cols}) VALUES ({placeholders})'
    else:
        sql = f'INSERT OR IGNORE INTO "{table}" ({quoted_cols}) VALUES ({placeholders})'

    result = IngestResult()
    db_path = Path(db_path).expanduser().resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    # ``closing`` guarantees conn.close() runs on exit; the inner ``with conn``
    # context commits on success / rolls back on exception.
    with closing(sqlite3.connect(str(db_path))) as conn, conn:
        _apply_schema(conn, config)
        for idx, row in enumerate(rows, start=1):
            sbd = _coerce(row.get(sbd_col))
            if not sbd:
                result.rows_skipped += 1
                result.warn(f"row #{idx} missing {sbd_col!r}; skipped")
                continue
            values = [sbd] + [_coerce(row.get(c)) for c in columns[1:]]
            before = conn.total_changes
            conn.execute(sql, values)
            if conn.total_changes == before and on_duplicate != "replace":
                # INSERT OR IGNORE no-op → duplicate SBD
                result.rows_skipped += 1
                if on_duplicate == "warn":
                    result.warn(f"duplicate {sbd_col}={sbd!r} at row #{idx}; kept first entry")
                continue
            result.rows_inserted += 1
    return result
