"""``gl_accounting`` – a double-entry general ledger (single functional currency, GBP).

Journal model: ``journal_headers`` (posting date, period, entry date, source manual / system /
adjustment / reversal, status posted / parked, external reference, reversal link) and
``journal_lines`` where **exactly one** of ``debit_amount`` / ``credit_amount`` is positive and every
clean journal balances to the cent. Chart of accounts with TEXT account codes, account type,
normal balance (contra accounts 1590 and 4090 carry the opposite side of their type), parent
header accounts that are not postable, cost centres, fiscal periods (fiscal year starts 1 April,
labelled by the year in which it ends) with open/closed status and close dates, and budgets by
period x account x cost centre.

Business flows (sales invoices and receipts, purchases and supplier payments, COGS, payroll, rent
allocations with cent rounding, monthly accruals reversed on day 1 of the next period, depreciation,
interest, quarterly VAT settlement, post-close audit adjustments, parked drafts) run from
2022-04-01 to 2025-03-31 (FY2023..FY2025). No year-end closing entries are posted, so income
statement balances accumulate from 2022-04-01.
"""
from __future__ import annotations

import datetime as dt
import random
from collections import defaultdict
from typing import Any

from ...tasks.fixtures import Fixture, Table
from ._retail_acc_common import (
    SpecFactory, add_days, cents, col_amount, col_attr, col_code, col_date, col_id, col_int, days_between,
    fiscal_period, fiscal_period_bounds, fiscal_quarter, fiscal_year, frame, iso, month_end, parse_date, r2,
)

DB_ID = "gl_accounting"
DOMAIN = "accounting"
DBCODE = "GLAC"
FY_START = 4
DATA_START, DATA_END = "2022-04-01", "2025-03-31"
EXTRACT = "2025-04-15"
FYS = (2023, 2024, 2025)
INV_LO, INV_HI = 4000.0, 40000.0  # net product-invoice size range (GBP, before scale/growth)
INV_AVG = (INV_LO + INV_HI) / 2

RULES: dict[str, dict[str, Any]] = {
    "ACC-001": {"term": "journal line model", "definition": "Each journal line carries exactly one positive amount: "
                "debit_amount > 0 and credit_amount = 0, or credit_amount > 0 and debit_amount = 0; negative amounts "
                "are invalid.", "applies_to": [], "source": "double-entry bookkeeping"},
    "ACC-002": {"term": "balanced journal", "definition": "For every journal SUM(debit_amount) = SUM(credit_amount), "
                "tested at cent precision: a journal is unbalanced when |SUM(debit) - SUM(credit)| >= 0.005 (floating "
                "point noise below half a cent is not an imbalance).", "applies_to": [], "source": "double-entry bookkeeping"},
    "ACC-003": {"term": "posted journals only", "definition": "Only journals with status = 'posted' enter balances, "
                "trial balances, P&L, budget actuals and the accounting equation; 'parked' journals are drafts.",
                "applies_to": [], "source": "GL posting policy (synthetic)"},
    "ACC-004": {"term": "account balance sign (account level)", "definition": "Debit-positive balance = SUM(debit) - "
                "SUM(credit). Reported in the account's normal-balance sign: normal_balance 'debit' -> debit - credit, "
                "'credit' -> credit - debit.", "applies_to": [], "source": "GL reporting policy"},
    "ACC-005": {"term": "stocks vs flows", "definition": "Balance-sheet balances (asset, liability, equity) are "
                "cumulative from inception (2022-04-01 opening journal) to the as-of date and semi-additive: they are "
                "summed across accounts at one date, never across dates. Income-statement amounts are flows for an "
                "explicit period. No year-end closing entries are posted, so cumulative trial balances include all "
                "income-statement activity since 2022-04-01.", "applies_to": [], "source": "GL reporting policy"},
    "ACC-006": {"term": "account-type natural sign", "definition": "Asset and expense types are debit-natured (amount = "
                "debit - credit); liability, equity and revenue types are credit-natured (amount = credit - debit). "
                "Contra accounts (1590 accumulated depreciation, 4090 sales returns) therefore reduce their type's "
                "total. Aggregations above account level use the type's natural sign.",
                "applies_to": [], "source": "GL reporting policy"},
    "ACC-007": {"term": "profit and loss", "definition": "Revenue = SUM(credit - debit) over revenue accounts (returns "
                "reduce it); expenses = SUM(debit - credit) over expense accounts; gross profit = revenue - cost of "
                "sales (pl_line 'cost_of_sales'); net profit = revenue - all expenses. Periods are assigned through "
                "journal_headers.period_id.", "applies_to": [], "source": "GL reporting policy"},
    "ACC-008": {"term": "budget variance", "definition": "Actual and budget are both in the account type's natural "
                "sign (ACC-006). Variance = actual - budget. Revenue: variance > 0 'favourable', < 0 'unfavourable'. "
                "Expense: variance > 0 'unfavourable', < 0 'favourable'. |variance| < 0.005 -> 'on_budget'. Keys with a "
                "budget but no actuals (actual 0) and actuals without a budget (budget 0) are both reported.",
                "applies_to": [], "source": "management accounting policy (synthetic)"},
    "ACC-009": {"term": "journal reversal", "definition": "A reversal journal (source 'reversal') names the original in "
                "reversal_of and mirrors its lines with debits and credits swapped. An original is fully reversed when, "
                "for every account, the net (debit - credit) of the original plus all its posted reversals is zero at "
                "cent precision. Reversals are expected in the period immediately after the original's period.",
                "applies_to": [], "source": "GL accrual policy (synthetic)"},
    "ACC-010": {"term": "period control", "definition": "posting_date must fall inside the journal's period "
                "(fiscal_periods.start_date..end_date). A posting is late when the period is closed and the journal's "
                "entry_date is after the period's closed_on date; days_late = entry_date - closed_on.",
                "applies_to": [], "source": "financial close controls (synthetic)"},
    "ACC-011": {"term": "duplicate journal key", "definition": "Posted journals with a non-null reference that share "
                "reference, posting_date and total debit are suspected duplicates.",
                "applies_to": [], "source": "GL controls (synthetic)"},
    "ACC-012": {"term": "account codes are text", "definition": "account_code is an identifier stored as TEXT; ranges "
                "and prefixes are string comparisons (e.g. account_code >= '6000' AND account_code < '7000'); codes "
                "are never cast to numbers, trimmed of meaning or lower-cased.", "applies_to": [], "source": "FinCodeSynth v2"},
    "ACC-013": {"term": "accounting equation", "definition": "At any date, for posted journals: assets = liabilities + "
                "equity + cumulative profit (revenue - expenses since inception, because nothing is closed to retained "
                "earnings). imbalance = assets - liabilities - equity - cumulative profit (0 for a balanced ledger).",
                "applies_to": [], "source": "double-entry bookkeeping"},
    "ACC-014": {"term": "GL fiscal calendar", "definition": "Fiscal year starts 1 April and is labelled by the calendar "
                "year in which it ends (FY2025 = 2024-04-01..2025-03-31); period P01 = April ... P12 = March; fiscal "
                "quarter = (period_number + 2) / 3 (integer division).", "applies_to": [], "source": "UK fiscal year"},
    "ACC-015": {"term": "posting controls", "definition": "Lines may be posted only to accounts that exist in the chart "
                "of accounts and have is_postable = 1 (header accounts are for roll-up only).",
                "applies_to": [], "source": "GL controls (synthetic)"},
}

BASE_CONTEXT = {
    "reporting_currency": "GBP",
    "fiscal_year_start_month": FY_START,
    "fiscal_year_label": "calendar year in which the fiscal year ends (FY2025 = 2024-04-01 to 2025-03-31); P01 = April",
    "functional_currency": "GBP (single-currency ledger)",
    "sign_convention": "account level: normal_balance side positive; type level: asset/expense debit-positive, "
                       "liability/equity/revenue credit-positive; variance = actual - budget",
    "closing_policy": "no year-end closing entries; income-statement balances accumulate since 2022-04-01",
    "extraction_date": EXTRACT,
    "data_window": f"{DATA_START} to {DATA_END}",
}

COA = [
    ("1000", "Assets", "asset", "debit", None, False, "balance_sheet", None),
    ("1010", "Cash at bank", "asset", "debit", "1000", True, "balance_sheet", None),
    ("1100", "Trade receivables", "asset", "debit", "1000", True, "balance_sheet", None),
    ("1200", "Inventory", "asset", "debit", "1000", True, "balance_sheet", None),
    ("1500", "Plant and equipment", "asset", "debit", "1000", True, "balance_sheet", None),
    ("1590", "Accumulated depreciation", "asset", "credit", "1000", True, "balance_sheet", None),
    ("2000", "Liabilities", "liability", "credit", None, False, "balance_sheet", None),
    ("2010", "Trade payables", "liability", "credit", "2000", True, "balance_sheet", None),
    ("2100", "Accruals", "liability", "credit", "2000", True, "balance_sheet", None),
    ("2200", "VAT control", "liability", "credit", "2000", True, "balance_sheet", None),
    ("2300", "Payroll liabilities", "liability", "credit", "2000", True, "balance_sheet", None),
    ("3000", "Equity", "equity", "credit", None, False, "balance_sheet", None),
    ("3010", "Share capital", "equity", "credit", "3000", True, "balance_sheet", None),
    ("3100", "Retained earnings", "equity", "credit", "3000", True, "balance_sheet", None),
    ("4000", "Revenue", "revenue", "credit", None, False, "income_statement", "revenue"),
    ("4010", "Product sales", "revenue", "credit", "4000", True, "income_statement", "revenue"),
    ("4020", "Service revenue", "revenue", "credit", "4000", True, "income_statement", "revenue"),
    ("4090", "Sales returns and allowances", "revenue", "debit", "4000", True, "income_statement", "revenue"),
    ("5000", "Cost of sales", "expense", "debit", None, False, "income_statement", "cost_of_sales"),
    ("5010", "Cost of goods sold", "expense", "debit", "5000", True, "income_statement", "cost_of_sales"),
    ("5020", "Freight inwards", "expense", "debit", "5000", True, "income_statement", "cost_of_sales"),
    ("6000", "Operating expenses", "expense", "debit", None, False, "income_statement", "operating_expense"),
    ("6010", "Salaries and wages", "expense", "debit", "6000", True, "income_statement", "operating_expense"),
    ("6020", "Rent and rates", "expense", "debit", "6000", True, "income_statement", "operating_expense"),
    ("6030", "Utilities", "expense", "debit", "6000", True, "income_statement", "operating_expense"),
    ("6040", "Marketing", "expense", "debit", "6000", True, "income_statement", "operating_expense"),
    ("6050", "Depreciation", "expense", "debit", "6000", True, "income_statement", "operating_expense"),
    ("6060", "Travel and subsistence", "expense", "debit", "6000", True, "income_statement", "operating_expense"),
    ("7000", "Finance costs", "expense", "debit", None, False, "income_statement", "finance_cost"),
    ("7010", "Interest expense", "expense", "debit", "7000", True, "income_statement", "finance_cost"),
    ("7020", "Bank charges", "expense", "debit", "7000", True, "income_statement", "finance_cost"),
]
TYPE_SIGN = {"asset": 1, "expense": 1, "liability": -1, "equity": -1, "revenue": -1}  # x (debit - credit)
CC_A = [("CC-100", "Sales North", "Sales", "North"), ("CC-110", "Sales South", "Sales", "South"),
        ("CC-200", "Operations", "Operations", "National"), ("CC-300", "Finance", "Finance", "National"),
        ("CC-400", "Technology", "Technology", "National"), ("CC-500", "People", "HR", "National"),
        ("CC-600", "Marketing", "Marketing", "National")]
CC_B = [("CC-100", "Sales UK", "Sales", "National"), ("CC-200", "Operations", "Operations", "National"),
        ("CC-300", "Finance and Admin", "Finance", "National"), ("CC-600", "Marketing", "Marketing", "National"),
        ("CC-700", "Online", "Sales", "National")]
CATEGORIES = ("opening", "sales_invoice", "customer_receipt", "credit_note", "purchase_invoice", "supplier_payment",
              "cogs", "payroll", "payroll_payment", "allocation", "accrual", "accrual_reversal", "depreciation",
              "interest", "bank_charges", "vat_settlement", "capex", "audit_adjustment", "expense_claim", "other")


# ======================================================================================== schema
def _tables() -> dict[str, Table]:
    coa = Table("chart_of_accounts", [
        col_id("account_code", "Account code (TEXT identifier, never numeric)", pk=True),
        col_attr("account_name", "Account name"),
        col_attr("account_type", "Account type", ("asset", "liability", "equity", "revenue", "expense")),
        col_attr("normal_balance", "Side on which the account normally carries its balance (contra accounts are "
                                   "opposite to their type)", ("debit", "credit")),
        col_id("parent_account_code", "Roll-up header account; NULL for top-level headers",
               fk="chart_of_accounts.account_code", nullable=True),
        col_attr("is_postable", "False for header (roll-up) accounts that must not receive lines", type_="boolean"),
        col_attr("statement", "Financial statement", ("balance_sheet", "income_statement")),
        col_attr("pl_line", "Income-statement line; NULL for balance-sheet accounts",
                 ("revenue", "cost_of_sales", "operating_expense", "finance_cost"), nullable=True),
    ], description="Chart of accounts.")
    cc = Table("cost_centres", [
        col_id("cost_centre_code", "Cost centre", pk=True),
        col_attr("cost_centre_name", "Name"),
        col_attr("department", "Owning department"),
        col_attr("region", "Region"),
    ], description="Cost centres (responsibility units).")
    fp = Table("fiscal_periods", [
        col_id("period_id", "Period identifier FYyyyy-Pnn", pk=True),
        col_int("fiscal_year", "Fiscal year (April start, labelled by end year)", additivity="attribute"),
        col_int("period_number", "1..12 (P01 = April)", additivity="attribute"),
        col_date("start_date", "First day of the period"),
        col_date("end_date", "Last day of the period"),
        col_attr("status", "open or closed for posting", ("open", "closed")),
        col_date("closed_on", "Date the period was closed; NULL while open", nullable=True),
    ], description="Accounting periods.")
    jh = Table("journal_headers", [
        col_id("journal_id", "Journal identifier", pk=True),
        col_id("period_id", "Accounting period the journal is posted to", fk="fiscal_periods.period_id"),
        col_date("posting_date", "Accounting (posting) date"),
        col_date("entry_date", "Date the journal was keyed/approved in the system"),
        col_attr("source", "Origin of the journal", ("manual", "system", "adjustment", "reversal")),
        col_attr("category", "Business category of the journal", CATEGORIES),
        col_attr("status", "posted (in the ledger) or parked (draft, not in balances)", ("posted", "parked")),
        col_code("reference", "External document reference (invoice, receipt, payroll run); may be NULL", nullable=True),
        col_attr("description", "Narrative"),
        col_id("reversal_of", "For reversal journals: the journal being reversed", fk="journal_headers.journal_id",
               nullable=True),
    ], description="Journal headers.")
    jl = Table("journal_lines", [
        col_id("journal_id", "Journal", fk="journal_headers.journal_id"),
        col_int("line_no", "Line number", additivity="identifier"),
        col_code("account_code", "Account (TEXT)", fk="chart_of_accounts.account_code"),
        col_id("cost_centre_code", "Cost centre; NULL on most balance-sheet lines", fk="cost_centres.cost_centre_code",
               nullable=True),
        col_amount("debit_amount", "Debit in GBP (>= 0; 0 when the line is a credit)", "GBP"),
        col_amount("credit_amount", "Credit in GBP (>= 0; 0 when the line is a debit)", "GBP"),
        col_attr("line_memo", "Line narrative", nullable=True),
    ], description="Journal lines: exactly one of debit_amount / credit_amount is positive.",
        primary_key=("journal_id", "line_no"))
    bud = Table("budgets", [
        col_id("period_id", "Period", fk="fiscal_periods.period_id"),
        col_code("account_code", "Income-statement account", fk="chart_of_accounts.account_code"),
        col_id("cost_centre_code", "Cost centre", fk="cost_centres.cost_centre_code"),
        col_amount("budget_amount", "Budget in GBP in the account type's natural sign (revenue positive = income, "
                                    "expense positive = cost)", "GBP"),
    ], description="Approved budget by period x account x cost centre.",
        primary_key=("period_id", "account_code", "cost_centre_code"))
    return {t.name: t for t in (coa, cc, fp, jh, jl, bud)}


