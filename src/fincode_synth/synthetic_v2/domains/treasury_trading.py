"""Synthetic v2 database ``treasury_trading`` (domain: trading).

Instruments (equities, ETFs, government and corporate bonds in USD/EUR/GBP/JPY), an illustrative
exchange calendar, desks, counterparties, a trade *event log* (one row per trade version:
booked → amended … → cancelled; the latest version is the live state), daily closing prices on
trading days only (geometric random walk, gaps only where documented) and daily FX rates to USD.
Window 2023-01-03 … 2025-12-31.

Conventions (see RULES): latest version wins and a cancelled latest version removes the trade;
notional = quantity × price × price_multiplier (bond prices are per 100 nominal, multiplier 0.01);
BUY is +, SELL is −; USD conversion uses the latest rate on or before the valuation date (as-of),
USD converts at 1.0; prices are taken as-of (latest close on or before the date); settlement is
trade date + settlement_lag_days *trading* days.
"""
from __future__ import annotations

import math
import random
from datetime import date, timedelta
from typing import Any

from ...tasks.fixtures import Fixture, Table
from ._bank_risk_common import EXCHANGE_HOLIDAYS, D, SpecFactory, as_of, col, frame, is_business_day, iso

DB_ID = "treasury_trading"
DOMAIN = "trading"
DBCODE = "TRSY"
HOL = EXCHANGE_HOLIDAYS
START, END = date(2023, 1, 3), date(2025, 12, 31)
ASSET_CLASSES = ("equity", "etf", "govt_bond", "corp_bond")
CCYS = ("USD", "EUR", "GBP", "JPY")
SECTORS = ("bank", "asset_manager", "pension_fund", "hedge_fund", "insurer", "corporate")
LAG = {"equity": 2, "etf": 2, "govt_bond": 1, "corp_bond": 2}
MULT = {"equity": 1.0, "etf": 1.0, "govt_bond": 0.01, "corp_bond": 0.01}

RULES: dict[str, dict[str, Any]] = {
    "TRD-LIFE-01": {"term": "Trade lifecycle (latest version wins)", "definition": "trades is an event log keyed by "
                    "(trade_id, version). The row with the highest version is the current state; if its status is "
                    "'cancelled' the trade is dead and excluded; otherwise (booked/amended) it is live with that "
                    "row's economics. Earlier versions are superseded and never aggregated.", "applies_to": [],
                    "notes": "As-known views restrict to versions with event_date <= the cut-off before taking the "
                    "latest."},
    "TRD-NOT-01": {"term": "Notional / market value", "definition": "notional (local) = quantity x price x "
                   "price_multiplier; bond prices are quoted per 100 nominal (multiplier 0.01), equities and ETFs per "
                   "share (multiplier 1). Gross notional sums absolute values; net notional signs BUY + and SELL -.",
                   "applies_to": [], "notes": "Prices are never summed."},
    "TRD-FX-01": {"term": "USD conversion (as-of)", "definition": "Convert local amounts to USD with fx_rates.usd_rate "
                  "(USD per one unit of currency) dated on or most recently before the valuation date (trade_date "
                  "for trade notionals, the as-of date for positions). USD amounts convert at 1.0 (no fx row).",
                  "applies_to": [], "notes": "A missing rate on a date falls back to the previous available rate."},
    "TRD-VWAP-01": {"term": "VWAP", "definition": "Volume-weighted average price = sum(quantity x price) / "
                    "sum(quantity) over live trades (TRD-LIFE-01) in the window; never an average of prices.",
                    "applies_to": [], "notes": "In the instrument's price unit."},
    "TRD-PRC-01": {"term": "Price as of a date", "definition": "The price used on date d is the close with the "
                   "latest price_date <= d for that instrument (as-of join), so a missing close falls back to the "
                   "previous trading day.", "applies_to": [], "notes": ""},
    "TRD-PRC-02": {"term": "Expected closing prices", "definition": "A close is expected for every trading day d "
                   "(trading_calendar.is_trading_day = 1) with listing_date <= d and (maturity_date is null or d <= "
                   "maturity_date). A missing price is an expected (instrument, trading day) with no market_prices "
                   "row; holidays, pre-listing and post-maturity dates are not missing.", "applies_to": [], "notes": ""},
    "TRD-POS-01": {"term": "Position as of a date", "definition": "net_quantity = sum of BUY quantities minus SELL "
                   "quantities over live trades with trade_date <= the as-of date; zero positions are omitted; "
                   "instruments whose maturity_date is before the as-of date are excluded.", "applies_to": [],
                   "notes": "Trade-date (not settlement-date) positions."},
    "TRD-PNL-01": {"term": "Price-move P&L", "definition": "For the position held at the close of D0 (TRD-POS-01): "
                   "pnl_local = net_quantity x (price as of D1 - price as of D0) x price_multiplier, in the instrument "
                   "currency; trades after D0 are ignored.", "applies_to": [], "notes": ""},
    "TRD-SET-01": {"term": "Settlement date", "definition": "Expected settlement_date = the trading day that is "
                   "settlement_lag_days trading days after trade_date (T+n on the trading calendar; weekends and "
                   "exchange holidays skipped).", "applies_to": [], "notes": "Illustrative lags: equities/ETFs/corp "
                   "bonds T+2, government bonds T+1."},
    "TRD-RANK-01": {"term": "Deterministic ranking", "definition": "Top-N rankings sort by the measure descending and "
                    "break ties by the identifier ascending; exactly N rows (or fewer if fewer exist).",
                    "applies_to": [], "notes": ""},
}


# ===================================================================================== schema
def _schema() -> dict[str, list]:
    return {
        "trading_calendar": [
            col("cal_date", "date", "calendar date", pk=True),
            col("is_trading_day", "boolean", "true when the exchange is open"),
            col("holiday_name", "text", "exchange holiday name, null otherwise", nullable=True),
        ],
        "desks": [
            col("desk_id", "text", "trading desk identifier", pk=True),
            col("desk_name", "text", "desk name"),
            col("business_line", "text", "business line", allowed=("Rates", "Credit", "Equities")),
            col("location", "text", "booking location", allowed=("London", "New York", "Tokyo")),
        ],
        "counterparties": [
            col("counterparty_id", "text", "counterparty identifier", pk=True),
            col("counterparty_name", "text", "legal name"),
            col("country", "text", "country of incorporation (ISO 3166 alpha-2)"),
            col("sector", "text", "counterparty sector", allowed=SECTORS),
        ],
        "instruments": [
            col("instrument_id", "text", "instrument identifier", pk=True),
            col("instrument_name", "text", "instrument description"),
            col("asset_class", "text", "asset class", allowed=ASSET_CLASSES),
            col("currency", "text", "trading/quotation currency", allowed=CCYS),
            col("issuer", "text", "issuer name"),
            col("price_multiplier", "decimal", "multiplier from quantity x price to notional (1 per share; 0.01 for "
                "bond prices quoted per 100 nominal)", unit="factor", add="non_additive"),
            col("settlement_lag_days", "integer", "settlement lag in trading days (T+n)", unit="trading days"),
            col("listing_date", "date", "first trading/issue date"),
            col("maturity_date", "date", "bond maturity date; null for equities and ETFs", nullable=True),
        ],
        "trades": [
            col("trade_id", "text", "trade identifier (stable across versions)", add="identifier"),
            col("version", "integer", "version number; the highest version is the current state", add="identifier"),
            col("status", "text", "lifecycle event recorded by this version", allowed=("booked", "amended", "cancelled")),
            col("event_date", "date", "date this version was recorded"),
            col("trade_date", "date", "trade (execution) date, a trading day"),
            col("settlement_date", "date", "contractual settlement date"),
            col("instrument_id", "text", "traded instrument", fk="instruments.instrument_id"),
            col("desk_id", "text", "booking desk", fk="desks.desk_id"),
            col("counterparty_id", "text", "counterparty", fk="counterparties.counterparty_id"),
            col("side", "text", "BUY or SELL from the bank's perspective", allowed=("BUY", "SELL")),
            col("quantity", "decimal", "shares (equities/ETFs) or nominal amount (bonds), unsigned",
                unit="shares or nominal", add="additive"),
            col("price", "decimal", "execution price in the instrument currency (per share or per 100 nominal)",
                unit="instrument currency", add="non_additive"),
        ],
        "market_prices": [
            col("instrument_id", "text", "instrument", fk="instruments.instrument_id"),
            col("price_date", "date", "trading day of the close"),
            col("close_price", "decimal", "closing price in the instrument currency (per share or per 100 nominal)",
                unit="instrument currency", add="non_additive"),
        ],
        "fx_rates": [
            col("rate_date", "date", "trading day of the fixing"),
            col("currency", "text", "currency being converted", allowed=("EUR", "GBP", "JPY")),
            col("usd_rate", "decimal", "USD per one unit of currency", unit="USD per unit", add="non_additive"),
        ],
    }


TABLE_DESC = {
    "trading_calendar": "Illustrative exchange calendar 2023-01-01..2026-01-31 (weekends and holidays closed).",
    "desks": "Trading desks.",
    "counterparties": "Trade counterparties.",
    "instruments": "Instrument master data.",
    "trades": "Trade event log: one row per trade version (booked, amended, cancelled).",
    "market_prices": "Daily closing prices on trading days.",
    "fx_rates": "Daily FX fixings to USD on trading days (USD itself has no row).",
}
PK = {"trades": ("trade_id", "version"), "market_prices": ("instrument_id", "price_date"),
      "fx_rates": ("rate_date", "currency")}


def _fixture(fid: str, kind: str, data: dict[str, list[dict]], desc: str) -> Fixture:
    sch = _schema()
    tables = {n: Table(n, sch[n], data[n], TABLE_DESC[n], primary_key=PK.get(n)) for n in sch}
    return Fixture(fid, tables, desc, kind=kind, business_context={"reporting_currency": "USD"})


# ================================================================================== generator
def _trading_days() -> list[date]:
    out, d = [], date(2023, 1, 1)
    while d <= date(2026, 1, 31):
        if is_business_day(d, HOL):
            out.append(d)
        d += timedelta(days=1)
    return out


TDAYS = _trading_days()
TIDX = {d: i for i, d in enumerate(TDAYS)}
WINDOW = [d for d in TDAYS if START <= d <= END]


def _calendar() -> list[dict]:
    out, d = [], date(2023, 1, 1)
    while d <= date(2026, 1, 31):
        out.append({"cal_date": iso(d), "is_trading_day": is_business_day(d, HOL), "holiday_name": HOL.get(iso(d))})
        d += timedelta(days=1)
    return out


def t_plus(d: date, n: int) -> date:
    return TDAYS[TIDX[d] + n]


def _desks(ids: tuple[str, ...]) -> list[dict]:
    allx = {
        "D_RATES_LDN": ("Rates London", "Rates", "London"), "D_RATES_NY": ("Rates New York", "Rates", "New York"),
        "D_CREDIT_NY": ("Credit Flow New York", "Credit", "New York"),
        "D_EQ_NY": ("Cash Equities New York", "Equities", "New York"),
        "D_EQ_LDN": ("Cash Equities London", "Equities", "London"), "D_EQ_TKY": ("Cash Equities Tokyo", "Equities", "Tokyo"),
    }
    return [{"desk_id": k, "desk_name": allx[k][0], "business_line": allx[k][1], "location": allx[k][2]} for k in ids]


