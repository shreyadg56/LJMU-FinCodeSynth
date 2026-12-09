"""``ecommerce_orders`` – a European online retailer (deliberately different naming conventions).

PascalCase tables and columns (``SalesOrder.OrderID``, ``OrderLine.UnitPrice`` …) so that it can be
held out as an *unseen schema* relative to ``retail_pos``. Reporting currency EUR; amounts are in the
order currency (EUR, GBP, USD, SEK) and convert with **monthly average** rates (``FxMonthlyRate``,
explicit rate-1 rows for EUR). Orders move through placed / shipped / delivered / cancelled /
refunded; refunds can be partial or rejected; payments can fail, be split across tenders and carry
processor fees; orders can ship in more than one parcel. Data window 2023-01-01..2025-06-30
(extraction date 2025-06-30, the date statuses refer to).
"""
from __future__ import annotations

import datetime as dt
import random
from collections import defaultdict
from typing import Any

from ...tasks.fixtures import Column, Fixture, Table
from ._retail_acc_common import (
    FX_RULES, FxBook, SpecFactory, add_days, clean_code, col_amount, col_attr, col_code, col_date, col_id,
    col_int, col_rate, days_between, frame, iso, parse_date, r2,
)

DB_ID = "ecommerce_orders"
DOMAIN = "retail"
DBCODE = "ECOM"
REPORTING = "EUR"
DATA_START, DATA_END = "2023-01-01", "2025-06-30"
EXTRACT = DATA_END

RULES: dict[str, dict[str, Any]] = {
    "ECO-001": {"term": "order total", "definition": "Amount charged to the customer = SUM(Qty * UnitPrice - LineDiscount "
                "+ LineTax) over the order's lines + SalesOrder.ShippingFee, in the order currency.",
                "applies_to": [], "source": "e-commerce billing policy (synthetic)"},
    "ECO-002": {"term": "merchandise value", "definition": "Tax-exclusive merchandise revenue of an order = SUM(Qty * "
                "UnitPrice - LineDiscount); shipping fees and LineTax are not merchandise revenue.",
                "applies_to": [], "source": "IFRS 15 / e-commerce revenue policy (synthetic)"},
    "ECO-003": {"term": "cancelled orders", "definition": "OrderStatus = 'cancelled' orders never generate revenue: they "
                "are excluded from merchandise value, AOV, units, spend and order counts (any money taken must be "
                "refunded in full).", "applies_to": [], "source": "e-commerce revenue policy"},
    "ECO-004": {"term": "processed refunds", "definition": "Only Refund rows with RefundStatus = 'processed' count; "
                "refund total = MerchandiseAmount + TaxAmount + ShippingAmount; rejected refunds are ignored.",
                "applies_to": [], "source": "e-commerce refund policy"},
    "ECO-005": {"term": "net merchandise revenue (period view)", "definition": "Merchandise value of non-cancelled orders "
                "dated in the period (by OrderDate) minus processed refunds' MerchandiseAmount dated in the period (by "
                "RefundDate) on non-cancelled orders; refunds of cancelled orders are reversals of cash, not revenue.",
                "applies_to": [], "source": "e-commerce revenue policy"},
    "ECO-006": {"term": "captured cash", "definition": "SUM(Payment.Amount) where PaymentStatus = 'captured'; failed "
                "attempts carry no money and no fee.", "applies_to": [], "source": "payments policy"},
    "ECO-007": {"term": "order cash reconciliation", "definition": "Non-cancelled order: captured cash must equal the "
                "order total (ECO-001). Cancelled order: captured cash minus processed refund totals must be 0. Any "
                "order: processed refund totals must not exceed captured cash. Differences are tested at cent precision "
                "(|difference| >= 0.005).", "applies_to": [], "source": "finance controls (synthetic)"},
    "ECO-008": {"term": "processor fee rate", "definition": "Fee rate = SUM(ProcessorFee) / SUM(Amount) over captured "
                "payments of the group (a ratio of sums; never an average of per-payment rates).",
                "applies_to": [], "source": "payments KPI glossary"},
    "ECO-009": {"term": "fulfilment lead time", "definition": "Lead time = ShipDate of the order's first shipment (earliest "
                "ShipDate; Carrier taken from that shipment, lowest ShipmentID on ties) minus OrderDate, in days. "
                "Delivery time uses the latest DeliveredDate and only orders whose every shipment is delivered.",
                "applies_to": [], "source": "logistics KPI glossary"},
    "ECO-010": {"term": "average order value", "definition": "AOV = merchandise value (ECO-002) of non-cancelled orders / "
                "number of those orders.", "applies_to": [], "source": "e-commerce KPI glossary"},
    "ECO-011": {"term": "duplicate capture", "definition": "Two or more captured Payment rows with the same OrderID, "
                "PaymentMethod, Amount and PaymentDate are a suspected duplicate capture.",
                "applies_to": [], "source": "payments controls (synthetic)"},
    "ECO-012": {"term": "currency code standardisation", "definition": "SalesOrder.CurrencyCode is standardised by "
                "trimming whitespace and upper-casing (never lower-casing); a standardised code is valid only if it "
                "exists in Currency.CurrencyCode.", "applies_to": [], "source": "data quality policy (synthetic)"},
    "ECO-013": {"term": "single-currency aggregation", "definition": "Order-currency amounts are aggregated only within "
                "one CurrencyCode, or after conversion to EUR (FX-010).", "applies_to": [], "source": "FinCodeSynth v2"},
    "ECO-014": {"term": "customer net spend (cohort-of-orders view)", "definition": "Merchandise value of a customer's "
                "non-cancelled orders placed in the window minus processed refunds' MerchandiseAmount on those same "
                "orders, whatever the refund date.", "applies_to": [], "source": "CRM policy (synthetic)"},
    "ECO-015": {"term": "extraction date", "definition": "The data was extracted on 2025-06-30; OrderStatus and "
                "undelivered shipments describe the position on that date.", "applies_to": [], "source": "FinCodeSynth v2"},
    "ECO-016": {"term": "completeness and orphan checks", "definition": "A null count is the number of rows whose value "
                "is NULL. An orphan row is a child row whose foreign key value has no matching parent row.",
                "applies_to": [], "source": "data quality policy (synthetic)"},
    "ECO-017": {"term": "calendar periods", "definition": "Reporting periods are calendar months/quarters (fiscal year "
                "= calendar year); date windows include both ends.", "applies_to": [], "source": "FinCodeSynth v2"},
    "FX-003": FX_RULES["FX-003"], "FX-004": FX_RULES["FX-004"], "FX-010": FX_RULES["FX-010"],
}

BASE_CONTEXT = {
    "reporting_currency": REPORTING,
    "fiscal_year_start_month": 1,
    "extraction_date": EXTRACT,
    "revenue_basis": "merchandise value = SUM(Qty*UnitPrice - LineDiscount); tax and shipping excluded; cancelled "
                     "orders excluded; processed refunds only",
    "fx_policy": "FxMonthlyRate.EurPerUnit = EUR per 1 unit, keyed by RateMonth 'YYYY-MM' of the order date; EUR has "
                 "rate-1 rows; a missing month/currency rate excludes the order (reported)",
    "data_window": f"{DATA_START} to {DATA_END}",
}

COUNTRIES = {"DE": "EUR", "FR": "EUR", "NL": "EUR", "ES": "EUR", "IT": "EUR", "GB": "GBP", "US": "USD", "SE": "SEK"}
VAT = {"DE": 0.19, "FR": 0.20, "NL": 0.21, "ES": 0.21, "IT": 0.22, "GB": 0.20, "US": 0.0, "SE": 0.25}
LOCAL_PER_EUR = {"EUR": 1.0, "GBP": 0.86, "USD": 1.09, "SEK": 11.4}
CARRIERS = {"DE": ("DHL", "UPS"), "FR": ("DHL", "UPS"), "NL": ("PostNL", "DHL"), "ES": ("DHL", "UPS"),
            "IT": ("DHL", "UPS"), "GB": ("Royal Mail", "UPS"), "US": ("USPS", "UPS"), "SE": ("PostNord", "DHL")}
CATS = {"Footwear": (40, 180), "Outerwear": (60, 320), "Accessories": (10, 90), "Homeware": (8, 120),
        "Kidswear": (12, 70)}
TITLES = {"Footwear": ["Trail Runner", "Leather Chelsea Boot", "Canvas Sneaker", "Wool Slipper", "Hiking Boot"],
          "Outerwear": ["Down Parka", "Waxed Jacket", "Softshell Coat", "Rain Mac", "Quilted Liner"],
          "Accessories": ["Knit Beanie", "Leather Wallet", "Canvas Tote", "Sunglasses", "Silk Scarf"],
          "Homeware": ["Linen Cushion", "Stoneware Bowl", "Wool Throw", "Oak Tray", "Glass Carafe"],
          "Kidswear": ["Fleece Hoodie", "Rain Boots", "Puffer Vest", "Cotton Pyjamas", "Denim Dungarees"]}
BRANDS = ["Fjell", "Noord", "Atelier 9", "Caldera", "Brisa", "Holm"]
FEES = {"card": (0.014, 0.25), "paypal": (0.029, 0.35), "klarna": (0.0329, 0.0), "gift_card": (0.0, 0.0)}
STATUSES = ("placed", "shipped", "delivered", "cancelled", "refunded")


# ======================================================================================= schema
def _tables() -> dict[str, Table]:
    cur = Table("Currency", [
        col_id("CurrencyCode", "ISO 4217 code", pk=True),
        col_attr("CurrencyName", "Currency name"),
        col_int("MinorUnits", "Decimal places of the currency", additivity="attribute"),
        col_attr("IsReportingCurrency", "True for EUR (group reporting currency)", type_="boolean"),
    ], description="Currencies accepted by the shop.")
    fx = Table("FxMonthlyRate", [
        Column("RateMonth", "text", "Calendar month YYYY-MM", nullable=False, additivity="attribute"),
        col_code("CurrencyCode", "Currency", fk="Currency.CurrencyCode"),
        col_rate("EurPerUnit", "Monthly average EUR per 1 unit of CurrencyCode (EUR rows = 1)", "EUR per unit"),
    ], description="Monthly average conversion rates to EUR.", primary_key=("RateMonth", "CurrencyCode"))
    cust = Table("Customer", [
        col_id("CustomerID", "Customer account", pk=True),
        col_attr("CountryCode", "Shipping country (ISO 3166-1 alpha-2)", tuple(COUNTRIES)),
        col_attr("Segment", "consumer or business; NULL for some legacy accounts", ("consumer", "business"), nullable=True),
        col_date("RegisteredOn", "Account registration date; NULL for legacy accounts migrated without it", nullable=True),
        col_attr("MarketingOptIn", "E-mail marketing consent", type_="boolean"),
    ], description="Customer accounts (no guest checkout).")
    prod = Table("Product", [
        col_id("SKU", "Stock keeping unit", pk=True),
        col_attr("Title", "Product title"),
        col_attr("Category", "Merchandise category", tuple(CATS)),
        col_attr("Brand", "Brand"),
    ], description="Catalogue.")
    so = Table("SalesOrder", [
        col_id("OrderID", "Order number", pk=True),
        col_id("CustomerID", "Ordering customer", fk="Customer.CustomerID"),
        col_date("OrderDate", "Date the order was placed"),
        col_attr("OrderStatus", "Status at extraction (2025-06-30)", STATUSES),
        col_code("CurrencyCode", "Order currency (ISO 4217); all order amounts are in it", fk="Currency.CurrencyCode"),
        col_attr("SalesChannel", "web, app or marketplace", ("web", "app", "marketplace"), nullable=True),
        col_amount("ShippingFee", "Shipping charged to the customer (order currency)"),
        col_attr("PromoCode", "Promotion code used, NULL if none", nullable=True),
    ], description="Order headers.")
    ol = Table("OrderLine", [
        col_id("OrderID", "Order", fk="SalesOrder.OrderID"),
        col_int("LineNumber", "Line number", additivity="identifier"),
        col_id("SKU", "Product", fk="Product.SKU"),
        col_int("Qty", "Units ordered", unit="units"),
        col_amount("UnitPrice", "Tax-exclusive unit price in order currency; non-additive", additivity="non_additive"),
        col_amount("LineDiscount", "Discount on the line (order currency, >= 0)"),
        col_amount("LineTax", "VAT on the line (order currency); not revenue"),
    ], description="Order lines.", primary_key=("OrderID", "LineNumber"))
    pay = Table("Payment", [
        col_id("PaymentID", "Payment attempt", pk=True),
        col_id("OrderID", "Order paid", fk="SalesOrder.OrderID"),
        col_date("PaymentDate", "Date of the attempt"),
        col_attr("PaymentMethod", "Tender", tuple(FEES)),
        col_attr("PaymentStatus", "captured (money taken) or failed", ("captured", "failed")),
        col_amount("Amount", "Amount attempted / captured in order currency"),
        col_amount("ProcessorFee", "Fee charged by the payment processor (order currency); 0 when failed"),
    ], description="Payment attempts; an order may have several (split tender, retries).")
    ref = Table("Refund", [
        col_id("RefundID", "Refund", pk=True),
        col_id("OrderID", "Order refunded", fk="SalesOrder.OrderID"),
        col_date("RefundDate", "Date the refund was paid or rejected"),
        col_attr("RefundStatus", "processed or rejected", ("processed", "rejected")),
        col_amount("MerchandiseAmount", "Refunded merchandise value (tax-exclusive, order currency)"),
        col_amount("TaxAmount", "Refunded VAT (order currency)"),
        col_amount("ShippingAmount", "Refunded shipping fee (order currency)"),
        col_attr("Reason", "Refund reason", ("cancelled_by_customer", "returned", "damaged", "late_delivery", "goodwill")),
    ], description="Refunds (full or partial).")
    shp = Table("Shipment", [
        col_id("ShipmentID", "Parcel", pk=True),
        col_id("OrderID", "Order", fk="SalesOrder.OrderID"),
        col_attr("Carrier", "Carrier", ("DHL", "UPS", "PostNL", "Royal Mail", "USPS", "PostNord")),
        col_date("ShipDate", "Date handed to the carrier"),
        col_date("DeliveredDate", "Proof-of-delivery date; NULL while in transit", nullable=True),
    ], description="Parcels; an order can ship in several parcels.")
    return {t.name: t for t in (cur, fx, cust, prod, so, ol, pay, ref, shp)}


# ============================================================================= data generation
def _months(lo: str, hi: str) -> list[str]:
    out, y, m = [], int(lo[:4]), int(lo[5:7])
    while f"{y:04d}-{m:02d}" <= hi[:7]:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _fx_rows(rng: random.Random, gaps: set[tuple[str, str]]) -> list[dict[str, Any]]:
    rows = []
    for ccy in ("EUR", "GBP", "SEK", "USD"):
        lvl = 1.0 / LOCAL_PER_EUR[ccy]
        for m in _months(DATA_START, DATA_END):
            if ccy != "EUR":
                lvl *= 1 + rng.gauss(0, 0.012)
            if (m, ccy) in gaps:
                continue
            rows.append({"RateMonth": m, "CurrencyCode": ccy, "EurPerUnit": 1.0 if ccy == "EUR" else round(lvl, 6)})
    return rows


CURRENCY_ROWS = [
    {"CurrencyCode": "EUR", "CurrencyName": "Euro", "MinorUnits": 2, "IsReportingCurrency": True},
    {"CurrencyCode": "GBP", "CurrencyName": "Pound sterling", "MinorUnits": 2, "IsReportingCurrency": False},
    {"CurrencyCode": "SEK", "CurrencyName": "Swedish krona", "MinorUnits": 2, "IsReportingCurrency": False},
    {"CurrencyCode": "USD", "CurrencyName": "US dollar", "MinorUnits": 2, "IsReportingCurrency": False},
]


