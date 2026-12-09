"""Curate FinCodeSynth Synthetic Dataset v1 as a development asset (Phase 1B §3).

Pipeline (every step deterministic; no file is written until :func:`write_outputs`):

1. **Audit bundle** – :func:`fincode_synth.devset.audit_bundle.build_bundle` (Phase 1A code).
2. **Exact de-duplication with lineage** – group key ``content_without_id`` (canonical JSON of the
   record minus its id, DESIGN.md §4). Within a language this equals identical ``prompt_schema``
   (intent + schema context, what the model sees) *and* identical code *and* identical labels.
   No case folding is involved: identifiers, literals, currency and account codes are compared
   byte for byte. The representative is the lowest id; every other id is mapped to it in
   ``lineage_map.csv`` (reason ``DROP_DUPLICATE``).
3. **Business-task IDs** – ``bt_`` + 12 hex of SHA-256 over the task signature: generator template
   (seed-42 replay) + task parameters (``dataset_audit.task_params`` plus the COUNT DISTINCT
   column, HAVING threshold and filtered columns). Records of the documented SQL↔Python pairs
   (``dataset_audit.CROSS_LANGUAGE_PAIRS``) whose instance parameters match share one signature
   and therefore one ID. Paraphrases of a task would share its ID; v1 has none.
4. **Decision per duplicate group** – keep, repair (:mod:`fincode_synth.devset.repairs`) or
   quarantine, with reason codes (:data:`REASON_CODES`) and a rationale built from the group's
   findings. A group is quarantined when any quarantine code applies; repairs of a quarantined
   group are verified and kept as *proposed* repairs but not applied.
5. **Outputs** – ``data/dev/v1_curated/{dev_records.jsonl, quarantine.jsonl, lineage_map.csv,
   business_tasks.csv}`` and ``reports/phase1b/v1_curation/*`` (curation log, before/after
   counts, diversity, corrections, report, audit bundle; ``provenance.json`` is the only file
   with timestamps).

CLI::

    PYTHONPATH=src python -m fincode_synth.devset.curate --root .
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from fincode_synth.audit import dataset_audit as A
from fincode_synth.audit import financial_rules as FR
from fincode_synth.audit.code_facts import facts
from fincode_synth.audit.v1_lineage import family_key
from fincode_synth.common import keys as K
from fincode_synth.common.io import canonical_json, sha256_file

from . import audit_bundle as AB
from . import repairs as R

__all__ = [
    "DATA_OUT",
    "REASON_CODES",
    "REPORT_OUT",
    "Curation",
    "Group",
    "build",
    "business_task_ids",
    "main",
    "render_outputs",
    "task_signature",
    "write_outputs",
]

DATA_OUT = Path("data/dev/v1_curated")
REPORT_OUT = Path("reports/phase1b/v1_curation")
DEDUP_KEY = "content_without_id"
SPLITS = A.SPLITS
#: Templates whose subject *is* duplicated transactions (their result depends on duplicates by design).
DUPLICATION_SUBJECT_FAMILIES = ("python:deduplicate", "sql:duplicates")
CURRENCY_RULES = ("FIN-01a", "FIN-01b", "FIN-01c", "FIN-01d")
FIXTURE_DEFECT_RULES = ("FIN-06b", "FIN-07a", "FIN-07b", "FIN-09")

#: Reason codes: ``(decision, definition)``. ``KEEP_*`` codes retain a record with a caveat.
REASON_CODES: dict[str, tuple[str, str]] = {
    "DROP_DUPLICATE": ("REMOVE", "exact duplicate (same content_without_id) of its group representative, the lowest id; "
                                 "mapped to it in lineage_map.csv"),
    "KEEP": ("KEEP", "no actionable finding (informational only: FIN-11b period ends on day 28 as the intent states; "
                     "FIN-13 rewritten_intent identical to intent)"),
    "KEEP_FIXTURE_CAVEAT": ("KEEP", "the reference implements its intent; its result is exposed to a defect of the frozen "
                                    "v1 fixture (FIN-03 when duplication is the task's subject or only duplicated rows pass "
                                    "through; FIN-06b, FIN-07a, FIN-07b, FIN-09)"),
    "KEEP_LITERAL_INTENT": ("KEEP", "FIN-08b: the intent states the comparison literally and the reference implements it; "
                                    "not reusable as a breach rule for floor metrics"),
    "KEEP_DEGENERATE_RESULT": ("KEEP", "the expected output carries no information on the v1 fixture (FIN-12 always 0, "
                                       "DEV-EXEC-02 empty); exclude from execution-based checks"),
    "REPAIR_SCHEMA_METADATA": ("REPAIR", "DEV-META-01: empty column list filled from the fixture CSV header; verified"),
    "REPAIR_OUTPUT_GRAIN": ("REPAIR", "FIN-04: unrequested grouping key removed; verified by execution"),
    "QUARANTINE_MIXED_CURRENCY": ("QUARANTINE", "FIN-01a–d: money summed/averaged across currencies; the intent states no "
                                                "currency treatment, so the intended rule cannot be recovered"),
    "QUARANTINE_GROSS_MARGIN": ("QUARANTINE", "FIN-02: margin on the gross-sales basis; the intent does not state the basis"),
    "QUARANTINE_OUTPUT_GRAIN": ("QUARANTINE", "FIN-04: grain mismatch without a verified unambiguous repair"),
    "QUARANTINE_TXN_DUPLICATION": ("QUARANTINE", "FIN-03: result values change when the duplicated txn_id rows are removed; "
                                                 "repair would add de-duplication the intent does not request"),
    "QUARANTINE_TRIVIAL_GROUP_COUNT": ("QUARANTINE", "FIN-05: COUNT(DISTINCT g) GROUP BY g is 1 by construction"),
    "QUARANTINE_NON_ADDITIVE_SUM": ("QUARANTINE", "FIN-10a/b: the intent asks for a total of a non-additive measure"),
    "QUARANTINE_SCHEMA_METADATA": ("QUARANTINE", "DEV-META-01 whose metadata repair could not be verified"),
    "QUARANTINE_EXEC_ERROR": ("QUARANTINE", "DEV-EXEC-01: the reference does not execute"),
}


@dataclass
class Group:
    """One exact-duplicate group and its curation decision."""

    group_id: str
    language: str
    representative_id: str
    member_ids: list[str]
    family: str
    findings: tuple[str, ...]
    informational: tuple[str, ...]
    business_task_id: str = ""
    decision: str = ""
    reason_codes: list[str] = field(default_factory=list)
    secondary_codes: list[str] = field(default_factory=list)
    rationale: str = ""
    repairs: list[R.Repair] = field(default_factory=list)
    proposals: list[R.Repair] = field(default_factory=list)

    @property
    def removed_ids(self) -> list[str]:
        return self.member_ids[1:]

    @property
    def repaired_fields(self) -> list[str]:
        return sorted({r.field for r in self.repairs})


@dataclass
class Curation:
    bundle: AB.AuditBundle
    groups: list[Group]
    business_task: dict[str, str]
    signatures: dict[str, Any]
    signature_fallbacks: int
    evidence: dict[str, Any]

    @property
    def corpus(self) -> A.V1Corpus:
        return self.bundle.corpus

    def group_of(self) -> dict[str, Group]:
        return {i: g for g in self.groups for i in g.member_ids}


# ========================================================================= dedup groups
def exact_groups(c: A.V1Corpus) -> list[list[str]]:
    """Exact-duplicate groups (``content_without_id``; ids sorted, groups in corpus order of
    their representative)."""
    by: dict[str, list[str]] = defaultdict(list)
    for r in c.records:
        by[f"{r['language']}\x1f{c.keys[r['id']][DEDUP_KEY]}"].append(r["id"])
    order = {r["id"]: n for n, r in enumerate(c.records)}
    return sorted((sorted(v) for v in by.values()), key=lambda ids: order[ids[0]])


# ====================================================================== business tasks
_HAVING = re.compile(r"\bHAVING\b.*?>\s*(\d+(?:\.\d+)?)", re.I | re.S)


def task_signature(rec: Mapping[str, Any], template: str) -> list[Any]:
    """Business-task signature: ``["xlang", pair, instance params]`` for a documented SQL↔Python
    pair whose instance parameters are defined, else ``["v1", "<lang>:<template>", params]``."""
    lang = rec["language"]
    p = A.task_params(rec)
    f = facts(rec["code"], lang)
    p["distinct"] = next((col for fn, col in f.aggregates if fn in ("COUNT_DISTINCT", "nunique")), None)
    m = _HAVING.search(rec["code"])
    p["threshold"] = m.group(1) if m else None
    p["filter"] = list(f.filter_columns)
    p["columns"] = sorted(set(f.referenced_columns) | set(f.aggregated_sources))
    for spec in A.CROSS_LANGUAGE_PAIRS:
        if not spec["instance"] or spec[lang] != template:
            continue
        if lang == "sql" and not all(p.get(k) in allowed for k, allowed in spec["sql_where"].items()):
            continue
        return ["xlang", spec["pair"], {k: p[k] for k in spec["instance"]}]
    return ["v1", family_key(lang, template), p]


def template_pair(rec: Mapping[str, Any], template: str) -> str:
    """Name of the documented SQL↔Python pair the record's template belongs to (template level)."""
    lang = rec["language"]
    p = A.task_params(rec)
    for spec in A.CROSS_LANGUAGE_PAIRS:
        if spec[lang] == template and (lang != "sql" or all(p.get(k) in allowed for k, allowed in spec["sql_where"].items())):
            return spec["pair"]
    return ""


