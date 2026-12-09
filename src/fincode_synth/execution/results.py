"""Canonical result form shared by the SQL and Python runners (DESIGN.md §5.3).

```json
{"kind": "frame" | "scalar", "columns": [...], "rows": [[...]], "truncated": false}
```

* DataFrame: an index that carries information (named, MultiIndex or non-integer) is reset into
  columns, so ``groupby`` keys become columns; an unnamed integer index (row positions, possibly
  non-contiguous after filtering) is dropped.
* Series: the same index rule, then the values become the last column.
* Values: NaN/None/NaT/pd.NA → ``None``; numpy scalars → Python; ``Decimal`` → float; timestamps
  at midnight → ``YYYY-MM-DD`` else ``YYYY-MM-DD HH:MM:SS[.ffffff]`` (SQLite's text form, so SQL
  and Pandas outputs compare equal); periods → ``str``; booleans stay booleans.

This module must stay importable without pandas (the SQL path does not need it).
"""
from __future__ import annotations

import datetime as _dt
import math
from decimal import Decimal
from typing import Any, Sequence

__all__ = ["canonical_value", "frame_result", "scalar_result", "to_result"]


def _dt_text(v: _dt.datetime) -> str:
    if v.tzinfo is not None:
        return v.isoformat()
    return v.strftime("%Y-%m-%d %H:%M:%S.%f" if v.microsecond else "%Y-%m-%d %H:%M:%S")


def canonical_value(v: Any) -> Any:
    """Convert one cell to a JSON-safe canonical Python value."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return None if math.isnan(v) else v
    if isinstance(v, str):
        return v
    if isinstance(v, Decimal):
        return None if v.is_nan() else float(v)
    if isinstance(v, bytes):
        return v.hex()
    # numpy / pandas types, imported lazily
    mod = type(v).__module__
    if mod.startswith("numpy"):
        import numpy as np

        if isinstance(v, np.bool_):
            return bool(v)
        if isinstance(v, np.integer):
            return int(v)
        if isinstance(v, np.floating):
            f = float(v)
            return None if math.isnan(f) else f
        if isinstance(v, np.datetime64):
            if np.isnat(v):
                return None
            import pandas as pd

            return canonical_value(pd.Timestamp(v))
        if isinstance(v, np.timedelta64):
            return None if np.isnat(v) else str(v)
        if isinstance(v, np.str_):
            return str(v)
    if mod.startswith("pandas"):
        import pandas as pd

        if v is pd.NA or v is pd.NaT:
            return None
        if isinstance(v, pd.Timestamp):
            if pd.isna(v):
                return None
            if v.hour == v.minute == v.second == v.microsecond == v.nanosecond == 0 and v.tzinfo is None:
                return v.strftime("%Y-%m-%d")
            return _dt_text(v.to_pydatetime())
        if isinstance(v, pd.Period):
            return str(v)
        if isinstance(v, pd.Timedelta):
            return None if pd.isna(v) else str(v)
        if isinstance(v, pd.Interval):
            return str(v)
    if isinstance(v, _dt.datetime):
        if v.hour == v.minute == v.second == v.microsecond == 0 and v.tzinfo is None:
            return v.strftime("%Y-%m-%d")
        return _dt_text(v)
    if isinstance(v, _dt.date):
        return v.isoformat()
    try:  # pd.NA-like objects that are not caught above
        if v != v:  # noqa: PLR0124 - NaN check
            return None
    except Exception:
        pass
    return str(v)


def frame_result(columns: Sequence[Any], rows: Sequence[Sequence[Any]], truncated: bool = False) -> dict[str, Any]:
    return {
        "kind": "frame",
        "columns": [str(c) for c in columns],
        "rows": [[canonical_value(x) for x in r] for r in rows],
        "truncated": bool(truncated),
    }


def scalar_result(value: Any) -> dict[str, Any]:
    return {"kind": "scalar", "columns": ["value"], "rows": [[canonical_value(value)]], "truncated": False}


def _informative_index(idx: Any) -> bool:
    import pandas as pd

    if isinstance(idx, pd.MultiIndex):
        return True
    if idx.name is not None:
        return True
    return not pd.api.types.is_integer_dtype(idx.dtype)


def to_result(obj: Any, max_rows: int = 200_000) -> dict[str, Any]:
    """Convert a DataFrame / Series / scalar (or list of rows) to the canonical result form."""
    try:
        import pandas as pd
    except Exception:  # pragma: no cover
        pd = None
    if pd is not None and isinstance(obj, pd.DataFrame):
        df = obj
        if _informative_index(df.index):
            df = df.reset_index()
        if isinstance(df.columns, pd.MultiIndex):
            cols = ["|".join(str(p) for p in c if str(p) != "") for c in df.columns]
        else:
            cols = [str(c) for c in df.columns]
        truncated = len(df) > max_rows
        values = df.head(max_rows).astype(object).values.tolist()
        return frame_result(cols, values, truncated)
    if pd is not None and isinstance(obj, pd.Series):
        s = obj
        name = "value" if s.name is None else str(s.name)
        if _informative_index(s.index):
            df = s.to_frame(name=name).reset_index()
        else:
            df = s.to_frame(name=name).reset_index(drop=True)
        return to_result(df, max_rows=max_rows)
    if pd is not None and isinstance(obj, (pd.Index,)):
        return to_result(pd.Series(obj), max_rows=max_rows)
    if isinstance(obj, (list, tuple)) and obj and all(isinstance(r, (list, tuple)) for r in obj):
        return frame_result([f"c{i}" for i in range(len(obj[0]))], obj)
    if isinstance(obj, (list, tuple, set)):
        return frame_result(["value"], [[x] for x in obj])
    return scalar_result(obj)
