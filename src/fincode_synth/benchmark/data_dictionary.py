"""Data dictionary of the curated FinCodeSynth v2.0 benchmark (Phase 1B step 2 deliverable).

``python -m fincode_synth.benchmark.data_dictionary`` reads the frozen curated records and writes
``docs/phase1b/DATA_DICTIONARY.md``:

* **Internal sources** (synthetic v2 and the paired UCI/SEC benchmark, licence-free to quote): per
  ``schema_id``/``db_id`` every table and column the records expose, with ``type``, ``logical_type``,
  ``nullable``, primary/foreign key, ``unit``, ``additivity``, ``allowed_values`` and ``description``.
  A column is deduplicated across all records that show it; when records disagree on any of those fields
  the column is flagged as a **conflict** and every variant is listed with its record count. Join
  relationships, ``business_context`` keys (with record counts) and cited rule ids are listed per schema.
* **External sources** (FINCH, Spider, DS-1000, CoNaLa, MBPP): licence terms forbid quoting their schemas,
  so only the number of records, distinct tables and distinct columns per ``db_id`` is written.

The output is deterministic (no timestamps; every list sorted). ``--check`` rebuilds the document in
memory and exits 1 if it differs from the file on disk.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.io import canonical_json, write_text
from ..curation.load import _source_id, iter_curated, load_manifest

__all__ = ["COLUMN_FIELDS", "EXTERNAL_SOURCES", "INTERNAL_SOURCES", "build", "load_records", "main", "render"]

COLUMN_FIELDS = ("type", "logical_type", "nullable", "primary_key", "foreign_key", "unit", "additivity",
                 "allowed_values", "description")
INTERNAL_SOURCES = ("synthetic_v2", "paired")
EXTERNAL_SOURCES = ("finch", "spider", "ds1000", "conala", "mbpp")
DEFAULT_OUT = Path("docs/phase1b/DATA_DICTIONARY.md")
COMMAND = "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.benchmark.data_dictionary"


def _definition(col: Mapping[str, Any]) -> str:
    return canonical_json({f: col.get(f) for f in COLUMN_FIELDS})


def build(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate records into a plain, deterministic dictionary structure (see module docstring)."""
    internal: dict[tuple[str, str], dict[str, Any]] = {}
    external: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in records:
        src = _source_id(dict(rec))
        schema = rec.get("schema") or {}
        sid, dbid = str(schema.get("schema_id") or ""), str(schema.get("db_id") or "")
        tables = schema.get("tables") or []
        if src in INTERNAL_SOURCES:
            s = internal.setdefault((sid, dbid), {
                "sources": Counter(), "languages": Counter(), "records": 0,
                "tables": defaultdict(lambda: {"descriptions": Counter(), "records": 0,
                                               "columns": defaultdict(lambda: {"pos": 10 ** 9, "variants": Counter()})}),
                "joins": Counter(), "bc_keys": Counter(), "rule_ids": Counter(), "definition_terms": set(),
                "reporting_currency": Counter(), "fiscal_year_start_month": Counter(), "as_of_date": Counter()})
            s["records"] += 1
            s["sources"][src] += 1
            s["languages"][rec.get("language")] += 1
            for t in tables:
                tb = s["tables"][t["name"]]
                tb["records"] += 1
                tb["descriptions"][t.get("description")] += 1
                for i, col in enumerate(t.get("columns") or []):
                    c = tb["columns"][col["name"]]
                    c["pos"] = min(c["pos"], i)
                    c["variants"][_definition(col)] += 1
            for j in schema.get("joins") or []:
                s["joins"][(j.get("left"), j.get("right"), j.get("cardinality"))] += 1
            bc = schema.get("business_context") or {}
            s["bc_keys"].update(bc.keys())
            s["rule_ids"].update(set(bc.get("rule_ids") or []))
            s["definition_terms"].update((bc.get("definitions") or {}).keys())
            for k in ("reporting_currency", "fiscal_year_start_month", "as_of_date"):
                s[k][canonical_json(bc.get(k))] += 1
        elif src in EXTERNAL_SOURCES:
            e = external.setdefault((src, dbid), {"records": 0, "tables": set(), "columns": set()})
            e["records"] += 1
            for t in tables:
                e["tables"].add(t["name"])
                e["columns"].update((t["name"], col["name"]) for col in t.get("columns") or [])

    out_int = []
    for (sid, dbid), s in sorted(internal.items()):
        tables = []
        for tname in sorted(s["tables"]):
            tb = s["tables"][tname]
            cols = []
            for cname, c in sorted(tb["columns"].items(), key=lambda kv: (kv[1]["pos"], kv[0])):
                variants = sorted(c["variants"].items(), key=lambda kv: (-kv[1], kv[0]))
                defs = [json.loads(v) for v, _ in variants]
                differing = sorted(f for f in COLUMN_FIELDS if len({canonical_json(d.get(f)) for d in defs}) > 1)
                cols.append({"name": cname, **defs[0], "records": sum(c["variants"].values()),
                             "conflict": len(variants) > 1, "conflicting_fields": differing,
                             "variants": [{"definition": d, "records": n} for d, (_, n) in zip(defs, variants)]})
            descs = sorted(tb["descriptions"].items(), key=lambda kv: (-kv[1], str(kv[0])))
            tables.append({"name": tname, "description": descs[0][0], "records": tb["records"],
                           "description_conflict": len(descs) > 1,
                           "descriptions": [{"description": d, "records": n} for d, n in descs], "columns": cols})
        out_int.append({
            "schema_id": sid, "db_id": dbid, "records": s["records"], "sources": dict(sorted(s["sources"].items())),
            "languages": dict(sorted(s["languages"].items())), "tables": tables,
            "joins": [{"left": l, "right": r, "cardinality": k, "records": n}
                      for (l, r, k), n in sorted(s["joins"].items(), key=lambda kv: tuple(map(str, kv[0])))],
            "business_context_keys": dict(sorted(s["bc_keys"].items())),
            "rule_ids": dict(sorted(s["rule_ids"].items())),
            "definition_terms": len(s["definition_terms"]),
            **{k: dict(sorted(s[k].items())) for k in ("reporting_currency", "fiscal_year_start_month", "as_of_date")},
        })
    out_ext = [{"source": src, "db_id": dbid, "records": e["records"], "tables": len(e["tables"]),
                "columns": len(e["columns"])} for (src, dbid), e in sorted(external.items())]
    return {"internal": out_int, "external": out_ext}


