"""Data harvester: read the values out of a PDF that someone already filled in (in any program).

Three kinds of filled-in data are understood, all offline:

* **AcroForm fields** – interactive PDF forms (most government forms): values come straight from the widgets.
* **Text annotations** – "Add text" in Preview / Acrobat (FreeText annotations), not flattened.
* **Text drawn on the page** – overlays from filling tools (including this one) or flattened forms.
  Filled-in text is told from the printed form by *style*: a (font, colour) combination whose glyphs
  sit mostly inside fields (comb cells, frames, writing lines) is fill-in text; a style seen in one field
  only must also be drawn after the printed form (an instruction frame's own lettering is not). The form is then
  re-detected with that text removed, so labels come from the printed form only, and each field's
  value is read from the fill-in glyphs inside it.

Scanned (image-only) PDFs carry no text and are not supported (no OCR, by design: no heavy dependencies).
A document whose pages are all scans raises ``form.scanned``; scanned pages inside a normal PDF (an attached
passport copy) are skipped and listed in ``HarvestResult.scanned_pages``.
The result is a list of labelled values and a portable profile (:mod:`formfill.profile`).
"""

from __future__ import annotations

import dataclasses
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from formfill.binder.fields import FieldInfo
from formfill.geometry.detector import (
    _cell_rows, _clean, _detect_page, _with_labels, assemble_layout, font_family, heading_on_rule, stitch_leaders,
    writing_rules,
)
from formfill.geometry.encoding import repair_text_encoding
from formfill.geometry.models import Candidate, DetectedLayout
from formfill.geometry.primitives import Char, Line, PageScan, scan_page
from formfill.geometry.primitives import text_of as _text_of
from formfill.errors import FormFillError
from formfill.lexicon import nfc
from formfill.messages import Msg

Box = tuple[float, float, float, float]
FILL_SHARE = 0.6  # share of a style's glyphs that must sit inside fields for the style to count as fill-in
LEADER_BAND = 14.0  # writable height above a writing line, pt


@dataclass
class Harvested:
    label: str
    kind: str  # comb | text | multiline | checkbox
    value: Any
    page: int
    box: Box
    source: str  # content | acroform | annotation
    hint: str = ""


@dataclass
class HarvestResult:
    title: str
    pages: int
    page_sizes: list[tuple[float, float]]
    items: list[Harvested] = field(default_factory=list)
    layout: DetectedLayout | None = None  # the form's fields as if blank (filled-in text removed)
    scanned_pages: list[int] = field(default_factory=list)  # 1-based pages that are only an image
    # the raw page scans (1-based page -> PageScan), so detection of a blank form does not scan every page again
    scans: dict[int, PageScan] = field(default_factory=dict, repr=False, compare=False)

    def fields(self) -> list[FieldInfo]:
        return [FieldInfo(key=f"h{i:03d}", field_ids=[f"h{i:03d}"], kind=it.kind, label=it.label, hint=it.hint, order=i)
                for i, it in enumerate(self.items)]

    def values(self) -> dict[str, Any]:
        return {f"h{i:03d}": it.value for i, it in enumerate(self.items)}

    def profile(self) -> dict[str, Any]:
        from formfill.profile import export_profile

        return export_profile(self.fields(), self.values(), title=self.title, kind="harvest")


def harvest(pdf: bytes | str | Path) -> HarvestResult:
    data = pdf if isinstance(pdf, bytes) else Path(pdf).read_bytes()
    items: list[Harvested] = []
    sizes: list[tuple[float, float]] = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        repair_text_encoding(doc)  # fonts that carry glyph ids only: read letters, not '=JÊRV]HQLH'
        scanned = scanned_pages(doc)
        if scanned and len(scanned) == sum(1 for p in doc if not _blank(p)):
            raise FormFillError(Msg("form.scanned", "this PDF is a scan (only images, no text layer): FormFill needs "
                                    "a PDF with a text layer - get the electronic version of the form",
                                    pages=len(scanned)))
        pages = [p for p in doc if not p.rotation and p.number + 1 not in scanned]
        sizes = [(p.mediabox.width, p.mediabox.height) for p in doc]
        scans = [scan_page(p) for p in pages]
        furniture = _furniture(scans)
        fill_styles = _fill_styles(scans, furniture)
        title = ""
        found: list[tuple[PageScan, list[Candidate]]] = []
        for page, scan in zip(pages, scans):
            page_items, clean, cands = _harvest_page(page, scan, fill_styles, furniture)
            items += page_items
            found.append((clean, cands))
            if page.number == 0:
                title = _title(clean, furniture)
        page_count = doc.page_count
    items.sort(key=lambda it: (it.page, -round(it.box[3] / 4), it.box[0]))
    items = _join_continuation_rows(items)
    return HarvestResult(title or "PDF", page_count, sizes, items, assemble_layout(data, page_count, sizes, found),
                         scanned, {scan.number: scan for scan in scans})


