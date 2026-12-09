"""Tests for the banking / trading / credit-risk / regulatory synthetic v2 databases.

* hand-derived unit tests of the shared rule helpers in ``_bank_risk_common`` (sign convention,
  ledger impact, FX conversion, as-of lookups, business-day arithmetic, DPD derivation, buckets,
  loan status, ECL proxy, breach / RAG / headroom by direction, submission timeliness, weighted
  averages and banding);
* fixture invariants: primary keys, FK integrity on non-quality fixtures, ledger balances that
  reconcile to snapshots, reversal pairing, prices only on trading days, T+n settlement, loan status
  and DPD consistent with schedule and payments, loan chronology, ratios consistent with their
  components, observations inside entity reporting windows, determinism of ``build_fixtures``;
* hand-derived expectations on the edge fixtures (DPD 90/91 boundary, closed loan, values exactly at
  regulatory limits, restatements, a 25% large exposure);
* rule dictionary and spec metadata (prefixes, applies_to, paraphrase checks, styles);
* spec validation: one family of every template passes every gate in SQL and Pandas, and mutated
  references (wrong sign, first version wins, at-limit counted as breach, latest version ignored,
  DPD >= 90 as non-performing) are rejected (negative controls).
"""
from __future__ import annotations

import dataclasses
import random
import tempfile
import unittest
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from fincode_synth.execution.py_runner import PythonSandbox
from fincode_synth.synthetic_v2.domains import _bank_risk_common as C
from fincode_synth.synthetic_v2.domains import core_banking, credit_risk, regulatory_reporting, treasury_trading
from fincode_synth.synthetic_v2.generate import _stable_offset
from fincode_synth.tasks.build import FixtureSet, validate_family
from fincode_synth.tasks.fixtures import materialise

MODULES = (core_banking, treasury_trading, credit_risk, regulatory_reporting)
PREFIX = {"core_banking": "BNK-", "treasury_trading": "TRD-", "credit_risk": "RSK-", "regulatory_reporting": "REG-"}
SEED = 20260101
_CACHE: dict[str, dict] = {}


def _seed(mod) -> int:
    return SEED + _stable_offset(mod.DB_ID)


def _fixtures(mod) -> dict:
    if mod.DB_ID not in _CACHE:
        _CACHE[mod.DB_ID] = {f.fixture_id: f for f in mod.build_fixtures(_seed(mod))}
    return _CACHE[mod.DB_ID]


def _rows(mod, kind: str) -> dict[str, list[dict]]:
    return _fixtures(mod)[f"{mod.DB_ID}__{kind}"].rows()


