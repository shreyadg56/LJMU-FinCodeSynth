"""Phase 1B two-workflow pilot: exit check, negative controls, parity, hand-derived values and determinism.

The pilot is run end to end into a scratch directory under ``reports/phase1b/pilot/_test_scratch`` (removed
afterwards) and its outputs are compared byte for byte with the committed ones in ``reports/phase1b/pilot``.
"""
from __future__ import annotations

import json
import shutil
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path

from fincode_synth.execution.sql_runner import run_sql
from fincode_synth.pilot.contracts import CONTRACTS, MAIN, PT_EDGE, RM_EDGE
from fincode_synth.pilot.fixtures import build_fixtures, materialise_all
from fincode_synth.pilot.oracle import HAND_DERIVED, check_hand_derived, round_half_up
from fincode_synth.pilot.references import implementations, reference
from fincode_synth.pilot.run import run_pilot

ROOT = Path(__file__).resolve().parents[1]
COMMITTED = ROOT / "reports" / "phase1b" / "pilot"
SCRATCH = COMMITTED / "_test_scratch"

GUIDELINE_CONTROLS = {("posted_totals", "cross_currency"), ("posted_totals", "double_count"),
                      ("posted_totals", "branch_region_in_grain"), ("regional_margin", "cross_currency"),
                      ("regional_margin", "branch_region_in_grain"), ("regional_margin", "gross_sales_denominator"),
                      ("regional_margin", "average_of_line_margins")}


def tearDownModule() -> None:
    shutil.rmtree(SCRATCH, ignore_errors=True)


def _row(result, key):
    return next(r for r in result["rows"] if r[:len(key)] == list(key))


class PilotRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = SCRATCH / "run"
        shutil.rmtree(cls.out, ignore_errors=True)
        cls.res = run_pilot(cls.out, with_env=False)
        cls.runs = {(r["workflow"], r["implementation"], r["language"]): r for r in cls.res["runs"]}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def test_exit_check(self):
        self.assertTrue(self.res["exit_check"]["passed"], self.res["exit_check"])
        self.assertEqual(self.res["verdict"]["pilot_exit_check"], "PASSED")
        self.assertEqual([c.contract_id for c in MAIN], ["posted_totals", "regional_margin"])
        self.assertFalse(any(c.missing_sections() for c in MAIN))
        ref_runs = [(r, f) for r in self.res["runs"] if r["stage"] == "pilot" and r["role"] == "reference"
                    for f in r["fixtures"]]
        self.assertEqual(len({(r["workflow"], r["language"]) for r, _ in ref_runs}), 4)
        self.assertEqual(len(ref_runs), 8)
        self.assertEqual(Counter(f["kind"] for _, f in ref_runs), {"clean": 4, "edge": 4})
        self.assertTrue(all(f["observed_outcome"] == "pass" for _, f in ref_runs))
        self.assertEqual({f["ground_truth"] for _, f in ref_runs if f["kind"] == "edge"}, {"hand_derived"})

    def test_negative_controls_rejected_for_expected_reason(self):
        controls = [r for r in self.res["runs"] if r["role"] == "negative_control"]
        self.assertTrue(GUIDELINE_CONTROLS <= {(r["workflow"], r["implementation"]) for r in controls})
        for r in controls:
            nc = CONTRACTS[r["workflow"]].control(r["implementation"])
            with self.subTest(workflow=r["workflow"], control=r["implementation"], language=r["language"]):
                self.assertFalse(r["ex"])
                self.assertTrue(r["ok"])
                for f in r["fixtures"]:
                    self.assertEqual(f["observed_outcome"], nc.expected_outcome(f["fixture_id"]), f["detail"])
                self.assertTrue(any(f["observed_outcome"] != "pass" for f in r["fixtures"]))

    def test_controls_are_single_defect_mutants(self):
        for cid in CONTRACTS:
            for impl in implementations(cid):
                if impl.role == "negative_control":
                    self.assertEqual(len(impl.mutation), 1, (cid, impl.impl_id))
                    self.assertNotEqual(impl.code, reference(cid, impl.language).code)

    def test_parity(self):
        refs = [p for p in self.res["parity"] if p["role"] == "reference"]
        self.assertEqual(len(refs), 8)  # 4 contracts x (clean, edge)
        self.assertTrue(all(p["identical"] for p in self.res["parity"]), [p for p in self.res["parity"]
                                                                        if not p["identical"]])
        self.assertTrue(all(f["parity_ok"] for f in self.res["fixtures"].values()))

    def test_weighting_case_39_13_vs_36_67(self):
        for lang in ("sql", "python"):
            pred = {impl: next(f for f in self.runs[("regional_margin", impl, lang)]["fixtures"]
                               if f["fixture_id"] == RM_EDGE)["predicted"]
                    for impl in ("reference", "average_of_line_margins", "gross_sales_denominator")}
            self.assertEqual(_row(pred["reference"], ("EMEA", "GBP"))[4], 39.13)
            self.assertEqual(_row(pred["average_of_line_margins"], ("EMEA", "GBP"))[4], 36.67)
            self.assertEqual(_row(pred["gross_sales_denominator"], ("EMEA", "GBP"))[4], 35.71)

    def test_follow_up_cases(self):
        self.assertTrue(self.res["follow_up_check"]["passed"], self.res["follow_up_check"])
        for cid in ("fiscal_boundary", "missing_values"):
            runs = [r for r in self.res["runs"] if r["workflow"] == cid]
            self.assertTrue(any(r["role"] == "negative_control" for r in runs))
            self.assertTrue(all(r["ok"] for r in runs))

    def test_records(self):
        self.assertEqual(self.res["record_schema_errors"], {})
        self.assertTrue(self.res["validation_gates_ok"])
        self.assertEqual(self.res["records"]["posted_totals"]["sql"], "FCS2-PILOT-BANKING-0001-01-SQL")
        recs = [json.loads(line) for line in (self.out / "records.jsonl").read_text().splitlines()]
        self.assertEqual(len(recs), 8)
        for rec in recs:
            gt = {t["fixture_id"]: t["ground_truth"] for t in rec["tests"]}
            self.assertEqual(sorted(gt.values()), ["hand_derived", "independent_oracle"])

    def test_outputs(self):
        csv_lines = (self.out / "pilot_results.csv").read_text().splitlines()
        self.assertEqual(len(csv_lines) - 1, sum(len(r["fixtures"]) for r in self.res["runs"]))
        self.assertTrue(all(line.endswith(",true") for line in csv_lines[1:]))
        self.assertEqual(len(list((self.out / "traces").glob("*.json"))), 4)
        report = (self.out / "Pilot_Report.md").read_text()
        self.assertTrue(report.rstrip().endswith("Pilot exit check: PASSED"))

    def test_rerun_matches_committed_outputs(self):
        """Byte-identical outputs on rerun (the committed JSON differs only in its environment block)."""
        if not (COMMITTED / "pilot_results.csv").exists():
            self.skipTest("committed pilot outputs not present")
        generated = [p.relative_to(self.out) for p in sorted(self.out.rglob("*")) if p.is_file()]
        for rel in [str(p) for p in generated if p.name != "pilot_results.json"]:
            with self.subTest(file=rel):
                self.assertEqual((self.out / rel).read_bytes(), (COMMITTED / rel).read_bytes())
        committed = json.loads((COMMITTED / "pilot_results.json").read_text())
        committed.pop("environment", None)
        self.assertEqual(committed, json.loads((self.out / "pilot_results.json").read_text()))


