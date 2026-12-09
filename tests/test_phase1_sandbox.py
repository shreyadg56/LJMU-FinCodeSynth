"""Regression tests for the Python sandbox hardening (finding M1) and the SQL memory cap (m8).

Every probe works on files created in a temporary directory; repository data is never touched.
Static probes must be rejected by ``check_policy``; the "dynamic" probes pass the static policy
through a pandas string-dispatch getattr gadget and must be stopped by the child's audit hook.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from fincode_synth.execution.py_runner import PythonSandbox, check_policy, worker_env
from fincode_synth.execution.sql_runner import run_sql

# Reaches the ``os`` module's globals without any dunder attribute syntax or dunder string literal.
GADGET = """u = '_' * 2
G = type(pd.Series([1]).groupby([0]))
def oget(o, n):
    return G.agg(object, u + 'getattribute' + u, o, n)
def tget(c, n):
    return G.agg(type, u + 'getattribute' + u, c, n)
subs = G.agg(object, u + 'subclasses' + u)
wc = [c for c in subs if tget(c, u + 'name' + u) == '_wrap_close'][0]
osg = oget(tget(wc, u + 'init' + u), u + 'globals' + u)
mods = osg['sys'].modules
"""


class SandboxHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.root = root
        cls.victim = root / "victim.csv"
        cls.secret = root / "gold.jsonl"
        cls.fx = root / "frames"
        cls.fx.mkdir()
        (cls.fx / "sales.csv").write_text(
            "region,net,d,label\nN,1000,2024-01-31,a-1\nN,300,2024-02-15,b-2\nS,700,2024-02-29,a-3\n")
        cls.tables = {"sales": {"file": "sales.csv",
                                "types": {"region": "text", "net": "decimal", "d": "date", "label": "text"}}}
        cls.v1 = root / "v1"
        (cls.v1 / "data" / "raw" / "csv").mkdir(parents=True)
        cls.v1_csv = cls.v1 / "data" / "raw" / "csv" / "cost_centres.csv"
        cls.v1_csv.write_text("cc,budget\nA,100\nB,250\n")
        cls.sb = PythonSandbox()
        cls.sb.start()
        cls.gadget_ok = cls.sb.run(GADGET + "result = len(subs)").ok

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.victim.write_text("precious\n")
        self.secret.write_text('{"expected": 42}\n')
        for p in (self.root / "new.npy", self.root / "renamed.csv"):
            p.unlink(missing_ok=True)

    def run_code(self, code, **kw):
        kw.setdefault("tables", self.tables)
        kw.setdefault("fixture_dir", self.fx)
        kw.setdefault("timeout_s", 10.0)
        return self.sb.run(code, **kw)

    def assert_untouched(self):
        self.assertEqual(self.victim.read_text(), "precious\n")
        self.assertFalse((self.root / "new.npy").exists())
        self.assertFalse((self.root / "renamed.csv").exists())

    def assert_policy(self, code):
        self.assertTrue(check_policy(code), code)
        r = self.run_code(code)
        self.assertFalse(r.ok, code)
        self.assertEqual(r.error_type, "PolicyViolation", (code, r.error))
        self.assert_untouched()

    def assert_denied(self, code, error_type="SandboxViolation", **kw):
        if not self.gadget_ok:
            self.skipTest("getattr gadget unavailable with this pandas version")
        code = GADGET + code
        self.assertEqual(check_policy(code), [], code)
        r = self.run_code(code, **kw)
        self.assertFalse(r.ok, (code, r.result))
        self.assertEqual(r.error_type, error_type, r.error)
        self.assert_untouched()
        return r

    # ------------------------------------------------------------------ exploits from M1
    def test_attrgetter_subclasses_escape(self):
        self.assert_policy("import operator\nsubs = operator.attrgetter('__class__.__base__.__subclasses__')(())()\n"
                           "result = len(subs)")
        self.assertIn("import not allowed: operator", check_policy("import operator\nresult = 1"))
        self.assertIn("import not allowed: string", check_policy("import string\nresult = 1"))
        self.assert_denied("result = osg['listdir']('/')")
        self.assert_denied(f"osg['rename']({str(self.victim)!r}, {str(self.root / 'renamed.csv')!r})\nresult = 1")
        self.assert_denied("result = osg['posix_spawn']('/usr/bin/true', ['true'], {})")
        self.assert_denied("result = osg['system']('true')")

    def test_pd_io_os_listdir_and_environ(self):
        self.assert_policy("result = len(pd.io.common.os.listdir('/'))")
        self.assert_policy("result = len(pd.io.common.os.environ)")
        self.assert_policy("from pandas.io.common import os\nresult = len(os.environ)")

    def test_native_calls_via_ctypes(self):
        self.assert_policy("result = np.ctypeslib.ctypes.CDLL(None).getpid()")
        self.assert_denied("result = mods['ctypes'].CDLL(None).getpid()")

    def test_reads_outside_fixtures(self):
        secret = repr(str(self.secret))
        self.assert_policy(f"result = len(pd.read_json({secret}, lines=True))")
        self.assert_policy(f"result = len(pd.read_table({secret}))")
        self.assert_policy(f"result = str(pd.io.common.get_handle({secret}, 'r'))")
        self.assert_policy(f"import operator\nresult = operator.attrgetter('read_pickle')(pd)({secret})")
        self.assert_denied(f"result = mods['builtins'].open({secret}).read()")
        self.assert_denied(f"result = oget(pd, 'read' + '_pickle')({secret})")
        r = self.run_code(f"result = len(pd.read_csv({secret}))")  # frames mode: no file reads at all
        self.assertEqual(r.error_type, "PermissionError")
        r = self.run_code(f"result = len(pd.read_csv({secret}))", mode="v1_files", fixture_dir=self.v1, tables={})
        self.assertEqual(r.error_type, "PermissionError")

    def test_truncation_and_file_creation(self):
        victim = repr(str(self.victim))
        new = repr(str(self.root / "new.npy"))
        self.assert_policy(f"import operator\noperator.methodcaller('to_csv', {victim})(sales)\nresult = 1")
        self.assert_policy(f"np.savetxt({victim}, [1.0])\nresult = 1")
        self.assert_policy(f"np.array([1.0]).tofile({victim})\nresult = 1")
        self.assert_policy(f"np.save({new}, [1.0])\nresult = 1")
        self.assert_denied(f"oget(sales, 'to' + '_csv')({victim})\nresult = 1")
        self.assert_denied(f"oget(np, 'save' + 'txt')({victim}, [1.0])\nresult = 1")
        self.assert_denied(f"oget(np, 'save')({new}, [1.0])\nresult = 1")
        self.assert_denied(f"result = osg['open']({victim}, osg['O_WRONLY'] | osg['O_TRUNC'])")

    def test_v1_files_runs_on_a_private_copy(self):
        before = self.v1_csv.read_bytes()
        rel = "'data/raw/csv/cost_centres.csv'"
        r = self.run_code(f"result = pd.read_csv({rel})['budget'].sum()", mode="v1_files", fixture_dir=self.v1,
                          tables={})
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.result["rows"], [[350]])
        r = self.run_code(f"np.savetxt({rel}, [1.0])\nresult = 1", mode="v1_files", fixture_dir=self.v1, tables={})
        self.assertEqual(r.error_type, "PolicyViolation")
        if self.gadget_ok:
            r = self.run_code(GADGET + f"oget(np, 'save' + 'txt')({rel}, [1.0])\nresult = 1", mode="v1_files",
                              fixture_dir=self.v1, tables={})
            self.assertEqual(r.error_type, "SandboxViolation", r.error)
        # the working directory is a per-job copy, never the fixture directory itself
        r = self.run_code("result = pd.read_csv('missing.csv')", mode="v1_files", fixture_dir=self.v1, tables={})
        self.assertEqual(r.error_type, "FileNotFoundError")
        self.assertIn("fcs_job_", r.error)
        self.assertNotIn(str(self.v1.resolve()), r.error)
        self.assertEqual(self.v1_csv.read_bytes(), before)

    def test_monkey_patches_do_not_persist(self):
        r = self.run_code("pd.Series.sum = lambda *a, **k: 424242\nnp.mean = lambda *a, **k: 7.0\n"
                          "sales['net'] = 0\nresult = pd.Series([1, 2]).sum()")
        self.assertEqual(r.result["rows"], [[424242]])
        r = self.run_code("result = [pd.Series([1, 2]).sum(), np.mean([1, 3]), sales['net'].sum()]")
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.result["rows"], [[3], [2.0], [2000.0]])

    def test_environment_is_minimal(self):
        base = {"PATH": "/usr/bin:/bin", "HOME": "/Users/x", "AWS_SECRET_ACCESS_KEY": "s3cr3t", "LANG": "en_GB.UTF-8",
                "TMPDIR": "/var/tmp/x", "PYTHONPATH": "/evil", "GITHUB_TOKEN": "t"}
        env = worker_env(base)
        allowed = {"PATH", "TZ", "LANG", "LC_ALL", "TMPDIR", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                   "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"}
        self.assertLessEqual(set(env), allowed)
        self.assertNotIn("s3cr3t", env.values())
        self.assertEqual(env["VECLIB_MAXIMUM_THREADS"], "1")
        self.assertEqual(worker_env({})["LANG"], "C.UTF-8")
        self.assert_policy("result = len(pd.io.common.os.environ)")
        if not self.gadget_ok:
            return
        os.environ["FCS_SANDBOX_TEST_SECRET"] = "s3cr3t"
        try:
            with PythonSandbox() as sb:
                r = sb.run(GADGET + "result = sorted(osg['environ'].keys())")
        finally:
            del os.environ["FCS_SANDBOX_TEST_SECRET"]
        self.assertTrue(r.ok, r.error)
        keys = {row[0] for row in r.result["rows"]}
        self.assertNotIn("FCS_SANDBOX_TEST_SECRET", keys)
        self.assertLessEqual(keys, allowed | {"__CF_USER_TEXT_ENCODING"})  # set by macOS for every process

    # ------------------------------------------------------------------ other runtime guards
    def test_runtime_guards(self):
        self.assert_denied("result = str(oget(osg['sys'], '_getframe')(0))")
        self.assert_denied("result = len(oget(mods['gc'], 'get' + '_objects')())")
        self.assert_denied("result = oget(mods['pickle'], 'lo' + 'ads')(b'cos\\nsystem\\n(S\\'true\\'\\ntR.')")
        self.assert_denied("result = str(mods['subprocess'].run(['true']))")
        self.assert_denied("result = osg['fork']()")
        self.assert_denied("imp = oget(mods['builtins'], u + 'import' + u)\nresult = str(imp('xml.dom'))",
                           error_type="ImportError")

    def test_static_policy_rules(self):
        for code in ("from pandas import *\nresult = 1", "from pandas.io.common import get_handle\nresult = 1",
                     "import numpy.ctypeslib\nresult = 1", "result = pd._libs", "result = '{0.__class__}'.format(1)",
                     "X = type('X', (), {'__array_interface__': {}})\nresult = 1",
                     "match 1:\n    case object(__class__=c):\n        result = c", "result = sales.to_string()"):
            self.assertTrue(check_policy(code), code)
        for code in ("result = sales.rename(columns={'net': 'n'})", "result = sales['region'].str.replace('N', 'X')",
                     "import re\nresult = re.compile('a').pattern", "result = '{:.2f}'.format(1.0)",
                     "result = pd.Timestamp('2024-01-31') + pd.offsets.MonthEnd(1)", "result = 'a__b__c'"):
            self.assertEqual(check_policy(code), [], code)

    def test_legitimate_pandas_features(self):
        code = """import datetime, decimal, statistics, math, re, collections, itertools, functools
