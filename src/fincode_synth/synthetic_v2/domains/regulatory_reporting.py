"""Synthetic v2 database ``regulatory_reporting`` (domain: regulatory).

Legal entities (one-level groups: a parent and its direct subsidiaries) report a catalogue of
prudential metrics at month-ends (monthly metrics) and quarter-ends (quarterly metrics) from
2023-01-31 to 2025-12-31. Every metric has a **direction** (minimum, maximum or none) and limits /
early-warning thresholds are **effective-dated** (an illustrative tightening of the CET1 and
leverage minima from 2025-01-01). Observations are versioned: restatements add a higher version and
the latest version wins. Ratios are stored together with their components (CET1 ratio = CET1 capital
/ RWA x 100 …) so they can be recomputed and aggregated as ratios of sums. Large exposures are held
by counterparty and connected group; return obligations carry due dates and submissions carry
submission dates (resubmissions never cure lateness).

All limits, thresholds and metric definitions are **illustrative teaching values loosely modelled
on common prudential metrics; they are not jurisdiction-specific requirements or advice.**
Amounts are GBP millions.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

from ...tasks.fixtures import Fixture, Table
from ._bank_risk_common import (
    D, UK_BANK_HOLIDAYS, SpecFactory, breach, breach_amount, col, frame, headroom_pct, iso, money, month_ends,
    next_business_day, rag_status, submission_timeliness,
)

DB_ID = "regulatory_reporting"
DOMAIN = "regulatory"
DBCODE = "REGR"
MONTH_ENDS = tuple(iso(d) for d in month_ends(date(2023, 1, 1), date(2025, 12, 31)))
QUARTER_ENDS = tuple(d for d in MONTH_ENDS if int(d[5:7]) % 3 == 0)
EXTRACT = "2026-02-28"
UNITS = ("percent", "ratio", "count", "GBP_million")
DIRECTIONS = ("minimum", "maximum", "none")
ENTITY_TYPES = ("parent_holding", "bank", "investment_firm")
COUNTRIES = ("GB", "IE", "DE", "NL", "LU", "FR")
RETURNS = {"COREP_CA": ("quarterly", 42), "COREP_LE": ("quarterly", 42), "LIQ_NSFR": ("quarterly", 42),
           "LIQ_LCR": ("monthly", 15)}
SUBMISSION_TYPES = ("original", "resubmission")

# (code, name, unit, direction, frequency, numerator, denominator) – components first (self-FK order)
METRICS = (
    ("CET1_CAPITAL", "Common Equity Tier 1 capital", "GBP_million", "none", "quarterly", None, None),
    ("T1_CAPITAL", "Tier 1 capital", "GBP_million", "none", "quarterly", None, None),
    ("TOTAL_CAPITAL", "Total own funds", "GBP_million", "none", "quarterly", None, None),
    ("RWA", "Risk-weighted assets", "GBP_million", "none", "quarterly", None, None),
    ("LEV_EXPOSURE", "Leverage exposure measure", "GBP_million", "none", "quarterly", None, None),
    ("HQLA", "High-quality liquid assets", "GBP_million", "none", "monthly", None, None),
    ("NET_OUTFLOWS", "30-day net cash outflows", "GBP_million", "none", "monthly", None, None),
    ("CET1_RATIO", "CET1 ratio = CET1_CAPITAL / RWA x 100", "percent", "minimum", "quarterly", "CET1_CAPITAL", "RWA"),
    ("T1_RATIO", "Tier 1 ratio = T1_CAPITAL / RWA x 100", "percent", "minimum", "quarterly", "T1_CAPITAL", "RWA"),
    ("TC_RATIO", "Total capital ratio = TOTAL_CAPITAL / RWA x 100", "percent", "minimum", "quarterly",
     "TOTAL_CAPITAL", "RWA"),
    ("LEV_RATIO", "Leverage ratio = T1_CAPITAL / LEV_EXPOSURE x 100", "percent", "minimum", "quarterly",
     "T1_CAPITAL", "LEV_EXPOSURE"),
    ("LCR", "Liquidity coverage ratio = HQLA / NET_OUTFLOWS x 100", "percent", "minimum", "monthly", "HQLA",
     "NET_OUTFLOWS"),
    ("NSFR", "Net stable funding ratio", "percent", "minimum", "quarterly", None, None),
    ("LE_MAX_PCT", "Largest connected-group exposure as % of T1_CAPITAL", "percent", "maximum", "quarterly", None,
     None),
    ("LTD_RATIO", "Loan-to-deposit ratio", "ratio", "maximum", "monthly", None, None),
    ("LATE_TXN_REPORTS", "Transaction reports filed late in the month", "count", "maximum", "monthly", None, None),
)
METRIC = {m[0]: m for m in METRICS}
RATIO_DEF = {m[0]: (m[5], m[6]) for m in METRICS if m[5]}
# (metric, effective_from, effective_to, limit, warning) – illustrative, tightened from 2025-01-01
LIMITS = (
    ("CET1_RATIO", "2023-01-01", "2024-12-31", 7.0, 8.5), ("CET1_RATIO", "2025-01-01", None, 7.5, 9.0),
    ("T1_RATIO", "2023-01-01", None, 8.5, 10.0), ("TC_RATIO", "2023-01-01", None, 10.5, 12.0),
    ("LEV_RATIO", "2023-01-01", "2024-12-31", 3.25, 3.75), ("LEV_RATIO", "2025-01-01", None, 3.5, 4.0),
    ("LCR", "2023-01-01", None, 100.0, 110.0), ("NSFR", "2023-01-01", None, 100.0, 105.0),
    ("LE_MAX_PCT", "2023-01-01", None, 25.0, 20.0), ("LTD_RATIO", "2023-01-01", None, 1.2, 1.1),
    ("LATE_TXN_REPORTS", "2023-01-01", None, 50.0, 25.0),
)
CAPITAL = ["CET1_RATIO", "T1_RATIO", "TC_RATIO", "LEV_RATIO"]
LIQUIDITY = ["LCR", "NSFR", "LTD_RATIO"]
MONTHLY_ONLY = ["LCR", "LTD_RATIO", "LATE_TXN_REPORTS"]
GROUP_NAMES = ("GRP_ATLAS", "GRP_BOREAL", "GRP_CEDAR", "GRP_DELTA", "GRP_EMBER", "GRP_FJORD", "GRP_GALE",
               "GRP_HARBOR", "GRP_IONA", "GRP_JUNIPER")

RULES: dict[str, dict[str, Any]] = {
    "REG-VER-01": {"term": "Latest observation version", "definition": "observations are versioned per (entity_id, "
                   "metric_code, reporting_date); restatements add a higher version; every calculation uses only the "
                   "row with the highest version (latest wins).", "applies_to": [], "notes": "Earlier versions are "
                   "kept for audit (see the restatement template)."},
    "REG-LIM-01": {"term": "Effective-dated limits", "definition": "the limit and early-warning threshold applied to "
                   "an observation are those of the metric_limits row with effective_from <= reporting_date and "
                   "(effective_to IS NULL or reporting_date <= effective_to).", "applies_to": [],
                   "notes": "Illustrative values; CET1 and leverage minima tighten from 2025-01-01."},
    "REG-BRCH-01": {"term": "Limit breach by direction", "definition": "direction minimum: breach when value < "
                    "limit_value; direction maximum: breach when value > limit_value; a value exactly at the limit "
                    "is compliant; direction none (components) never breaches. breach_amount = limit - value "
                    "(minimum) or value - limit (maximum), in the metric's unit.", "applies_to": [], "notes": ""},
    "REG-RAG-01": {"term": "RAG status", "definition": "RED = breach (REG-BRCH-01); AMBER = compliant but beyond the "
                   "early-warning threshold (minimum: value < warning_threshold; maximum: value > "
                   "warning_threshold); GREEN otherwise (a value exactly at the warning threshold is GREEN).",
                   "applies_to": [], "notes": ""},
    "REG-HDRM-01": {"term": "Headroom", "definition": "headroom_pct = (value - limit) / limit x 100 for minimum "
                    "metrics and (limit - value) / limit x 100 for maximum metrics; negative = breach; the worst "
                    "metric is the one with the lowest headroom_pct, ties broken by metric_code ascending.",
                    "applies_to": [], "notes": "Relative headroom makes metrics with different units comparable."},
    "REG-RAT-01": {"term": "Ratio from components", "definition": "ratio = numerator_metric x 100 / "
                   "denominator_metric (metric_catalogue), e.g. CET1_RATIO = CET1_CAPITAL x 100 / RWA; a group ratio "
                   "is SUM(numerators) x 100 / SUM(denominators) over the group's entities that report both "
                   "components (ratio of sums, never an average of entity ratios; no intra-group eliminations – "
                   "illustrative). A reported ratio is inconsistent when it differs from the recomputed ratio by "
                   "more than 0.01 percentage points.", "applies_to": [], "notes": "Group = parent_entity_id, or the "
                   "entity itself when it has no parent (one-level hierarchy)."},
    "REG-LE-01": {"term": "Large exposure", "definition": "exposure to a connected counterparty_group = SUM("
                  "exposure_amount) of its counterparties at the reporting date; pct_of_tier1 = group exposure x 100 "
                  "/ T1_CAPITAL of the entity at that date; breach when > 25, warning when > 20 and <= 25, "
                  "within_limit otherwise.", "applies_to": [], "notes": "Exactly 25% is compliant (warning)."},
    "REG-SUB-01": {"term": "Submission timeliness", "definition": "obligations (return_schedule) whose due_date is "
                   "strictly before the as-of date are assessed on the earliest submission with submitted_date <= "
                   "as-of date: on_time if on or before due_date (days_late 0), late otherwise (days_late = "
                   "submitted - due), missing if none (days_late = as-of - due). Resubmissions never cure "
                   "lateness.", "applies_to": [], "notes": "Due dates roll forward to the next business day."},
    "REG-CHG-01": {"term": "Period-over-period change", "definition": "change = current value - prior value of "
                   "the same entity and metric (latest versions), in the metric's unit (percentage points for "
                   "percent metrics); entities lacking either value are excluded.", "applies_to": [], "notes": ""},
    "REG-FREQ-01": {"term": "Expected observations", "definition": "at a month-end d every entity with "
                    "reporting_start_date <= d and (reporting_end_date IS NULL or d <= reporting_end_date) must "
                    "report every monthly metric, and at quarter-ends also every quarterly metric; an expected "
                    "observation is missing when there is no row (not_reported) or the latest version has a NULL "
                    "value (null_value).", "applies_to": [], "notes": ""},
    "REG-DQ-01": {"term": "Observation data-quality checks", "definition": "null_value: value IS NULL; "
                  "unknown_metric: metric_code not in metric_catalogue; unknown_entity: entity_id not in "
                  "legal_entities (case-sensitive); negative_value: value < 0 (no catalogue metric can be "
                  "negative); recorded_before_period_end: recorded_date < reporting_date. One row per failing "
                  "observation version and check.", "applies_to": [], "notes": "A recorded_date equal to the "
                  "reporting_date is valid."},
}


# ===================================================================================== schema
def _schema() -> dict[str, list]:
    return {
        "legal_entities": [
            col("entity_id", "text", "legal entity identifier", pk=True),
            col("entity_name", "text", "legal name"),
            col("entity_type", "text", "entity type", allowed=ENTITY_TYPES),
            col("parent_entity_id", "text", "direct parent (NULL for a group parent)", nullable=True,
                fk="legal_entities.entity_id"),
            col("country", "text", "country of incorporation (ISO 3166 alpha-2)", allowed=COUNTRIES),
            col("reporting_start_date", "date", "first month-end the entity reports"),
            col("reporting_end_date", "date", "last month-end the entity reports (NULL = still reporting)",
                nullable=True),
        ],
        "metric_catalogue": [
            col("metric_code", "text", "metric code", pk=True),
            col("metric_name", "text", "metric name and definition"),
            col("unit", "text", "unit of the metric", allowed=UNITS),
            col("direction", "text", "minimum = must stay at or above the limit; maximum = at or below; none = "
                "component without a limit", allowed=DIRECTIONS),
            col("frequency", "text", "reporting frequency", allowed=("monthly", "quarterly")),
            col("numerator_metric", "text", "component used as numerator (ratios only)", nullable=True,
                fk="metric_catalogue.metric_code"),
            col("denominator_metric", "text", "component used as denominator (ratios only)", nullable=True,
                fk="metric_catalogue.metric_code"),
        ],
        "metric_limits": [
            col("metric_code", "text", "metric", fk="metric_catalogue.metric_code"),
            col("effective_from", "date", "first reporting date the limit applies to"),
            col("effective_to", "date", "last reporting date the limit applies to (NULL = open-ended)", nullable=True),
            col("limit_value", "decimal", "regulatory limit in the metric's unit (illustrative)", unit="metric unit",
                add="non_additive"),
            col("warning_threshold", "decimal", "internal early-warning threshold in the metric's unit",
                unit="metric unit", add="non_additive"),
        ],
        "observations": [
            col("entity_id", "text", "reporting entity", fk="legal_entities.entity_id"),
            col("metric_code", "text", "metric", fk="metric_catalogue.metric_code"),
            col("reporting_date", "date", "month-end the value refers to"),
            col("version", "integer", "1 = original; higher = restatement (latest wins)", add="identifier"),
            col("value", "decimal", "reported value in the metric's unit (ratios and counts are non-additive)",
                unit="metric unit", nullable=True, add="non_additive"),
            col("recorded_date", "date", "date the version was recorded"),
        ],
        "large_exposures": [
            col("exposure_id", "text", "exposure line identifier", pk=True),
            col("entity_id", "text", "reporting entity", fk="legal_entities.entity_id"),
            col("reporting_date", "date", "quarter-end"),
            col("counterparty_id", "text", "counterparty"),
            col("counterparty_group", "text", "group of connected counterparties"),
            col("exposure_amount", "decimal", "exposure value", unit="GBP_million", add="semi_additive"),
        ],
        "return_schedule": [
            col("entity_id", "text", "obliged entity", fk="legal_entities.entity_id"),
            col("return_code", "text", "regulatory return", allowed=tuple(RETURNS)),
            col("reporting_date", "date", "period end the return covers"),
            col("due_date", "date", "submission deadline (rolled to the next business day)"),
        ],
        "submissions": [
            col("submission_id", "text", "submission identifier", pk=True),
            col("entity_id", "text", "submitting entity", fk="legal_entities.entity_id"),
            col("return_code", "text", "regulatory return", allowed=tuple(RETURNS)),
            col("reporting_date", "date", "period end the return covers"),
            col("submitted_date", "date", "date received by the regulator"),
            col("submission_type", "text", "original or resubmission", allowed=SUBMISSION_TYPES),
        ],
    }


TABLE_DESC = {
    "legal_entities": "Legal entities and their one-level group structure.",
    "metric_catalogue": "Metric catalogue with unit, direction and ratio components.",
    "metric_limits": "Effective-dated illustrative limits and early-warning thresholds.",
    "observations": "Versioned metric observations (latest version wins).",
    "large_exposures": "Quarter-end exposures to counterparties grouped into connected groups.",
    "return_schedule": "Return obligations with due dates.",
    "submissions": "Return submissions received (originals and resubmissions).",
}
PK = {"metric_limits": ("metric_code", "effective_from"),
      "observations": ("entity_id", "metric_code", "reporting_date", "version"),
      "return_schedule": ("entity_id", "return_code", "reporting_date")}


def _fixture(fid: str, kind: str, data: dict[str, list[dict]], desc: str) -> Fixture:
    sch = _schema()
    tables = {n: Table(n, sch[n], data[n], TABLE_DESC[n], primary_key=PK.get(n)) for n in sch}
    return Fixture(fid, tables, desc, kind=kind,
                   business_context={"amount_unit": "GBP_million", "limits": "illustrative, not jurisdiction-specific"})


# ================================================================================== generator
ENTITIES_A = (
    ("LE01", "Albion Holdings plc", "parent_holding", None, "GB", "2023-01-31", None),
    ("LE04", "Nordzee Bank N.V.", "bank", None, "NL", "2023-01-31", None),
    ("LE02", "Albion Bank Ireland DAC", "bank", "LE01", "IE", "2023-01-31", None),
    ("LE03", "Albion Securities GmbH", "investment_firm", "LE01", "DE", "2023-01-31", None),
    ("LE05", "Nordzee Lux S.A.", "bank", "LE04", "LU", "2024-09-30", None),
    ("LE06", "Albion Capital SAS", "investment_firm", "LE01", "FR", "2023-01-31", "2025-06-30"),
)
ENTITIES_B = (
    ("LE01", "Albion Holdings plc", "parent_holding", None, "GB", "2023-01-31", None),
    ("LE04", "Nordzee Bank N.V.", "bank", None, "NL", "2023-01-31", None),
    ("LE02", "Albion Bank Ireland DAC", "bank", "LE01", "IE", "2023-01-31", None),
    ("LE03", "Albion Securities GmbH", "investment_firm", "LE01", "DE", "2023-01-31", None),
    ("LE07", "Nordzee Leasing B.V.", "bank", "LE04", "NL", "2024-03-31", "2025-03-31"),
)
ENTITIES_Q = ENTITIES_A[:4]


def _entities(spec: tuple) -> list[dict]:
    keys = ("entity_id", "entity_name", "entity_type", "parent_entity_id", "country", "reporting_start_date",
            "reporting_end_date")
    return [dict(zip(keys, e)) for e in spec]


def _active(ent: dict, d: str) -> bool:
    return ent["reporting_start_date"] <= d and (ent["reporting_end_date"] is None or d <= ent["reporting_end_date"])


def _simulate(rng: random.Random, ents: list[dict], stressed: set[str]) -> tuple[dict, dict]:
    vals: dict[tuple[str, str, str], float | None] = {}
    le: dict[tuple[str, str], list[tuple[str, str, float]]] = {}
    cp_no = 0
    for ent in ents:
        e, st = ent["entity_id"], ent["entity_id"] in stressed
        rwa = rng.uniform(3000, 25000)
        cet1_base = rng.uniform(7.8, 9.2) if st else rng.uniform(11.0, 16.0)
        cet1_t = cet1_base
        lcr_base = rng.uniform(104, 118) if st else rng.uniform(125, 190)
        nsfr_base = rng.uniform(100, 108) if st else rng.uniform(110, 135)
        ltd_base = rng.uniform(1.08, 1.18) if st else rng.uniform(0.75, 1.02)
        groups = []
        for g in rng.sample(GROUP_NAMES, rng.randint(3, 5)):
            cps = []
            for _ in range(rng.randint(1, 3)):
                cp_no += 1
                cps.append(f"CP{cp_no:04d}")
            groups.append((g, cps))
        for d in MONTH_ENDS:
            q = d in QUARTER_ENDS
            if q:
                rwa *= 1 + rng.gauss(0.01, 0.02)
                cet1_t = cet1_base + 0.6 * (cet1_t - cet1_base) + rng.gauss(0, 0.45 if st else 0.6)
            if not _active(ent, d):
                continue
            if q:
                r = money(rwa)
                cet1 = money(r * cet1_t / 100)
                t1 = money(cet1 + r * rng.uniform(0.012, 0.02))
                tot = money(t1 + r * rng.uniform(0.018, 0.03))
                lev = money(r * (rng.uniform(2.3, 2.8) if st else rng.uniform(2.4, 3.1)))
                vals.update({(e, "RWA", d): r, (e, "CET1_CAPITAL", d): cet1, (e, "T1_CAPITAL", d): t1,
                             (e, "TOTAL_CAPITAL", d): tot, (e, "LEV_EXPOSURE", d): lev,
                             (e, "NSFR", d): round(nsfr_base + rng.gauss(0, 3), 4)})
                lines = []
                for k, (g, cps) in enumerate(groups):
                    pct = rng.uniform(16, 28) if (st and k == 0) else rng.uniform(3, 18)
                    total = t1 * pct / 100
                    w = [rng.uniform(0.5, 1.5) for _ in cps]
                    for cp, wi in zip(cps, w):
                        lines.append((cp, g, money(total * wi / sum(w))))
                le[(e, d)] = lines
            net = money(rwa * rng.uniform(0.07, 0.11))
            vals[(e, "NET_OUTFLOWS", d)] = net
            vals[(e, "HQLA", d)] = money(net * (lcr_base + rng.gauss(0, 6 if st else 12)) / 100)
            vals[(e, "LTD_RATIO", d)] = round(ltd_base + rng.gauss(0, 0.03), 4)
            vals[(e, "LATE_TXN_REPORTS", d)] = float(rng.randint(10, 60) if st else rng.randint(0, 20))
    return vals, le


def _derive(vals: dict, le: dict) -> None:
    """Ratios from components (REG-RAT-01) and LE_MAX_PCT from large exposures (REG-LE-01)."""
    for e, d in sorted({(k[0], k[2]) for k in vals}):
        for r, (n, dn) in RATIO_DEF.items():
            if vals.get((e, n, d)) is not None and vals.get((e, dn, d)):
                vals[(e, r, d)] = round(vals[(e, n, d)] * 100.0 / vals[(e, dn, d)], 4)
        if (e, d) in le and vals.get((e, "T1_CAPITAL", d)):
            tot: dict[str, float] = {}
            for _, g, a in le[(e, d)]:
                tot[g] = tot.get(g, 0.0) + a
            vals[(e, "LE_MAX_PCT", d)] = round(max(tot.values()) * 100.0 / vals[(e, "T1_CAPITAL", d)], 4)


def _random_restatements(rng: random.Random, vals: dict) -> dict:
    restate: dict[tuple[str, str, str], list] = {}
    for key in sorted(vals):
        e, m, d = key
        if m in ("NSFR", "LTD_RATIO", "LATE_TXN_REPORTS") and rng.random() < 0.05:
            out, v = [], vals[key]
            for _ in range(2 if rng.random() < 0.2 else 1):
                v = float(max(0, v + rng.choice((-3, -2, -1, 1, 2, 4)))) if m == "LATE_TXN_REPORTS" else \
                    round(v * (1 + rng.gauss(0, 0.03)), 4)
                out.append(v)
            restate[key] = out
        elif m == "TOTAL_CAPITAL" and rng.random() < 0.06:
            new_tot = money(vals[key] * (1 + rng.gauss(0, 0.03)))
            restate[key] = [new_tot]
            restate[(e, "TC_RATIO", d)] = [round(new_tot * 100.0 / vals[(e, "RWA", d)], 4)]
    return restate


def _obs_rows(rng: random.Random, vals: dict, restate: dict) -> list[dict]:
    rows = []
    for key in sorted(vals):
        e, m, d = key
        rec = D(d) + timedelta(days=rng.randint(10, 30))
        rows.append({"entity_id": e, "metric_code": m, "reporting_date": d, "version": 1, "value": vals[key],
                     "recorded_date": iso(rec)})
        for k, v in enumerate(restate.get(key, []), start=2):
            rec += timedelta(days=rng.randint(20, 90))
            rows.append({"entity_id": e, "metric_code": m, "reporting_date": d, "version": k, "value": v,
                         "recorded_date": iso(rec)})
    return rows


def _le_rows(le: dict) -> list[dict]:
    rows = []
    for (e, d) in sorted(le):
        for cp, g, a in sorted(le[(e, d)]):
            rows.append({"exposure_id": f"X{len(rows) + 1:05d}", "entity_id": e, "reporting_date": d,
                         "counterparty_id": cp, "counterparty_group": g, "exposure_amount": a})
    return rows


def due_date(d: str, return_code: str) -> str:
    return iso(next_business_day(D(d) + timedelta(days=RETURNS[return_code][1]), UK_BANK_HOLIDAYS))


def _returns(rng: random.Random, ents: list[dict], overrides: dict | None = None) -> tuple[list[dict], list[dict]]:
    sched, subs = [], {}
    for ent in ents:
        e = ent["entity_id"]
        for d in MONTH_ENDS:
            if not _active(ent, d):
                continue
            for r, (freq, _) in RETURNS.items():
                if freq == "quarterly" and d not in QUARTER_ENDS:
                    continue
                due = due_date(d, r)
                sched.append({"entity_id": e, "return_code": r, "reporting_date": d, "due_date": due})
                u = rng.random()
                if u < 0.025:
                    dates = []
                elif u < 0.12:
                    dates = [iso(D(due) + timedelta(days=rng.randint(1, 15)))]
                else:
                    dates = [iso(D(due) - timedelta(days=rng.randint(0, 8)))]
                if dates and rng.random() < 0.06:
                    dates.append(iso(D(dates[0]) + timedelta(days=rng.randint(5, 40))))
                subs[(e, r, d)] = dates
    subs.update(overrides or {})
    rows = []
    for key in sorted(subs):
        for k, sd in enumerate(sorted(subs[key])):
            if sd > EXTRACT:
                continue
            rows.append({"submission_id": f"S{len(rows) + 1:05d}", "entity_id": key[0], "return_code": key[1],
                         "reporting_date": key[2], "submitted_date": sd,
                         "submission_type": "original" if k == 0 else "resubmission"})
    sched.sort(key=lambda x: (x["entity_id"], x["return_code"], x["reporting_date"]))
    return sched, rows


def _static() -> dict[str, list[dict]]:
    cat = [{"metric_code": m[0], "metric_name": m[1], "unit": m[2], "direction": m[3], "frequency": m[4],
            "numerator_metric": m[5], "denominator_metric": m[6]} for m in METRICS]
    lim = [{"metric_code": m, "effective_from": f, "effective_to": t, "limit_value": lv, "warning_threshold": w}
           for m, f, t, lv, w in LIMITS]
    return {"metric_catalogue": cat, "metric_limits": lim}


def _assemble(rng: random.Random, ents: list[dict], vals: dict, le: dict, restate: dict,
              sub_overrides: dict | None = None) -> dict[str, list[dict]]:
    data = _static()
    data["legal_entities"] = ents
    data["observations"] = _obs_rows(rng, vals, restate)
    data["large_exposures"] = _le_rows(le)
    data["return_schedule"], data["submissions"] = _returns(rng, ents, sub_overrides)
    return data


def _clean(fid: str, seed: int, spec: tuple, stressed: set[str], desc: str) -> Fixture:
    rng = random.Random(seed)
    ents = _entities(spec)
    vals, le = _simulate(rng, ents, stressed)
    _derive(vals, le)
    restate = _random_restatements(rng, vals)
    return _fixture(fid, "clean", _assemble(rng, ents, vals, le, restate), desc)


# ------------------------------------------------------------------------------------- edge
# (entity, date) -> (RWA, CET1_CAPITAL, T1_CAPITAL, TOTAL_CAPITAL, LEV_EXPOSURE)
EDGE_CAPITAL = {
    ("LE01", "2024-06-30"): (10000.0, 800.0, 850.0, 1300.0, 25000.0),   # T1 8.5 = limit; LEV 3.4 amber
    ("LE02", "2024-06-30"): (5000.0, 600.0, 650.0, 750.0, 20000.0),     # LEV exactly 3.25 = limit
    ("LE04", "2024-06-30"): (10000.0, 900.0, 950.0, 1049.0, 19000.0),   # TC 10.49 < 10.5 breach
    ("LE02", "2024-12-31"): (10000.0, 700.0, 900.0, 1150.0, 24000.0),   # CET1 7.0 = limit; LEV 3.75 = warning
    ("LE03", "2024-12-31"): (10000.0, 850.0, 1000.0, 1020.0, 20000.0),  # CET1 8.5 = warning; TC v1 10.2 restated
    ("LE04", "2024-12-31"): (8000.0, 900.0, 1000.0, 1100.0, 20000.0),   # T1 = 1000 for large exposures
    ("LE02", "2025-03-31"): (10000.0, 720.0, 900.0, 1100.0, 25000.0),   # CET1 7.2 breaches new 7.5 limit
    ("LE01", "2025-03-31"): (10000.0, 1150.0, 1275.0, 1500.0, 37500.0),  # LEV 3.4 breaches new 3.5 limit
    ("LE04", "2025-03-31"): (10000.0, 900.0, 1000.0, 1200.0, 20000.0),  # CET1 9.0 = new warning (GREEN)
}
EDGE_LCR = {  # (entity, date) -> (HQLA, NET_OUTFLOWS)
    ("LE02", "2024-12-31"): (500.0, 500.0),     # 100.0 = limit (AMBER, headroom 0 ties with CET1)
    ("LE03", "2025-03-31"): (9999.0, 10000.0),  # 99.99 breach
    ("LE01", "2025-02-28"): (1100.0, 1000.0),   # 110.0 = warning (GREEN)
    ("LE02", "2025-06-30"): (600.0, 600.0),     # 100.0 = limit
}
EDGE_VALUES = {
    ("LE01", "LTD_RATIO", "2024-12-31"): 1.2001, ("LE04", "LTD_RATIO", "2024-12-31"): 1.2,
    ("LE01", "LATE_TXN_REPORTS", "2024-12-31"): 50.0, ("LE03", "LATE_TXN_REPORTS", "2024-12-31"): 51.0,
    ("LE03", "LATE_TXN_REPORTS", "2025-02-28"): 50.0, ("LE02", "LTD_RATIO", "2025-02-28"): 1.1,
    ("LE04", "LTD_RATIO", "2025-06-30"): 1.25, ("LE02", "NSFR", "2024-12-31"): 101.0,
    ("LE04", "NSFR", "2025-03-31"): 100.0, ("LE01", "LATE_TXN_REPORTS", "2025-02-28"): 20.0,
    ("LE04", "LTD_RATIO", "2024-06-30"): 1.19, ("LE04", "LTD_RATIO", "2025-02-28"): 1.23,
}
EDGE_LE = {
    ("LE04", "2024-12-31"): [("CP9001", "GRP_ATLAS", 150.0), ("CP9002", "GRP_ATLAS", 100.0),   # 25.0% warning
                             ("CP9003", "GRP_BOREAL", 200.0),                                    # 20.0% within
                             ("CP9004", "GRP_CEDAR", 120.5), ("CP9005", "GRP_CEDAR", 80.0),     # 20.05% warning
                             ("CP9006", "GRP_DELTA", 50.0)],
    ("LE04", "2025-03-31"): [("CP9001", "GRP_ATLAS", 200.0), ("CP9003", "GRP_BOREAL", 250.1),
                             ("CP9007", "GRP_EMBER", 100.0), ("CP9008", "GRP_EMBER", 60.0)],
    ("LE02", "2024-12-31"): [("CP9010", "GRP_FJORD", 234.0), ("CP9011", "GRP_GALE", 90.0)],  # 26.0% breach
}
EDGE_MISREPORT = {  # reported ratio != recomputed ratio (REG-RAT-01); value = reported
    ("LE01", "CET1_RATIO", "2025-03-31"): 12.5, ("LE04", "TC_RATIO", "2024-12-31"): 11.0,
    ("LE01", "LEV_RATIO", "2024-06-30"): 4.3, ("LE03", "LCR", "2025-04-30"): 130.0,
    ("LE02", "CET1_RATIO", "2023-12-31"): 9.99,
}
EDGE_MISREPORT_DELTA = {("LE03", "T1_RATIO", "2025-09-30"): 1.0,
                        ("LE02", "CET1_RATIO", "2025-03-31"): 0.008}  # 0.008 < 0.01 tolerance: negative control
EDGE_RESTATE = {
    ("LE03", "TOTAL_CAPITAL", "2024-12-31"): [1200.0], ("LE03", "TC_RATIO", "2024-12-31"): [12.0],  # breach cured
    ("LE02", "NSFR", "2024-12-31"): [99.5],                                    # restated into breach
    ("LE01", "LATE_TXN_REPORTS", "2025-02-28"): [60.0, 45.0],                  # v2 breach, v3 amber
    ("LE04", "LTD_RATIO", "2024-06-30"): [1.21],                               # restated into breach
}
EDGE_DELETE = (("LE03", "NSFR", "2024-06-30"), ("LE02", "LCR", "2025-05-31"), ("LE02", "HQLA", "2025-05-31"),
               ("LE02", "NET_OUTFLOWS", "2025-05-31"), ("LE04", "RWA", "2023-12-31"), ("LE05", "NSFR", "2024-09-30"),
               ("LE05", "LTD_RATIO", "2025-09-30"), ("LE04", "LATE_TXN_REPORTS", "2025-02-28"))


def _edge_submissions() -> dict:
    def due(e: str, r: str, d: str, k: int) -> str:
        return iso(D(due_date(d, r)) + timedelta(days=k))
    return {
        ("LE01", "COREP_CA", "2024-12-31"): [due("LE01", "COREP_CA", "2024-12-31", 0)],    # exactly on due date
        ("LE02", "COREP_CA", "2024-12-31"): [due("LE02", "COREP_CA", "2024-12-31", 1)],    # one day late
        ("LE03", "LIQ_LCR", "2024-12-31"): [],                                              # never submitted
        ("LE04", "COREP_LE", "2024-12-31"): [due("LE04", "COREP_LE", "2024-12-31", -2),
                                             due("LE04", "COREP_LE", "2024-12-31", 10)],   # on time + resubmission
        ("LE02", "LIQ_NSFR", "2025-03-31"): [due("LE02", "LIQ_NSFR", "2025-03-31", 30)],   # missing as of 2025-05-20
        ("LE01", "LIQ_LCR", "2024-06-30"): [due("LE01", "LIQ_LCR", "2024-06-30", 1)],
        ("LE03", "COREP_CA", "2023-06-30"): [due("LE03", "COREP_CA", "2023-06-30", 0)],
        ("LE04", "COREP_LE", "2023-06-30"): [],
        ("LE02", "COREP_CA", "2025-09-30"): [due("LE02", "COREP_CA", "2025-09-30", 5)],
        ("LE05", "LIQ_LCR", "2024-12-31"): [due("LE05", "LIQ_LCR", "2024-12-31", 3),
                                            due("LE05", "LIQ_LCR", "2024-12-31", -1)],     # unordered input dates
    }


def _edge(seed: int) -> Fixture:
    rng = random.Random(seed)
    ents = _entities(ENTITIES_A)
    vals, le = _simulate(rng, ents, set())
    for (e, d), (rwa, cet1, t1, tot, lev) in EDGE_CAPITAL.items():
        if (e, d) not in EDGE_LE:  # keep simulated large exposures proportionate to the new Tier 1 capital
            f = t1 / vals[(e, "T1_CAPITAL", d)]
            le[(e, d)] = [(cp, g, money(a * f)) for cp, g, a in le[(e, d)]]
        vals.update({(e, "RWA", d): rwa, (e, "CET1_CAPITAL", d): cet1, (e, "T1_CAPITAL", d): t1,
                     (e, "TOTAL_CAPITAL", d): tot, (e, "LEV_EXPOSURE", d): lev})
    for (e, d), (hqla, net) in EDGE_LCR.items():
        vals.update({(e, "HQLA", d): hqla, (e, "NET_OUTFLOWS", d): net})
    vals.update(EDGE_VALUES)
    le.update(EDGE_LE)
    _derive(vals, le)
    vals.update(EDGE_MISREPORT)
    for k, dlt in EDGE_MISREPORT_DELTA.items():
        vals[k] = round(vals[k] + dlt, 4)
    for k in EDGE_DELETE:
        vals.pop(k)
    return _fixture(f"{DB_ID}__edge", "edge", _assemble(rng, ents, vals, le, dict(EDGE_RESTATE), _edge_submissions()),
                    "Hand-crafted regulatory edge cases: values exactly at limits and warning thresholds for minimum and "
                    "maximum metrics, effective-dated limit tightening on 2025-01-01, restatements that cure or create "
                    "breaches, a large exposure of exactly 25%, equal headroom ties, ratios inconsistent with their "
                    "components, missing observations, entities starting/stopping reporting, submissions on the due "
                    "date, one day late, missing, and late resubmissions.")


# ---------------------------------------------------------------------------------- quality
Q_MISREPORT_DELTA = {
    ("LE03", "CET1_RATIO", "2025-03-31"): 0.8, ("LE01", "TC_RATIO", "2024-12-31"): -1.5,
    ("LE02", "LEV_RATIO", "2024-06-30"): 0.9, ("LE02", "LCR", "2025-04-30"): 12.0,
    ("LE01", "CET1_RATIO", "2023-12-31"): 2.0, ("LE02", "T1_RATIO", "2025-09-30"): -0.75,
    ("LE04", "CET1_RATIO", "2025-03-31"): 0.004,  # within tolerance: negative control
}
Q_NULL = (("LE01", "LCR", "2025-02-28"), ("LE02", "NSFR", "2024-09-30"), ("LE04", "CET1_RATIO", "2025-09-30"),
          ("LE03", "LTD_RATIO", "2024-06-30"), ("LE01", "NSFR", "2023-12-31"), ("LE04", "HQLA", "2025-05-31"))
Q_DELETE = (("LE02", "LCR", "2025-02-28"), ("LE03", "RWA", "2025-09-30"), ("LE01", "NSFR", "2024-09-30"),
            ("LE04", "T1_CAPITAL", "2024-06-30"), ("LE01", "HQLA", "2025-05-31"), ("LE04", "LEV_RATIO", "2023-12-31"))
Q_NEGATIVE = {("LE03", "LCR", "2024-11-30"): -12.5, ("LE04", "LATE_TXN_REPORTS", "2025-04-30"): -1.0,
              ("LE01", "LATE_TXN_REPORTS", "2025-04-30"): 0.0}  # 0 is valid: negative control
Q_EXTRA_ROWS = (
    {"entity_id": "LE01", "metric_code": "CET1_RATI0", "reporting_date": "2024-12-31", "version": 1, "value": 12.3,
     "recorded_date": "2025-01-20"},
    {"entity_id": "LE02", "metric_code": "LCR_PCT", "reporting_date": "2025-03-31", "version": 1, "value": 140.2,
     "recorded_date": "2025-04-15"},
    {"entity_id": "LE99", "metric_code": "LCR", "reporting_date": "2025-01-31", "version": 1, "value": 150.0,
     "recorded_date": "2025-02-14"},
    {"entity_id": "le01", "metric_code": "NSFR", "reporting_date": "2024-06-30", "version": 1, "value": 120.0,
     "recorded_date": "2024-07-20"},
)
Q_RECORDED = {("LE02", "CET1_RATIO", "2024-03-31"): "2024-03-30",   # before period end: defect
              ("LE01", "CET1_RATIO", "2024-03-31"): "2024-03-31"}   # equal: valid (negative control)


def _quality(seed: int) -> Fixture:
    rng = random.Random(seed)
    ents = _entities(ENTITIES_Q)
    vals, le = _simulate(rng, ents, {"LE03"})
    _derive(vals, le)
    for k, dlt in Q_MISREPORT_DELTA.items():
        vals[k] = round(vals[k] + dlt, 4)
    vals.update(Q_NEGATIVE)
    for k in Q_NULL:
        vals[k] = None
    for k in Q_DELETE:
        vals.pop(k)
    data = _assemble(rng, ents, vals, le, {})
    for r in data["observations"]:
        k = (r["entity_id"], r["metric_code"], r["reporting_date"])
        if k in Q_RECORDED and r["version"] == 1:
            r["recorded_date"] = Q_RECORDED[k]
    data["observations"].extend(dict(r) for r in Q_EXTRA_ROWS)
    return _fixture(f"{DB_ID}__quality", "quality", data,
                    "Controlled defects: NULL values, unknown metric codes and entity ids (incl. a lower-case id), "
                    "negative values (0 kept as a valid control), versions recorded before the period end (equal date "
                    "kept as a valid control), missing observations and ratios inconsistent with their components "
                    "(one within tolerance as a negative control).")


def build_fixtures(seed: int) -> list[Fixture]:
    return [
        _clean(f"{DB_ID}__clean_a", seed, ENTITIES_A, {"LE03"},
               "Clean regulatory book A: two groups, six entities (one starting 2024-09-30, one stopping 2025-06-30), "
               "one stressed entity close to its limits, random restatements."),
        _clean(f"{DB_ID}__clean_b", seed + 7919, ENTITIES_B, {"LE02"},
               "Clean regulatory book B: five entities (one reporting 2024-03-31 to 2025-03-31), a different stressed "
               "entity and seed."),
        _edge(seed + 17),
        _quality(seed + 31),
    ]


# ================================================================================== templates
OBS_CTE = """obs AS (
  SELECT o.entity_id, o.metric_code, o.reporting_date, o.value
  FROM observations o
  WHERE o.version = (SELECT MAX(o2.version) FROM observations o2
                     WHERE o2.entity_id = o.entity_id AND o2.metric_code = o.metric_code
                       AND o2.reporting_date = o.reporting_date)
)"""
OBS_PD = ("obs = observations.sort_values(['entity_id', 'metric_code', 'reporting_date', 'version'])"
          ".drop_duplicates(['entity_id', 'metric_code', 'reporting_date'], keep='last')")
LIM_JOIN = """JOIN metric_catalogue m ON m.metric_code = o.metric_code
JOIN metric_limits lim ON lim.metric_code = o.metric_code AND lim.effective_from <= o.reporting_date
  AND (lim.effective_to IS NULL OR o.reporting_date <= lim.effective_to)"""
LIM_PD = """x = x.merge(metric_catalogue[['metric_code', 'direction']], on='metric_code')
x = x.merge(metric_limits, on='metric_code')
x = x[(x['effective_from'] <= x['reporting_date'])
      & (x['effective_to'].isna() | (x['reporting_date'] <= x['effective_to']))]"""
BREACH_SQL = ("((m.direction = 'minimum' AND o.value < lim.limit_value) "
              "OR (m.direction = 'maximum' AND o.value > lim.limit_value))")
WARN_SQL = ("((m.direction = 'minimum' AND o.value < lim.warning_threshold) "
            "OR (m.direction = 'maximum' AND o.value > lim.warning_threshold))")
BREACH_PD = ("(((x['direction'] == 'minimum') & (x['value'] < x['limit_value'])) | "
             "((x['direction'] == 'maximum') & (x['value'] > x['limit_value'])))")
WARN_PD = ("(((x['direction'] == 'minimum') & (x['value'] < x['warning_threshold'])) | "
           "((x['direction'] == 'maximum') & (x['value'] > x['warning_threshold'])))")
LIMIT_TXT = ("the limit effective at the reporting date (metric_limits row with effective_from <= reporting_date and "
             "effective_to NULL or >= reporting_date)")
VERSION_TXT = "using only the latest version of each observation"


def _ctx(**kw: Any) -> dict[str, Any]:
    base = {"amount_unit": "GBP_million", "limits": "illustrative teaching values, not jurisdiction-specific",
            "versioning": "latest version of each (entity_id, metric_code, reporting_date) wins",
            "limit_rule": "limit and warning effective at the reporting date"}
    base.update({k: v for k, v in kw.items() if v is not None})
    return base


def _inlist(xs: list[str]) -> str:
    return ", ".join(f"'{x}'" for x in xs)


def _latest(t: dict) -> dict[tuple[str, str, str], Any]:
    best: dict[tuple[str, str, str], dict] = {}
    for r in t["observations"]:
        k = (r["entity_id"], r["metric_code"], r["reporting_date"])
        if k not in best or r["version"] > best[k]["version"]:
            best[k] = r
    return {k: r["value"] for k, r in best.items()}


def _limit(t: dict, metric: str, d: str) -> dict | None:
    for r in t["metric_limits"]:
        if r["metric_code"] == metric and r["effective_from"] <= d and (r["effective_to"] is None
                                                                       or d <= r["effective_to"]):
            return r
    return None


def _assessed(t: dict, d: str | None = None, metrics: list[str] | None = None, entity: str | None = None,
              window: tuple[str, str] | None = None) -> list[tuple]:
    """(entity, metric, date, value, direction, limit_row) for latest non-null observations with a limit."""
    dirs = {r["metric_code"]: r["direction"] for r in t["metric_catalogue"]}
    out = []
    for (e, m, dd), v in sorted(_latest(t).items()):
        if v is None or m not in dirs or dirs[m] == "none":
            continue
        if (d and dd != d) or (metrics and m not in metrics) or (entity and e != entity):
            continue
        if window and not (window[0] <= dd <= window[1]):
            continue
        lim = _limit(t, m, dd)
        if lim is not None:
            out.append((e, m, dd, v, dirs[m], lim))
    return out


def _scope(mets: list[str] | None) -> str:
    return "every metric that has a limit" if not mets else "metrics " + ", ".join(mets)


# ---------------------------------------------------------------------------- R1 limit breaches
def _t_breach(F: SpecFactory) -> None:
    params = [("2024-12-31", None), ("2025-03-31", None), ("2025-06-30", MONTHLY_ONLY), ("2024-06-30", CAPITAL),
              ("2025-02-28", None)]
    cols = ["entity_id", "metric_code", "direction", "value", "limit_value", "breach_amount"]
    for d, mets in params:
        mf = f" AND o.metric_code IN ({_inlist(mets)})" if mets else ""
        sql = f"""
