"""Shared helpers for the Python / real-world ingesters of deliverable 1B.

Used by ``ds1000``, ``conala``, ``mbpp``, ``uci_retail``, ``sec_fsds``, ``finqa`` and ``arcade``.
Everything that touches the network goes through :mod:`fincode_synth.ingest.base` (TLS verification
always on, corporate CA bundle honoured); this module only adds thin GitHub / Hugging Face metadata
calls, a v2 record builder for *general* (non-relational) corpora and deterministic statistics.

Raw downloads are untrusted data: they are parsed (``json``, ``pyarrow``, ``openpyxl``, ``ast``)
but never imported or executed. ``ast.parse`` is used only to *inspect* snippets.
"""
from __future__ import annotations

import ast
import contextlib
import math
import re
import warnings
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.env import repo_root
from ..common.io import write_json
from ..common.keys import record_keys
from ..common.normalize import py_parses
from .base import UA_DEFAULT, ca_bundle, download

__all__ = [
    "DATASET_VERSION", "INTERIM_ROOT", "REPORT_DIR", "ROOT", "fetch", "general_record", "github_commit", "github_raw_url",
    "github_repo", "hf_tree", "infer_category", "heuristic_difficulty", "length_stats", "none_schema", "parse_quiet", "quiet",
    "safe_extract", "write_report_json",
]

ROOT = repo_root()
INTERIM_ROOT = ROOT / "data" / "interim"
REPORT_DIR = ROOT / "reports" / "phase1b" / "python_realworld"
DATASET_VERSION = "2.0.0"
GENERATOR_VERSION = "1b-py-1.0"
_GH_API = "https://api.github.com"


# ------------------------------------------------------------------------------ remote metadata
def _get_json(url: str, *, accept: str | None = None) -> Any:
    import requests

    headers = {"User-Agent": UA_DEFAULT}
    if accept:
        headers["Accept"] = accept
    r = requests.get(url, headers=headers, timeout=60, verify=ca_bundle())
    r.raise_for_status()
    return r.json()


def github_repo(repo: str) -> dict[str, Any]:
    """Repository metadata: default branch and the licence GitHub detects (SPDX id)."""
    j = _get_json(f"{_GH_API}/repos/{repo}", accept="application/vnd.github+json")
    lic = j.get("license") or {}
    return {"repo": repo, "default_branch": j.get("default_branch"), "license_spdx": lic.get("spdx_id"),
            "license_name": lic.get("name"), "html_url": j.get("html_url"), "pushed_at": j.get("pushed_at")}


def github_commit(repo: str, ref: str) -> dict[str, Any]:
    """Resolve ``ref`` (branch, tag or sha) to a pinned commit sha and its committer date."""
    j = _get_json(f"{_GH_API}/repos/{repo}/commits/{ref}", accept="application/vnd.github+json")
    return {"sha": j["sha"], "date": j["commit"]["committer"]["date"]}


def fetch(url: str, dest: str | Path, **kw: Any) -> dict[str, Any]:
    """:func:`base.download` with the query string removed from ``final_url`` (Hugging Face/xet CDN
    redirects carry expiring signatures that must not end up in tracked manifests)."""
    m = download(url, dest, **kw)
    fu = m.get("final_url")
    if fu and "?" in fu:
        m["final_url"] = fu.split("?", 1)[0]
    return m


def github_raw_url(repo: str, sha: str, path: str) -> str:
    return f"https://raw.githubusercontent.com/{repo}/{sha}/{path}"


def hf_tree(repo_id: str, revision: str) -> dict[str, dict[str, Any]]:
    """``{path: {"size", "lfs_sha256"}}`` for every file of a HF dataset revision. LFS files carry
    their SHA-256, which is passed to :func:`base.download` as ``expected_sha256``."""
    items = _get_json(f"https://huggingface.co/api/datasets/{repo_id}/tree/{revision}?recursive=true")
    return {i["path"]: {"size": i.get("size"), "lfs_sha256": (i.get("lfs") or {}).get("oid")}
            for i in items if i.get("type") == "file"}


