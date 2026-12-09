"""Scalable near-duplicate linking for 1E (DESIGN.md §4 definition, §8 grouping).

The definition is the one in ``common.minhash``: character 5-gram shingles, 128 MinHash
permutations, LSH banding (32 bands × 4 rows) for candidate generation, and every link confirmed by
the **exact** shingle Jaccard (≥ threshold). Only the candidate enumeration differs:
``common.minhash.near_duplicate_pairs`` enumerates *all* pairs inside every LSH bucket, which is
quadratic for templated corpora (BookSQL has buckets with thousands of near-identical texts). For
partitioning we need the *connected components* of the near-duplicate graph, not every edge, so
:func:`link_components` skips a candidate pair whenever both ends are already in the same
union-find component, and screens candidates in a vectorised way before the exact check: the
MinHash Jaccard estimate must be ≥ ``threshold − est_margin`` (default margin 0.15, more than five
standard deviations of the 128-permutation estimator at J = 0.9, so recall loss is negligible) and
the size bound ``min(|A|,|B|)/max(|A|,|B|) ≥ threshold`` must hold (an exact upper bound on J).
Precision is unaffected: every link is still confirmed by exact Jaccard. Components equal those of
the confirmed pair graph (an edge is only skipped when it cannot change connectivity); the
returned edge list is a spanning forest.

:func:`cross_pairs` answers the leakage question "which corpus texts are near-duplicates of each
query text" with an LSH index over the corpus and exact Jaccard confirmation of every candidate,
returning *all* confirmed (query, corpus) pairs.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Hashable, Iterable, Mapping, Sequence

import numpy as np

from ..common import minhash

__all__ = ["LshIndex", "cross_pairs", "link_components"]


def _signatures(texts: Sequence[str], k: int, num_perm: int, seed: int) -> tuple[list[frozenset[str]], np.ndarray]:
    sets = [minhash.shingles(t, k) for t in texts]
    sigs = minhash.minhash_signatures(sets, num_perm=num_perm, seed=seed) if sets else np.empty((0, num_perm), np.int64)
    return sets, sigs


def _band_keys(sigs: np.ndarray, bands: int) -> list[list[bytes]]:
    rows = sigs.shape[1] // bands
    return [[sigs[i, b * rows:(b + 1) * rows].tobytes() for b in range(bands)] for i in range(sigs.shape[0])]


def link_components(
    items: Mapping[Hashable, str],
    uf: minhash.UnionFind,
    *,
    threshold: float = 0.9,
    k: int = 5,
    num_perm: int = 128,
    bands: int = 32,
    seed: int = 1,
    node_of: Mapping[Hashable, Hashable] | None = None,
    est_margin: float = 0.15,
) -> list[tuple[Hashable, Hashable, float]]:
    """Union (in ``uf``) the nodes of every pair of items whose texts have shingle Jaccard ≥
    ``threshold``. ``node_of`` maps an item id to its union-find node (default: the id itself),
    so record-level links can merge task families. Returns the confirmed links (a spanning forest
    over distinct texts, plus the exact-text links), sorted, as ``(id_a, id_b, jaccard)``."""
    if num_perm % bands:
        raise ValueError("num_perm must be divisible by bands")
    node = (lambda x: node_of[x]) if node_of is not None else (lambda x: x)
    by_text: dict[str, list[Hashable]] = defaultdict(list)
    for i in sorted(items, key=str):
        by_text[items[i]].append(i)
    links: list[tuple[Hashable, Hashable, float]] = []
    for ids in by_text.values():  # identical texts: J = 1
        for other in ids[1:]:
            if uf.find(node(ids[0])) != uf.find(node(other)):
                uf.union(node(ids[0]), node(other))
                links.append((ids[0], other, 1.0))
    texts = sorted(by_text)
    if len(texts) < 2:
        return sorted(links, key=lambda t: (str(t[0]), str(t[1])))
    sets, sigs = _signatures(texts, k, num_perm, seed)
    sizes = np.array([len(s) for s in sets], dtype=np.float64)
    reps = [by_text[t][0] for t in texts]
    rows = num_perm // bands
    floor = threshold - est_margin
    for b in range(bands):
        buckets: dict[bytes, list[int]] = defaultdict(list)
        block = sigs[:, b * rows:(b + 1) * rows]
        for i in range(len(texts)):
            buckets[block[i].tobytes()].append(i)
        for members in buckets.values():
            if len(members) < 2:
                continue
            m = np.asarray(members)
            msig, msize = sigs[m], sizes[m]
            for x_pos in range(1, len(m)):
                # vectorised screen: MinHash Jaccard estimate and the size bound J <= min/max
                est = (msig[:x_pos] == msig[x_pos]).mean(axis=1)
                ratio = np.minimum(msize[:x_pos], msize[x_pos]) / np.maximum(msize[:x_pos], msize[x_pos])
                cand = np.nonzero((est >= floor) & (ratio >= threshold))[0]
                if not len(cand):
                    continue
                x = int(m[x_pos])
                for y_pos in cand:
                    y = int(m[y_pos])
                    if uf.find(node(reps[x])) == uf.find(node(reps[y])):
                        continue
                    j = minhash.jaccard(sets[x], sets[y])
                    if j >= threshold:
                        uf.union(node(reps[x]), node(reps[y]))
                        links.append((reps[y], reps[x], round(j, 6)))
    return sorted(links, key=lambda t: (str(t[0]), str(t[1])))


class LshIndex:
    """LSH index over a corpus of (id, text) for exact-Jaccard-confirmed near-duplicate queries."""

    def __init__(self, items: Mapping[Hashable, str], *, k: int = 5, num_perm: int = 128, bands: int = 32,
                 seed: int = 1):
        self.k, self.num_perm, self.bands, self.seed = k, num_perm, bands, seed
        by_text: dict[str, list[Hashable]] = defaultdict(list)
        for i in sorted(items, key=str):
            by_text[items[i]].append(i)
        self.texts = sorted(by_text)
        self.ids = [by_text[t] for t in self.texts]
        self.exact = {t: n for n, t in enumerate(self.texts)}
        self.sets, self.sigs = _signatures(self.texts, k, num_perm, seed)
        self.sizes = np.array([len(s) for s in self.sets], dtype=np.float64)
        self.buckets: list[dict[bytes, list[int]]] = [defaultdict(list) for _ in range(bands)]
        for i, row in enumerate(_band_keys(self.sigs, bands)):
            for b, key in enumerate(row):
                self.buckets[b][key].append(i)

    def query_many(self, queries: Mapping[Hashable, str], threshold: float = 0.9, est_margin: float = 0.15
                   ) -> list[tuple[Hashable, Hashable, float]]:
        """All ``(query_id, corpus_id, jaccard)`` with Jaccard ≥ ``threshold`` (sorted). Candidates
        from the LSH buckets are screened by the MinHash estimate and the size bound (see the module
        docstring) and confirmed by exact Jaccard."""
        qids = sorted(queries, key=str)
        if not qids or not self.texts:
            return []
        qtexts = [queries[q] for q in qids]
        qsets, qsigs = _signatures(qtexts, self.k, self.num_perm, self.seed)
        out: list[tuple[Hashable, Hashable, float]] = []
        for qi, row in enumerate(_band_keys(qsigs, self.bands)):
            cands: set[int] = set()
            n = self.exact.get(qtexts[qi])
            if n is not None:
                cands.add(n)
            for b, key in enumerate(row):
                cands.update(self.buckets[b].get(key, ()))
            if not cands:
                continue
            c_arr = np.fromiter(sorted(cands), dtype=np.int64, count=len(cands))
            est = (self.sigs[c_arr] == qsigs[qi]).mean(axis=1)
            qn = float(len(qsets[qi]))
            ratio = np.minimum(self.sizes[c_arr], qn) / np.maximum(self.sizes[c_arr], qn)
            keep = c_arr[(est >= threshold - est_margin) & (ratio >= threshold)]
            for c in keep:
                c = int(c)
                j = 1.0 if qtexts[qi] == self.texts[c] else minhash.jaccard(qsets[qi], self.sets[c])
                if j >= threshold:
                    for cid in self.ids[c]:
                        out.append((qids[qi], cid, round(j, 6)))
        return sorted(out, key=lambda t: (str(t[0]), str(t[1])))


def cross_pairs(queries: Mapping[Hashable, str], corpus: Mapping[Hashable, str], threshold: float = 0.9,
                **kw) -> list[tuple[Hashable, Hashable, float]]:
    """Confirmed near-duplicate pairs between ``queries`` and ``corpus`` (see :class:`LshIndex`)."""
    return LshIndex(corpus, **kw).query_many(queries, threshold)


def components(ids: Iterable[Hashable], links: Iterable[tuple[Hashable, Hashable, float]]) -> list[list[Hashable]]:
    """Connected components (convenience wrapper over ``common.minhash.clusters``)."""
    return minhash.clusters(ids, links)
