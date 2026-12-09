"""FINCH ingestion (deliverable 1B; finance-specific SQL corpus ``finance_sql``).

Provenance
----------
* Source: Hugging Face dataset ``domyn/FINCH`` pinned to commit
  ``bb92e53ba0fdd0c5a2804667bad47f9d0c1b65ad`` (Singh, Sarmah & Pasquali, *FINCH: Financial
  Intelligence using Natural language for Contextualized SQL Handling*, CIKM 2025 workshop on
  Advances in Financial AI). Licence CC BY-NC 4.0 (dataset card); FINCH re-distributes material
  from Spider (CC BY-SA 4.0), BIRD (CC BY-SA 4.0), BookSQL (CC BY-NC-SA 4.0) and BULL/CCKS.
* Files: ``finch_dataset.json`` (75,725 NL–SQL pairs with ``question_id, db_id, db_name,
  question, partition, difficulty, SQL``), ``schemas/database_schemas.yaml`` (declared schema of
  all 33 databases: tables, columns, declared types, primary keys, foreign keys) and
  ``text2sql-db/text2sql/<origin>/…/<db>.sqlite`` (the databases).
* The SQLite database files could **not** be downloaded on the ingestion host: the corporate web
  gateway blocks the media type ``application/x-sqlite-db``. No workaround was attempted (an
  AI-recommendation guardrail check returned DEFER). The manifest lists every database with its
  URL, size and the checksum published by the Hugging Face API, and ``verify-local`` verifies
  database files placed at the documented paths by a policy-compliant route. When they are
  present, ``transform`` introspects them and executes every gold query automatically.

Pipeline (``python -m fincode_synth.ingest.finch {download,verify-local,transform,profile,all}``)
------------------------------------------------------------------------------------------------
1. ``download`` – pinned JSON/YAML/README files (sha256 checked against the HF LFS ids) and the
   HF file tree (metadata); writes ``data/manifests/finch.json``.
2. ``verify-local`` – checks any database files present under ``data/raw/finch/text2sql-db``
   against the HF checksums (LFS sha256, or git-blob sha1 for small files).
3. ``transform`` – one v2 record per question (``data/interim/finch/records.jsonl``); rejected
   rows with reasons in ``rejected.jsonl``; ``db_index.json`` (fixture_id → database path);
   ``db_status.json``; ``reports/phase1b/sql_sources/finch_validation.json``.
4. ``profile`` – ``reports/phase1b/sql_sources/finch_profile.json``.

Transformation and filtering rules (applied in this order, all recorded in ``lineage``)
--------------------------------------------------------------------------------------
* T1 ``strip``: question and SQL are stripped of leading/trailing whitespace; nothing else in the
  question is changed.
* T2 ``strftime_year_repair`` (default on, ``--no-repair`` disables): FINCH lower-cased all
  identifiers and literals, turning ``STRFTIME('%Y', …)`` into ``STRFTIME('%y', …)``. SQLite 3.49
  has no ``%y`` directive (the call returns NULL), so every ``%y`` *inside a strftime format
  literal* is restored to ``%Y``. The original SQL is kept in ``reference.source_code``.
* R1 ``non_english_text``: rows whose question or SQL contains CJK characters are rejected
  (14 BULL rows: untranslated fund/security names, inconsistent with the English question).
* R2 ``not_select``: SQL that is not a single SELECT/WITH statement is rejected.
* R3 ``explain_failed:<class>``: ``EXPLAIN`` fails on the real database, or – when it is not
  available – on an empty schema-only database built from the declared YAML schema (syntax error,
  unknown table/column/function).
* R4 ``exec_failed:<class>`` / ``truncated_result``: only when the real database is present and
  the gold query errors, times out (10 s) or exceeds ``max_rows``.
* Kept rows carry gates: ``syntax``, ``schema_validity``, ``execution`` (``None`` = not run),
  ``non_degenerate`` (``None`` = not run), ``deterministic`` (False for time-relative SQL using
  ``CURRENT_DATE``/``'now'``), ``language_en``, ``provenance``, ``metadata_completeness``,
  ``reproducibility``. Duplicates are *not* removed here (see ``sql_overlap``).

Mappings
--------
* ``domain`` per database: :data:`DOMAIN_MAP` (finance relevance tier in :data:`RELEVANCE`).
* ``difficulty``: Spider hardness rule approximated on tokens (``sql_common.approx_hardness``),
  easy→basic, medium→intermediate, hard/extra→advanced; FINCH's own label is kept in
  ``source.difficulty_label``.
* ``template_family_id``: ``finch.sk_<sha256(code_struct)[:12]>`` (SQL operation skeleton).
* ``task_id``: ``FCS2-FINCH-<DOMAIN>-<question_id:06d>-01-SQL``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.io import read_json, write_json, write_jsonl
from ..common.normalize import intent_norm, sql_norm, sql_tokens_ok
from . import sql_common as sc
from .base import RAW_ROOT, download, hf_dataset_info, hf_resolve_url, raw_dir, read_manifest, utc_now, write_manifest

SOURCE_ID = "finch"
SRC_CODE = "FINCH"
HF_REPO = "domyn/FINCH"
REVISION = "bb92e53ba0fdd0c5a2804667bad47f9d0c1b65ad"
LICENSE = "CC-BY-NC-4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-nc/4.0/"
HOMEPAGE = "https://huggingface.co/datasets/domyn/FINCH"
CITATION = ("Singh, A. K., Sarmah, B. and Pasquali, S. (2025) 'FINCH: Financial Intelligence using Natural "
            "language for Contextualized SQL Handling', Proceedings of Advances in Financial AI: Innovations, "
            "Risk, and Responsibility in the Era of LLMs (CIKM 2025 workshop). ACM.")
GENERATOR = "fincode_synth.ingest.finch"
DATA_FILES = ("README.md", "finch_dataset.json", "schemas/database_schemas.yaml")
DB_PREFIX = "text2sql-db/text2sql/"
# Download budget (~1.5 GB): retails.sqlite (1.03 GB, 245 questions) is excluded; bird.sqlite is an
# 8 KB placeholder that no question references.
DB_EXCLUDED = {"bird/retails.sqlite": "excluded_size_budget (1,027,772,416 bytes > ~1.5 GB plan)",
               "bird/bird.sqlite": "not_needed (8 KB placeholder; no question references db_id 'bird')"}
YAML_DB_ALIAS = {"book_sql": "accounting"}  # finch_dataset.json db_id -> YAML / sqlite name

DOMAIN_MAP = {
    # BookSQL
    "book_sql": "accounting",
    # BIRD (financial subset)
    "financial": "banking", "debit_card_specializing": "retail", "regional_sales": "retail",
    "retail_world": "retail", "retails": "retail", "sales": "retail", "sales_in_weather": "retail",
    # BULL / CCKS (Chinese financial markets, English questions)
    "ccks_fund": "trading", "ccks_stock": "trading", "ccks_macro": "banking",
    # Spider (financial subset per FINCH)
    "customers_and_invoices": "accounting", "school_finance": "accounting",
    "loan_1": "banking", "small_bank_1": "banking", "customers_card_transactions": "banking",
    "tracking_share_transactions": "trading",
    "insurance_and_eClaims": "risk", "insurance_fnol": "risk", "insurance_policies": "risk",
    "coffee_shop": "retail", "customer_deliveries": "retail", "customers_and_orders": "retail",
    "customers_campaigns_ecommerce": "retail", "department_store": "retail", "e_commerce": "retail",
    "restaurant_bills": "retail", "shop_membership": "retail", "tracking_orders": "retail",
    "apartment_rentals": "general", "real_estate_properties": "general", "real_estate_rentals": "general",
    "restaurant_1": "general",
}
RELEVANCE = {  # finance relevance tier (documented judgement; FINCH treats all 33 DBs as financial)
    **{d: "strong" for d in ("book_sql", "financial", "ccks_fund", "ccks_stock", "ccks_macro", "customers_and_invoices",
                             "school_finance", "loan_1", "small_bank_1", "customers_card_transactions",
                             "tracking_share_transactions", "insurance_and_eClaims", "insurance_fnol",
                             "insurance_policies", "debit_card_specializing")},
    **{d: "moderate" for d in ("regional_sales", "retail_world", "retails", "sales", "sales_in_weather", "coffee_shop",
                               "customer_deliveries", "customers_and_orders", "customers_campaigns_ecommerce",
                               "department_store", "e_commerce", "restaurant_bills", "shop_membership",
                               "tracking_orders")},
    **{d: "weak" for d in ("apartment_rentals", "real_estate_properties", "real_estate_rentals", "restaurant_1")},
}
UPSTREAM = {
    "book_sql": ("BookSQL", "CC-BY-NC-SA-4.0"), "bird": ("BIRD", "CC-BY-SA-4.0"),
    "spider": ("Spider", "CC-BY-SA-4.0"), "bull": ("BULL (FinSQL/CCKS)", "unknown"),
}
_STRFTIME_FMT = re.compile(r"(strftime\s*\(\s*')([^']*)(')", re.IGNORECASE)

RAW = RAW_ROOT / SOURCE_ID
INTERIM = sc.ROOT / "data" / "interim" / SOURCE_ID
REPORTS = sc.ROOT / "reports" / "phase1b" / "sql_sources"


# ---------------------------------------------------------------------------------- helpers
def db_relpath(db_name: str, db_id: str) -> str:
    """Path of a database inside the HF repo, relative to ``text2sql-db/text2sql/``."""
    if db_name == "book_sql":
        return "book_sql/accounting.sqlite"
    if db_name == "bird":
        return f"bird/{db_id}.sqlite"
    return f"{db_name}/{db_id}/{db_id}.sqlite"


def repair_strftime(sql: str) -> tuple[str, int]:
    """Restore ``%Y`` inside strftime format literals (T2). Returns ``(sql, n_literals_changed)``."""
    n = 0

    def fix(m: re.Match[str]) -> str:
        nonlocal n
        if "%y" in m.group(2):
            n += 1
            return m.group(1) + m.group(2).replace("%y", "%Y") + m.group(3)
        return m.group(0)

    return _STRFTIME_FMT.sub(fix, sql), n


def load_declared(yaml_path: Path) -> dict[str, list[dict[str, Any]]]:
    """``{yaml_db_name: [{"name", "columns": [{"name","type","pk"}], "fks": [...]}]}`` from
    ``schemas/database_schemas.yaml`` (a list of ``{"database": <origin>, <db>: {<table>: {
    "columns_info": [...], "foreign_keys": [{"column_name", "table_name"}]}}}``). The YAML gives the
    referencing column and the referenced table only; the referenced column is resolved to the
    same-named column of the referenced table, else its single primary key."""
    import yaml

    with yaml_path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    out: dict[str, list[dict[str, Any]]] = {}
    for entry in raw:
        for db, tables in entry.items():
            if db == "database":
                continue
            tlist = []
            for tname, tv in tables.items():
                cols = [{"name": c["column_name"], "type": c.get("column_type") or "", "pk": bool(c.get("primary_key"))}
                        for c in tv.get("columns_info") or []]
                tlist.append({"name": tname, "columns": cols, "fks_raw": tv.get("foreign_keys") or []})
            by_name = {t["name"].lower(): t for t in tlist}
            for t in tlist:
                fks = []
                for fk in t.pop("fks_raw"):
                    ref = by_name.get(str(fk.get("table_name", "")).lower())
                    ref_col = None
                    if ref is not None:
                        same = [c["name"] for c in ref["columns"] if c["name"].lower() == fk["column_name"].lower()]
                        pks = [c["name"] for c in ref["columns"] if c["pk"]]
                        ref_col = same[0] if same else (pks[0] if len(pks) == 1 else None)
                    fks.append({"column": fk["column_name"], "ref_table": ref["name"] if ref else fk.get("table_name"),
                                "ref_column": ref_col})
                t["fks"] = fks
            out[db] = tlist
    return out


def _hf_tree() -> list[dict[str, Any]]:
    import requests

    from .base import UA_DEFAULT, ca_bundle

    url = f"https://huggingface.co/api/datasets/{HF_REPO}/tree/{REVISION}?recursive=true"
    r = requests.get(url, headers={"User-Agent": UA_DEFAULT}, timeout=60, verify=ca_bundle())
    r.raise_for_status()
    return sorted(r.json(), key=lambda t: t["path"])


def _git_blob_sha1(path: Path) -> str:
    h = hashlib.sha1()
    h.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def raw_counts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "total": len(rows),
        "by_origin": sc.counter_dict(Counter(r["db_name"] for r in rows)),
        "by_origin_partition": sc.counter_dict(Counter(f"{r['db_name']}/{r['partition']}" for r in rows)),
        "by_db": sc.counter_dict(Counter(f"{r['db_name']}/{r['db_id']}" for r in rows)),
        "by_difficulty": sc.counter_dict(Counter(r["difficulty"] for r in rows)),
        "hf_splits": {"train": len(rows)},
    }


def readme_discrepancies(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    c = Counter(r["db_name"] for r in rows)
    out = []
    if c.get("bird") != 1139:
        out.append(f"README table states BIRD = 1,139 pairs; finch_dataset.json has {c.get('bird', 0):,}.")
    if c.get("bull") != 4966:
        out.append(f"README table states BULL/CCKS = 4,966 pairs; finch_dataset.json has {c.get('bull', 0):,}.")
    readme_sum = 1100 + 1139 + 4966 + 68907
    if readme_sum != 75725:
        out.append(f"README per-source rows sum to {readme_sum:,}, not the stated total 75,725; the JSON total is "
                   f"{len(rows):,} (it matches the stated total, so the README BIRD/BULL figures are inconsistent).")
    n_cjk = sum(1 for r in rows if r["db_name"] == "bull" and (sc.has_cjk(r["question"]) or sc.has_cjk(r["SQL"])))
    out.append("README describes BULL/CCKS as 'Chinese financial markets' while the card lists language 'en'; "
               f"questions are English translations, {n_cjk} rows keep untranslated Chinese text.")
    n_y = sum(1 for r in rows if re.search(r"strftime\s*\(\s*'[^']*%y", r["SQL"], re.I))
    out.append(f"README claims 'SQL execution verified for all {len(rows):,} queries', but identifiers/literals "
               "are lower-cased, so STRFTIME('%Y…') became STRFTIME('%y…') (unsupported in SQLite 3.49 → NULL) "
               f"in {n_y:,} queries.")
    return out


# --------------------------------------------------------------------------------- commands
def cmd_download(args: argparse.Namespace) -> int:
    info = hf_dataset_info(HF_REPO, REVISION)
    if info["sha"] != REVISION:
        raise SystemExit(f"revision mismatch: {info['sha']} != {REVISION}")
    tree = _hf_tree()
    d = raw_dir(SOURCE_ID)
    write_json(d / "hf_tree.json", tree)
    by_path = {t["path"]: t for t in tree if t["type"] == "file"}
    files = []
    for p in DATA_FILES:
        lfs = (by_path.get(p) or {}).get("lfs") or {}
        meta = download(hf_resolve_url(HF_REPO, p, REVISION), d / p, expected_sha256=lfs.get("oid"))
        meta.update({"repo_path": p, "status": "downloaded", "checksum_source": "hf_lfs_sha256" if lfs else "computed"})
        files.append(meta)
    rows = read_json(d / "finch_dataset.json")
    not_retrieved = []
    for p, t in sorted(by_path.items()):
        if not p.endswith(".sqlite"):
            continue
        short = p[len(DB_PREFIX):]
        lfs = t.get("lfs") or {}
        status = DB_EXCLUDED.get(short, "not_downloaded_network_policy")
        not_retrieved.append({
            "repo_path": p, "url": hf_resolve_url(HF_REPO, p, REVISION), "path": f"data/raw/finch/{p}",
            "bytes_expected": lfs.get("size", t.get("size")), "sha256_expected": lfs.get("oid"),
            "git_blob_sha1_expected": None if lfs else t.get("oid"), "status": status,
        })
    planned = [f for f in not_retrieved if f["status"] == "not_downloaded_network_policy"]
    manifest = _manifest_base(info, rows)
    manifest.update({
        "files": files,
        "files_not_retrieved": not_retrieved,
        "download_plan": {
            "databases_planned": len(planned), "bytes_planned": sum(f["bytes_expected"] for f in planned),
            "excluded": DB_EXCLUDED,
            "network_policy_event": {
                "date_utc": utc_now()[:10],
                "observation": "HTTPS download of text2sql-db/text2sql/bird/bird.sqlite returned HTTP 403 from the "
                               "corporate McAfee Web Gateway (rule 'Block Types From Download Media Type Blocklist', "
                               "detected media type application/x-sqlite-db).",
                "action": "No further SQLite downloads attempted (no alternative URLs, archives or mirrors). "
                          "AI-recommendation guardrail verdict: DEFER (no approved policy source available). "
                          "Escalation path: InfoSec Consultation (ServiceNow).",
                "consequence": "Schemas taken from schemas/database_schemas.yaml; gold SQL checked with EXPLAIN on "
                               "schema-only databases; gold execution pending until the database files are present "
                               "(verify with `python -m fincode_synth.ingest.finch verify-local`).",
            },
        },
    })
    old = read_manifest(SOURCE_ID) or {}
    for k in ("processing", "local_database_verification"):
        if k in old:
            manifest[k] = old[k]
    out = write_manifest(SOURCE_ID, manifest)
    print(f"wrote {sc.rel(out)}: {len(files)} files, {len(not_retrieved)} databases listed (not retrieved)")
    return 0


def _manifest_base(info: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "name": "FINCH – Financial Intelligence using Natural language for Contextualized SQL Handling",
        "role": "finance_sql",
        "homepage": HOMEPAGE,
        "citation": CITATION,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "upstream_licenses": {k: {"dataset": v[0], "license": v[1]} for k, v in UPSTREAM.items()},
        "may_redistribute": False,
        "may_train": True,
        "usage_notes": [
            "CC BY-NC 4.0: non-commercial academic research (MSc thesis) permitted; attribution to FINCH and to "
            "the upstream datasets (Spider, BIRD, BookSQL, BULL) required.",
            "Upstream terms still bind the derived material: BookSQL rows are CC BY-NC-SA 4.0 (and BookSQL's HF gate "
            "asks users not to re-share the data); Spider/BIRD rows are CC BY-SA 4.0. FINCH's re-licensing as "
            "CC BY-NC 4.0 (no ShareAlike) is not compatible with those SA terms; we therefore treat every FINCH row "
            "under its most restrictive upstream terms (NC + SA, no re-distribution).",
            "Only manifests, scripts, ids and aggregate statistics are committed to git; questions, SQL, schemas and "
            "databases stay in git-ignored data/raw and data/interim.",
        ],
        "revision": {"hf_repo": HF_REPO, "sha": info.get("sha"), "last_modified": info.get("last_modified"),
                     "gated": info.get("gated"), "license_tag": info.get("license")},
        "raw_counts": raw_counts(rows),
        "readme_discrepancies": readme_discrepancies(rows),
        "status": "ingested",
        "status_detail": "questions, SQL and declared schemas ingested and transformed to v2; SQLite databases not "
                         "retrieved (network policy) so gold execution is pending; EXPLAIN validation against "
                         "schema-only databases performed.",
        "reasons": [
            "Essential finance-specific SQL source for RQ1 (finance-specific vs domain-agnostic adaptation).",
            "Contains BookSQL (68,907 rows), BULL (4,906), Spider financial subset (1,100) and BIRD financial "
            "subset (812): overlaps with Spider must be resolved before 1E (see sql_overlap).",
        ],
    }


def cmd_verify_local(args: argparse.Namespace) -> int:
    man = read_manifest(SOURCE_ID)
    if not man:
        raise SystemExit("run `download` first")
    results = []
    for f in man.get("files_not_retrieved", []):
        p = sc.ROOT / f["path"]
        if not p.exists():
            results.append({"path": f["path"], "status": "missing"})
            continue
        if f.get("sha256_expected"):
            got = _sha256_stream(p)
            ok = got == f["sha256_expected"]
            results.append({"path": f["path"], "status": "verified" if ok else "checksum_mismatch", "sha256": got,
                            "bytes": p.stat().st_size, "checked_utc": utc_now()})
        else:
            got = _git_blob_sha1(p)
            ok = got == f.get("git_blob_sha1_expected")
            results.append({"path": f["path"], "status": "verified" if ok else "checksum_mismatch",
                            "git_blob_sha1": got, "bytes": p.stat().st_size, "checked_utc": utc_now()})
    man.pop("environment", None)
    man.pop("source_id", None)
    man["local_database_verification"] = {"checked_utc": utc_now(), "summary": sc.counter_dict(Counter(r["status"] for r in results)),
                                          "files": results}
    write_manifest(SOURCE_ID, man)
    print(json.dumps(man["local_database_verification"]["summary"]))
    return 0


def _sha256_stream(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def transform_rows(rows: Sequence[Mapping[str, Any]], declared: Mapping[str, list[dict[str, Any]]], *,
                   db_root: Path, interim: Path, repair: bool = True, execute: bool = True,
                   exec_sample: int = 0, seed: int = 20251208, timeout_s: float = 10.0, max_rows: int = 200_000,
                   processes: int | None = None, source_version: str = REVISION, verbose: bool = False
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Transform FINCH rows into v2 records. Returns ``(records, rejected, summary)``.

    ``db_root`` is the directory holding ``<origin>/…/<db>.sqlite``; ``declared`` maps YAML database
    names to declared tables. Pure function of its inputs (the tests call it with a temp DB).
    """
    t0 = time.monotonic()
    schema_dir = interim / "schema_dbs"
    dbs = sorted({(r["db_name"], r["db_id"]) for r in rows})
    schemas, stats, real_paths, schema_paths, db_status = {}, {}, {}, {}, {}
    for origin, db_id in dbs:
        ydb = YAML_DB_ALIAS.get(db_id, db_id)
        real = db_root / db_relpath(origin, db_id)
        decl = declared.get(ydb)
        real_paths[db_id] = real if real.exists() else None
        if decl:
            schema_paths[db_id] = sc.build_schema_only_db(decl, schema_dir / f"{db_id}.sqlite")
        if real.exists():
            schemas[db_id], stats[db_id] = sc.schema_from_sqlite(real, db_id)
        elif decl:
            schemas[db_id] = sc.schema_from_declared(db_id, decl, schema_source="finch_database_schemas_yaml")
            stats[db_id] = sc.declared_stats(decl)
        db_status[f"finch:{db_id}"] = {"db_id": db_id, "origin": origin, "path": sc.rel(real), "available": real.exists(),
                                        "schema_source": schemas.get(db_id, {}).get("schema_source"),
                                        "schema_only_db": sc.rel(schema_paths[db_id]) if db_id in schema_paths else None,
                                        "stats": stats.get(db_id)}
    prepared = []
    for r in rows:
        q, sql0 = str(r["question"]).strip(), str(r["SQL"]).strip()
        sql, n_rep = repair_strftime(sql0) if repair else (sql0, 0)
        prepared.append((r, q, sql0, sql, n_rep))
    exec_keys: set[int] | None = None
    if exec_sample:
        by_db = defaultdict(list)
        for r, *_ in prepared:
            by_db[r["db_id"]].append(r)
        exec_keys = set()
        for db_id, items in by_db.items():
            pick = sc.sample_stratified(items, lambda x: (x["partition"], x["difficulty"]), exec_sample, seed)
            exec_keys.update(int(x["question_id"]) for x in pick)
    jobs = []
    for r, q, sql0, sql, n_rep in prepared:
        qid = int(r["question_id"])
        real = real_paths.get(r["db_id"])
        jobs.append((qid, sql, str(real) if real else None, str(schema_paths[r["db_id"]]) if r["db_id"] in schema_paths else None,
                     execute and (exec_keys is None or qid in exec_keys), timeout_s, max_rows))
    prog = (lambda i, n: print(f"  validated {i:,}/{n:,}", file=sys.stderr)) if verbose else None
    results = sc.validate_queries(jobs, processes=processes, progress=prog)
    records, rejected = [], []
    transformations_base = [f"load {HF_REPO}@{source_version}:finch_dataset.json", "T1 strip question/SQL whitespace"]
    for r, q, sql0, sql, n_rep in prepared:
        qid = int(r["question_id"])
        res = results[qid]
        db_id, origin = r["db_id"], r["db_name"]
        reasons = []
        if sc.has_cjk(q) or sc.has_cjk(sql):
            reasons.append("non_english_text")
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
        f = sc.sql_features(sql)
        base = {"question_id": qid, "db_id": db_id, "db_name": origin, "partition": r["partition"],
                "source_record_id": str(qid)}
        if reasons:
            rejected.append({**base, "reasons": reasons, "explain_error": res.get("explain_error"),
                             "exec_error": res.get("exec_error"), "explain_db": res.get("explain_db")})
            continue
        domain = DOMAIN_MAP.get(db_id, "general")
        tt, cat = sc.classify_task(f)
        hard = sc.approx_hardness(f)
        transformations = list(transformations_base)
        if n_rep:
            transformations.append(f"T2 strftime_year_repair: {n_rep} format literal(s) '%y'→'%Y'")
        transformations += ["map db_id→domain (finch.DOMAIN_MAP)", "difficulty: approx Spider hardness",
                            f"schema: {schemas[db_id]['schema_source']}",
                            "validation: EXPLAIN on " + str(res.get("explain_db"))
                            + ("; gold execution" if res.get("exec_ok") is not None else "; gold execution pending")]
        up_name, up_lic = UPSTREAM[origin]
        gates = {"syntax": True, "schema_validity": True,
                 "execution": None if res.get("exec_ok") is None else bool(res["exec_ok"] and not res.get("truncated")),
                 "non_degenerate": None if res.get("exec_ok") is None else not res.get("degenerate"),
                 "deterministic": not f["time_relative"], "language_en": True, "provenance": True,
                 "metadata_completeness": True, "reproducibility": True,
                 "explain_mode": res.get("explain_db"), "gold_sql_repaired": bool(n_rep)}
        rec = sc.build_record(
            src_code=SRC_CODE, domain=domain, local_id=f"{qid:06d}", corpus="finance_sql",
            template_family_id=sc.template_family(SOURCE_ID, sql), task_type=tt, task_category=cat,
            difficulty=sc.HARDNESS_TO_DIFFICULTY[hard],
            source={"dataset": "FINCH", "source_record_id": str(qid), "license": LICENSE, "source_version": source_version,
                    "url": HOMEPAGE, "origin_dataset": up_name, "upstream_license": up_lic, "partition": r["partition"],
                    "difficulty_label": r["difficulty"], "finch_db_name": origin, "finance_relevance": RELEVANCE.get(db_id),
                    "approx_spider_hardness": hard},
            question=q, schema=schemas[db_id], sql=sql, fixture_id=f"finch:{db_id}",
            expected_digest=res.get("digest"),
            validation={"syntax_ok": True, "exec_ok": res.get("exec_ok"), "matches_expected": None, "gates": gates,
                        "elapsed_s": res.get("elapsed_s")},
            generator=GENERATOR, transformations=transformations, order_matters=f["outer_has_order_by"])
        if n_rep:
            rec["reference"]["source_code"] = sql0
        records.append(rec)
    records.sort(key=lambda x: x["task_id"])
    rejected.sort(key=lambda x: x["question_id"])
    summary = _validation_summary(rows, records, rejected, results, db_status, time.monotonic() - t0, exec_sample, repair)
    return records, rejected, summary


