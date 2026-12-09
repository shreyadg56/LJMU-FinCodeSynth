"""SEC Financial Statement Data Sets (DERA): plan, download and compact relational subset (input to 1D).

Provenance
----------
* U.S. SEC, Division of Economic and Risk Analysis, "Financial Statement Data Sets" - quarterly
  zips ``https://www.sec.gov/files/dera/data/financial-statement-data-sets/<YYYY>q<N>.zip`` with
  tab-separated ``sub.txt`` (one row per submission), ``num.txt`` (numeric facts), ``tag.txt``
  (tag metadata) and ``pre.txt`` (statement presentation). Data are extracted from XBRL exhibits
  "as filed"; the SEC does not review or correct them. SEC content is U.S. public-domain
  information (sec.gov privacy/security notice: "Information presented on www.sec.gov is
  considered public information and may be copied or further distributed").
* **Fair access**: sec.gov answers 403 unless the request declares a User-Agent with contact
  details (https://www.sec.gov/os/accessing-edgar-data, max 10 requests/s). This module reads it
  from ``SEC_USER_AGENT`` (e.g. ``"FinCodeSynth research (LJMU MSc) name@example.ac.uk"``) and
  never invents one; without it the manifest is written with ``status = pending_user_agent`` and
  only the plan is recorded. Alternatively ``--mode manual --zip-dir DIR`` ingests zips the user
  downloaded by hand (useful if a corporate gateway blocks the zip media type, as it does for UCI).

Selection plan (``FILERS``, ``FY_FROM``..``FY_TO``, :func:`quarters_needed`)
--------------------------------------------------------------------------
28 large US filers (CIK, sector, fiscal-year end) chosen to cover Dec, Jan, Jun, Jul and Sep
fiscal year-ends, banks/insurers (no gross profit), and 52/53-week calendars. Annual reports
``10-K`` (and ``10-K/A``, flagged) with filer-declared fiscal year ``fy`` in 2021-2024. A 10-K is
filed 1-3 months after the period end, so the quarterly zip that contains it depends on the
fiscal-year-end month (:data:`FILING_QUARTER`); Jan-FYE filers label fiscal years inconsistently
(WMT/NVDA use the calendar year of the period end, HD the prior year), so both candidates are
downloaded. ``--amendment-window N`` adds the N quarters after each filing quarter to catch late
10-K/A amendments (default 0: amendments filed in the same quarter only).

Transform rules (``transform_quarter`` -> ``combine`` -> ``annual_metrics``)
------------------------------------------------------------------------
1. Submissions: ``cik`` in FILERS, ``form`` in {10-K, 10-K/A} (``is_amendment``), ``fp == FY``,
   ``FY_FROM <= fy <= FY_TO``. ``fy_convention`` records whether ``fy`` equals the calendar year of
   ``period`` (``period_year``) or the year before (``prior_year``); anything else is ``fy_mismatch``.
2. Facts (``num.txt``): ``adsh`` in the selected submissions; ``tag`` in :data:`TAGS`; standard
   taxonomy only (``version`` is ``us-gaap/<year>``, i.e. not the filer's own ``adsh`` extension);
   ``uom == USD`` (per-share and share counts are out of scope); consolidated only (``coreg``
   empty and, when the column exists, ``segments`` empty); period type aligned with the tag:
   ``qtrs == 4`` for flows (duration tags), ``qtrs == 0`` for instants (balance-sheet tags).
3. ``is_current`` = ``ddate == period`` (both rounded to month end by the SEC); prior-year
   comparatives (``ddate < period``) are kept for restatement checks.
4. Duplicates on (``adsh, tag, ddate, qtrs, uom, coreg, segments``): identical values collapse
   (``dup_count``); different values are flagged ``conflict`` and never used for metrics.
5. ``annual_metrics``: one row per (cik, fy, metric) from the original 10-K's current-period fact
   using the first available tag in :data:`METRIC_TAGS` (``tag_used`` recorded - e.g. revenue may be
   ``Revenues`` or ``RevenueFromContractWithCustomerExcludingAssessedTax``); ``value_amended`` from a
   later 10-K/A for the same period; ``value_next_comparative`` from the next fiscal year's 10-K;
   ``restated`` when that differs by more than 0.5 USD. Metrics are never derived from other tags
   (e.g. Liabilities is not computed as Assets - Equity) and missing ones stay missing.

CLI::

    python -m fincode_synth.ingest.sec_fsds plan
    SEC_USER_AGENT="Your Name your.email@domain" python -m fincode_synth.ingest.sec_fsds download
    python -m fincode_synth.ingest.sec_fsds download --mode manual --zip-dir ~/Downloads/fsds
    python -m fincode_synth.ingest.sec_fsds transform|profile
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.io import write_text
from .base import raw_dir, read_manifest, utc_now, write_manifest
from .py_common import fetch, INTERIM_ROOT, REPORT_DIR, ROOT, safe_extract, write_report_json

SOURCE_ID = "sec_fsds"
BASE_URL = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/{q}.zip"
HOMEPAGE = "https://www.sec.gov/data-research/sec-markets-data/financial-statement-data-sets"
README_URL = "https://www.sec.gov/files/aqfs.pdf"
FAIR_ACCESS_URL = "https://www.sec.gov/os/accessing-edgar-data"
LICENSE = "US-Government-Public-Domain"
LICENSE_URL = "https://www.sec.gov/privacy#dissemination"
CITATION = ("U.S. Securities and Exchange Commission, Division of Economic and Risk Analysis (2021-2025) "
            "'Financial Statement Data Sets' [Dataset]. https://www.sec.gov/dera/data/financial-statement-data-sets.")
FY_FROM, FY_TO = 2021, 2024
FORMS = ("10-K", "10-K/A")
OUT_DIR = INTERIM_ROOT / SOURCE_ID
FILES_IN_ZIP = ("sub.txt", "num.txt", "tag.txt", "pre.txt")

#: (cik, name, ticker, sector, fiscal-year-end month, note). CIKs are verified against sub.txt names.
FILERS: tuple[dict[str, Any], ...] = tuple({"cik": c, "name": n, "ticker": t, "sector": s, "fye_month": m, "note": note}
                                          for c, n, t, s, m, note in (
    (320193, "Apple Inc.", "AAPL", "Information Technology", 9, "52/53-week year ending last Saturday of September"),
    (789019, "Microsoft Corp", "MSFT", "Information Technology", 6, "June 30"),
    (1045810, "NVIDIA Corp", "NVDA", "Information Technology", 1, "52/53-week year ending last Sunday of January; fy = period year"),
    (50863, "Intel Corp", "INTC", "Information Technology", 12, "52/53-week year ending last Saturday of December"),
    (51143, "International Business Machines Corp", "IBM", "Information Technology", 12, "December 31"),
    (858877, "Cisco Systems, Inc.", "CSCO", "Information Technology", 7, "52/53-week year ending last Saturday of July"),
    (1652044, "Alphabet Inc.", "GOOGL", "Communication Services", 12, "December 31"),
    (1326801, "Meta Platforms, Inc.", "META", "Communication Services", 12, "December 31"),
    (732712, "Verizon Communications Inc.", "VZ", "Communication Services", 12, "December 31"),
    (1744489, "The Walt Disney Company", "DIS", "Communication Services", 9, "52/53-week year ending Saturday nearest September 30"),
    (1018724, "Amazon.com, Inc.", "AMZN", "Consumer Discretionary", 12, "December 31"),
    (1318605, "Tesla, Inc.", "TSLA", "Consumer Discretionary", 12, "December 31"),
    (354950, "The Home Depot, Inc.", "HD", "Consumer Discretionary", 1, "52/53-week year ending Sunday nearest January 31; fy = period year - 1"),
    (104169, "Walmart Inc.", "WMT", "Consumer Staples", 1, "January 31; fy = period year"),
    (80424, "The Procter & Gamble Company", "PG", "Consumer Staples", 6, "June 30"),
    (21344, "The Coca-Cola Company", "KO", "Consumer Staples", 12, "December 31"),
    (77476, "PepsiCo, Inc.", "PEP", "Consumer Staples", 12, "52/53-week year ending last Saturday of December"),
    (19617, "JPMorgan Chase & Co.", "JPM", "Financials (bank)", 12, "December 31; no CostOfRevenue/GrossProfit"),
    (70858, "Bank of America Corp", "BAC", "Financials (bank)", 12, "December 31; no CostOfRevenue/GrossProfit"),
    (1067983, "Berkshire Hathaway Inc.", "BRK", "Financials (insurance/conglomerate)", 12, "December 31"),
    (1403161, "Visa Inc.", "V", "Financials (payments)", 9, "September 30"),
    (1141391, "Mastercard Inc", "MA", "Financials (payments)", 12, "December 31"),
    (200406, "Johnson & Johnson", "JNJ", "Health Care", 12, "52/53-week year ending Sunday nearest December 31"),
    (78003, "Pfizer Inc.", "PFE", "Health Care", 12, "December 31"),
    (731766, "UnitedHealth Group Inc", "UNH", "Health Care", 12, "December 31"),
    (34088, "Exxon Mobil Corp", "XOM", "Energy", 12, "December 31"),
    (93410, "Chevron Corp", "CVX", "Energy", 12, "December 31"),
    (18230, "Caterpillar Inc.", "CAT", "Industrials", 12, "December 31"),
))

#: curated us-gaap tags -> (period type, statement)
TAGS: Mapping[str, tuple[str, str]] = {
    "Revenues": ("duration", "IS"),
    "RevenueFromContractWithCustomerExcludingAssessedTax": ("duration", "IS"),
    "RevenueFromContractWithCustomerIncludingAssessedTax": ("duration", "IS"),
    "SalesRevenueNet": ("duration", "IS"),
    "CostOfRevenue": ("duration", "IS"),
    "CostOfGoodsAndServicesSold": ("duration", "IS"),
    "GrossProfit": ("duration", "IS"),
    "OperatingIncomeLoss": ("duration", "IS"),
    "ResearchAndDevelopmentExpense": ("duration", "IS"),
    "SellingGeneralAndAdministrativeExpense": ("duration", "IS"),
    "IncomeTaxExpenseBenefit": ("duration", "IS"),
    "NetIncomeLoss": ("duration", "IS"),
    "ProfitLoss": ("duration", "IS"),
    "Assets": ("instant", "BS"),
    "AssetsCurrent": ("instant", "BS"),
    "Liabilities": ("instant", "BS"),
    "LiabilitiesCurrent": ("instant", "BS"),
    "LiabilitiesAndStockholdersEquity": ("instant", "BS"),
    "StockholdersEquity": ("instant", "BS"),
    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": ("instant", "BS"),
    "CashAndCashEquivalentsAtCarryingValue": ("instant", "BS"),
    "LongTermDebtNoncurrent": ("instant", "BS"),
    "RetainedEarningsAccumulatedDeficit": ("instant", "BS"),
    "NetCashProvidedByUsedInOperatingActivities": ("duration", "CF"),
    "NetCashProvidedByUsedInInvestingActivities": ("duration", "CF"),
    "NetCashProvidedByUsedInFinancingActivities": ("duration", "CF"),
    "PaymentsToAcquirePropertyPlantAndEquipment": ("duration", "CF"),
    "DepreciationDepletionAndAmortization": ("duration", "CF"),
    "PaymentsOfDividends": ("duration", "CF"),
    "PaymentsForRepurchaseOfCommonStock": ("duration", "CF"),
}
#: canonical metric -> tags in priority order (first present wins; never summed or derived)
METRIC_TAGS: Mapping[str, tuple[str, ...]] = {
    "revenue": ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"),
    "cost_of_revenue": ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "rnd_expense": ("ResearchAndDevelopmentExpense",),
    "sga_expense": ("SellingGeneralAndAdministrativeExpense",),
    "income_tax": ("IncomeTaxExpenseBenefit",),
    "net_income": ("NetIncomeLoss",),
    "profit_loss_incl_nci": ("ProfitLoss",),
    "total_assets": ("Assets",),
    "current_assets": ("AssetsCurrent",),
    "total_liabilities": ("Liabilities",),
    "current_liabilities": ("LiabilitiesCurrent",),
    "liabilities_and_equity": ("LiabilitiesAndStockholdersEquity",),
    "stockholders_equity": ("StockholdersEquity",),
    "equity_incl_nci": ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",),
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "long_term_debt_noncurrent": ("LongTermDebtNoncurrent",),
    "retained_earnings": ("RetainedEarningsAccumulatedDeficit",),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities",),
    "cfi": ("NetCashProvidedByUsedInInvestingActivities",),
    "cff": ("NetCashProvidedByUsedInFinancingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "dda": ("DepreciationDepletionAndAmortization",),
    "dividends_paid": ("PaymentsOfDividends",),
    "buybacks": ("PaymentsForRepurchaseOfCommonStock",),
}
#: calendar quarter in which a 10-K for a fiscal year ending in month m (calendar year Y) is filed,
#: as (quarter, year offset): Dec -> Q1 of Y+1; Jan -> Q1 of Y; Jun/Jul -> Q3 of Y; Sep -> Q4 of Y.
FILING_QUARTER: Mapping[int, tuple[int, int]] = {1: (1, 0), 2: (2, 0), 3: (2, 0), 4: (3, 0), 5: (3, 0), 6: (3, 0),
                                                 7: (3, 0), 8: (4, 0), 9: (4, 0), 10: (1, 1), 11: (1, 1), 12: (1, 1)}
_STD_VERSION = re.compile(r"^us-gaap/\d{4}$")


# ------------------------------------------------------------------------------------- plan
def _shift(q: tuple[int, int], n: int) -> tuple[int, int]:
    y, k = q
    k0 = (k - 1) + n
    return (y + k0 // 4, k0 % 4 + 1)


def quarters_needed(filers: Iterable[Mapping[str, Any]] = FILERS, fy_from: int = FY_FROM, fy_to: int = FY_TO,
                    amendment_window: int = 0) -> list[str]:
    """Quarterly zips (``YYYYqN``) that contain the 10-K filings of ``filers`` for fiscal years
    ``fy_from..fy_to``. Period-end year = fy (and fy + 1 for Jan-FYE filers, whose fy label varies)."""
    out: set[tuple[int, int]] = set()
    for f in filers:
        m = int(f["fye_month"])
        for fy in range(fy_from, fy_to + 1):
            for period_year in ((fy, fy + 1) if m <= 3 else (fy,)):
                qn, off = FILING_QUARTER[m]
                base = (period_year + off, qn)
                for k in range(amendment_window + 1):
                    out.add(_shift(base, k))
    return [f"{y}q{k}" for y, k in sorted(out)]


def plan(amendment_window: int = 0) -> dict[str, Any]:
    qs = quarters_needed(amendment_window=amendment_window)
    by_q: dict[str, list[str]] = {q: [] for q in qs}
    for f in FILERS:
        for q in quarters_needed([f], amendment_window=0):
            by_q.setdefault(q, []).append(f["ticker"])
    return {"fiscal_years": [FY_FROM, FY_TO], "forms": list(FORMS), "filers": [dict(f) for f in FILERS],
            "sectors": sorted({f["sector"] for f in FILERS}),
            "fye_months": sorted({f["fye_month"] for f in FILERS}),
            "amendment_window": amendment_window, "quarters": qs,
            "urls": [BASE_URL.format(q=q) for q in qs], "filers_by_quarter": {q: sorted(v) for q, v in by_q.items() if v},
            "quarters_with_amendment_window_1": quarters_needed(amendment_window=1),
            "tags": {t: {"period_type": p, "statement": s} for t, (p, s) in TAGS.items()},
            "metric_tags": {k: list(v) for k, v in METRIC_TAGS.items()},
            "approx_download": "about 50-100 MB per quarterly zip (num.txt dominates)"}


# ------------------------------------------------------------------------------------ reading
def read_tsv(path: Path, chunksize: int | None = None):
    """Read an FSDS tab-separated file as strings (no type inference, no NA conversion other than empty
    fields). FSDS files are UTF-8; undecodable bytes are replaced rather than failing."""
    import pandas as pd

    return pd.read_csv(path, sep="\t", dtype=str, keep_default_na=False, na_values=[""], quoting=3,
                       encoding="utf-8", encoding_errors="replace", chunksize=chunksize, low_memory=False)


def read_num_for(path: Path, adsh: set[str], stats: dict[str, int] | None = None):
    """Read only the ``num.txt`` rows of the selected submissions.

    FSDS ``num.txt`` is tab-separated without quoting, but free-text ``footnote`` values can contain
    tab characters, which breaks a fixed-width CSV parser (observed: 33 fields on a 10-column row).
    Each line is therefore split into at most ``len(header)`` fields so any extra tabs stay inside the
    final (footnote) field. Rows are filtered on ``adsh`` before parsing, which also keeps memory low.
    ``stats['read']`` counts every data row; ``stats['footnote_tab_repaired']`` counts repaired rows.
    """
    import pandas as pd

    st = stats if stats is not None else {}
    rows: list[list[str]] = []
    read = repaired = 0
    with Path(path).open("r", encoding="utf-8", errors="replace", newline="\n") as fh:
        header = fh.readline().rstrip("\r\n").split("\t")
        n = len(header)
        for line in fh:
            read += 1
            key = line.split("\t", 1)[0]
            if key not in adsh:
                continue
            parts = line.rstrip("\r\n").split("\t", n - 1)
            if line.count("\t") > n - 1:
                repaired += 1
            if len(parts) < n:
                parts += [""] * (n - len(parts))
            rows.append(parts)
    st["read"] = st.get("read", 0) + read
    st["footnote_tab_repaired"] = st.get("footnote_tab_repaired", 0) + repaired
    df = pd.DataFrame(rows, columns=header, dtype="str")
    return df.replace({"": pd.NA})


def select_submissions(sub, ciks: Iterable[int] | None = None, fy_from: int = FY_FROM, fy_to: int = FY_TO):
    """Rule 1. Returns the selected submissions with typed fields and alignment flags."""
    import pandas as pd

    s = sub.copy()
    s["cik"] = pd.to_numeric(s["cik"], errors="coerce").astype("Int64")
    s["fy"] = pd.to_numeric(s["fy"], errors="coerce").astype("Int64")
    cik_set = {int(c) for c in (ciks if ciks is not None else [f["cik"] for f in FILERS])}
    keep = s["cik"].isin(cik_set) & s["form"].isin(FORMS) & (s["fp"] == "FY") & s["fy"].between(fy_from, fy_to)
    s = s[keep].copy()
    s["is_amendment"] = s["form"].str.endswith("/A")
    py = pd.to_numeric(s["period"].str[:4], errors="coerce").astype("Int64")
    s["period_year"] = py
    s["fy_convention"] = "fy_mismatch"
    s.loc[s["fy"] == py, "fy_convention"] = "period_year"
    s.loc[s["fy"] == py - 1, "fy_convention"] = "prior_year"
    s["prevrpt"] = s.get("prevrpt", pd.Series("0", index=s.index)).fillna("0")
    cols = ["adsh", "cik", "name", "sic", "fye", "form", "is_amendment", "period", "period_year", "fy", "fp",
            "fy_convention", "filed", "accepted", "prevrpt", "afs", "countryinc", "stprinc"]
    return s[[c for c in cols if c in s.columns]].sort_values(["cik", "fy", "filed", "adsh"]).reset_index(drop=True)


def select_facts(num, subs, stats: dict[str, int] | None = None):
    """Rules 2-3 on one ``num.txt`` frame (or chunk). ``stats`` accumulates per-rule survivor counts."""
    import pandas as pd

    st = stats if stats is not None else {}

    def bump(k: str, n: int) -> None:
        st[k] = st.get(k, 0) + int(n)

    if "read" not in st:
        bump("read", len(num))
    f = num[num["adsh"].isin(set(subs["adsh"]))]
    bump("selected_submission", len(f))
    f = f[f["tag"].isin(TAGS.keys())]
    bump("curated_tag", len(f))
    f = f[f["version"].fillna("").str.match(_STD_VERSION)]
    bump("standard_taxonomy", len(f))
    f = f[f["uom"] == "USD"]
    bump("uom_usd", len(f))
    f = f[f["coreg"].isna()] if "coreg" in f.columns else f
    bump("consolidated_no_coreg", len(f))
    if "segments" in f.columns:
        f = f[f["segments"].isna()]
    bump("no_segments", len(f))
    ptype = f["tag"].map(lambda t: TAGS[t][0])
    qtrs = pd.to_numeric(f["qtrs"], errors="coerce")
    f = f[((ptype == "duration") & (qtrs == 4)) | ((ptype == "instant") & (qtrs == 0))]
    bump("period_type_aligned", len(f))
    f = f[f["value"].notna()]
    bump("value_present", len(f))
    out = f.copy()
    for c in ("coreg", "segments"):
        if c not in out.columns:
            out[c] = pd.NA
    out["qtrs"] = pd.to_numeric(out["qtrs"]).astype("Int64")
    out["value"] = pd.to_numeric(out["value"], errors="coerce")
    meta = subs.set_index("adsh")[["cik", "fy", "period", "form", "is_amendment", "filed"]]
    out = out.join(meta, on="adsh")
    out["period_type"] = out["tag"].map(lambda t: TAGS[t][0])
    out["statement"] = out["tag"].map(lambda t: TAGS[t][1])
    out["is_current"] = out["ddate"] == out["period"]
    cols = ["adsh", "cik", "fy", "form", "is_amendment", "filed", "period", "tag", "version", "ddate", "qtrs", "uom",
            "coreg", "segments", "value", "period_type", "statement", "is_current"]
    return out[cols]


def dedupe_facts(facts):
    """Rule 4: collapse identical duplicates (``dup_count``), flag conflicting ones (``conflict``)."""
    import pandas as pd

    key = ["adsh", "tag", "ddate", "qtrs", "uom", "coreg", "segments"]
    if facts.empty:
        return facts.assign(dup_count=pd.Series(dtype="int64"), conflict=pd.Series(dtype="bool"))
    g = facts.groupby(key, dropna=False)
    nvals = g["value"].transform("nunique")
    cnt = g["value"].transform("size")
    out = facts.assign(dup_count=cnt.astype("int64"), conflict=nvals > 1)
    out = out.drop_duplicates(subset=key + ["value"]).sort_values(key + ["value"]).reset_index(drop=True)
    return out


def transform_quarter(qdir: Path, ciks: Iterable[int] | None = None, fy_from: int = FY_FROM, fy_to: int = FY_TO,
                      chunksize: int = 500_000) -> dict[str, Any]:
    """Apply rules 1-3 to one extracted quarter directory (``sub.txt, num.txt, tag.txt, pre.txt``)."""
    import pandas as pd

    qdir = Path(qdir)
    subs = select_submissions(read_tsv(qdir / "sub.txt"), ciks, fy_from, fy_to)
    stats: dict[str, int] = {}
    num = read_num_for(qdir / "num.txt", set(subs["adsh"]), stats)
    facts = select_facts(num, subs, stats)
    tags = pd.DataFrame()
    if (qdir / "tag.txt").exists():
        t = read_tsv(qdir / "tag.txt")
        tags = t[t["tag"].isin(TAGS.keys()) & t["version"].fillna("").str.match(_STD_VERSION)].copy()
    pre = pd.DataFrame()
    if (qdir / "pre.txt").exists():
        p = read_tsv(qdir / "pre.txt")
        pre = p[p["adsh"].isin(set(subs["adsh"])) & p["tag"].isin(TAGS.keys())].copy()
    subs = subs.assign(source_quarter=qdir.name)
    return {"submissions": subs, "facts": facts.assign(source_quarter=qdir.name), "tags": tags, "presentation": pre,
            "stats": {"quarter": qdir.name, "submissions_selected": int(len(subs)), "facts": stats}}


def combine(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Concatenate quarters, drop submissions seen twice, dedupe facts (rule 4), keep one tag row per
    (tag, version)."""
    import pandas as pd

    subs = pd.concat([r["submissions"] for r in results], ignore_index=True).drop_duplicates("adsh")
    facts = dedupe_facts(pd.concat([r["facts"] for r in results], ignore_index=True).drop(columns=["source_quarter"]))
    tags = pd.concat([r["tags"] for r in results if len(r["tags"])], ignore_index=True) if any(len(r["tags"]) for r in results) else pd.DataFrame()
    if len(tags):
        tags = tags.drop_duplicates(["tag", "version"]).sort_values(["tag", "version"]).reset_index(drop=True)
    pre = pd.concat([r["presentation"] for r in results if len(r["presentation"])], ignore_index=True) \
        if any(len(r["presentation"]) for r in results) else pd.DataFrame()
    return {"submissions": subs.sort_values(["cik", "fy", "filed", "adsh"]).reset_index(drop=True), "facts": facts,
            "tags": tags, "presentation": pre}


