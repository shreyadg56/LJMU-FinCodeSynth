# Phase 1B – benchmark protocol (frozen)

Status: **frozen** for the curated release v2.0 (`data/curated/v2.0/FROZEN_MANIFEST.json`,
`content_sha256 92e475e8cd410f6bdd13366cd0d55656c71e5e1fd1018972463d1008f39ce53b`, 26,573 records). It
answers step 1 of the supervisor's Phase 1B guideline: unit of analysis, task coverage, split rules, an
objective-to-evidence matrix and a scoring specification, written before any Phase 2 model is scored on a
test view. Any change to a rule below needs a new protocol version and must be reported next to the results.

The protocol reuses the Phase 1 contract and does not restate it:

* keys and normalisation, sandboxes, canonical results, comparison and the record schema – `docs/phase1/DESIGN.md` §4–§6;
* the curation pipeline, gates, de-duplication and partitioning – `docs/phase1/METHODOLOGY.md` §3–§10;
* composition, intended and forbidden uses – `docs/phase1/DATASET_CARD_v2.md`;
* provenance per source – `docs/phase1/DATASET_MANIFEST.md`, `docs/phase1b/SOURCE_MATRIX.md`;
* tables, columns and business context of the internal schemas – `docs/phase1b/DATA_DICTIONARY.md`;
* threats to validity – `docs/phase1/LIMITATIONS.md`.

Code that implements the rules: `src/fincode_synth/benchmark/complexity.py` (§2),
`src/fincode_synth/evaluation/v2_harness.py` and `src/fincode_synth/execution/compare.py` (§5),
`src/fincode_synth/benchmark/stats.py` (§5.6).

Unless another file is named, counts come from `FROZEN_MANIFEST.json` (`counts`, `pools`, `slices`).

## 1. Unit of analysis

* **Business task** = one `task_family_id`. For example, one task is "posted transaction totals by
  account type and currency", whether it is written in SQL or in Pandas and however it is phrased. It
  is the unit for counting diversity, for clustering in the statistics (§5.6) and for assigning
  complexity (§2.3).
* **Evaluation case** = one record: business task × language × intent variant (`task_id`,
  `docs/phase1/DESIGN.md` §6). Functional correctness is scored per case.
* **Language versions.** Internal tasks have a SQL and a Pandas twin under the same `task_family_id`:
  synthetic v2 has 2,140 + 2,140 and the paired benchmark 826 + 826 (`docs/phase1/DATASET_MANIFEST.md` D.2).
* **Paraphrases.** These are the intent variants (`intent.style`) of a family. They stay in that family,
  so they never add business tasks.
* **Partition group.** Families that share an exact `code_norm` or `prompt_schema`, or that are linked as
  near-duplicates, are merged by union-find into one partition group (`docs/phase1/DESIGN.md` §8;
  `docs/phase1/METHODOLOGY.md` §8). A group never crosses a partition boundary.
* **Reporting rule.** Every table of results states two numbers: evaluation cases (records) and business
  tasks (distinct `task_family_id`). The internal generators produced 562 synthetic families and 191
  paired families, 109 UCI and 82 SEC (`docs/phase1/DATASET_MANIFEST.md` D.2). The counts per test view are
  recomputed from the frozen records by the benchmark tooling, not typed by hand.

## 2. Task families, coverage and complexity

### 2.1 Families

The supervisor lists five task families. Each maps to the record's `task_category`
(`configs/record_schema_v2.json`) as follows:

| Supervisor family | `task_category` values | Note |
|---|---|---|
| joins and aggregation | `joining`, `aggregation` | |
| financial calculations | `calculation` | |
| date and fiscal-period logic | no category of its own | Covered through the business context, not a label. `fiscal_year_start_month`, `as_of_date` and the period and calendar rules (e.g. `BNK-PER-01`, `BNK-CAL-01`) are listed per schema in `docs/phase1b/DATA_DICTIONARY.md`. Results for this family therefore cannot be split out by category. |
| reconciliation | `reconciliation` | |
| data-quality checks | `validation`, `cleaning` | |
| (other pipeline steps) | `filtering`, `loading`, `reshaping` | |

