"""``receivables`` – accounts-receivable sub-ledger (multi-currency, no FX conversion).

Customers with segment, billing currency (GBP / EUR / USD), payment terms and a credit limit;
invoices (net + tax = gross, due date = issue + terms, recorded status as at the extraction date,
write-off date); credit notes against invoices; receipts (cash received, possibly covering several
invoices or overpaying); allocations (cash application: which receipt settles how much of which
invoice and when it was applied – the application date can lag the receipt date); and a raw
all-text remittance-advice import to be validated and typed.

Payer behaviour (prompt / normal / slow / very slow / defaulter), weekly payment runs that batch
several invoices into one receipt, instalments, partial and full credit notes, unidentified cash,
overpayments, application lags and write-offs run from 2023-01-01 to the extraction date
2025-06-30. Amounts are never summed across currencies (there is no FX table in this ledger).
"""
from __future__ import annotations

import datetime as dt
import random
from collections import defaultdict
from typing import Any

from ...tasks.fixtures import Fixture, Table
from ._retail_acc_common import (
    SpecFactory, add_days, ageing_bucket, cents, clean_code, col_amount, col_attr, col_code, col_date, col_id,
    col_int, days_between, frame, parse_date, r2, valid_amount_text, valid_iso_date_text,
)

DB_ID = "receivables"
DOMAIN = "accounting"
DBCODE = "ARAP"
DATA_START = "2023-01-01"
EXTRACT = "2025-06-30"
CURRENCIES = ("GBP", "EUR", "USD")
COUNTRY_CCY = {"GB": "GBP", "IE": "EUR", "DE": "EUR", "FR": "EUR", "NL": "EUR", "US": "USD"}
TAX = {"GB": 0.20, "IE": 0.23, "DE": 0.19, "FR": 0.20, "NL": 0.21, "US": 0.0}
SUFFIX = {"GB": "Ltd", "IE": "Ltd", "DE": "GmbH", "FR": "SARL", "NL": "BV", "US": "Inc"}
SEGMENTS = ("enterprise", "smb", "public_sector")
TERMS = {"enterprise": (45, 60), "smb": (14, 30, 30), "public_sector": (30,)}
NET = {"enterprise": (6000, 45000), "smb": (400, 5000), "public_sector": (2500, 20000)}
FREQ = {"enterprise": (20, 40), "smb": (25, 60), "public_sector": (28, 45)}
PROFILES = ("prompt", "normal", "slow", "very_slow", "defaulter")
DELAY = {"prompt": (-12, 2), "normal": (-4, 14), "slow": (8, 45), "very_slow": (30, 100), "defaulter": (25, 90)}
METHODS = {"GBP": ("bacs", "bacs", "faster_payment", "card", "cheque"), "EUR": ("sepa", "sepa", "card"),
           "USD": ("ach", "ach", "wire", "card")}
NAMES_A = ("Northwind", "Bluewater", "Kestrel", "Harbour", "Ashdown", "Meridian", "Granite", "Sable", "Orchard",
           "Lattice", "Beacon", "Corvid", "Fenwick", "Juniper", "Marlow", "Quarry", "Redwood", "Solent", "Tamar",
           "Vantage")
NAMES_B = ("Logistics", "Foods", "Health", "Systems", "Retail", "Engineering", "Media", "Energy", "Partners", "Labs")
COLLECTORS = ("A. Patel", "B. Novak", "C. Mensah", "D. Byrne")
BUCKET_COLS = ("current", "d1_30", "d31_60", "d61_90", "d91_plus")

RULES: dict[str, dict[str, Any]] = {
    "AR-001": {"term": "outstanding balance as at a date", "definition": "For invoices issued on or before D and not "
               "written off on or before D (written_off_on IS NULL or > D): outstanding = invoice_amount - allocations "
               "dated on or before D - credit notes issued on or before D. An invoice is open at D when outstanding "
               "> 0.005 (cent precision). The recorded status column is a snapshot at the extraction date and is "
               "never used for as-at calculations.", "applies_to": [], "source": "AR sub-ledger policy (synthetic)"},
    "AR-002": {"term": "days past due and ageing buckets", "definition": "days_past_due = D - due_date in days. "
               "Buckets: 'current' (<= 0), '1-30', '31-60', '61-90', '91+' (inclusive upper bounds: 30 days past "
               "due is '1-30', 31 is '31-60').", "applies_to": [], "source": "standard AR ageing"},
    "AR-003": {"term": "days sales outstanding (DSO)", "definition": "Per currency (optionally per segment) for a "
               "period lo..hi: DSO = AR at hi (sum of open outstanding, AR-001) / net credit sales x days in the "
               "period, where net credit sales = gross invoice_amount issued in the period - credit notes issued in "
               "the period, and days = hi - lo + 1. DSO is NULL when net credit sales <= 0.",
               "applies_to": [], "source": "count-back-free (simple) DSO method"},
    "AR-004": {"term": "overdue", "definition": "An open invoice (AR-001) is overdue at D when days_past_due >= 1; "
               "'more than N days overdue' means days_past_due > N.", "applies_to": [], "source": "AR policy"},
    "AR-005": {"term": "cash application", "definition": "Applied amount of a receipt as at D = allocations of that "
               "receipt dated on or before D; unapplied = receipt amount - applied (receipts dated on or before D). "
               "Unapplied cash is reported, never netted against open invoices.", "applies_to": [],
               "source": "AR cash application policy"},
    "AR-006": {"term": "credit exposure", "definition": "Exposure of a customer at D = sum of outstanding on its open "
               "invoices (AR-001, billing currency); unapplied cash is not netted. Breach when exposure > "
               "credit_limit; excess = exposure - credit_limit; utilisation = exposure / credit_limit.",
               "applies_to": [], "source": "credit control policy (synthetic)"},
    "AR-007": {"term": "invoice status derivation", "definition": "Derived status at the extraction date using all "
               "allocations and credit notes: 'written_off' when written_off_on is not null; else 'paid' when "
               "invoice_amount - allocations - credit notes < 0.005; else 'partially_paid' when allocations + credit "
               "notes >= 0.005; else 'open'. A recorded status that differs is an inconsistency.",
               "applies_to": [], "source": "AR data-quality rule"},
    "AR-008": {"term": "settlement date and days to pay", "definition": "Settlement date = first date on which the "
               "cumulative allocations plus credit notes of the invoice (all events of a date counted together) reach "
               "invoice_amount - 0.005. Written-off invoices are never settled. days_to_pay = settlement - issue_date; "
               "days_late = settlement - due_date (negative = early). Averages are over invoices.",
               "applies_to": [], "source": "AR collection metrics"},
    "AR-009": {"term": "duplicate receipt key", "definition": "Receipts sharing customer_id, receipt_date, amount and "
               "bank_reference are suspected duplicates; equal amounts with different bank references are not.",
               "applies_to": [], "source": "cash controls (synthetic)"},
    "AR-010": {"term": "remittance import validation", "definition": "Each remittance_import row gets its first "
               "failing check, in order: 'missing_field' (payer_reference, value_date, amount_text or currency_text "
               "NULL or blank after trimming); 'unknown_customer' (UPPER(TRIM(payer_reference)) not a customer_id); "
               "'invalid_date' (trimmed value_date not a real YYYY-MM-DD date); 'invalid_amount' (trimmed amount_text "
               "not digits with an optional '.' and 1-2 decimals, or equal to 0); 'invalid_currency' "
               "(UPPER(TRIM(currency_text)) not GBP, EUR or USD); 'currency_mismatch' (differs from the customer's "
               "billing_currency); 'unknown_invoice' (invoice_ref present after trimming but UPPER(TRIM(invoice_ref)) "
               "is not an invoice of that customer); otherwise 'ok'. Blank invoice_ref means no reference.",
               "applies_to": [], "source": "AR import policy (synthetic)"},
    "AR-011": {"term": "no cross-currency sums", "definition": "Monetary amounts are in the document currency and "
               "there is no FX table: totals are always grouped by currency (or by customer, whose billing currency "
               "is fixed); summing across currencies is wrong.", "applies_to": [], "source": "FinCodeSynth v2"},
    "AR-012": {"term": "code standardisation", "definition": "Identifiers and codes from text imports are cleaned by "
               "trimming surrounding whitespace and upper-casing (never lower-casing); blank strings are treated as "
               "missing.", "applies_to": [], "source": "FinCodeSynth v2"},
}

BASE_CONTEXT = {
    "extraction_date": EXTRACT,
    "data_window": f"{DATA_START} to {EXTRACT}",
    "currency_policy": "document currency only (GBP, EUR, USD); no FX conversion; never sum across currencies",
    "ageing_buckets": "current (<=0 days past due), 1-30, 31-60, 61-90, 91+",
    "status_column": "recorded status is a snapshot at the extraction date; as-at balances use dated allocations, "
                     "credit notes and write-offs",
    "fiscal_year": "calendar year",
}


# ======================================================================================== schema
def _tables() -> dict[str, Table]:
    cust = Table("customers", [
        col_id("customer_id", "Customer account", pk=True),
        col_attr("customer_name", "Legal name (not unique)"),
        col_attr("segment", "Customer segment", SEGMENTS),
        col_code("country_code", "ISO country"),
        col_code("billing_currency", "Currency of all the customer's invoices"),
        col_amount("credit_limit", "Approved credit limit in the billing currency (per customer; not additive across "
                                   "currencies)", "billing currency", additivity="non_additive"),
        col_int("payment_terms_days", "Payment terms: due_date = issue_date + terms", unit="days", additivity="attribute"),
        col_date("account_opened", "Account opening date"),
        col_attr("collector", "Credit controller responsible", COLLECTORS),
    ], description="Customer master.")
    inv = Table("invoices", [
        col_id("invoice_id", "Invoice number", pk=True),
        col_id("customer_id", "Billed customer", fk="customers.customer_id"),
        col_date("issue_date", "Invoice date"),
        col_date("due_date", "Due date (issue_date + payment terms)"),
        col_code("currency_code", "Invoice currency (= customer's billing currency)"),
        col_amount("net_amount", "Net amount before tax", "invoice currency"),
        col_amount("tax_amount", "Sales tax / VAT", "invoice currency"),
        col_amount("invoice_amount", "Gross amount receivable = net + tax", "invoice currency"),
        col_attr("status", "Recorded status snapshot at the extraction date",
                 ("open", "partially_paid", "paid", "written_off")),
        col_date("written_off_on", "Date the remaining balance was written off; NULL if not written off", nullable=True),
        col_code("po_number", "Customer purchase-order reference", nullable=True),
    ], description="Customer invoices.")
    cn = Table("credit_notes", [
        col_id("credit_note_id", "Credit note number", pk=True),
        col_id("invoice_id", "Invoice credited", fk="invoices.invoice_id"),
        col_id("customer_id", "Customer", fk="customers.customer_id"),
        col_date("issue_date", "Credit note date"),
        col_amount("amount", "Gross amount credited (invoice currency)", "invoice currency"),
        col_attr("reason", "Reason", ("pricing_error", "returned_goods", "goodwill", "duplicate_billing")),
    ], description="Credit notes reducing invoices.")
    rc = Table("receipts", [
        col_id("receipt_id", "Receipt (cash received)", pk=True),
        col_id("customer_id", "Paying customer", fk="customers.customer_id"),
        col_date("receipt_date", "Value date of the cash"),
        col_code("currency_code", "Receipt currency"),
        col_amount("amount", "Amount received", "receipt currency"),
        col_attr("payment_method", "Payment method", ("bacs", "faster_payment", "sepa", "ach", "wire", "card", "cheque")),
        col_code("bank_reference", "Bank statement reference"),
    ], description="Cash receipts.")
    al = Table("allocations", [
        col_id("allocation_id", "Allocation", pk=True),
        col_id("receipt_id", "Receipt applied", fk="receipts.receipt_id"),
        col_id("invoice_id", "Invoice settled", fk="invoices.invoice_id"),
        col_date("allocation_date", "Date the cash was applied (can lag the receipt date)"),
        col_amount("allocated_amount", "Amount applied", "invoice currency"),
    ], description="Cash application of receipts to invoices.")
    rm = Table("remittance_import", [
        col_id("import_line_id", "Import line", pk=True),
        col_attr("payer_reference", "Raw payer reference text (should be a customer_id)", nullable=True),
        col_attr("value_date", "Raw value date text (expected YYYY-MM-DD)", nullable=True),
        col_attr("amount_text", "Raw amount text (expected digits with up to 2 decimals)", nullable=True),
        col_attr("currency_text", "Raw currency text", nullable=True),
        col_attr("invoice_ref", "Raw invoice reference text; blank or NULL = no reference", nullable=True),
    ], description="Raw remittance-advice import (all TEXT, untyped).")
    return {t.name: t for t in (cust, inv, cn, rc, al, rm)}