WITH {OBS_CTE}
SELECT o.entity_id, o.metric_code, m.direction, o.value, lim.limit_value,
       CASE WHEN m.direction = 'minimum' THEN lim.limit_value - o.value ELSE o.value - lim.limit_value END AS breach_amount
FROM obs o
{LIM_JOIN}
WHERE o.reporting_date = '{d}'{mf} AND o.value IS NOT NULL
  AND {BREACH_SQL}"""
        pmf = f"x = x[x['metric_code'].isin({mets!r})]\n" if mets else ""
        pandas = f"""
import numpy as np
{OBS_PD}
x = obs[(obs['reporting_date'] == pd.Timestamp('{d}')) & obs['value'].notna()]
{pmf}{LIM_PD}
x = x[{BREACH_PD}].copy()
x['breach_amount'] = np.where(x['direction'] == 'minimum', x['limit_value'] - x['value'], x['value'] - x['limit_value'])
result = x[{cols!r}]"""

        def oracle(t, d=d, mets=mets):
            return frame(cols, [[e, m, dr, v, lim["limit_value"], breach_amount(dr, v, lim["limit_value"])]
                                for e, m, _, v, dr, lim in _assessed(t, d, mets) if breach(dr, v, lim["limit_value"])])
        sc = _scope(mets)
        intents = {
            "formal": f"Identify limit breaches at reporting date {d} for {sc}, {VERSION_TXT} and {LIMIT_TXT}. A "
                      f"minimum metric breaches when value < limit_value and a maximum metric when value > limit_value "
                      f"(a value exactly at the limit is compliant). Return entity_id, metric_code, direction, value, "
                      f"limit_value and breach_amount (limit - value for minimum, value - limit for maximum).",
            "conversational": f"Which entities were outside their limits on {d}? Look at {sc}, take the latest version "
                              f"of each figure and the limit in force on that date, remember some metrics are floors "
                              f"(minimum) and some caps (maximum), and sitting exactly on the limit is fine. Give me "
                              f"entity_id, metric_code, direction, value, limit_value, breach_amount.",
            "abbreviated": f"Breaches @ {d}, {sc}; latest version; limit effective at date; min: value < limit, max: "
                           f"value > limit; breach_amount = shortfall/excess. Cols: entity_id, metric_code, direction, "
                           f"value, limit_value, breach_amount.",
            "business_terminology": f"Limit-monitoring exception report as at {d} for {sc}: restated (latest) values "
                                    f"against the applicable floors and caps in force at the reporting date, showing "
                                    f"entity_id, metric_code, direction, value, limit_value and breach_amount "
                                    f"(shortfall below a floor or excess over a cap).",
            "ambiguous": f"Which metrics are in breach at the reporting date ({sc})? Show entity_id, metric_code, "
                         f"direction, value, limit_value and breach_amount.",
            "compound": f"Keep the latest version of each observation at {d} ({sc}), attach the metric direction and "
                        f"the limit effective at {d}, keep rows where a minimum metric is below or a maximum metric is "
                        f"above its limit, and compute breach_amount: entity_id, metric_code, direction, value, "
                        f"limit_value, breach_amount.",
        }
        F.add("limit_breach_detection", task_type="directional_threshold_check", category="validation",
              difficulty="intermediate", tables=["observations", "metric_catalogue", "metric_limits"], sql=sql,
              pandas=pandas, oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["REG-BRCH-01", "REG-LIM-01", "REG-VER-01"], grain=["entity_id", "metric_code"],
              measures=["value", "limit_value", "breach_amount"], must=[d] + (mets or []), ctx_tokens=[d],
              units="metric unit", tags=["financial_edge_case", "boundary_limit", "direction", "restatement"],
              context=_ctx(as_of_date=d, definitions={"breach": RULES["REG-BRCH-01"]["definition"]}),
              params={"as_of": d, "metrics": mets})


# --------------------------------------------------------------------------- R2 RAG by metric
def _t_rag_detail(F: SpecFactory) -> None:
    params = [("LE02", "2024-12-31"), ("LE02", "2025-03-31"), ("LE03", "2024-12-31"), ("LE01", "2025-02-28")]
    cols = ["metric_code", "direction", "value", "limit_value", "warning_threshold", "rag_status"]
    for e, d in params:
        sql = f"""