class _Shop:
    def __init__(self, rng: random.Random, n_customers: int, n_products: int, base_rate: float,
                 channel_w: tuple[float, float, float], country_w: dict[str, float]):
        self.rng = rng
        self.base_rate = base_rate
        self.channel_w = channel_w
        self.customers = []
        countries = list(COUNTRIES)
        for i in range(1, n_customers + 1):
            legacy = rng.random() < 0.03
            reg = None if legacy else add_days("2019-01-01", rng.randint(0, days_between("2019-01-01", "2025-05-31")))
            self.customers.append({
                "CustomerID": f"CU{100000 + i * 7}", "CountryCode": rng.choices(countries, [country_w[c] for c in countries])[0],
                "Segment": None if rng.random() < 0.02 else rng.choices(["consumer", "business"], [86, 14])[0],
                "RegisteredOn": reg, "MarketingOptIn": rng.random() < 0.4})
        self.products = []
        cats = list(CATS)
        for i in range(1, n_products + 1):
            cat = cats[(i - 1) % len(cats)]
            lo, hi = CATS[cat]
            self.products.append({"SKU": f"SKU-{10000 + i * 13}", "Title": f"{rng.choice(BRANDS)} {rng.choice(TITLES[cat])}",
                                  "Category": cat, "Brand": rng.choice(BRANDS), "_eur": r2(rng.uniform(lo, hi))})
        self.orders: list[dict] = []
        self.lines: list[dict] = []
        self.payments: list[dict] = []
        self.refunds: list[dict] = []
        self.shipments: list[dict] = []

    def _customer(self, d: str) -> dict:
        while True:
            c = self.rng.choice(self.customers)
            if c["RegisteredOn"] is None or c["RegisteredOn"] <= d:
                return c

    def _pay(self, oid: str, d: str, method: str, amount: float, status: str = "captured") -> None:
        pct, fixed = FEES[method]
        self.payments.append({"OrderID": oid, "PaymentDate": d, "PaymentMethod": method, "PaymentStatus": status,
                              "Amount": r2(amount), "ProcessorFee": r2(amount * pct + fixed) if status == "captured" else 0.0})

    def _refund(self, oid: str, d: str, merch: float, tax: float, ship: float, reason: str,
                status: str = "processed") -> None:
        self.refunds.append({"OrderID": oid, "RefundDate": d, "RefundStatus": status, "MerchandiseAmount": r2(merch),
                             "TaxAmount": r2(tax), "ShippingAmount": r2(ship), "Reason": reason})

    def order(self, d: str, cust: dict, *, oid: str | None = None, forced: dict | None = None) -> dict:
        rng = self.rng
        forced = forced or {}
        ccy = COUNTRIES[cust["CountryCode"]]
        fac = LOCAL_PER_EUR[ccy] * (1 + 0.02 * days_between(DATA_START, d) / 365.25)
        oid = oid or f"_tmp{len(self.orders)}"
        lines = []
        promo = forced.get("PromoCode", rng.choice(["WELCOME10", "SPRING15", "BLACKFRIDAY", "VIP20"])
                           if rng.random() < 0.15 else None)
        for k in range(1, forced.get("n_lines", rng.choice([1, 1, 1, 2, 2, 3])) + 1):
            p = rng.choice(self.products)
            qty = rng.choice([1, 1, 1, 2])
            price = r2(p["_eur"] * fac)
            disc = r2(qty * price * rng.uniform(0.1, 0.25)) if (promo or rng.random() < 0.12) else 0.0
            lines.append({"OrderID": oid, "LineNumber": k, "SKU": p["SKU"], "Qty": qty, "UnitPrice": price,
                          "LineDiscount": disc, "LineTax": r2((qty * price - disc) * VAT[cust["CountryCode"]])})
        merch = sum(x["Qty"] * x["UnitPrice"] - x["LineDiscount"] for x in lines)
        tax = sum(x["LineTax"] for x in lines)
        ship_fee = 0.0 if merch >= 60 * LOCAL_PER_EUR[ccy] else r2(4.95 * LOCAL_PER_EUR[ccy])
        total = r2(merch + tax + ship_fee)
        channel = forced.get("SalesChannel", rng.choices(["web", "app", "marketplace"], self.channel_w)[0])
        o = {"OrderID": oid, "CustomerID": cust["CustomerID"], "OrderDate": d, "OrderStatus": "placed",
             "CurrencyCode": ccy, "SalesChannel": channel, "ShippingFee": ship_fee, "PromoCode": promo,
             "_total": total, "_merch": merch, "_tax": tax, "_country": cust["CountryCode"]}
        self.orders.append(o)
        self.lines.extend(lines)
        if forced.get("manual"):
            return o
        method = rng.choices(list(FEES), [55, 25, 15, 5])[0]
        if rng.random() < 0.05:
            o["OrderStatus"] = "cancelled"
            if rng.random() < 0.5:
                self._pay(oid, d, "card", total, "failed")
            else:
                self._pay(oid, d, method, total)
                self._refund(oid, min(add_days(d, rng.randint(0, 2)), EXTRACT), merch, tax, ship_fee,
                             "cancelled_by_customer")
            return o
        pay_d = min(add_days(d, 1), EXTRACT) if method == "klarna" else d
        if rng.random() < 0.04:
            self._pay(oid, d, "card", total, "failed")
            method = "paypal"
        if rng.random() < 0.06 and total > 20:
            gc = r2(total * 0.3)
            self._pay(oid, d, "gift_card", gc)
            self._pay(oid, pay_d, "card", total - gc)
        else:
            self._pay(oid, pay_d, method, total)
        lead = rng.randint(1, 6) if channel == "marketplace" else rng.choice([0, 1, 1, 1, 2, 2, 3, 4])
        ship_d = add_days(d, lead)
        if ship_d > EXTRACT:
            return o
        carriers = CARRIERS[cust["CountryCode"]]
        parcels = 2 if len(lines) > 1 and rng.random() < 0.12 else 1
        delivered_all = True
        for k in range(parcels):
            sd = ship_d if k == 0 else add_days(ship_d, rng.randint(1, 3))
            if sd > EXTRACT:
                delivered_all = False
                continue
            dd = add_days(sd, rng.randint(1, 5) + (2 if cust["CountryCode"] == "US" else 0))
            if dd > EXTRACT or (sd >= add_days(EXTRACT, -21) and rng.random() < 0.08):
                dd = None  # still in transit at extraction (incl. a few delayed parcels in the last 3 weeks)
                delivered_all = False
            self.shipments.append({"OrderID": oid, "Carrier": carriers[0] if rng.random() < 0.7 else carriers[1],
                                   "ShipDate": sd, "DeliveredDate": dd})
        o["OrderStatus"] = "delivered" if delivered_all else "shipped"
        if o["OrderStatus"] == "delivered":
            last = max(s["DeliveredDate"] for s in self.shipments if s["OrderID"] == oid)
            r = rng.random()
            rd = add_days(last, rng.randint(3, 25))
            if rd <= EXTRACT:
                if r < 0.04:
                    o["OrderStatus"] = "refunded"
                    self._refund(oid, rd, merch, tax, ship_fee, rng.choice(["returned", "damaged", "late_delivery"]))
                elif r < 0.12:
                    ln = rng.choice(lines)
                    m = ln["Qty"] * ln["UnitPrice"] - ln["LineDiscount"]
                    self._refund(oid, rd, m, ln["LineTax"], 0.0, rng.choice(["returned", "damaged", "goodwill"]))
                elif r < 0.13:
                    self._refund(oid, rd, merch * 0.5, 0.0, 0.0, "goodwill", "rejected")
        return o

    def run(self, lo: str, hi: str, season_amp: float) -> None:
        d, e = parse_date(lo), parse_date(hi)
        season = {1: 1.1, 2: 0.85, 3: 0.9, 4: 0.95, 5: 0.95, 6: 0.9, 7: 0.85, 8: 0.85, 9: 1.0, 10: 1.05, 11: 1.45, 12: 1.5}
        while d <= e:
            lam = self.base_rate * (1 + season_amp * (season[d.month] - 1)) * (1.2 if d.weekday() >= 5 else 0.95)
            n = int(lam) + (1 if self.rng.random() < lam - int(lam) else 0)
            for _ in range(n):
                ds = iso(d)
                self.order(ds, self._customer(ds))
            d += dt.timedelta(days=1)

    def finalise(self) -> dict[str, list[dict]]:
        order = sorted(self.orders, key=lambda o: (o["OrderDate"], o["OrderID"].startswith("SO-"), o["OrderID"]))
        ids = {}
        n = 0
        for o in order:
            if o["OrderID"].startswith("SO-"):
                ids[o["OrderID"]] = o["OrderID"]
            else:
                n += 1
                ids[o["OrderID"]] = f"SO-{2300000 + n * 3}"
        so = [{k: (ids[v] if k == "OrderID" else v) for k, v in o.items() if not k.startswith("_")} for o in order]
        lines = sorted(({**x, "OrderID": ids.get(x["OrderID"], x["OrderID"])} for x in self.lines),
                       key=lambda x: (x["OrderID"], x["LineNumber"]))

        def keyed(rows, prefix, start, date_col):
            out = []
            for i, r in enumerate(sorted(rows, key=lambda r: (r[date_col], ids.get(r["OrderID"], r["OrderID"]))), 1):
                rid = r.get("_id") or f"{prefix}{start + i:07d}"
                out.append({"_pk": rid, **{k: (ids.get(v, v) if k == "OrderID" else v) for k, v in r.items()
                                            if not k.startswith("_")}})
            return out

        pays = keyed(self.payments, "PAY-", 5000000, "PaymentDate")
        refs = keyed(self.refunds, "RF-", 800000, "RefundDate")
        ships = keyed(self.shipments, "SH-", 9000000, "ShipDate")
        return {
            "Customer": self.customers, "Product": [{k: v for k, v in p.items() if not k.startswith("_")} for p in self.products],
            "SalesOrder": so, "OrderLine": lines,
            "Payment": [{"PaymentID": r.pop("_pk"), **r} for r in pays],
            "Refund": [{"RefundID": r.pop("_pk"), **r} for r in refs],
            "Shipment": [{"ShipmentID": r.pop("_pk"), **r} for r in ships],
        }


def _assemble(fid: str, kind: str, desc: str, data: dict[str, list[dict]], fx: list[dict]) -> Fixture:
    t = _tables()
    t["Currency"].rows = [dict(r) for r in CURRENCY_ROWS]
    t["FxMonthlyRate"].rows = fx
    for name in ("Customer", "Product", "SalesOrder", "OrderLine", "Payment", "Refund", "Shipment"):
        t[name].rows = data[name]
    return Fixture(fid, t, description=desc, kind=kind, business_context=dict(BASE_CONTEXT))


def _clean(fid: str, seed: int, variant: str) -> Fixture:
    rng = random.Random(seed)
    if variant == "a":
        shop = _Shop(rng, 650, 45, 2.3, (55, 30, 15), {"DE": 25, "FR": 15, "NL": 10, "ES": 8, "IT": 8, "GB": 18,
                                                       "US": 10, "SE": 6})
        shop.run(DATA_START, DATA_END, 1.0)
        gaps = {("2024-03", "SEK"), ("2023-08", "USD"), ("2025-02", "GBP")}
    else:
        shop = _Shop(rng, 380, 30, 1.5, (35, 50, 15), {"DE": 12, "FR": 20, "NL": 6, "ES": 14, "IT": 10, "GB": 10,
                                                       "US": 18, "SE": 10})
        shop.run(DATA_START, DATA_END, 1.5)
        gaps = {("2023-05", "SEK"), ("2024-11", "GBP"), ("2024-06", "USD"), ("2025-01", "SEK")}
    data = shop.finalise()
    desc = (f"Clean {variant.upper()}: {len(data['Customer'])} customers, {len(data['SalesOrder'])} orders 2023-01..2025-06, "
            f"split tenders, failed attempts, partial/rejected refunds, multi-parcel shipments; monthly FX with "
            f"{len(gaps)} missing month/currency rates.")
    return _assemble(fid, "clean", desc, data, _fx_rows(rng, gaps))


