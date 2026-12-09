"""Synthetic v2 database ``credit_risk`` (domain: risk).

Borrowers → loans with monthly principal-only repayment schedules and actual payments; quarter-end
loan snapshots whose days-past-due (DPD) and status are *derived* from the schedule and payments
as of each reporting date (current 0, past_due 1–90, default > 90, closed ⇔ balance 0); risk
exposures (rating, PD, LGD, EAD) per reporting date for open loans; collateral valuations for LTV;
an illustrative rating scale. All amounts in GBP. Reporting dates: quarter-ends 2023-03-31 …
2025-12-31.

The expected-loss figure used by templates is a **synthetic proxy** EAD × PD × LGD, not an
IFRS 9 ECL. PD, LGD, DPD, LTV and ratios are non-additive: averages are EAD-weighted and ratios
are computed from summed numerators and denominators.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

from ...tasks.fixtures import Fixture, Table
from ._bank_risk_common import (
    D, SpecFactory, add_months_clip, band_label, col, dpd_as_of, dpd_bucket, ecl_proxy, frame, iso,
    loan_status_expected, money, weighted_average,
)

DB_ID = "credit_risk"
DOMAIN = "risk"
DBCODE = "CRSK"
REPORTING_DATES = ("2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31", "2024-06-30", "2024-09-30",
                   "2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31")
HORIZON = "2025-12-31"
SCHED_HORIZON = "2026-06-30"
SEGMENTS = ("retail", "sme", "corporate")
REGIONS = ("London", "South East", "Midlands", "North", "Scotland", "Wales")
PRODUCTS = ("mortgage", "personal_loan", "auto_loan", "sme_term_loan", "corporate_term_loan")
RATINGS = ("AAA", "AA", "A", "BBB", "BB", "B", "CCC", "D")
PD_BENCH = {"AAA": 0.0003, "AA": 0.0006, "A": 0.0012, "BBB": 0.003, "BB": 0.012, "B": 0.04, "CCC": 0.15, "D": 1.0}
COLLATERAL_TYPES = ("residential_property", "commercial_property", "vehicle", "cash", "securities")
STATUSES = ("current", "past_due", "default", "closed")

RULES: dict[str, dict[str, Any]] = {
    "RSK-DPD-01": {"term": "Days past due", "definition": "DPD at reporting date d = d minus the due_date of the "
                   "oldest installment (due_date <= d) not covered by cumulative payments received on or before d; "
                   "payments are applied to installments in installment order; an installment is uncovered when "
                   "cumulative amount_due - cumulative paid > 0.005; DPD = 0 when all due installments are covered.",
                   "applies_to": [], "notes": "Calendar days."},
    "RSK-STAT-01": {"term": "Loan status from DPD", "definition": "closed iff outstanding_balance = 0 (|balance| < "
                    "0.005); otherwise current when DPD = 0, past_due when 1 <= DPD <= 90, default when DPD > 90.",
                    "applies_to": [], "notes": "Snapshots store the status derived as of each reporting date."},
    "RSK-BKT-01": {"term": "DPD buckets", "definition": "Buckets are inclusive integer DPD ranges defined per task "
                   "(e.g. current = 0, 1-30, 31-60, 61-90, 90+ = 91 and above); closed loans are excluded from "
                   "bucket distributions.", "applies_to": [], "notes": ""},
    "RSK-NPL-01": {"term": "NPL ratio", "definition": "Non-performing = DPD > 90 at the reporting date. NPL ratio = "
                   "sum(outstanding_balance of non-performing loans) / sum(outstanding_balance of all open loans) "
                   "within the group, computed from summed balances, never by averaging ratios.", "applies_to": [],
                   "notes": "Balances are semi-additive: one reporting date at a time."},
    "RSK-PDW-01": {"term": "EAD-weighted PD / LGD", "definition": "Portfolio PD (LGD) = sum(EAD x PD) / sum(EAD) "
                   "(resp. LGD) over the exposures of one reporting date; PD and LGD are never summed or simply "
                   "averaged.", "applies_to": [], "notes": "Defaulted exposures carry PD = 1 (rating D)."},
    "RSK-ECL-01": {"term": "Synthetic ECL proxy", "definition": "ecl_proxy = EAD x PD x LGD per exposure, summed "
                   "within the group at one reporting date; coverage = sum(ecl_proxy) / sum(EAD). This is a "
                   "synthetic proxy for teaching, not an IFRS 9 expected credit loss.", "applies_to": [], "notes": ""},
    "RSK-MIG-01": {"term": "Rating migration", "definition": "Loans with an exposure at both reporting dates; "
                   "count transitions from the rating at the first date to the rating at the second date; "
                   "columns follow rating_scale order AAA, AA, A, BBB, BB, B, CCC, D with zero for empty cells.",
                   "applies_to": [], "notes": "Loans closed or originated in between are excluded."},
    "RSK-LTV-01": {"term": "Loan-to-value", "definition": "LTV at reporting date d = outstanding_balance at d / sum "
                   "of valuation_amount of the loan's collateral valued on or before d; only open loans with such "
                   "collateral (unsecured loans excluded). Bands are (lower, upper] intervals, e.g. <=50%, 50-80%, "
                   "80-100%, >100%.", "applies_to": [], "notes": "An LTV of exactly 0.8 falls in 50-80%."},
    "RSK-CHR-01": {"term": "Loan chronology", "definition": "origination_date >= borrower onboarding_date; "
                   "maturity_date > origination_date; no payment before origination_date.", "applies_to": [],
                   "notes": ""},
    "RSK-RANK-01": {"term": "Deterministic ranking", "definition": "Rank by the measure descending, ties broken by "
                    "borrower_id ascending; return exactly N rows (fewer if fewer exist).", "applies_to": [],
                    "notes": ""},
}


# ===================================================================================== schema
def _schema() -> dict[str, list]:
    return {
        "borrowers": [
            col("borrower_id", "text", "borrower identifier", pk=True),
            col("segment", "text", "borrower segment", allowed=SEGMENTS),
            col("region", "text", "borrower region", allowed=REGIONS),
            col("onboarding_date", "date", "date the borrower relationship started"),
        ],
        "rating_scale": [
            col("rating", "text", "internal rating grade (D = default)", pk=True),
            col("rating_rank", "integer", "1 = best grade; ordering of the scale", unit="rank"),
            col("pd_benchmark", "decimal", "benchmark one-year PD of the grade", unit="probability", add="non_additive"),
        ],
        "loans": [
            col("loan_id", "text", "loan identifier", pk=True),
            col("borrower_id", "text", "borrower", fk="borrowers.borrower_id"),
            col("product", "text", "loan product", allowed=PRODUCTS),
            col("origination_date", "date", "drawdown date (>= borrower onboarding_date)"),
            col("maturity_date", "date", "contractual maturity (> origination_date)"),
            col("principal", "decimal", "original principal", unit="GBP", add="additive"),
            col("interest_rate", "decimal", "annual contractual interest rate as a decimal fraction", unit="ratio",
                add="non_additive"),
            col("n_installments", "integer", "number of monthly installments over the full term", unit="count"),
        ],
        "repayment_schedule": [
            col("loan_id", "text", "loan", fk="loans.loan_id"),
            col("installment_no", "integer", "installment sequence number (1 = first)", add="identifier"),
            col("due_date", "date", "installment due date (monthly from origination)"),
            col("amount_due", "decimal", "principal amount due at this installment", unit="GBP", add="additive"),
        ],
        "payments": [
            col("payment_id", "text", "payment identifier", pk=True),
            col("loan_id", "text", "loan", fk="loans.loan_id"),
            col("payment_date", "date", "date the payment was received"),
            col("amount", "decimal", "amount received", unit="GBP", add="additive"),
        ],
        "loan_snapshots": [
            col("loan_id", "text", "loan", fk="loans.loan_id"),
            col("reporting_date", "date", "quarter-end reporting date"),
            col("outstanding_balance", "decimal", "principal outstanding at the reporting date", unit="GBP",
                add="semi_additive"),
            col("days_past_due", "integer", "DPD at the reporting date (RSK-DPD-01)", unit="days", add="non_additive"),
            col("status", "text", "status at the reporting date derived from DPD and balance (RSK-STAT-01)",
                allowed=STATUSES),
        ],
        "exposures": [
            col("loan_id", "text", "loan", fk="loans.loan_id"),
            col("reporting_date", "date", "quarter-end reporting date (open loans only)"),
            col("rating", "text", "internal rating at the reporting date", fk="rating_scale.rating"),
            col("pd", "decimal", "one-year probability of default", unit="probability", add="non_additive"),
            col("lgd", "decimal", "loss given default", unit="ratio", add="non_additive"),
            col("ead", "decimal", "exposure at default", unit="GBP", add="semi_additive"),
        ],
        "collateral": [
            col("collateral_id", "text", "collateral item identifier", pk=True),
            col("loan_id", "text", "secured loan", fk="loans.loan_id"),
            col("collateral_type", "text", "collateral type", allowed=COLLATERAL_TYPES),
            col("valuation_amount", "decimal", "valuation of the item", unit="GBP", add="semi_additive"),
            col("valuation_date", "date", "date of the valuation"),
        ],
    }


TABLE_DESC = {
    "borrowers": "Borrowers (one row per borrower).",
    "rating_scale": "Illustrative internal rating scale with benchmark PDs.",
    "loans": "Loan contracts (one row per loan).",
    "repayment_schedule": "Monthly principal-only repayment schedule (installments due up to 2026-06-30).",
    "payments": "Repayments received (up to 2025-12-31).",
    "loan_snapshots": "Quarter-end loan state; closed loans appear at the first quarter-end after closure only.",
    "exposures": "Quarter-end credit risk parameters for open loans.",
    "collateral": "Collateral items and their valuations.",
}
PK = {"repayment_schedule": ("loan_id", "installment_no"), "loan_snapshots": ("loan_id", "reporting_date"),
      "exposures": ("loan_id", "reporting_date")}


def _fixture(fid: str, kind: str, data: dict[str, list[dict]], desc: str) -> Fixture:
    sch = _schema()
    tables = {n: Table(n, sch[n], data[n], TABLE_DESC[n], primary_key=PK.get(n)) for n in sch}
    return Fixture(fid, tables, desc, kind=kind, business_context={"reporting_currency": "GBP"})


# ================================================================================== generator
PRODUCT_TERMS = {"mortgage": (180, 300, 80_000, 600_000, 0.035, 0.06), "personal_loan": (24, 60, 3_000, 30_000, 0.07, 0.15),
                 "auto_loan": (36, 60, 8_000, 45_000, 0.05, 0.10), "sme_term_loan": (36, 84, 50_000, 1_500_000, 0.055, 0.09),
                 "corporate_term_loan": (48, 96, 1_000_000, 20_000_000, 0.04, 0.075)}
LGD_RANGE = {"mortgage": (0.10, 0.25), "personal_loan": (0.60, 0.80), "auto_loan": (0.35, 0.50),
             "sme_term_loan": (0.35, 0.55), "corporate_term_loan": (0.30, 0.50)}
CCF_ADD = {"mortgage": 0.0, "personal_loan": 0.0, "auto_loan": 0.0, "sme_term_loan": 0.05, "corporate_term_loan": 0.05}
INIT_RATING = {"retail": ("A", "BBB", "BBB", "BB", "BB", "B"), "sme": ("BBB", "BB", "BB", "B", "B", "CCC"),
               "corporate": ("AAA", "AA", "A", "A", "BBB", "BB")}


def _rdate(rng: random.Random, lo: date, hi: date) -> date:
    return lo + timedelta(days=rng.randint(0, max(0, (hi - lo).days)))


def _schedule(loan_id: str, orig: date, principal: float, n: int) -> list[dict]:
    amt = money(principal / n)
    out = []
    for i in range(1, n + 1):
        due = add_months_clip(orig, i)
        if iso(due) > SCHED_HORIZON:
            break
        a = amt if i < n else money(principal - amt * (n - 1))
        out.append({"loan_id": loan_id, "installment_no": i, "due_date": iso(due), "amount_due": a})
    return out


def _payments(rng: random.Random, loan: dict, sched: list[dict], behaviour: str, pay_seq: list[int]) -> list[dict]:
    out: list[dict] = []
    orig = D(loan["origination_date"])
    stop = rng.randint(3, max(4, len(sched) - 1)) if behaviour in ("defaulter", "prepayer") else None
    carry = 0.0
    paid = 0.0

    def pay(d: date, a: float) -> None:
        nonlocal paid
        if iso(d) > HORIZON or a <= 0:
            return
        pay_seq[0] += 1
        out.append({"payment_id": f"P{pay_seq[0]:07d}", "loan_id": loan["loan_id"], "payment_date": iso(max(d, orig + timedelta(days=1))),
                    "amount": money(a)})
        paid += money(a)

    for k, inst in enumerate(sched, start=1):
        due = D(inst["due_date"])
        if iso(due) > HORIZON:
            break
        if behaviour == "defaulter" and k >= stop:
            break
        if behaviour == "prepayer" and k == stop:
            pay(due + timedelta(days=rng.randint(0, 20)), loan["principal"] - paid)
            break
        amount = inst["amount_due"] + carry
        if behaviour == "late" and rng.random() < 0.07 and k < len(sched):
            carry = amount  # missed, caught up with the next installment
            continue
        carry = 0.0
        delay = rng.randint(-3, 1)
        if behaviour == "late" and rng.random() < 0.35:
            delay = rng.randint(5, 75)
        elif behaviour == "good" and rng.random() < 0.04:
            delay = rng.randint(2, 20)
        pay(due + timedelta(days=delay), amount)
    return out


def _derive(loans: list[dict], sched: list[dict], pays: list[dict], rng: random.Random,
            ratings_override: dict | None = None) -> tuple[list[dict], list[dict]]:
    """Quarter-end snapshots (DPD/status derived via RSK-DPD-01/RSK-STAT-01) and exposures."""
    by_s: dict[str, list] = {}
    for s in sched:
        by_s.setdefault(s["loan_id"], []).append((s["installment_no"], s["due_date"], s["amount_due"]))
    by_p: dict[str, list] = {}
    for p in pays:
        by_p.setdefault(p["loan_id"], []).append((p["payment_date"], p["amount"]))
    snaps, exps = [], []
    for ln in loans:
        lid = ln["loan_id"]
        rating = rng.choice(INIT_RATING[ln["_segment"]])
        lgd = round(rng.uniform(*LGD_RANGE[ln["product"]]), 4)
        closed_reported = False
        for d in REPORTING_DATES:
            if ln["origination_date"] > d:
                continue
            paid = sum(a for pd_, a in by_p.get(lid, []) if pd_ <= d)
            bal = money(max(ln["principal"] - paid, 0.0))
            if bal < 0.005:
                if closed_reported:
                    break
                closed_reported = True
            dpd, _ = dpd_as_of(by_s.get(lid, []), by_p.get(lid, []), d)
            status = loan_status_expected(dpd, bal)
            snaps.append({"loan_id": lid, "reporting_date": d, "outstanding_balance": bal, "days_past_due": dpd,
                          "status": status})
            if status == "closed":
                continue
            r = rng.random()
            rk = RATINGS.index(rating)
            if r < 0.09:
                rk = min(rk + 1, 6)
            elif r < 0.15:
                rk = max(rk - 1, 0)
            elif r < 0.17:
                rk = min(rk + 2, 6)
            if 30 < dpd <= 90:
                rk = max(rk, 5)
            rating = RATINGS[rk] if status != "default" else "D"
            if ratings_override and (lid, d) in ratings_override:
                rating = ratings_override[(lid, d)]
            pd_ = 1.0 if rating == "D" else round(min(0.99, PD_BENCH[rating] * rng.uniform(0.8, 1.25)), 6)
            ead = money(bal * (1 + CCF_ADD[ln["product"]]))
            exps.append({"loan_id": lid, "reporting_date": d, "rating": rating, "pd": pd_, "lgd": lgd, "ead": ead})
    return snaps, exps


def _collateral(rng: random.Random, loans: list[dict], seq: list[int]) -> list[dict]:
    out = []

    def add(lid: str, ctype: str, value: float, vd: str) -> None:
        seq[0] += 1
        out.append({"collateral_id": f"COL{seq[0]:06d}", "loan_id": lid, "collateral_type": ctype,
                    "valuation_amount": money(value), "valuation_date": vd})
    for ln in loans:
        p, lid, od = ln["product"], ln["loan_id"], ln["origination_date"]
        if p == "mortgage":
            add(lid, "residential_property", ln["principal"] / rng.uniform(0.55, 0.95), od)
        elif p == "auto_loan":
            add(lid, "vehicle", ln["principal"] / rng.uniform(0.7, 1.1), od)
        elif p == "sme_term_loan" and rng.random() < 0.6:
            add(lid, "commercial_property", ln["principal"] / rng.uniform(0.5, 0.95), od)
            if rng.random() < 0.3:
                add(lid, "cash", ln["principal"] * rng.uniform(0.05, 0.2), od)
        elif p == "corporate_term_loan" and rng.random() < 0.4:
            add(lid, rng.choice(("cash", "securities")), ln["principal"] * rng.uniform(0.3, 0.8), od)
    return out


def _simulate(rng: random.Random, n_borrowers: int, seg_w: tuple, bad_rate: float, prefix: str = "B") -> dict[str, list]:
    borrowers, loans, sched, pays = [], [], [], []
    pay_seq = [0]
    lseq = 0
    for bi in range(1, n_borrowers + 1):
        seg = rng.choices(SEGMENTS, seg_w)[0]
        onb = _rdate(rng, date(2012, 1, 1), date(2025, 6, 30))
        bid = f"{prefix}{bi:04d}"
        borrowers.append({"borrower_id": bid, "segment": seg, "region": rng.choice(REGIONS), "onboarding_date": iso(onb)})
        for _ in range(rng.choices((1, 2), (0.75, 0.25))[0]):
            lseq += 1
            product = (rng.choice(("mortgage", "mortgage", "personal_loan", "auto_loan")) if seg == "retail"
                       else "sme_term_loan" if seg == "sme" else "corporate_term_loan")
            nmin, nmax, pmin, pmax, rmin, rmax = PRODUCT_TERMS[product]
            orig = _rdate(rng, max(onb, date(2020, 1, 2)), date(2025, 9, 30))
            n = rng.randint(nmin, nmax)
            principal = money(rng.uniform(pmin, pmax))
            lid = f"L{prefix}{lseq:05d}"
            ln = {"loan_id": lid, "borrower_id": bid, "product": product, "origination_date": iso(orig),
                  "maturity_date": iso(add_months_clip(orig, n)), "principal": principal,
                  "interest_rate": round(rng.uniform(rmin, rmax), 4), "n_installments": n, "_segment": seg}
            s = _schedule(lid, orig, principal, n)
            beh = rng.choices(("good", "late", "defaulter", "prepayer"), (0.78 - bad_rate, 0.15, bad_rate, 0.07))[0]
            loans.append(ln)
            sched.extend(s)
            pays.extend(_payments(rng, ln, s, beh, pay_seq))
    return {"borrowers": borrowers, "loans": loans, "sched": sched, "pays": pays}


def _rating_scale() -> list[dict]:
    return [{"rating": r, "rating_rank": i + 1, "pd_benchmark": PD_BENCH[r]} for i, r in enumerate(RATINGS)]


def _assemble(sim: dict, snaps: list, exps: list, coll: list) -> dict[str, list]:
    loans = [{k: v for k, v in ln.items() if not k.startswith("_")} for ln in sim["loans"]]
    return {"borrowers": sim["borrowers"], "rating_scale": _rating_scale(), "loans": loans,
            "repayment_schedule": sim["sched"], "payments": sorted(sim["pays"], key=lambda p: p["payment_id"]),
            "loan_snapshots": snaps, "exposures": exps, "collateral": coll}


def _clean(fid: str, seed: int, n: int, seg_w: tuple, bad: float, desc: str) -> Fixture:
    rng = random.Random(seed)
    sim = _simulate(rng, n, seg_w, bad)
    snaps, exps = _derive(sim["loans"], sim["sched"], sim["pays"], rng)
    coll = _collateral(rng, sim["loans"], [0])
    return _fixture(fid, "clean", _assemble(sim, snaps, exps, coll), desc)


# --------------------------------------------------------------------------------- edge fixture
def _orig_for_due(target_due: date, months: int) -> tuple[date, int]:
    """An origination date and installment number m >= ``months`` whose m-th monthly due date (with
    end-of-month clipping) is exactly ``target_due``."""
    import calendar as _cal
    for m in range(months, months + 24):
        base = add_months_clip(target_due, -m)
        for cand in sorted({base, base.replace(day=_cal.monthrange(base.year, base.month)[1])}):
            if add_months_clip(cand, m) == target_due:
                return cand, m
    raise ValueError(target_due)


def _edge(seed: int) -> Fixture:
    rng = random.Random(seed)
    sim = _simulate(rng, 34, (0.6, 0.25, 0.15), 0.12, prefix="E")
    borrowers, loans, sched, pays = sim["borrowers"], sim["loans"], sim["sched"], sim["pays"]
    pay_seq = [900000]
    coll: list[dict] = []
    cseq = [900]

    def borrower(bid: str, seg: str, region: str, onb: str) -> None:
        borrowers.append({"borrower_id": bid, "segment": seg, "region": region, "onboarding_date": onb})

    def loan(lid: str, bid: str, seg: str, product: str, orig: date, principal: float, n: int, paid_through: int,
             split: tuple | None = None, prepay_on: str | None = None) -> None:
        ln = {"loan_id": lid, "borrower_id": bid, "product": product, "origination_date": iso(orig),
              "maturity_date": iso(add_months_clip(orig, n)), "principal": principal, "interest_rate": 0.05,
              "n_installments": n, "_segment": seg}
        s = _schedule(lid, orig, principal, n)
        loans.append(ln)
        sched.extend(s)
        for inst in s[:paid_through]:
            pay_seq[0] += 1
            pays.append({"payment_id": f"P{pay_seq[0]:07d}", "loan_id": lid, "payment_date": inst["due_date"],
                         "amount": inst["amount_due"]})
        for pdate, pamt in split or ():
            pay_seq[0] += 1
            pays.append({"payment_id": f"P{pay_seq[0]:07d}", "loan_id": lid, "payment_date": pdate, "amount": pamt})
        if prepay_on:
            pay_seq[0] += 1
            done = sum(i["amount_due"] for i in s[:paid_through])
            pays.append({"payment_id": f"P{pay_seq[0]:07d}", "loan_id": lid, "payment_date": prepay_on,
                         "amount": money(principal - done)})

    def collat(lid: str, ctype: str, value: float, vd: str) -> None:
        cseq[0] += 1
        coll.append({"collateral_id": f"COL{cseq[0]:06d}", "loan_id": lid, "collateral_type": ctype,
                     "valuation_amount": value, "valuation_date": vd})

    # boundary DPD at the two key reporting dates (installments before the target are paid on time)
    k = 0
    for rd in ("2024-06-30", "2025-03-31"):
        for dpd in (0, 1, 30, 31, 60, 61, 90, 91, 180):
            k += 1
            bid = f"XB{k:02d}"
            borrower(bid, "retail" if dpd % 2 else "sme", REGIONS[k % len(REGIONS)], "2019-04-01")
            target = D(rd) - timedelta(days=dpd if dpd else 10)
            orig, months = _orig_for_due(target, 6)
            prod = "personal_loan" if dpd % 2 else "sme_term_loan"
            loan(f"XL{k:02d}", bid, "retail" if dpd % 2 else "sme", prod, orig, 36000.0, 36,
                 paid_through=months if dpd == 0 else months - 1)
    # installment 6 (due 2024-06-20) paid in two parts (covered) vs short by 0.01 (uncovered -> DPD 10)
    borrower("XB30", "retail", "London", "2020-01-15")
    loan("XL30", "XB30", "retail", "personal_loan", date(2023, 12, 20), 12000.0, 24, paid_through=5,
         split=(("2024-06-18", 300.0), ("2024-06-25", 200.0)))
    borrower("XB31", "retail", "London", "2020-01-15")
    loan("XL31", "XB31", "retail", "personal_loan", date(2023, 12, 20), 12000.0, 24, paid_through=5,
         split=(("2024-06-20", 499.99),))
    # prepaid (closed) loan: appears closed at 2024-06-30 only
    borrower("XB32", "retail", "North", "2018-02-01")
    loan("XL32", "XB32", "retail", "auto_loan", date(2023, 1, 15), 20000.0, 48, paid_through=10, prepay_on="2024-05-20")
    collat("XL32", "vehicle", 25000.0, "2023-01-15")
    # exact LTV boundaries at 2024-06-30 (current loans; LTV 70,000/140,000, 80,000/100,000, 100,000/100,000)
    borrower("XB40", "retail", "Wales", "2015-06-01")
    loan("XL40", "XB40", "retail", "mortgage", date(2024, 3, 10), 100000.0, 10, paid_through=3)
    collat("XL40", "residential_property", 140000.0, "2024-03-10")
    borrower("XB41", "retail", "Wales", "2015-06-01")
    loan("XL41", "XB41", "retail", "mortgage", date(2024, 4, 10), 100000.0, 10, paid_through=2)
    collat("XL41", "residential_property", 100000.0, "2024-04-10")
    borrower("XB42", "sme", "Midlands", "2016-01-01")
    loan("XL42", "XB42", "sme", "sme_term_loan", date(2024, 4, 10), 120000.0, 12, paid_through=2)
    collat("XL42", "commercial_property", 70000.0, "2024-04-10")
    collat("XL42", "cash", 30000.0, "2024-04-10")
    collat("XL42", "cash", 50000.0, "2024-08-01")  # valued after 2024-06-30: excluded at that date
    # equal-EAD borrowers for the top-N tie-break (corporate, unsecured)
    for bid, lid in (("XB50", "XL50"), ("XB51", "XL51")):
        borrower(bid, "corporate", "London", "2014-03-03")
        loan(lid, bid, "corporate", "corporate_term_loan", date(2024, 1, 31), 48000000.0, 48, paid_through=4)
    # rating path including a default between 2024-06-30 and 2025-03-31
    overrides = {("XL50", "2024-06-30"): "A", ("XL51", "2024-06-30"): "A"}
    snaps, exps = _derive(loans, sched, pays, rng, overrides)
    for e in exps:
        if e["loan_id"] in ("XL50", "XL51"):
            e["ead"] = money(next(s["outstanding_balance"] for s in snaps
                                  if s["loan_id"] == e["loan_id"] and s["reporting_date"] == e["reporting_date"]))
            e["lgd"] = 0.4
    coll = _collateral(rng, [ln for ln in loans if not ln["loan_id"].startswith("XL")], [0]) + coll
    return _fixture(f"{DB_ID}__edge", "edge", _assemble(sim, snaps, exps, coll),
                    "Hand-crafted edge cases: DPD exactly 0/1/30/31/60/61/90/91/180 at 2024-06-30 and 2025-03-31, "
                    "payment shortfalls inside and outside the 0.005 tolerance, a prepaid (closed) loan, LTV exactly "
                    "50%/80%/100%, collateral valued after the reporting date, equal-EAD borrowers, defaults.")


def _quality(seed: int) -> Fixture:
    rng = random.Random(seed)
    sim = _simulate(rng, 70, (0.6, 0.25, 0.15), 0.12, prefix="Q")
    snaps, exps = _derive(sim["loans"], sim["sched"], sim["pays"], rng)
    coll = _collateral(rng, sim["loans"], [0])
    data = _assemble(sim, snaps, exps, coll)
    # inconsistent statuses (positive controls) at several reporting dates
    by_status: dict[str, list[dict]] = {}
    for s in data["loan_snapshots"]:
        by_status.setdefault(s["status"], []).append(s)
    for src, new in (("current", "past_due"), ("past_due", "current"), ("default", "past_due"), ("past_due", "default"),
                     ("current", "closed"), ("closed", "current")):
        for s in rng.sample(by_status.get(src, []), min(3, len(by_status.get(src, [])))):
            s["status"] = new
    for s in rng.sample(by_status.get("current", []), 2):  # closed status but positive balance
        s["status"] = "closed"
    # one deterministic defect per (reporting date, product) so every as-of slice has a positive control;
    # every other snapshot of the slice is a negative control
    product_of = {ln["loan_id"]: ln["product"] for ln in data["loans"]}
    flip = {"current": "past_due", "past_due": "default", "default": "past_due", "closed": "current"}
    seen: set[tuple[str, str]] = set()
    for s in sorted(data["loan_snapshots"], key=lambda x: (x["reporting_date"], x["loan_id"])):
        k = (s["reporting_date"], product_of[s["loan_id"]])
        if k in seen:
            continue
        seen.add(k)
        if s["status"] == loan_status_expected(s["days_past_due"], s["outstanding_balance"]):
            s["status"] = flip[s["status"]]
    # chronology defects
    loans = data["loans"]
    borrowers = {b["borrower_id"]: b for b in data["borrowers"]}
    for ln in rng.sample(loans, 3):
        b = borrowers[ln["borrower_id"]]
        b["onboarding_date"] = iso(D(ln["origination_date"]) + timedelta(days=rng.randint(5, 90)))
    for ln in rng.sample(loans, 2):
        ln["maturity_date"] = iso(D(ln["origination_date"]) - timedelta(days=rng.randint(0, 30)))
    paid_loans = sorted({p["loan_id"] for p in data["payments"]})
    for lid in rng.sample(paid_loans, 2):
        p = next(p for p in data["payments"] if p["loan_id"] == lid)
        ln = next(x for x in loans if x["loan_id"] == lid)
        p["payment_date"] = iso(D(ln["origination_date"]) - timedelta(days=rng.randint(1, 20)))
    return _fixture(f"{DB_ID}__quality", "quality", data,
                    "Controlled defects: statuses inconsistent with DPD/balance (incl. closed with positive balance), "
                    "loans originated before onboarding, maturity on/before origination, payments before origination.")


def build_fixtures(seed: int) -> list[Fixture]:
    return [
        _clean(f"{DB_ID}__clean_a", seed, 170, (0.62, 0.25, 0.13), 0.08, "Clean synthetic loan book A (retail-heavy)."),
        _clean(f"{DB_ID}__clean_b", seed + 7919, 95, (0.35, 0.40, 0.25), 0.14,
               "Clean synthetic loan book B (smaller, SME/corporate-heavy, higher default rate)."),
        _edge(seed + 17),
        _quality(seed + 31),
    ]


# ================================================================================== templates
STATUS_CASE = ("CASE WHEN ABS(s.outstanding_balance) < 0.005 THEN 'closed' WHEN s.days_past_due <= 0 THEN 'current' "
               "WHEN s.days_past_due <= 90 THEN 'past_due' ELSE 'default' END")
SCHEMES = {
    "A": [("current", 0, 0), ("1-30", 1, 30), ("31-60", 31, 60), ("61-90", 61, 90), ("90+", 91, None)],
    "B": [("0", 0, 0), ("1-29", 1, 29), ("30-59", 30, 59), ("60-89", 60, 89), ("90+", 90, None)],
    "C": [("performing", 0, 0), ("1-90", 1, 90), ("91-180", 91, 180), ("181+", 181, None)],
}
LTV_BANDS = {
    "A": [("<=50%", None, 0.5), ("50-80%", 0.5, 0.8), ("80-100%", 0.8, 1.0), (">100%", 1.0, None)],
    "B": [("<=60%", None, 0.6), ("60-75%", 0.6, 0.75), ("75-90%", 0.75, 0.9), (">90%", 0.9, None)],
}


def _ctx(**kw: Any) -> dict[str, Any]:
    base = {"reporting_currency": "GBP", "fiscal_year_start_month": 1,
            "reporting_dates": "quarter-ends 2023-03-31 to 2025-12-31",
            "ecl_disclaimer": "ecl_proxy = EAD x PD x LGD is a synthetic proxy, not IFRS 9"}
    base.update({k: v for k, v in kw.items() if v is not None})
    return base


def _idx(rows: list[dict], key: str) -> dict:
    return {r[key]: r for r in rows}


def _bucket_case(scheme: str, colname: str = "s.days_past_due") -> str:
    parts = []
    for label, lo, hi in SCHEMES[scheme]:
        if hi is None:
            parts.append(f"ELSE '{label}'")
        elif lo == hi:
            parts.append(f"WHEN {colname} = {lo} THEN '{label}'")
        else:
            parts.append(f"WHEN {colname} <= {hi} THEN '{label}'")
    return "CASE " + " ".join(parts) + " END"


def _bucket_py(scheme: str, colname: str) -> str:
    conds, labels = [], []
    for label, lo, hi in SCHEMES[scheme][:-1]:
        conds.append(f"{colname} == {lo}" if lo == hi else f"{colname} <= {hi}")
        labels.append(f"'{label}'")
    return (f"np.select([{', '.join(conds)}], [{', '.join(labels)}], default='{SCHEMES[scheme][-1][0]}')")


def _scheme_txt(scheme: str) -> str:
    out = []
    for label, lo, hi in SCHEMES[scheme]:
        out.append(f"'{label}' = DPD {lo}" if lo == hi else (f"'{label}' = DPD {lo} and above" if hi is None
                                                             else f"'{label}' = DPD {lo}-{hi}"))
    return ", ".join(out)


def _dim_join(dim: str) -> tuple[str, str, str]:
    """(SQL join clause from alias s/e to loans/borrowers, SQL dim expr, pandas merge code)."""
    if dim == "product":
        return ("\nJOIN loans l ON l.loan_id = x.loan_id", "l.product",
                "x = x.merge(loans[['loan_id', 'product']], on='loan_id')\n")
    if dim in ("segment", "region"):
        return ("\nJOIN loans l ON l.loan_id = x.loan_id\nJOIN borrowers b ON b.borrower_id = l.borrower_id", f"b.{dim}",
                "x = x.merge(loans[['loan_id', 'borrower_id']], on='loan_id')"
                ".merge(borrowers[['borrower_id', 'segment', 'region']], on='borrower_id')\n")
    return "", f"x.{dim}", ""


def _dim_of(dim: str, row: dict, loans: dict, borrowers: dict) -> Any:
    if dim == "product":
        return loans[row["loan_id"]]["product"]
    if dim in ("segment", "region"):
        return borrowers[loans[row["loan_id"]]["borrower_id"]][dim]
    return row[dim]


# ------------------------------------------------------------------- T1 status consistency
def _t_status(F: SpecFactory) -> None:
    params = [("2024-06-30", None), ("2025-03-31", None), ("2023-12-31", "mortgage"), ("2024-12-31", None),
              ("2025-09-30", "sme_term_loan"), ("2023-06-30", None)]
    cols = ["loan_id", "days_past_due", "outstanding_balance", "reported_status", "expected_status"]
    for d, prod in params:
        pj = "\nJOIN loans l ON l.loan_id = s.loan_id" if prod else ""
        pw = f" AND l.product = '{prod}'" if prod else ""
        sql = f"""
