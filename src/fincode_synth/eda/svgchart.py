"""Dependency-free SVG charts for Phase 1 reports (DESIGN.md §2).

matplotlib is not part of the Phase 1 environment, so figures are written as small, diff-able
SVG files. Supported: horizontal bar, vertical bar, grouped/stacked bar, histogram and heatmap.
All functions return the SVG text and optionally write it to ``path``.
"""
from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Mapping, Sequence

__all__ = ["bar_chart", "grouped_bar_chart", "heatmap", "histogram", "PALETTE"]

PALETTE = ["#1f6fb2", "#f28e2b", "#59a14f", "#e15759", "#76b7b2", "#edc948", "#b07aa1", "#9c755f",
           "#ff9da7", "#bab0ac"]
_FONT = "font-family:Helvetica,Arial,sans-serif"


def _esc(s: object) -> str:
    return html.escape(str(s), quote=True)


def _fmt(v: float) -> str:
    if isinstance(v, int) or float(v).is_integer():
        return f"{int(v):,}"
    return f"{v:,.3g}" if abs(v) < 1 else f"{v:,.1f}"


def _write(svg: str, path: str | Path | None) -> str:
    if path is not None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(svg, encoding="utf-8")
    return svg


def _frame(width: int, height: int, title: str, body: list[str]) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" style="{_FONT}">',
        f'<rect width="{width}" height="{height}" fill="white"/>',
        f'<text x="{width / 2:.1f}" y="22" text-anchor="middle" font-size="15" font-weight="bold">{_esc(title)}</text>',
        *body, "</svg>", ""])


def bar_chart(data: Mapping[str, float], title: str, path: str | Path | None = None, *,
              horizontal: bool = True, xlabel: str = "", color: str = PALETTE[0], width: int = 760,
              sort: bool = False) -> str:
    items = sorted(data.items(), key=lambda kv: -kv[1]) if sort else list(data.items())
    n = max(len(items), 1)
    vmax = max([v for _, v in items] + [1e-12])
    body: list[str] = []
    if horizontal:
        label_w = min(260, 12 + 7 * max([len(str(k)) for k, _ in items] + [4]))
        bar_h, top = 20, 40
        height = top + n * (bar_h + 6) + 40
        plot_w = width - label_w - 90
        for i, (k, v) in enumerate(items):
            y = top + i * (bar_h + 6)
            w = 0 if vmax == 0 else plot_w * v / vmax
            body.append(f'<text x="{label_w - 6}" y="{y + bar_h * 0.7:.1f}" text-anchor="end" font-size="12">{_esc(k)}</text>')
            body.append(f'<rect x="{label_w}" y="{y}" width="{max(w, 0):.1f}" height="{bar_h}" fill="{color}"/>')
            body.append(f'<text x="{label_w + w + 4:.1f}" y="{y + bar_h * 0.7:.1f}" font-size="11">{_fmt(v)}</text>')
        if xlabel:
            body.append(f'<text x="{label_w + plot_w / 2:.1f}" y="{height - 12}" text-anchor="middle" font-size="12">{_esc(xlabel)}</text>')
        return _write(_frame(width, height, title, body), path)
    height, left, bottom, top = 420, 60, 110, 40
    plot_h = height - top - bottom
    slot = (width - left - 20) / n
    for i, (k, v) in enumerate(items):
        h = 0 if vmax == 0 else plot_h * v / vmax
        x = left + i * slot + slot * 0.1
        body.append(f'<rect x="{x:.1f}" y="{top + plot_h - h:.1f}" width="{slot * 0.8:.1f}" height="{h:.1f}" fill="{color}"/>')
        body.append(f'<text x="{x + slot * 0.4:.1f}" y="{top + plot_h - h - 4:.1f}" text-anchor="middle" font-size="10">{_fmt(v)}</text>')
        body.append(f'<text transform="translate({x + slot * 0.4:.1f},{top + plot_h + 12}) rotate(40)" font-size="11">{_esc(k)}</text>')
    body.append(f'<line x1="{left}" y1="{top + plot_h}" x2="{width - 20}" y2="{top + plot_h}" stroke="#333"/>')
    return _write(_frame(width, height, title, body), path)


def grouped_bar_chart(data: Mapping[str, Mapping[str, float]], title: str, path: str | Path | None = None, *,
                      stacked: bool = False, width: int = 820, ylabel: str = "") -> str:
    """``data`` maps category → {series: value}. Rendered as vertical grouped or stacked bars."""
    cats = list(data)
    series: list[str] = []
    for c in cats:
        for s in data[c]:
            if s not in series:
                series.append(s)
    if stacked:
        vmax = max([sum(data[c].values()) for c in cats] + [1e-12])
    else:
        vmax = max([v for c in cats for v in data[c].values()] + [1e-12])
    height, left, bottom, top = 460, 70, 120, 60
    plot_h = height - top - bottom
    slot = (width - left - 20) / max(len(cats), 1)
    body: list[str] = []
    for si, s in enumerate(series):  # legend
        body.append(f'<rect x="{left + si * 130}" y="34" width="12" height="12" fill="{PALETTE[si % len(PALETTE)]}"/>')
        body.append(f'<text x="{left + si * 130 + 16}" y="44" font-size="11">{_esc(s)}</text>')
    for ci, c in enumerate(cats):
        x0 = left + ci * slot + slot * 0.1
        base = 0.0
        for si, s in enumerate(series):
            v = float(data[c].get(s, 0))
            h = plot_h * v / vmax
            if stacked:
                y = top + plot_h - base - h
                body.append(f'<rect x="{x0:.1f}" y="{y:.1f}" width="{slot * 0.8:.1f}" height="{h:.1f}" fill="{PALETTE[si % len(PALETTE)]}"/>')
                base += h
            else:
                bw = slot * 0.8 / max(len(series), 1)
                x = x0 + si * bw
                body.append(f'<rect x="{x:.1f}" y="{top + plot_h - h:.1f}" width="{bw:.1f}" height="{h:.1f}" fill="{PALETTE[si % len(PALETTE)]}"/>')
                if v:
                    body.append(f'<text x="{x + bw / 2:.1f}" y="{top + plot_h - h - 3:.1f}" text-anchor="middle" font-size="9">{_fmt(v)}</text>')
        if stacked:
            body.append(f'<text x="{x0 + slot * 0.4:.1f}" y="{top + plot_h - base - 4:.1f}" text-anchor="middle" font-size="10">{_fmt(sum(data[c].values()))}</text>')
        body.append(f'<text transform="translate({x0 + slot * 0.4:.1f},{top + plot_h + 12}) rotate(40)" font-size="11">{_esc(c)}</text>')
    body.append(f'<line x1="{left}" y1="{top + plot_h}" x2="{width - 20}" y2="{top + plot_h}" stroke="#333"/>')
    if ylabel:
        body.append(f'<text transform="translate(16,{top + plot_h / 2:.1f}) rotate(-90)" text-anchor="middle" font-size="12">{_esc(ylabel)}</text>')
    return _write(_frame(width, height, title, body), path)


