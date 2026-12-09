# Phase 1B – SQL Sources Ingestion Report (FINCH, Spider, BIRD, BookSQL)

Scope: deliverable 1B (public SQL benchmark ingestion) for the general-SQL and finance-SQL corpora.
Code: `src/fincode_synth/ingest/{finch,spider,bird,booksql,sql_common,sql_overlap,sql_report}.py`.
Evidence: `finch_validation.json`, `spider_validation.json`, `finch_profile.json`, `spider_profile.json`,
`overlap.csv`, `overlap_summary.json`, `sql_sources_summary.json`, `figures/*.svg` (all in this folder) and the
manifests `data/manifests/{finch,spider,bird,booksql}.json`.

## 1. What was retrieved

| Source | Version (pinned) | Licence | Files retrieved (bytes, sha256 prefix) | Status |
|---|---|---|---|---|
| FINCH | HF `domyn/FINCH@bb92e53b` | CC BY-NC 4.0 | `finch_dataset.json` 36,049,442 (c1e46274), `schemas/database_schemas.yaml` 172,383 (59131dc9), README 16,468 | ingested (no DBs) |
| Spider | HF `xlangai/spider@0c350918`; GitHub `taoyds/spider@b7b5b8c8` | CC BY-SA 4.0 | train parquet 831,359 (cb4b6815), validation parquet 125,887 (c3e2a463), `tables.json` 810,971 (61bb20aa), `train_spider.json` 24,928,884 (c43d0d72), `dev.json` 3,629,512 (30d64a3f) | ingested (no DBs) |
| BIRD Mini-Dev | HF `birdsql/bird_mini_dev@5b256b5a` | CC BY-SA 4.0 | two question files (471,159 + 278,513) for overlap only | manifest_only |
| BookSQL | HF `Exploration-Lab/BookSQL@7d765565` (gated) | CC BY-NC-SA 4.0 | none (public metadata only) | manifest_only (via FINCH) |

In total 67.3 MB was downloaded. Hugging Face LFS checksums were verified for FINCH and the Spider parquet
files. The Spider HF parquet and the authors' GitHub JSON hold identical `(db_id, question, query)`
sequences (7,000 + 1,034).

**Databases were not retrieved.** The first FINCH database request returned HTTP 403 from the corporate
web gateway (McAfee rule *Block Types From Download Media Type Blocklist*, media type
`application/x-sqlite-db`). An AI-recommendation guardrail check returned **DEFER**: no approved policy
source answered the question. So no alternative URL, archive (`spider_data.zip`, `minidev.zip`) or mirror
was tried. The manifests list every database with its URL, size and published checksum: 32 FINCH
databases totalling 923.8 MB were planned; `retails.sqlite` (1.03 GB) was excluded by the ~1.5 GB budget;
the 8 KB `bird.sqlite` placeholder is unused. `verify-local` checks files placed at the documented paths.
`transform` then introspects them with `PRAGMA` and executes every gold query automatically, with no code
change needed.

Spider `train_others` (1,659) and test (2,147) exist only inside `spider_data.zip` and are not ingested.

## 2. Transformation and validation

Each source has its own transformation. It produces one v2 record per valid question (`records.jsonl`),
writes rejects with reasons (`rejected.jsonl`), and writes `db_index.json` (fixture_id → database path).
Every kept record passes `common.records.validate_record`.

* **Schema**: real databases are introspected with `PRAGMA` when present. Otherwise the declared schema
  is used: the FINCH YAML (declared types, PK/FK) or Spider `tables.json` (coarse types mapped to
  TEXT/NUMERIC/DATETIME/BOOLEAN/ANY). `schema.schema_source` records which.
* **Gold validation**: every gold query is run through `EXPLAIN` on an empty, locally built
  schema-only SQLite database. This checks syntax plus table/column/function resolution. Execution
  (`run_sql`, 10 s timeout, read-only, process pool, optional seeded per-DB sampling) is wired in but
  is pending until the databases are available. `exec_ok`, `gates.execution` and `expected_digest`
  are therefore `null`.
* **Difficulty**: Spider uses its official hardness, re-implemented exactly from the parsed SQL; it
  reproduces the published dev distribution 248/446/174/166. FINCH uses a token-level approximation
  of the same rule, which agrees with the official label on 99.8% of Spider queries (99.85% at
  basic/intermediate/advanced granularity).
