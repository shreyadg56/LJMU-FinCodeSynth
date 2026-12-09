"""Spider ingestion (deliverable 1B; domain-agnostic SQL corpus ``general_sql``).

Provenance
----------
* Questions/SQL: Hugging Face ``xlangai/spider`` (the authors' lab account) pinned to commit
  ``0c350918f3f29ec754f1181c65cdce76cd6c133c``; parquet ``train`` (7,000 = ``train_spider``) and
  ``validation`` (1,034 = ``dev``). Licence CC BY-SA 4.0 (dataset card).
* Schemas and parsed SQL: the authors' GitHub repository ``taoyds/spider`` pinned to commit
  ``b7b5b8c890cd30e35427348bb9eb8c6d1350ca7c`` – ``evaluation_examples/examples/tables.json`` (166
  databases), ``train_spider.json`` and ``dev.json`` (with Spider's parsed ``sql`` dicts, used for
  the official hardness label). Integrity: the HF parquet and the GitHub JSON are checked to hold
  identical ``(db_id, question, query)`` sequences.
* Not ingested: ``train_others`` (1,659 rows on six non-Spider databases) and the 2,147-question
  test split, which are only distributed inside the official ``spider_data.zip`` together with the
  SQLite databases. The databases (and that archive) were not retrieved: the corporate web gateway
  on the ingestion host blocks the SQLite media type and the guardrail check returned DEFER, so no
  alternative route (archive or mirror) was attempted. ``verify-local`` validates databases placed
  at ``data/raw/spider/database/<db_id>/<db_id>.sqlite`` (db_id coverage and table/column match
  against ``tables.json``); ``transform`` then introspects and executes automatically.

Pipeline (``python -m fincode_synth.ingest.spider {download,verify-local,transform,profile,all}``)
-------------------------------------------------------------------------------------------------
Outputs mirror :mod:`fincode_synth.ingest.finch`: ``data/interim/spider/records.jsonl``,
``rejected.jsonl``, ``db_index.json``, ``db_status.json``, ``reports/phase1b/sql_sources/
spider_validation.json`` and ``spider_profile.json``; manifest ``data/manifests/spider.json``.

Transformation and filtering rules
----------------------------------
* T1 strip question/SQL whitespace (Spider SQL keeps its original spacing otherwise).
* R2 ``not_select``; R3 ``explain_failed:<class>`` (EXPLAIN on the real database, else on an empty
  schema-only database built from ``tables.json``); R4 ``exec_failed`` / ``truncated_result`` when
  the database is present.
* ``domain`` = ``general``; databases that FINCH re-uses as "financial" are flagged with
  ``source.finch_financial_db = true`` (22 databases, :data:`FINCH_SPIDER_DBS`).
* ``difficulty`` from Spider's official hardness (exact re-implementation over the parsed SQL):
  easy→basic, medium→intermediate, hard/extra→advanced.
* ``tables.json`` column types are coarse (``text/number/time/boolean/others``); they are mapped
  to ``TEXT/NUMERIC/DATETIME/BOOLEAN/ANY`` and the schema is marked
  ``schema_source = spider_tables_json``. Spider's natural-language column names are not
  descriptions and are not copied.
* ``task_id`` ``FCS2-SPIDER-GENERAL-<split>_<index:05d>-01-SQL`` (0-based index in the official file).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.io import read_json, sha256_file, write_json, write_jsonl
from ..common.normalize import sql_tokens_ok
from . import sql_common as sc
from .base import RAW_ROOT, download, hf_dataset_info, hf_resolve_url, raw_dir, read_manifest, utc_now, write_manifest

SOURCE_ID = "spider"
SRC_CODE = "SPIDER"
HF_REPO = "xlangai/spider"
REVISION = "0c350918f3f29ec754f1181c65cdce76cd6c133c"
GH_REPO = "taoyds/spider"
GH_COMMIT = "b7b5b8c890cd30e35427348bb9eb8c6d1350ca7c"
LICENSE = "CC-BY-SA-4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
HOMEPAGE = "https://yale-lily.github.io/spider"
CITATION = ("Yu, T., Zhang, R., Yang, K., Yasunaga, M., Wang, D., Li, Z., Ma, J., Li, I., Yao, Q., Roman, S., "
            "Zhang, Z. and Radev, D. (2018) 'Spider: A Large-Scale Human-Labeled Dataset for Complex and "
            "Cross-Domain Semantic Parsing and Text-to-SQL Task', Proceedings of EMNLP 2018, pp. 3911–3921.")
GENERATOR = "fincode_synth.ingest.spider"
HF_FILES = {"train": "spider/train-00000-of-00001.parquet", "dev": "spider/validation-00000-of-00001.parquet"}
HF_LFS = {"spider/train-00000-of-00001.parquet": "cb4b681558f6f8f428e516fb94c5a1cb19c5a0a0c153c0618c8cc4a28115d4cb",
          "spider/validation-00000-of-00001.parquet": "c3e2a46303899a2d4afe3f6a3a62e59f8d589f241b3cbfb52356479b1f054888"}
GH_FILES = ("evaluation_examples/examples/tables.json", "evaluation_examples/examples/train_spider.json",
            "evaluation_examples/examples/dev.json", "README.md", "LICENSE")
GH_JSON = {"train": "evaluation_examples/examples/train_spider.json", "dev": "evaluation_examples/examples/dev.json"}
FINCH_SPIDER_DBS = (
    "apartment_rentals", "coffee_shop", "customer_deliveries", "customers_and_invoices", "customers_and_orders",
    "customers_campaigns_ecommerce", "customers_card_transactions", "department_store", "e_commerce",
    "insurance_and_eClaims", "insurance_fnol", "insurance_policies", "loan_1", "real_estate_properties",
    "real_estate_rentals", "restaurant_1", "restaurant_bills", "school_finance", "shop_membership", "small_bank_1",
    "tracking_orders", "tracking_share_transactions")
_TYPE_MAP = {"text": "TEXT", "number": "NUMERIC", "time": "DATETIME", "boolean": "BOOLEAN", "others": "ANY"}

RAW = RAW_ROOT / SOURCE_ID
INTERIM = sc.ROOT / "data" / "interim" / SOURCE_ID
REPORTS = sc.ROOT / "reports" / "phase1b" / "sql_sources"
DB_ROOT = RAW / "database"


def declared_from_tables_json(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Declared tables from one ``tables.json`` entry (``*`` skipped; composite primary keys given
    as nested lists are flattened; foreign keys ``[col, ref_col]`` by column index)."""
    tnames = entry["table_names_original"]
    cols = entry["column_names_original"]
    types = entry["column_types"]
    pk_idx: set[int] = set()
    for pk in entry.get("primary_keys") or []:
        pk_idx.update(pk if isinstance(pk, list) else [pk])
    tables = [{"name": t, "columns": [], "fks": []} for t in tnames]
    for i, (ti, cname) in enumerate(cols):
        if ti < 0:
            continue
        tables[ti]["columns"].append({"name": cname, "type": _TYPE_MAP.get(types[i], "ANY"), "pk": i in pk_idx})
    for a, b in entry.get("foreign_keys") or []:
        ta, ca = cols[a]
        tb, cb = cols[b]
        tables[ta]["fks"].append({"column": ca, "ref_table": tnames[tb], "ref_column": cb})
    return [t for t in tables if t["columns"]]


