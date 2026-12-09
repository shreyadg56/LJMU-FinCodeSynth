"""Tests for the Phase 1A audit of FinCodeSynth Synthetic Dataset v1 (``fincode_synth.audit``)."""
from __future__ import annotations

import random
import unittest
from pathlib import Path

import pandas as pd

from fincode_synth.audit import dataset_audit as A
from fincode_synth.audit import financial_rules as FR
from fincode_synth.audit.code_facts import py_facts, sql_facts
from fincode_synth.audit.v1_lineage import PY_TEMPLATES, SQL_TEMPLATES, RecordingRandom, replay, verify_replay

ROOT = Path(__file__).resolve().parents[1]
HAVE_V1 = (ROOT / "data/processed/fincode_all.jsonl").exists()


def _rec(code: str, language: str = "sql", intent: str = "") -> dict:
    return {"id": "t", "code": code, "language": language, "intent": intent, "rewritten_intent": intent}


class RecordingRandomTests(unittest.TestCase):
    def test_recording_does_not_change_the_random_stream(self):
        plain, rec = random.Random(42), RecordingRandom(42)
        for _ in range(50):
            self.assertEqual(plain.choice(list(SQL_TEMPLATES)), rec.choice(list(SQL_TEMPLATES)))
            self.assertEqual(plain.randint(1, 10), rec.randint(1, 10))
            self.assertEqual(plain.choice(["a", "b", "c"]), rec.choice(["a", "b", "c"]))
        self.assertEqual(len(rec.events), 50)  # only template-list draws are recorded
        self.assertTrue(all(lang == "sql" for lang, _ in rec.events))

    def test_replay_draws_one_template_per_record(self):
        out = replay(sql_count=30, python_count=20)
        self.assertEqual(len(out), 50)
        self.assertTrue(all(t in SQL_TEMPLATES for r, t in out[:30]))
        self.assertTrue(all(t in PY_TEMPLATES for r, t in out[30:]))


@unittest.skipUnless(HAVE_V1, "v1 corpus not present")
class V1CorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.corpus = A.load_corpus(ROOT)

    def test_lineage_replay_reproduces_every_record_byte_for_byte(self):
        res = verify_replay(ROOT / "data/processed")
        self.assertTrue(res.all_identical)
        self.assertEqual(res.identical, {"fincode_sql.jsonl": 5000, "fincode_python.jsonl": 3000, "fincode_all.jsonl": 8000})
        self.assertEqual(res.templates["sql_00001"], "join_accounts")
        self.assertEqual(res.templates["py_00001"], "clip_outliers")

    def test_counts(self):
        integ = A.check_integrity(self.corpus)
        self.assertEqual((integ["counts"]["sql_file"], integ["counts"]["python_file"]), (5000, 3000))
        self.assertTrue(integ["combined_equals_union_of_language_files"])
        self.assertEqual(integ["records_in_exactly_one_split"], 8000)
        self.assertEqual({s: integ["split_counts"][s]["all"] for s in A.SPLITS},
                         {"train": 5600, "validation": 1200, "test": 1200})

    def test_distinct_content_and_family_counts(self):
        dup = A.duplicate_analysis(self.corpus)
        self.assertEqual([dup["content_without_id"][x]["distinct"] for x in ("sql", "python", "all")], [2029, 107, 2136])
        self.assertEqual([dup["generator_family"][x]["distinct"] for x in ("sql", "python")], [14, 14])
        self.assertEqual(dup["content_without_id"]["all"]["duplicate_excess"], 5864)

    def test_record_rule_counts_on_corpus(self):
        n = {rid: sum(1 for r in self.corpus.records if fn(r, sql_facts(r["code"]) if r["language"] == "sql" else py_facts(r["code"])))
             for rid, _, fn in FR.RECORD_RULES if rid in {"FIN-02", "FIN-05", "FIN-10a", "FIN-01c"}}
        self.assertEqual(n, {"FIN-01c": 582, "FIN-02": 553, "FIN-05": 111, "FIN-10a": 407})


class CodeFactsTests(unittest.TestCase):
    def test_sql_facts_see_through_cast_and_alias(self):
        f = sql_facts("SELECT a.account_type, ROUND(SUM(CAST(t.amount AS REAL)), 2) AS total FROM account_transactions t "
                      "JOIN bank_accounts a ON t.account_id = a.account_id WHERE t.transaction_date BETWEEN "
                      "'2024-01-01' AND '2024-02-28' GROUP BY a.account_type;")
        self.assertEqual(f.tables, ("account_transactions", "bank_accounts"))
        self.assertEqual(f.aggregates, (("SUM", "amount"),))
        self.assertEqual(f.group_keys, ("account_type",))
        self.assertEqual(f.date_ranges, (("2024-01-01", "2024-02-28"),))
        self.assertEqual(f.rounded_aggregates, (("SUM", "amount", 2),))

    def test_py_facts_resolve_derived_columns(self):
        f = py_facts('import pandas as pd\nl = pd.read_csv("data/raw/csv/ledger_entries.csv")\n'
                     'l["net"] = l["debit"] - l["credit"]\nresult = l.groupby(["department"], as_index=False)["net"].sum()')
        self.assertEqual(f.tables, ("ledger_entries",))
        self.assertEqual(f.aggregates, (("sum", "net"),))
        self.assertEqual(f.aggregated_sources, ("credit", "debit"))
        self.assertEqual(f.group_keys, ("department",))