* **Template family**: `template_family_id = <source>.sk_<sha256(code_struct)[:12]>` (SQL operation
  skeleton). FINCH has 33 databases and Spider 160, so the database already defines `unseen_schema`;
  the skeleton gives 1E a meaningful `unseen_template` unit inside the single BookSQL database.

| Group | Raw | Valid | Rejected (reason) | Exact dedup | After cross-source rule |
|---|---|---|---|---|---|
| FINCH-BookSQL | 68,907 | 68,907 | 0 | 37,712 | 37,712 |
| FINCH-BULL | 4,906 | 4,892 | 14 (non-English text) | 4,858 | 4,858 |
| FINCH-Spider | 1,100 | 1,100 | 0 | 1,100 | 1,100 |
| FINCH-BIRD | 812 | 809 | 3 (EXPLAIN: `hiredate`, `territories` absent in `retail_world`) | 808 | 808 |
| **FINCH total** | 75,725 | 75,708 | 17 | 44,478 | 44,478 |
| Spider (train+dev) | 8,034 | 8,031 | 3 (known gold errors: ORDER BY before INTERSECT ×2, missing `Ref_Company_Types`) | 8,022 | 7,186 |

Figures: `figures/raw_valid_dedup_funnel.svg`, `figures/finch_composition_by_origin.svg`,
`figures/finch_composition_by_db_excl_booksql.svg`, `figures/sql_feature_profile.svg`,
`figures/sql_feature_heatmap.svg`, `figures/difficulty_distribution.svg`.

## 3. Data-quality findings

1. **FINCH lower-cased all identifiers and literals.** Not one of the 75,725 gold queries contains an
   uppercase string literal. One consequence: `STRFTIME('%Y…')` became `'%y…'`, which SQLite 3.49 does
   not support (it returns NULL). That affects 5,710 queries (BookSQL 4,649; BULL 1,022; BIRD 39), and
   584 of them compare it with a four-digit year, so they can never match. Repair T2 restores `%Y`
   inside strftime format literals (default on, original kept in `reference.source_code`).
   Literal values were lower-cased too: 178 of the 836 FINCH-Spider rows that match Spider changed
   literal case (e.g. `'Hartford'` → `'hartford'`), as did 46 of the 62 BIRD Mini-Dev matches. Whether
   these still return the right rows depends on whether FINCH's databases were lower-cased; this can
   only be checked once the databases are available.
2. **Time-relative gold SQL.** 39,386 valid FINCH records use `CURRENT_DATE`/`'now'`: 38,946 of
   68,907 BookSQL rows (56.5%) and 439 BULL rows. Their gold results change with the execution date.
   They are flagged `gates.deterministic = false`; 1E should pin a reference date or exclude them from
   execution-based evaluation.
3. **README inconsistencies.** The README's per-source table (BIRD 1,139, BULL 4,966) sums to 76,112,
   but the JSON holds 812 BIRD and 4,906 BULL rows. Its total, 75,725, matches the JSON.
4. **BULL language.** Questions are English, all 1,296 schema identifiers are ASCII, and literals are
   English except 14 rows with untranslated Chinese names (rejected). BULL is included and flagged as
   Chinese-market data.

## 4. Overlap and duplication

* **Within FINCH**: 31,230 exact duplicates (same database, question and SQL). 31,195 of them are in
  BookSQL (45.3% of its rows); single questions repeat up to 619 times. There are 95 conflicting-label
  groups (same question, different SQL) covering 2,155 records, mostly "smallest expense in <period>"
  with two SQL variants. Within Spider: 9 exact duplicates and 1 conflict group.
* **FINCH-Spider vs Spider**: 836 of 1,100 FINCH-Spider rows match a Spider train (832) or dev (4)
  question on the same database. 804 of those have identical SQL (case/spacing-insensitive); 32 were
  canonically rewritten (`NOT x IN`, `<>`, comma joins). The remaining 264 rows (FINCH partition
  `test`) come from four Spider-test databases. Every Spider train/dev record on the 22 FINCH databases
  (836) is duplicated in FINCH.
