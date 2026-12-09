"""Independent expected outputs for the pilot.

(a) :func:`posted_totals_oracle` and :func:`regional_margin_oracle` implement the contracts in plain Python over
    the fixture row dicts with exact ``Decimal`` arithmetic. They never call, parse or share code with the SQL or
    Pandas references; they provide the expected output on the seeded clean fixtures.
(b) :data:`HAND_DERIVED` holds the expected output of every edge-case fixture as literal constants, worked out by
    hand from the rows in :mod:`.fixtures` (calculation in the comments and in ``working``). They are the expected
    outputs stored in the benchmark records (``ground_truth: "hand_derived"``); :func:`check_hand_derived` asserts
    that the oracle reproduces each of them.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping

from ..execution.results import frame_result
from .contracts import (
    FISCAL_PERIOD, POSTED_TOTALS, PT_EDGE, PT_FISCAL, REGIONAL_MARGIN, RM_EDGE, RM_MISSING,
)

__all__ = ["HAND_DERIVED", "HandDerived", "ORACLES", "check_hand_derived", "fiscal_boundary_oracle",
           "posted_totals_oracle", "regional_margin_oracle", "round_half_up"]

Rows = Mapping[str, list[dict[str, Any]]]
_VERSION_FIELDS = ("txn_id", "account_id", "txn_date", "posting_date", "status", "currency", "amount")
_CENT = Decimal("0.01")


def _d(x: float | int | None) -> Decimal | None:
    return None if x is None else Decimal(repr(x))


def round_half_up(value: Decimal, places: int = 2) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


# ------------------------------------------------------------------------------- posted totals
def posted_totals_oracle(t: Rows, period: tuple[str, str] | None = None) -> dict[str, Any]:
    """Contract ``posted_totals`` (and ``fiscal_boundary`` when ``period`` is given)."""
    versions: dict[str, set[tuple]] = {}
    for r in t["transactions"]:
        versions.setdefault(r["txn_id"], set()).add(tuple(r[f] for f in _VERSION_FIELDS))
    accounts = {a["account_id"]: a for a in t["accounts"]}
    groups: dict[tuple[str, str], list] = {}
    for vs in versions.values():
        if len(vs) != 1:  # conflicting duplicate: the whole txn_id is excluded
            continue
        v = dict(zip(_VERSION_FIELDS, next(iter(vs))))
        account = accounts.get(v["account_id"])
        if v["status"] != "posted" or account is None or v["currency"] is None or v["amount"] is None:
            continue
        if period is not None and not (v["posting_date"] is not None and period[0] <= v["posting_date"] <= period[1]):
            continue
        g = groups.setdefault((account["account_type"], v["currency"]), [0, Decimal(0)])
        g[0] += 1
        g[1] += _d(v["amount"])
    rows = [[k[0], k[1], n, float(round_half_up(total))] for k, (n, total) in sorted(groups.items())]
    return frame_result(POSTED_TOTALS.output_names, rows)


def fiscal_boundary_oracle(t: Rows) -> dict[str, Any]:
    p = FISCAL_PERIOD["period"]
    return posted_totals_oracle(t, (p["start"], p["end"]))


# ------------------------------------------------------------------------------- regional margin
def regional_margin_oracle(t: Rows) -> dict[str, Any]:
    """Contract ``regional_margin`` (also used unchanged by the ``missing_values`` follow-up)."""
    branches = {b["branch_id"]: b for b in t["branches"]}
    groups: dict[tuple[str, str], list[Decimal]] = {}
    for r in t["sales_lines"]:
        if r["cost_of_sales"] is None:  # unknown cost: excluded from both totals
            continue
        branch = branches.get(r["branch_id"])
        if branch is None:
            continue
        net = _d(r["gross_sales"]) - (_d(r["discount_amount"]) or 0) - (_d(r["returns_amount"]) or 0)
        g = groups.setdefault((branch["region"], r["currency"]), [Decimal(0), Decimal(0)])
        g[0] += net
        g[1] += _d(r["cost_of_sales"])
    rows = []
    for (region, ccy), (net, cost) in sorted(groups.items()):
        net2 = round_half_up(net)
        margin = None if net2 == 0 else float(round_half_up((net - cost) * 100 / net))
        rows.append([region, ccy, float(net2), float(round_half_up(cost)), margin])
    return frame_result(REGIONAL_MARGIN.output_names, rows)


ORACLES = {"posted_totals": posted_totals_oracle, "regional_margin": regional_margin_oracle,
           "fiscal_boundary": fiscal_boundary_oracle, "missing_values": regional_margin_oracle}


# ------------------------------------------------------------------------------- hand-derived outputs
@dataclass(frozen=True)
class HandDerived:
    contract_id: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    working: tuple[str, ...]

    def result(self) -> dict[str, Any]:
        return frame_result(self.columns, [list(r) for r in self.rows])


HAND_DERIVED: dict[str, HandDerived] = {
    # posted_totals_edge (15 feed rows, 5 accounts)
    #   T001 is delivered twice with identical values -> one transaction.
    #   T006 has two versions (75.00 / 57.00)          -> excluded entirely.
    #   T007 (ACC-999 unknown), T008 pending, T009 failed, T013 reversed, T010 NULL currency, T011 NULL amount
    #   -> excluded.
    #   savings/USD  = T001 100.00 + T002 250.00 = 350.00 (2)   [not 450.00: the repeat of T001 counts once]
    #   savings/EUR  = T003  80.00                 =  80.00 (1)   [separate group from savings/USD]
    #   current/USD  = T004  40.00 + T005  60.00 = 100.00 (2)
    #   business/GBP = T012 1000.00              = 1000.00 (1)
    PT_EDGE: HandDerived("posted_totals", tuple(POSTED_TOTALS.output_names), (
        ("business", "GBP", 1, 1000.00),
        ("current", "USD", 2, 100.00),
        ("savings", "EUR", 1, 80.00),
        ("savings", "USD", 2, 350.00),
    ), (
        "T001 appears on lines 1 and 3 with identical values: one transaction (counted once).",
        "T006 appears with amount 75.00 and 57.00: conflicting duplicate, both rows excluded.",
        "Excluded: T007 (account ACC-999 missing), T008 pending, T009 failed, T013 reversed, T010 NULL currency, "
        "T011 NULL amount.",
        "savings/USD = 100.00 (T001) + 250.00 (T002) = 350.00 from 2 transactions (450.00 if T001 were double "
        "counted).",
        "savings/EUR = 80.00 (T003) from 1 transaction - a separate group from savings/USD.",
        "current/USD = 40.00 (T004) + 60.00 (T005) = 100.00 from 2 transactions.",
        "business/GBP = 1,000.00 (T012) from 1 transaction.",
    )),
    # posted_totals_fiscal_boundary: FY2025/26 Q1 = posting_date 2025-04-01 .. 2025-06-30
    #   in:  F002 (posted 04-01, initiated 03-31) 200, F003 (04-01) 300, F004 (06-30) 150, F010 (05-20) 50,
    #        F008 (05-15) 400
    #   out: F001 (03-31), F005 (posted 07-01), F006 (07-01), F007 (01-15), F009 pending, F011 no posting_date
    #   savings/GBP = 200 + 300 = 500.00 (2); current/GBP = 150 + 50 = 200.00 (2); business/USD = 400.00 (1)
    PT_FISCAL: HandDerived("fiscal_boundary", tuple(POSTED_TOTALS.output_names), (
        ("business", "USD", 1, 400.00),
        ("current", "GBP", 2, 200.00),
        ("savings", "GBP", 2, 500.00),
    ), (
        "FY2025/26 Q1 = posting_date 2025-04-01 to 2025-06-30 inclusive.",
        "Included: F002 (initiated 31 Mar, posted 1 Apr) 200.00, F003 (1 Apr) 300.00, F004 (30 Jun) 150.00, "
        "F010 (20 May) 50.00, F008 (15 May) 400.00.",
        "Excluded: F001 (posted 31 Mar), F005 (initiated 30 Jun, posted 1 Jul), F006 (1 Jul), F007 (15 Jan, calendar "
        "Q1), F009 pending, F011 posted without posting_date.",
        "savings/GBP = 200.00 + 300.00 = 500.00 (2); current/GBP = 150.00 + 50.00 = 200.00 (2); business/USD = "
        "400.00 (1).",
    )),
    # regional_margin_edge
    #   EMEA/GBP: line 1 net = 2200 - 150 - 50 = 2000, cost 1200 (40.00 %); line 2 net = 320 - 20 - 0 = 300,
    #             cost 200 (33.33 %). Ratio of sums (2300 - 1400) / 2300 = 900 / 2300 = 0.391304 -> 39.13 %
    #             (average of line margins would be (40.00 + 33.33) / 2 = 36.67 %; gross basis 900 / 2520 = 35.71 %).
    #   EMEA/EUR: line 3 net 1000, cost 700; line 4 has NULL cost -> excluded. 300 / 1000 -> 30.00 %.
    #   AMER/USD: lines 5-6 net 800 + 500 = 1300, cost 500 + 300 = 800. 500 / 1300 = 0.384615 -> 38.46 %.
    #   APAC/JPY: line 7 net 50000 - 50000 = 0, cost 18000 -> margin undefined -> NULL.
    RM_EDGE: HandDerived("regional_margin", tuple(REGIONAL_MARGIN.output_names), (
        ("AMER", "USD", 1300.00, 800.00, 38.46),
        ("APAC", "JPY", 0.00, 18000.00, None),
        ("EMEA", "EUR", 1000.00, 700.00, 30.00),
        ("EMEA", "GBP", 2300.00, 1400.00, 39.13),
    ), (
        "EMEA/GBP line 1: net 2,200.00 - 150.00 - 50.00 = 2,000.00, cost 1,200.00 (line margin 40.00 %).",
        "EMEA/GBP line 2: net 320.00 - 20.00 - 0.00 = 300.00, cost 200.00 (line margin 33.33 %).",
        "EMEA/GBP: (2,300.00 - 1,400.00) / 2,300.00 = 0.391304 -> 39.13 %; the unweighted average of the line "
        "margins would be 36.67 % and the gross-sales basis 900 / 2,520 = 35.71 %.",
        "EMEA/EUR: line 4 has no cost and is excluded; (1,000.00 - 700.00) / 1,000.00 = 30.00 %.",
        "AMER/USD: net 800.00 + 500.00 = 1,300.00, cost 500.00 + 300.00 = 800.00; 500 / 1,300 = 0.384615 -> "
        "38.46 %.",
        "APAC/JPY: net 50,000.00 - 50,000.00 = 0.00, cost 18,000.00; margin undefined -> NULL.",
    )),
    # regional_margin_missing_values
    #   EMEA/GBP: line 1 net 1000 (NULL discount = 0), line 2 net 500 - 50 = 450 (NULL returns = 0),
    #             line 3 NULL cost -> excluded, line 4 net 250 - 50 = 200. Net 1650, cost 600 + 300 + 120 = 1020.
    #             630 / 1650 = 0.381818 -> 38.18 %.
    #   EMEA/EUR: lines 5-6 both NULL cost -> no included line -> no row.
    #   AMER/USD: line 7 net 1200 - 200 = 1000, cost 700 -> 30.00 %; line 8 NULL cost -> excluded.
    #   APAC/JPY: line 9 net 0, cost 21000; line 10 NULL cost -> excluded -> net 0 -> margin NULL.
    RM_MISSING: HandDerived("missing_values", tuple(REGIONAL_MARGIN.output_names), (
        ("AMER", "USD", 1000.00, 700.00, 30.00),
        ("APAC", "JPY", 0.00, 21000.00, None),
        ("EMEA", "GBP", 1650.00, 1020.00, 38.18),
    ), (
        "EMEA/GBP: line 1 net 1,000.00 (NULL discount = 0), line 2 net 500.00 - 50.00 = 450.00 (NULL returns = 0), "
        "line 3 excluded (NULL cost), line 4 net 250.00 - 50.00 = 200.00.",
        "EMEA/GBP: net 1,650.00, cost 600.00 + 300.00 + 120.00 = 1,020.00; 630 / 1,650 = 0.381818 -> 38.18 %.",
        "EMEA/EUR: both lines have a NULL cost, so the group has no included line and no output row.",
        "AMER/USD: line 7 net 1,200.00 - 200.00 = 1,000.00, cost 700.00 -> 30.00 %; line 8 excluded (NULL cost).",
        "APAC/JPY: line 10 excluded (NULL cost); line 9 net 60,000.00 - 60,000.00 = 0.00, cost 21,000.00 -> margin "
        "NULL.",
    )),
}


def check_hand_derived(fixtures: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Run the oracle on every hand-derived fixture; ``matches`` is exact equality of the canonical results."""
    out = {}
    for fid, hd in HAND_DERIVED.items():
        got = ORACLES[hd.contract_id](fixtures[fid].rows())
        want = hd.result()
        out[fid] = {"contract_id": hd.contract_id, "matches": got == want, "oracle": got, "hand_derived": want}
    return out
