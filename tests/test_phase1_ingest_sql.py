"""Unit tests for the SQL-source ingestion of deliverable 1B (FINCH, Spider, overlap).

No network and no real datasets: every test builds tiny in-memory rows and temporary SQLite files.
"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from fincode_synth.common.records import validate_record
from fincode_synth.ingest import finch, spider, sql_common as sc, sql_overlap


def _make_bank_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE district (district_id INTEGER PRIMARY KEY, a3 TEXT NOT NULL);
        CREATE TABLE account (account_id INTEGER PRIMARY KEY, district_id INTEGER REFERENCES district(district_id),
                              frequency TEXT, date DATE);
        INSERT INTO district VALUES (1, 'prague'), (2, 'east bohemia');
        INSERT INTO account VALUES (10, 1, 'monthly', '1995-03-24'), (11, 2, 'weekly', '1996-07-01'),
                                   (12, 2, 'monthly', '1996-01-15');
    """)
    con.commit()
    con.close()
    return path


DECLARED = {
    "financial": [
        {"name": "district", "columns": [{"name": "district_id", "type": "INTEGER", "pk": True},
                                         {"name": "a3", "type": "TEXT", "pk": False}], "fks": []},
        {"name": "account", "columns": [{"name": "account_id", "type": "INTEGER", "pk": True},
                                        {"name": "district_id", "type": "INTEGER", "pk": False},
                                        {"name": "frequency", "type": "TEXT", "pk": False},
                                        {"name": "date", "type": "DATE", "pk": False}],
         "fks": [{"column": "district_id", "ref_table": "district", "ref_column": "district_id"}]},
    ],
    "loan_1": [
        {"name": "bank", "columns": [{"name": "branch_ID", "type": "INT", "pk": True},
                                     {"name": "bname", "type": "varchar(20)", "pk": False},
                                     {"name": "no_of_customers", "type": "", "pk": False}], "fks": []},
    ],
}


class SqlFeatureTests(unittest.TestCase):
    def test_features_and_labels(self):
        f = sc.sql_features("SELECT t1.a3, COUNT(*) FROM district AS t1 JOIN account AS t2 ON t1.district_id = "
                            "t2.district_id WHERE t2.frequency LIKE 'm%' GROUP BY t1.a3 ORDER BY COUNT(*) DESC LIMIT 1")
        self.assertTrue(f["has_join"] and f["has_group_by"] and f["has_order_by"] and f["has_limit"] and f["has_like"])
        self.assertEqual(f["n_aggregates"], 2)
        self.assertEqual(sc.classify_task(f), ("grouped_aggregation+join", "aggregation"))
        nested = sc.sql_features("SELECT name FROM t WHERE id NOT IN (SELECT id FROM u) UNION SELECT name FROM v")
        self.assertEqual((nested["n_subqueries"], nested["n_set_ops"], nested["n_direct_nested"]), (1, 1, 1))
        self.assertEqual(sc.classify_task(nested)[0], "set_operation")
        self.assertTrue(sc.sql_features("SELECT * FROM t WHERE d > DATE(CURRENT_DATE, '-1 month')")["time_relative"])
        self.assertFalse(sc.sql_features("SELECT * FROM t WHERE d > '2020-01-01'")["time_relative"])

    def test_spider_hardness_exact_and_approx(self):
        parsed = {"select": [False, [[3, [0, [0, 0, False], None]]]],
                  "from": {"table_units": [["table_unit", 0]], "conds": []},
                  "where": [[False, 3, [0, [0, 5, False], None], 56.0, None]], "groupBy": [], "having": [],
                  "orderBy": [], "limit": None, "intersect": None, "union": None, "except": None}
        self.assertEqual(sc.spider_hardness(parsed), "easy")
        self.assertEqual(sc.approx_hardness(sc.sql_features("SELECT count(*) FROM head WHERE age > 56")), "easy")
        hard = sc.approx_hardness(sc.sql_features(
            "SELECT a FROM t WHERE x = 1 INTERSECT SELECT a FROM t WHERE y = 2"))
        self.assertIn(hard, ("hard", "extra"))
        self.assertEqual(sc.HARDNESS_TO_DIFFICULTY["extra"], "advanced")

    def test_sql_key_ci_ignores_case_spacing_and_quotes(self):
        self.assertEqual(sc.sql_key_ci('SELECT count(*) FROM T WHERE n != "Ann" ;'),
                         sc.sql_key_ci("select COUNT( * ) from t where n != 'ann'"))

    def test_repair_strftime(self):
        sql, n = finch.repair_strftime("SELECT STRFTIME('%y-%m-%d', d), strftime('%m', d) FROM t WHERE "
                                       "STRFTIME('%y', d) = '1996'")
        self.assertEqual(n, 2)
        self.assertIn("STRFTIME('%Y-%m-%d', d)", sql)
        self.assertIn("strftime('%m', d)", sql)
        self.assertIn("STRFTIME('%Y', d) = '1996'", sql)

    def test_result_digest_is_order_insensitive(self):
        a = sc.result_digest({"columns": ["x"], "rows": [[1], [2]], "truncated": False})
        b = sc.result_digest({"columns": ["x"], "rows": [[2], [1]], "truncated": False})
        self.assertEqual(a["sha256"], b["sha256"])
        self.assertNotEqual(a["sha256_ordered"], b["sha256_ordered"])
        self.assertEqual(a["row_count"], 2)

    def test_sample_stratified_deterministic(self):
        items = [{"k": i % 3, "i": i} for i in range(30)]
        s1 = sc.sample_stratified(items, lambda x: x["k"], 9, seed=7)
        s2 = sc.sample_stratified(items, lambda x: x["k"], 9, seed=7)
        self.assertEqual(s1, s2)
        self.assertEqual(sorted(sum(1 for x in s1 if x["k"] == k) for k in range(3)), [3, 3, 3])


