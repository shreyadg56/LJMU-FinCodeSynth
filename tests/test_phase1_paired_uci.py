"""Tests for the UCI Online Retail II paired source (deliverable 1D, ``paired.sources.uci_retail``).

* rule helpers (``_uci_common``) on tiny hand-derived examples;
* the hand-crafted edge fixture: every family that lists it passes both languages, a few
  hand-derived expected values, and deliberately wrong (but plausible) references that fail on it;
* real fixtures built from the 1B parquet (skipped when the git-ignored file is absent);
* provenance / metadata of every spec.
"""
from __future__ import annotations

import dataclasses
import json
import random
import tempfile
import unittest
from pathlib import Path

from fincode_synth.common.env import repo_root
from fincode_synth.execution.compare import compare_results
from fincode_synth.execution.py_runner import PythonSandbox
from fincode_synth.execution.results import frame_result
from fincode_synth.execution.sql_runner import run_sql
from fincode_synth.ingest import uci_retail as ingest
from fincode_synth.paired.sources import _uci_common as h
from fincode_synth.paired.sources import uci_retail as u
from fincode_synth.tasks.build import FixtureSet, validate_family
from fincode_synth.tasks.fixtures import materialise
from fincode_synth.tasks.pipeline import _stable_offset

PARQUET = repo_root() / u.INTERIM / "online_retail_ii.parquet"
MANIFEST = repo_root() / "data" / "manifests" / "uci_online_retail_ii.json"
SEED = 20260201 + _stable_offset(u.DB_ID)  # what `paired.generate` passes to the module


def _specs():
    return u.build_specs({fid: None for fid in (u.FX_Q4, u.FX_H1, u.FX_EDGE)}, random.Random(SEED))


def _find(specs, template, **params):
    hits = [s for s in specs if s.template_id == f"uci.retail.{template}"
            and all(s.lineage["params"].get(k) == v for k, v in params.items())]
    assert len(hits) == 1, (template, params, len(hits))
    return hits[0]


def _row(**kw):
    base = {"line_id": 1, "invoice": "536500", "stock_code": "85123A", "description": "X", "quantity": 1,
            "invoice_date": "2010-12-01 08:26:00", "price": 1.0, "customer_id": 1, "country": "United Kingdom"}
    base.update(kw)
    return base


