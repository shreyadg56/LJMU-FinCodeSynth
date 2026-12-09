"""Reproducible audit of FinCodeSynth Synthetic Dataset v1 (deliverable 1A).

Run from the repository root::

    PYTHONPATH=src python -m fincode_synth.audit.dataset_audit --root . --out reports/phase1a

The audit is organised by the 13 checklist items of the curation-options document:

 1. integrity – counts, combined file = union of language files, split membership and content,
    ``CHECKSUMS.txt``; plus the seed-42 replay (``v1_lineage``) and a full regeneration;
 2. fixture profile – every CSV and SQLite table (rows, columns, declared types, inferred value
    kinds, PK/FK declarations, implied foreign keys and orphans);
 3. missing values and invalid types (NULL/blank cells; numeric values stored as TEXT);
 4. exact intent and code duplicates;
 5. template-level and near-duplicates on every DESIGN.md §4 key, conflicting labels and
    cross-language equivalents;
 6. train/validation/test overlap for every key, per language;
 7. schema and task-family coverage, unused fixture tables, empty column lists;
 8. parsing of every reference (sqlparse + ``EXPLAIN``; ``ast`` + sandbox policy);
 9. isolated execution of every distinct reference, mapped back to records;
10. financial-semantics rules (:mod:`fincode_synth.audit.financial_rules`);
11. task-type and difficulty distributions;
12. before/after quality statistics and leakage-free split capacity;
13. environment and repository commit.

Outputs (``--out``): ``dataset_audit_report.json``, ``dataset_profile.csv``,
``duplicate_analysis.csv``, ``split_leakage_report.csv``, ``reference_validation_report.csv``,
``financial_findings.csv``, ``figures/*.svg`` and ``Dataset_Audit_Report.md``.

Determinism: all collections are sorted before writing and JSON uses ``sort_keys``. The only
run-dependent values are ``environment.generated_utc`` and execution timings (``elapsed_s``
columns / ``timing`` blocks).
"""
from __future__ import annotations

import argparse
import ast
import json
import shutil
import sqlite3
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

from fincode_synth.common import keys as K
from fincode_synth.common.env import environment
from fincode_synth.common.io import canonical_json, read_json, sha256_file, sha256_text, write_csv, write_json
from fincode_synth.common.minhash import clusters, near_duplicate_pairs
from fincode_synth.common.normalize import intent_norm
from fincode_synth.execution.compare import compare_results
from fincode_synth.execution.py_runner import PythonSandbox, check_policy
from fincode_synth.execution.sql_runner import explain_ok, run_sql

from . import financial_rules as FR
from .code_facts import facts
from .v1_lineage import LineageResult, family_key, regenerate, verify_replay

__all__ = ["AUDIT_KEYS", "SPLITS", "V1Corpus", "load_corpus", "run_audit", "main"]

SPLITS = ("train", "validation", "test")
LANGS = ("sql", "python")
SPLIT_PAIRS = (("test", "train"), ("validation", "train"), ("test", "validation"))
#: Keys audited (DESIGN.md §4). ``schema_context`` is the canonical JSON of the schema shown
#: to the model; ``generator_family`` comes from the seed-42 replay.
AUDIT_KEYS = (
    "content_without_id", "code_exact", "code_norm", "code_shape", "code_skeleton", "code_struct",
    "intent_exact", "intent_norm", "intent_template", "prompt_schema", "schema_context", "schema_id",
    "generator_family",
)
NEAR_DUP_THRESHOLD = 0.9
SEMANTIC_ERROR_RULES = ("FIN-01a", "FIN-01b", "FIN-01c", "FIN-01d", "FIN-02", "FIN-04", "FIN-05",
                        "FIN-08b", "FIN-10a", "FIN-10b", "FIN-12")

# Earlier Phase-1A measurements (Python 3.12 / pandas 2.2) that this audit must reproduce.
EARLIER_PHASE1A = {
    "sql_records": 5000, "python_records": 3000,
    "train": [5600, 3499, 2101], "validation": [1200, 750, 450], "test": [1200, 751, 449],
    "distinct_content_without_id": [2029, 107, 2136], "distinct_code_shape": [447, 41, 488],
    "generator_families": [14, 14], "duplicate_excess_all": 5864, "duplicate_excess_all_pct": 73.30,
    "python_duplicate_excess": 2893, "python_duplicate_excess_pct": 96.43, "distinct_raw_intents": 2131,
    "test_prompt_schema_in_train": {"sql": [474, 751], "python": [449, 449]},
    "test_code_shape_in_train": {"sql": [743, 751], "python": [449, 449]},
    "validation_code_exact_in_train": [905, 1200], "test_code_exact_in_validation": [847, 1200],
    "empty_successful_sql_results": 147, "empty_successful_sql_results_test": 24,
    "python_bank_accounts_empty_columns": [52, 30, 22],
    "loans_before_signup": [560, 1000], "closed_loans_positive_balance": 250, "current_loans_dpd_gt_30": 101,
    "accounts_before_signup": [464, 700], "retail_before_signup": [162, 1500], "txn_before_open": [136, 1810],
    "ratio_below_threshold_within_limit": 98, "ledger_both_debit_credit": [1400, 1400],
    "gross_margin_records": [553, 338, 215], "banking_join_mixed_ccy": 582, "ledger_mixed_ccy": 460,
    "retail_mixed_ccy_claimed": 1202, "retail_mixed_ccy_rule_money_sum_avg_no_currency": 1003,
    "trivial_group_counts": 111,
    "non_additive_sums": {"total": 407, "metric_value": 97, "threshold": 90, "pd": 68, "delinquency_days": 56,
                          "interest_rate": 50, "lgd": 46, "test": 49},
    "saved_em": {"python": 94.88, "sql": 62.98},
    "sql_00019_central_gross_to_net": [39.74, 33.58], "sql_00001_credit_delta": 22449.00,
}


def pct(a: float, b: float, dp: int = 2) -> float:
    """``100·a/b`` rounded to ``dp`` decimals (0 when ``b`` is 0)."""
    return round(100.0 * a / b, dp) if b else 0.0


# =========================================================================== corpus loading
class V1Corpus:
    """The shipped v1 corpus: records (``fincode_all.jsonl`` order), splits, lineage and keys."""

    def __init__(self, root: Path, records: list[dict[str, Any]], split_records: dict[str, list[dict[str, Any]]],
                 lineage: LineageResult):
        self.root = root
        self.records = records
        self.by_id = {r["id"]: r for r in records}
        self.split_records = split_records
        self.split_of: dict[str, str] = {}
        for s in SPLITS:
            for r in split_records[s]:
                self.split_of.setdefault(r["id"], s)
        self.lineage = lineage
        self.template = {rid: lineage.templates[rid] for rid in self.by_id}
        self.family = {rid: family_key(self.by_id[rid]["language"], t) for rid, t in self.template.items()}
        self._keys: dict[str, dict[str, str]] | None = None
        self._kstr: dict[str, dict[str, str]] | None = None

    def ids(self, language: str | None = None, split: str | None = None) -> list[str]:
        return [r["id"] for r in self.records
                if (language in (None, "all") or r["language"] == language)
                and (split is None or self.split_of.get(r["id"]) == split)]

    @property
    def key_strings(self) -> dict[str, dict[str, str]]:
        """Un-hashed key strings per record (``common.keys.key_strings``)."""
        if self._kstr is None:
            self._kstr = {r["id"]: K.key_strings(r) for r in self.records}
        return self._kstr

    @property
    def keys(self) -> dict[str, dict[str, str]]:
        """Hashed DESIGN.md §4 keys per record plus ``generator_family``."""
        if self._keys is None:
            out = {}
            for r in self.records:
                k = dict(K.record_keys(r))
                k["generator_family"] = self.family[r["id"]]
                out[r["id"]] = k
            self._keys = out
        return self._keys


