"""Typed fixtures shared by the synthetic v2 corpus (1C) and the paired benchmark (1D).

A :class:`Fixture` is a small, fully-specified database: typed tables with primary keys, foreign
keys, nullability, units, allowed values and additivity, plus the rows. ``materialise`` writes it
to a directory as

    <dir>/<table>.csv        one CSV per table (empty cell = NULL)
    <dir>/fixture.sqlite     SQLite database built from typed DDL (PK / FK / NOT NULL / CHECK)
    <dir>/fixture.json       schema + row counts + SHA-256 of every file

so SQL references run against ``fixture.sqlite`` (read-only, see ``execution.sql_runner``) and
Pandas references receive the same tables as typed DataFrames (``execution.py_runner``).

Type system (logical → SQLite declared type → pandas dtype):

    text     → TEXT     → str
    integer  → INTEGER  → Int64
    decimal  → REAL     → float64   (money: 2 dp; rates: up to 6 dp; SQLite has no DECIMAL)
    date     → TEXT     → datetime64 (ISO ``YYYY-MM-DD``)
    datetime → TEXT     → datetime64 (``YYYY-MM-DD HH:MM:SS``; SQLite date/time functions accept it)
    boolean  → INTEGER  → boolean   (0/1, CHECK constrained)
"""
from __future__ import annotations

import csv
import io
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.io import sha256_file, write_json

__all__ = ["Column", "Fixture", "Table", "materialise", "schema_context", "load_rows"]

_SQLITE_TYPE = {"text": "TEXT", "integer": "INTEGER", "decimal": "REAL", "date": "TEXT", "datetime": "TEXT",
                "boolean": "INTEGER"}
_ADDITIVITY = {"additive", "semi_additive", "non_additive", "identifier", "attribute"}


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # text | integer | decimal | date | datetime | boolean
    description: str = ""
    unit: str | None = None  # e.g. "currency", "GBP", "ratio", "days", "shares", "percent"
    nullable: bool = True
    primary_key: bool = False
    foreign_key: str | None = None  # "table.column"
    allowed_values: tuple[Any, ...] | None = None
    additivity: str = "attribute"

    def __post_init__(self) -> None:
        if self.type not in _SQLITE_TYPE:
            raise ValueError(f"{self.name}: unknown type {self.type}")
        if self.additivity not in _ADDITIVITY:
            raise ValueError(f"{self.name}: unknown additivity {self.additivity}")


@dataclass
class Table:
    name: str
    columns: Sequence[Column]
    rows: list[dict[str, Any]] = field(default_factory=list)
    description: str = ""
    primary_key: Sequence[str] | None = None  # composite key; overrides per-column flags

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(f"{self.name}.{name}")

    @property
    def pk(self) -> list[str]:
        if self.primary_key:
            return list(self.primary_key)
        return [c.name for c in self.columns if c.primary_key]


@dataclass
class Fixture:
    fixture_id: str
    tables: dict[str, Table]
    description: str = ""
    kind: str = "clean"  # clean | edge | quality | real_sample
    business_context: dict[str, Any] = field(default_factory=dict)

    def rows(self) -> dict[str, list[dict[str, Any]]]:
        """Rows per table as plain dicts (what the independent oracles consume)."""
        return {name: [dict(r) for r in t.rows] for name, t in self.tables.items()}


# ----------------------------------------------------------------------------------- DDL
def _ddl(t: Table) -> str:
    parts = []
    single_pk = t.pk if len(t.pk) == 1 else []
    for c in t.columns:
        d = f'"{c.name}" {_SQLITE_TYPE[c.type]}'
        if c.name in single_pk:
            d += " PRIMARY KEY"
        if not c.nullable and c.name not in single_pk:
            d += " NOT NULL"
        if c.type == "boolean":
            d += f' CHECK ("{c.name}" IN (0, 1))'
        if c.allowed_values and c.type == "text":
            vals = ", ".join("'" + str(v).replace("'", "''") + "'" for v in c.allowed_values)
            d += f' CHECK ("{c.name}" IN ({vals}))'
        parts.append(d)
    if len(t.pk) > 1:
        parts.append("PRIMARY KEY (" + ", ".join(f'"{k}"' for k in t.pk) + ")")
    for c in t.columns:
        if c.foreign_key:
            ft, fc = c.foreign_key.split(".")
            parts.append(f'FOREIGN KEY ("{c.name}") REFERENCES "{ft}" ("{fc}")')
    return f'CREATE TABLE "{t.name}" (\n  ' + ",\n  ".join(parts) + "\n)"


