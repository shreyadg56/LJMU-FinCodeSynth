"""``retail_pos`` – multi-country store retail (point-of-sale) database.

Typed schema: stores (region, country, local currency, open date), products (category, standard
unit cost in GBP), loyalty customers (signup date), a retail fiscal calendar (fiscal year starts
1 February and is labelled by the calendar year in which it ends: FY2024 = 2023-02-01..2024-01-31),
transaction headers (completed / cancelled, nullable customer for walk-ins, currency = store
currency), transaction lines (sale / return, quantity, tax-exclusive unit price, discount, tax,
link from a return line to the original sale), daily FX rates to GBP and a raw end-of-day takings
feed used by the cleaning / loading templates.

Data window 2022-01-01..2025-12-31 with Christmas/January seasonality, weekday effects, price
inflation, stores opening mid-window and chronology guarantees (no sale before a customer's signup
or before the store opened; returns after their original sale).
"""
from __future__ import annotations

import datetime as dt
import random
from collections import defaultdict
from typing import Any

from ...tasks.fixtures import Column, Fixture, Table
from ._retail_acc_common import (
    FX_RULES, FxBook, SpecFactory, add_days, clean_code, col_amount, col_attr, col_code, col_date, col_id,
    col_int, col_rate, days_between, fiscal_period, fiscal_quarter, fiscal_quarter_bounds, fiscal_year,
    fiscal_year_bounds, frame, is_month_end, iso, parse_date, r2, ret_line_components, ret_line_net,
    valid_amount_text, valid_iso_date_text,
)

DB_ID = "retail_pos"
DOMAIN = "retail"
DBCODE = "RPOS"
FY_START = 2
REPORTING = "GBP"
DATA_START, DATA_END = "2022-01-01", "2025-12-31"

FX_ALL = ["clean_a", "clean_b", "edge"]

# ===================================================================================== rules
RULES: dict[str, dict[str, Any]] = {
    "RET-001": {"term": "gross sales", "definition": "Sum of quantity x unit_price over sale lines (line_type='sale') "
                "of completed transactions. unit_price is tax-exclusive and in the transaction currency.",
                "applies_to": [], "source": "retail revenue policy (synthetic)"},
    "RET-002": {"term": "discounts", "definition": "Sum of discount_amount over sale lines of completed transactions "
                "(discounts are stored as positive amounts).", "applies_to": [], "source": "retail revenue policy"},
    "RET-003": {"term": "returns", "definition": "Sum of quantity x unit_price - discount_amount over return lines "
                "(line_type='return') of completed transactions: the refund value net of the discount originally "
                "given. Returns are dated on the return transaction's date, not the original sale date.",
                "applies_to": [], "source": "retail revenue policy"},
    "RET-004": {"term": "net sales", "definition": "Gross sales - discounts - returns (RET-001..003). Equivalent "
                "line-level form: sign x (quantity x unit_price - discount_amount) with sign +1 for sale lines and -1 "
                "for return lines.", "applies_to": [], "source": "retail revenue policy"},
    "RET-005": {"term": "tax exclusion", "definition": "tax_amount (VAT / sales tax collected for the authority) is "
                "never part of gross sales, net sales or revenue.", "applies_to": [], "source": "IFRS 15 para 47"},
    "RET-006": {"term": "cancelled transactions", "definition": "Transactions with txn_status='cancelled' (voided at "
                "the till) are excluded from every sales, unit, basket and customer measure.",
                "applies_to": [], "source": "retail revenue policy"},
    "RET-007": {"term": "single-currency aggregation", "definition": "Amounts in different store currencies are never "
                "summed together. Aggregate either within one currency scope (stores of one currency) or after "
                "converting every transaction to GBP (FX rules).", "applies_to": [], "source": "FinCodeSynth v2"},
    "RET-008": {"term": "retail fiscal calendar", "definition": "Fiscal year starts on 1 February and is labelled by "
                "the calendar year in which it ends (FY2024 = 2023-02-01..2024-01-31); Q1 = Feb-Apr, Q2 = May-Jul, "
                "Q3 = Aug-Oct, Q4 = Nov-Jan; fiscal_calendar maps every date to fiscal_year/quarter/period.",
                "applies_to": [], "source": "retail 4-quarter calendar (synthetic)"},
    "RET-009": {"term": "basket and AOV", "definition": "A basket is a completed transaction with at least one sale "
                "line. Basket value = sum of its sale lines' quantity x unit_price - discount_amount (return lines are "
                "not basket value). AOV = total basket value / number of baskets; units per basket = sale units / "
                "baskets. Averages are recomputed from sums, never averaged or summed across groups.",
                "applies_to": [], "source": "retail KPI glossary (synthetic)"},
    "RET-010": {"term": "net units", "definition": "Units sold (quantity on sale lines) minus units returned "
                "(quantity on return lines) of completed transactions. Units are additive across currencies.",
                "applies_to": [], "source": "retail KPI glossary"},
    "RET-011": {"term": "returns rate", "definition": "Units basis: units returned / units sold in the same period "
                "(each dated by its own transaction). Value basis: returns (RET-003) / gross sales (RET-001) within one "
                "currency scope. Expressed as a ratio; NULL when the denominator is 0.",
                "applies_to": [], "source": "retail KPI glossary"},
    "RET-012": {"term": "gross margin %", "definition": "Net-revenue basis: margin % = 100 x (net revenue - COGS) / net "
                "revenue, with COGS = sign x quantity x products.unit_cost (standard cost in GBP; returned units "
                "reverse their cost). Revenue and COGS are both in GBP; transactions without a usable FX rate are "
                "excluded from both. NULL when net revenue is 0.", "applies_to": [], "source": "retail margin policy"},
    "RET-013": {"term": "year-over-year growth", "definition": "growth % = 100 x (current - prior) / prior, comparing "
                "the same fiscal period one fiscal year earlier; prior is 0 when there were no sales and growth is "
                "then NULL (never infinite or 0).", "applies_to": [], "source": "retail KPI glossary"},
    "RET-014": {"term": "first purchase and repeat", "definition": "A customer's first purchase date is the earliest "
                "date of any completed basket carrying their customer_id (whole history). A repeat customer within N "
                "days has another completed basket dated 1..N days after that first purchase date.",
                "applies_to": [], "source": "CRM cohort policy (synthetic)"},
    "RET-015": {"term": "walk-in customers", "definition": "customer_id is NULL for anonymous walk-in shoppers; they "
                "count in sales measures, are labelled 'walk-in' where a customer attribute is reported, and are "
                "excluded from customer-level analytics (cohorts).", "applies_to": [], "source": "CRM policy"},
    "RET-016": {"term": "top-N ranking", "definition": "Rank by the measure descending and break ties by the "
                "identifier ascending; return exactly N rows (fewer only when fewer exist), in rank order.",
                "applies_to": [], "source": "FinCodeSynth v2"},
    "RET-017": {"term": "feed code standardisation", "definition": "In pos_feed_raw, codes are standardised by "
                "trimming surrounding whitespace and upper-casing (never lower-casing). A standardised currency code "
                "is valid only if it is GBP, EUR or USD; a standardised store code must match stores.store_id.",
                "applies_to": [], "source": "data quality policy (synthetic)"},
    "RET-018": {"term": "feed value validation", "definition": "After trimming, business_date must be YYYY-MM-DD and a "
                "real calendar date (2023-02-29 is invalid); takings_amount must be digits with an optional '.' and "
                "1-2 decimals (no sign, symbols or thousands separators). Null values are 'missing'. Rows are "
                "classified by the first failing check in the order date, then amount.",
                "applies_to": [], "source": "data quality policy (synthetic)"},
    "RET-019": {"term": "inclusive date windows", "definition": "Date windows include both end dates; month-end "
                "means the last calendar day of the month (28/29/30/31, 2024-02-29 in the leap year).",
                "applies_to": [], "source": "FinCodeSynth v2"},
    **FX_RULES,
}

BASE_CONTEXT = {
    "reporting_currency": REPORTING,
    "fiscal_year_start_month": FY_START,
    "fiscal_year_label": "calendar year in which the fiscal year ends (FY2024 = 2023-02-01 to 2024-01-31); "
                         "quarters Q1 Feb-Apr, Q2 May-Jul, Q3 Aug-Oct, Q4 Nov-Jan",
    "revenue_basis": "net sales = sale-line quantity*unit_price - sale-line discount_amount - return-line "
                     "(quantity*unit_price - discount_amount); completed transactions only; tax_amount excluded",
    "fx_policy": "fx_rates.rate_to_gbp = GBP per 1 unit of currency; use the row dated on the transaction date; GBP "
                 "converts at 1; a missing rate excludes the transaction (reported, never zero-filled)",
    "walk_in_policy": "customer_id NULL = anonymous walk-in shopper",
    "data_window": f"{DATA_START} to {DATA_END}",
}

# =============================================================================== reference data
REGIONS = {"North": ("GB", "GBP"), "Midlands": ("GB", "GBP"), "South": ("GB", "GBP"),
           "Ireland": ("IE", "EUR"), "Benelux": ("NL", "EUR"), "US East": ("US", "USD")}
CITIES = {"North": ["Leeds", "York", "Newcastle", "Durham", "Harrogate"],
          "Midlands": ["Leicester", "Derby", "Coventry", "Nottingham", "Lincoln"],
          "South": ["Brighton", "Reading", "Southampton", "Guildford", "Exeter"],
          "Ireland": ["Dublin", "Cork", "Galway", "Limerick"],
          "Benelux": ["Utrecht", "Antwerp", "Rotterdam", "Ghent", "Eindhoven"],
          "US East": ["Boston", "Hartford", "Albany", "Providence"]}
BE_CITIES = {"Antwerp", "Ghent"}
CATEGORIES = ("Grocery", "Apparel", "Electronics", "Home", "Beauty")
STEMS = {
    "Grocery": ["Oat Milk 1L", "Sourdough Loaf", "Free-Range Eggs x12", "Basmati Rice 2kg", "Arabica Coffee 500g",
                "Olive Oil 750ml", "Dark Chocolate 100g", "Greek Yoghurt 500g", "Penne Pasta 1kg", "Orange Juice 1L",
                "Granola 750g", "Peanut Butter 340g"],
    "Apparel": ["Merino Jumper", "Slim Chinos", "Rain Jacket", "Cotton T-Shirt", "Denim Jeans", "Wool Scarf",
                "Running Socks x3", "Linen Shirt", "Puffer Gilet", "Leather Belt"],
    "Electronics": ["Wireless Earbuds", "USB-C Charger 65W", "Smart Speaker", "4K HDMI Cable", "Bluetooth Keyboard",
                    "Fitness Tracker", "Power Bank 20000mAh", "Webcam 1080p", "Portable SSD 1TB",
                    "Noise-Cancelling Headphones"],
    "Home": ["Cotton Bath Towel", "Ceramic Mug Set", "Cast Iron Skillet", "Scented Candle", "Duvet Cover Double",
             "Glass Storage Jars", "Desk Lamp", "Kitchen Knife Set", "Throw Blanket", "Bamboo Chopping Board"],
    "Beauty": ["Vitamin C Serum", "SPF50 Sun Cream", "Shampoo 400ml", "Hand Cream 75ml", "Lip Balm", "Face Cleanser",
               "Body Lotion 250ml", "Toothbrush Heads x4", "Beard Oil", "Hair Conditioner 400ml"],
}
BRANDS = ["Northfield", "Harbour", "Kestrel", "Lumen", "Fernhill", "Quayside", "Ashgrove"]
PRICE_RANGE = {"Grocery": (0.9, 8.0), "Apparel": (9.0, 80.0), "Electronics": (12.0, 250.0), "Home": (4.0, 60.0),
               "Beauty": (2.5, 30.0)}
CCY_FACTOR = {"GBP": 1.0, "EUR": 1.17, "USD": 1.27}
TAX = {"GB": 0.20, "IE": 0.23, "NL": 0.21, "BE": 0.21, "US": 0.0625}
TAX_FOOD = {"GB": 0.0, "IE": 0.0, "NL": 0.09, "BE": 0.06, "US": 0.0}
SEASON = {1: 0.9, 2: 0.75, 3: 0.85, 4: 0.9, 5: 0.95, 6: 0.95, 7: 1.0, 8: 1.0, 9: 0.9, 10: 1.0, 11: 1.3, 12: 1.75}
WEEKDAY = [0.85, 0.85, 0.9, 0.95, 1.15, 1.45, 1.1]
PAY_METHODS = ("card", "cash", "mobile_wallet", "gift_card")
RETURN_REASONS = ("faulty", "wrong_size", "changed_mind", "damaged_in_transit", "not_as_described")


# ===================================================================================== schema
def _tables() -> dict[str, Table]:
    stores = Table("stores", [
        col_id("store_id", "Store identifier, e.g. ST03", pk=True),
        col_attr("store_name", "Trading name of the store"),
        col_attr("region", "Trading region", tuple(REGIONS)),
        col_attr("country", "ISO 3166-1 alpha-2 country code", ("GB", "IE", "NL", "BE", "US")),
        col_code("currency_code", "ISO 4217 local (store) currency; every transaction of the store is in it"),
        col_attr("store_format", "Store format", ("superstore", "high_street", "outlet")),
        col_date("open_date", "Date the store started trading (no transactions before it)"),
    ], description="One row per store. Store currency drives the currency of its transactions.")
    products = Table("products", [
        col_id("product_id", "Product identifier", pk=True),
        col_attr("product_name", "Product description"),
        col_attr("category", "Merchandise category", CATEGORIES),
        col_rate("unit_cost", "Standard unit cost in GBP (reporting currency) used for COGS; non-additive", "GBP/unit"),
    ], description="Product master.")
    customers = Table("customers", [
        col_id("customer_id", "Loyalty customer identifier", pk=True),
        col_date("signup_date", "Loyalty scheme signup date (no purchase is attributed before it)"),
        col_id("home_store_id", "Store where the customer signed up", fk="stores.store_id"),
        col_attr("loyalty_tier", "Loyalty tier", ("bronze", "silver", "gold")),
        col_attr("email_opt_in", "Marketing e-mail consent", type_="boolean"),
    ], description="Loyalty customers. Walk-in shoppers have no row (customer_id NULL on transactions).")
    cal = Table("fiscal_calendar", [
        col_date("cal_date", "Calendar date (one row per day)"),
        col_int("fiscal_year", "Fiscal year label (calendar year in which the Feb-Jan fiscal year ends)",
                additivity="attribute"),
        col_int("fiscal_quarter", "Fiscal quarter 1-4 (Q1 = Feb-Apr)", additivity="attribute"),
        col_int("fiscal_period", "Fiscal period 1-12 (P01 = February)", additivity="attribute"),
        col_attr("is_weekend", "Saturday or Sunday", type_="boolean"),
    ], description="Retail fiscal calendar: fiscal year starts 1 February.", primary_key=("cal_date",))
    headers = Table("sales_headers", [
        col_id("txn_id", "Transaction identifier", pk=True),
        col_id("store_id", "Store of the transaction", fk="stores.store_id"),
        col_id("customer_id", "Loyalty customer; NULL for walk-in shoppers", fk="customers.customer_id", nullable=True),
        col_date("txn_date", "Business date of the transaction (returns are dated on their own transaction)"),
        col_attr("txn_status", "completed or cancelled (voided; excluded from all sales measures)",
                 ("completed", "cancelled")),
        col_code("currency_code", "ISO 4217 transaction currency (= store currency)"),
        col_attr("payment_method", "Tender type", PAY_METHODS),
    ], description="One row per till transaction (sale, return or exchange).")
    lines = Table("sales_lines", [
        col_id("txn_id", "Transaction", fk="sales_headers.txn_id"),
        col_int("line_no", "Line number within the transaction", additivity="identifier"),
        col_id("product_id", "Product", fk="products.product_id"),
        col_attr("line_type", "sale or return (returned merchandise; reduces net sales)", ("sale", "return")),
        col_int("quantity", "Units on the line (always positive; the sign comes from line_type)", unit="units"),
        col_amount("unit_price", "Tax-exclusive unit selling price in the transaction currency; non-additive",
                   additivity="non_additive"),
        col_amount("discount_amount", "Discount on the line in the transaction currency (>= 0)"),
        col_amount("tax_amount", "VAT / sales tax on the line in the transaction currency (not revenue)"),
        col_id("original_txn_id", "For return lines: the original sale transaction; NULL for sale lines",
               fk="sales_headers.txn_id", nullable=True),
        col_attr("return_reason", "Reason code for return lines; NULL for sale lines", RETURN_REASONS, nullable=True),
    ], description="Transaction lines. Line value = quantity * unit_price - discount_amount (tax excluded).",
        primary_key=("txn_id", "line_no"))
    fx = Table("fx_rates", [
        col_code("currency_code", "Foreign currency (EUR, USD); GBP has no rows (converts at 1)"),
        col_date("rate_date", "Rate date; every calendar day is published, weekends repeat Friday's fixing; "
                              "occasional feed outages leave a date missing"),
        col_rate("rate_to_gbp", "GBP per 1 unit of currency_code (multiply local amounts by it)", "GBP per unit"),
    ], description="Daily FX rates to the reporting currency GBP.", primary_key=("currency_code", "rate_date"))
    feed = Table("pos_feed_raw", [
        col_int("feed_row_id", "Row number in the uploaded file", additivity="identifier", pk=True),
        Column("store_code", "text", "Store code as typed by the store (should equal stores.store_id; may carry "
                                     "whitespace / lower case)", nullable=True, additivity="attribute"),
        Column("business_date", "text", "Business date as text (expected YYYY-MM-DD)", nullable=True,
               additivity="attribute"),
        Column("takings_amount", "text", "Declared end-of-day takings as text in the store currency (expected "
                                         "digits with up to 2 decimals)", nullable=True, additivity="attribute"),
        Column("currency_code", "text", "Currency code as typed (expected ISO 4217 upper case)", nullable=True,
               additivity="attribute"),
        Column("submitted_by", "text", "User who uploaded the row", nullable=True, additivity="attribute"),
    ], description="Raw end-of-day takings declarations uploaded by stores; all columns are untyped text and "
                   "must be standardised/validated before use.")
    return {t.name: t for t in (stores, products, customers, cal, headers, lines, fx, feed)}


# ============================================================================== data generation
def _calendar_rows() -> list[dict[str, Any]]:
    out = []
    d, end = parse_date(DATA_START), parse_date(DATA_END)
    while d <= end:
        out.append({"cal_date": iso(d), "fiscal_year": fiscal_year(d, FY_START), "fiscal_quarter":
                    fiscal_quarter(d, FY_START), "fiscal_period": fiscal_period(d, FY_START),
                    "is_weekend": d.weekday() >= 5})
        d += dt.timedelta(days=1)
    return out


def _stores(rng: random.Random, spec: list[tuple[str, str, str]]) -> list[dict[str, Any]]:
    """spec: (region, store_format, open_date)."""
    used: set[str] = set()
    rows = []
    for i, (region, fmt, opened) in enumerate(spec, start=1):
        city = next(c for c in rng.sample(CITIES[region], len(CITIES[region])) if c not in used)
        used.add(city)
        country, ccy = REGIONS[region]
        if region == "Benelux" and city in BE_CITIES:
            country = "BE"
        rows.append({"store_id": f"ST{i:02d}", "store_name": f"{city} {fmt.replace('_', ' ').title()}",
                     "region": region, "country": country, "currency_code": ccy, "store_format": fmt,
                     "open_date": opened})
    return rows