SELECT s.loan_id, s.days_past_due, s.outstanding_balance, s.status AS reported_status,
       {STATUS_CASE} AS expected_status
FROM loan_snapshots s{pj}
WHERE s.reporting_date = '{d}'{pw}
  AND s.status <> {STATUS_CASE}"""
        pf = (f"s = s.merge(loans[['loan_id', 'product']], on='loan_id')\ns = s[s['product'] == '{prod}']\n" if prod else "")
        pandas = f"""
import numpy as np
s = loan_snapshots[loan_snapshots['reporting_date'] == pd.Timestamp('{d}')].copy()
{pf}s['expected_status'] = np.select(
    [s['outstanding_balance'].abs() < 0.005, s['days_past_due'] <= 0, s['days_past_due'] <= 90],
    ['closed', 'current', 'past_due'], default='default')
bad = s[s['status'] != s['expected_status']].rename(columns={{'status': 'reported_status'}})
result = bad[['loan_id', 'days_past_due', 'outstanding_balance', 'reported_status', 'expected_status']]"""

        def oracle(t, d=d, prod=prod):
            loans = _idx(t["loans"], "loan_id")
            rows = []
            for s in t["loan_snapshots"]:
                if s["reporting_date"] != d or (prod and loans[s["loan_id"]]["product"] != prod):
                    continue
                exp = loan_status_expected(s["days_past_due"], s["outstanding_balance"])
                if exp != s["status"]:
                    rows.append([s["loan_id"], s["days_past_due"], s["outstanding_balance"], s["status"], exp])
            return frame(cols, rows)
        ptxt = f" {prod}" if prod else ""
        rule = ("closed when the outstanding balance is 0 (absolute value below 0.005), otherwise current at DPD 0, "
                "past_due at DPD 1-90 and default above 90")
        intents = {
            "formal": f"Validate the{ptxt} loan snapshots dated {d} against the status rule ({rule}). Return loan_id, "
                      f"days_past_due, outstanding_balance, reported_status and expected_status for every snapshot whose "
                      f"stored status differs from the rule.",
            "conversational": f"Can you check whether the{ptxt} loan statuses at {d} actually match their arrears? A loan "
                              f"should be closed only if nothing is outstanding, current with 0 days past due, past_due "
                              f"for 1 to 90 days and default beyond 90. Show loan_id, days_past_due, "
                              f"outstanding_balance, reported_status, expected_status for the mismatches.",
            "abbreviated": f"Status QA{ptxt} @ {d}: expected = closed if |bal| < 0.005 else current (DPD 0) / past_due "
                           f"(1-90) / default (>90); list mismatches. Cols: loan_id, days_past_due, outstanding_balance, "
                           f"reported_status, expected_status.",
            "business_terminology": f"Run the arrears-status integrity control on the {d}{ptxt} book: re-derive each "
                                    f"facility's status from DPD and exposure (nil balance = closed; 0 DPD = current; "
                                    f"1-90 = past_due; 90+ = default) and report exceptions as loan_id, days_past_due, "
                                    f"outstanding_balance, reported_status, expected_status.",
            "ambiguous": f"Which{ptxt} loans have a status that is inconsistent with their DPD at the reporting date? "
                         f"Give loan_id, days_past_due, outstanding_balance, reported_status and expected_status.",
            "compound": f"Take the {d}{ptxt} snapshots, derive expected_status (closed for zero balance, else by DPD: 0 "
                        f"current, 1-90 past_due, over 90 default), compare with the stored status and output loan_id, "
                        f"days_past_due, outstanding_balance, reported_status, expected_status where they differ.",
        }
        F.add("loan_status_consistency", task_type="status_rule_validation", category="validation",
              difficulty="intermediate", tables=["loan_snapshots"] + (["loans"] if prod else []), sql=sql,
              pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge", "quality"), rules=["RSK-STAT-01"], grain=["loan_id"],
              measures=["expected_status"], must=[d] + ([prod] if prod else []), ctx_tokens=[d],
              tags=["financial_edge_case", "boundary_dpd", "inconsistent_status"],
              context=_ctx(as_of_date=d, definitions={"status rule": RULES["RSK-STAT-01"]["definition"]}),
              params={"as_of": d, "product": prod})


# ------------------------------------------------------------------- T2 DPD bucket distribution
def _t_buckets(F: SpecFactory) -> None:
    params = [("2024-06-30", "A", None, None), ("2025-03-31", "B", None, None), ("2024-06-30", "C", "segment", "retail"),
              ("2025-03-31", "A", "product", "sme_term_loan"), ("2023-12-31", "B", "region", "North"),
              ("2025-12-31", "C", None, None), ("2024-12-31", "A", "segment", "sme")]
    cols = ["dpd_bucket", "loan_count", "outstanding_balance"]
    for d, scheme, fk, fv in params:
        join, _, pmerge = _dim_join(fk) if fk else ("", "", "")
        fw = f" AND {'l.product' if fk == 'product' else 'b.' + fk} = '{fv}'" if fk else ""
        sql = f"""
