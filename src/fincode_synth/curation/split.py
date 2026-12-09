"""Leakage-safe partitioning for deliverable 1E (DESIGN.md §8; parameters in ``configs/dataset_splits.yaml``).

Evaluation slices are carved **before** train/validation, at the level each slice claims:

* ``unseen_schema``   – whole synthetic databases (``ecommerce_orders``, ``receivables``); the FINCH
                         reserved databases (external) carry the tag too;
* ``external``        – DS-1000 Pandas and the reserved FINCH databases (BIRD-origin + Spider-test);
* ``paired_real_world`` – every paired (1D) record; never used for training;
* ``unseen_template`` – whole template *components* (templates connected through a shared group)
                         of the remaining synthetic databases, ~15 %, stratified by database, seeded;
* ``in_distribution`` – a group-level 80/10/10 train/validation/test split of the remaining synthetic
                         groups (record-count balanced, strata = database × category, round-robin), where
                         the largest group of every template stays in train, so the template is "seen";
* views: ``paraphrase`` (held-out records whose ``intent.style`` is not ``formal``) and
  ``financial_edge_case`` (held-out records tagged ``financial_edge_case`` by 1C/1D).

Training pools use the sources' own splits where they exist (Spider dev, CoNaLa curated test, MBPP
validation → validation) and a seeded group-level share for FINCH. A union-find group (see
:func:`.dedup.group`) is then placed in exactly one partition: the highest-priority partition
intended for any member (test > validation > train); lower-priority members are removed (the
training side loses). Finally near-duplicate intents (Jaccard ≥ 0.9, any schema, any language)
between test and validation/train and between validation and train are resolved by removing the
lower-priority record. Validation and evaluation partitions require a deterministic reference.
"""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..common.minhash import UnionFind
from .config import Config
from .gates import FAIL, allowed, violations
from .items import Item
from .neardup import cross_pairs

__all__ = ["PRIORITY", "assign", "exclude_failing", "mark_eval_intended"]

PRIORITY = {"test": 0, "validation": 1, "train": 2}
_ORDER = ("train", "validation", "test")


def _h(seed: int, *parts: str) -> str:
    return hashlib.sha256(":".join([str(seed), *parts]).encode("utf-8")).hexdigest()


def _kept(items: Iterable[Item]) -> list[Item]:
    return [it for it in items if it.kept]


def _leak(it: Item, reason: str) -> None:
    it.exclude("leakage", reason)
    it.gates["leakage_control"] = FAIL
    it.gate_notes["leakage_control"] = reason


# ------------------------------------------------------------------ fixed evaluation intents
def mark_eval_intended(items: Sequence[Item], cfg: Config) -> dict[str, int]:
    """Records whose partition is fixed by an attribute (source or database) are marked test before
    dedup, so dedup keeps the evaluation copy of any duplicate."""
    sl = cfg.splits["slices"]
    ext = sl["external"]
    reserved = set(ext["finch_reserved_dbs"])
    secondary = set(ext["finch_secondary_reserved_dbs"]) if ext.get("hold_out_secondary") else set()
    unseen = set(sl["unseen_schema"]["synthetic_dbs"])
    c: Counter = Counter()
    for it in items:
        slice_ = None
        if it.source == "paired":
            slice_ = "paired_real_world"
        elif it.source == "ds1000":
            slice_ = "external"
        elif it.source == "finch" and it.db_id in reserved | secondary:
            slice_ = "external"
            it.slices.add("finch_reserved" if it.db_id in reserved else "finch_secondary_reserved")
            if ext.get("tag_finch_reserved_unseen_schema"):
                it.slices.add("unseen_schema")
        elif it.source == "synthetic_v2" and it.db_id in unseen:
            slice_ = "unseen_schema"
        if slice_:
            it.eval_intended, it.intended, it.primary_slice = True, "test", slice_
            it.slices.add(slice_)
            c[slice_] += 1
    return dict(sorted(c.items()))


def exclude_failing(items: Sequence[Item], cfg: Config) -> dict[str, int]:
    """Exclude records whose gate outcomes their profile does not allow (deterministic is judged
    with the evaluation rule for evaluation-intended records, the training rule otherwise)."""
    c: Counter = Counter()
    for it in _kept(items):
        bad = violations(it, cfg.rules, "evaluation" if it.eval_intended else "training")
        if bad:
            it.exclude("gates", "gate:" + bad[0])
            c[f"{it.source}:{bad[0]}"] += 1
    return dict(sorted(c.items()))