# ============================================================================== rule helpers
class RuleHelperTests(unittest.TestCase):
    def test_stock_code_classes(self):
        cases = {"85123A": "product", "85123a": "product", "47503J ": "product", "22423": "product",
                 "DCGS0058": "product_nonstandard", "SP1002": "product_nonstandard", "POST": "postage",
                 "DOT": "postage", "C2": "postage", "m": "manual", "M": "manual", "D": "discount",
                 "BANK CHARGES": "fee", "AMAZONFEE": "fee", "B": "adjustment", "PADS": "placeholder",
                 "gift_0001_20": "gift_voucher", "TEST001": "test", "S": "samples", "XYZ": "unknown"}
        for code, want in cases.items():
            self.assertEqual(h.classify_stock_code(code), want, code)
        self.assertTrue(h.is_product_code("47503J "))
        self.assertFalse(h.is_product_code("POST"))

    def test_classifier_matches_1b_on_edge_codes(self):
        for code in {r[1] for r in u.EDGE_LINES}:
            self.assertEqual(h.classify_stock_code(code), ingest.classify_stock_code(code), code)

    def test_pattern_class_and_invoice_parsing(self):
        self.assertEqual(h.pattern_class("85123a"), "standard")
        self.assertEqual(h.pattern_class("DCGS0058"), "nonstandard_merchandise")
        self.assertEqual(h.pattern_class("gift_0001_20"), "service")
        self.assertEqual(h.invoice_prefix("C536503"), "C")
        self.assertEqual(h.invoice_prefix("A536521"), "A")
        self.assertEqual(h.invoice_prefix("536500"), "")
        self.assertEqual(h.invoice_number("C536503"), 536503)

    def test_line_class_precedence(self):
        self.assertEqual(h.line_class(_row(invoice="A1", stock_code="B", price=-10.0)), "bad_debt_adjustment")
        self.assertEqual(h.line_class(_row(invoice="C1", quantity=-2)), "return")
        self.assertEqual(h.line_class(_row(invoice="C1", stock_code="POST", quantity=-1)), "non_product_reversal")
        self.assertEqual(h.line_class(_row(stock_code="POST", quantity=-1)), "non_product")  # not a stock adj.
        self.assertEqual(h.line_class(_row(quantity=-3, price=0.0)), "stock_adjustment")
        self.assertEqual(h.line_class(_row(quantity=2, price=0.0)), "zero_price")
        self.assertEqual(h.line_class(_row(quantity=2, price=1.25)), "sale")

    def test_dates(self):
        self.assertEqual(h.week_start("2011-01-02 10:00:00"), "2010-12-27")  # Sunday -> previous Monday
        self.assertEqual(h.week_start("2011-01-03 10:00:00"), "2011-01-03")
        self.assertEqual(h.iso_weekday("2011-01-02 10:00:00"), 7)
        self.assertEqual(h.quarter_of("2010-12-31 23:58:00"), "2010-Q4")
        self.assertEqual(h.quarter_of("2011-04-01 08:00:00"), "2011-Q2")
        self.assertEqual(h.prev_month("2011-01"), "2010-12")
        self.assertEqual(h.hour_of("2011-02-01 00:01:00"), 0)

    def test_descriptions_and_duplicates(self):
        self.assertEqual(h.std_description("  white   hanging heart "), "WHITE HANGING HEART")
        self.assertIsNone(h.std_description(None))
        rows = [_row(line_id=1, description=None, customer_id=None), _row(line_id=2, description=None, customer_id=None),
                _row(line_id=3, description="X "), _row(line_id=4)]
        sizes = sorted(len(g) for g in h.dup_groups(rows).values())
        self.assertEqual(sizes, [1, 1, 2])  # NULL = NULL; a trailing blank breaks equality

    def test_arithmetic(self):
        self.assertIsNone(h.ratio(1, 0))
        self.assertEqual(h.ratio(1, 4), 0.25)
        self.assertAlmostEqual(h.growth_pct(110.0, 100.0), 10.0)
        self.assertIsNone(h.growth_pct(1.0, 0.0))
        self.assertIsNone(h.growth_pct(1.0, None))
        self.assertEqual(h.top_n([("b", 16.5), ("a", 16.499999999), ("c", 20.0)], 2), [("c", 20.0), ("a", 16.499999999)])

    def test_orders(self):
        t = {"transactions": [
            _row(line_id=1, invoice="1", quantity=2, price=1.5, invoice_date="2011-01-31 23:59:00"),
            _row(line_id=2, invoice="1", stock_code="POST", quantity=1, price=18.0, invoice_date="2011-02-01 00:01:00"),
            _row(line_id=3, invoice="2", quantity=1, price=0.0),           # zero-price only: not an order
            _row(line_id=4, invoice="3", stock_code="C2", price=50.0),     # carriage only: not an order
        ]}
        orders = h.orders_of(h.prep(t))
        self.assertEqual(list(orders), ["1"])
        o = orders["1"]
        self.assertEqual((o["order_ts"], o["value"], o["units"], o["sale_lines"]), ("2011-01-31 23:59:00", 3.0, 2, 1))


# ============================================================================== edge fixture
WRONG_NET_SQL = ("SELECT strftime('%Y-%m', invoice_date) AS month, SUM(quantity * price) AS net_product_sales\n"
                 "FROM transactions\nWHERE substr(invoice, 1, 1) <> 'A' AND country = 'United Kingdom'\nGROUP BY 1")
