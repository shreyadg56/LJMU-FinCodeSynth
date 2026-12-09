"""Offline tests for the 1B Python / real-world ingesters (no network, no raw downloads needed).

Covers: the CoNaLa Pandas filter rule, the DS-1000 transform on a fake problem, MBPP assert
handling, UCI Online Retail II line classification on a tiny frame, and the SEC FSDS transform on
a synthetic sub/num/tag/pre sample (both num.txt layouts, duplicates, amendments, restatements).
"""
from __future__ import annotations

import datetime as dt
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fincode_synth.common.records import model_input, validate_record
from fincode_synth.ingest import conala, ds1000, mbpp, sec_fsds, uci_retail
from fincode_synth.ingest.py_common import heuristic_difficulty, infer_category, safe_extract


class TestConalaFilter(unittest.TestCase):
    def test_pandas_positive(self):
        for code in ("df.groupby('a').sum()", "pd.concat([a, b], axis=1)", "import pandas as pd",
                     "from pandas import DataFrame", "DataFrame(rows)", "df.loc[df['x'] > 1]",
                     "df['c'].str.contains('x')", "pandas.read_csv('f.csv')", "s.value_counts()"):
            with self.subTest(code=code):
                r = conala.pandas_signals(code)
                self.assertTrue(r["parses"])
                self.assertTrue(r["keep"], r)

    def test_pandas_negative(self):
        for code in ("itertools.groupby(x, key=f)", "' '.join(words)", "np.isin(a, b)", "os.rename(a, b)",
                     "x.replace('a', 'b')", "lst.append(1)", "sorted(d.values())", "re.sub('a', 'b', s)",
                     "requests.head(url)", "np.stack([a, b])"):
            with self.subTest(code=code):
                self.assertFalse(conala.pandas_signals(code)["keep"])

    def test_python2_snippet_fails_r1(self):
        r = conala.pandas_signals("print df.head()")
        self.assertFalse(r["parses"])
        self.assertFalse(r["keep"])

    def test_signals_are_recorded(self):
        self.assertEqual(conala.pandas_signals("pd.merge(a, b).reset_index()")["signals"],
                         ["attr:merge", "attr:reset_index", "module:pd"])

    def test_record_is_valid(self):
        row = {"question_id": 123, "intent": "How to sort df", "rewritten_intent": "sort dataframe `df` by column `a`",
               "snippet": "df.sort_values('a')", "subset": "curated", "split": "train", "local_id": "cur.train.123_0"}
        rec = conala.to_record(row, conala.pandas_signals(row["snippet"]), "rev")
        self.assertEqual(validate_record(rec), [])
        self.assertEqual(rec["task_id"], "FCS2-CONALA-GENERAL-cur.train.123_0-01-PY")
        self.assertEqual(rec["task_family_id"], "FCS2-CONALA-GENERAL-cur.train.123_0")
        self.assertEqual(rec["corpus"], "general_python")
        self.assertEqual(rec["tests"], [])
        self.assertEqual(rec["schema"]["schema_id"], "conala:none")
        self.assertEqual(rec["intent"]["text"], row["rewritten_intent"])


class TestHeuristics(unittest.TestCase):
    def test_category(self):
        self.assertEqual(infer_category("a.merge(b, on='k')"), "joining")
        self.assertEqual(infer_category("df.pivot_table(index='a')"), "reshaping")
        self.assertEqual(infer_category("df.groupby('a').sum()"), "aggregation")
        self.assertEqual(infer_category("df.fillna(0)"), "cleaning")
        self.assertEqual(infer_category("df.loc[df.a > 1]"), "filtering")
        self.assertEqual(infer_category("', '.join(x)"), "calculation")  # str.join is not a DataFrame join
        self.assertEqual(infer_category("x +"), "calculation")

    def test_difficulty(self):
        self.assertEqual(heuristic_difficulty("df.head()"), "basic")
        self.assertEqual(heuristic_difficulty("df.a.b().c().d().e()"), "intermediate")
        self.assertEqual(heuristic_difficulty("("), "advanced")


DS_PROMPT = ("Problem:\nI have a DataFrame and want the sum of a per b.\n\n    a  b\n0  1  x\n1  2  y\n\n\n"
             "A:\n<code>\nimport pandas as pd\n\ndf = pd.DataFrame({'a': [1, 2], 'b': ['x', 'y']})\n</code>\n"
             "result = ... # put solution in this variable\nBEGIN SOLUTION\n<code>\n")
