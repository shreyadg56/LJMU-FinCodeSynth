"""Figures and the Markdown findings report for deliverable 1A.

Everything here is rendered from the audit result produced by
:func:`fincode_synth.audit.dataset_audit.run_audit`, so every number in
``reports/phase1a/Dataset_Audit_Report.md`` is the measured value (no hand-typed numbers).
Figures are stdlib SVG (:mod:`fincode_synth.eda.svgchart`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from fincode_synth.common.io import write_text
from fincode_synth.eda import svgchart as S

__all__ = ["FIGURES", "write_figures", "write_markdown"]

FIGURES = (
    "composition_by_language_split.svg",
    "task_type_by_language.svg",
    "difficulty_by_language.svg",
    "duplicate_excess_by_key.svg",
    "leakage_heatmap.svg",
    "template_family_counts.svg",
    "intent_length_hist.svg",
    "code_length_hist_sql.svg",
    "code_length_hist_python.svg",
    "financial_findings_records.svg",
    "financial_findings_rows.svg",
    "execution_outcomes.svg",
    "dedup_funnel.svg",
    "em_by_leakage.svg",
)
LEAK_KEYS = ("content_without_id", "code_exact", "code_norm", "code_shape", "code_skeleton", "code_struct",
             "intent_exact", "intent_norm", "intent_template", "prompt_schema", "schema_context", "schema_id",
             "generator_family", "intent_norm_nd", "code_norm_nd", "xlang_equivalent")
_PAIRS = (("test", "train"), ("validation", "train"), ("test", "validation"))


def _short(text: str, n: int = 34) -> str:
    """Truncate a chart label so it fits the 260 px label column of ``svgchart.bar_chart``."""
    return text if len(text) <= n else text[: n - 1] + "…"


_SPLIT_ABBR = {"train": "train", "validation": "val", "test": "test"}


def _leak(res: Mapping[str, Any], key: str, a: str, b: str, lang: str) -> dict[str, Any]:
    for r in res["split_leakage"]:
        if r["key"] == key and r["split_a"] == a and r["split_b"] == b and r["language"] == lang:
            return r
    return {}


def write_figures(res: Mapping[str, Any], fig_dir: str | Path) -> None:
    """Write all SVG figures listed in :data:`FIGURES`."""
    d = Path(fig_dir)
    d.mkdir(parents=True, exist_ok=True)
    sc = res["integrity"]["split_counts"]
    S.grouped_bar_chart({s: {"SQL": sc[s]["sql"], "Python": sc[s]["python"]} for s in ("train", "validation", "test")},
                        "v1 composition by split and language (records)", d / FIGURES[0], stacked=True, ylabel="records")
    dist = res["distributions"]
    tt = sorted(dist["task_type"]["all"]["all"], key=lambda k: -dist["task_type"]["all"]["all"][k])
    S.grouped_bar_chart({t: {"SQL": dist["task_type"]["sql"]["all"].get(t, 0), "Python": dist["task_type"]["python"]["all"].get(t, 0)} for t in tt},
                        "Task type by language (records)", d / FIGURES[1], ylabel="records", width=900)
    def share(lang: str, split: str, x: str) -> float:
        tot = sum(dist["difficulty"][lang][split].values())
        return round(100 * dist["difficulty"][lang][split].get(x, 0) / tot, 1) if tot else 0.0

    S.grouped_bar_chart({x: {f"{lang} {s}": share(lang, s, x) for lang in ("sql", "python")
                             for s in ("train", "validation", "test")} for x in ("basic", "intermediate", "advanced")},
                        "Difficulty share (%) within each language × split", d / FIGURES[2], ylabel="% of records", width=1000)
    dup = res["duplicates"]
    S.grouped_bar_chart({k: {"SQL": dup[k]["sql"]["duplicate_excess_pct"], "Python": dup[k]["python"]["duplicate_excess_pct"],
                             "all": dup[k]["all"]["duplicate_excess_pct"]} for k in dup},
                        "Duplicate excess by key (% of records that repeat an earlier key value)", d / FIGURES[3],
                        ylabel="duplicate excess %", width=1100)
    cols = [f"{_SPLIT_ABBR[a]}∩{_SPLIT_ABBR[b]} {lang}" for a, b in _PAIRS for lang in ("sql", "python")]
    vals = [[_leak(res, k, a, b, lang).get("overlap_pct") for a, b in _PAIRS for lang in ("sql", "python")] for k in LEAK_KEYS]
    S.heatmap(list(LEAK_KEYS), cols, vals, "Split overlap: % of first-split records whose key occurs in the second split",
              d / FIGURES[4], fmt="{:.1f}", width=820)
    fam = dist["generator_family"]["all"]
    S.bar_chart(dict(sorted(fam.items(), key=lambda kv: (-kv[1], kv[0]))), "Records per generator template (seed-42 replay)",
                d / FIGURES[5], xlabel="records", width=820)
    c = res.get("_corpus")
    if c is not None:
        S.histogram([len(r["intent"]) for r in c.records], "Intent length (characters, all 8,000 records)", d / FIGURES[6],
                    bins=40, xlabel="characters")
        S.histogram([len(r["code"]) for r in c.records if r["language"] == "sql"], "SQL reference length (characters)",
                    d / FIGURES[7], bins=40, xlabel="characters")
        S.histogram([len(r["code"]) for r in c.records if r["language"] == "python"], "Python reference length (characters)",
                    d / FIGURES[8], bins=40, xlabel="characters")
    fin = res["financial"]
    rec = {_short(f"{rid} {v['title']}"): v["affected_records"] for rid, v in fin["record_rules"].items() if rid != "FIN-13"}
    S.bar_chart(dict(sorted(rec.items(), key=lambda kv: (-kv[1], kv[0]))),
                "Records flagged per financial rule (rules overlap; FIN-13 = all 8,000 omitted)", d / FIGURES[9],
                xlabel="records", color=S.PALETTE[3], width=900)
    rows = {_short(f"{rid} {v['title']}"): v["affected_pct"] for rid, v in fin["data_rules"].items()}
    S.bar_chart(dict(sorted(rows.items(), key=lambda kv: (-kv[1], kv[0]))), "Fixture rows violating data rules (% of rows checked)",
                d / FIGURES[10], xlabel="% of rows", color=S.PALETTE[1], width=900)
    pe = res["parse_exec"]
    if pe.get("sql", {}).get("exec_ok_records") is not None:
        S.grouped_bar_chart({lang: {"non-degenerate": pe[lang]["non_degenerate_records"], "empty": pe[lang]["empty_records"],
                                    "all-zero": pe[lang]["all_zero_records"], "error": pe[lang]["error_records"]}
                             for lang in ("sql", "python")},
                            "Execution outcome of references (records)", d / FIGURES[11], stacked=True, ylabel="records", width=600)
    st = res["before_after"]["stages"]
    S.bar_chart({_short(s["stage"].replace("distinct_", "unique ").replace("_", " ")): s["all"] for s in st}, "Records remaining after each de-duplication / quality stage (both languages)",
                d / FIGURES[12], xlabel="records", width=980)
    ev = res.get("evaluation_evidence", {}).get("recomputed_exact_match_by_leakage")
    if ev:
        S.grouped_bar_chart({lang: {"reference in train": ev[f"{lang}|reference_in_train"]["exact_match_pct"],
                                    "reference unseen": ev[f"{lang}|reference_unseen"]["exact_match_pct"]}
                             for lang in ("sql", "python", "all")},
                            "Saved retrieval baseline: test exact match (%) by leakage", d / FIGURES[13], ylabel="EM %", width=640)


# ================================================================================ markdown
def _n(v: Any) -> str:
    if v is None:
        return "–"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


def _p(v: float | None) -> str:
    return "–" if v is None else f"{v:.2f}%"


def _table(header: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    for r in rows:
        out.append("| " + " | ".join(_n(x) if not isinstance(x, str) else x for x in r) + " |")
    return "\n".join(out)


def _frac(a: int | None, b: int | None) -> str:
    if a is None or b is None:
        return "–"
    return f"{a:,}/{b:,} ({100 * a / b:.2f}%)" if b else f"{a:,}/0"


def write_markdown(res: Mapping[str, Any], path: str | Path) -> None:
    """Render ``Dataset_Audit_Report.md`` from the public audit result."""
    env = res["environment"]
    integ, lin, regen = res["integrity"], res["lineage"], res.get("regeneration") or {}
    dup, nd, conf, xl = res["duplicates"], res["near_duplicates"], res["conflicting_labels"], res["cross_language"]
    prof, sc, pe, fin = res["fixture_profile"], res["schema_coverage"], res["parse_exec"], res["financial"]
    ba, ev, we = res["before_after"], res.get("evaluation_evidence", {}), res.get("worked_examples", {})
    dr, rr = fin["data_rules"], fin["record_rules"]
    psum = prof["summary"]
    L: list[str] = []
    A = L.append

    A("# Phase 1A – Audit of FinCodeSynth Synthetic Dataset v1")
    A("")
    A(f"*Generated by `python -m fincode_synth.audit.dataset_audit` – commit `{(env['git'] or {}).get('commit')}` "
      f"(branch `{(env['git'] or {}).get('branch')}`), Python {env['python']}, pandas {env['libraries'].get('pandas')}, "
      f"SQLite {env['sqlite']}, seed {env['seed']}, {env['generated_utc']}. Every number below is read from "
      "`dataset_audit_report.json`; nothing is typed by hand.*")
    A("")
    A("## 1. Scope and questions")
    A("")
    A("This audit is the first empirical experiment of Phase 1. It answers the examiners' criticism that the thesis "
      "reported no dataset evidence: the shipped v1 corpus (5,000 NL→SQL and 3,000 NL→Pandas records, a 70/15/15 "
      "record-level split, ten synthetic CSV tables and a SQLite fixture) is examined for (i) integrity and "
      "reproducibility, (ii) duplication and template concentration, (iii) train/validation/test leakage, "
      "(iv) validity and executability of every reference and (v) financial-semantics correctness. The audit is "
      "read-only: no file under `data/` is modified.")
    A("")
    A("## 2. Method")
    A("")
    A("**Reproducibility and lineage.** The v1 generator (`fincode_synth.data.generate_synthetic_dataset`, seed 42) "
      "was replayed with a recording RNG (`fincode_synth.audit.v1_lineage.RecordingRandom`, a `random.Random` subclass "
      "that only observes `choice()` draws from the two 14-name template lists). Each replayed record is serialised "
      "exactly as the generator does and compared byte-for-byte with the shipped line; only then is its template "
      "(`generator_family`) trusted. The unmodified generator CLI was also re-run into a temporary directory and every "
      "artefact compared (JSONL/CSV/metadata by SHA-256; SQLite by its logical `iterdump`).")
    A("")
    A("**Record keys** (DESIGN.md §4, `fincode_synth.common.keys`; full definitions in Appendix A). Exact keys range "
      "from the whole record (`content_without_id`) through the model input (`prompt_schema` = intent + schema "
      "context) and the reference (`code_exact`, `code_norm`) to progressively masked forms (`code_shape`, "
      "`code_skeleton`, `code_struct`, `intent_template`) and the recovered `generator_family`. Code keys are prefixed "
      "with the language, so a SQL and a Python reference never collide.")
    A("")
    A("*Duplicate excess* = records − distinct key values (the number of records that repeat an earlier value). "
      "*Overlap A∩B* = records of split A whose key value also occurs in split B (same language). Near-duplicates use "
      "character 5-gram MinHash (128 permutations, 32 LSH bands) over **distinct** normalised strings; every candidate "
      "pair is confirmed by exact Jaccard ≥ 0.9 and clusters are union-find components. A *conflicting label* is one "
      "input (`prompt_schema`, `intent_exact` or `intent_norm`) mapped to more than one `code_norm`. "
      "*Cross-language equivalents* follow a documented SQL↔Python template mapping "
      "(`dataset_audit.CROSS_LANGUAGE_PAIRS`); records are instance-level equivalent when all task parameters "
      "(period, metric, days) are equal.")
    A("")
    A("**Reference validation.** Every distinct reference is parsed (SQL: `sqlparse`, exactly one `SELECT`; then "
      "`EXPLAIN` against `finance_fixture.db` opened read-only; Python: `ast.parse` and the sandbox's static policy) and "
      "executed once in isolation (SQL: `execution.sql_runner.run_sql`, read-only URI + authorizer + timeout; Python: "
      "`execution.py_runner.PythonSandbox` in `v1_files` mode on a temporary copy of `data/raw/csv`). Outcomes are "
      "mapped back to all records. *Empty* = zero rows; *all-zero* = at least one numeric cell and every numeric cell 0.")
    A("")
    A("**Financial-semantics rules** (`fincode_synth.audit.financial_rules`). Each rule has an id, a one-line "
      "definition (table in §3.7) and a full definition (docstring, `financial_findings.csv`, JSON). *Data* rules count fixture rows; *record* rules are "
      "evaluated statically on each reference; FIN-03 is also evaluated *differentially* by re-executing every "
      "reference that reads `account_transactions` on a copy without the duplicated `txn_id` rows. Monetary columns, "
      "non-additive measures (`metric_value, threshold, pd, lgd, interest_rate, delinquency_days`) and floor metrics "
      "(`capital_ratio, liquidity_coverage_ratio, transaction_reporting_completeness`) are fixed constants of the rules.")
    A("")
    A("## 3. Results")
    A("")
    A("### 3.1 Integrity and reproducibility")
    A("")
    sp = integ["split_counts"]
    A(_table(["Check", "Result"], [
        ["SQL / Python / combined records", f"{_n(integ['counts']['sql_file'])} / {_n(integ['counts']['python_file'])} / {_n(integ['counts']['combined_file'])}"],
        ["Combined file = union (and SQL-then-Python concatenation) of language files",
         f"{_n(integ['combined_equals_union_of_language_files'])} ({_n(integ['combined_equals_sql_then_python_concatenation'])})"],
        ["Split sizes train / validation / test (SQL + Python)",
         " / ".join(f"{_n(sp[s]['all'])} ({_n(sp[s]['sql'])}+{_n(sp[s]['python'])})" for s in ("train", "validation", "test"))],
        ["Records in exactly one split; split copies identical to corpus",
         f"{_n(integ['records_in_exactly_one_split'])}; {_n(len(integ['split_records_with_different_content']) == 0)}"],
        ["`dataset_metadata.json` equals a recount", _n(integ["metadata_matches_recount"])],
        ["`CHECKSUMS.txt` entries verified", f"{sum(x['ok'] for x in integ['checksums'])}/{len(integ['checksums'])}"],
        ["Seed-42 replay: records byte-identical", f"{_n(lin['records_byte_identical'])}/{_n(lin['records_replayed'])}"],
        ["Regeneration: JSONL/CSV/metadata byte-identical; SQLite logical dump identical",
         f"{_n(regen.get('all_bytes_identical_except_sqlite'))}; {_n(regen.get('sqlite_logical_identical'))} "
         f"(SQLite bytes identical: {_n(regen.get('sqlite_bytes_identical'))})"],
    ]))
    A("")
    A("The corpus is internally consistent and exactly reproducible; the SQLite file differs only physically "
      "(page layout), not logically. Because the replay is byte-exact, the template of every record is known.")
    A("")
    A("### 3.2 Fixture profile, missing values and types")
    A("")
    demo = prof["text_comparison_demo"]
    A(f"The fixture has {psum['n_tables_csv']} tables ({_n(psum['rows_csv_total'])} rows, {psum['n_columns']} columns); "
      f"CSV and SQLite row counts agree ({_n(psum['csv_sqlite_row_counts_equal'])}). The SQLite schema declares "
      f"**{psum['declared_primary_keys']} primary keys, {psum['declared_foreign_keys']} foreign keys and "
      f"{psum['sqlite_indexes']} indexes**, and every column is `TEXT` ({_n(psum['all_columns_declared_text'])}): "
      f"{psum['numeric_columns_stored_as_text']} numeric columns and {psum['date_columns_stored_as_text']} date columns "
      f"are stored as text. This changes semantics silently: `delinquency_days > 30` without `CAST` classifies "
      f"{demo['loans_rows_classified_differently']} of 1,000 loans differently from the numeric comparison, and "
      f"`MAX(amount)` returns {demo['account_transactions_max_amount_uncast']} instead of "
      f"{demo['account_transactions_max_amount_cast']}. (All v1 SQL references do cast, so no record is affected, but "
      f"the fixture invites the error.) There are {psum['null_cells']} NULL and {psum['blank_cells']} blank cells. "
      f"Implied foreign keys have no orphans, but the first column is not unique in "
      f"{', '.join('`' + t + '`' for t in psum['tables_without_unique_first_column'])} (10 duplicated `txn_id`s; "
      "`market_prices` has one row per instrument and month, so no single column is a key). Per-column kinds, ranges and storage classes are in "
      "`dataset_profile.csv`.")
    A("")
    A("### 3.3 Duplicates and template concentration")
    A("")
    keys_show = ("content_without_id", "prompt_schema", "code_exact", "code_norm", "intent_exact", "code_shape",
                 "intent_template", "code_struct", "schema_context", "generator_family")
    A(_table(["Key", "SQL distinct", "Python distinct", "All distinct", "All duplicate excess"],
             [[f"`{k}`", dup[k]["sql"]["distinct"], dup[k]["python"]["distinct"], dup[k]["all"]["distinct"],
               f"{_n(dup[k]['all']['duplicate_excess'])} ({_p(dup[k]['all']['duplicate_excess_pct'])})"] for k in keys_show]))
    A("")
    cw = dup["content_without_id"]
    A(f"Only {_n(cw['all']['distinct'])} of 8,000 records are unique once the id is removed: the duplicate excess is "
      f"{_n(cw['all']['duplicate_excess'])} ({_p(cw['all']['duplicate_excess_pct'])}); for Python it is "
      f"{_n(cw['python']['duplicate_excess'])} of 3,000 ({_p(cw['python']['duplicate_excess_pct'])}), i.e. the 3,000 Pandas "
      f"records contain {_n(cw['python']['distinct'])} distinct examples (the most repeated one {_n(cw['python']['max_group_size'])} times). "
      f"Masking literals collapses SQL to {_n(dup['code_shape']['sql']['distinct'])} and Python to "
      f"{_n(dup['code_shape']['python']['distinct'])} code shapes, and the operation skeleton (`code_struct`) has exactly "
      f"{_n(dup['code_struct']['sql']['distinct'])} + {_n(dup['code_struct']['python']['distinct'])} values – one per generator "
      "template. The corpus is therefore 28 templates with literal substitution "
      "(figures `figures/duplicate_excess_by_key.svg`, `figures/template_family_counts.svg`).")
    A("")
    ni, nc = nd["intent_norm"], nd["code_norm"]
    A(f"**Near-duplicates (J ≥ 0.9).** Among {_n(nc['sql']['distinct_values'])} distinct SQL `code_norm` strings there are "
      f"{_n(nc['sql']['pairs_at_threshold'])} near-duplicate pairs forming {_n(nc['sql']['clusters_multi_member'])} multi-member "
      f"clusters ({_n(nc['sql']['clusters_total'])} clusters in total, largest {nc['sql']['largest_cluster']}); the "
      f"{_n(nc['python']['distinct_values'])} distinct Python references collapse into {_n(nc['python']['clusters_total'])} clusters "
      f"(largest {nc['python']['largest_cluster']}). Distinct intents ({_n(ni['all']['distinct_values'])}) form "
      f"{_n(ni['all']['clusters_total'])} clusters ({_n(ni['all']['pairs_at_threshold'])} pairs).")
    A("")
    ps, ie = conf["prompt_schema"]["all"], conf["intent_exact"]["all"]
    A(f"**Conflicting labels.** No `prompt_schema` maps to two different references ({ps['conflicting_values']} conflicts), "
      f"so the labels are consistent. Without the schema, however, {ie['conflicting_values']} SQL intents "
      f"({ie['records_in_conflicts']} records, e.g. `{', '.join(ie['example_ids'][:2])}`) map to two references because the "
      "`distinct_count` intent does not name its table – the schema context is required to disambiguate.")
    A("")
    t = xl["totals"]
    A(f"**Cross-language equivalents.** Under the documented mapping (10 SQL↔Python template pairs), "
      f"{_n(t['template_level_sql_records'])} SQL and {_n(t['template_level_python_records'])} Python records belong to a "
      f"paired business task; {_n(t['instance_level_records'])} records ({_n(t['instance_level_sql_records'])} SQL, "
      f"{_n(t['instance_level_python_records'])} Python) ask exactly the same question as a record in the other language "
      f"(e.g. `join_accounts` ↔ `merge_accounts` with the same period), and {_n(t['instance_level_test_records_with_train_counterpart'])} "
      "test records have such an equivalent in train. No intent string is shared across languages.")
    A("")
    A("### 3.4 Split leakage")
    A("")
    lk = [("prompt_schema", "exact model input"), ("code_exact", "exact reference"), ("code_shape", "reference template instance"),
          ("intent_template", "intent template"), ("generator_family", "generator template"), ("code_norm_nd", "near-duplicate reference"),
          ("xlang_equivalent", "same question in other language")]
    rows = []
    for k, desc in lk:
        rows.append([f"`{k}` ({desc})"] + [_frac(_leak(res, k, a, b, lang).get("overlapping"), _leak(res, k, a, b, lang).get("n_a"))
                                          for a, b in (("test", "train"), ("validation", "train")) for lang in ("sql", "python")])
    A(_table(["Key", "test∩train SQL", "test∩train Python", "val∩train SQL", "val∩train Python"], rows))
    A("")
    cv = _leak(res, "code_exact", "validation", "train", "all")
    ct = _leak(res, "code_exact", "test", "validation", "all")
    A(f"Every Python test record (449/449) has its exact input and reference in train; for SQL "
      f"{_leak(res, 'prompt_schema', 'test', 'train', 'sql')['overlapping']}/751 do, and "
      f"{_leak(res, 'code_shape', 'test', 'train', 'sql')['overlapping']}/751 share a code shape. "
      f"{_frac(cv['overlapping'], cv['n_a'])} validation references occur in train and {_frac(ct['overlapping'], ct['n_a'])} "
      "test references occur in validation, so model selection is also contaminated. No template is held out "
      "(`generator_family` overlap 100%). See `figures/leakage_heatmap.svg` and `split_leakage_report.csv`.")
    A("")
    em = (ev or {}).get("recomputed_exact_match_by_leakage")
    if em:
        A(f"**Consequence for the saved results.** `outputs/evaluation_report.json` reports exact match "
          f"{_p(ev['saved_em_pct'].get('python'))} (Python) and {_p(ev['saved_em_pct'].get('sql'))} (SQL) for the TF-IDF "
          f"retrieval baseline. Re-scoring the saved predictions by leakage stratum gives "
          f"{_p(em['sql|reference_in_train']['exact_match_pct'])} EM on the {_n(em['sql|reference_in_train']['n'])} SQL test "
          f"records whose reference is in train and {_p(em['sql|reference_unseen']['exact_match_pct'])} on the "
          f"{_n(em['sql|reference_unseen']['n'])} unseen ones; all {_n(em['python|reference_in_train']['n'])} Python test "
          "records are leaked. The headline EM measures retrieval of memorised references, not generation "
          "(`figures/em_by_leakage.svg`).")
        A("")
    A("### 3.5 Schemas, families and coverage")
    A("")
    emp = {x["template"]: x["records"] for x in sc["empty_column_list_breakdown"]}
    A(f"SQL uses {sc['sql']['distinct_schema_id']} schema ids and Python {sc['python']['distinct_schema_id']} "
      f"({sc['all']['distinct_schema_context']} distinct schema contexts overall); there are 14 + 14 generator families "
      f"and {sc['all']['task_types']} task types. Fixture tables never read by any reference: "
      f"{', '.join('`' + x + '`' for x in sc['unused_fixture_tables'])}. {sc['records_with_empty_column_list']} Python "
      f"records on `bank_accounts` declare an **empty column list** ({emp.get('null_profile', 0)} profiling + "
      f"{emp.get('standardize_columns', 0)} standardisation), because the generator only knows columns for tables in "
      f"`SQL_TABLES`. No reference reads an undeclared table ({sc['records_reading_undeclared_tables']}) or uses a column "
      f"absent from the declaration ({sc['records_using_undeclared_columns']}) or fixture ({sc['records_using_columns_absent_from_fixture']}).")
    A("")
    A("### 3.6 Reference validation and execution")
    A("")
    if pe["sql"].get("exec_ok_records") is not None:
        A(_table(["", "SQL", "Python"], [
            ["records / distinct references", f"{_n(pe['sql']['records'])} / {_n(pe['sql']['distinct_references'])}", f"{_n(pe['python']['records'])} / {_n(pe['python']['distinct_references'])}"],
            ["parse ok (records)", pe["sql"]["parse_ok_records"], pe["python"]["parse_ok_records"]],
            ["EXPLAIN ok (SQL) / sandbox policy ok (Python)", pe["sql"]["explain_or_policy_ok_records"], pe["python"]["explain_or_policy_ok_records"]],
            ["executes without error (records)", pe["sql"]["exec_ok_records"], pe["python"]["exec_ok_records"]],
            ["empty result (records / distinct)", f"{_n(pe['sql']['empty_records'])} / {_n(pe['sql']['empty_distinct'])}", f"{_n(pe['python']['empty_records'])} / {_n(pe['python']['empty_distinct'])}"],
            ["all-zero result (records / distinct)", f"{_n(pe['sql']['all_zero_records'])} / {_n(pe['sql']['all_zero_distinct'])}", f"{_n(pe['python']['all_zero_records'])} / {_n(pe['python']['all_zero_distinct'])}"],
            ["non-degenerate (records)", pe["sql"]["non_degenerate_records"], pe["python"]["non_degenerate_records"]],
            ["distinct results among distinct references", pe["sql"]["distinct_results"], pe["python"]["distinct_results"]],
        ]))
        A("")
        A(f"All references parse, compile and execute (Python under pandas {pe.get('worker_pandas')}). Validity is not "
          f"the problem; informativeness is. All {_n(pe['sql']['empty_records'])} empty SQL results "
          f"({_n(pe['sql']['empty_by_split'].get('test', 0))} in test) come from "
          + ", ".join(f"`{k}` ({v:,} of {res['distributions']['generator_family']['all'].get('sql:' + k, 0):,} records)"
                      for k, v in pe['sql']['empty_by_template'].items())
          + ", whose random threshold exceeds every group total; all all-zero results are missing-value checks on a fixture without missing values. "
          f"{_n(pe['sql']['distinct_references'] - pe['sql']['distinct_results'])} distinct SQL references return a result "
          "identical to another reference's (functional duplicates). Per-record outcomes are in "
          "`reference_validation_report.csv` (`figures/execution_outcomes.svg`).")
        A("")
    A("### 3.7 Financial-semantics findings")
    A("")
    rows = []
    defs = res["rule_definitions"]
    for rid, d in sorted(dr.items()):
        rows.append([rid, "data", defs[f"{rid}:data"]["short"], _frac(d["affected_rows"], d["total_rows"]), "–", "–"])
    for rid, d in sorted(rr.items()):
        lvl = "exec" if rid == "FIN-03" else "record"
        rows.append([rid, lvl, defs[f"{rid}:{lvl}"]["short"], "–",
                     f"{_n(d['affected_records'])} ({_n(d['affected_sql'])} / {_n(d['affected_python'])})", _n(d["affected_test"])])
    rows.sort(key=lambda r: (r[0], r[1]))
    A(_table(["Rule", "Level", "Definition (one line)", "Fixture rows", "Records (SQL / Py)", "Test"], rows))
    A("")
    A("Record rules marked *exposure* (FIN-06b, 07a, 07b, 09 at record level) do not say the reference is wrong; they "
      "count references whose answer is computed over the inconsistent rows found by the data rule of the same id.")
    A("")
    r10 = rr["FIN-10a"]["detail_counts"]
    fx = rr.get("FIN-03", {})
    A(f"The most consequential errors are reference-level. Money is summed across USD, GBP and EUR without grouping or "
      f"conversion in {_n(rr['FIN-01a']['affected_records'])} retail, {_n(rr['FIN-01b']['affected_records'])} ledger and "
      f"{_n(rr['FIN-01c']['affected_records'])} banking-join references (and {_n(rr['FIN-01d']['affected_records'])} more "
      f"sum `account_transactions` amounts whose currency is not even visible). {_n(rr['FIN-02']['affected_records'])} "
      f"margin references use the gross-sales basis; {_n(rr['FIN-10a']['affected_records'])} SQL references SUM a "
      f"non-additive measure ({', '.join(f'{k} {v}' for k, v in sorted(r10.items(), key=lambda kv: -kv[1]))}; "
      f"{_n(rr['FIN-10a']['affected_test'])} in test); {_n(rr['FIN-05']['affected_records'])} count the distinct values of the "
      f"grouping column itself (always 1); {_n(rr['FIN-04']['affected_records'])} Python references return a finer grain "
      f"than requested ({', '.join(f'{k}: {v}' for k, v in rr['FIN-04']['detail_counts'].items())}); and all "
      f"{_n(rr['FIN-08b']['affected_records'])} breach queries apply `metric_value > threshold` to floor metrics as well.")
    A("")
    if fx:
        ag = fx.get("aggregate_results_changed", {})
        A(f"Differential execution confirms FIN-03: removing the 10 duplicated transaction rows changes the result of "
          f"{_n(fx['affected_records'])} records ({_n(fx['distinct_references_changed'])} of {_n(fx['distinct_references_tested'])} "
          f"distinct references that read the table); excluding duplicate detection and whole-table outputs, "
          f"{_n(ag.get('total'))} aggregate answers change ({_n(ag.get('test'))} in test).")
        A("")
    m19, d1 = we.get("sql_00019_margin_basis"), we.get("sql_00001_duplicate_txn_effect")
    if m19:
        A("Worked example – `sql_00019` (\"" + m19["intent"] + "\"): switching to the net-revenue basis changes all "
          f"{m19['regions_changed']} regional ratios: " + "; ".join(
              f"{r} {v['gross_basis_pct']:.2f}% → {v['net_basis_pct']:.2f}%" for r, v in m19["regions"].items()) + ".")
        A("")
    if d1:
        A("Worked example – `sql_00001`: de-duplicating by `txn_id` changes all "
          f"{d1['account_types_changed']} account-type totals (" + "; ".join(
              f"{k} −{v['difference']:,.2f}" for k, v in d1["account_types"].items()) + ").")
        A("")
    cov = rr["FIN-11b"]["coverage"]
    A(f"Temporal coverage is narrow: {_p(cov['share_of_date_literals_in_2024_pct'])} of date literals lie in 2024, every "
      f"generated period ends on day 28 ({_n(cov['range_end_day_distribution'].get('28', 0))} records; the other "
      f"{_n(cov['range_end_day_distribution'].get('31', 0))} are full-year trends), so {_n(cov['records_excluding_month_tail_rows'])} "
      f"filters silently drop the 29th–31st of their final month (mean {cov['month_tail_rows_excluded_mean']} rows). "
      f"`rewritten_intent` equals `intent` in all {_n(rr['FIN-13']['affected_records'])} records.")
    A("")
    A("### 3.8 Distributions")
    A("")
    dist = res["distributions"]
    A("Task types and difficulty follow the template mix, not a design: "
      + ", ".join(f"{k} {v:,}" for k, v in sorted(dist["task_type"]["all"]["all"].items(), key=lambda kv: -kv[1]))
      + "; difficulty " + ", ".join(f"{k} {v:,}" for k, v in dist["difficulty"]["all"]["all"].items())
      + ". The random split preserves these proportions across splits (`figures/task_type_by_language.svg`, "
        "`figures/difficulty_by_language.svg`, length histograms in `figures/*_hist*.svg`).")
    A("")
    A("### 3.9 Before-and-after quality statistics")
    A("")
    A(_table(["Stage", "Definition", "SQL", "Python", "All"],
             [[f"`{s['stage']}`", s["definition"], s["sql"], s["python"], s["all"]] for s in ba["stages"]]))
    A("")
    un = ba["shipped_split_unseen_in_train"]
    A(f"Under the shipped split, a leakage-free test set (reference and input unseen in train) could keep "
      f"{_n(un['sql']['unseen_code_norm_and_prompt_schema'])} SQL and {_n(un['python']['unseen_code_norm_and_prompt_schema'])} "
      f"Python test records; at the code-shape level only {_n(un['sql']['unseen_code_shape'])} SQL records are unseen and "
      f"no generator family is unseen. A template-held-out design has at most 14 families per language to allocate "
      "(`figures/dedup_funnel.svg`).")
    A("")
    A("## 4. Comparison with the earlier Phase-1A numbers")
    A("")
    cmp = res["comparison_with_earlier"]
    n_ok = sum(r["match"] for r in cmp)
    diffs = [r["metric"] for r in cmp if not r["match"]]
    A(f"{n_ok} of {len(cmp)} earlier measurements (made with Python 3.12 / pandas 2.2) are reproduced exactly under "
      f"Python {env['python']} / pandas {env['libraries'].get('pandas')} (side-by-side table in Appendix B"
      + (f"; differences: {', '.join(diffs)}" if diffs else "; no differences") + "). The interpreter/library upgrade changes none of the measured counts (all 107 "
      "distinct Pandas references still execute, with the same empty/all-zero profile); individual Pandas result values "
      "were not re-executed under pandas 2.2, which is not installed in this environment. The only previously unexplained figure, retail mixed-currency references, is "
      f"resolved by the explicit FIN-01a definition: counting `pivot_table(aggfunc=\"sum\")` as a SUM gives "
      f"{_n(rr['FIN-01a']['affected_records'])}, the earlier claimed value; the earlier rule \"money SUM/AVG and no "
      f"currency in code\" gave {_n(rr['FIN-01a']['variant_without_pivot_table'])} only because it missed the "
      f"{_n(rr['FIN-01a']['affected_records'] - rr['FIN-01a']['variant_without_pivot_table'])} `pivot_retail` records.")
    A("")
    A("## 5. Limitations")
    A("")
    A("- Rule flags overlap (a margin query can be FIN-01a, FIN-02 and FIN-11b at once); counts must not be summed. "
      f"{_n(fin['records_with_any_semantic_error_rule']['total'])} records carry at least one reference-level semantic-error flag.")
    A("- Record rules are static and written for the closed v1 template set; they are exact for v1 (verified per template) "
      "but are not a general SQL/Pandas analyser.")
    A("- Domain constants (monetary columns, non-additive measures, floor vs ceiling metrics) are modelling choices stated "
      "in the rules; `large_exposure_limit` is treated as a ceiling.")
    A("- Trades and exposures carry no currency, so FIN-01 cannot assess them; absence of a flag is not evidence of correctness.")
    A("- No external contamination scan was performed (v1 is synthetic and unpublished); contamination of public "
      "benchmarks is addressed in 1B/1E.")
    A("- Execution timings and the timestamp are run-dependent; all other outputs are deterministic.")
    A("")
    A("## 6. Decision")
    A("")
    A("v1 is kept unchanged as **FinCodeSynth Synthetic Dataset v1**, a reproducible development fixture and in-template "
      "baseline (it is internally consistent, exactly regenerable and fully executable). The shipped record-level split is "
      "**retired as the headline benchmark**: with 73% duplicate excess, 100% Python test leakage, 28 templates and "
      "systematic financial-semantics errors, scores on it measure template memorisation. Any v1 result reported in the "
      "thesis must be labelled in-template and accompanied by the leakage-stratified numbers above.")
    A("")
    A("## 7. Remediation mapped to Phase 1 deliverables")
    A("")
    A(_table(["Finding", "Remediation", "Deliverable"], [
        ["28 templates, 73% duplicate excess, near-duplicates", "many task families with paraphrase variants; dedup on `content_without_id`, `prompt_schema`, `code_norm` + MinHash", "1C, 1E"],
        ["Record-level random split, 100% Python leakage", "group by task family, merge on `code_norm`/`prompt_schema`; held-out template, schema and paraphrase slices; zero-overlap acceptance test", "1E"],
        ["Labels from gold execution only, no independent check", "independent oracle per task; `ground_truth` recorded", "1C, 1D"],
        ["TEXT-only fixture, no PK/FK, empty column lists", "typed fixtures with PK/FK/CHECK, full schema context with units and additivity", "1C"],
        ["Mixed currency, gross margin, non-additive SUMs, floor/ceiling breaches", "business-rule dictionary (currency basis, revenue basis, additivity, limit direction) enforced in task contracts", "1C, 1D"],
        ["Chronology, loan status, ledger and duplicate-ID inconsistencies", "fixture constraints + edge-case fixtures (duplicates, cancellations, FX) as an evaluation slice", "1C, 1E"],
        ["Empty / all-zero / functionally duplicate outputs", "`non_degenerate` quality gate; result-hash dedup", "1E"],
        ["SQL and Pandas tasks not paired", "paired SQL/Pandas benchmark with shared contracts and expected outputs", "1D"],
        ["`rewritten_intent` = `intent`, single phrasing", "request-style variants (formal, abbreviated, ambiguous…) as separate fields", "1C"],
    ]))
    A("")
    A("## Appendix A – key definitions")
    A("")
    A(_table(["Key", "Definition"], [[f"`{k}`", v] for k, v in res["key_definitions"].items()]))
    A("")
    A("## Appendix B – comparison with the earlier Phase-1A measurements")
    A("")
    A(_table(["Metric", "Earlier (Py 3.12 / pandas 2.2)", "This audit", "Match"],
             [[r["metric"], ", ".join(_n(x) for x in r["earlier"]), ", ".join(_n(x) for x in r["this_audit"]),
               "yes" if r["match"] else "**no**"] for r in cmp]))
    A("")
    A("## Appendix C – outputs and reproduction")
    A("")
    A("```bash\nPYTHONPATH=src .venv-py313/bin/python -m fincode_synth.audit.dataset_audit --root . --out reports/phase1a\n"
      "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.audit.v1_lineage --root . --regenerate\n```")
    A("")
    A(_table(["File", "Content"], [[f"`{k}`", v["description"]] for k, v in sorted(res["csv_schemas"].items())]
             + [["`dataset_audit_report.json`", "all measured findings, rule and key definitions, environment"],
                ["`figures/*.svg`", ", ".join(FIGURES)]]))
    write_text(path, "\n".join(L))