SELECT {_bucket_case(scheme, 'x.days_past_due')} AS dpd_bucket, COUNT(*) AS loan_count,
       SUM(x.outstanding_balance) AS outstanding_balance
FROM loan_snapshots x{join}
WHERE x.reporting_date = '{d}' AND x.status <> 'closed'{fw}
GROUP BY {_bucket_case(scheme, 'x.days_past_due')}"""
        pf = f"x = x[x['{fk}'] == '{fv}']\n" if fk else ""
        pandas = f"""
import numpy as np
x = loan_snapshots[(loan_snapshots['reporting_date'] == pd.Timestamp('{d}')) & (loan_snapshots['status'] != 'closed')]
{pmerge}{pf}x = x.assign(dpd_bucket={_bucket_py(scheme, "x['days_past_due']")})
result = x.groupby('dpd_bucket', as_index=False).agg(loan_count=('loan_id', 'count'),
                                                      outstanding_balance=('outstanding_balance', 'sum'))"""

        def oracle(t, d=d, scheme=scheme, fk=fk, fv=fv):
            loans, bors = _idx(t["loans"], "loan_id"), _idx(t["borrowers"], "borrower_id")
            g: dict[str, list] = {}
            for s in t["loan_snapshots"]:
                if s["reporting_date"] != d or s["status"] == "closed":
                    continue
                if fk and _dim_of(fk, s, loans, bors) != fv:
                    continue
                b = dpd_bucket(s["days_past_due"], SCHEMES[scheme])
                v = g.setdefault(b, [0, 0.0])
                v[0] += 1
                v[1] += s["outstanding_balance"]
            return frame(cols, [[k, *v] for k, v in sorted(g.items())])
        sel = f" for {fk} {fv}" if fk else ""
        stxt = _scheme_txt(scheme)
        intents = {
            "formal": f"Produce the DPD bucket distribution of open loans (status not closed){sel} at reporting date "
                      f"{d}, using buckets {stxt}. Return dpd_bucket, loan_count and outstanding_balance for buckets "
                      f"that contain at least one loan.",
            "conversational": f"How does the arrears profile look at {d}{sel}? Group the open loans into these DPD "
                              f"buckets — {stxt} — and give me dpd_bucket, loan_count and outstanding_balance (skip "
                              f"empty buckets).",
            "abbreviated": f"DPD buckets @ {d}{sel}, open loans only; {stxt}. Cols: dpd_bucket, loan_count, "
                           f"outstanding_balance (non-empty buckets).",
            "business_terminology": f"Arrears ageing analysis as at {d}{sel}: live facilities by delinquency band "
                                    f"({stxt}), showing dpd_bucket, loan_count and outstanding_balance.",
            "ambiguous": f"Show the arrears ageing at the reporting date{sel} in the agreed bands ({stxt}): dpd_bucket, "
                         f"loan_count, outstanding_balance.",
            "compound": f"Filter snapshots to {d} and exclude closed loans{sel}; assign each a bucket ({stxt}); then "
                        f"count loans and sum outstanding_balance per bucket: dpd_bucket, loan_count, outstanding_balance.",
        }
        F.add("dpd_bucket_distribution", task_type="bucketing", category="aggregation", difficulty="intermediate",
              tables=["loan_snapshots"] + (["loans"] if fk else []) + (["borrowers"] if fk in ("segment", "region") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-BKT-01", "RSK-DPD-01"], grain=["dpd_bucket"],
              measures=["loan_count", "outstanding_balance"], must=[d] + ([fv] if fv else []), ctx_tokens=[d],
              units="GBP", currency_basis="GBP", tags=["financial_edge_case", "boundary_dpd", "semi_additive"],
              context=_ctx(as_of_date=d, bucket_scheme=stxt, definitions={"buckets": RULES["RSK-BKT-01"]["definition"]}),
              params={"as_of": d, "scheme": scheme, "filter": [fk, fv]})


# ------------------------------------------------------------------------------- T3 NPL ratio
def _t_npl(F: SpecFactory) -> None:
    params = [("2024-06-30", "product"), ("2025-03-31", "segment"), ("2023-12-31", "region"), ("2025-12-31", None),
              ("2024-12-31", "segment"), ("2025-06-30", "product"), ("2024-03-31", None)]
    for d, dim in params:
        cols = ([dim] if dim else []) + ["npl_balance", "total_balance", "npl_ratio"]
        join, dsrc, pmerge = _dim_join(dim) if dim else ("", "", "")
        sel = f"{dsrc} AS {dim}, " if dim else ""
        grp = f"\nGROUP BY {dsrc}" if dim else ""
        sql = f"""