### 2.2 Coverage (actual counts)

Whole release (`counts.by_category`): aggregation 10,669 · filtering 6,999 · joining 3,241 · calculation
2,548 · validation 1,036 · loading 924 · reconciliation 406 · cleaning 382 · reshaping 368.

Per test view (records; `reports/phase1f/eda_statistics.json` → `tasks.task_category`):

| View | n | aggregation | joining | calculation | reconciliation | validation | cleaning | filtering | loading | reshaping |
|---|---|---|---|---|---|---|---|---|---|---|
| `eval.in_distribution` | 284 | 120 | 6 | 52 | 0 | 54 | 8 | 36 | 8 | 0 |
| `eval.unseen_template` | 524 | 160 | 56 | 150 | 42 | 62 | 0 | 0 | 54 | 0 |
| `eval.unseen_schema` (internal) | 834 | 192 | 22 | 198 | 76 | 140 | 44 | 88 | 18 | 56 |
| `eval.paired_real_world` | 1,652 | 440 | 64 | 382 | 142 | 246 | 112 | 134 | 54 | 78 |
| `eval.external` | 1,117 | 563 | 271 | 48 | 0 | 0 | 45 | 135 | 27 | 28 |
| `view.paraphrase` | 1,204 | 346 | 64 | 292 | 86 | 188 | 38 | 90 | 60 | 40 |
| `view.financial_edge_case` | 2,614 | 644 | 62 | 568 | 260 | 478 | 156 | 222 | 126 | 98 |

Zeros are categories that do not occur in that view's counts.

Domains (`counts.by_domain`): general 9,083 · accounting 5,990 · trading 4,734 · retail 3,251 · banking
1,678 · corporate reporting 656 · risk 639 · regulatory 542.

**Coverage targets.**

* **Target.** Each family that has a category of its own should occur in both languages in every headline
  view (`unseen_schema`, `unseen_template`, `in_distribution`, `paired_real_world`).
* **Status from the table.** In the internal views each category has equal SQL and Pandas counts, because
  every family has one category and both language twins.
  * The target is met in `unseen_schema` and `paired_real_world`.
  * `in_distribution` has no reconciliation task and only 6 joining records.
  * `unseen_template` has no cleaning records, but data quality is still present through `validation` (62).
* **Rule for thin cells.** Thin cells are reported with their `n` and a Wilson interval (§5.6). They are
  never pooled silently into another family, and no claim is made per family where a view has none.
* **Sample size.** The final sample size is the frozen release. The pilot (`docs/phase1b/PILOT.md`) showed
  that the evaluator validates tasks to the required standard. Phase 1B adds no tasks after this freeze.

### 2.3 Observable complexity (`benchmark/complexity.py`)

Complexity is read off the reference program and the record, never taken from a generator's own
`difficulty` label. The features are:

* **joins** – SQL `JOIN` keywords; Pandas `merge`/`merge_asof`/`join_asof` calls and `pd.merge`/`pd.concat`.
* **grouping** – SQL `GROUP BY` clauses; Pandas `groupby`/`resample`/`pivot_table`/`pivot`/`crosstab`.
* **window** – SQL `OVER`; Pandas `rolling`, `expanding`, `ewm`, `shift`, `rank`, `cum*`, `diff`,
  `pct_change` and `transform`.
* **nesting** – SQL CTE bodies plus subqueries. This is 0 for Pandas, where it is not observable in the
  same way.
* **rules** – the number of distinct `schema.business_context.rule_ids` the task cites.

The label is the first rule that matches:

1. **complex** if joins ≥ 2, window ≥ 1, nesting ≥ 2 or rules ≥ 4;
2. **simple** if there are no joins, grouping ≤ 1, no window, no nesting and rules ≤ 1;
3. **moderate** otherwise.

