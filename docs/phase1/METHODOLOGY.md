# Phase 1 Methodology – from heterogeneous sources to the frozen FinCodeSynth v2.0 corpus

Thesis placement: Chapter 3 §3.4 (dataset selection and provenance), §3.5 (curation and preprocessing),
§3.6 (partitioning and leakage prevention); Chapter 4 §4.4 (dataset preparation and validation).
The engineering contract (keys, execution, comparison, record schema, gates) is `docs/phase1/DESIGN.md`;
this document explains *why* and *how* it was applied and points to the evidence. Every number is quoted
from the artefact named next to it. The EDA of the result is `reports/phase1f/EDA_Report.md`.

## 1. Starting point: why v1 was replaced

The original thesis corpus (v1, `data/processed/fincode_all.jsonl`) holds 8,000 template-generated records
(5,000 SQL, 3,000 Pandas) split at random 70/15/15. The Phase 1A audit (`reports/phase1a/Dataset_Audit_Report.md`)
recovered its 28 generator templates by replaying the seed-42 generator byte for byte and showed that 923 of the
1,200 test records have an exact reference in training and that the duplicate excess on the model input is 73.3%
(both recomputed in `reports/phase1f/tables/v1_vs_v2.csv`). Its schema context lists only table and column names,
and its fixture database has 0 typed of 85 columns and no keys. A model could therefore score well on v1 by recall.
v1 is kept unchanged as a development fixture and in-template baseline (DESIGN.md §1), not as the headline benchmark.

## 2. Source selection (§3.4)

Selection criteria: (a) relevance to the two research arms of RQ1 (domain-agnostic vs finance-specific
adaptation) and to the SQL + Pandas scope (Option A); (b) executable or checkable references; (c) a pinned, citable
version and a licence that permits non-commercial academic training or evaluation; (d) no double counting.
Priorities are those recorded in `configs/dataset_sources.yaml` and `data/manifests/<source>.json`.

| Source | Priority | Role | Decision | Main reason (manifest / report) |
|---|---|---|---|---|
| Spider 1.0 | essential | general SQL (training) | ingested: train 7,000 + dev 1,034 | domain-agnostic SQL arm of RQ1; `train_others` and `test` exist only in the blocked `spider_data.zip` (`data/manifests/spider.json`) |
| FINCH | essential | finance SQL | ingested (questions, SQL, declared schemas) | finance-specific SQL; contains BookSQL 68,907, BULL 4,906, Spider 1,100 and BIRD 812 rows (`data/manifests/finch.json`) |
| BookSQL | high | finance SQL via FINCH | manifest only | gated, no-further-sharing clause; FINCH already contains its rows; test gold withheld (`data/manifests/booksql.json`) |
| BIRD Mini-Dev | optional | via FINCH | manifest only; question files for overlap analysis | FINCH ships BIRD's financial/retail databases; `minidev.zip` blocked (`data/manifests/bird.json`) |
| CoNaLa | high | general Python (training) | ingested, filtered to Pandas | general Python/Pandas arm; 3,000 target infeasible (§3 of `reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md`) |
| MBPP | optional | general Python regulariser | ingested | plain Python, 0 of 974 problems use Pandas (`data/manifests/mbpp.json`) |
| DS-1000 | essential | external evaluation | ingested, Pandas subset 291 | independent Pandas benchmark, evaluation only (`data/manifests/ds1000.json`) |
| UCI Online Retail II | essential | real financial data → 1D | ingested from a pinned mirror | real transactional anomalies (cancellations, bad debt, duplicates); official zip blocked (`data/manifests/uci_online_retail_ii.json`) |
| SEC Financial Statement Data Sets | essential | real financial data → 1D | ingested (13 quarterly zips) | real corporate-reporting facts with amendments and restatements (`data/manifests/sec_fsds.json`) |
| FinQA | high | real financial | profiled, not converted | programs are an arithmetic DSL, not SQL/Python (`data/manifests/finqa.json`) |
| ARCADE | optional | external evaluation | manifest only | Kaggle credentials required; authors ask that data not be shared (`data/manifests/arcade.json`) |
| FinCodeSynth synthetic v2 (1C) | – | finance SQL + Pandas | generated | typed, documented schemas with independent-oracle ground truth (`data/synthetic/v2/generation_manifest.json`) |
| Paired real-world benchmark (1D) | – | evaluation only | generated over UCI + SEC | SQL/Pandas twins on real data (`data/paired/generation_manifest.json`) |