class FinancialRuleTests(unittest.TestCase):
    def test_mixed_currency_rule_requires_currency_handling(self):
        bad = "SELECT region, SUM(CAST(net_sales AS REAL)) FROM retail_transactions GROUP BY region"
        good = "SELECT region, currency, SUM(CAST(net_sales AS REAL)) FROM retail_transactions GROUP BY region, currency"
        self.assertEqual(FR.fin01a_mixed_ccy_retail(_rec(bad), sql_facts(bad)), "net_sales")
        self.assertIsNone(FR.fin01a_mixed_ccy_retail(_rec(good), sql_facts(good)))
        pivot = ('import pandas as pd\nt = pd.read_csv("data/raw/csv/retail_transactions.csv")\n'
                 'result = t.pivot_table(index="region", values="net_sales", aggfunc="sum")')
        self.assertEqual(FR.fin01a_mixed_ccy_retail(_rec(pivot, "python"), py_facts(pivot)), "net_sales")

    def test_non_additive_sum_and_trivial_count(self):
        q = "SELECT rating, ROUND(SUM(CAST(pd AS REAL)), 2) FROM exposures GROUP BY rating"
        self.assertEqual(FR.fin10a_non_additive_sum(_rec(q), sql_facts(q)), "pd")
        self.assertEqual(FR.fin10b_rounded_pd_sum(_rec(q), sql_facts(q)), "ROUND(SUM(pd), 2)")
        avg = "SELECT rating, AVG(CAST(pd AS REAL)) FROM exposures GROUP BY rating"
        self.assertIsNone(FR.fin10a_non_additive_sum(_rec(avg), sql_facts(avg)))
        t = "SELECT status, COUNT(DISTINCT status) FROM loans GROUP BY status"
        self.assertEqual(FR.fin05_trivial_group_count(_rec(t), sql_facts(t)), "status")

    def test_output_grain_and_breach_direction(self):
        code = ('import pandas as pd\nx = pd.read_csv("data/raw/csv/exposures.csv")\n'
                'result = x.groupby(["rating", "country"], as_index=False)["rwa"].sum()')
        self.assertEqual(FR.fin04_output_grain_mismatch(_rec(code, "python", "Total RWA by rating."), py_facts(code)), "country")
        q = "SELECT * FROM regulatory_reports WHERE CAST(metric_value AS REAL) > CAST(threshold AS REAL)"
        self.assertTrue(FR.fin08b_uniform_gt_rule(_rec(q), sql_facts(q)))

    def test_data_rules_on_hand_made_tables(self):
        loans = pd.DataFrame({"status": ["closed", "closed", "current", "current"],
                              "outstanding_balance": ["0", "12.5", "100", "100"],
                              "delinquency_days": ["0", "0", "60", "15"]})
        self.assertEqual(FR.fin07a_closed_with_balance({"loans": loans})["affected"], 1)
        self.assertEqual(FR.fin07b_current_but_delinquent({"loans": loans})["affected"], 1)
        reg = pd.DataFrame({"metric_name": ["capital_ratio", "capital_ratio", "large_exposure_limit"],
                            "metric_value": ["0.10", "0.90", "0.10"], "threshold": ["0.50", "0.50", "0.50"],
                            "status": ["within_limit", "breach", "within_limit"]})
        self.assertEqual(FR.fin08a_floor_ratio_mislabel({"regulatory_reports": reg})["affected"], 1)
        tx = pd.DataFrame({"txn_id": ["T1", "T2", "T1"], "amount": ["1", "2", "1"]})
        self.assertEqual(FR.fin03_duplicate_txn_ids({"account_transactions": tx})["affected"], 1)

    def test_all_zero_definition(self):
        self.assertTrue(A._all_zero({"rows": [["a", 0], ["b", 0.0]]}))
        self.assertFalse(A._all_zero({"rows": [["a", 0], ["b", 1]]}))
        self.assertFalse(A._all_zero({"rows": [["a"]]}))
        self.assertFalse(A._all_zero({"rows": []}))

    def test_every_rule_has_a_definition(self):
        for key, d in FR.RULES.items():
            self.assertTrue(d["definition"].startswith(d["id"]), key)
            self.assertTrue(d["short"], key)


if __name__ == "__main__":
    unittest.main()
