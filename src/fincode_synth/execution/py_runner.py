"""Parent-side controller for the isolated Python worker (DESIGN.md §5.2).

``PythonSandbox`` keeps one worker (template) process alive in its own process group, with a
minimal environment (:func:`worker_env`). The worker forks a fresh child per job; this side
enforces a wall-clock watchdog and restarts the worker (killing its process group) after any
crash or timeout::

    with PythonSandbox() as sb:
        run = sb.run(code, tables={"sales": {"file": "sales.csv", "types": {...}}},
                     fixture_dir="data/synthetic/v2/fixtures/clean")
        run.ok, run.result, run.error
"""
from __future__ import annotations

import itertools
import json
import os
import select
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from ._py_worker import check_policy

__all__ = ["PyRun", "PythonSandbox", "check_policy", "worker_env"]

_WORKER = Path(__file__).with_name("_py_worker.py")
_THREAD_VARS = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")


def worker_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for the worker: PATH, locale, TMPDIR, single-threaded BLAS/OpenMP and UTC.
    Nothing else (credentials, tokens, HOME, PYTHON*) is inherited from ``base``.

    ``TZ=UTC0`` is a POSIX rule rather than a zone file: after ``fork()`` macOS' C library cannot
    reuse its time-zone cache and would re-read a zone file on every ``strftime`` call."""
    base = os.environ if base is None else base
    env = {"PATH": base.get("PATH") or os.defpath, "TZ": "UTC0"}
    for key in ("LANG", "LC_ALL", "TMPDIR"):
        if base.get(key):
            env[key] = base[key]
    env.setdefault("LANG", "C.UTF-8")
    env.update({key: "1" for key in _THREAD_VARS})
    return env


@dataclass
class PyRun:
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None
    error_type: str | None = None
    elapsed_s: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def truncated(self) -> bool:
        return bool(self.result and self.result.get("truncated"))


class PythonSandbox:
    def __init__(self, python: str | None = None, startup_timeout_s: float = 60.0, grace_s: float = 5.0):
        self.python = python or sys.executable
        self.startup_timeout_s = startup_timeout_s
        self.grace_s = grace_s
        self.proc: subprocess.Popen | None = None
        self._ids = itertools.count(1)
        self.restarts = 0
        self.pandas_version: str | None = None
        self._workdir: str | None = None

    # -------------------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self.proc = subprocess.Popen(
            [self.python, "-I", "-B", str(_WORKER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1, env=worker_env(), cwd=str(_WORKER.parent),
            start_new_session=True,
        )
        hello = self._read_line(self.startup_timeout_s)
        if hello is None:
            self.close()
            raise RuntimeError("python worker failed to start")
        info = json.loads(hello)
        self.pandas_version = info.get("pandas")
        workdir = info.get("workdir")
        if isinstance(workdir, str) and Path(workdir).name.startswith("fcs_sandbox_"):
            self._workdir = workdir

    def close(self) -> None:
        if self.proc is not None:
            try:
                if self.proc.returncode is None:  # the worker and any job child share its process group
                    os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:  # pragma: no cover
                pass
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:  # pragma: no cover
                pass
            self.proc = None
        if self._workdir is not None:  # job directories of a worker that was killed mid-job
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None

    def restart(self) -> None:
        self.close()
        self.restarts += 1
        self.start()

    def __enter__(self) -> "PythonSandbox":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------------------- jobs
    def _read_line(self, timeout_s: float) -> str | None:
        assert self.proc is not None and self.proc.stdout is not None
        ready, _, _ = select.select([self.proc.stdout], [], [], timeout_s)
        if not ready:
            return None
        line = self.proc.stdout.readline()
        return line or None

    def run(
        self,
        code: str,
        *,
        mode: str = "frames",
        fixture_dir: str | Path | None = None,
        tables: Mapping[str, Mapping[str, Any]] | None = None,
        timeout_s: float = 20.0,
        result_variable: str = "result",
        max_rows: int = 200_000,
    ) -> PyRun:
        if self.proc is None or self.proc.poll() is not None:
            self.restart() if self.proc is not None else self.start()
        job_id = next(self._ids)
        job = {
            "id": job_id, "code": code, "mode": mode,
            "fixture_dir": str(Path(fixture_dir).resolve()) if fixture_dir else None,
            "tables": dict(tables or {}), "timeout_s": timeout_s,
            "result_variable": result_variable, "max_rows": max_rows,
        }
        try:
            assert self.proc is not None and self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(job) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            self.restart()
            return PyRun(False, error=f"worker unavailable: {exc}", error_type="WorkerCrash")
        line = self._read_line(timeout_s + self.grace_s)
        if line is None:
            crashed = self.proc.poll() is not None
            self.restart()
            if crashed:
                return PyRun(False, error="worker crashed", error_type="WorkerCrash")
            return PyRun(False, error="wall-clock watchdog fired", error_type="Timeout", elapsed_s=timeout_s)
        out = json.loads(line)
        return PyRun(
            ok=bool(out.get("ok")), result=out.get("result"), error=out.get("error"),
            error_type=out.get("error_type"), elapsed_s=float(out.get("elapsed_s") or 0.0),
            meta={"stdout_tail": out.get("stdout_tail", "")},
        )