def _desk_for(inst: dict, desk_ids: set[str], rng: random.Random) -> str:
    ac, ccy = inst["asset_class"], inst["currency"]
    if ac == "govt_bond":
        c = [d for d in ("D_RATES_LDN", "D_RATES_NY") if d in desk_ids]
    elif ac == "corp_bond":
        c = [d for d in ("D_CREDIT_NY",) if d in desk_ids] or [d for d in ("D_RATES_NY",) if d in desk_ids]
    else:
        pref = {"USD": "D_EQ_NY", "JPY": "D_EQ_TKY"}.get(ccy, "D_EQ_LDN")
        c = [pref] if pref in desk_ids else [d for d in ("D_EQ_NY", "D_EQ_LDN", "D_EQ_TKY") if d in desk_ids]
    return rng.choice(sorted(c))


def _instruments(rng: random.Random, n_eq: int, n_etf: int, n_gb: int, n_cb: int, prefix: str = "I") -> list[dict]:
    out = []
    specs = ([("equity", rng.choices(CCYS, (0.45, 0.2, 0.2, 0.15))[0]) for _ in range(n_eq)]
             + [("etf", rng.choice(("USD", "EUR"))) for _ in range(n_etf)]
             + [("govt_bond", CCYS[i % 4]) for i in range(n_gb)]
             + [("corp_bond", rng.choice(("USD", "EUR"))) for _ in range(n_cb)])
    for k, (ac, ccy) in enumerate(specs, start=1):
        listing = date(rng.randint(2010, 2022), rng.randint(1, 12), 1)
        if rng.random() < 0.15:
            listing = WINDOW[rng.randint(60, len(WINDOW) - 200)]
        maturity = None
        if ac in ("govt_bond", "corp_bond"):
            maturity = (WINDOW[rng.randint(250, len(WINDOW) - 60)] if rng.random() < 0.25
                        else date(rng.randint(2027, 2040), rng.choice((2, 5, 8, 11)), 15))
            if maturity < listing + timedelta(days=200):
                maturity = date(2031, 5, 15)
        issuer = {"govt_bond": {"USD": "US Treasury", "EUR": "Federal Republic of Germany", "GBP": "UK DMO",
                                "JPY": "Japan MoF"}[ccy]}.get(ac, f"Issuer {chr(65 + k % 26)}{k:02d}")
        out.append({"instrument_id": f"{prefix}{k:03d}", "instrument_name": f"{ac.replace('_', ' ').title()} {ccy} {k:03d}",
                    "asset_class": ac, "currency": ccy, "issuer": issuer, "price_multiplier": MULT[ac],
                    "settlement_lag_days": LAG[ac], "listing_date": iso(listing),
                    "maturity_date": iso(maturity) if maturity else None})
    return out


def _price_days(inst: dict) -> list[date]:
    lo, hi = max(D(inst["listing_date"]), START), min(D(inst["maturity_date"]) if inst["maturity_date"] else END, END)
    return [d for d in WINDOW if lo <= d <= hi]


def _prices(rng: random.Random, instruments: list[dict]) -> dict[str, dict[date, float]]:
    out = {}
    for inst in instruments:
        ac, ccy = inst["asset_class"], inst["currency"]
        if ac in ("govt_bond", "corp_bond"):
            p, vol, mr = rng.uniform(95, 104), 0.0025, 0.02
        else:
            p = rng.uniform(1500, 9000) if ccy == "JPY" else rng.uniform(20, 400)
            vol, mr = rng.uniform(0.01, 0.022), 0.0
        series = {}
        for d in _price_days(inst):
            shock = rng.gauss(0.0, vol)
            p = p * math.exp(shock - 0.5 * vol * vol) + (mr * (100 - p) if mr else 0.0)
            series[d] = round(p, 4)
        out[inst["instrument_id"]] = series
    return out


def _fx(rng: random.Random) -> list[dict]:
    lvl = {"EUR": 1.07, "GBP": 1.24, "JPY": 0.0072}
    out = []
    for d in WINDOW:
        for c in ("EUR", "GBP", "JPY"):
            lvl[c] *= math.exp(rng.gauss(0, 0.005))
            out.append({"rate_date": iso(d), "currency": c, "usd_rate": round(lvl[c], 8 if c == "JPY" else 6)})
    return out


def _counterparties(rng: random.Random, n: int, prefix: str = "CP") -> list[dict]:
    countries = ("US", "GB", "DE", "FR", "JP", "NL", "CH", "IE")
    return [{"counterparty_id": f"{prefix}{k:03d}", "counterparty_name": f"Counterparty {prefix}{k:03d} Ltd",
             "country": rng.choice(countries), "sector": rng.choice(SECTORS)} for k in range(1, n + 1)]


def _trades(rng: random.Random, instruments: list[dict], prices: dict, desk_ids: set[str], cps: list[dict],
            n: int, prefix: str = "TR") -> list[dict]:
    weights = [1.0 / (k + 1) ** 0.9 for k in range(len(cps))]
    rows = []
    for k in range(1, n + 1):
        inst = rng.choice(instruments)
        days = [d for d in prices[inst["instrument_id"]] if TIDX[d] + inst["settlement_lag_days"] < len(TDAYS)
                and (not inst["maturity_date"] or t_plus(d, inst["settlement_lag_days"]) <= D(inst["maturity_date"]))]
        if not days:
            continue
        td = rng.choice(days)
        px = prices[inst["instrument_id"]][td]
        if inst["asset_class"] in ("govt_bond", "corp_bond"):
            qty = float(rng.randint(1, 100) * 100_000)
        else:
            qty = float(rng.randint(1, 2000) * 10)
        row = {"trade_id": f"{prefix}{k:06d}", "version": 1, "status": "booked", "event_date": iso(td),
               "trade_date": iso(td), "settlement_date": iso(t_plus(td, inst["settlement_lag_days"])),
               "instrument_id": inst["instrument_id"], "desk_id": _desk_for(inst, desk_ids, rng),
               "counterparty_id": rng.choices(cps, weights)[0]["counterparty_id"],
               "side": rng.choice(("BUY", "SELL")), "quantity": qty,
               "price": round(px * (1 + rng.uniform(-0.002, 0.002)), 4)}
        rows.append(row)
        last, ev = row, td
        n_amend = rng.choices((0, 1, 2), (0.86, 0.11, 0.03))[0]
        for v in range(2, 2 + n_amend):
            ev = t_plus(ev, rng.randint(0, 2)) if TIDX[ev] + 2 < len(TDAYS) else ev
            new = dict(last, version=v, status="amended", event_date=iso(ev))
            if rng.random() < 0.5:
                new["quantity"] = float(max(10, round(last["quantity"] * rng.choice((0.5, 0.8, 1.25, 2.0)), -1)))
            else:
                new["price"] = round(last["price"] * (1 + rng.uniform(-0.004, 0.004)), 4)
            rows.append(new)
            last = new
        if rng.random() < 0.045:
            ev = t_plus(ev, rng.randint(0, 3)) if TIDX[ev] + 3 < len(TDAYS) else ev
            rows.append(dict(last, version=last["version"] + 1, status="cancelled", event_date=iso(ev)))
    return rows


def _price_rows(prices: dict[str, dict[date, float]]) -> list[dict]:
    return [{"instrument_id": i, "price_date": iso(d), "close_price": p}
            for i in sorted(prices) for d, p in sorted(prices[i].items())]


def _assemble(instruments, prices, fx, desks, cps, trades) -> dict[str, list]:
    return {"trading_calendar": _calendar(), "desks": desks, "counterparties": cps, "instruments": instruments,
            "trades": sorted(trades, key=lambda r: (r["trade_id"], r["version"])), "market_prices": _price_rows(prices),
            "fx_rates": fx}


def _clean(fid: str, seed: int, counts: tuple, desk_ids: tuple, n_cp: int, n_trades: int, desc: str) -> Fixture:
    rng = random.Random(seed)
    inst = _instruments(rng, *counts)
    prices = _prices(rng, inst)
    fx = _fx(rng)
    cps = _counterparties(rng, n_cp)
    trades = _trades(rng, inst, prices, set(desk_ids), cps, n_trades)
    return _fixture(fid, "clean", _assemble(inst, prices, fx, _desks(desk_ids), cps, trades), desc)


# --------------------------------------------------------------------------------- edge fixture
EDGE_INSTRUMENTS = [
    ("EQ_US_A", "equity", "USD", "2015-03-02", None), ("EQ_GB_B", "equity", "GBP", "2012-06-01", None),
    ("EQ_JP_C", "equity", "JPY", "2014-09-01", None), ("EQ_US_IPO", "equity", "USD", "2024-06-14", None),
    ("UST_2025", "govt_bond", "USD", "2020-05-15", "2025-05-15"), ("GILT_2030", "govt_bond", "GBP", "2019-10-22", None),
    ("CORP_EUR_27", "corp_bond", "EUR", "2021-02-10", "2027-02-10"), ("ETF_EU_D", "etf", "EUR", "2018-01-15", None),
]
EDGE_PRICE_GAPS = {("EQ_GB_B", "2024-03-28"), ("EQ_GB_B", "2024-07-05"), ("CORP_EUR_27", "2025-02-10"),
                   ("CORP_EUR_27", "2025-02-11"), ("CORP_EUR_27", "2025-02-12"), ("EQ_JP_C", "2023-11-24"),
                   ("ETF_EU_D", "2025-09-30"), ("EQ_US_IPO", "2024-12-31")}
EDGE_FX_GAPS = {("GBP", "2024-07-05"), ("EUR", "2025-02-11"), ("JPY", "2023-11-24"), ("EUR", "2025-09-30")}


