"""Sandboxed execution of SQL and Python/Pandas references (DESIGN.md §5).

* :mod:`~fincode_synth.execution.sql_runner` – read-only SQLite with an authorizer and timeouts.
* :mod:`~fincode_synth.execution.py_runner` – persistent isolated worker for Pandas code.
* :mod:`~fincode_synth.execution.results` – canonical result form.
* :mod:`~fincode_synth.execution.compare` – documented equivalence rules.
"""

__all__ = ["compare", "py_runner", "results", "sql_runner"]
