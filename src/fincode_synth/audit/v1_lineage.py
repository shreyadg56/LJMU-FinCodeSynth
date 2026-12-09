"""Generator lineage of the v1 corpus (DESIGN.md §4, key ``generator_family``).

The v1 records carry no template identifier, and several templates emit structurally similar
code, so the template of a record cannot be recovered reliably from its text. Instead the audit
**replays the original generator** (``fincode_synth.data.generate_synthetic_dataset``) with the
original seed and a *recording* random-number generator:

* :class:`RecordingRandom` subclasses :class:`random.Random` and overrides ``choice`` only. It
  delegates to ``random.Random.choice`` (so the random stream is consumed exactly as in the
  original run) and records the returned value whenever the sequence being sampled is one of the
  two template lists (:data:`SQL_TEMPLATES`, :data:`PY_TEMPLATES`).
* The replay mirrors ``generate_synthetic_dataset.main()``: ``build_raw_fixtures`` uses its own
  ``Random(seed)`` and therefore does not advance the record RNG; the record RNG is
  ``Random(42)``, consumed by ``generate_sql_record(i + 1, rng)`` for the 5,000 SQL records and
  then ``generate_python_record(i + 1, rng)`` for the 3,000 Python records.
* :func:`verify_replay` serialises every replayed record exactly as the generator does
  (``json.dumps(rec, ensure_ascii=False)``) and compares it with the shipped JSONL line,
  byte-for-byte. Only when all lines match is the recovered template map trusted.

:func:`regenerate` additionally runs the unmodified generator CLI into a temporary directory and
compares every artefact with the shipped one (JSONL/CSV/metadata by bytes; the SQLite database by
its logical ``iterdump`` because SQLite page layout and CSV glob order may differ between runs).

CLI::

    PYTHONPATH=src python -m fincode_synth.audit.v1_lineage --root . --regenerate
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from fincode_synth.common.io import sha256_file
from fincode_synth.data import generate_synthetic_dataset as gen

__all__ = [
    "PY_TEMPLATES",
    "SQL_TEMPLATES",
    "LineageResult",
    "RecordingRandom",
    "family_key",
    "lineage_map",
    "regenerate",
    "replay",
    "verify_replay",
]

#: Canonical SQL template names, in the order of the generator's template list.
SQL_TEMPLATES: tuple[str, ...] = (
    "sum_by_group", "avg_by_group", "top_n", "monthly_trend", "count_by_group",
    "having_threshold", "null_check", "distinct_count", "risk_rating", "loan_delinquency",
    "regulatory_breach", "join_accounts", "margin_by_region", "duplicates",
)
#: Canonical Python/Pandas template names, in the order of the generator's template list.
PY_TEMPLATES: tuple[str, ...] = (
    "load_clean_group", "date_filter", "merge_accounts", "pivot_retail", "margin_calc",
    "null_profile", "top_n", "ledger_net", "risk_bucket", "loan_delinquency", "reg_breach",
    "clip_outliers", "standardize_columns", "deduplicate",
)

V1_SEED = 42
V1_SQL_COUNT = 5000
V1_PY_COUNT = 3000


def family_key(language: str, template: str) -> str:
    """The ``generator_family`` key value: ``<language>:<template>``.

    The language prefix is required because two template names (``top_n`` and
    ``loan_delinquency``) exist in both the SQL and the Python generator with different tasks.
    """
    return f"{language}:{template}"


class RecordingRandom(random.Random):
    """``random.Random`` that records draws from the template lists.

    Only :meth:`choice` is overridden and it calls ``random.Random.choice`` unchanged, so the
    sequence of random numbers is identical to an ordinary ``Random(seed)``. ``events`` receives
    ``(language, template)`` every time ``choice`` samples :data:`SQL_TEMPLATES` or
    :data:`PY_TEMPLATES` (compared as tuples, so any other list – metrics, groups, tables – is
    ignored).
    """

    _WATCH = {SQL_TEMPLATES: "sql", PY_TEMPLATES: "python"}

    def __init__(self, seed: int = V1_SEED) -> None:
        super().__init__(seed)
        self.events: list[tuple[str, str]] = []

    def choice(self, seq: Sequence[Any]) -> Any:  # noqa: D401 - same contract as random.Random.choice
        value = super().choice(seq)
        if isinstance(seq, (list, tuple)) and len(seq) == 14:
            lang = self._WATCH.get(tuple(seq))
            if lang is not None:
                self.events.append((lang, value))
        return value


def replay(seed: int = V1_SEED, sql_count: int = V1_SQL_COUNT,
           python_count: int = V1_PY_COUNT) -> list[tuple[dict[str, Any], str]]:
    """Re-run the v1 record generator and return ``[(record, template), ...]`` in corpus order.

    Raises ``RuntimeError`` if any record does not draw exactly one template, which would mean
    the generator changed and the lineage could not be trusted.
    """
    rng = RecordingRandom(seed)
    out: list[tuple[dict[str, Any], str]] = []
    for lang, count, fn in (("sql", sql_count, gen.generate_sql_record),
                            ("python", python_count, gen.generate_python_record)):
        for i in range(count):
            before = len(rng.events)
            rec = fn(i + 1, rng)
            drawn = rng.events[before:]
            if len(drawn) != 1 or drawn[0][0] != lang:
                raise RuntimeError(f"record {rec.get('id')}: expected one {lang} template draw, got {drawn}")
            out.append((rec, drawn[0][1]))
    return out


def _serialise(rec: dict[str, Any]) -> str:
    """Exactly the generator's JSONL line format (``write_jsonl`` in the v1 generator)."""
    return json.dumps(rec, ensure_ascii=False)


