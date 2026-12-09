"""Isolated Python/Pandas execution worker (DESIGN.md §5.2).

Started by :class:`fincode_synth.execution.py_runner.PythonSandbox` as::

    python -I -B <this file>

with a minimal environment (``py_runner.worker_env``). Protocol: one JSON job per stdin line, one
JSON response per stdout line.

The process is a *template*: it imports pandas/numpy and the result converter, exercises pandas'
lazily imported modules with trusted code and caches fixture tables, but never executes user code.
Per job:

  1. static AST policy (:func:`check_policy`) – imports allow-listed; no private or dunder
     names/attributes and no dunder-like string constants; no dynamic-code/IO builtins; no
     file/process/native IO attributes (``BANNED_ATTRS``);
  2. the template loads the fixture tables (cached) and creates a private job directory: empty in
     mode ``frames``; a fresh copy of the fixture directory in mode ``v1_files`` (v1 code reads
     ``data/raw/csv/*.csv``; ``pd.read_csv`` is confined to that copy);
  3. ``os.fork()``: the child points stdin/stdout/stderr at ``/dev/null``, applies limits
     (``RLIMIT_FSIZE`` 0, ``RLIMIT_CPU``, ``RLIMIT_NPROC`` 0, ``RLIMIT_CORE`` 0, address space on
     Linux), binds the tables, chdirs into the job directory, installs the audit hook
     (:func:`_make_audit_hook`: no writes, reads only under allowed roots, no process/network/
     native-code events, no new top-level imports) and runs the code with reduced builtins, a
     guarded ``__import__`` and a wall-clock interval timer;
  4. the child sends one JSON result through a private pipe and calls ``os._exit``, so
     monkey-patches and any other state die with it. The template enforces a hard deadline
     (``SIGKILL``), maps fatal signals to error types and removes the job directory. The parent
     keeps its own watchdog and restarts the template if it stops answering.

The answer is the variable named by ``result_variable`` (default ``result``), converted to the
canonical result form by :mod:`fincode_synth.execution.results`.
"""
from __future__ import annotations

import ast
import builtins
import io
import json
import math
import os
import re
import select
import shutil
import signal
import sys
import tempfile
import time
import traceback
import warnings
from pathlib import Path

ALLOWED_IMPORTS = frozenset({
    "pandas", "numpy", "math", "datetime", "decimal", "re", "statistics", "collections",
    "itertools", "functools",
})
BANNED_NAMES = frozenset({
    "exec", "eval", "compile", "open", "input", "globals", "locals", "vars", "getattr", "setattr",
    "delattr", "breakpoint", "__import__", "memoryview", "help", "exit", "quit",
})
BANNED_ATTRS = frozenset({
    # pandas writers and writer classes
    "to_csv", "to_parquet", "to_excel", "to_pickle", "to_sql", "to_json", "to_html", "to_feather",
    "to_hdf", "to_stata", "to_clipboard", "to_xml", "to_latex", "to_markdown", "to_orc",
    "to_string", "to_iceberg", "to_gbq", "ExcelWriter", "HDFStore",
    # pandas readers (read_csv stays allowed for v1 code; it is confined at run time)
    "read_table", "read_fwf", "read_json", "read_html", "read_xml", "read_excel", "read_parquet",
    "read_orc", "read_feather", "read_pickle", "read_sql", "read_sql_query", "read_sql_table",
    "read_stata", "read_sas", "read_spss", "read_hdf", "read_clipboard", "read_iceberg", "read_gbq",
    # numpy file IO, pickling, raw memory and native entry points
    "tofile", "fromfile", "fromregex", "savetxt", "loadtxt", "genfromtxt", "save", "savez",
    "savez_compressed", "load", "memmap", "open_memmap", "DataSource", "dump", "as_strided",
    "ctypeslib", "ctypes", "f2py",
    # module chains that lead to os/sys/IO internals (pd.io.common, pd.core, np.lib, ...)
    "io", "core", "compat", "util", "lib", "testing", "get_handle", "os", "sys", "subprocess",
    "builtins", "importlib", "import_module", "inspect", "traceback", "currentframe", "gc",
    "pickle", "marshal", "loads", "shutil", "socket", "tempfile", "mmap", "pathlib", "pyarrow", "pa",
    # process and filesystem functions
    "system", "popen", "spawn", "fork", "posix_spawn", "posix_spawnp", "execv", "execve", "kill",
    "killpg", "remove", "unlink", "rmdir", "rmtree", "environ", "putenv", "listdir", "scandir",
    "walk", "chdir",
    # frame and closure introspection
    "f_back", "f_globals", "f_locals", "f_builtins", "tb_frame", "gi_frame", "cr_frame", "ag_frame",
    "cell_contents",
    # string evaluation (DataFrame.eval / query evaluate strings)
    "eval", "query", "exec",
})
# '__class__', '{0.__init__.__globals__}', ... – dunder names hidden in strings (str.format field
# lookup, type(name, bases, {'__dunder__': ...}), string-dispatched pandas methods).
_DUNDER_STRING = re.compile(r"(?<![A-Za-z0-9_])__[A-Za-z][A-Za-z0-9_]*__(?![A-Za-z0-9_])")