WITH {OBS_CTE}
SELECT o.metric_code, m.direction, o.value, lim.limit_value, lim.warning_threshold,
       CASE WHEN {BREACH_SQL} THEN 'RED'
            WHEN {WARN_SQL} THEN 'AMBER'
            ELSE 'GREEN' END AS rag_status
FROM obs o
{LIM_JOIN}
WHERE o.entity_id = '{e}' AND o.reporting_date = '{d}' AND o.value IS NOT NULL"""
        pandas = f"""
import numpy as np
{OBS_PD}
x = obs[(obs['entity_id'] == '{e}') & (obs['reporting_date'] == pd.Timestamp('{d}')) & obs['value'].notna()]
{LIM_PD}
x = x.assign(rag_status=np.select([{BREACH_PD}, {WARN_PD}], ['RED', 'AMBER'], default='GREEN'))
result = x[{cols!r}]"""

        def oracle(t, e=e, d=d):
            return frame(cols, [[m, dr, v, lim["limit_value"], lim["warning_threshold"],
                                 rag_status(dr, v, lim["limit_value"], lim["warning_threshold"])]
                                for _, m, _, v, dr, lim in _assessed(t, d, entity=e)])
        rule = ("RED when the limit is breached (minimum: value < limit_value; maximum: value > limit_value), AMBER "
                "when compliant but beyond the warning_threshold (minimum: value < warning_threshold; maximum: value > "
                "warning_threshold), otherwise GREEN")
        intents = {
            "formal": f"Assign a RAG status to every metric with a limit reported by entity {e} at {d}, {VERSION_TXT} "
                      f"and {LIMIT_TXT}: {rule}. Return metric_code, direction, value, limit_value, warning_threshold, "
                      f"rag_status.",
            "conversational": f"Can you traffic-light {e}'s metrics for {d}? Use the latest restated numbers and the "
                              f"limits in force then: red if it breaches the limit, amber if it's within the limit but "
                              f"past the early-warning threshold, green otherwise (being exactly on a threshold doesn't "
                              f"count as past it). Columns: metric_code, direction, value, limit_value, "
                              f"warning_threshold, rag_status.",
            "abbreviated": f"RAG {e} @ {d}; latest version; limits as of date; RED = breach, AMBER = beyond warning, "
                           f"else GREEN; min/max by direction. Cols: metric_code, direction, value, limit_value, "
                           f"warning_threshold, rag_status.",
            "business_terminology": f"Prepare {e}'s risk-appetite dashboard as at {d}: RAG each limit-bearing metric "
                                    f"against the regulatory limit and internal early-warning trigger in force "
                                    f"({rule}); report metric_code, direction, value, limit_value, warning_threshold, "
                                    f"rag_status.",
            "ambiguous": f"Give me the RAG status of each of {e}'s metrics at the reporting date: metric_code, "
                         f"direction, value, limit_value, warning_threshold, rag_status.",
            "compound": f"Filter the latest observations to entity {e} and date {d}, join the metric direction and the "
                        f"limit row effective on {d}, then classify RED/AMBER/GREEN ({rule}): metric_code, direction, "
                        f"value, limit_value, warning_threshold, rag_status.",
        }
        F.add("rag_status_by_metric", task_type="rag_classification", category="calculation",
              difficulty="intermediate", tables=["observations", "metric_catalogue", "metric_limits"], sql=sql,
              pandas=pandas, oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["REG-RAG-01", "REG-BRCH-01", "REG-LIM-01", "REG-VER-01"], grain=["metric_code"],
              measures=["rag_status"], must=[e, d], ctx_tokens=[d], units="metric unit",
              tags=["financial_edge_case", "boundary_limit", "direction"],
              context=_ctx(as_of_date=d, definitions={"RAG": RULES["REG-RAG-01"]["definition"]}),
              params={"entity": e, "as_of": d})


# ------------------------------------------------------------------------ R3 RAG summary by entity
def _t_rag_summary(F: SpecFactory) -> None:
    params = [("2024-12-31", None), ("2025-03-31", None), ("2025-06-30", CAPITAL), ("2023-12-31", LIQUIDITY)]
    cols = ["entity_id", "red_count", "amber_count", "green_count"]
    for d, mets in params:
        mf = f" AND o.metric_code IN ({_inlist(mets)})" if mets else ""
        sql = f"""