def annual_metrics(subs, facts):
    """Rule 5 (see module docstring). Returns one row per (cik, fy, metric) that has a value."""
    import pandas as pd

    ok = facts[~facts["conflict"]] if "conflict" in facts.columns else facts
    orig = subs[~subs["is_amendment"]].sort_values(["cik", "fy", "filed", "adsh"]).drop_duplicates(["cik", "fy"])
    amend = subs[subs["is_amendment"]].sort_values(["cik", "fy", "filed", "adsh"])
    rows = []
    idx = ok.set_index(["adsh", "tag", "ddate"])["value"]
    idx = idx[~idx.index.duplicated()]
    by_cik_fy = {(int(r.cik), int(r.fy)): r for r in orig.itertuples()}
    for r in orig.itertuples():
        nxt = by_cik_fy.get((int(r.cik), int(r.fy) + 1))
        ams = amend[(amend["cik"] == r.cik) & (amend["fy"] == r.fy)]
        for metric, tags in METRIC_TAGS.items():
            for tag in tags:
                v = idx.get((r.adsh, tag, r.period))
                if v is None:
                    continue
                va = None
                adsh_a = None
                for a in ams.itertuples():
                    x = idx.get((a.adsh, tag, r.period))
                    if x is not None:
                        va, adsh_a = float(x), a.adsh
                vn = idx.get((nxt.adsh, tag, r.period)) if nxt is not None else None
                rows.append({"cik": int(r.cik), "name": r.name, "fy": int(r.fy), "period": r.period, "metric": metric,
                             "tag_used": tag, "period_type": TAGS[tag][0], "value": float(v), "adsh": r.adsh,
                             "value_amended": va, "adsh_amended": adsh_a,
                             "value_next_comparative": None if vn is None else float(vn),
                             "restated": None if vn is None else bool(abs(float(vn) - float(v)) > 0.5),
                             "fy_convention": r.fy_convention})
                break
    cols = ["cik", "name", "fy", "period", "metric", "tag_used", "period_type", "value", "adsh", "value_amended",
            "adsh_amended", "value_next_comparative", "restated", "fy_convention"]
    return pd.DataFrame(rows, columns=cols).sort_values(["cik", "fy", "metric"]).reset_index(drop=True)


