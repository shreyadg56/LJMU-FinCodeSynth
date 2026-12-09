"""MBPP ingestion (optional general-Python corpus; *not* Pandas).

Provenance
----------
* Hugging Face dataset ``google-research-datasets/mbpp`` (Austin et al., 2021, "Program Synthesis
  with Large Language Models"), pinned to a commit ``revision``. Licence CC BY 4.0.
* Two configurations, Parquet files per split:
  - ``full``: 974 problems (train 374 / test 500 / validation 90 / prompt 10) with ``task_id, text,
    code, test_list, test_setup_code, challenge_test_list``;
  - ``sanitized``: 427 hand-verified problems (train 120 / test 257 / validation 43 / prompt 7) with
    ``source_file, task_id, prompt, code, test_imports, test_list``.

Rules
-----
* One record per ``full`` problem (974). ``lineage.in_sanitized`` marks the 427 sanitized task ids
  and ``lineage.sanitized_prompt`` carries their revised wording; ``intent.text`` is the ``full``
  ``text`` field (the original crowd-sourced description).
* ``tests``: one entry per ``assert`` in ``test_list`` (and ``challenge_test_list``, flagged
  ``challenge``) stored **as text** (``assert_code``) with ``expected = null`` and
  ``ground_truth = "none"``: they are not executed during ingestion.
* MBPP is plain Python. Record schema v2 only admits ``dialect = pandas`` for Python, so records
  carry ``dialect = pandas`` with ``lineage.true_dialect = "python"`` (change request in the report).
* No relational schema: placeholder ``mbpp:none`` schema.
* The MBPP protocol shows the test asserts to the model (they reveal the function name). Under
  DESIGN.md §6 only ``intent.text`` + ``schema`` may be shown, so ``lineage.required_signature``
  records the function name the asserts call; 1E/1F must decide whether to append it to the intent.

CLI::

    python -m fincode_synth.ingest.mbpp download|transform|profile|all
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
from typing import Any, Mapping, Sequence

from ..common.io import iter_jsonl, write_jsonl
from ..common.records import validate_record
from .base import hf_dataset_info, hf_resolve_url, raw_dir, read_manifest, utc_now, write_manifest
from .py_common import fetch, INTERIM_ROOT, general_record, hf_tree, length_stats, none_schema, parse_quiet, write_report_json

SOURCE_ID = "mbpp"
REPO = "google-research-datasets/mbpp"
PINNED_REVISION = "4bb6404fdc6cacfda99d4ac4205087b89d32030c"  # 2024-01-04
SPLITS = ("train", "test", "validation", "prompt")
CONFIGS = ("full", "sanitized")
HOMEPAGE = "https://github.com/google-research/google-research/tree/master/mbpp"
CITATION = ("Austin, J., Odena, A., Nye, M., Bosma, M., Michalewski, H., Dohan, D., Jiang, E., Cai, C., Terry, M., "
            "Le, Q. and Sutton, C. (2021) 'Program Synthesis with Large Language Models', arXiv:2108.07732.")
LICENSE = "CC-BY-4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
OUT_DIR = INTERIM_ROOT / SOURCE_ID


def _path(config: str, split: str) -> str:
    return f"{config}/{split}-00000-of-00001.parquet"


def load(config: str) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    rows = []
    for split in SPLITS:
        for r in pq.read_table(raw_dir(SOURCE_ID) / _path(config, split)).to_pylist():
            rows.append({**r, "split": split})
    return rows


def called_function(asserts: Sequence[str]) -> str | None:
    """Name of the first function called inside the first parseable assert (``assert f(x) == y``)."""
    for a in asserts:
        try:
            tree = parse_quiet(a)
        except (SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                return node.func.id
    return None


def to_record(r: Mapping[str, Any], sanitized: Mapping[int, Mapping[str, Any]], revision: str) -> dict[str, Any]:
    tid = int(r["task_id"])
    tests = []
    for kind, lst in (("test", r["test_list"]), ("challenge", r.get("challenge_test_list") or [])):
        for i, a in enumerate(lst):
            tests.append({"fixture_id": f"mbpp:{tid}:{kind}{i}", "expected": None, "ground_truth": "none",
                          "kind": "python_assert_text", "assert_code": a, "setup_code": r.get("test_setup_code") or "",
                          "challenge": kind == "challenge", "executed": False})
    san = sanitized.get(tid)
    code = r["code"].replace("\r\n", "\n")
    return general_record(
        src="MBPP", local_id=str(tid), corpus="general_python", intent=r["text"].strip(), code=code,
        schema=none_schema(SOURCE_ID, "MBPP is plain Python; no data schema"),
        source={"dataset": "MBPP", "source_record_id": str(tid), "data_origin": "benchmark", "license": LICENSE,
                "source_version": revision, "url": f"https://huggingface.co/datasets/{REPO}"},
        template_family_id="mbpp:full", task_type="mbpp_python_function", style="formal",
        ambiguity="resolved_by_context", tests=tests, category="calculation",
        lineage={"generator": "fincode_synth.ingest.mbpp",
                 "transformations": ["config:full", "code:CRLF->LF", "tests:asserts_as_text_not_executed",
                                     "schema:placeholder_mbpp_none"],
                 "mbpp_split": r["split"], "in_sanitized": san is not None,
                 "sanitized_prompt": san.get("prompt") if san else None,
                 "sanitized_test_imports": list(san.get("test_imports") or []) if san else None,
                 "true_dialect": "python", "required_signature": called_function(r["test_list"]),
                 "labels": {"task_category": "fixed:calculation (plain Python functions)",
                            "difficulty": "heuristic:py_common.heuristic_difficulty"}},
        gates={"executable_tests_as_text": True, "pandas": False},
    )


def download_stage(revision: str = PINNED_REVISION, force: bool = False) -> dict[str, Any]:
    info = hf_dataset_info(REPO, revision)
    tree = hf_tree(REPO, info["sha"])
    files = []
    for f in [_path(c, s) for c in CONFIGS for s in SPLITS] + ["README.md"]:
        files.append(fetch(hf_resolve_url(REPO, f, info["sha"]), raw_dir(SOURCE_ID) / f, force=force,
                              expected_sha256=(tree.get(f) or {}).get("lfs_sha256")))
    counts = {c: {s: sum(1 for r in load(c) if r["split"] == s) for s in SPLITS} for c in CONFIGS}
    manifest = {
        "name": "MBPP (Mostly Basic Python Problems)", "role": "general_python", "priority": "optional",
        "homepage": HOMEPAGE, "citation": CITATION,
        "license": {"id": LICENSE, "url": LICENSE_URL, "as_stated_by": f"HF dataset card ({info['license']})"},
        "may_redistribute": "yes_with_attribution", "may_train": True,
        "usage_notes": ["Plain Python, not Pandas: optional general-code regulariser only.",
                        "MBPP test split (500) is a widely used public benchmark; if MBPP is used for training, "
                        "exclude its test split or never report MBPP scores.",
                        "Assert tests are stored as text and are not executed by ingestion."],
        "revision": {"hf_repo": REPO, "sha": info["sha"], "last_modified": info["last_modified"]},
        "files": files,
        "raw_counts": {**{f"{c}_{s}": n for c, d in counts.items() for s, n in d.items()},
                       "full_total": sum(counts["full"].values()), "sanitized_total": sum(counts["sanitized"].values())},
        "status": "ok", "status_reasons": [], "retrieved_utc": utc_now(),
    }
    write_manifest(SOURCE_ID, manifest)
    return manifest


def _revision() -> str:
    return ((read_manifest(SOURCE_ID) or {}).get("revision") or {}).get("sha") or PINNED_REVISION


def transform_stage() -> dict[str, Any]:
    san = {int(r["task_id"]): r for r in load("sanitized")}
    recs = sorted((to_record(r, san, _revision()) for r in load("full")), key=lambda x: int(x["source"]["source_record_id"]))
    bad = {r["task_id"]: e for r in recs if (e := validate_record(r))}
    if bad:
        raise SystemExit(f"{len(bad)} invalid records, e.g. {next(iter(bad.items()))}")
    write_jsonl(OUT_DIR / "records.jsonl", recs)
    return {"records": len(recs), "path": str(OUT_DIR / "records.jsonl")}


def profile_stage() -> dict[str, Any]:
    full, san = load("full"), load("sanitized")
    recs = list(iter_jsonl(OUT_DIR / "records.jsonl"))
    samples = [{"task_id": recs[i]["task_id"], "intent": recs[i]["intent"]["text"],
                "code": recs[i]["reference"]["code"][:400], "asserts": [t["assert_code"] for t in recs[i]["tests"]][:3]}
               for i in (0, len(recs) // 2, len(recs) - 1)]
    prof = {
        "source_id": SOURCE_ID, "revision": _revision(),
        "fields": {"full": sorted(set(full[0]) - {"split"}), "sanitized": sorted(set(san[0]) - {"split"})},
        "counts": {c: dict(collections.Counter(r["split"] for r in rows)) | {"total": len(rows)}
                   for c, rows in (("full", full), ("sanitized", san))},
        "tests": {"asserts_total": sum(len(r["test_list"]) for r in full),
                  "asserts_per_problem": dict(sorted(collections.Counter(len(r["test_list"]) for r in full).items())),
                  "challenge_asserts_total": sum(len(r["challenge_test_list"] or []) for r in full),
                  "problems_with_setup_code": sum(bool((r["test_setup_code"] or "").strip()) for r in full),
                  "sanitized_asserts_total": sum(len(r["test_list"]) for r in san)},
        "uses_pandas": sum("pandas" in r["code"] or "pd." in r["code"] for r in full),
        "lengths": {"intent_chars": length_stats(len(r["text"]) for r in full),
                    "code_lines": length_stats(len(r["code"].strip().splitlines()) for r in full)},
        "difficulty_heuristic": dict(sorted(collections.Counter(r["difficulty"] for r in recs).items())),
        "records_valid": sum(not validate_record(r) for r in recs),
        "samples": samples,
    }
    write_report_json("mbpp_profile.json", prof)
    return prof


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["download", "transform", "profile", "all"])
    ap.add_argument("--revision", default=PINNED_REVISION)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.stage in ("download", "all"):
        print(json.dumps(download_stage(a.revision, a.force)["raw_counts"], sort_keys=True))
    if a.stage in ("transform", "all"):
        print(json.dumps(transform_stage(), sort_keys=True))
    if a.stage in ("profile", "all"):
        print(json.dumps(profile_stage()["counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