WRONG_MOM_SQL = (u.SQL_LINES + ",\nm AS (SELECT month, SUM(line_value) AS net FROM lines "
                 "WHERE line_type IN ('sale', 'return') GROUP BY month)\n"
                 "SELECT month, net, LAG(net) OVER (ORDER BY month) AS prior,\n"
                 "       100.0 * (net - LAG(net) OVER (ORDER BY month)) / LAG(net) OVER (ORDER BY month) AS growth\nFROM m")


class EdgeFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.edge = u.edge_fixture()
        d = Path(cls.tmp.name) / u.FX_EDGE
        materialise(cls.edge, d)
        cls.fs = FixtureSet({u.FX_EDGE: (cls.edge, d)})
        cls.specs = _specs()
        cls.sb = PythonSandbox()
        cls.sb.start()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        cls.tmp.cleanup()

    def on_edge(self, spec, **changes):
        return validate_family(dataclasses.replace(spec, fixtures=[u.FX_EDGE], **changes), self.fs, self.sb)

    def expected(self, spec):
        return spec.oracle(self.edge.rows())["rows"]

    def test_edge_fixture_shape(self):
        rows = self.edge.tables["transactions"].rows
        self.assertEqual(len({r["line_id"] for r in rows}), len(rows))
        self.assertFalse([r for r in rows if r["invoice_date"].endswith("00:00:00")])  # no midnight stamps
        codes = {r["stock_code"] for r in self.edge.tables["stock_code_types"].rows}
        self.assertEqual(codes, {r["stock_code"] for r in rows})
        months = {r["invoice_date"][:7] for r in rows}
        self.assertEqual(months, {"2010-12", "2011-01", "2011-02", "2011-04"})  # March deliberately missing

    def test_every_edge_family_passes_both_languages(self):
        on_edge = [s for s in self.specs if u.FX_EDGE in s.fixtures]
        self.assertGreaterEqual(len(on_edge), 90)
        for s in on_edge:
            with self.subTest(family=s.family_id, template=s.template_id):
                rep = self.on_edge(s)
                for lang in ("sql", "python"):
                    self.assertTrue(rep.passed(lang), (lang, rep.gates[lang],
                                                       {k: v["reason"] for k, v in rep.runs[lang].items()}))

    def test_sql_and_pandas_agree_on_edge(self):
        from fincode_synth.tasks.fixtures import pandas_tables

        d = self.fs.get(u.FX_EDGE)[1]
        for s in self.specs:
            if u.FX_EDGE not in s.fixtures:
                continue
            with self.subTest(family=s.family_id):
                a = run_sql(s.sql, d / "fixture.sqlite")
                b = self.sb.run(s.pandas, fixture_dir=d, tables=pandas_tables(self.edge, s.tables))
                self.assertTrue(a.ok and b.ok, (a.error, b.error))
                ok, why = compare_results(b.result, a.result, s.compare)
                self.assertTrue(ok, why)

    def test_hand_derived_expectations(self):
        s = self.specs
        # 6 customer returns: 3 exact offsets (500 x 2.08, 12 x 2.55, 3 x 12.75); the partial return and the
        # two returns with no earlier sale (customer never bought / cancellation before the sale) are not
        self.assertEqual(self.expected(_find(s, "offset_pair_matching", grain=None)), [[6, 3, 1108.85]])
        self.assertEqual(self.expected(_find(s, "unmatched_returns", grain=None)), [[6, 2, 14.26, 1]])
        # 4 exact-duplicate groups incl. two with NULL keys; the trailing-blank near duplicate is not one
        dup = self.expected(_find(s, "duplicate_lines_report", variant="overall"))
        self.assertEqual(dup[0][:2], [4, 4])
        self.assertAlmostEqual(dup[0][2], 15.0 + 16.5 + 0.0 + 30.6)
        # April has no prior because March is a gap month
        mom = {r[0]: r for r in self.expected(_find(s, "mom_growth", scope="all"))}
        self.assertIsNone(mom["2011-04"][2])
        self.assertIsNone(mom["2011-04"][3])
        # the invoice spanning midnight / month-end is one January order
        ts = self.expected(_find(s, "invoice_multi_timestamp", variant="summary"))
        self.assertEqual(ts, [[1, 1, 1]])
        # ranking tie at 16.5 broken by customer_id ascending
        top = [r[0] for r in self.expected(_find(s, "top_customers_by_net_spend", n=10, scope="all"))]
        self.assertLess(top.index(90008), top.index(90009))
        # the TRIM/UPPER note merge: 'damaged' + ' DAMAGED ' -> one note
        notes = {r[0]: r for r in self.expected(_find(s, "stock_adjustment_lines", variant="note"))}
        self.assertEqual(notes["DAMAGED"][1:], [2, -5])

    # ------------------------------------------------------------- plausible-but-wrong references
    def test_wrong_net_sales_including_non_product_codes_fails(self):
        rep = self.on_edge(_find(self.specs, "net_sales_by_month", scope="uk"), sql=WRONG_NET_SQL)
        self.assertTrue(rep.runs["sql"][u.FX_EDGE]["ok"])
        self.assertFalse(rep.gates["sql"]["financial_correctness"])

    def test_wrong_duplicate_count_dropping_null_keys_fails(self):
        spec = _find(self.specs, "duplicate_lines_report", variant="overall")
        wrong = spec.pandas.replace(", dropna=False", "")
        self.assertNotEqual(wrong, spec.pandas)
        rep = self.on_edge(spec, pandas=wrong)
        self.assertTrue(rep.runs["python"][u.FX_EDGE]["ok"])
        self.assertFalse(rep.gates["python"]["financial_correctness"])
        self.assertTrue(rep.passed("sql"))

    def test_wrong_mom_with_lag_over_gap_month_fails(self):
        rep = self.on_edge(_find(self.specs, "mom_growth", scope="all"), sql=WRONG_MOM_SQL)
        self.assertTrue(rep.runs["sql"][u.FX_EDGE]["ok"])
        self.assertFalse(rep.gates["sql"]["financial_correctness"])

    def test_wrong_offset_matching_without_date_order_fails(self):
        spec = _find(self.specs, "offset_pair_matching", grain=None)
        wrong = spec.sql.replace(" AND k.first_sale <= r.invoice_date", "")
        self.assertNotEqual(wrong, spec.sql)
        rep = self.on_edge(spec, sql=wrong)
        self.assertFalse(rep.gates["sql"]["financial_correctness"])


