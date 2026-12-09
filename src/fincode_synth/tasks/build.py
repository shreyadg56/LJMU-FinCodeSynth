"""Validate task families against independent oracles and emit v2 records (DESIGN.md §6–7).

For every :class:`~fincode_synth.tasks.spec.TaskSpec` and every fixture it lists:

1. the oracle (a pure-Python implementation of the business rule over plain row dicts) produces
   the **expected** result – it never sees the SQL/Pandas reference;
2. each reference is executed in the sandbox (SQL: read-only SQLite; Pandas: isolated worker);
3. the reference output is compared with the expected output using the task's rules.

The per-record ``validation.gates`` cover syntax, schema validity, execution, financial
correctness (reference == oracle on *every* fixture), ground truth, non-degeneracy, label grounding
(every label the reference invents is stated in the model input, :mod:`.grounding`), provenance,
metadata completeness and reproducibility. Duplicate and leakage gates are added by 1E.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..common.keys import record_keys
from ..execution.compare import compare_results
from ..execution.py_runner import PythonSandbox
from ..execution.results import frame_result
from ..execution.sql_runner import explain_ok, run_sql
from .fixtures import Fixture, pandas_tables, schema_context
from .grounding import ungrounded_labels
from .spec import TaskSpec

__all__ = ["DATASET_VERSION", "FamilyReport", "FixtureSet", "emit_records", "is_degenerate", "record_schema",
           "validate_family"]

DATASET_VERSION = "2.0.0"


@dataclass
class FixtureSet:
    """Materialised fixtures: ``{fixture_id: (Fixture, directory)}``."""

    items: dict[str, tuple[Fixture, Path]]

    def get(self, fid: str) -> tuple[Fixture, Path]:
        return self.items[fid]


@dataclass
class FamilyReport:
    family_id: str
    expected: dict[str, dict[str, Any]] = field(default_factory=dict)  # fixture -> result
    runs: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)  # lang -> fixture -> info
    gates: dict[str, dict[str, bool]] = field(default_factory=dict)  # lang -> gate -> bool
    label_gaps: dict[str, dict[int, list[str]]] = field(default_factory=dict)  # lang -> variant no. -> labels

    def passed(self, lang: str) -> bool:
        return all(self.gates.get(lang, {"missing": False}).values())


def is_degenerate(res: Mapping[str, Any] | None) -> bool:
    """Empty, all-null or all-zero results carry little evidence of correctness."""
    if not res:
        return True
    rows = res.get("rows") or []
    if not rows:
        return True
    cells = [v for r in rows for v in r]
    if all(v is None for v in cells):
        return True
    nums = [v for v in cells if isinstance(v, (int, float)) and not isinstance(v, bool)]
    others = [v for v in cells if not (isinstance(v, (int, float)) and not isinstance(v, bool)) and v is not None]
    return bool(nums) and not others and all(v == 0 for v in nums)


def _oracle_result(spec: TaskSpec, fx: Fixture) -> dict[str, Any]:
    res = spec.oracle(fx.rows())
    if "kind" not in res:  # allow oracles to return {"columns": [...], "rows": [...]}
        res = frame_result(res["columns"], res["rows"])
    return res


def record_schema(spec: TaskSpec, fixtures: FixtureSet) -> dict[str, Any]:
    """The schema context shared by every record of a family (what the model sees besides the intent)."""
    primary_fx, _ = fixtures.get(spec.fixtures[0])
    schema = schema_context(primary_fx, spec.tables, spec.schema_id)
    schema["business_context"] = {
        "reporting_currency": spec.business_context.get("reporting_currency"),
        "as_of_date": spec.business_context.get("as_of_date"),
        "fiscal_year_start_month": spec.business_context.get("fiscal_year_start_month"),
        "rule_ids": list(spec.rule_ids),
        **{k: v for k, v in spec.business_context.items()
           if k not in {"reporting_currency", "as_of_date", "fiscal_year_start_month"}},
    }
    return schema


def validate_family(spec: TaskSpec, fixtures: FixtureSet, sandbox: PythonSandbox | None) -> FamilyReport:
    rep = FamilyReport(spec.family_id)
    for fid in spec.fixtures:
        fx, _ = fixtures.get(fid)
        rep.expected[fid] = _oracle_result(spec, fx)
    schema = record_schema(spec, fixtures)
    tests = [{"expected": rep.expected[fid]} for fid in spec.fixtures]
    for lang in spec.languages():
        code = spec.sql if lang == "sql" else spec.pandas
        assert code is not None
        runs: dict[str, dict[str, Any]] = {}
        syntax_ok = schema_ok = True
        for fid in spec.fixtures:
            fx, fdir = fixtures.get(fid)
            missing = [t for t in spec.tables if t not in fx.tables]
            if missing:
                schema_ok = False
            if lang == "sql":
                ok_explain, err = explain_ok(code, fdir / "fixture.sqlite")
                if not ok_explain:
                    schema_ok = False
                    if err and "syntax error" in err:
                        syntax_ok = False
                run = run_sql(code, fdir / "fixture.sqlite")
            else:
                try:
                    ast.parse(code)
                except SyntaxError:
                    syntax_ok = False
                if sandbox is None:
                    raise RuntimeError("a PythonSandbox is required for Pandas references")
                run = sandbox.run(code, fixture_dir=fdir, tables=pandas_tables(fx, spec.tables))
            match, reason = compare_results(run.result if run.ok else None, rep.expected[fid], spec.compare)
            runs[fid] = {"ok": run.ok, "error": run.error, "error_type": run.error_type,
                         "match": match, "reason": reason, "result": run.result, "elapsed_s": run.elapsed_s}
        rep.runs[lang] = runs
        gaps = {vi: g for vi, var in enumerate(spec.variants, start=1)
                if (g := ungrounded_labels(code, lang, tests, var.text, schema))}
        rep.label_gaps[lang] = gaps
        rep.gates[lang] = {
            "syntax": syntax_ok,
            "schema_validity": schema_ok,
            "execution": all(r["ok"] and not (r["result"] or {}).get("truncated") for r in runs.values()),
            "financial_correctness": all(r["match"] for r in runs.values()),
            "ground_truth": spec.ground_truth != "gold_execution",
            "non_degenerate": spec.allow_degenerate or any(not is_degenerate(e) for e in rep.expected.values()),
            "label_grounding": not gaps,
            "provenance": bool(spec.source.get("dataset") and spec.source.get("license")
                               and (spec.source.get("url") or spec.lineage.get("generator"))),
            "metadata_completeness": bool(spec.contract.get("output_grain") is not None and spec.task_type
                                          and spec.schema_id and spec.variants),
            "reproducibility": bool(spec.lineage.get("generator_version") or spec.source.get("source_version")),
        }
    return rep


def emit_records(spec: TaskSpec, rep: FamilyReport, fixtures: FixtureSet) -> list[dict[str, Any]]:
    """One record per (language × intent variant). Records carry the validation outcome; callers
    decide whether failing families are kept (they never are for curated corpora)."""
    schema = record_schema(spec, fixtures)
    canonical = spec.variants[0].text
    out = []
    for lang in spec.languages():
        code = spec.sql if lang == "sql" else spec.pandas
        corpus = spec.corpus_base if spec.corpus_base in {"paired_financial", "external_eval"} \
            else f"{spec.corpus_base}_{lang}"
        tests = [{"fixture_id": fid, "expected": rep.expected[fid], "ground_truth": spec.ground_truth}
                 for fid in spec.fixtures]
        runs = rep.runs[lang]
        for vi, var in enumerate(spec.variants, start=1):
            rec = {
                "task_id": f"{spec.family_id}-{vi:02d}-{'SQL' if lang == 'sql' else 'PY'}",
                "task_family_id": spec.family_id,
                "template_family_id": spec.template_id,
                "dataset_version": DATASET_VERSION,
                "corpus": corpus,
                "language": lang,
                "dialect": "sqlite" if lang == "sql" else "pandas",
                "domain": spec.domain,
                "task_type": spec.task_type,
                "task_category": spec.task_category,
                "difficulty": spec.difficulty,
                "source": {"dataset": "", "source_record_id": "", "data_origin": "synthetic", "license": "",
                           "source_version": "", "url": "", **spec.source},
                "intent": {"text": var.text, "style": var.style, "canonical": canonical,
                           "ambiguity_status": var.ambiguity_status},
                "schema": schema,
                "reference": {"code": code, "result_variable": "result" if lang == "python" else None},
                "contract": {"output_grain": [], "measures": [], "units": None, "currency_basis": None,
                             "revenue_basis": None, "order_matters": bool(spec.compare.get("order_matters")),
                             **spec.contract},
                "compare_rules": dict(spec.compare),
                "tests": tests,
                "lineage": {"generator": "", "generator_version": "", "seed": None, "template_id": spec.template_id,
                            "transformations": [], **spec.lineage},
                "validation": {
                    "syntax_ok": rep.gates[lang]["syntax"],
                    "exec_ok": rep.gates[lang]["execution"],
                    "matches_expected": rep.gates[lang]["financial_correctness"],
                    "gates": dict(rep.gates[lang]),
                    "fixture_results": {fid: {"ok": r["ok"], "match": r["match"], "reason": r["reason"],
                                              "error_type": r["error_type"]} for fid, r in runs.items()},
                },
                "split": None,
                "eval_slices": list(spec.eval_tags),
            }
            rec["keys"] = {k: v for k, v in record_keys(rec).items()
                           if k in {"code_exact", "code_norm", "code_shape", "code_struct", "intent_template",
                                    "prompt_schema"}}
            out.append(rec)
    return out


def build_all(specs: Iterable[TaskSpec], fixtures: FixtureSet) -> tuple[list[dict[str, Any]], list[FamilyReport]]:
    """Validate every family and emit its records (failing families are returned too, flagged)."""
    records: list[dict[str, Any]] = []
    reports: list[FamilyReport] = []
    with PythonSandbox() as sb:
        for spec in specs:
            rep = validate_family(spec, fixtures, sb)
            reports.append(rep)
            records.extend(emit_records(spec, rep, fixtures))
    return records, reports