def _edge_or_quality(fid: str, seed: int, kind: str) -> Fixture:
    rng = random.Random(seed)
    shop = _Shop(rng, 60, 12, 0.25, (50, 35, 15), {c: 1 for c in COUNTRIES})
    shop.run(DATA_START, DATA_END, 1.0)
    cust = {c["CountryCode"]: c for c in sorted(shop.customers, key=lambda c: c["CustomerID"])
            if c["RegisteredOn"] is not None and c["RegisteredOn"] <= "2023-01-01"}
    extra_c = [
        {"CustomerID": "CU900001", "CountryCode": "DE", "Segment": "consumer", "RegisteredOn": "2023-01-02",
         "MarketingOptIn": True},
        {"CustomerID": "CU900002", "CountryCode": "FR", "Segment": None, "RegisteredOn": None, "MarketingOptIn": False},
        {"CustomerID": "CU900003", "CountryCode": "SE", "Segment": "business", "RegisteredOn": "2023-06-01",
         "MarketingOptIn": True},
        {"CustomerID": "CU900004", "CountryCode": "DE", "Segment": "consumer", "RegisteredOn": "2023-01-02",
         "MarketingOptIn": False},
    ]
    shop.customers.extend(extra_c)
    C = {c["CustomerID"]: c for c in extra_c}
    for c in COUNTRIES:
        cust.setdefault(c, extra_c[0])

    def manual(oid, d, c, status, channel="web", n_lines=1):
        o = shop.order(d, c, oid=oid, forced={"manual": True, "SalesChannel": channel, "n_lines": n_lines,
                                              "PromoCode": None})
        o["OrderStatus"] = status
        return o

    def ship(oid, carrier, sd, dd):
        shop.shipments.append({"OrderID": oid, "Carrier": carrier, "ShipDate": sd, "DeliveredDate": dd})

    # leap day + month-end orders, delivered and paid exactly
    o = manual("SO-0000001", "2024-02-29", C["CU900001"], "delivered")
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    ship(o["OrderID"], "DHL", "2024-03-01", "2024-03-04")
    o = manual("SO-0000002", "2024-03-31", C["CU900004"], "delivered", "app")
    shop._pay(o["OrderID"], o["OrderDate"], "paypal", o["_total"])
    ship(o["OrderID"], "UPS", "2024-04-08", "2024-04-10")  # 8-day lead time
    # cancelled with money kept (no refund) -> reconciliation exception
    o = manual("SO-0000003", "2023-12-31", C["CU900001"], "cancelled")
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    # short capture on a delivered order
    o = manual("SO-0000004", "2024-06-15", C["CU900004"], "delivered", "marketplace", 2)
    shop._pay(o["OrderID"], o["OrderDate"], "klarna", o["_total"] - 5.0)
    ship(o["OrderID"], "DHL", "2024-06-16", "2024-06-18")
    ship(o["OrderID"], "UPS", "2024-06-16", "2024-06-20")  # same-day second parcel, other carrier
    # duplicate capture (same order/method/amount/date twice)
    o = manual("SO-0000005", "2024-11-29", C["CU900001"], "delivered")
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    ship(o["OrderID"], "DHL", "2024-11-30", "2024-12-02")
    # over-refund (refund total > captured) and a rejected refund
    o = manual("SO-0000006", "2025-01-10", C["CU900004"], "refunded")
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    ship(o["OrderID"], "DHL", "2025-01-11", "2025-01-13")
    shop._refund(o["OrderID"], "2025-01-20", o["_merch"], o["_tax"], o["ShippingFee"] + 10.0, "damaged")
    shop._refund(o["OrderID"], "2025-01-25", 20.0, 0.0, 0.0, "goodwill", "rejected")
    # cancelled, captured and fully refunded (revenue must ignore the refund)
    o = manual("SO-0000007", "2024-05-05", C["CU900002"], "cancelled")
    shop._pay(o["OrderID"], o["OrderDate"], "paypal", o["_total"])
    shop._refund(o["OrderID"], "2024-05-06", o["_merch"], o["_tax"], o["ShippingFee"], "cancelled_by_customer")
    # SEK order in a month without a rate (2024-03)
    o = manual("SO-0000008", "2024-03-15", C["CU900003"], "delivered", "app")
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    ship(o["OrderID"], "PostNord", "2024-03-15", "2024-03-18")  # same-day ship
    # split tender + failed attempt
    o = manual("SO-0000009", "2024-12-31", C["CU900003"], "delivered", "web", 2)
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"], "failed")
    shop._pay(o["OrderID"], o["OrderDate"], "gift_card", 25.0)
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"] - 25.0)
    ship(o["OrderID"], "PostNord", "2025-01-02", "2025-01-06")
    # long in-transit parcel at extraction
    o = manual("SO-0000010", "2025-05-20", C["CU900001"], "shipped")
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    ship(o["OrderID"], "UPS", "2025-05-21", None)
    # partial refund on delivered order, refund in a later month
    o = manual("SO-0000011", "2024-06-28", C["CU900004"], "delivered", "web", 2)
    shop._pay(o["OrderID"], o["OrderDate"], "card", o["_total"])
    ship(o["OrderID"], "DHL", "2024-06-28", "2024-07-01")
    shop._refund(o["OrderID"], "2024-07-15", 15.0, 2.85, 0.0, "returned")
    rate_gaps = {("2024-03", "SEK"), ("2023-08", "USD")}
    if kind == "quality":
        data = shop.finalise()
        orders = data["SalesOrder"]
        invalid = {"EUR": "EURO", "USD": "US$", "GBP": "UKP", "SEK": "SKR"}
        for i, o in enumerate(o for o in orders if o["OrderID"].startswith("SO-23")):
            if i % 4 == 0:
                code = o["CurrencyCode"]
                o["CurrencyCode"] = [code.lower(), f" {code}", f"{code.title()} ", invalid[code], f"{code.lower()}  "][(i // 4) % 5]
            if i % 9 == 0:
                o["SalesChannel"] = None
        for i, c in enumerate(data["Customer"]):
            if i % 5 == 0:
                c["Segment"] = None
            if i % 7 == 0:
                c["RegisteredOn"] = None
        # orphans and duplicate captures
        data["OrderLine"].append({"OrderID": "SO-9999999", "LineNumber": 1, "SKU": data["Product"][0]["SKU"], "Qty": 1,
                                  "UnitPrice": 10.0, "LineDiscount": 0.0, "LineTax": 2.0})
        data["OrderLine"].append({"OrderID": "SO-9999998", "LineNumber": 1, "SKU": data["Product"][1]["SKU"], "Qty": 2,
                                  "UnitPrice": 15.0, "LineDiscount": 0.0, "LineTax": 6.0})
        data["Payment"].append({"PaymentID": "PAY-9999999", "OrderID": "SO-9999997", "PaymentDate": "2024-08-01",
                                "PaymentMethod": "card", "PaymentStatus": "captured", "Amount": 49.9, "ProcessorFee": 0.95})
        caps = [p for p in data["Payment"] if p["PaymentStatus"] == "captured" and p["OrderID"].startswith("SO-23")]
        for k, p in enumerate(caps[::17][:6]):
            data["Payment"].append({**p, "PaymentID": f"PAY-DUP{k:04d}"})
        data["Refund"].append({"RefundID": "RF-9999999", "OrderID": "SO-9999996", "RefundDate": "2024-09-09",
                               "RefundStatus": "processed", "MerchandiseAmount": 30.0, "TaxAmount": 6.0,
                               "ShippingAmount": 0.0, "Reason": "returned"})
        desc = ("Quality: small shop with controlled defects – non-standard CurrencyCode values (case, whitespace, "
                "invalid 'EURO'/'US$'), NULL SalesChannel/Segment/RegisteredOn, orphan OrderLine/Payment/Refund rows, "
                "duplicate captures, plus the edge-case orders (short capture, cancelled-not-refunded, over-refund).")
        return _assemble(fid, "quality", desc, data, _fx_rows(rng, rate_gaps))
    desc = ("Edge: small seeded base plus hand-crafted orders – leap day and month-end orders, cancelled order with "
            "money kept, short capture, duplicate capture, over-refund and rejected refund, refund of a cancelled order, "
            "SEK order in a month without a rate, split tender with a failed attempt, two parcels with different "
            "carriers, parcel still in transit at extraction, partial refund in a later month.")
    return _assemble(fid, "edge", desc, shop.finalise(), _fx_rows(rng, rate_gaps))


def build_fixtures(seed: int) -> list[Fixture]:
    return [_clean(f"{DB_ID}__clean_a", seed, "a"), _clean(f"{DB_ID}__clean_b", seed + 7919, "b"),
            _edge_or_quality(f"{DB_ID}__edge", seed + 104729, "edge"),
            _edge_or_quality(f"{DB_ID}__quality", seed + 1299709, "quality")]


# ================================================================================ oracle helpers
def _idx(t):
    orders = {o["OrderID"]: o for o in t["SalesOrder"]}
    lines = defaultdict(list)
    for x in t["OrderLine"]:
        lines[x["OrderID"]].append(x)
    pays = defaultdict(list)
    for p in t["Payment"]:
        pays[p["OrderID"]].append(p)
    refs = defaultdict(list)
    for r in t["Refund"]:
        refs[r["OrderID"]].append(r)
    ships = defaultdict(list)
    for s in t["Shipment"]:
        ships[s["OrderID"]].append(s)
    return orders, lines, pays, refs, ships


def _merch(lines) -> float:
    return sum(x["Qty"] * x["UnitPrice"] - x["LineDiscount"] for x in lines)


def _total(o, lines) -> float:
    return sum(x["Qty"] * x["UnitPrice"] - x["LineDiscount"] + x["LineTax"] for x in lines) + o["ShippingFee"]


def _captured(pays) -> float:
    return sum(p["Amount"] for p in pays if p["PaymentStatus"] == "captured")


def _refunded(refs, part: str = "total") -> float:
    tot = 0.0
    for r in refs:
        if r["RefundStatus"] != "processed":
            continue
        tot += r["MerchandiseAmount"] if part == "merch" else r["MerchandiseAmount"] + r["TaxAmount"] + r["ShippingAmount"]
    return tot


FX_ALL = ["clean_a", "clean_b", "edge"]
ORDER_TOTAL_SQL = ("SELECT o.OrderID, SUM(l.Qty * l.UnitPrice - l.LineDiscount + l.LineTax) + o.ShippingFee AS order_total\n"
                   "  FROM SalesOrder o JOIN OrderLine l ON l.OrderID = o.OrderID\n  GROUP BY o.OrderID, o.ShippingFee")


# ===================================================================================== templates
def _t_revenue_by_dim(f: SpecFactory) -> None:
    inst = [("SalesChannel", "EUR", "2024-01-01", "2024-12-31"), ("CountryCode", "EUR", "2023-07-01", "2023-12-31"),
            ("Segment", "GBP", "2024-04-01", "2025-03-31"), ("SalesChannel", "USD", "2023-01-01", "2024-06-30"),
            ("Category", "EUR", "2025-01-01", "2025-06-30"), ("Category", "SEK", "2023-01-01", "2025-06-30"),
            ("SalesChannel", "GBP", "2024-11-01", "2024-12-31")]
    for dim, ccy, lo, hi in inst:
        if dim == "Category":
            sql = ("SELECT p.Category, SUM(l.Qty) AS units, SUM(l.Qty * l.UnitPrice - l.LineDiscount) AS merchandise_value\n"
                   "FROM OrderLine l\nJOIN SalesOrder o ON o.OrderID = l.OrderID\nJOIN Product p ON p.SKU = l.SKU\n"
                   f"WHERE o.OrderStatus <> 'cancelled' AND o.CurrencyCode = '{ccy}'\n"
                   f"  AND o.OrderDate BETWEEN '{lo}' AND '{hi}'\nGROUP BY p.Category")
            pd_ = (f"o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['CurrencyCode'] == '{ccy}')\n"
                   f"               & (SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}')]\n"
                   "l = OrderLine.merge(o[['OrderID']], on='OrderID').merge(Product[['SKU', 'Category']], on='SKU')\n"
                   "l['merchandise_value'] = l['Qty'] * l['UnitPrice'] - l['LineDiscount']\n"
                   "result = l.groupby('Category', as_index=False).agg(units=('Qty', 'sum'), merchandise_value=('merchandise_value', 'sum'))\n")
            cols = ["Category", "units", "merchandise_value"]
            tables = ["SalesOrder", "OrderLine", "Product"]

            def oracle(t, ccy=ccy, lo=lo, hi=hi, cols=cols):
                orders, lines, *_ = _idx(t)
                prods = {p["SKU"]: p for p in t["Product"]}
                acc: dict[str, list] = {}
                for oid, o in orders.items():
                    if o["OrderStatus"] == "cancelled" or o["CurrencyCode"] != ccy or not lo <= o["OrderDate"] <= hi:
                        continue
                    for x in lines[oid]:
                        a = acc.setdefault(prods[x["SKU"]]["Category"], [0, 0.0])
                        a[0] += x["Qty"]
                        a[1] += x["Qty"] * x["UnitPrice"] - x["LineDiscount"]
                return frame(cols, [[k, u, v] for k, (u, v) in sorted(acc.items())])
        else:
            src = "c." if dim in ("CountryCode", "Segment") else "o."
            cj = "JOIN Customer c ON c.CustomerID = o.CustomerID\n" if src == "c." else ""
            sql = ("WITH m AS (\n"
                   f"  SELECT {src}{dim} AS k, SUM(l.Qty * l.UnitPrice - l.LineDiscount) AS v\n"
                   "  FROM SalesOrder o JOIN OrderLine l ON l.OrderID = o.OrderID\n  " + cj.replace("\n", "\n  ") +
                   f"WHERE o.OrderStatus <> 'cancelled' AND o.CurrencyCode = '{ccy}' AND o.OrderDate BETWEEN '{lo}' AND '{hi}'\n"
                   f"  GROUP BY {src}{dim}\n), r AS (\n"
                   f"  SELECT {src}{dim} AS k, SUM(f.MerchandiseAmount) AS v\n"
                   "  FROM Refund f JOIN SalesOrder o ON o.OrderID = f.OrderID\n  " + cj.replace("\n", "\n  ") +
                   f"WHERE f.RefundStatus = 'processed' AND o.OrderStatus <> 'cancelled' AND o.CurrencyCode = '{ccy}'\n"
                   f"    AND f.RefundDate BETWEEN '{lo}' AND '{hi}'\n  GROUP BY {src}{dim}\n), keys AS (\n"
                   "  SELECT k FROM m UNION SELECT k FROM r\n)\n"
                   f"SELECT keys.k AS {dim}, COALESCE(m.v, 0) AS merchandise_value, COALESCE(r.v, 0) AS refunds,\n"
                   "       COALESCE(m.v, 0) - COALESCE(r.v, 0) AS net_revenue\n"
                   "FROM keys LEFT JOIN m ON m.k IS keys.k LEFT JOIN r ON r.k IS keys.k")
            attach = (f"o = o.merge(Customer[['CustomerID', '{dim}']], on='CustomerID')\n" if src == "c." else "")
            pd_ = (f"o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['CurrencyCode'] == '{ccy}')]\n"
                   + attach +
                   f"in_window = (o['OrderDate'] >= '{lo}') & (o['OrderDate'] <= '{hi}')\n"
                   "l = OrderLine.merge(o.loc[in_window, ['OrderID', '" + dim + "']], on='OrderID')\n"
                   "l['v'] = l['Qty'] * l['UnitPrice'] - l['LineDiscount']\n"
                   f"m = l.groupby('{dim}', dropna=False)['v'].sum().rename('merchandise_value')\n"
                   f"f = Refund[(Refund['RefundStatus'] == 'processed') & (Refund['RefundDate'] >= '{lo}') & (Refund['RefundDate'] <= '{hi}')]\n"
                   f"f = f.merge(o[['OrderID', '{dim}']], on='OrderID')\n"
                   f"r = f.groupby('{dim}', dropna=False)['MerchandiseAmount'].sum().rename('refunds')\n"
                   "result = pd.concat([m, r], axis=1).fillna(0.0).reset_index()\n"
                   "result['net_revenue'] = result['merchandise_value'] - result['refunds']\n")
            cols = [dim, "merchandise_value", "refunds", "net_revenue"]
            tables = ["SalesOrder", "OrderLine", "Refund"] + (["Customer"] if src == "c." else [])

            def oracle(t, dim=dim, ccy=ccy, lo=lo, hi=hi, cols=cols):
                orders, lines, _, refs, _ = _idx(t)
                custs = {c["CustomerID"]: c for c in t["Customer"]}
                acc: dict[Any, list[float]] = {}
                for oid, o in orders.items():
                    if o["OrderStatus"] == "cancelled" or o["CurrencyCode"] != ccy:
                        continue
                    k = custs[o["CustomerID"]][dim] if dim in ("CountryCode", "Segment") else o[dim]
                    if lo <= o["OrderDate"] <= hi:
                        acc.setdefault(k, [0.0, 0.0])[0] += _merch(lines[oid])
                    rr = [r for r in refs[oid] if lo <= r["RefundDate"] <= hi and r["RefundStatus"] == "processed"]
                    if rr:
                        acc.setdefault(k, [0.0, 0.0])[1] += _refunded(rr, "merch")
                return frame(cols, [[k, m, r, m - r] for k, (m, r) in sorted(acc.items(), key=lambda kv: str(kv[0]))])
        ctext = ", ".join(cols)
        w = {"SalesChannel": "sales channel", "CountryCode": "customer country", "Segment": "customer segment",
             "Category": "product category"}[dim]
        if dim == "Category":
            texts = {
                "formal": f"For {ccy}-denominated orders placed {lo} to {hi} that are not cancelled, report units and "
                          f"merchandise value (Qty * UnitPrice - LineDiscount, tax and shipping excluded) by {w}. Return "
                          f"{ctext}.",
                "conversational": f"What did we sell per {w} in {ccy} orders between {lo} and {hi}? Units and "
                                  f"merchandise value after discounts, no tax or shipping, skip cancelled orders: {ctext}.",
                "abbreviated": f"{ccy} orders {lo}..{hi}, not cancelled: units + merch value by Category -> {ctext}",
                "business_terminology": f"Category sales mix ({ccy} book, {lo} to {hi}): unit volume and net-of-discount "
                                        f"merchandise revenue ex-VAT, ex-shipping, cancellations excluded. Columns: {ctext}.",
                "compound": f"Keep non-cancelled {ccy} orders placed between {lo} and {hi}, join their lines to Product, "
                            f"compute line merchandise value, then total units and value by {w}: {ctext}.",
            }
        else:
            texts = {
                "formal": f"For {ccy}-denominated orders, report by {w}: merchandise value of non-cancelled orders placed "
                          f"{lo} to {hi}, processed refunds' MerchandiseAmount dated in the same window on non-cancelled "
                          f"orders, and net revenue (merchandise value minus refunds). Return {ctext}.",
                "conversational": f"How much net merchandise revenue did each {w} bring in for {ccy} orders between {lo} "
                                  f"and {hi}? Use order dates for sales and refund dates for (processed) refunds, ignore "
                                  f"cancelled orders and tax/shipping. Columns: {ctext}.",
                "abbreviated": f"{ccy}: merch value (OrderDate in {lo}..{hi}, not cancelled) - processed merch refunds "
                               f"(RefundDate in window) by {dim} -> {ctext}",
                "business_terminology": f"Net merchandise revenue bridge by {w}, {ccy} ledger, {lo} to {hi}: gross "
                                        f"merchandise (ex-VAT, ex-shipping) less processed merchandise refunds in "
                                        f"period; cancelled orders out. Columns: {ctext}.",
                "ambiguous": f"Give me net revenue by {w} for our {ccy} orders over {lo} to {hi}, on the usual revenue "
                             f"basis. Columns: {ctext}.",
                "compound": f"First total merchandise value per {w} over non-cancelled {ccy} orders placed {lo}..{hi}; "
                            f"then total processed refund MerchandiseAmount by refund date in the same window for those "
                            f"(non-cancelled) {ccy} orders; outer-combine, fill gaps with 0 and subtract: {ctext}.",
            }
        f.add(template="merchandise_revenue_by_dimension", task_type="net_merchandise_revenue", category="aggregation",
              difficulty="intermediate", tables=tables, texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql,
              pandas=pd_,
              contract={"output_grain": [dim], "measures": cols[1:], "units": ccy, "currency_basis": ccy,
                        "revenue_basis": "merchandise value ex tax ex shipping"},
              rule_ids=["ECO-002", "ECO-003", "ECO-013", "ECO-017"] + ([] if dim == "Category" else ["ECO-004", "ECO-005"]),
              eval_tags=["financial_edge_case"] if dim != "Category" else [],
              params={"dim": dim, "currency": ccy, "start": lo, "end": hi})


def _t_aov_eur(f: SpecFactory) -> None:
    inst = [("2024", None), ("2023", None), ("2025", "web"), ("2024", "app"), ("2023", "marketplace"), ("2025", None)]
    for year, channel in inst:
        cf = f" AND o.SalesChannel = '{channel}'" if channel else ""
        sql = ("WITH ord AS (\n"
               "  SELECT o.OrderID, strftime('%Y-%m', o.OrderDate) AS order_month, o.CurrencyCode,\n"
               "         SUM(l.Qty * l.UnitPrice - l.LineDiscount) AS merch\n"
               "  FROM SalesOrder o JOIN OrderLine l ON l.OrderID = o.OrderID\n"
               f"  WHERE o.OrderStatus <> 'cancelled' AND strftime('%Y', o.OrderDate) = '{year}'{cf}\n"
               "  GROUP BY o.OrderID, o.OrderDate, o.CurrencyCode\n)\n"
               "SELECT ord.order_month,\n"
               "       SUM(CASE WHEN fx.EurPerUnit IS NOT NULL THEN 1 ELSE 0 END) AS orders_converted,\n"
               "       SUM(ord.merch * fx.EurPerUnit) AS merchandise_eur,\n"
               "       SUM(ord.merch * fx.EurPerUnit) / SUM(CASE WHEN fx.EurPerUnit IS NOT NULL THEN 1 ELSE 0 END) AS aov_eur,\n"
               "       SUM(CASE WHEN fx.EurPerUnit IS NULL THEN 1 ELSE 0 END) AS orders_missing_rate\n"
               "FROM ord\nLEFT JOIN FxMonthlyRate fx ON fx.RateMonth = ord.order_month AND fx.CurrencyCode = ord.CurrencyCode\n"
               "GROUP BY ord.order_month")
        pd_ = (f"o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['OrderDate'].dt.year == {year})]\n"
               + (f"o = o[o['SalesChannel'] == '{channel}']\n" if channel else "") +
               "l = OrderLine.merge(o[['OrderID', 'OrderDate', 'CurrencyCode']], on='OrderID')\n"
               "l['merch'] = l['Qty'] * l['UnitPrice'] - l['LineDiscount']\n"
               "g = l.groupby(['OrderID', 'OrderDate', 'CurrencyCode'], as_index=False)['merch'].sum()\n"
               "g['RateMonth'] = g['OrderDate'].dt.strftime('%Y-%m')\n"
               "g = g.merge(FxMonthlyRate, on=['RateMonth', 'CurrencyCode'], how='left')\n"
               "g['merch_eur'] = g['merch'] * g['EurPerUnit']\n"
               "g['converted'] = g['EurPerUnit'].notna().astype(int)\n"
               "g['missing'] = 1 - g['converted']\n"
               "result = g.groupby('RateMonth').agg(orders_converted=('converted', 'sum'),\n"
               "                                    merchandise_eur=('merch_eur', lambda s: s.sum(min_count=1)),\n"
               "                                    orders_missing_rate=('missing', 'sum')).reset_index()\n"
               "result['aov_eur'] = result['merchandise_eur'] / result['orders_converted'].where(result['orders_converted'] > 0)\n"
               "result = result[['RateMonth', 'orders_converted', 'merchandise_eur', 'aov_eur', 'orders_missing_rate']]\n")

        def oracle(t, year=year, channel=channel):
            orders, lines, *_ = _idx(t)
            fx = FxBook(t["FxMonthlyRate"], "CurrencyCode", "RateMonth", "EurPerUnit", REPORTING)
            acc: dict[str, list] = {}
            for oid, o in orders.items():
                if o["OrderStatus"] == "cancelled" or o["OrderDate"][:4] != year or (channel and o["SalesChannel"] != channel):
                    continue
                m = o["OrderDate"][:7]
                a = acc.setdefault(m, [0, None, 0])
                rate = fx.monthly(o["CurrencyCode"], m)
                if rate is None:
                    a[2] += 1
                else:
                    a[0] += 1
                    a[1] = (a[1] or 0.0) + _merch(lines[oid]) * rate
            return frame(["order_month", "orders_converted", "merchandise_eur", "aov_eur", "orders_missing_rate"],
                         [[m, n, v, (v / n) if n else None, k] for m, (n, v, k) in sorted(acc.items())])

        who = f"{channel} orders" if channel else "all orders"
        cols = "order_month (YYYY-MM), orders_converted, merchandise_eur, aov_eur, orders_missing_rate"
        texts = {
            "formal": f"For {who} placed in {year} that are not cancelled, convert each order's merchandise value (Qty * "
                      f"UnitPrice - LineDiscount) to EUR at the FxMonthlyRate of its order month and currency, and "
                      f"report per month: orders converted, total merchandise in EUR, average order value in EUR, and "
                      f"orders excluded because the month/currency rate is missing. Return {cols}.",
            "conversational": f"What was our monthly AOV in euros during {year} ({who})? Translate each non-cancelled "
                              f"order with that month's average rate; if a rate is missing leave the order out but tell "
                              f"me how many. Columns: {cols}.",
            "abbreviated": f"{year} monthly AOV EUR ({who}, excl cancelled), monthly avg FX by order month, count no-rate "
                           f"orders -> {cols}",
            "business_terminology": f"Monthly AOV in group currency for {year} ({who}): ex-VAT merchandise per order "
                                    f"translated at monthly average rates; untranslated orders disclosed separately. "
                                    f"Columns: {cols}.",
            "ambiguous": f"Show AOV in the reporting currency month by month for {year} ({who}), with the usual "
                         f"translation policy and a count of orders we couldn't translate. Columns: {cols}.",
            "compound": f"Compute merchandise value per non-cancelled {year} order ({who}); attach the FxMonthlyRate row "
                        f"for its YYYY-MM and currency; per month count converted orders, sum EUR value, divide for AOV, "
                        f"and count orders with no rate. Return {cols}.",
        }
        f.add(template="aov_eur_monthly", task_type="aov_currency_conversion", category="calculation",
              difficulty="advanced", tables=["SalesOrder", "OrderLine", "FxMonthlyRate"], texts=texts, oracle=oracle,
              fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": ["order_month"], "measures": ["orders_converted", "merchandise_eur", "aov_eur",
                                                                      "orders_missing_rate"],
                        "units": "EUR", "currency_basis": "EUR at monthly average rate",
                        "revenue_basis": "merchandise value ex tax ex shipping"},
              rule_ids=["ECO-002", "ECO-003", "ECO-010", "FX-003", "FX-004", "FX-010"],
              eval_tags=["financial_edge_case"], params={"year": year, "channel": channel})