class PolicyError(Exception):
    pass


def _bad_attr(name: str) -> bool:
    return name.startswith("_") or name in BANNED_ATTRS


def check_policy(code: str) -> list[str]:
    """Return a list of policy violations (empty when the code is allowed)."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"SyntaxError: {exc.msg} (line {exc.lineno})"]
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                if parts[0] not in ALLOWED_IMPORTS or any(_bad_attr(p) for p in parts[1:]):
                    problems.append(f"import not allowed: {a.name}")
        elif isinstance(node, ast.ImportFrom):
            parts = (node.module or "").split(".")
            if node.level or parts[0] not in ALLOWED_IMPORTS or any(_bad_attr(p) for p in parts[1:]):
                problems.append(f"import not allowed: from {node.module}")
            for a in node.names:
                if a.name == "*":
                    problems.append(f"import not allowed: from {node.module} import *")
                elif _bad_attr(a.name):
                    problems.append(f"import not allowed: from {node.module} import {a.name}")
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in BANNED_NAMES:
                problems.append(f"name not allowed: {node.id}")
        elif isinstance(node, ast.Attribute):
            if _bad_attr(node.attr):
                problems.append(f"attribute not allowed: .{node.attr}")
        elif isinstance(node, ast.MatchClass):
            for k in node.kwd_attrs:
                if _bad_attr(k):
                    problems.append(f"attribute not allowed: .{k}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            m = _DUNDER_STRING.search(text)
            if m:
                problems.append(f"dunder string not allowed: {m.group(0)!r}")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            problems.append("global/nonlocal not allowed")
    return sorted(set(problems))


# ----------------------------------------------------------------------------- worker only
_SRC_DIR = str(Path(__file__).resolve().parents[2])
_CHILD_GRACE_S = 1.0  # template deadline = timeout_s + grace (the parent watchdog allows more)
_MEMORY_LIMIT_BYTES = 4 << 30  # extra address space per child (Linux; macOS does not enforce it)
_MAX_RESULT_BYTES = 512 << 20
_OOM_PAYLOAD = b'{"ok": false, "error": "MemoryError", "error_type": "MemoryError"}'
_FALLBACK_PAYLOAD = b'{"ok": false, "error": "sandbox child failed", "error_type": "WorkerCrash"}'
_FRAME_CACHE: dict[tuple, object] = {}


class SandboxViolation(PermissionError):
    """Raised by the audit hook when executing code attempts a denied operation."""


class _JobTimeout(BaseException):
    pass


def _on_timeout(signum, frame):  # noqa: ARG001
    raise _JobTimeout("time limit exceeded")


def _make_audit_hook(read_roots: tuple[str, ...], frame_roots: tuple[str, ...]):
    """Build the ``sys.addaudithook`` callback for one child.

    Everything the hook needs is bound in this closure before user code runs (C functions such as
    ``posix.lstat``, methods of immutable builtin types, frozen sets of roots), so rebinding module
    attributes from user code cannot change its decisions. Symbolic links are resolved
    component-wise with ``lstat``/``readlink`` before a read root is checked."""
    import posix

    lstat, readlink, getcwd = posix.lstat, posix.readlink, posix.getcwd
    tuple_get, str_add, decode = tuple.__getitem__, str.__add__, bytes.decode
    type_attr, is_inst, type_ = type.__getattribute__, isinstance, type
    str_, bytes_, int_ = str, bytes, int
    module_type, modules = type(sys), sys.modules
    deny, import_error, os_error = SandboxViolation, ImportError, OSError
    allowed_imports = ALLOWED_IMPORTS
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_EXCL
    read_exact = frozenset(read_roots)
    read_prefixes = tuple(r + "/" for r in read_roots)
    frame_prefixes = tuple(r + "/" for r in frame_roots)
    protected_types = frozenset({"pandas", "numpy", "builtins"})
    deny_exact = frozenset({
        "code.__new__", "function.__new__", "sys.settrace", "sys.setprofile", "sys._current_frames",
        "sys._current_exceptions", "sys._settraceallthreads", "sys._setprofileallthreads",
        "sys.remote_exec", "builtins.input", "builtins.input/result", "builtins.breakpoint",
        "webbrowser.open",
    })
    deny_prefixes = (
        "os.", "subprocess.", "shutil.", "socket.", "ctypes.", "urllib.", "http.client.", "ftplib.",
        "smtplib.", "imaplib.", "poplib.", "nntplib.", "telnetlib.", "sqlite3.", "mmap.", "fcntl.",
        "pty.", "resource.", "signal.", "syslog.", "tempfile.", "pickle.", "gc.", "dbm.", "msvcrt.",
        "winreg.", "_winapi.", "sys.monitoring.", "cpython.run_", "ensurepip.",
    )

    def as_path(obj) -> str:
        t = type_(obj)
        if t is str_:
            return obj
        if t is bytes_:
            return decode(obj, "utf-8", "surrogateescape")
        if is_inst(obj, str_):
            return str_add("", obj)
        raise deny("sandbox: only str/bytes paths may be opened")

    def resolve(path: str) -> str:
        if not path.startswith("/"):
            path = getcwd() + "/" + path
        todo = path.split("/")
        todo.reverse()
        out: list[str] = []
        hops = 0
        while todo:
            name = todo.pop()
            if name == "" or name == ".":
                continue
            if name == "..":
                if out:
                    out.pop()
                continue
            out.append(name)
            cur = "/" + "/".join(out)
            try:
                mode = tuple_get(lstat(cur), 0)
            except os_error:
                continue
            if (mode & 0o170000) == 0o120000:
                out.pop()
                hops += 1
                if hops > 40:
                    raise deny("sandbox: too many symbolic links")
                target = readlink(cur)
                if target.startswith("/"):
                    out = []
                parts = target.split("/")
                parts.reverse()
                todo.extend(parts)
        return "/" + "/".join(out)

    def readable(path) -> bool:
        real = resolve(as_path(path))
        return real in read_exact or real.startswith(read_prefixes)

    def on_open(args):
        path, mode, flags = args[0], args[1], args[2]
        if type_(flags) is not int_ or flags & write_flags:
            raise deny("sandbox: opening files for writing is not allowed")
        if mode is not None:
            if type_(mode) is not str_ or "w" in mode or "a" in mode or "x" in mode or "+" in mode:
                raise deny("sandbox: opening files for writing is not allowed")
        if not readable(path):
            raise deny(f"sandbox: reading {as_path(path)!r} is not allowed")

    def on_listdir(args):
        path = args[0] if args else None
        if not readable("." if path is None else path):
            raise deny("sandbox: listing this directory is not allowed")

    def on_getframe(args):
        filename = args[0].f_code.co_filename
        if type_(filename) is not str_ or not filename.startswith(frame_prefixes):
            raise deny("sandbox: frame access is not allowed")

    def on_setattr(args):
        obj = args[0]
        if is_inst(obj, module_type):
            raise deny("sandbox: changing module attributes is not allowed")
        if is_inst(obj, type_):
            mod = type_attr(obj, "__module__")
            if type_(mod) is not str_ or mod.partition(".")[0] in protected_types:
                raise deny("sandbox: changing library types is not allowed")

    def on_import(args):
        name = args[0]
        if type_(name) is not str_:
            raise import_error("sandbox: import not allowed")
        top = name.partition(".")[0]
        if top not in allowed_imports and top not in modules:
            raise import_error(f"sandbox: import of {name!r} is not allowed")

    handlers = {
        "open": on_open, "os.listdir": on_listdir, "os.scandir": on_listdir,
        "sys._getframe": on_getframe, "object.__setattr__": on_setattr,
        "object.__delattr__": on_setattr, "import": on_import,
    }
    get_handler = handlers.get

    def audit_hook(event, args):
        handler = get_handler(event)
        if handler is not None:
            handler(args)
        elif event in deny_exact or event.startswith(deny_prefixes):
            raise deny(f"sandbox: {event} is not allowed")

    return audit_hook


def _path_roots(paths) -> tuple[str, ...]:
    out: list[str] = []
    for p in paths:
        if not p:
            continue
        for q in (os.path.normpath(os.path.abspath(p)), os.path.realpath(p)):
            if q != "/" and q not in out:
                out.append(q)
    return tuple(out)


def _template_roots() -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(read roots, frame roots): Python's stdlib/site-packages prefixes, plus for reads the
    repository's ``src`` directory and the system time-zone database."""
    lib = _path_roots((sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix))
    try:
        import zoneinfo

        tz = tuple(zoneinfo.TZPATH)
    except Exception:  # pragma: no cover
        tz = ()
    read = lib + tuple(r for r in _path_roots((_SRC_DIR,) + tz) if r not in lib)
    return read, lib