# -------------------------------------------------------------------------------- acquisition
def user_agent() -> str | None:
    """``SEC_USER_AGENT`` if it looks like a declared contact (contains an e-mail address)."""
    ua = (os.environ.get("SEC_USER_AGENT") or "").strip()
    return ua if re.search(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", ua) else None


def _manifest_base(p: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": "SEC Financial Statement Data Sets (selected 10-K/10-K/A subset)", "role": "real_financial",
        "priority": "essential", "homepage": HOMEPAGE, "citation": CITATION,
        "license": {"id": LICENSE, "url": LICENSE_URL,
                    "as_stated_by": "sec.gov: 'Information presented on www.sec.gov is considered public information "
                                    "and may be copied or further distributed'"},
        "may_redistribute": "yes (public information; cite SEC/DERA)", "may_train": True,
        "usage_notes": [
            "Data are as filed by registrants and not reviewed by the SEC; values can be restated later.",
            f"Fair access: declared User-Agent with contact details required ({FAIR_ACCESS_URL}); <= 10 requests/s.",
            "Used by 1D for paired SQL/Pandas tasks (evaluation slice paired_real_world, never training).",
            "Only scripts/manifests are committed; data are regenerated from the quarterly zips.",
        ],
        "documentation": {"readme": README_URL, "fair_access": FAIR_ACCESS_URL},
        "plan": p,
    }


def download_stage(mode: str = "auto", zip_dir: str | None = None, amendment_window: int = 0,
                   force: bool = False) -> dict[str, Any]:
    p = plan(amendment_window)
    manifest = _manifest_base(p)
    ua = user_agent()
    files: list[dict[str, Any]] = []
    missing: list[str] = []
    if mode == "manual":
        if not zip_dir:
            raise SystemExit("--mode manual needs --zip-dir with <YYYY>q<N>.zip files")
        for q in p["quarters"]:
            src = Path(zip_dir).expanduser() / f"{q}.zip"
            if not src.exists():
                missing.append(q)
                continue
            dest = raw_dir(SOURCE_ID) / f"{q}.zip"
            shutil.copyfile(src, dest)
            from ..common.io import sha256_file
            files.append({"quarter": q, "url": BASE_URL.format(q=q), "path": str(dest.relative_to(ROOT)),
                          "bytes": dest.stat().st_size, "sha256": sha256_file(dest), "provided_by_user": str(src),
                          "retrieved_utc": utc_now()})
    elif ua is None:
        manifest.update({
            "files": [], "raw_counts": {},
            "status": "pending_user_agent",
            "status_reasons": ["SEC_USER_AGENT is not set (or has no contact e-mail). sec.gov returns HTTP 403 to "
                               "undeclared clients; no User-Agent is invented and no personal address is taken "
                               "from git config. Parsing/transform logic is unit-tested on a synthetic sample."],
            "next_steps": ['export SEC_USER_AGENT="FinCodeSynth research (LJMU MSc) <name> <email>"',
                           "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.ingest.sec_fsds download",
                           "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.ingest.sec_fsds transform",
                           "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.ingest.sec_fsds profile",
                           "(gateway fallback) download the zips listed in plan.urls by hand, then: "
                           "... sec_fsds download --mode manual --zip-dir <dir>"],
            "retrieved_utc": utc_now(),
        })
        write_manifest(SOURCE_ID, manifest)
        return manifest
    else:
        for q in p["quarters"]:
            try:
                m = fetch(BASE_URL.format(q=q), raw_dir(SOURCE_ID) / f"{q}.zip", force=force, timeout=600, retries=3,
                             headers={"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
                m["quarter"] = q
                files.append(m)
            except Exception as exc:  # noqa: BLE001 - recorded per quarter
                missing.append(q)
                files.append({"quarter": q, "url": BASE_URL.format(q=q), "error": str(exc)})
            time.sleep(1.0)  # well below the 10 requests/s fair-access ceiling
    counts = {}
    for f in files:
        if "path" not in f:
            continue
        qdir = raw_dir(SOURCE_ID) / f["quarter"]
        safe_extract(ROOT / f["path"], qdir, FILES_IN_ZIP)
        counts[f["quarter"]] = {name: sum(1 for _ in (qdir / name).open("rb")) - 1 for name in FILES_IN_ZIP}
    manifest.update({
        "user_agent_declared": bool(ua), "files": files, "raw_counts": counts,
        "status": "ok" if not missing else ("partial" if files and len(missing) < len(p["quarters"]) else "failed"),
        "status_reasons": [f"missing quarters: {missing}"] if missing else [], "retrieved_utc": utc_now(),
    })
    write_manifest(SOURCE_ID, manifest)
    return manifest


def transform_stage() -> dict[str, Any]:
    m = read_manifest(SOURCE_ID) or {}
    if m.get("status") not in ("ok", "partial"):
        return {"status": m.get("status", "not_downloaded"), "note": "nothing to transform; see manifest next_steps"}
    qdirs = sorted(d for d in raw_dir(SOURCE_ID).iterdir() if d.is_dir() and re.fullmatch(r"\d{4}q[1-4]", d.name))
    results = [transform_quarter(d) for d in qdirs]
    c = combine(results)
    metrics = annual_metrics(c["submissions"], c["facts"])
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, df in {**c, "annual_metrics": metrics}.items():
        if len(df):
            df.to_parquet(OUT_DIR / f"{name}.parquet", index=False)
            df.to_csv(OUT_DIR / f"{name}.csv", index=False, lineterminator="\n")
    found = set(c["submissions"]["cik"].astype(int))
    names = c["submissions"].drop_duplicates("cik").set_index("cik")["name"].to_dict()
    stats = {"quarters": [r["stats"] for r in results], "submissions": int(len(c["submissions"])),
             "amendments": int(c["submissions"]["is_amendment"].sum()), "facts": int(len(c["facts"])),
             "fact_conflicts": int(c["facts"]["conflict"].sum()) if len(c["facts"]) else 0,
             "fact_exact_dups_collapsed": int((c["facts"]["dup_count"] - 1).clip(lower=0).sum()) if len(c["facts"]) else 0,
             "fy_convention": c["submissions"]["fy_convention"].value_counts().to_dict(),
             "filers_missing": [f["ticker"] for f in FILERS if f["cik"] not in found],
             "filer_name_check": {f["ticker"]: names.get(f["cik"]) for f in FILERS},
             "annual_metric_rows": int(len(metrics)),
             "metric_coverage": metrics.groupby("metric")["cik"].nunique().to_dict() if len(metrics) else {},
             "restated_rows": int(metrics["restated"].fillna(False).sum()) if len(metrics) else 0}
    write_report_json("sec_transform_stats.json", stats)
    return stats


def plan_markdown(p: Mapping[str, Any], status: str) -> str:
    lines = ["## SEC Financial Statement Data Sets - selection plan", "",
             f"Status: **{status}**. Fiscal years {p['fiscal_years'][0]}-{p['fiscal_years'][1]}, forms {', '.join(p['forms'])}; "
             f"{len(p['filers'])} filers across {len(p['sectors'])} sectors; quarterly zips needed: "
             f"{', '.join(p['quarters'])} ({len(p['quarters'])}; {len(p['quarters_with_amendment_window_1'])} with a "
             "one-quarter amendment window).", "",
             "| CIK | Ticker | Filer | Sector | FYE month | Calendar note |", "|---:|---|---|---|---:|---|"]
    for f in p["filers"]:
        lines.append(f"| {f['cik']} | {f['ticker']} | {f['name']} | {f['sector']} | {f['fye_month']:02d} | {f['note']} |")
    lines += ["", "Curated metrics (first available tag wins): " +
              "; ".join(f"`{k}` = {' > '.join(v)}" for k, v in p["metric_tags"].items()) + "."]
    return "\n".join(lines) + "\n"


def profile_stage() -> dict[str, Any]:
    m = read_manifest(SOURCE_ID) or {}
    p = m.get("plan") or plan()
    prof: dict[str, Any] = {"source_id": SOURCE_ID, "status": m.get("status", "not_downloaded"), "plan": p}
    stats_path = REPORT_DIR / "sec_transform_stats.json"
    if stats_path.exists() and m.get("status") in ("ok", "partial"):
        prof["transform"] = json.loads(stats_path.read_text(encoding="utf-8"))
    write_report_json("sec_profile.json", prof)
    write_text(REPORT_DIR / "sec_plan.md", plan_markdown(p, prof["status"]))
    return prof


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["plan", "download", "transform", "profile", "all"])
    ap.add_argument("--mode", choices=["auto", "manual"], default="auto")
    ap.add_argument("--zip-dir", help="for --mode manual: directory with <YYYY>q<N>.zip files")
    ap.add_argument("--amendment-window", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.stage == "plan":
        p = plan(a.amendment_window)
        print(json.dumps({"quarters": p["quarters"], "filers": len(p["filers"])}, sort_keys=True))
    if a.stage in ("download", "all"):
        m = download_stage(a.mode, a.zip_dir, a.amendment_window, a.force)
        print(json.dumps({"status": m["status"], "quarters": m["plan"]["quarters"]}, sort_keys=True))
    if a.stage in ("transform", "all"):
        print(json.dumps(transform_stage(), sort_keys=True, default=str)[:2000])
    if a.stage in ("profile", "all"):
        print(json.dumps({"status": profile_stage()["status"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