def business_task_ids(records: Sequence[Mapping[str, Any]], templates: Mapping[str, str]) -> tuple[dict[str, str], dict[str, Any], int]:
    """``({record id: business_task_id}, {business_task_id: signature}, fallbacks)``.

    The ID depends only on the record's content (not on order or on other records) unless two
    different contents of one language share a signature; then the content digest is appended to
    the signature of the colliding contents (``fallbacks`` counts them; 0 on v1)."""
    sig_of: dict[str, list[Any]] = {}
    contents: dict[tuple[str, str], set[str]] = defaultdict(set)
    content_of: dict[str, str] = {}
    for r in records:
        s = task_signature(r, templates[r["id"]])
        sig_of[r["id"]] = s
        content_of[r["id"]] = K.record_keys(r)[DEDUP_KEY]
        contents[(r["language"], canonical_json(s))].add(content_of[r["id"]])
    out: dict[str, str] = {}
    sigs: dict[str, Any] = {}
    fallbacks = 0
    for r in records:
        s = sig_of[r["id"]]
        if len(contents[(r["language"], canonical_json(s))]) > 1:
            s = s + [{"content": content_of[r["id"]]}]
            fallbacks += 1
        bt = "bt_" + K.digest(canonical_json(s), 12)
        out[r["id"]] = bt
        sigs[bt] = s
    return out, sigs, fallbacks


# ============================================================================ decisions
def _ccy(b: AB.AuditBundle, table: str) -> str:
    mix = FR.currency_mix(b.tables).get(table, {})
    return "/".join(sorted(mix))


