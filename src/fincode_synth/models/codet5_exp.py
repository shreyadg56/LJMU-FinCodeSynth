"""CodeT5 experiments on the frozen benchmark (Phase 2, experiments after Phase 1B).

Configurations (one model family, so comparisons isolate finance adaptation and schema grounding):

* ``G-basic`` / ``G-enh`` – general-data model: CodeT5 fine-tuned for ``steps`` updates on the general
  training pools (Spider SQL, CoNaLa + MBPP Python).
* ``F-basic`` / ``F-enh`` – finance-adapted model under a **matched training budget**: the identical run
  for the first ``steps // 2`` updates (same start checkpoint, seed, data order, optimiser and schedule),
  then ``steps // 2`` updates on the finance training pools (FINCH + synthetic v2 SQL, synthetic v2
  Pandas). Both models therefore receive the same number of updates and examples; only the data of the
  second half differs.
* ``basic`` schema context: selected tables with table and column names. ``enh`` (enhanced grounding)
  adds column types, logical types, units, short descriptions, keys, join relationships and the
  business context (currency, fiscal year, as-of date, rule definitions). Table selection is identical
  for both (lexical overlap with the request, computed on names only).

Inference uses greedy decoding and keeps the first candidate only; no test output is used for
selection. Training batches sample SQL and Python with equal probability.

Commands (``PYTHONPATH=src python -m fincode_synth.models.codet5_exp ...``)::

    tune     --lrs 5e-5 2e-4 5e-4 --steps 300        # F-basic schedule, scored on validation
    train    --grounding basic|enh --lr X --steps N  # writes G-* and F-* checkpoints
    predict  --config F-enh --split test|validation  # predictions/*.jsonl.gz
    score    --config F-enh --split test             # scores/*.csv.gz (+ traces)

Checkpoints go to ``artifacts/codet5_runs`` (git-ignored). Generated code for FINCH records is kept in
``artifacts/codet5_runs/predictions_finch`` only (licence: FINCH may not be redistributed).
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import csv
import gzip
import io
import json
import math
import random
import re
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.env import environment
from ..common.records import model_input
from ..curation.load import _source_id, iter_curated, load_manifest

ROOT = Path(".")
OUT = Path("reports/phase2/codet5")
ART = Path("artifacts/codet5_runs")
BASE_MODEL = Path("artifacts/models/codet5-small")
SEED = 42
BATCH = 16
MAX_SRC, MAX_TGT = 768, 256
WARMUP = 0.05
PAD_MULTIPLE = 64  # training batches only; memory housekeeping, no effect on the loss
GENERAL_POOLS = {"sql": "general_sql.train", "python": "general_python.train"}
FINANCE_POOLS = {"sql": "finance_sql.train", "python": "finance_python.train"}
CONFIGS = ("G-basic", "F-basic", "G-enh", "F-enh")
_WORD = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------------------- prompts
def _words(s: str) -> set[str]:
    return set(_WORD.findall(s.lower().replace("_", " ")))


def select_tables(mi: Mapping[str, Any], max_chars: int = 1400) -> list[dict[str, Any]]:
    """Tables shown to the model: all of them when their names fit ``max_chars``, otherwise the tables
    ranked by lexical overlap of their table/column names with the request (table-name hits weigh 2),
    added in rank order while they fit, plus tables joined to an already selected table."""
    tables = list(mi["schema"].get("tables") or [])
    names_len = sum(len(t["name"]) + sum(len(c["name"]) + 2 for c in t.get("columns") or []) for t in tables)
    if names_len <= max_chars:
        return tables
    q = _words(mi["intent"])
    def score(t: Mapping[str, Any]) -> float:
        cols = set().union(*(_words(c["name"]) for c in t.get("columns") or [])) if t.get("columns") else set()
        return 2 * len(q & _words(t["name"])) + len(q & cols)
    ranked = sorted(tables, key=lambda t: (-score(t), t["name"]))
    out, used = [], 0
    for t in ranked:
        size = len(t["name"]) + sum(len(c["name"]) + 2 for c in t.get("columns") or [])
        if out and (used + size > max_chars or score(t) == 0):
            continue
        out.append(t)
        used += size
    return out


def _col_basic(c: Mapping[str, Any]) -> str:
    return c["name"]


def _col_enh(c: Mapping[str, Any]) -> str:
    bits = [c["name"], (c.get("logical_type") or c.get("type") or "").lower()]
    if c.get("primary_key"):
        bits.append("pk")
    if c.get("foreign_key"):
        bits.append(f"-> {c['foreign_key']}")
    if c.get("unit"):
        bits.append(f"[{c['unit']}]")
    if c.get("allowed_values"):
        bits.append("{" + ",".join(map(str, c["allowed_values"][:4])) + "}")
    if c.get("description"):
        bits.append(f'"{c["description"][:40]}"')
    return " ".join(b for b in bits if b)


def build_prompt(rec: Mapping[str, Any], grounding: str) -> str:
    """Model input text from the record's inference-time material only (``model_input``)."""
    mi = model_input(rec)
    tabs = select_tables(mi)
    col = _col_enh if grounding == "enh" else _col_basic
    sep = "; " if grounding == "enh" else ", "
    schema = " | ".join(f"{t['name']}({sep.join(col(c) for c in t.get('columns') or [])})" for t in tabs)
    parts = [f"{mi['language']}:", mi["intent"], "|| tables:", schema or "(none)"]
    if grounding == "enh":
        names = {t["name"] for t in tabs}
        joins = [f"{j['left']} = {j['right']}" for j in mi["schema"].get("joins") or []
                 if j["left"].split(".")[0] in names and j["right"].split(".")[0] in names]
        if joins:
            parts += ["|| joins:", "; ".join(joins)]
        bc = mi["schema"].get("business_context") or {}
        ctx = [f"{k}={bc[k]}" for k in ("reporting_currency", "functional_currency", "fiscal_year_start_month",
                                         "as_of_date", "sign_convention") if bc.get(k) not in (None, "", [])]
        ctx += [f"{k}: {str(v)[:200]}" for k, v in sorted((bc.get("definitions") or {}).items())]
        if ctx:
            parts += ["|| context:", "; ".join(ctx)]
    return " ".join(parts)


