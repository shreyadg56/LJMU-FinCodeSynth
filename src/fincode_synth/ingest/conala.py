"""CoNaLa ingestion and Pandas filtering (general Python corpus).

Provenance
----------
* Hugging Face dataset ``neulab/conala`` (Yin et al., 2018, "Learning to Mine Aligned Code and
  Natural Language Pairs from Stack Overflow", MSR), pinned to a commit ``revision``. Licence
  stated on the card: MIT. The intents/snippets originate from Stack Overflow, whose user content
  is CC BY-SA (3.0/4.0 depending on post date), so attribution/share-alike obligations may attach
  to the underlying text and code; this is recorded in the manifest.
* Files (JSON Lines despite the ``.json`` suffix):
  - ``data/conala-paired-train.json`` (2,379) / ``data/conala-paired-test.json`` (500): curated
    pairs ``{question_id, intent, rewritten_intent, snippet}``;
  - ``data/conala-mined.json`` (593,891): automatically mined pairs ``{id, question_id,
    parent_answer_post_id, intent, snippet, prob}`` where ``prob`` is the miner's alignment score.

Pandas filter rule (``pandas_signals``)
---------------------------------------
A snippet is kept iff

1. **R1 parses**: ``ast.parse(snippet)`` succeeds under the Python 3.13 grammar (Python-2-only
   code such as ``print x`` fails and is dropped). Parsing is inspection only - nothing is executed.
2. **R2 references the pandas API** through at least one of:
   * **S1 module**: the name ``pd`` or ``pandas`` occurs (``pd.concat``, ``pandas.read_csv``) or the
     snippet imports pandas (``import pandas`` / ``from pandas import ...``), or calls a bare
     ``DataFrame(...)`` / ``Series(...)`` constructor;
   * **S2 method**: an attribute in :data:`PANDAS_ATTRS` (DataFrame/Series/Index methods and
     accessors whose names are *not* also everyday methods of ``str``/``list``/``dict``/NumPy arrays)
     whose receiver is not a known foreign module name (:data:`FOREIGN_RECEIVERS`, e.g.
     ``itertools.groupby``, ``np.isin``, ``os.rename``) and not a string literal.

Deliberately **not** in the allow-list (too ambiguous): ``join, append, replace, index, values,
astype, shape, T, where, query, rename, shift, sum, mean, max, min, map, sort, copy, info``.
The intent is not used to decide (it is reported as ``intent_mentions_pandas`` for precision).

Mined pairs additionally need ``prob >= --mined-threshold`` (default 0.5, see the report for the
yield at 0.0/0.1/0.2/0.3/0.5/0.7). Exact duplicates on (``intent_norm``, ``code_norm``) are dropped
(curated first, then mined by descending ``prob``).

Records: ``corpus = general_python``, ``tests = []`` (CoNaLa snippets are fragments without inputs;
they are *not* executable tests), ``result_variable = None``. CoNaLa has no relational schema and
deriving columns from the gold snippet would leak the answer into the prompt, so every record uses
the placeholder ``conala:none`` schema.

CLI::

    python -m fincode_synth.ingest.conala download|transform|profile|all [--mined-threshold 0.5]
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import re
from typing import Any, Iterable, Mapping, Sequence

from ..common.io import iter_jsonl, write_jsonl
from ..common.normalize import collapse_ws, intent_norm, py_norm
from ..common.records import validate_record
from .base import hf_dataset_info, hf_resolve_url, raw_dir, read_manifest, utc_now, write_manifest
from .py_common import (fetch, INTERIM_ROOT, REPORT_DIR, general_record, hf_tree, length_stats, none_schema, parse_quiet, quiet,
                        write_report_json)

SOURCE_ID = "conala"
REPO = "neulab/conala"
PINNED_REVISION = "fbc749f1c537e5c3834e93b15784302e331debe2"  # 2022-10-20
FILES = ("data/conala-paired-train.json", "data/conala-paired-test.json", "data/conala-mined.json", "README.md")
HOMEPAGE = "https://conala-corpus.github.io/"
CITATION = ("Yin, P., Deng, B., Chen, E., Vasilescu, B. and Neubig, G. (2018) 'Learning to Mine Aligned Code and "
            "Natural Language Pairs from Stack Overflow', Proceedings of MSR 2018, pp. 476-486.")
LICENSE = "MIT"
LICENSE_URL = "https://opensource.org/license/mit"
OUT_DIR = INTERIM_ROOT / SOURCE_ID
THRESHOLDS = (0.0, 0.1, 0.2, 0.3, 0.5, 0.7)
DEFAULT_MINED_THRESHOLD = 0.5

PANDAS_MODULE_NAMES = frozenset({"pd", "pandas"})
PANDAS_CONSTRUCTORS = frozenset({"DataFrame", "Series"})
#: pandas-specific attributes (methods, indexers, accessors). See module docstring for exclusions.
PANDAS_ATTRS = frozenset({
    "agg", "aggregate", "applymap", "apply", "assign", "between", "bfill", "combine_first", "columns",
    "crosstab", "cumcount", "describe", "drop", "drop_duplicates", "droplevel", "dropna", "dt", "dtypes",
    "duplicated", "ewm", "expanding", "explode", "ffill", "fillna", "get_dummies", "groupby", "head",
    "iat", "idxmax", "idxmin", "iloc", "interpolate", "isin", "isna", "isnull", "iteritems", "iterrows",
    "itertuples", "ix", "loc", "melt", "merge", "merge_asof", "nlargest", "notna", "notnull", "nsmallest",
    "nunique", "pivot", "pivot_table", "read_csv", "read_excel", "read_html", "read_table", "reindex",
    "resample", "reset_index", "rolling", "select_dtypes", "set_index", "sort_index", "sort_values",
    "stack", "str", "swaplevel", "tail", "to_csv", "to_datetime", "to_dict", "to_excel", "to_frame",
    "to_list", "to_numeric", "to_numpy", "unstack", "value_counts", "xs",
})
#: receivers that make an allow-listed attribute *not* pandas (module functions of other libraries)
FOREIGN_RECEIVERS = frozenset({
    "np", "numpy", "itertools", "heapq", "os", "re", "requests", "math", "json", "string", "collections",
    "functools", "operator", "random", "time", "datetime", "sys", "csv", "shutil", "subprocess", "str",
    "list", "dict", "set", "tuple", "plt", "scipy", "sklearn", "torch", "tf", "logging", "urllib", "io",
    "pickle", "glob", "path", "Path", "xlrd", "openpyxl", "django", "sqlalchemy", "session",
})
_INTENT_PANDAS = re.compile(r"\b(pandas|dataframes?|data frames?|series|df)\b", re.I)


def pandas_signals(snippet: str) -> dict[str, Any]:
    """Apply rule R1/R2 to one snippet. Returns ``{"parses", "keep", "signals"}`` where ``signals`` is
    the sorted list of matched evidence (``module:pd``, ``import:pandas``, ``ctor:DataFrame``,
    ``attr:groupby``)."""
    try:
        tree = parse_quiet(snippet)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return {"parses": False, "keep": False, "signals": []}
    sig: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in PANDAS_MODULE_NAMES:
            sig.add(f"module:{node.id}")
        elif isinstance(node, ast.Import) and any(a.name.split(".")[0] == "pandas" for a in node.names):
            sig.add("import:pandas")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "pandas":
            sig.add("import:pandas")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in PANDAS_CONSTRUCTORS:
            sig.add(f"ctor:{node.func.id}")
        elif isinstance(node, ast.Attribute) and node.attr in PANDAS_ATTRS:
            recv = node.value
            if isinstance(recv, ast.Name) and recv.id in FOREIGN_RECEIVERS:
                continue
            if isinstance(recv, ast.Constant) and isinstance(recv.value, str):
                continue
            sig.add(f"attr:{node.attr}")
    return {"parses": True, "keep": bool(sig), "signals": sorted(sig)}


def intent_mentions_pandas(text: str) -> bool:
    return bool(_INTENT_PANDAS.search(text or ""))


# ------------------------------------------------------------------------------------ loading
def load_curated() -> list[dict[str, Any]]:
    """Curated pairs with a stable local id ``cur.<split>.<question_id>_<k>`` (k = order within the
    question in file order)."""
    out = []
    for split in ("train", "test"):
        seen: collections.Counter[int] = collections.Counter()
        for r in iter_jsonl(raw_dir(SOURCE_ID) / f"data/conala-paired-{split}.json"):
            k = seen[r["question_id"]]
            seen[r["question_id"]] += 1
            out.append({**r, "subset": "curated", "split": split, "local_id": f"cur.{split}.{r['question_id']}_{k}"})
    return out


def iter_mined() -> Iterable[dict[str, Any]]:
    for r in iter_jsonl(raw_dir(SOURCE_ID) / "data/conala-mined.json"):
        yield {**r, "subset": "mined", "split": "mined", "local_id": f"mined.{r['id']}"}


def _intent(r: Mapping[str, Any]) -> str:
    return (r.get("rewritten_intent") or r.get("intent") or "").strip()


# ------------------------------------------------------------------------------------- stages
def download_stage(revision: str = PINNED_REVISION, force: bool = False) -> dict[str, Any]:
    info = hf_dataset_info(REPO, revision)
    tree = hf_tree(REPO, info["sha"])
    files = [fetch(hf_resolve_url(REPO, f, info["sha"]), raw_dir(SOURCE_ID) / f, force=force, timeout=300,
                      expected_sha256=(tree.get(f) or {}).get("lfs_sha256")) for f in FILES]
    cur = load_curated()
    n_mined = sum(1 for _ in iter_mined())
    manifest = {
        "name": "CoNaLa (curated + mined), filtered to Pandas",
        "role": "general_python", "priority": "high",
        "homepage": HOMEPAGE, "citation": CITATION,
        "license": {"id": LICENSE, "url": LICENSE_URL, "as_stated_by": f"HF dataset card ({info['license']})",
                    "upstream_content": "Stack Overflow user content, CC BY-SA 3.0/4.0 (attribution required)"},
        "may_redistribute": "yes_with_attribution (MIT card; Stack Overflow CC BY-SA attribution for content)",
        "may_train": True,
        "usage_notes": [
            "General Python/Pandas corpus for training; snippets are fragments without inputs, so no executable "
            "tests exist (tests = []).",
            "Mined pairs are noisy (alignment probability 'prob'); only prob >= threshold are kept and the yield "
            "per threshold is reported.",
            "Stack Overflow origin: possible overlap with DS-1000 (also Stack Overflow); 1E must run the leakage "
            "check against the external slice.",
        ],
        "revision": {"hf_repo": REPO, "sha": info["sha"], "last_modified": info["last_modified"]},
        "files": files,
        "raw_counts": {"curated_train": sum(r["split"] == "train" for r in cur),
                       "curated_test": sum(r["split"] == "test" for r in cur), "mined": n_mined},
        "status": "ok", "status_reasons": [],
        "retrieved_utc": utc_now(),
    }
    write_manifest(SOURCE_ID, manifest)
    return manifest


def _revision() -> str:
    return ((read_manifest(SOURCE_ID) or {}).get("revision") or {}).get("sha") or PINNED_REVISION


def to_record(r: Mapping[str, Any], sig: Mapping[str, Any], revision: str) -> dict[str, Any]:
    curated = r["subset"] == "curated"
    intent = _intent(r)
    lineage = {"generator": "fincode_synth.ingest.conala",
               "transformations": ["filter:R1_ast_parses", "filter:R2_pandas_api", "dedup:intent_norm+code_norm",
                                   "schema:placeholder_conala_none", "tests:none_snippet_fragment"],
               "conala_subset": r["subset"], "conala_split": r["split"], "question_id": r["question_id"],
               "pandas_signals": list(sig["signals"]), "intent_mentions_pandas": intent_mentions_pandas(intent),
               "original_intent": r.get("intent"),
               "stackoverflow_url": f"https://stackoverflow.com/questions/{r['question_id']}"}
    if not curated:
        lineage.update({"mined_prob": r["prob"], "parent_answer_post_id": r["parent_answer_post_id"]})
    return general_record(
        src="CONALA", local_id=r["local_id"], corpus="general_python", intent=intent, code=r["snippet"],
        schema=none_schema(SOURCE_ID, "CoNaLa has no relational schema; columns are not derived from the gold snippet"),
        source={"dataset": "CoNaLa", "source_record_id": r["local_id"], "data_origin": "real", "license": LICENSE,
                "source_version": revision, "url": f"https://huggingface.co/datasets/{REPO}"},
        template_family_id=f"conala:{r['subset']}", task_type=f"conala_{r['subset']}_pandas_snippet",
        style="formal" if curated and r.get("rewritten_intent") else "conversational",
        ambiguity="resolved_by_context" if curated and r.get("rewritten_intent") else "requires_clarification",
        lineage=lineage, gates={"pandas_filter": True, "executable_tests": False},
    )


def select(mined_threshold: float = DEFAULT_MINED_THRESHOLD) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply R1/R2 + threshold + exact dedup. Returns ``(kept_rows_with_signals, funnel_stats)``."""
    stats: dict[str, Any] = {"curated": collections.Counter(), "mined": collections.Counter(),
                             "mined_pandas_by_threshold": {}, "signal_counts": collections.Counter(),
                             "mined_prob_hist": collections.Counter()}
    kept: list[tuple[dict[str, Any], dict[str, Any]]] = []
    mined_pandas_probs: list[float] = []
    for r in load_curated():
        c = stats["curated"]
        c[f"raw_{r['split']}"] += 1
        sig = pandas_signals(r["snippet"])
        c[f"parses_{r['split']}"] += sig["parses"]
        if sig["keep"]:
            c[f"pandas_{r['split']}"] += 1
            c[f"pandas_intent_mentions_{r['split']}"] += intent_mentions_pandas(_intent(r))
            kept.append((r, sig))
    for r in iter_mined():
        c = stats["mined"]
        c["raw"] += 1
        stats["mined_prob_hist"][min(int(r["prob"] * 10), 9)] += 1
        sig = pandas_signals(r["snippet"])
        c["parses"] += sig["parses"]
        if sig["keep"]:
            c["pandas_any_prob"] += 1
            mined_pandas_probs.append((r["prob"], intent_mentions_pandas(r["intent"])))
            if r["prob"] >= mined_threshold:
                c["pandas_kept_threshold"] += 1
                kept.append((r, sig))
    # precision proxy: share of kept mined snippets whose intent itself mentions pandas/DataFrame/Series/df
    stats["mined_pandas_intent_agreement_by_threshold"] = {}
    for t in THRESHOLDS:
        sel = [m for p, m in mined_pandas_probs if p >= t]
        stats["mined_pandas_by_threshold"][f"{t:.1f}"] = len(sel)
        stats["mined_pandas_intent_agreement_by_threshold"][f"{t:.1f}"] = round(sum(sel) / len(sel), 3) if sel else None
    stats["curated_pandas_intent_agreement"] = round(
        sum(v for k, v in stats["curated"].items() if k.startswith("pandas_intent_mentions_"))
        / max(1, sum(v for k, v in stats["curated"].items() if k.startswith("pandas_") and "intent" not in k)), 3)
    stats["mined_threshold_needed_for_3000_total"] = _threshold_for(
        sorted((p for p, _ in mined_pandas_probs), reverse=True),
        3000 - sum(v for k, v in stats["curated"].items() if k in ("pandas_train", "pandas_test")))
    # exact dedup on (intent_norm, code_norm): curated first, then mined by descending prob
    kept.sort(key=lambda x: (x[0]["subset"] != "curated", -(x[0].get("prob") or 1.0), x[0]["local_id"]))
    seen: set[tuple[str, str]] = set()
    out = []
    dups = collections.Counter()
    with quiet():
        for r, sig in kept:
            key = (intent_norm(_intent(r)), py_norm(r["snippet"]))
            if key in seen:
                dups[r["subset"]] += 1
                continue
            seen.add(key)
            for s in sig["signals"]:
                stats["signal_counts"][s] += 1
            out.append({**r, "_sig": sig})
    stats["exact_duplicates_dropped"] = dict(dups)
    stats["kept"] = dict(collections.Counter(r["subset"] for r in out))
    stats["kept_total"] = len(out)
    stats["mined_threshold"] = mined_threshold
    stats["curated"] = dict(stats["curated"])
    stats["mined"] = dict(stats["mined"])
    stats["signal_counts"] = dict(stats["signal_counts"].most_common(30))
    stats["mined_prob_hist"] = {f"{k / 10:.1f}-{(k + 1) / 10:.1f}": v for k, v in sorted(stats["mined_prob_hist"].items())}
    return out, stats


