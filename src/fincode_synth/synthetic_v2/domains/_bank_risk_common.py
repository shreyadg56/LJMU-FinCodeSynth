"""Shared helpers for the banking / trading / credit-risk / regulatory synthetic databases.

Three groups of helpers live here:

1. **Calendars and date arithmetic** – an illustrative bank-holiday calendar (modelled on England &
   Wales bank holidays 2022–2026) used by ``core_banking``; an illustrative exchange calendar
   (modelled on a US cash-equity calendar 2023–2026) used by ``treasury_trading``; month-end
   arithmetic with end-of-month clipping.
2. **Business-rule implementations** used by the *independent oracles* (pure Python over the
   fixture row dicts; they never see the SQL or Pandas references): sign convention, ledger
   impact, FX conversion, as-of lookups, DPD derivation, DPD buckets, loan status, ECL proxy,
   breach / RAG / headroom by metric direction, weighted averages and banding.
3. A small :class:`SpecFactory` that numbers task families, validates intent paraphrases
   (every variant must carry the same facts: parameters, output columns, sort order) and builds
   :class:`~fincode_synth.tasks.spec.TaskSpec` objects with consistent metadata.
"""
from __future__ import annotations

import calendar
import random
from datetime import date, timedelta
from typing import Any, Callable, Iterable, Mapping, Sequence

from ...tasks.fixtures import Column
from ...tasks.spec import TaskSpec, Variant

__all__ = [
    "UK_BANK_HOLIDAYS", "EXCHANGE_HOLIDAYS", "D", "iso", "is_business_day", "next_business_day",
    "add_business_days", "month_end", "month_ends", "add_months_clip", "first_business_day",
    "last_business_day", "signed_amount", "is_ledger_impacting", "is_effective_activity",
    "fx_convert", "as_of", "dpd_bucket", "loan_status_expected", "dpd_as_of", "ecl_proxy",
    "breach", "breach_amount", "rag_status", "headroom_pct", "weighted_average", "band_label",
    "col", "SpecFactory", "money", "submission_timeliness",
]

D = date.fromisoformat


def iso(d: date) -> str:
    return d.isoformat()


def money(x: float) -> float:
    return round(x + 0.0, 2)


# ------------------------------------------------------------------------------------ calendars
# Illustrative calendar modelled on England & Wales bank holidays (incl. 2022 jubilee / state
# funeral and 2023 coronation). Used for posting-date roll-forward in core_banking.
UK_BANK_HOLIDAYS: dict[str, str] = {
    "2022-01-03": "New Year's Day (substitute)", "2022-04-15": "Good Friday", "2022-04-18": "Easter Monday",
    "2022-05-02": "Early May bank holiday", "2022-06-02": "Spring bank holiday", "2022-06-03": "Platinum Jubilee",
    "2022-08-29": "Summer bank holiday", "2022-09-19": "State Funeral", "2022-12-26": "Boxing Day",
    "2022-12-27": "Christmas Day (substitute)",
    "2023-01-02": "New Year's Day (substitute)", "2023-04-07": "Good Friday", "2023-04-10": "Easter Monday",
    "2023-05-01": "Early May bank holiday", "2023-05-08": "Coronation", "2023-05-29": "Spring bank holiday",
    "2023-08-28": "Summer bank holiday", "2023-12-25": "Christmas Day", "2023-12-26": "Boxing Day",
    "2024-01-01": "New Year's Day", "2024-03-29": "Good Friday", "2024-04-01": "Easter Monday",
    "2024-05-06": "Early May bank holiday", "2024-05-27": "Spring bank holiday", "2024-08-26": "Summer bank holiday",
    "2024-12-25": "Christmas Day", "2024-12-26": "Boxing Day",
    "2025-01-01": "New Year's Day", "2025-04-18": "Good Friday", "2025-04-21": "Easter Monday",
    "2025-05-05": "Early May bank holiday", "2025-05-26": "Spring bank holiday", "2025-08-25": "Summer bank holiday",
    "2025-12-25": "Christmas Day", "2025-12-26": "Boxing Day",
    "2026-01-01": "New Year's Day",
}