* **FINCH-BIRD vs BIRD Mini-Dev**: all 62 questions of the 2025-07 Mini-Dev release on `financial` and
  `debit_card_specializing` are inside FINCH (37 with identical SQL). The 2026 Mini-Dev rewrote its
  questions (2 SQL-only matches).
* **Near duplicates** (MinHash, 5-grams, J ≥ 0.9 on distinct `intent_norm`; 51,521 texts): 99 pairs.
  89 are within BookSQL and 2 are FINCH-Spider↔Spider; 75 also have SQL Jaccard ≥ 0.9.

`overlap.csv` lists cross-source matches, near-duplicates and conflicts by id only (3,060 rows).
Per-record flags for 1E are in `data/interim/<source>/overlap_flags.jsonl`.

## 5. Licence implications

FINCH is CC BY-NC 4.0, but its rows inherit upstream terms: BookSQL is CC BY-NC-SA 4.0 and its gate
agreement forbids further sharing; Spider and BIRD are CC BY-SA 4.0. Re-licensing BY-SA material as
BY-NC (without ShareAlike) is not compatible. We therefore treat every FINCH row under its most
restrictive upstream terms: non-commercial, ShareAlike, no re-distribution. All terms permit training
for non-commercial academic research with attribution.

**Commit to git:** manifests, configs, scripts, tests, task ids, aggregate JSON/CSV and figures.
**Never commit:** questions, SQL, schemas or databases (`data/raw`, `data/interim` are git-ignored).
The three sample records per group in the profile JSON are documentation quotations with attribution;
drop them if a stricter reading of the BookSQL gate is preferred.

## 6. Recommendations for 1E

1. **Database-level disjointness for RQ1**: exclude the 22 FINCH-financial databases from the Spider
   general corpus (−836 records → 7,186), and keep those rows in FINCH only.
2. **Deduplicate** exact duplicates (keep the lowest `task_id`) and exclude or adjudicate the 95
   conflict groups.
3. **Advisory targets (double counting)**: BookSQL is part of FINCH. "BookSQL 5,000" should be a
   skeleton-stratified sample of the 37,712 de-duplicated FINCH-BookSQL rows, preferring deterministic
   questions. "FINCH 8,000" can then only mean non-BookSQL FINCH rows: 6,766 after dedup, or 6,203
   after the reservation below (5,939 if the Spider-test databases are also held out, and 245
   `retails` rows cannot be execution-validated within the download plan). The 8,000 target is not
   reachable; top up with synthetic v2 or re-balance towards BookSQL. "Spider 5,000" is a sample of
   the 7,186.
4. **Reserved FINCH evaluation (C §8.2, ~500, database level)**: hold out the six BIRD-origin databases
   `financial` (106), `debit_card_specializing` (64), `regional_sales` (163), `retail_world` (43),
   `sales` (107) and `sales_in_weather` (80), giving **563** de-duplicated questions. These databases
   are absent from Spider train/dev and BookSQL, cover banking and retail, and contain the 62 Mini-Dev
   overlaps, so holding them out also prevents BIRD-evaluation contamination. The four Spider-test
   databases (`customers_and_orders`, `e_commerce`, `real_estate_rentals`, `restaurant_bills`; 264
   rows) form a secondary unseen-schema slice.
5. **Before freezing**: obtain the databases through a policy-compliant route (InfoSec Consultation),
   run `verify-local` and re-run `transform`. That replaces declared schemas with introspected ones,
   fills `exec_ok`/`expected_digest`, and settles the lower-casing question (§3.1).

## 7. Reproduce

```bash
export PYTHONPATH=src; P=.venv-py313/bin/python
$P -m fincode_synth.ingest.finch download && $P -m fincode_synth.ingest.finch transform && $P -m fincode_synth.ingest.finch profile
$P -m fincode_synth.ingest.spider download && $P -m fincode_synth.ingest.spider transform && $P -m fincode_synth.ingest.spider profile
$P -m fincode_synth.ingest.bird manifest && $P -m fincode_synth.ingest.booksql manifest
$P -m fincode_synth.ingest.sql_overlap && $P -m fincode_synth.ingest.sql_report
```

*Citations*: Singh, Sarmah & Pasquali (2025) FINCH, CIKM 2025 workshop; Yu et al. (2018) Spider, EMNLP;
Li et al. (2023) BIRD, NeurIPS D&B; Kumar et al. (2024) BookSQL, NAACL.
