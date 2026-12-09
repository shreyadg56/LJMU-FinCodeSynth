"""Business-rule helpers for the UCI Online Retail II paired source (``uci_retail``).

Nothing here is a source module (the leading underscore keeps the generator from loading it).
The independent oracles of :mod:`fincode_synth.paired.sources.uci_retail` call these pure-Python
functions on plain row dicts (``Fixture.rows()``); they never look at the SQL or Pandas references.
Every function cites the ``UCI-...`` rule id it implements (rule texts live in ``uci_retail.RULES``).

Row conventions (``transactions``): ``invoice``/``stock_code``/``description``/``country`` are
``str`` (``description`` may be ``None``), ``quantity``/``line_id`` are ``int``, ``price`` is
``float`` (GBP per unit), ``customer_id`` is ``int`` or ``None`` and ``invoice_date`` is the text
``'YYYY-MM-DD HH:MM:SS'``.
"""
from __future__ import annotations

import datetime as dt
import random
import re
from collections import defaultdict
from typing import Any, Callable, Iterable, Mapping, Sequence

from ...tasks.spec import TaskSpec, Variant

__all__ = [
    "CODE_TYPES", "DUP_KEY", "LINE_TYPES", "NON_PRODUCT_CODES", "Line", "STYLE_ORDER", "UciFactory",
    "classify_stock_code", "day_of", "dup_groups", "frame", "growth_pct", "hour_of", "invoice_number",
    "invoice_prefix", "is_product_code", "iso_weekday", "line_class", "month_of", "orders_of", "pattern_class",
    "prep", "prev_month", "quarter_of", "ratio", "std_description", "top_n", "week_start",
]

# ====================================================================== UCI-004 stock codes
#: Standard merchandise code: 5 digits plus an optional 1-2 letter variant suffix (after trimming).
PRODUCT_CODE = re.compile(r"[0-9]{5}[A-Za-z]{0,2}")
#: Non-standard merchandise codes (dotcom/eBay channel ``DCGS*`` items, ``SP1002``-style codes).
PRODUCT_NONSTANDARD = re.compile(r"DCGS[0-9A-Z]+|SP[0-9]{4}")
#: Service / fee / adjustment codes (exact match, case-sensitive) -> code type.
NON_PRODUCT_CODES: Mapping[str, str] = {
    "POST": "postage", "DOT": "postage", "C2": "postage",
    "M": "manual", "m": "manual",
    "D": "discount",
    "BANK CHARGES": "fee", "AMAZONFEE": "fee", "CRUK": "fee",
    "ADJUST": "adjustment", "ADJUST2": "adjustment", "B": "adjustment",
    "S": "samples",
    "TEST001": "test", "TEST002": "test",
    "PADS": "placeholder",
    "GIFT": "gift_voucher",
}
GIFT_VOUCHER = re.compile(r"gift_[0-9]{4}_[0-9]+")
CODE_TYPES = ("product", "product_nonstandard", "postage", "manual", "discount", "fee", "adjustment", "samples",
              "test", "placeholder", "gift_voucher", "unknown")
PRODUCT_TYPES = frozenset({"product", "product_nonstandard"})


def classify_stock_code(code: str | None) -> str:
    """UCI-004: code type of a stock code. Surrounding blanks are ignored for the pattern tests only
    (``'47503J '`` is a product); the exact-match service list is case-sensitive (``'m'`` is manual)."""
    if code is None:
        return "unknown"
    t = code.strip()
    if PRODUCT_CODE.fullmatch(t):
        return "product"
    if code in NON_PRODUCT_CODES:
        return NON_PRODUCT_CODES[code]
    if GIFT_VOUCHER.fullmatch(t):
        return "gift_voucher"
    if PRODUCT_NONSTANDARD.fullmatch(t):
        return "product_nonstandard"
    return "unknown"


def is_product_code(code: str | None) -> bool:
    """UCI-004: merchandise (standard or non-standard product code)."""
    return classify_stock_code(code) in PRODUCT_TYPES


def pattern_class(code: str) -> str:
    """UCI-024 pattern test on the trimmed code: ``standard`` / ``nonstandard_merchandise`` / ``service``."""
    t = code.strip()
    if PRODUCT_CODE.fullmatch(t):
        return "standard"
    if PRODUCT_NONSTANDARD.fullmatch(t):
        return "nonstandard_merchandise"
    return "service"


# ================================================================ UCI-003/005 invoice prefix
def invoice_prefix(invoice: str) -> str:
    """UCI-003/UCI-005/UCI-024: the leading letter of the invoice number ('C', 'A') or '' for regular."""
    return invoice[0] if invoice and invoice[0].isalpha() else ""