WITH {OBS_CTE},
r AS (
  SELECT o.entity_id,
         CASE WHEN {BREACH_SQL} THEN 'RED'
              WHEN {WARN_SQL} THEN 'AMBER'
              ELSE 'GREEN' END AS rag_status
  FROM obs o
  {LIM_JOIN}
  WHERE o.reporting_date = '{d}' AND o.value IS NOT NULL{mf}
)
SELECT entity_id,
       SUM(CASE WHEN rag_status = 'RED' THEN 1 ELSE 0 END) AS red_count,
       SUM(CASE WHEN rag_status = 'AMBER' THEN 1 ELSE 0 END) AS amber_count,
       SUM(CASE WHEN rag_status = 'GREEN' THEN 1 ELSE 0 END) AS green_count
FROM r
GROUP BY entity_id"""
        pmf = f"x = x[x['metric_code'].isin({mets!r})]\n" if mets else ""
        pandas = f"""
import numpy as np
{OBS_PD}
x = obs[(obs['reporting_date'] == pd.Timestamp('{d}')) & obs['value'].notna()]
{pmf}{LIM_PD}
rag = np.select([{BREACH_PD}, {WARN_PD}], ['RED', 'AMBER'], default='GREEN')
x = x.assign(red=(rag == 'RED').astype(int), amber=(rag == 'AMBER').astype(int), green=(rag == 'GREEN').astype(int))
result = x.groupby('entity_id', as_index=False).agg(red_count=('red', 'sum'), amber_count=('amber', 'sum'),
                                                     green_count=('green', 'sum'))"""

        def oracle(t, d=d, mets=mets):
            g: dict[str, list[int]] = {}
            for e, _, _, v, dr, lim in _assessed(t, d, mets):
                s = rag_status(dr, v, lim["limit_value"], lim["warning_threshold"])
                g.setdefault(e, [0, 0, 0])[("RED", "AMBER", "GREEN").index(s)] += 1
            return frame(cols, [[e, *c] for e, c in sorted(g.items())])
        sc = _scope(mets)
        intents = {
            "formal": f"For each entity, count its RED, AMBER and GREEN metrics at {d} over {sc} ({VERSION_TXT}; "
                      f"{LIMIT_TXT}; RED = breach by direction, AMBER = compliant but beyond the warning_threshold, "
                      f"GREEN otherwise). Return entity_id, red_count, amber_count, green_count.",
            "conversational": f"How many red, amber and green metrics does each entity have on {d}? Only {sc}; use the "
                              f"latest restated values and the limits in force that day. Show entity_id, red_count, "
                              f"amber_count, green_count.",
            "abbreviated": f"RAG counts by entity @ {d}, {sc}; latest version; limits as of date. Cols: entity_id, "
                           f"red_count, amber_count, green_count.",
            "business_terminology": f"Entity-level RAG heat-map summary as at {d} for {sc} (latest restated "
                                    f"submissions, limits and early-warning triggers in force): entity_id, red_count, "
                                    f"amber_count, green_count.",
            "ambiguous": f"Summarise each entity's RAG position at the reporting date ({sc}): entity_id, red_count, "
                         f"amber_count, green_count.",
            "compound": f"Classify each latest observation at {d} ({sc}) as RED/AMBER/GREEN against the limit and "
                        f"warning effective on {d}, then count the classes per entity: entity_id, red_count, "
                        f"amber_count, green_count.",
        }
        F.add("rag_summary_by_entity", task_type="conditional_count", category="aggregation",
              difficulty="intermediate", tables=["observations", "metric_catalogue", "metric_limits"], sql=sql,
              pandas=pandas, oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["REG-RAG-01", "REG-BRCH-01", "REG-LIM-01", "REG-VER-01"], grain=["entity_id"],
              measures=["red_count", "amber_count", "green_count"], must=[d] + (mets or []), ctx_tokens=[d],
              units="count of metrics", tags=["boundary_limit", "direction", "conditional_aggregation"],
              context=_ctx(as_of_date=d, definitions={"RAG": RULES["REG-RAG-01"]["definition"]}),
              params={"as_of": d, "metrics": mets})


# ---------------------------------------------------------------------------- R4 worst headroom
def _t_headroom(F: SpecFactory) -> None:
    params = [("2024-12-31", ["CET1_RATIO", "T1_RATIO", "TC_RATIO", "LCR"]), ("2025-03-31", None),
              ("2024-06-30", CAPITAL), ("2025-06-30", None), ("2025-01-31", None)]
    cols = ["entity_id", "metric_code", "value", "limit_value", "headroom_pct"]
    for d, mets in params:
        mf = f" AND o.metric_code IN ({_inlist(mets)})" if mets else ""
        sql = f"""
WITH {OBS_CTE},
h AS (
  SELECT o.entity_id, o.metric_code, o.value, lim.limit_value,
         CASE WHEN m.direction = 'minimum' THEN (o.value - lim.limit_value) / lim.limit_value * 100.0
              ELSE (lim.limit_value - o.value) / lim.limit_value * 100.0 END AS headroom_pct
  FROM obs o
  {LIM_JOIN}
  WHERE o.reporting_date = '{d}' AND o.value IS NOT NULL{mf}
),
r AS (
  SELECT h.*, ROW_NUMBER() OVER (PARTITION BY entity_id ORDER BY headroom_pct, metric_code) AS rn
  FROM h
)
SELECT entity_id, metric_code, value, limit_value, headroom_pct
FROM r
WHERE rn = 1"""
        pmf = f"x = x[x['metric_code'].isin({mets!r})]\n" if mets else ""
        pandas = f"""
import numpy as np
{OBS_PD}
x = obs[(obs['reporting_date'] == pd.Timestamp('{d}')) & obs['value'].notna()]
{pmf}{LIM_PD}
x = x.assign(headroom_pct=np.where(x['direction'] == 'minimum',
                                   (x['value'] - x['limit_value']) / x['limit_value'] * 100.0,
                                   (x['limit_value'] - x['value']) / x['limit_value'] * 100.0))