def _products(rng: random.Random, n: int, weights: dict[str, float]) -> list[dict[str, Any]]:
    rows, seen = [], set()
    cats = list(CATEGORIES)
    for i in range(1, n + 1):
        cat = cats[(i - 1) % len(cats)] if i <= len(cats) else rng.choices(cats, [weights[c] for c in cats])[0]
        while True:
            name = f"{rng.choice(BRANDS)} {rng.choice(STEMS[cat])}"
            if name not in seen:
                seen.add(name)
                break
        lo, hi = PRICE_RANGE[cat]
        price = r2(rng.uniform(lo, hi))
        rows.append({"product_id": f"P{i:04d}", "product_name": name, "category": cat,
                     "unit_cost": r2(price * rng.uniform(0.42, 0.78)), "_price": price})
    return rows


def _local_price(base_gbp: float, ccy: str, d: str) -> float:
    years = days_between("2022-01-01", d) / 365.25
    return r2(base_gbp * CCY_FACTOR[ccy] * (1 + 0.035 * years))


def _tax(country: str, category: str, net: float) -> float:
    rate = TAX_FOOD[country] if category == "Grocery" else TAX[country]
    return r2(max(net, 0.0) * rate)


def _fx_rows(rng: random.Random, start: str, end: str, gaps: dict[str, set[str]],
             first: dict[str, str] | None = None) -> list[dict[str, Any]]:
    out = []
    levels = {"EUR": 0.86, "USD": 0.79}
    for ccy in ("EUR", "USD"):
        lvl = levels[ccy]
        d, e = parse_date((first or {}).get(ccy, start)), parse_date(end)
        friday = lvl
        while d <= e:
            if d.weekday() < 5:
                lvl = min(max(lvl * (1 + rng.gauss(0, 0.0035)), levels[ccy] * 0.9), levels[ccy] * 1.1)
                friday = lvl
                rate = lvl
            else:
                rate = friday
            ds = iso(d)
            if ds not in gaps.get(ccy, set()):
                out.append({"currency_code": ccy, "rate_date": ds, "rate_to_gbp": round(rate, 6)})
            d += dt.timedelta(days=1)
    return out


class _Gen:
    """Seeded transaction generator (used for the clean fixtures and the edge/quality base)."""

    def __init__(self, rng: random.Random, stores, products, n_customers: int, base_rate: float,
                 season_amp: float, return_rate: float, cancel_rate: float, member_share: float,
                 cat_weights: dict[str, float]):
        self.rng = rng
        self.stores = stores
        self.products = products
        self.base_rate = base_rate
        self.season_amp = season_amp
        self.return_rate = return_rate
        self.cancel_rate = cancel_rate
        self.member_share = member_share
        self.by_cat = defaultdict(list)
        for p in products:
            self.by_cat[p["category"]].append(p)
        self.cat_weights = cat_weights
        self.customers = self._customers(n_customers)

    def _customers(self, n: int) -> list[dict[str, Any]]:
        rows = []
        for i in range(1, n + 1):
            signup = add_days("2020-01-01", self.rng.randint(0, days_between("2020-01-01", "2025-10-31")))
            home = self.rng.choice([s for s in self.stores if s["open_date"] <= signup] or self.stores)
            rows.append({"customer_id": f"C{i:05d}", "signup_date": signup, "home_store_id": home["store_id"],
                         "loyalty_tier": self.rng.choices(["bronze", "silver", "gold"], [6, 3, 1])[0],
                         "email_opt_in": self.rng.random() < 0.55})
        return rows

    def _pick_customer(self, store_id: str, d: str) -> str | None:
        if self.rng.random() >= self.member_share:
            return None
        eligible = [c for c in self.customers if c["signup_date"] <= d]
        if not eligible:
            return None
        home = [c for c in eligible if c["home_store_id"] == store_id]
        pool = home if home and self.rng.random() < 0.75 else eligible
        return self.rng.choice(pool)["customer_id"]

    def _lines(self, store: dict, d: str) -> list[dict[str, Any]]:
        out = []
        cats = list(CATEGORIES)
        for _ in range(self.rng.choice([1, 1, 2, 2, 2, 3, 3, 4])):
            cat = self.rng.choices(cats, [self.cat_weights[c] for c in cats])[0]
            p = self.rng.choice(self.by_cat[cat]) if self.by_cat[cat] else self.rng.choice(self.products)
            qty = self.rng.randint(1, 6) if p["category"] == "Grocery" else self.rng.choice([1, 1, 1, 2, 2, 3])
            price = _local_price(p["_price"], store["currency_code"], d)
            disc = r2(qty * price * self.rng.uniform(0.05, 0.3)) if self.rng.random() < 0.22 else 0.0
            out.append({"product_id": p["product_id"], "line_type": "sale", "quantity": qty, "unit_price": price,
                        "discount_amount": disc, "tax_amount": _tax(store["country"], p["category"], qty * price - disc),
                        "original_txn_id": None, "return_reason": None})
        return out

    def run(self, start: str, end: str) -> list[dict[str, Any]]:
        """Return transactions as dicts with keys header fields + 'lines' (txn ids assigned later)."""
        txns = []
        d, e = parse_date(start), parse_date(end)
        while d <= e:
            ds = iso(d)
            years = (d - parse_date("2022-01-01")).days / 365.25
            season = 1 + self.season_amp * (SEASON[d.month] - 1)
            for s in self.stores:
                if ds < s["open_date"]:
                    continue
                p = self.base_rate * s["_weight"] * season * WEEKDAY[d.weekday()] * (1 + 0.04 * years)
                n = int(p) + (1 if self.rng.random() < p - int(p) else 0)
                for _ in range(n):
                    status = "cancelled" if self.rng.random() < self.cancel_rate else "completed"
                    txns.append({"store": s, "customer_id": self._pick_customer(s["store_id"], ds), "txn_date": ds,
                                 "txn_status": status, "currency_code": s["currency_code"],
                                 "payment_method": self.rng.choices(PAY_METHODS, [70, 16, 10, 4])[0],
                                 "lines": self._lines(s, ds)})
            d += dt.timedelta(days=1)
        returns = []
        for t in txns:
            if t["txn_status"] != "completed" or self.rng.random() >= self.return_rate:
                continue
            rd = add_days(t["txn_date"], self.rng.randint(1, 42))
            if rd > end:
                continue
            src = self.rng.choice(t["lines"])
            q = self.rng.randint(1, src["quantity"])
            ln = {"product_id": src["product_id"], "line_type": "return", "quantity": q, "unit_price": src["unit_price"],
                  "discount_amount": r2(src["discount_amount"] * q / src["quantity"]),
                  "tax_amount": r2(src["tax_amount"] * q / src["quantity"]), "original_txn_id": t,
                  "return_reason": self.rng.choice(RETURN_REASONS)}
            returns.append({"store": t["store"], "customer_id": t["customer_id"], "txn_date": rd,
                            "txn_status": "cancelled" if self.rng.random() < 0.03 else "completed",
                            "currency_code": t["currency_code"],
                            "payment_method": t["payment_method"] if t["payment_method"] != "cash" else "cash",
                            "lines": [ln]})
        return txns + returns


def _assign_ids(txns: list[dict[str, Any]], prefix: str = "T") -> tuple[list[dict], list[dict]]:
    order = sorted(range(len(txns)), key=lambda i: (txns[i]["txn_date"], txns[i]["store"]["store_id"], i))
    ids = {}
    for n, i in enumerate(order, start=1):
        ids[id(txns[i])] = txns[i].get("txn_id") or f"{prefix}{n:07d}"
    headers, lines = [], []
    for i in order:
        t = txns[i]
        tid = ids[id(t)]
        headers.append({"txn_id": tid, "store_id": t["store"]["store_id"], "customer_id": t["customer_id"],
                        "txn_date": t["txn_date"], "txn_status": t["txn_status"], "currency_code": t["currency_code"],
                        "payment_method": t["payment_method"]})
        for k, ln in enumerate(t["lines"], start=1):
            orig = ln["original_txn_id"]
            lines.append({"txn_id": tid, "line_no": k, "product_id": ln["product_id"], "line_type": ln["line_type"],
                          "quantity": ln["quantity"], "unit_price": ln["unit_price"],
                          "discount_amount": ln["discount_amount"], "tax_amount": ln["tax_amount"],
                          "original_txn_id": ids[id(orig)] if isinstance(orig, dict) else orig,
                          "return_reason": ln["return_reason"]})
    return headers, lines


def _pick_gaps(rng: random.Random, headers: list[dict], ccy: str, k: int) -> set[str]:
    dates = sorted({h["txn_date"] for h in headers if h["currency_code"] == ccy and h["txn_status"] == "completed"})
    return set(rng.sample(dates, min(k, len(dates))))


def _feed_rows(rng: random.Random, stores: list[dict], per_store: int, dirty: float,
               extra: list[dict] | None = None) -> list[dict[str, Any]]:
    rows = []
    users = ["amorgan", "jlee", "pkaur", "tdubois", "mvanderberg", "kobrien"]
    for s in stores:
        span = days_between(max(s["open_date"], "2024-01-01"), "2025-12-31")
        for d in sorted(rng.sample(range(span + 1), per_store)):
            rows.append({"store_code": s["store_id"], "business_date": add_days(max(s["open_date"], "2024-01-01"), d),
                         "takings_amount": f"{rng.uniform(600, 9000):.2f}", "currency_code": s["currency_code"],
                         "submitted_by": rng.choice(users)})
    rng.shuffle(rows)
    for r in rows:
        if rng.random() >= dirty:
            continue
        kind = rng.choice(["ccy_case", "ccy_pad", "store_pad", "date_fmt", "amount_fmt", "ccy_bad", "null",
                           "date_bad", "amount_neg"])
        if kind == "ccy_case":
            r["currency_code"] = r["currency_code"].lower() if rng.random() < 0.5 else r["currency_code"].title()
        elif kind == "ccy_pad":
            r["currency_code"] = f" {r['currency_code']} " if rng.random() < 0.5 else f"{r['currency_code'].lower()}  "
        elif kind == "store_pad":
            r["store_code"] = f"{r['store_code'].lower()} " if rng.random() < 0.5 else f"  {r['store_code']}"
        elif kind == "date_fmt":
            d = parse_date(r["business_date"])
            r["business_date"] = d.strftime("%d/%m/%Y") if rng.random() < 0.5 else d.strftime("%Y/%m/%d")
        elif kind == "amount_fmt":
            v = float(r["takings_amount"])
            r["takings_amount"] = rng.choice([f"{v:,.2f}", f"£{v:.2f}", f"{v:.3f}", f" {v:.2f} "])
        elif kind == "ccy_bad":
            r["currency_code"] = rng.choice(["EURO", "GB", "US$", "XXX"])
        elif kind == "null":
            field = rng.choice(["currency_code", "business_date", "takings_amount", "submitted_by"])
            r[field] = None
        elif kind == "date_bad":
            r["business_date"] = rng.choice(["2023-02-29", "2025-13-01", "2024-06-31"])
        else:
            r["takings_amount"] = f"-{float(r['takings_amount']):.2f}"
    rows += extra or []
    return [{"feed_row_id": i, **r} for i, r in enumerate(rows, start=1)]


def _assemble(fid: str, kind: str, desc: str, stores, products, customers, headers, lines, fx, feed) -> Fixture:
    t = _tables()
    t["stores"].rows = [{k: v for k, v in s.items() if not k.startswith("_")} for s in stores]
    t["products"].rows = [{k: v for k, v in p.items() if not k.startswith("_")} for p in products]
    t["customers"].rows = customers
    t["fiscal_calendar"].rows = _calendar_rows()
    t["sales_headers"].rows = headers
    t["sales_lines"].rows = lines
    t["fx_rates"].rows = fx
    t["pos_feed_raw"].rows = feed
    return Fixture(fid, t, description=desc, kind=kind, business_context=dict(BASE_CONTEXT))


def _clean(fid: str, seed: int, variant: str) -> Fixture:
    rng = random.Random(seed)
    if variant == "a":
        spec = [("North", "superstore", "2016-05-01"), ("North", "high_street", "2019-03-15"),
                ("Midlands", "superstore", "2015-09-01"), ("Midlands", "outlet", "2020-11-20"),
                ("South", "high_street", "2023-06-17"), ("South", "superstore", "2014-04-01"),
                ("Ireland", "high_street", "2018-08-08"), ("Benelux", "superstore", "2017-02-01"),
                ("Benelux", "high_street", "2024-03-09"), ("US East", "superstore", "2021-05-01")]
        weights = {"Grocery": 4, "Apparel": 2, "Electronics": 1, "Home": 1.5, "Beauty": 1.5}
        stores = _stores(rng, spec)
        for s in stores:
            s["_weight"] = rng.uniform(0.7, 1.3)
        products = _products(rng, 60, weights)
        gen = _Gen(rng, stores, products, 420, 0.16, 1.0, 0.07, 0.03, 0.62, weights)
        gaps_n = {"EUR": 9, "USD": 6}
    else:
        spec = [("North", "superstore", "2012-01-01"), ("Midlands", "high_street", "2018-06-01"),
                ("South", "outlet", "2022-08-20"), ("Ireland", "superstore", "2019-04-01"),
                ("Benelux", "outlet", "2016-10-01"), ("US East", "high_street", "2020-02-01"),
                ("US East", "outlet", "2022-09-03")]
        weights = {"Grocery": 1.5, "Apparel": 3, "Electronics": 2, "Home": 1.5, "Beauty": 1}
        stores = _stores(rng, spec)
        for s in stores:
            s["_weight"] = rng.uniform(0.6, 1.4)
        products = _products(rng, 42, weights)
        gen = _Gen(rng, stores, products, 230, 0.17, 1.6, 0.11, 0.05, 0.5, weights)
        gaps_n = {"EUR": 7, "USD": 8}
    txns = gen.run(DATA_START, DATA_END)
    headers, lines = _assign_ids(txns)
    gaps = {c: _pick_gaps(rng, headers, c, k) for c, k in gaps_n.items()}
    fx = _fx_rows(rng, "2021-12-20", DATA_END, gaps)
    feed = _feed_rows(rng, stores, 14 if variant == "a" else 11, 0.05)
    desc = (f"Clean {variant.upper()}: {len(stores)} stores, {len(products)} products, {len(gen.customers)} customers, "
            f"{len(headers)} transactions 2022-2025 (seeded, seasonal); FX feed outages on a few dates.")
    return _assemble(fid, "clean", desc, stores, products, gen.customers, headers, lines, fx, feed)


# ---------------------------------------------------------------------------------- edge fixture
def _edge(fid: str, seed: int, kind: str = "edge") -> Fixture:
    rng = random.Random(seed)
    spec = [("North", "superstore", "2018-01-01"), ("South", "high_street", "2024-02-01"),
            ("Ireland", "superstore", "2017-05-01"), ("Benelux", "outlet", "2019-01-01"),
            ("US East", "superstore", "2022-01-01"), ("Midlands", "outlet", "2016-01-01")]
    stores = _stores(rng, spec)
    for s in stores:
        s["_weight"] = 1.0
    # force the Benelux store to be Belgian for a deterministic tax rate and name
    stores[3].update({"store_name": "Ghent Outlet", "country": "BE"})
    weights = {"Grocery": 2, "Apparel": 2, "Electronics": 1, "Home": 1, "Beauty": 1}
    products = _products(rng, 12, weights)
    gen = _Gen(rng, stores, products, 40, 0.025, 1.0, 0.08, 0.04, 0.6, weights)
    base = gen.run(DATA_START, DATA_END)
    st = {s["store_id"]: s for s in stores}
    prod = {p["product_id"]: p for p in products}
    custs = gen.customers
    custs += [
        {"customer_id": "C90001", "signup_date": "2024-01-15", "home_store_id": "ST01", "loyalty_tier": "gold",
         "email_opt_in": True},
        {"customer_id": "C90002", "signup_date": "2024-02-29", "home_store_id": "ST01", "loyalty_tier": "silver",
         "email_opt_in": False},
        {"customer_id": "C90003", "signup_date": "2023-04-01", "home_store_id": "ST03", "loyalty_tier": "bronze",
         "email_opt_in": True},
    ]

    def line(pid, qty, price, disc=0.0, ltype="sale", orig=None, reason=None, store="ST01"):
        p = prod[pid]
        return {"product_id": pid, "line_type": ltype, "quantity": qty, "unit_price": price, "discount_amount": disc,
                "tax_amount": _tax(st[store]["country"], p["category"], qty * price - disc), "original_txn_id": orig,
                "return_reason": reason}

    def txn(tid, store, d, lines_, cust=None, status="completed", pay="card"):
        return {"txn_id": tid, "store": st[store], "customer_id": cust, "txn_date": d, "txn_status": status,
                "currency_code": st[store]["currency_code"], "payment_method": pay, "lines": lines_}

    P = [p["product_id"] for p in products]
    big = txn("TE00001", "ST01", "2024-02-29", [line(P[0], 2, 4.5), line(P[2], 1, 199.99, 20.0)], "C90002")
    edge = [
        big,  # leap-day basket from a customer who signed up that day
        txn("TE00002", "ST01", "2024-02-29", [line(P[1], 3, 45.0)], None, "cancelled"),  # cancelled, large
        txn("TE00003", "ST01", "2024-04-30", [line(P[2], 1, 199.99, 0.0, "return", big, "faulty")], "C90002"),
        # exchange: return + new sale on one transaction (FY2025 Q2)
        txn("TE00004", "ST01", "2024-05-31", [line(P[0], 1, 4.5, 0.0, "return", big, "changed_mind"),
                                               line(P[3], 2, 12.0, 2.4)], "C90002", pay="gift_card"),
        txn("TE00005", "ST01", "2024-01-31", [line(P[4], 2, 30.0)], "C90001"),  # FY2024 last day
        txn("TE00006", "ST01", "2024-02-01", [line(P[4], 1, 30.0)], "C90001"),  # FY2025 first day, repeat in 1 day
        txn("TE00007", "ST01", "2023-12-31", [line(P[5], 4, 2.25, 0.9)], None, pay="cash"),
        # cancelled return (must not reduce sales)
        txn("TE00008", "ST01", "2024-03-01", [line(P[2], 1, 199.99, 20.0, "return", big, "faulty")], "C90002",
            "cancelled"),
        # South store opened 2024-02-01: no prior-year sales
        txn("TE00009", "ST02", "2024-02-01", [line(P[6], 1, 60.0), line(P[7], 2, 9.99)], None),
        txn("TE00010", "ST02", "2024-08-31", [line(P[6], 2, 60.0, 12.0)], "C90001"),
        # EUR on an FX outage date (excluded from GBP totals, reported) and on a weekend (rate filled forward)
        txn("TE00011", "ST03", "2024-06-03", [line(P[8], 1, 85.0, store="ST03")], "C90003"),
        txn("TE00012", "ST03", "2024-06-01", [line(P[8], 2, 85.0, 10.0, store="ST03")], "C90003"),
        txn("TE00013", "ST04", "2024-10-31", [line(P[9], 3, 15.5, store="ST04")], None),
        # USD before the first USD rate (2022-03-01): no exact and no earlier rate
        txn("TE00014", "ST05", "2022-02-14", [line(P[10], 1, 140.0, store="ST05")], None),
        txn("TE00015", "ST05", "2024-07-04", [line(P[10], 2, 150.0, 30.0, store="ST05")], None),
        # tie on net units for top-N (P[11] and P[1] both +5 units in FY2025 Q3 at ST06)
        txn("TE00016", "ST06", "2024-09-15", [line(P[11], 5, 3.0, store="ST06"), line(P[1], 5, 40.0, store="ST06")],
            None),
        # month-end windows 30th / 31st and quarter end
        txn("TE00017", "ST06", "2023-04-30", [line(P[3], 1, 11.0, store="ST06")], None, pay="cash"),
        txn("TE00018", "ST06", "2023-06-30", [line(P[3], 1, 11.0, store="ST06")], None),
        txn("TE00019", "ST06", "2025-01-31", [line(P[5], 2, 2.4, store="ST06")], None),
        # loss-making line (discount exceeds cost margin) for gross margin %
        txn("TE00020", "ST06", "2024-11-29", [line(P[2], 1, 120.0, 60.0, store="ST06")], None),
    ]
    txns = base + edge
    headers, lines = _assign_ids(txns, prefix="T")
    edge_dates_eur = {"2024-06-03", "2024-10-31"}
    gaps = {"EUR": edge_dates_eur | _pick_gaps(rng, headers, "EUR", 2), "USD": _pick_gaps(rng, headers, "USD", 2)}
    gaps["USD"].discard("2024-07-04")
    fx = _fx_rows(rng, "2021-12-20", DATA_END, gaps, first={"USD": "2022-03-01"})
    if kind == "quality":
        extra = [
            {"store_code": "ST99", "business_date": "2024-05-05", "takings_amount": "1200.00", "currency_code": "GBP",
             "submitted_by": "amorgan"},
            {"store_code": " st03 ", "business_date": " 2024-02-29 ", "takings_amount": " 845.10 ",
             "currency_code": " eur", "submitted_by": None},
            {"store_code": "ST01", "business_date": "2023-02-29", "takings_amount": "100.00", "currency_code": "GBP",
             "submitted_by": "jlee"},
            {"store_code": "ST05", "business_date": "2024-07-04", "takings_amount": "1,950.00", "currency_code": "usd",
             "submitted_by": "kobrien"},
            {"store_code": None, "business_date": None, "takings_amount": None, "currency_code": None,
             "submitted_by": None},
            {"store_code": "ST02", "business_date": "2024-03-31", "takings_amount": "12.5", "currency_code": "EUR",
             "submitted_by": "pkaur"},
            {"store_code": "ST04", "business_date": "31/03/2024", "takings_amount": "300", "currency_code": "Eur",
             "submitted_by": "tdubois"},
        ]
        feed = _feed_rows(rng, stores, 9, 0.45, extra)
        desc = ("Quality: small store network with a heavily defective takings feed (whitespace/lower-case codes, "
                "invalid ISO codes, orphan store codes, nulls, non-ISO and impossible dates, formatted / negative "
                "amounts) and FX feed outages; core sales tables are FK-clean.")
    else:
        extra = [
            {"store_code": "ST01", "business_date": "2024-02-29", "takings_amount": "1500.00", "currency_code": "GBP",
             "submitted_by": "amorgan"},
            {"store_code": "st03", "business_date": "2024-02-29", "takings_amount": "980.40", "currency_code": "eur ",
             "submitted_by": "jlee"},
            {"store_code": "ST05", "business_date": "2025-12-31", "takings_amount": "0.00", "currency_code": "USD",
             "submitted_by": "kobrien"},
        ]
        feed = _feed_rows(rng, stores, 4, 0.1, extra)
        desc = ("Edge: small seeded base plus hand-crafted cases – leap-day and month-end sales, fiscal-year boundary "
                "(31 Jan / 1 Feb), cancelled sale and cancelled return, exchange (sale + return on one transaction), "
                "returns dated after their sale, walk-ins, a store opened in FY2025 (no prior year), EUR transaction on "
                "an FX outage date, weekend FX, USD before the first published rate, top-N tie, loss-making line.")
    return _assemble(fid, kind, desc, stores, products, custs, headers, lines, fx, feed)


