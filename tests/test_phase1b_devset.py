"""Tests for the Phase 1B §3 curation of v1 as a development set (``fincode_synth.devset``)."""
from __future__ import annotations

import csv
import io
import json
import random
import re
import unittest
from pathlib import Path

from fincode_synth.audit import dataset_audit as A
from fincode_synth.devset import audit_bundle as AB
from fincode_synth.devset import curate as C
from fincode_synth.devset import repairs as R
from fincode_synth.execution.sql_runner import run_sql

ROOT = Path(__file__).resolve().parents[1]
HAVE_V1 = (ROOT / "data/processed/fincode_all.jsonl").exists()
D, RP = C.DATA_OUT.as_posix(), C.REPORT_OUT.as_posix()
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\"[^\"]*\"|'[^']*'")


def _jsonl(text: str) -> list[dict]:
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def _csv(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


class DropGroupingKeysTests(unittest.TestCase):
    CODE = ('import pandas as pd\n\ndf = pd.read_csv("data/raw/csv/x.csv")\n'
            'result = df.groupby(["account_type", "branch_region"], as_index=False)["amount"].sum()')

    def test_only_the_key_argument_changes(self):
        out = R.drop_grouping_keys(self.CODE, "python", ["branch_region"])
        self.assertEqual(out, self.CODE.replace('["account_type", "branch_region"]', '"account_type"'))

    def test_no_edit_when_ambiguous(self):
        self.assertIsNone(R.drop_grouping_keys(self.CODE, "sql", ["branch_region"]))
        self.assertIsNone(R.drop_grouping_keys(self.CODE, "python", ["account_type", "branch_region"]))
        twice = self.CODE + '\nother = df.groupby(["a", "b"])["c"].sum()'
        self.assertIsNone(R.drop_grouping_keys(twice, "python", ["branch_region"]))


@unittest.skipUnless(HAVE_V1, "v1 corpus not present")
class DevSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cur = C.build(ROOT)
        cls.texts = C.render_outputs(cls.cur)
        cls.dev = _jsonl(cls.texts[f"{D}/dev_records.jsonl"])
        cls.qua = _jsonl(cls.texts[f"{D}/quarantine.jsonl"])
        cls.lineage = _csv(cls.texts[f"{D}/lineage_map.csv"])
        cls.v1 = [json.loads(x) for x in (ROOT / "data/processed/fincode_all.jsonl").read_text(encoding="utf-8").splitlines()
                  if x.strip()]
        cls.v1_by_id = {r["id"]: r for r in cls.v1}

    def test_kept_removed_and_quarantined_partition_v1(self):
        kept = [r["id"] for r in self.dev]
        removed = [r["removed_id"] for r in self.lineage]
        quarantined = [r["id"] for r in self.qua]
        self.assertEqual(len(kept) + len(removed) + len(quarantined), 8000)
        self.assertEqual(set(kept) | set(removed) | set(quarantined), set(self.v1_by_id))
        self.assertEqual(len(set(kept) | set(removed) | set(quarantined)), 8000)

    def test_lineage_map_points_every_removed_id_to_its_retained_representative(self):
        kept = {r["id"]: r for r in self.dev}
        quarantined = {r["id"]: r for r in self.qua}
        removed = {r["removed_id"] for r in self.lineage}
        members = {}
        for row in self.lineage:
            rep = row["representative_id"]
            self.assertNotIn(rep, removed)
            self.assertIn(rep, set(kept) | set(quarantined))
            self.assertEqual(row["representative_decision"], (kept.get(rep) or quarantined[rep])["curation"]["decision"])
            if row["representative_decision"] != "QUARANTINE":
                self.assertIn(rep, kept)
            self.assertEqual(row["reason_code"], "DROP_DUPLICATE")
            a = dict(self.v1_by_id[row["removed_id"]], id=None)
            b = dict(self.v1_by_id[rep], id=None)
            self.assertEqual(a, b)  # exact duplicate of the representative's original content
            members.setdefault(rep, []).append(row["removed_id"])
        for rep, ids in members.items():
            self.assertLess(rep, min(ids))  # representative = lowest id
            self.assertEqual((kept.get(rep) or quarantined[rep])["curation"]["representative_of"], len(ids))

    def test_the_52_metadata_repairs_are_complete_and_match_the_fixture(self):
        header = (ROOT / "data/raw/csv/bank_accounts.csv").read_text(encoding="utf-8").splitlines()[0].split(",")
        empty = [r["id"] for r in self.v1 if any(not t["columns"] for t in r["schema_context"]["tables"])]
        self.assertEqual(len(empty), 52)
        kept = {r["id"]: r for r in self.dev}
        rep_of = {r["removed_id"]: r["representative_id"] for r in self.lineage}
        for i in empty:
            rec = kept[rep_of.get(i, i)]
            self.assertEqual(rec["curation"]["decision"], "REPAIR")
            self.assertIn("schema_context", rec["curation"]["repaired_fields"])
            self.assertEqual(rec["schema_context"]["tables"], [{"name": "bank_accounts", "columns": header}])
            self.assertEqual(rec["curation"]["original"]["schema_context"], self.v1_by_id[rec["id"]]["schema_context"])
            self.assertTrue(all(rp["verified"] for rp in rec["curation"]["repairs"]))
        for rec in self.dev + self.qua:
            self.assertTrue(all(t["columns"] for t in rec["schema_context"]["tables"]), rec["id"])

    def test_no_case_folding_and_no_unlisted_edits(self):
        for rec in self.dev + self.qua:
            orig = self.v1_by_id[rec["id"]]
            repaired = set(rec["curation"]["repaired_fields"])
            for k, v in orig.items():
                if k not in repaired:
                    self.assertEqual(rec[k], v, f"{rec['id']}.{k}")  # byte-identical (case included)
            if "code" in repaired:
                self.assertLessEqual(set(_TOKEN.findall(rec["code"])), set(_TOKEN.findall(orig["code"])))
                for ccy in ("USD", "GBP", "EUR"):
                    self.assertEqual(rec["code"].count(ccy), orig["code"].count(ccy))
        self.assertEqual(sum(1 for r in self.qua if r["curation"]["repaired_fields"]), 0)

    def test_business_task_ids_are_deterministic_and_content_based(self):
        c = self.cur.corpus
        shuffled = list(c.records)
        random.Random(7).shuffle(shuffled)
        again, sigs, fallbacks = C.business_task_ids(shuffled, c.template)
        self.assertEqual(again, self.cur.business_task)
        self.assertEqual(fallbacks, 0)
        self.assertTrue(all(re.fullmatch(r"bt_[0-9a-f]{12}", v) for v in again.values()))
        for row in self.lineage:  # duplicates share their representative's task
            self.assertEqual(again[row["removed_id"]], again[row["representative_id"]])
        # documented SQL<->Python pair with equal parameters: one business task for both languages
        for days in (30, 60, 90):
            ids = {again[r["id"]] for r in c.records if c.template[r["id"]] == "loan_delinquency"
                   and f"> {days}" in r["code"]}
            self.assertEqual(len(ids), 1, days)

    def test_repaired_and_proposed_code_executes(self):
        db = ROOT / "data/raw/finance_fixture.db"
        sql_codes = [p["proposed_value"] for r in self.qua for p in r["curation"]["proposed_repairs"]
                     if r["language"] == "sql" and p["field"] == "code"]
        sql_codes += [r["code"] for r in self.dev if r["language"] == "sql" and "code" in r["curation"]["repaired_fields"]]
        self.assertTrue(sql_codes)
        for code in sql_codes:
            run = run_sql(code, db)
            self.assertTrue(run.ok, run.error)
            self.assertTrue(run.result["rows"])
        py_codes = [r["code"] for r in self.dev if r["language"] == "python" and r["curation"]["repaired_fields"]]
        self.assertTrue(py_codes)
        with AB.scratch_workdir(ROOT) as work, R.Executor(ROOT, work) as ex:
            for code in py_codes:
                self.assertTrue(ex.run("python", code)["ok"], code)
        for r in self.dev:
            self.assertTrue(all(rp["verified"] for rp in r["curation"]["repairs"]), r["id"])

    def test_every_group_has_a_decision_and_rationale(self):
        log = _csv(self.texts[f"{RP}/curation_log.csv"])
        self.assertEqual(len(log), len(self.dev) + len(self.qua))
        for row in log:
            self.assertIn(row["decision"], ("KEEP", "REPAIR", "QUARANTINE"))
            self.assertTrue(row["rationale"])
            for code in row["reason_codes"].split(";"):
                self.assertEqual(C.REASON_CODES[code][0], row["decision"] if code.startswith(("QUARANTINE", "REPAIR")) else "KEEP")
        counts = _csv(self.texts[f"{RP}/before_after_counts.csv"])
        total = next(r for r in counts if r["dimension"] == "all")
        self.assertEqual((int(total["before"]), int(total["after_dedup"]), int(total["after_quarantine"])),
                         (8000, len(log), len(self.dev)))

    def test_audit_bundle_reuses_phase1a_rule_counts(self):
        findings = _csv(self.texts[f"{RP}/audit_bundle/record_findings.csv"])
        per_rule = {}
        for r in findings:
            per_rule[r["rule_id"]] = per_rule.get(r["rule_id"], 0) + 1
        self.assertEqual(per_rule["FIN-13"], 8000)
        self.assertEqual(per_rule["DEV-META-01"], 52)
        self.assertEqual(per_rule["FIN-03"], 1415)  # Phase 1A differential execution
        self.assertEqual(len(_csv(self.texts[f"{RP}/audit_bundle/record_index.csv"])), 8000)
        self.assertEqual(len(_csv(self.texts[f"{RP}/audit_bundle/fixture_columns.csv"])),
                         sum(len(t.columns) for t in A.read_fixture(ROOT).values()))

    def test_written_outputs_equal_a_fresh_build(self):
        present = [rel for rel in self.texts if (ROOT / rel).exists()]
        if not present:
            self.skipTest("outputs not written yet (run python -m fincode_synth.devset.curate)")
        for rel in present:
            self.assertEqual((ROOT / rel).read_text(encoding="utf-8"), self.texts[rel], rel)


if __name__ == "__main__":
    unittest.main()