Blocked items are listed in `docs/phase1/DATASET_MANIFEST.md`; their consequences are in `docs/phase1/LIMITATIONS.md`.

## 3. The ten-step pipeline

| # | Step | What happens | Implementing module(s) | Evidence |
|---|---|---|---|---|
| 1 | Ingestion | pinned download (TLS, SHA-256, LFS check), manifest with URL, revision, licence, counts | `fincode_synth.ingest.<source>` (`download`), `ingest.base` | `data/manifests/*.json` |
| 2 | Profiling | field statistics, overlap and duplicate analysis, data-quality findings; v1 audit | `ingest.<source>` (`profile`), `ingest.sql_overlap`, `ingest.sql_report`, `ingest.py_report`; `fincode_synth.audit` | `reports/phase1a/`, `reports/phase1b/` |
| 3 | Source-specific transformation | one unified v2 record per valid item; rejects written with reasons; documented repairs (e.g. T2 below) | `ingest.<source>` (`transform`), `ingest.sql_common`, `ingest.py_common`, `common.records` | `data/interim/<source>/records.jsonl` (git-ignored), `rejected.jsonl` |
| 4 | Financial semantic enrichment | typed fixtures with PK/FK/CHECK, column descriptions, units, additivity, `business_context`, task contracts, business-rule dictionary | `fincode_synth.tasks` (`fixtures`, `spec`, `build`), `fincode_synth.synthetic_v2.domains.*`, `fincode_synth.paired.sources.*` | `data/{synthetic/v2,paired}/{schema_catalogue,business_rules}.md` |
| 5 | Reference validation | internal references executed in the sandbox on every fixture and compared with an independent oracle; external gold SQL compiled with `EXPLAIN` | `fincode_synth.execution` (`sql_runner`, `py_runner`, `results`, `compare`), `tasks.build`, `curation.gates` | `reports/phase1e/quality_gate_report.csv` |
| 6 | Deduplication | cross-source rule, conflicting labels, exact duplicates, BookSQL quota, near-duplicate grouping | `curation.dedup`, `curation.neardup`, `common.keys`, `common.minhash`, `common.normalize` | `reports/phase1e/dedup_report.json` |
| 7 | Quality assessment | thirteen tri-state gates per record, two acceptance profiles | `curation.gates`, `configs/quality_rules.yaml` | `reports/phase1e/quality_gate_summary.json` |
| 8 | Leakage-safe partitioning | evaluation slices carved first at the level of their claim, then train/validation; independent leakage verification | `curation.split`, `curation.leakage`, `configs/dataset_splits.yaml` | `reports/phase1e/split_summary.csv`, `leakage_report.csv` |
| 9 | Freezing | deterministic files, per-record hashes, id manifests for licence-restricted content | `curation.freeze`, `curation.load` | `data/curated/v2.0/FROZEN_MANIFEST.json` |
| 10 | EDA and documentation | statistics, figures, cards, sample records | `fincode_synth.eda` | `reports/phase1f/`, `notebooks/02_curated_dataset_eda.ipynb`, `docs/phase1/` |

Steps 5–9 for the curated corpus are orchestrated by `python -m fincode_synth.curation.run`; the commands for all
steps are in `docs/phase1/REPRODUCIBILITY.md`.

## 4. Normalisation rules and record keys

* **Never lower-case identifiers, string literals, currency codes or account codes.** Case folding is applied only to
  SQL keywords (DESIGN.md §3). This matters in finance: `'GBP'`, account `'1010'` and stock code `'85123a'` are
  values, not spelling variants. The rule is also why the FINCH upstream lower-casing is reported as a defect
  (§11.2) rather than silently accepted.
* **Keys** (DESIGN.md §4, `common.keys`): `code_exact`; `code_norm` (SQL via `sqlparse` with upper-cased keywords
  and function names, comments removed, whitespace collapsed; Python via `ast.dump`); `code_shape` (dates and
  numbers masked); `code_struct` (operation skeleton); `intent_norm` (NFKC, lower-cased natural language only,
  punctuation stripped); `prompt_schema` (intent + canonical JSON of the schema = what the model sees).
