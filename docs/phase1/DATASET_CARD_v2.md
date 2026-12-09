# Dataset card – FinCodeSynth curated v2.0

Structure: *Datasheets for Datasets* (Gebru et al., 2021). This card describes the **curated v2.0 release**
(`data/curated/v2.0/`, `content_sha256 92e475e8…e53b`). The retired v1 corpus is described in
`docs/DATASET_CARD.md`. Numbers come from `data/curated/v2.0/FROZEN_MANIFEST.json` and
`reports/phase1f/eda_statistics.json` unless stated otherwise. Per-source provenance is in
`docs/phase1/DATASET_MANIFEST.md`; limitations are in `docs/phase1/LIMITATIONS.md`.

## 1. Motivation

* **Purpose.** Train and, above all, evaluate natural-language-to-code models that write **SQL (SQLite) and
  Python/Pandas** for financial data pipelines: loading, cleaning, joining, aggregation, reconciliation,
  validation and reporting. The release serves the MSc thesis *FinCodeSynth* (LJMU). Its research questions
  compare domain-agnostic and finance-specific adaptation (RQ1), measure generalisation (RQ2) and assess
  robustness.
* **Gap it fills.** The examiners found that the thesis's v1 corpus could be solved by recall:
  * 923 of 1,200 test records had an exact reference in training (`reports/phase1a/Dataset_Audit_Report.md`);
  * the schema context listed untyped names only;
  * there were no expected outputs.

  v2.0 adds typed financial schemas, independent-oracle expected outputs, held-out evaluation slices with verified
  zero leakage, and documented provenance for every record.
* **Creators and funding.** Built by the thesis author as part of the MSc project, with engineering assistance.
  No external funding.

## 2. Composition

| Dimension | Value |
|---|---|
| Records | **26,573**: 21,854 SQL + 4,719 Python/Pandas |
| Financial records (domain ≠ general) | 17,490 |
| Partitions | train 20,182 · validation 1,980 · test 4,411 |
| Pools | 13: 4 training, 4 validation, 5 evaluation (table below) |
| Views | `paraphrase` 1,204 and `financial_edge_case` 2,614 (subsets of the test records) |
| Domains | general 9,083 · accounting 5,990 · trading 4,734 · retail 3,251 · banking 1,678 · corporate reporting 656 · risk 639 · regulatory 542 |

| Pool | Records | Sources |
|---|---|---|
| `general_sql.train` / `.validation` | 6,122 / 1,030 | Spider train / Spider dev (disjoint databases) |
| `general_python.train` / `.validation` | 1,340 / 122 | CoNaLa (Pandas-filtered) + MBPP |
| `finance_sql.train` / `.validation` | 11,542 / 687 | FINCH (BookSQL, BULL, FINCH-Spider, BIRD) + synthetic v2 SQL |
| `finance_python.train` / `.validation` | 1,178 / 141 | synthetic v2 Pandas |
| `eval.unseen_schema` | 834 (+826 reserved FINCH = 1,660 in the slice) | synthetic v2: whole databases `ecommerce_orders`, `receivables` held out |
| `eval.unseen_template` | 524 | synthetic v2: 11 of 73 templates held out |
| `eval.in_distribution` | 284 | synthetic v2: new families of seen templates |
| `eval.paired_real_world` | 1,652 | paired benchmark: UCI Online Retail II 996 + SEC Financial Statement Data Sets 656 |
| `eval.external` | 1,117 | reserved FINCH databases 826 + DS-1000 Pandas 291 |

**Per source (curated):** Spider 7,152; FINCH 11,736 (BookSQL 5,000, BULL 4,850, FINCH-Spider 1,079,
BIRD 807); CoNaLa 508; MBPP 954; DS-1000 291; synthetic v2 4,280; paired 1,652.

**One record** = one task family × language × intent variant, in the unified schema
(`configs/record_schema_v2.json`; DESIGN.md §6). Field groups:
* **Model input:** `intent.text`, `schema` (typed columns with descriptions, units, additivity, keys, joins) and
  `schema.business_context`, which carries the reporting currency, as-of date, fiscal calendar, rule ids and the
  **definitions** of the rules and output labels the task relies on.