def invoice_number(invoice: str) -> int:
    """UCI-024: the numeric part of the invoice number (prefix letter removed)."""
    return int(invoice[1:] if invoice_prefix(invoice) else invoice)


# ===================================================================== UCI-006..011 classes
LINE_TYPES = ("sale", "return", "non_product", "non_product_reversal", "bad_debt_adjustment",
              "stock_adjustment", "zero_price")


def line_class(r: Mapping[str, Any], product: bool | None = None) -> str:
    """UCI-011: exactly one class per line, first matching rule wins."""
    p = invoice_prefix(r["invoice"])
    prod = is_product_code(r["stock_code"]) if product is None else product
    if p == "A":
        return "bad_debt_adjustment"
    if p == "C":
        return "return" if prod else "non_product_reversal"
    if not prod:
        return "non_product"
    if r["quantity"] < 0:
        return "stock_adjustment"
    if r["price"] == 0:
        return "zero_price"
    return "sale"


# ============================================================================ UCI-017 dates
def month_of(ts: str) -> str:
    return ts[:7]


def day_of(ts: str) -> str:
    return ts[:10]


def hour_of(ts: str) -> int:
    return int(ts[11:13])


def quarter_of(ts: str) -> str:
    return f"{ts[:4]}-Q{(int(ts[5:7]) - 1) // 3 + 1}"


def week_start(ts: str) -> str:
    """UCI-017: Monday of the (Monday-Sunday) week containing the date, ``YYYY-MM-DD``."""
    d = dt.date.fromisoformat(ts[:10])
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def iso_weekday(ts: str) -> int:
    """1 = Monday ... 7 = Sunday."""
    return dt.date.fromisoformat(ts[:10]).isoweekday()


def prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


# ======================================================================== UCI-013 duplicates
DUP_KEY = ("invoice", "stock_code", "description", "quantity", "invoice_date", "price", "customer_id", "country")


