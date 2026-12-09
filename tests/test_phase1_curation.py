"""Unit tests for deliverable 1E (fincode_synth.curation).

No real datasets: every test builds tiny v2 records in memory and writes only to temporary
directories. Covered: key equivalence with common.keys, determinism gate, scalable near-duplicate
components, conflict / exact dedup policies, union-find grouping over shared code_norm, slice
disjointness, the leakage checker catching a planted overlap, freeze verification detecting a
modified record, and byte-deterministic gzip output.
"""
from __future__ import annotations

import copy
import gzip
import json
import random
import tempfile
import unittest
from pathlib import Path

from fincode_synth.common import minhash
from fincode_synth.common.keys import record_keys
from fincode_synth.curation import dedup, freeze, gates, leakage, split
from fincode_synth.curation.config import Config, load_config
from fincode_synth.curation.items import fast_keys, item_from_record

_BASE = load_config()
_WORDS = [w.strip() for w in """alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima mike november
oscar papa quebec romeo sierra tango uniform victor whiskey xray yankee zulu amber basil cedar dune ember fjord
garnet harbor ivory jasper krill lotus maple nectar onyx pepper quartz raven saffron thistle umber velvet willow
yarrow zephyr anchor beacon cobalt dynamo eclipse falcon glacier horizon iris jungle kernel lagoon meteor nebula
orbit prism quiver ripple summit tundra utopia vortex wander yonder zenith""".split()]


def _cfg(tmp: Path) -> Config:
    splits = copy.deepcopy(_BASE.splits)
    splits["output"] = {"curated_dir": str(tmp / "curated"), "external_rebuild_dir": str(tmp / "curated" / "_external"),
                        "reports_dir": str(tmp / "reports"), "gzip_level": 9, "external_gzip_level": 6}
    splits["inputs"] = {k: str(tmp / "absent" / f"{k}.jsonl") for k in splits["inputs"]}
    return Config(splits, copy.deepcopy(_BASE.rules), {}, root=tmp)


def _text(rng: random.Random, n: int = 9) -> str:
    return " ".join(rng.choice(_WORDS) for _ in range(n))


def make_record(family: str, variant: int, lang: str, *, db: str, template: str, intent: str, code: str,
                corpus: str | None = None, style: str = "formal", edge: bool = False,
                dataset: str = "FinCodeSynth synthetic v2") -> dict:
    tid = f"{family}-{variant:02d}-{'SQL' if lang == 'sql' else 'PY'}"
    return {
        "task_id": tid, "task_family_id": family, "template_family_id": template, "dataset_version": "2.0.0",
        "corpus": corpus or ("finance_sql" if lang == "sql" else "finance_python"), "language": lang,
        "dialect": "sqlite" if lang == "sql" else "pandas", "domain": "retail", "task_type": "t",
        "task_category": "aggregation", "difficulty": "basic",
        "source": {"dataset": dataset, "source_record_id": family, "data_origin": "synthetic", "license": "MIT",
                   "source_version": "2.0.0", "url": "https://example.org"},
        "intent": {"text": intent, "style": style, "canonical": intent, "ambiguity_status": "unambiguous"},
        "schema": {"schema_id": db, "db_id": db, "tables": [{"name": "t", "columns": [{"name": "a", "type": "TEXT"}]}],
                   "joins": [], "business_context": {}},
        "reference": {"code": code, "result_variable": "result" if lang == "python" else None},
        "contract": {"output_grain": [], "measures": [], "order_matters": False},
        "tests": [{"fixture_id": "fx", "expected": {"kind": "frame", "columns": ["a"], "rows": [[1]]},
                   "ground_truth": "independent_oracle"}],
        "lineage": {"generator": "test", "generator_version": "1", "seed": 1, "template_id": template,
                    "transformations": ["template_instantiation"]},
        "validation": {"syntax_ok": True, "exec_ok": True, "matches_expected": True,
                       "gates": {k: True for k in ("syntax", "schema_validity", "execution", "financial_correctness",
                                                   "ground_truth", "non_degenerate")}},
        "split": None, "eval_slices": ["financial_edge_case"] if edge else [],
    }


def _item(rec: dict, source: str = "synthetic_v2"):
    it = item_from_record(source, rec, keep_record=True)
    gates.static_gates(it, rec, schema_db_dir=None, explain=None, internal=source in ("synthetic_v2", "paired"))
    return it