def _validation_summary(rows, records, rejected, results, db_status, elapsed, exec_sample, repair) -> dict[str, Any]:
    by_db = defaultdict(Counter)
    for r in rows:
        res = results[int(r["question_id"])]
        key = f"{r['db_name']}/{r['db_id']}"
        by_db[key]["raw"] += 1
        by_db[key][f"explain_{res.get('explain_db')}_{'ok' if res.get('explain_ok') else 'fail'}"] += 1
        if res.get("exec_ok") is not None:
            by_db[key]["exec_ok" if res["exec_ok"] else "exec_fail"] += 1
            if res.get("degenerate"):
                by_db[key]["degenerate"] += 1
    for rec in records:
        by_db[f"{rec['source']['finch_db_name']}/{rec['schema']['db_id']}"]["valid"] += 1
    reasons = Counter(x for r in rejected for x in r["reasons"])
    errs = Counter(res.get("explain_error_class") for res in results.values() if res.get("explain_ok") is False)
    exec_errs = Counter(res.get("exec_error_class") for res in results.values() if res.get("exec_ok") is False)
    times = [res["elapsed_s"] for res in results.values() if res.get("elapsed_s") is not None]
    executed = sum(1 for res in results.values() if res.get("exec_ok") is not None)
    return {
        "source": SOURCE_ID, "raw": len(rows), "valid": len(records), "rejected": len(rejected),
        "rejection_reasons": sc.counter_dict(reasons), "explain_error_classes": sc.counter_dict(errs),
        "explain_mode": sc.counter_dict(Counter(res.get("explain_db") for res in results.values())),
        "executed": executed, "exec_ok": sum(1 for res in results.values() if res.get("exec_ok")),
        "exec_error_classes": sc.counter_dict(exec_errs),
        "degenerate": sum(1 for res in results.values() if res.get("degenerate")),
        "exec_time_s": sc.length_stats(times) if times else None,
        "exec_sample_per_db": exec_sample or None, "strftime_repair": repair,
        "repaired_records": sum(1 for r in records if r["validation"]["gates"]["gold_sql_repaired"]),
        "time_relative_records": sum(1 for r in records if not r["validation"]["gates"]["deterministic"]),
        "by_db": {k: dict(sorted(v.items())) for k, v in sorted(by_db.items())},
        "databases": db_status, "elapsed_s": round(elapsed, 1),
        "rejected_examples": [{k: r[k] for k in ("question_id", "db_id", "reasons", "explain_error")} for r in rejected[:25]],
    }


