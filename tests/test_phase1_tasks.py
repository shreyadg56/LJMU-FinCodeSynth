"""Tests for the task framework: typed fixtures, oracle validation and record emission.

Uses the worked example from the curation options (C §3.8): net sales by region over a fixture
with a cancelled transaction, a null amount and a duplicate row, expected North 1,300 / South 700.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fincode_synth.common.records import model_input, validate_record
from fincode_synth.execution.py_runner import PythonSandbox
from fincode_synth.tasks.build import FixtureSet, emit_records, is_degenerate, validate_family
from fincode_synth.tasks.fixtures import Column, Fixture, Table, materialise
from fincode_synth.tasks.grounding import ungrounded_labels
from fincode_synth.tasks.spec import TaskSpec, Variant

COLS = [
    Column("txn_id", "text", "transaction id", nullable=False, primary_key=True, additivity="identifier"),
    Column("region", "text", "sales region", nullable=False, allowed_values=("North", "South")),
    Column("net_amount", "decimal", "net sales amount", unit="GBP", additivity="additive"),
    Column("status", "text", "posting status", nullable=False, allowed_values=("completed", "cancelled")),
]


def _fixture(fid, rows):
    return Fixture(fid, {"sales": Table("sales", COLS, rows, "sales lines")})


def oracle(t):
    totals = {}
    for r in t["sales"]:
        if r["status"] != "completed" or r["net_amount"] is None:
            continue
        totals[r["region"]] = totals.get(r["region"], 0.0) + r["net_amount"]
    return {"columns": ["region", "net_sales"], "rows": [[k, round(v, 2)] for k, v in sorted(totals.items())]}


SQL = ("SELECT region, ROUND(SUM(net_amount), 2) AS net_sales FROM sales "
       "WHERE status = 'completed' AND net_amount IS NOT NULL GROUP BY region")
PANDAS = ("done = sales[(sales['status'] == 'completed') & sales['net_amount'].notna()]\n"
          "result = done.groupby('region', as_index=False)['net_amount'].sum().round(2)")
WRONG_PANDAS = "result = sales.groupby('region', as_index=False)['net_amount'].sum()"


class TaskFrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        clean = _fixture("clean", [
            {"txn_id": "T1", "region": "North", "net_amount": 1000.0, "status": "completed"},
            {"txn_id": "T2", "region": "North", "net_amount": 300.0, "status": "completed"},
            {"txn_id": "T3", "region": "South", "net_amount": 700.0, "status": "completed"},
        ])
        edge = _fixture("edge", [
            {"txn_id": "T1", "region": "North", "net_amount": 1000.0, "status": "completed"},
            {"txn_id": "T2", "region": "North", "net_amount": 300.0, "status": "completed"},
            {"txn_id": "T3", "region": "South", "net_amount": 700.0, "status": "completed"},
            {"txn_id": "T4", "region": "South", "net_amount": 250.0, "status": "cancelled"},
            {"txn_id": "T5", "region": "North", "net_amount": None, "status": "completed"},
        ])
        items = {}
        for fx in (clean, edge):
            d = root / fx.fixture_id
            materialise(fx, d)
            items[fx.fixture_id] = (fx, d)
        cls.fixtures = FixtureSet(items)
        cls.sb = PythonSandbox()
        cls.sb.start()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        cls.tmp.cleanup()

    def spec(self, pandas=PANDAS):
        return TaskSpec(
            family_id="FCS2-TEST-RET-0001", template_id="test.net_sales_by_region", domain="retail",
            task_type="net_sales_by_dimension", task_category="aggregation", difficulty="basic",
            tables=["sales"], variants=[Variant("formal", "Report net sales by region, excluding cancelled sales."),
                                        Variant("conversational", "how much did each region sell, ignoring cancellations?")],
            oracle=oracle, fixtures=["clean", "edge"], schema_id="test_sales", sql=SQL, pandas=pandas,
            source={"dataset": "unit-test", "license": "MIT", "data_origin": "synthetic"},
            contract={"output_grain": ["region"], "measures": ["net_sales"], "units": "GBP"},
            lineage={"generator": "test", "generator_version": "0"},
        )

    def test_sqlite_typed_ddl(self):
        con = sqlite3.connect(self.fixtures.get("clean")[1] / "fixture.sqlite")
        ddl = con.execute("SELECT sql FROM sqlite_master WHERE name='sales'").fetchone()[0]
        con.close()
        self.assertIn("PRIMARY KEY", ddl)
        self.assertIn('"net_amount" REAL', ddl)
        self.assertIn("CHECK", ddl)

    def test_valid_family_passes_all_gates(self):
        rep = validate_family(self.spec(), self.fixtures, self.sb)
        self.assertEqual(rep.expected["edge"]["rows"], [["North", 1300.0], ["South", 700.0]])
        for lang in ("sql", "python"):
            self.assertTrue(rep.passed(lang), (lang, rep.gates[lang], rep.runs[lang]))

    def test_wrong_reference_fails_on_edge_fixture(self):
        rep = validate_family(self.spec(WRONG_PANDAS), self.fixtures, self.sb)
        self.assertFalse(rep.gates["python"]["financial_correctness"])
        self.assertTrue(rep.runs["python"]["clean"]["match"])
        self.assertFalse(rep.runs["python"]["edge"]["match"])

    def test_records_valid_and_prompt_hygiene(self):
        spec = self.spec()
        recs = emit_records(spec, validate_family(spec, self.fixtures, self.sb), self.fixtures)
        self.assertEqual(len(recs), 4)
        for r in recs:
            self.assertEqual(validate_record(r), [], r["task_id"])
            mi = str(model_input(r))
            self.assertNotIn("ROUND(SUM", mi)
            self.assertNotIn("1300", mi)
        self.assertEqual(recs[0]["task_id"], "FCS2-TEST-RET-0001-01-SQL")

    def test_degenerate(self):
        self.assertTrue(is_degenerate({"columns": ["n"], "rows": [[0]]}))
        self.assertTrue(is_degenerate({"columns": ["n"], "rows": []}))
        self.assertFalse(is_degenerate({"columns": ["r", "n"], "rows": [["N", 0]]}))


class LabelGroundingTests(unittest.TestCase):
    """Labels a reference writes into its output must be stated in the model input (review finding M2)."""

    SQL = "SELECT region, CASE WHEN total > 100 THEN 'favourable' ELSE 'unfavourable' END AS flag FROM t"
    TESTS = [{"expected": {"columns": ["region", "flag"], "rows": [["North", "favourable"], ["South", "unfavourable"]]}}]
    SCHEMA = {"tables": [{"name": "t", "columns": [{"name": "region"}, {"name": "total"}]}], "business_context": {}}

    def test_unstated_labels_are_reported_and_data_values_are_not(self):
        gaps = ungrounded_labels(self.SQL, "sql", self.TESTS, "Flag each region as good or bad news.", self.SCHEMA)
        self.assertEqual(gaps, ["favourable", "unfavourable"])  # 'North'/'South' come from data, not literals

    def test_definitions_in_business_context_ground_the_labels(self):
        schema = {**self.SCHEMA, "business_context": {"definitions": {
            "flag": "'favourable' when total > 100, otherwise 'unfavourable'"}}}
        self.assertEqual(ungrounded_labels(self.SQL, "sql", self.TESTS, "Flag each region.", schema), [])

    def test_whole_token_match_and_python_literals(self):
        code = "result = df.assign(kind=np.where(df['customer_id'].isna(), 'walk-in', 'member'))"
        tests = [{"expected": {"columns": ["kind"], "rows": [["member"], ["walk-in"]]}}]
        gaps = ungrounded_labels(code, "python", tests, "Split by membership: walk-in vs the rest.", self.SCHEMA)
        self.assertEqual(gaps, ["member"])  # 'member' inside 'membership' does not count

    def test_iso_dates_are_exempt(self):
        sql = "SELECT day, SUM(x) FROM t WHERE day BETWEEN '2024-01-01' AND '2024-01-09' GROUP BY day"
        tests = [{"expected": {"columns": ["day", "x"], "rows": [["2024-01-09", 1]]}}]
        self.assertEqual(ungrounded_labels(sql, "sql", tests, "Daily totals month to date.", self.SCHEMA), [])


if __name__ == "__main__":
    unittest.main()