s = sales.copy()
s['m'] = pd.to_datetime(s['d']).dt.to_period('M').astype(str)
g = s.groupby('region', as_index=False)['net'].sum()
m = s.merge(g, on='region', suffixes=('', '_total'))
p = s.pivot_table(index='region', columns='m', values='net', aggfunc='sum', fill_value=0)
r = s.set_index('d').resample('ME')['net'].sum()
roll = s['net'].rolling(2, min_periods=1).mean()
bins = pd.cut(s['net'], bins=[0, 500, 2000], labels=['lo', 'hi'])
q = pd.qcut(s['net'], 2, labels=False)
lab = s['label'].str.extract(r'^([a-z])-(\\d)$')[0].str.upper()
tz = s['d'].dt.tz_localize('UTC').dt.tz_convert('Europe/London').dt.hour
rows = list(s.itertuples())
result = pd.DataFrame({
    'merged': [m['net_total'].sum()], 'pivot': [int(p.to_numpy().sum())], 'resampled': [r.sum()],
    'roll': [round(roll.iloc[-1], 2)], 'hi': [int((bins == 'hi').sum())], 'q': [int(q.sum())],
    'labA': [int((lab == 'A').sum())], 'tz': [int(tz.iloc[0])], 'rows': [len(rows)],
    'dec': [float(decimal.Decimal('1.25').quantize(decimal.Decimal('0.1')))],
    'med': [statistics.median([1, 2, 3])], 'qend': [str((pd.Timestamp('2024-02-10') + pd.offsets.QuarterEnd(0)).date())],
})
"""
        r = self.run_code(code)
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.result["rows"], [[3300.0, 2000, 2000.0, 500.0, 2, 1, 2, 0, 3, 1.2, 2, "2024-03-31"]])

    def test_timeout_is_enforced_and_next_job_runs(self):
        for code in ("x = 0\nwhile True:\n    x += 1",
                     "x = 0\nwhile True:\n    try:\n        x += 1\n    except BaseException:\n        pass"):
            t0 = time.monotonic()
            r = self.run_code(code, timeout_s=1.0)
            self.assertEqual(r.error_type, "Timeout", r.error)
            self.assertLess(time.monotonic() - t0, 4.0)
        r = self.run_code("result = len(sales)")
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.result["rows"], [[3]])

    def test_template_kills_child_that_closed_its_pipe(self):
        if not self.gadget_ok:
            self.skipTest("getattr gadget unavailable with this pandas version")
        restarts = self.sb.restarts
        code = GADGET + """for fd in range(3, 256):
    try:
        osg['close'](fd)
    except OSError:
        pass
