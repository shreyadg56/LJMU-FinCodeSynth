"""Audit bundle for curating FinCodeSynth Synthetic Dataset v1 (Phase 1B §3).

The supervisor's guideline starts the curation from five audit-bundle files. They are not part of
the Phase 1A outputs, so this module produces them by **reusing** the Phase 1A code rather than
re-implementing any definition:

==========================  =================================================================
file                         source (Phase 1A)
==========================  =================================================================
``record_index.csv``         ``dataset_audit.load_corpus`` (records, splits, seed-42 generator
                             lineage verified byte-for-byte by ``v1_lineage``) and the
                             DESIGN.md §4 keys ``common.keys.record_keys`` (``V1Corpus.keys``);
                             execution outcome from ``dataset_audit.execute_references``
``duplicate_counts.csv``     exact-duplicate groups over the same keys
``fixture_columns.csv``      ``dataset_audit.profile_fixture`` (declared SQLite type, inferred
                             value kind, NULL/blank and distinct counts)
``record_findings.csv``      every ``financial_rules.RECORD_RULES`` rule evaluated on
                             ``code_facts.facts``; FIN-03 from the differential execution of
                             ``execute_references``; empty column lists from
                             ``dataset_audit.schema_coverage``
``review_queue.csv``         records grouped by (language, ``code_norm`` group, findings)
==========================  =================================================================

Three findings are added by this module (``DEV-*``) because Phase 1A reports them as statistics
rather than rules: an empty column list in ``schema_context`` (the 52 Python ``bank_accounts``
records), a reference that does not execute, and a reference whose result is empty.

CLI::

    PYTHONPATH=src python -m fincode_synth.devset.audit_bundle --root . \\
        --out reports/phase1b/v1_curation/audit_bundle
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import pandas as pd

from fincode_synth.audit import dataset_audit as A
from fincode_synth.audit import financial_rules as FR
from fincode_synth.audit.code_facts import facts
from fincode_synth.common.io import canonical_json, sha256_file

__all__ = [
    "BUNDLE_FILES",
    "BUNDLE_KEYS",
    "DEV_RULES",
    "AuditBundle",
    "Finding",
    "build_bundle",
    "bundle_rows",
    "csv_text",
    "duplicate_groups",
    "exec_key",
    "json_text",
    "render_bundle",
    "rule_sort_key",
    "scratch_workdir",
    "write_bundle",
]

#: Keys whose exact-duplicate groups are listed in ``duplicate_counts.csv`` (DESIGN.md §4).
BUNDLE_KEYS = ("content_without_id", "prompt_schema", "code_exact", "code_norm", "code_shape", "intent_norm")
#: Keys whose digests are listed per record in ``record_index.csv``.
INDEX_KEYS = BUNDLE_KEYS + ("intent_template",)
SPLITS = A.SPLITS
#: Scratch area for fixture copies and sandbox job directories (removed after every run).
SCRATCH_PARENT = Path("data/dev/v1_curated/.scratch")

#: Findings added by this module (Phase 1A reports them as statistics, not as rules).
DEV_RULES: dict[str, dict[str, str]] = {
    "DEV-META-01": {
        "level": "record", "title": "Empty column list in schema_context",
        "definition": "a table listed in schema_context has an empty column list, so the prompt shows no "
                      "columns for it (dataset_audit.schema_coverage, empty_column_list_ids)",
    },
    "DEV-EXEC-01": {
        "level": "exec", "title": "Reference does not execute",
        "definition": "the reference fails, times out or is truncated in the Phase 1A execution harness "
                      "(dataset_audit.execute_references)",
    },
    "DEV-EXEC-02": {
        "level": "exec", "title": "Reference executes to an empty result",
        "definition": "the reference executes but returns zero rows on the v1 fixture",
    },
}
#: Findings that carry information but never require a decision.
INFORMATIONAL_RULES = ("FIN-11b", "FIN-13")
#: Review priority per rule: 1 = reference-level semantic or metadata defect, 2 = result depends
#: on a fixture data defect, 3 = degenerate or literal-intent caveat.
RULE_PRIORITY: dict[str, int] = {
    "FIN-01a": 1, "FIN-01b": 1, "FIN-01c": 1, "FIN-01d": 1, "FIN-02": 1, "FIN-04": 1, "FIN-05": 1,
    "FIN-10a": 1, "FIN-10b": 1, "DEV-META-01": 1, "DEV-EXEC-01": 1,
    "FIN-03": 2, "FIN-06b": 2, "FIN-07a": 2, "FIN-07b": 2, "FIN-09": 2,
    "FIN-08b": 3, "FIN-12": 3, "DEV-EXEC-02": 3,
}
SUGGESTED_ACTION: dict[str, str] = {
    "FIN-01a": "check the intent for a currency treatment (group, filter or convert); repair only if stated, else quarantine",
    "FIN-01b": "check the intent for a currency treatment (group, filter or convert); repair only if stated, else quarantine",
    "FIN-01c": "check the intent for a currency treatment (group, filter or convert); repair only if stated, else quarantine",
    "FIN-01d": "check the intent for a currency treatment (account currency is implicit); repair only if stated, else quarantine",
    "FIN-02": "check the margin basis against the intent; repair only if the basis is stated, else quarantine",
    "FIN-04": "drop the unrequested grouping key if the requested grain is unambiguous and verify by execution, else quarantine",
    "FIN-05": "degenerate task (always 1 per group): quarantine unless the intended column is recoverable",
    "FIN-10a": "SUM of a non-additive measure: quarantine unless the intended statistic is stated",
    "FIN-10b": "SUM of a non-additive measure: quarantine unless the intended statistic is stated",
    "DEV-META-01": "fill the column list from the fixture header and verify the code only uses those columns",
    "DEV-EXEC-01": "repair the reference or quarantine it",
    "FIN-03": "use the differential execution: keep if duplication is the task or only duplicated rows change, else quarantine",
    "FIN-06b": "fixture data defect exposure: retain with a caveat when the reference matches the intent",
    "FIN-07a": "fixture data defect exposure: retain with a caveat when the reference matches the intent",
    "FIN-07b": "fixture data defect exposure: retain with a caveat when the reference matches the intent",
    "FIN-09": "fixture data defect exposure: retain with a caveat when the reference matches the intent",
    "FIN-08b": "check the comparison direction against the intent; retain with a caveat when stated literally",
    "FIN-12": "degenerate expected output (always 0): retain with a caveat for execution-based checks",
    "DEV-EXEC-02": "degenerate expected output (empty): retain with a caveat for execution-based checks",
}
#: FIN-03 change kinds (differential execution on the txn_id-de-duplicated fixture copy).
FIN03_ROWS_REMOVED_ONLY = "rows_removed_only"
FIN03_VALUES_CHANGED = "values_changed"


def rule_sort_key(rule_id: str) -> tuple[bool, str]:
    """FIN rules first (in id order), then DEV rules."""
    return (rule_id.startswith("DEV"), rule_id)


def exec_key(rec: Mapping[str, Any]) -> str:
    """Key of a distinct reference in ``execute_references`` output (language + code)."""
    return f"{rec['language']}\x1f{rec['code']}"


@contextmanager
def scratch_workdir(root: str | Path) -> Iterator[Path]:
    """Project-local scratch directory for fixture copies and sandbox job directories.

    ``TMPDIR`` points at it while the block runs so the sandbox worker (started inside the block)
    creates its job directories there too; the directory is removed afterwards."""
    base = Path(root).resolve() / SCRATCH_PARENT
    base.mkdir(parents=True, exist_ok=True)
    old = os.environ.get("TMPDIR")
    try:
        with tempfile.TemporaryDirectory(prefix="run_", dir=base) as tmp:
            os.environ["TMPDIR"] = tmp
            try:
                yield Path(tmp)
            finally:
                if old is None:
                    os.environ.pop("TMPDIR", None)
                else:
                    os.environ["TMPDIR"] = old
    finally:
        try:
            base.rmdir()
        except OSError:
            pass


@dataclass(frozen=True)
class Finding:
    record_id: str
    rule_id: str
    level: str
    title: str
    detail: str

    @property
    def informational(self) -> bool:
        return self.rule_id in INFORMATIONAL_RULES


@dataclass
class AuditBundle:
    """Everything the curation needs from the audit, held in memory."""

    root: Path
    corpus: A.V1Corpus
    tables: dict[str, pd.DataFrame]
    profile: dict[str, Any]
    schema_coverage: dict[str, Any]
    execution: dict[str, Any]
    findings: dict[str, list[Finding]] = field(default_factory=dict)
    fin03_kind: dict[str, str] = field(default_factory=dict)

    def result(self, rec: Mapping[str, Any]) -> dict[str, Any]:
        """Phase 1A execution outcome of ``rec``'s reference (``_result`` holds the rows)."""
        return self.execution["results"][exec_key(rec)]

    def dedup_result(self, rec: Mapping[str, Any]) -> dict[str, Any] | None:
        """Result on the fixture copy without duplicated ``txn_id`` rows (FIN-03), if it was run."""
        return self.execution["dedup"].get(exec_key(rec))

    def rule_ids(self, record_id: str, *, actionable_only: bool = False) -> tuple[str, ...]:
        return tuple(f.rule_id for f in self.findings.get(record_id, [])
                     if not (actionable_only and f.informational))

    def finding(self, record_id: str, rule_id: str) -> Finding | None:
        return next((f for f in self.findings.get(record_id, []) if f.rule_id == rule_id), None)