# Illustrative exchange calendar modelled on a US cash-equity market (2023–2026).
EXCHANGE_HOLIDAYS: dict[str, str] = {
    "2023-01-02": "New Year (observed)", "2023-01-16": "MLK Day", "2023-02-20": "Presidents Day",
    "2023-04-07": "Good Friday", "2023-05-29": "Memorial Day", "2023-06-19": "Juneteenth",
    "2023-07-04": "Independence Day", "2023-09-04": "Labor Day", "2023-11-23": "Thanksgiving",
    "2023-12-25": "Christmas",
    "2024-01-01": "New Year", "2024-01-15": "MLK Day", "2024-02-19": "Presidents Day", "2024-03-29": "Good Friday",
    "2024-05-27": "Memorial Day", "2024-06-19": "Juneteenth", "2024-07-04": "Independence Day",
    "2024-09-02": "Labor Day", "2024-11-28": "Thanksgiving", "2024-12-25": "Christmas",
    "2025-01-01": "New Year", "2025-01-20": "MLK Day", "2025-02-17": "Presidents Day", "2025-04-18": "Good Friday",
    "2025-05-26": "Memorial Day", "2025-06-19": "Juneteenth", "2025-07-04": "Independence Day",
    "2025-09-01": "Labor Day", "2025-11-27": "Thanksgiving", "2025-12-25": "Christmas",
    "2026-01-01": "New Year", "2026-01-19": "MLK Day",
}


def is_business_day(d: date, holidays: Mapping[str, str]) -> bool:
    return d.weekday() < 5 and iso(d) not in holidays


def next_business_day(d: date, holidays: Mapping[str, str]) -> date:
    """First business day on or after ``d`` (roll-forward convention)."""
    while not is_business_day(d, holidays):
        d += timedelta(days=1)
    return d


def add_business_days(d: date, n: int, holidays: Mapping[str, str]) -> date:
    """``n`` business days after ``d`` (``d`` itself is not counted)."""
    out = d
    while n > 0:
        out += timedelta(days=1)
        if is_business_day(out, holidays):
            n -= 1
    return out


def month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def month_ends(start: date, end: date) -> list[date]:
    out, cur = [], month_end(start)
    while cur <= end:
        out.append(cur)
        nxt = cur + timedelta(days=1)
        cur = month_end(nxt)
    return out


def add_months_clip(d: date, n: int) -> date:
    """Calendar month arithmetic with end-of-month clipping (2024-08-31 − 6 months = 2024-02-29)."""
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def first_business_day(y: int, m: int, holidays: Mapping[str, str]) -> date:
    return next_business_day(date(y, m, 1), holidays)


def last_business_day(y: int, m: int, holidays: Mapping[str, str]) -> date:
    d = month_end(date(y, m, 1))
    while not is_business_day(d, holidays):
        d -= timedelta(days=1)
    return d


# ------------------------------------------------------------------------------- banking rules
def signed_amount(amount: float, direction: str) -> float:
    """BNK-TXN-01: ``amount`` is stored unsigned; CR (credit) increases the customer balance,
    DR (debit) decreases it."""
    return amount if direction == "CR" else -amount


def is_ledger_impacting(row: Mapping[str, Any]) -> bool:
    """BNK-TXN-02: booked to the ledger = status posted or reversed, with a posting date."""
    return row.get("status") in ("posted", "reversed") and row.get("posting_date") is not None


CUSTOMER_ACTIVITY_TYPES = ("deposit", "withdrawal", "card_payment", "transfer_in", "transfer_out")


def is_effective_activity(row: Mapping[str, Any]) -> bool:
    """BNK-TXN-03: effective (net-of-reversals) activity = status posted and not a reversal entry
    (reversed originals and their reversal entries are both excluded; pending is excluded)."""
    return row.get("status") == "posted" and row.get("txn_type") != "reversal" and row.get("posting_date") is not None


def fx_convert(amount: float, ccy: str, quote: str, rate: float | None) -> float | None:
    """BNK-FX-01 / TRD-FX-01: same currency converts at 1.0; otherwise ``amount × rate`` where
    ``rate`` = units of ``quote`` per unit of ``ccy``; a missing rate gives ``None`` (never 0)."""
    if ccy == quote:
        return amount
    if rate is None:
        return None
    return amount * rate


def as_of(points: Sequence[tuple[str, Any]], d: str) -> tuple[str, Any] | None:
    """Latest ``(date, value)`` with ``date <= d`` from an ascending list (as-of lookup)."""
    best = None
    for k, v in points:
        if k <= d:
            best = (k, v)
        else:
            break
    return best


# ---------------------------------------------------------------------------- credit-risk rules
def dpd_bucket(dpd: int, scheme: Sequence[tuple[str, int, int | None]]) -> str:
    """Bucket label for ``dpd`` given ``[(label, low, high_or_None), …]`` (inclusive bounds)."""
    for label, lo, hi in scheme:
        if dpd >= lo and (hi is None or dpd <= hi):
            return label
    raise ValueError(f"dpd {dpd} not covered by bucket scheme")