# ============================================================================= helper rules
class HelperRuleTests(unittest.TestCase):
    def test_sign_convention_and_ledger_impact(self):
        self.assertEqual(C.signed_amount(100.0, "CR"), 100.0)
        self.assertEqual(C.signed_amount(100.0, "DR"), -100.0)
        self.assertTrue(C.is_ledger_impacting({"status": "posted", "posting_date": "2024-01-02"}))
        self.assertTrue(C.is_ledger_impacting({"status": "reversed", "posting_date": "2024-01-02"}))
        self.assertFalse(C.is_ledger_impacting({"status": "pending", "posting_date": None}))
        self.assertFalse(C.is_ledger_impacting({"status": "posted", "posting_date": None}))
        self.assertTrue(C.is_effective_activity({"status": "posted", "txn_type": "deposit", "posting_date": "2024-01-02"}))
        self.assertFalse(C.is_effective_activity({"status": "posted", "txn_type": "reversal", "posting_date": "2024-01-02"}))
        self.assertFalse(C.is_effective_activity({"status": "reversed", "txn_type": "deposit", "posting_date": "2024-01-02"}))

    def test_fx_conversion_and_as_of(self):
        self.assertEqual(C.fx_convert(250.0, "GBP", "GBP", None), 250.0)      # same currency: rate 1
        self.assertIsNone(C.fx_convert(250.0, "CHF", "GBP", None))            # missing rate: never 0
        self.assertAlmostEqual(C.fx_convert(100.0, "EUR", "GBP", 0.85), 85.0)
        pts = [("2024-01-31", 1.10), ("2024-02-29", 1.20)]
        self.assertEqual(C.as_of(pts, "2024-02-15"), ("2024-01-31", 1.10))
        self.assertEqual(C.as_of(pts, "2024-02-29"), ("2024-02-29", 1.20))
        self.assertIsNone(C.as_of(pts, "2024-01-30"))

    def test_business_day_arithmetic(self):
        uk, ex = C.UK_BANK_HOLIDAYS, C.EXCHANGE_HOLIDAYS
        # Good Friday 2024-03-29 and Easter Monday 2024-04-01 are UK bank holidays
        self.assertEqual(C.next_business_day(date(2024, 3, 29), uk), date(2024, 4, 2))
        self.assertEqual(C.next_business_day(date(2024, 4, 3), uk), date(2024, 4, 3))
        self.assertEqual(C.add_business_days(date(2024, 12, 24), 1, uk), date(2024, 12, 27))
        # T+2 from Wednesday 2025-04-16 skips Good Friday 2025-04-18 and the weekend
        self.assertEqual(C.add_business_days(date(2025, 4, 16), 2, ex), date(2025, 4, 21))
        self.assertEqual(C.month_end(date(2024, 2, 10)), date(2024, 2, 29))
        self.assertEqual(C.add_months_clip(date(2024, 8, 31), -6), date(2024, 2, 29))
        self.assertEqual(C.add_months_clip(date(2023, 3, 31), -1), date(2023, 2, 28))
        self.assertEqual(C.last_business_day(2024, 3, uk), date(2024, 3, 28))

    def test_dpd_derivation(self):
        inst = [(1, "2024-01-31", 100.0), (2, "2024-02-29", 100.0), (3, "2024-03-31", 100.0)]
        # paid 150 by 2024-03-31: installment 2 (cum 200) is the oldest uncovered → 31 days
        self.assertEqual(C.dpd_as_of(inst, [("2024-02-05", 100.0), ("2024-03-10", 50.0)], "2024-03-31"),
                         (31, "2024-02-29"))
        # a shortfall within the 0.005 tolerance counts as covered; inst 3 is due today → DPD 0
        self.assertEqual(C.dpd_as_of(inst, [("2024-02-28", 199.996)], "2024-03-31"), (0, "2024-03-31"))
        # payments after the reporting date are ignored
        self.assertEqual(C.dpd_as_of(inst, [("2024-04-02", 300.0)], "2024-03-31"), (60, "2024-01-31"))
        self.assertEqual(C.dpd_as_of(inst, [("2024-01-31", 300.0)], "2024-03-31"), (0, None))

    def test_buckets_and_status(self):
        scheme = [("current", 0, 0), ("1-30", 1, 30), ("31-60", 31, 60), ("61-90", 61, 90), ("90+", 91, None)]
        self.assertEqual([C.dpd_bucket(x, scheme) for x in (0, 1, 30, 31, 90, 91, 400)],
                         ["current", "1-30", "1-30", "31-60", "61-90", "90+", "90+"])
        self.assertEqual(C.loan_status_expected(0, 0.004), "closed")
        self.assertEqual(C.loan_status_expected(0, 100.0), "current")
        self.assertEqual(C.loan_status_expected(90, 1.0), "past_due")
        self.assertEqual(C.loan_status_expected(91, 1.0), "default")
        self.assertAlmostEqual(C.ecl_proxy(1000.0, 0.02, 0.45), 9.0)
        self.assertAlmostEqual(C.weighted_average([(0.01, 100.0), (0.03, 300.0)]), 0.025)
        self.assertIsNone(C.weighted_average([]))
        ltv = [("<=50%", None, 0.5), ("50-80%", 0.5, 0.8), ("80-100%", 0.8, 1.0), (">100%", 1.0, None)]
        self.assertEqual([C.band_label(x, ltv) for x in (0.5, 0.5001, 0.8, 1.0, 1.0001)],
                         ["<=50%", "50-80%", "50-80%", "80-100%", ">100%"])

    def test_breach_rag_headroom_by_direction(self):
        self.assertFalse(C.breach("minimum", 7.0, 7.0))     # at the limit = compliant
        self.assertTrue(C.breach("minimum", 6.99, 7.0))
        self.assertFalse(C.breach("maximum", 25.0, 25.0))
        self.assertTrue(C.breach("maximum", 25.01, 25.0))
        with self.assertRaises(ValueError):
            C.breach("none", 1.0, 1.0)
        self.assertAlmostEqual(C.breach_amount("minimum", 6.5, 7.0), 0.5)
        self.assertAlmostEqual(C.breach_amount("maximum", 26.0, 25.0), 1.0)
        self.assertEqual(C.rag_status("minimum", 7.0, 7.0, 8.5), "AMBER")
        self.assertEqual(C.rag_status("minimum", 8.5, 7.0, 8.5), "GREEN")  # at warning = GREEN
        self.assertEqual(C.rag_status("minimum", 6.99, 7.0, 8.5), "RED")
        self.assertEqual(C.rag_status("maximum", 1.1, 1.2, 1.1), "GREEN")
        self.assertEqual(C.rag_status("maximum", 1.2, 1.2, 1.1), "AMBER")
        self.assertEqual(C.rag_status("maximum", 1.2001, 1.2, 1.1), "RED")
        self.assertAlmostEqual(C.headroom_pct("minimum", 7.7, 7.0), 10.0)
        self.assertAlmostEqual(C.headroom_pct("maximum", 20.0, 25.0), 20.0)
        self.assertLess(C.headroom_pct("maximum", 26.0, 25.0), 0)

    def test_submission_timeliness(self):
        self.assertEqual(C.submission_timeliness("2025-02-11", "2025-02-11", "2025-03-31"), ("on_time", 0))
        self.assertEqual(C.submission_timeliness("2025-02-12", "2025-02-11", "2025-03-31"), ("late", 1))
        self.assertEqual(C.submission_timeliness(None, "2025-02-11", "2025-03-31"), ("missing", 48))


