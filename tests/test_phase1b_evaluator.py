"""Phase 1B evaluator: mismatch taxonomy, syntax validity and end-to-end outcome categories."""
from __future__ import annotations

import random
import unittest

from fincode_synth.evaluation.v2_harness import syntax_ok
from fincode_synth.execution.compare import compare_results, explain_mismatch


def frame(cols, rows):
    return {"kind": "frame", "columns": list(cols), "rows": [list(r) for r in rows], "truncated": False}


GOLD = frame(["type", "ccy", "total"], [["savings", "USD", 100.0], ["savings", "EUR", 50.0], ["current", "USD", None]])


class MismatchTaxonomyTests(unittest.TestCase):
    def test_each_code(self):
        cases = {
            "match": frame(["a", "b", "c"], [["current", "USD", None], ["savings", "EUR", 50.0], ["savings", "USD", 100.0]]),
            "column_count": frame(["type", "ccy", "region", "total"], [["savings", "USD", "N", 100.0]] * 3),
            "row_count": frame(["type", "ccy", "total"], [["savings", "USD", 150.0], ["current", "USD", None]]),
            "null_mismatch": frame(["type", "ccy", "total"], [["savings", "USD", 100.0], ["savings", "EUR", 50.0],
                                                              ["current", "USD", 0.0]]),
            "value_mismatch": frame(["type", "ccy", "total"], [["savings", "USD", 200.0], ["savings", "EUR", 50.0],
                                                               ["current", "USD", None]]),
        }
        for want, pred in cases.items():
            code, detail = explain_mismatch(pred, GOLD)
            self.assertEqual(code, want, detail)
        self.assertEqual(explain_mismatch(None, GOLD)[0], "no_prediction")
        self.assertIn("predicted 200.0, expected 100.0", explain_mismatch(cases["value_mismatch"], GOLD)[1])

    def test_row_order_only_when_order_matters(self):
        rev = frame(GOLD["columns"], list(reversed(GOLD["rows"])))
        self.assertEqual(explain_mismatch(rev, GOLD)[0], "match")
        self.assertEqual(explain_mismatch(rev, GOLD, {"order_matters": True})[0], "row_order")

    def test_verdict_identical_to_compare_results(self):
        rng = random.Random(3)
        for _ in range(300):
            rows = [[rng.choice(["a", "b"]), rng.choice([None, 1.0, 2.0, 2.0000000001])] for _ in range(rng.randint(0, 3))]
            other = [[rng.choice(["a", "b"]), rng.choice([None, 1.0, 2.0])] for _ in range(rng.randint(0, 3))]
            p, g = frame(["k", "v"], rows), frame(["k", "v"], other)
            rules = {"order_matters": rng.random() < 0.3}
            self.assertEqual(compare_results(p, g, rules)[0], explain_mismatch(p, g, rules)[0] == "match")


class SyntaxValidityTests(unittest.TestCase):
    def test_sql_and_python(self):
        self.assertTrue(syntax_ok("SELECT a FROM unknown_table WHERE b > 1", "sql"))  # names are not syntax
        self.assertFalse(syntax_ok("SELEC a FROM t", "sql"))
        self.assertFalse(syntax_ok("SELECT 1; SELECT 2", "sql"))
        self.assertTrue(syntax_ok("result = df.groupby('a').sum()", "python"))
        self.assertFalse(syntax_ok("result = df.groupby('a'", "python"))


class OutcomeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fincode_synth.curation.load import _source_id, iter_curated
        try:
            recs = list(iter_curated(partition="test", include_external=False))
        except FileNotFoundError:  # pragma: no cover
            raise unittest.SkipTest("curated corpus not available")
        cls.sql = next(r for r in recs if r["language"] == "sql" and _source_id(r) == "synthetic_v2")
        cls.py = next(r for r in recs if r["language"] == "python" and _source_id(r) == "synthetic_v2")

    def test_categories_and_trace(self):
        from fincode_synth.evaluation.v2_harness import Scorer
        t = self.sql["schema"]["tables"][0]["name"]
        with Scorer() as sc:
            self.assertEqual(sc.score(self.sql, self.sql["reference"]["code"])["outcome"], "pass")
            self.assertEqual(sc.score(self.sql, "SELEC 1")["outcome"], "syntax_error")
            self.assertEqual(sc.score(self.sql, "SELECT nope FROM no_table")["outcome"], "runtime_error")
            self.assertEqual(sc.score(self.sql, f"DELETE FROM {t}")["outcome"], "policy_rejection")
            self.assertTrue(sc.score(self.sql, f"SELECT 1 FROM {t}")["outcome"].startswith("mismatch:"))
            self.assertEqual(sc.score(self.py, "import os\nresult = 1")["outcome"], "policy_rejection")
            self.assertEqual(sc.score(self.py, "result = (")["outcome"], "syntax_error")
            tr = sc.trace(self.py, self.py["reference"]["code"])
            self.assertEqual(tr["summary"]["outcome"], "pass")
            self.assertTrue(tr["fixtures"] and all(f["outcome"] == "pass" for f in tr["fixtures"]))
            self.assertLessEqual(len(tr["fixtures"][0]["predicted"]["rows"]), 5)


if __name__ == "__main__":
    unittest.main()
