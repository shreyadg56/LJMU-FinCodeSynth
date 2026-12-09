"""Paired real-world source ``sec_fsds`` (domain: corporate_reporting) – deliverable 1D.

Fixtures are relational samples of the **SEC Financial Statement Data Sets** (DERA) built from the
1B interim extract ``data/interim/sec_fsds/`` (28 large US filers, 10-K filings for fiscal years
2021-2024 including prior-year comparatives; curated us-gaap tags, USD, consolidated): see
:mod:`fincode_synth.ingest.sec_fsds` rules 1-4. Tables::

    companies(cik PK, ticker, name, sector, fye)            FILERS list (ticker, sector) + filings (fye)
    submissions(adsh PK, cik FK, form, fp, fy, period, fye, filed, is_amendment)
    facts(fact_id PK*, adsh FK, tag FK, ddate, qtrs, uom, coreg, segments, value)
    tags(tag PK, version, tlabel, iord, crdr, datatype, statement)

``facts.fact_id`` is a surrogate key added by FinCodeSynth (FSDS ``num.txt`` has a composite key);
``tags`` keeps one row per tag (metadata of the latest taxonomy version seen) plus the curated
statement assignment. Fixtures:

* ``sec_fsds__real_all``    – all 28 filers, FY2021-FY2024, every interim fact (current + comparatives);
* ``sec_fsds__real_subset`` – a seeded, sector-stratified subset of 14 filers and FY2022-FY2024 only
  (so FY2021 values exist only as comparatives);
* ``sec_fsds__edge``        – hand-crafted filings of six **fictitious** companies in the same schema:
  a 10-K/A superseding its 10-K, identical and conflicting duplicate facts, segment and co-registrant
  rows, a non-USD row, a quarterly (qtrs 1) fact inside a 10-K, a 10-Q, a January fiscal year end
  with the prior-year fy convention, fallback revenue tags, zero revenue, negative net income, a
  restated comparative, a balance-sheet identity break and ties for rankings.

Real fixtures never contain fabricated values: every real row is copied from the interim files.
All records are **evaluation-only** (corpus ``paired_financial``, slice ``paired_real_world``).
"""
from __future__ import annotations

import hashlib
import json
import random
from functools import lru_cache
from pathlib import Path
from typing import Any

from ...common.env import repo_root
from ...ingest.sec_fsds import FILERS, METRIC_TAGS, TAGS
from ...tasks.fixtures import Fixture, Table
from ._sec_common import (
    IDENTITY_TOL, METRICS, RESTATEMENT_TOL, FactBook, SpecFactory, col, frame, minus_year, py_all_dates,
    py_current, py_filers, sql_all_dates, sql_current, sql_filers,
)

DB_ID = "sec_fsds"
DOMAIN = "corporate_reporting"
CODE = "FSDS"
INTERIM_DIR = repo_root() / "data" / "interim" / "sec_fsds"
MANIFEST = repo_root() / "data" / "manifests" / "sec_fsds.json"
FY_FROM, FY_TO = 2021, 2024
SUBSET_FY_FROM = 2022
SUBSET_SIZE = 14


def _source_version() -> str:
    try:
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "FSDS quarterly zips (manifest data/manifests/sec_fsds.json not available)"
    files = sorted((f["quarter"], f["sha256"]) for f in m.get("files", []) if f.get("sha256"))
    if not files:
        return "FSDS quarterly zips (no files recorded in manifest)"
    digest = hashlib.sha256("\n".join(f"{q}:{h}" for q, h in files).encode()).hexdigest()[:16]
    return f"FSDS {files[0][0]}..{files[-1][0]} ({len(files)} quarterly zips); manifest zip sha256 digest {digest}"


SOURCE: dict[str, Any] = {
    "dataset": "SEC Financial Statement Data Sets (DERA)",
    "data_origin": "derived",
    "license": "Public domain (U.S. federal government data; SEC)",
    "url": "https://www.sec.gov/dera/data/financial-statement-data-sets",
    "source_version": _source_version(),
    "notes": ("Relational sample of 10-K filings (FY2021-FY2024) of 28 large US filers built by 1B "
              "(fincode_synth.ingest.sec_fsds); curated us-gaap tags, USD, consolidated, current and prior-year "
              "comparative facts. Values are as filed (not reviewed by the SEC). The __edge fixture is hand-crafted "
              "with fictitious companies. Evaluation-only (paired_real_world); never used for training."),
}

REV_TAGS = METRIC_TAGS["revenue"]
COR_TAGS = METRIC_TAGS["cost_of_revenue"]

RULES: dict[str, dict[str, Any]] = {
    "SEC-ANN-01": {"term": "Annual value selection", "definition": "Annual values come from annual filings only: "
                   "submissions.form in ('10-K', '10-K/A') and fp = 'FY'. A current-period value of a flow (duration) "
                   "tag is a fact with qtrs = 4 and ddate = the filing's period; of a balance (instant) tag a fact with "
                   "qtrs = 0 and ddate = period. Facts with ddate < period are prior-year comparatives, never "
                   "current-year values. 10-Q filings and quarterly (qtrs 1-3) facts are excluded.",
                   "applies_to": ["facts", "submissions"], "notes": "ddate and period are month-end rounded by the SEC."},
    "SEC-FY-01": {"term": "Fiscal-year labelling", "definition": "The fiscal year of a value is submissions.fy as "
                  "declared by the filer; it is never re-derived from the calendar year of period. For January "
                  "fiscal year ends (WMT, HD, NVDA in the real fixtures) fy = year(period) - 1 (fy_convention "
                  "'prior_year'); for other year ends fy = year(period) ('period_year').", "applies_to": ["submissions"],
                  "notes": "Fiscal years of companies with different year ends are compared as labelled, not aligned."},
    "SEC-AMD-01": {"term": "Latest filed wins", "definition": "When a company has several annual filings for one "
                   "fiscal year (a 10-K and later 10-K/A amendments), the value of each (tag, ddate) is taken from the "
                   "latest-filed filing that reports a usable value for it (ties on filed: highest adsh). Facts an "
                   "amendment does not report stay as in the original 10-K.", "applies_to": ["submissions", "facts"],
                   "notes": "No 10-K/A exists in the real FY2021-2024 window; the edge fixture contains one."},
    "SEC-CONS-01": {"term": "Consolidated only", "definition": "Only consolidated facts are used: coreg IS NULL and "
                    "segments IS NULL. Segment, axis-qualified and co-registrant facts are excluded.",
                    "applies_to": ["facts"], "notes": ""},
    "SEC-USD-01": {"term": "USD only", "definition": "Only facts with uom = 'USD' are used; no currency conversion is "
                   "performed and non-USD facts are excluded.", "applies_to": ["facts"], "notes": ""},
    "SEC-DUP-01": {"term": "Duplicate facts", "definition": "Facts sharing (adsh, tag, ddate, qtrs, uom, coreg, "
                   "segments) are duplicates. Identical duplicates collapse to one value; duplicates with different "
                   "values are a conflict: the key is flagged and none of its values is used (the metric is NULL "
                   "unless another filing of the fiscal year supplies it).", "applies_to": ["facts"], "notes": ""},
    "SEC-REV-01": {"term": "Revenue tag precedence", "definition": "revenue = the resolved current value of the first "
                   "available tag in the order " + " > ".join(REV_TAGS) + " (ingest METRIC_TAGS order), chosen per "
                   "company and fiscal year; tags are never summed. Cost of revenue likewise uses "
                   + " > ".join(COR_TAGS) + ".", "applies_to": ["facts"],
                   "notes": "Several real filers report both Revenues and RevenueFromContractWithCustomer... with "
                            "different values (e.g. CVX, WMT, XOM); Revenues wins."},
    "SEC-MET-01": {"term": "Single-tag metrics", "definition": "net_income = NetIncomeLoss (attributable to the "
                   "parent; ProfitLoss is not substituted); operating_income = OperatingIncomeLoss; total_assets = "
                   "Assets; total_liabilities = Liabilities; stockholders_equity = StockholdersEquity; "
                   "equity_incl_nci = StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest; "
                   "liabilities_and_equity = LiabilitiesAndStockholdersEquity; cash = "
                   "CashAndCashEquivalentsAtCarryingValue; cfo = NetCashProvidedByUsedInOperatingActivities; capex = "
                   "PaymentsToAcquirePropertyPlantAndEquipment; gross_profit = GrossProfit; rnd_expense = "
                   "ResearchAndDevelopmentExpense. Missing metrics stay NULL and are never derived from other tags "
                   "(e.g. liabilities are not computed as assets minus equity).", "applies_to": ["facts"], "notes": ""},
    "SEC-NM-01": {"term": "Net margin", "definition": "net_margin = net_income / revenue for the same company and "
                  "fiscal year; NULL when either is missing or revenue = 0.", "applies_to": [], "notes": "Ratio."},
    "SEC-GM-01": {"term": "Gross margin", "definition": "gross_profit = GrossProfit when reported (basis 'reported'); "
                  "otherwise revenue - cost_of_revenue when both are reported (basis 'derived'); otherwise gross "
                  "profit is not determinable and the company is excluded. gross_margin = gross_profit / revenue, NULL "
                  "when revenue is missing or 0.", "applies_to": [], "notes": "Banks and insurers usually report "
                  "neither GrossProfit nor a cost of revenue."},
    "SEC-OM-01": {"term": "Operating margin", "definition": "operating_margin = operating_income / revenue; only "
                  "companies reporting both with revenue <> 0.", "applies_to": [], "notes": ""},
    "SEC-AVG-01": {"term": "Average balance", "definition": "For fiscal year t: closing = current-period instant "
                   "(ddate = period) and opening = the prior-year comparative instant reported in the same fiscal "
                   "year's annual filings (ddate = period minus one year), both resolved with SEC-AMD-01/DUP-01; "
                   "average = (opening + closing) / 2, NULL when either is missing.", "applies_to": [],
                   "notes": "The opening balance is therefore the restated comparative, not the prior year's "
                            "originally filed closing balance."},
    "SEC-ROA-01": {"term": "ROA / ROE", "definition": "roa = net_income / average total_assets; roe = net_income / "
                   "average stockholders_equity (SEC-AVG-01); NULL when the average is missing or 0.",
                   "applies_to": [], "notes": ""},
    "SEC-FCF-01": {"term": "Free cash flow proxy", "definition": "fcf_proxy = cfo - capex "
                   "(NetCashProvidedByUsedInOperatingActivities - PaymentsToAcquirePropertyPlantAndEquipment); NULL "
                   "when either is missing. A FinCodeSynth proxy, not a company-defined free cash flow.",
                   "applies_to": [], "notes": "capex is reported as a positive payment."},
    "SEC-YOY-01": {"term": "Year-over-year growth", "definition": "yoy_growth = (value_t - value_t-1) / "
                   "ABS(value_t-1) where value_t-1 is the resolved current value of fiscal year t-1 (from that "
                   "year's own filings, not the comparative in year t); NULL when value_t-1 is missing or 0.",
                   "applies_to": [], "notes": "ABS keeps the sign meaningful for negative bases."},
    "SEC-CAGR-01": {"term": "Compound annual growth rate", "definition": "cagr = (end_value / start_value) ^ (1 / "
                    "(end_fy - start_fy)) - 1 between a company's first and last fiscal years with a resolved value "
                    "(or a stated fiscal-year range); only when end_fy > start_fy and both values are > 0.",
                    "applies_to": [], "notes": ""},
    "SEC-BSI-01": {"term": "Balance-sheet identity", "definition": "difference = Assets - "
                   "LiabilitiesAndStockholdersEquity (current-period resolved values); the identity holds when "
                   "ABS(difference) <= 0.5 USD. The equity gap Assets - (Liabilities + equity_incl_nci) is reported "
                   "separately (it is non-zero when temporary/mezzanine equity exists).", "applies_to": [], "notes": ""},
    "SEC-RST-01": {"term": "Restatement detection", "definition": "original = resolved current value of a tag for "
                   "fiscal year t; comparative = the value with ddate = the FY t period end reported in the FY t+1 "
                   "annual filings (resolved the same way). A pair is compared when both exist and is restated when "
                   "ABS(comparative - original) > 0.5 USD.", "applies_to": [], "notes": "Matches 1B annual_metrics "
                   "value_next_comparative / restated."},
    "SEC-COV-01": {"term": "Metric coverage", "definition": "A metric is reported for (company, fiscal year) when a "
                   "resolved current value exists under SEC-ANN/CONS/USD/DUP/AMD and the tag precedence; companies "
                   "filing for a fiscal year without the metric count as missing.", "applies_to": [], "notes": ""},
    "SEC-RANK-01": {"term": "Deterministic ranking", "definition": "Rank by the measure descending, ties broken by "
                    "ticker ascending; NULL measures are excluded; return exactly N rows (fewer if fewer exist).",
                    "applies_to": [], "notes": ""},
}

# ===================================================================================== schema
FORMS = ("10-K", "10-K/A", "10-Q")
FPS = ("FY", "Q1", "Q2", "Q3")


def _schema() -> dict[str, list]:
    return {
        "companies": [
            col("cik", "integer", "SEC central index key of the filer", pk=True),
            col("ticker", "text", "exchange ticker (curated FinCodeSynth filer list)"),
            col("name", "text", "company name"),
            col("sector", "text", "sector label (curated FinCodeSynth filer list)"),
            col("fye", "text", "fiscal year end as MMDD from the filings (e.g. 1231, 0131, 0930)"),
        ],
        "submissions": [
            col("adsh", "text", "EDGAR accession number of the filing", pk=True),
            col("cik", "integer", "filer", fk="companies.cik"),
            col("form", "text", "submission type", allowed=FORMS),
            col("fp", "text", "fiscal period focus (FY = annual report)", allowed=FPS),
            col("fy", "integer", "fiscal year as declared by the filer (see SEC-FY-01)"),
            col("period", "date", "balance-sheet date / period end of the filing (month-end rounded)"),
            col("fye", "text", "fiscal year end as MMDD"),
            col("filed", "date", "date the filing was accepted by EDGAR"),
            col("is_amendment", "boolean", "true for amended filings (10-K/A)"),
        ],
        "facts": [
            col("fact_id", "integer", "surrogate key added by FinCodeSynth (not part of FSDS num.txt)", pk=True),
            col("adsh", "text", "filing that reported the fact", fk="submissions.adsh"),
            col("tag", "text", "us-gaap tag", fk="tags.tag"),
            col("ddate", "date", "end date of the fact's period (month-end rounded); < period for comparatives"),
            col("qtrs", "integer", "duration in quarters: 0 = instant (balance), 4 = annual flow, 1-3 = partial year",
                unit="quarters"),
            col("uom", "text", "unit of measure (USD for monetary facts)"),
            col("coreg", "text", "co-registrant; NULL = the consolidated filer", nullable=True),
            col("segments", "text", "dimensional qualifiers; NULL = consolidated total", nullable=True),
            col("value", "decimal", "reported amount in uom (flows additive across companies for one fiscal year; "
                "balances never summed across dates)", unit="USD", add="semi_additive"),
        ],
        "tags": [
            col("tag", "text", "us-gaap tag name", pk=True),
            col("version", "text", "latest us-gaap taxonomy version in which the tag was seen"),
            col("tlabel", "text", "standard label"),
            col("iord", "text", "I = instant (balance-sheet) tag, D = duration (flow) tag", allowed=("I", "D")),
            col("crdr", "text", "natural balance: C = credit, D = debit", nullable=True, allowed=("C", "D")),
            col("datatype", "text", "XBRL data type"),
            col("statement", "text", "curated statement assignment: IS income statement, BS balance sheet, CF cash "
                "flow (FinCodeSynth 1B)", allowed=("IS", "BS", "CF")),
        ],
    }


TABLE_DESC = {
    "companies": "Filers (one row per company): curated ticker and sector, fiscal year end from the filings.",
    "submissions": "One row per EDGAR filing (FSDS sub.txt subset).",
    "facts": "Numeric XBRL facts (FSDS num.txt subset): one row per reported value.",
    "tags": "Tag metadata (FSDS tag.txt, latest version per tag) with the curated statement assignment.",
}


def _fixture(fid: str, kind: str, data: dict[str, list[dict]], desc: str) -> Fixture:
    sch = _schema()
    tables = {n: Table(n, sch[n], data[n], TABLE_DESC[n]) for n in sch}
    return Fixture(fid, tables, desc, kind=kind, business_context={"reporting_currency": "USD"})


def _iso(yyyymmdd: Any) -> str:
    s = str(yyyymmdd)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def _none(v: Any) -> Any:
    try:
        import pandas as pd

        if v is None or pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v


def _number_facts(facts: list[dict]) -> list[dict]:
    key = lambda r: (r["adsh"], r["tag"], r["ddate"], r["qtrs"], r["uom"], r["coreg"] or "", r["segments"] or "",
                     r["value"])
    out = []
    for i, r in enumerate(sorted(facts, key=key), start=1):
        out.append({"fact_id": i, **r})
    return out


# ============================================================================ real fixtures
def interim_available() -> bool:
    return all((INTERIM_DIR / f"{n}.parquet").exists() for n in ("submissions", "facts", "tags"))


@lru_cache(maxsize=1)
def _load_interim() -> dict[str, list[dict]]:
    import pandas as pd

    if not interim_available():
        raise FileNotFoundError(f"{INTERIM_DIR} is missing; run fincode_synth.ingest.sec_fsds transform (1B) first")
    sub = pd.read_parquet(INTERIM_DIR / "submissions.parquet")
    fac = pd.read_parquet(INTERIM_DIR / "facts.parquet")
    tg = pd.read_parquet(INTERIM_DIR / "tags.parquet")
    filers = {f["cik"]: f for f in FILERS}
    sub = sub[sub["cik"].isin(list(filers))]
    submissions = [{"adsh": r.adsh, "cik": int(r.cik), "form": r.form, "fp": r.fp, "fy": int(r.fy),
                    "period": _iso(r.period), "fye": str(r.fye), "filed": _iso(r.filed),
                    "is_amendment": bool(r.is_amendment)}
                   for r in sub.sort_values(["cik", "fy", "filed", "adsh"]).itertuples()]
    fye = {}
    for s in sorted(submissions, key=lambda s: (s["cik"], s["filed"])):
        fye[s["cik"]] = s["fye"]
    companies = [{"cik": c, "ticker": f["ticker"], "name": f["name"], "sector": f["sector"], "fye": fye[c]}
                 for c, f in sorted(filers.items()) if c in fye]
    adsh = {s["adsh"] for s in submissions}
    facts = [{"adsh": r.adsh, "tag": r.tag, "ddate": _iso(r.ddate), "qtrs": int(r.qtrs), "uom": r.uom,
              "coreg": _none(r.coreg), "segments": _none(r.segments), "value": float(r.value)}
             for r in fac.itertuples() if r.adsh in adsh]
    tg = tg[tg["tag"].isin(list(TAGS))].sort_values(["tag", "version"]).drop_duplicates("tag", keep="last")
    tags = [{"tag": r.tag, "version": r.version, "tlabel": r.tlabel, "iord": r.iord, "crdr": _none(r.crdr),
             "datatype": r.datatype, "statement": TAGS[r.tag][1]} for r in tg.itertuples()]
    return {"companies": companies, "submissions": submissions, "facts": facts, "tags": tags}


def _select(data: dict[str, list[dict]], ciks: set[int], fy_from: int) -> dict[str, list[dict]]:
    subs = [s for s in data["submissions"] if s["cik"] in ciks and s["fy"] >= fy_from]
    adsh = {s["adsh"] for s in subs}
    return {"companies": [c for c in data["companies"] if c["cik"] in ciks], "submissions": subs,
            "facts": [f for f in data["facts"] if f["adsh"] in adsh], "tags": list(data["tags"])}