@dataclass
class LineageResult:
    """Outcome of :func:`verify_replay`."""

    templates: dict[str, str]                      # record_id -> canonical template name
    languages: dict[str, str]                      # record_id -> language
    checked: dict[str, int] = field(default_factory=dict)   # file -> lines compared
    identical: dict[str, int] = field(default_factory=dict)  # file -> byte-identical lines
    mismatched_ids: list[str] = field(default_factory=list)

    @property
    def all_identical(self) -> bool:
        return not self.mismatched_ids and sum(self.checked.values()) == sum(self.identical.values())

    def family(self, record_id: str) -> str:
        return family_key(self.languages[record_id], self.templates[record_id])

    def summary(self) -> dict[str, Any]:
        counts = Counter(family_key(self.languages[r], t) for r, t in self.templates.items())
        return {
            "method": "replay of generate_synthetic_dataset with RecordingRandom(seed=42); "
                      "SQL records 1..5000 then Python records 1..3000 from one RNG",
            "files_checked": dict(sorted(self.checked.items())),
            "byte_identical_lines": dict(sorted(self.identical.items())),
            "records_replayed": len(self.templates),
            "records_byte_identical": sum(self.identical.get(f, 0) for f in self.checked
                                          if f.endswith(("fincode_sql.jsonl", "fincode_python.jsonl"))),
            "all_identical": self.all_identical,
            "mismatched_ids": sorted(self.mismatched_ids),
            "family_counts": dict(sorted(counts.items())),
        }


def verify_replay(processed_dir: str | Path, seed: int = V1_SEED) -> LineageResult:
    """Replay the generator and compare each record with the shipped JSONL, byte-for-byte.

    ``fincode_sql.jsonl`` and ``fincode_python.jsonl`` are compared line by line with the
    replayed records; ``fincode_all.jsonl`` with their concatenation (SQL first), which is how
    ``main()`` writes it.
    """
    processed_dir = Path(processed_dir)
    shipped = {name: (processed_dir / name).read_text(encoding="utf-8").splitlines()
               for name in ("fincode_sql.jsonl", "fincode_python.jsonl", "fincode_all.jsonl")}
    n_sql, n_py = len(shipped["fincode_sql.jsonl"]), len(shipped["fincode_python.jsonl"])
    replayed = replay(seed, n_sql, n_py)
    lines = [_serialise(r) for r, _ in replayed]
    res = LineageResult(templates={r["id"]: t for r, t in replayed},
                        languages={r["id"]: r["language"] for r, _ in replayed})
    expected = {"fincode_sql.jsonl": lines[:n_sql], "fincode_python.jsonl": lines[n_sql:],
                "fincode_all.jsonl": lines}
    mismatched: set[str] = set()
    for name, ship in shipped.items():
        exp = expected[name]
        res.checked[name] = max(len(ship), len(exp))
        same = 0
        for i in range(res.checked[name]):
            a = ship[i] if i < len(ship) else None
            b = exp[i] if i < len(exp) else None
            if a == b:
                same += 1
            else:
                rid = (json.loads(b)["id"] if b else json.loads(a)["id"]) if (a or b) else f"line{i}"
                mismatched.add(rid)
        res.identical[name] = same
    res.mismatched_ids = sorted(mismatched)
    return res


def lineage_map(processed_dir: str | Path = "data/processed", *, strict: bool = True) -> dict[str, str]:
    """``{record_id: template_name}`` for the shipped v1 corpus.

    With ``strict=True`` (default) a ``RuntimeError`` is raised unless every shipped line was
    reproduced byte-for-byte, so a template label is never attached to a record it did not
    generate.
    """
    res = verify_replay(processed_dir)
    if strict and not res.all_identical:
        raise RuntimeError(f"replay does not reproduce the shipped corpus: {res.mismatched_ids[:5]}")
    return dict(res.templates)


