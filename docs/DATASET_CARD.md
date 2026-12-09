# FinCodeSynth Synthetic Dataset Card (v1)

> **This card describes the original v1 corpus** (8,000 template-generated records, random 70/15/15 split).
> v1 is retained as a development fixture and in-template baseline. The Phase 1A audit found that 923 of
> 1,200 test records have an exact reference in training and that the duplicate excess is 73.3%
> (`reports/phase1a/Dataset_Audit_Report.md`). The benchmark used for the thesis results is **FinCodeSynth
> curated v2.0**, described in [`docs/phase1/DATASET_CARD_v2.md`](phase1/DATASET_CARD_v2.md).

## Dataset name
FinCodeSynth Synthetic Finance NL-to-Code Corpus v1.0

## Dataset summary
The corpus contains 8,000 synthetic examples for natural-language-to-code generation in financial data pipelines:

- 5,000 natural-language-to-SQL examples.
- 3,000 natural-language-to-Python/Pandas examples.
- 70/15/15 train, validation and test splits.
- Synthetic CSV fixtures and a SQLite database for execution-based evaluation.

## Motivation
The dataset supports research into domain-adapted code generation for finance, where analyst requests must be converted into auditable Python or SQL for tasks such as cleaning, aggregation, joining, reporting, and validation.

## Intended uses

- Master's thesis experiments.
- Baseline comparison between retrieval models and transformer-based code models.
- Testing exact-match, lexical similarity, syntax validity, and execution correctness metrics.
- Demonstrating schema grounding and auditability.

## Out-of-scope uses

- Production financial reporting without human review.
- Regulatory submissions.
- Real trading, lending, credit, or customer-impacting decisions.
- Performance claims about proprietary financial institution data.

## Data generation
Records were generated from finance-specific templates covering retail sales, banking accounts, trades, ledgers, credit risk exposures, loans, and regulatory reporting. Randomisation is deterministic from a seed. The source generator is `src/fincode_synth/data/generate_synthetic_dataset.py`.

## Known limitations

- Synthetic distribution may not match real analyst queries.
- Formula templates simplify regulatory and accounting rules.
- Some examples intentionally test syntax and schema matching rather than deep semantic finance reasoning.
- Execution correctness is strongest for SQL examples against the provided SQLite fixture; Python snippets are mainly syntax-checked and reviewed by pattern.

## Ethical and governance notes
The dataset does not include personal information or real customer records. Generated examples should still be reviewed before publication to ensure they do not imply operational use in regulated settings.