def histogram(values: Sequence[float], title: str, path: str | Path | None = None, *, bins: int = 30,
              xlabel: str = "", width: int = 760, log_y: bool = False) -> str:
    vals = [float(v) for v in values if v is not None and not math.isnan(float(v))]
    if not vals:
        return _write(_frame(width, 120, title + " (no data)", []), path)
    lo, hi = min(vals), max(vals)
    if hi == lo:
        hi = lo + 1
    step = (hi - lo) / bins
    counts = [0] * bins
    for v in vals:
        counts[min(int((v - lo) / step), bins - 1)] += 1
    height, left, bottom, top = 380, 60, 60, 40
    plot_h, plot_w = height - top - bottom, width - left - 20
    tr = (lambda c: math.log10(c + 1)) if log_y else (lambda c: c)
    cmax = max(tr(c) for c in counts) or 1
    body = []
    for i, c in enumerate(counts):
        h = plot_h * tr(c) / cmax
        x = left + i * plot_w / bins
        body.append(f'<rect x="{x:.1f}" y="{top + plot_h - h:.1f}" width="{plot_w / bins - 1:.1f}" height="{h:.1f}" fill="{PALETTE[0]}"><title>{lo + i * step:.3g}–{lo + (i + 1) * step:.3g}: {c}</title></rect>')
    body.append(f'<line x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" y2="{top + plot_h}" stroke="#333"/>')
    for frac in (0, 0.25, 0.5, 0.75, 1):
        x = left + frac * plot_w
        body.append(f'<text x="{x:.1f}" y="{top + plot_h + 16}" text-anchor="middle" font-size="11">{_fmt(lo + frac * (hi - lo))}</text>')
    body.append(f'<text x="{left - 6}" y="{top + 8}" text-anchor="end" font-size="11">{max(counts):,}</text>')
    stats = f"n={len(vals):,}  min={_fmt(lo)}  median={_fmt(sorted(vals)[len(vals) // 2])}  max={_fmt(max(vals))}"
    body.append(f'<text x="{left + plot_w}" y="{top + 8}" text-anchor="end" font-size="11">{_esc(stats)}</text>')
    if xlabel:
        body.append(f'<text x="{left + plot_w / 2:.1f}" y="{height - 14}" text-anchor="middle" font-size="12">{_esc(xlabel)}{" (log count)" if log_y else ""}</text>')
    return _write(_frame(width, height, title, body), path)


def heatmap(rows: Sequence[str], cols: Sequence[str], values: Sequence[Sequence[float]], title: str,
            path: str | Path | None = None, *, fmt: str = "{:,.0f}", width: int | None = None) -> str:
    cell_w, cell_h = 78, 24
    label_w = min(280, 12 + 7 * max([len(str(r)) for r in rows] + [4]))
    top = 110
    width = width or label_w + cell_w * len(cols) + 20
    height = top + cell_h * len(rows) + 20
    vmax = max([v for r in values for v in r if v is not None] + [1e-12])
    body = []
    for j, c in enumerate(cols):
        x = label_w + j * cell_w + cell_w / 2
        body.append(f'<text transform="translate({x:.1f},{top - 6}) rotate(-40)" font-size="11">{_esc(c)}</text>')
    for i, r in enumerate(rows):
        y = top + i * cell_h
        body.append(f'<text x="{label_w - 6}" y="{y + cell_h * 0.68:.1f}" text-anchor="end" font-size="11">{_esc(r)}</text>')
        for j, v in enumerate(values[i]):
            x = label_w + j * cell_w
            a = 0 if v is None or vmax == 0 else max(0.05, float(v) / vmax)
            body.append(f'<rect x="{x}" y="{y}" width="{cell_w - 2}" height="{cell_h - 2}" fill="{PALETTE[0]}" fill-opacity="{a:.2f}"/>')
            txt = "" if v is None else fmt.format(v)
            color = "white" if a > 0.55 else "black"
            body.append(f'<text x="{x + cell_w / 2 - 1:.1f}" y="{y + cell_h * 0.66:.1f}" text-anchor="middle" font-size="11" fill="{color}">{_esc(txt)}</text>')
    return _write(_frame(width, height, title, body), path)