def synthetic_universe(seed: int = 7):
    """3 databases (db_u held out as unseen_schema), 2 templates per seen db, 4-5 families per
    template, 2 intent variants x 2 languages per family."""
    rng = random.Random(seed)
    items = []
    n = 0
    for db, n_templates in (("db_a", 3), ("db_b", 3), ("db_u", 1)):
        for t in range(n_templates):
            template = f"syn.{db}.tmpl{t}"
            for f in range(5):
                n += 1
                fam = f"FCS2-SYN-RETAIL-F{n:04d}"
                cols = [rng.choice(_WORDS) + str(rng.randrange(10**6)) for _ in range(4)]
                sql = f"SELECT {cols[0]}, SUM({cols[1]}) AS {cols[2]} FROM {db}_{cols[3]} GROUP BY {cols[0]}"
                py = f"result = {db}_{cols[3]}.groupby('{cols[0]}')['{cols[1]}'].sum().reset_index(name='{cols[2]}')"
                for v in (1, 2):
                    intent = _text(rng)
                    style = "formal" if v == 1 else "conversational"
                    for lang, code in (("sql", sql), ("python", py)):
                        items.append(_item(make_record(fam, v, lang, db=db, template=template, intent=intent, code=code,
                                                       style=style, edge=(f % 2 == 0))))
    return items


def _cfg_universe(tmp: Path) -> Config:
    cfg = _cfg(tmp)
    cfg.splits["slices"]["unseen_schema"]["synthetic_dbs"] = ["db_u"]
    return cfg


def _pipeline(items, cfg):
    split.mark_eval_intended(items, cfg)
    split.exclude_failing(items, cfg)
    dedup.conflicts(items, cfg)
    dedup.exact(items, cfg)
    dedup.group(items, cfg, log=lambda *_: None)
    split.assign(items, cfg, log=lambda *_: None)
    gates.finalise(items)
    return items


class KeyTests(unittest.TestCase):
    def test_fast_keys_match_record_keys(self):
        for lang, code in (("sql", "select a,  COUNT(*) from t group by a;"), ("python", "result = t.groupby('a').size()")):
            rec = make_record("FCS2-SYN-RETAIL-K1", 1, lang, db="d", template="x", intent="Count rows per a!", code=code)
            keys, _, _ = fast_keys(rec)
            ref = record_keys(rec)
            for k in keys:
                self.assertEqual(keys[k], ref[k], k)


class DeterminismGateTests(unittest.TestCase):
    def test_sql_and_python_clock_dependencies(self):
        self.assertEqual(gates.sql_nondeterminism("SELECT * FROM t WHERE d > date('now', '-1 month')"), ["'now'"])
        self.assertEqual(gates.sql_nondeterminism("SELECT * FROM t WHERE d > CURRENT_DATE"), ["CURRENT_DATE"])
        self.assertEqual(gates.sql_nondeterminism("SELECT * FROM t ORDER BY RANDOM() LIMIT 1"), ["RANDOM()"])
        self.assertEqual(gates.sql_nondeterminism("SELECT * FROM t WHERE d <= '2023-12-31' -- now"), [])
        self.assertTrue(gates.python_nondeterminism("x = pd.Timestamp.now()"))
        self.assertTrue(gates.python_nondeterminism("x = df.sample(3)"))
        self.assertEqual(gates.python_nondeterminism("x = df.sample(3, random_state=0)"), [])
        self.assertIsNone(gates.python_nondeterminism("def ("))

    def test_external_profile_allows_nondeterminism_only_in_training(self):
        self.assertIn("fail", gates.allowed(_BASE.rules, "finch", "deterministic", "training"))
        self.assertNotIn("fail", gates.allowed(_BASE.rules, "finch", "deterministic", "evaluation"))
        self.assertEqual(gates.allowed(_BASE.rules, "synthetic_v2", "execution"), ["pass"])


