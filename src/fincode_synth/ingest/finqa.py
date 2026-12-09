"""FinQA ingestion and profile (real financial QA with numerical reasoning programs).

Provenance
----------
* GitHub ``czyssrs/FinQA`` (Chen et al., 2021, "FinQA: A Dataset of Numerical Reasoning over
  Financial Data", EMNLP), pinned to a commit sha; files ``dataset/{train,dev,test,private_test}.json``.
  The repository ``LICENSE`` file is MIT (GitHub licence API: ``MIT``); the documents are pages of
  S&P 500 earnings reports taken from FinTabNet (IBM), recorded as an upstream note.
* Each example: ``pre_text`` / ``post_text`` (sentences), ``table`` (list of rows), ``id``
  (``<TICKER>/<YEAR>/page_<n>.pdf-<k>``), ``qa`` with ``question``, ``program`` (DSL such as
  ``subtract(5829, 5735), divide(#0, 5735)``), ``exe_ans``, ``gold_inds``. ``private_test`` has
  questions only.

FinQA is **not code**: its programs are a 10-operation arithmetic DSL over a table + text. No v2
records are emitted here. ``transform`` writes a flat, typed interim file
(``data/interim/finqa/finqa_flat.jsonl``) for later *FinQA-derived* tasks (e.g. Pandas over the
table), which must be labelled as derived (``source.data_origin = derived``) and never reported as
FinQA results.

CLI::

    python -m fincode_synth.ingest.finqa download|transform|profile|all
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from typing import Any, Mapping, Sequence

from ..common.io import read_json, write_jsonl
from .base import raw_dir, read_manifest, utc_now, write_manifest
from .py_common import fetch, INTERIM_ROOT, github_commit, github_raw_url, github_repo, length_stats, write_report_json

SOURCE_ID = "finqa"
REPO = "czyssrs/FinQA"
PINNED_COMMIT = "0f16e2867befa6840783e58be38c9efb9229d742"  # 2022-06-06
SPLITS = ("train", "dev", "test", "private_test")
HOMEPAGE = "https://finqasite.github.io/"
CITATION = ("Chen, Z., Chen, W., Smiley, C., Shah, S., Borova, I., Langdon, D., Moussa, R., Beane, M., Huang, T.-H., "
            "Routledge, B. and Wang, W.Y. (2021) 'FinQA: A Dataset of Numerical Reasoning over Financial Data', "
            "Proceedings of EMNLP 2021, pp. 3697-3711.")
OUT_DIR = INTERIM_ROOT / SOURCE_ID
OPS = ("add", "subtract", "multiply", "divide", "exp", "greater", "table_max", "table_min", "table_sum", "table_average")
_OP = re.compile(r"([a-z_]+)\(")


def program_ops(program: str) -> list[str]:
    """Operation names in a FinQA program string, in order (``divide(#0, 5735)`` -> ``["divide"]``)."""
    return _OP.findall(program or "")


def parse_id(ex_id: str) -> dict[str, Any]:
    m = re.match(r"^([^/]+)/(\d{4})/page_(\d+)\.pdf-(\d+)$", ex_id or "")
    if not m:
        return {"ticker": None, "year": None, "page": None, "q_index": None}
    return {"ticker": m.group(1), "year": int(m.group(2)), "page": int(m.group(3)), "q_index": int(m.group(4))}


def answer_kind(ans: Any) -> str:
    if isinstance(ans, str):
        return "yes_no" if ans.strip().lower() in {"yes", "no"} else "text"
    if isinstance(ans, (int, float)):
        return "numeric"
    return "missing"


def flat(ex: Mapping[str, Any], split: str) -> dict[str, Any]:
    qa = ex.get("qa") or {}
    table = ex.get("table") or []
    gi = qa.get("gold_inds") or {}
    return {"id": ex["id"], "split": split, **parse_id(ex["id"]), "question": qa.get("question"),
            "program": qa.get("program"), "program_re": qa.get("program_re"), "ops": program_ops(qa.get("program", "")),
            "exe_ans": qa.get("exe_ans"), "answer": qa.get("answer"),
            "gold_table_rows": sorted(k for k in gi if k.startswith("table_")),
            "gold_text_rows": sorted(k for k in gi if k.startswith("text_")),
            "table": table, "table_rows": len(table), "table_cols": max((len(r) for r in table), default=0),
            "pre_text_sentences": len(ex.get("pre_text") or []), "post_text_sentences": len(ex.get("post_text") or [])}


def load(split: str) -> list[dict[str, Any]]:
    return read_json(raw_dir(SOURCE_ID) / f"{split}.json")


def download_stage(commit: str = PINNED_COMMIT, force: bool = False) -> dict[str, Any]:
    info = github_repo(REPO)
    c = github_commit(REPO, commit)
    files = [fetch(github_raw_url(REPO, c["sha"], f"dataset/{s}.json"), raw_dir(SOURCE_ID) / f"{s}.json", force=force,
                      timeout=300) for s in SPLITS]
    files.append(fetch(github_raw_url(REPO, c["sha"], "LICENSE"), raw_dir(SOURCE_ID) / "LICENSE", force=force))
    for f in files:
        f.pop("final_url", None)
    counts = {s: len(load(s)) for s in SPLITS}
    manifest = {
        "name": "FinQA", "role": "real_financial", "priority": "high", "homepage": HOMEPAGE, "citation": CITATION,
        "license": {"id": info.get("license_spdx") or "MIT", "url": f"https://github.com/{REPO}/blob/{c['sha']}/LICENSE",
                    "as_stated_by": f"repository LICENSE file; GitHub licence API reports {info.get('license_spdx')}",
                    "upstream_content": "pages of S&P 500 annual/earnings reports via FinTabNet (IBM); FinTabNet's own "
                                        "terms (reported as CDLA-Permissive-1.0) should be cited for the documents"},
        "may_redistribute": "yes_with_attribution (MIT)", "may_train": True,
        "usage_notes": [
            "Programs are an arithmetic DSL, not Python/SQL; FinQA is profiled here, not converted to v2 records.",
            "FinQA-derived tasks (e.g. Pandas over the table) must be labelled derived and never reported as FinQA.",
            "private_test has questions only (leaderboard split); exclude from any supervised use.",
        ],
        "revision": {"github_repo": REPO, "commit": c["sha"], "commit_date": c["date"], "default_branch": info.get("default_branch")},
        "files": files, "raw_counts": counts, "status": "ok", "status_reasons": [], "retrieved_utc": utc_now(),
    }
    write_manifest(SOURCE_ID, manifest)
    return manifest


def transform_stage() -> dict[str, Any]:
    rows = [flat(ex, s) for s in SPLITS for ex in load(s)]
    rows.sort(key=lambda r: (SPLITS.index(r["split"]), r["id"]))
    n = write_jsonl(OUT_DIR / "finqa_flat.jsonl", rows)
    return {"rows": n, "path": str(OUT_DIR / "finqa_flat.jsonl")}


def profile_stage() -> dict[str, Any]:
    per: dict[str, Any] = {}
    all_rows = []
    for s in SPLITS:
        rows = [flat(ex, s) for ex in load(s)]
        all_rows += rows
        labelled = [r for r in rows if r["program"]]
        per[s] = {"examples": len(rows), "with_program": len(labelled),
                  "companies": len({r["ticker"] for r in rows}), "years": [min(r["year"] for r in rows if r["year"]),
                                                                            max(r["year"] for r in rows if r["year"])]}
    lab = [r for r in all_rows if r["program"]]
    op_counts = collections.Counter(o for r in lab for o in r["ops"])
    steps = collections.Counter(len(r["ops"]) for r in lab)
    evidence = collections.Counter(("table" if r["gold_table_rows"] else "") + ("+" if r["gold_table_rows"] and r["gold_text_rows"] else "")
                                   + ("text" if r["gold_text_rows"] else "") or "none" for r in lab)
    samples = []
    for i in (0, len(lab) // 2, len(lab) - 1):
        r = lab[i]
        samples.append({"id": r["id"], "split": r["split"], "question": r["question"], "program": r["program"],
                        "exe_ans": r["exe_ans"], "table_shape": [r["table_rows"], r["table_cols"]],
                        "table_head": r["table"][:3]})
    prof = {
        "source_id": SOURCE_ID, "revision": ((read_manifest(SOURCE_ID) or {}).get("revision") or {}).get("commit"),
        "fields": sorted(load("train")[0].keys()), "qa_fields": sorted(load("train")[0]["qa"].keys()),
        "per_split": per, "labelled_examples": len(lab),
        "program_ops": {o: op_counts.get(o, 0) for o in OPS},
        "unknown_ops": sorted(set(op_counts) - set(OPS)),
        "program_steps": dict(sorted(steps.items())),
        "uses_table_op": sum(any(o.startswith("table_") for o in r["ops"]) for r in lab),
        "gold_evidence": dict(evidence),
        "answer_kinds": dict(collections.Counter(answer_kind(r["exe_ans"]) for r in lab)),
        "table_rows": length_stats(r["table_rows"] for r in all_rows),
        "table_cols": length_stats(r["table_cols"] for r in all_rows),
        "question_chars": length_stats(len(r["question"] or "") for r in all_rows),
        "pre_text_sentences": length_stats(r["pre_text_sentences"] for r in all_rows),
        "companies_total": len({r["ticker"] for r in all_rows}),
        "years_total": [min(r["year"] for r in all_rows if r["year"]), max(r["year"] for r in all_rows if r["year"])],
        "samples": samples,
    }
    write_report_json("finqa_profile.json", prof)
    return prof


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["download", "transform", "profile", "all"])
    ap.add_argument("--commit", default=PINNED_COMMIT)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.stage in ("download", "all"):
        print(json.dumps(download_stage(a.commit, a.force)["raw_counts"], sort_keys=True))
    if a.stage in ("transform", "all"):
        print(json.dumps(transform_stage(), sort_keys=True))
    if a.stage in ("profile", "all"):
        p = profile_stage()
        print(json.dumps({"per_split": p["per_split"], "ops": p["program_ops"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