DS_FUNC_PROMPT = ("Problem:\nReturn df unchanged.\n\nA:\n<code>\nimport pandas as pd\n\n"
                  "example_df = pd.DataFrame({'q': [1.5, 2.0]})\ndef f(df=example_df):\n"
                  "    # return the solution in this function\n    ### BEGIN SOLUTION\n")


class TestDS1000(unittest.TestCase):
    def _row(self, prompt=DS_PROMPT, code="result = df.groupby('b')['a'].sum()\n", pid=7):
        return {"prompt": prompt, "reference_code": code,
                "code_context": "exec_context = r'''\n[insert]\n'''\ndef test_execution(solution): pass\n",
                "metadata": {"problem_id": pid, "library_problem_id": pid, "library": "Pandas", "test_case_cnt": 2,
                             "perturbation_type": "Origin", "perturbation_origin_id": pid}}

    def test_split_prompt(self):
        stmt, setup = ds1000.split_prompt(DS_PROMPT)
        self.assertTrue(stmt.startswith("I have a DataFrame"))
        self.assertNotIn("A:", stmt)
        self.assertIn("pd.DataFrame", setup)

    def test_record(self):
        rec = ds1000.to_record(self._row(), "rev123")
        self.assertEqual(validate_record(rec), [])
        self.assertEqual(rec["task_id"], "FCS2-DS1000-GENERAL-7-01-PY")
        self.assertEqual(rec["corpus"], "external_eval")
        self.assertEqual(rec["eval_slices"], ["external"])
        self.assertEqual(rec["tests"], [])
        self.assertEqual(rec["reference"]["result_variable"], "result")
        self.assertEqual(rec["template_family_id"], "ds1000:origin7")
        t = rec["schema"]["tables"][0]
        self.assertEqual(t["name"], "df")
        self.assertEqual([(c["name"], c["type"]) for c in t["columns"]], [("a", "INTEGER"), ("b", "TEXT")])
        proto = rec["lineage"]["source_protocol"]
        self.assertEqual(proto["prompt"], DS_PROMPT)
        self.assertIn("[insert]", proto["code_context"])
        self.assertTrue(rec["validation"]["gates"]["evaluation_only"])
        self.assertNotIn("reference", model_input(rec))
        self.assertNotIn("groupby", str(model_input(rec)))  # gold code never enters the prompt

    def test_function_body_reference(self):
        rec = ds1000.to_record(self._row(DS_FUNC_PROMPT, "    result = df\n    return result\n", 9), "rev")
        self.assertEqual(validate_record(rec), [])
        self.assertTrue(rec["validation"]["syntax_ok"])
        self.assertEqual(rec["lineage"]["reference_style"], "function_body")
        self.assertEqual(rec["schema"]["tables"][0]["name"], "example_df")
        self.assertEqual(rec["schema"]["tables"][0]["columns"][0]["type"], "REAL")

    def test_no_frame_falls_back(self):
        rec = ds1000.to_record(self._row("Problem:\nx\nA:\n<code>\nimport pandas as pd\ns = 1\n</code>\n"), "rev")
        self.assertEqual(rec["schema"]["schema_id"], "ds1000:none")
        self.assertEqual(rec["schema"]["tables"][0]["columns"][0]["name"], "*")


class TestMBPP(unittest.TestCase):
    def test_record(self):
        row = {"task_id": 11, "text": "Write a function to add two numbers.", "code": "def add(a, b):\r\n    return a + b",
               "test_list": ["assert add(1, 2) == 3", "assert add(0, 0) == 0", "assert add(-1, 1) == 0"],
               "test_setup_code": "", "challenge_test_list": ["assert add(10, 5) == 15"], "split": "test"}
        rec = mbpp.to_record(row, {11: {"prompt": "Add numbers.", "test_imports": []}}, "rev")
        self.assertEqual(validate_record(rec), [])
        self.assertEqual(len(rec["tests"]), 4)
        self.assertTrue(all(t["ground_truth"] == "none" and t["expected"] is None and not t["executed"] for t in rec["tests"]))
        self.assertTrue(rec["tests"][-1]["challenge"])
        self.assertNotIn("\r", rec["reference"]["code"])
        self.assertEqual(rec["lineage"]["required_signature"], "add")
        self.assertTrue(rec["lineage"]["in_sanitized"])


