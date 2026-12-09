"""Tests for the SEC Financial Statement Data Sets paired source (deliverable 1D).

* ``HandDerivedRuleTests`` – a tiny hand-made filing set (no external data) whose expected values were
  worked out by hand: amendments, identical / conflicting duplicates, segment, co-registrant, non-USD,
  quarterly and 10-Q rows, tag precedence, prior-year comparatives and restatements. The oracle
  (:class:`FactBook`) and the shared SQL / Pandas resolution code are both checked against them.
* ``SecSourceTests`` (needs the git-ignored 1B extract ``data/interim/sec_fsds``) – fixture
  construction, oracle versus the independent 1B ``annual_metrics`` table, hand-checked edge-fixture
  values, every family validated end to end, determinism, record validity and deliberately wrong
  references that must fail.
"""
from __future__ import annotations

import dataclasses
import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fincode_synth.common.records import model_input, validate_record
from fincode_synth.execution.py_runner import PythonSandbox
from fincode_synth.execution.sql_runner import run_sql
from fincode_synth.paired.sources import _sec_common as C
from fincode_synth.paired.sources import sec_financials as S
from fincode_synth.tasks.build import FixtureSet, emit_records, validate_family
from fincode_synth.tasks.fixtures import Fixture, Table, materialise, pandas_tables
from fincode_synth.tasks.pipeline import _stable_offset

M = 1_000_000


def _tiny() -> Fixture:
    """Two companies; values in USD millions. Expected results are derived by hand in the tests."""
    sch = S._schema()
    companies = [{"cik": 1, "ticker": "AAA", "name": "Aaa Corp", "sector": "Industrials", "fye": "1231"},
                 {"cik": 2, "ticker": "BBB", "name": "Bbb Inc", "sector": "Health Care", "fye": "0131"}]
    subs = [
        {"adsh": "A1", "cik": 1, "form": "10-K", "fp": "FY", "fy": 2023, "period": "2023-12-31", "fye": "1231",
         "filed": "2024-02-10", "is_amendment": False},
        {"adsh": "A2", "cik": 1, "form": "10-K/A", "fp": "FY", "fy": 2023, "period": "2023-12-31", "fye": "1231",
         "filed": "2024-04-01", "is_amendment": True},
        {"adsh": "A3", "cik": 1, "form": "10-K", "fp": "FY", "fy": 2024, "period": "2024-12-31", "fye": "1231",
         "filed": "2025-02-10", "is_amendment": False},
        {"adsh": "Q1", "cik": 1, "form": "10-Q", "fp": "Q3", "fy": 2024, "period": "2024-09-30", "fye": "1231",
         "filed": "2024-11-01", "is_amendment": False},
        {"adsh": "B1", "cik": 2, "form": "10-K", "fp": "FY", "fy": 2023, "period": "2024-01-31", "fye": "0131",
         "filed": "2024-03-20", "is_amendment": False},
    ]

    def f(adsh, tag, ddate, qtrs, value, uom="USD", coreg=None, segments=None):
        return {"adsh": adsh, "tag": tag, "ddate": ddate, "qtrs": qtrs, "uom": uom, "coreg": coreg,
                "segments": segments, "value": float(value * M)}
    facts = [
        f("A1", "Revenues", "2023-12-31", 4, 100), f("A2", "Revenues", "2023-12-31", 4, 110),  # amendment wins
        f("A1", "NetIncomeLoss", "2023-12-31", 4, 10),  # not in the 10-K/A -> stays
        f("A1", "Assets", "2023-12-31", 0, 500), f("A1", "Assets", "2022-12-31", 0, 450),  # comparative
        f("A1", "Assets", "2023-12-31", 0, 900, coreg="SubLLC"),  # co-registrant -> excluded
        f("A1", "Revenues", "2023-12-31", 4, 60, segments="Segment=A"),  # segment -> excluded
        f("A3", "Revenues", "2024-12-31", 4, 120), f("A3", "Revenues", "2024-12-31", 4, 120),  # identical dup
        f("A3", "RevenueFromContractWithCustomerExcludingAssessedTax", "2024-12-31", 4, 119),  # lower precedence
        f("A3", "Revenues", "2023-12-31", 4, 115),  # FY2023 comparative in FY2024 10-K -> restated (+5)
        f("A3", "NetIncomeLoss", "2024-12-31", 4, 12), f("A3", "NetIncomeLoss", "2024-12-31", 4, 13),  # conflict
        f("A3", "Assets", "2024-12-31", 0, 600), f("A3", "Assets", "2024-12-31", 0, 700, uom="EUR"),  # non-USD
        f("A3", "Revenues", "2024-12-31", 1, 30),  # quarterly fact in a 10-K -> excluded
        f("A3", "CostOfGoodsAndServicesSold", "2024-12-31", 4, 70),  # cost of revenue fallback tag
        f("Q1", "Assets", "2024-09-30", 0, 580),  # 10-Q -> excluded
        f("B1", "RevenueFromContractWithCustomerExcludingAssessedTax", "2024-01-31", 4, 40),  # fallback revenue
        f("B1", "Revenues", "2024-01-31", 4, 0, uom="EUR"),  # non-USD, must not win precedence
        f("B1", "NetIncomeLoss", "2024-01-31", 4, -5),
    ]
    tags = [{"tag": t, "version": "us-gaap/2024", "tlabel": t, "iord": "I" if p == "instant" else "D", "crdr": None,
             "datatype": "monetary", "statement": st} for t, (p, st) in sorted(S.TAGS.items())]
    data = {"companies": companies, "submissions": subs, "facts": S._number_facts(facts), "tags": tags}
    return Fixture("sec_fsds__tiny", {n: Table(n, sch[n], data[n]) for n in sch}, "hand-derived", kind="edge")