# ============================================================================ building
def _fin03_change_kind(orig: Mapping[str, Any] | None, dedup: Mapping[str, Any] | None) -> str:
    """``rows_removed_only`` when the de-duplicated result is a sub-multiset of the shipped result
    with the same columns (only duplicated rows disappear; no value changes), else
    ``values_changed``."""
    if not orig or not dedup or list(orig["columns"]) != list(dedup["columns"]):
        return FIN03_VALUES_CHANGED
    o = Counter(canonical_json(r) for r in orig["rows"])
    d = Counter(canonical_json(r) for r in dedup["rows"])
    return FIN03_ROWS_REMOVED_ONLY if not (d - o) else FIN03_VALUES_CHANGED


def _record_findings(c: A.V1Corpus, ex: Mapping[str, Any], empty_cols: set[str]) -> tuple[dict[str, list[Finding]], dict[str, str]]:
    out: dict[str, list[Finding]] = {}
    kinds: dict[str, str] = {}
    titles_exec = FR.RULES["FIN-03:exec"]["title"]
    for r in c.records:
        f = facts(r["code"], r["language"])
        found: list[Finding] = []
        for rid, title, fn in FR.RECORD_RULES:
            d = fn(r, f)
            if d:
                found.append(Finding(r["id"], rid, "record", title, str(d)))
        key = exec_key(r)
        res = ex["results"][key]
        dd = ex["dedup"].get(key)
        if dd is not None and dd["changed"]:
            kind = kinds.setdefault(key, _fin03_change_kind(res.get("_result"), dd.get("_result")))
            n0 = res["n_rows"]
            n1 = len(dd["_result"]["rows"]) if dd.get("_result") else None
            found.append(Finding(r["id"], "FIN-03", "exec", titles_exec, f"{kind}; rows {n0} -> {n1}"))
        if r["id"] in empty_cols:
            empty = [t["name"] for t in (r.get("schema_context") or {}).get("tables", []) if not t.get("columns")]
            found.append(Finding(r["id"], "DEV-META-01", DEV_RULES["DEV-META-01"]["level"],
                                 DEV_RULES["DEV-META-01"]["title"], ",".join(empty) + ": 0 columns"))
        if not res["exec_ok"]:
            found.append(Finding(r["id"], "DEV-EXEC-01", "exec", DEV_RULES["DEV-EXEC-01"]["title"],
                                 f"{res['error_type']}: {res['error']}"))
        elif res["empty"]:
            found.append(Finding(r["id"], "DEV-EXEC-02", "exec", DEV_RULES["DEV-EXEC-02"]["title"], "0 rows"))
        out[r["id"]] = sorted(found, key=lambda x: rule_sort_key(x.rule_id))
    return out, kinds