def _t_cash_recon(f: SpecFactory) -> None:
    kinds = [("short_capture", "2023-01-01", "2025-06-30"), ("cancelled_retained", "2023-01-01", "2025-06-30"),
             ("over_refund", "2023-01-01", "2025-06-30"), ("summary", "2024-11-01", "2024-12-31"),
             ("currency_cash", "2024-01-01", "2024-12-31"), ("short_capture", "2024-01-01", "2024-12-31"),
             ("summary", "2025-01-01", "2025-03-31")]
    for kind, lo, hi in kinds:
        tables = ["SalesOrder", "OrderLine", "Payment"]
        win = f"o.OrderDate BETWEEN '{lo}' AND '{hi}'"
        cap_cte = ("cap AS (\n  SELECT OrderID, SUM(Amount) AS captured FROM Payment WHERE PaymentStatus = 'captured' "
                   "GROUP BY OrderID\n)")
        ref_cte = ("ref AS (\n  SELECT OrderID, SUM(MerchandiseAmount + TaxAmount + ShippingAmount) AS refunded\n"
                   "  FROM Refund WHERE RefundStatus = 'processed' GROUP BY OrderID\n)")
        pcap = ("cap = Payment[Payment['PaymentStatus'] == 'captured'].groupby('OrderID')['Amount'].sum().rename('captured')\n")
        pref = ("rf = Refund[Refund['RefundStatus'] == 'processed']\n"
                "ref = (rf['MerchandiseAmount'] + rf['TaxAmount'] + rf['ShippingAmount']).groupby(rf['OrderID']).sum().rename('refunded')\n")
        ptot = ("ln = OrderLine.assign(v=OrderLine['Qty'] * OrderLine['UnitPrice'] - OrderLine['LineDiscount'] + OrderLine['LineTax'])\n"
                "tot = ln.groupby('OrderID')['v'].sum()\n")
        pord = (f"o = SalesOrder[(SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}')].set_index('OrderID')\n")
        if kind == "short_capture":
            sql = (f"WITH tot AS (\n  {ORDER_TOTAL_SQL}\n), {cap_cte}\n"
                   "SELECT o.OrderID, tot.order_total, COALESCE(cap.captured, 0) AS captured,\n"
                   "       COALESCE(cap.captured, 0) - tot.order_total AS difference\n"
                   "FROM SalesOrder o JOIN tot ON tot.OrderID = o.OrderID LEFT JOIN cap ON cap.OrderID = o.OrderID\n"
                   f"WHERE o.OrderStatus <> 'cancelled' AND {win}\n"
                   "  AND ABS(COALESCE(cap.captured, 0) - tot.order_total) >= 0.005")
            pd_ = (pord + ptot + pcap +
                   "o = o[o['OrderStatus'] != 'cancelled']\n"
                   "o['order_total'] = tot.reindex(o.index) + o['ShippingFee']\n"
                   "o = o[o['order_total'].notna()]\n"
                   "o['captured'] = cap.reindex(o.index).fillna(0.0)\n"
                   "o['difference'] = o['captured'] - o['order_total']\n"
                   "result = o.loc[o['difference'].abs() >= 0.005, ['order_total', 'captured', 'difference']].reset_index()\n")
            cols = ["OrderID", "order_total", "captured", "difference"]
            fixtures = ["clean_a", "edge", "quality"]
        elif kind == "cancelled_retained":
            tables.append("Refund")
            sql = (f"WITH {cap_cte}, {ref_cte}\n"
                   "SELECT o.OrderID, COALESCE(cap.captured, 0) AS captured, COALESCE(ref.refunded, 0) AS refunded,\n"
                   "       COALESCE(cap.captured, 0) - COALESCE(ref.refunded, 0) AS net_retained\n"
                   "FROM SalesOrder o LEFT JOIN cap ON cap.OrderID = o.OrderID LEFT JOIN ref ON ref.OrderID = o.OrderID\n"
                   f"WHERE o.OrderStatus = 'cancelled' AND {win}\n"
                   "  AND ABS(COALESCE(cap.captured, 0) - COALESCE(ref.refunded, 0)) >= 0.005")
            pd_ = (pord + pcap + pref +
                   "o = o[o['OrderStatus'] == 'cancelled']\n"
                   "o['captured'] = cap.reindex(o.index).fillna(0.0)\n"
                   "o['refunded'] = ref.reindex(o.index).fillna(0.0)\n"
                   "o['net_retained'] = o['captured'] - o['refunded']\n"
                   "result = o.loc[o['net_retained'].abs() >= 0.005, ['captured', 'refunded', 'net_retained']].reset_index()\n")
            cols = ["OrderID", "captured", "refunded", "net_retained"]
            fixtures = ["clean_a", "edge", "quality"]
        elif kind == "over_refund":
            tables = ["SalesOrder", "Payment", "Refund"]
            sql = (f"WITH {cap_cte}, {ref_cte}\n"
                   "SELECT o.OrderID, COALESCE(cap.captured, 0) AS captured, ref.refunded,\n"
                   "       ref.refunded - COALESCE(cap.captured, 0) AS excess\n"
                   "FROM SalesOrder o JOIN ref ON ref.OrderID = o.OrderID LEFT JOIN cap ON cap.OrderID = o.OrderID\n"
                   f"WHERE {win} AND ref.refunded - COALESCE(cap.captured, 0) >= 0.005")
            pd_ = (pord + pcap + pref +
                   "o = o[o.index.isin(ref.index)]\n"
                   "o['captured'] = cap.reindex(o.index).fillna(0.0)\n"
                   "o['refunded'] = ref.reindex(o.index)\n"
                   "o['excess'] = o['refunded'] - o['captured']\n"
                   "result = o.loc[o['excess'] >= 0.005, ['captured', 'refunded', 'excess']].reset_index()\n")
            cols = ["OrderID", "captured", "refunded", "excess"]
            fixtures = ["clean_a", "edge", "quality"]
        elif kind == "summary":
            tables.append("Refund")
            sql = (f"WITH tot AS (\n  {ORDER_TOTAL_SQL}\n), {cap_cte}, {ref_cte}\n"
                   "SELECT o.SalesChannel, o.CurrencyCode, COUNT(*) AS orders, SUM(tot.order_total) AS billed,\n"
                   "       SUM(COALESCE(cap.captured, 0)) AS captured, SUM(COALESCE(ref.refunded, 0)) AS refunded,\n"
                   "       SUM(COALESCE(cap.captured, 0)) - SUM(COALESCE(ref.refunded, 0)) AS net_collected\n"
                   "FROM SalesOrder o JOIN tot ON tot.OrderID = o.OrderID\n"
                   "LEFT JOIN cap ON cap.OrderID = o.OrderID LEFT JOIN ref ON ref.OrderID = o.OrderID\n"
                   f"WHERE o.OrderStatus <> 'cancelled' AND {win}\nGROUP BY o.SalesChannel, o.CurrencyCode")
            pd_ = (pord + ptot + pcap + pref +
                   "o = o[o['OrderStatus'] != 'cancelled']\n"
                   "o['billed'] = tot.reindex(o.index) + o['ShippingFee']\n"
                   "o = o[o['billed'].notna()]\n"
                   "o['captured'] = cap.reindex(o.index).fillna(0.0)\n"
                   "o['refunded'] = ref.reindex(o.index).fillna(0.0)\n"
                   "result = o.reset_index().groupby(['SalesChannel', 'CurrencyCode'], as_index=False).agg(\n"
                   "    orders=('OrderID', 'count'), billed=('billed', 'sum'), captured=('captured', 'sum'), refunded=('refunded', 'sum'))\n"
                   "result['net_collected'] = result['captured'] - result['refunded']\n")
            cols = ["SalesChannel", "CurrencyCode", "orders", "billed", "captured", "refunded", "net_collected"]
            fixtures = FX_ALL
        else:  # currency_cash
            tables = ["SalesOrder", "Payment", "Refund"]
            sql = (f"WITH {cap_cte}, {ref_cte}\n"
                   "SELECT o.CurrencyCode, SUM(COALESCE(cap.captured, 0)) AS captured, SUM(COALESCE(ref.refunded, 0)) AS refunded,\n"
                   "       SUM(COALESCE(cap.captured, 0)) - SUM(COALESCE(ref.refunded, 0)) AS net_cash\n"
                   "FROM SalesOrder o LEFT JOIN cap ON cap.OrderID = o.OrderID LEFT JOIN ref ON ref.OrderID = o.OrderID\n"
                   f"WHERE {win}\nGROUP BY o.CurrencyCode")
            pd_ = (pord + pcap + pref +
                   "o['captured'] = cap.reindex(o.index).fillna(0.0)\n"
                   "o['refunded'] = ref.reindex(o.index).fillna(0.0)\n"
                   "result = o.groupby('CurrencyCode', as_index=False)[['captured', 'refunded']].sum()\n"
                   "result['net_cash'] = result['captured'] - result['refunded']\n")
            cols = ["CurrencyCode", "captured", "refunded", "net_cash"]
            fixtures = FX_ALL

        def oracle(t, kind=kind, lo=lo, hi=hi, cols=cols):
            orders, lines, pays, refs, _ = _idx(t)
            rows: list[list] = []
            acc: dict[tuple, list] = {}
            for oid, o in orders.items():
                if not lo <= o["OrderDate"] <= hi:
                    continue
                cap, ref = _captured(pays[oid]), _refunded(refs[oid])
                if kind == "short_capture":
                    if o["OrderStatus"] == "cancelled" or not lines[oid]:
                        continue
                    tot = _total(o, lines[oid])
                    if abs(cap - tot) >= 0.005:
                        rows.append([oid, tot, cap, cap - tot])
                elif kind == "cancelled_retained":
                    if o["OrderStatus"] == "cancelled" and abs(cap - ref) >= 0.005:
                        rows.append([oid, cap, ref, cap - ref])
                elif kind == "over_refund":
                    if any(r["RefundStatus"] == "processed" for r in refs[oid]) and ref - cap >= 0.005:
                        rows.append([oid, cap, ref, ref - cap])
                elif kind == "summary":
                    if o["OrderStatus"] == "cancelled" or not lines[oid]:
                        continue
                    a = acc.setdefault((o["SalesChannel"], o["CurrencyCode"]), [0, 0.0, 0.0, 0.0])
                    a[0] += 1
                    a[1] += _total(o, lines[oid])
                    a[2] += cap
                    a[3] += ref
                else:
                    a = acc.setdefault((o["CurrencyCode"],), [0.0, 0.0])
                    a[0] += cap
                    a[1] += ref
            if kind == "summary":
                rows = [[*k, n, b, c, r, c - r] for k, (n, b, c, r) in sorted(acc.items())]
            elif kind == "currency_cash":
                rows = [[k[0], c, r, c - r] for k, (c, r) in sorted(acc.items())]
            return frame(cols, rows)

        ctext = ", ".join(cols)
        T = {
            "short_capture": {
                "formal": f"Reconcile captured payments to order totals for non-cancelled orders placed {lo} to {hi}: "
                          f"order total = SUM(Qty*UnitPrice - LineDiscount + LineTax) + ShippingFee, captured = sum of "
                          f"captured Payment amounts (0 if none). List orders where they differ by at least 0.005, "
                          f"returning {ctext} (difference = captured - order_total).",
                "conversational": f"Which live (not cancelled) orders from {lo} to {hi} weren't paid exactly what we "
                                  f"billed? Compare captured payments with the order total incl. tax and shipping and "
                                  f"show {ctext}.",
                "abbreviated": f"non-cancelled orders {lo}..{hi}: captured vs total (lines+tax+ship), |diff|>=0.005 -> {ctext}",
                "business_terminology": f"Cash-to-billing reconciliation exceptions, orders {lo} to {hi}: captured "
                                        f"settlement vs invoiced order total (gross of VAT and delivery); failed "
                                        f"authorisations ignored. Columns: {ctext}.",
                "compound": f"Compute each order's total from its lines plus shipping, sum its captured payments, keep "
                            f"non-cancelled orders dated {lo}..{hi} whose two figures differ by 0.005 or more, and output "
                            f"{ctext}.",
            },
            "cancelled_retained": {
                "formal": f"For cancelled orders placed {lo} to {hi}, compare captured payments with processed refund "
                          f"totals (merchandise + tax + shipping) and list orders where money is still retained or "
                          f"over-returned (|captured - refunded| >= 0.005). Return {ctext}.",
                "conversational": f"Did we give all the money back on cancelled orders between {lo} and {hi}? Show any "
                                  f"cancelled order where captured minus processed refunds isn't zero: {ctext}.",
                "abbreviated": f"cancelled orders {lo}..{hi}: captured - processed refunds != 0 -> {ctext}",
                "business_terminology": f"Cancellation clearing check ({lo} to {hi}): cancelled orders with unreturned "
                                        f"customer funds (captured less processed refunds). Columns: {ctext}.",
                "compound": f"For each cancelled order dated {lo}..{hi} total captured payments and processed refunds "
                            f"(all three refund components), subtract, and keep non-zero results: {ctext}.",
            },
            "over_refund": {
                "formal": f"Identify orders placed {lo} to {hi} with processed refunds whose refund total (merchandise + "
                          f"tax + shipping) exceeds captured payments by at least 0.005. Return {ctext} (excess = "
                          f"refunded - captured).",
                "conversational": f"Have we refunded more than we took on any order from {lo} to {hi}? Only processed "
                                  f"refunds count. Columns: {ctext}.",
                "abbreviated": f"orders {lo}..{hi}: processed refund total > captured -> {ctext}",
                "business_terminology": f"Over-refund exception report ({lo} to {hi}): processed refunds in excess of "
                                        f"captured settlement; rejected refunds and failed payments ignored. Columns: {ctext}.",
                "compound": f"Sum processed refund totals and captured payments per order dated {lo}..{hi}, keep orders "
                            f"with at least one processed refund where refunds exceed captures, output {ctext}.",
            },
            "summary": {
                "formal": f"Summarise order cash for non-cancelled orders placed {lo} to {hi} by SalesChannel and "
                          f"CurrencyCode: order count, billed (order totals incl. tax and shipping), captured payments, "
                          f"processed refunds (all components) and net collected (captured - refunded). Return {ctext}.",
                "conversational": f"For {lo} to {hi}, per channel and currency, how many orders, what we billed, what we "
                                  f"captured, what we refunded and what we kept? Skip cancelled orders. Columns: {ctext}.",
                "abbreviated": f"non-cancelled orders {lo}..{hi} by channel+ccy: count, billed, captured, refunded, net "
                               f"-> {ctext}",
                "business_terminology": f"Order-to-cash summary by channel and settlement currency ({lo} to {hi}): "
                                        f"billings, captured settlement, processed refunds and net cash. Columns: {ctext}.",
                "compound": f"Per non-cancelled order dated {lo}..{hi} compute billed total, captured and processed "
                            f"refunds; then aggregate by SalesChannel and CurrencyCode (never across currencies) and "
                            f"derive net collected: {ctext}.",
            },
            "currency_cash": {
                "formal": f"For all orders placed {lo} to {hi} (any status), report by CurrencyCode the captured "
                          f"payments, processed refunds (merchandise + tax + shipping) and net cash (captured - "
                          f"refunded). Return {ctext}.",
                "conversational": f"How much cash did we actually keep per currency for orders placed between {lo} and "
                                  f"{hi}, after processed refunds? Include cancelled orders. Columns: {ctext}.",
                "abbreviated": f"orders {lo}..{hi}, all statuses, by ccy: captured, processed refunds, net -> {ctext}",
                "business_terminology": f"Net settlement by currency for the {lo} to {hi} order cohort: captured cash "
                                        f"less processed refunds, no FX translation. Columns: {ctext}.",
                "compound": f"Take orders dated {lo}..{hi}, sum their captured payments and processed refund totals, "
                            f"group by currency and subtract: {ctext}.",
            },
        }[kind]
        f.add(template="order_cash_reconciliation", task_type=f"cash_reconciliation_{kind}", category="reconciliation",
              difficulty="advanced" if kind in ("short_capture", "summary", "over_refund") else "intermediate",
              tables=tables, texts=T, oracle=oracle, fixtures=fixtures, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:2] if kind == "summary" else cols[:1], "measures": cols[2:] if kind == "summary" else cols[1:],
                        "units": "order currency", "currency_basis": "order currency (never mixed)"},
              rule_ids=["ECO-001", "ECO-006", "ECO-007", "ECO-013"] + (["ECO-004"] if kind != "short_capture" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind, "start": lo, "end": hi})