A business task carries the highest label of its implementations (`task_label`). Its SQL and Pandas cases
are therefore always counted at the same level. Results are broken down by this label, by view and by
language. Known caveat: the counters count syntactic operations, not semantic difficulty
(`docs/phase1/LIMITATIONS.md` §6).

## 3. Information at inference

* **Allowed model input.** A model may see only `fincode_synth.common.records.model_input(rec)`: the
  intent text, the schema with its business context, the language and the dialect.
* **Hidden from models.** `reference`, `tests` (expected outputs, fixtures), `contract`, `compare_rules`,
  `validation`, `curation` and `lineage` are visible to the evaluator only (`docs/phase1/DESIGN.md` §6).
  So are the fixture files.
* **Varying the input.** A configuration may *remove* parts of the schema context (§7, basic vs enhanced
  grounding). It may never add hidden material.
* **No glossary.** No configuration in this round uses an external glossary.
  `business_context.definitions` is part of the record. It is shown only in the enhanced-grounding
  configurations (§7).
* **Consequence for basic configurations.** The `label_grounding` gate guarantees that every output label
  is stated in the intent or in `definitions` (`docs/phase1/METHODOLOGY.md` §7). Basic configurations do
  not show `definitions`, so some labels and rule parameters are unavailable to them. Part of any
  grounding effect is therefore information availability, and the thesis must say so.
* **Fixtures** are never shown. SQL runs on the record's `fixture.sqlite`. Pandas receives the schema
  tables as DataFrames bound in the sandbox (`evaluation/v2_harness.py`).

## 4. Splits and evaluation views

* **Grouping first.** The partition unit is the group from §1. Evaluation slices are carved **before**
  train/validation, each at the level of its claim. Then train/validation is assigned
  (`configs/dataset_splits.yaml`; `docs/phase1/DESIGN.md` §8; `docs/phase1/METHODOLOGY.md` §9).
* **Partition sizes** (`counts.by_partition_language`):

  | Partition | SQL | Python |
  |---|---|---|
  | train | 17,664 | 2,518 |
  | validation | 1,717 | 263 |
  | test | 2,473 | 1,938 |

* **Pools.** Training pools are `general_sql.train` 6,122, `general_python.train` 1,340,
  `finance_sql.train` 11,542 and `finance_python.train` 1,178. Validation pools have 1,030, 122, 687
  and 141 records, in the same order.

| View (`slices`) | Records | Held out at the level of | Use |
|---|---|---|---|
| `in_distribution` | 284 (142 SQL + 142 Python) | new task families of seen templates and schemas | **seen** reference for GD (§5.5) |
| `unseen_template` | 524 (262 + 262) | whole template families (11 of 73 templates of the six remaining databases; `docs/phase1/METHODOLOGY.md` §9) | compositional generalisation |
| `unseen_schema` | 1,660 = 834 internal (417 + 417; databases `ecommerce_orders`, `receivables`) + 562 `finch_reserved` + 264 `finch_secondary_reserved` | whole databases | schema generalisation (RQ4). Headline FC uses the 834 internal records. FINCH is reported separately (§5.7) |
| `paired_real_world` | 1,652 (826 + 826; UCI 996, SEC 656 per `docs/phase1/DATASET_CARD_v2.md` §2) | data source, never trained on | real-data transfer |
| `external` | 1,117 (FINCH 826 + DS-1000 291) | reserved FINCH databases; DS-1000 is evaluation only | third-party comparison (§5.7) |
| `paraphrase` (view) | 1,204 | held-out non-formal intents of held-out families | paraphrase robustness (§5.5) |
| `financial_edge_case` (view) | 2,614 | held-out records also scored on a hand-made edge fixture | edge-case robustness |