def build_bundle(root: str | Path = ".", *, workdir: str | Path | None = None) -> AuditBundle:
    """Load the v1 corpus and compute every bundle input (no files written).

    ``workdir`` hosts the temporary fixture copies of ``execute_references``; use
    :func:`scratch_workdir` to keep them inside the project."""
    root = Path(root).resolve()
    c = A.load_corpus(root)
    if not c.lineage.all_identical:
        raise RuntimeError("seed-42 replay does not reproduce the shipped corpus; generator lineage untrusted")
    tables = A.read_fixture(root)
    profile = A.profile_fixture(root, tables)
    cov = A.schema_coverage(c, tables)
    ex = A.execute_references(c, workdir=str(workdir) if workdir else None)
    b = AuditBundle(root=root, corpus=c, tables=tables, profile=profile, schema_coverage=cov, execution=ex)
    b.findings, b.fin03_kind = _record_findings(c, ex, set(cov["empty_column_list_ids"]))
    return b


# ============================================================================== rows
RECORD_INDEX_HEADER = ("id", "language", "split", "task_type", "difficulty", "schema_id", "template",
                       "generator_family") + INDEX_KEYS + ("exec_ok", "n_rows", "result_sha256", "n_findings", "rule_ids")
DUPLICATE_COUNTS_HEADER = ("key", "language", "fingerprint", "size", "n_train", "n_validation", "n_test",
                           "representative_id", "member_ids_sample")
