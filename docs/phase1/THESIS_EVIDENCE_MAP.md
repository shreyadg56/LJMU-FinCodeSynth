# Thesis evidence map – marker feedback → Phase 1 evidence

Purpose: show, item by item, which examiner concern each Phase 1 artefact answers, where the evidence is, and what
is still open. Sources of the concerns:
* the marker sheet (criteria C1–C8 with first-marker FM and second-marker SM comments), as quoted in
  *FinCodeSynth Expanded Thesis Feedback* pp. 2–3;
* the dataset-evidence checklist and EDA requirements in *LJMU Thesis Feedback* pp. 8–12 and the expanded
  feedback pp. 5–6, 15–16 and 23–24;
* Phase 1 plan §13 (1A–1F) in *FinCodeSynth – Dataset Curation Options*.

Status values:
* **closed** – the evidence exists in the repository and can be cited;
* **partially closed** – the dataset part is done, the rest needs Phase 2 or the thesis rewrite;
* **open** – not addressed by Phase 1, with the reason.

Paths are relative to the repository root.

## 1. Marker criteria (C1–C8)

| Criterion (weight) | Second-marker concern (paraphrased) | Phase 1 evidence | Status | Thesis section fed |
|---|---|---|---|---|
| C1 Structure, presentation (5%) | sections present but not at a suitable depth | Not a dataset issue. The docs below supply depth for the data chapters: `docs/phase1/METHODOLOGY.md`, `reports/phase1f/EDA_Report.md`. | open (thesis rewrite) | all |
| C2 Introduction (10%) | problem, aim and objectives not identified or justified | Objective 1 now has measurable evidence: dataset statistics, quality analysis and a frozen benchmark (§4 below). A narrower problem statement is a writing task. | partially closed | Ch. 1 |
| C3 Literature review (15%) | incomplete, not systematic | Dataset-related literature is grounded: every source has a citation, version and licence (`docs/phase1/DATASET_MANIFEST.md`, `THIRD_PARTY_NOTICES.md`). A systematic review protocol is outside Phase 1. | open (thesis rewrite) | Ch. 2 |
| C4 Research methods (20%) | methodology inappropriate or poorly articulated | Data methodology fully operationalised:<br>• `docs/phase1/DESIGN.md` – keys, sandbox, comparison, schema, gates, partitioning;<br>• `docs/phase1/METHODOLOGY.md` – the 10-step pipeline with an implementing module per step;<br>• `docs/phase1/REPRODUCIBILITY.md`.<br>Model and experiment methods are Phase 2. | partially closed | Ch. 3 §3.4–3.6 |
| C5 Experiments, implementation (20%) | implementation evidence basic | Implemented and tested pipeline: 1A audit, 1B ingestion of 8 public sources (plus manifests for 3 more), 1C synthetic generator, 1D paired benchmark, 1E curation and freeze, 1F EDA. Test suite in `tests/`. Independent verification in `reports/phase1_review/`. Model training and tuning are Phase 2. | partially closed | Ch. 4 §4.3–4.4 |
| C6 Results, analysis (15%) | results not satisfactory; illustrative not measured | Measured dataset results:<br>• `reports/phase1a/Dataset_Audit_Report.md` – v1 leakage and duplication;<br>• `reports/phase1e/Curation_Report.md` – quality, deduplication and leakage;<br>• `reports/phase1f/EDA_Report.md` – EDA.<br>Model results are Phase 2. | partially closed | Ch. 4, Ch. 5 |
| C7 Conclusion (10%) | achievement of objectives not fully addressed | Objective 1 can now be concluded against evidence (§4). Other objectives depend on Phase 2. | partially closed | Ch. 6 |
| C8 Citations (5%) | some outdated or non-reliable sources | Dataset citations standardised in `DATASET_MANIFEST.md` and `THIRD_PARTY_NOTICES.md`. The reference list itself is a writing task. | partially closed | References |

## 2. Dataset-evidence checklist