def _detail(b: AB.AuditBundle, rid: str, rule: str) -> str:
    f = b.finding(rid, rule)
    return f.detail if f else ""


def _intent(rec: Mapping[str, Any]) -> str:
    return json.dumps(rec["intent"], ensure_ascii=False)


def decide(g: Group, b: AB.AuditBundle, ex: R.Executor, declared: Mapping[str, set[tuple[str, ...]]]) -> None:
    """Fill ``g.decision``, reason codes, rationale, repairs and proposals."""
    rep = b.corpus.by_id[g.representative_id]
    rid = rep["id"]
    rules = set(g.findings)
    codes: dict[str, list[str]] = defaultdict(list)
    repairs: list[R.Repair] = []
    proposals: list[R.Repair] = []

    cur = [x for x in CURRENCY_RULES if x in rules]
    if cur:
        parts = []
        for x in cur:
            if x == "FIN-01d":
                parts.append(f"FIN-01d sums/averages {_detail(b, rid, x)} of account_transactions, whose amounts are "
                             f"denominated in the owning account's currency (bank_accounts.currency: {_ccy(b, 'bank_accounts')}) "
                             "that the declared schema does not even show")
            else:
                table = {"FIN-01a": "retail_transactions", "FIN-01b": "ledger_entries", "FIN-01c": "bank_accounts"}[x]
                parts.append(f"{x} sums/averages {_detail(b, rid, x)} over {table if x != 'FIN-01c' else 'the transaction-account join'} "
                             f"rows in {_ccy(b, table)} without grouping, filtering or converting by currency")
        codes["QUARANTINE_MIXED_CURRENCY"].append(
            "; ".join(parts) + f". The intent ({_intent(rep)}) states no currency treatment: adding currency to the "
            "grouping changes the requested output grain, a single-currency filter would be arbitrary and conversion "
            "needs FX rates the fixture does not contain, so the intended business rule cannot be recovered.")
    if "FIN-02" in rules:
        ev = R.margin_basis_evidence(rep, b, ex)
        proposals.append(ev)
        moved = (f"the net-basis variant executes and moves the ratio of {ev.checks.get('groups_changed')}/"
                 f"{ev.checks.get('groups')} groups by up to {ev.checks.get('max_abs_diff_pp')} pp") if ev.checks.get("check_executes") \
            else "the net-basis variant does not execute"
        codes["QUARANTINE_GROSS_MARGIN"].append(
            "FIN-02: margin = (Σgross_sales − Σcogs) / Σgross_sales. Gross margin is conventionally measured on net "
            "revenue (net_sales = gross_sales − discount_amount), but the intent does not define the basis and the schema "
            f"exposes a column named gross_sales, so the basis is ambiguous; {moved} (evidence only, not applied).")
    if "FIN-04" in rules:
        rp = R.repair_output_grain(rep, b, ex)
        extra = ", ".join(rp.checks.get("dropped_keys", []))
        if rp.verified:
            repairs.append(rp)
            ck = rp.checks
            cp = f", and equals the SQL counterpart {ck['xlang_counterpart'].split(':')[1]} at 2 dp" \
                if ck.get("check_equals_sql_counterpart_2dp") else ""
            codes["REPAIR_OUTPUT_GRAIN"].append(
                f"FIN-04: the reference also groups by {extra}, which the intent ({_intent(rep)}) does not request; the "
                "requested grain is unambiguous, so the repair deletes the key from the groupby call (the only edit). "
                f"Verified: executes in the sandbox, FIN-04 cleared, other findings unchanged, result equals the original result "
                f"re-aggregated to the requested key ({ck['rows_before_after'][0]} → {ck['rows_before_after'][1]} rows, "
                f"measure total {ck['measure_total_before_after'][0]} unchanged){cp}.")
        else:
            failed = sorted(k for k, v in rp.checks.items() if k.startswith("check_") and v is not True)
            codes["QUARANTINE_OUTPUT_GRAIN"].append(
                f"FIN-04: the reference also groups by {extra}, not requested by the intent; the grain repair failed "
                f"verification ({', '.join(failed)}).")
            proposals.append(rp)
    if "FIN-05" in rules:
        col = _detail(b, rid, "FIN-05")
        codes["QUARANTINE_TRIVIAL_GROUP_COUNT"].append(
            f"FIN-05: COUNT(DISTINCT {col}) grouped by {col} is 1 in every group by construction; the intent asks for "
            "exactly this, so the task is degenerate and the column the author meant cannot be recovered.")
    if "FIN-10a" in rules:
        cols = _detail(b, rid, "FIN-10a")
        what = "; ".join(f"{c} = {FR.NON_ADDITIVE[c]}" for c in cols.split(",") if c in FR.NON_ADDITIVE)
        extra = " It also rounds the summed PDs to 2 dp (FIN-10b)." if "FIN-10b" in rules else ""
        codes["QUARANTINE_NON_ADDITIVE_SUM"].append(
            f"FIN-10a: the intent ({_intent(rep)}) asks for a total of a non-additive measure ({what}); an average, "
            f"weighted average or count would answer a different question than the one requested.{extra}")
    if "FIN-03" in rules:
        kind = b.fin03_kind.get(AB.exec_key(rep))
        d = _detail(b, rid, "FIN-03")
        if g.family in DUPLICATION_SUBJECT_FAMILIES:
            codes["KEEP_FIXTURE_CAVEAT"].append(
                f"FIN-03 ({d}): the task's subject is duplicated transactions, so its result depends on the 10 duplicated "
                "txn_id rows of the fixture by design.")
        elif kind == AB.FIN03_ROWS_REMOVED_ONLY:
            codes["KEEP_FIXTURE_CAVEAT"].append(
                f"FIN-03 ({d}): on the fixture copy without duplicated txn_id rows the result only loses those rows; the "
                "row-level transformation of every row is unchanged.")
        else:
            codes["QUARANTINE_TXN_DUPLICATION"].append(
                f"FIN-03 ({d}): result values change when the 10 duplicated txn_id rows are removed, so the expected "
                "output on the shipped fixture overstates the business figure; the intent does not say whether duplicated "
                "postings count, a code repair would add de-duplication the intent does not request, and the v1 fixture "
                "is frozen.")
    for x in FIXTURE_DEFECT_RULES:
        if x in rules:
            title = next(t for r_, t, _ in FR.RECORD_RULES if r_ == x)
            codes["KEEP_FIXTURE_CAVEAT"].append(
                f"{x} ({title}: {_detail(b, rid, x)}): the reference implements the intent and the defect is in the "
                "frozen fixture rows.")
    if "FIN-08b" in rules:
        codes["KEEP_LITERAL_INTENT"].append(
            f"FIN-08b: the intent ({_intent(rep)}) states the comparison literally and the reference implements it; it must "
            "not be reused as a breach rule because capital ratio, LCR and reporting completeness are floor metrics.")
    if "FIN-12" in rules:
        codes["KEEP_DEGENERATE_RESULT"].append(
            "FIN-12: missing-value check; the v1 fixture has no NULL or blank cell, so the expected output is always 0.")
    if "DEV-EXEC-02" in rules:
        codes["KEEP_DEGENERATE_RESULT"].append("DEV-EXEC-02: the reference returns 0 rows on the v1 fixture.")
    if "DEV-EXEC-01" in rules:
        codes["QUARANTINE_EXEC_ERROR"].append(f"DEV-EXEC-01: {_detail(b, rid, 'DEV-EXEC-01')}.")
    if "DEV-META-01" in rules:
        rp = R.repair_schema_metadata(rep, b, ex, declared)
        n = rp.checks.get("columns_filled", {})
        if rp.verified:
            repairs.append(rp)
            codes["REPAIR_SCHEMA_METADATA"].append(
                f"DEV-META-01: schema_context lists {', '.join(n)} with no columns; the repair fills it with the "
                f"{', '.join(str(v) for v in n.values())} columns of the fixture CSV header (identical to the SQLite table "
                "and to the list other v1 records declare). Verified: the code names only declared columns, executes in the "
                "sandbox and its result covers exactly those columns.")
        else:
            failed = sorted(k for k, v in rp.checks.items() if k.startswith("check_") and v is not True)
            codes["QUARANTINE_SCHEMA_METADATA"].append(f"DEV-META-01: metadata repair failed verification ({', '.join(failed)}).")
            proposals.append(rp)

    quarantine = sorted(k for k in codes if k.startswith("QUARANTINE"))
    repair = sorted(k for k in codes if k.startswith("REPAIR"))
    keep = sorted(k for k in codes if k.startswith("KEEP_"))
    if quarantine:
        g.decision, g.reason_codes, g.secondary_codes = "QUARANTINE", quarantine, repair + keep
        proposals = repairs + proposals
        repairs = []
    elif repair:
        g.decision, g.reason_codes, g.secondary_codes = "REPAIR", repair + keep, []
    elif keep:
        g.decision, g.reason_codes, g.secondary_codes = "KEEP", keep, []
    else:
        g.decision, g.reason_codes, g.secondary_codes = "KEEP", ["KEEP"], []
        codes["KEEP"].append("No actionable finding.")
    ordered = g.reason_codes + g.secondary_codes
    text = " ".join(" ".join(codes[k]) if k == "KEEP" else f"[{k}] " + " ".join(codes[k]) for k in ordered)
    if g.decision == "QUARANTINE" and any(p.reason_code.startswith("REPAIR") for p in proposals):
        text += " Verified repairs of this group are recorded as proposed repairs and not applied because it is quarantined."
    if g.informational:
        text += f" Informational: {', '.join(g.informational)}."
    g.rationale = text
    g.repairs, g.proposals = repairs, proposals


