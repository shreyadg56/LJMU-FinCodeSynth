"""``uci_retail`` – paired SQL/Pandas tasks over the real UCI Online Retail II transactions (1D).

Source: UCI Machine Learning Repository dataset 502 "Online Retail II" (Chen, D., 2012; DOI
10.24432/C5CG6D; CC BY 4.0): every invoice line of a UK-based online gift-ware retailer (many
wholesale customers) from 2009-12-01 to 2011-12-09, prices in GBP. The workbook was acquired by 1B
(:mod:`fincode_synth.ingest.uci_retail`) from a byte-pinned Hugging Face mirror verified against the
UCI metadata, because the development network blocks the official zip (see ``SOURCE['notes']``).

Schema (one database ``uci_retail``)
------------------------------------
* ``transactions`` – the published flat table, one row per invoice line, snake_case columns,
  values unaltered (descriptions are not trimmed, codes keep their case and blanks, missing
  customers stay NULL) plus ``line_id``, an **added surrogate key** (the 1B workbook line number).
* ``stock_code_types`` – a small **derived** dimension (one row per stock code present) holding the
  UCI-004 product / service classification, so that tasks can state "product lines" precisely.

Fixtures (``build_fixtures``)
-----------------------------
* ``uci_retail__real_2010q4`` – every line dated 2010-10-01..2010-12-31 after the UCI-002 sheet-overlap
  rule (the later sheet's copy of 2010-12-01..09 removed): a full quarter of the real population.
* ``uci_retail__real_2011h1_sample`` – 2011-01-01..2011-06-30, a seeded 45 % sample of customers (all
  their invoices, cancellations included) plus a seeded 45 % sample of the invoices without a
  customer; whole invoices are always kept.
* ``uci_retail__edge`` – hand-crafted lines in the real schema covering every edge case the
  templates claim (cancellations with / without / before a matching sale, non-product codes,
  zero / negative prices, missing customers, exact and near duplicates, description whitespace and
  case, an invoice spanning midnight and a month-end, a gap month, ranking ties).

All records are evaluation-only (slice ``paired_real_world``; never used for training).
"""
from __future__ import annotations

import random
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from ...common.env import repo_root
from ...tasks.fixtures import Column, Fixture, Table
from ._uci_common import (
    CODE_TYPES, DUP_KEY, UciFactory, classify_stock_code, day_of, dup_groups, frame, growth_pct, hour_of,
    invoice_number, invoice_prefix, is_product_code, iso_weekday, month_of, orders_of, pattern_class, prep,
    prev_month, quarter_of, r2, ratio, std_description, top_n, week_start,
)

DB_ID = "uci_retail"
DOMAIN = "retail"

FX_Q4 = f"{DB_ID}__real_2010q4"
FX_H1 = f"{DB_ID}__real_2011h1_sample"
FX_EDGE = f"{DB_ID}__edge"
REAL = [FX_Q4, FX_H1]

MIRROR_REPO = "michaelmallari/online-retail-ii"
MIRROR_REVISION = "433602ba287f8dc687f4ded85148827eeb4b0c68"
MIRROR_SHA256 = "bcbe73b35f5b7babf197fb0cb983a11f5d9ff929078d4aa53d171b1f2df2e980"
INTERIM = Path("data") / "interim" / "uci_online_retail_ii"
SAMPLE_SHARE = 0.45

SOURCE: dict[str, Any] = {
    "dataset": "UCI Online Retail II",
    "data_origin": "derived",
    "license": "CC BY 4.0",
    "url": "https://archive.ics.uci.edu/dataset/502/online+retail+ii",
    "source_version": f"hf-mirror:{MIRROR_REPO}@{MIRROR_REVISION}",
    "citation": "Chen, D. (2012) 'Online Retail II' [Dataset]. UCI Machine Learning Repository. "
                "https://doi.org/10.24432/C5CG6D.",
    "notes": (
        "Workbook online-retail-ii.xlsx (sha256 " + MIRROR_SHA256 + ") taken from the pinned Hugging Face mirror "
        f"{MIRROR_REPO} at revision {MIRROR_REVISION} because the corporate web gateway blocks the official UCI zip "
        "(HTTP 403 'Media Type Blocked'); verified against UCI metadata (sheet names, header, 525,461 + 541,910 = "
        "1,067,371 rows, date range 2009-12-01..2011-12-09); byte identity with the UCI file is unverified "
        "(data/manifests/uci_online_retail_ii.json). Fixtures are slices/samples of the published lines with "
        "values unaltered; the later sheet's duplicate copy of 2010-12-01..09 is removed (UCI-002); line_id is "
        "an added surrogate key; stock_code_types is derived (UCI-027). Evaluation-only: never used for training."
    ),
}

# ===================================================================================== rules
_R = "UCI Online Retail II business rules (FinCodeSynth 1D)"
RULES: dict[str, dict[str, Any]] = {
    "UCI-001": {"term": "line value", "definition": "Line value (GBP) = quantity x price, price being the unit price in "
                "pounds sterling. Values are not rounded until reporting; round (2 dp) only when the task asks.",
                "applies_to": [], "source": _R},
    "UCI-002": {"term": "sheet-overlap rule", "definition": "The published workbook's two sheets (Year 2009-2010, Year "
                "2010-2011) both contain 2010-12-01..2010-12-09 (22,523 line-for-line identical lines). The later "
                "sheet's copy (its lines dated up to the earlier sheet's last timestamp, 2010-12-09 20:01) is removed "
                "before any fixture is built, so every source line appears once in transactions.",
                "applies_to": [], "source": _R},
    "UCI-003": {"term": "cancellation", "definition": "An invoice whose number starts with 'C' is a cancellation (credit "
                "note); its lines normally carry negative quantities and the published data never references the "
                "original invoice. Cancellations are dated by their own invoice_date.",
                "applies_to": [], "source": _R},
    "UCI-004": {"term": "product vs non-product stock code", "definition": "A stock code is merchandise when, after "
                "trimming surrounding blanks, it is 5 digits plus an optional 1-2 letter suffix (85123A, 85123a, "
                "'47503J ') or a non-standard merchandise code (DCGS followed by digits/upper-case letters, SP + 4 "
                "digits). Service codes are non-product: POST, DOT, C2 (postage/carriage), M and m (manual), D "
                "(discount), BANK CHARGES, AMAZONFEE, CRUK (fees), ADJUST, ADJUST2, B (adjustments), S (samples), "
                "TEST001/TEST002 (test), PADS (placeholder), GIFT and gift_0001_NN (gift vouchers); any other code is "
                "'unknown' and non-product. stock_code_types.code_type / is_product hold this classification.",
                "applies_to": [], "source": _R + "; 1B profile (dominant description per code)"},
    "UCI-005": {"term": "bad-debt adjustment", "definition": "Invoices starting with 'A' (stock code B, 'Adjust bad "
                "debt') are accounting adjustments, not sales or returns, and are excluded from every sales measure.",
                "applies_to": [], "source": _R},
    "UCI-006": {"term": "gross product sales", "definition": "Sum of line value over sale lines (UCI-011 class 'sale': "
                "product code, invoice neither 'C' nor 'A', quantity > 0 and price > 0).",
                "applies_to": [], "source": _R},
    "UCI-007": {"term": "returns", "definition": "Sum of line value over return lines (UCI-011 class 'return': lines of "
                "cancellation invoices with product codes). Returns are negative; 'returned units' and 'returned "
                "value' report the magnitude (positive).", "applies_to": [], "source": _R},
    "UCI-008": {"term": "net product sales", "definition": "Gross product sales + returns (returns are negative) = sum of "
                "line value over sale and return lines. Non-product, bad-debt, stock-adjustment and zero-price lines "
                "are never part of it.", "applies_to": [], "source": _R},
    "UCI-009": {"term": "non-product lines", "definition": "Lines of non-product codes outside 'A' invoices: class "
                "non_product (regular invoice) and non_product_reversal (cancellation invoice). They are reported "
                "separately (by stock_code_types.code_type) and never counted as product sales or returns.",
                "applies_to": [], "source": _R},
    "UCI-010": {"term": "stock adjustments and zero-price lines", "definition": "stock_adjustment: a product line on a "
                "regular invoice with quantity < 0 (damages, 'check', lost stock; price 0, no customer) - not a sale or "
                "return. zero_price: a product line on a regular invoice with quantity > 0 and price 0 - a free / "
                "unpriced line, not a sale line. Both are excluded from sales, units and order counts; prices are "
                "never imputed.", "applies_to": [], "source": _R},
    "UCI-011": {"term": "line classification", "definition": "Every line gets exactly one class, first match wins: (1) "
                "bad_debt_adjustment - invoice starts with 'A'; (2) return - invoice starts with 'C' and product code; "
                "(3) non_product_reversal - invoice starts with 'C', non-product code; (4) non_product - non-product "
                "code; (5) stock_adjustment - quantity < 0; (6) zero_price - price = 0; (7) sale - every remaining "
                "line (product code, regular invoice, quantity > 0, price > 0).", "applies_to": [], "source": _R},
    "UCI-012": {"term": "missing customer", "definition": "customer_id NULL means the customer was not recorded (22.5 % "
                "of published lines). Such lines count in sales totals, line counts and order counts but are excluded "
                "from customer counts, customer rankings, cohorts and repeat rates; customer_id is never imputed or "
                "zero-filled.", "applies_to": [], "source": _R},
    "UCI-013": {"term": "exact duplicate line", "definition": "Two lines are exact duplicates when all eight published "
                "columns (invoice, stock_code, description, quantity, invoice_date, price, customer_id, country) are "
                "equal, NULL matching NULL; the surrogate line_id is ignored and no trimming is applied (a description "
                "differing only by a blank is not a duplicate). Duplicates are kept by default; when a task asks for "
                "de-duplication the copy with the lowest line_id is kept.", "applies_to": [], "source": _R},
    "UCI-014": {"term": "order and order value", "definition": "An order is an invoice with at least one sale line. Order "
                "value = sum of its sale-line values (postage and other non-product lines excluded); order units = sum "
                "of its sale-line quantities; order customer/country = the single value on its lines.",
                "applies_to": [], "source": _R},
    "UCI-015": {"term": "average order value", "definition": "AOV = total order value / number of orders in the group, "
                "recomputed from the sums (never an average of averages). Units (lines) per order likewise.",
                "applies_to": [], "source": _R},
    "UCI-016": {"term": "repeat customer", "definition": "A customer (non-NULL customer_id) is a repeat customer when they "
                "placed at least two orders (or the stated minimum) in the scope; repeat rate = repeat customers / "
                "customers with at least one order (NULL when there are none).", "applies_to": [], "source": _R},
    "UCI-017": {"term": "date bucketing", "definition": "Line-level measures use the line's invoice_date: month 'YYYY-MM', "
                "quarter 'YYYY-Qn', day 'YYYY-MM-DD', week = the Monday of its Monday-Sunday week ('YYYY-MM-DD'), hour "
                "0-23, ISO weekday 1 (Monday) .. 7 (Sunday). Order-level measures use the order date = the earliest "
                "invoice_date among the invoice's lines, so an invoice spanning midnight or a month-end is counted "
                "once. Date windows include both end dates.", "applies_to": [], "source": _R},
    "UCI-018": {"term": "country attribution", "definition": "country is the customer's country as published on each "
                "line; names are not normalised (EIRE, RSA, Unspecified, European Community, Channel Islands stay as "
                "published). Order country = invoice country.", "applies_to": [], "source": _R},
    "UCI-019": {"term": "first-purchase cohort", "definition": "A customer's first purchase is their earliest order date "
                "within the data provided; cohort month = its YYYY-MM. Customers with only cancellations or only "
                "non-sale lines have no cohort.", "applies_to": [], "source": _R},
    "UCI-020": {"term": "description standardisation", "definition": "Standardised description = description with "
                "leading/trailing spaces removed, internal runs of spaces collapsed to one space and upper-cased; NULL "
                "stays NULL (never filled). Products are identified by stock_code, not by description.",
                "applies_to": [], "source": _R},
    "UCI-021": {"term": "top-N ranking", "definition": "Rank by the measure (monetary measures rounded to 2 dp) "
                "descending, ties broken by the identifier ascending; return exactly N rows (fewer only when fewer "
                "exist) in rank order.", "applies_to": [], "source": _R},
    "UCI-022": {"term": "return rate", "definition": "Value basis: returned value (magnitude of returns, UCI-007) / gross "
                "product sales; units basis: returned units / units on sale lines. Numerator and denominator are dated "
                "by their own lines; the ratio is NULL when the denominator is 0.", "applies_to": [], "source": _R},
    "UCI-023": {"term": "offsetting and unmatched cancellations", "definition": "A return line with a customer is exactly "
                "offset when the same customer has a sale line of the same stock_code at the same price for exactly "
                "the opposite quantity dated at or before the return. It is unmatched when that customer has no sale "
                "line of the stock_code dated at or before it (within the data provided). Returns without customer_id "
                "are never matched and are counted separately.", "applies_to": [], "source": _R},
    "UCI-024": {"term": "invoice and stock-code parsing", "definition": "Invoice type from the first character: 'C' "
                "cancellation, 'A' adjustment, otherwise regular (all digits); invoice number = the digits after the "
                "prefix as an integer. Stock-code pattern class on the trimmed code: 'standard' = 5 digits plus 0-2 "
                "letters; 'nonstandard_merchandise' = DCGS followed by digits/upper-case letters, or SP + 4 digits; "
                "otherwise 'service'.", "applies_to": [], "source": _R},
    "UCI-025": {"term": "month-over-month growth", "definition": "growth % = 100 x (current month - previous calendar "
                "month) / previous calendar month; NULL when the previous calendar month has no value or is 0 (a gap "
                "month is never skipped over).", "applies_to": [], "source": _R},
    "UCI-026": {"term": "share of total", "definition": "share % = 100 x group value / total of the same scope; NULL when "
                "the total is 0.", "applies_to": [], "source": _R},
    "UCI-027": {"term": "derived stock_code_types dimension", "definition": "stock_code_types is derived by FinCodeSynth "
                "from the stock codes present in each fixture using UCI-004 (one row per exact stock_code, blanks and "
                "case preserved); it is not part of the published data.", "applies_to": [], "source": _R},
}

BASE_CONTEXT: dict[str, Any] = {
    "reporting_currency": "GBP",
    "as_of_date": None,
    "fiscal_year_start_month": None,
    "calendar": "calendar months and quarters (no fiscal calendar); UK local timestamps",
    "revenue_basis": "net product sales = gross product sales (sale lines) + returns (product lines of 'C' cancellation "
                     "invoices, negative); line value = quantity * price; postage, fees, discounts, manual, samples, "
                     "gift vouchers, stock adjustments, zero-price lines and 'A' bad-debt adjustments are excluded",
    "line_classes": "first match wins: 'A' invoice -> bad_debt_adjustment; 'C' invoice -> return (product code) or "
                    "non_product_reversal; non-product code -> non_product; quantity < 0 -> stock_adjustment; price = 0 "
                    "-> zero_price; otherwise sale. Product codes: stock_code_types.is_product = 1",
    "order_definition": "an order is an invoice with at least one sale line; order value = sum of its sale-line values; "
                        "order date = earliest invoice_date on the invoice",
    "customer_policy": "customer_id NULL = customer not recorded: included in sales totals and order counts, excluded "
                       "from customer counts and customer-level metrics; never imputed",
    "duplicate_policy": "exact duplicate = all eight published columns equal (NULL = NULL), line_id ignored; kept unless "
                        "a task asks to de-duplicate (keep the lowest line_id)",
    "country_policy": "country as published (EIRE, RSA, Unspecified not normalised)",
    "data_scope": "each database holds a slice of the published UCI Online Retail II lines (a full calendar quarter, a "
                  "seeded customer/invoice sample, or hand-made edge cases); answer over all rows provided",
}


# ===================================================================================== schema
def _tables() -> dict[str, Table]:
    tx = Table("transactions", [
        Column("line_id", "integer", "Surrogate line key added by FinCodeSynth (the 1B workbook line number); not in the "
               "published file", nullable=False, primary_key=True, additivity="identifier"),
        Column("invoice", "text", "Invoice number as published: 6 digits; prefix 'C' = cancellation (credit note), 'A' = "
               "bad-debt adjustment", nullable=False, additivity="identifier"),
        Column("stock_code", "text", "Item code as published, byte for byte (may carry a trailing blank or a lower-case "
               "suffix); service codes such as POST, DOT, M, D, BANK CHARGES are not products (see stock_code_types)",
               nullable=False, foreign_key="stock_code_types.stock_code", additivity="attribute"),
        Column("description", "text", "Item name as published - not trimmed; may have surrounding or repeated blanks, "
               "mixed case, free-text notes on stock adjustments, or be NULL", nullable=True, additivity="attribute"),
        Column("quantity", "integer", "Units on the line; negative on cancellation lines and on stock adjustments",
               unit="units", nullable=False, additivity="additive"),
        Column("invoice_date", "datetime", "Invoice date and time, UK local time, minute resolution "
               "('YYYY-MM-DD HH:MM:SS')", nullable=False, additivity="attribute"),
        Column("price", "decimal", "Unit price in GBP (pounds sterling per unit); 0 on free/unpriced lines; negative only "
               "on bad-debt adjustments; non-additive", unit="GBP", nullable=False, additivity="non_additive"),
        Column("customer_id", "integer", "Pseudonymous 5-digit customer number; NULL when not recorded (never imputed)",
               nullable=True, additivity="identifier"),
        Column("country", "text", "Customer country as published (EIRE, RSA, Unspecified, European Community kept as-is)",
               nullable=False, additivity="attribute"),
    ], description="UCI Online Retail II invoice lines as published (one row per invoice line; values unaltered). "
                   "line value = quantity * price in GBP. The later sheet's duplicate copy of 2010-12-01..09 has been "
                   "removed (UCI-002).")
    types = Table("stock_code_types", [
        Column("stock_code", "text", "Stock code exactly as it appears in transactions", nullable=False,
               primary_key=True, additivity="identifier"),
        Column("code_type", "text", "Derived classification of the code (UCI-004)", nullable=False,
               allowed_values=CODE_TYPES, additivity="attribute"),
        Column("is_product", "boolean", "1 for merchandise (code_type product or product_nonstandard), 0 for service, "
               "fee, adjustment and voucher codes", nullable=False, additivity="attribute"),
    ], description="Derived dimension (not published): one row per stock code present, classified by rule UCI-004.")
    return {"transactions": tx, "stock_code_types": types}


def _fixture(fid: str, rows: list[dict[str, Any]], kind: str, description: str,
             context: dict[str, Any] | None = None) -> Fixture:
    tabs = _tables()
    tabs["transactions"].rows = sorted(rows, key=lambda r: r["line_id"])
    codes = sorted({r["stock_code"] for r in rows})
    tabs["stock_code_types"].rows = [{"stock_code": c, "code_type": classify_stock_code(c),
                                      "is_product": is_product_code(c)} for c in codes]
    return Fixture(fid, tabs, description, kind=kind, business_context=dict(context or {}))


# ============================================================================== real fixtures
def _read_real() -> Any:
    import pandas as pd  # noqa: PLC0415 - only needed to read the 1B parquet

    path = repo_root() / INTERIM / "online_retail_ii.parquet"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found: run `python -m fincode_synth.ingest.uci_retail transform` (1B)")
    df = pd.read_parquet(path)
    sheets = sorted(df["sheet"].dropna().unique())
    earlier, later = sheets[0], sheets[1]
    cutoff = df.loc[df["sheet"] == earlier, "invoice_date"].max()
    overlap = (df["sheet"] == later) & (df["invoice_date"] <= cutoff)  # UCI-002
    return df[~overlap].copy(), int(overlap.sum())


def _to_rows(df: Any) -> list[dict[str, Any]]:
    import pandas as pd  # noqa: PLC0415

    def opt_int(v: Any) -> int | None:
        return None if v is pd.NA or v is None else int(v)

    def opt_str(v: Any) -> str | None:
        return None if v is pd.NA or v is None or (isinstance(v, float) and v != v) else str(v)

    ts = df["invoice_date"].dt.strftime("%Y-%m-%d %H:%M:%S").tolist()
    cols = [df[c].astype(object).tolist() for c in
            ("line_id", "invoice", "stock_code", "description", "quantity", "price", "customer_id", "country")]
    out = []
    for (lid, inv, sc, desc, q, p, cid, ctry), t in zip(zip(*cols), ts):
        out.append({"line_id": int(lid), "invoice": str(inv), "stock_code": str(sc), "description": opt_str(desc),
                    "quantity": int(q), "invoice_date": t, "price": float(p), "customer_id": opt_int(cid),
                    "country": str(ctry)})
    return out


def real_fixtures(seed: int) -> list[Fixture]:
    import pandas as pd  # noqa: PLC0415

    df, n_overlap = _read_real()
    q4 = df[(df["invoice_date"] >= "2010-10-01") & (df["invoice_date"] < "2011-01-01")]
    h1 = df[(df["invoice_date"] >= "2011-01-01") & (df["invoice_date"] < "2011-07-01")]
    rng = random.Random(seed)
    # invoice -> customer (no published invoice mixes a known and a missing customer)
    inv_cust: dict[str, int | None] = {}
    for inv, cid in zip(h1["invoice"].tolist(), h1["customer_id"].astype(object).tolist()):
        c = None if cid is None or cid is pd.NA else int(cid)
        if inv not in inv_cust or inv_cust[inv] is None:
            inv_cust[inv] = c
    customers = sorted({c for c in inv_cust.values() if c is not None})
    anon = sorted(i for i, c in inv_cust.items() if c is None)
    keep_c = set(rng.sample(customers, round(len(customers) * SAMPLE_SHARE)))
    keep_i = set(rng.sample(anon, round(len(anon) * SAMPLE_SHARE)))
    keep_inv = {i for i, c in inv_cust.items() if (c in keep_c if c is not None else i in keep_i)}
    h1s = h1[h1["invoice"].isin(keep_inv)]
    q4_rows, h1_rows = _to_rows(q4), _to_rows(h1s)
    return [
        _fixture(FX_Q4, q4_rows, "real_sample",
                 f"UCI Online Retail II, every published line dated 2010-10-01..2010-12-31 ({len(q4_rows):,} lines) after "
                 f"the sheet-overlap rule UCI-002 ({n_overlap:,} later-sheet copies of 2010-12-01..09 removed from the "
                 "full data). Values unaltered.",
                 {"period": "2010-10-01..2010-12-31", "sampling": "none (full population)",
                  "source_version": SOURCE["source_version"]}),
        _fixture(FX_H1, h1_rows, "real_sample",
                 f"UCI Online Retail II, 2011-01-01..2011-06-30: seeded {SAMPLE_SHARE:.0%} sample of customers "
                 f"({len(keep_c):,} of {len(customers):,}, all their invoices incl. cancellations) plus a seeded "
                 f"{SAMPLE_SHARE:.0%} sample of invoices without a customer ({len(keep_i):,} of {len(anon):,}); whole "
                 f"invoices kept ({len(h1_rows):,} lines). Values unaltered.",
                 {"period": "2011-01-01..2011-06-30", "sampling": f"customers and anonymous invoices, share {SAMPLE_SHARE}",
                  "seed": seed, "source_version": SOURCE["source_version"]}),
    ]


# ============================================================================== edge fixture
UK, IE, DE, FR, BE, XX = "United Kingdom", "EIRE", "Germany", "France", "Belgium", "Unspecified"
HH = "WHITE HANGING HEART T-LIGHT HOLDER"
CAKE = "REGENCY CAKESTAND 3 TIER"
BOX = "STRAWBERRY CERAMIC TRINKET BOX"
BIRD = "ASSORTED COLOUR BIRD ORNAMENT"
BAG = "LUNCH BAG RED RETROSPOT"
CRAFT = "PAPER CRAFT , LITTLE BIRDIE"