SELECT {sel}SUM(CASE WHEN x.days_past_due > 90 THEN x.outstanding_balance ELSE 0 END) AS npl_balance,
       SUM(x.outstanding_balance) AS total_balance,
       SUM(CASE WHEN x.days_past_due > 90 THEN x.outstanding_balance ELSE 0 END) * 1.0 / SUM(x.outstanding_balance) AS npl_ratio
FROM loan_snapshots x{join}
WHERE x.reporting_date = '{d}' AND x.status <> 'closed'{grp}"""
        if dim:
            pagg = (f"g = x.groupby('{dim}', as_index=False).agg(npl_balance=('npl', 'sum'), "
                    f"total_balance=('outstanding_balance', 'sum'))\n")
        else:
            pagg = ("g = pd.DataFrame({'npl_balance': [x['npl'].sum()], "
                    "'total_balance': [x['outstanding_balance'].sum()]})\n")
        pandas = f"""
import numpy as np
x = loan_snapshots[(loan_snapshots['reporting_date'] == pd.Timestamp('{d}')) & (loan_snapshots['status'] != 'closed')]
{pmerge}x = x.assign(npl=np.where(x['days_past_due'] > 90, x['outstanding_balance'], 0.0))
{pagg}g['npl_ratio'] = g['npl_balance'] / g['total_balance']
result = g[{cols!r}]"""

        def oracle(t, d=d, dim=dim, cols=cols):
            loans, bors = _idx(t["loans"], "loan_id"), _idx(t["borrowers"], "borrower_id")
            g: dict[Any, list[float]] = {}
            for s in t["loan_snapshots"]:
                if s["reporting_date"] != d or s["status"] == "closed":
                    continue
                k = _dim_of(dim, s, loans, bors) if dim else "_all"
                v = g.setdefault(k, [0.0, 0.0])
                v[1] += s["outstanding_balance"]
                if s["days_past_due"] > 90:
                    v[0] += s["outstanding_balance"]
            rows = [([k] if dim else []) + [n, tot, n / tot] for k, (n, tot) in sorted(g.items())]
            return frame(cols, rows)
        by = f" by {dim}" if dim else " for the whole book"
        lead = f"{dim}, " if dim else ""
        intents = {
            "formal": f"Compute the non-performing loan ratio{by} at {d}: npl_balance = outstanding balance of open loans "
                      f"with days_past_due above 90, total_balance = outstanding balance of all open loans, npl_ratio = "
                      f"npl_balance / total_balance (a ratio of sums, not an average of loan-level ratios). Return "
                      f"{lead}npl_balance, total_balance, npl_ratio.",
            "conversational": f"What's our NPL ratio{by} at {d}? Treat anything more than 90 days past due as "
                              f"non-performing, divide its balance by the total open balance, and give me {lead}"
                              f"npl_balance, total_balance and npl_ratio.",
            "abbreviated": f"NPL ratio{by} @ {d}: Σbal(DPD > 90) / Σbal(open loans). Cols: {lead}npl_balance, "
                           f"total_balance, npl_ratio.",
            "business_terminology": f"Report the NPL ratio{by} as at {d} on a balance-weighted basis (90+ DPD "
                                    f"exposures over gross performing-plus-non-performing balances): {lead}npl_balance, "
                                    f"total_balance, npl_ratio.",
            "ambiguous": f"Give me the NPL ratio{by} at the reporting date: {lead}npl_balance, total_balance, npl_ratio.",
            "compound": f"Select open loan snapshots at {d}, flag DPD > 90 as non-performing, sum non-performing and total "
                        f"balances{by}, then divide the two sums: {lead}npl_balance, total_balance, npl_ratio.",
        }
        F.add("npl_ratio", task_type="ratio_of_sums", category="calculation", difficulty="intermediate",
              tables=["loan_snapshots"] + (["loans"] if dim else []) + (["borrowers"] if dim in ("segment", "region") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-NPL-01", "RSK-DPD-01"], grain=[dim] if dim else [],
              measures=["npl_balance", "total_balance", "npl_ratio"], must=[d, "90"], ctx_tokens=[d, "90"],
              units="GBP / ratio", currency_basis="GBP", tags=["non_additive", "ratio_of_sums", "boundary_dpd"],
              context=_ctx(as_of_date=d, npl_threshold="non-performing = open loan with days_past_due > 90; "
                                                        "ratio of balance sums over open (non-closed) loans",
                           definitions={"NPL ratio": RULES["RSK-NPL-01"]["definition"]}),
              params={"as_of": d, "dim": dim})


# ---------------------------------------------------------------------- T4 EAD-weighted PD/LGD
def _t_weighted_pd(F: SpecFactory) -> None:
    params = [("2024-06-30", "rating", False), ("2025-03-31", "segment", True), ("2023-12-31", "product", False),
              ("2024-12-31", "rating", True), ("2025-09-30", "region", False), ("2025-06-30", "segment", False)]
    cols_tail = ["total_ead", "ead_weighted_pd", "ead_weighted_lgd"]
    for d, dim, perf in params:
        cols = [dim] + cols_tail
        join, dsrc, pmerge = _dim_join(dim)
        pw = " AND x.rating <> 'D'" if perf else ""
        sql = f"""
