# Appendix D – Dataset manifest (FinCodeSynth curated v2.0)

One row per upstream source and per generated component. Machine-readable provenance (URLs, pinned revisions,
per-file SHA-256, sizes, raw counts, licence statements) is in `data/manifests/<source>.json`; the curated release is
pinned by `data/curated/v2.0/FROZEN_MANIFEST.json` (`content_sha256 92e475e8…e53b`). Counts are quoted from the file
named in the column header or cell; "→" shows successive stages. "Curated" counts are recomputed in
`reports/phase1f/tables/quality_by_source.csv` and `composition.csv`.

## D.1 Upstream sources

| Source | Version / revision (pinned) | URL | Licence | Redistribute / train | Role | Raw count | After cleaning and de-duplication | Curated (by pool) | Status, blocked items |
|---|---|---|---|---|---|---|---|---|---|
| **Spider 1.0** (Yu et al., 2018) | HF `xlangai/spider@0c350918`; GitHub `taoyds/spider@b7b5b8c8` | https://yale-lily.github.io/spider | CC BY-SA 4.0 (code Apache-2.0) | ShareAlike; we commit ids only / yes | general SQL | 8,034 (train 7,000, dev 1,034) | 8,031 valid (3 rejected); 1E: cross-source rule → 7,195, conflicts → 7,193, exact dedup → 7,169 | **7,152**: `general_sql.train` 6,122, `general_sql.validation` 1,030 | ingested; SQLite databases and `spider_data.zip` (test 2,147, train_others 1,659) blocked by the gateway |
| **FINCH** (Singh, Sarmah & Pasquali, 2025) | HF `domyn/FINCH@bb92e53b` | https://huggingface.co/datasets/domyn/FINCH | CC BY-NC 4.0; rows inherit upstream terms (BookSQL CC BY-NC-SA 4.0, Spider and BIRD CC BY-SA 4.0, BULL unknown) | no / yes (non-commercial research) | finance SQL | 75,725 | 75,708 valid (17 rejected); 1E: gates → 75,707, conflicts → 74,670, exact dedup → 44,336, BookSQL quota → 11,751 | **11,736**: `finance_sql.train` 10,364, `finance_sql.validation` 546, `eval.external` 826 | ingested without databases (32 planned, 923.8 MB; `retails.sqlite` 1.03 GB excluded by budget); gold SQL compiled with `EXPLAIN` only |
| ↳ FINCH-BookSQL (Kumar et al., 2024) | via FINCH; BookSQL HF `Exploration-Lab/BookSQL@7d765565` (gated) | https://github.com/Exploration-Lab/BookSQL | CC BY-NC-SA 4.0 + gate "do not share further" | **no** (never commit rows) / yes | finance SQL | 68,907 | 68,907 → conflicts 67,878 → exact dedup 37,585 (1E) | **5,000** (skeleton-stratified quota) | `data/manifests/booksql.json`: `manifest_only`; test gold withheld by authors |
| ↳ FINCH-BULL (FinSQL/CCKS) | via FINCH | – | unknown (FINCH terms apply) | no / yes | finance SQL | 4,906 | 4,892 valid (14 non-English) → 4,850 after 1E dedup | **4,850** | Chinese-market data, English questions |
| ↳ FINCH-Spider | via FINCH | – | CC BY-SA 4.0 | no / yes | finance SQL | 1,100 | 1,100 → 1,094 after 1E dedup | **1,079** (264 on four Spider-test databases in `eval.external`) | 836 rows duplicate Spider train/dev (kept in FINCH only) |
| ↳ FINCH-BIRD | via FINCH | – | CC BY-SA 4.0 | no / yes | finance SQL | 812 | 809 valid (3 `EXPLAIN` failures) → 807 | **807** (six reserved databases in `eval.external`) | – |
| **BIRD Mini-Dev** (Li et al., 2023) | HF `birdsql/bird_mini_dev@5b256b5a`; GitHub `bird-bench/mini_dev@1c49a375` | https://bird-bench.github.io/ | CC BY-SA 4.0 | – | via FINCH only (manifest); `external_eval` in `configs/dataset_sources.yaml` | question files only, for overlap analysis | 62 Mini-Dev questions on `financial`/`debit_card_specializing` are inside FINCH (1B §4) | 0 directly | `manifest_only`; `minidev.zip` (≈800 MB) blocked |
| **CoNaLa** (Yin et al., 2018) | HF `neulab/conala@fbc749f1` | https://conala-corpus.github.io/ | MIT (card); content Stack Overflow CC BY-SA | with attribution / yes | general Python | 596,770 (curated 2,879 + mined 593,891) | Pandas filter R1/R2, mined prob ≥ 0.5 → 592 (239 curated + 353 mined); 1E conflict policy → 508 | **508**: `general_python.train` 476, `general_python.validation` 32 | ok; 3,000 target infeasible (1B §4) |
| **MBPP** (Austin et al., 2021) | HF `google-research-datasets/mbpp@4bb6404f` | https://github.com/google-research/google-research/tree/master/mbpp | CC BY 4.0 | with attribution / yes | general Python (non-Pandas regulariser) | 974 (full) | 974 → conflicts 968 → exact dedup 967 | **954**: `general_python.train` 864 (incl. 492 official test problems), `general_python.validation` 90 | ok; 0 of 974 use Pandas; MBPP scores must not be reported (test split in training) |
| **DS-1000** (Lai et al., 2023) | HF `xlangai/DS-1000@5971d92c` | https://ds1000-code-gen.github.io/ | CC BY-SA 4.0 | ShareAlike; ids only / **no** (evaluation only) | external evaluation | 1,000 | 291 Pandas problems (all kept) | **291**: `eval.external` | ok; scored by its own harness (`tests = []`) |
| **UCI Online Retail II** (Chen, 2012) | HF mirror `michaelmallari/online-retail-ii@433602ba` (xlsx SHA-256 `bcbe73b3…`) | https://archive.ics.uci.edu/dataset/502/online+retail+ii | CC BY 4.0 | with attribution / yes | real financial data → 1D | 1,067,371 lines (525,461 + 541,910) | 1,044,848 lines after removing 22,523 sheet-overlap duplicates (UCI-002) | **996** paired records (498 SQL + 498 Pandas): `eval.paired_real_world` | `ok_mirror`: official zip blocked (HTTP 403); mirror verified against UCI metadata, byte identity with the UCI file unverified |
| **SEC Financial Statement Data Sets** (SEC DERA) | 13 quarterly zips 2021q1–2025q1 (per-file SHA-256; `revision: null`) | https://www.sec.gov/dera/data/financial-statement-data-sets | US public domain | yes (cite SEC/DERA) / yes | real financial data → 1D | e.g. 2021q1 `num.txt` 3,072,093 rows (per-quarter counts in manifest) | extract: 28 filers, 10-K/10-K/A FY2021–FY2024, 29 tags present (30 configured) | **656** paired records (328 SQL + 328 Pandas): `eval.paired_real_world` | `ok` in manifest (`user_agent_declared: true`); requires `SEC_USER_AGENT` |
| **FinQA** (Chen et al., 2021) | GitHub `czyssrs/FinQA@0f16e286` | https://finqasite.github.io/ | MIT (FinTabNet terms for documents) | with attribution / yes | real financial (profiled) | 9,200 (train 6,251, dev 883, test 1,147, private 919) | 8,281 with programs | 0 (not converted: arithmetic DSL) | ok; profile only |
| **ARCADE** (Yin et al., 2023) | GitHub `google-research/arcade-nl2code@bdb2efff` | https://github.com/google-research/arcade-nl2code | Apache-2.0 (code); Kaggle data terms not verified | no / no | external evaluation (candidate) | – | – | 0 | `manifest_only`: Kaggle credentials required; authors ask that data not be shared |

