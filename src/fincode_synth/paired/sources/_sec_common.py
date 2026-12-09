"""Shared helpers for the SEC Financial Statement Data Sets paired source (deliverable 1D).

Three groups of helpers live here:

1. **Rule implementations for the independent oracles** – :class:`FactBook` implements the
   ``SEC-*`` business rules of :mod:`fincode_synth.paired.sources.sec_financials` directly over the
   plain row dicts of a fixture (``Fixture.rows()``). It never sees the SQL or Pandas references and
   is written in a different style (dictionaries and explicit loops) so agreement between the
   oracle and a reference is evidence of correctness rather than of shared code.
2. **Reference-code builders** – the SQL and Pandas *text* of the annual-value resolution shared by
   many templates (tag precedence map, eligibility filters, duplicate handling, latest-filed-wins).
   References run in the sandbox and cannot import anything, so the resolution is emitted inline.
3. A small :class:`SpecFactory` that numbers families, checks that every intent paraphrase carries
   the same facts (output columns, parameters) and builds :class:`~fincode_synth.tasks.spec.TaskSpec`
   objects with consistent paired-benchmark metadata.
"""
from __future__ import annotations

import datetime as _dt
import random
from collections import defaultdict
from typing import Any, Callable, Iterable, Mapping, Sequence

from ...ingest.sec_fsds import METRIC_TAGS, TAGS
from ...tasks.fixtures import Column
from ...tasks.spec import TaskSpec, Variant

__all__ = [
    "ANNUAL_FORMS", "RESTATEMENT_TOL", "IDENTITY_TOL", "METRICS", "QTRS", "FactBook", "SpecFactory", "col",
    "frame", "minus_year", "tag_map_rows", "sql_current", "sql_all_dates", "py_current", "py_all_dates",
    "py_filers", "sql_filers", "STYLE_ORDER",
]

ANNUAL_FORMS = ("10-K", "10-K/A")
RESTATEMENT_TOL = 0.5  # USD; ingest rule 5 uses the same tolerance
IDENTITY_TOL = 0.5  # USD
QTRS = {"duration": 4, "instant": 0}

#: canonical metric -> (tags in precedence order, period type). Tag lists are the ingest METRIC_TAGS.
METRICS: dict[str, tuple[tuple[str, ...], str]] = {
    m: (tuple(METRIC_TAGS[m]), TAGS[METRIC_TAGS[m][0]][0])
    for m in ("revenue", "cost_of_revenue", "gross_profit", "operating_income", "rnd_expense", "net_income",
              "total_assets", "total_liabilities", "liabilities_and_equity", "stockholders_equity",
              "equity_incl_nci", "cash", "cfo", "capex")
}


def minus_year(iso: str) -> str:
    """ISO date one calendar year earlier (fixtures contain no 29 February period ends)."""
    d = _dt.date.fromisoformat(iso)
    return d.replace(year=d.year - 1).isoformat()