#: hand-derived resolved current values (cik, fy, metric) -> (USD millions, tag)
TINY_EXPECTED_MV = {
    (1, 2023, "revenue"): (110, "Revenues"), (1, 2023, "net_income"): (10, "NetIncomeLoss"),
    (1, 2023, "total_assets"): (500, "Assets"), (1, 2024, "revenue"): (120, "Revenues"),
    (1, 2024, "total_assets"): (600, "Assets"), (1, 2024, "cost_of_revenue"): (70, "CostOfGoodsAndServicesSold"),
    (2, 2023, "revenue"): (40, "RevenueFromContractWithCustomerExcludingAssessedTax"),
    (2, 2023, "net_income"): (-5, "NetIncomeLoss"),
}
TINY_METRICS = ["revenue", "net_income", "total_assets", "cost_of_revenue"]


class HandDerivedRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = _tiny()
        cls.book = C.FactBook(cls.fx.rows())
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name) / "tiny"
        materialise(cls.fx, cls.dir)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_oracle_rules(self):
        b = self.book
        got = {(c, y, m): (b.metric(c, y, m)[0] / M, b.metric(c, y, m)[1])
               for (c, y) in b.company_years() for m in TINY_METRICS if b.metric(c, y, m)}
        self.assertEqual(got, TINY_EXPECTED_MV)
        self.assertIsNone(b.current(1, 2024, "NetIncomeLoss"))  # conflicting duplicate -> unusable
        self.assertEqual(len(b.conflicts), 1)
        self.assertEqual(b.prior_year(1, 2023, "Assets"), 450 * M)  # opening balance = comparative
        self.assertEqual(b.next_comparative(1, 2023, "Revenues"), 115 * M)  # restated vs 110
        self.assertEqual(b.filers(2024), [1])  # the 10-Q is not an annual filing
        self.assertEqual(C.minus_year("2024-01-31"), "2023-01-31")

    def test_sql_resolution_matches_hand_derived(self):
        sql = C.sql_current(TINY_METRICS) + "\nSELECT cik, fy, metric, tag, value FROM mv"
        run = run_sql(sql, self.dir / "fixture.sqlite")
        self.assertTrue(run.ok, run.error)
        got = {(r[0], r[1], r[2]): (r[4] / M, r[3]) for r in run.result["rows"]}
        self.assertEqual(got, TINY_EXPECTED_MV)

    def test_pandas_resolution_matches_hand_derived(self):
        code = C.py_current(TINY_METRICS) + "\nresult = mv"
        with PythonSandbox() as sb:
            run = sb.run(code, fixture_dir=self.dir, tables=pandas_tables(self.fx, ["facts", "submissions"]))
        self.assertTrue(run.ok, run.error)
        got = {(r[0], r[1], r[2]): (r[4] / M, r[3]) for r in run.result["rows"]}
        self.assertEqual(got, TINY_EXPECTED_MV)

    def test_all_dates_resolution(self):
        sql = C.sql_all_dates(statement="*") + "\nSELECT cik, fy, tag, ddate, value FROM rv WHERE tag = 'Revenues'"
        run = run_sql(sql, self.dir / "fixture.sqlite")
        self.assertTrue(run.ok, run.error)
        got = sorted((r[0], r[1], r[3], r[4] / M) for r in run.result["rows"])
        self.assertEqual(got, [(1, 2023, "2023-12-31", 110.0), (1, 2024, "2023-12-31", 115.0),
                               (1, 2024, "2024-12-31", 120.0)])