def _coa_rows() -> list[dict[str, Any]]:
    return [{"account_code": c, "account_name": n, "account_type": t, "normal_balance": nb, "parent_account_code": p,
             "is_postable": post, "statement": st, "pl_line": pl} for c, n, t, nb, p, post, st, pl in COA]


def _period_id(d: str) -> str:
    return f"FY{fiscal_year(d, FY_START)}-P{fiscal_period(d, FY_START):02d}"


def _periods(rng: random.Random) -> list[dict[str, Any]]:
    rows = []
    for fy in FYS:
        for p in range(1, 13):
            lo, hi = fiscal_period_bounds(fy, p, FY_START)
            open_ = fy == 2025 and p >= 11
            rows.append({"period_id": f"FY{fy}-P{p:02d}", "fiscal_year": fy, "period_number": p, "start_date": lo,
                         "end_date": hi, "status": "open" if open_ else "closed",
                         "closed_on": None if open_ else add_days(hi, rng.randint(7, 12))})
    return rows


# ================================================================================ data generation
class _Ledger:
    def __init__(self, rng: random.Random, periods: list[dict], ccs: list[tuple], scale: float):
        self.rng = rng
        self.periods = {p["period_id"]: p for p in periods}
        self.ccs = [c[0] for c in ccs]
        self.sales_ccs = [c[0] for c in ccs if c[2] == "Sales"]
        self.scale = scale
        self.journals: list[dict[str, Any]] = []
        self.refno = defaultdict(int)

    def ref(self, prefix: str) -> str:
        self.refno[prefix] += 1
        return f"{prefix}-{self.refno[prefix]:05d}"

    def je(self, d: str, source: str, category: str, lines: list[tuple], desc: str, *, ref: str | None = None,
           status: str = "posted", entry: str | None = None, reversal_of: dict | None = None) -> dict:
        if entry is None:
            closed = self.periods[_period_id(d)]["closed_on"]
            lag = 0 if source == "system" else self.rng.randint(0, 3)
            entry = add_days(d, lag)
            if closed and entry > closed:
                entry = closed
        j = {"posting_date": d, "entry_date": min(entry, EXTRACT), "source": source, "category": category,
             "status": status, "reference": ref, "description": desc, "reversal_of": reversal_of,
             "lines": [(a, cc, r2(dr), r2(cr), memo) for a, cc, dr, cr, memo in lines]}
        self.journals.append(j)
        return j

    def reverse(self, orig: dict, d: str, *, status: str = "posted", amount_factor: float = 1.0) -> dict:
        lines = [(a, cc, r2(cr * amount_factor), r2(dr * amount_factor), f"Reversal: {memo or ''}".strip())
                 for a, cc, dr, cr, memo in orig["lines"]]
        return self.je(d, "reversal", "accrual_reversal", lines, f"Reversal of {orig['description']}",
                       ref=orig["reference"], status=status, reversal_of=orig)

    def day(self, y: int, m: int, lo: int = 1, hi: int | None = None) -> str:
        last = month_end(y, m).day
        return iso(dt.date(y, m, self.rng.randint(lo, min(hi or last, last))))

    def opening(self) -> None:
        s = self.scale
        self.je(DATA_START, "system", "opening", [
            ("1010", None, 250000 * s, 0, "Opening cash"), ("1100", None, 180000 * s, 0, "Opening receivables"),
            ("1200", None, 120000 * s, 0, "Opening inventory"), ("1500", None, 600000 * s, 0, "Opening PPE cost"),
            ("1590", None, 0, 150000 * s, "Opening accumulated depreciation"),
            ("2010", None, 0, 95000 * s, "Opening payables"), ("3010", None, 0, 500000 * s, "Share capital"),
            ("3100", None, 0, 405000 * s, "Retained earnings b/f")], "Opening balances FY2023", ref="OB-2022")

    def month(self, y: int, m: int, cfg: dict, vat_acc: list[float]) -> None:
        rng, s = self.rng, self.scale
        me = iso(month_end(y, m))
        years = days_between(DATA_START, me) / 365.25
        season = {12: 1.4, 11: 1.2, 1: 0.85, 2: 0.9}.get(m, 1.0)
        product_net = 0.0
        for _ in range(max(1, round(cfg["invoices"] * season))):
            d = self.day(y, m)
            net = r2(rng.uniform(INV_LO, INV_HI) * s * (1 + 0.05 * years))
            vat = r2(net * 0.2)
            cc = rng.choice(self.sales_ccs)
            ref = self.ref("SI")
            self.je(d, "system", "sales_invoice", [("1100", None, net + vat, 0, "Invoice"), ("4010", cc, 0, net, "Product sale"),
                                                    ("2200", None, 0, vat, "Output VAT")], f"Sales invoice {ref}", ref=ref)
            vat_acc[0] += vat
            product_net += net
            rd = add_days(d, rng.randint(14, 60))
            if rd <= DATA_END and rng.random() < 0.96:
                self.je(rd, "system", "customer_receipt", [("1010", None, net + vat, 0, "Receipt"),
                                                           ("1100", None, 0, net + vat, "Clear receivable")],
                        f"Receipt for {ref}", ref=self.ref("RC"))
        for _ in range(cfg["services"]):
            d = self.day(y, m)
            net = r2(rng.uniform(800, 6000) * s)
            vat = r2(net * 0.2)
            ref = self.ref("SV")
            self.je(d, "system", "sales_invoice", [("1100", None, net + vat, 0, "Invoice"),
                                                    ("4020", cfg["service_cc"], 0, net, "Service fee"),
                                                    ("2200", None, 0, vat, "Output VAT")], f"Service invoice {ref}", ref=ref)
            vat_acc[0] += vat
            rd = add_days(d, rng.randint(20, 45))
            if rd <= DATA_END:
                self.je(rd, "system", "customer_receipt", [("1010", None, net + vat, 0, "Receipt"),
                                                           ("1100", None, 0, net + vat, "Clear receivable")],
                        f"Receipt for {ref}", ref=self.ref("RC"))
        for _ in range(rng.choice([0, 1, 1, 2])):
            d = self.day(y, m)
            net = r2(rng.uniform(100, 1500) * s)
            vat = r2(net * 0.2)
            self.je(d, "manual", "credit_note", [("4090", rng.choice(self.sales_ccs), net, 0, "Return"),
                                                  ("2200", None, vat, 0, "VAT on return"),
                                                  ("1100", None, 0, net + vat, "Credit customer")],
                    "Customer credit note", ref=self.ref("CN"))
            vat_acc[0] -= vat
        cogs = r2(product_net * rng.uniform(0.55, 0.62))
        for k in range(4):
            d = self.day(y, m, 1, 20)
            net = r2(cogs / 4 * rng.uniform(0.85, 1.15))
            vat = r2(net * 0.2)
            ref = self.ref("PI")
            self.je(d, "system", "purchase_invoice", [("1200", None, net, 0, "Stock purchase"), ("2200", None, vat, 0, "Input VAT"),
                                                       ("2010", None, 0, net + vat, "Supplier")], f"Purchase invoice {ref}", ref=ref)
            vat_acc[0] -= vat
            pd_ = add_days(d, rng.randint(30, 45))
            if pd_ <= DATA_END:
                self.je(pd_, "system", "supplier_payment", [("2010", None, net + vat, 0, "Pay supplier"),
                                                             ("1010", None, 0, net + vat, "Bank")], f"Payment {ref}",
                        ref=self.ref("PY"))
        self.je(me, "system", "cogs", [("5010", "CC-200", cogs, 0, "COGS"), ("1200", None, 0, cogs, "Stock relief")],
                f"Cost of sales {y}-{m:02d}", ref=f"COGS-{y}{m:02d}")
        fr = r2(rng.uniform(300, 1200) * s)
        self.je(self.day(y, m), "manual", "purchase_invoice", [("5020", "CC-200", fr, 0, "Freight"),
                                                                ("2010", None, 0, fr, "Carrier")], "Freight inwards",
                ref=self.ref("PI"))
        pay_day = iso(dt.date(y, m, 25))
        pl = [("6010", cc, r2(lvl * s * (1 + 0.04 * int(years))), 0, "Salaries") for cc, lvl in cfg["salaries"]]
        tot = r2(sum(x[2] for x in pl))
        self.je(pay_day, "system", "payroll", pl + [("2300", None, 0, tot, "Net pay and deductions")],
                f"Payroll {y}-{m:02d}", ref=f"PAYRUN-{y}{m:02d}")
        self.je(pay_day, "system", "payroll_payment", [("2300", None, tot, 0, "Clear payroll"), ("1010", None, 0, tot, "Bank")],
                f"Payroll payment {y}-{m:02d}", ref=f"PAYBACS-{y}{m:02d}")
        rent = r2(cfg["rent"] * s)
        ccs = cfg["rent_ccs"]
        share = int(cents(rent) // len(ccs))
        parts = [share] * (len(ccs) - 1) + [cents(rent) - share * (len(ccs) - 1)]
        self.je(iso(dt.date(y, m, 1)), "manual", "allocation",
                [("6020", cc, c / 100, 0, "Rent allocation") for cc, c in zip(ccs, parts)] + [("1010", None, 0, rent, "Rent paid")],
                f"Rent {y}-{m:02d} allocated", ref=f"RENT-{y}{m:02d}")
        est = r2(rng.uniform(1800, 2600) * s)
        acc = self.je(me, "adjustment", "accrual", [("6030", "CC-200", est, 0, "Utilities accrual"),
                                                    ("2100", None, 0, est, "Accrued utilities")],
                      f"Accrual utilities {y}-{m:02d}", ref=f"ACR-{y}{m:02d}-UTIL",
                      entry=add_days(me, rng.randint(1, 5)))
        nxt = add_days(me, 1)
        if nxt <= DATA_END:
            if rng.random() > cfg["forget_reversal"]:
                self.reverse(acc, nxt)
            actual = r2(est * rng.uniform(0.95, 1.05))
            vat = r2(actual * 0.2)
            nd = add_days(nxt, rng.randint(9, 19))
            if nd <= DATA_END:
                self.je(nd, "system", "purchase_invoice", [("6030", "CC-200", actual, 0, "Utilities bill"),
                                                            ("2200", None, vat, 0, "Input VAT"),
                                                            ("2010", None, 0, actual + vat, "Utility supplier")],
                        "Utilities invoice", ref=self.ref("PI"))
                vat_acc[0] -= vat
        for _ in range(rng.choice([1, 2, 3])):
            net = r2(rng.uniform(800, 4000) * s)
            vat = r2(net * 0.2)
            self.je(self.day(y, m), "manual", "purchase_invoice", [("6040", cfg["mkt_cc"], net, 0, "Campaign"),
                                                                    ("2200", None, vat, 0, "Input VAT"),
                                                                    ("2010", None, 0, net + vat, "Agency")],
                    "Marketing invoice", ref=self.ref("PI"))
            vat_acc[0] -= vat
        for _ in range(rng.choice([2, 3, 4])):
            amt = r2(rng.uniform(40, 900) * s)
            self.je(self.day(y, m), "manual", "expense_claim", [("6060", rng.choice(self.ccs), amt, 0, "Travel claim"),
                                                                 ("1010", None, 0, amt, "Reimbursed")], "Expense claim",
                    ref=self.ref("EXP"), status="parked" if rng.random() < 0.04 else "posted")
        dep = r2(10000 * s)
        self.je(me, "adjustment", "depreciation", [("6050", cfg["dep_cc"], dep, 0, "Depreciation"),
                                                   ("1590", None, 0, dep, "Accumulated depreciation")],
                f"Depreciation {y}-{m:02d}", ref=f"DEP-{y}{m:02d}", entry=add_days(me, rng.randint(1, 4)))
        bc = r2(rng.uniform(80, 220))
        self.je(me, "system", "bank_charges", [("7020", cfg["dep_cc"], bc, 0, "Bank charges"), ("1010", None, 0, bc, "Bank")],
                "Bank charges", ref=f"BANK-{y}{m:02d}")
        if fiscal_period(me, FY_START) % 3 == 0:
            it = r2(rng.uniform(2500, 4000) * s)
            self.je(me, "system", "interest", [("7010", cfg["dep_cc"], it, 0, "Loan interest"), ("1010", None, 0, it, "Bank")],
                    "Quarterly interest", ref=f"INT-{y}{m:02d}")
            vd = add_days(me, 7)
            bal = r2(vat_acc[0])
            if vd <= DATA_END and abs(bal) >= 0.01:
                lines = ([("2200", None, bal, 0, "VAT return"), ("1010", None, 0, bal, "HMRC")] if bal > 0 else
                         [("1010", None, -bal, 0, "VAT refund"), ("2200", None, 0, -bal, "HMRC")])
                self.je(vd, "system", "vat_settlement", lines, "Quarterly VAT settlement", ref=f"VAT-{y}{m:02d}")
                vat_acc[0] = 0.0
        if m in cfg["capex_months"]:
            cap = r2(rng.uniform(20000, 60000) * s)
            self.je(self.day(y, m), "manual", "capex", [("1500", None, cap, 0, "Equipment"), ("2010", None, 0, cap, "Supplier")],
                    "Capital purchase", ref=self.ref("PI"))

    def late_adjustments(self, n: int) -> None:
        closed = sorted((p for p in self.periods.values() if p["status"] == "closed"), key=lambda p: p["period_id"])
        for p in self.rng.sample(closed, n):
            amt = r2(self.rng.uniform(200, 3000) * self.scale)
            self.je(p["end_date"], "adjustment", "audit_adjustment", [("6060", "CC-300", amt, 0, "Audit adjustment"),
                                                                       ("2100", None, 0, amt, "Accrue")],
                    "Post-close audit adjustment", ref=f"AUD-{p['period_id']}",
                    entry=add_days(p["closed_on"], self.rng.randint(2, 20)))

    def run(self, cfg: dict) -> None:
        self.opening()
        vat_acc = [0.0]
        d = parse_date(DATA_START)
        while iso(d) <= DATA_END:
            self.month(d.year, d.month, cfg, vat_acc)
            d = dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        self.late_adjustments(cfg["late"])

    def finalise(self) -> tuple[list[dict], list[dict]]:
        order = sorted(range(len(self.journals)), key=lambda i: (self.journals[i]["posting_date"], i))
        ids: dict[int, str] = {}
        seq: dict[int, int] = defaultdict(int)
        for i in order:
            j = self.journals[i]
            if j.get("journal_id"):
                ids[id(j)] = j["journal_id"]
                continue
            fy = fiscal_year(j["posting_date"], FY_START)
            seq[fy] += 1
            ids[id(j)] = f"JE{fy}-{seq[fy]:06d}"
        headers, lines = [], []
        for i in order:
            j = self.journals[i]
            jid = ids[id(j)]
            headers.append({"journal_id": jid, "period_id": j.get("period_id") or _period_id(j["posting_date"]),
                            "posting_date": j["posting_date"], "entry_date": j["entry_date"], "source": j["source"],
                            "category": j["category"], "status": j["status"], "reference": j["reference"],
                            "description": j["description"],
                            "reversal_of": ids[id(j["reversal_of"])] if j["reversal_of"] else None})
            for k, (a, cc, dr, cr, memo) in enumerate(j["lines"], start=1):
                lines.append({"journal_id": jid, "line_no": k, "account_code": a, "cost_centre_code": cc,
                              "debit_amount": dr, "credit_amount": cr, "line_memo": memo})
        return headers, lines


def _budgets(rng: random.Random, cfg: dict, s: float) -> list[dict]:
    rows = []
    for fy in FYS:
        for p in range(1, 13):
            pid = f"FY{fy}-P{p:02d}"
            yrs = fy - 2023
            m = (FY_START - 1 + p - 1) % 12 + 1
            season = {12: 1.4, 11: 1.2, 1: 0.85, 2: 0.9}.get(m, 1.0)
            items = []
            sales_ccs = cfg["sales_ccs"]
            for cc in sales_ccs:
                items.append(("4010", cc, cfg["invoices"] * INV_AVG * season * s / len(sales_ccs) * (1 + 0.05 * yrs)))
            items.append(("4020", cfg["service_cc"], cfg["services"] * 3400 * s))
            items.append(("5010", "CC-200", cfg["invoices"] * INV_AVG * season * s * 0.58))
            items.append(("5020", "CC-200", 750 * s))
            for cc, lvl in cfg["salaries"]:
                items.append(("6010", cc, lvl * s * (1 + 0.035 * yrs)))
            for cc in cfg["rent_ccs"]:
                items.append(("6020", cc, cfg["rent"] * s / len(cfg["rent_ccs"])))
            items += [("6030", "CC-200", 2200 * s), ("6040", cfg["mkt_cc"], 4500 * s), ("6050", cfg["dep_cc"], 10000 * s),
                      ("7010", cfg["dep_cc"], 1100 * s)]
            for cc in cfg["travel_ccs"]:
                items.append(("6060", cc, 450 * s))
            for acct, cc, lvl in items:
                rows.append({"period_id": pid, "account_code": acct, "cost_centre_code": cc,
                             "budget_amount": r2(lvl * rng.uniform(0.9, 1.1))})
    return rows


CFG_A = {"invoices": 12, "services": 3, "service_cc": "CC-400", "mkt_cc": "CC-600", "dep_cc": "CC-300",
         "salaries": [("CC-100", 9000), ("CC-110", 8000), ("CC-200", 14000), ("CC-300", 7000), ("CC-400", 11000),
                      ("CC-500", 4000), ("CC-600", 5000)],
         "rent": 15000, "rent_ccs": ["CC-100", "CC-110", "CC-200", "CC-300", "CC-400", "CC-500", "CC-600"],
         "forget_reversal": 0.08, "capex_months": (6, 11), "late": 5, "sales_ccs": ["CC-100", "CC-110"],
         "travel_ccs": ["CC-100", "CC-110", "CC-400"]}
CFG_B = {"invoices": 8, "services": 2, "service_cc": "CC-700", "mkt_cc": "CC-600", "dep_cc": "CC-300",
         "salaries": [("CC-100", 7000), ("CC-200", 9500), ("CC-300", 5500), ("CC-600", 3500), ("CC-700", 6000)],
         "rent": 9000, "rent_ccs": ["CC-100", "CC-200", "CC-300"], "forget_reversal": 0.12, "capex_months": (9,),
         "late": 4, "sales_ccs": ["CC-100", "CC-700"], "travel_ccs": ["CC-100", "CC-700"]}


def _assemble(fid: str, kind: str, desc: str, ccs, periods, headers, lines, budgets) -> Fixture:
    t = _tables()
    t["chart_of_accounts"].rows = _coa_rows()
    t["cost_centres"].rows = [{"cost_centre_code": c, "cost_centre_name": n, "department": d, "region": r}
                              for c, n, d, r in ccs]
    t["fiscal_periods"].rows = periods
    t["journal_headers"].rows = headers
    t["journal_lines"].rows = lines
    t["budgets"].rows = budgets
    return Fixture(fid, t, description=desc, kind=kind, business_context=dict(BASE_CONTEXT))


def _clean(fid: str, seed: int, variant: str) -> Fixture:
    rng = random.Random(seed)
    cfg, ccs, scale = (CFG_A, CC_A, 1.0) if variant == "a" else (CFG_B, CC_B, 0.65)
    periods = _periods(rng)
    led = _Ledger(rng, periods, ccs, scale)
    led.run(cfg)
    headers, lines = led.finalise()
    desc = (f"Clean {variant.upper()}: {len(ccs)} cost centres, {len(headers)} journals / {len(lines)} lines FY2023-FY2025, "
            f"every journal balanced to the cent; accruals reversed on day 1 of the next period (a few forgotten), "
            f"post-close audit adjustments, parked drafts, cent-rounded rent allocations.")
    return _assemble(fid, "clean", desc, ccs, periods, headers, lines, _budgets(rng, cfg, scale))


def _edge_or_quality(fid: str, seed: int, kind: str) -> Fixture:
    rng = random.Random(seed)
    ccs = CC_B
    periods = _periods(rng)
    cfg = {**CFG_B, "invoices": 4, "services": 1, "late": 2}
    led = _Ledger(rng, periods, ccs, 0.3)
    led.run(cfg)
    J = led.je
    # rounding: balanced to the cent, but naive float equality fails (0.1 + 0.2 != 0.3)
    J("2024-02-29", "manual", "allocation", [("6060", "CC-100", 0.1, 0, "a"), ("6060", "CC-200", 0.2, 0, "b"),
                                             ("1010", None, 0, 0.3, "c")], "Leap-day micro allocation", ref="EDGE-ROUND1")
    J("2024-03-31", "manual", "allocation", [("6020", "CC-100", 33.33, 0, "1/3"), ("6020", "CC-200", 33.33, 0, "1/3"),
                                             ("6020", "CC-300", 33.34, 0, "1/3"), ("1010", None, 0, 100.0, "total")],
      "Year-end three-way split", ref="EDGE-ROUND2")
    # period-end boundary: last day of FY2024 vs first day of FY2025
    J("2024-03-31", "manual", "other", [("4020", "CC-700", 0, 5000.0, "Service year-end"), ("1100", None, 5000.0, 0, "AR")],
      "FY2024 last-day service revenue", ref="EDGE-BOUND1")
    J("2024-04-01", "manual", "other", [("4020", "CC-700", 0, 7000.0, "Service new year"), ("1100", None, 7000.0, 0, "AR")],
      "FY2025 first-day service revenue", ref="EDGE-BOUND2")
    # contra revenue, budget with exactly matching actual (on budget)
    J("2024-09-15", "manual", "credit_note", [("4090", "CC-100", 1200.0, 0, "Large return"), ("1100", None, 0, 1200.0, "AR")],
      "Large customer return", ref="EDGE-CN1")
    # reversals: proper, double reversal, partial reversal, late reversal
    a1 = J("2024-01-31", "adjustment", "accrual", [("6030", "CC-200", 900.0, 0, "acc"), ("2100", None, 0, 900.0, "acc")],
           "Accrual edge A", ref="EDGE-ACR-A", entry="2024-02-02")
    led.reverse(a1, "2024-02-01")
    a2 = J("2024-05-31", "adjustment", "accrual", [("6040", "CC-600", 1500.0, 0, "acc"), ("2100", None, 0, 1500.0, "acc")],
           "Accrual edge B", ref="EDGE-ACR-B", entry="2024-06-03")
    led.reverse(a2, "2024-06-01")
    led.reverse(a2, "2024-06-02")  # reversed twice
    a3 = J("2024-08-31", "adjustment", "accrual", [("6060", "CC-300", 640.0, 0, "acc"), ("2100", None, 0, 640.0, "acc")],
           "Accrual edge C", ref="EDGE-ACR-C", entry="2024-09-02")
    led.reverse(a3, "2024-09-01", amount_factor=0.5)  # partial reversal
    a4 = J("2024-10-31", "adjustment", "accrual", [("6030", "CC-200", 410.0, 0, "acc"), ("2100", None, 0, 410.0, "acc")],
           "Accrual edge D", ref="EDGE-ACR-D", entry="2024-11-03")
    led.reverse(a4, "2024-12-01")  # reversed two periods later
    # parked journal with large amount (ignored by balances)
    J("2024-06-30", "manual", "other", [("6010", "CC-100", 99999.0, 0, "draft"), ("1010", None, 0, 99999.0, "draft")],
      "Parked payroll correction", ref="EDGE-PARK", status="parked")
    # late posting into a closed period
    p = led.periods["FY2024-P09"]
    J(p["end_date"], "adjustment", "audit_adjustment", [("6060", "CC-300", 777.0, 0, "late"), ("2100", None, 0, 777.0, "late")],
      "Late audit adjustment", ref="EDGE-LATE", entry=add_days(p["closed_on"], 30))
    # one journal unbalanced by exactly one cent (posted) and a duplicate pair
    J("2024-11-30", "manual", "other", [("6060", "CC-100", 250.01, 0, "x"), ("1010", None, 0, 250.0, "x")],
      "Mis-keyed expense claim", ref="EDGE-UNBAL")
    for _ in range(2):
        J("2024-12-10", "manual", "purchase_invoice", [("6040", "CC-600", 2400.0, 0, "Agency"), ("2010", None, 0, 2400.0, "Agency")],
          "Agency invoice", ref="PI-EDGE-DUP")
    if kind == "quality":
        bad = [
            ("2023-07-14", [("6060", "CC-100", 120.0, 0, "x"), ("1010", None, 0, 100.0, "x")], "posted"),
            ("2023-11-02", [("6040", "CC-600", 500.0, 500.0, "both sides"), ("2010", None, 0, 500.0, "x")], "posted"),
            ("2024-01-19", [("6060", "CC-300", 0.0, 0.0, "zero line"), ("6060", "CC-300", 75.0, 0, "x"),
                            ("1010", None, 0, 75.0, "x")], "posted"),
            ("2024-04-09", [("6060", "CC-100", -60.0, 0, "negative"), ("1010", None, 0, -60.0, "negative")], "posted"),
            ("2024-07-22", [("6000", "CC-100", 300.0, 0, "header account"), ("1010", None, 0, 300.0, "x")], "posted"),
            ("2024-08-05", [("9999", "CC-100", 45.0, 0, "unknown account"), ("1010", None, 0, 45.0, "x")], "posted"),
            ("2024-10-10", [("6030", "CC-200", 1000.0, 0, "x"), ("2010", None, 0, 990.0, "x")], "parked"),
            ("2025-01-15", [("4010", "CC-100", 0, 3000.0, "x"), ("1100", None, 2999.0, 0, "x")], "posted"),
        ]
        for i, (d, lines, status) in enumerate(bad, start=1):
            J(d, "manual", "other", lines, f"Defect journal {i}", ref=f"QA-{i:03d}", status=status)
        invs = [j for j in led.journals if j["category"] == "sales_invoice"]
        for j in invs[len(invs) // 12::len(invs) // 6][:6]:
            led.journals.append({**j, "lines": list(j["lines"])})  # duplicate postings (new id)
        # posting_date outside its period
        led.je("2024-05-20", "manual", "other", [("6060", "CC-100", 80.0, 0, "x"), ("1010", None, 0, 80.0, "x")],
               "Wrong period", ref="QA-PERIOD")["period_id"] = "FY2025-P03"
        headers, lines = led.finalise()
        desc = ("Quality: small ledger with the edge cases plus controlled defects – unbalanced journals (posted and "
                "parked), lines with both sides, zero and negative amounts, postings to a header account and an unknown "
                "account code, duplicated system journals, a posting_date outside its period.")
        return _assemble(fid, "quality", desc, ccs, periods, headers, lines, _budgets(rng, cfg, 0.3))
    headers, lines = led.finalise()
    budgets = _budgets(rng, cfg, 0.3)
    # make one budget equal to the actual exactly (on budget) – rent at CC-100 in FY2024 P06
    rent_line = next(l for h, ls in [(None, lines)] for l in ls if l["account_code"] == "6020" and l["cost_centre_code"] == "CC-100"
                     and l["journal_id"] in {x["journal_id"] for x in headers if x["period_id"] == "FY2024-P06"})
    for b in budgets:
        if b["period_id"] == "FY2024-P06" and b["account_code"] == "6020" and b["cost_centre_code"] == "CC-100":
            b["budget_amount"] = rent_line["debit_amount"]
    budgets.append({"period_id": "FY2024-P06", "account_code": "4090", "cost_centre_code": "CC-100", "budget_amount": -500.0})
    desc = ("Edge: small ledger plus hand-crafted journals – rounding (0.1+0.2 vs 0.3, 33.33/33.33/33.34), FY boundary "
            "31 Mar / 1 Apr, leap day, contra-revenue return, proper / double / partial / two-periods-late reversals, a "
            "parked draft, a late posting into a closed period, a journal unbalanced by one cent, a duplicated invoice, "
            "a budget exactly met and a negative (contra) budget.")
    return _assemble(fid, "edge", desc, ccs, periods, headers, lines, budgets)


def build_fixtures(seed: int) -> list[Fixture]:
    return [_clean(f"{DB_ID}__clean_a", seed, "a"), _clean(f"{DB_ID}__clean_b", seed + 7919, "b"),
            _edge_or_quality(f"{DB_ID}__edge", seed + 104729, "edge"),
            _edge_or_quality(f"{DB_ID}__quality", seed + 1299709, "quality")]


# ================================================================================ oracle helpers
def _posted_lines(t, *, upto: str | None = None, lo: str | None = None, hi: str | None = None,
                  fy: int | None = None, periods: tuple[int, ...] | None = None, status: str | None = "posted"):
    """Yield (line, header, account, period) for journal lines filtered by header attributes."""
    accts = {a["account_code"]: a for a in t["chart_of_accounts"]}
    pers = {p["period_id"]: p for p in t["fiscal_periods"]}
    hdr = {}
    for h in t["journal_headers"]:
        if status and h["status"] != status:
            continue
        d = h["posting_date"]
        if upto and d > upto or lo and d < lo or hi and d > hi:
            continue
        p = pers[h["period_id"]]
        if fy is not None and p["fiscal_year"] != fy:
            continue
        if periods is not None and p["period_number"] not in periods:
            continue
        hdr[h["journal_id"]] = (h, p)
    for ln in t["journal_lines"]:
        hp = hdr.get(ln["journal_id"])
        if hp:
            yield ln, hp[0], accts.get(ln["account_code"]), hp[1]


def _dr_net(ln) -> float:
    return ln["debit_amount"] - ln["credit_amount"]


def _type_amount(ln, acct) -> float:
    return TYPE_SIGN[acct["account_type"]] * _dr_net(ln)


def _normal_amount(ln, acct) -> float:
    return _dr_net(ln) if acct["normal_balance"] == "debit" else -_dr_net(ln)


FX3 = ["clean_a", "clean_b", "edge"]
VAL = ["clean_a", "quality", "edge"]
POSTED_JOIN = ("FROM journal_lines l\nJOIN journal_headers h ON h.journal_id = l.journal_id\n"
               "JOIN chart_of_accounts a ON a.account_code = l.account_code\n")
PD_POSTED = ("h = journal_headers[journal_headers['status'] == 'posted']\n"
             "l = journal_lines.merge(h, on='journal_id').merge(chart_of_accounts, on='account_code')\n")
TYPE_SIGN_SQL = "CASE WHEN a.account_type IN ('asset', 'expense') THEN 1 ELSE -1 END"
TYPE_SIGN_PD = "np.where(l['account_type'].isin(['asset', 'expense']), 1, -1)"


def _p(fy: int, ps: tuple[int, ...] | None) -> str:
    if not ps:
        return f"FY{fy}"
    if len(ps) == 1:
        return f"period P{ps[0]:02d} of FY{fy} ({fiscal_period_bounds(fy, ps[0], FY_START)[0][:7]})"
    return (f"periods P{ps[0]:02d}-P{ps[-1]:02d} of FY{fy} ({fiscal_period_bounds(fy, ps[0], FY_START)[0]} to "
            f"{fiscal_period_bounds(fy, ps[-1], FY_START)[1]})")


# ===================================================================================== templates
def _t_trial_balance(f: SpecFactory) -> None:
    inst = [("account", "2023-03-31"), ("type", "2024-02-29"), ("two_column", "2023-12-31"), ("balance_sheet", "2024-09-30"),
            ("type", "2025-03-31"), ("account", "2024-03-31"), ("two_column", "2022-09-30"), ("type", "2023-06-30")]
    for kind, d in inst:
        where = f"WHERE h.status = 'posted' AND h.posting_date <= '{d}'"
        pd_filter = (f"h = journal_headers[(journal_headers['status'] == 'posted') & (journal_headers['posting_date'] <= '{d}')]\n"
                     "l = journal_lines.merge(h, on='journal_id').merge(chart_of_accounts, on='account_code')\n")
        if kind == "account":
            sql = ("SELECT a.account_code, a.account_name, SUM(l.debit_amount) AS total_debit, SUM(l.credit_amount) AS total_credit,\n"
                   "       CASE WHEN a.normal_balance = 'debit' THEN SUM(l.debit_amount) - SUM(l.credit_amount)\n"
                   "            ELSE SUM(l.credit_amount) - SUM(l.debit_amount) END AS balance\n" + POSTED_JOIN + where +
                   "\nGROUP BY a.account_code, a.account_name, a.normal_balance")
            pd_ = (pd_filter +
                   "g = l.groupby(['account_code', 'account_name', 'normal_balance'], as_index=False)[['debit_amount', 'credit_amount']].sum()\n"
                   "net = g['debit_amount'] - g['credit_amount']\n"
                   "g['balance'] = net.where(g['normal_balance'] == 'debit', -net)\n"
                   "result = g[['account_code', 'account_name', 'debit_amount', 'credit_amount', 'balance']]\n")
            cols = ["account_code", "account_name", "total_debit", "total_credit", "balance"]
        elif kind == "type":
            sql = ("SELECT a.account_type, SUM(l.debit_amount) AS total_debit, SUM(l.credit_amount) AS total_credit,\n"
                   f"       SUM({TYPE_SIGN_SQL} * (l.debit_amount - l.credit_amount)) AS balance\n" + POSTED_JOIN + where +
                   "\nGROUP BY a.account_type")
            pd_ = (pd_filter + f"l['balance'] = {TYPE_SIGN_PD} * (l['debit_amount'] - l['credit_amount'])\n"
                   "result = l.groupby('account_type', as_index=False)[['debit_amount', 'credit_amount', 'balance']].sum()\n")
            cols = ["account_type", "total_debit", "total_credit", "balance"]
        elif kind == "two_column":
            sql = ("SELECT account_code, CASE WHEN net > 0 THEN net ELSE 0 END AS debit_balance,\n"
                   "       CASE WHEN net < 0 THEN -net ELSE 0 END AS credit_balance\nFROM (\n"
                   "  SELECT l.account_code, SUM(l.debit_amount) - SUM(l.credit_amount) AS net\n"
                   "  FROM journal_lines l JOIN journal_headers h ON h.journal_id = l.journal_id\n"
                   f"  {where}\n  GROUP BY l.account_code\n) x")
            pd_ = (f"h = journal_headers[(journal_headers['status'] == 'posted') & (journal_headers['posting_date'] <= '{d}')]\n"
                   "l = journal_lines.merge(h[['journal_id']], on='journal_id')\n"
                   "net = l.groupby('account_code')['debit_amount'].sum() - l.groupby('account_code')['credit_amount'].sum()\n"
                   "result = pd.DataFrame({'account_code': net.index, 'debit_balance': net.clip(lower=0).values,\n"
                   "                       'credit_balance': (-net).clip(lower=0).values})\n")
            cols = ["account_code", "debit_balance", "credit_balance"]
        else:
            sql = ("SELECT a.account_code, a.account_name,\n"
                   "       SUM(CASE WHEN a.normal_balance = 'debit' THEN l.debit_amount - l.credit_amount\n"
                   "                ELSE l.credit_amount - l.debit_amount END) AS balance\n" + POSTED_JOIN + where +
                   " AND a.statement = 'balance_sheet'\nGROUP BY a.account_code, a.account_name")
            pd_ = (pd_filter + "l = l[l['statement'] == 'balance_sheet']\n"
                   "net = l['debit_amount'] - l['credit_amount']\n"
                   "l['balance'] = net.where(l['normal_balance'] == 'debit', -net)\n"
                   "result = l.groupby(['account_code', 'account_name'], as_index=False)['balance'].sum()\n")
            cols = ["account_code", "account_name", "balance"]

        def oracle(t, kind=kind, d=d, cols=cols):
            acc: dict[Any, list] = {}
            for ln, h, a, p in _posted_lines(t, upto=d):
                if kind == "account":
                    x = acc.setdefault((a["account_code"], a["account_name"]), [0.0, 0.0, 0.0])
                    x[0] += ln["debit_amount"]
                    x[1] += ln["credit_amount"]
                    x[2] += _normal_amount(ln, a)
                elif kind == "type":
                    x = acc.setdefault(a["account_type"], [0.0, 0.0, 0.0])
                    x[0] += ln["debit_amount"]
                    x[1] += ln["credit_amount"]
                    x[2] += _type_amount(ln, a)
                elif kind == "two_column":
                    acc.setdefault(ln["account_code"], [0.0])[0] += _dr_net(ln)
                else:
                    if a["statement"] == "balance_sheet":
                        acc.setdefault((a["account_code"], a["account_name"]), [0.0])[0] += _normal_amount(ln, a)
            if kind == "account":
                return frame(cols, [[k[0], k[1], *v] for k, v in sorted(acc.items())])
            if kind == "type":
                return frame(cols, [[k, *v] for k, v in sorted(acc.items())])
            if kind == "two_column":
                return frame(cols, [[k, max(v[0], 0.0), max(-v[0], 0.0)] for k, v in sorted(acc.items())])
            return frame(cols, [[k[0], k[1], v[0]] for k, v in sorted(acc.items())])

        ctext = ", ".join(cols)
        T = {
            "account": (f"Produce the trial balance as at {d}: for every account with posted lines dated on or before "
                        f"{d}, total debits, total credits and the balance in the account's normal-balance sign (debit - "
                        f"credit for normal_balance 'debit', credit - debit for 'credit'). Return {ctext}."),
            "type": (f"Summarise the posted ledger as at {d} by account type: total debits, total credits and the net "
                     f"balance in the type's natural sign (asset/expense: debit - credit; liability/equity/revenue: credit "
                     f"- debit; contra accounts reduce their type). Return {ctext}."),
            "two_column": (f"Prepare a two-column trial balance as at {d}: for every account with posted lines on or "
                           f"before {d}, show the net balance in debit_balance when debits exceed credits, otherwise in "
                           f"credit_balance (the other column 0). Return {ctext}."),
            "balance_sheet": (f"List balance-sheet account balances as at {d} (cumulative posted activity on or before "
                              f"{d}) in each account's normal-balance sign. Return {ctext}."),
        }[kind]
        texts = {
            "formal": T,
            "conversational": {"account": f"Can I get the TB at {d}? Per account: debits, credits and the balance shown "
                                          f"on its normal side. Posted journals only. Columns: {ctext}.",
                               "type": f"What do the books look like at {d} by account type? Debits, credits and net "
                                       f"balance with the usual signs (assets/expenses debit-positive, the rest credit-"
                                       f"positive). Posted only: {ctext}.",
                               "two_column": f"Give me a classic debit/credit-column trial balance at {d} for posted "
                                             f"journals: {ctext}.",
                               "balance_sheet": f"What's on the balance sheet at {d}, account by account, each on its "
                                                f"normal side? Posted journals only: {ctext}."}[kind],
            "abbreviated": {"account": f"TB @ {d}, posted, by account, bal in normal-balance sign -> {ctext}",
                            "type": f"TB @ {d} by account_type, posted, type-natural sign -> {ctext}",
                            "two_column": f"2-col TB @ {d}, posted -> {ctext}",
                            "balance_sheet": f"BS balances @ {d}, posted, normal sign -> {ctext}"}[kind],
            "business_terminology": {"account": f"Unadjusted trial balance at {d} (posted, cumulative since inception) "
                                                f"with balances on the normal side of each account. Columns: {ctext}.",
                                     "type": f"Account-class summary of the trial balance at {d}; contra-asset and "
                                             f"contra-revenue balances net against their class. Columns: {ctext}.",
                                     "two_column": f"Extended TB in Dr/Cr columns at {d}; parked drafts excluded. "
                                                   f"Columns: {ctext}.",
                                     "balance_sheet": f"Statement of financial position detail at {d}: closing balances "
                                                      f"by account, normal-side presentation. Columns: {ctext}."}[kind],
            "compound": (f"Keep posted journals dated on or before {d}, total each account's debits and credits, net "
                         f"them and place the balance in the debit or the credit column: {ctext}."
                         if kind == "two_column" else
                         f"Keep posted journals dated on or before {d}, join their lines to the chart of accounts, "
                         f"aggregate debits and credits at the required level, then apply the sign convention: {ctext}."),
        }
        if kind in ("account", "type") and d in ("2024-03-31", "2025-03-31", "2023-03-31"):
            texts["ambiguous"] = (f"Pull the year-end trial balance for the fiscal year just closed "
                                  f"({'by account' if kind == 'account' else 'by account type'}), usual sign conventions. "
                                  f"Columns: {ctext}.")
        f.add(template="trial_balance", task_type=f"trial_balance_{kind}", category="aggregation",
              difficulty="intermediate" if kind != "two_column" else "advanced",
              tables=["journal_headers", "journal_lines"] + (["chart_of_accounts"] if kind != "two_column" else []),
              texts=texts, oracle=oracle, fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[-3:] if kind != "balance_sheet" else ["balance"],
                        "units": "GBP", "currency_basis": "GBP"},
              rule_ids=["ACC-003", "ACC-005", "ACC-012"] + (["ACC-006"] if kind == "type" else ["ACC-004"]),
              eval_tags=["financial_edge_case"], params={"kind": kind, "as_of": d},
              context={"as_of_date": add_days(d, 10) if "ambiguous" in texts else d})


def _t_unbalanced(f: SpecFactory) -> None:
    inst = [("posted", None), ("posted", 2024), ("all", None), ("manual", None), ("posted", 2025)]
    for scope, fy in inst:
        conds = []
        if scope != "all":
            conds.append("h.status = 'posted'")
        if scope == "manual":
            conds.append("h.source = 'manual'")
        if fy:
            conds.append(f"p.fiscal_year = {fy}")
        where = ("WHERE " + " AND ".join(conds) + "\n") if conds else ""
        pjoin = "JOIN fiscal_periods p ON p.period_id = h.period_id\n" if fy else ""
        extra_col = ", h.status" if scope == "all" else ""
        sql = (f"SELECT h.journal_id{extra_col}, SUM(l.debit_amount) AS total_debit, SUM(l.credit_amount) AS total_credit,\n"
               "       SUM(l.debit_amount) - SUM(l.credit_amount) AS difference\n"
               "FROM journal_headers h\nJOIN journal_lines l ON l.journal_id = h.journal_id\n" + pjoin + where +
               f"GROUP BY h.journal_id{extra_col}\nHAVING ABS(SUM(l.debit_amount) - SUM(l.credit_amount)) >= 0.005")
        pf = "h = journal_headers\n"
        if scope != "all":
            pf = "h = journal_headers[journal_headers['status'] == 'posted']\n"
        if scope == "manual":
            pf += "h = h[h['source'] == 'manual']\n"
        if fy:
            pf += f"h = h[h['period_id'].isin(fiscal_periods.loc[fiscal_periods['fiscal_year'] == {fy}, 'period_id'])]\n"
        keys = "['journal_id', 'status']" if scope == "all" else "['journal_id']"
        pd_ = (pf + f"g = journal_lines.merge(h[{keys}], on='journal_id').groupby({keys}, as_index=False)[['debit_amount', 'credit_amount']].sum()\n"
               "g['difference'] = g['debit_amount'] - g['credit_amount']\n"
               "result = g[g['difference'].abs() >= 0.005]\n")
        cols = ["journal_id"] + (["status"] if scope == "all" else []) + ["total_debit", "total_credit", "difference"]

        def oracle(t, scope=scope, fy=fy, cols=cols):
            acc: dict[str, list] = {}
            for ln, h, a, p in _posted_lines(t, fy=fy, status=None if scope == "all" else "posted"):
                if scope == "manual" and h["source"] != "manual":
                    continue
                x = acc.setdefault(h["journal_id"], [h["status"], 0.0, 0.0])
                x[1] += ln["debit_amount"]
                x[2] += ln["credit_amount"]
            rows = []
            for jid, (st, dr, cr) in sorted(acc.items()):
                if abs(cents(dr) - cents(cr)) >= 1:  # cent precision (ACC-002)
                    rows.append([jid] + ([st] if scope == "all" else []) + [dr, cr, dr - cr])
            return frame(cols, rows)

        who = {"posted": "posted journals", "all": "all journals, posted or parked (include status)",
               "manual": "posted manual journals"}[scope]
        per = f" in FY{fy} (by journal period)" if fy else ""
        ctext = ", ".join(cols)
        texts = {
            "formal": f"Validate double entry for {who}{per}: return every journal whose total debits and total credits "
                      f"differ by at least 0.005 (cent precision; smaller floating-point noise is not an imbalance), with "
                      f"{ctext} (difference = total_debit - total_credit).",
            "conversational": f"Are any {who}{per} out of balance? Treat anything under half a penny as rounding noise. "
                              f"Show {ctext}.",
            "abbreviated": f"unbalanced {who}{per}: |sum dr - sum cr| >= 0.005 -> {ctext}",
            "business_terminology": f"Journal integrity control{per}: {who} failing the debits-equal-credits test at "
                                    f"cent precision. Columns: {ctext}.",
            "compound": f"Group journal lines of {who}{per} by journal, total debits and credits, compute the "
                        f"difference and keep journals with |difference| >= 0.005: {ctext}.",
        }
        f.add(template="journal_balance_validation", task_type="unbalanced_journals", category="validation",
              difficulty="intermediate", tables=["journal_headers", "journal_lines"] + (["fiscal_periods"] if fy else []),
              texts=texts, oracle=oracle, fixtures=VAL, sql=sql, pandas=pd_,
              contract={"output_grain": ["journal_id"], "measures": cols[-3:], "units": "GBP"},
              rule_ids=["ACC-001", "ACC-002"] + (["ACC-003"] if scope != "all" else []) + (["ACC-014"] if fy else []),
              eval_tags=["financial_edge_case"], params={"scope": scope, "fiscal_year": fy})


def _t_posting_controls(f: SpecFactory) -> None:
    for kind in ("one_sided", "non_postable", "unknown_account", "violations_by_source"):
        tables = ["journal_headers", "journal_lines"]
        cond_sql = ("NOT ((l.debit_amount > 0 AND l.credit_amount = 0) OR (l.credit_amount > 0 AND l.debit_amount = 0))")
        cond_pd = ("~(((l['debit_amount'] > 0) & (l['credit_amount'] == 0)) | ((l['credit_amount'] > 0) & (l['debit_amount'] == 0)))")
        base_pd = ("h = journal_headers[journal_headers['status'] == 'posted']\n"
                   "l = journal_lines.merge(h[['journal_id', 'source']], on='journal_id')\n")
        if kind == "one_sided":
            sql = ("SELECT l.journal_id, l.line_no, l.debit_amount, l.credit_amount\nFROM journal_lines l\n"
                   "JOIN journal_headers h ON h.journal_id = l.journal_id\n"
                   f"WHERE h.status = 'posted' AND {cond_sql}")
            pd_ = base_pd + f"result = l.loc[{cond_pd}, ['journal_id', 'line_no', 'debit_amount', 'credit_amount']]\n"
            cols = ["journal_id", "line_no", "debit_amount", "credit_amount"]
        elif kind == "non_postable":
            tables.append("chart_of_accounts")
            sql = ("SELECT l.journal_id, l.line_no, l.account_code\nFROM journal_lines l\n"
                   "JOIN journal_headers h ON h.journal_id = l.journal_id\n"
                   "JOIN chart_of_accounts a ON a.account_code = l.account_code\n"
                   "WHERE h.status = 'posted' AND a.is_postable = 0")
            pd_ = (base_pd + "hdr = chart_of_accounts.loc[~chart_of_accounts['is_postable'].astype(bool), 'account_code']\n"
                   "result = l.loc[l['account_code'].isin(hdr), ['journal_id', 'line_no', 'account_code']]\n")
            cols = ["journal_id", "line_no", "account_code"]
        elif kind == "unknown_account":
            tables.append("chart_of_accounts")
            sql = ("SELECT l.journal_id, l.line_no, l.account_code\nFROM journal_lines l\n"
                   "JOIN journal_headers h ON h.journal_id = l.journal_id\n"
                   "LEFT JOIN chart_of_accounts a ON a.account_code = l.account_code\n"
                   "WHERE h.status = 'posted' AND a.account_code IS NULL")
            pd_ = base_pd + ("result = l.loc[~l['account_code'].isin(chart_of_accounts['account_code']),\n"
                             "               ['journal_id', 'line_no', 'account_code']]\n")
            cols = ["journal_id", "line_no", "account_code"]
        else:
            sql = ("SELECT h.source, COUNT(*) AS violating_lines, COUNT(DISTINCT l.journal_id) AS journals\n"
                   "FROM journal_lines l\nJOIN journal_headers h ON h.journal_id = l.journal_id\n"
                   f"WHERE h.status = 'posted' AND {cond_sql}\nGROUP BY h.source")
            pd_ = (base_pd + f"v = l[{cond_pd}]\n"
                   "result = v.groupby('source').agg(violating_lines=('line_no', 'count'), journals=('journal_id', 'nunique')).reset_index()\n")
            cols = ["source", "violating_lines", "journals"]

        def oracle(t, kind=kind, cols=cols):
            accts = {a["account_code"]: a for a in t["chart_of_accounts"]}
            posted = {h["journal_id"]: h for h in t["journal_headers"] if h["status"] == "posted"}
            rows, acc = [], {}
            for ln in t["journal_lines"]:
                h = posted.get(ln["journal_id"])
                if h is None:
                    continue
                dr, cr = ln["debit_amount"], ln["credit_amount"]
                ok = (dr > 0 and cr == 0) or (cr > 0 and dr == 0)
                if kind == "one_sided" and not ok:
                    rows.append([ln["journal_id"], ln["line_no"], dr, cr])
                elif kind == "non_postable" and ln["account_code"] in accts and not accts[ln["account_code"]]["is_postable"]:
                    rows.append([ln["journal_id"], ln["line_no"], ln["account_code"]])
                elif kind == "unknown_account" and ln["account_code"] not in accts:
                    rows.append([ln["journal_id"], ln["line_no"], ln["account_code"]])
                elif kind == "violations_by_source" and not ok:
                    x = acc.setdefault(h["source"], [0, set()])
                    x[0] += 1
                    x[1].add(ln["journal_id"])
            if kind == "violations_by_source":
                rows = [[k, n, len(js)] for k, (n, js) in sorted(acc.items())]
            return frame(cols, rows)

        ctext = ", ".join(cols)
        T = {
            "one_sided": ("List posted journal lines that break the one-sided rule: a valid line has exactly one "
                          "positive amount (debit > 0 with credit = 0, or credit > 0 with debit = 0); lines with both "
                          f"sides, neither side or a negative amount are violations. Return {ctext}."),
            "non_postable": (f"List posted journal lines booked to header accounts (chart_of_accounts.is_postable = "
                             f"false). Return {ctext}."),
            "unknown_account": (f"List posted journal lines whose account_code does not exist in chart_of_accounts. "
                                f"Return {ctext}."),
            "violations_by_source": ("Count posted journal lines violating the one-sided rule (exactly one positive "
                                     "amount per line) by journal source, with the number of distinct journals "
                                     f"affected. Return {ctext}."),
        }[kind]
        texts = {
            "formal": T,
            "conversational": {"one_sided": f"Any posted lines that have both a debit and a credit, neither, or a "
                                            f"negative number? {ctext}.",
                               "non_postable": f"Has anyone posted to a roll-up/header account? Show {ctext}.",
                               "unknown_account": f"Which posted lines use an account code we don't have in the chart? "
                                                  f"{ctext}.",
                               "violations_by_source": f"Where do the bad one-sided-rule lines come from? Count by "
                                                       f"journal source: {ctext}."}[kind],
            "abbreviated": {"one_sided": f"posted lines not exactly-one-positive-side -> {ctext}",
                            "non_postable": f"posted lines on is_postable=false accounts -> {ctext}",
                            "unknown_account": f"posted lines w/ account_code not in COA -> {ctext}",
                            "violations_by_source": f"one-sided-rule violations by source -> {ctext}"}[kind],
            "business_terminology": {"one_sided": f"Journal-line integrity exceptions (double-sided, nil or negative "
                                                  f"entries) on posted journals. Columns: {ctext}.",
                                     "non_postable": f"Posting-control breach: entries to summary (non-postable) "
                                                     f"accounts. Columns: {ctext}.",
                                     "unknown_account": f"Chart-of-accounts integrity: postings to undefined GL codes. "
                                                        f"Columns: {ctext}.",
                                     "violations_by_source": f"Line-integrity exceptions by journal source system. "
                                                             f"Columns: {ctext}."}[kind],
            # each compound variant names its rule explicitly: a generic "the rule" made two families
            # (non_postable / unknown_account) share an identical prompt with different answers
            "compound": {"one_sided": f"Restrict to posted journals, test each line against the one-sided rule "
                                      f"(exactly one positive amount), and output the violating {ctext}.",
                         "non_postable": f"Restrict to posted journals, join each line to the chart of accounts, keep "
                                         f"lines whose account is not postable (a header account), and output {ctext}.",
                         "unknown_account": f"Restrict to posted journals, look each line's account_code up in the "
                                            f"chart of accounts, keep codes that are missing, and output {ctext}.",
                         "violations_by_source": f"Restrict to posted journals, flag lines breaking the one-sided rule "
                                                 f"(exactly one positive amount), then count them by journal source "
                                                 f"with distinct journals affected: {ctext}."}[kind],
        }
        f.add(template="posting_controls", task_type=f"posting_control_{kind}", category="validation",
              difficulty="basic" if kind != "violations_by_source" else "intermediate", tables=tables, texts=texts,
              oracle=oracle, fixtures=VAL, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:2] if kind != "violations_by_source" else cols[:1],
                        "measures": cols[2:] if kind != "violations_by_source" else cols[1:], "units": None},
              rule_ids=["ACC-001", "ACC-003"] + (["ACC-015", "ACC-012"] if kind in ("non_postable", "unknown_account") else []),
              eval_tags=["financial_edge_case"], params={"kind": kind})