# ======================================================================== fixture invariants
class FixtureInvariantTests(unittest.TestCase):
    def test_primary_keys_unique_and_foreign_keys_resolve(self):
        for mod in MODULES:
            for fid, fx in _fixtures(mod).items():
                for tname, tab in fx.tables.items():
                    pk = tab.pk
                    if pk:
                        keys = Counter(tuple(r[c] for c in pk) for r in tab.rows)
                        dup = [k for k, n in keys.items() if n > 1]
                        self.assertFalse(dup, f"{fid}.{tname} duplicate keys {dup[:3]}")
                    if fx.kind == "quality":
                        continue
                    for c in tab.columns:
                        if not c.foreign_key:
                            continue
                        rt, rc = c.foreign_key.split(".")
                        ref = {r[rc] for r in fx.tables[rt].rows}
                        bad = [r[c.name] for r in tab.rows if r[c.name] is not None and r[c.name] not in ref]
                        self.assertFalse(bad, f"{fid}.{tname}.{c.name} orphans {bad[:3]}")

    def test_build_fixtures_is_deterministic(self):
        for mod in (credit_risk, regulatory_reporting):
            a = {f.fixture_id: f.rows() for f in mod.build_fixtures(_seed(mod))}
            self.assertEqual(a, {fid: fx.rows() for fid, fx in _fixtures(mod).items()})

    def test_core_banking_ledger_reconciles_and_reversals_pair(self):
        for kind in ("clean_a", "clean_b"):
            t = _rows(core_banking, kind)
            by_acct = defaultdict(list)
            for x in t["transactions"]:
                if C.is_ledger_impacting(x):
                    by_acct[x["account_id"]].append(x)
            for s in t["balance_snapshots"]:
                bal = sum(C.signed_amount(x["amount"], x["direction"]) for x in by_acct[s["account_id"]]
                          if x["posting_date"] <= s["snapshot_date"])
                self.assertAlmostEqual(bal, s["ledger_balance"], places=2, msg=f"{kind} {s}")
            txns = {x["txn_id"]: x for x in t["transactions"]}
            reversals = [x for x in t["transactions"] if x["txn_type"] == "reversal"]
            self.assertTrue(reversals)
            for r in reversals:
                orig = txns[r["reversal_of"]]
                self.assertEqual(orig["status"], "reversed")
                self.assertEqual(orig["amount"], r["amount"])
                self.assertNotEqual(orig["direction"], r["direction"])
            self.assertEqual(Counter(r["reversal_of"] for r in reversals).most_common(1)[0][1], 1)
            for x in t["transactions"]:
                if x["status"] == "pending":
                    self.assertIsNone(x["posting_date"])
                else:
                    self.assertTrue(C.is_business_day(C.D(x["posting_date"]), C.UK_BANK_HOLIDAYS))

    def test_treasury_prices_on_trading_days_and_settlement(self):
        for kind in ("clean_a", "clean_b", "edge"):
            t = _rows(treasury_trading, kind)
            open_days = {r["cal_date"] for r in t["trading_calendar"] if r["is_trading_day"]}
            self.assertTrue(all(p["price_date"] in open_days for p in t["market_prices"]), kind)
            self.assertTrue(all(x["trade_date"] in open_days for x in t["trades"]), kind)
            if kind == "edge":
                continue
            lag = {i["instrument_id"]: i["settlement_lag_days"] for i in t["instruments"]}
            for x in t["trades"]:
                self.assertEqual(x["settlement_date"],
                                 C.iso(treasury_trading.t_plus(C.D(x["trade_date"]), lag[x["instrument_id"]])))
            versions = defaultdict(list)
            for x in t["trades"]:
                versions[x["trade_id"]].append(x["version"])
            self.assertTrue(all(sorted(v) == list(range(1, len(v) + 1)) for v in versions.values()))

    def test_credit_status_dpd_and_chronology(self):
        for kind in ("clean_a", "clean_b", "edge"):
            t = _rows(credit_risk, kind)
            inst, pays = defaultdict(list), defaultdict(list)
            for s in t["repayment_schedule"]:
                inst[s["loan_id"]].append((s["installment_no"], s["due_date"], s["amount_due"]))
            for p in t["payments"]:
                pays[p["loan_id"]].append((p["payment_date"], p["amount"]))
            for s in t["loan_snapshots"]:
                self.assertEqual(s["status"], C.loan_status_expected(s["days_past_due"], s["outstanding_balance"]))
                if s["status"] != "closed":
                    dpd, _ = C.dpd_as_of(inst[s["loan_id"]], pays[s["loan_id"]], s["reporting_date"])
                    self.assertEqual(dpd, s["days_past_due"], f"{kind} {s}")
            open_snap = {(s["loan_id"], s["reporting_date"]) for s in t["loan_snapshots"] if s["status"] != "closed"}
            self.assertEqual({(e["loan_id"], e["reporting_date"]) for e in t["exposures"]}, open_snap)
            bors = {b["borrower_id"]: b for b in t["borrowers"]}
            loans = {ln["loan_id"]: ln for ln in t["loans"]}
            for ln in t["loans"]:
                self.assertGreaterEqual(ln["origination_date"], bors[ln["borrower_id"]]["onboarding_date"])
                self.assertGreater(ln["maturity_date"], ln["origination_date"])
            self.assertTrue(all(p["payment_date"] >= loans[p["loan_id"]]["origination_date"] for p in t["payments"]))

    def test_regulatory_ratios_consistent_and_windows_respected(self):
        R = regulatory_reporting
        for kind in ("clean_a", "clean_b"):
            t = _rows(R, kind)
            lat = R._latest(t)
            for (e, m, d), v in lat.items():
                if m in R.RATIO_DEF:
                    n, dn = R.RATIO_DEF[m]
                    self.assertAlmostEqual(v, lat[(e, n, d)] * 100.0 / lat[(e, dn, d)], delta=1e-4)
            ents = {x["entity_id"]: x for x in t["legal_entities"]}
            for o in t["observations"]:
                self.assertTrue(R._active(ents[o["entity_id"]], o["reporting_date"]))
                if R.METRIC[o["metric_code"]][4] == "quarterly":
                    self.assertIn(o["reporting_date"], R.QUARTER_ENDS)
                self.assertGreater(o["recorded_date"], o["reporting_date"])
            for s in t["return_schedule"]:
                self.assertTrue(C.is_business_day(C.D(s["due_date"]), C.UK_BANK_HOLIDAYS))
                self.assertGreater(s["due_date"], s["reporting_date"])