SELECT {dsrc} AS {dim}, SUM(x.ead) AS total_ead,
       SUM(x.ead * x.pd) / SUM(x.ead) AS ead_weighted_pd,
       SUM(x.ead * x.lgd) / SUM(x.ead) AS ead_weighted_lgd
FROM exposures x{join}
WHERE x.reporting_date = '{d}'{pw}
GROUP BY {dsrc}"""
        ppf = "x = x[x['rating'] != 'D']\n" if perf else ""
        pandas = f"""
x = exposures[exposures['reporting_date'] == pd.Timestamp('{d}')]
{ppf}{pmerge}x = x.assign(ead_pd=x['ead'] * x['pd'], ead_lgd=x['ead'] * x['lgd'])
g = x.groupby('{dim}', as_index=False).agg(total_ead=('ead', 'sum'), ead_pd=('ead_pd', 'sum'), ead_lgd=('ead_lgd', 'sum'))
g['ead_weighted_pd'] = g['ead_pd'] / g['total_ead']
g['ead_weighted_lgd'] = g['ead_lgd'] / g['total_ead']
result = g[['{dim}', 'total_ead', 'ead_weighted_pd', 'ead_weighted_lgd']]"""

        def oracle(t, d=d, dim=dim, perf=perf, cols=cols):
            loans, bors = _idx(t["loans"], "loan_id"), _idx(t["borrowers"], "borrower_id")
            g: dict[str, list] = {}
            for e in t["exposures"]:
                if e["reporting_date"] != d or (perf and e["rating"] == "D"):
                    continue
                g.setdefault(_dim_of(dim, e, loans, bors), []).append(e)
            rows = []
            for k, es in sorted(g.items()):
                rows.append([k, sum(e["ead"] for e in es), weighted_average((e["pd"], e["ead"]) for e in es),
                             weighted_average((e["lgd"], e["ead"]) for e in es)])
            return frame(cols, rows)
        ptxt = " performing (rating not 'D')" if perf else ""
        intents = {
            "formal": f"For{ptxt} exposures at reporting date {d}, report by {dim} the total EAD and the EAD-weighted "
                      f"average PD and LGD (Σ(EAD × PD) / Σ EAD and Σ(EAD × LGD) / Σ EAD). Return {dim}, total_ead, "
                      f"ead_weighted_pd, ead_weighted_lgd.",
            "conversational": f"What are the portfolio PD and LGD by {dim} at {d}{' for performing loans only' if perf else ''}? "
                              f"Weight them by EAD — don't take simple averages — and show {dim}, total_ead, "
                              f"ead_weighted_pd, ead_weighted_lgd.",
            "abbreviated": f"By {dim} @ {d}{', excl rating D' if perf else ''}: Σead, Σ(ead·pd)/Σead, Σ(ead·lgd)/Σead. "
                           f"Cols: {dim}, total_ead, ead_weighted_pd, ead_weighted_lgd.",
            "business_terminology": f"Risk-parameter summary by {dim} as at {d}{' (performing book)' if perf else ''}: "
                                    f"exposure-weighted PD and LGD with total EAD — {dim}, total_ead, ead_weighted_pd, "
                                    f"ead_weighted_lgd.",
            "ambiguous": f"Give the portfolio-level PD and LGD by {dim} at the reporting date{' for the performing book' if perf else ''}: "
                         f"{dim}, total_ead, ead_weighted_pd, ead_weighted_lgd.",
            "compound": f"Take the {d} exposures{', drop rating D' if perf else ''}, attach {dim}, multiply EAD by PD and "
                        f"by LGD, sum per {dim} and divide by summed EAD: {dim}, total_ead, ead_weighted_pd, "
                        f"ead_weighted_lgd.",
        }
        F.add("ead_weighted_risk_parameters", task_type="weighted_average", category="aggregation",
              difficulty="advanced", tables=["exposures"] + (["loans"] if dim != "rating" else [])
              + (["borrowers"] if dim in ("segment", "region") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-PDW-01"], grain=[dim], measures=cols_tail,
              must=[d, dim], ctx_tokens=[d], units="GBP / probability", currency_basis="GBP",
              tags=["non_additive", "weighted_average"],
              context=_ctx(as_of_date=d, definitions={"weighted PD": RULES["RSK-PDW-01"]["definition"]}),
              params={"as_of": d, "dim": dim, "performing_only": perf})


# ---------------------------------------------------------------------------- T5 ECL proxy
def _t_ecl(F: SpecFactory) -> None:
    params = [("2024-06-30", "segment"), ("2025-03-31", "product"), ("2023-09-30", "region"), ("2025-12-31", "rating"),
              ("2024-12-31", "product"), ("2023-12-31", "segment")]
    cols_tail = ["total_ead", "ecl_proxy", "coverage_ratio"]
    for d, dim in params:
        cols = [dim] + cols_tail
        join, dsrc, pmerge = _dim_join(dim)
        sql = f"""