# ============================================================================== real fixtures
@unittest.skipUnless(PARQUET.exists(), "1B UCI parquet not available (git-ignored data/interim)")
class RealFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.q4, cls.h1 = u.real_fixtures(SEED)

    def test_periods_and_overlap_rule(self):
        q4 = self.q4.tables["transactions"].rows
        h1 = self.h1.tables["transactions"].rows
        self.assertTrue(all("2010-10-01" <= r["invoice_date"] < "2011-01-01" for r in q4))
        self.assertTrue(all("2011-01-01" <= r["invoice_date"] < "2011-07-01" for r in h1))
        self.assertGreater(len(q4), 100_000)
        self.assertGreater(len(h1), 50_000)
        _, n_overlap = u._read_real()
        self.assertEqual(n_overlap, 22_523)
        # after the overlap rule only the earlier sheet's copy of 2010-12-01..09 20:01 remains
        dec = [r for r in q4 if "2010-12-01" <= r["invoice_date"] <= "2010-12-09 20:01:00"]
        self.assertEqual(len(dec), n_overlap)
        self.assertIn("A528059", {r["invoice"] for r in q4})

    def test_sample_keeps_whole_invoices_and_is_deterministic(self):
        df, _ = u._read_real()
        h1 = df[(df["invoice_date"] >= "2011-01-01") & (df["invoice_date"] < "2011-07-01")]
        full = h1.groupby("invoice").size().to_dict()
        got: dict[str, int] = {}
        for r in self.h1.tables["transactions"].rows:
            got[r["invoice"]] = got.get(r["invoice"], 0) + 1
        self.assertTrue(all(full[k] == v for k, v in got.items()))
        again = u.real_fixtures(SEED)[1].tables["transactions"].rows
        self.assertEqual([r["line_id"] for r in again], [r["line_id"] for r in self.h1.tables["transactions"].rows])

    def test_stock_code_types_match_1b(self):
        for fx in (self.q4, self.h1):
            for r in fx.tables["stock_code_types"].rows:
                self.assertEqual(r["code_type"], ingest.classify_stock_code(r["stock_code"]), r["stock_code"])

    def test_lag_reference_is_plausible_on_real_data(self):
        """The LAG shortcut is right on the gap-free real quarter - only the edge fixture exposes it."""
        spec = _find(_specs(), "mom_growth", scope="all")
        with tempfile.TemporaryDirectory() as tmp:
            materialise(self.q4, tmp)
            run = run_sql(WRONG_MOM_SQL, Path(tmp) / "fixture.sqlite")
        exp = spec.oracle(self.q4.rows())
        ok, why = compare_results(run.result, frame_result(exp["columns"], exp["rows"]), spec.compare)
        self.assertTrue(ok, why)


