"""Phase 1B two-workflow pilot (supervisor deliverables, section 4).

Two task contracts written before any reference code (:mod:`.contracts`), typed clean and edge-case
fixtures materialised for both SQL and Pandas from the same rows (:mod:`.fixtures`), an independent
pure-Python oracle plus hand-derived expected outputs (:mod:`.oracle`), SQL and Pandas references with
single-defect negative controls (:mod:`.references`), and the end-to-end run through the benchmark
evaluator ``evaluation.v2_harness.Scorer`` (:mod:`.run`). The fiscal-period boundary and missing-value
follow-up cases live in the same modules (sections marked *follow-up*).
"""