#: (invoice, stock_code, description, quantity, invoice_date, price, customer_id, country)  -- comment = edge case
EDGE_LINES: list[tuple[Any, ...]] = [
    ("536500", "85123A", HH, 6, "2010-12-01 08:26:00", 2.55, 90001, UK),          # normal order with postage
    ("536500", "22423", CAKE, 2, "2010-12-01 08:26:00", 12.75, 90001, UK),
    ("536500", "POST", "POSTAGE", 1, "2010-12-01 08:26:00", 18.0, 90001, UK),     # non-product on a sale invoice
    ("536501", "21232", BOX, 12, "2010-12-05 10:15:00", 1.25, 90002, UK),
    ("536501", "21232", BOX, 12, "2010-12-05 10:15:00", 1.25, 90002, UK),         # exact duplicate
    ("536501", "84879", " ASSORTED COLOUR BIRD ORNAMENT ", 8, "2010-12-05 10:15:00", 1.69, 90002, UK),  # blanks
    ("536502", "23843", CRAFT, 500, "2010-12-09 09:15:00", 2.08, 90003, IE),      # large sale ...
    ("C536503", "23843", CRAFT, -500, "2010-12-09 09:27:00", 2.08, 90003, IE),    # ... exactly offset same day
    ("536504", "20725", BAG, 10, "2010-12-14 12:00:00", 1.65, None, UK),          # missing customer
    ("536504", "20725", BAG, 10, "2010-12-14 12:00:00", 1.65, None, UK),          # exact duplicate, NULL customer
    ("536504", "DOT", "DOTCOM POSTAGE", 1, "2010-12-14 12:00:00", 45.5, None, UK),
    ("536504", "85123a", HH + "  ", 4, "2010-12-14 12:00:00", 2.95, None, UK),    # lower-case suffix code
    ("536505", "21232", None, -24, "2010-12-15 14:00:00", 0.0, None, UK),         # stock adjustment, NULL description
    ("536505", "21232", None, -24, "2010-12-15 14:00:00", 0.0, None, UK),         # exact duplicate with NULLs
    ("536506", "84879", "damaged", -3, "2010-12-16 09:00:00", 0.0, None, UK),     # stock adjustment with a note
    ("536506", "20725", " DAMAGED ", -2, "2010-12-16 09:00:00", 0.0, None, UK),   # same note, other case/blanks
    ("C536507", "22423", CAKE, -1, "2010-12-20 11:00:00", 12.75, 90001, UK),      # partial return (sold 2)
    ("C536508", "21232", BOX, -6, "2010-12-20 11:30:00", 1.25, 90006, UK),        # return, customer never bought
    ("C536509", "M", "Manual", -1, "2010-12-21 10:00:00", 35.0, 90002, UK),       # non-product reversal
    ("536510", "gift_0001_20", "Dotcomgiftshop Gift Voucher £20.00", 1, "2010-12-21 15:00:00", 17.02, None, UK),
    ("536511", "21232", BOX, 12, "2010-12-31 23:58:00", 1.25, 90004, DE),         # year-end order
    ("536512", "85123A", HH, 6, "2011-01-31 23:59:00", 2.55, 90004, DE),          # invoice spanning midnight ...
    ("536512", "22423", CAKE, 1, "2011-02-01 00:01:00", 12.75, 90004, DE),        # ... and a month-end
    ("536512", "POST", "POSTAGE", 1, "2011-02-01 00:01:00", 18.0, 90004, DE),
    ("C536525", "84879", BIRD, -4, "2011-01-03 10:00:00", 1.69, 90010, XX),       # cancellation BEFORE the sale
    ("536513", "84879", BIRD, 16, "2011-01-05 10:00:00", 1.69, 90001, UK),        # repeat order
    ("536513", "47503J ", "SET OF 3 BUTTERFLY  COOKIE CUTTERS", 3, "2011-01-05 10:00:00", 1.25, 90001, UK),  # code blank
    ("536514", "DCGS0058", "MISO PRETTY  GUM", 2, "2011-01-07 13:00:00", 0.83, None, UK),  # non-standard product
    ("536515", "22423", "regency cakestand 3 tier", 1, "2011-01-10 09:30:00", 10.95, 90005, FR),  # lower case
    ("536516", "22423", CAKE, 1, "2011-01-12 09:30:00", 10.95, 90005, BE),        # same customer, other country
    ("536517", "21232", BOX, 1, "2011-01-14 16:00:00", 0.0, 90007, UK),           # zero price ...
    ("536517", "84879", BIRD, 2, "2011-01-14 16:00:00", 0.0, 90007, UK),          # ... invoice is not an order
    ("C536518", "D", "Discount", -1, "2011-01-15 12:00:00", 5.0, 90003, IE),      # discount reversal
    ("536519", "20725", BAG, 10, "2011-01-18 10:00:00", 1.65, 90008, DE),         # spend tie ...
    ("536520", "20725", BAG, 10, "2011-01-18 10:05:00", 1.65, 90009, FR),         # ... broken by customer_id
    ("A536521", "B", "Adjust bad debt", 1, "2011-01-19 11:00:00", -1500.0, None, UK),  # bad debt, negative price
    ("536522", "BANK CHARGES", "Bank Charges", 1, "2011-01-20 10:00:00", 15.0, None, UK),
    ("C536523", "AMAZONFEE", "AMAZON FEE", -1, "2011-01-21 10:00:00", 120.0, None, UK),
    ("536524", "PADS", "PADS TO MATCH ALL CUSHIONS", 1, "2011-01-24 10:00:00", 0.001, 90010, XX),  # sub-penny price
    ("536524", "84879", "ASSORTED     COLOUR BIRD ORNAMENT", 4, "2011-01-24 10:00:00", 1.69, 90010, XX),  # 5 blanks
    ("C536526", "20725", BAG, -10, "2011-01-25 09:00:00", 1.65, None, UK),        # return without customer
    ("536529", "C2", "CARRIAGE", 1, "2011-02-10 12:00:00", 50.0, 90003, IE),      # carriage-only invoice
    ("C536530", "POST", "POSTAGE", -1, "2011-02-11 12:00:00", 18.0, 90001, UK),   # postage reversal
    ("536527", "85123A", HH, 12, "2011-02-28 17:00:00", 2.55, 90003, IE),         # month-end (Feb)
    ("536527", "85123A", HH, 12, "2011-02-28 17:00:00", 2.55, 90003, IE),         # exact duplicate
    ("536527", "85123A", HH + " ", 12, "2011-02-28 17:00:00", 2.55, 90003, IE),   # near duplicate (blank)
    ("C536528", "85123A", HH, -12, "2011-02-28 18:00:00", 2.55, 90003, IE),       # exact offset
    ("536531", "22423", CAKE, 3, "2011-04-01 08:00:00", 12.75, 90001, UK),        # after a gap month (no March)
    ("536531", "21232", BOX, 24, "2011-04-01 08:00:00", 1.06, 90001, UK),
    ("536533", "M", "Manual", 1, "2011-04-12 10:00:00", 2.5, 90002, UK),          # manual-only invoice
    ("536534", "TEST001", "This is a test product.", 5, "2011-04-15 10:00:00", 4.5, None, UK),
    ("536535", "84879", BIRD, 8, "2011-04-20 10:00:00", 1.69, 90002, UK),         # repeat order
    ("C536536", "S", "SAMPLES", -1, "2011-04-21 10:00:00", 30.0, None, UK),
    ("536537", "ADJUST", "Adjustment by john on 26/01/2010 16", 1, "2011-04-22 10:00:00", 10.0, 90004, DE),
    ("536538", "m", "Manual", 1, "2011-04-22 11:00:00", 1.0, 90004, DE),          # lower-case service code
    ("C536532", "22423", CAKE, -3, "2011-04-30 20:00:00", 12.75, 90001, UK),      # month-end offset return
]


def edge_fixture() -> Fixture:
    rows = []
    for i, (inv, sc, desc, q, ts, p, cid, ctry) in enumerate(EDGE_LINES, start=1):
        rows.append({"line_id": i, "invoice": inv, "stock_code": sc, "description": desc, "quantity": q,
                     "invoice_date": ts, "price": p, "customer_id": cid, "country": ctry})
    return _fixture(FX_EDGE, rows, "edge",
                    f"Hand-crafted UCI-schema lines ({len(rows)}) covering cancellations with/without/before a matching "
                    "sale, partial and exact offsets, non-product and service codes (incl. lower-case 'm', sub-penny "
                    "PADS), bad-debt adjustment, stock adjustments, zero-price-only invoice, missing customers, exact "
                    "duplicates with NULLs, a near duplicate, description blanks/case, a code with a trailing blank, "
                    "an invoice spanning midnight and a month-end, a gap month and ranking ties.",
                    {"period": "2010-12-01..2011-04-30"})


def build_fixtures(seed: int) -> list[Fixture]:
    return real_fixtures(seed) + [edge_fixture()]


# =================================================================================== fragments
SQL_LINES = """WITH lines AS (
  SELECT x.line_id, x.invoice, x.stock_code, x.description, x.quantity, x.invoice_date, x.price,
         x.customer_id, x.country, t.code_type,
         x.quantity * x.price AS line_value,
         strftime('%Y-%m', x.invoice_date) AS month,
         CASE
           WHEN substr(x.invoice, 1, 1) = 'A' THEN 'bad_debt_adjustment'
           WHEN substr(x.invoice, 1, 1) = 'C' AND t.is_product = 1 THEN 'return'
           WHEN substr(x.invoice, 1, 1) = 'C' THEN 'non_product_reversal'
           WHEN t.is_product = 0 THEN 'non_product'
           WHEN x.quantity < 0 THEN 'stock_adjustment'
           WHEN x.price = 0 THEN 'zero_price'
           ELSE 'sale'
         END AS line_type
  FROM transactions x
  JOIN stock_code_types t ON t.stock_code = x.stock_code
)"""

SQL_ORDERS = """, orders AS (
  SELECT invoice, MIN(customer_id) AS customer_id, MIN(country) AS country, MIN(invoice_date) AS order_ts,
         SUM(CASE WHEN line_type = 'sale' THEN line_value ELSE 0 END) AS order_value,
         SUM(CASE WHEN line_type = 'sale' THEN quantity ELSE 0 END) AS order_units,
         SUM(CASE WHEN line_type = 'sale' THEN 1 ELSE 0 END) AS sale_lines
  FROM lines
  GROUP BY invoice
  HAVING SUM(CASE WHEN line_type = 'sale' THEN 1 ELSE 0 END) > 0
)"""

PD_LINES = """tx = transactions.merge(stock_code_types, on='stock_code', how='left')
product = tx['is_product'].astype(bool)
prefix = tx['invoice'].str[:1]
tx['line_value'] = tx['quantity'] * tx['price']
tx['month'] = tx['invoice_date'].dt.strftime('%Y-%m')
tx['line_type'] = 'sale'
tx.loc[tx['price'] == 0, 'line_type'] = 'zero_price'
tx.loc[tx['quantity'] < 0, 'line_type'] = 'stock_adjustment'
tx.loc[~product, 'line_type'] = 'non_product'
tx.loc[(prefix == 'C') & ~product, 'line_type'] = 'non_product_reversal'
tx.loc[(prefix == 'C') & product, 'line_type'] = 'return'
tx.loc[prefix == 'A', 'line_type'] = 'bad_debt_adjustment'
"""

PD_ORDERS = """is_sale = tx['line_type'] == 'sale'
tx['sale_value'] = tx['line_value'].where(is_sale, 0.0)
tx['sale_units'] = tx['quantity'].where(is_sale, 0)
tx['sale_line'] = is_sale.astype(int)
orders = tx.groupby('invoice', as_index=False).agg(customer_id=('customer_id', 'min'), country=('country', 'min'),
                                                   order_ts=('invoice_date', 'min'), order_value=('sale_value', 'sum'),
                                                   order_units=('sale_units', 'sum'), sale_lines=('sale_line', 'sum'))
orders = orders[orders['sale_lines'] > 0]
"""

SALE_RET = "line_type IN ('sale', 'return')"
PD_SALE_RET = "tx['line_type'].isin(['sale', 'return'])"


class Scope:
    def __init__(self, key: str, label: str, short: str, sql: str, pd_cond: str | None, fn: Callable[[str], bool]):
        self.key, self.label, self.short, self.sql_cond, self.pd_cond, self.fn = key, label, short, sql, pd_cond, fn

    def sql(self, col: str = "country") -> str:
        return f" AND {col} {self.sql_cond}" if self.sql_cond else ""

    def pd(self, var: str) -> str:
        return f"{var} = {var}[{var}['country']{self.pd_cond}]\n" if self.pd_cond else ""


SCOPES = {
    "all": Scope("all", "all countries", "all countries", "", None, lambda c: True),
    "uk": Scope("uk", "customers in the United Kingdom", "UK", "= 'United Kingdom'", " == 'United Kingdom'",
                lambda c: c == UK),
    "non_uk": Scope("non_uk", "customers outside the United Kingdom", "non-UK (export)", "<> 'United Kingdom'",
                    " != 'United Kingdom'", lambda c: c != UK),
    "eire": Scope("eire", "customers in EIRE (Ireland, as published)", "EIRE", "= 'EIRE'", " == 'EIRE'",
                  lambda c: c == IE),
    "de_fr": Scope("de_fr", "customers in Germany or France", "Germany+France", "IN ('Germany', 'France')",
                   ".isin(['Germany', 'France'])", lambda c: c in (DE, FR)),
}

R_NET = ["UCI-001", "UCI-003", "UCI-004", "UCI-005", "UCI-006", "UCI-007", "UCI-008", "UCI-011"]
R_ORD = ["UCI-001", "UCI-004", "UCI-006", "UCI-011", "UCI-014", "UCI-017"]


def _cols(cols: list[str]) -> str:
    return ", ".join(cols)


def _lines_in(t, scope: Scope | None = None, classes=("sale", "return")):
    return [ln for ln in prep(t) if ln["cls"] in classes and (scope is None or scope.fn(ln["country"]))]


