"""Record keys used for duplicate, template and leakage analysis (DESIGN.md §4).

Two record layouts are supported:

* **v1** (``data/processed/*.jsonl``): ``id, intent, code, language, schema_id, schema_context …``
* **v2** (``configs/record_schema_v2.json``): ``task_id, intent.text, reference.code, schema …``

:func:`record_keys` returns a flat ``{key_name: digest}`` mapping. Digests are the first 16 hex
characters of SHA-256 over the key's canonical string (64 bits; collision probability is
negligible at the corpus sizes involved). :func:`key_strings` returns the un-hashed strings, which
the audit uses for human-readable evidence.
"""
from __future__ import annotations

import hashlib
from typing import Any, Mapping

from .io import canonical_json
from .normalize import code_norm, code_shape, code_skeleton, code_struct, intent_norm, intent_template

__all__ = ["KEY_NAMES", "digest", "key_strings", "record_keys", "record_view"]

KEY_NAMES = (
    "content_without_id",
    "code_exact",
    "code_norm",
    "code_shape",
    "code_skeleton",
    "code_struct",
    "intent_exact",
    "intent_norm",
    "intent_template",
    "prompt_schema",
    "schema_context",
    "schema_id",
)


def digest(text: str, n: int = 16) -> str:
    """First ``n`` hex chars of SHA-256 of ``text``."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def record_view(rec: Mapping[str, Any]) -> dict[str, Any]:
    """Project a v1 or v2 record onto the common fields the keys need."""
    if "task_id" in rec:  # v2
        intent = rec.get("intent") or {}
        return {
            "record_id": rec["task_id"],
            "id_field": "task_id",
            "language": rec["language"],
            "intent": intent.get("text", "") if isinstance(intent, Mapping) else str(intent),
            "code": (rec.get("reference") or {}).get("code", ""),
            "schema": rec.get("schema") or {},
            "schema_id": (rec.get("schema") or {}).get("schema_id", ""),
        }
    return {
        "record_id": rec["id"],
        "id_field": "id",
        "language": rec["language"],
        "intent": rec.get("intent", ""),
        "code": rec.get("code", ""),
        "schema": rec.get("schema_context") or {},
        "schema_id": rec.get("schema_id", ""),
    }


def _prompt_schema_payload(view: Mapping[str, Any], rec: Mapping[str, Any]) -> str:
    """What a model actually sees: the intent text plus the schema context (and, for v2, the
    business context that lives inside ``schema``)."""
    return view["intent"] + "\n" + canonical_json(view["schema"])


def key_strings(rec: Mapping[str, Any]) -> dict[str, str]:
    """Un-hashed key strings for ``rec`` (v1 or v2)."""
    v = record_view(rec)
    lang, code, intent = v["language"], v["code"], v["intent"]
    content = {k: val for k, val in rec.items() if k != v["id_field"]}
    if v["id_field"] == "task_id":  # derived/bookkeeping fields must not make copies look distinct
        for k in ("task_family_id", "split", "eval_slices", "keys", "validation"):
            content.pop(k, None)
    return {
        "content_without_id": canonical_json(content),
        "code_exact": code,
        "code_norm": code_norm(code, lang),
        "code_shape": code_shape(code),
        "code_skeleton": code_skeleton(code),
        "code_struct": code_struct(code, lang),
        "intent_exact": intent,
        "intent_norm": intent_norm(intent),
        "intent_template": intent_template(intent),
        "prompt_schema": _prompt_schema_payload(v, rec),
        "schema_context": canonical_json(v["schema"]),
        "schema_id": str(v["schema_id"]),
    }


def record_keys(rec: Mapping[str, Any]) -> dict[str, str]:
    """Hashed keys for ``rec``. Code keys are prefixed with the language so a SQL and a Python
    reference can never collide."""
    s = key_strings(rec)
    lang = record_view(rec)["language"]
    out: dict[str, str] = {}
    for name in KEY_NAMES:
        val = s[name]
        if name.startswith("code_"):
            val = f"{lang}\x1f{val}"
        out[name] = digest(val)
    return out
