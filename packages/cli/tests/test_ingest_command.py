"""Tests for ``lvt-cert ingest`` CLI command (diff, idempotency, replace)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from luonvuitoi_cert_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()


def _write_config(root: Path) -> Path:
    cfg_path = root / "cert.config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "project": {"name": "Roster Test", "slug": "t"},
                "rounds": [{"id": "main", "label": "Main", "table": "students", "pdf": "t.pdf"}],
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
        ),
        encoding="utf-8",
    )
    return cfg_path


def _write_json(path: Path, rows: list[dict[str, str]]) -> Path:
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return path


def _rows(db: Path) -> list[dict[str, str]]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM students ORDER BY sbd").fetchall()]
    finally:
        conn.close()


def _base_rows() -> list[dict[str, str]]:
    return [
        {"sbd": "001", "full_name": "Alice", "school": "A", "province": "X", "science_result": "GOLD"},
        {"sbd": "002", "full_name": "Bob", "school": "B", "province": "Y", "science_result": "GOLD"},
    ]


def test_dry_run_prints_diff_and_creates_no_db(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    roster = _write_json(tmp_path / "roster.json", _base_rows())
    result = runner.invoke(app, ["ingest", str(roster), "--config", str(cfg), "--dry-run"])
    assert result.exit_code == 0, result.stdout
    out = result.stdout
    assert "to add:       2" in out
    assert "to update:    0" in out
    assert "unchanged:    0" in out
    assert "invalid rows: 0" in out
    assert "Dry run: no changes written." in out
    assert not (tmp_path / "data" / "t.db").exists()


def test_ingest_twice_is_idempotent_and_updates_changed_rows_only(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    roster = _write_json(tmp_path / "roster.json", _base_rows())
    db = tmp_path / "data" / "t.db"

    first = runner.invoke(app, ["ingest", str(roster), "--config", str(cfg)])
    assert first.exit_code == 0, first.stdout
    assert "added=2 updated=0 unchanged=0 invalid=0" in first.stdout
    assert "before=0 after=2" in first.stdout

    second = runner.invoke(app, ["ingest", str(roster), "--config", str(cfg)])
    assert second.exit_code == 0, second.stdout
    assert "to add:       0" in second.stdout
    assert "to update:    0" in second.stdout
    assert "unchanged:    2" in second.stdout
    assert "added=0 updated=0 unchanged=2 invalid=0" in second.stdout
    assert "before=2 after=2" in second.stdout
    assert len(_rows(db)) == 2

    changed = _base_rows()
    changed[0]["full_name"] = "Alice Nguyen"
    changed_roster = _write_json(tmp_path / "changed.json", changed)
    third = runner.invoke(app, ["ingest", str(changed_roster), "--config", str(cfg)])
    assert third.exit_code == 0, third.stdout
    assert "to update:    1" in third.stdout
    assert "added=0 updated=1 unchanged=1 invalid=0" in third.stdout
    rows = {r["sbd"]: r for r in _rows(db)}
    assert rows["001"]["full_name"] == "Alice Nguyen"
    assert rows["001"]["school"] == "A"
    assert rows["002"]["full_name"] == "Bob"


def test_invalid_rows_print_reasons_and_exit_nonzero(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    bad_rows = [
        {"sbd": "001", "full_name": "Valid"},
        {"full_name": "Missing SBD"},
        {"sbd": "bad/id", "full_name": "Bad SBD"},
        {"sbd": "001", "full_name": "Duplicate SBD"},
    ]
    roster = _write_json(tmp_path / "bad.json", bad_rows)
    db = tmp_path / "data" / "t.db"

    dry = runner.invoke(app, ["ingest", str(roster), "--config", str(cfg), "--dry-run", "--max-reasons", "2"])
    assert dry.exit_code != 0
    assert "invalid rows: 3" in dry.stdout
    assert "showing 2 of 3" in dry.stdout
    assert "row 2: missing 'sbd'" in dry.stdout
    assert "row 3 sbd='bad/id':" in dry.stdout
    assert "... and 1 more invalid row(s)" in dry.stdout
    assert not db.exists()

    live = runner.invoke(app, ["ingest", str(roster), "--config", str(cfg)])
    assert live.exit_code != 0
    assert "added=1 updated=0 unchanged=0 invalid=3" in live.stdout
    assert "before=0 after=1" in live.stdout
    assert [r["sbd"] for r in _rows(db)] == ["001"]


def test_replace_prints_exact_before_after_and_backup_note(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    seed_roster = _write_json(tmp_path / "seed.json", _base_rows())
    db = tmp_path / "data" / "t.db"
    assert runner.invoke(app, ["ingest", str(seed_roster), "--config", str(cfg)]).exit_code == 0

    replacement = _write_json(
        tmp_path / "new.json",
        [{"sbd": "003", "full_name": "Cara", "school": "C", "province": "Z", "science_result": "GOLD"}],
    )
    result = runner.invoke(app, ["ingest", str(replacement), "--config", str(cfg), "--replace"])
    assert result.exit_code == 0, result.stdout
    assert "Backup note: copy" in result.stdout
    assert "Replace applied: before=2 deleted=2 inserted=1 after=1." in result.stdout
    assert [r["sbd"] for r in _rows(db)] == ["003"]


def test_replace_refuses_invalid_rows_and_leaves_db_untouched(tmp_path: Path) -> None:
    cfg = _write_config(tmp_path)
    seed_roster = _write_json(tmp_path / "seed.json", _base_rows())
    db = tmp_path / "data" / "t.db"
    assert runner.invoke(app, ["ingest", str(seed_roster), "--config", str(cfg)]).exit_code == 0

    bad = _write_json(
        tmp_path / "bad.json",
        [{"sbd": "003", "full_name": "Cara"}, {"sbd": "bad/id", "full_name": "Nope"}],
    )
    result = runner.invoke(app, ["ingest", str(bad), "--config", str(cfg), "--replace"])
    assert result.exit_code != 0
    assert "refusing --replace" in result.stdout
    assert [r["sbd"] for r in _rows(db)] == ["001", "002"]


@pytest.mark.parametrize("suffix", [".csv", ".xlsx", ".json"])
def test_ingest_accepts_all_roster_formats(tmp_path: Path, suffix: str) -> None:
    cfg = _write_config(tmp_path)
    rows = _base_rows()
    path = tmp_path / f"roster{suffix}"
    if suffix == ".json":
        _write_json(path, rows)
    elif suffix == ".csv":
        header = "sbd,full_name,school,province,science_result"
        lines = [header] + [",".join(row.values()) for row in rows]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["sbd", "full_name", "school", "province", "science_result"])
        for row in rows:
            ws.append(list(row.values()))
        wb.save(path)

    result = runner.invoke(app, ["ingest", str(path), "--config", str(cfg)])
    assert result.exit_code == 0, result.stdout
    assert "added=2 updated=0 unchanged=0 invalid=0" in result.stdout
    assert len(_rows(tmp_path / "data" / "t.db")) == 2
