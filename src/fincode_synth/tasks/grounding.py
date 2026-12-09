"""Label-grounding check: every output label a reference *invents* must be visible to the model.

A reference can emit two kinds of string cells: values copied from the fixture data (customer
names, currency codes, ...) and labels written as literals in the reference itself
(``'favourable'``, ``'1 to 4.99'``, ``'missing_field'``). Exact-match scoring compares cell values,
so a label of the second kind is only fair if the model input states it. The check is::

    ungrounded = {literal in reference code} ∩ {string cells of expected rows}
                 − {strings visible in intent.text + schema (incl. business_context)}

Visibility is a case-sensitive whole-token match (a label is not "stated" because it occurs inside
a longer word, e.g. ``member`` inside ``membership``). Data values that happen to equal a literal
(e.g. a status used in a filter and echoed in the output) must also be visible, which they are when
the intent or ``allowed_values`` names them.
"""
from __future__ import annotations

import ast
import json
import re
from typing import Any, Iterable, Mapping

import sqlparse
from sqlparse import tokens as T

__all__ = ["reference_literals", "expected_strings", "visible", "ungrounded_labels"]


def _sql_literals(code: str) -> set[str]:
    out: set[str] = set()
    for stmt in sqlparse.parse(code):
        for tok in stmt.flatten():
            if tok.ttype in T.Literal.String.Single:
                v = tok.value
                if len(v) >= 2 and v[0] == v[-1] == "'":
                    out.add(v[1:-1].replace("''", "'"))
    return out


def _py_literals(code: str) -> set[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    return {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def reference_literals(code: str, language: str) -> set[str]:
    """String literals written in a SQL or Pandas reference."""
    return _sql_literals(code) if language == "sql" else _py_literals(code)


def expected_strings(tests: Iterable[Mapping[str, Any]]) -> set[str]:
    """String cells of every expected result (column headers are ignored by the comparator)."""
    out: set[str] = set()
    for t in tests:
        exp = t.get("expected") or {}
        for row in exp.get("rows") or []:
            for v in row:
                if isinstance(v, str):
                    out.add(v)
    return out


def visible(label: str, text: str) -> bool:
    """``label`` occurs in ``text`` as a whole token (not inside a longer identifier/word)."""
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(label) + r"(?![A-Za-z0-9_])", text) is not None


def model_text(intent_text: str, schema: Mapping[str, Any]) -> str:
    return intent_text + "\n" + json.dumps(schema, ensure_ascii=False, sort_keys=True)


_ISO_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?([ T]\d{2}:\d{2}(:\d{2})?)?$")


def ungrounded_labels(code: str, language: str, tests: Iterable[Mapping[str, Any]],
                      intent_text: str, schema: Mapping[str, Any]) -> list[str]:
    """Labels emitted by the reference (literal ∩ expected) that the model input never states.

    ISO date/datetime literals are exempt: they are window bounds that coincide with data-derived
    date keys (a daily report's last day), and their window is stated as a date range or resolved
    from ``business_context.as_of_date`` – not an invented label.
    """
    labels = {lb for lb in reference_literals(code, language) & expected_strings(tests)
              if lb.strip() and not _ISO_DATE.match(lb)}
    if not labels:
        return []
    text = model_text(intent_text, schema)
    return sorted(lb for lb in labels if not visible(lb, text))