x = x.sort_values(['entity_id', 'headroom_pct', 'metric_code']).drop_duplicates('entity_id', keep='first')
result = x[{cols!r}]"""

        def oracle(t, d=d, mets=mets):
            best: dict[str, tuple] = {}
            for e, m, _, v, dr, lim in _assessed(t, d, mets):
                h = headroom_pct(dr, v, lim["limit_value"])
                if e not in best or (h, m) < (best[e][3], best[e][0]):
                    best[e] = (m, v, lim["limit_value"], h)
            return frame(cols, [[e, *best[e]] for e in sorted(best)])
        sc = _scope(mets)
        intents = {
            "formal": f"For each entity at {d}, find the metric with the least headroom among {sc}: headroom_pct = "
                      f"(value - limit_value) / limit_value * 100 for minimum metrics and (limit_value - value) / "
                      f"limit_value * 100 for maximum metrics, {VERSION_TXT} and {LIMIT_TXT}; break ties by "
                      f"metric_code ascending. Return entity_id, metric_code, value, limit_value, headroom_pct.",
            "conversational": f"Which metric is each entity closest to breaching on {d}? Measure headroom as a "
                              f"percentage of the limit (positive = room left, negative = already in breach), respecting "
                              f"whether the metric is a floor or a cap, consider {sc}, and if two metrics tie pick the "
                              f"alphabetically first metric_code. Show entity_id, metric_code, value, limit_value, "
                              f"headroom_pct.",
            "abbreviated": f"Min headroom metric per entity @ {d} ({sc}); headroom_pct = (v - lim)/lim*100 (min) or "
                           f"(lim - v)/lim*100 (max); latest version; ties → metric_code ascending. Cols: entity_id, "
                           f"metric_code, value, limit_value, headroom_pct.",
            "business_terminology": f"Binding-constraint analysis as at {d}: for each legal entity, the metric with the "
                                    f"tightest relative headroom to its regulatory floor or cap ({sc}; latest restated "
                                    f"values, limits in force; tie-break on metric_code ascending) — entity_id, "
                                    f"metric_code, value, limit_value, headroom_pct.",
            "ambiguous": f"What is each entity's binding constraint at the reporting date ({sc})? Return entity_id, "
                         f"metric_code, value, limit_value, headroom_pct.",
            "compound": f"Compute headroom_pct for every latest observation at {d} ({sc}) against the limit effective "
                        f"on {d}, respecting direction; rank within each entity by headroom_pct then metric_code "
                        f"ascending; keep rank 1: entity_id, metric_code, value, limit_value, headroom_pct.",
        }
        F.add("worst_headroom_metric", task_type="top_1_per_group", category="aggregation", difficulty="advanced",
              tables=["observations", "metric_catalogue", "metric_limits"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["REG-HDRM-01", "REG-LIM-01", "REG-VER-01"], grain=["entity_id"],
              measures=["value", "limit_value", "headroom_pct"], must=[d] + (mets or []), ctx_tokens=[d],
              units="percent of limit", tags=["financial_edge_case", "ties", "window_function", "direction"],
              context=_ctx(as_of_date=d, definitions={"headroom": RULES["REG-HDRM-01"]["definition"]}),
              params={"as_of": d, "metrics": mets})


# --------------------------------------------------------------------- R5/R6 submission timeliness
FS_SQL = """fs AS (
  SELECT entity_id, return_code, reporting_date, MIN(submitted_date) AS first_submitted_date
  FROM submissions
  WHERE submitted_date <= '{X}'
  GROUP BY entity_id, return_code, reporting_date
)"""
FS_PD = """X = pd.Timestamp('{X}')
fs = submissions[submissions['submitted_date'] <= X]
fs = fs.groupby(['entity_id', 'return_code', 'reporting_date'], as_index=False).agg(
    first_submitted_date=('submitted_date', 'min'))"""
SUB_TXT = ("obligations whose due_date is before {X} are assessed on the earliest submission received on or before "
           "{X} (resubmissions never cure lateness): on_time if on or before due_date, late if after it, missing if "
           "there is none")


def _first_subs(t: dict, X: str) -> dict:
    first: dict[tuple, str] = {}
    for s in t["submissions"]:
        if s["submitted_date"] <= X:
            k = (s["entity_id"], s["return_code"], s["reporting_date"])
            if k not in first or s["submitted_date"] < first[k]:
                first[k] = s["submitted_date"]
    return first


def _t_timeliness_detail(F: SpecFactory) -> None:
    params = [("2024-12-31", "2025-03-31", None), ("2025-03-31", "2025-05-20", None), ("2023-06-30", "2023-10-31", None),
              ("2025-09-30", "2025-12-31", "COREP_CA"), ("2024-06-30", "2024-07-25", None)]
    cols = ["entity_id", "return_code", "due_date", "first_submitted_date", "timeliness", "days_late"]
    for P, X, ret in params:
        rf = f" AND r.return_code = '{ret}'" if ret else ""
        sql = f"""
WITH {FS_SQL.format(X=X)}
SELECT r.entity_id, r.return_code, r.due_date, fs.first_submitted_date,
       CASE WHEN fs.first_submitted_date IS NULL THEN 'missing'
            WHEN fs.first_submitted_date <= r.due_date THEN 'on_time'
            ELSE 'late' END AS timeliness,
       CASE WHEN fs.first_submitted_date IS NULL THEN CAST(julianday('{X}') - julianday(r.due_date) AS INTEGER)
            WHEN fs.first_submitted_date <= r.due_date THEN 0
            ELSE CAST(julianday(fs.first_submitted_date) - julianday(r.due_date) AS INTEGER) END AS days_late
FROM return_schedule r
LEFT JOIN fs ON fs.entity_id = r.entity_id AND fs.return_code = r.return_code AND fs.reporting_date = r.reporting_date
WHERE r.reporting_date = '{P}' AND r.due_date < '{X}'{rf}"""
        prf = f"r = r[r['return_code'] == '{ret}']\n" if ret else ""
        pandas = f"""
import numpy as np
{FS_PD.format(X=X)}
r = return_schedule[(return_schedule['reporting_date'] == pd.Timestamp('{P}')) & (return_schedule['due_date'] < X)]
{prf}r = r.merge(fs, on=['entity_id', 'return_code', 'reporting_date'], how='left')
miss = r['first_submitted_date'].isna()
ontime = r['first_submitted_date'] <= r['due_date']
r['timeliness'] = np.select([miss, ontime], ['missing', 'on_time'], default='late')
r['days_late'] = np.select([miss, ontime], [(X - r['due_date']).dt.days, 0],
                           default=(r['first_submitted_date'] - r['due_date']).dt.days)
result = r[{cols!r}]"""

        def oracle(t, P=P, X=X, ret=ret):
            first = _first_subs(t, X)
            rows = []
            for r in t["return_schedule"]:
                if r["reporting_date"] != P or r["due_date"] >= X or (ret and r["return_code"] != ret):
                    continue
                f = first.get((r["entity_id"], r["return_code"], r["reporting_date"]))
                st, days = submission_timeliness(f, r["due_date"], X)
                rows.append([r["entity_id"], r["return_code"], r["due_date"], f, st, days])
            return frame(cols, rows)
        rtxt = f" for return {ret}" if ret else ""
        rule = SUB_TXT.format(X=X)
        intents = {
            "formal": f"Assess submission timeliness{rtxt} for reporting period {P} as of {X}: {rule}. days_late is 0 "
                      f"when on_time, first_submitted_date minus due_date when late, and {X} minus due_date when missing. "
                      f"Return entity_id, return_code, due_date, first_submitted_date, timeliness, days_late.",
            "conversational": f"As things stood on {X}, which {P} returns{rtxt} were filed on time, late or not at all? "
                              f"Only look at returns whose deadline had already passed, judge each on its first "
                              f"submission (a resubmission doesn't fix lateness), and count days late (for missing ones, "
                              f"days from the deadline to {X}). Columns: entity_id, return_code, due_date, "
                              f"first_submitted_date, timeliness, days_late.",
            "abbreviated": f"Timeliness{rtxt}, period {P}, as of {X}: due_date < {X}; first submission <= {X}; on_time "
                           f"(<= due, 0 days) / late (days after due) / missing (days due→{X}). Cols: entity_id, "
                           f"return_code, due_date, first_submitted_date, timeliness, days_late.",
            "business_terminology": f"Regulatory filing compliance{rtxt} for the {P} period, assessed at {X}: {rule}; "
                                    f"report entity_id, return_code, due_date, first_submitted_date, timeliness and "
                                    f"days_late (days beyond the deadline, or deadline to {X} when outstanding).",
            "compound": f"Take the first submission on or before {X} per entity, return and period; join it to the "
                        f"{P} obligations{rtxt} due before {X}; classify on_time/late/missing and compute days_late: "
                        f"entity_id, return_code, due_date, first_submitted_date, timeliness, days_late.",
        }
        F.add("submission_timeliness_detail", task_type="as_of_status_classification", category="validation",
              difficulty="advanced", tables=["return_schedule", "submissions"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["REG-SUB-01"],
              grain=["entity_id", "return_code"], measures=["timeliness", "days_late"],
              must=[P, X] + ([ret] if ret else []), units="days",
              tags=["financial_edge_case", "as_of", "resubmission", "boundary_date"],
              context=_ctx(as_of_date=X, reporting_period=P, definitions={"timeliness": RULES["REG-SUB-01"]["definition"]}),
              params={"period": P, "as_of": X, "return_code": ret})


def _t_timeliness_summary(F: SpecFactory) -> None:
    params = [("2024-01-01", "2024-12-31", "2025-03-31"), ("2023-01-01", "2023-12-31", "2024-03-31"),
              ("2025-01-01", "2025-06-30", "2025-08-31"), ("2025-01-01", "2025-12-31", "2026-02-28")]
    cols = ["entity_id", "obligations", "on_time_count", "late_count", "missing_count", "on_time_rate"]
    for p1, p2, X in params:
        sql = f"""
WITH {FS_SQL.format(X=X)},
t AS (
  SELECT r.entity_id,
         CASE WHEN fs.first_submitted_date IS NULL THEN 'missing'
              WHEN fs.first_submitted_date <= r.due_date THEN 'on_time'
              ELSE 'late' END AS timeliness
  FROM return_schedule r
  LEFT JOIN fs ON fs.entity_id = r.entity_id AND fs.return_code = r.return_code AND fs.reporting_date = r.reporting_date
  WHERE r.reporting_date BETWEEN '{p1}' AND '{p2}' AND r.due_date < '{X}'
)
SELECT entity_id, COUNT(*) AS obligations,
       SUM(CASE WHEN timeliness = 'on_time' THEN 1 ELSE 0 END) AS on_time_count,
       SUM(CASE WHEN timeliness = 'late' THEN 1 ELSE 0 END) AS late_count,
       SUM(CASE WHEN timeliness = 'missing' THEN 1 ELSE 0 END) AS missing_count,
       SUM(CASE WHEN timeliness = 'on_time' THEN 1 ELSE 0 END) * 1.0 / COUNT(*) AS on_time_rate
FROM t
GROUP BY entity_id"""
        pandas = f"""
{FS_PD.format(X=X)}
r = return_schedule[(return_schedule['reporting_date'] >= pd.Timestamp('{p1}'))
                    & (return_schedule['reporting_date'] <= pd.Timestamp('{p2}')) & (return_schedule['due_date'] < X)]
r = r.merge(fs, on=['entity_id', 'return_code', 'reporting_date'], how='left')
miss = r['first_submitted_date'].isna()
ontime = (r['first_submitted_date'] <= r['due_date']) & ~miss
r = r.assign(on_time=ontime.astype(int), late=(~miss & ~ontime).astype(int), missing=miss.astype(int))
g = r.groupby('entity_id', as_index=False).agg(obligations=('return_code', 'count'), on_time_count=('on_time', 'sum'),
                                              late_count=('late', 'sum'), missing_count=('missing', 'sum'))
g['on_time_rate'] = g['on_time_count'] / g['obligations']
result = g[{cols!r}]"""

        def oracle(t, p1=p1, p2=p2, X=X):
            first = _first_subs(t, X)
            g: dict[str, list[int]] = {}
            for r in t["return_schedule"]:
                if not (p1 <= r["reporting_date"] <= p2) or r["due_date"] >= X:
                    continue
                st, _ = submission_timeliness(first.get((r["entity_id"], r["return_code"], r["reporting_date"])),
                                              r["due_date"], X)
                v = g.setdefault(r["entity_id"], [0, 0, 0, 0])
                v[0] += 1
                v[1 + ("on_time", "late", "missing").index(st)] += 1
            return frame(cols, [[e, n, a, b, c, a / n] for e, (n, a, b, c) in sorted(g.items())])
        rule = SUB_TXT.format(X=X)
        intents = {
            "formal": f"Summarise filing timeliness per entity for obligations with reporting_date from {p1} to {p2}, "
                      f"assessed as of {X}: {rule}. Return entity_id, obligations, on_time_count, late_count, "
                      f"missing_count and on_time_rate = on_time_count / obligations.",
            "conversational": f"How good was each entity at filing on time for periods between {p1} and {p2}, looking "
                              f"from {X}? Only count returns whose deadline was already past, judge on the first "
                              f"submission, and treat nothing-received-by-{X} as missing. Give entity_id, obligations, "
                              f"on_time_count, late_count, missing_count, on_time_rate.",
            "abbreviated": f"Timeliness summary by entity, periods {p1}..{p2}, as of {X} (due_date < {X}; first "
                           f"submission <= {X}). Cols: entity_id, obligations, on_time_count, late_count, "
                           f"missing_count, on_time_rate (= on_time_count / obligations).",
            "business_terminology": f"Regulatory reporting KPI pack: per-entity filing punctuality for reporting "
                                    f"periods {p1} to {p2} as at {X} ({rule}) — entity_id, obligations, on_time_count, "
                                    f"late_count, missing_count, on_time_rate.",
            "ambiguous": f"Show each entity's filing punctuality for the review window as at the assessment date: "
                         f"entity_id, obligations, on_time_count, late_count, missing_count, on_time_rate.",
            "compound": f"Find each obligation's first submission on or before {X}, keep obligations for periods {p1} "
                        f"to {p2} with due_date before {X}, classify them on_time/late/missing, then count per entity "
                        f"and divide on-time by total: entity_id, obligations, on_time_count, late_count, "
                        f"missing_count, on_time_rate.",
        }
        F.add("submission_timeliness_summary", task_type="as_of_rate", category="aggregation", difficulty="advanced",
              tables=["return_schedule", "submissions"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["REG-SUB-01"], grain=["entity_id"],
              measures=cols[1:], must=[p1, p2, X], ctx_tokens=[p1, p2, X], units="count / ratio",
              tags=["as_of", "ratio_of_counts", "resubmission"],
              context=_ctx(as_of_date=X, review_window=f"reporting_date {p1} to {p2}",
                           definitions={"timeliness": RULES["REG-SUB-01"]["definition"]}),
              params={"from": p1, "to": p2, "as_of": X})


# --------------------------------------------------------------------------- R7 period change
def _t_change(F: SpecFactory) -> None:
    params = [("CET1_RATIO", "2024-12-31", "2025-03-31", None), ("LCR", "2025-05-31", "2025-06-30", 5.0),
              ("NSFR", "2024-09-30", "2024-12-31", None),
              ("LTD_RATIO", "2025-01-31", "2025-02-28", 0.02), ("TC_RATIO", "2024-09-30", "2024-12-31", None)]
    cols = ["entity_id", "prior_value", "current_value", "change"]
    for M, d1, d2, thr in params:
        tf = f"\n  AND ABS(b.value - a.value) > {thr}" if thr is not None else ""
        sql = f"""