def _uci_rows():
    T = dt.datetime
    S1, S2 = "Year 2009-2010", "Year 2010-2011"
    return [
        # sheet, row, invoice, stock, desc, qty, date, price, customer, country
        (S1, 2, 489434, 85048, "LIGHTS", 12, T(2009, 12, 1, 7, 45), 6.95, 13085, "United Kingdom"),      # sale
        (S1, 3, 489434, 85048, "LIGHTS", 12, T(2009, 12, 1, 7, 45), 6.95, 13085, "United Kingdom"),      # exact dup
        (S1, 4, "C489449", 85048, "LIGHTS", -2, T(2009, 12, 2, 9, 0), 6.95, 13085, "United Kingdom"),    # return
        (S1, 5, 489435, "POST", "POSTAGE", 1, T(2009, 12, 3, 9, 0), 18.0, 12345, "France"),             # non-product
        (S1, 6, "C489450", "POST", "POSTAGE", -1, T(2009, 12, 4, 9, 0), 18.0, 12345, "France"),          # reversal
        (S1, 7, "A506401", "B", "Adjust bad debt", 1, T(2010, 4, 29, 13, 36), -53594.36, None, "United Kingdom"),
        (S1, 8, 489436, "21777", None, -10, T(2010, 5, 1, 10, 0), 0.0, None, "United Kingdom"),         # stock adj
        (S1, 9, 489437, "79323P", "PINK LIGHTS", 3, T(2010, 5, 2, 10, 0), 0.0, 14000, "EIRE"),          # zero price
        (S1, 10, 489438, "DCGS0058", "MISO PRETTY  GUM", 1, T(2010, 5, 3, 10, 0), 0.83, None, "United Kingdom"),
        (S1, 11, 489439, "gift_0001_20", "Dotcomgiftshop Gift Voucher £20.00", 1, T(2010, 5, 4, 10, 0), 17.02, None, "United Kingdom"),
        (S1, 12, 489440, "47503J ", "SET/3 FLORAL GARDEN TOOLS IN BAG", 1, T(2010, 12, 1, 9, 0), 16.13, None, "United Kingdom"),
        (S2, 2, 489440, "47503J ", "SET/3 FLORAL GARDEN TOOLS IN BAG", 1, T(2010, 12, 1, 9, 0), 16.13, None, "United Kingdom"),  # overlap copy
        (S2, 3, 536365, "85123A", "WHITE HANGING HEART", 6, T(2010, 12, 10, 8, 26), 2.55, 17850, "United Kingdom"),
    ]


class TestUCIClassification(unittest.TestCase):
    def setUp(self):
        self.df = uci_retail.typed_frame(_uci_rows())
        self.flags = uci_retail.classify(self.df)

    def test_typing(self):
        df = self.df
        self.assertEqual(str(df["quantity"].dtype), "Int64")
        self.assertEqual(str(df["customer_id"].dtype), "Int64")
        self.assertEqual(df.loc[0, "invoice"], "489434")
        self.assertEqual(df.loc[0, "stock_code"], "85048")
        self.assertEqual(df.loc[10, "stock_code"], "47503J ")  # kept byte for byte
        self.assertTrue(df["customer_id"].isna().iloc[5])     # never zero-filled
        self.assertEqual(list(df["line_id"]), list(range(1, 14)))

    def test_stock_codes(self):
        c = uci_retail.classify_stock_code
        self.assertEqual(c("85123A"), "product")
        self.assertEqual(c("15056BL"), "product")
        self.assertEqual(c("47503J "), "product")
        self.assertEqual(c("DCGS0058"), "product_nonstandard")
        self.assertEqual(c("POST"), "postage")
        self.assertEqual(c("m"), "manual")
        self.assertEqual(c("BANK CHARGES"), "fee")
        self.assertEqual(c("gift_0001_20"), "gift_voucher")
        self.assertEqual(c("C3"), "unknown")

    def test_line_types(self):
        self.assertEqual(list(self.flags["line_type"]), [
            "sale", "sale", "return", "non_product", "non_product_reversal", "bad_debt_adjustment",
            "stock_adjustment", "zero_price", "sale", "non_product", "sale", "sale", "sale"])
        self.assertEqual(list(self.flags["exact_dup_rank"]), [0, 1] + [0] * 11)
        self.assertEqual(list(self.flags["sheet_overlap_copy"]), [False] * 11 + [True, False])
        self.assertEqual(int(self.flags["missing_customer"].sum()), 6)
        self.assertTrue(bool(self.flags["negative_price"].iloc[5]))
        self.assertAlmostEqual(float(self.flags["line_value"].iloc[2]), -13.9)

    def test_returns_matching(self):
        r = uci_retail.returns_matching(self.df, self.flags)
        self.assertEqual(r["return_lines"], 1)
        self.assertEqual(r["has_prior_sale"], 1)
        self.assertEqual(r["prior_qty_covers"], 1)

    def test_profile_small(self):
        p = uci_retail.profile(self.df, self.flags)
        self.assertEqual(p["sheet_overlap"]["later_sheet_copy_lines"], 1)
        self.assertEqual(p["sheet_overlap"]["multiset_identical_lines"], 1)
        self.assertEqual(p["after_overlap_removal"]["rows"], 12)
        self.assertEqual(p["cancellations"]["lines"], 2)
        self.assertEqual(p["revenue"]["gross_product_sales_gbp"], round(2 * 83.4 + 0.83 + 16.13 + 15.3, 2))

    def test_safe_extract_rejects_traversal(self):
        import zipfile
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / "x.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("../evil.txt", "x")
            with self.assertRaises(ValueError):
                safe_extract(z, Path(d) / "out")


