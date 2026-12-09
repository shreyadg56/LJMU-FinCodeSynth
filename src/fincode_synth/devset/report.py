"""Markdown outputs of the v1 curation, rendered **from the written files** (Phase 1B §3).

:func:`render_corrections` and :func:`render_report` receive the ``{repo-relative path: text}``
mapping produced by :func:`fincode_synth.devset.curate.render_outputs` – exactly the bytes that
are written – and compute every number they print from those CSV/JSON/JSONL texts. Nothing is
typed by hand, so the report cannot drift from the data.
"""
from __future__ import annotations

import csv
import difflib
import io
import json
from collections import Counter
from typing import Any, Iterable, Mapping, Sequence

from fincode_synth.audit import dataset_audit as A
from fincode_synth.audit import financial_rules as FR
from fincode_synth.audit.code_facts import facts

__all__ = ["render_corrections", "render_report"]

D = "data/dev/v1_curated"
RP = "reports/phase1b/v1_curation"
LANGS = ("sql", "python")
DECISIONS = ("KEEP", "REPAIR", "QUARANTINE")


# =============================================================================== helpers
def _csv(texts: Mapping[str, str], rel: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(texts[rel])))


def _jsonl(texts: Mapping[str, str], rel: str) -> list[dict[str, Any]]:
    return [json.loads(x) for x in texts[rel].splitlines() if x.strip()]


def _json(texts: Mapping[str, str], rel: str) -> Any:
    return json.loads(texts[rel])


def _n(v: Any) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return str(v)


def _pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f}%" if b else "–"