def cmd_transform(args: argparse.Namespace) -> int:
    rows = read_json(RAW / "finch_dataset.json")
    declared = load_declared(RAW / "schemas" / "database_schemas.yaml")
    records, rejected, summary = transform_rows(
        rows, declared, db_root=RAW / "text2sql-db" / "text2sql", interim=INTERIM, repair=not args.no_repair,
        execute=not args.no_exec, exec_sample=args.exec_sample, seed=args.seed, timeout_s=args.timeout,
        processes=args.processes, verbose=True)
    from ..common.records import validate_records

    bad = validate_records(records)
    if bad:
        raise SystemExit(f"{len(bad)} records fail validate_record, e.g. {next(iter(bad.items()))}")
    write_jsonl(INTERIM / "records.jsonl", records)
    write_jsonl(INTERIM / "rejected.jsonl", rejected)
    write_json(INTERIM / "db_index.json", {k: v["path"] for k, v in sorted(summary["databases"].items())})
    write_json(INTERIM / "db_status.json", summary["databases"])
    summary["environment"] = __import__("fincode_synth.common.env", fromlist=["environment"]).environment(seed=args.seed)
    write_json(REPORTS / "finch_validation.json", summary)
    man = read_manifest(SOURCE_ID)
    if man:
        man.pop("environment", None)
        man.pop("source_id", None)
        man["processing"] = {"transformed_utc": utc_now(), "raw": summary["raw"], "valid": summary["valid"],
                             "rejected": summary["rejected"], "rejection_reasons": summary["rejection_reasons"],
                             "executed": summary["executed"], "repaired_records": summary["repaired_records"],
                             "outputs": ["data/interim/finch/records.jsonl", "data/interim/finch/rejected.jsonl",
                                         "data/interim/finch/db_index.json", "reports/phase1b/sql_sources/finch_validation.json"]}
        write_manifest(SOURCE_ID, man)
    print(f"finch: raw={summary['raw']:,} valid={summary['valid']:,} rejected={summary['rejected']:,} "
          f"executed={summary['executed']:,} ({summary['elapsed_s']} s)")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    from .sql_report import profile_source

    rows = read_json(RAW / "finch_dataset.json")
    declared = load_declared(RAW / "schemas" / "database_schemas.yaml")
    status = read_json(INTERIM / "db_status.json") if (INTERIM / "db_status.json").exists() else {}
    items = [{"id": int(r["question_id"]), "question": r["question"], "sql": r["SQL"], "group": r["db_name"],
              "split": r["partition"], "db_id": r["db_id"], "difficulty_label": r["difficulty"]} for r in rows]
    prof = profile_source(SOURCE_ID, items, samples_per_group=3, seed=args.seed)
    # FINCH may not be redistributed (data/manifests/finch.json) and BookSQL's upstream access gate
    # forbids re-sharing its content, so committed reports list sample rows by id only.
    if isinstance(prof.get("samples"), dict):
        prof["samples"].pop("book_sql", None)
        prof["samples"] = {g: [{k: s.get(k) for k in ("id", "db_id", "split")} for s in lst]
                           for g, lst in prof["samples"].items()}
        prof["samples_note"] = ("Sample rows listed by id only: FINCH content is not redistributed (CC BY-NC 4.0, "
                                "may_redistribute false); BookSQL-origin samples omitted (upstream gate forbids "
                                "re-sharing). Look ids up in the local FINCH copy.")
    prof["fields"] = {"finch_dataset.json": sorted(rows[0].keys()),
                      "database_schemas.yaml": ["database", "<db>.<table>.columns_info[column_name,column_type,primary_key]",
                                                "<db>.<table>.foreign_keys[column_name,table_name]"]}
    prof["databases"] = {k: {"origin": v["origin"], "available": v["available"], "schema_source": v["schema_source"],
                             **(v.get("stats") or {})} for k, v in status.items()}
    prof["declared_schema_totals"] = {"databases": len(declared), "tables": sum(len(v) for v in declared.values()),
                                      "columns": sum(len(t["columns"]) for v in declared.values() for t in v),
                                      "foreign_keys": sum(len(t["fks"]) for v in declared.values() for t in v)}
    prof["bull_language_check"] = bull_language_check(rows, declared)
    prof["lowercasing_artefacts"] = lowercasing_artefacts(rows)
    write_json(REPORTS / "finch_profile.json", prof)
    print(f"wrote {sc.rel(REPORTS / 'finch_profile.json')}")
    return 0