# ------------------------------------------------------------------------------ helpers
def _balanced(groups: Sequence[tuple[str, tuple, int, bool]], fractions: Mapping[str, float], seed: int,
              tag: str) -> dict[str, str]:
    """Assign groups ``(gid, stratum, size, forced_train)`` to partitions. Strata are visited
    round-robin (each in seeded order); each free group goes to the partition with the largest
    record deficit ``fraction × (assigned + size) − assigned[p]`` (ties: train, validation, test)."""
    by_stratum: dict[tuple, list[tuple[str, int, bool]]] = defaultdict(list)
    for gid, stratum, size, forced in groups:
        by_stratum[stratum].append((gid, size, forced))
    queues = [sorted(v, key=lambda g: _h(seed, tag, g[0])) for _, v in sorted(by_stratum.items(), key=lambda kv: str(kv[0]))]
    order: list[tuple[str, int, bool]] = []
    while any(queues):
        for q in queues:
            if q:
                order.append(q.pop(0))
    parts = [p for p in _ORDER if p in fractions]
    counts = {p: 0 for p in parts}
    out: dict[str, str] = {}
    for gid, size, forced in order:
        if forced:
            p = "train"
        else:
            total = sum(counts.values()) + size
            p = max(parts, key=lambda q: (fractions[q] * total - counts[q], -parts.index(q)))
        counts[p] += size
        out[gid] = p
    return out


def _majority(values: Iterable[Any]) -> Any:
    c = Counter(values)
    return sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))[0][0]


