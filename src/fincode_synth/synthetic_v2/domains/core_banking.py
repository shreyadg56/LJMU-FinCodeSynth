"""Synthetic v2 database ``core_banking`` (domain: banking).

Customers → accounts → transactions, with month-end ledger balance snapshots that reconcile to
posted movements, month-end FX rates to three reporting currencies, a monthly maintenance fee
schedule with effective dating, an illustrative bank-holiday calendar and a raw statement-feed
staging table. Window 2022-01-01 … 2025-12-31; extract date 2025-12-31.

Conventions (see RULES): ``amount`` is unsigned and ``direction`` gives the sign (CR +, DR −);
ledger balances use status posted/reversed by ``posting_date``; effective (net-of-reversals)
activity uses status posted and excludes reversal entries; a reporting period is defined on
``posting_date``; FX converts at the month-end rate of the posting month, same currency at 1.0,
missing rates are excluded and counted (never zero-filled).
"""
from __future__ import annotations

import random
import re
from datetime import date, datetime, timedelta
from typing import Any

from ...tasks.fixtures import Fixture, Table
from ._bank_risk_common import (
    CUSTOMER_ACTIVITY_TYPES, UK_BANK_HOLIDAYS, D, SpecFactory, add_months_clip, col, first_business_day,
    frame, fx_convert, is_business_day, is_effective_activity, is_ledger_impacting, iso, last_business_day,
    money, month_end, month_ends, next_business_day, signed_amount,
)

DB_ID = "core_banking"
DOMAIN = "banking"
DBCODE = "CBNK"
EXTRACT = "2025-12-31"
HOL = UK_BANK_HOLIDAYS

SEGMENTS = ("retail", "small_business", "corporate", "private_banking")
KYC = ("low", "medium", "high")
REGIONS = ("London", "South East", "Midlands", "North", "Scotland")
PRODUCTS = ("current_account", "premium_current", "business_current", "savings_account")
CCYS = ("GBP", "EUR", "USD", "CHF")
QUOTES = ("GBP", "EUR", "USD")
TXN_TYPES = ("deposit", "withdrawal", "card_payment", "transfer_in", "transfer_out", "fee", "interest", "reversal")
CHANNELS = ("branch", "online", "mobile", "atm", "card", "system")
PRODUCTS_BY_SEG = {
    "retail": ("current_account", "current_account", "savings_account", "premium_current"),
    "small_business": ("business_current", "business_current", "savings_account"),
    "corporate": ("business_current", "savings_account"),
    "private_banking": ("premium_current", "savings_account", "premium_current"),
}
AMOUNT_RANGE = {"retail": (5, 900), "small_business": (40, 6000), "corporate": (400, 60000),
                "private_banking": (100, 25000)}
FEES = {  # product -> currency -> (fee before 2024-01-01, fee from 2024-01-01)
    "current_account": {"GBP": (3.00, 3.50), "EUR": (3.50, 4.00), "USD": (4.00, 4.50), "CHF": (4.00, 4.00)},
    "premium_current": {"GBP": (12.00, 15.00), "EUR": (14.00, 17.00), "USD": (15.00, 18.00), "CHF": (15.00, 18.00)},
    "business_current": {"GBP": (8.00, 9.50), "EUR": (9.00, 11.00), "USD": (10.00, 12.00), "CHF": (10.00, 12.00)},
}
FEE_CHANGE = "2024-01-01"
ANCHORS = ("2022-06", "2022-12", "2023-04", "2023-09", "2024-01", "2024-03", "2024-08", "2025-02", "2025-05",
           "2025-10")

RULES: dict[str, dict[str, Any]] = {
    "BNK-TXN-01": {"term": "Sign convention", "definition": "transactions.amount is unsigned (> 0); direction CR "
                   "(credit) increases and DR (debit) decreases the customer's balance: signed amount = amount if "
                   "CR else -amount.", "applies_to": [], "notes": "Applies to every amount aggregation."},
    "BNK-TXN-02": {"term": "Ledger-impacting transaction", "definition": "A transaction affects the ledger balance "
                   "when status is 'posted' or 'reversed' and posting_date is not null. A reversed original was "
                   "booked and is offset by its reversal entry (also booked), so both count for balances; pending "
                   "items never count.", "applies_to": [], "notes": "Basis for balance reconciliation."},
    "BNK-TXN-03": {"term": "Effective activity (net of reversals)", "definition": "Customer activity measures use "
                   "status = 'posted' and txn_type <> 'reversal': reversed originals and their reversal entries are "
                   "both excluded, pending items are excluded.", "applies_to": [], "notes": ""},
    "BNK-PER-01": {"term": "Reporting period", "definition": "A transaction belongs to the period containing its "
                   "posting_date (ledger date); pending items have no posting date and belong to no period.",
                   "applies_to": [], "notes": "Value dates may fall in the previous period (weekends, holidays)."},
    "BNK-REV-01": {"term": "Reversal pairing", "definition": "A reversal entry has txn_type 'reversal', the opposite "
                   "direction and the same amount as its original, and reversal_of = the original txn_id; the "
                   "original carries status 'reversed'. days_to_reverse = reversal posting_date - original "
                   "posting_date in calendar days.", "applies_to": [], "notes": ""},
    "BNK-REC-01": {"term": "Month-end balance roll-forward", "definition": "For every account with a snapshot at "
                   "month-end M: expected closing = snapshot at the previous month-end (0 if the account has none) "
                   "+ sum of signed ledger-impacting amounts with posting_date in month M. A break is "
                   "|reported - expected| > 0.005; difference = reported - expected.", "applies_to": [], "notes": ""},
    "BNK-BAL-01": {"term": "Semi-additive balances", "definition": "ledger_balance may be summed across accounts at "
                   "one snapshot_date only; it is never summed across dates.", "applies_to": [], "notes": ""},
    "BNK-FX-01": {"term": "Reporting-currency conversion", "definition": "Convert with fx_rates.rate (units of "
                  "quote_currency per one unit of currency) at the month-end rate_date of the posting month (or of "
                  "the snapshot date for balances). Amounts already in the reporting currency convert at 1.0 (no "
                  "fx row is stored for identical currencies).", "applies_to": [], "notes": ""},
    "BNK-FX-02": {"term": "Missing FX rate", "definition": "If no rate exists for (rate_date, currency, quote), the "
                  "item is excluded from converted totals and counted/listed separately; it is never converted at "
                  "0 or 1. A converted total over no convertible items is NULL.", "applies_to": [], "notes": ""},
    "BNK-DORM-01": {"term": "Dormant account", "definition": "As at date A with a window of N months: the account "
                    "is open on A (open_date <= cutoff, close_date null or after A) and has no effective "
                    "customer-initiated transaction (deposit, withdrawal, card_payment, transfer_in, transfer_out; "
                    "BNK-TXN-03) with posting_date in (cutoff, A], where cutoff = A minus N calendar months clipped "
                    "to month-end. Fees, interest and reversals are not customer activity. Accounts opened after "
                    "the cutoff cannot be dormant.", "applies_to": [], "notes": "Independent of accounts.status, "
                    "which reflects the extract date only."},
    "BNK-DUP-01": {"term": "Duplicate posting key", "definition": "Two or more ledger-impacting (BNK-TXN-02), "
                   "non-reversal transactions with the same (account_id, value_date, direction, amount, reference) "
                   "are duplicate postings. excess_amount = (count - 1) x amount.", "applies_to": [],
                   "notes": "Same amount with a different reference, pending copies and reversal pairs are not "
                   "duplicates."},
    "BNK-CAL-01": {"term": "Posting-date roll-forward", "definition": "A transaction is posted on the first "
                   "business day (business_calendar.is_business_day = 1) on or after its value_date; weekends and "
                   "bank holidays roll forward.", "applies_to": [], "notes": "Illustrative calendar modelled on "
                   "England & Wales bank holidays."},
    "BNK-FEE-01": {"term": "Monthly maintenance fee", "definition": "A fee transaction is correct when its amount "
                   "equals fee_schedule.fee_amount for the account's product and currency whose effective_from <= "
                   "posting_date <= COALESCE(effective_to, posting_date). Products without a schedule row must not "
                   "be charged (scheduled amount NULL).", "applies_to": [], "notes": "Mismatch tolerance 0.005."},
    "BNK-LOAD-01": {"term": "Statement-feed validation", "definition": "A staging line is valid when raw_value_date "
                    "matches YYYY-MM-DD and is a real calendar date, raw_amount is an unsigned decimal with at most "
                    "two decimals (regex [0-9]+(\\.[0-9]{1,2})?; no separators, signs or symbols) and "
                    "UPPER(TRIM(raw_direction)) is CR or DR. The first failing check gives the reason: bad_date, "
                    "bad_amount, bad_direction. Null raw values fail their check.", "applies_to": [], "notes": ""},
    "BNK-DQ-01": {"term": "Data-quality checks", "definition": "Referential integrity (child keys must exist in the "
                  "parent table), mandatory dates populated, ISO currency in the currencies reference table, "
                  "chronology (close_date >= open_date >= customer onboarding_date), amount > 0, posted rows have a "
                  "posting_date, reversal_of must reference an existing transaction.", "applies_to": [], "notes": ""},
}


# ===================================================================================== schema
def _schema() -> dict[str, list]:
    return {
        "customers": [
            col("customer_id", "text", "customer identifier", pk=True),
            col("segment", "text", "customer segment", allowed=SEGMENTS),
            col("kyc_risk_rating", "text", "KYC/AML risk rating assigned at onboarding", allowed=KYC),
            col("home_region", "text", "home region of the customer", allowed=REGIONS),
            col("onboarding_date", "date", "date the customer relationship started (KYC completed); null only "
                "as a data-quality defect", nullable=True),
        ],
        "currencies": [
            col("currency_code", "text", "ISO 4217 currency code", pk=True),
            col("currency_name", "text", "currency name"),
            col("minor_units", "integer", "number of decimal places of the currency", unit="digits"),
        ],
        "accounts": [
            col("account_id", "text", "account identifier", pk=True),
            col("customer_id", "text", "owning customer", fk="customers.customer_id"),
            col("product", "text", "deposit product", allowed=PRODUCTS),
            col("currency", "text", "account currency (ISO 4217); must exist in currencies",
                fk="currencies.currency_code"),
            col("open_date", "date", "account opening date (>= customer onboarding_date); null only as a "
                "data-quality defect", nullable=True),
            col("close_date", "date", "account closing date; null while open", nullable=True),
            col("status", "text", "account status as at the extract date 2025-12-31 (dormant = no customer "
                "activity in the previous 12 months)", allowed=("active", "dormant", "closed")),
        ],
        "transactions": [
            col("txn_id", "text", "transaction identifier", pk=True),
            col("account_id", "text", "account the transaction belongs to", fk="accounts.account_id"),
            col("value_date", "date", "value (economic) date; may be a weekend or holiday", nullable=True),
            col("posting_date", "date", "ledger posting date (first business day on or after value_date); null "
                "while pending", nullable=True),
            col("txn_type", "text", "transaction type; fee, interest and reversal are system-generated",
                allowed=TXN_TYPES),
            col("direction", "text", "CR = credit to the customer (balance increases), DR = debit (balance "
                "decreases)", allowed=("CR", "DR")),
            col("amount", "decimal", "unsigned transaction amount in the account currency (sign from direction)",
                unit="account currency", add="additive"),
            col("status", "text", "posted = booked; pending = authorised, not booked (no posting_date); reversed "
                "= booked and later offset by a reversal entry", allowed=("posted", "pending", "reversed")),
            col("reversal_of", "text", "for reversal entries: txn_id of the reversed original", nullable=True,
                fk="transactions.txn_id"),
            col("channel", "text", "origination channel", allowed=CHANNELS),
            col("reference", "text", "payment reference supplied by the originator or system"),
        ],
        "balance_snapshots": [
            col("account_id", "text", "account", fk="accounts.account_id"),
            col("snapshot_date", "date", "month-end date of the snapshot"),
            col("ledger_balance", "decimal", "ledger balance at close of snapshot_date in the account currency "
                "(posted + reversed transactions by posting_date)", unit="account currency", add="semi_additive"),
        ],
        "business_calendar": [
            col("cal_date", "date", "calendar date", pk=True),
            col("is_business_day", "boolean", "true when banks are open for posting (not weekend or bank holiday)"),
            col("holiday_name", "text", "bank holiday name, null otherwise", nullable=True),
        ],
        "fx_rates": [
            col("rate_date", "date", "month-end date the rate applies to"),
            col("currency", "text", "base currency", fk="currencies.currency_code"),
            col("quote_currency", "text", "reporting (quote) currency", fk="currencies.currency_code"),
            col("rate", "decimal", "units of quote_currency per one unit of currency (month-end rate)",
                unit="quote per base", add="non_additive"),
        ],
        "fee_schedule": [
            col("fee_id", "text", "fee schedule row identifier", pk=True),
            col("product", "text", "product the fee applies to", allowed=PRODUCTS),
            col("currency", "text", "account currency", fk="currencies.currency_code"),
            col("fee_type", "text", "fee type", allowed=("monthly_maintenance",)),
            col("fee_amount", "decimal", "fee per charge in the account currency (tariff, not summable)",
                unit="account currency", add="non_additive"),
            col("effective_from", "date", "first date the tariff applies"),
            col("effective_to", "date", "last date the tariff applies; null = open-ended", nullable=True),
        ],
        "stg_statement_lines": [
            col("line_id", "text", "staging line identifier", pk=True),
            col("account_ref", "text", "account reference as received (text, unvalidated)", add="identifier"),
            col("raw_value_date", "text", "value date as received (expected YYYY-MM-DD)", nullable=True),
            col("raw_amount", "text", "unsigned amount as received (expected plain decimal)", nullable=True),
            col("raw_direction", "text", "CR/DR as received (case and surrounding spaces may vary)", nullable=True),
        ],
    }


TABLE_DESC = {
    "customers": "Bank customers (one row per customer).",
    "currencies": "ISO 4217 currency reference list.",
    "accounts": "Deposit accounts (one row per account).",
    "transactions": "Account transactions (one row per posting event; reversals are separate rows).",
    "balance_snapshots": "Month-end ledger balance per account (one row per account per month-end while open).",
    "business_calendar": "Illustrative bank business-day calendar 2022-01-01..2026-01-31.",
    "fx_rates": "Month-end FX rates to the reporting currencies GBP, EUR and USD.",
    "fee_schedule": "Monthly maintenance fee tariff by product and currency with effective dating.",
    "stg_statement_lines": "Raw external statement feed (all text) awaiting validation and typing.",
}
PK = {"balance_snapshots": ("account_id", "snapshot_date"), "fx_rates": ("rate_date", "currency", "quote_currency")}


def _fixture(fid: str, kind: str, data: dict[str, list[dict]], desc: str) -> Fixture:
    sch = _schema()
    tables = {n: Table(n, sch[n], data[n], TABLE_DESC[n], primary_key=PK.get(n)) for n in sch}
    return Fixture(fid, tables, desc, kind=kind, business_context={"extract_date": EXTRACT})


# ================================================================================== generator
def _rdate(rng: random.Random, lo: date, hi: date) -> date:
    return lo + timedelta(days=rng.randint(0, max(0, (hi - lo).days)))


def _calendar() -> list[dict]:
    out, d = [], date(2022, 1, 1)
    while d <= date(2026, 1, 31):
        out.append({"cal_date": iso(d), "is_business_day": is_business_day(d, HOL), "holiday_name": HOL.get(iso(d))})
        d += timedelta(days=1)
    return out


def _currencies() -> list[dict]:
    return [{"currency_code": "GBP", "currency_name": "Pound sterling", "minor_units": 2},
            {"currency_code": "EUR", "currency_name": "Euro", "minor_units": 2},
            {"currency_code": "USD", "currency_name": "US dollar", "minor_units": 2},
            {"currency_code": "CHF", "currency_name": "Swiss franc", "minor_units": 2},
            {"currency_code": "JPY", "currency_name": "Japanese yen", "minor_units": 0}]


def _fx(rng: random.Random) -> list[dict]:
    usd = {"GBP": 1.25, "EUR": 1.08, "CHF": 1.10}
    out = []
    for me in month_ends(date(2022, 1, 1), date(2025, 12, 31)):
        for c in usd:
            usd[c] = max(0.8, usd[c] * (1 + rng.gauss(0, 0.018)))
        per = {"USD": 1.0, **usd}
        for q in QUOTES:
            for c in CCYS:
                if c != q:
                    out.append({"rate_date": iso(me), "currency": c, "quote_currency": q,
                                "rate": round(per[c] / per[q], 6)})
    return out


def _fee_schedule() -> list[dict]:
    out = []
    for p, by in FEES.items():
        for c, (old, new) in by.items():
            out.append({"fee_id": f"F-{p[:3].upper()}-{c}-1", "product": p, "currency": c, "fee_type": "monthly_maintenance",
                        "fee_amount": old, "effective_from": "2022-01-01", "effective_to": "2023-12-31"})
            out.append({"fee_id": f"F-{p[:3].upper()}-{c}-2", "product": p, "currency": c, "fee_type": "monthly_maintenance",
                        "fee_amount": new, "effective_from": FEE_CHANGE, "effective_to": None})
    return out


def _fee_for(product: str, ccy: str, d: str) -> float | None:
    if product not in FEES or ccy not in FEES[product]:
        return None
    old, new = FEES[product][ccy]
    return new if d >= FEE_CHANGE else old


class _Txn(dict):
    """Transaction under construction (``orig`` holds the reversed original for reversals)."""


def _mk(acc: str, vd: date, ttype: str, direction: str, amount: float, channel: str, ref: str,
        status: str = "posted") -> _Txn:
    t = _Txn(account_id=acc, value_date=iso(vd), txn_type=ttype, direction=direction, amount=money(amount),
             channel=channel, reference=ref, status=status, reversal_of=None)
    t["posting_date"] = iso(next_business_day(vd, HOL)) if status != "pending" else None
    return t