def _safe_builtins() -> dict:
    safe = {k: v for k, v in vars(builtins).items() if k not in BANNED_NAMES and not k.startswith("__")}
    safe["__build_class__"] = builtins.__build_class__
    safe["__name__"] = "__fincode_task__"

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        parts = str(name).split(".")
        names = [str(f) for f in (fromlist or ())]
        if (level or parts[0] not in ALLOWED_IMPORTS or any(_bad_attr(p) for p in parts[1:])
                or any(f == "*" or _bad_attr(f) for f in names)):
            raise ImportError(f"import not allowed: {name}")
        return real_import(name, globals, locals, fromlist, level)

    safe["__import__"] = guarded_import
    return safe


def _load_table(pd, fixture_dir: Path, spec: dict):
    """Fixture table from the template cache (loaded once, trusted code, before any fork)."""
    path = (fixture_dir / spec["file"]).resolve()
    key = (str(path), json.dumps(spec, sort_keys=True))
    if key not in _FRAME_CACHE:
        types = spec.get("types") or {}
        dtype, parse_dates = {}, []
        for col, t in types.items():
            t = (t or "").lower()
            if t in {"date", "datetime", "timestamp"}:
                parse_dates.append(col)
            elif t in {"int", "integer", "bigint"}:
                dtype[col] = "Int64"
            elif t in {"decimal", "real", "float", "numeric", "money"}:
                dtype[col] = "float64"
            elif t in {"bool", "boolean"}:
                dtype[col] = "boolean"
            else:
                dtype[col] = "str"
        if path.suffix == ".parquet":
            df = pd.read_parquet(path)
        else:
            df = pd.read_csv(path, dtype=dtype or None, parse_dates=parse_dates or False, keep_default_na=True)
        _FRAME_CACHE[key] = df
    return _FRAME_CACHE[key]