WITH {OBS_CTE}
SELECT a.entity_id, a.value AS prior_value, b.value AS current_value, b.value - a.value AS change
FROM obs a
JOIN obs b ON b.entity_id = a.entity_id AND b.metric_code = a.metric_code AND b.reporting_date = '{d2}'
WHERE a.metric_code = '{M}' AND a.reporting_date = '{d1}'
  AND a.value IS NOT NULL AND b.value IS NOT NULL{tf}"""
        ptf = f"x = x[x['change'].abs() > {thr}]\n" if thr is not None else ""
        pandas = f"""
{OBS_PD}
o = obs[(obs['metric_code'] == '{M}') & obs['value'].notna()]
a = o.loc[o['reporting_date'] == pd.Timestamp('{d1}'), ['entity_id', 'value']].rename(columns={{'value': 'prior_value'}})
b = o.loc[o['reporting_date'] == pd.Timestamp('{d2}'), ['entity_id', 'value']].rename(columns={{'value': 'current_value'}})
x = a.merge(b, on='entity_id')
x['change'] = x['current_value'] - x['prior_value']
{ptf}result = x[{cols!r}]"""

        def oracle(t, M=M, d1=d1, d2=d2, thr=thr):
            lat = _latest(t)
            rows = []
            for (e, m, d), v in sorted(lat.items()):
                if m != M or d != d1 or v is None:
                    continue
                w = lat.get((e, M, d2))
                if w is None or (thr is not None and not abs(w - v) > thr):
                    continue
                rows.append([e, v, w, w - v])
            return frame(cols, rows)
        unit = "ratio points" if METRIC[M][2] == "ratio" else "percentage points"
        ttxt = f", keeping only movements larger than {thr} {unit} in absolute value" if thr is not None else ""
        intents = {
            "formal": f"Compare {M} between {d1} and {d2} for each entity reporting it on both dates, {VERSION_TXT}: "
                      f"return entity_id, prior_value ({d1}), current_value ({d2}) and change = current_value - "
                      f"prior_value in {unit}{ttxt}.",
            "conversational": f"How did {M} move from {d1} to {d2}? Use the latest restated numbers, skip entities "
                              f"missing either date{ttxt}, and show entity_id, prior_value, current_value, change "
                              f"(current minus prior).",
            "abbreviated": f"{M} Δ {d1}→{d2}; latest version; both dates required"
                           f"{'; |change| > ' + str(thr) if thr is not None else ''}. Cols: entity_id, prior_value, "
                           f"current_value, change.",
            "business_terminology": f"Period-on-period movement analysis of {M} ({d1} to {d2}) on restated figures, in "
                                    f"{unit}{ttxt}: entity_id, prior_value, current_value, change.",
            "compound": f"Take the latest {M} observations at {d1} and at {d2}, inner-join them by entity, compute "
                        f"change = {d2} value - {d1} value{ttxt}: entity_id, prior_value, current_value, change.",
        }
        F.add("metric_period_change", task_type="period_over_period", category="calculation",
              difficulty="intermediate", tables=["observations"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["REG-CHG-01", "REG-VER-01"], grain=["entity_id"], measures=["prior_value", "current_value", "change"],
              must=[M, d1, d2] + ([str(thr)] if thr is not None else []), units=unit,
              tags=["restatement", "self_join", "time_comparison"],
              context=_ctx(definitions={"change": RULES["REG-CHG-01"]["definition"]}),
              params={"metric": M, "from": d1, "to": d2, "threshold": thr})


# ------------------------------------------------------------------------ R8 group ratio of sums
GROUP_KINDS = {
    "cet1": ("CET1_CAPITAL", "RWA", "cet1_capital", "rwa", "group_cet1_ratio", "CET1 ratio"),
    "leverage": ("T1_CAPITAL", "LEV_EXPOSURE", "tier1_capital", "leverage_exposure", "group_leverage_ratio",
                 "leverage ratio"),
    "lcr": ("HQLA", "NET_OUTFLOWS", "hqla", "net_outflows", "group_lcr", "LCR"),
    "total": ("TOTAL_CAPITAL", "RWA", "total_capital", "rwa", "group_total_capital_ratio", "total capital ratio"),
}


def _t_group_ratio(F: SpecFactory) -> None:
    params = [("2024-12-31", "cet1"), ("2025-03-31", "leverage"), ("2025-05-31", "lcr"), ("2023-12-31", "cet1"),
              ("2025-09-30", "total")]
    for d, kind in params:
        N, DN, nc, dc, rc, label = GROUP_KINDS[kind]
        cols = ["group_id", "entity_count", nc, dc, rc]
        sql = f"""
WITH {OBS_CTE},
x AS (
  SELECT e.entity_id, COALESCE(e.parent_entity_id, e.entity_id) AS group_id, n.value AS num, dn.value AS den
  FROM legal_entities e
  JOIN obs n ON n.entity_id = e.entity_id AND n.metric_code = '{N}' AND n.reporting_date = '{d}'
  JOIN obs dn ON dn.entity_id = e.entity_id AND dn.metric_code = '{DN}' AND dn.reporting_date = '{d}'
  WHERE n.value IS NOT NULL AND dn.value IS NOT NULL
)
SELECT group_id, COUNT(*) AS entity_count, SUM(num) AS {nc}, SUM(den) AS {dc},
       SUM(num) * 100.0 / SUM(den) AS {rc}
FROM x
GROUP BY group_id"""
        pandas = f"""
{OBS_PD}
o = obs[(obs['reporting_date'] == pd.Timestamp('{d}')) & obs['value'].notna()]
n = o.loc[o['metric_code'] == '{N}', ['entity_id', 'value']].rename(columns={{'value': 'num'}})
dn = o.loc[o['metric_code'] == '{DN}', ['entity_id', 'value']].rename(columns={{'value': 'den'}})
e = legal_entities[['entity_id', 'parent_entity_id']].copy()
e['group_id'] = e['parent_entity_id'].fillna(e['entity_id'])
x = e.merge(n, on='entity_id').merge(dn, on='entity_id')
g = x.groupby('group_id', as_index=False).agg(entity_count=('entity_id', 'count'), {nc}=('num', 'sum'),
                                             {dc}=('den', 'sum'))
g['{rc}'] = g['{nc}'] * 100.0 / g['{dc}']
result = g[{cols!r}]"""

        def oracle(t, d=d, N=N, DN=DN, cols=cols):
            lat = _latest(t)
            g: dict[str, list] = {}
            for e in t["legal_entities"]:
                a, b = lat.get((e["entity_id"], N, d)), lat.get((e["entity_id"], DN, d))
                if a is None or b is None:
                    continue
                v = g.setdefault(e["parent_entity_id"] or e["entity_id"], [0, 0.0, 0.0])
                v[0] += 1
                v[1] += a
                v[2] += b
            return frame(cols, [[k, c, a, b, a * 100.0 / b] for k, (c, a, b) in sorted(g.items())])
        grp = ("a group is an entity's parent_entity_id, or the entity itself when it has no parent")
        intents = {
            "formal": f"Compute the group {label} at {d} as a ratio of sums: for each group ({grp}), sum {N} and {DN} "
                      f"over member entities that report both at {d} ({VERSION_TXT}) and divide, times 100 "
                      f"(simplified aggregation without intra-group eliminations). Return group_id, entity_count, "
                      f"{nc}, {dc}, {rc}.",
            "conversational": f"What's the {label} for each group at {d} if we just add up the entities? Sum {N} and "
                              f"{DN} across the parent and its subsidiaries (only entities that report both), then "
                              f"divide — don't average the entity ratios. Show group_id, entity_count, {nc}, {dc}, "
                              f"{rc}.",
            "abbreviated": f"Group {label} @ {d}: Σ{N} x 100 / Σ{DN} per group_id = COALESCE(parent_entity_id, "
                           f"entity_id); entities with both; latest version. Cols: group_id, entity_count, {nc}, {dc}, "
                           f"{rc}.",
            "business_terminology": f"Aggregated (sum-of-solo, no eliminations) group {label} as at {d}: pooled {N} "
                                    f"over pooled {DN} per banking group ({grp}) on restated figures — group_id, "
                                    f"entity_count, {nc}, {dc}, {rc}.",
            "ambiguous": f"Give me the group-level {label} at the reporting date, built from the components: group_id, "
                         f"entity_count, {nc}, {dc}, {rc} ({N} over {DN}).",
            "compound": f"Map each entity to its group ({grp}), join its latest {N} and {DN} at {d}, drop entities "
                        f"lacking either, sum both per group and divide (x 100): group_id, entity_count, {nc}, {dc}, "
                        f"{rc}.",
        }
        F.add("group_ratio_of_sums", task_type="ratio_of_sums", category="aggregation", difficulty="advanced",
              tables=["observations", "legal_entities"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["REG-RAT-01", "REG-VER-01"],
              grain=["group_id"], measures=cols[1:], must=[d, N, DN], ctx_tokens=[d], units="GBP_million / percent",
              currency_basis="GBP", tags=["non_additive", "ratio_of_sums", "hierarchy", "self_join"],
              context=_ctx(as_of_date=d, definitions={"group ratio": RULES["REG-RAT-01"]["definition"]}),
              params={"as_of": d, "kind": kind})


# ------------------------------------------------------------------ R9 ratio/component reconciliation
def _t_recompute(F: SpecFactory) -> None:
    params = [("2025-03-31", "CET1_RATIO"), ("2024-12-31", "TC_RATIO"), ("2024-06-30", "LEV_RATIO"),
              ("2025-04-30", "LCR"), ("2025-09-30", "T1_RATIO")]
    cols = ["entity_id", "reported_value", "recomputed_value", "difference"]
    for d, M in params:
        N, DN = RATIO_DEF[M]
        sql = f"""
WITH {OBS_CTE},
x AS (
  SELECT r.entity_id, r.value AS reported_value, n.value * 100.0 / dn.value AS recomputed_value
  FROM obs r
  JOIN obs n ON n.entity_id = r.entity_id AND n.reporting_date = r.reporting_date AND n.metric_code = '{N}'
  JOIN obs dn ON dn.entity_id = r.entity_id AND dn.reporting_date = r.reporting_date AND dn.metric_code = '{DN}'
  WHERE r.metric_code = '{M}' AND r.reporting_date = '{d}'
    AND r.value IS NOT NULL AND n.value IS NOT NULL AND dn.value IS NOT NULL AND dn.value <> 0
)
SELECT entity_id, reported_value, recomputed_value, reported_value - recomputed_value AS difference
FROM x
WHERE ABS(reported_value - recomputed_value) > 0.01"""
        pandas = f"""
{OBS_PD}
o = obs[(obs['reporting_date'] == pd.Timestamp('{d}')) & obs['value'].notna()]
r = o.loc[o['metric_code'] == '{M}', ['entity_id', 'value']].rename(columns={{'value': 'reported_value'}})
n = o.loc[o['metric_code'] == '{N}', ['entity_id', 'value']].rename(columns={{'value': 'num'}})
dn = o.loc[(o['metric_code'] == '{DN}') & (o['value'] != 0), ['entity_id', 'value']].rename(columns={{'value': 'den'}})
x = r.merge(n, on='entity_id').merge(dn, on='entity_id')
x['recomputed_value'] = x['num'] * 100.0 / x['den']
x['difference'] = x['reported_value'] - x['recomputed_value']
result = x.loc[x['difference'].abs() > 0.01, {cols!r}]"""

        def oracle(t, d=d, M=M, N=N, DN=DN):
            lat = _latest(t)
            rows = []
            for (e, m, dd), v in sorted(lat.items()):
                if m != M or dd != d or v is None:
                    continue
                a, b = lat.get((e, N, d)), lat.get((e, DN, d))
                if a is None or not b:
                    continue
                rc = a * 100.0 / b
                if abs(v - rc) > 0.01:
                    rows.append([e, v, rc, v - rc])
            return frame(cols, rows)
        intents = {
            "formal": f"Reconcile the reported {M} at {d} with its components: recomputed_value = {N} x 100 / {DN} "
                      f"for entities reporting all three ({VERSION_TXT}). Return entity_id, reported_value, "
                      f"recomputed_value and difference = reported_value - recomputed_value where the absolute "
                      f"difference exceeds 0.01 percentage points.",
            "conversational": f"Do the {M} figures for {d} actually match {N} / {DN} x 100? Use the latest versions, "
                              f"skip entities missing a component, and list any that are off by more than 0.01 with "
                              f"entity_id, reported_value, recomputed_value, difference.",
            "abbreviated": f"Recon {M} vs {N}*100/{DN} @ {d}; latest version; |diff| > 0.01. Cols: entity_id, "
                           f"reported_value, recomputed_value, difference.",
            "business_terminology": f"Internal-consistency validation of the {d} {M} return: rebuild the ratio from "
                                    f"reported {N} and {DN} (restated values) and flag variances above the 0.01 pp "
                                    f"tolerance — entity_id, reported_value, recomputed_value, difference.",
            "ambiguous": f"Check the reported {M} against its components ({N} x 100 / {DN}) at the reporting date and "
                         f"list differences above 0.01: entity_id, reported_value, recomputed_value, difference.",
            "compound": f"Join latest {M}, {N} and {DN} observations at {d} per entity, recompute {N} x 100 / {DN}, "
                        f"subtract it from the reported value and keep absolute differences over 0.01: entity_id, "
                        f"reported_value, recomputed_value, difference.",
        }
        F.add("ratio_component_reconciliation", task_type="recompute_and_compare", category="reconciliation",
              difficulty="intermediate", tables=["observations"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["REG-RAT-01", "REG-VER-01"], grain=["entity_id"],
              measures=["reported_value", "recomputed_value", "difference"], must=[d, M, N, DN, "0.01"],
              ctx_tokens=[d], units="percentage points", tags=["financial_edge_case", "tolerance", "self_join"],
              context=_ctx(as_of_date=d, tolerance="0.01 percentage points",
                           definitions={"ratio": RULES["REG-RAT-01"]["definition"]}),
              params={"as_of": d, "metric": M})


# --------------------------------------------------------------------------- R10 large exposures
def _t_large_exposures(F: SpecFactory) -> None:
    params = [("2024-12-31", 20), ("2025-03-31", 20), ("2024-06-30", 15), ("2023-12-31", 20), ("2025-09-30", 10)]
    cols = ["entity_id", "counterparty_group", "group_exposure", "tier1_capital", "pct_of_tier1", "le_status"]
    for d, mn in params:
        sql = f"""