def _t_budget(f: SpecFactory) -> None:
    inst = [("account", "expense", 2024, None, None), ("cost_centre", "expense", 2025, (1, 2, 3), None),
            ("account", "revenue", 2023, None, None), ("pl_line", None, 2024, (6,), None),
            ("account", "expense", 2025, tuple(range(1, 10)), "CC-200"), ("department", "expense", 2024, tuple(range(7, 13)), None),
            ("account", None, 2025, (12,), None), ("account", "revenue", 2024, (6,), None)]
    for grain, atype, fy, ps, ccf in inst:
        kcol = {"account": "account_code", "cost_centre": "cost_centre_code", "pl_line": "pl_line",
                "department": "department"}[grain]
        ksql = {"account": "a.account_code", "cost_centre": "{t}.cost_centre_code", "pl_line": "a.pl_line",
                "department": "c.department"}[grain]
        type_cond = f" AND a.account_type = '{atype}'" if atype else " AND a.statement = 'income_statement'"
        per_cond = f"p.fiscal_year = {fy}" + (f" AND p.period_number BETWEEN {ps[0]} AND {ps[-1]}" if ps else "")
        cc_cond_l = f" AND l.cost_centre_code = '{ccf}'" if ccf else ""
        cc_cond_b = f" AND b.cost_centre_code = '{ccf}'" if ccf else ""
        cjoin_l = "JOIN cost_centres c ON c.cost_centre_code = l.cost_centre_code\n  " if grain == "department" else ""
        cjoin_b = "JOIN cost_centres c ON c.cost_centre_code = b.cost_centre_code\n  " if grain == "department" else ""
        sql = ("WITH act AS (\n"
               f"  SELECT {ksql.format(t='l')} AS k, MIN(a.account_type) AS account_type,\n"
               f"         SUM({TYPE_SIGN_SQL} * (l.debit_amount - l.credit_amount)) AS actual\n"
               "  FROM journal_lines l\n  JOIN journal_headers h ON h.journal_id = l.journal_id\n"
               "  JOIN fiscal_periods p ON p.period_id = h.period_id\n"
               "  JOIN chart_of_accounts a ON a.account_code = l.account_code\n  " + cjoin_l +
               f"WHERE h.status = 'posted' AND {per_cond}{type_cond}{cc_cond_l}\n  GROUP BY {ksql.format(t='l')}\n), bud AS (\n"
               f"  SELECT {ksql.format(t='b')} AS k, MIN(a.account_type) AS account_type, SUM(b.budget_amount) AS budget\n"
               "  FROM budgets b\n  JOIN fiscal_periods p ON p.period_id = b.period_id\n"
               "  JOIN chart_of_accounts a ON a.account_code = b.account_code\n  " + cjoin_b +
               f"WHERE {per_cond}{type_cond}{cc_cond_b}\n  GROUP BY {ksql.format(t='b')}\n), keys AS (\n"
               "  SELECT k, account_type FROM act UNION SELECT k, account_type FROM bud\n), v AS (\n"
               "  SELECT keys.k, keys.account_type, COALESCE(act.actual, 0) AS actual, COALESCE(bud.budget, 0) AS budget\n"
               "  FROM keys LEFT JOIN act ON act.k = keys.k LEFT JOIN bud ON bud.k = keys.k\n)\n"
               f"SELECT k AS {kcol}, actual, budget, actual - budget AS variance,\n"
               "       CASE WHEN ABS(actual - budget) < 0.005 THEN 'on_budget'\n"
               "            WHEN (actual - budget > 0) = (account_type = 'revenue') THEN 'favourable'\n"
               "            ELSE 'unfavourable' END AS assessment\nFROM v")
        per_pd = f"(fiscal_periods['fiscal_year'] == {fy})" + (f" & fiscal_periods['period_number'].between({ps[0]}, {ps[-1]})" if ps else "")
        type_pd = (f"chart_of_accounts['account_type'] == '{atype}'" if atype else
                   "chart_of_accounts['statement'] == 'income_statement'")
        kp = {"account": "account_code", "cost_centre": "cost_centre_code", "pl_line": "pl_line", "department": "department"}[grain]
        pd_ = (f"pids = fiscal_periods.loc[{per_pd}, 'period_id']\n"
               f"accts = chart_of_accounts[{type_pd}][['account_code', 'account_type', 'pl_line']]\n"
               "h = journal_headers[(journal_headers['status'] == 'posted') & journal_headers['period_id'].isin(pids)]\n"
               "l = journal_lines.merge(h[['journal_id']], on='journal_id').merge(accts, on='account_code')\n"
               "b = budgets[budgets['period_id'].isin(pids)].merge(accts, on='account_code')\n"
               + (f"l = l[l['cost_centre_code'] == '{ccf}']\nb = b[b['cost_centre_code'] == '{ccf}']\n" if ccf else "")
               + ("l = l.merge(cost_centres[['cost_centre_code', 'department']], on='cost_centre_code')\n"
                  "b = b.merge(cost_centres[['cost_centre_code', 'department']], on='cost_centre_code')\n" if grain == "department" else "")
               + f"l['actual'] = {TYPE_SIGN_PD} * (l['debit_amount'] - l['credit_amount'])\n"
               f"act = l.groupby('{kp}')['actual'].sum()\n"
               f"bud = b.groupby('{kp}')['budget_amount'].sum().rename('budget')\n"
               f"types = pd.concat([l[['{kp}', 'account_type']], b[['{kp}', 'account_type']]]).drop_duplicates('{kp}').set_index('{kp}')['account_type']\n"
               "v = pd.concat([act, bud], axis=1).fillna(0.0)\n"
               "v['variance'] = v['actual'] - v['budget']\n"
               "rev = types.reindex(v.index) == 'revenue'\n"
               "v['assessment'] = np.where(v['variance'].abs() < 0.005, 'on_budget',\n"
               "                           np.where((v['variance'] > 0) == rev, 'favourable', 'unfavourable'))\n"
               f"result = v.rename_axis('{kcol}').reset_index()[['{kcol}', 'actual', 'budget', 'variance', 'assessment']]\n")

        def oracle(t, grain=grain, atype=atype, fy=fy, ps=ps, ccf=ccf, kcol=kcol):
            accts = {a["account_code"]: a for a in t["chart_of_accounts"]}
            ccs = {c["cost_centre_code"]: c for c in t["cost_centres"]}
            pers = {p["period_id"]: p for p in t["fiscal_periods"]}

            def in_scope(a, pid, cc):
                p = pers[pid]
                if p["fiscal_year"] != fy or (ps and p["period_number"] not in ps):
                    return False
                if atype and a["account_type"] != atype or not atype and a["statement"] != "income_statement":
                    return False
                return not ccf or cc == ccf

            def key(a, cc):
                return {"account": lambda: a["account_code"], "cost_centre": lambda: cc, "pl_line": lambda: a["pl_line"],
                        "department": lambda: ccs[cc]["department"]}[grain]()

            acc: dict[Any, list] = {}
            for ln, h, a, p in _posted_lines(t):
                if in_scope(a, h["period_id"], ln["cost_centre_code"]):
                    x = acc.setdefault(key(a, ln["cost_centre_code"]), [0.0, 0.0, a["account_type"]])
                    x[0] += _type_amount(ln, a)
            for b in t["budgets"]:
                a = accts[b["account_code"]]
                if in_scope(a, b["period_id"], b["cost_centre_code"]):
                    x = acc.setdefault(key(a, b["cost_centre_code"]), [0.0, 0.0, a["account_type"]])
                    x[1] += b["budget_amount"]
            rows = []
            for k, (act, bud, ty) in sorted(acc.items()):
                var = act - bud
                if abs(var) < 0.005:
                    asmt = "on_budget"
                elif (var > 0) == (ty == "revenue"):
                    asmt = "favourable"
                else:
                    asmt = "unfavourable"
                rows.append([k, act, bud, var, asmt])
            return frame([kcol, "actual", "budget", "variance", "assessment"], rows)

        per = _p(fy, ps)
        scope = {"expense": "expense accounts", "revenue": "revenue accounts", None: "all income-statement accounts"}[atype]
        if ccf:
            scope += f" of cost centre {ccf}"
        w = {"account": "account", "cost_centre": "cost centre", "pl_line": "P&L line", "department": "department"}[grain]
        cols = f"{kcol}, actual, budget, variance, assessment"
        texts = {
            "formal": f"Compare actuals with budget for {scope} in {per}, by {w}. Actual = posted journal lines of those "
                      f"periods in the account type's natural sign (expense: debit - credit; revenue: credit - debit); "
                      f"budget = budgets.budget_amount; variance = actual - budget; assessment 'favourable' / "
                      f"'unfavourable' (overspend on expenses or shortfall on revenue is unfavourable), 'on_budget' when "
                      f"|variance| < 0.005. Include {w}s that have only a budget or only actuals. Return {cols}.",
            "conversational": f"How did we do against budget in {per} for {scope}, per {w}? Show actual, budget, the "
                              f"difference (actual minus budget) and whether it's good or bad news. Columns: {cols}.",
            "abbreviated": f"BvA {per}, {scope}, by {kcol}: actual (type sign, posted) vs budget, var = A - B, "
                           f"fav/unfav/on_budget -> {cols}",
            "business_terminology": f"Budget variance analysis, {per}: {scope} by {w}, variances expressed as actual "
                                    f"less budget with F/U flags per the account class (costs over budget = U, income "
                                    f"over budget = F). Columns: {cols}.",
            "compound": f"Total posted actuals by {w} for {scope} in {per} (natural sign), total the budget for the same "
                        f"scope, outer-combine the two with zeros for missing sides, compute actual - budget and label "
                        f"it: {cols}.",
        }
        if ps and len(ps) == 1:
            texts["ambiguous"] = (f"Give me last month's budget-vs-actual by {w} for {scope}, with variance and "
                                  f"favourable/unfavourable flags. Columns: {cols}.")
            as_of = add_days(fiscal_period_bounds(fy, ps[0], FY_START)[1], 5)
        else:
            as_of = None
        f.add(template="budget_vs_actual", task_type="budget_variance", category="calculation", difficulty="advanced",
              tables=["journal_headers", "journal_lines", "fiscal_periods", "chart_of_accounts", "budgets"] +
                     (["cost_centres"] if grain == "department" else []),
              texts=texts, oracle=oracle, fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": [kcol], "measures": ["actual", "budget", "variance", "assessment"],
                        "units": "GBP", "currency_basis": "GBP"},
              rule_ids=["ACC-003", "ACC-006", "ACC-008", "ACC-014"], eval_tags=["financial_edge_case"],
              params={"grain": grain, "account_type": atype, "fiscal_year": fy, "periods": list(ps) if ps else None,
                      "cost_centre": ccf},
              context={**({"as_of_date": as_of} if as_of else {}),
                       "definitions": {"variance assessment": (
                           "variance = actual - budget; assessment is 'on_budget' when |variance| < 0.005, otherwise "
                           "'unfavourable' for an overspend on expense accounts or a shortfall on revenue accounts and "
                           "'favourable' for an underspend on expenses or an excess on revenue")}})