def _threshold_for(desc_probs: Sequence[float], need: int) -> float | None:
    """Largest mined-probability threshold that still yields ``need`` mined Pandas snippets."""
    if need <= 0:
        return 1.0
    return round(desc_probs[need - 1], 3) if len(desc_probs) >= need else None


def ds1000_overlap(recs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Indicative leakage pre-check against the DS-1000 Pandas references (binding check is 1E):
    exact ``code_norm`` equality and character-5-gram Jaccard >= 0.7 on whitespace-collapsed code."""
    from ..common.minhash import near_duplicate_pairs
    from . import ds1000

    path = ds1000.OUT_DIR / "records.jsonl"
    if not path.exists():
        return {"checked": False, "reason": "run ds1000 transform first"}
    ds = list(iter_jsonl(path))
    ds_norm = {r["keys"]["code_norm"] for r in ds}
    exact = [r["task_id"] for r in recs if r["keys"]["code_norm"] in ds_norm]
    items = {("ds", r["task_id"]): collapse_ws(r["reference"]["code"]) for r in ds}
    items.update({("cn", r["task_id"]): collapse_ws(r["reference"]["code"]) for r in recs})
    pairs = [(a, b, j) for a, b, j in near_duplicate_pairs(items, threshold=0.7) if {a[0], b[0]} == {"ds", "cn"}]
    return {"checked": True, "ds1000_records": len(ds), "exact_code_norm_matches": exact,
            "near_code_pairs_j>=0.7": [[a[1], b[1], j] for a, b, j in pairs][:50], "near_pairs_total": len(pairs)}


def transform_stage(mined_threshold: float = DEFAULT_MINED_THRESHOLD) -> dict[str, Any]:
    rev = _revision()
    rows, stats = select(mined_threshold)
    recs = sorted((to_record(r, r["_sig"], rev) for r in rows), key=lambda x: x["task_id"])
    bad = {r["task_id"]: e for r in recs if (e := validate_record(r))}
    if bad:
        raise SystemExit(f"{len(bad)} invalid records, e.g. {next(iter(bad.items()))}")
    write_jsonl(OUT_DIR / "records.jsonl", recs)
    stats["overlap_with_ds1000"] = ds1000_overlap(recs)
    write_report_json("conala_filter_funnel.json", stats)
    return {"records": len(recs), "kept": stats["kept"], "path": str(OUT_DIR / "records.jsonl")}


def profile_stage() -> dict[str, Any]:
    from ..common.io import read_json

    funnel_path = REPORT_DIR / "conala_filter_funnel.json"
    funnel = read_json(funnel_path) if funnel_path.exists() else None
    recs = list(iter_jsonl(OUT_DIR / "records.jsonl"))
    cur = load_curated()
    by_subset: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in recs:
        by_subset[r["lineage"]["conala_subset"]].append(r)
    samples = []
    for sub in ("curated", "mined"):
        lst = by_subset.get(sub, [])
        for i in sorted({0, len(lst) // 2, len(lst) - 1} if lst else set()):
            r = lst[i]
            samples.append({"task_id": r["task_id"], "intent": r["intent"]["text"], "code": r["reference"]["code"],
                            "signals": r["lineage"]["pandas_signals"], "prob": r["lineage"].get("mined_prob")})
    prof = {
        "source_id": SOURCE_ID, "revision": _revision(),
        "fields": {"curated": sorted(cur[0].keys() - {"subset", "split", "local_id"}),
                   "mined": ["id", "intent", "parent_answer_post_id", "prob", "question_id", "snippet"]},
        "filter_rule": {"R1": "ast.parse(snippet) succeeds (Python 3.13 grammar)",
                        "R2": "S1 module (pd/pandas name, pandas import, bare DataFrame/Series ctor) OR "
                              "S2 attribute in PANDAS_ATTRS with a non-foreign receiver",
                        "PANDAS_ATTRS": sorted(PANDAS_ATTRS), "FOREIGN_RECEIVERS": sorted(FOREIGN_RECEIVERS),
                        "mined_threshold": (funnel or {}).get("mined_threshold")},
        "funnel": funnel,
        "kept_by_subset": {k: len(v) for k, v in sorted(by_subset.items())},
        "task_category_heuristic": dict(sorted(collections.Counter(r["task_category"] for r in recs).items())),
        "lengths": {sub: {"intent_chars": length_stats(len(r["intent"]["text"]) for r in lst),
                          "code_chars": length_stats(len(r["reference"]["code"]) for r in lst)}
                    for sub, lst in sorted(by_subset.items())},
        "records_valid": sum(not validate_record(r) for r in recs),
        "samples": samples,
    }
    write_report_json("conala_profile.json", prof)
    return prof


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["download", "transform", "profile", "all"])
    ap.add_argument("--revision", default=PINNED_REVISION)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--mined-threshold", type=float, default=DEFAULT_MINED_THRESHOLD,
                    help="minimum mined alignment probability (default %(default)s)")
    a = ap.parse_args(argv)
    if a.stage in ("download", "all"):
        print(json.dumps(download_stage(a.revision, a.force)["raw_counts"], sort_keys=True))
    if a.stage in ("transform", "all"):
        print(json.dumps(transform_stage(a.mined_threshold), sort_keys=True))
    if a.stage in ("profile", "all"):
        print(json.dumps(profile_stage()["kept_by_subset"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