* **Near-duplicates**: character 5-gram MinHash, 128 permutations, LSH banding, every link confirmed by exact
  Jaccard ≥ 0.9 (DESIGN.md §4; 16 × 8 bands per `reports/phase1e/Curation_Report.md` §4).
* **Canonical results** (DESIGN.md §5.3): frames and scalars in one JSON form; NaN/None/NaT → `null`; timestamps at
  midnight → `YYYY-MM-DD`, so SQLite and Pandas outputs compare directly.

## 5. Unified record schema v2

All sources are mapped to one record (`configs/record_schema_v2.json`, validator `common.records.validate_record`;
DESIGN.md §6). The fields fall into three groups:

| Group | Fields | Seen by the model? |
|---|---|---|
| Model input | `intent.text`, `schema` (tables, typed columns with descriptions, units, additivity, keys, joins) and `schema.business_context` (reporting currency, as-of date, fiscal calendar, definitions, rule ids), `language`, `dialect` | yes |
| Targets and evidence | `reference` (code and result variable), `tests` (fixture id, expected canonical result, `ground_truth` type), `contract` (output grain, measures, units, currency basis, order significance), `validation`, `compare_rules` | **no** |
| Provenance and control | `task_id`, `task_family_id`, `template_family_id`, `source` (dataset, record id, origin, licence, version, URL), `lineage` (generator, version, seed, template, transformations), `keys`, `curation` (pool, partition, slices, gate vector, flags, group) | no |

Heterogeneous sources become one corpus through this mapping: Spider and FINCH questions keep their declared
schemas (`tables.json` or the FINCH YAML) and gold SQL; CoNaLa and MBPP receive a placeholder schema (no tables
exist); DS-1000 receives a pseudo-schema derived only from data frames in its own prompt; synthetic and paired
records carry full typed schemas and stored expected outputs. All 26,573 curated records pass both
`validate_record` and the published JSON Schema (`tests/test_phase1_curation.py`). The independent review had
found the schema file rejecting 1,423 records (UCI `datetime` and FINCH/Spider `null` logical types; finding M3);
the schema and validator were corrected before the release was re-frozen.

`schema.business_context.definitions` (term → text) is part of the model input. For UCI and SEC records it
holds the full text of every business rule the task cites. For any task whose reference writes labels into its
output (`'favourable'`, `'unknown_receipt'`, `'1 to 4.99'`, …), it also holds the label vocabulary. This is
enforced by the `label_grounding` gate (§7).

## 6. Ground truth and comparison rules

`tests[].ground_truth` states the strength of each expected output (DESIGN.md §6):

* `independent_oracle` – a separate pure-Python implementation of the business rule over the fixture rows,
  never derived from the reference. All 5,932 internal records (4,280 synthetic, 1,652 paired) carry such tests, and
  1E re-executed every internal reference on every listed fixture: 5,932 of 5,932 passed
  (`reports/phase1e/Curation_Report.md` §3).
* `gold_execution` – executing a benchmark's own gold query (weakest). FINCH and Spider records carry this type with
  `expected = null`, because their databases could not be downloaded (§11, LIMITATIONS.md).
* Each internal family runs on two realistic fixtures and, where applicable, an edge fixture; edge fixtures expose
  plausible-but-wrong references (e.g. four for UCI and five for SEC are listed as failing in
  `reports/phase1d/uci_retail_notes.md` and `reports/phase1d/sec_financials_notes.md`).
* Comparison (DESIGN.md §5.4): column names ignored, column order significant unless permuted explicitly; row order
  ignored unless `order_matters`; duplicates significant; numbers equal within `abs_tol = 1e-6`, `rel_tol = 1e-9`;
  `null = null`; errors, timeouts and truncated results never match.

## 7. Quality gates

Every record receives `pass`, `fail`, `not_verified` or `not_applicable` for thirteen gates (DESIGN.md §7;
`configs/quality_rules.yaml`). The **internal** profile requires `pass` everywhere. The **external** profile
accepts `not_verified` for execution, financial correctness, ground truth and non-degeneracy, and
`not_applicable` for label grounding (`reports/phase1e/Curation_Report.md` §3).