class SchemaTests(unittest.TestCase):
    def test_schema_from_sqlite_reads_pk_fk(self):
        with tempfile.TemporaryDirectory() as td:
            db = _make_bank_db(Path(td) / "bank.sqlite")
            schema, stats = sc.schema_from_sqlite(db, "financial")
        self.assertEqual(stats["tables"], 2)
        self.assertEqual(stats["rows_total"], 5)
        acc = next(t for t in schema["tables"] if t["name"] == "account")
        col = next(c for c in acc["columns"] if c["name"] == "district_id")
        self.assertEqual(col["foreign_key"], "district.district_id")
        self.assertIn({"left": "account.district_id", "right": "district.district_id", "cardinality": "many_to_one"},
                      schema["joins"])
        self.assertFalse(next(c for c in schema["tables"][1]["columns"] if c["name"] == "a3")["nullable"])

    def test_schema_only_db_supports_explain(self):
        from fincode_synth.execution.sql_runner import explain_ok

        with tempfile.TemporaryDirectory() as td:
            p = sc.build_schema_only_db(DECLARED["loan_1"] + [{"name": "sqlite_sequence", "columns": [
                {"name": "name", "type": ""}]}], Path(td) / "loan_1.sqlite")
            self.assertTrue(explain_ok("SELECT bname FROM bank WHERE no_of_customers > 5", p)[0])
            ok, err = explain_ok("SELECT missing FROM bank", p)
            self.assertFalse(ok)
            self.assertEqual(sc.classify_sql_error(err), "no_such_column")
        s = sc.schema_from_declared("loan_1", DECLARED["loan_1"], schema_source="test")
        self.assertEqual(s["tables"][0]["columns"][2]["type"], "ANY")

    def test_load_declared_yaml(self):
        text = ("- database: bird\n  financial:\n    district:\n      columns_info:\n"
                "      - {column_name: district_id, column_type: INTEGER, primary_key: true}\n"
                "    account:\n      columns_info:\n      - {column_name: account_id, column_type: INTEGER, primary_key: true}\n"
                "      - {column_name: district_id, column_type: INTEGER}\n"
                "      foreign_keys:\n      - {column_name: district_id, table_name: district}\n")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.yaml"
            p.write_text(text, encoding="utf-8")
            decl = finch.load_declared(p)
        acc = next(t for t in decl["financial"] if t["name"] == "account")
        self.assertEqual(acc["fks"], [{"column": "district_id", "ref_table": "district", "ref_column": "district_id"}])


