"""DS-1000 ingestion: independent *evaluation-only* benchmark (Pandas subset).

Provenance
----------
* Hugging Face dataset ``xlangai/DS-1000`` (Lai et al., 2023, "DS-1000: A Natural and Reliable
  Benchmark for Data Science Code Generation", ICML). One file, ``test.jsonl`` (1,000 problems),
  pinned to a commit ``revision``. Licence CC BY-SA 4.0 (dataset card).
* Each line: ``prompt`` (official prompt: ``Problem:`` statement + ``A:`` setup code + solution
  marker), ``reference_code``, ``code_context`` (official test harness, **Python code**) and
  ``metadata`` (``problem_id, library_problem_id, library, test_case_cnt, perturbation_type,
  perturbation_origin_id``).

Rules
-----
* Pandas subset = ``metadata.library == "Pandas"`` (nothing else is filtered).
* The official protocol is retained verbatim: ``prompt``, ``code_context`` and ``metadata`` are
  copied into ``lineage.source_protocol``. ``code_context`` is stored as *text*; it is never
  imported, compiled or executed by this module.
* ``intent.text`` = the natural-language problem statement: the prompt text after the leading
  ``Problem:`` and before the final ``\\nA:\\n`` marker (it still contains the example frames the
  author pasted, which are part of the question).
* ``reference.code`` = ``reference_code`` byte for byte. 16 problems use the function-body style
  (``def f(df=...):`` in the prompt); their reference is an indented body, so syntax is checked on
  ``textwrap.dedent(code)`` and the record says ``reference_style = function_body``.
* ``result_variable = "result"``: every Pandas harness reads ``test_env["result"]``.
* ``schema``: a pseudo-schema derived **only from model-visible material** - the setup code in the
  prompt (between ``A:\\n<code>`` and ``</code>``) is parsed with ``ast`` (never executed); each
  ``name = pd.DataFrame({...})`` / ``DataFrame(..., columns=[...])`` assignment becomes a pseudo
  table with its literal column names. When nothing is derivable the placeholder
  ``ds1000:none`` schema is used.
* ``tests = []`` and ground truth is deferred: DS-1000 is scored by its own harness
  (``gold_execution`` semantics) which needs the DS-1000 environment (``environment.yml``).
* ``task_family_id`` = task id minus ``-01-PY``; ``template_family_id`` = ``ds1000:origin<k>``
  where ``k`` is the ``library_problem_id`` of the perturbation origin, so 1E can keep all
  perturbations of one origin problem together.

CLI::

    python -m fincode_synth.ingest.ds1000 download|transform|profile|all [--revision SHA]
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import re
import textwrap
from typing import Any, Mapping, Sequence

from ..common.io import iter_jsonl, write_jsonl
from ..common.records import validate_record
from ..execution.py_runner import check_policy
from .base import hf_dataset_info, hf_resolve_url, raw_dir, utc_now, write_manifest
from .py_common import (fetch, INTERIM_ROOT, general_record, hf_tree, length_stats, none_schema, parse_quiet, quiet,
                        write_report_json)

SOURCE_ID = "ds1000"
REPO = "xlangai/DS-1000"
PINNED_REVISION = "5971d92ccc491efd513c72e5f80e1e97a07a269b"  # 2026-11-19 "Update README.md"
FILES = ("test.jsonl", "README.md", "environment.yml")
HOMEPAGE = "https://ds1000-code-gen.github.io/"
CITATION = ("Lai, Y., Li, C., Wang, Y., Zhang, T., Zhong, R., Zettlemoyer, L., Yih, W., Fried, D., Wang, S. "
            "and Yu, T. (2023) 'DS-1000: A Natural and Reliable Benchmark for Data Science Code Generation', "
            "Proceedings of ICML 2023, PMLR 202, pp. 18319-18345.")
LICENSE = "CC-BY-SA-4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
OUT_DIR = INTERIM_ROOT / SOURCE_ID


# ------------------------------------------------------------------------------- parsing rules
def split_prompt(prompt: str) -> tuple[str, str]:
    """``(problem_statement, setup_code)`` from an official DS-1000 prompt (see module docstring)."""
    body = prompt[len("Problem:"):] if prompt.startswith("Problem:") else prompt
    idx = body.rfind("\nA:\n")
    statement = body[:idx] if idx >= 0 else body
    rest = body[idx + 4:] if idx >= 0 else ""
    m = re.search(r"<code>\n?(.*?)(?:</code>|$)", rest, flags=re.S)
    setup = m.group(1) if m else ""
    return statement.strip(), setup


def _parse_prefix(code: str) -> ast.Module | None:
    """Parse ``code``; if it fails (e.g. a trailing ``def f(...):`` with no body), drop trailing lines
    until it parses. Returns ``None`` when no prefix parses. Never executes anything."""
    lines = code.splitlines()
    for end in range(len(lines), 0, -1):
        try:
            return parse_quiet("\n".join(lines[:end]))
        except (SyntaxError, ValueError):
            continue
    return None


def _literal_type(values: Sequence[Any]) -> str:
    kinds = {type(v).__name__ for v in values if v is not None}
    if kinds <= {"int"} and kinds:
        return "INTEGER"
    if kinds <= {"int", "float"} and kinds:
        return "REAL"
    if kinds <= {"str"} and kinds:
        return "TEXT"
    if kinds <= {"bool"} and kinds:
        return "BOOLEAN"
    return "ANY"


_NONLIT = object()  # placeholder for a non-literal list element


def _const_list(node: ast.AST) -> list[Any] | None:
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for e in node.elts:
            if isinstance(e, ast.Constant):
                out.append(e.value)
            elif isinstance(e, ast.UnaryOp) and isinstance(e.operand, ast.Constant):
                out.append(e.operand.value)
            else:
                out.append(_NONLIT)  # non-literal element -> ANY
        return out
    return None


def frames_from_setup(setup: str) -> list[dict[str, Any]]:
    """Pseudo tables for ``name = [pd.]DataFrame(...)`` assignments in the (model-visible) setup code.

    ``pd.DataFrame.from_dict({...})`` is treated the same way.
    Columns come from the keys of a literal dict (first positional argument or ``data=``) or from a
    literal ``columns=[...]`` list; column type is inferred from literal list values (INTEGER, REAL,
    TEXT, BOOLEAN, else ANY). A frame with no literal columns gets the ``*`` / ``ANY`` column.
    """
    tree = _parse_prefix(setup) if setup.strip() else None
    if tree is None:
        return []
    tables: dict[str, dict[str, Any]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)):
            continue
        f = node.value.func
        fname = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        if fname not in ("DataFrame", "from_dict"):
            continue
        cols: list[dict[str, Any]] = []
        data = node.value.args[0] if node.value.args else next(
            (k.value for k in node.value.keywords if k.arg == "data"), None)
        if isinstance(data, ast.Dict):
            for k, v in zip(data.keys, data.values):
                if isinstance(k, ast.Constant):
                    vals = _const_list(v)
                    cols.append({"name": str(k.value), "type": _literal_type(vals) if vals is not None else "ANY"})
        if not cols:
            for kw in node.value.keywords:
                if kw.arg == "columns":
                    vals = _const_list(kw.value) or []
                    cols = [{"name": str(v), "type": "ANY"} for v in vals if v is not _NONLIT and v is not None]
        for c in cols:
            c.update({"description": "", "nullable": True, "additivity": None})
        for tgt in node.targets:
            if isinstance(tgt, ast.Name):
                tables[tgt.id] = {
                    "name": tgt.id,
                    "description": "pseudo-table: DataFrame built in the prompt's setup code (not a relational table)",
                    "columns": cols or [{"name": "*", "type": "ANY", "description": "columns not literal",
                                         "nullable": True, "additivity": None}],
                }
    return [tables[k] for k in sorted(tables)]


def problem_schema(problem_id: int, setup: str) -> tuple[dict[str, Any], str]:
    tables = frames_from_setup(setup)
    if not tables:
        return none_schema(SOURCE_ID, "DS-1000 problem has no literal DataFrame in its setup code"), "none"
    sch = none_schema(SOURCE_ID)
    sch.update({"schema_id": f"ds1000:{problem_id}", "db_id": f"ds1000:{problem_id}", "tables": tables})
    return sch, "setup_code_ast"


def to_record(row: Mapping[str, Any], revision: str) -> dict[str, Any]:
    """One v2 ``external_eval`` record for a DS-1000 Pandas problem (rules in the module docstring)."""
    md = row["metadata"]
    pid = int(md["problem_id"])
    statement, setup = split_prompt(row["prompt"])
    code = row["reference_code"]
    body_style = code.startswith((" ", "\t"))
    dedented = textwrap.dedent(code)
    schema, schema_basis = problem_schema(pid, setup)
    with quiet():
        policy = check_policy(dedented)
    rec = general_record(
        src="DS1000", local_id=str(pid), corpus="external_eval", intent=statement, code=code, schema=schema,
        source={"dataset": "DS-1000", "source_record_id": str(pid), "data_origin": "benchmark", "license": LICENSE,
                "source_version": revision, "url": f"https://huggingface.co/datasets/{REPO}"},
        template_family_id=f"ds1000:origin{md['perturbation_origin_id']}",
        task_type=f"ds1000_pandas_{str(md['perturbation_type']).lower().replace('-', '_')}",
        style="conversational", ambiguity="resolved_by_context", result_variable="result",
        eval_slices=["external"],
        gates={"evaluation_only": True, "sandbox_policy_ok": not policy, "sandbox_policy_violations": policy},
        difficulty=None,
        lineage={
            "generator": "fincode_synth.ingest.ds1000",
            "transformations": ["filter:metadata.library==Pandas", "intent:prompt_statement_before_A_marker",
                                f"schema:{schema_basis}", "tests:deferred_to_official_harness"],
            "reference_style": "function_body" if body_style else "module",
            "ground_truth": "deferred: DS-1000 official harness (gold_execution semantics)",
            "source_protocol": {"prompt": row["prompt"], "code_context": row["code_context"], "metadata": dict(md),
                                "harness": "exec_context.replace('[insert]', solution); compare test_env['result']",
                                "environment": "DS-1000 environment.yml (pinned library versions)"},
        },
    )
    if body_style:  # an indented function body is syntactically valid once dedented
        from ..common.normalize import py_parses
        with quiet():
            rec["validation"]["syntax_ok"] = py_parses(dedented)
    rec["validation"]["gates"]["sandbox_policy_checked_on"] = "dedented reference_code"
    return rec


# ------------------------------------------------------------------------------------- stages
def download_stage(revision: str = PINNED_REVISION, force: bool = False) -> dict[str, Any]:
    info = hf_dataset_info(REPO, revision)
    tree = hf_tree(REPO, info["sha"])
    files = []
    for f in FILES:
        files.append(fetch(hf_resolve_url(REPO, f, info["sha"]), raw_dir(SOURCE_ID) / f, force=force,
                              expected_sha256=(tree.get(f) or {}).get("lfs_sha256")))
    rows = list(iter_jsonl(raw_dir(SOURCE_ID) / "test.jsonl"))
    by_lib = collections.Counter(r["metadata"]["library"] for r in rows)
    manifest = {
        "name": "DS-1000 (Pandas subset used)",
        "role": "external_eval", "priority": "essential",
        "homepage": HOMEPAGE, "citation": CITATION,
        "license": {"id": LICENSE, "url": LICENSE_URL, "as_stated_by": f"HF dataset card tag ({info['license']})"},
        "may_redistribute": "yes_with_attribution_share_alike",
        "may_train": False,
        "usage_notes": [
            "Evaluation only by project design (DESIGN.md section 8 'external' slice): never used for training, "
            "validation, prompt exemplars or model selection.",
            "Share-alike: any redistributed derivative of DS-1000 problems must be CC BY-SA 4.0; this repository "
            "commits only ids, manifests and scripts, and regenerates data from the pinned revision.",
            "Problems are adapted from StackOverflow; contamination of public LLMs is possible (the DS-1000 "
            "perturbations were designed to mitigate memorisation).",
            "code_context is executable harness code from the source; it is stored as text and never executed "
            "by the ingestion code.",
        ],
        "revision": {"hf_repo": REPO, "sha": info["sha"], "last_modified": info["last_modified"]},
        "files": files,
        "raw_counts": {"test": len(rows), "by_library": dict(sorted(by_lib.items())), "pandas": by_lib.get("Pandas", 0)},
        "status": "ok", "status_reasons": [],
        "retrieved_utc": utc_now(),
    }
    write_manifest(SOURCE_ID, manifest)
    return manifest


def load_rows() -> list[dict[str, Any]]:
    path = raw_dir(SOURCE_ID) / "test.jsonl"
    if not path.exists():
        raise SystemExit(f"{path} missing - run: python -m fincode_synth.ingest.ds1000 download")
    return list(iter_jsonl(path))


def _revision() -> str:
    from .base import read_manifest
    m = read_manifest(SOURCE_ID) or {}
    return (m.get("revision") or {}).get("sha") or PINNED_REVISION


def transform_stage() -> dict[str, Any]:
    rev = _revision()
    rows = [r for r in load_rows() if r["metadata"]["library"] == "Pandas"]
    recs = sorted((to_record(r, rev) for r in rows), key=lambda r: int(r["source"]["source_record_id"]))
    errors = {r["task_id"]: validate_record(r) for r in recs}
    bad = {k: v for k, v in errors.items() if v}
    if bad:
        raise SystemExit(f"{len(bad)} invalid records, e.g. {next(iter(bad.items()))}")
    write_jsonl(OUT_DIR / "records.jsonl", recs)
    return {"records": len(recs), "invalid": 0, "path": str(OUT_DIR / "records.jsonl")}


def profile_stage() -> dict[str, Any]:
    rows = load_rows()
    pandas = [r for r in rows if r["metadata"]["library"] == "Pandas"]
    recs_path = OUT_DIR / "records.jsonl"
    recs = list(iter_jsonl(recs_path)) if recs_path.exists() else [to_record(r, _revision()) for r in pandas]
    by_lib = collections.Counter(r["metadata"]["library"] for r in rows)
    pert = collections.Counter(r["metadata"]["perturbation_type"] for r in pandas)
    lib_pert: dict[str, dict[str, int]] = collections.defaultdict(dict)
    for (lib, pt), n in sorted(collections.Counter((r["metadata"]["library"], r["metadata"]["perturbation_type"])
                                                   for r in rows).items()):
        lib_pert[lib][pt] = n
    origins = {r["metadata"]["perturbation_origin_id"] for r in pandas}
    samples = []
    for i in (0, len(recs) // 2, len(recs) - 1):
        r = recs[i]
        samples.append({"task_id": r["task_id"], "perturbation": r["task_type"],
                        "intent_text": r["intent"]["text"][:700], "reference_code": r["reference"]["code"][:500],
                        "schema_tables": [{"name": t["name"], "columns": [c["name"] for c in t["columns"]]}
                                          for t in r["schema"]["tables"]]})
    prof = {
        "source_id": SOURCE_ID, "revision": _revision(),
        "fields": sorted(rows[0].keys()), "metadata_fields": sorted(rows[0]["metadata"].keys()),
        "counts": {"problems": len(rows), "by_library": dict(sorted(by_lib.items())), "pandas": len(pandas),
                   "pandas_origin_problems": len(origins)},
        "library_by_perturbation": dict(lib_pert),
        "pandas_by_perturbation": dict(sorted(pert.items())),
        "pandas_test_case_cnt": dict(sorted(collections.Counter(r["metadata"]["test_case_cnt"] for r in pandas).items())),
        "pandas_reference_style": dict(collections.Counter(r["lineage"]["reference_style"] for r in recs)),
        "pandas_schema_basis": dict(collections.Counter(
            "derived_from_setup_code" if r["schema"]["schema_id"] != "ds1000:none" else "none" for r in recs)),
        "pandas_task_category_heuristic": dict(sorted(collections.Counter(r["task_category"] for r in recs).items())),
        "pandas_difficulty_heuristic": dict(sorted(collections.Counter(r["difficulty"] for r in recs).items())),
        "pandas_syntax_ok": sum(bool(r["validation"]["syntax_ok"]) for r in recs),
        "pandas_sandbox_policy_ok": sum(bool(r["validation"]["gates"]["sandbox_policy_ok"]) for r in recs),
        "pandas_sandbox_policy_violations": dict(collections.Counter(
            v for r in recs for v in r["validation"]["gates"]["sandbox_policy_violations"]).most_common(10)),
        "lengths": {
            "intent_chars": length_stats(len(r["intent"]["text"]) for r in recs),
            "reference_lines": length_stats(len(r["reference"]["code"].strip().splitlines()) for r in recs),
            "reference_chars": length_stats(len(r["reference"]["code"]) for r in recs),
            "code_context_chars": length_stats(len(r["code_context"]) for r in pandas),
        },
        "records_valid": sum(not validate_record(r) for r in recs),
        "samples": samples,
    }
    write_report_json("ds1000_profile.json", prof)
    return prof


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["download", "transform", "profile", "all"])
    ap.add_argument("--revision", default=PINNED_REVISION, help="HF commit sha (default: pinned)")
    ap.add_argument("--force", action="store_true", help="re-download even if files exist")
    a = ap.parse_args(argv)
    if a.stage in ("download", "all"):
        m = download_stage(a.revision, a.force)
        print(json.dumps(m["raw_counts"], sort_keys=True))
    if a.stage in ("transform", "all"):
        print(json.dumps(transform_stage(), sort_keys=True))
    if a.stage in ("profile", "all"):
        p = profile_stage()
        print(json.dumps(p["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
