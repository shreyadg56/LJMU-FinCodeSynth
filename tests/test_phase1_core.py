"""Unit tests for the Phase 1 shared libraries (normalisation, keys, MinHash, execution)."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fincode_synth.common import keys, minhash, normalize
from fincode_synth.execution.compare import CompareRules, compare_results, values_equal
from fincode_synth.execution.py_runner import PythonSandbox, check_policy
from fincode_synth.execution.results import to_result
from fincode_synth.execution.sql_runner import explain_ok, run_sql


class NormalizeTests(unittest.TestCase):
    def test_sql_norm_keeps_identifier_and_literal_case(self):
        a = "select Region, sum(Net) from Sales where Currency = 'GBP';"
        n = normalize.sql_norm(a)
        self.assertIn("SELECT", n)
        self.assertIn("Region", n)
        self.assertIn("'GBP'", n)
        self.assertFalse(n.endswith(";"))
        self.assertEqual(n, normalize.sql_norm("SELECT  Region,\n sum(Net) FROM Sales WHERE Currency = 'GBP'"))
        self.assertEqual(normalize.sql_norm("select count(*) from t"), normalize.sql_norm("SELECT COUNT(*) FROM t"))
        self.assertNotEqual(normalize.sql_norm("SELECT a FROM t"), normalize.sql_norm("SELECT A FROM t"))

    def test_code_shape_masks_dates_then_numbers(self):
        s = normalize.code_shape("WHERE d BETWEEN '2024-01-01' AND '2024-02-28' LIMIT 5 -- col2")
        self.assertEqual(s, "WHERE d BETWEEN '<DATE>' AND '<DATE>' LIMIT <NUM> -- col2")

    def test_sql_struct_masks_identifiers_keeps_functions(self):
        s = normalize.sql_struct("SELECT region, SUM(x) FROM t WHERE y > 3 GROUP BY region")
        self.assertEqual(s, "SELECT <ID> , SUM ( <ID> ) FROM <ID> WHERE <ID> > <NUM> GROUP BY <ID>")

    def test_py_norm_ignores_formatting(self):
        a = "import pandas as pd\nx = df.groupby('a')['b'].sum()  # total\n"
        b = "import pandas as pd\n\nx = df.groupby(\"a\")[\"b\"].sum()"
        self.assertEqual(normalize.py_norm(a), normalize.py_norm(b))

    def test_py_struct_keeps_method_names(self):
        a = normalize.py_struct("r = df.groupby('region')['sales'].sum()")
        b = normalize.py_struct("out = frame.groupby('desk')['pnl'].sum()")
        c = normalize.py_struct("out = frame.groupby('desk')['pnl'].mean()")
        self.assertEqual(a, b)
        self.assertNotEqual(b, c)

    def test_intent_template_masks_values(self):
        t1 = normalize.intent_template("Total net sales from 2024-05-01 to 2024-06-28 above 30,000.")
        t2 = normalize.intent_template("total net sales from 2023-01-01 to 2023-03-31 above 5000")
        self.assertEqual(t1, t2)
        self.assertEqual(normalize.intent_norm("Net-Sales, by REGION!"), "net sales by region")


class KeysTests(unittest.TestCase):
    def test_v1_keys_ignore_id(self):
        r1 = {"id": "sql_1", "language": "sql", "intent": "x", "code": "SELECT 1;", "schema_id": "t",
              "schema_context": {"tables": []}}
        r2 = dict(r1, id="sql_2")
        self.assertEqual(keys.record_keys(r1), keys.record_keys(r2))

    def test_language_prefix_prevents_cross_language_collision(self):
        r1 = {"id": "a", "language": "sql", "intent": "x", "code": "x", "schema_context": {}}
        r2 = dict(r1, id="b", language="python")
        self.assertNotEqual(keys.record_keys(r1)["code_exact"], keys.record_keys(r2)["code_exact"])


class MinHashTests(unittest.TestCase):
    def test_near_duplicates_found_and_confirmed(self):
        items = {
            "a": "calculate total net sales by region for retail transactions",
            "b": "calculate total net sales by region for retail transaction",
            "c": "list counterparties ranked by trade notional",
        }
        pairs = minhash.near_duplicate_pairs(items, threshold=0.85)
        self.assertEqual([(p[0], p[1]) for p in pairs], [("a", "b")])
        groups = minhash.clusters(items, pairs)
        self.assertIn(["a", "b"], groups)
        self.assertIn(["c"], groups)


class CompareTests(unittest.TestCase):
    def test_rules(self):
        g = {"kind": "frame", "columns": ["r", "v"], "rows": [["N", 1300.0], ["S", 700.0]], "truncated": False}
        p = {"kind": "frame", "columns": ["region", "net"], "rows": [["S", 700.0000000001], ["N", 1300]], "truncated": False}
        self.assertTrue(compare_results(p, g)[0])
        self.assertFalse(compare_results(p, g, {"order_matters": True})[0])
        swapped = {"kind": "frame", "columns": ["v", "r"], "rows": [[700.0, "S"], [1300.0, "N"]], "truncated": False}
        self.assertFalse(compare_results(swapped, g)[0])
        self.assertTrue(compare_results(swapped, g, {"allow_column_permutation": True})[0])
        dup = {"kind": "frame", "columns": ["r", "v"], "rows": [["N", 1300.0], ["N", 1300.0]], "truncated": False}
        self.assertFalse(compare_results(dup, g)[0])

    def test_scalar_equals_one_by_one_frame_and_bool_int(self):
        s = {"kind": "scalar", "columns": ["value"], "rows": [[3]], "truncated": False}
        f = {"kind": "frame", "columns": ["n"], "rows": [[3.0]], "truncated": False}
        self.assertTrue(compare_results(s, f)[0])
        self.assertTrue(values_equal(True, 1))
        self.assertFalse(values_equal(None, 0))
        self.assertFalse(values_equal("GBP", "gbp"))
        self.assertTrue(values_equal("GBP", "gbp", CompareRules(ignore_case_strings=True)))

    def test_truncated_never_matches(self):
        f = {"kind": "frame", "columns": ["n"], "rows": [[1]], "truncated": True}
        self.assertFalse(compare_results(f, f)[0])


class SqlRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = Path(cls.tmp.name) / "t.db"
        con = sqlite3.connect(cls.db)
        con.execute("CREATE TABLE sales (region TEXT, net REAL)")
        con.executemany("INSERT INTO sales VALUES (?, ?)", [("N", 1000.0), ("N", 300.0), ("S", 700.0)])
        con.commit()
        con.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_select(self):
        run = run_sql("SELECT region, SUM(net) FROM sales GROUP BY region ORDER BY region;", self.db)
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.result["rows"], [["N", 1300.0], ["S", 700.0]])

    def test_writes_and_pragmas_denied(self):
        for stmt in ("DELETE FROM sales", "DROP TABLE sales", "PRAGMA table_info(sales)",
                     "ATTACH DATABASE ':memory:' AS x", "INSERT INTO sales VALUES ('E', 1)"):
            run = run_sql(stmt, self.db)
            self.assertFalse(run.ok, stmt)

    def test_multi_statement_rejected(self):
        self.assertFalse(run_sql("SELECT 1; SELECT 2;", self.db).ok)

    def test_timeout(self):
        q = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT COUNT(*) FROM c")
        run = run_sql(q, self.db, timeout_s=0.3)
        self.assertFalse(run.ok)
        self.assertEqual(run.error_type, "Timeout")

    def test_truncation_and_explain(self):
        run = run_sql("SELECT * FROM sales", self.db, max_rows=2)
        self.assertTrue(run.truncated)
        self.assertTrue(explain_ok("SELECT region FROM sales", self.db)[0])
        self.assertFalse(explain_ok("SELECT nope FROM sales", self.db)[0])


class PythonSandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "sales.csv").write_text("region,net,d\nN,1000,2024-01-01\nN,300,2024-01-02\nS,700,2024-02-01\n")
        (root / "data" / "raw" / "csv").mkdir(parents=True)
        (root / "data" / "raw" / "csv" / "sales.csv").write_text("region,net\nN,1\n")
        cls.root = root
        cls.tables = {"sales": {"file": "sales.csv", "types": {"region": "text", "net": "decimal", "d": "date"}}}
        cls.sb = PythonSandbox()
        cls.sb.start()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        cls.tmp.cleanup()

    def run_code(self, code, **kw):
        kw.setdefault("tables", self.tables)
        kw.setdefault("fixture_dir", self.root)
        return self.sb.run(code, **kw)

    def test_groupby_result(self):
        r = self.run_code("result = sales.groupby('region')['net'].sum()")
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.result["columns"], ["region", "net"])
        self.assertEqual(r.result["rows"], [["N", 1300.0], ["S", 700.0]])

    def test_dates_canonical(self):
        r = self.run_code("result = sales[['d']].head(1)")
        self.assertEqual(r.result["rows"], [["2024-01-01"]])

    def test_policy_blocks(self):
        for code in ("import os\nresult = 1", "result = open('x').read()", "result = sales.__class__",
                     "sales.to_csv('x.csv')\nresult = 1", "result = eval('1')"):
            self.assertTrue(check_policy(code), code)
            r = self.run_code(code)
            self.assertFalse(r.ok, code)
            self.assertEqual(r.error_type, "PolicyViolation", code)

    def test_read_csv_confined(self):
        r = self.run_code("import pandas as pd\nresult = pd.read_csv('sales.csv')")
        self.assertFalse(r.ok)  # frames mode: no file reads
        r = self.run_code("import pandas as pd\nresult = pd.read_csv('data/raw/csv/sales.csv')",
                          mode="v1_files", tables={})
        self.assertTrue(r.ok, r.error)
        r = self.run_code("import pandas as pd\nresult = pd.read_csv('/etc/hosts')", mode="v1_files", tables={})
        self.assertFalse(r.ok)

    def test_timeout_and_recovery(self):
        r = self.run_code("x = 0\nwhile True:\n    x += 1", timeout_s=1.0)
        self.assertFalse(r.ok)
        self.assertEqual(r.error_type, "Timeout")
        r = self.run_code("result = len(sales)")
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.result["rows"], [[3]])

    def test_fixture_isolation_between_jobs(self):
        self.run_code("sales['net'] = 0\nresult = 1")
        r = self.run_code("result = sales['net'].sum()")
        self.assertEqual(r.result["rows"], [[2000.0]])

    def test_missing_result(self):
        r = self.run_code("x = 1")
        self.assertEqual(r.error_type, "NoResult")


class ResultTests(unittest.TestCase):
    def test_series_default_index(self):
        import pandas as pd

        res = to_result(pd.Series([1, 2]))
        self.assertEqual(res["columns"], ["value"])
        res = to_result(pd.DataFrame({"a": [1, None]}).loc[[1]])
        self.assertEqual(res["rows"], [[None]])


if __name__ == "__main__":
    unittest.main()
