"""Phase 2 experiment 1: v2.0 retrieval baseline and the execution-scoring harness."""
from __future__ import annotations

import unittest

from fincode_synth.models.retrieval_v2 import TfidfRetriever, model_text, wilson


def _rec(tid: str, intent: str, tables: dict[str, list[str]], code: str = "SELECT 1", lang: str = "sql") -> dict:
    return {"task_id": tid, "language": lang, "dialect": "sqlite" if lang == "sql" else "pandas",
            "task_type": "SECRET_LABEL", "intent": {"text": intent},
            "schema": {"db_id": "db", "tables": [{"name": t, "columns": [{"name": c} for c in cols]}
                                                 for t, cols in tables.items()], "business_context": {}},
            "reference": {"code": code}}


class RetrievalTests(unittest.TestCase):
    def test_model_text_uses_only_the_model_input(self):
        r = _rec("T1", "Total sales by region", {"sales": ["region", "amount"]})
        self.assertEqual(model_text(r, "intent"), "Total sales by region")
        txt = model_text(r, "intent_schema")
        self.assertIn("sales region amount", txt)
        self.assertNotIn("SECRET_LABEL", txt)  # hidden labels (task_type) never enter retrieval

    def test_nearest_neighbour_and_deterministic_ties(self):
        train = [_rec("B", "net sales by month", {}, "SELECT 'b'"), _rec("A", "net sales by month", {}, "SELECT 'a'"),
                 _rec("C", "loan arrears by branch", {}, "SELECT 'c'")]
        ret = TfidfRetriever("intent").fit(train)
        (i1, s1), (i2, _) = ret.query([_rec("Q1", "monthly net sales", {}), _rec("Q2", "arrears per branch", {})])
        self.assertEqual(ret.records[i1]["task_id"], "A")  # tie between A and B -> smallest task_id
        self.assertGreater(s1, 0)
        self.assertEqual(ret.records[i2]["task_id"], "C")

    def test_wilson_interval(self):
        self.assertEqual(wilson(0, 0), (None, None))
        lo, hi = wilson(0, 100)
        self.assertEqual(lo, 0.0)
        self.assertTrue(0.03 < hi < 0.04)
        lo, hi = wilson(50, 100)
        self.assertTrue(lo < 0.5 < hi)


class ChartTests(unittest.TestCase):
    def test_missing_values_are_labelled_not_drawn(self):
        from fincode_synth.evaluation.thesis_results_pdf import grouped_bars
        svg = grouped_bars(["a", "b"], {"m": [50.0, None]})
        self.assertIn(">50.0<", svg)
        self.assertIn(">n/a<", svg)
        self.assertEqual(svg.count("<rect"), 2)  # one bar + one legend swatch


class HarnessTests(unittest.TestCase):
    """The harness must give full credit to a record's own reference and none to a wrong program."""

    @classmethod
    def setUpClass(cls):
        from fincode_synth.curation.load import _source_id, iter_curated
        try:
            recs = [r for r in iter_curated(partition="test", include_external=False)]
        except FileNotFoundError:  # pragma: no cover - curated corpus not built
            raise unittest.SkipTest("curated corpus not available")
        cls.sql = next(r for r in recs if r["language"] == "sql" and _source_id(r) == "synthetic_v2")
        cls.py = next(r for r in recs if r["language"] == "python" and _source_id(r) == "paired")

    def test_reference_scores_full_and_wrong_program_scores_zero(self):
        from fincode_synth.evaluation.v2_harness import Scorer
        with Scorer() as sc:
            for rec in (self.sql, self.py):
                ok = sc.score(rec, rec["reference"]["code"])
                self.assertTrue(ok["executable"] and ok["ex"] and ok["em"] and ok["exec_ok"], rec["task_id"])
                self.assertEqual(ok["fixtures_matched"], ok["n_fixtures"])
            table = self.sql["schema"]["tables"][0]["name"]
            missing = sc.score(self.sql, "SELECT * FROM no_such_table_here")
            self.assertFalse(missing["exec_ok"])
            self.assertIn("sql_no_such_table", missing["error_types"])
            wrong = sc.score(self.sql, f"SELECT COUNT(*) FROM {table}")
            self.assertTrue(wrong["exec_ok"])
            self.assertFalse(wrong["ex"] or wrong["em"])
            broken = sc.score(self.py, "result = no_such_table.sum()")
            self.assertFalse(broken["exec_ok"] or broken["ex"])
            self.assertIn("NameError", broken["error_types"])


if __name__ == "__main__":
    unittest.main()
