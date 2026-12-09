"""Length, distribution and divergence helpers for the Phase 1F EDA (stdlib + numpy only).

Token definition (:func:`tokens`, :func:`count_tokens`)
    A *token* is a maximal run of word characters (``\\w+``: letters, digits, underscore) or a
    single non-space, non-word character (``(``, ``,``, ``=``, ``'`` …). This is a model-agnostic
    proxy chosen so that natural language, JSON schema serialisations and code are measured with
    the same rule; subword (BPE) tokenisers of specific models produce more tokens per text, so the
    numbers are for *relative* comparison between corpora and partitions, not context-window budgets.

Divergence (:func:`jensen_shannon`)
    Jensen–Shannon divergence with base-2 logarithms between two discrete distributions given as
    count mappings over the same category space (missing categories count 0). The value lies in
    [0, 1]: 0 for identical distributions, 1 for disjoint supports.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable, Mapping, Sequence

__all__ = ["INTENT_TOKEN_BINS", "CODE_TOKEN_BINS", "OPS_BINS", "bin_label", "count_tokens", "describe",
           "jensen_shannon", "quantile", "tokens", "word_tokens", "word_types"]

_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_WORD = re.compile(r"[a-z][a-z']+")

# Histogram bins (lower bounds, last bin open-ended) used for the partition-divergence analysis.
INTENT_TOKEN_BINS = (0, 10, 20, 30, 50, 75, 100, 150)
CODE_TOKEN_BINS = (0, 10, 20, 40, 80, 160, 320)
OPS_BINS = (0, 1, 2, 3, 4, 5, 6, 8, 11)


def tokens(text: str) -> list[str]:
    """Word-or-symbol tokens of ``text`` (see module docstring)."""
    return _TOKEN.findall(text or "")


def count_tokens(text: str) -> int:
    """Number of :func:`tokens` in ``text`` (0 for empty or ``None``)."""
    return len(tokens(text)) if text else 0


def word_tokens(text: str) -> list[str]:
    """Lower-cased alphabetic word tokens (length ≥ 2, apostrophes allowed) of a natural-language
    text; used for the intent-vocabulary coverage analysis."""
    return _WORD.findall((text or "").lower())


def word_types(text: str) -> set[str]:
    """Set of :func:`word_tokens`."""
    return set(word_tokens(text))


def bin_label(value: float, bounds: Sequence[float]) -> str:
    """Label of the half-open bin ``[lo, hi)`` containing ``value``; the last bin is ``lo+``."""
    for i, lo in enumerate(bounds):
        hi = bounds[i + 1] if i + 1 < len(bounds) else None
        if hi is None:
            return f"{lo}+"
        if value < hi:
            return f"{lo}-{hi - 1}" if float(hi - 1).is_integer() and hi - lo > 1 else f"{lo}"
    return f"{bounds[-1]}+"  # pragma: no cover


def quantile(sorted_vals: Sequence[float], q: float) -> float:
    """Linear-interpolation quantile (NumPy's default method) of an already sorted sequence."""
    n = len(sorted_vals)
    if n == 0:
        return float("nan")
    pos = (n - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, n - 1)
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo))


def describe(values: Iterable[float]) -> dict[str, float]:
    """``n, mean, min, p10, p25, median, p75, p90, p99, max`` of ``values`` (rounded to 2 dp)."""
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return {"n": 0}
    out = {"n": len(vals), "mean": sum(vals) / len(vals), "min": vals[0]}
    for name, q in (("p10", .10), ("p25", .25), ("median", .5), ("p75", .75), ("p90", .90), ("p99", .99)):
        out[name] = quantile(vals, q)
    out["max"] = vals[-1]
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in out.items()}


def jensen_shannon(p: Mapping[str, float], q: Mapping[str, float]) -> float:
    """Base-2 Jensen–Shannon divergence between count mappings ``p`` and ``q`` (in [0, 1])."""
    keys = sorted(set(p) | set(q))
    sp, sq = float(sum(p.values())), float(sum(q.values()))
    if sp == 0 or sq == 0:
        return float("nan")
    js = 0.0
    for k in keys:
        a, b = p.get(k, 0) / sp, q.get(k, 0) / sq
        m = (a + b) / 2
        if a > 0:
            js += 0.5 * a * math.log2(a / m)
        if b > 0:
            js += 0.5 * b * math.log2(b / m)
    return max(0.0, min(1.0, js))


def counter_of(values: Iterable[str]) -> Counter[str]:
    """Convenience: ``Counter`` of an iterable of labels."""
    return Counter(values)
