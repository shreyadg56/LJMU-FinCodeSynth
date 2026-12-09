"""Load every 1E input as :class:`~.items.Item` objects and evaluate the record-level gates.

Sources (``configs/dataset_splits.yaml`` → ``inputs``):

* internal – ``synthetic_v2`` (1C) and ``paired`` (1D, optional, several files allowed); full
  records are kept because they are written to ``data/curated``. Their references are re-executed
  on every fixture (``gates.reverify_internal``); fixtures are looked up in ``<tasks dir>/fixtures``.
* external – ``finch``, ``spider``, ``conala``, ``mbpp``, ``ds1000`` (1B, git-ignored); streamed,
  only light items are kept. External SQL is re-checked with ``EXPLAIN`` against the 1B schema-only
  databases.

A missing optional input is recorded in the statistics and skipped; a missing required input raises.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .config import Config
from .gates import ExplainCache, reverify_internal, static_gates
from .items import Item, item_from_record, stream_records

__all__ = ["EXTERNAL_SOURCES", "INTERNAL_SOURCES", "load_inputs", "source_path"]

INTERNAL_SOURCES = ("synthetic_v2", "paired")
EXTERNAL_SOURCES = ("finch", "spider", "conala", "mbpp", "ds1000")
OPTIONAL_SOURCES = {"paired"}


def source_path(cfg: Config, source: str) -> list[Path]:
    val = cfg.splits["inputs"].get(source)
    if val is None:
        return []
    vals = val if isinstance(val, list) else [val]
    return [cfg.path(v) for v in vals]


def load_inputs(cfg: Config, *, paired: Sequence[Path] | None = None, sources: Iterable[str] | None = None,
                reverify: bool = True, sandbox_factory: Callable[[], Any] | None = None,
                log: Callable[[str], None] = print) -> tuple[list[Item], dict[str, Any]]:
    """Return ``(items, stats)``. ``paired`` overrides the configured paired inputs (use ``[]`` to
    disable). ``sources`` restricts the sources loaded (tests)."""
    wanted = list(sources) if sources is not None else [*INTERNAL_SOURCES, *EXTERNAL_SOURCES]
    stats: dict[str, Any] = {"inputs": {}, "explain_calls": 0}
    items: list[Item] = []
    explain = ExplainCache()
    fixture_roots: dict[str, Path] = {}
    for source in wanted:
        paths = list(paired) if (source == "paired" and paired is not None) else source_path(cfg, source)
        internal = source in INTERNAL_SOURCES
        sdb = cfg.splits.get("schema_dbs", {}).get(source)
        schema_db_dir = cfg.path(sdb) if sdb else None
        present = [p for p in paths if p.exists()]
        if not present:
            if source in OPTIONAL_SOURCES:
                stats["inputs"][source] = {"paths": [str(p) for p in paths], "status": "absent (optional)", "records": 0}
                log(f"[inputs] {source}: absent (optional) - skipped")
                continue
            raise FileNotFoundError(f"required 1E input missing for {source}: {paths}")
        t0 = time.time()
        n = 0
        for path in present:
            for rec, sj in stream_records(path):
                it = item_from_record(source, rec, sj, keep_record=internal)
                static_gates(it, rec, schema_db_dir=schema_db_dir, explain=explain, internal=internal)
                if internal:
                    fixture_roots[it.task_id] = path.parent / "fixtures"
                items.append(it)
                n += 1
        stats["inputs"][source] = {"paths": [_rel(cfg, p) for p in present], "status": "loaded", "records": n,
                                   "seconds": round(time.time() - t0, 1)}
        log(f"[inputs] {source}: {n} records ({time.time() - t0:.1f}s)")
    stats["explain_calls"] = explain.calls
    if reverify:
        internal_items = [it for it in items if it.source in INTERNAL_SOURCES]
        if internal_items:
            t0 = time.time()
            if sandbox_factory is None:
                from ..execution.py_runner import PythonSandbox
                sandbox_factory = PythonSandbox
            stats["reverify"] = reverify_internal(internal_items, lambda it: fixture_roots[it.task_id],
                                                  sandbox_factory)
            log(f"[inputs] re-executed internal references: {stats['reverify']} ({time.time() - t0:.1f}s)")
    return items, stats


def _rel(cfg: Config, p: Path) -> str:
    try:
        return p.resolve().relative_to(cfg.root.resolve()).as_posix()
    except ValueError:
        return p.as_posix()
