# Phase 1B – source selection matrix

This document answers step 2 of the supervisor's Phase 1B guideline: select sources by the tasks they can
actually support. It has one row per candidate source in each of two tables. Table A covers provenance and
Table B covers fitness and the decision. It summarises evidence that already exists and does not repeat it:

* machine-readable provenance: `data/manifests/<source>.json` (URLs, pinned revisions, per-file SHA-256,
  retrieval timestamps, licence statements);
* the source registry: `configs/sources/*.yaml`, merged into `configs/dataset_sources.yaml`;
* the per-stage counts: `docs/phase1/DATASET_MANIFEST.md`;
* the selection criteria: `docs/phase1/METHODOLOGY.md` §2;
* the ingestion evidence: `reports/phase1b/sql_sources/SQL_Sources_Ingestion_Report.md` ("SQL report") and
  `reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md` ("Python report");
* the tables and columns of the selected internal schemas: `docs/phase1b/DATA_DICTIONARY.md`.

**Licence rule.** FINCH, BookSQL and Spider content (questions, SQL, schemas) is never quoted. Only ids and
counts appear here.

**Missing facts** are written as "not recorded" (the repository holds no evidence) or "not assessed" (the
check was not made). Nothing is estimated.

## A. Provenance

The retrieval date is taken from the manifest in this order:

1. the manifest's top-level `retrieved_utc`;
2. where that is `null` (FINCH, Spider, BIRD), the `retrieved_utc` of its downloaded files, which is one
   timestamp per source;
3. for sources with no files, `environment.generated_utc`, marked *metadata only*.