`label_grounding` was added after the independent review (finding M2). A string literal of the reference that
also occurs in an expected output row is a *label*. It must appear, as a whole token, in the intent or in
`business_context.definitions`; otherwise a correct program could not know the exact value to emit.
`fincode_synth.tasks.grounding` implements the check, and it runs in the generators (a failing family is
rejected) and again in 1E. Applied to the first freeze, it fails 92 internal records in 20 families. That is the
review's 82 plus 10 it had missed: 46 in evaluation slices (24 `unseen_schema`, 22 `paired_real_world`), 44 in
training and 2 in validation. After the fix, 0 fail. Outcomes for the curated corpus (recomputed from the records in
`reports/phase1f/tables/gate_outcomes_by_source.csv`; equal to `reports/phase1e/quality_gate_summary.json`):

| Gate | pass | not_verified | not_applicable | fail |
|---|---|---|---|---|
| provenance, syntax, duplicate_control, leakage_control, metadata_completeness, reproducibility | 26,573 | 0 | 0 | 0 |
| schema_validity | 24,820 | 0 | 1,753 | 0 |
| execution, ground_truth, non_degenerate | 5,932 | 20,133 | 508 | 0 |
| financial_correctness | 5,932 | 11,736 | 8,905 | 0 |
| label_grounding | 5,932 | 0 | 20,641 | 0 |
| deterministic | 25,615 | 0 | 0 | 958 |

The 958 `deterministic` failures are training rows (956 FINCH, 2 CoNaLa) whose reference depends on the clock or
randomness; they are kept for structural coverage and flagged `nondeterministic_reference`; no validation or test
record is non-deterministic (`reports/phase1e/Curation_Report.md` §8).

## 8. Deduplication and grouping

From `reports/phase1e/Curation_Report.md` §4 and `dedup_report.json`:

1. **Cross-source rule** – the 836 Spider train/dev records on the databases that FINCH treats as financial were
   dropped from `general_sql`, so the general and finance SQL corpora are disjoint at database level. (The 1E report
   speaks of "the 22 Spider databases"; FINCH-Spider spans 22 databases, but four of them are Spider-test databases,
   so the 836 copies lie on 18 databases – `reports/phase1b/sql_sources/SQL_Sources_Ingestion_Report.md` §4. After the
   rule, 142 Spider databases remain: 123 train, 19 dev, `reports/phase1f/tables/schema_by_group.csv`.)
2. **Conflicting labels** – same model input, different `code_norm`: 163 groups covering 2,311 records. The
   strict-majority `code_norm` is kept (875 minority records dropped), groups without a majority are dropped whole
   (170 records), and for CoNaLa one deterministic representative is kept (84 alternatives dropped).
3. **Exact duplicates** on (language, `code_norm`, `intent_norm`): 30,359 records dropped in 2,713 groups, 30,293 of
   them BookSQL; DS-1000 keeps its official composition (3 within-benchmark pairs reported, kept).
4. **BookSQL quota** – 5,000 of 37,585 de-duplicated BookSQL rows, stratified by SQL skeleton (one row per each of
   573 skeletons first).
5. **Near-duplicates are merged, not dropped** – 185 intent links and 978 code links; together with shared-`code_norm`
   merges, task families are grouped by union-find so that no exact target, exact prompt or near-duplicate can cross
   a partition boundary.

Per-source effect (ingested → curated): FINCH 75,708 → 11,736; Spider 8,031 → 7,152; CoNaLa 592 → 508; MBPP
974 → 954; DS-1000 291 → 291; synthetic 4,280 → 4,280; paired 1,652 → 1,652
(`reports/phase1f/tables/quality_by_source.csv`).

## 9. Partitioning design and evaluation slices (§3.6)

The partitioning unit is the **group** (all paraphrases and both language twins of a task, plus merged
near-duplicates). Evaluation slices are carved **before** train/validation, each at the level of its claim
(`reports/phase1e/Curation_Report.md` §5; counts from `reports/phase1f/tables/composition.csv`):

| Slice / pool | Records (SQL + Python) | Held out at the level of | Tests |
|---|---|---|---|
| `eval.unseen_schema` (+ reserved FINCH databases = 1,660) | 834 (417 + 417) | whole databases `ecommerce_orders`, `receivables` | schema generalisation (RQ2) |
| `eval.unseen_template` | 524 (262 + 262) | 11 of 73 templates of the six remaining databases | compositional generalisation |
| `eval.in_distribution` | 284 (142 + 142) | task families of seen templates (group-level 80/10/10) | within-template generalisation |
| `eval.paired_real_world` | 1,652 (826 + 826) | data source (UCI, SEC; never trained on) | real-data transfer |
| `eval.external` | 1,117 (826 + 291) | reserved FINCH databases (six BIRD-origin, four Spider-test) + DS-1000 | third-party comparison |
| `view.paraphrase` | 1,204 | held-out non-formal intents | request-style robustness |
| `view.financial_edge_case` | 2,614 | held-out records also scored on an edge fixture | financial edge behaviour |

