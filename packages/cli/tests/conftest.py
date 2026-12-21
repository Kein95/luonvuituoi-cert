"""Shared fixtures for CLI/HTTP transport tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import reportlab

_REPORTLAB_FONTS = Path(reportlab.__file__).parent / "fonts"


@pytest.fixture
def minimal_project(tmp_path: Path) -> Path:
    """Smallest valid project: config + bundled Vera font + placeholder template."""
    (tmp_path / "assets" / "fonts").mkdir(parents=True)
    (tmp_path / "templates").mkdir()
    shutil.copy2(_REPORTLAB_FONTS / "Vera.ttf", tmp_path / "assets" / "fonts" / "serif.ttf")
    (tmp_path / "templates" / "main.pdf").write_bytes(b"%PDF-1.4\n%%EOF\n")
    cfg = {
        "project": {"name": "Boot Guard Probe", "slug": "boot-guard-probe", "locale": "en"},
        "rounds": [{"id": "main", "label": "Main", "table": "students", "pdf": "templates/main.pdf"}],
        "subjects": [{"code": "S", "en": "Science", "db_col": "s"}],
        "results": {"S": {"GOLD": 1, "SILVER": 2}},
        "data_mapping": {
            "sbd_col": "sbd",
            "name_col": "full_name",
            "dob_col": "dob",
            "school_col": "school",
            "phone_col": "phone",
        },
        "layout": {
            "page_size": [842, 595],
            "fields": {"name": {"x": 421, "y": 400, "font": "serif", "size": 24, "align": "center"}},
        },
        "fonts": {"serif": "assets/fonts/serif.ttf"},
    }
    (tmp_path / "cert.config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return tmp_path