def _edge(seed: int) -> Fixture:
    rng = random.Random(seed)
    inst = []
    for iid, ac, ccy, lst, mat in EDGE_INSTRUMENTS:
        inst.append({"instrument_id": iid, "instrument_name": iid.replace("_", " "), "asset_class": ac, "currency": ccy,
                     "issuer": {"UST_2025": "US Treasury", "GILT_2030": "UK DMO"}.get(iid, f"Issuer {iid[-1]}"),
                     "price_multiplier": MULT[ac], "settlement_lag_days": LAG[ac], "listing_date": lst,
                     "maturity_date": mat})
    prices = _prices(rng, inst)
    fx = _fx(rng)
    desk_ids = ("D_RATES_LDN", "D_RATES_NY", "D_CREDIT_NY", "D_EQ_NY", "D_EQ_LDN", "D_EQ_TKY")
    cps = _counterparties(rng, 6)
    cps += [{"counterparty_id": "CP_TIE_A", "counterparty_name": "Tie Alpha Capital", "country": "US", "sector": "hedge_fund"},
            {"counterparty_id": "CP_TIE_B", "counterparty_name": "Tie Beta Partners", "country": "GB", "sector": "asset_manager"}]
    trades = _trades(rng, inst, prices, set(desk_ids), cps[:6], 170, prefix="TE")
    by_id = {i["instrument_id"]: i for i in inst}

    def mk(tid: str, iid: str, td: str, side: str, qty: float, px: float, desk: str, cp: str,
           settle: str | None = None, versions: tuple = (), cancel_on: str | None = None) -> None:
        i = by_id[iid]
        base = {"trade_id": tid, "version": 1, "status": "booked", "event_date": td, "trade_date": td,
                "settlement_date": settle or iso(t_plus(D(td), i["settlement_lag_days"])), "instrument_id": iid,
                "desk_id": desk, "counterparty_id": cp, "side": side, "quantity": qty, "price": px}
        trades.append(base)
        last = base
        for v, (ev, field, val) in enumerate(versions, start=2):
            last = dict(last, version=v, status="amended", event_date=ev, **{field: val})
            trades.append(last)
        if cancel_on:
            trades.append(dict(last, version=last["version"] + 1, status="cancelled", event_date=cancel_on))

    # equal-notional counterparties (ranking tie-break) in Q4 2024 and Q1 2025
    mk("X001", "EQ_US_A", "2024-10-15", "BUY", 100000.0, 500.0, "D_EQ_NY", "CP_TIE_A")
    mk("X002", "EQ_US_A", "2024-11-12", "SELL", 100000.0, 500.0, "D_EQ_NY", "CP_TIE_B")
    mk("X003", "UST_2025", "2025-02-03", "BUY", 50000000.0, 100.0, "D_RATES_NY", "CP_TIE_A")
    mk("X004", "UST_2025", "2025-02-04", "SELL", 50000000.0, 100.0, "D_RATES_NY", "CP_TIE_B")
    # lifecycle: amended price (latest wins), amended then cancelled, booked then cancelled, late amendment
    mk("X010", "EQ_GB_B", "2024-03-26", "BUY", 5000.0, 12.5, "D_EQ_LDN", "CP001",
       versions=(("2024-03-27", "price", 12.75), ("2024-03-28", "quantity", 6000.0)))
    mk("X011", "EQ_GB_B", "2024-03-27", "SELL", 2000.0, 12.6, "D_EQ_LDN", "CP002",
       versions=(("2024-03-27", "quantity", 2500.0),), cancel_on="2024-04-02")
    mk("X012", "EQ_US_A", "2024-03-28", "BUY", 1500.0, 210.0, "D_EQ_NY", "CP003", cancel_on="2024-03-28")
    mk("X013", "ETF_EU_D", "2025-09-25", "BUY", 3000.0, 80.0, "D_EQ_LDN", "CP004",
       versions=(("2025-10-06", "price", 80.4),))
    # Good-Friday crossing: T+2 from Thu 2024-03-28 is Tue 2024-04-02 (29th holiday, weekend)
    mk("X020", "EQ_US_A", "2024-03-28", "SELL", 800.0, 211.0, "D_EQ_NY", "CP005")
    # wrong settlement dates (calendar days instead of trading days) -> TRD-SET-01 breaks
    mk("X021", "EQ_US_A", "2024-03-28", "BUY", 700.0, 211.5, "D_EQ_NY", "CP005", settle="2024-03-30")
    mk("X022", "CORP_EUR_27", "2025-02-07", "BUY", 2000000.0, 98.5, "D_CREDIT_NY", "CP002", settle="2025-02-09")
    mk("X023", "GILT_2030", "2023-12-22", "SELL", 3000000.0, 97.2, "D_RATES_LDN", "CP006", settle="2023-12-25")
    # position that nets to zero, and a short position
    mk("X030", "EQ_JP_C", "2023-11-20", "BUY", 10000.0, 4200.0, "D_EQ_TKY", "CP001")
    mk("X031", "EQ_JP_C", "2023-11-22", "SELL", 10000.0, 4210.0, "D_EQ_TKY", "CP003")
    mk("X032", "EQ_US_IPO", "2024-06-14", "SELL", 2500.0, 38.0, "D_EQ_NY", "CP004")
    # bond position held through maturity (excluded after 2025-05-15)
    mk("X040", "UST_2025", "2024-08-01", "BUY", 10000000.0, 99.1, "D_RATES_NY", "CP006")
    # trades on dates with missing FX fixings (as-of fallback to the previous rate)
    mk("X050", "EQ_GB_B", "2024-07-05", "BUY", 4000.0, 13.1, "D_EQ_LDN", "CP002")
    mk("X051", "CORP_EUR_27", "2025-02-11", "SELL", 1000000.0, 98.0, "D_CREDIT_NY", "CP001")
    mk("X052", "EQ_JP_C", "2023-11-24", "BUY", 3000.0, 4150.0, "D_EQ_TKY", "CP005")
    for (iid, d) in EDGE_PRICE_GAPS:
        prices[iid].pop(D(d), None)
    fx = [r for r in fx if (r["currency"], r["rate_date"]) not in EDGE_FX_GAPS]
    return _fixture(f"{DB_ID}__edge", "edge", _assemble(inst, prices, fx, _desks(desk_ids), cps, trades),
                    "Hand-crafted edge cases: amendments (latest wins), amended-then-cancelled and cancelled trades, "
                    "late amendment, equal-notional counterparties, Good-Friday settlement, wrong settlement dates, "
                    "zero and short positions, bond maturity, IPO listing, documented price and FX gaps.")


def _quality(seed: int) -> Fixture:
    rng = random.Random(seed)
    desk_ids = ("D_RATES_LDN", "D_CREDIT_NY", "D_EQ_NY", "D_EQ_LDN")
    inst = _instruments(rng, 6, 1, 3, 2, prefix="Q")
    prices = _prices(rng, inst)
    fx = _fx(rng)
    cps = _counterparties(rng, 8, prefix="QC")
    trades = _trades(rng, inst, prices, set(desk_ids), cps, 420, prefix="TQ")
    # missing prices: isolated days and a run of consecutive days (positive controls)
    for i in rng.sample(inst, 5):
        days = sorted(prices[i["instrument_id"]])
        k = rng.randint(5, len(days) - 10)
        for d in days[k:k + rng.choice((1, 1, 3))]:
            prices[i["instrument_id"]].pop(d)
    # wrong settlement dates on live latest versions (calendar instead of trading days, or T+0)
    latest: dict[str, dict] = {}
    for r in trades:
        if r["trade_id"] not in latest or r["version"] > latest[r["trade_id"]]["version"]:
            latest[r["trade_id"]] = r
    live = [r for r in latest.values() if r["status"] != "cancelled"]
    for r in rng.sample(live, 14):
        td = D(r["trade_date"])
        r["settlement_date"] = iso(td + timedelta(days=2)) if rng.random() < 0.6 else iso(td)
    # a superseded version with a wrong settlement date (negative control: not the live version)
    for r in trades:
        if r["version"] == 1 and latest[r["trade_id"]]["version"] > 1:
            r["settlement_date"] = r["trade_date"]
            break
    return _fixture(f"{DB_ID}__quality", "quality", _assemble(inst, prices, fx, _desks(desk_ids), cps, trades),
                    "Controlled defects: missing closing prices (isolated and consecutive) and wrong settlement dates "
                    "on live trades; negative controls: a superseded version with a wrong date, holidays, "
                    "pre-listing and post-maturity dates.")


def build_fixtures(seed: int) -> list[Fixture]:
    return [
        _clean(f"{DB_ID}__clean_a", seed, (10, 3, 6, 5), ("D_RATES_LDN", "D_RATES_NY", "D_CREDIT_NY", "D_EQ_NY",
                                                          "D_EQ_LDN", "D_EQ_TKY"), 18, 1400,
               "Clean synthetic trading book A (24 instruments, 6 desks)."),
        _clean(f"{DB_ID}__clean_b", seed + 7919, (6, 2, 4, 3), ("D_RATES_LDN", "D_CREDIT_NY", "D_EQ_NY", "D_EQ_LDN"),
               10, 800, "Clean synthetic trading book B (15 instruments, 4 desks, fewer counterparties)."),
        _edge(seed + 17),
        _quality(seed + 31),
    ]


# ================================================================================== templates
LATEST_SQL = """latest AS (
  SELECT t.*
  FROM trades t
  JOIN (SELECT trade_id, MAX(version) AS max_version FROM trades GROUP BY trade_id) m
    ON m.trade_id = t.trade_id AND m.max_version = t.version
)"""
LATEST_PY = "latest = trades.sort_values(['trade_id', 'version']).drop_duplicates('trade_id', keep='last')\n"
FX_ASOF_SQL = ("CASE WHEN i.currency = 'USD' THEN 1.0 ELSE (SELECT f.usd_rate FROM fx_rates f WHERE f.currency = "
               "i.currency AND f.rate_date <= {d} ORDER BY f.rate_date DESC LIMIT 1) END")


def _ctx(**kw: Any) -> dict[str, Any]:
    base = {"reporting_currency": "USD", "fiscal_year_start_month": 1,
            "trade_state": "latest version per trade_id; cancelled latest version = dead trade",
            "notional": "quantity x price x price_multiplier"}
    base.update({k: v for k, v in kw.items() if v is not None})
    return base


def live_trades(t: dict, known_by: str | None = None) -> list[dict]:
    """TRD-LIFE-01 over row dicts: latest version per trade (optionally as known on a date), not cancelled."""
    best: dict[str, dict] = {}
    for r in t["trades"]:
        if known_by is not None and r["event_date"] > known_by:
            continue
        b = best.get(r["trade_id"])
        if b is None or r["version"] > b["version"]:
            best[r["trade_id"]] = r
    return [r for r in best.values() if r["status"] != "cancelled"]


def _series(t: dict, table: str, key: str, dcol: str, vcol: str) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for r in t[table]:
        out.setdefault(r[key], []).append((r[dcol], r[vcol]))
    for v in out.values():
        v.sort()
    return out


def usd_rate(fx: dict, ccy: str, d: str) -> float | None:
    if ccy == "USD":
        return 1.0
    hit = as_of(fx.get(ccy, []), d)
    return None if hit is None else hit[1]


def _signed_qty(r: dict) -> float:
    return r["quantity"] if r["side"] == "BUY" else -r["quantity"]


def _period_label(start: str, end: str) -> str:
    from .core_banking import _period_label as pl  # noqa: PLC0415 - shared label helper
    return pl(start, end)


