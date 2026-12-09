"""BookSQL – manifest only (deliverable 1B).

Decision: **not separately ingested; covered via FINCH** (status ``manifest_only``).

* Access: the dataset is distributed only through the *gated* Hugging Face repository
  ``Exploration-Lab/BookSQL`` (``gated: auto``; access requires name, affiliation, purpose and an
  agreement not to use it commercially and *not to share it further or upload it elsewhere*). The
  GitHub repository ``Exploration-Lab/BookSQL`` holds code and points to Hugging Face for data. We
  read only public metadata (no attempt to access gated files).
* Licence: CC BY-NC-SA 4.0 (dataset card and GitHub README). Gold SQL of the test split is withheld
  (leaderboard).
* Coverage: FINCH contains 68,907 BookSQL pairs (FINCH partitions ``train`` 61,753 and ``val``
  7,154) and the accounting database (``book_sql/accounting.sqlite``), with 9,526 queries repaired
  by FINCH according to its card. Separately ingesting BookSQL would double-count these rows.
* Consequence: BookSQL rows enter the project only through FINCH and inherit BookSQL's terms
  (non-commercial, ShareAlike, no re-distribution) in addition to FINCH's CC BY-NC 4.0.

Citation: Kumar, R., Raja, A., Harsola, S., Subrahmaniam, V. and Modi, A. (2024) 'BookSQL: A Large
Scale Text-to-SQL Dataset for Accounting Domain', NAACL 2024.
"""
from __future__ import annotations

import argparse
from typing import Sequence

from . import sql_common as sc
from .base import write_manifest

SOURCE_ID = "booksql"
HF_REPO = "Exploration-Lab/BookSQL"
GH_REPO = "Exploration-Lab/BookSQL"


def _metadata() -> dict:
    import requests

    from .base import UA_DEFAULT, ca_bundle

    h = {"User-Agent": UA_DEFAULT}
    hf = requests.get(f"https://huggingface.co/api/datasets/{HF_REPO}", headers=h, timeout=60, verify=ca_bundle()).json()
    gh = requests.get(f"https://api.github.com/repos/{GH_REPO}/commits/main", headers=h, timeout=60, verify=ca_bundle()).json()
    card = hf.get("cardData") or {}
    return {"hf_sha": hf.get("sha"), "hf_last_modified": hf.get("lastModified"), "gated": hf.get("gated"),
            "license_tag": card.get("license"), "gate_fields": sorted((card.get("extra_gated_fields") or {}).keys()),
            "files_listed": sorted(s.get("rfilename") for s in hf.get("siblings", [])),
            "github_commit": gh.get("sha")}


def cmd_manifest(args: argparse.Namespace) -> int:
    meta = _metadata()
    man = {
        "name": "BookSQL – A Large Scale Text-to-SQL Dataset for Accounting Domain",
        "role": "finance_sql (via FINCH only)",
        "homepage": "https://github.com/Exploration-Lab/BookSQL",
        "citation": "Kumar, R., Raja, A., Harsola, S., Subrahmaniam, V. and Modi, A. (2024) 'BookSQL: A Large Scale "
                    "Text-to-SQL Dataset for Accounting Domain', Proceedings of NAACL 2024. arXiv:2406.07860.",
        "license": "CC-BY-NC-SA-4.0",
        "license_url": "https://creativecommons.org/licenses/by-nc-sa/4.0/",
        "may_redistribute": False,
        "may_train": True,
        "usage_notes": [
            "Research (non-commercial) use only; attribution; ShareAlike for adaptations.",
            "Gate agreement: do not share the dataset further or upload it elsewhere – never commit BookSQL rows "
            "(including those inside FINCH) to git or publish them.",
            "Test-split gold SQL is withheld by the authors (leaderboard), so BookSQL test cannot be used for evaluation.",
        ],
        "revision": {"hf_repo": HF_REPO, "sha": meta["hf_sha"], "last_modified": meta["hf_last_modified"],
                     "gated": meta["gated"], "license_tag": meta["license_tag"], "github_repo": GH_REPO,
                     "github_commit": meta["github_commit"]},
        "access": {"gated": meta["gated"], "gate_fields": meta["gate_fields"], "files_listed": meta["files_listed"],
                   "attempted_gated_download": False},
        "files": [],
        "raw_counts": {"via_finch": {"total": 68907, "train": 61753, "val": 7154},
                       "paper_reported_total": "100k query–SQL pairs (train/val/test; test gold withheld)"},
        "status": "manifest_only",
        "reasons": [
            "Gated distribution with a no-further-sharing clause; FINCH already contains 68,907 BookSQL pairs and the "
            "accounting database, so separate ingestion would double-count rows.",
            "Test gold withheld – no additional evaluation value.",
        ],
    }
    out = write_manifest(SOURCE_ID, man)
    print(f"wrote {sc.rel(out)}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.ingest.booksql", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("manifest", help="write data/manifests/booksql.json from public metadata")
    args = ap.parse_args(argv)
    return cmd_manifest(args)


if __name__ == "__main__":
    raise SystemExit(main())