@unittest.skipUnless(S.interim_available(), "needs data/interim/sec_fsds (1B SEC extract)")
class SecSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = 20260201 + _stable_offset(S.DB_ID)  # the module seed run_pipeline uses by default
        cls.fxs = {f.fixture_id: f for f in S.build_fixtures(cls.seed)}
        cls.specs = S.build_specs(cls.fxs, random.Random(cls.seed))
        cls.tmp = tempfile.TemporaryDirectory()
        items = {}
        for fid, fx in cls.fxs.items():
            d = Path(cls.tmp.name) / fid
            materialise(fx, d)
            items[fid] = (fx, d)
        cls.fixtures = FixtureSet(items)
        cls.sb = PythonSandbox()
        cls.sb.start()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        cls.tmp.cleanup()

    def spec(self, template: str, **params):
        for s in self.specs:
            if s.template_id.endswith("." + template) and all(s.lineage["params"].get(k) == v for k, v in params.items()):
                return s
        raise KeyError((template, params))

    # ------------------------------------------------------------------ fixtures
    def test_fixture_shapes(self):
        ra, rs, ed = (self.fxs[f"sec_fsds__{k}"] for k in ("real_all", "real_subset", "edge"))
        self.assertEqual(len(ra.tables["companies"].rows), 28)
        self.assertEqual(len(ra.tables["submissions"].rows), 112)
        self.assertEqual(len(rs.tables["companies"].rows), S.SUBSET_SIZE)
        self.assertTrue(all(s["fy"] >= 2022 for s in rs.tables["submissions"].rows))
        self.assertEqual({c["cik"] for c in ed.tables["companies"].rows} & {c["cik"] for c in ra.tables["companies"].rows},
                         set())
        self.assertEqual(ra.kind, "real_sample")
        self.assertEqual(ed.kind, "edge")

    def test_real_rows_are_copied_not_fabricated(self):
        import pandas as pd

        fac = pd.read_parquet(S.INTERIM_DIR / "facts.parquet")
        interim = sorted((r.adsh, r.tag, S._iso(r.ddate), int(r.qtrs), float(r.value)) for r in fac.itertuples())
        mine = sorted((f["adsh"], f["tag"], f["ddate"], f["qtrs"], f["value"])
                      for f in self.fxs["sec_fsds__real_all"].tables["facts"].rows)
        self.assertEqual(mine, interim)

    def test_oracle_agrees_with_1b_annual_metrics(self):
        """The 1B ingest computed annual_metrics independently (original 10-K, METRIC_TAGS order)."""
        import pandas as pd

        am = pd.read_parquet(S.INTERIM_DIR / "annual_metrics.parquet")
        b = C.FactBook(self.fxs["sec_fsds__real_all"].rows())
        n = 0
        for r in am[am["metric"].isin(list(C.METRICS))].itertuples():
            self.assertEqual(b.metric(int(r.cik), int(r.fy), r.metric), (float(r.value), r.tag_used), r)
            nxt = b.next_comparative(int(r.cik), int(r.fy), r.tag_used)
            exp = None if pd.isna(r.value_next_comparative) else float(r.value_next_comparative)
            self.assertEqual(nxt, exp, r)
            n += 1
        mine = sum(1 for (c, y) in b.company_years() for m in C.METRICS if b.metric(c, y, m))
        self.assertEqual(mine, n)

    def test_edge_fixture_hand_checked_values(self):
        b = C.FactBook(self.fxs["sec_fsds__edge"].rows())
        ald, brc, ced, dgw, elm, fir = 9900001, 9900002, 9900003, 9900004, 9900005, 9900006
        self.assertEqual(b.metric(ald, 2023, "revenue"), (1250 * M, "Revenues"))  # 10-K/A supersedes 1210
        self.assertEqual(b.mval(ald, 2023, "operating_income"), 150 * M)  # not in the 10-K/A -> original
        self.assertEqual(b.mval(ald, 2022, "revenue"), 1100 * M)  # identical duplicate collapsed, segment ignored
        self.assertEqual(b.mval(ald, 2024, "total_assets"), 2600 * M)  # co-registrant row ignored
        self.assertEqual(b.mval(ald, 2024, "revenue"), 1300 * M)  # qtrs = 1 row ignored
        self.assertIsNone(b.mval(brc, 2022, "net_income"))  # conflicting duplicate
        self.assertEqual(b.metric(brc, 2022, "revenue")[1], "RevenueFromContractWithCustomerExcludingAssessedTax")
        self.assertEqual(b.fy_period[(brc, 2022)], "2023-01-31")  # prior_year convention
        self.assertEqual(b.mval(ced, 2023, "revenue"), 500 * M)  # EUR fact ignored
        self.assertEqual(b.mval(dgw, 2022, "revenue"), 0.0)
        self.assertEqual(b.metric(elm, 2021, "revenue"), (700 * M, "SalesRevenueNet"))
        self.assertEqual(b.metric(elm, 2024, "revenue"), (800 * M, "Revenues"))  # beats RFCWC 790
        self.assertEqual(b.prior_year(elm, 2023, "Assets"), 2050 * M)  # restated comparative, not 2000
        self.assertEqual(b.next_comparative(elm, 2022, "Revenues"), 745 * M)
        self.assertEqual(b.next_comparative(ald, 2023, "Revenues"), 1250 * M)  # amendment -> not a restatement
        self.assertNotIn(2021, {y for (c, y) in b.company_years() if c == fir})

    # ------------------------------------------------------------------ specs
    def test_spec_inventory(self):
        self.assertEqual(len(self.specs), 82)
        self.assertEqual(len({s.template_id for s in self.specs}), 37)
        real = {"sec_fsds__real_all", "sec_fsds__real_subset"}
        for s in self.specs:
            self.assertTrue(real <= set(s.fixtures), s.family_id)
            self.assertEqual(s.source, S.SOURCE)
            self.assertEqual(s.corpus_base, "paired_financial")
            self.assertTrue(set(s.rule_ids) <= set(S.RULES), s.family_id)
            edge = "sec_fsds__edge" in s.fixtures
            self.assertEqual(s.eval_tags, sorted(["paired_real_world"] + (["financial_edge_case"] if edge else [])))
            self.assertEqual(len(s.variants), 4)
            self.assertEqual(s.variants[0].style, "formal")
        self.assertTrue(all(r.startswith("SEC-") for r in S.RULES))

    def test_build_specs_deterministic(self):
        again = S.build_specs({f.fixture_id: f for f in S.build_fixtures(self.seed)}, random.Random(self.seed))
        key = lambda ss: [(s.family_id, s.sql, s.pandas, [(v.style, v.text) for v in s.variants], s.fixtures)
                          for s in ss]
        self.assertEqual(key(again), key(self.specs))

    def test_every_family_validates_and_records_are_valid(self):
        for s in self.specs:
            rep = validate_family(s, self.fixtures, self.sb)
            for lang in ("sql", "python"):
                self.assertTrue(rep.passed(lang), (s.family_id, lang, rep.gates[lang],
                                                   {f: r["reason"] for f, r in rep.runs[lang].items()}))
        s = self.spec("roa", fy=2023)
        s = dataclasses.replace(s, lineage={**s.lineage, "generator": "test", "generator_version": "0"})
        recs = emit_records(s, validate_family(s, self.fixtures, self.sb), self.fixtures)
        self.assertEqual(len(recs), 8)
        for r in recs:
            self.assertEqual(validate_record(r), [], r["task_id"])
            self.assertNotIn("ROW_NUMBER", json.dumps(model_input(r)))

    # ------------------------------------------------------------------ deliberately wrong references
    def _fails(self, spec, lang: str, code: str) -> dict[str, bool]:
        bad = dataclasses.replace(spec, **({"sql": code} if lang == "sql" else {"pandas": code}))
        self.assertNotEqual(code, spec.sql if lang == "sql" else spec.pandas)
        rep = validate_family(bad, self.fixtures, self.sb)
        self.assertFalse(rep.gates[lang]["financial_correctness"])
        return {f.split("__")[1]: r["match"] for f, r in rep.runs[lang].items()}

    def test_wrong_reference_ignoring_amendments_fails_on_edge(self):
        s = self.spec("annual_metric_by_company", metric="revenue", fy=2023)
        m = self._fails(s, "sql", s.sql.replace("s.form IN ('10-K', '10-K/A')", "s.form = '10-K'"))
        self.assertEqual(m, {"real_all": True, "real_subset": True, "edge": False})

    def test_wrong_reference_summing_instants_across_years_fails(self):
        s = self.spec("sector_total", metric="total_assets", fy=2024)
        m = self._fails(s, "python", s.pandas.replace("(mv['fy'] == 2024)", "(mv['fy'] >= 2021)"))
        self.assertFalse(m["real_all"])
        self.assertFalse(m["edge"])

    def test_wrong_reference_using_next_year_comparative_as_current_fails(self):
        s = self.spec("annual_metric_by_company", metric="revenue", fy=2023)
        wrong = (s.sql.replace("AND f.ddate = s.period", "AND f.ddate = date(s.period, '-1 year')")
                 .replace("m.fy = 2023", "m.fy = 2024"))
        m = self._fails(s, "sql", wrong)
        self.assertFalse(m["real_all"])  # PFE's FY2023 revenue was restated in its FY2024 10-K

    def test_wrong_reference_opening_balance_from_prior_filing_fails(self):
        s = self.spec("roa", fy=2023)
        wrong = s.sql.replace("o.fy = b.fy AND o.tag = b.tag AND o.ddate = date(b.period, '-1 year')",
                              "o.fy = b.fy - 1 AND o.tag = b.tag AND o.ddate = o.period")
        m = self._fails(s, "sql", wrong)
        self.assertFalse(m["edge"])  # ELMW opening assets restated 2000 -> 2050

    def test_wrong_reference_keeping_conflicting_duplicates_fails(self):
        s = self.spec("net_margin", fy=2022)
        m = self._fails(s, "sql", s.sql.replace("HAVING MIN(value) = MAX(value)", ""))
        self.assertEqual(m, {"real_all": True, "real_subset": True, "edge": False})


if __name__ == "__main__":
    unittest.main()