# ------------------------------------------------------------------------------------------ data
def load_pool(pools: Mapping[str, str]) -> dict[str, list[dict[str, Any]]]:
    return {lang: sorted(iter_curated(pool=p), key=lambda r: r["task_id"]) for lang, p in pools.items()}


class Sampler:
    """Language-balanced sampling without replacement within each language (reshuffled per epoch)."""

    def __init__(self, by_lang: Mapping[str, Sequence[Mapping[str, Any]]], seed: int):
        self.by_lang = {k: list(v) for k, v in by_lang.items() if v}
        self.rng = random.Random(seed)
        self.order = {k: [] for k in self.by_lang}

    def _next(self, lang: str) -> Mapping[str, Any]:
        if not self.order[lang]:
            self.order[lang] = list(range(len(self.by_lang[lang])))
            self.rng.shuffle(self.order[lang])
        return self.by_lang[lang][self.order[lang].pop()]

    def batch(self, n: int) -> list[Mapping[str, Any]]:
        langs = sorted(self.by_lang)
        return [self._next(self.rng.choice(langs)) for _ in range(n)]

    def state(self) -> dict[str, Any]:
        return {"rng": self.rng.getstate(), "order": copy.deepcopy(self.order)}

    def restore(self, st: Mapping[str, Any]) -> None:
        self.rng.setstate(st["rng"])
        self.order = copy.deepcopy(st["order"])


def _device() -> str:
    import torch
    return "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")


def _encode(tok, recs: Sequence[Mapping[str, Any]], grounding: str, device: str, labels: bool = True,
            pad_multiple: int | None = None):
    # pad_multiple limits the number of tensor shapes the MPS allocator caches (memory only)
    enc = tok([build_prompt(r, grounding) for r in recs], max_length=MAX_SRC, truncation=True, padding=True,
              pad_to_multiple_of=pad_multiple, return_tensors="pt")
    if labels:
        lab = tok([r["reference"]["code"] for r in recs], max_length=MAX_TGT, truncation=True, padding=True,
                  pad_to_multiple_of=pad_multiple, return_tensors="pt").input_ids
        lab[lab == tok.pad_token_id] = -100
        enc["labels"] = lab
    return {k: v.to(device) for k, v in enc.items()}