SELECT {dsrc} AS {dim}, SUM(x.ead) AS total_ead, SUM(x.ead * x.pd * x.lgd) AS ecl_proxy,
       SUM(x.ead * x.pd * x.lgd) / SUM(x.ead) AS coverage_ratio
FROM exposures x{join}
WHERE x.reporting_date = '{d}'
GROUP BY {dsrc}"""
        pandas = f"""
x = exposures[exposures['reporting_date'] == pd.Timestamp('{d}')]
{pmerge}x = x.assign(ecl=x['ead'] * x['pd'] * x['lgd'])
g = x.groupby('{dim}', as_index=False).agg(total_ead=('ead', 'sum'), ecl_proxy=('ecl', 'sum'))
g['coverage_ratio'] = g['ecl_proxy'] / g['total_ead']
result = g[['{dim}', 'total_ead', 'ecl_proxy', 'coverage_ratio']]"""

        def oracle(t, d=d, dim=dim, cols=cols):
            loans, bors = _idx(t["loans"], "loan_id"), _idx(t["borrowers"], "borrower_id")
            g: dict[str, list[float]] = {}
            for e in t["exposures"]:
                if e["reporting_date"] != d:
                    continue
                v = g.setdefault(_dim_of(dim, e, loans, bors), [0.0, 0.0])
                v[0] += e["ead"]
                v[1] += ecl_proxy(e["ead"], e["pd"], e["lgd"])
            return frame(cols, [[k, a, b, b / a] for k, (a, b) in sorted(g.items())])
        intents = {
            "formal": f"Calculate the synthetic expected-loss proxy by {dim} at {d}: ecl_proxy = Σ(EAD × PD × LGD) over "
                      f"the exposures of that date (a teaching proxy, not IFRS 9), with total_ead = Σ EAD and "
                      f"coverage_ratio = ecl_proxy / total_ead. Return {dim}, total_ead, ecl_proxy, coverage_ratio.",
            "conversational": f"Roughly how much loss are we carrying by {dim} at {d}? Use the simple EAD × PD × LGD "
                              f"proxy per exposure, add it up, and show {dim}, total_ead, ecl_proxy and coverage_ratio "
                              f"(proxy divided by EAD).",
            "abbreviated": f"ECL proxy by {dim} @ {d}: Σ ead·pd·lgd; coverage = ecl/Σead. Cols: {dim}, total_ead, "
                           f"ecl_proxy, coverage_ratio.",
            "business_terminology": f"Expected-loss proxy (EAD × PD × LGD; illustrative, not an IFRS 9 ECL) by {dim} as "
                                    f"at {d}, with coverage of exposure: {dim}, total_ead, ecl_proxy, coverage_ratio.",
            "ambiguous": f"What is the expected-loss proxy and coverage by {dim} at the reporting date? Show {dim}, "
                         f"total_ead, ecl_proxy and coverage_ratio.",
            "compound": f"Filter exposures to {d}, compute EAD × PD × LGD per exposure, sum it and EAD per {dim}, then "
                        f"divide to get coverage_ratio: {dim}, total_ead, ecl_proxy, coverage_ratio.",
        }
        F.add("ecl_proxy_by_dimension", task_type="expected_loss_proxy", category="calculation",
              difficulty="intermediate", tables=["exposures"] + (["loans"] if dim != "rating" else [])
              + (["borrowers"] if dim in ("segment", "region") else []),
              sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-ECL-01"], grain=[dim], measures=cols_tail,
              must=[d, dim], ctx_tokens=[d], units="GBP / ratio", currency_basis="GBP", tags=["non_additive"],
              context=_ctx(as_of_date=d, definitions={"ecl proxy": RULES["RSK-ECL-01"]["definition"]}),
              params={"as_of": d, "dim": dim})


# --------------------------------------------------------------------- T6 rating migration matrix
def _t_migration(F: SpecFactory) -> None:
    params = [("2024-06-30", "2025-03-31", None, None), ("2023-12-31", "2024-12-31", None, None),
              ("2024-03-31", "2024-06-30", "segment", "retail"), ("2025-03-31", "2025-06-30", "product", "sme_term_loan"),
              ("2023-06-30", "2025-06-30", None, None), ("2024-09-30", "2025-09-30", "segment", "corporate")]
    cols = ["from_rating"] + list(RATINGS)
    for d1, d2, fk, fv in params:
        join = ""
        fw = ""
        if fk == "product":
            join, fw = "\nJOIN loans l ON l.loan_id = a.loan_id", f" AND l.product = '{fv}'"
        elif fk:
            join = "\nJOIN loans l ON l.loan_id = a.loan_id\nJOIN borrowers bo ON bo.borrower_id = l.borrower_id"
            fw = f" AND bo.{fk} = '{fv}'"
        sums = ",\n       ".join(f"SUM(CASE WHEN b.rating = '{r}' THEN 1 ELSE 0 END) AS \"{r}\"" for r in RATINGS)
        sql = f"""
SELECT a.rating AS from_rating,
       {sums}
FROM exposures a
JOIN exposures b ON b.loan_id = a.loan_id AND b.reporting_date = '{d2}'{join}
WHERE a.reporting_date = '{d1}'{fw}
GROUP BY a.rating"""
        pf = ""
        if fk == "product":
            pf = f"m = m.merge(loans[['loan_id', 'product']], on='loan_id')\nm = m[m['product'] == '{fv}']\n"
        elif fk:
            pf = ("m = m.merge(loans[['loan_id', 'borrower_id']], on='loan_id')"
                  f".merge(borrowers[['borrower_id', '{fk}']], on='borrower_id')\nm = m[m['{fk}'] == '{fv}']\n")
        pandas = f"""
a = exposures.loc[exposures['reporting_date'] == pd.Timestamp('{d1}'), ['loan_id', 'rating']]
b = exposures.loc[exposures['reporting_date'] == pd.Timestamp('{d2}'), ['loan_id', 'rating']]
m = a.merge(b, on='loan_id', suffixes=('_from', '_to'))
{pf}order = {list(RATINGS)!r}
mat = pd.crosstab(m['rating_from'], m['rating_to']).reindex(columns=order, fill_value=0)
mat = mat.reset_index().rename(columns={{'rating_from': 'from_rating'}})
mat.columns.name = None
result = mat[['from_rating'] + order]"""
        tables = ["exposures"] + (["loans"] if fk else []) + (["borrowers"] if fk == "segment" else [])

        def oracle(t, d1=d1, d2=d2, fk=fk, fv=fv):
            loans, bors = _idx(t["loans"], "loan_id"), _idx(t["borrowers"], "borrower_id")
            r1 = {e["loan_id"]: e["rating"] for e in t["exposures"] if e["reporting_date"] == d1}
            r2 = {e["loan_id"]: e["rating"] for e in t["exposures"] if e["reporting_date"] == d2}
            m: dict[str, dict[str, int]] = {}
            for lid, fr in r1.items():
                if lid not in r2:
                    continue
                if fk and _dim_of(fk, {"loan_id": lid}, loans, bors) != fv:
                    continue
                row = m.setdefault(fr, {r: 0 for r in RATINGS})
                row[r2[lid]] += 1
            return frame(cols, [[fr] + [m[fr][r] for r in RATINGS] for fr in sorted(m)])
        sel = f" for {fk} {fv}" if fk else ""
        clist = ", ".join(cols)
        intents = {
            "formal": f"Build the rating migration matrix{sel} from {d1} to {d2}: for loans with an exposure on both "
                      f"dates, count transitions from the {d1} rating (rows) to the {d2} rating (columns). Return one row "
                      f"per starting rating with columns {clist}, filling empty cells with 0.",
            "conversational": f"How did ratings move between {d1} and {d2}{sel}? Only loans that have an exposure at both "
                              f"dates count. I'd like a grid with a row per starting rating and a column per ending "
                              f"rating — columns {clist} — with zeros where nothing moved.",
            "abbreviated": f"Rating migration{sel} {d1}→{d2}, loans present at both dates; pivot counts. Cols: {clist} "
                           f"(0 if none).",
            "business_terminology": f"Prepare the transition matrix{sel} for {d1} to {d2} on the population rated at "
                                    f"both dates — opening grade by closing grade, facility counts, zero-filled — with "
                                    f"columns {clist}.",
            "compound": f"Pair each loan's exposure rating at {d1} with its rating at {d2} (inner match){sel}, count "
                        f"pairs per (from, to), and pivot the to-ratings into columns in scale order: {clist}.",
        }
        F.add("rating_migration_matrix", task_type="pivot_transition_matrix", category="reshaping",
              difficulty="advanced", tables=tables, sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-MIG-01"], grain=["from_rating"],
              measures=list(RATINGS), must=[d1, d2] + ([fv] if fv else []), units="count of loans",
              tags=["pivot", "defaults"], context=_ctx(definitions={"migration": RULES["RSK-MIG-01"]["definition"]}),
              params={"from": d1, "to": d2, "filter": [fk, fv]})


# ---------------------------------------------------------------------------------- T7 LTV bands
def _t_ltv(F: SpecFactory) -> None:
    params = [("2024-06-30", "A", None), ("2025-03-31", "B", "mortgage"), ("2023-12-31", "A", "auto_loan"),
              ("2024-06-30", "B", None), ("2025-09-30", "A", "sme_term_loan"), ("2024-12-31", "A", "mortgage")]
    cols = ["ltv_band", "loan_count", "total_balance"]
    for d, bands, prod in params:
        b = LTV_BANDS[bands]
        case = "CASE " + " ".join(f"WHEN ltv <= {hi} THEN '{lab}'" for lab, lo, hi in b[:-1]) + f" ELSE '{b[-1][0]}' END"
        pj = "\n  JOIN loans l ON l.loan_id = s.loan_id" if prod else ""
        pw = f" AND l.product = '{prod}'" if prod else ""
        sql = f"""