# ================================================================================ data generation
class _Book:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.customers: list[dict] = []
        self.invoices: list[dict] = []
        self.cns: list[dict] = []
        self.events: list[dict] = []
        self.refs: set[str] = set()

    def customer(self, k: int, mix: dict[str, int], weights: tuple[int, ...], batch_share: float) -> None:
        rng = self.rng
        country = rng.choices(list(mix), weights=list(mix.values()))[0]
        seg = rng.choices(SEGMENTS, weights=(3, 5, 2))[0]
        lo, hi = NET[seg]
        flo, fhi = FREQ[seg]
        monthly_gross = (lo + hi) / 2 * (1 + TAX[country]) * 30 / ((flo + fhi) / 2)
        limit = max(1000.0, -(-monthly_gross * rng.uniform(2.0, 4.0) // 1000) * 1000)
        self.customers.append({
            "customer_id": f"CU{k:04d}", "customer_name": f"{rng.choice(NAMES_A)} {rng.choice(NAMES_B)} {SUFFIX[country]}",
            "segment": seg, "country_code": country, "billing_currency": COUNTRY_CCY[country], "credit_limit": limit,
            "payment_terms_days": rng.choice(TERMS[seg]), "account_opened": add_days("2022-03-01", rng.randint(0, 1000)),
            "collector": rng.choice(COLLECTORS),
            "_profile": rng.choices(PROFILES, weights=weights)[0], "_batch": rng.random() < batch_share})

    def run(self) -> None:
        rng = self.rng
        for c in self.customers:
            seg = c["segment"]
            d = add_days(max(c["account_opened"], DATA_START), rng.randint(0, 25))
            while d <= EXTRACT:
                net = r2(rng.uniform(*NET[seg]))
                tax = r2(net * TAX[c["country_code"]])
                inv = {"customer_id": c["customer_id"], "issue_date": d, "due_date": add_days(d, c["payment_terms_days"]),
                       "currency_code": c["billing_currency"], "net_amount": net, "tax_amount": tax,
                       "invoice_amount": r2(net + tax), "written_off_on": None,
                       "po_number": None if seg == "smb" and rng.random() < 0.7 else f"PO-{rng.randint(100000, 999999)}",
                       "_seq": len(self.invoices)}
                self.invoices.append(inv)
                self._settle(inv, c)
                d = add_days(d, rng.randint(*FREQ[seg]))

    def _settle(self, inv: dict, c: dict) -> None:
        rng = self.rng
        amt = cents(inv["invoice_amount"])
        cn_c, cn_date = 0, None
        r = rng.random()
        if r < 0.012:
            cn_date, cn_c, reason = add_days(inv["issue_date"], rng.randint(2, 15)), amt, "duplicate_billing"
        elif r < 0.06:
            cn_date, cn_c = add_days(inv["issue_date"], rng.randint(3, 40)), int(amt * rng.uniform(0.05, 0.3))
            reason = rng.choice(("pricing_error", "returned_goods", "goodwill"))
        if cn_date and cn_date <= EXTRACT and cn_c > 0:
            self.cns.append({"inv": inv, "customer_id": c["customer_id"], "issue_date": cn_date, "amount": cn_c / 100,
                             "reason": reason})
        else:
            cn_c, cn_date = 0, None
        rem = amt - cn_c
        if rem <= 0:
            return
        if c["_profile"] == "defaulter" and rng.random() < 0.45:
            wo = add_days(inv["due_date"], rng.randint(120, 160))
            if rng.random() < 0.3:
                pd_ = add_days(inv["due_date"], rng.randint(10, 60))
                if pd_ <= EXTRACT:
                    self.events.append({"inv": inv, "c": c, "date": pd_, "cents": int(rem * rng.uniform(0.2, 0.5))})
            if wo <= EXTRACT:
                inv["written_off_on"] = wo
            return
        pay = add_days(inv["due_date"], rng.randint(*DELAY[c["_profile"]]))
        pay = max(pay, add_days(inv["issue_date"], 1))
        if cn_date and pay <= cn_date:
            pay = add_days(cn_date, rng.randint(1, 10))
        if rem >= 200000 and rng.random() < 0.08:
            first = int(rem * rng.uniform(0.3, 0.6))
            p1 = max(add_days(inv["issue_date"], 1), add_days(pay, -rng.randint(10, 30)))
            parts = [(p1, first), (pay, rem - first)]
        else:
            parts = [(pay, rem)]
        for d, cc in parts:
            if d <= EXTRACT:
                self.events.append({"inv": inv, "c": c, "date": d, "cents": cc})

    def _bank_ref(self, method: str) -> str:
        while True:
            ref = f"{method[:4].upper()}{self.rng.randint(10 ** 7, 10 ** 8 - 1)}"
            if ref not in self.refs:
                self.refs.add(ref)
                return ref

    def finalise(self) -> dict[str, list[dict]]:
        rng = self.rng
        # weekly payment runs: batch payers pay everything due in a week on the following Friday
        groups: dict[tuple, list[dict]] = {}
        order: list[tuple] = []
        for k, ev in enumerate(sorted(self.events, key=lambda e: (e["date"], e["inv"]["_seq"]))):
            d = ev["date"]
            if ev["c"]["_batch"]:
                dd = parse_date(d)
                fri = add_days(d, (4 - dd.weekday()) % 7)
                d = fri if fri <= EXTRACT else d
                key = (ev["c"]["customer_id"], d)
            else:
                key = (ev["c"]["customer_id"], d, k)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append({**ev, "date": d})
        receipts, allocs = [], []
        for key in sorted(order, key=lambda k: (k[1], k[0], k[2] if len(k) > 2 else -1)):
            evs = groups[key]
            c = evs[0]["c"]
            total = sum(e["cents"] for e in evs)
            if rng.random() < 0.012:
                total += rng.randint(100, 10000)  # overpayment -> unapplied on account
            method = rng.choice(METHODS[c["billing_currency"]])
            rec = {"customer_id": c["customer_id"], "receipt_date": evs[0]["date"], "currency_code": c["billing_currency"],
                   "amount": total / 100, "payment_method": method, "bank_reference": self._bank_ref(method)}
            receipts.append(rec)
            if rng.random() < 0.01:
                continue  # unidentified cash: never applied
            lag = 0 if rng.random() < 0.7 else (rng.randint(1, 3) if rng.random() < 0.67 else rng.randint(4, 12))
            ad = add_days(rec["receipt_date"], lag)
            if ad > EXTRACT:
                continue
            for e in evs:
                allocs.append({"rec": rec, "inv": e["inv"], "allocation_date": ad, "allocated_amount": e["cents"] / 100})
        # ids
        seq: dict[str, int] = defaultdict(int)
        for inv in sorted(self.invoices, key=lambda i: (i["issue_date"], i["_seq"])):
            y = inv["issue_date"][:4]
            seq[y] += 1
            inv["invoice_id"] = f"INV-{y}-{seq[y]:05d}"
        for n, r in enumerate(receipts, start=1):
            r["receipt_id"] = f"RC-{n:06d}"
        cns = sorted(self.cns, key=lambda x: (x["issue_date"], x["inv"]["invoice_id"]))
        cn_rows = [{"credit_note_id": f"CN-{n:05d}", "invoice_id": x["inv"]["invoice_id"], "customer_id": x["customer_id"],
                    "issue_date": x["issue_date"], "amount": x["amount"], "reason": x["reason"]}
                   for n, x in enumerate(cns, start=1)]
        allocs.sort(key=lambda a: (a["allocation_date"], a["rec"]["receipt_id"], a["inv"]["invoice_id"]))
        al_rows = [{"allocation_id": f"AL-{n:07d}", "receipt_id": a["rec"]["receipt_id"], "invoice_id": a["inv"]["invoice_id"],
                    "allocation_date": a["allocation_date"], "allocated_amount": a["allocated_amount"]}
                   for n, a in enumerate(allocs, start=1)]
        inv_rows = [{k: v for k, v in i.items() if not k.startswith("_")}
                    for i in sorted(self.invoices, key=lambda i: i["invoice_id"])]
        _set_status(inv_rows, al_rows, cn_rows)
        cust_rows = [{k: v for k, v in c.items() if not k.startswith("_")} for c in self.customers]
        rc_rows = [{k: r[k] for k in ("receipt_id", "customer_id", "receipt_date", "currency_code", "amount",
                                      "payment_method", "bank_reference")} for r in receipts]
        return {"customers": cust_rows, "invoices": inv_rows, "credit_notes": cn_rows, "receipts": rc_rows,
                "allocations": al_rows}


def _set_status(invoices: list[dict], allocs: list[dict], cns: list[dict]) -> None:
    paid: dict[str, int] = defaultdict(int)
    for a in allocs:
        paid[a["invoice_id"]] += cents(a["allocated_amount"])
    for c in cns:
        paid[c["invoice_id"]] += cents(c["amount"])
    for i in invoices:
        i["status"] = _derived_status(i, paid[i["invoice_id"]])


def _derived_status(inv: dict, applied_c: int) -> str:
    if inv["written_off_on"] is not None:
        return "written_off"
    if cents(inv["invoice_amount"]) - applied_c <= 0:
        return "paid"
    return "partially_paid" if applied_c > 0 else "open"


def _remittance(rng: random.Random, data: dict, share: float, cosmetic: float) -> list[dict]:
    """Remittance advices mirroring a sample of receipts (text, with cosmetic case / padding noise)."""
    first_inv: dict[str, list[str]] = defaultdict(list)
    for a in data["allocations"]:
        first_inv[a["receipt_id"]].append(a["invoice_id"])
    rows = []
    for r in data["receipts"]:
        if rng.random() >= share:
            continue
        invs = first_inv.get(r["receipt_id"], [])
        pay, ccy = r["customer_id"], r["currency_code"]
        ref = invs[0] if len(invs) == 1 or (invs and rng.random() < 0.5) else None
        if rng.random() < cosmetic:
            pay = rng.choice((pay.lower(), f" {pay}", f"{pay}  ", f" {pay.lower()} "))
        if rng.random() < cosmetic:
            ccy = rng.choice((ccy.lower(), f"{ccy} ", ccy.title()))
        if ref and rng.random() < cosmetic:
            ref = rng.choice((ref.lower(), f" {ref}"))
        if ref is None and rng.random() < 0.3:
            ref = rng.choice(("", "  "))
        amt = f"{r['amount']:.2f}"
        if amt.endswith(".00") and rng.random() < 0.3:
            amt = amt[:-3]
        rows.append({"payer_reference": pay, "value_date": r["receipt_date"], "amount_text": amt, "currency_text": ccy,
                     "invoice_ref": ref})
    return rows


def _number_remittance(rows: list[dict], prefix: str = "RM-") -> list[dict]:
    return [{"import_line_id": f"{prefix}{n:06d}", **r} for n, r in enumerate(rows, start=1)]


CFG = {
    "a": {"n": 110, "mix": {"GB": 45, "IE": 10, "DE": 12, "FR": 10, "NL": 8, "US": 15}, "w": (25, 40, 20, 10, 5),
          "batch": 0.4},
    "b": {"n": 60, "mix": {"GB": 30, "DE": 10, "FR": 5, "US": 25}, "w": (15, 30, 30, 15, 10), "batch": 0.25},
    "edge": {"n": 16, "mix": {"GB": 8, "IE": 3, "DE": 3, "NL": 2}, "w": (25, 40, 20, 10, 5), "batch": 0.3},
    "quality": {"n": 20, "mix": {"GB": 10, "IE": 2, "DE": 4, "US": 4}, "w": (20, 40, 20, 15, 5), "batch": 0.3},
}


def _base(seed: int, variant: str) -> tuple[random.Random, dict[str, list[dict]]]:
    rng = random.Random(seed)
    cfg = CFG[variant]
    b = _Book(rng)
    for k in range(1, cfg["n"] + 1):
        b.customer(k, cfg["mix"], cfg["w"], cfg["batch"])
    b.run()
    return rng, b.finalise()


def _assemble(fid: str, kind: str, desc: str, data: dict[str, list[dict]]) -> Fixture:
    t = _tables()
    for name, rows in data.items():
        t[name].rows = rows
    return Fixture(fid, t, description=desc, kind=kind, business_context=dict(BASE_CONTEXT))


def _clean(fid: str, seed: int, variant: str) -> Fixture:
    rng, data = _base(seed, variant)
    data["remittance_import"] = _number_remittance(_remittance(rng, data, 0.2 if variant == "a" else 0.3, 0.12))
    desc = (f"Clean {variant.upper()}: {len(data['customers'])} customers, {len(data['invoices'])} invoices, "
            f"{len(data['receipts'])} receipts, {len(data['allocations'])} allocations; weekly payment runs, instalments, "
            f"partial/full credit notes, write-offs, overpayments, unidentified cash and application lags; recorded "
            f"statuses consistent with AR-007; remittance import with cosmetic case/padding noise only.")
    return _assemble(fid, "clean", desc, data)


def _inv(iid, cust, ccy, issue, terms, net, tax, status, wo=None, po=None):
    return {"invoice_id": iid, "customer_id": cust, "issue_date": issue, "due_date": add_days(issue, terms),
            "currency_code": ccy, "net_amount": net, "tax_amount": tax, "invoice_amount": r2(net + tax),
            "status": status, "written_off_on": wo, "po_number": po}


def _edge(fid: str, seed: int) -> Fixture:
    rng, data = _base(seed, "edge")
    rem = _remittance(rng, data, 0.15, 0.1)
    E = [("CUE001", "Edge Ageing Ltd", "smb", "GB", "GBP", 3000.0, 30, "2023-06-01", "A. Patel"),
         ("CUE002", "Edge WriteOff GmbH", "enterprise", "DE", "EUR", 10000.0, 30, "2023-01-15", "B. Novak"),
         ("CUE003", "Edge Overpay Inc", "smb", "US", "USD", 5000.0, 30, "2023-11-01", "C. Mensah"),
         ("CUE004", "Edge Duplicate Ltd", "smb", "GB", "GBP", 2000.0, 14, "2024-05-01", "D. Byrne"),
         ("CUE005", "Edge Settle BV", "public_sector", "NL", "EUR", 8000.0, 30, "2024-06-01", "A. Patel")]
    data["customers"] += [dict(zip(("customer_id", "customer_name", "segment", "country_code", "billing_currency",
                                    "credit_limit", "payment_terms_days", "account_opened", "collector"), e)) for e in E]
    I = [
        # CUE001 – ageing boundaries at 2024-03-31 and a credit-limit breach
        _inv("INV-E-0001", "CUE001", "GBP", "2024-01-30", 30, 1000.0, 200.0, "paid"),          # due 2024-02-29 (leap)
        _inv("INV-E-0002", "CUE001", "GBP", "2024-01-31", 30, 666.67, 133.33, "partially_paid"),  # due 2024-03-01
        _inv("INV-E-0003", "CUE001", "GBP", "2024-03-01", 30, 416.67, 83.33, "paid"),          # due 03-31; WRONG status
        _inv("INV-E-0004", "CUE001", "GBP", "2024-02-29", 30, 375.0, 75.0, "paid"),            # leap-day issue
        _inv("INV-E-0005", "CUE001", "GBP", "2024-01-01", 30, 250.0, 50.0, "open"),            # due 01-31 (60 dpd)
        _inv("INV-E-0006", "CUE001", "GBP", "2023-12-31", 30, 300.0, 60.0, "open"),            # due 01-30 (61 dpd)
        _inv("INV-E-0007", "CUE001", "GBP", "2023-12-02", 30, 230.0, 46.0, "open"),            # due 01-01 (90 dpd)
        _inv("INV-E-0008", "CUE001", "GBP", "2023-12-01", 30, 190.0, 38.0, "open"),            # due 12-31 (91 dpd)
        _inv("INV-E-0009", "CUE001", "GBP", "2024-04-02", 30, 500.0, 100.0, "open"),           # issued after 03-31
        # CUE002 – write-offs either side of 2024-03-31, payment exactly on the due date, wrong status
        _inv("INV-E-0010", "CUE002", "EUR", "2023-10-15", 30, 2000.0, 380.0, "written_off", "2024-03-15"),
        _inv("INV-E-0011", "CUE002", "EUR", "2023-11-20", 30, 1000.0, 190.0, "written_off", "2024-04-20"),
        _inv("INV-E-0012", "CUE002", "EUR", "2024-02-01", 30, 500.0, 95.0, "paid"),
        _inv("INV-E-0013", "CUE002", "EUR", "2024-05-01", 30, 1000.0, 190.0, "open"),          # fully paid; WRONG
        # CUE003 – overpayment, one receipt for two invoices, USD AR with no USD sales in 2024-Q2
        _inv("INV-E-0014", "CUE003", "USD", "2024-01-05", 30, 1200.0, 0.0, "paid"),
        _inv("INV-E-0015", "CUE003", "USD", "2024-01-20", 30, 700.0, 0.0, "paid"),
        _inv("INV-E-0016", "CUE003", "USD", "2024-01-25", 30, 900.0, 0.0, "paid"),
        _inv("INV-E-0017", "CUE003", "USD", "2024-02-20", 30, 400.0, 0.0, "open"),
        # CUE004 – duplicate receipt and a legitimate same-amount receipt
        _inv("INV-E-0018", "CUE004", "GBP", "2024-06-03", 14, 200.0, 40.0, "paid"),
        _inv("INV-E-0019", "CUE004", "GBP", "2024-06-03", 14, 200.0, 40.0, "paid"),
        # CUE005 – settlement by credit note + cash, full credit note, instalments, paid on due date
        _inv("INV-E-0020", "CUE005", "EUR", "2024-07-01", 30, 1000.0, 210.0, "paid"),
        _inv("INV-E-0021", "CUE005", "EUR", "2024-07-15", 30, 500.0, 105.0, "paid"),
        _inv("INV-E-0022", "CUE005", "EUR", "2024-09-02", 30, 2000.0, 420.0, "paid"),
        _inv("INV-E-0023", "CUE005", "EUR", "2024-12-30", 30, 300.0, 63.0, "paid"),
    ]
    data["invoices"] += I
    data["credit_notes"] += [
        {"credit_note_id": "CN-E-0001", "invoice_id": "INV-E-0002", "customer_id": "CUE001", "issue_date": "2024-04-05",
         "amount": 200.0, "reason": "pricing_error"},
        {"credit_note_id": "CN-E-0002", "invoice_id": "INV-E-0020", "customer_id": "CUE005", "issue_date": "2024-07-10",
         "amount": 210.0, "reason": "goodwill"},
        {"credit_note_id": "CN-E-0003", "invoice_id": "INV-E-0021", "customer_id": "CUE005", "issue_date": "2024-07-20",
         "amount": 605.0, "reason": "duplicate_billing"}]
    R = [("RC-E-0001", "CUE001", "2024-03-28", "GBP", 1200.0, "bacs", "BACS-EDGE-0001"),
         ("RC-E-0002", "CUE001", "2024-04-15", "GBP", 450.0, "card", "CARD-EDGE-0002"),
         ("RC-E-0003", "CUE002", "2024-01-10", "EUR", 190.0, "sepa", "SEPA-EDGE-0003"),
         ("RC-E-0004", "CUE002", "2024-03-02", "EUR", 595.0, "sepa", "SEPA-EDGE-0004"),
         ("RC-E-0005", "CUE002", "2024-05-20", "EUR", 1190.0, "sepa", "SEPA-EDGE-0005"),
         ("RC-E-0006", "CUE003", "2024-02-10", "USD", 1250.0, "wire", "WIRE-EDGE-0006"),
         ("RC-E-0007", "CUE003", "2024-02-23", "USD", 1600.0, "ach", "ACH-EDGE-0007"),
         ("RC-E-0008", "CUE004", "2024-06-14", "GBP", 240.0, "bacs", "BACS-EDGE-0008"),
         ("RC-E-0009", "CUE004", "2024-06-14", "GBP", 240.0, "bacs", "BACS-EDGE-0008"),   # duplicate of RC-E-0008
         ("RC-E-0010", "CUE004", "2024-06-14", "GBP", 240.0, "bacs", "BACS-EDGE-0010"),   # same amount, new ref
         ("RC-E-0011", "CUE005", "2024-08-05", "EUR", 1000.0, "sepa", "SEPA-EDGE-0011"),
         ("RC-E-0012", "CUE005", "2024-09-30", "EUR", 1000.0, "sepa", "SEPA-EDGE-0012"),
         ("RC-E-0013", "CUE005", "2024-10-31", "EUR", 1420.0, "sepa", "SEPA-EDGE-0013"),
         ("RC-E-0014", "CUE005", "2025-01-29", "EUR", 363.0, "sepa", "SEPA-EDGE-0014")]
    data["receipts"] += [dict(zip(("receipt_id", "customer_id", "receipt_date", "currency_code", "amount",
                                   "payment_method", "bank_reference"), r)) for r in R]
    A = [("AL-E-0001", "RC-E-0001", "INV-E-0001", "2024-04-02", 1200.0),   # applied after 2024-03-31
         ("AL-E-0002", "RC-E-0002", "INV-E-0004", "2024-04-15", 450.0),
         ("AL-E-0003", "RC-E-0003", "INV-E-0011", "2024-01-10", 190.0),
         ("AL-E-0004", "RC-E-0004", "INV-E-0012", "2024-03-02", 595.0),
         ("AL-E-0005", "RC-E-0005", "INV-E-0013", "2024-05-20", 1190.0),
         ("AL-E-0006", "RC-E-0006", "INV-E-0014", "2024-02-10", 1200.0),   # 50.00 stays unapplied
         ("AL-E-0007", "RC-E-0007", "INV-E-0015", "2024-02-23", 700.0),
         ("AL-E-0008", "RC-E-0007", "INV-E-0016", "2024-02-23", 900.0),
         ("AL-E-0009", "RC-E-0008", "INV-E-0018", "2024-06-14", 240.0),
         ("AL-E-0010", "RC-E-0010", "INV-E-0019", "2024-06-17", 240.0),
         ("AL-E-0011", "RC-E-0011", "INV-E-0020", "2024-08-07", 1000.0),
         ("AL-E-0012", "RC-E-0012", "INV-E-0022", "2024-09-30", 1000.0),
         ("AL-E-0013", "RC-E-0013", "INV-E-0022", "2024-11-04", 1420.0),
         ("AL-E-0014", "RC-E-0014", "INV-E-0023", "2025-01-29", 363.0)]
    data["allocations"] += [dict(zip(("allocation_id", "receipt_id", "invoice_id", "allocation_date", "allocated_amount"), a))
                            for a in A]
    crafted = [
        (" cue001 ", "2024-03-28", "1200.00", "gbp", "inv-e-0001"), ("CUE001", "2024-02-29", "450", "GBP", "INV-E-0004"),
        ("CUE002", "2023-02-29", "190.00", "EUR", None), ("CUE003", "2024-02-10", "1,250.00", "USD", "INV-E-0014"),
        ("CUE003", "2024-02-23", "1600.5", "usd ", ""), ("CUE004", "2024-06-14", "0.00", "GBP", "INV-E-0018"),
        ("CUE004", "2024-06-14", "240.00", "EUR", "INV-E-0018"), ("CUE005", "2024-08-05", "1000.00", "EURO", "INV-E-0020"),
        ("CUE009", "2024-08-05", "10.00", "EUR", None), ("CUE005", "2024-10-31", "1420.00", "EUR", "INV-E-0001"),
        ("   ", "2024-10-31", "5.00", "EUR", None), ("CUE005", "2024-09-30", "12.345", "EUR", None),
        ("CUE002", "31/01/2024", "100.00", "EUR", None), ("CUE001", "2024-04-15", "-450.00", "GBP", None),
        ("CUE005", "2025-01-29", " 363.00 ", " Eur", "INV-E-0023 ")]
    rem += [dict(zip(("payer_reference", "value_date", "amount_text", "currency_text", "invoice_ref"), c)) for c in crafted]
    data["remittance_import"] = _number_remittance(rem)
    desc = ("Edge: small ledger plus hand-crafted accounts – ageing at 2024-03-31 hitting every bucket boundary (0, 1, "
            "30, 31, 60, 61, 90, 91 days, due date 2024-02-29), cash received before but applied after the as-at date, "
            "a credit note after the as-at date, write-offs either side of it, an overpayment, one receipt for two "
            "invoices, USD AR with no USD sales in 2024-Q2 (DSO NULL), a credit-limit breach, a duplicate receipt next "
            "to a legitimate same-amount receipt, settlement by credit note + cash, a full credit note, instalments, "
            "two wrong recorded statuses and crafted remittance lines for every validation outcome.")
    return _assemble(fid, "edge", desc, data)


def _quality(fid: str, seed: int) -> Fixture:
    rng, data = _base(seed, "quality")
    rem = _remittance(rng, data, 0.35, 0.15)
    inv = data["invoices"]
    flips = {"open": "paid", "partially_paid": "open", "paid": "partially_paid", "written_off": "open"}
    for i in rng.sample(range(len(inv)), 7):
        inv[i]["status"] = flips[inv[i]["status"]]
    for n, r in enumerate(rng.sample(data["receipts"], 4), start=1):
        data["receipts"].append({**r, "receipt_id": f"RC-Q-{n:04d}"})
    paid_inv = next(i for i in inv if i["status"] == "paid" and i["written_off_on"] is None)
    a0 = data["allocations"][0]
    data["allocations"] += [
        {"allocation_id": "AL-Q-0001", "receipt_id": a0["receipt_id"], "invoice_id": "INV-2099-99999",
         "allocation_date": a0["allocation_date"], "allocated_amount": 10.0},
        {"allocation_id": "AL-Q-0002", "receipt_id": "RC-999999", "invoice_id": a0["invoice_id"],
         "allocation_date": a0["allocation_date"], "allocated_amount": 25.0},
        {"allocation_id": "AL-Q-0003", "receipt_id": "RC-999998", "invoice_id": "INV-2099-99998",
         "allocation_date": "2024-05-05", "allocated_amount": 40.0}]
    pa = next(a for a in data["allocations"] if a["invoice_id"] == paid_inv["invoice_id"])
    data["allocations"].append({"allocation_id": "AL-Q-0004", "receipt_id": pa["receipt_id"],
                                "invoice_id": paid_inv["invoice_id"], "allocation_date": pa["allocation_date"],
                                "allocated_amount": 100.0})  # over-applies the invoice and over-allocates the receipt
    paid2 = [i for i in inv if i["status"] == "paid" and i["written_off_on"] is None][5]
    data["credit_notes"].append({"credit_note_id": "CN-Q-0001", "invoice_id": paid2["invoice_id"],
                                 "customer_id": paid2["customer_id"], "issue_date": add_days(paid2["issue_date"], 60),
                                 "amount": 75.0, "reason": "goodwill"})  # credit on a fully paid invoice
    other = next(c for c in data["customers"] if c["customer_id"] != paid_inv["customer_id"]
                 and c["billing_currency"] == paid_inv["currency_code"])
    data["receipts"].append({"receipt_id": "RC-Q-0099", "customer_id": other["customer_id"], "receipt_date": "2024-09-13",
                             "currency_code": other["billing_currency"], "amount": 55.0, "payment_method": "card",
                             "bank_reference": "CARD-Q-0099"})
    data["allocations"].append({"allocation_id": "AL-Q-0005", "receipt_id": "RC-Q-0099", "invoice_id": paid_inv["invoice_id"],
                                "allocation_date": "2024-09-13", "allocated_amount": 55.0})  # third-party payment
    cids = [c["customer_id"] for c in data["customers"]]
    invids = [i["invoice_id"] for i in inv]
    dirty = []
    for k in range(40):
        cid = rng.choice(cids)
        ccy = next(c["billing_currency"] for c in data["customers"] if c["customer_id"] == cid)
        row = {"payer_reference": cid, "value_date": f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
               "amount_text": f"{rng.uniform(10, 5000):.2f}", "currency_text": ccy,
               "invoice_ref": rng.choice(invids) if rng.random() < 0.5 else None}
        defect = k % 13
        if defect == 0:
            row["payer_reference"] = rng.choice((None, "", "  "))
        elif defect == 1:
            row["payer_reference"] = rng.choice(("CU9999", "CUST-0001", "C0001"))
        elif defect == 2:
            row["value_date"] = rng.choice(("2023-02-29", "2024-13-01", "31/01/2024", "2024-6-5", "20240105"))
        elif defect == 3:
            row["value_date"] = None
        elif defect == 4:
            row["amount_text"] = rng.choice(("1,250.00", "-50.00", "12.345", "GBP300", "0.00", "1.2.3", "", ".50"))
        elif defect == 5:
            row["currency_text"] = rng.choice(("EURO", "US$", "UKP", "STG"))
        elif defect == 6:
            row["currency_text"] = next(x for x in CURRENCIES if x != ccy)
        elif defect == 7:
            row["invoice_ref"] = rng.choice(("INV-0000-00000", "INV2024-00001"))
        elif defect == 8:
            row["invoice_ref"] = next(i["invoice_id"] for i in inv if i["customer_id"] != cid)
        elif defect == 9:
            row["payer_reference"] = f" {cid.lower()} "
            row["currency_text"] = ccy.lower()
        elif defect == 10:
            row["amount_text"] = f" {row['amount_text']} "
        dirty.append(row)
    data["remittance_import"] = _number_remittance(rem + dirty)
    desc = ("Quality: small ledger with controlled defects – 7 recorded statuses contradicting AR-007, 4 duplicated "
            "receipts (same customer, date, amount, bank reference), orphan allocations (unknown invoice / receipt / "
            "both), an over-applied invoice and over-allocated receipt, a credit note on a fully paid invoice, a "
            "third-party (cross-customer) allocation and a remittance import with missing, unknown, malformed and "
            "mismatched values next to cleanable ones.")
    return _assemble(fid, "quality", desc, data)


def build_fixtures(seed: int) -> list[Fixture]:
    return [_clean(f"{DB_ID}__clean_a", seed, "a"), _clean(f"{DB_ID}__clean_b", seed + 7919, "b"),
            _edge(f"{DB_ID}__edge", seed + 104729), _quality(f"{DB_ID}__quality", seed + 1299709)]


# ================================================================================ oracle helpers
def _open_items(t, d: str) -> list[tuple[dict, float, int]]:
    """AR-001/AR-002: (invoice, outstanding, days_past_due) for invoices open at ``d``."""
    applied: dict[str, int] = defaultdict(int)
    for a in t["allocations"]:
        if a["allocation_date"] <= d:
            applied[a["invoice_id"]] += cents(a["allocated_amount"])
    for c in t["credit_notes"]:
        if c["issue_date"] <= d:
            applied[c["invoice_id"]] += cents(c["amount"])
    out = []
    for i in t["invoices"]:
        if i["issue_date"] > d or (i["written_off_on"] is not None and i["written_off_on"] <= d):
            continue
        os_c = cents(i["invoice_amount"]) - applied[i["invoice_id"]]
        if os_c >= 1:
            out.append((i, os_c / 100, days_between(i["due_date"], d)))
    return out


def _bucket_col(dpd: int) -> str:
    return dict(zip(("current", "1-30", "31-60", "61-90", "91+"), BUCKET_COLS))[ageing_bucket(dpd)]


def _settlements(t) -> dict[str, str]:
    """AR-008: invoice_id -> settlement date (non written-off invoices only)."""
    ev: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for a in t["allocations"]:
        ev[a["invoice_id"]][a["allocation_date"]] += cents(a["allocated_amount"])
    for c in t["credit_notes"]:
        ev[c["invoice_id"]][c["issue_date"]] += cents(c["amount"])
    out = {}
    for i in t["invoices"]:
        if i["written_off_on"] is not None:
            continue
        cum, target = 0, cents(i["invoice_amount"])
        for d in sorted(ev.get(i["invoice_id"], {})):
            cum += ev[i["invoice_id"]][d]
            if cum >= target:
                out[i["invoice_id"]] = d
                break
    return out


def _blank(v: str | None) -> bool:
    return v is None or v.strip() == ""


def _remit_issue(r: dict, customers: dict[str, dict], inv_owner: dict[str, str]) -> str:
    """AR-010 first failing check."""
    if any(_blank(r[k]) for k in ("payer_reference", "value_date", "amount_text", "currency_text")):
        return "missing_field"
    cust = customers.get(clean_code(r["payer_reference"]))
    if cust is None:
        return "unknown_customer"
    if not valid_iso_date_text(r["value_date"]):
        return "invalid_date"
    if not valid_amount_text(r["amount_text"]) or float(r["amount_text"].strip()) == 0:
        return "invalid_amount"
    ccy = clean_code(r["currency_text"])
    if ccy not in CURRENCIES:
        return "invalid_currency"
    if ccy != cust["billing_currency"]:
        return "currency_mismatch"
    if not _blank(r["invoice_ref"]) and inv_owner.get(clean_code(r["invoice_ref"])) != cust["customer_id"]:
        return "unknown_invoice"
    return "ok"


def _remit_ctx(t):
    return {c["customer_id"]: c for c in t["customers"]}, {i["invoice_id"]: i["customer_id"] for i in t["invoices"]}


AR_FX = ["clean_a", "clean_b", "edge"]
VAL_FX = ["clean_a", "edge", "quality"]


def _sql_os(d: str) -> str:
    return ("os AS (\n"
            "  SELECT i.invoice_id, i.customer_id, i.currency_code, i.issue_date, i.due_date, i.invoice_amount,\n"
            "         i.invoice_amount - COALESCE(a.applied, 0) - COALESCE(c.credited, 0) AS outstanding,\n"
            f"         CAST(julianday('{d}') - julianday(i.due_date) AS INTEGER) AS days_past_due\n"
            "  FROM invoices i\n"
            "  LEFT JOIN (SELECT invoice_id, SUM(allocated_amount) AS applied FROM allocations\n"
            f"             WHERE allocation_date <= '{d}' GROUP BY invoice_id) a ON a.invoice_id = i.invoice_id\n"
            "  LEFT JOIN (SELECT invoice_id, SUM(amount) AS credited FROM credit_notes\n"
            f"             WHERE issue_date <= '{d}' GROUP BY invoice_id) c ON c.invoice_id = i.invoice_id\n"
            f"  WHERE i.issue_date <= '{d}' AND (i.written_off_on IS NULL OR i.written_off_on > '{d}')\n"
            "), open_items AS (\n  SELECT * FROM os WHERE outstanding > 0.005\n)")


def _pd_os(d: str) -> str:
    return (f"D = '{d}'\n"
            "applied = allocations[allocations['allocation_date'] <= D].groupby('invoice_id')['allocated_amount'].sum()\n"
            "credited = credit_notes[credit_notes['issue_date'] <= D].groupby('invoice_id')['amount'].sum()\n"
            "inv = invoices[(invoices['issue_date'] <= D)\n"
            "               & (invoices['written_off_on'].isna() | (invoices['written_off_on'] > D))].copy()\n"
            "inv['outstanding'] = (inv['invoice_amount'] - inv['invoice_id'].map(applied).fillna(0.0)\n"
            "                      - inv['invoice_id'].map(credited).fillna(0.0))\n"
            "inv = inv[inv['outstanding'] > 0.005].copy()\n"
            "inv['days_past_due'] = (pd.Timestamp(D) - inv['due_date']).dt.days\n")


BUCKET_SQL = ("CASE WHEN days_past_due <= 0 THEN 'current' WHEN days_past_due <= 30 THEN '1-30'\n"
              "            WHEN days_past_due <= 60 THEN '31-60' WHEN days_past_due <= 90 THEN '61-90' ELSE '91+' END")
BUCKET_PD = ("np.select([inv['days_past_due'] <= 0, inv['days_past_due'] <= 30, inv['days_past_due'] <= 60,\n"
             "           inv['days_past_due'] <= 90], ['current', '1-30', '31-60', '61-90'], default='91+')")
BUCKET_PD_COLS = ("np.select([inv['days_past_due'] <= 0, inv['days_past_due'] <= 30, inv['days_past_due'] <= 60,\n"
                  "           inv['days_past_due'] <= 90], ['current', 'd1_30', 'd31_60', 'd61_90'], default='d91_plus')")

SETTLE_SQL = ("ev AS (\n"
              "  SELECT invoice_id, allocation_date AS event_date, allocated_amount AS amount FROM allocations\n"
              "  UNION ALL\n  SELECT invoice_id, issue_date, amount FROM credit_notes\n"
              "), cum AS (\n"
              "  SELECT invoice_id, event_date, SUM(amount) OVER (PARTITION BY invoice_id ORDER BY event_date) AS cum_amount\n"
              "  FROM ev\n"
              "), settled AS (\n"
              "  SELECT i.invoice_id, i.customer_id, i.currency_code, i.invoice_amount, i.issue_date, i.due_date,\n"
              "         MIN(c.event_date) AS settled_on\n"
              "  FROM invoices i JOIN cum c ON c.invoice_id = i.invoice_id\n"
              "  WHERE i.written_off_on IS NULL AND c.cum_amount >= i.invoice_amount - 0.005\n"
              "  GROUP BY i.invoice_id, i.customer_id, i.currency_code, i.invoice_amount, i.issue_date, i.due_date\n"
              "), s AS (\n"
              "  SELECT settled.*, CAST(julianday(settled_on) - julianday(issue_date) AS INTEGER) AS days_to_pay,\n"
              "         CAST(julianday(settled_on) - julianday(due_date) AS INTEGER) AS days_late\n"
              "  FROM settled WHERE settled_on BETWEEN '{lo}' AND '{hi}'\n)")
SETTLE_PD = ("ev = pd.concat([allocations[['invoice_id', 'allocation_date', 'allocated_amount']].set_axis(['invoice_id', 'd', 'amt'], axis=1),\n"
             "                credit_notes[['invoice_id', 'issue_date', 'amount']].set_axis(['invoice_id', 'd', 'amt'], axis=1)])\n"
             "ev = ev.groupby(['invoice_id', 'd'], as_index=False)['amt'].sum().sort_values(['invoice_id', 'd'])\n"
             "ev['cum'] = ev.groupby('invoice_id')['amt'].cumsum()\n"
             "ev = ev.merge(invoices.loc[invoices['written_off_on'].isna(), ['invoice_id', 'invoice_amount']], on='invoice_id')\n"
             "st = ev[ev['cum'] >= ev['invoice_amount'] - 0.005].groupby('invoice_id', as_index=False)['d'].min()\n"
             "s = st.rename(columns={{'d': 'settled_on'}}).merge(invoices, on='invoice_id')\n"
             "s = s[(s['settled_on'] >= '{lo}') & (s['settled_on'] <= '{hi}')].copy()\n"
             "s['days_to_pay'] = (s['settled_on'] - s['issue_date']).dt.days\n"
             "s['days_late'] = (s['settled_on'] - s['due_date']).dt.days\n")


# ===================================================================================== templates
def _t_ageing(f: SpecFactory) -> None:
    inst = [("currency", "2023-12-31"), ("currency", "2024-02-29"), ("currency", "2024-03-31"), ("currency", "2024-09-30"),
            ("currency", "2025-03-31"), ("currency", "2025-06-30"), ("segment", "2024-12-31")]
    for grain, d in inst:
        seg = grain == "segment"
        sql = ("WITH " + _sql_os(d) + "\n"
               f"SELECT o.currency_code{', c.segment' if seg else ''}, {BUCKET_SQL.replace('days_past_due', 'o.days_past_due')} AS ageing_bucket,\n"
               "       COUNT(*) AS invoice_count, SUM(o.outstanding) AS outstanding_amount\n"
               "FROM open_items o\n" + ("JOIN customers c ON c.customer_id = o.customer_id\n" if seg else "") +
               f"GROUP BY o.currency_code{', c.segment' if seg else ''}, ageing_bucket")
        keys = "['currency_code', 'segment', 'ageing_bucket']" if seg else "['currency_code', 'ageing_bucket']"
        pd_ = (_pd_os(d) + ("inv = inv.merge(customers[['customer_id', 'segment']], on='customer_id')\n" if seg else "") +
               f"inv['ageing_bucket'] = {BUCKET_PD}\n"
               f"result = inv.groupby({keys}).agg(invoice_count=('invoice_id', 'count'),\n"
               "                                  outstanding_amount=('outstanding', 'sum')).reset_index()\n")
        cols = ["currency_code"] + (["segment"] if seg else []) + ["ageing_bucket", "invoice_count", "outstanding_amount"]

        def oracle(t, d=d, seg=seg, cols=cols):
            segs = {c["customer_id"]: c["segment"] for c in t["customers"]}
            acc: dict[tuple, list] = {}
            for i, os_, dpd in _open_items(t, d):
                k = (i["currency_code"],) + ((segs[i["customer_id"]],) if seg else ()) + (ageing_bucket(dpd),)
                x = acc.setdefault(k, [0, 0.0])
                x[0] += 1
                x[1] += os_
            return frame(cols, [[*k, *v] for k, v in sorted(acc.items())])

        ctext = ", ".join(cols)
        by = "currency, segment and ageing bucket" if seg else "currency and ageing bucket"
        texts = {
            "formal": f"Produce the AR ageing as at {d} by {by}. Outstanding per invoice = invoice_amount less "
                      f"allocations dated on or before {d} and credit notes issued on or before {d}, for invoices issued "
                      f"by {d} and not written off by {d}; keep invoices with outstanding > 0.005. Bucket by days past "
                      f"due ({d} - due_date): 'current' (<= 0), '1-30', '31-60', '61-90', '91+'. Return {ctext}.",
            "conversational": f"What did our receivables ageing look like on {d}? Split by {by}: how many invoices and "
                              f"how much is still owed. Use what had actually been applied or credited by then, ignore "
                              f"anything written off by that date, and don't add different currencies together. "
                              f"Columns: {ctext}.",
            "abbreviated": f"AR ageing @ {d} by {by}; os = amt - alloc<=D - CN<=D, excl w/o<=D, os>0.005; buckets "
                           f"current/1-30/31-60/61-90/91+ -> {ctext}",
            "business_terminology": f"Aged debtors report at {d} ({by}) on an as-at basis (cash application, credit "
                                    f"notes and write-offs effective by the report date; recorded status ignored). "
                                    f"Columns: {ctext}.",
            "compound": f"Rebuild each invoice's balance at {d} from dated allocations, credit notes and write-offs, keep "
                        f"open items, compute days past due and the bucket, then count and total by {by}: {ctext}.",
        }
        if d.endswith(("03-31", "06-30", "09-30", "12-31")):
            texts["ambiguous"] = (f"Give me the quarter-end aged debtors by {by} for the quarter that just ended. "
                                  f"Columns: {ctext}.")
        f.add(template="ar_ageing_as_of", task_type="ar_ageing", category="aggregation", difficulty="advanced",
              tables=["invoices", "allocations", "credit_notes"] + (["customers"] if seg else []), texts=texts,
              oracle=oracle, fixtures=AR_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:-2], "measures": cols[-2:], "units": "invoice currency",
                        "currency_basis": "document currency (per currency rows)"},
              rule_ids=["AR-001", "AR-002", "AR-011"], eval_tags=["financial_edge_case"], params={"grain": grain, "as_of": d},
              context={"as_of_date": add_days(d, 3)} if "ambiguous" in texts else {"as_of_date": d})


