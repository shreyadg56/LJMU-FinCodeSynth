# CodeT5 experiments – measured results

Regenerate: `PYTHONPATH=src python -m fincode_synth.models.codet5_analysis`.

## Key findings

* R0: FC 0/3294 = 0.0% (95% CI 0.0%–0.1%); SQL 0.0%, Python 0.0%.
* G-basic: FC 1/3294 = 0.0% (95% CI 0.0%–0.2%); SQL 0.1%, Python 0.0%.
* F-basic: FC 9/3294 = 0.3% (95% CI 0.1%–0.5%); SQL 0.4%, Python 0.1%.
* G-enh: FC 0/3294 = 0.0% (95% CI 0.0%–0.1%); SQL 0.0%, Python 0.0%.
* F-enh: FC 5/3294 = 0.2% (95% CI 0.1%–0.4%); SQL 0.2%, Python 0.1%.
* RQ1 F-basic vs G-basic (finance adaptation, basic schema): Δ FC +0.2 pp on 3294 paired tasks, McNemar p 0.0215, cluster-bootstrap 95% CI [+0.0, +0.5] pp → improvement (protocol rule: p < 0.05 and CI excludes 0).
* RQ1 F-enh vs G-enh (finance adaptation, enhanced grounding): Δ FC +0.2 pp on 3294 paired tasks, McNemar p 0.0625, cluster-bootstrap 95% CI [+0.0, +0.4] pp → inconclusive (protocol rule: p < 0.05 and CI excludes 0).
* RQ3 G-enh vs G-basic (grounding, general-data model): Δ FC -0.0 pp on 3294 paired tasks, McNemar p 1, cluster-bootstrap 95% CI [-0.1, +0.0] pp → inconclusive (protocol rule: p < 0.05 and CI excludes 0).
* RQ3 F-enh vs F-basic (grounding, finance-adapted model): Δ FC -0.1 pp on 3294 paired tasks, McNemar p 0.219, cluster-bootstrap 95% CI [-0.3, +0.0] pp → inconclusive (protocol rule: p < 0.05 and CI excludes 0).
* RQ3 F-enh vs G-basic (combined approach vs general basic): Δ FC +0.1 pp on 3294 paired tasks, McNemar p 0.125, cluster-bootstrap 95% CI [+0.0, +0.3] pp → inconclusive (protocol rule: p < 0.05 and CI excludes 0).
* baseline F-enh vs R0 (best-practice model vs retrieval): Δ FC +0.2 pp on 3294 paired tasks, McNemar p 0.0625, cluster-bootstrap 95% CI [+0.0, +0.4] pp → inconclusive (protocol rule: p < 0.05 and CI excludes 0).
* Target cap: 2274 of 3294 shared-set references exceed 256 tokens; on the 1020 that fit, FC is R0 0/1020, G-basic 1/1020, F-basic 9/1020, G-enh 0/1020, F-enh 5/1020.
* FINCH constant-query floor: SELECT 0 0/479, SELECT NULL 0/479, SELECT 1 2/479.
* FINCH SQL slice, F-basic vs G-basic: 66 vs 91 passes of 479 (Δ -5.2 pp, McNemar p <0.001, CI [-8.1, -2.5] pp) → regression.
* FINCH SQL slice, F-enh vs G-enh: 63 vs 88 passes of 479 (Δ -5.2 pp, McNemar p <0.001, CI [-8.1, -2.3] pp) → regression.
* FINCH SQL slice, G-enh vs G-basic: 88 vs 91 passes of 479 (Δ -0.6 pp, McNemar p 0.711, CI [-2.9, +1.5] pp) → inconclusive.
* FINCH SQL slice, F-enh vs F-basic: 63 vs 66 passes of 479 (Δ -0.6 pp, McNemar p 0.749, CI [-3.1, +2.1] pp) → inconclusive.
* FINCH SQL slice, F-enh vs G-basic: 63 vs 91 passes of 479 (Δ -5.8 pp, McNemar p <0.001, CI [-8.6, -3.3] pp) → regression.
* FINCH SQL slice, F-enh vs R0: 63 vs 0 passes of 479 (Δ +13.2 pp, McNemar p <0.001, CI [+10.0, +16.3] pp) → improvement.

## Table T1. Run configuration (matched across model configurations)