def build_fixtures(seed: int) -> list[Fixture]:
    return [
        _clean(f"{DB_ID}__clean_a", seed, "a"),
        _clean(f"{DB_ID}__clean_b", seed + 7919, "b"),
        _edge(f"{DB_ID}__edge", seed + 104729),
        _edge(f"{DB_ID}__quality", seed + 1299709, kind="quality"),
    ]


# =================================================================================== oracle helpers
SCOPES = {
    "GB": {"label": "UK stores (country GB, amounts in GBP)", "short": "UK stores (GBP)", "col": "country",
           "val": "GB", "ccy": "GBP"},
    "EUR": {"label": "euro stores (store currency EUR, i.e. Ireland and Benelux)", "short": "euro stores (EUR)",
            "col": "currency_code", "val": "EUR", "ccy": "EUR"},
    "US": {"label": "US stores (country US, amounts in USD)", "short": "US stores (USD)", "col": "country",
           "val": "US", "ccy": "USD"},
}


def _maps(t):
    return ({s["store_id"]: s for s in t["stores"]}, {p["product_id"]: p for p in t["products"]},
            {c["customer_id"]: c for c in t["customers"]})


def _completed_lines(t, scope: str | None = None, lo: str | None = None, hi: str | None = None, fy: int | None = None,
                     fq: int | None = None):
    """Yield (line, header, store, product) for completed transactions matching the filters (RET-006)."""
    stores, prods, _ = _maps(t)
    hdr = {}
    for h in t["sales_headers"]:
        if h["txn_status"] != "completed":
            continue
        s = stores[h["store_id"]]
        if scope and s[SCOPES[scope]["col"]] != SCOPES[scope]["val"]:
            continue
        d = h["txn_date"]
        if lo and d < lo or hi and d > hi:
            continue
        if fy is not None and fiscal_year(d, FY_START) != fy:
            continue
        if fq is not None and fiscal_quarter(d, FY_START) != fq:
            continue
        hdr[h["txn_id"]] = h
    for ln in t["sales_lines"]:
        h = hdr.get(ln["txn_id"])
        if h is not None:
            yield ln, h, stores[h["store_id"]], prods[ln["product_id"]]


def _dim(dim: str, h, s, p):
    return {"region": lambda: s["region"], "store_id": lambda: h["store_id"], "category": lambda: p["category"],
            "store_format": lambda: s["store_format"], "payment_method": lambda: h["payment_method"],
            "country": lambda: s["country"],
            "customer_type": lambda: "walk-in" if h["customer_id"] is None else "member"}[dim]()


def _fx(t) -> FxBook:
    return FxBook(t["fx_rates"], "currency_code", "rate_date", "rate_to_gbp", REPORTING)


# SQL / pandas dimension sources
DIM_SQL = {"region": "s.region", "store_id": "h.store_id", "category": "p.category", "store_format": "s.store_format",
           "payment_method": "h.payment_method", "country": "s.country",
           "customer_type": "CASE WHEN h.customer_id IS NULL THEN 'walk-in' ELSE 'member' END"}
DIM_WORD = {"region": "store region", "store_id": "store", "category": "product category",
            "store_format": "store format", "payment_method": "payment method", "country": "store country",
            "customer_type": "customer type (member vs walk-in)"}
SIGNED_SQL = "CASE WHEN l.line_type = 'sale' THEN 1 ELSE -1 END * (l.quantity * l.unit_price - l.discount_amount)"
SIGNED_PD = "np.where(l['line_type'] == 'sale', 1, -1) * (l['quantity'] * l['unit_price'] - l['discount_amount'])"


def _pd_dim_join(dim: str, var: str = "l") -> str:
    """Pandas lines that add the dimension column ``dim`` to frame ``var`` (lines merged with headers)."""
    if dim in ("region", "store_format", "country"):
        return f"{var} = {var}.merge(stores[['store_id', '{dim}']], on='store_id')\n"
    if dim == "category":
        return f"{var} = {var}.merge(products[['product_id', 'category']], on='product_id')\n"
    if dim == "customer_type":
        return f"{var}['customer_type'] = np.where({var}['customer_id'].isna(), 'walk-in', 'member')\n"
    return ""


def _pd_scope(scope: str | None) -> str:
    if not scope:
        return ""
    sc = SCOPES[scope]
    return (f"scope_stores = stores.loc[stores['{sc['col']}'] == '{sc['val']}', 'store_id']\n"
            f"h = h[h['store_id'].isin(scope_stores)]\n")


def _sql_scope(scope: str | None) -> str:
    if not scope:
        return ""
    sc = SCOPES[scope]
    return f" AND s.{sc['col']} = '{sc['val']}'"


def _fyq_label(fy: int, q: int | None = None) -> str:
    if q is None:
        lo, hi = fiscal_year_bounds(fy, FY_START)
        return f"fiscal year FY{fy} ({lo} to {hi})"
    lo, hi = fiscal_quarter_bounds(fy, q, FY_START)
    return f"fiscal Q{q} of FY{fy} ({lo} to {hi})"


def _after(hi: str, days: int = 9) -> str:
    return add_days(hi, days)


# =================================================================================== templates
def _t_net_sales_by_dimension(f: SpecFactory) -> None:
    inst = [
        ("region", "GB", "2024-01-01", "2024-06-30", True, "the first half of calendar 2024", "the first half of this calendar year", "2024-07-08"),
        ("category", "EUR", "2023-02-01", "2023-04-30", False, "February to April 2023", "the three months to the end of last month", "2023-05-03"),
        ("store_id", "GB", "2025-03-01", "2025-05-31", False, "March to May 2025", "the last three calendar months", "2025-06-02"),
        ("payment_method", "US", "2024-07-01", "2024-12-31", True, "the second half of calendar 2024", "the second half of last calendar year", "2025-01-15"),
        ("store_format", "GB", "2022-11-01", "2023-01-31", False, "November 2022 to January 2023", "the last three months (the festive trading window)", "2023-02-06"),
        ("category", "GB", "2024-02-01", "2024-02-29", True, "February 2024 (a leap month, 29 days)", "last month", "2024-03-04"),
        ("region", "EUR", "2025-01-01", "2025-03-31", False, "the first calendar quarter of 2025", "last calendar quarter", "2025-04-07"),
        ("category", "US", "2023-01-01", "2023-12-31", False, "calendar year 2023", "last calendar year", "2024-01-10"),
        ("store_id", "EUR", "2022-06-01", "2022-08-31", True, "June to August 2022", "last summer (June-August)", "2022-09-05"),
        ("payment_method", "GB", "2025-09-01", "2025-11-30", False, "September to November 2025", "the last three months", "2025-12-01"),
    ]
    for dim, scope, lo, hi, bridge, plabel, rel, as_of in inst:
        sc = SCOPES[scope]
        dsql = DIM_SQL[dim]
        joins = "JOIN stores s ON s.store_id = h.store_id\n"
        if dim == "category":
            joins += "JOIN products p ON p.product_id = l.product_id\n"
        where = f"WHERE h.txn_status = 'completed'{_sql_scope(scope)}\n  AND h.txn_date BETWEEN '{lo}' AND '{hi}'"
        if bridge:
            sel = (f"SELECT {dsql} AS {dim},\n"
                   "       SUM(CASE WHEN l.line_type = 'sale' THEN l.quantity * l.unit_price ELSE 0 END) AS gross_sales,\n"
                   "       SUM(CASE WHEN l.line_type = 'sale' THEN l.discount_amount ELSE 0 END) AS discounts,\n"
                   "       SUM(CASE WHEN l.line_type = 'return' THEN l.quantity * l.unit_price - l.discount_amount ELSE 0 END) AS returns,\n"
                   f"       SUM({SIGNED_SQL}) AS net_sales\n")
            cols = [dim, "gross_sales", "discounts", "returns", "net_sales"]
        else:
            sel = f"SELECT {dsql} AS {dim}, SUM({SIGNED_SQL}) AS net_sales\n"
            cols = [dim, "net_sales"]
        sql = (sel + "FROM sales_lines l\nJOIN sales_headers h ON h.txn_id = l.txn_id\n" + joins + where +
               f"\nGROUP BY {dsql}")
        pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
               f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
               + _pd_scope(scope) + "l = sales_lines.merge(h, on='txn_id')\n" + _pd_dim_join(dim))
        if bridge:
            pd_ += ("value = l['quantity'] * l['unit_price']\nis_sale = l['line_type'] == 'sale'\n"
                    "l = l.assign(gross_sales=value.where(is_sale, 0.0),\n"
                    "             discounts=l['discount_amount'].where(is_sale, 0.0),\n"
                    "             returns=(value - l['discount_amount']).where(~is_sale, 0.0))\n"
                    f"result = l.groupby('{dim}', as_index=False)[['gross_sales', 'discounts', 'returns']].sum()\n"
                    "result['net_sales'] = result['gross_sales'] - result['discounts'] - result['returns']\n")
        else:
            pd_ += (f"l['net_sales'] = {SIGNED_PD}\n"
                    f"result = l.groupby('{dim}', as_index=False)['net_sales'].sum()\n")

        def oracle(t, dim=dim, scope=scope, lo=lo, hi=hi, bridge=bridge, cols=cols):
            acc: dict[Any, list[float]] = {}
            for ln, h, s, p in _completed_lines(t, scope, lo, hi):
                g, d, r = ret_line_components(ln)
                a = acc.setdefault(_dim(dim, h, s, p), [0.0, 0.0, 0.0])
                a[0] += g
                a[1] += d
                a[2] += r
            if bridge:
                return frame(cols, [[k, g, d, r, g - d - r] for k, (g, d, r) in sorted(acc.items())])
            return frame(cols, [[k, g - d - r] for k, (g, d, r) in sorted(acc.items())])

        w = DIM_WORD[dim]
        ctext = ", ".join(cols)
        texts = {
            "formal": f"Report net sales for {sc['label']} by {w} for completed transactions dated {lo} to {hi} "
                      f"inclusive ({plabel}). Exclude cancelled transactions and tax. Return columns: {ctext}.",
            "conversational": f"Could you work out how much the {sc['short']} sold, net of discounts and returns, for "
                              f"each {w} between {lo} and {hi}? Leave out cancelled sales and VAT. I need {ctext}.",
            "abbreviated": f"net sales, {sc['short']}, by {dim}, {lo}..{hi}, completed only, ex-tax -> {ctext}",
            "business_terminology": f"Net sales bridge (gross less markdowns less returns) for the {sc['short']} by "
                                    f"{w}, {plabel}; voided transactions out, VAT out. Columns: {ctext}."
                                    if bridge else
                                    f"Top-line net sales (gross less markdowns and returns, ex-VAT) for the "
                                    f"{sc['short']} by {w} for {plabel}; voids excluded. Columns: {ctext}.",
            "ambiguous": f"What were net sales by {w} for the {sc['short']} over {rel}? Columns {ctext}.",
            "compound": f"Take completed transactions of the {sc['short']} dated {lo} to {hi}, value each line net of "
                        f"its discount (returns negative, tax ignored), then total by {w} and return {ctext}.",
        }
        f.add(template="net_sales_by_dimension", task_type="net_sales_by_dimension", category="aggregation",
              difficulty="intermediate" if bridge or dim == "category" else "basic",
              tables=["sales_headers", "sales_lines", "stores"] + (["products"] if dim == "category" else []),
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": cols[1:], "units": sc["ccy"], "currency_basis": sc["ccy"],
                        "revenue_basis": "net_sales_ex_tax"},
              rule_ids=["RET-001", "RET-002", "RET-003", "RET-004", "RET-005", "RET-006", "RET-007", "RET-019"],
              params={"dim": dim, "scope": scope, "start": lo, "end": hi, "bridge": bridge},
              context={"as_of_date": as_of})


