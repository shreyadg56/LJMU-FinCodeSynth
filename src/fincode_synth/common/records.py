"""Unified record schema v2 validator (DESIGN.md §6; JSON Schema in ``configs/record_schema_v2.json``).

The validator is dependency-free (no ``jsonschema``): it checks required fields, enumerations,
identifier formats, test structure and the prompt-hygiene rule that hidden material (reference,
tests, contract, validation) is never part of the model input.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

__all__ = ["CORPORA", "MODEL_INPUT_FIELDS", "model_input", "validate_record", "validate_records"]

CORPORA = ("general_sql", "general_python", "finance_sql", "finance_python", "paired_financial", "external_eval")
LANGUAGES = ("sql", "python")
DIALECTS = ("sqlite", "pandas")
DOMAINS = ("retail", "banking", "accounting", "trading", "risk", "regulatory", "corporate_reporting", "general")
CATEGORIES = ("loading", "filtering", "cleaning", "joining", "aggregation", "validation", "reconciliation",
              "reshaping", "calculation")
DIFFICULTIES = ("basic", "intermediate", "advanced")
ORIGINS = ("synthetic", "real", "derived", "benchmark")
STYLES = ("formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound")
AMBIGUITY = ("unambiguous", "resolved_by_context", "requires_clarification")
GROUND_TRUTH = ("independent_oracle", "hand_derived", "gold_execution", "none")
ADDITIVITY = ("additive", "semi_additive", "non_additive", "identifier", "attribute", None)
# None = logical type not recoverable from an external source schema (some FINCH / Spider columns)
LOGICAL_TYPES = ("text", "integer", "decimal", "date", "datetime", "boolean", None)

MODEL_INPUT_FIELDS = ("intent.text", "schema")  # schema includes schema.business_context
_TASK_ID = re.compile(r"^FCS2-[A-Z0-9]+-[A-Z0-9_]+-[A-Za-z0-9_.]+-\d{2}-(SQL|PY)$")


def _req(rec: Mapping[str, Any], path: str, errors: list[str]) -> Any:
    cur: Any = rec
    for part in path.split("."):
        if not isinstance(cur, Mapping) or part not in cur:
            errors.append(f"missing {path}")
            return None
        cur = cur[part]
    return cur


def _enum(val: Any, allowed: Iterable[Any], path: str, errors: list[str]) -> None:
    if val not in tuple(allowed):
        errors.append(f"{path}={val!r} not in {tuple(allowed)}")


def validate_record(rec: Mapping[str, Any]) -> list[str]:
    """Return a list of schema errors (empty when valid)."""
    e: list[str] = []
    tid = _req(rec, "task_id", e)
    fam = _req(rec, "task_family_id", e)
    if isinstance(tid, str) and not _TASK_ID.match(tid):
        e.append(f"task_id {tid!r} does not match FCS2-<SRC>-<DOMAIN>-<n>-<vv>-<LANG>")
    if isinstance(tid, str) and isinstance(fam, str) and not tid.startswith(fam + "-"):
        e.append("task_id must start with task_family_id")
    for f in ("template_family_id", "dataset_version", "task_type"):
        v = _req(rec, f, e)
        if v is not None and not v:
            e.append(f"empty {f}")
    _enum(_req(rec, "corpus", e), CORPORA, "corpus", e)
    lang = _req(rec, "language", e)
    _enum(lang, LANGUAGES, "language", e)
    dialect = _req(rec, "dialect", e)
    _enum(dialect, DIALECTS, "dialect", e)
    if lang == "sql" and dialect != "sqlite" or lang == "python" and dialect != "pandas":
        e.append("language/dialect mismatch")
    _enum(_req(rec, "domain", e), DOMAINS, "domain", e)
    _enum(_req(rec, "task_category", e), CATEGORIES, "task_category", e)
    _enum(_req(rec, "difficulty", e), DIFFICULTIES, "difficulty", e)
    for f in ("source.dataset", "source.license"):
        if not _req(rec, f, e):
            e.append(f"empty {f}")
    _enum(_req(rec, "source.data_origin", e), ORIGINS, "source.data_origin", e)
    if not _req(rec, "intent.text", e):
        e.append("empty intent.text")
    _enum(_req(rec, "intent.style", e), STYLES, "intent.style", e)
    _enum(_req(rec, "intent.ambiguity_status", e), AMBIGUITY, "intent.ambiguity_status", e)
    tables = _req(rec, "schema.tables", e) or []
    if not tables:
        e.append("schema.tables is empty")
    for t in tables:
        if not t.get("name"):
            e.append("schema table without name")
        if not t.get("columns"):
            e.append(f"schema table {t.get('name')} has no columns")
        for c in t.get("columns") or []:
            if not c.get("name") or not c.get("type"):
                e.append(f"column without name/type in {t.get('name')}")
            if c.get("additivity") not in ADDITIVITY:
                e.append(f"bad additivity on {t.get('name')}.{c.get('name')}")
            if "logical_type" in c and c["logical_type"] not in LOGICAL_TYPES:
                e.append(f"bad logical_type {c['logical_type']!r} on {t.get('name')}.{c.get('name')}")
    defs = ((rec.get("schema") or {}).get("business_context") or {}).get("definitions")
    if defs is not None and not (isinstance(defs, Mapping)
                                 and all(isinstance(k, str) and isinstance(v, str) for k, v in defs.items())):
        e.append("schema.business_context.definitions must map terms to definition strings")
    if not _req(rec, "reference.code", e):
        e.append("empty reference.code")
    tests = _req(rec, "tests", e)
    if isinstance(tests, list):
        # curated finance/paired records must carry executable tests; general and external
        # benchmark records may rely on their source's own protocol (recorded in lineage)
        if not tests and rec.get("corpus") in {"finance_sql", "finance_python", "paired_financial"}:
            e.append("no tests")
        for t in tests:
            if not t.get("fixture_id"):
                e.append("test without fixture_id")
            _enum(t.get("ground_truth"), GROUND_TRUTH, "tests[].ground_truth", e)
            exp = t.get("expected")
            if exp is not None and ("columns" not in exp or "rows" not in exp):
                e.append("test expected result is not canonical")
    _req(rec, "lineage", e)
    _req(rec, "validation", e)
    return e


def validate_records(records: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    """``{task_id: errors}`` for invalid records only, plus duplicate task ids."""
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for r in records:
        tid = str(r.get("task_id"))
        errs = validate_record(r)
        if tid in seen:
            errs.append("duplicate task_id")
        seen.add(tid)
        if errs:
            out[tid] = errs
    return out


def model_input(rec: Mapping[str, Any]) -> dict[str, Any]:
    """The only material a model may see at inference: intent text and schema (with business
    context). Reference code, tests, contract and validation are excluded by construction."""
    return {"intent": rec["intent"]["text"], "schema": rec["schema"], "language": rec["language"],
            "dialect": rec["dialect"]}