| setting | value |
|---|---|
| base model | Salesforce/codet5-small (reports/phase2/models/model_sources.json) |
| update steps / F shared general steps | 1000 / 500 |
| batch size / learning rate | 16 / 0.0005 |
| optimiser / schedule | AdamW(weight_decay=0.01) / linear, warmup 5% |
| max source / target tokens | 768 / 256 |
| seed / precision | 42 / fp32 |
| decoding | greedy, first candidate only, no test-based selection |
| data | curated v2.0 sha256 92e475e8cd410f6b… |
| hardware | Apple M4 Pro, 48 GB, mps |
| code version | 28bd787af9fe |

From reports/phase2/codet5/run_config.json.

## Table T2. Tuning sweep (validation only; every trial recorded)

| trial | lr | steps | G val loss | F val loss | val FC (all) | val FC k/n | runtime s | status |
|---|---|---|---|---|---|---|---|---|
| F-basic-lr5e-05-s300 | 5e-05 | 300 | 1.9856 | 1.561 | 0.0% | 0/282 | 399.3 | completed |
| F-basic-lr0.0002-s300 | 0.0002 | 300 | 1.9017 | 1.1713 | 0.0% | 0/282 | 481.2 | completed |
| F-basic-lr0.0005-s300 | 0.0005 | 300 | 1.9895 | 1.0831 | 0.0% | 0/282 | 440.8 | completed |

Selection rule: highest validation FC, ties broken by lower F validation loss (tuning_selection.json). All trials scored 0 validation FC, so the tie-break chose the learning rate.

## Table T3b. FC on shared-set tasks whose reference fits the 256-token target cap (n = 1020 of 3294)

| config | SQL FC | Python FC | All FC [95% Wilson] |
|---|---|---|---|
| R0 | 0/534 = 0.0% [0.0%, 0.7%] | 0/486 = 0.0% [0.0%, 0.8%] | 0/1020 = 0.0% [0.0%, 0.4%] |
| G-basic | 1/534 = 0.2% [0.0%, 1.1%] | 0/486 = 0.0% [0.0%, 0.8%] | 1/1020 = 0.1% [0.0%, 0.6%] |
| F-basic | 7/534 = 1.3% [0.6%, 2.7%] | 2/486 = 0.4% [0.1%, 1.5%] | 9/1020 = 0.9% [0.5%, 1.7%] |
| G-enh | 0/534 = 0.0% [0.0%, 0.7%] | 0/486 = 0.0% [0.0%, 0.8%] | 0/1020 = 0.0% [0.0%, 0.4%] |
| F-enh | 4/534 = 0.7% [0.3%, 1.9%] | 1/486 = 0.2% [0.0%, 1.2%] | 5/1020 = 0.5% [0.2%, 1.1%] |

Longer references are truncated in training labels and cannot be generated in full under the cap (known limitation, run_config.json).

## Table T3. Headline: top-1 functional correctness on the shared test set (n = 3294)

| config | SQL FC | Python FC | All FC [95% Wilson] | SV (all) | EM (all) |
|---|---|---|---|---|---|
| R0 | 0/1647 = 0.0% [0.0%, 0.2%] | 0/1647 = 0.0% [0.0%, 0.2%] | 0/3294 = 0.0% [0.0%, 0.1%] | – | 0.0% |
| G-basic | 1/1647 = 0.1% [0.0%, 0.3%] | 0/1647 = 0.0% [0.0%, 0.2%] | 1/3294 = 0.0% [0.0%, 0.2%] | 43.0% | 0.0% |
| F-basic | 7/1647 = 0.4% [0.2%, 0.9%] | 2/1647 = 0.1% [0.0%, 0.4%] | 9/3294 = 0.3% [0.1%, 0.5%] | 36.7% | 0.1% |
| G-enh | 0/1647 = 0.0% [0.0%, 0.2%] | 0/1647 = 0.0% [0.0%, 0.2%] | 0/3294 = 0.0% [0.0%, 0.1%] | 19.9% | 0.0% |
| F-enh | 4/1647 = 0.2% [0.1%, 0.6%] | 1/1647 = 0.1% [0.0%, 0.3%] | 5/3294 = 0.2% [0.1%, 0.4%] | 35.8% | 0.0% |

Shared set = internal executable test tasks scored by every configuration. R0 = training-only TF-IDF retrieval.

## Table T4. Paired comparisons (same tasks): RQ1 finance adaptation, RQ3 grounding

