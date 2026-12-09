"""Leakage acceptance checks for deliverable 1E (DESIGN.md §8).

Independent of how the partitions were built, :func:`verify` recomputes, for every validation pool,
every evaluation slice and every view against every training pool (and, for evaluation slices,
also every validation pool):

* **exact keys** – shared ``prompt_schema``, ``code_exact``, ``code_norm`` and ``intent_norm`` digests;
* **near-duplicates** – intents with shingle Jaccard ≥ 0.9 (any schema, any language) and
  ``code_norm`` with Jaccard ≥ 0.9 (same language), via an LSH index per pool with exact confirmation;
* **level checks** – each slice is disjoint from the pool at the level it claims: task family and
  union-find group always, database/schema for ``unseen_schema``, ``external``, ``paired_real_world``
  and ``general_sql.validation``, template family for ``unseen_template``;
* **cross-language** – every task family's kept SQL and Python records share one partition.

Every row of ``reports/phase1e/leakage_report.csv`` must be 0; :func:`assert_clean` raises
:class:`LeakageError` (the CLI exits non-zero) if any prohibited overlap remains.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable, Mapping, Sequence

from .config import Config
from .items import Item
from .neardup import LshIndex

__all__ = ["CLAIMS", "LeakageError", "assert_clean", "slice_members", "verify"]

TRAIN_POOLS = ("general_sql.train", "general_python.train", "finance_sql.train", "finance_python.train")
VALIDATION_POOLS = ("general_sql.validation", "general_python.validation", "finance_sql.validation",
                    "finance_python.validation")
EVAL_SLICES = ("unseen_schema", "unseen_template", "in_distribution", "paired_real_world", "external",
               "paraphrase", "financial_edge_case")
CLAIMS = {
    "unseen_schema": ("family", "group", "schema"),
    "unseen_template": ("family", "group", "template"),
    "in_distribution": ("family", "group"),
    "paraphrase": ("family", "group"),
    "financial_edge_case": ("family", "group"),
    "paired_real_world": ("family", "group", "schema"),
    "external": ("family", "group", "schema"),
    "general_sql.validation": ("family", "group", "schema"),
    "general_python.validation": ("family", "group"),
    "finance_sql.validation": ("family", "group"),
    "finance_python.validation": ("family", "group"),
}
FIELDS = ["check", "key", "slice", "pool", "slice_records", "pool_records", "overlaps", "status"]


class LeakageError(RuntimeError):
    pass


def slice_members(items: Iterable[Item]) -> dict[str, list[Item]]:
    """``{slice_or_pool: [items]}`` for kept records: training/validation pools by ``Item.pool``,
    evaluation slices and views by ``Item.slices``."""
    out: dict[str, list[Item]] = defaultdict(list)
    for it in items:
        if not it.kept:
            continue
        if it.partition == "test":
            for s in it.slices:
                if s in EVAL_SLICES:
                    out[s].append(it)
        else:
            out[it.pool].append(it)
    return out


def _level_values(it: Item, level: str) -> list[str]:
    if level == "family":
        return [it.family]
    if level == "group":
        return [it.group or ""]
    if level == "schema":
        return [f"db:{it.db_id}", f"schema:{it.keys['schema_context']}"]
    if level == "template":
        return [it.template]
    raise ValueError(level)


def verify(items: Sequence[Item], cfg: Config) -> list[dict[str, Any]]:
    members = slice_members(items)
    keys = cfg.splits["leakage"]["exact_keys"]
    nd = cfg.splits["near_duplicates"]
    thr = cfg.splits["leakage"]["near_duplicate_intents"]["threshold"]
    kw = dict(k=nd["shingle_k"], num_perm=nd["num_perm"], bands=nd["bands"], seed=nd["minhash_seed"])
    rows: list[dict[str, Any]] = []
    slices = [s for s in VALIDATION_POOLS + EVAL_SLICES if members.get(s)]
    pools_for = {s: (TRAIN_POOLS if s in VALIDATION_POOLS else TRAIN_POOLS + VALIDATION_POOLS) for s in slices}
    pool_sets: dict[str, dict[str, set[str]]] = {}
    for p in TRAIN_POOLS + VALIDATION_POOLS:
        mem = members.get(p, [])
        sets: dict[str, set[str]] = {k: {it.keys[k] for it in mem} for k in keys}
        for level in ("family", "group", "schema", "template"):
            sets[level] = {v for it in mem for v in _level_values(it, level)}
        pool_sets[p] = sets
    # near-duplicate indexes, one per pool (intent: all languages; code: per language)
    nd_hits: dict[tuple[str, str], set[str]] = defaultdict(set)
    queries_int = {it.task_id: it.intent_text for s in slices for it in members[s]}
    queries_code = {lang: {it.task_id: it.code_text for s in slices for it in members[s] if it.language == lang}
                    for lang in ("sql", "python")}
    for p in TRAIN_POOLS + VALIDATION_POOLS:
        mem = members.get(p, [])
        if not mem:
            continue
        idx = LshIndex({it.task_id: it.intent_text for it in mem}, **kw)
        for qid, _, _ in idx.query_many(queries_int, thr):
            nd_hits[("intent_near_dup", p)].add(qid)
        for lang in ("sql", "python"):
            corpus = {it.task_id: it.code_text for it in mem if it.language == lang}
            if corpus and queries_code[lang]:
                for qid, _, _ in LshIndex(corpus, **kw).query_many(queries_code[lang], nd["threshold"]):
                    nd_hits[("code_near_dup", p)].add(qid)
    for s in slices:
        smem = members[s]
        for p in pools_for[s]:
            pmem = members.get(p, [])
            base = {"slice": s, "pool": p, "slice_records": len(smem), "pool_records": len(pmem)}
            for k in keys:
                n = sum(1 for it in smem if it.keys[k] in pool_sets[p][k])
                rows.append({"check": "exact_key", "key": k, **base, "overlaps": n})
            for chk in ("intent_near_dup", "code_near_dup"):
                hits = nd_hits.get((chk, p), set())
                n = sum(1 for it in smem if it.task_id in hits)
                rows.append({"check": "near_duplicate", "key": chk.replace("_near_dup", f"_jaccard>={thr}"), **base,
                             "overlaps": n})
            for level in CLAIMS.get(s, ("family", "group")):
                vals = {v for it in smem for v in _level_values(it, level)}
                n = len(vals & pool_sets[p][level])
                rows.append({"check": "level", "key": level, **base, "overlaps": n})
    # cross-language: every family in one partition
    fam_parts: dict[str, set[str]] = defaultdict(set)
    for it in items:
        if it.kept:
            fam_parts[it.family].add(it.partition or "")
    split_fams = sum(1 for v in fam_parts.values() if len(v) > 1)
    rows.append({"check": "level", "key": "cross_language_family_partition", "slice": "all", "pool": "all",
                 "slice_records": sum(1 for it in items if it.kept), "pool_records": len(fam_parts),
                 "overlaps": split_fams})
    for r in rows:
        r["status"] = "ok" if r["overlaps"] == 0 else "LEAK"
    return rows


def assert_clean(rows: Sequence[Mapping[str, Any]]) -> None:
    bad = [r for r in rows if r["overlaps"]]
    if bad:
        lines = [f"{r['check']}/{r['key']}: {r['slice']} vs {r['pool']} = {r['overlaps']}" for r in bad[:20]]
        raise LeakageError(f"{len(bad)} prohibited overlaps remain:\n  " + "\n  ".join(lines))