* **Leakage acceptance.** Validation and every test view share **zero** exact `prompt_schema`,
  `code_exact` and `code_norm` keys with training. Each view is disjoint from training at the level it
  claims (`docs/phase1/DESIGN.md` §8). The final check ran 613 checks with 0 non-zero results
  (`docs/phase1/METHODOLOGY.md` §10; `reports/phase1e/leakage_report.csv`).
* **Stable task ids.** Every model in §7 is scored on the same `task_id`s of a view. That makes
  baseline-vs-adapted comparisons and ablations paired by construction. Test membership is pinned by
  `task_id` + SHA-256 in `FROZEN_MANIFEST.json` (`slices`).
* **v1 development set.** It is never used for model selection or reported as held out
  (`docs/phase1b/V1_CURATION.md`).

## 5. Scoring specification

The scoring code is `fincode_synth.evaluation.v2_harness.Scorer`. Defaults are a SQL timeout of
`sql_timeout_s = 5.0` s and a Python timeout of `py_timeout_s = 20.0` s. The SQL row cap is
`max_rows = 200_000` (`docs/phase1/DESIGN.md` §5.1). These values are frozen with this protocol.

### 5.1 First candidate only

* Each configuration submits exactly one program per evaluation case, its first (greedy) candidate.
* No candidate is ranked, filtered, repaired or chosen using test outputs, test fixtures or test scores.
* Any selection (checkpoint, learning rate, decoding setting) uses the validation partition only.
* Settings are frozen before the first test run.

### 5.2 Metrics

| Metric | Definition | Role |
|---|---|---|
| **SV** – syntax validity | `v2_harness.syntax_ok`. **Python:** `ast.parse` succeeds. **SQL:** `EXPLAIN <code>` on an empty in-memory SQLite database fails only for grammar errors. The `syntax_error` and `multi_statement` classes count as invalid; unknown tables or columns do not. | supporting |
| **FC** (harness field `ex`) – functional correctness | The case passes only if the prediction's output equals the stored oracle output on **every** test fixture of the record, under that record's `compare_rules` (§5.3). Partial credit (`fixtures_matched / n_fixtures`) is logged but never mixed into FC. | **primary** |
| **EM** – normalised exact match | `code_norm(prediction) == code_norm(reference)` (`docs/phase1/DESIGN.md` §4: SQL via sqlparse with upper-cased keywords and function names, comments removed, whitespace collapsed; Python via `ast.dump`). Unparseable code never matches. | supporting only. It understates correctness, because a different correct program fails EM. |
| **GD** – generalisation drop | FC(seen) − FC(unseen), §5.5 | robustness |

* **Denominator.** FC is defined on *executable* records, i.e. records whose tests all carry expected
  outputs and fixtures (`Scorer.executable`). In the frozen release these are the internal records:
  synthetic v2 and paired UCI/SEC.
* **Failures stay in.** Every executable case in a view is in the FC denominator. Syntax errors, policy
  rejections, timeouts, runtime errors, empty outputs and mismatches all count as failures. Nothing is
  dropped for being unparseable or for crashing.

### 5.3 Comparison rules (`execution/compare.py`)

Defaults (`CompareRules`):

* **Columns.** Column names are ignored. Column order is significant (`allow_column_permutation = False`),
  and the number of columns must match.
* **Rows.** Row order is ignored (multiset comparison) unless `order_matters`. Duplicate rows are
  significant.
* **Numbers.** Two numbers are equal when `|a − b| ≤ abs_tol + rel_tol·|b|`, with `abs_tol = 1e-6` and
  `rel_tol = 1e-9`. When `round_dp` is set, both sides are rounded first. An infinity equals only the
  same infinity.
* **NULLs and types.** `NULL` equals only `NULL`. A boolean equals SQLite `0`/`1`. Strings compare
  case-sensitively (`ignore_case_strings = False`). A scalar equals a 1×1 frame holding the same value
  (`docs/phase1/DESIGN.md` §5.4).