# ------------------------------------------------------------------------- T1 live trade state
def _t_live(F: SpecFactory) -> None:
    params = [("desk", "D_EQ_LDN", "2024-03-01", "2024-03-31", None), ("desk", "D_RATES_NY", "2025-01-01", "2025-03-31", None),
              ("desk", "D_EQ_NY", "2024-01-01", "2024-06-30", None), ("desk", "D_CREDIT_NY", "2023-07-01", "2023-12-31", None),
              ("known", "D_EQ_LDN", "2024-03-01", "2024-03-31", "2024-03-27"),
              ("known", "D_EQ_LDN", "2025-09-01", "2025-09-30", "2025-09-30"),
              ("desk", "D_EQ_TKY", "2023-10-01", "2023-12-31", None), ("desk", "D_EQ_LDN", "2025-07-01", "2025-12-31", None)]
    cols = ["trade_id", "version", "instrument_id", "side", "quantity", "price"]
    for mode, desk, start, end, known in params:
        if mode == "known":
            sql = f"""
WITH known AS (
  SELECT * FROM trades WHERE event_date <= '{known}'
),
latest AS (
  SELECT k.*
  FROM known k
  JOIN (SELECT trade_id, MAX(version) AS max_version FROM known GROUP BY trade_id) m
    ON m.trade_id = k.trade_id AND m.max_version = k.version
)
SELECT trade_id, version, instrument_id, side, quantity, price
FROM latest
WHERE status <> 'cancelled' AND desk_id = '{desk}' AND trade_date BETWEEN '{start}' AND '{end}'"""
            pandas = f"""
known = trades[trades['event_date'] <= pd.Timestamp('{known}')]
latest = known.sort_values(['trade_id', 'version']).drop_duplicates('trade_id', keep='last')
live = latest[(latest['status'] != 'cancelled') & (latest['desk_id'] == '{desk}')
              & latest['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))]
result = live[['trade_id', 'version', 'instrument_id', 'side', 'quantity', 'price']]"""
        else:
            sql = f"""
WITH {LATEST_SQL}
SELECT trade_id, version, instrument_id, side, quantity, price
FROM latest
WHERE status <> 'cancelled' AND desk_id = '{desk}' AND trade_date BETWEEN '{start}' AND '{end}'"""
            pandas = f"""
{LATEST_PY}live = latest[(latest['status'] != 'cancelled') & (latest['desk_id'] == '{desk}')
              & latest['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))]
result = live[['trade_id', 'version', 'instrument_id', 'side', 'quantity', 'price']]"""

        def oracle(t, desk=desk, start=start, end=end, known=known):
            rows = [[r["trade_id"], r["version"], r["instrument_id"], r["side"], r["quantity"], r["price"]]
                    for r in live_trades(t, known) if r["desk_id"] == desk and start <= r["trade_date"] <= end]
            return frame(cols, rows)
        kn = f" as known on {known} (ignore versions with event_date after {known})" if known else ""
        kn_c = f", based only on what had been recorded by {known} (event_date on or before it)" if known else ""
        intents = {
            "formal": f"Return the current state of live trades booked by desk {desk} with trade_date from {start} to "
                      f"{end}{kn}: take the highest version per trade_id and drop trades whose latest version is "
                      f"cancelled. Columns: trade_id, version, instrument_id, side, quantity, price.",
            "conversational": f"What's live for {desk} on trades done between {start} and {end}{kn_c}? Use only the "
                              f"latest version of each trade and skip anything that ended up cancelled. Show trade_id, "
                              f"version, instrument_id, side, quantity, price.",
            "abbreviated": f"Live trades, desk {desk}, trade_date {start}..{end}{', event_date <= ' + known if known else ''}; "
                           f"max(version) per trade_id, latest status != cancelled. Cols: trade_id, version, "
                           f"instrument_id, side, quantity, price.",
            "business_terminology": f"Produce the golden-copy trade population for {desk}, trade dates {start} to "
                                    f"{end}{kn}: latest amendment supersedes earlier versions and cancellations are "
                                    f"removed. Report trade_id, version, instrument_id, side, quantity and price.",
            "compound": f"{'Keep only versions recorded on or before ' + known + '; then f' if known else 'F'}or each "
                        f"trade_id keep the row with the highest version, discard trades whose latest status is "
                        f"cancelled, filter to desk {desk} and trade_date between {start} and {end}, and output trade_id, "
                        f"version, instrument_id, side, quantity, price.",
        }
        F.add("live_trade_state", task_type="trade_lifecycle_latest_version", category="cleaning",
              difficulty="advanced" if known else "intermediate", tables=["trades"], sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["TRD-LIFE-01"], grain=["trade_id"], measures=["quantity", "price"],
              must=[desk, start, end] + ([known] if known else []), units="shares or nominal / instrument currency",
              tags=["financial_edge_case", "amendments", "cancellations"] + (["bitemporal"] if known else []),
              context=_ctx(definitions={"live trade": RULES["TRD-LIFE-01"]["definition"]}),
              params={"desk": desk, "start": start, "end": end, "known_by": known})


# ---------------------------------------------------------------- T2 notional by dimension in USD
def _t_notional(F: SpecFactory) -> None:
    params = [("desk_id", "gross", "2024-01-01", "2024-03-31"), ("business_line", "gross", "2024-07-01", "2024-09-30"),
              ("asset_class", "net", "2025-01-01", "2025-03-31"), ("currency", "gross", "2023-10-01", "2023-12-31"),
              ("desk_id", "net", "2025-07-01", "2025-12-31"), ("business_line", "net", "2023-01-01", "2023-06-30"),
              ("asset_class", "gross", "2024-01-01", "2024-12-31"), ("currency", "net", "2025-04-01", "2025-06-30")]
    for dim, meas, start, end in params:
        mcol = f"{meas}_notional_usd"
        cols = [dim, "trade_count", mcol]
        dsrc = {"desk_id": "l.desk_id", "business_line": "d.business_line", "asset_class": "i.asset_class",
                "currency": "i.currency"}[dim]
        djoin = "\n  JOIN desks d ON d.desk_id = l.desk_id" if dim == "business_line" else ""
        sgn = "1.0" if meas == "gross" else "CASE WHEN l.side = 'BUY' THEN 1.0 ELSE -1.0 END"
        sql = f"""
WITH {LATEST_SQL},
priced AS (
  SELECT {dsrc} AS {dim}, l.trade_id,
         {sgn} * l.quantity * l.price * i.price_multiplier * {FX_ASOF_SQL.format(d='l.trade_date')} AS notional_usd
  FROM latest l
  JOIN instruments i ON i.instrument_id = l.instrument_id{djoin}
  WHERE l.status <> 'cancelled' AND l.trade_date BETWEEN '{start}' AND '{end}'
)
SELECT {dim}, COUNT(*) AS trade_count, SUM(notional_usd) AS {mcol}
FROM priced
GROUP BY {dim}"""
        pjoin = "live = live.merge(desks[['desk_id', 'business_line']], on='desk_id')\n" if dim == "business_line" else ""
        psgn = "np.where(live['side'] == 'BUY', 1.0, -1.0) * " if meas == "net" else ""
        pandas = f"""
import numpy as np
{LATEST_PY}live = latest[(latest['status'] != 'cancelled')
              & latest['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))]
live = live.merge(instruments[['instrument_id', 'asset_class', 'currency', 'price_multiplier']], on='instrument_id')
{pjoin}live = pd.merge_asof(live.sort_values('trade_date'), fx_rates.sort_values('rate_date'),
                     left_on='trade_date', right_on='rate_date', by='currency', direction='backward')
live.loc[live['currency'] == 'USD', 'usd_rate'] = 1.0
live['notional_usd'] = {psgn}live['quantity'] * live['price'] * live['price_multiplier'] * live['usd_rate']
result = live.groupby('{dim}', as_index=False).agg(trade_count=('trade_id', 'count'), {mcol}=('notional_usd', 'sum'))"""
        tables = ["trades", "instruments", "fx_rates"] + (["desks"] if dim == "business_line" else [])

        def oracle(t, dim=dim, meas=meas, start=start, end=end, cols=cols):
            inst = {i["instrument_id"]: i for i in t["instruments"]}
            desks = {d["desk_id"]: d for d in t["desks"]}
            fx = _series(t, "fx_rates", "currency", "rate_date", "usd_rate")
            g: dict[str, list] = {}
            for r in live_trades(t):
                if not (start <= r["trade_date"] <= end):
                    continue
                i = inst[r["instrument_id"]]
                k = {"desk_id": r["desk_id"], "business_line": desks[r["desk_id"]]["business_line"],
                     "asset_class": i["asset_class"], "currency": i["currency"]}[dim]
                q = r["quantity"] if meas == "gross" else _signed_qty(r)
                v = g.setdefault(k, [0, 0.0])
                v[0] += 1
                v[1] += q * r["price"] * i["price_multiplier"] * usd_rate(fx, i["currency"], r["trade_date"])
            return frame(cols, [[k, *v] for k, v in sorted(g.items())])
        mtxt = ("gross notional (all live trades counted positive)" if meas == "gross"
                else "net notional (BUY positive, SELL negative)")
        lab = _period_label(start, end)
        intents = {
            "formal": f"For live trades (latest version per trade_id, cancelled excluded) with trade_date from {start} "
                      f"to {end}, compute the {mtxt} in USD by {dim}: notional = quantity × price × price_multiplier, "
                      f"converted with the usd_rate dated on or most recently before the trade_date (USD at 1.0). "
                      f"Return {dim}, trade_count and {mcol}.",
            "conversational": f"How much did we trade by {dim} between {start} and {end}, in USD? Use each trade's "
                              f"latest version, ignore cancelled ones, remember bond prices are per 100 (that's the "
                              f"price_multiplier), and convert with the FX fixing on the trade date or the last one "
                              f"before it. I want {dim}, trade_count, {mcol} ({mtxt}).",
            "abbreviated": f"{meas} notional USD by {dim}; live trades (max version, not cancelled), trade_date "
                           f"{start}..{end}; qty·px·price_multiplier·usd_rate(as-of trade_date; USD=1). Cols: {dim}, "
                           f"trade_count, {mcol}.",
            "business_terminology": f"Report {mtxt} traded per {dim} for {start} to {end} on the golden-copy trade "
                                    f"population, translated to USD at the trade-date fixing (prior fixing if none "
                                    f"published that day): {dim}, trade_count, {mcol}.",
            "ambiguous": f"What was the {mtxt} by {dim} for {lab} in reporting currency? Give {dim}, trade_count and "
                         f"{mcol}.",
            "compound": f"Take the latest version of every trade, drop cancelled ones and keep trade_date in "
                        f"{start}–{end}; compute quantity × price × price_multiplier{', signed by side' if meas == 'net' else ''}; "
                        f"convert to USD with the as-of usd_rate on the trade date; then group by {dim} and return "
                        f"{dim}, trade_count, {mcol}.",
        }
        F.add("notional_by_dimension_usd", task_type="fx_converted_notional", category="aggregation",
              difficulty="advanced", tables=tables, sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["TRD-LIFE-01", "TRD-NOT-01", "TRD-FX-01"],
              grain=[dim], measures=["trade_count", mcol], must=[start, end, dim], ctx_tokens=[start, end],
              units="USD", currency_basis="USD at trade-date as-of rate",
              tags=["financial_edge_case", "amendments", "fx", "price_multiplier"],
              context=_ctx(period={"label": lab, "start": start, "end": end},
                           definitions={"notional": RULES["TRD-NOT-01"]["definition"],
                                        "conversion": RULES["TRD-FX-01"]["definition"]}),
              params={"dim": dim, "measure": meas, "start": start, "end": end})


