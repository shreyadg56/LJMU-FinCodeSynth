"""Deliverable 1E – validation, deduplication, leakage-safe partitioning and benchmark freezing.

Pipeline (``python -m fincode_synth.curation.run``; DESIGN.md §7–9):

* :mod:`.config`  – loads ``configs/dataset_splits.yaml`` / ``quality_rules.yaml`` and regenerates the merged
  source registry ``configs/dataset_sources.yaml`` from ``configs/sources/*.yaml``;
* :mod:`.inputs`  – streams every source into light :class:`.items.Item` objects;
* :mod:`.gates`   – tri-state quality gates (pass / fail / not_verified / not_applicable), internal re-execution;
* :mod:`.dedup`   – cross-source rule, conflicting labels, exact duplicates, quotas, union-find grouping;
* :mod:`.neardup` – scalable MinHash/LSH near-duplicate components and cross queries;
* :mod:`.split`   – evaluation slices first, then train/validation, then conflict resolution;
* :mod:`.leakage` – independent acceptance checks (all overlaps must be zero);
* :mod:`.freeze`  – deterministic gzip release, id manifests for external data, FROZEN_MANIFEST, verify, rebuild;
* :mod:`.load`    – iterate curated records (including rebuilt external ones);
* :mod:`.reports` – CSV/JSON evidence and ``reports/phase1e/Curation_Report.md``.
"""

__all__ = ["config", "dedup", "freeze", "gates", "inputs", "items", "leakage", "load", "neardup", "reports", "run",
           "split"]