def _join_continuation_rows(items: list[Harvested]) -> list[Harvested]:
    """A second row of cells right under a comb, without a label of its own, continues that value
    ('ŚLĄSKA-ŻÓŁTOWSKA-' + 'WIERZBICKA': forms print two rows for long surnames and towns)."""
    out: list[Harvested] = []
    for it in items:
        prev = out[-1] if out else None
        own_label = it.label.strip()[:1]
        if (prev is not None and prev.kind == it.kind == "comb" and prev.page == it.page
                and isinstance(prev.value, str) and isinstance(it.value, str)
                and abs(prev.box[0] - it.box[0]) <= 3 and abs(prev.box[2] - it.box[2]) <= 3
                and 0 <= prev.box[1] - it.box[3] <= 14 and (not own_label or own_label == "(" or own_label.islower())):
            joiner = "" if prev.value.endswith("-") else " "
            out[-1] = dataclasses.replace(prev, value=prev.value + joiner + it.value,
                                          box=(prev.box[0], it.box[1], prev.box[2], prev.box[3]))
            continue
        out.append(it)
    return out


SCAN_COVER = 0.8  # share of the page covered by images for an image-only page to count as a scan


def scanned_pages(doc: pymupdf.Document) -> list[int]:
    """1-based numbers of pages that are just a picture: no text, no vector art, no form fields, mostly image."""
    out = []
    for page in doc:
        if page.get_text("text").strip() or page.first_widget is not None or len(page.get_drawings()) > 3:
            continue
        if _image_cover(page) >= SCAN_COVER:
            out.append(page.number + 1)
    return out


def _image_cover(page: pymupdf.Page) -> float:
    area = page.rect.width * page.rect.height or 1.0
    covered = 0.0
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect
        covered += max(r.width, 0) * max(r.height, 0)
    return min(covered / area, 1.0)


def _blank(page: pymupdf.Page) -> bool:
    return not page.get_text("text").strip() and not page.get_images() and not page.get_drawings() \
        and page.first_widget is None


# --------------------------------------------------------------------------- per page


def _harvest_page(page: pymupdf.Page, scan: PageScan, fill_styles: set[tuple[str, int]],
                  furniture: set[tuple[str, int]]) -> tuple[list[Harvested], PageScan, list[Candidate]]:
    to_pdf = ~page.transformation_matrix
    fill = [c for c in scan.chars if _is_fill(c, fill_styles) and _furniture_key(c, scan) not in furniture]
    fill_ids = {id(c) for c in fill}
    clean = _without(scan, fill_ids)
    cands = _detect_page(clean)
    marks = _vector_marks(page, to_pdf)

    items: list[Harvested] = []
    used: set[int] = set()
    for c in cands:
        value = _read(c, fill, used, marks)
        if value not in (None, ""):
            items.append(Harvested(c.label, c.kind, value, c.page, c.box, "content", c.hint_below))
    items += _loose_text([ch for i, ch in enumerate(fill) if i not in used], clean, cands)
    items += _widgets(page, to_pdf, clean, cands)
    items += _annotations(page, to_pdf, clean, cands, items)
    return items, clean, cands


def _is_fill(ch: Char, styles: set[tuple[str, int]]) -> bool:
    return ch.style in styles and ch.upright and ch.c.strip() != "" and unicodedata.category(ch.c) != "Cf"