def _confine_read_csv(pd, root: Path | None) -> None:
    """Child only: ``pd.read_csv`` may read files under ``root`` (the job's fixture copy)."""
    original = pd.read_csv

    def read_csv(filepath_or_buffer, *args, **kwargs):
        p = Path(str(filepath_or_buffer))
        target = (Path.cwd() / p).resolve() if not p.is_absolute() else p.resolve()
        if root is None or not str(target).startswith(str(root) + os.sep):
            raise PermissionError(f"reading {filepath_or_buffer!r} is not allowed")
        return original(target, *args, **kwargs)

    pd.read_csv = read_csv


def _isolate_fds() -> None:
    fd = os.open(os.devnull, os.O_RDWR)
    for target in (0, 1, 2):
        if fd != target:
            os.dup2(fd, target)
    if fd > 2:
        os.close(fd)


def _child_limits(cpu_s: int) -> None:
    import resource

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # writes fail with EFBIG instead of killing us

    def cap(res: int, soft: int, hard: int | None = None) -> None:
        hard = soft if hard is None else hard
        try:
            _, cur = resource.getrlimit(res)
            if cur != resource.RLIM_INFINITY:
                soft, hard = min(soft, cur), min(hard, cur)
            resource.setrlimit(res, (soft, hard))
        except (ValueError, OSError):  # pragma: no cover - platform dependent
            pass

    cap(resource.RLIMIT_FSIZE, 0)
    cap(resource.RLIMIT_CORE, 0)
    cap(resource.RLIMIT_CPU, cpu_s, cpu_s + 1)
    cap(resource.RLIMIT_NPROC, 0)  # no further processes (on Linux also no new threads)
    if sys.platform.startswith("linux"):  # pragma: no cover - macOS does not enforce RLIMIT_AS
        try:
            with open("/proc/self/statm", encoding="ascii") as fh:
                vm = int(fh.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError):
            vm = 0
        cap(resource.RLIMIT_AS, vm + _MEMORY_LIMIT_BYTES)