Training pools: `general_sql` (Spider train; validation = Spider dev, disjoint databases), `general_python`
(CoNaLa + MBPP), `finance_sql` (FINCH outside the reserved databases + synthetic SQL), `finance_python`
(synthetic Pandas). Sizes: train 20,182, validation 1,980, test 4,411 records. Validation is for model selection
only; no test slice may be used for tuning.

## 10. Leakage acceptance and freezing

* `curation.leakage.verify` recomputes every check from the final records: **613 checks, 0 non-zero** – exact
  `prompt_schema`, `code_exact`, `code_norm`, `intent_norm`; near-duplicate intents and code (Jaccard ≥ 0.9);
  disjointness at family, group, schema and template level; the cross-language rule
  (`reports/phase1e/Curation_Report.md` §6, `leakage_report.csv`).
* The Phase 1F EDA re-checks every validation and test group against all training pools on five keys (including a
  language-independent `prompt_schema`) and finds **0** overlaps (`reports/phase1f/tables/leakage_recheck.csv`);
  the independent review also reports PASS, with a minor note on 18 records equal to Spider training SQL up to
  identifier case (`reports/phase1_review/Phase1_Verification_Report.md`, check 6, m5).
* **Freeze**: `data/curated/v2.0/` holds 18 files (11.9 MB). Internal records are stored as deterministic gzip
  JSONL. External content is stored as id manifests only: task id, source id, gate vector, and SHA-256 of the
  curated and the source record.
  * `content_sha256 = 92e475e8cd410f6bdd13366cd0d55656c71e5e1fd1018972463d1008f39ce53b`.
  * The manifest also pins every internal input the expected outputs depend on (`inputs_sha256`: 336 files,
    the two `tasks.jsonl` plus all fixture files) and the code commit with `code_dirty: false`.
  * `freeze --rebuild-external` reconstructs 20,641 external records with 0 hash mismatches
    (`reports/phase1e/Curation_Report.md` §7).
  * `freeze --verify --external --require-inputs` returns `[verify] OK`.
* **Re-freeze after review.** The independent review's major findings were fixed in code and the release was
  re-cut: sandbox (M1), label grounding (M2) and schema (M3). Partition membership is identical to the first
  freeze (every pool, slice and task id). Record hashes changed because records gained a 13th gate, rule
  definitions in the model input, and refreshed keys.

## 11. Before/after examples

### 11.1 A v1 record versus a v2 record for a similar task

Both ask for a date-bounded aggregation of account transactions joined to accounts.

**v1** (`data/processed/fincode_all.jsonl`, id `sql_00001`, all fields shown except `tags`):

```json
{"intent": "Join account transactions to accounts and calculate total transaction amount by account type from 2024-05-01 to 2024-06-28.",
 "rewritten_intent": "<identical to intent>",
 "schema_context": {"tables": [{"name": "account_transactions", "columns": ["txn_id", "account_id", "transaction_date", "transaction_type", "amount", "fee", "channel", "status"]},
                               {"name": "bank_accounts", "columns": ["account_id", "customer_id", "account_type", "open_date", "balance", "currency", "status", "branch_region"]}],
                    "joins": ["account_transactions.account_id = bank_accounts.account_id"]},
 "code": "SELECT a.account_type, ROUND(SUM(CAST(t.amount AS REAL)), 2) AS total_amount FROM account_transactions t JOIN bank_accounts a ON t.account_id = a.account_id WHERE t.transaction_date BETWEEN '2024-05-01' AND '2024-06-28' GROUP BY a.account_type ORDER BY total_amount DESC;"}
```

**v2** (`FCS2-SYN-BANKING-CBNK0016-01-SQL`, `finance_sql.train`, template `syn.core_banking.effective_activity_by_dimension`):