def loan_status_expected(dpd: int, balance: float) -> str:
    """RSK-STAT-01: closed iff balance is 0; otherwise current (DPD 0), past_due (1–90),
    default (> 90)."""
    if abs(balance) < 0.005:
        return "closed"
    if dpd <= 0:
        return "current"
    if dpd <= 90:
        return "past_due"
    return "default"


def dpd_as_of(installments: Sequence[tuple[int, str, float]], payments: Sequence[tuple[str, float]],
              d: str, tol: float = 0.005) -> tuple[int, str | None]:
    """RSK-DPD-01: days past due at ``d`` = ``d`` − due date of the oldest installment (due on or
    before ``d``) not covered by cumulative payments received on or before ``d``. Payments are
    applied to installments in due-date order. Returns ``(dpd, oldest_unpaid_due_date)``."""
    paid = sum(a for pd_, a in payments if pd_ <= d)
    cum = 0.0
    for _, due, amt in sorted(installments):
        if due > d:
            break
        cum += amt
        if cum - paid > tol:
            return (D(d) - D(due)).days, due
    return 0, None


def ecl_proxy(ead: float, pd_: float, lgd: float) -> float:
    """RSK-ECL-01: synthetic expected-loss proxy EAD × PD × LGD (not an IFRS 9 ECL)."""
    return ead * pd_ * lgd


# ----------------------------------------------------------------------------- regulatory rules
def breach(direction: str, value: float, limit: float) -> bool:
    """REG-BRCH-01: minimum metrics breach when value < limit; maximum metrics when value > limit.
    A value exactly at the limit is compliant."""
    if direction == "minimum":
        return value < limit
    if direction == "maximum":
        return value > limit
    raise ValueError(direction)


def breach_amount(direction: str, value: float, limit: float) -> float:
    """Distance beyond the limit in the metric's unit (positive when breached)."""
    return limit - value if direction == "minimum" else value - limit


def rag_status(direction: str, value: float, limit: float, warning: float) -> str:
    """REG-RAG-01: RED = breach; AMBER = compliant but on the wrong side of the early-warning
    threshold (min: limit ≤ v < warning; max: warning < v ≤ limit); GREEN otherwise."""
    if breach(direction, value, limit):
        return "RED"
    if direction == "minimum":
        return "AMBER" if value < warning else "GREEN"
    return "AMBER" if value > warning else "GREEN"


def headroom_pct(direction: str, value: float, limit: float) -> float:
    """REG-HDRM-01: headroom relative to the limit, in percent of the limit (negative = breach)."""
    if direction == "minimum":
        return (value - limit) / limit * 100.0
    return (limit - value) / limit * 100.0


def submission_timeliness(first_submitted: str | None, due: str, as_of: str) -> tuple[str, int]:
    """REG-SUB-01: judged on the earliest submission on or before ``as_of`` (resubmissions never
    cure lateness). on_time when it is on or before the due date (0 days late); late otherwise
    (days after the due date); missing when there is none by ``as_of`` (days from due date to
    ``as_of``). Only obligations whose due date is strictly before ``as_of`` are assessed."""
    if first_submitted is None:
        return "missing", (D(as_of) - D(due)).days
    if first_submitted <= due:
        return "on_time", 0
    return "late", (D(first_submitted) - D(due)).days


# ------------------------------------------------------------------------------------ generic
def weighted_average(pairs: Iterable[tuple[float, float]]) -> float | None:
    """Σ(w·x)/Σw over ``(x, w)`` pairs; ``None`` when Σw = 0."""
    num = den = 0.0
    for x, w in pairs:
        num += x * w
        den += w
    return None if den == 0 else num / den


def band_label(x: float, bands: Sequence[tuple[str, float | None, float | None]]) -> str:
    """Band for ``x`` given ``[(label, lower_exclusive_or_None, upper_inclusive_or_None), …]``."""
    for label, lo, hi in bands:
        if (lo is None or x > lo) and (hi is None or x <= hi):
            return label
    raise ValueError(f"{x} not covered by bands")


# ------------------------------------------------------------------------------------ columns
def col(name: str, type_: str, desc: str, *, unit: str | None = None, nullable: bool = False,
        pk: bool = False, fk: str | None = None, allowed: Sequence[Any] | None = None,
        add: str | None = None) -> Column:
    if add is None:
        add = "identifier" if (pk or fk or name.endswith("_id")) else "attribute"
    return Column(name, type_, desc, unit=unit, nullable=nullable, primary_key=pk, foreign_key=fk,
                  allowed_values=tuple(allowed) if allowed else None, additivity=add)