def _child_run(job: dict, tables: dict, cwd: str, data_root: str | None, read_roots: tuple[str, ...],
               frame_roots: tuple[str, ...], timeout_s: float, cpu_s: int, t0: float, pd, np, to_result) -> dict:
    _isolate_fds()
    _child_limits(cpu_s)
    signal.signal(signal.SIGALRM, _on_timeout)
    signal.signal(signal.SIGXCPU, _on_timeout)
    namespace = {"__builtins__": _safe_builtins(), "pd": pd, "np": np}
    for name, frame in tables.items():
        namespace[name] = frame.copy(deep=False)  # copy-on-write: one independent view per name
    os.chdir(cwd)
    _confine_read_csv(pd, Path(data_root) if data_root else None)
    roots = read_roots + ((data_root,) if data_root else ())
    sys.addaudithook(_make_audit_hook(roots, frame_roots))
    captured = io.StringIO()
    real_stdout = sys.stdout
    signal.setitimer(signal.ITIMER_REAL, timeout_s)
    try:
        sys.stdout = captured
        exec(compile(job["code"], "<task>", "exec"), namespace)  # noqa: S102 - policy-checked, sandboxed
    except _JobTimeout as exc:
        return {"ok": False, "error": str(exc), "error_type": "Timeout", "elapsed_s": round(time.monotonic() - t0, 6)}
    except BaseException as exc:  # noqa: BLE001 - report every failure as data
        tb = traceback.format_exception_only(type(exc), exc)[-1].strip()
        return {"ok": False, "error": tb[:2000], "error_type": type(exc).__name__,
                "elapsed_s": round(time.monotonic() - t0, 6)}
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        sys.stdout = real_stdout
    var = job.get("result_variable", "result")
    if var not in namespace:
        return {"ok": False, "error": f"variable {var!r} not defined", "error_type": "NoResult",
                "elapsed_s": round(time.monotonic() - t0, 6)}
    try:
        res = to_result(namespace[var], max_rows=int(job.get("max_rows", 200_000)))
    except _JobTimeout as exc:
        return {"ok": False, "error": str(exc), "error_type": "Timeout"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"result conversion failed: {exc}", "error_type": "ResultError"}
    return {"ok": True, "result": res, "elapsed_s": round(time.monotonic() - t0, 6),
            "stdout_tail": captured.getvalue()[-500:]}


def _child_main(wfd: int, *args) -> None:
    """Entry point of the forked child; never returns."""
    payload = _FALLBACK_PAYLOAD
    try:
        out = _child_run(*args)
        payload = json.dumps(out, ensure_ascii=False, default=str).encode("utf-8")
    except MemoryError:
        payload = _OOM_PAYLOAD
    except BaseException as exc:  # noqa: BLE001
        try:
            etype = "Timeout" if isinstance(exc, _JobTimeout) else type(exc).__name__
            payload = json.dumps({"ok": False, "error": str(exc)[:2000], "error_type": etype}).encode("utf-8")
        except BaseException:  # noqa: BLE001
            payload = _FALLBACK_PAYLOAD
    finally:
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(wfd, view):]
        finally:
            os._exit(0)


def _sanitize(out) -> dict:
    """The child's answer is untrusted data: keep known fields with the expected types only."""
    if not isinstance(out, dict):
        raise ValueError("child result is not an object")
    clean: dict = {}
    res = out.get("result")
    if out.get("ok") is True and isinstance(res, dict):
        clean.update(ok=True, result=res, stdout_tail=str(out.get("stdout_tail") or "")[-500:])
    else:
        clean.update(ok=False, error=str(out.get("error") or "")[:2000] or None,
                     error_type=str(out.get("error_type") or "ResultError")[:100])
    elapsed = out.get("elapsed_s")
    if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool):
        clean["elapsed_s"] = float(elapsed)
    return clean