def _t_net_sales_gbp(f: SpecFactory) -> None:
    inst = [("region", 2024, 2), ("country", 2025, None), ("category", 2024, 4), ("store_format", 2023, None),
            ("region", 2026, 1), ("category", 2025, 3), ("country", 2023, 2), ("store_format", 2025, 4)]
    for dim, fy, fq in inst:
        dsql = DIM_SQL[dim]
        cal = f"c.fiscal_year = {fy}" + (f" AND c.fiscal_quarter = {fq}" if fq else "")
        pjoin = "JOIN products p ON p.product_id = l.product_id\n" if dim == "category" else ""
        sql = (f"WITH txn AS (\n  SELECT h.txn_id, h.txn_date, h.currency_code, {dsql} AS grp,\n"
               f"         SUM({SIGNED_SQL}) AS net_local\n"
               "  FROM sales_headers h\n  JOIN sales_lines l ON l.txn_id = h.txn_id\n"
               "  JOIN stores s ON s.store_id = h.store_id\n" + "  " + pjoin +
               "  JOIN fiscal_calendar c ON c.cal_date = h.txn_date\n"
               f"  WHERE h.txn_status = 'completed' AND {cal}\n"
               f"  GROUP BY h.txn_id, h.txn_date, h.currency_code, {dsql}\n), conv AS (\n"
               "  SELECT t.*, CASE WHEN t.currency_code = 'GBP' THEN 1.0 ELSE r.rate_to_gbp END AS rate\n"
               "  FROM txn t\n  LEFT JOIN fx_rates r ON r.currency_code = t.currency_code AND r.rate_date = t.txn_date\n)\n"
               f"SELECT grp AS {dim}, SUM(net_local * rate) AS net_sales_gbp,\n"
               "       COUNT(DISTINCT CASE WHEN rate IS NULL THEN txn_id END) AS txns_missing_rate\n"
               "FROM conv\nGROUP BY grp")
        calpd = f"(fiscal_calendar['fiscal_year'] == {fy})" + (f" & (fiscal_calendar['fiscal_quarter'] == {fq})" if fq else "")
        pd_ = (f"days = fiscal_calendar.loc[{calpd}, 'cal_date']\n"
               "h = sales_headers[(sales_headers['txn_status'] == 'completed') & sales_headers['txn_date'].isin(days)]\n"
               "l = sales_lines.merge(h, on='txn_id')\n" + _pd_dim_join(dim) +
               f"l['net_local'] = {SIGNED_PD}\n"
               f"t = l.groupby(['txn_id', 'txn_date', 'currency_code', '{dim}'], as_index=False)['net_local'].sum()\n"
               "t = t.merge(fx_rates, how='left', left_on=['currency_code', 'txn_date'],\n"
               "            right_on=['currency_code', 'rate_date'])\n"
               "t['rate'] = t['rate_to_gbp'].where(t['currency_code'] != 'GBP', 1.0)\n"
               "t['net_gbp'] = t['net_local'] * t['rate']\n"
               "t['missing_txn'] = t['txn_id'].where(t['rate'].isna())\n"
               f"result = t.groupby('{dim}').agg(net_sales_gbp=('net_gbp', lambda s: s.sum(min_count=1)),\n"
               "                                 txns_missing_rate=('missing_txn', 'nunique')).reset_index()\n")

        def oracle(t, dim=dim, fy=fy, fq=fq):
            fx = _fx(t)
            per_txn: dict[tuple, float] = defaultdict(float)
            for ln, h, s, p in _completed_lines(t, None, fy=fy, fq=fq):
                per_txn[(_dim(dim, h, s, p), h["txn_id"], h["currency_code"], h["txn_date"])] += ret_line_net(ln)
            tot: dict[Any, float | None] = {}
            miss: dict[Any, set] = defaultdict(set)
            for (k, tid, ccy, d), v in per_txn.items():
                tot.setdefault(k, None)
                rate = fx.exact(ccy, d)
                if rate is None:
                    miss[k].add(tid)
                else:
                    tot[k] = (tot[k] or 0.0) + v * rate
            return frame([dim, "net_sales_gbp", "txns_missing_rate"],
                         [[k, tot[k], len(miss[k])] for k in sorted(tot)])

        per = _fyq_label(fy, fq)
        rel = "last fiscal quarter" if fq else "last fiscal year"
        hi = fiscal_quarter_bounds(fy, fq, FY_START)[1] if fq else fiscal_year_bounds(fy, FY_START)[1]
        if fy == 2026 or (fy == 2025 and fq == 4) or hi > DATA_END:
            hi = min(hi, DATA_END)
        w = DIM_WORD[dim]
        cols = f"{dim}, net_sales_gbp, txns_missing_rate"
        texts = {
            "formal": f"For {per}, convert each completed transaction's net sales into GBP at the rate dated on the "
                      f"transaction date (GBP amounts at 1) and total by {w}. Transactions without a rate on their date "
                      f"must be excluded from the total and counted instead. Return {cols}.",
            "conversational": f"I need net sales in pounds by {w} for {per}. Use each transaction's own-day FX rate, "
                              f"leave out (but count) transactions where that day's rate is missing. Give me {cols}.",
            "abbreviated": f"FY{fy}{' Q' + str(fq) if fq else ''} net sales GBP by {dim}, same-day FX, missing-rate txns "
                           f"excluded+counted -> {cols}",
            "business_terminology": f"Group reporting view: net sales translated to GBP at transaction-date spot for "
                                    f"{per}, by {w}; unconverted transactions (no fixing) excluded and disclosed as "
                                    f"a count. Columns: {cols}.",
            "ambiguous": f"Show net revenue in our reporting currency by {w} for the {rel}, flagging how many "
                         f"transactions couldn't be converted. Columns: {cols}.",
            "compound": f"First restrict to completed transactions in {per} using the fiscal calendar; then compute "
                        f"each transaction's net value and convert it with that day's fx_rates row (1 for GBP); finally "
                        f"sum the converted values by {w} and count the transactions that had no rate. Output {cols}.",
        }
        f.add(template="net_sales_gbp_fx", task_type="currency_conversion_net_sales", category="calculation",
              difficulty="advanced",
              tables=["sales_headers", "sales_lines", "stores", "fiscal_calendar", "fx_rates"] +
                     (["products"] if dim == "category" else []),
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": ["net_sales_gbp", "txns_missing_rate"], "units": "GBP",
                        "currency_basis": "GBP at transaction-date rate", "revenue_basis": "net_sales_ex_tax"},
              rule_ids=["RET-004", "RET-005", "RET-006", "RET-007", "RET-008", "FX-001", "FX-002", "FX-003", "FX-004"],
              eval_tags=["financial_edge_case"], params={"dim": dim, "fiscal_year": fy, "fiscal_quarter": fq},
              context={"as_of_date": _after(hi)})


def _t_fx_asof(f: SpecFactory) -> None:
    inst = [("EUR", "2024"), ("US", "2023"), (None, "2025"), ("EUR", "2022"), ("US", "2025"), (None, "2023")]
    for scope, year in inst:
        sc = SCOPES.get(scope or "", None)
        label = sc["label"] if sc else "all stores"
        sql = (f"WITH txn AS (\n  SELECT h.txn_id, h.txn_date, h.currency_code, SUM({SIGNED_SQL}) AS net_local\n"
               "  FROM sales_headers h\n  JOIN sales_lines l ON l.txn_id = h.txn_id\n"
               "  JOIN stores s ON s.store_id = h.store_id\n"
               f"  WHERE h.txn_status = 'completed'{_sql_scope(scope)} AND strftime('%Y', h.txn_date) = '{year}'\n"
               "  GROUP BY h.txn_id, h.txn_date, h.currency_code\n), conv AS (\n"
               "  SELECT t.*, CASE WHEN t.currency_code = 'GBP' THEN 1.0 ELSE (\n"
               "           SELECT r.rate_to_gbp FROM fx_rates r\n"
               "           WHERE r.currency_code = t.currency_code AND r.rate_date <= t.txn_date\n"
               "           ORDER BY r.rate_date DESC LIMIT 1) END AS rate\n  FROM txn t\n)\n"
               "SELECT strftime('%Y-%m', txn_date) AS sales_month, SUM(net_local * rate) AS net_sales_gbp,\n"
               "       SUM(CASE WHEN rate IS NULL THEN 1 ELSE 0 END) AS txns_without_rate\n"
               "FROM conv\nGROUP BY strftime('%Y-%m', txn_date)")
        pd_ = (f"h = sales_headers[(sales_headers['txn_status'] == 'completed') & (sales_headers['txn_date'].dt.year == {year})]\n"
               + _pd_scope(scope) + "l = sales_lines.merge(h, on='txn_id')\n"
               f"l['net_local'] = {SIGNED_PD}\n"
               "t = l.groupby(['txn_id', 'txn_date', 'currency_code'], as_index=False)['net_local'].sum()\n"
               "t = t.sort_values('txn_date')\n"
               "rates = fx_rates.sort_values('rate_date')\n"
               "t = pd.merge_asof(t, rates, left_on='txn_date', right_on='rate_date', by='currency_code',\n"
               "                  direction='backward')\n"
               "t['rate'] = t['rate_to_gbp'].where(t['currency_code'] != 'GBP', 1.0)\n"
               "t['net_gbp'] = t['net_local'] * t['rate']\n"
               "t['no_rate'] = t['rate'].isna().astype(int)\n"
               "t['sales_month'] = t['txn_date'].dt.strftime('%Y-%m')\n"
               "result = t.groupby('sales_month').agg(net_sales_gbp=('net_gbp', lambda s: s.sum(min_count=1)),\n"
               "                                      txns_without_rate=('no_rate', 'sum')).reset_index()\n")

        def oracle(t, scope=scope, year=year):
            fx = _fx(t)
            per_txn: dict[tuple, float] = defaultdict(float)
            for ln, h, s, p in _completed_lines(t, scope, f"{year}-01-01", f"{year}-12-31"):
                per_txn[(h["txn_id"], h["currency_code"], h["txn_date"])] += ret_line_net(ln)
            tot: dict[str, float | None] = {}
            miss: dict[str, int] = defaultdict(int)
            for (tid, ccy, d), v in per_txn.items():
                m = d[:7]
                tot.setdefault(m, None)
                rate = fx.asof(ccy, d)
                if rate is None:
                    miss[m] += 1
                else:
                    tot[m] = (tot[m] or 0.0) + v * rate
            return frame(["sales_month", "net_sales_gbp", "txns_without_rate"],
                         [[m, tot[m], miss[m]] for m in sorted(tot)])

        cols = "sales_month (YYYY-MM), net_sales_gbp, txns_without_rate"
        texts = {
            "formal": f"For {label}, report monthly net sales in GBP for calendar year {year}. Convert each completed "
                      f"transaction with the most recent rate dated on or before its transaction date (GBP at 1); a "
                      f"transaction with no such rate is excluded and counted. Return {cols}.",
            "conversational": f"Can you give me {year} net sales in GBP month by month for {label}? If a day's FX rate "
                              f"is missing, fall back to the latest earlier rate; anything with no earlier rate at all "
                              f"should be left out and counted. Columns: {cols}.",
            "abbreviated": f"{label}: monthly net sales GBP {year}, as-of FX (latest rate <= txn date), count no-rate "
                           f"txns -> {cols}",
            "business_terminology": f"Monthly GBP-translated net sales for {label}, calendar {year}, using last-available "
                                    f"fixing on or before trade date (carry-forward); untranslatable items excluded and "
                                    f"disclosed. Columns: {cols}.",
            "compound": f"Step 1: net value per completed {year} transaction of {label}. Step 2: attach the latest "
                        f"fx_rates row on or before the transaction date (GBP needs none). Step 3: convert, then sum by "
                        f"transaction month and count unconverted transactions. Return {cols}.",
        }
        f.add(template="fx_asof_fallback_monthly", task_type="asof_fx_conversion", category="calculation",
              difficulty="advanced", tables=["sales_headers", "sales_lines", "stores", "fx_rates"], texts=texts,
              oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": ["sales_month"], "measures": ["net_sales_gbp", "txns_without_rate"],
                        "units": "GBP", "currency_basis": "GBP at latest rate on or before transaction date",
                        "revenue_basis": "net_sales_ex_tax"},
              rule_ids=["RET-004", "RET-006", "FX-002", "FX-003", "FX-004", "FX-005"],
              eval_tags=["financial_edge_case"], params={"scope": scope, "year": year})


def _t_gross_margin(f: SpecFactory) -> None:
    inst = [("category", 2024, None), ("region", 2025, None), ("store_format", 2023, None), ("category", 2025, "GB"),
            ("region", 2024, None), ("category", 2023, "EUR"), ("store_format", 2025, None), ("category", 2026, None)]
    for dim, fy, scope in inst:
        dsql = DIM_SQL[dim]
        sql = ("WITH ln AS (\n"
               f"  SELECT {dsql} AS grp, h.txn_date, h.currency_code,\n"
               "         CASE WHEN l.line_type = 'sale' THEN 1 ELSE -1 END AS sgn,\n"
               "         l.quantity, l.unit_price, l.discount_amount, p.unit_cost\n"
               "  FROM sales_lines l\n  JOIN sales_headers h ON h.txn_id = l.txn_id\n"
               "  JOIN stores s ON s.store_id = h.store_id\n  JOIN products p ON p.product_id = l.product_id\n"
               "  JOIN fiscal_calendar c ON c.cal_date = h.txn_date\n"
               f"  WHERE h.txn_status = 'completed' AND c.fiscal_year = {fy}{_sql_scope(scope)}\n), conv AS (\n"
               "  SELECT ln.*, CASE WHEN ln.currency_code = 'GBP' THEN 1.0 ELSE r.rate_to_gbp END AS rate\n"
               "  FROM ln LEFT JOIN fx_rates r ON r.currency_code = ln.currency_code AND r.rate_date = ln.txn_date\n"
               "), agg AS (\n"
               "  SELECT grp, SUM(sgn * (quantity * unit_price - discount_amount) * rate) AS net_revenue_gbp,\n"
               "         SUM(sgn * quantity * unit_cost) AS cogs_gbp\n"
               "  FROM conv WHERE rate IS NOT NULL GROUP BY grp\n)\n"
               f"SELECT grp AS {dim}, net_revenue_gbp, cogs_gbp,\n"
               "       CASE WHEN net_revenue_gbp = 0 THEN NULL\n"
               "            ELSE 100.0 * (net_revenue_gbp - cogs_gbp) / net_revenue_gbp END AS gross_margin_pct\n"
               "FROM agg")
        pd_ = (f"days = fiscal_calendar.loc[fiscal_calendar['fiscal_year'] == {fy}, 'cal_date']\n"
               "h = sales_headers[(sales_headers['txn_status'] == 'completed') & sales_headers['txn_date'].isin(days)]\n"
               + _pd_scope(scope) + "l = sales_lines.merge(h, on='txn_id')\n"
               "l = l.merge(products[['product_id', 'category', 'unit_cost']], on='product_id')\n"
               + ("" if dim == "category" else _pd_dim_join(dim)) +
               "l = l.merge(fx_rates, how='left', left_on=['currency_code', 'txn_date'], right_on=['currency_code', 'rate_date'])\n"
               "l['rate'] = l['rate_to_gbp'].where(l['currency_code'] != 'GBP', 1.0)\n"
               "l = l[l['rate'].notna()]\n"
               "sign = np.where(l['line_type'] == 'sale', 1, -1)\n"
               "l = l.assign(net_revenue_gbp=sign * (l['quantity'] * l['unit_price'] - l['discount_amount']) * l['rate'],\n"
               "             cogs_gbp=sign * l['quantity'] * l['unit_cost'])\n"
               f"result = l.groupby('{dim}', as_index=False)[['net_revenue_gbp', 'cogs_gbp']].sum()\n"
               "rev = result['net_revenue_gbp']\n"
               "result['gross_margin_pct'] = (100.0 * (rev - result['cogs_gbp']) / rev).where(rev != 0)\n")

        def oracle(t, dim=dim, fy=fy, scope=scope):
            fx = _fx(t)
            acc: dict[Any, list[float]] = {}
            for ln, h, s, p in _completed_lines(t, scope, fy=fy):
                rate = fx.exact(h["currency_code"], h["txn_date"])
                if rate is None:
                    continue
                sign = 1 if ln["line_type"] == "sale" else -1
                a = acc.setdefault(_dim(dim, h, s, p), [0.0, 0.0])
                a[0] += ret_line_net(ln) * rate
                a[1] += sign * ln["quantity"] * p["unit_cost"]
            return frame([dim, "net_revenue_gbp", "cogs_gbp", "gross_margin_pct"],
                         [[k, r, c, None if r == 0 else 100.0 * (r - c) / r] for k, (r, c) in sorted(acc.items())])

        per = _fyq_label(fy)
        who = SCOPES[scope]["label"] if scope else "all stores"
        cols = f"{dim}, net_revenue_gbp, cogs_gbp, gross_margin_pct"
        w = DIM_WORD[dim]
        hi = min(fiscal_year_bounds(fy, FY_START)[1], DATA_END)
        texts = {
            "formal": f"Calculate gross margin % on a net-revenue basis by {w} for {who} in {per}. Net revenue is net "
                      f"sales converted to GBP at the transaction-date rate (GBP at 1); COGS is signed quantity times "
                      f"the product's standard unit_cost (GBP), with returns reversing cost; exclude transactions "
                      f"without a rate from both. Margin % = 100 * (net revenue - COGS) / net revenue. Return {cols}.",
            "conversational": f"What's our gross margin by {w} for {who} in FY{fy}? Work in GBP using same-day FX, take "
                              f"cost from unit_cost (returns put cost back), skip anything we can't convert. Columns "
                              f"{cols}.",
            "abbreviated": f"GM% by {dim}, {who}, FY{fy}, net rev GBP (same-day FX) vs std COGS, no-rate txns dropped "
                           f"-> {cols}",
            "business_terminology": f"Gross margin analysis for {per} ({who}) by {w}: net revenue (ex-VAT, after "
                                    f"markdowns and returns) translated to GBP at spot vs standard-cost COGS; margin "
                                    f"expressed as % of net revenue. Columns: {cols}.",
            "ambiguous": f"Give me gross margin percentage by {w} for {who} for the last full fiscal year on our "
                         f"usual revenue basis, in the reporting currency. Columns: {cols}." if fy < 2026 else
                         f"Give me gross margin percentage by {w} for {who} for the current fiscal year to date on our "
                         f"usual revenue basis, in the reporting currency. Columns: {cols}.",
            "compound": f"Filter completed transactions of {who} in {per}; convert each line's net value to GBP with "
                        f"the same-day rate and drop lines with no rate; compute signed COGS from unit_cost; aggregate "
                        f"by {w}; then derive margin % = 100*(revenue-COGS)/revenue. Output {cols}.",
        }
        f.add(template="gross_margin_pct", task_type="gross_margin_percent", category="calculation",
              difficulty="advanced",
              tables=["sales_headers", "sales_lines", "stores", "products", "fiscal_calendar", "fx_rates"],
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": ["net_revenue_gbp", "cogs_gbp", "gross_margin_pct"],
                        "units": "GBP / percent", "currency_basis": "GBP at transaction-date rate",
                        "revenue_basis": "net_sales_ex_tax"},
              rule_ids=["RET-004", "RET-005", "RET-006", "RET-008", "RET-012", "FX-001", "FX-002", "FX-004"],
              params={"dim": dim, "fiscal_year": fy, "scope": scope},
              context={"as_of_date": _after(hi, 20) if fy < 2026 else "2025-12-31"})


