"""Near-duplicate detection with MinHash + LSH (DESIGN.md §4).

* Shingles: character ``k``-grams (default 5) of the input text (callers pass normalised text).
* Base hash: ``hashlib.blake2b`` (4-byte digest, keyed by a fixed salt) reduced mod 2³¹ − 1.
* Permutations: ``(a·h + b) mod (2³¹ − 1)`` for ``num_perm`` seeded ``(a, b)`` pairs, vectorised
  with numpy. All products stay below 2⁶² so int64 arithmetic is exact.
* LSH banding proposes candidate pairs; each pair is **confirmed by exact Jaccard** on the shingle
  sets, so the reported pairs never depend on MinHash approximation error (only recall does).

``near_duplicate_pairs`` and ``clusters`` (union-find) are the public entry points.
"""
from __future__ import annotations

import hashlib
import random
from collections import defaultdict
from typing import Hashable, Iterable, Mapping, Sequence

import numpy as np

__all__ = ["UnionFind", "clusters", "jaccard", "minhash_signatures", "near_duplicate_pairs", "shingles"]

_PRIME = (1 << 31) - 1
_SALT = b"fincodesynth-p1"


def shingles(text: str, k: int = 5) -> frozenset[str]:
    """Character ``k``-grams of ``text`` (texts shorter than ``k`` yield one shingle)."""
    if len(text) <= k:
        return frozenset([text])
    return frozenset(text[i:i + k] for i in range(len(text) - k + 1))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def _base_hash(sh: str) -> int:
    raw = int.from_bytes(hashlib.blake2b(sh.encode("utf-8"), digest_size=4, key=_SALT).digest(), "little")
    return raw % _PRIME  # < 2**31, so a*h + b < 2**62 and int64 arithmetic is exact


def _perm_params(num_perm: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
    rng = random.Random(seed)
    a = np.array([rng.randrange(1, _PRIME) for _ in range(num_perm)], dtype=np.int64)
    b = np.array([rng.randrange(0, _PRIME) for _ in range(num_perm)], dtype=np.int64)
    return a, b


def minhash_signatures(shingle_sets: Sequence[frozenset[str]], num_perm: int = 128, seed: int = 1) -> np.ndarray:
    """Return a ``(len(shingle_sets), num_perm)`` int64 signature matrix."""
    a, b = _perm_params(num_perm, seed)
    cache: dict[str, int] = {}
    sigs = np.empty((len(shingle_sets), num_perm), dtype=np.int64)
    for i, sset in enumerate(shingle_sets):
        hs = np.fromiter((cache.setdefault(s, _base_hash(s)) for s in sset), dtype=np.int64, count=len(sset))
        # (num_perm, n) -> min over shingles
        sigs[i] = ((np.outer(a, hs) + b[:, None]) % _PRIME).min(axis=1)
    return sigs


def near_duplicate_pairs(
    items: Mapping[Hashable, str],
    threshold: float = 0.9,
    k: int = 5,
    num_perm: int = 128,
    bands: int = 32,
    seed: int = 1,
) -> list[tuple[Hashable, Hashable, float]]:
    """Pairs ``(id_a, id_b, jaccard)`` with exact shingle Jaccard ≥ ``threshold``.

    ``items`` maps an id to (already normalised) text. Identical texts are paired too (J = 1.0),
    so callers usually de-duplicate exact matches first and pass one representative per text.
    """
    if num_perm % bands:
        raise ValueError("num_perm must be divisible by bands")
    ids = list(items)
    sets = [shingles(items[i], k) for i in ids]
    if not ids:
        return []
    sigs = minhash_signatures(sets, num_perm=num_perm, seed=seed)
    rows = num_perm // bands
    candidates: set[tuple[int, int]] = set()
    for band in range(bands):
        buckets: dict[bytes, list[int]] = defaultdict(list)
        block = sigs[:, band * rows:(band + 1) * rows]
        for idx in range(len(ids)):
            buckets[block[idx].tobytes()].append(idx)
        for members in buckets.values():
            if len(members) < 2:
                continue
            for x in range(len(members)):
                for y in range(x + 1, len(members)):
                    candidates.add((members[x], members[y]))
    out: list[tuple[Hashable, Hashable, float]] = []
    for x, y in sorted(candidates):
        # cheap length filter before the exact set operation
        lx, ly = len(sets[x]), len(sets[y])
        if min(lx, ly) / max(lx, ly) < threshold:
            continue
        j = jaccard(sets[x], sets[y])
        if j >= threshold:
            out.append((ids[x], ids[y], round(j, 6)))
    return out


class UnionFind:
    """Minimal union-find with path halving; ``groups()`` returns sorted member lists."""

    def __init__(self, items: Iterable[Hashable] = ()):
        self.parent: dict[Hashable, Hashable] = {}
        for it in items:
            self.parent[it] = it

    def add(self, x: Hashable) -> None:
        self.parent.setdefault(x, x)

    def find(self, x: Hashable) -> Hashable:
        self.add(x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: Hashable, b: Hashable) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        # deterministic root: the smaller repr wins
        if str(rb) < str(ra):
            ra, rb = rb, ra
        self.parent[rb] = ra

    def groups(self) -> list[list[Hashable]]:
        out: dict[Hashable, list[Hashable]] = defaultdict(list)
        for x in self.parent:
            out[self.find(x)].append(x)
        return sorted((sorted(v, key=str) for v in out.values()), key=lambda g: str(g[0]))


def clusters(ids: Iterable[Hashable], pairs: Iterable[tuple[Hashable, Hashable, float]]) -> list[list[Hashable]]:
    """Connected components of the near-duplicate graph (singletons included)."""
    uf = UnionFind(ids)
    for a, b, _ in pairs:
        uf.union(a, b)
    return uf.groups()