def _fork_job(job: dict, tables: dict, cwd: str, data_root: str | None, read_roots, frame_roots,
              timeout_s: float, t0: float, pd, np, to_result) -> dict:
    cpu_s = int(math.ceil(timeout_s)) + 1
    rfd, wfd = os.pipe()
    pid = os.fork()
    if pid == 0:  # child
        os.close(rfd)
        _child_main(wfd, job, tables, cwd, data_root, read_roots, frame_roots, timeout_s, cpu_s, t0, pd, np,
                    to_result)
    os.close(wfd)
    deadline = time.monotonic() + timeout_s + _CHILD_GRACE_S
    chunks: list[bytes] = []
    size, stop = 0, None
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                stop = "timeout"
                break
            ready, _, _ = select.select([rfd], [], [], left)
            if not ready:
                continue
            chunk = os.read(rfd, 1 << 20)
            if not chunk:
                break
            size += len(chunk)
            if size > _MAX_RESULT_BYTES:
                stop = "oversize"
                break
            chunks.append(chunk)
    finally:
        os.close(rfd)
    reaped = None
    while stop is None:  # the pipe can close before the child exits: keep the deadline
        reaped = os.wait4(pid, os.WNOHANG)
        if reaped[0]:
            break
        if time.monotonic() >= deadline:
            stop = "timeout"
        else:
            time.sleep(0.0005)
    if stop:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:  # pragma: no cover
            pass
        reaped = os.wait4(pid, 0)
    _, status, usage = reaped
    elapsed = round(time.monotonic() - t0, 6)
    if stop == "timeout":
        return {"ok": False, "error": "time limit exceeded", "error_type": "Timeout", "elapsed_s": elapsed}
    if stop == "oversize":
        return {"ok": False, "error": f"result exceeds {_MAX_RESULT_BYTES} bytes", "error_type": "ResultError",
                "elapsed_s": elapsed}
    if chunks:
        try:
            return _sanitize(json.loads(b"".join(chunks)))
        except ValueError:
            pass
    if os.WIFSIGNALED(status):
        sig = os.WTERMSIG(status)
        cpu = usage.ru_utime + usage.ru_stime
        if sig == signal.SIGXCPU or (sig == signal.SIGKILL and cpu >= cpu_s - 0.5):
            return {"ok": False, "error": "CPU time limit exceeded", "error_type": "Timeout", "elapsed_s": elapsed}
        try:
            name = signal.Signals(sig).name
        except ValueError:  # pragma: no cover
            name = str(sig)
        if sig == signal.SIGKILL:
            return {"ok": False, "error": "sandbox child killed by SIGKILL (likely out of memory)",
                    "error_type": "MemoryError", "elapsed_s": elapsed}
        return {"ok": False, "error": f"sandbox child killed by {name}", "error_type": "WorkerCrash",
                "elapsed_s": elapsed}
    return {"ok": False, "error": f"sandbox child exited with status {os.WEXITSTATUS(status)} without a result",
            "error_type": "WorkerCrash", "elapsed_s": elapsed}


def _execute(job: dict, pd, np, to_result, read_roots, frame_roots, workdir: str) -> dict:
    t0 = time.monotonic()
    problems = check_policy(job["code"])
    if problems:
        etype = "SyntaxError" if problems[0].startswith("SyntaxError") else "PolicyViolation"
        return {"ok": False, "error": "; ".join(problems), "error_type": etype}
    mode = job.get("mode", "frames")
    fixture_dir = Path(job["fixture_dir"]).resolve() if job.get("fixture_dir") else None
    timeout_s = float(job.get("timeout_s", 20.0))
    tables = {name: _load_table(pd, fixture_dir, spec) for name, spec in (job.get("tables") or {}).items()}
    jobdir = tempfile.mkdtemp(prefix="fcs_job_", dir=workdir)
    try:
        cwd, data_root = jobdir, None
        if mode == "v1_files" and fixture_dir is not None:
            cwd = os.path.join(jobdir, "fixture")
            shutil.copytree(fixture_dir, cwd, symlinks=False)
            data_root = os.path.realpath(cwd)
        return _fork_job(job, tables, cwd, data_root, read_roots, frame_roots, timeout_s, t0, pd, np, to_result)
    finally:
        shutil.rmtree(jobdir, ignore_errors=True)