def _t_ageing_pivot(f: SpecFactory) -> None:
    for d, ccy in (("2024-03-31", "GBP"), ("2025-06-30", "EUR"), ("2024-12-31", "USD"), ("2025-03-31", None)):
        where = f"WHERE currency_code = '{ccy}'\n" if ccy else ""
        sql = ("WITH " + _sql_os(d) + "\n"
               "SELECT customer_id, currency_code,\n"
               "       SUM(CASE WHEN days_past_due <= 0 THEN outstanding ELSE 0 END) AS current_amount,\n"
               "       SUM(CASE WHEN days_past_due BETWEEN 1 AND 30 THEN outstanding ELSE 0 END) AS d1_30,\n"
               "       SUM(CASE WHEN days_past_due BETWEEN 31 AND 60 THEN outstanding ELSE 0 END) AS d31_60,\n"
               "       SUM(CASE WHEN days_past_due BETWEEN 61 AND 90 THEN outstanding ELSE 0 END) AS d61_90,\n"
               "       SUM(CASE WHEN days_past_due > 90 THEN outstanding ELSE 0 END) AS d91_plus,\n"
               "       SUM(outstanding) AS total_outstanding\n"
               "FROM open_items\n" + where + "GROUP BY customer_id, currency_code")
        pd_ = (_pd_os(d) + (f"inv = inv[inv['currency_code'] == '{ccy}']\n" if ccy else "") +
               f"inv['bucket'] = {BUCKET_PD_COLS}\n"
               "pv = inv.pivot_table(index=['customer_id', 'currency_code'], columns='bucket', values='outstanding',\n"
               "                     aggfunc='sum', fill_value=0.0)\n"
               "pv = pv.reindex(columns=['current', 'd1_30', 'd31_60', 'd61_90', 'd91_plus'], fill_value=0.0)\n"
               "pv['total_outstanding'] = pv.sum(axis=1)\n"
               "result = pv.reset_index()\n")
        cols = ["customer_id", "currency_code", "current", "d1_30", "d31_60", "d61_90", "d91_plus", "total_outstanding"]

        def oracle(t, d=d, ccy=ccy, cols=cols):
            acc: dict[tuple, dict] = {}
            for i, os_, dpd in _open_items(t, d):
                if ccy and i["currency_code"] != ccy:
                    continue
                x = acc.setdefault((i["customer_id"], i["currency_code"]), defaultdict(float))
                x[_bucket_col(dpd)] += os_
                x["total"] += os_
            return frame(cols, [[*k, *(v[b] for b in BUCKET_COLS), v["total"]] for k, v in sorted(acc.items())])

        ctext = ", ".join(cols)
        scope = f"{ccy} customers" if ccy else "all customers (each customer has one billing currency)"
        texts = {
            "formal": f"Pivot the AR ageing as at {d} for {scope}: one row per customer_id and currency_code with the "
                      f"outstanding amount in each bucket column (current = not yet due, d1_30, d31_60, d61_90, d91_plus "
                      f"by days past due) and total_outstanding; 0 where a bucket is empty. Outstanding follows the "
                      f"as-at rule (allocations and credit notes dated by {d}; write-offs by {d} excluded; > 0.005). "
                      f"Return {ctext}.",
            "conversational": f"Can I see each customer's aged balance on {d} ({scope}), with the buckets as columns "
                              f"and a total? Columns: {ctext}.",
            "abbreviated": f"customer x bucket pivot of AR os @ {d}, {scope}, zero-filled -> {ctext}",
            "business_terminology": f"Customer-level aged trial balance at {d} for {scope}: current, 1-30, 31-60, 61-90 "
                                    f"and 90+ day columns with balance outstanding. Columns: {ctext}.",
            "compound": f"Compute each invoice's open balance and days past due at {d}, keep {scope}, then spread the "
                        f"balances into one column per bucket by customer and add the row total: {ctext}.",
        }
        f.add(template="ageing_customer_pivot", task_type="ageing_pivot", category="reshaping", difficulty="advanced",
              tables=["invoices", "allocations", "credit_notes"], texts=texts, oracle=oracle, fixtures=AR_FX,
              sql=sql, pandas=pd_,
              contract={"output_grain": ["customer_id", "currency_code"], "measures": cols[2:], "units": "invoice currency",
                        "currency_basis": "document currency"},
              rule_ids=["AR-001", "AR-002", "AR-011"], eval_tags=["financial_edge_case"], params={"as_of": d, "currency": ccy},
              context={"as_of_date": d})