WITH {OBS_CTE},
g AS (
  SELECT entity_id, counterparty_group, SUM(exposure_amount) AS group_exposure
  FROM large_exposures
  WHERE reporting_date = '{d}'
  GROUP BY entity_id, counterparty_group
),
x AS (
  SELECT g.entity_id, g.counterparty_group, g.group_exposure, o.value AS tier1_capital,
         g.group_exposure * 100.0 / o.value AS pct_of_tier1
  FROM g
  JOIN obs o ON o.entity_id = g.entity_id AND o.metric_code = 'T1_CAPITAL' AND o.reporting_date = '{d}'
  WHERE o.value IS NOT NULL AND o.value <> 0
)
SELECT entity_id, counterparty_group, group_exposure, tier1_capital, pct_of_tier1,
       CASE WHEN pct_of_tier1 > 25 THEN 'breach' WHEN pct_of_tier1 > 20 THEN 'warning' ELSE 'within_limit' END AS le_status
FROM x
WHERE pct_of_tier1 > {mn}"""
        pandas = f"""
import numpy as np
{OBS_PD}
g = large_exposures[large_exposures['reporting_date'] == pd.Timestamp('{d}')]
g = g.groupby(['entity_id', 'counterparty_group'], as_index=False).agg(group_exposure=('exposure_amount', 'sum'))
t1 = obs.loc[(obs['metric_code'] == 'T1_CAPITAL') & (obs['reporting_date'] == pd.Timestamp('{d}'))
             & obs['value'].notna() & (obs['value'] != 0), ['entity_id', 'value']].rename(columns={{'value': 'tier1_capital'}})
x = g.merge(t1, on='entity_id')
x['pct_of_tier1'] = x['group_exposure'] * 100.0 / x['tier1_capital']
x['le_status'] = np.select([x['pct_of_tier1'] > 25, x['pct_of_tier1'] > 20], ['breach', 'warning'], default='within_limit')
result = x.loc[x['pct_of_tier1'] > {mn}, {cols!r}]"""

        def oracle(t, d=d, mn=mn):
            lat = _latest(t)
            g: dict[tuple, float] = {}
            for r in t["large_exposures"]:
                if r["reporting_date"] == d:
                    k = (r["entity_id"], r["counterparty_group"])
                    g[k] = g.get(k, 0.0) + r["exposure_amount"]
            rows = []
            for (e, grp), amt in sorted(g.items()):
                t1 = lat.get((e, "T1_CAPITAL", d))
                if not t1:
                    continue
                p = amt * 100.0 / t1
                if p > mn:
                    rows.append([e, grp, amt, t1, p, "breach" if p > 25 else "warning" if p > 20 else "within_limit"])
            return frame(cols, rows)
        intents = {
            "formal": f"Assess large exposures at {d}: sum exposure_amount per entity and counterparty_group, divide by "
                      f"the entity's T1_CAPITAL at {d} ({VERSION_TXT}) x 100 to get pct_of_tier1, and set le_status to "
                      f"'breach' above 25, 'warning' above 20 up to 25, else 'within_limit'. Return entity_id, "
                      f"counterparty_group, group_exposure, tier1_capital, pct_of_tier1, le_status for groups with "
                      f"pct_of_tier1 above {mn}.",
            "conversational": f"Which connected counterparty groups are big relative to Tier 1 capital on {d}? Add up "
                              f"each group's exposures per entity, express them as a % of that entity's latest "
                              f"T1_CAPITAL, show those above {mn}%, and label them breach (> 25), warning (> 20 and up to "
                              f"25) or within_limit. Columns: entity_id, counterparty_group, group_exposure, "
                              f"tier1_capital, pct_of_tier1, le_status.",
            "abbreviated": f"LE check @ {d}: Σexposure by (entity, counterparty_group) x 100 / T1_CAPITAL (latest); "
                           f"breach > 25, warning > 20, else within_limit; show pct > {mn}. Cols: entity_id, "
                           f"counterparty_group, group_exposure, tier1_capital, pct_of_tier1, le_status.",
            "business_terminology": f"Large-exposures concentration report as at {d}: aggregate exposure to each group "
                                    f"of connected clients against eligible Tier 1 capital (T1_CAPITAL, restated), "
                                    f"illustrative 25% limit and 20% early warning, listing groups above {mn}% — "
                                    f"entity_id, counterparty_group, group_exposure, tier1_capital, pct_of_tier1, "
                                    f"le_status.",
            "ambiguous": f"List the connected-group exposures above {mn}% of Tier 1 capital (T1_CAPITAL) at the "
                         f"reporting date with their limit status (breach over 25, warning over 20): entity_id, "
                         f"counterparty_group, group_exposure, tier1_capital, pct_of_tier1, le_status.",
            "compound": f"Group {d} large exposures by entity and counterparty_group, join the latest T1_CAPITAL, compute "
                        f"pct_of_tier1, classify (> 25 breach, > 20 warning, else within_limit) and keep pct above "
                        f"{mn}: entity_id, counterparty_group, group_exposure, tier1_capital, pct_of_tier1, le_status.",
        }
        F.add("large_exposure_check", task_type="concentration_limit", category="calculation", difficulty="advanced",
              tables=["large_exposures", "observations"], sql=sql, pandas=pandas, oracle=oracle, intents=intents,
              cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["REG-LE-01", "REG-VER-01"],
              grain=["entity_id", "counterparty_group"], measures=["group_exposure", "tier1_capital", "pct_of_tier1"],
              must=[d, str(mn), "25", "20", "T1_CAPITAL"], ctx_tokens=[d], units="GBP_million / percent",
              currency_basis="GBP", tags=["financial_edge_case", "boundary_limit", "concentration"],
              context=_ctx(as_of_date=d, definitions={"large exposure": RULES["REG-LE-01"]["definition"]}),
              params={"as_of": d, "min_pct": mn})


# ------------------------------------------------------------------------ R11 missing observations
def _t_missing(F: SpecFactory) -> None:
    params = ["2024-06-30", "2025-05-31", "2024-09-30", "2025-09-30", "2025-02-28"]
    cols = ["entity_id", "metric_code", "issue"]
    for d in params:
        freqs = ["monthly", "quarterly"] if d in QUARTER_ENDS else ["monthly"]
        ftxt = "monthly and quarterly metrics (quarter-end)" if len(freqs) == 2 else "monthly metrics only (not a quarter-end)"
        sql = f"""
WITH {OBS_CTE},
expected AS (
  SELECT e.entity_id, m.metric_code
  FROM legal_entities e
  CROSS JOIN metric_catalogue m
  WHERE m.frequency IN ({_inlist(freqs)})
    AND e.reporting_start_date <= '{d}'
    AND (e.reporting_end_date IS NULL OR e.reporting_end_date >= '{d}')
)
SELECT x.entity_id, x.metric_code,
       CASE WHEN o.entity_id IS NULL THEN 'not_reported' ELSE 'null_value' END AS issue
FROM expected x
LEFT JOIN obs o ON o.entity_id = x.entity_id AND o.metric_code = x.metric_code AND o.reporting_date = '{d}'
WHERE o.value IS NULL"""
        pandas = f"""
import numpy as np
{OBS_PD}
D = pd.Timestamp('{d}')
e = legal_entities[(legal_entities['reporting_start_date'] <= D)
                   & (legal_entities['reporting_end_date'].isna() | (legal_entities['reporting_end_date'] >= D))]
m = metric_catalogue[metric_catalogue['frequency'].isin({freqs!r})]
expected = e[['entity_id']].merge(m[['metric_code']], how='cross')
o = obs.loc[obs['reporting_date'] == D, ['entity_id', 'metric_code', 'value']].assign(present=1)
x = expected.merge(o, on=['entity_id', 'metric_code'], how='left')
x = x[x['value'].isna()].copy()
x['issue'] = np.where(x['present'].isna(), 'not_reported', 'null_value')
result = x[{cols!r}]"""

        def oracle(t, d=d, freqs=freqs):
            lat = _latest(t)
            rows = []
            for e in t["legal_entities"]:
                if not (e["reporting_start_date"] <= d and (e["reporting_end_date"] is None or d <= e["reporting_end_date"])):
                    continue
                for m in t["metric_catalogue"]:
                    if m["frequency"] not in freqs:
                        continue
                    k = (e["entity_id"], m["metric_code"], d)
                    if k not in lat:
                        rows.append([k[0], k[1], "not_reported"])
                    elif lat[k] is None:
                        rows.append([k[0], k[1], "null_value"])
            return frame(cols, rows)
        intents = {
            "formal": f"List expected observations that are missing at {d}: every entity whose reporting window "
                      f"(reporting_start_date to reporting_end_date, open-ended when NULL) covers {d} must report all "
                      f"{ftxt}. Return entity_id, metric_code and issue = 'not_reported' when no row exists or "
                      f"'null_value' when the latest version has a NULL value.",
            "conversational": f"What's missing from the {d} submissions? Each entity that's reporting on that date "
                              f"(started on or before it and not yet stopped) should send {ftxt}. Show entity_id, "
                              f"metric_code and issue — not_reported if there's no row at all, null_value if the "
                              f"latest version is blank.",
            "abbreviated": f"Completeness @ {d}: active entities x {ftxt} minus reported (latest version). Cols: "
                           f"entity_id, metric_code, issue (not_reported / null_value).",
            "business_terminology": f"Submission completeness control for {d}: expected population = in-scope legal "
                                    f"entities x {ftxt} per the reporting calendar; exceptions as entity_id, "
                                    f"metric_code, issue (not_reported or null_value on the latest version).",
            "compound": f"Cross-join entities active at {d} with {ftxt}, left-join the latest observations at {d}, keep "
                        f"pairs with no row or a NULL value and label them: entity_id, metric_code, issue "
                        f"(not_reported / null_value).",
        }
        F.add("missing_observations", task_type="completeness_check", category="validation", difficulty="advanced",
              tables=["observations", "legal_entities", "metric_catalogue"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge", "quality"),
              rules=["REG-FREQ-01", "REG-VER-01"], grain=["entity_id", "metric_code"], measures=[], must=[d],
              tags=["financial_edge_case", "completeness", "cross_join", "nulls"],
              context=_ctx(as_of_date=d, definitions={"expected": RULES["REG-FREQ-01"]["definition"]}),
              params={"as_of": d})


# ------------------------------------------------------------------------- R12 restatement audit
def _t_restatements(F: SpecFactory) -> None:
    params = [("2024-01-01", "2024-12-31", None), ("2025-01-01", "2025-12-31", None),
              ("2023-01-01", "2025-12-31", "NSFR"), ("2023-01-01", "2025-12-31", "TC_RATIO")]
    cols = ["entity_id", "metric_code", "reporting_date", "original_value", "latest_value", "revision"]
    for p1, p2, M in params:
        mf = f" AND metric_code = '{M}'" if M else ""
        sql = f"""
WITH v AS (
  SELECT entity_id, metric_code, reporting_date, MIN(version) AS first_version, MAX(version) AS last_version
  FROM observations
  WHERE reporting_date BETWEEN '{p1}' AND '{p2}'{mf}
  GROUP BY entity_id, metric_code, reporting_date
  HAVING COUNT(*) > 1
)
SELECT v.entity_id, v.metric_code, v.reporting_date, a.value AS original_value, b.value AS latest_value,
       b.value - a.value AS revision
FROM v
JOIN observations a ON a.entity_id = v.entity_id AND a.metric_code = v.metric_code
 AND a.reporting_date = v.reporting_date AND a.version = v.first_version
JOIN observations b ON b.entity_id = v.entity_id AND b.metric_code = v.metric_code
 AND b.reporting_date = v.reporting_date AND b.version = v.last_version"""
        pmf = f"o = o[o['metric_code'] == '{M}']\n" if M else ""
        pandas = f"""
o = observations[(observations['reporting_date'] >= pd.Timestamp('{p1}'))
                 & (observations['reporting_date'] <= pd.Timestamp('{p2}'))]
{pmf}k = ['entity_id', 'metric_code', 'reporting_date']
o = o.sort_values(k + ['version'])
first = o.drop_duplicates(k, keep='first')[k + ['value']].rename(columns={{'value': 'original_value'}})
last = o.drop_duplicates(k, keep='last')[k + ['value']].rename(columns={{'value': 'latest_value'}})
cnt = o.groupby(k, as_index=False).agg(n_versions=('version', 'count'))
x = first.merge(last, on=k).merge(cnt, on=k)
x = x[x['n_versions'] > 1].copy()
x['revision'] = x['latest_value'] - x['original_value']
result = x[{cols!r}]"""

        def oracle(t, p1=p1, p2=p2, M=M):
            g: dict[tuple, list] = {}
            for r in t["observations"]:
                if p1 <= r["reporting_date"] <= p2 and (not M or r["metric_code"] == M):
                    g.setdefault((r["entity_id"], r["metric_code"], r["reporting_date"]), []).append(
                        (r["version"], r["value"]))
            rows = []
            for k, vs in sorted(g.items()):
                if len(vs) > 1:
                    vs.sort()
                    rows.append([*k, vs[0][1], vs[-1][1], vs[-1][1] - vs[0][1]])
            return frame(cols, rows)
        mt = f" of {M}" if M else ""
        intents = {
            "formal": f"Audit restatements{mt} for reporting dates from {p1} to {p2}: for each (entity_id, metric_code, "
                      f"reporting_date) with more than one version, return entity_id, metric_code, reporting_date, "
                      f"original_value (lowest version), latest_value (highest version) and revision = latest_value - "
                      f"original_value.",
            "conversational": f"Which figures{mt} were restated for periods between {p1} and {p2}, and by how much? "
                              f"Compare the first version with the latest one and show entity_id, metric_code, "
                              f"reporting_date, original_value, latest_value, revision.",
            "abbreviated": f"Restatements{mt}, reporting_date {p1}..{p2}, >1 version: first vs last version. Cols: "
                           f"entity_id, metric_code, reporting_date, original_value, latest_value, revision.",
            "business_terminology": f"Resubmission/restatement log{mt} for periods {p1} to {p2}: originally reported "
                                    f"versus currently effective values and the revision — entity_id, metric_code, "
                                    f"reporting_date, original_value, latest_value, revision.",
            "compound": f"Filter observations{mt} to reporting dates {p1}-{p2}, keep keys with more than one version, "
                        f"pick the first and last version values and subtract: entity_id, metric_code, reporting_date, "
                        f"original_value, latest_value, revision.",
        }
        F.add("restatement_audit", task_type="version_comparison", category="reconciliation",
              difficulty="intermediate", tables=["observations"], sql=sql, pandas=pandas, oracle=oracle,
              intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["REG-VER-01"],
              grain=["entity_id", "metric_code", "reporting_date"], measures=["original_value", "latest_value", "revision"],
              must=[p1, p2] + ([M] if M else []), units="metric unit", tags=["restatement", "versioning", "self_join"],
              context=_ctx(definitions={"versions": RULES["REG-VER-01"]["definition"]}),
              params={"from": p1, "to": p2, "metric": M})


# ------------------------------------------------------------------------------- R13 metric pivot
def _t_pivot(F: SpecFactory) -> None:
    params = [("2024-12-31", CAPITAL), ("2025-03-31", LIQUIDITY), ("2024-06-30", CAPITAL), ("2025-09-30", LIQUIDITY)]
    for d, mets in params:
        cols = ["entity_id"] + mets
        cases = ",\n       ".join(f"MAX(CASE WHEN metric_code = '{m}' THEN value END) AS \"{m}\"" for m in mets)
        sql = f"""
