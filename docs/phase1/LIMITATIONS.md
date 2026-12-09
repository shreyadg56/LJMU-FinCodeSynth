# Limitations of the Phase 1 dataset work (FinCodeSynth curated v2.0)

Thesis placement: Chapter 3 §3.6 (threats to validity of the data design) and Chapter 6 limitations. Each item
says what is limited, why, how large the effect is (with the artefact it is measured in), and what the thesis may
and may not claim as a result. Items are ordered by their effect on the research questions.

## 1. External SQL was compiled, never executed

* **What.** FINCH and Spider gold SQL was checked with `EXPLAIN` against schema-only SQLite databases rebuilt
  from the published schemas. It was not executed, because the corporate gateway blocked the SQLite database
  files (`data/manifests/finch.json`, `data/manifests/spider.json`; HTTP 403 "Media Type Blocked").
* **Size.** `execution = not_verified` for all 20,133 curated FINCH, Spider, MBPP and DS-1000 records; FINCH
  finance records (11,736) also have `financial_correctness = not_verified`
  (`reports/phase1e/quality_gate_summary.json`). 1,133 curated FINCH records carry a repaired gold query
  (`gold_sql_repaired`, STRFTIME `'%y'` → `'%Y'`), whose literal case also cannot be checked without the databases.
* **Consequence.** FINCH and Spider are **weak-label training data** (structure and vocabulary, not verified
  answers). Execution-based scores on the `external` FINCH slice need the databases first. DESIGN.md §7 scopes the
  `ground_truth` gate to internal records for this reason. All headline evaluation slices (`unseen_schema`,
  `unseen_template`, `in_distribution`, `paired_real_world`) consist of internal records with independent-oracle
  expected outputs, so they are unaffected.

## 2. Third-party benchmark constraints

* **Licences.** FINCH is CC BY-NC 4.0 and may not be redistributed; its BookSQL rows (CC BY-NC-SA 4.0, gated)
  must not be shared further. The release therefore stores external records as id + SHA-256 manifests and rebuilds
  them from a local download (`data/curated/v2.0/external/`, `THIRD_PARTY_NOTICES.md`). Anyone reproducing the
  corpus must obtain FINCH (and accept the BookSQL terms) themselves. Use is limited to non-commercial research.
* **MBPP.** The 492 official MBPP test problems sit in `general_python.train`
  (`reports/phase1f/tables/upstream_split_by_pool.csv`). MBPP is a plain-Python regulariser, not an evaluation
  set: **MBPP scores must not be reported**.
* **DS-1000** is evaluation-only and must be scored with its official harness (`tests = []`). Some references
  violate the project sandbox policy (flag `sandbox_policy_violation`).
* **Near-identical trivial queries.** The independent review found 12 evaluation and 6 validation records whose
  SQL equals a Spider training query up to identifier case (e.g. `SELECT AVG(x) FROM t`). The databases differ
  and the queries are trivial, but `code_norm` does not fold identifier case
  (`reports/phase1_review/Phase1_Verification_Report.md`, m5).
* **Pre-training contamination.** No scan was made for overlap with the pre-training data of the models to be
  fine-tuned. Spider, CoNaLa, MBPP and DS-1000 are public and probably seen by code models. The headline slices
  (synthetic and paired) were generated for this project and cannot be in any pre-training corpus, which is why they
  carry the main claims.

## 3. Coverage and size

* **CoNaLa shortfall.** 508 curated Pandas pairs against an advisory target of 3,000. The R1/R2 Pandas filter
  at mined probability ≥ 0.5 yields only 592 pairs, and a lower threshold admits weakly aligned pairs
  (`reports/phase1e/Curation_Report.md` §7, advisory table).
* **FINCH non-BookSQL.** 5,910 against a target of 8,000. Once BookSQL is counted separately and the evaluation
  databases are reserved, 8,000 is unreachable (same table).
* **Unequal arms.** `general_sql` (Spider) is much larger than `general_python` (CoNaLa + MBPP), and the finance
  Pandas pool is synthetic only. Domain-agnostic versus finance-specific comparisons (RQ1) must therefore control for
  training-set size, e.g. by sub-sampling to equal budgets.
* **Thin cells.** `treasury_trading` has no validation records, and the `requires_clarification` ambiguity status
  is defined but unused (every ambiguous internal variant is `resolved_by_context`).

## 4. Realism of the internal data

* **Synthetic schemas and rules.** Synthetic v2 has eight databases with typed keys, effective-dated reference
  data, documented edge cases and 115 business rules (`data/synthetic/v2/business_rules.md`). It is still
  generated: value distributions, error rates and naming are designed, not observed. It exercises financial logic
  but does not measure performance on any real company's ledger.
