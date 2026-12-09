"""Per-record quality gates of deliverable 1E (DESIGN.md §7; rules in ``configs/quality_rules.yaml``).

Outcomes are tri-state – ``pass`` / ``fail`` / ``not_verified`` – plus ``not_applicable``. The
evidence behind every outcome is recorded in ``Item.gate_notes`` (e.g. ``reexecuted``,
``explain:schema_only``, ``recorded:1B``), so a ``pass`` is never silently inferred.

* :func:`static_gates` evaluates the record-level gates that need no sandbox (provenance, metadata,
  reproducibility, ground truth, non-degeneracy, label grounding, determinism, Python syntax, and – for external
  SQL – an ``EXPLAIN`` re-check against the 1B schema-only database).
* :func:`reverify_internal` re-executes every internal (synthetic / paired) reference on every test
  fixture with the project sandbox (``execution.sql_runner`` / ``execution.py_runner``) and compares
  the output with the stored independent expected result (``execution.compare``). Identical
  ``(language, code, fixture)`` jobs run once.
* :func:`violations` applies a source profile (``internal`` / ``external``) and, for the
  partition-dependent ``deterministic`` gate, the partition kind (``training`` / ``evaluation``).
* ``duplicate_control`` and ``leakage_control`` are decided by :mod:`.dedup`, :mod:`.split` and
  :mod:`.leakage`; :func:`finalise` writes ``pass`` for every record that survived them.
"""
from __future__ import annotations

import ast
import json
import textwrap
import warnings
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..common.records import validate_record
from ..execution.compare import compare_results
from ..execution.sql_runner import explain_ok, run_sql
from ..ingest.sql_common import classify_sql_error
from ..tasks.build import is_degenerate
from ..tasks.grounding import ungrounded_labels
from .items import Item

try:
    from sqlparse import tokens as _T
    from sqlparse.lexer import tokenize as _sql_tokenize
except Exception:  # pragma: no cover - sqlparse is a Phase 1 requirement
    _T = None
    _sql_tokenize = None

__all__ = ["GATES", "PASS", "FAIL", "NV", "NA", "finalise", "parse_python", "python_nondeterminism",
           "reverify_internal", "sql_nondeterminism", "static_gates", "violations"]

PASS, FAIL, NV, NA = "pass", "fail", "not_verified", "not_applicable"
GATES = ("provenance", "schema_validity", "syntax", "execution", "financial_correctness", "ground_truth",
         "non_degenerate", "label_grounding", "deterministic", "duplicate_control", "leakage_control",
         "metadata_completeness", "reproducibility")
FINANCE_CORPORA = {"finance_sql", "finance_python", "paired_financial"}
_INDEPENDENT = {"independent_oracle", "hand_derived"}
_SQL_CLOCK = {"CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP"}
_SQL_RANDOM = {"RANDOM", "RANDOMBLOB"}
_PY_CLOCK_ATTRS = {"now", "today", "utcnow"}
_PY_RANDOM_MODULES = {"random", "secrets", "uuid"}
_SYNTAX_CLASSES = {"syntax_error", "multi_statement"}


def _b(v: Any) -> str:
    """Recorded boolean → outcome."""
    return PASS if v is True else FAIL if v is False else NV


# ------------------------------------------------------------------------------ determinism
def sql_nondeterminism(code: str) -> list[str]:
    """Clock / randomness dependencies of one SQL statement (token-level, comments ignored)."""
    if _sql_tokenize is None:  # pragma: no cover
        up = code.upper()
        return sorted({k for k in _SQL_CLOCK | {"'NOW'"} if k in up})
    toks = [(tt, v) for tt, v in _sql_tokenize(code) if tt not in _T.Whitespace and tt not in _T.Comment
            and tt is not _T.Newline]
    out: set[str] = set()
    for i, (tt, v) in enumerate(toks):
        up = v.upper()
        nxt = toks[i + 1][1] if i + 1 < len(toks) else ""
        if up in _SQL_CLOCK and (tt in _T.Keyword or tt in _T.Name):
            out.add(up)
        elif (tt in _T.Literal.String or tt in _T.String.Symbol) and v.strip("'\"").strip().lower() == "now":
            out.add("'now'")
        elif up in _SQL_RANDOM and nxt == "(":
            out.add(up + "()")
    return sorted(out)