Sources: `data/manifests/*.json`; `reports/phase1b/sql_sources/SQL_Sources_Ingestion_Report.md` §1–4;
`reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md` §1–5; `reports/phase1e/Curation_Report.md` §4
(funnels); `reports/phase1d/sec_financials_notes.md`; `reports/phase1f/tables/upstream_split_by_pool.csv` (MBPP split).

## D.2 Generated components

| Component | Generator, version, seed | Licence | Content | Records | Pools / slices |
|---|---|---|---|---|---|
| **FinCodeSynth synthetic v2** (1C) | `fincode_synth.synthetic_v2` 2.0.0, seed 20260101 | MIT | 8 databases, 32 fixtures (clean_a, clean_b, edge, quality per database), 98 templates, 562 families, 115 business rules (`data/synthetic/v2/generation_manifest.json`, `business_rules.json`) | **4,280** (2,140 SQL + 2,140 Pandas) | `finance_sql`/`finance_python` train 1,178 + 1,178, validation 141 + 141; test 1,642 (`in_distribution` 284, `unseen_template` 524, `unseen_schema` 834) |
| **Paired real-world benchmark** (1D) | `fincode_synth.paired` 1.0.0, seed 20260201 | derived: UCI CC BY 4.0; SEC public domain | 6 fixtures (3 UCI, 3 SEC), 72 templates (35 UCI, 37 SEC), 191 families (109 + 82), 47 business rules (`data/paired/generation_manifest.json`) | **1,652** (826 SQL + 826 Pandas) | `eval.paired_real_world` only |
| **FinCodeSynth v1** (retired as headline) | `fincode_synth.data.generate_synthetic_dataset`, seed 42 | MIT | 28 templates, 1 SQLite fixture (85 columns, all TEXT) | 8,000 (5,000 SQL + 3,000 Pandas) | `data/splits` 70/15/15 (5,600 / 1,200 / 1,200); development fixture only |
| **Curated release v2.0** (1E) | `fincode_synth.curation` (config seed 20261208) | per component | 18 files, 11.9 MB; external content as id manifests | **26,573** | 13 pools + 3 views (`docs/phase1/METHODOLOGY.md` §9) |