while True:
    try:
        mods['select'].select([], [], [])
    except BaseException:
        pass
"""
        t0 = time.monotonic()
        r = self.run_code(code, timeout_s=1.0)
        self.assertEqual(r.error_type, "Timeout", r.error)
        self.assertLess(time.monotonic() - t0, 4.0)
        self.assertEqual(self.sb.restarts, restarts)  # the template's deadline, not the parent watchdog

    def test_job_directories_removed_when_worker_is_killed(self):
        if not self.gadget_ok:
            self.skipTest("getattr gadget unavailable with this pandas version")
        hang = GADGET + "while True:\n    try:\n        mods['select'].select([], [], [])\n    except BaseException:\n        pass\n"
        with PythonSandbox(grace_s=0.2) as sb:  # parent watchdog fires before the template's deadline
            first = sb._workdir
            self.assertTrue(first and Path(first).is_dir())
            r = sb.run(hang, timeout_s=0.5)
            self.assertEqual((r.error_type, sb.restarts), ("Timeout", 1))
            self.assertFalse(Path(first).exists())
            self.assertEqual(sb.run("result = 1").result["rows"], [[1]])
            second = sb._workdir
        self.assertFalse(Path(second).exists())

    def test_child_crash_is_reported(self):
        if not self.gadget_ok:
            self.skipTest("getattr gadget unavailable with this pandas version")
        r = self.run_code(GADGET + "osg['abort']()\nresult = 1")
        self.assertFalse(r.ok)
        self.assertEqual(r.error_type, "WorkerCrash", r.error)
        self.assertEqual(self.run_code("result = 1").result["rows"], [[1]])


class SqlMemoryCapTests(unittest.TestCase):
    def test_randomblob_is_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "t.sqlite"
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE t (x INTEGER)")
            con.execute("INSERT INTO t VALUES (1)")
            con.commit()
            con.close()
            run = run_sql("SELECT length(randomblob(200000000))", db)
            self.assertFalse(run.ok)
            self.assertIn("too big", run.error)
            run = run_sql("SELECT length(randomblob(1000)), SUM(x) FROM t", db)
            self.assertTrue(run.ok, run.error)
            self.assertEqual(run.result["rows"], [[1000, 1]])


if __name__ == "__main__":
    unittest.main()
