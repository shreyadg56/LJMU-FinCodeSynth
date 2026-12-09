"""Read-only, sandboxed SQLite execution (DESIGN.md §5.1).

* The database is opened ``mode=ro&immutable=1`` through a URI, so no write can reach disk.
* An authorizer allows only ``SELECT``, column ``READ``, ``FUNCTION`` and ``RECURSIVE`` actions;
  writes, ``ATTACH``, ``PRAGMA``, DDL and transactions are denied.
* A progress handler aborts the statement after ``timeout_s`` seconds of wall-clock time.
* ``SQLITE_LIMIT_LENGTH`` caps any string, blob or row at 50 MB (memory) and
  ``SQLITE_LIMIT_SQL_LENGTH`` the statement text at 1 MB.
* Only one statement is accepted (sqlite3 itself rejects multi-statement strings).
* At most ``max_rows + 1`` rows are fetched; ``truncated`` is set when the cap is exceeded.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .results import frame_result

__all__ = ["SqlRun", "explain_ok", "run_sql"]

_ALLOWED = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}


_MAX_VALUE_BYTES = 50_000_000  # largest string/blob/row a statement may build (memory cap)
_MAX_SQL_BYTES = 1_000_000  # longest accepted statement text


def _authorizer(action: int, arg1: Any, arg2: Any, dbname: Any, source: Any) -> int:
    return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY


@dataclass
class SqlRun:
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None
    error_type: str | None = None
    elapsed_s: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def truncated(self) -> bool:
        return bool(self.result and self.result.get("truncated"))


def _connect(db_path: str | Path, timeout_s: float) -> tuple[sqlite3.Connection, list[float]]:
    uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True, timeout=1.0, check_same_thread=False)
    con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_VALUE_BYTES)
    con.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, _MAX_SQL_BYTES)
    con.set_authorizer(_authorizer)
    deadline = [time.monotonic() + timeout_s]
    con.set_progress_handler(lambda: 1 if time.monotonic() > deadline[0] else 0, 1000)
    return con, deadline


def _strip(code: str) -> str:
    text = code.strip()
    while text.endswith(";"):
        text = text[:-1].rstrip()
    return text


def run_sql(code: str, db_path: str | Path, *, timeout_s: float = 5.0, max_rows: int = 200_000) -> SqlRun:
    """Execute one read-only SQL statement and return a :class:`SqlRun`."""
    t0 = time.monotonic()
    if not Path(db_path).exists():
        return SqlRun(False, error=f"database not found: {db_path}", error_type="FixtureError")
    try:
        con, _ = _connect(db_path, timeout_s)
    except sqlite3.Error as exc:  # pragma: no cover
        return SqlRun(False, error=str(exc), error_type=type(exc).__name__)
    try:
        cur = con.execute(_strip(code))
        rows = cur.fetchmany(max_rows + 1)
        cols = [d[0] for d in (cur.description or [])]
        truncated = len(rows) > max_rows
        res = frame_result(cols, rows[:max_rows], truncated)
        return SqlRun(True, result=res, elapsed_s=round(time.monotonic() - t0, 6))
    except sqlite3.OperationalError as exc:
        msg = str(exc)
        etype = "Timeout" if "interrupted" in msg else type(exc).__name__
        if "not authorized" in msg:
            etype = "NotAuthorized"
        return SqlRun(False, error=msg, error_type=etype, elapsed_s=round(time.monotonic() - t0, 6))
    except (sqlite3.Error, ValueError) as exc:
        return SqlRun(False, error=str(exc), error_type=type(exc).__name__, elapsed_s=round(time.monotonic() - t0, 6))
    finally:
        con.close()


def explain_ok(code: str, db_path: str | Path, *, timeout_s: float = 5.0) -> tuple[bool, str | None]:
    """Syntax + name-resolution check: ``EXPLAIN <statement>`` compiles without executing."""
    try:
        con, _ = _connect(db_path, timeout_s)
    except sqlite3.Error as exc:  # pragma: no cover
        return False, str(exc)
    try:
        con.execute("EXPLAIN " + _strip(code)).fetchone()
        return True, None
    except (sqlite3.Error, ValueError) as exc:
        return False, str(exc)
    finally:
        con.close()
