"""Phase 1B §3 – the v1 corpus curated as a development asset.

* :mod:`fincode_synth.devset.audit_bundle` – the record-level audit bundle (``record_index``,
  ``duplicate_counts``, ``fixture_columns``, ``record_findings``, ``review_queue``) produced by
  reusing the Phase 1A audit code (:mod:`fincode_synth.audit`).
* :mod:`fincode_synth.devset.repairs` – the repairs applied to flagged records and their
  execution-based verification (read-only SQLite, sandboxed Pandas).
* :mod:`fincode_synth.devset.curate` – de-duplication with lineage, business-task IDs, the
  keep / repair / quarantine decision per duplicate group and all curated outputs.
* :mod:`fincode_synth.devset.report` – the Markdown curation report and representative
  corrections, rendered from the written CSV/JSONL files.

The curated set (``data/dev/v1_curated``) is a development asset, not a benchmark: it keeps the
v1 split label of every record for reference only.
"""

__all__ = ["audit_bundle", "curate", "repairs", "report"]
