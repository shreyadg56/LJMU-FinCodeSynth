"""Light-weight curation items and streaming loaders for the 1E inputs.

An :class:`Item` holds what curation needs about one v2 record: identifiers, labels used for
stratification and reporting, the DESIGN.md §4 leakage keys, the normalised texts used for
near-duplicate detection, gate outcomes and the curation decision. Internal records (synthetic v2,
paired) keep the full record because they are written to ``data/curated``; external records
(FINCH, Spider, CoNaLa, MBPP, DS-1000) are licence-restricted and are re-streamed from
``data/interim`` only when the freeze needs them, so FINCH (≈1.5 GB) is never held in memory.

Keys are computed by :func:`fast_keys`, which reproduces ``common.keys.record_keys`` for the keys
1E uses (``code_exact``, ``code_norm``, ``intent_norm``, ``prompt_schema``, ``schema_context``) but
serialises each distinct schema only once (FINCH embeds a 10–16 kB schema in every record).
``tests/test_phase1_curation.py`` asserts equality with ``record_keys``.
"""
from __future__ import annotations

import hashlib
import json
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping

from ..common.io import canonical_json
from ..common.keys import digest
from ..common.normalize import code_norm, intent_norm

__all__ = ["CURATION_KEYS", "Item", "fast_keys", "item_from_record", "stream_records"]

CURATION_KEYS = ("code_exact", "code_norm", "intent_norm", "prompt_schema", "schema_context")


def stream_records(path: str | Path) -> Iterator[tuple[dict[str, Any], str]]:
    """Yield ``(record, schema_json)`` from a v2 JSONL file. Identical schema blocks are interned
    (one object and one canonical serialisation per distinct schema). Treat schemas as read-only."""
    cache: dict[str, tuple[Any, str]] = {}
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            sj = canonical_json(rec.get("schema") or {})
            h = hashlib.sha256(sj.encode("utf-8")).hexdigest()
            hit = cache.get(h)
            if hit is None:
                cache[h] = (rec.get("schema") or {}, sj)
            else:
                rec["schema"] = hit[0]
                sj = hit[1]
            yield rec, sj


def _quiet_code_norm(code: str, lang: str) -> str:
    with warnings.catch_warnings():  # invalid escape sequences in benchmark Python are not our concern
        warnings.simplefilter("ignore", SyntaxWarning)
        return code_norm(code, lang)


def fast_keys(rec: Mapping[str, Any], schema_json: str | None = None) -> tuple[dict[str, str], str, str]:
    """``(keys, intent_norm_text, code_norm_text)`` for a v2 record; ``keys`` equals the matching
    subset of ``common.keys.record_keys(rec)``."""
    lang = rec["language"]
    intent = (rec.get("intent") or {}).get("text", "")
    code = (rec.get("reference") or {}).get("code", "")
    sj = schema_json if schema_json is not None else canonical_json(rec.get("schema") or {})
    cn = _quiet_code_norm(code, lang)
    inorm = intent_norm(intent)
    keys = {
        "code_exact": digest(f"{lang}\x1f{code}"),
        "code_norm": digest(f"{lang}\x1f{cn}"),
        "intent_norm": digest(inorm),
        "prompt_schema": digest(intent + "\n" + sj),
        "schema_context": digest(sj),
    }
    return keys, inorm, cn


@dataclass(slots=True)
class Item:
    task_id: str
    source: str                 # registry id: synthetic_v2 | paired | finch | spider | conala | mbpp | ds1000
    origin: str                 # sub-source (FINCH origin dataset, Spider/CoNaLa/MBPP split, synthetic db)
    corpus: str
    language: str
    family: str
    template: str
    db_id: str
    schema_id: str
    domain: str
    category: str
    difficulty: str
    style: str
    source_partition: str | None
    source_record_id: str
    keys: dict[str, str]
    intent_text: str
    code_text: str
    edge_tags: tuple[str, ...] = ()
    deterministic_recorded: bool | None = None
    gates: dict[str, str] = field(default_factory=dict)
    gate_notes: dict[str, str] = field(default_factory=dict)
    flags: set[str] = field(default_factory=set)
    eval_intended: bool = False
    excluded: str | None = None          # exclusion reason (None = kept)
    stage: str | None = None             # pipeline stage that excluded the record
    record: dict[str, Any] | None = None  # full record (internal sources only)
    group: str | None = None
    partition: str | None = None         # train | validation | test
    pool: str | None = None              # training/validation pool or evaluation file
    primary_slice: str | None = None
    slices: set[str] = field(default_factory=set)
    intended: str | None = None          # intended partition before group resolution

    @property
    def kept(self) -> bool:
        return self.excluded is None

    def exclude(self, stage: str, reason: str) -> None:
        if self.excluded is None:
            self.excluded = reason
            self.stage = stage


def _origin(source: str, rec: Mapping[str, Any]) -> str:
    src = rec.get("source") or {}
    lin = rec.get("lineage") or {}
    if source == "finch":
        return str(src.get("origin_dataset") or "FINCH")
    if source == "spider":
        return f"Spider-{src.get('partition')}"
    if source == "conala":
        return f"CoNaLa-{lin.get('conala_subset')}-{lin.get('conala_split')}"
    if source == "mbpp":
        return f"MBPP-{lin.get('mbpp_split')}"
    if source == "ds1000":
        return "DS-1000"
    return str((rec.get("schema") or {}).get("db_id") or source)


def _source_partition(source: str, rec: Mapping[str, Any]) -> str | None:
    src = rec.get("source") or {}
    lin = rec.get("lineage") or {}
    if source in ("finch", "spider"):
        return src.get("partition")
    if source == "conala":
        return lin.get("conala_split")
    if source == "mbpp":
        return lin.get("mbpp_split")
    return None


def item_from_record(source: str, rec: dict[str, Any], schema_json: str | None = None, *,
                     keep_record: bool = False) -> Item:
    keys, inorm, cn = fast_keys(rec, schema_json)
    schema = rec.get("schema") or {}
    gates = (rec.get("validation") or {}).get("gates") or {}
    det = gates.get("deterministic")
    it = Item(
        task_id=rec["task_id"], source=source, origin=_origin(source, rec), corpus=rec.get("corpus", ""),
        language=rec["language"], family=rec.get("task_family_id", rec["task_id"]),
        template=rec.get("template_family_id", ""), db_id=str(schema.get("db_id", "")),
        schema_id=str(schema.get("schema_id", "")), domain=rec.get("domain", ""),
        category=rec.get("task_category", ""), difficulty=rec.get("difficulty", ""),
        style=(rec.get("intent") or {}).get("style", ""), source_partition=_source_partition(source, rec),
        source_record_id=str((rec.get("source") or {}).get("source_record_id", "")), keys=keys,
        intent_text=inorm, code_text=cn, edge_tags=tuple(sorted(rec.get("eval_slices") or ())),
        deterministic_recorded=det if isinstance(det, bool) else None,
        record=rec if keep_record else None,
    )
    if gates.get("gold_sql_repaired"):
        it.flags.add("gold_sql_repaired")
    if source == "spider" and (rec.get("source") or {}).get("finch_financial_db"):
        it.flags.add("finch_financial_db")
    if source == "mbpp" and (rec.get("lineage") or {}).get("true_dialect") == "python":
        it.flags.add("non_pandas")
    if source == "ds1000" and gates.get("sandbox_policy_ok") is False:
        it.flags.add("sandbox_policy_violation")
    return it