SUB_HDR = ["adsh", "cik", "name", "sic", "countryinc", "stprinc", "afs", "fye", "form", "period", "fy", "fp", "filed",
           "accepted", "prevrpt"]
SUB_ROWS = [
    ["0000000001-23-000001", "320193", "APPLE INC", "3571", "US", "CA", "1-LAF", "0930", "10-K", "20230930", "2023", "FY",
     "20231103", "2023-11-02 18:04:00.0", "0"],
    ["0000000001-23-000002", "320193", "APPLE INC", "3571", "US", "CA", "1-LAF", "0930", "10-K/A", "20230930", "2023", "FY",
     "20231201", "2023-12-01 10:00:00.0", "0"],
    ["0000000001-24-000003", "320193", "APPLE INC", "3571", "US", "CA", "1-LAF", "0930", "10-K", "20240930", "2024", "FY",
     "20241101", "2024-11-01 10:00:00.0", "0"],
    ["0000000002-24-000001", "354950", "HOME DEPOT, INC.", "5211", "US", "DE", "1-LAF", "0128", "10-K", "20240131", "2023", "FY",
     "20240314", "2024-03-14 10:00:00.0", "0"],
    ["0000000003-23-000001", "320193", "APPLE INC", "3571", "US", "CA", "1-LAF", "0930", "10-Q", "20230630", "2023", "Q3",
     "20230804", "2023-08-04 10:00:00.0", "0"],
    ["0000000009-23-000001", "99999", "NOT SELECTED CORP", "1000", "US", "NY", "1-LAF", "1231", "10-K", "20231231", "2023", "FY",
     "20240220", "2024-02-20 10:00:00.0", "0"],
]
A1, A2, A3, H1 = (r[0] for r in SUB_ROWS[:4])