## D.3 Blocked or not retrieved items

| Item | Reason | Consequence | Evidence |
|---|---|---|---|
| FINCH SQLite databases (32 planned) | corporate gateway blocks media type `application/x-sqlite-db` (HTTP 403); guardrail verdict DEFER, no mirror tried | FINCH gold SQL compiled with `EXPLAIN` against schema-only databases; `execution: not_verified` | `data/manifests/finch.json`, 1B report §1 |
| Spider databases (`spider_data.zip`) | same | Spider likewise `not_verified`; Spider test and train_others not ingested | `data/manifests/spider.json` |
| BIRD `minidev.zip` | same; optional source | BIRD used only through FINCH | `data/manifests/bird.json` |
| UCI official zip | HTTP 403 "Media Type Blocked" | pinned HF mirror, verified against UCI metadata | `data/manifests/uci_online_retail_ii.json` |
| BookSQL direct download | gated; no-further-sharing clause; rows already in FINCH | BookSQL only via FINCH; never quoted | `data/manifests/booksql.json` |
| ARCADE data | Kaggle API credentials; authors' request not to share | not used | `data/manifests/arcade.json` |
| `retails.sqlite` (FINCH-BIRD) | 1.03 GB, outside the ~1.5 GB download budget | 245 FINCH rows could not be execution-validated even if downloads were allowed | 1B report §1, §6 |

## D.4 Where the manifests disagree

* **SEC status**: `ok` in `data/manifests/sec_fsds.json` (and records were built from it in 1D), but
  `pending_user_agent` in `configs/dataset_sources.yaml` and `reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md`
  §1/§6, which were generated before the download.
* **SEC tags**: 30 curated us-gaap tags in the 1B report §6; 29 in the 1D extract (`reports/phase1d/sec_financials_notes.md`).
* **BookSQL de-duplicated count**: 37,712 (1B report §2 and `configs/dataset_sources.yaml`) vs 37,585 (1E,
  `reports/phase1e/Curation_Report.md` §4) – 1E removes conflicting labels before exact de-duplication and keys
  on (language, `code_norm`, `intent_norm`). FINCH total likewise 44,478 (1B) vs 44,336 (1E).
* **BIRD role**: `external_eval` in `configs/dataset_sources.yaml` vs "finance_sql (via FINCH only)" in `data/manifests/bird.json`.
* **"22 Spider databases"** (1E §4): FINCH-Spider spans 22 databases, but only 18 occur in Spider train/dev; the other
  four are Spider-test databases (1B §4).
* **Reserved FINCH evaluation size**: 563 de-duplicated questions recommended in 1B §6 vs 562 records tagged
  `finch_reserved` in the frozen release (`reports/phase1f/eda_statistics.json`, `crosschecks.recount_slices`).
* **Evaluation-intended external records**: 1,119 after de-duplication (`reports/phase1e/dedup_report.json`,
  `eval_intended.external`) vs 1,117 curated in `eval.external`.
* **SEC `revision`** is `null` in its manifest (the quarterly file hashes pin the content instead).