| Source | Publisher (citation) | Version / revision (pinned) | Retrieved (UTC) | Licence / terms | Checksum / manifest |
|---|---|---|---|---|---|
| **BookSQL** | Exploration-Lab (Kumar et al., 2024, NAACL) | HF `Exploration-Lab/BookSQL@7d765565` (gated); GitHub commit `4ccaa7af` | 2026-12-08T13:30:16, *metadata only* (no gated download attempted) | CC BY-NC-SA 4.0 plus a gate agreement not to share further; test gold withheld | no files; `data/manifests/booksql.json` (`manifest_only`) |
| **FinSQL / BULL** | not recorded (reached the corpus only as FINCH's `bull` origin, "BULL (FinSQL/CCKS)") | via FINCH `domyn/FINCH@bb92e53b`; no separate snapshot | via FINCH (2026-12-08T13:26:03) | unknown (`data/manifests/finch.json` → `upstream_licenses.bull`); FINCH terms apply | covered by the FINCH file hashes; no own manifest |
| **FINCH** | domyn (Singh, Sarmah & Pasquali, 2025, CIKM workshop) | HF `domyn/FINCH@bb92e53b` | 2026-12-08T13:26:03 | CC BY-NC 4.0. Rows inherit the upstream terms (BookSQL NC-SA and gated, Spider and BIRD BY-SA, BULL unknown). Handled under the most restrictive terms: no redistribution | `finch_dataset.json` SHA-256 `c1e46274…` (HF LFS-verified); `data/manifests/finch.json` (32 databases planned with expected checksums, not retrieved) |
| **Spider 1.0** | Yale LILY (Yu et al., 2018, EMNLP) | HF `xlangai/spider@0c350918`; GitHub `taoyds/spider@b7b5b8c8` | 2026-12-08T13:29:53 | CC BY-SA 4.0 (repository code Apache-2.0) | train parquet `cb4b6815…`, `tables.json` `61bb20aa…` (SQL report §1); `data/manifests/spider.json` |
| **BIRD (Mini-Dev)** | bird-bench (Li et al., 2023, NeurIPS D&B) | HF `birdsql/bird_mini_dev@5b256b5a`; GitHub `bird-bench/mini_dev@1c49a375` | 2026-12-08T13:30:11 (question files only) | CC BY-SA 4.0; Mini-Dev is an evaluation set, never trained on | `mini_dev_sqlite.jsonl` `926af2a0…`; `data/manifests/bird.json` (`manifest_only`) |
| **CoNaLa** | neulab (Yin et al., 2018) | HF `neulab/conala@fbc749f1` | 2026-12-08T13:11:06 | MIT (dataset card); content from Stack Overflow, CC BY-SA, attribution required | largest file `0a144b70…` (Python report §1); `data/manifests/conala.json` |
| **MBPP** | Google Research (Austin et al., 2021) | HF `google-research-datasets/mbpp@4bb6404f` | 2026-12-08T13:11:11 | CC BY 4.0 | largest file `566fd530…`; `data/manifests/mbpp.json` |
| **DS-1000** | xlangai (Lai et al., 2023) | HF `xlangai/DS-1000@5971d92c` | 2026-12-08T13:11:01 | CC BY-SA 4.0; `may_train: false` (evaluation only) | largest file `57b93fbd…`; `data/manifests/ds1000.json` |
| **UCI Online Retail II** | UCI ML Repository (Chen, 2012; DOI 10.24432/C5CG6D) | pinned HF mirror `michaelmallari/online-retail-ii@433602ba` (UCI page "last updated" Fri Jan 05 2024) | 2026-12-08T13:04:41 | CC BY 4.0 | xlsx SHA-256 `bcbe73b3…`; `data/manifests/uci_online_retail_ii.json` (`ok_mirror`; byte identity with the official UCI zip unverified) |
| **SEC Financial Statement Data Sets** | U.S. SEC, DERA | 13 quarterly zips 2021q1–2025q1 (`revision: null`; content pinned by the per-zip SHA-256) | 2026-12-08T15:43:17 | US public information ("may be copied or further distributed"; cite SEC/DERA) | per-zip SHA-256 in `data/manifests/sec_fsds.json` (13 files) |
| **FinQA** | czyssrs (Chen et al., 2021) | GitHub `czyssrs/FinQA@0f16e286` | 2026-12-08T13:09:58 | MIT (repository); document pages from FinTabNet, whose own terms apply | largest file `49f237eb…`; `data/manifests/finqa.json` |
| **ARCADE** | Google Research (Yin et al., 2023) | GitHub `google-research/arcade-nl2code@bdb2efff` | 2026-12-08T13:10:44, *metadata only* | Apache-2.0 (code); Kaggle data terms not verified; authors ask that the data not be shared | no files; `data/manifests/arcade.json` (`manifest_only`) |

**Where the manifests disagree.** The SEC status is `ok` in `data/manifests/sec_fsds.json` but
`pending_user_agent` in `configs/dataset_sources.yaml` and the Python report. Both of those were generated
before the download. This and the other discrepancies are listed in `docs/phase1/DATASET_MANIFEST.md` D.4.

## B. Fitness for the benchmark and decision

Columns:

* **Role.** The source's use in the curated release (`docs/phase1/DATASET_MANIFEST.md` D.1).
* **Structure notes.** What the data offer for keys, dates, units and currency.
* **SQL/Pandas.** Whether the same task can be represented in both languages.
* **Curated records.** Counts from `FROZEN_MANIFEST.json` (`counts.by_source_partition`) and
  `docs/phase1/DATASET_CARD_v2.md` §2.

| Source | Role | Finance relevance | Tables, keys, dates, units, currency | SQL / Pandas consistency | Decision and reason |
|---|---|---|---|---|---|
| **BookSQL** | finance SQL (through FINCH only) | accounting | One 7-table accounting database, about 1M transactions (`configs/dataset_sources.yaml`). The curated FINCH `book_sql` database has 7 tables and 62 columns (DATA_DICTIONARY §3). 38,946 of 68,907 BookSQL rows use `CURRENT_DATE`/`'now'`, so their gold results depend on the run date (SQL report §3). Units and currency: not assessed | SQL only; no Pandas twin | **Excluded as a separate source.** FINCH already contains its 68,907 pairs; separate ingestion would double-count, the gate forbids further sharing, and test gold is withheld. Used through FINCH as a skeleton-stratified quota of 5,000 (`docs/phase1/METHODOLOGY.md` §8) |
| **FinSQL / BULL** | finance SQL (through FINCH only) | funds, stocks, macro; Chinese-market data with English questions | Three FINCH databases: `ccks_fund`, `ccks_macro`, `ccks_stock` (35 / 23 / 32 tables, DATA_DICTIONARY §3). 14 rows with untranslated Chinese text were rejected. 439 rows are time-relative (SQL report §3). Units and currency: not assessed | SQL only | **Not ingested separately.** The repository records no separate retrieval or assessment of FinSQL; it is used only through FINCH (4,850 curated records, `docs/phase1/DATASET_MANIFEST.md` D.1). Licence unknown |
| **FINCH** | finance SQL training (`finance_sql.train` 10,364, `.validation` 546) and external evaluation (826 reserved) | yes: BookSQL, BULL, a financial Spider subset and a financial BIRD subset | 33 databases. Declared schemas (FINCH YAML) give types and PK/FK. Curated FINCH columns carry no units or descriptions (0 of them do, checked on the curated records). Identifiers and literals were lower-cased upstream, and `STRFTIME('%y')` was repaired to `'%Y'` in 5,710 queries (SQL report §3). The databases were not retrieved (HTTP 403), so gold SQL is `EXPLAIN`-checked only | SQL only | **Selected (essential).** It is the largest public finance text-to-SQL resource and the finance arm of RQ1. It is a weak-label tier: no verified answers in Phase 1. Execution scoring applies only where verified databases are available (`docs/phase1b/BENCHMARK_PROTOCOL.md` §5.7) |
| **Spider 1.0** | general SQL (`general_sql.train` 6,122, `.validation` 1,030) | general domain; 836 rows on FINCH's financial databases were moved out of the general corpus | 160 databases in train + dev (140 + 20; `data/manifests/spider.json`). Coarse `tables.json` types; PK/FK present; no units or descriptions. Databases blocked, so `EXPLAIN` only | SQL only | **Selected (essential)** as the domain-agnostic SQL arm of RQ1. `train_others` (1,659) and test (2,147) are not ingested: they are only in the blocked `spider_data.zip` |
| **BIRD (Mini-Dev)** | contamination check only; BIRD rows reach the corpus through FINCH | 7 finance/retail databases in FINCH (`data/manifests/bird.json` → `finch_coverage`) | `financial` 8 tables, `debit_card_specializing` 5 tables (DATA_DICTIONARY §3). Six BIRD-origin databases are reserved for evaluation (`docs/phase1/DATASET_MANIFEST.md` D.1) | SQL only | **Manifest only.** It would double-count FINCH's 812 BIRD rows. `train.zip` (about 8.9 GB) is mostly non-financial, and the Mini-Dev databases are blocked. The question files were used to show that all 62 Mini-Dev questions on FINCH databases are inside FINCH (SQL report §4) |
| **CoNaLa** | general Python (`general_python.train` 476, `.validation` 32) | none (general Pandas) | No tables: placeholder schema `conala:none`. Snippets have no inputs and are not executable (`tests = []`) | Python only | **Selected (high)**, Pandas-filtered (R1/R2, mined prob ≥ 0.5). The 3,000 target is infeasible: 592 pairs before 1E (Python report §4) |
| **MBPP** | general Python regulariser (`general_python.train` 864, `.validation` 90) | none (0 of 974 problems use Pandas) | No tables (placeholder schema). 2,922 asserts stored as text | Python only | **Selected (optional)** as a plain-Python regulariser. Its scores are never reported, because its official test problems are in training (`docs/phase1/LIMITATIONS.md` §2) |
| **DS-1000** | external Pandas evaluation (`eval.external` 291) | none (general data science) | Pseudo-schemas derived from the prompt's own DataFrame literals for 274 of 291 problems (Python report §2). 275 schema ids, 1–3 tables each (DATA_DICTIONARY §3) | Python only | **Selected (essential, evaluation only)** as the independent Pandas benchmark. It is scored by EM unless its official harness is run, because 7 of 291 references violate the project sandbox policy (284 pass; Python report §3) |
| **UCI Online Retail II** | real financial data, the source for the paired benchmark (`eval.paired_real_world`: 996 records) | retail sales, returns, bad debt | 1,067,371 lines, 1,044,848 after removing 22,523 sheet-overlap copies, covering 2009-12-01 to 2011-12-09. Currency GBP. Curated as `transactions` (surrogate PK `line_id`) plus a derived `stock_code_types` dimension, joined many-to-one on `stock_code` (DATA_DICTIONARY §2.10). Anomalies are documented: cancellations, missing customer ids, non-product codes, duplicates (Python report §5). **No cost field**, so no margin or profit tasks; a test enforces this (`reports/phase1d/uci_retail_notes.md`) | **Paired.** SQL and Pandas twins on the same fixtures (CSV and SQLite from the same typed data). Both are validated against one independent oracle on every fixture. Derived additions: `line_id` and the `stock_code_types` dimension, whose classifier is shared with the oracles (`docs/phase1/LIMITATIONS.md` §4) | **Selected (essential)** for real-data transfer. The official zip was blocked, so a pinned mirror verified against UCI metadata was used |
| **SEC Financial Statement Data Sets** | real financial data, the source for the paired benchmark (`eval.paired_real_world`: 656 records) | corporate reporting | 28 filers, 10-K/10-K/A, FY2021–FY2024, 29 curated us-gaap tags, USD consolidated facts (`reports/phase1d/sec_financials_notes.md`). Curated as `companies`, `submissions`, `facts` and `tags`, with PK/FK and three many-to-one joins (DATA_DICTIONARY §2.8). Fiscal-year conventions, amendments and restatements are modelled. Margins use reported gross profit with documented fallbacks | **Paired** (as UCI). The derived addition is `fact_id`, a surrogate key not present in FSDS `num.txt` | **Selected (essential).** It adds corporate-reporting tasks (fiscal-year alignment, amendments, tag choice, units) that UCI cannot provide |
| **FinQA** | real financial (profiled only) | yes: 137 companies, 1999–2019 | Small tables (median 6 rows × 4 columns). Programs are an arithmetic DSL (Python report §7) | not applicable (no SQL or Pandas references) | **Profiled, not converted.** The programs are not code; any task built later on its tables must be labelled FinQA-derived |
| **ARCADE** | candidate external Pandas evaluation | not assessed | not assessed (data not retrieved) | not assessed | **Excluded (manifest only).** Kaggle credentials are required, the Existing Tasks split must be rebuilt from third-party notebooks, and the authors ask that the data not be shared (`data/manifests/arcade.json`) |

## C. Representative-task check (step 2.3)

The supervisor asks whether each source supports independently verifiable answers for representative tasks.

* **Internal sources (synthetic v2, UCI, SEC).** Every one of the 5,932 internal records has
  independent-oracle expected outputs. 1E re-executed every reference on every listed fixture, and 5,932
  of 5,932 passed (`docs/phase1/METHODOLOGY.md` §6). Edge fixtures exist to make plausible-but-wrong
  references fail (`reports/phase1d/*_notes.md`).
* **Two contract-first workflows.** The pilot (`docs/phase1b/PILOT.md`) covers posted totals and regional
  margin on a net-sales basis. It shows hand-derived answers and 20 of 20 negative controls rejected for the
  expected reason. Its margin task uses its own fixture with an explicit cost column. UCI cannot support
  that task because it has no cost field.
* **FINCH and Spider.** Their gold answers are the benchmark's own queries. They are not independent and
  were not executed in Phase 1 (`docs/phase1/LIMITATIONS.md` §1).
* **DS-1000.** Its answers are verified only by its official harness.

## D. General code corpora as a separate adaptation control

Spider, CoNaLa and MBPP are recorded as separate sources with their own role: the general-data side of
the adaptation contrast (`general_*` pools). They are never mixed into the finance pools. Spider rows on
FINCH's financial databases were moved to FINCH only (`docs/phase1/METHODOLOGY.md` §8).

## E. Generated components

Synthetic v2 (1C) and the paired benchmark (1D) are generated by this project. They are not candidate
sources. Their generators, seeds, sizes and licences are in `docs/phase1/DATASET_MANIFEST.md` D.2.