def _reverse(orig: _Txn, vd: date) -> _Txn:
    orig["status"] = "reversed"
    r = _mk(orig["account_id"], vd, "reversal", "DR" if orig["direction"] == "CR" else "CR", orig["amount"], "system",
            "REV-" + orig["reference"])
    r.orig = orig  # type: ignore[attr-defined]
    return r


DEBIT_TYPES = {"withdrawal": "atm", "card_payment": "card", "transfer_out": "online"}
CREDIT_TYPES = {"deposit": "branch", "transfer_in": "online"}


def _simulate(rng: random.Random, n_customers: int, seg_w: tuple, ccy_w: tuple, intensity: int,
              cid_prefix: str = "C", aid_prefix: str = "A") -> dict[str, list]:
    customers, accounts, txns = [], [], []
    extract = D(EXTRACT)
    acct_seq = 0
    for ci in range(n_customers):
        cid = f"{cid_prefix}{ci + 1:04d}"
        seg = rng.choices(SEGMENTS, seg_w)[0]
        onb = _rdate(rng, date(2019, 1, 1), date(2025, 3, 31))
        customers.append({"customer_id": cid, "segment": seg, "kyc_risk_rating": rng.choices(KYC, (0.6, 0.3, 0.1))[0],
                          "home_region": rng.choice(REGIONS), "onboarding_date": iso(onb)})
        for _ in range(rng.choices((1, 2, 3), (0.55, 0.33, 0.12))[0]):
            acct_seq += 1
            aid = f"{aid_prefix}{acct_seq:05d}"
            product = rng.choice(PRODUCTS_BY_SEG[seg])
            ccy = rng.choices(CCYS, ccy_w)[0]
            open_d = next_business_day(_rdate(rng, max(onb, date(2022, 1, 4)), date(2025, 6, 30)), HOL)
            close_d = None
            if rng.random() < 0.10 and open_d < date(2025, 3, 1):
                close_d = next_business_day(_rdate(rng, open_d + timedelta(days=200), date(2025, 11, 20)), HOL)
            quiet = None
            if rng.random() < 0.22 and open_d < date(2025, 5, 1):
                quiet = _rdate(rng, open_d + timedelta(days=60), date(2025, 10, 31))
            acc_txns = _account_txns(rng, aid, seg, product, ccy, open_d, close_d, quiet, intensity, extract)
            txns.extend(acc_txns)
            accounts.append({"account_id": aid, "customer_id": cid, "product": product, "currency": ccy,
                             "open_date": iso(open_d), "close_date": iso(close_d) if close_d else None,
                             "status": "active"})
    return {"customers": customers, "accounts": accounts, "txns": txns}


def _account_txns(rng: random.Random, aid: str, seg: str, product: str, ccy: str, open_d: date,
                  close_d: date | None, quiet: date | None, intensity: int, extract: date) -> list[_Txn]:
    lo, hi = AMOUNT_RANGE[seg]
    end_cust = min([d for d in (close_d - timedelta(days=1) if close_d else None, quiet, extract) if d])
    events: list[tuple[date, int, str, float]] = []  # (value_date, order, kind, amount)
    events.append((open_d, 0, "deposit", money(rng.uniform(lo * 3, hi * 2))))
    for me in month_ends(open_d, end_cust):
        k = rng.randint(0, intensity * 2)
        for _ in range(k):
            vd = _rdate(rng, max(open_d + timedelta(days=1), me.replace(day=1)), min(me, end_cust))
            if vd > end_cust or vd <= open_d:
                continue
            if product == "savings_account":
                kind = rng.choices(("transfer_in", "transfer_out", "deposit"), (0.5, 0.3, 0.2))[0]
            else:
                kind = rng.choices(("card_payment", "transfer_out", "withdrawal", "deposit", "transfer_in"),
                                   (0.38, 0.18, 0.1, 0.12, 0.22))[0]
            events.append((vd, 1, kind, money(rng.uniform(lo, hi) * (2.5 if kind in CREDIT_TYPES else 1))))
    last_d = close_d or extract
    for me in month_ends(open_d, last_d):
        y, m = me.year, me.month
        fd = first_business_day(y, m, HOL)
        if fd > open_d and fd <= last_d and product in FEES:
            events.append((fd, 2, "fee", 0.0))
        ld = last_business_day(y, m, HOL)
        if product == "savings_account" and open_d < ld and (close_d is None or ld < close_d) and ld <= extract:
            events.append((ld, 3, "interest", 0.0))
    events.sort(key=lambda e: (e[0], e[1]))
    out: list[_Txn] = []
    bal = 0.0
    seq = 0
    for vd, _, kind, amt in events:
        seq += 1
        ref = f"{kind[:3].upper()}-{aid}-{seq:04d}-{rng.randint(1000, 9999)}"
        if kind == "fee":
            fee = _fee_for(product, ccy, iso(vd))
            t = _mk(aid, vd, "fee", "DR", fee, "system", f"FEE-{vd.year}-{vd.month:02d}")
        elif kind == "interest":
            amt = money(max(bal, 0) * 0.024 / 12)
            if amt < 0.01:
                continue
            t = _mk(aid, vd, "interest", "CR", amt, "system", f"INT-{vd.year}-{vd.month:02d}")
        elif kind in DEBIT_TYPES:
            if amt > bal:
                continue
            ch = DEBIT_TYPES[kind] if kind != "transfer_out" else rng.choice(("online", "mobile", "branch"))
            status = "pending" if (vd >= extract - timedelta(days=2) or (kind == "card_payment" and rng.random() < 0.006)) else "posted"
            t = _mk(aid, vd, kind, "DR", amt, ch, ref, status)
        else:
            ch = CREDIT_TYPES[kind] if kind != "transfer_in" else rng.choice(("online", "mobile"))
            status = "pending" if vd >= extract - timedelta(days=2) else "posted"
            t = _mk(aid, vd, kind, "CR", amt, ch, ref, status)
        if t["status"] != "pending" or kind not in DEBIT_TYPES:
            bal += signed_amount(t["amount"], t["direction"]) if t["status"] != "pending" else 0.0
        out.append(t)
    # reversals of customer debits
    rev = []
    for t in out:
        if t["txn_type"] in DEBIT_TYPES and t["status"] == "posted" and rng.random() < 0.03:
            rvd = D(t["posting_date"]) + timedelta(days=rng.randint(1, 12))
            if rvd > extract - timedelta(days=6) or (close_d and rvd >= close_d - timedelta(days=3)):
                continue
            rev.append(_reverse(t, rvd))
    out.extend(rev)
    if close_d:
        bal = sum(signed_amount(t["amount"], t["direction"]) for t in out
                  if is_ledger_impacting(t) and t["posting_date"] <= iso(close_d))
        bal = money(bal)
        if bal > 0:
            out.append(_mk(aid, close_d, "transfer_out", "DR", bal, "online", f"CLOSE-{aid}"))
        elif bal < 0:
            out.append(_mk(aid, close_d, "transfer_in", "CR", -bal, "online", f"CLOSE-{aid}"))
    return out


def _finalise(customers: list[dict], accounts: list[dict], txns: list[_Txn], fx: list[dict],
              rng: random.Random, n_lines: int, tid_prefix: str = "T") -> dict[str, list]:
    """Assign ids, derive account status and month-end snapshots from the transactions."""
    order = sorted(range(len(txns)), key=lambda i: (txns[i]["value_date"], 0 if txns[i]["txn_type"] != "reversal" else 1,
                                                  txns[i]["account_id"], txns[i]["reference"], i))
    for n, i in enumerate(order, start=1):
        txns[i]["txn_id"] = f"{tid_prefix}{n:06d}"
    for t in txns:
        o = getattr(t, "orig", None)
        if o is not None:
            t["reversal_of"] = o["txn_id"]
    tx_rows = sorted(({k: t[k] for k in ("txn_id", "account_id", "value_date", "posting_date", "txn_type",
                                         "direction", "amount", "status", "reversal_of", "channel", "reference")}
                      for t in txns), key=lambda r: r["txn_id"])
    by_acc: dict[str, list[dict]] = {}
    for r in tx_rows:
        by_acc.setdefault(r["account_id"], []).append(r)
    cutoff = iso(add_months_clip(D(EXTRACT), -12))
    snaps = []
    for a in accounts:
        rows = by_acc.get(a["account_id"], [])
        if a["close_date"]:
            a["status"] = "closed"
        else:
            last = max((r["posting_date"] for r in rows if is_effective_activity(r)
                        and r["txn_type"] in CUSTOMER_ACTIVITY_TYPES), default=None)
            a["status"] = "dormant" if (a["open_date"] <= cutoff and (last is None or last <= cutoff)) else "active"
        led = sorted((r["posting_date"], signed_amount(r["amount"], r["direction"])) for r in rows if is_ledger_impacting(r))
        end = D(a["close_date"]) if a["close_date"] else D(EXTRACT)
        i, bal = 0, 0.0
        for me in month_ends(D(a["open_date"]), end):
            while i < len(led) and led[i][0] <= iso(me):
                bal += led[i][1]
                i += 1
            snaps.append({"account_id": a["account_id"], "snapshot_date": iso(me), "ledger_balance": money(bal)})
    lines = _statement_lines(rng, tx_rows, n_lines)
    return {"customers": customers, "currencies": _currencies(), "accounts": accounts, "transactions": tx_rows,
            "balance_snapshots": snaps, "business_calendar": _calendar(), "fx_rates": fx,
            "fee_schedule": _fee_schedule(), "stg_statement_lines": lines}


def _statement_lines(rng: random.Random, tx_rows: list[dict], n: int) -> list[dict]:
    eff = [r for r in tx_rows if is_effective_activity(r) and r["txn_type"] in CUSTOMER_ACTIVITY_TYPES]
    pick = sorted(rng.sample(range(len(eff)), min(n, len(eff))))
    out = []
    for k, i in enumerate(pick, start=1):
        r = eff[i]
        direction = r["direction"]
        if rng.random() < 0.15:
            direction = rng.choice((direction.lower(), f" {direction}", f"{direction.lower()} "))
        amt = f"{r['amount']:.2f}" if rng.random() < 0.85 else (f"{r['amount']:.1f}" if round(r["amount"], 1) == r["amount"] else f"{r['amount']:.2f}")
        out.append({"line_id": f"L{k:05d}", "account_ref": r["account_id"], "raw_value_date": r["value_date"],
                    "raw_amount": amt, "raw_direction": direction})
    return out


# ------------------------------------------------------------------------------- clean fixtures
def _clean(fid: str, seed: int, n_customers: int, seg_w: tuple, ccy_w: tuple, intensity: int, n_lines: int,
           desc: str) -> Fixture:
    rng = random.Random(seed)
    sim = _simulate(rng, n_customers, seg_w, ccy_w, intensity)
    data = _finalise(sim["customers"], sim["accounts"], sim["txns"], _fx(rng), rng, n_lines)
    return _fixture(fid, "clean", data, desc)


# --------------------------------------------------------------------------------- edge fixture
def _first_saturday(y: int, m: int) -> date:
    d = date(y, m, 1)
    while d.weekday() != 5:
        d += timedelta(days=1)
    return d


def _edge(seed: int) -> Fixture:
    rng = random.Random(seed)
    customers = [
        {"customer_id": "C9001", "segment": "retail", "kyc_risk_rating": "low", "home_region": "London", "onboarding_date": "2021-05-10"},
        {"customer_id": "C9002", "segment": "private_banking", "kyc_risk_rating": "high", "home_region": "London", "onboarding_date": "2020-11-02"},
        {"customer_id": "C9003", "segment": "small_business", "kyc_risk_rating": "medium", "home_region": "North", "onboarding_date": "2022-01-17"},
        {"customer_id": "C9004", "segment": "retail", "kyc_risk_rating": "medium", "home_region": "Scotland", "onboarding_date": "2019-08-01"},
        {"customer_id": "C9005", "segment": "corporate", "kyc_risk_rating": "low", "home_region": "Midlands", "onboarding_date": "2021-12-01"},
    ]
    accounts = [
        {"account_id": "A9001", "customer_id": "C9001", "product": "current_account", "currency": "GBP", "open_date": "2022-02-14", "close_date": None},
        {"account_id": "A9002", "customer_id": "C9002", "product": "premium_current", "currency": "CHF", "open_date": "2022-03-01", "close_date": None},
        {"account_id": "A9003", "customer_id": "C9003", "product": "business_current", "currency": "EUR", "open_date": "2022-02-01", "close_date": None},
        {"account_id": "A9004", "customer_id": "C9004", "product": "savings_account", "currency": "GBP", "open_date": "2022-01-10", "close_date": None},
        {"account_id": "A9005", "customer_id": "C9004", "product": "current_account", "currency": "GBP", "open_date": "2022-01-10", "close_date": "2024-05-15"},
        {"account_id": "A9006", "customer_id": "C9005", "product": "business_current", "currency": "USD", "open_date": "2024-03-18", "close_date": None},
        {"account_id": "A9007", "customer_id": "C9001", "product": "savings_account", "currency": "EUR", "open_date": "2023-09-20", "close_date": None},
    ]
    for a in accounts:
        a["status"] = "active"
    txns: list[_Txn] = []
    extract = D(EXTRACT)

    def add(t: _Txn) -> _Txn:
        txns.append(t)
        return t

    open_of = {a["account_id"]: D(a["open_date"]) for a in accounts}
    # opening deposits
    for a in accounts:
        add(_mk(a["account_id"], open_of[a["account_id"]], "deposit", "CR", 2500.0, "branch", f"OPEN-{a['account_id']}"))
    # routine monthly activity (keeps balances positive) and system fees / interest
    for me in month_ends(date(2022, 1, 1), extract):
        y, m = me.year, me.month
        for aid, last_act in (("A9001", extract), ("A9002", extract), ("A9003", extract), ("A9006", extract),
                              ("A9004", date(2023, 2, 28)), ("A9005", date(2024, 5, 14))):
            od = open_of[aid]
            d5, d22 = date(y, m, 5), date(y, m, 22)
            if od < d5 <= last_act and d5 <= extract - timedelta(days=3):
                add(_mk(aid, d5, "transfer_in", "CR", 600.0, "online", f"SAL-{aid}-{y}{m:02d}"))
            if od < d22 <= last_act and d22 <= extract - timedelta(days=3) and aid != "A9004":
                add(_mk(aid, d22, "card_payment", "DR", 80.0, "card", f"CARD-{aid}-{y}{m:02d}"))
        for a in accounts:
            aid, od = a["account_id"], open_of[a["account_id"]]
            cd = D(a["close_date"]) if a["close_date"] else extract
            fd, ld = first_business_day(y, m, HOL), last_business_day(y, m, HOL)
            if a["product"] in FEES and od < fd <= cd:
                fee = _fee_for(a["product"], a["currency"], iso(fd))
                if aid == "A9001" and (y, m) == (2024, 1):
                    fee = 3.00  # charged at the superseded tariff -> BNK-FEE-01 mismatch
                if aid == "A9003" and (y, m) == (2022, 11):
                    fee = 11.00  # new tariff applied before its effective date
                if aid == "A9002" and (y, m) == (2025, 7):
                    fee = 15.00  # superseded tariff after the change
                add(_mk(aid, fd, "fee", "DR", fee, "system", f"FEE-{y}-{m:02d}"))
            if a["product"] == "savings_account" and od < ld < cd:
                add(_mk(aid, ld, "interest", "CR", 4.25 if aid == "A9004" else 1.10, "system", f"INT-{y}-{m:02d}"))
    # savings account wrongly charged a fee (no tariff) -> BNK-FEE-01 mismatch
    add(_mk("A9004", date(2024, 3, 1), "fee", "DR", 2.00, "system", "FEE-2024-03"))
    # last customer activity of A9004 exactly on 2023-02-28 (dormancy cutoff boundary)
    add(_mk("A9004", date(2023, 2, 28), "card_payment", "DR", 15.0, "card", "CARD-A9004-LAST"))
    # anchor-month edge blocks
    for ym in ANCHORS:
        y, m = int(ym[:4]), int(ym[5:])
        me = month_end(date(y, m, 1))
        tag = f"{y}{m:02d}"
        for aid in ("A9001", "A9002", "A9003"):
            add(_mk(aid, first_business_day(y, m, HOL), "deposit", "CR", 1500.0, "branch", f"DEP-{aid}-{tag}"))
            add(_mk(aid, date(y, m, 10), "card_payment", "DR", 45.5, "card", f"CRD10-{aid}-{tag}"))
            o = add(_mk(aid, date(y, m, 12), "card_payment", "DR", 120.0, "card", f"CRD12-{aid}-{tag}"))
            add(_reverse(o, date(y, m, 15)))
            add(_mk(aid, _first_saturday(y, m), "deposit", "CR", 75.25, "atm", f"SAT-{aid}-{tag}"))
        lb = last_business_day(y, m, HOL)
        o = add(_mk("A9001", lb, "transfer_out", "DR", 250.0, "online", f"TRF-A9001-{tag}"))
        add(_reverse(o, lb + timedelta(days=3)))  # reversal value date crosses the month-end
        add(_mk("A9001", date(y, m, 20), "card_payment", "DR", 60.0, "card", f"HOLD-A9001-{tag}", status="pending"))
        add(_mk("A9001", date(y, m, 18), "card_payment", "DR", 33.10, "card", f"DUP-A9001-{tag}"))
        add(_mk("A9001", date(y, m, 18), "card_payment", "DR", 33.10, "card", f"DUP-A9001-{tag}"))
        add(_mk("A9001", date(y, m, 18), "card_payment", "DR", 33.10, "card", f"NDP-A9001-{tag}"))
        add(_mk("A9001", date(y, m, 19), "card_payment", "DR", 19.99, "card", f"PND-A9001-{tag}"))
        add(_mk("A9001", date(y, m, 19), "card_payment", "DR", 19.99, "card", f"PND-A9001-{tag}", status="pending"))
        add(_mk("A9001", me, "transfer_in", "CR", 400.0, "online", f"EOM-A9001-{tag}"))
        if ym in ("2023-09", "2025-02"):  # triplicate posting
            for _ in range(3):
                add(_mk("A9003", date(y, m, 11), "transfer_out", "DR", 210.0, "online", f"TRP-A9003-{tag}"))
    # mid-month opening in an anchor month, then activity
    add(_mk("A9006", date(2024, 3, 28), "transfer_out", "DR", 300.0, "online", "TRF-A9006-OPEN"))
    # account closure: final transfer out zeroes the ledger balance
    txns_a5 = [t for t in txns if t["account_id"] == "A9005" and is_ledger_impacting(t) and t["posting_date"] <= "2024-05-15"]
    bal = money(sum(signed_amount(t["amount"], t["direction"]) for t in txns_a5))
    add(_mk("A9005", date(2024, 5, 15), "transfer_out", "DR", bal, "online", "CLOSE-A9005"))
    fx = _fx(rng)
    missing = {"2023-04-30", "2024-08-31", "2025-10-31", "2022-12-31"}
    fx = [r for r in fx if not (r["currency"] == "CHF" and r["rate_date"] in missing)]
    data = _finalise(customers, accounts, txns, fx, rng, 0, tid_prefix="E")
    # deliberate month-end snapshot breaks (BNK-REC-01)
    for s in data["balance_snapshots"]:
        if (s["account_id"], s["snapshot_date"]) == ("A9003", "2024-08-31"):
            s["ledger_balance"] = money(s["ledger_balance"] + 10.0)
        if (s["account_id"], s["snapshot_date"]) == ("A9001", "2025-05-31"):
            s["ledger_balance"] = money(s["ledger_balance"] - 0.5)
        if (s["account_id"], s["snapshot_date"]) == ("A9002", "2023-04-30"):
            s["ledger_balance"] = money(s["ledger_balance"] + 25.0)
    data["stg_statement_lines"] = [
        {"line_id": f"L{i:05d}", "account_ref": a, "raw_value_date": dt, "raw_amount": amt, "raw_direction": dr}
        for i, (a, dt, amt, dr) in enumerate([
            ("A9001", "2024-02-29", "100.00", "CR"), ("A9001", "2023-02-29", "100.00", "CR"),
            ("A9001", "2024-03-05", "-12.50", "DR"), ("A9002", "2024-03-06", "45.10", " dr "),
            ("A9002", None, "45.10", "DR"), ("A9003", "05/03/2024", "70.00", "CR"),
            ("A9003", "2024-03-07", "1,250.00", "CR"), ("A9003", "2024-03-08", "12.5", "DR"),
            ("A9001", "2024-03-09", "12.505", "DR"), ("A9002", "2024-03-10", "80.00", "XX"),
            ("A9002", "2024-03-11", "80.00", None), ("A9001", "2024-3-5", "10.00", "CR"),
            ("A9003", "2024-03-12", "100", "cr"), ("A9001", "2024-02-30", "tbc", "CR"),
            ("A9003", "2025-01-15", None, "CR"), ("A9001", "2025-01-16", "999.99", "Dr"),
        ], start=1)]
    return _fixture(f"{DB_ID}__edge", "edge", data,
                    "Hand-crafted edge cases: same-month and cross-month reversals, pending holds, weekend/holiday "
                    "value dates (Easter, Christmas), duplicate and near-duplicate postings, missing CHF rates, "
                    "mid-month opening, closure, dormancy boundary, fee tariff change and mis-charges, snapshot breaks, "
                    "malformed statement lines.")