# ----------------------------------------------------------------------------------- T3 VWAP
def _t_vwap(F: SpecFactory) -> None:
    params = [("asset_class", "equity", None, "2024-03-01", "2024-03-31"), ("currency", "EUR", None, "2025-01-01", "2025-03-31"),
              ("asset_class", "govt_bond", "BUY", "2024-07-01", "2024-12-31"), ("currency", "GBP", "SELL", "2023-01-01", "2023-12-31"),
              ("asset_class", "corp_bond", None, "2025-02-01", "2025-02-28"), ("currency", "USD", "BUY", "2024-10-01", "2024-12-31"),
              ("asset_class", "etf", None, "2025-07-01", "2025-09-30"), ("currency", "JPY", None, "2023-10-01", "2023-12-31")]
    cols = ["instrument_id", "total_quantity", "vwap"]
    for fk, fv, side, start, end in params:
        sw = f" AND l.side = '{side}'" if side else ""
        sql = f"""
WITH {LATEST_SQL}
SELECT l.instrument_id, SUM(l.quantity) AS total_quantity, SUM(l.quantity * l.price) / SUM(l.quantity) AS vwap
FROM latest l
JOIN instruments i ON i.instrument_id = l.instrument_id
WHERE l.status <> 'cancelled' AND i.{fk} = '{fv}'{sw}
  AND l.trade_date BETWEEN '{start}' AND '{end}'
GROUP BY l.instrument_id"""
        ps = f" & (latest['side'] == '{side}')" if side else ""
        pandas = f"""
{LATEST_PY}live = latest[(latest['status'] != 'cancelled'){ps}
              & latest['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))]
live = live.merge(instruments[['instrument_id', '{fk}']], on='instrument_id')
live = live[live['{fk}'] == '{fv}'].copy()
live['px_qty'] = live['quantity'] * live['price']
g = live.groupby('instrument_id', as_index=False).agg(total_quantity=('quantity', 'sum'), px_qty=('px_qty', 'sum'))
g['vwap'] = g['px_qty'] / g['total_quantity']
result = g[['instrument_id', 'total_quantity', 'vwap']]"""

        def oracle(t, fk=fk, fv=fv, side=side, start=start, end=end):
            inst = {i["instrument_id"]: i for i in t["instruments"]}
            g: dict[str, list[float]] = {}
            for r in live_trades(t):
                if inst[r["instrument_id"]][fk] != fv or not (start <= r["trade_date"] <= end):
                    continue
                if side and r["side"] != side:
                    continue
                v = g.setdefault(r["instrument_id"], [0.0, 0.0])
                v[0] += r["quantity"]
                v[1] += r["quantity"] * r["price"]
            return frame(cols, [[k, q, pq / q] for k, (q, pq) in sorted(g.items())])
        stxt = f" {side}" if side else ""
        sel = f"{fv} {'instruments' if fk == 'currency' else fv.replace('_', ' ') + ' instruments'}" if fk == "currency" \
            else f"{fv} instruments"
        intents = {
            "formal": f"Compute the volume-weighted average price per instrument for live{stxt} trades (latest version, "
                      f"not cancelled) in {sel} with trade_date from {start} to {end}: vwap = Σ(quantity × price) / "
                      f"Σ quantity. Return instrument_id, total_quantity and vwap.",
            "conversational": f"What's the VWAP for each {fv} instrument ({fk}) on our{stxt} trades between {start} and "
                              f"{end}? Only count each trade's latest version and skip cancelled trades — and weight "
                              f"by quantity, don't just average the prices. Columns: instrument_id, total_quantity, vwap.",
            "abbreviated": f"VWAP by instrument_id, {fk}={fv}{', side=' + side if side else ''}, live trades "
                           f"(max version, ≠ cancelled), trade_date {start}..{end}: Σ(qty·px)/Σqty. Cols: "
                           f"instrument_id, total_quantity, vwap.",
            "business_terminology": f"Produce execution VWAPs for {fk} {fv}{stxt} flow over {start} to {end} on the "
                                    f"golden-copy trades: instrument_id, total_quantity and vwap (quantity-weighted "
                                    f"execution price).",
            "compound": f"Reduce trades to their latest non-cancelled version, keep{stxt} trades in instruments with "
                        f"{fk} {fv} and trade_date between {start} and {end}, then per instrument sum quantity and "
                        f"quantity × price and divide: instrument_id, total_quantity, vwap.",
        }
        F.add("vwap_by_instrument", task_type="vwap", category="aggregation", difficulty="intermediate",
              tables=["trades", "instruments"], sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["TRD-LIFE-01", "TRD-VWAP-01"],
              grain=["instrument_id"], measures=["total_quantity", "vwap"], must=[fv, start, end] + ([side] if side else []),
              units="instrument currency per price unit", tags=["amendments", "non_additive"],
              context=_ctx(definitions={"vwap": RULES["TRD-VWAP-01"]["definition"]}),
              params={"filter": [fk, fv], "side": side, "start": start, "end": end})