| Item | Evidence | Status |
|---|---|---|
| Dataset names and versions | `docs/phase1/DATASET_MANIFEST.md` D.1 (pinned revisions); `data/manifests/*.json` | closed |
| Original and cleaned counts | DATASET_MANIFEST D.1 (raw → cleaned → curated); `reports/phase1f/tables/quality_by_source.csv`; 1E funnel (`reports/phase1e/Curation_Report.md` §4) | closed |
| Number of financial examples | EDA §2 (`composition.csv`: finance pools, paired slice) | closed |
| SQL/Python split | EDA §2; `data/curated/v2.0/FROZEN_MANIFEST.json` `counts` | closed |
| Train/validation/test counts | EDA §2, §9; `reports/phase1e/split_summary.csv` | closed |
| Schema-level partition details | METHODOLOGY §9; EDA §6 (`schema_by_group.csv`, `schema_databases.csv`); 1E report §5 | closed |
| Complexity distribution | EDA §4 (`complexity_by_group.csv`, figures `complexity_simple_multi.svg`, `ops_hist_*.svg`) | closed |
| Quality-assessment results | 1E §3 (`quality_gate_summary.json`); EDA §7 (`gate_outcomes_by_source.csv`) | closed |
| Duplicate and leakage results | 1E §4, §6 (`dedup_report.json`, `leakage_report.csv`); EDA §7 and `leakage_recheck.csv`; independent re-check in `reports/phase1_review/independent_leakage_checks.csv` | closed |
| Validated sample records | `docs/phase1/SAMPLE_RECORDS.md` (Appendix B) | closed |
| Licensing and provenance | DATASET_MANIFEST; `THIRD_PARTY_NOTICES.md`; `docs/phase1/DATASET_CARD_v2.md` | closed |

## 3. EDA and preprocessing requirements

| Requirement | Evidence | Status |
|---|---|---|
| Empirical EDA, not a taxonomy | `reports/phase1f/EDA_Report.md`; executed `notebooks/02_curated_dataset_eda.ipynb`; `reports/phase1f/eda_statistics.json` | closed |
| Composition by source and language | EDA §2 | closed |
| Task distribution | EDA §3 | closed |
| Complexity (simple vs multi-operation) | EDA §4 | closed |
| NL and schema-context token lengths; code lengths | EDA §5 | closed |
| Schema tables, columns, relationships | EDA §6 | closed |
| Invalid, duplicate, incomplete counts | EDA §7; 1B rejection files; 1E exclusions (`reports/phase1e/exclusions.csv.gz`) | closed |
| Financial-terminology frequency and coverage | EDA §8 (lexicon `terminology_lexicon.csv`) | closed |
| Train/validation/test distributions | EDA §9 (Jensen–Shannon divergence, `partition_divergence.csv`) | closed |
| Before/after preprocessing examples | METHODOLOGY §11:<br>• v1 vs v2 record;<br>• FINCH `%y` → `%Y` repair (illustrated; FINCH text not redistributed);<br>• UCI anomaly treatment;<br>• ambiguity resolved by context. | closed |
| Invalid-record rules; missing metadata | 1B rejection reasons (`data/interim/<source>/rejected.jsonl`, summarised in the 1B reports); gates `metadata_completeness`, `provenance` (DESIGN §7) | closed |
| Abbreviation handling and paraphrase generation | six intent styles incl. `abbreviated` and `ambiguous` (DESIGN §6); every label and rule a variant relies on is in the model input (`label_grounding` gate); EDA §10 | closed |
| How reference correctness is established | independent oracles plus sandbox re-execution (METHODOLOGY §6; 1E §3); external gold `EXPLAIN`-only (LIMITATIONS §1) | closed (external: disclosed limitation) |
| Near-duplicate detection | DESIGN §4; METHODOLOGY §8; 1E §4 | closed |
| Bias and leakage effects | 1A (v1: 923 of 1,200 test records with an exact reference in train); 1E leakage acceptance; LIMITATIONS §2–§5 | closed |
| Do not lower-case identifiers or financial codes | DESIGN §3, §4; METHODOLOGY §4 | closed |
| How heterogeneous sources become one corpus | METHODOLOGY §5 (unified record schema; per-source mapping) | closed |
| Dataset card(s) and methodology documentation | `docs/phase1/DATASET_CARD_v2.md`, `METHODOLOGY.md`, `DESIGN.md`; v1 card relabelled | closed |
| Validation set used only for tuning/selection | split design (METHODOLOGY §9) | closed |
| Freeze the benchmark | `data/curated/v2.0/FROZEN_MANIFEST.json`; `curation.freeze --verify` | closed |
| v1 baseline re-scored on the independent benchmark | needs trained models | open (Phase 2) |
| Limitations disclosed | `docs/phase1/LIMITATIONS.md` | closed |
| Ethics: public or synthetic data only, no client identifiers | DATASET_CARD_v2 (ethics section); all sources public or synthetic | closed |
| Do not train before the audit is complete | 1A completed and committed before 1B–1F (git history) | closed |