def _t_yoy(f: SpecFactory) -> None:
    inst = [("fiscal_quarter", 2024, "GB"), ("fiscal_quarter", 2025, "EUR"), ("store_id", 2025, "GB"),
            ("region", 2024, "GB"), ("fiscal_quarter", 2025, "US"), ("store_id", 2024, "EUR"),
            ("fiscal_quarter", 2023, "GB"), ("store_id", 2025, "US")]
    for dim, fy, scope in inst:
        sc = SCOPES[scope]
        py = fy - 1
        key_sql = {"fiscal_quarter": "c.fiscal_quarter", "store_id": "h.store_id", "region": "s.region"}[dim]
        sql = ("WITH agg AS (\n"
               f"  SELECT c.fiscal_year, {key_sql} AS k, SUM({SIGNED_SQL}) AS net_sales\n"
               "  FROM sales_lines l\n  JOIN sales_headers h ON h.txn_id = l.txn_id\n"
               "  JOIN stores s ON s.store_id = h.store_id\n  JOIN fiscal_calendar c ON c.cal_date = h.txn_date\n"
               f"  WHERE h.txn_status = 'completed'{_sql_scope(scope)} AND c.fiscal_year IN ({py}, {fy})\n"
               f"  GROUP BY c.fiscal_year, {key_sql}\n)\n"
               f"SELECT cur.k AS {dim}, cur.net_sales AS net_sales_fy{fy}, COALESCE(prv.net_sales, 0) AS net_sales_fy{py},\n"
               "       CASE WHEN COALESCE(prv.net_sales, 0) = 0 THEN NULL\n"
               "            ELSE 100.0 * (cur.net_sales - prv.net_sales) / prv.net_sales END AS yoy_growth_pct\n"
               f"FROM agg cur\nLEFT JOIN agg prv ON prv.k = cur.k AND prv.fiscal_year = {py}\n"
               f"WHERE cur.fiscal_year = {fy}")
        pd_ = ("h = sales_headers[sales_headers['txn_status'] == 'completed']\n" + _pd_scope(scope) +
               "h = h.merge(fiscal_calendar[['cal_date', 'fiscal_year', 'fiscal_quarter']], left_on='txn_date', right_on='cal_date')\n"
               f"h = h[h['fiscal_year'].isin([{py}, {fy}])]\n"
               "l = sales_lines.merge(h, on='txn_id')\n" + (_pd_dim_join(dim) if dim == "region" else "") +
               f"l['net_sales'] = {SIGNED_PD}\n"
               f"g = l.groupby(['{dim}', 'fiscal_year'])['net_sales'].sum().unstack('fiscal_year')\n"
               f"g = g.reindex(columns=[{fy}, {py}])\n"
               f"g = g[g[{fy}].notna()].fillna({{{py}: 0.0}})\n"
               f"g['yoy_growth_pct'] = (100.0 * (g[{fy}] - g[{py}]) / g[{py}]).where(g[{py}] != 0)\n"
               f"result = g.reset_index()[['{dim}', {fy}, {py}, 'yoy_growth_pct']]\n")

        def oracle(t, dim=dim, fy=fy, scope=scope):
            cur: dict[Any, float] = defaultdict(float)
            prv: dict[Any, float] = defaultdict(float)
            for ln, h, s, p in _completed_lines(t, scope):
                y = fiscal_year(h["txn_date"], FY_START)
                if y not in (fy, fy - 1):
                    continue
                k = {"fiscal_quarter": lambda: fiscal_quarter(h["txn_date"], FY_START),
                     "store_id": lambda: h["store_id"], "region": lambda: s["region"]}[dim]()
                (cur if y == fy else prv)[k] += ret_line_net(ln)
            rows = []
            for k in sorted(cur):
                pv = prv.get(k, 0.0)
                rows.append([k, cur[k], pv, None if pv == 0 else 100.0 * (cur[k] - pv) / pv])
            return frame([dim, f"net_sales_fy{fy}", f"net_sales_fy{fy - 1}", "yoy_growth_pct"], rows)

        w = {"fiscal_quarter": "fiscal quarter", "store_id": "store", "region": "region"}[dim]
        cols = f"{dim}, net_sales_fy{fy}, net_sales_fy{py}, yoy_growth_pct"
        texts = {
            "formal": f"Compare net sales of {sc['label']} by {w} for FY{fy} against FY{py} (retail fiscal years "
                      f"starting 1 February). Return {cols}, with the prior year as 0 when there were no sales and "
                      f"growth % = 100 * (current - prior) / prior, NULL when prior is 0. Include every {w} that has "
                      f"FY{fy} sales.",
            "conversational": f"How did each {w} do in FY{fy} versus FY{py} for the {sc['short']}? Show both years' net "
                              f"sales and the % growth (leave growth empty if there was nothing last year; prior shows "
                              f"0). Columns: {cols}.",
            "abbreviated": f"YoY net sales {sc['short']} by {dim}: FY{fy} vs FY{py}, growth% null if prior=0 -> {cols}",
            "business_terminology": f"Year-on-year comp for the {sc['short']}: FY{fy} vs FY{py} net sales by {w}, "
                                    f"growth as % of prior year; no-base entries (new space) show prior 0 and NULL "
                                    f"growth. Columns: {cols}.",
            "compound": f"Map each completed transaction of the {sc['short']} to its fiscal year with fiscal_calendar; "
                        f"total net sales by {w} for FY{fy} and FY{py}; keep {w}s with FY{fy} sales, set missing prior "
                        f"to 0 and compute growth % (NULL on a zero base). Return {cols}.",
        }
        f.add(template="yoy_growth_fiscal", task_type="yoy_growth", category="calculation", difficulty="advanced",
              tables=["sales_headers", "sales_lines", "stores", "fiscal_calendar"], texts=texts, oracle=oracle,
              fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": [f"net_sales_fy{fy}", f"net_sales_fy{py}", "yoy_growth_pct"],
                        "units": f"{sc['ccy']} / percent", "currency_basis": sc["ccy"],
                        "revenue_basis": "net_sales_ex_tax"},
              rule_ids=["RET-004", "RET-006", "RET-007", "RET-008", "RET-013"],
              eval_tags=["financial_edge_case"] if dim == "store_id" else [],
              params={"dim": dim, "fiscal_year": fy, "scope": scope})


def _t_top_n(f: SpecFactory) -> None:
    inst = [(5, "units", None, "2024-02-01", "2025-01-31", None), (3, "units", "Grocery", "2023-02-01", "2024-01-31", None),
            (10, "units", None, "2025-01-01", "2025-06-30", None), (5, "sales", None, "2024-01-01", "2024-12-31", "GB"),
            (3, "units", "Apparel", "2022-01-01", "2023-12-31", None), (5, "sales", "Electronics", "2023-01-01", "2025-12-31", "GB"),
            (4, "units", None, "2024-08-01", "2024-10-31", None), (5, "sales", None, "2025-02-01", "2025-12-31", "EUR")]
    for n, measure, cat, lo, hi, scope in inst:
        mcol = "net_units" if measure == "units" else "net_sales"
        expr = ("CASE WHEN l.line_type = 'sale' THEN l.quantity ELSE -l.quantity END" if measure == "units"
                else SIGNED_SQL)
        sql = (f"SELECT p.product_id, p.product_name, SUM({expr}) AS {mcol}\n"
               "FROM sales_lines l\nJOIN sales_headers h ON h.txn_id = l.txn_id\n"
               "JOIN products p ON p.product_id = l.product_id\n"
               + ("JOIN stores s ON s.store_id = h.store_id\n" if scope else "") +
               f"WHERE h.txn_status = 'completed' AND h.txn_date BETWEEN '{lo}' AND '{hi}'"
               + (f" AND p.category = '{cat}'" if cat else "") + _sql_scope(scope) +
               f"\nGROUP BY p.product_id, p.product_name\nORDER BY {mcol} DESC, p.product_id ASC\nLIMIT {n}")
        val = ("np.where(l['line_type'] == 'sale', l['quantity'], -l['quantity'])" if measure == "units" else SIGNED_PD)
        pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
               f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
               + _pd_scope(scope) +
               "l = sales_lines.merge(h, on='txn_id').merge(products[['product_id', 'product_name', 'category']], on='product_id')\n"
               + (f"l = l[l['category'] == '{cat}']\n" if cat else "") +
               f"l['{mcol}'] = {val}\n"
               f"g = l.groupby(['product_id', 'product_name'], as_index=False)['{mcol}'].sum()\n"
               f"result = g.sort_values(['{mcol}', 'product_id'], ascending=[False, True]).head({n})\n")

        def oracle(t, n=n, measure=measure, cat=cat, lo=lo, hi=hi, scope=scope, mcol=mcol):
            acc: dict[tuple, float] = defaultdict(float)
            for ln, h, s, p in _completed_lines(t, scope, lo, hi):
                if cat and p["category"] != cat:
                    continue
                sign = 1 if ln["line_type"] == "sale" else -1
                acc[(p["product_id"], p["product_name"])] += sign * ln["quantity"] if measure == "units" else ret_line_net(ln)
            ranked = sorted(acc.items(), key=lambda kv: (-kv[1], kv[0][0]))[:n]
            return frame(["product_id", "product_name", mcol], [[k[0], k[1], v] for k, v in ranked])

        what = "net units (units sold minus units returned)" if measure == "units" else \
            f"net sales in {SCOPES[scope]['ccy']}"
        who = f" at {SCOPES[scope]['label']}" if scope else " across all stores"
        catw = f" in the {cat} category" if cat else ""
        cols = f"product_id, product_name, {mcol}"
        texts = {
            "formal": f"List the top {n} products{catw} by {what}{who} for completed transactions dated {lo} to {hi}. "
                      f"Sort by {mcol} descending, breaking ties by product_id ascending, and return {cols} in that "
                      f"order.",
            "conversational": f"Which {n} products{catw} did best on {what}{who} between {lo} and {hi}? Rank them "
                              f"highest first (ties: lower product_id first) and show {cols}.",
            "abbreviated": f"top {n} products{catw} by {mcol}{who}, {lo}..{hi}, completed only, sort {mcol} desc, "
                           f"product_id asc -> {cols}",
            "business_terminology": f"Best-seller ranking{catw}: top {n} SKUs by {what}{who}, {lo} to {hi}, voids "
                                    f"excluded; rank descending with product_id as tie-breaker. Columns: {cols}.",
            "compound": f"Total {what} per product{catw}{who} over completed transactions from {lo} to {hi}, then sort "
                        f"descending (product_id ascending on ties) and keep the first {n} rows: {cols}.",
        }
        f.add(template="top_n_products", task_type="top_n_ranking", category="aggregation", difficulty="intermediate",
              tables=["sales_headers", "sales_lines", "products"] + (["stores"] if scope else []), texts=texts,
              oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_, compare={"order_matters": True},
              contract={"output_grain": ["product_id"], "measures": [mcol],
                        "units": "units" if measure == "units" else SCOPES[scope]["ccy"],
                        "currency_basis": None if measure == "units" else SCOPES[scope]["ccy"],
                        "revenue_basis": None if measure == "units" else "net_sales_ex_tax"},
              rule_ids=["RET-006", "RET-016"] + (["RET-010"] if measure == "units" else ["RET-004", "RET-007"]),
              params={"n": n, "measure": measure, "category": cat, "start": lo, "end": hi, "scope": scope})


def _t_basket(f: SpecFactory) -> None:
    inst = [("store_id", "GB", "2024-02-01", "2025-01-31"), ("customer_type", "EUR", "2023-01-01", "2023-12-31"),
            ("region", "GB", "2022-11-01", "2022-12-31"), ("payment_method", "US", "2024-01-01", "2025-12-31"),
            ("store_format", "GB", "2025-01-01", "2025-06-30"), ("customer_type", "GB", "2024-11-01", "2024-12-31"),
            ("store_id", "EUR", "2025-02-01", "2025-10-31"), ("customer_type", "US", "2022-01-01", "2023-06-30")]
    for dim, scope, lo, hi in inst:
        sc = SCOPES[scope]
        dsql = DIM_SQL[dim]
        sql = ("WITH b AS (\n"
               f"  SELECT h.txn_id, {dsql} AS grp,\n"
               "         SUM(l.quantity * l.unit_price - l.discount_amount) AS basket_value, SUM(l.quantity) AS units\n"
               "  FROM sales_headers h\n  JOIN sales_lines l ON l.txn_id = h.txn_id AND l.line_type = 'sale'\n"
               "  JOIN stores s ON s.store_id = h.store_id\n"
               f"  WHERE h.txn_status = 'completed'{_sql_scope(scope)} AND h.txn_date BETWEEN '{lo}' AND '{hi}'\n"
               f"  GROUP BY h.txn_id, {dsql}\n)\n"
               f"SELECT grp AS {dim}, COUNT(*) AS baskets, SUM(basket_value) / COUNT(*) AS aov,\n"
               "       SUM(units) * 1.0 / COUNT(*) AS units_per_basket\nFROM b\nGROUP BY grp")
        pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
               f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
               + _pd_scope(scope) +
               "l = sales_lines[sales_lines['line_type'] == 'sale'].merge(h, on='txn_id')\n" + _pd_dim_join(dim) +
               "l['line_value'] = l['quantity'] * l['unit_price'] - l['discount_amount']\n"
               f"b = l.groupby(['txn_id', '{dim}'], as_index=False).agg(basket_value=('line_value', 'sum'), units=('quantity', 'sum'))\n"
               f"result = b.groupby('{dim}').agg(baskets=('txn_id', 'count'), value=('basket_value', 'sum'),\n"
               "                                units=('units', 'sum')).reset_index()\n"
               "result['aov'] = result['value'] / result['baskets']\n"
               "result['units_per_basket'] = result['units'] / result['baskets']\n"
               f"result = result[['{dim}', 'baskets', 'aov', 'units_per_basket']]\n")

        def oracle(t, dim=dim, scope=scope, lo=lo, hi=hi):
            baskets: dict[str, list] = {}
            for ln, h, s, p in _completed_lines(t, scope, lo, hi):
                if ln["line_type"] != "sale":
                    continue
                b = baskets.setdefault(h["txn_id"], [_dim(dim, h, s, p), 0.0, 0])
                b[1] += ret_line_net(ln)
                b[2] += ln["quantity"]
            acc: dict[Any, list] = {}
            for k, v, u in baskets.values():
                a = acc.setdefault(k, [0, 0.0, 0])
                a[0] += 1
                a[1] += v
                a[2] += u
            return frame([dim, "baskets", "aov", "units_per_basket"],
                         [[k, n, v / n, u / n] for k, (n, v, u) in sorted(acc.items())])

        w = DIM_WORD[dim]
        cols = f"{dim}, baskets, aov, units_per_basket"
        texts = {
            "formal": f"For {sc['label']}, compute basket metrics by {w} for completed transactions dated {lo} to {hi}: "
                      f"the number of baskets (completed transactions with at least one sale line), average order value "
                      f"(total sale-line value net of discounts, excluding return lines and tax, divided by baskets) and "
                      f"sale units per basket. Return {cols}.",
            "conversational": f"What do baskets look like by {w} at the {sc['short']} from {lo} to {hi}? I want the "
                              f"basket count, the average basket value (sale lines after discount, no tax, ignore "
                              f"returns) and average units per basket: {cols}.",
            "abbreviated": f"basket KPIs {sc['short']} by {dim} {lo}..{hi}: baskets, AOV (sale lines net disc, ex tax), "
                           f"UPT -> {cols}",
            "business_terminology": f"Basket analytics for the {sc['short']}, {lo} to {hi}, by {w}: transaction count "
                                    f"(baskets with a sale), AOV ex-VAT after markdowns, and UPT. Return-only "
                                    f"transactions are not baskets. Columns: {cols}.",
            "compound": f"Build one row per completed basket of the {sc['short']} dated {lo}..{hi} (sale lines only: "
                        f"value net of discount and units), then by {w} count baskets and divide total value and units "
                        f"by that count. Output {cols}.",
        }
        f.add(template="basket_metrics", task_type="aov_basket_metrics", category="calculation",
              difficulty="intermediate", tables=["sales_headers", "sales_lines", "stores"], texts=texts, oracle=oracle,
              fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": ["baskets", "aov", "units_per_basket"],
                        "units": f"count / {sc['ccy']} / units", "currency_basis": sc["ccy"],
                        "revenue_basis": "sale-line value net of discount, ex tax"},
              rule_ids=["RET-006", "RET-007", "RET-009", "RET-015"],
              params={"dim": dim, "scope": scope, "start": lo, "end": hi},
              context={"definitions": {"customer_type": (
                  "'member' when the transaction has a customer_id, 'walk-in' when customer_id is NULL")}}
              if dim == "customer_type" else None)


def _t_returns_rate(f: SpecFactory) -> None:
    inst = [("category", "units", None, "2024-02-01", "2025-01-31"), ("store_format", "units", None, "2023-01-01", "2023-12-31"),
            ("category", "value", "GB", "2025-01-01", "2025-12-31"), ("region", "units", None, "2022-01-01", "2022-12-31"),
            ("category", "value", "EUR", "2023-02-01", "2024-01-31"), ("store_id", "value", "US", "2024-01-01", "2025-12-31"),
            ("category", "units", None, "2024-11-01", "2025-01-31")]
    for dim, basis, scope, lo, hi in inst:
        dsql = DIM_SQL[dim]
        pjoin = "JOIN products p ON p.product_id = l.product_id\n" if dim == "category" else ""
        if basis == "units":
            a, b = "units_sold", "units_returned"
            ea = "CASE WHEN l.line_type = 'sale' THEN l.quantity ELSE 0 END"
            eb = "CASE WHEN l.line_type = 'return' THEN l.quantity ELSE 0 END"
            pa = "l['quantity'].where(l['line_type'] == 'sale', 0)"
            pb = "l['quantity'].where(l['line_type'] == 'return', 0)"
        else:
            a, b = "gross_sales", "returns_value"
            ea = "CASE WHEN l.line_type = 'sale' THEN l.quantity * l.unit_price ELSE 0 END"
            eb = "CASE WHEN l.line_type = 'return' THEN l.quantity * l.unit_price - l.discount_amount ELSE 0 END"
            pa = "(l['quantity'] * l['unit_price']).where(l['line_type'] == 'sale', 0.0)"
            pb = "(l['quantity'] * l['unit_price'] - l['discount_amount']).where(l['line_type'] == 'return', 0.0)"
        sql = (f"SELECT {dsql} AS {dim}, SUM({ea}) AS {a}, SUM({eb}) AS {b},\n"
               f"       CASE WHEN SUM({ea}) = 0 THEN NULL ELSE SUM({eb}) * 1.0 / SUM({ea}) END AS return_rate\n"
               "FROM sales_lines l\nJOIN sales_headers h ON h.txn_id = l.txn_id\n"
               "JOIN stores s ON s.store_id = h.store_id\n" + pjoin +
               f"WHERE h.txn_status = 'completed'{_sql_scope(scope)} AND h.txn_date BETWEEN '{lo}' AND '{hi}'\n"
               f"GROUP BY {dsql}")
        pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
               f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
               + _pd_scope(scope) + "l = sales_lines.merge(h, on='txn_id')\n" + _pd_dim_join(dim) +
               f"l = l.assign({a}={pa}, {b}={pb})\n"
               f"result = l.groupby('{dim}', as_index=False)[['{a}', '{b}']].sum()\n"
               f"result['return_rate'] = (result['{b}'] / result['{a}']).where(result['{a}'] != 0)\n")

        def oracle(t, dim=dim, basis=basis, scope=scope, lo=lo, hi=hi, a=a, b=b):
            acc: dict[Any, list[float]] = {}
            for ln, h, s, p in _completed_lines(t, scope, lo, hi):
                x = acc.setdefault(_dim(dim, h, s, p), [0, 0])
                if basis == "units":
                    x[0 if ln["line_type"] == "sale" else 1] += ln["quantity"]
                else:
                    g, _, r = ret_line_components(ln)
                    x[0] += g
                    x[1] += r
            return frame([dim, a, b, "return_rate"],
                         [[k, u, v, None if u == 0 else v / u] for k, (u, v) in sorted(acc.items())])

        who = SCOPES[scope]["label"] if scope else "all stores"
        w = DIM_WORD[dim]
        cols = f"{dim}, {a}, {b}, return_rate"
        how = ("units returned divided by units sold" if basis == "units" else
               "returns value (return-line quantity*unit_price less discount) divided by gross sales (sale-line "
               "quantity*unit_price)")
        texts = {
            "formal": f"Calculate the returns rate by {w} for {who} over completed transactions dated {lo} to {hi}, "
                      f"defined as {how}, each dated by its own transaction. Return {cols} with return_rate as a ratio "
                      f"(NULL when the denominator is 0).",
            "conversational": f"How much comes back? For {who}, by {w}, between {lo} and {hi}, give me {a}, {b} and the "
                              f"ratio of the two ({how}). Columns: {cols}.",
            "abbreviated": f"return rate ({basis}) by {dim}, {who}, {lo}..{hi}, completed only -> {cols}",
            "business_terminology": f"Returns-rate KPI on a {basis} basis for {who} by {w}, {lo} to {hi} (voids "
                                    f"excluded; returns recognised in the period they were processed). Columns: {cols}.",
            "compound": f"Using completed transactions dated {lo}..{hi} for {who}: total {a} and {b} by {w}, then "
                        f"divide {b} by {a} (NULL if zero). Output {cols}.",
        }
        f.add(template="returns_rate", task_type="returns_rate", category="calculation", difficulty="intermediate",
              tables=["sales_headers", "sales_lines", "stores"] + (["products"] if dim == "category" else []),
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": [a, b, "return_rate"],
                        "units": "units / ratio" if basis == "units" else f"{SCOPES[scope]['ccy']} / ratio",
                        "currency_basis": None if basis == "units" else SCOPES[scope]["ccy"], "revenue_basis": None},
              rule_ids=["RET-003", "RET-006", "RET-011"] + (["RET-010"] if basis == "units" else ["RET-001", "RET-007"]),
              params={"dim": dim, "basis": basis, "scope": scope, "start": lo, "end": hi})