def _num_rows(with_segments: bool):
    # adsh, tag, version, ddate, qtrs, uom, segments, coreg, value
    rows = [
        (A1, "Revenues", "us-gaap/2023", "20230930", "4", "USD", "", "", "383285000000"),     # current revenue
        (A1, "Revenues", "us-gaap/2023", "20230930", "4", "USD", "", "", "383285000000"),     # identical duplicate
        (A1, "Revenues", "us-gaap/2023", "20230630", "1", "USD", "", "", "81797000000"),      # quarterly: dropped
        (A1, "Revenues", "us-gaap/2023", "20230930", "4", "EUR", "", "", "1"),                # not USD: dropped
        (A1, "Revenues", "us-gaap/2023", "20230930", "4", "USD", "", "AppleOps", "2"),        # coreg: dropped
        (A1, "Revenues", A1, "20230930", "4", "USD", "", "", "3"),                            # custom version: dropped
        (A1, "Assets", "us-gaap/2023", "20230930", "0", "USD", "", "", "352583000000"),       # instant
        (A1, "Assets", "us-gaap/2023", "20230930", "4", "USD", "", "", "9"),                  # wrong qtrs for instant
        (A1, "NetIncomeLoss", "us-gaap/2023", "20230930", "4", "USD", "", "", "96995000000"),
        (A1, "NetIncomeLoss", "us-gaap/2023", "20220930", "4", "USD", "", "", "99803000000"),  # prior-year comparative
        (A1, "GrossProfit", "us-gaap/2023", "20230930", "4", "USD", "", "", "169148000000"),
        (A1, "GrossProfit", "us-gaap/2023", "20230930", "4", "USD", "", "", "169000000000"),  # conflicting duplicate
        (A1, "EarningsPerShareBasic", "us-gaap/2023", "20230930", "4", "USD/shares", "", "", "6.16"),
        (A2, "NetIncomeLoss", "us-gaap/2023", "20230930", "4", "USD", "", "", "97000000000"),  # amendment value
        (A3, "NetIncomeLoss", "us-gaap/2024", "20230930", "4", "USD", "", "", "97100000000"),  # restated comparative
        (A3, "NetIncomeLoss", "us-gaap/2024", "20240930", "4", "USD", "", "", "93736000000"),
        (A3, "Revenues", "us-gaap/2024", "20230930", "4", "USD", "", "", "383285000000"),      # unchanged comparative
        (H1, "RevenueFromContractWithCustomerExcludingAssessedTax", "us-gaap/2023", "20240131", "4", "USD", "", "", "152669000000"),
        ("0000000009-23-000001", "Revenues", "us-gaap/2023", "20231231", "4", "USD", "", "", "5"),  # not selected filer
    ]
    if with_segments:
        rows.append((A1, "Revenues", "us-gaap/2023", "20230930", "4", "USD", "ProductOrService=iPhone;", "", "200583000000"))
        hdr = ["adsh", "tag", "version", "ddate", "qtrs", "uom", "segments", "coreg", "value", "footnote"]
        return hdr, [list(r) + [""] for r in rows]
    hdr = ["adsh", "tag", "version", "coreg", "ddate", "qtrs", "uom", "value", "footnote"]
    return hdr, [[a, t, v, c, d, q, u, val, ""] for a, t, v, d, q, u, _s, c, val in rows]


def _write_quarter(root: Path, with_segments: bool) -> Path:
    q = root / "2023q4"
    q.mkdir(parents=True)
    (q / "sub.txt").write_text("\n".join("\t".join(r) for r in [SUB_HDR] + SUB_ROWS) + "\n", encoding="utf-8")
    hdr, rows = _num_rows(with_segments)
    (q / "num.txt").write_text("\n".join("\t".join(r) for r in [hdr] + rows) + "\n", encoding="utf-8")
    (q / "tag.txt").write_text("tag\tversion\tcustom\tabstract\tdatatype\tiord\tcrdr\ttlabel\tdoc\n"
                               "Revenues\tus-gaap/2023\t0\t0\tmonetary\tD\tC\tRevenues\tRevenue doc\n"
                               "Assets\tus-gaap/2023\t0\t0\tmonetary\tI\tD\tAssets\tAssets doc\n"
                               f"Revenues\t{A1}\t1\t0\tmonetary\tD\tC\tCustom\tCustom\n", encoding="utf-8")
    (q / "pre.txt").write_text("adsh\treport\tline\tstmt\tinpth\trfile\ttag\tversion\tplabel\tnegating\n"
                               f"{A1}\t2\t1\tIS\t0\tH\tRevenues\tus-gaap/2023\tTotal net sales\t0\n"
                               f"{A1}\t4\t9\tBS\t0\tH\tAssets\tus-gaap/2023\tTotal assets\t0\n", encoding="utf-8")
    return q