def _warm_up(pd, np, to_result) -> None:
    """Trusted code run once in the template: pandas imports many modules lazily on first use.
    Importing them here means forked children neither pay for nor need these imports."""
    import datetime
    import decimal
    import statistics

    df = pd.DataFrame({
        "k": ["a", "b", "a", "c"], "g": ["x", "x", "y", "y"], "v": [1.5, 2.0, None, 4.0],
        "n": pd.array([1, 2, 3, None], dtype="Int64"), "b": pd.array([True, False, None, True], dtype="boolean"),
        "d": pd.to_datetime(["2024-01-31", "2024-02-29", "2024-03-31", None]),
    })
    s, d, v = df["k"].astype("str"), df["d"], df["v"]
    steps = [
        lambda: df.groupby("k", dropna=False).agg(total=("v", "sum"), cnt=("n", "count"), first=("d", "min")),
        lambda: df.groupby(["k", "g"], as_index=False)["v"].agg(["sum", "mean", "max", "std", "median", "nunique"]),
        lambda: df.groupby("k")["v"].transform("mean"),
        lambda: df.groupby("k")["v"].rank(method="dense"),
        lambda: df.groupby("k").cumcount(),
        lambda: df.groupby("k")["v"].shift(1),
        lambda: df.groupby("k")["v"].cumsum(),
        lambda: df.groupby("k").head(1),
        lambda: df.groupby("k").filter(lambda x: len(x) > 1),
        lambda: df.groupby("k").apply(lambda x: x["v"].sum(), include_groups=False),
        lambda: df.groupby(pd.Grouper(key="d", freq="ME"))["v"].sum(),
        lambda: df.groupby("k").size().reset_index(name="c"),
        lambda: df.merge(df[["k", "g"]].drop_duplicates(), on="k", how="left", indicator=True),
        lambda: df.merge(df, on=["k", "g"], how="outer", suffixes=("_l", "_r")),
        lambda: pd.merge_asof(df.dropna().sort_values("d"), df.dropna().sort_values("d"), on="d"),
        lambda: df.set_index("k").join(df.set_index("k"), rsuffix="_r"),
        lambda: df.pivot_table(index="k", columns="g", values="v", aggfunc="sum", fill_value=0, margins=True),
        lambda: df.pivot(index="k", columns="g", values="v") if not df.duplicated(["k", "g"]).any() else None,
        lambda: df.set_index(["k", "g"])["v"].unstack().stack(),
        lambda: pd.crosstab(df["k"], df["g"], normalize="index"),
        lambda: df.melt(id_vars=["k"], value_vars=["v"]),
        lambda: pd.get_dummies(df["k"]),
        lambda: pd.concat([df, df], ignore_index=True).drop_duplicates(subset=["k"], keep="last"),
        lambda: df.sort_values(["k", "v"], ascending=[True, False], na_position="last"),
        lambda: df.set_index("d").sort_index().resample("ME")["v"].sum(),
        lambda: df.set_index("d").sort_index()["v"].resample("QE").mean(),
        lambda: v.rolling(2, min_periods=1).mean(),
        lambda: v.expanding().sum(),
        lambda: v.ewm(span=2).mean(),
        lambda: pd.cut(v, bins=[0, 2, 5], labels=["lo", "hi"], right=True),
        lambda: pd.qcut(v, 2, duplicates="drop"),
        lambda: (d.dt.to_period("M").astype(str), d.dt.strftime("%Y-%m"), d.dt.year, d.dt.quarter,
                 d.dt.month_name(), d.dt.day_name(), d.dt.days_in_month, d.dt.dayofweek, d.dt.normalize(),
                 d.dt.floor("D"), d.dt.to_period("Q").dt.qyear, d.dt.is_month_end, d.dt.date),
        lambda: d.dt.tz_localize("UTC").dt.tz_convert("Europe/London"),
        lambda: (d - d.min()).dt.days,
        lambda: (s.str.upper(), s.str.lower(), s.str.contains("a", na=False), s.str.startswith("a"),
                 s.str.extract(r"(a)"), s.str.split("a", expand=True), s.str.replace("a", "b", regex=True),
                 s.str.len(), s.str.strip(), s.str.zfill(3), s.str.cat(sep=","), s.str.slice(0, 1),
                 s.str.match(r"^a"), s.str.findall("a"), s.str.pad(3), s.str.title()),
        lambda: (v.rank(method="dense"), v.pct_change(fill_method=None), v.shift(1), v.diff(), v.cumsum(),
                 v.cumprod(), v.clip(0, 3), v.round(2), v.abs(), v.quantile([0.25, 0.5]), v.describe(),
                 v.nlargest(2), v.nsmallest(2), v.idxmax(), v.mode(), v.interpolate(), v.fillna(0),
                 v.between(1, 2), v.map({1.5: "x"}), v.where(v > 1), v.mask(v > 1), v.agg(["sum", "mean"]),
                 v.value_counts(bins=2), v.std(), v.var(), v.cov(v), v.corr(v), v.prod()),
        lambda: (df["k"].value_counts(normalize=True), df["k"].nunique(), df["k"].astype("category").cat.codes,
                 df["k"].isin(["a"]), df["k"].unique(), df["k"].factorize(), df["k"].duplicated()),
        lambda: (df.fillna({"v": 0}), df.dropna(), df.isna().sum(), df.duplicated(), df.T, df.assign(z=1),
                 df.apply(lambda r: r["v"], axis=1), df.select_dtypes("number"), df.astype({"v": "float64"}),
                 df.corr(numeric_only=True), df.rename(columns={"v": "w"}), df.replace({"a": "z"}),
                 df.explode("k"), df.to_dict("records"), list(df.itertuples()), df.reset_index(drop=True),
                 df.nlargest(2, "v"), df.loc[df["v"] > 1, ["k", "v"]], df.iloc[:2], df.sum(numeric_only=True),
                 df.cumsum(numeric_only=True), df.describe(include="all"), df.info(buf=io.StringIO())),
        lambda: (np.where(v > 2, "hi", "lo"), np.select([v > 2], ["hi"], default="lo"), np.isclose(v, 1.5),
                 np.percentile([1, 2], 50), np.nan_to_num(v.to_numpy()), np.round(v, 1), np.log(v), np.sqrt(v),
                 np.unique(np.array([2, 1])), np.datetime64("2024-01-01"), np.busday_count("2024-01-01", "2024-02-01"),
                 np.cumsum([1, 2]), np.average([1, 2], weights=[1, 1]), np.linalg.norm([1.0, 2.0])),
        lambda: (pd.to_numeric(pd.Series(["1", "x"]), errors="coerce"), pd.to_timedelta([1], unit="D"),
                 pd.date_range("2024-01-01", periods=3, freq="MS"), pd.bdate_range("2024-01-01", periods=3),
                 pd.period_range("2024-01", periods=3, freq="M"), pd.Timestamp("2024-01-31") + pd.offsets.MonthEnd(1),
                 pd.Timestamp("2024-01-31") - pd.DateOffset(months=1), pd.Period("2024Q1"),
                 pd.Timestamp("2024-03-31").to_period("Q").qyear, pd.to_datetime("31/01/2024", format="%d/%m/%Y"),
                 pd.to_datetime(pd.Series(["2024-01-01", "bad"]), errors="coerce"), pd.Timedelta(days=1),
                 pd.offsets.QuarterEnd(), pd.offsets.YearBegin(), pd.offsets.BDay(1), pd.isna(1), pd.NA, pd.NaT),
        lambda: (decimal.Decimal("1.10").quantize(decimal.Decimal("0.1"), rounding=decimal.ROUND_HALF_UP),
                 statistics.median([1, 2]), statistics.mean([1, 2]), datetime.date(2024, 1, 1).isoformat()),
    ]
    for step in steps:
        try:
            out = step()
            for item in out if isinstance(out, tuple) else (out,):
                try:
                    to_result(item)
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 - warm-up is best effort
            pass