# ----------------------------------------------------------------------------------- archives
def safe_extract(zip_path: Path, dest: Path, members: Iterable[str] | None = None) -> list[Path]:
    """Extract ``members`` (default: all) from an untrusted zip without path traversal.

    Member names that are absolute, contain ``..`` or resolve outside ``dest`` are refused.
    """
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    out: list[Path] = []
    with zipfile.ZipFile(zip_path) as zf:
        names = list(members) if members is not None else [n for n in zf.namelist() if not n.endswith("/")]
        for name in names:
            target = (dest / name).resolve()
            if name.startswith(("/", "\\")) or ".." in Path(name).parts or not target.is_relative_to(dest):
                raise ValueError(f"refusing unsafe zip member {name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, target.open("wb") as fh:
                while chunk := src.read(1 << 20):
                    fh.write(chunk)
            out.append(target)
    return out


# --------------------------------------------------------------------------------- statistics
def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return float("nan")
    pos = (len(sorted_vals) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo))


def length_stats(values: Iterable[float]) -> dict[str, Any]:
    """Deterministic summary: n, min, p25, median, mean, p75, p95, max (rounded to 2 dp)."""
    vals = sorted(float(v) for v in values if v is not None and not (isinstance(v, float) and math.isnan(v)))
    if not vals:
        return {"n": 0}
    r = lambda x: round(x, 2)  # noqa: E731
    return {"n": len(vals), "min": r(vals[0]), "p25": r(_quantile(vals, .25)), "median": r(_quantile(vals, .5)),
            "mean": r(sum(vals) / len(vals)), "p75": r(_quantile(vals, .75)), "p95": r(_quantile(vals, .95)),
            "max": r(vals[-1])}


def write_report_json(name: str, obj: Any) -> Path:
    p = REPORT_DIR / name
    write_json(p, obj)
    return p


# ------------------------------------------------------------------------- heuristic labelling
# task_category is a closed enum in record schema v2. For external/general corpora we have no
# human label, so a transparent keyword heuristic over the reference code is used and every
# record says so in ``lineage.labels``. Rules are checked in this order; first hit wins.
_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("joining", ("merge", "join", "concat", "merge_asof", "combine_first")),
    ("reshaping", ("pivot", "pivot_table", "melt", "stack", "unstack", "explode", "transpose", "T",
                   "wide_to_long", "crosstab", "get_dummies")),
    ("aggregation", ("groupby", "agg", "aggregate", "sum", "mean", "count", "value_counts", "nunique",
                     "resample", "rolling", "expanding", "cumsum", "cumcount", "max", "min", "median", "std",
                     "size", "describe")),
    ("cleaning", ("fillna", "dropna", "drop_duplicates", "replace", "strip", "astype", "to_datetime",
                  "to_numeric", "rename", "interpolate", "ffill", "bfill", "isnull", "isna", "notnull",
                  "notna", "duplicated", "lower", "upper")),
    ("filtering", ("loc", "iloc", "query", "isin", "between", "nlargest", "nsmallest", "head", "tail",
                   "filter", "where", "mask", "contains", "startswith", "endswith", "drop")),
    ("loading", ("read_csv", "read_excel", "read_json", "read_table", "DataFrame", "Series", "from_dict",
                 "from_records")),
)


def parse_quiet(code: str) -> ast.Module:
    """``ast.parse`` with SyntaxWarnings (e.g. invalid escapes in untrusted snippets) silenced."""
    with quiet():
        return ast.parse(code)


@contextlib.contextmanager
def quiet():
    """Silence ``SyntaxWarning`` raised while parsing untrusted snippets (``"\\d"`` escapes etc.)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        yield


def _attr_and_call_names(tree: ast.AST) -> set[str]:
    """Attribute and called-function names; attributes of string literals (``", ".join``) are skipped
    because they are ``str`` methods, not DataFrame operations."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                continue
            names.add(node.attr)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            names.add(node.func.id)
    return names


def infer_category(code: str) -> str:
    """Heuristic ``task_category`` from the attribute/call names in ``code`` (see ``_CATEGORY_RULES``);
    ``calculation`` when nothing matches or the code does not parse."""
    try:
        names = _attr_and_call_names(parse_quiet(code))
    except (SyntaxError, ValueError):
        return "calculation"
    for cat, keys in _CATEGORY_RULES:
        if names.intersection(keys):
            return cat
    return "calculation"