# ================================================================================= templates
def _t_net_sales_by_month(f: UciFactory) -> None:
    for sk, bridge in (("all", True), ("uk", False), ("non_uk", True), ("eire", False), ("de_fr", True)):
        sc = SCOPES[sk]
        cols = ["month", "gross_product_sales", "returns", "net_product_sales"] if bridge else ["month", "net_product_sales"]
        if bridge:
            sel = ("SELECT month,\n       SUM(CASE WHEN line_type = 'sale' THEN line_value ELSE 0 END) AS gross_product_sales,\n"
                   "       SUM(CASE WHEN line_type = 'return' THEN line_value ELSE 0 END) AS returns,\n"
                   "       SUM(line_value) AS net_product_sales\n")
            pdx = ("s = s.assign(gross=s['line_value'].where(s['line_type'] == 'sale', 0.0),\n"
                   "             ret=s['line_value'].where(s['line_type'] == 'return', 0.0))\n"
                   "result = s.groupby('month', as_index=False).agg(gross_product_sales=('gross', 'sum'),\n"
                   "                                               returns=('ret', 'sum'),\n"
                   "                                               net_product_sales=('line_value', 'sum'))\n")
        else:
            sel = "SELECT month, SUM(line_value) AS net_product_sales\n"
            pdx = ("result = s.groupby('month', as_index=False)['line_value'].sum()\n"
                   "result = result.rename(columns={'line_value': 'net_product_sales'})\n")
        sql = SQL_LINES + "\n" + sel + f"FROM lines\nWHERE {SALE_RET}{sc.sql()}\nGROUP BY month"
        pd_ = PD_LINES + f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s") + pdx

        def oracle(t, cols=cols, sc=sc, bridge=bridge):
            acc: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
            for ln in _lines_in(t, sc):
                acc[ln["month"]][0 if ln["cls"] == "sale" else 1] += ln["value"]
            return frame(cols, [[m, g, r, g + r] if bridge else [m, g + r] for m, (g, r) in sorted(acc.items())])

        c = _cols(cols)
        what = "gross product sales, returns and net product sales" if bridge else "net product sales"
        texts = {
            "formal": f"For {sc.label}, report {what} by calendar month (YYYY-MM of invoice_date). Gross product sales are "
                      f"sale lines (quantity x price), returns are product lines of 'C' cancellation invoices (negative) "
                      f"and net = gross + returns; exclude non-product codes and 'A' bad-debt adjustments. Return "
                      f"columns: {c}.",
            "conversational": f"Could you show me, month by month, how much {sc.short} merchandise we sold"
                              f"{', what came back as cancellations' if bridge else ''} and the net figure? Leave out "
                              f"postage, fees and other non-product codes. Columns: {c}.",
            "abbreviated": f"monthly {'gross/returns/net' if bridge else 'net'} product sales, {sc.short}, ex non-product "
                           f"& bad debt -> {c}",
            "business_terminology": f"Monthly {'net sales bridge' if bridge else 'net merchandise sales'} for {sc.short}: "
                                    f"gross merchandise sales less credit notes on product lines; service codes and "
                                    f"bad-debt write-offs out of scope. Columns: {c}.",
            "ambiguous": f"What were {'the sales bridge figures' if bridge else 'net sales'} per month for {sc.short}, "
                         f"on our standard revenue basis? Columns: {c}.",
            "compound": f"Classify every line (sale, return, non-product, adjustment ...), keep the product sale and return "
                        f"lines of {sc.short}, bucket them by the YYYY-MM of invoice_date and "
                        f"{'total the sale values, the return values and both together' if bridge else 'sum their values'}"
                        f". Return {c}.",
        }
        f.add(template="net_sales_by_month", task_type="net_sales_by_month", category="aggregation",
              difficulty="intermediate" if bridge else "basic", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["month"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              rule_ids=R_NET + ["UCI-009", "UCI-017", "UCI-018"], params={"scope": sk, "bridge": bridge})


def _t_net_sales_by_country(f: UciFactory) -> None:
    for sk, thr, with_orders in (("all", None, False), ("non_uk", None, False), ("all", 2000, False),
                                 ("all", None, True)):
        sc = SCOPES[sk]
        cols = ["country", "orders", "net_product_sales"] if with_orders else ["country", "net_product_sales"]
        osql = "COUNT(DISTINCT CASE WHEN line_type = 'sale' THEN invoice END) AS orders, " if with_orders else ""
        sql = (SQL_LINES + f"\nSELECT country, {osql}SUM(line_value) AS net_product_sales\nFROM lines\n"
               f"WHERE {SALE_RET}{sc.sql()}\nGROUP BY country" + (f"\nHAVING ROUND(SUM(line_value), 2) > {thr}" if thr else ""))
        pd_ = PD_LINES + f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s")
        if with_orders:
            pd_ += ("s = s.assign(order_invoice=s['invoice'].where(s['line_type'] == 'sale'))\n"
                    "result = s.groupby('country', as_index=False).agg(orders=('order_invoice', 'nunique'),\n"
                    "                                                 net_product_sales=('line_value', 'sum'))\n")
        else:
            pd_ += ("result = s.groupby('country', as_index=False).agg(net_product_sales=('line_value', 'sum'))\n")
        if thr:
            pd_ += f"result = result[result['net_product_sales'].round(2) > {thr}]\n"

        def oracle(t, cols=cols, sc=sc, thr=thr, with_orders=with_orders):
            net: dict[str, float] = defaultdict(float)
            inv: dict[str, set] = defaultdict(set)
            for ln in _lines_in(t, sc):
                net[ln["country"]] += ln["value"]
                if ln["cls"] == "sale":
                    inv[ln["country"]].add(ln["invoice"])
            rows = [[k, len(inv[k]), v] if with_orders else [k, v] for k, v in sorted(net.items())
                    if thr is None or r2(v) > thr]
            return frame(cols, rows)

        c = _cols(cols)
        extra = (f" Keep only countries whose net product sales, rounded to 2 dp, exceed {thr:,} GBP." if thr else "")
        ordtxt = " and the number of orders (invoices with at least one sale line)" if with_orders else ""
        texts = {
            "formal": f"Report net product sales (sale lines plus product returns, GBP) by country for {sc.label}"
                      f"{ordtxt}, using country as published.{extra} Return columns: {c}.",
            "conversational": f"How much did we net per country{' and how many orders' if with_orders else ''} "
                              f"({sc.short}), counting product sales minus cancellations only?"
                              f"{' Only show countries above ' + format(thr, ',') + ' GBP.' if thr else ''} I need {c}.",
            "abbreviated": f"net product sales by country, {sc.short}{', +orders' if with_orders else ''}"
                           f"{', > ' + str(thr) + ' GBP' if thr else ''} -> {c}",
            "business_terminology": f"Net merchandise revenue by customer country ({sc.short}), credit notes netted, "
                                    f"service codes and bad-debt adjustments excluded{ordtxt}."
                                    f"{' Materiality threshold ' + format(thr, ',') + ' GBP.' if thr else ''} "
                                    f"Columns: {c}.",
            "ambiguous": f"Give me net sales by country for {sc.short}{' with order counts' if with_orders else ''}"
                         f"{' for the bigger markets (over ' + format(thr, ',') + ' GBP)' if thr else ''}. Columns: {c}.",
            "compound": f"Keep product sale and return lines of {sc.short}, group them by country, sum quantity x price"
                        f"{' and count distinct invoices that carry a sale line' if with_orders else ''}"
                        f"{', then drop countries at or below ' + str(thr) + ' GBP' if thr else ''}. Return {c}.",
        }
        f.add(template="net_sales_by_country", task_type="net_sales_by_country", category="aggregation",
              difficulty="basic", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["country"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              rule_ids=R_NET + ["UCI-018"] + (["UCI-014"] if with_orders else []),
              params={"scope": sk, "threshold": thr, "orders": with_orders}, edge=thr is None)


def _t_top_products(f: UciFactory) -> None:
    for n, sk in ((5, "all"), (10, "all"), (5, "non_uk"), (10, "uk")):
        sc = SCOPES[sk]
        cols = ["stock_code", "net_units", "net_product_sales"]
        sql = (SQL_LINES + "\nSELECT stock_code, SUM(quantity) AS net_units, ROUND(SUM(line_value), 2) AS net_product_sales\n"
               f"FROM lines\nWHERE {SALE_RET}{sc.sql()}\nGROUP BY stock_code\n"
               f"ORDER BY net_product_sales DESC, stock_code ASC\nLIMIT {n}")
        pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s") +
               "g = s.groupby('stock_code', as_index=False).agg(net_units=('quantity', 'sum'),\n"
               "                                               net_product_sales=('line_value', 'sum'))\n"
               "g['net_product_sales'] = g['net_product_sales'].round(2)\n"
               f"result = g.sort_values(['net_product_sales', 'stock_code'], ascending=[False, True]).head({n})\n")

        def oracle(t, cols=cols, sc=sc, n=n):
            units: dict[str, int] = defaultdict(int)
            val: dict[str, float] = defaultdict(float)
            for ln in _lines_in(t, sc):
                units[ln["stock_code"]] += ln["quantity"]
                val[ln["stock_code"]] += ln["value"]
            return frame(cols, [[k, units[k], r2(v)] for k, v in top_n(val.items(), n)])

        c = _cols(cols)
        texts = {
            "formal": f"List the top {n} stock codes by net product sales (sale lines plus product returns, GBP) for "
                      f"{sc.label}, with net units. Round net product sales to 2 decimal places, order by it descending "
                      f"and break ties by stock_code ascending. Return columns: {c}.",
            "conversational": f"Which {n} products earned the most for us ({sc.short}) after cancellations? Give net units "
                              f"and net sales to the penny, best first (ties alphabetical by code). Columns: {c}.",
            "abbreviated": f"top {n} stock codes by net product sales (2dp), {sc.short}, desc, tie stock_code asc -> {c}",
            "business_terminology": f"Top-{n} SKU ranking on net merchandise revenue (gross less credit notes) for "
                                    f"{sc.short}, with net units; values to 2 dp, ranked descending, ties by SKU code. "
                                    f"Columns: {c}.",
            "ambiguous": f"Who are our best-selling {n} products by net sales for {sc.short}? Rank them using the house "
                         f"ranking rule. Columns: {c}.",
            "compound": f"Take product sale and return lines of {sc.short}, total quantity and quantity x price per "
                        f"stock_code, round the value to 2 dp, sort by it descending then stock_code ascending, and keep "
                        f"the first {n} rows as {c}.",
        }
        f.add(template="top_products_by_net_sales", task_type="top_n_ranking", category="aggregation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["stock_code"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              compare={"order_matters": True, "round_dp": 2}, rule_ids=R_NET + ["UCI-021"],
              params={"n": n, "scope": sk})


def _t_line_class_summary(f: UciFactory) -> None:
    for variant in ("all", "missing_customer", "non_uk"):
        cols = ["line_type", "lines", "units", "line_value"]
        cond = {"all": "", "missing_customer": "\nWHERE customer_id IS NULL",
                "non_uk": "\nWHERE country <> 'United Kingdom'"}[variant]
        pcond = {"all": "", "missing_customer": "tx = tx[tx['customer_id'].isna()]\n",
                 "non_uk": "tx = tx[tx['country'] != 'United Kingdom']\n"}[variant]
        sql = (SQL_LINES + "\nSELECT line_type, COUNT(*) AS lines, SUM(quantity) AS units, SUM(line_value) AS line_value\n"
               f"FROM lines{cond}\nGROUP BY line_type")
        pd_ = (PD_LINES + pcond +
               "result = tx.groupby('line_type', as_index=False).agg(lines=('line_id', 'count'), units=('quantity', 'sum'),\n"
               "                                                    line_value=('line_value', 'sum'))\n")

        def oracle(t, cols=cols, variant=variant):
            acc: dict[str, list] = defaultdict(lambda: [0, 0, 0.0])
            for ln in prep(t):
                if variant == "missing_customer" and ln["customer_id"] is not None:
                    continue
                if variant == "non_uk" and ln["country"] == UK:
                    continue
                a = acc[ln["cls"]]
                a[0] += 1
                a[1] += ln["quantity"]
                a[2] += ln["value"]
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        lab = {"all": "all lines", "missing_customer": "lines without a customer_id",
               "non_uk": "lines of customers outside the United Kingdom"}[variant]
        texts = {
            "formal": f"Classify {lab} into the line classes sale, return, non_product, non_product_reversal, "
                      f"bad_debt_adjustment, stock_adjustment and zero_price (first matching rule wins) and report the "
                      f"number of lines, total quantity and total line value (quantity x price) per class. Return "
                      f"columns: {c}.",
            "conversational": f"Can you profile {lab} by line type - sales, returns, postage/fees, reversals, bad debt, "
                              f"stock write-offs and freebies - with counts, units and value? Columns: {c}.",
            "abbreviated": f"line class profile ({lab}): count, units, value per line_type -> {c}",
            "business_terminology": f"Line-type composition of {lab}: merchandise sales, credit notes, service charges "
                                    f"and their reversals, bad-debt write-offs, stock adjustments and nil-price lines, "
                                    f"with volumes and values. Columns: {c}.",
            "ambiguous": f"Break {lab} down by the standard line classes with counts, units and value. Columns: {c}.",
            "compound": f"Assign each of {lab} one class ('A' invoice, then 'C' invoice by product flag, then non-product, "
                        f"then negative quantity, then zero price, else sale), then count lines and sum quantity and "
                        f"quantity x price per class. Return {c}.",
        }
        f.add(template="line_class_summary", task_type="line_classification_profile", category="validation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["line_type"], "measures": cols[1:]},
              rule_ids=["UCI-001", "UCI-003", "UCI-004", "UCI-005", "UCI-009", "UCI-010", "UCI-011"]
              + (["UCI-012"] if variant == "missing_customer" else []), params={"variant": variant})


def _t_non_product(f: UciFactory) -> None:
    for variant in ("by_type", "by_month_type", "postage_by_country"):
        np_cond = "line_type IN ('non_product', 'non_product_reversal')"
        pd_np = "n = tx[tx['line_type'].isin(['non_product', 'non_product_reversal'])]\n"
        if variant == "by_type":
            cols = ["code_type", "lines", "net_value"]
            sql = (SQL_LINES + f"\nSELECT code_type, COUNT(*) AS lines, SUM(line_value) AS net_value\nFROM lines\n"
                   f"WHERE {np_cond}\nGROUP BY code_type")
            pdx = ("result = n.groupby('code_type', as_index=False).agg(lines=('line_id', 'count'),\n"
                   "                                                   net_value=('line_value', 'sum'))\n")
            key = lambda ln: (ln["code_type"],)  # noqa: E731
        elif variant == "by_month_type":
            cols = ["month", "code_type", "lines", "net_value"]
            sql = (SQL_LINES + f"\nSELECT month, code_type, COUNT(*) AS lines, SUM(line_value) AS net_value\nFROM lines\n"
                   f"WHERE {np_cond}\nGROUP BY month, code_type")
            pdx = ("result = n.groupby(['month', 'code_type'], as_index=False).agg(lines=('line_id', 'count'),\n"
                   "                                                            net_value=('line_value', 'sum'))\n")
            key = lambda ln: (ln["month"], ln["code_type"])  # noqa: E731
        else:
            cols = ["country", "postage_lines", "postage_net_value"]
            sql = (SQL_LINES + f"\nSELECT country, COUNT(*) AS postage_lines, SUM(line_value) AS postage_net_value\n"
                   f"FROM lines\nWHERE {np_cond} AND code_type = 'postage'\nGROUP BY country")
            pdx = ("n = n[n['code_type'] == 'postage']\n"
                   "result = n.groupby('country', as_index=False).agg(postage_lines=('line_id', 'count'),\n"
                   "                                                 postage_net_value=('line_value', 'sum'))\n")
            key = lambda ln: (ln["country"],)  # noqa: E731
        pd_ = PD_LINES + pd_np + pdx

        def oracle(t, cols=cols, key=key, variant=variant):
            acc: dict[tuple, list] = defaultdict(lambda: [0, 0.0])
            for ln in _lines_in(t, None, ("non_product", "non_product_reversal")):
                if variant == "postage_by_country" and ln["code_type"] != "postage":
                    continue
                a = acc[key(ln)]
                a[0] += 1
                a[1] += ln["value"]
            return frame(cols, [[*k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        grp = {"by_type": "by code type", "by_month_type": "by month and code type",
               "postage_by_country": "by country"}[variant]
        lab = grp if variant != "postage_by_country" else "for postage codes (code_type 'postage') by country"
        texts = {
            "formal": f"Summarise non-product lines (stock codes with is_product = 0, on regular or cancellation "
                      f"invoices, excluding 'A' bad-debt adjustments) {lab}: number of lines and net value "
                      f"(quantity x price, reversals negative). Return columns: {c}.",
            "conversational": f"How many postage, fee, manual and other non-merchandise lines did we have {lab}, and "
                              f"what did they net to after reversals? Skip the bad-debt adjustments. Columns: {c}.",
            "abbreviated": f"non-product lines {lab}: count + net value, ex 'A' invoices -> {c}",
            "business_terminology": f"Service-charge and sundry income analysis {lab} (postage, carriage, fees, manual "
                                    f"lines, samples, vouchers), net of reversals, bad-debt write-offs excluded. "
                                    f"Columns: {c}.",
            "ambiguous": f"Show me the non-product activity {lab}. Columns: {c}.",
            "compound": f"Join each line to stock_code_types, keep non-product codes that are not on 'A' invoices"
                        f"{', restrict to postage' if variant == 'postage_by_country' else ''}, then count lines and "
                        f"sum quantity x price {grp}. "
                        f"Return {c}.",
        }
        f.add(template="non_product_lines", task_type="non_product_charges", category="joining", difficulty="basic",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:-2], "measures": cols[-2:]},
              rule_ids=["UCI-001", "UCI-004", "UCI-005", "UCI-009", "UCI-011", "UCI-027"]
              + (["UCI-017"] if variant == "by_month_type" else []) + (["UCI-018"] if "country" in variant else []),
              params={"variant": variant})


def _t_daily_window(f: UciFactory) -> None:
    windows = [("2010-12-01", "2010-12-09", "2010-12-10", "month to date"),
               ("2011-01-03", "2011-01-16", "2011-01-17", "the last two full weeks"),
               ("2010-12-20", "2011-01-09", "2011-01-10", "the last three full weeks"),
               ("2011-02-21", "2011-03-06", "2011-03-07", "the last two full weeks")]
    for lo, hi, as_of, rel in windows:
        cols = ["day", "sale_lines", "net_product_sales"]
        sql = (SQL_LINES + "\nSELECT date(invoice_date) AS day,\n"
               "       SUM(CASE WHEN line_type = 'sale' THEN 1 ELSE 0 END) AS sale_lines,\n"
               "       SUM(line_value) AS net_product_sales\nFROM lines\n"
               f"WHERE {SALE_RET} AND date(invoice_date) BETWEEN '{lo}' AND '{hi}'\nGROUP BY date(invoice_date)")
        pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}].copy()\n"
               "s['day'] = s['invoice_date'].dt.strftime('%Y-%m-%d')\n"
               f"s = s[(s['day'] >= '{lo}') & (s['day'] <= '{hi}')]\n"
               "s['is_sale'] = (s['line_type'] == 'sale').astype(int)\n"
               "result = s.groupby('day', as_index=False).agg(sale_lines=('is_sale', 'sum'),\n"
               "                                             net_product_sales=('line_value', 'sum'))\n")

        def oracle(t, cols=cols, lo=lo, hi=hi):
            acc: dict[str, list] = defaultdict(lambda: [0, 0.0])
            for ln in _lines_in(t):
                if lo <= ln["day"] <= hi:
                    acc[ln["day"]][0] += ln["cls"] == "sale"
                    acc[ln["day"]][1] += ln["value"]
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        texts = {
            "formal": f"For each calendar day from {lo} to {hi} inclusive, report the number of sale lines and net "
                      f"product sales (sale lines plus product returns, GBP); omit days without product activity. "
                      f"Return columns: {c}.",
            "conversational": f"What did daily trading look like between {lo} and {hi}? For each day give me how many "
                              f"sale lines there were and the net merchandise takings after cancellations. Columns: {c}.",
            "abbreviated": f"daily sale lines + net product sales, {lo}..{hi} incl -> {c}",
            "business_terminology": f"Daily flash report {lo} to {hi}: merchandise sale-line volume and net sales "
                                    f"(credit notes netted, service codes excluded). Columns: {c}.",
            "ambiguous": f"Give me the daily net sales and sale-line count for {rel}. Columns: {c}.",
            "compound": f"Keep product sale and return lines whose invoice date falls between {lo} and {hi} (both "
                        f"inclusive), group by the date part of invoice_date, count the sale lines and sum quantity x "
                        f"price. Return {c}.",
        }
        f.add(template="daily_net_sales_window", task_type="date_window_daily_sales", category="filtering",
              difficulty="basic", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["day"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              rule_ids=R_NET + ["UCI-017"], params={"start": lo, "end": hi}, context={"as_of_date": as_of})


def _t_return_rate(f: UciFactory) -> None:
    for basis, sk, grain in (("value", "all", "month"), ("units", "all", "month"), ("value", "uk", "month"),
                             ("value", "all", "country")):
        sc = SCOPES[sk]
        if basis == "value":
            cols = [grain, "gross_product_sales", "returns_value", "return_rate"]
            num, den = "line_value", "line_value"
        else:
            cols = [grain, "units_sold", "units_returned", "return_rate"]
            num, den = "quantity", "quantity"
        sql = (SQL_LINES + f",\ng AS (\n  SELECT {grain},\n"
               f"         SUM(CASE WHEN line_type = 'sale' THEN {den} ELSE 0 END) AS sold,\n"
               f"         -SUM(CASE WHEN line_type = 'return' THEN {num} ELSE 0 END) AS returned\n"
               f"  FROM lines\n  WHERE {SALE_RET}{sc.sql()}\n  GROUP BY {grain}\n)\n"
               f"SELECT {grain}, sold AS {cols[1]}, returned AS {cols[2]},\n"
               "       returned * 1.0 / NULLIF(sold, 0) AS return_rate\nFROM g")
        zero = "0.0" if basis == "value" else "0"
        pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s") +
               f"s = s.assign(sold=s['{den}'].where(s['line_type'] == 'sale', {zero}),\n"
               f"             returned=-s['{num}'].where(s['line_type'] == 'return', {zero}))\n"
               f"result = s.groupby('{grain}', as_index=False).agg({cols[1]}=('sold', 'sum'), {cols[2]}=('returned', 'sum'))\n"
               f"result['return_rate'] = result['{cols[2]}'] / result['{cols[1]}'].where(result['{cols[1]}'] != 0)\n")

        def oracle(t, cols=cols, sc=sc, basis=basis, grain=grain):
            acc: dict[str, list] = defaultdict(lambda: [0, 0])
            for ln in _lines_in(t, sc):
                v = ln["value"] if basis == "value" else ln["quantity"]
                if ln["cls"] == "sale":
                    acc[ln[grain]][0] += v
                else:
                    acc[ln[grain]][1] -= v
            return frame(cols, [[k, s, r, ratio(r, s)] for k, (s, r) in sorted(acc.items())])

        c = _cols(cols)
        bt = "returned value / gross product sales" if basis == "value" else "units returned / units sold"
        texts = {
            "formal": f"For {sc.label}, compute the return rate by {grain} on a {basis} basis: {bt}, where returns are "
                      f"product lines of 'C' cancellation invoices (reported as positive {'value' if basis == 'value' else 'units'}) "
                      f"and sales are sale lines. The rate is NULL when the denominator is 0. Return columns: {c}.",
            "conversational": f"What share of what we sold came back, per {grain}, for {sc.short}? Use "
                              f"{'money' if basis == 'value' else 'units'}, show sold and returned amounts as positive "
                              f"numbers, and leave the rate empty if nothing was sold. Columns: {c}.",
            "abbreviated": f"return rate ({basis}) by {grain}, {sc.short}; returned as positive, NULL if no sales -> {c}",
            "business_terminology": f"Returns ratio ({basis} basis) by {grain} for {sc.short}: credit-noted merchandise "
                                    f"over gross {'sales' if basis == 'value' else 'units shipped'}; undefined ratios "
                                    f"left NULL. Columns: {c}.",
            "ambiguous": f"How bad were returns by {grain} for {sc.short}, using the standard return-rate definition on a "
                         f"{basis} basis? Columns: {c}.",
            "compound": f"Keep product sale and return lines of {sc.short}; per {grain} total the sale-line "
                        f"{'values' if basis == 'value' else 'quantities'}, total the negated return-line "
                        f"{'values' if basis == 'value' else 'quantities'}, then divide returned by sold (NULL when sold "
                        f"is 0). Return {c}.",
        }
        f.add(template="return_rate", task_type="return_rate", category="calculation", difficulty="intermediate",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [grain], "measures": cols[1:], "units": "GBP" if basis == "value" else "ratio"},
              rule_ids=R_NET + ["UCI-022"] + (["UCI-017"] if grain == "month" else ["UCI-018"]),
              params={"basis": basis, "scope": sk, "grain": grain})


def _t_cancellations(f: UciFactory) -> None:
    for variant in ("month", "country", "month_split"):
        if variant == "month_split":
            cols = ["month", "return_lines", "non_product_reversal_lines", "cancelled_value"]
            sql = (SQL_LINES + "\nSELECT month,\n       SUM(CASE WHEN line_type = 'return' THEN 1 ELSE 0 END) AS return_lines,\n"
                   "       SUM(CASE WHEN line_type = 'non_product_reversal' THEN 1 ELSE 0 END) AS non_product_reversal_lines,\n"
                   "       SUM(line_value) AS cancelled_value\nFROM lines\n"
                   "WHERE line_type IN ('return', 'non_product_reversal')\nGROUP BY month")
            pd_ = (PD_LINES + "c = tx[tx['line_type'].isin(['return', 'non_product_reversal'])]\n"
                   "c = c.assign(r=(c['line_type'] == 'return').astype(int), n=(c['line_type'] == 'non_product_reversal').astype(int))\n"
                   "result = c.groupby('month', as_index=False).agg(return_lines=('r', 'sum'), non_product_reversal_lines=('n', 'sum'),\n"
                   "                                               cancelled_value=('line_value', 'sum'))\n")
            tables = ("transactions", "stock_code_types")
        else:
            g_sql = "strftime('%Y-%m', invoice_date)" if variant == "month" else "country"
            cols = [variant, "cancellation_invoices", "cancellation_lines", "cancelled_value"]
            sql = (f"SELECT {g_sql} AS {variant}, COUNT(DISTINCT invoice) AS cancellation_invoices,\n"
                   "       COUNT(*) AS cancellation_lines, SUM(quantity * price) AS cancelled_value\n"
                   "FROM transactions\nWHERE substr(invoice, 1, 1) = 'C'\n" f"GROUP BY {g_sql}")
            pd_ = ("c = transactions[transactions['invoice'].str.startswith('C')].copy()\n"
                   "c['value'] = c['quantity'] * c['price']\n"
                   + ("c['month'] = c['invoice_date'].dt.strftime('%Y-%m')\n" if variant == "month" else "") +
                   f"result = c.groupby('{variant}', as_index=False).agg(cancellation_invoices=('invoice', 'nunique'),\n"
                   "                                               cancellation_lines=('line_id', 'count'),\n"
                   "                                               cancelled_value=('value', 'sum'))\n")
            tables = ("transactions",)

        def oracle(t, cols=cols, variant=variant):
            acc: dict[str, list] = defaultdict(lambda: [set(), 0, 0.0, 0, 0])
            for ln in prep(t):
                if invoice_prefix(ln["invoice"]) != "C":
                    continue
                a = acc[ln["country"] if variant == "country" else ln["month"]]
                a[0].add(ln["invoice"])
                a[1] += 1
                a[2] += ln["value"]
                a[3] += ln["cls"] == "return"
                a[4] += ln["cls"] == "non_product_reversal"
            if variant == "month_split":
                return frame(cols, [[k, a[3], a[4], a[2]] for k, a in sorted(acc.items())])
            return frame(cols, [[k, len(a[0]), a[1], a[2]] for k, a in sorted(acc.items())])

        c = _cols(cols)
        g = "month (YYYY-MM)" if variant != "country" else "country"
        what = ("the number of product return lines, the number of non-product reversal lines and the total cancelled "
                "value" if variant == "month_split" else
                "the number of distinct cancellation invoices, the number of cancellation lines and the total cancelled "
                "value")
        texts = {
            "formal": f"Cancellation invoices are those whose number starts with 'C'. By {g}, report {what} "
                      f"(quantity x price, negative). Include every stock code on those invoices. Return columns: {c}.",
            "conversational": f"How much got cancelled per {g.split(' ')[0]}? I want {what} for the 'C' invoices - all "
                              f"codes, not just products. Columns: {c}.",
            "abbreviated": f"'C' invoices by {g.split(' ')[0]}: "
                           f"{'return lines, non-product reversals, value' if variant == 'month_split' else 'invoices, lines, value'} -> {c}",
            "business_terminology": f"Credit-note analysis by {g}: "
                                    f"{'merchandise credit lines vs service-charge reversals and total credited value' if variant == 'month_split' else 'credit-note count, credit lines and credited value'}"
                                    f" (negative). Columns: {c}.",
            "ambiguous": f"Summarise cancellations by {g.split(' ')[0]}. Columns: {c}.",
            "compound": f"Select lines whose invoice starts with 'C', "
                        f"{'classify them as product returns or non-product reversals via stock_code_types, ' if variant == 'month_split' else ''}"
                        f"group them by {g}, and report {what}. Return {c}.",
        }
        f.add(template="cancellation_summary", task_type="cancellation_summary", category="aggregation",
              difficulty="basic" if variant != "month_split" else "intermediate", texts=texts, oracle=oracle, sql=sql,
              pandas=pd_, contract={"output_grain": [cols[0]], "measures": cols[1:]},
              rule_ids=["UCI-001", "UCI-003", "UCI-017" if variant != "country" else "UCI-018"]
              + (["UCI-004", "UCI-007", "UCI-009", "UCI-011"] if variant == "month_split" else []),
              params={"variant": variant}, tables=tables)