def _furniture(scans: list[PageScan]) -> set[tuple[str, int]]:
    """Running headers and footers: the same line (digits ignored) at the same height on several pages."""
    if len(scans) < 3:
        return set()
    seen: Counter[tuple[str, int]] = Counter()
    for scan in scans:
        seen.update({_line_key(ln) for ln in scan.lines})
    return {k for k, n in seen.items() if n >= max(3, len(scans) // 2)}


def _line_key(ln: Line) -> tuple[str, int]:
    return ("".join(ch for ch in ln.text if not ch.isdigit() and not ch.isspace()), round(ln.box[1] / 4))


def _furniture_key(ch: Char, scan: PageScan) -> tuple[str, int] | None:
    for ln in scan.lines:
        if any(c is ch for c in ln.chars):
            return _line_key(ln)
    return None


def _fill_styles(scans: list[PageScan], furniture: set[tuple[str, int]]) -> set[tuple[str, int]]:
    """Styles whose glyphs sit mostly inside fields (comb cells, frames, just above writing lines).

    Counted over the whole document. The most frequent style is the printed form and never fill-in;
    areas that contain printed glyphs (instruction boxes, table headers) are not evidence.

    A style found inside one area only is fill-in just when it is drawn after the printed form: filling tools
    add their text on top of the page, while a form's own decorative lettering in a frame ('WYPEŁNIAJ
    WIELKIMI LITERAMI' in a font of its own) comes in the middle of the printed content.
    """
    total: Counter[tuple[str, int]] = Counter()
    for scan in scans:
        for ln in scan.lines:
            if _line_key(ln) not in furniture:
                total.update(c.style for c in ln.chars if c.upright and c.c.strip())
    if not total:
        return set()
    printed = total.most_common(1)[0][0]
    inside: Counter[tuple[str, int]] = Counter()
    places: dict[tuple[str, int], set[frozenset[int]]] = {}  # the distinct groups of glyphs a style was found in
    # per group: drawn after the printed form?, and the styles sharing its text blocks
    order: dict[tuple[str, int], list[tuple[bool, set[tuple[str, int]]]]] = {}
    for scan in scans:
        chars = [c for ln in scan.lines if _line_key(ln) not in furniture for c in ln.chars if c.upright and c.c.strip()]
        block_of = {id(c): ln.block for ln in scan.lines for c in ln.chars}
        block_styles: dict[int, set[tuple[str, int]]] = {}
        for ln in scan.lines:
            block_styles.setdefault(ln.block, set()).update(c.style for c in ln.chars if c.c.strip())
        last_printed = max((b for b, styles in block_styles.items() if printed in styles), default=-1)
        counted: set[int] = set()
        for area in _areas(scan, printed):
            here = [c for c in chars if _contains(area, c)]
            if here and all(c.style != printed for c in here):
                inside.update(c.style for c in here if id(c) not in counted)  # nested frames count once
                counted.update(id(c) for c in here)
                for style in {c.style for c in here}:
                    blocks = {block_of[id(c)] for c in here if c.style == style}
                    places.setdefault(style, set()).add(frozenset(id(c) for c in here if c.style == style))
                    order.setdefault(style, []).append(
                        (min(blocks) > last_printed, set().union(*(block_styles[b] for b in blocks))))
    candidates = {s for s, n in inside.items() if n >= 2 and n / total[s] >= FILL_SHARE}
    # drawn after the printed form, in text blocks of fill-in candidates only (a heading added at the end of the
    # page still shares its block with the printed words around it)
    appended = {s for s in candidates if all(after and company <= candidates for after, company in order[s])}
    return {s for s in candidates if len(places[s]) >= 2 or s in appended}


def _areas(scan: PageScan, printed: tuple[str, int] | None = None) -> list[Box]:
    verticals = [s for s in scan.segments if s.vertical]
    horizontals = [s for s in scan.segments if not s.vertical]
    rows = _cell_rows(verticals, horizontals)
    areas: list[Box] = [(a, row.y0, b, row.y1) for row in rows for a, b in zip(row.xs, row.xs[1:])]
    # writing lines only: the band above a frame's or a comb's top edge holds its heading or hint, not a value,
    # and so does a rule under a heading set in the bold of the form's own typeface
    family = font_family(printed[0]) if printed else None
    areas += [(h.a, h.pos - 1, h.b, h.pos + LEADER_BAND) for h in writing_rules(horizontals, verticals, rows)
              if not heading_on_rule(scan.lines, h.a, h.b, h.pos + 0.5, family)]
    # dotted lines cut around typed words count whole: only printed glyphs keep two pieces apart
    pieces = stitch_leaders(scan, blocks=lambda c: printed is None or c.style == printed)
    areas += [(t.x0, t.y - 1, t.x1, t.y + LEADER_BAND) for t in pieces]
    return areas


def _without(scan: PageScan, fill_ids: set[int]) -> PageScan:
    """The page as if blank: fill-in glyphs removed from characters and text lines."""
    lines: list[Line] = []
    for ln in scan.lines:
        keep = [c for c in ln.chars if id(c) not in fill_ids]
        if len(keep) == len(ln.chars):
            lines.append(ln)
        elif keep:
            lines.append(Line(_text_of(keep), _bbox(keep), ln.block, keep))
    chars = [c for c in scan.chars if id(c) not in fill_ids]
    return PageScan(scan.number, scan.width, scan.height, scan.segments, lines, chars, scan.text_leaders)


def _read(c: Candidate, fill: list[Char], used: set[int], marks: list[Box]) -> Any:
    def take(box: Box) -> list[Char]:
        got = [i for i, ch in enumerate(fill) if i not in used and _contains(box, ch)]
        used.update(got)
        return [fill[i] for i in got]

    x0, y0, x1, y1 = c.box
    if c.kind == "checkbox":
        inner = (x0 + 0.5, y0 + 0.5, x1 - 0.5, y1 - 0.5)
        ticked = take(inner) or any(_inside(m, inner) for m in marks)
        return True if ticked else None
    if c.kind == "comb":
        parts = []
        for seg in c.segments or []:
            cells = []
            for a, b in zip(seg.edges_x, seg.edges_x[1:]):
                got = sorted(take((a, seg.y, b, seg.y + seg.cell_h)), key=lambda ch: ch.box[0])
                cells.append("".join(ch.c for ch in got) or " ")
            parts.append(" ".join("".join(cells).split()))
        seps = c.separators or []
        segs = c.segments or []
        out = parts[0] if parts else ""
        for i, part in enumerate(parts[1:]):
            a, b = segs[i], segs[i + 1]  # ink over the printed separator cell belongs to this value
            gap = take((a.edges_x[-1], min(a.y, b.y), b.edges_x[0], max(a.y + a.cell_h, b.y + b.cell_h)))
            extra = "".join(ch.c for ch in sorted(gap, key=lambda ch: ch.box[0]) if ch.c.isalnum())
            # a digit written there means the value did not fit the grid ('230017' in XX-XXX): keep it whole
            out += (extra if extra else seps[i] if i < len(seps) else " ") + part
        return out.strip(" " + "".join(seps)) if not any(parts) else out.strip()
    if c.kind == "multiline":
        top = max(c.lines or [y1]) + (c.line_h or 0)
        return _text_of(take((x0 - 2, min(c.lines or [y0]) - 2, x1 + 2, top + 4)))
    return _text_of(take((x0 - 2, y0 - 2, x1 + 2, y1 + 6)))


def _loose_text(chars: list[Char], clean: PageScan, cands: list[Candidate]) -> list[Harvested]:
    """Fill-in text outside any detected field (typed on a blank spot): label it like a field."""
    out: list[Harvested] = []
    for run in _runs(chars):
        box = _bbox(run)
        probe = Candidate(id="", kind="text", page=clean.number, box=box)
        label = _with_labels(probe, clean, cands).label
        if not label:  # typed right before a field of the same row ('GDAŃSK |2|0|2|7|/…'): share that row's caption
            beside = [c for c in cands if 0 <= c.box[0] - box[2] <= 24 and c.box[1] < box[3] and c.box[3] > box[1]]
            if beside:
                wide = (box[0], min(box[1], beside[0].box[1]), beside[0].box[2], max(box[3], beside[0].box[3]))
                label = _with_labels(probe.model_copy(update={"box": wide}), clean, cands).label
        out.append(Harvested(label, "text", _text_of(run), clean.number, box, "content"))
    return out


def _widgets(page: pymupdf.Page, to_pdf: pymupdf.Matrix, clean: PageScan, cands: list[Candidate]) -> list[Harvested]:
    out: list[Harvested] = []
    for w in page.widgets() or []:
        value = w.field_value
        is_box = w.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON)
        if is_box:
            if value in (None, False, "", "Off") or (isinstance(value, str) and value != w.on_state()):
                continue
            value = True
        elif value in (None, ""):
            continue
        r = pymupdf.Rect(w.rect) * to_pdf
        r.normalize()
        box = (r.x0, r.y0, r.x1, r.y1)
        probe = Candidate(id="", kind="checkbox" if is_box else "text", page=clean.number, box=box)
        label = (w.field_label or "").strip() or _with_labels(probe, clean, cands).label or _readable(w.field_name)
        out.append(Harvested(_clean(label), "checkbox" if is_box else "text",
                             value if is_box else " ".join(nfc(str(value)).split()), clean.number, box, "acroform"))
    return out


def _annotations(page: pymupdf.Page, to_pdf: pymupdf.Matrix, clean: PageScan, cands: list[Candidate],
                 found: list[Harvested]) -> list[Harvested]:
    out: list[Harvested] = []
    for annot in page.annots() or []:
        if annot.type[0] != pymupdf.PDF_ANNOT_FREE_TEXT:
            continue
        text = " ".join(nfc(annot.info.get("content") or "").split())
        if not text:
            continue
        r = pymupdf.Rect(annot.rect) * to_pdf
        r.normalize()
        box = (r.x0, r.y0, r.x1, r.y1)
        host = max(cands, key=lambda c: _overlap(c.box, box), default=None)
        if host is not None and _overlap(host.box, box) > 0.3 * max(_area(box), 1e-6):
            out.append(Harvested(host.label, host.kind if host.kind != "checkbox" else "text", text, host.page, host.box,
                                 "annotation", host.hint_below))
        else:
            probe = Candidate(id="", kind="text", page=clean.number, box=box)
            out.append(Harvested(_with_labels(probe, clean, cands).label, "text", text, clean.number, box, "annotation"))
    return out


def _vector_marks(page: pymupdf.Page, to_pdf: pymupdf.Matrix) -> list[Box]:
    out: list[Box] = []
    for path in page.get_drawings():
        r = pymupdf.Rect(path["rect"]) * to_pdf
        r.normalize()
        if 2 <= r.width <= 30 and 2 <= r.height <= 30:
            out.append((r.x0, r.y0, r.x1, r.y1))
    return out


# --------------------------------------------------------------------------- helpers


def _contains(box: Box, ch: Char) -> bool:
    return box[0] < ch.cx < box[2] and box[1] < ch.cy < box[3]


def _inside(inner: Box, outer: Box) -> bool:
    w, h = outer[2] - outer[0], outer[3] - outer[1]
    return (outer[0] <= inner[0] and inner[2] <= outer[2] and outer[1] <= inner[1] and inner[3] <= outer[3]
            and inner[2] - inner[0] >= 0.3 * w and inner[3] - inner[1] >= 0.3 * h)


def _overlap(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _area(b: Box) -> float:
    return (b[2] - b[0]) * (b[3] - b[1])


def _bbox(chars: list[Char]) -> Box:
    return (min(c.box[0] for c in chars), min(c.box[1] for c in chars),
            max(c.box[2] for c in chars), max(c.box[3] for c in chars))


def _runs(chars: list[Char]) -> list[list[Char]]:
    """Group loose glyphs into word runs on the same line (gap below ~1.5 glyph heights)."""
    runs: list[list[Char]] = []
    for ch in sorted(chars, key=lambda c: (-round(c.cy), c.box[0])):
        h = ch.box[3] - ch.box[1]
        last = runs[-1][-1] if runs else None
        # kerning pulls letters together ('WA' overlaps by ~0.2 pt): a small overlap is still the same word
        if last and abs(last.cy - ch.cy) <= 0.45 * h and -0.25 * h <= ch.box[0] - last.box[2] <= 1.5 * h:
            runs[-1].append(ch)
        else:
            runs.append([ch])
    return [r for r in runs if "".join(c.c for c in r).strip()]


def _readable(name: str) -> str:
    return " ".join(name.replace("_", " ").replace(".", " ").split())


def _title(scan: PageScan, furniture: set[tuple[str, int]]) -> str:
    """The largest text on the first page (ties: the highest), ignoring running headers."""
    lines = [ln for ln in scan.lines if _line_key(ln) not in furniture and sum(ch.isalpha() for ch in ln.text) >= 12]
    if not lines:
        return ""
    best = max(lines, key=lambda ln: (round(statistics.median(c.box[3] - c.box[1] for c in ln.chars), 1), ln.box[3]))
    return " ".join(best.text.split())[:120]


__all__ = ["HarvestResult", "Harvested", "harvest"]