class HandDerivedTests(unittest.TestCase):
    def test_oracle_reproduces_hand_derived(self):
        checks = check_hand_derived(build_fixtures())
        self.assertEqual(set(checks), set(HAND_DERIVED))
        for fid, chk in checks.items():
            with self.subTest(fixture=fid):
                self.assertTrue(chk["matches"], chk)

    def test_weighting_arithmetic(self):
        lines = [(Decimal("2000"), Decimal("1200")), (Decimal("300"), Decimal("200"))]
        net, cost = sum(n for n, _ in lines), sum(c for _, c in lines)
        self.assertEqual(round_half_up((net - cost) * 100 / net), Decimal("39.13"))
        self.assertEqual(round_half_up(sum((n - c) * 100 / n for n, c in lines) / len(lines)), Decimal("36.67"))
        row = next(r for r in HAND_DERIVED[RM_EDGE].rows if r[:2] == ("EMEA", "GBP"))
        self.assertEqual(row[2:], (2300.00, 1400.00, 39.13))

    def test_zero_net_sales_gives_null_margin(self):
        row = next(r for r in HAND_DERIVED[RM_EDGE].rows if r[:2] == ("APAC", "JPY"))
        self.assertEqual(row[2], 0.0)
        self.assertIsNone(row[4])


class DeterminismTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dirs = [SCRATCH / "determinism_a", SCRATCH / "determinism_b"]
        for d in cls.dirs:
            shutil.rmtree(d, ignore_errors=True)
        cls.manifests = [materialise_all(d) for d in cls.dirs]

    @classmethod
    def tearDownClass(cls):
        for d in cls.dirs:
            shutil.rmtree(d, ignore_errors=True)

    def test_fixture_generation_is_deterministic(self):
        self.assertEqual(self.manifests[0], self.manifests[1])
        a, b = self.dirs
        files = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
        self.assertEqual(len(files), 24)  # 6 fixtures x (2 CSV + sqlite + json)
        for rel in files:
            with self.subTest(file=str(rel)):
                self.assertEqual((a / rel).read_bytes(), (b / rel).read_bytes())
        self.assertEqual({k: v.rows() for k, v in build_fixtures().items()},
                         {k: v.rows() for k, v in build_fixtures().items()})

    def test_fixtures_have_typed_columns_and_real_nulls(self):
        d = self.dirs[0] / RM_EDGE
        run = run_sql("SELECT typeof(gross_sales), typeof(cost_of_sales), typeof(sale_date) FROM sales_lines "
                      "WHERE line_id IN (1, 4) ORDER BY line_id", d / "fixture.sqlite")
        self.assertTrue(run.ok, run.error)
        self.assertEqual(run.result["rows"], [["real", "real", "text"], ["real", "null", "text"]])
        run = run_sql("SELECT SUM(amount IS NULL), SUM(currency IS NULL), SUM(posting_date IS NULL) FROM transactions",
                      self.dirs[0] / PT_EDGE / "fixture.sqlite")
        self.assertEqual(run.result["rows"], [[1, 1, 2]])


if __name__ == "__main__":
    unittest.main()