def _t_cohort(f: SpecFactory) -> None:
    inst = [("fq", 2024, 60), ("fq", 2025, 30), ("fq", 2023, 90), ("month", "2024", 45), ("month", "2023", 30),
            ("fq", 2026, 60), ("month", "2025", 90)]
    for grain, period, ndays in inst:
        if grain == "fq":
            ksql, kcol = "c.fiscal_quarter", "cohort_fiscal_quarter"
            filt = f"c.fiscal_year = {period}"
            join = "JOIN fiscal_calendar c ON c.cal_date = f.first_date\n"
        else:
            ksql, kcol = "strftime('%Y-%m', f.first_date)", "cohort_month"
            filt = f"strftime('%Y', f.first_date) = '{period}'"
            join = ""
        sql = ("WITH baskets AS (\n  SELECT DISTINCT h.txn_id, h.customer_id, h.txn_date\n"
               "  FROM sales_headers h\n  JOIN sales_lines l ON l.txn_id = h.txn_id AND l.line_type = 'sale'\n"
               "  WHERE h.txn_status = 'completed' AND h.customer_id IS NOT NULL\n), firsts AS (\n"
               "  SELECT customer_id, MIN(txn_date) AS first_date FROM baskets GROUP BY customer_id\n), coh AS (\n"
               f"  SELECT f.customer_id, f.first_date, {ksql} AS cohort\n  FROM firsts f\n  " + join +
               f"  WHERE {filt}\n)\n"
               f"SELECT cohort AS {kcol}, COUNT(*) AS new_customers,\n"
               "       SUM(CASE WHEN EXISTS (SELECT 1 FROM baskets b WHERE b.customer_id = coh.customer_id\n"
               f"                AND b.txn_date > coh.first_date AND b.txn_date <= date(coh.first_date, '+{ndays} days'))\n"
               f"           THEN 1 ELSE 0 END) AS repeat_within_{ndays}d\nFROM coh\nGROUP BY cohort")
        pd_ = ("sale_txn = sales_lines.loc[sales_lines['line_type'] == 'sale', 'txn_id'].unique()\n"
               "b = sales_headers[(sales_headers['txn_status'] == 'completed') & sales_headers['customer_id'].notna()\n"
               "                  & sales_headers['txn_id'].isin(sale_txn)][['txn_id', 'customer_id', 'txn_date']]\n"
               "first = b.groupby('customer_id', as_index=False)['txn_date'].min().rename(columns={'txn_date': 'first_date'})\n")
        if grain == "fq":
            pd_ += ("first = first.merge(fiscal_calendar[['cal_date', 'fiscal_year', 'fiscal_quarter']],\n"
                    "                    left_on='first_date', right_on='cal_date')\n"
                    f"first = first[first['fiscal_year'] == {period}]\n"
                    "first['cohort'] = first['fiscal_quarter']\n")
        else:
            pd_ += (f"first = first[first['first_date'].dt.year == {period}].copy()\n"
                    "first['cohort'] = first['first_date'].dt.strftime('%Y-%m')\n")
        pd_ += ("m = b.merge(first[['customer_id', 'first_date']], on='customer_id')\n"
                "gap = (m['txn_date'] - m['first_date']).dt.days\n"
                f"repeaters = m.loc[(gap >= 1) & (gap <= {ndays}), 'customer_id'].unique()\n"
                "first['is_repeat'] = first['customer_id'].isin(repeaters).astype(int)\n"
                f"result = first.groupby('cohort').agg(new_customers=('customer_id', 'count'),\n"
                f"                                     repeat_within_{ndays}d=('is_repeat', 'sum')).reset_index()\n")

        def oracle(t, grain=grain, period=period, ndays=ndays, kcol=kcol):
            sale_txn = {ln["txn_id"] for ln in t["sales_lines"] if ln["line_type"] == "sale"}
            dates: dict[str, list[str]] = defaultdict(list)
            for h in t["sales_headers"]:
                if h["txn_status"] == "completed" and h["customer_id"] is not None and h["txn_id"] in sale_txn:
                    dates[h["customer_id"]].append(h["txn_date"])
            acc: dict[Any, list[int]] = {}
            for cid, ds in dates.items():
                first = min(ds)
                if grain == "fq":
                    if fiscal_year(first, FY_START) != period:
                        continue
                    k: Any = fiscal_quarter(first, FY_START)
                else:
                    if first[:4] != period:
                        continue
                    k = first[:7]
                rep = any(1 <= days_between(first, d) <= ndays for d in ds)
                a = acc.setdefault(k, [0, 0])
                a[0] += 1
                a[1] += int(rep)
            return frame([kcol, "new_customers", f"repeat_within_{ndays}d"], [[k, a, b] for k, (a, b) in sorted(acc.items())])

        per = f"FY{period} (by fiscal quarter of first purchase)" if grain == "fq" else \
            f"calendar {period} (by month of first purchase, YYYY-MM)"
        cols = f"{kcol}, new_customers, repeat_within_{ndays}d"
        texts = {
            "formal": f"Build first-purchase cohorts of loyalty customers whose first completed basket (a completed "
                      f"transaction with a sale line, over the whole history; walk-ins excluded) falls in {per}. For "
                      f"each cohort return the number of new customers and how many made another completed basket 1 to "
                      f"{ndays} days after their first purchase date: {cols}.",
            "conversational": f"For customers who first bought from us in {per}, how many were there per cohort, and "
                              f"how many came back to buy again within {ndays} days (not the same day)? Give me {cols}.",
            "abbreviated": f"cohorts {per}: new custs + repeat basket within 1-{ndays}d of first purchase; walk-ins out "
                           f"-> {cols}",
            "business_terminology": f"Acquisition cohort analysis for {per}: new-to-file customers per cohort and "
                                    f"{ndays}-day repeat-purchase count (second basket 1..{ndays} days after "
                                    f"acquisition; returns and voids don't count). Columns: {cols}.",
            "compound": f"Find each customer's first completed sale basket date across all history, keep those in "
                        f"{per}, flag whether they had another completed basket within 1..{ndays} days, then count "
                        f"customers and repeaters per cohort. Output {cols}.",
        }
        f.add(template="customer_cohort_first_purchase", task_type="customer_cohort", category="aggregation",
              difficulty="advanced", tables=["sales_headers", "sales_lines"] + (["fiscal_calendar"] if grain == "fq" else []),
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [kcol], "measures": ["new_customers", f"repeat_within_{ndays}d"],
                        "units": "customers", "currency_basis": None, "revenue_basis": None},
              rule_ids=["RET-006", "RET-008", "RET-009", "RET-014", "RET-015"],
              params={"grain": grain, "period": period, "repeat_days": ndays})


def _t_pivot(f: SpecFactory) -> None:
    inst = [("category", "sales", "GB", 2024), ("category", "units", None, 2025), ("region", "units", None, 2023),
            ("store_format", "sales", "GB", 2025), ("category", "sales", "EUR", 2024), ("category", "units", None, 2026),
            ("store_format", "units", None, 2024)]
    for dim, measure, scope, fy in inst:
        dsql = DIM_SQL[dim]
        expr = SIGNED_SQL if measure == "sales" else "CASE WHEN l.line_type = 'sale' THEN l.quantity ELSE -l.quantity END"
        zero = "0.0" if measure == "sales" else "0"
        qcols = ",\n".join(f"       SUM(CASE WHEN c.fiscal_quarter = {q} THEN {expr} ELSE {zero} END) AS q{q}"
                           for q in range(1, 5))
        sql = (f"SELECT {dsql} AS {dim},\n{qcols}\n"
               "FROM sales_lines l\nJOIN sales_headers h ON h.txn_id = l.txn_id\n"
               "JOIN stores s ON s.store_id = h.store_id\n"
               + ("JOIN products p ON p.product_id = l.product_id\n" if dim == "category" else "") +
               "JOIN fiscal_calendar c ON c.cal_date = h.txn_date\n"
               f"WHERE h.txn_status = 'completed' AND c.fiscal_year = {fy}{_sql_scope(scope)}\nGROUP BY {dsql}")
        val = SIGNED_PD if measure == "sales" else "np.where(l['line_type'] == 'sale', l['quantity'], -l['quantity'])"
        pd_ = ("h = sales_headers[sales_headers['txn_status'] == 'completed']\n" + _pd_scope(scope) +
               "h = h.merge(fiscal_calendar[['cal_date', 'fiscal_year', 'fiscal_quarter']], left_on='txn_date', right_on='cal_date')\n"
               f"h = h[h['fiscal_year'] == {fy}]\n"
               "l = sales_lines.merge(h, on='txn_id')\n" + _pd_dim_join(dim) +
               f"l['v'] = {val}\n"
               f"pv = l.pivot_table(index='{dim}', columns='fiscal_quarter', values='v', aggfunc='sum', fill_value=0)\n"
               "pv = pv.reindex(columns=[1, 2, 3, 4], fill_value=0)\n"
               "pv.columns = ['q1', 'q2', 'q3', 'q4']\n"
               "result = pv.reset_index()\n")

        def oracle(t, dim=dim, measure=measure, scope=scope, fy=fy):
            acc: dict[Any, list[float]] = {}
            for ln, h, s, p in _completed_lines(t, scope, fy=fy):
                q = fiscal_quarter(h["txn_date"], FY_START)
                sign = 1 if ln["line_type"] == "sale" else -1
                v = ret_line_net(ln) if measure == "sales" else sign * ln["quantity"]
                acc.setdefault(_dim(dim, h, s, p), [0, 0, 0, 0])[q - 1] += v
            return frame([dim, "q1", "q2", "q3", "q4"], [[k, *v] for k, v in sorted(acc.items())])

        who = SCOPES[scope]["label"] if scope else "all stores"
        what = f"net sales ({SCOPES[scope]['ccy']})" if measure == "sales" else "net units (sold minus returned)"
        w = DIM_WORD[dim]
        cols = f"{dim}, q1, q2, q3, q4"
        texts = {
            "formal": f"Produce a pivot of {what} for {who} in FY{fy}: one row per {w} and one column per fiscal "
                      f"quarter (Q1 = Feb-Apr ... Q4 = Nov-Jan, from fiscal_calendar), 0 where a quarter has no "
                      f"activity, completed transactions only. Return columns {cols}.",
            "conversational": f"Can you lay out {what} for {who} in FY{fy} with {w}s down the side and the four fiscal "
                              f"quarters across (zeros where nothing happened)? Columns: {cols}.",
            "abbreviated": f"pivot {what}, {who}, FY{fy}: rows {dim}, cols fiscal Q1..Q4 (0 fill) -> {cols}",
            "business_terminology": f"Quarterly phasing matrix for FY{fy}: {what} by {w} x fiscal quarter for {who}, "
                                    f"voids excluded, empty cells zero-filled. Columns: {cols}.",
            "ambiguous": f"Show me {what} by {w} for each quarter of the current fiscal year for {who}, quarters as "
                         f"columns. Columns: {cols}.",
            "compound": f"Attach the fiscal quarter to every completed FY{fy} transaction of {who}, compute {what} per "
                        f"line, then reshape so each {w} is a row and q1..q4 are columns (0 if empty): {cols}.",
        }
        lo, hi = fiscal_year_bounds(fy, FY_START)
        f.add(template="pivot_dimension_by_fiscal_quarter", task_type="pivot_fiscal_quarter", category="reshaping",
              difficulty="intermediate",
              tables=["sales_headers", "sales_lines", "stores", "fiscal_calendar"] + (["products"] if dim == "category" else []),
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": ["q1", "q2", "q3", "q4"],
                        "units": SCOPES[scope]["ccy"] if measure == "sales" else "units",
                        "currency_basis": SCOPES[scope]["ccy"] if measure == "sales" else None,
                        "revenue_basis": "net_sales_ex_tax" if measure == "sales" else None},
              rule_ids=["RET-006", "RET-008"] + (["RET-004", "RET-007"] if measure == "sales" else ["RET-010"]),
              params={"dim": dim, "measure": measure, "scope": scope, "fiscal_year": fy},
              context={"as_of_date": add_days(lo, 200) if fy == 2026 else add_days(lo, 300)})


def _t_txn_join(f: SpecFactory) -> None:
    inst = [("store", "ST01", "2024-02-01", "2024-03-31", "units"), ("region", "Ireland", "2023-11-01", "2023-12-31", "pay"),
            ("store", "ST03", "2025-04-01", "2025-05-31", "units"), ("region", "US East", "2024-06-01", "2024-07-31", "pay"),
            ("region", "South", "2024-01-25", "2024-02-10", "units"), ("store", "ST06", "2024-09-01", "2024-11-30", "pay"),
            ("region", "Benelux", "2025-10-01", "2025-10-31", "units")]
    for kind, val, lo, hi, extra in inst:
        filt = f"h.store_id = '{val}'" if kind == "store" else f"s.region = '{val}'"
        ex_sql = ("SUM(CASE WHEN l.line_type = 'sale' THEN l.quantity ELSE 0 END) AS sale_units"
                  if extra == "units" else "h.payment_method")
        group_extra = "" if extra == "units" else ", h.payment_method"
        sql = ("SELECT h.txn_id, h.txn_date, s.store_name, COALESCE(c.loyalty_tier, 'walk-in') AS loyalty_tier,\n"
               f"       {ex_sql},\n       SUM({SIGNED_SQL}) AS net_value\n"
               "FROM sales_headers h\nJOIN stores s ON s.store_id = h.store_id\n"
               "JOIN sales_lines l ON l.txn_id = h.txn_id\nLEFT JOIN customers c ON c.customer_id = h.customer_id\n"
               f"WHERE h.txn_status = 'completed' AND {filt} AND h.txn_date BETWEEN '{lo}' AND '{hi}'\n"
               f"GROUP BY h.txn_id, h.txn_date, s.store_name, c.loyalty_tier{group_extra}")
        pfilt = (f"h = h[h['store_id'] == '{val}']\n" if kind == "store" else
                 f"h = h[h['store_id'].isin(stores.loc[stores['region'] == '{val}', 'store_id'])]\n")
        pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
               f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
               + pfilt +
               "h = h.merge(stores[['store_id', 'store_name']], on='store_id')\n"
               "h = h.merge(customers[['customer_id', 'loyalty_tier']], on='customer_id', how='left')\n"
               "h['loyalty_tier'] = h['loyalty_tier'].fillna('walk-in')\n"
               "l = sales_lines.merge(h, on='txn_id')\n"
               f"l['net_value'] = {SIGNED_PD}\n")
        if extra == "units":
            pd_ += ("l['sale_units'] = l['quantity'].where(l['line_type'] == 'sale', 0)\n"
                    "result = l.groupby(['txn_id', 'txn_date', 'store_name', 'loyalty_tier'], as_index=False)[['sale_units', 'net_value']].sum()\n")
            cols = ["txn_id", "txn_date", "store_name", "loyalty_tier", "sale_units", "net_value"]
        else:
            pd_ += ("result = l.groupby(['txn_id', 'txn_date', 'store_name', 'loyalty_tier', 'payment_method'], as_index=False)['net_value'].sum()\n")
            cols = ["txn_id", "txn_date", "store_name", "loyalty_tier", "payment_method", "net_value"]

        def oracle(t, kind=kind, val=val, lo=lo, hi=hi, extra=extra, cols=cols):
            _, _, custs = _maps(t)
            acc: dict[str, list] = {}
            for ln, h, s, p in _completed_lines(t, None, lo, hi):
                if (h["store_id"] if kind == "store" else s["region"]) != val:
                    continue
                tier = custs[h["customer_id"]]["loyalty_tier"] if h["customer_id"] else "walk-in"
                ex = h["payment_method"] if extra == "pay" else 0
                a = acc.setdefault(h["txn_id"], [h["txn_id"], h["txn_date"], s["store_name"], tier, ex, 0.0])
                if extra == "units" and ln["line_type"] == "sale":
                    a[4] += ln["quantity"]
                a[5] += ret_line_net(ln)
            return frame(cols, list(acc.values()))

        where = f"store {val}" if kind == "store" else f"the {val} region"
        ctext = ", ".join(cols)
        extra_w = "the units on sale lines" if extra == "units" else "the payment method"
        texts = {
            "formal": f"List every completed transaction at {where} dated {lo} to {hi} with its store name, the "
                      f"customer's loyalty tier ('walk-in' when there is no customer), {extra_w} and the transaction's "
                      f"net value in local currency (sale lines positive, return lines negative, net of discounts, tax "
                      f"excluded). Return {ctext}.",
            "conversational": f"Pull the completed transactions for {where} between {lo} and {hi}: store name, loyalty "
                              f"tier (say 'walk-in' if anonymous), {extra_w} and net value. Columns: {ctext}.",
            "abbreviated": f"txn listing {where} {lo}..{hi}, completed, + store_name, tier (walk-in if null), "
                           f"{extra} , net value ex tax -> {ctext}",
            "business_terminology": f"Transaction-level audit extract for {where}, {lo} to {hi}: completed tickets "
                                    f"with store name, loyalty tier (anonymous = 'walk-in'), {extra_w} and net ticket "
                                    f"value ex-VAT after markdowns/returns. Columns: {ctext}.",
            "compound": f"Join sales_headers to stores, sales_lines and (optionally) customers; keep completed "
                        f"transactions at {where} from {lo} to {hi}; label missing customers 'walk-in'; aggregate lines "
                        f"to one row per transaction and output {ctext}.",
        }
        f.add(template="transaction_detail_join", task_type="multi_table_join_listing", category="joining",
              difficulty="intermediate", tables=["sales_headers", "sales_lines", "stores", "customers"], texts=texts,
              oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": ["txn_id"], "measures": ["net_value"], "units": "store currency",
                        "currency_basis": "local", "revenue_basis": "net_sales_ex_tax"},
              rule_ids=["RET-004", "RET-005", "RET-006", "RET-015", "RET-019"],
              params={"filter": kind, "value": val, "start": lo, "end": hi, "extra": extra})