* **Never a match.** A prediction that did not execute, or a truncated result on either side.
* **Per-task overrides.** Overrides are stored in the record's hidden `compare_rules`. The overrides used
  in the frozen internal records are `order_matters` (for ranked outputs) and `round_dp = 2`; all other
  records use the defaults.
* **Fixed in advance.** Currency precision is part of each task contract (rounding to 2 dp where the
  contract says so). Tolerances are not tuned after seeing predictions.

### 5.4 Outcome categories

Each executable case gets exactly one `outcome`, which stays in every denominator.

* **Per fixture.**
  * Failures are classified first. SQL: `syntax_error`; `policy_rejection` for `not_authorized` and
    `multi_statement`; `timeout`; any other error is `runtime_error`. Python: `SyntaxError` →
    `syntax_error`, `PolicyViolation` → `policy_rejection`, `Timeout` → `timeout`, any other exception
    (including `MemoryError` and `WorkerCrash`) → `runtime_error`.
  * An executed result is `pass` or `mismatch:<code>`. The `<code>` is taken from `MISMATCH_CODES`:
    `column_count`, `row_count`, `null_mismatch`, `value_mismatch`, `row_order` or `truncated`. The
    first code that applies is used, from the coarsest to the finest.
* **Per case.** The case outcome is the first category present in its fixtures, in this precedence:
  **`syntax_error` > `policy_rejection` > `timeout` > `runtime_error` > `mismatch:<code>` > `pass`**
  (`OUTCOME_ORDER`). `fixture_outcomes` keeps the outcome of every fixture.
* **Reported per configuration × view:** the outcome distribution by `task_id`. One passing and one
  failing trace per language come from `Scorer.trace`.

### 5.5 Robustness measures

* **GD (generalisation drop).** Seen = `in_distribution`. GD is computed separately for each unseen view:
  * GD_schema = FC(`in_distribution`) − FC(`unseen_schema`, internal 834);
  * GD_template = FC(`in_distribution`) − FC(`unseen_template`);
  * GD_real = FC(`in_distribution`) − FC(`paired_real_world`).

  Each GD is computed per configuration and per language. The two FCs come from different cases.
  `benchmark/stats.py` has no unpaired-difference interval, so GD is reported with the Wilson interval of
  each FC and is not tested for significance. The *change* in a view's FC between configurations is
  tested with the paired tests (§5.6).
* **Paraphrase robustness.** Uses `stats.group_accuracy` on `view.paraphrase`, with groups =
  `task_family_id`. A held-out task counts as solved only when every phrasing of it passes. The report
  also gives `groups_consistent` (all pass or all fail) and case-level accuracy.
* **Edge-case robustness.** FC on `view.financial_edge_case`. Every fixture, including the edge fixture,
  must pass. The mismatch codes on the edge fixture are reported separately.

### 5.6 Statistics (`benchmark/stats.py`)

* **Wilson** 95% score interval (`z = 1.96`) for every FC, SV and EM proportion.
* **Exact McNemar** (two-sided) for two configurations scored on the same cases. `b` is the number of cases
  only A solves and `c` the number only B solves; `p = 2·P(X ≤ min(b, c))` with `X ~ Binomial(b + c, ½)`,
  capped at 1.
* **Cluster bootstrap** of the FC difference between two configurations. It resamples **task families**
  (`task_family_id`), not cases, because the SQL/Pandas twins and paraphrases of a task are correlated.
  Settings: percentile interval, `n_boot = 2000`, `seed = 20261209`, `alpha = 0.05` (`paired_bootstrap`
  defaults).
* **Planned comparisons.** The set of comparisons is fixed by §6. P-values are reported unadjusted, together
  with the number of planned comparisons. The thesis treats a difference as supported only when the
  exact McNemar p-value is below the bootstrap's `alpha = 0.05` and the cluster-bootstrap interval excludes 0.

### 5.7 External benchmarks