def _t_top_returned(f: UciFactory) -> None:
    for n, by in ((5, "units"), (10, "units"), (5, "value")):
        cols = ["stock_code", "returned_units", "returned_value"]
        order = "returned_units DESC" if by == "units" else "returned_value DESC"
        sql = (SQL_LINES + "\nSELECT stock_code, -SUM(quantity) AS returned_units, ROUND(-SUM(line_value), 2) AS returned_value\n"
               f"FROM lines\nWHERE line_type = 'return'\nGROUP BY stock_code\nORDER BY {order}, stock_code ASC\nLIMIT {n}")
        pd_ = (PD_LINES + "r = tx[tx['line_type'] == 'return']\n"
               "g = r.groupby('stock_code', as_index=False).agg(returned_units=('quantity', 'sum'), returned_value=('line_value', 'sum'))\n"
               "g['returned_units'] = -g['returned_units']\n"
               "g['returned_value'] = (-g['returned_value']).round(2)\n"
               f"result = g.sort_values(['returned_{by}', 'stock_code'], ascending=[False, True]).head({n})\n")

        def oracle(t, cols=cols, n=n, by=by):
            u: dict[str, int] = defaultdict(int)
            v: dict[str, float] = defaultdict(float)
            for ln in _lines_in(t, None, ("return",)):
                u[ln["stock_code"]] -= ln["quantity"]
                v[ln["stock_code"]] -= ln["value"]
            if by == "units":
                keys = [k for k, _ in sorted(u.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]
            else:
                keys = [k for k, _ in top_n(v.items(), n)]
            return frame(cols, [[k, u[k], r2(v[k])] for k in keys])

        c = _cols(cols)
        meas = "returned units" if by == "units" else "returned value (rounded to 2 dp)"
        texts = {
            "formal": f"List the {n} stock codes with the highest {meas} on product return lines (product codes on 'C' "
                      f"cancellation invoices). Report returned units and returned value as positive numbers, value "
                      f"rounded to 2 decimal places; order by {meas} descending, ties by stock_code ascending. Return "
                      f"columns: {c}.",
            "conversational": f"Which {n} products get sent back the most by {'quantity' if by == 'units' else 'value'}? "
                              f"Show units and value returned as positive numbers (value to the penny), worst first, "
                              f"ties by code. Columns: {c}.",
            "abbreviated": f"top {n} returned products by {by}, positive, value 2dp, tie stock_code asc -> {c}",
            "business_terminology": f"Top-{n} SKUs by credit-noted {'volume' if by == 'units' else 'value'} (merchandise "
                                    f"returns only), magnitudes reported positive, value to 2 dp, ranked descending with "
                                    f"SKU tie-break. Columns: {c}.",
            "ambiguous": f"What are our {n} most-returned products ({'units' if by == 'units' else 'value'})? Use the "
                         f"usual ranking rule. Columns: {c}.",
            "compound": f"Keep return lines (product codes on 'C' invoices), per stock_code negate and total the quantity "
                        f"and quantity x price (round value to 2 dp), sort by returned_{by} descending then stock_code, "
                        f"and keep {n} rows as {c}.",
        }
        f.add(template="top_returned_products", task_type="top_n_ranking", category="aggregation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["stock_code"], "measures": cols[1:]},
              compare={"order_matters": True, "round_dp": 2},
              rule_ids=["UCI-001", "UCI-003", "UCI-004", "UCI-007", "UCI-011", "UCI-021"], params={"n": n, "by": by})


def _t_offset_pairs(f: UciFactory) -> None:
    for grain in (None, "month", "country"):
        gcols = [grain] if grain else []
        cols = gcols + ["customer_return_lines", "offset_return_lines", "offset_value"]
        gsel = f"r.{grain}, " if grain else ""
        sql = (SQL_LINES + ",\nsale_keys AS (\n"
               "  SELECT customer_id, stock_code, price, quantity, MIN(invoice_date) AS first_sale\n"
               "  FROM lines\n  WHERE line_type = 'sale' AND customer_id IS NOT NULL\n"
               "  GROUP BY customer_id, stock_code, price, quantity\n)\n"
               f"SELECT {gsel}COUNT(*) AS customer_return_lines,\n"
               "       SUM(CASE WHEN k.first_sale IS NOT NULL THEN 1 ELSE 0 END) AS offset_return_lines,\n"
               "       -SUM(CASE WHEN k.first_sale IS NOT NULL THEN r.line_value ELSE 0 END) AS offset_value\n"
               "FROM lines r\nLEFT JOIN sale_keys k\n"
               "  ON k.customer_id = r.customer_id AND k.stock_code = r.stock_code AND k.price = r.price\n"
               " AND k.quantity = -r.quantity AND k.first_sale <= r.invoice_date\n"
               "WHERE r.line_type = 'return' AND r.customer_id IS NOT NULL" + (f"\nGROUP BY r.{grain}" if grain else ""))
        pd_ = (PD_LINES +
               "sales = tx[(tx['line_type'] == 'sale') & tx['customer_id'].notna()]\n"
               "keys = sales.groupby(['customer_id', 'stock_code', 'price', 'quantity'], as_index=False)['invoice_date'].min()\n"
               "keys = keys.rename(columns={'invoice_date': 'first_sale'})\n"
               "keys['quantity'] = -keys['quantity']\n"
               "r = tx[(tx['line_type'] == 'return') & tx['customer_id'].notna()]\n"
               "r = r.merge(keys, on=['customer_id', 'stock_code', 'price', 'quantity'], how='left')\n"
               "r['offset'] = (r['first_sale'].notna() & (r['first_sale'] <= r['invoice_date'])).astype(int)\n"
               "r['offset_value'] = -r['line_value'].where(r['offset'] == 1, 0.0)\n")
        if grain:
            pd_ += (f"result = r.groupby('{grain}', as_index=False).agg(customer_return_lines=('line_id', 'count'),\n"
                    "                                               offset_return_lines=('offset', 'sum'),\n"
                    "                                               offset_value=('offset_value', 'sum'))\n")
        else:
            pd_ += ("result = pd.DataFrame({'customer_return_lines': [len(r)], 'offset_return_lines': [int(r['offset'].sum())],\n"
                    "                       'offset_value': [float(r['offset_value'].sum())]})\n")

        def oracle(t, cols=cols, grain=grain):
            lines = prep(t)
            sales: dict[tuple, list[str]] = defaultdict(list)
            for s in lines:
                if s["cls"] == "sale" and s["customer_id"] is not None:
                    sales[(s["customer_id"], s["stock_code"], s["price"], s["quantity"])].append(s["invoice_date"])
            acc: dict[Any, list] = defaultdict(lambda: [0, 0, 0.0])
            for r in lines:
                if r["cls"] != "return" or r["customer_id"] is None:
                    continue
                a = acc[r[grain] if grain else None]
                a[0] += 1
                hits = sales.get((r["customer_id"], r["stock_code"], r["price"], -r["quantity"]), [])
                if any(ts <= r["invoice_date"] for ts in hits):
                    a[1] += 1
                    a[2] -= r["value"]
            if not grain:
                a = acc.get(None, [0, 0, 0.0])
                return frame(cols, [a])
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        by = f" by {grain} of the return" if grain else ""
        texts = {
            "formal": f"Among return lines that carry a customer_id, count those exactly offset by an earlier sale: the "
                      f"same customer has a sale line of the same stock_code at the same price for exactly the opposite "
                      f"quantity, dated at or before the return. Report{by} the customer return lines, the offset lines "
                      f"and the offset value (positive GBP). Return columns: {c}.",
            "conversational": f"How many of our customer returns{by} simply reverse an earlier sale one-for-one (same "
                              f"customer, product, price and quantity, sale not after the return)? Give total customer "
                              f"returns, the offsetting ones and their value as a positive number. Columns: {c}.",
            "abbreviated": f"customer return lines exactly offset by prior sale (cust, code, price, -qty, sale ts <= "
                           f"return ts){by}: total, offset, value+ -> {c}",
            "business_terminology": f"Sale/credit-note pairing{by}: credit lines that fully reverse a prior invoice line "
                                    f"for the same account, SKU, unit price and quantity (reversal not before the sale); "
                                    f"report population, matched lines and matched value (positive). Columns: {c}.",
            "ambiguous": f"Reconcile customer returns{by} against prior sales using the house offset-matching rule. "
                         f"Columns: {c}.",
            "compound": f"First collect sale lines with a customer and key them by customer, stock_code, price and "
                        f"quantity with their earliest date; then match every customer return line on the same key with "
                        f"the negated quantity and a sale date at or before it; finally{by.replace(' by', ' per')} count "
                        f"all return lines, the matched ones and their negated value. Return {c}.",
        }
        f.add(template="offset_pair_matching", task_type="sale_cancellation_matching", category="reconciliation",
              difficulty="advanced", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": gcols, "measures": cols[len(gcols):]},
              rule_ids=["UCI-001", "UCI-003", "UCI-004", "UCI-006", "UCI-007", "UCI-011", "UCI-012", "UCI-023"]
              + (["UCI-017"] if grain == "month" else []) + (["UCI-018"] if grain == "country" else []),
              params={"grain": grain})


def _t_unmatched_returns(f: UciFactory) -> None:
    for grain in ("month", None, "country"):
        gcols = [grain] if grain else []
        cols = gcols + ["customer_return_lines", "unmatched_return_lines", "unmatched_returned_value"]
        if not grain:
            cols.append("returns_without_customer")
        gsel = f"r.{grain}, " if grain else ""
        tail = ("" if grain else ",\n       (SELECT COUNT(*) FROM lines WHERE line_type = 'return' AND customer_id IS NULL)"
                " AS returns_without_customer")
        sql = (SQL_LINES + ",\nfirst_sale AS (\n"
               "  SELECT customer_id, stock_code, MIN(invoice_date) AS first_ts\n  FROM lines\n"
               "  WHERE line_type = 'sale' AND customer_id IS NOT NULL\n  GROUP BY customer_id, stock_code\n)\n"
               f"SELECT {gsel}COUNT(*) AS customer_return_lines,\n"
               "       SUM(CASE WHEN f.first_ts IS NULL THEN 1 ELSE 0 END) AS unmatched_return_lines,\n"
               "       -SUM(CASE WHEN f.first_ts IS NULL THEN r.line_value ELSE 0 END) AS unmatched_returned_value"
               + tail + "\nFROM lines r\nLEFT JOIN first_sale f\n"
               "  ON f.customer_id = r.customer_id AND f.stock_code = r.stock_code AND f.first_ts <= r.invoice_date\n"
               "WHERE r.line_type = 'return' AND r.customer_id IS NOT NULL" + (f"\nGROUP BY r.{grain}" if grain else ""))
        pd_ = (PD_LINES +
               "sales = tx[(tx['line_type'] == 'sale') & tx['customer_id'].notna()]\n"
               "first = sales.groupby(['customer_id', 'stock_code'], as_index=False)['invoice_date'].min()\n"
               "first = first.rename(columns={'invoice_date': 'first_ts'})\n"
               "r = tx[(tx['line_type'] == 'return') & tx['customer_id'].notna()]\n"
               "r = r.merge(first, on=['customer_id', 'stock_code'], how='left')\n"
               "r['unmatched'] = (~(r['first_ts'].notna() & (r['first_ts'] <= r['invoice_date']))).astype(int)\n"
               "r['unmatched_value'] = -r['line_value'].where(r['unmatched'] == 1, 0.0)\n")
        if grain:
            pd_ += (f"result = r.groupby('{grain}', as_index=False).agg(customer_return_lines=('line_id', 'count'),\n"
                    "                                               unmatched_return_lines=('unmatched', 'sum'),\n"
                    "                                               unmatched_returned_value=('unmatched_value', 'sum'))\n")
        else:
            pd_ += ("anon = int(((tx['line_type'] == 'return') & tx['customer_id'].isna()).sum())\n"
                    "result = pd.DataFrame({'customer_return_lines': [len(r)], 'unmatched_return_lines': [int(r['unmatched'].sum())],\n"
                    "                       'unmatched_returned_value': [float(r['unmatched_value'].sum())],\n"
                    "                       'returns_without_customer': [anon]})\n")

        def oracle(t, cols=cols, grain=grain):
            lines = prep(t)
            first: dict[tuple, str] = {}
            for s in lines:
                if s["cls"] == "sale" and s["customer_id"] is not None:
                    k = (s["customer_id"], s["stock_code"])
                    first[k] = min(first.get(k, s["invoice_date"]), s["invoice_date"])
            acc: dict[Any, list] = defaultdict(lambda: [0, 0, 0.0])
            anon = 0
            for r in lines:
                if r["cls"] != "return":
                    continue
                if r["customer_id"] is None:
                    anon += 1
                    continue
                a = acc[r[grain] if grain else None]
                a[0] += 1
                fs = first.get((r["customer_id"], r["stock_code"]))
                if fs is None or fs > r["invoice_date"]:
                    a[1] += 1
                    a[2] -= r["value"]
            if not grain:
                return frame(cols, [[*acc.get(None, [0, 0, 0.0]), anon]])
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        by = f" by {grain} of the return" if grain else ""
        anon_t = "; also count the return lines without a customer_id" if not grain else ""
        texts = {
            "formal": f"A customer return line is unmatched when that customer has no sale line of the same stock_code "
                      f"dated at or before the return within the data. Report{by} the number of return lines with a "
                      f"customer_id, the unmatched ones and their returned value (positive GBP){anon_t}. Return "
                      f"columns: {c}.",
            "conversational": f"How many customer returns{by} can't be traced back to an earlier purchase of that product "
                              f"by the same customer, and what are they worth (as a positive number){anon_t}? "
                              f"Columns: {c}.",
            "abbreviated": f"customer return lines w/o prior sale of same code by same customer{by}: total, unmatched, "
                           f"value+{', + anon returns' if not grain else ''} -> {c}",
            "business_terminology": f"Unsupported credit notes{by}: merchandise credit lines with no prior invoice line "
                                    f"for the same account and SKU (on or before the credit date); population, exceptions "
                                    f"and exception value (positive){'; anonymous credit lines disclosed separately' if not grain else ''}. "
                                    f"Columns: {c}.",
            "ambiguous": f"Flag returns{by} that don't match an earlier sale, per our matching rule. Columns: {c}.",
            "compound": f"Find each customer's earliest sale date per stock_code; then take every return line with a "
                        f"customer_id and mark it unmatched when there is no such sale date on or before it; finally"
                        f"{by.replace(' by', ' per')} count all and unmatched lines and total the unmatched negated "
                        f"values{anon_t}. Return {c}.",
        }
        f.add(template="unmatched_returns", task_type="returns_without_sale", category="reconciliation",
              difficulty="advanced", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": gcols, "measures": cols[len(gcols):]},
              rule_ids=["UCI-001", "UCI-003", "UCI-004", "UCI-006", "UCI-007", "UCI-011", "UCI-012", "UCI-023"]
              + (["UCI-017"] if grain == "month" else []) + (["UCI-018"] if grain == "country" else []),
              params={"grain": grain})


def _t_customers_by_month(f: UciFactory) -> None:
    for sk in ("all", "uk", "non_uk"):
        sc = SCOPES[sk]
        cols = ["month", "customers", "orders"]
        sql = (SQL_LINES + SQL_ORDERS + "\nSELECT strftime('%Y-%m', order_ts) AS month, COUNT(DISTINCT customer_id) AS customers,\n"
               f"       COUNT(*) AS orders\nFROM orders\nWHERE 1 = 1{sc.sql()}\nGROUP BY strftime('%Y-%m', order_ts)")
        pd_ = (PD_LINES + PD_ORDERS + sc.pd("orders") +
               "orders = orders.assign(month=orders['order_ts'].dt.strftime('%Y-%m'))\n"
               "result = orders.groupby('month', as_index=False).agg(customers=('customer_id', 'nunique'), orders=('invoice', 'count'))\n")

        def oracle(t, cols=cols, sc=sc):
            acc: dict[str, list] = defaultdict(lambda: [set(), 0])
            for o in orders_of(prep(t)).values():
                if not sc.fn(o["country"]):
                    continue
                a = acc[month_of(o["order_ts"])]
                if o["customer_id"] is not None:
                    a[0].add(o["customer_id"])
                a[1] += 1
            return frame(cols, [[k, len(c), n] for k, (c, n) in sorted(acc.items())])

        c = _cols(cols)
        texts = {
            "formal": f"For {sc.label}, report per order month the number of distinct customers who placed an order and "
                      f"the number of orders. An order is an invoice with at least one sale line, dated by its earliest "
                      f"line; orders without customer_id count as orders but not as customers. Return columns: {c}.",
            "conversational": f"How many different customers bought from us each month ({sc.short}), and how many orders "
                              f"was that? Don't count unknown customers as customers, but do count their orders. "
                              f"Columns: {c}.",
            "abbreviated": f"monthly active customers + orders, {sc.short}, order month = first line ts, NULL cust "
                           f"excluded from customers -> {c}",
            "business_terminology": f"Monthly active-customer base and order volume for {sc.short}: unique identified "
                                    f"accounts with a merchandise order, and order count incl. anonymous orders. "
                                    f"Columns: {c}.",
            "ambiguous": f"How many customers and orders did we have per month for {sc.short}? Columns: {c}.",
            "compound": f"Build orders (invoices with at least one sale line, dated by their earliest line), keep "
                        f"{sc.short} orders, then per YYYY-MM of the order date count distinct non-NULL customer_id and "
                        f"all orders. Return {c}.",
        }
        f.add(template="customers_orders_by_month", task_type="active_customers", category="aggregation",
              difficulty="basic", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["month"], "measures": cols[1:], "units": "count"},
              rule_ids=R_ORD + ["UCI-012", "UCI-018"], params={"scope": sk})


def _t_repeat_rate(f: UciFactory) -> None:
    for sk, k in (("all", 2), ("all", 3), ("uk", 2), ("non_uk", 2)):
        sc = SCOPES[sk]
        cols = ["customers", "repeat_customers", "repeat_rate"]
        sql = (SQL_LINES + SQL_ORDERS + ",\nper_customer AS (\n  SELECT customer_id, COUNT(*) AS n_orders\n  FROM orders\n"
               f"  WHERE customer_id IS NOT NULL{sc.sql()}\n  GROUP BY customer_id\n)\n"
               f"SELECT COUNT(*) AS customers,\n       SUM(CASE WHEN n_orders >= {k} THEN 1 ELSE 0 END) AS repeat_customers,\n"
               f"       SUM(CASE WHEN n_orders >= {k} THEN 1 ELSE 0 END) * 1.0 / NULLIF(COUNT(*), 0) AS repeat_rate\n"
               "FROM per_customer")
        pd_ = (PD_LINES + PD_ORDERS + sc.pd("orders") +
               "per = orders[orders['customer_id'].notna()].groupby('customer_id').size()\n"
               f"rep = int((per >= {k}).sum())\n"
               "result = pd.DataFrame({'customers': [len(per)], 'repeat_customers': [rep],\n"
               "                       'repeat_rate': [rep / len(per) if len(per) else None]})\n")

        def oracle(t, cols=cols, sc=sc, k=k):
            n: dict[int, int] = defaultdict(int)
            for o in orders_of(prep(t)).values():
                if o["customer_id"] is not None and sc.fn(o["country"]):
                    n[o["customer_id"]] += 1
            rep = sum(1 for v in n.values() if v >= k)
            return frame(cols, [[len(n), rep, ratio(rep, len(n))]])

        c = _cols(cols)
        texts = {
            "formal": f"Considering orders of {sc.label}, count the customers (non-NULL customer_id) with at least one "
                      f"order, the repeat customers with at least {k} orders, and the repeat rate (repeat customers / "
                      f"customers). An order is an invoice with at least one sale line. Return columns: {c}.",
            "conversational": f"What share of our {sc.short} customers came back - i.e. placed {k} or more orders? Give me "
                              f"the customer count, the repeat count and the rate. Ignore orders with no customer id. "
                              f"Columns: {c}.",
            "abbreviated": f"repeat rate, {sc.short}, repeat = >= {k} orders, known customers only -> {c}",
            "business_terminology": f"Customer retention snapshot for {sc.short}: identified buying accounts, accounts "
                                    f"with {k}+ merchandise orders, and the repeat-purchase rate. Columns: {c}.",
            "ambiguous": f"What's our repeat customer rate for {sc.short}"
                         f"{'' if k == 2 else f' if a repeat customer needs {k} orders'}? Columns: {c}.",
            "compound": f"Build orders (invoices with a sale line), keep {sc.short} orders with a customer_id, count "
                        f"orders per customer, then report the number of customers, how many have at least {k} orders "
                        f"and that number divided by the customers. Return {c}.",
        }
        f.add(template="repeat_customer_rate", task_type="repeat_customer_rate", category="calculation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [], "measures": cols, "units": "count/ratio"},
              rule_ids=R_ORD + ["UCI-012", "UCI-016", "UCI-018"], params={"scope": sk, "min_orders": k})


def _t_top_customers(f: UciFactory) -> None:
    for n, sk in ((5, "all"), (10, "all"), (10, "non_uk"), (5, "eire")):
        sc = SCOPES[sk]
        cols = ["customer_id", "orders", "net_spend"]
        sql = (SQL_LINES + "\nSELECT customer_id, COUNT(DISTINCT CASE WHEN line_type = 'sale' THEN invoice END) AS orders,\n"
               "       ROUND(SUM(line_value), 2) AS net_spend\nFROM lines\n"
               f"WHERE {SALE_RET} AND customer_id IS NOT NULL{sc.sql()}\nGROUP BY customer_id\n"
               f"ORDER BY net_spend DESC, customer_id ASC\nLIMIT {n}")
        pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET} & tx['customer_id'].notna()]\n" + sc.pd("s") +
               "s = s.assign(order_invoice=s['invoice'].where(s['line_type'] == 'sale'))\n"
               "g = s.groupby('customer_id', as_index=False).agg(orders=('order_invoice', 'nunique'), net_spend=('line_value', 'sum'))\n"
               "g['net_spend'] = g['net_spend'].round(2)\n"
               f"result = g.sort_values(['net_spend', 'customer_id'], ascending=[False, True]).head({n})\n")

        def oracle(t, cols=cols, sc=sc, n=n):
            spend: dict[int, float] = defaultdict(float)
            inv: dict[int, set] = defaultdict(set)
            for ln in _lines_in(t, sc):
                if ln["customer_id"] is None:
                    continue
                spend[ln["customer_id"]] += ln["value"]
                if ln["cls"] == "sale":
                    inv[ln["customer_id"]].add(ln["invoice"])
            return frame(cols, [[k, len(inv[k]), r2(v)] for k, v in top_n(spend.items(), n)])

        c = _cols(cols)
        texts = {
            "formal": f"List the top {n} customers of {sc.label} by net spend (product sale lines plus product returns, "
                      f"GBP, rounded to 2 dp) with their number of orders (invoices with a sale line). Exclude lines "
                      f"without customer_id. Order by net spend descending, ties by customer_id ascending. Return "
                      f"columns: {c}.",
            "conversational": f"Who are our {n} biggest {sc.short} customers once cancellations are taken off? Show how "
                              f"many orders each placed and their net spend to the penny, biggest first (ties by lower "
                              f"customer id). Columns: {c}.",
            "abbreviated": f"top {n} customers by net spend (2dp), {sc.short}, known ids only, tie customer_id asc -> {c}",
            "business_terminology": f"Top-{n} account ranking for {sc.short} on net merchandise revenue (invoices less "
                                    f"credit notes), with order counts; anonymous transactions excluded; values to 2 dp. "
                                    f"Columns: {c}.",
            "ambiguous": f"Who are our top {n} {sc.short} customers? Rank them on net sales using the house rules. "
                         f"Columns: {c}.",
            "compound": f"Keep product sale and return lines of {sc.short} with a customer_id, per customer count distinct "
                        f"invoices with a sale line and sum quantity x price (rounded to 2 dp), sort by that descending "
                        f"then customer_id ascending and keep {n} rows as {c}.",
        }
        f.add(template="top_customers_by_net_spend", task_type="top_n_ranking", category="aggregation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["customer_id"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              compare={"order_matters": True, "round_dp": 2},
              rule_ids=R_NET + ["UCI-012", "UCI-014", "UCI-018", "UCI-021"], params={"n": n, "scope": sk})


def _t_cohort(f: UciFactory) -> None:
    for variant in ("size", "size_value", "uk_size"):
        sc = SCOPES["uk" if variant == "uk_size" else "all"]
        with_value = variant == "size_value"
        cols = ["cohort_month", "new_customers"] + (["first_month_order_value"] if with_value else [])
        base = (SQL_LINES + SQL_ORDERS + ",\nfirsts AS (\n  SELECT customer_id, MIN(order_ts) AS first_ts\n  FROM orders\n"
                f"  WHERE customer_id IS NOT NULL{sc.sql()}\n  GROUP BY customer_id\n)\n")
        if with_value:
            sql = (base + "SELECT strftime('%Y-%m', f.first_ts) AS cohort_month, COUNT(DISTINCT f.customer_id) AS new_customers,\n"
                   "       SUM(o.order_value) AS first_month_order_value\nFROM firsts f\n"
                   "JOIN orders o ON o.customer_id = f.customer_id\n"
                   " AND strftime('%Y-%m', o.order_ts) = strftime('%Y-%m', f.first_ts)\n"
                   "GROUP BY strftime('%Y-%m', f.first_ts)")
        else:
            sql = (base + "SELECT strftime('%Y-%m', first_ts) AS cohort_month, COUNT(*) AS new_customers\nFROM firsts\n"
                   "GROUP BY strftime('%Y-%m', first_ts)")
        pd_ = (PD_LINES + PD_ORDERS + sc.pd("orders") +
               "known = orders[orders['customer_id'].notna()].copy()\n"
               "known['order_month'] = known['order_ts'].dt.strftime('%Y-%m')\n"
               "firsts = known.groupby('customer_id', as_index=False)['order_ts'].min()\n"
               "firsts['cohort_month'] = firsts['order_ts'].dt.strftime('%Y-%m')\n")
        if with_value:
            pd_ += ("m = known.merge(firsts[['customer_id', 'cohort_month']], on='customer_id')\n"
                    "m = m[m['order_month'] == m['cohort_month']]\n"
                    "result = m.groupby('cohort_month', as_index=False).agg(new_customers=('customer_id', 'nunique'),\n"
                    "                                                      first_month_order_value=('order_value', 'sum'))\n")
        else:
            pd_ += "result = firsts.groupby('cohort_month', as_index=False).agg(new_customers=('customer_id', 'count'))\n"

        def oracle(t, cols=cols, sc=sc, with_value=with_value):
            orders = [o for o in orders_of(prep(t)).values() if o["customer_id"] is not None and sc.fn(o["country"])]
            first: dict[int, str] = {}
            for o in orders:
                first[o["customer_id"]] = min(first.get(o["customer_id"], o["order_ts"]), o["order_ts"])
            acc: dict[str, list] = defaultdict(lambda: [0, 0.0])
            for cid, ts in first.items():
                acc[month_of(ts)][0] += 1
            for o in orders:
                cm = month_of(first[o["customer_id"]])
                if month_of(o["order_ts"]) == cm:
                    acc[cm][1] += o["value"]
            return frame(cols, [[k, *v] if with_value else [k, v[0]] for k, v in sorted(acc.items())])

        c = _cols(cols)
        lab = "orders from the United Kingdom" if variant == "uk_size" else "all orders"
        vt = " and the total value of the orders those customers placed in their cohort month" if with_value else ""
        texts = {
            "formal": f"Using {lab}, assign each customer (non-NULL customer_id) to the month (YYYY-MM) of their first "
                      f"order within the data, and report the number of new customers per cohort month{vt}. An order is "
                      f"an invoice with at least one sale line, dated by its earliest line. Return columns: {c}.",
            "conversational": f"When did our customers first buy ({lab})? Count how many customers had their first order "
                              f"in each month{', plus what they spent that first month' if with_value else ''}. "
                              f"Columns: {c}.",
            "abbreviated": f"first-order cohort size by month{' + first-month order value' if with_value else ''}, "
                           f"{lab}, known customers -> {c}",
            "business_terminology": f"New-customer acquisition cohorts from {lab}: accounts by month of first merchandise "
                                    f"order{' with first-month order value' if with_value else ''}. Columns: {c}.",
            "ambiguous": f"How many new customers did we acquire each month ({lab})"
                         f"{' and how much did they spend in that month' if with_value else ''}? Columns: {c}.",
            "compound": f"Build orders (invoices with a sale line, dated by their earliest line) from {lab}, take each "
                        f"customer's earliest order date, bucket it by YYYY-MM and count customers"
                        f"{'; then add the order values of each customer`s orders in that same month' if with_value else ''}. "
                        f"Return {c}.",
        }
        f.add(template="first_purchase_cohort", task_type="customer_cohort", category="aggregation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["cohort_month"], "measures": cols[1:]},
              rule_ids=R_ORD + ["UCI-012", "UCI-019"] + (["UCI-018"] if variant == "uk_size" else []),
              params={"variant": variant})


