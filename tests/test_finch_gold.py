"""FINCH gold-execution scoring (evaluation.finch_gold) on a tiny synthetic database – no FINCH data needed."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fincode_synth.evaluation.finch_gold import FinchGoldScorer, build_gold, load_gold

DB_REL = "data/raw/finch/text2sql-db/text2sql/spider/tiny/tiny.sqlite"
SCORE_KEYS = {"em", "syntax_ok", "executable", "ex", "exec_ok", "fixtures_matched", "n_fixtures", "error_types",
              "outcome", "fixture_outcomes"}


def record(n: int, sql: str, fixture: str = "finch:tiny") -> dict:
    return {"task_id": f"FCS2-FIN-TEST-{n:06d}-01-SQL", "language": "sql", "dialect": "sqlite",
            "source": {"dataset": "FINCH", "finch_db_name": "spider"}, "intent": {"text": "q"},
            "schema": {"db_id": fixture.split(":")[1], "tables": [{"name": "acct"}]},
            "reference": {"code": sql},
            "tests": [{"fixture_id": fixture, "expected": None, "ground_truth": "gold_execution"}]}


class FinchGoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        root = cls.root = Path(cls._tmp.name)
        db = root / DB_REL
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(db)
        con.executescript("CREATE TABLE acct (id INTEGER PRIMARY KEY, kind TEXT, bal REAL);"
                          "INSERT INTO acct VALUES (1,'cur',10.0),(2,'sav',20.0),(3,'sav',5.5),(4,'cur',NULL);")
        con.commit()
        con.close()
        data = db.read_bytes()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        bad = "data/raw/finch/text2sql-db/text2sql/spider/bad/bad.sqlite"
        (root / bad).parent.mkdir(parents=True)
        (root / bad).write_bytes(data)
        (root / "data/interim/finch").mkdir(parents=True)
        (root / "data/interim/finch/db_index.json").write_text(json.dumps({"finch:tiny": DB_REL, "finch:bad": bad}))
        (root / "data/manifests").mkdir(parents=True)
        (root / "data/manifests/finch.json").write_text(json.dumps({"files_not_retrieved": [
            {"path": DB_REL, "sha256_expected": None, "git_blob_sha1_expected": blob},
            {"path": bad, "sha256_expected": None, "git_blob_sha1_expected": "0" * 40}]}))
        cls.mtime = db.stat().st_mtime_ns
        cls.recs = {
            "ok": record(1, "SELECT kind, SUM(bal) FROM acct GROUP BY kind"),
            "empty": record(2, "SELECT id FROM acct WHERE bal > 1000"),
            "error": record(3, "SELECT nope FROM acct"),
            "unverified": record(4, "SELECT id FROM acct", fixture="finch:bad"),
            "unordered_limit": record(5, "SELECT id FROM acct LIMIT 1"),
            "ordered_limit": record(6, "SELECT id FROM acct ORDER BY id LIMIT 1"),
            "lowercased": record(7, "SELECT id FROM acct WHERE kind = 'CUR'"),
        }
        cls.counts = build_gold(root, records=[("test", r) for r in cls.recs.values()], processes=1)
        cls.gold = load_gold(root)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def g(self, name: str) -> dict:
        return self.gold[self.recs[name]["task_id"]]

    def test_build_statuses_and_read_only(self):
        self.assertEqual({k: self.g(k)["status"] for k in ("ok", "empty", "error", "unverified")},
                         {"ok": "ok", "empty": "empty", "error": "error", "unverified": "db_missing"})
        self.assertEqual(self.g("error")["error_type"], "sql_no_such_column")
        self.assertEqual(self.g("ok")["db_path"], DB_REL)
        self.assertEqual(sorted(map(tuple, self.g("ok")["expected"]["rows"])), [("cur", 10.0), ("sav", 25.5)])
        self.assertEqual(self.counts["by_partition_status"]["test"], {"db_missing": 1, "empty": 2, "error": 1, "ok": 3})
        self.assertEqual(self.counts["databases"]["summary"], {"checksum_mismatch": 1, "verified": 1})
        self.assertTrue(self.g("unordered_limit")["order_sensitive"])
        self.assertFalse(self.g("ordered_limit")["order_sensitive"])
        self.assertTrue(self.g("lowercased")["empty_nonempty_nocase"])
        self.assertEqual(self.counts["empty_case_probe"]["test"], {"nonempty_with_nocase_literals": 1, "not_probed": 1})
        self.assertEqual((self.root / DB_REL).stat().st_mtime_ns, self.mtime)

    def test_pass_mismatch_and_errors(self):
        rec = self.recs["ok"]
        with FinchGoldScorer(self.gold, root=self.root) as sc:
            own = sc.score(rec, rec["reference"]["code"])
            self.assertEqual(set(own), SCORE_KEYS)
            self.assertEqual((own["executable"], own["ex"], own["exec_ok"], own["em"], own["outcome"]),
                             (True, True, True, True, "pass"))
            self.assertEqual(own["fixture_outcomes"], "finch:tiny=pass")
            alt = sc.score(rec, "SELECT kind AS k, TOTAL(bal) FROM acct GROUP BY kind ORDER BY kind DESC")
            self.assertEqual((alt["ex"], alt["em"], alt["outcome"]), (True, False, "pass"))
            mis = sc.score(rec, "SELECT kind, MAX(bal) FROM acct GROUP BY kind")
            self.assertEqual((mis["ex"], mis["exec_ok"], mis["outcome"]), (False, True, "mismatch:value_mismatch"))
            self.assertEqual(sc.score(rec, "SELECT kind FROM acct")["outcome"], "mismatch:column_count")
            err = sc.score(rec, "SELECT kind, SUM(nope) FROM acct GROUP BY kind")
            self.assertEqual((err["ex"], err["exec_ok"], err["outcome"], err["error_types"]),
                             (False, False, "runtime_error", "sql_no_such_column:1"))
            self.assertEqual(sc.score(rec, "SELEC kind FROM acct")["outcome"], "syntax_error")
            self.assertEqual(sc.score(rec, "DELETE FROM acct")["outcome"], "policy_rejection")
            tr = sc.trace(rec, rec["reference"]["code"])
            self.assertEqual(tr["summary"]["outcome"], "pass")
            self.assertEqual(tr["fixtures"][0]["expected"]["total_rows"], 2)
        self.assertEqual((self.root / DB_REL).stat().st_mtime_ns, self.mtime)

    def test_not_executable_is_em_only(self):
        sc = FinchGoldScorer(self.gold, root=self.root)
        stale = {**self.recs["ok"], "reference": {"code": "SELECT 1"}}
        for rec in (self.recs["empty"], self.recs["error"], self.recs["unverified"], stale,
                    record(99, "SELECT id FROM acct")):
            s = sc.score(rec, rec["reference"]["code"])
            self.assertEqual(set(s), SCORE_KEYS)
            self.assertEqual((s["executable"], s["ex"], s["exec_ok"], s["outcome"], s["em"]),
                             (False, None, None, None, True))
        self.assertEqual(sc.stats["stale_gold"], 1)
        self.assertEqual(sc.stats["executions"], 0)


if __name__ == "__main__":
    unittest.main()