def parse_python(code: str) -> ast.AST | None:
    """``ast.parse`` with the fallbacks used for benchmark references: dedented code, then a
    function body wrapped in ``def``. ``None`` when nothing parses."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        for cand in (code, textwrap.dedent(code), "def _body():\n" + textwrap.indent(textwrap.dedent(code), "    ")):
            try:
                return ast.parse(cand)
            except (SyntaxError, ValueError):
                continue
    return None


def python_nondeterminism(code: str) -> list[str] | None:
    """Clock / randomness dependencies of Python code (AST); ``None`` if the code does not parse."""
    tree = parse_python(code)
    if tree is None:
        return None
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute):
                if f.attr in _PY_CLOCK_ATTRS:
                    out.add(f".{f.attr}()")
                if f.attr == "time" and isinstance(f.value, ast.Name) and f.value.id == "time":
                    out.add("time.time()")
                if f.attr == "sample" and not any(k.arg == "random_state" for k in node.keywords):
                    out.add(".sample() without random_state")
            for a in node.args:
                if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.strip().lower() in {"now", "today"}:
                    out.add("'now'/'today' literal")
        elif isinstance(node, ast.Attribute) and node.attr == "random" and isinstance(node.value, ast.Name) \
                and node.value.id in {"np", "numpy"}:
            out.add("numpy.random")
        elif isinstance(node, ast.Import):
            for al in node.names:
                if al.name.split(".")[0] in _PY_RANDOM_MODULES:
                    out.add(f"import {al.name}")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in _PY_RANDOM_MODULES:
            out.add(f"from {node.module} import")
    return sorted(out)


# ---------------------------------------------------------------------------- static gates
def _test_mode(rec: Mapping[str, Any]) -> str:
    """``expected`` (tests with expected outputs), ``unexecuted`` (tests or an external harness
    exist but no expected output was produced) or ``none`` (no tests by design)."""
    tests = rec.get("tests") or []
    if any(t.get("expected") is not None for t in tests):
        return "expected"
    lin = rec.get("lineage") or {}
    if tests or str(lin.get("ground_truth", "")).startswith("deferred"):
        return "unexecuted"
    return "none"


_REQUIRED_META = ("task_type", "task_category", "difficulty", "domain", "template_family_id")


def _metadata(rec: Mapping[str, Any]) -> tuple[str, str]:
    errs = validate_record(rec)
    missing = [f for f in _REQUIRED_META if not rec.get(f)]
    if not (rec.get("intent") or {}).get("style"):
        missing.append("intent.style")
    if not (rec.get("schema") or {}).get("db_id"):
        missing.append("schema.db_id")
    if not (rec.get("source") or {}).get("source_record_id"):
        missing.append("source.source_record_id")
    if errs or missing:
        return FAIL, "; ".join(errs + [f"missing {m}" for m in missing])[:300]
    return PASS, "validate_record"


class ExplainCache:
    """``EXPLAIN`` results per (database, SQL), so repeated gold queries are compiled once."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str], tuple[bool, str | None]] = {}
        self.calls = 0

    def check(self, code: str, db: Path) -> tuple[bool, str | None]:
        key = (str(db), code)
        hit = self._cache.get(key)
        if hit is None:
            self.calls += 1
            hit = explain_ok(code, db)
            self._cache[key] = hit
        return hit