* **Illustrative regulation.** Regulatory limits and thresholds are illustrative teaching values. The ECL measure
  is a labelled synthetic proxy (`RSK-ECL-01`), not an IFRS 9 expected credit loss. Results must not be presented
  as regulatory-grade.
* **Real-data slices.** The paired benchmark uses real UCI and SEC data, but on six fixtures: three samples per
  source, one of them hand-made edge cases. SEC covers 28 filers, FY2021–FY2024 (`reports/phase1d/`).
* **UCI provenance.** The official UCI zip was blocked, so a pinned Hugging Face mirror was used. It was checked
  against the UCI metadata (rows, columns, period, sheet sizes); byte identity with the UCI file is unverified
  (`data/manifests/uci_online_retail_ii.json`).
* **Shared classifier.** The UCI `stock_code_types` dimension and the UCI oracles both use the same stock-code
  classifier (`paired/sources/_uci_common.classify_stock_code`). A classification error would be invisible to the
  oracle check. The rule is documented (UCI-004, UCI-027) and its edge cases are tested, but it was not
  hand-labelled (review m11).
* **Edge-case view.** `financial_edge_case` is a view of held-out records that are also scored on a hand-made edge
  fixture. Its breadth is limited to the anomalies those fixtures contain (cancellations, NULLs, duplicates, FX
  gaps, sign conventions, restatements). It is not a separate population.

## 5. Ground truth and task specification

* **Independent, not infallible.** Each internal expected output comes from a separate pure-Python oracle and
  agrees with both references on every listed fixture. The oracle and the references were written in the same
  project, so a shared misreading of a rule would agree with itself. Mitigations:
  * three oracles were checked by hand in the independent review;
  * edge fixtures are designed so that plausible-but-wrong references fail (`reports/phase1d/*_notes.md`).
* **Label grounding.** The independent review found output labels that the model input never stated (M2). This
  is now a hard gate (`label_grounding`, `fincode_synth.tasks.grounding`): every label a reference writes into its
  output must appear in the intent or in `business_context.definitions`. The gate checks labels only. Whether a
  `resolved_by_context` variant states every *parameter* (e.g. a threshold) was reviewed by hand for the flagged
  templates only, not exhaustively.
* **NULL group keys.** In eight `ecommerce_orders` families, SQL `GROUP BY` keeps a NULL `SalesChannel` group that
  Pandas `groupby` drops. This shows only on the unlisted `ecommerce_orders__quality` fixture, so no stored answer
  is affected. A prediction is scored only on listed fixtures (review m4).
* **Shared prompts.** 28 prompt texts are shared by families that differ only in `business_context.as_of_date`.
  The model input differs, so this is valid, but a model that ignores the context date will fail them (review m9).
* **No human review.** No human annotator reviewed intents or references. The review rubric in the curation
  options document was not applied. Paraphrases are template-generated in six styles, not crowd-sourced.
* **Non-deterministic training rows.** 958 training records (956 FINCH, 2 CoNaLa) depend on the clock or
  randomness. They are kept for structural coverage and flagged `nondeterministic_reference`; none are in
  validation or test (`reports/phase1e/Curation_Report.md` §8).

## 6. Measurement and tooling

* **Sandbox.** The Python sandbox is an in-process defence-in-depth boundary: a fork per job, an audit hook, an
  import and attribute policy, resource limits and a minimal environment (DESIGN.md §5.2). It is tested on macOS
  only. Phase 2 should also wrap it in an OS-level sandbox (container, `bwrap`/`nsjail`, or `sandbox-exec`) before
  running large volumes of model-generated code.
* **Lexicon and complexity metrics.** The terminology lexicon is hand-built. The complexity counter counts
  syntactic operations (SQL clauses and functions; Pandas method calls and masks), not semantic difficulty
  (`reports/phase1f/EDA_Report.md` §13).
* **Token counts.** Lengths use a documented regex tokeniser, not the tokeniser of the eventual model. Model-specific
  truncation must be re-measured in Phase 2.

## 7. What the thesis can claim

* A reproducible, frozen, leakage-checked dataset: 0 prohibited overlaps on every check, byte-deterministic rebuild,
  and per-record hashes.
* Independent-oracle ground truth for all 5,932 internal records, re-executed on every listed fixture.
* Documented provenance, licences and quality outcomes for every source.

It cannot claim:
* verified correctness of FINCH or Spider gold SQL;
* coverage of real enterprise schemas beyond UCI and SEC;
* human-validated intents;
* contamination-free results on the public benchmarks.
