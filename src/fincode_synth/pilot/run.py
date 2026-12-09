"""Run the Phase 1B two-workflow pilot end to end and write its evidence.

    PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.pilot.run [--out reports/phase1b/pilot]

Steps:

1. build the typed fixtures (:mod:`.fixtures`) and materialise them under ``<out>/fixtures/<fixture_id>/``
   (CSV for Pandas, ``fixture.sqlite`` for SQL, ``fixture.json``); check that the CSV, the SQLite tables and the
   typed source rows are identical (fixture parity) and count the NULL cells;
2. check that the independent oracle reproduces every hand-derived expected output (:mod:`.oracle`);
3. validate each contract's SQL and Pandas references with ``tasks.build.validate_family`` and emit v2 records
   (``tasks.build.emit_records``); edge-case tests carry the hand-derived expected output
   (``ground_truth: "hand_derived"``), clean tests the oracle output (``independent_oracle``);
4. score every reference and every negative control with the benchmark evaluator
   (``evaluation.v2_harness.Scorer(fixture_root=<out>/fixtures)``) and compare the observed outcome per fixture
   with the outcome the contract declares;
5. check SQL/Pandas parity of the references on every fixture;
6. write ``pilot_results.json`` (everything, plus an environment block), ``pilot_results.csv`` (one row per
   implementation x fixture), ``records.jsonl``, ``traces/`` and ``Pilot_Report.md`` (rendered from the JSON).

Everything except the ``environment`` block of the JSON is byte-identical on rerun.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.env import environment, repo_root
from ..common.io import read_json, write_csv, write_json, write_jsonl, write_text
from ..common.records import validate_record
from ..evaluation.v2_harness import OUTCOME_ORDER, Scorer
from ..execution.compare import MISMATCH_CODES, compare_results
from ..execution.py_runner import PythonSandbox
from ..tasks.build import FixtureSet, emit_records, validate_family
from ..tasks.fixtures import Fixture, load_rows
from ..tasks.spec import TaskSpec, Variant
from .contracts import CONTRACTS, FOLLOW_UP, MAIN, PILOT_SEED, PILOT_VERSION, TABLE_COLUMNS, Contract
from .fixtures import FIXTURE_WORKFLOW, build_fixtures, materialise_all
from .oracle import HAND_DERIVED, ORACLES, check_hand_derived
from .references import LANGUAGES, implementations

__all__ = ["CSV_FIELDS", "TRACE_SELECTION", "main", "record_outcome", "render_report", "run_pilot"]

DEFAULT_OUT = Path("reports/phase1b/pilot")
SOURCE = {"dataset": "FinCodeSynth Phase 1B pilot", "data_origin": "synthetic", "license": "MIT",
          "source_version": PILOT_VERSION, "url": "https://github.com/shreyadg-git/LJMU-FinCodeSynth"}
CSV_FIELDS = ("workflow", "language", "implementation", "role", "fixture", "expected_outcome", "observed_outcome",
              "expected_reason", "observed_reason", "ok")
# one passing and one failing trace per language
TRACE_SELECTION = (("posted_totals", "reference", "sql"), ("posted_totals", "double_count", "sql"),
                   ("regional_margin", "reference", "python"),
                   ("regional_margin", "average_of_line_margins", "python"))
_LANG = {"sql": "SQL", "python": "Pandas"}
_EXACT = {"abs_tol": 0.0, "rel_tol": 0.0}


def record_outcome(fixture_outcomes: Sequence[str]) -> str:
    """Record-level outcome from per-fixture outcomes, with the evaluator's precedence (``OUTCOME_ORDER``)."""
    for cat in OUTCOME_ORDER:
        for o in fixture_outcomes:
            if o == cat or o.startswith(cat + ":"):
                return o
    return "pass"


def _reason(outcome: str) -> str:
    if outcome == "pass":
        return "match"
    return outcome.split(":", 1)[1] if outcome.startswith("mismatch:") else outcome


# ------------------------------------------------------------------------------------ fixtures
def _parse_csv(value: str, ltype: str) -> Any:
    if value == "":
        return None
    if ltype == "decimal":
        return float(value)
    if ltype in ("integer", "boolean"):
        return int(value) if ltype == "integer" else (1 if value == "true" else 0)
    return value