| RQ | comparison | lang | n | passes | Δ FC | 95% cluster bootstrap | discordant a/b | McNemar p |
|---|---|---|---|---|---|---|---|---|
| RQ1 | F-basic vs G-basic | sql | 1647 | 7 vs 1 | +0.4 pp | [+0.0, +0.9] | 7/1 | 0.0703 |
| RQ1 | F-basic vs G-basic | python | 1647 | 2 vs 0 | +0.1 pp | [+0.0, +0.4] | 2/0 | 0.5 |
| RQ1 | F-basic vs G-basic | all | 3294 | 9 vs 1 | +0.2 pp | [+0.0, +0.5] | 9/1 | 0.0215 |
| RQ1 | F-enh vs G-enh | sql | 1647 | 4 vs 0 | +0.2 pp | [+0.0, +0.6] | 4/0 | 0.125 |
| RQ1 | F-enh vs G-enh | python | 1647 | 1 vs 0 | +0.1 pp | [+0.0, +0.2] | 1/0 | 1 |
| RQ1 | F-enh vs G-enh | all | 3294 | 5 vs 0 | +0.2 pp | [+0.0, +0.4] | 5/0 | 0.0625 |
| RQ3 | G-enh vs G-basic | sql | 1647 | 0 vs 1 | -0.1 pp | [-0.2, +0.0] | 0/1 | 1 |
| RQ3 | G-enh vs G-basic | python | 1647 | 0 vs 0 | +0.0 pp | [+0.0, +0.0] | 0/0 | 1 |
| RQ3 | G-enh vs G-basic | all | 3294 | 0 vs 1 | -0.0 pp | [-0.1, +0.0] | 0/1 | 1 |
| RQ3 | F-enh vs F-basic | sql | 1647 | 4 vs 7 | -0.2 pp | [-0.5, +0.0] | 1/4 | 0.375 |
| RQ3 | F-enh vs F-basic | python | 1647 | 1 vs 2 | -0.1 pp | [-0.2, +0.0] | 0/1 | 1 |
| RQ3 | F-enh vs F-basic | all | 3294 | 5 vs 9 | -0.1 pp | [-0.3, +0.0] | 1/5 | 0.219 |
| RQ3 | F-enh vs G-basic | sql | 1647 | 4 vs 1 | +0.2 pp | [+0.0, +0.5] | 3/0 | 0.25 |
| RQ3 | F-enh vs G-basic | python | 1647 | 1 vs 0 | +0.1 pp | [+0.0, +0.2] | 1/0 | 1 |
| RQ3 | F-enh vs G-basic | all | 3294 | 5 vs 1 | +0.1 pp | [+0.0, +0.3] | 4/0 | 0.125 |
| baseline | F-enh vs R0 | sql | 1647 | 4 vs 0 | +0.2 pp | [+0.0, +0.6] | 4/0 | 0.125 |
| baseline | F-enh vs R0 | python | 1647 | 1 vs 0 | +0.1 pp | [+0.0, +0.2] | 1/0 | 1 |
| baseline | F-enh vs R0 | all | 3294 | 5 vs 0 | +0.2 pp | [+0.0, +0.4] | 5/0 | 0.0625 |

Bootstrap clusters = task families (language versions and paraphrases resampled together).

## Table T4b. Paired comparisons on the FINCH external SQL slice (gold execution, n = 479)

| RQ | comparison | n | passes | Δ FC | 95% cluster bootstrap | discordant a/b | McNemar p |
|---|---|---|---|---|---|---|---|
| RQ1 | F-basic vs G-basic | 479 | 66 vs 91 | -5.2 pp | [-8.1, -2.5] | 13/38 | <0.001 |
| RQ1 | F-enh vs G-enh | 479 | 63 vs 88 | -5.2 pp | [-8.1, -2.3] | 13/38 | <0.001 |
| RQ3 | G-enh vs G-basic | 479 | 88 vs 91 | -0.6 pp | [-2.9, +1.5] | 13/16 | 0.711 |
| RQ3 | F-enh vs F-basic | 479 | 63 vs 66 | -0.6 pp | [-3.1, +2.1] | 18/21 | 0.749 |
| RQ3 | F-enh vs G-basic | 479 | 63 vs 91 | -5.8 pp | [-8.6, -3.3] | 9/37 | <0.001 |
| baseline | F-enh vs R0 | 479 | 63 vs 0 | +13.2 pp | [+10.0, +16.3] | 63/0 | <0.001 |

FINCH gold SQL is weakly labelled (EXPLAIN-validated, then executed); see reports/phase2/finch_gold/.

## Table T5. RQ2: syntax validity, exact match and functional correctness on the same predictions

| config | n | SV | EM | FC | FC but not EM | EM but not FC | valid & ran, wrong result | valid, failed to run |
|---|---|---|---|---|---|---|---|---|
| G-basic | 3294 | 1418 | 0 | 1 | 1 | 0 | 139 | 1278 |
| F-basic | 3294 | 1210 | 2 | 9 | 7 | 0 | 82 | 1119 |
| G-enh | 3294 | 655 | 0 | 0 | 0 | 0 | 16 | 639 |
| F-enh | 3294 | 1178 | 1 | 5 | 4 | 0 | 45 | 1128 |