def load_records(*, include_external: bool = True) -> tuple[list[dict[str, Any]], bool]:
    """Curated v2.0 records; external ones only when ``_external/`` has been rebuilt. Returns
    ``(records, external_loaded)``."""
    if include_external:
        try:
            return list(iter_curated(include_external=True)), True
        except FileNotFoundError:
            pass
    return list(iter_curated(include_external=False)), False


# ------------------------------------------------------------------------------------------- render
def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, list):
        v = ", ".join(f"`{x}`" for x in v)
    return str(v).replace("|", "\\|").replace("\n", " ")


def _dist(counter: Mapping[str, int]) -> str:
    return ", ".join(f"{_cell(json.loads(k)) or 'null'} ({n:,})" for k, n in counter.items())


def _summary(values: Sequence[int]) -> str:
    return f"{min(values)} / {statistics.median(values):g} / {max(values)}" if values else "–"


def render(dd: Mapping[str, Any], *, header: Mapping[str, Any] | None = None, external_loaded: bool = True) -> str:
    h = header or {}
    L: list[str] = ["# Phase 1B – data dictionary (curated v2.0)", ""]
    L += [f"Generated by `{COMMAND}` (`src/fincode_synth/benchmark/data_dictionary.py`); do not edit by hand.",
          f"Input: `data/curated/v2.0/FROZEN_MANIFEST.json` – curated version `{h.get('curated_version', '?')}`, "
          f"`content_sha256 {h.get('content_sha256', '?')}`.", "",
          "* **Internal schemas** (synthetic v2, paired UCI/SEC): every table and column shown to models, "
          "deduplicated across records. A column is flagged ⚠ when records disagree on any of "
          f"{', '.join(f'`{f}`' for f in COLUMN_FIELDS)}; all variants are then listed under *Conflicts*. "
          "Tables list only the columns that records expose (a record carries the tables its task needs).",
          "* **External schemas** (FINCH, Spider, DS-1000, CoNaLa, MBPP): counts only (licence terms; "
          "`docs/phase1b/SOURCE_MATRIX.md`). DS-1000 schemas are pseudo-schemas derived from the prompt's own "
          "data frames; CoNaLa and MBPP have a placeholder schema (`<source>:none`).",
          "* Field meanings: `docs/phase1/DESIGN.md` §6 and `configs/record_schema_v2.json`. Column columns: "
          "PK = primary key, FK = foreign key target, null = nullable.", ""]
    n_int = sum(s["records"] for s in dd["internal"])
    n_conf = sum(c["conflict"] for s in dd["internal"] for t in s["tables"] for c in t["columns"])
    n_cols = sum(len(t["columns"]) for s in dd["internal"] for t in s["tables"])
    n_tabs = sum(len(s["tables"]) for s in dd["internal"])
    L += ["## 1. Summary", "",
          "| Schema (`schema_id` / `db_id`) | Source | Records (SQL / Python) | Tables | Columns | Joins | Rule ids | "
          "Column conflicts |", "|---|---|---|---|---|---|---|---|"]
    for s in dd["internal"]:
        name = s["schema_id"] if s["schema_id"] == s["db_id"] else f"{s['schema_id']} / {s['db_id']}"
        lang = s["languages"]
        L.append(f"| `{name}` | {', '.join(s['sources'])} | {s['records']:,} ({lang.get('sql', 0):,} / "
                 f"{lang.get('python', 0):,}) | {len(s['tables'])} | {sum(len(t['columns']) for t in s['tables'])} | "
                 f"{len(s['joins'])} | {len(s['rule_ids'])} | "
                 f"{sum(c['conflict'] for t in s['tables'] for c in t['columns'])} |")
    L += ["", f"Internal total: {n_int:,} records, {len(dd['internal'])} schemas, {n_tabs} tables, {n_cols} columns, "
          f"{n_conf} columns with conflicting definitions.", ""]

    L += ["## 2. Internal schemas", ""]
    for k, s in enumerate(dd["internal"], 1):
        name = s["schema_id"] if s["schema_id"] == s["db_id"] else f"{s['schema_id']} / {s['db_id']}"
        L += [f"### 2.{k} `{name}`", "",
              f"Records: {s['records']:,} ({', '.join(f'{lg} {n:,}' for lg, n in s['languages'].items())}); "
              f"sources: {', '.join(f'{src} {n:,}' for src, n in s['sources'].items())}.", ""]
        conflicts: list[tuple[str, dict[str, Any]]] = []
        for t in s["tables"]:
            flag = " ⚠ description differs across records" if t["description_conflict"] else ""
            L += [f"**`{t['name']}`** – {_cell(t['description'])} (in {t['records']:,} records){flag}", "",
                  "| Column | Type | Logical type | Null | PK | FK | Unit | Additivity | Allowed values | Description |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
            for c in t["columns"]:
                warn = " ⚠" if c["conflict"] else ""
                L.append(f"| `{c['name']}`{warn} | {_cell(c['type'])} | {_cell(c['logical_type'])} | "
                         f"{_cell(c['nullable'])} | {_cell(c['primary_key'])} | {_cell(c['foreign_key'])} | "
                         f"{_cell(c['unit'])} | {_cell(c['additivity'])} | {_cell(c['allowed_values'])} | "
                         f"{_cell(c['description'])} |")
                if c["conflict"]:
                    conflicts.append((t["name"], c))
            L.append("")
            if t["description_conflict"]:
                L += ["Table description variants: " + "; ".join(
                    f"“{_cell(d['description'])}” ({d['records']:,})" for d in t["descriptions"]), ""]
        if conflicts:
            L += ["**Conflicts** (variant definitions, most frequent first; only the differing fields are shown):", ""]
            for tname, c in conflicts:
                parts = []
                for v in c["variants"]:
                    shown = ", ".join(f"{f}={_cell(v['definition'].get(f)) or 'null'}" for f in c["conflicting_fields"])
                    parts.append(f"[{shown}] ({v['records']:,} records)")
                L.append(f"* `{tname}.{c['name']}`: " + "; ".join(parts))
            L.append("")
        if s["joins"]:
            L += ["Join relationships:", "", "| Left | Right | Cardinality | Records |", "|---|---|---|---|"]
            L += [f"| `{j['left']}` | `{j['right']}` | {_cell(j['cardinality'])} | {j['records']:,} |" for j in s["joins"]]
            L.append("")
        L += ["Business context:", "",
              "* keys (records): " + ", ".join(f"`{key}` ({n:,})" for key, n in s["business_context_keys"].items()),
              f"* `reporting_currency`: {_dist(s['reporting_currency'])}",
              f"* `fiscal_year_start_month`: {_dist(s['fiscal_year_start_month'])}",
              f"* `as_of_date`: {_dist(s['as_of_date'])}",
              f"* distinct `definitions` terms: {s['definition_terms']:,}",
              f"* rule ids ({len(s['rule_ids'])}): " + (", ".join(f"`{r}`" for r in s["rule_ids"]) or "none"), ""]

    L += ["## 3. External schemas (counts only)", ""]
    if not external_loaded:
        L += ["External records were not rebuilt (`data/curated/v2.0/_external/` missing); run "
              "`python -m fincode_synth.curation.freeze --rebuild-external` and regenerate.", ""]
    else:
        by_src: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in dd["external"]:
            by_src[e["source"]].append(e)
        L += ["| Source | `db_id`s | Records | Tables per `db_id` (min / median / max) | "
              "Columns per `db_id` (min / median / max) |", "|---|---|---|---|---|"]
        for src in EXTERNAL_SOURCES:
            rows = by_src.get(src, [])
            L.append(f"| {src} | {len(rows)} | {sum(r['records'] for r in rows):,} | "
                     f"{_summary([r['tables'] for r in rows])} | {_summary([r['columns'] for r in rows])} |")
        L.append("")
        for src in EXTERNAL_SOURCES:
            rows = by_src.get(src, [])
            if not rows:
                continue
            L += [f"<details><summary>{src}: {len(rows)} <code>db_id</code>s</summary>", "",
                  "| `db_id` | Records | Tables | Columns |", "|---|---|---|---|"]
            L += [f"| `{r['db_id']}` | {r['records']:,} | {r['tables']} | {r['columns']} |" for r in rows]
            L += ["", "</details>", ""]
    return "\n".join(L).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"output Markdown (default {DEFAULT_OUT})")
    ap.add_argument("--internal-only", action="store_true", help="skip the external count section")
    ap.add_argument("--check", action="store_true", help="exit 1 if the file on disk differs from a rebuild")
    a = ap.parse_args(argv)
    recs, ext = load_records(include_external=not a.internal_only)
    man = load_manifest()
    text = render(build(recs), header=man, external_loaded=ext)
    if a.check:
        same = a.out.exists() and a.out.read_text(encoding="utf-8") == text
        print(f"[data_dictionary] {a.out}: {'up to date' if same else 'DIFFERS'}")
        return 0 if same else 1
    write_text(a.out, text)
    print(f"[data_dictionary] wrote {a.out} ({len(recs):,} records; external {'included' if ext else 'omitted'})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