def _t_dso(f: SpecFactory) -> None:
    inst = [("2024-01-01", "2024-03-31", False, "Q1 2024"), ("2024-04-01", "2024-06-30", False, "Q2 2024"),
            ("2024-02-01", "2024-02-29", False, "February 2024"), ("2025-04-01", "2025-06-30", True, "Q2 2025"),
            ("2024-01-01", "2024-12-31", False, "calendar 2024")]
    for lo, hi, seg, label in inst:
        days = days_between(lo, hi) + 1
        kc = "currency_code, segment" if seg else "currency_code"
        cj = "  JOIN customers cu ON cu.customer_id = {a}.customer_id\n" if seg else ""
        sql = ("WITH " + _sql_os(hi) + ",\n"
               "ar AS (\n  SELECT o.currency_code" + (", cu.segment" if seg else "") + ", SUM(o.outstanding) AS ar_balance\n"
               "  FROM open_items o\n" + cj.format(a="o") + f"  GROUP BY o.currency_code{', cu.segment' if seg else ''}\n"
               "), sales AS (\n  SELECT currency_code" + (", segment" if seg else "") + ", SUM(amt) AS net_credit_sales FROM (\n"
               "    SELECT i.currency_code" + (", cu.segment" if seg else "") + ", i.invoice_amount AS amt FROM invoices i\n" +
               ("    " + cj.format(a="i").strip() + "\n" if seg else "") +
               f"    WHERE i.issue_date BETWEEN '{lo}' AND '{hi}'\n    UNION ALL\n"
               "    SELECT i.currency_code" + (", cu.segment" if seg else "") + ", -c.amount FROM credit_notes c\n"
               "    JOIN invoices i ON i.invoice_id = c.invoice_id\n" +
               ("    " + cj.format(a="i").strip() + "\n" if seg else "") +
               f"    WHERE c.issue_date BETWEEN '{lo}' AND '{hi}'\n  ) x\n  GROUP BY {kc}\n"
               f"), k AS (\n  SELECT {kc} FROM ar UNION SELECT {kc} FROM sales\n)\n"
               f"SELECT k.currency_code{', k.segment' if seg else ''}, COALESCE(ar.ar_balance, 0) AS ar_balance,\n"
               "       COALESCE(s.net_credit_sales, 0) AS net_credit_sales,\n"
               f"       CASE WHEN s.net_credit_sales > 0.005 THEN COALESCE(ar.ar_balance, 0) / s.net_credit_sales * {days} END AS dso_days\n"
               "FROM k\n"
               "LEFT JOIN ar ON ar.currency_code = k.currency_code" + (" AND ar.segment = k.segment" if seg else "") + "\n"
               "LEFT JOIN sales s ON s.currency_code = k.currency_code" + (" AND s.segment = k.segment" if seg else ""))
        keys = "['currency_code', 'segment']" if seg else "'currency_code'"
        pd_ = (_pd_os(hi) +
               ("seg = customers.set_index('customer_id')['segment']\ninv['segment'] = inv['customer_id'].map(seg)\n" if seg else "") +
               f"ar = inv.groupby({keys})['outstanding'].sum().rename('ar_balance')\n"
               f"w = invoices[(invoices['issue_date'] >= '{lo}') & (invoices['issue_date'] <= '{hi}')].copy()\n"
               f"cn = credit_notes[(credit_notes['issue_date'] >= '{lo}') & (credit_notes['issue_date'] <= '{hi}')]\n"
               "cn = cn.merge(invoices[['invoice_id', 'currency_code', 'customer_id']], on='invoice_id', suffixes=('_cn', ''))\n" +
               ("w['segment'] = w['customer_id'].map(seg)\ncn['segment'] = cn['customer_id'].map(seg)\n" if seg else "") +
               f"sales = w.groupby({keys})['invoice_amount'].sum().sub(cn.groupby({keys})['amount'].sum(), fill_value=0.0)\n"
               "res = pd.concat([ar, sales.rename('net_credit_sales')], axis=1).fillna(0.0)\n"
               f"res['dso_days'] = (res['ar_balance'] / res['net_credit_sales'] * {days}).where(res['net_credit_sales'] > 0.005)\n"
               f"result = res.rename_axis({keys}).reset_index()\n")
        cols = ["currency_code"] + (["segment"] if seg else []) + ["ar_balance", "net_credit_sales", "dso_days"]

        def oracle(t, lo=lo, hi=hi, seg=seg, days=days, cols=cols):
            segs = {c["customer_id"]: c["segment"] for c in t["customers"]}
            invs = {i["invoice_id"]: i for i in t["invoices"]}

            def key(i):
                return (i["currency_code"],) + ((segs[i["customer_id"]],) if seg else ())

            ar: dict[tuple, float] = defaultdict(float)
            sales: dict[tuple, float] = defaultdict(float)
            for i, os_, _ in _open_items(t, hi):
                ar[key(i)] += os_
            for i in t["invoices"]:
                if lo <= i["issue_date"] <= hi:
                    sales[key(i)] += i["invoice_amount"]
            for c in t["credit_notes"]:
                if lo <= c["issue_date"] <= hi:
                    sales[key(invs[c["invoice_id"]])] -= c["amount"]
            rows = []
            for k in sorted(set(ar) | set(sales)):
                s = sales.get(k, 0.0)
                rows.append([*k, ar.get(k, 0.0), s, ar.get(k, 0.0) / s * days if s > 0.005 else None])
            return frame(cols, rows)

        ctext = ", ".join(cols)
        by = "currency and segment" if seg else "currency"
        texts = {
            "formal": f"Compute days sales outstanding for {label} ({lo} to {hi}, {days} days) by {by}: ar_balance = "
                      f"open AR at {hi} (as-at outstanding > 0.005, write-offs by {hi} excluded), net_credit_sales = "
                      f"gross invoices issued in the period minus credit notes issued in the period, dso_days = "
                      f"ar_balance / net_credit_sales x {days}, NULL when net credit sales <= 0. Include every {by} with "
                      f"AR or sales activity. Return {ctext}.",
            "conversational": f"What was our DSO for {label} by {by}? Use the receivables still open at {hi} against "
                              f"what we billed (net of credit notes) during the period, scaled to the {days} days; leave it "
                              f"blank if nothing was billed. Columns: {ctext}.",
            "abbreviated": f"DSO {lo}..{hi} by {by}: AR@{hi} / (inv - CN in period) * {days}; NULL if sales<=0 -> {ctext}",
            "business_terminology": f"Simple-method DSO for {label} by {by} (period-end debtors over net credit sales "
                                    f"times days in period; no cross-currency aggregation). Columns: {ctext}.",
            "compound": f"Compute open AR at {hi}, compute net credit sales issued {lo}..{hi}, outer-combine them by {by} "
                        f"and derive DSO over {days} days with NULL for non-positive sales: {ctext}.",
        }
        texts["ambiguous"] = (f"What's DSO for the period just closed ({label}) by {by}, the usual way (period-end AR over "
                              f"net credit sales x days)? Columns: {ctext}.")
        f.add(template="dso_by_currency", task_type="days_sales_outstanding", category="calculation", difficulty="advanced",
              tables=["invoices", "allocations", "credit_notes"] + (["customers"] if seg else []), texts=texts,
              oracle=oracle, fixtures=AR_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:-3], "measures": cols[-3:], "units": "invoice currency / days",
                        "currency_basis": "document currency"},
              rule_ids=["AR-001", "AR-003", "AR-011"], eval_tags=["financial_edge_case"],
              params={"start": lo, "end": hi, "by_segment": seg}, context={"as_of_date": add_days(hi, 2),
                                                                           "dso_period": f"{lo} to {hi}",
                                                                           "definitions": {"DSO": (
                  "dso_days = ar_balance / net_credit_sales x days in the period (simple method); ar_balance = open "
                  "AR at the period end (as-at outstanding > 0.005, write-offs by then excluded); net_credit_sales = "
                  "gross invoices issued in the period minus credit notes issued in the period; dso_days is NULL "
                  "when net_credit_sales <= 0; every group with AR or sales activity is reported, in its own "
                  "document currency (never aggregated across currencies)")}})


def _t_overdue(f: SpecFactory) -> None:
    inst = [("list", "2024-03-31", 0, None), ("list", "2025-06-30", 60, None), ("list", "2024-12-31", 30, "EUR"),
            ("by_customer", "2025-06-30", 0, None), ("list", "2023-12-31", 90, None)]
    for kind, d, n, ccy in inst:
        cond = f"days_past_due > {n}" + (f" AND currency_code = '{ccy}'" if ccy else "")
        pcond = f"(inv['days_past_due'] > {n})" + (f" & (inv['currency_code'] == '{ccy}')" if ccy else "")
        if kind == "list":
            sql = ("WITH " + _sql_os(d) + "\nSELECT invoice_id, customer_id, currency_code, due_date, days_past_due, outstanding\n"
                   f"FROM open_items\nWHERE {cond}")
            pd_ = _pd_os(d) + f"result = inv.loc[{pcond}, ['invoice_id', 'customer_id', 'currency_code', 'due_date', 'days_past_due', 'outstanding']]\n"
            cols = ["invoice_id", "customer_id", "currency_code", "due_date", "days_past_due", "outstanding"]
        else:
            sql = ("WITH " + _sql_os(d) + "\nSELECT customer_id, currency_code, COUNT(*) AS overdue_invoices,\n"
                   "       SUM(outstanding) AS overdue_amount, MAX(days_past_due) AS oldest_days_past_due\n"
                   f"FROM open_items\nWHERE {cond}\nGROUP BY customer_id, currency_code")
            pd_ = (_pd_os(d) + f"o = inv[{pcond}]\n"
                   "result = o.groupby(['customer_id', 'currency_code']).agg(overdue_invoices=('invoice_id', 'count'),\n"
                   "    overdue_amount=('outstanding', 'sum'), oldest_days_past_due=('days_past_due', 'max')).reset_index()\n")
            cols = ["customer_id", "currency_code", "overdue_invoices", "overdue_amount", "oldest_days_past_due"]

        def oracle(t, kind=kind, d=d, n=n, ccy=ccy, cols=cols):
            items = [(i, os_, dpd) for i, os_, dpd in _open_items(t, d) if dpd > n and (not ccy or i["currency_code"] == ccy)]
            if kind == "list":
                return frame(cols, [[i["invoice_id"], i["customer_id"], i["currency_code"], i["due_date"], dpd, os_]
                                    for i, os_, dpd in items])
            acc: dict[tuple, list] = {}
            for i, os_, dpd in items:
                x = acc.setdefault((i["customer_id"], i["currency_code"]), [0, 0.0, 0])
                x[0] += 1
                x[1] += os_
                x[2] = max(x[2], dpd)
            return frame(cols, [[*k, *v] for k, v in sorted(acc.items())])

        ctext = ", ".join(cols)
        thr = "overdue (at least 1 day past due)" if n == 0 else f"more than {n} days past due"
        scope = f" {ccy}" if ccy else ""
        what = "list each such invoice" if kind == "list" else "summarise by customer (count, amount, oldest days past due)"
        texts = {
            "formal": f"As at {d}, find{scope} invoices that are open (as-at outstanding > 0.005 from allocations and "
                      f"credit notes dated by {d}, not written off by {d}) and {thr} (days past due = {d} - due_date); "
                      f"{what}. Return {ctext}.",
            "conversational": f"Which{scope} invoices were {thr} on {d}? " +
                              ("Show each one with how late it is and what's left to pay. " if kind == "list" else
                               "Roll it up per customer with the count, the amount and the worst one. ") +
                              f"Columns: {ctext}.",
            "abbreviated": f"overdue @ {d}{scope}: open items, dpd > {n} -> {ctext}",
            "business_terminology": f"Collections worklist at {d}:{scope} past-due receivables ({thr}) on an as-at "
                                    f"basis. Columns: {ctext}.",
            "compound": f"Rebuild open balances at {d}, compute days past due, keep{scope} items with dpd > {n}" +
                        (", then aggregate by customer" if kind != "list" else "") + f": {ctext}.",
        }
        if d == EXTRACT:
            texts["ambiguous"] = (f"What's overdue{' by customer' if kind != 'list' else ''} right now ({thr}){scope}? "
                                  f"Columns: {ctext}.")
        f.add(template="overdue_invoices", task_type=f"overdue_{kind}", category="filtering" if kind == "list" else "aggregation",
              difficulty="intermediate", tables=["invoices", "allocations", "credit_notes"], texts=texts, oracle=oracle,
              fixtures=AR_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1] if kind == "list" else cols[:2], "measures": cols[-2:] if kind == "list" else cols[2:],
                        "units": "invoice currency / days", "currency_basis": "document currency"},
              rule_ids=["AR-001", "AR-002", "AR-004"] + (["AR-011"] if kind != "list" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind, "as_of": d, "min_days": n, "currency": ccy},
              context={"as_of_date": d})