# ------------------------------------------------------------------------------- assign
def assign(items: Sequence[Item], cfg: Config, log: Callable[[str], None] = print) -> dict[str, Any]:
    sp, sl, seed = cfg.splits, cfg.splits["slices"], cfg.seed
    rep: dict[str, Any] = {}
    kept = _kept(items)

    # A. source-defined partitions for the general pools
    for it in kept:
        if it.intended:
            continue
        val_parts = sp["pools"].get(it.source, {}).get("validation_partitions")
        if val_parts is not None:
            it.intended = "validation" if it.source_partition in val_parts else "train"

    # B. synthetic: unseen_template carve over template components
    syn = [it for it in kept if it.source == "synthetic_v2" and not it.intended]
    tuf = UnionFind(sorted({it.template for it in syn}))
    by_group_t: dict[str, set[str]] = defaultdict(set)
    for it in syn:
        by_group_t[it.group].add(it.template)
    for ts in by_group_t.values():
        ts = sorted(ts)
        for t in ts[1:]:
            tuf.union(ts[0], t)
    t_db = {it.template: it.db_id for it in syn}
    comps: dict[str, list[str]] = defaultdict(list)
    for t in sorted(t_db):
        comps[tuf.find(t)].append(t)
    comp_db = {root: _majority(t_db[t] for t in ts) for root, ts in comps.items()}
    per_db: dict[str, list[str]] = defaultdict(list)
    for root, db in comp_db.items():
        per_db[db].append(root)
    ut = sl["unseen_template"]
    total = round(float(ut["fraction_of_templates"]) * len(comps))
    quota = {db: total * len(v) / max(len(comps), 1) for db, v in per_db.items()}
    alloc = {db: int(q) for db, q in quota.items()}
    for db in sorted(quota, key=lambda d: (-(quota[d] - alloc[d]), d))[: max(total - sum(alloc.values()), 0)]:
        alloc[db] += 1
    for db in alloc:
        alloc[db] = max(alloc[db], 1) if per_db[db] else 0
    held_templates: dict[str, list[str]] = {}
    for db in sorted(per_db):
        chosen = sorted(per_db[db], key=lambda r: _h(seed, "unseen_template", r))[: alloc[db]]
        held_templates[db] = sorted(t for r in chosen for t in comps[r])
    held = {t for ts in held_templates.values() for t in ts}
    for it in syn:
        if it.template in held:
            it.intended, it.primary_slice = "test", "unseen_template"
            it.slices.add("unseen_template")
    rep["unseen_template"] = {"template_components": len(comps), "templates": len(t_db),
                              "multi_template_components": sum(1 for v in comps.values() if len(v) > 1),
                              "components_held_out": sum(alloc.values()), "templates_held_out": len(held),
                              "held_out_by_db": held_templates}

    # C. synthetic in-distribution split (group level)
    rest = [it for it in syn if not it.intended]
    g_items: dict[str, list[Item]] = defaultdict(list)
    for it in rest:
        g_items[it.group].append(it)
    idc = sl["in_distribution"]
    anchors: set[str] = set()
    if idc.get("keep_template_seen", True):
        t_groups: dict[str, list[str]] = defaultdict(list)
        for gid, mem in g_items.items():
            for t in {m.template for m in mem}:
                t_groups[t].append(gid)
        for t, gids in t_groups.items():
            anchors.add(sorted(gids, key=lambda g: (-len(g_items[g]), g))[0])
    spec = [(gid, tuple(_majority((getattr(m, "db_id"), getattr(m, "category")) for m in mem)),
             len(mem), gid in anchors) for gid, mem in sorted(g_items.items())]
    parts = _balanced(spec, idc["fractions"], seed, "in_distribution")
    for gid, mem in g_items.items():
        for m in mem:
            m.intended = parts[gid]
            if parts[gid] == "test":
                m.primary_slice = "in_distribution"
                m.slices.add("in_distribution")
    rep["in_distribution"] = {"groups": len(g_items), "anchor_groups": len(anchors),
                              "groups_by_partition": dict(sorted(Counter(parts.values()).items())),
                              "records_by_partition": dict(sorted(Counter(m.intended for m in rest).items()))}

    # D. FINCH outside the reserved databases: group-level validation share
    finch = [it for it in kept if it.source == "finch" and not it.intended]
    fg: dict[str, list[Item]] = defaultdict(list)
    for it in finch:
        fg[it.group].append(it)
    srcs_by_group: dict[str, set[str]] = defaultdict(set)
    for it in kept:
        if it.group:
            srcs_by_group[it.group].add(it.source)
    det_ok = set(allowed(cfg.rules, "finch", "deterministic", "evaluation"))
    frac = float(sp["pools"]["finch"]["validation_fraction"])
    fspec = []
    for gid, mem in sorted(fg.items()):
        eligible = srcs_by_group[gid] == {"finch"} and all(m.gates.get("deterministic") in det_ok for m in mem)
        fspec.append((gid, (_majority(m.db_id for m in mem),), len(mem), not eligible))
    fparts = _balanced(fspec, {"train": 1 - frac, "validation": frac}, seed, "finch_validation")
    for gid, mem in fg.items():
        for m in mem:
            m.intended = fparts[gid]
    rep["finch_pool"] = {"groups": len(fg), "eligible_groups": sum(1 for s in fspec if not s[3]),
                         "records_by_partition": dict(sorted(Counter(m.intended for m in finch).items()))}

    missing = [it.task_id for it in kept if not it.intended]
    if missing:
        raise RuntimeError(f"{len(missing)} records without an intended partition, e.g. {missing[:3]}")

    # E. validation / evaluation partitions require a deterministic reference
    c: Counter = Counter()
    for it in kept:
        if it.intended in ("validation", "test") and it.kept:
            if it.gates.get("deterministic") not in allowed(cfg.rules, it.source, "deterministic", "evaluation"):
                it.exclude("split", "gate:deterministic=fail (evaluation partition)")
                c[f"{it.source}:{it.intended}"] += 1
    rep["nondeterministic_excluded_from_evaluation"] = dict(sorted(c.items()))

    # F. a group lives in one partition: highest priority wins, lower-priority members removed
    kept = _kept(items)
    g_all: dict[str, list[Item]] = defaultdict(list)
    for it in kept:
        g_all[it.group].append(it)
    moved: Counter = Counter()
    for gid, mem in sorted(g_all.items()):
        best = min(mem, key=lambda m: (PRIORITY[m.intended], m.task_id))
        for m in mem:
            if PRIORITY[m.intended] > PRIORITY[best.intended]:
                _leak(m, f"leakage:group_shared_with_{best.intended}:{best.task_id}")
                moved[f"{m.source}:{m.intended}->{best.intended}"] += 1
    rep["group_resolution_removed"] = dict(sorted(moved.items()))
    for it in _kept(items):
        it.partition = it.intended

    # G. near-duplicate intents across schemas/languages: remove the lower-priority record
    nd = cfg.splits["near_duplicates"]
    lk = cfg.splits["leakage"]["near_duplicate_intents"]
    kw = dict(k=nd["shingle_k"], num_perm=nd["num_perm"], bands=nd["bands"], seed=nd["minhash_seed"])
    nd_removed: Counter = Counter()
    for high, lows in (("test", ("validation", "train")), ("validation", ("train",))):
        kept = _kept(items)
        q = {it.task_id: it.intent_text for it in kept if it.partition == high}
        corpus = {it.task_id: it.intent_text for it in kept if it.partition in lows}
        by_id = {it.task_id: it for it in kept}
        for qid, cid, j in cross_pairs(q, corpus, threshold=lk["threshold"], **kw):
            low = by_id[cid]
            if low.kept:
                _leak(low, f"leakage:near_dup_intent_with:{qid}")
                nd_removed[f"{low.source}:{low.partition}<-{by_id[qid].source}:{high}"] += 1
    rep["near_dup_intent_removed"] = dict(sorted(nd_removed.items()))

    # H. pools, primary slices and views
    views = sl["paraphrase"]
    for it in _kept(items):
        if it.partition == "test":
            it.pool = f"eval.{it.primary_slice}"
            if it.primary_slice in views["base_slices"] or "unseen_schema" in it.slices:
                if it.style != views["exclude_style"]:
                    it.slices.add("paraphrase")
            if sl["financial_edge_case"]["tag"] in it.edge_tags:
                it.slices.add("financial_edge_case")
        else:
            corpus = it.corpus if it.corpus in ("general_sql", "general_python", "finance_sql", "finance_python") \
                else f"other_{it.corpus}"
            it.pool = f"{corpus}.{it.partition}"
    rep["pools"] = dict(sorted(Counter(it.pool for it in _kept(items)).items()))
    log(f"[split] pools: {rep['pools']}")
    return rep
