# v1 corpus curated as a development asset (Phase 1B §3)

The shipped FinCodeSynth Synthetic Dataset v1 (8,000 records: 5,000 SQL, 3,000 Python/Pandas) is
**not** used as a benchmark. Phase 1A showed that its test split shares templates, fixtures and
most reference programs with training. Phase 1B §3 asks for it to be cleaned, traced and kept as a
**development set** for debugging prompts, the evaluator and training loops. This document is the
method; every count is in [`reports/phase1b/v1_curation/V1_Curation_Report.md`](../../reports/phase1b/v1_curation/V1_Curation_Report.md),
which is rendered from the files the pipeline writes.

## Command

```bash
PYTHONPATH=src python -m fincode_synth.devset.curate --root .          # build and write
PYTHONPATH=src python -m fincode_synth.devset.curate --root . --check  # rebuild; exit 1 if any output differs
```

The build is deterministic. `--check` regenerates all 17 outputs in memory and compares them byte for
byte with the committed files. `provenance.json` is the only output containing timestamps and the
only one not compared. Tests: `tests/test_phase1b_devset.py`.

## Inputs

* `data/raw/` – the v1 records and fixture CSV/SQLite files, read-only.
* Phase 1A audit code (`fincode_synth.audit.dataset_audit`, `financial_rules`, `code_facts`,
  `v1_lineage`). The findings (FIN-xx, DEV-xx) are the Phase 1A rules, re-run per record.
* The read-only SQLite executor and the sandboxed Pandas runner (`fincode_synth.execution`). Repairs
  are verified by execution.

## Pipeline

1. **Audit bundle** (`devset/audit_bundle.py`). Builds a per-record index, duplicate counts per
   key, fixture column profiles, findings per record and a review queue in
   `reports/phase1b/v1_curation/audit_bundle/`, with a JSON schema in `bundle_schema.json`.
2. **Exact de-duplication with lineage.** The group key is `content_without_id`: canonical JSON of
   the record without its id (DESIGN.md §4).
   * Within a language this implies identical intent, schema context, code and labels.
   * Identifiers, literals, currency and account codes are compared byte for byte; there is no
     case folding.
   * The representative is the lowest id. Every other id is mapped to it in
     `data/dev/v1_curated/lineage_map.csv` with reason `DROP_DUPLICATE`.
   * Coarser keys (`code_shape`, `intent_template`) are reported but never merged. Parameter
     variants such as a different period, metric or threshold remain distinct tasks.
3. **Business-task IDs.** The ID is `bt_` followed by 12 hex characters of the SHA-256 of the task
   signature. The signature is the generator template (seed-42 replay) plus the task parameters.
   * Documented SQL↔Python pairs (`dataset_audit.CROSS_LANGUAGE_PAIRS`) with equal parameters share
     one ID, so paired language versions can be grouped in later analysis.
   * The IDs are listed in `business_tasks.csv`.
4. **One decision per duplicate group** (`decide()` in `devset/curate.py`):
   * **QUARANTINE** when any quarantine reason applies. These are findings for which the intended
     business rule cannot be recovered from the intent:
     * mixed or implicit currency aggregation (FIN-01a–d);
     * gross-sales margin basis not stated in the intent (FIN-02);
     * results changed by duplicated `txn_id` rows (FIN-03);
     * a trivial `COUNT(DISTINCT g) … GROUP BY g` (FIN-05);
     * a sum of a non-additive measure (FIN-10a/b);
     * a reference that fails to execute (DEV-EXEC-01);
     * an output-grain or metadata repair that fails verification.
   * **REPAIR** when the intended rule is unambiguous and the repaired record passes every
     verification check (see below).
   * **KEEP** otherwise. `KEEP_*` codes keep the record with a caveat:
     * a degenerate result on the v1 fixture;
     * exposure to a known fixture defect;
     * an intent that states the comparison literally.

   Repairs that would apply to a quarantined group are still executed and verified, then stored
   as *proposed* repairs in `quarantine.jsonl` (`curation.proposed_repairs`). They are not applied.
   The same holds for the evidence-only variants: a net-sales margin basis for FIN-02, and currency
   added to the grouping for FIN-01.
5. **Outputs:**
   * `data/dev/v1_curated/dev_records.jsonl` – accepted records with a `curation` block holding the
     decision, reason codes, rationale, business-task ID, v1 split label (reference only), group
     members' splits and, for repairs, the pre-repair value;
   * `data/dev/v1_curated/quarantine.jsonl` – quarantined representatives with rationale and
     proposed repairs;
   * `data/dev/v1_curated/lineage_map.csv` and `business_tasks.csv`;
   * `reports/phase1b/v1_curation/` – `curation_log.csv` (one row per group),
     `before_after_counts.csv`, `diversity.csv`, `representative_corrections.md` (10 worked
     examples), `corrections_evidence.json`, `curation_summary.json`, the report and
     `provenance.json`.

## Repair rules (`devset/repairs.py`)

Repairs never change identifiers, string literals or currency codes.

| reason code | edit | verification (all must pass) |
|---|---|---|
| `REPAIR_SCHEMA_METADATA` (DEV-META-01) | Fill an empty column list in `schema_context` with the header of `data/raw/csv/<table>.csv`. | The header equals the SQLite table's columns and the column list that other v1 records declare for the table. Every column the code names is declared. The reference executes in the sandbox and its result covers exactly the declared columns. |
| `REPAIR_OUTPUT_GRAIN` (FIN-04) | Delete the grouping keys the intent does not request from the single `groupby` call. | The repaired code executes. FIN-04 no longer fires and every other rule gives the same verdict. The result equals the original result re-aggregated to the requested keys. If a documented SQL counterpart exists, the result equals it at 2 dp. |

All other fields of a repaired record, and the code of every record that is not repaired, stay
byte-identical to v1.

## How the development set may be used

* Use it for prompt and pipeline debugging, evaluator smoke tests, and training-loop sanity checks.
* It must **not** be used for model selection or reported as a held-out result. Its `v1_split`
  labels are kept for traceability only. Model selection uses the curated v2.0 `validation`
  partition, and headline results use the Phase 1B frozen test views (`docs/phase1b/BENCHMARK_PROTOCOL.md`).
* The v1 headline result (Test 1, EM 74.92%) is reported separately as a historical in-template
  result.

## Known limitations

* **No genuine paraphrases.** `rewritten_intent` equals `intent` in every v1 record (FIN-13), so
  paraphrase robustness cannot be measured on v1.
* **Thin Python coverage.** After de-duplication and quarantine, few Python records remain (see
  §1 and §7 of the report), because v1 Python templates collapse to a handful of distinct
  programs.
* **Fixture caveats.** `KEEP_FIXTURE_CAVEAT` and `KEEP_DEGENERATE_RESULT` records remain exposed to
  v1 fixture defects and should be excluded from execution-based checks where flagged.