def _t_order_frequency(f: UciFactory) -> None:
    buckets = {"A": [(1, 1, "1"), (2, 2, "2"), (3, 5, "3-5"), (6, None, "6+")],
               "B": [(1, 1, "1"), (2, 3, "2-3"), (4, 9, "4-9"), (10, None, "10+")]}
    for bk, sk in (("A", "all"), ("B", "all"), ("A", "uk")):
        sc = SCOPES[sk]
        bs = buckets[bk]
        cols = ["order_bucket", "customers", "order_value"]
        case = "CASE " + " ".join(
            f"WHEN n_orders {'= ' + str(lo) if lo == hi else ('>= ' + str(lo) if hi is None else 'BETWEEN ' + str(lo) + ' AND ' + str(hi))} THEN '{lab}'"
            for lo, hi, lab in bs) + " END"
        sql = (SQL_LINES + SQL_ORDERS + ",\nper_customer AS (\n  SELECT customer_id, COUNT(*) AS n_orders, SUM(order_value) AS value\n"
               f"  FROM orders\n  WHERE customer_id IS NOT NULL{sc.sql()}\n  GROUP BY customer_id\n)\n"
               f"SELECT {case} AS order_bucket, COUNT(*) AS customers, SUM(value) AS order_value\nFROM per_customer\n"
               "GROUP BY 1")
        conds = ", ".join(f"per['n'] {'== ' + str(lo) if lo == hi else ('>= ' + str(lo) if hi is None else '.between(' + str(lo) + ', ' + str(hi) + ')')}"
                          .replace("per['n'] .between", "per['n'].between") for lo, hi, _ in bs)
        labels = ", ".join(repr(lab) for _, _, lab in bs)
        pd_ = (PD_LINES + PD_ORDERS + sc.pd("orders") +
               "per = orders[orders['customer_id'].notna()].groupby('customer_id').agg(n=('invoice', 'count'), value=('order_value', 'sum'))\n"
               f"per['order_bucket'] = np.select([{conds}], [{labels}], default='')\n"
               "result = per.groupby('order_bucket', as_index=False).agg(customers=('n', 'count'), order_value=('value', 'sum'))\n")

        def oracle(t, cols=cols, sc=sc, bs=bs):
            n: dict[int, int] = defaultdict(int)
            v: dict[int, float] = defaultdict(float)
            for o in orders_of(prep(t)).values():
                if o["customer_id"] is not None and sc.fn(o["country"]):
                    n[o["customer_id"]] += 1
                    v[o["customer_id"]] += o["value"]
            acc: dict[str, list] = defaultdict(lambda: [0, 0.0])
            for cid, k in n.items():
                lab = next(lab for lo, hi, lab in bs if k >= lo and (hi is None or k <= hi))
                acc[lab][0] += 1
                acc[lab][1] += v[cid]
            return frame(cols, [[k, *a] for k, a in sorted(acc.items())])

        c = _cols(cols)
        bl = ", ".join(f"'{lab}'" for _, _, lab in bs)
        texts = {
            "formal": f"For {sc.label}, count each customer's orders (invoices with at least one sale line; customers "
                      f"with a non-NULL customer_id) and bucket customers into {bl} orders. Report per bucket the number "
                      f"of customers and their total order value; omit empty buckets. Return columns: {c}.",
            "conversational": f"How often do our {sc.short} customers order? Put them into buckets of {bl} orders and "
                              f"tell me how many customers and how much order value fall in each. Columns: {c}.",
            "abbreviated": f"order-frequency buckets {bl}, {sc.short}, known customers: customers + order value -> {c}",
            "business_terminology": f"Purchase-frequency distribution for {sc.short}: identified accounts by number of "
                                    f"merchandise orders ({bl}) with the order value they represent. Columns: {c}.",
            "ambiguous": f"Show the customer order-frequency distribution for {sc.short} using bands {bl}. Columns: {c}.",
            "compound": f"Build orders, keep {sc.short} orders with a customer_id, count orders and sum order value per "
                        f"customer, label each customer {bl} by order count, then count customers and sum value per "
                        f"label. Return {c}.",
        }
        f.add(template="order_frequency_distribution", task_type="customer_frequency_bands", category="aggregation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["order_bucket"], "measures": cols[1:]},
              rule_ids=R_ORD + ["UCI-012", "UCI-016", "UCI-018"], params={"buckets": bk, "scope": sk})


def _t_aov(f: UciFactory) -> None:
    for variant in ("month", "country", "customer_known", "units_month"):
        if variant == "units_month":
            cols = ["month", "orders", "units_per_order", "lines_per_order"]
            sel = ("SELECT strftime('%Y-%m', order_ts) AS month, COUNT(*) AS orders,\n"
                   "       SUM(order_units) * 1.0 / COUNT(*) AS units_per_order,\n"
                   "       SUM(sale_lines) * 1.0 / COUNT(*) AS lines_per_order\nFROM orders\n"
                   "GROUP BY strftime('%Y-%m', order_ts)")
            pdx = ("orders['month'] = orders['order_ts'].dt.strftime('%Y-%m')\n"
                   "result = orders.groupby('month', as_index=False).agg(orders=('invoice', 'count'), units=('order_units', 'sum'),\n"
                   "                                                    lines=('sale_lines', 'sum'))\n"
                   "result['units_per_order'] = result['units'] / result['orders']\n"
                   "result['lines_per_order'] = result['lines'] / result['orders']\n"
                   "result = result[['month', 'orders', 'units_per_order', 'lines_per_order']]\n")
        else:
            g = {"month": "month", "country": "country", "customer_known": "customer_status"}[variant]
            gsql = {"month": "strftime('%Y-%m', order_ts)", "country": "country",
                    "customer_known": "CASE WHEN customer_id IS NULL THEN 'missing' ELSE 'known' END"}[variant]
            cols = [g, "orders", "order_value", "aov"]
            sel = (f"SELECT {gsql} AS {g}, COUNT(*) AS orders, SUM(order_value) AS order_value,\n"
                   f"       SUM(order_value) / COUNT(*) AS aov\nFROM orders\nGROUP BY {gsql}"
                   + ("\nHAVING COUNT(*) >= 10" if variant == "country" else ""))
            pre = {"month": "orders['month'] = orders['order_ts'].dt.strftime('%Y-%m')\n", "country": "",
                   "customer_known": "orders['customer_status'] = np.where(orders['customer_id'].isna(), 'missing', 'known')\n"}[variant]
            pdx = (pre + f"result = orders.groupby('{g}', as_index=False).agg(orders=('invoice', 'count'), order_value=('order_value', 'sum'))\n"
                   "result['aov'] = result['order_value'] / result['orders']\n"
                   + ("result = result[result['orders'] >= 10]\n" if variant == "country" else ""))
        sql = SQL_LINES + SQL_ORDERS + "\n" + sel
        pd_ = PD_LINES + PD_ORDERS + "orders = orders.copy()\n" + pdx

        def oracle(t, cols=cols, variant=variant):
            acc: dict[str, list] = defaultdict(lambda: [0, 0.0, 0, 0])
            for o in orders_of(prep(t)).values():
                k = {"month": month_of(o["order_ts"]), "units_month": month_of(o["order_ts"]), "country": o["country"],
                     "customer_known": "missing" if o["customer_id"] is None else "known"}[variant]
                a = acc[k]
                a[0] += 1
                a[1] += o["value"]
                a[2] += o["units"]
                a[3] += o["sale_lines"]
            if variant == "units_month":
                return frame(cols, [[k, n, u / n, s / n] for k, (n, v, u, s) in sorted(acc.items())])
            return frame(cols, [[k, n, v, v / n] for k, (n, v, u, s) in sorted(acc.items())
                                if variant != "country" or n >= 10])

        c = _cols(cols)
        if variant == "units_month":
            what, g = "the number of orders, sale units per order and sale lines per order", "order month (YYYY-MM)"
        else:
            what = "the number of orders, total order value and average order value (order value / orders)"
            g = {"month": "order month (YYYY-MM)", "country": "country (only countries with at least 10 orders)",
                 "customer_known": "customer status ('known' when customer_id is present, else 'missing')"}[variant]
        texts = {
            "formal": f"An order is an invoice with at least one sale line; its value is the sum of its sale-line values "
                      f"(non-product lines excluded) and it is dated by its earliest line. By {g}, report {what}. "
                      f"Return columns: {c}.",
            "conversational": f"What do our orders look like by {g.split(' (')[0]}? I'd like {what}, computed from totals "
                              f"rather than averaging averages. Columns: {c}.",
            "abbreviated": f"{'units/lines per order' if variant == 'units_month' else 'orders, order value, AOV'} by "
                           f"{g.split(' (')[0]}{' (>= 10 orders)' if variant == 'country' else ''} -> {c}",
            "business_terminology": f"Basket KPIs by {g}: {'order count, units per order and lines per order' if variant == 'units_month' else 'order count, merchandise order value and AOV'}"
                                    f" (postage and service lines excluded). Columns: {c}.",
            "ambiguous": f"Give me the basket {'size' if variant == 'units_month' else 'value'} metrics by "
                         f"{g.split(' (')[0]}{', for the countries with enough orders' if variant == 'country' else ''}. "
                         f"Columns: {c}.",
            "compound": f"Group lines by invoice keeping invoices with a sale line, take the earliest line time, sale "
                        f"value, sale units and sale-line count of each; then group these orders by {g} and compute "
                        f"{what}. Return {c}.",
        }
        f.add(template="order_value_metrics", task_type="aov_basket_metrics", category="calculation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [cols[0]], "measures": cols[1:]},
              rule_ids=R_ORD + ["UCI-015"] + (["UCI-012"] if variant == "customer_known" else [])
              + (["UCI-018"] if variant == "country" else []), params={"variant": variant}, edge=variant != "country",
              context={"definitions": {"customer status": "'known' when customer_id is present, else 'missing'"}}
              if variant == "customer_known" else None)


def _t_multi_country(f: UciFactory) -> None:
    for variant in ("list", "with_invoices"):
        cols = ["customer_id", "countries"] + (["invoices"] if variant == "with_invoices" else [])
        extra = ", COUNT(DISTINCT invoice) AS invoices" if variant == "with_invoices" else ""
        sql = (f"SELECT customer_id, COUNT(DISTINCT country) AS countries{extra}\nFROM transactions\n"
               "WHERE customer_id IS NOT NULL\nGROUP BY customer_id\nHAVING COUNT(DISTINCT country) > 1")
        pd_ = ("k = transactions[transactions['customer_id'].notna()]\n"
               "g = k.groupby('customer_id', as_index=False).agg(countries=('country', 'nunique')"
               + (", invoices=('invoice', 'nunique')" if variant == "with_invoices" else "") + ")\n"
               "result = g[g['countries'] > 1]\n")

        def oracle(t, cols=cols, variant=variant):
            ctry: dict[int, set] = defaultdict(set)
            inv: dict[int, set] = defaultdict(set)
            for r in t["transactions"]:
                if r["customer_id"] is not None:
                    ctry[r["customer_id"]].add(r["country"])
                    inv[r["customer_id"]].add(r["invoice"])
            return frame(cols, [[k, len(v)] + ([len(inv[k])] if variant == "with_invoices" else [])
                                for k, v in sorted(ctry.items()) if len(v) > 1])

        c = _cols(cols)
        it = " and the number of distinct invoices" if variant == "with_invoices" else ""
        texts = {
            "formal": f"Identify customers (non-NULL customer_id) whose lines carry more than one distinct country, "
                      f"reporting the number of distinct countries{it}. Return columns: {c}.",
            "conversational": f"Are there customers who show up under more than one country? List them with how many "
                              f"countries{' and invoices' if it else ''}. Columns: {c}.",
            "abbreviated": f"customers with > 1 country{', + invoices' if it else ''} -> {c}",
            "business_terminology": f"Customer master-data exception report: accounts attributed to multiple countries"
                                    f"{' with invoice counts' if it else ''}. Columns: {c}.",
            "ambiguous": f"Which customers have inconsistent country data? Columns: {c}.",
            "compound": f"Ignore lines without customer_id, count distinct countries{' and invoices' if it else ''} per "
                        f"customer and keep customers with more than one country. Return {c}.",
        }
        f.add(template="customer_multi_country", task_type="master_data_consistency", category="validation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["customer_id"], "measures": cols[1:], "units": "count"},
              rule_ids=["UCI-012", "UCI-018"], params={"variant": variant}, tables=("transactions",))


def _t_mom_growth(f: UciFactory) -> None:
    for sk in ("all", "uk", "non_uk"):
        sc = SCOPES[sk]
        cols = ["month", "net_product_sales", "prior_month_net_sales", "mom_growth_pct"]
        sql = (SQL_LINES + ",\nm AS (\n  SELECT month, SUM(line_value) AS net\n  FROM lines\n"
               f"  WHERE {SALE_RET}{sc.sql()}\n  GROUP BY month\n)\n"
               "SELECT c.month, c.net AS net_product_sales, p.net AS prior_month_net_sales,\n"
               "       CASE WHEN p.net IS NULL OR p.net = 0 THEN NULL ELSE 100.0 * (c.net - p.net) / p.net END AS mom_growth_pct\n"
               "FROM m c\nLEFT JOIN m p ON p.month = strftime('%Y-%m', date(c.month || '-01', '-1 month'))")
        pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s") +
               "m = s.groupby('month', as_index=False)['line_value'].sum().rename(columns={'line_value': 'net_product_sales'})\n"
               "m['prior_key'] = (pd.to_datetime(m['month'] + '-01') - pd.DateOffset(months=1)).dt.strftime('%Y-%m')\n"
               "prior = m[['month', 'net_product_sales']].rename(columns={'month': 'prior_key', 'net_product_sales': 'prior_month_net_sales'})\n"
               "m = m.merge(prior, on='prior_key', how='left')\n"
               "p = m['prior_month_net_sales']\n"
               "m['mom_growth_pct'] = 100.0 * (m['net_product_sales'] - p) / p.where(p != 0)\n"
               "result = m[['month', 'net_product_sales', 'prior_month_net_sales', 'mom_growth_pct']]\n")

        def oracle(t, cols=cols, sc=sc):
            net: dict[str, float] = defaultdict(float)
            for ln in _lines_in(t, sc):
                net[ln["month"]] += ln["value"]
            rows = []
            for mth, v in sorted(net.items()):
                p = net.get(prev_month(mth))
                rows.append([mth, v, p, growth_pct(v, p)])
            return frame(cols, rows)

        c = _cols(cols)
        texts = {
            "formal": f"For {sc.label}, report monthly net product sales, the previous calendar month's net product sales "
                      f"and month-over-month growth % = 100 x (current - prior) / prior. Prior and growth are NULL when "
                      f"the previous calendar month has no product activity (do not skip over gap months) or is 0. "
                      f"Return columns: {c}.",
            "conversational": f"How did {sc.short} net sales move month on month? Show each month, the month before and "
                              f"the % change - blank if the previous calendar month is missing. Columns: {c}.",
            "abbreviated": f"MoM growth % net product sales, {sc.short}, prior = previous calendar month (NULL if absent) "
                           f"-> {c}",
            "business_terminology": f"Sequential (MoM) net merchandise sales growth for {sc.short} against the immediately "
                                    f"preceding calendar month; comparatives unavailable for gap months. Columns: {c}.",
            "ambiguous": f"What's the month-on-month trend in net sales for {sc.short}? Columns: {c}.",
            "compound": f"Total net product sales (sale plus return lines) of {sc.short} per YYYY-MM, look up the total of "
                        f"the previous calendar month for each month, and compute 100 x (current - prior) / prior, leaving "
                        f"NULL where there is no prior or it is 0. Return {c}.",
        }
        f.add(template="mom_growth", task_type="period_over_period_growth", category="calculation",
              difficulty="advanced", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["month"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              rule_ids=R_NET + ["UCI-017", "UCI-025"], params={"scope": sk})


def _t_weekly(f: UciFactory) -> None:
    for sk in ("all", "uk", "non_uk"):
        sc = SCOPES[sk]
        cols = ["week_start", "sale_lines", "net_product_sales"]
        sql = (SQL_LINES + "\nSELECT date(invoice_date, '-6 days', 'weekday 1') AS week_start,\n"
               "       SUM(CASE WHEN line_type = 'sale' THEN 1 ELSE 0 END) AS sale_lines,\n"
               f"       SUM(line_value) AS net_product_sales\nFROM lines\nWHERE {SALE_RET}{sc.sql()}\n"
               "GROUP BY date(invoice_date, '-6 days', 'weekday 1')")
        pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}].copy()\n" + sc.pd("s") +
               "d = s['invoice_date'].dt.normalize()\n"
               "s['week_start'] = (d - pd.to_timedelta(d.dt.weekday, unit='D')).dt.strftime('%Y-%m-%d')\n"
               "s['is_sale'] = (s['line_type'] == 'sale').astype(int)\n"
               "result = s.groupby('week_start', as_index=False).agg(sale_lines=('is_sale', 'sum'),\n"
               "                                                    net_product_sales=('line_value', 'sum'))\n")

        def oracle(t, cols=cols, sc=sc):
            acc: dict[str, list] = defaultdict(lambda: [0, 0.0])
            for ln in _lines_in(t, sc):
                a = acc[week_start(ln["invoice_date"])]
                a[0] += ln["cls"] == "sale"
                a[1] += ln["value"]
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        texts = {
            "formal": f"For {sc.label}, report weekly sale-line counts and net product sales, where a week runs Monday to "
                      f"Sunday and is labelled by its Monday date (YYYY-MM-DD). Return columns: {c}.",
            "conversational": f"Can I get {sc.short} net sales week by week (Monday-start weeks, labelled by the Monday), "
                              f"with the number of sale lines? Columns: {c}.",
            "abbreviated": f"weekly (Mon-start) sale lines + net product sales, {sc.short} -> {c}",
            "business_terminology": f"Weekly trading summary for {sc.short} on a Monday-Sunday retail week: merchandise "
                                    f"sale-line volume and net sales after credit notes. Columns: {c}.",
            "ambiguous": f"Show weekly net sales for {sc.short} on our standard week definition. Columns: {c}.",
            "compound": f"Keep product sale and return lines of {sc.short}, map each invoice_date to the Monday of its "
                        f"week, then count sale lines and sum quantity x price per Monday. Return {c}.",
        }
        f.add(template="weekly_net_sales", task_type="weekly_time_series", category="aggregation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["week_start"], "measures": cols[1:], "revenue_basis": "net_product_sales"},
              rule_ids=R_NET + ["UCI-017"], params={"scope": sk})


def _t_date_parts(f: UciFactory) -> None:
    for variant in ("weekday", "hour", "quarter"):
        if variant == "weekday":
            cols = ["iso_weekday", "orders", "order_value"]
            wd = "CASE strftime('%w', order_ts) WHEN '0' THEN 7 ELSE CAST(strftime('%w', order_ts) AS INTEGER) END"
            sql = (SQL_LINES + SQL_ORDERS + f"\nSELECT {wd} AS iso_weekday, COUNT(*) AS orders, SUM(order_value) AS order_value\n"
                   f"FROM orders\nGROUP BY {wd}")
            pd_ = (PD_LINES + PD_ORDERS + "orders = orders.assign(iso_weekday=orders['order_ts'].dt.weekday + 1)\n"
                   "result = orders.groupby('iso_weekday', as_index=False).agg(orders=('invoice', 'count'), order_value=('order_value', 'sum'))\n")
            rules = R_ORD
        elif variant == "hour":
            cols = ["hour", "sale_lines", "units_sold"]
            sql = (SQL_LINES + "\nSELECT CAST(strftime('%H', invoice_date) AS INTEGER) AS hour, COUNT(*) AS sale_lines,\n"
                   "       SUM(quantity) AS units_sold\nFROM lines\nWHERE line_type = 'sale'\n"
                   "GROUP BY CAST(strftime('%H', invoice_date) AS INTEGER)")
            pd_ = (PD_LINES + "s = tx[tx['line_type'] == 'sale']\ns = s.assign(hour=s['invoice_date'].dt.hour)\n"
                   "result = s.groupby('hour', as_index=False).agg(sale_lines=('line_id', 'count'), units_sold=('quantity', 'sum'))\n")
            rules = ["UCI-004", "UCI-006", "UCI-011", "UCI-017"]
        else:
            cols = ["quarter", "sale_lines", "net_product_sales"]
            q = "strftime('%Y', invoice_date) || '-Q' || ((CAST(strftime('%m', invoice_date) AS INTEGER) + 2) / 3)"
            sql = (SQL_LINES + f"\nSELECT {q} AS quarter,\n       SUM(CASE WHEN line_type = 'sale' THEN 1 ELSE 0 END) AS sale_lines,\n"
                   f"       SUM(line_value) AS net_product_sales\nFROM lines\nWHERE {SALE_RET}\nGROUP BY {q}")
            pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}].copy()\n"
                   "s['quarter'] = s['invoice_date'].dt.year.astype(str) + '-Q' + s['invoice_date'].dt.quarter.astype(str)\n"
                   "s['is_sale'] = (s['line_type'] == 'sale').astype(int)\n"
                   "result = s.groupby('quarter', as_index=False).agg(sale_lines=('is_sale', 'sum'), net_product_sales=('line_value', 'sum'))\n")
            rules = R_NET + ["UCI-017"]

        def oracle(t, cols=cols, variant=variant):
            acc: dict[Any, list] = defaultdict(lambda: [0, 0])
            lines = prep(t)
            if variant == "weekday":
                for o in orders_of(lines).values():
                    a = acc[iso_weekday(o["order_ts"])]
                    a[0] += 1
                    a[1] += o["value"]
            else:
                for ln in lines:
                    if variant == "hour" and ln["cls"] == "sale":
                        a = acc[hour_of(ln["invoice_date"])]
                        a[0] += 1
                        a[1] += ln["quantity"]
                    elif variant == "quarter" and ln["cls"] in ("sale", "return"):
                        a = acc[quarter_of(ln["invoice_date"])]
                        a[0] += ln["cls"] == "sale"
                        a[1] += ln["value"]
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        part = {"weekday": "ISO weekday of the order date (1 = Monday ... 7 = Sunday)",
                "hour": "hour of day (0-23) of the sale line's invoice_date",
                "quarter": "calendar quarter of invoice_date labelled 'YYYY-Qn'"}[variant]
        meas = {"weekday": "the number of orders and their total order value",
                "hour": "the number of sale lines and units sold",
                "quarter": "the number of sale lines and net product sales"}[variant]
        texts = {
            "formal": f"Derive the {part} and report {meas} per value. Return columns: {c}.",
            "conversational": f"Break down {meas} by {part.split(' (')[0].replace('ISO ', '')}"
                              f"{' (Monday = 1, Sunday = 7)' if variant == 'weekday' else ''}"
                              f"{' (label quarters like 2011-Q1)' if variant == 'quarter' else ''}. Columns: {c}.",
            "abbreviated": f"{ {'weekday': 'orders + order value by ISO weekday (Mon=1)', 'hour': 'sale lines + units by hour 0-23', 'quarter': 'sale lines + net product sales by YYYY-Qn'}[variant] } -> {c}",
            "business_terminology": f"Trading-pattern analysis: {meas} by {part}. Columns: {c}.",
            "ambiguous": f"When do we trade? Give {meas} by "
                         f"{ {'weekday': 'day of the week', 'hour': 'hour', 'quarter': 'quarter'}[variant] } using the "
                         f"standard bucketing. Columns: {c}.",
            "compound": f"Parse invoice_date{' of each order (earliest line of invoices with a sale line)' if variant == 'weekday' else ''}, "
                        f"extract the {part}, then aggregate {meas} per extracted value. Return {c}.",
        }
        f.add(template="invoice_date_parts", task_type="datetime_part_derivation", category="loading", difficulty="basic",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [cols[0]], "measures": cols[1:]}, rule_ids=rules, params={"variant": variant},
              edge=variant != "hour")