class FinchTransformTests(unittest.TestCase):
    def test_transform_produces_valid_v2_records_and_rejections(self):
        rows = [
            {"question_id": 1, "db_id": "financial", "db_name": "bird", "partition": "dev", "difficulty": "easy",
             "question": " How many accounts in the Northern district were opened in 1996? ",
             "SQL": "SELECT COUNT(t2.account_id) FROM district AS t1 JOIN account AS t2 ON t1.district_id = "
                    "t2.district_id WHERE t1.a3 = 'northern district' AND STRFTIME('%y', t2.date) = '1996'"},
            {"question_id": 2, "db_id": "financial", "db_name": "bird", "partition": "train", "difficulty": "easy",
             "question": "Which accounts are in 中 region?", "SQL": "SELECT account_id FROM account"},
            {"question_id": 3, "db_id": "financial", "db_name": "bird", "partition": "train", "difficulty": "easy",
             "question": "List hire dates.", "SQL": "SELECT hiredate FROM account"},
            {"question_id": 4, "db_id": "loan_1", "db_name": "spider", "partition": "train", "difficulty": "easy",
             "question": "Names of banks with more than 5 customers.",
             "SQL": "SELECT bname FROM bank WHERE no_of_customers > 5"},
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "text2sql"
            _make_bank_db(root / "bird" / "financial.sqlite")
            records, rejected, summary = finch.transform_rows(rows, DECLARED, db_root=root, interim=Path(td) / "interim",
                                                              processes=1)
        self.assertEqual(len(records), 2)
        for rec in records:
            self.assertEqual(validate_record(rec), [], rec["task_id"])
        r1 = next(r for r in records if r["source"]["source_record_id"] == "1")
        self.assertEqual(r1["task_id"], "FCS2-FINCH-BANKING-000001-01-SQL")
        self.assertEqual(r1["task_family_id"], "FCS2-FINCH-BANKING-000001")
        self.assertEqual(r1["intent"]["text"], "How many accounts in the Northern district were opened in 1996?")
        self.assertIn("'%Y'", r1["reference"]["code"])
        self.assertIn("'%y'", r1["reference"]["source_code"])
        self.assertTrue(r1["validation"]["exec_ok"])
        t = r1["tests"][0]
        self.assertEqual((t["fixture_id"], t["expected"], t["ground_truth"]), ("finch:financial", None, "gold_execution"))
        self.assertEqual(t["expected_digest"]["row_count"], 1)
        self.assertEqual(r1["schema"]["schema_source"], "sqlite_pragma")
        self.assertTrue(r1["template_family_id"].startswith("finch.sk_"))
        self.assertEqual(r1["corpus"], "finance_sql")
        r4 = next(r for r in records if r["source"]["source_record_id"] == "4")
        self.assertEqual(r4["domain"], "banking")
        self.assertIsNone(r4["validation"]["exec_ok"])
        self.assertEqual(r4["validation"]["gates"]["explain_mode"], "schema_only")
        self.assertIsNone(r4["tests"][0]["expected_digest"])
        reasons = {r["question_id"]: r["reasons"] for r in rejected}
        self.assertEqual(reasons[2], ["non_english_text"])
        self.assertEqual(reasons[3], ["explain_failed:no_such_column"])
        self.assertEqual(summary["executed"], 2)  # rows 1 and 2 run on the real DB (row 2 is rejected for language)
        self.assertEqual(summary["repaired_records"], 1)


class SpiderTransformTests(unittest.TestCase):
    def test_transform_spider_row_with_official_hardness(self):
        tables_json = [{"db_id": "toy", "table_names_original": ["head"], "table_names": ["head"],
                        "column_names_original": [[-1, "*"], [0, "head_ID"], [0, "age"]],
                        "column_names": [[-1, "*"], [0, "head id"], [0, "age"]],
                        "column_types": ["text", "number", "number"], "primary_keys": [1], "foreign_keys": []}]
        parsed = {"select": [False, [[3, [0, [0, 0, False], None]]]],
                  "from": {"table_units": [["table_unit", 0]], "conds": []},
                  "where": [[False, 3, [0, [0, 2, False], None], 56.0, None]], "groupBy": [], "having": [],
                  "orderBy": [], "limit": None, "intersect": None, "union": None, "except": None}
        rows = [{"split": "train", "index": 0, "db_id": "toy", "question": "How many heads are older than 56 ?",
                 "query": "SELECT count(*) FROM head WHERE age  >  56", "sql_parsed": parsed, "github_match": True}]
        with tempfile.TemporaryDirectory() as td:
            dbp = Path(td) / "database" / "toy" / "toy.sqlite"
            dbp.parent.mkdir(parents=True)
            con = sqlite3.connect(dbp)
            con.executescript("CREATE TABLE head (head_ID INTEGER PRIMARY KEY, age INTEGER);"
                              "INSERT INTO head VALUES (1, 60), (2, 50), (3, 70);")
            con.commit()
            con.close()
            records, rejected, summary = spider.transform_rows(rows, tables_json, db_root=Path(td) / "database",
                                                               interim=Path(td) / "interim", processes=1)
        self.assertEqual(rejected, [])
        rec = records[0]
        self.assertEqual(validate_record(rec), [])
        self.assertEqual(rec["task_id"], "FCS2-SPIDER-GENERAL-train_00000-01-SQL")
        self.assertEqual((rec["corpus"], rec["domain"], rec["difficulty"]), ("general_sql", "general", "basic"))
        self.assertEqual(rec["source"]["hardness_method"], "official")
        self.assertEqual(rec["tests"][0]["expected_digest"]["row_count"], 1)
        self.assertFalse(rec["source"]["finch_financial_db"])

    def test_declared_from_tables_json(self):
        entry = {"db_id": "x", "table_names_original": ["a", "b"],
                 "column_names_original": [[-1, "*"], [0, "id"], [1, "a_id"], [1, "flag"]],
                 "column_types": ["text", "number", "number", "boolean"], "primary_keys": [[1, 2]],
                 "foreign_keys": [[2, 1]]}
        t = spider.declared_from_tables_json(entry)
        self.assertTrue(t[0]["columns"][0]["pk"] and t[1]["columns"][0]["pk"])
        self.assertEqual(t[1]["fks"], [{"column": "a_id", "ref_table": "a", "ref_column": "id"}])
        self.assertEqual(t[1]["columns"][1]["type"], "BOOLEAN")


class OverlapTests(unittest.TestCase):
    @staticmethod
    def _it(i, group, db, q, sql, partition="train"):
        from fincode_synth.common.normalize import intent_norm, sql_norm

        return {"id": i, "group": group, "db": db, "q": q, "qn": intent_norm(q), "sql": sql, "sn": sql_norm(sql),
                "sk": sc.sql_key_ci(sql), "partition": partition, "flag_db": False}

    def test_within_source_duplicates_and_conflicts(self):
        items = [self._it("A1", "G", "d", "Total sales?", "SELECT SUM(x) FROM t"),
                 self._it("A2", "G", "d", "total  sales", "select sum(x) from t;"),
                 self._it("A3", "G", "d", "Total sales?", "SELECT SUM(y) FROM t"),
                 self._it("A4", "G", "e", "Total sales?", "SELECT SUM(x) FROM t")]
        w = sql_overlap.within_source(items)
        self.assertEqual(w["exact_duplicates"], 1)
        self.assertEqual(w["_dup_of"], {"A2": "A1"})
        self.assertEqual(w["conflict_groups"], 1)
        self.assertEqual(w["_conflicts"][("d", "total sales")], ["A1", "A2", "A3"])
        self.assertEqual(w["by_group"]["G"]["valid"], 4)

    def test_cross_overlap_question_sql_and_literal_case(self):
        left = [self._it("F1", "FINCH-Spider", "d", "Count members not in Hartford",
                         "SELECT COUNT(*) FROM member WHERE address <> 'hartford'"),
                self._it("F2", "FINCH-Spider", "d", "Something else", "SELECT a FROM t"),
                self._it("F3", "FINCH-Spider", "z", "Unmatched", "SELECT b FROM u", partition="test")]
        right = [self._it("S1", "Spider", "d", "Count members not in Hartford",
                          "SELECT count(*) FROM member WHERE address != 'Hartford'"),
                 self._it("S2", "Spider", "d", "Other wording", "SELECT a FROM t")]
        res = sql_overlap.cross_overlap(left, right)
        st = res["stats"]
        self.assertEqual((st["question_match"], st["sql_match_only"], st["no_match"]), (1, 1, 1))
        self.assertEqual(st["question_match_sql_differs"], 1)
        self.assertEqual(st["literal_case_changed"], 1)
        self.assertEqual(st["no_match_left_partition:test"], 1)
        self.assertEqual(res["_left_matched"], {"F1": "S1", "F2": "S2"})

    def test_near_duplicates_minhash(self):
        q = "What was our largest expense in August of this year for the main business account"
        items = [self._it("N1", "G", "d", q + "?", "SELECT 1"),
                 self._it("N2", "G", "d", q, "SELECT 1"),
                 self._it("N3", "G", "d", "List every customer in Ohio", "SELECT 2")]
        res = sql_overlap.near_duplicates(items, threshold=0.9)
        self.assertEqual(res["distinct_texts"], 2)  # N1/N2 normalise to the same text
        self.assertEqual(res["pairs"], 0)
        items.append(self._it("N4", "H", "d", q + "s", "SELECT 1"))  # J(5-gram) = 0.987
        res = sql_overlap.near_duplicates(items, threshold=0.9)
        self.assertEqual(res["pairs"], 1)
        self.assertEqual(res["pairs_sql_also_ge_threshold"], 1)


if __name__ == "__main__":
    unittest.main()