def heuristic_difficulty(code: str) -> str:
    """Heuristic difficulty from the number of call nodes: <=2 basic, <=6 intermediate, else advanced
    (unparseable code counts as advanced)."""
    try:
        calls = sum(isinstance(n, ast.Call) for n in ast.walk(parse_quiet(code)))
    except (SyntaxError, ValueError):
        return "advanced"
    return "basic" if calls <= 2 else "intermediate" if calls <= 6 else "advanced"


# ------------------------------------------------------------------------------ record builder
def none_schema(source: str, description: str = "") -> dict[str, Any]:
    """Placeholder schema for corpora without a relational schema (DS-1000, CoNaLa, MBPP):
    ``{"schema_id": "<source>:none", "tables": [{"name": "df", "columns": [{"name": "*", "type": "ANY"}]}]}``."""
    return {
        "schema_id": f"{source}:none", "db_id": f"{source}:none",
        "tables": [{"name": "df", "description": description or "no relational schema: the source provides none",
                    "columns": [{"name": "*", "type": "ANY", "description": "unknown columns", "nullable": True,
                                 "additivity": None}]}],
        "joins": [],
        "business_context": {"reporting_currency": None, "as_of_date": None, "fiscal_year_start_month": None,
                             "rule_ids": []},
    }


def general_record(*, src: str, local_id: str, corpus: str, intent: str, code: str, schema: Mapping[str, Any],
                   source: Mapping[str, Any], template_family_id: str, task_type: str, style: str,
                   ambiguity: str, lineage: Mapping[str, Any], tests: list[dict[str, Any]] | None = None,
                   result_variable: str | None = None, eval_slices: Sequence[str] = (),
                   gates: Mapping[str, Any] | None = None, category: str | None = None,
                   difficulty: str | None = None) -> dict[str, Any]:
    """Build one v2 record for a general / external corpus.

    ``task_id = FCS2-<SRC>-GENERAL-<local_id>-01-PY``; ``task_family_id`` is the task id without the
    ``-01-PY`` suffix (one variant per source item). Domain is ``general``; language ``python`` and
    dialect ``pandas`` (the only dialect record schema v2 allows for Python).
    """
    if not re.fullmatch(r"[A-Za-z0-9_.]+", local_id):
        raise ValueError(f"local id {local_id!r} must match [A-Za-z0-9_.]+")
    fam = f"FCS2-{src}-GENERAL-{local_id}"
    rec: dict[str, Any] = {
        "task_id": f"{fam}-01-PY",
        "task_family_id": fam,
        "template_family_id": template_family_id,
        "dataset_version": DATASET_VERSION,
        "corpus": corpus,
        "language": "python",
        "dialect": "pandas",
        "domain": "general",
        "task_type": task_type,
        "task_category": category or infer_category(code),
        "difficulty": difficulty or heuristic_difficulty(code),
        "source": {"dataset": "", "source_record_id": "", "data_origin": "benchmark", "license": "",
                   "source_version": "", "url": "", **source},
        "intent": {"text": intent, "style": style, "canonical": intent, "ambiguity_status": ambiguity},
        "schema": dict(schema),
        "reference": {"code": code, "result_variable": result_variable},
        "contract": {"output_grain": [], "measures": [], "units": None, "currency_basis": None,
                     "revenue_basis": None, "order_matters": False},
        "tests": list(tests or []),
        "lineage": {"generator": "", "generator_version": GENERATOR_VERSION, "seed": None,
                    "template_id": template_family_id, "transformations": [],
                    "labels": {"task_category": "heuristic:py_common.infer_category",
                               "difficulty": "heuristic:py_common.heuristic_difficulty"},
                    **lineage},
        "validation": {"syntax_ok": None, "exec_ok": None, "matches_expected": None,
                       "gates": dict(gates or {})},
        "split": None,
        "eval_slices": list(eval_slices),
    }
    with quiet():
        rec["validation"]["syntax_ok"] = py_parses(code)
        rec["keys"] = {k: v for k, v in record_keys(rec).items()
                       if k in {"code_exact", "code_norm", "code_shape", "code_struct", "intent_template",
                                "prompt_schema"}}
    return rec