def load_rows(raw: Path = RAW) -> list[dict[str, Any]]:
    """Rows from the HF parquet files joined with the parsed SQL of the GitHub JSON (same order)."""
    import pandas as pd

    rows = []
    for split, rel in HF_FILES.items():
        df = pd.read_parquet(raw / "hf" / rel)
        gh = read_json(raw / "github" / GH_JSON[split])
        for i, r in enumerate(df.itertuples(index=False)):
            g = gh[i] if i < len(gh) else None
            same = bool(g) and g["db_id"] == r.db_id and g["question"] == r.question and g["query"] == r.query
            rows.append({"split": split, "index": i, "db_id": r.db_id, "question": r.question, "query": r.query,
                         "sql_parsed": g["sql"] if same else None, "github_match": same})
    return rows


def cmd_download(args: argparse.Namespace) -> int:
    info = hf_dataset_info(HF_REPO, REVISION)
    if info["sha"] != REVISION:
        raise SystemExit(f"revision mismatch: {info['sha']} != {REVISION}")
    d = raw_dir(SOURCE_ID)
    files = []
    for p in ("README.md", *HF_FILES.values()):
        meta = download(hf_resolve_url(HF_REPO, p, REVISION), d / "hf" / p, expected_sha256=HF_LFS.get(p))
        meta.update({"repo": f"hf:{HF_REPO}", "repo_path": p, "status": "downloaded",
                     "checksum_source": "hf_lfs_sha256" if p in HF_LFS else "computed"})
        files.append(meta)
    for p in GH_FILES:
        meta = download(f"https://raw.githubusercontent.com/{GH_REPO}/{GH_COMMIT}/{p}", d / "github" / p)
        meta.update({"repo": f"github:{GH_REPO}", "repo_path": p, "status": "downloaded", "checksum_source": "computed"})
        files.append(meta)
    rows = load_rows(d)
    tables = read_json(d / "github" / GH_FILES[0])
    dbs_tables = {t["db_id"] for t in tables}
    man = {
        "name": "Spider 1.0 – Yale semantic parsing and text-to-SQL challenge",
        "role": "general_sql",
        "homepage": HOMEPAGE,
        "citation": CITATION,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "code_license": "Apache-2.0 (taoyds/spider repository code; tables.json/JSON data under the dataset licence)",
        "may_redistribute": True,
        "may_train": True,
        "usage_notes": [
            "CC BY-SA 4.0: training and academic use permitted; attribution required; adaptations that are shared "
            "must use CC BY-SA 4.0 (ShareAlike). We do not re-distribute data: only manifests, scripts, ids and "
            "aggregate statistics are committed.",
            "FINCH re-distributes 1,100 Spider pairs on 22 databases under CC BY-NC 4.0; those rows remain bound "
            "by Spider's BY-SA terms (see data/manifests/finch.json).",
        ],
        "revision": {"hf_repo": HF_REPO, "sha": info["sha"], "last_modified": info["last_modified"],
                     "github_repo": GH_REPO, "github_commit": GH_COMMIT, "license_tag": info["license"]},
        "files": files,
        "files_not_retrieved": [
            {"item": "spider_data.zip (databases, train_others.json, test.json, test_tables.json, test_database/)",
             "url": HOMEPAGE + " (official Google Drive link)", "status": "not_downloaded_network_policy",
             "detail": "The archive's payload is SQLite databases, whose media type the corporate web gateway blocks on "
                       "the ingestion host; guardrail verdict DEFER, so neither the archive nor any mirror was "
                       "fetched. Place databases at data/raw/spider/database/<db_id>/<db_id>.sqlite and run "
                       "`python -m fincode_synth.ingest.spider verify-local`."},
        ],
        "raw_counts": {
            "total": len(rows), "by_split": sc.counter_dict(Counter(r["split"] for r in rows)),
            "databases_by_split": {s: len({r["db_id"] for r in rows if r["split"] == s}) for s in HF_FILES},
            "tables_json_databases": len(dbs_tables),
            "not_ingested": {"train_others": 1659, "test": 2147},
        },
        "integrity": {
            "hf_lfs_sha256_verified": True,
            "hf_vs_github_rows_identical": all(r["github_match"] for r in rows),
            "db_ids_missing_from_tables_json": sorted({r["db_id"] for r in rows} - dbs_tables),
        },
        "status": "ingested",
        "status_detail": "train (7,000) + dev (1,034) ingested to v2 with schemas from tables.json; databases not "
                         "retrieved (network policy) so gold execution is pending; EXPLAIN validation against "
                         "schema-only databases performed.",
        "reasons": ["Essential general-domain SQL source (domain-agnostic adaptation arm of RQ1)."],
    }
    old = read_manifest(SOURCE_ID) or {}
    for k in ("processing", "local_database_verification"):
        if k in old:
            man[k] = old[k]
    out = write_manifest(SOURCE_ID, man)
    print(f"wrote {sc.rel(out)}: {len(rows):,} rows, {len(files)} files")
    return 0