def _subset_ciks(data: dict[str, list[dict]], seed: int) -> set[int]:
    """Seeded, sector-stratified sample: one filer per sector, then random fill to SUBSET_SIZE. Draws are
    repeated (same RNG stream) until the subset keeps the features the templates need: a January
    fiscal year end, a FY2022/FY2023 restatement, a GrossProfit reporter and a filer without
    NetIncomeLoss."""
    rng = random.Random(seed)
    by_sector: dict[str, list[int]] = {}
    for c in data["companies"]:
        by_sector.setdefault(c["sector"], []).append(c["cik"])
    book = FactBook(_select(data, {c["cik"] for c in data["companies"]}, FY_FROM))
    jan = {c["cik"] for c in data["companies"] if c["fye"].startswith("01")}
    restated = {cik for (cik, fy) in book.company_years() if fy in (2022, 2023)
                for tag in TAGS if (o := book.current(cik, fy, tag)) is not None
                and (n := book.next_comparative(cik, fy, tag)) is not None and abs(n - o) > RESTATEMENT_TOL}
    gp = {cik for (cik, fy) in book.company_years() if book.current(cik, fy, "GrossProfit") is not None}
    no_ni = {c["cik"] for c in data["companies"]} - {cik for (cik, fy) in book.company_years()
                                                     if book.current(cik, fy, "NetIncomeLoss") is not None}
    for _ in range(200):
        pick = {rng.choice(sorted(v)) for _, v in sorted(by_sector.items())}
        rest = sorted({c["cik"] for c in data["companies"]} - pick)
        pick |= set(rng.sample(rest, SUBSET_SIZE - len(pick)))
        if pick & jan and pick & restated and pick & gp and pick & no_ni:
            return pick
    raise RuntimeError("could not draw a representative subset")


# ============================================================================ edge fixture
EDGE_COMPANIES = (
    # cik, ticker, name, sector, fye, first FY filed
    (9900001, "ALDR", "Alder Industrial Corp", "Industrials", "1231", 2021),
    (9900002, "BRCH", "Birch Home Retail Inc", "Consumer Discretionary", "0131", 2021),
    (9900003, "CEDR", "Cedar Valley Bancorp", "Financials (bank)", "1231", 2021),
    (9900004, "DGWD", "Dogwood Therapeutics Inc", "Health Care", "1231", 2021),
    (9900005, "ELMW", "Elm Water Utilities Co", "Utilities", "0930", 2021),
    (9900006, "FIRS", "Fir Street Tools Inc", "Industrials", "1231", 2022),
)
_N = None
_RFCE = "RevenueFromContractWithCustomerExcludingAssessedTax"
_EQNCI = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


def _bs(assets: list, liabilities: list, gap: int = 0, nci: int | None = None) -> dict[str, list]:
    """Balance-sheet series (USD millions, FY2019..FY2024) with LSE = Assets, StockholdersEquity derived so
    that Assets = Liabilities + equity_incl_nci + gap (gap = temporary equity)."""
    eq_nci = [None if a is None else a - l - gap for a, l in zip(assets, liabilities)]
    out = {"Assets": assets, "Liabilities": liabilities, "LiabilitiesAndStockholdersEquity": list(assets),
           "StockholdersEquity": [None if e is None else e - (nci or 0) for e in eq_nci]}
    if nci is not None:
        out[_EQNCI] = eq_nci
    return out


#: base series in USD millions for fiscal years 2019..2024 (index 0 = FY2019); None = not reported
EDGE_SERIES: dict[str, dict[str, list]] = {
    "ALDR": {"Revenues": [900, 950, 1000, 1100, 1210, 1300], "CostOfRevenue": [600, 630, 650, 700, 780, 820],
             "GrossProfit": [300, 320, 350, 400, 430, 480], "OperatingIncomeLoss": [120, 125, 140, 160, 150, 190],
             "NetIncomeLoss": [70, 72, 85, 100, 80, 120],
             **_bs([2000, 2100, 2200, 2350, 2500, 2600], [1200, 1250, 1300, 1380, 1450, 1500], gap=25, nci=20),
             "CashAndCashEquivalentsAtCarryingValue": [150, 160, 180, 200, 210, 230],
             "NetCashProvidedByUsedInOperatingActivities": [130, 140, 160, 170, 175, 200],
             "PaymentsToAcquirePropertyPlantAndEquipment": [50, 55, 60, 70, 80, 85]},
    "BRCH": {_RFCE: [5000, 5200, 5600, 5900, 6100, 6300], "CostOfGoodsAndServicesSold": [3500, 3600, 3900, 4100, 4200, 4350],
             "OperatingIncomeLoss": [400, 420, 480, 500, 520, 560], "NetIncomeLoss": [280, 300, 340, 360, 370, 400],
             **_bs([3000, 3100, 3300, 3500, 3600, 3800], [1800, 1850, 1950, 2050, 2100, 2200]),
             "CashAndCashEquivalentsAtCarryingValue": [400, 380, 420, 450, 430, 470],
             "NetCashProvidedByUsedInOperatingActivities": [450, 470, 520, 540, 560, 600],
             "PaymentsToAcquirePropertyPlantAndEquipment": [150, 160, 170, 180, 200, 210]},
    "CEDR": {"Revenues": [400, 420, 450, 480, 500, 530], "NetIncomeLoss": [90, 95, 100, 110, 115, 120],
             **_bs([9000, 9400, 9800, 10200, 10500, 11000], [8200, 8550, 8900, 9250, 9500, 9950]),
             "CashAndCashEquivalentsAtCarryingValue": [600, 650, 700, 720, 690, 750],
             "NetCashProvidedByUsedInOperatingActivities": [120, 125, 130, 140, 150, 155]},
    "DGWD": {"Revenues": [0, 0, 0, 0, 12, 30], "ResearchAndDevelopmentExpense": [40, 50, 65, 80, 70, 55],
             "OperatingIncomeLoss": [-52, -62, -82, -97, -72, -42], "NetIncomeLoss": [-50, -60, -80, -95, -70, -40],
             **_bs([300, 280, 400, 330, 290, 350], [50, 60, 70, 80, 90, 100]),
             "CashAndCashEquivalentsAtCarryingValue": [250, 220, 330, 260, 210, 260],
             "NetCashProvidedByUsedInOperatingActivities": [-45, -55, -70, -85, -60, -30],
             "PaymentsToAcquirePropertyPlantAndEquipment": [2, 3, 5, 4, 3, 2]},
    "ELMW": {"SalesRevenueNet": [640, 670, 700, _N, _N, _N], "Revenues": [_N, _N, _N, 740, 780, 800],
             _RFCE: [_N, _N, _N, _N, _N, 790], "CostOfRevenue": [380, 400, 420, 440, 460, 470],
             "OperatingIncomeLoss": [110, 115, 120, 125, 135, 140], "NetIncomeLoss": [50, 55, 57, 60, 66, 70],
             **_bs([1700, 1800, 1900, 2000, 2150, 2300], [1100, 1150, 1200, 1250, 1330, 1420], nci=0),
             "CashAndCashEquivalentsAtCarryingValue": [40, 45, 50, 55, 60, 65],
             "NetCashProvidedByUsedInOperatingActivities": [200, 210, 220, 230, 240, 250],
             "PaymentsToAcquirePropertyPlantAndEquipment": [260, 280, 300, 320, 330, 350]},
    "FIRS": {"Revenues": [_N, 1000, 1050, 1150, 1240, 1300], "CostOfRevenue": [_N, 700, 730, 800, 860, 900],
             "GrossProfit": [_N, 300, 320, 350, 380, 400], "OperatingIncomeLoss": [_N, 90, 95, 110, 120, 130],
             "NetIncomeLoss": [_N, 60, 64, 75, 82, 90],
             **_bs([_N, 1500, 1550, 1600, 1700, 1800], [_N, 900, 920, 940, 990, 1040]),
             "CashAndCashEquivalentsAtCarryingValue": [_N, 200, 190, 205, 215, 230],
             "NetCashProvidedByUsedInOperatingActivities": [_N, 110, 115, 125, 135, 140],
             "PaymentsToAcquirePropertyPlantAndEquipment": [_N, 40, 42, 45, 48, 50]},
}
#: comparative overrides: (ticker, filing fy, tag, comparative fy) -> USD millions
EDGE_CMP_OVERRIDES = {
    ("ALDR", 2024, "Revenues", 2023): 1250, ("ALDR", 2024, "GrossProfit", 2023): 470,
    ("ALDR", 2024, "NetIncomeLoss", 2023): 95,  # FY2024 10-K presents the amended FY2023 figures
    ("CEDR", 2023, "LiabilitiesAndStockholdersEquity", 2022): 10200,  # corrects the FY2022 identity break
    ("ELMW", 2023, "Revenues", 2022): 745, ("ELMW", 2023, "NetIncomeLoss", 2022): 58,  # restated comparatives
    ("ELMW", 2023, "Assets", 2022): 2050, ("ELMW", 2023, "LiabilitiesAndStockholdersEquity", 2022): 2050,
    ("ELMW", 2023, "StockholdersEquity", 2022): 800, ("ELMW", 2023, _EQNCI, 2022): 800,
    ("ELMW", 2023, "NetCashProvidedByUsedInOperatingActivities", 2022): 228,  # reclassified operating cash flow
}
#: current-period overrides: (ticker, fy, tag) -> USD millions
EDGE_CUR_OVERRIDES = {("CEDR", 2022, "LiabilitiesAndStockholdersEquity"): 10202}  # identity break (+2m)
M = 1_000_000


def _edge_period(fye: str, fy: int) -> str:
    if fye == "0131":
        return f"{fy + 1}-01-31"  # prior_year convention
    return f"{fy}-{fye[:2]}-{fye[2:]}"


def _edge_filed(ticker: str, fy: int) -> str:
    return {"ALDR": f"{fy + 1}-02-18", "BRCH": f"{fy + 1}-03-25", "CEDR": f"{fy + 1}-02-25",
            "DGWD": f"{fy + 1}-03-10", "ELMW": f"{fy}-11-20", "FIRS": f"{fy + 1}-02-28"}[ticker]


def _edge(tags: list[dict]) -> Fixture:
    companies, subs, facts = [], [], []
    seq = [0]

    def adsh(cik: int, filed: str) -> str:
        seq[0] += 1
        return f"{cik:010d}-{filed[2:4]}-{seq[0]:06d}"

    def fact(a: str, tag: str, ddate: str, qtrs: int, value: float, uom: str = "USD", coreg: str | None = None,
             segments: str | None = None) -> None:
        facts.append({"adsh": a, "tag": tag, "ddate": ddate, "qtrs": qtrs, "uom": uom, "coreg": coreg,
                      "segments": segments, "value": float(value)})

    filings: dict[tuple[str, int], tuple[str, str]] = {}
    for cik, tk, name, sector, fye, first in EDGE_COMPANIES:
        companies.append({"cik": cik, "ticker": tk, "name": name, "sector": sector, "fye": fye})
        ser = EDGE_SERIES[tk]
        for fy in range(first, FY_TO + 1):
            period, filed = _edge_period(fye, fy), _edge_filed(tk, fy)
            a = adsh(cik, filed)
            filings[(tk, fy)] = (a, period)
            subs.append({"adsh": a, "cik": cik, "form": "10-K", "fp": "FY", "fy": fy, "period": period, "fye": fye,
                         "filed": filed, "is_amendment": False})
            for tag, vals in ser.items():
                kind = TAGS[tag][0]
                lags = (0, 1, 2) if kind == "duration" else (0, 1)
                for lag in lags:
                    v = vals[fy - lag - 2019]
                    if lag == 0:
                        v = EDGE_CUR_OVERRIDES.get((tk, fy, tag), v)
                    else:
                        v = EDGE_CMP_OVERRIDES.get((tk, fy, tag, fy - lag), v)
                    if v is None:
                        continue
                    fact(a, tag, _edge_period(fye, fy - lag), 4 if kind == "duration" else 0, v * M)
    # --- ALDR: identical duplicate + segment row (FY2022); coreg row + quarterly fact (FY2024); 10-K/A (FY2023)
    a22, p22 = filings[("ALDR", 2022)]
    fact(a22, "Revenues", p22, 4, 1100 * M)
    fact(a22, "Revenues", p22, 4, 700 * M, segments="ProductOrServiceAxis=EquipmentMember")
    a24, p24 = filings[("ALDR", 2024)]
    fact(a24, "Assets", p24, 0, 400 * M, coreg="AlderCapitalLLC")
    fact(a24, "Revenues", p24, 1, 340 * M)
    _, p23 = filings[("ALDR", 2023)]
    am = adsh(9900001, "2024-05-20")
    subs.append({"adsh": am, "cik": 9900001, "form": "10-K/A", "fp": "FY", "fy": 2023, "period": p23, "fye": "1231",
                 "filed": "2024-05-20", "is_amendment": True})
    for tag, cur, prior in (("Revenues", 1250, 1100), ("GrossProfit", 470, 400), ("NetIncomeLoss", 95, 100)):
        fact(am, tag, p23, 4, cur * M)
        fact(am, tag, minus_year(p23), 4, prior * M)
    # --- BRCH: conflicting NetIncomeLoss (FY2022); a 10-Q for Q3 of fiscal 2024
    b22, bp22 = filings[("BRCH", 2022)]
    fact(b22, "NetIncomeLoss", bp22, 4, 365 * M)
    q = adsh(9900002, "2024-12-05")
    subs.append({"adsh": q, "cik": 9900002, "form": "10-Q", "fp": "Q3", "fy": 2024, "period": "2024-10-31",
                 "fye": "0131", "filed": "2024-12-05", "is_amendment": False})
    fact(q, "Assets", "2024-10-31", 0, 3700 * M)
    fact(q, _RFCE, "2024-10-31", 3, 4600 * M)
    fact(q, "NetIncomeLoss", "2024-10-31", 3, 290 * M)
    # --- CEDR: a EUR-denominated revenue fact (FY2023)
    c23, cp23 = filings[("CEDR", 2023)]
    fact(c23, "Revenues", cp23, 4, 460 * M, uom="EUR")
    tag_rows = [dict(t) for t in tags]
    if not any(t["tag"] == "SalesRevenueNet" for t in tag_rows):
        tag_rows.append({"tag": "SalesRevenueNet", "version": "us-gaap/2017", "tlabel": "Sales Revenue, Net",
                         "iord": "D", "crdr": "C", "datatype": "monetary", "statement": "IS"})
    tag_rows.sort(key=lambda t: t["tag"])
    subs.sort(key=lambda s: (s["cik"], s["fy"], s["filed"], s["adsh"]))
    data = {"companies": companies, "submissions": subs, "facts": _number_facts(facts), "tags": tag_rows}
    return _fixture(f"{DB_ID}__edge", "edge", data,
                    "Hand-crafted filings of six FICTITIOUS companies (CIK 99000xx; values synthetic) in the FSDS "
                    "schema: 10-K/A superseding a 10-K (ALDR FY2023), identical and conflicting duplicates (ALDR "
                    "FY2022, BRCH FY2022), segment / co-registrant / quarterly rows (ALDR), a 10-Q (BRCH), a January "
                    "year end with fy = year(period) - 1 (BRCH), fallback revenue tags (BRCH, ELMW FY2021 "
                    "SalesRevenueNet), zero revenue and losses (DGWD), restated comparatives (ELMW FY2022 in the "
                    "FY2023 10-K), a EUR fact and an identity break (CEDR), a late first filing and ranking ties (FIRS).")


# ================================================================================= fixtures
def build_fixtures(seed: int) -> list[Fixture]:
    data = _load_interim()
    all_ciks = {c["cik"] for c in data["companies"]}
    real_all = _select(data, all_ciks, FY_FROM)
    sub_ciks = _subset_ciks(data, seed)
    real_sub = _select(data, sub_ciks, SUBSET_FY_FROM)
    tick = sorted(c["ticker"] for c in real_sub["companies"])
    out = [
        _fixture(f"{DB_ID}__real_all", "real_sample", {**real_all, "facts": _number_facts(real_all["facts"])},
                 f"SEC FSDS 10-K filings FY{FY_FROM}-FY{FY_TO} of all {len(all_ciks)} curated filers with every "
                 "interim fact (current period and prior-year comparatives); built from data/interim/sec_fsds (1B)."),
        _fixture(f"{DB_ID}__real_subset", "real_sample", {**real_sub, "facts": _number_facts(real_sub["facts"])},
                 f"Seeded sector-stratified subset of {len(sub_ciks)} filers ({', '.join(tick)}) with fiscal years "
                 f"FY{SUBSET_FY_FROM}-FY{FY_TO} only (FY2021 values appear only as comparatives)."),
        _edge(real_all["tags"]),
    ]
    return out


# ================================================================================ text helpers
LABEL = {"revenue": "revenue", "net_income": "net income", "operating_income": "operating income",
         "total_assets": "total assets", "total_liabilities": "total liabilities",
         "stockholders_equity": "stockholders' equity", "cash": "cash and cash equivalents",
         "cfo": "operating cash flow", "capex": "capital expenditure", "gross_profit": "gross profit",
         "cost_of_revenue": "cost of revenue", "liabilities_and_equity": "total liabilities and equity",
         "equity_incl_nci": "equity including noncontrolling interests", "rnd_expense": "R&D expense",
         "fcf_proxy": "free-cash-flow proxy (cfo - capex)", "net_margin": "net margin (net income / revenue)"}
BASE_RULES = ["SEC-ANN-01", "SEC-FY-01", "SEC-AMD-01", "SEC-CONS-01", "SEC-USD-01", "SEC-DUP-01"]
R = {
    "formal": ("Use annual filings only (form 10-K or 10-K/A with fp 'FY') and consolidated USD facts (coreg and "
               "segments empty, uom 'USD') for the current period (ddate equal to the filing period; qtrs 4 for flows, "
               "0 for balances); identical duplicate facts count once, conflicting duplicates are ignored, and when a "
               "fiscal year has several filings each tag is taken from the latest-filed one (ties: highest adsh)."),
    "conversational": ("only use the annual 10-K/10-K/A numbers for the consolidated company in USD, let a later "
                       "amendment override the original filing, and skip facts reported twice with different values"),
    "abbreviated": "10-K/10-K/A fp=FY, consolidated (no coreg/segments), USD, ddate=period, latest filed wins, conflicting dups dropped",
    "business_terminology": ("on an as-filed consolidated USD basis, with 10-K/A amendments superseding the original "
                             "10-K and conflicting XBRL duplicates excluded"),
    "compound": ("keep annual filings (10-K/10-K/A, fp FY) and consolidated USD current-period facts, collapse identical "
                 "duplicates and drop conflicting ones, keep the latest-filed value per company, fiscal year and tag"),
}

#: resolution phrases for templates that also use prior-period comparatives (any ddate up to the period end)
R_ALL = {
    "formal": ("Use annual filings only (form 10-K or 10-K/A with fp 'FY') and consolidated USD facts (coreg and "
               "segments empty, uom 'USD') with qtrs 4 for flow tags and 0 for balance tags (tags.iord D / I) and any "
               "ddate up to the filing period; identical duplicate facts count once, conflicting duplicates are "
               "ignored, and when a fiscal year has several filings each (tag, ddate) is taken from the latest-filed "
               "one (ties: highest adsh)."),
    "compound": ("keep annual filings (10-K/10-K/A, fp FY) and consolidated USD facts, collapse identical duplicates "
                 "and drop conflicting ones, keep the latest-filed value per company, fiscal year, tag and ddate"),
}


def prec(m: str) -> str:
    return " > ".join(METRICS[m][0])


def mdef(m: str) -> str:
    tags = METRICS[m][0]
    if len(tags) == 1:
        return f"{LABEL[m]} (tag {tags[0]})"
    return f"{LABEL[m]} (first available of {', '.join(tags)})"


def mrules(*ms: str) -> list[str]:
    out = []
    if any(len(METRICS[m][0]) > 1 for m in ms):
        out.append("SEC-REV-01")
    if any(len(METRICS[m][0]) == 1 for m in ms):
        out.append("SEC-MET-01")
    return out


def _ctx(rules: list[str], **extra: Any) -> dict[str, Any]:
    return {"reporting_currency": "USD", "fiscal_year_basis": "submissions.fy as declared by the filer (SEC-FY-01)",
            "definitions": {r: RULES[r]["definition"] for r in rules}, **extra}


def _fyctx(fy: int) -> dict[str, Any]:
    return {"fiscal_year": f"FY{fy} (the fiscal year under review)"}


class _Info:
    def __init__(self, fixtures: dict[str, Fixture]):
        rows = {fid: fx.rows() for fid, fx in fixtures.items()}
        self.real = [f"{DB_ID}__real_all", f"{DB_ID}__real_subset"]
        self.all3 = self.real + [f"{DB_ID}__edge"]
        secs = [{c["sector"] for c in rows[f]["companies"]} for f in self.all3]
        self.sectors = sorted(set.intersection(*secs))
        self.tickers = sorted(set.intersection(*[{c["ticker"] for c in rows[f]["companies"]} for f in self.real]))


def _sector_filter_sql(sector: str | None, alias: str = "c") -> str:
    return f" AND {alias}.sector = '{sector}'" if sector else ""


def _sector_filter_py(sector: str | None, var: str = "x") -> str:
    return f"{var} = {var}[{var}['sector'] == '{sector}']\n" if sector else ""


