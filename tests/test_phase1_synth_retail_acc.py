"""Tests for the retail and accounting synthetic v2 databases.

* hand-derived unit tests of the shared rule helpers (fiscal calendar, retail line rule, FX lookups,
  AR ageing, text validation and code cleaning);
* fixture invariants: primary keys, FK integrity on non-quality fixtures, chronology, balanced
  journals, one-sided journal lines, consistent AR statuses, determinism of ``build_fixtures``;
* hand-derived expectations on the edge fixtures (ageing boundaries, DSO with no sales, settlement
  dates, cent-precision journal balance);
* spec validation: one family of every template passes all gates in SQL and Pandas, and a wrong
  Pandas reference is rejected on the edge fixture (negative control).
"""
from __future__ import annotations

import dataclasses
import json
import random
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

from fincode_synth.execution.py_runner import PythonSandbox
from fincode_synth.synthetic_v2.domains import _retail_acc_common as C
from fincode_synth.synthetic_v2.domains import ecommerce_orders, gl_accounting, receivables, retail_pos
from fincode_synth.synthetic_v2.generate import _stable_offset
from fincode_synth.tasks.build import FixtureSet, validate_family
from fincode_synth.tasks.fixtures import materialise

MODULES = (retail_pos, ecommerce_orders, gl_accounting, receivables)
SEED = 20260101


def _seed(mod) -> int:
    return SEED + _stable_offset(mod.DB_ID)