# ============================================================================== provenance
class SpecMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = _specs()
        cls.edge_rows = u.edge_fixture().rows()

    def test_source(self):
        self.assertEqual(u.SOURCE["data_origin"], "derived")
        self.assertEqual(u.SOURCE["license"], "CC BY 4.0")
        self.assertTrue(u.SOURCE["url"].startswith("https://archive.ics.uci.edu/dataset/502"))
        for s in self.specs:
            self.assertEqual(s.source, u.SOURCE)

    @unittest.skipUnless(MANIFEST.exists(), "1B manifest missing")
    def test_source_matches_1b_manifest(self):
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))["revision"]["mirror"]
        self.assertIn(m["sha"], u.SOURCE["source_version"])
        self.assertIn(m["hf_repo"], u.SOURCE["source_version"])
        self.assertIn(m["sha256"], u.SOURCE["notes"])

    def test_counts_rules_and_tags(self):
        self.assertTrue(90 <= len(self.specs) <= 130, len(self.specs))
        self.assertGreaterEqual(len({s.template_id for s in self.specs}), 25)
        self.assertEqual(len({s.family_id for s in self.specs}), len(self.specs))
        self.assertTrue(all(k.startswith("UCI-") for k in u.RULES))
        self.assertFalse([k for k, r in u.RULES.items() if not r["applies_to"]])
        for s in self.specs:
            self.assertTrue(set(s.rule_ids) <= set(u.RULES), s.family_id)
            self.assertEqual(s.fixtures[:2], [u.FX_Q4, u.FX_H1])
            edge = u.FX_EDGE in s.fixtures
            self.assertEqual(s.eval_tags, ["paired_real_world"] + (["financial_edge_case"] if edge else []))
            self.assertEqual(s.variants[0].style, "formal")
            self.assertGreaterEqual(len(s.variants), 4)
            for v in s.variants:
                self.assertEqual(v.ambiguity_status == "resolved_by_context", v.style == "ambiguous")

    def test_intents_name_output_columns_in_order(self):
        for s in self.specs:
            cols = ", ".join(s.oracle(self.edge_rows)["columns"])
            for v in s.variants:
                self.assertIn(cols, v.text, (s.family_id, v.style))
            if s.compare.get("order_matters"):
                self.assertIn("ascending", s.variants[0].text)

    def test_no_fabricated_profit_or_budget_tasks(self):
        for s in self.specs:
            for v in s.variants:
                low = v.text.lower()
                for word in ("gross profit", "margin", "budget", "cogs", "cost of goods"):
                    self.assertNotIn(word, low, (s.family_id, v.style))


if __name__ == "__main__":
    unittest.main()
