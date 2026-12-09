"""Unit tests for the Phase 1F EDA instruments: operation counter, token proxy, lexicon matcher."""
from __future__ import annotations

import math
import unittest

from fincode_synth.eda.complexity import (SIMPLE_MAX, complexity_class, operation_count, operations, py_operations,
                                          sql_operations)
from fincode_synth.eda.lexicon import AREAS, LEXICON, TERM_AREA, match_terms, term_occurrences
from fincode_synth.eda.textstats import bin_label, count_tokens, describe, jensen_shannon, tokens


class SqlComplexityTest(unittest.TestCase):
    def test_single_filter_is_simple(self):
        ops = sql_operations("SELECT name FROM accounts WHERE balance > 100")
        self.assertEqual(dict(ops), {"where": 1})
        self.assertEqual(complexity_class(sum(ops.values())), "simple")

    def test_join_group_having_order_limit_aggregates(self):
        sql = ("SELECT a.type, SUM(t.amount) FROM t JOIN a ON t.id = a.id WHERE t.amount > 0 "
               "GROUP BY a.type HAVING COUNT(*) > 2 ORDER BY 2 DESC LIMIT 5")
        self.assertEqual(dict(sql_operations(sql)), {"join": 1, "where": 1, "group_by": 1, "having": 1,
                                                     "order_by": 1, "limit": 1, "aggregate": 2})
        self.assertEqual(operation_count(sql, "sql"), 8)
        self.assertEqual(complexity_class(operation_count(sql, "sql")), "multi")

    def test_compound_join_keyword_counted_once(self):
        self.assertEqual(dict(sql_operations("SELECT * FROM a LEFT OUTER JOIN b ON a.id = b.id")), {"join": 1})

    def test_order_by_inside_window_is_not_counted(self):
        sql = "SELECT id, SUM(amount) OVER (PARTITION BY acct ORDER BY dt) AS run FROM t ORDER BY id"
        self.assertEqual(dict(sql_operations(sql)), {"aggregate": 1, "window": 1, "order_by": 1})

    def test_cte_versus_subquery(self):
        sql = ("WITH x AS (SELECT acct, SUM(amount) AS s FROM t GROUP BY acct) "
               "SELECT * FROM x WHERE s > (SELECT AVG(s) FROM x)")
        ops = sql_operations(sql)
        self.assertEqual(ops["cte"], 1)
        self.assertEqual(ops["subquery"], 1)
        self.assertEqual(ops["aggregate"], 2)

    def test_set_operation_and_case(self):
        self.assertEqual(dict(sql_operations("SELECT id FROM a UNION ALL SELECT id FROM b")), {"set_op": 1})
        self.assertEqual(dict(sql_operations("SELECT CASE WHEN amount < 0 THEN 'd' ELSE 'c' END FROM t")),
                         {"case": 1})

    def test_threshold(self):
        self.assertEqual(SIMPLE_MAX, 2)
        self.assertEqual([complexity_class(n) for n in (0, 2, 3)], ["simple", "simple", "multi"])


class PandasComplexityTest(unittest.TestCase):
    def test_method_chain_with_mask(self):
        code = "df[df['amount'] > 0].groupby('acct')['amount'].sum().reset_index()"
        self.assertEqual(dict(py_operations(code)), {"mask": 1, "method:groupby": 1, "method:sum": 1,
                                                     "method:reset_index": 1})
        self.assertEqual(complexity_class(operation_count(code, "python")), "multi")

    def test_pd_function_and_accessors(self):
        self.assertEqual(dict(py_operations("out = pd.merge(a, b, on='id', how='left')")), {"pd:merge": 1})
        code = "df['m'] = df['date'].dt.to_period('M'); df['n'] = df['name'].str.upper()"
        self.assertEqual(dict(py_operations(code)), {"accessor:dt.to_period": 1, "accessor:str.upper": 1})

    def test_numpy_where_and_loc_mask(self):
        self.assertEqual(dict(py_operations("df['s'] = np.where(df['x'] < 0, -1, 1)")), {"np:where": 1})
        self.assertEqual(dict(py_operations("df.loc[(df.a > 1) & (df.b < 2), 'c']")), {"mask": 1})

    def test_stdlib_calls_and_plain_python_not_counted(self):
        self.assertEqual(operation_count("import re\nre.sub('a', 'b', s)", "python"), 0)
        self.assertEqual(operation_count("def f(x):\n    return [i * 2 for i in x]", "python"), 0)

    def test_unparsable_code_counts_zero(self):
        self.assertEqual(operation_count("def f(:", "python"), 0)

    def test_dispatch_by_language(self):
        self.assertEqual(operations("SELECT 1 FROM t WHERE x = 1", "sql")["where"], 1)
        self.assertEqual(operations("df.groupby('a').sum()", "python")["method:groupby"], 1)


class TokenTest(unittest.TestCase):
    def test_count_tokens(self):
        self.assertEqual(count_tokens(""), 0)
        self.assertEqual(count_tokens(None), 0)
        self.assertEqual(tokens("SUM(amount) >= 100"), ["SUM", "(", "amount", ")", ">", "=", "100"])
        self.assertEqual(count_tokens("total debits, please"), 4)

    def test_bins_and_describe(self):
        self.assertEqual([bin_label(v, (0, 10, 20)) for v in (0, 15, 25)], ["0-9", "10-19", "20+"])
        self.assertEqual(bin_label(0, (0, 1, 2)), "0")
        d = describe([1, 2, 3, 4])
        self.assertEqual((d["n"], d["median"], d["p25"], d["max"]), (4, 2.5, 1.75, 4.0))

    def test_jensen_shannon(self):
        self.assertEqual(jensen_shannon({"a": 1}, {"a": 5}), 0.0)
        self.assertEqual(jensen_shannon({"a": 1}, {"b": 1}), 1.0)
        self.assertTrue(math.isnan(jensen_shannon({}, {"a": 1})))
        js = jensen_shannon({"a": 3, "b": 1}, {"a": 1, "b": 3})
        self.assertAlmostEqual(js, jensen_shannon({"a": 1, "b": 3}, {"a": 3, "b": 1}))
        self.assertTrue(0 < js < 1)


class LexiconTest(unittest.TestCase):
    def test_lexicon_shape(self):
        self.assertEqual(len(AREAS), 10)
        self.assertTrue(80 <= len(LEXICON) <= 120)
        self.assertEqual(len(TERM_AREA), len(LEXICON))
        self.assertTrue(all(t.area in AREAS for t in LEXICON))

    def test_basic_matches(self):
        self.assertEqual(match_terms("total debits and total credits"), {"debit_credit"})
        self.assertEqual(match_terms("vwap by instrument"), {"instrument", "vwap"})
        self.assertEqual(match_terms("Write-off bad debts"), {"write_off"})
        self.assertIn("dso", match_terms("days sales outstanding (DSO)"))
        self.assertEqual(term_occurrences("invoice invoices invoiced")["invoice"], 3)

    def test_guards_against_general_senses(self):
        self.assertEqual(match_terms("courses with 1 credit"), set())
        self.assertEqual(match_terms("import pandas as pd"), set())
        self.assertEqual(match_terms("what instruments did the musician play"), set())
        self.assertEqual(match_terms("the line segment AB"), set())
        self.assertEqual(match_terms("reset index to default"), set())

    def test_risk_parameters(self):
        self.assertEqual(match_terms("ead weighted pd"), {"ead", "pd"})
        self.assertIn("pd", match_terms("probability of default by segment"))
        self.assertIn("statement", match_terms("Show the bank statement lines"))


if __name__ == "__main__":
    unittest.main()