def _sqlite_value(c: Column, v: Any) -> Any:
    if v is None:
        return None
    if c.type == "boolean":
        return 1 if v else 0
    if c.type == "decimal":
        return float(v)
    if c.type == "integer":
        return int(v)
    return str(v)


def _csv_value(c: Column, v: Any) -> str:
    if v is None:
        return ""
    if c.type == "boolean":
        return "true" if v else "false"
    if c.type == "decimal":
        return repr(float(v))
    return str(v)


def _table_order(tables: Mapping[str, Table]) -> list[str]:
    """Parents before children so FK checks pass on insert."""
    order: list[str] = []
    seen: set[str] = set()

    def visit(name: str, stack: tuple[str, ...] = ()) -> None:
        if name in seen or name in stack:
            return
        for c in tables[name].columns:
            if c.foreign_key:
                parent = c.foreign_key.split(".")[0]
                if parent in tables and parent != name:
                    visit(parent, stack + (name,))
        seen.add(name)
        order.append(name)

    for n in sorted(tables):
        visit(n)
    return order


def materialise(fx: Fixture, out_dir: str | Path, *, enforce_fk: bool = True) -> dict[str, Any]:
    """Write CSVs, the SQLite DB and ``fixture.json``; return the manifest dict.

    ``enforce_fk=False`` is used for *quality* fixtures that deliberately contain orphan keys
    (unmatched joins); the FK is still declared in the schema.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    db = out / "fixture.sqlite"
    if db.exists():
        db.unlink()
    con = sqlite3.connect(db)
    try:
        con.execute(f"PRAGMA foreign_keys = {'ON' if enforce_fk else 'OFF'}")
        for name in _table_order(fx.tables):
            t = fx.tables[name]
            con.execute(_ddl(t))
            cols = [c.name for c in t.columns]
            ph = ", ".join("?" for _ in cols)
            con.executemany(
                f'INSERT INTO "{name}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) VALUES ({ph})',
                [[_sqlite_value(c, r.get(c.name)) for c in t.columns] for r in t.rows],
            )
        con.commit()
        if enforce_fk:
            bad = con.execute("PRAGMA foreign_key_check").fetchall()
            if bad:
                raise ValueError(f"{fx.fixture_id}: foreign key violations {bad[:5]}")
        con.execute("VACUUM")
    finally:
        con.close()
    files = {}
    for name, t in sorted(fx.tables.items()):
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow([c.name for c in t.columns])
        for r in t.rows:
            w.writerow([_csv_value(c, r.get(c.name)) for c in t.columns])
        p = out / f"{name}.csv"
        p.write_text(buf.getvalue(), encoding="utf-8")
        files[p.name] = sha256_file(p)
    files[db.name] = sha256_file(db)
    manifest = {
        "fixture_id": fx.fixture_id,
        "kind": fx.kind,
        "description": fx.description,
        "business_context": fx.business_context,
        "tables": {n: {"rows": len(t.rows), "columns": [asdict(c) for c in t.columns], "primary_key": t.pk,
                       "description": t.description} for n, t in sorted(fx.tables.items())},
        "files_sha256": files,
    }
    write_json(out / "fixture.json", manifest)
    return manifest


def pandas_tables(fx: Fixture, names: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Table specs for :meth:`PythonSandbox.run` (file + logical types per column)."""
    return {n: {"file": f"{n}.csv", "types": {c.name: c.type for c in fx.tables[n].columns}} for n in names}


def schema_context(fx: Fixture, names: Iterable[str], schema_id: str, db_id: str | None = None,
                   joins: Sequence[Mapping[str, str]] | None = None) -> dict[str, Any]:
    """The v2 ``schema`` block for the given tables (what a model is allowed to see)."""
    tables = []
    for n in names:
        t = fx.tables[n]
        cols = []
        for c in t.columns:
            cols.append({
                "name": c.name, "type": _SQLITE_TYPE[c.type], "logical_type": c.type,
                "description": c.description, "unit": c.unit, "nullable": c.nullable,
                "primary_key": c.name in t.pk, "foreign_key": c.foreign_key,
                "allowed_values": list(c.allowed_values) if c.allowed_values else None,
                "additivity": c.additivity,
            })
        tables.append({"name": n, "description": t.description, "columns": cols})
    if joins is None:
        joins = []
        names_set = set(names)
        for n in names:
            for c in fx.tables[n].columns:
                if c.foreign_key and c.foreign_key.split(".")[0] in names_set:
                    joins.append({"left": f"{n}.{c.name}", "right": c.foreign_key, "cardinality": "many_to_one"})
    return {"schema_id": schema_id, "db_id": db_id or schema_id, "tables": tables, "joins": list(joins),
            "business_context": {}}


def load_rows(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))