# ============================================================================ evidence
def _res(res: Mapping[str, Any] | None, n: int = 12) -> dict[str, Any] | None:
    """A result shortened for the report: columns, total row count and the first ``n`` rows."""
    if res is None:
        return None
    return {"columns": list(res["columns"]), "n_rows": len(res["rows"]), "rows": [list(r) for r in res["rows"][:n]]}


def collect_evidence(cur: "Curation", ex: R.Executor) -> dict[str, Any]:
    """Executions shown in ``representative_corrections.md``. Each example is the group with the
    lowest representative id (corpus order) among those matching its criterion."""
    b = cur.bundle
    c = b.corpus
    ev: dict[str, Any] = {}

    def first(pred) -> Group | None:
        return next((g for g in cur.groups if pred(g)), None)

    def shipped(g: Group) -> dict[str, Any] | None:
        return _res(b.result(c.by_id[g.representative_id])["_result"])

    def deduplicated(g: Group) -> dict[str, Any] | None:
        return _res((b.dedup_result(c.by_id[g.representative_id]) or {}).get("_result"))

    g = first(lambda g: g.decision == "QUARANTINE" and "QUARANTINE_MIXED_CURRENCY" in g.reason_codes
              and g.family == "sql:sum_by_group" and g.findings == ("FIN-01a",) + g.informational)
    g = g or first(lambda g: g.language == "sql" and "QUARANTINE_MIXED_CURRENCY" in g.reason_codes)
    if g:
        var = R.currency_grouping_variant(c.by_id[g.representative_id]["code"])
        run = ex.run("sql", var) if var else None
        ev["mixed_currency"] = {"group_id": g.group_id, "variant_code": var, "shipped": shipped(g),
                                "variant_executes": bool(run and run["ok"]),
                                "variant": _res(run["result"]) if run and run["ok"] else None}
    for key, pred, dedup in (
            ("txn_duplication", lambda g: "QUARANTINE_TXN_DUPLICATION" in g.reason_codes and g.family == "sql:count_by_group", True),
            ("duplication_subject", lambda g: g.family in DUPLICATION_SUBJECT_FAMILIES and "FIN-03" in g.findings, True),
            ("trivial_count", lambda g: "QUARANTINE_TRIVIAL_GROUP_COUNT" in g.reason_codes, False),
            ("non_additive", lambda g: "QUARANTINE_NON_ADDITIVE_SUM" in g.reason_codes
             and "metric_value" in _detail(b, g.representative_id, "FIN-10a"), False)):
        g = first(pred)
        if g:
            ev[key] = {"group_id": g.group_id, "shipped": shipped(g)}
            if dedup:
                ev[key]["deduplicated"] = deduplicated(g)
    for key, pred in (("metadata", lambda g: "REPAIR_SCHEMA_METADATA" in g.reason_codes),
                      ("grain", lambda g: "REPAIR_OUTPUT_GRAIN" in g.reason_codes),
                      ("grain_proposed", lambda g: any(p.reason_code == "REPAIR_OUTPUT_GRAIN" and p.verified for p in g.proposals)),
                      ("margin", lambda g: "QUARANTINE_GROSS_MARGIN" in g.reason_codes and g.language == "sql")):
        g = first(pred)
        if g:
            item = {"group_id": g.group_id, "shipped": shipped(g)}
            rp = next((r for r in g.repairs + g.proposals if r.field == "code"), None)
            if rp is not None and rp.after:
                run = ex.run(g.language, rp.after)
                item["repaired"] = _res(run["result"]) if run["ok"] else None
            ev[key] = item
    big = sorted(cur.groups, key=lambda g: (-len(g.member_ids), g.representative_id))[0]
    ev["largest_duplicate_group"] = {"group_id": big.group_id}
    return ev