def static_gates(it: Item, rec: Mapping[str, Any], *, schema_db_dir: Path | None, explain: ExplainCache | None,
                 internal: bool) -> None:
    """Fill ``it.gates`` / ``it.gate_notes`` with the record-level gates (see module docstring)."""
    g, n = it.gates, it.gate_notes
    src, lin = rec.get("source") or {}, rec.get("lineage") or {}
    recorded = (rec.get("validation") or {}).get("gates") or {}
    val = rec.get("validation") or {}
    code = (rec.get("reference") or {}).get("code") or ""

    ok = bool(src.get("dataset") and src.get("license") and (src.get("url") or lin.get("generator")))
    g["provenance"], n["provenance"] = (PASS if ok else FAIL), "source.dataset/license/url|generator"
    g["metadata_completeness"], n["metadata_completeness"] = _metadata(rec)
    trans = lin.get("transformations")
    ok = bool(rec.get("dataset_version") and isinstance(trans, list) and trans
              and (isinstance(lin.get("seed"), int) or src.get("source_version")))
    g["reproducibility"], n["reproducibility"] = (PASS if ok else FAIL), "dataset_version+transformations+seed|source_version"

    # ground truth and non-degeneracy from the stored tests
    mode = _test_mode(rec)
    tests = rec.get("tests") or []
    with_exp = [t for t in tests if t.get("expected") is not None]
    if mode == "expected":
        if any(t.get("ground_truth") in _INDEPENDENT for t in with_exp):
            g["ground_truth"], n["ground_truth"] = PASS, "independent expected output"
        else:
            g["ground_truth"], n["ground_truth"] = FAIL, "only gold_execution expected outputs"
        if any(not is_degenerate(t["expected"]) for t in with_exp):
            g["non_degenerate"], n["non_degenerate"] = PASS, "tasks.build.is_degenerate"
        elif recorded.get("non_degenerate") is True:
            g["non_degenerate"], n["non_degenerate"] = PASS, "degenerate output allowed by contract (recorded)"
        else:
            g["non_degenerate"], n["non_degenerate"] = FAIL, "all expected outputs degenerate"
    elif mode == "unexecuted":
        g["ground_truth"] = g["non_degenerate"] = NV
        n["ground_truth"] = n["non_degenerate"] = "no expected output (gold execution pending / harness deferred)"
    else:
        g["ground_truth"] = g["non_degenerate"] = NA
        n["ground_truth"] = n["non_degenerate"] = "no tests by design (snippet fragment)"

    # determinism
    if it.language == "sql":
        reasons: list[str] | None = sql_nondeterminism(code)
    else:
        reasons = python_nondeterminism(code)
    if reasons is None:
        g["deterministic"], n["deterministic"] = NV, "unparseable"
    else:
        g["deterministic"] = FAIL if reasons else PASS
        n["deterministic"] = ",".join(reasons) or "no clock/random dependency"
    if g["deterministic"] == FAIL:
        it.flags.add("nondeterministic_reference")

    if internal:
        # every label the reference writes into its output must be stated in the model input
        gaps = ungrounded_labels(code, it.language, tests, (rec.get("intent") or {}).get("text") or "",
                                 rec.get("schema") or {})
        g["label_grounding"] = FAIL if gaps else PASS
        n["label_grounding"] = ("ungrounded: " + ", ".join(gaps[:5])) if gaps else "tasks.grounding"
        # syntax / schema / execution / correctness are re-executed by reverify_internal; until then
        # the generator's recorded outcomes stand (evidence "recorded")
        for gate in ("syntax", "schema_validity", "execution", "financial_correctness"):
            g[gate], n[gate] = _b(recorded.get(gate)), "recorded:generator"
        return

    g["label_grounding"], n["label_grounding"] = NA, "external benchmark text used as published"
    # ----------------------------------------------------------------- external benchmarks
    if it.language == "python":
        tree = parse_python(code)
        g["syntax"], n["syntax"] = (PASS, "ast.parse") if tree is not None else (FAIL, "ast.parse failed")
        g["schema_validity"], n["schema_validity"] = NA, "placeholder schema (no relational schema)"
    else:
        db = (schema_db_dir / f"{it.db_id}.sqlite") if schema_db_dir else None
        if explain is not None and db is not None and db.exists():
            ok_e, err = explain.check(code, db)
            cls = classify_sql_error(err)
            if ok_e:
                g["syntax"] = g["schema_validity"] = PASS
            elif cls in _SYNTAX_CLASSES:
                g["syntax"], g["schema_validity"] = FAIL, NV
            else:
                g["syntax"], g["schema_validity"] = PASS, FAIL
            n["syntax"] = n["schema_validity"] = f"explain:schema_only{'' if ok_e else ':' + str(cls)}"
        else:
            g["syntax"], g["schema_validity"] = _b(val.get("syntax_ok")), _b(recorded.get("schema_validity"))
            n["syntax"] = n["schema_validity"] = f"recorded:1B {recorded.get('explain_mode', '')}".strip()
    exec_ok = val.get("exec_ok")
    if exec_ok is not None:
        g["execution"], n["execution"] = _b(exec_ok), "recorded:1B gold execution"
    elif mode == "none":
        g["execution"], n["execution"] = NA, "snippet without inputs (not executable)"
    else:
        g["execution"] = NV
        n["execution"] = ("gold SQL not executed: database not retrievable (gateway block)" if it.language == "sql"
                          else "not executed: official harness / asserts deferred")
        it.flags.add("execution_not_verified")
    if it.corpus in FINANCE_CORPORA:
        g["financial_correctness"] = _b(val.get("matches_expected"))
        n["financial_correctness"] = "no independent expected output" if g["financial_correctness"] == NV else "recorded"
    else:
        g["financial_correctness"], n["financial_correctness"] = NA, "general / non-financial benchmark"


# ------------------------------------------------------------------- internal re-execution
def _fixture_tables(fdir: Path, cache: dict[Path, dict[str, Any]]) -> dict[str, Any] | None:
    if fdir not in cache:
        p = fdir / "fixture.json"
        cache[fdir] = json.loads(p.read_text(encoding="utf-8"))["tables"] if p.exists() else None
    return cache[fdir]