def _t_cash_application(f: SpecFactory) -> None:
    inst = [("unapplied", "2024-03-31", None), ("unapplied", "2025-06-30", None),
            ("summary", "2024-10-01", "2024-12-31"), ("lag", "2025-01-01", "2025-06-30"), ("summary", "2024-01-01", "2024-03-31")]
    for kind, a, b in inst:
        if kind == "unapplied":
            d = a
            sql = ("SELECT r.receipt_id, r.customer_id, r.currency_code, r.receipt_date, r.amount,\n"
                   "       COALESCE(x.applied, 0) AS applied_amount, r.amount - COALESCE(x.applied, 0) AS unapplied_amount\n"
                   "FROM receipts r\nLEFT JOIN (SELECT receipt_id, SUM(allocated_amount) AS applied FROM allocations\n"
                   f"           WHERE allocation_date <= '{d}' GROUP BY receipt_id) x ON x.receipt_id = r.receipt_id\n"
                   f"WHERE r.receipt_date <= '{d}' AND r.amount - COALESCE(x.applied, 0) > 0.005")
            pd_ = (f"applied = allocations[allocations['allocation_date'] <= '{d}'].groupby('receipt_id')['allocated_amount'].sum()\n"
                   f"r = receipts[receipts['receipt_date'] <= '{d}'].copy()\n"
                   "r['applied_amount'] = r['receipt_id'].map(applied).fillna(0.0)\n"
                   "r['unapplied_amount'] = r['amount'] - r['applied_amount']\n"
                   "result = r.loc[r['unapplied_amount'] > 0.005, ['receipt_id', 'customer_id', 'currency_code', 'receipt_date',\n"
                   "                                              'amount', 'applied_amount', 'unapplied_amount']]\n")
            cols = ["receipt_id", "customer_id", "currency_code", "receipt_date", "amount", "applied_amount", "unapplied_amount"]
        elif kind == "summary":
            sql = ("SELECT r.currency_code, COUNT(*) AS receipts, SUM(r.amount) AS received_amount,\n"
                   "       SUM(COALESCE(x.applied, 0)) AS applied_amount, SUM(r.amount - COALESCE(x.applied, 0)) AS unapplied_amount\n"
                   "FROM receipts r\nLEFT JOIN (SELECT receipt_id, SUM(allocated_amount) AS applied FROM allocations\n"
                   f"           WHERE allocation_date <= '{b}' GROUP BY receipt_id) x ON x.receipt_id = r.receipt_id\n"
                   f"WHERE r.receipt_date BETWEEN '{a}' AND '{b}'\nGROUP BY r.currency_code")
            pd_ = (f"applied = allocations[allocations['allocation_date'] <= '{b}'].groupby('receipt_id')['allocated_amount'].sum()\n"
                   f"r = receipts[(receipts['receipt_date'] >= '{a}') & (receipts['receipt_date'] <= '{b}')].copy()\n"
                   "r['applied'] = r['receipt_id'].map(applied).fillna(0.0)\n"
                   "r['unapplied'] = r['amount'] - r['applied']\n"
                   "result = r.groupby('currency_code').agg(receipts=('receipt_id', 'count'), received_amount=('amount', 'sum'),\n"
                   "                                       applied_amount=('applied', 'sum'), unapplied_amount=('unapplied', 'sum')).reset_index()\n")
            cols = ["currency_code", "receipts", "received_amount", "applied_amount", "unapplied_amount"]
        else:
            sql = ("SELECT r.currency_code, COUNT(*) AS allocations,\n"
                   "       AVG(julianday(a.allocation_date) - julianday(r.receipt_date)) AS avg_lag_days,\n"
                   "       MAX(CAST(julianday(a.allocation_date) - julianday(r.receipt_date) AS INTEGER)) AS max_lag_days\n"
                   "FROM allocations a JOIN receipts r ON r.receipt_id = a.receipt_id\n"
                   f"WHERE a.allocation_date BETWEEN '{a}' AND '{b}'\nGROUP BY r.currency_code")
            pd_ = (f"al = allocations[(allocations['allocation_date'] >= '{a}') & (allocations['allocation_date'] <= '{b}')]\n"
                   "m = al.merge(receipts[['receipt_id', 'receipt_date', 'currency_code']], on='receipt_id')\n"
                   "m['lag'] = (m['allocation_date'] - m['receipt_date']).dt.days\n"
                   "result = m.groupby('currency_code').agg(allocations=('allocation_id', 'count'), avg_lag_days=('lag', 'mean'),\n"
                   "                                       max_lag_days=('lag', 'max')).reset_index()\n")
            cols = ["currency_code", "allocations", "avg_lag_days", "max_lag_days"]

        def oracle(t, kind=kind, a=a, b=b, cols=cols):
            if kind == "lag":
                rc = {r["receipt_id"]: r for r in t["receipts"]}
                acc: dict[str, list] = {}
                for al in t["allocations"]:
                    r = rc.get(al["receipt_id"])
                    if r is None or not a <= al["allocation_date"] <= b:
                        continue
                    lag = days_between(r["receipt_date"], al["allocation_date"])
                    x = acc.setdefault(r["currency_code"], [0, 0, -10 ** 9])
                    x[0] += 1
                    x[1] += lag
                    x[2] = max(x[2], lag)
                return frame(cols, [[k, n, s / n, m] for k, (n, s, m) in sorted(acc.items())])
            cut = a if kind == "unapplied" else b
            applied: dict[str, int] = defaultdict(int)
            for al in t["allocations"]:
                if al["allocation_date"] <= cut:
                    applied[al["receipt_id"]] += cents(al["allocated_amount"])
            if kind == "unapplied":
                rows = []
                for r in t["receipts"]:
                    un = cents(r["amount"]) - applied[r["receipt_id"]]
                    if r["receipt_date"] <= a and un >= 1:
                        rows.append([r["receipt_id"], r["customer_id"], r["currency_code"], r["receipt_date"], r["amount"],
                                     applied[r["receipt_id"]] / 100, un / 100])
                return frame(cols, rows)
            acc2: dict[str, list] = {}
            for r in t["receipts"]:
                if a <= r["receipt_date"] <= b:
                    x = acc2.setdefault(r["currency_code"], [0, 0, 0])
                    x[0] += 1
                    x[1] += cents(r["amount"])
                    x[2] += applied[r["receipt_id"]]
            return frame(cols, [[k, n, rec / 100, ap / 100, (rec - ap) / 100] for k, (n, rec, ap) in sorted(acc2.items())])

        ctext = ", ".join(cols)
        if kind == "unapplied":
            texts = {
                "formal": f"List receipts dated on or before {a} that are not fully applied as at {a}: applied_amount = "
                          f"allocations of the receipt dated on or before {a}; unapplied_amount = amount - applied_amount; "
                          f"keep unapplied > 0.005. Return {ctext}.",
                "conversational": f"Which payments had we received by {a} but not (fully) matched to invoices by then? "
                                  f"Show what was applied and what's left: {ctext}.",
                "abbreviated": f"unapplied cash @ {a}: receipts<=D, applied = alloc<=D, unapplied>0.005 -> {ctext}",
                "business_terminology": f"Unallocated cash / suspense report at {a} (cash received but not applied, "
                                        f"including on-account overpayments). Columns: {ctext}.",
                "compound": f"Total each receipt's allocations dated up to {a}, subtract from the receipt amount for "
                            f"receipts dated up to {a}, and keep the ones with money left: {ctext}.",
            }
            if a == EXTRACT:
                texts["ambiguous"] = f"What cash is sitting unapplied at the moment? Columns: {ctext}."
        elif kind == "summary":
            texts = {
                "formal": f"Summarise receipts dated {a} to {b} by currency: number of receipts, amount received, amount "
                          f"applied (allocations of those receipts dated on or before {b}) and unapplied remainder. "
                          f"Return {ctext}.",
                "conversational": f"For cash that came in between {a} and {b}, how much per currency did we get and how "
                                  f"much of it had been matched to invoices by {b}? Columns: {ctext}.",
                "abbreviated": f"receipts {a}..{b} by ccy: count, received, applied (alloc<={b}), unapplied -> {ctext}",
                "business_terminology": f"Cash application rate for {a} to {b} by currency (received vs applied as at "
                                        f"period end). Columns: {ctext}.",
                "compound": f"Take receipts dated {a}..{b}, attach their allocations dated up to {b}, compute applied and "
                            f"unapplied per receipt and total by currency: {ctext}.",
            }
        else:
            texts = {
                "formal": f"For allocations dated {a} to {b}, measure the cash-application lag (allocation_date - the "
                          f"receipt's receipt_date, in days) by receipt currency: number of allocations, average lag and "
                          f"maximum lag. Return {ctext}.",
                "conversational": f"How long did it take us to apply cash to invoices between {a} and {b}? Per currency: "
                                  f"how many allocations, average and worst delay in days. Columns: {ctext}.",
                "abbreviated": f"alloc {a}..{b}: lag = alloc_date - receipt_date by ccy: n, avg, max -> {ctext}",
                "business_terminology": f"Cash-application cycle time ({a} to {b}) by currency. Columns: {ctext}.",
                "compound": f"Join allocations dated {a}..{b} to their receipts, compute the day lag, then count, average "
                            f"and max it per currency: {ctext}.",
            }
        f.add(template="cash_application", task_type=f"cash_application_{kind}",
              category="reconciliation" if kind != "lag" else "calculation", difficulty="intermediate",
              tables=["receipts", "allocations"], texts=texts, oracle=oracle, fixtures=AR_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "receipt currency",
                        "currency_basis": "document currency"},
              rule_ids=["AR-005", "AR-011"], eval_tags=["financial_edge_case"], params={"kind": kind, "from": a, "to": b},
              context={"as_of_date": a if kind == "unapplied" else b})


def _t_credit_limit(f: SpecFactory) -> None:
    for kind, d in (("breach", "2024-03-31"), ("breach", "2024-12-31"), ("breach", "2025-06-30"), ("top_util", "2025-06-30")):
        if kind == "breach":
            sql = ("WITH " + _sql_os(d) + ",\nexposure AS (SELECT customer_id, SUM(outstanding) AS exposure FROM open_items GROUP BY customer_id)\n"
                   "SELECT c.customer_id, c.billing_currency, c.credit_limit, e.exposure, e.exposure - c.credit_limit AS excess\n"
                   "FROM customers c JOIN exposure e ON e.customer_id = c.customer_id\nWHERE e.exposure > c.credit_limit")
            pd_ = (_pd_os(d) + "e = inv.groupby('customer_id')['outstanding'].sum().rename('exposure').reset_index()\n"
                   "m = customers.merge(e, on='customer_id')\nm = m[m['exposure'] > m['credit_limit']].copy()\n"
                   "m['excess'] = m['exposure'] - m['credit_limit']\n"
                   "result = m[['customer_id', 'billing_currency', 'credit_limit', 'exposure', 'excess']]\n")
            cols = ["customer_id", "billing_currency", "credit_limit", "exposure", "excess"]
            compare = None
        else:
            sql = ("WITH " + _sql_os(d) + ",\nexposure AS (SELECT customer_id, SUM(outstanding) AS exposure FROM open_items GROUP BY customer_id)\n"
                   "SELECT c.customer_id, c.credit_limit, e.exposure, e.exposure / c.credit_limit AS utilisation\n"
                   "FROM customers c JOIN exposure e ON e.customer_id = c.customer_id\n"
                   "ORDER BY utilisation DESC, c.customer_id ASC\nLIMIT 5")
            pd_ = (_pd_os(d) + "e = inv.groupby('customer_id')['outstanding'].sum().rename('exposure').reset_index()\n"
                   "m = customers.merge(e, on='customer_id')\n"
                   "m['utilisation'] = m['exposure'] / m['credit_limit']\n"
                   "m = m.sort_values(['utilisation', 'customer_id'], ascending=[False, True]).head(5)\n"
                   "result = m[['customer_id', 'credit_limit', 'exposure', 'utilisation']]\n")
            cols = ["customer_id", "credit_limit", "exposure", "utilisation"]
            compare = {"order_matters": True}

        def oracle(t, kind=kind, d=d, cols=cols):
            cust = {c["customer_id"]: c for c in t["customers"]}
            exp: dict[str, float] = defaultdict(float)
            for i, os_, _ in _open_items(t, d):
                exp[i["customer_id"]] += os_
            if kind == "breach":
                return frame(cols, [[k, cust[k]["billing_currency"], cust[k]["credit_limit"], v, v - cust[k]["credit_limit"]]
                                    for k, v in sorted(exp.items()) if v > cust[k]["credit_limit"]])
            rows = sorted(([k, cust[k]["credit_limit"], v, v / cust[k]["credit_limit"]] for k, v in exp.items()),
                          key=lambda r: (-r[3], r[0]))[:5]
            return frame(cols, rows)

        ctext = ", ".join(cols)
        if kind == "breach":
            texts = {
                "formal": f"Identify customers whose credit exposure as at {d} exceeds their credit limit. Exposure = "
                          f"sum of as-at outstanding on the customer's open invoices (allocations and credit notes dated "
                          f"by {d}, write-offs by {d} excluded); unapplied cash is not netted. excess = exposure - "
                          f"credit_limit. Return {ctext}.",
                "conversational": f"Who was over their credit limit on {d}? Base it on what they actually owed then "
                                  f"(don't offset unapplied payments). Columns: {ctext}.",
                "abbreviated": f"credit limit breaches @ {d}: exposure = sum open os per customer > credit_limit -> {ctext}",
                "business_terminology": f"Credit-limit excess report at {d} (gross receivable exposure in billing "
                                        f"currency vs approved limit). Columns: {ctext}.",
                "compound": f"Compute open balances at {d}, sum by customer, join the customer master and keep exposures "
                            f"above the limit with the excess: {ctext}.",
            }
            if d == EXTRACT:
                texts["ambiguous"] = f"Which accounts are currently over limit? Columns: {ctext}."
        else:
            texts = {
                "formal": f"Rank customers by credit-limit utilisation as at {d} (utilisation = exposure / credit_limit, "
                          f"exposure = sum of as-at outstanding on open invoices) and return the top 5, highest first, "
                          f"ties broken by customer_id ascending. Return {ctext}.",
                "conversational": f"Which five customers are using the biggest share of their credit limit as of {d}? "
                                  f"Highest first; if two tie, lower customer_id first. Columns: {ctext}.",
                "abbreviated": f"top 5 utilisation @ {d} (exposure/limit desc, customer_id asc) -> {ctext}",
                "business_terminology": f"Credit utilisation league table at {d}, top five accounts by drawn share of "
                                        f"limit (tie-break customer_id). Columns: {ctext}.",
                "compound": f"Sum open balances per customer at {d}, divide by credit_limit, sort descending with "
                            f"customer_id as tie-breaker and take five rows: {ctext}.",
            }
        f.add(template="credit_limit_exposure", task_type=f"credit_limit_{kind}", category="calculation",
              difficulty="intermediate" if kind == "breach" else "advanced",
              tables=["customers", "invoices", "allocations", "credit_notes"], texts=texts, oracle=oracle, fixtures=AR_FX,
              sql=sql, pandas=pd_, compare=compare,
              contract={"output_grain": ["customer_id"], "measures": cols[2:], "units": "billing currency",
                        "currency_basis": "customer billing currency"},
              rule_ids=["AR-001", "AR-006"], eval_tags=["financial_edge_case"], params={"kind": kind, "as_of": d},
              context={"as_of_date": d})


def _t_integrity(f: SpecFactory) -> None:
    for kind in ("status_mismatch", "orphan_allocations", "over_applied_invoices", "over_allocated_receipts"):
        if kind == "status_mismatch":
            sql = ("WITH a AS (SELECT invoice_id, SUM(allocated_amount) AS applied FROM allocations GROUP BY invoice_id),\n"
                   "c AS (SELECT invoice_id, SUM(amount) AS credited FROM credit_notes GROUP BY invoice_id),\n"
                   "d AS (\n  SELECT i.invoice_id, i.status,\n"
                   "         i.invoice_amount - COALESCE(a.applied, 0) - COALESCE(c.credited, 0) AS outstanding,\n"
                   "         CASE WHEN i.written_off_on IS NOT NULL THEN 'written_off'\n"
                   "              WHEN i.invoice_amount - COALESCE(a.applied, 0) - COALESCE(c.credited, 0) < 0.005 THEN 'paid'\n"
                   "              WHEN COALESCE(a.applied, 0) + COALESCE(c.credited, 0) >= 0.005 THEN 'partially_paid'\n"
                   "              ELSE 'open' END AS derived_status\n"
                   "  FROM invoices i LEFT JOIN a ON a.invoice_id = i.invoice_id LEFT JOIN c ON c.invoice_id = i.invoice_id\n)\n"
                   "SELECT invoice_id, status AS recorded_status, derived_status, outstanding FROM d WHERE status <> derived_status")
            pd_ = ("ap = allocations.groupby('invoice_id')['allocated_amount'].sum()\n"
                   "cr = credit_notes.groupby('invoice_id')['amount'].sum()\n"
                   "i = invoices.copy()\n"
                   "i['applied'] = i['invoice_id'].map(ap).fillna(0.0) + i['invoice_id'].map(cr).fillna(0.0)\n"
                   "i['outstanding'] = i['invoice_amount'] - i['applied']\n"
                   "i['derived_status'] = np.select([i['written_off_on'].notna(), i['outstanding'] < 0.005, i['applied'] >= 0.005],\n"
                   "                                ['written_off', 'paid', 'partially_paid'], default='open')\n"
                   "m = i[i['status'] != i['derived_status']]\n"
                   "result = m[['invoice_id', 'status', 'derived_status', 'outstanding']]\n")
            cols = ["invoice_id", "recorded_status", "derived_status", "outstanding"]
            tables = ["invoices", "allocations", "credit_notes"]
        elif kind == "orphan_allocations":
            sql = ("SELECT a.allocation_id, a.receipt_id, a.invoice_id,\n"
                   "       CASE WHEN r.receipt_id IS NULL AND i.invoice_id IS NULL THEN 'unknown_receipt_and_invoice'\n"
                   "            WHEN r.receipt_id IS NULL THEN 'unknown_receipt' ELSE 'unknown_invoice' END AS issue\n"
                   "FROM allocations a\nLEFT JOIN receipts r ON r.receipt_id = a.receipt_id\n"
                   "LEFT JOIN invoices i ON i.invoice_id = a.invoice_id\nWHERE r.receipt_id IS NULL OR i.invoice_id IS NULL")
            pd_ = ("no_r = ~allocations['receipt_id'].isin(receipts['receipt_id'])\n"
                   "no_i = ~allocations['invoice_id'].isin(invoices['invoice_id'])\n"
                   "o = allocations[no_r | no_i].copy()\n"
                   "o['issue'] = np.select([no_r[no_r | no_i] & no_i[no_r | no_i], no_r[no_r | no_i]],\n"
                   "                       ['unknown_receipt_and_invoice', 'unknown_receipt'], default='unknown_invoice')\n"
                   "result = o[['allocation_id', 'receipt_id', 'invoice_id', 'issue']]\n")
            cols = ["allocation_id", "receipt_id", "invoice_id", "issue"]
            tables = ["allocations", "receipts", "invoices"]
        elif kind == "over_applied_invoices":
            sql = ("WITH x AS (\n  SELECT invoice_id, SUM(amt) AS applied FROM (\n"
                   "    SELECT invoice_id, allocated_amount AS amt FROM allocations\n    UNION ALL\n"
                   "    SELECT invoice_id, amount FROM credit_notes\n  ) u GROUP BY invoice_id\n)\n"
                   "SELECT i.invoice_id, i.invoice_amount, x.applied AS applied_and_credited, x.applied - i.invoice_amount AS excess\n"
                   "FROM invoices i JOIN x ON x.invoice_id = i.invoice_id\nWHERE x.applied - i.invoice_amount >= 0.005")
            pd_ = ("u = pd.concat([allocations[['invoice_id', 'allocated_amount']].set_axis(['invoice_id', 'amt'], axis=1),\n"
                   "               credit_notes[['invoice_id', 'amount']].set_axis(['invoice_id', 'amt'], axis=1)])\n"
                   "x = u.groupby('invoice_id', as_index=False)['amt'].sum()\n"
                   "m = invoices.merge(x, on='invoice_id')\nm['excess'] = m['amt'] - m['invoice_amount']\n"
                   "result = m.loc[m['excess'] >= 0.005, ['invoice_id', 'invoice_amount', 'amt', 'excess']]\n")
            cols = ["invoice_id", "invoice_amount", "applied_and_credited", "excess"]
            tables = ["invoices", "allocations", "credit_notes"]
        else:
            sql = ("SELECT r.receipt_id, r.amount, SUM(a.allocated_amount) AS allocated, SUM(a.allocated_amount) - r.amount AS excess\n"
                   "FROM receipts r JOIN allocations a ON a.receipt_id = r.receipt_id\n"
                   "GROUP BY r.receipt_id, r.amount\nHAVING SUM(a.allocated_amount) - r.amount >= 0.005")
            pd_ = ("x = allocations.groupby('receipt_id', as_index=False)['allocated_amount'].sum()\n"
                   "m = receipts.merge(x, on='receipt_id')\nm['excess'] = m['allocated_amount'] - m['amount']\n"
                   "result = m.loc[m['excess'] >= 0.005, ['receipt_id', 'amount', 'allocated_amount', 'excess']]\n")
            cols = ["receipt_id", "amount", "allocated", "excess"]
            tables = ["receipts", "allocations"]

        def oracle(t, kind=kind, cols=cols):
            if kind == "status_mismatch":
                ap: dict[str, int] = defaultdict(int)
                for a in t["allocations"]:
                    ap[a["invoice_id"]] += cents(a["allocated_amount"])
                for c in t["credit_notes"]:
                    ap[c["invoice_id"]] += cents(c["amount"])
                rows = []
                for i in t["invoices"]:
                    ds = _derived_status(i, ap[i["invoice_id"]])
                    if ds != i["status"]:
                        rows.append([i["invoice_id"], i["status"], ds, (cents(i["invoice_amount"]) - ap[i["invoice_id"]]) / 100])
                return frame(cols, rows)
            if kind == "orphan_allocations":
                rids = {r["receipt_id"] for r in t["receipts"]}
                iids = {i["invoice_id"] for i in t["invoices"]}
                rows = []
                for a in t["allocations"]:
                    nr, ni = a["receipt_id"] not in rids, a["invoice_id"] not in iids
                    if nr or ni:
                        rows.append([a["allocation_id"], a["receipt_id"], a["invoice_id"],
                                     "unknown_receipt_and_invoice" if nr and ni else "unknown_receipt" if nr else "unknown_invoice"])
                return frame(cols, rows)
            if kind == "over_applied_invoices":
                ap2: dict[str, int] = defaultdict(int)
                for a in t["allocations"]:
                    ap2[a["invoice_id"]] += cents(a["allocated_amount"])
                for c in t["credit_notes"]:
                    ap2[c["invoice_id"]] += cents(c["amount"])
                return frame(cols, [[i["invoice_id"], i["invoice_amount"], ap2[i["invoice_id"]] / 100,
                                     (ap2[i["invoice_id"]] - cents(i["invoice_amount"])) / 100]
                                    for i in t["invoices"] if ap2[i["invoice_id"]] - cents(i["invoice_amount"]) >= 1])
            al: dict[str, int] = defaultdict(int)
            for a in t["allocations"]:
                al[a["receipt_id"]] += cents(a["allocated_amount"])
            return frame(cols, [[r["receipt_id"], r["amount"], al[r["receipt_id"]] / 100, (al[r["receipt_id"]] - cents(r["amount"])) / 100]
                                for r in t["receipts"] if r["receipt_id"] in al and al[r["receipt_id"]] - cents(r["amount"]) >= 1])

        ctext = ", ".join(cols)
        T = {
            "status_mismatch": {
                "formal": "Check recorded invoice statuses against the status derived from all allocations and credit "
                          "notes: 'written_off' if written_off_on is set, else 'paid' if invoice_amount - allocations - "
                          "credit notes < 0.005, else 'partially_paid' if anything was applied or credited, else 'open'. "
                          f"List mismatches with the remaining balance. Return {ctext}.",
                "conversational": f"Are any invoice statuses wrong given the payments and credits we've recorded? Show "
                                  f"what it says, what it should say and the balance: {ctext}.",
                "abbreviated": f"invoice status vs derived (w/o > paid > partially_paid > open) mismatches -> {ctext}",
                "business_terminology": f"Sub-ledger status integrity exceptions (recorded vs recomputed settlement "
                                        f"status). Columns: {ctext}.",
                "compound": f"Total allocations and credit notes per invoice, derive the status with the stated "
                            f"precedence, compare with the recorded status and list differences: {ctext}.",
            },
            "orphan_allocations": {
                "formal": f"List allocations that reference a receipt or an invoice that does not exist, labelling the "
                          f"issue 'unknown_receipt_and_invoice', 'unknown_receipt' or 'unknown_invoice'. Return {ctext}.",
                "conversational": f"Do any cash allocations point to receipts or invoices we can't find? {ctext}.",
                "abbreviated": f"allocations w/ missing receipt and/or invoice -> {ctext}",
                "business_terminology": f"Referential-integrity exceptions in cash application. Columns: {ctext}.",
                "compound": f"Left-join allocations to receipts and invoices, keep rows missing either side and label "
                            f"which: {ctext}.",
            },
            "over_applied_invoices": {
                "formal": f"Find invoices whose total allocations plus credit notes exceed invoice_amount by at least "
                          f"0.005. Return {ctext} (excess = applied_and_credited - invoice_amount).",
                "conversational": f"Have we applied or credited more than the invoice was worth anywhere? {ctext}.",
                "abbreviated": f"invoices w/ alloc + CN > amount (>= 0.005) -> {ctext}",
                "business_terminology": f"Over-settled invoices (credit balances on individual invoices). Columns: {ctext}.",
                "compound": f"Stack allocations and credit notes, total per invoice, compare with the invoice amount and "
                            f"keep excesses: {ctext}.",
            },
            "over_allocated_receipts": {
                "formal": f"Find receipts whose allocations total more than the receipt amount (by at least 0.005). "
                          f"Return {ctext} (excess = allocated - amount).",
                "conversational": f"Did we apply more cash from any receipt than we actually received? {ctext}.",
                "abbreviated": f"receipts w/ sum alloc > amount -> {ctext}",
                "business_terminology": f"Over-allocated receipts (cash applied in excess of funds). Columns: {ctext}.",
                "compound": f"Total allocations per receipt, join to receipts and keep over-allocations: {ctext}.",
            },
        }[kind]
        f.add(template="ar_integrity_checks", task_type=f"integrity_{kind}", category="validation", difficulty="intermediate",
              tables=tables, texts=T, oracle=oracle, fixtures=VAL_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["AR-007"] if kind == "status_mismatch" else ["AR-001", "AR-005"],
              eval_tags=["financial_edge_case"], params={"kind": kind},
              context={"definitions": {"orphan allocation issue": (
                  "'unknown_receipt_and_invoice' when neither the allocation's receipt nor its invoice exists, "
                  "'unknown_receipt' when only the receipt is missing, 'unknown_invoice' when only the invoice "
                  "is missing")}} if kind == "orphan_allocations" else None)