def _t_date_window(f: SpecFactory) -> None:
    specs = [
        ("month_end", "2024", None), ("month_end", "2023", "GB"), ("month_end", "2025", "EUR"),
        ("leap_day", "2024-02-29", None), ("window", ("2023-04-29", "2023-05-01"), None),
        ("fy_boundary", ("2024-01-30", "2024-02-02"), None), ("quarter_end", 2025, None),
        ("month_end", "2022", "US"),
    ]
    for kind, param, scope in specs:
        tables = ["sales_headers"]
        if kind == "month_end":
            year = param
            sql = ("SELECT h.txn_date, COUNT(*) AS completed_txns\nFROM sales_headers h\n"
                   + ("JOIN stores s ON s.store_id = h.store_id\n" if scope else "") +
                   f"WHERE h.txn_status = 'completed' AND strftime('%Y', h.txn_date) = '{year}'{_sql_scope(scope)}\n"
                   "  AND strftime('%d', date(h.txn_date, '+1 day')) = '01'\nGROUP BY h.txn_date")
            pd_ = (f"h = sales_headers[(sales_headers['txn_status'] == 'completed') & (sales_headers['txn_date'].dt.year == {year})]\n"
                   + _pd_scope(scope) + "h = h[h['txn_date'].dt.is_month_end]\n"
                   "result = h.groupby('txn_date').size().reset_index(name='completed_txns')\n")
            cols = ["txn_date", "completed_txns"]
            if scope:
                tables.append("stores")

            def oracle(t, year=year, scope=scope, cols=cols):
                stores = {s["store_id"]: s for s in t["stores"]}
                acc: dict[str, int] = defaultdict(int)
                for h in t["sales_headers"]:
                    if h["txn_status"] != "completed" or h["txn_date"][:4] != year or not is_month_end(h["txn_date"]):
                        continue
                    if scope and stores[h["store_id"]][SCOPES[scope]["col"]] != SCOPES[scope]["val"]:
                        continue
                    acc[h["txn_date"]] += 1
                return frame(cols, sorted(acc.items()))

            who = SCOPES[scope]["label"] if scope else "all stores"
            texts = {
                "formal": f"For {who}, count completed transactions dated on the last calendar day of each month of "
                          f"{year} (28th/29th/30th/31st as applicable). Return txn_date, completed_txns for month-end "
                          f"dates that have at least one completed transaction.",
                "conversational": f"How many completed sales did {who} ring up on month-end days in {year}? Only the "
                                  f"actual last day of each month, please. Columns: txn_date, completed_txns.",
                "abbreviated": f"{who}: completed txns on month-end dates, {year} -> txn_date, completed_txns",
                "business_terminology": f"Month-end trading-day volumes for {who}, {year}: completed ticket count on "
                                        f"each calendar month-end (leap-year aware). Columns: txn_date, completed_txns.",
                "compound": f"Keep completed {year} transactions of {who}, retain only those whose date is the last day "
                            f"of its month, then count per date: txn_date, completed_txns.",
            }
            task, diff = "month_end_filter", "basic"
        elif kind == "leap_day":
            sql = ("SELECT txn_id, store_id, txn_status\nFROM sales_headers\nWHERE txn_date = '2024-02-29'")
            pd_ = "result = sales_headers.loc[sales_headers['txn_date'] == '2024-02-29', ['txn_id', 'store_id', 'txn_status']]\n"
            cols = ["txn_id", "store_id", "txn_status"]

            def oracle(t, cols=cols):
                return frame(cols, [[h["txn_id"], h["store_id"], h["txn_status"]] for h in t["sales_headers"]
                                    if h["txn_date"] == "2024-02-29"])

            texts = {
                "formal": "List all transactions dated 29 February 2024 (the leap day) regardless of status. Return "
                          "txn_id, store_id, txn_status.",
                "conversational": "Anything happen on leap day 2024? Show me every transaction from 2024-02-29, "
                                  "cancelled ones too: txn_id, store_id, txn_status.",
                "abbreviated": "txns on 2024-02-29, any status -> txn_id, store_id, txn_status",
                "business_terminology": "Leap-day (2024-02-29) ticket extract including voids: txn_id, store_id, "
                                        "txn_status.",
                "compound": "Filter sales_headers to transaction date 2024-02-29 without any status filter and output "
                            "txn_id, store_id, txn_status.",
            }
            task, diff = "leap_day_filter", "basic"
        elif kind in ("window", "fy_boundary"):
            lo, hi = param
            if kind == "window":
                sql = ("SELECT txn_id, txn_date, store_id\nFROM sales_headers\n"
                       f"WHERE txn_status = 'completed' AND txn_date BETWEEN '{lo}' AND '{hi}'")
                pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
                       f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
                       "result = h[['txn_id', 'txn_date', 'store_id']]\n")
                cols = ["txn_id", "txn_date", "store_id"]

                def oracle(t, lo=lo, hi=hi, cols=cols):
                    return frame(cols, [[h["txn_id"], h["txn_date"], h["store_id"]] for h in t["sales_headers"]
                                        if h["txn_status"] == "completed" and lo <= h["txn_date"] <= hi])

                texts = {
                    "formal": f"List completed transactions dated from {lo} to {hi} inclusive (spanning the April 30th "
                              f"month-end). Return txn_id, txn_date, store_id.",
                    "conversational": f"Show me completed transactions from {lo} through {hi}, both days included: "
                                      f"txn_id, txn_date, store_id.",
                    "abbreviated": f"completed txns {lo}..{hi} incl -> txn_id, txn_date, store_id",
                    "business_terminology": f"Month-end cut-off extract {lo} to {hi} (inclusive), completed tickets "
                                            f"only: txn_id, txn_date, store_id.",
                    "compound": f"Filter to completed status, then to dates between {lo} and {hi} inclusive, and output "
                                f"txn_id, txn_date, store_id.",
                }
                task, diff = "inclusive_date_window", "basic"
            else:
                tables.append("fiscal_calendar")
                sql = ("SELECT h.txn_id, h.txn_date, c.fiscal_year, c.fiscal_period\nFROM sales_headers h\n"
                       "JOIN fiscal_calendar c ON c.cal_date = h.txn_date\n"
                       f"WHERE h.txn_status = 'completed' AND h.txn_date BETWEEN '{lo}' AND '{hi}'")
                pd_ = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
                       f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
                       "h = h.merge(fiscal_calendar, left_on='txn_date', right_on='cal_date')\n"
                       "result = h[['txn_id', 'txn_date', 'fiscal_year', 'fiscal_period']]\n")
                cols = ["txn_id", "txn_date", "fiscal_year", "fiscal_period"]

                def oracle(t, lo=lo, hi=hi, cols=cols):
                    return frame(cols, [[h["txn_id"], h["txn_date"], fiscal_year(h["txn_date"], FY_START),
                                         fiscal_period(h["txn_date"], FY_START)] for h in t["sales_headers"]
                                        if h["txn_status"] == "completed" and lo <= h["txn_date"] <= hi])

                texts = {
                    "formal": f"List completed transactions dated {lo} to {hi} inclusive with the fiscal year and fiscal "
                              f"period each belongs to (from fiscal_calendar; the fiscal year changes on 1 February). "
                              f"Return txn_id, txn_date, fiscal_year, fiscal_period.",
                    "conversational": f"Around the fiscal year-end ({lo} to {hi}), which completed transactions fall in "
                                      f"which fiscal year and period? Columns: txn_id, txn_date, fiscal_year, "
                                      f"fiscal_period.",
                    "abbreviated": f"completed txns {lo}..{hi} + fiscal_year, fiscal_period -> txn_id, txn_date, "
                                   f"fiscal_year, fiscal_period",
                    "business_terminology": f"Year-end cut-off test ({lo} to {hi}): completed tickets tagged with fiscal "
                                            f"year/period per the retail calendar. Columns: txn_id, txn_date, "
                                            f"fiscal_year, fiscal_period.",
                    "compound": f"Filter completed transactions between {lo} and {hi}, join each to fiscal_calendar on "
                                f"its date and output txn_id, txn_date, fiscal_year, fiscal_period.",
                }
                task, diff = "fiscal_boundary_filter", "basic"
        else:  # quarter_end
            fy = param
            tables.append("fiscal_calendar")
            qe = [fiscal_quarter_bounds(fy, q, FY_START)[1] for q in range(1, 5)]
            sql = ("SELECT h.txn_date, COUNT(*) AS completed_txns\nFROM sales_headers h\n"
                   "JOIN fiscal_calendar c ON c.cal_date = h.txn_date\n"
                   f"WHERE h.txn_status = 'completed' AND c.fiscal_year = {fy}\n"
                   "  AND c.cal_date = (SELECT MAX(c2.cal_date) FROM fiscal_calendar c2\n"
                   "                    WHERE c2.fiscal_year = c.fiscal_year AND c2.fiscal_quarter = c.fiscal_quarter)\n"
                   "GROUP BY h.txn_date")
            pd_ = (f"cal = fiscal_calendar[fiscal_calendar['fiscal_year'] == {fy}]\n"
                   "qend = cal.groupby('fiscal_quarter')['cal_date'].max()\n"
                   "h = sales_headers[(sales_headers['txn_status'] == 'completed') & sales_headers['txn_date'].isin(qend)]\n"
                   "result = h.groupby('txn_date').size().reset_index(name='completed_txns')\n")
            cols = ["txn_date", "completed_txns"]

            def oracle(t, qe=tuple(qe), cols=cols):
                acc: dict[str, int] = defaultdict(int)
                for h in t["sales_headers"]:
                    if h["txn_status"] == "completed" and h["txn_date"] in qe:
                        acc[h["txn_date"]] += 1
                return frame(cols, sorted(acc.items()))

            texts = {
                "formal": f"Count completed transactions on the last day of each fiscal quarter of FY{fy} (fiscal "
                          f"quarters from fiscal_calendar). Return txn_date, completed_txns for quarter-end dates with "
                          f"at least one completed transaction.",
                "conversational": f"How busy were the fiscal quarter-end days in FY{fy}? Count completed transactions on "
                                  f"each quarter's final day: txn_date, completed_txns.",
                "abbreviated": f"FY{fy} fiscal quarter-end dates: completed txn count -> txn_date, completed_txns",
                "business_terminology": f"Quarter-end cut-off volumes for FY{fy} (retail calendar): completed tickets "
                                        f"on each fiscal quarter's closing day. Columns: txn_date, completed_txns.",
                "compound": f"Determine the last calendar date of each fiscal quarter in FY{fy} from fiscal_calendar, "
                            f"then count completed transactions dated on those days: txn_date, completed_txns.",
            }
            task, diff = "quarter_end_filter", "intermediate"
        f.add(template="date_window_filter", task_type=task, category="filtering", difficulty=diff, tables=tables,
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["RET-008", "RET-019"] + (["RET-006"] if kind != "leap_day" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind, "param": param, "scope": scope})


def _t_fx_missing(f: SpecFactory) -> None:
    inst = [("list", None, DATA_START, DATA_END), ("list", "EUR", "2023-02-01", "2024-01-31"),
            ("count", None, DATA_START, DATA_END), ("list", "USD", "2024-01-01", "2025-12-31"),
            ("count", None, "2024-02-01", "2025-12-31")]
    for kind, ccy, lo, hi in inst:
        cf = f" AND h.currency_code = '{ccy}'" if ccy else " AND h.currency_code <> 'GBP'"
        base = ("FROM sales_headers h\nLEFT JOIN fx_rates r ON r.currency_code = h.currency_code AND r.rate_date = h.txn_date\n"
                f"WHERE h.txn_status = 'completed'{cf} AND h.txn_date BETWEEN '{lo}' AND '{hi}'\n  AND r.rate_to_gbp IS NULL")
        pfx = ("h = sales_headers[(sales_headers['txn_status'] == 'completed')\n"
               f"                  & (sales_headers['txn_date'] >= '{lo}') & (sales_headers['txn_date'] <= '{hi}')]\n"
               + (f"h = h[h['currency_code'] == '{ccy}']\n" if ccy else "h = h[h['currency_code'] != 'GBP']\n") +
               "m = h.merge(fx_rates, how='left', left_on=['currency_code', 'txn_date'], right_on=['currency_code', 'rate_date'])\n"
               "m = m[m['rate_to_gbp'].isna()]\n")
        if kind == "list":
            sql = "SELECT h.txn_id, h.txn_date, h.currency_code\n" + base
            pd_ = pfx + "result = m[['txn_id', 'txn_date', 'currency_code']]\n"
            cols = ["txn_id", "txn_date", "currency_code"]
        else:
            sql = "SELECT h.currency_code, COUNT(*) AS txns_missing_rate, COUNT(DISTINCT h.txn_date) AS dates_missing\n" + base + \
                  "\nGROUP BY h.currency_code"
            pd_ = pfx + ("result = m.groupby('currency_code').agg(txns_missing_rate=('txn_id', 'count'),\n"
                         "                                       dates_missing=('txn_date', 'nunique')).reset_index()\n")
            cols = ["currency_code", "txns_missing_rate", "dates_missing"]

        def oracle(t, kind=kind, ccy=ccy, lo=lo, hi=hi, cols=cols):
            fx = _fx(t)
            miss = [h for h in t["sales_headers"] if h["txn_status"] == "completed" and lo <= h["txn_date"] <= hi
                    and h["currency_code"] != REPORTING and (ccy is None or h["currency_code"] == ccy)
                    and fx.exact(h["currency_code"], h["txn_date"]) is None]
            if kind == "list":
                return frame(cols, [[h["txn_id"], h["txn_date"], h["currency_code"]] for h in miss])
            acc: dict[str, list] = {}
            for h in miss:
                a = acc.setdefault(h["currency_code"], [0, set()])
                a[0] += 1
                a[1].add(h["txn_date"])
            return frame(cols, [[k, n, len(ds)] for k, (n, ds) in sorted(acc.items())])

        which = f"{ccy} " if ccy else "non-GBP "
        ctext = ", ".join(cols)
        if kind == "list":
            texts = {
                "formal": f"Identify completed {which}transactions dated {lo} to {hi} that cannot be converted to GBP "
                          f"because fx_rates has no row for their currency on the transaction date. Return {ctext}.",
                "conversational": f"Which completed {which}sales between {lo} and {hi} are missing an FX rate for their "
                                  f"own date? List {ctext}.",
                "abbreviated": f"completed {which}txns {lo}..{hi} with no same-day fx row -> {ctext}",
                "business_terminology": f"FX exception report: completed {which}transactions ({lo} to {hi}) lacking a "
                                        f"transaction-date fixing, to be excluded from GBP reporting. Columns: {ctext}.",
                "compound": f"Take completed {which}transactions from {lo} to {hi}, look up the fx_rates row for the same "
                            f"currency and date, and keep only those with no match: {ctext}.",
            }
        else:
            texts = {
                "formal": f"For completed non-GBP transactions dated {lo} to {hi}, count per currency the transactions "
                          f"with no fx_rates row on their transaction date and the number of distinct dates affected. "
                          f"Return {ctext}.",
                "conversational": f"How big is the FX gap problem between {lo} and {hi}? Per currency, how many completed "
                                  f"transactions lack a same-day rate and on how many different days? Columns: {ctext}.",
                "abbreviated": f"per ccy: completed non-GBP txns w/o same-day rate + distinct dates, {lo}..{hi} -> {ctext}",
                "business_terminology": f"FX coverage summary ({lo} to {hi}): unconvertible completed transactions and "
                                        f"missing fixing dates by currency. Columns: {ctext}.",
                "compound": f"Find completed non-GBP transactions in {lo}..{hi} with no exact-date fx_rates row, then "
                            f"group them by currency counting transactions and distinct dates: {ctext}.",
            }
        f.add(template="fx_missing_rate_report", task_type="fx_coverage_validation", category="validation",
              difficulty="intermediate", tables=["sales_headers", "fx_rates"], texts=texts, oracle=oracle,
              fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None, "currency_basis": None},
              rule_ids=["RET-006", "FX-001", "FX-002", "FX-004"], eval_tags=["financial_edge_case"],
              params={"kind": kind, "currency": ccy, "start": lo, "end": hi})


FEED_FX = ["clean_a", "clean_b", "quality"]
VALID_CCY = ("EUR", "GBP", "USD")


