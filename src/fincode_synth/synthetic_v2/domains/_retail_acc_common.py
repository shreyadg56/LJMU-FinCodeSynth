"""Shared building blocks for the retail and accounting synthetic v2 databases.

Used by ``retail_pos``, ``ecommerce_orders``, ``gl_accounting`` and ``receivables``. Nothing in
here is a domain module (the leading underscore keeps the generator from loading it).

Contents
--------
* date helpers and the **fiscal calendar rule** (``fiscal_year`` / ``fiscal_quarter`` /
  ``fiscal_period`` and their bounds) – fiscal years are labelled by the calendar year in which
  they *end* (FY2024 with a February start = 2023-02-01 .. 2024-01-31);
* the **retail line rule** (``ret_line_components`` / ``ret_line_net``);
* the **FX rules** (``FxBook.exact`` – rate dated on the transaction date, ``FxBook.asof`` – latest
  rate on or before the date, ``FxBook.monthly`` – monthly average rate) with the explicit
  "missing rate -> ``None`` (exclude and report), never 0" behaviour;
* the **AR ageing rule** (``ageing_bucket``);
* column shortcuts and :class:`SpecFactory`, which numbers families, picks paraphrase variants
  deterministically and fills the common TaskSpec fields.

The oracles of every module call these helpers on plain row dicts; they never look at the SQL or
Pandas references.
"""
from __future__ import annotations

import bisect
import calendar
import datetime as dt
import random
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

from ...tasks.fixtures import Column
from ...tasks.spec import TaskSpec, Variant

__all__ = [
    "FX_RULES", "FxBook", "SpecFactory", "ageing_bucket", "add_days", "cents", "col_amount", "col_attr",
    "col_code", "col_date", "col_id", "col_int", "col_rate", "days_between", "fiscal_period",
    "fiscal_period_bounds", "fiscal_quarter", "fiscal_quarter_bounds", "fiscal_year", "fiscal_year_bounds",
    "iso", "month_end", "parse_date", "r2", "ret_line_components", "ret_line_net", "valid_amount_text",
    "valid_iso_date_text", "clean_code",
]

# =============================================================================== dates
def parse_date(s: str | dt.date | None) -> dt.date | None:
    if s is None:
        return None
    if isinstance(s, dt.date):
        return s
    return dt.date.fromisoformat(s)


def iso(d: dt.date) -> str:
    return d.isoformat()


def add_days(s: str, n: int) -> str:
    return iso(parse_date(s) + dt.timedelta(days=n))  # type: ignore[operator]


def days_between(a: str, b: str) -> int:
    """``b - a`` in days."""
    return (parse_date(b) - parse_date(a)).days  # type: ignore[operator]


def month_end(year: int, month: int) -> dt.date:
    return dt.date(year, month, calendar.monthrange(year, month)[1])


def is_month_end(s: str) -> bool:
    d = parse_date(s)
    assert d is not None
    return d.day == calendar.monthrange(d.year, d.month)[1]


# ======================================================================= fiscal calendar
def fiscal_year(s: str | dt.date, start_month: int) -> int:
    """Fiscal year label = calendar year in which the fiscal year ends."""
    d = parse_date(s)
    assert d is not None
    if start_month == 1:
        return d.year
    return d.year + 1 if d.month >= start_month else d.year


def fiscal_period(s: str | dt.date, start_month: int) -> int:
    d = parse_date(s)
    assert d is not None
    return (d.month - start_month) % 12 + 1


def fiscal_quarter(s: str | dt.date, start_month: int) -> int:
    return (fiscal_period(s, start_month) - 1) // 3 + 1