# ----------------------------------------------------------------------------- regeneration
_REGEN_FILES = (
    "data/processed/fincode_sql.jsonl",
    "data/processed/fincode_python.jsonl",
    "data/processed/fincode_all.jsonl",
    "data/processed/dataset_metadata.json",
    "data/splits/train.jsonl",
    "data/splits/validation.jsonl",
    "data/splits/test.jsonl",
)


def _sqlite_dump(path: Path) -> list[str]:
    con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        return list(con.iterdump())
    finally:
        con.close()


def regenerate(root: str | Path = ".", seed: int = V1_SEED, workdir: str | Path | None = None) -> dict[str, Any]:
    """Run the unmodified v1 generator CLI into a temporary directory and compare artefacts.

    Returns ``{"command", "files": {relpath: {...}}, "all_bytes_identical_except_sqlite",
    "sqlite_logical_identical"}``. JSONL, CSV and metadata files are compared by SHA-256 of
    their bytes. ``finance_fixture.db`` is compared by its ``iterdump`` (schema + rows in
    rowid order); its byte equality is reported separately because it is not expected.
    """
    root = Path(root).resolve()
    csv_names = sorted(p.name for p in (root / "data/raw/csv").glob("*.csv"))
    rels = list(_REGEN_FILES) + [f"data/raw/csv/{n}" for n in csv_names]
    with tempfile.TemporaryDirectory(prefix="fcs_v1_regen_", dir=workdir) as tmp:
        tmp_root = Path(tmp)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        cmd = [sys.executable, "-m", "fincode_synth.data.generate_synthetic_dataset", "--output-dir", str(tmp_root),
               "--sql-count", str(V1_SQL_COUNT), "--python-count", str(V1_PY_COUNT), "--seed", str(seed)]
        proc = subprocess.run(cmd, cwd=str(root), env=env, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise RuntimeError(f"generator failed: {proc.stderr[-2000:]}")
        files: dict[str, Any] = {}
        for rel in rels:
            a, b = root / rel, tmp_root / rel
            ha = sha256_file(a) if a.exists() else None
            hb = sha256_file(b) if b.exists() else None
            files[rel] = {"shipped_sha256": ha, "regenerated_sha256": hb, "bytes_identical": ha is not None and ha == hb}
        db_rel = "data/raw/finance_fixture.db"
        dump_a, dump_b = _sqlite_dump(root / db_rel), _sqlite_dump(tmp_root / db_rel)
        files[db_rel] = {
            "shipped_sha256": sha256_file(root / db_rel),
            "regenerated_sha256": sha256_file(tmp_root / db_rel),
            "bytes_identical": sha256_file(root / db_rel) == sha256_file(tmp_root / db_rel),
            "logical_dump_identical": dump_a == dump_b,
            "logical_dump_statements": len(dump_a),
        }
    non_db = [v["bytes_identical"] for k, v in files.items() if k != db_rel]
    return {
        "command": "python -m fincode_synth.data.generate_synthetic_dataset --output-dir <tmp> "
                   f"--sql-count {V1_SQL_COUNT} --python-count {V1_PY_COUNT} --seed {seed}",
        "files": dict(sorted(files.items())),
        "n_files_compared": len(files),
        "all_bytes_identical_except_sqlite": all(non_db),
        "sqlite_logical_identical": files[db_rel]["logical_dump_identical"],
        "sqlite_bytes_identical": files[db_rel]["bytes_identical"],
    }


def main(argv: Sequence[str] | None = None) -> int:
    """CLI: verify the replay (and optionally regenerate) and print a JSON summary."""
    parser = argparse.ArgumentParser(description="Recover v1 generator templates by replaying the seed-42 generator.")
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root (contains data/processed)")
    parser.add_argument("--regenerate", action="store_true", help="also regenerate the corpus into a temp dir and compare")
    parser.add_argument("--map-out", type=Path, default=None, help="optional path for the {record_id: template} JSON map")
    args = parser.parse_args(argv)
    res = verify_replay(args.root / "data" / "processed")
    out: dict[str, Any] = {"replay": res.summary()}
    if args.regenerate:
        out["regeneration"] = regenerate(args.root)
    if args.map_out:
        from fincode_synth.common.io import write_json

        write_json(args.map_out, dict(sorted(res.templates.items())))
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0 if res.all_identical else 1


if __name__ == "__main__":
    raise SystemExit(main())