def reverify_internal(items: Sequence[Item], fixture_root: Callable[[Item], Path],
                      sandbox_factory: Callable[[], Any] | None = None) -> dict[str, int]:
    """Re-execute internal references on every test fixture and overwrite syntax, schema_validity,
    execution and financial_correctness with the observed outcomes (evidence ``reexecuted``).
    Records whose fixtures are missing keep the recorded generator outcomes. Returns statistics."""
    stats: Counter = Counter()
    meta: dict[Path, Any] = {}
    jobs: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    sandbox = None
    try:
        for it in items:
            rec = it.record or {}
            code = rec["reference"]["code"]
            tests = rec.get("tests") or []
            root = fixture_root(it)
            fdirs = [root / t["fixture_id"] for t in tests]
            if not tests or not all((d / "fixture.json").exists() for d in fdirs):
                stats["fixtures_missing"] += 1
                continue
            names = [t["name"] for t in (rec.get("schema") or {}).get("tables") or []]
            syntax_ok = schema_ok = exec_ok = correct = True
            for t, fdir in zip(tests, fdirs):
                tables = _fixture_tables(fdir, meta) or {}
                if any(nm not in tables for nm in names):
                    schema_ok = False
                key = (it.language, code, str(fdir), ",".join(names))
                res = jobs.get(key)
                if res is None:
                    stats["executions"] += 1
                    if it.language == "sql":
                        ok_e, err = explain_ok(code, fdir / "fixture.sqlite")
                        run = run_sql(code, fdir / "fixture.sqlite")
                        res = {"explain": ok_e, "explain_class": classify_sql_error(err), "ok": run.ok,
                               "result": run.result if run.ok else None, "truncated": run.truncated}
                    else:
                        if sandbox is None:
                            if sandbox_factory is None:
                                raise RuntimeError("a PythonSandbox factory is required for Pandas references")
                            sandbox = sandbox_factory()
                            sandbox.start()
                        spec = {nm: {"file": f"{nm}.csv", "types": {c["name"]: c["type"] for c in tables[nm]["columns"]}}
                                for nm in names if nm in tables}
                        run = sandbox.run(code, fixture_dir=fdir, tables=spec)
                        res = {"explain": parse_python(code) is not None, "explain_class": None, "ok": run.ok,
                               "result": run.result if run.ok else None, "truncated": run.truncated}
                    jobs[key] = res
                if not res["explain"]:
                    if it.language == "python" or res["explain_class"] in _SYNTAX_CLASSES:
                        syntax_ok = False
                    schema_ok = False
                if not res["ok"] or res["truncated"]:
                    exec_ok = False
                match, _ = compare_results(res["result"], t.get("expected"), rec.get("compare_rules") or {})
                correct = correct and match
            g, n = it.gates, it.gate_notes
            g["syntax"], g["schema_validity"] = (PASS if syntax_ok else FAIL), (PASS if schema_ok else FAIL)
            g["execution"], g["financial_correctness"] = (PASS if exec_ok else FAIL), (PASS if correct else FAIL)
            for gate in ("syntax", "schema_validity", "execution", "financial_correctness"):
                n[gate] = f"reexecuted:{len(tests)} fixtures"
            stats["records_reexecuted"] += 1
            stats["records_all_pass"] += int(syntax_ok and schema_ok and exec_ok and correct)
    finally:
        if sandbox is not None:
            sandbox.close()
    return dict(stats)


# ---------------------------------------------------------------------------- profiles
def allowed(rules: Mapping[str, Any], source: str, gate: str, kind: str = "training") -> list[str]:
    prof = rules["profiles"][rules["source_profiles"][source]]
    spec = prof[gate]
    if isinstance(spec, Mapping):
        spec = spec[kind]
    return list(spec)


def violations(it: Item, rules: Mapping[str, Any], kind: str = "training",
               gates: Iterable[str] | None = None) -> list[str]:
    """Gates whose outcome is not allowed by the item's profile (``kind`` = training/evaluation).
    Gates not yet decided (missing) are ignored."""
    out = []
    for gate in gates or GATES:
        if gate not in it.gates:
            continue
        if it.gates[gate] not in allowed(rules, it.source, gate, kind):
            out.append(f"{gate}={it.gates[gate]}")
    return out


def finalise(items: Iterable[Item]) -> None:
    """Kept records passed dedup and leakage control; excluded ones carry the failing gate."""
    for it in items:
        for gate in ("duplicate_control", "leakage_control"):
            if gate not in it.gates:
                it.gates[gate] = PASS if it.kept else NV
                it.gate_notes.setdefault(gate, "" if it.kept else f"not reached ({it.stage})")


def gate_vector(it: Item, codes: Mapping[str, str]) -> str:
    """Compact outcome string in ``GATES`` order (e.g. ``PPPVAVVPPPPP``)."""
    return "".join(codes[it.gates.get(g, NV)] for g in GATES)


def gates_from_vector(vec: str, codes: Mapping[str, str]) -> dict[str, str]:
    inv = {v: k for k, v in codes.items()}
    return {g: inv[c] for g, c in zip(GATES, vec)}