* **FINCH** (weak labels).
  * The curated records carry gold SQL that was checked with `EXPLAIN` on schema-only databases. It was
    never executed in Phase 1 (`ground_truth = gold_execution`, `expected = null`;
    `docs/phase1/LIMITATIONS.md` §1).
  * Execution scoring is used only where gold execution on verified databases succeeds. Where available,
    see `reports/phase2/finch_gold/`. There the gold output is the benchmark's own query result, so FINCH
    FC is reported as a separate, weaker tier and never pooled with internal FC.
  * Records without a successful gold execution get SV and EM only.
  * FINCH and BookSQL questions, SQL and schemas are never quoted (licence; ids and counts only).
* **Spider**: SV and EM only. Its databases are not available (`docs/phase1/DATASET_MANIFEST.md` D.3).
* **DS-1000**: scored by EM (plus SV) unless its official harness is run. Some references violate the
  project sandbox policy, so `PythonSandbox` FC is not used for DS-1000
  (`reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md` §3).
* **MBPP** scores are never reported: its official test problems are in training
  (`docs/phase1/LIMITATIONS.md` §2). CoNaLa validation is scored by EM only.

## 6. Objective-to-evidence matrix

The objectives and research questions follow the reviewers' proposed revision (LJMU feedback: three
objectives; RQ1–RQ4).

| Objective / RQ | Question | Design | Data (views) | Measures and test | Evidence artefact | Status |
|---|---|---|---|---|---|---|
| **O1** – validated benchmark | Is the benchmark leakage-free, reproducible and correct? | 13 quality gates; independent oracles; leakage verification; pilot with negative controls | whole release | gate outcomes; 0 leakage overlaps; reference = oracle on every fixture; controls rejected for the expected reason | `FROZEN_MANIFEST.json`; `reports/phase1e/Curation_Report.md`, `quality_gate_summary.json`, `leakage_report.csv`; `reports/phase1f/EDA_Report.md`; `reports/phase1b/pilot/Pilot_Report.md`; this protocol, `SOURCE_MATRIX.md`, `DATA_DICTIONARY.md` | Phase 1 evidence in place |
| **O2** – general vs finance-adapted models | Does adaptation (and grounding) change functional correctness? | the 2 × 2 configurations of §7 plus R0 | `in_distribution`, `unseen_template`, `unseen_schema` (internal), `paired_real_world` | FC (primary), SV, EM; McNemar + cluster bootstrap | `reports/phase2/codet5/` (written by the experiment) | to run (Phase 2) |
| **O3** – robustness | How much does performance drop on unseen schemas, paraphrases and edge cases, and why? | same configurations | `unseen_schema`, `unseen_template`, `paired_real_world`, `paraphrase`, `financial_edge_case` | GD, group accuracy, edge FC, outcome and mismatch distribution | `reports/phase2/codet5/` | to run |
| **RQ1** – finance adaptation | Does finance adaptation improve FC under a matched training budget? | F-basic vs G-basic; F-enh vs G-enh (paired, same `task_id`s); R0 general vs finance retrieval corpora as a non-neural reference | headline internal views, per language | ΔFC with exact McNemar and family-cluster bootstrap CI | `reports/phase2/codet5/`; `reports/phase2/retrieval_baseline/` (R0) | to run |
| **RQ2** – evaluation metrics | Which metric reflects practical usefulness? | all configurations; the same predictions scored by SV, EM and FC | all executable views | EM × FC and SV × FC contingency per configuration (cases where EM and FC disagree); outcome taxonomy (§5.4) | `reports/phase2/codet5/` | to run |
| **RQ3** – architecture / components (grounding) | Does enhanced schema grounding help, and does it interact with adaptation? | G-enh vs G-basic; F-enh vs F-basic (component ablation; table selection held fixed) | headline internal views | ΔFC, McNemar, cluster bootstrap; interaction reported descriptively | `reports/phase2/codet5/` | to run. Glossary expansion and candidate screening are not tested (§8) |
| **RQ4** – robustness | How robust are the configurations on unseen schemas, paraphrases and edge cases? | all configurations | `unseen_schema` (internal; FINCH tier separately), `unseen_template`, `paraphrase`, `financial_edge_case`, `paired_real_world` | GD_schema / GD_template / GD_real; paraphrase group accuracy; edge FC; ΔFC between configurations per view (McNemar) | `reports/phase2/codet5/`; FINCH tier where available in `reports/phase2/finch_gold/` | to run |

