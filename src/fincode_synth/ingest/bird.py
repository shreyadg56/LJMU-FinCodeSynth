"""BIRD – manifest only (deliverable 1B; optional source).

Decision: **not ingested as a corpus** (status ``manifest_only``).

* FINCH already contains BIRD's seven finance/retail databases with 812 questions
  (``financial``, ``debit_card_specializing`` – both BIRD *dev* databases – and ``regional_sales``,
  ``retail_world``, ``retails``, ``sales``, ``sales_in_weather`` from BIRD *train*). Ingesting BIRD
  separately would double-count those rows.
* The full BIRD train archive is ~8.9 GB, mostly non-financial databases – out of scope.
* BIRD Mini-Dev databases are SQLite files (``minidev.zip`` ≈ 800 MB), whose media type is blocked
  by the corporate web gateway on the ingestion host; no workaround was attempted.
* Licence CC BY-SA 4.0 (BIRD Mini-Dev dataset card / repository badge).

What *is* retrieved (``python -m fincode_synth.ingest.bird manifest``): the Hugging Face dataset
metadata and the two small Mini-Dev **question files** (JSONL/JSON, no databases): the current
``data/mini_dev_sqlite.jsonl`` and the archived 2025-07-04 release. They are used only by
``sql_overlap`` to measure FINCH-BIRD overlap and FINCH's lower-casing of BIRD gold SQL.

Citation: Li, J., Hui, B., Qu, G. et al. (2023) 'Can LLM Already Serve as A Database Interface? A
BIg Bench for Large-Scale Database Grounded Text-to-SQLs', NeurIPS 2023 Datasets and Benchmarks.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

from . import sql_common as sc
from .base import RAW_ROOT, download, hf_dataset_info, hf_resolve_url, raw_dir, write_manifest

SOURCE_ID = "bird"
HF_REPO = "birdsql/bird_mini_dev"
REVISION = "5b256b5a9c17478f06ed6912612e9a14d17065c8"
GH_REPO = "bird-bench/mini_dev"
GH_COMMIT = "1c49a375e76c471e218564da3f4617513d33e371"
QUESTION_FILES = ("data/mini_dev_sqlite.jsonl", "archive/bird_mini_dev_2025-07-04/data/mini_dev_sqlite-00000-of-00001.json")
FINCH_BIRD_DBS = {"financial": "dev", "debit_card_specializing": "dev", "regional_sales": "train",
                  "retail_world": "train", "retails": "train", "sales": "train", "sales_in_weather": "train"}
RAW = RAW_ROOT / SOURCE_ID


def load_questions(path: Path) -> list[dict[str, Any]]:
    """Mini-Dev rows (JSONL or JSON array) normalised to ``{question_id, db_id, question, SQL, difficulty}``."""
    text = path.read_text(encoding="utf-8")
    rows = json.loads(text) if text.lstrip().startswith("[") else [json.loads(x) for x in text.splitlines() if x.strip()]
    out = []
    for r in rows:
        out.append({"question_id": r.get("question_id"), "db_id": r.get("db_id"), "question": r.get("question", ""),
                    "SQL": r.get("SQL") or r.get("sql") or r.get("query") or "", "difficulty": r.get("difficulty"),
                    "evidence": r.get("evidence")})
    return out


def cmd_manifest(args: argparse.Namespace) -> int:
    info = hf_dataset_info(HF_REPO, REVISION)
    files, counts = [], {}
    if not args.metadata_only:
        d = raw_dir(SOURCE_ID)
        for p in QUESTION_FILES:
            meta = download(hf_resolve_url(HF_REPO, p, REVISION), d / p)
            meta.update({"repo_path": p, "status": "downloaded", "purpose": "overlap analysis only (questions + gold SQL)"})
            files.append(meta)
            rows = load_questions(d / p)
            counts[p] = {"rows": len(rows), "by_db": sc.counter_dict(Counter(r["db_id"] for r in rows)),
                         "finch_bird_dbs": sc.counter_dict(Counter(r["db_id"] for r in rows if r["db_id"] in FINCH_BIRD_DBS))}
    man = {
        "name": "BIRD (BIg Bench for LaRge-scale Database Grounded Text-to-SQL) – Mini-Dev",
        "role": "finance_sql (via FINCH only)",
        "homepage": "https://bird-bench.github.io/",
        "citation": "Li, J., Hui, B., Qu, G., Yang, J., Li, B., Li, B., Wang, B., Qin, B., Geng, R., Huo, N., Zhou, X., "
                    "Ma, C., Li, G., Chang, K.C.C., Huang, F., Cheng, R. and Li, Y. (2023) 'Can LLM Already Serve as A "
                    "Database Interface? A BIg Bench for Large-Scale Database Grounded Text-to-SQLs', NeurIPS 2023 "
                    "Datasets and Benchmarks Track.",
        "license": "CC-BY-SA-4.0",
        "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "may_redistribute": True,
        "may_train": True,
        "usage_notes": ["CC BY-SA 4.0: attribution + ShareAlike; research use permitted. Mini-Dev is an evaluation set "
                        "– never train on it."],
        "revision": {"hf_repo": HF_REPO, "sha": info.get("sha"), "last_modified": info.get("last_modified"),
                     "license_tag": info.get("license"), "github_repo": GH_REPO, "github_commit": GH_COMMIT},
        "files": files,
        "files_not_retrieved": [
            {"item": "minidev.zip (Mini-Dev SQLite databases, ≈800 MB)",
             "url": "https://bird-bench.oss-cn-beijing.aliyuncs.com/minidev.zip", "status": "not_downloaded",
             "detail": "optional source; FINCH covers BIRD's financial databases; SQLite media type blocked on the "
                       "ingestion host (no workaround attempted)."},
            {"item": "BIRD train.zip (≈8.9 GB)", "url": "https://bird-bench.github.io/", "status": "not_downloaded",
             "detail": "out of scope (size; mostly non-financial databases)."},
        ],
        "raw_counts": counts,
        "finch_coverage": {"databases": FINCH_BIRD_DBS, "finch_rows": 812,
                           "note": "FINCH partition 'dev' (170 rows) = BIRD dev databases financial + debit_card_specializing."},
        "status": "manifest_only",
        "reasons": [
            "Double counting: FINCH already ships BIRD's 7 financial/retail databases and 812 questions.",
            "Size/scope: train.zip 8.9 GB, mostly non-financial.",
            "Database download (SQLite) blocked by network policy on the ingestion host.",
            "Mini-Dev question files retrieved only to quantify FINCH-BIRD overlap (evaluation contamination check).",
        ],
    }
    out = write_manifest(SOURCE_ID, man)
    print(f"wrote {sc.rel(out)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.ingest.bird", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("manifest", help="write data/manifests/bird.json (+ Mini-Dev question files for overlap)")
    p.add_argument("--metadata-only", action="store_true", help="do not fetch the Mini-Dev question files")
    args = ap.parse_args(argv)
    return cmd_manifest(args)


if __name__ == "__main__":
    raise SystemExit(main())