class TestSECTransform(unittest.TestCase):
    def _run(self, with_segments: bool):
        with tempfile.TemporaryDirectory() as d:
            q = _write_quarter(Path(d), with_segments)
            res = sec_fsds.transform_quarter(q, ciks=[320193, 354950], fy_from=2021, fy_to=2024, chunksize=5)
            c = sec_fsds.combine([res])
            return res, c, sec_fsds.annual_metrics(c["submissions"], c["facts"])

    def test_submissions(self):
        res, c, _ = self._run(True)
        subs = c["submissions"]
        self.assertEqual(sorted(subs["adsh"]), sorted([A1, A2, A3, H1]))  # 10-Q and other filer dropped
        self.assertEqual(int(subs["is_amendment"].sum()), 1)
        conv = dict(zip(subs["adsh"], subs["fy_convention"]))
        self.assertEqual(conv[A1], "period_year")
        self.assertEqual(conv[H1], "prior_year")  # Home Depot: FYE Jan 2024 labelled fy 2023

    def test_fact_rules_both_layouts(self):
        for seg in (True, False):
            with self.subTest(segments_column=seg):
                res, c, _ = self._run(seg)
                st = res["stats"]["facts"]
                self.assertEqual(st["read"], 20 if seg else 19)
                facts = c["facts"]
                self.assertTrue((facts["uom"] == "USD").all())
                self.assertTrue(facts["coreg"].isna().all())
                self.assertFalse((facts["tag"] == "EarningsPerShareBasic").any())
                rev = facts[(facts["adsh"] == A1) & (facts["tag"] == "Revenues")]
                self.assertEqual(len(rev), 1)                       # dup collapsed, others filtered
                self.assertEqual(int(rev["dup_count"].iloc[0]), 2)
                self.assertEqual(float(rev["value"].iloc[0]), 383285000000.0)
                gp = facts[(facts["adsh"] == A1) & (facts["tag"] == "GrossProfit")]
                self.assertTrue(gp["conflict"].all())
                assets = facts[(facts["adsh"] == A1) & (facts["tag"] == "Assets")]
                self.assertEqual(list(assets["qtrs"]), [0])
                ni = facts[(facts["adsh"] == A1) & (facts["tag"] == "NetIncomeLoss")]
                self.assertEqual(sorted(ni["is_current"]), [False, True])

    def test_annual_metrics(self):
        _, _, m = self._run(True)
        get = lambda cik, fy, metric: m[(m["cik"] == cik) & (m["fy"] == fy) & (m["metric"] == metric)]  # noqa: E731
        ni = get(320193, 2023, "net_income").iloc[0]
        self.assertEqual(ni["value"], 96995000000.0)
        self.assertEqual(ni["value_amended"], 97000000000.0)
        self.assertEqual(ni["value_next_comparative"], 97100000000.0)
        self.assertTrue(ni["restated"])
        rev = get(320193, 2023, "revenue").iloc[0]
        self.assertEqual(rev["tag_used"], "Revenues")
        self.assertFalse(rev["restated"])
        self.assertTrue(get(320193, 2023, "gross_profit").empty)           # conflicting fact never used
        self.assertTrue(get(320193, 2023, "total_liabilities").empty)      # never derived
        hd = get(354950, 2023, "revenue").iloc[0]
        self.assertEqual(hd["tag_used"], "RevenueFromContractWithCustomerExcludingAssessedTax")
        self.assertEqual(len(m[m["fy"] == 2023]), 4)

    def test_tags_and_presentation(self):
        res, c, _ = self._run(True)
        self.assertEqual(sorted(c["tags"]["tag"]), ["Assets", "Revenues"])  # custom version excluded
        self.assertEqual(sorted(c["presentation"]["stmt"]), ["BS", "IS"])

    def test_quarters_needed(self):
        f = lambda m: [{"fye_month": m}]  # noqa: E731
        self.assertEqual(sec_fsds.quarters_needed(f(12), 2021, 2022), ["2022q1", "2023q1"])
        self.assertEqual(sec_fsds.quarters_needed(f(6), 2021, 2021), ["2021q3"])
        self.assertEqual(sec_fsds.quarters_needed(f(9), 2021, 2021), ["2021q4"])
        self.assertEqual(sec_fsds.quarters_needed(f(1), 2021, 2021), ["2021q1", "2022q1"])
        self.assertEqual(sec_fsds.quarters_needed(f(12), 2021, 2021, amendment_window=1), ["2022q1", "2022q2"])
        self.assertEqual(len(sec_fsds.quarters_needed()), 13)

    def test_user_agent_never_invented(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SEC_USER_AGENT", None)
            self.assertIsNone(sec_fsds.user_agent())
            os.environ["SEC_USER_AGENT"] = "no contact here"
            self.assertIsNone(sec_fsds.user_agent())
            os.environ["SEC_USER_AGENT"] = "FinCodeSynth research jane.doe@example.ac.uk"
            self.assertEqual(sec_fsds.user_agent(), "FinCodeSynth research jane.doe@example.ac.uk")

    def test_filer_list(self):
        ciks = [f["cik"] for f in sec_fsds.FILERS]
        self.assertEqual(len(ciks), len(set(ciks)))
        self.assertTrue(20 <= len(ciks) <= 30)
        self.assertTrue(set(sec_fsds.TAGS) >= {t for ts in sec_fsds.METRIC_TAGS.values() for t in ts})


if __name__ == "__main__":
    unittest.main()
