"""Code and natural-language normalisation (DESIGN.md §4).

Rules that matter for financial text and code:

* Identifiers, string literals, currency codes and account codes are **never** lower-cased.
  Case folding is applied only to SQL keywords (``code_norm`` for SQL) and to natural-language
  intents (``intent_norm``), which is where the feedback (LJMU p. 9) allows it.
* Every function is total: malformed code falls back to a whitespace-collapsed form instead of
  raising, and the fallback is reported by :func:`py_parses` / :func:`sql_tokens_ok`.
"""
from __future__ import annotations

import ast
import re
import unicodedata
from functools import lru_cache

try:  # sqlparse is pinned in requirements-phase1.txt; the fallback keeps the module importable.
    import sqlparse
    from sqlparse import tokens as _T
    from sqlparse.lexer import tokenize as _sql_tokenize
except Exception:  # pragma: no cover
    sqlparse = None
    _T = None
    _sql_tokenize = None

__all__ = [
    "collapse_ws",
    "code_norm",
    "code_shape",
    "code_skeleton",
    "code_struct",
    "intent_norm",
    "intent_template",
    "py_norm",
    "py_parses",
    "py_struct",
    "sql_norm",
    "sql_struct",
]

_WS = re.compile(r"\s+")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A number not glued to an identifier on the left (so ``col2`` / ``x_10`` are kept).
_NUM = re.compile(r"(?<![A-Za-z_<])\d+(?:\.\d+)?")
_SQ_STR = re.compile(r"'(?:[^'\\]|\\.|'')*'")
_DQ_STR = re.compile(r'"(?:[^"\\]|\\.)*"')


def collapse_ws(text: str) -> str:
    """Collapse runs of whitespace to one space and strip the ends."""
    return _WS.sub(" ", text).strip()


# --------------------------------------------------------------------------------------- SQL
def _upper_function_names(text: str) -> str:
    """Upper-case function names (an identifier immediately followed by ``(``), e.g. ``count(*)``
    → ``COUNT(*)``. SQL function names are case-insensitive, so this folds a pure-formatting
    difference; column/table identifiers and literals are untouched."""
    if _sql_tokenize is None:  # pragma: no cover
        return text
    toks = list(_sql_tokenize(text))
    out = []
    for i, (tt, v) in enumerate(toks):
        if tt in _T.Name and tt not in _T.Name.Builtin:
            j = i + 1
            while j < len(toks) and (toks[j][0] in _T.Whitespace or toks[j][0] is _T.Newline):
                j += 1
            if j < len(toks) and toks[j][1] == "(":
                v = v.upper()
        out.append(v)
    return "".join(out)


@lru_cache(maxsize=200_000)
def sql_norm(code: str) -> str:
    """SQL ``code_norm``: keywords and function names upper-cased, comments stripped, whitespace
    collapsed, trailing ``;`` removed. Column/table identifiers and literals keep their case."""
    text = code
    if sqlparse is not None:
        try:
            text = sqlparse.format(code, keyword_case="upper", strip_comments=True, reindent=False)
            text = _upper_function_names(text)
        except Exception:  # pragma: no cover - sqlparse is very permissive
            text = code
    text = collapse_ws(text)
    while text.endswith(";"):
        text = text[:-1].rstrip()
    return text


_SQL_KEEP_NAMES_AFTER = {"AS"}  # CAST(x AS REAL): the type after AS is a Name.Builtin anyway


@lru_cache(maxsize=200_000)
def sql_struct(code: str) -> str:
    """SQL ``code_struct``: keywords/operators/punctuation and function names kept (upper-cased);
    identifiers → ``<ID>``; string/number literals → ``<STR>``/``<NUM>``."""
    if _sql_tokenize is None:  # pragma: no cover
        return code_skeleton(code)
    toks = [(tt, v) for tt, v in _sql_tokenize(code) if tt not in _T.Whitespace and tt not in _T.Comment
            and tt is not _T.Newline]
    out: list[str] = []
    for i, (tt, v) in enumerate(toks):
        nxt = toks[i + 1][1] if i + 1 < len(toks) else ""
        if tt in _T.Keyword or tt in _T.Name.Builtin:
            out.append(v.upper())
        elif tt in _T.Name:
            out.append(v.upper() if nxt == "(" else "<ID>")
        elif tt in _T.Literal.String:
            out.append("<STR>")
        elif tt in _T.Literal.Number:
            out.append("<NUM>")
        elif tt in _T.Punctuation and v == ";":
            continue
        else:
            out.append(v)
    return " ".join(out)


def sql_tokens_ok(code: str) -> bool:
    """True when sqlparse finds at least one DML statement (a cheap pre-check, not validation)."""
    if sqlparse is None:  # pragma: no cover
        return code.strip().upper().startswith(("SELECT", "WITH"))
    stmts = [s for s in sqlparse.parse(code) if s.token_first() is not None]
    return bool(stmts) and stmts[0].get_type() in {"SELECT", "UNKNOWN"}


