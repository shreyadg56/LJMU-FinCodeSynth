"""Deliverable 1A – audit of the shipped FinCodeSynth Synthetic Dataset v1.

* :mod:`fincode_synth.audit.v1_lineage` – recovers the exact generator template of every v1
  record by replaying the seed-42 generator with a recording RNG, verifies the replay
  byte-for-byte and regenerates the whole corpus into a temporary directory for comparison.
* :mod:`fincode_synth.audit.code_facts` – static facts of a reference (tables, aggregates,
  grouping keys, date ranges …) on which the record-level rules are stated.
* :mod:`fincode_synth.audit.financial_rules` – explicit, citable financial-semantics rules
  (each rule is a documented function evaluated on the fixture tables or on a reference).
* :mod:`fincode_synth.audit.dataset_audit` – the reproducible audit (13 checklist items) that
  writes ``reports/phase1a/*``.
* :mod:`fincode_synth.audit.report` – SVG figures and the Markdown findings report rendered
  from the machine-readable audit result.
* :mod:`fincode_synth.audit.notebook` – executes ``notebooks/01_existing_dataset_audit.ipynb``
  in place with ``nbclient``.

All definitions of record keys, normalisation and sandboxed execution are those of
``docs/phase1/DESIGN.md`` §4–§5 (implemented in :mod:`fincode_synth.common` and
:mod:`fincode_synth.execution`).
"""

__all__ = ["code_facts", "dataset_audit", "financial_rules", "notebook", "report", "v1_lineage"]