def frame(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> dict[str, Any]:
    return {"columns": list(columns), "rows": [list(r) for r in rows]}


def col(name: str, type_: str, desc: str, *, unit: str | None = None, nullable: bool = False, pk: bool = False,
        fk: str | None = None, allowed: Sequence[Any] | None = None, add: str | None = None) -> Column:
    if add is None:
        add = "identifier" if (pk or fk) else "attribute"
    return Column(name, type_, desc, unit=unit, nullable=nullable, primary_key=pk, foreign_key=fk,
                  allowed_values=tuple(allowed) if allowed else None, additivity=add)


# ===================================================================================== oracle
class FactBook:
    """Pure-Python implementation of the SEC-* rules over ``Fixture.rows()``.

    * SEC-ANN-01: annual filings are ``form`` in {10-K, 10-K/A} with ``fp == 'FY'``; a fact is usable
      for its tag when ``qtrs`` is 4 (duration tags) or 0 (instant tags) per the curated tag list.
    * SEC-CONS-01 / SEC-USD-01: ``coreg`` and ``segments`` empty, ``uom == 'USD'``.
    * SEC-DUP-01: raw facts sharing (adsh, tag, ddate, qtrs, uom, coreg, segments) collapse when their
      values are identical; when they differ the key is a conflict and none of its values is used.
    * SEC-AMD-01: for (cik, fy, tag, ddate) the value comes from the latest-filed annual filing of
      that fiscal year that reports a usable value (ties on ``filed``: highest ``adsh``).
    * SEC-FY-01: the fiscal year is ``submissions.fy`` as filed.
    """

    def __init__(self, t: Mapping[str, list[dict[str, Any]]]):
        self.companies = {c["cik"]: c for c in t["companies"]}
        self.subs = {s["adsh"]: s for s in t["submissions"]}
        self.annual = {a: s for a, s in self.subs.items() if s["form"] in ANNUAL_FORMS and s["fp"] == "FY"}
        self.tags = {r["tag"]: r for r in t.get("tags", [])}
        groups: dict[tuple, list[float]] = defaultdict(list)
        for f in t["facts"]:
            groups[(f["adsh"], f["tag"], f["ddate"], f["qtrs"], f["uom"], f["coreg"], f["segments"])].append(f["value"])
        self.raw_groups = groups
        self.conflicts = {k for k, v in groups.items() if len(set(v)) > 1}
        self.fy_period: dict[tuple[int, int], str] = {}
        for s in self.annual.values():
            prev = self.fy_period.setdefault((s["cik"], s["fy"]), s["period"])
            if prev != s["period"]:  # the SQL/Pandas simplifications rely on this fixture property
                raise ValueError(f"annual filings of {s['cik']} FY{s['fy']} disagree on the period end")
        cands: dict[tuple, list[tuple]] = defaultdict(list)
        for key, vals in groups.items():
            adsh, tag, ddate, qtrs, uom, coreg, seg = key
            s = self.annual.get(adsh)
            if s is None or key in self.conflicts:
                continue
            if uom != "USD" or coreg is not None or seg is not None:
                continue
            if tag not in TAGS or qtrs != QTRS[TAGS[tag][0]] or ddate > s["period"]:
                continue
            cands[(s["cik"], s["fy"], tag, ddate)].append((s["filed"], adsh, vals[0]))
        #: (cik, fy, tag, ddate) -> value (latest filed wins)
        self.resolved = {k: max(v)[2] for k, v in cands.items()}

    # ---------------------------------------------------------------- basic lookups
    def ticker(self, cik: int) -> str:
        return self.companies[cik]["ticker"]

    def sector(self, cik: int) -> str:
        return self.companies[cik]["sector"]

    def filers(self, fy: int) -> list[int]:
        """Companies with at least one annual filing for ``fy``."""
        return sorted({cik for (cik, y) in self.fy_period if y == fy})

    def company_years(self) -> list[tuple[int, int]]:
        return sorted(self.fy_period)

    def current(self, cik: int, fy: int, tag: str) -> float | None:
        p = self.fy_period.get((cik, fy))
        return None if p is None else self.resolved.get((cik, fy, tag, p))

    def prior_year(self, cik: int, fy: int, tag: str) -> float | None:
        """SEC-AVG-01 opening balance: prior-year comparative in the FY ``fy`` filings."""
        p = self.fy_period.get((cik, fy))
        return None if p is None else self.resolved.get((cik, fy, tag, minus_year(p)))

    def next_comparative(self, cik: int, fy: int, tag: str) -> float | None:
        """SEC-RST-01: value at the FY ``fy`` period end as reported in the FY ``fy + 1`` filings."""
        p = self.fy_period.get((cik, fy))
        return None if p is None else self.resolved.get((cik, fy + 1, tag, p))

    def metric(self, cik: int, fy: int, metric: str) -> tuple[float, str] | None:
        """SEC-REV-01 / SEC-MET-01: first tag in precedence order with a resolved current value."""
        for tag in METRICS[metric][0]:
            v = self.current(cik, fy, tag)
            if v is not None:
                return v, tag
        return None

    def mval(self, cik: int, fy: int, metric: str) -> float | None:
        r = self.metric(cik, fy, metric)
        return None if r is None else r[0]


# ============================================================================ code builders
def tag_map_rows(metrics: Sequence[str]) -> list[tuple[str, str, int, int]]:
    return [(m, tag, i + 1, QTRS[METRICS[m][1]]) for m in metrics for i, tag in enumerate(METRICS[m][0])]


_ELIGIBLE = ("s.form IN ('10-K', '10-K/A') AND s.fp = 'FY'\n"
             "    AND f.uom = 'USD' AND f.coreg IS NULL AND f.segments IS NULL")


def _sql_tag_map(metrics: Sequence[str]) -> str:
    vals = ",\n         ".join(f"('{m}', '{t}', {p}, {q})" for m, t, p, q in tag_map_rows(metrics))
    return f"tag_map(metric, tag, priority, qtrs) AS (\n  VALUES {vals}\n)"


def sql_current(metrics: Sequence[str]) -> str:
    """``WITH`` clause ending with CTE ``mv(cik, fy, metric, tag, value)``: resolved current-period
    values per company and fiscal year (SEC-ANN-01, CONS-01, USD-01, DUP-01, AMD-01, REV-01)."""
    return f"""WITH {_sql_tag_map(metrics)},
eligible AS (
  SELECT s.cik, s.fy, s.filed, s.adsh, f.tag, f.value
  FROM facts f
  JOIN submissions s ON s.adsh = f.adsh
  JOIN tag_map t ON t.tag = f.tag AND t.qtrs = f.qtrs
  WHERE {_ELIGIBLE}
    AND f.ddate = s.period
),
deduped AS (
  SELECT cik, fy, filed, adsh, tag, MIN(value) AS value
  FROM eligible
  GROUP BY cik, fy, filed, adsh, tag
  HAVING MIN(value) = MAX(value)
),
latest AS (
  SELECT cik, fy, tag, value,
         ROW_NUMBER() OVER (PARTITION BY cik, fy, tag ORDER BY filed DESC, adsh DESC) AS rn
  FROM deduped
),
mv AS (
  SELECT cik, fy, metric, tag, value FROM (
    SELECT l.cik, l.fy, t.metric, l.tag, l.value,
           ROW_NUMBER() OVER (PARTITION BY l.cik, l.fy, t.metric ORDER BY t.priority) AS pn
    FROM latest l
    JOIN tag_map t ON t.tag = l.tag
    WHERE l.rn = 1
  ) WHERE pn = 1
)"""


def sql_all_dates(metrics: Sequence[str] | None = None, statement: str | None = None) -> str:
    """``WITH`` clause ending with CTE ``rv(cik, fy, period, tag, ddate, value)``: resolved values for
    every reported date up to the period end (current values and comparatives), per (cik, fy, tag,
    ddate). Tags come from a precedence map (``metrics``) or from the ``tags`` table (``statement``,
    ``'*'`` for every curated tag) with the period type taken from ``tags.iord``."""
    if metrics:
        head = f"WITH {_sql_tag_map(metrics)},\neligible AS ("
        join = "  JOIN tag_map t ON t.tag = f.tag AND t.qtrs = f.qtrs\n"
        extra = ""
    else:
        head = "WITH eligible AS ("
        join = "  JOIN tags t ON t.tag = f.tag\n"
        extra = ("\n    AND ((t.iord = 'D' AND f.qtrs = 4) OR (t.iord = 'I' AND f.qtrs = 0))"
                 + (f"\n    AND t.statement = '{statement}'" if statement and statement != "*" else ""))
    return f"""{head}
  SELECT s.cik, s.fy, s.period, s.filed, s.adsh, f.tag, f.ddate, f.value
  FROM facts f
  JOIN submissions s ON s.adsh = f.adsh
{join}  WHERE {_ELIGIBLE}
    AND f.ddate <= s.period{extra}
),
deduped AS (
  SELECT cik, fy, period, filed, adsh, tag, ddate, MIN(value) AS value
  FROM eligible
  GROUP BY cik, fy, period, filed, adsh, tag, ddate
  HAVING MIN(value) = MAX(value)
),
rv AS (
  SELECT cik, fy, period, tag, ddate, value FROM (
    SELECT d.*, ROW_NUMBER() OVER (PARTITION BY cik, fy, tag, ddate ORDER BY filed DESC, adsh DESC) AS rn
    FROM deduped d
  ) WHERE rn = 1
)"""


def sql_filers(fy: int, name: str = "filers") -> str:
    return (f"{name} AS (\n  SELECT DISTINCT cik FROM submissions\n"
            f"  WHERE form IN ('10-K', '10-K/A') AND fp = 'FY' AND fy = {fy}\n)")


def _py_tag_map(metrics: Sequence[str]) -> str:
    rows = ",\n    ".join(repr(r) for r in tag_map_rows(metrics))
    return f"tag_map = pd.DataFrame([\n    {rows},\n], columns=['metric', 'tag', 'priority', 'qtrs'])"


_PY_ELIGIBLE = ("f = facts.merge(submissions, on='adsh')\n"
                "f = f[f['form'].isin(['10-K', '10-K/A']) & (f['fp'] == 'FY') & (f['uom'] == 'USD')\n"
                "      & f['coreg'].isna() & f['segments'].isna()")


def py_current(metrics: Sequence[str]) -> str:
    """Pandas code defining ``mv`` (cik, fy, metric, tag, value) – same rules as :func:`sql_current`."""
    return f"""{_py_tag_map(metrics)}
{_PY_ELIGIBLE} & (f['ddate'] == f['period'])]
f = f.merge(tag_map, on=['tag', 'qtrs'])
g = (f.groupby(['cik', 'fy', 'filed', 'adsh', 'metric', 'priority', 'tag'], as_index=False)
      .agg(value=('value', 'min'), vmax=('value', 'max')))
g = g[g['value'] == g['vmax']]
g = g.sort_values(['filed', 'adsh'], ascending=False).drop_duplicates(['cik', 'fy', 'tag'])
mv = g.sort_values('priority').drop_duplicates(['cik', 'fy', 'metric'])[['cik', 'fy', 'metric', 'tag', 'value']]"""


def py_all_dates(metrics: Sequence[str] | None = None, statement: str | None = None) -> str:
    """Pandas code defining ``rv`` (cik, fy, period, tag, ddate, value) – see :func:`sql_all_dates`."""
    if metrics:
        sel = f"{_py_tag_map(metrics)}\n{_PY_ELIGIBLE} & (f['ddate'] <= f['period'])]\nf = f.merge(tag_map, on=['tag', 'qtrs'])"
    else:
        tsel = "tags" if not statement or statement == "*" else f"tags[tags['statement'] == '{statement}']"
        sel = (f"{_PY_ELIGIBLE} & (f['ddate'] <= f['period'])]\n"
               f"f = f.merge({tsel}[['tag', 'iord']], on='tag')\n"
               "f = f[((f['iord'] == 'D') & (f['qtrs'] == 4)) | ((f['iord'] == 'I') & (f['qtrs'] == 0))]")
    return f"""{sel}
g = (f.groupby(['cik', 'fy', 'period', 'filed', 'adsh', 'tag', 'ddate'], as_index=False)
      .agg(value=('value', 'min'), vmax=('value', 'max')))
g = g[g['value'] == g['vmax']]
rv = (g.sort_values(['filed', 'adsh'], ascending=False)
       .drop_duplicates(['cik', 'fy', 'tag', 'ddate'])[['cik', 'fy', 'period', 'tag', 'ddate', 'value']])"""


def py_filers(fy: int, name: str = "filers") -> str:
    return (f"{name} = submissions[submissions['form'].isin(['10-K', '10-K/A']) & (submissions['fp'] == 'FY')\n"
            f"    & (submissions['fy'] == {fy})][['cik']].drop_duplicates()")


# ============================================================================== spec factory
STYLE_ORDER = ("formal", "conversational", "abbreviated", "business_terminology", "ambiguous", "compound")


class SpecFactory:
    """Numbers families ``FCS2-SEC-CORPORATE_REPORTING-FSDS<nnnn>`` and builds validated TaskSpecs."""

    def __init__(self, db_id: str, domain: str, code: str, rng: random.Random, fixtures: Mapping[str, Any],
                 source: Mapping[str, Any], n_variants: int = 4) -> None:
        self.db_id, self.domain, self.code, self.rng = db_id, domain, code, rng
        self.fixtures, self.source, self.n_variants = fixtures, dict(source), n_variants
        self.specs: list[TaskSpec] = []

    def fx(self, *suffixes: str) -> list[str]:
        out = [f"{self.db_id}__{s}" for s in suffixes]
        missing = [f for f in out if f not in self.fixtures]
        if missing:
            raise KeyError(f"unknown fixtures {missing}")
        return out

    def _variants(self, fam: str, intents: Mapping[str, str], cols: Sequence[str], must: Sequence[str],
                  ctx_tokens: Sequence[str], context: Mapping[str, Any]) -> list[Variant]:
        if "formal" not in intents:
            raise ValueError(f"{fam}: a formal intent is required")
        ctx_text = repr(context)
        problems = []
        for style, text in intents.items():
            if style not in STYLE_ORDER:
                problems.append(f"unknown style {style}")
            for c in cols:
                if c not in text:
                    problems.append(f"{style}: output column {c!r} not stated")
            for tok in must:
                if tok in text or (style == "ambiguous" and tok in ctx_tokens and tok in ctx_text):
                    continue
                problems.append(f"{style}: parameter {tok!r} missing")
        if "ambiguous" in intents:
            # an ambiguous variant either omits parameters resolved by the context (ctx_tokens) or relies on
            # the business-rule definitions shipped in the context (e.g. what "FCF" or "restated" means)
            if not ctx_tokens and not context.get("definitions"):
                problems.append("ambiguous variant without context-resolved facts")
            for tok in ctx_tokens:
                if tok not in ctx_text:
                    problems.append(f"context does not resolve {tok!r}")
        if len(set(intents.values())) != len(intents):
            problems.append("duplicate intent texts")
        if problems:
            raise ValueError(f"{fam}: invalid paraphrases: {problems}")
        others = [s for s in STYLE_ORDER if s in intents and s != "formal"]
        k = min(len(others), self.n_variants - 1)
        chosen = ["formal"] + sorted(self.rng.sample(others, k), key=STYLE_ORDER.index)
        return [Variant(s, intents[s], "resolved_by_context" if s == "ambiguous" else "unambiguous") for s in chosen]

    def add(self, template: str, *, task_type: str, category: str, difficulty: str, tables: Sequence[str],
            sql: str, pandas: str, oracle: Callable[[Mapping[str, list[dict[str, Any]]]], dict[str, Any]],
            intents: Mapping[str, str], cols: Sequence[str], fixtures: Sequence[str], rules: Sequence[str],
            grain: Sequence[str], measures: Sequence[str], must: Sequence[str] = (), ctx_tokens: Sequence[str] = (),
            units: str | None = "USD", revenue_basis: str | None = None, order_matters: bool = False,
            compare: Mapping[str, Any] | None = None, context: Mapping[str, Any] | None = None,
            allow_degenerate: bool = False, params: Mapping[str, Any] | None = None) -> TaskSpec:
        fam = f"FCS2-SEC-{self.domain.upper()}-{self.code}{len(self.specs) + 1:04d}"
        ctx = dict(context or {})
        variants = self._variants(fam, intents, cols, must, ctx_tokens, ctx)
        cmp = dict(compare or {})
        if order_matters:
            cmp["order_matters"] = True
        edge = any(f.endswith("__edge") for f in fixtures)
        tags = ["paired_real_world"] + (["financial_edge_case"] if edge else [])
        tid = f"paired.{self.db_id}.{template}"
        spec = TaskSpec(
            family_id=fam, template_id=tid, domain=self.domain, task_type=task_type, task_category=category,
            difficulty=difficulty, tables=list(tables), variants=variants, oracle=oracle, fixtures=list(fixtures),
            schema_id=self.db_id, sql=sql.strip(), pandas=pandas.strip(), corpus_base="paired_financial",
            source=dict(self.source),
            contract={"output_grain": list(grain), "measures": list(measures), "units": units,
                      "currency_basis": "USD" if units and "USD" in units else None, "revenue_basis": revenue_basis,
                      "order_matters": order_matters, "output_columns": list(cols)},
            compare=cmp, rule_ids=list(rules), eval_tags=sorted(tags),
            lineage={"template_id": tid, "params": dict(params or {}),
                     "transformations": ["sec_fsds_interim_1b", "relational_fixture", "independent_oracle",
                                         "paraphrase_check"]},
            business_context=ctx, allow_degenerate=allow_degenerate,
        )
        self.specs.append(spec)
        return spec