# ------------------------------------------------------------------------------ quality fixture
def _quality(seed: int) -> Fixture:
    rng = random.Random(seed)
    sim = _simulate(rng, 26, (0.5, 0.25, 0.1, 0.15), (0.7, 0.15, 0.1, 0.05), 3, cid_prefix="Q", aid_prefix="QA")
    txns = sim["txns"]
    # duplicate postings (positive controls) and negative controls, before the ledger is derived
    posted = [t for t in txns if t["status"] == "posted" and t["txn_type"] in ("card_payment", "transfer_out", "deposit")]
    picks = rng.sample(posted, 6)
    for k, t in enumerate(picks):
        copies = 2 if k == 0 else 1
        for _ in range(copies):
            c = _Txn(dict(t))
            c["status"] = "posted"
            txns.append(c)
    for t in rng.sample(posted, 3):  # same key except reference -> not a duplicate
        c = _Txn(dict(t))
        c["status"] = "posted"
        c["reference"] = t["reference"] + "-B"
        txns.append(c)
    for t in rng.sample(posted, 2):  # pending copy -> not a duplicate
        c = _Txn(dict(t))
        c["status"] = "pending"
        c["posting_date"] = None
        txns.append(c)
    fx = _fx(rng)
    fx = [r for r in fx if not (r["currency"] == "EUR" and r["quote_currency"] == "GBP" and r["rate_date"] == "2024-06-30")]
    data = _finalise(sim["customers"], sim["accounts"], txns, fx, rng, 60, tid_prefix="Q")
    tx = data["transactions"]
    accs = data["accounts"]
    custs = data["customers"]
    # ---- defects injected after derivation (positive controls) ----
    custs[3]["onboarding_date"] = None
    accs.append({"account_id": "QA99901", "customer_id": "Q9999", "product": "current_account", "currency": "GBP",
                 "open_date": "2023-05-02", "close_date": None, "status": "active"})  # orphan customer
    accs.append({"account_id": "QA99902", "customer_id": custs[0]["customer_id"], "product": "savings_account",
                 "currency": "EURO", "open_date": "2023-06-01", "close_date": None, "status": "active"})  # bad ccy
    accs.append({"account_id": "QA99903", "customer_id": custs[1]["customer_id"], "product": "current_account",
                 "currency": "GBP", "open_date": None, "close_date": None, "status": "active"})  # missing open date
    accs.append({"account_id": "QA99904", "customer_id": custs[2]["customer_id"], "product": "current_account",
                 "currency": "USD", "open_date": "2024-04-02", "close_date": "2024-02-01", "status": "closed"})  # close < open
    c_late = max(custs, key=lambda c: c["onboarding_date"] or "")
    accs.append({"account_id": "QA99905", "customer_id": c_late["customer_id"], "product": "savings_account",
                 "currency": "GBP", "open_date": "2019-03-01", "close_date": None, "status": "active"})  # before onboarding
    posted_rows = [r for r in tx if r["status"] == "posted" and r["txn_type"] in ("card_payment", "deposit", "transfer_in")]
    sel = rng.sample(posted_rows, 8)
    sel[0]["posting_date"] = None  # posted without posting date
    sel[1]["value_date"] = None  # missing value date
    sel[2]["amount"] = 0.0  # zero amount
    sel[3]["amount"] = -25.0  # negative amount
    for r in sel[4:8]:  # posted on the value date although it is a weekend -> roll-forward violation
        vd = D(r["value_date"])
        sat = vd + timedelta(days=(5 - vd.weekday()) % 7)
        r["value_date"] = iso(sat)
        r["posting_date"] = iso(sat)
    tx.append({"txn_id": "Q999901", "account_id": "QA99999", "value_date": "2024-07-10", "posting_date": "2024-07-10",
               "txn_type": "deposit", "direction": "CR", "amount": 150.0, "status": "posted", "reversal_of": None,
               "channel": "branch", "reference": "ORPHAN-1"})
    tx.append({"txn_id": "Q999902", "account_id": accs[0]["account_id"], "value_date": "2024-07-11",
               "posting_date": "2024-07-11", "txn_type": "reversal", "direction": "CR", "amount": 42.0, "status": "posted",
               "reversal_of": "Q888888", "channel": "system", "reference": "REV-MISSING"})
    # month-end snapshot breaks
    snaps = data["balance_snapshots"]
    for month in ("2023-04-30", "2024-03-31", "2024-08-31", "2025-05-31", "2025-10-31", "2022-12-31"):
        cands = [s for s in snaps if s["snapshot_date"] == month]
        if cands:
            s = rng.choice(cands)
            s["ledger_balance"] = money(s["ledger_balance"] + rng.choice((-1, 1)) * rng.choice((0.01, 5.0, 120.0, 1000.0)))
    lines = data["stg_statement_lines"]
    bad = [("2024-13-01", None, None), ("31/01/2024", None, None), (None, None, None), ("2023-02-29", None, None),
           (None, "1,045.20", None), (None, "unknown", None), (None, "-80.00", None), (None, "£12.00", None),
           (None, "12.345", None), (None, None, "C"), (None, None, "credit"), (None, None, "NULL-DIR")]
    for line, (bd, ba, bdir) in zip(rng.sample(lines, len(bad)), bad):
        if bd is not None or (ba is None and bdir is None):
            line["raw_value_date"] = bd
        if ba is not None:
            line["raw_amount"] = ba
        if bdir is not None:
            line["raw_direction"] = bdir if bdir != "NULL-DIR" else None
    tx.sort(key=lambda r: r["txn_id"])
    return _fixture(f"{DB_ID}__quality", "quality", data,
                    "Controlled defects with positive and negative controls: duplicate postings (and near-duplicates "
                    "that are not), orphan keys, invalid currency, missing dates, zero/negative amounts, weekend "
                    "postings, orphan reversal link, missing EUR->GBP rate, snapshot breaks, malformed feed lines.")


def build_fixtures(seed: int) -> list[Fixture]:
    return [
        _clean(f"{DB_ID}__clean_a", seed, 70, (0.55, 0.2, 0.1, 0.15), (0.65, 0.15, 0.12, 0.08), 3, 160,
               "Clean synthetic core-banking book A (larger, retail-heavy)."),
        _clean(f"{DB_ID}__clean_b", seed + 7919, 38, (0.3, 0.3, 0.25, 0.15), (0.5, 0.25, 0.15, 0.10), 2, 90,
               "Clean synthetic core-banking book B (smaller, business-heavy, more foreign-currency accounts)."),
        _edge(seed + 17),
        _quality(seed + 31),
    ]


# ================================================================================== templates
SIGNED = "CASE WHEN t.direction = 'CR' THEN t.amount ELSE -t.amount END"
CUST_TYPES_SQL = "('deposit', 'withdrawal', 'card_payment', 'transfer_in', 'transfer_out')"
CUST_TYPES_PY = "['deposit', 'withdrawal', 'card_payment', 'transfer_in', 'transfer_out']"
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")


def _period_label(start: str, end: str) -> str:
    s, e = D(start), D(end)
    if s.day == 1 and e == month_end(e):
        n = (e.year - s.year) * 12 + e.month - s.month + 1
        if n == 1:
            return f"{MONTHS[s.month - 1]} {s.year}"
        if n == 3 and s.month in (1, 4, 7, 10) and s.year == e.year:
            return f"Q{(s.month - 1) // 3 + 1} {s.year}"
        if n == 6 and s.month in (1, 7) and s.year == e.year:
            return f"H{1 if s.month == 1 else 2} {s.year}"
        if n == 12 and s.month == 1:
            return f"calendar year {s.year}"
    return f"the period {start} to {end}"


def _ctx(**kw: Any) -> dict[str, Any]:
    base = {"fiscal_year_start_month": 1, "extract_date": EXTRACT,
            "sign_convention": "amount is unsigned; CR adds to and DR subtracts from the customer balance",
            "period_basis": "posting_date"}
    base.update({k: v for k, v in kw.items() if v is not None})
    return base


def _idx(rows: list[dict], key: str) -> dict[str, dict]:
    return {r[key]: r for r in rows}


def _pd_between(colname: str, start: str, end: str, frame_: str = "transactions") -> str:
    return f"{frame_}['{colname}'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))"