class EdgeExpectationTests(unittest.TestCase):
    def test_credit_edge_dpd_boundaries(self):
        snaps = {(s["loan_id"], s["reporting_date"]): s for s in _rows(credit_risk, "edge")["loan_snapshots"]}
        self.assertEqual((snaps[("XL07", "2024-06-30")]["days_past_due"], snaps[("XL07", "2024-06-30")]["status"]),
                         (90, "past_due"))
        self.assertEqual((snaps[("XL08", "2024-06-30")]["days_past_due"], snaps[("XL08", "2024-06-30")]["status"]),
                         (91, "default"))
        self.assertEqual(snaps[("XL30", "2024-06-30")]["days_past_due"], 0)   # split payment covers installment
        self.assertEqual(snaps[("XL31", "2024-06-30")]["days_past_due"], 10)  # 0.01 short
        self.assertEqual(snaps[("XL32", "2024-06-30")]["status"], "closed")

    def test_regulatory_edge_limits_and_restatements(self):
        R = regulatory_reporting
        t = _rows(R, "edge")
        lat = R._latest(t)
        self.assertEqual(lat[("LE02", "CET1_RATIO", "2024-12-31")], 7.0)   # exactly at the 7.0 minimum
        self.assertEqual(C.rag_status("minimum", 7.0, R._limit(t, "CET1_RATIO", "2024-12-31")["limit_value"], 8.5),
                         "AMBER")
        self.assertEqual(R._limit(t, "CET1_RATIO", "2025-03-31")["limit_value"], 7.5)  # tightened from 2025
        self.assertEqual(lat[("LE03", "TC_RATIO", "2024-12-31")], 12.0)    # v1 10.2 breach cured by restatement
        self.assertEqual(lat[("LE02", "NSFR", "2024-12-31")], 99.5)        # restated into breach
        atlas = sum(x["exposure_amount"] for x in t["large_exposures"]
                    if (x["entity_id"], x["reporting_date"], x["counterparty_group"]) == ("LE04", "2024-12-31", "GRP_ATLAS"))
        self.assertEqual(atlas * 100.0 / lat[("LE04", "T1_CAPITAL", "2024-12-31")], 25.0)
        self.assertNotIn(("LE03", "NSFR", "2024-06-30"), lat)