def _t_feed_cleaning(f: SpecFactory) -> None:
    kinds = ["counts", "invalid", "mismatch", "store_totals"]
    for kind in kinds:
        tables = ["pos_feed_raw"]
        if kind == "counts":
            sql = ("SELECT UPPER(TRIM(currency_code)) AS currency_code, COUNT(*) AS row_count\nFROM pos_feed_raw\n"
                   "WHERE currency_code IS NOT NULL\nGROUP BY UPPER(TRIM(currency_code))")
            pd_ = ("codes = pos_feed_raw['currency_code'].dropna().str.strip().str.upper()\n"
                   "result = codes.value_counts().rename_axis('currency_code').reset_index(name='row_count')\n")
            cols = ["currency_code", "row_count"]

            def oracle(t, cols=cols):
                acc: dict[str, int] = defaultdict(int)
                for r in t["pos_feed_raw"]:
                    if r["currency_code"] is not None:
                        acc[clean_code(r["currency_code"])] += 1
                return frame(cols, sorted(acc.items()))

            texts = {
                "formal": "Standardise pos_feed_raw.currency_code by trimming surrounding whitespace and converting to "
                          "upper case (do not lower-case), then count rows per standardised code, ignoring null codes. "
                          "Return currency_code, row_count.",
                "conversational": "The stores type currency codes any old way (' gbp', 'Eur '). Trim and upper-case them, "
                                  "then tell me how many feed rows there are per code (skip blanks/nulls): "
                                  "currency_code, row_count.",
                "abbreviated": "pos_feed_raw: UPPER(TRIM(currency_code)) counts, non-null -> currency_code, row_count",
                "business_terminology": "Reference-data hygiene on the takings feed: normalise ISO currency codes "
                                        "(trim + upper) and profile row volumes per normalised code. Columns: "
                                        "currency_code, row_count.",
                "compound": "Drop rows with a null currency_code, trim and upper-case the rest, then group and count: "
                            "currency_code, row_count.",
            }
            diff = "basic"
        elif kind == "invalid":
            sql = ("SELECT feed_row_id, currency_code AS raw_currency_code\nFROM pos_feed_raw\n"
                   f"WHERE currency_code IS NULL OR UPPER(TRIM(currency_code)) NOT IN ({', '.join(repr(c) for c in VALID_CCY)})")
            pd_ = ("std = pos_feed_raw['currency_code'].str.strip().str.upper()\n"
                   f"bad = pos_feed_raw['currency_code'].isna() | ~std.isin({list(VALID_CCY)!r})\n"
                   "result = pos_feed_raw.loc[bad, ['feed_row_id', 'currency_code']]\n")
            cols = ["feed_row_id", "raw_currency_code"]

            def oracle(t, cols=cols):
                return frame(cols, [[r["feed_row_id"], r["currency_code"]] for r in t["pos_feed_raw"]
                                    if clean_code(r["currency_code"]) not in VALID_CCY])

            texts = {
                "formal": "List pos_feed_raw rows whose currency code is null or, after trimming and upper-casing, is "
                          "not one of GBP, EUR or USD. Return feed_row_id and the raw (unmodified) currency_code.",
                "conversational": "Which takings rows have a currency code we can't use even after tidying (trim + "
                                  "upper case)? Include missing ones. Give feed_row_id and the code exactly as typed.",
                "abbreviated": "feed rows w/ null or invalid ccy after UPPER(TRIM) (valid GBP/EUR/USD) -> feed_row_id, "
                               "raw_currency_code",
                "business_terminology": "Exception list for the takings feed: currency codes failing ISO validation "
                                        "(allowed GBP/EUR/USD after standardisation) or absent. Columns: feed_row_id, "
                                        "raw_currency_code.",
                "compound": "Standardise each currency_code (trim, upper), compare with the allowed list GBP/EUR/USD, and "
                            "output feed_row_id plus the original value for rows that are null or not allowed.",
            }
            diff = "intermediate"
        elif kind == "mismatch":
            tables.append("stores")
            sql = ("SELECT f.feed_row_id, s.store_id, UPPER(TRIM(f.currency_code)) AS feed_currency, "
                   "s.currency_code AS store_currency\nFROM pos_feed_raw f\n"
                   "JOIN stores s ON s.store_id = UPPER(TRIM(f.store_code))\n"
                   "WHERE f.currency_code IS NOT NULL AND UPPER(TRIM(f.currency_code)) <> s.currency_code")
            pd_ = ("feed = pos_feed_raw.assign(store_id=pos_feed_raw['store_code'].str.strip().str.upper(),\n"
                   "                          feed_currency=pos_feed_raw['currency_code'].str.strip().str.upper())\n"
                   "m = feed.merge(stores[['store_id', 'currency_code']].rename(columns={'currency_code': 'store_currency'}),\n"
                   "               on='store_id')\n"
                   "m = m[m['feed_currency'].notna() & (m['feed_currency'] != m['store_currency'])]\n"
                   "result = m[['feed_row_id', 'store_id', 'feed_currency', 'store_currency']]\n")
            cols = ["feed_row_id", "store_id", "feed_currency", "store_currency"]

            def oracle(t, cols=cols):
                stores = {s["store_id"]: s for s in t["stores"]}
                out = []
                for r in t["pos_feed_raw"]:
                    sid, ccy = clean_code(r["store_code"]), clean_code(r["currency_code"])
                    if sid in stores and ccy is not None and ccy != stores[sid]["currency_code"]:
                        out.append([r["feed_row_id"], sid, ccy, stores[sid]["currency_code"]])
                return frame(cols, out)

            texts = {
                "formal": "Match pos_feed_raw rows to stores on the standardised store code (trimmed, upper-cased) and "
                          "report rows whose standardised currency code differs from the store's currency (ignore null "
                          "codes and unmatched stores). Return feed_row_id, store_id, feed_currency, store_currency.",
                "conversational": "After cleaning up store and currency codes (trim + caps), which feed rows declare a "
                                  "currency that isn't the store's own? Columns: feed_row_id, store_id, feed_currency, "
                                  "store_currency.",
                "abbreviated": "feed vs store ccy mismatch (std codes, inner match on store) -> feed_row_id, store_id, "
                               "feed_currency, store_currency",
                "business_terminology": "Currency-consistency control on store takings: standardised declaration "
                                        "currency vs store functional currency, exceptions only. Columns: feed_row_id, "
                                        "store_id, feed_currency, store_currency.",
                "compound": "Clean store_code and currency_code with TRIM and UPPER, join to stores on the cleaned store "
                            "code, drop null currencies, keep rows where the currencies differ, output feed_row_id, "
                            "store_id, feed_currency, store_currency.",
            }
            diff = "intermediate"
        else:
            tables.append("stores")
            sql = ("SELECT s.store_id, COUNT(*) AS valid_rows\nFROM pos_feed_raw f\n"
                   "JOIN stores s ON s.store_id = UPPER(TRIM(f.store_code))\n"
                   "WHERE UPPER(TRIM(f.currency_code)) = s.currency_code\nGROUP BY s.store_id")
            pd_ = ("feed = pos_feed_raw.assign(store_id=pos_feed_raw['store_code'].str.strip().str.upper(),\n"
                   "                          ccy=pos_feed_raw['currency_code'].str.strip().str.upper())\n"
                   "m = feed.merge(stores[['store_id', 'currency_code']], on='store_id', suffixes=('_raw', ''))\n"
                   "m = m[m['ccy'] == m['currency_code']]\n"
                   "result = m.groupby('store_id').size().reset_index(name='valid_rows')\n")
            cols = ["store_id", "valid_rows"]

            def oracle(t, cols=cols):
                stores = {s["store_id"]: s for s in t["stores"]}
                acc: dict[str, int] = defaultdict(int)
                for r in t["pos_feed_raw"]:
                    sid, ccy = clean_code(r["store_code"]), clean_code(r["currency_code"])
                    if sid in stores and ccy == stores[sid]["currency_code"]:
                        acc[sid] += 1
                return frame(cols, sorted(acc.items()))

            texts = {
                "formal": "Count, per store, the pos_feed_raw rows whose standardised store code (trimmed, upper-cased) "
                          "matches a store and whose standardised currency code equals that store's currency. Return "
                          "store_id, valid_rows (stores with no such rows are omitted).",
                "conversational": "Per store, how many takings rows are usable once you trim and upper-case the codes, "
                                  "i.e. they match a real store and carry that store's currency? store_id, valid_rows.",
                "abbreviated": "per store: feed rows w/ std store code matched + std ccy = store ccy -> store_id, "
                               "valid_rows",
                "business_terminology": "Feed acceptance count by store after code standardisation (orphan store codes "
                                        "and currency mismatches rejected). Columns: store_id, valid_rows.",
                "compound": "Standardise store_code and currency_code (trim, upper), inner-join to stores, keep rows "
                            "where the currency equals the store's, then count per store: store_id, valid_rows.",
            }
            diff = "intermediate"
        f.add(template="feed_code_standardisation", task_type="code_standardisation", category="cleaning",
              difficulty=diff, tables=tables, texts=texts, oracle=oracle, fixtures=FEED_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["RET-017"], eval_tags=["financial_edge_case"], params={"kind": kind})


_SQL_DATE_OK = ("TRIM({c}) GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' AND COALESCE(date(TRIM({c})), '') = TRIM({c})")
_SQL_AMT_OK = ("TRIM({c}) GLOB '[0-9]*' AND TRIM({c}) NOT GLOB '*[^0-9.]*'\n"
               "       AND LENGTH(TRIM({c})) - LENGTH(REPLACE(TRIM({c}), '.', '')) <= 1\n"
               "       AND TRIM({c}) NOT GLOB '*.' AND TRIM({c}) NOT GLOB '*.[0-9][0-9][0-9]*'")
_PD_VALID = ("d = pos_feed_raw['business_date'].str.strip()\n"
             "a = pos_feed_raw['takings_amount'].str.strip()\n"
             "date_ok = d.str.fullmatch(r'\\d{4}-\\d{2}-\\d{2}').fillna(False).astype(bool) & pd.to_datetime(d, format='%Y-%m-%d', errors='coerce').notna()\n"
             "amount_ok = a.str.fullmatch(r'\\d+(\\.\\d{1,2})?').fillna(False).astype(bool)\n")


def _t_feed_loading(f: SpecFactory) -> None:
    for kind in ("classify", "typed_rows", "monthly_totals", "store_issue_counts"):
        tables = ["pos_feed_raw"]
        dk, ak = _SQL_DATE_OK.format(c="business_date"), _SQL_AMT_OK.format(c="takings_amount")
        if kind == "classify":
            sql = ("SELECT issue, COUNT(*) AS row_count FROM (\n  SELECT CASE\n"
                   "    WHEN business_date IS NULL THEN 'missing_date'\n"
                   f"    WHEN NOT ({dk}) THEN 'invalid_date'\n"
                   "    WHEN takings_amount IS NULL THEN 'missing_amount'\n"
                   f"    WHEN NOT ({ak}) THEN 'invalid_amount'\n"
                   "    ELSE 'ok' END AS issue\n  FROM pos_feed_raw\n) x\nGROUP BY issue")
            pd_ = (_PD_VALID +
                   "issue = np.select([d.isna(), ~date_ok, a.isna(), ~amount_ok],\n"
                   "                  ['missing_date', 'invalid_date', 'missing_amount', 'invalid_amount'], default='ok')\n"
                   "result = pd.Series(issue).value_counts().rename_axis('issue').reset_index(name='row_count')\n")
            cols = ["issue", "row_count"]

            def oracle(t, cols=cols):
                acc: dict[str, int] = defaultdict(int)
                for r in t["pos_feed_raw"]:
                    acc[_feed_issue(r)] += 1
                return frame(cols, sorted(acc.items()))

            texts = {
                "formal": "Classify every pos_feed_raw row by its first failing check, in this order: business_date "
                          "null ('missing_date'), business_date not a valid YYYY-MM-DD calendar date after trimming "
                          "('invalid_date'), takings_amount null ('missing_amount'), takings_amount not digits with an "
                          "optional '.' and 1-2 decimals after trimming ('invalid_amount'), otherwise 'ok'. Return issue, "
                          "row_count.",
                "conversational": "Before we load the takings file, how many rows are fine and how many have a missing "
                                  "or bad date, or a missing or badly formatted amount? Check the date first, then the "
                                  "amount (trim spaces; dates must be real YYYY-MM-DD; amounts plain digits with up to 2 "
                                  "decimals). Columns: issue, row_count.",
                "abbreviated": "feed load check, first failure wins (date null/invalid, then amount null/invalid, else "
                               "ok) -> issue, row_count",
                "business_terminology": "Pre-load validation profile of the takings feed: rows bucketed as missing_date, "
                                        "invalid_date (non-ISO or impossible date), missing_amount, invalid_amount "
                                        "(signs, symbols, separators, >2dp) or ok. Columns: issue, row_count.",
                "compound": "Trim business_date and takings_amount; test the date (null, then ISO calendar validity), "
                            "then the amount (null, then the digits[.dd] pattern); assign the first failure or 'ok'; "
                            "count rows per label: issue, row_count.",
            }
            diff = "intermediate"
        elif kind == "typed_rows":
            sql = ("SELECT feed_row_id, UPPER(TRIM(store_code)) AS store_id, TRIM(business_date) AS business_date,\n"
                   "       CAST(TRIM(takings_amount) AS REAL) AS takings_amount\nFROM pos_feed_raw\n"
                   f"WHERE business_date IS NOT NULL AND takings_amount IS NOT NULL\n  AND {dk}\n  AND {ak}")
            pd_ = (_PD_VALID +
                   "ok = date_ok & amount_ok\n"
                   "result = pd.DataFrame({'feed_row_id': pos_feed_raw['feed_row_id'],\n"
                   "                       'store_id': pos_feed_raw['store_code'].str.strip().str.upper(),\n"
                   "                       'business_date': pd.to_datetime(d, format='%Y-%m-%d', errors='coerce'),\n"
                   "                       'takings_amount': pd.to_numeric(a, errors='coerce')})[ok]\n")
            cols = ["feed_row_id", "store_id", "business_date", "takings_amount"]

            def oracle(t, cols=cols):
                return frame(cols, [[r["feed_row_id"], clean_code(r["store_code"]), r["business_date"].strip(),
                                     float(r["takings_amount"].strip())] for r in t["pos_feed_raw"]
                                    if _feed_issue(r) == "ok"])

            texts = {
                "formal": "Load the valid rows of pos_feed_raw as typed values: keep rows whose trimmed business_date is "
                          "a real YYYY-MM-DD date and whose trimmed takings_amount is digits with an optional '.' and 1-2 "
                          "decimals; return feed_row_id, store_id (store_code trimmed and upper-cased), business_date "
                          "as a date and takings_amount as a number.",
                "conversational": "Give me the usable takings rows as proper types: feed_row_id, cleaned store_id, the "
                                  "date as a real date and the amount as a number. Skip anything whose date or amount "
                                  "doesn't pass validation.",
                "abbreviated": "typed load of valid feed rows (ISO date, digits[.dd] amount) -> feed_row_id, store_id "
                               "(UPPER TRIM), business_date (date), takings_amount (num)",
                "business_terminology": "Staging-to-typed promotion of the takings feed: accepted rows only, with "
                                        "standardised store code, ISO business date and numeric takings. Columns: "
                                        "feed_row_id, store_id, business_date, takings_amount.",
                "compound": "Validate dates and amounts after trimming, discard failures, convert the date text to a "
                            "date and the amount text to a number, standardise store_code, and output feed_row_id, "
                            "store_id, business_date, takings_amount.",
            }
            diff = "intermediate"
        elif kind == "monthly_totals":
            tables.append("stores")
            sql = ("SELECT substr(TRIM(f.business_date), 1, 7) AS business_month, s.currency_code,\n"
                   "       SUM(CAST(TRIM(f.takings_amount) AS REAL)) AS declared_takings\nFROM pos_feed_raw f\n"
                   "JOIN stores s ON s.store_id = UPPER(TRIM(f.store_code))\n"
                   "WHERE f.business_date IS NOT NULL AND f.takings_amount IS NOT NULL\n"
                   f"  AND {_SQL_DATE_OK.format(c='f.business_date')}\n  AND {_SQL_AMT_OK.format(c='f.takings_amount')}\n"
                   "  AND substr(TRIM(f.business_date), 1, 4) = '2025'\n"
                   "GROUP BY substr(TRIM(f.business_date), 1, 7), s.currency_code")
            pd_ = (_PD_VALID +
                   "feed = pos_feed_raw.assign(store_id=pos_feed_raw['store_code'].str.strip().str.upper(),\n"
                   "                          bdate=pd.to_datetime(d, format='%Y-%m-%d', errors='coerce'),\n"
                   "                          amount=pd.to_numeric(a, errors='coerce'))[date_ok & amount_ok]\n"
                   "feed = feed[feed['bdate'].dt.year == 2025]\n"
                   "m = feed.merge(stores[['store_id', 'currency_code']], on='store_id', suffixes=('_raw', ''))\n"
                   "m['business_month'] = m['bdate'].dt.strftime('%Y-%m')\n"
                   "result = m.groupby(['business_month', 'currency_code'], as_index=False)['amount'].sum()\n")
            cols = ["business_month", "currency_code", "declared_takings"]

            def oracle(t, cols=cols):
                stores = {s["store_id"]: s for s in t["stores"]}
                acc: dict[tuple, float] = defaultdict(float)
                for r in t["pos_feed_raw"]:
                    sid = clean_code(r["store_code"])
                    if _feed_issue(r) != "ok" or sid not in stores or not r["business_date"].strip().startswith("2025"):
                        continue
                    acc[(r["business_date"].strip()[:7], stores[sid]["currency_code"])] += float(r["takings_amount"].strip())
                return frame(cols, [[m, c, v] for (m, c), v in sorted(acc.items())])

            texts = {
                "formal": "Total the validly formatted 2025 takings in pos_feed_raw by business month (YYYY-MM) and store "
                          "currency (from stores, matched on the trimmed upper-cased store code; unmatched rows dropped). "
                          "A row is valid when its trimmed date is a real YYYY-MM-DD date and its trimmed amount is "
                          "digits with up to 2 decimals. Return business_month, currency_code, declared_takings.",
                "conversational": "For 2025, how much takings did stores declare per month, split by store currency? "
                                  "Only count rows with a valid date and amount and a store code we recognise (after "
                                  "trim + caps). Columns: business_month, currency_code, declared_takings.",
                "abbreviated": "2025 valid feed rows, matched store, sum amount by month + store ccy -> business_month, "
                               "currency_code, declared_takings",
                "business_terminology": "Declared-takings summary for 2025 from accepted feed rows: monthly totals by "
                                        "functional currency of the store (never mixing currencies). Columns: "
                                        "business_month, currency_code, declared_takings.",
                "compound": "Validate and type the feed rows, keep 2025 dates, attach each row's store currency via the "
                            "standardised store code, then sum amounts by month and currency: business_month, "
                            "currency_code, declared_takings.",
            }
            diff = "advanced"
        else:
            sql = ("SELECT UPPER(TRIM(store_code)) AS store_code, COUNT(*) AS rows_total,\n"
                   f"       SUM(CASE WHEN business_date IS NOT NULL AND takings_amount IS NOT NULL\n"
                   f"                 AND {dk}\n                 AND {ak}\n"
                   "            THEN 0 ELSE 1 END) AS rows_rejected\nFROM pos_feed_raw\n"
                   "WHERE store_code IS NOT NULL\nGROUP BY UPPER(TRIM(store_code))")
            pd_ = (_PD_VALID +
                   "feed = pos_feed_raw.assign(store_code=pos_feed_raw['store_code'].str.strip().str.upper(),\n"
                   "                          rejected=(~(date_ok & amount_ok)).astype(int))\n"
                   "feed = feed[feed['store_code'].notna()]\n"
                   "result = feed.groupby('store_code').agg(rows_total=('feed_row_id', 'count'),\n"
                   "                                       rows_rejected=('rejected', 'sum')).reset_index()\n")
            cols = ["store_code", "rows_total", "rows_rejected"]

            def oracle(t, cols=cols):
                acc: dict[str, list[int]] = {}
                for r in t["pos_feed_raw"]:
                    if r["store_code"] is None:
                        continue
                    a = acc.setdefault(clean_code(r["store_code"]), [0, 0])
                    a[0] += 1
                    a[1] += int(_feed_issue(r) != "ok")
                return frame(cols, [[k, a, b] for k, (a, b) in sorted(acc.items())])

            texts = {
                "formal": "For each standardised store code in pos_feed_raw (trimmed, upper-cased; null codes ignored), "
                          "count the rows and the rows that fail date or amount validation (date must be a real "
                          "YYYY-MM-DD after trimming, amount digits with up to 2 decimals). Return store_code, "
                          "rows_total, rows_rejected.",
                "conversational": "Which stores send us the messiest takings files? Per cleaned store code, give the total "
                                  "rows and how many would be rejected for a bad or missing date or amount: store_code, "
                                  "rows_total, rows_rejected.",
                "abbreviated": "per UPPER(TRIM(store_code)): rows, rows failing date/amount checks -> store_code, "
                               "rows_total, rows_rejected",
                "business_terminology": "Feed quality scorecard by submitting store (standardised code): volume and "
                                        "rejection count under the date/amount load rules. Columns: store_code, "
                                        "rows_total, rows_rejected.",
                "compound": "Standardise store_code, drop null codes, flag rows failing either the ISO-date or the "
                            "amount-format check, then count totals and flags per code: store_code, rows_total, "
                            "rows_rejected.",
            }
            diff = "intermediate"
        f.add(template="feed_parse_and_validate", task_type="text_to_typed_loading", category="loading",
              difficulty=diff, tables=tables, texts=texts, oracle=oracle, fixtures=FEED_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["RET-017", "RET-018"], eval_tags=["financial_edge_case"], params={"kind": kind},
              context={"definitions": {"feed issue": (
                  "the first failing check, in this order: business_date null ('missing_date'), business_date not a "
                  "valid YYYY-MM-DD calendar date after trimming ('invalid_date'), takings_amount null "
                  "('missing_amount'), takings_amount not digits with an optional '.' and 1-2 decimals after trimming "
                  "('invalid_amount'), otherwise 'ok'")}})


def _feed_issue(r: dict[str, Any]) -> str:
    if r["business_date"] is None:
        return "missing_date"
    if not valid_iso_date_text(r["business_date"]):
        return "invalid_date"
    if r["takings_amount"] is None:
        return "missing_amount"
    if not valid_amount_text(r["takings_amount"]):
        return "invalid_amount"
    return "ok"


def build_specs(fixtures: dict[str, Fixture], rng: random.Random):
    f = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, BASE_CONTEXT, RULES)
    for builder in (_t_net_sales_by_dimension, _t_net_sales_gbp, _t_fx_asof, _t_gross_margin, _t_yoy, _t_top_n,
                    _t_basket, _t_returns_rate, _t_cohort, _t_pivot, _t_txn_join, _t_date_window, _t_fx_missing,
                    _t_feed_cleaning, _t_feed_loading):
        builder(f)
    for s in f.specs:
        s.fixtures = [x if x.startswith(DB_ID + "__") else f"{DB_ID}__{x}" for x in s.fixtures]
        missing = [x for x in s.fixtures if x not in fixtures]
        if missing:
            raise ValueError(f"{s.family_id}: unknown fixtures {missing}")
    return f.specs