# ------------------------------------------------------------------ T4 positions marked to market
def _t_positions(F: SpecFactory) -> None:
    params = [("desk_id", "D_EQ_LDN", "2024-07-05"), ("desk_id", "D_RATES_NY", "2025-06-30"),
              ("asset_class", "equity", "2023-11-24"), ("desk_id", "D_CREDIT_NY", "2025-02-12"),
              ("asset_class", "govt_bond", "2024-12-31"), ("desk_id", "D_EQ_NY", "2024-12-31"),
              ("asset_class", "etf", "2025-09-30"), ("desk_id", "D_EQ_TKY", "2023-12-29")]
    cols = ["instrument_id", "net_quantity", "price_date", "close_price", "market_value_usd"]
    for fk, fv, d in params:
        fw = f"l.desk_id = '{fv}'" if fk == "desk_id" else f"i.{fk} = '{fv}'"
        sql = f"""
WITH {LATEST_SQL},
pos AS (
  SELECT l.instrument_id, SUM(CASE WHEN l.side = 'BUY' THEN l.quantity ELSE -l.quantity END) AS net_quantity
  FROM latest l
  JOIN instruments i ON i.instrument_id = l.instrument_id
  WHERE l.status <> 'cancelled' AND l.trade_date <= '{d}' AND {fw}
    AND (i.maturity_date IS NULL OR i.maturity_date >= '{d}')
  GROUP BY l.instrument_id
  HAVING SUM(CASE WHEN l.side = 'BUY' THEN l.quantity ELSE -l.quantity END) <> 0
),
px AS (
  SELECT instrument_id, MAX(price_date) AS price_date
  FROM market_prices
  WHERE price_date <= '{d}'
  GROUP BY instrument_id
)
SELECT pos.instrument_id, pos.net_quantity, px.price_date, mp.close_price,
       pos.net_quantity * mp.close_price * i.price_multiplier * {FX_ASOF_SQL.format(d=repr(d))} AS market_value_usd
FROM pos
JOIN instruments i ON i.instrument_id = pos.instrument_id
JOIN px ON px.instrument_id = pos.instrument_id
JOIN market_prices mp ON mp.instrument_id = px.instrument_id AND mp.price_date = px.price_date"""
        pf = (f"live = live[live['desk_id'] == '{fv}']\n" if fk == "desk_id" else f"live = live[live['{fk}'] == '{fv}']\n")
        pandas = f"""
import numpy as np
D = pd.Timestamp('{d}')
{LATEST_PY}live = latest[(latest['status'] != 'cancelled') & (latest['trade_date'] <= D)]
live = live.merge(instruments, on='instrument_id')
live = live[live['maturity_date'].isna() | (live['maturity_date'] >= D)].copy()
{pf}live['signed_qty'] = np.where(live['side'] == 'BUY', live['quantity'], -live['quantity'])
pos = live.groupby(['instrument_id', 'currency', 'price_multiplier'], as_index=False)['signed_qty'].sum()
pos = pos[pos['signed_qty'] != 0].rename(columns={{'signed_qty': 'net_quantity'}})
px = market_prices[market_prices['price_date'] <= D].sort_values('price_date').groupby('instrument_id').tail(1)
pos = pos.merge(px, on='instrument_id')
fx = fx_rates[fx_rates['rate_date'] <= D].sort_values('rate_date').groupby('currency').tail(1)[['currency', 'usd_rate']]
pos = pos.merge(fx, on='currency', how='left')
pos.loc[pos['currency'] == 'USD', 'usd_rate'] = 1.0
pos['market_value_usd'] = pos['net_quantity'] * pos['close_price'] * pos['price_multiplier'] * pos['usd_rate']
result = pos[['instrument_id', 'net_quantity', 'price_date', 'close_price', 'market_value_usd']]"""

        def oracle(t, fk=fk, fv=fv, d=d):
            inst = {i["instrument_id"]: i for i in t["instruments"]}
            px = _series(t, "market_prices", "instrument_id", "price_date", "close_price")
            fx = _series(t, "fx_rates", "currency", "rate_date", "usd_rate")
            pos: dict[str, float] = {}
            for r in live_trades(t):
                i = inst[r["instrument_id"]]
                if r["trade_date"] > d or (i["maturity_date"] is not None and i["maturity_date"] < d):
                    continue
                if (r["desk_id"] if fk == "desk_id" else i[fk]) != fv:
                    continue
                pos[r["instrument_id"]] = pos.get(r["instrument_id"], 0.0) + _signed_qty(r)
            rows = []
            for iid, q in sorted(pos.items()):
                if q == 0:
                    continue
                hit = as_of(px.get(iid, []), d)
                if hit is None:
                    continue
                i = inst[iid]
                rows.append([iid, q, hit[0], hit[1], q * hit[1] * i["price_multiplier"] * usd_rate(fx, i["currency"], d)])
            return frame(cols, rows)
        who = f"desk {fv}" if fk == "desk_id" else f"{fv} instruments"
        intents = {
            "formal": f"Value the trade-date positions of {who} as of {d}: net_quantity = BUY minus SELL quantity over "
                      f"live trades (latest version, not cancelled) with trade_date on or before {d}, omitting zero "
                      f"positions and instruments that matured before {d}. Price each with the latest close on or "
                      f"before {d} and convert to USD with the latest usd_rate on or before {d} (USD at 1.0); "
                      f"market_value_usd = net_quantity × close_price × price_multiplier × usd_rate. Return "
                      f"instrument_id, net_quantity, price_date, close_price, market_value_usd.",
            "conversational": f"Can you mark {who} to market as at {d}? Net up the live trades (latest versions, no "
                              f"cancels) done on or before that date, drop flat positions and matured bonds, use the "
                              f"most recent close on or before {d} (it may be an earlier day if the price is missing) "
                              f"and the matching FX fixing into USD. Show instrument_id, net_quantity, price_date, "
                              f"close_price, market_value_usd.",
            "abbreviated": f"MTM {who} @ {d}: pos = Σ(BUY−SELL) live trades, trade_date <= {d}, ≠0, not matured; px "
                           f"as-of {d}; fx as-of {d} (USD=1); mv = qty·px·price_multiplier·fx. Cols: instrument_id, "
                           f"net_quantity, price_date, close_price, market_value_usd.",
            "business_terminology": f"Run the end-of-day mark-to-market for {who} at {d}: trade-date net positions from "
                                    f"the golden-copy trades, valued at the last available close and translated at the "
                                    f"last available USD fixing, excluding flat and matured lines. Report "
                                    f"instrument_id, net_quantity, price_date, close_price, market_value_usd.",
            "ambiguous": f"Mark {who} to market as at the valuation date, using the last available close and FX "
                         f"fixing: instrument_id, net_quantity, price_date, close_price, market_value_usd.",
            "compound": f"First net live trades of {who} with trade_date ≤ {d} into positions (BUY +, SELL −), removing "
                        f"zero positions and instruments matured before {d}; then attach the last close on or before "
                        f"{d} and the last usd_rate on or before {d}; finally compute market_value_usd and output "
                        f"instrument_id, net_quantity, price_date, close_price, market_value_usd.",
        }
        F.add("position_mark_to_market", task_type="as_of_valuation", category="calculation", difficulty="advanced",
              tables=["trades", "instruments", "market_prices", "fx_rates"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["TRD-LIFE-01", "TRD-POS-01", "TRD-PRC-01", "TRD-FX-01", "TRD-NOT-01"], grain=["instrument_id"],
              measures=["net_quantity", "close_price", "market_value_usd"], must=[d, fv], ctx_tokens=[d],
              units="USD", currency_basis="USD at as-of rate on valuation date",
              tags=["financial_edge_case", "as_of_join", "missing_prices", "fx"],
              context=_ctx(as_of_date=d, definitions={"position": RULES["TRD-POS-01"]["definition"],
                                                      "price as of": RULES["TRD-PRC-01"]["definition"]}),
              params={"filter": [fk, fv], "as_of": d})


# --------------------------------------------------------------------------- T5 price-move P&L
def _t_pnl(F: SpecFactory) -> None:
    params = [("D_EQ_LDN", "2024-07-03", "2024-07-08"), ("D_EQ_NY", "2024-12-30", "2024-12-31"),
              ("D_CREDIT_NY", "2025-02-07", "2025-02-13"), ("D_RATES_NY", "2025-03-31", "2025-04-30"),
              ("D_EQ_TKY", "2023-11-22", "2023-11-27"), ("D_RATES_LDN", "2024-06-28", "2024-09-30"),
              ("D_EQ_LDN", "2025-09-29", "2025-10-01")]
    cols = ["instrument_id", "currency", "net_quantity", "price_d0", "price_d1", "pnl_local"]
    for desk, d0, d1 in params:
        sql = f"""
WITH {LATEST_SQL},
pos AS (
  SELECT l.instrument_id, SUM(CASE WHEN l.side = 'BUY' THEN l.quantity ELSE -l.quantity END) AS net_quantity
  FROM latest l
  WHERE l.status <> 'cancelled' AND l.desk_id = '{desk}' AND l.trade_date <= '{d0}'
  GROUP BY l.instrument_id
  HAVING SUM(CASE WHEN l.side = 'BUY' THEN l.quantity ELSE -l.quantity END) <> 0
)
SELECT pos.instrument_id, i.currency, pos.net_quantity,
       (SELECT close_price FROM market_prices p WHERE p.instrument_id = pos.instrument_id AND p.price_date <= '{d0}'
         ORDER BY p.price_date DESC LIMIT 1) AS price_d0,
       (SELECT close_price FROM market_prices p WHERE p.instrument_id = pos.instrument_id AND p.price_date <= '{d1}'
         ORDER BY p.price_date DESC LIMIT 1) AS price_d1,
       pos.net_quantity * i.price_multiplier *
       ((SELECT close_price FROM market_prices p WHERE p.instrument_id = pos.instrument_id AND p.price_date <= '{d1}'
          ORDER BY p.price_date DESC LIMIT 1)
        - (SELECT close_price FROM market_prices p WHERE p.instrument_id = pos.instrument_id AND p.price_date <= '{d0}'
          ORDER BY p.price_date DESC LIMIT 1)) AS pnl_local
FROM pos
JOIN instruments i ON i.instrument_id = pos.instrument_id
WHERE i.maturity_date IS NULL OR i.maturity_date >= '{d1}'"""
        pandas = f"""
import numpy as np
D0, D1 = pd.Timestamp('{d0}'), pd.Timestamp('{d1}')
{LATEST_PY}live = latest[(latest['status'] != 'cancelled') & (latest['desk_id'] == '{desk}')
              & (latest['trade_date'] <= D0)].copy()
live['signed_qty'] = np.where(live['side'] == 'BUY', live['quantity'], -live['quantity'])
pos = live.groupby('instrument_id', as_index=False)['signed_qty'].sum()
pos = pos[pos['signed_qty'] != 0].rename(columns={{'signed_qty': 'net_quantity'}})
pos = pos.merge(instruments[['instrument_id', 'currency', 'price_multiplier', 'maturity_date']], on='instrument_id')
pos = pos[pos['maturity_date'].isna() | (pos['maturity_date'] >= D1)]
mp = market_prices.sort_values('price_date')
p0 = mp[mp['price_date'] <= D0].groupby('instrument_id').tail(1)[['instrument_id', 'close_price']]
p1 = mp[mp['price_date'] <= D1].groupby('instrument_id').tail(1)[['instrument_id', 'close_price']]
pos = pos.merge(p0.rename(columns={{'close_price': 'price_d0'}}), on='instrument_id', how='left')
pos = pos.merge(p1.rename(columns={{'close_price': 'price_d1'}}), on='instrument_id', how='left')
pos['pnl_local'] = pos['net_quantity'] * pos['price_multiplier'] * (pos['price_d1'] - pos['price_d0'])
result = pos[['instrument_id', 'currency', 'net_quantity', 'price_d0', 'price_d1', 'pnl_local']]"""

        def oracle(t, desk=desk, d0=d0, d1=d1):
            inst = {i["instrument_id"]: i for i in t["instruments"]}
            px = _series(t, "market_prices", "instrument_id", "price_date", "close_price")
            pos: dict[str, float] = {}
            for r in live_trades(t):
                if r["desk_id"] == desk and r["trade_date"] <= d0:
                    pos[r["instrument_id"]] = pos.get(r["instrument_id"], 0.0) + _signed_qty(r)
            rows = []
            for iid, q in sorted(pos.items()):
                i = inst[iid]
                if q == 0 or (i["maturity_date"] is not None and i["maturity_date"] < d1):
                    continue
                a, b = as_of(px.get(iid, []), d0), as_of(px.get(iid, []), d1)
                p0, p1 = (a[1] if a else None), (b[1] if b else None)
                pnl = None if p0 is None or p1 is None else q * i["price_multiplier"] * (p1 - p0)
                rows.append([iid, i["currency"], q, p0, p1, pnl])
            return frame(cols, rows)
        intents = {
            "formal": f"For desk {desk}, compute the price-move P&L between {d0} and {d1} on the position held at the "
                      f"close of {d0}: net_quantity from live trades (latest version, not cancelled) with trade_date on "
                      f"or before {d0} (zero positions omitted; instruments maturing before {d1} excluded); price_d0 and "
                      f"price_d1 are the latest closes on or before each date; pnl_local = net_quantity × "
                      f"price_multiplier × (price_d1 − price_d0) in the instrument currency. Return instrument_id, "
                      f"currency, net_quantity, price_d0, price_d1, pnl_local.",
            "conversational": f"How much did {desk}'s book move from {d0} to {d1} just from prices? Take what it held at "
                              f"the {d0} close (latest trade versions, no cancels, ignore later trades), use the last "
                              f"available close on or before each date, and don't forget the bond price multiplier. "
                              f"Columns: instrument_id, currency, net_quantity, price_d0, price_d1, pnl_local.",
            "abbreviated": f"Px-move P&L, desk {desk}, {d0}→{d1}: pos @ {d0} close (live trades, trade_date <= {d0}, "
                           f"≠0, maturity >= {d1}); px as-of each date; pnl = qty·price_multiplier·(p1−p0), local ccy. "
                           f"Cols: instrument_id, currency, net_quantity, price_d0, price_d1, pnl_local.",
            "business_terminology": f"Explain the market-move P&L for {desk} from the {d0} close to {d1}: static "
                                    f"position at {d0} from golden-copy trades, revalued at as-of closes, in local "
                                    f"currency (instrument_id, currency, net_quantity, price_d0, price_d1, pnl_local); "
                                    f"new trades after {d0} are out of scope.",
            "compound": f"Build {desk}'s position at {d0} from live trades dated on or before it (BUY +, SELL −, drop "
                        f"zeros and anything maturing before {d1}); look up the last close on or before {d0} and on or "
                        f"before {d1}; multiply the price change by net_quantity and price_multiplier; output "
                        f"instrument_id, currency, net_quantity, price_d0, price_d1, pnl_local.",
        }
        F.add("price_move_pnl", task_type="mtm_pnl", category="calculation", difficulty="advanced",
              tables=["trades", "instruments", "market_prices"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["TRD-LIFE-01", "TRD-POS-01", "TRD-PRC-01", "TRD-PNL-01"], grain=["instrument_id"],
              measures=["net_quantity", "price_d0", "price_d1", "pnl_local"], must=[desk, d0, d1],
              units="instrument currency", currency_basis="instrument currency",
              tags=["financial_edge_case", "as_of_join", "missing_prices"],
              context=_ctx(definitions={"price-move pnl": RULES["TRD-PNL-01"]["definition"]}),
              params={"desk": desk, "d0": d0, "d1": d1})


# --------------------------------------------------------------------------- T6 missing prices
def _t_missing_prices(F: SpecFactory) -> None:
    params = [("asset_class", "equity", "2024-03-01", "2024-07-31"), ("currency", "EUR", "2025-01-01", "2025-03-31"),
              (None, None, "2023-11-01", "2023-11-30"), ("asset_class", "corp_bond", "2023-01-01", "2025-12-31"),
              ("currency", "USD", "2024-06-01", "2024-12-31"), ("asset_class", "etf", "2025-07-01", "2025-12-31"),
              (None, None, "2024-01-01", "2024-12-31")]
    cols = ["instrument_id", "missing_date"]
    for fk, fv, start, end in params:
        fw = f"\n  AND i.{fk} = '{fv}'" if fk else ""
        sql = f"""
SELECT i.instrument_id, c.cal_date AS missing_date
FROM instruments i
JOIN trading_calendar c
  ON c.is_trading_day = 1 AND c.cal_date BETWEEN '{start}' AND '{end}'
 AND c.cal_date >= i.listing_date AND (i.maturity_date IS NULL OR c.cal_date <= i.maturity_date)
LEFT JOIN market_prices p ON p.instrument_id = i.instrument_id AND p.price_date = c.cal_date
WHERE p.instrument_id IS NULL{fw}"""
        pf = f"inst = inst[inst['{fk}'] == '{fv}']\n" if fk else ""
        pandas = f"""
inst = instruments
{pf}days = trading_calendar.loc[trading_calendar['is_trading_day']
                            & trading_calendar['cal_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}')),
                            ['cal_date']]
exp = inst[['instrument_id', 'listing_date', 'maturity_date']].merge(days, how='cross')
exp = exp[(exp['cal_date'] >= exp['listing_date'])
          & (exp['maturity_date'].isna() | (exp['cal_date'] <= exp['maturity_date']))]
have = market_prices[['instrument_id', 'price_date']].rename(columns={{'price_date': 'cal_date'}})
m = exp.merge(have, on=['instrument_id', 'cal_date'], how='left', indicator=True)
result = m.loc[m['_merge'] == 'left_only', ['instrument_id', 'cal_date']].rename(columns={{'cal_date': 'missing_date'}})"""

        def oracle(t, fk=fk, fv=fv, start=start, end=end):
            have = {(p["instrument_id"], p["price_date"]) for p in t["market_prices"]}
            days = [c["cal_date"] for c in t["trading_calendar"] if c["is_trading_day"] and start <= c["cal_date"] <= end]
            rows = []
            for i in t["instruments"]:
                if fk and i[fk] != fv:
                    continue
                for d in days:
                    if d < i["listing_date"] or (i["maturity_date"] is not None and d > i["maturity_date"]):
                        continue
                    if (i["instrument_id"], d) not in have:
                        rows.append([i["instrument_id"], d])
            return frame(cols, rows)
        sel = f"{fv} instruments ({fk})" if fk else "all instruments"
        intents = {
            "formal": f"Find missing closing prices for {sel} between {start} and {end}: a close is expected on every "
                      f"trading day (trading_calendar.is_trading_day) on or after the instrument's listing_date and, for "
                      f"bonds, on or before its maturity_date. Return instrument_id and missing_date for each expected "
                      f"close that has no market_prices row.",
            "conversational": f"Are there gaps in our price history for {sel} from {start} to {end}? Only count trading "
                              f"days when the instrument was actually listed (and not yet matured) — holidays aren't "
                              f"gaps. List instrument_id and missing_date.",
            "abbreviated": f"Missing closes, {sel}, {start}..{end}: expected = trading days in [listing_date, "
                           f"COALESCE(maturity_date, ∞)] with no market_prices row. Cols: instrument_id, missing_date.",
            "business_terminology": f"Run the price-completeness control for {sel} over {start} to {end}: every exchange "
                                    f"business day within the instrument's life should carry an official close; report "
                                    f"exceptions as instrument_id, missing_date.",
            "compound": f"Generate every (instrument, trading day) pair for {sel} with the day between {start} and {end}, "
                        f"on or after listing_date and not after maturity_date; anti-join to market_prices; output the "
                        f"unmatched pairs as instrument_id, missing_date.",
        }
        F.add("missing_price_detection", task_type="completeness_check", category="validation",
              difficulty="intermediate", tables=["instruments", "trading_calendar", "market_prices"], sql=sql,
              pandas=pandas, oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["TRD-PRC-02"], grain=["instrument_id", "missing_date"], measures=[],
              must=[start, end] + ([fv] if fv else []), tags=["financial_edge_case", "missing_prices", "holiday_calendar"],
              context=_ctx(definitions={"expected close": RULES["TRD-PRC-02"]["definition"]}),
              params={"filter": [fk, fv], "start": start, "end": end})


# --------------------------------------------------------------------------- T7 settlement check
def _t_settlement(F: SpecFactory) -> None:
    params = [("2024-03-01", "2024-04-30", None), ("2025-01-01", "2025-03-31", "corp_bond"),
              ("2023-07-01", "2023-12-31", "govt_bond"), ("2023-01-01", "2025-12-31", None),
              ("2024-01-01", "2024-12-31", "equity"), ("2025-04-01", "2025-12-31", None)]
    cols = ["trade_id", "trade_date", "settlement_date", "expected_settlement_date"]
    for start, end, ac in params:
        aw = f" AND i.asset_class = '{ac}'" if ac else ""
        sql = f"""
WITH td AS (
  SELECT cal_date, ROW_NUMBER() OVER (ORDER BY cal_date) AS n
  FROM trading_calendar
  WHERE is_trading_day = 1
),
{LATEST_SQL}
SELECT l.trade_id, l.trade_date, l.settlement_date, s.cal_date AS expected_settlement_date
FROM latest l
JOIN instruments i ON i.instrument_id = l.instrument_id
JOIN td d ON d.cal_date = l.trade_date
JOIN td s ON s.n = d.n + i.settlement_lag_days
WHERE l.status <> 'cancelled' AND l.trade_date BETWEEN '{start}' AND '{end}'{aw}
  AND l.settlement_date <> s.cal_date"""
        pa = f"live = live[live['asset_class'] == '{ac}']\n" if ac else ""
        pandas = f"""
td = trading_calendar.loc[trading_calendar['is_trading_day'], ['cal_date']].sort_values('cal_date').reset_index(drop=True)
td['n'] = range(len(td))
{LATEST_PY}live = latest[(latest['status'] != 'cancelled')
              & latest['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))]
live = live.merge(instruments[['instrument_id', 'asset_class', 'settlement_lag_days']], on='instrument_id')
{pa}live = live.merge(td.rename(columns={{'cal_date': 'trade_date'}}), on='trade_date')
live['n_settle'] = (live['n'] + live['settlement_lag_days']).astype('int64')
live = live.merge(td.rename(columns={{'cal_date': 'expected_settlement_date', 'n': 'n_settle'}}), on='n_settle')
bad = live[live['settlement_date'] != live['expected_settlement_date']]
result = bad[['trade_id', 'trade_date', 'settlement_date', 'expected_settlement_date']]"""

        def oracle(t, start=start, end=end, ac=ac):
            inst = {i["instrument_id"]: i for i in t["instruments"]}
            days = sorted(c["cal_date"] for c in t["trading_calendar"] if c["is_trading_day"])
            pos = {d: k for k, d in enumerate(days)}
            rows = []
            for r in live_trades(t):
                i = inst[r["instrument_id"]]
                if not (start <= r["trade_date"] <= end) or (ac and i["asset_class"] != ac):
                    continue
                if r["trade_date"] not in pos:
                    continue
                exp = days[pos[r["trade_date"]] + i["settlement_lag_days"]]
                if r["settlement_date"] != exp:
                    rows.append([r["trade_id"], r["trade_date"], r["settlement_date"], exp])
            return frame(cols, rows)
        sel = f" in {ac} instruments" if ac else ""
        intents = {
            "formal": f"Validate settlement dates of live trades{sel} (latest version, not cancelled) with trade_date "
                      f"from {start} to {end}: the expected settlement date is the trading day settlement_lag_days "
                      f"trading days after trade_date on trading_calendar. Return trade_id, trade_date, settlement_date "
                      f"and expected_settlement_date for trades where they differ.",
            "conversational": f"Which live trades{sel} between {start} and {end} have the wrong settlement date? It should "
                              f"be T+n counting trading days only (n = the instrument's settlement_lag_days), skipping "
                              f"weekends and exchange holidays. Show trade_id, trade_date, settlement_date, "
                              f"expected_settlement_date.",
            "abbreviated": f"Settle-date breaks{sel}, live trades (max version, ≠ cancelled), trade_date {start}..{end}: "
                           f"expected = T + settlement_lag_days trading days. Cols: trade_id, trade_date, "
                           f"settlement_date, expected_settlement_date.",
            "business_terminology": f"Run the settlement-convention check{sel} for trades executed {start} to {end}: "
                                    f"recompute the contractual value date as T+n exchange business days and report "
                                    f"breaks on the golden-copy population as trade_id, trade_date, settlement_date, "
                                    f"expected_settlement_date.",
            "compound": f"Number the trading days, take the latest non-cancelled version of each trade{sel} with "
                        f"trade_date in {start}–{end}, add the instrument's settlement_lag_days to the trade date's "
                        f"trading-day number to get expected_settlement_date, and output trade_id, trade_date, "
                        f"settlement_date, expected_settlement_date where it differs from settlement_date.",
        }
        F.add("settlement_date_check", task_type="business_day_offset", category="validation", difficulty="advanced",
              tables=["trades", "instruments", "trading_calendar"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["TRD-SET-01", "TRD-LIFE-01"], grain=["trade_id"], measures=["expected_settlement_date"],
              must=[start, end] + ([ac] if ac else []), tags=["financial_edge_case", "holiday_calendar", "amendments"],
              context=_ctx(definitions={"settlement": RULES["TRD-SET-01"]["definition"]}),
              params={"start": start, "end": end, "asset_class": ac})


# ---------------------------------------------------------------------- T8 top-N counterparties
def _t_top_cp(F: SpecFactory) -> None:
    params = [(5, None, None, "2024-10-01", "2024-12-31"), (3, "business_line", "Rates", "2025-01-01", "2025-03-31"),
              (4, "asset_class", "equity", "2024-01-01", "2024-12-31"), (5, None, None, "2023-01-01", "2023-12-31"),
              (3, "desk_id", "D_EQ_NY", "2024-07-01", "2024-12-31"), (2, None, None, "2025-01-01", "2025-06-30"),
              (6, "asset_class", "govt_bond", "2023-07-01", "2025-06-30")]
    cols = ["counterparty_id", "counterparty_name", "gross_notional_usd"]
    for n, fk, fv, start, end in params:
        joins, fw = "", ""
        if fk == "business_line":
            joins, fw = "\n  JOIN desks d ON d.desk_id = l.desk_id", f" AND d.business_line = '{fv}'"
        elif fk == "asset_class":
            fw = f" AND i.asset_class = '{fv}'"
        elif fk == "desk_id":
            fw = f" AND l.desk_id = '{fv}'"
        sql = f"""
WITH {LATEST_SQL},
cp AS (
  SELECT l.counterparty_id,
         SUM(l.quantity * l.price * i.price_multiplier * {FX_ASOF_SQL.format(d='l.trade_date')}) AS gross_notional_usd
  FROM latest l
  JOIN instruments i ON i.instrument_id = l.instrument_id{joins}
  WHERE l.status <> 'cancelled' AND l.trade_date BETWEEN '{start}' AND '{end}'{fw}
  GROUP BY l.counterparty_id
)
SELECT cp.counterparty_id, c.counterparty_name, cp.gross_notional_usd
FROM cp
JOIN counterparties c ON c.counterparty_id = cp.counterparty_id
ORDER BY cp.gross_notional_usd DESC, cp.counterparty_id ASC
LIMIT {n}"""
        pf = ""
        if fk == "business_line":
            pf = (f"live = live.merge(desks[['desk_id', 'business_line']], on='desk_id')\n"
                  f"live = live[live['business_line'] == '{fv}']\n")
        elif fk:
            pf = f"live = live[live['{fk}'] == '{fv}']\n"
        pandas = f"""
{LATEST_PY}live = latest[(latest['status'] != 'cancelled')
              & latest['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}'))]
live = live.merge(instruments[['instrument_id', 'asset_class', 'currency', 'price_multiplier']], on='instrument_id')
{pf}live = pd.merge_asof(live.sort_values('trade_date'), fx_rates.sort_values('rate_date'),
                     left_on='trade_date', right_on='rate_date', by='currency', direction='backward')
live.loc[live['currency'] == 'USD', 'usd_rate'] = 1.0
live['notional_usd'] = live['quantity'] * live['price'] * live['price_multiplier'] * live['usd_rate']
g = live.groupby('counterparty_id', as_index=False).agg(gross_notional_usd=('notional_usd', 'sum'))
g = g.merge(counterparties[['counterparty_id', 'counterparty_name']], on='counterparty_id')
g = g.sort_values(['gross_notional_usd', 'counterparty_id'], ascending=[False, True]).head({n})
result = g[['counterparty_id', 'counterparty_name', 'gross_notional_usd']]"""
        tables = ["trades", "instruments", "fx_rates", "counterparties"] + (["desks"] if fk == "business_line" else [])

        def oracle(t, n=n, fk=fk, fv=fv, start=start, end=end):
            inst = {i["instrument_id"]: i for i in t["instruments"]}
            desks = {d["desk_id"]: d for d in t["desks"]}
            names = {c["counterparty_id"]: c["counterparty_name"] for c in t["counterparties"]}
            fx = _series(t, "fx_rates", "currency", "rate_date", "usd_rate")
            g: dict[str, float] = {}
            for r in live_trades(t):
                i = inst[r["instrument_id"]]
                if not (start <= r["trade_date"] <= end):
                    continue
                if fk == "business_line" and desks[r["desk_id"]]["business_line"] != fv:
                    continue
                if fk == "asset_class" and i["asset_class"] != fv or fk == "desk_id" and r["desk_id"] != fv:
                    continue
                g[r["counterparty_id"]] = g.get(r["counterparty_id"], 0.0) + (
                    r["quantity"] * r["price"] * i["price_multiplier"] * usd_rate(fx, i["currency"], r["trade_date"]))
            ranked = sorted(g.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
            return frame(cols, [[k, names[k], v] for k, v in ranked])
        sel = f" ({fk} = {fv})" if fk else ""
        intents = {
            "formal": f"Rank counterparties by gross USD notional of live trades{sel} (latest version, not cancelled) "
                      f"with trade_date from {start} to {end}, where notional = quantity × price × price_multiplier "
                      f"converted at the usd_rate on or most recently before the trade date (USD at 1.0). Return the "
                      f"top {n} as counterparty_id, counterparty_name, gross_notional_usd, sorted by gross_notional_usd "
                      f"descending and counterparty_id ascending to break ties.",
            "conversational": f"Who were our top {n} counterparties{sel} between {start} and {end} by gross notional in "
                              f"USD? Use live trades only (latest versions, no cancels), convert at the trade-date "
                              f"fixing, and if two are level put the lower counterparty_id first. Show counterparty_id, "
                              f"counterparty_name, gross_notional_usd, biggest first (descending).",
            "abbreviated": f"Top {n} counterparties{sel}, live trades, trade_date {start}..{end}, Σ qty·px·"
                           f"price_multiplier·usd_rate(as-of); ORDER BY gross_notional_usd descending, counterparty_id "
                           f"ascending. Cols: counterparty_id, counterparty_name, gross_notional_usd.",
            "business_terminology": f"Counterparty concentration league table{sel} for {start} to {end}: top {n} names "
                                    f"by gross traded notional in USD on the golden-copy population, ordered descending "
                                    f"with ties broken by counterparty_id ascending; columns counterparty_id, "
                                    f"counterparty_name, gross_notional_usd.",
            "compound": f"Keep the latest non-cancelled version of each trade{sel} with trade_date between {start} and "
                        f"{end}; convert quantity × price × price_multiplier to USD at the as-of trade-date rate; sum "
                        f"per counterparty; sort descending by gross_notional_usd then ascending by counterparty_id; "
                        f"return the first {n} rows as counterparty_id, counterparty_name, gross_notional_usd.",
        }
        F.add("top_counterparties", task_type="ranking_top_n", category="aggregation", difficulty="intermediate",
              tables=tables, sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["TRD-LIFE-01", "TRD-NOT-01", "TRD-FX-01", "TRD-RANK-01"],
              grain=["counterparty_id"], measures=["gross_notional_usd"], must=[str(n), start, end, "descending"]
              + ([fv] if fv else []), units="USD", currency_basis="USD at trade-date as-of rate", order_matters=True,
              tags=["financial_edge_case", "ties", "ranking"],
              context=_ctx(definitions={"ranking": RULES["TRD-RANK-01"]["definition"]}),
              params={"n": n, "filter": [fk, fv], "start": start, "end": end})


# ------------------------------------------------------------------------- T9 amendment history
def _t_amendments(F: SpecFactory) -> None:
    params = [("2024-03-01", "2024-03-31", None), ("2024-01-01", "2024-12-31", "D_EQ_NY"),
              ("2023-01-01", "2023-12-31", None), ("2025-01-01", "2025-12-31", "D_RATES_LDN"),
              ("2025-07-01", "2025-12-31", None), ("2023-07-01", "2024-06-30", "D_CREDIT_NY")]
    cols = ["trade_id", "version_count", "first_quantity", "final_quantity", "first_price", "final_price", "final_status"]
    for start, end, desk in params:
        dw = f" AND f.desk_id = '{desk}'" if desk else ""
        sql = f"""
WITH agg AS (
  SELECT trade_id, COUNT(*) AS version_count, MIN(version) AS first_version, MAX(version) AS last_version
  FROM trades
  GROUP BY trade_id
  HAVING SUM(CASE WHEN status = 'amended' THEN 1 ELSE 0 END) >= 1
)
SELECT a.trade_id, a.version_count, f.quantity AS first_quantity, l.quantity AS final_quantity,
       f.price AS first_price, l.price AS final_price, l.status AS final_status
FROM agg a
JOIN trades f ON f.trade_id = a.trade_id AND f.version = a.first_version
JOIN trades l ON l.trade_id = a.trade_id AND l.version = a.last_version
WHERE f.trade_date BETWEEN '{start}' AND '{end}'{dw}"""
        pd_d = f" & (first['desk_id'] == '{desk}')" if desk else ""
        pandas = f"""
t = trades.sort_values(['trade_id', 'version'])
amended = t.loc[t['status'] == 'amended', 'trade_id'].unique()
t = t[t['trade_id'].isin(amended)]
first = t.drop_duplicates('trade_id', keep='first')
last = t.drop_duplicates('trade_id', keep='last')[['trade_id', 'quantity', 'price', 'status']]
counts = t.groupby('trade_id', as_index=False).agg(version_count=('version', 'count'))
first = first[first['trade_date'].between(pd.Timestamp('{start}'), pd.Timestamp('{end}')){pd_d}]
m = first[['trade_id', 'quantity', 'price']].merge(last, on='trade_id', suffixes=('_first', '_final'))
m = m.merge(counts, on='trade_id')
result = m.rename(columns={{'quantity_first': 'first_quantity', 'quantity_final': 'final_quantity',
                           'price_first': 'first_price', 'price_final': 'final_price', 'status': 'final_status'}})[
    ['trade_id', 'version_count', 'first_quantity', 'final_quantity', 'first_price', 'final_price', 'final_status']]"""

        def oracle(t, start=start, end=end, desk=desk):
            by: dict[str, list[dict]] = {}
            for r in t["trades"]:
                by.setdefault(r["trade_id"], []).append(r)
            rows = []
            for tid, vs in sorted(by.items()):
                vs.sort(key=lambda r: r["version"])
                if not any(v["status"] == "amended" for v in vs):
                    continue
                f, last = vs[0], vs[-1]
                if not (start <= f["trade_date"] <= end) or (desk and f["desk_id"] != desk):
                    continue
                rows.append([tid, len(vs), f["quantity"], last["quantity"], f["price"], last["price"], last["status"]])
            return frame(cols, rows)
        dtxt = f" booked by desk {desk}" if desk else ""
        intents = {
            "formal": f"For trades{dtxt} with trade_date from {start} to {end} that have at least one 'amended' version, "
                      f"compare the first version (lowest version number) with the latest version. Return trade_id, "
                      f"version_count, first_quantity, final_quantity, first_price, final_price and final_status (status "
                      f"of the latest version).",
            "conversational": f"Show me the trade amendment history{dtxt} for trades done between {start} and {end} — "
                              f"only trades that were amended at least once: trade_id, how many versions there are "
                              f"(version_count), first_quantity vs final_quantity, first_price vs final_price, and the "
                              f"final_status.",
            "abbreviated": f"Amended trades{dtxt}, trade_date {start}..{end}: v_min vs v_max. Cols: trade_id, "
                           f"version_count, first_quantity, final_quantity, first_price, final_price, final_status.",
            "business_terminology": f"Amendment audit trail{dtxt} for {start} to {end}: for every trade carrying an "
                                    f"amendment event, original versus current economics — trade_id, version_count, "
                                    f"first_quantity, final_quantity, first_price, final_price, final_status.",
            "compound": f"Identify trades with at least one amended version, keep those{dtxt} whose trade_date is "
                        f"between {start} and {end}, take their first and latest versions and count versions; output "
                        f"trade_id, version_count, first_quantity, final_quantity, first_price, final_price, final_status.",
        }
        F.add("amendment_history", task_type="version_comparison", category="joining", difficulty="intermediate",
              tables=["trades"], sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["TRD-LIFE-01"], grain=["trade_id"],
              measures=cols[1:], must=[start, end] + ([desk] if desk else []),
              tags=["financial_edge_case", "amendments", "cancellations"],
              context=_ctx(definitions={"lifecycle": RULES["TRD-LIFE-01"]["definition"]}),
              params={"start": start, "end": end, "desk": desk})


TEMPLATE_BUILDERS = (_t_live, _t_notional, _t_vwap, _t_positions, _t_pnl, _t_missing_prices, _t_settlement, _t_top_cp,
                     _t_amendments)
_APPLIES = {
    "TRD-LIFE-01": ["live_trade_state", "notional_by_dimension_usd", "vwap_by_instrument", "position_mark_to_market",
                    "price_move_pnl", "settlement_date_check", "top_counterparties", "amendment_history"],
    "TRD-NOT-01": ["notional_by_dimension_usd", "position_mark_to_market", "top_counterparties"],
    "TRD-FX-01": ["notional_by_dimension_usd", "position_mark_to_market", "top_counterparties"],
    "TRD-VWAP-01": ["vwap_by_instrument"], "TRD-PRC-01": ["position_mark_to_market", "price_move_pnl"],
    "TRD-PRC-02": ["missing_price_detection"], "TRD-POS-01": ["position_mark_to_market", "price_move_pnl"],
    "TRD-PNL-01": ["price_move_pnl"], "TRD-SET-01": ["settlement_date_check"], "TRD-RANK-01": ["top_counterparties"],
}
for _rid, _tpls in _APPLIES.items():
    RULES[_rid]["applies_to"] = [f"syn.{DB_ID}.{x}" for x in _tpls]


def build_specs(fixtures: dict[str, Fixture], rng: random.Random) -> list:
    F = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, fixtures)
    for b in TEMPLATE_BUILDERS:
        b(F)
    return F.specs