# ------------------------------------------------------------------------------------- training
def _set_seed(seed: int) -> None:
    import numpy as np
    import torch
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def val_loss(model, tok, recs: Sequence[Mapping[str, Any]], grounding: str, device: str) -> float:
    import torch
    model.eval()
    tot = n = 0.0
    with torch.no_grad():
        for i in range(0, len(recs), 32):
            b = recs[i:i + 32]
            tot += model(**_encode(tok, b, grounding, device)).loss.item() * len(b)
            n += len(b)
    model.train()
    return tot / n


def _to_cpu(obj: Any) -> Any:
    """Deep copy of an optimiser state with every tensor on the CPU (the halfway snapshot)."""
    import torch
    if isinstance(obj, torch.Tensor):
        return obj.detach().to("cpu", copy=True)
    if isinstance(obj, dict):
        return {k: _to_cpu(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(_to_cpu(v) for v in obj)
    return copy.deepcopy(obj)


def train_pair(*, grounding: str, lr: float, steps: int, out_dir: Path, val_recs: Sequence[Mapping[str, Any]],
               log=print, save: bool = True) -> tuple[dict[str, Any], Any, Any]:
    """Train G (``steps`` updates on general data) and F (first half shared, second half finance data)."""
    import torch
    from transformers import AutoTokenizer, T5ForConditionalGeneration, get_linear_schedule_with_warmup

    _set_seed(SEED)
    device = _device()
    tok = AutoTokenizer.from_pretrained(BASE_MODEL)
    model = T5ForConditionalGeneration.from_pretrained(BASE_MODEL).to(device).train()
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=0.01)
    sched = get_linear_schedule_with_warmup(opt, max(1, int(WARMUP * steps)), steps)
    general, finance = Sampler(load_pool(GENERAL_POOLS), SEED), Sampler(load_pool(FINANCE_POOLS), SEED + 1)
    half = steps // 2
    hist: dict[str, list[dict[str, Any]]] = {"G": [], "F": []}

    def run(sampler: Sampler, start: int, stop: int, tag: str) -> None:
        t0, losses = time.time(), []
        for step in range(start, stop):
            loss = model(**_encode(tok, sampler.batch(BATCH), grounding, device, pad_multiple=PAD_MULTIPLE)).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step(); sched.step(); opt.zero_grad(set_to_none=True)
            losses.append(loss.item())
            if device == "mps" and (step + 1) % 25 == 0:
                torch.mps.empty_cache()
            if (step + 1) % 50 == 0 or step + 1 == stop:
                hist[tag].append({"step": step + 1, "train_loss": round(sum(losses) / len(losses), 4),
                                  "lr": sched.get_last_lr()[0], "elapsed_s": round(time.time() - t0, 1)})
                log(f"[{tag}-{grounding} lr={lr:g}] step {step + 1}/{steps} loss {hist[tag][-1]['train_loss']:.3f} "
                    f"({time.time() - t0:.0f}s)")
                losses = []

    t_start = time.time()
    run(general, 0, half, "G")
    snap = {"model": {k: v.detach().to("cpu", copy=True) for k, v in model.state_dict().items()},
            "opt": _to_cpu(opt.state_dict()), "sched": copy.deepcopy(sched.state_dict()),
            "torch_rng": torch.get_rng_state(),
            "device_rng": torch.mps.get_rng_state() if device == "mps" else
                          (torch.cuda.get_rng_state() if device == "cuda" else None)}
    if device == "mps":
        torch.mps.empty_cache()
    hist["F"] = list(hist["G"])
    run(general, half, steps, "G")
    res: dict[str, Any] = {"grounding": grounding, "lr": lr, "steps": steps, "batch": BATCH, "seed": SEED,
                           "device": device, "shared_steps": half}
    res["G_val_loss"] = round(val_loss(model, tok, val_recs, grounding, device), 4)
    if save:
        model.save_pretrained(out_dir / f"G-{grounding}"); tok.save_pretrained(out_dir / f"G-{grounding}")
    model.load_state_dict(snap["model"]); opt.load_state_dict(snap["opt"]); sched.load_state_dict(snap["sched"])
    torch.set_rng_state(snap["torch_rng"])
    if device == "mps":
        torch.mps.set_rng_state(snap["device_rng"])
    elif device == "cuda":
        torch.cuda.set_rng_state(snap["device_rng"])
    del snap
    run(finance, half, steps, "F")
    res["F_val_loss"] = round(val_loss(model, tok, val_recs, grounding, device), 4)
    if save:
        model.save_pretrained(out_dir / f"F-{grounding}"); tok.save_pretrained(out_dir / f"F-{grounding}")
    res["train_runtime_s"] = round(time.time() - t_start, 1)
    res["history"] = hist
    return res, model, tok


# ----------------------------------------------------------------------------------- inference
def generate(model, tok, recs: Sequence[Mapping[str, Any]], grounding: str, *, batch: int = 32, log=print) -> list[str]:
    import torch
    device = next(model.parameters()).device
    model.eval()
    order = sorted(range(len(recs)), key=lambda i: len(build_prompt(recs[i], grounding)))
    out: list[str | None] = [None] * len(recs)
    t0 = time.time()
    with torch.no_grad():
        for s in range(0, len(order), batch):
            idx = order[s:s + batch]
            enc = _encode(tok, [recs[i] for i in idx], grounding, str(device), labels=False)
            gen = model.generate(**enc, max_new_tokens=MAX_TGT, num_beams=1, do_sample=False)
            for i, g in zip(idx, tok.batch_decode(gen, skip_special_tokens=True)):
                out[i] = g
            if (s // batch) % 20 == 0:
                log(f"  generated {min(s + batch, len(order))}/{len(order)} ({time.time() - t0:.0f}s)")
    return [o or "" for o in out]


def eval_records(split: str) -> list[dict[str, Any]]:
    return sorted(iter_curated(partition=split), key=lambda r: r["task_id"])


def is_finch(rec: Mapping[str, Any]) -> bool:
    return _source_id(rec) == "finch"


def write_predictions(config: str, split: str, recs: Sequence[Mapping[str, Any]], preds: Sequence[str],
                      meta: Mapping[str, Any]) -> None:
    pub = OUT / "predictions" / f"{config}.{split}.jsonl.gz"
    loc = ART / "predictions_finch" / f"{config}.{split}.jsonl.gz"
    for p in (pub, loc):
        p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(pub, "wt", encoding="utf-8") as fp, gzip.open(loc, "wt", encoding="utf-8") as fl:
        for r, c in zip(recs, preds):
            row = {"config": config, "split": split, "task_id": r["task_id"], "prediction": c}
            (fl if is_finch(r) else fp).write(json.dumps(row, ensure_ascii=False) + "\n")
    (OUT / "predictions" / f"{config}.{split}.meta.json").write_text(json.dumps(meta, indent=2) + "\n")


def read_predictions(config: str, split: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in (OUT / "predictions" / f"{config}.{split}.jsonl.gz", ART / "predictions_finch" / f"{config}.{split}.jsonl.gz"):
        if p.exists():
            with gzip.open(p, "rt", encoding="utf-8") as f:
                for line in f:
                    d = json.loads(line)
                    out[d["task_id"]] = d["prediction"]
    return out


# -------------------------------------------------------------------------------------- scoring
SCORE_FIELDS = ["config", "split", "task_id", "task_family_id", "language", "source", "primary_slice", "slices",
                "style", "difficulty", "domain", "task_category", "db_id", "code_struct", "prompt_truncated",
                "em", "syntax_ok", "executable", "ex", "exec_ok", "fixtures_matched", "n_fixtures", "error_types",
                "outcome", "fixture_outcomes", "scorer"]


def _finch_scorer():
    """FINCH gold-execution scorer (``evaluation.finch_gold``) or ``None`` when gold outputs are absent.
    Excluded from execution scoring (EM only): degenerate golds (empty, all-NULL or all-zero –
    ``tasks.build.is_degenerate``; a constant query matches them, and most FINCH all-zero golds come from
    lower-cased string literals) and golds that depend on row scan order."""
    try:
        from ..evaluation import finch_gold as FG
        from ..tasks.build import is_degenerate
        gold = FG.load_gold(ROOT)
        summ = json.loads((ROOT / "reports/phase2/finch_gold/finch_gold_summary.json").read_text())["gold"]
    except Exception:
        return None
    if not gold:
        return None
    drop = set(summ.get("ok_all_null_task_ids") or []) | set(summ.get("order_sensitive_task_ids") or [])
    drop |= {t for t, g in gold.items() if g.get("status") == "ok" and is_degenerate(g.get("expected"))}
    gold = {t: ({**g, "status": "excluded_degenerate"} if t in drop else g) for t, g in gold.items()}
    return FG.FinchGoldScorer(gold, timeout_s=15.0, root=ROOT)


def score_predictions(config: str, split: str, *, log=print, n_traces: int = 1) -> list[dict[str, Any]]:
    from transformers import AutoTokenizer
    from ..evaluation.v2_harness import Scorer

    preds = read_predictions(config, split)
    recs = [r for r in eval_records(split) if r["task_id"] in preds]
    tok = AutoTokenizer.from_pretrained(BASE_MODEL)
    grounding = grounding_of(config)
    fsc = _finch_scorer()
    rows, traces = [], {"sql": [], "python": []}
    t0 = time.time()
    with Scorer(py_timeout_s=10.0) as sc:
        for i, r in enumerate(recs):
            code = preds[r["task_id"]]
            if is_finch(r) and fsc is not None:
                res, scorer = fsc.score(r, code), "finch_gold"
            else:
                res, scorer = sc.score(r, code), "v2_harness"
            cur = r.get("curation") or {}
            rows.append({"config": config, "split": split, "task_id": r["task_id"],
                         "task_family_id": r["task_family_id"], "language": r["language"], "source": _source_id(r),
                         "primary_slice": cur.get("primary_slice"), "slices": ";".join(r.get("eval_slices") or []),
                         "style": r["intent"]["style"], "difficulty": r.get("difficulty"), "domain": r.get("domain"),
                         "task_category": r.get("task_category"), "db_id": r["schema"].get("db_id"),
                         "code_struct": (r.get("keys") or {}).get("code_struct"),
                         "prompt_truncated": len(tok(build_prompt(r, grounding)).input_ids) > MAX_SRC,
                         **{k: res.get(k) for k in SCORE_FIELDS if k in res}, "scorer": scorer})
            if n_traces and scorer == "v2_harness" and res.get("executable") and not is_finch(r):
                lst = traces[r["language"]]
                kind = "pass" if res.get("ex") else "fail"
                if sum(t["kind"] == kind for t in lst) < n_traces:  # first pass and first fail per language
                    t = sc.trace(r, code)
                    t.update(kind=kind, prompt=build_prompt(r, grounding))
                    lst.append(t)
            if (i + 1) % 500 == 0:
                log(f"  scored {i + 1}/{len(recs)} ({time.time() - t0:.0f}s)")
    p = OUT / "scores" / f"{config}.{split}.csv.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(p, "wt", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SCORE_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    td = OUT / "traces"
    td.mkdir(parents=True, exist_ok=True)
    (td / f"{config}.{split}.json").write_text(json.dumps(traces, indent=1, default=str, ensure_ascii=False) + "\n")
    return rows


def grounding_of(config: str) -> str:
    return "enh" if "enh" in config.split("-") else "basic"


def read_scores(config: str, split: str) -> list[dict[str, Any]]:
    with gzip.open(OUT / "scores" / f"{config}.{split}.csv.gz", "rt", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fc_by_lang(rows: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for lang in ("sql", "python", "all"):
        ex = [r for r in rows if str(r["executable"]) in ("True", "true", "1", True) and lang in ("all", r["language"])]
        k = sum(str(r["ex"]) in ("True", "true", "1") for r in ex)
        out[lang] = {"k": k, "n": len(ex), "rate": round(k / len(ex), 4) if ex else None}
    return out


# ----------------------------------------------------------------------------------------- CLI
def _val_loss_sample() -> list[dict[str, Any]]:
    recs = [r for r in eval_records("validation")]
    return sorted(random.Random(SEED).sample(recs, min(256, len(recs))), key=lambda r: r["task_id"])


def _tune_records() -> list[dict[str, Any]]:
    """Validation records scored for tuning: the internal executable ones (synthetic v2; 282 in v2.0).
    FINCH validation is excluded so that the tuning set does not depend on whether the FINCH gold
    outputs exist (they did not when the reported sweep ran)."""
    from ..evaluation.v2_harness import Scorer
    with Scorer() as sc:
        return [r for r in eval_records("validation") if not is_finch(r) and sc.executable(r)]


def _hardware() -> dict[str, Any]:
    import platform
    import subprocess
    import torch
    chip = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True).stdout.strip()
    mem = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout.strip()
    return {"chip": chip, "memory_gb": round(int(mem) / 2 ** 30) if mem else None, "device": _device(),
            "torch": torch.__version__, "machine": platform.machine()}


def cmd_tune(a: argparse.Namespace) -> int:
    import transformers
    OUT.mkdir(parents=True, exist_ok=True)
    vl, tune = _val_loss_sample(), _tune_records()
    print(f"tuning: {len(tune)} validation records scored for FC; {len(vl)} for validation loss", flush=True)
    rows = []
    path = OUT / "tuning.csv"
    for lr in a.lrs:
        t0 = time.time()
        row: dict[str, Any] = {"trial": f"F-{a.grounding}-lr{lr:g}-s{a.steps}", "config": f"F-{a.grounding}",
                               "lr": lr, "steps": a.steps, "batch": BATCH, "seed": SEED}
        try:
            res, model, tok = train_pair(grounding=a.grounding, lr=lr, steps=a.steps, out_dir=ART / "tuning",
                                         val_recs=vl, save=False)
            row.update(G_val_loss=res["G_val_loss"], F_val_loss=res["F_val_loss"],
                       train_runtime_s=res["train_runtime_s"])
            preds = generate(model, tok, tune, a.grounding)
            cfg = f"tune-F-{a.grounding}-lr{lr:g}"
            write_predictions(cfg, "validation", tune, preds, {"trial": row["trial"]})
            fc = fc_by_lang(score_predictions(cfg, "validation", n_traces=0))
            row.update({f"val_fc_{k}": v["rate"] for k, v in fc.items()},
                       val_fc_k=fc["all"]["k"], val_fc_n=fc["all"]["n"], status="completed")
            del model
        except Exception as e:  # failed trials are part of the tuning evidence
            row.update(status=f"failed: {type(e).__name__}: {str(e)[:200]}")
        row["runtime_s"] = round(time.time() - t0, 1)
        rows.append(row)
        print(json.dumps(row), flush=True)
        fields = sorted({k for r in rows for k in r}, key=lambda k: list(rows[0]).index(k) if k in rows[0] else 99)
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader(); w.writerows(rows)
    done = [r for r in rows if r.get("status") == "completed"]
    best = max(done, key=lambda r: (r.get("val_fc_all") or 0, -(r.get("F_val_loss") or 9e9))) if done else None
    sel = {"selected_lr": best["lr"] if best else None,
           "tuning_records": {"n": len(tune), "task_ids_sha256": hashlib.sha256("\n".join(r["task_id"] for r in tune).encode()).hexdigest()},
           "tie_break_used": bool(done) and len({r.get("val_fc_all") for r in done}) == 1,
           "rule": "highest validation functional correctness (all languages); ties broken by lower F validation loss",
           "trials": rows, "transformers": transformers.__version__}
    (OUT / "tuning_selection.json").write_text(json.dumps(sel, indent=2) + "\n")
    print("selected", sel["selected_lr"])
    return 0


def cmd_train(a: argparse.Namespace) -> int:
    res, model, tok = train_pair(grounding=a.grounding, lr=a.lr, steps=a.steps, out_dir=ART, val_recs=_val_loss_sample())
    del model
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"train_{a.grounding}.json").write_text(json.dumps(res, indent=2) + "\n")
    return 0


def cmd_predict(a: argparse.Namespace) -> int:
    from transformers import AutoTokenizer, T5ForConditionalGeneration
    recs = eval_records(a.split)
    if a.split == "validation":
        recs = _tune_records()
    grounding = grounding_of(a.config)
    t0 = time.time()
    model = T5ForConditionalGeneration.from_pretrained(ART / a.config).to(_device())
    tok = AutoTokenizer.from_pretrained(ART / a.config)
    preds = generate(model, tok, recs, grounding, batch=a.batch)
    write_predictions(a.config, a.split, recs, preds, {"config": a.config, "split": a.split, "records": len(recs),
                      "decoding": {"num_beams": 1, "do_sample": False, "max_new_tokens": MAX_TGT,
                                   "candidates_kept": 1}, "runtime_s": round(time.time() - t0, 1)})
    print(f"{a.config} {a.split}: {len(recs)} predictions in {time.time() - t0:.0f}s", flush=True)
    return 0


def cmd_score(a: argparse.Namespace) -> int:
    rows = score_predictions(a.config, a.split)
    print(a.config, a.split, json.dumps(fc_by_lang(rows)), flush=True)
    return 0


def cmd_config(a: argparse.Namespace) -> int:
    """Write run_config.json (settings, versions, data and model provenance, hardware)."""
    man = load_manifest()
    sel = json.loads((OUT / "tuning_selection.json").read_text()) if (OUT / "tuning_selection.json").exists() else {}
    cfg = {"model_family": "CodeT5", "base_model": "Salesforce/codet5-small",
           "base_model_provenance": "reports/phase2/models/model_sources.json",
           "configurations": {
               "R0": "training-only TF-IDF retrieval baseline (models/retrieval_v2.py, pool=all, view=intent_schema)",
               "G-basic": "general-data model, basic schema context", "F-basic": "finance-adapted model, basic schema context",
               "G-enh": "general-data model, enhanced schema grounding", "F-enh": "finance-adapted model, enhanced schema grounding"},
           "training": {"steps": a.steps, "shared_general_steps_for_F": a.steps // 2, "batch_size": BATCH,
                        "learning_rate": a.lr, "optimizer": "AdamW(weight_decay=0.01)", "schedule": f"linear, warmup {WARMUP:.0%}",
                        "grad_clip": 1.0, "max_source_tokens": MAX_SRC, "max_target_tokens": MAX_TGT, "seed": SEED,
                        "precision": "fp32", "language_sampling": "SQL and Python with equal probability",
                        "general_pools": GENERAL_POOLS, "finance_pools": FINANCE_POOLS,
                        "memory_housekeeping": "the enhanced-grounding pair was trained with training batches padded to a "
                                               "multiple of 64 tokens, MPS cache release every 25 steps and the halfway "
                                               "snapshot held on the CPU, added after the first enhanced run slowed under "
                                               "memory pressure; padding is masked, so the loss and updates are unchanged; "
                                               "the basic pair ran without them"},
           "known_limitations": [
               "max_target_tokens=256 truncates long references: training labels are cut (and end with </s>) and "
               "generation stops at 256 new tokens; most internal test references exceed the cap "
               "(summary.json → target_cap); results are also reported on tasks whose reference fits",
               "the halfway snapshot of the reported runs restored the CPU RNG but not the MPS RNG, so F's dropout "
               "stream depends on G's second half (no bias between G and F; F is not reproducible on its own); "
               "fixed in the code for later runs",
               "tuning used the 282 internal executable validation records; all trials scored 0 FC, so the "
               "learning rate was chosen by the validation-loss tie-break"],
           "inference": {"decoding": "greedy", "num_beams": 1, "max_new_tokens": MAX_TGT, "candidates_kept": 1,
                         "candidate_selection": "none (first candidate); no test outputs used"},
           "grounding": {"basic": "selected tables with table and column names",
                         "enh": "basic + column logical types, keys, units, allowed values, short descriptions, "
                                "join relationships and business context (currency, fiscal year, as-of date, rule definitions)",
                         "table_selection": "identical for both: all tables if names fit 1,400 characters, else lexical overlap ranking"},
           "tuning": sel, "data": {"curated_version": man.get("curated_version"), "content_sha256": man.get("content_sha256")},
           "hardware": _hardware(), "environment": environment(seed=SEED, root=ROOT)}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "run_config.json").write_text(json.dumps(cfg, indent=2, default=str) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tune"); t.add_argument("--lrs", type=float, nargs="+", required=True)
    t.add_argument("--steps", type=int, default=300); t.add_argument("--grounding", default="basic")
    t.set_defaults(fn=cmd_tune)
    t = sub.add_parser("train"); t.add_argument("--grounding", required=True, choices=("basic", "enh"))
    t.add_argument("--lr", type=float, required=True); t.add_argument("--steps", type=int, required=True)
    t.set_defaults(fn=cmd_train)
    t = sub.add_parser("predict"); t.add_argument("--config", required=True, choices=CONFIGS)
    t.add_argument("--split", required=True, choices=("validation", "test")); t.add_argument("--batch", type=int, default=32)
    t.set_defaults(fn=cmd_predict)
    t = sub.add_parser("score"); t.add_argument("--config", required=True)
    t.add_argument("--split", required=True, choices=("validation", "test")); t.set_defaults(fn=cmd_score)
    t = sub.add_parser("config"); t.add_argument("--lr", type=float, required=True)
    t.add_argument("--steps", type=int, required=True); t.set_defaults(fn=cmd_config)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