def _t_lead_time(f: SpecFactory) -> None:
    inst = [("carrier_avg", "2024-01-01", "2024-12-31", None), ("late_list", "2024-01-01", "2024-06-30", 4),
            ("delivery_by_channel", "2023-01-01", "2023-12-31", None), ("in_transit", None, None, 4),
            ("carrier_avg", "2025-01-01", "2025-06-30", None), ("late_list", "2023-10-01", "2023-12-31", 5)]
    for kind, lo, hi, n in inst:
        first = ("first AS (\n  SELECT OrderID, ShipmentID, Carrier, ShipDate,\n"
                 "         ROW_NUMBER() OVER (PARTITION BY OrderID ORDER BY ShipDate, ShipmentID) AS rn\n"
                 "  FROM Shipment\n)")
        pfirst = ("s = Shipment.sort_values(['OrderID', 'ShipDate', 'ShipmentID'])\n"
                  "first = s.drop_duplicates('OrderID', keep='first')\n")
        tables = ["SalesOrder", "Shipment"]
        if kind == "carrier_avg":
            sql = (f"WITH {first}\n"
                   "SELECT f.Carrier, COUNT(*) AS shipped_orders,\n"
                   "       AVG(julianday(f.ShipDate) - julianday(o.OrderDate)) AS avg_lead_days\n"
                   "FROM SalesOrder o JOIN first f ON f.OrderID = o.OrderID AND f.rn = 1\n"
                   f"WHERE o.OrderDate BETWEEN '{lo}' AND '{hi}' AND o.OrderStatus <> 'cancelled'\nGROUP BY f.Carrier")
            pd_ = (pfirst +
                   f"o = SalesOrder[(SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}') & (SalesOrder['OrderStatus'] != 'cancelled')]\n"
                   "m = o.merge(first[['OrderID', 'Carrier', 'ShipDate']], on='OrderID')\n"
                   "m['lead'] = (m['ShipDate'] - m['OrderDate']).dt.days\n"
                   "result = m.groupby('Carrier').agg(shipped_orders=('OrderID', 'count'), avg_lead_days=('lead', 'mean')).reset_index()\n")
            cols = ["Carrier", "shipped_orders", "avg_lead_days"]
        elif kind == "late_list":
            sql = (f"WITH {first}\n"
                   "SELECT o.OrderID, o.OrderDate, f.ShipDate AS first_ship_date,\n"
                   "       CAST(julianday(f.ShipDate) - julianday(o.OrderDate) AS INTEGER) AS lead_days\n"
                   "FROM SalesOrder o JOIN first f ON f.OrderID = o.OrderID AND f.rn = 1\n"
                   f"WHERE o.OrderDate BETWEEN '{lo}' AND '{hi}'\n"
                   f"  AND julianday(f.ShipDate) - julianday(o.OrderDate) > {n}")
            pd_ = (pfirst +
                   f"o = SalesOrder[(SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}')]\n"
                   "m = o.merge(first[['OrderID', 'ShipDate']], on='OrderID')\n"
                   "m['lead_days'] = (m['ShipDate'] - m['OrderDate']).dt.days\n"
                   f"result = m.loc[m['lead_days'] > {n}, ['OrderID', 'OrderDate', 'ShipDate', 'lead_days']]\n")
            cols = ["OrderID", "OrderDate", "first_ship_date", "lead_days"]
        elif kind == "delivery_by_channel":
            sql = ("WITH d AS (\n  SELECT OrderID, MAX(DeliveredDate) AS last_delivered,\n"
                   "         SUM(CASE WHEN DeliveredDate IS NULL THEN 1 ELSE 0 END) AS open_parcels\n"
                   "  FROM Shipment GROUP BY OrderID\n)\n"
                   "SELECT o.SalesChannel, COUNT(*) AS delivered_orders,\n"
                   "       AVG(julianday(d.last_delivered) - julianday(o.OrderDate)) AS avg_days_to_deliver\n"
                   "FROM SalesOrder o JOIN d ON d.OrderID = o.OrderID\n"
                   f"WHERE d.open_parcels = 0 AND o.OrderDate BETWEEN '{lo}' AND '{hi}'\nGROUP BY o.SalesChannel")
            pd_ = ("d = Shipment.groupby('OrderID').agg(last_delivered=('DeliveredDate', 'max'),\n"
                   "                                    open_parcels=('DeliveredDate', lambda s: s.isna().sum())).reset_index()\n"
                   "d = d[d['open_parcels'] == 0]\n"
                   f"o = SalesOrder[(SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}')]\n"
                   "m = o.merge(d, on='OrderID')\n"
                   "m['days'] = (m['last_delivered'] - m['OrderDate']).dt.days\n"
                   "result = m.groupby('SalesChannel').agg(delivered_orders=('OrderID', 'count'), avg_days_to_deliver=('days', 'mean')).reset_index()\n")
            cols = ["SalesChannel", "delivered_orders", "avg_days_to_deliver"]
        else:  # in_transit
            sql = ("SELECT s.ShipmentID, s.OrderID, s.Carrier, s.ShipDate,\n"
                   f"       CAST(julianday('{EXTRACT}') - julianday(s.ShipDate) AS INTEGER) AS days_in_transit\n"
                   "FROM Shipment s\nWHERE s.DeliveredDate IS NULL\n"
                   f"  AND julianday('{EXTRACT}') - julianday(s.ShipDate) > {n}")
            pd_ = ("s = Shipment[Shipment['DeliveredDate'].isna()].copy()\n"
                   f"s['days_in_transit'] = (pd.Timestamp('{EXTRACT}') - s['ShipDate']).dt.days\n"
                   f"result = s.loc[s['days_in_transit'] > {n}, ['ShipmentID', 'OrderID', 'Carrier', 'ShipDate', 'days_in_transit']]\n")
            cols = ["ShipmentID", "OrderID", "Carrier", "ShipDate", "days_in_transit"]
            tables = ["Shipment"]

        def oracle(t, kind=kind, lo=lo, hi=hi, n=n, cols=cols):
            orders, _, _, _, ships = _idx(t)
            if kind == "in_transit":
                return frame(cols, [[s["ShipmentID"], s["OrderID"], s["Carrier"], s["ShipDate"],
                                     days_between(s["ShipDate"], EXTRACT)] for s in t["Shipment"]
                                    if s["DeliveredDate"] is None and days_between(s["ShipDate"], EXTRACT) > n])
            acc: dict[Any, list] = {}
            rows = []
            for oid, o in orders.items():
                if not lo <= o["OrderDate"] <= hi or not ships[oid]:
                    continue
                fs = min(ships[oid], key=lambda s: (s["ShipDate"], s["ShipmentID"]))
                lead = days_between(o["OrderDate"], fs["ShipDate"])
                if kind == "carrier_avg":
                    if o["OrderStatus"] == "cancelled":
                        continue
                    a = acc.setdefault(fs["Carrier"], [0, 0])
                    a[0] += 1
                    a[1] += lead
                elif kind == "late_list":
                    if lead > n:
                        rows.append([oid, o["OrderDate"], fs["ShipDate"], lead])
                else:
                    if any(s["DeliveredDate"] is None for s in ships[oid]):
                        continue
                    last = max(s["DeliveredDate"] for s in ships[oid])
                    a = acc.setdefault(o["SalesChannel"], [0, 0])
                    a[0] += 1
                    a[1] += days_between(o["OrderDate"], last)
            if kind in ("carrier_avg", "delivery_by_channel"):
                rows = [[k, c, s / c] for k, (c, s) in sorted(acc.items())]
            return frame(cols, rows)

        ctext = ", ".join(cols)
        T = {
            "carrier_avg": {
                "formal": f"For non-cancelled orders placed {lo} to {hi} that have shipped, compute by carrier of the "
                          f"first shipment (earliest ShipDate, lowest ShipmentID on ties) the number of orders and the "
                          f"average lead time in days from OrderDate to that first ShipDate. Return {ctext}.",
                "conversational": f"How quickly do we get orders out the door, per carrier, for {lo} to {hi}? Use each "
                                  f"order's first parcel and average the days from order to dispatch: {ctext}.",
                "abbreviated": f"orders {lo}..{hi} (not cancelled, shipped): avg days order->first ship by first-parcel "
                               f"carrier -> {ctext}",
                "business_terminology": f"Dispatch SLA view, {lo} to {hi}: average order-to-ship lead time by carrier of "
                                        f"the first consignment, with shipped order counts. Columns: {ctext}.",
                "compound": f"Find each order's first shipment (earliest date, then lowest id), keep non-cancelled "
                            f"orders dated {lo}..{hi}, compute days from order to that ship date and average them by "
                            f"carrier: {ctext}.",
            },
            "late_list": {
                "formal": f"List orders placed {lo} to {hi} whose first shipment (earliest ShipDate) left more than {n} "
                          f"days after the order date. Return {ctext}.",
                "conversational": f"Which orders from {lo} to {hi} took longer than {n} days to ship their first parcel? "
                                  f"Show {ctext}.",
                "abbreviated": f"orders {lo}..{hi} with first ShipDate - OrderDate > {n}d -> {ctext}",
                "business_terminology": f"Late-dispatch exceptions ({lo} to {hi}): first consignment beyond the {n}-day "
                                        f"SLA. Columns: {ctext}.",
                "compound": f"Take each order's earliest ShipDate, compute the gap to OrderDate in days, keep orders "
                            f"dated {lo}..{hi} with a gap above {n}, and output {ctext}.",
            },
            "delivery_by_channel": {
                "formal": f"For orders placed {lo} to {hi} whose every shipment has a DeliveredDate, compute by "
                          f"SalesChannel the number of such orders and the average days from OrderDate to the latest "
                          f"DeliveredDate. Return {ctext}.",
                "conversational": f"How long does it take, end to end, for an order to fully arrive, by channel, for "
                                  f"orders from {lo} to {hi}? Only count fully delivered orders: {ctext}.",
                "abbreviated": f"fully delivered orders {lo}..{hi}: avg days OrderDate->last DeliveredDate by channel -> "
                               f"{ctext}",
                "business_terminology": f"Click-to-door cycle time by channel ({lo} to {hi}), complete deliveries only "
                                        f"(final proof-of-delivery). Columns: {ctext}.",
                "compound": f"Per order find the latest DeliveredDate and whether any parcel is undelivered; keep fully "
                            f"delivered orders dated {lo}..{hi}; average the order-to-final-delivery days by channel: "
                            f"{ctext}.",
            },
            "in_transit": {
                "formal": f"As at the extraction date {EXTRACT}, list shipments with no DeliveredDate that were shipped "
                          f"more than {n} days earlier, with the number of days in transit ({EXTRACT} minus ShipDate). "
                          f"Return {ctext}.",
                "conversational": f"Any parcels stuck in transit for over {n} days as of {EXTRACT}? Show {ctext}.",
                "abbreviated": f"undelivered parcels, {EXTRACT} - ShipDate > {n}d -> {ctext}",
                "business_terminology": f"Aged in-transit consignments at extract ({EXTRACT}): no POD and older than "
                                        f"{n} days. Columns: {ctext}.",
                "ambiguous": f"Which shipments have been in transit more than {n} days as of the data extract? Columns: "
                             f"{ctext}.",
                "compound": f"Keep shipments without a DeliveredDate, compute days from ShipDate to {EXTRACT}, keep those "
                            f"above {n}: {ctext}.",
            },
        }[kind]
        f.add(template="fulfilment_lead_time", task_type=f"lead_time_{kind}", category="calculation",
              difficulty="intermediate" if kind != "delivery_by_channel" else "advanced", tables=tables, texts=T,
              oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "days"},
              rule_ids=["ECO-009", "ECO-017"] + (["ECO-015"] if kind == "in_transit" else []) +
                       (["ECO-003"] if kind == "carrier_avg" else []),
              params={"kind": kind, "start": lo, "end": hi, "threshold_days": n}, context={"as_of_date": EXTRACT})