```text
intent.text  For accounts denominated in GBP, summarise posted transactions with posting_date from 2024-01-01 to
             2024-03-31 by transaction type, excluding reversal entries (reversed originals carry status 'reversed'
             and are therefore excluded too). Return txn_type, credit_total (sum of CR amounts), debit_total (sum of
             DR amounts) and net_amount (credits minus debits), in GBP.
schema       transactions (11 columns), accounts (7 columns); e.g. amount REAL, additivity "additive",
             unit "account currency", "unsigned transaction amount in the account currency (sign from direction)";
             status allowed_values [posted, pending, reversed]; FK transactions.account_id -> accounts.account_id
business_context  period Q1 2024 on posting_date; definition of "effective activity"; sign convention
             "amount is unsigned; CR adds to and DR subtracts from the customer balance"; rule ids BNK-TXN-01,
             BNK-TXN-03, BNK-PER-01
reference    SELECT t.txn_type AS txn_type,
                    SUM(CASE WHEN t.direction = 'CR' THEN t.amount ELSE 0 END) AS credit_total,
                    SUM(CASE WHEN t.direction = 'DR' THEN t.amount ELSE 0 END) AS debit_total,
                    SUM(CASE WHEN t.direction = 'CR' THEN t.amount ELSE -t.amount END) AS net_amount
             FROM transactions t JOIN accounts a ON a.account_id = t.account_id
             WHERE a.currency = 'GBP' AND t.status = 'posted' AND t.txn_type <> 'reversal'
               AND t.posting_date BETWEEN '2024-01-01' AND '2024-03-31'
             GROUP BY t.txn_type
tests        3 x independent_oracle: core_banking__clean_a (7 rows), __clean_b (7 rows), __edge (5 rows)
contract     grain [txn_type]; measures credit_total, debit_total, net_amount; units GBP; order not significant
family       4 intent variants x 2 languages (CBNK0016-01..04, SQL and PY twins)
```

| Property | v1 `sql_00001` | v2 `CBNK0016-01-SQL` |
|---|---|---|
| Column types, keys, descriptions, units | none (names only) | typed, PK/FK, described, unit and additivity per column |
| Financial semantics | implicit: no sign convention, no status filter, amounts summed across account currencies | explicit: direction sign, posted-only, reversals excluded, single currency |
| Expected output | none | stored, from an independent oracle, on 3 fixtures |
| Paraphrases | `rewritten_intent` identical | 3 further styles + Pandas twin, all in one group |
| Leakage control | random record split | group-level partition, verified (§10) |

### 11.2 FINCH `STRFTIME('%y')` → `'%Y'` repair (BIRD-origin, non-BookSQL)

FINCH lower-cased every identifier and literal in its gold SQL; one consequence is that `STRFTIME('%Y…')` became
`'%y…'`, which SQLite 3.49 does not support. 1B found 5,710 affected queries (BookSQL 4,649; BULL 1,022; BIRD 39), 584
of which compare the result with a four-digit year and could never match
(`reports/phase1b/sql_sources/SQL_Sources_Ingestion_Report.md` §3). Repair T2 restores `%Y` inside strftime format
literals and keeps the original in `reference.source_code`; 1,133 curated FINCH records carry the
`gold_sql_repaired` flag (`reports/phase1f/tables/quality_by_source.csv`).

Example `FCS2-FINCH-BANKING-000010-01-SQL` (FINCH record 10, origin BIRD database `financial`, slice `external`).
FINCH content is not redistributed (CC BY-NC 4.0, `may_redistribute: false`; `THIRD_PARTY_NOTICES.md`), so the
query below is an **illustration written for this document** with the same structure as that record; the record
itself can be inspected in a local rebuild (`curation.load.iter_curated(source="finch")`).

```sql
-- before (as distributed: format literal lower-cased to '%y')
SELECT a.account_id FROM loan AS l JOIN account AS a ON l.account_id = a.account_id
WHERE STRFTIME('%y', l.date) = '1997' AND a.frequency = 'monthly' ORDER BY l.amount LIMIT 1
-- after repair T2 (reference.code); the original is kept in reference.source_code
SELECT a.account_id FROM loan AS l JOIN account AS a ON l.account_id = a.account_id
WHERE STRFTIME('%Y', l.date) = '1997' AND a.frequency = 'monthly' ORDER BY l.amount LIMIT 1
```