def _t_days_to_pay(f: SpecFactory) -> None:
    inst = [("segment", "2024-01-01", "2024-12-31"), ("weighted_currency", "2024-07-01", "2024-12-31"),
            ("top_slow", "2024-01-01", "2024-12-31"), ("monthly", "2025-01-01", "2025-06-30"), ("segment", "2023-01-01", "2023-12-31")]
    for kind, lo, hi in inst:
        head = "WITH " + SETTLE_SQL.format(lo=lo, hi=hi) + "\n"
        phead = SETTLE_PD.format(lo=lo, hi=hi)
        compare = None
        if kind == "segment":
            sql = (head + "SELECT c.segment, COUNT(*) AS settled_invoices, AVG(s.days_to_pay) AS avg_days_to_pay,\n"
                   "       AVG(s.days_late) AS avg_days_late\nFROM s JOIN customers c ON c.customer_id = s.customer_id\n"
                   "GROUP BY c.segment")
            pd_ = (phead + "s = s.merge(customers[['customer_id', 'segment']], on='customer_id')\n"
                   "result = s.groupby('segment').agg(settled_invoices=('invoice_id', 'count'), avg_days_to_pay=('days_to_pay', 'mean'),\n"
                   "                                  avg_days_late=('days_late', 'mean')).reset_index()\n")
            cols = ["segment", "settled_invoices", "avg_days_to_pay", "avg_days_late"]
        elif kind == "weighted_currency":
            sql = (head + "SELECT currency_code, COUNT(*) AS settled_invoices,\n"
                   "       SUM(invoice_amount * days_late) / SUM(invoice_amount) AS weighted_avg_days_late\n"
                   "FROM s\nGROUP BY currency_code")
            pd_ = (phead + "s['w'] = s['invoice_amount'] * s['days_late']\n"
                   "g = s.groupby('currency_code').agg(settled_invoices=('invoice_id', 'count'), w=('w', 'sum'), amt=('invoice_amount', 'sum'))\n"
                   "g['weighted_avg_days_late'] = g['w'] / g['amt']\n"
                   "result = g.reset_index()[['currency_code', 'settled_invoices', 'weighted_avg_days_late']]\n")
            cols = ["currency_code", "settled_invoices", "weighted_avg_days_late"]
        elif kind == "top_slow":
            sql = (head + "SELECT customer_id, COUNT(*) AS settled_invoices, AVG(days_late) AS avg_days_late\n"
                   "FROM s\nGROUP BY customer_id\nHAVING COUNT(*) >= 3\nORDER BY avg_days_late DESC, customer_id ASC\nLIMIT 5")
            pd_ = (phead + "g = s.groupby('customer_id').agg(settled_invoices=('invoice_id', 'count'), avg_days_late=('days_late', 'mean')).reset_index()\n"
                   "g = g[g['settled_invoices'] >= 3]\n"
                   "result = g.sort_values(['avg_days_late', 'customer_id'], ascending=[False, True]).head(5)\n")
            cols = ["customer_id", "settled_invoices", "avg_days_late"]
            compare = {"order_matters": True}
        else:
            sql = (head + "SELECT substr(settled_on, 1, 7) AS settlement_month, COUNT(*) AS settled_invoices,\n"
                   "       AVG(days_to_pay) AS avg_days_to_pay\nFROM s\nGROUP BY substr(settled_on, 1, 7)")
            pd_ = (phead + "s['settlement_month'] = s['settled_on'].dt.strftime('%Y-%m')\n"
                   "result = s.groupby('settlement_month').agg(settled_invoices=('invoice_id', 'count'),\n"
                   "                                           avg_days_to_pay=('days_to_pay', 'mean')).reset_index()\n")
            cols = ["settlement_month", "settled_invoices", "avg_days_to_pay"]

        def oracle(t, kind=kind, lo=lo, hi=hi, cols=cols):
            invs = {i["invoice_id"]: i for i in t["invoices"]}
            segs = {c["customer_id"]: c["segment"] for c in t["customers"]}
            acc: dict[Any, list] = {}
            for iid, sd in _settlements(t).items():
                if not lo <= sd <= hi:
                    continue
                i = invs[iid]
                dtp, late = days_between(i["issue_date"], sd), days_between(i["due_date"], sd)
                k = {"segment": lambda: segs[i["customer_id"]], "weighted_currency": lambda: i["currency_code"],
                     "top_slow": lambda: i["customer_id"], "monthly": lambda: sd[:7]}[kind]()
                x = acc.setdefault(k, [0, 0, 0, 0.0, 0.0])
                x[0] += 1
                x[1] += dtp
                x[2] += late
                x[3] += i["invoice_amount"] * late
                x[4] += i["invoice_amount"]
            items = sorted(acc.items())
            if kind == "segment":
                return frame(cols, [[k, n, a / n, b / n] for k, (n, a, b, w, s) in items])
            if kind == "weighted_currency":
                return frame(cols, [[k, n, w / s] for k, (n, a, b, w, s) in items])
            if kind == "top_slow":
                rows = sorted(([k, n, b / n] for k, (n, a, b, w, s) in items if n >= 3), key=lambda r: (-r[2], r[0]))[:5]
                return frame(cols, rows)
            return frame(cols, [[k, n, a / n] for k, (n, a, b, w, s) in items])

        ctext = ", ".join(cols)
        settle = ("An invoice is settled on the first date its cumulative allocations plus credit notes (same-date events "
                  "together) reach invoice_amount - 0.005; written-off invoices are never settled")
        T = {
            "segment": (f"For invoices settled between {lo} and {hi}, report by customer segment the number settled, the "
                        f"average days to pay (settlement - issue_date) and the average days late (settlement - "
                        f"due_date; negative = early). {settle}. Return {ctext}."),
            "weighted_currency": (f"For invoices settled between {lo} and {hi}, compute by currency the number settled and "
                                  f"the invoice-amount-weighted average days late (sum(invoice_amount x days_late) / "
                                  f"sum(invoice_amount), days_late = settlement - due_date). {settle}. Return {ctext}."),
            "top_slow": (f"Among customers with at least 3 invoices settled between {lo} and {hi}, return the 5 with the "
                         f"highest average days late (settlement - due_date), highest first, ties by customer_id "
                         f"ascending. {settle}. Return {ctext}."),
            "monthly": (f"Trend the average days to pay (settlement - issue_date) by settlement month (YYYY-MM) for "
                        f"invoices settled between {lo} and {hi}, with the count settled. {settle}. Return {ctext}."),
        }[kind]
        texts = {
            "formal": T,
            "conversational": {"segment": f"How quickly did each customer segment pay invoices that got settled in "
                                          f"{lo[:4]} ({lo} to {hi})? Count, average days from invoice to settlement and "
                                          f"average days past the due date. Columns: {ctext}.",
                               "weighted_currency": f"Weighting by invoice size, how late were payments per currency for "
                                                    f"invoices settled {lo} to {hi}? Columns: {ctext}.",
                               "top_slow": f"Who were our five slowest payers for invoices settled {lo} to {hi} (at least "
                                           f"3 settled invoices)? Worst first, tie -> lower customer_id. Columns: {ctext}.",
                               "monthly": f"Month by month, how long did customers take to settle invoices ({lo} to "
                                          f"{hi})? Columns: {ctext}."}[kind],
            "abbreviated": {"segment": f"settled {lo}..{hi} by segment: n, avg(settle-issue), avg(settle-due) -> {ctext}",
                            "weighted_currency": f"settled {lo}..{hi} by ccy: n, sum(amt*late)/sum(amt) -> {ctext}",
                            "top_slow": f"top5 avg days late, settled {lo}..{hi}, n>=3, desc then customer_id -> {ctext}",
                            "monthly": f"avg days to pay by settle month {lo}..{hi} -> {ctext}"}[kind],
            "business_terminology": {"segment": f"Payment-behaviour analysis by segment (DTP and days beyond terms) for "
                                                f"settlements {lo} to {hi}. Columns: {ctext}.",
                                     "weighted_currency": f"Value-weighted days beyond terms by currency, settlements "
                                                          f"{lo} to {hi}. Columns: {ctext}.",
                                     "top_slow": f"Slow-payer league table (average days beyond terms), settlements "
                                                 f"{lo} to {hi}, minimum three invoices. Columns: {ctext}.",
                                     "monthly": f"Monthly days-to-pay trend, settlements {lo} to {hi}. Columns: {ctext}."}[kind],
            "compound": f"Union allocations and credit notes per invoice, accumulate by date, take the first date the "
                        f"cumulative amount reaches the invoice amount (skip written-off), keep settlements {lo}..{hi}, "
                        f"compute day differences and aggregate: {ctext}.",
        }
        f.add(template="days_to_pay", task_type=f"days_to_pay_{kind}", category="calculation", difficulty="advanced",
              tables=["invoices", "allocations", "credit_notes"] + (["customers"] if kind == "segment" else []),
              texts=texts, oracle=oracle, fixtures=AR_FX, sql=sql, pandas=pd_, compare=compare,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "days"},
              rule_ids=["AR-008"] + (["AR-011"] if kind == "weighted_currency" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind, "from": lo, "to": hi})


_DATE_OK = ("TRIM({c}) GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' AND COALESCE(date(TRIM({c})), '') = TRIM({c})")
_AMT_OK = ("TRIM({c}) GLOB '[0-9]*' AND TRIM({c}) NOT GLOB '*[^0-9.]*'\n"
           "         AND LENGTH(TRIM({c})) - LENGTH(REPLACE(TRIM({c}), '.', '')) <= 1\n"
           "         AND TRIM({c}) NOT GLOB '*.' AND TRIM({c}) NOT GLOB '*.[0-9][0-9][0-9]*'\n"
           "         AND CAST(TRIM({c}) AS REAL) <> 0")
REMIT_ISSUE_SQL = (
    "CASE\n"
    "    WHEN NULLIF(TRIM(r.payer_reference), '') IS NULL OR NULLIF(TRIM(r.value_date), '') IS NULL\n"
    "      OR NULLIF(TRIM(r.amount_text), '') IS NULL OR NULLIF(TRIM(r.currency_text), '') IS NULL THEN 'missing_field'\n"
    "    WHEN c.customer_id IS NULL THEN 'unknown_customer'\n"
    f"    WHEN NOT ({_DATE_OK.format(c='r.value_date')}) THEN 'invalid_date'\n"
    f"    WHEN NOT ({_AMT_OK.format(c='r.amount_text')}) THEN 'invalid_amount'\n"
    "    WHEN UPPER(TRIM(r.currency_text)) NOT IN ('GBP', 'EUR', 'USD') THEN 'invalid_currency'\n"
    "    WHEN UPPER(TRIM(r.currency_text)) <> c.billing_currency THEN 'currency_mismatch'\n"
    "    WHEN NULLIF(TRIM(r.invoice_ref), '') IS NOT NULL\n"
    "      AND (i.invoice_id IS NULL OR i.customer_id <> c.customer_id) THEN 'unknown_invoice'\n"
    "    ELSE 'ok' END")
REMIT_FROM_SQL = ("FROM remittance_import r\nLEFT JOIN customers c ON c.customer_id = UPPER(TRIM(r.payer_reference))\n"
                  "LEFT JOIN invoices i ON i.invoice_id = UPPER(TRIM(r.invoice_ref))")
REMIT_PD = (
    "r = remittance_import\n"
    "pay = r['payer_reference'].str.strip().str.upper()\n"
    "vd = r['value_date'].str.strip()\n"
    "am = r['amount_text'].str.strip()\n"
    "cc = r['currency_text'].str.strip().str.upper()\n"
    "ref = r['invoice_ref'].str.strip().str.upper()\n"
    "def blank(s):\n"
    "    return (s.isna() | (s == '')).astype(bool)\n"
    "missing = blank(pay) | blank(vd) | blank(am) | blank(cc)\n"
    "bill = pay.map(customers.set_index('customer_id')['billing_currency'])\n"
    "date_ok = vd.str.fullmatch(r'\\d{4}-\\d{2}-\\d{2}').fillna(False).astype(bool) & pd.to_datetime(vd, format='%Y-%m-%d', errors='coerce').notna()\n"
    "amt_ok = am.str.fullmatch(r'\\d+(\\.\\d{1,2})?').fillna(False).astype(bool) & (pd.to_numeric(am, errors='coerce').fillna(0) != 0)\n"
    "owner = ref.map(invoices.set_index('invoice_id')['customer_id'])\n"
    "bad_ref = ~blank(ref) & (owner.isna() | (owner != pay)).astype(bool)\n"
    "issue = pd.Series(np.select([missing, bill.isna(), ~date_ok, ~amt_ok, ~cc.isin(['GBP', 'EUR', 'USD']), (cc != bill).astype(bool), bad_ref],\n"
    "                            ['missing_field', 'unknown_customer', 'invalid_date', 'invalid_amount', 'invalid_currency',\n"
    "                             'currency_mismatch', 'unknown_invoice'], default='ok'), index=r.index)\n")