def load_corpus(root: str | Path = ".") -> V1Corpus:
    root = Path(root).resolve()
    records = [json.loads(line) for line in (root / "data/processed/fincode_all.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    splits = {s: [json.loads(line) for line in (root / f"data/splits/{s}.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
              for s in SPLITS}
    lineage = verify_replay(root / "data/processed")
    return V1Corpus(root, records, splits, lineage)


def read_fixture(root: Path) -> dict[str, pd.DataFrame]:
    """Fixture CSVs as text (``dtype=str``, no NA conversion) so values are audited exactly."""
    return {p.stem: pd.read_csv(p, dtype=str, keep_default_na=False)
            for p in sorted((root / "data/raw/csv").glob("*.csv"))}


# ================================================================== 1. integrity checks
def check_integrity(c: V1Corpus) -> dict[str, Any]:
    """Item 1: counts, union, split membership/content, metadata and CHECKSUMS.txt."""
    root = c.root
    sql = [json.loads(x) for x in (root / "data/processed/fincode_sql.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    py = [json.loads(x) for x in (root / "data/processed/fincode_python.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    all_ids = [r["id"] for r in c.records]
    union_equal = canonical_json(sorted(sql + py, key=lambda r: r["id"])) == canonical_json(sorted(c.records, key=lambda r: r["id"]))
    concat_equal = [canonical_json(r) for r in sql + py] == [canonical_json(r) for r in c.records]
    membership = Counter()
    content_mismatch: list[str] = []
    for s in SPLITS:
        for r in c.split_records[s]:
            membership[r["id"]] += 1
            if canonical_json(r) != canonical_json(c.by_id.get(r["id"], {})):
                content_mismatch.append(r["id"])
    in_exactly_one = sum(1 for i in all_ids if membership.get(i, 0) == 1)
    missing = sorted(i for i in all_ids if membership.get(i, 0) == 0)
    multiple = sorted(i for i, n in membership.items() if n > 1)
    unknown = sorted(set(membership) - set(all_ids))
    split_counts = {s: {"all": len(c.split_records[s]),
                        "sql": sum(r["language"] == "sql" for r in c.split_records[s]),
                        "python": sum(r["language"] == "python" for r in c.split_records[s])} for s in SPLITS}
    meta = read_json(root / "data/processed/dataset_metadata.json")
    recount = {"total_records": len(c.records), "seed": 42,
               "by_language": dict(Counter(r["language"] for r in c.records)),
               "by_task_type": dict(Counter(r["task_type"] for r in c.records)),
               "by_difficulty": dict(Counter(r["difficulty"] for r in c.records))}
    checksums = []
    ck = root / "CHECKSUMS.txt"
    if ck.exists():
        for line in ck.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            digest, rel = line.split(None, 1)
            p = root / rel.strip()
            actual = sha256_file(p) if p.exists() else None
            checksums.append({"file": rel.strip(), "expected": digest, "actual": actual, "ok": actual == digest})
    return {
        "counts": {"sql_file": len(sql), "python_file": len(py), "combined_file": len(c.records),
                   "distinct_ids": len(set(all_ids)), "duplicate_ids": len(all_ids) - len(set(all_ids))},
        "combined_equals_union_of_language_files": union_equal,
        "combined_equals_sql_then_python_concatenation": concat_equal,
        "split_counts": split_counts,
        "records_in_exactly_one_split": in_exactly_one,
        "records_missing_from_splits": missing,
        "records_in_multiple_splits": multiple,
        "split_ids_not_in_corpus": unknown,
        "split_records_with_different_content": sorted(content_mismatch),
        "metadata_matches_recount": canonical_json(meta) == canonical_json(recount),
        "metadata": meta,
        "checksums": checksums,
        "checksums_all_ok": bool(checksums) and all(x["ok"] for x in checksums),
        "split_shares": {s: pct(split_counts[s]["all"], len(c.records)) for s in SPLITS},
    }


# ============================================================== 2–3. fixture profiling
def _kind(v: str) -> str:
    import re

    s = v.strip()
    if s == "":
        return "blank"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return "date"
    if re.fullmatch(r"[+-]?\d+", s):
        return "int"
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+(\.\d+)?[eE][+-]?\d+)", s):
        return "decimal"
    return "text"


def _column_kind(kinds: Counter) -> str:
    ks = {k for k in kinds if k != "blank"}
    if not ks:
        return "blank"
    if ks <= {"int", "decimal"}:
        return "decimal" if "decimal" in ks else "int"
    if len(ks) == 1:
        return next(iter(ks))
    return "mixed(" + "+".join(sorted(ks)) + ")"


IMPLIED_FKS = (
    ("retail_transactions", "customer_id", "customers", "customer_id"),
    ("bank_accounts", "customer_id", "customers", "customer_id"),
    ("loans", "customer_id", "customers", "customer_id"),
    ("account_transactions", "account_id", "bank_accounts", "account_id"),
    ("trades", "instrument", "market_prices", "instrument"),
    ("exposures", "counterparty_id", "trades", "counterparty_id"),
)


def profile_fixture(root: Path, tables: Mapping[str, pd.DataFrame]) -> dict[str, Any]:
    """Items 2–3: per table and column – rows, declared SQLite type, inferred value kind,
    NULL/blank counts, SQLite storage classes, declared PK/FK, implied FKs and orphans."""
    db = root / "data/raw/finance_fixture.db"
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    out: dict[str, Any] = {"tables": {}, "implied_foreign_keys": [], "sqlite_version": sqlite3.sqlite_version}
    try:
        sqlite_tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        indexes = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index' ORDER BY name")]
        out["sqlite_tables"] = sqlite_tables
        out["sqlite_indexes"] = indexes
        for name, df in sorted(tables.items()):
            info = con.execute(f'PRAGMA table_info("{name}")').fetchall() if name in sqlite_tables else []
            fks = con.execute(f'PRAGMA foreign_key_list("{name}")').fetchall() if name in sqlite_tables else []
            n_sqlite = con.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] if name in sqlite_tables else None
            cols: dict[str, Any] = {}
            for col in df.columns:
                kinds = Counter(_kind(v) for v in df[col].tolist())
                typeof = dict(con.execute(f'SELECT typeof("{col}"), COUNT(*) FROM "{name}" GROUP BY 1').fetchall()) if info else {}
                n_null = con.execute(f'SELECT COUNT(*) FROM "{name}" WHERE "{col}" IS NULL').fetchone()[0] if info else None
                n_blank_db = con.execute(f'SELECT COUNT(*) FROM "{name}" WHERE TRIM("{col}") = \'\'').fetchone()[0] if info else None
                declared = next((r[2] for r in info if r[1] == col), None)
                kind = _column_kind(kinds)
                non_blank = df[col][df[col].str.strip() != ""]
                if kind in {"int", "decimal"}:
                    nums = pd.to_numeric(non_blank)
                    lo, hi = float(nums.min()), float(nums.max())
                    rng = [int(lo) if kind == "int" else lo, int(hi) if kind == "int" else hi]
                else:
                    rng = [non_blank.min(), non_blank.max()] if len(non_blank) else [None, None]
                cols[col] = {
                    "declared_type": declared, "inferred_kind": kind, "kind_counts": dict(sorted(kinds.items())),
                    "n_distinct": int(df[col].nunique()), "csv_blank": int(kinds.get("blank", 0)),
                    "sqlite_null": n_null, "sqlite_blank": n_blank_db, "sqlite_storage_classes": typeof,
                    "min": rng[0], "max": rng[1], "unique": bool(df[col].is_unique),
                    "numeric_stored_as_text": kind in {"int", "decimal"} and (declared or "").upper() == "TEXT",
                }
            out["tables"][name] = {
                "csv_rows": len(df), "csv_columns": len(df.columns), "sqlite_rows": n_sqlite,
                "sqlite_columns": len(info), "declared_pk_columns": [r[1] for r in info if r[5]],
                "declared_foreign_keys": len(fks), "columns": cols,
                "candidate_key": next((col for col in df.columns if df[col].is_unique), None),
                "first_column_unique": bool(df[df.columns[0]].is_unique),
            }
        # demonstration that TEXT storage changes comparison semantics (item 3)
        demo = con.execute("SELECT SUM(delinquency_days > 30), SUM(CAST(delinquency_days AS REAL) > 30), "
                           "SUM((delinquency_days > 30) <> (CAST(delinquency_days AS REAL) > 30)) FROM loans").fetchone()
        demo_max = con.execute("SELECT MAX(amount), MAX(CAST(amount AS REAL)) FROM account_transactions").fetchone()
        out["text_comparison_demo"] = {
            "description": "TEXT affinity turns numeric comparisons into string comparisons unless CAST is used",
            "loans_delinquency_days_gt_30_uncast": demo[0], "loans_delinquency_days_gt_30_cast": demo[1],
            "loans_rows_classified_differently": demo[2],
            "account_transactions_max_amount_uncast": demo_max[0], "account_transactions_max_amount_cast": demo_max[1],
        }
    finally:
        con.close()
    for t, col, ref, rcol in IMPLIED_FKS:
        vals = set(tables[ref][rcol])
        orphans = int((~tables[t][col].isin(vals)).sum())
        out["implied_foreign_keys"].append({"from": f"{t}.{col}", "to": f"{ref}.{rcol}", "orphans": orphans,
                                            "rows": len(tables[t]), "declared": False,
                                            "target_unique": bool(tables[ref][rcol].is_unique)})
    num_text = sorted(f"{t}.{c}" for t, d in out["tables"].items() for c, v in d["columns"].items() if v["numeric_stored_as_text"])
    out["summary"] = {
        "n_tables_csv": len(tables), "n_tables_sqlite": len(out["sqlite_tables"]),
        "rows_csv_total": sum(len(df) for df in tables.values()),
        "csv_sqlite_row_counts_equal": all(d["csv_rows"] == d["sqlite_rows"] for d in out["tables"].values()),
        "declared_primary_keys": sum(len(d["declared_pk_columns"]) for d in out["tables"].values()),
        "declared_foreign_keys": sum(d["declared_foreign_keys"] for d in out["tables"].values()),
        "sqlite_indexes": len(out["sqlite_indexes"]),
        "all_columns_declared_text": all((v["declared_type"] or "").upper() == "TEXT"
                                         for d in out["tables"].values() for v in d["columns"].values()),
        "n_columns": sum(d["csv_columns"] for d in out["tables"].values()),
        "numeric_columns_stored_as_text": len(num_text), "numeric_columns_stored_as_text_list": num_text,
        "date_columns_stored_as_text": sum(1 for d in out["tables"].values() for v in d["columns"].values() if v["inferred_kind"] == "date"),
        "null_cells": sum(v["sqlite_null"] or 0 for d in out["tables"].values() for v in d["columns"].values()),
        "blank_cells": sum(v["csv_blank"] for d in out["tables"].values() for v in d["columns"].values()),
        "tables_without_unique_first_column": sorted(t for t, d in out["tables"].items() if not d["first_column_unique"]),
    }
    return out


# =========================================================== 4–5. duplicates and templates
def _dup_stats(values: Sequence[str]) -> dict[str, Any]:
    cnt = Counter(values)
    n, d = len(values), len(cnt)
    multi = [v for v, k in cnt.items() if k > 1]
    return {"records": n, "distinct": d, "duplicate_excess": n - d, "duplicate_excess_pct": pct(n - d, n),
            "values_with_duplicates": len(multi), "records_in_duplicate_groups": sum(cnt[v] for v in multi),
            "max_group_size": max(cnt.values()) if cnt else 0}


def duplicate_analysis(c: V1Corpus) -> dict[str, Any]:
    """Items 4–5 (exact): per key × language distinct counts and duplicate excess."""
    out: dict[str, Any] = {}
    for key in AUDIT_KEYS:
        out[key] = {}
        for lang in ("sql", "python", "all"):
            out[key][lang] = _dup_stats([c.keys[i][key] for i in c.ids(lang)])
    return out


def near_duplicates(c: V1Corpus, threshold: float = NEAR_DUP_THRESHOLD) -> dict[str, Any]:
    """Item 5 (near): MinHash/LSH over distinct ``intent_norm`` and ``code_norm`` strings
    (character 5-grams, 128 permutations, 32 bands; every pair confirmed by exact Jaccard ≥
    ``threshold``). Clusters are connected components (union-find). Returns statistics and a
    per-record cluster id usable as a leakage key."""
    stats: dict[str, Any] = {}
    record_cluster: dict[str, dict[str, str]] = {"intent_norm_nd": {}, "code_norm_nd": {}}
    ks = c.key_strings
    for key, scopes in (("intent_norm", ("sql", "python", "all")), ("code_norm", ("sql", "python"))):
        stats[key] = {}
        for lang in scopes:
            ids = c.ids(lang)
            by_val: dict[str, list[str]] = defaultdict(list)
            for i in ids:
                by_val[ks[i][key]].append(i)
            items = {sha256_text(v)[:16]: v for v in by_val}
            pairs = near_duplicate_pairs(items, threshold=threshold)
            comps = clusters(sorted(items), pairs)
            digest_to_val = {d: v for d, v in items.items()}
            multi = [g for g in comps if len(g) > 1]
            recs_multi = sum(len(by_val[digest_to_val[d]]) for g in multi for d in g)
            stats[key][lang] = {
                "distinct_values": len(items), "pairs_at_threshold": len(pairs),
                "clusters_total": len(comps), "clusters_multi_member": len(multi),
                "values_in_multi_member_clusters": sum(len(g) for g in multi),
                "largest_cluster": max((len(g) for g in comps), default=0),
                "records_in_multi_member_clusters": recs_multi,
                "near_dup_excess_over_exact": len(items) - len(comps),
                "min_jaccard_of_pairs": min((p[2] for p in pairs), default=None),
            }
            if (key == "intent_norm" and lang == "all") or key == "code_norm":
                rk = f"{key}_nd"
                for g in comps:
                    rep = f"{lang}:{g[0]}"
                    for d in g:
                        for i in by_val[digest_to_val[d]]:
                            record_cluster[rk][i] = rep
    stats["parameters"] = {"shingle": "character 5-gram", "num_perm": 128, "bands": 32, "threshold": threshold,
                           "confirmation": "exact shingle Jaccard", "unit": "distinct normalised strings"}
    return {"stats": stats, "record_cluster": record_cluster}


def conflicting_labels(c: V1Corpus) -> dict[str, Any]:
    """Item 5: one input, several targets. For an input key (``prompt_schema``, ``intent_exact``,
    ``intent_norm``) a conflict is a key value that maps to more than one distinct ``code_norm``
    within a language."""
    out: dict[str, Any] = {}
    for key in ("prompt_schema", "intent_exact", "intent_norm"):
        out[key] = {}
        for lang in ("sql", "python", "all"):
            groups: dict[str, set[str]] = defaultdict(set)
            members: dict[str, list[str]] = defaultdict(list)
            for i in c.ids(lang):
                groups[c.keys[i][key]].add(c.keys[i]["code_norm"])
                members[c.keys[i][key]].append(i)
            conf = [k for k, v in groups.items() if len(v) > 1]
            examples = sorted(sorted(members[k])[0] for k in conf)[:5]
            out[key][lang] = {"input_values": len(groups), "conflicting_values": len(conf),
                              "records_in_conflicts": sum(len(members[k]) for k in conf),
                              "max_targets_per_input": max((len(v) for v in groups.values()), default=0),
                              "example_ids": examples}
    return out


# ------------------------------------------------------------------- cross-language mapping
#: Documented SQL ↔ Python template correspondence (same business task). ``sql_where``
#: restricts the SQL template's parameters; ``instance`` lists the parameters that must be
#: equal for two records to ask the *same* business question (``None`` = only template-level,
#: because one side has a parameter, typically a reporting period, the other lacks).
CROSS_LANGUAGE_PAIRS = [
    {"pair": "account_amount_by_type", "sql": "join_accounts", "sql_where": {}, "python": "merge_accounts",
     "instance": ("start", "end"), "relation": "same question; Python output adds branch_region (FIN-04)"},
    {"pair": "txn_total_by_type", "sql": "sum_by_group",
     "sql_where": {"table": {"account_transactions"}, "group": {"transaction_type"}}, "python": "date_filter",
     "instance": ("metric", "start", "end"), "relation": "same question; SQL rounds to 2 dp and orders rows"},
    {"pair": "overdue_balance_by_region", "sql": "loan_delinquency", "sql_where": {}, "python": "loan_delinquency",
     "instance": ("days",), "relation": "same filter and grain; SQL adds a loan count column"},
    {"pair": "regulatory_breaches", "sql": "regulatory_breach", "sql_where": {}, "python": "reg_breach",
     "instance": None, "relation": "same predicate; SQL restricted to a reporting period"},
    {"pair": "top_counterparties_by_notional", "sql": "top_n",
     "sql_where": {"table": {"trades"}, "group": {"counterparty_id"}, "metric": {"notional"}}, "python": "top_n",
     "instance": None, "relation": "same ranking; SQL restricted to a reporting period"},
    {"pair": "gross_margin_by_region", "sql": "margin_by_region", "sql_where": {}, "python": "margin_calc",
     "instance": None, "relation": "same ratio; SQL restricted to a period; Python returns extra columns"},
    {"pair": "retail_total_by_dimension", "sql": "sum_by_group",
     "sql_where": {"table": {"retail_transactions"}, "group": {"region", "product_category", "channel", "payment_method"},
                   "metric": {"net_sales", "gross_sales", "discount_amount"}}, "python": "load_clean_group",
     "instance": None, "relation": "same aggregation; SQL restricted to a period, Python drops missing values first"},
    {"pair": "monthly_net_sales", "sql": "monthly_trend",
     "sql_where": {"table": {"retail_transactions"}, "metric": {"net_sales"}}, "python": "pivot_retail",
     "instance": None, "relation": "related; Python additionally splits by product_category"},
    {"pair": "duplicate_transactions", "sql": "duplicates", "sql_where": {}, "python": "deduplicate",
     "instance": None, "relation": "related; SQL lists duplicate keys, Python removes duplicates on the same key"},
    {"pair": "missing_values", "sql": "null_check", "sql_where": {}, "python": "null_profile",
     "instance": None, "relation": "related; SQL checks one column, Python profiles all columns of a table"},
]


def task_params(rec: Mapping[str, Any]) -> dict[str, Any]:
    """Parameters of a v1 task recovered from its reference (table, group, metric, period, n, days)."""
    import re

    f = facts(rec["code"], rec["language"])
    code = rec["code"]
    metric = next((col for fn, col in f.aggregates if fn in {"SUM", "AVG", "sum", "mean"} and col != "*"), None)
    start, end = f.date_ranges[0] if f.date_ranges else (None, None)
    n = re.search(r"\bLIMIT\s+(\d+)|nlargest\((\d+)", code)
    days = re.search(r"delinquency_days(?:\s+AS\s+REAL\s*\)|\"\])?\s*>\s*(\d+)", code)
    return {"table": f.tables[0] if f.tables else None, "group": f.group_keys[0] if f.group_keys else None,
            "metric": metric, "start": start, "end": end,
            "n": int(next(g for g in n.groups() if g)) if n else None, "days": int(days.group(1)) if days else None}


def cross_language(c: V1Corpus) -> dict[str, Any]:
    """Item 5: SQL and Python records expressing the same business task (documented mapping
    :data:`CROSS_LANGUAGE_PAIRS`). Template-level membership and instance-level equivalence
    (all listed parameters equal) are counted, together with equivalence groups whose members
    fall into different splits (cross-language leakage)."""
    pairs_out = []
    record_signature: dict[str, str] = {}
    for spec in CROSS_LANGUAGE_PAIRS:
        sql_ids, py_ids = [], []
        for i in c.ids("sql"):
            if c.template[i] != spec["sql"]:
                continue
            p = task_params(c.by_id[i])
            if all(p.get(k) in allowed for k, allowed in spec["sql_where"].items()):
                sql_ids.append(i)
        py_ids = [i for i in c.ids("python") if c.template[i] == spec["python"]]
        entry = {"pair": spec["pair"], "sql_template": spec["sql"], "sql_where": {k: sorted(v) for k, v in spec["sql_where"].items()},
                 "python_template": spec["python"], "relation": spec["relation"],
                 "instance_parameters": list(spec["instance"]) if spec["instance"] else None,
                 "sql_records": len(sql_ids), "python_records": len(py_ids)}
        if spec["instance"]:
            groups: dict[tuple, dict[str, list[str]]] = defaultdict(lambda: {"sql": [], "python": []})
            for lang, ids in (("sql", sql_ids), ("python", py_ids)):
                for i in ids:
                    p = task_params(c.by_id[i])
                    sig = (spec["pair"],) + tuple(p[k] for k in spec["instance"])
                    groups[sig][lang].append(i)
            both = {s: g for s, g in groups.items() if g["sql"] and g["python"]}
            for s, g in both.items():
                for i in g["sql"] + g["python"]:
                    record_signature[i] = canonical_json(list(s))
            cross_split = 0
            test_with_train_counterpart = 0
            for g in both.values():
                splits_sql = {c.split_of[i] for i in g["sql"]}
                splits_py = {c.split_of[i] for i in g["python"]}
                if len(splits_sql | splits_py) > 1:
                    cross_split += 1
                test_with_train_counterpart += sum(1 for i in g["sql"] if c.split_of[i] == "test" and "train" in splits_py)
                test_with_train_counterpart += sum(1 for i in g["python"] if c.split_of[i] == "test" and "train" in splits_sql)
            entry.update({"distinct_business_questions": len(groups), "questions_in_both_languages": len(both),
                          "records_with_cross_language_equivalent": sum(len(g["sql"]) + len(g["python"]) for g in both.values()),
                          "sql_records_with_equivalent": sum(len(g["sql"]) for g in both.values()),
                          "python_records_with_equivalent": sum(len(g["python"]) for g in both.values()),
                          "equivalence_groups_spanning_splits": cross_split,
                          "test_records_with_other_language_equivalent_in_train": test_with_train_counterpart})
        pairs_out.append(entry)
    totals = {
        "template_level_sql_records": sum(p["sql_records"] for p in pairs_out),
        "template_level_python_records": sum(p["python_records"] for p in pairs_out),
        "instance_level_records": sum(p.get("records_with_cross_language_equivalent", 0) for p in pairs_out),
        "instance_level_sql_records": sum(p.get("sql_records_with_equivalent", 0) for p in pairs_out),
        "instance_level_python_records": sum(p.get("python_records_with_equivalent", 0) for p in pairs_out),
        "instance_level_test_records_with_train_counterpart":
            sum(p.get("test_records_with_other_language_equivalent_in_train", 0) for p in pairs_out),
        "identical_intent_across_languages": len({c.keys[i]["intent_norm"] for i in c.ids("sql")}
                                                 & {c.keys[i]["intent_norm"] for i in c.ids("python")}),
    }
    return {"pairs": pairs_out, "totals": totals, "record_signature": record_signature}


# ====================================================================== 6. split leakage
def split_leakage(c: V1Corpus, extra_keys: Mapping[str, Mapping[str, str]]) -> list[dict[str, Any]]:
    """Item 6: for every key, split pair (A, B) and language, the number of A records whose key
    value also occurs in B (same language; code keys are language-prefixed so ``all`` never
    matches across languages). ``extra_keys`` adds per-record keys such as near-duplicate
    cluster ids. ``xlang_equivalent`` is matched against the *other* language in B."""
    rows: list[dict[str, Any]] = []
    key_of = {k: {i: c.keys[i][k] for i in c.by_id} for k in AUDIT_KEYS}
    for name, m in extra_keys.items():
        key_of[name] = dict(m)
    for key, mapping in key_of.items():
        for a, b in SPLIT_PAIRS:
            for lang in ("sql", "python", "all"):
                ids_a = [i for i in c.ids(lang, a) if i in mapping]
                n_a = len(c.ids(lang, a))
                if key == "xlang_equivalent":
                    other = {"sql": "python", "python": "sql"}
                    vals_b = defaultdict(set)
                    for i in c.ids(None, b):
                        if i in mapping:
                            vals_b[c.by_id[i]["language"]].add(mapping[i])
                    over = sum(1 for i in ids_a if mapping[i] in vals_b[other[c.by_id[i]["language"]]])
                    shared = len({mapping[i] for i in ids_a if mapping[i] in vals_b[other[c.by_id[i]["language"]]]})
                else:
                    vals_b = {mapping[i] for i in c.ids(lang, b) if i in mapping}
                    over = sum(1 for i in ids_a if mapping[i] in vals_b)
                    shared = len({mapping[i] for i in ids_a} & vals_b)
                rows.append({"key": key, "split_pair": f"{a}∩{b}", "split_a": a, "split_b": b, "language": lang,
                             "n_a": n_a, "overlapping": over, "overlap_pct": pct(over, n_a),
                             "distinct_a": len({mapping[i] for i in ids_a}), "distinct_shared": shared})
    return rows


# ============================================================ 7. schemas and families
def schema_coverage(c: V1Corpus, tables: Mapping[str, pd.DataFrame]) -> dict[str, Any]:
    """Item 7: schema/task-family coverage, unused fixture tables, empty column lists and a
    static schema-validity check (columns/tables used by the code but not declared)."""
    out: dict[str, Any] = {}
    for lang in ("sql", "python", "all"):
        ids = c.ids(lang)
        out[lang] = {
            "schema_id": dict(sorted(Counter(c.by_id[i]["schema_id"] for i in ids).items())),
            "distinct_schema_id": len({c.by_id[i]["schema_id"] for i in ids}),
            "distinct_schema_context": len({c.keys[i]["schema_context"] for i in ids}),
            "generator_families": len({c.family[i] for i in ids}),
            "task_types": len({c.by_id[i]["task_type"] for i in ids}),
        }
    used_by_code: Counter = Counter()
    declared_tables: Counter = Counter()
    empty_cols: list[str] = []
    undeclared_tables: list[str] = []
    undeclared_cols: dict[str, list[str]] = {}
    not_in_fixture_cols: dict[str, list[str]] = {}
    for r in c.records:
        f = facts(r["code"], r["language"])
        used_by_code.update(set(f.tables))
        sch = r.get("schema_context") or {}
        decl = {t["name"]: list(t.get("columns") or []) for t in sch.get("tables", [])}
        declared_tables.update(set(decl))
        if any(len(v) == 0 for v in decl.values()):
            empty_cols.append(r["id"])
        missing_t = sorted(set(f.tables) - set(decl))
        if missing_t:
            undeclared_tables.append(r["id"])
        declared_cols = {col for cols in decl.values() for col in cols}
        fixture_cols = {col for t in f.tables if t in tables for col in tables[t].columns}
        used = (set(f.referenced_columns) | set(f.group_keys)) - set(f.created_columns) - set(f.tables)
        if any(decl.values()):
            miss = sorted(used - declared_cols)
            if miss:
                undeclared_cols[r["id"]] = miss
        nf = sorted(used - fixture_cols)
        if nf:
            not_in_fixture_cols[r["id"]] = nf
    empty_detail = Counter((c.by_id[i]["language"], c.by_id[i]["schema_id"], c.template[i], c.by_id[i]["task_type"]) for i in empty_cols)
    out["fixture_tables"] = sorted(tables)
    out["tables_read_by_references"] = dict(sorted(used_by_code.items()))
    out["tables_declared_in_schema_context"] = dict(sorted(declared_tables.items()))
    out["unused_fixture_tables"] = sorted(set(tables) - set(used_by_code))
    out["fixture_tables_never_declared"] = sorted(set(tables) - set(declared_tables))
    out["records_with_empty_column_list"] = len(empty_cols)
    out["empty_column_list_breakdown"] = [{"language": a, "schema_id": b, "template": t, "task_type": d, "records": n}
                                          for (a, b, t, d), n in sorted(empty_detail.items())]
    out["empty_column_list_by_split"] = dict(sorted(Counter(c.split_of[i] for i in empty_cols).items()))
    out["records_reading_undeclared_tables"] = len(undeclared_tables)
    out["records_using_undeclared_columns"] = len(undeclared_cols)
    out["undeclared_column_examples"] = dict(sorted(undeclared_cols.items())[:5])
    out["records_using_columns_absent_from_fixture"] = len(not_in_fixture_cols)
    out["absent_column_examples"] = dict(sorted(not_in_fixture_cols.items())[:5])
    out["empty_column_list_ids"] = sorted(empty_cols)
    return out


# ======================================================================= 8. parsing
def parse_references(c: V1Corpus, db: Path) -> dict[str, dict[str, Any]]:
    """Item 8: per distinct reference – SQL: ``sqlparse`` statement count/type and ``EXPLAIN``
    against the fixture; Python: ``ast.parse`` and the sandbox's static policy."""
    import sqlparse

    out: dict[str, dict[str, Any]] = {}
    for r in c.records:
        code, lang = r["code"], r["language"]
        key = f"{lang}\x1f{code}"
        if key in out:
            continue
        if lang == "sql":
            stmts = [s for s in sqlparse.parse(code) if s.token_first(skip_cm=True) is not None]
            ok_e, err = explain_ok(code, db)
            out[key] = {"parse_ok": len(stmts) == 1 and stmts[0].get_type() == "SELECT",
                        "n_statements": len(stmts), "statement_type": stmts[0].get_type() if stmts else None,
                        "explain_ok": ok_e, "parse_error": err}
        else:
            try:
                ast.parse(code)
                p_ok, perr = True, None
            except SyntaxError as exc:
                p_ok, perr = False, f"SyntaxError: {exc.msg}"
            pol = check_policy(code)
            out[key] = {"parse_ok": p_ok, "n_statements": None, "statement_type": None,
                        "explain_ok": None, "policy_ok": not pol, "policy_violations": pol, "parse_error": perr}
    return out


# ===================================================================== 9. execution
def _all_zero(res: Mapping[str, Any] | None) -> bool:
    """True when a result has ≥1 numeric cell and every numeric (non-boolean) cell equals 0."""
    if not res or not res.get("rows"):
        return False
    nums = [v for row in res["rows"] for v in row if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return bool(nums) and all(v == 0 for v in nums)


def _copy_fixture(root: Path, dst: Path, dedup_txn: bool = False) -> Path:
    """Copy ``data/raw/csv`` and the SQLite DB under ``dst`` (v1 relative paths preserved).

    With ``dedup_txn`` the copies drop every ``account_transactions`` row whose ``txn_id``
    already occurred (FIN-03 differential fixture). The shipped files are never modified."""
    csv_dst = dst / "data/raw/csv"
    csv_dst.mkdir(parents=True, exist_ok=True)
    for p in sorted((root / "data/raw/csv").glob("*.csv")):
        if dedup_txn and p.stem == "account_transactions":
            lines = p.read_text(encoding="utf-8").splitlines(keepends=True)
            seen: set[str] = set()
            kept = [lines[0]]
            for line in lines[1:]:
                tid = line.split(",", 1)[0]
                if tid not in seen:
                    seen.add(tid)
                    kept.append(line)
            (csv_dst / p.name).write_text("".join(kept), encoding="utf-8")
        else:
            shutil.copyfile(p, csv_dst / p.name)
    db = dst / "data/raw/finance_fixture.db"
    shutil.copyfile(root / "data/raw/finance_fixture.db", db)
    if dedup_txn:
        con = sqlite3.connect(db)
        try:
            con.execute("DELETE FROM account_transactions WHERE rowid NOT IN "
                        "(SELECT MIN(rowid) FROM account_transactions GROUP BY txn_id)")
            con.commit()
        finally:
            con.close()
    return db


def execute_references(c: V1Corpus, *, py_timeout: float = 60.0, sql_timeout: float = 10.0,
                       workdir: str | None = None) -> dict[str, Any]:
    """Item 9 (+ FIN-03 differential): execute every distinct reference once, in isolation.

    SQL: ``run_sql`` against a read-only copy of ``finance_fixture.db``. Python:
    ``PythonSandbox`` in ``v1_files`` mode whose fixture directory is a temporary copy of
    ``data/raw/csv`` at ``<tmp>/data/raw/csv``. Results are keyed by ``language + code`` and
    mapped back to every record. References that read ``account_transactions`` are re-run on a
    copy without the 10 duplicated ``txn_id`` rows; the result is *changed* when
    ``compare_results`` (DESIGN.md §5.4, row order ignored) reports a difference."""
    distinct: dict[str, tuple[str, str]] = {}
    for r in c.records:
        distinct.setdefault(f"{r['language']}\x1f{r['code']}", (r["language"], r["code"]))
    results: dict[str, dict[str, Any]] = {}
    dedup_results: dict[str, dict[str, Any]] = {}
    t_start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="fcs_audit_fx_", dir=workdir) as tmp, \
            tempfile.TemporaryDirectory(prefix="fcs_audit_dedup_", dir=workdir) as tmp2:
        fx, fx2 = Path(tmp), Path(tmp2)
        db = _copy_fixture(c.root, fx)
        db2 = _copy_fixture(c.root, fx2, dedup_txn=True)
        sb = PythonSandbox()
        sb.start()
        try:
            for key in sorted(distinct):
                lang, code = distinct[key]
                if lang == "sql":
                    run = run_sql(code, db, timeout_s=sql_timeout)
                else:
                    run = sb.run(code, mode="v1_files", fixture_dir=fx, timeout_s=py_timeout)
                res = run.result if run.ok else None
                results[key] = {
                    "exec_ok": bool(run.ok), "error_type": run.error_type, "error": (run.error or "")[:300] or None,
                    "n_rows": len(res["rows"]) if res else None, "n_cols": len(res["columns"]) if res else None,
                    "columns": res["columns"] if res else None,
                    "empty": bool(res is not None and len(res["rows"]) == 0), "all_zero": _all_zero(res),
                    "truncated": bool(res and res.get("truncated")), "elapsed_s": round(float(run.elapsed_s), 4),
                    "result_sha256": sha256_text(canonical_json(res))[:16] if res else None, "_result": res,
                }
                if "account_transactions" in facts(code, lang).tables:
                    run2 = run_sql(code, db2, timeout_s=sql_timeout) if lang == "sql" else \
                        sb.run(code, mode="v1_files", fixture_dir=fx2, timeout_s=py_timeout)
                    same, reason = compare_results(run2.result if run2.ok else None, res)
                    dedup_results[key] = {"changed": not same, "reason": reason, "_result": run2.result if run2.ok else None}
            pandas_version = sb.pandas_version
            restarts = sb.restarts
        finally:
            sb.close()
    return {"results": results, "dedup": dedup_results, "wall_s": round(time.monotonic() - t_start, 2),
            "worker_pandas": pandas_version, "worker_restarts": restarts}


def _rows_by_first(res: Mapping[str, Any] | None) -> dict[str, list[Any]]:
    return {str(r[0]): r[1:] for r in (res or {}).get("rows", [])}


def worked_examples(c: V1Corpus, ex: Mapping[str, Any], db: Path) -> dict[str, Any]:
    """Two worked examples cited by the report: gross vs net margin for ``sql_00019`` (FIN-02)
    and the effect of the duplicated transaction rows on ``sql_00001`` (FIN-03)."""
    out: dict[str, Any] = {}
    r19 = c.by_id.get("sql_00019")
    if r19:
        gross = run_sql(r19["code"], db)
        net_code = r19["code"].replace("gross_sales", "net_sales").replace("gross_margin_ratio", "net_margin_ratio")
        net = run_sql(net_code, db)
        g, n = _rows_by_first(gross.result), _rows_by_first(net.result)
        out["sql_00019_margin_basis"] = {
            "intent": r19["intent"], "net_basis_code": net_code,
            "regions": {reg: {"gross_basis_pct": round(100 * g[reg][0], 2), "net_basis_pct": round(100 * n[reg][0], 2),
                              "difference_pp": round(100 * (n[reg][0] - g[reg][0]), 2)} for reg in sorted(g)},
            "regions_changed": sum(1 for reg in g if reg in n and round(g[reg][0], 4) != round(n[reg][0], 4)),
        }
    r1 = c.by_id.get("sql_00001")
    if r1:
        key = f"sql\x1f{r1['code']}"
        before = _rows_by_first(ex["results"][key]["_result"])
        after = _rows_by_first(ex["dedup"][key]["_result"])
        out["sql_00001_duplicate_txn_effect"] = {
            "intent": r1["intent"],
            "account_types": {k: {"shipped": before[k][0], "deduplicated": after.get(k, [None])[0],
                                  "difference": round(before[k][0] - (after.get(k, [0])[0] or 0), 2)} for k in sorted(before)},
            "account_types_changed": sum(1 for k in before if before[k][0] != after.get(k, [None])[0]),
        }
    return out


# =================================================================== 10. financial rules
def financial_findings(c: V1Corpus, tables: Mapping[str, pd.DataFrame], ex: Mapping[str, Any] | None) -> dict[str, Any]:
    """Item 10: evaluate every data rule on the fixture and every record rule on every record."""
    data_rules = {}
    for rid, title, fn in FR.DATA_RULES:
        res = fn(tables)
        data_rules[rid] = {"title": title, "affected_rows": res["affected"], "total_rows": res["total"],
                           "affected_pct": pct(res["affected"], res["total"]), "detail": res["detail"],
                           "definition": FR.RULES[f"{rid}:data"]["definition"]}
    record_rules: dict[str, Any] = {}
    hits_by_record: dict[str, list[str]] = defaultdict(list)
    for rid, title, fn in FR.RECORD_RULES:
        hit_ids, detail = [], Counter()
        for r in c.records:
            d = fn(r, facts(r["code"], r["language"]))
            if d:
                hit_ids.append(r["id"])
                hits_by_record[r["id"]].append(rid)
                for part in str(d).split(","):
                    detail[part] += 1
        record_rules[rid] = _record_rule_summary(c, title, hit_ids, FR.RULES[f"{rid}:record"]["definition"])
        record_rules[rid]["detail_counts"] = dict(sorted(detail.items()))
        if rid == "FIN-10a":
            record_rules[rid]["by_column_test"] = dict(sorted(Counter(
                part for i in hit_ids if c.split_of[i] == "test"
                for part in FR.fin10a_non_additive_sum(c.by_id[i], facts(c.by_id[i]["code"], "sql")).split(",")).items()))
    # FIN-01 variants reported for comparability with the earlier Phase-1A count
    retail = set(record_rules["FIN-01a"]["ids"])
    no_pivot = [i for i in retail if not (c.by_id[i]["language"] == "python" and "pivot_table" in c.by_id[i]["code"])]
    record_rules["FIN-01a"]["variant_without_pivot_table"] = len(no_pivot)
    # FIN-11 coverage statistics
    lit = [i for i in c.by_id if facts(c.by_id[i]["code"], c.by_id[i]["language"]).date_literals]
    ranged = [i for i in c.by_id if facts(c.by_id[i]["code"], c.by_id[i]["language"]).date_ranges]
    tails = []
    for i in ranged:
        f = facts(c.by_id[i]["code"], c.by_id[i]["language"])
        start, end = f.date_ranges[0]
        tab = f.tables[0]
        date_col = FR.FACT_DATES.get(tab)
        if date_col and end[8:10] == "28":
            tails.append(FR.period_tail_rows(tables[tab], date_col, end))
    record_rules["FIN-11b"]["coverage"] = {
        "records_with_date_literals": len(lit), "records_with_date_range": len(ranged),
        "share_of_date_literals_in_2024_pct": pct(sum(1 for i in lit for d in facts(c.by_id[i]["code"], c.by_id[i]["language"]).date_literals if d.startswith("2024")),
                                                  sum(len(facts(c.by_id[i]["code"], c.by_id[i]["language"]).date_literals) for i in lit)),
        "range_end_day_distribution": dict(sorted(Counter(facts(c.by_id[i]["code"], c.by_id[i]["language"]).date_ranges[0][1][8:10] for i in ranged).items())),
        "records_excluding_month_tail_rows": sum(1 for t in tails if t > 0),
        "month_tail_rows_excluded_mean": round(statistics.mean(tails), 2) if tails else 0,
    }
    # FIN-03 (exec): differential execution on the deduplicated fixture
    if ex is not None:
        changed_keys = {k for k, v in ex["dedup"].items() if v["changed"]}
        hit = [r["id"] for r in c.records if f"{r['language']}\x1f{r['code']}" in changed_keys]
        tested = [r["id"] for r in c.records if f"{r['language']}\x1f{r['code']}" in ex["dedup"]]
        exec_rule = _record_rule_summary(c, "Result changes when duplicate txn_id rows are removed", hit,
                                         FR.RULES["FIN-03:exec"]["definition"])
        exec_rule["records_reading_account_transactions"] = len(tested)
        exec_rule["distinct_references_tested"] = len(ex["dedup"])
        exec_rule["distinct_references_changed"] = len(changed_keys)
        exec_rule["by_template"] = dict(sorted(Counter(f"{c.by_id[i]['language']}:{c.template[i]}" for i in hit).items()))
        # templates whose output legitimately depends on the duplicate rows: duplicate detection,
        # and row-level outputs that return the whole table (the change is the 10 extra rows)
        expected = {"sql:duplicates", "python:clip_outliers", "python:standardize_columns"}
        agg_hit = [i for i in hit if f"{c.by_id[i]['language']}:{c.template[i]}" not in expected]
        exec_rule["aggregate_results_changed"] = _split_lang_counts(c, agg_hit)
        exec_rule["aggregate_results_changed_definition"] = (
            "affected records excluding the duplicate-detection template (sql:duplicates) and row-level outputs "
            "that return the whole table (python:clip_outliers, python:standardize_columns)")
        exec_rule["unchanged_by_template"] = dict(sorted(Counter(f"{c.by_id[i]['language']}:{c.template[i]}"
                                                                 for i in set(tested) - set(hit)).items()))
        record_rules["FIN-03"] = exec_rule
    sem = sorted(i for i, rules in hits_by_record.items() if set(rules) & set(SEMANTIC_ERROR_RULES))
    return {
        "data_rules": data_rules, "record_rules": record_rules,
        "currency_mix": FR.currency_mix(tables),
        "records_with_any_semantic_error_rule": _split_lang_counts(c, sem),
        "semantic_error_rules": list(SEMANTIC_ERROR_RULES),
        "hits_by_record": {i: sorted(v) for i, v in sorted(hits_by_record.items())},
        "note": "Rules overlap; per-rule counts must not be summed.",
    }


def _split_lang_counts(c: V1Corpus, ids: Iterable[str]) -> dict[str, int]:
    ids = list(ids)
    out = {"total": len(ids)}
    for lang in LANGS:
        out[lang] = sum(1 for i in ids if c.by_id[i]["language"] == lang)
    for s in SPLITS:
        out[s] = sum(1 for i in ids if c.split_of[i] == s)
    return out


def _record_rule_summary(c: V1Corpus, title: str, ids: list[str], definition: str) -> dict[str, Any]:
    out = {"title": title, "definition": definition, "ids": sorted(ids)}
    out.update({f"affected_{k}" if k != "total" else "affected_records": v for k, v in _split_lang_counts(c, ids).items()})
    out["by_template"] = dict(sorted(Counter(f"{c.by_id[i]['language']}:{c.template[i]}" for i in ids).items()))
    return out


# ================================================================ 11. distributions
def distributions(c: V1Corpus) -> dict[str, Any]:
    """Item 11: task type, difficulty and generator family by language and split."""
    out: dict[str, Any] = {}
    for field in ("task_type", "difficulty"):
        out[field] = {}
        for lang in ("sql", "python", "all"):
            out[field][lang] = {}
            for s in (None,) + SPLITS:
                ids = c.ids(lang, s)
                out[field][lang][s or "all"] = dict(sorted(Counter(c.by_id[i][field] for i in ids).items()))
    out["generator_family"] = {s or "all": dict(sorted(Counter(c.family[i] for i in c.ids(None, s)).items()))
                               for s in (None,) + SPLITS}
    out["lengths"] = {}
    for lang in ("sql", "python"):
        ids = c.ids(lang)
        il = [len(c.by_id[i]["intent"]) for i in ids]
        cl = [len(c.by_id[i]["code"]) for i in ids]
        out["lengths"][lang] = {"intent_chars": _describe(il), "code_chars": _describe(cl),
                                "intent_words": _describe([len(c.by_id[i]["intent"].split()) for i in ids]),
                                "code_lines": _describe([c.by_id[i]["code"].count("\n") + 1 for i in ids])}
    return out


def _describe(vals: Sequence[float], dp: int = 2) -> dict[str, float]:
    s = sorted(vals)
    return {"n": len(s), "min": s[0], "median": statistics.median(s), "mean": round(statistics.mean(s), dp),
            "p95": s[min(len(s) - 1, int(0.95 * len(s)))], "max": s[-1]}


# ============================================================ 12. before / after quality
def before_after(c: V1Corpus, dup: Mapping[str, Any], nd: Mapping[str, Any], ex: Mapping[str, Any] | None,
                 fin: Mapping[str, Any]) -> dict[str, Any]:
    """Item 12: records before vs after successive de-duplication, the DESIGN.md §8 grouping
    capacity, and what a leakage-free test set could contain given the shipped split."""
    from fincode_synth.common.minhash import UnionFind

    stages = []

    def stage(name: str, definition: str, values: Mapping[str, int]) -> None:
        stages.append({"stage": name, "definition": definition, **values})

    stage("shipped", "records in fincode_all.jsonl", {lang: len(c.ids(lang)) for lang in ("sql", "python", "all")})
    for key, desc in (("content_without_id", "unique records after dropping the id"),
                      ("prompt_schema", "unique model inputs (intent + schema context)"),
                      ("code_exact", "unique reference strings"), ("code_norm", "unique normalised references"),
                      ("intent_exact", "unique raw intents"), ("intent_norm", "unique normalised intents"),
                      ("code_shape", "unique references with numbers and dates masked"),
                      ("intent_template", "unique intents with values masked"),
                      ("code_struct", "unique operation skeletons"),
                      ("generator_family", "generator templates (seed-42 replay)")):
        stage(f"distinct_{key}", desc, {lang: dup[key][lang]["distinct"] for lang in ("sql", "python", "all")})
    stage("near_dup_clusters_code_norm", f"code_norm clusters at Jaccard ≥ {NEAR_DUP_THRESHOLD}",
          {"sql": nd["stats"]["code_norm"]["sql"]["clusters_total"], "python": nd["stats"]["code_norm"]["python"]["clusters_total"],
           "all": nd["stats"]["code_norm"]["sql"]["clusters_total"] + nd["stats"]["code_norm"]["python"]["clusters_total"]})
    # DESIGN.md §8 grouping: union-find over records sharing code_norm or prompt_schema
    groups = {}
    for lang in ("sql", "python"):
        uf = UnionFind()
        first: dict[tuple[str, str], str] = {}
        for i in c.ids(lang):
            uf.add(i)
            for k in ("code_norm", "prompt_schema"):
                v = (k, c.keys[i][k])
                if v in first:
                    uf.union(first[v], i)
                else:
                    first[v] = i
        groups[lang] = len(uf.groups())
    stage("leakage_groups_code_norm_or_prompt_schema", "union-find groups merging records that share code_norm or prompt_schema (DESIGN.md §8)",
          {"sql": groups["sql"], "python": groups["python"], "all": groups["sql"] + groups["python"]})
    if ex is not None:
        good = set()
        for r in c.records:
            e = ex["results"][f"{r['language']}\x1f{r['code']}"]
            if e["exec_ok"] and not e["empty"] and not e["all_zero"]:
                good.add(r["id"])
        vals = {lang: len({c.keys[i]["content_without_id"] for i in good if c.by_id[i]["language"] == lang}) for lang in LANGS}
        vals["all"] = vals["sql"] + vals["python"]
        stage("distinct_executable_non_degenerate", "distinct content_without_id whose reference executes with a non-empty, not all-zero result", vals)
        hits = fin["hits_by_record"]
        clean = {i for i in good if not set(hits.get(i, [])) & set(SEMANTIC_ERROR_RULES)}
        vals = {lang: len({c.keys[i]["content_without_id"] for i in clean if c.by_id[i]["language"] == lang}) for lang in LANGS}
        vals["all"] = vals["sql"] + vals["python"]
        stage("distinct_executable_non_degenerate_no_semantic_error",
              "… and not flagged by any reference-level semantic-error rule (" + ", ".join(SEMANTIC_ERROR_RULES) + ")", vals)
    # what a leakage-free test set could contain under the shipped split
    unseen: dict[str, Any] = {}
    for lang in ("sql", "python", "all"):
        test, train = c.ids(lang, "test"), c.ids(lang, "train")
        row = {"test_records": len(test)}
        for key in ("code_exact", "code_norm", "prompt_schema", "code_shape", "intent_template", "generator_family"):
            seen = {c.keys[i][key] for i in train}
            row[f"unseen_{key}"] = sum(1 for i in test if c.keys[i][key] not in seen)
        seen_cn = {c.keys[i]["code_norm"] for i in train}
        seen_ps = {c.keys[i]["prompt_schema"] for i in train}
        keep = [i for i in test if c.keys[i]["code_norm"] not in seen_cn and c.keys[i]["prompt_schema"] not in seen_ps]
        row["unseen_code_norm_and_prompt_schema"] = len(keep)
        row["unseen_code_norm_and_prompt_schema_distinct"] = len({c.keys[i]["content_without_id"] for i in keep})
        unseen[lang] = row
    return {"stages": stages, "shipped_split_unseen_in_train": unseen,
            "template_holdout_capacity": {"sql_families": dup["generator_family"]["sql"]["distinct"],
                                          "python_families": dup["generator_family"]["python"]["distinct"],
                                          "note": "a template-held-out test set can draw on at most these many families per language"}}


# ============================================================ saved evaluation evidence
def evaluation_evidence(c: V1Corpus) -> dict[str, Any]:
    """The saved retrieval-baseline evaluation (``outputs/evaluation_report.json``) and its
    exact-match rate stratified by whether the test reference already occurs in train."""
    from fincode_synth.evaluation.metrics import exact_match

    root = c.root
    rep_p, pred_p = root / "outputs/evaluation_report.json", root / "outputs/retrieval_predictions.jsonl"
    if not rep_p.exists():
        return {"available": False}
    rep = read_json(rep_p)
    out: dict[str, Any] = {"available": True,
                           "saved": {"n_gold": rep.get("n_gold"), "overall": rep.get("overall"),
                                     "by_language": rep.get("by_language")},
                           "saved_em_pct": {lang: round(100 * v["exact_match"], 2) for lang, v in sorted(rep.get("by_language", {}).items())}}
    if pred_p.exists():
        preds = {json.loads(x)["id"]: json.loads(x)["prediction"] for x in pred_p.read_text(encoding="utf-8").splitlines() if x.strip()}
        train_codes = {c.keys[i]["code_exact"] for i in c.ids(None, "train")}
        strata: dict[str, Any] = {}
        for lang in ("sql", "python", "all"):
            for leaked in (True, False):
                ids = [i for i in c.ids(lang, "test") if (c.keys[i]["code_exact"] in train_codes) == leaked]
                em = [exact_match(preds.get(i, ""), c.by_id[i]["code"]) for i in ids]
                strata[f"{lang}|{'reference_in_train' if leaked else 'reference_unseen'}"] = {
                    "n": len(ids), "exact_match_pct": pct(sum(em), len(em))}
            ids = c.ids(lang, "test")
            em = [exact_match(preds.get(i, ""), c.by_id[i]["code"]) for i in ids]
            strata[f"{lang}|all_test"] = {"n": len(ids), "exact_match_pct": pct(sum(em), len(em))}
        out["recomputed_exact_match_by_leakage"] = strata
    return out


# ========================================================================= orchestration
def run_audit(root: str | Path = ".", *, execute: bool = True, regenerate_check: bool = True,
              py_timeout: float = 60.0) -> dict[str, Any]:
    """Run the whole audit and return the machine-readable result (no files written)."""
    root = Path(root).resolve()
    t0 = time.monotonic()
    c = load_corpus(root)
    tables = read_fixture(root)
    res: dict[str, Any] = {"environment": environment(42, root), "scope": {
        "dataset": "FinCodeSynth Synthetic Dataset v1", "root": ".",
        "inputs": ["data/processed/fincode_{sql,python,all}.jsonl", "data/splits/{train,validation,test}.jsonl",
                   "data/processed/dataset_metadata.json", "data/raw/csv/*.csv", "data/raw/finance_fixture.db",
                   "CHECKSUMS.txt", "outputs/evaluation_report.json", "outputs/retrieval_predictions.jsonl"]}}
    timing: dict[str, float] = {}

    def tick(name: str, t: float) -> None:
        timing[name] = round(time.monotonic() - t, 2)

    t = time.monotonic()
    res["lineage"] = c.lineage.summary()
    res["regeneration"] = regenerate(root) if regenerate_check else None
    res["integrity"] = check_integrity(c)
    tick("integrity_lineage", t)
    t = time.monotonic()
    res["fixture_profile"] = profile_fixture(root, tables)
    tick("fixture_profile", t)
    t = time.monotonic()
    dup = duplicate_analysis(c)
    res["duplicates"] = dup
    nd = near_duplicates(c)
    res["near_duplicates"] = nd["stats"]
    res["conflicting_labels"] = conflicting_labels(c)
    xl = cross_language(c)
    res["cross_language"] = {"pairs": xl["pairs"], "totals": xl["totals"]}
    tick("keys_duplicates", t)
    t = time.monotonic()
    extra = {"intent_norm_nd": nd["record_cluster"]["intent_norm_nd"], "code_norm_nd": nd["record_cluster"]["code_norm_nd"],
             "xlang_equivalent": xl["record_signature"]}
    leak_rows = split_leakage(c, extra)
    res["split_leakage"] = leak_rows
    tick("split_leakage", t)
    res["schema_coverage"] = schema_coverage(c, tables)
    t = time.monotonic()
    db = root / "data/raw/finance_fixture.db"
    parsed = parse_references(c, db)
    tick("parse", t)
    ex = None
    if execute:
        t = time.monotonic()
        ex = execute_references(c, py_timeout=py_timeout)
        tick("execute", t)
    res["parse_exec"], per_record = _parse_exec_summary(c, parsed, ex)
    res["worked_examples"] = worked_examples(c, ex, db) if ex else {}
    t = time.monotonic()
    fin = financial_findings(c, tables, ex)
    res["financial"] = {k: v for k, v in fin.items() if k != "hits_by_record"}
    tick("financial", t)
    res["distributions"] = distributions(c)
    res["before_after"] = before_after(c, dup, nd, ex, fin)
    res["evaluation_evidence"] = evaluation_evidence(c)
    res["rule_definitions"] = FR.RULES
    res["key_definitions"] = KEY_DEFINITIONS
    res["earlier_phase1a"] = EARLIER_PHASE1A
    res["comparison_with_earlier"] = compare_with_earlier(res)
    timing["total"] = round(time.monotonic() - t0, 2)
    res["timing"] = timing
    res["_per_record"] = per_record
    res["_hits_by_record"] = fin["hits_by_record"]
    res["_corpus"] = c
    return res


KEY_DEFINITIONS = {
    "record_id": "the record identifier (id in v1)",
    "content_without_id": "canonical JSON (sorted keys, compact) of the record minus its id",
    "code_exact": "the reference code string, byte for byte",
    "code_norm": "SQL: sqlparse.format(keyword_case=upper, strip_comments) + whitespace collapsed + trailing ';' removed; "
                 "Python: ast.dump(ast.parse(code))",
    "code_shape": "code_exact with ISO dates -> <DATE>, then numbers -> <NUM>, whitespace collapsed",
    "code_skeleton": "code_shape with string literals also masked (<STR>)",
    "code_struct": "operation skeleton: SQL keywords/operators/functions kept, identifiers -> <ID>, literals masked; "
                   "Python AST with variable names and constants masked (attribute/method names kept)",
    "intent_exact": "the natural-language request string",
    "intent_norm": "NFKC, lower-cased (NL only), punctuation stripped, whitespace collapsed",
    "intent_template": "intent_norm with quoted values, dates, quarters, month names and numbers masked",
    "prompt_schema": "intent_exact + newline + canonical JSON of schema_context (what a model sees)",
    "schema_context": "canonical JSON of schema_context",
    "schema_id": "declared schema identifier",
    "generator_family": "<language>:<template> recovered by replaying the seed-42 generator (v1_lineage)",
    "intent_norm_nd": f"near-duplicate cluster of intent_norm (MinHash/LSH, exact Jaccard ≥ {NEAR_DUP_THRESHOLD}, all languages)",
    "code_norm_nd": f"near-duplicate cluster of code_norm (MinHash/LSH, exact Jaccard ≥ {NEAR_DUP_THRESHOLD}, per language)",
    "xlang_equivalent": "instance-level cross-language business question (documented SQL↔Python mapping); "
                        "overlap counted against the other language",
}


def _parse_exec_summary(c: V1Corpus, parsed: Mapping[str, Any], ex: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    per_record = []
    for r in c.records:
        key = f"{r['language']}\x1f{r['code']}"
        p = parsed[key]
        e = (ex or {}).get("results", {}).get(key, {}) if ex else {}
        per_record.append({
            "id": r["id"], "language": r["language"], "template": c.template[r["id"]], "split": c.split_of[r["id"]],
            "parse_ok": p["parse_ok"], "explain_ok": p.get("explain_ok") if r["language"] == "sql" else p.get("policy_ok"),
            "exec_ok": e.get("exec_ok"), "error_type": e.get("error_type") or (p.get("parse_error") and "ParseError"),
            "n_rows": e.get("n_rows"), "n_cols": e.get("n_cols"), "empty": e.get("empty"), "all_zero": e.get("all_zero"),
            "elapsed_s": e.get("elapsed_s"), "result_sha256": e.get("result_sha256"),
        })
    summ: dict[str, Any] = {"definitions": {
        "parse_ok": "SQL: sqlparse finds exactly one SELECT statement; Python: ast.parse succeeds",
        "explain_ok": "SQL: EXPLAIN compiles against finance_fixture.db (read-only); Python column holds the sandbox static-policy result",
        "exec_ok": "executes in the sandbox without error, timeout or truncation",
        "empty": "exec_ok and the result has zero rows",
        "all_zero": "exec_ok, ≥1 numeric cell, and every numeric (non-boolean) cell equals 0",
        "unit": "every DISTINCT reference (language + code) is executed once; outcomes are mapped back to all records",
    }}
    for lang in ("sql", "python", "all"):
        rows = [x for x in per_record if lang == "all" or x["language"] == lang]
        keys = {f"{c.by_id[x['id']]['language']}\x1f{c.by_id[x['id']]['code']}" for x in rows}
        d: dict[str, Any] = {"records": len(rows), "distinct_references": len(keys),
                             "parse_ok_records": sum(1 for x in rows if x["parse_ok"]),
                             "explain_or_policy_ok_records": sum(1 for x in rows if x["explain_ok"])}
        if ex:
            dk = [ex["results"][k] for k in keys]
            d.update({
                "exec_ok_records": sum(1 for x in rows if x["exec_ok"]),
                "exec_ok_distinct": sum(1 for v in dk if v["exec_ok"]),
                "error_records": sum(1 for x in rows if x["exec_ok"] is False),
                "error_types": dict(sorted(Counter(x["error_type"] for x in rows if x["exec_ok"] is False).items())),
                "empty_records": sum(1 for x in rows if x["empty"]),
                "empty_distinct": sum(1 for v in dk if v["empty"]),
                "empty_by_split": dict(sorted(Counter(x["split"] for x in rows if x["empty"]).items())),
                "empty_by_template": dict(sorted(Counter(x["template"] for x in rows if x["empty"]).items())),
                "all_zero_records": sum(1 for x in rows if x["all_zero"]),
                "all_zero_distinct": sum(1 for v in dk if v["all_zero"]),
                "all_zero_by_template": dict(sorted(Counter(x["template"] for x in rows if x["all_zero"]).items())),
                "non_degenerate_records": sum(1 for x in rows if x["exec_ok"] and not x["empty"] and not x["all_zero"]),
                "distinct_results": len({v["result_sha256"] for v in dk if v["exec_ok"]}),
                "timing_s": dict(_describe([v["elapsed_s"] for v in dk], dp=5), total=round(sum(v["elapsed_s"] for v in dk), 3)) if dk else None,
            })
        summ[lang] = d
    if ex:
        summ["worker_pandas"] = ex.get("worker_pandas")
        summ["worker_restarts"] = ex.get("worker_restarts")
        summ["execution_wall_s"] = ex.get("wall_s")
        errors = sorted({(ex["results"][k]["error_type"], ex["results"][k]["error"]) for k in ex["results"] if not ex["results"][k]["exec_ok"]})
        summ["distinct_errors"] = [{"error_type": a, "error": b} for a, b in errors[:20]]
    return summ, per_record


def _get_leak(res: Mapping[str, Any], key: str, a: str, b: str, lang: str) -> list[int]:
    for row in res["split_leakage"]:
        if row["key"] == key and row["split_a"] == a and row["split_b"] == b and row["language"] == lang:
            return [row["overlapping"], row["n_a"]]
    return [None, None]


def compare_with_earlier(res: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Side-by-side comparison of this run with the earlier Phase-1A numbers."""
    e = EARLIER_PHASE1A
    d, sc, fin = res["duplicates"], res["integrity"]["split_counts"], res["financial"]
    rr, dr = fin["record_rules"], fin["data_rules"]
    pe = res.get("parse_exec", {})
    ev = res.get("evaluation_evidence", {})
    emp = res["schema_coverage"]["empty_column_list_breakdown"]
    rows = [
        ("SQL / Python records", [e["sql_records"], e["python_records"]], [res["integrity"]["counts"]["sql_file"], res["integrity"]["counts"]["python_file"]]),
        ("train (all, sql, python)", e["train"], [sc["train"]["all"], sc["train"]["sql"], sc["train"]["python"]]),
        ("validation (all, sql, python)", e["validation"], [sc["validation"]["all"], sc["validation"]["sql"], sc["validation"]["python"]]),
        ("test (all, sql, python)", e["test"], [sc["test"]["all"], sc["test"]["sql"], sc["test"]["python"]]),
        ("distinct content_without_id (sql, py, all)", e["distinct_content_without_id"], [d["content_without_id"][x]["distinct"] for x in ("sql", "python", "all")]),
        ("distinct code_shape (sql, py, all)", e["distinct_code_shape"], [d["code_shape"][x]["distinct"] for x in ("sql", "python", "all")]),
        ("generator families (sql, py)", e["generator_families"], [d["generator_family"][x]["distinct"] for x in ("sql", "python")]),
        ("duplicate excess all (n, %)", [e["duplicate_excess_all"], e["duplicate_excess_all_pct"]], [d["content_without_id"]["all"]["duplicate_excess"], d["content_without_id"]["all"]["duplicate_excess_pct"]]),
        ("python duplicate excess (n, %)", [e["python_duplicate_excess"], e["python_duplicate_excess_pct"]], [d["content_without_id"]["python"]["duplicate_excess"], d["content_without_id"]["python"]["duplicate_excess_pct"]]),
        ("distinct raw intents", [e["distinct_raw_intents"]], [d["intent_exact"]["all"]["distinct"]]),
        ("test prompt_schema in train – SQL", e["test_prompt_schema_in_train"]["sql"], _get_leak(res, "prompt_schema", "test", "train", "sql")),
        ("test prompt_schema in train – Python", e["test_prompt_schema_in_train"]["python"], _get_leak(res, "prompt_schema", "test", "train", "python")),
        ("test code_shape in train – SQL", e["test_code_shape_in_train"]["sql"], _get_leak(res, "code_shape", "test", "train", "sql")),
        ("test code_shape in train – Python", e["test_code_shape_in_train"]["python"], _get_leak(res, "code_shape", "test", "train", "python")),
        ("validation code_exact in train", e["validation_code_exact_in_train"], _get_leak(res, "code_exact", "validation", "train", "all")),
        ("test code_exact in validation", e["test_code_exact_in_validation"], _get_leak(res, "code_exact", "test", "validation", "all")),
        ("empty successful SQL results (all, test)", [e["empty_successful_sql_results"], e["empty_successful_sql_results_test"]],
         [pe.get("sql", {}).get("empty_records"), pe.get("sql", {}).get("empty_by_split", {}).get("test")]),
        ("python bank_accounts empty column lists (all, profiling, standardization)", e["python_bank_accounts_empty_columns"],
         [res["schema_coverage"]["records_with_empty_column_list"],
          sum(x["records"] for x in emp if x["template"] == "null_profile"),
          sum(x["records"] for x in emp if x["template"] == "standardize_columns")]),
        ("loans before signup", e["loans_before_signup"], [dr["FIN-06d"]["affected_rows"], dr["FIN-06d"]["total_rows"]]),
        ("closed loans with positive balance", [e["closed_loans_positive_balance"]], [dr["FIN-07a"]["affected_rows"]]),
        ("current loans > 30 DPD", [e["current_loans_dpd_gt_30"]], [dr["FIN-07b"]["affected_rows"]]),
        ("accounts before signup", e["accounts_before_signup"], [dr["FIN-06c"]["affected_rows"], dr["FIN-06c"]["total_rows"]]),
        ("retail txns before signup", e["retail_before_signup"], [dr["FIN-06a"]["affected_rows"], dr["FIN-06a"]["total_rows"]]),
        ("txns before account opening", e["txn_before_open"], [dr["FIN-06b"]["affected_rows"], dr["FIN-06b"]["total_rows"]]),
        ("ratio rows below threshold labelled within_limit", [e["ratio_below_threshold_within_limit"]], [dr["FIN-08a"]["affected_rows"]]),
        ("ledger rows with debit and credit", e["ledger_both_debit_credit"], [dr["FIN-09"]["affected_rows"], dr["FIN-09"]["total_rows"]]),
        ("gross-margin records (all, sql, py)", e["gross_margin_records"], [rr["FIN-02"]["affected_records"], rr["FIN-02"]["affected_sql"], rr["FIN-02"]["affected_python"]]),
        ("banking join mixed-currency refs", [e["banking_join_mixed_ccy"]], [rr["FIN-01c"]["affected_records"]]),
        ("ledger mixed-currency refs", [e["ledger_mixed_ccy"]], [rr["FIN-01b"]["affected_records"]]),
        ("retail mixed-currency refs (claimed 1,202; earlier rule 1,003)", [e["retail_mixed_ccy_claimed"], e["retail_mixed_ccy_rule_money_sum_avg_no_currency"]],
         [rr["FIN-01a"]["affected_records"], rr["FIN-01a"]["variant_without_pivot_table"]]),
        ("trivial group counts", [e["trivial_group_counts"]], [rr["FIN-05"]["affected_records"]]),
        ("non-additive SUMs (total, test)", [e["non_additive_sums"]["total"], e["non_additive_sums"]["test"]], [rr["FIN-10a"]["affected_records"], rr["FIN-10a"]["affected_test"]]),
        ("non-additive SUMs by column (metric_value, threshold, pd, delinquency_days, interest_rate, lgd)",
         [e["non_additive_sums"][k] for k in ("metric_value", "threshold", "pd", "delinquency_days", "interest_rate", "lgd")],
         [rr["FIN-10a"]["detail_counts"].get(k) for k in ("metric_value", "threshold", "pd", "delinquency_days", "interest_rate", "lgd")]),
        ("saved EM % (python, sql)", [e["saved_em"]["python"], e["saved_em"]["sql"]],
         [ev.get("saved_em_pct", {}).get("python"), ev.get("saved_em_pct", {}).get("sql")]),
    ]
    we = res.get("worked_examples", {})
    if we.get("sql_00019_margin_basis"):
        cen = we["sql_00019_margin_basis"]["regions"].get("Central", {})
        rows.append(("sql_00019 Central margin % (gross → net)", e["sql_00019_central_gross_to_net"], [cen.get("gross_basis_pct"), cen.get("net_basis_pct")]))
    if we.get("sql_00001_duplicate_txn_effect"):
        cr = we["sql_00001_duplicate_txn_effect"]["account_types"].get("credit", {})
        rows.append(("sql_00001 credit total change from duplicates", [e["sql_00001_credit_delta"]], [cr.get("difference")]))
    out = []
    for name, earlier, now in rows:
        same = [float(x) for x in earlier] == [float(x) if x is not None else None for x in now]
        out.append({"metric": name, "earlier": earlier, "this_audit": now, "match": same})
    return out


# ============================================================================== outputs
PROFILE_HEADER = ("section", "table", "column", "language", "split", "metric", "value")
DUP_HEADER = ("analysis", "key", "language", "records", "distinct", "duplicate_excess", "duplicate_excess_pct",
              "values_with_duplicates", "records_in_duplicate_groups", "max_group_size",
              "nd_pairs", "nd_clusters_total", "nd_clusters_multi_member", "nd_largest_cluster")
LEAK_HEADER = ("key", "split_pair", "language", "n", "overlapping", "overlap_pct", "distinct_in_first_split", "distinct_shared")
REF_HEADER = ("id", "language", "template", "split", "parse_ok", "explain_ok", "exec_ok", "error_type", "n_rows", "n_cols",
              "empty", "all_zero", "elapsed_s", "result_sha256")
FIN_HEADER = ("rule_id", "level", "title", "table_or_scope", "affected_rows", "total_rows", "affected_rows_pct",
              "affected_records", "affected_sql", "affected_python", "affected_train", "affected_validation",
              "affected_test", "affected_test_pct", "definition")

CSV_SCHEMAS = {
    "dataset_profile.csv": {"columns": list(PROFILE_HEADER), "description":
        "long format, one row per metric: section ∈ {composition, integrity, table, column, quality, distribution, "
        "before_after}; table/column empty when not applicable; language ∈ {sql, python, all} or empty; split ∈ "
        "{train, validation, test, all} or empty"},
    "duplicate_analysis.csv": {"columns": list(DUP_HEADER), "description":
        "analysis=exact: per key × language exact-duplicate statistics (duplicate_excess = records − distinct); "
        "analysis=near_dup: MinHash/LSH clusters over distinct normalised strings (records = distinct strings), Jaccard ≥ 0.9"},
    "split_leakage_report.csv": {"columns": list(LEAK_HEADER), "description":
        "per key × split pair (A∩B) × language: n = records of A, overlapping = A records whose key value occurs in B"},
    "reference_validation_report.csv": {"columns": list(REF_HEADER), "description":
        "one row per record; explain_ok holds SQL EXPLAIN result or Python sandbox policy result; elapsed_s is the "
        "execution time of the record's distinct reference (run-dependent)"},
    "financial_findings.csv": {"columns": list(FIN_HEADER), "description":
        "one row per rule × level; data rules count fixture rows, record/exec rules count records with split and "
        "language breakdown; rules overlap and must not be summed"},
}


def _b(v: Any) -> Any:
    return "" if v is None else (str(v).lower() if isinstance(v, bool) else v)


def build_profile_rows(res: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    def add(section, metric, value, table="", column="", language="", split=""):
        if isinstance(value, (dict, list)):
            value = canonical_json(value)
        rows.append({"section": section, "table": table, "column": column, "language": language, "split": split,
                     "metric": metric, "value": _b(value)})

    integ = res["integrity"]
    for s in SPLITS:
        for lang in ("sql", "python", "all"):
            add("composition", "records", integ["split_counts"][s][lang], language=lang, split=s)
    for lang in ("sql", "python", "all"):
        add("composition", "records", res["duplicates"]["content_without_id"][lang]["records"], language=lang, split="all")
    add("integrity", "combined_equals_union_of_language_files", integ["combined_equals_union_of_language_files"])
    add("integrity", "records_in_exactly_one_split", integ["records_in_exactly_one_split"])
    add("integrity", "split_records_with_different_content", len(integ["split_records_with_different_content"]))
    add("integrity", "metadata_matches_recount", integ["metadata_matches_recount"])
    add("integrity", "checksums_all_ok", integ["checksums_all_ok"])
    add("integrity", "replay_byte_identical_records", res["lineage"]["records_byte_identical"])
    if res.get("regeneration"):
        add("integrity", "regeneration_bytes_identical_except_sqlite", res["regeneration"]["all_bytes_identical_except_sqlite"])
        add("integrity", "regeneration_sqlite_logical_identical", res["regeneration"]["sqlite_logical_identical"])
    prof = res["fixture_profile"]
    for t, d in sorted(prof["tables"].items()):
        for m in ("csv_rows", "csv_columns", "sqlite_rows", "sqlite_columns", "declared_foreign_keys", "candidate_key", "first_column_unique"):
            add("table", m, d[m], table=t)
        add("table", "declared_pk_columns", len(d["declared_pk_columns"]), table=t)
        add("table", "numeric_columns_stored_as_text", sum(v["numeric_stored_as_text"] for v in d["columns"].values()), table=t)
        for col, v in d["columns"].items():
            for m in ("declared_type", "inferred_kind", "n_distinct", "csv_blank", "sqlite_null", "sqlite_blank", "min", "max",
                      "unique", "numeric_stored_as_text", "sqlite_storage_classes"):
                add("column", m, v[m], table=t, column=col)
    for fk in prof["implied_foreign_keys"]:
        add("table", "implied_fk_orphans", fk["orphans"], table=fk["from"], column=fk["to"])
    for m, v in sorted(prof["summary"].items()):
        add("quality", f"fixture.{m}", v)
    for m, v in sorted(prof["text_comparison_demo"].items()):
        add("quality", f"text_comparison_demo.{m}", v)
    sc = res["schema_coverage"]
    for lang in ("sql", "python", "all"):
        for m in ("distinct_schema_id", "distinct_schema_context", "generator_families", "task_types"):
            add("quality", m, sc[lang][m], language=lang)
    for m in ("unused_fixture_tables", "fixture_tables_never_declared", "records_with_empty_column_list",
              "records_reading_undeclared_tables", "records_using_undeclared_columns", "records_using_columns_absent_from_fixture"):
        add("quality", m, sc[m])
    pe = res["parse_exec"]
    for lang in ("sql", "python", "all"):
        for m, v in sorted(pe[lang].items()):
            if m != "timing_s":
                add("quality", f"reference.{m}", v, language=lang)
    dist = res["distributions"]
    for fld in ("task_type", "difficulty"):
        for lang in ("sql", "python", "all"):
            for s, cnt in dist[fld][lang].items():
                for k, v in cnt.items():
                    add("distribution", f"{fld}={k}", v, language=lang, split=s)
    for s, cnt in dist["generator_family"].items():
        for k, v in cnt.items():
            add("distribution", f"generator_family={k}", v, language=k.split(":")[0], split=s)
    for lang, d in dist["lengths"].items():
        for m, desc in d.items():
            for stat, v in desc.items():
                add("distribution", f"{m}.{stat}", v, language=lang)
    for st in res["before_after"]["stages"]:
        for lang in ("sql", "python", "all"):
            add("before_after", st["stage"], st[lang], language=lang)
    for lang, d in res["before_after"]["shipped_split_unseen_in_train"].items():
        for m, v in d.items():
            add("before_after", f"shipped_test.{m}", v, language=lang, split="test")
    return rows


def write_outputs(res: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    """Write all 1A artefacts to ``out_dir``; returns ``{file: sha256}``."""
    from . import report as R

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    c: V1Corpus = res["_corpus"]
    # duplicate analysis
    dup_rows = []
    for key in AUDIT_KEYS:
        for lang in ("sql", "python", "all"):
            d = res["duplicates"][key][lang]
            dup_rows.append({"analysis": "exact", "key": key, "language": lang, **{k: d[k] for k in (
                "records", "distinct", "duplicate_excess", "duplicate_excess_pct", "values_with_duplicates",
                "records_in_duplicate_groups", "max_group_size")}})
    for key in ("intent_norm", "code_norm"):
        for lang, d in res["near_duplicates"][key].items():
            dup_rows.append({"analysis": f"near_dup_j{NEAR_DUP_THRESHOLD}", "key": key, "language": lang,
                             "records": d["distinct_values"], "distinct": d["clusters_total"],
                             "duplicate_excess": d["near_dup_excess_over_exact"],
                             "duplicate_excess_pct": pct(d["near_dup_excess_over_exact"], d["distinct_values"]),
                             "values_with_duplicates": d["values_in_multi_member_clusters"],
                             "records_in_duplicate_groups": d["records_in_multi_member_clusters"],
                             "max_group_size": d["largest_cluster"], "nd_pairs": d["pairs_at_threshold"],
                             "nd_clusters_total": d["clusters_total"], "nd_clusters_multi_member": d["clusters_multi_member"],
                             "nd_largest_cluster": d["largest_cluster"]})
    write_csv(out / "duplicate_analysis.csv", dup_rows, DUP_HEADER)
    leak = [{"key": r["key"], "split_pair": r["split_pair"], "language": r["language"], "n": r["n_a"],
             "overlapping": r["overlapping"], "overlap_pct": r["overlap_pct"], "distinct_in_first_split": r["distinct_a"],
             "distinct_shared": r["distinct_shared"]} for r in res["split_leakage"]]
    write_csv(out / "split_leakage_report.csv", leak, LEAK_HEADER)
    refs = sorted(res["_per_record"], key=lambda x: (x["language"] != "sql", x["id"]))
    write_csv(out / "reference_validation_report.csv", [{k: _b(x[k]) for k in REF_HEADER} for x in refs], REF_HEADER)
    fin_rows = []
    fin = res["financial"]
    table_of = {"FIN-03": "account_transactions", "FIN-06a": "retail_transactions×customers", "FIN-06b": "account_transactions×bank_accounts",
                "FIN-06c": "bank_accounts×customers", "FIN-06d": "loans×customers", "FIN-07a": "loans", "FIN-07b": "loans",
                "FIN-08a": "regulatory_reports", "FIN-09": "ledger_entries", "FIN-11c": "fact tables", "FIN-12": "all tables"}
    for rid, d in fin["data_rules"].items():
        fin_rows.append({"rule_id": rid, "level": "data", "title": d["title"], "table_or_scope": table_of.get(rid, ""),
                         "affected_rows": d["affected_rows"], "total_rows": d["total_rows"], "affected_rows_pct": d["affected_pct"],
                         "definition": d["definition"]})
    n_test = len(c.ids(None, "test"))
    for rid, d in fin["record_rules"].items():
        level = "exec" if rid == "FIN-03" else "record"
        fin_rows.append({"rule_id": rid, "level": level, "title": d["title"], "table_or_scope": "records",
                         "affected_records": d["affected_records"], "affected_sql": d["affected_sql"],
                         "affected_python": d["affected_python"], "affected_train": d["affected_train"],
                         "affected_validation": d["affected_validation"], "affected_test": d["affected_test"],
                         "affected_test_pct": pct(d["affected_test"], n_test), "definition": d["definition"]})
    fin_rows.sort(key=lambda r: (r["rule_id"], r["level"]))
    write_csv(out / "financial_findings.csv", fin_rows, FIN_HEADER)
    write_csv(out / "dataset_profile.csv", build_profile_rows(res), PROFILE_HEADER)
    R.write_figures(res, out / "figures")
    public = {k: v for k, v in res.items() if not k.startswith("_")}
    for rid, d in public["financial"]["record_rules"].items():
        d["example_ids"] = d["ids"][:10]
    public = json.loads(json.dumps(public, default=str))
    for d in public["financial"]["record_rules"].values():
        d.pop("ids", None)
    public["csv_schemas"] = CSV_SCHEMAS
    public["outputs"] = sorted(["dataset_audit_report.json", "dataset_profile.csv", "duplicate_analysis.csv",
                                "split_leakage_report.csv", "reference_validation_report.csv", "financial_findings.csv",
                                "Dataset_Audit_Report.md"] + [f"figures/{p}" for p in R.FIGURES])
    public["schema_coverage"].pop("empty_column_list_ids", None)
    write_json(out / "dataset_audit_report.json", public)
    R.write_markdown(public, out / "Dataset_Audit_Report.md")
    return {p.relative_to(out).as_posix(): sha256_file(p) for p in sorted(out.rglob("*")) if p.is_file()}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit FinCodeSynth Synthetic Dataset v1 (deliverable 1A).")
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root")
    parser.add_argument("--out", type=Path, default=Path("reports/phase1a"), help="output directory")
    parser.add_argument("--no-exec", action="store_true", help="skip executing references (items 9 and FIN-03 exec)")
    parser.add_argument("--no-regenerate", action="store_true", help="skip regenerating the corpus into a temp dir")
    parser.add_argument("--py-timeout", type=float, default=60.0, help="per-reference Python timeout (s)")
    args = parser.parse_args(argv)
    res = run_audit(args.root, execute=not args.no_exec, regenerate_check=not args.no_regenerate, py_timeout=args.py_timeout)
    out = args.out if args.out.is_absolute() else Path(args.root) / args.out
    files = write_outputs(res, out)
    mism = [r["metric"] for r in res["comparison_with_earlier"] if not r["match"]]
    print(json.dumps({"out": str(out), "files": len(files), "timing_s": res["timing"],
                      "differences_vs_earlier_phase1a": mism}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