def _t_pnl(f: SpecFactory) -> None:
    inst = [("period", 2024, None, None), ("quarter_gp", 2025, None, None), ("pl_line", 2023, None, None),
            ("cost_centre", 2024, None, None), ("period", 2025, (1, 2, 3, 4, 5, 6), "CC-100"), ("quarter_np", 2023, None, None),
            ("pl_line", 2025, (10, 11, 12), None)]
    for kind, fy, ps, ccf in inst:
        per_cond = f"p.fiscal_year = {fy}" + (f" AND p.period_number BETWEEN {ps[0]} AND {ps[-1]}" if ps else "")
        cc_cond = f" AND l.cost_centre_code = '{ccf}'" if ccf else ""
        base = (POSTED_JOIN + "JOIN fiscal_periods p ON p.period_id = h.period_id\n"
                f"WHERE h.status = 'posted' AND a.statement = 'income_statement' AND {per_cond}{cc_cond}\n")
        rev = "SUM(CASE WHEN a.account_type = 'revenue' THEN l.credit_amount - l.debit_amount ELSE 0 END)"
        exp = "SUM(CASE WHEN a.account_type = 'expense' THEN l.debit_amount - l.credit_amount ELSE 0 END)"
        cos = "SUM(CASE WHEN a.pl_line = 'cost_of_sales' THEN l.debit_amount - l.credit_amount ELSE 0 END)"
        opx = "SUM(CASE WHEN a.pl_line IN ('operating_expense', 'finance_cost') THEN l.debit_amount - l.credit_amount ELSE 0 END)"
        pd_base = (f"pids = fiscal_periods.loc[(fiscal_periods['fiscal_year'] == {fy})"
                   + (f" & fiscal_periods['period_number'].between({ps[0]}, {ps[-1]})" if ps else "") + "]\n"
                   "h = journal_headers[journal_headers['status'] == 'posted'].merge(pids[['period_id', 'period_number']], on='period_id')\n"
                   "l = journal_lines.merge(h, on='journal_id').merge(chart_of_accounts, on='account_code')\n"
                   "l = l[l['statement'] == 'income_statement']\n"
                   + (f"l = l[l['cost_centre_code'] == '{ccf}']\n" if ccf else "") +
                   "net = l['debit_amount'] - l['credit_amount']\n"
                   "l = l.assign(revenue=(-net).where(l['account_type'] == 'revenue', 0.0),\n"
                   "             expenses=net.where(l['account_type'] == 'expense', 0.0),\n"
                   "             cost_of_sales=net.where(l['pl_line'] == 'cost_of_sales', 0.0),\n"
                   "             operating_expenses=net.where(l['pl_line'].isin(['operating_expense', 'finance_cost']), 0.0))\n")
        if kind == "period":
            sql = (f"SELECT p.period_number, {rev} AS revenue, {exp} AS expenses, {rev} - {exp} AS net_profit\n" + base +
                   "GROUP BY p.period_number")
            pd_ = (pd_base + "result = l.groupby('period_number', as_index=False)[['revenue', 'expenses']].sum()\n"
                   "result['net_profit'] = result['revenue'] - result['expenses']\n")
            cols = ["period_number", "revenue", "expenses", "net_profit"]
        elif kind == "quarter_gp":
            sql = (f"SELECT (p.period_number + 2) / 3 AS fiscal_quarter, {rev} AS revenue, {cos} AS cost_of_sales,\n"
                   f"       {rev} - {cos} AS gross_profit, {opx} AS operating_expenses, {rev} - {exp} AS net_profit\n" + base +
                   "GROUP BY (p.period_number + 2) / 3")
            pd_ = (pd_base + "l['fiscal_quarter'] = (l['period_number'] + 2) // 3\n"
                   "result = l.groupby('fiscal_quarter', as_index=False)[['revenue', 'cost_of_sales', 'operating_expenses', 'expenses']].sum()\n"
                   "result['gross_profit'] = result['revenue'] - result['cost_of_sales']\n"
                   "result['net_profit'] = result['revenue'] - result['expenses']\n"
                   "result = result[['fiscal_quarter', 'revenue', 'cost_of_sales', 'gross_profit', 'operating_expenses', 'net_profit']]\n")
            cols = ["fiscal_quarter", "revenue", "cost_of_sales", "gross_profit", "operating_expenses", "net_profit"]
        elif kind == "quarter_np":
            sql = (f"SELECT (p.period_number + 2) / 3 AS fiscal_quarter, {rev} - {exp} AS net_profit\n" + base +
                   "GROUP BY (p.period_number + 2) / 3")
            pd_ = (pd_base + "l['fiscal_quarter'] = (l['period_number'] + 2) // 3\n"
                   "l['np'] = l['revenue'] - l['expenses']\n"
                   "result = l.groupby('fiscal_quarter', as_index=False)['np'].sum()\n")
            cols = ["fiscal_quarter", "net_profit"]
        elif kind == "pl_line":
            sql = (f"SELECT a.pl_line, SUM({TYPE_SIGN_SQL} * (l.debit_amount - l.credit_amount)) AS amount\n" + base +
                   "GROUP BY a.pl_line")
            pd_ = (pd_base + "l['amount'] = l['revenue'] + l['expenses']\n"
                   "result = l.groupby('pl_line', as_index=False)['amount'].sum()\n")
            cols = ["pl_line", "amount"]
        else:
            sql = (f"SELECT l.cost_centre_code, {rev} AS revenue, {exp} AS expenses, {rev} - {exp} AS contribution\n" + base +
                   "GROUP BY l.cost_centre_code")
            pd_ = (pd_base + "result = l.groupby('cost_centre_code', as_index=False, dropna=False)[['revenue', 'expenses']].sum()\n"
                   "result['contribution'] = result['revenue'] - result['expenses']\n")
            cols = ["cost_centre_code", "revenue", "expenses", "contribution"]

        def oracle(t, kind=kind, fy=fy, ps=ps, ccf=ccf, cols=cols):
            acc: dict[Any, list] = {}
            for ln, h, a, p in _posted_lines(t, fy=fy, periods=ps):
                if a is None or a["statement"] != "income_statement" or (ccf and ln["cost_centre_code"] != ccf):
                    continue
                k = {"period": lambda: p["period_number"], "quarter_gp": lambda: (p["period_number"] + 2) // 3,
                     "quarter_np": lambda: (p["period_number"] + 2) // 3, "pl_line": lambda: a["pl_line"],
                     "cost_centre": lambda: ln["cost_centre_code"]}[kind]()
                x = acc.setdefault(k, [0.0, 0.0, 0.0, 0.0])  # revenue, expenses, cos, opex
                if a["account_type"] == "revenue":
                    x[0] += -_dr_net(ln)
                else:
                    x[1] += _dr_net(ln)
                    if a["pl_line"] == "cost_of_sales":
                        x[2] += _dr_net(ln)
                    else:
                        x[3] += _dr_net(ln)
            items = sorted(acc.items(), key=lambda kv: str(kv[0]))
            if kind == "period":
                rows = [[k, r, e, r - e] for k, (r, e, c, o) in items]
            elif kind == "quarter_gp":
                rows = [[k, r, c, r - c, o, r - e] for k, (r, e, c, o) in items]
            elif kind == "quarter_np":
                rows = [[k, r - e] for k, (r, e, c, o) in items]
            elif kind == "pl_line":
                rows = [[k, r + e] for k, (r, e, c, o) in items]
            else:
                rows = [[k, r, e, r - e] for k, (r, e, c, o) in items]
            return frame(cols, rows)

        per = _p(fy, ps)
        who = f" for cost centre {ccf}" if ccf else ""
        ctext = ", ".join(cols)
        grain = {"period": "fiscal period number", "quarter_gp": "fiscal quarter", "quarter_np": "fiscal quarter",
                 "pl_line": "P&L line", "cost_centre": "cost centre"}[kind]
        texts = {
            "formal": f"Prepare the income statement{who} for {per} by {grain} from posted journals (periods via "
                      f"journal_headers.period_id): revenue = credit - debit on revenue accounts (returns reduce it), "
                      f"expenses = debit - credit on expense accounts"
                      + (", cost of sales = expense lines with pl_line 'cost_of_sales', operating expenses = "
                         "operating_expense and finance_cost lines, gross profit = revenue - cost of sales" if kind == "quarter_gp" else "")
                      + (", each P&L line in its natural sign" if kind == "pl_line" else "")
                      + f". Return {ctext}.",
            "conversational": f"What did the P&L look like{who} in {per}, broken down by {grain}? Posted journals only, "
                              f"revenue net of returns. Columns: {ctext}.",
            "abbreviated": f"P&L{who} {per} by {grain}, posted, rev = cr-dr, exp = dr-cr -> {ctext}",
            "business_terminology": f"Management P&L{who}, {per}, by {grain}: top line net of returns and allowances, "
                                    f"cost lines on a debit-positive basis. Columns: {ctext}.",
            "compound": f"Join posted journal lines to their period and account, keep income-statement accounts in "
                        f"{per}{who}, convert each line to revenue or expense with the type sign, aggregate by {grain} and "
                        f"derive the totals: {ctext}.",
        }
        if not ps:
            texts["ambiguous"] = (f"Show me last fiscal year's P&L{who} by {grain} (posted journals only). Columns: {ctext}.")
        f.add(template="pnl_by_period", task_type=f"income_statement_{kind}", category="aggregation",
              difficulty="intermediate" if kind in ("period", "pl_line", "quarter_np") else "advanced",
              tables=["journal_headers", "journal_lines", "fiscal_periods", "chart_of_accounts"], texts=texts,
              oracle=oracle, fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "GBP", "currency_basis": "GBP"},
              rule_ids=["ACC-003", "ACC-005", "ACC-006", "ACC-007", "ACC-014"],
              params={"kind": kind, "fiscal_year": fy, "periods": list(ps) if ps else None, "cost_centre": ccf},
              context={**({"as_of_date": add_days(f"{fy}-03-31", 20)} if not ps else {}),
                       "definitions": {"P&L lines": (
                           "revenue = credit - debit on revenue accounts; expenses = debit - credit on expense "
                           "accounts; cost_of_sales = expense lines with pl_line 'cost_of_sales'; operating_expenses "
                           "= expense lines with pl_line 'operating_expense' or 'finance_cost'; gross_profit = "
                           "revenue - cost_of_sales; net_profit = revenue - expenses")}})