def _source_value(v: Any, ltype: str) -> Any:
    if v is None:
        return None
    return float(v) if ltype == "decimal" else int(v) if ltype in ("integer", "boolean") else str(v)


def fixture_report(fx: Fixture, fdir: Path, manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Row counts, declared SQLite types, NULL cells and CSV == SQLite == typed-source parity of one fixture."""
    con = sqlite3.connect(f"file:{(fdir / 'fixture.sqlite').resolve().as_posix()}?mode=ro", uri=True)
    tables: dict[str, Any] = {}
    try:
        for name, t in sorted(fx.tables.items()):
            cols = [c.name for c in t.columns]
            types = {c.name: c.type for c in t.columns}
            db = con.execute(f'SELECT {", ".join(chr(34) + c + chr(34) for c in cols)} FROM "{name}"').fetchall()
            declared = [{"column": r[1], "declared": r[2], "logical": types[r[1]]}
                        for r in con.execute(f'PRAGMA table_info("{name}")')]
            csv_rows = [tuple(_parse_csv(r[c], types[c]) for c in cols) for r in load_rows(fdir / f"{name}.csv")]
            src = [tuple(_source_value(r.get(c), types[c]) for c in cols) for r in t.rows]
            same = sorted(map(repr, db)) == sorted(map(repr, csv_rows)) == sorted(map(repr, src))
            nulls = {c: sum(1 for r in db if r[i] is None) for i, c in enumerate(cols)}
            tables[name] = {"rows": len(db), "columns": declared, "null_cells": {c: n for c, n in nulls.items() if n},
                            "null_cells_total": sum(nulls.values()), "csv_sqlite_source_identical": same}
    finally:
        con.close()
    return {"fixture_id": fx.fixture_id, "workflow": FIXTURE_WORKFLOW[fx.fixture_id], "kind": fx.kind,
            "description": fx.description, "defects": list(fx.business_context.get("defects") or []),
            "notes": list(fx.business_context.get("notes") or []), "seed": fx.business_context.get("seed"),
            "tables": tables, "files_sha256": dict(manifest["files_sha256"]),
            "parity_ok": all(t["csv_sqlite_source_identical"] for t in tables.values()),
            "null_cells_total": sum(t["null_cells_total"] for t in tables.values())}


# ------------------------------------------------------------------------------------ records
def make_spec(c: Contract) -> TaskSpec:
    from .references import reference

    return TaskSpec(
        family_id=c.family_id, template_id=f"pilot.{c.contract_id}", domain=c.domain, task_type=c.task_type,
        task_category=c.task_category, difficulty=c.difficulty, tables=c.tables,
        variants=[Variant("formal", c.intent)], oracle=ORACLES[c.contract_id], fixtures=list(c.fixtures),
        schema_id=f"pilot_{c.contract_id}", sql=reference(c.contract_id, "sql").code,
        pandas=reference(c.contract_id, "python").code, corpus_base="finance", source=dict(SOURCE),
        contract=c.record_contract(), compare=dict(c.compare_rules), rule_ids=[f"PILOT-{c.contract_id.upper()}"],
        eval_tags=["phase1b_pilot", c.stage], business_context=c.business_context(),
        lineage={"generator": "fincode_synth.pilot", "generator_version": PILOT_VERSION, "seed": PILOT_SEED,
                 "template_id": f"pilot.{c.contract_id}", "extends": c.extends,
                 "transformations": ["contract_first", "typed_fixture", "independent_oracle", "hand_derived_edge"]},
    )


def build_records(fixtures: Mapping[str, Fixture], root: Path) -> tuple[dict[str, dict[str, dict]], dict[str, Any]]:
    fset = FixtureSet({fid: (fx, root / fid) for fid, fx in fixtures.items()})
    records: dict[str, dict[str, dict]] = {}
    gates: dict[str, Any] = {}
    with PythonSandbox() as sb:
        for c in CONTRACTS.values():
            spec = make_spec(c)
            rep = validate_family(spec, fset, sb)
            for rec in emit_records(spec, rep, fset):
                for t in rec["tests"]:
                    hd = HAND_DERIVED.get(t["fixture_id"])
                    if hd is not None:
                        t["expected"], t["ground_truth"] = hd.result(), "hand_derived"
                records.setdefault(c.contract_id, {})[rec["language"]] = rec
            gates[c.contract_id] = {lang: dict(rep.gates[lang]) for lang in spec.languages()}
    return records, gates


# ------------------------------------------------------------------------------------ evaluation
def evaluate(records: Mapping[str, Mapping[str, dict]], root: Path) -> tuple[list[dict], dict[str, dict]]:
    runs: list[dict] = []
    traces: dict[str, dict] = {}
    with Scorer(fixture_root=root) as sc:
        for c in CONTRACTS.values():
            for impl in implementations(c.contract_id):
                rec = records[c.contract_id][impl.language]
                tr = sc.trace(rec, impl.code, max_rows=10_000)
                nc = None if impl.role == "reference" else c.control(impl.impl_id)
                fixtures = []
                for f, t in zip(tr["fixtures"], rec["tests"], strict=True):
                    fid = f["fixture_id"]
                    expected = "pass" if nc is None else nc.expected_outcome(fid)
                    fixtures.append({
                        "fixture_id": fid, "kind": "clean" if fid == c.fixtures[0] else "edge",
                        "ground_truth": t["ground_truth"], "expected_outcome": expected,
                        "observed_outcome": f["outcome"], "expected_reason": _reason(expected),
                        "observed_reason": _reason(f["outcome"]), "detail": f["detail"],
                        "ok": f["outcome"] == expected, "predicted": f["predicted"]})
                expected_rec = record_outcome([x["expected_outcome"] for x in fixtures])
                summary = tr["summary"]
                runs.append({
                    "workflow": c.contract_id, "stage": c.stage, "family_id": c.family_id, "task_id": rec["task_id"],
                    "language": impl.language, "implementation": impl.impl_id, "role": impl.role,
                    "defect": "" if nc is None else nc.defect, "mutation": dict(impl.mutation), "code": impl.code,
                    "expected_record_outcome": expected_rec, "observed_record_outcome": summary["outcome"],
                    "ex": summary["ex"], "exec_ok": summary["exec_ok"], "syntax_ok": summary["syntax_ok"],
                    "fixture_outcomes": summary["fixture_outcomes"], "fixtures": fixtures,
                    "ok": summary["outcome"] == expected_rec and all(x["ok"] for x in fixtures)
                          and bool(summary["ex"]) == (nc is None)})
                if (c.contract_id, impl.impl_id, impl.language) in TRACE_SELECTION:
                    traces[f"{impl.language}_{'pass' if summary['ex'] else 'fail'}_{c.contract_id}_{impl.impl_id}"] = \
                        sc.trace(rec, impl.code)
    return runs, traces


def parity(runs: Sequence[dict]) -> list[dict]:
    """SQL vs Pandas results per implementation and fixture, compared exactly (zero tolerance, row order
    ignored). Reference rows are the parity check of the exit criteria; control rows show that each negative
    control carries the same defect in both languages."""
    by = {(r["workflow"], r["implementation"], r["language"]): r for r in runs}
    out = []
    for c in CONTRACTS.values():
        for impl in ["reference"] + [nc.control_id for nc in c.negative_controls]:
            sql, py = by[(c.contract_id, impl, "sql")], by[(c.contract_id, impl, "python")]
            for fs, fp in zip(sql["fixtures"], py["fixtures"], strict=True):
                a, b = fs["predicted"], fp["predicted"]
                same, why = compare_results(a, b, _EXACT) if a and b else (False, "missing result")
                out.append({"workflow": c.contract_id, "stage": c.stage, "implementation": impl,
                            "role": sql["role"], "fixture_id": fs["fixture_id"], "kind": fs["kind"],
                            "rows_sql": (a or {}).get("total_rows"), "rows_python": (b or {}).get("total_rows"),
                            "columns_sql": (a or {}).get("columns"), "columns_python": (b or {}).get("columns"),
                            "identical": same, "detail": why})
    return out


# ------------------------------------------------------------------------------------ summary
def _stage_check(stage_contracts: Sequence[Contract], runs: Sequence[dict], par: Sequence[dict],
                 hand: Mapping[str, Any], fixtures: Mapping[str, Any]) -> dict[str, Any]:
    ids = {c.contract_id for c in stage_contracts}
    fids = sorted({f for c in stage_contracts for f in c.fixtures})
    ref_runs = [(r, f) for r in runs if r["workflow"] in ids and r["role"] == "reference" for f in r["fixtures"]]
    controls = [r for r in runs if r["workflow"] in ids and r["role"] == "negative_control"]
    pars = [p for p in par if p["workflow"] in ids and p["role"] == "reference"]
    hds = {fid: h for fid, h in hand.items() if h["contract_id"] in ids}
    criteria = [
        {"criterion": "contracts with every required section", "required": len(stage_contracts),
         "observed": sum(1 for c in stage_contracts if not c.missing_sections())},
        {"criterion": "reference implementations (SQL + Pandas)", "required": 2 * len(stage_contracts),
         "observed": len({(r["workflow"], r["language"]) for r, _ in ref_runs})},
        {"criterion": "passing reference runs (clean + edge-case fixtures)", "required": len(ref_runs),
         "observed": sum(1 for _, f in ref_runs if f["observed_outcome"] == "pass")},
        {"criterion": f"negative controls rejected for the expected reason "
                      f"({len({(r['workflow'], r['implementation']) for r in controls})} controls x SQL/Pandas)",
         "required": len(controls),
         "observed": sum(1 for r in controls if r["ok"])},
        {"criterion": "SQL/Pandas reference parity (fixtures)", "required": len(pars),
         "observed": sum(1 for p in pars if p["identical"])},
        {"criterion": "oracle reproduces the hand-derived outputs", "required": len(hds),
         "observed": sum(1 for h in hds.values() if h["matches"])},
        {"criterion": "CSV / SQLite / typed-source fixture parity", "required": len(fids),
         "observed": sum(1 for f in fids if fixtures[f]["parity_ok"])},
    ]
    for cr in criteria:
        cr["ok"] = cr["observed"] == cr["required"] and cr["required"] > 0
    return {"contracts": sorted(ids), "fixtures": fids, "criteria": criteria,
            "passed": all(cr["ok"] for cr in criteria)}


def run_pilot(out: Path, *, with_env: bool = True) -> dict[str, Any]:
    out = Path(out)
    root = out / "fixtures"
    if root.exists():
        shutil.rmtree(root)
    fixtures = build_fixtures(PILOT_SEED)
    manifests = materialise_all(root, fixtures)
    fx_reports = {fid: fixture_report(fx, root / fid, manifests[fid]) for fid, fx in fixtures.items()}
    hand = check_hand_derived(fixtures)
    hand_out = {fid: {"contract_id": h["contract_id"], "matches": h["matches"], "expected": h["hand_derived"],
                      "oracle": h["oracle"], "working": list(HAND_DERIVED[fid].working)} for fid, h in hand.items()}
    records, gates = build_records(fixtures, root)
    runs, traces = evaluate(records, root)
    par = parity(runs)
    all_records = sorted((r for per in records.values() for r in per.values()), key=lambda r: r["task_id"])
    record_errors = {r["task_id"]: validate_record(r) for r in all_records}
    pilot = _stage_check(MAIN, runs, par, hand_out, fx_reports)
    follow = _stage_check(FOLLOW_UP, runs, par, hand_out, fx_reports)
    gates_ok = all(all(g.values()) for per in gates.values() for g in per.values())
    results: dict[str, Any] = {
        "pilot_version": PILOT_VERSION, "seed": PILOT_SEED,
        "evaluator": {"scorer": "fincode_synth.evaluation.v2_harness.Scorer(fixture_root=<out>/fixtures)",
                      "compare_rules": "record defaults (column names ignored, column count/order significant, row "
                                       "order ignored, numeric tolerance 1e-6, NULL == NULL)",
                      "outcome_precedence": list(OUTCOME_ORDER), "mismatch_codes": dict(MISMATCH_CODES)},
        "contracts": {cid: c.as_dict(TABLE_COLUMNS) for cid, c in CONTRACTS.items()},
        "fixtures": fx_reports, "hand_derived": hand_out,
        "records": {cid: {lang: per[lang]["task_id"] for lang in LANGUAGES} for cid, per in records.items()},
        "record_schema_errors": {k: v for k, v in record_errors.items() if v},
        "validation_gates": gates, "validation_gates_ok": gates_ok,
        "runs": runs, "parity": par,
        "exit_check": pilot, "follow_up_check": follow,
        "verdict": {"pilot_exit_check": "PASSED" if pilot["passed"] else "FAILED",
                    "follow_up_cases": "PASSED" if follow["passed"] else "FAILED",
                    "records_valid": not any(record_errors.values()), "validation_gates_ok": gates_ok},
    }
    if with_env:
        results["environment"] = environment(PILOT_SEED, repo_root())
    write_json(out / "pilot_results.json", results)
    write_jsonl(out / "records.jsonl", all_records)
    write_csv(out / "pilot_results.csv", _csv_rows(runs), CSV_FIELDS)
    tdir = out / "traces"
    if tdir.exists():
        shutil.rmtree(tdir)
    for name, tr in sorted(traces.items()):
        write_json(tdir / f"{name}.json", tr)
    write_text(out / "Pilot_Report.md", render_report(read_json(out / "pilot_results.json"), sorted(traces)))
    return results


def _csv_rows(runs: Sequence[dict]) -> list[dict[str, Any]]:
    return [{"workflow": r["workflow"], "language": r["language"], "implementation": r["implementation"],
             "role": r["role"], "fixture": f["fixture_id"], "expected_outcome": f["expected_outcome"],
             "observed_outcome": f["observed_outcome"], "expected_reason": f["expected_reason"],
             "observed_reason": f["observed_reason"], "ok": "true" if f["ok"] else "false"}
            for r in runs for f in r["fixtures"]]


# ------------------------------------------------------------------------------------ report
def _tick(ok: bool) -> str:
    return "✓" if ok else "✗"


def _cell(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


def _table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(x).replace("\n", " ").replace("|", "\\|") for x in r) + " |" for r in rows]
    return out


def _result_table(res: Mapping[str, Any]) -> list[str]:
    return _table(res["columns"], [[_cell(v) for v in row] for row in res["rows"]])


def _contract_section(c: Mapping[str, Any]) -> list[str]:
    a = [f"### {c['title']} (`{c['contract_id']}`, family `{c['family_id']}`)", ""]
    if c["extends"]:
        a += [f"Extends `{c['extends']}`.", ""]
    a += [f"**Request (intent text of the records):** {c['intent']}", ""]
    rows = [["inputs", "<br>".join(f"`{t}` – {v['role']}; columns: " + ", ".join(
        f"`{col['name']}` {col['type']}{'' if col['nullable'] else ' NOT NULL'}{' PK' if col['primary_key'] else ''}"
        + (f" FK→{col['foreign_key']}" if col['foreign_key'] else "") for col in v["columns"])
        for t, v in c["inputs"].items())]]
    for key, label in (("joins", "valid joins"), ("filters", "filters"), ("calculation", "calculation")):
        rows.append([label, "<br>".join(c[key])])
    rows.append(["output columns", "<br>".join(f"`{o['name']}` ({o['type']}) – {o['meaning']}"
                                               for o in c["output_columns"])])
    rows.append(["grain", f"({', '.join(c['grain'])}). {c['grain_note']}"])
    rows.append(["rounding", c["rounding"]])
    for key, label in (("null_behaviour", "NULL behaviour"), ("duplicates", "duplicates"),
                       ("invalid_rows", "invalid rows")):
        rows.append([label, "<br>".join(c[key])])
    rows.append(["row order", c["ordering"]])
    if c["parameters"]:
        p = c["parameters"].get("period") or {}
        rows.append(["parameters", f"fiscal_year_start_month = {c['parameters'].get('fiscal_year_start_month')}; "
                                   f"period {p.get('label')} = {p.get('start')} … {p.get('end')} "
                                   f"({p.get('bounds')}, basis {p.get('basis')})"])
    rows.append(["fixtures", ", ".join(f"`{f}`" for f in c["fixtures"])])
    rows.append(["unspecified sections", ", ".join(c["missing_sections"]) or "none"])
    return a + _table(["section", "contract"], rows) + [""]


def _controls_section(res: Mapping[str, Any], cid: str) -> list[str]:
    con = res["contracts"][cid]
    f_clean, f_edge = con["fixtures"]
    rows = []
    for r in res["runs"]:
        if r["workflow"] != cid or r["role"] != "negative_control":
            continue
        fx = {f["fixture_id"]: f for f in r["fixtures"]}
        rows.append([f"`{r['implementation']}`", _LANG[r["language"]],
                     f"{fx[f_clean]['expected_reason']} / {fx[f_clean]['observed_reason']}",
                     f"{fx[f_edge]['expected_reason']} / {fx[f_edge]['observed_reason']}",
                     f"{r['expected_record_outcome']} / {r['observed_record_outcome']}", _tick(r["ok"])])
    a = _table(["control", "language", f"`{f_clean}` expected / observed", f"`{f_edge}` expected / observed",
                "record outcome expected / observed", "ok"], rows)
    a += ["", "Defects and why each fixture does (or cannot) reveal them:", ""]
    a += [f"* `{nc['control_id']}` ({nc['origin']}) – {nc['defect']} {nc['why']}" for nc in con["negative_controls"]]
    return a + [""]


def _ref_runs_section(res: Mapping[str, Any], ids: Sequence[str]) -> list[str]:
    rows = []
    for r in res["runs"]:
        if r["workflow"] in ids and r["role"] == "reference":
            for f in r["fixtures"]:
                rows.append([r["workflow"], _LANG[r["language"]], f"`{r['task_id']}`", f"`{f['fixture_id']}`",
                             f["ground_truth"], f["observed_outcome"], _tick(f["observed_outcome"] == "pass")])
    return _table(["workflow", "language", "record", "fixture", "expected output", "outcome", "pass"], rows) + [""]


def _hand_section(res: Mapping[str, Any], ids: Sequence[str]) -> list[str]:
    a: list[str] = []
    for fid, h in res["hand_derived"].items():
        if h["contract_id"] not in ids:
            continue
        a += [f"**`{fid}`** (contract `{h['contract_id']}`)", ""]
        a += [f"* {w}" for w in h["working"]]
        a += [""] + _result_table(h["expected"])
        a += ["", f"Independent oracle reproduces these values exactly: {_tick(h['matches'])}", ""]
    return a


def _criteria_table(chk: Mapping[str, Any]) -> list[str]:
    return _table(["criterion", "required", "observed", "status"],
                  [[c["criterion"], c["required"], c["observed"], _tick(c["ok"])] for c in chk["criteria"]]) + [""]


def _parity_section(res: Mapping[str, Any], ids: Sequence[str]) -> list[str]:
    rows = [[p["workflow"], f"`{p['fixture_id']}`", p["rows_sql"], p["rows_python"], _tick(p["identical"])]
            for p in res["parity"] if p["workflow"] in ids and p["role"] == "reference"]
    ctl = [p for p in res["parity"] if p["workflow"] in ids and p["role"] == "negative_control"]
    return _table(["workflow", "fixture", "rows (SQL)", "rows (Pandas)", "identical (zero tolerance)"], rows) + [
        "", f"Negative controls: the SQL and Pandas versions return identical results on "
            f"{sum(1 for p in ctl if p['identical'])} of {len(ctl)} control × fixture runs (same defect in both "
            "languages).", ""]


def _run(res: Mapping[str, Any], cid: str, impl: str, lang: str) -> Mapping[str, Any]:
    return next(r for r in res["runs"] if (r["workflow"], r["implementation"], r["language"]) == (cid, impl, lang))


def _predicted_row(run: Mapping[str, Any], fid: str, key: Sequence[Any]) -> list[Any] | None:
    pred = next(f for f in run["fixtures"] if f["fixture_id"] == fid)["predicted"] or {}
    return next((row for row in pred.get("rows") or [] if row[:len(key)] == list(key)), None)


# (contract, fixture, group key, implementations, measure columns) highlighted from the observed outputs
_HIGHLIGHTS = (
    ("posted_totals", "posted_totals_edge", ("savings", "USD"),
     ("reference", "double_count", "cross_currency"), (2, 3)),
    ("regional_margin", "regional_margin_edge", ("EMEA", "GBP"),
     ("reference", "average_of_line_margins", "gross_sales_denominator"), (2, 3, 4)),
)


def _highlight_section(res: Mapping[str, Any], cid: str) -> list[str]:
    a: list[str] = []
    for hcid, fid, key, impls, cols in _HIGHLIGHTS:
        if hcid != cid:
            continue
        header = [o["name"] for o in res["contracts"][cid]["output_columns"]]
        rows = []
        for impl in impls:
            for lang in LANGUAGES:
                row = _predicted_row(_run(res, cid, impl, lang), fid, key)
                rows.append([f"`{impl}`", _LANG[lang]] + [_cell(row[i]) if row else "(no row)" for i in cols])
        a += [f"Observed {'/'.join(key)} row on `{fid}` (the case the guideline illustrates):", ""]
        a += _table(["implementation", "language"] + [header[i] for i in cols], rows) + [""]
    return a


def _edge_outputs_section(res: Mapping[str, Any], cid: str) -> list[str]:
    fid = res["contracts"][cid]["fixtures"][1]
    a = [f"<details><summary>Observed output of every implementation on <code>{fid}</code> (SQL)</summary>", ""]
    for impl in ["reference"] + [nc["control_id"] for nc in res["contracts"][cid]["negative_controls"]]:
        run = _run(res, cid, impl, "sql")
        f = next(x for x in run["fixtures"] if x["fixture_id"] == fid)
        a += [f"`{impl}` – outcome `{f['observed_outcome']}`; {f['detail']}", ""]
        a += _result_table(f["predicted"]) + [""]
    return a + ["</details>", ""]


def render_report(res: Mapping[str, Any], trace_names: Sequence[str] = ()) -> str:
    """Markdown report; every number is read from ``pilot_results.json`` (``res``)."""
    main_ids = res["exit_check"]["contracts"]
    fu_ids = res["follow_up_check"]["contracts"]
    main_ids = [c for c in res["contracts"] if c in main_ids]
    fu_ids = [c for c in res["contracts"] if c in fu_ids]
    v = res["verdict"]
    a = ["# Phase 1B two-workflow pilot – report", "",
         "Generated by `PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.pilot.run` from "
         "`pilot_results.json` (every number below is read from it). Supervisor guideline: Phase 1B deliverables, "
         "section 4. Evaluator: " + res["evaluator"]["scorer"] + "; comparison: " + res["evaluator"]["compare_rules"]
         + ".", "",
         f"**Pilot exit check: {v['pilot_exit_check']}** · follow-up cases: {v['follow_up_cases']} · "
         f"records valid (v2 schema): {_tick(v['records_valid'])} · validation gates: "
         f"{_tick(v['validation_gates_ok'])}", ""]

    a += ["## 1. Exit check", "",
          "Two contracts, four reference implementations, eight passing reference runs across clean and edge-case "
          "fixtures, and every deliberately wrong implementation rejected for the expected reason:", ""]
    a += _criteria_table(res["exit_check"])
    a += ["Reference runs (each run = one implementation scored by the evaluator on one fixture):", ""]
    a += _ref_runs_section(res, main_ids)

    a += ["## 2. Contracts", "",
          "Written before the reference code (`src/fincode_synth/pilot/contracts.py`). The `definitions`, output "
          "columns, grain, rounding and row-order rules are shown to the model in `schema.business_context`.", ""]
    for cid in main_ids:
        a += _contract_section(res["contracts"][cid])

    a += ["## 3. Fixtures", "",
          "Each fixture is generated once from typed rows and materialised as CSV (Pandas) and SQLite (SQL) by "
          "`tasks.fixtures.materialise`; *parity* means the SQLite table, the CSV parsed with the logical types and "
          "the typed source rows are identical. The guideline notes that the shipped SQLite fixture declares all 85 "
          "columns as TEXT and contains zero NULLs; these fixtures declare typed columns (decimal → REAL, date → ISO "
          "TEXT, integer → INTEGER) and contain real NULLs where the contracts define their handling.", ""]
    rows = []
    for fid, f in res["fixtures"].items():
        tables = ", ".join(f"{n} {t['rows']}" for n, t in f["tables"].items())
        nulls = "; ".join(f"{n}." + ", ".join(f"{c} {k}" for c, k in t["null_cells"].items())
                          for n, t in f["tables"].items() if t["null_cells"]) or "–"
        rows.append([f"`{fid}`", f["workflow"], f["kind"], tables, f["null_cells_total"], nulls,
                     _tick(f["parity_ok"])])
    a += _table(["fixture", "workflow", "kind", "rows", "NULL cells", "NULLs by column", "parity"], rows) + [""]
    t0 = next(iter(res["fixtures"].values()))["tables"]
    types = "; ".join(f"`{n}`: " + ", ".join(f"{c['column']} {c['declared']} ({c['logical']})"
                                             for c in t["columns"]) for n, t in t0.items())
    a += [f"Declared SQLite types (example `{next(iter(res['fixtures']))}`): {types}.", ""]
    for fid, f in res["fixtures"].items():
        a += [f"**`{fid}`** – {f['description']}" + (f" Seed {f['seed']}." if f["seed"] is not None else "")]
        a += [f"* {d}" for d in f["defects"] + f["notes"]]
        a += [""]

    a += ["## 4. Hand calculations", "",
          "Expected outputs of the edge-case fixtures were worked out by hand before the references were run "
          "(`src/fincode_synth/pilot/oracle.py`, `HAND_DERIVED`); they are the expected outputs stored in the "
          "records (`ground_truth: hand_derived`). Clean fixtures use the independent Decimal oracle.", ""]
    a += _hand_section(res, main_ids)

    a += ["## 5. Negative controls", "",
          "Each control is the reference template with exactly one argument changed (one defect). Reasons are "
          "`execution.compare.MISMATCH_CODES` (`match` = the fixture cannot reveal the defect and the control is "
          "expected to pass there). The record outcome uses the evaluator's precedence over the fixtures.", ""]
    for cid in main_ids:
        a += [f"### {res['contracts'][cid]['title']}", ""] + _controls_section(res, cid)
        a += _highlight_section(res, cid) + _edge_outputs_section(res, cid)

    a += ["## 6. SQL/Pandas parity", "",
          "Results of the SQL and Pandas references compared with zero numeric tolerance (row order ignored):", ""]
    a += _parity_section(res, main_ids)

    a += ["## 7. Follow-up cases", "",
          "Fiscal-period boundary and missing-value cases, run with the same machinery after the pilot.", ""]
    a += _criteria_table(res["follow_up_check"])
    for cid in fu_ids:
        a += _contract_section(res["contracts"][cid])
        base = res["contracts"][cid]["extends"]
        if base:
            same = all(_run(res, cid, "reference", lang)["code"] == _run(res, base, "reference", lang)["code"]
                       for lang in LANGUAGES)
            how = (f"the `{base}` references, unchanged (same code)" if same else
                   f"own SQL and Pandas references built from the `{base}` templates with the contract parameters")
            a += [f"References: {how}.", ""]
    a += _ref_runs_section(res, fu_ids)
    a += _hand_section(res, fu_ids)
    for cid in fu_ids:
        a += [f"Negative controls – {res['contracts'][cid]['title']}:", ""] + _controls_section(res, cid)
        a += _edge_outputs_section(res, cid)
    a += _parity_section(res, fu_ids)

    a += ["## 8. Records and traces", ""]
    a += _table(["contract", "SQL record", "Pandas record", "validation gates"],
                [[cid, f"`{ids['sql']}`", f"`{ids['python']}`",
                  _tick(all(all(g.values()) for g in res["validation_gates"][cid].values()))]
                 for cid, ids in res["records"].items()]) + [""]
    a += [f"v2 record-schema errors: {sum(len(e) for e in res['record_schema_errors'].values())}. Records are in "
          "`records.jsonl`; one row per implementation × fixture in `pilot_results.csv`."]
    if trace_names:
        a += ["", "Evaluation traces (`Scorer.trace`): " + ", ".join(f"`traces/{n}.json`" for n in trace_names) + "."]
    a += ["", f"Pilot exit check: {v['pilot_exit_check']}"]
    return "\n".join(a) + "\n"


# ------------------------------------------------------------------------------------ CLI
def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the Phase 1B two-workflow pilot.")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory (default: %(default)s)")
    args = ap.parse_args(argv)
    res = run_pilot(args.out)
    for name, chk in (("pilot exit check", res["exit_check"]), ("follow-up cases", res["follow_up_check"])):
        print(f"{name}: {'PASSED' if chk['passed'] else 'FAILED'}")
        for c in chk["criteria"]:
            print(f"  {_tick(c['ok'])} {c['criterion']}: {c['observed']}/{c['required']}")
    bad = [f"{r['workflow']}/{r['language']}/{r['implementation']}: expected {r['expected_record_outcome']}, "
           f"observed {r['observed_record_outcome']} ({r['fixture_outcomes']})" for r in res["runs"] if not r["ok"]]
    for b in bad:
        print("  ✗", b)
    print(f"wrote {args.out}/pilot_results.json, pilot_results.csv, records.jsonl, traces/, Pilot_Report.md")
    ok = res["exit_check"]["passed"] and res["follow_up_check"]["passed"] and res["verdict"]["records_valid"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
