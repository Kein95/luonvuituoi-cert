"""Shared roster-file reader dispatch for CLI commands.

Keeps the Excel/CSV/JSON suffix routing in one place so ``lvt-cert ingest``
reuses the core ingest readers without duplicating suffix checks.
"""

from __future__ import annotations

from pathlib import Path

from luonvuitoi_cert.ingest import IngestError, read_csv, read_excel, read_json


def load_roster_rows(path: Path) -> list[dict[str, str]]:
    """Read ``path`` using the core reader matching its suffix."""
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        return read_excel(path)
    if suffix == ".csv":
        return read_csv(path)
    if suffix == ".json":
        return read_json(path)
    raise IngestError(
        f"unsupported roster file type {path.suffix!r} for {path}; use .xlsx, .xlsm, .csv or .json"
    )