def _t_remit_validation(f: SpecFactory) -> None:
    for kind in ("list", "count_by_reason", "summary_by_currency"):
        if kind == "list":
            sql = f"SELECT import_line_id, issue FROM (\n  SELECT r.import_line_id, {REMIT_ISSUE_SQL} AS issue\n  {REMIT_FROM_SQL}\n) x\nWHERE issue <> 'ok'"
            pd_ = REMIT_PD + "result = pd.DataFrame({'import_line_id': r['import_line_id'], 'issue': issue})[issue != 'ok']\n"
            cols = ["import_line_id", "issue"]
        elif kind == "count_by_reason":
            sql = f"SELECT issue, COUNT(*) AS row_count FROM (\n  SELECT {REMIT_ISSUE_SQL} AS issue\n  {REMIT_FROM_SQL}\n) x\nGROUP BY issue"
            pd_ = REMIT_PD + "result = issue.value_counts().rename_axis('issue').reset_index(name='row_count')\n"
            cols = ["issue", "row_count"]
        else:
            sql = (f"SELECT currency_code, COUNT(*) AS lines, SUM(CASE WHEN issue = 'ok' THEN 1 ELSE 0 END) AS accepted_lines,\n"
                   "       SUM(CASE WHEN issue = 'ok' THEN 0 ELSE 1 END) AS rejected_lines\nFROM (\n"
                   f"  SELECT UPPER(TRIM(r.currency_text)) AS currency_code, {REMIT_ISSUE_SQL} AS issue\n  {REMIT_FROM_SQL}\n) x\n"
                   "WHERE currency_code IN ('GBP', 'EUR', 'USD')\nGROUP BY currency_code")
            pd_ = (REMIT_PD + "x = pd.DataFrame({'currency_code': cc, 'ok': (issue == 'ok').astype(int)})\n"
                   "x = x[x['currency_code'].isin(['GBP', 'EUR', 'USD'])]\n"
                   "g = x.groupby('currency_code').agg(lines=('ok', 'size'), accepted_lines=('ok', 'sum')).reset_index()\n"
                   "g['rejected_lines'] = g['lines'] - g['accepted_lines']\nresult = g\n")
            cols = ["currency_code", "lines", "accepted_lines", "rejected_lines"]

        def oracle(t, kind=kind, cols=cols):
            cust, owner = _remit_ctx(t)
            rows = [(r, _remit_issue(r, cust, owner)) for r in t["remittance_import"]]
            if kind == "list":
                return frame(cols, [[r["import_line_id"], iss] for r, iss in rows if iss != "ok"])
            acc: dict[str, list] = {}
            for r, iss in rows:
                if kind == "count_by_reason":
                    acc.setdefault(iss, [0])[0] += 1
                else:
                    ccy = clean_code(r["currency_text"])
                    if ccy in CURRENCIES:
                        x = acc.setdefault(ccy, [0, 0, 0])
                        x[0] += 1
                        x[1 if iss == "ok" else 2] += 1
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        ctext = ", ".join(cols)
        checks = ("checks in order: missing_field (payer_reference, value_date, amount_text or currency_text null/blank "
                  "after trimming), unknown_customer (UPPER(TRIM(payer_reference)) not a customer), invalid_date (not a "
                  "real YYYY-MM-DD), invalid_amount (not digits with optional '.' and 1-2 decimals, or zero), "
                  "invalid_currency (not GBP/EUR/USD after trim+upper), currency_mismatch (not the customer's billing "
                  "currency), unknown_invoice (non-blank invoice_ref that, trimmed and upper-cased, is not one of that "
                  "customer's invoices); otherwise 'ok'")
        what = {"list": "list every rejected line with its first failing check",
                "count_by_reason": "count lines per outcome (including 'ok')",
                "summary_by_currency": "for lines whose cleaned currency is GBP, EUR or USD, count lines, accepted and "
                                       "rejected per currency"}[kind]
        texts = {
            "formal": f"Validate remittance_import against the customer and invoice masters and {what}. Apply the "
                      f"{checks}. Return {ctext}.",
            "conversational": {"list": f"Which remittance lines can't be loaded and why (first problem only)? Check for "
                                       f"blanks, unknown payers, bad dates, bad or zero amounts, unknown or wrong currencies "
                                       f"and invoice references that aren't that customer's. Columns: {ctext}.",
                               "count_by_reason": f"How clean is the remittance file? Count lines by first problem found "
                                                  f"(or ok), checking blanks, payer, date, amount, currency, currency vs "
                                                  f"customer, then invoice ref. Columns: {ctext}.",
                               "summary_by_currency": f"Per currency (after tidying the code), how many remittance lines "
                                                      f"pass all checks and how many get rejected? Columns: {ctext}."}[kind],
            "abbreviated": f"remittance_import validation (missing > cust > date > amount(>0) > ccy > ccy=billing > "
                           f"invoice of cust) -> {ctext}",
            "business_terminology": f"Remittance-advice pre-load validation ({what}) under the AR import rules. "
                                    f"Columns: {ctext}.",
            "compound": f"Trim and upper-case codes, look up the payer and invoice, run the checks in order and "
                        f"{what}: {ctext}.",
        }
        f.add(template="remittance_import_validation", task_type=f"remittance_validation_{kind}", category="validation",
              difficulty="advanced", tables=["remittance_import", "customers", "invoices"], texts=texts, oracle=oracle,
              fixtures=VAL_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["AR-010", "AR-012"], eval_tags=["financial_edge_case"], params={"kind": kind},
              context={"definitions": {"remittance validation outcome": "the first failing of the " + checks}})


def _t_remit_cleaning(f: SpecFactory) -> None:
    for kind in ("payer_refs", "currency_codes", "invoice_match"):
        if kind == "payer_refs":
            sql = ("SELECT r.import_line_id, r.payer_reference, c.customer_id\nFROM remittance_import r\n"
                   "JOIN customers c ON c.customer_id = UPPER(TRIM(r.payer_reference))\nWHERE r.payer_reference <> c.customer_id")
            pd_ = ("clean = remittance_import['payer_reference'].str.strip().str.upper()\n"
                   "m = remittance_import.assign(customer_id=clean)\n"
                   "m = m[m['customer_id'].isin(customers['customer_id']) & (m['payer_reference'] != m['customer_id'])]\n"
                   "result = m[['import_line_id', 'payer_reference', 'customer_id']]\n")
            cols = ["import_line_id", "payer_reference", "customer_id"]
        elif kind == "currency_codes":
            sql = ("SELECT UPPER(TRIM(currency_text)) AS currency_code, COUNT(*) AS row_count,\n"
                   "       SUM(CASE WHEN currency_text <> UPPER(TRIM(currency_text)) THEN 1 ELSE 0 END) AS rows_changed\n"
                   "FROM remittance_import\nWHERE NULLIF(TRIM(currency_text), '') IS NOT NULL\nGROUP BY UPPER(TRIM(currency_text))")
            pd_ = ("raw = remittance_import['currency_text']\nclean = raw.str.strip().str.upper()\n"
                   "x = pd.DataFrame({'currency_code': clean, 'changed': (raw != clean).astype(int)})\n"
                   "x = x[x['currency_code'].notna() & (x['currency_code'] != '')]\n"
                   "result = x.groupby('currency_code').agg(row_count=('changed', 'size'), rows_changed=('changed', 'sum')).reset_index()\n")
            cols = ["currency_code", "row_count", "rows_changed"]
        else:
            sql = ("SELECT match_status, COUNT(*) AS row_count FROM (\n  SELECT CASE\n"
                   "    WHEN NULLIF(TRIM(r.invoice_ref), '') IS NULL THEN 'no_reference'\n"
                   "    WHEN EXISTS (SELECT 1 FROM invoices i WHERE i.invoice_id = r.invoice_ref) THEN 'matched_raw'\n"
                   "    WHEN EXISTS (SELECT 1 FROM invoices i WHERE i.invoice_id = UPPER(TRIM(r.invoice_ref))) THEN 'matched_after_cleaning'\n"
                   "    ELSE 'unmatched' END AS match_status\n  FROM remittance_import r\n) x\nGROUP BY match_status")
            pd_ = ("raw = remittance_import['invoice_ref']\nclean = raw.str.strip().str.upper()\n"
                   "ids = invoices['invoice_id']\n"
                   "status = np.select([(clean.isna() | (clean == '')).astype(bool), raw.isin(ids), clean.isin(ids)],\n"
                   "                   ['no_reference', 'matched_raw', 'matched_after_cleaning'], default='unmatched')\n"
                   "result = pd.Series(status).value_counts().rename_axis('match_status').reset_index(name='row_count')\n")
            cols = ["match_status", "row_count"]

        def oracle(t, kind=kind, cols=cols):
            cids = {c["customer_id"] for c in t["customers"]}
            iids = {i["invoice_id"] for i in t["invoices"]}
            rows = t["remittance_import"]
            if kind == "payer_refs":
                return frame(cols, [[r["import_line_id"], r["payer_reference"], clean_code(r["payer_reference"])] for r in rows
                                    if r["payer_reference"] is not None and clean_code(r["payer_reference"]) in cids
                                    and r["payer_reference"] != clean_code(r["payer_reference"])])
            acc: dict[str, list] = {}
            for r in rows:
                if kind == "currency_codes":
                    if _blank(r["currency_text"]):
                        continue
                    x = acc.setdefault(clean_code(r["currency_text"]), [0, 0])
                    x[0] += 1
                    x[1] += int(r["currency_text"] != clean_code(r["currency_text"]))
                else:
                    ref = r["invoice_ref"]
                    st = ("no_reference" if _blank(ref) else "matched_raw" if ref in iids else
                          "matched_after_cleaning" if clean_code(ref) in iids else "unmatched")
                    acc.setdefault(st, [0])[0] += 1
            return frame(cols, [[k, *v] for k, v in sorted(acc.items())])

        ctext = ", ".join(cols)
        T = {
            "payer_refs": {
                "formal": f"Standardise remittance payer references by trimming whitespace and upper-casing (never "
                          f"lower-case). List the lines whose raw payer_reference differs from the cleaned value but whose "
                          f"cleaned value matches a customer_id. Return {ctext}.",
                "conversational": f"Which remittance lines only match a customer once we strip spaces and upper-case the "
                                  f"payer reference? Show the raw text and the customer it maps to: {ctext}.",
                "abbreviated": f"payer_reference != UPPER(TRIM(.)) and cleaned in customers -> {ctext}",
                "business_terminology": f"Payer-reference standardisation exceptions recoverable by trim/upper. "
                                        f"Columns: {ctext}.",
                "compound": f"Trim and upper-case payer_reference, join to customers on the cleaned code and keep lines "
                            f"where cleaning changed the text: {ctext}.",
            },
            "currency_codes": {
                "formal": f"Standardise remittance currency_text (trim, upper-case; blank or NULL ignored) and count lines "
                          f"per cleaned code, with how many lines were changed by cleaning. Invalid codes stay as their "
                          f"own groups. Return {ctext}.",
                "conversational": f"After tidying the currency codes in the remittance file, what codes do we have, how "
                                  f"many lines each, and how many needed fixing? {ctext}.",
                "abbreviated": f"UPPER(TRIM(currency_text)) counts + rows changed, skip blank -> {ctext}",
                "business_terminology": f"Currency-code standardisation profile of the remittance import. Columns: {ctext}.",
                "compound": f"Drop blank currency_text, clean the rest with trim/upper, group by the cleaned code and "
                            f"count lines and changed lines: {ctext}.",
            },
            "invoice_match": {
                "formal": f"Classify remittance lines by invoice reference matching: 'no_reference' (NULL or blank after "
                          f"trimming), 'matched_raw' (raw invoice_ref equals an invoice_id), 'matched_after_cleaning' "
                          f"(only the trimmed, upper-cased value matches), else 'unmatched'. Return {ctext}.",
                "conversational": f"How many remittance lines point at a real invoice as-is, how many only after cleaning "
                                  f"up spaces/case, how many don't match and how many have no reference? {ctext}.",
                "abbreviated": f"invoice_ref match: none / raw / after UPPER(TRIM) / unmatched -> {ctext}",
                "business_terminology": f"Invoice-reference match-rate analysis (exact vs standardised). Columns: {ctext}.",
                "compound": f"Test each invoice_ref for blankness, exact match, then match after trim/upper, label and "
                            f"count: {ctext}.",
            },
        }[kind]
        f.add(template="remittance_code_cleaning", task_type=f"code_cleaning_{kind}", category="cleaning",
              difficulty="basic" if kind != "invoice_match" else "intermediate",
              tables=["remittance_import"] + (["customers"] if kind == "payer_refs" else ["invoices"] if kind == "invoice_match" else []),
              texts=T, oracle=oracle, fixtures=VAL_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": None},
              rule_ids=["AR-012"], eval_tags=["financial_edge_case"], params={"kind": kind},
              context={"definitions": {"invoice reference match status": (
                  "'no_reference' (invoice_ref NULL or blank after trimming), 'matched_raw' (the raw invoice_ref "
                  "equals an invoice_id), 'matched_after_cleaning' (only the trimmed, upper-cased value matches), "
                  "else 'unmatched'")}} if kind == "invoice_match" else None)


def _t_remit_load(f: SpecFactory) -> None:
    for kind in ("typed_rows", "totals_by_currency_month", "matched_to_invoice"):
        base_sql = f"FROM (\n  SELECT r.*, c.customer_id AS cust_id, {REMIT_ISSUE_SQL} AS issue\n  {REMIT_FROM_SQL}\n) x\nWHERE issue = 'ok'"
        if kind == "typed_rows":
            sql = ("SELECT import_line_id, UPPER(TRIM(payer_reference)) AS customer_id, TRIM(value_date) AS value_date,\n"
                   "       CAST(TRIM(amount_text) AS REAL) AS amount, UPPER(TRIM(currency_text)) AS currency_code,\n"
                   "       NULLIF(UPPER(TRIM(invoice_ref)), '') AS invoice_id\n" + base_sql)
            pd_ = (REMIT_PD + "ok = issue == 'ok'\n"
                   "result = pd.DataFrame({'import_line_id': r['import_line_id'], 'customer_id': pay,\n"
                   "                       'value_date': pd.to_datetime(vd, format='%Y-%m-%d', errors='coerce'),\n"
                   "                       'amount': pd.to_numeric(am, errors='coerce'), 'currency_code': cc,\n"
                   "                       'invoice_id': ref.where(~blank(ref))})[ok]\n")
            cols = ["import_line_id", "customer_id", "value_date", "amount", "currency_code", "invoice_id"]
        elif kind == "totals_by_currency_month":
            sql = ("SELECT UPPER(TRIM(currency_text)) AS currency_code, substr(TRIM(value_date), 1, 7) AS value_month,\n"
                   "       COUNT(*) AS lines, SUM(CAST(TRIM(amount_text) AS REAL)) AS remitted_amount\n" + base_sql +
                   "\nGROUP BY UPPER(TRIM(currency_text)), substr(TRIM(value_date), 1, 7)")
            pd_ = (REMIT_PD + "x = pd.DataFrame({'currency_code': cc, 'value_month': vd.str[:7], 'amount': pd.to_numeric(am, errors='coerce')})[issue == 'ok']\n"
                   "result = x.groupby(['currency_code', 'value_month']).agg(lines=('amount', 'size'), remitted_amount=('amount', 'sum')).reset_index()\n")
            cols = ["currency_code", "value_month", "lines", "remitted_amount"]
        else:
            sql = ("SELECT x.import_line_id, i.invoice_id, i.currency_code, i.invoice_amount, CAST(TRIM(x.amount_text) AS REAL) AS remitted_amount,\n"
                   "       i.invoice_amount - CAST(TRIM(x.amount_text) AS REAL) AS difference\n"
                   f"FROM (\n  SELECT r.*, {REMIT_ISSUE_SQL} AS issue\n  {REMIT_FROM_SQL}\n) x\n"
                   "JOIN invoices i ON i.invoice_id = UPPER(TRIM(x.invoice_ref))\nWHERE x.issue = 'ok'")
            pd_ = (REMIT_PD + "x = pd.DataFrame({'import_line_id': r['import_line_id'], 'invoice_id': ref,\n"
                   "                  'remitted_amount': pd.to_numeric(am, errors='coerce')})[(issue == 'ok') & ~blank(ref)]\n"
                   "m = x.merge(invoices[['invoice_id', 'currency_code', 'invoice_amount']], on='invoice_id')\n"
                   "m['difference'] = m['invoice_amount'] - m['remitted_amount']\n"
                   "result = m[['import_line_id', 'invoice_id', 'currency_code', 'invoice_amount', 'remitted_amount', 'difference']]\n")
            cols = ["import_line_id", "invoice_id", "currency_code", "invoice_amount", "remitted_amount", "difference"]

        def oracle(t, kind=kind, cols=cols):
            cust, owner = _remit_ctx(t)
            invs = {i["invoice_id"]: i for i in t["invoices"]}
            ok = [r for r in t["remittance_import"] if _remit_issue(r, cust, owner) == "ok"]
            if kind == "typed_rows":
                return frame(cols, [[r["import_line_id"], clean_code(r["payer_reference"]), r["value_date"].strip(),
                                     float(r["amount_text"].strip()), clean_code(r["currency_text"]),
                                     None if _blank(r["invoice_ref"]) else clean_code(r["invoice_ref"])] for r in ok])
            if kind == "totals_by_currency_month":
                acc: dict[tuple, list] = {}
                for r in ok:
                    x = acc.setdefault((clean_code(r["currency_text"]), r["value_date"].strip()[:7]), [0, 0.0])
                    x[0] += 1
                    x[1] += float(r["amount_text"].strip())
                return frame(cols, [[*k, *v] for k, v in sorted(acc.items())])
            rows = []
            for r in ok:
                if _blank(r["invoice_ref"]):
                    continue
                i = invs[clean_code(r["invoice_ref"])]
                amt = float(r["amount_text"].strip())
                rows.append([r["import_line_id"], i["invoice_id"], i["currency_code"], i["invoice_amount"], amt,
                             i["invoice_amount"] - amt])
            return frame(cols, rows)

        ctext = ", ".join(cols)
        valid = ("a line is loadable when it passes all AR-010 checks (no blank mandatory field, known payer after "
                 "trim+upper, real YYYY-MM-DD date, non-zero amount with up to 2 decimals, GBP/EUR/USD equal to the "
                 "customer's billing currency, invoice_ref blank or one of that customer's invoices)")
        T = {
            "typed_rows": {
                "formal": f"Load remittance_import into typed rows: {valid}. Return {ctext} with customer_id and "
                          f"currency_code trimmed and upper-cased, value_date as a date, amount as a number and invoice_id "
                          f"cleaned (NULL when blank).",
                "conversational": f"Give me the remittance lines that pass validation as proper typed data: {ctext} "
                                  f"(cleaned codes, real date, numeric amount, NULL invoice when none given).",
                "abbreviated": f"typed load of valid remittance lines (AR-010) -> {ctext}",
                "business_terminology": f"Staging-to-typed promotion of accepted remittance advices. Columns: {ctext}.",
                "compound": f"Validate each line in rule order, discard failures, clean codes, cast date and amount, "
                            f"null out blank invoice refs: {ctext}.",
            },
            "totals_by_currency_month": {
                "formal": f"Total the loadable remittance lines by cleaned currency and value month (YYYY-MM): {valid}. "
                          f"Return {ctext}.",
                "conversational": f"How much did customers tell us they paid per currency and month, counting only "
                                  f"remittance lines that pass validation? Columns: {ctext}.",
                "abbreviated": f"valid remittance lines, sum amount by ccy + YYYY-MM -> {ctext}",
                "business_terminology": f"Remitted value by currency and month from accepted advices (never mixing "
                                        f"currencies). Columns: {ctext}.",
                "compound": f"Validate, type and clean the lines, derive the month from value_date and aggregate per "
                            f"currency and month: {ctext}.",
            },
            "matched_to_invoice": {
                "formal": f"For loadable remittance lines that reference an invoice ({valid}), join to the invoice and "
                          f"compare the remitted amount with invoice_amount (difference = invoice_amount - remitted). "
                          f"Return {ctext}.",
                "conversational": f"For remittance lines that name an invoice and pass validation, how does the amount "
                                  f"they say they paid compare with the invoice total? Columns: {ctext}.",
                "abbreviated": f"valid remittance w/ invoice ref: invoice_amount vs remitted, diff -> {ctext}",
                "business_terminology": f"Remittance-to-invoice value check (short/over payments indicated by the "
                                        f"advice). Columns: {ctext}.",
                "compound": f"Validate lines, keep those with an invoice reference, clean it, join invoices and compute "
                            f"the difference: {ctext}.",
            },
        }[kind]
        f.add(template="remittance_typed_load", task_type="text_to_typed_loading", category="loading",
              difficulty="advanced", tables=["remittance_import", "customers", "invoices"], texts=T, oracle=oracle,
              fixtures=VAL_FX, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "document currency"},
              rule_ids=["AR-010", "AR-011", "AR-012"], eval_tags=["financial_edge_case"], params={"kind": kind})