def _t_fee_rate(f: SpecFactory) -> None:
    inst = [("EUR", "2024", "PaymentMethod"), ("GBP", "2023", "PaymentMethod"), ("USD", "2024", "PaymentMethod"),
            ("EUR", "2025", "SalesChannel"), ("SEK", "2024", "PaymentMethod"), ("EUR", "2023", "SalesChannel")]
    for ccy, year, dim in inst:
        key = "p.PaymentMethod" if dim == "PaymentMethod" else "o.SalesChannel"
        sql = (f"SELECT {key} AS {dim}, COUNT(*) AS captured_payments, SUM(p.Amount) AS captured_amount,\n"
               "       SUM(p.ProcessorFee) AS processor_fees, SUM(p.ProcessorFee) / SUM(p.Amount) AS fee_rate\n"
               "FROM Payment p JOIN SalesOrder o ON o.OrderID = p.OrderID\n"
               f"WHERE p.PaymentStatus = 'captured' AND o.CurrencyCode = '{ccy}' AND strftime('%Y', p.PaymentDate) = '{year}'\n"
               f"GROUP BY {key}")
        pd_ = (f"p = Payment[(Payment['PaymentStatus'] == 'captured') & (Payment['PaymentDate'].dt.year == {year})]\n"
               "p = p.merge(SalesOrder[['OrderID', 'CurrencyCode', 'SalesChannel']], on='OrderID')\n"
               f"p = p[p['CurrencyCode'] == '{ccy}']\n"
               f"result = p.groupby('{dim}').agg(captured_payments=('PaymentID', 'count'), captured_amount=('Amount', 'sum'),\n"
               "                                 processor_fees=('ProcessorFee', 'sum')).reset_index()\n"
               "result['fee_rate'] = result['processor_fees'] / result['captured_amount']\n")

        def oracle(t, ccy=ccy, year=year, dim=dim):
            orders = {o["OrderID"]: o for o in t["SalesOrder"]}
            acc: dict[str, list] = {}
            for p in t["Payment"]:
                o = orders.get(p["OrderID"])
                if p["PaymentStatus"] != "captured" or o is None or o["CurrencyCode"] != ccy or p["PaymentDate"][:4] != year:
                    continue
                a = acc.setdefault(p[dim] if dim == "PaymentMethod" else o[dim], [0, 0.0, 0.0])
                a[0] += 1
                a[1] += p["Amount"]
                a[2] += p["ProcessorFee"]
            return frame([dim, "captured_payments", "captured_amount", "processor_fees", "fee_rate"],
                         [[k, n, a, fe, fe / a] for k, (n, a, fe) in sorted(acc.items())])

        w = "payment method" if dim == "PaymentMethod" else "sales channel"
        cols = f"{dim}, captured_payments, captured_amount, processor_fees, fee_rate"
        texts = {
            "formal": f"For captured payments dated in {year} on {ccy} orders, report by {w} the number of captured "
                      f"payments, captured amount, processor fees and the fee rate computed as total fees divided by "
                      f"total captured amount. Return {cols}.",
            "conversational": f"What are we paying in processor fees per {w} on {ccy} payments in {year}? Give counts, "
                              f"captured amount, fees and the overall fee rate (fees / amount): {cols}.",
            "abbreviated": f"{year} captured {ccy} payments by {dim}: count, amount, fees, fees/amount -> {cols}",
            "business_terminology": f"Payment cost analysis ({ccy}, {year}) by {w}: captured volume, MDR-style fees and "
                                    f"blended take rate (sum of fees over sum of volume; failed attempts excluded). "
                                    f"Columns: {cols}.",
            "compound": f"Filter Payment to captured rows dated in {year}, join to SalesOrder to keep {ccy} orders, "
                        f"aggregate count, amount and fees by {w}, then divide fees by amount: {cols}.",
        }
        f.add(template="processor_fee_rate", task_type="fee_rate_ratio_of_sums", category="aggregation",
              difficulty="intermediate", tables=["Payment", "SalesOrder"], texts=texts, oracle=oracle,
              fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": ["captured_payments", "captured_amount", "processor_fees",
                                                            "fee_rate"],
                        "units": f"{ccy} / ratio", "currency_basis": ccy},
              rule_ids=["ECO-006", "ECO-008", "ECO-013"], params={"currency": ccy, "year": year, "dim": dim})


def _t_top_customers(f: SpecFactory) -> None:
    inst = [(5, "EUR", "2024-01-01", "2024-12-31"), (3, "GBP", "2023-01-01", "2025-06-30"),
            (10, "EUR", "2023-01-01", "2023-12-31"), (5, "USD", "2024-07-01", "2025-06-30"),
            (3, "EUR", "2024-11-01", "2024-12-31"), (4, "SEK", "2023-01-01", "2025-06-30")]
    for n, ccy, lo, hi in inst:
        sql = ("WITH ord AS (\n"
               "  SELECT o.OrderID, o.CustomerID, SUM(l.Qty * l.UnitPrice - l.LineDiscount) AS merch\n"
               "  FROM SalesOrder o JOIN OrderLine l ON l.OrderID = o.OrderID\n"
               f"  WHERE o.OrderStatus <> 'cancelled' AND o.CurrencyCode = '{ccy}' AND o.OrderDate BETWEEN '{lo}' AND '{hi}'\n"
               "  GROUP BY o.OrderID, o.CustomerID\n), ref AS (\n"
               "  SELECT OrderID, SUM(MerchandiseAmount) AS refunded FROM Refund WHERE RefundStatus = 'processed' GROUP BY OrderID\n)\n"
               "SELECT ord.CustomerID, c.CountryCode, SUM(ord.merch - COALESCE(ref.refunded, 0)) AS net_spend\n"
               "FROM ord LEFT JOIN ref ON ref.OrderID = ord.OrderID JOIN Customer c ON c.CustomerID = ord.CustomerID\n"
               f"GROUP BY ord.CustomerID, c.CountryCode\nORDER BY net_spend DESC, ord.CustomerID ASC\nLIMIT {n}")
        pd_ = (f"o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['CurrencyCode'] == '{ccy}')\n"
               f"               & (SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}')]\n"
               "l = OrderLine.merge(o[['OrderID', 'CustomerID']], on='OrderID')\n"
               "l['merch'] = l['Qty'] * l['UnitPrice'] - l['LineDiscount']\n"
               "spend = l.groupby('CustomerID')['merch'].sum()\n"
               "rf = Refund[(Refund['RefundStatus'] == 'processed')].merge(o[['OrderID', 'CustomerID']], on='OrderID')\n"
               "spend = spend.sub(rf.groupby('CustomerID')['MerchandiseAmount'].sum(), fill_value=0.0)\n"
               "res = spend.rename('net_spend').reset_index().merge(Customer[['CustomerID', 'CountryCode']], on='CustomerID')\n"
               f"result = res.sort_values(['net_spend', 'CustomerID'], ascending=[False, True]).head({n})[['CustomerID', 'CountryCode', 'net_spend']]\n")

        def oracle(t, n=n, ccy=ccy, lo=lo, hi=hi):
            orders, lines, _, refs, _ = _idx(t)
            custs = {c["CustomerID"]: c for c in t["Customer"]}
            acc: dict[str, float] = defaultdict(float)
            for oid, o in orders.items():
                if o["OrderStatus"] == "cancelled" or o["CurrencyCode"] != ccy or not lo <= o["OrderDate"] <= hi or not lines[oid]:
                    continue
                acc[o["CustomerID"]] += _merch(lines[oid]) - _refunded(refs[oid], "merch")
            ranked = sorted(acc.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
            return frame(["CustomerID", "CountryCode", "net_spend"], [[c, custs[c]["CountryCode"], v] for c, v in ranked])

        cols = "CustomerID, CountryCode, net_spend"
        texts = {
            "formal": f"Rank customers by net spend on {ccy} orders placed {lo} to {hi}: merchandise value of their "
                      f"non-cancelled orders minus processed refunds' MerchandiseAmount on those orders (any refund "
                      f"date). Return the top {n} as {cols}, sorted by net_spend descending then CustomerID ascending.",
            "conversational": f"Who are our top {n} {ccy} customers for orders placed between {lo} and {hi}, after taking "
                              f"off what we refunded them on those orders? Biggest first, ties by CustomerID: {cols}.",
            "abbreviated": f"top {n} customers, {ccy} orders {lo}..{hi}, net spend (merch - processed merch refunds on "
                           f"those orders), desc, CustomerID asc -> {cols}",
            "business_terminology": f"Top-{n} customer value ranking ({ccy} book, order cohort {lo} to {hi}): net "
                                    f"merchandise spend after processed returns/refunds, ex-VAT, cancellations out; "
                                    f"deterministic tie-break on CustomerID. Columns: {cols}.",
            "compound": f"Total merchandise per customer over non-cancelled {ccy} orders dated {lo}..{hi}, subtract "
                        f"processed refund merchandise on those same orders, attach CountryCode, sort descending (ties "
                        f"by CustomerID) and keep {n}: {cols}.",
        }
        f.add(template="top_customers_net_spend", task_type="top_n_ranking", category="aggregation",
              difficulty="intermediate", tables=["SalesOrder", "OrderLine", "Refund", "Customer"], texts=texts,
              oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_, compare={"order_matters": True},
              contract={"output_grain": ["CustomerID"], "measures": ["net_spend"], "units": ccy, "currency_basis": ccy,
                        "revenue_basis": "merchandise value ex tax ex shipping"},
              rule_ids=["ECO-002", "ECO-003", "ECO-004", "ECO-013", "ECO-014"],
              params={"n": n, "currency": ccy, "start": lo, "end": hi})


def _t_duplicates(f: SpecFactory) -> None:
    for kind in ("list", "by_currency", "orders_affected"):
        base = ("SELECT p.OrderID, p.PaymentMethod, p.Amount, p.PaymentDate, COUNT(*) AS captures\n"
                "  FROM Payment p WHERE p.PaymentStatus = 'captured'\n"
                "  GROUP BY p.OrderID, p.PaymentMethod, p.Amount, p.PaymentDate HAVING COUNT(*) > 1")
        pbase = ("p = Payment[Payment['PaymentStatus'] == 'captured']\n"
                 "g = p.groupby(['OrderID', 'PaymentMethod', 'Amount', 'PaymentDate']).size().reset_index(name='captures')\n"
                 "g = g[g['captures'] > 1]\n")
        if kind == "list":
            sql = base.replace("\n  ", "\n")
            pd_ = pbase + "result = g\n"
            cols = ["OrderID", "PaymentMethod", "Amount", "PaymentDate", "captures"]
            tables = ["Payment"]
        elif kind == "by_currency":
            sql = (f"WITH d AS (\n  {base}\n)\n"
                   "SELECT o.CurrencyCode, COUNT(*) AS duplicate_groups, SUM(d.Amount * (d.captures - 1)) AS duplicated_amount\n"
                   "FROM d JOIN SalesOrder o ON o.OrderID = d.OrderID\nGROUP BY o.CurrencyCode")
            pd_ = (pbase + "g = g.merge(SalesOrder[['OrderID', 'CurrencyCode']], on='OrderID')\n"
                   "g['dup_amount'] = g['Amount'] * (g['captures'] - 1)\n"
                   "result = g.groupby('CurrencyCode').agg(duplicate_groups=('OrderID', 'count'), duplicated_amount=('dup_amount', 'sum')).reset_index()\n")
            cols = ["CurrencyCode", "duplicate_groups", "duplicated_amount"]
            tables = ["Payment", "SalesOrder"]
        else:
            sql = (f"WITH d AS (\n  {base}\n)\n"
                   "SELECT o.SalesChannel, COUNT(DISTINCT d.OrderID) AS orders_affected\n"
                   "FROM d JOIN SalesOrder o ON o.OrderID = d.OrderID\nGROUP BY o.SalesChannel")
            pd_ = (pbase + "g = g.merge(SalesOrder[['OrderID', 'SalesChannel']], on='OrderID')\n"
                   "result = g.groupby('SalesChannel', dropna=False)['OrderID'].nunique().reset_index(name='orders_affected')\n")
            cols = ["SalesChannel", "orders_affected"]
            tables = ["Payment", "SalesOrder"]

        def oracle(t, kind=kind, cols=cols):
            groups: dict[tuple, int] = defaultdict(int)
            for p in t["Payment"]:
                if p["PaymentStatus"] == "captured":
                    groups[(p["OrderID"], p["PaymentMethod"], p["Amount"], p["PaymentDate"])] += 1
            dups = {k: c for k, c in groups.items() if c > 1}
            if kind == "list":
                return frame(cols, [[*k, c] for k, c in sorted(dups.items())])
            orders = {o["OrderID"]: o for o in t["SalesOrder"]}
            acc: dict[Any, list] = {}
            for (oid, m, amt, d), c in dups.items():
                if oid not in orders:
                    continue
                if kind == "by_currency":
                    a = acc.setdefault(orders[oid]["CurrencyCode"], [0, 0.0])
                    a[0] += 1
                    a[1] += amt * (c - 1)
                else:
                    acc.setdefault(orders[oid]["SalesChannel"], set()).add(oid)
            if kind == "by_currency":
                return frame(cols, [[k, n, v] for k, (n, v) in sorted(acc.items())])
            return frame(cols, [[k, len(v)] for k, v in sorted(acc.items(), key=lambda kv: str(kv[0]))])

        ctext = ", ".join(cols)
        T = {
            "list": ("List suspected duplicate captures: groups of two or more captured payments sharing OrderID, "
                     "PaymentMethod, Amount and PaymentDate. Return {c}."),
            "by_currency": ("Summarise suspected duplicate captures (same OrderID, PaymentMethod, Amount and PaymentDate, "
                            "captured, at least twice) by the order's CurrencyCode: number of duplicate groups and the "
                            "duplicated amount (Amount x (captures - 1)). Return {c}."),
            "orders_affected": ("Count, per SalesChannel, the orders that have at least one suspected duplicate capture "
                                "(two or more captured payments with the same OrderID, PaymentMethod, Amount and "
                                "PaymentDate). Return {c}."),
        }[kind].format(c=ctext)
        texts = {
            "formal": T,
            "conversational": "Looks like the processor may have charged some customers twice. " +
                              {"list": f"Find captured payments repeated with the same order, method, amount and date, "
                                       f"and how many times: {ctext}.",
                               "by_currency": f"Per order currency, how many duplicate groups and how much was taken "
                                              f"twice (extra copies only)? {ctext}.",
                               "orders_affected": f"How many orders per channel are affected? {ctext}."}[kind],
            "abbreviated": {"list": f"dup captures key (OrderID, PaymentMethod, Amount, PaymentDate), count>1 -> {ctext}",
                            "by_currency": f"dup captures by order ccy: groups, Amount*(n-1) -> {ctext}",
                            "orders_affected": f"orders w/ dup captures by channel -> {ctext}"}[kind],
            "business_terminology": "Payments control - duplicate settlement detection on the documented key "
                                    "(order, tender, amount, value date; captured only). " +
                                    {"list": f"Exception list: {ctext}.", "by_currency": f"Exposure by currency: {ctext}.",
                                     "orders_affected": f"Orders impacted by channel: {ctext}."}[kind],
            "compound": "Filter to captured payments, group by OrderID, PaymentMethod, Amount and PaymentDate, keep "
                        "groups with more than one row, then " +
                        {"list": f"output {ctext}.", "by_currency": f"join to the order's currency and total groups and "
                                                                    f"Amount*(captures-1): {ctext}.",
                         "orders_affected": f"count distinct orders per SalesChannel: {ctext}."}[kind],
        }
        f.add(template="duplicate_capture_detection", task_type="duplicate_detection", category="validation",
              difficulty="intermediate", tables=tables, texts=texts, oracle=oracle,
              fixtures=["clean_a", "edge", "quality"], sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "order currency"},
              rule_ids=["ECO-006", "ECO-011"], eval_tags=["financial_edge_case"], params={"kind": kind})


