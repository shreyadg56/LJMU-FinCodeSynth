"""Typed pilot fixtures: one clean and one edge-case fixture per workflow, plus the two follow-up fixtures.

Every fixture is a :class:`tasks.fixtures.Fixture` (typed columns, real NULLs) and is materialised once by
:func:`tasks.fixtures.materialise` into ``<table>.csv`` (what the Pandas references load) and
``fixture.sqlite`` (what the SQL references query) from the *same* rows, so both languages see identical data.

* **clean** fixtures are seeded and realistic (no duplicates, unknown keys or missing measures; NULL only where
  the domain requires it, e.g. ``posting_date`` of a pending transaction). Generator invariants that the
  negative controls rely on are asserted (see ``_check_*``).
* **edge** fixtures are small, hand-written and hand-checkable; each row carries the reason it is there in
  ``business_context["defects"]``. Edge fixtures with an unknown account are materialised with
  ``enforce_fk=False`` (the foreign key is still declared), as for the corpus' quality fixtures.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..tasks.fixtures import Fixture, Table, materialise
from .contracts import (
    ACCOUNTS_COLUMNS, BRANCHES_COLUMNS, PILOT_SEED, PT_CLEAN, PT_EDGE, PT_FISCAL, RM_CLEAN, RM_EDGE, RM_MISSING,
    SALES_LINES_COLUMNS, TRANSACTIONS_COLUMNS,
)

__all__ = ["FIXTURE_WORKFLOW", "build_fixtures", "materialise_all", "posted_totals_clean", "posted_totals_edge",
           "posted_totals_fiscal_boundary", "regional_margin_clean", "regional_margin_edge",
           "regional_margin_missing_values"]

FIXTURE_WORKFLOW = {PT_CLEAN: "posted_totals", PT_EDGE: "posted_totals", PT_FISCAL: "fiscal_boundary",
                    RM_CLEAN: "regional_margin", RM_EDGE: "regional_margin", RM_MISSING: "missing_values"}
_FK_ENFORCED = {PT_CLEAN: True, PT_EDGE: False, PT_FISCAL: True, RM_CLEAN: True, RM_EDGE: True, RM_MISSING: True}

N_FEED_ROWS = 300  # seeded transaction rows of the clean banking fixture
N_SALES_LINES = 180  # seeded invoice lines of the clean retail fixture

_TXN_KEYS = [c.name for c in TRANSACTIONS_COLUMNS]
_ACC_KEYS = [c.name for c in ACCOUNTS_COLUMNS]
_BR_KEYS = [c.name for c in BRANCHES_COLUMNS]
_SL_KEYS = [c.name for c in SALES_LINES_COLUMNS]


def _rows(keys: list[str], values: list[tuple]) -> list[dict[str, Any]]:
    return [dict(zip(keys, v, strict=True)) for v in values]


def _banking(fid: str, kind: str, description: str, accounts: list[dict], txns: list[dict],
             context: dict[str, Any]) -> Fixture:
    return Fixture(fid, {
        "accounts": Table("accounts", ACCOUNTS_COLUMNS, accounts, "account master, one row per account"),
        "transactions": Table("transactions", TRANSACTIONS_COLUMNS, txns,
                              "raw transaction feed, one row per delivered record"),
    }, description=description, kind=kind, business_context=context)


def _retail(fid: str, kind: str, description: str, branches: list[dict], lines: list[dict],
            context: dict[str, Any]) -> Fixture:
    return Fixture(fid, {
        "branches": Table("branches", BRANCHES_COLUMNS, branches, "branch master, one row per branch"),
        "sales_lines": Table("sales_lines", SALES_LINES_COLUMNS, lines, "invoice lines, one row per line"),
    }, description=description, kind=kind, business_context=context)


def _business_days(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _roll_to_weekday(d: date) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _dec(x: float | None) -> Decimal:
    return Decimal(repr(x)) if x is not None else Decimal(0)


# ===================================================================== workflow 1: posted totals – clean
def posted_totals_clean(seed: int = PILOT_SEED) -> Fixture:
    """``N_FEED_ROWS`` seeded feed rows plus six quarter-end postings over 2025-01-02 … 2025-09-30, 12 accounts."""
    rng = random.Random(seed * 100 + 1)
    types = ("current", "savings", "business")
    regions = ("London", "Manchester", "Leeds", "Edinburgh")
    accounts = []
    for i in range(12):
        opened = date(2016, 1, 4) + timedelta(days=rng.randrange(0, 3000))
        accounts.append({"account_id": f"ACC-{1001 + i}", "account_type": types[i % 3],
                         "branch_region": regions[(i // 3) % 4], "opened_date": opened.isoformat()})
    days = _business_days(date(2025, 1, 2), date(2025, 9, 30))
    drafts: list[tuple[date, date | None, str]] = []
    for _ in range(N_FEED_ROWS):
        txn_date = rng.choice(days)
        status = rng.choices(("posted", "pending", "failed", "reversed"), weights=(82, 7, 5, 6))[0]
        posting = _roll_to_weekday(txn_date + timedelta(days=rng.choice((0, 0, 0, 1, 1, 2, 3)))) \
            if status in ("posted", "reversed") else None
        drafts.append((txn_date, posting, status))
    # quarter-end activity (ordinary in a ledger; it exercises the fiscal-period follow-up on clean data)
    for txn_date, posting in (("2025-03-31", "2025-03-31"), ("2025-03-31", "2025-04-01"), ("2025-04-01", "2025-04-01"),
                              ("2025-06-30", "2025-06-30"), ("2025-06-30", "2025-07-01"), ("2025-07-01", "2025-07-01")):
        drafts.append((date.fromisoformat(txn_date), date.fromisoformat(posting), "posted"))
    drafts.sort(key=lambda d: d[0])
    txns = []
    for i, (txn_date, posting, status) in enumerate(drafts, start=1):
        acc = rng.choice(accounts)
        currency = rng.choices(("GBP", "EUR", "USD"), weights=(60, 20, 20))[0]
        txns.append({"line_id": i, "txn_id": f"T{25000 + i}", "account_id": acc["account_id"],
                     "txn_date": txn_date.isoformat(), "posting_date": posting.isoformat() if posting else None,
                     "status": status, "currency": currency, "amount": round(rng.uniform(5, 2500), 2)})
    fx = _banking(PT_CLEAN, "clean", "Seeded transaction feed for 12 accounts (3 account types x 4 branch regions), "
                  "2025-01-02 to 2025-09-30, three currencies; no duplicates, unknown accounts or missing measures.",
                  accounts, txns, {"seed": seed, "defects": [],
                                   "notes": ["posting_date is NULL exactly on pending and failed rows (never posted)",
                                             "six quarter-end postings (31 Mar, 1 Apr, 30 Jun, 1 Jul) are included"]})
    _check_posted_totals_clean(fx)
    return fx


def _check_posted_totals_clean(fx: Fixture) -> None:
    t = fx.rows()
    accts = {a["account_id"]: a for a in t["accounts"]}
    ids = [r["txn_id"] for r in t["transactions"]]
    assert len(ids) == len(set(ids)), "clean feed must not repeat a txn_id"
    assert all(r["account_id"] in accts and r["currency"] and r["amount"] is not None for r in t["transactions"])
    assert all((r["posting_date"] is None) == (r["status"] in ("pending", "failed")) for r in t["transactions"])
    posted = [r for r in t["transactions"] if r["status"] == "posted"]
    groups = {(accts[r["account_id"]]["account_type"], r["currency"]) for r in posted}
    assert len(groups) == 9, "every account type must have posted activity in every currency"
    by_type = {}
    for g in groups:
        by_type.setdefault(g[0], set()).add(g[1])
    assert all(len(v) > 1 for v in by_type.values()), "cross-currency control needs mixed currencies per type"
    non_posted = [(accts[r["account_id"]]["account_type"], r["currency"]) for r in t["transactions"]
                  if r["status"] != "posted"]
    assert non_posted and set(non_posted) <= groups
    for start, end in (("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30")):
        per_group: dict[tuple, int] = {}
        for r in posted:
            if start <= r["posting_date"] <= end:
                k = (accts[r["account_id"]]["account_type"], r["currency"])
                per_group[k] = per_group.get(k, 0) + 1
        assert set(per_group) == groups and min(per_group.values()) >= 2, \
            f"every group needs >= 2 posted transactions in {start}..{end}"


# ===================================================================== workflow 1: posted totals – edge
_PT_EDGE_ACCOUNTS = [
    ("ACC-001", "savings", "London", "2019-03-01"),
    ("ACC-002", "savings", "Manchester", "2020-07-15"),
    ("ACC-003", "current", "London", "2018-11-20"),
    ("ACC-004", "current", "Edinburgh", "2021-02-01"),
    ("ACC-005", "business", "Leeds", "2022-05-09"),
]
# line_id, txn_id, account_id, txn_date, posting_date, status, currency, amount
_PT_EDGE_TXNS = [
    (1, "T001", "ACC-001", "2025-01-06", "2025-01-06", "posted", "USD", 100.0),
    (2, "T002", "ACC-002", "2025-01-07", "2025-01-08", "posted", "USD", 250.0),
    (3, "T001", "ACC-001", "2025-01-06", "2025-01-06", "posted", "USD", 100.0),
    (4, "T003", "ACC-001", "2025-01-09", "2025-01-09", "posted", "EUR", 80.0),
    (5, "T004", "ACC-003", "2025-01-10", "2025-01-10", "posted", "USD", 40.0),
    (6, "T005", "ACC-004", "2025-01-10", "2025-01-13", "posted", "USD", 60.0),
    (7, "T006", "ACC-003", "2025-01-13", "2025-01-13", "posted", "USD", 75.0),
    (8, "T006", "ACC-003", "2025-01-13", "2025-01-13", "posted", "USD", 57.0),
    (9, "T007", "ACC-999", "2025-01-14", "2025-01-14", "posted", "USD", 500.0),
    (10, "T008", "ACC-002", "2025-01-14", None, "pending", "USD", 300.0),
    (11, "T009", "ACC-005", "2025-01-15", None, "failed", "GBP", 120.0),
    (12, "T010", "ACC-003", "2025-01-15", "2025-01-15", "posted", None, 30.0),
    (13, "T011", "ACC-004", "2025-01-16", "2025-01-16", "posted", "EUR", None),
    (14, "T012", "ACC-005", "2025-01-16", "2025-01-16", "posted", "GBP", 1000.0),
    (15, "T013", "ACC-001", "2025-01-17", "2025-01-17", "reversed", "EUR", 45.0),
]
_PT_EDGE_DEFECTS = [
    "lines 1 and 3: exact duplicate of T001 (savings/USD 100.00) - counted once",
    "line 4: T003 is a EUR savings transaction - must stay a separate group from savings/USD",
    "lines 7 and 8: conflicting duplicate T006 (75.00 vs 57.00) - excluded entirely",
    "line 9: T007 references ACC-999, which is not in accounts - excluded",
    "lines 10, 11, 15: pending, failed and reversed rows - excluded",
    "line 12: posted T010 with NULL currency - excluded",
    "line 13: posted T011 with NULL amount - excluded (current/EUR then has no qualifying transaction)",
    "savings/USD (London, Manchester) and current/USD (London, Edinburgh) span two branch regions each",
]


def posted_totals_edge() -> Fixture:
    return _banking(PT_EDGE, "edge", "Hand-checkable feed: exact and conflicting duplicates, an unknown account, "
                    "non-posted rows, NULL currency and NULL amount, mixed currencies and branch regions within one "
                    "account type.", _rows(_ACC_KEYS, _PT_EDGE_ACCOUNTS), _rows(_TXN_KEYS, _PT_EDGE_TXNS),
                    {"defects": _PT_EDGE_DEFECTS})


# ===================================================================== follow-up 1: fiscal boundary fixture
_FB_ACCOUNTS = [
    ("ACC-101", "savings", "London", "2019-01-10"),
    ("ACC-102", "current", "Leeds", "2020-03-02"),
    ("ACC-103", "business", "Edinburgh", "2021-09-14"),
]
_FB_TXNS = [
    (1, "F001", "ACC-101", "2025-03-31", "2025-03-31", "posted", "GBP", 500.0),
    (2, "F002", "ACC-101", "2025-03-31", "2025-04-01", "posted", "GBP", 200.0),
    (3, "F003", "ACC-101", "2025-04-01", "2025-04-01", "posted", "GBP", 300.0),
    (4, "F004", "ACC-102", "2025-06-30", "2025-06-30", "posted", "GBP", 150.0),
    (5, "F005", "ACC-102", "2025-06-30", "2025-07-01", "posted", "GBP", 90.0),
    (6, "F006", "ACC-102", "2025-07-01", "2025-07-01", "posted", "GBP", 70.0),
    (7, "F007", "ACC-101", "2025-01-15", "2025-01-15", "posted", "GBP", 1000.0),
    (8, "F008", "ACC-103", "2025-05-15", "2025-05-15", "posted", "USD", 400.0),
    (9, "F009", "ACC-103", "2025-04-02", None, "pending", "USD", 250.0),
    (10, "F010", "ACC-102", "2025-05-20", "2025-05-20", "posted", "GBP", 50.0),
    (11, "F011", "ACC-103", "2025-05-09", None, "posted", "USD", 999.0),
]
_FB_DEFECTS = [
    "F001 posted 2025-03-31 (last day of FY2024/25) - excluded",
    "F002 initiated 2025-03-31 but posted 2025-04-01 - included (posting-date basis)",
    "F003 posted 2025-04-01 (first day of Q1) - included",
    "F004 posted 2025-06-30 (last day of Q1) - included",
    "F005 initiated 2025-06-30 but posted 2025-07-01 - excluded",
    "F006 posted 2025-07-01 (first day of Q2) - excluded",
    "F007 posted 2025-01-15 (calendar Q1, fiscal Q4 of FY2024/25) - excluded",
    "F009 pending - excluded",
    "F011 status posted but NULL posting_date - belongs to no period, excluded",
]


def posted_totals_fiscal_boundary() -> Fixture:
    return _banking(PT_FISCAL, "edge", "Fiscal-period boundary cases around FY2025/26 Q1 (1 April - 30 June): "
                    "transactions on either side of both bounds, txn_date vs posting_date, a calendar-Q1 posting and "
                    "a posted row without a posting date.", _rows(_ACC_KEYS, _FB_ACCOUNTS),
                    _rows(_TXN_KEYS, _FB_TXNS), {"defects": _FB_DEFECTS})


# ===================================================================== workflow 2: regional margin – clean
_RM_BRANCHES = [  # branch_id, region, branch_region, home currency, the region's other currency
    ("BR-01", "EMEA", "UK North", "GBP", "EUR"), ("BR-02", "EMEA", "UK South", "GBP", "EUR"),
    ("BR-03", "EMEA", "DACH", "EUR", "GBP"), ("BR-04", "EMEA", "Benelux", "EUR", "GBP"),
    ("BR-05", "AMER", "US East", "USD", "CAD"), ("BR-06", "AMER", "US West", "USD", "CAD"),
    ("BR-07", "AMER", "Canada", "CAD", "USD"),
    ("BR-08", "APAC", "Japan", "JPY", "AUD"), ("BR-09", "APAC", "Australia", "AUD", "JPY"),
]
_SCALE = {"JPY": 150.0}


def regional_margin_clean(seed: int = PILOT_SEED) -> Fixture:
    """``N_SALES_LINES`` seeded invoice lines, 2025-01-02 … 2025-06-30, 9 branches, 3 regions, 6 currencies."""
    rng = random.Random(seed * 100 + 2)
    branches = [{"branch_id": b, "region": r, "branch_region": br} for b, r, br, _, _ in _RM_BRANCHES]
    days = _business_days(date(2025, 1, 2), date(2025, 6, 30))
    drafts = []
    for _ in range(N_SALES_LINES):
        b = rng.choice(_RM_BRANCHES)
        ccy = b[3] if rng.random() < 0.8 else b[4]
        scale = _SCALE.get(ccy, 1.0)
        gross = round(rng.uniform(80, 4000) * scale, 2)
        discount = round(gross * rng.choice((0.0, 0.0, 0.05, 0.1, 0.15, 0.2)), 2)
        returns = round((gross - discount) * rng.uniform(0.05, 0.5), 2) if rng.random() < 0.15 else 0.0
        net = gross - discount - returns
        cost = round(net * rng.uniform(0.45, 0.85), 2)
        drafts.append((rng.choice(days), b[0], ccy, gross, discount, returns, cost))
    drafts.sort(key=lambda d: d[0])
    lines = [{"line_id": i, "invoice_id": f"INV-{30000 + i}", "branch_id": b, "sale_date": d.isoformat(),
              "currency": c, "gross_sales": g, "discount_amount": disc, "returns_amount": ret, "cost_of_sales": cost}
             for i, (d, b, c, g, disc, ret, cost) in enumerate(drafts, start=1)]
    fx = _retail(RM_CLEAN, "clean", "Seeded invoice lines for 9 branches (3 regions, 2 currencies per region), "
                 "2025-01-02 to 2025-06-30, with discounts and partial returns; no NULLs and no zero-net-sales group.",
                 branches, lines, {"seed": seed, "defects": []})
    _check_regional_margin_clean(fx)
    return fx


def _check_regional_margin_clean(fx: Fixture) -> None:
    t = fx.rows()
    region = {b["branch_id"]: b["region"] for b in t["branches"]}
    assert all(v is not None for r in t["sales_lines"] for v in r.values()), "clean lines carry no NULL"
    groups: dict[tuple, list] = {}
    for r in t["sales_lines"]:
        net = _dec(r["gross_sales"]) - _dec(r["discount_amount"]) - _dec(r["returns_amount"])
        groups.setdefault((region[r["branch_id"]], r["currency"]), []).append((net, _dec(r["cost_of_sales"]),
                                                                            _dec(r["gross_sales"])))
    assert len(groups) == 6 and len({g[0] for g in groups}) == 3
    for key, lines in groups.items():
        net = sum(x[0] for x in lines)
        cost = sum(x[1] for x in lines)
        assert len(lines) >= 3 and net > 0, key
        assert sum(x[2] for x in lines) != net, f"{key}: gross must differ from net"
        _assert_tie_free((net - cost) * 100 / net, key)
        assert len({(x[0] - x[1]) / x[0] for x in lines}) > 1, f"{key}: line margins must differ"


def _assert_tie_free(value: Decimal, key: Any) -> None:
    """The fixtures never place a margin on a 2-dp rounding tie, so SQLite ROUND, NumPy and Decimal agree."""
    scaled = abs(value) * 100
    frac = scaled - int(scaled)
    assert abs(frac - Decimal("0.5")) > Decimal("1e-6"), f"{key}: margin {value} is a rounding tie"


# ===================================================================== workflow 2: regional margin – edge
_RM_EDGE_BRANCHES = [
    ("BR-01", "EMEA", "UK North"), ("BR-02", "EMEA", "UK South"), ("BR-03", "EMEA", "DACH"),
    ("BR-04", "AMER", "US East"), ("BR-05", "APAC", "Japan"),
]
# line_id, invoice_id, branch_id, sale_date, currency, gross_sales, discount_amount, returns_amount, cost_of_sales
_RM_EDGE_LINES = [
    (1, "INV-0001", "BR-01", "2025-02-03", "GBP", 2200.0, 150.0, 50.0, 1200.0),
    (2, "INV-0002", "BR-02", "2025-02-04", "GBP", 320.0, 20.0, 0.0, 200.0),
    (3, "INV-0003", "BR-03", "2025-02-05", "EUR", 1000.0, 0.0, 0.0, 700.0),
    (4, "INV-0004", "BR-03", "2025-02-06", "EUR", 400.0, 0.0, 0.0, None),
    (5, "INV-0005", "BR-04", "2025-02-07", "USD", 800.0, 0.0, 0.0, 500.0),
    (6, "INV-0006", "BR-04", "2025-02-10", "USD", 600.0, 100.0, 0.0, 300.0),
    (7, "INV-0007", "BR-05", "2025-02-11", "JPY", 50000.0, 50000.0, 0.0, 18000.0),
]
_RM_EDGE_DEFECTS = [
    "lines 1-2: EMEA/GBP lines of different size (net 2,000.00 at 40.00 % and 300.00 at 33.33 %) - ratio of sums "
    "39.13 % vs average of line margins 36.67 %",
    "lines 1-2: sold by two branch regions (UK North, UK South) of the same region and currency",
    "lines 1-3: EMEA sells in GBP and EUR - currencies must not be combined",
    "line 4: NULL cost_of_sales - excluded from both totals",
    "lines 1, 2, 6: discounts and returns, so gross sales differ from net sales",
    "line 7: 100 % promotional discount - APAC/JPY total net sales 0.00, margin NULL",
]


def regional_margin_edge() -> Fixture:
    return _retail(RM_EDGE, "edge", "Hand-checkable invoice lines: the 39.13 % vs 36.67 % weighting case, mixed "
                   "currencies and branch regions within a region, a NULL cost, gross vs net sales and a "
                   "zero-net-sales group.", _rows(_BR_KEYS, _RM_EDGE_BRANCHES), _rows(_SL_KEYS, _RM_EDGE_LINES),
                   {"defects": _RM_EDGE_DEFECTS})


# ===================================================================== follow-up 2: missing-value fixture
_MV_BRANCHES = [("BR-11", "EMEA", "UK North"), ("BR-12", "EMEA", "DACH"), ("BR-13", "AMER", "US East"),
                ("BR-14", "APAC", "Japan")]
_MV_LINES = [
    (1, "INV-1001", "BR-11", "2025-03-03", "GBP", 1000.0, None, 0.0, 600.0),
    (2, "INV-1002", "BR-11", "2025-03-04", "GBP", 500.0, 50.0, None, 300.0),
    (3, "INV-1003", "BR-11", "2025-03-05", "GBP", 800.0, 0.0, 0.0, None),
    (4, "INV-1004", "BR-11", "2025-03-06", "GBP", 250.0, 0.0, 50.0, 120.0),
    (5, "INV-1005", "BR-12", "2025-03-07", "EUR", 700.0, 0.0, 0.0, None),
    (6, "INV-1006", "BR-12", "2025-03-10", "EUR", 300.0, 0.0, 0.0, None),
    (7, "INV-1007", "BR-13", "2025-03-11", "USD", 1200.0, 200.0, 0.0, 700.0),
    (8, "INV-1008", "BR-13", "2025-03-12", "USD", 400.0, 400.0, 0.0, None),
    (9, "INV-1009", "BR-14", "2025-03-13", "JPY", 60000.0, 60000.0, 0.0, 21000.0),
    (10, "INV-1010", "BR-14", "2025-03-14", "JPY", 90000.0, 0.0, 0.0, None),
]
_MV_DEFECTS = [
    "line 1: NULL discount_amount - counts as 0",
    "line 2: NULL returns_amount - counts as 0",
    "lines 3, 8, 10: NULL cost_of_sales - excluded from both totals",
    "lines 5-6: every EMEA/EUR line lacks a cost - the group does not appear",
    "lines 9-10: once the NULL-cost line is excluded, APAC/JPY net sales are 0.00 - margin NULL",
]


def regional_margin_missing_values() -> Fixture:
    return _retail(RM_MISSING, "edge", "Missing-value cases: NULL discount and returns (count as 0), NULL cost "
                   "(line excluded), a group with no known cost and a group whose net sales become zero.",
                   _rows(_BR_KEYS, _MV_BRANCHES), _rows(_SL_KEYS, _MV_LINES), {"defects": _MV_DEFECTS})


# ===================================================================== all fixtures
def build_fixtures(seed: int = PILOT_SEED) -> dict[str, Fixture]:
    fxs = [posted_totals_clean(seed), posted_totals_edge(), posted_totals_fiscal_boundary(),
           regional_margin_clean(seed), regional_margin_edge(), regional_margin_missing_values()]
    return {fx.fixture_id: fx for fx in fxs}


def materialise_all(root: str | Path, fixtures: dict[str, Fixture] | None = None) -> dict[str, dict[str, Any]]:
    """Write every fixture to ``<root>/<fixture_id>/`` and return the manifests."""
    fixtures = fixtures or build_fixtures()
    return {fid: materialise(fx, Path(root) / fid, enforce_fk=_FK_ENFORCED[fid]) for fid, fx in fixtures.items()}
