"""Tests for the CodeT5 experiment inputs (no model download or training needed)."""
from __future__ import annotations

import copy

from fincode_synth.models import codet5_exp as E


def _rec(n_tables: int = 2, cols: int = 3) -> dict:
    tables = [{"name": f"tbl{i}", "columns": [
        {"name": f"col{i}_{j}", "type": "REAL", "logical_type": "money", "unit": "GBP", "primary_key": j == 0,
         "foreign_key": None, "description": "Amount in reporting currency", "allowed_values": None}
        for j in range(cols)]} for i in range(n_tables)]
    return {"task_id": "T-1", "language": "sql", "dialect": "sqlite",
            "intent": {"text": "Total col1_1 by col1_2 for tbl1", "style": "formal"},
            "schema": {"tables": tables, "joins": [{"left": "tbl0.col0_0", "right": "tbl1.col1_0"}],
                       "business_context": {"reporting_currency": "GBP", "definitions": {"R-1": "Net = gross - discount"}}},
            "reference": {"code": "SELECT SECRET_REFERENCE FROM tbl1"},
            "tests": [{"expected": {"rows": [["SECRET_EXPECTED"]]}}],
            "contract": {"output_grain": ["SECRET_CONTRACT"]}}


def test_prompts_use_inference_material_only():
    r = _rec()
    for g in ("basic", "enh"):
        p = E.build_prompt(r, g)
        assert "SECRET" not in p
        assert r["intent"]["text"] in p and "tbl1(" in p


def test_enhanced_adds_grounding_but_not_tables():
    r = _rec()
    basic, enh = E.build_prompt(r, "basic"), E.build_prompt(r, "enh")
    for token in ("money", "[GBP]", "pk", "joins:", "tbl0.col0_0 = tbl1.col1_0", "reporting_currency=GBP", "R-1: Net"):
        assert token not in basic and token in enh
    sel = lambda p: [t.split("(")[0].strip() for t in p.split("|| tables:")[1].split("||")[0].split(" | ")]
    assert sel(basic) == sel(enh)


def test_table_selection_prefers_overlap_when_schema_is_large():
    r = _rec(n_tables=60, cols=12)
    mi = {"intent": r["intent"]["text"], "schema": r["schema"], "language": "sql"}
    chosen = [t["name"] for t in E.select_tables(mi)]
    assert chosen[0] == "tbl1" and len(chosen) < 60
    small = {"intent": "x", "schema": _rec(2)["schema"], "language": "sql"}
    assert [t["name"] for t in E.select_tables(small)] == ["tbl0", "tbl1"]


def test_sampler_is_language_balanced_and_restorable():
    pools = {"sql": [{"task_id": f"s{i}"} for i in range(5)], "python": [{"task_id": f"p{i}"} for i in range(3)]}
    a = E.Sampler(pools, 42)
    a.batch(7)
    st = a.state()
    first = [r["task_id"] for r in a.batch(16)]
    b = E.Sampler(copy.deepcopy(pools), 0)
    b.restore(st)
    assert [r["task_id"] for r in b.batch(16)] == first
    langs = [r["task_id"][0] for r in E.Sampler(pools, 1).batch(400)]
    assert 150 < langs.count("s") < 250


def test_grounding_is_parsed_from_the_config_name():
    assert [E.grounding_of(c) for c in ("G-basic", "F-enh", "tune-F-enh-lr0.0005", "tune-F-basic-lr5e-05")] == \
        ["basic", "enh", "enh", "basic"]