def _t_currency_cleaning(f: SpecFactory) -> None:
    for kind in ("counts", "invalid", "merch_by_code"):
        if kind == "counts":
            sql = ("SELECT UPPER(TRIM(CurrencyCode)) AS CurrencyCode, COUNT(*) AS orders\nFROM SalesOrder\n"
                   "GROUP BY UPPER(TRIM(CurrencyCode))")
            pd_ = ("std = SalesOrder['CurrencyCode'].str.strip().str.upper()\n"
                   "result = std.value_counts().rename_axis('CurrencyCode').reset_index(name='orders')\n")
            cols = ["CurrencyCode", "orders"]
            tables = ["SalesOrder"]
        elif kind == "invalid":
            sql = ("SELECT o.OrderID, o.CurrencyCode AS raw_code, UPPER(TRIM(o.CurrencyCode)) AS standardised_code\n"
                   "FROM SalesOrder o\nLEFT JOIN Currency c ON c.CurrencyCode = UPPER(TRIM(o.CurrencyCode))\n"
                   "WHERE c.CurrencyCode IS NULL")
            pd_ = ("o = SalesOrder.assign(standardised_code=SalesOrder['CurrencyCode'].str.strip().str.upper())\n"
                   "o = o[~o['standardised_code'].isin(Currency['CurrencyCode'])]\n"
                   "result = o[['OrderID', 'CurrencyCode', 'standardised_code']]\n")
            cols = ["OrderID", "raw_code", "standardised_code"]
            tables = ["SalesOrder", "Currency"]
        else:
            sql = ("SELECT c.CurrencyCode, COUNT(DISTINCT o.OrderID) AS orders,\n"
                   "       SUM(l.Qty * l.UnitPrice - l.LineDiscount) AS merchandise_value\n"
                   "FROM SalesOrder o\nJOIN Currency c ON c.CurrencyCode = UPPER(TRIM(o.CurrencyCode))\n"
                   "JOIN OrderLine l ON l.OrderID = o.OrderID\n"
                   "WHERE o.OrderStatus <> 'cancelled' AND strftime('%Y', o.OrderDate) = '2024'\nGROUP BY c.CurrencyCode")
            pd_ = ("o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['OrderDate'].dt.year == 2024)]\n"
                   "o = o.assign(code=o['CurrencyCode'].str.strip().str.upper())\n"
                   "o = o[o['code'].isin(Currency['CurrencyCode'])]\n"
                   "l = OrderLine.merge(o[['OrderID', 'code']], on='OrderID')\n"
                   "l['v'] = l['Qty'] * l['UnitPrice'] - l['LineDiscount']\n"
                   "result = l.groupby('code').agg(orders=('OrderID', 'nunique'), merchandise_value=('v', 'sum')).reset_index()\n")
            cols = ["CurrencyCode", "orders", "merchandise_value"]
            tables = ["SalesOrder", "Currency", "OrderLine"]

        def oracle(t, kind=kind, cols=cols):
            valid = {c["CurrencyCode"] for c in t["Currency"]}
            if kind == "counts":
                acc: dict[str, int] = defaultdict(int)
                for o in t["SalesOrder"]:
                    acc[clean_code(o["CurrencyCode"])] += 1
                return frame(cols, sorted(acc.items()))
            if kind == "invalid":
                return frame(cols, [[o["OrderID"], o["CurrencyCode"], clean_code(o["CurrencyCode"])]
                                    for o in t["SalesOrder"] if clean_code(o["CurrencyCode"]) not in valid])
            _, lines, *_ = _idx(t)
            acc2: dict[str, list] = {}
            for o in t["SalesOrder"]:
                code = clean_code(o["CurrencyCode"])
                if o["OrderStatus"] == "cancelled" or o["OrderDate"][:4] != "2024" or code not in valid or not lines[o["OrderID"]]:
                    continue
                a = acc2.setdefault(code, [0, 0.0])
                a[0] += 1
                a[1] += _merch(lines[o["OrderID"]])
            return frame(cols, [[k, n, v] for k, (n, v) in sorted(acc2.items())])

        ctext = ", ".join(cols)
        texts = {
            "counts": {
                "formal": "Standardise SalesOrder.CurrencyCode by trimming whitespace and upper-casing (never lower-case) "
                          "and count orders per standardised code. Return CurrencyCode, orders.",
                "conversational": "Currency codes on orders are a bit inconsistent (spaces, lower case). Clean them up "
                                  "with trim + upper case and count orders per code: CurrencyCode, orders.",
                "abbreviated": "orders per UPPER(TRIM(CurrencyCode)) -> CurrencyCode, orders",
                "business_terminology": "ISO currency reference-data normalisation on the order book (trim, upper) and "
                                        "volume by normalised code. Columns: CurrencyCode, orders.",
                "compound": "Trim and upper-case every CurrencyCode on SalesOrder, then group by the result and count "
                            "orders: CurrencyCode, orders.",
            },
            "invalid": {
                "formal": "List orders whose CurrencyCode, after trimming and upper-casing, does not exist in Currency. "
                          "Return OrderID, the raw code and the standardised code.",
                "conversational": "Which orders have a currency code that's still not a real one even after tidying "
                                  "(trim + caps)? Show OrderID, raw_code, standardised_code.",
                "abbreviated": "orders w/ UPPER(TRIM(CurrencyCode)) not in Currency -> OrderID, raw_code, "
                               "standardised_code",
                "business_terminology": "Referential-integrity exceptions on order currency after standardisation "
                                        "(unknown ISO codes). Columns: OrderID, raw_code, standardised_code.",
                "compound": "Standardise each order's CurrencyCode, anti-join to Currency on the standardised value, and "
                            "output OrderID, raw_code, standardised_code for the unmatched orders.",
            },
            "merch_by_code": {
                "formal": "For non-cancelled orders placed in 2024, standardise CurrencyCode (trim, upper), keep orders "
                          "whose standardised code exists in Currency, and report per code the number of orders and "
                          "merchandise value (Qty * UnitPrice - LineDiscount). Return CurrencyCode, orders, "
                          "merchandise_value.",
                "conversational": "After fixing up the currency codes (trim + upper), how many 2024 orders and how much "
                                  "merchandise per valid currency? Skip cancelled orders and unknown codes: CurrencyCode, "
                                  "orders, merchandise_value.",
                "abbreviated": "2024 non-cancelled orders, std ccy in Currency: count + merch value by code -> "
                               "CurrencyCode, orders, merchandise_value",
                "business_terminology": "2024 merchandise revenue by settlement currency after code standardisation; "
                                        "unresolvable codes excluded, no FX translation. Columns: CurrencyCode, orders, "
                                        "merchandise_value.",
                "compound": "Filter non-cancelled 2024 orders, standardise and validate CurrencyCode against Currency, "
                            "join lines, and aggregate order count and merchandise value per code: CurrencyCode, orders, "
                            "merchandise_value.",
            },
        }[kind]
        f.add(template="currency_code_standardisation", task_type="code_standardisation", category="cleaning",
              difficulty="basic" if kind == "counts" else "intermediate", tables=tables, texts=texts, oracle=oracle,
              fixtures=["clean_a", "clean_b", "quality"], sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["ECO-012"] + (["ECO-002", "ECO-003", "ECO-013"] if kind == "merch_by_code" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind})