# =============================================================================== build
def build(root: str | Path = ".") -> Curation:
    """Run the whole curation in memory (no output files written)."""
    root = Path(root).resolve()
    with AB.scratch_workdir(root) as work:
        b = AB.build_bundle(root, workdir=work)
        c = b.corpus
        bt, sigs, fallbacks = business_task_ids(c.records, c.template)
        declared = R.declared_columns_by_table(c.records)
        groups: list[Group] = []
        for ids in exact_groups(c):
            rep = ids[0]
            finds = b.rule_ids(rep)
            for i in ids[1:]:
                if b.rule_ids(i) != finds:
                    raise RuntimeError(f"duplicate {i} of {rep} has different findings")
            info = tuple(x for x in finds if x in AB.INFORMATIONAL_RULES)
            groups.append(Group(group_id=f"grp_{rep}", language=c.by_id[rep]["language"], representative_id=rep,
                                member_ids=ids, family=c.family[rep], findings=finds, informational=info,
                                business_task_id=bt[rep]))
        with R.Executor(root, work) as ex:
            for g in groups:
                decide(g, b, ex, declared)
            cur = Curation(bundle=b, groups=groups, business_task=bt, signatures=sigs,
                           signature_fallbacks=fallbacks, evidence={})
            cur.evidence = collect_evidence(cur, ex)
    return cur


# ============================================================================= records
def _group_splits(c: A.V1Corpus, ids: Sequence[str]) -> dict[str, int]:
    cnt = Counter(c.split_of[i] for i in ids)
    return {s: cnt.get(s, 0) for s in SPLITS}


def curated_record(g: Group, cur: Curation) -> dict[str, Any]:
    """The representative record with repairs applied (dev set) or unchanged (quarantine)."""
    c = cur.corpus
    rec = dict(c.by_id[g.representative_id])
    original: dict[str, Any] = {}
    for rp in g.repairs:
        original[rp.field] = rec[rp.field]
        rec[rp.field] = rp.after
    block: dict[str, Any] = {
        "group_id": g.group_id, "decision": g.decision, "reason_codes": list(g.reason_codes),
        "secondary_codes": list(g.secondary_codes), "findings": list(g.findings),
        "representative_of": len(g.removed_ids), "group_splits": _group_splits(c, g.member_ids),
        "generator_family": g.family, "repaired_fields": g.repaired_fields,
        "repairs": [rp.as_dict() for rp in g.repairs],
        "proposed_repairs": [dict(rp.as_dict(), proposed_value=rp.after) for rp in g.proposals],
        "rationale": g.rationale,
    }
    if original:
        block["original"] = original
    rec["business_task_id"] = g.business_task_id
    rec["v1_split"] = c.split_of[g.representative_id]
    rec["curation"] = block
    return rec


LINEAGE_HEADER = ("removed_id", "representative_id", "group_id", "key", "reason_code", "removed_split",
                  "representative_split", "representative_decision", "business_task_id")
BUSINESS_HEADER = ("business_task_id", "scope", "signature", "template_level_pair", "languages", "generator_families",
                   "n_v1_records", "n_v1_sql", "n_v1_python", "n_groups", "kept_ids", "quarantined_ids",
                   "n_removed_duplicates", "distinct_intents", "genuine_paraphrases")