def cmd_verify_local(args: argparse.Namespace) -> int:
    """Integrity of user-provided databases: db_id coverage and table/column sets vs tables.json."""
    man = read_manifest(SOURCE_ID)
    if not man:
        raise SystemExit("run `download` first")
    tables = read_json(RAW / "github" / GH_FILES[0])
    res = []
    for e in tables:
        p = DB_ROOT / e["db_id"] / f"{e['db_id']}.sqlite"
        if not p.exists():
            res.append({"db_id": e["db_id"], "status": "missing"})
            continue
        try:
            schema, stats = sc.schema_from_sqlite(p, e["db_id"], count_rows=False)
        except sqlite3.Error as exc:
            res.append({"db_id": e["db_id"], "status": f"unreadable: {exc}"})
            continue
        want = {t.lower() for t in e["table_names_original"]}
        got = {t["name"].lower() for t in schema["tables"]}
        want_c = {(e["table_names_original"][ti].lower(), c.lower()) for ti, c in e["column_names_original"] if ti >= 0}
        got_c = {(t["name"].lower(), c["name"].lower()) for t in schema["tables"] for c in t["columns"]}
        ok = want <= got and want_c <= got_c
        res.append({"db_id": e["db_id"], "status": "verified" if ok else "schema_mismatch",
                    "missing_tables": sorted(want - got), "missing_columns": len(want_c - got_c),
                    "sha256": sha256_file(p), "bytes": p.stat().st_size})
    man.pop("environment", None)
    man.pop("source_id", None)
    man["local_database_verification"] = {"checked_utc": utc_now(), "summary": sc.counter_dict(Counter(r["status"] for r in res)),
                                          "databases": res}
    write_manifest(SOURCE_ID, man)
    print(json.dumps(man["local_database_verification"]["summary"]))
    return 0