def _t_pivot(f: UciFactory) -> None:
    insts = [
        ("net", [UK, IE, DE, FR], ["2010-11", "2010-12", "2011-01", "2011-02"], True),
        ("net", ["Netherlands", "Spain", "Belgium", "Switzerland", "Portugal"], ["2010-12", "2011-03", "2011-06"], False),
        ("orders", [UK, DE, FR, IE], ["2010-12", "2011-01", "2011-02", "2011-03"], True),
        ("returned", [UK, IE, DE], ["2010-10", "2010-11", "2010-12", "2011-01", "2011-02"], True),
    ]
    for measure, countries, months, edge in insts:
        mcols = [f"{measure}_{m.replace('-', '_')}" for m in months]
        cols = ["country"] + mcols
        clist = ", ".join(f"'{c}'" for c in countries)
        mlist = ", ".join(f"'{m}'" for m in months)
        if measure == "orders":
            body = ",\n".join(f"       SUM(CASE WHEN order_month = '{m}' THEN 1 ELSE 0 END) AS {mc}" for m, mc in zip(months, mcols))
            sql = (SQL_LINES + SQL_ORDERS + ",\no AS (SELECT country, strftime('%Y-%m', order_ts) AS order_month FROM orders)\n"
                   f"SELECT country,\n{body}\nFROM o\nWHERE country IN ({clist}) AND order_month IN ({mlist})\nGROUP BY country")
            pd_ = (PD_LINES + PD_ORDERS + "o = orders.assign(order_month=orders['order_ts'].dt.strftime('%Y-%m'))\n"
                   f"o = o[o['country'].isin([{clist}]) & o['order_month'].isin([{mlist}])]\n"
                   "p = o.pivot_table(index='country', columns='order_month', values='invoice', aggfunc='count', fill_value=0)\n")
        else:
            cls = SALE_RET if measure == "net" else "line_type = 'return'"
            val = "line_value" if measure == "net" else "-line_value"
            body = ",\n".join(f"       SUM(CASE WHEN month = '{m}' THEN {val} ELSE 0 END) AS {mc}" for m, mc in zip(months, mcols))
            sql = (SQL_LINES + f"\nSELECT country,\n{body}\nFROM lines\n"
                   f"WHERE {cls} AND country IN ({clist}) AND month IN ({mlist})\nGROUP BY country")
            pcls = PD_SALE_RET if measure == "net" else "(tx['line_type'] == 'return')"
            pd_ = (PD_LINES + f"s = tx[{pcls} & tx['country'].isin([{clist}]) & tx['month'].isin([{mlist}])].copy()\n"
                   + ("s['line_value'] = -s['line_value']\n" if measure == "returned" else "") +
                   "p = s.pivot_table(index='country', columns='month', values='line_value', aggfunc='sum', fill_value=0.0)\n")
        pd_ += (f"p = p.reindex(columns=[{mlist}], fill_value=0)\n"
                f"p.columns = [{', '.join(repr(mc) for mc in mcols)}]\n"
                "result = p.rename_axis('country').reset_index()\n")

        def oracle(t, cols=cols, measure=measure, countries=countries, months=months):
            acc: dict[str, dict[str, float]] = defaultdict(lambda: {m: 0 for m in months})
            lines = prep(t)
            if measure == "orders":
                for o in orders_of(lines).values():
                    m = month_of(o["order_ts"])
                    if o["country"] in countries and m in months:
                        acc[o["country"]][m] += 1
            else:
                for ln in lines:
                    ok = ln["cls"] in ("sale", "return") if measure == "net" else ln["cls"] == "return"
                    if ok and ln["country"] in countries and ln["month"] in months:
                        acc[ln["country"]][ln["month"]] += ln["value"] if measure == "net" else -ln["value"]
            return frame(cols, [[k] + [v[m] for m in months] for k, v in sorted(acc.items())])

        c = _cols(cols)
        mt = {"net": "net product sales (GBP)", "orders": "number of orders (by order month)",
              "returned": "returned value (magnitude of product returns, GBP)"}[measure]
        cl, ml = ", ".join(countries), ", ".join(months)
        texts = {
            "formal": f"Produce a country x month pivot of {mt} for countries {cl} and months {ml}: one row per listed "
                      f"country that has activity in those months, one column per month in that order, 0 where there is "
                      f"none. Return columns: {c}.",
            "conversational": f"Can you lay out {mt} with countries ({cl}) down the side and months ({ml}) across the "
                              f"top? Zero where nothing happened; skip countries with no activity at all. Columns: {c}.",
            "abbreviated": f"pivot {measure} country x month, countries {cl}, months {ml}, 0-filled -> {c}",
            "business_terminology": f"Market-by-period matrix of {mt} for {cl} across {ml} (nil periods shown as 0). "
                                    f"Columns: {c}.",
            "ambiguous": f"Show the usual country-by-month grid of {measure} for {cl} over {ml}. Columns: {c}.",
            "compound": f"{'Build orders (dated by their earliest line), keep' if measure == 'orders' else 'Keep ' + ('product sale and return' if measure == 'net' else 'product return') + ' lines of'} "
                        f"countries {cl} in months {ml}, aggregate {mt} per country and month, then pivot months into "
                        f"columns in the listed order with 0 for missing cells. Return {c}.",
        }
        f.add(template="country_month_pivot", task_type="pivot_country_month", category="reshaping",
              difficulty="advanced", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["country"], "measures": mcols, "units": "count" if measure == "orders" else "GBP"},
              rule_ids=(R_ORD if measure == "orders" else R_NET) + ["UCI-017", "UCI-018"],
              params={"measure": measure, "countries": countries, "months": months}, edge=edge)


def _t_bridge_reconciliation(f: UciFactory) -> None:
    for grain in (None, "month", "country"):
        gcols = [grain] if grain else []
        mcols = ["total_line_value", "gross_product_sales", "returns", "non_product_net", "bad_debt_adjustments",
                 "other_line_value", "unexplained_difference"]
        cols = gcols + mcols
        gsel = f"{grain}, " if grain else ""
        sql = (SQL_LINES + ",\nb AS (\n"
               f"  SELECT {gsel}SUM(line_value) AS total,\n"
               "         SUM(CASE WHEN line_type = 'sale' THEN line_value ELSE 0 END) AS gross,\n"
               "         SUM(CASE WHEN line_type = 'return' THEN line_value ELSE 0 END) AS ret,\n"
               "         SUM(CASE WHEN line_type IN ('non_product', 'non_product_reversal') THEN line_value ELSE 0 END) AS np,\n"
               "         SUM(CASE WHEN line_type = 'bad_debt_adjustment' THEN line_value ELSE 0 END) AS bd,\n"
               "         SUM(CASE WHEN line_type IN ('stock_adjustment', 'zero_price') THEN line_value ELSE 0 END) AS other\n"
               "  FROM lines" + (f"\n  GROUP BY {grain}" if grain else "") + "\n)\n"
               f"SELECT {gsel}ROUND(total, 2) AS total_line_value, ROUND(gross, 2) AS gross_product_sales,\n"
               "       ROUND(ret, 2) AS returns, ROUND(np, 2) AS non_product_net, ROUND(bd, 2) AS bad_debt_adjustments,\n"
               "       ROUND(other, 2) AS other_line_value, ROUND(total - (gross + ret + np + bd + other), 2) AS unexplained_difference\n"
               "FROM b")
        part = ("v = tx['line_value']\nlt = tx['line_type']\n"
                "tx = tx.assign(total=v, gross=v.where(lt == 'sale', 0.0), ret=v.where(lt == 'return', 0.0),\n"
                "               np_=v.where(lt.isin(['non_product', 'non_product_reversal']), 0.0),\n"
                "               bd=v.where(lt == 'bad_debt_adjustment', 0.0),\n"
                "               other=v.where(lt.isin(['stock_adjustment', 'zero_price']), 0.0))\n"
                "parts = ['total', 'gross', 'ret', 'np_', 'bd', 'other']\n")
        if grain:
            part += f"b = tx.groupby('{grain}', as_index=False)[parts].sum()\n"
        else:
            part += "b = tx[parts].sum().to_frame().T\n"
        part += ("b['diff'] = b['total'] - (b['gross'] + b['ret'] + b['np_'] + b['bd'] + b['other'])\n"
                 f"result = b[{gcols!r} + parts + ['diff']].copy()\n"
                 "for col in parts + ['diff']:\n"
                 "    result[col] = result[col].astype(float).round(2)\n")
        pd_ = PD_LINES + part

        def oracle(t, cols=cols, grain=grain):
            acc: dict[Any, dict[str, float]] = defaultdict(lambda: defaultdict(float))
            for ln in prep(t):
                a = acc[ln[grain] if grain else None]
                a["total"] += ln["value"]
                k = {"sale": "gross", "return": "ret", "non_product": "np", "non_product_reversal": "np",
                     "bad_debt_adjustment": "bd", "stock_adjustment": "other", "zero_price": "other"}[ln["cls"]]
                a[k] += ln["value"]
            rows = []
            for k, a in sorted(acc.items(), key=lambda kv: (kv[0] is None, kv[0] or "")):
                parts = [a["gross"], a["ret"], a["np"], a["bd"], a["other"]]
                diff = a["total"] - sum(parts)
                rows.append(([k] if grain else []) + [r2(x) for x in [a["total"], *parts, diff]])
            return frame(cols, rows)

        c = _cols(cols)
        by = f" by {grain}" if grain else ""
        texts = {
            "formal": f"Reconcile the total line value (sum of quantity x price over all lines){by} to its components: "
                      f"gross product sales, returns, non-product net (non-product lines and their reversals), bad-debt "
                      f"adjustments and other lines (stock adjustments and zero-price lines), plus the unexplained "
                      f"difference (total minus the sum of the components). Round every amount to 2 dp. Return columns: "
                      f"{c}.",
            "conversational": f"Can you prove that everything on the invoices{by} adds up? Split the total value into "
                              f"product sales, returns, postage/fees, bad debt and the rest, and show any leftover "
                              f"difference - all to 2 decimals. Columns: {c}.",
            "abbreviated": f"line-value bridge{by}: total vs gross, returns, non-product, bad debt, other, diff (2dp) -> {c}",
            "business_terminology": f"Revenue completeness reconciliation{by}: ledger total of invoice lines bridged to "
                                    f"gross merchandise sales, credit notes, sundry/service income, bad-debt write-offs "
                                    f"and nil-value lines, with the unreconciled residual; 2 dp. Columns: {c}.",
            "ambiguous": f"Run the standard sales bridge reconciliation{by} (amounts to 2 dp). Columns: {c}.",
            "compound": f"Classify every line, then{by.replace(' by', ' per')} sum quantity x price over all lines and "
                        f"separately per component (sale; return; non_product + non_product_reversal; "
                        f"bad_debt_adjustment; stock_adjustment + zero_price), subtract the component sum from the total "
                        f"and round everything to 2 dp. Return {c}.",
        }
        f.add(template="sales_bridge_reconciliation", task_type="revenue_bridge_reconciliation",
              category="reconciliation", difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": gcols, "measures": mcols}, compare={"round_dp": 2},
              rule_ids=["UCI-001", "UCI-004", "UCI-005", "UCI-006", "UCI-007", "UCI-008", "UCI-009", "UCI-010", "UCI-011"]
              + (["UCI-017"] if grain == "month" else []) + (["UCI-018"] if grain == "country" else []),
              params={"grain": grain})


def _t_multi_timestamp(f: UciFactory) -> None:
    for variant in ("list", "summary"):
        if variant == "list":
            cols = ["invoice", "lines", "first_line_ts", "last_line_ts"]
            sql = ("SELECT invoice, COUNT(*) AS lines, MIN(invoice_date) AS first_line_ts, MAX(invoice_date) AS last_line_ts\n"
                   "FROM transactions\nGROUP BY invoice\nHAVING COUNT(DISTINCT invoice_date) > 1")
            pd_ = ("g = transactions.groupby('invoice', as_index=False).agg(lines=('line_id', 'count'), first_line_ts=('invoice_date', 'min'),\n"
                   "                                                     last_line_ts=('invoice_date', 'max'), n_ts=('invoice_date', 'nunique'))\n"
                   "g = g[g['n_ts'] > 1].copy()\n"
                   "g['first_line_ts'] = g['first_line_ts'].dt.strftime('%Y-%m-%d %H:%M:%S')\n"
                   "g['last_line_ts'] = g['last_line_ts'].dt.strftime('%Y-%m-%d %H:%M:%S')\n"
                   "result = g[['invoice', 'lines', 'first_line_ts', 'last_line_ts']]\n")
        else:
            cols = ["multi_timestamp_invoices", "spanning_two_days", "spanning_two_months"]
            sql = ("WITH g AS (\n  SELECT invoice, MIN(invoice_date) AS first_ts, MAX(invoice_date) AS last_ts\n"
                   "  FROM transactions\n  GROUP BY invoice\n  HAVING COUNT(DISTINCT invoice_date) > 1\n)\n"
                   "SELECT COUNT(*) AS multi_timestamp_invoices,\n"
                   "       COALESCE(SUM(CASE WHEN date(first_ts) <> date(last_ts) THEN 1 ELSE 0 END), 0) AS spanning_two_days,\n"
                   "       COALESCE(SUM(CASE WHEN strftime('%Y-%m', first_ts) <> strftime('%Y-%m', last_ts) THEN 1 ELSE 0 END), 0) AS spanning_two_months\n"
                   "FROM g")
            pd_ = ("g = transactions.groupby('invoice').agg(first_ts=('invoice_date', 'min'), last_ts=('invoice_date', 'max'),\n"
                   "                                        n_ts=('invoice_date', 'nunique'))\n"
                   "g = g[g['n_ts'] > 1]\n"
                   "days = int((g['first_ts'].dt.normalize() != g['last_ts'].dt.normalize()).sum())\n"
                   "months = int((g['first_ts'].dt.strftime('%Y-%m') != g['last_ts'].dt.strftime('%Y-%m')).sum())\n"
                   "result = pd.DataFrame({'multi_timestamp_invoices': [len(g)], 'spanning_two_days': [days],\n"
                   "                       'spanning_two_months': [months]})\n")

        def oracle(t, cols=cols, variant=variant):
            ts: dict[str, list[str]] = defaultdict(list)
            for r in t["transactions"]:
                ts[r["invoice"]].append(r["invoice_date"])
            multi = {k: v for k, v in ts.items() if len(set(v)) > 1}
            if variant == "list":
                return frame(cols, [[k, len(v), min(v), max(v)] for k, v in sorted(multi.items())])
            return frame(cols, [[len(multi), sum(day_of(min(v)) != day_of(max(v)) for v in multi.values()),
                                 sum(month_of(min(v)) != month_of(max(v)) for v in multi.values())]])

        c = _cols(cols)
        what = ("list each such invoice with its number of lines and its first and last line timestamps "
                "('YYYY-MM-DD HH:MM:SS')" if variant == "list" else
                "count such invoices and how many of them span two calendar days and two calendar months")
        texts = {
            "formal": f"Find invoices whose lines carry more than one distinct invoice_date timestamp and {what}. Return "
                      f"columns: {c}.",
            "conversational": f"Some invoices have lines stamped at different times. Can you {what.replace('list', 'list')}? "
                              f"Columns: {c}.",
            "abbreviated": f"invoices with > 1 distinct invoice_date: "
                           f"{'lines, first/last ts' if variant == 'list' else 'count, cross-day, cross-month'} -> {c}",
            "business_terminology": f"Invoice timestamp integrity check: documents posted across several timestamps"
                                    f"{', with line counts and first/last posting times' if variant == 'list' else ', and how many straddle a day or a month-end cut-off'}. "
                                    f"Columns: {c}.",
            "ambiguous": f"Which invoices have inconsistent timestamps"
                         f"{'' if variant == 'list' else ', and do any cross a cut-off'}? Columns: {c}.",
            "compound": f"Group lines by invoice, keep invoices with more than one distinct invoice_date, then "
                        f"{'report their line count and min/max timestamp' if variant == 'list' else 'compare the dates and months of their first and last timestamps and count'}. "
                        f"Return {c}.",
        }
        f.add(template="invoice_multi_timestamp", task_type="timestamp_consistency", category="validation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["invoice"] if variant == "list" else [], "measures": cols[1:] if variant == "list" else cols,
                        "units": "count"},
              rule_ids=["UCI-017"], params={"variant": variant}, tables=("transactions",))


def _t_country_share(f: UciFactory) -> None:
    for variant in ("all", "non_uk", "orders"):
        if variant == "orders":
            cols = ["country", "orders", "order_share_pct"]
            sql = (SQL_LINES + SQL_ORDERS + ",\nc AS (SELECT country, COUNT(*) AS n FROM orders GROUP BY country)\n"
                   "SELECT country, n AS orders, 100.0 * n / (SELECT SUM(n) FROM c) AS order_share_pct\nFROM c")
            pd_ = (PD_LINES + PD_ORDERS + "c = orders.groupby('country', as_index=False).agg(orders=('invoice', 'count'))\n"
                   "c['order_share_pct'] = 100.0 * c['orders'] / c['orders'].sum()\nresult = c\n")
        else:
            sc = SCOPES[variant]
            cols = ["country", "net_product_sales", "share_pct"]
            sql = (SQL_LINES + f",\nc AS (\n  SELECT country, SUM(line_value) AS net\n  FROM lines\n  WHERE {SALE_RET}{sc.sql()}\n"
                   "  GROUP BY country\n)\nSELECT country, net AS net_product_sales,\n"
                   "       100.0 * net / NULLIF((SELECT SUM(net) FROM c), 0) AS share_pct\nFROM c")
            pd_ = (PD_LINES + f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s") +
                   "c = s.groupby('country', as_index=False).agg(net_product_sales=('line_value', 'sum'))\n"
                   "total = c['net_product_sales'].sum()\n"
                   "c['share_pct'] = 100.0 * c['net_product_sales'] / total if total != 0 else None\nresult = c\n")

        def oracle(t, cols=cols, variant=variant):
            acc: dict[str, float] = defaultdict(int if variant == "orders" else float)
            lines = prep(t)
            if variant == "orders":
                for o in orders_of(lines).values():
                    acc[o["country"]] += 1
            else:
                for ln in lines:
                    if ln["cls"] in ("sale", "return") and SCOPES[variant].fn(ln["country"]):
                        acc[ln["country"]] += ln["value"]
            total = sum(acc.values())
            return frame(cols, [[k, v, None if not total else 100.0 * v / total] for k, v in sorted(acc.items())])

        c = _cols(cols)
        if variant == "orders":
            what, sc_lab = "number of orders and each country's share of all orders (percent)", "all countries"
        else:
            what = "net product sales and each country's share of the scope's total net product sales (percent)"
            sc_lab = SCOPES[variant].label
        texts = {
            "formal": f"For {sc_lab}, report by country the {what}; shares are 100 x country value / total and NULL if "
                      f"the total is 0. Return columns: {c}.",
            "conversational": f"What slice of our {'orders' if variant == 'orders' else 'net sales'} does each country "
                              f"account for ({'export markets only' if variant == 'non_uk' else 'all countries'})? Give "
                              f"the amount and the % share. Columns: {c}.",
            "abbreviated": f"country {'order' if variant == 'orders' else 'net product sales'} share %, "
                           f"{'non-UK' if variant == 'non_uk' else 'all'} -> {c}",
            "business_terminology": f"Geographic mix of {'order volume' if variant == 'orders' else 'net merchandise revenue'}"
                                    f" for {sc_lab}: contribution and percentage share by market. Columns: {c}.",
            "ambiguous": f"What's the country mix for {sc_lab}? Use "
                         f"{'order counts' if variant == 'orders' else 'net sales'}. Columns: {c}.",
            "compound": f"{'Build orders and count them' if variant == 'orders' else 'Total net product sales'} per country "
                        f"for {sc_lab}, sum those across countries, and divide each country's figure by the total x 100. "
                        f"Return {c}.",
        }
        f.add(template="country_share", task_type="share_of_total", category="calculation", difficulty="intermediate",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["country"], "measures": cols[1:]},
              rule_ids=(R_ORD if variant == "orders" else R_NET) + ["UCI-018", "UCI-026"], params={"variant": variant})


def _t_missing_customer(f: UciFactory) -> None:
    for grain in (None, "month", "country"):
        gcols = [grain] if grain else []
        mcols = ["lines", "missing_customer_lines", "missing_line_share", "net_product_sales",
                 "missing_customer_net_sales", "missing_value_share"]
        cols = gcols + mcols
        gsel = f"{grain}, " if grain else ""
        sql = (SQL_LINES + ",\ng AS (\n"
               f"  SELECT {gsel}COUNT(*) AS n, SUM(CASE WHEN customer_id IS NULL THEN 1 ELSE 0 END) AS n_missing,\n"
               f"         SUM(CASE WHEN {SALE_RET} THEN line_value ELSE 0 END) AS net,\n"
               f"         SUM(CASE WHEN {SALE_RET} AND customer_id IS NULL THEN line_value ELSE 0 END) AS net_missing\n"
               "  FROM lines" + (f"\n  GROUP BY {grain}" if grain else "") + "\n)\n"
               f"SELECT {gsel}n AS lines, n_missing AS missing_customer_lines, n_missing * 1.0 / NULLIF(n, 0) AS missing_line_share,\n"
               "       net AS net_product_sales, net_missing AS missing_customer_net_sales,\n"
               "       net_missing / NULLIF(net, 0) AS missing_value_share\nFROM g")
        part = (f"pr = {PD_SALE_RET}\nmiss = tx['customer_id'].isna()\n"
                "tx = tx.assign(n=1, n_missing=miss.astype(int), net=tx['line_value'].where(pr, 0.0),\n"
                "               net_missing=tx['line_value'].where(pr & miss, 0.0))\n"
                "cols = ['n', 'n_missing', 'net', 'net_missing']\n")
        part += (f"g = tx.groupby('{grain}', as_index=False)[cols].sum()\n" if grain else "g = tx[cols].sum().to_frame().T\n")
        part += ("g['missing_line_share'] = g['n_missing'] / g['n'].where(g['n'] != 0)\n"
                 "g['missing_value_share'] = g['net_missing'] / g['net'].where(g['net'] != 0)\n"
                 f"result = g[{gcols!r} + ['n', 'n_missing', 'missing_line_share', 'net', 'net_missing', 'missing_value_share']]\n")
        pd_ = PD_LINES + part

        def oracle(t, cols=cols, grain=grain):
            acc: dict[Any, list] = defaultdict(lambda: [0, 0, 0.0, 0.0])
            for ln in prep(t):
                a = acc[ln[grain] if grain else None]
                miss = ln["customer_id"] is None
                a[0] += 1
                a[1] += miss
                if ln["cls"] in ("sale", "return"):
                    a[2] += ln["value"]
                    if miss:
                        a[3] += ln["value"]
            rows = [([k] if grain else []) + [n, m, ratio(m, n), v, vm, ratio(vm, v)]
                    for k, (n, m, v, vm) in sorted(acc.items(), key=lambda kv: kv[0] or "")]
            return frame(cols, rows)

        c = _cols(cols)
        by = f" by {grain}" if grain else ""
        texts = {
            "formal": f"Measure missing customer ids{by}: total lines, lines with NULL customer_id and their share of "
                      f"lines, net product sales (sale plus return lines) and the part of it on lines with NULL "
                      f"customer_id, and that value share (NULL when a denominator is 0). Return columns: {c}.",
            "conversational": f"How much of our data has no customer attached{by}? Give me line counts and net sales, "
                              f"total and for the unknown-customer lines, plus both shares. Columns: {c}.",
            "abbreviated": f"NULL customer_id coverage{by}: lines, missing, share, net product sales, missing net, share "
                           f"-> {c}",
            "business_terminology": f"Customer-attribution data-quality KPI{by}: unattributed line volume and "
                                    f"unattributed net merchandise revenue against totals, with ratios. Columns: {c}.",
            "ambiguous": f"How big is the missing-customer problem{by}? Columns: {c}.",
            "compound": f"Count all lines{by.replace(' by', ' per')} and those with NULL customer_id, total net product "
                        f"sales for all and for NULL-customer lines, then divide missing by total for both (NULL when "
                        f"the total is 0). Return {c}.",
        }
        f.add(template="missing_customer_share", task_type="null_coverage_profile", category="validation",
              difficulty="basic", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": gcols, "measures": mcols},
              rule_ids=R_NET + ["UCI-012"] + (["UCI-017"] if grain == "month" else [])
              + (["UCI-018"] if grain == "country" else []), params={"grain": grain})


