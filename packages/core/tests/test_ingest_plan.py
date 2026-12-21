"""Tests for diff-based roster ingest planning, apply, idempotency and races."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from luonvuitoi_cert.config import CertConfig
from luonvuitoi_cert.ingest import (
    IngestError,
    apply_ingest_plan,
    ingest_rows,
    plan_ingest,
)


def _cfg() -> CertConfig:
    return CertConfig.model_validate(
        {
            "project": {"name": "T", "slug": "t"},
            "rounds": [{"id": "main", "label": "M", "table": "students", "pdf": "t.pdf"}],
            "subjects": [{"code": "S", "en": "Science", "db_col": "science_result"}],
            "results": {"S": {"GOLD": 1}},
            "data_mapping": {
                "sbd_col": "sbd",
                "name_col": "full_name",
                "school_col": "school",
                "extra_cols": ["province"],
            },
            "layout": {
                "page_size": [100, 100],
                "fields": {"n": {"x": 0, "y": 0, "font": "f", "size": 10, "align": "left"}},
            },
            "fonts": {"f": "f.ttf"},
        }
    )


def _fetch(db: Path, table: str = "students") -> list[dict]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()]
    conn.close()
    return rows


def test_plan_against_missing_db_writes_nothing(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "nested" / "missing.db"
    plan = plan_ingest(cfg, db, "main", [{"sbd": "001", "full_name": "Alice"}])
    assert plan.before_count == 0
    assert plan.to_add == 1
    assert not db.exists()
    assert not db.parent.exists()


def test_plan_apply_second_run_is_idempotent(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "r.db"
    row = {"sbd": "001", "full_name": "Alice", "school": "A", "province": "X", "science_result": "GOLD"}
    first = plan_ingest(cfg, db, "main", [row])
    applied = apply_ingest_plan(cfg, db, first)
    assert (applied.before, applied.after, applied.inserted, applied.updated) == (0, 1, 1, 0)

    second = plan_ingest(cfg, db, "main", [row])
    assert (second.before_count, second.to_add, second.to_update, second.unchanged) == (1, 0, 0, 1)
    again = apply_ingest_plan(cfg, db, second)
    assert (again.before, again.after, again.inserted, again.updated, again.unchanged) == (1, 1, 0, 0, 1)
    assert len(_fetch(db)) == 1


def test_plan_updates_changed_fields_only(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "r.db"
    base = {"sbd": "001", "full_name": "Alice", "school": "A", "province": "X", "science_result": "GOLD"}
    apply_ingest_plan(cfg, db, plan_ingest(cfg, db, "main", [base]))

    changed = {**base, "full_name": "Alice Nguyen"}
    plan = plan_ingest(cfg, db, "main", [changed])
    assert (plan.to_add, plan.to_update, plan.unchanged) == (0, 1, 0)
    assert plan.updates[0].changes == {"full_name": "Alice Nguyen"}
    result = apply_ingest_plan(cfg, db, plan)
    assert (result.before, result.after, result.updated, result.inserted) == (1, 1, 1, 0)
    stored = _fetch(db)[0]
    assert stored["full_name"] == "Alice Nguyen"
    assert stored["school"] == "A"
    assert stored["province"] == "X"


def test_plan_reports_invalid_rows_with_reasons(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "r.db"
    rows = [
        {"sbd": "001", "full_name": "Valid"},
        {"full_name": "Missing SBD"},
        {"sbd": "bad/id", "full_name": "Bad SBD"},
        {"sbd": "001", "full_name": "Duplicate SBD"},
    ]
    plan = plan_ingest(cfg, db, "main", rows)
    assert plan.rows_in_file == 4
    assert plan.to_add == 1
    assert plan.invalid == 3
    assert [issue.row for issue in plan.issues] == [2, 3, 4]
    assert "missing" in plan.issues[0].reason
    assert "invalid characters" in plan.issues[1].reason
    assert "duplicate" in plan.issues[2].reason

    applied = apply_ingest_plan(cfg, db, plan)
    assert (applied.before, applied.after, applied.inserted) == (0, 1, 1)
    assert [row["sbd"] for row in _fetch(db)] == ["001"]


def test_replace_requires_all_rows_valid_and_reports_exact_counts(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "r.db"
    seed = [
        {"sbd": "001", "full_name": "Alice"},
        {"sbd": "002", "full_name": "Bob"},
    ]
    apply_ingest_plan(cfg, db, plan_ingest(cfg, db, "main", seed))

    bad = plan_ingest(
        cfg,
        db,
        "main",
        [{"sbd": "003", "full_name": "Cara"}, {"sbd": "bad/id", "full_name": "Nope"}],
    )
    assert bad.invalid == 1
    with pytest.raises(IngestError, match="invalid"):
        apply_ingest_plan(cfg, db, bad, replace=True)
    assert {row["sbd"] for row in _fetch(db)} == {"001", "002"}

    clean = plan_ingest(cfg, db, "main", [{"sbd": "003", "full_name": "Cara"}])
    replaced = apply_ingest_plan(cfg, db, clean, replace=True)
    assert replaced.replaced is True
    assert (replaced.before, replaced.deleted, replaced.inserted, replaced.after) == (2, 2, 1, 1)
    assert [row["sbd"] for row in _fetch(db)] == ["003"]


def test_unique_index_on_sbd_rejects_duplicate_direct_insert(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "r.db"
    ingest_rows(cfg, db, "main", [{"sbd": "001", "full_name": "Alice"}])
    conn = sqlite3.connect(str(db))
    try:
        indexes = conn.execute("PRAGMA index_list('students')").fetchall()
        unique_names = {row[1] for row in indexes if row[2] == 1}
        assert "ux_students_sbd" in unique_names
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO students SELECT * FROM students WHERE sbd = '001'")
    finally:
        conn.close()


def test_concurrent_apply_for_same_student_creates_one_row(tmp_path: Path) -> None:
    cfg = _cfg()
    db = tmp_path / "race.db"
    ingest_rows(cfg, db, "main", [])  # create schema before racing

    barrier = threading.Barrier(2)
    source = [{"sbd": "001", "full_name": "Alice", "school": "A", "province": "X", "science_result": "GOLD"}]
    plans: list = []
    errors: list[BaseException] = []
    results: list = []

    def worker() -> None:
        try:
            plan = plan_ingest(cfg, db, "main", source)
            plans.append(plan)
            barrier.wait(timeout=10)
            results.append(apply_ingest_plan(cfg, db, plan))
        except BaseException as exc:  # pragma: no cover - failure path captured for assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert not errors, errors
    assert len(results) == 2
    assert all(plan.to_add == 1 for plan in plans)
    rows = _fetch(db)
    assert len(rows) == 1
    assert rows[0]["sbd"] == "001"
    assert rows[0]["full_name"] == "Alice"