class NearDuplicateTests(unittest.TestCase):
    def test_components_equal_full_pair_graph(self):
        rng = random.Random(3)
        base = [_text(rng, 12) for _ in range(40)]
        texts = {}
        for i, b in enumerate(base):
            texts[f"a{i:03d}"] = b
            texts[f"b{i:03d}"] = b + " x" if i % 3 == 0 else _text(rng, 12)
        full = minhash.clusters(texts, minhash.near_duplicate_pairs(texts, threshold=0.9))
        from fincode_synth.curation.neardup import cross_pairs, link_components
        uf = minhash.UnionFind(texts)
        link_components(texts, uf, threshold=0.9, bands=16)
        self.assertEqual(uf.groups(), full)
        pairs = cross_pairs({"q": base[0] + " x"}, {"c": base[0], "d": base[1]}, threshold=0.9)
        self.assertEqual([p[:2] for p in pairs], [("q", "c")])


class DedupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = _cfg(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_conflict_majority_and_tie(self):
        recs = []
        for i, code in enumerate(["SELECT a FROM t", "SELECT a FROM t", "SELECT a FROM t", "SELECT b FROM t"]):
            recs.append(make_record(f"FCS2-SYN-RETAIL-C{i}", 1, "sql", db="d", template="x", intent="Show a", code=code))
        for i, code in enumerate(["SELECT c FROM t", "SELECT e FROM t"]):
            recs.append(make_record(f"FCS2-SYN-RETAIL-D{i}", 1, "sql", db="d", template="x", intent="Show c", code=code))
        items = [_item(r) for r in recs]
        rep = dedup.conflicts(items, self.cfg)
        self.assertEqual((rep["majority_groups"], rep["no_majority_groups"]), (1, 1))
        kept = sorted(it.task_id for it in items if it.kept)
        self.assertEqual(kept, [f"FCS2-SYN-RETAIL-C{i}-01-SQL" for i in range(3)])
        dedup.exact(items, self.cfg)
        self.assertEqual(sum(it.kept for it in items), 1)  # the three majority copies are exact duplicates
        self.assertEqual(items[0].gates.get("duplicate_control"), None)
        self.assertEqual(items[1].gates["duplicate_control"], "fail")

    def test_exact_dedup_keeps_evaluation_copy(self):
        code, intent = "result = df.dropna()", "Drop rows with missing values"
        ds = make_record("FCS2-DS1000-GENERAL-1", 1, "python", db="ds1000:1", template="ds1000:origin1", intent=intent,
                         code=code, corpus="external_eval", dataset="DS-1000")
        co = make_record("FCS2-CONALA-GENERAL-1", 1, "python", db="conala:none", template="conala:curated",
                         intent=intent, code=code, corpus="general_python", dataset="CoNaLa")
        items = [_item(co, "conala"), _item(ds, "ds1000")]
        split.mark_eval_intended(items, self.cfg)
        dedup.exact(items, self.cfg)
        self.assertEqual([it.source for it in items if it.kept], ["ds1000"])

    def test_grouping_merges_shared_code_norm_across_families(self):
        a = make_record("FCS2-SPIDER-GENERAL-a", 1, "sql", db="d1", template="s", intent="how many singers are there in total",
                        code="SELECT count(*) FROM singer", corpus="general_sql", dataset="Spider")
        b = make_record("FCS2-SPIDER-GENERAL-b", 1, "sql", db="d2", template="s", intent="report the overall headcount please",
                        code="select   count(*)  from singer ;", corpus="general_sql", dataset="Spider")
        c = make_record("FCS2-SPIDER-GENERAL-c", 1, "sql", db="d2", template="s", intent="list every stadium name and capacity",
                        code="SELECT name, capacity FROM stadium", corpus="general_sql", dataset="Spider")
        items = [_item(r, "spider") for r in (a, b, c)]
        self.assertEqual(items[0].keys["code_norm"], items[1].keys["code_norm"])
        rep = dedup.group(items, self.cfg, log=lambda *_: None)
        self.assertEqual(items[0].group, items[1].group)
        self.assertNotEqual(items[0].group, items[2].group)
        self.assertEqual(rep["exact_code_norm_merges"], 1)

    def test_group_resolution_removes_training_side(self):
        tr = make_record("FCS2-SPIDER-GENERAL-tr", 1, "sql", db="d1", template="s", intent="how many heads are older than 56",
                         code="SELECT count(*) FROM head WHERE age > 56", corpus="general_sql", dataset="Spider")
        dv = make_record("FCS2-SPIDER-GENERAL-dv", 1, "sql", db="d2", template="s", intent="count department heads above 56 years",
                         code="SELECT count(*) FROM head WHERE age  >  56", corpus="general_sql", dataset="Spider")
        items = [_item(tr, "spider"), _item(dv, "spider")]
        items[0].source_partition, items[1].source_partition = "train", "dev"
        _pipeline(items, self.cfg)
        self.assertFalse(items[0].kept)
        self.assertTrue(items[0].excluded.startswith("leakage:group_shared_with_validation"))
        self.assertEqual(items[1].partition, "validation")


class SplitAndLeakageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = _cfg_universe(Path(self.tmp.name))
        self.items = _pipeline(synthetic_universe(), self.cfg)
        self.kept = [it for it in self.items if it.kept]

    def tearDown(self):
        self.tmp.cleanup()

    def test_slices_disjoint_at_claimed_level(self):
        train = [it for it in self.kept if it.partition == "train"]
        test = [it for it in self.kept if it.partition == "test"]
        self.assertTrue(train and test)
        self.assertTrue(any(it.partition == "validation" for it in self.kept))
        fam_parts = {}
        for it in self.kept:
            fam_parts.setdefault(it.family, set()).add(it.partition)
        self.assertTrue(all(len(v) == 1 for v in fam_parts.values()))  # SQL + Python + variants together
        self.assertEqual({it.db_id for it in self.kept if it.primary_slice == "unseen_schema"}, {"db_u"})
        self.assertNotIn("db_u", {it.db_id for it in train})
        held = {it.template for it in self.kept if it.primary_slice == "unseen_template"}
        self.assertTrue(held)
        self.assertFalse(held & {it.template for it in train})
        in_dist = {it.template for it in self.kept if it.primary_slice == "in_distribution"}
        self.assertTrue(in_dist <= {it.template for it in train})  # seen templates only
        self.assertTrue(any("paraphrase" in it.slices for it in test))
        self.assertTrue(all(it.style != "formal" for it in test if "paraphrase" in it.slices))
        rows = leakage.verify(self.items, self.cfg)
        self.assertTrue(rows)
        self.assertEqual([r for r in rows if r["overlaps"]], [])
        leakage.assert_clean(rows)

    def test_leakage_checker_catches_planted_overlap(self):
        test = next(it for it in self.kept if it.primary_slice == "unseen_schema" and it.language == "sql")
        train = next(it for it in self.kept if it.partition == "train" and it.language == "sql")
        train.keys = dict(train.keys, code_norm=test.keys["code_norm"])
        rows = leakage.verify(self.items, self.cfg)
        bad = [r for r in rows if r["overlaps"]]
        self.assertTrue(any(r["key"] == "code_norm" and r["slice"] == "unseen_schema" and r["pool"] == "finance_sql.train"
                            for r in bad))
        with self.assertRaises(leakage.LeakageError):
            leakage.assert_clean(rows)
        train.family = test.family  # a planted family-level leak is caught as well
        rows = leakage.verify(self.items, self.cfg)
        self.assertTrue(any(r["check"] == "level" and r["key"] == "family" and r["overlaps"] for r in rows))

    def test_freeze_verify_detects_modified_record(self):
        res = freeze.freeze(self.items, self.cfg, log=lambda *_: None)
        curated = Path(self.cfg.splits["output"]["curated_dir"])
        man = res["manifest"]
        self.assertIn("finance/train.jsonl.gz", man["files"])
        self.assertIn("eval/unseen_schema.jsonl.gz", man["files"])
        self.assertEqual(freeze.verify(self.cfg, curated, log=lambda *_: None), [])
        target = curated / "eval" / "unseen_schema.jsonl.gz"
        recs = list(freeze.iter_gz_jsonl(target))
        self.assertTrue(all(r["split"] == "test" and "unseen_schema" in r["eval_slices"] for r in recs))
        recs[0]["intent"]["text"] += " (edited)"
        freeze.write_gz_jsonl(target, recs)
        problems = freeze.verify(self.cfg, curated, log=lambda *_: None)
        self.assertTrue(any("file hash mismatch" in p for p in problems))
        self.assertTrue(any(recs[0]["task_id"] in p for p in problems))

    def test_freeze_verify_detects_internal_fixture_drift(self):
        root = Path(self.tmp.name)
        tasks = root / "syn" / "tasks.jsonl"
        (root / "syn" / "fixtures" / "db_a__clean").mkdir(parents=True)
        tasks.write_text("{}\n")
        fixture = root / "syn" / "fixtures" / "db_a__clean" / "t.csv"
        fixture.write_text("a\n1\n")
        self.cfg.splits["inputs"]["synthetic_v2"] = str(tasks)
        man = freeze.freeze(self.items, self.cfg, log=lambda *_: None, rebuild=False)["manifest"]
        self.assertEqual(set(man["inputs_sha256"]), {"syn/tasks.jsonl", "syn/fixtures/db_a__clean/t.csv"})
        curated = Path(self.cfg.splits["output"]["curated_dir"])
        self.assertEqual(freeze.verify(self.cfg, curated, require_inputs=True, log=lambda *_: None), [])
        fixture.write_text("a\n2\n")
        problems = freeze.verify(self.cfg, curated, log=lambda *_: None)
        self.assertTrue(any("internal input changed" in p and "t.csv" in p for p in problems))
        fixture.unlink()
        self.assertEqual(freeze.verify(self.cfg, curated, log=lambda *_: None), [])  # missing tolerated by default
        self.assertTrue(freeze.verify(self.cfg, curated, require_inputs=True, log=lambda *_: None))

    def test_freeze_is_byte_deterministic(self):
        freeze.freeze(self.items, self.cfg, log=lambda *_: None)
        curated = Path(self.cfg.splits["output"]["curated_dir"])
        first = {p.relative_to(curated).as_posix(): p.read_bytes() for p in curated.rglob("*")
                 if p.is_file() and p.name != freeze.MANIFEST}
        man1 = json.loads((curated / freeze.MANIFEST).read_text())
        freeze.freeze(self.items, self.cfg, log=lambda *_: None)
        second = {p.relative_to(curated).as_posix(): p.read_bytes() for p in curated.rglob("*")
                  if p.is_file() and p.name != freeze.MANIFEST}
        man2 = json.loads((curated / freeze.MANIFEST).read_text())
        self.assertEqual(first, second)
        self.assertEqual(man1["content_sha256"], man2["content_sha256"])


class GzipTests(unittest.TestCase):
    def test_gzip_output_is_byte_deterministic(self):
        recs = [{"task_id": f"T{i}", "x": "é" * i, "n": i} for i in range(50)]
        with tempfile.TemporaryDirectory() as d:
            p1, p2 = Path(d) / "a.jsonl.gz", Path(d) / "b" / "a.jsonl.gz"
            freeze.write_gz_jsonl(p1, recs)
            freeze.write_gz_jsonl(p2, recs)
            b1, b2 = p1.read_bytes(), p2.read_bytes()
            self.assertEqual(b1, b2)
            self.assertEqual(b1[4:8], b"\x00\x00\x00\x00")  # MTIME = 0
            self.assertEqual(b1[3] & 0x08, 0)  # no FNAME field
            self.assertEqual([json.loads(x) for x in gzip.decompress(b1).decode().splitlines()], recs)
            self.assertEqual(list(freeze.iter_gz_jsonl(p1)), recs)


class FrozenRecordSchemaTests(unittest.TestCase):
    """Every frozen record satisfies both the published JSON Schema and ``validate_record``."""

    def test_frozen_records_match_published_json_schema(self):
        try:
            import jsonschema
        except ImportError:  # pragma: no cover - jsonschema ships with nbformat
            self.skipTest("jsonschema not installed")
        from fincode_synth.common.records import validate_record
        from fincode_synth.curation.load import iter_curated, load_manifest

        root = Path(__file__).resolve().parents[1]
        try:
            load_manifest()
        except FileNotFoundError:
            self.skipTest("curated corpus not built")
        schema = json.loads((root / "configs" / "record_schema_v2.json").read_text(encoding="utf-8"))
        validator = jsonschema.Draft202012Validator(schema)
        try:
            records = list(iter_curated(include_external=True))
        except FileNotFoundError:  # external records are rebuilt locally from data/interim
            records = list(iter_curated(include_external=False))
        self.assertTrue(records)
        bad = {}
        for rec in records:
            errs = [e.message for e in validator.iter_errors(rec)] + validate_record(rec)
            if errs:
                bad[rec["task_id"]] = errs[:2]
        self.assertEqual(bad, {}, f"{len(bad)} records invalid, e.g. {list(bad.items())[:3]}")


if __name__ == "__main__":
    unittest.main()