def _t_zero_price(f: UciFactory) -> None:
    for variant in ("month", "overall"):
        if variant == "month":
            cols = ["month", "zero_price_lines", "units", "product_codes"]
            sql = (SQL_LINES + "\nSELECT month, COUNT(*) AS zero_price_lines, SUM(quantity) AS units,\n"
                   "       COUNT(DISTINCT stock_code) AS product_codes\nFROM lines\nWHERE line_type = 'zero_price'\nGROUP BY month")
            pd_ = (PD_LINES + "z = tx[tx['line_type'] == 'zero_price']\n"
                   "result = z.groupby('month', as_index=False).agg(zero_price_lines=('line_id', 'count'), units=('quantity', 'sum'),\n"
                   "                                               product_codes=('stock_code', 'nunique'))\n")
        else:
            cols = ["zero_price_lines", "units", "product_codes", "lines_with_customer", "lines_missing_description"]
            sql = (SQL_LINES + "\nSELECT COUNT(*) AS zero_price_lines, COALESCE(SUM(quantity), 0) AS units,\n"
                   "       COUNT(DISTINCT stock_code) AS product_codes, COUNT(customer_id) AS lines_with_customer,\n"
                   "       SUM(CASE WHEN description IS NULL THEN 1 ELSE 0 END) AS lines_missing_description\n"
                   "FROM lines\nWHERE line_type = 'zero_price'")
            pd_ = (PD_LINES + "z = tx[tx['line_type'] == 'zero_price']\n"
                   "result = pd.DataFrame({'zero_price_lines': [len(z)], 'units': [int(z['quantity'].sum())],\n"
                   "                       'product_codes': [z['stock_code'].nunique()],\n"
                   "                       'lines_with_customer': [int(z['customer_id'].notna().sum())],\n"
                   "                       'lines_missing_description': [int(z['description'].isna().sum())]})\n")
            # SUM over no rows is NULL in SQL; an empty fixture would differ, but every fixture has zero-price lines

        def oracle(t, cols=cols, variant=variant):
            z = [ln for ln in prep(t) if ln["cls"] == "zero_price"]
            if variant == "overall":
                return frame(cols, [[len(z), sum(ln["quantity"] for ln in z), len({ln["stock_code"] for ln in z}),
                                     sum(ln["customer_id"] is not None for ln in z),
                                     sum(ln["description"] is None for ln in z)]])
            acc: dict[str, list] = defaultdict(lambda: [0, 0, set()])
            for ln in z:
                a = acc[ln["month"]]
                a[0] += 1
                a[1] += ln["quantity"]
                a[2].add(ln["stock_code"])
            return frame(cols, [[k, a[0], a[1], len(a[2])] for k, a in sorted(acc.items())])

        c = _cols(cols)
        what = ("by month the number of such lines, their units and the number of distinct stock codes"
                if variant == "month" else
                "the number of such lines, their units, distinct stock codes, lines with a customer_id and lines with a "
                "NULL description")
        texts = {
            "formal": f"Zero-price lines are product lines on regular invoices with quantity > 0 and price = 0. Report "
                      f"{what}. Return columns: {c}.",
            "conversational": f"How many free or unpriced product lines do we have? Give me {what}. Columns: {c}.",
            "abbreviated": f"zero-price product lines (qty>0, price=0, regular inv): "
                           f"{'by month: lines, units, codes' if variant == 'month' else 'lines, units, codes, w/ customer, NULL desc'} -> {c}",
            "business_terminology": f"Nil-price merchandise line exception report: {what}. Columns: {c}.",
            "ambiguous": f"Quantify the zero-price lines{' per month' if variant == 'month' else ''}. Columns: {c}.",
            "compound": f"Classify lines, keep class zero_price (product code, regular invoice, positive quantity, zero "
                        f"price), then report {what}. Return {c}.",
        }
        f.add(template="zero_price_lines", task_type="data_quality_exception", category="validation", difficulty="basic",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["month"] if variant == "month" else [], "measures": cols[1:] if variant == "month" else cols,
                        "units": "count"},
              rule_ids=["UCI-004", "UCI-010", "UCI-011"] + (["UCI-017"] if variant == "month" else ["UCI-012"]),
              params={"variant": variant})


def _t_stock_adjustments(f: UciFactory) -> None:
    for variant in ("month", "note"):
        if variant == "month":
            cols = ["month", "adjustment_lines", "units", "lines_missing_description"]
            sql = (SQL_LINES + "\nSELECT month, COUNT(*) AS adjustment_lines, SUM(quantity) AS units,\n"
                   "       SUM(CASE WHEN description IS NULL THEN 1 ELSE 0 END) AS lines_missing_description\n"
                   "FROM lines\nWHERE line_type = 'stock_adjustment'\nGROUP BY month")
            pd_ = (PD_LINES + "a = tx[tx['line_type'] == 'stock_adjustment'].copy()\n"
                   "a['no_desc'] = a['description'].isna().astype(int)\n"
                   "result = a.groupby('month', as_index=False).agg(adjustment_lines=('line_id', 'count'), units=('quantity', 'sum'),\n"
                   "                                               lines_missing_description=('no_desc', 'sum'))\n")
        else:
            cols = ["note", "adjustment_lines", "units"]
            sql = (SQL_LINES + "\nSELECT COALESCE(UPPER(TRIM(description)), '(MISSING)') AS note, COUNT(*) AS adjustment_lines,\n"
                   "       SUM(quantity) AS units\nFROM lines\nWHERE line_type = 'stock_adjustment'\n"
                   "GROUP BY COALESCE(UPPER(TRIM(description)), '(MISSING)')\nHAVING COUNT(*) >= 2")
            pd_ = (PD_LINES + "a = tx[tx['line_type'] == 'stock_adjustment'].copy()\n"
                   "a['note'] = a['description'].str.strip(' ').str.upper().fillna('(MISSING)')\n"
                   "result = a.groupby('note', as_index=False).agg(adjustment_lines=('line_id', 'count'), units=('quantity', 'sum'))\n"
                   "result = result[result['adjustment_lines'] >= 2]\n")

        def oracle(t, cols=cols, variant=variant):
            acc: dict[str, list] = defaultdict(lambda: [0, 0, 0])
            for ln in prep(t):
                if ln["cls"] != "stock_adjustment":
                    continue
                d = ln["description"]
                k = ln["month"] if variant == "month" else ("(MISSING)" if d is None else d.strip(" ").upper())
                a = acc[k]
                a[0] += 1
                a[1] += ln["quantity"]
                a[2] += d is None
            if variant == "month":
                return frame(cols, [[k, *a] for k, a in sorted(acc.items())])
            return frame(cols, [[k, a[0], a[1]] for k, a in sorted(acc.items()) if a[0] >= 2])

        c = _cols(cols)
        what = ("by month the number of stock-adjustment lines, their (negative) units and how many have a NULL "
                "description" if variant == "month" else
                "by note - the description trimmed of surrounding spaces and upper-cased, '(MISSING)' when NULL - the "
                "number of stock-adjustment lines and their (negative) units, keeping notes with at least 2 lines")
        texts = {
            "formal": f"Stock adjustments are product lines on regular (non-'C', non-'A') invoices with negative quantity. "
                      f"Report {what}. Return columns: {c}.",
            "conversational": f"Let's look at stock write-offs (negative quantities that aren't cancellations): {what}. "
                              f"Columns: {c}.",
            "abbreviated": f"stock adjustments (qty<0, regular inv, product): "
                           f"{'by month lines, units, NULL desc' if variant == 'month' else 'by UPPER(TRIM(desc)) note, >=2 lines'} -> {c}",
            "business_terminology": f"Inventory adjustment log analysis (damages, counts, write-offs booked as negative "
                                    f"invoice lines): {what}. Columns: {c}.",
            "ambiguous": f"Summarise the stock adjustments{' per month' if variant == 'month' else ' by reason'}. "
                         f"Columns: {c}.",
            "compound": f"Classify lines and keep class stock_adjustment, then "
                        f"{'group by month counting lines, summing quantity and counting NULL descriptions' if variant == 'month' else 'derive the note (trim, upper-case, (MISSING) for NULL), group by it, count lines and sum quantity, and keep notes with 2+ lines'}. "
                        f"Return {c}.",
        }
        f.add(template="stock_adjustment_lines", task_type="data_quality_exception", category="validation",
              difficulty="basic", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [cols[0]], "measures": cols[1:], "units": "count/units"},
              rule_ids=["UCI-003", "UCI-004", "UCI-010", "UCI-011"] + (["UCI-017"] if variant == "month" else []),
              params={"variant": variant},
              context={"definitions": {"stock adjustment note": (
                  "the description trimmed of surrounding spaces and upper-cased, '(MISSING)' when the description "
                  "is NULL; notes are reported only when they have at least 2 stock-adjustment lines")}}
              if variant == "note" else None)


PD_KEY = "['invoice', 'stock_code', 'description', 'quantity', 'invoice_date', 'price', 'customer_id', 'country']"
SQL_KEY = "invoice, stock_code, description, quantity, invoice_date, price, customer_id, country"


def _t_duplicates(f: UciFactory) -> None:
    for variant in ("overall", "month", "sale_only"):
        gcols = ["month"] if variant == "month" else []
        cols = gcols + ["duplicate_groups", "extra_copies", "extra_copy_value"]
        if variant == "sale_only":
            src = SQL_LINES + ",\n"
            frm = "lines\n  WHERE line_type = 'sale'"
            tables = ("transactions", "stock_code_types")
        else:
            src, frm, tables = "WITH ", "transactions", ("transactions",)
        gsel = "strftime('%Y-%m', invoice_date) AS month, " if variant == "month" else ""
        sql = (src + f"g AS (\n  SELECT {SQL_KEY}, COUNT(*) AS n\n  FROM {frm}\n  GROUP BY {SQL_KEY}\n  HAVING COUNT(*) > 1\n)\n"
               f"SELECT {gsel}COUNT(*) AS duplicate_groups, COALESCE(SUM(n - 1), 0) AS extra_copies,\n"
               "       COALESCE(SUM((n - 1) * quantity * price), 0) AS extra_copy_value\nFROM g"
               + ("\nGROUP BY strftime('%Y-%m', invoice_date)" if variant == "month" else ""))
        if variant == "sale_only":
            pd_ = PD_LINES + "base = tx[tx['line_type'] == 'sale']\n"
        else:
            pd_ = "base = transactions\n"
        pd_ += (f"key = {PD_KEY}\n"
                "g = base.groupby(key, dropna=False).size().reset_index(name='n')\n"
                "g = g[g['n'] > 1].copy()\n"
                "g['extra'] = g['n'] - 1\n"
                "g['extra_value'] = g['extra'] * g['quantity'] * g['price']\n")
        if variant == "month":
            pd_ += ("g['month'] = g['invoice_date'].dt.strftime('%Y-%m')\n"
                    "result = g.groupby('month', as_index=False).agg(duplicate_groups=('n', 'count'), extra_copies=('extra', 'sum'),\n"
                    "                                               extra_copy_value=('extra_value', 'sum'))\n")
        else:
            pd_ += ("result = pd.DataFrame({'duplicate_groups': [len(g)], 'extra_copies': [int(g['extra'].sum())],\n"
                    "                       'extra_copy_value': [float(g['extra_value'].sum())]})\n")

        def oracle(t, cols=cols, variant=variant):
            rows = prep(t) if variant == "sale_only" else t["transactions"]
            if variant == "sale_only":
                rows = [r for r in rows if r["cls"] == "sale"]
            acc: dict[Any, list] = defaultdict(lambda: [0, 0, 0.0])
            for k, grp in dup_groups(rows).items():
                if len(grp) < 2:
                    continue
                a = acc[month_of(grp[0]["invoice_date"]) if variant == "month" else None]
                a[0] += 1
                a[1] += len(grp) - 1
                a[2] += (len(grp) - 1) * grp[0]["quantity"] * grp[0]["price"]
            if variant == "month":
                return frame(cols, [[k, *v] for k, v in sorted(acc.items())])
            return frame(cols, [acc.get(None, [0, 0, 0.0])])

        c = _cols(cols)
        scope = " among sale lines" if variant == "sale_only" else ""
        by = " by month of invoice_date" if variant == "month" else ""
        texts = {
            "formal": f"Exact duplicate lines are lines equal on all eight published columns (invoice, stock_code, "
                      f"description, quantity, invoice_date, price, customer_id, country), NULL matching NULL, ignoring "
                      f"line_id. Report{by}{scope} the number of duplicate groups (2+ identical lines), the number of "
                      f"extra copies beyond the first and the line value of those extra copies. Return columns: {c}.",
            "conversational": f"How many exact duplicate lines are there{scope}{by}? Treat blanks/NULLs as matching "
                              f"each other and don't trim anything. I want the groups, the surplus copies and what the "
                              f"surplus is worth. Columns: {c}.",
            "abbreviated": f"exact dup lines (8 cols, NULL=NULL, no line_id){scope}{by}: groups, extra copies, extra "
                           f"value -> {c}",
            "business_terminology": f"Duplicate-posting exposure{scope}{by}: identical invoice lines across every source "
                                    f"field (nulls equal), number of duplicate sets, surplus postings and their value. "
                                    f"Columns: {c}.",
            "ambiguous": f"How much duplication is in the data{scope}{by}, under our duplicate definition? Columns: {c}.",
            "compound": f"Group {'sale lines' if variant == 'sale_only' else 'all lines'} by the eight published columns "
                        f"keeping NULL as a value, keep groups with more than one line, then{by.replace(' by', ' per')} "
                        f"count groups, sum (size - 1) and sum (size - 1) x quantity x price. Return {c}.",
        }
        f.add(template="duplicate_lines_report", task_type="duplicate_detection", category="validation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": gcols, "measures": cols[len(gcols):]},
              rule_ids=["UCI-001", "UCI-002", "UCI-013"] + (["UCI-017"] if variant == "month" else [])
              + (["UCI-004", "UCI-006", "UCI-011"] if variant == "sale_only" else []),
              params={"variant": variant}, tables=tables)


def _t_dedup_net(f: UciFactory) -> None:
    for variant in ("month", "country", "overall"):
        sc = SCOPES["non_uk" if variant == "country" else "all"]
        g = {"month": "month", "country": "country", "overall": None}[variant]
        gcols = [g] if g else []
        cols = gcols + ["duplicate_lines_removed", "net_product_sales_raw", "net_product_sales_dedup"]
        gsel = f"{g}, " if g else ""
        sql = (SQL_LINES + ",\nranked AS (\n  SELECT l.*, ROW_NUMBER() OVER (\n"
               f"           PARTITION BY {SQL_KEY}\n           ORDER BY line_id) AS copy_no\n  FROM lines l\n)\n"
               f"SELECT {gsel}SUM(CASE WHEN copy_no > 1 THEN 1 ELSE 0 END) AS duplicate_lines_removed,\n"
               "       SUM(line_value) AS net_product_sales_raw,\n"
               "       SUM(CASE WHEN copy_no = 1 THEN line_value ELSE 0 END) AS net_product_sales_dedup\n"
               f"FROM ranked\nWHERE {SALE_RET}{sc.sql()}" + (f"\nGROUP BY {g}" if g else ""))
        pd_ = (PD_LINES + "tx = tx.sort_values('line_id')\n"
               f"tx['is_copy'] = tx.duplicated(subset={PD_KEY}, keep='first')\n"
               f"s = tx[{PD_SALE_RET}]\n" + sc.pd("s") +
               "s = s.assign(removed=s['is_copy'].astype(int), dedup_value=s['line_value'].where(~s['is_copy'], 0.0))\n")
        if g:
            pd_ += (f"result = s.groupby('{g}', as_index=False).agg(duplicate_lines_removed=('removed', 'sum'),\n"
                    "                                           net_product_sales_raw=('line_value', 'sum'),\n"
                    "                                           net_product_sales_dedup=('dedup_value', 'sum'))\n")
        else:
            pd_ += ("result = pd.DataFrame({'duplicate_lines_removed': [int(s['removed'].sum())],\n"
                    "                       'net_product_sales_raw': [float(s['line_value'].sum())],\n"
                    "                       'net_product_sales_dedup': [float(s['dedup_value'].sum())]})\n")

        def oracle(t, cols=cols, g=g, sc=sc):
            lines = sorted(prep(t), key=lambda r: r["line_id"])
            seen: set[tuple] = set()
            acc: dict[Any, list] = defaultdict(lambda: [0, 0.0, 0.0])
            for ln in lines:
                k = tuple(ln[c] for c in DUP_KEY)
                copy = k in seen
                seen.add(k)
                if ln["cls"] not in ("sale", "return") or not sc.fn(ln["country"]):
                    continue
                a = acc[ln[g] if g else None]
                a[0] += copy
                a[1] += ln["value"]
                if not copy:
                    a[2] += ln["value"]
            if not g:
                return frame(cols, [acc.get(None, [0, 0.0, 0.0])])
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        by = f" by {g}" if g else ""
        texts = {
            "formal": f"De-duplicate the lines first: within each group of exact duplicates (all eight published columns "
                      f"equal, NULL matching NULL) keep only the line with the lowest line_id. Then report{by} for "
                      f"{sc.label} the number of product sale/return lines removed, net product sales before and net "
                      f"product sales after de-duplication. Return columns: {c}.",
            "conversational": f"If we drop exact duplicate lines (keeping the first by line_id), how do {sc.short} net "
                              f"sales{by} change? Show lines removed, net before and net after. Columns: {c}.",
            "abbreviated": f"dedup exact dups (keep min line_id) then net product sales{by}, {sc.short}: removed, raw, "
                           f"dedup -> {c}",
            "business_terminology": f"Net merchandise revenue{by} for {sc.short} restated after eliminating duplicate "
                                    f"postings (first occurrence retained), with the number of eliminated lines and the "
                                    f"pre-restatement figure. Columns: {c}.",
            "ambiguous": f"Clean out the duplicate lines and show {sc.short} net sales{by}, before and after. "
                         f"Columns: {c}.",
            "compound": f"Order lines by line_id, flag every line that repeats an earlier line on all eight published "
                        f"columns, keep product sale and return lines of {sc.short}, then{by.replace(' by', ' per')} "
                        f"count flagged lines, sum all values and sum the unflagged values. Return {c}.",
        }
        f.add(template="dedup_net_sales", task_type="deduplicated_revenue", category="cleaning",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": gcols, "measures": cols[len(gcols):], "revenue_basis": "net_product_sales"},
              rule_ids=R_NET + ["UCI-002", "UCI-013"] + (["UCI-017"] if g == "month" else []) + (["UCI-018"] if g == "country" else []),
              params={"variant": variant})


SQL_STD = """WITH RECURSIVE collapse(raw, s) AS (
  SELECT DISTINCT description, TRIM(description) FROM transactions WHERE description IS NOT NULL
  UNION ALL
  SELECT raw, REPLACE(s, '  ', ' ') FROM collapse WHERE instr(s, '  ') > 0
),
std AS (
  SELECT raw, UPPER(s) AS std_description FROM collapse WHERE instr(s, '  ') = 0
)"""
PD_STD = ("d = d.assign(trimmed=d['description'].str.strip(' '))\n"
          "d['std_description'] = d['trimmed'].str.replace(r' {2,}', ' ', regex=True).str.upper()\n")