def _t_reversals(f: SpecFactory) -> None:
    inst = [("pairs", 2024), ("pairs", 2025), ("unreversed", 2023), ("unreversed", 2025), ("late", None), ("multiple", None)]
    for kind, fy in inst:
        fjoin = "JOIN fiscal_periods p ON p.period_id = {a}.period_id\n"
        if kind == "pairs":
            sql = ("WITH rv AS (\n"
                   "  SELECT r.journal_id AS reversal_id, r.reversal_of AS original_id, r.posting_date AS reversal_date\n"
                   "  FROM journal_headers r " + fjoin.format(a="r") +
                   f"  WHERE r.source = 'reversal' AND r.status = 'posted' AND r.reversal_of IS NOT NULL AND p.fiscal_year = {fy}\n"
                   "), tot AS (\n  SELECT journal_id, SUM(debit_amount) AS total_debit FROM journal_lines GROUP BY journal_id\n"
                   "), fam AS (\n"
                   "  SELECT o.journal_id AS original_id, l.account_code, SUM(l.debit_amount - l.credit_amount) AS net\n"
                   "  FROM journal_headers o JOIN journal_lines l ON l.journal_id = o.journal_id\n"
                   "  WHERE o.journal_id IN (SELECT original_id FROM rv)\n  GROUP BY o.journal_id, l.account_code\n"
                   "  UNION ALL\n"
                   "  SELECT r.reversal_of, l.account_code, SUM(l.debit_amount - l.credit_amount)\n"
                   "  FROM journal_headers r JOIN journal_lines l ON l.journal_id = r.journal_id\n"
                   "  WHERE r.status = 'posted' AND r.source = 'reversal' AND r.reversal_of IN (SELECT original_id FROM rv)\n"
                   "  GROUP BY r.reversal_of, l.account_code\n"
                   "), chk AS (\n"
                   "  SELECT original_id, MAX(ABS(acct_net)) AS worst FROM (\n"
                   "    SELECT original_id, account_code, SUM(net) AS acct_net FROM fam GROUP BY original_id, account_code\n"
                   "  ) x GROUP BY original_id\n)\n"
                   "SELECT rv.reversal_id, rv.original_id, o.posting_date AS original_date, rv.reversal_date,\n"
                   "       ot.total_debit AS original_amount, rt.total_debit AS reversal_amount,\n"
                   "       CASE WHEN chk.worst < 0.005 THEN 1 ELSE 0 END AS fully_reversed\n"
                   "FROM rv JOIN journal_headers o ON o.journal_id = rv.original_id\n"
                   "JOIN tot ot ON ot.journal_id = rv.original_id JOIN tot rt ON rt.journal_id = rv.reversal_id\n"
                   "JOIN chk ON chk.original_id = rv.original_id")
            pd_ = (f"pids = fiscal_periods.loc[fiscal_periods['fiscal_year'] == {fy}, 'period_id']\n"
                   "posted_rev = journal_headers[(journal_headers['source'] == 'reversal') & (journal_headers['status'] == 'posted')\n"
                   "                             & journal_headers['reversal_of'].notna()]\n"
                   "rv = posted_rev[posted_rev['period_id'].isin(pids)]\n"
                   "tot = journal_lines.groupby('journal_id')['debit_amount'].sum()\n"
                   "ln = journal_lines.assign(net=journal_lines['debit_amount'] - journal_lines['credit_amount'])\n"
                   "orig = ln[ln['journal_id'].isin(rv['reversal_of'])].assign(original_id=lambda d: d['journal_id'])\n"
                   "revs = ln.merge(posted_rev[['journal_id', 'reversal_of']], on='journal_id')\n"
                   "revs = revs[revs['reversal_of'].isin(rv['reversal_of'])].assign(original_id=lambda d: d['reversal_of'])\n"
                   "fam = pd.concat([orig[['original_id', 'account_code', 'net']], revs[['original_id', 'account_code', 'net']]])\n"
                   "worst = fam.groupby(['original_id', 'account_code'])['net'].sum().abs().groupby('original_id').max()\n"
                   "o = journal_headers.set_index('journal_id')['posting_date']\n"
                   "result = pd.DataFrame({'reversal_id': rv['journal_id'].values, 'original_id': rv['reversal_of'].values,\n"
                   "                       'original_date': o.reindex(rv['reversal_of']).values,\n"
                   "                       'reversal_date': rv['posting_date'].values,\n"
                   "                       'original_amount': tot.reindex(rv['reversal_of']).values,\n"
                   "                       'reversal_amount': tot.reindex(rv['journal_id']).values,\n"
                   "                       'fully_reversed': (worst.reindex(rv['reversal_of']) < 0.005).values})\n")
            cols = ["reversal_id", "original_id", "original_date", "reversal_date", "original_amount", "reversal_amount",
                    "fully_reversed"]
            tables = ["journal_headers", "journal_lines", "fiscal_periods"]
        elif kind == "unreversed":
            sql = ("SELECT o.journal_id, o.posting_date, SUM(l.debit_amount) AS amount\n"
                   "FROM journal_headers o\nJOIN journal_lines l ON l.journal_id = o.journal_id\n" + fjoin.format(a="o") +
                   f"WHERE o.category = 'accrual' AND o.status = 'posted' AND p.fiscal_year = {fy}\n"
                   "  AND NOT EXISTS (SELECT 1 FROM journal_headers r WHERE r.reversal_of = o.journal_id AND r.status = 'posted')\n"
                   "GROUP BY o.journal_id, o.posting_date")
            pd_ = (f"pids = fiscal_periods.loc[fiscal_periods['fiscal_year'] == {fy}, 'period_id']\n"
                   "acc = journal_headers[(journal_headers['category'] == 'accrual') & (journal_headers['status'] == 'posted')\n"
                   "                      & journal_headers['period_id'].isin(pids)]\n"
                   "reversed_ids = journal_headers.loc[journal_headers['status'] == 'posted', 'reversal_of'].dropna()\n"
                   "acc = acc[~acc['journal_id'].isin(reversed_ids)]\n"
                   "amt = journal_lines.groupby('journal_id')['debit_amount'].sum().rename('amount')\n"
                   "result = acc[['journal_id', 'posting_date']].merge(amt.reset_index(), on='journal_id')\n")
            cols = ["journal_id", "posting_date", "amount"]
            tables = ["journal_headers", "journal_lines", "fiscal_periods"]
        elif kind == "late":
            sql = ("SELECT r.journal_id AS reversal_id, r.reversal_of AS original_id, o.period_id AS original_period,\n"
                   "       r.period_id AS reversal_period\n"
                   "FROM journal_headers r\nJOIN journal_headers o ON o.journal_id = r.reversal_of\n"
                   "JOIN fiscal_periods po ON po.period_id = o.period_id\nJOIN fiscal_periods pr ON pr.period_id = r.period_id\n"
                   "WHERE r.source = 'reversal' AND r.status = 'posted'\n"
                   "  AND (pr.fiscal_year * 12 + pr.period_number) - (po.fiscal_year * 12 + po.period_number) <> 1")
            pd_ = ("idx = fiscal_periods.set_index('period_id')\n"
                   "seq = idx['fiscal_year'] * 12 + idx['period_number']\n"
                   "r = journal_headers[(journal_headers['source'] == 'reversal') & (journal_headers['status'] == 'posted')]\n"
                   "r = r.merge(journal_headers[['journal_id', 'period_id']].rename(columns={'journal_id': 'reversal_of', 'period_id': 'original_period'}),\n"
                   "            on='reversal_of')\n"
                   "gap = seq.reindex(r['period_id']).values - seq.reindex(r['original_period']).values\n"
                   "r = r[gap != 1]\n"
                   "result = r[['journal_id', 'reversal_of', 'original_period', 'period_id']]\n")
            cols = ["reversal_id", "original_id", "original_period", "reversal_period"]
            tables = ["journal_headers", "fiscal_periods"]
        else:
            sql = ("SELECT reversal_of AS original_id, COUNT(*) AS posted_reversals\nFROM journal_headers\n"
                   "WHERE source = 'reversal' AND status = 'posted' AND reversal_of IS NOT NULL\n"
                   "GROUP BY reversal_of\nHAVING COUNT(*) > 1")
            pd_ = ("r = journal_headers[(journal_headers['source'] == 'reversal') & (journal_headers['status'] == 'posted')]\n"
                   "c = r.groupby('reversal_of').size()\n"
                   "result = c[c > 1].rename_axis('original_id').reset_index(name='posted_reversals')\n")
            cols = ["original_id", "posted_reversals"]
            tables = ["journal_headers"]

        def oracle(t, kind=kind, fy=fy, cols=cols):
            hdr = {h["journal_id"]: h for h in t["journal_headers"]}
            pers = {p["period_id"]: p for p in t["fiscal_periods"]}
            lines = defaultdict(list)
            for ln in t["journal_lines"]:
                lines[ln["journal_id"]].append(ln)
            revs = [h for h in t["journal_headers"] if h["source"] == "reversal" and h["status"] == "posted" and h["reversal_of"]]
            by_orig = defaultdict(list)
            for r in revs:
                by_orig[r["reversal_of"]].append(r)
            if kind == "pairs":
                rows = []
                for r in revs:
                    if pers[r["period_id"]]["fiscal_year"] != fy:
                        continue
                    oid = r["reversal_of"]
                    net: dict[str, float] = defaultdict(float)
                    for j in [oid] + [x["journal_id"] for x in by_orig[oid]]:
                        for ln in lines[j]:
                            net[ln["account_code"]] += _dr_net(ln)
                    full = all(abs(v) < 0.005 for v in net.values())
                    rows.append([r["journal_id"], oid, hdr[oid]["posting_date"], r["posting_date"],
                                 sum(x["debit_amount"] for x in lines[oid]), sum(x["debit_amount"] for x in lines[r["journal_id"]]),
                                 full])
                return frame(cols, rows)
            if kind == "unreversed":
                return frame(cols, [[h["journal_id"], h["posting_date"], sum(x["debit_amount"] for x in lines[h["journal_id"]])]
                                    for h in t["journal_headers"] if h["category"] == "accrual" and h["status"] == "posted"
                                    and pers[h["period_id"]]["fiscal_year"] == fy and not by_orig.get(h["journal_id"])])
            if kind == "late":
                def seq(pid):
                    p = pers[pid]
                    return p["fiscal_year"] * 12 + p["period_number"]
                return frame(cols, [[r["journal_id"], r["reversal_of"], hdr[r["reversal_of"]]["period_id"], r["period_id"]]
                                    for r in revs if r["reversal_of"] in hdr
                                    and seq(r["period_id"]) - seq(hdr[r["reversal_of"]]["period_id"]) != 1])
            return frame(cols, [[k, len(v)] for k, v in sorted(by_orig.items()) if len(v) > 1])

        ctext = ", ".join(cols)
        T = {
            "pairs": {
                "formal": f"Match every posted reversal journal (source 'reversal') posted in FY{fy} to the original it "
                          f"reverses (reversal_of): return {ctext}, where amounts are total debits of each journal and "
                          f"fully_reversed is true when, for every account, the original plus all its posted reversals "
                          f"net to zero (cent precision).",
                "conversational": f"For the reversals booked in FY{fy}, which journal did each one undo, when, for how much, "
                                  f"and did it fully cancel the original? Columns: {ctext}.",
                "abbreviated": f"FY{fy} posted reversals -> original, dates, total dr both, fully_reversed (net 0 per "
                               f"account incl all posted reversals) -> {ctext}",
                "business_terminology": f"Reversal reconciliation, FY{fy}: auto-reversal pairs with original and reversal "
                                        f"values and a full-reversal test across all reversing entries. Columns: {ctext}.",
                "compound": f"Find posted reversal journals in FY{fy}, join each to its original, total debits of both, "
                            f"then net original + all posted reversals by account and flag fully reversed when every net "
                            f"is zero: {ctext}.",
            },
            "unreversed": {
                "formal": f"List posted accrual journals (category 'accrual') in FY{fy} that have no posted reversal "
                          f"journal pointing to them. Return {ctext} (amount = total debits).",
                "conversational": f"Which FY{fy} accruals were never reversed? Give {ctext}.",
                "abbreviated": f"FY{fy} posted accruals w/o posted reversal -> {ctext}",
                "business_terminology": f"Unreversed accrual exceptions for FY{fy} (month-end accruals lacking the "
                                        f"day-one reversal). Columns: {ctext}.",
                "compound": f"Take posted FY{fy} accrual journals, anti-join to posted journals whose reversal_of points to "
                            f"them, and total each remaining accrual's debits: {ctext}.",
            },
            "late": {
                "formal": f"List posted reversal journals that are not posted in the period immediately following their "
                          f"original's period (period order = fiscal_year * 12 + period_number). Return {ctext}.",
                "conversational": f"Which reversals didn't land in the very next period after the thing they reverse? "
                                  f"{ctext}.",
                "abbreviated": f"posted reversals where period != original period + 1 -> {ctext}",
                "business_terminology": f"Reversal timing exceptions: reversing entries outside the next accounting "
                                        f"period. Columns: {ctext}.",
                "compound": f"Join each posted reversal to its original, convert both periods to a sequence number "
                            f"(fiscal_year*12 + period_number) and keep pairs whose gap is not 1: {ctext}.",
            },
            "multiple": {
                "formal": f"Identify original journals with more than one posted reversal journal. Return {ctext}.",
                "conversational": f"Has anything been reversed twice (or more)? Count posted reversals per original: "
                                  f"{ctext}.",
                "abbreviated": f"originals w/ >1 posted reversal -> {ctext}",
                "business_terminology": f"Duplicate-reversal exceptions: originals with multiple reversing entries. "
                                        f"Columns: {ctext}.",
                "compound": f"Group posted reversal journals by reversal_of and keep groups larger than one: {ctext}.",
            },
        }[kind]
        f.add(template="reversal_reconciliation", task_type=f"reversal_{kind}", category="reconciliation",
              difficulty="advanced" if kind in ("pairs", "late") else "intermediate", tables=tables, texts=T,
              oracle=oracle, fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "GBP"},
              rule_ids=["ACC-003", "ACC-009"] + (["ACC-014"] if fy or kind == "late" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind, "fiscal_year": fy})


