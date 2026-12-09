"""Statistics for benchmark comparisons (Phase 1B protocol §5).

* :func:`wilson` – 95% Wilson score interval of a proportion (functional correctness of one configuration).
* :func:`mcnemar_exact` – exact two-sided McNemar test for two configurations scored on the **same**
  evaluation cases (paired binary outcomes): ``b`` = cases only A solves, ``c`` = cases only B solves;
  p = 2·P(X ≤ min(b, c)), X ~ Binomial(b + c, ½), capped at 1.
* :func:`paired_bootstrap` – percentile confidence interval of the difference in accuracy between two
  configurations, resampling **business tasks** (``task_family_id``) rather than cases, because the
  paraphrases and SQL/Pandas twins of one task are correlated.
* :func:`group_accuracy` – share of groups whose members are all correct (paraphrase robustness: a held-out
  task counts as solved only when every phrasing of it is solved).
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from typing import Hashable, Iterable, Mapping, Sequence

__all__ = ["group_accuracy", "mcnemar_exact", "paired_bootstrap", "wilson"]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def mcnemar_exact(a: Sequence[bool], b: Sequence[bool]) -> dict[str, float | int]:
    """Exact McNemar test on paired outcomes ``a[i]`` vs ``b[i]`` of the same cases."""
    if len(a) != len(b):
        raise ValueError("paired outcomes must have equal length")
    only_a = sum(1 for x, y in zip(a, b) if x and not y)
    only_b = sum(1 for x, y in zip(a, b) if y and not x)
    n = only_a + only_b
    if n == 0:
        return {"only_a": 0, "only_b": 0, "p_value": 1.0}
    k = min(only_a, only_b)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return {"only_a": only_a, "only_b": only_b, "p_value": min(1.0, 2 * tail)}


def paired_bootstrap(a: Sequence[bool], b: Sequence[bool], groups: Sequence[Hashable], *, n_boot: int = 2000,
                     seed: int = 20261209, alpha: float = 0.05) -> dict[str, float]:
    """Difference ``acc(a) - acc(b)`` with a cluster (group) bootstrap percentile interval."""
    if not (len(a) == len(b) == len(groups)):
        raise ValueError("a, b and groups must have equal length")
    by: dict[Hashable, list[int]] = defaultdict(list)
    for i, g in enumerate(groups):
        by[g].append(i)
    keys = sorted(by, key=str)
    diff = (sum(a) - sum(b)) / len(a) if a else 0.0
    rng = random.Random(seed)
    stats = []
    for _ in range(n_boot):
        idx = [i for _ in keys for i in by[keys[rng.randrange(len(keys))]]]
        stats.append((sum(a[i] for i in idx) - sum(b[i] for i in idx)) / len(idx))
    stats.sort()
    lo = stats[int(alpha / 2 * n_boot)]
    hi = stats[min(n_boot - 1, int((1 - alpha / 2) * n_boot))]
    return {"difference": diff, "ci_low": lo, "ci_high": hi, "n_groups": len(keys)}


def group_accuracy(outcomes: Iterable[tuple[Hashable, bool]]) -> dict[str, float | int]:
    """``outcomes`` = (group, correct) pairs → groups solved completely, and case-level accuracy."""
    by: dict[Hashable, list[bool]] = defaultdict(list)
    for g, ok in outcomes:
        by[g].append(bool(ok))
    n_groups = len(by)
    solved = sum(1 for v in by.values() if all(v))
    consistent = sum(1 for v in by.values() if all(v) or not any(v))
    cases = sum(len(v) for v in by.values())
    return {"groups": n_groups, "groups_solved": solved, "group_accuracy": solved / n_groups if n_groups else 0.0,
            "groups_consistent": consistent, "case_accuracy": (sum(sum(v) for v in by.values()) / cases) if cases else 0.0}


def summarise_rate(flags: Mapping[Hashable, bool]) -> dict[str, float | int | None]:
    k, n = sum(flags.values()), len(flags)
    lo, hi = wilson(k, n)
    return {"k": k, "n": n, "rate": k / n if n else None, "ci95": [lo, hi]}