* **Hidden targets:** `reference` code, `tests` (expected canonical result per fixture, with a `ground_truth`
  type), `contract` and `compare_rules`.
* **Provenance and control:** `source`, `lineage`, `keys`, `validation`, `curation` (partition, pool, slices,
  group, 13 gate outcomes, flags).

**Labels.** Every internal record (synthetic and paired: 5,932) has expected outputs computed by an
**independent oracle**, a separate pure-Python implementation of the business rule. Each runs on two or three
fixtures, one of them a hand-made edge case. External SQL records keep their benchmark's gold query
(`gold_execution`, never executed; LIMITATIONS §1).

**Personal or sensitive data.** None identifies a person:
* UCI customer ids are the publisher's pseudonymous 5-digit numbers;
* SEC data concern public companies;
* all other data are public benchmarks or synthetic.

### 2.1 Synthetic v2 (`data/synthetic/v2/`, generator 2.0.0, seed 20260101)

* **Size.** 8 databases, 32 fixtures (clean A, clean B, edge, data-quality), 98 templates, 562 families,
  4,280 records (2,140 SQL + 2,140 Pandas twins), 115 business rules (`data/synthetic/v2/business_rules.md`).
* **Databases.** Retail POS, e-commerce orders, GL accounting, receivables, core banking, credit risk, treasury
  trading, regulatory reporting. Schemas are typed with PK/FK/CHECK, units, additivity and effective-dated
  reference data (`schema_catalogue.md`).
* **Intent styles.** Up to six per family: formal, conversational, abbreviated, business terminology, ambiguous
  (`resolved_by_context`) and compound.
* **Usage.** Training (finance pools) and three held-out slices.

### 2.2 Paired real-world benchmark (`data/paired/`, generator 1.0.0, seed 20260201)

* **Size.** 191 families × 2 languages (SQL and Pandas twins of the same task) = 1,652 records over 6 fixtures.
* **UCI fixtures.** Real 2010 Q4, a seeded 2011 H1 sample, and an edge fixture.
* **SEC fixtures.** Real FY2021–FY2024 10-K/10-K/A facts of all 28 curated filers, a seeded 14-filer
  FY2022–FY2024 subset, and an edge fixture of six fictitious companies (amendments, duplicates, restatements).
* **Business rules.** 47, inlined into every record's `business_context.definitions`.
* **Usage.** **Evaluation only**; never trained on.

## 3. Collection process

* **Public sources.** Fetched by `fincode_synth.ingest.<source>` at pinned revisions with SHA-256 per file
  (`data/manifests/*.json`).
* **Blocked items.** The corporate gateway blocked the FINCH and Spider SQLite databases, BIRD Mini-Dev and the
  official UCI zip. UCI came from a pinned mirror verified against UCI metadata (DATASET_MANIFEST D.3).
* **Synthetic and paired data.** Generated by deterministic programs (`fincode_synth.synthetic_v2`,
  `fincode_synth.paired`).
* **Timeframe.** Ingestion and generation December 2026. Source data periods: UCI 2009-12 to 2011-12; SEC FY2021
  to FY2024; synthetic calendars 2022 to 2025.

## 4. Preprocessing, cleaning and labelling

The ten-step pipeline is in `docs/phase1/METHODOLOGY.md` §3:
ingestion → profiling → source-specific transformation → financial semantic enrichment → reference validation →
de-duplication → quality gates → leakage-safe partitioning → freezing → EDA.

* **Normalisation.** Identifiers, literals, currency codes and account codes are **never lower-cased**; only SQL
  keywords are case-folded.
* **Repairs.** FINCH gold SQL with `STRFTIME('%y')` was repaired to `'%Y'`. The original is kept and the record
  flagged `gold_sql_repaired`.
* **Quality gates.** 13 tri-state gates (DESIGN.md §7). Internal records must pass all of them, including
  re-execution of every reference on every fixture against the oracle output, and `label_grounding`: every
  output label is stated in the model input.