# ============================================================================ helper rules
class HelperRuleTests(unittest.TestCase):
    def test_fiscal_year_labels_by_end_year(self):
        self.assertEqual(C.fiscal_year("2024-01-31", 2), 2024)   # retail FY2024 = 2023-02-01..2024-01-31
        self.assertEqual(C.fiscal_year("2024-02-01", 2), 2025)
        self.assertEqual(C.fiscal_year("2024-03-31", 4), 2024)   # GL FY2024 ends 31 March 2024
        self.assertEqual(C.fiscal_year("2024-04-01", 4), 2025)
        self.assertEqual(C.fiscal_year("2024-12-31", 1), 2024)   # calendar year

    def test_fiscal_period_and_quarter(self):
        self.assertEqual(C.fiscal_period("2024-02-01", 2), 1)
        self.assertEqual(C.fiscal_period("2024-01-31", 2), 12)
        self.assertEqual(C.fiscal_period("2024-04-15", 4), 1)
        self.assertEqual(C.fiscal_quarter("2024-06-30", 4), 1)
        self.assertEqual(C.fiscal_quarter("2024-07-01", 4), 2)
        self.assertEqual(C.fiscal_quarter("2025-03-31", 4), 4)
        self.assertEqual(C.fiscal_quarter("2024-01-31", 2), 4)

    def test_fiscal_bounds(self):
        self.assertEqual(C.fiscal_year_bounds(2024, 2), ("2023-02-01", "2024-01-31"))
        self.assertEqual(C.fiscal_year_bounds(2025, 4), ("2024-04-01", "2025-03-31"))
        self.assertEqual(C.fiscal_period_bounds(2024, 11, 4), ("2024-02-01", "2024-02-29"))  # leap February
        self.assertEqual(C.fiscal_period_bounds(2025, 1, 4), ("2024-04-01", "2024-04-30"))
        self.assertEqual(C.fiscal_quarter_bounds(2025, 4, 4), ("2025-01-01", "2025-03-31"))
        self.assertEqual(C.fiscal_quarter_bounds(2024, 1, 2), ("2023-02-01", "2023-04-30"))
        self.assertEqual(C.fiscal_quarter_bounds(2024, 2, 1), ("2024-04-01", "2024-06-30"))

    def test_dates(self):
        self.assertEqual(C.days_between("2024-02-28", "2024-03-01"), 2)
        self.assertEqual(C.add_days("2024-02-28", 1), "2024-02-29")
        self.assertTrue(C.is_month_end("2024-02-29"))
        self.assertTrue(C.is_month_end("2023-02-28"))
        self.assertFalse(C.is_month_end("2024-02-28"))

    def test_retail_line_rule(self):
        sale = {"line_type": "sale", "quantity": 2, "unit_price": 10.0, "discount_amount": 1.5, "tax_amount": 3.7}
        ret = {"line_type": "return", "quantity": 1, "unit_price": 10.0, "discount_amount": 0.75, "tax_amount": 1.85}
        self.assertEqual(C.ret_line_components(sale), (20.0, 1.5, 0.0))
        self.assertEqual(C.ret_line_components(ret), (0.0, 0.0, 9.25))
        self.assertAlmostEqual(C.ret_line_net(sale) + C.ret_line_net(ret), 9.25)  # tax never included

    def test_fx_book(self):
        rows = [{"c": "EUR", "d": "2024-06-03", "r": 0.85}, {"c": "EUR", "d": "2024-06-05", "r": 0.86}]
        fx = C.FxBook(rows, "c", "d", "r", "GBP")
        self.assertEqual(fx.exact("GBP", "1999-01-01"), 1.0)      # reporting currency needs no row
        self.assertEqual(fx.exact("EUR", "2024-06-03"), 0.85)
        self.assertIsNone(fx.exact("EUR", "2024-06-04"))          # missing -> None, never 0
        self.assertEqual(fx.asof("EUR", "2024-06-04"), 0.85)      # fallback only via asof
        self.assertEqual(fx.asof("EUR", "2024-06-30"), 0.86)
        self.assertIsNone(fx.asof("EUR", "2024-06-02"))           # no earlier rate
        self.assertIsNone(fx.exact("USD", "2024-06-03"))
        monthly = C.FxBook([{"c": "SEK", "m": "2024-02", "r": 0.087}], "c", "m", "r", "EUR")
        self.assertEqual(monthly.monthly("SEK", "2024-02"), 0.087)
        self.assertIsNone(monthly.monthly("SEK", "2024-03"))

    def test_ageing_bucket_boundaries(self):
        expected = {-5: "current", 0: "current", 1: "1-30", 30: "1-30", 31: "31-60", 60: "31-60", 61: "61-90",
                    90: "61-90", 91: "91+", 400: "91+"}
        for dpd, bucket in expected.items():
            self.assertEqual(C.ageing_bucket(dpd), bucket, dpd)

    def test_text_validation_and_cleaning(self):
        self.assertTrue(C.valid_iso_date_text(" 2024-02-29 "))
        self.assertFalse(C.valid_iso_date_text("2023-02-29"))
        self.assertFalse(C.valid_iso_date_text("2024-13-01"))
        self.assertFalse(C.valid_iso_date_text("31/01/2024"))
        self.assertFalse(C.valid_iso_date_text(None))
        for ok in ("12", "12.3", " 12.30 ", "0.50"):
            self.assertTrue(C.valid_amount_text(ok), ok)
        for bad in ("12.345", "1,000.00", "-5", ".5", "5.", "", "GBP10", None):
            self.assertFalse(C.valid_amount_text(bad), bad)
        self.assertEqual(C.clean_code(" eur "), "EUR")
        self.assertEqual(C.clean_code("St03"), "ST03")
        self.assertIsNone(C.clean_code(None))


# ======================================================================= fixture invariants
def _key_violations(fx):
    """(pk duplicates, fk orphans) over a fixture."""
    dups, orphans = [], []
    values = {(t.name, c.name): {r[c.name] for r in t.rows} for t in fx.tables.values() for c in t.columns}
    for t in fx.tables.values():
        pk = tuple(t.primary_key or ()) or tuple(c.name for c in t.columns if c.primary_key)
        if pk:
            keys = [tuple(r[k] for k in pk) for r in t.rows]
            if len(keys) != len(set(keys)):
                dups.append(t.name)
        for c in t.columns:
            if c.foreign_key:
                rt, rc = c.foreign_key.split(".")
                bad = {r[c.name] for r in t.rows if r[c.name] is not None} - values[(rt, rc)]
                if bad:
                    orphans.append((t.name, c.name, sorted(bad)[:3]))
    return dups, orphans


class FixtureInvariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = {m.DB_ID: {f.fixture_id.split("__")[1]: f for f in m.build_fixtures(_seed(m))} for m in MODULES}

    def test_fixture_sets(self):
        for db, fxs in self.fx.items():
            self.assertTrue({"clean_a", "clean_b", "edge"} <= set(fxs), db)
            self.assertEqual(fxs["edge"].kind, "edge")
            self.assertEqual(fxs["clean_a"].kind, "clean")
            if "quality" in fxs:
                self.assertEqual(fxs["quality"].kind, "quality")
            # clean_b differs in size from clean_a
            self.assertNotEqual(sum(len(t.rows) for t in fxs["clean_a"].tables.values()),
                                sum(len(t.rows) for t in fxs["clean_b"].tables.values()))

    def test_keys_and_fk_integrity(self):
        for db, fxs in self.fx.items():
            for name, fx in fxs.items():
                dups, orphans = _key_violations(fx)
                self.assertEqual(dups, [], f"{db}/{name} duplicate primary keys")
                if fx.kind != "quality":
                    self.assertEqual(orphans, [], f"{db}/{name} FK orphans")
        # quality fixtures carry controlled orphans
        self.assertTrue(_key_violations(self.fx["receivables"]["quality"])[1])

    def test_build_fixtures_deterministic(self):
        for m in MODULES:
            a = [json.dumps(f.rows(), sort_keys=True, default=str) for f in m.build_fixtures(_seed(m))]
            b = [json.dumps(f.rows(), sort_keys=True, default=str) for f in m.build_fixtures(_seed(m))]
            self.assertEqual(a, b, m.DB_ID)

    def test_retail_chronology(self):
        for name in ("clean_a", "clean_b"):
            t = self.fx["retail_pos"][name].rows()
            stores = {s["store_id"]: s for s in t["stores"]}
            cust = {c["customer_id"]: c for c in t["customers"]}
            hdr = {h["txn_id"]: h for h in t["sales_headers"]}
            for h in t["sales_headers"]:
                self.assertGreaterEqual(h["txn_date"], stores[h["store_id"]]["open_date"])
                if h["customer_id"]:
                    self.assertGreaterEqual(h["txn_date"], cust[h["customer_id"]]["signup_date"])
            for ln in t["sales_lines"]:
                if ln["line_type"] == "return" and ln["original_txn_id"]:
                    self.assertGreaterEqual(hdr[ln["txn_id"]]["txn_date"], hdr[ln["original_txn_id"]]["txn_date"])

    def test_ecommerce_chronology(self):
        for name in ("clean_a", "clean_b"):
            t = self.fx["ecommerce_orders"][name].rows()
            od = {o["OrderID"]: o["OrderDate"] for o in t["SalesOrder"]}
            for s in t["Shipment"]:
                self.assertGreaterEqual(s["ShipDate"], od[s["OrderID"]])
                if s["DeliveredDate"]:
                    self.assertGreaterEqual(s["DeliveredDate"], s["ShipDate"])
                    self.assertLessEqual(s["DeliveredDate"], ecommerce_orders.EXTRACT)
            for p in t["Payment"]:
                self.assertGreaterEqual(p["PaymentDate"], od[p["OrderID"]])
            for r in t["Refund"]:
                self.assertGreaterEqual(r["RefundDate"], od[r["OrderID"]])
                self.assertLessEqual(r["RefundDate"], ecommerce_orders.EXTRACT)

    def _journal_totals(self, t):
        tot = defaultdict(lambda: [0, 0])
        for ln in t["journal_lines"]:
            tot[ln["journal_id"]][0] += C.cents(ln["debit_amount"])
            tot[ln["journal_id"]][1] += C.cents(ln["credit_amount"])
        return tot

    def test_gl_journals_balance_on_clean(self):
        for name in ("clean_a", "clean_b"):
            t = self.fx["gl_accounting"][name].rows()
            for jid, (dr, cr) in self._journal_totals(t).items():
                self.assertEqual(dr, cr, f"{name} {jid} unbalanced")
            postable = {a["account_code"] for a in t["chart_of_accounts"] if a["is_postable"]}
            for ln in t["journal_lines"]:
                dr, cr = ln["debit_amount"], ln["credit_amount"]
                self.assertTrue((dr > 0 and cr == 0) or (cr > 0 and dr == 0), ln)
                self.assertIn(ln["account_code"], postable)
            per = {p["period_id"]: p for p in t["fiscal_periods"]}
            hdr = {h["journal_id"]: h for h in t["journal_headers"]}
            for h in t["journal_headers"]:
                p = per[h["period_id"]]
                self.assertTrue(p["start_date"] <= h["posting_date"] <= p["end_date"], h["journal_id"])
                self.assertGreaterEqual(h["entry_date"], h["posting_date"])
                if h["reversal_of"]:
                    self.assertGreater(h["posting_date"], hdr[h["reversal_of"]]["posting_date"])

    def test_gl_edge_cent_precision(self):
        t = self.fx["gl_accounting"]["edge"].rows()
        hdr = {h["journal_id"]: h for h in t["journal_headers"]}
        unbalanced = {hdr[j]["reference"]: dr - cr for j, (dr, cr) in self._journal_totals(t).items() if dr != cr}
        self.assertEqual(unbalanced, {"EDGE-UNBAL": 1})  # exactly one journal, off by one cent
        # the 0.1 + 0.2 vs 0.3 journal is balanced at cent precision although float sums differ
        jid = next(j for j, h in hdr.items() if h["reference"] == "EDGE-ROUND1")
        lines = [ln for ln in t["journal_lines"] if ln["journal_id"] == jid]
        self.assertNotEqual(sum(ln["debit_amount"] for ln in lines), sum(ln["credit_amount"] for ln in lines))
        spec = next(s for s in _specs(gl_accounting, self.fx) if s.task_type == "unbalanced_journals"
                    and s.lineage["params"] == {"scope": "posted", "fiscal_year": None})
        rows = spec.oracle(self.fx["gl_accounting"]["edge"].rows())["rows"]
        self.assertEqual([hdr[r[0]]["reference"] for r in rows], ["EDGE-UNBAL"])
        self.assertAlmostEqual(rows[0][-1], 0.01)

    def test_ar_consistency_on_clean(self):
        for name in ("clean_a", "clean_b"):
            t = self.fx["receivables"][name].rows()
            inv = {i["invoice_id"]: i for i in t["invoices"]}
            rc = {r["receipt_id"]: r for r in t["receipts"]}
            applied, per_receipt = defaultdict(int), defaultdict(int)
            for a in t["allocations"]:
                r, i = rc[a["receipt_id"]], inv[a["invoice_id"]]
                self.assertGreaterEqual(a["allocation_date"], r["receipt_date"])
                self.assertEqual(r["customer_id"], i["customer_id"])
                self.assertEqual(r["currency_code"], i["currency_code"])
                if i["written_off_on"]:
                    self.assertLessEqual(a["allocation_date"], i["written_off_on"])
                applied[a["invoice_id"]] += C.cents(a["allocated_amount"])
                per_receipt[a["receipt_id"]] += C.cents(a["allocated_amount"])
            for c in t["credit_notes"]:
                applied[c["invoice_id"]] += C.cents(c["amount"])
            for i in t["invoices"]:
                self.assertEqual(C.cents(i["invoice_amount"]), C.cents(i["net_amount"]) + C.cents(i["tax_amount"]))
                self.assertLessEqual(applied[i["invoice_id"]], C.cents(i["invoice_amount"]))
                self.assertEqual(i["status"], receivables._derived_status(i, applied[i["invoice_id"]]))
                self.assertGreaterEqual(i["due_date"], i["issue_date"])
            for rid, a in per_receipt.items():
                self.assertLessEqual(a, C.cents(rc[rid]["amount"]))

    def test_ar_edge_hand_derived(self):
        t = self.fx["receivables"]["edge"].rows()
        got = {i["invoice_id"]: (os_, C.ageing_bucket(dpd)) for i, os_, dpd in receivables._open_items(t, "2024-03-31")
               if i["customer_id"] in ("CUE001", "CUE002")}
        self.assertEqual(got, {
            "INV-E-0001": (1200.0, "31-60"),   # due 2024-02-29, cash received 03-28 but applied 04-02
            "INV-E-0002": (800.0, "1-30"),     # 30 days; credit note dated after the as-at date
            "INV-E-0003": (500.0, "current"),  # due on the as-at date
            "INV-E-0004": (450.0, "1-30"),     # 1 day
            "INV-E-0005": (300.0, "31-60"),    # 60 days
            "INV-E-0006": (360.0, "61-90"),    # 61 days
            "INV-E-0007": (276.0, "61-90"),    # 90 days
            "INV-E-0008": (228.0, "91+"),      # 91 days
            "INV-E-0011": (1000.0, "91+"),     # written off only on 2024-04-20
        })
        self.assertNotIn("INV-E-0012", got)    # paid on its due date
        self.assertNotIn("INV-E-0010", got)    # written off before the as-at date
        self.assertNotIn("INV-E-0009", got)    # issued after the as-at date
        settle = receivables._settlements(t)
        self.assertEqual(settle["INV-E-0020"], "2024-08-07")  # credit note + cash
        self.assertEqual(settle["INV-E-0021"], "2024-07-20")  # full credit note
        self.assertEqual(settle["INV-E-0022"], "2024-11-04")  # second instalment applied
        self.assertEqual(settle["INV-E-0012"], "2024-03-02")  # exactly on the due date
        self.assertNotIn("INV-E-0011", settle)               # written off -> never settled
        specs = [s for s in _specs(receivables, self.fx) if s.task_type == "days_sales_outstanding"]
        q1 = next(s for s in specs if s.lineage["params"]["start"] == "2024-01-01" and s.lineage["params"]["end"] == "2024-03-31")
        q2 = next(s for s in specs if s.lineage["params"]["start"] == "2024-04-01")
        usd = {r[0]: r for r in q1.oracle(t)["rows"]}["USD"]
        self.assertEqual(usd[1:], [400.0, 3200.0, 400.0 / 3200.0 * 91])
        usd2 = {r[0]: r for r in q2.oracle(t)["rows"]}["USD"]
        self.assertEqual(usd2[1:], [400.0, 0.0, None])        # AR but no USD sales -> DSO NULL

    def test_ar_edge_remittance_outcomes(self):
        t = self.fx["receivables"]["edge"].rows()
        cust, owner = receivables._remit_ctx(t)
        issues = {receivables._remit_issue(r, cust, owner) for r in t["remittance_import"]}
        self.assertEqual(issues, {"ok", "missing_field", "unknown_customer", "invalid_date", "invalid_amount",
                                  "invalid_currency", "currency_mismatch", "unknown_invoice"})