# ------------------------------------------------------------------------------- spec factory
STYLE_ORDER = ("formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound")


class SpecFactory:
    """Numbers families ``FCS2-SYN-<DOMAIN>-<DBCODE><nnnn>`` and builds validated TaskSpecs."""

    def __init__(self, db_id: str, domain: str, dbcode: str, rng: random.Random,
                 fixtures: Mapping[str, Any]) -> None:
        self.db_id, self.domain, self.dbcode, self.rng = db_id, domain, dbcode, rng
        self.fixtures = fixtures
        self.specs: list[TaskSpec] = []

    def fx(self, *suffixes: str) -> list[str]:
        out = [f"{self.db_id}__{s}" for s in suffixes]
        missing = [f for f in out if f not in self.fixtures]
        if missing:
            raise KeyError(f"unknown fixtures {missing}")
        return out

    def _variants(self, fam: str, intents: Mapping[str, str], cols: Sequence[str], must: Sequence[str],
                  ctx_tokens: Sequence[str], context: Mapping[str, Any]) -> list[Variant]:
        if "formal" not in intents:
            raise ValueError(f"{fam}: a formal intent is required")
        ctx_text = repr(context)
        problems = []
        for style, text in intents.items():
            for c in cols:
                if c not in text:
                    problems.append(f"{style}: output column {c!r} not stated")
            for tok in must:
                if tok in text:
                    continue
                if style == "ambiguous" and tok in ctx_tokens and tok in ctx_text:
                    continue
                problems.append(f"{style}: parameter {tok!r} missing")
        if "ambiguous" in intents:
            if not ctx_tokens:
                problems.append("ambiguous variant without context-resolved facts")
            for tok in ctx_tokens:
                if tok not in ctx_text:
                    problems.append(f"context does not resolve {tok!r}")
        if len(set(intents.values())) != len(intents):
            problems.append("duplicate intent texts")
        if problems:
            raise ValueError(f"{fam}: invalid paraphrases: {problems}")
        others = [s for s in STYLE_ORDER if s in intents and s != "formal"]
        k = min(len(others), self.rng.choice((2, 3, 3, 4)))
        chosen = ["formal"] + sorted(self.rng.sample(others, k), key=STYLE_ORDER.index)
        return [Variant(s, intents[s], "resolved_by_context" if s == "ambiguous" else "unambiguous") for s in chosen]

    def add(self, template: str, *, task_type: str, category: str, difficulty: str, tables: Sequence[str],
            sql: str, pandas: str, oracle: Callable[[Mapping[str, list[dict[str, Any]]]], dict[str, Any]],
            intents: Mapping[str, str], cols: Sequence[str], fixtures: Sequence[str], rules: Sequence[str],
            grain: Sequence[str], measures: Sequence[str], must: Sequence[str] = (), ctx_tokens: Sequence[str] = (),
            units: str | None = None, currency_basis: str | None = None, order_matters: bool = False,
            compare: Mapping[str, Any] | None = None, tags: Sequence[str] = (),
            context: Mapping[str, Any] | None = None, allow_degenerate: bool = False,
            params: Mapping[str, Any] | None = None) -> TaskSpec:
        fam = f"FCS2-SYN-{self.domain.upper()}-{self.dbcode}{len(self.specs) + 1:04d}"
        ctx = dict(context or {})
        variants = self._variants(fam, intents, cols, must, ctx_tokens, ctx)
        cmp = dict(compare or {})
        if order_matters:
            cmp["order_matters"] = True
        spec = TaskSpec(
            family_id=fam, template_id=f"syn.{self.db_id}.{template}", domain=self.domain,
            task_type=task_type, task_category=category, difficulty=difficulty, tables=list(tables),
            variants=variants, oracle=oracle, fixtures=list(fixtures), schema_id=self.db_id,
            sql=sql.strip(), pandas=pandas.strip(), corpus_base="finance",
            contract={"output_grain": list(grain), "measures": list(measures), "units": units,
                      "currency_basis": currency_basis, "order_matters": order_matters,
                      "output_columns": list(cols)},
            compare=cmp, rule_ids=list(rules), eval_tags=sorted(set(tags)),
            lineage={"template_id": f"syn.{self.db_id}.{template}", "params": dict(params or {}),
                     "transformations": ["typed_fixture", "independent_oracle", "paraphrase_check"]},
            business_context=ctx, allow_degenerate=allow_degenerate,
        )
        self.specs.append(spec)
        return spec


def frame(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> dict[str, Any]:
    return {"columns": list(columns), "rows": [list(r) for r in rows]}