WITH cv AS (
  SELECT loan_id, SUM(valuation_amount) AS collateral_value
  FROM collateral
  WHERE valuation_date <= '{d}'
  GROUP BY loan_id
),
x AS (
  SELECT s.loan_id, s.outstanding_balance, s.outstanding_balance / cv.collateral_value AS ltv
  FROM loan_snapshots s
  JOIN cv ON cv.loan_id = s.loan_id{pj}
  WHERE s.reporting_date = '{d}' AND s.status <> 'closed' AND cv.collateral_value > 0{pw}
)
SELECT {case} AS ltv_band, COUNT(*) AS loan_count, SUM(outstanding_balance) AS total_balance
FROM x
GROUP BY {case}"""
        conds = ", ".join(f"x['ltv'] <= {hi}" for _, _, hi in b[:-1])
        labs = ", ".join(f"'{lab}'" for lab, _, _ in b[:-1])
        pf = (f"x = x.merge(loans[['loan_id', 'product']], on='loan_id')\nx = x[x['product'] == '{prod}']\n" if prod else "")
        pandas = f"""
import numpy as np
cv = collateral[collateral['valuation_date'] <= pd.Timestamp('{d}')]
cv = cv.groupby('loan_id', as_index=False).agg(collateral_value=('valuation_amount', 'sum'))
x = loan_snapshots[(loan_snapshots['reporting_date'] == pd.Timestamp('{d}')) & (loan_snapshots['status'] != 'closed')]
x = x.merge(cv, on='loan_id')
x = x[x['collateral_value'] > 0]
{pf}x = x.assign(ltv=x['outstanding_balance'] / x['collateral_value'])
x = x.assign(ltv_band=np.select([{conds}], [{labs}], default='{b[-1][0]}'))
result = x.groupby('ltv_band', as_index=False).agg(loan_count=('loan_id', 'count'),
                                                    total_balance=('outstanding_balance', 'sum'))"""

        def oracle(t, d=d, b=b, prod=prod):
            loans = _idx(t["loans"], "loan_id")
            cv: dict[str, float] = {}
            for c in t["collateral"]:
                if c["valuation_date"] <= d:
                    cv[c["loan_id"]] = cv.get(c["loan_id"], 0.0) + c["valuation_amount"]
            g: dict[str, list] = {}
            for s in t["loan_snapshots"]:
                if s["reporting_date"] != d or s["status"] == "closed" or cv.get(s["loan_id"], 0) <= 0:
                    continue
                if prod and loans[s["loan_id"]]["product"] != prod:
                    continue
                lab = band_label(s["outstanding_balance"] / cv[s["loan_id"]], b)
                v = g.setdefault(lab, [0, 0.0])
                v[0] += 1
                v[1] += s["outstanding_balance"]
            return frame(cols, [[k, *v] for k, v in sorted(g.items())])
        btxt = ", ".join(f"'{lab}' (" + (f"LTV <= {hi:g}" if lo is None else f"LTV > {lo:g}" if hi is None
                                          else f"{lo:g} < LTV <= {hi:g}") + ")" for lab, lo, hi in b)
        ptxt = f" {prod}" if prod else ""
        intents = {
            "formal": f"Band the open secured{ptxt} loans at {d} by loan-to-value, where LTV = outstanding_balance / sum "
                      f"of the loan's collateral valuation_amount with valuation_date on or before {d} (loans without "
                      f"such collateral are excluded). Bands: {btxt}. Return ltv_band, loan_count, total_balance for "
                      f"non-empty bands.",
            "conversational": f"Can you split our open secured{ptxt} loans at {d} into LTV bands — {btxt}? LTV is the "
                              f"balance divided by the total collateral value known on or before {d}; unsecured loans "
                              f"are left out. Show ltv_band, loan_count, total_balance.",
            "abbreviated": f"LTV bands @ {d}{', ' + prod if prod else ''}: ltv = bal / Σ collateral (valuation_date <= {d}); "
                           f"open, secured only; {btxt}. Cols: ltv_band, loan_count, total_balance.",
            "business_terminology": f"LTV distribution of the secured{ptxt} book as at {d} (indexed to valuations on or "
                                    f"before the reporting date; unsecured exposures out of scope), bands {btxt}: "
                                    f"ltv_band, loan_count, total_balance.",
            "ambiguous": f"Show the LTV profile of the secured{ptxt} book at the reporting date using bands {btxt}: "
                         f"ltv_band, loan_count, total_balance.",
            "compound": f"Sum each loan's collateral valued on or before {d}, join to open{ptxt} loan snapshots at {d}, "
                        f"divide balance by collateral value, assign the band ({btxt}) and aggregate: ltv_band, "
                        f"loan_count, total_balance.",
        }
        F.add("ltv_band_distribution", task_type="ratio_banding", category="aggregation", difficulty="intermediate",
              tables=["loan_snapshots", "collateral"] + (["loans"] if prod else []), sql=sql, pandas=pandas,
              oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["RSK-LTV-01"], grain=["ltv_band"], measures=["loan_count", "total_balance"],
              must=[d] + ([prod] if prod else []), ctx_tokens=[d], units="GBP", currency_basis="GBP",
              tags=["financial_edge_case", "boundary_ratio", "non_additive"],
              context=_ctx(as_of_date=d, ltv_bands=btxt, definitions={"LTV": RULES["RSK-LTV-01"]["definition"]}),
              params={"as_of": d, "bands": bands, "product": prod})


# ------------------------------------------------------------------- T8 DPD from schedule/payments
def _t_dpd_calc(F: SpecFactory) -> None:
    params = [("2024-06-30", "personal_loan"), ("2025-03-31", "sme_term_loan"), ("2023-12-31", "mortgage"),
              ("2024-06-30", "sme_term_loan"), ("2025-09-30", "auto_loan"), ("2025-03-31", "personal_loan"),
              ("2024-12-31", "corporate_term_loan")]
    cols = ["loan_id", "oldest_unpaid_due_date", "days_past_due"]
    for d, prod in params:
        sql = f"""
WITH paid AS (
  SELECT loan_id, SUM(amount) AS paid_to_date
  FROM payments
  WHERE payment_date <= '{d}'
  GROUP BY loan_id
),
cum AS (
  SELECT s.loan_id, s.installment_no, s.due_date,
         SUM(s.amount_due) OVER (PARTITION BY s.loan_id ORDER BY s.installment_no) AS cum_due
  FROM repayment_schedule s
  JOIN loans l ON l.loan_id = s.loan_id
  WHERE s.due_date <= '{d}' AND l.product = '{prod}'
),
unpaid AS (
  SELECT c.loan_id, MIN(c.due_date) AS oldest_unpaid_due_date
  FROM cum c
  LEFT JOIN paid p ON p.loan_id = c.loan_id
  WHERE c.cum_due - COALESCE(p.paid_to_date, 0) > 0.005
  GROUP BY c.loan_id
)
SELECT loan_id, oldest_unpaid_due_date,
       CAST(julianday('{d}') - julianday(oldest_unpaid_due_date) AS INTEGER) AS days_past_due
FROM unpaid
WHERE julianday('{d}') - julianday(oldest_unpaid_due_date) > 0"""
        pandas = f"""