LOG_HEADER = ("group_id", "language", "generator_family", "task_type", "schema_id", "business_task_id",
              "representative_id", "n_records", "n_train", "n_validation", "n_test", "member_ids", "findings",
              "informational_findings", "decision", "reason_codes", "secondary_codes", "rationale", "repaired_fields",
              "proposed_repairs", "before", "after_dedup", "after_curation")
COUNTS_HEADER = ("dimension", "value", "before", "after_dedup", "quarantined", "after_quarantine", "repaired",
                 "removed_duplicates")
DIVERSITY_HEADER = ("language", "task_type", "schema_id", "generator_family", "code_shape", "n_accepted",
                    "n_business_tasks", "n_repaired", "example_id", "code_shape_text")
COUNT_DIMENSIONS = (("all",), ("language",), ("split",), ("task_type",), ("schema_id",), ("difficulty",),
                    ("generator_family",), ("language", "split"), ("language", "task_type"), ("language", "schema_id"))


def _lineage_rows(cur: Curation) -> list[dict[str, Any]]:
    c = cur.corpus
    rows = []
    for g in cur.groups:
        for i in g.removed_ids:
            rows.append({"removed_id": i, "representative_id": g.representative_id, "group_id": g.group_id,
                         "key": DEDUP_KEY, "reason_code": "DROP_DUPLICATE", "removed_split": c.split_of[i],
                         "representative_split": c.split_of[g.representative_id],
                         "representative_decision": g.decision, "business_task_id": g.business_task_id})
    order = {r["id"]: n for n, r in enumerate(c.records)}
    return sorted(rows, key=lambda r: order[r["removed_id"]])


def _business_rows(cur: Curation) -> list[dict[str, Any]]:
    c = cur.corpus
    by: dict[str, list[Group]] = defaultdict(list)
    for g in cur.groups:
        by[g.business_task_id].append(g)
    rows = []
    for bt in sorted(by):
        gs = by[bt]
        ids = [i for g in gs for i in g.member_ids]
        sig = cur.signatures[bt]
        langs = sorted({g.language for g in gs})
        intents_by_lang = {lang: {c.keys[i]["intent_norm"] for i in ids if c.by_id[i]["language"] == lang} for lang in langs}
        rewrites = sum(1 for i in ids if c.by_id[i].get("rewritten_intent") != c.by_id[i]["intent"])
        pairs = sorted({template_pair(c.by_id[g.representative_id], c.template[g.representative_id]) for g in gs} - {""})
        rows.append({
            "business_task_id": bt, "scope": f"xlang:{sig[1]}" if sig[0] == "xlang" else sig[1],
            "signature": canonical_json(sig), "template_level_pair": ";".join(pairs), "languages": ";".join(langs),
            "generator_families": ";".join(sorted({g.family for g in gs})), "n_v1_records": len(ids),
            "n_v1_sql": sum(1 for i in ids if c.by_id[i]["language"] == "sql"),
            "n_v1_python": sum(1 for i in ids if c.by_id[i]["language"] == "python"), "n_groups": len(gs),
            "kept_ids": ";".join(sorted(g.representative_id for g in gs if g.decision != "QUARANTINE")),
            "quarantined_ids": ";".join(sorted(g.representative_id for g in gs if g.decision == "QUARANTINE")),
            "n_removed_duplicates": sum(len(g.removed_ids) for g in gs),
            "distinct_intents": sum(len(v) for v in intents_by_lang.values()),
            "genuine_paraphrases": sum(len(v) - 1 for v in intents_by_lang.values()) + rewrites,
        })
    return rows


def _log_rows(cur: Curation) -> list[dict[str, Any]]:
    c = cur.corpus
    rows = []
    for g in cur.groups:
        rep = c.by_id[g.representative_id]
        sp = _group_splits(c, g.member_ids)
        rows.append({
            "group_id": g.group_id, "language": g.language, "generator_family": g.family, "task_type": rep["task_type"],
            "schema_id": rep["schema_id"], "business_task_id": g.business_task_id, "representative_id": g.representative_id,
            "n_records": len(g.member_ids), **{f"n_{s}": sp[s] for s in SPLITS}, "member_ids": ";".join(g.member_ids),
            "findings": ";".join(x for x in g.findings if x not in g.informational),
            "informational_findings": ";".join(g.informational), "decision": g.decision,
            "reason_codes": ";".join(g.reason_codes), "secondary_codes": ";".join(g.secondary_codes),
            "rationale": g.rationale, "repaired_fields": ";".join(g.repaired_fields),
            "proposed_repairs": ";".join(f"{p.reason_code}({'verified' if p.verified else 'unverified'})" for p in g.proposals),
            "before": len(g.member_ids), "after_dedup": 1, "after_curation": 0 if g.decision == "QUARANTINE" else 1,
        })
    return rows


def _dim_value(rec: Mapping[str, Any], dim: tuple[str, ...], c: A.V1Corpus) -> str:
    vals = []
    for d in dim:
        if d == "all":
            vals.append("all")
        elif d == "split":
            vals.append(c.split_of[rec["id"]])
        elif d == "generator_family":
            vals.append(c.family[rec["id"]])
        else:
            vals.append(str(rec[d]))
    return "|".join(vals)


def _count_rows(cur: Curation) -> list[dict[str, Any]]:
    c = cur.corpus
    gof = cur.group_of()
    rows = []
    for dim in COUNT_DIMENSIONS:
        stats: dict[str, Counter] = defaultdict(Counter)
        for r in c.records:
            g = gof[r["id"]]
            v = _dim_value(r, dim, c)
            stats[v]["before"] += 1
            if r["id"] == g.representative_id:
                stats[v]["after_dedup"] += 1
                if g.decision == "QUARANTINE":
                    stats[v]["quarantined"] += 1
                else:
                    stats[v]["after_quarantine"] += 1
                    stats[v]["repaired"] += int(g.decision == "REPAIR")
            else:
                stats[v]["removed_duplicates"] += 1
        for v in sorted(stats):
            s = stats[v]
            rows.append({"dimension": "×".join(dim), "value": v, **{k: s.get(k, 0) for k in COUNTS_HEADER[2:]}})
    return rows


