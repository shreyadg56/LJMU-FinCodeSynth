"""Tests for the Phase 1B data dictionary (``fincode_synth.benchmark.data_dictionary``)."""
from __future__ import annotations

import copy
import unittest

from fincode_synth.benchmark import data_dictionary as DD


def _col(name: str, description: str, **kw) -> dict:
    base = {"name": name, "type": "TEXT", "logical_type": "text", "nullable": False, "primary_key": False,
            "foreign_key": None, "unit": None, "additivity": "attribute", "allowed_values": None,
            "description": description}
    base.update(kw)
    return base


def _record(task_id: str, language: str, amount_description: str) -> dict:
    return {
        "task_id": task_id, "language": language, "corpus": "finance_sql",
        "source": {"dataset": "FinCodeSynth synthetic v2"},
        "schema": {
            "schema_id": "toy_bank", "db_id": "toy_bank",
            "tables": [{"name": "accounts", "description": "Deposit accounts", "columns": [
                _col("account_id", "account identifier", primary_key=True, additivity="identifier"),
                _col("balance", amount_description, type="INTEGER", logical_type="decimal", unit="GBP minor units",
                     additivity="semi_additive"),
            ]}],
            "joins": [],
            "business_context": {"reporting_currency": "GBP", "fiscal_year_start_month": 1, "as_of_date": None,
                                 "rule_ids": ["BNK-1"], "definitions": {"balance": "end-of-day balance"}},
        },
    }


class DataDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.a = _record("FCS2-T-1-01-SQL", "sql", "closing balance")
        self.b = _record("FCS2-T-1-01-PY", "python", "closing balance in pence")

    def test_identical_columns_dedup_and_differing_columns_flag_conflict(self):
        dd = DD.build([self.a, self.b])
        (schema,) = dd["internal"]
        self.assertEqual(schema["records"], 2)
        self.assertEqual(schema["languages"], {"python": 1, "sql": 1})
        (table,) = schema["tables"]
        cols = {c["name"]: c for c in table["columns"]}
        self.assertEqual(list(cols), ["account_id", "balance"])  # schema order kept, one entry per column
        self.assertFalse(cols["account_id"]["conflict"])
        self.assertEqual(cols["account_id"]["records"], 2)
        self.assertTrue(cols["balance"]["conflict"])
        self.assertEqual(cols["balance"]["conflicting_fields"], ["description"])
        self.assertEqual(sorted(v["records"] for v in cols["balance"]["variants"]), [1, 1])
        self.assertEqual(schema["rule_ids"], {"BNK-1": 2})
        text = DD.render(dd)
        self.assertIn("`balance` ⚠", text)
        self.assertIn("1 columns with conflicting definitions", text)

    def test_no_conflict_when_records_agree(self):
        dd = DD.build([self.a, copy.deepcopy(self.a)])
        cols = dd["internal"][0]["tables"][0]["columns"]
        self.assertFalse(any(c["conflict"] for c in cols))
        self.assertEqual([c["records"] for c in cols], [2, 2])

    def test_external_counts_only_and_deterministic(self):
        ext = copy.deepcopy(self.a)
        ext["source"] = {"dataset": "FINCH"}
        ext["schema"]["db_id"] = ext["schema"]["schema_id"] = "ext_db"
        ext["schema"]["tables"][0]["columns"].append(_col("secret_column", "x"))
        dd = DD.build([self.a, ext, self.b])
        self.assertEqual(dd["external"], [{"source": "finch", "db_id": "ext_db", "records": 1, "tables": 1,
                                           "columns": 3}])
        text = DD.render(dd)
        self.assertNotIn("secret_column", text)
        self.assertEqual(text, DD.render(DD.build([self.b, ext, self.a])))


if __name__ == "__main__":
    unittest.main()