# ============================================================================ rules and specs
class RuleAndSpecMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.specs = {mod.DB_ID: mod.build_specs(_fixtures(mod), random.Random(_seed(mod))) for mod in MODULES}

    def test_rules_prefixed_and_cited(self):
        for mod in MODULES:
            specs = self.specs[mod.DB_ID]
            templates = {s.template_id for s in specs}
            for rid, r in mod.RULES.items():
                self.assertTrue(rid.startswith(PREFIX[mod.DB_ID]), rid)
                self.assertNotRegex(rid, r"^FX-")
                self.assertTrue(r["applies_to"], f"{rid} applies to nothing")
                self.assertTrue(set(r["applies_to"]) <= templates, rid)
            for s in specs:
                self.assertTrue(s.rule_ids and set(s.rule_ids) <= set(mod.RULES), s.family_id)

    def test_spec_shape(self):
        total_templates = 0
        for mod in MODULES:
            specs = self.specs[mod.DB_ID]
            per_tpl = Counter(s.template_id for s in specs)
            total_templates += len(per_tpl)
            self.assertGreaterEqual(min(per_tpl.values()), 4, per_tpl)
            self.assertEqual(len({s.family_id for s in specs}), len(specs))
            for s in specs:
                self.assertRegex(s.family_id, r"^FCS2-SYN-[A-Z]+-(CBNK|TRSY|CRSK|REGR)\d{4}$")
                self.assertTrue(s.sql and s.pandas)
                self.assertNotIn("ROUND(", s.sql.upper())
                styles = [v.style for v in s.variants]
                self.assertEqual(styles[0], "formal")
                self.assertTrue(3 <= len(styles) <= 5 and len(set(styles)) == len(styles), styles)
                for v in s.variants:
                    self.assertEqual(v.ambiguity_status, "resolved_by_context" if v.style == "ambiguous" else "unambiguous")
                    for c in s.contract["output_columns"]:
                        self.assertIn(c, v.text)
                self.assertIn(s.difficulty, ("basic", "intermediate", "advanced"))
        self.assertGreaterEqual(total_templates, 24)

    def test_paraphrase_validator_rejects_inconsistent_variants(self):
        F = C.SpecFactory("db", "banking", "TEST", random.Random(1), {"db__clean_a": object()})
        base = dict(task_type="t", category="aggregation", difficulty="basic", tables=["x"], sql="SELECT 1",
                    pandas="result = x", oracle=lambda t: C.frame(["a"], []), cols=["a", "b"],
                    fixtures=F.fx("clean_a"), rules=["R"], grain=["a"], measures=["b"])
        with self.assertRaises(ValueError):  # conversational variant omits output column b
            F.add("tpl", intents={"formal": "Return a and b for 2024-01-31.",
                                  "conversational": "Show me a for 2024-01-31."}, must=["2024-01-31"], **base)
        with self.assertRaises(ValueError):  # ambiguous variant whose date is not resolved by the context
            F.add("tpl", intents={"formal": "Return a and b for 2024-01-31.", "ambiguous": "Return a and b."},
                  must=["2024-01-31"], ctx_tokens=["2024-01-31"], context={"note": "none"}, **base)
        spec = F.add("tpl", intents={"formal": "Return a and b for 2024-01-31.", "ambiguous": "Return a and b."},
                     must=["2024-01-31"], ctx_tokens=["2024-01-31"], context={"as_of_date": "2024-01-31"}, **base)
        self.assertEqual(spec.variants[-1].ambiguity_status, "resolved_by_context")
        with self.assertRaises(KeyError):
            F.fx("edge")


class SpecValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        items, cls.specs = {}, {}
        for mod in MODULES:
            fxs = _fixtures(mod)
            for fid, fx in fxs.items():
                d = root / fid
                materialise(fx, d, enforce_fk=fx.kind != "quality")
                items[fid] = (fx, d)
            specs = mod.build_specs(fxs, random.Random(_seed(mod)))
            for s in specs:
                s.source = {"dataset": "test", "license": "MIT", "source_version": "test"}
                s.lineage = {"generator": "test", "generator_version": "test", **s.lineage}
            cls.specs[mod.DB_ID] = specs
        cls.fixtures = FixtureSet(items)
        cls.sb = PythonSandbox()
        cls.sb.start()

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        cls.tmp.cleanup()

    def _first(self, db: str, template: str):
        return next(s for s in self.specs[db] if s.template_id == f"syn.{db}.{template}")

    def test_one_family_per_template_passes_all_gates(self):
        for db, specs in self.specs.items():
            seen = set()
            for s in specs:
                if s.template_id in seen:
                    continue
                seen.add(s.template_id)
                rep = validate_family(s, self.fixtures, self.sb)
                for lang in ("sql", "python"):
                    failed = [g for g, ok in rep.gates[lang].items() if not ok]
                    self.assertFalse(failed, f"{s.family_id} {s.template_id} {lang}: {failed} "
                                             f"{ {f: r['reason'] for f, r in rep.runs[lang].items()} }")

    def _assert_rejected(self, spec, lang: str):
        rep = validate_family(spec, self.fixtures, self.sb)
        self.assertFalse(rep.gates[lang]["financial_correctness"], f"{spec.family_id} mutant accepted")

    def test_negative_controls_are_rejected(self):
        s = self._first("core_banking", "balance_rollforward_breaks")
        self.assertIn(core_banking.SIGNED, s.sql)
        self._assert_rejected(dataclasses.replace(s, sql=s.sql.replace(core_banking.SIGNED, "t.amount")), "sql")

        s = self._first("treasury_trading", "live_trade_state")
        self.assertIn("keep='last'", s.pandas)
        self._assert_rejected(dataclasses.replace(s, pandas=s.pandas.replace("keep='last'", "keep='first'")), "python")

        s = self._first("credit_risk", "npl_ratio")
        self.assertIn("> 90", s.pandas)
        self._assert_rejected(dataclasses.replace(s, pandas=s.pandas.replace("> 90", ">= 90")), "python")

        s = self._first("regulatory_reporting", "limit_breach_detection")
        mutant = s.pandas.replace("(x['value'] < x['limit_value'])", "(x['value'] <= x['limit_value'])") \
                         .replace("(x['value'] > x['limit_value'])", "(x['value'] >= x['limit_value'])")
        self.assertNotEqual(mutant, s.pandas)
        self._assert_rejected(dataclasses.replace(s, pandas=mutant), "python")
        mutant_sql = s.sql.replace("WHERE o.version = (SELECT MAX(o2.version)", "WHERE 1 = (SELECT MIN(o2.version)")
        self.assertNotEqual(mutant_sql, s.sql)
        self._assert_rejected(dataclasses.replace(s, sql=mutant_sql), "sql")


if __name__ == "__main__":
    unittest.main()