## 7. Experimental configurations (Phase 2)

* **Model family: CodeT5**, `Salesforce/codet5-small`. Upstream commit, mirror revision, licence
  (`apache-2.0`) and per-file SHA-256 are in `reports/phase2/models/model_sources.json`. A single family
  keeps every comparison about data and grounding, not about architecture.
* **R0 – training-only TF-IDF retrieval baseline** (`src/fincode_synth/models/retrieval_v2.py`). It
  returns the code of the most similar *training* record. Retrieval text is the model input only, and the
  corpora are the training pools only. It is scored with the same `Scorer`.
* **The four model configurations:**

  | Configuration | Training | Schema context |
  |---|---|---|
  | **G-basic** | general data: fine-tuned on `general_sql.train` (Spider) + `general_python.train` (CoNaLa, MBPP) | basic |
  | **F-basic** | finance-adapted, two-stage: the same general training for the first half of the step budget, then `finance_sql.train` (FINCH + synthetic v2) and `finance_python.train` for the second half | basic |
  | **G-enh** | as G-basic | enhanced grounding |
  | **F-enh** | as F-basic | enhanced grounding |

* **Matched budget.** G and F share the total number of steps, batch size, learning-rate schedule, seed and
  start checkpoint. Only the data of the second half differs. This controls for the unequal sizes of the
  general and finance pools (`docs/phase1/LIMITATIONS.md` §3).
* **Basic schema context.** The selected tables, with table and column names only. Table selection is the
  same lexical selection for every configuration, computed on names, so G/F and basic/enh see the same
  tables.
* **Enhanced grounding.** Adds column types, logical types, units, short descriptions, primary and foreign
  keys, join relationships, and the business context: reporting currency, fiscal-year start, as-of date and
  rule definitions. All of these are fields of `model_input(rec)`; see `docs/phase1b/DATA_DICTIONARY.md`
  for what each internal schema provides. FINCH and Spider schemas carry types and keys but no units or
  descriptions, so enhanced grounding adds less for them.
* **Inference.** Greedy decoding and the first candidate only (§5.1), with no test-based ranking.
  Glossary expansion and candidate screening (for example execution- or syntax-based re-ranking) are
  **not tested in this round**. They are listed as limitations and future ablations (§8).
* **Tuning.** A small learning-rate sweep, scored by validation FC on the executable validation records
  (synthetic v2 finance validation, `finance/validation.jsonl.gz`, 282 records). The chosen settings are
  frozen before the test run.
* **Exact hyperparameters.** Steps, batch size, learning rates swept and chosen, schedule, sequence lengths,
  seed and data mix are recorded in `reports/phase2/codet5/run_config.json`, which the experiment writes.
  They are not restated here.

## 8. Limitations and planned deviations

* **Not tested in this round.**
  * Glossary expansion and candidate screening (re-ranking), which are named in RQ3. Only schema grounding
    is ablated.
  * Larger or other model families.
* **FINCH execution scores** exist only where databases were verified and gold execution succeeded
  (§5.7). In all other cases FINCH and Spider remain weak-label training data.
* **Paraphrases.** These are template-generated intent styles, not human rewrites
  (`docs/phase1/LIMITATIONS.md` §5).
* **Synthetic headline views.** Three of the four headline views are synthetic. `paired_real_world` is the
  only real-data headline view (`docs/phase1/LIMITATIONS.md` §4).
* **Pre-training contamination** of the public sources was not scanned (`docs/phase1/LIMITATIONS.md` §2).
  The internal views are unaffected by construction.
