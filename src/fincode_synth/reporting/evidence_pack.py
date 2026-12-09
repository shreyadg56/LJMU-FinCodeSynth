"""Thesis evidence pack: a DOCX that maps every marker comment to repository evidence (not thesis text).

``python -m fincode_synth.reporting.evidence_pack --out reports/thesis/FinCodeSynth_Thesis_Evidence_Pack.docx``

The pack is evidence and revision scaffolding for the author. It contains no thesis prose: chapter notes are
bullet-point evidence summaries that the author must write up in her own words. Every number is read at build time
from a repository artefact whose path is printed next to it; every cited path is checked for existence and listed in
the path-verification appendix.

Optional inputs:

* ``--thesis-text`` (or ``$FINCODESYNTH_THESIS_TEXT``): plain text extracted from the submitted thesis PDF; enables
  the automated citation audit;
* ``--feedback-text``: plain text of the expanded feedback PDF; verifies that the marker-sheet quotations are
  verbatim;
* ``--results``: ``reports/phase2/codet5/results_tables.json`` (default); rendered generically when present,
  otherwise a placeholder is inserted.

The output is deterministic for given inputs: fixed document properties and fixed ZIP entry timestamps.
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import io
import json
import os
import re
import sys
import unicodedata
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor

from ..common.env import repo_root

__all__ = ["CitationAudit", "audit_citations", "build_pack", "main"]

DEFAULT_OUT = "reports/thesis/FinCodeSynth_Thesis_Evidence_Pack.docx"
FIXED_TIME = _dt.datetime(2026, 1, 1, 0, 0, 0)
INTEGRITY = ("Evidence notes – the author must write this section in her own words. These bullets summarise "
             "repository evidence; they are not thesis text and must not be pasted into the thesis.")
SOURCES_NOTE = ("Feedback sources: LF = LJMU Thesis Feedback (critical review, PDF page numbers); EF = FinCodeSynth "
                "Expanded Thesis Feedback (PDF page numbers; pp. 2–3 and 10–11 reproduce the Feedback.xlsx marker "
                "comments verbatim); SG = supervisor guideline 'Experiments and Results Post Phase 1B'. Thesis page "
                "numbers refer to the submitted PDF.")
ACCENT = RGBColor(0x1F, 0x4E, 0x79)


# ============================================================================== helpers
def _fmt_int(n: Any) -> str:
    return f"{n:,}" if isinstance(n, int) else str(n)


def _pct(x: float | None, dp: int = 1) -> str:
    return "–" if x is None else f"{100 * x:.{dp}f}%"


def _kn(d: Mapping[str, Any] | None, ci: bool = True) -> str:
    """``k/n (rate%) [lo–hi]`` from a summary.json rate block."""
    if not d or not d.get("n"):
        return "–"
    s = f"{d['k']:,}/{d['n']:,} ({_pct(d['rate'])})"
    if ci and d.get("ci95"):
        lo, hi = d["ci95"]
        s += f" [{_pct(lo)}–{_pct(hi)}]"
    return s


def _md_clean(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "; ", s)
    s = s.replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()


def md_table(path: Path, heading: str, index: int = 0) -> tuple[list[str], list[list[str]]]:
    """The ``index``-th Markdown table after the first line starting with ``heading``."""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(heading))
    tables: list[list[str]] = []
    cur: list[str] = []
    for ln in lines[start + 1:]:
        if ln.startswith("#") and not cur and len(tables) > index:
            break
        if ln.lstrip().startswith("|"):
            cur.append(ln.strip())
        elif cur:
            tables.append(cur)
            cur = []
            if len(tables) > index:
                break
    if cur:
        tables.append(cur)
    tab = tables[index]

    def cells(row: str) -> list[str]:
        return [_md_clean(c) for c in row.strip("|").split("|")]

    return cells(tab[0]), [cells(r) for r in tab[2:]]


# ============================================================================== citation audit
_YEAR = r"(?:19|20)\d{2}[a-z]?"
_STOP_PREFIX = re.compile(r"^(?:e\.g\.,?|i\.e\.,?|see|cf\.|for example,?)\s+", re.I)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


@dataclasses.dataclass
class Reference:
    key: str            # first-author surname or corporate author, normalised
    first_author: str
    year: str
    text: str


@dataclasses.dataclass
class Citation:
    authors: str
    year: str
    form: str           # parenthetical | narrative
    key: str


@dataclasses.dataclass
class CitationAudit:
    references: list[Reference]
    citations: list[Citation]
    counts: Counter
    unmatched: list[tuple[str, str, int, str]]        # key, year, occurrences, hint
    uncited: list[Reference]
    ambiguous: list[tuple[str, str, int, list[Reference]]]
    year_mismatch: list[tuple[str, str, int, list[str], str]]
    matched: list[tuple[str, str, int, Reference]]


def _split_thesis(text: str) -> tuple[str, str]:
    """(body text without the reference list, reference-list text)."""
    lines = text.splitlines()
    ref_start = ref_end = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s == "REFERENCES" and ref_start is None and i > 0 and "...." not in ln:
            ref_start = i
        elif ref_start is not None and re.match(r"^APPENDIX\s+A\b", s) and "...." not in ln:
            ref_end = i
            break
    if ref_start is None:
        return text, ""
    ref_end = ref_end if ref_end is not None else len(lines)
    body = lines[:ref_start] + lines[ref_end:]
    # drop table-of-contents lines (dotted leaders) and page furniture
    keep = [ln for ln in body if "....." not in ln and not re.match(r"^\s*(=+ PAGE \d+ =+|Page \d+)\s*$", ln)]
    refs = [ln for ln in lines[ref_start + 1:ref_end] if not re.match(r"^\s*(=+ PAGE \d+ =+|Page \d+)\s*$", ln)]
    return "\n".join(keep), "\n".join(refs)


_PERSON_START = re.compile(r"^[A-Z][A-Za-z'\-]+(?: [A-Z][A-Za-z'\-]+)?,\s+[A-Z]\.")
_CORPORATE_START = re.compile(r"^[A-Z][^.()\[\]:]{2,150}\(" + _YEAR + r"\)")


def parse_references(ref_text: str) -> list[Reference]:
    """Split a Harvard reference list into entries.

    A line starts a new entry when the current entry already has its ``(year)``, the previous line ends with '.' or
    ']', and the line looks like an author: ``Surname, I.``, a corporate author followed by ``(year)``, or a
    corporate author whose ``(year)`` opens the next line.
    """
    lines = [x.strip() for x in ref_text.splitlines() if x.strip()]
    entries: list[list[str]] = []
    for i, ln in enumerate(lines):
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        author_like = bool(_PERSON_START.match(ln) or _CORPORATE_START.match(ln)
                           or (re.match(r"^[A-Z][A-Za-z ,&\-]+$", ln) and re.match(r"^\(" + _YEAR + r"\)", nxt)))
        cur = " ".join(entries[-1]) if entries else ""
        starts_new = (not entries) or (
            author_like and re.search(r"\(" + _YEAR + r"\)", cur) is not None
            and re.search(r"[.\]]$", entries[-1][-1]) is not None)
        if starts_new:
            entries.append([ln])
        else:
            entries[-1].append(ln)
    refs = []
    for e in entries:
        text = re.sub(r"\s+", " ", " ".join(e))
        m = re.search(r"\((" + _YEAR + r")\)", text)
        if not m:
            continue
        head = text[:m.start()].strip()
        sm = re.match(r"^([A-Z][A-Za-z'\-]+(?: [A-Z][A-Za-z'\-]+)?),\s+[A-Z]\.", head)
        first = sm.group(1) if sm else head.rstrip(",. ")
        refs.append(Reference(_norm(first), first, m.group(1), text))
    return refs


def _citation_key(authors: str) -> str:
    a = _STOP_PREFIX.sub("", authors.strip())
    a = re.sub(r"\s+et al\.?$", "", a)
    if re.search(r"\b(?:of|for|on|and the)\b", a) or len(a.split()) > 3 and "," not in a:
        return _norm(a)                       # corporate author
    a = re.split(r",| and | & ", a)[0]
    return _norm(a)


def parse_citations(body: str) -> list[Citation]:
    flat = re.sub(r"\s+", " ", body)
    out: list[Citation] = []
    for m in re.finditer(r"\(([^()]{2,300})\)", flat):
        inner = m.group(1)
        if not re.search(r"\b" + _YEAR + r"\b", inner):
            continue
        for part in inner.split(";"):
            pm = re.match(r"^\s*(.+?),?\s+(" + _YEAR + r")(?:[,:]\s*(?:p|pp)\.?\s*[\d\-–]+)?\s*$", part.strip())
            if not pm:
                continue
            authors = _STOP_PREFIX.sub("", pm.group(1).strip().rstrip(","))
            if not re.match(r"^[A-Z][A-Za-z'\-]", authors) or re.search(r"\d", authors):
                continue
            out.append(Citation(authors, pm.group(2), "parenthetical", _citation_key(authors)))
    narrative = re.compile(r"\b([A-Z][A-Za-z'\-]+(?: et al\.| and [A-Z][A-Za-z'\-]+| & [A-Z][A-Za-z'\-]+)?)"
                           r"\s+\((" + _YEAR + r")\)")
    for m in narrative.finditer(flat):
        authors = m.group(1)
        if authors.split()[0] in {"In", "The", "This", "Since", "From", "Until", "May", "Page", "Table", "Figure"}:
            continue
        out.append(Citation(authors, m.group(2), "narrative", _citation_key(authors)))
    return out


def audit_citations(thesis_text: str) -> CitationAudit:
    body, ref_text = _split_thesis(thesis_text)
    refs = parse_references(ref_text)
    cits = parse_citations(body)
    counts = Counter((c.key, c.year) for c in cits)
    by_key: dict[str, list[Reference]] = defaultdict(list)
    for r in refs:
        by_key[r.key].append(r)
    unmatched, ambiguous, year_mismatch, matched = [], [], [], []
    cited_refs: set[int] = set()
    for (key, year), n in sorted(counts.items()):
        same = [r for r in by_key.get(key, []) if r.year == year]
        if len(same) == 1:
            matched.append((key, year, n, same[0]))
            cited_refs.add(id(same[0]))
        elif len(same) > 1:
            ambiguous.append((key, year, n, same))
            cited_refs.update(id(r) for r in same)
        else:
            hint = "; ".join(f"{r.first_author} ({r.year})" for r in refs if r.year == year)
            hint = f"same-year reference(s): {hint}" if hint else "no same-year reference"
            if by_key.get(key):
                year_mismatch.append((key, year, n, sorted({r.year for r in by_key[key]}), hint))
            else:
                unmatched.append((key, year, n, hint))
    uncited = [r for r in refs if id(r) not in cited_refs]
    return CitationAudit(refs, cits, counts, unmatched, uncited, ambiguous, year_mismatch, matched)


# ============================================================================== document builder
class Pack:
    def __init__(self, root: Path):
        self.root = root
        self.doc = Document()
        self.n_table = 0
        self.n_figure = 0
        self.paths: dict[str, bool] = {}
        self.toc: list[tuple[str, int]] = []
        self._setup()

    # ------------------------------------------------------------------ setup
    def _setup(self) -> None:
        d = self.doc
        sec = d.sections[0]
        sec.page_width, sec.page_height = Mm(210), Mm(297)
        sec.left_margin, sec.right_margin = Mm(25), Mm(20)
        sec.top_margin, sec.bottom_margin = Mm(22), Mm(20)
        normal = d.styles["Normal"]
        normal.font.name = "Calibri"
        normal.font.size = Pt(10)
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), "Calibri")
        normal.paragraph_format.space_after = Pt(4)
        for name, size in (("Heading 1", 16), ("Heading 2", 13), ("Heading 3", 11)):
            st = d.styles[name]
            st.font.name = "Calibri"
            st.font.size = Pt(size)
            st.font.color.rgb = ACCENT
            st.paragraph_format.keep_with_next = True
        for name in ("List Bullet", "List Bullet 2"):
            d.styles[name].font.size = Pt(9.5)
        cap = d.styles["Caption"]
        cap.font.size = Pt(9)
        cap.font.bold = True
        cap.font.italic = False
        cap.font.color.rgb = RGBColor(0x22, 0x22, 0x22)
        cp = d.core_properties
        cp.title = "FinCodeSynth – thesis evidence pack"
        cp.subject = "Marker-feedback response evidence and revision scaffolding (not thesis text)"
        cp.author = "fincode_synth.reporting.evidence_pack"
        cp.last_modified_by = "fincode_synth.reporting.evidence_pack"
        cp.keywords = "FinCodeSynth; evidence pack; LJMU"
        cp.comments = "Generated; regenerate with python -m fincode_synth.reporting.evidence_pack"
        cp.created = FIXED_TIME
        cp.modified = FIXED_TIME
        cp.last_printed = FIXED_TIME
        cp.revision = 1
        self._header_footer(sec)

    @staticmethod
    def _field(paragraph, instr: str, placeholder: str = "1") -> None:
        run = paragraph.add_run()
        for tag, attr in (("w:fldChar", "begin"), ("w:instrText", instr), ("w:fldChar", "separate")):
            el = OxmlElement(tag)
            if tag == "w:fldChar":
                el.set(qn("w:fldCharType"), attr)
            else:
                el.set(qn("xml:space"), "preserve")
                el.text = attr
            run._r.append(el)
        paragraph.add_run(placeholder)
        end = OxmlElement("w:fldChar")
        end.set(qn("w:fldCharType"), "end")
        paragraph.add_run()._r.append(end)

    def _header_footer(self, sec) -> None:
        hp = sec.header.paragraphs[0]
        hp.text = "FinCodeSynth – thesis evidence pack · evidence and scaffolding only, not thesis text"
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for r in hp.runs:
            r.font.size = Pt(8)
            r.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
        fp = sec.footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fp.add_run("Page ")
        self._field(fp, "PAGE")
        fp.add_run(" of ")
        self._field(fp, "NUMPAGES")
        for r in fp.runs:
            r.font.size = Pt(8)

    # ------------------------------------------------------------------ paths
    def path(self, p: str) -> str:
        """Record every repository path in a citation string (``path (detail); path §n``); return it unchanged."""
        if p.startswith("("):
            return p
        for part in p.split("; "):
            tok = re.split(r"\s+[(§]|\s+", part.strip(), maxsplit=1)[0].rstrip(",.")
            if tok and ("/" in tok or tok.endswith((".md", ".txt", ".json", ".py", ".pdf", ".gitignore"))):
                self.paths.setdefault(tok, (self.root / tok).exists())
        return p

    def paths_text(self, paths: Iterable[str]) -> str:
        ps = [self.path(p) for p in paths]
        return "; ".join(ps) if ps else "–"

    # ------------------------------------------------------------------ text blocks
    def heading(self, text: str, level: int = 1) -> None:
        self.doc.add_heading(text, level=level)
        self.toc.append((text, level))

    def para(self, text: str = "", *, bold: bool = False, italic: bool = False, size: float | None = None,
             align=None, style: str | None = None):
        p = self.doc.add_paragraph(style=style)
        if text:
            self._rich(p, text, bold=bold, italic=italic, size=size)
        if align is not None:
            p.alignment = align
        return p

    @staticmethod
    def _rich(p, text: str, *, bold: bool = False, italic: bool = False, size: float | None = None) -> None:
        """Add ``text`` to ``p``; ``code`` spans in backticks are set in a monospace font."""
        for i, chunk in enumerate(re.split(r"`([^`]+)`", text)):
            if not chunk:
                continue
            r = p.add_run(chunk)
            r.bold, r.italic = bold, italic
            if size:
                r.font.size = Pt(size)
            if i % 2:
                r.font.name = "Consolas"
                r._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
                r.font.size = Pt((size or 10) - 1)

    def bullets(self, items: Iterable[str], level: int = 0) -> None:
        style = "List Bullet" if level == 0 else "List Bullet 2"
        for it in items:
            p = self.doc.add_paragraph(style=style)
            self._rich(p, it)
            p.paragraph_format.space_after = Pt(2)

    def box(self, text: str, fill: str = "FFF4CE") -> None:
        t = self.doc.add_table(rows=1, cols=1)
        t.style = "Table Grid"
        c = t.rows[0].cells[0]
        c.paragraphs[0].text = ""
        self._rich(c.paragraphs[0], text, bold=True, size=9.5)
        self._shade(c, fill)
        self.doc.add_paragraph()

    def integrity_banner(self) -> None:
        self.box(INTEGRITY, "FCE4D6")

    def code(self, lines: Sequence[str]) -> None:
        t = self.doc.add_table(rows=1, cols=1)
        t.style = "Table Grid"
        c = t.rows[0].cells[0]
        c.paragraphs[0].text = ""
        for i, ln in enumerate(lines):
            p = c.paragraphs[0] if i == 0 else c.add_paragraph()
            r = p.add_run(ln)
            r.font.name = "Consolas"
            r._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
            r.font.size = Pt(7.5)
            p.paragraph_format.space_after = Pt(0)
        self._shade(c, "F2F2F2")
        self.doc.add_paragraph().paragraph_format.space_after = Pt(2)

    def page_break(self) -> None:
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # ------------------------------------------------------------------ sections and orientation
    def new_section(self, landscape: bool) -> None:
        sec = self.doc.add_section(WD_SECTION.NEW_PAGE)
        sec.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
        w, h = (Mm(297), Mm(210)) if landscape else (Mm(210), Mm(297))
        sec.page_width, sec.page_height = w, h

    def _text_width_mm(self) -> float:
        sec = self.doc.sections[-1]
        return (sec.page_width - sec.left_margin - sec.right_margin) / 36000

    # ------------------------------------------------------------------ tables and figures
    @staticmethod
    def _shade(cell, fill: str) -> None:
        tcPr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill)
        tcPr.append(shd)

    def caption(self, text: str, kind: str = "Table") -> str:
        if kind == "Table":
            self.n_table += 1
            label = f"Table {self.n_table}"
        else:
            self.n_figure += 1
            label = f"Figure {self.n_figure}"
        p = self.doc.add_paragraph(style="Caption")
        p.add_run(f"{label}. {text}")
        p.paragraph_format.keep_with_next = kind == "Table"
        p.paragraph_format.space_before = Pt(6)
        return label

    def table(self, caption: str, header: Sequence[str], rows: Sequence[Sequence[Any]], *,
              widths: Sequence[float] | None = None, source: str | Sequence[str] | None = None,
              size: float = 8, note: str | None = None, numeric_from: int | None = None) -> str:
        label = self.caption(caption)
        t = self.doc.add_table(rows=1, cols=len(header))
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        hdr = t.rows[0]
        trPr = hdr._tr.get_or_add_trPr()
        for tag in ("w:tblHeader", "w:cantSplit"):
            el = OxmlElement(tag)
            el.set(qn("w:val"), "true")
            trPr.append(el)
        for i, h in enumerate(header):
            c = hdr.cells[i]
            c.paragraphs[0].text = ""
            self._rich(c.paragraphs[0], str(h), bold=True, size=size)
            self._shade(c, "D9E2F3")
        for row in rows:
            r = t.add_row()
            el = OxmlElement("w:cantSplit")
            el.set(qn("w:val"), "true")
            r._tr.get_or_add_trPr().append(el)
            for i, v in enumerate(row):
                c = r.cells[i]
                c.paragraphs[0].text = ""
                text = _fmt_int(v) if isinstance(v, int) and not isinstance(v, bool) else (
                    f"{v:g}" if isinstance(v, float) else str(v))
                self._rich(c.paragraphs[0], text, size=size)
                if numeric_from is not None and i >= numeric_from:
                    c.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
        if widths:
            total = sum(widths)
            avail = self._text_width_mm()
            t.autofit = False
            for i, w in enumerate(widths):
                t.columns[i].width = Mm(avail * w / total)
                for cell in t.columns[i].cells:
                    cell.width = Mm(avail * w / total)
        tail = []
        if source:
            srcs = [source] if isinstance(source, str) else list(source)
            tail.append("Source: " + "; ".join(self.path(s) for s in srcs))
        if note:
            tail.append(note)
        p = self.doc.add_paragraph()
        if tail:
            self._rich(p, " ".join(tail), italic=True, size=8)
        p.paragraph_format.space_after = Pt(6)
        return label

    def figure(self, image: Path, caption: str, width_mm: float = 150, source: str | None = None) -> str:
        self.doc.add_picture(str(image), width=Mm(min(width_mm, self._text_width_mm())))
        self.doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        label = self.caption(caption, kind="Figure")
        if source:
            self.para(f"Source: {self.path(source)}", italic=True, size=8)
        return label

    # ------------------------------------------------------------------ save
    def save(self, out: Path) -> None:
        buf = io.BytesIO()
        self.doc.save(buf)
        out.parent.mkdir(parents=True, exist_ok=True)
        _deterministic_zip(buf.getvalue(), out)


def _deterministic_zip(data: bytes, out: Path) -> None:
    src = zipfile.ZipFile(io.BytesIO(data))
    dst = io.BytesIO()
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            zi = zipfile.ZipInfo(info.filename, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o600 << 16
            z.writestr(zi, src.read(info.filename))
    out.write_bytes(dst.getvalue())


def _read(root: Path, rel: str) -> Any:
    return json.loads((root / rel).read_text(encoding="utf-8"))


# ============================================================================== sections
def s_cover(pk: Pack, frozen: Mapping[str, Any]) -> None:
    d = pk.doc
    for _ in range(5):
        d.add_paragraph()
    pk.para("FinCodeSynth", bold=True, size=28, align=WD_ALIGN_PARAGRAPH.CENTER)
    pk.para("Thesis evidence pack and revision scaffolding", bold=True, size=16, align=WD_ALIGN_PARAGRAPH.CENTER)
    pk.para("Natural language → SQL and Python/Pandas code generation for financial data pipelines",
            italic=True, size=11, align=WD_ALIGN_PARAGRAPH.CENTER)
    d.add_paragraph()
    pk.para("Prepared for the author, Shreya Dasgupta (LJMU MSc), to support the revision of the thesis after "
            "first- and second-marker feedback.", size=10, align=WD_ALIGN_PARAGRAPH.CENTER)
    pk.para(f"Benchmark release: FinCodeSynth curated {frozen.get('curated_version')} – content SHA-256 "
            f"{frozen.get('content_sha256', '')[:16]}… ({pk.path('data/curated/v2.0/FROZEN_MANIFEST.json')})",
            size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    pk.para("Generated by `python -m fincode_synth.reporting.evidence_pack`; every number is read from the "
            "repository file named beside it.", size=9, align=WD_ALIGN_PARAGRAPH.CENTER)
    d.add_paragraph()
    pk.box("ACADEMIC INTEGRITY. This document is an evidence pack and revision scaffold. It contains no thesis "
           "prose and must not be submitted or pasted into the thesis. Chapter notes are bullet-point evidence "
           "summaries; the author must write every section in her own words, make her own analytical judgements "
           "and verify every number against the cited artefact before using it.", "FCE4D6")
    pk.page_break()
    p = pk.para("Contents", bold=True, size=14)
    p.runs[0].font.color.rgb = ACCENT
    toc = pk.doc.add_paragraph()
    pk._field(toc, 'TOC \\o "1-2" \\h \\z \\u',
              "Right-click → Update Field (or press F9) to build the table of contents.")
    pk.page_break()


def s_howto(pk: Pack, results_present: bool, audit_present: bool) -> None:
    pk.heading("1. How to use this pack", 1)
    pk.heading("1.1 Scope", 2)
    pk.bullets([
        "Section 2 – feedback response sheet: every first- and second-marker comment (verbatim) and every reviewer "
        "comment (paraphrased) → required change → chapter/section → repository artefact → status; plus the "
        "C1–C8 closure matrix.",
        "Section 3 – chapter-by-chapter revision plan against the recommended table of contents (LF pp. 26–27) "
        "and SG §4, with P0/P1/P2 priorities (EF pp. 22–25).",
        "Section 4 – evidence notes per chapter: numbers with file paths (dataset provenance and curation, Phase "
        "1A audit, v1 curation, pilot, evaluator and metrics, retrieval Tests 1–2, model provenance).",
        "Section 5 – experiment results (CodeT5 configurations): "
        + ("rendered from `reports/phase2/codet5/results_tables.json`." if results_present else
           "placeholder until `reports/phase2/codet5/results_tables.json` exists."),
        "Section 6 – automated citation audit of the submitted thesis"
        + ("." if audit_present else " (not run: no thesis text supplied)."),
        "Section 7 – formatting checklist with a check column; Section 8 – reproducibility and hand-off; "
        "Appendix – verification of every cited path.",
    ])
    pk.heading("1.2 Integrity rules for using this pack", 2)
    pk.bullets([
        "Use the pack to find evidence; write the thesis yourself. Do not copy sentences from this pack.",
        "Quote a number only after opening the cited file and confirming it; cite the artefact (repository path "
        "and commit) in the thesis or its appendices.",
        "Proposed revised aims, objectives, experiment designs and size targets in the feedback are suggestions to "
        "agree with the supervisor, not requirements (LF p.5, p.25).",
        "Status 'Done in repo' means the evidence exists; the corresponding thesis text is still the author's "
        "work.",
    ])
    pk.heading("1.3 Status legend", 2)
    pk.table("Status values used in this pack", ["Status", "Meaning"],
             [[s, STATUS_MEANING[s]] for s in STATUSES], widths=[1, 4])
    pk.heading("1.4 Artefact index", 2)
    idx = [
        ("Frozen benchmark manifest (counts, hashes, environment)", FROZEN),
        ("Dataset methodology (ten-step pipeline, before/after examples)", METH),
        ("Engineering design and data contract (keys, sandbox, comparison rules, gates)", DESIGN),
        ("Dataset card v2", CARD),
        ("Dataset manifest (Appendix D: sources, versions, licences, counts)", MANIFEST_MD),
        ("Sample records (Appendix B)", SAMPLES),
        ("Limitations", LIMITS),
        ("Reproducibility (environment, seeds, commands)", REPRO),
        ("Phase 1 thesis evidence map", EVMAP),
        ("Phase 1A audit of the v1 corpus", AUDIT),
        ("Phase 1E curation, partitioning and leakage acceptance", CURATION),
        ("Phase 1F EDA report", EDA),
        ("Independent Phase 1 verification", REVIEW),
        ("Phase 1B pilot report and design", PILOT),
        ("Phase 1B v1 development-set curation", V1CUR),
        ("SQL source ingestion report", SQLSRC),
        ("Python / real-world source ingestion report", PYSRC),
        ("Retrieval baseline Test 2 report and summary", RETR),
        ("Retrieval baseline Tests 1–2 thesis PDF", TESTS_PDF),
        ("CodeT5 checkpoint provenance", MODELS),
        ("Evaluator (scoring harness)", HARNESS),
        ("Result comparison rules", COMPARE),
        ("Statistics helpers (Wilson, McNemar, paired bootstrap)", STATS),
        ("Third-party notices (licences)", NOTICES),
    ]
    pk.table("Artefact index (paths relative to the repository root)", ["Artefact", "Path", "Present"],
             [[a, pk.path(p), "yes" if (pk.root / p).exists() else "MISSING"] for a, p in idx], widths=[3, 3.2, 0.8])


def s_response(pk: Pack, feedback_check: dict[str, bool] | None) -> None:
    pk.new_section(landscape=True)
    pk.heading("2. Feedback response sheet", 1)
    pk.para(SOURCES_NOTE, italic=True, size=8.5)
    pk.para("Thesis sections use the numbering of the recommended table of contents (LF pp. 26–27). The author "
            "should finalise this sheet (Appendix G) once the revised chapters exist.", size=9)
    pk.heading("2.1 Marker sheet comments (verbatim, Feedback.xlsx via EF pp. 2–3)", 2)
    rows = []
    for cid, crit, weight, fm, sm, change, section, arts, status in MARKER_SHEET:
        ok = ""
        if feedback_check is not None:
            ok = " ✓" if feedback_check.get(f"{cid}-FM") else " (quote not found)"
        rows.append([f"{cid}-FM", f"{crit} ({weight})", "First", f"“{fm}”{ok}", change, section,
                     pk.paths_text(arts), status])
        ok = ""
        if feedback_check is not None:
            ok = " ✓" if feedback_check.get(f"{cid}-SM") else " (quote not found)"
        rows.append([f"{cid}-SM", f"{crit} ({weight})", "Second", f"“{sm}”{ok}", change, section,
                     pk.paths_text(arts), status])
    hdr = ["ID", "Criterion", "Marker", "Comment (verbatim)", "Required change", "Thesis section",
           "Supporting artefact", "Status"]
    w = [0.6, 1.3, 0.6, 3.2, 2.6, 1.3, 2.4, 0.9]
    pk.table("Written-report criteria C1–C8: first- and second-marker comments", hdr, rows, widths=w, size=7.5,
             note=None if feedback_check is None else "✓ = quotation found verbatim in the supplied feedback text.")
    pk.heading("2.2 Video presentation comments (verbatim, EF pp. 10–11)", 2)
    rows = []
    for vid, crit, fm, sm, change, arts, status in VIDEO:
        for who, text in (("First", fm), ("Second", sm)):
            ok = ""
            if feedback_check is not None:
                ok = " ✓" if feedback_check.get(f"{vid}-{who[0]}M") else " (quote not found)"
            rows.append([f"{vid}-{who[0]}M", crit, who, f"“{text}”{ok}", change, "Presentation",
                         pk.paths_text(arts), status])
    pk.table("Video presentation: first- and second-marker comments", hdr, rows, widths=w, size=7.5)
    pk.heading("2.3 Reviewer comments by chapter (paraphrased)", 2)
    hdr2 = ["ID", "Source", "Comment (brief paraphrase)", "Required change", "Thesis section",
            "Supporting artefact", "Status"]
    w2 = [0.5, 1.0, 3.6, 2.8, 1.3, 2.5, 0.9]
    for title, items in REVIEW_GROUPS:
        pk.table(f"Reviewer comments – {title}", hdr2,
                 [[i, s, c, ch, sec, pk.paths_text(a), st] for i, s, c, ch, sec, a, st in items], widths=w2,
                 size=7.5)
    pk.heading("2.4 Second-marker closure matrix C1–C8 (LF p.30; EF p.21)", 2)
    pk.table("Closure matrix with the repository evidence available now",
             ["Criterion", "Concern", "Root cause", "Corrective action", "Evidence required to close",
              "Repository evidence now", "Status"],
             [[c, a, b, d, e, pk.paths_text(f), g] for c, a, b, d, e, f, g in CLOSURE],
             widths=[0.6, 1.4, 2.0, 2.2, 1.8, 2.8, 0.9], size=7.5)
    pk.heading("2.5 Status summary", 2)
    counts = Counter(st for *_x, st in MARKER_SHEET)
    counts += Counter(st for *_x, st in VIDEO)
    for _t, items in REVIEW_GROUPS:
        counts += Counter(it[-1] for it in items)
    n_items = 2 * len(MARKER_SHEET) + 2 * len(VIDEO) + sum(len(i) for _t, i in REVIEW_GROUPS)
    pk.table("Number of response-sheet rows by status (marker-sheet and video criteria counted once per "
             "criterion; each covers two comments)", ["Status", "Criteria / comments"],
             [[s, counts.get(s, 0)] for s in STATUSES] + [["Comment rows in the sheet", n_items]],
             widths=[2, 1], numeric_from=1)
    pk.heading("2.6 Existing research asset audit (LF p.29 checklist)", 2)
    pk.table("Research asset checklist: verified against the repository",
             ["Asset", "Evidence located", "Status"],
             [[a, pk.paths_text(p), s] for a, p, s in ASSET_CHECKLIST], widths=[2, 4, 1])
    pk.new_section(landscape=False)


def s_plan(pk: Pack) -> None:
    pk.heading("3. Chapter-by-chapter revision plan", 1)
    pk.para("Sections follow the recommended table of contents (LF pp. 26–27). Priority: P0 = critical research "
            "dependency, P1 = major academic revision, P2 = presentation/QA (EF p.22; mapped from the submitted "
            "section numbers to the recommended ones, so treat the mapping as indicative). 'What should be "
            "complete' quotes SG §4. Suggested word allocation if permitted (LF p.28): Ch1 1,800; Ch2 3,500; "
            "Ch3 2,800; Ch4 3,000; Ch5 2,800; Ch6 1,100 – verify the official limit.", size=9)
    for key, title, rows in REVISION_PLAN:
        pk.heading(f"3.{REVISION_PLAN.index((key, title, rows)) + 1} {title}", 2)
        if key in SG_CHAPTER:
            pk.para(f"What should be complete (SG §4): “{SG_CHAPTER[key]}”", italic=True, size=9)
        pk.table(f"Revision plan – {title}", ["Section", "Priority", "Evidence available", "Status", "Note"],
                 [[s, p, pk.paths_text(e), st, n] for s, p, e, st, n in rows], widths=[2.2, 0.7, 3.2, 1.1, 2.4],
                 size=7.5)


def s_evidence(pk: Pack, frozen: Mapping[str, Any]) -> None:
    root = pk.root
    pk.heading("4. Evidence notes per chapter", 1)
    pk.integrity_banner()

    # ------------------------------------------------------------------ 4.1 dataset
    pk.heading("4.1 Dataset provenance and curation (Ch3 §3.4–3.6; Appendix B/D)", 2)
    pk.integrity_banner()
    c = frozen["counts"]
    env = frozen.get("environment", {})
    pk.bullets([
        f"Release {frozen.get('dataset')} curated {frozen.get('curated_version')} (dataset_version "
        f"{frozen.get('dataset_version')}): {c['total']:,} records; content SHA-256 "
        f"`{frozen.get('content_sha256')}`; seed {frozen.get('seed')} ({FROZEN}).",
        f"Built with Python {env.get('python')}, SQLite {env.get('sqlite')}, pandas "
        f"{env.get('libraries', {}).get('pandas')}; code_dirty = {env.get('git', {}).get('code_dirty')} at freeze "
        f"({FROZEN} `environment`).",
        f"{len(frozen.get('gate_order', []))} quality gates applied in a fixed order ({FROZEN} `gate_order`; "
        f"definitions in {pk.path(DESIGN)} §7).",
        f"{len(frozen.get('files', {}))} committed files with SHA-256 and record counts; "
        f"{len(frozen.get('inputs_sha256', {}))} pinned internal inputs ({FROZEN} `files`, `inputs_sha256`).",
    ])
    sp = c["by_source_partition"]
    srcs = sorted({k.split("|")[0] for k in sp})
    parts = ["train", "validation", "test"]
    rows = []
    for s in srcs:
        vals = [sp.get(f"{s}|{p}", 0) for p in parts]
        rows.append([s] + vals + [sum(vals)])
    tot = [sum(r[i + 1] for r in rows) for i in range(3)]
    rows.append(["total"] + tot + [sum(tot)])
    pk.table("Curated v2.0 records by source and partition", ["Source", "Train", "Validation", "Test", "Total"],
             rows, source=f"{FROZEN} (counts.by_source_partition; totals computed)", numeric_from=1,
             widths=[2, 1, 1, 1, 1])
    pl = c["by_partition_language"]
    rows = [[p, pl.get(f"{p}|sql", 0), pl.get(f"{p}|python", 0), pl.get(f"{p}|sql", 0) + pl.get(f"{p}|python", 0)]
            for p in parts]
    pk.table("Curated v2.0 records by partition and language", ["Partition", "SQL", "Python/Pandas", "Total"], rows,
             source=f"{FROZEN} (counts.by_partition_language)", numeric_from=1, widths=[2, 1, 1, 1])
    cp = c["by_corpus_partition"]
    pk.table("Curated v2.0 records by corpus and partition", ["Corpus | partition", "Records"],
             [[k, v] for k, v in sorted(cp.items())], source=f"{FROZEN} (counts.by_corpus_partition)",
             numeric_from=1, widths=[3, 1])
    pool = c["by_pool_language"]
    pk.table("Evaluation and training pools by language", ["Pool | language", "Records"],
             [[k, v] for k, v in sorted(pool.items())], source=f"{FROZEN} (counts.by_pool_language)",
             numeric_from=1, widths=[3, 1])
    pk.table("Evaluation slices and views (a record can belong to a slice and a view)", ["Slice / view", "Records"],
             [[k, v] for k, v in sorted(c["by_slice"].items())],
             source=f"{FROZEN} (counts.by_slice); slice design in {pk.path(METH)} §9", numeric_from=1,
             widths=[3, 1])
    pk.table("Records by difficulty, task category and domain", ["Dimension", "Value", "Records"],
             [["difficulty", k, v] for k, v in sorted(c["by_difficulty"].items())]
             + [["category", k, v] for k, v in sorted(c["by_category"].items())]
             + [["domain", k, v] for k, v in sorted(c["by_domain"].items())],
             source=f"{FROZEN} (counts.by_difficulty, by_category, by_domain)", numeric_from=2, widths=[1.2, 2, 1])
    try:
        hdr, rows = md_table(root / MANIFEST_MD, "## D.1")
        want = ["Source", "Version / revision (pinned)", "Licence", "Role", "Curated (by pool)"]
        ix = [hdr.index(h) for h in want]
        pk.table("Upstream sources: pinned versions, licences, roles and curated counts", want,
                 [[r[i] for i in ix] for r in rows], source=f"{MANIFEST_MD} §D.1 (selected columns)",
                 widths=[1.5, 2, 1.8, 1.2, 2.2], size=7)
    except (StopIteration, ValueError, IndexError):
        pk.para(f"Source table could not be read from {pk.path(MANIFEST_MD)} §D.1.", italic=True)
    cur = _read(root, "reports/phase1e/curation_summary.json")
    lk, xr = cur.get("leakage", {}), cur.get("external_rebuild", {})
    pk.bullets([
        f"Leakage acceptance: {lk.get('rows'):,} checks, {lk.get('nonzero')} non-zero "
        f"({pk.path('reports/phase1e/curation_summary.json')} `leakage`; per-check table in "
        f"{pk.path(CURATION)} §6 and {pk.path('reports/phase1e/leakage_report.csv')}).",
        f"External (licence-restricted) records rebuilt and hash-checked: {xr.get('records'):,} records, "
        f"{xr.get('sha_mismatch')} SHA mismatches, {xr.get('missing')} missing "
        f"(reports/phase1e/curation_summary.json `external_rebuild`).",
        f"Freeze: {cur.get('freeze', {}).get('files')} files, {cur.get('freeze', {}).get('bytes_committable'):,} "
        f"committable bytes (reports/phase1e/curation_summary.json `freeze`).",
        f"Before/after preprocessing examples: {pk.path(METH)} §11; normalisation keeps identifiers and currency "
        f"codes case-sensitive: {pk.path(DESIGN)} §4.",
        f"Limitations to disclose (external SQL compiled with EXPLAIN only; blocked databases; coverage; realism): "
        f"{pk.path(LIMITS)} §1–§7.",
    ])

    # ------------------------------------------------------------------ 4.2 phase 1A
    pk.heading("4.2 Phase 1A audit of the shipped v1 corpus (Ch1 §1.2 motivation; Ch4 §4.4)", 2)
    pk.integrity_banner()
    a = _read(root, "reports/phase1a/dataset_audit_report.json")
    A = "reports/phase1a/dataset_audit_report.json"
    pk.path(A)
    sc = a["integrity"]["split_counts"]
    dup = a["duplicates"]["code_exact"]
    pk.bullets([
        f"v1 size: train {sc['train']['all']:,} / validation {sc['validation']['all']:,} / test "
        f"{sc['test']['all']:,} records (SQL test {sc['test']['sql']:,}, Python test {sc['test']['python']:,}) "
        f"({A} `integrity.split_counts`).",
        f"Exact duplicates (code_exact): {dup['all']['distinct']:,} distinct of {dup['all']['records']:,} records; "
        f"duplicate excess {dup['all']['duplicate_excess']:,} ({dup['all']['duplicate_excess_pct']}%); Python "
        f"{dup['python']['distinct']:,} distinct of {dup['python']['records']:,} "
        f"({dup['python']['duplicate_excess_pct']}% excess) ({A} `duplicates.code_exact`).",
        f"Corpus structure: 28 generator templates with literal substitution; fixture has 10 tables, 85 columns, all "
        f"TEXT, 0 NULLs ({pk.path(AUDIT)} §3.2–3.3).",
    ])
    leak = [x for x in a["split_leakage"] if x.get("split_pair") == "test∩train"
            and x.get("key") in ("prompt_schema", "code_exact", "code_shape", "generator_family")]
    pk.table("v1 test records whose key also occurs in training", ["Key", "Language", "Overlapping / test records",
                                                                    "Overlap"],
             [[x["key"], x["language"], f"{x['overlapping']:,}/{x['n_a']:,}", f"{x['overlap_pct']}%"]
              for x in sorted(leak, key=lambda x: (x["key"], x["language"]))],
             source=f"{A} (split_leakage, split_pair test∩train)", widths=[1.5, 1, 1.5, 1])
    ev = a["evaluation_evidence"]["recomputed_exact_match_by_leakage"]
    pk.table("v1 retrieval baseline exact match by leakage stratum", ["Language | stratum", "n", "Exact match"],
             [[k, v["n"], f"{v['exact_match_pct']}%"] for k, v in sorted(ev.items())],
             source=f"{A} (evaluation_evidence.recomputed_exact_match_by_leakage)", numeric_from=1,
             widths=[2.5, 1, 1])
    pk.bullets([f"Reading for the thesis: the v1 headline exact match measures recall of memorised references, "
                f"not generation ({pk.path(AUDIT)} §3.4). The full finding list (FIN-01…FIN-13) is in "
                f"{pk.path('reports/phase1a/financial_findings.csv')}."])

    # ------------------------------------------------------------------ 4.3 v1 curation
    pk.heading("4.3 v1 corpus curated as a development asset (Ch3 §3.5; Ch5 §5.9 error categories)", 2)
    pk.integrity_banner()
    V = "reports/phase1b/v1_curation/curation_summary.json"
    v = _read(root, V)
    pk.path(V)
    bl = v["by_language"]
    stages = [("v1 records", "before"), ("after de-duplication", "after_dedup"), ("quarantined", "quarantined"),
              ("accepted", "accepted"), ("of which repaired", "repaired")]
    pk.table("v1 development-set curation funnel", ["Stage", "SQL", "Python", "All"],
             [[lab, bl[k]["sql"], bl[k]["python"], bl[k]["sql"] + bl[k]["python"]] for lab, k in stages],
             source=V + " (by_language)", numeric_from=1, widths=[2, 1, 1, 1])
    rg, rr = v.get("reason_codes_groups", {}), v.get("reason_codes_records", {})
    rows = []
    for code in sorted(set(rg) | set(rr)):
        g = rg.get(code)
        r_ = rr.get(code)
        rows.append([code, g if isinstance(g, int) else (sum(g.values()) if isinstance(g, dict) else "–"),
                     r_ if isinstance(r_, int) else (sum(r_.values()) if isinstance(r_, dict) else "–")])
    pk.table("Curation decisions by reason code", ["Reason code", "Duplicate groups", "v1 records"], rows,
             source=V + " (reason_codes_groups, reason_codes_records)", numeric_from=1, widths=[3, 1, 1])
    bt = v.get("business_tasks", {})
    pk.bullets([
        f"Decisions per duplicate group: " + ", ".join(f"{k} {n:,}" for k, n in sorted(v['decisions'].items()))
        + f" ({V} `decisions`).",
        f"Business tasks: {bt.get('total', 0):,}; genuine paraphrases {bt.get('genuine_paraphrases')}; "
        f"`rewritten_intent` identical to `intent` in {bt.get('rewritten_intent_identical', 0):,} records "
        f"({V} `business_tasks`).",
        f"Quarantine reasons are observed financial-semantics defects (mixed currency, gross margin, transaction "
        f"duplication, non-additive sums) – candidate categories for the observed error log "
        f"({pk.path(V1CUR)} §3; {pk.path(V1CUR_DOC)}).",
    ])

    # ------------------------------------------------------------------ 4.4 pilot
    pk.heading("4.4 Phase 1B two-workflow pilot (Ch3 §3.3; Ch4 §4.4, §4.10–4.11)", 2)
    pk.integrity_banner()
    P = "reports/phase1b/pilot/pilot_results.json"
    p = _read(root, P)
    pk.path(P)
    for key, title in (("exit_check", "Pilot exit check"), ("follow_up_check", "Pilot follow-up cases")):
        ec = p.get(key, {})
        pk.table(f"{title} (contracts: {', '.join(ec.get('contracts', []))})",
                 ["Criterion", "Required", "Observed", "OK"],
                 [[x["criterion"], x["required"], x["observed"], "yes" if x["ok"] else "NO"]
                  for x in ec.get("criteria", [])], source=f"{P} ({key})", numeric_from=1, widths=[4, 1, 1, 0.6])
    ver = p.get("verdict", {})
    pk.bullets([f"Verdict: " + ", ".join(f"{k} = {v_}" for k, v_ in sorted(ver.items())) + f" ({P} `verdict`)."])
    for fx in ("posted_totals_edge", "regional_margin_edge"):
        hd = p.get("hand_derived", {}).get(fx)
        if hd:
            pk.para(f"Hand-derived expected output, fixture `{fx}` ({P} `hand_derived.{fx}.working`):", size=9)
            pk.bullets(hd.get("working", []), level=1)
    pk.bullets([f"Contracts, negative controls and design decisions: {pk.path(PILOT)}; {pk.path(PILOT_DOC)}; "
                f"traces of one passing and one failing case per language: {pk.path(TRACES)}."])

    # ------------------------------------------------------------------ 4.5 evaluator
    pk.heading("4.5 Evaluator and metric definitions (Ch3 §3.10–3.11; Ch4 §4.10)", 2)
    pk.integrity_banner()
    try:
        from ..evaluation.v2_harness import OUTCOME_ORDER
        from ..execution.compare import MISMATCH_CODES, CompareRules
    except Exception:  # pragma: no cover - evaluator import failure is reported in the pack
        OUTCOME_ORDER, MISMATCH_CODES, CompareRules = (), {}, None
    pk.table("Feedback metric formulas mapped to evaluator fields",
             ["Metric (LF p.10)", "Formula", "Evaluator field and rule", "Implemented in", "Status"], [
                 ["Syntax validity SV", "100 × N syntactically valid / N predictions",
                  "`syntax_ok`: Python parses with ast; SQL compiles in SQLite (EXPLAIN on an empty database; unknown "
                  "tables are not syntax errors)", HARNESS, DONE],
                 ["Functional correctness FC / execution accuracy EX", "100 × N tasks passing all tests / N tasks",
                  "`ex`: top-1 prediction matches the independent-oracle output on every test fixture; failures "
                  "stay in the denominator", HARNESS, DONE],
                 ["Exact match EM", "100 × N normalised-code matches / N", "`em`: equal `code_norm`", HARNESS, DONE],
                 ["Execution success", "100 × N runs without error / N", "`exec_ok` on every fixture", HARNESS, DONE],
                 ["Partial credit", "fixtures matched / fixtures", "`fixtures_matched` / `n_fixtures`, reported "
                  "separately, never mixed into `ex`", HARNESS, DONE],
                 ["Generalisation degradation GD", "FC(seen schemas) − FC(unseen schemas)",
                  "difference of `ex` between in_distribution and unseen_schema slices", "(computed from results)",
                  PENDING],
                 ["Uncertainty and paired tests", "Wilson 95% CI; McNemar exact; cluster paired bootstrap",
                  "`wilson`, `mcnemar_exact`, `paired_bootstrap` (clustered by task family)", STATS, DONE],
             ], widths=[1.4, 1.6, 3, 1.6, 0.9], size=7.5)
    pk.table("End-to-end outcome categories (precedence order; every record stays in the denominator)",
             ["Order", "Outcome"], [[i + 1, o] for i, o in enumerate(OUTCOME_ORDER)],
             source=f"{HARNESS} (OUTCOME_ORDER)", widths=[0.6, 3])
    pk.table("Mismatch codes", ["Code", "Meaning"], [[k, v_] for k, v_ in MISMATCH_CODES.items()],
             source=f"{COMPARE} (MISMATCH_CODES)", widths=[1.2, 4])
    if CompareRules is not None:
        pk.table("Default comparison rules (overridable per record via compare_rules)", ["Rule", "Default"],
                 [[f.name, repr(f.default)] for f in dataclasses.fields(CompareRules)],
                 source=f"{COMPARE} (CompareRules)", widths=[2, 2])
    pk.table("Procedural questions raised in the feedback (LF p.10) and the evaluator's answer",
             ["Question", "Current answer in the repository", "Where"], [
                 ["Top-1 or best-of-k?", "Top-1 is the primary outcome (SG §2); the retrieval baseline returns one "
                  "candidate", f"{RETR} §1"],
                 ["SQL result ordering", "Row order ignored (multiset) unless the record sets order_matters", COMPARE],
                 ["Duplicate rows", "Duplicates are significant (multiset comparison)", COMPARE],
                 ["NULL values", "NULL equals NULL; a different NULL pattern is `null_mismatch`", COMPARE],
                 ["Numeric tolerance", "|a−b| ≤ abs_tol + rel_tol·|b|; optional round_dp per record", COMPARE],
                 ["Currency and decimal precision", "Set per task contract (e.g. totals rounded to 2 dp); never "
                  "summed across currencies in the pilot contracts", PILOT],
                 ["Timeouts and execution failures", "Recorded as `timeout` / `runtime_error`; kept in the "
                  "denominator", HARNESS],
                 ["Rejected outputs / abstentions", "`policy_rejection` (e.g. a SQL DELETE) counts as a failure",
                  HARNESS],
                 ["Confidence intervals", "Wilson 95% intervals in the retrieval summary; paired tests available",
                  f"{RETR_JSON}; {STATS}"],
             ], widths=[1.5, 3.5, 2], size=7.5)

    # ------------------------------------------------------------------ 4.6 retrieval baseline
    pk.heading("4.6 Retrieval baseline – Tests 1 and 2 (Ch4 §4.5; Ch5 §5.2)", 2)
    pk.integrity_banner()
    T1 = "reports/phase2/v1_retrieval_baseline/evaluation_report.json"
    B1 = "reports/phase2/v1_retrieval_baseline/breakdown.json"
    t1, b1 = _read(root, T1), _read(root, B1)["groups"]
    pk.path(T1), pk.path(B1)
    o = t1["overall"]
    rows = [["all", t1["n_gold"], _pct(o["exact_match"]), f"{o['bleu']:.3f}", _pct(o["syntax_ok"]),
             _pct(o.get("sql_execution_match"))]]
    for lang in ("sql", "python"):
        L = t1["by_language"][lang]
        rows.append([lang, L["count"], _pct(L["exact_match"]), f"{L['bleu']:.3f}", _pct(L["syntax_ok"]),
                     _pct(L.get("sql_execution_match"))])
    pk.table("Test 1 – v1 TF-IDF retrieval baseline on the original v1 split",
             ["Language", "Test records", "Exact match", "BLEU", "Syntax OK", "SQL execution match"], rows,
             source=T1, numeric_from=1, widths=[1, 1, 1, 1, 1, 1.3])
    rows = []
    for k in sorted(b1):
        g = b1[k]
        rows.append([k, g["n"], f"{g['em']:,}/{g['n']:,} ({_pct(g['em'] / g['n'] if g['n'] else None)})",
                     f"{g['sql_exec']:,}/{g['sql_exec_n']:,}" if g["sql_exec_n"] else "–"])
    pk.table("Test 1 by whether the test reference also occurs in training", ["Language | stratum", "n",
                                                                             "Exact match", "SQL execution match"],
             rows, source=B1, numeric_from=1, widths=[2.2, 0.8, 1.6, 1.4])
    s2 = _read(root, RETR_JSON)
    pk.path(RETR_JSON)
    cfgs = s2["configs"]

    def exg(cname: str) -> Mapping[str, Any]:
        return cfgs[cname]["groups"]["all_executable"]["all"]

    best = max(sorted(cfgs), key=lambda cn: (exg(cn)["ex"]["rate"] or 0, exg(cn)["exec_ok"]["rate"] or 0))
    g = cfgs[best]["groups"]
    order = ["in_distribution", "unseen_template", "unseen_schema", "paired_real_world", "external", "paraphrase",
             "financial_edge_case", "all_executable"]
    rows = []
    for s in order:
        if s not in g:
            continue
        a_ = g[s]["all"]
        rows.append([s, f"{a_.get('executable', 0):,} of {a_.get('records', 0):,}", _kn(a_["ex"]),
                     _pct(g[s]["sql"]["ex"]["rate"]) if g[s].get("sql") else "–",
                     _pct(g[s]["python"]["ex"]["rate"]) if g[s].get("python") else "–",
                     _pct(a_["exec_ok"]["rate"]), _pct(a_["any_fixture"]["rate"]), _pct(a_["em"]["rate"])])
    pk.table(f"Test 2 – retrieval on curated v2.0 by slice (configuration `{best}`, the tie-break winner)",
             ["Slice / view", "Executable records", "EX k/n (rate) [95% CI]", "EX SQL", "EX Pandas",
              "Runs without error", "≥1 fixture matched", "EM"], rows,
             source=f"{RETR_JSON} (configs.{best}.groups)", widths=[1.5, 1.2, 2.2, 0.7, 0.8, 0.9, 0.9, 0.6],
             size=7)
    rows = [[cn, _kn(exg(cn)["ex"]), _pct(exg(cn)["exec_ok"]["rate"]),
             _kn(cfgs[cn]["groups"]["all_test"]["all"]["em"], ci=False),
             _pct(cfgs[cn]["neighbour_same_db"]["rate"]) if isinstance(cfgs[cn].get("neighbour_same_db"), dict)
             else "–",
             f"{cfgs[cn]['similarity_median']:.3f}" if isinstance(cfgs[cn].get("similarity_median"), (int, float))
             else "–"] for cn in sorted(cfgs)]
    pk.table("Test 2 – every retrieval configuration (all executable records)",
             ["Configuration", "EX k/n [95% CI]", "Runs without error", "EM (all test)", "Neighbour same DB",
              "Median similarity"], rows, source=f"{RETR_JSON} (configs)", widths=[1.6, 2.2, 1, 1.4, 1, 1], size=7.5)
    et = cfgs[best]["error_types"]
    pk.table(f"Test 2 – execution failure causes, configuration `{best}` (per fixture run)",
             ["Error type", "Fixture runs"], [[k, v_] for k, v_ in sorted(et.items(), key=lambda x: -x[1])],
             source=f"{RETR_JSON} (configs.{best}.error_types)", numeric_from=1, widths=[2, 1])
    meta = s2.get("meta", {})
    pk.bullets([
        f"Training corpora sizes (SQL/Pandas, general/finance/all): {json.dumps(meta.get('corpus_sizes'))} "
        f"({RETR_JSON} `meta.corpus_sizes`).",
        f"Thesis-ready rendering of both tests: {pk.path(TESTS_PDF)} (generator "
        f"{pk.path('src/fincode_synth/evaluation/thesis_results_pdf.py')}); narrative and caveats in {pk.path(RETR)}.",
        "Interpretation points for the author to develop: v1 exact match reflects train/test duplication (4.2); on "
        "the leakage-checked v2.0 slices copying the nearest training program solves none of the executable "
        "records, which sets the floor any trained model must beat.",
    ])

    # ------------------------------------------------------------------ 4.7 models
    pk.heading("4.7 Model checkpoints and provenance (Ch3 §3.7; Ch4 §4.2)", 2)
    pk.integrity_banner()
    m = _read(root, MODELS)
    pk.path(MODELS)
    rows = []
    for mm in m.get("models", []):
        w_ = mm.get("files", {}).get("pytorch_model.bin", {})
        rows.append([mm["name"], mm["hf_repo"], mm["upstream_commit"][:12], mm["license"],
                     f"{w_.get('bytes', 0):,}" if w_ else "–", f"artifacts/models/{mm['name']}"])
    pk.table("CodeT5 checkpoints recorded for the experiments", ["Name", "Hugging Face repo", "Upstream commit",
                                                                 "Licence", "Weights (bytes)", "Local directory"],
             rows, source=MODELS, widths=[1, 1.6, 1.2, 0.9, 1.1, 1.6], size=7.5,
             note="artifacts/ is git-ignored; files are verified by SHA-256 against the upstream commit.")
    pk.bullets([f"Retrieval route and verification: {m.get('retrieval_route')}; {m.get('verification')} "
                f"({MODELS})."])


def s_results(pk: Pack, results_path: Path) -> bool:
    pk.heading("5. Experiment results (CodeT5 configurations)", 1)
    rel = os.path.relpath(results_path, pk.root) if results_path.is_absolute() else str(results_path)
    full = results_path if results_path.is_absolute() else pk.root / results_path
    if not full.exists():
        pk.box("Experiment results pending – rerun this command after reports/phase2/codet5/results_tables.json is "
               "generated.", "FFF4CE")
        pk.para("The section renders every table, figure and recorded finding of that file generically. Expected "
                "configurations (SG §1): training-only retrieval baseline; general-data model with basic schema "
                "context; finance-adapted model with basic schema context; general-data model with enhanced schema "
                "grounding; finance-adapted model with enhanced schema grounding.", size=9)
        return False
    data = json.loads(full.read_text(encoding="utf-8"))
    pk.integrity_banner()
    pk.para(f"Rendered from `{rel}` (generated from: {data.get('generated_from', '–')}).", italic=True, size=9)
    for t in data.get("tables", []):
        pk.table(f"{t.get('title', t.get('id', ''))} [{t.get('id', '')}]", t["columns"], t.get("rows", []),
                 source=f"{rel} (tables.{t.get('id', '')})", note=t.get("note") or None, size=7.5)
    for f in data.get("figures", []):
        cand = [pk.root / f["path"], full.parent / f["path"]]
        img = next((c_ for c_ in cand if c_.exists()), None)
        if img is None:
            pk.para(f"Figure '{f.get('title', f.get('id'))}' missing: {f['path']}", italic=True)
            continue
        pk.figure(img, f"{f.get('title', f.get('id', ''))} [{f.get('id', '')}]")
        src = os.path.relpath(img, pk.root)
        pk.para(" ".join(x for x in (f"Source: {src}.", f.get("note", "")) if x), italic=True, size=8)
    if data.get("findings"):
        pk.heading("5.1 Findings recorded by the experiment pipeline", 2)
        pk.para("Machine-recorded observations to verify and interpret – not conclusions and not thesis text.",
                italic=True, size=9)
        pk.bullets(data["findings"])
    return True


def s_citations(pk: Pack, audit: CitationAudit | None, thesis_label: str | None) -> None:
    pk.heading("6. Citation audit of the submitted thesis (automated)", 1)
    pk.box("Automated check – every row needs manual confirmation against the thesis PDF and the original "
           "publications. Text extraction can split names, drop characters or miss citations inside figures and "
           "tables; matching uses first author (or corporate author) and year only.", "FFF4CE")
    if audit is None:
        pk.para("Not run: supply `--thesis-text <plain text of the submitted thesis>` (or set "
                "FINCODESYNTH_THESIS_TEXT) and regenerate.", italic=True)
        return
    pk.para(f"Input: {thesis_label}. Method: reference entries are split from the REFERENCES section (an entry "
            "starts on an author-like line – 'Surname, I.' or a corporate author with '(year)' – after a line ending in '.' or ']' once the current entry has its '(year)'); "
            "in-text citations are parenthetical '(Author, Year; …)' groups and narrative 'Author et al. (Year)' "
            "forms in the body and appendices (table-of-contents lines excluded).", size=9)
    n_occ = sum(audit.counts.values())
    pk.table("Citation audit – headline counts", ["Measure", "Count"], [
        ["Reference-list entries parsed", len(audit.references)],
        ["In-text citation occurrences", n_occ],
        ["Distinct in-text citations (first author, year)", len(audit.counts)],
        ["Matched to exactly one reference", len(audit.matched)],
        ["Citations without a reference entry", len(audit.unmatched)],
        ["Citations with a year mismatch (author in list, different year)", len(audit.year_mismatch)],
        ["Ambiguous citations (match more than one reference)", len(audit.ambiguous)],
        ["References never cited in the text", len(audit.uncited)],
    ], numeric_from=1, widths=[4, 1])
    pk.table("Citations without a reference entry", ["Cited author (normalised)", "Year", "Occurrences", "Hint"],
             [[k, y, n, h] for k, y, n, h in audit.unmatched] or [["(none)", "", "", ""]], widths=[2, 0.6, 0.8, 3])
    pk.table("Year mismatches", ["Cited author (normalised)", "Cited year", "Occurrences", "Years in reference list",
                                 "Hint"],
             [[k, y, n, ", ".join(ys), h] for k, y, n, ys, h in audit.year_mismatch] or [["(none)", "", "", "", ""]],
             widths=[2, 0.7, 0.8, 1.2, 2.5])
    pk.table("Ambiguous citations (need author initials or a/b suffixes per LJMU Harvard)",
             ["Cited author", "Year", "Occurrences", "Candidate references"],
             [[k, y, n, " | ".join(r.text[:110] + ("…" if len(r.text) > 110 else "") for r in rs)]
              for k, y, n, rs in audit.ambiguous] or [["(none)", "", "", ""]], widths=[1.2, 0.6, 0.8, 4.5], size=7.5)
    pk.table("References never cited in the text", ["First author", "Year", "Reference (truncated)"],
             [[r.first_author, r.year, r.text[:140] + ("…" if len(r.text) > 140 else "")] for r in audit.uncited]
             or [["(none)", "", ""]], widths=[1.4, 0.6, 5], size=7.5)
    pk.table("Matched citations (for completeness)", ["Cited author", "Year", "Occurrences", "Reference first author"],
             [[k, y, n, r.first_author] for k, y, n, r in audit.matched], widths=[2, 0.7, 0.8, 2], size=7.5)
    pk.bullets([
        "Reviewer-flagged items to confirm manually: Chen et al. (2021) – HumanEval vs FinQA (CI1); NIST (2024) "
        "vs the Autio et al. (2024) entry (CI2); generic venue links such as the NeurIPS homepage (CI6).",
        "Corporate authors are matched by full name; abbreviations (e.g. NIST) used in the text are reported as "
        "unmatched with a same-year hint.",
    ])


def s_formatting(pk: Pack) -> None:
    pk.heading("7. Formatting checklist", 1)
    pk.para("Derived from LF §4 (pp. 17–20), EF pp. 8–9 and 18–19. Tick each item in the exported thesis PDF.",
            size=9)
    pk.table("Formatting and presentation checklist", ["#", "Item", "Feedback source", "Thesis page(s)", "Done"],
             [[i + 1, it, src, pg, "☐"] for i, (it, src, pg) in enumerate(FORMATTING)],
             widths=[0.4, 5, 1.3, 1.1, 0.5], size=7.5)


def s_repro(pk: Pack, frozen: Mapping[str, Any]) -> None:
    root = pk.root
    pk.heading("8. Reproducibility and hand-off", 1)
    pk.integrity_banner()
    env = frozen.get("environment", {})
    req2 = [ln.strip() for ln in (root / "requirements-phase2.txt").read_text().splitlines()
            if ln.strip() and not ln.startswith("#")]
    pk.path("requirements-phase1.txt"), pk.path("requirements-phase2.txt")
    pk.table("Environment recorded with the frozen release", ["Item", "Value"], [
        ["Python", f"{env.get('implementation')} {env.get('python')}"],
        ["SQLite", env.get("sqlite")],
        ["Libraries", ", ".join(f"{k} {v_}" for k, v_ in sorted(env.get("libraries", {}).items()))],
        ["Platform", env.get("platform")],
        ["Curation seed", env.get("seed")],
        ["Phase 2 extra pins", ", ".join(x for x in req2 if not x.startswith("-r"))],
    ], source=f"{FROZEN} (environment); requirements-phase2.txt", widths=[1, 4])
    pk.heading("8.1 Commands (run from the repository root)", 2)
    pk.box("Verification commands are safe to run. Generators, curation and freeze rewrite tracked data – run them "
           "only to rebuild deliberately (docs/phase1/REPRODUCIBILITY.md).", "FFF4CE")
    pk.para("Environment and tests:", bold=True, size=9)
    pk.code(["python3.13 -m venv .venv-py313",
             ".venv-py313/bin/pip install -r requirements-phase2.txt   # includes requirements-phase1.txt",
             "export PYTHONPATH=src",
             ".venv-py313/bin/python -m pytest -q tests/"])
    pk.para("Verify the frozen benchmark (hashes of every file, slice, record and input):", bold=True, size=9)
    pk.code([".venv-py313/bin/python -m fincode_synth.curation.freeze --rebuild-external",
             ".venv-py313/bin/python -m fincode_synth.curation.freeze --verify --external --require-inputs"])
    pk.para("Rebuild the benchmark (Phase 1A–1F, in order):", bold=True, size=9)
    pk.code([".venv-py313/bin/python -m fincode_synth.audit.v1_lineage --root . --regenerate",
             ".venv-py313/bin/python -m fincode_synth.audit.dataset_audit --root . --out reports/phase1a",
             "for s in spider finch conala mbpp ds1000 uci_retail finqa; do .venv-py313/bin/python -m "
             "fincode_synth.ingest.$s all; done",
             'SEC_USER_AGENT="Name email" .venv-py313/bin/python -m fincode_synth.ingest.sec_fsds all',
             ".venv-py313/bin/python -m fincode_synth.ingest.sql_overlap",
             ".venv-py313/bin/python -m fincode_synth.synthetic_v2.generate",
             ".venv-py313/bin/python -m fincode_synth.paired.generate",
             ".venv-py313/bin/python -m fincode_synth.curation.run",
             ".venv-py313/bin/python -m fincode_synth.eda.curated_eda"])
    pk.para("Phase 1B and Phase 2 evidence:", bold=True, size=9)
    pk.code(["PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.pilot.run",
             "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.devset.curate --root . --check",
             "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.models.retrieval_v2 --out "
             "reports/phase2/retrieval_baseline",
             "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.evaluation.thesis_results_pdf",
             "PYTHONPATH=src .venv-py313/bin/python -m fincode_synth.reporting.evidence_pack \\",
             "    --out reports/thesis/FinCodeSynth_Thesis_Evidence_Pack.docx --thesis-text <thesis.txt>"])
    pk.para(f"Sources: {pk.path(REPRO)} §1–§4; {pk.path(PILOT_DOC)}; {pk.path(V1CUR_DOC)}; {pk.path(RETR)}.",
            italic=True, size=8)
    pk.heading("8.2 What is not in git and how it comes back", 2)
    try:
        hdr, rows = md_table(root / REPRO, "## 5.")
    except (StopIteration, IndexError):
        hdr, rows = ["Path", "Contents", "Regenerated by"], []
    rows = rows + [["artifacts/models/<name>/", "CodeT5 checkpoints (and future fine-tuned weights)",
                    f"download per {MODELS}; files verified by SHA-256"],
                   [".venv-py313/", "Python environment", "requirements-phase2.txt"]]
    pk.table("Git-ignored locations", hdr, rows, source=f"{REPRO} §5; .gitignore; {MODELS}", widths=[2, 2.5, 2.5])
    pk.path(".gitignore")
    pk.heading("8.3 Provenance files", 2)
    prov = sorted(str(p.relative_to(root)) for p in (root / "data/manifests").glob("*.json"))
    prov += [x for x in ("data/synthetic/v2/generation_manifest.json", "data/paired/generation_manifest.json", FROZEN,
                         MODELS, "reports/phase1b/v1_curation/provenance.json") if (root / x).exists()]
    import hashlib
    rows = []
    for x in prov:
        b = (root / x).read_bytes()
        rows.append([pk.path(x), f"{len(b):,}", hashlib.sha256(b).hexdigest()[:16]])
    pk.table("Provenance JSON files (size and SHA-256 prefix at build time)", ["File", "Bytes", "SHA-256 (first 16)"],
             rows, widths=[3.5, 1, 1.8], numeric_from=1)
    pk.bullets([
        "Licence-restricted external content (FINCH, BookSQL-derived rows) is committed as ids and hashes only; "
        f"see {pk.path(NOTICES)} and {FROZEN} `external_rebuild`.",
        "Before submission: pin the final commit hash in Appendix F and record where checkpoints and predictions "
        "are stored for examiners (SG §5).",
    ])


def s_paths(pk: Pack) -> None:
    pk.heading("Appendix – verification of cited paths", 1)
    rows = [[p, "yes" if ok else ("pending – produced by the model experiments" if p == RESULTS else "MISSING")]
            for p, ok in sorted(pk.paths.items())]
    pk.table("Every repository path cited in this pack", ["Path", "Exists at build time"], rows, widths=[5, 1],
             size=7.5)


# ============================================================================== feedback quote check
def check_feedback_quotes(text: str) -> dict[str, bool]:
    def norm(s: str) -> str:
        s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
        s = re.sub(r"FinCodeSynth \| (?:Expanded )?[Cc]ritical review and remediation \d+", " ", s)
        s = re.sub(r"=+ PAGE \d+ =+", " ", s)
        return re.sub(r"\s+", " ", s).strip()

    t = norm(text)
    out = {}
    for cid, _c, _w, fm, sm, *_r in MARKER_SHEET:
        out[f"{cid}-FM"] = norm(fm) in t
        out[f"{cid}-SM"] = norm(sm) in t
    for vid, _c, fm, sm, *_r in VIDEO:
        out[f"{vid}-FM"] = norm(fm) in t
        out[f"{vid}-SM"] = norm(sm) in t
    return out


# ============================================================================== build
def build_pack(out: Path, *, root: Path | None = None, results: Path | None = None, thesis_text: Path | None = None,
               feedback_text: Path | None = None) -> dict[str, Any]:
    root = root or repo_root()
    pk = Pack(root)
    frozen = _read(root, FROZEN)
    results = results or Path(RESULTS)
    res_full = results if results.is_absolute() else root / results
    audit = None
    if thesis_text is not None:
        audit = audit_citations(thesis_text.read_text(encoding="utf-8", errors="replace"))
    fb_check = check_feedback_quotes(feedback_text.read_text(encoding="utf-8", errors="replace")) \
        if feedback_text is not None else None
    s_cover(pk, frozen)
    s_howto(pk, res_full.exists(), audit is not None)
    s_response(pk, fb_check)
    s_plan(pk)
    s_evidence(pk, frozen)
    rendered = s_results(pk, results)
    s_citations(pk, audit, thesis_text.name if thesis_text else None)
    s_formatting(pk)
    s_repro(pk, frozen)
    s_paths(pk)
    pk.save(out)
    return {
        "out": str(out),
        "tables": pk.n_table,
        "figures": pk.n_figure,
        "headings": len(pk.toc),
        "results_rendered": rendered,
        "missing_paths": sorted(p for p, ok in pk.paths.items() if not ok and p != RESULTS),
        "feedback_quotes_verified": None if fb_check is None else f"{sum(fb_check.values())}/{len(fb_check)}",
        "citation_audit": None if audit is None else {
            "references": len(audit.references), "occurrences": sum(audit.counts.values()),
            "distinct": len(audit.counts), "matched": len(audit.matched), "unmatched": len(audit.unmatched),
            "year_mismatch": len(audit.year_mismatch), "ambiguous": len(audit.ambiguous),
            "uncited": len(audit.uncited)},
    }


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=DEFAULT_OUT, help="output DOCX path")
    ap.add_argument("--root", default=None, help="repository root (default: detected)")
    ap.add_argument("--results", default=RESULTS, help="experiment results_tables.json (rendered when present)")
    ap.add_argument("--thesis-text", default=os.environ.get("FINCODESYNTH_THESIS_TEXT"),
                    help="plain text of the submitted thesis (enables the citation audit)")
    ap.add_argument("--feedback-text", default=None,
                    help="plain text of the expanded feedback PDF (verifies verbatim marker quotes)")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve() if a.root else repo_root()
    out = Path(a.out)
    out = out if out.is_absolute() else root / out
    info = build_pack(out, root=root, results=Path(a.results),
                      thesis_text=Path(a.thesis_text) if a.thesis_text else None,
                      feedback_text=Path(a.feedback_text) if a.feedback_text else None)
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0 if not info["missing_paths"] else 1


# ============================================================================== feedback data
# Marker feedback, the closure matrix and the revision plan as structured data for the evidence pack.
# 
# Sources (page numbers are the pages of the PDFs the text was extracted from):
# 
# * ``LF`` – *LJMU Thesis Feedback* (critical review of the submitted thesis, 32 pp.);
# * ``EF`` – *FinCodeSynth Expanded Thesis Feedback* (consolidated review and action plan, 26 pp.); its
#   pp. 2–3 and 10–11 reproduce the first-marker (FM) and second-marker (SM) comments from Feedback.xlsx verbatim;
# * ``SG`` – the supervisor guideline *Experiments and Results Post Phase 1B*, section 4.
# 
# Comments are quoted verbatim (marker sheet) or briefly paraphrased (reviewer comments). Artefact paths are relative
# to the repository root and are checked for existence when the pack is built.

DONE = "Done in repo"
WRITE = "Author to write"
PENDING = "Pending experiment"
STATUSES = (DONE, WRITE, PENDING)

STATUS_MEANING = {
    DONE: "the evidence that answers the comment exists in the repository; the author still has to describe and "
          "cite it in her own words",
    WRITE: "needs the author's own writing, literature work, formatting or a decision with the supervisor; the "
           "repository offers at most supporting material",
    PENDING: "needs model-experiment results (CodeT5 configurations, tuning, ablations, robustness, observed errors) "
             "that are not yet in the repository",
}

# Recurrent artefacts
METH = "docs/phase1/METHODOLOGY.md"
DESIGN = "docs/phase1/DESIGN.md"
CARD = "docs/phase1/DATASET_CARD_v2.md"
MANIFEST_MD = "docs/phase1/DATASET_MANIFEST.md"
LIMITS = "docs/phase1/LIMITATIONS.md"
REPRO = "docs/phase1/REPRODUCIBILITY.md"
EVMAP = "docs/phase1/THESIS_EVIDENCE_MAP.md"
SAMPLES = "docs/phase1/SAMPLE_RECORDS.md"
PILOT_DOC = "docs/phase1b/PILOT.md"
V1CUR_DOC = "docs/phase1b/V1_CURATION.md"
AUDIT = "reports/phase1a/Dataset_Audit_Report.md"
CURATION = "reports/phase1e/Curation_Report.md"
EDA = "reports/phase1f/EDA_Report.md"
REVIEW = "reports/phase1_review/Phase1_Verification_Report.md"
PILOT = "reports/phase1b/pilot/Pilot_Report.md"
TRACES = "reports/phase1b/pilot/traces"
V1CUR = "reports/phase1b/v1_curation/V1_Curation_Report.md"
SQLSRC = "reports/phase1b/sql_sources/SQL_Sources_Ingestion_Report.md"
PYSRC = "reports/phase1b/python_realworld/Python_RealWorld_Ingestion_Report.md"
RETR = "reports/phase2/retrieval_baseline/Retrieval_Baseline_Report.md"
RETR_JSON = "reports/phase2/retrieval_baseline/summary.json"
TESTS_PDF = "reports/phase2/Retrieval_Baseline_Tests_1_2.pdf"
FROZEN = "data/curated/v2.0/FROZEN_MANIFEST.json"
MODELS = "reports/phase2/models/model_sources.json"
HARNESS = "src/fincode_synth/evaluation/v2_harness.py"
COMPARE = "src/fincode_synth/execution/compare.py"
STATS = "src/fincode_synth/benchmark/stats.py"
NOTICES = "THIRD_PARTY_NOTICES.md"
RESULTS = "reports/phase2/codet5/results_tables.json"

# ----------------------------------------------------------------------------- marker sheet (EF pp. 2-3)
# (criterion, weight, first-marker comment, second-marker comment, required change, thesis section, artefacts, status)
MARKER_SHEET = [
    ("C1", "General structure, formatting, layout, grammar, spelling, writing style", "5%",
     "The structure of the report is good. All the required sections are in the report.",
     "The created report is weak in its presentation. Sections required will be present but not addressed at a "
     "suitable level. Writing is not very good, but still understandable, with some errors and inconsistencies.",
     "Rebuild in the LJMU Word template; fix numbering, captions, split tables and figures; add depth to each "
     "section with measured evidence; proofread.",
     "Whole thesis; formatting checklist (this pack, section 7)", [EVMAP], WRITE),
    ("C2", "Introduction", "10%",
     "The introduction is written well with proper referencing. The objectives are also clearly stated.",
     "Fails to identify and justify the problem, aim and objectives, but there are some efforts to formulate the "
     "problem and describe the project aim and objectives.",
     "Bounded, evidence-backed problem; about three measurable objectives agreed with the supervisor; RQ1-RQ4 "
     "mapped to experiments.",
     "Ch1 §1.2-1.6", [AUDIT, EVMAP], WRITE),
    ("C3", "Literature review", "15%",
     "The literature review is done by the learner, and research gaps are identified. More literature can be "
     "reviewed in this section.",
     "Incomplete and not systematic, but adequate to identify a part of the literature",
     "Documented search and selection method; paper-level comparison matrix; specific research gap linked to the "
     "experiments.",
     "Ch2 §2.2, §2.9-2.11", [MANIFEST_MD, NOTICES], WRITE),
    ("C4", "Research methods", "20%",
     "The research method is discussed in the report. However, this chapter needs to be more descriptive. All the "
     "steps required to achieve the proposed objectives need to be discussed in detail.",
     "The methodology is either not appropriate for the project or is poorly articulated suggesting deficits in "
     "understanding.",
     "Operationalise: actual datasets, cleaning and split rules, controls, metric definitions, statistics, "
     "reproducibility.",
     "Ch3 §3.2-3.12", [METH, DESIGN, REPRO, HARNESS], DONE),
    ("C5", "Experiments, implementation, tools, development", "20%",
     "The analysis and implementation of the proposed work is discussed in the report.",
     "There are some evidence of implementation, however, the experiments are in very basic level and the report "
     "is not satisfactory.",
     "Measured EDA, actual architecture, tuning sweep on validation, model runs with checkpoints and logs, "
     "end-to-end traces per language.",
     "Ch4 §4.2-4.11", [EDA, PILOT, RETR, MODELS], PENDING),
    ("C6", "Results, analysis, findings and discussion", "15%",
     "The comparative results are discussed in the report. The intermediate results can also be discussed in the "
     "report.",
     "There are some discussions on the results, but it is not satisfactory.",
     "Replace illustrative results with measured, paired comparisons, intermediate runs, ablations, robustness "
     "slices and an observed error log.",
     "Ch5 §5.2-5.12", [RETR, TESTS_PDF, RESULTS], PENDING),
    ("C7", "Conclusion, implication and recommendations", "10%",
     "The finding is discussed in this chapter. The author explained the contribution made by the proposed work.",
     "Conclusion is satisfactory but does not address fully achievement of objectives. Recommendations are "
     "partially addressed.",
     "Objective achievement table (objective - method - result - meaning - status); future work extends completed "
     "research.",
     "Ch6 §6.2-6.7", [EVMAP], PENDING),
    ("C8", "Citation and references", "5%",
     "A good number of research journal papers are used and properly cited in the report.",
     "Citations are mostly done, and references are up to date, but there are some outdated and non-reliable "
     "sources, suitable format.",
     "Bidirectional citation audit; resolve ambiguous and mismatched citations; verify metadata; LJMU Harvard "
     "style.",
     "References; all chapters", [MANIFEST_MD, NOTICES], WRITE),
]

# ----------------------------------------------------------------------------- video (EF pp. 10-11)
VIDEO = [
    ("V1", "Introduction/background and conclusion",
     "The introduction in the video is well explained. The author has discussed the problems that concluded the "
     "objectives.",
     "Satisfactory introduction and conclusion but lacking detail in most areas.",
     "State the research gap and the actual measured findings.", [RETR, PILOT], PENDING),
    ("V2", "Coherence of arguments",
     "A satisfactory discussion of the problem is identified and the proposed work is done.",
     "Decision points and research activities mentioned but with little evidence to show any clear/appropriate "
     "thinking. Final findings not discussed relating to aim/objectives of dissertation.",
     "Explain why each decision was made (alternatives considered); map measured findings to each RQ.",
     [AUDIT, METH], PENDING),
    ("V3", "Communication",
     "Communication is good. The voice is clear and understandable.",
     "Organised but lacking quality media. Deliverable poorly presented though some sense of cohesion communicated",
     "Readable diagrams, measured charts and one end-to-end prototype trace per language.",
     [TESTS_PDF, TRACES], WRITE),
    ("V4", "Reflection",
     "Satisfactory evidence of reflection with evidence is discussed in the video.",
     "Evidence of reflection in some key areas of the dissertation but on the whole unconvincing with the emphasis "
     "upon mechanistic progression",
     "Reflect on failures and lessons (e.g. v1 leakage finding, 0% retrieval on v2.0, blocked databases).",
     [AUDIT, RETR, LIMITS], WRITE),
]

# ----------------------------------------------------------------------------- reviewer comments (LF / EF)
# (id, source, comment (brief paraphrase), required change, thesis section, artefacts, status)
REVIEW_GROUPS: list[tuple[str, list[tuple[str, str, str, str, str, list[str], str]]]] = [
    ("Overall assessment and abstract", [
        ("G1", "LF p.1; EF p.1",
         "Gap between proposed and demonstrated research: scope (p.16), implementation (pp.33-34), results (p.37), "
         "Figure 5.1 (p.38) and future work (pp.44-45) describe planned or illustrative work.",
         "Report completed, measured work; remove hypothetical performance figures.",
         "Ch3-Ch5", [FROZEN, RETR, PILOT], PENDING),
        ("G2", "LF p.2; EF p.1",
         "Methodology, implementation and results (55% of rubric weight) are the core deficiency, not formatting.",
         "Prioritise research completion over cosmetic editing.", "Ch3-Ch5", [EVMAP], PENDING),
        ("AB1", "LF p.3; EF p.4, p.12",
         "Abstract reports planning ('model-development planning', 'proposed system'); no measured results or "
         "evidence-based conclusion.",
         "Rewrite last: dataset and size, models, method, measured results, limitations; separate implemented from "
         "proposed components.", "Abstract", [FROZEN, RETR], PENDING),
        ("AB2", "LF p.3; EF p.4",
         "Abstract calls the literature review 'systematic' without a documented protocol.",
         "Either run and document a systematic review or describe it as a structured critical review.",
         "Abstract; Ch2 §2.2", [], WRITE),
        ("AB3", "LF p.3",
         "Do not merely change the tense of the existing abstract to imply that planned work was completed.",
         "Draft the abstract only after the results chapter is final.", "Abstract", [], PENDING),
    ]),
    ("Chapter 1 – Introduction", [
        ("I1", "LF p.4; EF p.4",
         "Problem described qualitatively; not shown in measurable terms; specific failure modes and why existing "
         "financial text-to-SQL is insufficient are missing.",
         "Quantify the problem with cited or measured evidence (e.g. Phase 1A leakage and financial-semantics "
         "findings) and name the limitation tested.", "Ch1 §1.2-1.3", [AUDIT, V1CUR], WRITE),
        ("I2", "LF p.4; EF p.12",
         "Six objectives are activities (review, define strategy, design, propose, analyse, identify); guidance "
         "suggests about three outcome-oriented objectives.",
         "Agree ~3 measurable objectives with the supervisor (benchmark; baseline vs finance-aware models; "
         "robustness).", "Ch1 §1.4", [EVMAP], WRITE),
        ("I3", "LF pp.4-5; EF p.12",
         "RQ1-RQ4 cannot be answered by the submitted evidence (need controlled runs, metric comparison, ablations, "
         "unseen-schema tests).",
         "Map each RQ to an experiment and a measured answer (SG §3).", "Ch1 §1.5; Ch5 §5.11",
         [FROZEN, RESULTS], PENDING),
        ("I4", "LF p.5; EF p.4",
         "Scope excessively ambitious (SQL, Pandas, many architectures, constrained decoding, copy mechanism, "
         "sandboxing, governance, human review).",
         "Bound the scope; separate implemented from deferred features; record the agreed option.",
         "Ch1 §1.6", [LIMITS], WRITE),
        ("I5", "LF p.5; EF p.13",
         "Proposed revised aim and three objectives offered as a suggestion, to be agreed with the supervisor.",
         "Obtain supervisor approval and keep the approval record.", "Ch1 §1.4", [], WRITE),
    ]),
    ("Chapter 2 – Literature review", [
        ("L1", "LF p.5; EF p.4",
         "Review is descriptive rather than critical (e.g. CodeT5 on p.20: no comparison of results, data "
         "suitability, compute or limitations).",
         "Compare methods, datasets, metrics, results and limitations; do not compare scores across incompatible "
         "benchmarks.", "Ch2 §2.4-2.10", [], WRITE),
        ("L2", "LF p.6; EF pp.4-5, p.13",
         "Systematic review claim unsupported: databases, keywords, dates, inclusion/exclusion, counts, screening, "
         "quality appraisal and extraction not documented.",
         "Document the search and selection protocol (or relabel as a structured critical review).",
         "Ch2 §2.2", [], WRITE),
        ("L3", "LF pp.6-7; EF p.5",
         "Coverage limited (~7 pages, ~27 references incl. regulations and course material); deeper coverage needed "
         "for adaptation, schema grounding, constrained generation, evaluation metrics, robustness, governance.",
         "Expand coverage (40-60 sources is an optional planning target, not a requirement).",
         "Ch2 §2.3-2.9", [MANIFEST_MD], WRITE),
        ("L4", "LF p.7; EF p.5, p.14",
         "Tables 2.1-2.2 too high-level; no paper-level datasets, verified metrics, results and limitations.",
         "Build a paper-level comparison matrix with results verified from the original publications.",
         "Ch2 §2.10", [], WRITE),
        ("L5", "LF pp.7-8",
         "Research gap and novelty not established; combining known techniques is not automatically novel.",
         "State a narrow, testable gap (e.g. does schema grounding add to domain adaptation, and when).",
         "Ch2 §2.11", [], WRITE),
    ]),
    ("Chapter 3 – Research methodology", [
        ("M1", "LF p.8; EF p.5, p.14",
         "Design-science lifecycle incomplete in execution (development, demonstration and evaluation not "
         "evidenced); no DSR methodology citations.",
         "Cite established DSR methodology; show how each phase was carried out.", "Ch3 §3.2-3.3",
         [METH, PILOT], WRITE),
        ("M2", "LF pp.8-9; EF p.5, p.15",
         "Datasets only proposed: names/versions, raw and cleaned counts, finance counts, SQL/Python split, "
         "train/validation/test, schema partitions, complexity, quality, duplicates/leakage, samples, licences "
         "missing.",
         "Report the actual frozen dataset with counts, provenance and licences.", "Ch3 §3.4-3.6; Appendix B, D",
         [FROZEN, MANIFEST_MD, CARD, EDA, SAMPLES], DONE),
        ("M3", "LF p.9; EF p.15",
         "Heterogeneous sources (CoNaLa, MBPP, Spider, FinQA) have different formats; transformation into one "
         "corpus not explained.",
         "Explain the unified record schema and the per-source mapping.", "Ch3 §3.4-3.5", [METH, DESIGN], DONE),
        ("M4", "LF p.9; EF p.5, p.15",
         "Preprocessing lacks detail: before/after examples, invalid-record rules, abbreviations, missing metadata, "
         "paraphrases, reference correctness, near-duplicates, bias/leakage; lower-casing may corrupt identifiers "
         "and currency codes.",
         "Document rules, examples and their implications.", "Ch3 §3.5",
         [METH, DESIGN, CURATION, V1CUR], DONE),
        ("M5", "LF p.9; EF p.15",
         "Model selection not justified; CodeBERT/GraphCodeBERT are encoder models and need defined generation "
         "adapters ('where generation adapters are available', p.28, is not a configuration).",
         "Justify one model family (CodeT5) and define every compared configuration precisely.",
         "Ch3 §3.7", [MODELS], WRITE),
        ("M6", "LF pp.9-10; EF p.15",
         "Experimental variables not operationalised: improvements introduced together cannot be attributed (E1-E7 "
         "suggested).",
         "Isolate one change per comparison with matched checkpoint, budget and inference settings (SG §1).",
         "Ch3 §3.9", [RESULTS], PENDING),
        ("M7", "LF p.10; EF p.5, pp.15-16",
         "Metrics lack mathematical and procedural definition (SV, FC, EX, GD; top-1 vs best-of-k, ordering, "
         "duplicates, NULLs, tolerances, currency precision, timeouts, abstentions, CIs).",
         "Give formulas and procedural rules (see pack section 4.5).", "Ch3 §3.10-3.11",
         [HARNESS, COMPARE, STATS], DONE),
        ("M8", "LF p.11; EF p.16",
         "Leakage risk: ranking candidates with test results inflates accuracy; train, validation, inference-time "
         "checks and hidden test must be separated.",
         "Select on validation only; hidden expected outputs used only for final scoring.",
         "Ch3 §3.6, §3.9", [CURATION, METH, AUDIT], DONE),
        ("M9", "LF p.11; EF p.6",
         "Ethics and governance conceptual; a proposed human-review rubric must not be presented as completed "
         "expert validation.",
         "Document actual controls (public/synthetic data, sandbox, logging); label unperformed human review as "
         "not done.", "Ch3 §3.12", [CARD, DESIGN, REVIEW], WRITE),
    ]),
    ("Chapter 4 – Analysis and implementation", [
        ("IM1", "LF pp.11-12; EF p.6, p.16",
         "Section 4.2 is a task taxonomy, not EDA (needs counts, task distribution, complexity, lengths, schema "
         "characteristics, quality, terminology, partitions).",
         "Report measured EDA.", "Ch4 §4.3", [EDA, "reports/phase1f/eda_statistics.json"], DONE),
        ("IM2", "LF p.12; EF p.6, p.17",
         "Figure 4.1 architecture not demonstrated; generator connects to sandbox while decoder connects to audit "
         "(sequencing inconsistent).",
         "Redraw the architecture actually implemented (request -> grounding -> generation -> validation -> "
         "isolated execution -> accept/reject).", "Ch4 §4.8, §4.11", [DESIGN, HARNESS], PENDING),
        ("IM3", "LF pp.12-13; EF p.16",
         "Pseudocode (p.33, Appendix C) calls undefined functions (normalise_intent, retrieve_schema, "
         "codet5_generate, syntax_valid, passes_policy, sandbox_execute, rank_by_tests_and_confidence, "
         "compare_outputs).",
         "Explain the implemented algorithms and point to code.", "Ch4 §4.7-4.10",
         [HARNESS, COMPARE, "src/fincode_synth/execution/sql_runner.py",
          "src/fincode_synth/execution/py_runner.py"], PENDING),
        ("IM4", "LF p.13; EF p.6, p.17",
         "Hyperparameter tuning planned, not demonstrated (Table 4.2); held-out test performance listed as a "
         "selection criterion.",
         "Run and report a validation-only tuning sweep, including failed runs and selection rationale (SG §2).",
         "Ch4 §4.9", [RESULTS], PENDING),
        ("IM5", "LF pp.13-14; EF p.6, p.17",
         "Constrained decoding confused with post-generation validation; identifier-aware pre-training does not "
         "prove a copy mechanism.",
         "Describe only what is implemented (post-generation syntax/policy checks unless true constrained decoding "
         "is built).", "Ch4 §4.8; Ch2 §2.8", [HARNESS], WRITE),
        ("IM6", "LF p.14; EF p.6, p.17",
         "Reproducibility inadequate: checkpoint, library versions, hardware, seeds, dataset version, scripts, "
         "commit and run commands not given.",
         "Record environment, seeds, data hash, checkpoint ids and commands (data and baseline done; model runs "
         "pending).", "Ch4 §4.2; Appendix F", [REPRO, FROZEN, MODELS], PENDING),
        ("IM7", "LF p.14",
         "If code and outputs already exist, recover, validate and document them rather than rebuilding.",
         "Audit existing assets first (see pack section 8 and the asset checklist).", "Ch4", [AUDIT, REVIEW],
         DONE),
    ]),
    ("Chapter 5 – Results and discussion", [
        ("R1", "LF p.14; EF p.6",
         "Results chapter states expected findings (5.1 scenario-based table; 5.2 pattern expected from literature; "
         "5.3 design suggests).",
         "Replace with measured results on public/synthetic data.", "Ch5 §5.2-5.4", [RETR, RESULTS], PENDING),
        ("R2", "LF pp.14-15; EF p.6, p.17",
         "Figure 5.1 shows illustrative percentages (~41/52/56/64/74%) without sample size, logs or uncertainty.",
         "Remove the figure and any superiority claim; plot measured results only.", "Ch5 §5.4",
         [TESTS_PDF, RESULTS], PENDING),
        ("R3", "LF p.15; EF p.7, p.17",
         "No baseline comparison on a common held-out set (syntax, exact match, BLEU, functional, execution); SQL "
         "and Python to be reported separately.",
         "Run all configurations on the same frozen tasks; report per language with denominators.",
         "Ch5 §5.2-5.4", [FROZEN, RETR, RESULTS], PENDING),
        ("R4", "LF p.15; EF p.7",
         "No ablation study despite the claimed contribution being the integration of mechanisms.",
         "Remove/add one component at a time and report its effect.", "Ch5 §5.5", [RESULTS], PENDING),
        ("R5", "LF pp.15-16; EF p.7",
         "No statistical analysis (CIs, paired bootstrap, McNemar).",
         "Report k/n, percentage, CI and paired tests for comparisons on the same tasks.", "Ch5 §5.8",
         [STATS, RETR_JSON], PENDING),
        ("R6", "LF p.16; EF p.7, p.18",
         "Error analysis (Table 5.2) is an anticipated taxonomy, not observed errors.",
         "Build an observed error log (request, schema, generated code, expected/actual output, category, cause, "
         "mitigation, retest).", "Ch5 §5.9", [V1CUR, PILOT, RESULTS], PENDING),
        ("R7", "LF p.16; EF p.7",
         "No empirical robustness analysis (seen vs unseen schemas, paraphrases, terminology, complexity, "
         "ambiguity, edge cases).",
         "Report per slice with sample counts and change vs the comparison set.", "Ch5 §5.6",
         [FROZEN, RETR, RESULTS], PENDING),
        ("R8", "LF p.16; EF p.7",
         "Discussion restates architecture advantages; not compared with existing research.",
         "Compare findings with prior text-to-SQL/code-generation results; discuss trade-offs and negative "
         "findings.", "Ch5 §5.10-5.12", [], PENDING),
        ("R9", "EF p.3 (C6 FM)",
         "Intermediate results should also be discussed.",
         "Include tuning runs, failed runs and intermediate configurations.", "Ch5 §5.2; Ch4 §4.9",
         [RETR, PILOT, RESULTS], PENDING),
    ]),
    ("Chapter 6 – Conclusions and recommendations", [
        ("CO1", "LF p.17; EF p.7",
         "Conclusion overstates objective achievement (p.42: robustness 'addressed' without results).",
         "Revisit each objective with evidence, achievement status and limitation.", "Ch6 §6.3",
         [EVMAP, RESULTS], PENDING),
        ("CO2", "LF p.17; EF p.7",
         "Contributions are conceptual; novelty and effectiveness not established (negative findings are valid "
         "contributions).",
         "Claim validated artefacts and observed findings only (e.g. frozen benchmark, leakage finding).",
         "Ch6 §6.4", [FROZEN, AUDIT, RETR], WRITE),
        ("CO3", "LF p.17; EF p.7",
         "Core research (validated prototype, benchmark run) deferred to future work (p.45).",
         "Future work must extend completed research.", "Ch6 §6.7", [], PENDING),
        ("CO4", "LF p.17",
         "Use the Objective - Method - Result - Meaning - Conclusion sequence (Effective Thesis Writing p.22).",
         "Build an objective achievement table.", "Ch6 §6.2-6.3", [], PENDING),
    ]),
    ("Formatting, presentation and writing", [
        ("F1", "LF pp.17-18; EF p.8",
         "Template mismatch: chapter headings combined, left-aligned Calibri Bold 16 pt instead of centred chapter "
         "number and title; subsection headings Calibri 14 pt.",
         "Rebuild with the supplied Word styles.", "Whole thesis", [], WRITE),
        ("F2", "LF pp.18-19; EF p.8",
         "Continuous Arabic page numbering from the cover; template uses Roman numerals for preliminary pages and "
         "Arabic from Chapter 1.",
         "Use section breaks and independent numbering formats.", "Front matter", [], WRITE),
        ("F3", "LF p.18; EF p.18",
         "Right margin appears ~2.4 cm against a 2 cm template; bottom margin to verify.",
         "Verify margins in the editable Word file.", "Whole thesis", [], WRITE),
        ("F4", "LF p.19; EF p.8",
         "Numbering errors: RQs 7-10 (p.15); §1.8 missing from TOC (p.17); five themes stated, six listed (p.18); "
         "contributions 11-16 (p.43); future work 17-22 (p.45); SOAT abbreviation (p.11); Table 6.1 points to "
         "Appendix D (p.43); appendix and abbreviation tables missing from list of tables (p.9).",
         "Fix each item (see formatting checklist).", "Ch1, Ch2, Ch6, front matter", [], WRITE),
        ("F5", "LF pp.19-20; EF p.8, p.18",
         "Figures 1.1, 2.1, 3.1 unclear/overflowing labels; 4.1 and 4.2 sequencing and sandbox unclear; 5.1 "
         "unsupported.",
         "Redraw as vector graphics reflecting the implemented system; reference each figure in the text.",
         "Ch1-Ch5", [], WRITE),
        ("F6", "LF p.20; EF p.8",
         "Tables split mid-row (1.1, 2.1, 2.2, 3.1, 3.2, 5.2); orphaned 'import' on p.40; sparse pages 24, 30, 34, "
         "36.",
         "Prevent row splitting, repeat header rows, keep captions with tables.", "Ch1-Ch5", [], WRITE),
        ("F7", "LF p.20; EF p.8, pp.18-19",
         "Tense switches between planned and completed work; text refers to marking agendas and supplied "
         "materials.",
         "Past tense for completed work; remove assessment-process references from the scientific narrative.",
         "Whole thesis", [], WRITE),
        ("F8", "LF p.18; EF p.18",
         "Abbreviation list presented as a bordered table (template: alphabetical list).",
         "Follow the template; expand terms at first use.", "Front matter", [], WRITE),
    ]),
    ("Citations and references", [
        ("CI1", "LF p.21; EF p.9, p.19",
         "Ambiguous citation: Chen et al. (2021) refers to both HumanEval and FinQA.",
         "Disambiguate per the LJMU Harvard guide (see citation audit).", "Ch2; References", [], WRITE),
        ("CI2", "LF p.21; EF p.9",
         "NIST (2024) cited in text but the reference is listed under Autio et al.",
         "Align the in-text citation with the reference entry.", "Ch2 §2.7; References", [], WRITE),
        ("CI3", "LF p.21",
         "Missing methodology citations (design-science research strategy).",
         "Cite established methodology literature.", "Ch3 §3.2", [], WRITE),
        ("CI4", "LF p.21",
         "Missing metric references (BLEU, exact match, evaluation methodology).",
         "Cite original or authoritative metric sources.", "Ch2 §2.9; Ch3 §3.10", [], WRITE),
        ("CI5", "LF p.21; EF p.9",
         "Generic Kaggle, GitHub and Stack Overflow links instead of dataset names, versions and licences.",
         "Cite exact datasets with versions and licences.", "Ch3 §3.4; Appendix D", [MANIFEST_MD, NOTICES],
         DONE),
        ("CI6", "LF p.21; EF p.9",
         "Reliance on arXiv preprints; generic venue links (NeurIPS homepage).",
         "Check for peer-reviewed versions; give precise links and DOIs.", "References", [], WRITE),
        ("CI7", "LF p.21; EF p.19",
         "Potentially uncited references (regulations, course materials, technical papers); abbreviations not "
         "expanded at first use.",
         "Bidirectional citation audit (pack section 6); expand abbreviations.", "References; all chapters", [],
         WRITE),
        ("CI8", "LF p.21; EF p.9",
         "Bibliographic metadata (authors, years, titles, venues, DOIs) not verified against originals.",
         "Verify every entry; do not discard authoritative older sources or preprints merely for age/format.",
         "References", [], WRITE),
        ("CI9", "LF p.21",
         "Each method needs a supporting reference (Effective Thesis Writing p.12): DSR, fine-tuning, schema "
         "linking, constrained decoding, functional correctness, partitioning, statistics, reproducibility.",
         "Add method citations where each research decision is made.", "Ch3; Ch4", [], WRITE),
    ]),
    ("Appendices", [
        ("AP1", "LF p.22; EF p.9",
         "Appendix A: include the approved proposal where required and document deviations from the original "
         "scope.", "Attach proposal; add a scope-change table.", "Appendix A", [], WRITE),
        ("AP2", "LF p.22; EF p.9, p.19",
         "Appendix B: illustrative snippets; Python line breaks after a minus sign (invalid as printed, p.50); "
         "drops rows with missing region/gross sales beyond the request; SQL hardcodes Q4 2025 without an as-of "
         "date or fiscal calendar.",
         "Replace with real validated records and generated outputs; fix the code; state financial assumptions.",
         "Appendix B, D", [SAMPLES, PILOT, TRACES], PENDING),
        ("AP3", "LF p.22; EF p.9",
         "Appendix C: human-review rubric and pseudocode; needs executable harness, test cases and completed "
         "assessments.", "Describe the executable harness; include test cases and traces.", "Appendix C",
         [HARNESS, PILOT, "tests"], DONE),
        ("AP4", "LF p.22; EF p.9",
         "Appendix D: generic links; needs dataset inventory, versions, provenance, counts and licences.",
         "Use the dataset manifest.", "Appendix B (new TOC)", [MANIFEST_MD, FROZEN, "data/manifests"], DONE),
        ("AP5", "LF p.22; EF p.9",
         "Appendix E: repository URL only; needs commit, setup instructions, experiment commands, results "
         "location.", "Pin a commit; add commands and result paths (pack section 8).", "Appendix F (new TOC)",
         [REPRO], DONE),
    ]),
    ("Scope, research design and roadmap", [
        ("S1", "LF pp.22-23",
         "Do not abandon the topic; substantially redo the empirical component (rework estimates: abstract ~95%, "
         "methods ~85%, implementation ~90%, results ~95%).",
         "Retain topic and useful material; rebuild Ch3-Ch5 around evidence.", "Ch3-Ch5", [EVMAP], PENDING),
        ("S2", "LF pp.23-24; EF p.10",
         "Choose a scope option: A (SQL + Pandas), B (financial text-to-SQL, recommended subject to approval) or "
         "C (conceptual; not recommended).",
         "Record the agreed option and its approval in Ch1 §1.6.", "Ch1 §1.6", [], WRITE),
        ("S3", "LF p.25; EF p.10",
         "Benchmark design: records with task id, intent, schema context, business rules, reference, tests, "
         "complexity, source, split; indicative size ranges.",
         "Report the actual frozen benchmark against these fields.", "Ch3 §3.4-3.6",
         [FROZEN, CARD, PILOT], DONE),
        ("S4", "LF pp.25-26; EF p.10",
         "Experiment design: baseline A general CodeT5, B finance-adapted, C + schema context, D full system; "
         "common harness; optional contemporary external baseline.",
         "Run the configurations listed in SG §1 on the same held-out tasks.", "Ch3 §3.9; Ch5",
         [MODELS, HARNESS, RESULTS], PENDING),
        ("S5", "LF p.26; EF p.19",
         "Objective traceability: every objective needs a method, experiment and result.",
         "Objective - method - evidence matrix in Ch1 and Ch6.", "Ch1 §1.4; Ch6 §6.3", [EVMAP], PENDING),
        ("S6", "LF pp.29-30; EF p.11",
         "Audit existing assets (13-item checklist) before redevelopment; then complete research, reconstruct the "
         "dissertation, run submission checks.",
         "Use the asset audit in pack section 8.", "Process", [AUDIT, REVIEW, EVMAP], DONE),
        ("S7", "LF p.30; EF p.11, p.25",
         "Submission: thesis, Turnitin report, code/dataset links and a feedback response sheet mapping each "
         "comment to the revised section.",
         "Use pack section 2 as the basis of the response sheet (author to finalise).", "Appendix G", [], WRITE),
    ]),
]

# ----------------------------------------------------------------------------- closure matrix (LF p.30; EF p.21)
CLOSURE = [
    ("C1", "Weak presentation", "Template inconsistencies, shallow sections, numbering and diagram issues",
     "Apply supplied template, redraw figures, proofread and restructure", "Revised PDF and formatting checklist",
     ["(this pack, section 7)"], WRITE),
    ("C2", "Problem and objectives insufficient", "Broad scope and activity-based objectives",
     "Establish evidence-backed gap and measurable objectives",
     "Revised Chapter 1 and objective-method mapping", [AUDIT, EVMAP], WRITE),
    ("C3", "Incomplete literature review", "Descriptive summaries and undocumented search process",
     "Conduct critical review with transparent selection methodology",
     "Search records and comparative literature matrix", [], WRITE),
    ("C4", "Inappropriate or poorly articulated methodology", "Research design described but not operationalised",
     "Define actual datasets, controls, metrics and experimental procedures", "Reproducible research methodology",
     [METH, DESIGN, REPRO, HARNESS], DONE),
    ("C5", "Basic implementation", "Insufficient technical and experimental evidence",
     "Implement or recover model runs, EDA, tuning and ablation experiments",
     "Code, checkpoints, logs and implementation analysis", [EDA, PILOT, RETR, MODELS], PENDING),
    ("C6", "Unsatisfactory results", "Hypothetical comparisons and anticipated errors",
     "Replace with measured results, statistical comparisons and observed failures",
     "Raw results, tables, charts and error analysis", [RETR, TESTS_PDF, RESULTS], PENDING),
    ("C7", "Incomplete conclusions", "Objectives claimed without supporting evidence",
     "Revisit each objective using actual findings", "Objective achievement matrix", [EVMAP], PENDING),
    ("C8", "Reference quality", "Inconsistent citations and insufficient methodological references",
     "Verify sources and apply LJMU Harvard style", "Completed citation and reference audit",
     ["(this pack, section 6)", MANIFEST_MD], WRITE),
]

# ----------------------------------------------------------------------------- asset audit (LF p.29)
ASSET_CHECKLIST = [
    ("Actual curated financial dataset", [FROZEN, CARD], DONE),
    ("Training and validation dataset splits", [FROZEN, CURATION], DONE),
    ("Working CodeT5 inference", [MODELS], PENDING),
    ("Finance-specific fine-tuning scripts", [], PENDING),
    ("Trained model checkpoints", [MODELS], PENDING),
    ("Schema grounding implementation", [], PENDING),
    ("SQL or Python execution harness", [HARNESS, COMPARE], DONE),
    ("Baseline model predictions", ["reports/phase2/retrieval_baseline/results.csv.gz"], DONE),
    ("Measured experimental results", [RETR_JSON, RESULTS], PENDING),
    ("Hyperparameter tuning records", [], PENDING),
    ("Robustness testing outputs", [RETR_JSON], PENDING),
    ("Observed error analysis", [V1CUR, PILOT], PENDING),
    ("Reproducible environment and run instructions", [REPRO, "requirements-phase2.txt"], DONE),
]

# ----------------------------------------------------------------------------- revision plan
# SG §4 "what should be complete" per chapter (quoted from the supervisor guideline)
SG_CHAPTER = {
    "Abstract": "Answer each objective using the measured evidence ... Write the abstract last.",
    "Ch1": "A bounded problem, measurable objectives, and research questions that map to the actual SQL and Pandas "
           "experiments.",
    "Ch2": "A documented search and selection approach, a critical comparison of relevant studies and benchmarks, "
           "and a research gap your experiment addresses.",
    "Ch3": "Dataset provenance, cleaning and split rules, experimental controls, metric definitions, statistical "
           "approach, and reproducibility details.",
    "Ch4": "Measured EDA, the actual architecture and execution sequence, tuning evidence, and a runnable example in "
           "each language.",
    "Ch5": "Replace the illustrative performance figure with measured results. Include intermediate runs, "
           "ablations, robustness results, observed errors, and threats to validity.",
    "Ch6": "Answer each objective using the measured evidence. State what was achieved, what remains uncertain, and "
           "how far the findings generalise.",
}

# (chapter key, chapter title, [(section, priority, evidence paths, status, note)])
REVISION_PLAN = [
    ("Abstract", "Abstract", [
        ("Abstract", "P1", [FROZEN, RETR, RESULTS], PENDING,
         "Write last: dataset and counts, models, method, measured results, limitations."),
    ]),
    ("Ch1", "Chapter 1 – Introduction", [
        ("1.1 Research Background", "P1", [], WRITE, "Cited evidence of financial pipeline challenges."),
        ("1.2 Research Problem and Motivation", "P1", [AUDIT, V1CUR], WRITE,
         "Phase 1A leakage and financial-semantics findings give measured motivation."),
        ("1.3 Research Gap", "P1", [], WRITE, "Narrow, testable gap from Ch2."),
        ("1.4 Research Aim and Objectives", "P0", [EVMAP], WRITE, "About three objectives agreed with supervisor."),
        ("1.5 Research Questions and Hypotheses", "P0", [RESULTS], PENDING,
         "RQ1-RQ4 each linked to a configuration comparison (SG §3)."),
        ("1.6 Scope and Delimitations", "P0", [LIMITS], WRITE, "Record agreed scope option; deferred features."),
        ("1.7 Significance of the Research", "P1", [], WRITE, "Qualify claims; potential vs measured benefit."),
        ("1.8 Dissertation Structure", "P2", [], WRITE, "Update after restructuring; include in TOC."),
    ]),
    ("Ch2", "Chapter 2 – Literature Review", [
        ("2.1 Introduction", "P1", [], WRITE, "Themes and their order."),
        ("2.2 Literature Review Method", "P1", [], WRITE, "Databases, queries, dates, criteria, counts."),
        ("2.3 Financial Data Pipeline Challenges", "P1", [], WRITE, "Business rules, fiscal calendars, currency."),
        ("2.4 Natural Language-to-Code Generation", "P1", [], WRITE, "CoNaLa, MBPP, HumanEval, DS-1000 roles."),
        ("2.5 Transformer Architectures for Code Generation", "P1", [MODELS], WRITE,
         "Compare objectives, reported results, compute."),
        ("2.6 Text-to-SQL Techniques and Benchmarks", "P1", [SQLSRC], WRITE, "Spider, BIRD, schema linking."),
        ("2.7 Financial Domain Adaptation", "P1", [MANIFEST_MD], WRITE, "BookSQL, FinSQL, FINCH suitability."),
        ("2.8 Schema Grounding and Constrained Generation", "P1", [], WRITE,
         "Grammar-constrained decoding vs post-generation validation."),
        ("2.9 Evaluation Metrics and Existing Results", "P1", [HARNESS], WRITE, "BLEU, CodeBLEU, EM, EX, pass@k."),
        ("2.10 Critical Comparison of Existing Approaches", "P1", [], WRITE, "Paper-level matrix."),
        ("2.11 Research Gaps and Proposed Contribution", "P1", [], WRITE, "Gap linked to each RQ."),
        ("2.12 Summary", "P1", [], WRITE, ""),
    ]),
    ("Ch3", "Chapter 3 – Research Methodology", [
        ("3.1 Introduction", "P1", [], WRITE, ""),
        ("3.2 Research Design and Methodological Justification", "P0", [METH], WRITE, "Cite DSR; variables."),
        ("3.3 Research Workflow", "P0", [METH, PILOT_DOC], DONE, "Ten-step pipeline; Phase 1B pilot."),
        ("3.4 Dataset Selection and Provenance", "P0", [MANIFEST_MD, CARD, "data/manifests", SQLSRC, PYSRC], DONE,
         "Versions, licences, raw counts."),
        ("3.5 Data Curation and Preprocessing", "P0", [METH, DESIGN, CURATION, V1CUR], DONE,
         "Gates, normalisation, dedup, before/after examples."),
        ("3.6 Dataset Partitioning and Leakage Prevention", "P0", [CURATION, FROZEN, AUDIT], DONE,
         "Group-level split; 0 overlaps on leakage checks."),
        ("3.7 Model Selection and Baseline Definition", "P0", [MODELS, RETR], PENDING,
         "CodeT5 provenance recorded; configurations to fix."),
        ("3.8 FinCodeSynth Methodology", "P0", [], PENDING, "Define basic vs enhanced schema grounding (SG §1)."),
        ("3.9 Experimental Design and Ablation Strategy", "P0", [RESULTS], PENDING, "Matched comparisons."),
        ("3.10 Evaluation Metrics", "P0", [HARNESS, COMPARE], DONE, "Formulas and procedural rules (section 4.5)."),
        ("3.11 Statistical Analysis", "P0", [STATS, RETR_JSON], DONE, "Wilson CI, McNemar, paired bootstrap."),
        ("3.12 Ethical Considerations and Reproducibility", "P0", [CARD, REPRO, NOTICES], DONE,
         "Public/synthetic data; sandbox; licences."),
        ("3.13 Summary", "P1", [], WRITE, ""),
    ]),
    ("Ch4", "Chapter 4 – Analysis and Implementation", [
        ("4.1 Introduction", "P1", [], WRITE, ""),
        ("4.2 Experimental Environment and Tools", "P0", [REPRO, FROZEN, MODELS], DONE,
         "Python 3.13.5, SQLite 3.49.1, pinned libraries; GPU details pending."),
        ("4.3 Exploratory Data Analysis", "P0", [EDA, "notebooks/02_curated_dataset_eda.ipynb"], DONE,
         "Composition, complexity, lengths, schema, quality, terminology."),
        ("4.4 Dataset Preparation and Validation", "P0", [AUDIT, CURATION, V1CUR, PILOT, REVIEW], DONE,
         "1A audit, 1E gates, v1 dev set, pilot exit check."),
        ("4.5 Baseline Model Implementation", "P0", [RETR, MODELS], PENDING,
         "Retrieval baseline done; CodeT5 baseline pending."),
        ("4.6 Financial Domain Adaptation", "P0", [RESULTS], PENDING, ""),
        ("4.7 Schema Grounding Implementation", "P0", [], PENDING, ""),
        ("4.8 Generation and Validation Mechanisms", "P0", [HARNESS], PENDING,
         "Post-generation checks exist in the evaluator; generation pending."),
        ("4.9 Hyperparameter Tuning", "P0", [RESULTS], PENDING, "Validation-only sweep with every trial."),
        ("4.10 Evaluation Harness Implementation", "P0", [HARNESS, COMPARE, PILOT], DONE,
         "Read-only SQL, sandboxed Pandas, outcome categories."),
        ("4.11 End-to-End Prototype Demonstration", "P0", [TRACES], PENDING,
         "Pilot traces exist for references; model traces pending."),
        ("4.12 Implementation Challenges", "P1", [LIMITS, REVIEW], WRITE, "Blocked databases, sandbox fixes."),
        ("4.13 Summary", "P1", [], WRITE, ""),
    ]),
    ("Ch5", "Chapter 5 – Results and Discussion", [
        ("5.1 Introduction", "P1", [], WRITE, ""),
        ("5.2 Baseline Experimental Results", "P0", [RETR, TESTS_PDF], PENDING,
         "Retrieval Tests 1-2 done; CodeT5 baseline pending."),
        ("5.3 Financial Domain Adaptation Results", "P0", [RESULTS], PENDING, "RQ1."),
        ("5.4 Comparative Performance Analysis", "P0", [RESULTS], PENDING, ""),
        ("5.5 Ablation Study Results", "P0", [RESULTS], PENDING, "RQ3."),
        ("5.6 Robustness and Generalisation", "P0", [FROZEN, RESULTS], PENDING, "RQ4 per slice."),
        ("5.7 Evaluation Metric Comparison", "P0", [RESULTS], PENDING, "RQ2: syntax vs EM vs functional."),
        ("5.8 Statistical Analysis", "P0", [STATS, RESULTS], PENDING, "Paired tests on shared tasks."),
        ("5.9 Error Analysis and Mitigation", "P0", [V1CUR, PILOT, RESULTS], PENDING,
         "Start from the Phase 1A issue list (SG §3)."),
        ("5.10 Comparison with Existing Research", "P1", [], PENDING, ""),
        ("5.11 Discussion Against Research Questions", "P0", [RESULTS], PENDING, ""),
        ("5.12 Threats to Validity", "P1", [LIMITS, "reports/phase1f/EDA_Report.md"], WRITE,
         "Dataset threats documented; model threats pending."),
        ("5.13 Summary", "P1", [], PENDING, ""),
    ]),
    ("Ch6", "Chapter 6 – Conclusions and Recommendations", [
        ("6.1 Introduction", "P1", [], WRITE, ""),
        ("6.2 Summary of Research Findings", "P1", [RESULTS], PENDING, ""),
        ("6.3 Achievement of Research Objectives", "P1", [EVMAP, RESULTS], PENDING,
         "Objective 1 evidence exists (EVIDENCE_MAP §4)."),
        ("6.4 Contribution to Knowledge", "P1", [FROZEN, AUDIT], PENDING, "Validated benchmark; leakage finding."),
        ("6.5 Practical Implications", "P1", [], PENDING, ""),
        ("6.6 Research Limitations", "P1", [LIMITS], WRITE, ""),
        ("6.7 Recommendations and Future Research", "P1", [], PENDING, "Extend, do not defer, core work."),
        ("6.8 Final Conclusion", "P1", [], PENDING, ""),
    ]),
    ("Back", "References and appendices", [
        ("References", "P2", [MANIFEST_MD, NOTICES], WRITE, "Citation audit (section 6)."),
        ("A. Approved Research Proposal", "P1", [], WRITE, "Proposal and scope-change table."),
        ("B. Dataset Description and Sample Records", "P0", [CARD, SAMPLES, MANIFEST_MD], DONE, ""),
        ("C. Experimental Configurations", "P0", [RESULTS], PENDING, ""),
        ("D. Generated Code and Evaluation Examples", "P0", [TRACES, RESULTS], PENDING,
         "Pilot traces for references; model outputs pending."),
        ("E. Detailed Results and Error Analysis", "P0", [RETR, RESULTS], PENDING, ""),
        ("F. Reproducibility Instructions and GitHub Repository", "P0", [REPRO], DONE,
         "Pin the final commit."),
        ("G. Feedback Response Sheet", "P2", [], WRITE, "Pack section 2 is the evidence basis."),
    ]),
]

# ----------------------------------------------------------------------------- formatting checklist
# (item, feedback source, thesis page(s))
FORMATTING = [
    ("Rebuild the report from the supplied LJMU Word template styles (page setup and body)", "LF p.18; EF p.8",
     "all"),
    ("Margins: left 3 cm, right 2 cm, top/bottom 2.5 cm (right measured ~2.4 cm; verify in Word)", "LF p.18",
     "all"),
    ("Body: Times New Roman 12 pt, justified, 1.5 line spacing (already compliant; keep)", "LF p.18", "all"),
    ("Chapter headings: 'CHAPTER n' and the title centred on separate lines (not combined, left-aligned Calibri "
     "16 pt)", "LF pp.18-19; EF p.18", "all chapters"),
    ("Subsection headings follow the template hierarchy (not Calibri Bold 14 pt)", "LF p.18", "all"),
    ("Cover page has no visible page number", "LF p.19", "1"),
    ("Preliminary pages numbered in Roman numerals (i, ii, iii ...); Chapter 1 starts at Arabic 1 (section "
     "breaks)", "LF p.19; EF p.8", "1-11"),
    ("Regenerate the table of contents; add §1.8 Summary (missing)", "LF p.19", "3-5, 17"),
    ("Research questions numbered RQ1-RQ4 (currently 7-10)", "LF p.19; EF p.8", "15"),
    ("Literature review theme count matches the themes listed (five stated, six listed)", "LF p.19; EF p.8", "18"),
    ("Contributions numbered from 1 (currently 11-16)", "LF p.19; EF p.8", "43"),
    ("Table 6.1 governance-checklist cross-reference points to the right appendix (Appendix D holds dataset "
     "links)", "LF p.19; EF p.8", "43"),
    ("Future-work items numbered from 1 (currently 17-22)", "LF p.19; EF p.8", "45"),
    ("'SOAT – State-of-the-Art Techniques' abbreviation corrected or removed", "LF p.19; EF p.8", "11"),
    ("List of tables includes appendix tables and the abbreviation table (or the latter is converted to a list)",
     "LF p.19; EF p.18", "9"),
    ("List of abbreviations as an alphabetical list per template; every term expanded at first use",
     "LF p.18, p.21", "11"),
    ("Table captions above tables, figure captions below figures (compliant); use automatic captions",
     "LF p.18; EF p.8", "all"),
    ("Every figure, table, equation and algorithm is referenced and discussed in the text", "EF p.8", "all"),
    ("Figures 1.1, 2.1, 3.1 redrawn as vector graphics with readable, non-overflowing labels",
     "LF p.19; EF p.8", "13, 18, 25"),
    ("Figure 4.1 shows the real validation sequence; Figure 4.2 shows execution only inside the sandbox",
     "LF p.19; EF p.8", "32, 35"),
    ("Figure 5.1 (illustrative percentages) removed and replaced by measured results", "LF p.20; EF p.8", "38"),
    ("Tables 1.1, 2.1, 2.2, 3.1, 3.2, 5.2 not split mid-row; header rows repeat; captions kept with tables",
     "LF p.20; EF p.8", "14-15, 22-24, 26-29, 39-40"),
    ("Orphaned word 'import' on p.40 removed (table row continuation)", "LF p.20; EF p.8", "40"),
    ("Sparse pages reviewed; no unnecessary manual page breaks", "LF p.20; EF p.8", "24, 30, 34, 36"),
    ("Appendix B Python example: expression broken after a minus sign is wrapped in parentheses; every printed "
     "code block is executed and tested", "LF p.22; EF p.9, p.19", "50"),
    ("Appendix B financial assumptions stated: extra dropna on region/gross_sales justified; 'last fiscal "
     "quarter' given an as-of date and fiscal calendar", "LF p.22; EF p.19", "50"),
    ("Appendices follow the recommended list A-G (proposal, dataset, configurations, generated code, detailed "
     "results, reproducibility, response sheet)", "LF p.27; EF p.20", "49-54"),
    ("Completed work in past tense; established knowledge present tense; no references to marking agendas",
     "LF p.20; EF p.8, p.19", "all (e.g. Ch3 intro)"),
    ("LJMU Harvard style applied consistently; bidirectional citation audit completed (section 6)",
     "LF p.21; EF p.9", "46-48"),
    ("Abstract has context, objective, method, measured results and conclusion; no citations or graphics",
     "LF p.3; EF p.4", "8"),
    ("Submission set: thesis, Turnitin report, code/dataset links, feedback response sheet; presentation slides "
     "and recording", "LF p.30; EF p.11", "–"),
    ("Final exported PDF proofread with all fields (TOC, lists, cross-references) updated", "EF p.8", "all"),
]


if __name__ == "__main__":
    sys.exit(main())