FIXTURE_COLUMNS_HEADER = ("table", "position", "column", "declared_type", "logical_type", "rows", "null_count",
                          "blank_count", "distinct_count", "unique", "min", "max", "numeric_stored_as_text",
                          "monetary", "table_has_currency", "example_values", "records_referencing")
RECORD_FINDINGS_HEADER = ("id", "language", "split", "template", "rule_id", "level", "title", "detail", "actionable")
REVIEW_QUEUE_HEADER = ("queue_id", "priority", "language", "generator_family", "code_norm", "n_records",
                       "n_train", "n_validation", "n_test", "representative_id", "member_ids_sample", "findings",
                       "actionable_findings", "detail", "suggested_action")
BUNDLE_FILES: dict[str, tuple[tuple[str, ...], str]] = {
    "record_index.csv": (RECORD_INDEX_HEADER,
                         "one row per v1 record (fincode_all.jsonl order): split, labels, generator template "
                         "(seed-42 replay), 16-hex SHA-256 digests of the DESIGN.md §4 keys (code keys are "
                         "language-prefixed), execution outcome and the rule ids of its findings"),
    "duplicate_counts.csv": (DUPLICATE_COUNTS_HEADER,
                             "one row per exact-duplicate group (size >= 2) per key and language; "
                             "representative = lowest id; member_ids_sample = first 10 ids"),
    "fixture_columns.csv": (FIXTURE_COLUMNS_HEADER,
                            "one row per fixture table column (dataset_audit.profile_fixture); logical_type is the "
                            "inferred value kind; records_referencing = v1 records whose code names the column "
                            "explicitly (code_facts)"),
    "record_findings.csv": (RECORD_FINDINGS_HEADER,
                            "one row per (record, finding): every Phase 1A record rule that fires, FIN-03 from the "
                            "differential execution and the DEV-* findings; actionable=false for FIN-11b and FIN-13"),
    "review_queue.csv": (REVIEW_QUEUE_HEADER,
                         "one row per (language, code_norm group, findings) with at least one actionable finding; "
                         "priority 1 = reference-level semantic or metadata defect, 2 = result depends on a "
                         "fixture data defect, 3 = degenerate or literal-intent caveat"),
}


def _split_counts(c: A.V1Corpus, ids: Sequence[str]) -> dict[str, int]:
    cnt = Counter(c.split_of[i] for i in ids)
    return {f"n_{s}": cnt.get(s, 0) for s in SPLITS}


def _b(v: Any) -> Any:
    if v is None:
        return ""
    return str(v).lower() if isinstance(v, bool) else v