Counts of tasks on the shared test set.

## Table T6. RQ4 robustness: FC by slice (all languages; k/n)

| slice | R0 | G-basic | F-basic | G-enh | F-enh |
|---|---|---|---|---|---|
| in_distribution | 0/284 (0.0%) | 0/284 (0.0%) | 2/284 (0.7%) | 0/284 (0.0%) | 1/284 (0.4%) |
| unseen_template | 0/524 (0.0%) | 0/524 (0.0%) | 0/524 (0.0%) | 0/524 (0.0%) | 0/524 (0.0%) |
| unseen_schema | 0/834 (0.0%) | 0/834 (0.0%) | 5/834 (0.6%) | 0/834 (0.0%) | 2/834 (0.2%) |
| paired_real_world | 0/1652 (0.0%) | 1/1652 (0.1%) | 2/1652 (0.1%) | 0/1652 (0.0%) | 2/1652 (0.1%) |
| paraphrase | 0/1204 (0.0%) | 0/1204 (0.0%) | 5/1204 (0.4%) | 0/1204 (0.0%) | 2/1204 (0.2%) |
| financial_edge_case | 0/2614 (0.0%) | 0/2614 (0.0%) | 2/2614 (0.1%) | 0/2614 (0.0%) | 1/2614 (0.0%) |
| code shape seen in train | – | 0/39 | 2/39 | 0/39 | 1/39 |
| code shape new | – | 1/3255 | 7/3255 | 0/3255 | 4/3255 |
| GD = FC(in-dist) − FC(unseen schema) | +0.0 pp | +0.0 pp | +0.1 pp | +0.0 pp | +0.1 pp |

Slices overlap. Paraphrase and financial_edge_case are views over the other slices.

## Table T7. FINCH external slice (gold SQL executed on verified databases) and EM over all test records

| config | FINCH FC (gold-executable) | FINCH EM | EM all test (SQL) | EM all test (Python) |
|---|---|---|---|---|
| R0 | 0/479 = 0.0% [0.0%, 0.8%] | 0/826 = 0.0% [0.0%, 0.5%] | 0.0% | 0.0% |
| G-basic | 91/479 = 19.0% [15.7%, 22.8%] | 30/826 = 3.6% [2.6%, 5.1%] | 1.2% | 0.0% |
| F-basic | 66/479 = 13.8% [11.0%, 17.2%] | 55/826 = 6.7% [5.2%, 8.6%] | 2.2% | 0.1% |
| G-enh | 88/479 = 18.4% [15.2%, 22.1%] | 30/826 = 3.6% [2.6%, 5.1%] | 1.2% | 0.0% |
| F-enh | 63/479 = 13.2% [10.4%, 16.5%] | 52/826 = 6.3% [4.8%, 8.2%] | 2.1% | 0.1% |
| constant floor: SELECT 0 | 0/479 = 0.0% [0.0%, 0.8%] | – | – | – |
| constant floor: SELECT NULL | 0/479 = 0.0% [0.0%, 0.8%] | – | – | – |
| constant floor: SELECT 1 | 2/479 = 0.4% [0.1%, 1.5%] | – | – | – |

FINCH labels are weak (EXPLAIN-validated gold SQL); degenerate golds (empty, all-NULL, all-zero) and scan-order-dependent golds are excluded from execution scoring; see reports/phase2/finch_gold/.

## Table T8. Observed error causes for F-basic (failed tasks on the shared set; heuristic, author to confirm)

| likely cause | tasks |
|---|---|
| invalid_code | 2096 |
| execution_failure | 1107 |
| grouping_or_grain | 64 |
| gross_vs_net_margin | 16 |
| double_counted_join | 2 |

Worked cases with prompt, schema, generated code, expected and actual outputs: error_log.md.

## Table T9. Historical Phase 1A result (reported separately; not comparable)

| result | value | note |
|---|---|---|
| v1 retrieval baseline, shipped v1 split, exact match | 74.9% | v1 retrieval baseline on the shipped v1 split (in-template, leakage-affected); reported separately, not comparable |

reports/phase2/v1_retrieval_baseline/evaluation_report.json

![Functional correctness by configuration and language](figures/fc_by_config.png)
![Functional correctness by evaluation slice](figures/fc_by_slice.png)
![Outcome categories by configuration](figures/outcomes.png)
![Training loss curves](figures/training_loss.png)