def _t_expense_pivot(f: SpecFactory) -> None:
    inst = [("cost_centre_code", 2024, None), ("pl_line", 2025, None), ("department", 2023, None),
            ("account_code", 2024, "operating_expense"), ("cost_centre_code", 2025, "cost_of_sales")]
    for dim, fy, plf in inst:
        ksql = {"cost_centre_code": "l.cost_centre_code", "pl_line": "a.pl_line", "department": "c.department",
                "account_code": "l.account_code"}[dim]
        cj = "JOIN cost_centres c ON c.cost_centre_code = l.cost_centre_code\n" if dim == "department" else ""
        qcols = ",\n".join(f"       SUM(CASE WHEN (p.period_number + 2) / 3 = {q} THEN l.debit_amount - l.credit_amount ELSE 0 END) AS q{q}"
                           for q in range(1, 5))
        sql = (f"SELECT {ksql} AS {dim},\n{qcols}\n" + POSTED_JOIN + "JOIN fiscal_periods p ON p.period_id = h.period_id\n" + cj +
               f"WHERE h.status = 'posted' AND a.account_type = 'expense' AND p.fiscal_year = {fy}"
               + (f" AND a.pl_line = '{plf}'" if plf else "") + f"\nGROUP BY {ksql}")
        pd_ = (f"pids = fiscal_periods[fiscal_periods['fiscal_year'] == {fy}][['period_id', 'period_number']]\n"
               "h = journal_headers[journal_headers['status'] == 'posted'].merge(pids, on='period_id')\n"
               "l = journal_lines.merge(h, on='journal_id').merge(chart_of_accounts, on='account_code')\n"
               "l = l[l['account_type'] == 'expense']\n" + (f"l = l[l['pl_line'] == '{plf}']\n" if plf else "") +
               ("l = l.merge(cost_centres[['cost_centre_code', 'department']], on='cost_centre_code')\n" if dim == "department" else "") +
               "l['q'] = (l['period_number'] + 2) // 3\n"
               "l['amount'] = l['debit_amount'] - l['credit_amount']\n"
               f"pv = l.pivot_table(index='{dim}', columns='q', values='amount', aggfunc='sum', fill_value=0.0)\n"
               "pv = pv.reindex(columns=[1, 2, 3, 4], fill_value=0.0)\n"
               "pv.columns = ['q1', 'q2', 'q3', 'q4']\n"
               "result = pv.reset_index()\n")

        def oracle(t, dim=dim, fy=fy, plf=plf):
            ccs = {c["cost_centre_code"]: c for c in t["cost_centres"]}
            acc: dict[Any, list] = {}
            for ln, h, a, p in _posted_lines(t, fy=fy):
                if a is None or a["account_type"] != "expense" or (plf and a["pl_line"] != plf):
                    continue
                k = {"cost_centre_code": lambda: ln["cost_centre_code"], "pl_line": lambda: a["pl_line"],
                     "department": lambda: ccs[ln["cost_centre_code"]]["department"],
                     "account_code": lambda: ln["account_code"]}[dim]()
                acc.setdefault(k, [0.0] * 4)[(p["period_number"] + 2) // 3 - 1] += _dr_net(ln)
            return frame([dim, "q1", "q2", "q3", "q4"], [[k, *v] for k, v in sorted(acc.items(), key=lambda kv: str(kv[0]))])

        scope = f"{plf.replace('_', ' ')} expense accounts" if plf else "expense accounts"
        w = {"cost_centre_code": "cost centre", "pl_line": "P&L line", "department": "department",
             "account_code": "account"}[dim]
        cols = f"{dim}, q1, q2, q3, q4"
        texts = {
            "formal": f"Pivot posted FY{fy} spend on {scope} (debit - credit) with one row per {w} and one column per "
                      f"fiscal quarter (quarter = (period_number + 2) / 3; Q1 = April-June), 0 where empty. Return {cols}.",
            "conversational": f"Lay out FY{fy} {scope} by {w} and quarter, quarters across the top, zeros for gaps. "
                              f"Posted journals only. Columns: {cols}.",
            "abbreviated": f"FY{fy} {scope}, posted, dr-cr, rows {dim}, cols fiscal Q1..Q4 -> {cols}",
            "business_terminology": f"Quarterly cost phasing for FY{fy}: {scope} by {w} (debit-positive), zero-filled "
                                    f"matrix. Columns: {cols}.",
            "ambiguous": f"Show last fiscal year's {scope} by {w}, quarter by quarter. Columns: {cols}.",
            "compound": f"Join posted journal lines to periods and accounts, keep FY{fy} {scope}, derive the fiscal "
                        f"quarter from period_number, total debit - credit by {w} and quarter, then spread quarters into "
                        f"q1..q4: {cols}.",
        }
        f.add(template="expense_quarter_pivot", task_type="pivot_fiscal_quarter", category="reshaping",
              difficulty="intermediate",
              tables=["journal_headers", "journal_lines", "fiscal_periods", "chart_of_accounts"] +
                     (["cost_centres"] if dim == "department" else []),
              texts=texts, oracle=oracle, fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": [dim], "measures": ["q1", "q2", "q3", "q4"], "units": "GBP", "currency_basis": "GBP"},
              rule_ids=["ACC-003", "ACC-006", "ACC-014"], params={"dim": dim, "fiscal_year": fy, "pl_line": plf},
              context={"as_of_date": add_days(f"{fy}-03-31", 15)})


def _t_late_postings(f: SpecFactory) -> None:
    for kind, fy in (("list", None), ("list", 2024), ("by_year", None), ("adjustment_only", None), ("period_mismatch", None)):
        if kind == "period_mismatch":
            sql = ("SELECT h.journal_id, h.period_id, h.posting_date, p.start_date, p.end_date\n"
                   "FROM journal_headers h JOIN fiscal_periods p ON p.period_id = h.period_id\n"
                   "WHERE h.posting_date < p.start_date OR h.posting_date > p.end_date")
            pd_ = ("m = journal_headers.merge(fiscal_periods, on='period_id', suffixes=('', '_p'))\n"
                   "m = m[(m['posting_date'] < m['start_date']) | (m['posting_date'] > m['end_date'])]\n"
                   "result = m[['journal_id', 'period_id', 'posting_date', 'start_date', 'end_date']]\n")
            cols = ["journal_id", "period_id", "posting_date", "start_date", "end_date"]
            fixtures = VAL
        else:
            base = ("FROM journal_headers h JOIN fiscal_periods p ON p.period_id = h.period_id\n"
                    "WHERE h.status = 'posted' AND p.status = 'closed' AND h.entry_date > p.closed_on"
                    + (f" AND p.fiscal_year = {fy}" if fy else "") + (" AND h.source = 'adjustment'" if kind == "adjustment_only" else ""))
            pbase = ("m = journal_headers[journal_headers['status'] == 'posted'].merge(fiscal_periods, on='period_id', suffixes=('', '_p'))\n"
                     "m = m[(m['status_p'] == 'closed') & (m['entry_date'] > m['closed_on'])]\n"
                     + (f"m = m[m['fiscal_year'] == {fy}]\n" if fy else "") + ("m = m[m['source'] == 'adjustment']\n" if kind == "adjustment_only" else ""))
            if kind == "by_year":
                sql = ("SELECT p.fiscal_year, COUNT(*) AS late_journals,\n"
                       "       MAX(CAST(julianday(h.entry_date) - julianday(p.closed_on) AS INTEGER)) AS max_days_late\n" + base +
                       "\nGROUP BY p.fiscal_year")
                pd_ = (pbase + "m['days_late'] = (m['entry_date'] - m['closed_on']).dt.days\n"
                       "result = m.groupby('fiscal_year').agg(late_journals=('journal_id', 'count'), max_days_late=('days_late', 'max')).reset_index()\n")
                cols = ["fiscal_year", "late_journals", "max_days_late"]
            else:
                sql = ("SELECT h.journal_id, h.period_id, p.closed_on, h.entry_date,\n"
                       "       CAST(julianday(h.entry_date) - julianday(p.closed_on) AS INTEGER) AS days_late\n" + base)
                pd_ = (pbase + "m['days_late'] = (m['entry_date'] - m['closed_on']).dt.days\n"
                       "result = m[['journal_id', 'period_id', 'closed_on', 'entry_date', 'days_late']]\n")
                cols = ["journal_id", "period_id", "closed_on", "entry_date", "days_late"]
            fixtures = FX3

        def oracle(t, kind=kind, fy=fy, cols=cols):
            pers = {p["period_id"]: p for p in t["fiscal_periods"]}
            if kind == "period_mismatch":
                return frame(cols, [[h["journal_id"], h["period_id"], h["posting_date"], pers[h["period_id"]]["start_date"],
                                     pers[h["period_id"]]["end_date"]] for h in t["journal_headers"]
                                    if not pers[h["period_id"]]["start_date"] <= h["posting_date"] <= pers[h["period_id"]]["end_date"]])
            rows, acc = [], {}
            for h in t["journal_headers"]:
                p = pers[h["period_id"]]
                if h["status"] != "posted" or p["status"] != "closed" or not h["entry_date"] > p["closed_on"]:
                    continue
                if fy and p["fiscal_year"] != fy or kind == "adjustment_only" and h["source"] != "adjustment":
                    continue
                late = days_between(p["closed_on"], h["entry_date"])
                if kind == "by_year":
                    x = acc.setdefault(p["fiscal_year"], [0, 0])
                    x[0] += 1
                    x[1] = max(x[1], late)
                else:
                    rows.append([h["journal_id"], h["period_id"], p["closed_on"], h["entry_date"], late])
            if kind == "by_year":
                rows = [[k, *v] for k, v in sorted(acc.items())]
            return frame(cols, rows)

        ctext = ", ".join(cols)
        scope = (f" in FY{fy}" if fy else "") + (" from source 'adjustment'" if kind == "adjustment_only" else "")
        if kind == "period_mismatch":
            texts = {
                "formal": f"List journals (any status) whose posting_date lies outside the start_date..end_date of the "
                          f"period they are assigned to. Return {ctext}.",
                "conversational": f"Are any journals sitting in the wrong period, i.e. dated outside it? {ctext}.",
                "abbreviated": f"journals w/ posting_date not in their period's range -> {ctext}",
                "business_terminology": f"Period-assignment integrity exceptions (posting date vs period calendar). "
                                        f"Columns: {ctext}.",
                "compound": f"Join journal headers to fiscal_periods on period_id and keep rows whose posting_date is "
                            f"before start_date or after end_date: {ctext}.",
            }
        elif kind == "by_year":
            texts = {
                "formal": f"Count posted journals entered after their (closed) period's closed_on date, by fiscal year, "
                          f"with the maximum days late (entry_date - closed_on). Return {ctext}.",
                "conversational": f"How many late postings into closed periods did we have each fiscal year, and what was "
                                  f"the worst delay in days? {ctext}.",
                "abbreviated": f"posted journals entry_date > closed_on of closed period, by FY: count, max days -> {ctext}",
                "business_terminology": f"Close-discipline KPI: post-close entries by fiscal year and worst lag. "
                                        f"Columns: {ctext}.",
                "compound": f"Join posted journals to their period, keep closed periods where entry_date is after "
                            f"closed_on, then count and take the maximum lag per fiscal year: {ctext}.",
            }
        else:
            texts = {
                "formal": f"List posted journals{scope} that were entered after their period was closed (period status "
                          f"'closed' and entry_date > closed_on), with days_late = entry_date - closed_on. Return {ctext}.",
                "conversational": f"Which posted journals{scope} were keyed into a period after it had been closed? Show "
                                  f"{ctext}.",
                "abbreviated": f"late postings{scope}: closed period, entry_date > closed_on -> {ctext}",
                "business_terminology": f"Post-close journal exceptions{scope} for the audit file (entries after period "
                                        f"lock). Columns: {ctext}.",
                "compound": f"Join posted journals{scope} to fiscal_periods, keep closed periods with entry_date after "
                            f"closed_on, compute the lag in days: {ctext}.",
            }
        f.add(template="period_close_controls", task_type=f"late_posting_{kind}", category="validation",
              difficulty="intermediate", tables=["journal_headers", "fiscal_periods"], texts=texts, oracle=oracle,
              fixtures=fixtures, sql=sql, pandas=pd_,
              contract={"output_grain": cols[:1], "measures": cols[1:], "units": "days"},
              rule_ids=["ACC-010", "ACC-014"] + (["ACC-003"] if kind != "period_mismatch" else []),
              eval_tags=["financial_edge_case"], params={"kind": kind, "fiscal_year": fy})


def _t_duplicates(f: SpecFactory) -> None:
    for kind in ("list", "by_category", "fy2024"):
        base = ("WITH tot AS (\n  SELECT h.journal_id, h.reference, h.posting_date, h.category, SUM(l.debit_amount) AS total_debit\n"
                "  FROM journal_headers h JOIN journal_lines l ON l.journal_id = h.journal_id\n"
                "  WHERE h.status = 'posted' AND h.reference IS NOT NULL"
                + (" AND h.posting_date BETWEEN '2023-04-01' AND '2024-03-31'" if kind == "fy2024" else "") +
                "\n  GROUP BY h.journal_id, h.reference, h.posting_date, h.category\n), d AS (\n"
                "  SELECT reference, posting_date, total_debit, COUNT(*) AS journal_count, MIN(category) AS category\n"
                "  FROM tot GROUP BY reference, posting_date, total_debit HAVING COUNT(*) > 1\n)\n")
        pbase = ("h = journal_headers[(journal_headers['status'] == 'posted') & journal_headers['reference'].notna()]\n"
                 + ("h = h[(h['posting_date'] >= '2023-04-01') & (h['posting_date'] <= '2024-03-31')]\n" if kind == "fy2024" else "") +
                 "tot = journal_lines.merge(h[['journal_id', 'reference', 'posting_date', 'category']], on='journal_id')\n"
                 "tot = tot.groupby(['journal_id', 'reference', 'posting_date', 'category'], as_index=False)['debit_amount'].sum()\n"
                 "d = tot.groupby(['reference', 'posting_date', 'debit_amount']).agg(journal_count=('journal_id', 'count'),\n"
                 "                                                                category=('category', 'min')).reset_index()\n"
                 "d = d[d['journal_count'] > 1]\n")
        if kind == "by_category":
            sql = base + "SELECT category, COUNT(*) AS duplicate_groups, SUM(total_debit * (journal_count - 1)) AS duplicated_value\nFROM d\nGROUP BY category"
            pd_ = pbase + ("d['dup_value'] = d['debit_amount'] * (d['journal_count'] - 1)\n"
                           "result = d.groupby('category').agg(duplicate_groups=('reference', 'count'), duplicated_value=('dup_value', 'sum')).reset_index()\n")
            cols = ["category", "duplicate_groups", "duplicated_value"]
        else:
            sql = base + "SELECT reference, posting_date, total_debit, journal_count FROM d"
            pd_ = pbase + "result = d[['reference', 'posting_date', 'debit_amount', 'journal_count']]\n"
            cols = ["reference", "posting_date", "total_debit", "journal_count"]

        def oracle(t, kind=kind, cols=cols):
            tot: dict[str, list] = {}
            hdr = {h["journal_id"]: h for h in t["journal_headers"] if h["status"] == "posted" and h["reference"] is not None
                   and (kind != "fy2024" or "2023-04-01" <= h["posting_date"] <= "2024-03-31")}
            for ln in t["journal_lines"]:
                if ln["journal_id"] in hdr:
                    tot.setdefault(ln["journal_id"], [0.0])[0] += ln["debit_amount"]
            groups: dict[tuple, list] = defaultdict(list)
            for jid, (td,) in tot.items():
                h = hdr[jid]
                groups[(h["reference"], h["posting_date"], td)].append(h["category"])
            dups = {k: v for k, v in groups.items() if len(v) > 1}
            if kind == "by_category":
                acc: dict[str, list] = {}
                for (ref, d, td), cats in dups.items():
                    x = acc.setdefault(min(cats), [0, 0.0])
                    x[0] += 1
                    x[1] += td * (len(cats) - 1)
                return frame(cols, [[k, *v] for k, v in sorted(acc.items())])
            return frame(cols, [[r, d, td, len(v)] for (r, d, td), v in sorted(dups.items())])

        ctext = ", ".join(cols)
        scope = " posted in FY2024 (2023-04-01 to 2024-03-31)" if kind == "fy2024" else ""
        texts = {
            "formal": (f"Detect suspected duplicate journals{scope}: posted journals with a non-null reference that share "
                       f"reference, posting_date and total debit. " +
                       (f"Summarise by journal category: number of duplicate groups and duplicated value (total_debit x "
                        f"(journal_count - 1)). Return {ctext}." if kind == "by_category" else f"Return {ctext}.")),
            "conversational": f"Did anything get posted twice{scope}? Same reference, same date, same total. " +
                              ("Per category, how many groups and how much extra value? " if kind == "by_category" else "") +
                              f"Columns: {ctext}.",
            "abbreviated": f"dup journals{scope} key (reference, posting_date, total dr), posted -> {ctext}",
            "business_terminology": f"Duplicate-posting control{scope} on the documented key (document reference, "
                                    f"posting date, journal value). Columns: {ctext}.",
            "compound": f"Total debits per posted journal with a reference{scope}, group by reference, posting_date and "
                        f"total, keep groups with more than one journal" +
                        (", then aggregate groups and excess value by category" if kind == "by_category" else "") +
                        f": {ctext}.",
        }
        f.add(template="duplicate_journal_detection", task_type="duplicate_detection", category="validation",
              difficulty="intermediate", tables=["journal_headers", "journal_lines"], texts=texts, oracle=oracle,
              fixtures=VAL, sql=sql, pandas=pd_, contract={"output_grain": cols[:1], "measures": cols[1:], "units": "GBP"},
              rule_ids=["ACC-003", "ACC-011"], eval_tags=["financial_edge_case"], params={"kind": kind})


def _t_range_filter(f: SpecFactory) -> None:
    inst = [("6000", "7000", "2024-02-26", "2024-03-01"), ("4000", "5000", "2024-03-29", "2024-04-02"),
            ("1000", "2000", "2023-03-31", "2023-03-31"), ("5000", "6000", "2024-12-30", "2025-01-02"),
            ("2000", "3000", "2022-09-29", "2022-10-03"), ("7000", "8000", "2023-06-29", "2023-07-03")]
    for lo_c, hi_c, lo, hi in inst:
        sql = ("SELECT l.journal_id, h.posting_date, l.account_code, l.debit_amount, l.credit_amount\n"
               "FROM journal_lines l\nJOIN journal_headers h ON h.journal_id = l.journal_id\n"
               f"WHERE h.status = 'posted' AND l.account_code >= '{lo_c}' AND l.account_code < '{hi_c}'\n"
               f"  AND h.posting_date BETWEEN '{lo}' AND '{hi}'")
        pd_ = (f"h = journal_headers[(journal_headers['status'] == 'posted') & (journal_headers['posting_date'] >= '{lo}')\n"
               f"                    & (journal_headers['posting_date'] <= '{hi}')]\n"
               "l = journal_lines.merge(h[['journal_id', 'posting_date']], on='journal_id')\n"
               f"l = l[(l['account_code'] >= '{lo_c}') & (l['account_code'] < '{hi_c}')]\n"
               "result = l[['journal_id', 'posting_date', 'account_code', 'debit_amount', 'credit_amount']]\n")

        def oracle(t, lo_c=lo_c, hi_c=hi_c, lo=lo, hi=hi):
            return frame(["journal_id", "posting_date", "account_code", "debit_amount", "credit_amount"],
                         [[ln["journal_id"], h["posting_date"], ln["account_code"], ln["debit_amount"], ln["credit_amount"]]
                          for ln, h, a, p in _posted_lines(t, lo=lo, hi=hi) if lo_c <= ln["account_code"] < hi_c])

        cols = "journal_id, posting_date, account_code, debit_amount, credit_amount"
        texts = {
            "formal": f"List posted journal lines on accounts whose text code is from '{lo_c}' up to but excluding "
                      f"'{hi_c}' (string comparison; codes are text) with posting dates {lo} to {hi} inclusive. Return "
                      f"{cols}.",
            "conversational": f"Show me the posted lines in the {lo_c[0]}xxx account range dated {lo} through {hi}: "
                              f"{cols}.",
            "abbreviated": f"posted lines, account_code in ['{lo_c}','{hi_c}') as text, {lo}..{hi} -> {cols}",
            "business_terminology": f"GL detail extract for the {lo_c}-series accounts, cut-off window {lo} to {hi}, "
                                    f"posted entries only. Columns: {cols}.",
            "compound": f"Keep posted journals dated {lo}..{hi}, join their lines, filter account_code >= '{lo_c}' and < "
                        f"'{hi_c}' as strings, output {cols}.",
        }
        f.add(template="account_range_filter", task_type="text_code_range_filter", category="filtering",
              difficulty="basic", tables=["journal_headers", "journal_lines"], texts=texts, oracle=oracle,
              fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": ["journal_id", "account_code"], "measures": ["debit_amount", "credit_amount"],
                        "units": "GBP"},
              rule_ids=["ACC-001", "ACC-003", "ACC-012", "ACC-014"], eval_tags=["financial_edge_case"],
              params={"code_from": lo_c, "code_to": hi_c, "start": lo, "end": hi})