def dup_groups(rows: Iterable[Mapping[str, Any]]) -> dict[tuple, list[Mapping[str, Any]]]:
    """UCI-013: lines grouped by all eight published columns (NULL equals NULL; line_id ignored)."""
    g: dict[tuple, list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        g[tuple(r[k] for k in DUP_KEY)].append(r)
    return g


# ===================================================================== UCI-020 descriptions
_SPACES = re.compile(" {2,}")


def std_description(desc: str | None) -> str | None:
    """UCI-020: trim surrounding spaces, collapse internal runs of spaces to one, upper-case."""
    if desc is None:
        return None
    return _SPACES.sub(" ", desc.strip(" ")).upper()


# ======================================================================== enriched lines
class Line(dict):
    """A transactions row plus derived fields (``cls``, ``value``, ``month``, ``day``, ``code_type``)."""


def prep(t: Mapping[str, list[dict[str, Any]]]) -> list[Line]:
    """Enrich every transactions row with its UCI-011 class and UCI-001 value."""
    cache: dict[str, str] = {}
    out: list[Line] = []
    for r in t["transactions"]:
        code = r["stock_code"]
        ct = cache.get(code)
        if ct is None:
            ct = cache[code] = classify_stock_code(code)
        ln = Line(r)
        ln["code_type"] = ct
        ln["cls"] = line_class(r, ct in PRODUCT_TYPES)
        ln["value"] = r["quantity"] * r["price"]
        ln["month"] = month_of(r["invoice_date"])
        ln["day"] = day_of(r["invoice_date"])
        out.append(ln)
    return out


def orders_of(lines: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """UCI-014: orders = invoices with at least one sale line. ``order_ts`` = earliest timestamp of any
    line of the invoice (UCI-017); ``value``/``units``/``sale_lines`` over its sale lines only."""
    inv: dict[str, dict[str, Any]] = {}
    for ln in lines:
        o = inv.get(ln["invoice"])
        if o is None:
            o = inv[ln["invoice"]] = {"invoice": ln["invoice"], "customer_id": ln["customer_id"],
                                      "country": ln["country"], "order_ts": ln["invoice_date"], "value": 0.0,
                                      "units": 0, "sale_lines": 0, "codes": set()}
        o["order_ts"] = min(o["order_ts"], ln["invoice_date"])
        if o["customer_id"] is None:
            o["customer_id"] = ln["customer_id"]
        if ln["cls"] == "sale":
            o["value"] += ln["value"]
            o["units"] += ln["quantity"]
            o["sale_lines"] += 1
            o["codes"].add(ln["stock_code"])
    return {k: v for k, v in inv.items() if v["sale_lines"] > 0}


# ============================================================================ arithmetic
def ratio(num: float | int | None, den: float | int | None) -> float | None:
    """NULL when the denominator is 0 or missing (never infinite, never 0)."""
    if num is None or not den:
        return None
    return num / den


def growth_pct(cur: float | None, prior: float | None) -> float | None:
    """UCI-025: 100 x (current - prior) / prior; NULL when prior is missing or 0."""
    if cur is None or prior is None or prior == 0:
        return None
    return 100.0 * (cur - prior) / prior


def r2(x: float) -> float:
    return float(round(x + 0.0, 2))


def top_n(items: Iterable[tuple[Any, float]], n: int) -> list[tuple[Any, float]]:
    """UCI-021: rank by the measure rounded to 2 dp descending, ties by identifier ascending."""
    return sorted(items, key=lambda kv: (-r2(kv[1]), kv[0]))[:n]


def frame(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> dict[str, Any]:
    return {"columns": list(columns), "rows": [list(r) for r in rows]}


# ============================================================================== factory
STYLE_ORDER = ("formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound")


class UciFactory:
    """Numbers families (``FCS2-UCI-RETAIL-<nnnn>``), picks intent variants and fills TaskSpec fields."""

    def __init__(self, rng: random.Random, base_context: Mapping[str, Any], rules: dict[str, dict[str, Any]],
                 source: Mapping[str, Any], fixtures_real: Sequence[str], fixture_edge: str):
        self.rng = rng
        self.base_context = dict(base_context)
        self.rules = rules
        self.source = dict(source)
        self.real = list(fixtures_real)
        self.edge = fixture_edge
        self.specs: list[TaskSpec] = []

    def variants(self, texts: Mapping[str, str]) -> list[Variant]:
        """``formal`` first (canonical), then a seeded sample of 3 or 4 of the other styles."""
        missing = [s for s in STYLE_ORDER if s not in texts]
        if missing:
            raise ValueError(f"intent styles missing: {missing}")
        others = [s for s in STYLE_ORDER if s != "formal"]
        k = self.rng.choice((3, 4))
        picked = sorted(self.rng.sample(others, k), key=STYLE_ORDER.index)
        out = [Variant("formal", texts["formal"])]
        for s in picked:
            out.append(Variant(s, texts[s], "resolved_by_context" if s == "ambiguous" else "unambiguous"))
        return out

    def add(self, *, template: str, task_type: str, category: str, difficulty: str, texts: Mapping[str, str],
            oracle: Callable, sql: str, pandas: str, contract: Mapping[str, Any], rule_ids: Sequence[str],
            params: Mapping[str, Any], edge: bool = True, compare: Mapping[str, Any] | None = None,
            context: Mapping[str, Any] | None = None, allow_degenerate: bool = False,
            tables: Sequence[str] = ("transactions", "stock_code_types")) -> TaskSpec:
        tid = f"uci.retail.{template}"
        for rid in rule_ids:
            if rid not in self.rules:
                raise KeyError(f"rule {rid} not defined")
            if tid not in self.rules[rid]["applies_to"]:
                self.rules[rid]["applies_to"].append(tid)
        num = len(self.specs) + 1
        fam = f"FCS2-UCI-RETAIL-{num:04d}"
        full_contract = {"output_grain": [], "measures": [], "units": "GBP", "currency_basis": "GBP",
                         "revenue_basis": None, "order_matters": bool((compare or {}).get("order_matters")),
                         **contract}
        # The rule texts are part of the model input (as for SEC): a variant that says "the house ranking
        # rule" or "the usual way" must be resolvable from what the model sees, not from rule ids alone.
        ctx = {**self.base_context, **(context or {})}
        ctx["definitions"] = {
            **{rid: f"{self.rules[rid]['term']}: {self.rules[rid]['definition']}" for rid in sorted(set(rule_ids))},
            **dict((context or {}).get("definitions") or {}),
        }
        spec = TaskSpec(
            family_id=fam, template_id=tid, domain="retail", task_type=task_type, task_category=category,
            difficulty=difficulty, tables=list(tables), variants=self.variants(texts), oracle=oracle,
            fixtures=self.real + ([self.edge] if edge else []), schema_id="uci_retail", sql=sql.strip() + "\n",
            pandas=pandas.strip() + "\n", corpus_base="paired_financial", source=dict(self.source),
            contract=full_contract, compare=dict(compare or {}), rule_ids=sorted(set(rule_ids)),
            eval_tags=["paired_real_world"] + (["financial_edge_case"] if edge else []),
            business_context=ctx, allow_degenerate=allow_degenerate,
            lineage={"template_id": tid, "params": dict(params),
                     "transformations": ["real_data_fixture", "template_instantiation", "paraphrase_variants",
                                         "independent_oracle_validation"]},
        )
        self.specs.append(spec)
        return spec
