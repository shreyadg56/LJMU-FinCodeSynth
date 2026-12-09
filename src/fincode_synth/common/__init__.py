"""Shared Phase 1 utilities: deterministic I/O, environment capture, record keys and
normalisation, and near-duplicate detection.

Every definition implemented here is specified in ``docs/phase1/DESIGN.md``:

* :mod:`fincode_synth.common.io` – deterministic JSON/JSONL/CSV writers and SHA-256 helpers (§3).
* :mod:`fincode_synth.common.env` – environment record attached to every artefact (§2).
* :mod:`fincode_synth.common.normalize` – code and intent normalisation (§4).
* :mod:`fincode_synth.common.keys` – the §4 record keys for v1 and v2 records.
* :mod:`fincode_synth.common.minhash` – stdlib MinHash + LSH near-duplicate clustering (§4).
"""

__all__ = ["env", "io", "keys", "minhash", "normalize"]