def _t_equation(f: SpecFactory) -> None:
    for d in ("2023-03-31", "2024-02-29", "2024-03-31", "2024-12-31", "2025-03-31"):
        sql = ("WITH b AS (\n  SELECT a.account_type, SUM(l.debit_amount - l.credit_amount) AS dr_net\n" + "  " +
               POSTED_JOIN.replace("\n", "\n  ") + f"WHERE h.status = 'posted' AND h.posting_date <= '{d}'\n"
               "  GROUP BY a.account_type\n)\n"
               "SELECT SUM(CASE WHEN account_type = 'asset' THEN dr_net ELSE 0 END) AS total_assets,\n"
               "       SUM(CASE WHEN account_type = 'liability' THEN -dr_net ELSE 0 END) AS total_liabilities,\n"
               "       SUM(CASE WHEN account_type = 'equity' THEN -dr_net ELSE 0 END) AS total_equity,\n"
               "       SUM(CASE WHEN account_type IN ('revenue', 'expense') THEN -dr_net ELSE 0 END) AS cumulative_profit,\n"
               "       SUM(dr_net) AS imbalance\nFROM b")
        pd_ = (f"h = journal_headers[(journal_headers['status'] == 'posted') & (journal_headers['posting_date'] <= '{d}')]\n"
               "l = journal_lines.merge(h[['journal_id']], on='journal_id').merge(chart_of_accounts[['account_code', 'account_type']], on='account_code')\n"
               "b = (l['debit_amount'] - l['credit_amount']).groupby(l['account_type']).sum()\n"
               "assets = b.get('asset', 0.0)\nliab = -b.get('liability', 0.0)\nequity = -b.get('equity', 0.0)\n"
               "profit = -(b.get('revenue', 0.0) + b.get('expense', 0.0))\n"
               "result = pd.DataFrame([[assets, liab, equity, profit, assets - liab - equity - profit]],\n"
               "                      columns=['total_assets', 'total_liabilities', 'total_equity', 'cumulative_profit', 'imbalance'])\n")

        def oracle(t, d=d):
            tot = defaultdict(float)
            for ln, h, a, p in _posted_lines(t, upto=d):
                if a is not None:
                    tot[a["account_type"]] += _type_amount(ln, a)
            profit = tot["revenue"] - tot["expense"]
            return frame(["total_assets", "total_liabilities", "total_equity", "cumulative_profit", "imbalance"],
                         [[tot["asset"], tot["liability"], tot["equity"], profit,
                           tot["asset"] - tot["liability"] - tot["equity"] - profit]])

        cols = "total_assets, total_liabilities, total_equity, cumulative_profit, imbalance"
        texts = {
            "formal": f"Test the accounting equation as at {d} on posted journals: total assets (debit - credit), total "
                      f"liabilities and total equity (credit - debit), cumulative profit since inception (revenue credit - "
                      f"debit less expense debit - credit; no closing entries exist) and imbalance = assets - liabilities "
                      f"- equity - cumulative profit. Return one row: {cols}.",
            "conversational": f"Do the books balance at {d}? Give me assets, liabilities, equity, the profit we've made "
                              f"since the ledger started, and whatever's left over: {cols}.",
            "abbreviated": f"A = L + E + cum. profit check @ {d}, posted -> {cols}",
            "business_terminology": f"Balance-sheet integrity check at {d}: assets vs liabilities, equity and unappropriated "
                                    f"profit (nothing closed to retained earnings), residual shown as imbalance. "
                                    f"Columns: {cols}.",
            "compound": f"Sum debit - credit by account type over posted journals dated up to {d}, flip the sign for "
                        f"credit-natured types, compute profit as revenue minus expenses, and the residual of the "
                        f"equation: {cols}.",
        }
        if d.endswith("03-31"):
            texts["ambiguous"] = (f"Check that the balance sheet balances at the most recent fiscal year end, showing the "
                                  f"pieces of the equation and any residual. Columns: {cols}.")
        f.add(template="accounting_equation_check", task_type="accounting_equation", category="calculation",
              difficulty="advanced", tables=["journal_headers", "journal_lines", "chart_of_accounts"], texts=texts,
              oracle=oracle, fixtures=FX3, sql=sql, pandas=pd_,
              contract={"output_grain": [], "measures": cols.split(", "), "units": "GBP", "currency_basis": "GBP"},
              rule_ids=["ACC-003", "ACC-005", "ACC-006", "ACC-013"], params={"as_of": d},
              context={"as_of_date": add_days(d, 12) if d.endswith("03-31") else d})


def build_specs(fixtures: dict[str, Fixture], rng: random.Random):
    f = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, BASE_CONTEXT, RULES)
    for builder in (_t_trial_balance, _t_unbalanced, _t_posting_controls, _t_budget, _t_pnl, _t_reversals,
                    _t_expense_pivot, _t_late_postings, _t_duplicates, _t_range_filter, _t_equation):
        builder(f)
    for s in f.specs:
        s.fixtures = [x if x.startswith(DB_ID + "__") else f"{DB_ID}__{x}" for x in s.fixtures]
        missing = [x for x in s.fixtures if x not in fixtures]
        if missing:
            raise ValueError(f"{s.family_id}: unknown fixtures {missing}")
    return f.specs