# ---------------------------------------------------------------- T1 balance roll-forward breaks
def _t_recon(F: SpecFactory) -> None:
    params = [("2023-04", None, None), ("2024-03", None, None), ("2024-08", "currency", "EUR"),
              ("2024-09", "product", "business_current"), ("2025-05", None, None), ("2025-06", "segment", "retail"),
              ("2025-10", None, None), ("2022-12", "product", "premium_current")]
    cols = ["account_id", "opening_balance", "net_posted_movement", "reported_closing_balance", "difference"]
    for ym, fk, fv in params:
        ms = f"{ym}-01"
        me = iso(month_end(D(ms)))
        pme = iso(D(ms) - timedelta(days=1))
        if fk is None:
            cur_from, cur_where, filt, filt_s = "balance_snapshots s", "", "", ""
            py_filter = ""
        elif fk == "segment":
            cur_from = ("balance_snapshots s JOIN accounts a ON a.account_id = s.account_id "
                        "JOIN customers c ON c.customer_id = a.customer_id")
            cur_where = f" AND c.segment = '{fv}'"
            filt, filt_s = f" for accounts of customers in the {fv} segment", f", {fv} segment only"
            py_filter = ("cur = cur.merge(accounts[['account_id', 'customer_id']], on='account_id')"
                         ".merge(customers[['customer_id', 'segment']], on='customer_id')\n"
                         f"cur = cur[cur['segment'] == '{fv}']\n")
        else:
            cur_from = "balance_snapshots s JOIN accounts a ON a.account_id = s.account_id"
            cur_where = f" AND a.{fk} = '{fv}'"
            filt = f" for {fv} accounts" if fk == "product" else f" for accounts denominated in {fv}"
            filt_s = f", {fk}={fv}"
            py_filter = (f"cur = cur.merge(accounts[['account_id', '{fk}']], on='account_id')\n"
                         f"cur = cur[cur['{fk}'] == '{fv}']\n")
        sql = f"""
WITH cur AS (
  SELECT s.account_id, s.ledger_balance AS reported_closing_balance
  FROM {cur_from}
  WHERE s.snapshot_date = '{me}'{cur_where}
),
prev AS (
  SELECT account_id, ledger_balance AS opening_balance
  FROM balance_snapshots
  WHERE snapshot_date = '{pme}'
),
mov AS (
  SELECT t.account_id, SUM({SIGNED}) AS net_posted_movement
  FROM transactions t
  WHERE t.status IN ('posted', 'reversed') AND t.posting_date BETWEEN '{ms}' AND '{me}'
  GROUP BY t.account_id
),
rec AS (
  SELECT c.account_id, COALESCE(p.opening_balance, 0) AS opening_balance,
         COALESCE(m.net_posted_movement, 0) AS net_posted_movement, c.reported_closing_balance
  FROM cur c
  LEFT JOIN prev p ON p.account_id = c.account_id
  LEFT JOIN mov m ON m.account_id = c.account_id
)
SELECT account_id, opening_balance, net_posted_movement, reported_closing_balance,
       reported_closing_balance - (opening_balance + net_posted_movement) AS difference
FROM rec
WHERE ABS(reported_closing_balance - (opening_balance + net_posted_movement)) > 0.005"""
        pandas = f"""
import numpy as np
snap = balance_snapshots
cur = snap.loc[snap['snapshot_date'] == pd.Timestamp('{me}'), ['account_id', 'ledger_balance']]
{py_filter}cur = cur[['account_id', 'ledger_balance']].rename(columns={{'ledger_balance': 'reported_closing_balance'}})
prev = snap.loc[snap['snapshot_date'] == pd.Timestamp('{pme}'), ['account_id', 'ledger_balance']]
prev = prev.rename(columns={{'ledger_balance': 'opening_balance'}})
t = transactions[transactions['status'].isin(['posted', 'reversed'])
                 & {_pd_between('posting_date', ms, me)}].copy()
t['signed'] = np.where(t['direction'] == 'CR', t['amount'], -t['amount'])
mov = t.groupby('account_id', as_index=False)['signed'].sum().rename(columns={{'signed': 'net_posted_movement'}})
rec = cur.merge(prev, on='account_id', how='left').merge(mov, on='account_id', how='left')
rec['opening_balance'] = rec['opening_balance'].fillna(0.0)
rec['net_posted_movement'] = rec['net_posted_movement'].fillna(0.0)
rec['difference'] = rec['reported_closing_balance'] - (rec['opening_balance'] + rec['net_posted_movement'])
result = rec.loc[rec['difference'].abs() > 0.005,
                 ['account_id', 'opening_balance', 'net_posted_movement', 'reported_closing_balance', 'difference']]"""

        def oracle(t, me=me, pme=pme, ms=ms, fk=fk, fv=fv):
            accs, custs = _idx(t["accounts"], "account_id"), _idx(t["customers"], "customer_id")

            def keep(aid: str) -> bool:
                if fk is None:
                    return True
                a = accs.get(aid)
                if a is None:
                    return False
                if fk == "segment":
                    c = custs.get(a["customer_id"])
                    return c is not None and c["segment"] == fv
                return a[fk] == fv
            cur = {s["account_id"]: s["ledger_balance"] for s in t["balance_snapshots"]
                   if s["snapshot_date"] == me and keep(s["account_id"])}
            prev = {s["account_id"]: s["ledger_balance"] for s in t["balance_snapshots"] if s["snapshot_date"] == pme}
            mov: dict[str, float] = {}
            for r in t["transactions"]:
                if is_ledger_impacting(r) and ms <= r["posting_date"] <= me:
                    mov[r["account_id"]] = mov.get(r["account_id"], 0.0) + signed_amount(r["amount"], r["direction"])
            rows = []
            for aid, rep in cur.items():
                o, m = prev.get(aid, 0.0), mov.get(aid, 0.0)
                diff = rep - (o + m)
                if abs(diff) > 0.005:
                    rows.append([aid, o, m, rep, diff])
            return frame(cols, rows)
        lab = _period_label(ms, me)
        intents = {
            "formal": f"For month-end {me}, reconcile each account's balance snapshot{filt}: opening balance = the "
                      f"{pme} snapshot (0 if the account has none), plus the signed net of posted and reversed "
                      f"transactions with posting_date from {ms} to {me} (CR positive, DR negative). Return the accounts "
                      f"whose reported closing balance differs from opening plus movement by more than 0.005, with "
                      f"columns account_id, opening_balance, net_posted_movement, reported_closing_balance and "
                      f"difference (reported minus expected).",
            "conversational": f"Which accounts{filt} don't roll forward into the {me} snapshot? Use the {pme} snapshot "
                              f"as the opening (zero if there isn't one), add posted + reversed transactions posted "
                              f"between {ms} and {me} with CR adding and DR subtracting, and flag anything off by more "
                              f"than 0.005. I need account_id, opening_balance, net_posted_movement, "
                              f"reported_closing_balance, difference (reported − expected).",
            "abbreviated": f"Bal roll-fwd breaks @ {me}{filt_s}: open = {pme} snap (0 if none) + net ledger mvmt "
                           f"(status posted/reversed, posting_date {ms}..{me}, CR+/DR−) vs reported; |diff| > 0.005. "
                           f"Cols: account_id, opening_balance, net_posted_movement, reported_closing_balance, difference.",
            "business_terminology": f"Perform the month-end ledger roll-forward control for {me}{filt}: prior month-end "
                                    f"({pme}) ledger balance, nil for new accounts, plus net ledger postings dated {ms} "
                                    f"to {me} (posted and reversed items, credits less debits) must agree to the "
                                    f"reported closing balance. List the breaks beyond a 0.005 tolerance as account_id, "
                                    f"opening_balance, net_posted_movement, reported_closing_balance and difference "
                                    f"(reported less expected).",
            "ambiguous": f"Give me the roll-forward breaks for the reporting month{filt} — opening snapshot plus "
                         f"booked movements against the closing snapshot, beyond the standard tolerance — showing "
                         f"account_id, opening_balance, net_posted_movement, reported_closing_balance and difference.",
            "compound": f"Step 1: take each account's {pme} snapshot as its opening balance (0 when missing){filt}. "
                        f"Step 2: net its posted and reversed transactions posted from {ms} to {me}, credits positive "
                        f"and debits negative. Step 3: compare opening plus movement with the {me} snapshot and keep "
                        f"absolute differences above 0.005. Output account_id, opening_balance, net_posted_movement, "
                        f"reported_closing_balance, difference.",
        }
        must = [me, pme, ms, "0.005"] + ([fv] if fv else [])
        F.add("balance_rollforward_breaks", task_type="balance_reconciliation", category="reconciliation",
              difficulty="advanced", tables=["balance_snapshots", "transactions"] + (["accounts"] if fk else [])
              + (["customers"] if fk == "segment" else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["BNK-REC-01", "BNK-TXN-01", "BNK-TXN-02", "BNK-PER-01", "BNK-BAL-01"],
              grain=["account_id"], measures=cols[1:], must=must, ctx_tokens=[me, pme, ms, "0.005"],
              units="account currency", currency_basis="account currency",
              tags=["financial_edge_case", "reversals", "posting_date_vs_value_date"],
              context=_ctx(as_of_date=me, reporting_month={"label": lab, "start": ms, "end": me,
                                                           "previous_month_end": pme},
                           tolerance=0.005, definitions={"break": RULES["BNK-REC-01"]["definition"],
                                                         "booked movements": RULES["BNK-TXN-02"]["definition"]}),
              params={"month": ym, "filter": [fk, fv]})


# ---------------------------------------------------------------------------- T2 reversal pairing
def _t_reversals(F: SpecFactory) -> None:
    params = [("2024-01-01", "2024-03-31", "all", None), ("2024-03-01", "2024-04-30", "cross_month", None),
              ("2023-07-01", "2023-12-31", "product", "current_account"), ("2025-01-01", "2025-06-30", "currency", "EUR"),
              ("2022-01-01", "2022-12-31", "min_days", 7), ("2025-07-01", "2025-12-31", "all", None),
              ("2022-12-01", "2023-01-31", "cross_month", None)]
    cols = ["reversal_txn_id", "original_txn_id", "account_id", "original_posting_date", "reversal_posting_date",
            "amount", "days_to_reverse"]
    for start, end, mode, val in params:
        join, where, py, filt, filt_s = "", "", "", "", ""
        if mode == "cross_month":
            where = "\n  AND strftime('%Y-%m', r.posting_date) <> strftime('%Y-%m', o.posting_date)"
            py = "m = m[m['reversal_posting_date'].dt.to_period('M') != m['original_posting_date'].dt.to_period('M')]\n"
            filt = " where the reversal was posted in a later calendar month than the original"
            filt_s = ", cross-month only"
        elif mode in ("product", "currency"):
            join = "\nJOIN accounts a ON a.account_id = r.account_id"
            where = f"\n  AND a.{mode} = '{val}'"
            py = (f"m = m.merge(accounts[['account_id', '{mode}']], on='account_id')\n"
                  f"m = m[m['{mode}'] == '{val}']\n")
            filt = f" on {val} accounts" if mode == "product" else f" on accounts denominated in {val}"
            filt_s = f", {mode}={val}"
        elif mode == "min_days":
            where = f"\n  AND julianday(r.posting_date) - julianday(o.posting_date) >= {val}"
            py = f"m = m[m['days_to_reverse'] >= {val}]\n"
            filt = f" that took at least {val} days to reverse"
            filt_s = f", days_to_reverse >= {val}"
        sql = f"""
SELECT r.txn_id AS reversal_txn_id, o.txn_id AS original_txn_id, r.account_id,
       o.posting_date AS original_posting_date, r.posting_date AS reversal_posting_date, r.amount,
       CAST(julianday(r.posting_date) - julianday(o.posting_date) AS INTEGER) AS days_to_reverse
FROM transactions r
JOIN transactions o ON o.txn_id = r.reversal_of{join}
WHERE r.txn_type = 'reversal' AND r.status = 'posted'
  AND r.posting_date BETWEEN '{start}' AND '{end}'{where}"""
        pandas = f"""
rev = transactions[(transactions['txn_type'] == 'reversal') & (transactions['status'] == 'posted')
                   & {_pd_between('posting_date', start, end)}]
orig = transactions[['txn_id', 'posting_date']].rename(columns={{'txn_id': 'original_txn_id',
                                                               'posting_date': 'original_posting_date'}})
m = rev.merge(orig, left_on='reversal_of', right_on='original_txn_id', how='inner')
m = m.rename(columns={{'txn_id': 'reversal_txn_id', 'posting_date': 'reversal_posting_date'}})
m['days_to_reverse'] = (m['reversal_posting_date'] - m['original_posting_date']).dt.days
{py}result = m[['reversal_txn_id', 'original_txn_id', 'account_id', 'original_posting_date', 'reversal_posting_date',
           'amount', 'days_to_reverse']]"""

        def oracle(t, start=start, end=end, mode=mode, val=val):
            by_id = _idx(t["transactions"], "txn_id")
            accs = _idx(t["accounts"], "account_id")
            rows = []
            for r in t["transactions"]:
                if r["txn_type"] != "reversal" or r["status"] != "posted" or not r["posting_date"]:
                    continue
                if not (start <= r["posting_date"] <= end):
                    continue
                o = by_id.get(r["reversal_of"])
                if o is None or o["posting_date"] is None:
                    continue
                days = (D(r["posting_date"]) - D(o["posting_date"])).days
                if mode == "cross_month" and r["posting_date"][:7] == o["posting_date"][:7]:
                    continue
                if mode in ("product", "currency"):
                    a = accs.get(r["account_id"])
                    if a is None or a[mode] != val:
                        continue
                if mode == "min_days" and days < val:
                    continue
                rows.append([r["txn_id"], o["txn_id"], r["account_id"], o["posting_date"], r["posting_date"],
                             r["amount"], days])
            return frame(cols, rows)
        lab = _period_label(start, end)
        intents = {
            "formal": f"Pair every posted reversal entry (txn_type 'reversal') with the original transaction it "
                      f"reverses (reversal_of), for reversals with posting_date between {start} and {end}{filt}. "
                      f"Return reversal_txn_id, original_txn_id, account_id, original_posting_date, "
                      f"reversal_posting_date, amount and days_to_reverse (calendar days between the two posting dates).",
            "conversational": f"I'd like to see each reversal posted from {start} to {end}{filt} next to the "
                              f"transaction it undid — reversal_txn_id, original_txn_id, account_id, "
                              f"original_posting_date, reversal_posting_date, amount, and days_to_reverse as the "
                              f"number of calendar days between the postings.",
            "abbreviated": f"Reversal→original pairs, rev posting_date {start}..{end}{filt_s}, status posted. Cols: "
                           f"reversal_txn_id, original_txn_id, account_id, original_posting_date, "
                           f"reversal_posting_date, amount, days_to_reverse (cal days).",
            "business_terminology": f"Produce the reversal audit trail for reversal entries booked {start} to "
                                    f"{end}{filt}: link each reversal to its originating posting via reversal_of and "
                                    f"report reversal_txn_id, original_txn_id, account_id, original_posting_date, "
                                    f"reversal_posting_date, amount and days_to_reverse (calendar-day ageing between "
                                    f"the two ledger dates).",
            "ambiguous": f"List the reversals booked during {lab}{filt} against their originals: reversal_txn_id, "
                         f"original_txn_id, account_id, original_posting_date, reversal_posting_date, amount and "
                         f"days_to_reverse.",
            "compound": f"Filter the transactions to posted reversal entries whose posting_date falls in {start}–{end}, "
                        f"join each to its original through reversal_of{filt}, then compute days_to_reverse as the "
                        f"calendar-day gap between the original and reversal posting dates. Output reversal_txn_id, "
                        f"original_txn_id, account_id, original_posting_date, reversal_posting_date, amount, "
                        f"days_to_reverse.",
        }
        must = [start, end] + ([str(val)] if val is not None else [])
        F.add("reversal_pairing", task_type="reversal_pairing", category="joining", difficulty="intermediate",
              tables=["transactions"] + (["accounts"] if mode in ("product", "currency") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["BNK-REV-01", "BNK-PER-01"],
              grain=["reversal_txn_id"], measures=["amount", "days_to_reverse"], must=must, ctx_tokens=[start, end],
              units="account currency", currency_basis="account currency", tags=["financial_edge_case", "reversals"],
              context=_ctx(period={"label": lab, "start": start, "end": end},
                           definitions={"reversal": RULES["BNK-REV-01"]["definition"]}),
              params={"start": start, "end": end, "mode": mode, "value": val})


# ------------------------------------------------------------- T3 effective activity by dimension
def _t_activity(F: SpecFactory) -> None:
    params = [("GBP", "txn_type", "2024-01-01", "2024-03-31"), ("EUR", "channel", "2023-07-01", "2023-12-31"),
              ("USD", "product", "2025-01-01", "2025-12-31"), ("GBP", "channel", "2024-03-01", "2024-03-31"),
              ("CHF", "txn_type", "2022-10-01", "2022-12-31"), ("EUR", "txn_type", "2025-04-01", "2025-06-30"),
              ("GBP", "product", "2023-01-01", "2023-12-31")]
    cols_tail = ["credit_total", "debit_total", "net_amount"]
    for ccy, dim, start, end in params:
        cols = [dim] + cols_tail
        src = "a.product" if dim == "product" else f"t.{dim}"
        sql = f"""
SELECT {src} AS {dim},
       SUM(CASE WHEN t.direction = 'CR' THEN t.amount ELSE 0 END) AS credit_total,
       SUM(CASE WHEN t.direction = 'DR' THEN t.amount ELSE 0 END) AS debit_total,
       SUM({SIGNED}) AS net_amount
FROM transactions t
JOIN accounts a ON a.account_id = t.account_id
WHERE a.currency = '{ccy}' AND t.status = 'posted' AND t.txn_type <> 'reversal'
  AND t.posting_date BETWEEN '{start}' AND '{end}'
GROUP BY {src}"""
        pandas = f"""
import numpy as np
t = transactions[(transactions['status'] == 'posted') & (transactions['txn_type'] != 'reversal')
                 & {_pd_between('posting_date', start, end)}]
t = t.merge(accounts[['account_id', 'currency', 'product']], on='account_id', how='inner')
t = t[t['currency'] == '{ccy}'].copy()
t['credit'] = np.where(t['direction'] == 'CR', t['amount'], 0.0)
t['debit'] = np.where(t['direction'] == 'DR', t['amount'], 0.0)
result = t.groupby('{dim}', as_index=False).agg(credit_total=('credit', 'sum'), debit_total=('debit', 'sum'))
result['net_amount'] = result['credit_total'] - result['debit_total']"""

        def oracle(t, ccy=ccy, dim=dim, start=start, end=end, cols=cols):
            accs = _idx(t["accounts"], "account_id")
            g: dict[str, list[float]] = {}
            for r in t["transactions"]:
                a = accs.get(r["account_id"])
                if a is None or a["currency"] != ccy or not is_effective_activity(r):
                    continue
                if not (start <= r["posting_date"] <= end):
                    continue
                k = a["product"] if dim == "product" else r[dim]
                v = g.setdefault(k, [0.0, 0.0])
                v[0 if r["direction"] == "CR" else 1] += r["amount"]
            return frame(cols, [[k, c, d, c - d] for k, (c, d) in sorted(g.items())])
        lab = _period_label(start, end)
        dim_txt = {"txn_type": "transaction type", "channel": "channel", "product": "product"}[dim]
        intents = {
            "formal": f"For accounts denominated in {ccy}, summarise posted transactions with posting_date from {start} "
                      f"to {end} by {dim_txt}, excluding reversal entries (reversed originals carry status 'reversed' "
                      f"and are therefore excluded too). Return {dim}, credit_total (sum of CR amounts), debit_total "
                      f"(sum of DR amounts) and net_amount (credits minus debits), in {ccy}.",
            "conversational": f"For our {ccy} accounts, how much money went in and out between {start} and {end}, "
                              f"split by {dim_txt}? Only count posted items (no pending, no reversals or the "
                              f"transactions they cancelled). Give me {dim}, credit_total, debit_total and net_amount "
                              f"(credits minus debits).",
            "abbreviated": f"{ccy} accts, posting_date {start}..{end}, status=posted, excl reversal entries: by {dim} → "
                           f"{dim}, credit_total (CR), debit_total (DR), net_amount (CR−DR).",
            "business_terminology": f"Prepare the net-of-reversals activity analysis for the {ccy} book, booking dates "
                                    f"{start} to {end}, by {dim_txt}: {dim}, credit_total (gross credits), debit_total "
                                    f"(gross debits) and net_amount (net movement, credits less debits), counting "
                                    f"effective postings only.",
            "ambiguous": f"Show the {ccy} effective activity for {lab} by {dim_txt}: {dim}, credit_total, debit_total "
                         f"and net_amount.",
            "compound": f"Keep transactions on {ccy} accounts that are posted (not pending, not reversed) and are not "
                        f"reversal entries, with posting_date between {start} and {end}; then group by {dim} and "
                        f"return {dim}, credit_total, debit_total and net_amount = credit_total − debit_total.",
        }
        F.add("effective_activity_by_dimension", task_type="net_of_reversals_aggregation", category="aggregation",
              difficulty="basic", tables=["transactions", "accounts"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["BNK-TXN-01", "BNK-TXN-03", "BNK-PER-01"], grain=[dim], measures=cols_tail,
              must=[ccy, start, end, dim], ctx_tokens=[start, end], units=ccy, currency_basis=f"{ccy} (account currency)",
              tags=["reversals"], context=_ctx(period={"label": lab, "start": start, "end": end},
                                               definitions={"effective activity": RULES["BNK-TXN-03"]["definition"]}),
              params={"currency": ccy, "dim": dim, "start": start, "end": end})


# --------------------------------------------------- T4 activity in reporting currency (FX + missing)
def _fx_join(quote: str, date_expr: str, ccy_expr: str = "a.currency") -> str:
    return (f"LEFT JOIN fx_rates f ON f.currency = {ccy_expr} AND f.quote_currency = '{quote}'\n"
            f"     AND f.rate_date = date({date_expr}, 'start of month', '+1 month', '-1 day')")


def _rates(t: dict, quote: str) -> dict[tuple[str, str], float]:
    return {(r["rate_date"], r["currency"]): r["rate"] for r in t["fx_rates"] if r["quote_currency"] == quote}


def _dim_value(dim: str, a: dict, custs: dict) -> Any:
    if dim in ("segment", "home_region"):
        c = custs.get(a["customer_id"])
        return None if c is None else c[dim]
    return a[dim]


def _t_reporting_ccy(F: SpecFactory) -> None:
    params = [("GBP", "product", "net", "2024-01-01", "2024-03-31"), ("EUR", "segment", "inflow", "2023-04-01", "2023-06-30"),
              ("USD", "home_region", "outflow", "2024-07-01", "2024-09-30"), ("GBP", "segment", "net", "2025-10-01", "2025-12-31"),
              ("EUR", "currency", "net", "2022-10-01", "2022-12-31"), ("GBP", "home_region", "inflow", "2025-01-01", "2025-06-30"),
              ("USD", "product", "net", "2023-01-01", "2023-12-31")]
    for q, dim, meas, start, end in params:
        mcol = {"net": "net_amount", "inflow": "inflow_amount", "outflow": "outflow_amount"}[meas] + f"_{q.lower()}"
        cols = [dim, mcol, "excluded_txn_count"]
        dsrc = f"c.{dim}" if dim in ("segment", "home_region") else f"a.{dim}"
        cjoin = "\nJOIN customers c ON c.customer_id = a.customer_id" if dim in ("segment", "home_region") else ""
        amt = SIGNED if meas == "net" else "t.amount"
        dfilter = {"net": "", "inflow": " AND t.direction = 'CR'", "outflow": " AND t.direction = 'DR'"}[meas]
        sql = f"""
WITH tx AS (
  SELECT {dsrc} AS {dim}, {amt} AS amount_local,
         CASE WHEN a.currency = '{q}' THEN 1.0 ELSE f.rate END AS rate
  FROM transactions t
  JOIN accounts a ON a.account_id = t.account_id{cjoin}
  {_fx_join(q, 't.posting_date')}
  WHERE t.status = 'posted' AND t.txn_type <> 'reversal'
    AND t.posting_date BETWEEN '{start}' AND '{end}'{dfilter}
)
SELECT {dim}, SUM(amount_local * rate) AS {mcol},
       SUM(CASE WHEN rate IS NULL THEN 1 ELSE 0 END) AS excluded_txn_count
FROM tx
GROUP BY {dim}"""
        pd_c = ("t = t.merge(customers[['customer_id', 'segment', 'home_region']], on='customer_id', how='inner')\n"
                if dim in ("segment", "home_region") else "")
        pd_dir = {"net": "", "inflow": "t = t[t['direction'] == 'CR']\n", "outflow": "t = t[t['direction'] == 'DR']\n"}[meas]
        pd_amt = ("np.where(t['direction'] == 'CR', t['amount'], -t['amount'])" if meas == "net" else "t['amount']")
        pandas = f"""
import numpy as np
t = transactions[(transactions['status'] == 'posted') & (transactions['txn_type'] != 'reversal')
                 & {_pd_between('posting_date', start, end)}]
{pd_dir}t = t.merge(accounts[['account_id', 'customer_id', 'product', 'currency']], on='account_id', how='inner')
{pd_c}t['rate_date'] = t['posting_date'] + pd.offsets.MonthEnd(0)
fx = fx_rates.loc[fx_rates['quote_currency'] == '{q}', ['rate_date', 'currency', 'rate']]
t = t.merge(fx, on=['rate_date', 'currency'], how='left')
t.loc[t['currency'] == '{q}', 'rate'] = 1.0
t['converted'] = {pd_amt} * t['rate']
result = t.groupby('{dim}', as_index=False).agg(
    {mcol}=('converted', lambda s: s.sum(min_count=1)),
    excluded_txn_count=('rate', lambda s: int(s.isna().sum())))"""

        def oracle(t, q=q, dim=dim, meas=meas, start=start, end=end, cols=cols):
            accs, custs = _idx(t["accounts"], "account_id"), _idx(t["customers"], "customer_id")
            rates = _rates(t, q)
            g: dict[Any, list] = {}
            for r in t["transactions"]:
                if not is_effective_activity(r) or not (start <= r["posting_date"] <= end):
                    continue
                if meas == "inflow" and r["direction"] != "CR" or meas == "outflow" and r["direction"] != "DR":
                    continue
                a = accs.get(r["account_id"])
                if a is None:
                    continue
                if dim in ("segment", "home_region") and a["customer_id"] not in custs:
                    continue
                k = _dim_value(dim, a, custs)
                amt = signed_amount(r["amount"], r["direction"]) if meas == "net" else r["amount"]
                conv = fx_convert(amt, a["currency"], q, rates.get((iso(month_end(D(r["posting_date"]))), a["currency"])))
                v = g.setdefault(k, [None, 0])
                if conv is None:
                    v[1] += 1
                else:
                    v[0] = conv if v[0] is None else v[0] + conv
            return frame(cols, [[k, v[0], v[1]] for k, v in sorted(g.items())])
        lab = _period_label(start, end)
        mtxt = {"net": "net amount (credits positive, debits negative)", "inflow": "total credits (CR amounts)",
                "outflow": "total debits (DR amounts, reported as positive values)"}[meas]
        intents = {
            "formal": f"Report the {mtxt} of effective transactions (status 'posted', excluding reversal entries) with "
                      f"posting_date from {start} to {end}, converted to {q} at the month-end rate of the posting month "
                      f"(fx_rates.rate_date = month-end, quote_currency '{q}'; {q} accounts at 1.0), grouped by {dim}. "
                      f"Transactions without a rate must be excluded from the total, not treated as zero, and counted. "
                      f"Return {dim}, {mcol} and excluded_txn_count.",
            "conversational": f"Can you total up the {mtxt} for {start} to {end} by {dim}, in {q}? Use posted "
                              f"transactions only and leave out reversals. Convert with the month-end rate for the month "
                              f"each item was posted ({q} accounts don't need converting). If a rate is missing, don't "
                              f"zero it — skip it and tell me how many were skipped. Columns: {dim}, {mcol}, "
                              f"excluded_txn_count.",
            "abbreviated": f"{mtxt}, posted excl reversals, posting_date {start}..{end}, → {q} @ posting-month-end "
                           f"fx (same ccy = 1.0; no rate → excluded + counted, never 0). By {dim}: {dim}, {mcol}, "
                           f"excluded_txn_count.",
            "business_terminology": f"Prepare the {q} reporting-currency view of effective activity booked {start} to "
                                    f"{end} by {dim}: {mtxt}, translated at period-end (month-end) rates of the "
                                    f"booking month, with unconvertible items carved out and disclosed as a count. "
                                    f"Columns: {dim}, {mcol}, excluded_txn_count.",
            "ambiguous": f"What was the {mtxt} for {lab} by {dim} in reporting currency? Show {dim}, {mcol} and "
                         f"excluded_txn_count for items we couldn't translate.",
            "compound": f"Take posted, non-reversal transactions booked between {start} and {end}; attach each "
                        f"account's currency and the month-end {q} rate for the posting month (rate 1.0 for {q}); "
                        f"convert the amounts, and where no rate exists exclude the item and count it instead. Then "
                        f"group by {dim} and output {dim}, {mcol}, excluded_txn_count.",
        }
        F.add("reporting_currency_activity", task_type="fx_converted_aggregation", category="aggregation",
              difficulty="advanced", tables=["transactions", "accounts", "fx_rates"]
              + (["customers"] if dim in ("segment", "home_region") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["BNK-TXN-01", "BNK-TXN-03", "BNK-PER-01", "BNK-FX-01", "BNK-FX-02"], grain=[dim],
              measures=[mcol, "excluded_txn_count"], must=[q, start, end, dim], ctx_tokens=[q, start, end],
              units=q, currency_basis=f"{q} at posting-month-end rate", tags=["financial_edge_case", "fx", "missing_fx"],
              context=_ctx(reporting_currency=q, period={"label": lab, "start": start, "end": end},
                           definitions={"translation": RULES["BNK-FX-01"]["definition"],
                                        "missing rate": RULES["BNK-FX-02"]["definition"],
                                        "effective activity": RULES["BNK-TXN-03"]["definition"]}),
              params={"quote": q, "dim": dim, "measure": meas, "start": start, "end": end})


# ------------------------------------------------------------------- T5 unconvertible transactions
def _t_missing_fx(F: SpecFactory) -> None:
    params = [("GBP", "2023-04-01", "2023-06-30"), ("EUR", "2024-07-01", "2024-09-30"), ("USD", "2022-10-01", "2022-12-31"),
              ("GBP", "2025-10-01", "2025-12-31"), ("GBP", "2024-04-01", "2024-06-30"), ("EUR", "2023-01-01", "2023-12-31")]
    cols = ["txn_id", "account_id", "currency", "posting_date", "amount"]
    for q, start, end in params:
        sql = f"""
SELECT t.txn_id, t.account_id, a.currency, t.posting_date, t.amount
FROM transactions t
JOIN accounts a ON a.account_id = t.account_id
{_fx_join(q, 't.posting_date')}
WHERE t.status = 'posted' AND t.txn_type <> 'reversal'
  AND t.posting_date BETWEEN '{start}' AND '{end}'
  AND a.currency <> '{q}' AND f.rate IS NULL"""
        pandas = f"""
t = transactions[(transactions['status'] == 'posted') & (transactions['txn_type'] != 'reversal')
                 & {_pd_between('posting_date', start, end)}]
t = t.merge(accounts[['account_id', 'currency']], on='account_id', how='inner')
t = t[t['currency'] != '{q}'].copy()
t['rate_date'] = t['posting_date'] + pd.offsets.MonthEnd(0)
fx = fx_rates.loc[fx_rates['quote_currency'] == '{q}', ['rate_date', 'currency', 'rate']]
t = t.merge(fx, on=['rate_date', 'currency'], how='left')
result = t.loc[t['rate'].isna(), ['txn_id', 'account_id', 'currency', 'posting_date', 'amount']]"""

        def oracle(t, q=q, start=start, end=end):
            accs, rates = _idx(t["accounts"], "account_id"), _rates(t, q)
            rows = []
            for r in t["transactions"]:
                if not is_effective_activity(r) or not (start <= r["posting_date"] <= end):
                    continue
                a = accs.get(r["account_id"])
                if a is None or a["currency"] == q:
                    continue
                if (iso(month_end(D(r["posting_date"]))), a["currency"]) not in rates:
                    rows.append([r["txn_id"], r["account_id"], a["currency"], r["posting_date"], r["amount"]])
            return frame(cols, rows)
        lab = _period_label(start, end)
        intents = {
            "formal": f"List the effective transactions (status 'posted', not reversal entries) with posting_date "
                      f"from {start} to {end} that cannot be converted to {q} because fx_rates has no {q} rate for "
                      f"the account currency at the month-end of the posting month ({q} accounts never need a rate). "
                      f"Return txn_id, account_id, currency, posting_date and amount.",
            "conversational": f"Which posted transactions between {start} and {end} can't be translated into {q} "
                              f"because the month-end rate for their currency is missing? Ignore reversal entries and "
                              f"anything already in {q}. Show txn_id, account_id, currency, posting_date, amount.",
            "abbreviated": f"Unconvertible txns → {q}: posted, non-reversal, posting_date {start}..{end}, ccy ≠ {q}, no "
                           f"fx row at posting-month-end. Cols: txn_id, account_id, currency, posting_date, amount.",
            "business_terminology": f"Produce the FX exceptions list for {q} reporting over bookings dated {start} to "
                                    f"{end}: effective postings in foreign currency with no period-end translation "
                                    f"rate for their booking month, showing txn_id, account_id, currency, posting_date "
                                    f"and amount.",
            "ambiguous": f"Which of {lab}'s effective postings are missing a translation rate into reporting currency? "
                         f"Give txn_id, account_id, currency, posting_date and amount.",
            "compound": f"First restrict to posted, non-reversal transactions booked {start}–{end} on accounts not in "
                        f"{q}; next look up the {q} rate dated at the month-end of each posting month; finally return "
                        f"those with no rate as txn_id, account_id, currency, posting_date, amount.",
        }
        F.add("unconvertible_transactions", task_type="missing_fx_detection", category="validation",
              difficulty="intermediate", tables=["transactions", "accounts", "fx_rates"], sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["BNK-FX-01", "BNK-FX-02", "BNK-TXN-03", "BNK-PER-01"], grain=["txn_id"], measures=["amount"],
              must=[q, start, end], ctx_tokens=[q, start, end], units="account currency",
              currency_basis="account currency", tags=["financial_edge_case", "missing_fx", "fx"],
              context=_ctx(reporting_currency=q, period={"label": lab, "start": start, "end": end},
                           definitions={"missing rate": RULES["BNK-FX-02"]["definition"]}),
              params={"quote": q, "start": start, "end": end})


# ------------------------------------------------------------------------------ T6 dormant accounts
def _t_dormant(F: SpecFactory) -> None:
    params = [("2023-08-31", 6, None), ("2024-06-30", 12, None), ("2025-03-31", 6, "savings_account"),
              ("2025-12-31", 12, None), ("2024-12-31", 9, "current_account"), ("2023-12-31", 3, None),
              ("2025-06-30", 18, None)]
    cols = ["account_id", "customer_id", "product", "last_activity_date"]
    for asof, n, prod in params:
        cutoff = iso(add_months_clip(D(asof), -n))
        pwhere = f" AND a.product = '{prod}'" if prod else ""
        sql = f"""
SELECT a.account_id, a.customer_id, a.product, MAX(t.posting_date) AS last_activity_date
FROM accounts a
LEFT JOIN transactions t
  ON t.account_id = a.account_id AND t.status = 'posted'
 AND t.txn_type IN {CUST_TYPES_SQL}
 AND t.posting_date <= '{asof}'
WHERE a.open_date <= '{cutoff}' AND (a.close_date IS NULL OR a.close_date > '{asof}'){pwhere}
GROUP BY a.account_id, a.customer_id, a.product
HAVING MAX(t.posting_date) IS NULL OR MAX(t.posting_date) <= '{cutoff}'"""
        ppy = f" & (accounts['product'] == '{prod}')" if prod else ""
        pandas = f"""
act = transactions[(transactions['status'] == 'posted') & transactions['txn_type'].isin({CUST_TYPES_PY})
                   & (transactions['posting_date'] <= pd.Timestamp('{asof}'))]
last = act.groupby('account_id', as_index=False)['posting_date'].max()
last = last.rename(columns={{'posting_date': 'last_activity_date'}})
acc = accounts[(accounts['open_date'] <= pd.Timestamp('{cutoff}'))
               & (accounts['close_date'].isna() | (accounts['close_date'] > pd.Timestamp('{asof}'))){ppy}]
m = acc.merge(last, on='account_id', how='left')
m = m[m['last_activity_date'].isna() | (m['last_activity_date'] <= pd.Timestamp('{cutoff}'))]
result = m[['account_id', 'customer_id', 'product', 'last_activity_date']]"""

        def oracle(t, asof=asof, cutoff=cutoff, prod=prod):
            last: dict[str, str] = {}
            for r in t["transactions"]:
                if is_effective_activity(r) and r["txn_type"] in CUSTOMER_ACTIVITY_TYPES and r["posting_date"] <= asof:
                    if r["posting_date"] > last.get(r["account_id"], ""):
                        last[r["account_id"]] = r["posting_date"]
            rows = []
            for a in t["accounts"]:
                if a["open_date"] is None or a["open_date"] > cutoff:
                    continue
                if a["close_date"] is not None and a["close_date"] <= asof:
                    continue
                if prod and a["product"] != prod:
                    continue
                la = last.get(a["account_id"])
                if la is None or la <= cutoff:
                    rows.append([a["account_id"], a["customer_id"], a["product"], la])
            return frame(cols, rows)
        ptxt = f"{prod} " if prod else ""
        intents = {
            "formal": f"Identify {ptxt}accounts that are dormant as at {asof} using a {n}-month window: the account is "
                      f"open on {asof} (opened on or before {cutoff} and not closed on or before {asof}) and has no "
                      f"posted customer-initiated transaction (deposit, withdrawal, card_payment, transfer_in, "
                      f"transfer_out) with posting_date after {cutoff} and up to {asof}. Fees, interest and reversals "
                      f"do not count. Return account_id, customer_id, product and last_activity_date (latest qualifying "
                      f"posting_date on or before {asof}, null if none).",
            "conversational": f"Which {ptxt}accounts have gone quiet? As at {asof}, I want open accounts where the "
                              f"customer hasn't done anything themselves in the last {n} months — nothing posted after "
                              f"{cutoff} (fees and interest don't count, and accounts opened after {cutoff} are too new). "
                              f"Show account_id, customer_id, product and last_activity_date (blank if they never did "
                              f"anything).",
            "abbreviated": f"Dormant {ptxt}accts @ {asof}, {n}m window: open_date <= {cutoff}, not closed by {asof}, no "
                           f"posted cust-initiated txn (deposit/withdrawal/card_payment/transfer_in/transfer_out) with "
                           f"posting_date in ({cutoff}, {asof}]. Cols: account_id, customer_id, product, "
                           f"last_activity_date.",
            "business_terminology": f"Run the {n}-month dormancy screen at {asof}{' for ' + prod if prod else ''}: "
                                    f"live accounts with no customer-initiated activity booked since {cutoff} "
                                    f"(system fees, interest and reversal entries excluded; relationships opened after "
                                    f"{cutoff} are out of scope). Report account_id, customer_id, product and "
                                    f"last_activity_date.",
            "ambiguous": f"Which {ptxt}accounts are dormant at the reporting date under the standard {n}-month "
                         f"inactivity window? Give account_id, customer_id, product and last_activity_date.",
            "compound": f"Using a {n}-month dormancy window, compute for every {ptxt}account its last posted "
                        f"customer-initiated transaction (deposit, "
                        f"withdrawal, card_payment, transfer_in, transfer_out) on or before {asof}; keep accounts opened "
                        f"on or before {cutoff} and still open after {asof}; then return those whose last activity is on "
                        f"or before {cutoff} (or that never had any) as account_id, customer_id, product, "
                        f"last_activity_date.",
        }
        F.add("dormant_accounts", task_type="dormancy_screen", category="filtering", difficulty="intermediate",
              tables=["accounts", "transactions"], sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["BNK-DORM-01", "BNK-TXN-03"], grain=["account_id"],
              measures=["last_activity_date"], must=[asof, cutoff, str(n)] + ([prod] if prod else []),
              ctx_tokens=[asof, cutoff], tags=["financial_edge_case", "boundary_date"],
              context=_ctx(as_of_date=asof, dormancy_window_months=n, dormancy_cutoff=cutoff,
                           definitions={"dormant": RULES["BNK-DORM-01"]["definition"]}),
              params={"as_of": asof, "months": n, "product": prod})


# ------------------------------------------------------------------------ T7 customer net flows
def _t_customer_flows(F: SpecFactory) -> None:
    params = [("GBP", "2024-01-01", "2024-06-30", "segment", "retail", ">", 1000),
              ("GBP", "2023-01-01", "2023-12-31", "home_region", "London", "<", 0),
              ("EUR", "2024-01-01", "2024-12-31", None, None, ">", 0),
              ("GBP", "2025-01-01", "2025-09-30", "segment", "small_business", "<", -500),
              ("USD", "2022-07-01", "2023-06-30", None, None, ">", 5000),
              ("GBP", "2024-07-01", "2024-12-31", "kyc_risk_rating", "medium", ">", 0)]
    cols = ["customer_id", "segment", "inflow_total", "outflow_total", "net_flow"]
    for ccy, start, end, fk, fv, op, x in params:
        cw = f" AND c.{fk} = '{fv}'" if fk else ""
        sql = f"""
SELECT c.customer_id, c.segment,
       SUM(CASE WHEN t.direction = 'CR' THEN t.amount ELSE 0 END) AS inflow_total,
       SUM(CASE WHEN t.direction = 'DR' THEN t.amount ELSE 0 END) AS outflow_total,
       SUM({SIGNED}) AS net_flow
FROM customers c
JOIN accounts a ON a.customer_id = c.customer_id
JOIN transactions t ON t.account_id = a.account_id
WHERE a.currency = '{ccy}'{cw} AND t.status = 'posted' AND t.txn_type IN {CUST_TYPES_SQL}
  AND t.posting_date BETWEEN '{start}' AND '{end}'
GROUP BY c.customer_id, c.segment
HAVING SUM({SIGNED}) {op} {x}"""
        pc = f"\nc = c[c['{fk}'] == '{fv}']" if fk else ""
        pandas = f"""
import numpy as np
c = customers[['customer_id', 'segment', 'home_region', 'kyc_risk_rating']]{pc}
a = accounts.loc[accounts['currency'] == '{ccy}', ['account_id', 'customer_id']]
t = transactions[(transactions['status'] == 'posted') & transactions['txn_type'].isin({CUST_TYPES_PY})
                 & {_pd_between('posting_date', start, end)}]
m = t.merge(a, on='account_id').merge(c, on='customer_id')
m['inflow'] = np.where(m['direction'] == 'CR', m['amount'], 0.0)
m['outflow'] = np.where(m['direction'] == 'DR', m['amount'], 0.0)
g = m.groupby(['customer_id', 'segment'], as_index=False).agg(inflow_total=('inflow', 'sum'),
                                                              outflow_total=('outflow', 'sum'))
g['net_flow'] = g['inflow_total'] - g['outflow_total']
result = g[g['net_flow'] {op} {x}][['customer_id', 'segment', 'inflow_total', 'outflow_total', 'net_flow']]"""

        def oracle(t, ccy=ccy, start=start, end=end, fk=fk, fv=fv, op=op, x=x):
            custs, accs = _idx(t["customers"], "customer_id"), _idx(t["accounts"], "account_id")
            g: dict[str, list[float]] = {}
            for r in t["transactions"]:
                if not (is_effective_activity(r) and r["txn_type"] in CUSTOMER_ACTIVITY_TYPES):
                    continue
                if not (start <= r["posting_date"] <= end):
                    continue
                a = accs.get(r["account_id"])
                if a is None or a["currency"] != ccy or a["customer_id"] not in custs:
                    continue
                c = custs[a["customer_id"]]
                if fk and c[fk] != fv:
                    continue
                v = g.setdefault(c["customer_id"], [0.0, 0.0])
                v[0 if r["direction"] == "CR" else 1] += r["amount"]
            rows = []
            for cid, (i, o) in g.items():
                net = i - o
                if (net > x) if op == ">" else (net < x):
                    rows.append([cid, custs[cid]["segment"], i, o, net])
            return frame(cols, rows)
        who = f" with {fk} '{fv}'" if fk else ""
        cond = {">": f"net_flow greater than {x}", "<": f"net_flow below {x}"}[op]
        cond_c = {">": f"net inflow above {x}", "<": f"net flow under {x}"}[op]
        intents = {
            "formal": f"For customers{who}, compute customer-initiated flows (deposit, withdrawal, card_payment, "
                      f"transfer_in, transfer_out; status 'posted') on their {ccy} accounts with posting_date from "
                      f"{start} to {end}, joining customers, accounts and transactions. Return customer_id, segment, "
                      f"inflow_total (CR amounts), outflow_total (DR amounts) and net_flow (inflow minus outflow) for "
                      f"customers with {cond}.",
            "conversational": f"Looking only at {ccy} accounts and money the customers moved themselves (no fees, "
                              f"interest, pending or reversed items), which customers{who} had a {cond_c} between "
                              f"{start} and {end}? Show customer_id, segment, inflow_total, outflow_total and net_flow "
                              f"(in minus out).",
            "abbreviated": f"Cust net flows, {ccy} accts, posted cust-initiated txns, posting_date {start}..{end}"
                           f"{', ' + fk + '=' + fv if fk else ''}; keep {cond}. Cols: customer_id, segment, "
                           f"inflow_total, outflow_total, net_flow.",
            "business_terminology": f"Customer cash-flow analysis on the {ccy} deposit book for {start} to {end}"
                                    f"{', customers' + who if fk else ''}: gross customer-initiated inflows, outflows "
                                    f"and net flow per customer (posted items only), screening for {cond}. Columns: "
                                    f"customer_id, segment, inflow_total, outflow_total, net_flow.",
            "compound": f"Join customers{who} to their {ccy} accounts and those accounts' posted customer-initiated "
                        f"transactions booked between {start} and {end}; sum CR amounts as inflow_total and DR amounts "
                        f"as outflow_total per customer; derive net_flow = inflow_total − outflow_total and keep "
                        f"{cond}. Output customer_id, segment, inflow_total, outflow_total, net_flow.",
        }
        F.add("customer_net_flows", task_type="customer_flow_analysis", category="joining", difficulty="intermediate",
              tables=["customers", "accounts", "transactions"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["BNK-TXN-01", "BNK-TXN-03", "BNK-PER-01"],
              grain=["customer_id"], measures=cols[2:], must=[ccy, start, end, str(x)] + ([fv] if fv else []),
              units=ccy, currency_basis=f"{ccy} (account currency)", tags=["sign_convention"],
              context=_ctx(period={"start": start, "end": end, "label": _period_label(start, end)},
                           definitions={"customer-initiated": "txn_type in deposit, withdrawal, card_payment, "
                                        "transfer_in, transfer_out"}),
              params={"currency": ccy, "start": start, "end": end, "filter": [fk, fv], "op": op, "threshold": x})


# ---------------------------------------------------------------------------- T8 duplicate postings
def _t_duplicates(F: SpecFactory) -> None:
    params = [("2024-01-01", "2024-12-31", None), ("2022-01-01", "2023-12-31", None), ("2025-01-01", "2025-12-31", None),
              ("2023-07-01", "2023-12-31", "business_current"), ("2022-01-01", "2025-12-31", "current_account")]
    cols = ["account_id", "value_date", "direction", "amount", "reference", "duplicate_count", "excess_amount"]
    for start, end, prod in params:
        if prod:
            src = "transactions t JOIN accounts a ON a.account_id = t.account_id"
            pw, pf = f" AND a.product = '{prod}'", (f"t = t.merge(accounts[['account_id', 'product']], on='account_id')\n"
                                                    f"t = t[t['product'] == '{prod}']\n")
        else:
            src, pw, pf = "transactions t", "", ""
        sql = f"""
SELECT t.account_id, t.value_date, t.direction, t.amount, t.reference, COUNT(*) AS duplicate_count,
       (COUNT(*) - 1) * t.amount AS excess_amount
FROM {src}
WHERE t.status IN ('posted', 'reversed') AND t.posting_date IS NOT NULL AND t.txn_type <> 'reversal'
  AND t.value_date BETWEEN '{start}' AND '{end}'{pw}
GROUP BY t.account_id, t.value_date, t.direction, t.amount, t.reference
HAVING COUNT(*) > 1"""
        pandas = f"""
t = transactions[transactions['status'].isin(['posted', 'reversed']) & transactions['posting_date'].notna()
                 & (transactions['txn_type'] != 'reversal') & {_pd_between('value_date', start, end)}]
{pf}g = t.groupby(['account_id', 'value_date', 'direction', 'amount', 'reference'], as_index=False).size()
g = g[g['size'] > 1].rename(columns={{'size': 'duplicate_count'}})
g['excess_amount'] = (g['duplicate_count'] - 1) * g['amount']
result = g[['account_id', 'value_date', 'direction', 'amount', 'reference', 'duplicate_count', 'excess_amount']]"""

        def oracle(t, start=start, end=end, prod=prod):
            accs = _idx(t["accounts"], "account_id")
            g: dict[tuple, int] = {}
            for r in t["transactions"]:
                if not is_ledger_impacting(r) or r["txn_type"] == "reversal" or r["value_date"] is None:
                    continue
                if not (start <= r["value_date"] <= end):
                    continue
                if prod:
                    a = accs.get(r["account_id"])
                    if a is None or a["product"] != prod:
                        continue
                k = (r["account_id"], r["value_date"], r["direction"], r["amount"], r["reference"])
                g[k] = g.get(k, 0) + 1
            return frame(cols, [[*k, n, (n - 1) * k[3]] for k, n in g.items() if n > 1])
        ptxt = f" on {prod} accounts" if prod else ""
        intents = {
            "formal": f"Detect duplicate postings{ptxt} with value_date from {start} to {end}: groups of two or more "
                      f"ledger-impacting transactions (status 'posted' or 'reversed' with a posting_date, excluding "
                      f"reversal entries) sharing the same account_id, value_date, direction, amount and reference. "
                      f"Return account_id, value_date, direction, amount, reference, duplicate_count and excess_amount "
                      f"((duplicate_count − 1) × amount).",
            "conversational": f"Have we double-posted anything{ptxt}? Look at booked transactions (posted or reversed, "
                              f"not pending, no reversal entries) with value dates {start} to {end} and find repeats of "
                              f"the same account_id, value_date, direction, amount and reference. Show account_id, "
                              f"value_date, direction, amount, reference, duplicate_count and excess_amount (the extra "
                              f"copies times the amount).",
            "abbreviated": f"Dup postings{ptxt}, value_date {start}..{end}; key = (account_id, value_date, direction, "
                           f"amount, reference); booked only (posted/reversed, posting_date not null), excl reversal "
                           f"entries; count > 1. Cols: account_id, value_date, direction, amount, reference, "
                           f"duplicate_count, excess_amount = (n−1)·amount.",
            "business_terminology": f"Run the duplicate-posting control{ptxt} for value dates {start} to {end} on the "
                                    f"documented match key (account_id, value_date, direction, amount, reference) "
                                    f"over booked ledger entries; report each duplicate set with account_id, "
                                    f"value_date, direction, amount, reference, duplicate_count and excess_amount "
                                    f"(overstatement = surplus copies × amount).",
            "compound": f"Filter to booked, non-reversal transactions{ptxt} whose value_date is between {start} and "
                        f"{end}; group them by account_id, value_date, direction, amount and reference; keep groups "
                        f"with more than one row; output account_id, value_date, direction, amount, reference, "
                        f"duplicate_count and excess_amount = (duplicate_count − 1) × amount.",
        }
        F.add("duplicate_postings", task_type="duplicate_detection", category="validation", difficulty="intermediate",
              tables=["transactions"] + (["accounts"] if prod else []), sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["BNK-DUP-01", "BNK-TXN-02"], grain=["account_id", "value_date", "direction", "amount", "reference"],
              measures=["duplicate_count", "excess_amount"], must=[start, end] + ([prod] if prod else []),
              units="account currency", currency_basis="account currency",
              tags=["financial_edge_case", "duplicates"], context=_ctx(definitions={"duplicate": RULES["BNK-DUP-01"]["definition"]}),
              params={"start": start, "end": end, "product": prod})


# ------------------------------------------------------------------ T9 non-business-day value dates
def _t_holiday_posting(F: SpecFactory) -> None:
    params = [("2024-03-25", "2024-04-07", False), ("2022-12-19", "2023-01-08", False), ("2023-04-28", "2023-05-31", False),
              ("2025-08-01", "2025-08-31", False), ("2022-05-28", "2022-06-12", False), ("2024-01-01", "2024-12-31", True),
              ("2023-01-01", "2023-12-31", True)]
    cols = ["txn_id", "value_date", "posting_date", "expected_posting_date"]
    for start, end, mism in params:
        sql = f"""
SELECT t.txn_id, t.value_date, t.posting_date,
       (SELECT MIN(b.cal_date) FROM business_calendar b
         WHERE b.is_business_day = 1 AND b.cal_date >= t.value_date) AS expected_posting_date
FROM transactions t
JOIN business_calendar c ON c.cal_date = t.value_date
WHERE c.is_business_day = 0 AND t.status IN ('posted', 'reversed')
  AND t.value_date BETWEEN '{start}' AND '{end}'"""
        if mism:
            sql = f"SELECT * FROM ({sql.strip()}) x\nWHERE posting_date IS NULL OR posting_date <> expected_posting_date"
        pandas = f"""
cal = business_calendar
t = transactions[transactions['status'].isin(['posted', 'reversed']) & {_pd_between('value_date', start, end)}]
t = t[t['value_date'].isin(cal.loc[~cal['is_business_day'], 'cal_date'])].sort_values('value_date')
bd = cal.loc[cal['is_business_day'], ['cal_date']].sort_values('cal_date')
bd = bd.rename(columns={{'cal_date': 'expected_posting_date'}})
m = pd.merge_asof(t, bd, left_on='value_date', right_on='expected_posting_date', direction='forward')
{"m = m[m['posting_date'].isna() | (m['posting_date'] != m['expected_posting_date'])]" + chr(10) if mism else ""}result = m[['txn_id', 'value_date', 'posting_date', 'expected_posting_date']]"""

        def oracle(t, start=start, end=end, mism=mism):
            cal = {c["cal_date"]: c["is_business_day"] for c in t["business_calendar"]}
            bdays = sorted(d for d, b in cal.items() if b)
            rows = []
            for r in t["transactions"]:
                vd = r["value_date"]
                if r["status"] not in ("posted", "reversed") or vd is None or not (start <= vd <= end):
                    continue
                if cal.get(vd, True):
                    continue
                exp = next(d for d in bdays if d >= vd)
                if mism and r["posting_date"] == exp:
                    continue
                rows.append([r["txn_id"], vd, r["posting_date"], exp])
            return frame(cols, rows)
        extra = (" Keep only rows where posting_date is null or differs from expected_posting_date." if mism else "")
        extra_c = (" — only the ones where the actual posting date doesn't match (or is missing)" if mism else "")
        intents = {
            "formal": f"For booked transactions (status 'posted' or 'reversed') whose value_date between {start} and "
                      f"{end} falls on a non-business day per business_calendar, derive expected_posting_date as the "
                      f"first business day on or after the value_date.{extra} Return txn_id, value_date, posting_date "
                      f"and expected_posting_date.",
            "conversational": f"Some transactions have value dates on weekends or bank holidays. For the booked ones "
                              f"with value dates from {start} to {end}, work out when they should have posted (the next "
                              f"business day, or the same day if it's a business day){extra_c}. Show txn_id, value_date, "
                              f"posting_date, expected_posting_date.",
            "abbreviated": f"Non-business-day value dates {start}..{end}, status posted/reversed: expected_posting_date "
                           f"= first business day >= value_date (business_calendar).{' Mismatches only.' if mism else ''} "
                           f"Cols: txn_id, value_date, posting_date, expected_posting_date.",
            "business_terminology": f"Apply the following-business-day roll convention to booked items value-dated on "
                                    f"weekends or bank holidays between {start} and {end}"
                                    f"{', reporting exceptions only' if mism else ''}: txn_id, value_date, posting_date "
                                    f"and the expected_posting_date implied by the bank calendar.",
            "compound": f"Join booked transactions with value_date in {start}–{end} to the business calendar, keep those "
                        f"whose value_date is not a business day, look up the first business day on or after each "
                        f"value_date as expected_posting_date{', then keep only rows where the posting_date is null or different' if mism else ''}, "
                        f"and output txn_id, value_date, posting_date, expected_posting_date.",
        }
        F.add("non_business_day_postings", task_type="business_day_roll", category="calculation", difficulty="advanced",
              tables=["transactions", "business_calendar"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"), rules=["BNK-CAL-01"],
              grain=["txn_id"], measures=["expected_posting_date"], must=[start, end],
              tags=["financial_edge_case", "holiday_calendar"],
              context=_ctx(definitions={"roll convention": RULES["BNK-CAL-01"]["definition"]}),
              params={"start": start, "end": end, "mismatch_only": mism})


# ------------------------------------------------------------------ T10 month-end balances (semi-add.)
def _t_month_end_bal(F: SpecFactory) -> None:
    params = [("local", "GBP", "product", "2024-03-31"), ("local", "EUR", "segment", "2023-12-31"),
              ("fx", "GBP", "product", "2024-08-31"), ("fx", "EUR", "segment", "2023-04-30"),
              ("fx", "USD", "home_region", "2025-10-31"), ("fx", "GBP", "currency", "2022-12-31"),
              ("local", "USD", "product", "2025-06-30")]
    for mode, ccy, dim, me in params:
        dsrc = f"c.{dim}" if dim in ("segment", "home_region") else f"a.{dim}"
        cjoin = "\nJOIN customers c ON c.customer_id = a.customer_id" if dim in ("segment", "home_region") else ""
        pd_c = ("m = m.merge(customers[['customer_id', 'segment', 'home_region']], on='customer_id', how='inner')\n"
                if dim in ("segment", "home_region") else "")
        if mode == "local":
            cols = [dim, "account_count", "total_balance"]
            sql = f"""
SELECT {dsrc} AS {dim}, COUNT(*) AS account_count, SUM(s.ledger_balance) AS total_balance
FROM balance_snapshots s
JOIN accounts a ON a.account_id = s.account_id{cjoin}
WHERE s.snapshot_date = '{me}' AND a.currency = '{ccy}'
GROUP BY {dsrc}"""
            pandas = f"""
s = balance_snapshots[balance_snapshots['snapshot_date'] == pd.Timestamp('{me}')]
m = s.merge(accounts[['account_id', 'customer_id', 'product', 'currency']], on='account_id', how='inner')
m = m[m['currency'] == '{ccy}']
{pd_c}result = m.groupby('{dim}', as_index=False).agg(account_count=('account_id', 'count'),
                                             total_balance=('ledger_balance', 'sum'))"""
        else:
            mcol = f"total_balance_{ccy.lower()}"
            cols = [dim, mcol, "excluded_account_count"]
            sql = f"""
SELECT {dsrc} AS {dim},
       SUM(s.ledger_balance * CASE WHEN a.currency = '{ccy}' THEN 1.0 ELSE f.rate END) AS {mcol},
       SUM(CASE WHEN a.currency <> '{ccy}' AND f.rate IS NULL THEN 1 ELSE 0 END) AS excluded_account_count
FROM balance_snapshots s
JOIN accounts a ON a.account_id = s.account_id{cjoin}
LEFT JOIN fx_rates f ON f.rate_date = s.snapshot_date AND f.currency = a.currency AND f.quote_currency = '{ccy}'
WHERE s.snapshot_date = '{me}'
GROUP BY {dsrc}"""
            pandas = f"""
s = balance_snapshots[balance_snapshots['snapshot_date'] == pd.Timestamp('{me}')]
m = s.merge(accounts[['account_id', 'customer_id', 'product', 'currency']], on='account_id', how='inner')
{pd_c}fx = fx_rates.loc[fx_rates['quote_currency'] == '{ccy}', ['rate_date', 'currency', 'rate']]
m = m.merge(fx, left_on=['snapshot_date', 'currency'], right_on=['rate_date', 'currency'], how='left')
m.loc[m['currency'] == '{ccy}', 'rate'] = 1.0
m['converted'] = m['ledger_balance'] * m['rate']
result = m.groupby('{dim}', as_index=False).agg({mcol}=('converted', lambda x: x.sum(min_count=1)),
                                                excluded_account_count=('rate', lambda x: int(x.isna().sum())))"""

        def oracle(t, mode=mode, ccy=ccy, dim=dim, me=me, cols=cols):
            accs, custs = _idx(t["accounts"], "account_id"), _idx(t["customers"], "customer_id")
            rates = _rates(t, ccy)
            g: dict[Any, list] = {}
            for s in t["balance_snapshots"]:
                if s["snapshot_date"] != me:
                    continue
                a = accs.get(s["account_id"])
                if a is None or (dim in ("segment", "home_region") and a["customer_id"] not in custs):
                    continue
                k = _dim_value(dim, a, custs)
                if mode == "local":
                    if a["currency"] != ccy:
                        continue
                    v = g.setdefault(k, [0, 0.0])
                    v[0] += 1
                    v[1] += s["ledger_balance"]
                else:
                    conv = fx_convert(s["ledger_balance"], a["currency"], ccy, rates.get((me, a["currency"])))
                    v = g.setdefault(k, [None, 0])
                    if conv is None:
                        v[1] += 1
                    else:
                        v[0] = conv if v[0] is None else v[0] + conv
            return frame(cols, [[k, *v] for k, v in sorted(g.items())])
        if mode == "local":
            intents = {
                "formal": f"Using the month-end balance snapshots dated {me}, report for accounts denominated in {ccy} "
                          f"the number of accounts and the total ledger_balance by {dim}. Balances are semi-additive: "
                          f"sum across accounts at this single date only. Return {dim}, account_count and total_balance "
                          f"(in {ccy}).",
                "conversational": f"What did our {ccy} accounts hold at {me}? Break it down by {dim} with how many "
                                  f"accounts had a snapshot that day and their combined ledger balance — columns {dim}, "
                                  f"account_count, total_balance.",
                "abbreviated": f"{ccy} accts, snapshot_date = {me}: by {dim} → {dim}, account_count, total_balance "
                               f"(Σ ledger_balance, one date only).",
                "business_terminology": f"Point-in-time deposit balances for the {ccy} book as at {me} by {dim}: "
                                        f"{dim}, account_count and total_balance (sum of month-end ledger balances; no "
                                        f"aggregation across dates).",
                "ambiguous": f"Give the {ccy} month-end balance position by {dim} as at the reporting date: {dim}, "
                             f"account_count and total_balance.",
                "compound": f"Select the {me} balance snapshots, attach each account's currency and {dim}, keep {ccy} "
                            f"accounts, then group by {dim} and return {dim}, account_count, total_balance.",
            }
            must, ctx_t, units, basis = [me, ccy, dim], [me], ccy, f"{ccy} (account currency)"
            rules = ["BNK-BAL-01"]
        else:
            intents = {
                "formal": f"Translate the {me} month-end ledger balances of all accounts into {ccy} using the fx_rates "
                          f"row with rate_date {me} and quote_currency '{ccy}' ({ccy} accounts at 1.0) and total them by "
                          f"{dim}. Accounts whose currency has no rate are excluded from the total (never valued at 0) "
                          f"and counted. Return {dim}, {mcol} and excluded_account_count.",
                "conversational": f"Add up everyone's balance at {me} in {ccy}, split by {dim}. Convert with that "
                                  f"month-end's rate ({ccy} balances as they are); if a currency has no rate, leave those "
                                  f"accounts out and count them. Columns: {dim}, {mcol}, excluded_account_count.",
                "abbreviated": f"Σ ledger_balance @ {me} → {ccy} (fx rate_date {me}; same ccy 1.0; missing rate → "
                               f"excluded + counted) by {dim}: {dim}, {mcol}, excluded_account_count.",
                "business_terminology": f"Reporting-currency ({ccy}) balance sheet position at {me} by {dim}: "
                                        f"month-end balances translated at closing rates, untranslatable accounts "
                                        f"carved out and disclosed. Columns {dim}, {mcol}, excluded_account_count.",
                "ambiguous": f"What is the closing deposit position by {dim} at the reporting date in reporting "
                             f"currency? Show {dim}, {mcol} and excluded_account_count.",
                "compound": f"Take the {me} snapshots, join accounts for currency and {dim}, look up the {me} rate into "
                            f"{ccy} (1.0 for {ccy}), convert, exclude-and-count accounts without a rate, then group by "
                            f"{dim}: {dim}, {mcol}, excluded_account_count.",
            }
            must, ctx_t, units, basis = [me, ccy, dim], [me, ccy], ccy, f"{ccy} at snapshot-date rate"
            rules = ["BNK-BAL-01", "BNK-FX-01", "BNK-FX-02"]
        F.add("month_end_balance_position", task_type="semi_additive_balance", category="aggregation",
              difficulty="basic" if mode == "local" else "intermediate",
              tables=["balance_snapshots", "accounts"] + (["fx_rates"] if mode == "fx" else [])
              + (["customers"] if dim in ("segment", "home_region") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=rules, grain=[dim], measures=cols[1:], must=must,
              ctx_tokens=ctx_t, units=units, currency_basis=basis,
              tags=["semi_additive"] + (["financial_edge_case", "missing_fx", "fx"] if mode == "fx" else []),
              context=_ctx(as_of_date=me, reporting_currency=ccy if mode == "fx" else None,
                           definitions={"balance additivity": RULES["BNK-BAL-01"]["definition"]}),
              params={"mode": mode, "currency": ccy, "dim": dim, "as_of": me})


# ----------------------------------------------------------------------- T11 statement-feed loading
_FEED_SQL = """
WITH v AS (
  SELECT line_id, account_ref, raw_value_date, raw_amount, raw_direction,
         CASE
           WHEN raw_value_date IS NULL OR raw_value_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                OR date(raw_value_date) IS NOT raw_value_date THEN 'bad_date'
           WHEN raw_amount IS NULL OR raw_amount NOT GLOB '[0-9]*' OR raw_amount GLOB '*[^0-9.]*'
                OR raw_amount GLOB '*.*.*'
                OR (raw_amount GLOB '*.*' AND NOT (raw_amount GLOB '*.[0-9]' OR raw_amount GLOB '*.[0-9][0-9]'))
                THEN 'bad_amount'
           WHEN raw_direction IS NULL OR UPPER(TRIM(raw_direction)) NOT IN ('CR', 'DR') THEN 'bad_direction'
         END AS reason
  FROM stg_statement_lines
)"""
_FEED_PY = """
import numpy as np
s = stg_statement_lines.copy()
d = s['raw_value_date']
date_ok = (d.str.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}').fillna(False).astype(bool)
           & pd.to_datetime(d, format='%Y-%m-%d', errors='coerce').notna())
amt_ok = s['raw_amount'].str.fullmatch(r'[0-9]+(\\.[0-9]{1,2})?').fillna(False).astype(bool)
s['direction'] = s['raw_direction'].str.strip().str.upper()
dir_ok = s['direction'].isin(['CR', 'DR'])
s['reason'] = np.where(~date_ok, 'bad_date', np.where(~amt_ok, 'bad_amount', np.where(~dir_ok, 'bad_direction', 'valid')))
"""
_AMT_RE = re.compile(r"[0-9]+(\.[0-9]{1,2})?")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def feed_reason(line: dict) -> str | None:
    """BNK-LOAD-01 reason code for a staging line (None when valid)."""
    d = line["raw_value_date"]
    ok = d is not None and _DATE_RE.fullmatch(d) is not None
    if ok:
        try:
            datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            ok = False
    if not ok:
        return "bad_date"
    a = line["raw_amount"]
    if a is None or _AMT_RE.fullmatch(a) is None:
        return "bad_amount"
    r = line["raw_direction"]
    if r is None or r.strip().upper() not in ("CR", "DR"):
        return "bad_direction"
    return None


def _t_feed(F: SpecFactory) -> None:
    params = [("invalid", None), ("invalid_accounts", ("A9001", "A9003")), ("valid_totals", None),
              ("valid_totals_year", "2024"), ("reason_counts", None), ("parsed_account", "A9002")]
    for mode, val in params:
        if mode in ("invalid", "invalid_accounts"):
            cols = ["line_id", "reason"]
            accs_in = ", ".join(f"'{a}'" for a in val) if val else ""
            sql = _FEED_SQL + f"\nSELECT line_id, reason FROM v WHERE reason IS NOT NULL" + \
                (f" AND account_ref IN ({accs_in})" if val else "")
            pandas = _FEED_PY + ("s = s[s['account_ref'].isin([" + accs_in + "])]\n" if val else "") + \
                "result = s.loc[s['reason'] != 'valid', ['line_id', 'reason']]"
        elif mode in ("valid_totals", "valid_totals_year"):
            cols = ["account_ref", "valid_line_count", "net_amount"]
            yw = f" AND substr(raw_value_date, 1, 4) = '{val}'" if val else ""
            sql = _FEED_SQL + f"""
SELECT account_ref, COUNT(*) AS valid_line_count,
       SUM(CASE WHEN UPPER(TRIM(raw_direction)) = 'CR' THEN CAST(raw_amount AS REAL)
                ELSE -CAST(raw_amount AS REAL) END) AS net_amount
FROM v
WHERE reason IS NULL{yw}
GROUP BY account_ref"""
            pandas = _FEED_PY + "ok = s[s['reason'] == 'valid'].copy()\n" + \
                (f"ok = ok[ok['raw_value_date'].str.slice(0, 4) == '{val}']\n" if val else "") + \
                """ok['amount'] = ok['raw_amount'].astype(float)
ok['signed'] = np.where(ok['direction'] == 'CR', ok['amount'], -ok['amount'])
result = ok.groupby('account_ref', as_index=False).agg(valid_line_count=('line_id', 'count'),
                                                       net_amount=('signed', 'sum'))"""
        elif mode == "reason_counts":
            cols = ["reason", "line_count"]
            sql = _FEED_SQL + "\nSELECT reason, COUNT(*) AS line_count FROM v WHERE reason IS NOT NULL GROUP BY reason"
            pandas = _FEED_PY + ("bad = s[s['reason'] != 'valid']\n"
                                 "result = bad.groupby('reason', as_index=False).agg(line_count=('line_id', 'count'))")
        else:
            cols = ["line_id", "value_date", "signed_amount"]
            sql = _FEED_SQL + f"""
SELECT line_id, date(raw_value_date) AS value_date,
       CASE WHEN UPPER(TRIM(raw_direction)) = 'CR' THEN CAST(raw_amount AS REAL)
            ELSE -CAST(raw_amount AS REAL) END AS signed_amount
FROM v
WHERE reason IS NULL AND account_ref = '{val}'"""
            pandas = _FEED_PY + f"""ok = s[(s['reason'] == 'valid') & (s['account_ref'] == '{val}')].copy()
ok['value_date'] = pd.to_datetime(ok['raw_value_date'], format='%Y-%m-%d')
ok['signed_amount'] = np.where(ok['direction'] == 'CR', ok['raw_amount'].astype(float), -ok['raw_amount'].astype(float))
result = ok[['line_id', 'value_date', 'signed_amount']]"""

        def oracle(t, mode=mode, val=val, cols=cols):
            rows = []
            agg: dict[str, list] = {}
            for ln in t["stg_statement_lines"]:
                why = feed_reason(ln)
                if mode in ("invalid", "invalid_accounts"):
                    if why and (not val or ln["account_ref"] in val):
                        rows.append([ln["line_id"], why])
                elif mode == "reason_counts":
                    if why:
                        agg.setdefault(why, [0])[0] += 1
                elif why is None:
                    amt = float(ln["raw_amount"])
                    sgn = amt if ln["raw_direction"].strip().upper() == "CR" else -amt
                    if mode == "parsed_account":
                        if ln["account_ref"] == val:
                            rows.append([ln["line_id"], ln["raw_value_date"], sgn])
                    elif not val or ln["raw_value_date"][:4] == val:
                        v = agg.setdefault(ln["account_ref"], [0, 0.0])
                        v[0] += 1
                        v[1] += sgn
            if mode in ("reason_counts", "valid_totals", "valid_totals_year"):
                rows = [[k, *v] for k, v in sorted(agg.items())]
            return frame(cols, rows)
        rule_txt = ("a line is valid when raw_value_date is a real calendar date written YYYY-MM-DD, raw_amount is an "
                    "unsigned decimal with at most two decimal places (digits, optional point; no commas, signs or "
                    "symbols) and raw_direction, trimmed and upper-cased, is CR or DR")
        reason_txt = "the first failing check gives reason bad_date, then bad_amount, then bad_direction"
        if mode in ("invalid", "invalid_accounts"):
            scope = f" for account_ref {' and '.join(val)}" if val else ""
            intents = {
                "formal": f"Validate the raw statement feed (stg_statement_lines){scope}: {rule_txt}; {reason_txt}. "
                          f"Return line_id and reason for every invalid line.",
                "conversational": f"Which statement lines{scope} won't load? A line needs an ISO YYYY-MM-DD date that "
                                  f"actually exists, a plain unsigned amount with up to 2 decimals, and CR/DR as the "
                                  f"direction (case and spaces don't matter). Label each bad line with the first "
                                  f"problem — bad_date, bad_amount or bad_direction — and give me line_id, reason.",
                "abbreviated": f"Feed rejects{scope}: date YYYY-MM-DD & real; amount ~ [0-9]+(.[0-9]{{1,2}})?; "
                               f"UPPER(TRIM(dir)) in CR/DR; first fail → bad_date|bad_amount|bad_direction. "
                               f"Cols: line_id, reason.",
                "business_terminology": f"Produce the load-rejection report for the inbound statement file{scope}: "
                                        f"apply the feed validation rules (valid ISO value date, unsigned two-decimal "
                                        f"amount, CR/DR indicator after trimming and upper-casing) and assign the first "
                                        f"failed rule as bad_date, bad_amount or bad_direction. Columns: line_id, reason.",
                "compound": f"Check each staging line{scope} in order — first the value date (YYYY-MM-DD and a real "
                            f"date, else bad_date), then the amount (unsigned, at most 2 decimals, else bad_amount), "
                            f"then the trimmed upper-cased direction (CR/DR, else bad_direction) — and output line_id "
                            f"and reason for the lines that fail.",
            }
            must = list(val) if val else []
            measures = ["reason"]
        elif mode in ("valid_totals", "valid_totals_year"):
            scope = f" whose value date is in {val}" if val else ""
            intents = {
                "formal": f"Load the valid lines of stg_statement_lines{scope} ({rule_txt}), type raw_amount as a "
                          f"decimal and sign it by direction (CR positive, DR negative), and return per account_ref "
                          f"the valid_line_count and net_amount.",
                "conversational": f"From the raw statement feed, keep only the lines that pass validation (real ISO "
                                  f"date, plain unsigned amount with up to 2 decimals, CR/DR direction ignoring case and "
                                  f"spaces){scope}, and give me account_ref, valid_line_count and net_amount with credits "
                                  f"positive and debits negative.",
                "abbreviated": f"Valid feed lines{scope} (ISO real date; amt [0-9]+(.[0-9]{{1,2}})?; dir CR/DR after "
                               f"trim/upper) → per account_ref: account_ref, valid_line_count, net_amount (CR+, DR−).",
                "business_terminology": f"Summarise the accepted statement-feed records{scope} after applying the load "
                                        f"validation rules: account_ref, valid_line_count and net_amount (signed by the "
                                        f"credit/debit indicator).",
                "compound": f"Validate every staging line (date, then amount, then direction as per the feed rules), "
                            f"keep the valid ones{scope}, convert raw_amount to a number signed + for CR and − for DR, "
                            f"then group by account_ref and output account_ref, valid_line_count, net_amount.",
            }
            must = [val] if val else []
            measures = ["valid_line_count", "net_amount"]
        elif mode == "reason_counts":
            intents = {
                "formal": f"Profile the rejections in stg_statement_lines: {rule_txt}; {reason_txt}. Return reason and "
                          f"line_count for each reason that occurs.",
                "conversational": f"How many statement lines fail each validation check? Use the first failure per line "
                                  f"(bad date, then bad amount, then bad direction) and show reason and line_count.",
                "abbreviated": f"Feed reject counts by first failing check (bad_date > bad_amount > bad_direction; "
                               f"ISO real date, amt [0-9]+(.[0-9]{{1,2}})?, dir CR/DR trimmed/upper). Cols: reason, "
                               f"line_count.",
                "business_terminology": f"Give the rejection-reason breakdown for the inbound statement file under the "
                                        f"feed validation rules (first failed rule per record): reason, line_count.",
                "compound": f"Assign every staging line its first failing check (bad_date, bad_amount, bad_direction "
                            f"per the feed rules), drop valid lines, and count lines per reason: reason, line_count.",
            }
            must, measures = [], ["line_count"]
        else:
            intents = {
                "formal": f"Parse the valid statement-feed lines for account_ref {val} ({rule_txt}) and return "
                          f"line_id, value_date (as a date) and signed_amount (CR positive, DR negative).",
                "conversational": f"For account {val}, turn the raw feed into typed rows — only lines that pass the "
                                  f"checks (real ISO date, unsigned amount up to 2 decimals, CR/DR) — with line_id, "
                                  f"value_date as a date and signed_amount (credits +, debits −).",
                "abbreviated": f"Typed feed rows for account_ref {val}: valid only (ISO real date; amt "
                               f"[0-9]+(.[0-9]{{1,2}})?; dir CR/DR trim/upper). Cols: line_id, value_date, signed_amount.",
                "business_terminology": f"Stage-to-typed load of accepted statement records for account {val}: line_id, "
                                        f"value_date and signed_amount (credit/debit applied), rejecting records that "
                                        f"fail the feed validation rules.",
                "compound": f"Validate the staging lines, keep the valid ones with account_ref {val}, parse the date "
                            f"and the amount, apply the sign from the direction and output line_id, value_date, "
                            f"signed_amount.",
            }
            must, measures = [val], ["signed_amount"]
        F.add("statement_feed_loading", task_type="parse_and_validate", category="loading", difficulty="intermediate",
              tables=["stg_statement_lines"], sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge", "quality"), rules=["BNK-LOAD-01", "BNK-TXN-01"],
              grain=cols[:1], measures=measures, must=must, units="account currency" if "net_amount" in cols else None,
              tags=["financial_edge_case", "text_typing"],
              context=_ctx(definitions={"feed validation": RULES["BNK-LOAD-01"]["definition"]}),
              params={"mode": mode, "value": val})


# ---------------------------------------------------------------------------- T12 fee tariff check
def _t_fees(F: SpecFactory) -> None:
    params = [("2022-01-01", "2022-12-31", None), ("2024-01-01", "2024-03-31", "current_account"),
              ("2024-01-01", "2024-12-31", "savings_account"), ("2025-07-01", "2025-12-31", "premium_current"),
              ("2022-07-01", "2025-12-31", None), ("2024-01-01", "2024-01-31", None)]
    cols = ["txn_id", "account_id", "product", "posting_date", "charged_amount", "scheduled_amount"]
    for start, end, prod in params:
        pw = f" AND a.product = '{prod}'" if prod else ""
        sql = f"""
SELECT t.txn_id, t.account_id, a.product, t.posting_date, t.amount AS charged_amount,
       f.fee_amount AS scheduled_amount
FROM transactions t
JOIN accounts a ON a.account_id = t.account_id
LEFT JOIN fee_schedule f
  ON f.product = a.product AND f.currency = a.currency AND f.fee_type = 'monthly_maintenance'
 AND f.effective_from <= t.posting_date AND (f.effective_to IS NULL OR f.effective_to >= t.posting_date)
WHERE t.txn_type = 'fee' AND t.status = 'posted'
  AND t.posting_date BETWEEN '{start}' AND '{end}'{pw}
  AND (f.fee_amount IS NULL OR ABS(t.amount - f.fee_amount) > 0.005)"""
        ppy = f"\nfees = fees[fees['product'] == '{prod}']" if prod else ""
        pandas = f"""
t = transactions[(transactions['txn_type'] == 'fee') & (transactions['status'] == 'posted')
                 & {_pd_between('posting_date', start, end)}]
fees = t.merge(accounts[['account_id', 'product', 'currency']], on='account_id', how='inner'){ppy}
sched = fee_schedule[fee_schedule['fee_type'] == 'monthly_maintenance']
cand = fees.merge(sched, on=['product', 'currency'], how='inner')
ok = (cand['effective_from'] <= cand['posting_date']) & (cand['effective_to'].isna()
                                                        | (cand['effective_to'] >= cand['posting_date']))
fees = fees.merge(cand.loc[ok, ['txn_id', 'fee_amount']], on='txn_id', how='left')
bad = fees[fees['fee_amount'].isna() | ((fees['amount'] - fees['fee_amount']).abs() > 0.005)]
result = bad.rename(columns={{'amount': 'charged_amount', 'fee_amount': 'scheduled_amount'}})[
    ['txn_id', 'account_id', 'product', 'posting_date', 'charged_amount', 'scheduled_amount']]"""

        def oracle(t, start=start, end=end, prod=prod):
            accs = _idx(t["accounts"], "account_id")
            rows = []
            for r in t["transactions"]:
                if r["txn_type"] != "fee" or r["status"] != "posted" or not r["posting_date"]:
                    continue
                if not (start <= r["posting_date"] <= end):
                    continue
                a = accs.get(r["account_id"])
                if a is None or (prod and a["product"] != prod):
                    continue
                sched = None
                for f in t["fee_schedule"]:
                    if (f["product"] == a["product"] and f["currency"] == a["currency"]
                            and f["fee_type"] == "monthly_maintenance" and f["effective_from"] <= r["posting_date"]
                            and (f["effective_to"] is None or f["effective_to"] >= r["posting_date"])):
                        sched = f["fee_amount"]
                if sched is None or abs(r["amount"] - sched) > 0.005:
                    rows.append([r["txn_id"], r["account_id"], a["product"], r["posting_date"], r["amount"], sched])
            return frame(cols, rows)
        ptxt = f" on {prod} accounts" if prod else ""
        intents = {
            "formal": f"Check posted fee transactions{ptxt} with posting_date from {start} to {end} against the fee "
                      f"schedule: the applicable tariff is the monthly_maintenance row for the account's product and "
                      f"currency with effective_from <= posting_date <= effective_to (open-ended when effective_to is "
                      f"null). Return txn_id, account_id, product, posting_date, charged_amount and scheduled_amount for "
                      f"fees that differ from the tariff by more than 0.005 or have no tariff (scheduled_amount null).",
            "conversational": f"Did we charge the right monthly fees{ptxt} between {start} and {end}? Compare each "
                              f"posted fee with the tariff in force on its posting date for that product and currency, "
                              f"and show me the ones that are off by more than 0.005 — including fees on products that "
                              f"shouldn't have any. "
                              f"Columns: txn_id, account_id, product, posting_date, charged_amount, scheduled_amount.",
            "abbreviated": f"Fee tariff exceptions{ptxt}, posting_date {start}..{end}: posted txn_type=fee vs "
                           f"fee_schedule (product+currency, effective_from <= posting_date <= COALESCE(effective_to,"
                           f" ∞)); |diff| > 0.005 or no tariff. Cols: txn_id, account_id, product, posting_date, "
                           f"charged_amount, scheduled_amount.",
            "business_terminology": f"Run the fee-tariff assurance test{ptxt} for {start} to {end}: re-perform each "
                                    f"monthly maintenance charge against the effective-dated tariff for the product and "
                                    f"currency and report exceptions above 0.005 or charges with no applicable tariff as "
                                    f"txn_id, account_id, product, posting_date, charged_amount, scheduled_amount.",
            "compound": f"Select posted fee transactions{ptxt} booked {start}–{end}, join the account's product and "
                        f"currency, find the fee_schedule row effective on the posting date, then keep fees whose amount "
                        f"differs by more than 0.005 or that have no matching row; output txn_id, account_id, product, "
                        f"posting_date, charged_amount, scheduled_amount.",
        }
        F.add("fee_tariff_check", task_type="effective_dated_lookup", category="validation", difficulty="advanced",
              tables=["transactions", "accounts", "fee_schedule"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["BNK-FEE-01"],
              grain=["txn_id"], measures=["charged_amount", "scheduled_amount"], must=[start, end, "0.005"]
              + ([prod] if prod else []), units="account currency", currency_basis="account currency",
              tags=["financial_edge_case", "effective_dating"],
              context=_ctx(definitions={"fee tariff": RULES["BNK-FEE-01"]["definition"]}),
              params={"start": start, "end": end, "product": prod})


# ---------------------------------------------------------------------------- T13 data-quality profile
_DQ = {
    "orphan_customer": ("accounts whose customer_id is not in customers",
                        "SELECT 'orphan_customer' AS check_name, COUNT(*) AS failing_rows FROM accounts a "
                        "LEFT JOIN customers c ON c.customer_id = a.customer_id WHERE c.customer_id IS NULL",
                        "int((~accounts['customer_id'].isin(customers['customer_id'])).sum())"),
    "invalid_currency": ("accounts whose currency is not in currencies",
                         "SELECT 'invalid_currency', COUNT(*) FROM accounts "
                         "WHERE currency NOT IN (SELECT currency_code FROM currencies)",
                         "int((~accounts['currency'].isin(currencies['currency_code'])).sum())"),
    "missing_open_date": ("accounts with a null open_date",
                          "SELECT 'missing_open_date', COUNT(*) FROM accounts WHERE open_date IS NULL",
                          "int(accounts['open_date'].isna().sum())"),
    "close_before_open": ("accounts with close_date earlier than open_date",
                          "SELECT 'close_before_open', COUNT(*) FROM accounts WHERE close_date < open_date",
                          "int((accounts['close_date'] < accounts['open_date']).sum())"),
    "open_before_onboarding": ("accounts opened before their customer's onboarding_date",
                               "SELECT 'open_before_onboarding', COUNT(*) FROM accounts a "
                               "JOIN customers c ON c.customer_id = a.customer_id WHERE a.open_date < c.onboarding_date",
                               "int((ac['open_date'] < ac['onboarding_date']).sum())"),
    "missing_onboarding_date": ("customers with a null onboarding_date",
                                "SELECT 'missing_onboarding_date', COUNT(*) FROM customers WHERE onboarding_date IS NULL",
                                "int(customers['onboarding_date'].isna().sum())"),
    "orphan_account": ("transactions whose account_id is not in accounts",
                       "SELECT 'orphan_account', COUNT(*) FROM transactions t "
                       "LEFT JOIN accounts a ON a.account_id = t.account_id WHERE a.account_id IS NULL",
                       "int((~transactions['account_id'].isin(accounts['account_id'])).sum())"),
    "missing_value_date": ("transactions with a null value_date",
                           "SELECT 'missing_value_date', COUNT(*) FROM transactions WHERE value_date IS NULL",
                           "int(transactions['value_date'].isna().sum())"),
    "posted_without_posting_date": ("posted or reversed transactions with a null posting_date",
                                    "SELECT 'posted_without_posting_date', COUNT(*) FROM transactions "
                                    "WHERE status IN ('posted', 'reversed') AND posting_date IS NULL",
                                    "int((transactions['status'].isin(['posted', 'reversed']) "
                                    "& transactions['posting_date'].isna()).sum())"),
    "non_positive_amount": ("transactions with amount <= 0",
                            "SELECT 'non_positive_amount', COUNT(*) FROM transactions WHERE amount <= 0",
                            "int((transactions['amount'] <= 0).sum())"),
    "orphan_reversal_link": ("transactions whose reversal_of is not null and matches no txn_id",
                             "SELECT 'orphan_reversal_link', COUNT(*) FROM transactions t "
                             "LEFT JOIN transactions o ON o.txn_id = t.reversal_of "
                             "WHERE t.reversal_of IS NOT NULL AND o.txn_id IS NULL",
                             "int((transactions['reversal_of'].notna() "
                             "& ~transactions['reversal_of'].isin(transactions['txn_id'])).sum())"),
}


def _dq_count(t: dict, check: str) -> int:
    custs = _idx(t["customers"], "customer_id")
    accs = {a["account_id"] for a in t["accounts"]}
    txids = {r["txn_id"] for r in t["transactions"]}
    ccys = {c["currency_code"] for c in t["currencies"]}
    A, T = t["accounts"], t["transactions"]
    if check == "orphan_customer":
        return sum(a["customer_id"] not in custs for a in A)
    if check == "invalid_currency":
        return sum(a["currency"] not in ccys for a in A)
    if check == "missing_open_date":
        return sum(a["open_date"] is None for a in A)
    if check == "close_before_open":
        return sum(a["close_date"] is not None and a["open_date"] is not None and a["close_date"] < a["open_date"] for a in A)
    if check == "open_before_onboarding":
        n = 0
        for a in A:
            c = custs.get(a["customer_id"])
            if c and a["open_date"] and c["onboarding_date"] and a["open_date"] < c["onboarding_date"]:
                n += 1
        return n
    if check == "missing_onboarding_date":
        return sum(c["onboarding_date"] is None for c in t["customers"])
    if check == "orphan_account":
        return sum(r["account_id"] not in accs for r in T)
    if check == "missing_value_date":
        return sum(r["value_date"] is None for r in T)
    if check == "posted_without_posting_date":
        return sum(r["status"] in ("posted", "reversed") and r["posting_date"] is None for r in T)
    if check == "non_positive_amount":
        return sum(r["amount"] <= 0 for r in T)
    if check == "orphan_reversal_link":
        return sum(r["reversal_of"] is not None and r["reversal_of"] not in txids for r in T)
    raise KeyError(check)


def _t_dq(F: SpecFactory) -> None:
    sets = [
        ("accounts", ["orphan_customer", "invalid_currency", "missing_open_date", "close_before_open",
                      "open_before_onboarding"]),
        ("transactions", ["orphan_account", "missing_value_date", "posted_without_posting_date", "non_positive_amount",
                          "orphan_reversal_link"]),
        ("null_dates", ["missing_onboarding_date", "missing_open_date", "missing_value_date",
                        "posted_without_posting_date"]),
        ("referential", ["orphan_customer", "orphan_account", "invalid_currency", "orphan_reversal_link"]),
        ("chronology_validity", ["close_before_open", "open_before_onboarding", "non_positive_amount"]),
    ]
    cols = ["check_name", "failing_rows"]
    for name, checks in sets:
        sql = "\nUNION ALL\n".join(_DQ[c][1] for c in checks)
        needs_ac = "open_before_onboarding" in checks
        lines = []
        if needs_ac:
            lines.append("ac = accounts.merge(customers[['customer_id', 'onboarding_date']], on='customer_id', how='inner')")
        lines.append("rows = []")
        for c in checks:
            lines.append(f"rows.append(('{c}', {_DQ[c][2]}))")
        lines.append("result = pd.DataFrame(rows, columns=['check_name', 'failing_rows'])")
        pandas = "\n".join(lines)
        tables = sorted({"accounts"} | ({"customers"} if any(c in ("orphan_customer", "open_before_onboarding",
                                                                   "missing_onboarding_date") for c in checks) else set())
                        | ({"currencies"} if "invalid_currency" in checks else set())
                        | ({"transactions"} if any(c in ("orphan_account", "missing_value_date", "non_positive_amount",
                                                         "posted_without_posting_date", "orphan_reversal_link")
                                                   for c in checks) else set()))

        def oracle(t, checks=checks):
            return frame(cols, [[c, _dq_count(t, c)] for c in checks])
        listing = "; ".join(f"{c} = {_DQ[c][0]}" for c in checks)
        names = ", ".join(checks)
        intents = {
            "formal": f"Produce a data-quality profile with one row per check, in this order: {listing}. Return "
                      f"check_name and failing_rows (number of offending rows, 0 when clean).",
            "conversational": f"Run these data checks and tell me how many rows fail each one (zero is fine): {listing}. "
                              f"I want two columns, check_name and failing_rows, one row per check.",
            "abbreviated": f"DQ profile, 1 row/check ({names}); defs: {listing}. Cols: check_name, failing_rows.",
            "business_terminology": f"Prepare the data-quality scorecard for the deposit platform covering {listing}. "
                                    f"Report check_name and failing_rows for every control, including controls with "
                                    f"no exceptions.",
            "compound": f"Evaluate each control separately — {listing} — count the failing rows for each (keeping "
                        f"zero counts), and stack the results as check_name, failing_rows.",
        }
        F.add("data_quality_profile", task_type="dq_profiling", category="validation", difficulty="basic",
              tables=tables, sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "quality"), rules=["BNK-DQ-01"], grain=["check_name"],
              measures=["failing_rows"], must=checks, units="rows", tags=["financial_edge_case", "nulls", "orphans"],
              context=_ctx(definitions={"data-quality checks": RULES["BNK-DQ-01"]["definition"]}),
              params={"set": name, "checks": checks})


TEMPLATE_BUILDERS = (_t_recon, _t_reversals, _t_activity, _t_reporting_ccy, _t_missing_fx, _t_dormant,
                     _t_customer_flows, _t_duplicates, _t_holiday_posting, _t_month_end_bal, _t_feed, _t_fees, _t_dq)
_APPLIES = {
    "BNK-TXN-01": ["balance_rollforward_breaks", "effective_activity_by_dimension", "reporting_currency_activity",
                   "customer_net_flows", "statement_feed_loading"],
    "BNK-TXN-02": ["balance_rollforward_breaks", "duplicate_postings"],
    "BNK-TXN-03": ["effective_activity_by_dimension", "reporting_currency_activity", "unconvertible_transactions",
                   "dormant_accounts", "customer_net_flows"],
    "BNK-PER-01": ["balance_rollforward_breaks", "reversal_pairing", "effective_activity_by_dimension",
                   "reporting_currency_activity", "unconvertible_transactions", "customer_net_flows"],
    "BNK-REV-01": ["reversal_pairing"], "BNK-REC-01": ["balance_rollforward_breaks"],
    "BNK-BAL-01": ["balance_rollforward_breaks", "month_end_balance_position"],
    "BNK-FX-01": ["reporting_currency_activity", "unconvertible_transactions", "month_end_balance_position"],
    "BNK-FX-02": ["reporting_currency_activity", "unconvertible_transactions", "month_end_balance_position"],
    "BNK-DORM-01": ["dormant_accounts"], "BNK-DUP-01": ["duplicate_postings"], "BNK-CAL-01": ["non_business_day_postings"],
    "BNK-FEE-01": ["fee_tariff_check"], "BNK-LOAD-01": ["statement_feed_loading"], "BNK-DQ-01": ["data_quality_profile"],
}
for _rid, _tpls in _APPLIES.items():
    RULES[_rid]["applies_to"] = [f"syn.{DB_ID}.{x}" for x in _tpls]


def build_specs(fixtures: dict[str, Fixture], rng: random.Random) -> list:
    F = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, fixtures)
    for b in TEMPLATE_BUILDERS:
        b(F)
    return F.specs