def transform_rows(rows: Sequence[Mapping[str, Any]], tables_json: Sequence[Mapping[str, Any]], *, db_root: Path,
                   interim: Path, execute: bool = True, timeout_s: float = 10.0, max_rows: int = 200_000,
                   processes: int | None = None, source_version: str = REVISION, verbose: bool = False
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Transform Spider rows (from :func:`load_rows`) into v2 records."""
    t0 = time.monotonic()
    decl = {e["db_id"]: declared_from_tables_json(e) for e in tables_json}
    schemas, real_paths, schema_paths, status = {}, {}, {}, {}
    for db_id in sorted({r["db_id"] for r in rows}):
        real = db_root / db_id / f"{db_id}.sqlite"
        real_paths[db_id] = real if real.exists() else None
        if db_id in decl:
            schema_paths[db_id] = sc.build_schema_only_db(decl[db_id], interim / "schema_dbs" / f"{db_id}.sqlite")
        if real.exists():
            schemas[db_id], stats = sc.schema_from_sqlite(real, db_id)
        elif db_id in decl:
            schemas[db_id] = sc.schema_from_declared(db_id, decl[db_id], schema_source="spider_tables_json")
            stats = sc.declared_stats(decl[db_id])
        else:
            stats = None
        status[f"spider:{db_id}"] = {"db_id": db_id, "path": sc.rel(real), "available": real.exists(),
                                      "schema_source": schemas.get(db_id, {}).get("schema_source"),
                                      "schema_only_db": sc.rel(schema_paths[db_id]) if db_id in schema_paths else None,
                                      "stats": stats, "finch_financial_db": db_id in FINCH_SPIDER_DBS}
    jobs = []
    for r in rows:
        key = f"{r['split']}:{r['index']}"
        real = real_paths.get(r["db_id"])
        jobs.append((key, r["query"].strip(), str(real) if real else None,
                     str(schema_paths[r["db_id"]]) if r["db_id"] in schema_paths else None, execute, timeout_s, max_rows))
    prog = (lambda i, n: print(f"  validated {i:,}/{n:,}", file=sys.stderr)) if verbose else None
    results = sc.validate_queries(jobs, processes=processes, progress=prog)
    records, rejected = [], []
    for r in rows:
        key = f"{r['split']}:{r['index']}"
        res = results[key]
        q, sql = r["question"].strip(), r["query"].strip()
        reasons = []
        if not q or not sql or not sql_tokens_ok(sql):
            reasons.append("not_select")
        if res.get("explain_ok") is False:
            reasons.append(f"explain_failed:{res.get('explain_error_class')}")
        if res.get("explain_ok") is None:
            reasons.append("no_schema")
        if res.get("exec_ok") is False:
            reasons.append(f"exec_failed:{res.get('exec_error_class') or res.get('exec_error_type')}")
        if res.get("exec_ok") and res.get("truncated"):
            reasons.append("truncated_result")
        if reasons:
            rejected.append({"key": key, "split": r["split"], "index": r["index"], "db_id": r["db_id"], "reasons": reasons,
                             "explain_error": res.get("explain_error"), "exec_error": res.get("exec_error")})
            continue
        f = sc.sql_features(sql)
        tt, cat = sc.classify_task(f)
        hard = sc.spider_hardness(r["sql_parsed"]) if r.get("sql_parsed") else sc.approx_hardness(f)
        gates = {"syntax": True, "schema_validity": True,
                 "execution": None if res.get("exec_ok") is None else bool(res["exec_ok"] and not res.get("truncated")),
                 "non_degenerate": None if res.get("exec_ok") is None else not res.get("degenerate"),
                 "deterministic": not f["time_relative"], "language_en": not sc.has_cjk(q), "provenance": True,
                 "metadata_completeness": True, "reproducibility": True, "explain_mode": res.get("explain_db")}
        rec = sc.build_record(
            src_code=SRC_CODE, domain="general", local_id=f"{r['split']}_{r['index']:05d}", corpus="general_sql",
            template_family_id=sc.template_family(SOURCE_ID, sql), task_type=tt, task_category=cat,
            difficulty=sc.HARDNESS_TO_DIFFICULTY[hard],
            source={"dataset": "Spider", "source_record_id": key, "license": LICENSE,
                    "source_version": f"hf:{source_version}; github:{GH_COMMIT}", "url": HOMEPAGE,
                    "partition": r["split"], "spider_hardness": hard,
                    "hardness_method": "official" if r.get("sql_parsed") else "approx",
                    "finch_financial_db": r["db_id"] in FINCH_SPIDER_DBS},
            question=q, schema=schemas[r["db_id"]], sql=sql, fixture_id=f"spider:{r['db_id']}",
            expected_digest=res.get("digest"),
            validation={"syntax_ok": True, "exec_ok": res.get("exec_ok"), "matches_expected": None, "gates": gates,
                        "elapsed_s": res.get("elapsed_s")},
            generator=GENERATOR,
            transformations=[f"load {HF_REPO}@{source_version}:{HF_FILES[r['split']]}",
                             f"join parsed SQL from {GH_REPO}@{GH_COMMIT}:{GH_JSON[r['split']]}",
                             "T1 strip question/SQL whitespace", "difficulty: official Spider hardness",
                             f"schema: {schemas[r['db_id']]['schema_source']}",
                             "validation: EXPLAIN on " + str(res.get("explain_db"))
                             + ("; gold execution" if res.get("exec_ok") is not None else "; gold execution pending")],
            order_matters=f["outer_has_order_by"])
        records.append(rec)
    records.sort(key=lambda x: x["task_id"])
    rejected.sort(key=lambda x: (x["split"], x["index"]))
    by_split = defaultdict(Counter)
    for r in rows:
        by_split[r["split"]]["raw"] += 1
    for rec in records:
        by_split[rec["source"]["partition"]]["valid"] += 1
    times = [x["elapsed_s"] for x in results.values() if x.get("elapsed_s") is not None]
    summary = {
        "source": SOURCE_ID, "raw": len(rows), "valid": len(records), "rejected": len(rejected),
        "rejection_reasons": sc.counter_dict(Counter(x for r in rejected for x in r["reasons"])),
        "explain_error_classes": sc.counter_dict(Counter(x.get("explain_error_class") for x in results.values()
                                                         if x.get("explain_ok") is False)),
        "explain_mode": sc.counter_dict(Counter(x.get("explain_db") for x in results.values())),
        "executed": sum(1 for x in results.values() if x.get("exec_ok") is not None),
        "exec_ok": sum(1 for x in results.values() if x.get("exec_ok")),
        "exec_error_classes": sc.counter_dict(Counter(x.get("exec_error_class") for x in results.values() if x.get("exec_ok") is False)),
        "degenerate": sum(1 for x in results.values() if x.get("degenerate")),
        "exec_time_s": sc.length_stats(times) if times else None,
        "by_split": {k: dict(v) for k, v in sorted(by_split.items())},
        "finch_financial_db_records": sum(1 for r in records if r["source"]["finch_financial_db"]),
        "hardness_method": sc.counter_dict(Counter(r["source"]["hardness_method"] for r in records)),
        "databases": status, "elapsed_s": round(time.monotonic() - t0, 1),
        "rejected_examples": [{k: r[k] for k in ("key", "db_id", "reasons", "explain_error")} for r in rejected[:25]],
    }
    return records, rejected, summary


def cmd_transform(args: argparse.Namespace) -> int:
    from ..common.env import environment
    from ..common.records import validate_records

    rows = load_rows()
    tables = read_json(RAW / "github" / GH_FILES[0])
    records, rejected, summary = transform_rows(rows, tables, db_root=DB_ROOT, interim=INTERIM, execute=not args.no_exec,
                                                timeout_s=args.timeout, processes=args.processes, verbose=True)
    bad = validate_records(records)
    if bad:
        raise SystemExit(f"{len(bad)} records fail validate_record, e.g. {next(iter(bad.items()))}")
    write_jsonl(INTERIM / "records.jsonl", records)
    write_jsonl(INTERIM / "rejected.jsonl", rejected)
    write_json(INTERIM / "db_index.json", {k: v["path"] for k, v in sorted(summary["databases"].items())})
    write_json(INTERIM / "db_status.json", summary["databases"])
    summary["environment"] = environment()
    write_json(REPORTS / "spider_validation.json", summary)
    man = read_manifest(SOURCE_ID)
    if man:
        man.pop("environment", None)
        man.pop("source_id", None)
        man["processing"] = {"transformed_utc": utc_now(), "raw": summary["raw"], "valid": summary["valid"],
                             "rejected": summary["rejected"], "rejection_reasons": summary["rejection_reasons"],
                             "executed": summary["executed"],
                             "outputs": ["data/interim/spider/records.jsonl", "data/interim/spider/rejected.jsonl",
                                         "data/interim/spider/db_index.json", "reports/phase1b/sql_sources/spider_validation.json"]}
        write_manifest(SOURCE_ID, man)
    print(f"spider: raw={summary['raw']:,} valid={summary['valid']:,} rejected={summary['rejected']:,} "
          f"executed={summary['executed']:,} ({summary['elapsed_s']} s)")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    from .sql_report import profile_source

    rows = load_rows()
    tables = read_json(RAW / "github" / GH_FILES[0])
    items = [{"id": f"{r['split']}:{r['index']}", "question": r["question"], "sql": r["query"], "group": r["split"],
              "split": r["split"], "db_id": r["db_id"],
              "hardness_official": sc.spider_hardness(r["sql_parsed"]) if r["sql_parsed"] else None} for r in rows]
    prof = profile_source(SOURCE_ID, items, samples_per_group=3, seed=args.seed)
    prof["fields"] = {"hf_parquet": ["db_id", "query", "question", "query_toks", "query_toks_no_value", "question_toks"],
                      "github_json": ["db_id", "query", "query_toks", "query_toks_no_value", "question", "question_toks", "sql"],
                      "tables.json": sorted(tables[0].keys())}
    used = {r["db_id"] for r in rows}
    decl = {e["db_id"]: declared_from_tables_json(e) for e in tables if e["db_id"] in used}
    prof["databases"] = {db: sc.declared_stats(t) for db, t in sorted(decl.items())}
    prof["database_totals"] = {"databases": len(decl), "tables": sum(len(t) for t in decl.values()),
                               "columns": sum(len(c["columns"]) for t in decl.values() for c in t),
                               "foreign_keys": sum(len(c["fks"]) for t in decl.values() for c in t)}
    prof["finch_financial_dbs_in_train_dev"] = sorted(set(FINCH_SPIDER_DBS) & used)
    prof["finch_financial_dbs_not_in_train_dev"] = sorted(set(FINCH_SPIDER_DBS) - used)
    write_json(REPORTS / "spider_profile.json", prof)
    print(f"wrote {sc.rel(REPORTS / 'spider_profile.json')}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.ingest.spider", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("download", help="HF parquet + GitHub tables.json/JSON at pinned revisions; write manifest")
    sub.add_parser("verify-local", help="verify databases placed under data/raw/spider/database")
    for name in ("transform", "all"):
        p = sub.add_parser(name)
        p.add_argument("--no-exec", action="store_true")
        p.add_argument("--timeout", type=float, default=10.0)
        p.add_argument("--processes", type=int, default=None)
        p.add_argument("--seed", type=int, default=20251208)
    p = sub.add_parser("profile")
    p.add_argument("--seed", type=int, default=20251208)
    args = ap.parse_args(argv)
    if args.cmd == "download":
        return cmd_download(args)
    if args.cmd == "verify-local":
        return cmd_verify_local(args)
    if args.cmd == "transform":
        return cmd_transform(args)
    if args.cmd == "profile":
        return cmd_profile(args)
    cmd_download(args)
    cmd_transform(args)
    return cmd_profile(args)


if __name__ == "__main__":
    raise SystemExit(main())