def main() -> int:
    # Our own trusted package (for the result converter); user code cannot import it.
    sys.path.insert(0, _SRC_DIR)
    from fincode_synth.execution.results import to_result

    import numpy as np
    import pandas as pd

    for name in sorted(ALLOWED_IMPORTS):
        __import__(name)
    warnings.filterwarnings("ignore", category=DeprecationWarning, message=r".*fork\(\) may lead to deadlocks")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        _warm_up(pd, np, to_result)
    read_roots, frame_roots = _template_roots()
    workdir = tempfile.mkdtemp(prefix="fcs_sandbox_")  # job directories; the parent removes it on close
    proto = sys.stdout
    proto.write(json.dumps({"ready": True, "pandas": pd.__version__, "workdir": workdir}) + "\n")
    proto.flush()
    try:
        _serve(proto, pd, np, to_result, read_roots, frame_roots, workdir)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


def _serve(proto, pd, np, to_result, read_roots, frame_roots, workdir: str) -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            job = json.loads(line)
        except json.JSONDecodeError as exc:
            out = {"ok": False, "error": f"bad job: {exc}", "error_type": "ProtocolError"}
        else:
            try:
                out = _execute(job, pd, np, to_result, read_roots, frame_roots, workdir)
            except BaseException as exc:  # noqa: BLE001
                out = {"ok": False, "error": str(exc)[:2000], "error_type": type(exc).__name__}
            out["id"] = job.get("id")
        proto.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
        proto.flush()


if __name__ == "__main__":
    raise SystemExit(main())