def bull_language_check(rows: Sequence[Mapping[str, Any]], declared: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Language of BULL questions, SQL literals and schema identifiers (decides inclusion)."""
    bull = [r for r in rows if r["db_name"] == "bull"]
    idents = [n for db in ("ccks_fund", "ccks_stock", "ccks_macro") for t in declared.get(db, [])
              for n in [t["name"], *[c["name"] for c in t["columns"]]]]
    lits = [lit for r in bull for lit in sc.sql_string_literals(r["SQL"])]
    return {
        "rows": len(bull),
        "questions_with_cjk": sum(sc.has_cjk(r["question"]) for r in bull),
        "sql_with_cjk": sum(sc.has_cjk(r["SQL"]) for r in bull),
        "rows_with_cjk_any": sum(sc.has_cjk(r["question"]) or sc.has_cjk(r["SQL"]) for r in bull),
        "string_literals": len(lits), "string_literals_with_cjk": sum(sc.has_cjk(x) for x in lits),
        "schema_identifiers": len(idents), "schema_identifiers_ascii": sum(x.isascii() for x in idents),
        "decision": "include (English questions, ASCII/English-abbreviation schema, English literals); reject the "
                    "rows with CJK text (untranslated names inconsistent with the English question); flag market = CN "
                    "(Chinese securities/funds/macro data) – suitable as a cross-market finance slice.",
        "examples_rejected": [{"question_id": r["question_id"], "db_id": r["db_id"]} for r in bull
                              if sc.has_cjk(r["question"]) or sc.has_cjk(r["SQL"])],
    }


def lowercasing_artefacts(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Evidence that FINCH lower-cased identifiers and literals (keywords stay upper-case)."""
    c_y = Counter(r["db_name"] for r in rows if re.search(r"strftime\s*\(\s*'[^']*%y", r["SQL"], re.I))
    c_cmp = Counter(r["db_name"] for r in rows
                    if re.search(r"strftime\s*\(\s*'%y'\s*,[^)]*\)\s*(=|<>|!=|<=|>=|<|>|between|in)\s*\(?\s*'\d{4}", r["SQL"], re.I))
    upper_lits = Counter(r["db_name"] for r in rows if any(re.search(r"[A-Z]", x) for x in sc.sql_string_literals(r["SQL"])))
    return {"strftime_lowercase_y_rows": sc.counter_dict(c_y), "strftime_y_vs_4digit_year_rows": sc.counter_dict(c_cmp),
            "rows_with_uppercase_string_literal": sc.counter_dict(upper_lits),
            "note": "SQLite 3.49 returns NULL for strftime('%y', …); T2 restores '%Y'. Lower-cased literal values "
                    "(e.g. BIRD 'POPLATEK PO OBRATU' → 'poplatek po obratu') only match if FINCH's databases were "
                    "lower-cased too – verify once the databases are available."}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.ingest.finch", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("download", help="pinned JSON/YAML/README + HF tree metadata; write manifest")
    sub.add_parser("verify-local", help="verify database files placed under data/raw/finch/text2sql-db")
    for name in ("transform", "all"):
        p = sub.add_parser(name, help="transform to v2 records" if name == "transform" else "download + transform + profile")
        p.add_argument("--no-repair", action="store_true", help="disable T2 strftime('%%y') repair")
        p.add_argument("--no-exec", action="store_true", help="EXPLAIN only, even when databases are present")
        p.add_argument("--exec-sample", type=int, default=0,
                       help="execute at most N gold queries per database (seeded stratified sample; 0 = all)")
        p.add_argument("--timeout", type=float, default=10.0)
        p.add_argument("--processes", type=int, default=None)
        p.add_argument("--seed", type=int, default=20251208)
    p = sub.add_parser("profile", help="profile raw format, counts, lengths, SQL features")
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