* **De-duplication.**
  * cross-source rule: Spider copies inside FINCH are kept once;
  * conflicting labels resolved by majority;
  * exact duplicates removed;
  * BookSQL quota of 5,000, stratified by SQL skeleton;
  * near-duplicates (MinHash, confirmed Jaccard ≥ 0.9) merged into one group.
* **Partitioning.** Evaluation slices are carved before train/validation, each at the level it claims (database,
  template, family, source). 613 leakage checks find 0 overlaps.
* **Raw data.** Kept outside git: `data/raw`, `data/interim`. It is reproducible from the manifests.

## 5. Uses

* **Intended uses.**
  * Fine-tune or prompt code models on the training pools and select models on validation.
  * Report results **per evaluation slice**. `unseen_schema`, `unseen_template` and `paired_real_world` carry the
    main claims.
  * Use the `paraphrase` and `financial_edge_case` views for robustness analyses.
  * Score with `fincode_synth.execution.compare` on the listed fixtures in the project sandbox.
* **Not for these uses.**
  * Do not tune on any test slice.
  * Do not report MBPP scores: its official test problems are in training.
  * Do not score DS-1000 outside its official harness.
  * Do not present FINCH/Spider execution accuracy until their databases are available.
  * Do not treat the regulatory or ECL measures as regulatory-grade (they are illustrative).
  * Do not use the data for commercial purposes: FINCH and BookSQL are non-commercial.
* **Model input discipline.** Only `fincode_synth.common.records.model_input(rec)` may be shown to a model.

## 6. Distribution and licences

| Component | Licence | How it is distributed |
|---|---|---|
| Synthetic v2, code, docs | MIT | committed (`data/curated/v2.0/finance/`, `eval/`) |
| Paired benchmark | derived from UCI (CC BY 4.0) and SEC (US public information) | committed (`eval/paired_real_world.jsonl.gz`) |
| FINCH (incl. BookSQL, BULL, BIRD, Spider rows) | CC BY-NC 4.0; BookSQL CC BY-NC-SA 4.0, gated | **id + hash manifests only**; rebuilt locally |
| Spider, DS-1000 | CC BY-SA 4.0 | id + hash manifests; rebuilt locally |
| CoNaLa / MBPP | MIT (content CC BY-SA) / CC BY 4.0 | id + hash manifests; rebuilt locally |

Rebuild: `python -m fincode_synth.curation.freeze --rebuild-external`. Attribution for every source is in
`THIRD_PARTY_NOTICES.md`.

## 7. Maintenance

* **Versioning.**
  * `dataset_version` 2.0.0 marks the record schema;
  * `curated_version` v2.0 marks the release;
  * any change to a record, configuration or pinned input fails `freeze --verify`;
  * a new release gets a new curated version and manifest.
* **History.** v2.0 was first frozen at commit `fa8e126`. It was re-cut after the independent review
  (`reports/phase1_review/`) to fix the three major findings. Partition membership is unchanged.
* **Errors.** Report them as repository issues. Re-run 1C/1D/1E (`docs/phase1/REPRODUCIBILITY.md`).

## 8. Limitations, bias and ethics

* **Limitations.** Summarised in `docs/phase1/LIMITATIONS.md`. The main ones:
  * external SQL was compiled but not executed;
  * the Pandas pools are small and the Python arms unequal;
  * the synthetic data have limited realism;
  * there was no human review;
  * there was no pre-training contamination scan.
* **Bias.**
  * Language: English only. FINCH-BULL questions are English translations about Chinese market data.
  * Currency: GBP-centric synthetic data (with EUR/USD and FX); USD SEC data.
  * Region: UK retail (UCI).
  * Coverage: finance coverage follows the chosen templates, so other financial sub-domains are absent.
* **Ethics.**
  * Only public or synthetic data are used; there are no client or employer data.
  * Licence restrictions are honoured by id-only distribution.
  * Model outputs evaluated on this data must not be used for real financial reporting without independent
    review.