WITH {OBS_CTE}
SELECT entity_id,
       {cases}
FROM obs
WHERE reporting_date = '{d}' AND metric_code IN ({_inlist(mets)})
GROUP BY entity_id"""
        pandas = f"""
{OBS_PD}
x = obs[(obs['reporting_date'] == pd.Timestamp('{d}')) & obs['metric_code'].isin({mets!r})]
p = x.pivot(index='entity_id', columns='metric_code', values='value').reindex(columns={mets!r})
p = p.reset_index()
p.columns.name = None
result = p[{cols!r}]"""

        def oracle(t, d=d, mets=mets, cols=cols):
            g: dict[str, dict] = {}
            for (e, m, dd), v in _latest(t).items():
                if dd == d and m in mets:
                    g.setdefault(e, {})[m] = v
            return frame(cols, [[e] + [g[e].get(m) for m in mets] for e in sorted(g)])
        clist = ", ".join(cols)
        intents = {
            "formal": f"Pivot the latest-version values at {d} into one row per entity with one column per metric in "
                      f"this order: {clist} (NULL where an entity did not report the metric); include entities "
                      f"reporting at least one of these metrics.",
            "conversational": f"Can I get a wide table of {', '.join(mets)} at {d} — one row per entity, one column per "
                              f"metric, latest versions, blanks where nothing was reported? Columns {clist}.",
            "abbreviated": f"Pivot @ {d}, latest version: rows entity_id, cols {', '.join(mets)}; NULL if absent. "
                           f"Cols: {clist}.",
            "business_terminology": f"Prepare the entity-by-metric regulatory scorecard as at {d} on restated figures "
                                    f"(missing submissions left blank): {clist}.",
            "ambiguous": f"Show the reporting-date scorecard as a wide table (latest versions): {clist}.",
            "compound": f"Keep the latest observations at {d} for {', '.join(mets)}, then pivot metric_code into columns "
                        f"per entity_id with NULL for gaps: {clist}.",
        }
        F.add("metric_pivot", task_type="long_to_wide", category="reshaping", difficulty="intermediate",
              tables=["observations"], sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "edge"), rules=["REG-VER-01"], grain=["entity_id"], measures=mets,
              must=[d], ctx_tokens=[d], units="metric unit", tags=["pivot", "restatement", "nulls"],
              context=_ctx(as_of_date=d), params={"as_of": d, "metrics": mets})


# ---------------------------------------------------------------------------- R14 breach history
def _t_breach_history(F: SpecFactory) -> None:
    params = [("CET1_RATIO", "2024-01-01", "2025-12-31"), ("LCR", "2023-01-01", "2025-12-31"),
              ("LATE_TXN_REPORTS", "2025-01-01", "2025-12-31"), ("LTD_RATIO", "2024-01-01", "2025-12-31"),
              ("LEV_RATIO", "2023-01-01", "2025-12-31")]
    cols = ["entity_id", "periods_reported", "breach_count", "first_breach_date", "last_breach_date"]
    for M, p1, p2 in params:
        sql = f"""
WITH {OBS_CTE},
x AS (
  SELECT o.entity_id, o.reporting_date,
         CASE WHEN {BREACH_SQL} THEN 1 ELSE 0 END AS is_breach
  FROM obs o
  {LIM_JOIN}
  WHERE o.metric_code = '{M}' AND o.reporting_date BETWEEN '{p1}' AND '{p2}' AND o.value IS NOT NULL
)
SELECT entity_id, COUNT(*) AS periods_reported, SUM(is_breach) AS breach_count,
       MIN(CASE WHEN is_breach = 1 THEN reporting_date END) AS first_breach_date,
       MAX(CASE WHEN is_breach = 1 THEN reporting_date END) AS last_breach_date
FROM x
GROUP BY entity_id"""
        pandas = f"""
{OBS_PD}
x = obs[(obs['metric_code'] == '{M}') & (obs['reporting_date'] >= pd.Timestamp('{p1}'))
        & (obs['reporting_date'] <= pd.Timestamp('{p2}')) & obs['value'].notna()]
{LIM_PD}
x = x.assign(is_breach={BREACH_PD}.astype(int))
x['breach_date'] = x['reporting_date'].where(x['is_breach'] == 1)
result = x.groupby('entity_id', as_index=False).agg(periods_reported=('reporting_date', 'count'),
                                                     breach_count=('is_breach', 'sum'),
                                                     first_breach_date=('breach_date', 'min'),
                                                     last_breach_date=('breach_date', 'max'))"""

        def oracle(t, M=M, p1=p1, p2=p2):
            g: dict[str, list] = {}
            for e, _, d, v, dr, lim in _assessed(t, metrics=[M], window=(p1, p2)):
                s = g.setdefault(e, [0, 0, None, None])
                s[0] += 1
                if breach(dr, v, lim["limit_value"]):
                    s[1] += 1
                    s[2] = d if s[2] is None or d < s[2] else s[2]
                    s[3] = d if s[3] is None or d > s[3] else s[3]
            return frame(cols, [[e, *v] for e, v in sorted(g.items())])
        dr = METRIC[M][3]
        intents = {
            "formal": f"For {M} (a {dr} metric) between {p1} and {p2}, report per entity the number of reporting "
                      f"dates with a non-null latest value (periods_reported), how many breached the limit effective "
                      f"at each date (breach_count), and the first_breach_date and last_breach_date (NULL when never "
                      f"breached). Return entity_id, periods_reported, breach_count, first_breach_date, "
                      f"last_breach_date.",
            "conversational": f"How often did each entity breach its {M} limit from {p1} to {p2}? Remember the limit "
                              f"can change over time, so use the one in force at each date, and take the latest version "
                              f"of each number. Show entity_id, periods_reported, breach_count, first_breach_date, "
                              f"last_breach_date.",
            "abbreviated": f"{M} breach history {p1}..{p2} ({dr}; limit as of each date; latest version). Cols: "
                           f"entity_id, periods_reported, breach_count, first_breach_date, last_breach_date.",
            "business_terminology": f"Limit-breach track record for {M} over {p1}–{p2} against the time-varying "
                                    f"regulatory {dr} in force at each reporting date (restated values): entity_id, "
                                    f"periods_reported, breach_count, first_breach_date, last_breach_date.",
            "ambiguous": f"How many times has each entity breached its {M} limit over the review window, and when "
                         f"first and last? entity_id, periods_reported, breach_count, first_breach_date, "
                         f"last_breach_date.",
            "compound": f"Take latest {M} observations dated {p1} to {p2}, join the limit effective at each date, flag "
                        f"breaches ({dr} direction), then per entity count dates and breaches and take the min/max "
                        f"breach dates: entity_id, periods_reported, breach_count, first_breach_date, last_breach_date.",
        }
        F.add("breach_history", task_type="conditional_time_aggregation", category="aggregation",
              difficulty="advanced", tables=["observations", "metric_catalogue", "metric_limits"], sql=sql,
              pandas=pandas, oracle=oracle, intents=intents, cols=cols, fixtures=F.fx("clean_a", "clean_b", "edge"),
              rules=["REG-BRCH-01", "REG-LIM-01", "REG-VER-01"], grain=["entity_id"],
              measures=["periods_reported", "breach_count"], must=[M, p1, p2], ctx_tokens=[p1, p2],
              tags=["effective_dated_limits", "direction", "nulls"],
              context=_ctx(review_window=f"{p1} to {p2}", definitions={"breach": RULES["REG-BRCH-01"]["definition"]}),
              params={"metric": M, "from": p1, "to": p2})


# ------------------------------------------------------------------------ R15 observation DQ
_DQ = {
    "null_value": ("value IS NULL", "value IS NULL", "observations['value'].isna()"),
    "unknown_metric": ("metric_code is not in metric_catalogue",
                       "metric_code NOT IN (SELECT metric_code FROM metric_catalogue)",
                       "~observations['metric_code'].isin(metric_catalogue['metric_code'])"),
    "unknown_entity": ("entity_id is not in legal_entities (case-sensitive)",
                       "entity_id NOT IN (SELECT entity_id FROM legal_entities)",
                       "~observations['entity_id'].isin(legal_entities['entity_id'])"),
    "negative_value": ("value < 0", "value < 0", "observations['value'] < 0"),
    "recorded_before_period_end": ("recorded_date < reporting_date", "recorded_date < reporting_date",
                                   "observations['recorded_date'] < observations['reporting_date']"),
}


def _t_obs_dq(F: SpecFactory) -> None:
    sets = [list(_DQ), ["null_value", "negative_value"], ["unknown_metric", "unknown_entity"],
            ["null_value", "unknown_metric", "recorded_before_period_end"]]
    cols = ["entity_id", "metric_code", "reporting_date", "version", "issue"]
    for checks in sets:
        sql = "\nUNION ALL\n".join(
            f"SELECT entity_id, metric_code, reporting_date, version, '{c}' AS issue FROM observations WHERE {_DQ[c][1]}"
            for c in checks)
        pandas = "parts = []\n" + "\n".join(
            f"parts.append(observations.loc[{_DQ[c][2]}, ['entity_id', 'metric_code', 'reporting_date', 'version']]"
            f".assign(issue='{c}'))" for c in checks) + \
            f"\nresult = pd.concat(parts, ignore_index=True)[{cols!r}]"
        tables = ["observations"] + (["metric_catalogue"] if "unknown_metric" in checks else []) + \
            (["legal_entities"] if "unknown_entity" in checks else [])

        def oracle(t, checks=checks):
            mets = {m["metric_code"] for m in t["metric_catalogue"]}
            ents = {e["entity_id"] for e in t["legal_entities"]}
            tests = {
                "null_value": lambda r: r["value"] is None,
                "unknown_metric": lambda r: r["metric_code"] not in mets,
                "unknown_entity": lambda r: r["entity_id"] not in ents,
                "negative_value": lambda r: r["value"] is not None and r["value"] < 0,
                "recorded_before_period_end": lambda r: r["recorded_date"] < r["reporting_date"],
            }
            return frame(cols, [[r["entity_id"], r["metric_code"], r["reporting_date"], r["version"], c]
                                for c in checks for r in t["observations"] if tests[c](r)])
        listing = "; ".join(f"{c} = {_DQ[c][0]}" for c in checks)
        intents = {
            "formal": f"Run data-quality checks on observations and return one row per failing observation version and "
                      f"check as entity_id, metric_code, reporting_date, version, issue, where issue is the check name: "
                      f"{listing}.",
            "conversational": f"Can you sanity-check the observations table? Flag rows failing any of these — {listing} "
                              f"— and give entity_id, metric_code, reporting_date, version and the issue name.",
            "abbreviated": f"Obs DQ ({', '.join(checks)}): {listing}. Cols: entity_id, metric_code, reporting_date, "
                           f"version, issue.",
            "business_terminology": f"Regulatory data-lineage quality gate on the observations store: {listing}. "
                                    f"Exceptions as entity_id, metric_code, reporting_date, version, issue.",
            "compound": f"Evaluate each check separately ({listing}), tag the failing rows with the check name and stack "
                        f"the results: entity_id, metric_code, reporting_date, version, issue.",
        }
        F.add("observation_quality_checks", task_type="data_quality_rules", category="cleaning", difficulty="basic",
              tables=tables, sql=sql, pandas=pandas, oracle=oracle, intents=intents, cols=cols,
              fixtures=F.fx("clean_a", "clean_b", "quality"), rules=["REG-DQ-01"],
              grain=["entity_id", "metric_code", "reporting_date", "version", "issue"], measures=[], must=checks,
              tags=["data_quality", "nulls", "orphans", "case_sensitivity"],
              context=_ctx(definitions={"checks": RULES["REG-DQ-01"]["definition"]}), params={"checks": checks})


TEMPLATE_BUILDERS = (_t_breach, _t_rag_detail, _t_rag_summary, _t_headroom, _t_timeliness_detail,
                     _t_timeliness_summary, _t_change, _t_group_ratio, _t_recompute, _t_large_exposures, _t_missing,
                     _t_restatements, _t_pivot, _t_breach_history, _t_obs_dq)
_APPLIES = {
    "REG-VER-01": ["limit_breach_detection", "rag_status_by_metric", "rag_summary_by_entity", "worst_headroom_metric",
                   "metric_period_change", "group_ratio_of_sums", "ratio_component_reconciliation",
                   "large_exposure_check", "missing_observations", "restatement_audit", "metric_pivot",
                   "breach_history"],
    "REG-LIM-01": ["limit_breach_detection", "rag_status_by_metric", "rag_summary_by_entity", "worst_headroom_metric",
                   "breach_history"],
    "REG-BRCH-01": ["limit_breach_detection", "rag_status_by_metric", "rag_summary_by_entity", "breach_history"],
    "REG-RAG-01": ["rag_status_by_metric", "rag_summary_by_entity"],
    "REG-HDRM-01": ["worst_headroom_metric"],
    "REG-RAT-01": ["group_ratio_of_sums", "ratio_component_reconciliation"],
    "REG-LE-01": ["large_exposure_check"],
    "REG-SUB-01": ["submission_timeliness_detail", "submission_timeliness_summary"],
    "REG-CHG-01": ["metric_period_change"],
    "REG-FREQ-01": ["missing_observations"],
    "REG-DQ-01": ["observation_quality_checks"],
}
for _rid, _tpls in _APPLIES.items():
    RULES[_rid]["applies_to"] = [f"syn.{DB_ID}.{x}" for x in _tpls]


def build_specs(fixtures: dict[str, Fixture], rng: random.Random) -> list:
    F = SpecFactory(DB_ID, DOMAIN, DBCODE, rng, fixtures)
    for b in TEMPLATE_BUILDERS:
        b(F)
    return F.specs