def _diversity_rows(dev: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    cells: dict[tuple, list[Mapping[str, Any]]] = defaultdict(list)
    shape_text: dict[str, str] = {}
    for r in dev:
        k = K.record_keys(r)["code_shape"]
        shape_text[k] = K.key_strings(r)["code_shape"]
        cells[(r["language"], r["task_type"], r["schema_id"], r["curation"]["generator_family"], k)].append(r)
    rows = []
    for key in sorted(cells):
        rs = cells[key]
        rows.append({"language": key[0], "task_type": key[1], "schema_id": key[2], "generator_family": key[3],
                     "code_shape": key[4], "n_accepted": len(rs), "n_business_tasks": len({r["business_task_id"] for r in rs}),
                     "n_repaired": sum(1 for r in rs if r["curation"]["decision"] == "REPAIR"),
                     "example_id": min(r["id"] for r in rs), "code_shape_text": shape_text[key[4]]})
    return rows


def _summary(cur: Curation, dev: Sequence[Mapping[str, Any]], quarantine: Sequence[Mapping[str, Any]],
             lineage: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    c = cur.corpus
    b = cur.bundle
    by_lang = lambda xs, f: {lang: sum(1 for x in xs if f(x) == lang) for lang in A.LANGS}  # noqa: E731
    reason_groups: Counter = Counter()
    reason_records: Counter = Counter()
    for g in cur.groups:
        for code in g.reason_codes:
            reason_groups[code] += 1
            reason_records[code] += len(g.member_ids)
    xlang: dict[str, int] = {}
    for lang in A.LANGS:
        cn: dict[str, set[str]] = defaultdict(set)
        sh: dict[str, set[str]] = defaultdict(set)
        ps: dict[str, set[str]] = defaultdict(set)
        for i in c.ids(lang):
            cn[c.keys[i]["code_norm"]].add(c.keys[i]["intent_exact"])
            sh[c.keys[i]["code_shape"]].add(c.keys[i]["intent_exact"])
            ps[c.keys[i]["prompt_schema"]].add(c.keys[i]["code_norm"])
        xlang[f"{lang}.code_norm_groups_with_different_intents"] = sum(1 for v in cn.values() if len(v) > 1)
        xlang[f"{lang}.code_shape_groups_with_different_intents"] = sum(1 for v in sh.values() if len(v) > 1)
        xlang[f"{lang}.prompt_schema_groups_with_different_code_norm"] = sum(1 for v in ps.values() if len(v) > 1)
        part = lambda key: sorted(sorted(v) for v in AB.duplicate_groups(b, key, lang).values())  # noqa: E731
        base = part(DEDUP_KEY)
        for key in AB.BUNDLE_KEYS:
            xlang[f"{lang}.{key}_partition_equals_{DEDUP_KEY}"] = part(key) == base
    bts = {g.business_task_id for g in cur.groups}
    gof = cur.group_of()
    gmap = {g.group_id: g for g in cur.groups}
    shared: dict[str, Any] = {}
    for lang in A.LANGS:
        by_intent: dict[str, set[str]] = defaultdict(set)
        for i in c.ids(lang):
            by_intent[c.by_id[i]["intent"]].add(c.keys[i]["schema_context"])
        intents = {k for k, v in by_intent.items() if len(v) > 1}
        gs = sorted({gof[i].group_id for i in c.ids(lang) if c.by_id[i]["intent"] in intents})
        shared[lang] = {"intents": len(intents), "groups": gs,
                        "decisions": dict(sorted(Counter(gmap[x].decision for x in gs).items())),
                        "flags": sorted({f for x in gs for f in gmap[x].findings if f not in gmap[x].informational})}
    bt_langs: dict[str, set[str]] = defaultdict(set)
    bt_kept_langs: dict[str, set[str]] = defaultdict(set)
    for g in cur.groups:
        bt_langs[g.business_task_id].add(g.language)
        if g.decision != "QUARANTINE":
            bt_kept_langs[g.business_task_id].add(g.language)
    return {
        "dedup_key": DEDUP_KEY,
        "records": {"before": len(c.records), "removed_duplicates": len(lineage), "after_dedup": len(cur.groups),
                    "quarantined": len(quarantine), "accepted": len(dev),
                    "repaired": sum(1 for r in dev if r["curation"]["decision"] == "REPAIR")},
        "by_language": {
            "before": by_lang(c.records, lambda r: r["language"]),
            "after_dedup": by_lang(cur.groups, lambda g: g.language),
            "quarantined": by_lang(quarantine, lambda r: r["language"]),
            "accepted": by_lang(dev, lambda r: r["language"]),
            "repaired": by_lang([r for r in dev if r["curation"]["decision"] == "REPAIR"], lambda r: r["language"]),
        },
        "decisions": dict(sorted(Counter(g.decision for g in cur.groups).items())),
        "reason_codes_groups": dict(sorted(reason_groups.items())),
        "reason_codes_records": dict(sorted(reason_records.items())),
        "proposed_repairs": dict(sorted(Counter(f"{p.reason_code}:{'verified' if p.verified else 'unverified'}"
                                                for g in cur.groups for p in g.proposals).items())),
        "metadata_repair_records": sum(len(g.member_ids) for g in cur.groups if "REPAIR_SCHEMA_METADATA" in g.reason_codes),
        "dev_meta_01_records": sum(len(g.member_ids) for g in cur.groups if "DEV-META-01" in g.findings),
        "key_comparison": dict(sorted(xlang.items())),
        "business_tasks": {"total": len(bts), "signature_fallbacks": cur.signature_fallbacks,
                           "with_both_languages_v1": sum(1 for v in bt_langs.values() if len(v) == 2),
                           "with_both_languages_accepted": sum(1 for v in bt_kept_langs.values() if len(v) == 2),
                           "with_accepted_record": len(bt_kept_langs),
                           "genuine_paraphrases": sum(1 for r in c.records if r.get("rewritten_intent") != r["intent"]),
                           "rewritten_intent_identical": sum(1 for r in c.records if r.get("rewritten_intent") == r["intent"])},
        "groups_spanning_splits": sum(1 for g in cur.groups if len({c.split_of[i] for i in g.member_ids}) > 1),
        "intent_shared_across_schemas": shared,
        "reason_code_definitions": {k: {"decision": v[0], "definition": v[1]} for k, v in REASON_CODES.items()},
    }


def render_outputs(cur: Curation) -> dict[str, str]:
    """Every deterministic output as ``{repo-relative path: text}``."""
    from . import report as RP

    dev = [curated_record(g, cur) for g in cur.groups if g.decision != "QUARANTINE"]
    quarantine = [curated_record(g, cur) for g in cur.groups if g.decision == "QUARANTINE"]
    lineage = _lineage_rows(cur)
    jsonl = lambda rs: "".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in rs)  # noqa: E731
    d, rp = DATA_OUT.as_posix(), REPORT_OUT.as_posix()
    out: dict[str, str] = {
        f"{d}/dev_records.jsonl": jsonl(dev),
        f"{d}/quarantine.jsonl": jsonl(quarantine),
        f"{d}/lineage_map.csv": AB.csv_text(lineage, LINEAGE_HEADER),
        f"{d}/business_tasks.csv": AB.csv_text(_business_rows(cur), BUSINESS_HEADER),
        f"{rp}/curation_log.csv": AB.csv_text(_log_rows(cur), LOG_HEADER),
        f"{rp}/before_after_counts.csv": AB.csv_text(_count_rows(cur), COUNTS_HEADER),
        f"{rp}/diversity.csv": AB.csv_text(_diversity_rows(dev), DIVERSITY_HEADER),
        f"{rp}/curation_summary.json": AB.json_text(_summary(cur, dev, quarantine, lineage)),
        f"{rp}/corrections_evidence.json": AB.json_text(cur.evidence),
    }
    for name, text in AB.render_bundle(cur.bundle).items():
        out[f"{rp}/audit_bundle/{name}"] = text
    out[f"{rp}/representative_corrections.md"] = RP.render_corrections(out)
    out[f"{rp}/V1_Curation_Report.md"] = RP.render_report(out)
    return dict(sorted(out.items()))


def write_outputs(texts: Mapping[str, str], root: str | Path) -> dict[str, str]:
    """Write ``texts`` under ``root``; returns ``{path: sha256}``."""
    root = Path(root)
    hashes = {}
    for rel, text in texts.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        hashes[rel] = sha256_file(p)
    return hashes


INPUTS = ("data/processed/fincode_all.jsonl", "data/splits/train.jsonl", "data/splits/validation.jsonl",
          "data/splits/test.jsonl", "data/raw/finance_fixture.db")


def provenance(root: Path, hashes: Mapping[str, str], elapsed: float, argv: Sequence[str]) -> dict[str, Any]:
    """Run-dependent record: environment, input and output digests, timing."""
    from fincode_synth.common.env import environment

    old = os.environ.get("GIT_OPTIONAL_LOCKS")
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"  # `git status` must not take the index lock
    try:
        env = environment(None, root)
    finally:
        if old is None:
            os.environ.pop("GIT_OPTIONAL_LOCKS", None)
        else:
            os.environ["GIT_OPTIONAL_LOCKS"] = old
    inputs = {rel: sha256_file(root / rel) for rel in INPUTS}
    inputs.update({f"data/raw/csv/{p.name}": sha256_file(p) for p in sorted((root / "data/raw/csv").glob("*.csv"))})
    return {"environment": env, "command": "python -m fincode_synth.devset.curate " + " ".join(argv),
            "inputs_sha256": dict(sorted(inputs.items())), "outputs_sha256": dict(sorted(hashes.items())),
            "elapsed_s": round(elapsed, 2),
            "note": "the only run-dependent output; every other output is byte-identical on rerun"}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Curate the v1 corpus as a development asset (Phase 1B §3).")
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root")
    parser.add_argument("--check", action="store_true",
                        help="do not write; exit 1 if any written output differs from a fresh build")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    t0 = time.monotonic()
    texts = render_outputs(build(root))
    if args.check:
        diff = [rel for rel, text in texts.items()
                if not (root / rel).exists() or (root / rel).read_text(encoding="utf-8") != text]
        print(json.dumps({"outputs": len(texts), "different": diff}, indent=2))
        return 1 if diff else 0
    hashes = write_outputs(texts, root)
    prov = provenance(root, hashes, time.monotonic() - t0, list(argv) if argv is not None else [])
    write_outputs({f"{REPORT_OUT.as_posix()}/provenance.json": AB.json_text(prov)}, root)
    summ = json.loads(texts[f"{REPORT_OUT.as_posix()}/curation_summary.json"])
    print(json.dumps({"records": summ["records"], "decisions": summ["decisions"], "outputs": len(texts) + 1}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