def _t_duplicates(f: SpecFactory) -> None:
    for kind in ("groups", "excess_by_currency", "groups_2024"):
        w = " WHERE receipt_date BETWEEN '2024-01-01' AND '2024-12-31'" if kind == "groups_2024" else ""
        pw = ("r = r[(r['receipt_date'] >= '2024-01-01') & (r['receipt_date'] <= '2024-12-31')]\n" if kind == "groups_2024" else "")
        base = ("WITH d AS (\n  SELECT customer_id, receipt_date, amount, bank_reference, MIN(currency_code) AS currency_code,\n"
                f"         COUNT(*) AS receipt_count\n  FROM receipts{w}\n"
                "  GROUP BY customer_id, receipt_date, amount, bank_reference\n  HAVING COUNT(*) > 1\n)\n")
        pbase = ("r = receipts\n" + pw +
                 "d = r.groupby(['customer_id', 'receipt_date', 'amount', 'bank_reference']).agg(\n"
                 "    currency_code=('currency_code', 'min'), receipt_count=('receipt_id', 'count')).reset_index()\n"
                 "d = d[d['receipt_count'] > 1]\n")
        if kind == "excess_by_currency":
            sql = base + "SELECT currency_code, COUNT(*) AS duplicate_groups, SUM(amount * (receipt_count - 1)) AS excess_amount\nFROM d\nGROUP BY currency_code"
            pd_ = pbase + ("d = d.assign(excess=d['amount'] * (d['receipt_count'] - 1))\n"
                           "result = d.groupby('currency_code').agg(duplicate_groups=('excess', 'size'), excess_amount=('excess', 'sum')).reset_index()\n")
            cols = ["currency_code", "duplicate_groups", "excess_amount"]
        else:
            sql = base + "SELECT customer_id, receipt_date, amount, bank_reference, receipt_count FROM d"
            pd_ = pbase + "result = d[['customer_id', 'receipt_date', 'amount', 'bank_reference', 'receipt_count']]\n"
            cols = ["customer_id", "receipt_date", "amount", "bank_reference", "receipt_count"]

        def oracle(t, kind=kind, cols=cols):
            g: dict[tuple, list] = defaultdict(list)
            for r in t["receipts"]:
                if kind == "groups_2024" and not "2024-01-01" <= r["receipt_date"] <= "2024-12-31":
                    continue
                g[(r["customer_id"], r["receipt_date"], r["amount"], r["bank_reference"])].append(r["currency_code"])
            dups = {k: v for k, v in sorted(g.items()) if len(v) > 1}
            if kind == "excess_by_currency":
                acc: dict[str, list] = {}
                for k, v in dups.items():
                    x = acc.setdefault(min(v), [0, 0.0])
                    x[0] += 1
                    x[1] += k[2] * (len(v) - 1)
                return frame(cols, [[c, *v] for c, v in sorted(acc.items())])
            return frame(cols, [[*k, len(v)] for k, v in dups.items()])

        ctext = ", ".join(cols)
        scope = " dated in 2024" if kind == "groups_2024" else ""
        texts = {
            "formal": f"Detect suspected duplicate receipts{scope}: receipts sharing customer_id, receipt_date, amount "
                      f"and bank_reference (same amount with a different bank reference is not a duplicate). " +
                      ("Summarise by currency: number of duplicate groups and excess amount (amount x (count - 1)). "
                       if kind == "excess_by_currency" else "") + f"Return {ctext}.",
            "conversational": f"Have any customer payments{scope} been recorded twice? Same customer, date, amount and "
                              f"bank reference. " + ("Per currency, how many and how much extra? " if kind == "excess_by_currency" else "") +
                              f"Columns: {ctext}.",
            "abbreviated": f"dup receipts{scope} key (customer_id, receipt_date, amount, bank_reference) -> {ctext}",
            "business_terminology": f"Duplicate cash-posting control{scope} on the documented key (payer, value date, "
                                    f"amount, bank statement reference). Columns: {ctext}.",
            "compound": f"Group receipts{scope} by customer, date, amount and bank reference, keep groups with more than "
                        f"one receipt" + (", then total groups and excess per currency" if kind == "excess_by_currency" else "") +
                        f": {ctext}.",
        }
        f.add(template="duplicate_receipt_detection", task_type="duplicate_detection", category="validation",
              difficulty="intermediate", tables=["receipts"], texts=texts, oracle=oracle, fixtures=VAL_FX, sql=sql,
              pandas=pd_, contract={"output_grain": cols[:1] if kind == "excess_by_currency" else cols[:4],
                                    "measures": cols[1:] if kind == "excess_by_currency" else cols[4:], "units": None},
              rule_ids=["AR-009"] + (["AR-011"] if kind == "excess_by_currency" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind})


def _t_allocation_join(f: SpecFactory) -> None:
    inst = [("detail", "2024-02-26", "2024-03-04"), ("segment_method", "2024-10-01", "2024-12-31"),
            ("collector", "2025-01-01", "2025-03-31"), ("cross_party", None, None)]
    for kind, lo, hi in inst:
        joins = ("FROM allocations a\nJOIN receipts r ON r.receipt_id = a.receipt_id\n"
                 "JOIN invoices i ON i.invoice_id = a.invoice_id\nJOIN customers c ON c.customer_id = i.customer_id\n")
        win = f"WHERE a.allocation_date BETWEEN '{lo}' AND '{hi}'\n" if lo else ""
        pj = ("m = allocations.merge(receipts[['receipt_id', 'receipt_date', 'payment_method', 'customer_id', 'currency_code']]\n"
              "                      .rename(columns={'customer_id': 'receipt_customer', 'currency_code': 'receipt_currency'}), on='receipt_id')\n"
              "m = m.merge(invoices[['invoice_id', 'customer_id', 'currency_code', 'due_date']], on='invoice_id')\n"
              "m = m.merge(customers[['customer_id', 'customer_name', 'segment', 'collector']], on='customer_id')\n" +
              (f"m = m[(m['allocation_date'] >= '{lo}') & (m['allocation_date'] <= '{hi}')].copy()\n" if lo else ""))
        if kind == "detail":
            sql = ("SELECT a.allocation_id, r.receipt_date, r.payment_method, a.invoice_id, c.customer_name, i.currency_code,\n"
                   "       a.allocated_amount, CAST(julianday(a.allocation_date) - julianday(i.due_date) AS INTEGER) AS days_after_due\n"
                   + joins + win.strip())
            pd_ = (pj + "m['days_after_due'] = (m['allocation_date'] - m['due_date']).dt.days\n"
                   "result = m[['allocation_id', 'receipt_date', 'payment_method', 'invoice_id', 'customer_name', 'currency_code',\n"
                   "            'allocated_amount', 'days_after_due']]\n")
            cols = ["allocation_id", "receipt_date", "payment_method", "invoice_id", "customer_name", "currency_code",
                    "allocated_amount", "days_after_due"]
            cat, fx = "joining", AR_FX
        elif kind == "segment_method":
            sql = ("SELECT c.segment, r.payment_method, i.currency_code, COUNT(*) AS allocations, SUM(a.allocated_amount) AS allocated_amount\n"
                   + joins + win + "GROUP BY c.segment, r.payment_method, i.currency_code")
            pd_ = (pj + "result = m.groupby(['segment', 'payment_method', 'currency_code']).agg(allocations=('allocation_id', 'count'),\n"
                   "                                                                   allocated_amount=('allocated_amount', 'sum')).reset_index()\n")
            cols = ["segment", "payment_method", "currency_code", "allocations", "allocated_amount"]
            cat, fx = "joining", AR_FX
        elif kind == "collector":
            sql = ("SELECT c.collector, i.currency_code, COUNT(*) AS allocations, SUM(a.allocated_amount) AS allocated_amount,\n"
                   "       AVG(julianday(a.allocation_date) - julianday(i.due_date)) AS avg_days_after_due\n"
                   + joins + win + "GROUP BY c.collector, i.currency_code")
            pd_ = (pj + "m['dad'] = (m['allocation_date'] - m['due_date']).dt.days\n"
                   "result = m.groupby(['collector', 'currency_code']).agg(allocations=('allocation_id', 'count'),\n"
                   "    allocated_amount=('allocated_amount', 'sum'), avg_days_after_due=('dad', 'mean')).reset_index()\n")
            cols = ["collector", "currency_code", "allocations", "allocated_amount", "avg_days_after_due"]
            cat, fx = "joining", AR_FX
        else:
            sql = ("SELECT a.allocation_id, r.customer_id AS receipt_customer, i.customer_id AS invoice_customer,\n"
                   "       r.currency_code AS receipt_currency, i.currency_code AS invoice_currency, a.allocated_amount\n"
                   "FROM allocations a\nJOIN receipts r ON r.receipt_id = a.receipt_id\nJOIN invoices i ON i.invoice_id = a.invoice_id\n"
                   "WHERE r.customer_id <> i.customer_id OR r.currency_code <> i.currency_code")
            pd_ = ("m = allocations.merge(receipts[['receipt_id', 'customer_id', 'currency_code']], on='receipt_id')\n"
                   "m = m.merge(invoices[['invoice_id', 'customer_id', 'currency_code']], on='invoice_id', suffixes=('_r', '_i'))\n"
                   "m = m[(m['customer_id_r'] != m['customer_id_i']) | (m['currency_code_r'] != m['currency_code_i'])]\n"
                   "result = m[['allocation_id', 'customer_id_r', 'customer_id_i', 'currency_code_r', 'currency_code_i', 'allocated_amount']]\n")
            cols = ["allocation_id", "receipt_customer", "invoice_customer", "receipt_currency", "invoice_currency",
                    "allocated_amount"]
            cat, fx = "validation", VAL_FX

        def oracle(t, kind=kind, lo=lo, hi=hi, cols=cols):
            rc = {r["receipt_id"]: r for r in t["receipts"]}
            inv = {i["invoice_id"]: i for i in t["invoices"]}
            cu = {c["customer_id"]: c for c in t["customers"]}
            rows, acc = [], {}
            for a in t["allocations"]:
                r, i = rc.get(a["receipt_id"]), inv.get(a["invoice_id"])
                if r is None or i is None or i["customer_id"] not in cu:
                    continue
                if lo and not lo <= a["allocation_date"] <= hi:
                    continue
                c = cu[i["customer_id"]]
                dad = days_between(i["due_date"], a["allocation_date"])
                if kind == "detail":
                    rows.append([a["allocation_id"], r["receipt_date"], r["payment_method"], a["invoice_id"], c["customer_name"],
                                 i["currency_code"], a["allocated_amount"], dad])
                elif kind == "segment_method":
                    x = acc.setdefault((c["segment"], r["payment_method"], i["currency_code"]), [0, 0.0])
                    x[0] += 1
                    x[1] += a["allocated_amount"]
                elif kind == "collector":
                    x = acc.setdefault((c["collector"], i["currency_code"]), [0, 0.0, 0])
                    x[0] += 1
                    x[1] += a["allocated_amount"]
                    x[2] += dad
                elif r["customer_id"] != i["customer_id"] or r["currency_code"] != i["currency_code"]:
                    rows.append([a["allocation_id"], r["customer_id"], i["customer_id"], r["currency_code"], i["currency_code"],
                                 a["allocated_amount"]])
            if kind == "segment_method":
                rows = [[*k, *v] for k, v in sorted(acc.items())]
            elif kind == "collector":
                rows = [[*k, n, s, d / n] for k, (n, s, d) in sorted(acc.items())]
            return frame(cols, rows)

        ctext = ", ".join(cols)
        T = {
            "detail": {
                "formal": f"List cash allocations dated {lo} to {hi} (inclusive; the window spans the 2024 leap day and "
                          f"month-end) with the receipt's date and payment method, the invoice, the invoiced customer's "
                          f"name and currency, the amount applied and days_after_due = allocation_date - due_date. "
                          f"Return {ctext}.",
                "conversational": f"Show me every payment application between {lo} and {hi}: which receipt (date, "
                                  f"method), which invoice and customer, how much, and how many days after the due date "
                                  f"it landed. Columns: {ctext}.",
                "abbreviated": f"alloc {lo}..{hi} join receipts, invoices, customers -> {ctext}",
                "business_terminology": f"Cash-application detail ledger, {lo} to {hi}, with remittance method and "
                                        f"timeliness versus terms. Columns: {ctext}.",
                "compound": f"Join allocations to receipts, invoices and customers, keep allocation dates {lo}..{hi}, "
                            f"compute days after due: {ctext}.",
            },
            "segment_method": {
                "formal": f"Summarise cash applied between {lo} and {hi} (allocation_date) by customer segment, payment "
                          f"method and invoice currency: number of allocations and amount applied. Return {ctext}.",
                "conversational": f"For Q4 2024 cash applications, break down count and value by segment, how they paid "
                                  f"and currency. Columns: {ctext}.",
                "abbreviated": f"alloc {lo}..{hi} by segment x method x ccy: n, sum -> {ctext}",
                "business_terminology": f"Collections mix ({lo} to {hi}) by segment and payment channel, per currency. "
                                        f"Columns: {ctext}.",
                "compound": f"Join allocations to receipts (method), invoices (currency) and customers (segment), filter "
                            f"{lo}..{hi}, and aggregate: {ctext}.",
            },
            "collector": {
                "formal": f"For allocations dated {lo} to {hi}, report by the invoiced customer's collector and invoice "
                          f"currency: allocations, amount applied and the average days after due (allocation_date - "
                          f"due_date). Return {ctext}.",
                "conversational": f"How did each credit controller's accounts pay in Q1 2025? Per collector and currency: "
                                  f"count, value and average days after due. Columns: {ctext}.",
                "abbreviated": f"alloc {lo}..{hi} by collector x ccy: n, sum, avg(alloc - due) -> {ctext}",
                "business_terminology": f"Collector performance, {lo} to {hi}: cash applied and timeliness by portfolio "
                                        f"owner and currency. Columns: {ctext}.",
                "compound": f"Join allocations, receipts, invoices and customers, keep {lo}..{hi}, compute days after "
                            f"due and aggregate per collector and currency: {ctext}.",
            },
            "cross_party": {
                "formal": f"Find allocations where the paying customer of the receipt differs from the invoiced customer, "
                          f"or the receipt currency differs from the invoice currency. Return {ctext}.",
                "conversational": f"Did any cash get applied to someone else's invoice, or across currencies? {ctext}.",
                "abbreviated": f"alloc where receipt.customer != invoice.customer or ccy differs -> {ctext}",
                "business_terminology": f"Third-party and cross-currency cash-application exceptions. Columns: {ctext}.",
                "compound": f"Join allocations to receipts and invoices and keep pairs whose customer or currency "
                            f"differ: {ctext}.",
            },
        }[kind]
        f.add(template="allocation_detail_join", task_type=f"allocation_join_{kind}", category=cat,
              difficulty="intermediate",
              tables=["allocations", "receipts", "invoices"] + (["customers"] if kind != "cross_party" else []),
              texts=T, oracle=oracle, fixtures=fx, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "invoice currency",
                        "currency_basis": "document currency"},
              rule_ids=["AR-005", "AR-011"], eval_tags=["financial_edge_case"], params={"kind": kind, "from": lo, "to": hi})


def _t_due_window(f: SpecFactory) -> None:
    for lo, hi in (("2024-02-27", "2024-03-02"), ("2024-06-28", "2024-07-01"), ("2024-12-30", "2025-01-02")):
        sql = ("SELECT invoice_id, customer_id, currency_code, due_date, invoice_amount\nFROM invoices\n"
               f"WHERE due_date BETWEEN '{lo}' AND '{hi}' AND written_off_on IS NULL")
        pd_ = (f"m = invoices[(invoices['due_date'] >= '{lo}') & (invoices['due_date'] <= '{hi}') & invoices['written_off_on'].isna()]\n"
               "result = m[['invoice_id', 'customer_id', 'currency_code', 'due_date', 'invoice_amount']]\n")

        def oracle(t, lo=lo, hi=hi):
            return frame(["invoice_id", "customer_id", "currency_code", "due_date", "invoice_amount"],
                         [[i["invoice_id"], i["customer_id"], i["currency_code"], i["due_date"], i["invoice_amount"]]
                          for i in t["invoices"] if lo <= i["due_date"] <= hi and i["written_off_on"] is None])

        cols = "invoice_id, customer_id, currency_code, due_date, invoice_amount"
        texts = {
            "formal": f"List invoices (not written off) falling due between {lo} and {hi} inclusive. Return {cols}.",
            "conversational": f"What invoices come due from {lo} through {hi}? Leave out written-off ones. {cols}.",
            "abbreviated": f"invoices due {lo}..{hi} incl, written_off_on null -> {cols}",
            "business_terminology": f"Expected-collections window {lo} to {hi} (period-end cut-off), excluding "
                                    f"written-off debts. Columns: {cols}.",
            "compound": f"Filter invoices to due dates {lo}..{hi} (both ends included), drop written-off ones and "
                        f"output {cols}.",
        }
        f.add(template="due_date_window", task_type="date_window_filter", category="filtering", difficulty="basic",
              tables=["invoices"], texts=texts, oracle=oracle, fixtures=AR_FX, sql=sql, pandas=pd_,
              contract={"output_grain": ["invoice_id"], "measures": ["invoice_amount"], "units": "invoice currency"},
              rule_ids=["AR-011"], eval_tags=["financial_edge_case"], params={"from": lo, "to": hi})


def build_specs(fixtures: dict[str, Fixture], rng: random.Random):
    f = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, BASE_CONTEXT, RULES)
    for builder in (_t_ageing, _t_ageing_pivot, _t_dso, _t_overdue, _t_cash_application, _t_credit_limit, _t_integrity,
                    _t_days_to_pay, _t_remit_validation, _t_remit_cleaning, _t_remit_load, _t_duplicates,
                    _t_allocation_join, _t_due_window):
        builder(f)
    for s in f.specs:
        s.fixtures = [x if x.startswith(DB_ID + "__") else f"{DB_ID}__{x}" for x in s.fixtures]
        missing = [x for x in s.fixtures if x not in fixtures]
        if missing:
            raise ValueError(f"{s.family_id}: unknown fixtures {missing}")
    return f.specs