In SQLite 3.49 `STRFTIME('%y', …)` returns NULL (the format is not supported), so the unrepaired query can never
match `'1997'`. For the real record, `lineage.transformations` records `"T2 strftime_year_repair: 1 format literal(s)
'%y'→'%Y'"`; the gate vector shows `syntax: pass`, `execution: not_verified` and the flags
`execution_not_verified`, `gold_sql_repaired`. Literal case in FINCH string constants cannot be checked until the
databases are available (§3 of the 1B report).

### 11.3 UCI Online Retail II anomaly treatment

The published workbook has 1,067,371 lines on two sheets (525,461 + 541,910). The later sheet repeats
2010-12-01..09 (22,523 lines, all identical to the earlier sheet); rule UCI-002 removes them, leaving 1,044,848 lines
(`reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md` §5; recomputed independently in
`reports/phase1d/uci_retail_notes.md`). Without the rule every line of 1–9 December 2010 would be an exact duplicate.
Every line is then assigned one class, first match wins (UCI-011): `A` invoice → bad-debt adjustment; `C` invoice →
return (product code) or non-product reversal; non-product code → non-product; quantity < 0 → stock adjustment;
price = 0 → zero price; otherwise sale. Values are never imputed, countries never normalised.

The rule is visible to the model through `business_context.line_classes`, and the tasks test it. For
`FCS2-UCI-RETAIL-0028-01-SQL` (cancellation summary by month, `eval.paired_real_world`):

```sql
SELECT strftime('%Y-%m', invoice_date) AS month, COUNT(DISTINCT invoice) AS cancellation_invoices,
       COUNT(*) AS cancellation_lines, SUM(quantity * price) AS cancelled_value
FROM transactions
WHERE substr(invoice, 1, 1) = 'C'
GROUP BY strftime('%Y-%m', invoice_date)
```

Its independent-oracle expectation on the real Q4 2010 fixture is October 476 invoices / 1,041 lines / −81,389.69 GBP,
November 576 / 1,194 / −47,617.84 and December 326 / 728 / −74,789.12 (values rounded here); the edge fixture adds
cancellations dated before their sale, returns without a customer and a gap month (`reports/phase1d/uci_retail_notes.md`).

### 11.4 An ambiguous intent resolved by `business_context`

Family `FCS2-SYN-RISK-CRSK0017` (`eval.in_distribution`, template `syn.credit_risk.npl_ratio`):

| Variant | `intent.text` | `ambiguity_status` |
|---|---|---|
| `-01-SQL` (formal) | "Compute the non-performing loan ratio for the whole book at 2025-12-31: npl_balance = outstanding balance of open loans with days_past_due above 90, total_balance = outstanding balance of all open loans, npl_ratio = npl_balance / total_balance (a ratio of sums, not an average of loan-level ratios). Return npl_balance, total_balance, npl_ratio." | unambiguous |
| `-03-SQL` (ambiguous) | "Give me the NPL ratio for the whole book at the reporting date: npl_balance, total_balance, npl_ratio." | resolved_by_context |

The ambiguous variant leaves three things open – which date, what "non-performing" means, and whether to average
loan ratios. All three are fixed by the model-visible `schema.business_context`: `as_of_date: "2025-12-31"`,
`npl_threshold: "non-performing = open loan with days_past_due > 90; ratio of balance sums over open (non-closed)
loans"` and `definitions["NPL ratio"]` ("computed from summed balances, never by averaging ratios"). Both variants
share one reference and the same expected outputs (e.g. `credit_risk__clean_a`: npl_balance 4,233,482.26, total
balance 192,738,168.24, ratio 0.02196…). The independent review found other `resolved_by_context` variants whose
deciding rule or label vocabulary was not in the model input (finding M2,
`reports/phase1_review/intent_label_gaps.csv`; this example was not among them). They were fixed by adding the
definitions to `business_context`, and UCI records now carry the text of every cited rule. The
`label_grounding` gate keeps them fixed.

## 12. Artefacts behind this chapter

`docs/phase1/DESIGN.md`; `configs/{dataset_sources,dataset_splits,quality_rules}.yaml`, `configs/record_schema_v2.json`;
`data/manifests/*.json`; `reports/phase1a/`–`reports/phase1e/`; `data/curated/v2.0/FROZEN_MANIFEST.json`;
`reports/phase1f/` (EDA); `docs/phase1/{DATASET_CARD_v2,DATASET_MANIFEST,SAMPLE_RECORDS,REPRODUCIBILITY,LIMITATIONS,THESIS_EVIDENCE_MAP}.md`.