def _record_index_rows(b: AuditBundle) -> list[dict[str, Any]]:
    c = b.corpus
    rows = []
    for r in c.records:
        i = r["id"]
        res = b.result(r)
        row = {"id": i, "language": r["language"], "split": c.split_of[i], "task_type": r["task_type"],
               "difficulty": r["difficulty"], "schema_id": r["schema_id"], "template": c.template[i],
               "generator_family": c.family[i]}
        row.update({k: c.keys[i][k] for k in INDEX_KEYS})
        row.update({"exec_ok": _b(res["exec_ok"]), "n_rows": _b(res["n_rows"]), "result_sha256": _b(res["result_sha256"]),
                    "n_findings": len(b.findings[i]), "rule_ids": ";".join(b.rule_ids(i))})
        rows.append(row)
    return rows


def duplicate_groups(b: AuditBundle, key: str, language: str) -> dict[str, list[str]]:
    """``{fingerprint: sorted member ids}`` for ``key`` within ``language``."""
    groups: dict[str, list[str]] = defaultdict(list)
    for i in b.corpus.ids(language):
        groups[b.corpus.keys[i][key]].append(i)
    return {k: sorted(v) for k, v in groups.items()}


def _duplicate_count_rows(b: AuditBundle) -> list[dict[str, Any]]:
    rows = []
    for key in BUNDLE_KEYS:
        for lang in A.LANGS:
            groups = duplicate_groups(b, key, lang)
            for fp, ids in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[1][0])):
                if len(ids) < 2:
                    continue
                rows.append({"key": key, "language": lang, "fingerprint": fp, "size": len(ids),
                             **_split_counts(b.corpus, ids), "representative_id": ids[0],
                             "member_ids_sample": ";".join(ids[:10])})
    return rows


def _fixture_column_rows(b: AuditBundle) -> list[dict[str, Any]]:
    referencing: Counter = Counter()
    for r in b.corpus.records:
        f = facts(r["code"], r["language"])
        used = set(f.referenced_columns) | set(f.group_keys) | set(f.aggregated_sources) | set(f.filter_columns)
        for t in f.tables:
            if t in b.tables:
                for col in used & set(b.tables[t].columns):
                    referencing[(t, col)] += 1
    rows = []
    for t, d in sorted(b.profile["tables"].items()):
        df = b.tables[t]
        for pos, (col, v) in enumerate(d["columns"].items(), start=1):
            examples = [x for x in dict.fromkeys(df[col].tolist()) if str(x).strip()][:3]
            rows.append({
                "table": t, "position": pos, "column": col, "declared_type": _b(v["declared_type"]),
                "logical_type": v["inferred_kind"], "rows": d["csv_rows"], "null_count": _b(v["sqlite_null"]),
                "blank_count": v["csv_blank"], "distinct_count": v["n_distinct"], "unique": _b(v["unique"]),
                "min": _b(v["min"]), "max": _b(v["max"]), "numeric_stored_as_text": _b(v["numeric_stored_as_text"]),
                "monetary": _b(col in FR.MONEY_COLUMNS.get(t, ())), "table_has_currency": _b(t in FR.CURRENCY_TABLES),
                "example_values": " | ".join(examples), "records_referencing": referencing.get((t, col), 0),
            })
    return rows


def _record_finding_rows(b: AuditBundle) -> list[dict[str, Any]]:
    c = b.corpus
    rows = []
    for r in c.records:
        for f in b.findings[r["id"]]:
            rows.append({"id": r["id"], "language": r["language"], "split": c.split_of[r["id"]],
                         "template": c.template[r["id"]], "rule_id": f.rule_id, "level": f.level, "title": f.title,
                         "detail": f.detail, "actionable": _b(not f.informational)})
    return rows


def _review_queue_rows(b: AuditBundle) -> list[dict[str, Any]]:
    c = b.corpus
    groups: dict[tuple[str, str, tuple[str, ...]], list[str]] = defaultdict(list)
    for r in c.records:
        actionable = b.rule_ids(r["id"], actionable_only=True)
        if actionable:
            groups[(r["language"], c.keys[r["id"]]["code_norm"], b.rule_ids(r["id"]))].append(r["id"])
    items = []
    for (lang, cn, rules), ids in groups.items():
        ids = sorted(ids)
        rep = ids[0]
        actionable = [x for x in rules if x not in INFORMATIONAL_RULES]
        prio = min(RULE_PRIORITY[x] for x in actionable)
        detail = "; ".join(f"{f.rule_id}: {f.detail}" for f in b.findings[rep] if not f.informational)
        actions = list(dict.fromkeys(SUGGESTED_ACTION[x] for x in actionable))
        items.append({"priority": prio, "language": lang,
                      "generator_family": ";".join(sorted({c.family[i] for i in ids})), "code_norm": cn,
                      "n_records": len(ids), **_split_counts(c, ids), "representative_id": rep,
                      "member_ids_sample": ";".join(ids[:10]), "findings": ";".join(rules),
                      "actionable_findings": ";".join(actionable), "detail": detail,
                      "suggested_action": " | ".join(actions)})
    items.sort(key=lambda x: (x["priority"], -x["n_records"], x["representative_id"]))
    return [{"queue_id": f"RQ-{n:04d}", **x} for n, x in enumerate(items, start=1)]