D = pd.Timestamp('{d}')
paid = payments[payments['payment_date'] <= D].groupby('loan_id', as_index=False).agg(paid_to_date=('amount', 'sum'))
s = repayment_schedule.merge(loans[['loan_id', 'product']], on='loan_id')
s = s[(s['due_date'] <= D) & (s['product'] == '{prod}')].sort_values(['loan_id', 'installment_no']).copy()
s['cum_due'] = s.groupby('loan_id')['amount_due'].cumsum()
s = s.merge(paid, on='loan_id', how='left')
s['paid_to_date'] = s['paid_to_date'].fillna(0.0)
unpaid = s[s['cum_due'] - s['paid_to_date'] > 0.005]
u = unpaid.groupby('loan_id', as_index=False).agg(oldest_unpaid_due_date=('due_date', 'min'))
u['days_past_due'] = (D - u['oldest_unpaid_due_date']).dt.days
result = u.loc[u['days_past_due'] > 0, ['loan_id', 'oldest_unpaid_due_date', 'days_past_due']]"""

        def oracle(t, d=d, prod=prod):
            loans = _idx(t["loans"], "loan_id")
            inst: dict[str, list] = {}
            for s in t["repayment_schedule"]:
                inst.setdefault(s["loan_id"], []).append((s["installment_no"], s["due_date"], s["amount_due"]))
            pays: dict[str, list] = {}
            for p in t["payments"]:
                pays.setdefault(p["loan_id"], []).append((p["payment_date"], p["amount"]))
            rows = []
            for lid, ins in sorted(inst.items()):
                if loans[lid]["product"] != prod:
                    continue
                dpd, due = dpd_as_of(ins, pays.get(lid, []), d)
                if dpd > 0:
                    rows.append([lid, due, dpd])
            return frame(cols, rows)
        intents = {
            "formal": f"Derive days past due at {d} for {prod} loans from the repayment schedule and payments: apply "
                      f"cumulative payments received on or before {d} to installments in installment order; the oldest "
                      f"installment due on or before {d} whose cumulative amount_due exceeds cumulative payments by more "
                      f"than 0.005 is the oldest unpaid one, and days_past_due = {d} minus its due date. Return loan_id, "
                      f"oldest_unpaid_due_date, days_past_due for loans with days_past_due above 0.",
            "conversational": f"Work out arrears for the {prod} loans as at {d} straight from the schedule and the "
                              f"payments received by then (payments pay off installments oldest first; ignore "
                              f"differences of 0.005 or less). Which loans are behind, since which due date, and by how "
                              f"many days? Columns: loan_id, oldest_unpaid_due_date, days_past_due.",
            "abbreviated": f"DPD calc @ {d}, product {prod}: cum amount_due (by installment_no, due <= {d}) − Σ payments "
                           f"<= {d} > 0.005 → oldest unpaid due_date; dpd = {d} − that date; dpd > 0 only. Cols: "
                           f"loan_id, oldest_unpaid_due_date, days_past_due.",
            "business_terminology": f"Recompute contractual arrears for the {prod} portfolio at {d} on a "
                                    f"cumulative-allocation basis (receipts to date applied to the oldest instalments "
                                    f"first, 0.005 tolerance): report loan_id, oldest_unpaid_due_date and days_past_due "
                                    f"for delinquent facilities.",
            "compound": f"Sum payments up to {d} per loan; compute the running total of amount_due by installment_no for "
                        f"{prod} installments due on or before {d}; keep installments where the running total exceeds "
                        f"payments by more than 0.005; take the earliest due date per loan and the day difference to "
                        f"{d}; output loan_id, oldest_unpaid_due_date, days_past_due where it is positive.",
        }
        F.add("dpd_from_schedule", task_type="cumulative_allocation", category="calculation", difficulty="advanced",
              tables=["repayment_schedule", "payments", "loans"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-DPD-01"],
              grain=["loan_id"], measures=["days_past_due"], must=[d, prod, "0.005"],
              tags=["financial_edge_case", "boundary_dpd", "partial_payments", "window_function"],
              context=_ctx(as_of_date=d, definitions={"DPD": RULES["RSK-DPD-01"]["definition"]}),
              params={"as_of": d, "product": prod})


# ----------------------------------------------------------------------- T9 chronology checks
_CHR = {
    "originated_before_onboarding": (
        "loans whose origination_date is before the borrower's onboarding_date",
        "SELECT l.loan_id, 'originated_before_onboarding' AS issue FROM loans l "
        "JOIN borrowers b ON b.borrower_id = l.borrower_id WHERE l.origination_date < b.onboarding_date",
        "m = loans.merge(borrowers[['borrower_id', 'onboarding_date']], on='borrower_id')\n"
        "parts.append(m.loc[m['origination_date'] < m['onboarding_date'], ['loan_id']].assign(issue='originated_before_onboarding'))"),
    "maturity_not_after_origination": (
        "loans whose maturity_date is on or before origination_date",
        "SELECT loan_id, 'maturity_not_after_origination' FROM loans WHERE maturity_date <= origination_date",
        "parts.append(loans.loc[loans['maturity_date'] <= loans['origination_date'], ['loan_id']]"
        ".assign(issue='maturity_not_after_origination'))"),
    "payment_before_origination": (
        "loans with at least one payment dated before origination_date (one row per loan)",
        "SELECT DISTINCT p.loan_id, 'payment_before_origination' FROM payments p "
        "JOIN loans l ON l.loan_id = p.loan_id WHERE p.payment_date < l.origination_date",
        "pm = payments.merge(loans[['loan_id', 'origination_date']], on='loan_id')\n"
        "parts.append(pm.loc[pm['payment_date'] < pm['origination_date'], ['loan_id']].drop_duplicates()"
        ".assign(issue='payment_before_origination'))"),
}


def _t_chronology(F: SpecFactory) -> None:
    sets = [list(_CHR), ["originated_before_onboarding"], ["maturity_not_after_origination", "payment_before_origination"],
            ["originated_before_onboarding", "payment_before_origination"], ["payment_before_origination"]]
    cols = ["loan_id", "issue"]
    for checks in sets:
        sql = "\nUNION ALL\n".join(_CHR[c][1] for c in checks)
        pandas = "parts = []\n" + "\n".join(_CHR[c][2] for c in checks) + \
            "\nresult = pd.concat(parts, ignore_index=True)[['loan_id', 'issue']]"
        tables = ["loans"] + (["borrowers"] if "originated_before_onboarding" in checks else []) + \
            (["payments"] if "payment_before_origination" in checks else [])

        def oracle(t, checks=checks):
            bors = _idx(t["borrowers"], "borrower_id")
            loans = _idx(t["loans"], "loan_id")
            rows = []
            if "originated_before_onboarding" in checks:
                rows += [[ln["loan_id"], "originated_before_onboarding"] for ln in t["loans"]
                         if ln["origination_date"] < bors[ln["borrower_id"]]["onboarding_date"]]
            if "maturity_not_after_origination" in checks:
                rows += [[ln["loan_id"], "maturity_not_after_origination"] for ln in t["loans"]
                         if ln["maturity_date"] <= ln["origination_date"]]
            if "payment_before_origination" in checks:
                bad = sorted({p["loan_id"] for p in t["payments"]
                              if p["payment_date"] < loans[p["loan_id"]]["origination_date"]})
                rows += [[lid, "payment_before_origination"] for lid in bad]
            return frame(cols, rows)
        listing = "; ".join(f"{c} = {_CHR[c][0]}" for c in checks)
        intents = {
            "formal": f"Check loan chronology and return one row per failing loan and check as loan_id, issue, where "
                      f"issue is the check name: {listing}.",
            "conversational": f"Find loans with impossible dates. Run these checks — {listing} — and list loan_id with "
                              f"the issue name for each failure.",
            "abbreviated": f"Chronology QA ({', '.join(checks)}): {listing}. Cols: loan_id, issue.",
            "business_terminology": f"Lifecycle-date integrity review of the loan book: {listing}. Report exceptions as "
                                    f"loan_id and issue (the failed check's name).",
            "compound": f"Evaluate each check separately ({listing}), label failures with the check name, and stack them "
                        f"into loan_id, issue.",
        }
        F.add("loan_chronology_check", task_type="date_integrity", category="validation", difficulty="basic",
              tables=tables, sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "quality"), rules=["RSK-CHR-01"], grain=["loan_id", "issue"],
              measures=[], must=checks, tags=["financial_edge_case", "chronology"],
              context=_ctx(definitions={"chronology": RULES["RSK-CHR-01"]["definition"]}), params={"checks": checks})


# ------------------------------------------------------------------------- T10 top borrowers by EAD
def _t_top_borrowers(F: SpecFactory) -> None:
    params = [(5, "2024-06-30", None), (3, "2025-03-31", "sme"), (10, "2023-12-31", None), (4, "2024-12-31", "retail"),
              (3, "2025-09-30", "corporate"), (6, "2025-06-30", None)]
    cols = ["borrower_id", "segment", "loan_count", "total_ead"]
    for n, d, seg in params:
        sw = f" AND b.segment = '{seg}'" if seg else ""
        sql = f"""
SELECT b.borrower_id, b.segment, COUNT(*) AS loan_count, SUM(e.ead) AS total_ead
FROM exposures e
JOIN loans l ON l.loan_id = e.loan_id
JOIN borrowers b ON b.borrower_id = l.borrower_id
WHERE e.reporting_date = '{d}'{sw}
GROUP BY b.borrower_id, b.segment
ORDER BY total_ead DESC, b.borrower_id ASC
LIMIT {n}"""
        ps = f"\nx = x[x['segment'] == '{seg}']" if seg else ""
        pandas = f"""
x = exposures[exposures['reporting_date'] == pd.Timestamp('{d}')]
x = x.merge(loans[['loan_id', 'borrower_id']], on='loan_id').merge(borrowers[['borrower_id', 'segment']], on='borrower_id'){ps}
g = x.groupby(['borrower_id', 'segment'], as_index=False).agg(loan_count=('loan_id', 'count'), total_ead=('ead', 'sum'))
result = g.sort_values(['total_ead', 'borrower_id'], ascending=[False, True]).head({n})"""

        def oracle(t, n=n, d=d, seg=seg):
            loans, bors = _idx(t["loans"], "loan_id"), _idx(t["borrowers"], "borrower_id")
            g: dict[str, list] = {}
            for e in t["exposures"]:
                if e["reporting_date"] != d:
                    continue
                b = bors[loans[e["loan_id"]]["borrower_id"]]
                if seg and b["segment"] != seg:
                    continue
                v = g.setdefault(b["borrower_id"], [b["segment"], 0, 0.0])
                v[1] += 1
                v[2] += e["ead"]
            ranked = sorted(g.items(), key=lambda kv: (-kv[1][2], kv[0]))[:n]
            return frame(cols, [[k, *v] for k, v in ranked])
        stxt = f" {seg}" if seg else ""
        intents = {
            "formal": f"List the top {n}{stxt} borrowers by total EAD at reporting date {d} (summing EAD over each "
                      f"borrower's exposures on that date). Return borrower_id, segment, loan_count, total_ead sorted by "
                      f"total_ead descending, breaking ties by borrower_id ascending.",
            "conversational": f"Who are our {n} biggest{stxt} borrowers by EAD at {d}? Add up EAD across each borrower's "
                              f"loans, sort descending (lower borrower_id first on a tie) and show borrower_id, segment, "
                              f"loan_count, total_ead.",
            "abbreviated": f"Top {n}{stxt} borrowers @ {d} by Σ ead; ORDER BY total_ead descending, borrower_id "
                           f"ascending. Cols: borrower_id, segment, loan_count, total_ead.",
            "business_terminology": f"Single-name concentration: top {n}{stxt} obligors by aggregate EAD as at {d}, "
                                    f"descending with borrower_id as tie-breaker — borrower_id, segment, loan_count, "
                                    f"total_ead.",
            "ambiguous": f"Show the top {n}{stxt} obligor concentrations by EAD at the reporting date, descending: "
                         f"borrower_id, segment, loan_count, total_ead.",
            "compound": f"Join {d} exposures to loans and borrowers{', keep the ' + seg + ' segment' if seg else ''}, sum "
                        f"EAD and count loans per borrower, order by total_ead descending then borrower_id ascending, "
                        f"and keep {n} rows: borrower_id, segment, loan_count, total_ead.",
        }
        F.add("top_borrowers_by_ead", task_type="ranking_top_n", category="aggregation", difficulty="basic",
              tables=["exposures", "loans", "borrowers"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["RSK-RANK-01"], grain=["borrower_id"],
              measures=["loan_count", "total_ead"], must=[str(n), d, "descending"] + ([seg] if seg else []),
              ctx_tokens=[d], units="GBP", currency_basis="GBP", order_matters=True,
              tags=["financial_edge_case", "ties", "ranking", "semi_additive"],
              context=_ctx(as_of_date=d, definitions={"ranking": RULES["RSK-RANK-01"]["definition"]}),
              params={"n": n, "as_of": d, "segment": seg})


TEMPLATE_BUILDERS = (_t_status, _t_buckets, _t_npl, _t_weighted_pd, _t_ecl, _t_migration, _t_ltv, _t_dpd_calc,
                     _t_chronology, _t_top_borrowers)
_APPLIES = {
    "RSK-DPD-01": ["dpd_bucket_distribution", "npl_ratio", "dpd_from_schedule"],
    "RSK-STAT-01": ["loan_status_consistency"], "RSK-BKT-01": ["dpd_bucket_distribution"], "RSK-NPL-01": ["npl_ratio"],
    "RSK-PDW-01": ["ead_weighted_risk_parameters"], "RSK-ECL-01": ["ecl_proxy_by_dimension"],
    "RSK-MIG-01": ["rating_migration_matrix"], "RSK-LTV-01": ["ltv_band_distribution"],
    "RSK-CHR-01": ["loan_chronology_check"], "RSK-RANK-01": ["top_borrowers_by_ead"],
}
for _rid, _tpls in _APPLIES.items():
    RULES[_rid]["applies_to"] = [f"syn.{DB_ID}.{x}" for x in _tpls]


def build_specs(fixtures: dict[str, Fixture], rng: random.Random) -> list:
    F = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, fixtures)
    for b in TEMPLATE_BUILDERS:
        b(F)
    return F.specs