def _t_descriptions(f: UciFactory) -> None:
    for variant in ("line_counts", "codes_multi", "by_code_type"):
        if variant == "line_counts":
            cols = ["lines_with_description", "lines_changed_by_trim", "lines_changed_by_standardisation"]
            sql = (SQL_STD + "\nSELECT COUNT(*) AS lines_with_description,\n"
                   "       SUM(CASE WHEN x.description <> TRIM(x.description) THEN 1 ELSE 0 END) AS lines_changed_by_trim,\n"
                   "       SUM(CASE WHEN x.description <> d.std_description THEN 1 ELSE 0 END) AS lines_changed_by_standardisation\n"
                   "FROM transactions x\nJOIN std d ON d.raw = x.description")
            pd_ = ("d = transactions[transactions['description'].notna()]\n" + PD_STD +
                   "result = pd.DataFrame({'lines_with_description': [len(d)],\n"
                   "                       'lines_changed_by_trim': [int((d['description'] != d['trimmed']).sum())],\n"
                   "                       'lines_changed_by_standardisation': [int((d['description'] != d['std_description']).sum())]})\n")
            tables = ("transactions",)
        elif variant == "codes_multi":
            cols = ["product_codes", "codes_multiple_raw_descriptions", "codes_multiple_standard_descriptions"]
            sql = (SQL_STD + ",\nper_code AS (\n  SELECT x.stock_code, COUNT(DISTINCT x.description) AS n_raw,\n"
                   "         COUNT(DISTINCT d.std_description) AS n_std\n  FROM transactions x\n"
                   "  JOIN std d ON d.raw = x.description\n  JOIN stock_code_types t ON t.stock_code = x.stock_code\n"
                   "  WHERE t.is_product = 1\n  GROUP BY x.stock_code\n)\n"
                   "SELECT COUNT(*) AS product_codes, SUM(CASE WHEN n_raw > 1 THEN 1 ELSE 0 END) AS codes_multiple_raw_descriptions,\n"
                   "       SUM(CASE WHEN n_std > 1 THEN 1 ELSE 0 END) AS codes_multiple_standard_descriptions\nFROM per_code")
            pd_ = ("d = transactions.merge(stock_code_types, on='stock_code', how='left')\n"
                   "d = d[d['description'].notna() & d['is_product'].astype(bool)]\n" + PD_STD +
                   "per = d.groupby('stock_code').agg(n_raw=('description', 'nunique'), n_std=('std_description', 'nunique'))\n"
                   "result = pd.DataFrame({'product_codes': [len(per)], 'codes_multiple_raw_descriptions': [int((per['n_raw'] > 1).sum())],\n"
                   "                       'codes_multiple_standard_descriptions': [int((per['n_std'] > 1).sum())]})\n")
            tables = ("transactions", "stock_code_types")
        else:
            cols = ["code_type", "raw_descriptions", "standard_descriptions"]
            sql = (SQL_STD + "\nSELECT t.code_type, COUNT(DISTINCT x.description) AS raw_descriptions,\n"
                   "       COUNT(DISTINCT d.std_description) AS standard_descriptions\nFROM transactions x\n"
                   "JOIN std d ON d.raw = x.description\nJOIN stock_code_types t ON t.stock_code = x.stock_code\n"
                   "GROUP BY t.code_type")
            pd_ = ("d = transactions.merge(stock_code_types, on='stock_code', how='left')\n"
                   "d = d[d['description'].notna()]\n" + PD_STD +
                   "result = d.groupby('code_type', as_index=False).agg(raw_descriptions=('description', 'nunique'),\n"
                   "                                                   standard_descriptions=('std_description', 'nunique'))\n")
            tables = ("transactions", "stock_code_types")

        def oracle(t, cols=cols, variant=variant):
            rows = [r for r in t["transactions"] if r["description"] is not None]
            if variant == "line_counts":
                return frame(cols, [[len(rows), sum(r["description"] != r["description"].strip(" ") for r in rows),
                                     sum(r["description"] != std_description(r["description"]) for r in rows)]])
            if variant == "codes_multi":
                raw: dict[str, set] = defaultdict(set)
                std: dict[str, set] = defaultdict(set)
                for r in rows:
                    if is_product_code(r["stock_code"]):
                        raw[r["stock_code"]].add(r["description"])
                        std[r["stock_code"]].add(std_description(r["description"]))
                return frame(cols, [[len(raw), sum(len(v) > 1 for v in raw.values()),
                                     sum(len(v) > 1 for v in std.values())]])
            raw2: dict[str, set] = defaultdict(set)
            std2: dict[str, set] = defaultdict(set)
            for r in rows:
                ct = classify_stock_code(r["stock_code"])
                raw2[ct].add(r["description"])
                std2[ct].add(std_description(r["description"]))
            return frame(cols, [[k, len(v), len(std2[k])] for k, v in sorted(raw2.items())])

        c = _cols(cols)
        rule = ("the standardised description removes leading/trailing spaces, collapses internal runs of spaces to one "
                "space and upper-cases (NULL descriptions are ignored)")
        what = {"line_counts": "count the lines with a description, the lines changed by trimming alone and the lines "
                               "changed by full standardisation",
                "codes_multi": "for product codes (is_product = 1) count the codes with a description, the codes with "
                               "more than one distinct raw description and the codes with more than one distinct "
                               "standardised description",
                "by_code_type": "per stock_code_types.code_type count the distinct raw descriptions and the distinct "
                                "standardised descriptions"}[variant]
        texts = {
            "formal": f"Standardise item descriptions: {rule}. Then {what}. Return columns: {c}.",
            "conversational": f"Our descriptions are messy (extra blanks, mixed case). If we trim, squash repeated spaces "
                              f"and upper-case them, {what.replace('count', 'how many are there of')}? Columns: {c}.",
            "abbreviated": f"desc std = trim + collapse spaces + upper; {variant.replace('_', ' ')} -> {c}",
            "business_terminology": f"Product master-data hygiene: apply the description standard (trim, single "
                                    f"spacing, upper case) and {what}. Columns: {c}.",
            "ambiguous": f"Clean up the descriptions in the usual way and tell me "
                         f"{ {'line_counts': 'how many lines it touches', 'codes_multi': 'how many products still have conflicting names', 'by_code_type': 'how many distinct names remain per code type'}[variant] }. "
                         f"Columns: {c}.",
            "compound": f"Take non-NULL descriptions, strip surrounding spaces, replace runs of two or more spaces with "
                        f"one, upper-case the result, and then {what}. Return {c}.",
        }
        f.add(template="description_standardisation", task_type="text_standardisation", category="cleaning",
              difficulty="intermediate" if variant != "line_counts" else "basic", texts=texts, oracle=oracle, sql=sql,
              pandas=pd_, contract={"output_grain": ["code_type"] if variant == "by_code_type" else [],
                                    "measures": cols[1:] if variant == "by_code_type" else cols, "units": "count"},
              rule_ids=["UCI-020"] + (["UCI-004", "UCI-027"] if variant != "line_counts" else []),
              params={"variant": variant}, tables=tables)


def _t_invoice_prefix(f: UciFactory) -> None:
    itype = "CASE substr(invoice, 1, 1) WHEN 'C' THEN 'cancellation' WHEN 'A' THEN 'adjustment' ELSE 'regular' END"
    inum = "CAST(CASE WHEN substr(invoice, 1, 1) IN ('C', 'A') THEN substr(invoice, 2) ELSE invoice END AS INTEGER)"
    pd_type = ("p = tx['invoice'].str[:1]\n"
               "tx['invoice_type'] = np.where(p == 'C', 'cancellation', np.where(p == 'A', 'adjustment', 'regular'))\n")
    for variant in ("by_type", "month_type", "sign_check"):
        if variant == "by_type":
            cols = ["invoice_type", "invoices", "lines", "first_invoice_number", "last_invoice_number"]
            sql = (f"SELECT {itype} AS invoice_type, COUNT(DISTINCT invoice) AS invoices, COUNT(*) AS lines,\n"
                   f"       MIN({inum}) AS first_invoice_number, MAX({inum}) AS last_invoice_number\nFROM transactions\n"
                   f"GROUP BY {itype}")
            pd_ = ("tx = transactions.copy()\n" + pd_type +
                   "tx['invoice_number'] = tx['invoice'].str.replace(r'^[CA]', '', regex=True).astype('int64')\n"
                   "result = tx.groupby('invoice_type', as_index=False).agg(invoices=('invoice', 'nunique'), lines=('line_id', 'count'),\n"
                   "                                                       first_invoice_number=('invoice_number', 'min'),\n"
                   "                                                       last_invoice_number=('invoice_number', 'max'))\n")
        elif variant == "month_type":
            cols = ["month", "regular_invoices", "cancellation_invoices", "adjustment_invoices"]
            sql = ("WITH inv AS (\n  SELECT invoice, MIN(invoice_date) AS first_ts\n  FROM transactions\n  GROUP BY invoice\n)\n"
                   "SELECT strftime('%Y-%m', first_ts) AS month,\n"
                   "       SUM(CASE WHEN substr(invoice, 1, 1) NOT IN ('C', 'A') THEN 1 ELSE 0 END) AS regular_invoices,\n"
                   "       SUM(CASE WHEN substr(invoice, 1, 1) = 'C' THEN 1 ELSE 0 END) AS cancellation_invoices,\n"
                   "       SUM(CASE WHEN substr(invoice, 1, 1) = 'A' THEN 1 ELSE 0 END) AS adjustment_invoices\n"
                   "FROM inv\nGROUP BY strftime('%Y-%m', first_ts)")
            pd_ = ("inv = transactions.groupby('invoice', as_index=False)['invoice_date'].min()\n"
                   "inv['month'] = inv['invoice_date'].dt.strftime('%Y-%m')\n"
                   "p = inv['invoice'].str[:1]\n"
                   "inv = inv.assign(regular=(~p.isin(['C', 'A'])).astype(int), cancellation=(p == 'C').astype(int),\n"
                   "                 adjustment=(p == 'A').astype(int))\n"
                   "result = inv.groupby('month', as_index=False).agg(regular_invoices=('regular', 'sum'),\n"
                   "                                                 cancellation_invoices=('cancellation', 'sum'),\n"
                   "                                                 adjustment_invoices=('adjustment', 'sum'))\n")
        else:
            cols = ["invoice_type", "positive_quantity_lines", "negative_quantity_lines"]
            sql = (f"SELECT {itype} AS invoice_type,\n"
                   "       SUM(CASE WHEN quantity > 0 THEN 1 ELSE 0 END) AS positive_quantity_lines,\n"
                   "       SUM(CASE WHEN quantity < 0 THEN 1 ELSE 0 END) AS negative_quantity_lines\n"
                   f"FROM transactions\nGROUP BY {itype}")
            pd_ = ("tx = transactions.copy()\n" + pd_type +
                   "tx = tx.assign(pos=(tx['quantity'] > 0).astype(int), neg=(tx['quantity'] < 0).astype(int))\n"
                   "result = tx.groupby('invoice_type', as_index=False).agg(positive_quantity_lines=('pos', 'sum'),\n"
                   "                                                       negative_quantity_lines=('neg', 'sum'))\n")

        def oracle(t, cols=cols, variant=variant):
            name = {"C": "cancellation", "A": "adjustment", "": "regular"}
            rows = t["transactions"]
            if variant == "month_type":
                first: dict[str, str] = {}
                for r in rows:
                    first[r["invoice"]] = min(first.get(r["invoice"], r["invoice_date"]), r["invoice_date"])
                acc: dict[str, list] = defaultdict(lambda: [0, 0, 0])
                for inv, ts in first.items():
                    acc[month_of(ts)][["", "C", "A"].index(invoice_prefix(inv))] += 1
                return frame(cols, [[k, *v] for k, v in sorted(acc.items())])
            acc2: dict[str, list] = defaultdict(lambda: [set(), 0, None, None, 0, 0])
            for r in rows:
                a = acc2[name[invoice_prefix(r["invoice"])]]
                a[0].add(r["invoice"])
                a[1] += 1
                n = invoice_number(r["invoice"])
                a[2] = n if a[2] is None else min(a[2], n)
                a[3] = n if a[3] is None else max(a[3], n)
                a[4] += r["quantity"] > 0
                a[5] += r["quantity"] < 0
            if variant == "by_type":
                return frame(cols, [[k, len(a[0]), a[1], a[2], a[3]] for k, a in sorted(acc2.items())])
            return frame(cols, [[k, a[4], a[5]] for k, a in sorted(acc2.items())])

        c = _cols(cols)
        rule = ("invoice_type is 'cancellation' when the invoice number starts with 'C', 'adjustment' when it starts "
                "with 'A', otherwise 'regular'")
        what = {"by_type": "per invoice_type the number of distinct invoices, lines, and the lowest and highest invoice "
                           "number (the digits after any prefix, as an integer)",
                "month_type": "per month of each invoice's earliest line, the number of regular, cancellation and "
                              "adjustment invoices",
                "sign_check": "per invoice_type the number of lines with positive and with negative quantity"}[variant]
        texts = {
            "formal": f"Parse the invoice number: {rule}. Report {what}. Return columns: {c}.",
            "conversational": f"Invoice numbers carry a letter prefix (C = cancellation, A = adjustment, none = regular). "
                              f"Can you give me {what}? Columns: {c}.",
            "abbreviated": f"invoice prefix parse (C/A/regular): "
                           f"{ {'by_type': 'invoices, lines, min/max number', 'month_type': 'invoices per type by first-line month', 'sign_check': 'pos/neg qty lines per type'}[variant] } -> {c}",
            "business_terminology": f"Document-type analysis from the invoice numbering scheme (credit notes 'C', "
                                    f"adjustment journals 'A', standard invoices): {what}. Columns: {c}.",
            "ambiguous": f"Break the invoices down by document type"
                         f"{' per month' if variant == 'month_type' else ''}"
                         f"{' and check quantity signs' if variant == 'sign_check' else ''}. Columns: {c}.",
            "compound": f"Read the first character of each invoice to derive the type ({rule})"
                        f"{', strip it to get the integer invoice number' if variant == 'by_type' else ''}, then report "
                        f"{what}. Return {c}.",
        }
        f.add(template="invoice_prefix_parsing", task_type="identifier_parsing", category="loading", difficulty="basic",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [cols[0]], "measures": cols[1:], "units": "count"},
              rule_ids=["UCI-003", "UCI-005", "UCI-024"] + (["UCI-017"] if variant == "month_type" else []),
              params={"variant": variant}, tables=("transactions",))


def _t_code_patterns(f: UciFactory) -> None:
    for variant in ("pattern_classes", "needs_standardising"):
        if variant == "pattern_classes":
            cols = ["pattern_class", "stock_codes", "lines"]
            pc = ("CASE\n    WHEN TRIM(stock_code) GLOB '[0-9][0-9][0-9][0-9][0-9]'\n"
                  "      OR TRIM(stock_code) GLOB '[0-9][0-9][0-9][0-9][0-9][A-Za-z]'\n"
                  "      OR TRIM(stock_code) GLOB '[0-9][0-9][0-9][0-9][0-9][A-Za-z][A-Za-z]' THEN 'standard'\n"
                  "    WHEN (TRIM(stock_code) GLOB 'DCGS[0-9A-Z]*' AND NOT TRIM(stock_code) GLOB 'DCGS*[^0-9A-Z]*')\n"
                  "      OR TRIM(stock_code) GLOB 'SP[0-9][0-9][0-9][0-9]' THEN 'nonstandard_merchandise'\n"
                  "    ELSE 'service' END")
            sql = (f"SELECT {pc} AS pattern_class,\n  COUNT(DISTINCT stock_code) AS stock_codes, COUNT(*) AS lines\n"
                   "FROM transactions\nGROUP BY 1")
            pd_ = ("tx = transactions.copy()\n"
                   "code = tx['stock_code'].str.strip()\n"
                   "std = code.str.fullmatch(r'[0-9]{5}[A-Za-z]{0,2}')\n"
                   "non = code.str.fullmatch(r'(?:DCGS[0-9A-Z]+|SP[0-9]{4})')\n"
                   "tx['pattern_class'] = np.select([std.to_numpy(dtype=bool), non.to_numpy(dtype=bool)],\n"
                   "                                ['standard', 'nonstandard_merchandise'], default='service')\n"
                   "result = tx.groupby('pattern_class', as_index=False).agg(stock_codes=('stock_code', 'nunique'), lines=('line_id', 'count'))\n")
        else:
            cols = ["stock_code", "lines", "standardised_code"]
            sql = ("SELECT stock_code, COUNT(*) AS lines, UPPER(TRIM(stock_code)) AS standardised_code\nFROM transactions\n"
                   "WHERE stock_code <> UPPER(TRIM(stock_code))\nGROUP BY stock_code")
            pd_ = ("tx = transactions.assign(standardised_code=transactions['stock_code'].str.strip(' ').str.upper())\n"
                   "x = tx[tx['stock_code'] != tx['standardised_code']]\n"
                   "result = x.groupby('stock_code', as_index=False).agg(lines=('line_id', 'count'), standardised_code=('standardised_code', 'first'))\n")

        def oracle(t, cols=cols, variant=variant):
            rows = t["transactions"]
            if variant == "pattern_classes":
                acc: dict[str, list] = defaultdict(lambda: [set(), 0])
                for r in rows:
                    a = acc[pattern_class(r["stock_code"])]
                    a[0].add(r["stock_code"])
                    a[1] += 1
                return frame(cols, [[k, len(a[0]), a[1]] for k, a in sorted(acc.items())])
            n: dict[str, int] = defaultdict(int)
            for r in rows:
                if r["stock_code"] != r["stock_code"].strip(" ").upper():
                    n[r["stock_code"]] += 1
            return frame(cols, [[k, v, k.strip(" ").upper()] for k, v in sorted(n.items())])

        c = _cols(cols)
        if variant == "pattern_classes":
            what = ("classify each stock code on its trimmed value as 'standard' (5 digits plus 0-2 letters), "
                    "'nonstandard_merchandise' (DCGS followed by digits/upper-case letters, or SP plus 4 digits) or "
                    "'service' (anything else), and report per class the distinct stock codes and lines")
        else:
            what = ("list the stock codes whose raw value differs from its standardised form (surrounding spaces "
                    "trimmed, upper-cased), with their line counts and the standardised code")
        texts = {
            "formal": f"Validate stock-code formats: {what}. Return columns: {c}.",
            "conversational": f"Can you check our item codes? Please {what}. Columns: {c}.",
            "abbreviated": f"{'stock code pattern classes on TRIM(code): standard/nonstandard_merchandise/service, codes + lines' if variant == 'pattern_classes' else 'codes != UPPER(TRIM(code)): lines + std code'} -> {c}",
            "business_terminology": f"SKU format compliance review: {what}. Columns: {c}.",
            "ambiguous": f"Which stock codes don't follow our code conventions"
                         f"{', by pattern class' if variant == 'pattern_classes' else ''}? Columns: {c}.",
            "compound": f"Trim each stock code, then {what.replace('classify each stock code on its trimmed value', 'test the trimmed value against the patterns')}. "
                        f"Return {c}.",
        }
        f.add(template="stock_code_format_validation", task_type="code_format_validation", category="validation",
              difficulty="intermediate", texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": [cols[0]], "measures": cols[1:], "units": "count"},
              rule_ids=["UCI-004", "UCI-024"], params={"variant": variant}, tables=("transactions",))


def _t_large_orders(f: UciFactory) -> None:
    for thr in (500, 1000, 5000):
        cols = ["month", "large_orders", "large_order_value"]
        sql = (SQL_LINES + SQL_ORDERS + "\nSELECT strftime('%Y-%m', order_ts) AS month, COUNT(*) AS large_orders,\n"
               f"       SUM(order_value) AS large_order_value\nFROM orders\nWHERE ROUND(order_value, 2) >= {thr}\n"
               "GROUP BY strftime('%Y-%m', order_ts)")
        pd_ = (PD_LINES + PD_ORDERS + f"big = orders[orders['order_value'].round(2) >= {thr}].copy()\n"
               "big['month'] = big['order_ts'].dt.strftime('%Y-%m')\n"
               "result = big.groupby('month', as_index=False).agg(large_orders=('invoice', 'count'), large_order_value=('order_value', 'sum'))\n")

        def oracle(t, cols=cols, thr=thr):
            acc: dict[str, list] = defaultdict(lambda: [0, 0.0])
            for o in orders_of(prep(t)).values():
                if r2(o["value"]) >= thr:
                    a = acc[month_of(o["order_ts"])]
                    a[0] += 1
                    a[1] += o["value"]
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        texts = {
            "formal": f"Identify orders (invoices with at least one sale line) whose order value - the sum of their sale "
                      f"lines' quantity x price, compared after rounding to 2 dp - is at least {thr:,} GBP, and report "
                      f"per order month (month of the "
                      f"invoice's earliest line) their number and total value. Return columns: {c}.",
            "conversational": f"How many big orders ({thr:,} GBP or more of merchandise) did we get each month, and what "
                              f"were they worth? Columns: {c}.",
            "abbreviated": f"orders with order value >= {thr} GBP by order month: count + value -> {c}",
            "business_terminology": f"Large-ticket order monitoring: merchandise orders at or above {thr:,} GBP by month, "
                                    f"volume and value (postage excluded from order value). Columns: {c}.",
            "ambiguous": f"Show the large orders (threshold {thr:,} GBP) by month. Columns: {c}.",
            "compound": f"Build orders from sale lines (value = sum of quantity x price, dated by the invoice's earliest "
                        f"line), keep those whose value rounded to 2 dp is {thr:,} GBP or more, then count and total "
                        f"them per YYYY-MM. Return {c}.",
        }
        f.add(template="large_orders_by_month", task_type="threshold_filter", category="filtering", difficulty="basic",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["month"], "measures": cols[1:]}, rule_ids=R_ORD,
              params={"threshold": thr}, edge=thr <= 1000)


def _t_price_bands(f: UciFactory) -> None:
    bands = [(None, 1, "under 1"), (1, 5, "1 to 4.99"), (5, 20, "5 to 19.99"), (20, None, "20 and over")]
    for sk in ("all", "non_uk"):
        sc = SCOPES[sk]
        cols = ["price_band", "sale_lines", "units", "sales_value"]
        case = ("CASE WHEN price < 1 THEN 'under 1' WHEN price < 5 THEN '1 to 4.99' WHEN price < 20 THEN '5 to 19.99' "
                "ELSE '20 and over' END")
        sql = (SQL_LINES + f"\nSELECT {case} AS price_band,\n       COUNT(*) AS sale_lines, SUM(quantity) AS units, "
               f"SUM(line_value) AS sales_value\nFROM lines\nWHERE line_type = 'sale'{sc.sql()}\nGROUP BY 1")
        pd_ = (PD_LINES + "s = tx[tx['line_type'] == 'sale'].copy()\n" + sc.pd("s") +
               "p = s['price']\n"
               "s['price_band'] = np.select([(p < 1).to_numpy(), (p < 5).to_numpy(), (p < 20).to_numpy()],\n"
               "                            ['under 1', '1 to 4.99', '5 to 19.99'], default='20 and over')\n"
               "result = s.groupby('price_band', as_index=False).agg(sale_lines=('line_id', 'count'), units=('quantity', 'sum'),\n"
               "                                                    sales_value=('line_value', 'sum'))\n")

        def oracle(t, cols=cols, sc=sc):
            acc: dict[str, list] = defaultdict(lambda: [0, 0, 0.0])
            for ln in _lines_in(t, sc, ("sale",)):
                p = ln["price"]
                lab = next(lab for lo, hi, lab in bands if (lo is None or p >= lo) and (hi is None or p < hi))
                a = acc[lab]
                a[0] += 1
                a[1] += ln["quantity"]
                a[2] += ln["value"]
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        c = _cols(cols)
        bl = "'under 1' (< 1 GBP), '1 to 4.99', '5 to 19.99' and '20 and over'"
        texts = {
            "formal": f"Band the sale lines of {sc.label} by unit price into {bl} and report per band the number of sale "
                      f"lines, units and sales value (quantity x price). Unit prices are not summed. Return columns: {c}.",
            "conversational": f"How do our {sc.short} sales split across price points? Use bands {bl}, and give lines, "
                              f"units and value per band. Columns: {c}.",
            "abbreviated": f"sale lines by unit-price band (<1, 1-4.99, 5-19.99, 20+), {sc.short}: lines, units, value "
                           f"-> {c}",
            "business_terminology": f"Price-point mix of merchandise sales for {sc.short} (bands {bl}): line volume, units "
                                    f"and revenue. Columns: {c}.",
            "ambiguous": f"Show the {sc.short} sales mix by price band. Columns: {c}.",
            "compound": f"Keep sale lines of {sc.short}, assign each a band from its unit price ({bl}), then count lines, "
                        f"sum quantity and sum quantity x price per band. Return {c}.",
        }
        f.add(template="price_band_mix", task_type="price_banding", category="aggregation", difficulty="basic",
              texts=texts, oracle=oracle, sql=sql, pandas=pd_,
              contract={"output_grain": ["price_band"], "measures": cols[1:]},
              rule_ids=["UCI-001", "UCI-004", "UCI-006", "UCI-011"] + (["UCI-018"] if sk != "all" else []),
              params={"scope": sk}, edge=False,
              context={"definitions": {"price bands": (
                  f"sale lines are banded by unit price (GBP) into {bl}; each band includes its lower bound")}})


TEMPLATES = (_t_net_sales_by_month, _t_net_sales_by_country, _t_top_products, _t_line_class_summary, _t_non_product,
             _t_daily_window, _t_return_rate, _t_cancellations, _t_top_returned, _t_offset_pairs, _t_unmatched_returns,
             _t_customers_by_month, _t_repeat_rate, _t_top_customers, _t_cohort, _t_order_frequency, _t_aov,
             _t_multi_country, _t_mom_growth, _t_weekly, _t_date_parts, _t_pivot, _t_bridge_reconciliation,
             _t_multi_timestamp, _t_country_share, _t_missing_customer, _t_zero_price, _t_stock_adjustments,
             _t_duplicates, _t_dedup_net, _t_descriptions, _t_invoice_prefix, _t_code_patterns, _t_large_orders,
             _t_price_bands)


def build_specs(fixtures: dict[str, Fixture], rng: random.Random):
    for k in RULES.values():
        k["applies_to"] = []
    f = UciFactory(rng, BASE_CONTEXT, RULES, SOURCE, REAL, FX_EDGE)
    for builder in TEMPLATES:
        builder(f)
    for s in f.specs:
        s.source = dict(SOURCE)
        missing = [x for x in s.fixtures if x not in fixtures]
        if missing:
            raise ValueError(f"{s.family_id}: unknown fixtures {missing}")
    return f.specs
