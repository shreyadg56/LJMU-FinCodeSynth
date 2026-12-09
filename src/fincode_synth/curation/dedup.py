"""Deduplication and leakage-safe grouping for deliverable 1E (DESIGN.md §4, §8).

Stages, applied in this order to records that passed the quality gates (``configs/dataset_splits.yaml``):

1. :func:`cross_source` – scoping rule from 1B: the 22 Spider databases that FINCH treats as financial
   belong to the finance corpus; their Spider train/dev copies are dropped from ``general_sql``.
2. :func:`conflicts` – conflicting labels: records with the same model input (language, schema,
   normalised intent) but different ``code_norm``. Policy ``majority`` keeps the strict-majority
   ``code_norm`` (counted over raw records, i.e. how often annotators wrote it) and drops the other
   variants; without a strict majority the whole group is dropped. Groups that contain a record
   intended for evaluation are dropped entirely (``eval_policy: drop_all``).
3. :func:`exact` – exact duplicates on (language, ``code_norm``, ``intent_norm``) within and across
   sources; one canonical representative is kept (evaluation-intended first, then source priority,
   then a deterministic reference, then the lowest ``task_id``).
4. :func:`quotas` – the configured BookSQL sample (skeleton-stratified with every skeleton
   represented, deterministic questions first). Applied before near-duplicate linking: records
   outside the sample are in no pool, so they cannot leak, and linking all 37k de-duplicated
   BookSQL queries is quadratic in the large LSH buckets of templated SQL.
5. :func:`group` – the partitioning unit: task families merged by union-find over shared
   ``code_norm``, shared ``prompt_schema``, near-duplicate intents (Jaccard ≥ 0.9 within one schema/db)
   and near-duplicate ``code_norm`` (Jaccard ≥ 0.9 within one language, across all sources).
   Near-duplicates are *merged*, not dropped, so they can never straddle a partition boundary.

Every exclusion sets ``Item.excluded`` (reason) and the ``duplicate_control`` gate to ``fail``.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from typing import Any, Callable, Iterable, Sequence

from ..common.minhash import UnionFind
from .config import Config
from .gates import FAIL, PASS
from .items import Item
from .neardup import link_components

__all__ = ["conflicts", "cross_source", "exact", "group", "quotas", "representative_key"]


def _kept(items: Iterable[Item]) -> list[Item]:
    return [it for it in items if it.kept]


def _drop(it: Item, stage: str, reason: str) -> None:
    it.exclude(stage, reason)
    it.gates["duplicate_control"] = FAIL
    it.gate_notes["duplicate_control"] = reason


def representative_key(cfg: Config) -> Callable[[Item], tuple]:
    prio = {s: i for i, s in enumerate(cfg.splits["dedup"]["source_priority"])}
    return lambda it: (not it.eval_intended, prio.get(it.source, len(prio)),
                       it.gates.get("deterministic") != PASS, it.task_id)


# ------------------------------------------------------------------------------- 1 scoping
def cross_source(items: Sequence[Item], cfg: Config) -> dict[str, Any]:
    out: Counter = Counter()
    if not cfg.splits["dedup"]["cross_source"].get("drop_spider_on_finch_financial_db"):
        return {}
    for it in _kept(items):
        if it.source == "spider" and "finch_financial_db" in it.flags:
            it.exclude("cross_source", "cross_source:spider_on_finch_financial_db")
            it.gates["duplicate_control"] = FAIL
            it.gate_notes["duplicate_control"] = "database assigned to finance_sql (FINCH keeps its copy)"
            out[f"Spider-{it.source_partition}"] += 1
    return {"spider_on_finch_financial_db": dict(sorted(out.items())), "total": sum(out.values())}


# ---------------------------------------------------------------------------- 2 conflicts
def conflicts(items: Sequence[Item], cfg: Config) -> dict[str, Any]:
    ccfg = cfg.splits["dedup"]["conflict"]
    rk = representative_key(cfg)
    groups: dict[tuple, list[Item]] = defaultdict(list)
    for it in _kept(items):
        groups[(it.language, it.keys["schema_context"], it.keys["intent_norm"])].append(it)
    rep: Counter = Counter()
    by_source: Counter = Counter()
    for key in sorted(groups):
        members = groups[key]
        codes = Counter(m.keys["code_norm"] for m in members)
        if len(codes) < 2:
            continue
        rep["groups"] += 1
        rep["records"] += len(members)
        for m in members:
            by_source[m.source] += 1
        if ccfg.get("eval_policy") == "drop_all" and any(m.eval_intended for m in members):
            for m in members:
                _drop(m, "conflict", "conflict:eval_drop_all")
            rep["dropped_eval_groups"] += 1
            continue
        top, top_n = sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        srcs = {m.source for m in members}
        tie = ccfg.get("tie_policy", "drop_all")
        if len(srcs) == 1:
            tie = (ccfg.get("tie_policy_by_source") or {}).get(next(iter(srcs)), tie)
        if ccfg.get("policy") == "majority" and top_n * 2 > len(members):
            rep["majority_groups"] += 1
            for m in members:
                if m.keys["code_norm"] != top:
                    _drop(m, "conflict", "conflict:minority_label")
                    rep["dropped_minority"] += 1
        elif tie == "keep_representative":
            rep["representative_groups"] += 1
            keep = sorted(members, key=rk)[0]
            for m in members:
                if m.keys["code_norm"] != keep.keys["code_norm"]:
                    _drop(m, "conflict", f"conflict:alternative_label_of:{keep.task_id}")
                    rep["dropped_alternative"] += 1
        else:
            rep["no_majority_groups"] += 1
            for m in members:
                _drop(m, "conflict", "conflict:no_majority")
                rep["dropped_no_majority"] += 1
    return {**dict(sorted(rep.items())), "records_by_source": dict(sorted(by_source.items())),
            "key": ccfg["key"], "policy": ccfg["policy"], "eval_policy": ccfg.get("eval_policy")}


# -------------------------------------------------------------------------- 3 exact dedup
def exact(items: Sequence[Item], cfg: Config) -> dict[str, Any]:
    fields = cfg.splits["dedup"]["exact_key"]
    rk = representative_key(cfg)
    groups: dict[tuple, list[Item]] = defaultdict(list)
    for it in _kept(items):
        groups[tuple(it.language if f == "language" else it.keys[f] for f in fields)].append(it)
    exempt = set(cfg.splits["dedup"].get("exempt_within_source") or ())
    rep: Counter = Counter()
    pairs: Counter = Counter()
    kept_dups: list[list[str]] = []
    for key in sorted(groups):
        members = groups[key]
        if len(members) < 2:
            continue
        members.sort(key=rk)
        keep = members[0]
        rep["duplicate_groups"] += 1
        srcs = {m.source for m in members}
        if len(srcs) > 1:
            rep["cross_source_groups"] += 1
        if srcs <= exempt and len(srcs) == 1:
            rep["exempt_groups"] += 1
            kept_dups.append([m.task_id for m in members])
            continue
        for m in members[1:]:
            if m.source in exempt and keep.source == m.source:
                continue
            _drop(m, "exact", f"duplicate:exact_of:{keep.task_id}")
            rep["dropped"] += 1
            pairs[f"{m.origin} -> kept {keep.origin}"] += 1
    return {**dict(sorted(rep.items())), "key": fields, "dropped_by_origin": dict(sorted(pairs.items())),
            "exempt_within_source": sorted(exempt), "exempt_duplicates_kept": kept_dups}


# ------------------------------------------------------------------------------- 4 quotas
def stratified_sample(items: Sequence[Item], key: Callable[[Item], Any], n: int, seed: int,
                      min_per_stratum: int = 1) -> list[Item]:
    """Seeded stratified sample of ``n`` items: every stratum first receives ``min_per_stratum``
    items (when ``n`` allows), the remaining seats are allocated proportionally to the remaining
    stratum sizes (largest remainder, ties by stratum name) and drawn with ``random.Random(seed)``
    inside each stratum (items sorted by ``task_id`` first)."""
    import random

    if n >= len(items):
        return list(items)
    strata: dict[str, list[Item]] = defaultdict(list)
    for it in sorted(items, key=lambda x: x.task_id):
        strata[str(key(it))].append(it)
    names = sorted(strata)
    alloc = {s: 0 for s in names}
    if min_per_stratum and n >= len(names) * min_per_stratum:
        for s in names:
            alloc[s] = min(min_per_stratum, len(strata[s]))
    left = n - sum(alloc.values())
    room = {s: len(strata[s]) - alloc[s] for s in names}
    total_room = sum(room.values())
    if left > 0 and total_room > 0:
        quota = {s: left * room[s] / total_room for s in names}
        extra = {s: min(int(quota[s]), room[s]) for s in names}
        rest = left - sum(extra.values())
        for s in sorted(names, key=lambda s: (-(quota[s] - int(quota[s])), s)):
            if rest <= 0:
                break
            if extra[s] < room[s]:
                extra[s] += 1
                rest -= 1
        for s in names:
            alloc[s] += extra[s]
    rng = random.Random(seed)
    out: list[Item] = []
    for s in names:
        out.extend(rng.sample(strata[s], alloc[s]))
    return sorted(out, key=lambda x: x.task_id)


def quotas(items: Sequence[Item], cfg: Config) -> dict[str, Any]:
    out: dict[str, Any] = {}
    seed = cfg.seed
    q = cfg.splits.get("quotas", {}).get("booksql")
    if q and q.get("n") is not None:
        pool = sorted((it for it in _kept(items) if it.source == "finch" and it.origin == "BookSQL"
                       and not it.eval_intended), key=lambda it: it.task_id)
        n = int(q["n"])
        det = [it for it in pool if it.gates.get("deterministic") == PASS]
        nondet = [it for it in pool if it.gates.get("deterministic") != PASS]
        key = (lambda it: it.template) if q.get("stratify_by") == "template_family_id" else (lambda it: it.db_id)
        mps = int(q.get("min_per_stratum", 1))
        cover: list[Item] = []
        if q.get("prefer_deterministic", True):
            if q.get("cover_all_strata", False):
                # 1) structural coverage: min_per_stratum rows of EVERY stratum of the pool, deterministic
                #    rows first within a stratum (strata that only exist with CURRENT_DATE contribute a
                #    flagged non-deterministic row); 2) remaining seats from deterministic rows, stratified.
                import random

                rng = random.Random(seed + 3)
                strata: dict[str, list[Item]] = defaultdict(list)
                for it in pool:
                    strata[str(key(it))].append(it)
                for s in sorted(strata):
                    members = strata[s]
                    d = [m for m in members if m.gates.get("deterministic") == PASS]
                    nd = [m for m in members if m.gates.get("deterministic") != PASS]
                    take = rng.sample(d, min(mps, len(d)))
                    if len(take) < mps:
                        take += rng.sample(nd, min(mps - len(take), len(nd)))
                    cover.extend(take)
                cover = sorted(cover, key=lambda it: it.task_id)[:n]
            taken = {it.task_id for it in cover}
            rest_det = [it for it in det if it.task_id not in taken]
            rest_nondet = [it for it in nondet if it.task_id not in taken]
            fill_mps = 0 if cover else mps
            chosen = cover + stratified_sample(rest_det, key, min(n - len(cover), len(rest_det)), seed, fill_mps)
            if len(chosen) < n:
                chosen += stratified_sample(rest_nondet, key, min(n - len(chosen), len(rest_nondet)), seed + 1,
                                            fill_mps)
        else:
            chosen = stratified_sample(pool, key, min(n, len(pool)), seed, mps)
        ids = {it.task_id for it in chosen}
        for it in pool:
            if it.task_id not in ids:
                it.exclude("quota", "quota:booksql_not_sampled")
        out["booksql"] = {"available_after_dedup": len(pool), "deterministic_available": len(det),
                          "nondeterministic_available": len(nondet), "quota": n, "sampled": len(chosen),
                          "sampled_deterministic": sum(1 for it in chosen if it.gates.get("deterministic") == PASS),
                          "strata_sampled": len({key(it) for it in chosen}), "strata_available": len({key(it) for it in pool}),
                          "strata_deterministic_available": len({key(it) for it in det}),
                          "coverage_rows": len(cover),
                          "coverage_rows_nondeterministic": sum(1 for it in cover
                                                                if it.gates.get("deterministic") != PASS),
                          "cover_all_strata": bool(q.get("cover_all_strata", False)),
                          "stratify_by": q.get("stratify_by"), "seed": seed}
    sq = cfg.splits.get("quotas", {}).get("spider_train")
    if sq is not None:
        pool = sorted((it for it in _kept(items) if it.source == "spider" and it.source_partition == "train"),
                      key=lambda it: it.task_id)
        chosen = {it.task_id for it in stratified_sample(pool, lambda it: it.db_id, min(int(sq), len(pool)), seed + 2)}
        for it in pool:
            if it.task_id not in chosen:
                it.exclude("quota", "quota:spider_not_sampled")
        out["spider_train"] = {"available": len(pool), "quota": int(sq), "sampled": len(chosen)}
    else:
        out["spider_train"] = {"quota": None, "note": "all Spider train records kept"}
    return out


# ------------------------------------------------------------------------------- 5 groups
def group(items: Sequence[Item], cfg: Config, log: Callable[[str], None] = print) -> dict[str, Any]:
    """Union-find over task families (see module docstring); sets ``Item.group`` for kept records."""
    nd = cfg.splits["near_duplicates"]
    kw = dict(threshold=nd["threshold"], k=nd["shingle_k"], num_perm=nd["num_perm"], bands=nd["bands"],
              seed=nd["minhash_seed"], est_margin=nd["est_margin"])
    kept = sorted(_kept(items), key=lambda it: it.task_id)
    by_tid = {it.task_id: it for it in kept}
    uf = UnionFind(sorted({it.family for it in kept}))
    node_of = {it.task_id: it.family for it in kept}
    rep: dict[str, Any] = {"families": len(uf.parent), "records": len(kept)}
    for keyname in ("code_norm", "prompt_schema"):
        by: dict[str, list[str]] = defaultdict(list)
        for it in kept:
            by[it.keys[keyname]].append(it.family)
        merges = 0
        for fams in by.values():
            for f in fams[1:]:
                if uf.find(f) != uf.find(fams[0]):
                    uf.union(fams[0], f)
                    merges += 1
        rep[f"exact_{keyname}_merges"] = merges
    t0 = time.time()
    by_db: dict[str, dict[str, str]] = defaultdict(dict)
    for it in kept:
        by_db[it.db_id][it.task_id] = it.intent_text
    intent_links = []
    for db in sorted(by_db):
        intent_links += link_components(by_db[db], uf, node_of=node_of, **kw)
    t1 = time.time()
    code_links = []
    for lang in ("python", "sql"):
        code_links += link_components({it.task_id: it.code_text for it in kept if it.language == lang}, uf,
                                      node_of=node_of, **kw)
    t2 = time.time()
    log(f"[group] intent links {len(intent_links)} ({t1 - t0:.1f}s), code links {len(code_links)} ({t2 - t1:.1f}s)")

    def pair_counts(links: Sequence[tuple]) -> dict[str, int]:
        c: Counter = Counter()
        for a, b, _ in links:
            sa, sb = sorted((by_tid[a].source, by_tid[b].source))
            c[f"{sa}|{sb}"] += 1
        return dict(sorted(c.items()))

    rep["near_duplicate_intent_links"] = len(intent_links)
    rep["near_duplicate_code_links"] = len(code_links)
    rep["intent_links_by_source_pair"] = pair_counts(intent_links)
    rep["code_links_by_source_pair"] = pair_counts(code_links)
    for it in kept:
        it.group = uf.find(it.family)
    members: dict[str, set[str]] = defaultdict(set)
    gsrc: dict[str, set[str]] = defaultdict(set)
    for it in kept:
        members[it.group].add(it.family)
        gsrc[it.group].add(it.source)
    sizes = Counter(len(v) for v in members.values())
    rep["groups"] = len(members)
    rep["multi_family_groups"] = sum(1 for v in members.values() if len(v) > 1)
    rep["families_in_multi_family_groups"] = sum(len(v) for v in members.values() if len(v) > 1)
    rep["max_families_per_group"] = max(sizes) if sizes else 0
    rep["cross_source_groups"] = sum(1 for v in gsrc.values() if len(v) > 1)
    rep["parameters"] = dict(nd)
    rep["seconds"] = {"intent": round(t1 - t0, 1), "code": round(t2 - t1, 1)}
    return rep