def _table(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    for r in rows:
        out.append("| " + " | ".join(_n(x).replace("|", "\\|").replace("\n", " ") for x in r) + " |")
    return "\n".join(out)


def _code(text: str, lang: str) -> str:
    return f"```{lang}\n{text}\n```"


def _lang(language: str) -> str:
    return "sql" if language == "sql" else "python"


def _diff(before: str, after: str) -> str:
    lines = difflib.unified_diff(before.splitlines(), after.splitlines(), "before", "after", lineterm="", n=1)
    return "```diff\n" + "\n".join(lines) + "\n```"


def _rows_table(columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """Result rows shown verbatim (``str`` of each value; no rounding or thousands separators)."""
    if not rows:
        return "_(0 rows)_"
    return _table(columns, [["" if v is None else str(v) for v in r] for r in rows])


def _checks(checks: Mapping[str, Any]) -> str:
    rows = [[k, json.dumps(v, ensure_ascii=False) if not isinstance(v, (bool, int, float, str)) else v]
            for k, v in sorted(checks.items())]
    return _table(("check", "result"), rows)


def _ctx(texts: Mapping[str, str]) -> dict[str, Any]:
    dev = _jsonl(texts, f"{D}/dev_records.jsonl")
    qua = _jsonl(texts, f"{D}/quarantine.jsonl")
    log = _csv(texts, f"{RP}/curation_log.csv")
    return {
        "dev": dev, "quarantine": qua, "log": log,
        "log_by_group": {r["group_id"]: r for r in log},
        "rec_by_group": {r["curation"]["group_id"]: r for r in dev + qua},
        "lineage": _csv(texts, f"{D}/lineage_map.csv"),
        "evidence": _json(texts, f"{RP}/corrections_evidence.json"),
        "summary": _json(texts, f"{RP}/curation_summary.json"),
        "counts": _csv(texts, f"{RP}/before_after_counts.csv"),
        "diversity": _csv(texts, f"{RP}/diversity.csv"),
        "business": _csv(texts, f"{D}/business_tasks.csv"),
        "index": _csv(texts, f"{RP}/audit_bundle/record_index.csv"),
        "dups": _csv(texts, f"{RP}/audit_bundle/duplicate_counts.csv"),
        "fixture": _csv(texts, f"{RP}/audit_bundle/fixture_columns.csv"),
        "findings": _csv(texts, f"{RP}/audit_bundle/record_findings.csv"),
        "queue": _csv(texts, f"{RP}/audit_bundle/review_queue.csv"),
        "bundle_schema": _json(texts, f"{RP}/audit_bundle/bundle_schema.json"),
    }


# ============================================================ representative corrections
def _example_head(n: int, title: str, log: Mapping[str, str], rec: Mapping[str, Any]) -> list[str]:
    spl = ", ".join(f"{s} {log[f'n_{s}']}" for s in A.SPLITS)
    return [
        f"## {n}. {title}",
        "",
        _table(("field", "value"), [
            ("representative record", f"`{log['representative_id']}` ({log['n_records']} v1 records in group "
                                      f"`{log['group_id']}`: {spl})"),
            ("generator template", f"`{log['generator_family']}`"),
            ("task type / schema", f"{log['task_type']} / {log['schema_id']}"),
            ("business task", f"`{log['business_task_id']}`"),
            ("intent", rec["intent"]),
            ("flags", log["findings"] or "–"),
            ("decision", f"**{log['decision']}** ({log['reason_codes']})"),
        ]),
        "",
        f"**Rationale (curation_log.csv).** {log['rationale']}",
        "",
    ]


def _result_md(res: Mapping[str, Any] | None, label: str, note: str = "") -> list[str]:
    if res is None:
        return [f"{label}: _did not execute_", ""]
    shown = f", first {len(res['rows'])} shown" if len(res["rows"]) < res["n_rows"] else ""
    note = f" – {note}" if note else ""
    if not res["rows"]:
        return [f"{label} (0 rows){note}.", ""]
    return [f"{label} ({res['n_rows']} rows{shown}){note}:", "", _rows_table(res["columns"], res["rows"]), ""]


def _side_by_side(a: Mapping[str, Any], b: Mapping[str, Any] | None, la: str, lb: str) -> str:
    """Join two results on their first column (value columns side by side)."""
    bm = {str(r[0]): r[1:] for r in (b or {}).get("rows", [])}
    head = [a["columns"][0]] + [f"{c} ({la})" for c in a["columns"][1:]] + [f"{c} ({lb})" for c in a["columns"][1:]]
    rows = [[r[0]] + list(r[1:]) + list(bm.get(str(r[0]), [None] * (len(r) - 1))) for r in a["rows"]]
    return _rows_table(head, rows)


def render_corrections(texts: Mapping[str, str]) -> str:
    """``representative_corrections.md``: one worked example per kind of decision."""
    x = _ctx(texts)
    ev, logs, recs = x["evidence"], x["log_by_group"], x["rec_by_group"]
    out = ["# Representative corrections – v1 development set (Phase 1B §3)", "",
           "Generated by `python -m fincode_synth.devset.curate` from `curation_log.csv`, `data/dev/v1_curated/"
           "{dev_records,quarantine}.jsonl`, `lineage_map.csv` and `corrections_evidence.json`. Each example is the group "
           "with the lowest representative id (corpus order) among those with that decision; results are executions on the "
           "v1 fixture (SQL: `run_sql`, read-only; Python: `PythonSandbox`, mode `v1_files`).", ""]
    n = 0

    def head(key: str, title: str) -> tuple[Mapping[str, str], Mapping[str, Any]]:
        nonlocal n
        n += 1
        g = ev[key]["group_id"]
        out.extend(_example_head(n, title, logs[g], recs[g]))
        return logs[g], recs[g]

    if "metadata" in ev:
        log, rec = head("metadata", "Empty column metadata repaired (REPAIR_SCHEMA_METADATA)")
        rp = rec["curation"]["repairs"][0]
        out += ["**Before** (`schema_context`):", "", _code(json.dumps(rec["curation"]["original"]["schema_context"]), "json"), "",
                "**After** (`schema_context`, columns copied verbatim from the fixture CSV header):", "",
                _code(json.dumps(rec["schema_context"]), "json"), "", "**Verification.**", "", _checks(rp["checks"]), ""]
        out += _result_md(ev["metadata"]["shipped"], "Result of the unchanged reference")
        meta = [r for r in x["log"] if "REPAIR_SCHEMA_METADATA" in r["reason_codes"].split(";")]
        out += [f"All metadata repairs ({len(meta)} groups covering {sum(int(r['n_records']) for r in meta)} v1 records; "
                "the code of these records is unchanged):", "",
                _table(("group", "template", "records", "decision", "reason codes"),
                       [(r["group_id"], r["generator_family"], int(r["n_records"]), r["decision"], r["reason_codes"]) for r in meta]),
                ""]
    if "grain" in ev:
        log, rec = head("grain", "Output grain repaired (REPAIR_OUTPUT_GRAIN)")
        rp = rec["curation"]["repairs"][0]
        out += ["**Correction** (only the `groupby` key argument changes):", "",
                _diff(rec["curation"]["original"]["code"], rec["code"]), "", "**Verification.**", "", _checks(rp["checks"]), ""]
        out += _result_md(ev["grain"]["shipped"], "Original result")
        out += _result_md(ev["grain"].get("repaired"), "Repaired result")
    if "grain_proposed" in ev:
        log, rec = head("grain_proposed", "Verified grain repair not applied because the group is quarantined")
        pr = next(p for p in rec["curation"]["proposed_repairs"] if p["reason_code"] == "REPAIR_OUTPUT_GRAIN")
        cp = pr["checks"].get("xlang_counterpart", "")
        out += ["**Proposed correction** (stored in `quarantine.jsonl` → `curation.proposed_repairs`):", "",
                _diff(rec["code"], pr["proposed_value"]), "", "**Verification of the proposal.**", "", _checks(pr["checks"]), ""]
        out += _result_md(ev["grain_proposed"].get("repaired"), "Result of the proposed correction")
        if cp:
            out += [f"The proposed result equals the documented SQL counterpart `{cp.split(':')[1]}` (pair "
                    f"`{cp.split(':')[0]}`, same period) at 2 dp: {_n(pr['checks'].get('check_equals_sql_counterpart_2dp'))}. "
                    "Both still add amounts in three currencies, so the group stays quarantined.", ""]
    if "margin" in ev:
        log, rec = head("margin", "Ambiguous margin formula quarantined (QUARANTINE_GROSS_MARGIN)")
        pr = next(p for p in rec["curation"]["proposed_repairs"] if p["reason_code"] == "QUARANTINE_GROSS_MARGIN")
        gv = pr["checks"].get("gross_vs_net_pct_by_group", {})
        out += ["**Reference:**", "", _code(rec["code"], _lang(rec["language"])), "",
                "**Net-revenue-basis variant (executed as evidence, not applied):**", "",
                _code(pr["proposed_value"], _lang(rec["language"])), "",
                _table(("group", "gross-sales basis %", "net-sales basis %", "difference pp"),
                       [(k, v[0], v[1], round(v[1] - v[0], 2)) for k, v in gv.items()]), ""]
    if "mixed_currency" in ev:
        log, rec = head("mixed_currency", "Mixed-currency aggregation quarantined (QUARANTINE_MIXED_CURRENCY)")
        e = ev["mixed_currency"]
        out += ["**Reference:**", "", _code(rec["code"], "sql"), ""]
        out += _result_md(e["shipped"], "Result", "each total adds EUR, GBP and USD amounts")
        out += ["**Candidate 'fix' (executed as evidence, not applied)** – `currency` added to the grouping:", "",
                _code(e["variant_code"] or "", "sql"), ""]
        out += _result_md(e["variant"], "Variant result")
        if e["variant"]:
            out += [f"The variant returns {e['variant']['n_rows']} rows instead of {e['shipped']['n_rows']}: the output grain "
                    "is no longer the one the intent requests, so it is not a repair.", ""]
    if "txn_duplication" in ev:
        log, rec = head("txn_duplication", "Result changed by duplicated transactions quarantined (QUARANTINE_TXN_DUPLICATION)")
        e = ev["txn_duplication"]
        out += ["**Reference:**", "", _code(rec["code"], "sql"), "",
                "Differential execution (Phase 1A FIN-03): shipped fixture vs. a copy without the rows whose `txn_id` "
                "already occurred:", "", _side_by_side(e["shipped"], e["deduplicated"], "shipped", "de-duplicated"), ""]
    if "duplication_subject" in ev:
        log, rec = head("duplication_subject", "Duplication is the task's subject – retained with a caveat (KEEP_FIXTURE_CAVEAT)")
        e = ev["duplication_subject"]
        out += ["**Reference:**", "", _code(rec["code"], _lang(rec["language"])), ""]
        out += _result_md(e["shipped"], "Shipped fixture", "the duplicated `txn_id` rows")
        out += _result_md(e["deduplicated"], "De-duplicated fixture")
        out += ["The reference is correct; its expected output exists because of the fixture defect, which is recorded "
                "as a caveat rather than repaired (the v1 fixture is frozen).", ""]
    if "trivial_count" in ev:
        log, rec = head("trivial_count", "Degenerate count quarantined (QUARANTINE_TRIVIAL_GROUP_COUNT)")
        out += ["**Reference:**", "", _code(rec["code"], "sql"), ""]
        out += _result_md(ev["trivial_count"]["shipped"], "Result", "1 in every group by construction")
    if "non_additive" in ev:
        log, rec = head("non_additive", "Total of a non-additive measure quarantined (QUARANTINE_NON_ADDITIVE_SUM)")
        out += ["**Reference:**", "", _code(rec["code"], "sql"), ""]
        out += _result_md(ev["non_additive"]["shipped"], "Result", "sums of regulatory ratios and limits have no business meaning")
    if "largest_duplicate_group" in ev:
        log, rec = head("largest_duplicate_group", "Exact duplicates removed with lineage (DROP_DUPLICATE)")
        g = ev["largest_duplicate_group"]["group_id"]
        removed = [r for r in x["lineage"] if r["group_id"] == g]
        sp = Counter(r["removed_split"] for r in removed)
        out += [f"{len(removed)} removed ids map to `{log['representative_id']}` in `lineage_map.csv` (removed from "
                + ", ".join(f"{s} {sp.get(s, 0)}" for s in A.SPLITS) + "); first five: "
                + ", ".join(f"`{r['removed_id']}`" for r in removed[:5]) + ". The representative's "
                f"`curation.representative_of` is {rec['curation']['representative_of']}.", ""]
    return "\n".join(out).rstrip() + "\n"


# ============================================================================== report
def _count_table(x: Mapping[str, Any], dimension: str, label: str, values: Sequence[str] | None = None) -> str:
    rows = [r for r in x["counts"] if r["dimension"] == dimension and (values is None or r["value"] in values)]
    return _table((label, "before", "duplicates removed", "after dedup", "quarantined", "accepted", "of which repaired"),
                  [(r["value"].replace("|", " / "), int(r["before"]), int(r["removed_duplicates"]), int(r["after_dedup"]),
                    int(r["quarantined"]), int(r["after_quarantine"]), int(r["repaired"])) for r in rows])


def _money_on_currency_tables(rec: Mapping[str, Any]) -> tuple[bool, bool]:
    """(the reference applies SUM/AVG to a money column of a table whose amounts carry a currency
    – Phase 1A ``financial_rules._money_aggregated`` –, the code mentions ``currency``)."""
    f = facts(rec["code"], rec["language"])
    tables = set(f.tables) & (set(FR.CURRENCY_TABLES) | {"account_transactions"})
    return any(FR._money_aggregated(f, t) for t in tables), f.mentions_currency


def render_report(texts: Mapping[str, str]) -> str:
    """``V1_Curation_Report.md`` – every number computed from the output files."""
    x = _ctx(texts)
    s, log, dev, qua = x["summary"], x["log"], x["dev"], x["quarantine"]
    recs = s["records"]
    out: list[str] = []
    w = out.append

    w("# FinCodeSynth Synthetic Dataset v1 – curation as a development asset (Phase 1B §3)")
    w("")
    w("Generated by `PYTHONPATH=src python -m fincode_synth.devset.curate --root .` from the files it writes; every number "
      "below is computed from those files. Method and decision rules: `docs/phase1b/V1_CURATION.md`. The curated set is a "
      "**development asset, not a benchmark**: it keeps each record's v1 split label (`v1_split`) for reference only.")
    w("")
    w("## 1. Summary")
    w("")
    w(_table(("stage", "SQL", "Python", "all"), [
        ("v1 records", s["by_language"]["before"]["sql"], s["by_language"]["before"]["python"], recs["before"]),
        ("exact duplicates removed (lineage_map.csv)", s["by_language"]["before"]["sql"] - s["by_language"]["after_dedup"]["sql"],
         s["by_language"]["before"]["python"] - s["by_language"]["after_dedup"]["python"], recs["removed_duplicates"]),
        ("after de-duplication (one representative per group)", s["by_language"]["after_dedup"]["sql"],
         s["by_language"]["after_dedup"]["python"], recs["after_dedup"]),
        ("quarantined (quarantine.jsonl)", s["by_language"]["quarantined"]["sql"], s["by_language"]["quarantined"]["python"], recs["quarantined"]),
        ("**accepted (dev_records.jsonl)**", s["by_language"]["accepted"]["sql"], s["by_language"]["accepted"]["python"], recs["accepted"]),
        ("… of which repaired", s["by_language"]["repaired"]["sql"], s["by_language"]["repaired"]["python"], recs["repaired"]),
    ]))
    w("")
    w(f"Accounting: accepted {_n(recs['accepted'])} + removed duplicates {_n(recs['removed_duplicates'])} + quarantined "
      f"{_n(recs['quarantined'])} = {_n(recs['accepted'] + recs['removed_duplicates'] + recs['quarantined'])} "
      f"(v1: {_n(recs['before'])}). Decisions per duplicate group: "
      + ", ".join(f"{k} {_n(v)}" for k, v in s["decisions"].items()) + ".")
    w("")

    # ---------------------------------------------------------------- dedup
    w("## 2. De-duplication and lineage")
    w("")
    w(f"Group key: `{s['dedup_key']}` (canonical JSON of the record without its id; byte-exact, no case folding). "
      "Representative = lowest id; every other id is listed in `lineage_map.csv` with reason `DROP_DUPLICATE`.")
    w("")
    kc = s["key_comparison"]
    keys = list(x["bundle_schema"]["keys"])
    distinct = {(k, lang): len({r[k] for r in x["index"] if r["language"] == lang}) for k in keys for lang in LANGS}
    w(_table(("key (DESIGN.md §4)", "distinct SQL", "distinct Python", "same partition as content_without_id (SQL / Python)"),
             [(f"`{k}`", distinct[(k, "sql")], distinct[(k, "python")],
               " / ".join(_n(kc.get(f"{lang}.{k}_partition_equals_content_without_id", "–")) for lang in LANGS)
               if f"sql.{k}_partition_equals_content_without_id" in kc else "–") for k in keys]))
    w("")
    cdup = [r for r in x["dups"] if r["key"] == "content_without_id"]
    big = max(cdup, key=lambda r: int(r["size"])) if cdup else None
    w(f"* Exact-duplicate groups (size ≥ 2): {_n(len(cdup))} covering {_n(sum(int(r['size']) for r in cdup))} records; "
      f"largest: {_n(int(big['size']))} records (`{big['representative_id']}`)." if big else "* No duplicate groups.")
    w("* Groups sharing `code_norm` with different intents: " + ", ".join(
        f"{lang} {_n(kc[f'{lang}.code_norm_groups_with_different_intents'])}" for lang in LANGS)
      + "; `prompt_schema` groups mapping to more than one `code_norm`: " + ", ".join(
        f"{lang} {_n(kc[f'{lang}.prompt_schema_groups_with_different_code_norm'])}" for lang in LANGS)
      + ". Coarser grouping by `code_shape` (numbers and dates masked) merges " + ", ".join(
        f"{lang} {_n(kc[f'{lang}.code_shape_groups_with_different_intents'])}" for lang in LANGS)
      + " shapes whose members have different intents (parameter variants – different periods, metrics or thresholds – "
        "which are kept as distinct business tasks).")
    sh = s["intent_shared_across_schemas"]
    w("* Identical intents whose records have different schema contexts (the intent does not name the table, only the "
      "schema shown to the model disambiguates): " + ", ".join(
        f"{lang} {_n(sh[lang]['intents'])} intents in {_n(len(sh[lang]['groups']))} groups"
        + (f" (decisions: {', '.join(f'{k} {v}' for k, v in sh[lang]['decisions'].items())}; flags: "
           f"{', '.join(sh[lang]['flags'])})" if sh[lang]["groups"] else "") for lang in LANGS) + ".")
    w(f"* Duplicate groups whose members span more than one v1 split: {_n(s['groups_spanning_splits'])} (the representative "
      "keeps its own split label; `curation.group_splits` records the members' splits).")
    w("")
    w(_count_table(x, "split", "v1 split"))
    w("")

    # ---------------------------------------------------------------- decisions
    w("## 3. Decisions and reason codes")
    w("")
    w("One decision per duplicate group (`curation_log.csv`). A group is quarantined when any `QUARANTINE_*` code "
      "applies; otherwise it is repaired when a verified repair applies, else kept (`KEEP_*` codes keep it with a caveat). "
      "Record counts include the removed duplicates of each group.")
    w("")
    rows = []
    for code, d in s["reason_code_definitions"].items():
        if code == "DROP_DUPLICATE":
            rows.append((f"`{code}`", d["decision"], "–", _n(recs["removed_duplicates"]), "–", "–", d["definition"]))
            continue
        gs = [r for r in log if code in r["reason_codes"].split(";")]
        rows.append((f"`{code}`", d["decision"], len(gs), sum(int(r["n_records"]) for r in gs),
                     sum(1 for r in gs if r["language"] == "sql"), sum(1 for r in gs if r["language"] == "python"),
                     d["definition"]))
    w(_table(("reason code", "decision", "groups", "v1 records", "SQL groups", "Python groups", "definition"), rows))
    w("")
    if s["proposed_repairs"]:
        w("Repairs verified but not applied because the group is quarantined, and variants executed as evidence only "
          "(`quarantine.jsonl` → `curation.proposed_repairs`): "
          + ", ".join(f"{k} {_n(v)}" for k, v in s["proposed_repairs"].items()) + ".")
        w("")
    w("### Flags → decisions")
    w("")
    rule_rows = []
    all_rules = sorted({f for r in log for f in (r["findings"].split(";") + r["informational_findings"].split(";")) if f},
                       key=lambda r: (r.startswith("DEV"), r))
    titles = {}
    for r in x["findings"]:
        titles.setdefault(r["rule_id"], r["title"])
    for rule in all_rules:
        gs = [r for r in log if rule in (r["findings"].split(";") + r["informational_findings"].split(";"))]
        dec = Counter(r["decision"] for r in gs)
        rule_rows.append((rule, titles.get(rule, ""), len(gs), sum(int(r["n_records"]) for r in gs),
                          *(dec.get(d, 0) for d in DECISIONS)))
    w(_table(("flag", "title", "groups", "v1 records", "kept", "repaired", "quarantined"), rule_rows))
    w("")
    w("Flags overlap (one group can carry several), so rows must not be summed.")
    w("")

    # ---------------------------------------------------------------- repairs
    w("## 4. Repairs")
    w("")
    meta = [r for r in log if "REPAIR_SCHEMA_METADATA" in r["reason_codes"].split(";")]
    meta_recs = [r for r in dev if "REPAIR_SCHEMA_METADATA" in r["curation"]["reason_codes"]]
    w(f"* **Empty bank-account column metadata (DEV-META-01)**: {_n(s['dev_meta_01_records'])} v1 records in "
      f"{len(meta)} duplicate groups; repaired records (incl. duplicates): {_n(s['metadata_repair_records'])}. Columns "
      "filled: " + "; ".join(f"`{r['id']}` ({r['curation']['generator_family']}): "
                              + ", ".join(t["name"] + f" {len(t['columns'])}" for t in r["schema_context"]["tables"])
                              for r in meta_recs)
      + ". All verification checks pass: " + _n(all(rp["verified"] for r in meta_recs for rp in r["curation"]["repairs"])) + ".")
    grain = [r for r in dev if "REPAIR_OUTPUT_GRAIN" in r["curation"]["reason_codes"]]
    gprop = [r for r in qua if any(p["reason_code"] == "REPAIR_OUTPUT_GRAIN" for p in r["curation"]["proposed_repairs"])]
    w(f"* **Output grain (FIN-04)**: applied to {len(grain)} group(s) ("
      + ", ".join(f"`{r['id']}` {r['curation']['generator_family']}, {1 + r['curation']['representative_of']} records" for r in grain)
      + f"); verified but not applied in {len(gprop)} quarantined group(s) ("
      + ", ".join(sorted({r["curation"]["generator_family"] for r in gprop})) + "), of which "
      + _n(sum(1 for r in gprop for p in r["curation"]["proposed_repairs"]
               if p["checks"].get("check_equals_sql_counterpart_2dp") is True))
      + " also equal their documented SQL counterpart at 2 dp.")
    w("* Repaired records keep the pre-repair value in `curation.original`; all other fields – and the code of every "
      "record that is not listed as repaired – are byte-identical to v1.")
    w("")

    # ---------------------------------------------------------------- business tasks
    bt = s["business_tasks"]
    w("## 5. Business tasks and paraphrases")
    w("")
    w(f"* Business tasks (`business_tasks.csv`): {_n(bt['total'])}; with ≥ 1 accepted record: {_n(bt['with_accepted_record'])}; "
      f"signature collisions resolved by content digest: {_n(bt['signature_fallbacks'])}.")
    w(f"* Cross-language business tasks (documented SQL↔Python pair with equal parameters): {_n(bt['with_both_languages_v1'])} "
      f"in v1, {_n(bt['with_both_languages_accepted'])} with both languages accepted.")
    w(f"* Genuine paraphrases: {_n(bt['genuine_paraphrases'])}. `rewritten_intent` equals `intent` in "
      f"{_n(bt['rewritten_intent_identical'])} of {_n(recs['before'])} v1 records (FIN-13) and no task has two different "
      "intents, so paraphrase coverage requires newly written rewrites under the existing business-task IDs.")
    w("")

    # ---------------------------------------------------------------- corrections
    w("## 6. Representative corrections")
    w("")
    titles = [ln[3:] for ln in texts[f"{RP}/representative_corrections.md"].splitlines() if ln.startswith("## ")]
    w(f"`representative_corrections.md` shows {len(titles)} worked examples (record, flag, decision, corrected code or "
      "metadata or the evidence for not correcting, verification):")
    w("")
    for t in titles:
        w(f"* {t}")
    w("")

    # ---------------------------------------------------------------- diversity
    w("## 7. Diversity after cleaning")
    w("")
    div = x["diversity"]
    v1_shapes = {lang: {r["code_shape"] for r in x["index"] if r["language"] == lang} for lang in LANGS}
    rows = []
    for lang in LANGS:
        L = [r for r in log if r["language"] == lang]
        acc = [r for r in dev if r["language"] == lang]
        dv = [r for r in div if r["language"] == lang]
        rows.append((lang, f"{_n(len(acc))} / {_n(len(L))}",
                     f"{len({r['curation']['generator_family'] for r in acc})} / {len({r['generator_family'] for r in L})}",
                     f"{len({r['task_type'] for r in acc})} / {len({r['task_type'] for r in L})}",
                     f"{len({r['schema_id'] for r in acc})} / {len({r['schema_id'] for r in L})}",
                     f"{len({r['code_shape'] for r in dv})} / {len(v1_shapes[lang])}",
                     len({r['business_task_id'] for r in acc})))
    w(_table(("language", "accepted / de-duplicated records", "templates", "task types", "schemas", "code shapes",
              "business tasks"), rows))
    w("")
    w("Accepted vs. v1 counts are `after` / `before` cleaning (de-duplicated). `diversity.csv` lists every accepted "
      "language × task type × schema × code shape cell.")
    w("")
    w("### By language and task type")
    w("")
    w(_count_table(x, "language×task_type", "language / task type"))
    w("")
    w("### By language and schema")
    w("")
    w(_count_table(x, "language×schema_id", "language / schema"))
    w("")
    w("### By generator template")
    w("")
    w(_count_table(x, "generator_family", "template"))
    w("")

    # ---------------------------------------------------------------- gaps
    w("## 8. Gaps → what to author next")
    w("")
    py_log = [r for r in log if r["language"] == "python"]
    py_acc = [r for r in dev if r["language"] == "python"]
    fam_all = sorted({r["generator_family"] for r in py_log})
    fam_acc = {r["curation"]["generator_family"] for r in py_acc}
    lost = []
    for fam in fam_all:
        if fam in fam_acc:
            continue
        codes = Counter(c for r in py_log if r["generator_family"] == fam for c in r["reason_codes"].split(";"))
        lost.append(f"`{fam.split(':')[1]}` ({', '.join(k for k, _ in codes.most_common())})")
    py_tt_all = sorted({r["task_type"] for r in py_log})
    py_tt_acc = {r["task_type"] for r in py_acc}
    py_shapes = {r["code_shape"] for r in div if r["language"] == "python"}
    w(f"1. **Fresh Python workflows.** {_n(len(py_acc))} Python records are accepted, covering {len(fam_acc)} of "
      f"{len(fam_all)} v1 templates and {len(py_shapes)} distinct code shapes (v1: {len(v1_shapes['python'])}). Templates "
      f"with no accepted record: {', '.join(lost) if lost else 'none'}. Python task types with no accepted record: "
      f"{', '.join(t for t in py_tt_all if t not in py_tt_acc) or 'none'}. Author multi-step Pandas workflows (load → "
      "validate → join → reshape → aggregate) rather than more parameter variants of the surviving templates.")
    joins_v1 = sorted({j for r in dev + qua for j in (r["schema_context"].get("joins") or [])})
    join_acc = [r for r in dev if len(r["schema_context"].get("tables", [])) > 1]
    sql_join_acc = [r for r in join_acc if r["language"] == "sql"]
    acc_tables = {t for r in dev for t in facts(r["code"], r["language"]).tables}
    pairs_acc = {frozenset(facts(r["code"], r["language"]).tables) for r in join_acc}
    fks = [f"{a}.{b} → {c}.{d}" for a, b, c, d in A.IMPLIED_FKS if frozenset((a, c)) not in pairs_acc]
    fixture_tables = sorted({r["table"] for r in x["fixture"]})
    w(f"2. **SQL joins beyond account–transaction.** v1 declares {len(joins_v1)} join pattern(s) "
      f"({'; '.join(f'`{j}`' for j in joins_v1)}); accepted multi-table records: {_n(len(join_acc))} "
      f"(SQL {_n(len(sql_join_acc))}). Implied foreign keys of the fixture (Phase 1A) not exercised by any accepted "
      f"record: {'; '.join(fks)}. Fixture tables read by no accepted record: "
      f"{', '.join(t for t in fixture_tables if t not in acc_tables) or 'none'}.")
    money_acc = [r for r in dev if _money_on_currency_tables(r)[0]]
    ccy_q = [r for r in log if "QUARANTINE_MIXED_CURRENCY" in r["reason_codes"].split(";")]
    by_rule = Counter(f for r in ccy_q for f in r["findings"].split(";") if f.startswith("FIN-01"))
    w(f"3. **Currency-aware money aggregation.** {_n(len(ccy_q))} groups ({_n(sum(int(r['n_records']) for r in ccy_q))} v1 "
      "records) are quarantined for mixed currencies (" + ", ".join(f"{k} {v}" for k, v in sorted(by_rule.items()))
      + f"). Accepted records that aggregate money on currency-bearing tables: {_n(len(money_acc))}, of which "
      f"{_n(sum(1 for r in money_acc if _money_on_currency_tables(r)[1]))} handle currency explicitly. Author tasks whose "
      "intents state the currency treatment (per-currency totals, a filter on one currency, or conversion with an FX "
      "table added to the fixture).")
    margin_acc = sum(1 for r in dev if "margin" in r["code"])
    na_q = [r for r in log if "QUARANTINE_NON_ADDITIVE_SUM" in r["reason_codes"].split(";")]
    w(f"4. **Financial formulas with a stated definition.** Accepted margin tasks: {_n(margin_acc)} (all "
      f"{_n(sum(1 for r in log if 'QUARANTINE_GROSS_MARGIN' in r['reason_codes'].split(';')))} margin groups are quarantined). "
      f"Groups quarantined for totals of non-additive measures: {_n(len(na_q))}. Author margin tasks that state the "
      "revenue basis and ratio/rate tasks that ask for (exposure-)weighted averages.")
    degen = [r for r in dev if "KEEP_DEGENERATE_RESULT" in r["curation"]["reason_codes"]]
    nulls = sum(int(r["null_count"] or 0) + int(r["blank_count"] or 0) for r in x["fixture"])
    w(f"5. **Informative data-quality tasks.** {_n(len(degen))} accepted records have a degenerate expected output "
      f"(always 0 or empty) because the fixture holds {_n(nulls)} NULL/blank cells; author data-quality tasks on a fixture "
      "variant with injected missing values, and threshold tasks whose answer is non-empty.")
    w(f"6. **Paraphrases.** {_n(bt['genuine_paraphrases'])} genuine paraphrases exist; author rewrites for the "
      f"{_n(bt['with_accepted_record'])} business tasks with an accepted record and attach them to the existing "
      "`business_task_id`.")
    w("")

    # ---------------------------------------------------------------- bundle and files
    w("## 9. Audit bundle and output files")
    w("")
    bs = x["bundle_schema"]["files"]
    w(_table(("audit_bundle file", "rows", "content"), [(f"`{k}`", v["rows"], v["description"]) for k, v in bs.items()]))
    w("")
    q1 = Counter(r["priority"] for r in x["queue"])
    w("Review queue by priority: " + ", ".join(f"P{k} {_n(v)}" for k, v in sorted(q1.items())) + " entries.")
    w("")
    w(_table(("output", "rows"), [
        (f"`{D}/dev_records.jsonl`", len(dev)), (f"`{D}/quarantine.jsonl`", len(qua)),
        (f"`{D}/lineage_map.csv`", len(x["lineage"])), (f"`{D}/business_tasks.csv`", len(x["business"])),
        (f"`{RP}/curation_log.csv`", len(log)), (f"`{RP}/before_after_counts.csv`", len(x["counts"])),
        (f"`{RP}/diversity.csv`", len(div)),
    ]))
    w("")
    w("## 10. Reproducibility")
    w("")
    w("```bash\nPYTHONPATH=src .venv-py313/bin/python -m fincode_synth.devset.curate --root .          # writes all outputs\n"
      "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.devset.curate --root . --check  # exit 1 if any output differs\n"
      "PYTHONPATH=src .venv-py313/bin/python -m unittest tests.test_phase1b_devset -v\n```")
    w("")
    w("Every output except `provenance.json` (environment, git commit, input/output SHA-256, elapsed time) is byte-identical "
      "on rerun. Inputs are read only: `data/processed`, `data/splits`, `data/raw/csv`, `data/raw/finance_fixture.db`.")
    return "\n".join(out).rstrip() + "\n"