# ===================================================================== T1 metric by company
def _t_metric_by_company(F: SpecFactory, I: _Info) -> None:
    params = [("revenue", 2023, None), ("net_income", 2024, None), ("operating_income", 2022, None),
              ("total_assets", 2024, None), ("stockholders_equity", 2023, None), ("cash", 2022, None),
              ("revenue", 2022, "Consumer Discretionary")]
    for m, fy, sector in params:
        rev = m == "revenue"
        cols = ["ticker", "revenue_tag", "revenue"] if rev else ["ticker", m]
        cl = ", ".join(cols)
        sql = f"""
{sql_current([m])}
SELECT c.ticker, {'m.tag AS revenue_tag, ' if rev else ''}m.value AS {m}
FROM mv m
JOIN companies c ON c.cik = m.cik
WHERE m.metric = '{m}' AND m.fy = {fy}{_sector_filter_sql(sector)}"""
        pandas = f"""
{py_current([m])}
x = mv[(mv['metric'] == '{m}') & (mv['fy'] == {fy})].merge(companies, on='cik')
{_sector_filter_py(sector)}result = x[['ticker', {"'tag', " if rev else ''}'value']]"""

        def oracle(t, m=m, fy=fy, sector=sector, rev=rev, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                if sector and b.sector(cik) != sector:
                    continue
                r = b.metric(cik, fy, m)
                if r is not None:
                    rows.append([b.ticker(cik), r[1], r[0]] if rev else [b.ticker(cik), r[0]])
            return frame(cols, rows)
        sec = f" in the {sector} sector" if sector else ""
        tagnote = " (revenue_tag = the tag that supplied the value)" if rev else ""
        intents = {
            "formal": f"For fiscal year FY{fy}, report each company's {mdef(m)}{sec}. {R['formal']} Return {cl}"
                      f"{tagnote}, only for companies with a value.",
            "conversational": f"What was {LABEL[m]} for each company{sec} in FY{fy}? Please {R['conversational']}"
                              f"{'; for revenue use the first tag available in the order ' + prec(m) if rev else ''}. "
                              f"Give me {cl}.",
            "abbreviated": f"FY{fy} {m}{sec} by company ({prec(m)}); {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Pull the FY{fy} {LABEL[m]}{sec} for every filer {R['business_terminology']}"
                                    f"{', applying the revenue tag hierarchy ' + prec(m) if rev else ' (' + prec(m) + ')'}"
                                    f": {cl}.",
            "ambiguous": f"Show each company's {LABEL[m]}{sec} for the fiscal year under review: {cl}.",
            "compound": f"Take the FY{fy} annual filings{sec}, {R['compound']}, then map tags to {LABEL[m]} "
                        f"({prec(m)}) and list {cl}.",
        }
        rules = BASE_RULES + mrules(m)
        F.add("annual_metric_by_company", task_type="resolved_annual_value", category="cleaning",
              difficulty="intermediate", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"],
              measures=[m], must=[str(fy)] + ([sector] if sector else []), ctx_tokens=[str(fy)],
              revenue_basis="tag precedence SEC-REV-01" if rev else None,
              context=_ctx(rules, **_fyctx(fy)), params={"metric": m, "fy": fy, "sector": sector})


# ===================================================================== T2 sector totals
def _t_sector_total(F: SpecFactory, I: _Info) -> None:
    for m, fy in [("revenue", 2023), ("total_assets", 2024), ("net_income", 2022)]:
        cols = ["sector", "company_count", f"total_{m}"]
        cl = ", ".join(cols)
        sql = f"""
{sql_current([m])}
SELECT c.sector, COUNT(*) AS company_count, SUM(m.value) AS total_{m}
FROM mv m
JOIN companies c ON c.cik = m.cik
WHERE m.metric = '{m}' AND m.fy = {fy}
GROUP BY c.sector"""
        pandas = f"""
{py_current([m])}
x = mv[(mv['metric'] == '{m}') & (mv['fy'] == {fy})].merge(companies, on='cik')
result = x.groupby('sector', as_index=False).agg(company_count=('cik', 'count'), total_{m}=('value', 'sum'))"""

        def oracle(t, m=m, fy=fy, cols=cols):
            b = FactBook(t)
            g: dict[str, list] = {}
            for cik in b.filers(fy):
                v = b.mval(cik, fy, m)
                if v is not None:
                    acc = g.setdefault(b.sector(cik), [0, 0.0])
                    acc[0] += 1
                    acc[1] += v
            return frame(cols, [[s, n, v] for s, (n, v) in sorted(g.items())])
        intents = {
            "formal": f"Aggregate FY{fy} {mdef(m)} by sector: company_count = number of companies with a value and "
                      f"total_{m} = the sum of their values. {R['formal']} Return {cl}.",
            "conversational": f"How much {LABEL[m]} did each sector report in FY{fy}, and from how many companies? "
                              f"Please {R['conversational']}. Show {cl}.",
            "abbreviated": f"FY{fy} {m} ({prec(m)}) by sector: count + sum; {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Sector roll-up of FY{fy} {LABEL[m]} {R['business_terminology']}: {cl}.",
            "ambiguous": f"Give me the sector totals of {LABEL[m]} for the year under review: {cl}.",
            "compound": f"Resolve FY{fy} {LABEL[m]} per company ({R['compound']}; tags {prec(m)}), attach each "
                        f"company's sector, then count companies and sum values per sector: {cl}.",
        }
        rules = BASE_RULES + mrules(m)
        F.add("sector_total", task_type="sector_aggregation", category="aggregation", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["sector"], measures=["company_count", f"total_{m}"],
              must=[str(fy)], ctx_tokens=[str(fy)], context=_ctx(rules, **_fyctx(fy)), params={"metric": m, "fy": fy})


# ===================================================================== T3 net margin
def _t_net_margin(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "revenue", "net_income", "net_margin"]
    cl = ", ".join(cols)
    for fy, sector in [(2022, None), (2023, None), (2024, "Health Care")]:
        sql = f"""
{sql_current(['revenue', 'net_income'])},
{sql_filers(fy)}
SELECT c.ticker, r.value AS revenue, n.value AS net_income,
       CASE WHEN r.value <> 0 THEN n.value * 1.0 / r.value END AS net_margin
FROM filers p
JOIN companies c ON c.cik = p.cik
LEFT JOIN mv r ON r.cik = p.cik AND r.fy = {fy} AND r.metric = 'revenue'
LEFT JOIN mv n ON n.cik = p.cik AND n.fy = {fy} AND n.metric = 'net_income'
WHERE 1 = 1{_sector_filter_sql(sector)}"""
        pandas = f"""
{py_current(['revenue', 'net_income'])}
{py_filers(fy)}
cur = mv[mv['fy'] == {fy}]
rev = cur[cur['metric'] == 'revenue'][['cik', 'value']].rename(columns={{'value': 'revenue'}})
ni = cur[cur['metric'] == 'net_income'][['cik', 'value']].rename(columns={{'value': 'net_income'}})
x = filers.merge(companies, on='cik').merge(rev, on='cik', how='left').merge(ni, on='cik', how='left')
{_sector_filter_py(sector)}x['net_margin'] = x['net_income'] / x['revenue'].where(x['revenue'] != 0)
result = x[['ticker', 'revenue', 'net_income', 'net_margin']]"""

        def oracle(t, fy=fy, sector=sector, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                if sector and b.sector(cik) != sector:
                    continue
                r, n = b.mval(cik, fy, "revenue"), b.mval(cik, fy, "net_income")
                rows.append([b.ticker(cik), r, n, n / r if r not in (None, 0) and n is not None else None])
            return frame(cols, rows)
        sec = f" in the {sector} sector" if sector else ""
        intents = {
            "formal": f"For every company{sec} with an annual filing for FY{fy}, report {mdef('revenue')}, net income "
                      f"(NetIncomeLoss) and net_margin = net income / revenue (NULL when either is missing or revenue is "
                      f"0). {R['formal']} Return {cl}.",
            "conversational": f"What were the net margins{sec} in FY{fy}? For each company that filed an annual report, "
                              f"divide NetIncomeLoss by revenue (first available of {prec('revenue')}), leaving it empty "
                              f"if a figure is missing or revenue is zero; {R['conversational']}. Show {cl}.",
            "abbreviated": f"FY{fy} net margin{sec}: NetIncomeLoss / revenue ({prec('revenue')}); NULL if missing or "
                           f"rev = 0; all FY filers; {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Net profit margin analysis for FY{fy}{sec}: bottom-line NetIncomeLoss over the top "
                                    f"line (revenue tag hierarchy {prec('revenue')}) for every annual filer "
                                    f"{R['business_terminology']}; undefined margins stay NULL: {cl}.",
            "ambiguous": f"What was each company's net margin{sec} for the year under review? Show {cl}.",
            "compound": f"List the FY{fy} annual filers{sec}, resolve revenue ({prec('revenue')}) and NetIncomeLoss "
                        f"({R['compound']}), left-join both, then compute net_margin = net_income / revenue unless "
                        f"revenue is 0 or missing: {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01", "SEC-MET-01", "SEC-NM-01"]
        F.add("net_margin", task_type="profitability_ratio", category="calculation", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["revenue", "net_income", "net_margin"],
              must=[str(fy)] + ([sector] if sector else []), ctx_tokens=[str(fy)], units="USD / ratio",
              revenue_basis="tag precedence SEC-REV-01", context=_ctx(rules, **_fyctx(fy)),
              params={"fy": fy, "sector": sector})


# ===================================================================== T4 gross margin
def _t_gross_margin(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "revenue", "gross_profit", "gross_profit_basis", "gross_margin"]
    cl = ", ".join(cols)
    ms = ["revenue", "cost_of_revenue", "gross_profit"]
    for fy in (2022, 2024):
        sql = f"""
{sql_current(ms)},
w AS (
  SELECT cik,
         MAX(CASE WHEN metric = 'revenue' THEN value END) AS revenue,
         MAX(CASE WHEN metric = 'cost_of_revenue' THEN value END) AS cost_of_revenue,
         MAX(CASE WHEN metric = 'gross_profit' THEN value END) AS gp_reported
  FROM mv
  WHERE fy = {fy}
  GROUP BY cik
),
g AS (
  SELECT cik, revenue,
         CASE WHEN gp_reported IS NOT NULL THEN gp_reported ELSE revenue - cost_of_revenue END AS gross_profit,
         CASE WHEN gp_reported IS NOT NULL THEN 'reported' ELSE 'derived' END AS gross_profit_basis
  FROM w
  WHERE gp_reported IS NOT NULL OR (revenue IS NOT NULL AND cost_of_revenue IS NOT NULL)
)
SELECT c.ticker, g.revenue, g.gross_profit, g.gross_profit_basis,
       CASE WHEN g.revenue <> 0 THEN g.gross_profit * 1.0 / g.revenue END AS gross_margin
FROM g
JOIN companies c ON c.cik = g.cik"""
        pandas = f"""
import numpy as np
{py_current(ms)}
w = (mv[mv['fy'] == {fy}].pivot(index='cik', columns='metric', values='value')
     .reindex(columns=['revenue', 'cost_of_revenue', 'gross_profit']).reset_index())
w = w.rename(columns={{'gross_profit': 'gp_reported'}})
w = w[w['gp_reported'].notna() | (w['revenue'].notna() & w['cost_of_revenue'].notna())].copy()
w['gross_profit'] = w['gp_reported'].where(w['gp_reported'].notna(), w['revenue'] - w['cost_of_revenue'])
w['gross_profit_basis'] = np.where(w['gp_reported'].notna(), 'reported', 'derived')
w['gross_margin'] = w['gross_profit'] / w['revenue'].where(w['revenue'] != 0)
x = w.merge(companies, on='cik')
result = x[['ticker', 'revenue', 'gross_profit', 'gross_profit_basis', 'gross_margin']]"""

        def oracle(t, fy=fy, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                r, cor, gp = (b.mval(cik, fy, m) for m in ms)
                if gp is not None:
                    basis = "reported"
                elif r is not None and cor is not None:
                    gp, basis = r - cor, "derived"
                else:
                    continue
                rows.append([b.ticker(cik), r, gp, basis, gp / r if r not in (None, 0) else None])
            return frame(cols, rows)
        intents = {
            "formal": f"Compute FY{fy} gross margin per company: gross_profit = GrossProfit when reported "
                      f"(gross_profit_basis 'reported'), otherwise revenue minus cost of revenue when both are reported "
                      f"(basis 'derived'; cost of revenue = {prec('cost_of_revenue')}); exclude companies where neither "
                      f"is possible. revenue = first available of {prec('revenue')}; gross_margin = gross_profit / revenue "
                      f"(NULL when revenue is missing or 0). {R['formal']} Return {cl}.",
            "conversational": f"Can you work out FY{fy} gross margins? Use the reported GrossProfit if there is one, "
                              f"otherwise revenue minus cost of revenue ({prec('cost_of_revenue')}) and say which basis "
                              f"you used; skip companies (like banks) with neither. Revenue is the first of "
                              f"{prec('revenue')}; {R['conversational']}. Columns: {cl}.",
            "abbreviated": f"FY{fy} GM: gp = GrossProfit ('reported') else rev - cor ('derived'; cor {prec('cost_of_revenue')}); "
                           f"rev {prec('revenue')}; gm = gp/rev (NULL if rev 0/missing); drop if no gp; "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Gross margin bridge for FY{fy} {R['business_terminology']}: take reported gross "
                                    f"profit where filed, otherwise derive it from the top line less cost of sales "
                                    f"({prec('cost_of_revenue')}); top line per hierarchy {prec('revenue')}; flag the "
                                    f"basis and omit filers without either: {cl}.",
            "ambiguous": f"Show gross margins for the year under review, flagging whether gross profit was reported or "
                         f"derived: {cl}.",
            "compound": f"Resolve FY{fy} revenue ({prec('revenue')}), cost of revenue ({prec('cost_of_revenue')}) and "
                        f"GrossProfit ({R['compound']}); take GrossProfit as 'reported' or revenue - cost of revenue as "
                        f"'derived', drop companies with neither, then divide by revenue (NULL if 0/missing): {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01", "SEC-MET-01", "SEC-GM-01"]
        F.add("gross_margin", task_type="profitability_ratio_with_fallback", category="calculation",
              difficulty="advanced", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"],
              measures=["gross_profit", "gross_margin"], must=[str(fy)], ctx_tokens=[str(fy)], units="USD / ratio",
              revenue_basis="tag precedence SEC-REV-01", context=_ctx(rules, **_fyctx(fy)), params={"fy": fy})


# ===================================================================== T5 operating margin
def _t_operating_margin(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "revenue", "operating_income", "operating_margin"]
    cl = ", ".join(cols)
    for fy in (2023, 2024):
        sql = f"""
{sql_current(['revenue', 'operating_income'])}
SELECT c.ticker, r.value AS revenue, o.value AS operating_income, o.value * 1.0 / r.value AS operating_margin
FROM mv r
JOIN mv o ON o.cik = r.cik AND o.fy = r.fy AND o.metric = 'operating_income'
JOIN companies c ON c.cik = r.cik
WHERE r.metric = 'revenue' AND r.fy = {fy} AND r.value <> 0"""
        pandas = f"""
{py_current(['revenue', 'operating_income'])}
cur = mv[mv['fy'] == {fy}]
r = cur[cur['metric'] == 'revenue'][['cik', 'value']].rename(columns={{'value': 'revenue'}})
o = cur[cur['metric'] == 'operating_income'][['cik', 'value']].rename(columns={{'value': 'operating_income'}})
x = r[r['revenue'] != 0].merge(o, on='cik').merge(companies, on='cik')
x['operating_margin'] = x['operating_income'] / x['revenue']
result = x[['ticker', 'revenue', 'operating_income', 'operating_margin']]"""

        def oracle(t, fy=fy, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                r, o = b.mval(cik, fy, "revenue"), b.mval(cik, fy, "operating_income")
                if r not in (None, 0) and o is not None:
                    rows.append([b.ticker(cik), r, o, o / r])
            return frame(cols, rows)
        intents = {
            "formal": f"Report FY{fy} operating margin = operating income (OperatingIncomeLoss) / {mdef('revenue')} for "
                      f"companies reporting both, excluding zero revenue. {R['formal']} Return {cl}.",
            "conversational": f"Which companies have an operating margin we can compute for FY{fy}? Divide "
                              f"OperatingIncomeLoss by revenue (first of {prec('revenue')}), skipping anyone missing either "
                              f"or with zero revenue; {R['conversational']}. Show {cl}.",
            "abbreviated": f"FY{fy} op margin = OperatingIncomeLoss / rev ({prec('revenue')}); both present, rev <> 0; "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"EBIT-style operating margin for FY{fy} {R['business_terminology']}: "
                                    f"OperatingIncomeLoss over the top line ({prec('revenue')}), filers reporting both "
                                    f"with non-zero revenue: {cl}.",
            "ambiguous": f"List operating margins for the year under review where they can be computed: {cl}.",
            "compound": f"Resolve FY{fy} revenue ({prec('revenue')}) and OperatingIncomeLoss ({R['compound']}), keep "
                        f"companies with both and non-zero revenue, divide: {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01", "SEC-MET-01", "SEC-OM-01"]
        F.add("operating_margin", task_type="profitability_ratio", category="calculation", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["operating_margin"],
              must=[str(fy)], ctx_tokens=[str(fy)], units="USD / ratio", revenue_basis="tag precedence SEC-REV-01",
              context=_ctx(rules, **_fyctx(fy)), params={"fy": fy})


# ===================================================================== T6 net margin screen
def _t_margin_screen(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "net_margin"]
    cl = ", ".join(cols)
    for thr, fy in [(0.20, 2024), (0.10, 2022)]:
        ts = f"{thr:.2f}"
        sql = f"""
{sql_current(['revenue', 'net_income'])}
SELECT c.ticker, n.value * 1.0 / r.value AS net_margin
FROM mv r
JOIN mv n ON n.cik = r.cik AND n.fy = r.fy AND n.metric = 'net_income'
JOIN companies c ON c.cik = r.cik
WHERE r.metric = 'revenue' AND r.fy = {fy} AND r.value <> 0
  AND n.value * 1.0 / r.value >= {ts}"""
        pandas = f"""
{py_current(['revenue', 'net_income'])}
cur = mv[mv['fy'] == {fy}]
r = cur[cur['metric'] == 'revenue'][['cik', 'value']].rename(columns={{'value': 'revenue'}})
n = cur[cur['metric'] == 'net_income'][['cik', 'value']].rename(columns={{'value': 'net_income'}})
x = r[r['revenue'] != 0].merge(n, on='cik').merge(companies, on='cik')
x['net_margin'] = x['net_income'] / x['revenue']
result = x[x['net_margin'] >= {ts}][['ticker', 'net_margin']]"""

        def oracle(t, fy=fy, thr=thr, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                r, n = b.mval(cik, fy, "revenue"), b.mval(cik, fy, "net_income")
                if r not in (None, 0) and n is not None and n / r >= thr:
                    rows.append([b.ticker(cik), n / r])
            return frame(cols, rows)
        intents = {
            "formal": f"List the companies whose FY{fy} net margin (NetIncomeLoss / {mdef('revenue')}) is at least {ts}; "
                      f"companies with missing figures or zero revenue are excluded. {R['formal']} Return {cl}.",
            "conversational": f"Which companies kept at least {ts} of revenue as net income in FY{fy}? Use NetIncomeLoss "
                              f"over revenue (first of {prec('revenue')}), {R['conversational']}. Show {cl}.",
            "abbreviated": f"FY{fy} screen: NetIncomeLoss/rev >= {ts} (rev {prec('revenue')}, rev <> 0); "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"High-margin screen for FY{fy}: filers with a net profit margin of {ts} or better "
                                    f"(revenue hierarchy {prec('revenue')}) {R['business_terminology']}: {cl}.",
            "ambiguous": f"Which companies cleared a net margin of {ts} in the year under review? Show {cl}.",
            "compound": f"Resolve FY{fy} revenue ({prec('revenue')}) and NetIncomeLoss ({R['compound']}), compute "
                        f"net margin where revenue <> 0, and keep margins >= {ts}: {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01", "SEC-MET-01", "SEC-NM-01"]
        F.add("net_margin_screen", task_type="ratio_threshold_filter", category="filtering", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["net_margin"], must=[str(fy), ts],
              ctx_tokens=[str(fy)], units="ratio", revenue_basis="tag precedence SEC-REV-01",
              context=_ctx(rules, **_fyctx(fy)), params={"fy": fy, "threshold": thr})


# ===================================================================== T8/T9 ROA and ROE
def _t_returns(F: SpecFactory, I: _Info) -> None:
    for ratio, bal, nm, fy in [("roa", "total_assets", "assets", 2023), ("roa", "total_assets", "assets", 2024),
                               ("roe", "stockholders_equity", "equity", 2022), ("roe", "stockholders_equity", "equity", 2024)]:
        tag = METRICS[bal][0][0]
        cols = ["ticker", "net_income", f"opening_{nm}", f"closing_{nm}", f"average_{nm}", ratio]
        cl = ", ".join(cols)
        sql = f"""
{sql_all_dates(['net_income', bal])}
SELECT c.ticker, n.value AS net_income, o.value AS opening_{nm}, b.value AS closing_{nm},
       (o.value + b.value) / 2.0 AS average_{nm},
       CASE WHEN o.value + b.value <> 0 THEN n.value / ((o.value + b.value) / 2.0) END AS {ratio}
FROM rv b
JOIN rv o ON o.cik = b.cik AND o.fy = b.fy AND o.tag = b.tag AND o.ddate = date(b.period, '-1 year')
JOIN rv n ON n.cik = b.cik AND n.fy = b.fy AND n.tag = 'NetIncomeLoss' AND n.ddate = n.period
JOIN companies c ON c.cik = b.cik
WHERE b.tag = '{tag}' AND b.fy = {fy} AND b.ddate = b.period"""
        pandas = f"""
{py_all_dates(['net_income', bal])}
cur = rv[rv['ddate'] == rv['period']]
b = cur[(cur['tag'] == '{tag}') & (cur['fy'] == {fy})][['cik', 'fy', 'period', 'value']]
b = b.rename(columns={{'value': 'closing_{nm}'}})
b['opening_date'] = b['period'] - pd.DateOffset(years=1)
o = rv[rv['tag'] == '{tag}'][['cik', 'fy', 'ddate', 'value']]
o = o.rename(columns={{'ddate': 'opening_date', 'value': 'opening_{nm}'}})
n = cur[cur['tag'] == 'NetIncomeLoss'][['cik', 'fy', 'value']].rename(columns={{'value': 'net_income'}})
x = b.merge(o, on=['cik', 'fy', 'opening_date']).merge(n, on=['cik', 'fy']).merge(companies, on='cik')
x['average_{nm}'] = (x['opening_{nm}'] + x['closing_{nm}']) / 2
x['{ratio}'] = x['net_income'] / x['average_{nm}'].where(x['average_{nm}'] != 0)
result = x[{cols!r}]"""

        def oracle(t, fy=fy, tag=tag, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                close, op = b.current(cik, fy, tag), b.prior_year(cik, fy, tag)
                ni = b.current(cik, fy, "NetIncomeLoss")
                if None in (close, op, ni):
                    continue
                avg = (op + close) / 2
                rows.append([b.ticker(cik), ni, op, close, avg, ni / avg if avg != 0 else None])
            return frame(cols, rows)
        full = "return on assets" if ratio == "roa" else "return on equity"
        intents = {
            "formal": f"Compute FY{fy} {full}: {ratio} = net income (NetIncomeLoss) / average_{nm}, where closing_{nm} "
                      f"is the current-period {tag} and opening_{nm} is the prior-year comparative {tag} (ddate one year "
                      f"before the period end) reported in the same fiscal year's annual filings, and average_{nm} = "
                      f"(opening + closing) / 2. {R_ALL['formal']} Only companies with all three values. Return {cl}.",
            "conversational": f"What was {ratio.upper()} for FY{fy}? Average the opening and closing {tag} – take the "
                              f"opening balance from the prior-year column of the same 10-K, not from last year's report "
                              f"– and divide NetIncomeLoss by it; {R['conversational']}. Show {cl}.",
            "abbreviated": f"FY{fy} {ratio} = NetIncomeLoss / avg({tag}); opening = prior-yr comparative in same FY "
                           f"filing (ddate = period - 1y); {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"{full.title()} for FY{fy} on an average-balance basis {R['business_terminology']}: "
                                    f"bottom line over the mean of opening (prior-year comparative as presented in the "
                                    f"current filing) and closing {tag}: {cl}.",
            "ambiguous": f"Give me {ratio.upper()} on average {nm} for the year under review: {cl}.",
            "compound": f"For FY{fy}, resolve closing {tag} (ddate = period), the opening {tag} comparative (ddate = "
                        f"period minus one year) and NetIncomeLoss from the same fiscal year's filings ({R_ALL['compound']}), "
                        f"average the balances and divide: {cl}.",
        }
        rules = BASE_RULES + ["SEC-MET-01", "SEC-AVG-01", "SEC-ROA-01"]
        F.add(ratio, task_type="return_on_average_balance", category="calculation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=[f"average_{nm}", ratio],
              must=[str(fy), tag], ctx_tokens=[str(fy), tag], units="USD / ratio",
              context=_ctx(rules, **_fyctx(fy), balance_tag=tag), params={"fy": fy, "ratio": ratio})


# ===================================================================== T10-T12 FCF proxy
_FCF_NOTE = "fcf_proxy = cfo (NetCashProvidedByUsedInOperatingActivities) - capex (PaymentsToAcquirePropertyPlantAndEquipment)"


def _t_fcf(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "cfo", "capex", "fcf_proxy"]
    cl = ", ".join(cols)
    for fy in (2023, 2024):
        sql = f"""
{sql_current(['cfo', 'capex'])}
SELECT c.ticker, o.value AS cfo, x.value AS capex, o.value - x.value AS fcf_proxy
FROM mv o
JOIN mv x ON x.cik = o.cik AND x.fy = o.fy AND x.metric = 'capex'
JOIN companies c ON c.cik = o.cik
WHERE o.metric = 'cfo' AND o.fy = {fy}"""
        pandas = f"""
{py_current(['cfo', 'capex'])}
cur = mv[mv['fy'] == {fy}]
o = cur[cur['metric'] == 'cfo'][['cik', 'value']].rename(columns={{'value': 'cfo'}})
k = cur[cur['metric'] == 'capex'][['cik', 'value']].rename(columns={{'value': 'capex'}})
x = o.merge(k, on='cik').merge(companies, on='cik')
x['fcf_proxy'] = x['cfo'] - x['capex']
result = x[['ticker', 'cfo', 'capex', 'fcf_proxy']]"""

        def oracle(t, fy=fy, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                o, k = b.mval(cik, fy, "cfo"), b.mval(cik, fy, "capex")
                if o is not None and k is not None:
                    rows.append([b.ticker(cik), o, k, o - k])
            return frame(cols, rows)
        intents = {
            "formal": f"Compute the FY{fy} free-cash-flow proxy per company: {_FCF_NOTE}, only where both are reported "
                      f"(a FinCodeSynth proxy, not company-defined FCF). {R['formal']} Return {cl}.",
            "conversational": f"Roughly how much free cash flow did each company generate in FY{fy}? Take operating cash "
                              f"flow minus capex (NetCashProvidedByUsedInOperatingActivities minus "
                              f"PaymentsToAcquirePropertyPlantAndEquipment), {R['conversational']}. Show {cl}.",
            "abbreviated": f"FY{fy} FCF proxy = NetCashProvidedByUsedInOperatingActivities - "
                           f"PaymentsToAcquirePropertyPlantAndEquipment; both required; {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"FCF proxy for FY{fy} (CFO less capital expenditure, "
                                    f"NetCashProvidedByUsedInOperatingActivities - PaymentsToAcquirePropertyPlantAndEquipment) "
                                    f"{R['business_terminology']}: {cl}.",
            "ambiguous": f"Show FCF by company for the year under review: {cl}.",
            "compound": f"Resolve FY{fy} NetCashProvidedByUsedInOperatingActivities and "
                        f"PaymentsToAcquirePropertyPlantAndEquipment ({R['compound']}), keep companies with both and "
                        f"subtract capex from cfo: {cl}.",
        }
        rules = BASE_RULES + ["SEC-MET-01", "SEC-FCF-01"]
        F.add("fcf_proxy", task_type="cash_flow_proxy", category="calculation", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["fcf_proxy"], must=[str(fy)],
              ctx_tokens=[str(fy)], context=_ctx(rules, **_fyctx(fy), FCF=_FCF_NOTE + " (proxy)"), params={"fy": fy})
    # ---- sector total
    fy = 2022
    cols = ["sector", "company_count", "total_fcf_proxy"]
    cl = ", ".join(cols)
    sql = f"""
{sql_current(['cfo', 'capex'])}
SELECT c.sector, COUNT(*) AS company_count, SUM(o.value - x.value) AS total_fcf_proxy
FROM mv o
JOIN mv x ON x.cik = o.cik AND x.fy = o.fy AND x.metric = 'capex'
JOIN companies c ON c.cik = o.cik
WHERE o.metric = 'cfo' AND o.fy = {fy}
GROUP BY c.sector"""
    pandas = f"""
{py_current(['cfo', 'capex'])}
cur = mv[mv['fy'] == {fy}]
o = cur[cur['metric'] == 'cfo'][['cik', 'value']].rename(columns={{'value': 'cfo'}})
k = cur[cur['metric'] == 'capex'][['cik', 'value']].rename(columns={{'value': 'capex'}})
x = o.merge(k, on='cik').merge(companies, on='cik')
x['fcf_proxy'] = x['cfo'] - x['capex']
result = x.groupby('sector', as_index=False).agg(company_count=('cik', 'count'), total_fcf_proxy=('fcf_proxy', 'sum'))"""

    def oracle_sector(t, fy=fy, cols=cols):
        b = FactBook(t)
        g: dict[str, list] = {}
        for cik in b.filers(fy):
            o, k = b.mval(cik, fy, "cfo"), b.mval(cik, fy, "capex")
            if o is not None and k is not None:
                acc = g.setdefault(b.sector(cik), [0, 0.0])
                acc[0] += 1
                acc[1] += o - k
        return frame(cols, [[s, n, v] for s, (n, v) in sorted(g.items())])
    intents = {
        "formal": f"Aggregate the FY{fy} free-cash-flow proxy ({_FCF_NOTE}) by sector over companies reporting both "
                  f"figures. {R['formal']} Return {cl}.",
        "conversational": f"Which sectors generated the most cash after capex in FY{fy}? Use operating cash flow minus "
                          f"PaymentsToAcquirePropertyPlantAndEquipment per company (both needed), {R['conversational']}, "
                          f"then add up by sector: {cl}.",
        "abbreviated": f"FY{fy} FCF proxy (NetCashProvidedByUsedInOperatingActivities - "
                       f"PaymentsToAcquirePropertyPlantAndEquipment) summed by sector; {R['abbreviated']}. Cols: {cl}.",
        "business_terminology": f"Sector cash-generation view for FY{fy}: CFO less capex proxy "
                                f"{R['business_terminology']}, aggregated by sector: {cl}.",
        "ambiguous": f"Total FCF by sector for the year under review, please: {cl}.",
        "compound": f"Resolve FY{fy} cfo and capex per company ({R['compound']}), compute cfo - capex where both exist, "
                    f"then count companies and sum by sector: {cl}.",
    }
    rules = BASE_RULES + ["SEC-MET-01", "SEC-FCF-01"]
    F.add("fcf_proxy_by_sector", task_type="cash_flow_proxy_aggregation", category="aggregation",
          difficulty="intermediate", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
          oracle=oracle_sector, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["sector"],
          measures=["company_count", "total_fcf_proxy"], must=[str(fy)], ctx_tokens=[str(fy)],
          context=_ctx(rules, **_fyctx(fy), FCF=_FCF_NOTE + " (proxy)"), params={"fy": fy})
    # ---- conversion
    fy = 2024
    cols = ["ticker", "fcf_proxy", "net_income", "fcf_conversion"]
    cl = ", ".join(cols)
    sql = f"""
{sql_current(['cfo', 'capex', 'net_income'])}
SELECT c.ticker, o.value - x.value AS fcf_proxy, n.value AS net_income,
       CASE WHEN n.value > 0 THEN (o.value - x.value) * 1.0 / n.value END AS fcf_conversion
FROM mv o
JOIN mv x ON x.cik = o.cik AND x.fy = o.fy AND x.metric = 'capex'
JOIN mv n ON n.cik = o.cik AND n.fy = o.fy AND n.metric = 'net_income'
JOIN companies c ON c.cik = o.cik
WHERE o.metric = 'cfo' AND o.fy = {fy}"""
    pandas = f"""
{py_current(['cfo', 'capex', 'net_income'])}
cur = mv[mv['fy'] == {fy}]
o = cur[cur['metric'] == 'cfo'][['cik', 'value']].rename(columns={{'value': 'cfo'}})
k = cur[cur['metric'] == 'capex'][['cik', 'value']].rename(columns={{'value': 'capex'}})
n = cur[cur['metric'] == 'net_income'][['cik', 'value']].rename(columns={{'value': 'net_income'}})
x = o.merge(k, on='cik').merge(n, on='cik').merge(companies, on='cik')
x['fcf_proxy'] = x['cfo'] - x['capex']
x['fcf_conversion'] = x['fcf_proxy'] / x['net_income'].where(x['net_income'] > 0)
result = x[['ticker', 'fcf_proxy', 'net_income', 'fcf_conversion']]"""

    def oracle_conv(t, fy=fy, cols=cols):
        b = FactBook(t)
        rows = []
        for cik in b.filers(fy):
            o, k, n = (b.mval(cik, fy, m) for m in ("cfo", "capex", "net_income"))
            if None not in (o, k, n):
                rows.append([b.ticker(cik), o - k, n, (o - k) / n if n > 0 else None])
        return frame(cols, rows)
    intents = {
        "formal": f"For FY{fy}, compute fcf_conversion = fcf_proxy / net income (NetIncomeLoss), with {_FCF_NOTE}; "
                  f"only companies reporting all three tags; fcf_conversion is NULL when net income is zero or negative. "
                  f"{R['formal']} Return {cl}.",
        "conversational": f"How well did FY{fy} profits turn into cash? Divide (operating cash flow minus capex) by "
                          f"NetIncomeLoss, leave it blank for loss-makers, {R['conversational']}. Show {cl}.",
        "abbreviated": f"FY{fy} FCF conversion = (NetCashProvidedByUsedInOperatingActivities - "
                       f"PaymentsToAcquirePropertyPlantAndEquipment) / NetIncomeLoss; NULL if NI <= 0; "
                       f"{R['abbreviated']}. Cols: {cl}.",
        "business_terminology": f"Cash conversion of earnings for FY{fy}: FCF proxy (CFO less capex) over bottom-line "
                                f"NetIncomeLoss {R['business_terminology']}; not meaningful (NULL) for non-positive "
                                f"earnings: {cl}.",
        "ambiguous": f"What was FCF conversion in the year under review? Show {cl}.",
        "compound": f"Resolve FY{fy} cfo, capex and NetIncomeLoss ({R['compound']}), keep companies with all three, "
                    f"compute cfo - capex and divide by net income when it is positive: {cl}.",
    }
    rules = BASE_RULES + ["SEC-MET-01", "SEC-FCF-01"]
    F.add("fcf_conversion", task_type="cash_conversion_ratio", category="calculation", difficulty="advanced",
          tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle_conv, intents=intents,
          cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["fcf_proxy", "fcf_conversion"],
          must=[str(fy)], ctx_tokens=[str(fy)], units="USD / ratio",
          context=_ctx(rules, **_fyctx(fy), FCF=_FCF_NOTE + " (proxy)"), params={"fy": fy})


# ===================================================================== T13 YoY growth
def _t_yoy(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "prior_value", "current_value", "yoy_growth"]
    cl = ", ".join(cols)
    for m, fy in [("revenue", 2024), ("net_income", 2023), ("revenue", 2023), ("operating_income", 2024)]:
        sql = f"""
{sql_current([m])}
SELECT c.ticker, p.value AS prior_value, m.value AS current_value,
       CASE WHEN p.value <> 0 THEN (m.value - p.value) * 1.0 / ABS(p.value) END AS yoy_growth
FROM mv m
JOIN companies c ON c.cik = m.cik
LEFT JOIN mv p ON p.cik = m.cik AND p.metric = m.metric AND p.fy = m.fy - 1
WHERE m.metric = '{m}' AND m.fy = {fy}"""
        pandas = f"""
{py_current([m])}
v = mv[mv['metric'] == '{m}'][['cik', 'fy', 'value']]
cur = v[v['fy'] == {fy}].rename(columns={{'value': 'current_value'}})
pri = v[v['fy'] == {fy - 1}][['cik', 'value']].rename(columns={{'value': 'prior_value'}})
x = cur.merge(pri, on='cik', how='left').merge(companies, on='cik')
x['yoy_growth'] = (x['current_value'] - x['prior_value']) / x['prior_value'].abs().where(x['prior_value'] != 0)
result = x[['ticker', 'prior_value', 'current_value', 'yoy_growth']]"""

        def oracle(t, m=m, fy=fy, cols=cols):
            b = FactBook(t)
            rows = []
            for cik in b.filers(fy):
                c = b.mval(cik, fy, m)
                if c is None:
                    continue
                p = b.mval(cik, fy - 1, m)
                rows.append([b.ticker(cik), p, c, (c - p) / abs(p) if p not in (None, 0) else None])
            return frame(cols, rows)
        intents = {
            "formal": f"Compute FY{fy} year-over-year growth of {mdef(m)} for every company with a FY{fy} value: "
                      f"prior_value = the resolved FY{fy - 1} value from the FY{fy - 1} filings (not the comparative "
                      f"column of the FY{fy} filing), yoy_growth = (current_value - prior_value) / ABS(prior_value), NULL "
                      f"when prior_value is missing or 0. {R['formal']} Return {cl}.",
            "conversational": f"How did {LABEL[m]} change from FY{fy - 1} to FY{fy}? Use each year's own annual report "
                              f"({prec(m)}), divide the change by the absolute FY{fy - 1} figure and leave growth empty "
                              f"if there is no usable prior year; {R['conversational']}. Show {cl}.",
            "abbreviated": f"YoY {m} FY{fy - 1}->FY{fy} ({prec(m)}): (cur - prior)/|prior|, prior from FY{fy - 1} filing, "
                           f"NULL if prior missing/0; {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Year-on-year {LABEL[m]} growth, FY{fy} vs FY{fy - 1} as originally filed "
                                    f"{R['business_terminology']} ({prec(m)}); growth on an absolute base, NULL where "
                                    f"the base is nil or unavailable: {cl}.",
            "ambiguous": f"Show year-over-year {LABEL[m]} growth for the year under review against the year before: {cl}.",
            "compound": f"Resolve {LABEL[m]} ({prec(m)}) for FY{fy} and FY{fy - 1} from each year's own filings "
                        f"({R['compound']}), left-join the prior year onto FY{fy} companies and compute "
                        f"(current - prior) / ABS(prior): {cl}.",
        }
        rules = BASE_RULES + mrules(m) + ["SEC-YOY-01"]
        F.add("yoy_growth", task_type="year_over_year_growth", category="calculation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["yoy_growth"],
              must=[str(fy), str(fy - 1)], ctx_tokens=[str(fy), str(fy - 1)], units="USD / ratio",
              context=_ctx(rules, **_fyctx(fy), prior_fiscal_year=f"FY{fy - 1}"), params={"metric": m, "fy": fy})


# ===================================================================== T14 growth series
def _t_growth_series(F: SpecFactory, I: _Info) -> None:
    for sector, m in [("Health Care", "revenue"), ("Consumer Discretionary", "net_income")]:
        cols = ["ticker", "fy", m, "yoy_growth"]
        cl = ", ".join(cols)
        sql = f"""
{sql_current([m])}
SELECT c.ticker, m.fy, m.value AS {m},
       CASE WHEN p.value <> 0 THEN (m.value - p.value) * 1.0 / ABS(p.value) END AS yoy_growth
FROM mv m
JOIN companies c ON c.cik = m.cik
LEFT JOIN mv p ON p.cik = m.cik AND p.metric = m.metric AND p.fy = m.fy - 1
WHERE m.metric = '{m}' AND c.sector = '{sector}'"""
        pandas = f"""
{py_current([m])}
v = mv[mv['metric'] == '{m}'][['cik', 'fy', 'value']]
pri = v.assign(fy=v['fy'] + 1).rename(columns={{'value': 'prior'}})
x = v.merge(pri, on=['cik', 'fy'], how='left').merge(companies, on='cik')
x = x[x['sector'] == '{sector}']
x['yoy_growth'] = (x['value'] - x['prior']) / x['prior'].abs().where(x['prior'] != 0)
result = x[['ticker', 'fy', 'value', 'yoy_growth']]"""

        def oracle(t, m=m, sector=sector, cols=cols):
            b = FactBook(t)
            rows = []
            for cik, fy in b.company_years():
                if b.sector(cik) != sector:
                    continue
                c = b.mval(cik, fy, m)
                if c is None:
                    continue
                p = b.mval(cik, fy - 1, m)
                rows.append([b.ticker(cik), fy, c, (c - p) / abs(p) if p not in (None, 0) else None])
            return frame(cols, rows)
        intents = {
            "formal": f"For companies in the {sector} sector, list every fiscal year with a resolved {mdef(m)} and its "
                      f"year-over-year growth against the previous fiscal year's own value (yoy_growth = (value - prior) "
                      f"/ ABS(prior), NULL when the prior year is missing or 0). {R['formal']} Return {cl}.",
            "conversational": f"Show me the {LABEL[m]} history of the {sector} companies year by year, with growth versus "
                              f"the year before (blank when there is no usable prior year); {R['conversational']}. "
                              f"Columns: {cl}.",
            "abbreviated": f"{sector}: {m} ({prec(m)}) per co./fy + YoY = (v - v_prev)/|v_prev| (NULL if prev missing/0); "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Multi-year {LABEL[m]} trend for the {sector} peer group {R['business_terminology']}, "
                                    f"with annual growth on an absolute prior-year base: {cl}.",
            "ambiguous": f"Give me the {LABEL[m]} trend with growth rates for the {sector} names: {cl}.",
            "compound": f"Resolve {LABEL[m]} ({prec(m)}) for every company-year ({R['compound']}), keep the {sector} "
                        f"sector, join each year to the previous fiscal year and compute growth: {cl}.",
        }
        rules = BASE_RULES + mrules(m) + ["SEC-YOY-01"]
        F.add("growth_series", task_type="time_series_growth", category="calculation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker", "fy"], measures=[m, "yoy_growth"],
              must=[sector], ctx_tokens=[], units="USD / ratio", context=_ctx(rules),
              params={"sector": sector, "metric": m})


# ===================================================================== T15 CAGR
def _t_cagr(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "start_fy", "end_fy", "start_value", "end_value", "cagr"]
    cl = ", ".join(cols)
    for m, rng_fy in [("revenue", None), ("total_assets", None), ("cfo", None), ("revenue", (2022, 2024))]:
        if rng_fy:
            s0, s1 = rng_fy
            bounds_sql = (f"b AS (\n  SELECT DISTINCT cik, {s0} AS start_fy, {s1} AS end_fy FROM mv WHERE metric = '{m}'\n)")
            bounds_py = (f"b = v[['cik']].drop_duplicates().assign(start_fy={s0}, end_fy={s1})")
        else:
            bounds_sql = (f"b AS (\n  SELECT cik, MIN(fy) AS start_fy, MAX(fy) AS end_fy FROM mv WHERE metric = '{m}'\n"
                          f"  GROUP BY cik HAVING MAX(fy) > MIN(fy)\n)")
            bounds_py = ("b = v.groupby('cik', as_index=False).agg(start_fy=('fy', 'min'), end_fy=('fy', 'max'))\n"
                         "b = b[b['end_fy'] > b['start_fy']]")
        sql = f"""
{sql_current([m])},
{bounds_sql}
SELECT c.ticker, b.start_fy, b.end_fy, s.value AS start_value, e.value AS end_value,
       pow(e.value * 1.0 / s.value, 1.0 / (b.end_fy - b.start_fy)) - 1 AS cagr
FROM b
JOIN mv s ON s.cik = b.cik AND s.fy = b.start_fy AND s.metric = '{m}'
JOIN mv e ON e.cik = b.cik AND e.fy = b.end_fy AND e.metric = '{m}'
JOIN companies c ON c.cik = b.cik
WHERE s.value > 0 AND e.value > 0"""
        pandas = f"""
{py_current([m])}
v = mv[mv['metric'] == '{m}'][['cik', 'fy', 'value']]
{bounds_py}
x = b.merge(v.rename(columns={{'fy': 'start_fy', 'value': 'start_value'}}), on=['cik', 'start_fy'])
x = x.merge(v.rename(columns={{'fy': 'end_fy', 'value': 'end_value'}}), on=['cik', 'end_fy'])
x = x[(x['start_value'] > 0) & (x['end_value'] > 0)].merge(companies, on='cik')
x['cagr'] = (x['end_value'] / x['start_value']) ** (1.0 / (x['end_fy'] - x['start_fy'])) - 1
result = x[['ticker', 'start_fy', 'end_fy', 'start_value', 'end_value', 'cagr']]"""

        def oracle(t, m=m, rng_fy=rng_fy, cols=cols):
            b = FactBook(t)
            years: dict[int, dict[int, float]] = {}
            for cik, fy in b.company_years():
                v = b.mval(cik, fy, m)
                if v is not None:
                    years.setdefault(cik, {})[fy] = v
            rows = []
            for cik, ys in years.items():
                s0, s1 = rng_fy if rng_fy else (min(ys), max(ys))
                if s1 <= s0 or s0 not in ys or s1 not in ys or ys[s0] <= 0 or ys[s1] <= 0:
                    continue
                rows.append([b.ticker(cik), s0, s1, ys[s0], ys[s1], (ys[s1] / ys[s0]) ** (1.0 / (s1 - s0)) - 1])
            return frame(cols, rows)
        if rng_fy:
            span = f"from FY{rng_fy[0]} to FY{rng_fy[1]} (start_fy = {rng_fy[0]}, end_fy = {rng_fy[1]})"
            span_s = f"FY{rng_fy[0]}-FY{rng_fy[1]}"
            must = [str(rng_fy[0]), str(rng_fy[1])]
            ctx = {"cagr_window": f"FY{rng_fy[0]} to FY{rng_fy[1]}"}
        else:
            span = "between each company's first and last fiscal years with a resolved value (start_fy, end_fy)"
            span_s = "first-to-last available FY"
            must, ctx = [], {"cagr_window": "each company's first to last fiscal year with a value"}
        intents = {
            "formal": f"Compute the compound annual growth rate of {mdef(m)} {span}: cagr = (end_value / start_value) ^ "
                      f"(1 / (end_fy - start_fy)) - 1, only when end_fy > start_fy and both values are positive. "
                      f"{R['formal']} Return {cl}.",
            "conversational": f"What's the annualised growth in {LABEL[m]} per company, {span}? Only where both "
                              f"endpoint values are positive; {R['conversational']}. Give {cl}.",
            "abbreviated": f"CAGR {m} ({prec(m)}), {span_s}: (end/start)^(1/(end_fy - start_fy)) - 1; both > 0; "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Compound annual growth of {LABEL[m]} ({prec(m)}), {span_s}, "
                                    f"{R['business_terminology']}; endpoints must be positive: {cl}.",
            "ambiguous": f"What's the CAGR of {LABEL[m]} over the analysis window for each company? Show {cl}.",
            "compound": f"Resolve {LABEL[m]} ({prec(m)}) per company-year ({R['compound']}), pick start and end years "
                        f"({span_s}), keep positive endpoints and annualise the growth: {cl}.",
        }
        rules = BASE_RULES + mrules(m) + ["SEC-CAGR-01"]
        F.add("cagr", task_type="compound_growth", category="calculation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["cagr"], must=must,
              ctx_tokens=list(must), units="USD / ratio", context=_ctx(rules, **ctx),
              params={"metric": m, "window": list(rng_fy) if rng_fy else "first_to_last"})


# ===================================================================== T16-T18 restatements
def _restate_pairs(b: FactBook, statement: str | None = None, tags: tuple[str, ...] | None = None):
    for (cik, fy, tag, ddate), orig in sorted(b.resolved.items()):
        if ddate != b.fy_period.get((cik, fy)):
            continue
        if statement and statement != "*" and TAGS[tag][1] != statement:
            continue
        if tags and tag not in tags:
            continue
        if statement and tag not in b.tags:
            continue
        comp = b.next_comparative(cik, fy, tag)
        if comp is not None:
            yield cik, fy, tag, orig, comp


_RST_SQL_JOIN = """FROM rv o
JOIN rv n ON n.cik = o.cik AND n.fy = o.fy + 1 AND n.tag = o.tag AND n.ddate = o.period
JOIN companies c ON c.cik = o.cik
WHERE o.ddate = o.period"""
_RST_PY_JOIN = """o = rv[rv['ddate'] == rv['period']].copy()
o['next_fy'] = o['fy'] + 1
n = rv[['cik', 'fy', 'tag', 'ddate', 'value']].rename(
    columns={'fy': 'next_fy', 'ddate': 'period', 'value': 'comparative_value'})
x = o.merge(n, on=['cik', 'next_fy', 'tag', 'period']).merge(companies, on='cik')
x['difference'] = x['comparative_value'] - x['value']"""
_RST_DEF = ("original_value = the resolved current-period value of the tag for fiscal year fy; comparative_value = the "
            "value with ddate equal to the FY fy period end reported in the FY fy+1 annual filings (resolved the same "
            "way)")


def _t_restatements(F: SpecFactory, I: _Info) -> None:
    stname = {"IS": "income statement", "BS": "balance sheet", "CF": "cash flow statement"}
    cols = ["ticker", "fy", "tag", "original_value", "comparative_value", "difference"]
    cl = ", ".join(cols)
    for st in ("IS", "BS", "CF"):
        sql = f"""
{sql_all_dates(statement=st)}
SELECT c.ticker, o.fy, o.tag, o.value AS original_value, n.value AS comparative_value,
       n.value - o.value AS difference
{_RST_SQL_JOIN}
  AND ABS(n.value - o.value) > {RESTATEMENT_TOL}"""
        pandas = f"""
{py_all_dates(statement=st)}
{_RST_PY_JOIN}
x = x[x['difference'].abs() > {RESTATEMENT_TOL}]
result = x[['ticker', 'fy', 'tag', 'value', 'comparative_value', 'difference']]"""

        def oracle(t, st=st, cols=cols):
            b = FactBook(t)
            return frame(cols, [[b.ticker(cik), fy, tag, o, c, c - o] for cik, fy, tag, o, c in _restate_pairs(b, st)
                                if abs(c - o) > RESTATEMENT_TOL])
        s = stname[st]
        intents = {
            "formal": f"Detect restatements of {s} tags (tags.statement = '{st}', period type from tags.iord): "
                      f"{_RST_DEF}; difference = comparative_value - original_value; report pairs with ABS(difference) > "
                      f"0.5 USD. {R_ALL['formal']} Return {cl}.",
            "conversational": f"Which {s} figures were changed when they were shown again as last year's comparative in "
                              f"the next 10-K? Compare each original annual value (statement '{st}') with the comparative "
                              f"in the following year's filing, flag differences above 0.5 USD; {R['conversational']}. "
                              f"Show {cl}.",
            "abbreviated": f"Restatements, statement '{st}': orig (FY t, ddate=period) vs comparative (FY t+1 filing, "
                           f"ddate = FY t period); |diff| > 0.5; latest filed wins, conflicting dups dropped, "
                           f"consolidated USD. Cols: {cl}.",
            "business_terminology": f"Prior-period restatement log for the {s} ('{st}'): originally reported annual "
                                    f"amounts versus the re-presented comparatives in the subsequent 10-K "
                                    f"{R['business_terminology']}, materiality floor 0.5 USD: {cl}.",
            "ambiguous": f"List the restated {s} ('{st}') amounts: {cl}.",
            "compound": f"Resolve every '{st}' tag value per company, fiscal year and ddate ({R_ALL['compound']}), "
                        f"join each FY t current value to the FY t+1 filings' value at the FY t period end, keep "
                        f"|difference| > 0.5: {cl}.",
        }
        rules = BASE_RULES + ["SEC-RST-01"]
        F.add("restatement_list", task_type="restatement_detection", category="reconciliation", difficulty="advanced",
              tables=["facts", "submissions", "companies", "tags"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker", "fy", "tag"],
              measures=["original_value", "comparative_value", "difference"], must=[f"'{st}'"],
              ctx_tokens=[], context=_ctx(rules, restatement_tolerance_usd=RESTATEMENT_TOL),
              params={"statement": st})
    # ---- summary per company
    cols = ["ticker", "pairs_compared", "pairs_restated"]
    cl = ", ".join(cols)
    for fy in (None, 2022):
        fyw = f"\n  AND o.fy = {fy}" if fy else ""
        sql = f"""
{sql_all_dates(statement='*')}
SELECT c.ticker, COUNT(*) AS pairs_compared,
       SUM(CASE WHEN ABS(n.value - o.value) > {RESTATEMENT_TOL} THEN 1 ELSE 0 END) AS pairs_restated
{_RST_SQL_JOIN}{fyw}
GROUP BY c.cik, c.ticker"""
        pyf = f"x = x[x['fy'] == {fy}]\n" if fy else ""
        pandas = f"""
{py_all_dates(statement='*')}
{_RST_PY_JOIN}
{pyf}x['restated'] = (x['difference'].abs() > {RESTATEMENT_TOL}).astype(int)
result = x.groupby('ticker', as_index=False).agg(pairs_compared=('tag', 'size'), pairs_restated=('restated', 'sum'))"""

        def oracle_sum(t, fy=fy, cols=cols):
            b = FactBook(t)
            g: dict[str, list[int]] = {}
            for cik, y, tag, o, c in _restate_pairs(b, "*"):
                if fy and y != fy:
                    continue
                acc = g.setdefault(b.ticker(cik), [0, 0])
                acc[0] += 1
                acc[1] += int(abs(c - o) > RESTATEMENT_TOL)
            return frame(cols, [[k, *v] for k, v in sorted(g.items())])
        scope = f"original fiscal year FY{fy} (compared with the FY{fy + 1} filings)" if fy else "all fiscal years"
        scope_s = f"FY{fy} vs FY{fy + 1} comparatives" if fy else "all years"
        intents = {
            "formal": f"Summarise restatements per company over every curated tag in the tags table, {scope}: a pair is "
                      f"compared when both values exist ({_RST_DEF}) and restated when they differ by more than 0.5 USD. "
                      f"Use annual filings (10-K/10-K/A, fp 'FY'), consolidated USD facts with qtrs matching tags.iord, "
                      f"identical duplicates once, conflicting duplicates ignored, latest filed wins. Return {cl}.",
            "conversational": f"How often did each company change numbers it had already reported ({scope})? Count the "
                              f"value pairs you can compare against the next year's comparative and how many moved by "
                              f"more than 0.5 USD; {R['conversational']}. Show {cl}.",
            "abbreviated": f"Restatement summary by co., {scope_s}: pairs (orig FY t vs FY t+1 comparative) compared + "
                           f"restated (|diff| > 0.5), all tags; consolidated USD, latest filed wins. Cols: {cl}.",
            "business_terminology": f"Restatement frequency scorecard ({scope_s}) {R['business_terminology']}: comparable "
                                    f"prior-period pairs and those re-presented by more than 0.5 USD: {cl}.",
            "ambiguous": f"How many restatements does each company have ({scope_s})? Show {cl}.",
            "compound": f"Resolve all tag values per company, fiscal year and ddate, pair each FY t original with the "
                        f"FY t+1 comparative ({scope_s}), then count pairs and pairs with |difference| > 0.5 per company: "
                        f"{cl}.",
        }
        rules = BASE_RULES + ["SEC-RST-01"]
        F.add("restatement_summary", task_type="restatement_frequency", category="reconciliation",
              difficulty="advanced", tables=["facts", "submissions", "companies", "tags"], sql=sql, pandas=pandas,
              oracle=oracle_sum, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"],
              measures=["pairs_compared", "pairs_restated"], must=[str(fy)] if fy else [],
              ctx_tokens=[str(fy)] if fy else [], units="count",
              context=_ctx(rules, restatement_tolerance_usd=RESTATEMENT_TOL, **({"original_fiscal_year": f"FY{fy}"} if fy else {})),
              params={"fy": fy})
    # ---- original vs comparative for one metric
    cols = ["ticker", "original_value", "comparative_value", "relative_change"]
    cl = ", ".join(cols)
    for m, fy in [("net_income", 2022), ("total_assets", 2022), ("cfo", 2023)]:
        tag = METRICS[m][0][0]
        sql = f"""
{sql_all_dates([m])}
SELECT c.ticker, o.value AS original_value, n.value AS comparative_value,
       CASE WHEN o.value <> 0 THEN (n.value - o.value) * 1.0 / ABS(o.value) END AS relative_change
{_RST_SQL_JOIN}
  AND o.fy = {fy}"""
        pandas = f"""
{py_all_dates([m])}
{_RST_PY_JOIN}
x = x[x['fy'] == {fy}]
x['relative_change'] = x['difference'] / x['value'].abs().where(x['value'] != 0)
result = x[['ticker', 'value', 'comparative_value', 'relative_change']]"""

        def oracle_cmp(t, tag=tag, fy=fy, cols=cols):
            b = FactBook(t)
            rows = [[b.ticker(cik), o, c, (c - o) / abs(o) if o != 0 else None]
                    for cik, y, tg, o, c in _restate_pairs(b, None, (tag,)) if y == fy]
            return frame(cols, rows)
        intents = {
            "formal": f"Compare each company's FY{fy} {tag} as originally reported with the same amount shown as the "
                      f"comparative in its FY{fy + 1} annual filings ({_RST_DEF}); relative_change = (comparative_value - "
                      f"original_value) / ABS(original_value), NULL when the original is 0; only companies with both. "
                      f"Use annual filings (10-K/10-K/A, fp 'FY'), consolidated USD facts, identical duplicates once, "
                      f"conflicting duplicates ignored, latest filed wins. Return {cl}.",
            "conversational": f"Did FY{fy} {tag} change when it reappeared as last year's number in the FY{fy + 1} 10-K? "
                              f"Show the original, the comparative and the relative change for each company; "
                              f"{R['conversational']}. Columns: {cl}.",
            "abbreviated": f"FY{fy} {tag}: orig vs FY{fy + 1} comparative (ddate = FY{fy} period), rel chg = (cmp - orig)"
                           f"/|orig|; consolidated USD, latest filed wins. Cols: {cl}.",
            "business_terminology": f"As-reported versus as-re-presented FY{fy} {tag} (prior-year comparative in the "
                                    f"FY{fy + 1} 10-K) {R['business_terminology']}, with the relative revision: {cl}.",
            "ambiguous": f"How much did the {tag} figure move between the original report and the following year's "
                         f"comparative for the year under review? Show {cl}.",
            "compound": f"Resolve {tag} values by company, fiscal year and ddate, take the FY{fy} current value and the "
                        f"FY{fy + 1} filings' value dated at the FY{fy} period end, and compute the relative change: {cl}.",
        }
        rules = BASE_RULES + ["SEC-MET-01", "SEC-RST-01"]
        F.add("comparative_vs_original", task_type="as_reported_vs_comparative", category="reconciliation",
              difficulty="intermediate", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
              oracle=oracle_cmp, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"],
              measures=["relative_change"], must=[str(fy), tag], ctx_tokens=[str(fy)], units="USD / ratio",
              context=_ctx(rules, **_fyctx(fy)), params={"metric": m, "fy": fy})


# ===================================================================== T19-T20 balance-sheet checks
def _t_identity(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "fy", "total_assets", "liabilities_and_equity", "difference", "identity_holds"]
    cl = ", ".join(cols)
    for fy in (2022, None):
        fyw = f" AND a.fy = {fy}" if fy else ""
        sql = f"""
{sql_current(['total_assets', 'liabilities_and_equity'])}
SELECT c.ticker, a.fy, a.value AS total_assets, l.value AS liabilities_and_equity, a.value - l.value AS difference,
       CASE WHEN ABS(a.value - l.value) <= {IDENTITY_TOL} THEN 1 ELSE 0 END AS identity_holds
FROM mv a
JOIN mv l ON l.cik = a.cik AND l.fy = a.fy AND l.metric = 'liabilities_and_equity'
JOIN companies c ON c.cik = a.cik
WHERE a.metric = 'total_assets'{fyw}"""
        pyf = f"x = x[x['fy'] == {fy}]\n" if fy else ""
        pandas = f"""
{py_current(['total_assets', 'liabilities_and_equity'])}
a = mv[mv['metric'] == 'total_assets'][['cik', 'fy', 'value']].rename(columns={{'value': 'total_assets'}})
l = mv[mv['metric'] == 'liabilities_and_equity'][['cik', 'fy', 'value']].rename(columns={{'value': 'liabilities_and_equity'}})
x = a.merge(l, on=['cik', 'fy']).merge(companies, on='cik')
{pyf}x['difference'] = x['total_assets'] - x['liabilities_and_equity']
x['identity_holds'] = x['difference'].abs() <= {IDENTITY_TOL}
result = x[['ticker', 'fy', 'total_assets', 'liabilities_and_equity', 'difference', 'identity_holds']]"""

        def oracle(t, fy=fy, cols=cols):
            b = FactBook(t)
            rows = []
            for cik, y in b.company_years():
                if fy and y != fy:
                    continue
                a, l = b.mval(cik, y, "total_assets"), b.mval(cik, y, "liabilities_and_equity")
                if a is not None and l is not None:
                    rows.append([b.ticker(cik), y, a, l, a - l, abs(a - l) <= IDENTITY_TOL])
            return frame(cols, rows)
        scope = f"FY{fy}" if fy else "every fiscal year"
        intents = {
            "formal": f"Check the balance-sheet identity for {scope}: for each company-year reporting both Assets and "
                      f"LiabilitiesAndStockholdersEquity, difference = Assets - LiabilitiesAndStockholdersEquity and "
                      f"identity_holds is true when ABS(difference) <= 0.5 USD. {R['formal']} Return {cl}.",
            "conversational": f"Do total assets equal total liabilities and equity ({scope})? For every company-year with "
                              f"both Assets and LiabilitiesAndStockholdersEquity, show the difference and whether it is "
                              f"within 0.5 USD; {R['conversational']}. Columns: {cl}.",
            "abbreviated": f"BS identity {scope}: Assets - LiabilitiesAndStockholdersEquity, ok if |diff| <= 0.5; "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Balance-sheet tie-out ({scope}) {R['business_terminology']}: Assets versus "
                                    f"LiabilitiesAndStockholdersEquity with a 0.5 USD tolerance: {cl}.",
            "ambiguous": f"Does the balance sheet balance ({scope})? Show {cl}.",
            "compound": f"Resolve Assets and LiabilitiesAndStockholdersEquity per company-year ({R['compound']}) for "
                        f"{scope}, subtract, and flag |difference| <= 0.5: {cl}.",
        }
        rules = BASE_RULES + ["SEC-MET-01", "SEC-BSI-01"]
        F.add("balance_sheet_identity", task_type="accounting_identity_check", category="validation",
              difficulty="intermediate", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker", "fy"],
              measures=["difference", "identity_holds"], must=[str(fy)] if fy else [], ctx_tokens=[],
              context=_ctx(rules, identity_tolerance_usd=IDENTITY_TOL), params={"fy": fy})
    # ---- equity gap
    cols = ["ticker", "fy", "total_assets", "total_liabilities", "equity_incl_nci", "gap"]
    cl = ", ".join(cols)
    ms = ["total_assets", "total_liabilities", "equity_incl_nci"]
    for thr in (1_000_000, 1_000_000_000):
        ts = f"{thr:,}"
        sql = f"""
{sql_current(ms)},
w AS (
  SELECT cik, fy,
         MAX(CASE WHEN metric = 'total_assets' THEN value END) AS total_assets,
         MAX(CASE WHEN metric = 'total_liabilities' THEN value END) AS total_liabilities,
         MAX(CASE WHEN metric = 'equity_incl_nci' THEN value END) AS equity_incl_nci
  FROM mv
  GROUP BY cik, fy
)
SELECT c.ticker, w.fy, w.total_assets, w.total_liabilities, w.equity_incl_nci,
       w.total_assets - (w.total_liabilities + w.equity_incl_nci) AS gap
FROM w
JOIN companies c ON c.cik = w.cik
WHERE ABS(w.total_assets - (w.total_liabilities + w.equity_incl_nci)) > {thr}"""
        pandas = f"""
{py_current(ms)}
w = (mv.pivot(index=['cik', 'fy'], columns='metric', values='value')
     .reindex(columns=['total_assets', 'total_liabilities', 'equity_incl_nci']).reset_index())
w = w.dropna(subset=['total_assets', 'total_liabilities', 'equity_incl_nci'])
w['gap'] = w['total_assets'] - (w['total_liabilities'] + w['equity_incl_nci'])
x = w[w['gap'].abs() > {thr}].merge(companies, on='cik')
result = x[['ticker', 'fy', 'total_assets', 'total_liabilities', 'equity_incl_nci', 'gap']]"""

        def oracle_gap(t, thr=thr, cols=cols):
            b = FactBook(t)
            rows = []
            for cik, y in b.company_years():
                a, l, e = (b.mval(cik, y, m) for m in ms)
                if None not in (a, l, e) and abs(a - (l + e)) > thr:
                    rows.append([b.ticker(cik), y, a, l, e, a - (l + e)])
            return frame(cols, rows)
        eq = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
        intents = {
            "formal": f"Find company-years where Assets differs from Liabilities plus {eq} (equity_incl_nci) by more than "
                      f"{ts} USD in absolute value (gap = Assets - (Liabilities + equity_incl_nci), e.g. temporary "
                      f"equity); only company-years reporting all three tags. {R['formal']} Return {cl}.",
            "conversational": f"Where doesn't Assets equal Liabilities plus total equity including minorities ({eq})? "
                              f"List company-years whose gap is bigger than {ts} USD either way; {R['conversational']}. "
                              f"Columns: {cl}.",
            "abbreviated": f"Equity gap: Assets - (Liabilities + {eq}); |gap| > {ts}; all 3 present; {R['abbreviated']}. "
                           f"Cols: {cl}.",
            "business_terminology": f"Mezzanine / temporary-equity diagnostic {R['business_terminology']}: company-years "
                                    f"where Assets less Liabilities and {eq} exceeds {ts} USD in absolute terms: {cl}.",
            "ambiguous": f"Which company-years have an equity gap above {ts} USD? Show {cl}.",
            "compound": f"Resolve Assets, Liabilities and {eq} per company-year ({R['compound']}), keep rows with all "
                        f"three, compute the gap and keep |gap| > {ts}: {cl}.",
        }
        rules = BASE_RULES + ["SEC-MET-01", "SEC-BSI-01"]
        F.add("equity_gap_check", task_type="accounting_identity_gap", category="validation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle_gap,
              intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker", "fy"], measures=["gap"],
              must=[ts], ctx_tokens=[], context=_ctx(rules), params={"threshold": thr})


# ===================================================================== T21-T22 data quality
CORE = ["revenue", "net_income", "total_assets", "total_liabilities", "stockholders_equity", "cfo"]


def _t_quality(F: SpecFactory, I: _Info) -> None:
    cols = ["ticker", "metric"]
    cl = ", ".join(cols)
    corelist = ", ".join(CORE)
    for fy in (2022, 2024):
        core_values = ", ".join(f"('{m}')" for m in CORE)
        sql = f"""
{sql_current(CORE)},
{sql_filers(fy)},
core(metric) AS (VALUES {core_values})
SELECT c.ticker, k.metric
FROM filers p
CROSS JOIN core k
JOIN companies c ON c.cik = p.cik
LEFT JOIN mv m ON m.cik = p.cik AND m.fy = {fy} AND m.metric = k.metric
WHERE m.value IS NULL"""
        pandas = f"""
{py_current(CORE)}
{py_filers(fy)}
core = pd.DataFrame({{'metric': {CORE!r}}})
x = filers.merge(core, how='cross').merge(mv[mv['fy'] == {fy}][['cik', 'metric', 'value']], on=['cik', 'metric'], how='left')
x = x[x['value'].isna()].merge(companies, on='cik')
result = x[['ticker', 'metric']]"""

        def oracle(t, fy=fy, cols=cols):
            b = FactBook(t)
            return frame(cols, [[b.ticker(cik), m] for cik in b.filers(fy) for m in CORE if b.mval(cik, fy, m) is None])
        intents = {
            "formal": f"For each company with an annual filing for FY{fy}, list the core metrics ({corelist}) that have "
                      f"no resolved value; revenue uses {prec('revenue')}, the others their single tag (no derivation). "
                      f"{R['formal']} Return one row per missing pair: {cl}.",
            "conversational": f"Which of the core figures ({corelist}) are missing for each company that filed for "
                              f"FY{fy}? Don't derive anything; {R['conversational']}. List {cl}.",
            "abbreviated": f"FY{fy} gaps: filers x core ({corelist}) with no resolved value; rev {prec('revenue')}; "
                           f"{R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Core-metric completeness exceptions for the FY{fy} filing cohort "
                                    f"{R['business_terminology']} (metrics: {corelist}): {cl}.",
            "ambiguous": f"Which core metrics ({corelist}) are missing per company for the year under review? Show {cl}.",
            "compound": f"Take the FY{fy} annual filers, cross them with the core list ({corelist}), resolve values "
                        f"({R['compound']}) and keep the combinations without a value: {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01", "SEC-MET-01", "SEC-COV-01"]
        F.add("missing_core_metrics", task_type="completeness_check", category="validation",
              difficulty="intermediate", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["ticker", "metric"],
              measures=[], must=[str(fy)], ctx_tokens=[str(fy)], units=None, context=_ctx(rules, **_fyctx(fy)),
              params={"fy": fy, "core": CORE})
    # ---- raw duplicate keys
    cols = ["adsh", "tag", "ddate", "qtrs", "row_count", "distinct_values", "status"]
    cl = ", ".join(cols)
    sql = """
SELECT f.adsh, f.tag, f.ddate, f.qtrs, COUNT(*) AS row_count, COUNT(DISTINCT f.value) AS distinct_values,
       CASE WHEN COUNT(DISTINCT f.value) > 1 THEN 'conflict' ELSE 'identical' END AS status
FROM facts f
GROUP BY f.adsh, f.tag, f.ddate, f.qtrs, f.uom, f.coreg, f.segments
HAVING COUNT(*) > 1"""
    pandas = """
import numpy as np
key = ['adsh', 'tag', 'ddate', 'qtrs', 'uom', 'coreg', 'segments']
g = facts.groupby(key, dropna=False, as_index=False).agg(row_count=('fact_id', 'size'), distinct_values=('value', 'nunique'))
g = g[g['row_count'] > 1].copy()
g['status'] = np.where(g['distinct_values'] > 1, 'conflict', 'identical')
result = g[['adsh', 'tag', 'ddate', 'qtrs', 'row_count', 'distinct_values', 'status']]"""

    def oracle_dup(t, cols=cols):
        b = FactBook(t)
        rows = []
        for (adsh, tag, ddate, qtrs, _u, _c, _s), vals in sorted(b.raw_groups.items(), key=lambda kv: str(kv[0])):
            if len(vals) > 1:
                n = len(set(vals))
                rows.append([adsh, tag, ddate, qtrs, len(vals), n, "conflict" if n > 1 else "identical"])
        return frame(cols, rows)
    intents = {
        "formal": "Find duplicate facts: groups of facts rows sharing adsh, tag, ddate, qtrs, uom, coreg and segments "
                  "(NULLs equal) with more than one row; row_count = rows in the group, distinct_values = number of "
                  "distinct values, status = 'conflict' when distinct_values > 1 else 'identical'. Return " + cl + ".",
        "conversational": "Are any facts reported more than once in the same filing (same adsh, tag, ddate, qtrs, uom, "
                          "coreg and segments)? Tell me how many rows each has, how many different values, and whether "
                          "it's 'identical' or a 'conflict': " + cl + ".",
        "abbreviated": "Dup facts on key (adsh, tag, ddate, qtrs, uom, coreg, segments), rows > 1; status = 'conflict' if "
                       ">1 distinct value else 'identical'. Cols: " + cl + ".",
        "business_terminology": "XBRL duplicate-fact control: fact keys (adsh, tag, ddate, qtrs, uom, coreg, segments) "
                                "submitted more than once, classified 'identical' (benign) or 'conflict' (unusable): "
                                + cl + ".",
        "ambiguous": "Show the duplicated facts and whether they conflict: " + cl + ".",
        "compound": "Group facts by adsh, tag, ddate, qtrs, uom, coreg, segments, keep groups with more than one row, "
                    "count rows and distinct values, then label 'conflict' or 'identical': " + cl + ".",
    }
    F.add("duplicate_fact_keys", task_type="duplicate_detection", category="validation", difficulty="intermediate",
          tables=["facts"], sql=sql, pandas=pandas, oracle=oracle_dup, intents=intents, cols=cols, fixtures=I.all3,
          rules=["SEC-DUP-01"], grain=["adsh", "tag", "ddate", "qtrs"], measures=["row_count", "distinct_values"],
          ctx_tokens=["'conflict'"], units="count", allow_degenerate=True,
          context=_ctx(["SEC-DUP-01"], duplicate_key="(adsh, tag, ddate, qtrs, uom, coreg, segments); status "
                       "'conflict' when values differ, else 'identical'"), params={})
    # ---- conflicts in annual consolidated USD facts, with company/fy
    cols = ["ticker", "fy", "tag", "ddate", "distinct_values"]
    cl = ", ".join(cols)
    sql = """
SELECT c.ticker, s.fy, f.tag, f.ddate, COUNT(DISTINCT f.value) AS distinct_values
FROM facts f
JOIN submissions s ON s.adsh = f.adsh
JOIN companies c ON c.cik = s.cik
WHERE s.form IN ('10-K', '10-K/A') AND s.fp = 'FY'
  AND f.uom = 'USD' AND f.coreg IS NULL AND f.segments IS NULL
GROUP BY f.adsh, c.ticker, s.fy, f.tag, f.ddate, f.qtrs
HAVING COUNT(DISTINCT f.value) > 1"""
    pandas = """
f = facts.merge(submissions, on='adsh')
f = f[f['form'].isin(['10-K', '10-K/A']) & (f['fp'] == 'FY') & (f['uom'] == 'USD')
      & f['coreg'].isna() & f['segments'].isna()]
g = f.groupby(['adsh', 'cik', 'fy', 'tag', 'ddate', 'qtrs'], as_index=False).agg(distinct_values=('value', 'nunique'))
g = g[g['distinct_values'] > 1].merge(companies, on='cik')
result = g[['ticker', 'fy', 'tag', 'ddate', 'distinct_values']]"""

    def oracle_conf(t, cols=cols):
        b = FactBook(t)
        rows = []
        for key in sorted(b.conflicts, key=str):
            adsh, tag, ddate, qtrs, uom, coreg, seg = key
            s = b.annual.get(adsh)
            if s is None or uom != "USD" or coreg is not None or seg is not None:
                continue
            rows.append([b.ticker(s["cik"]), s["fy"], tag, ddate, len(set(b.raw_groups[key]))])
        return frame(cols, rows)
    intents = {
        "formal": "List conflicting duplicate facts in annual filings (10-K or 10-K/A, fp 'FY') among consolidated USD "
                  "facts (coreg and segments empty, uom 'USD'): the same adsh, tag, ddate and qtrs reported with more "
                  "than one distinct value. Return " + cl + " (distinct_values = number of different values).",
        "conversational": "Which annual-report facts were filed twice with different numbers? Only look at "
                          "consolidated USD facts in 10-K/10-K/A filings and give me " + cl + ".",
        "abbreviated": "Conflicts: 10-K/10-K/A fp=FY, USD, no coreg/segments; same adsh+tag+ddate+qtrs with >1 distinct "
                       "value. Cols: " + cl + ".",
        "business_terminology": "Conflicting XBRL submissions in the consolidated USD annual dataset (same filing, "
                                "element, period end and duration with divergent amounts): " + cl + ".",
        "ambiguous": "Which reported figures conflict with themselves? Show " + cl + ".",
        "compound": "Join facts to annual filings (10-K/10-K/A, fp FY), keep consolidated USD facts, group by filing, "
                    "tag, ddate and qtrs, and keep groups with more than one distinct value: " + cl + ".",
    }
    rules = ["SEC-ANN-01", "SEC-CONS-01", "SEC-USD-01", "SEC-DUP-01"]
    F.add("conflicting_annual_facts", task_type="conflict_detection", category="validation",
          difficulty="intermediate", tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas,
          oracle=oracle_conf, intents=intents, cols=cols, fixtures=I.all3, rules=rules,
          grain=["ticker", "fy", "tag", "ddate"], measures=["distinct_values"], ctx_tokens=["USD"], units="count",
          allow_degenerate=True, context=_ctx(rules, scope="consolidated USD facts in 10-K/10-K/A annual filings"),
          params={})


# ===================================================================== T23-T24 coverage
def _t_coverage(F: SpecFactory, I: _Info) -> None:
    cols = ["metric", "fy", "companies_reporting"]
    cl = ", ".join(cols)
    for ms in (["revenue", "net_income", "gross_profit", "operating_income"], ["cfo", "capex", "cash", "total_liabilities"]):
        ml = ", ".join(ms)
        sql = f"""
{sql_current(ms)}
SELECT metric, fy, COUNT(*) AS companies_reporting
FROM mv
GROUP BY metric, fy"""
        pandas = f"""
{py_current(ms)}
result = mv.groupby(['metric', 'fy'], as_index=False).agg(companies_reporting=('cik', 'nunique'))"""

        def oracle(t, ms=ms, cols=cols):
            b = FactBook(t)
            g: dict[tuple, int] = {}
            for cik, fy in b.company_years():
                for m in ms:
                    if b.mval(cik, fy, m) is not None:
                        g[(m, fy)] = g.get((m, fy), 0) + 1
            return frame(cols, [[m, fy, n] for (m, fy), n in sorted(g.items())])
        defs = "; ".join(f"{m} = {prec(m)}" for m in ms)
        intents = {
            "formal": f"Build a coverage table: for each metric ({defs}) and fiscal year, the number of companies with a "
                      f"resolved value; omit combinations with none. {R['formal']} Return {cl}.",
            "conversational": f"How many companies report each of {ml} in each fiscal year? Only count values that "
                              f"survive the usual cleaning ({R['conversational']}). Show {cl}.",
            "abbreviated": f"Coverage {ml} x fy: # companies with a value ({defs}); {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"Data-availability matrix for {ml} by fiscal year {R['business_terminology']}: "
                                    f"{cl}.",
            "ambiguous": f"Show how well {ml} are covered across years: {cl}.",
            "compound": f"Resolve {ml} per company and fiscal year ({R['compound']}; {defs}), then count companies per "
                        f"metric and fiscal year: {cl}.",
        }
        rules = BASE_RULES + mrules(*ms) + ["SEC-COV-01"]
        F.add("coverage_by_fiscal_year", task_type="coverage_matrix", category="aggregation",
              difficulty="intermediate", tables=["facts", "submissions"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["metric", "fy"],
              measures=["companies_reporting"], must=list(ms), ctx_tokens=[], units="count", context=_ctx(rules),
              params={"metrics": ms})
    cols = ["ticker", "fiscal_years_filed", "years_reported", "coverage_ratio"]
    cl = ", ".join(cols)
    for m in ("gross_profit", "capex"):
        tag = METRICS[m][0][0]
        sql = f"""
{sql_current([m])},
filed AS (
  SELECT cik, COUNT(DISTINCT fy) AS n FROM submissions
  WHERE form IN ('10-K', '10-K/A') AND fp = 'FY'
  GROUP BY cik
),
rep AS (SELECT cik, COUNT(*) AS n FROM mv GROUP BY cik)
SELECT c.ticker, f.n AS fiscal_years_filed, COALESCE(r.n, 0) AS years_reported,
       COALESCE(r.n, 0) * 1.0 / f.n AS coverage_ratio
FROM filed f
JOIN companies c ON c.cik = f.cik
LEFT JOIN rep r ON r.cik = f.cik"""
        pandas = f"""
{py_current([m])}
s = submissions[submissions['form'].isin(['10-K', '10-K/A']) & (submissions['fp'] == 'FY')]
filed = s.groupby('cik', as_index=False).agg(fiscal_years_filed=('fy', 'nunique'))
rep = mv.groupby('cik', as_index=False).agg(years_reported=('fy', 'nunique'))
x = filed.merge(rep, on='cik', how='left').merge(companies, on='cik')
x['years_reported'] = x['years_reported'].fillna(0).astype('int64')
x['coverage_ratio'] = x['years_reported'] / x['fiscal_years_filed']
result = x[['ticker', 'fiscal_years_filed', 'years_reported', 'coverage_ratio']]"""

        def oracle_c(t, m=m, cols=cols):
            b = FactBook(t)
            yrs: dict[int, list[int]] = {}
            for cik, fy in b.company_years():
                acc = yrs.setdefault(cik, [0, 0])
                acc[0] += 1
                acc[1] += int(b.mval(cik, fy, m) is not None)
            return frame(cols, [[b.ticker(c), n, k, k / n] for c, (n, k) in sorted(yrs.items())])
        intents = {
            "formal": f"For every company with annual filings, report fiscal_years_filed (distinct fiscal years with a "
                      f"10-K/10-K/A, fp 'FY'), years_reported (fiscal years with a resolved {tag} value) and "
                      f"coverage_ratio = years_reported / fiscal_years_filed. {R['formal']} Return {cl}.",
            "conversational": f"How consistently does each company report {tag}? Count the fiscal years it filed and the "
                              f"years with a usable {tag} value ({R['conversational']}), and the share: {cl}.",
            "abbreviated": f"{tag} coverage by co.: FYs filed, FYs with value, ratio; {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"{LABEL[m].capitalize()} ({tag}) disclosure consistency per filer "
                                    f"{R['business_terminology']}: {cl}.",
            "ambiguous": f"How complete is {tag} reporting per company? Show {cl}.",
            "compound": f"Count distinct annual fiscal years per company, resolve {tag} per company-year "
                        f"({R['compound']}), count years with a value (0 if none) and divide: {cl}.",
        }
        rules = BASE_RULES + ["SEC-MET-01", "SEC-COV-01"]
        F.add("coverage_by_company", task_type="coverage_ratio", category="aggregation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle_c, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=["coverage_ratio"], must=[tag],
              ctx_tokens=[], units="count / ratio", context=_ctx(rules), params={"metric": m})


# ===================================================================== T25-T26 pivots
def _t_pivots(F: SpecFactory, I: _Info) -> None:
    years = (2022, 2023, 2024)
    cols = ["ticker"] + [f"fy{y}" for y in years]
    cl = ", ".join(cols)
    for m in ("revenue", "net_income", "total_assets"):
        cases = ",\n       ".join(f"MAX(CASE WHEN m.fy = {y} THEN m.value END) AS fy{y}" for y in years)
        sql = f"""
{sql_current([m])}
SELECT c.ticker,
       {cases}
FROM mv m
JOIN companies c ON c.cik = m.cik
WHERE m.metric = '{m}' AND m.fy BETWEEN {years[0]} AND {years[-1]}
GROUP BY c.cik, c.ticker"""
        pandas = f"""
{py_current([m])}
x = mv[(mv['metric'] == '{m}') & mv['fy'].between({years[0]}, {years[-1]})].merge(companies, on='cik')
p = x.pivot(index='ticker', columns='fy', values='value').reindex(columns={list(years)!r}).reset_index()
result = p"""

        def oracle(t, m=m, cols=cols):
            b = FactBook(t)
            w: dict[str, dict[int, float]] = {}
            for cik, fy in b.company_years():
                v = b.mval(cik, fy, m)
                if v is not None and fy in years:
                    w.setdefault(b.ticker(cik), {})[fy] = v
            return frame(cols, [[tk] + [ys.get(y) for y in years] for tk, ys in sorted(w.items())])
        intents = {
            "formal": f"Pivot {mdef(m)} into a company x fiscal-year table for FY2022-FY2024: one row per company with "
                      f"at least one value in those years and columns fy2022, fy2023, fy2024 (NULL where missing). "
                      f"{R['formal']} Return {cl}.",
            "conversational": f"Can you lay out {LABEL[m]} by company with one column per fiscal year 2022, 2023 and "
                              f"2024 (blank where there's no value)? {R['conversational'].capitalize()}. Columns: {cl}.",
            "abbreviated": f"Pivot {m} ({prec(m)}) ticker x FY2022..FY2024, NULL if missing; {R['abbreviated']}. "
                           f"Cols: {cl}.",
            "business_terminology": f"Three-year {LABEL[m]} spread (FY2022-FY2024) by filer {R['business_terminology']} "
                                    f"({prec(m)}): {cl}.",
            "ambiguous": f"Give me the {LABEL[m]} grid by company across the last three fiscal years: {cl}.",
            "compound": f"Resolve {LABEL[m]} ({prec(m)}) per company-year ({R['compound']}), keep FY2022-FY2024 and "
                        f"spread the years into columns: {cl}.",
        }
        rules = BASE_RULES + mrules(m)
        F.add("pivot_metric_by_fiscal_year", task_type="pivot_wide", category="reshaping", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=[f"fy{y}" for y in years],
              must=["2022", "2024"], ctx_tokens=["2022", "2024"],
              context=_ctx(rules, fiscal_years="FY2022, FY2023 and FY2024 (the last three fiscal years)"),
              params={"metric": m, "years": list(years)})
    wide = ["revenue", "net_income", "total_assets", "total_liabilities", "cfo"]
    cols = ["ticker"] + wide
    cl = ", ".join(cols)
    for fy in (2023, 2024):
        cases = ",\n       ".join(f"MAX(CASE WHEN m.metric = '{w}' THEN m.value END) AS {w}" for w in wide)
        sql = f"""
{sql_current(wide)},
{sql_filers(fy)}
SELECT c.ticker,
       {cases}
FROM filers p
JOIN companies c ON c.cik = p.cik
LEFT JOIN mv m ON m.cik = p.cik AND m.fy = {fy}
GROUP BY c.cik, c.ticker"""
        pandas = f"""
{py_current(wide)}
{py_filers(fy)}
w = mv[mv['fy'] == {fy}].pivot(index='cik', columns='metric', values='value').reindex(columns={wide!r}).reset_index()
x = filers.merge(w, on='cik', how='left').merge(companies, on='cik')
result = x[{cols!r}]"""

        def oracle_w(t, fy=fy, cols=cols):
            b = FactBook(t)
            return frame(cols, [[b.ticker(cik)] + [b.mval(cik, fy, m) for m in wide] for cik in b.filers(fy)])
        intents = {
            "formal": f"Produce a FY{fy} summary with one row per company that filed an annual report for FY{fy} and "
                      f"one column per metric: revenue ({prec('revenue')}), net_income (NetIncomeLoss), total_assets "
                      f"(Assets), total_liabilities (Liabilities), cfo (NetCashProvidedByUsedInOperatingActivities); "
                      f"NULL where missing (never derived). {R['formal']} Return {cl}.",
            "conversational": f"Give me a one-line-per-company FY{fy} snapshot of revenue, net income, assets, "
                              f"liabilities and operating cash flow, blank where not reported; {R['conversational']}. "
                              f"Columns: {cl}.",
            "abbreviated": f"FY{fy} wide table, all FY filers: rev ({prec('revenue')}), NetIncomeLoss, Assets, Liabilities, "
                           f"NetCashProvidedByUsedInOperatingActivities; NULL if missing; {R['abbreviated']}. Cols: {cl}.",
            "business_terminology": f"FY{fy} key-figures panel for the filing cohort {R['business_terminology']}: "
                                    f"top line, bottom line, balance-sheet totals and CFO: {cl}.",
            "ambiguous": f"Show the key figures per company for the year under review: {cl}.",
            "compound": f"List the FY{fy} annual filers, resolve the five metrics ({R['compound']}) and left-join them "
                        f"as columns: {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01", "SEC-MET-01"]
        F.add("key_figures_wide", task_type="pivot_metrics", category="reshaping", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle_w, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["ticker"], measures=wide, must=[str(fy)],
              ctx_tokens=[str(fy)], revenue_basis="tag precedence SEC-REV-01", context=_ctx(rules, **_fyctx(fy)),
              params={"fy": fy})


# ===================================================================== T27, T34 filing <-> fact joins
def _t_filing_joins(F: SpecFactory, I: _Info) -> None:
    stname = {"IS": "income statement", "BS": "balance sheet", "CF": "cash flow statement"}
    cols = ["adsh", "form", "filed", "tag", "qtrs", "value"]
    cl = ", ".join(cols)
    picks = [t for t in ("AAPL", "JNJ", "CAT", "KO", "NVDA") if t in I.tickers] or I.tickers
    for (st, fy), tk in zip([("BS", 2023), ("IS", 2024), ("CF", 2022)], picks):
        sql = f"""
SELECT s.adsh, s.form, s.filed, f.tag, f.qtrs, f.value
FROM facts f
JOIN submissions s ON s.adsh = f.adsh
JOIN companies c ON c.cik = s.cik
JOIN tags t ON t.tag = f.tag
WHERE c.ticker = '{tk}' AND s.fy = {fy} AND s.form IN ('10-K', '10-K/A') AND s.fp = 'FY'
  AND t.statement = '{st}' AND f.ddate = s.period
  AND f.uom = 'USD' AND f.coreg IS NULL AND f.segments IS NULL"""
        pandas = f"""
x = facts.merge(submissions, on='adsh').merge(companies, on='cik').merge(tags[['tag', 'statement']], on='tag')
x = x[(x['ticker'] == '{tk}') & (x['fy'] == {fy}) & x['form'].isin(['10-K', '10-K/A']) & (x['fp'] == 'FY')
      & (x['statement'] == '{st}') & (x['ddate'] == x['period'])
      & (x['uom'] == 'USD') & x['coreg'].isna() & x['segments'].isna()]
result = x[['adsh', 'form', 'filed', 'tag', 'qtrs', 'value']]"""

        def oracle(t, tk=tk, fy=fy, st=st, cols=cols):
            b = FactBook(t)
            rows = []
            for f in t["facts"]:
                s = b.subs[f["adsh"]]
                if (b.ticker(s["cik"]) == tk and s["fy"] == fy and f["adsh"] in b.annual and f["ddate"] == s["period"]
                        and b.tags[f["tag"]]["statement"] == st and f["uom"] == "USD" and f["coreg"] is None
                        and f["segments"] is None):
                    rows.append([s["adsh"], s["form"], s["filed"], f["tag"], f["qtrs"], f["value"]])
            return frame(cols, rows)
        s = stname[st]
        intents = {
            "formal": f"List every consolidated USD fact (coreg and segments empty, uom 'USD') on the {s} (tags.statement "
                      f"= '{st}') for the current period (ddate = period) in {tk}'s annual filings (10-K or 10-K/A, fp "
                      f"'FY') for FY{fy}, one row per fact row, with filing metadata. Return {cl}.",
            "conversational": f"Which {s} ('{st}') numbers did {tk} file for FY{fy}? Show each current-period consolidated USD "
                              f"fact from its annual report along with the filing it came from: {cl}.",
            "abbreviated": f"{tk} FY{fy} 10-K/10-K/A, statement '{st}', ddate=period, USD, no coreg/segments; facts + "
                           f"filing. Cols: {cl}.",
            "business_terminology": f"Extract {tk}'s FY{fy} {s} ('{st}') line items as filed (consolidated, USD, current period) "
                                    f"with the accession metadata: {cl}.",
            "ambiguous": f"Pull {tk}'s {s} ('{st}') facts from its annual report for the year under review: {cl}.",
            "compound": f"Join facts to submissions, companies and tags, keep {tk}, FY{fy} annual filings, statement "
                        f"'{st}', current-period consolidated USD rows, and output {cl}.",
        }
        F.add("filing_fact_listing", task_type="filing_fact_join", category="joining", difficulty="basic",
              tables=["facts", "submissions", "companies", "tags"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=I.real, rules=["SEC-ANN-01", "SEC-CONS-01", "SEC-USD-01"],
              grain=["adsh", "tag"], measures=["value"], must=[tk, str(fy), f"'{st}'"], ctx_tokens=[str(fy)],
              context=_ctx(["SEC-ANN-01", "SEC-CONS-01", "SEC-USD-01"], **_fyctx(fy)),
              params={"ticker": tk, "fy": fy, "statement": st})
    cols = ["ticker", "adsh", "form", "period", "filed"]
    cl = ", ".join(cols)
    for fy in (2023, 2024):
        sql = f"""
SELECT c.ticker, s.adsh, s.form, s.period, s.filed
FROM submissions s
JOIN companies c ON c.cik = s.cik
WHERE s.form IN ('10-K', '10-K/A') AND s.fp = 'FY' AND s.fy = {fy}"""
        pandas = f"""
x = submissions[submissions['form'].isin(['10-K', '10-K/A']) & (submissions['fp'] == 'FY') & (submissions['fy'] == {fy})]
x = x.merge(companies, on='cik')
result = x[['ticker', 'adsh', 'form', 'period', 'filed']]"""

        def oracle_l(t, fy=fy, cols=cols):
            b = FactBook(t)
            return frame(cols, [[b.ticker(s["cik"]), s["adsh"], s["form"], s["period"], s["filed"]]
                                for s in b.annual.values() if s["fy"] == fy])
        intents = {
            "formal": f"List all annual filings (form 10-K or 10-K/A with fp 'FY') whose declared fiscal year is FY{fy}, "
                      f"including amendments, with the company ticker. Return {cl}.",
            "conversational": f"Which annual reports (including any 10-K/A amendments) were filed for fiscal year {fy}? "
                              f"Show {cl}.",
            "abbreviated": f"FY{fy} annual filings (10-K, 10-K/A; fp=FY) incl. amendments. Cols: {cl}.",
            "business_terminology": f"FY{fy} annual-report filing register (original 10-Ks and 10-K/A amendments; "
                                    f"quarterly 10-Qs excluded): {cl}.",
            "ambiguous": f"List the annual filings for the year under review: {cl}.",
            "compound": f"Filter submissions to form 10-K or 10-K/A with fp 'FY' and fy {fy}, join companies for the "
                        f"ticker, and output {cl}.",
        }
        F.add("annual_filing_register", task_type="filing_lookup", category="joining", difficulty="basic",
              tables=["submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle_l, intents=intents, cols=cols,
              fixtures=I.all3, rules=["SEC-ANN-01", "SEC-FY-01"], grain=["adsh"], measures=[], must=[str(fy)],
              ctx_tokens=[str(fy)], units=None, context=_ctx(["SEC-ANN-01", "SEC-FY-01"], **_fyctx(fy)),
              params={"fy": fy})


# ===================================================================== T28-T31 company / filing metadata
def _t_metadata(F: SpecFactory, I: _Info) -> None:
    cols = ["sector", "company_count"]
    cl = ", ".join(cols)
    sql = "SELECT sector, COUNT(*) AS company_count FROM companies GROUP BY sector"
    pandas = "result = companies.groupby('sector', as_index=False).agg(company_count=('cik', 'count'))"

    def o_sector(t, cols=cols):
        g: dict[str, int] = {}
        for c in t["companies"]:
            g[c["sector"]] = g.get(c["sector"], 0) + 1
        return frame(cols, sorted(g.items()))
    intents = {
        "formal": f"Count the companies in each sector of the companies table. Return {cl}.",
        "conversational": f"How many companies do we have per sector? Show {cl}.",
        "abbreviated": f"# companies by sector. Cols: {cl}.",
        "business_terminology": f"Coverage universe by sector (number of filers): {cl}.",
        "ambiguous": f"What does the sector mix look like? Show {cl}.",
        "compound": f"Group the companies table by sector and count rows: {cl}.",
    }
    F.add("companies_by_sector", task_type="dimension_count", category="aggregation", difficulty="basic",
          tables=["companies"], sql=sql, pandas=pandas, oracle=o_sector, intents=intents, cols=cols, fixtures=I.real,
          rules=[], grain=["sector"], measures=["company_count"], ctx_tokens=["sector"], units="count",
          context={"note": "one row per sector in the companies table"}, params={})
    cols = ["ticker", "name", "fye"]
    cl = ", ".join(cols)
    sql = "SELECT ticker, name, fye FROM companies WHERE fye <> '1231'"
    pandas = "result = companies[companies['fye'] != '1231'][['ticker', 'name', 'fye']]"

    def o_fye(t, cols=cols):
        return frame(cols, [[c["ticker"], c["name"], c["fye"]] for c in t["companies"] if c["fye"] != "1231"])
    intents = {
        "formal": f"List the companies whose fiscal year does not end on 31 December (fye <> '1231'). Return {cl}.",
        "conversational": f"Which companies have a fiscal year that doesn't end in December (fye other than '1231')? "
                          f"Show {cl}.",
        "abbreviated": f"Companies with fye <> '1231'. Cols: {cl}.",
        "business_terminology": f"Non-calendar fiscal year-end filers (fye <> '1231'): {cl}.",
        "ambiguous": f"Which companies have an off-calendar year end? Show {cl}.",
        "compound": f"Filter companies to fye different from '1231' and output {cl}.",
    }
    F.add("non_calendar_year_end", task_type="dimension_filter", category="filtering", difficulty="basic",
          tables=["companies"], sql=sql, pandas=pandas, oracle=o_fye, intents=intents, cols=cols, fixtures=I.real,
          rules=["SEC-FY-01"], grain=["ticker"], measures=[], must=["'1231'"], ctx_tokens=["'1231'"], units=None,
          context=_ctx(["SEC-FY-01"], calendar_year_end="fye '1231' (31 December)"), params={})
    # ---- fiscal-year convention
    conv_sql = ("CASE WHEN s.fy = CAST(strftime('%Y', s.period) AS INTEGER) THEN 'period_year'\n"
                "            WHEN s.fy = CAST(strftime('%Y', s.period) AS INTEGER) - 1 THEN 'prior_year'\n"
                "            ELSE 'other' END")
    conv_py = ("x['fy_convention'] = np.select([x['fy'] == x['period'].dt.year, x['fy'] == x['period'].dt.year - 1],\n"
               "                               ['period_year', 'prior_year'], default='other')")

    def conv(fy: int, period: str) -> str:
        py = int(period[:4])
        return "period_year" if fy == py else "prior_year" if fy == py - 1 else "other"
    cols = ["ticker", "fy", "period", "fy_convention"]
    cl = ", ".join(cols)
    sql = f"""
SELECT c.ticker, s.fy, s.period,
       {conv_sql} AS fy_convention
FROM submissions s
JOIN companies c ON c.cik = s.cik
WHERE s.form IN ('10-K', '10-K/A') AND s.fp = 'FY' AND c.fye <> '1231'"""
    pandas = f"""
import numpy as np
x = submissions[submissions['form'].isin(['10-K', '10-K/A']) & (submissions['fp'] == 'FY')]
x = x.drop(columns=['fye']).merge(companies[['cik', 'ticker', 'fye']], on='cik')
x = x[x['fye'] != '1231'].copy()
{conv_py}
result = x[['ticker', 'fy', 'period', 'fy_convention']]"""

    def o_conv(t, cols=cols):
        b = FactBook(t)
        return frame(cols, [[b.ticker(s["cik"]), s["fy"], s["period"], conv(s["fy"], s["period"])]
                            for s in b.annual.values() if b.companies[s["cik"]]["fye"] != "1231"])
    rule_txt = ("fy_convention = 'period_year' when fy equals the calendar year of period, 'prior_year' when fy is one "
                "less, otherwise 'other'")
    intents = {
        "formal": f"For annual filings (10-K or 10-K/A, fp 'FY') of companies whose fiscal year does not end on 31 "
                  f"December (fye <> '1231'), classify the fiscal-year labelling: {rule_txt}. Return {cl}.",
        "conversational": f"For the companies with non-December year ends (fye other than '1231'), how do their declared fiscal years line up "
                          f"with the period end date of each annual report? Label each 'period_year', 'prior_year' or "
                          f"'other': {cl}.",
        "abbreviated": f"Non-Dec FYE (fye <> '1231') annual filings: fy vs year(period) -> 'period_year' / 'prior_year' / "
                       f"'other'. Cols: {cl}.",
        "business_terminology": f"Fiscal-year label reconciliation for off-calendar filers (fye <> '1231'): declared "
                                f"fiscal year versus period-end calendar year ('period_year', 'prior_year', 'other'): {cl}.",
        "ambiguous": f"How do the off-calendar filers label their fiscal years ('period_year', 'prior_year' or 'other')? "
                     f"Show {cl}.",
        "compound": f"Take 10-K/10-K/A annual filings, keep companies with fye <> '1231', compare fy with the year of "
                    f"period and label 'period_year', 'prior_year' or 'other': {cl}.",
    }
    F.add("fiscal_year_convention", task_type="fiscal_calendar_alignment", category="validation",
          difficulty="intermediate", tables=["submissions", "companies"], sql=sql, pandas=pandas, oracle=o_conv,
          intents=intents, cols=cols, fixtures=I.all3, rules=["SEC-ANN-01", "SEC-FY-01"], grain=["ticker", "fy"],
          measures=[], must=["'1231'", "'prior_year'"], ctx_tokens=["'1231'"], units=None,
          context=_ctx(["SEC-ANN-01", "SEC-FY-01"], off_calendar="fye <> '1231'", fy_convention=rule_txt), params={})
    cols = ["fy_convention", "filing_count"]
    cl = ", ".join(cols)
    sql = f"""
SELECT {conv_sql} AS fy_convention, COUNT(*) AS filing_count
FROM submissions s
WHERE s.form IN ('10-K', '10-K/A') AND s.fp = 'FY'
GROUP BY 1"""
    pandas = f"""
import numpy as np
x = submissions[submissions['form'].isin(['10-K', '10-K/A']) & (submissions['fp'] == 'FY')].copy()
{conv_py}
result = x.groupby('fy_convention', as_index=False).agg(filing_count=('adsh', 'count'))"""

    def o_convc(t, cols=cols):
        b = FactBook(t)
        g: dict[str, int] = {}
        for s in b.annual.values():
            k = conv(s["fy"], s["period"])
            g[k] = g.get(k, 0) + 1
        return frame(cols, sorted(g.items()))
    intents = {
        "formal": f"Count annual filings (10-K or 10-K/A, fp 'FY') by fiscal-year labelling convention: {rule_txt}. "
                  f"Return {cl}.",
        "conversational": f"How many annual reports label the fiscal year by the period-end year versus the year before "
                          f"('period_year', 'prior_year', 'other')? Show {cl}.",
        "abbreviated": f"Annual filings by fy vs year(period): 'period_year' / 'prior_year' / 'other'. Cols: {cl}.",
        "business_terminology": f"Fiscal-year labelling profile of the annual filing population ('period_year', "
                                f"'prior_year', 'other'): {cl}.",
        "ambiguous": f"Break the annual filings down by fiscal-year convention ('period_year', 'prior_year', 'other'): "
                     f"{cl}.",
        "compound": f"Keep 10-K/10-K/A annual filings, compare fy with the calendar year of period, label each "
                    f"'period_year', 'prior_year' or 'other' and count per label: {cl}.",
    }
    F.add("fiscal_year_convention_counts", task_type="fiscal_calendar_profile", category="aggregation",
          difficulty="intermediate", tables=["submissions"], sql=sql, pandas=pandas, oracle=o_convc, intents=intents,
          cols=cols, fixtures=I.all3, rules=["SEC-ANN-01", "SEC-FY-01"], grain=["fy_convention"],
          measures=["filing_count"], must=["'prior_year'"], ctx_tokens=[], units="count",
          context=_ctx(["SEC-ANN-01", "SEC-FY-01"], fy_convention=rule_txt), params={})
    # ---- filing lag
    cols = ["ticker", "period", "filed", "days_to_file"]
    cl = ", ".join(cols)
    fy = 2023
    sql = f"""
SELECT c.ticker, s.period, s.filed, CAST(julianday(s.filed) - julianday(s.period) AS INTEGER) AS days_to_file
FROM submissions s
JOIN companies c ON c.cik = s.cik
WHERE s.form = '10-K' AND s.fp = 'FY' AND s.fy = {fy}"""
    pandas = f"""
x = submissions[(submissions['form'] == '10-K') & (submissions['fp'] == 'FY') & (submissions['fy'] == {fy})]
x = x.merge(companies, on='cik')
x['days_to_file'] = (x['filed'] - x['period']).dt.days
result = x[['ticker', 'period', 'filed', 'days_to_file']]"""

    def days(a: str, b: str) -> int:
        import datetime as dt
        return (dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days

    def o_lag(t, fy=fy, cols=cols):
        b = FactBook(t)
        return frame(cols, [[b.ticker(s["cik"]), s["period"], s["filed"], days(s["filed"], s["period"])]
                            for s in b.subs.values() if s["form"] == "10-K" and s["fp"] == "FY" and s["fy"] == fy])
    intents = {
        "formal": f"For each original annual report (form '10-K', fp 'FY'; amendments excluded) for FY{fy}, compute "
                  f"days_to_file = filed - period in calendar days. Return {cl}.",
        "conversational": f"How long after year end did each company file its original FY{fy} '10-K' (not counting "
                          f"amendments)? Give the number of days between period and filed: {cl}.",
        "abbreviated": f"FY{fy} original '10-K' (fp=FY): days = filed - period. Cols: {cl}.",
        "business_terminology": f"Reporting lag for the FY{fy} original '10-K' filings (period end to EDGAR filing "
                                f"date, calendar days; 10-K/A excluded): {cl}.",
        "ambiguous": f"How quickly did companies file their original annual report ('10-K') for the year under review? "
                     f"Show {cl}.",
        "compound": f"Select submissions with form '10-K', fp 'FY' and fy {fy}, join companies, subtract period from "
                    f"filed in days: {cl}.",
    }
    F.add("filing_lag", task_type="date_difference", category="calculation", difficulty="basic",
          tables=["submissions", "companies"], sql=sql, pandas=pandas, oracle=o_lag, intents=intents, cols=cols,
          fixtures=I.all3, rules=["SEC-ANN-01", "SEC-FY-01"], grain=["ticker"], measures=["days_to_file"],
          must=[str(fy), "'10-K'"], ctx_tokens=[str(fy)], units="days",
          context=_ctx(["SEC-ANN-01", "SEC-FY-01"], **_fyctx(fy)), params={"fy": fy})
    cols = ["sector", "filing_count", "avg_days_to_file"]
    cl = ", ".join(cols)
    fy = 2024
    sql = f"""
SELECT c.sector, COUNT(*) AS filing_count, AVG(julianday(s.filed) - julianday(s.period)) AS avg_days_to_file
FROM submissions s
JOIN companies c ON c.cik = s.cik
WHERE s.form = '10-K' AND s.fp = 'FY' AND s.fy = {fy}
GROUP BY c.sector"""
    pandas = f"""
x = submissions[(submissions['form'] == '10-K') & (submissions['fp'] == 'FY') & (submissions['fy'] == {fy})]
x = x.merge(companies, on='cik')
x['days'] = (x['filed'] - x['period']).dt.days
result = x.groupby('sector', as_index=False).agg(filing_count=('adsh', 'count'), avg_days_to_file=('days', 'mean'))"""

    def o_lag_s(t, fy=fy, cols=cols):
        b = FactBook(t)
        g: dict[str, list[int]] = {}
        for s in b.subs.values():
            if s["form"] == "10-K" and s["fp"] == "FY" and s["fy"] == fy:
                g.setdefault(b.sector(s["cik"]), []).append(days(s["filed"], s["period"]))
        return frame(cols, [[k, len(v), sum(v) / len(v)] for k, v in sorted(g.items())])
    intents = {
        "formal": f"For original annual reports (form '10-K', fp 'FY') for FY{fy}, report per sector the number of "
                  f"filings and the average days between period and filed. Return {cl}.",
        "conversational": f"On average, how many days after year end did each sector file its original FY{fy} '10-K'? "
                          f"Show {cl}.",
        "abbreviated": f"FY{fy} '10-K' (fp=FY) by sector: count, avg(filed - period) days. Cols: {cl}.",
        "business_terminology": f"Average reporting lag by sector for FY{fy} original '10-K' filings: {cl}.",
        "ambiguous": f"What is the average filing lag by sector for the original '10-K' reports of the year under "
                     f"review? Show {cl}.",
        "compound": f"Select FY{fy} original '10-K' filings with fp 'FY', compute filed - period in days, group by "
                    f"sector, count and average: {cl}.",
    }
    F.add("filing_lag_by_sector", task_type="date_difference_aggregation", category="aggregation",
          difficulty="intermediate", tables=["submissions", "companies"], sql=sql, pandas=pandas, oracle=o_lag_s,
          intents=intents, cols=cols, fixtures=I.all3, rules=["SEC-ANN-01", "SEC-FY-01"], grain=["sector"],
          measures=["avg_days_to_file"], must=[str(fy), "'10-K'"], ctx_tokens=[str(fy)], units="days",
          context=_ctx(["SEC-ANN-01", "SEC-FY-01"], **_fyctx(fy)), params={"fy": fy})
    # ---- current vs comparative fact rows
    cols = ["fy", "current_facts", "comparative_facts"]
    cl = ", ".join(cols)
    sql = """
SELECT s.fy,
       SUM(CASE WHEN f.ddate = s.period THEN 1 ELSE 0 END) AS current_facts,
       SUM(CASE WHEN f.ddate < s.period THEN 1 ELSE 0 END) AS comparative_facts
FROM facts f
JOIN submissions s ON s.adsh = f.adsh
WHERE s.form IN ('10-K', '10-K/A') AND s.fp = 'FY'
GROUP BY s.fy"""
    pandas = """
x = facts.merge(submissions, on='adsh')
x = x[x['form'].isin(['10-K', '10-K/A']) & (x['fp'] == 'FY')].copy()
x['cur'] = (x['ddate'] == x['period']).astype(int)
x['cmp'] = (x['ddate'] < x['period']).astype(int)
result = x.groupby('fy', as_index=False).agg(current_facts=('cur', 'sum'), comparative_facts=('cmp', 'sum'))"""

    def o_roles(t, cols=cols):
        b = FactBook(t)
        g: dict[int, list[int]] = {}
        for f in t["facts"]:
            s = b.annual.get(f["adsh"])
            if s is None:
                continue
            acc = g.setdefault(s["fy"], [0, 0])
            acc[0] += int(f["ddate"] == s["period"])
            acc[1] += int(f["ddate"] < s["period"])
        return frame(cols, [[k, *v] for k, v in sorted(g.items())])
    intents = {
        "formal": f"For annual filings (10-K or 10-K/A, fp 'FY'), count fact rows per declared fiscal year: "
                  f"current_facts with ddate equal to the filing period and comparative_facts with ddate before it. "
                  f"Return {cl}.",
        "conversational": f"In each fiscal year's annual reports, how many fact rows are about the current period and "
                          f"how many are prior-period comparatives (ddate before the period)? Show {cl}.",
        "abbreviated": f"Annual filings: fact rows by fy, ddate=period vs ddate<period. Cols: {cl}.",
        "business_terminology": f"Current-period versus comparative disclosure volume in the annual filings, by fiscal "
                                f"year: {cl}.",
        "ambiguous": f"How many current versus comparative facts are there per fiscal year in the annual reports? "
                     f"Show {cl}.",
        "compound": f"Join facts to 10-K/10-K/A fp 'FY' submissions, flag ddate = period and ddate < period, then sum "
                    f"the flags per fy: {cl}.",
    }
    F.add("current_vs_comparative_counts", task_type="fact_period_roles", category="aggregation",
          difficulty="basic", tables=["facts", "submissions"], sql=sql, pandas=pandas, oracle=o_roles,
          intents=intents, cols=cols, fixtures=I.real, rules=["SEC-ANN-01"], grain=["fy"],
          measures=["current_facts", "comparative_facts"], ctx_tokens=["ddate"], units="count",
          context=_ctx(["SEC-ANN-01"], comparative="ddate earlier than the filing period"), params={})


# ===================================================================== T32-T33 rankings
def _t_rankings(F: SpecFactory, I: _Info) -> None:
    params = [("revenue", 2024, 5), ("net_income", 2023, 3), ("total_assets", 2022, 5), ("fcf_proxy", 2024, 5),
              ("net_margin", 2023, 5), ("cash", 2024, 4)]
    for m, fy, n in params:
        cols = ["rank", "ticker", m]
        cl = ", ".join(cols)
        if m == "fcf_proxy":
            base, vsql = ["cfo", "capex"], (
                f"v AS (\n  SELECT o.cik, o.value - x.value AS value\n  FROM mv o\n"
                f"  JOIN mv x ON x.cik = o.cik AND x.fy = o.fy AND x.metric = 'capex'\n"
                f"  WHERE o.metric = 'cfo' AND o.fy = {fy}\n)")
            vpy = (f"cur = mv[mv['fy'] == {fy}]\n"
                   "o = cur[cur['metric'] == 'cfo'][['cik', 'value']]\n"
                   "k = cur[cur['metric'] == 'capex'][['cik', 'value']]\n"
                   "v = o.merge(k, on='cik', suffixes=('_cfo', '_capex'))\n"
                   "v['value'] = v['value_cfo'] - v['value_capex']")
        elif m == "net_margin":
            base, vsql = ["revenue", "net_income"], (
                f"v AS (\n  SELECT r.cik, n.value * 1.0 / r.value AS value\n  FROM mv r\n"
                f"  JOIN mv n ON n.cik = r.cik AND n.fy = r.fy AND n.metric = 'net_income'\n"
                f"  WHERE r.metric = 'revenue' AND r.fy = {fy} AND r.value <> 0\n)")
            vpy = (f"cur = mv[mv['fy'] == {fy}]\n"
                   "r = cur[(cur['metric'] == 'revenue') & (cur['value'] != 0)][['cik', 'value']]\n"
                   "k = cur[cur['metric'] == 'net_income'][['cik', 'value']]\n"
                   "v = r.merge(k, on='cik', suffixes=('_rev', '_ni'))\n"
                   "v['value'] = v['value_ni'] / v['value_rev']")
        else:
            base, vsql = [m], f"v AS (\n  SELECT cik, value FROM mv WHERE metric = '{m}' AND fy = {fy}\n)"
            vpy = f"v = mv[(mv['metric'] == '{m}') & (mv['fy'] == {fy})][['cik', 'value']]"
        sql = f"""
{sql_current(base)},
{vsql}
SELECT ROW_NUMBER() OVER (ORDER BY v.value DESC, c.ticker ASC) AS rank, c.ticker, v.value AS {m}
FROM v
JOIN companies c ON c.cik = v.cik
ORDER BY rank
LIMIT {n}"""
        pandas = f"""
{py_current(base)}
{vpy}
x = v[['cik', 'value']].merge(companies, on='cik')
x = x.sort_values(['value', 'ticker'], ascending=[False, True]).head({n}).reset_index(drop=True)
x['rank'] = range(1, len(x) + 1)
result = x[['rank', 'ticker', 'value']]"""

        def oracle(t, m=m, fy=fy, n=n, cols=cols):
            b = FactBook(t)
            vals = []
            for cik in b.filers(fy):
                if m == "fcf_proxy":
                    o, k = b.mval(cik, fy, "cfo"), b.mval(cik, fy, "capex")
                    v = None if o is None or k is None else o - k
                elif m == "net_margin":
                    r, ni = b.mval(cik, fy, "revenue"), b.mval(cik, fy, "net_income")
                    v = None if r in (None, 0) or ni is None else ni / r
                else:
                    v = b.mval(cik, fy, m)
                if v is not None:
                    vals.append((-v, b.ticker(cik), v))
            vals.sort()
            return frame(["rank", "ticker", m], [[i + 1, tk, v] for i, (_, tk, v) in enumerate(vals[:n])])
        if m in ("fcf_proxy", "net_margin"):
            d = _FCF_NOTE if m == "fcf_proxy" else f"net_margin = NetIncomeLoss / revenue ({prec('revenue')}), revenue <> 0"
        else:
            d = mdef(m)
        rules = BASE_RULES + (["SEC-MET-01", "SEC-FCF-01"] if m == "fcf_proxy" else
                              ["SEC-REV-01", "SEC-MET-01", "SEC-NM-01"] if m == "net_margin" else mrules(m)) + ["SEC-RANK-01"]
        intents = {
            "formal": f"Rank companies by FY{fy} {d}, highest first, ties broken by ticker ascending, excluding companies "
                      f"without a value, and return the top {n} rows ordered by rank (1 = highest). {R['formal']} "
                      f"Return {cl}.",
            "conversational": f"Who were the top {n} companies by {LABEL[m]} in FY{fy}? Highest first, alphabetical by "
                              f"ticker on ties; {R['conversational']}. Show {cl} in rank order.",
            "abbreviated": f"Top {n} by FY{fy} {m} desc (tie: ticker asc); {R['abbreviated']}. Cols: {cl}, ordered.",
            "business_terminology": f"FY{fy} league table: top {n} filers by {LABEL[m]} {R['business_terminology']}, "
                                    f"deterministic tie-break on ticker: {cl}.",
            "ambiguous": f"Give me the top {n} by {LABEL[m]} for the year under review: {cl}.",
            "compound": f"Resolve FY{fy} values ({R['compound']}), compute {m}, sort descending with ticker as the "
                        f"tie-breaker, number the rows from 1 and keep the first {n}: {cl}.",
        }
        F.add("top_n_ranking", task_type="top_n_with_tiebreak", category="filtering", difficulty="intermediate",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=I.all3, rules=rules, grain=["rank"], measures=[m], must=[str(fy), str(n)],
              ctx_tokens=[str(fy)], order_matters=True, units="ratio" if m == "net_margin" else "USD",
              context=_ctx(rules, **_fyctx(fy), **({"FCF": _FCF_NOTE + " (proxy)"} if m == "fcf_proxy" else {})),
              params={"metric": m, "fy": fy, "n": n})
    cols = ["sector", "ticker", "revenue", "sector_rank"]
    cl = ", ".join(cols)
    for fy in (2024, 2022):
        sql = f"""
{sql_current(['revenue'])}
SELECT c.sector, c.ticker, m.value AS revenue,
       RANK() OVER (PARTITION BY c.sector ORDER BY m.value DESC) AS sector_rank
FROM mv m
JOIN companies c ON c.cik = m.cik
WHERE m.metric = 'revenue' AND m.fy = {fy}"""
        pandas = f"""
{py_current(['revenue'])}
x = mv[(mv['metric'] == 'revenue') & (mv['fy'] == {fy})].merge(companies, on='cik')
x['sector_rank'] = x.groupby('sector')['value'].rank(method='min', ascending=False).astype('int64')
result = x[['sector', 'ticker', 'value', 'sector_rank']]"""

        def oracle_sr(t, fy=fy, cols=cols):
            b = FactBook(t)
            vals = [(b.sector(cik), b.ticker(cik), v) for cik in b.filers(fy)
                    if (v := b.mval(cik, fy, "revenue")) is not None]
            return frame(cols, [[s, tk, v, 1 + sum(1 for s2, _, v2 in vals if s2 == s and v2 > v)]
                                for s, tk, v in vals])
        intents = {
            "formal": f"Rank companies within their sector by FY{fy} {mdef('revenue')}, highest first, using standard "
                      f"competition ranking (ties share a rank and leave a gap). {R['formal']} Return {cl}.",
            "conversational": f"Within each sector, where does each company rank on FY{fy} revenue (biggest = 1, equal "
                              f"revenues share a rank)? Revenue is the first of {prec('revenue')}; {R['conversational']}. "
                              f"Show {cl}.",
            "abbreviated": f"FY{fy} rev ({prec('revenue')}) rank within sector, desc, RANK() ties; {R['abbreviated']}. "
                           f"Cols: {cl}.",
            "business_terminology": f"Intra-sector revenue league positions for FY{fy} {R['business_terminology']} "
                                    f"(competition ranking, revenue hierarchy {prec('revenue')}): {cl}.",
            "ambiguous": f"How does each company rank on revenue within its sector for the year under review? Show {cl}.",
            "compound": f"Resolve FY{fy} revenue ({prec('revenue')}; {R['compound']}), attach sectors, and rank "
                        f"descending within each sector with ties sharing the lower rank number: {cl}.",
        }
        rules = BASE_RULES + ["SEC-REV-01"]
        F.add("sector_revenue_rank", task_type="window_rank", category="calculation", difficulty="advanced",
              tables=["facts", "submissions", "companies"], sql=sql, pandas=pandas, oracle=oracle_sr,
              intents=intents, cols=cols, fixtures=I.all3, rules=rules, grain=["sector", "ticker"],
              measures=["sector_rank"], must=[str(fy)], ctx_tokens=[str(fy)], revenue_basis="tag precedence SEC-REV-01",
              context=_ctx(rules, **_fyctx(fy)), params={"fy": fy})


# ================================================================================= specs
TEMPLATES = (_t_metric_by_company, _t_sector_total, _t_net_margin, _t_gross_margin, _t_operating_margin,
             _t_margin_screen, _t_returns, _t_fcf, _t_yoy, _t_growth_series, _t_cagr, _t_restatements, _t_identity,
             _t_quality, _t_coverage, _t_pivots, _t_filing_joins, _t_metadata, _t_rankings)


def build_specs(fixtures: dict[str, Fixture], rng: random.Random) -> list:
    F = SpecFactory(DB_ID, DOMAIN, CODE, rng, fixtures, SOURCE, n_variants=4)
    info = _Info(fixtures)
    for t in TEMPLATES:
        t(F, info)
    return F.specs