# ------------------------------------------------------------------------------------ Python
@lru_cache(maxsize=200_000)
def py_parses(code: str) -> bool:
    try:
        ast.parse(code)
    except (SyntaxError, ValueError):
        return False
    return True


@lru_cache(maxsize=200_000)
def py_norm(code: str) -> str:
    """Python ``code_norm``: ``ast.dump(ast.parse(code))`` (formatting and comments removed).
    Unparseable code falls back to the whitespace-collapsed text prefixed with ``UNPARSEABLE:``."""
    try:
        return ast.dump(ast.parse(code), annotate_fields=False, include_attributes=False)
    except (SyntaxError, ValueError):
        return "UNPARSEABLE:" + collapse_ws(code)


class _StructMasker(ast.NodeTransformer):
    """Mask variable names, function-argument names and constants; keep attribute/method names
    and keyword-argument names because they *are* the pandas operation (``groupby``, ``how=``)."""

    def visit_Name(self, node: ast.Name) -> ast.AST:
        # Module aliases (pd / np) are part of the API surface, everything else is a variable.
        return ast.copy_location(ast.Name(id=node.id if node.id in {"pd", "np"} else "_", ctx=node.ctx), node)

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        kind = type(node.value).__name__
        return ast.copy_location(ast.Constant(value=f"<{kind}>"), node)

    def visit_arg(self, node: ast.arg) -> ast.AST:
        node.arg = "_"
        node.annotation = None
        return node

    def visit_alias(self, node: ast.alias) -> ast.AST:
        return node


@lru_cache(maxsize=200_000)
def py_struct(code: str) -> str:
    """Python ``code_struct``: AST with identifiers and constants masked (operation skeleton)."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return "UNPARSEABLE:" + code_skeleton(code)
    tree = _StructMasker().visit(tree)
    return ast.dump(tree, annotate_fields=False, include_attributes=False)


# --------------------------------------------------------------------------- language-agnostic
def code_norm(code: str, language: str) -> str:
    """Dispatch to :func:`sql_norm` or :func:`py_norm`."""
    return sql_norm(code) if language == "sql" else py_norm(code)


def code_struct(code: str, language: str) -> str:
    """Dispatch to :func:`sql_struct` or :func:`py_struct`."""
    return sql_struct(code) if language == "sql" else py_struct(code)


def code_shape(code: str) -> str:
    """``code_shape``: ISO dates → ``<DATE>``, then numbers → ``<NUM>``, whitespace collapsed.
    (Phase 1A definition: masks numeric and ISO-date literals, preserves everything else.)"""
    text = _ISO_DATE.sub("<DATE>", code)
    text = _NUM.sub("<NUM>", text)
    return collapse_ws(text)


def code_skeleton(code: str) -> str:
    """``code_skeleton``: :func:`code_shape` with string literals also masked to ``<STR>``."""
    text = code_shape(code)
    text = _SQ_STR.sub("<STR>", text)
    text = _DQ_STR.sub("<STR>", text)
    return text


# ------------------------------------------------------------------------- natural language
_MONTHS = ("january|february|march|april|may|june|july|august|september|october|november|december|"
           "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec")
_NL_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_NL_QUARTER = re.compile(r"\b(?:q[1-4]|fy\s?\d{2,4}|h[12])\b")
_NL_MONTH = re.compile(rf"\b(?:{_MONTHS})\b")
_NL_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"|`[^`]*`")
_NL_NUM = re.compile(r"(?<![a-z_])[-+]?\d[\d,]*(?:\.\d+)?%?")
_NL_PUNCT = re.compile(r"[^\w\s<>]")


def _nfkc_lower(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def intent_norm(text: str) -> str:
    """``intent_norm``: NFKC, lower-cased (**NL only**), punctuation stripped, whitespace collapsed."""
    t = _nfkc_lower(text)
    t = re.sub(r"[^\w\s]", " ", t)
    return collapse_ws(t)


def intent_template(text: str) -> str:
    """``intent_template``: :func:`intent_norm` with quoted values, dates, quarters, month names and
    numbers masked. Masking happens before punctuation stripping so dates stay recognisable."""
    t = _nfkc_lower(text)
    t = _NL_QUOTED.sub(" <VAL> ", t)
    t = _NL_DATE.sub(" <DATE> ", t)
    t = _NL_QUARTER.sub(" <PERIOD> ", t)
    t = _NL_MONTH.sub(" <MONTH> ", t)
    t = _NL_NUM.sub(" <NUM> ", t)
    t = _NL_PUNCT.sub(" ", t)
    return collapse_ws(t)