def bundle_rows(b: AuditBundle) -> dict[str, list[dict[str, Any]]]:
    """All bundle tables as row lists, keyed by file name."""
    return {
        "record_index.csv": _record_index_rows(b),
        "duplicate_counts.csv": _duplicate_count_rows(b),
        "fixture_columns.csv": _fixture_column_rows(b),
        "record_findings.csv": _record_finding_rows(b),
        "review_queue.csv": _review_queue_rows(b),
    }


def bundle_schema(rows: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Column lists, descriptions, row counts and rule definitions of the bundle."""
    rules = {k: {"level": v["level"], "title": v["title"], "short": v["short"]}
             for k, v in sorted(FR.RULES.items()) if v["level"] in ("record", "exec")}
    for rid, d in DEV_RULES.items():
        rules[rid] = {"level": d["level"], "title": d["title"], "short": d["definition"]}
    return {
        "files": {name: {"columns": list(header), "description": desc, "rows": len(rows[name])}
                  for name, (header, desc) in BUNDLE_FILES.items()},
        "keys": {k: A.KEY_DEFINITIONS[k] for k in INDEX_KEYS},
        "rules": rules,
        "informational_rules": list(INFORMATIONAL_RULES),
        "rule_priority": dict(sorted(RULE_PRIORITY.items())),
        "fin03_change_kinds": {
            FIN03_ROWS_REMOVED_ONLY: "the result on the txn_id-de-duplicated fixture is the shipped result minus some rows",
            FIN03_VALUES_CHANGED: "values or columns of the result change on the txn_id-de-duplicated fixture",
        },
    }


def csv_text(rows: Sequence[Mapping[str, Any]], header: Sequence[str]) -> str:
    """CSV text in the format of ``common.io.write_csv`` (explicit columns, ``\\n`` line ends,
    ``None`` as an empty cell; an unknown column raises)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(header), restval="", extrasaction="raise", lineterminator="\n")
    w.writeheader()
    for row in rows:
        w.writerow({k: ("" if v is None else v) for k, v in row.items()})
    return buf.getvalue()


def json_text(obj: Any) -> str:
    """JSON text in the format of ``common.io.write_json``."""
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def render_bundle(b: AuditBundle) -> dict[str, str]:
    """CSV/JSON texts of the bundle (``{file name: text}``), byte-stable for identical inputs."""
    rows = bundle_rows(b)
    out = {name: csv_text(rows[name], header) for name, (header, _) in BUNDLE_FILES.items()}
    out["bundle_schema.json"] = json_text(bundle_schema(rows))
    return out


def write_bundle(b: AuditBundle, out_dir: str | Path) -> dict[str, str]:
    """Write the bundle to ``out_dir``; returns ``{file: sha256}``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for name, text in render_bundle(b).items():
        p = out / name
        with p.open("w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        hashes[name] = sha256_file(p)
    return hashes


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the v1 curation audit bundle (Phase 1B §3).")
    parser.add_argument("--root", type=Path, default=Path("."), help="repository root")
    parser.add_argument("--out", type=Path, default=Path("reports/phase1b/v1_curation/audit_bundle"))
    args = parser.parse_args(argv)
    root = args.root.resolve()
    with scratch_workdir(root) as work:
        b = build_bundle(root, workdir=work)
    out = args.out if args.out.is_absolute() else root / args.out
    hashes = write_bundle(b, out)
    for name, h in sorted(hashes.items()):
        print(f"{h}  {out / name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
