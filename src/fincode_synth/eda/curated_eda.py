"""Phase 1F – exploratory data analysis of FinCodeSynth curated v2.0 (with v1 for comparison).

    PYTHONPATH=src python -m fincode_synth.eda.curated_eda [--out reports/phase1f] [--rebuild-external]

Inputs (read-only)
    * ``data/curated/v2.0`` through :func:`fincode_synth.curation.load.iter_curated` – all 13 pools
      (26,573 records), including the licence-restricted external records rebuilt from their id
      manifests (per-record SHA-256 checked) into the git-ignored ``_external/``
      (``--rebuild-external`` rebuilds them if missing).
    * v1: ``data/processed/fincode_all.jsonl``, ``data/splits/{train,validation,test}.jsonl`` and the
      SQLite fixture ``data/raw/finance_fixture.db``.
    * Quoted (never recomputed) evidence of earlier steps: ``reports/phase1a/dataset_audit_report.json``,
      ``reports/phase1b/sql_sources/sql_sources_summary.json``, ``reports/phase1b/python_realworld/
      conala_filter_funnel.json``, ``reports/phase1e/{dedup_report,quality_gate_summary,curation_summary}
      .json``, ``data/curated/v2.0/FROZEN_MANIFEST.json``, ``data/{synthetic/v2,paired}/generation_manifest
      .json`` and ``data/manifests/*.json``. Each quoted number keeps its file path in the JSON output.

Outputs (``--out``, default ``reports/phase1f``)
    ``eda_statistics.json`` (every number, with the environment), ``tables/*.csv``, ``figures/*.svg``
    and ``EDA_Report.md`` (rendered from the JSON by :mod:`fincode_synth.eda.eda_report`).

Metric definitions
    *Groups.* A record belongs to its **pool** (``curation.pool``: 4 training, 4 validation and 5
    evaluation pools) and to the **views** ``slice.unseen_schema_all`` (synthetic unseen schemas plus
    the reserved FINCH databases), ``view.paraphrase`` and ``view.financial_edge_case`` when the
    corresponding evaluation slice is in ``eval_slices``. **Partition** = ``split``. **Source** is the
    1E registry id; **origin** refines FINCH by upstream dataset (BookSQL, BULL, BIRD, Spider) and the
    paired benchmark by data set (``uci_retail``, ``sec_fsds``). v1 groups are ``v1.train|validation|
    test`` from ``data/splits``.

    *Composition.* Record counts per group × source × origin × language × domain. A **financial
    record** has ``domain != "general"`` (v1: every record). *Upstream split × pool*: for sources
    with official splits (FINCH and Spider ``source.partition``, CoNaLa id prefix, MBPP task-id
    ranges) the number of curated records of each upstream split in each pool.

    *Complexity.* Operation count of the reference (:mod:`fincode_synth.eda.complexity`): SQL
    clause/function occurrences via ``sqlparse`` tokens; Pandas method calls, accessor calls,
    ``pd.*``/``np.where`` calls and boolean-mask subscripts via ``ast``. **Simple** ≤ 2, **multi-
    operation** ≥ 3. *SQL operation prevalence* = share of SQL records of a group whose reference
    contains the operation at least once.

    *Lengths* (:mod:`fincode_synth.eda.textstats` tokens = ``\\w+`` runs or single symbols).
    **Intent tokens** of ``intent.text``; **schema-context tokens** of the canonical JSON of
    ``schema`` (tables, columns, types, keys, joins and ``business_context``) – the serialisation of
    the ``prompt_schema`` key (DESIGN.md §4), i.e. everything a model may see besides the intent;
    **code** characters, non-empty lines and tokens of ``reference.code``. Summaries are n, mean,
    min, p10, p25, median, p75, p90, p99, max.

    *Schemas.* Per relational database (sources synthetic_v2, paired, finch, spider) the union over
    its records' schema contexts: tables, columns, primary-key columns, foreign-key columns (columns
    with ``foreign_key``), declared join edges, logical types (``logical_type``, else the declared
    type), additivity labels, and the shares of columns with a description and a unit. A column is
    **typed** when its logical/declared type is not ``text``/``ANY``. DS-1000 pseudo-schemas and the
    CoNaLa/MBPP placeholder schemas are reported separately. *Record-level* counts are the tables and
    columns in the schema context of each record. *Schema-level partition*: distinct
    ``source:db_id`` per group and how many of them also occur in any training pool.

    *Quality.* Per source: 1B ingestion rejects, the 1E funnel (loaded → gates → cross-source rule
    → conflicting labels → exact duplicates → quota → curated) and 1E exclusion reasons, quoted from
    the 1B/1E JSON; gate outcomes recomputed from each curated record's ``curation.gates`` (and checked
    against ``quality_gate_summary.json``); **field completeness** (share of records with a
    non-empty value) for intent canonical text, column descriptions, units, additivity, business
    context, tests and expected outputs; exact-duplicate excess (records − distinct values) in the
    curated corpus for ``prompt_schema``, ``(language, code_norm, intent_norm)``, ``code_exact``,
    ``code_norm``, ``code_shape`` and ``intent_norm``; and an independent leakage re-check: records of
    every validation/test group whose exact ``code_exact``, ``code_norm``, ``prompt_schema``,
    ``prompt_schema_xl`` or ``intent_norm`` occurs in any training pool. Code keys and
    ``prompt_schema`` are prefixed with the target language (the model input names the language, and
    a SQL record and its Pandas twin deliberately share intent and schema); ``prompt_schema_xl`` is
    the same key without the language, i.e. the cross-language check.

    *Financial terminology* (:mod:`fincode_synth.eda.lexicon`, 118 terms in 10 areas, matched on the
    intent only). Per corpus: occurrences and records per term, **record coverage** = share of
    records mentioning ≥ 1 term (overall and per area). **Slice coverage by training vocabulary**:
    for each evaluation slice, the share of lexicon terms used in the slice that also occur in the
    training intents (type coverage) and the share of the slice's term occurrences whose term occurs
    in training (occurrence coverage); likewise for all alphabetic intent word types/tokens (general
    vocabulary coverage, the complement of the OOV rate). References: all training pools and the
    finance training pools.

    *Partition distributions.* Jensen–Shannon divergence (base 2, [0, 1]) between a validation pool
    and its training pool, and between each evaluation slice and (a) the finance training pools and
    (b) their synthetic subset, over task category, difficulty, intent style, domain, language,
    intent-token bins and, per language, code-token and operation-count bins
    (:data:`~fincode_synth.eda.textstats.INTENT_TOKEN_BINS` etc.).

    *Intent style / ambiguity.* ``intent.style`` and ``intent.ambiguity_status`` per group.

    *v1 vs v2.* Records, templates, distinct code shapes, duplicate excess, test records whose exact
    reference / model input occurs in training, typed columns, PK/FK, intent variants per task
    family, tests per record and ground-truth type – each computed the same way on both versions
    where the data allow it (v1 templates are quoted from the 1A seed-42 replay).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
import warnings
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..common.env import environment
from ..common.io import canonical_json, read_json, sha256_file, write_csv, write_json, write_text
from ..common.keys import digest
from ..common.normalize import code_norm, code_shape, intent_norm
from ..curation.gates import GATES as CURATION_GATES
from . import svgchart as S
from .complexity import SQL_OPERATIONS, complexity_class, operations, py_parses
from .lexicon import AREAS, LEXICON, TERM_AREA, term_occurrences
from .textstats import (CODE_TOKEN_BINS, INTENT_TOKEN_BINS, OPS_BINS, bin_label, count_tokens, describe,
                        jensen_shannon, word_tokens)

__all__ = ["compute", "load_v1_rows", "load_v2_rows", "main", "v1_row", "v2_row"]

POOL_ORDER = ["general_sql.train", "general_python.train", "finance_sql.train", "finance_python.train",
              "general_sql.validation", "general_python.validation", "finance_sql.validation",
              "finance_python.validation", "eval.in_distribution", "eval.unseen_template", "eval.unseen_schema",
              "eval.paired_real_world", "eval.external"]
VIEW_ORDER = ["slice.unseen_schema_all", "view.paraphrase", "view.financial_edge_case"]
V1_GROUPS = ["v1.train", "v1.validation", "v1.test"]
GROUP_ORDER = POOL_ORDER + VIEW_ORDER
SLICE_ORDER = ["in_distribution", "unseen_template", "unseen_schema", "paired_real_world", "external",
               "paraphrase", "financial_edge_case"]
SOURCE_ORDER = ["synthetic_v2", "paired", "finch", "spider", "conala", "mbpp", "ds1000"]
CORPUS_ORDER = ["v1", "synthetic_v2", "paired:uci_retail", "paired:sec_fsds", "finch:BookSQL", "finch:BULL",
                "finch:BIRD", "finch:Spider", "spider", "conala", "mbpp", "ds1000"]
CATEGORIES = ["loading", "filtering", "cleaning", "joining", "aggregation", "validation", "reconciliation",
              "reshaping", "calculation"]
DIFFICULTIES = ["basic", "intermediate", "advanced"]
STYLES = ["formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound"]
AMBIGUITY = ["unambiguous", "resolved_by_context", "requires_clarification"]
GATES = list(CURATION_GATES)  # the 1E gate order (curation.gates.GATES)
OUTCOMES = ["pass", "not_verified", "not_applicable", "fail"]
RELATIONAL = ("synthetic_v2", "paired", "finch", "spider")
LENGTH_METRICS = ["intent_tokens", "schema_tokens", "code_chars", "code_lines", "code_tokens"]
_FINCH_ORIGIN = {"BookSQL": "BookSQL", "BULL (FinSQL/CCKS)": "BULL", "BIRD": "BIRD", "Spider": "Spider"}
_SOURCE_IDS = {"FinCodeSynth synthetic v2": "synthetic_v2", "FINCH": "finch", "Spider": "spider",
               "CoNaLa": "conala", "MBPP": "mbpp", "DS-1000": "ds1000"}
_UNTYPED = {"text", "ANY", "any", "TEXT", None, ""}

Row = dict[str, Any]


def _pct(a: float, b: float, nd: int = 2) -> float | None:
    return None if not b else round(100.0 * a / b, nd)


# ---------------------------------------------------------------------------------- row building
_schema_cache: dict[str, tuple[int, int]] = {}


def _schema_tokens(schema: Any) -> tuple[str, int]:
    js = canonical_json(schema)
    if js not in _schema_cache:
        _schema_cache[js] = (count_tokens(js), len(js))
    return js, _schema_cache[js][0]


def _code_lines(code: str) -> int:
    return sum(1 for ln in (code or "").splitlines() if ln.strip())


def _common(row: Row, intent: str, code: str, language: str, schema: Any) -> Row:
    ops = operations(code, language)
    js, s_tok = _schema_tokens(schema)
    n_ops = int(sum(ops.values()))
    row.update({
        "intent_tokens": count_tokens(intent), "intent_chars": len(intent),
        "schema_tokens": s_tok, "code_chars": len(code), "code_lines": _code_lines(code),
        "code_tokens": count_tokens(code), "ops": dict(ops), "n_ops": n_ops, "complexity": complexity_class(n_ops),
        "py_parses": py_parses(code) if language == "python" else None,
        "terms": dict(term_occurrences(intent)), "words": tuple(word_tokens(intent)),
        "k_code_exact": digest(f"{language}\x1f{code}"),
        "k_code_norm": digest(f"{language}\x1f{code_norm(code, language)}"),
        "k_code_shape": digest(f"{language}\x1f{code_shape(code)}"),
        "k_intent_norm": digest(intent_norm(intent)),
        "k_prompt_schema": digest(f"{language}\x1f{intent}\n{js}"),
        "k_prompt_schema_xl": digest(intent + "\n" + js),
        "k_schema": digest(js),
    })
    return row


def _source_id(rec: Mapping[str, Any]) -> str:
    if rec.get("corpus") == "paired_financial":
        return "paired"
    return _SOURCE_IDS.get((rec.get("source") or {}).get("dataset", ""), "other")


def _origin(rec: Mapping[str, Any], src: str) -> str:
    if src == "finch":
        return "finch:" + _FINCH_ORIGIN.get(rec["source"].get("origin_dataset", ""), "other")
    if src == "paired":
        return "paired:" + str(rec["schema"].get("db_id"))
    return src


def _schema_kind(src: str) -> str:
    return "relational" if src in RELATIONAL else ("pseudo" if src == "ds1000" else "placeholder")


def _source_split(rec: Mapping[str, Any], src: str) -> str | None:
    """Official split of the upstream item, where the source defines one: FINCH and Spider from
    ``source.partition``; CoNaLa from the ``source_record_id`` prefix (``cur.train``, ``cur.test``,
    ``mined``); MBPP from the documented task-id ranges of the full release (1–10 prompt, 11–510 test,
    511–600 validation, 601–974 train). Used to show which upstream splits feed which pool."""
    s = rec.get("source") or {}
    if src in ("finch", "spider"):
        return s.get("partition")
    sid = str(s.get("source_record_id") or "")
    if src == "conala":
        return "mined" if sid.startswith("mined.") else ".".join(sid.split(".")[:2])
    if src == "mbpp" and sid.isdigit():
        i = int(sid)
        return "prompt" if i <= 10 else "test" if i <= 510 else "validation" if i <= 600 else "train"
    return None


def v2_row(rec: Mapping[str, Any]) -> Row:
    """Feature row for one curated v2 record (see module docstring)."""
    src = _source_id(rec)
    cur = rec.get("curation") or {}
    schema = rec.get("schema") or {}
    tables = schema.get("tables") or []
    cols = [c for t in tables for c in (t.get("columns") or [])]
    bc = schema.get("business_context") or {}
    tests = rec.get("tests") or []
    intent = (rec.get("intent") or {}).get("text", "")
    code = (rec.get("reference") or {}).get("code", "")
    row: Row = {
        "version": "v2.0", "id": rec["task_id"], "family": rec.get("task_family_id"),
        "template": rec.get("template_family_id"), "source": src, "origin": _origin(rec, src),
        "schema_kind": _schema_kind(src), "source_split": _source_split(rec, src),
        "pool": cur.get("pool"), "partition": rec.get("split"),
        "slices": tuple(rec.get("eval_slices") or ()), "language": rec["language"], "domain": rec.get("domain"),
        "category": rec.get("task_category"), "task_type": rec.get("task_type"), "difficulty": rec.get("difficulty"),
        "style": (rec.get("intent") or {}).get("style"),
        "ambiguity": (rec.get("intent") or {}).get("ambiguity_status"),
        "db_id": f"{src}:{schema.get('db_id')}", "n_tables": len(tables), "n_columns": len(cols),
        "n_fk_cols": sum(1 for c in cols if c.get("foreign_key")), "n_joins": len(schema.get("joins") or []),
        "n_tests": len(tests), "gt": tuple(sorted({str(t.get("ground_truth")) for t in tests})),
        "n_expected": sum(1 for t in tests if t.get("expected") is not None),
        "gates": dict(cur.get("gates") or {}), "flags": tuple(cur.get("flags") or ()),
        "financial": rec.get("domain") != "general",
        "has_canonical": bool((rec.get("intent") or {}).get("canonical")),
        "col_desc_share": (sum(1 for c in cols if (c.get("description") or "").strip()) / len(cols)) if cols else 0.0,
        "col_unit_share": (sum(1 for c in cols if c.get("unit")) / len(cols)) if cols else 0.0,
        "col_add_share": (sum(1 for c in cols if c.get("additivity")) / len(cols)) if cols else 0.0,
        "bc_nonempty": any(v not in (None, [], {}, "") for k, v in bc.items()),
    }
    return _common(row, intent, code, rec["language"], schema)


def v1_row(rec: Mapping[str, Any], split: str) -> Row:
    """Feature row for one v1 record (``split`` from ``data/splits``)."""
    intent, code, lang = rec.get("intent", ""), rec.get("code", ""), rec["language"]
    schema = rec.get("schema_context") or {}
    tables = schema.get("tables") or []
    row: Row = {
        "version": "v1", "id": rec["id"], "family": rec["id"], "template": None, "source": "v1", "origin": "v1",
        "schema_kind": "v1", "pool": f"v1.{split}", "partition": split, "slices": (), "language": lang,
        "domain": rec.get("domain"), "category": None, "task_type": rec.get("task_type"),
        "difficulty": rec.get("difficulty"), "style": None, "ambiguity": None,
        "db_id": f"v1:{rec.get('schema_id')}", "n_tables": len(tables),
        "n_columns": sum(len(t.get("columns") or []) for t in tables), "n_fk_cols": 0,
        "n_joins": len(schema.get("joins") or []), "n_tests": len(rec.get("tests") or []), "gt": (),
        "n_expected": 0, "gates": {}, "flags": (), "financial": True,
        "rewritten_differs": rec.get("rewritten_intent", intent) != intent,
    }
    return _common(row, intent, code, lang, schema)


def load_v2_rows(*, rebuild_missing: bool = False) -> list[Row]:
    from ..curation.load import iter_curated
    return [v2_row(r) for r in iter_curated(include_external=True, rebuild_missing=rebuild_missing)]


def load_v1_rows(root: Path) -> list[Row]:
    split_of: dict[str, str] = {}
    for split in ("train", "validation", "test"):
        p = root / "data" / "splits" / f"{split}.jsonl"
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                split_of[json.loads(line)["id"]] = split
    rows = []
    for line in (root / "data" / "processed" / "fincode_all.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            rows.append(v1_row(rec, split_of[rec["id"]]))
    return rows


# ------------------------------------------------------------------------------------- grouping
def v2_groups(row: Row) -> list[str]:
    g = [row["pool"]]
    sl = row["slices"]
    if "unseen_schema" in sl:
        g.append("slice.unseen_schema_all")
    if "paraphrase" in sl:
        g.append("view.paraphrase")
    if "financial_edge_case" in sl:
        g.append("view.financial_edge_case")
    return g


def group_rows(rows: Iterable[Row]) -> dict[str, list[Row]]:
    out: dict[str, list[Row]] = defaultdict(list)
    for r in rows:
        if r["version"] == "v1":
            out[r["pool"]].append(r)
        else:
            for g in v2_groups(r):
                out[g].append(r)
    return out


def _ordered(groups: Mapping[str, Any], order: Sequence[str]) -> list[str]:
    return [g for g in order if g in groups]


def _corpus(row: Row) -> str:
    if row["version"] == "v1":
        return "v1"
    if row["source"] in ("finch", "paired"):
        return row["origin"]
    return row["source"]


# --------------------------------------------------------------------------------- computations
def compute_composition(v2: list[Row], groups: Mapping[str, list[Row]]) -> tuple[dict, list[dict]]:
    by_pool = {}
    for g in _ordered(groups, GROUP_ORDER):
        rs = groups[g]
        by_pool[g] = {"total": len(rs), "sql": sum(r["language"] == "sql" for r in rs),
                      "python": sum(r["language"] == "python" for r in rs),
                      "financial": sum(r["financial"] for r in rs),
                      "sources": dict(sorted(Counter(r["source"] for r in rs).items())),
                      "origins": dict(sorted(Counter(r["origin"] for r in rs).items())),
                      "domains": dict(sorted(Counter(r["domain"] for r in rs).items()))}
    by_partition = {}
    for part in ("train", "validation", "test"):
        rs = [r for r in v2 if r["partition"] == part]
        by_partition[part] = {"total": len(rs), "sql": sum(r["language"] == "sql" for r in rs),
                              "python": sum(r["language"] == "python" for r in rs),
                              "financial": sum(r["financial"] for r in rs),
                              "financial_sql": sum(r["financial"] and r["language"] == "sql" for r in rs),
                              "financial_python": sum(r["financial"] and r["language"] == "python" for r in rs)}
    by_source = {}
    for s in SOURCE_ORDER:
        rs = [r for r in v2 if r["source"] == s]
        by_source[s] = {"total": len(rs), "sql": sum(r["language"] == "sql" for r in rs),
                        "python": sum(r["language"] == "python" for r in rs),
                        "financial": sum(r["financial"] for r in rs),
                        "by_partition": dict(sorted(Counter(r["partition"] for r in rs).items()))}
    stats = {
        "total": len(v2), "by_language": dict(sorted(Counter(r["language"] for r in v2).items())),
        "financial_records": sum(r["financial"] for r in v2),
        "financial_by_language": dict(sorted(Counter(r["language"] for r in v2 if r["financial"]).items())),
        "by_partition": by_partition, "by_group": by_pool, "by_source": by_source,
        "by_origin": dict(sorted(Counter(r["origin"] for r in v2).items())),
        "by_domain": dict(sorted(Counter(r["domain"] for r in v2).items())),
    }
    table = []
    for g in _ordered(groups, GROUP_ORDER + V1_GROUPS):
        cnt = Counter((r["source"], r["origin"], r["language"], r["domain"]) for r in groups[g])
        for (s, o, lang, dom), n in sorted(cnt.items()):
            table.append({"group": g, "source": s, "origin": o, "language": lang, "domain": dom, "records": n})
    return stats, table


def compute_source_splits(v2: list[Row]) -> tuple[dict, list[dict]]:
    """Upstream split (see :func:`_source_split`) × curated pool, for sources that define splits.
    Shows, e.g., which official benchmark test problems sit in a training pool."""
    cnt = Counter((r["source"], r["source_split"], r["pool"]) for r in v2 if r.get("source_split"))
    stats: dict[str, dict[str, dict[str, int]]] = {}
    table = []
    for (s, sp, pool), n in sorted(cnt.items()):
        stats.setdefault(s, {}).setdefault(sp, {})[pool] = n
        table.append({"source": s, "upstream_split": sp, "pool": pool, "records": n})
    return stats, table


def _dist_table(groups: Mapping[str, list[Row]], order: Sequence[str], field: str, values: Sequence[str],
                lang_split: bool = False) -> tuple[dict, list[dict]]:
    stats: dict[str, dict] = {}
    table = []
    for g in order:
        if g not in groups:
            continue
        langs = ["all", "sql", "python"] if lang_split else ["all"]
        for lang in langs:
            rs = [r for r in groups[g] if lang == "all" or r["language"] == lang]
            if not rs:
                continue
            c = Counter(r[field] for r in rs)
            key = g if lang == "all" else f"{g}|{lang}"
            stats[key] = {"n": len(rs), "counts": {v: c.get(v, 0) for v in values if c.get(v, 0)},
                          "pct": {v: _pct(c.get(v, 0), len(rs)) for v in values if c.get(v, 0)}}
            other = {k: v for k, v in c.items() if k not in values}
            if other:
                stats[key]["other"] = dict(sorted(((str(k), v) for k, v in other.items())))
            for v in list(values) + sorted(str(k) for k in other):
                n = c.get(v, 0)
                if n:
                    table.append({"group": g, "language": lang, field: v, "records": n, "pct": _pct(n, len(rs))})
    return stats, table


def compute_tasks(v2: list[Row], groups: Mapping[str, list[Row]]) -> tuple[dict, dict[str, list[dict]]]:
    cat_s, cat_t = _dist_table(groups, GROUP_ORDER, "category", CATEGORIES)
    dif_s, dif_t = _dist_table(groups, GROUP_ORDER + V1_GROUPS, "difficulty", DIFFICULTIES)
    tt = []
    tt_stats = {}
    by_src: dict[str, Counter] = defaultdict(Counter)
    for g, rs in groups.items():
        if g in POOL_ORDER or g in V1_GROUPS:
            for r in rs:
                by_src[r["source"] if r["version"] != "v1" else "v1"][r["task_type"]] += 1
    for s in SOURCE_ORDER + ["v1"]:
        c = by_src.get(s, Counter())
        tt_stats[s] = {"distinct_task_types": len(c), "top": c.most_common(10)}
        for t, n in c.most_common(15):
            tt.append({"source": s, "task_type": t, "records": n, "pct": _pct(n, sum(c.values()))})
    cat_part = {}
    for part in ("train", "validation", "test"):
        c = Counter(r["category"] for r in v2 if r["partition"] == part)
        cat_part[part] = {k: c.get(k, 0) for k in CATEGORIES}
    return ({"task_category": cat_s, "difficulty": dif_s, "task_type": tt_stats, "category_by_partition": cat_part},
            {"task_category_by_group": cat_t, "difficulty_by_group": dif_t, "task_type_top_by_source": tt})


def compute_complexity(v2: list[Row], groups: Mapping[str, list[Row]]) -> tuple[dict, dict[str, list[dict]]]:
    stats: dict[str, Any] = {"by_group": {}, "by_source": {}, "sql_operation_prevalence": {}, "pandas_operations": {}}
    table, prev_t, ops_t = [], [], []

    def summary(rs: list[Row]) -> dict:
        d = describe(r["n_ops"] for r in rs)
        simple = sum(r["complexity"] == "simple" for r in rs)
        d.update({"simple": simple, "multi": len(rs) - simple, "simple_pct": _pct(simple, len(rs)),
                  "multi_pct": _pct(len(rs) - simple, len(rs))})
        return d

    for g in _ordered(groups, GROUP_ORDER + V1_GROUPS):
        for lang in ("all", "sql", "python"):
            rs = [r for r in groups[g] if lang == "all" or r["language"] == lang]
            if not rs:
                continue
            s = summary(rs)
            stats["by_group"][f"{g}|{lang}"] = s
            table.append({"group": g, "language": lang, **{k: s.get(k) for k in
                          ("n", "mean", "median", "p90", "max", "simple", "simple_pct", "multi", "multi_pct")}})
        sql = [r for r in groups[g] if r["language"] == "sql"]
        if sql:
            prev = {op: _pct(sum(1 for r in sql if r["ops"].get(op)), len(sql)) for op in SQL_OPERATIONS}
            stats["sql_operation_prevalence"][g] = prev
            for op in SQL_OPERATIONS:
                prev_t.append({"group": g, "operation": op, "sql_records": len(sql),
                               "records_with_op": sum(1 for r in sql if r["ops"].get(op)), "pct": prev[op],
                               "mean_occurrences": round(sum(r["ops"].get(op, 0) for r in sql) / len(sql), 3)})
    srcs = SOURCE_ORDER + ["v1"]
    allrows = v2 + [r for g in V1_GROUPS for r in groups.get(g, [])]
    for s in srcs:
        for lang in ("sql", "python"):
            rs = [r for r in allrows if (r["source"] == s) and r["language"] == lang]
            if rs:
                stats["by_source"][f"{s}|{lang}"] = summary(rs)
                stats["by_source"][f"{s}|{lang}"]["bins"] = dict(Counter(bin_label(r["n_ops"], OPS_BINS) for r in rs))
    for s in srcs:
        c: Counter[str] = Counter()
        rs = [r for r in allrows if r["source"] == s and r["language"] == "python"]
        for r in rs:
            for k, v in r["ops"].items():
                c[k] += v
        if rs:
            stats["pandas_operations"][s] = {"records": len(rs), "distinct_operations": len(c),
                                             "top": c.most_common(25)}
            for k, v in c.most_common(40):
                ops_t.append({"source": s, "operation": k, "occurrences": v,
                              "records_with_op": sum(1 for r in rs if r["ops"].get(k))})
    return stats, {"complexity_by_group": table, "sql_operation_prevalence": prev_t, "pandas_operations_by_source": ops_t}


def compute_lengths(v2: list[Row], groups: Mapping[str, list[Row]]) -> tuple[dict, list[dict]]:
    stats: dict[str, Any] = {"by_group": {}, "by_source": {}}
    table = []
    for g in _ordered(groups, GROUP_ORDER + V1_GROUPS):
        for lang in ("sql", "python"):
            rs = [r for r in groups[g] if r["language"] == lang]
            if not rs:
                continue
            for m in LENGTH_METRICS:
                d = describe(r[m] for r in rs)
                stats["by_group"][f"{g}|{lang}|{m}"] = d
                table.append({"group": g, "language": lang, "metric": m, **d})
    allrows = v2 + [r for g in V1_GROUPS for r in groups.get(g, [])]
    for s in SOURCE_ORDER + ["v1"]:
        for lang in ("sql", "python"):
            rs = [r for r in allrows if r["source"] == s and r["language"] == lang]
            if not rs:
                continue
            for m in LENGTH_METRICS:
                stats["by_source"][f"{s}|{lang}|{m}"] = describe(r[m] for r in rs)
                table.append({"group": f"source:{s}", "language": lang, "metric": m,
                              **stats["by_source"][f"{s}|{lang}|{m}"]})
    return stats, table


def _iter_v2_records(rebuild_missing: bool) -> Iterable[Mapping[str, Any]]:
    from ..curation.load import iter_curated
    return iter_curated(include_external=True, rebuild_missing=rebuild_missing)


def compute_schema_dbs(records: Iterable[Mapping[str, Any]]) -> tuple[dict, list[dict]]:
    """Database-level union of record schemas (relational sources) plus pseudo/placeholder counts."""
    dbs: dict[tuple[str, str], dict] = {}
    pseudo: dict[str, set] = defaultdict(set)
    for rec in records:
        src = _source_id(rec)
        schema = rec.get("schema") or {}
        if src not in RELATIONAL:
            pseudo[src].add(canonical_json(schema))
            continue
        key = (src, str(schema.get("db_id")))
        d = dbs.setdefault(key, {"tables": set(), "columns": {}, "joins": set(), "records": 0,
                                 "schema_source": schema.get("schema_source") or "generator"})
        d["records"] += 1
        for t in schema.get("tables") or []:
            d["tables"].add(t["name"])
            for c in t.get("columns") or []:
                d["columns"].setdefault((t["name"], c["name"]), c)
        for j in schema.get("joins") or []:
            d["joins"].add((j.get("left"), j.get("right")))
    table = []
    per_source: dict[str, list[dict]] = defaultdict(list)
    types_by_src: dict[str, Counter] = defaultdict(Counter)
    add_by_src: dict[str, Counter] = defaultdict(Counter)
    for (src, db), d in sorted(dbs.items()):
        cols = list(d["columns"].values())
        typ = Counter(str(c.get("logical_type") or c.get("type") or "none") for c in cols)
        add = Counter(str(c.get("additivity")) for c in cols)
        types_by_src[src].update(typ)
        add_by_src[src].update(add)
        tables_n = len(d["tables"])
        row = {"source": src, "db_id": db, "schema_source": d["schema_source"], "records": d["records"],
               "tables": tables_n, "columns": len(cols),
               "columns_per_table": round(len(cols) / tables_n, 2) if tables_n else 0,
               "pk_columns": sum(1 for c in cols if c.get("primary_key")),
               "fk_columns": sum(1 for c in cols if c.get("foreign_key")), "join_edges": len(d["joins"]),
               "typed_columns": sum(1 for c in cols if (c.get("logical_type") or c.get("type")) not in _UNTYPED),
               "described_columns": sum(1 for c in cols if (c.get("description") or "").strip()),
               "unit_columns": sum(1 for c in cols if c.get("unit")),
               "additivity_columns": sum(1 for c in cols if c.get("additivity"))}
        table.append(row)
        per_source[src].append(row)
    summary = {}
    for src in RELATIONAL:
        rs = per_source.get(src, [])
        if not rs:
            continue
        ncols = sum(r["columns"] for r in rs)
        summary[src] = {
            "databases": len(rs), "tables": sum(r["tables"] for r in rs), "columns": ncols,
            "tables_per_db": describe(r["tables"] for r in rs),
            "columns_per_table_all": round(ncols / max(1, sum(r["tables"] for r in rs)), 2),
            "fk_columns_per_db": describe(r["fk_columns"] for r in rs),
            "join_edges_per_db": describe(r["join_edges"] for r in rs),
            "pk_columns": sum(r["pk_columns"] for r in rs), "fk_columns": sum(r["fk_columns"] for r in rs),
            "join_edges": sum(r["join_edges"] for r in rs),
            "typed_columns": sum(r["typed_columns"] for r in rs),
            "typed_pct": _pct(sum(r["typed_columns"] for r in rs), ncols),
            "described_pct": _pct(sum(r["described_columns"] for r in rs), ncols),
            "unit_pct": _pct(sum(r["unit_columns"] for r in rs), ncols),
            "additivity_pct": _pct(sum(r["additivity_columns"] for r in rs), ncols),
            "logical_types": dict(types_by_src[src].most_common()),
            "additivity": dict(add_by_src[src].most_common()),
        }
    stats = {"relational": summary,
             "pseudo_or_placeholder": {s: {"distinct_schema_contexts": len(v)} for s, v in sorted(pseudo.items())}}
    return stats, table


def compute_schema_records(groups: Mapping[str, list[Row]], train_dbs: set[str]) -> tuple[dict, list[dict]]:
    stats: dict[str, Any] = {}
    table = []
    for g in _ordered(groups, GROUP_ORDER + V1_GROUPS):
        rs = groups[g]
        dbs = sorted({r["db_id"] for r in rs})
        rel = [r for r in rs if r["schema_kind"] in ("relational", "v1")]
        shared = [d for d in dbs if d in train_dbs]
        st = {"distinct_dbs": len(dbs), "dbs_shared_with_training": len(shared) if not g.endswith(".train") else None,
              "tables_per_record": describe(r["n_tables"] for r in rel),
              "columns_per_record": describe(r["n_columns"] for r in rel),
              "distinct_schema_contexts": len({r["k_schema"] for r in rs})}
        if len(dbs) <= 12:
            st["dbs"] = dbs
        stats[g] = st
        table.append({"group": g, "records": len(rs), "distinct_dbs": len(dbs),
                      "dbs_shared_with_training": st["dbs_shared_with_training"],
                      "distinct_schema_contexts": st["distinct_schema_contexts"],
                      "tables_per_record_median": st["tables_per_record"].get("median"),
                      "columns_per_record_median": st["columns_per_record"].get("median"),
                      "columns_per_record_p90": st["columns_per_record"].get("p90")})
    return stats, table


def compute_quality(v2: list[Row], groups: Mapping[str, list[Row]], root: Path) -> tuple[dict, dict[str, list[dict]]]:
    rep = root / "reports"
    dedup = read_json(rep / "phase1e" / "dedup_report.json")
    qgs = read_json(rep / "phase1e" / "quality_gate_summary.json")
    sqls = read_json(rep / "phase1b" / "sql_sources" / "sql_sources_summary.json")
    conala = read_json(rep / "phase1b" / "python_realworld" / "conala_filter_funnel.json")
    synm = read_json(root / "data" / "synthetic" / "v2" / "generation_manifest.json")
    parm = read_json(root / "data" / "paired" / "generation_manifest.json")
    mbpp_m = read_json(root / "data" / "manifests" / "mbpp.json")
    ds_m = read_json(root / "data" / "manifests" / "ds1000.json")
    ingestion = {
        "finch": {"raw": sqls["finch"]["raw"], "valid": sqls["finch"]["valid"], "rejected": sqls["finch"]["rejected"],
                  "rejection_reasons": sqls["finch"]["rejection_reasons"],
                  "_source": "reports/phase1b/sql_sources/sql_sources_summary.json"},
        "spider": {"raw": sqls["spider"]["raw"], "valid": sqls["spider"]["valid"], "rejected": sqls["spider"]["rejected"],
                   "rejection_reasons": sqls["spider"].get("rejection_reasons"),
                   "_source": "reports/phase1b/sql_sources/sql_sources_summary.json"},
        "conala": {"raw": conala["curated"]["raw_train"] + conala["curated"]["raw_test"] + conala["mined"]["raw"],
                   "valid": conala["kept_total"], "rejected": None,
                   "note": "R1 parse + R2 pandas filter + mined prob >= 0.5 + exact dedup",
                   "_source": "reports/phase1b/python_realworld/conala_filter_funnel.json"},
        "mbpp": {"raw": mbpp_m["raw_counts"]["full_total"], "valid": mbpp_m["raw_counts"]["full_total"], "rejected": 0,
                 "_source": "data/manifests/mbpp.json"},
        "ds1000": {"raw": ds_m["raw_counts"]["test"], "valid": ds_m["raw_counts"]["pandas"], "rejected": None,
                   "note": "Pandas subset (library filter), not a rejection",
                   "_source": "data/manifests/ds1000.json"},
        "synthetic_v2": {"raw": synm["counts"]["records"], "valid": synm["counts"]["records"],
                         "rejected_families": synm["counts"]["families_rejected"],
                         "families": synm["counts"]["families_total"],
                         "_source": "data/synthetic/v2/generation_manifest.json"},
        "paired": {"raw": parm["counts"]["records"], "valid": parm["counts"]["records"],
                   "rejected_families": parm["counts"]["families_rejected"], "families": parm["counts"]["families_total"],
                   "_source": "data/paired/generation_manifest.json"},
    }
    funnel = dedup["funnel_by_source"]
    excl = qgs["exclusions"]
    by_source = []
    for s in SOURCE_ORDER:
        f = funnel.get(s, {})
        e = excl.get(s, {})
        cur = [r for r in v2 if r["source"] == s]
        flags = Counter(fl for r in cur for fl in r["flags"])
        by_source.append({
            "source": s, "ingest_raw": ingestion[s]["raw"], "ingest_valid": ingestion[s]["valid"],
            "ingest_rejected": ingestion[s].get("rejected"),
            "loaded_1e": f.get("loaded"), "gate_failures": sum(e.get("gates", {}).values()),
            "cross_source_removed": sum(e.get("cross_source", {}).values()),
            "conflicting_label_removed": sum(e.get("conflict", {}).values()),
            "exact_duplicates_removed": sum(e.get("exact", {}).values()),
            "quota_not_sampled": sum(e.get("quota", {}).values()),
            "leakage_resolution_removed": sum(e.get("leakage", {}).values()),
            "curated": len(cur), "funnel_curated": f.get("curated"),
            "execution_not_verified": sum(1 for r in cur if r["gates"].get("execution") == "not_verified"),
            "nondeterministic_reference": flags.get("nondeterministic_reference", 0),
            "gold_sql_repaired": flags.get("gold_sql_repaired", 0),
            "sandbox_policy_violation": flags.get("sandbox_policy_violation", 0),
            "non_pandas": flags.get("non_pandas", 0),
        })
    # gate outcomes recomputed from curated records
    gate_counts: dict[str, Counter] = {g: Counter() for g in GATES}
    gate_rows = []
    for s in SOURCE_ORDER:
        cs = {g: Counter() for g in GATES}
        for r in v2:
            if r["source"] == s:
                for g in GATES:
                    cs[g][r["gates"].get(g, "missing")] += 1
        for g in GATES:
            gate_counts[g].update(cs[g])
            for o, n in sorted(cs[g].items()):
                gate_rows.append({"source": s, "gate": g, "outcome": o, "records": n})
    recomputed = {g: dict(sorted(c.items())) for g, c in gate_counts.items()}
    reported = qgs["gate_outcomes_curated"]
    # field completeness
    comp_rows = []
    comp = {}
    for s in SOURCE_ORDER:
        rs = [r for r in v2 if r["source"] == s]
        n = len(rs)
        d = {"records": n,
             "intent_canonical_pct": _pct(sum(r["has_canonical"] for r in rs), n),
             "column_description_pct": round(100 * sum(r["col_desc_share"] for r in rs) / n, 2),
             "column_unit_pct": round(100 * sum(r["col_unit_share"] for r in rs) / n, 2),
             "column_additivity_pct": round(100 * sum(r["col_add_share"] for r in rs) / n, 2),
             "business_context_pct": _pct(sum(r["bc_nonempty"] for r in rs), n),
             "tests_pct": _pct(sum(r["n_tests"] > 0 for r in rs), n),
             "expected_output_pct": _pct(sum(r["n_expected"] > 0 for r in rs), n),
             "metadata_completeness_pass_pct": _pct(sum(r["gates"].get("metadata_completeness") == "pass" for r in rs), n)}
        comp[s] = d
        comp_rows.append({"source": s, **d})
    # duplicates inside the curated corpus
    dup = {}
    dup_rows = []
    for name, key in (("prompt_schema", lambda r: r["k_prompt_schema"]),
                      ("language+code_norm+intent_norm", lambda r: (r["k_code_norm"], r["k_intent_norm"])),
                      ("code_exact", lambda r: r["k_code_exact"]), ("code_norm", lambda r: r["k_code_norm"]),
                      ("code_shape", lambda r: r["k_code_shape"]), ("intent_norm", lambda r: r["k_intent_norm"])):
        for scope, rs in (("all", v2), ("internal", [r for r in v2 if r["source"] in ("synthetic_v2", "paired")]),
                          ("external", [r for r in v2 if r["source"] not in ("synthetic_v2", "paired")])):
            c = Counter(key(r) for r in rs)
            excess = len(rs) - len(c)
            dup.setdefault(name, {})[scope] = {"records": len(rs), "distinct": len(c), "excess": excess,
                                               "excess_pct": _pct(excess, len(rs)),
                                               "max_group": max(c.values()) if c else 0}
            dup_rows.append({"key": name, "scope": scope, **dup[name][scope]})
    # family structure explains code duplicates: share of code_exact repeats that stay within one family
    fam_of_code: dict[str, set] = defaultdict(set)
    for r in v2:
        fam_of_code[r["k_code_exact"]].add(r["family"])
    cross_family_codes = sum(1 for v in fam_of_code.values() if len(v) > 1)
    # leakage re-check
    train = [r for r in v2 if r["partition"] == "train"]
    keys = {k: {r[k] for r in train} for k in ("k_code_exact", "k_code_norm", "k_prompt_schema",
                                               "k_prompt_schema_xl", "k_intent_norm")}
    leak_rows = []
    leak = {}
    for g in _ordered(groups, GROUP_ORDER):
        if g.endswith(".train"):
            continue
        rs = groups[g]
        d = {k[2:]: sum(1 for r in rs if r[k] in keys[k]) for k in keys}
        d["records"] = len(rs)
        leak[g] = d
        leak_rows.append({"group": g, **d})
    stats = {
        "ingestion": ingestion, "funnel_by_source": funnel, "exclusions_by_source": excl,
        "by_source": by_source, "gate_outcomes_recomputed": recomputed, "gate_outcomes_reported": reported,
        "gate_outcomes_match_report": recomputed == {g: dict(sorted(v.items())) for g, v in reported.items()},
        "field_completeness": comp, "duplicates": dup,
        "code_exact_values_shared_by_several_families": cross_family_codes,
        "leakage_recheck": leak,
        "leakage_recheck_total_overlaps": sum(v for d in leak.values() for k, v in d.items() if k != "records"),
        "_sources": ["reports/phase1e/dedup_report.json", "reports/phase1e/quality_gate_summary.json",
                     "reports/phase1b/sql_sources/sql_sources_summary.json",
                     "reports/phase1b/python_realworld/conala_filter_funnel.json"],
    }
    return stats, {"quality_by_source": by_source, "gate_outcomes_by_source": gate_rows,
                   "field_completeness_by_source": comp_rows, "duplicates_curated": dup_rows,
                   "leakage_recheck": leak_rows}


def compute_terminology(rows_by_corpus: Mapping[str, list[Row]], groups: Mapping[str, list[Row]],
                        v2: list[Row]) -> tuple[dict, dict[str, list[dict]]]:
    stats: dict[str, Any] = {"lexicon_size": len(LEXICON), "areas": {a: sum(t.area == a for t in LEXICON) for a in AREAS},
                             "by_corpus": {}, "slice_coverage": {}}
    term_rows, area_rows, cov_rows = [], [], []
    for corp in CORPUS_ORDER:
        rs = rows_by_corpus.get(corp, [])
        if not rs:
            continue
        n = len(rs)
        occ, recs = Counter(), Counter()
        area_recs = Counter()
        for r in rs:
            occ.update(r["terms"])
            recs.update(r["terms"].keys())
            for a in {TERM_AREA[t] for t in r["terms"]}:
                area_recs[a] += 1
        with_any = sum(1 for r in rs if r["terms"])
        tok = sum(r["intent_tokens"] for r in rs)
        stats["by_corpus"][corp] = {
            "records": n, "records_with_term": with_any, "record_coverage_pct": _pct(with_any, n),
            "distinct_terms": len(recs), "occurrences": sum(occ.values()),
            "occurrences_per_100_intent_tokens": round(100 * sum(occ.values()) / tok, 2) if tok else None,
            "mean_terms_per_record": round(sum(len(r["terms"]) for r in rs) / n, 2),
            "area_coverage_pct": {a: _pct(area_recs.get(a, 0), n) for a in AREAS},
            "top_terms": recs.most_common(12),
        }
        for a in AREAS:
            area_rows.append({"corpus": corp, "area": a, "records": area_recs.get(a, 0), "pct": _pct(area_recs.get(a, 0), n)})
        for t in LEXICON:
            if recs.get(t.term_id):
                term_rows.append({"corpus": corp, "term_id": t.term_id, "area": t.area,
                                  "occurrences": occ[t.term_id], "records": recs[t.term_id],
                                  "record_pct": _pct(recs[t.term_id], n)})
    # slice coverage by training vocabulary
    refs = {"train:all": [r for r in v2 if r["partition"] == "train"],
            "train:finance": [r for r in v2 if r["pool"] in ("finance_sql.train", "finance_python.train")]}
    ref_terms = {k: {t for r in rs for t in r["terms"]} for k, rs in refs.items()}
    ref_words = {k: {w for r in rs for w in r["words"]} for k, rs in refs.items()}
    targets = [(f"slice:{s}", [r for r in v2 if s in r["slices"]]) for s in SLICE_ORDER]
    targets += [(g, groups[g]) for g in ("general_sql.validation", "general_python.validation",
                                         "finance_sql.validation", "finance_python.validation") if g in groups]
    for name, rs in targets:
        terms = Counter()
        words = Counter()
        for r in rs:
            terms.update(r["terms"])
            words.update(r["words"])
        for ref in refs:
            cov_t = [t for t in terms if t in ref_terms[ref]]
            cov_w = [w for w in words if w in ref_words[ref]]
            d = {"records": len(rs), "terms_used": len(terms), "terms_covered": len(cov_t),
                 "term_type_coverage_pct": _pct(len(cov_t), len(terms)),
                 "term_occurrence_coverage_pct": _pct(sum(terms[t] for t in cov_t), sum(terms.values())),
                 "uncovered_terms": sorted(t for t in terms if t not in ref_terms[ref]),
                 "word_types": len(words), "word_type_coverage_pct": _pct(len(cov_w), len(words)),
                 "word_token_coverage_pct": _pct(sum(words[w] for w in cov_w), sum(words.values()))}
            stats["slice_coverage"][f"{name}|{ref}"] = d
            cov_rows.append({"target": name, "reference": ref, **{k: (";".join(v) if isinstance(v, list) else v)
                                                                   for k, v in d.items()}})
    stats["reference_terms"] = {k: len(v) for k, v in ref_terms.items()}
    stats["reference_word_types"] = {k: len(v) for k, v in ref_words.items()}
    lex_rows = [{"term_id": t.term_id, "area": t.area, "label": t.label, "pattern": t.pattern} for t in LEXICON]
    return stats, {"terminology_lexicon": lex_rows, "terminology_by_corpus": term_rows,
                   "terminology_area_coverage": area_rows, "terminology_slice_coverage": cov_rows}


def _dim_value(r: Row, dim: str) -> str | None:
    if dim == "intent_tokens":
        return bin_label(r["intent_tokens"], INTENT_TOKEN_BINS)
    if dim == "code_tokens":
        return bin_label(r["code_tokens"], CODE_TOKEN_BINS)
    if dim == "operations":
        return bin_label(r["n_ops"], OPS_BINS)
    return r.get(dim)


DIVERGENCE_DIMS = [("category", None), ("difficulty", None), ("style", None), ("domain", None), ("language", None),
                   ("intent_tokens", None), ("code_tokens", "sql"), ("code_tokens", "python"),
                   ("operations", "sql"), ("operations", "python")]


def compute_divergence(v2: list[Row], groups: Mapping[str, list[Row]]) -> tuple[dict, list[dict]]:
    fin_train = [r for r in v2 if r["pool"] in ("finance_sql.train", "finance_python.train")]
    syn_train = [r for r in fin_train if r["source"] == "synthetic_v2"]
    pairs: list[tuple[str, list[Row], str, list[Row]]] = []
    for p in ("general_sql", "general_python", "finance_sql", "finance_python"):
        if f"{p}.validation" in groups:
            pairs.append((f"{p}.validation", groups[f"{p}.validation"], f"{p}.train", groups[f"{p}.train"]))
    for s in SLICE_ORDER:
        rs = [r for r in v2 if s in r["slices"]]
        pairs.append((f"slice:{s}", rs, "train:finance", fin_train))
        pairs.append((f"slice:{s}", rs, "train:synthetic", syn_train))
    stats: dict[str, dict] = {}
    table = []
    for tname, trs, rname, rrs in pairs:
        d = {}
        for dim, lang in DIVERGENCE_DIMS:
            a = [r for r in trs if lang is None or r["language"] == lang]
            b = [r for r in rrs if lang is None or r["language"] == lang]
            if not a or not b:
                continue
            ca = Counter(str(_dim_value(r, dim)) for r in a)
            cb = Counter(str(_dim_value(r, dim)) for r in b)
            key = dim if lang is None else f"{dim}:{lang}"
            d[key] = round(jensen_shannon(ca, cb), 4)
            table.append({"target": tname, "reference": rname, "dimension": key, "jsd": d[key],
                          "target_n": len(a), "reference_n": len(b)})
        stats[f"{tname}|{rname}"] = d
    return stats, table


def compute_style(groups: Mapping[str, list[Row]], v2: Sequence[Row] = ()) -> tuple[dict, dict[str, list[dict]]]:
    """Intent ``style`` and ``ambiguity`` label distributions per pool/view, plus a per-source
    style × ambiguity cross-tabulation (which sources carry which labels)."""
    st_s, st_t = _dist_table(groups, GROUP_ORDER, "style", STYLES)
    am_s, am_t = _dist_table(groups, GROUP_ORDER, "ambiguity", AMBIGUITY)
    by_src: dict[str, dict[str, dict[str, int]]] = {}
    xt = []
    for src in SOURCE_ORDER:
        rs = [r for r in v2 if r["source"] == src]
        if not rs:
            continue
        c = Counter((r["style"], r["ambiguity"]) for r in rs)
        by_src[src] = {"style": dict(Counter(r["style"] for r in rs)),
                       "ambiguity": dict(Counter(r["ambiguity"] for r in rs))}
        for (sty, amb), n in sorted(c.items()):
            xt.append({"source": src, "style": sty, "ambiguity": amb, "records": n})
    return ({"style": st_s, "ambiguity": am_s, "by_source": by_src},
            {"intent_style_by_group": st_t, "ambiguity_by_group": am_t, "style_ambiguity_by_source": xt})


def _v1_fixture_schema(root: Path) -> dict:
    db = root / "data" / "raw" / "finance_fixture.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        cols = pk = fk = 0
        types: Counter[str] = Counter()
        for t in tabs:
            info = con.execute(f'PRAGMA table_info("{t}")').fetchall()
            cols += len(info)
            types.update(str(r[2]) for r in info)
            pk += sum(1 for r in info if r[5])
            fk += len(con.execute(f'PRAGMA foreign_key_list("{t}")').fetchall())
    finally:
        con.close()
    return {"tables": len(tabs), "columns": cols, "declared_types": dict(types), "pk_columns": pk, "fk_columns": fk,
            "typed_columns": sum(n for t, n in types.items() if t.upper() not in ("TEXT", "")),
            "_source": "data/raw/finance_fixture.db (PRAGMA table_info / foreign_key_list)"}


def _split_overlap(rows: list[Row], key: str) -> tuple[int, int]:
    train = {r[key] for r in rows if r["partition"] == "train"}
    test = [r for r in rows if r["partition"] == "test"]
    return sum(1 for r in test if r[key] in train), len(test)


def compute_v1_vs_v2(v1: list[Row], v2: list[Row], schema_stats: dict, root: Path) -> tuple[dict, list[dict]]:
    audit = read_json(root / "reports" / "phase1a" / "dataset_audit_report.json")
    v1_templates = len(audit["lineage"]["family_counts"])
    internal = [r for r in v2 if r["source"] in ("synthetic_v2", "paired")]
    fx = _v1_fixture_schema(root)
    rel = schema_stats["relational"]
    int_cols = sum(rel[s]["columns"] for s in ("synthetic_v2", "paired") if s in rel)
    int_typed = sum(rel[s]["typed_columns"] for s in ("synthetic_v2", "paired") if s in rel)
    int_pk = sum(rel[s]["pk_columns"] for s in ("synthetic_v2", "paired") if s in rel)
    int_fk = sum(rel[s]["fk_columns"] for s in ("synthetic_v2", "paired") if s in rel)

    def excess(rows: list[Row], key: Callable[[Row], Any]) -> tuple[int, float | None]:
        c = Counter(key(r) for r in rows)
        return len(rows) - len(c), _pct(len(rows) - len(c), len(rows))

    def per_family(rows: list[Row]) -> float:
        c = Counter((r["family"], r["language"]) for r in rows)
        return round(sum(c.values()) / len(c), 2) if c else 0.0

    v1_code_leak = _split_overlap(v1, "k_code_exact")
    v2_code_leak = _split_overlap(v2, "k_code_exact")
    v1_ps_leak = _split_overlap(v1, "k_prompt_schema")
    v2_ps_leak = _split_overlap(v2, "k_prompt_schema")
    gt = Counter(g for r in v2 for g in r["gt"])
    metrics = [
        ("records", len(v1), len(v2), "count"),
        ("SQL records", sum(r["language"] == "sql" for r in v1), sum(r["language"] == "sql" for r in v2), "count"),
        ("Python/Pandas records", sum(r["language"] == "python" for r in v1),
         sum(r["language"] == "python" for r in v2), "count"),
        ("financial-domain records", sum(r["financial"] for r in v1), sum(r["financial"] for r in v2), "count"),
        ("distinct domains", len({r["domain"] for r in v1}), len({r["domain"] for r in v2}), "count"),
        ("generator templates (internal)", v1_templates, len({r["template"] for r in internal}), "count"),
        ("distinct code shapes", len({r["k_code_shape"] for r in v1}), len({r["k_code_shape"] for r in v2}), "count"),
        ("duplicate excess on prompt_schema (%)", excess(v1, lambda r: r["k_prompt_schema"])[1],
         excess(v2, lambda r: r["k_prompt_schema"])[1], "pct"),
        ("duplicate excess on (language, code_norm, intent_norm) (%)",
         excess(v1, lambda r: (r["k_code_norm"], r["k_intent_norm"]))[1],
         excess(v2, lambda r: (r["k_code_norm"], r["k_intent_norm"]))[1], "pct"),
        ("test records with exact reference in train", f"{v1_code_leak[0]}/{v1_code_leak[1]}",
         f"{v2_code_leak[0]}/{v2_code_leak[1]}", "ratio"),
        ("test records with exact model input in train", f"{v1_ps_leak[0]}/{v1_ps_leak[1]}",
         f"{v2_ps_leak[0]}/{v2_ps_leak[1]}", "ratio"),
        ("held-out evaluation slices", 0, len(SLICE_ORDER), "count"),
        ("distinct schema contexts", len({r["k_schema"] for r in v1}), len({r["k_schema"] for r in v2}), "count"),
        ("typed (non-TEXT) columns, internal fixtures", f"{fx['typed_columns']}/{fx['columns']}",
         f"{int_typed}/{int_cols}", "ratio"),
        ("primary-key columns, internal fixtures", fx["pk_columns"], int_pk, "count"),
        ("foreign-key columns, internal fixtures", fx["fk_columns"], int_fk, "count"),
        ("intent variants per task family and language (internal)", per_family(v1), per_family(internal), "mean"),
        ("paraphrased intents (v1: rewritten_intent differs from intent; v2: internal non-formal variants)",
         sum(r.get("rewritten_differs", False) for r in v1),
         sum(1 for r in internal if r["style"] != "formal"), "count"),
        ("request styles", 1, len({r["style"] for r in v2}), "count"),
        ("tests per record (mean, all records)", round(sum(r["n_tests"] for r in v1) / len(v1), 2),
         round(sum(r["n_tests"] for r in v2) / len(v2), 2), "mean"),
        ("records with stored expected outputs", sum(r["n_expected"] > 0 for r in v1),
         sum(r["n_expected"] > 0 for r in v2), "count"),
        ("ground truth: independent_oracle tests", 0, gt.get("independent_oracle", 0), "count"),
        ("multi-operation share (%)", _pct(sum(r["complexity"] == "multi" for r in v1), len(v1)),
         _pct(sum(r["complexity"] == "multi" for r in v2), len(v2)), "pct"),
        ("multi-operation share, internal finance records (%)",
         _pct(sum(r["complexity"] == "multi" for r in v1), len(v1)),
         _pct(sum(r["complexity"] == "multi" for r in internal), len(internal)), "pct"),
        ("median operations per reference (internal finance records)",
         describe(r["n_ops"] for r in v1)["median"], describe(r["n_ops"] for r in internal)["median"], "median"),
    ]
    rows = [{"metric": m, "v1": a, "v2.0": b, "kind": k} for m, a, b, k in metrics]
    stats = {"rows": rows, "v1_fixture_schema": fx, "v1_templates_source": "reports/phase1a/dataset_audit_report.json"
             " (lineage.family_counts)", "v2_ground_truth_tests": dict(gt),
             "v2_internal_templates_by_source": {s: len({r["template"] for r in internal if r["source"] == s})
                                                 for s in ("synthetic_v2", "paired")},
             "v2_external_template_ids": len({r["template"] for r in v2 if r["source"] not in ("synthetic_v2", "paired")})}
    return stats, rows


def compute_crosschecks(v2: list[Row], root: Path) -> dict:
    """Recount totals and compare with FROZEN_MANIFEST.json and curation_summary.json."""
    man = read_json(root / "data" / "curated" / "v2.0" / "FROZEN_MANIFEST.json")
    cs = read_json(root / "reports" / "phase1e" / "curation_summary.json")
    pools = Counter(r["pool"] for r in v2)
    slices = Counter(s for r in v2 for s in r["slices"])
    man_slices = {k: len(v["records"]) for k, v in man["slices"].items()}
    checks = {
        "total_equals_manifest": len(v2) == man["counts"]["total"],
        "pools_equal_curation_summary": dict(sorted(pools.items())) == dict(sorted(cs["split"]["pools"].items())),
        "slices_equal_manifest": all(slices.get(k, 0) == n for k, n in man_slices.items()),
        "manifest_total": man["counts"]["total"], "recount_total": len(v2),
        "manifest_slices": man_slices, "recount_slices": dict(sorted(slices.items())),
        "content_sha256": man["content_sha256"],
    }
    return checks


# ---------------------------------------------------------------------------------------- figures
def _short(g: str) -> str:
    return (g.replace("general_", "gen_").replace("finance_", "fin_").replace(".validation", ".val")
            .replace("eval.", "").replace("slice.unseen_schema_all", "unseen_schema+FINCH")
            .replace("view.", ""))


def make_figures(stats: dict, v2: list[Row], v1: list[Row], fig: Path) -> list[dict]:
    figs: list[dict] = []

    def add(name: str, caption: str) -> None:
        figs.append({"file": f"figures/{name}", "caption": caption})

    comp = stats["composition"]["by_group"]
    pools = [g for g in GROUP_ORDER if g in comp]
    S.grouped_bar_chart({_short(g): {s: comp[g]["sources"].get(s, 0) for s in SOURCE_ORDER if comp[g]["sources"].get(s)}
                         for g in pools}, "Curated v2.0 records by pool/view and source", fig / "composition_by_pool_source.svg",
                        stacked=True, width=1000, ylabel="records")
    add("composition_by_pool_source.svg", "Records per pool and view, stacked by source")
    S.grouped_bar_chart({_short(g): {"SQL": comp[g]["sql"], "Python": comp[g]["python"]} for g in pools},
                        "SQL vs Python records per pool/view", fig / "language_by_pool.svg", width=1000, ylabel="records")
    add("language_by_pool.svg", "SQL and Python records per pool and view")
    bp = stats["composition"]["by_partition"]
    doms = sorted(stats["composition"]["by_domain"])
    S.grouped_bar_chart({p: {d: sum(1 for r in v2 if r["partition"] == p and r["domain"] == d) for d in doms}
                         for p in bp}, "Domain mix per partition", fig / "domain_by_partition.svg", stacked=True,
                        width=900, ylabel="records")
    add("domain_by_partition.svg", "Domain composition of train, validation and test partitions")
    cat = stats["tasks"]["task_category"]
    rows_ = [g for g in GROUP_ORDER if g in cat]
    S.heatmap([_short(g) for g in rows_], CATEGORIES,
              [[cat[g]["pct"].get(c, 0) or 0 for c in CATEGORIES] for g in rows_],
              "Task category share (%) per pool/view", fig / "task_category_heatmap.svg", fmt="{:.1f}")
    add("task_category_heatmap.svg", "Task-category distribution (% of records) per pool and view")
    dif = stats["tasks"]["difficulty"]
    rows_ = [g for g in GROUP_ORDER + V1_GROUPS if g in dif]
    S.grouped_bar_chart({_short(g): {d: dif[g]["pct"].get(d, 0) or 0 for d in DIFFICULTIES} for g in rows_},
                        "Difficulty share (%) per pool/view (and v1 splits)", fig / "difficulty_by_group.svg",
                        stacked=True, width=1060, ylabel="% of records")
    add("difficulty_by_group.svg", "Difficulty distribution per pool, view and v1 split")
    cx = stats["complexity"]["by_group"]
    rows_ = [g for g in GROUP_ORDER + V1_GROUPS if f"{g}|all" in cx]
    S.grouped_bar_chart({_short(g): {"simple (<=2 ops)": cx[f"{g}|all"]["simple_pct"],
                                     "multi-operation (>=3)": cx[f"{g}|all"]["multi_pct"]} for g in rows_},
                        "Simple vs multi-operation references (% of records)", fig / "complexity_simple_multi.svg",
                        stacked=True, width=1060, ylabel="% of records")
    add("complexity_simple_multi.svg", "Share of simple (≤2 operations) and multi-operation (≥3) references")
    prev = stats["complexity"]["sql_operation_prevalence"]
    rows_ = [g for g in GROUP_ORDER + V1_GROUPS if g in prev]
    S.heatmap([_short(g) for g in rows_], list(SQL_OPERATIONS),
              [[prev[g][op] or 0 for op in SQL_OPERATIONS] for g in rows_],
              "SQL operation prevalence (% of SQL records containing the operation)",
              fig / "sql_operation_prevalence.svg", fmt="{:.0f}")
    add("sql_operation_prevalence.svg", "Prevalence of SQL operations per pool/view (% of SQL records)")
    po = stats["complexity"]["pandas_operations"]
    top: Counter[str] = Counter()
    for s in ("synthetic_v2", "paired"):
        for k, v in po.get(s, {}).get("top", []):
            top[k] += v
    S.bar_chart(dict(top.most_common(25)), "Most frequent Pandas operations in internal finance references",
                fig / "pandas_operations_internal.svg", xlabel="occurrences")
    add("pandas_operations_internal.svg", "Top Pandas operations (synthetic v2 + paired references)")
    for lang, title in (("sql", "SQL"), ("python", "Python/Pandas")):
        vals = [r["n_ops"] for r in v2 if r["language"] == lang]
        S.histogram(vals, f"Operation count per {title} reference (curated v2.0)", fig / f"ops_hist_{lang}.svg",
                    bins=min(40, max(vals) + 1), xlabel="operations", log_y=True)
        add(f"ops_hist_{lang}.svg", f"Distribution of operation counts, {title} references (log count)")
    lg = stats["lengths"]["by_group"]
    for m, title in (("intent_tokens", "Intent length"), ("schema_tokens", "Schema-context length"),
                     ("code_tokens", "Reference code length")):
        data = {}
        for g in GROUP_ORDER + V1_GROUPS:
            ent = {}
            for lang in ("sql", "python"):
                k = f"{g}|{lang}|{m}"
                if k in lg:
                    ent[f"{lang} median"] = lg[k]["median"]
                    ent[f"{lang} p90"] = lg[k]["p90"]
            if ent:
                data[_short(g)] = ent
        S.grouped_bar_chart(data, f"{title} (tokens): median and p90 per pool/view", fig / f"{m}_by_group.svg",
                            width=1200, ylabel="tokens")
        add(f"{m}_by_group.svg", f"{title} in tokens (median, p90) per pool, view and language")
    S.histogram([r["intent_tokens"] for r in v2], "Intent tokens, all curated v2.0 records",
                fig / "intent_tokens_hist.svg", bins=50, xlabel="tokens", log_y=True)
    add("intent_tokens_hist.svg", "Intent length distribution, all curated records (log count)")
    S.histogram([r["schema_tokens"] for r in v2 if r["schema_kind"] == "relational"],
                "Schema-context tokens, records with relational schemas", fig / "schema_tokens_hist.svg", bins=50,
                xlabel="tokens", log_y=True)
    add("schema_tokens_hist.svg", "Schema-context length distribution, relational-schema records (log count)")
    rel = stats["schema"]["databases"]["relational"]
    S.grouped_bar_chart({s: {"tables/DB (mean)": rel[s]["tables_per_db"]["mean"],
                             "columns/table": rel[s]["columns_per_table_all"],
                             "FK columns/DB (mean)": rel[s]["fk_columns_per_db"]["mean"],
                             "join edges/DB (mean)": rel[s]["join_edges_per_db"]["mean"]} for s in rel},
                        "Schema size per relational source", fig / "schema_size_by_source.svg", width=900)
    add("schema_size_by_source.svg", "Tables per database, columns per table, FK columns and join edges by source")
    types = sorted({t for s in rel for t in rel[s]["logical_types"]})
    S.heatmap(list(rel), types, [[_pct(rel[s]["logical_types"].get(t, 0), rel[s]["columns"]) or 0 for t in types]
                                 for s in rel], "Column logical types (% of columns) per source",
              fig / "logical_types_by_source.svg", fmt="{:.1f}")
    add("logical_types_by_source.svg", "Logical column types (% of database columns) per relational source")
    add_c: Counter[str] = Counter()
    for s in ("synthetic_v2", "paired"):
        add_c.update(rel.get(s, {}).get("additivity", {}))
    S.bar_chart(dict(add_c.most_common()), "Additivity labels of internal schema columns",
                fig / "additivity_internal.svg", xlabel="columns")
    add("additivity_internal.svg", "Additivity of internal (synthetic + paired) schema columns")
    q = stats["quality"]["by_source"]
    stages = ["ingest_raw", "loaded_1e", "gate_failures", "cross_source_removed", "conflicting_label_removed",
              "exact_duplicates_removed", "quota_not_sampled", "leakage_resolution_removed", "curated"]
    S.heatmap([r["source"] for r in q], stages, [[r[s] if r[s] is not None else 0 for s in stages] for r in q],
              "Quality funnel per source (records)", fig / "quality_funnel_heatmap.svg", width=980)
    add("quality_funnel_heatmap.svg", "Ingestion and curation funnel per source (records removed at each stage)")
    rc = stats["quality"]["gate_outcomes_recomputed"]
    S.heatmap(GATES, OUTCOMES, [[rc[g].get(o, 0) for o in OUTCOMES] for g in GATES],
              "Quality-gate outcomes of the 26,573 curated records" if len(v2) == 26573 else
              f"Quality-gate outcomes of the {len(v2):,} curated records", fig / "gate_outcomes_heatmap.svg")
    add("gate_outcomes_heatmap.svg", "Gate × outcome counts for curated records")
    tb = stats["terminology"]["by_corpus"]
    corp = [c for c in CORPUS_ORDER if c in tb]
    S.bar_chart({c: tb[c]["record_coverage_pct"] for c in corp},
                "Records mentioning >= 1 financial term (%)", fig / "terminology_record_coverage.svg", xlabel="% records")
    add("terminology_record_coverage.svg", "Financial-terminology record coverage per corpus")
    S.heatmap(corp, list(AREAS), [[tb[c]["area_coverage_pct"][a] or 0 for a in AREAS] for c in corp],
              "Financial-term area coverage (% of records)", fig / "terminology_area_heatmap.svg", fmt="{:.1f}")
    add("terminology_area_heatmap.svg", "Share of records mentioning each terminology area, per corpus")
    internal_terms: Counter[str] = Counter()
    for r in v2:
        if r["source"] in ("synthetic_v2", "paired"):
            internal_terms.update(r["terms"].keys())
    S.bar_chart(dict(internal_terms.most_common(25)), "Most frequent financial terms, internal records",
                fig / "terminology_top_terms_internal.svg", xlabel="records")
    add("terminology_top_terms_internal.svg", "Top-25 lexicon terms in synthetic and paired intents (records)")
    sc = stats["terminology"]["slice_coverage"]
    S.grouped_bar_chart({s: {"term types covered by train (%)": sc[f"slice:{s}|train:all"]["term_type_coverage_pct"],
                             "word tokens covered by train (%)": sc[f"slice:{s}|train:all"]["word_token_coverage_pct"]}
                         for s in SLICE_ORDER}, "Evaluation-slice vocabulary covered by training intents",
                        fig / "slice_vocabulary_coverage.svg", width=900, ylabel="%")
    add("slice_vocabulary_coverage.svg", "Lexicon-term and word coverage of each evaluation slice by training intents")
    dv = stats["divergence"]
    dims = [f"{d}:{l}" if l else d for d, l in DIVERGENCE_DIMS]
    rows_ = [f"slice:{s}|train:finance" for s in SLICE_ORDER]
    S.heatmap([r.split("|")[0] for r in rows_], dims, [[dv[r].get(d) for d in dims] for r in rows_],
              "Jensen-Shannon divergence vs finance training pools", fig / "jsd_vs_finance_train.svg", fmt="{:.3f}",
              width=1000)
    add("jsd_vs_finance_train.svg", "JSD between each evaluation slice and the finance training pools")
    sty = stats["style"]["style"]
    rows_ = [g for g in GROUP_ORDER if g in sty and len(sty[g]["counts"]) > 1]
    S.grouped_bar_chart({_short(g): {s: sty[g]["pct"].get(s, 0) or 0 for s in STYLES} for g in rows_},
                        "Intent style (% of records) per pool/view with paraphrases", fig / "intent_style_by_group.svg",
                        stacked=True, width=1000, ylabel="% of records")
    add("intent_style_by_group.svg", "Request-style mix in pools and views that contain paraphrases")
    vv = {r["metric"]: r for r in stats["v1_vs_v2"]["rows"]}

    def _ratio(s: str) -> float:
        a, b = s.split("/")
        return round(100 * int(a) / int(b), 2) if int(b) else 0.0

    S.grouped_bar_chart({
        "dup. excess prompt_schema %": {"v1": vv["duplicate excess on prompt_schema (%)"]["v1"],
                                        "v2.0": vv["duplicate excess on prompt_schema (%)"]["v2.0"]},
        "test ref. in train %": {"v1": _ratio(vv["test records with exact reference in train"]["v1"]),
                                 "v2.0": _ratio(vv["test records with exact reference in train"]["v2.0"])},
        "typed columns %": {"v1": _ratio(vv["typed (non-TEXT) columns, internal fixtures"]["v1"]),
                            "v2.0": _ratio(vv["typed (non-TEXT) columns, internal fixtures"]["v2.0"])},
        "multi-operation %": {"v1": vv["multi-operation share (%)"]["v1"], "v2.0": vv["multi-operation share (%)"]["v2.0"]},
    }, "v1 vs curated v2.0: key quality indicators", fig / "v1_vs_v2.svg", width=820, ylabel="%")
    add("v1_vs_v2.svg", "v1 versus v2.0 on duplication, leakage, typing and complexity")
    return figs


# ---------------------------------------------------------------------------------------- driver
_TABLE_FIELDS: dict[str, list[str]] = {}


def _write_tables(tables: Mapping[str, list[dict]], out: Path) -> list[str]:
    names = []
    for name, rows in sorted(tables.items()):
        if not rows:
            continue
        fields: list[str] = []
        for r in rows:
            for k in r:
                if k not in fields:
                    fields.append(k)
        write_csv(out / "tables" / f"{name}.csv", rows, fields)
        names.append(f"tables/{name}.csv")
    return names


def compute(root: Path, *, rebuild_missing: bool = False) -> tuple[dict, dict[str, list[dict]], list[Row], list[Row]]:
    """Compute every statistic; returns ``(stats, tables, v2_rows, v1_rows)``."""
    t0 = time.time()
    warnings.simplefilter("ignore", SyntaxWarning)  # invalid escapes in third-party Python snippets
    v2 = load_v2_rows(rebuild_missing=rebuild_missing)
    v1 = load_v1_rows(root)
    groups = group_rows(v2 + v1)
    stats: dict[str, Any] = {}
    tables: dict[str, list[dict]] = {}
    stats["composition"], tables["composition"] = compute_composition(v2, groups)
    stats["composition"]["upstream_split_by_pool"], tables["upstream_split_by_pool"] = compute_source_splits(v2)
    stats["tasks"], t = compute_tasks(v2, groups)
    tables.update(t)
    stats["complexity"], t = compute_complexity(v2, groups)
    tables.update(t)
    stats["lengths"], tables["length_stats"] = compute_lengths(v2, groups)
    db_stats, tables["schema_databases"] = compute_schema_dbs(_iter_v2_records(rebuild_missing))
    train_dbs = {r["db_id"] for r in v2 + v1 if r["partition"] == "train"}
    rec_stats, tables["schema_by_group"] = compute_schema_records(groups, train_dbs)
    stats["schema"] = {"databases": db_stats, "by_group": rec_stats}
    stats["quality"], t = compute_quality(v2, groups, root)
    tables.update(t)
    by_corpus: dict[str, list[Row]] = defaultdict(list)
    for r in v2 + v1:
        by_corpus[_corpus(r)].append(r)
    stats["terminology"], t = compute_terminology(by_corpus, groups, v2)
    tables.update(t)
    stats["divergence"], tables["partition_divergence"] = compute_divergence(v2, groups)
    stats["style"], t = compute_style(groups, v2)
    tables.update(t)
    stats["v1_vs_v2"], tables["v1_vs_v2"] = compute_v1_vs_v2(v1, v2, db_stats, root)
    stats["crosschecks"] = compute_crosschecks(v2, root)
    stats["v1"] = {"records": len(v1), "by_split": dict(Counter(r["partition"] for r in v1)),
                   "task_types": dict(Counter(r["task_type"] for r in v1).most_common())}
    stats["runtime_s"] = round(time.time() - t0, 1)
    return stats, tables, v2, v1


def _inputs(root: Path) -> dict:
    man = read_json(root / "data" / "curated" / "v2.0" / "FROZEN_MANIFEST.json")
    return {"curated_dir": "data/curated/v2.0", "curated_version": man["curated_version"],
            "dataset_version": man["dataset_version"], "content_sha256": man["content_sha256"],
            "v1_corpus": "data/processed/fincode_all.jsonl",
            "v1_sha256": sha256_file(root / "data" / "processed" / "fincode_all.jsonl")}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 1F EDA of FinCodeSynth curated v2.0 (and v1).")
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root")
    parser.add_argument("--out", type=Path, default=Path("reports/phase1f"), help="output directory")
    parser.add_argument("--rebuild-external", action="store_true",
                        help="rebuild data/curated/v2.0/_external from data/interim if missing")
    parser.add_argument("--no-report", action="store_true", help="do not render EDA_Report.md")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    out = args.out if args.out.is_absolute() else root / args.out
    stats, tables, v2, v1 = compute(root, rebuild_missing=args.rebuild_external)
    stats["figures"] = make_figures(stats, v2, v1, out / "figures")
    stats["tables"] = _write_tables(tables, out)
    stats["inputs"] = _inputs(root)
    stats["environment"] = environment(None, root)
    stats["command"] = "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.eda.curated_eda"
    write_json(out / "eda_statistics.json", stats)
    if not args.no_report:
        from .eda_report import render
        write_text(out / "EDA_Report.md", render(stats))
    print(f"EDA: {len(v2):,} v2.0 records, {len(v1):,} v1 records; {len(stats['figures'])} figures, "
          f"{len(stats['tables'])} tables -> {out} ({stats['runtime_s']} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