## 4. Objective 1 evidence

Objective 1: *develop and validate a benchmark dataset incorporating financial terminology, schema metadata and
executable reference solutions.*

| Element of the objective | Evidence |
|---|---|
| Benchmark dataset | Frozen curated v2.0: 13 pools, 5 evaluation slices and 2 views, per-record hashes (`FROZEN_MANIFEST.json`) |
| Financial terminology | Lexicon coverage by corpus and slice (EDA §8) |
| Schema metadata | Typed columns, keys, units, additivity, business context and definitions for every internal record (EDA §6; DESIGN §6) |
| Executable reference solutions | All internal references re-executed on every listed fixture and equal to independent-oracle outputs (1E §3; review check 3) |
| Validated | 13 quality gates; 0 leakage overlaps; independent adversarial review with all major findings fixed (§5) |

## 5. Independent review findings (`reports/phase1_review/Phase1_Verification_Report.md`)

| Finding | Resolution | Status |
|---|---|---|
| M1 Python sandbox escape | fork-per-job template, audit hook, static policy, limits, minimal environment (DESIGN §5.2; `tests/test_phase1_sandbox.py`) | closed; OS-level sandbox recommended for Phase 2 (LIMITATIONS §6) |
| M2 ungrounded output labels | `label_grounding` gate in generators and 1E; definitions in `business_context` | closed |
| M3 JSON Schema rejects frozen records | `datetime`/`null` logical types; validator enforces them; every frozen record tested | closed |
| m1 fixtures not pinned | `inputs_sha256` in the manifest, checked by `--verify` | closed |
| m2 stale provenance commit | `code_dirty` flag; freeze refuses a dirty code tree | closed |
| m3 stale FINCH `code_norm` | keys recomputed at curation | closed |
| m4 NULL group keys in eight ecommerce families | no stored answer affected | documented (LIMITATIONS §5) |
| m5 case-insensitive Spider matches | trivial queries | documented (LIMITATIONS §2) |
| m6 ground-truth gate contract | DESIGN §7 scoped to internal records | closed |
| m7 non-deterministic training rows | flagged, training only | documented |
| m8 SQL memory | `SQLITE_LIMIT_LENGTH` | closed |
| m9 shared prompts differing by as-of date | valid, documented | documented |
| m10 quoted external samples | FINCH samples ids-only; `THIRD_PARTY_NOTICES.md` | closed |
| m11 shared UCI classifier | documented | documented |
| m12 pre-partition counts | report wording | closed |

## 6. Thesis placement

| Thesis section | Artefacts |
|---|---|
| Ch. 3 §3.4 Dataset selection and provenance | METHODOLOGY §2; DATASET_MANIFEST (Appendix D); `data/manifests/` |
| Ch. 3 §3.5 Curation and preprocessing | METHODOLOGY §3–§8, §11; DESIGN §4–§7; 1B and 1E reports |
| Ch. 3 §3.6 Partitioning and leakage prevention | METHODOLOGY §9–§10; DESIGN §8; 1E report §5–§6; LIMITATIONS |
| Ch. 4 §4.3 Exploratory data analysis | `reports/phase1f/EDA_Report.md` and figures; notebook 02 |
| Ch. 4 §4.4 Dataset preparation and validation | 1A audit (v1 baseline evidence); 1C/1D notes; 1E report; review report |
| Appendix B Dataset description and sample records | `docs/phase1/SAMPLE_RECORDS.md`; `docs/phase1/DATASET_CARD_v2.md` |
| Appendix D Dataset manifest | `docs/phase1/DATASET_MANIFEST.md` |
| Reproducibility statement | `docs/phase1/REPRODUCIBILITY.md` |