def _period_start(fy: int, period: int, start_month: int) -> dt.date:
    first_year = fy if start_month == 1 else fy - 1
    m0 = start_month - 1 + (period - 1)
    return dt.date(first_year + m0 // 12, m0 % 12 + 1, 1)


def fiscal_period_bounds(fy: int, period: int, start_month: int) -> tuple[str, str]:
    s = _period_start(fy, period, start_month)
    return iso(s), iso(month_end(s.year, s.month))


def fiscal_quarter_bounds(fy: int, q: int, start_month: int) -> tuple[str, str]:
    return fiscal_period_bounds(fy, 3 * q - 2, start_month)[0], fiscal_period_bounds(fy, 3 * q, start_month)[1]


def fiscal_year_bounds(fy: int, start_month: int) -> tuple[str, str]:
    return fiscal_period_bounds(fy, 1, start_month)[0], fiscal_period_bounds(fy, 12, start_month)[1]


# ============================================================================== money
def r2(x: float) -> float:
    return float(round(x + 0.0, 2))


def cents(x: float) -> int:
    return int(round(x * 100))


# ======================================================================== retail rules
def ret_line_components(line: Mapping[str, Any]) -> tuple[float, float, float]:
    """(gross, discount, returns) contribution of one retail line (RET-001..RET-003).

    Sale line: gross = quantity x unit_price, discount = discount_amount.
    Return line: returns = quantity x unit_price - discount_amount (refund net of the discount
    originally given). Tax is never part of any component (RET-005)."""
    value = line["quantity"] * line["unit_price"]
    if line["line_type"] == "sale":
        return value, line["discount_amount"], 0.0
    return 0.0, 0.0, value - line["discount_amount"]


def ret_line_net(line: Mapping[str, Any]) -> float:
    """Net sales contribution (RET-004) = gross - discount - returns."""
    g, d, r = ret_line_components(line)
    return g - d - r


# =========================================================================== FX rules
class FxBook:
    """Rate lookups implementing the FX rules (FX-001..FX-005, FX-010).

    ``rows`` are rate rows; ``ccy``/``date``/``rate`` name the columns. ``reporting`` is the
    reporting currency, which converts at 1 without a rate row (FX-002)."""

    def __init__(self, rows: Iterable[Mapping[str, Any]], ccy: str, date: str, rate: str, reporting: str):
        self.reporting = reporting
        self.exact_map: dict[tuple[str, str], float] = {}
        series: dict[str, list[tuple[str, float]]] = {}
        for r in rows:
            self.exact_map[(r[ccy], r[date])] = r[rate]
            series.setdefault(r[ccy], []).append((r[date], r[rate]))
        self.series = {k: sorted(v) for k, v in series.items()}
        self.dates = {k: [d for d, _ in v] for k, v in self.series.items()}

    def exact(self, ccy: str, date: str) -> float | None:
        """FX-001: the rate dated on the transaction date; ``None`` when missing (FX-004)."""
        if ccy == self.reporting:
            return 1.0
        return self.exact_map.get((ccy, date))

    def asof(self, ccy: str, date: str) -> float | None:
        """FX-005: the latest rate dated on or before ``date``; ``None`` when there is none."""
        if ccy == self.reporting:
            return 1.0
        ds = self.dates.get(ccy) or []
        i = bisect.bisect_right(ds, date)
        return self.series[ccy][i - 1][1] if i else None

    def monthly(self, ccy: str, month: str) -> float | None:
        """FX-010: monthly average rate keyed by ``YYYY-MM`` (reporting currency rows included)."""
        return self.exact_map.get((ccy, month))


# ============================================================================ AR rules
AGEING_BUCKETS = ("current", "1-30", "31-60", "61-90", "91+")


def ageing_bucket(days_past_due: int) -> str:
    """AR-002: bucket by days past due (as-of date minus due date)."""
    if days_past_due <= 0:
        return "current"
    if days_past_due <= 30:
        return "1-30"
    if days_past_due <= 60:
        return "31-60"
    if days_past_due <= 90:
        return "61-90"
    return "91+"


# ===================================================================== cleaning rules
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_AMT_RE = re.compile(r"\d+(\.\d{1,2})?")


def clean_code(v: str | None) -> str | None:
    """Trim surrounding whitespace and upper-case a code (never lower-case)."""
    return None if v is None else v.strip().upper()


def valid_iso_date_text(v: str | None) -> bool:
    """Trimmed value is ``YYYY-MM-DD`` *and* a real calendar date (2023-02-29 is invalid)."""
    if v is None:
        return False
    t = v.strip()
    if not _ISO_RE.fullmatch(t):
        return False
    try:
        dt.date.fromisoformat(t)
    except ValueError:
        return False
    return True


def valid_amount_text(v: str | None) -> bool:
    """Trimmed value is a non-negative decimal: digits, optionally '.' and 1-2 decimals."""
    return v is not None and bool(_AMT_RE.fullmatch(v.strip()))


# ============================================================================ columns
def col_id(name: str, desc: str, *, fk: str | None = None, pk: bool = False, nullable: bool = False) -> Column:
    return Column(name, "text", desc, nullable=nullable, primary_key=pk, foreign_key=fk, additivity="identifier")


def col_int(name: str, desc: str, *, unit: str | None = None, additivity: str = "additive", nullable: bool = False,
            pk: bool = False) -> Column:
    return Column(name, "integer", desc, unit=unit, nullable=nullable, additivity=additivity, primary_key=pk)


def col_amount(name: str, desc: str, unit: str = "currency", *, nullable: bool = False,
               additivity: str = "additive") -> Column:
    return Column(name, "decimal", desc, unit=unit, nullable=nullable, additivity=additivity)


def col_rate(name: str, desc: str, unit: str) -> Column:
    return Column(name, "decimal", desc, unit=unit, nullable=False, additivity="non_additive")


def col_date(name: str, desc: str, *, nullable: bool = False) -> Column:
    return Column(name, "date", desc, nullable=nullable, additivity="attribute")


def col_attr(name: str, desc: str, allowed: Sequence[Any] | None = None, *, nullable: bool = False,
             type_: str = "text") -> Column:
    return Column(name, type_, desc, nullable=nullable, allowed_values=tuple(allowed) if allowed else None,
                  additivity="attribute")


def col_code(name: str, desc: str, *, fk: str | None = None, nullable: bool = False) -> Column:
    """A coded attribute stored as text (currency, account, store code)."""
    return Column(name, "text", desc, nullable=nullable, foreign_key=fk, additivity="attribute")


# ========================================================================= FX rules
FX_RULES: dict[str, dict[str, Any]] = {
    "FX-001": {"term": "rate effective on the transaction date",
               "definition": "A foreign-currency amount is converted with the rate row whose rate_date equals the "
                             "transaction date (the provider publishes a row for every calendar day; weekend rows "
                             "repeat the preceding Friday fixing).",
               "applies_to": [], "source": "FinCodeSynth v2 retail FX policy"},
    "FX-002": {"term": "reporting-currency identity",
               "definition": "Amounts already in the reporting currency convert at exactly 1 and need no rate row; "
                             "an inner join to the rate table would wrongly drop them.",
               "applies_to": [], "source": "FinCodeSynth v2 FX policy"},
    "FX-003": {"term": "conversion direction",
               "definition": "Rates are quoted as reporting-currency units per one unit of the foreign currency, so "
                             "reporting amount = local amount x rate (never divide).",
               "applies_to": [], "source": "FinCodeSynth v2 FX policy"},
    "FX-004": {"term": "missing FX rate",
               "definition": "When the required rate is missing the transaction is excluded from converted totals and "
                             "reported separately (count or list); it is never converted at 0, never zero-filled and "
                             "never filled from another date unless a fallback rule is explicitly requested.",
               "applies_to": [], "source": "FinCodeSynth v2 FX policy"},
    "FX-005": {"term": "as-of rate fallback (only when requested)",
               "definition": "Fallback policy: use the latest rate whose rate_date is on or before the transaction "
                             "date; a transaction with no earlier rate at all is excluded and reported.",
               "applies_to": [], "source": "FinCodeSynth v2 FX policy"},
    "FX-010": {"term": "monthly average rate",
               "definition": "E-commerce amounts are converted at the monthly average rate of the order month "
                             "(RateMonth = YYYY-MM of the order date); the reporting currency has explicit rate-1 rows; "
                             "a missing (month, currency) rate excludes the order and it is reported (FX-004).",
               "applies_to": [], "source": "FinCodeSynth v2 e-commerce FX policy"},
}


# ======================================================================= spec factory
STYLE_ORDER = ("formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound")


class SpecFactory:
    """Numbers families of one database and fills the shared TaskSpec fields."""

    def __init__(self, db_id: str, domain: str, dbcode: str, rng: random.Random,
                 base_context: Mapping[str, Any], rules: dict[str, dict[str, Any]]):
        self.db_id = db_id
        self.domain = domain
        self.dbcode = dbcode
        self.rng = rng
        self.base_context = dict(base_context)
        self.rules = rules
        self.specs: list[TaskSpec] = []

    def variants(self, texts: Mapping[str, str], n: int | None = None) -> list[Variant]:
        """``formal`` first (canonical), then a seeded sample of the other available styles."""
        if "formal" not in texts:
            raise ValueError("a formal variant is required")
        others = [s for s in STYLE_ORDER if s != "formal" and s in texts]
        if n is None:
            n = self.rng.choice((3, 3, 4, 4, 4))
        n = max(1, min(n, 1 + len(others)))
        picked = sorted(self.rng.sample(others, n - 1), key=STYLE_ORDER.index)
        out = [Variant("formal", texts["formal"])]
        for s in picked:
            out.append(Variant(s, texts[s], "resolved_by_context" if s == "ambiguous" else "unambiguous"))
        return out

    def add(self, *, template: str, task_type: str, category: str, difficulty: str, tables: list[str],
            texts: Mapping[str, str], oracle: Callable, fixtures: list[str], sql: str, pandas: str,
            contract: Mapping[str, Any], rule_ids: list[str], params: Mapping[str, Any],
            compare: Mapping[str, Any] | None = None, eval_tags: Sequence[str] = (),
            context: Mapping[str, Any] | None = None, allow_degenerate: bool = False) -> TaskSpec:
        for rid in rule_ids:
            if rid not in self.rules:
                raise KeyError(f"{self.db_id}: rule {rid} not defined")
            tid = f"syn.{self.db_id}.{template}"
            if tid not in self.rules[rid]["applies_to"]:
                self.rules[rid]["applies_to"].append(tid)
        num = len(self.specs) + 1
        fam = f"FCS2-SYN-{self.domain.upper()}-{self.dbcode}{num:04d}"
        bc = {**self.base_context, **(context or {})}
        full_contract = {"output_grain": [], "measures": [], "units": None, "currency_basis": None,
                         "revenue_basis": None, "order_matters": bool((compare or {}).get("order_matters")),
                         **contract}
        spec = TaskSpec(
            family_id=fam, template_id=f"syn.{self.db_id}.{template}", domain=self.domain, task_type=task_type,
            task_category=category, difficulty=difficulty, tables=list(tables), variants=self.variants(texts),
            oracle=oracle, fixtures=list(fixtures), schema_id=self.db_id, sql=sql.strip() + "\n",
            pandas=pandas.strip() + "\n", contract=full_contract, compare=dict(compare or {}),
            rule_ids=list(rule_ids), eval_tags=list(eval_tags), business_context=bc,
            allow_degenerate=allow_degenerate,
            lineage={"template_id": f"syn.{self.db_id}.{template}", "params": dict(params),
                     "transformations": ["template_instantiation", "paraphrase_variants",
                                         "independent_oracle_validation"]},
        )
        self.specs.append(spec)
        return spec


def frame(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> dict[str, Any]:
    return {"columns": list(columns), "rows": [list(r) for r in rows]}


def sql_list(values: Iterable[Any]) -> str:
    return ", ".join("'" + str(v).replace("'", "''") + "'" if isinstance(v, str) else str(v) for v in values)


def py_list(values: Iterable[Any]) -> str:
    return "[" + ", ".join(repr(v) for v in values) + "]"


def human_list(values: Sequence[Any]) -> str:
    vals = [str(v) for v in values]
    if len(vals) <= 1:
        return "".join(vals)
    return ", ".join(vals[:-1]) + " and " + vals[-1]


def cols_text(cols: Sequence[str]) -> str:
    return ", ".join(cols)