def _t_profiling(f: SpecFactory) -> None:
    for kind in ("null_counts", "country_completeness", "orphans", "order_nulls_by_year"):
        if kind == "null_counts":
            sql = ("SELECT 'SalesOrder' AS table_name, 'SalesChannel' AS column_name, SUM(CASE WHEN SalesChannel IS NULL THEN 1 ELSE 0 END) AS null_count FROM SalesOrder\n"
                   "UNION ALL SELECT 'SalesOrder', 'PromoCode', SUM(CASE WHEN PromoCode IS NULL THEN 1 ELSE 0 END) FROM SalesOrder\n"
                   "UNION ALL SELECT 'Customer', 'Segment', SUM(CASE WHEN Segment IS NULL THEN 1 ELSE 0 END) FROM Customer\n"
                   "UNION ALL SELECT 'Customer', 'RegisteredOn', SUM(CASE WHEN RegisteredOn IS NULL THEN 1 ELSE 0 END) FROM Customer\n"
                   "UNION ALL SELECT 'Shipment', 'DeliveredDate', SUM(CASE WHEN DeliveredDate IS NULL THEN 1 ELSE 0 END) FROM Shipment")
            pd_ = ("checks = [('SalesOrder', SalesOrder, 'SalesChannel'), ('SalesOrder', SalesOrder, 'PromoCode'),\n"
                   "          ('Customer', Customer, 'Segment'), ('Customer', Customer, 'RegisteredOn'),\n"
                   "          ('Shipment', Shipment, 'DeliveredDate')]\n"
                   "result = pd.DataFrame([(t, c, int(df[c].isna().sum())) for t, df, c in checks],\n"
                   "                      columns=['table_name', 'column_name', 'null_count'])\n")
            cols = ["table_name", "column_name", "null_count"]
            tables = ["SalesOrder", "Customer", "Shipment"]
        elif kind == "country_completeness":
            sql = ("SELECT CountryCode, COUNT(*) AS customers,\n"
                   "       SUM(CASE WHEN Segment IS NULL THEN 1 ELSE 0 END) AS missing_segment,\n"
                   "       SUM(CASE WHEN RegisteredOn IS NULL THEN 1 ELSE 0 END) AS missing_registered_on\n"
                   "FROM Customer\nGROUP BY CountryCode")
            pd_ = ("result = Customer.groupby('CountryCode').agg(customers=('CustomerID', 'count'),\n"
                   "    missing_segment=('Segment', lambda s: s.isna().sum()),\n"
                   "    missing_registered_on=('RegisteredOn', lambda s: s.isna().sum())).reset_index()\n")
            cols = ["CountryCode", "customers", "missing_segment", "missing_registered_on"]
            tables = ["Customer"]
        elif kind == "orphans":
            sql = ("SELECT 'OrderLine' AS table_name, COUNT(*) AS orphan_rows FROM OrderLine l\n"
                   "  WHERE NOT EXISTS (SELECT 1 FROM SalesOrder o WHERE o.OrderID = l.OrderID)\n"
                   "UNION ALL SELECT 'Payment', COUNT(*) FROM Payment p\n"
                   "  WHERE NOT EXISTS (SELECT 1 FROM SalesOrder o WHERE o.OrderID = p.OrderID)\n"
                   "UNION ALL SELECT 'Refund', COUNT(*) FROM Refund r\n"
                   "  WHERE NOT EXISTS (SELECT 1 FROM SalesOrder o WHERE o.OrderID = r.OrderID)\n"
                   "UNION ALL SELECT 'Shipment', COUNT(*) FROM Shipment s\n"
                   "  WHERE NOT EXISTS (SELECT 1 FROM SalesOrder o WHERE o.OrderID = s.OrderID)")
            pd_ = ("ids = SalesOrder['OrderID']\n"
                   "result = pd.DataFrame([(name, int((~df['OrderID'].isin(ids)).sum())) for name, df in\n"
                   "                       [('OrderLine', OrderLine), ('Payment', Payment), ('Refund', Refund), ('Shipment', Shipment)]],\n"
                   "                      columns=['table_name', 'orphan_rows'])\n")
            cols = ["table_name", "orphan_rows"]
            tables = ["SalesOrder", "OrderLine", "Payment", "Refund", "Shipment"]
        else:
            sql = ("SELECT strftime('%Y', OrderDate) AS order_year, COUNT(*) AS orders,\n"
                   "       SUM(CASE WHEN SalesChannel IS NULL THEN 1 ELSE 0 END) AS missing_channel,\n"
                   "       SUM(CASE WHEN PromoCode IS NOT NULL THEN 1 ELSE 0 END) AS with_promo\n"
                   "FROM SalesOrder\nGROUP BY strftime('%Y', OrderDate)")
            pd_ = ("o = SalesOrder.assign(order_year=SalesOrder['OrderDate'].dt.strftime('%Y'))\n"
                   "result = o.groupby('order_year').agg(orders=('OrderID', 'count'),\n"
                   "    missing_channel=('SalesChannel', lambda s: s.isna().sum()),\n"
                   "    with_promo=('PromoCode', lambda s: s.notna().sum())).reset_index()\n")
            cols = ["order_year", "orders", "missing_channel", "with_promo"]
            tables = ["SalesOrder"]

        def oracle(t, kind=kind, cols=cols):
            if kind == "null_counts":
                spec = [("SalesOrder", "SalesChannel"), ("SalesOrder", "PromoCode"), ("Customer", "Segment"),
                        ("Customer", "RegisteredOn"), ("Shipment", "DeliveredDate")]
                return frame(cols, [[tb, c, sum(1 for r in t[tb] if r[c] is None)] for tb, c in spec])
            if kind == "country_completeness":
                acc: dict[str, list] = {}
                for c in t["Customer"]:
                    a = acc.setdefault(c["CountryCode"], [0, 0, 0])
                    a[0] += 1
                    a[1] += c["Segment"] is None
                    a[2] += c["RegisteredOn"] is None
                return frame(cols, [[k, *v] for k, v in sorted(acc.items())])
            if kind == "orphans":
                ids = {o["OrderID"] for o in t["SalesOrder"]}
                return frame(cols, [[tb, sum(1 for r in t[tb] if r["OrderID"] not in ids)]
                                    for tb in ("OrderLine", "Payment", "Refund", "Shipment")])
            acc2: dict[str, list] = {}
            for o in t["SalesOrder"]:
                a = acc2.setdefault(o["OrderDate"][:4], [0, 0, 0])
                a[0] += 1
                a[1] += o["SalesChannel"] is None
                a[2] += o["PromoCode"] is not None
            return frame(cols, [[k, *v] for k, v in sorted(acc2.items())])

        ctext = ", ".join(cols)
        texts = {
            "null_counts": {
                "formal": "Profile completeness: count NULL values in SalesOrder.SalesChannel, SalesOrder.PromoCode, "
                          "Customer.Segment, Customer.RegisteredOn and Shipment.DeliveredDate, one row per column in that "
                          "order. Return table_name, column_name, null_count.",
                "conversational": "How many blanks (NULLs) do we have in SalesChannel and PromoCode on orders, Segment and "
                                  "RegisteredOn on customers, and DeliveredDate on shipments? One row each: table_name, "
                                  "column_name, null_count.",
                "abbreviated": "null counts: SalesOrder.SalesChannel, SalesOrder.PromoCode, Customer.Segment, "
                               "Customer.RegisteredOn, Shipment.DeliveredDate -> table_name, column_name, null_count",
                "business_terminology": "Data-completeness KPI for key optional attributes (channel, promo, segment, "
                                        "registration date, proof of delivery): NULL counts per column. Columns: "
                                        "table_name, column_name, null_count.",
                "compound": "For each of the five listed columns compute the number of NULL rows, then stack the results "
                            "into one table: table_name, column_name, null_count.",
            },
            "country_completeness": {
                "formal": "For each Customer.CountryCode, count customers and those with NULL Segment and NULL "
                          "RegisteredOn. Return CountryCode, customers, missing_segment, missing_registered_on.",
                "conversational": "By country, how many customers do we have and how many are missing a segment or a "
                                  "registration date? Columns: CountryCode, customers, missing_segment, "
                                  "missing_registered_on.",
                "abbreviated": "customers by CountryCode: count, null Segment, null RegisteredOn -> CountryCode, "
                               "customers, missing_segment, missing_registered_on",
                "business_terminology": "Customer master completeness by market: record count and gaps in segment and "
                                        "registration date. Columns: CountryCode, customers, missing_segment, "
                                        "missing_registered_on.",
                "compound": "Group Customer by CountryCode, count rows, and count NULLs in Segment and RegisteredOn: "
                            "CountryCode, customers, missing_segment, missing_registered_on.",
            },
            "orphans": {
                "formal": "Count orphan rows whose OrderID has no matching SalesOrder in OrderLine, Payment, Refund and "
                          "Shipment (one row per table, in that order). Return table_name, orphan_rows.",
                "conversational": "Do any lines, payments, refunds or shipments point at orders that don't exist? Count "
                                  "them per table: table_name, orphan_rows.",
                "abbreviated": "orphan OrderID counts in OrderLine, Payment, Refund, Shipment -> table_name, orphan_rows",
                "business_terminology": "Referential-integrity check of order children against SalesOrder: orphan "
                                        "record counts by table. Columns: table_name, orphan_rows.",
                "compound": "For each child table (OrderLine, Payment, Refund, Shipment) anti-join to SalesOrder on "
                            "OrderID and count the unmatched rows: table_name, orphan_rows.",
            },
            "order_nulls_by_year": {
                "formal": "By order year (YYYY of OrderDate), count orders, orders with NULL SalesChannel and orders "
                          "with a PromoCode. Return order_year, orders, missing_channel, with_promo.",
                "conversational": "Per year, how many orders, how many are missing a sales channel and how many used a "
                                  "promo code? order_year, orders, missing_channel, with_promo.",
                "abbreviated": "orders by year: count, null SalesChannel, non-null PromoCode -> order_year, orders, "
                               "missing_channel, with_promo",
                "business_terminology": "Order header attribute coverage by year: channel attribution gaps and promo "
                                        "penetration (counts). Columns: order_year, orders, missing_channel, with_promo.",
                "compound": "Derive the year from OrderDate, then per year count orders, NULL SalesChannel values and "
                            "non-NULL PromoCode values: order_year, orders, missing_channel, with_promo.",
            },
        }[kind]
        f.add(template="completeness_profiling", task_type=f"profiling_{kind}", category="validation",
              difficulty="basic" if kind != "orphans" else "intermediate", tables=tables, texts=texts, oracle=oracle,
              fixtures=["clean_a", "clean_b", "quality"], sql=sql, pandas=pd_,
              contract={"output_grain": cols[:2] if kind == "null_counts" else cols[:1],
                        "measures": cols[2:] if kind == "null_counts" else cols[1:], "units": "rows"},
              rule_ids=["ECO-016"], eval_tags=["financial_edge_case"] if kind == "orphans" else [], params={"kind": kind})


def _t_pivot(f: SpecFactory) -> None:
    inst = [("orders", None, "2024"), ("merch", "EUR", "2023"), ("orders", None, "2023"), ("merch", "GBP", "2024")]
    for measure, ccy, year in inst:
        if measure == "orders":
            val_sql = "1"
            src = "FROM SalesOrder o\n"
            cf = ""
            pval = ("o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['OrderDate'].dt.year == " + year + ")].copy()\n"
                    "o['v'] = 1\n")
            zero = "0"
        else:
            val_sql = "(l.Qty * l.UnitPrice - l.LineDiscount)"
            src = "FROM SalesOrder o JOIN OrderLine l ON l.OrderID = o.OrderID\n"
            cf = f" AND o.CurrencyCode = '{ccy}'"
            pval = ("o = SalesOrder[(SalesOrder['OrderStatus'] != 'cancelled') & (SalesOrder['OrderDate'].dt.year == " + year + ")\n"
                    f"               & (SalesOrder['CurrencyCode'] == '{ccy}')]\n"
                    "o = o.merge(OrderLine, on='OrderID')\n"
                    "o['v'] = o['Qty'] * o['UnitPrice'] - o['LineDiscount']\n")
            zero = "0.0"
        qexpr = "(CAST(strftime('%m', o.OrderDate) AS INTEGER) + 2) / 3"
        qcols = ",\n".join(f"       SUM(CASE WHEN {qexpr} = {q} THEN {val_sql} ELSE {zero} END) AS q{q}" for q in range(1, 5))
        sql = (f"SELECT o.SalesChannel,\n{qcols}\n" + src +
               f"WHERE o.OrderStatus <> 'cancelled' AND strftime('%Y', o.OrderDate) = '{year}'{cf}\nGROUP BY o.SalesChannel")
        pd_ = (pval + "o['quarter'] = o['OrderDate'].dt.quarter\n"
               "pv = o.pivot_table(index='SalesChannel', columns='quarter', values='v', aggfunc='sum', fill_value=0)\n"
               "pv = pv.reindex(columns=[1, 2, 3, 4], fill_value=0)\n"
               "pv.columns = ['q1', 'q2', 'q3', 'q4']\n"
               "result = pv.reset_index()\n")

        def oracle(t, measure=measure, ccy=ccy, year=year):
            _, lines, *_ = _idx(t)
            acc: dict[str, list] = {}
            for o in t["SalesOrder"]:
                if o["OrderStatus"] == "cancelled" or o["OrderDate"][:4] != year or (ccy and o["CurrencyCode"] != ccy):
                    continue
                q = (int(o["OrderDate"][5:7]) + 2) // 3
                if measure == "orders":
                    acc.setdefault(o["SalesChannel"], [0, 0, 0, 0])[q - 1] += 1
                elif lines[o["OrderID"]]:
                    acc.setdefault(o["SalesChannel"], [0, 0, 0, 0])[q - 1] += _merch(lines[o["OrderID"]])
            return frame(["SalesChannel", "q1", "q2", "q3", "q4"], [[k, *v] for k, v in sorted(acc.items())])

        what = "the number of non-cancelled orders" if measure == "orders" else \
            f"merchandise value (Qty * UnitPrice - LineDiscount) of non-cancelled {ccy} orders"
        cols = "SalesChannel, q1, q2, q3, q4"
        texts = {
            "formal": f"Pivot {what} placed in {year} by SalesChannel (rows) and calendar quarter of OrderDate (columns "
                      f"q1..q4, 0 when empty). Return {cols}.",
            "conversational": f"Can you show {what} for {year} with channels down the side and the four quarters across? "
                              f"Zeros where there's nothing. Columns: {cols}.",
            "abbreviated": f"{year} pivot: {('orders' if measure == 'orders' else ccy + ' merch value')} by channel x "
                           f"calendar quarter, 0-fill -> {cols}",
            "business_terminology": f"Quarterly channel phasing for {year}: {what} by channel x quarter, zero-filled "
                                    f"matrix. Columns: {cols}.",
            "compound": f"Filter non-cancelled {year} orders{(' in ' + ccy) if ccy else ''}, compute the calendar quarter "
                        f"of each order date, aggregate {('orders' if measure == 'orders' else 'merchandise value')} by "
                        f"channel and quarter, and spread quarters into columns q1..q4: {cols}.",
        }
        f.add(template="channel_quarter_pivot", task_type="pivot_calendar_quarter", category="reshaping",
              difficulty="intermediate", tables=["SalesOrder"] + (["OrderLine"] if measure == "merch" else []),
              texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql, pandas=pd_,
              contract={"output_grain": ["SalesChannel"], "measures": ["q1", "q2", "q3", "q4"],
                        "units": "orders" if measure == "orders" else ccy, "currency_basis": ccy},
              rule_ids=["ECO-003", "ECO-017"] + (["ECO-002", "ECO-013"] if measure == "merch" else []),
              params={"measure": measure, "currency": ccy, "year": year})


def _t_status_window(f: SpecFactory) -> None:
    inst = [(("delivered", "refunded"), "2024-02-28", "2024-03-01"), (("cancelled",), "2023-12-01", "2023-12-31"),
            (("placed", "shipped"), "2025-06-20", "2025-06-30"), (("refunded",), "2024-01-01", "2024-03-31"),
            (("delivered",), "2024-12-31", "2025-01-01")]
    for statuses, lo, hi in inst:
        sl = ", ".join(f"'{s}'" for s in statuses)
        sql = ("SELECT OrderID, OrderDate, OrderStatus, CustomerID\nFROM SalesOrder\n"
               f"WHERE OrderStatus IN ({sl}) AND OrderDate BETWEEN '{lo}' AND '{hi}'")
        pd_ = (f"m = SalesOrder['OrderStatus'].isin({list(statuses)!r}) & (SalesOrder['OrderDate'] >= '{lo}') & (SalesOrder['OrderDate'] <= '{hi}')\n"
               "result = SalesOrder.loc[m, ['OrderID', 'OrderDate', 'OrderStatus', 'CustomerID']]\n")

        def oracle(t, statuses=statuses, lo=lo, hi=hi):
            return frame(["OrderID", "OrderDate", "OrderStatus", "CustomerID"],
                         [[o["OrderID"], o["OrderDate"], o["OrderStatus"], o["CustomerID"]] for o in t["SalesOrder"]
                          if o["OrderStatus"] in statuses and lo <= o["OrderDate"] <= hi])

        st = " or ".join(statuses)
        cols = "OrderID, OrderDate, OrderStatus, CustomerID"
        texts = {
            "formal": f"List orders with status {st} placed from {lo} to {hi} inclusive. Return {cols}.",
            "conversational": f"Show me the {st} orders placed between {lo} and {hi} (both days included): {cols}.",
            "abbreviated": f"orders status in ({', '.join(statuses)}), OrderDate {lo}..{hi} incl -> {cols}",
            "business_terminology": f"Order book extract: {st} orders, order date window {lo} to {hi} (inclusive, "
                                    f"status as at extraction). Columns: {cols}.",
            "compound": f"Filter SalesOrder to OrderStatus {st}, then to OrderDate between {lo} and {hi} inclusive, and "
                        f"output {cols}.",
        }
        f.add(template="order_status_window_filter", task_type="status_date_filter", category="filtering",
              difficulty="basic", tables=["SalesOrder"], texts=texts, oracle=oracle, fixtures=FX_ALL, sql=sql,
              pandas=pd_, contract={"output_grain": ["OrderID"], "measures": [], "units": None},
              rule_ids=["ECO-015", "ECO-017"], eval_tags=["financial_edge_case"] if "2024-02-29" <= hi and lo <= "2024-02-29" else [],
              params={"statuses": list(statuses), "start": lo, "end": hi})


def build_specs(fixtures: dict[str, Fixture], rng: random.Random):
    f = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, BASE_CONTEXT, RULES)
    for builder in (_t_revenue_by_dim, _t_aov_eur, _t_cash_recon, _t_lead_time, _t_fee_rate, _t_top_customers,
                    _t_duplicates, _t_currency_cleaning, _t_profiling, _t_pivot, _t_status_window):
        builder(f)
    for s in f.specs:
        s.fixtures = [x if x.startswith(DB_ID + "__") else f"{DB_ID}__{x}" for x in s.fixtures]
        missing = [x for x in s.fixtures if x not in fixtures]
        if missing:
            raise ValueError(f"{s.family_id}: unknown fixtures {missing}")
    return f.specs