def _specs(mod, fx_by_db):
    fxs = {f"{mod.DB_ID}__{k}": v for k, v in fx_by_db[mod.DB_ID].items()}
    return mod.build_specs(fxs, random.Random(_seed(mod)))


# ======================================================================== spec validation
class SpecValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.items, cls.specs = {}, {}
        for m in MODULES:
            fxs = m.build_fixtures(_seed(m))
            for fx in fxs:
                d = root / fx.fixture_id
                materialise(fx, d, enforce_fk=fx.kind != "quality")
                cls.items[fx.fixture_id] = (fx, d)
            specs = m.build_specs({f.fixture_id: f for f in fxs}, random.Random(_seed(m)))
            for s in specs:
                s.lineage = {"generator": "fincode_synth.synthetic_v2", "generator_version": "test", **s.lineage}
                s.source = {"dataset": "FinCodeSynth synthetic v2", "license": "MIT", "data_origin": "synthetic", **s.source}
            cls.specs[m.DB_ID] = specs
        cls.fs = FixtureSet(cls.items)
        cls.sandbox = PythonSandbox()
        cls.sandbox.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.sandbox.__exit__(None, None, None)
        cls.tmp.cleanup()

    def test_spec_shape(self):
        prefixes = {"retail_pos": ("RET-", "FX-"), "ecommerce_orders": ("ECO-", "FX-"), "gl_accounting": ("ACC-",),
                    "receivables": ("AR-",)}
        templates = set()
        for m in MODULES:
            specs = self.specs[m.DB_ID]
            ids = [s.family_id for s in specs]
            self.assertEqual(len(ids), len(set(ids)))
            for s in specs:
                templates.add(s.template_id)
                self.assertRegex(s.family_id, rf"^FCS2-SYN-{m.DOMAIN.upper()}-{m.DBCODE}\d{{4}}$")
                self.assertTrue(s.template_id.startswith(f"syn.{m.DB_ID}."))
                self.assertGreaterEqual(len(s.fixtures), 2)
                self.assertTrue(3 <= len(s.variants) <= 5, s.family_id)
                self.assertEqual(s.variants[0].style, "formal")
                self.assertTrue(s.rule_ids and all(r in m.RULES for r in s.rule_ids))
                self.assertTrue(all(r.startswith(prefixes[m.DB_ID]) for r in s.rule_ids))
                self.assertTrue(s.business_context and s.contract and s.sql and s.pandas)
                self.assertNotIn("ROUND(", s.sql.upper())
                for v in s.variants:
                    if v.style == "ambiguous":
                        self.assertEqual(v.ambiguity_status, "resolved_by_context")
                        # the resolving fact (relative date or the house revenue / FX basis) is in context
                        self.assertTrue({"as_of_date", "revenue_basis", "fx_policy"} & set(s.business_context),
                                        s.family_id)
        self.assertGreaterEqual(len(templates), 24)

    def test_one_family_per_template_passes_all_gates(self):
        for db, specs in self.specs.items():
            seen = set()
            for s in specs:
                if s.template_id in seen:
                    continue
                seen.add(s.template_id)
                rep = validate_family(s, self.fs, self.sandbox)
                for lang in ("sql", "python"):
                    failed = [g for g, ok in rep.gates[lang].items() if not ok]
                    self.assertEqual(failed, [], f"{s.family_id} {s.template_id} {lang}")

    def test_wrong_reference_rejected_on_edge(self):
        # AR ageing that ignores the as-at date for allocations (uses all cash ever applied)
        s = next(x for x in self.specs["receivables"] if x.task_type == "ar_ageing"
                 and x.lineage["params"]["as_of"] == "2024-03-31")
        wrong = s.pandas.replace("allocations[allocations['allocation_date'] <= D]", "allocations")
        self.assertNotEqual(wrong, s.pandas)
        rep = validate_family(dataclasses.replace(s, pandas=wrong), self.fs, self.sandbox)
        self.assertFalse(rep.runs["python"]["receivables__edge"]["match"])
        # journal validation with exact float comparison flags the 0.1 + 0.2 vs 0.3 journal
        g = next(x for x in self.specs["gl_accounting"] if x.task_type == "unbalanced_journals"
                 and x.lineage["params"] == {"scope": "posted", "fiscal_year": None})
        wrong = g.pandas.replace("result = g[g['difference'].abs() >= 0.005]", "result = g[g['difference'] != 0]")
        self.assertNotEqual(wrong, g.pandas)
        rep = validate_family(dataclasses.replace(g, pandas=wrong), self.fs, self.sandbox)
        self.assertFalse(rep.runs["python"]["gl_accounting__edge"]["match"])


if __name__ == "__main__":
    unittest.main()
