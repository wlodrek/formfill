"""Geometry Extractor: blank PDF -> ``DetectedLayout`` (fillable candidates with labels).

Detection rules (all tolerances in points):
* **Cell rows** – vertical strokes sharing the same bottom and top (±0.8) and spaced 5–40 pt apart form
  a row of cells. The row needs a base line or a top line, otherwise it is just a set of strokes.
  - one closed, roughly square cell (5–28 pt) -> ``checkbox``;
  - one cell wider than 40 pt -> framed ``text`` box;
  - two or more cells with pitch <= 32 pt -> ``comb``. Cells containing printed characters are not
    fillable: a printed '/', '-', '.' splits the comb into segments of one composite value (dates,
    postal codes); printed letters split it into separate candidates.
  - wider cells in a closed row (a table) -> one framed ``text`` box per cell.
* **Writing lines** – long horizontal strokes (solid or dashed) and runs of '.', '…', '_' that are not
  part of a cell row. The writable box sits on the line and reaches up to the nearest obstacle
  (text, line, cell row), max 14 pt. Lines stacked at a regular 9–24 pt spacing become ``multiline``.
  Not writing lines: the edges of cell rows, the top edge of a taller frame and both edges of a single
  box (consent, signature), and a rule under a heading (heavy text on the line's start, >= 40% of it).
* **Labels** – the nearest text line to the left on the same row (to the right first for checkboxes),
  plus its continuation lines in the same paragraph; otherwise the nearest line just above.
"""

from __future__ import annotations

import hashlib
import re
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pymupdf

from formfill.geometry.encoding import repair_text_encoding
from formfill.geometry.models import Box, Candidate, CombSegment, DetectedLayout, TextLine
from formfill.geometry.primitives import Char, Leader, Line, PageScan, Seg, scan_page, text_of

SEPARATOR_CHARS = set("/-–—.:,")
MAX_WRITABLE_H = 14.0
MIN_WRITABLE_H = 7.0


@dataclass
class _Row:
    xs: list[float]
    y0: float
    y1: float
    closed: bool

    @property
    def box(self) -> Box:
        return (self.xs[0], self.y0, self.xs[-1], self.y1)


def detect_layout(pdf: str | Path | bytes, scans: dict[int, PageScan] | None = None) -> DetectedLayout:
    """``scans``: pages already scanned (1-based page -> PageScan, e.g. by the harvester); the others are scanned here."""
    data = pdf if isinstance(pdf, bytes) else Path(pdf).read_bytes()
    known = scans or {}
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        sizes = [(page.mediabox.width, page.mediabox.height) for page in doc]
        if any(page.number + 1 not in known for page in doc if not page.rotation):
            repair_text_encoding(doc)  # fonts that carry glyph ids only (see formfill.geometry.encoding)
        scans = [known.get(page.number + 1) or scan_page(page)
                 for page in doc if not page.rotation]  # rotated pages: not supported yet
        found = [(scan, _detect_page(scan)) for scan in scans]
        pages = doc.page_count
    return assemble_layout(data, pages, sizes, found)


def assemble_layout(data: bytes, pages: int, sizes: list[tuple[float, float]],
                    found: list[tuple[PageScan, list[Candidate]]]) -> DetectedLayout:
    """``DetectedLayout`` from per-page scans and their candidates (ids ``p<page>_<nn>`` in reading order)."""
    candidates: list[Candidate] = []
    text: list[TextLine] = []
    for scan, cands in found:
        candidates += [cand.model_copy(update={"id": f"p{scan.number}_{i:02d}"}) for i, cand in enumerate(cands, 1)]
        text += [TextLine(page=scan.number, text=ln.text, box=ln.box, block=ln.block) for ln in scan.lines]
    return DetectedLayout(
        sha256=hashlib.sha256(data).hexdigest(), pages=pages, page_sizes=sizes, candidates=candidates, text=text
    )


# --------------------------------------------------------------------------- per page


def _detect_page(scan: PageScan) -> list[Candidate]:
    verticals = [s for s in scan.segments if s.vertical]
    horizontals = [s for s in scan.segments if not s.vertical]
    rows = _cell_rows(verticals, horizontals)

    found: list[Candidate] = []
    for row in rows:
        found += _classify_row(row, scan)
    found = _merge_split_combs(found, scan)
    found += _writing_lines(scan, horizontals, rows)
    found.sort(key=lambda c: (-round(c.box[3] / 4), c.box[0]))
    labeled = [_with_labels(c, scan, found) for c in found]
    out: list[Candidate] = []
    for c in labeled:
        out += _numbered_lines(c, scan) or [c]
    return out


_ITEM_NO = re.compile(r"^\(?(\d{1,2})[.)]?$")


def _numbered_lines(c: Candidate, scan: PageScan) -> list[Candidate] | None:
    """A numbered list of writing lines ('1. ....', '2. ....' under 'Załączniki / Attachments') is a list of
    separate one-line answers, not one paragraph: one ``text`` field per line, labelled heading + number."""
    if c.kind != "multiline" or not c.lines or len(c.lines) < 2:
        return None
    x0, _, x1, _ = c.box
    line_h = c.line_h or 10.0
    numbers: list[str] = []
    for y in c.lines:
        mid = y + line_h / 2
        left = [ln for ln in scan.lines if ln.box[2] <= x0 + 3 and x0 - ln.box[2] <= 24
                and ln.box[1] - 2 <= mid <= ln.box[3] + 2 and _ITEM_NO.match(_clean(ln.text))]
        if not left:
            return None
        numbers.append(_ITEM_NO.match(_clean(max(left, key=lambda ln: ln.box[2]).text))[1])
    if numbers != [str(int(numbers[0]) + i) for i in range(len(numbers))]:
        return None  # numbers must count up line by line
    top = c.lines[0] + line_h
    heading = [ln for ln in scan.lines if top - 1 <= ln.box[1] <= top + 32 and ln.box[0] < x1 and ln.box[2] > x0 - 24
               and _clean(ln.text) and not _clean(ln.text).startswith("(")]
    title = " ".join(_clean(ln.text) for ln in sorted(heading, key=lambda ln: -ln.box[1])) or c.label
    return [
        Candidate(id="", kind="text", page=c.page, box=(x0, y, x1, y + line_h), label=f"{n}. {title}".strip()[:200])
        for y, n in zip(c.lines, numbers)
    ]


def _cell_rows(verticals: list[Seg], horizontals: list[Seg]) -> list[_Row]:
    clusters: list[list[Seg]] = []
    for s in sorted((v for v in verticals if 5 <= v.length <= 45), key=lambda v: (v.a, v.b)):
        for c in clusters:
            if abs(c[0].a - s.a) <= 0.8 and abs(c[0].b - s.b) <= 0.8:
                c.append(s)
                break
        else:
            clusters.append([s])

    rows: list[_Row] = []
    for c in clusters:
        xs = _dedupe(sorted(s.pos for s in c))
        y0 = statistics.median(s.a for s in c)
        y1 = statistics.median(s.b for s in c)
        for run in _runs(xs):
            base = _coverage(horizontals, y0, run[0], run[-1]) >= 0.7
            top = _coverage(horizontals, y1, run[0], run[-1]) >= 0.7
            if base or top:
                rows.append(_Row(run, y0, y1, closed=base and top))
        for a, b in zip(xs, xs[1:]):  # wide closed frames: one writable box
            if b - a > 40 and _coverage(horizontals, y0, a, b) >= 0.9 and _coverage(horizontals, y1, a, b) >= 0.9:
                rows.append(_Row([a, b], y0, y1, closed=True))
    return rows


def _dedupe(xs: list[float]) -> list[float]:
    out: list[float] = []
    for x in xs:
        if out and x - out[-1] <= 0.5:
            out[-1] = (out[-1] + x) / 2
        else:
            out.append(x)
    return out


def _runs(xs: list[float]) -> list[list[float]]:
    """Split stroke positions into runs of plausible, reasonably regular cells."""
    runs: list[list[float]] = []
    cur = [xs[0]] if xs else []
    for x in xs[1:]:
        gap = x - cur[-1]
        if 5 <= gap <= 40 and _regular(cur, gap):
            cur.append(x)
        else:
            if len(cur) >= 2:
                runs.append(cur)
            cur = [x]
    if len(cur) >= 2:
        runs.append(cur)
    return runs


def _regular(run: list[float], gap: float) -> bool:
    if len(run) < 3:
        return True
    pitch = statistics.median(b - a for a, b in zip(run, run[1:]))
    return 0.55 * pitch <= gap <= 1.45 * pitch


def _coverage(horizontals: list[Seg], y: float, x0: float, x1: float, tol: float = 1.0) -> float:
    spans = sorted((max(h.a, x0), min(h.b, x1)) for h in horizontals if abs(h.pos - y) <= tol and h.b > x0 and h.a < x1)
    covered, end = 0.0, x0
    for a, b in spans:
        if b > end:
            covered += b - max(a, end)
            end = b
    return covered / (x1 - x0) if x1 > x0 else 0.0


def _classify_row(row: _Row, scan: PageScan) -> list[Candidate]:
    xs, y0, y1 = row.xs, row.y0, row.y1
    h = y1 - y0
    if len(xs) == 2:
        w = xs[1] - xs[0]
        if row.closed and 5 <= w <= 28 and 5 <= h <= 28 and 0.5 <= w / h <= 2.0:
            return [Candidate(id="", kind="checkbox", page=scan.number, box=(xs[0], y0, xs[1], y1))]
        if w >= 40:
            return [_framed_text(scan.number, xs[0], y0, xs[1], y1)] if not _printed(scan, xs[0], y0, xs[1], y1) else []
    pitch = statistics.median(b - a for a, b in zip(xs, xs[1:]))
    if pitch > 32:
        if not row.closed:
            return []
        return [
            _framed_text(scan.number, a, y0, b, y1)
            for a, b in zip(xs, xs[1:])
            if b - a >= 30 and not _printed(scan, a, y0, b, y1)
        ]
    return _comb_candidates(row, scan)


def _framed_text(page: int, x0: float, y0: float, x1: float, y1: float) -> Candidate:
    return Candidate(id="", kind="text", page=page, box=(x0 + 1.5, y0 + 0.8, x1 - 1.5, y1 - 0.8), framed=True)


def _printed(scan: PageScan, x0: float, y0: float, x1: float, y1: float) -> str:
    """Printed characters whose centre lies inside the given interior."""
    return "".join(c.c for c in scan.chars if x0 + 0.8 < c.cx < x1 - 0.8 and y0 + 0.5 < c.cy < y1 - 0.5)


def _comb_candidates(row: _Row, scan: PageScan) -> list[Candidate]:
    """Split a comb at pre-printed cells: separators keep one composite value, other print splits it."""
    groups: list[tuple[list[list[float]], list[str]]] = []
    segments: list[list[float]] = []
    seps: list[str] = []
    current: list[float] = []

    def close_segment() -> None:
        nonlocal current
        if len(current) >= 2:
            segments.append(current)
        current = []

    def close_group() -> None:
        nonlocal segments, seps
        close_segment()
        if segments:
            groups.append((segments, seps[: len(segments) - 1]))
        segments, seps = [], []

    for a, b in zip(row.xs, row.xs[1:]):
        printed = _printed(scan, a, row.y0, b, row.y1).strip()
        if not printed:
            if not current:
                current = [a]
            current.append(b)
        elif printed in SEPARATOR_CHARS and (current or segments):
            close_segment()
            seps.append(printed)
        else:
            close_group()
    close_group()

    out = []
    for segs, separators in groups:
        comb_segments = [CombSegment(edges_x=[round(x, 2) for x in s], y=round(row.y0, 2), cell_h=round(row.y1 - row.y0, 2))
                         for s in segs]
        out.append(Candidate(
            id="", kind="comb", page=scan.number, box=(segs[0][0], row.y0, segs[-1][-1], row.y1),
            segments=comb_segments, separators=separators or None,
        ))
    return out


def _merge_split_combs(cands: list[Candidate], scan: PageScan) -> list[Candidate]:
    """'|_|_| - |_|_|_|' drawn as two separate rows with a printed separator between them -> one value."""
    combs = sorted((c for c in cands if c.kind == "comb"), key=lambda c: (round(c.box[1]), c.box[0]))
    others = [c for c in cands if c.kind != "comb"]
    merged: list[Candidate] = []
    for c in combs:
        prev = merged[-1] if merged else None
        if prev and abs(prev.box[1] - c.box[1]) <= 0.8 and abs(prev.box[3] - c.box[3]) <= 0.8:
            gap = c.box[0] - prev.box[2]
            pitch = (prev.box[2] - prev.box[0]) / prev.capacity
            between = _printed(scan, prev.box[2], c.box[1], c.box[0], c.box[3]).strip()
            if 0 < gap <= 2.5 * pitch and between and between in SEPARATOR_CHARS:
                merged[-1] = prev.model_copy(update={
                    "box": (prev.box[0], prev.box[1], c.box[2], c.box[3]),
                    "segments": prev.segments + c.segments,
                    "separators": (prev.separators or []) + [between] + (c.separators or []),
                })
                continue
        merged.append(c)
    return others + merged


# --------------------------------------------------------------------------- writing lines


def writing_rules(horizontals: list[Seg], verticals: list[Seg], rows: list[_Row]) -> list[Seg]:
    """Drawn horizontal lines one could write on: long enough, not the edge of a cell row (comb, checkbox,
    framed box) and not the edge of a larger frame (see :func:`_frame_edges`)."""
    def part_of_row(h: Seg) -> bool:
        return any(
            h.a >= r.xs[0] - 2 and h.b <= r.xs[-1] + 2 and (abs(h.pos - r.y0) <= 1.5 or abs(h.pos - r.y1) <= 1.5)
            or (r.xs[0] - 1 <= h.a <= r.xs[-1] + 1 and r.y0 - 1.5 <= h.pos <= r.y1 + 1.5)
            for r in rows
        )

    long = [h for h in horizontals if h.length >= 36]
    edges = _frame_edges(long, verticals)
    return [h for h in long if not part_of_row(h) and id(h) not in edges]


def _frame_edges(horizontals: list[Seg], verticals: list[Seg]) -> set[int]:
    """Ids of horizontals that border a frame taller than a cell row (a consent box, a signature box).

    Nothing is written on such an edge: text just above a frame's top edge is outside the frame (a heading or
    a hint), and the bottom edge of a single box is its border, not a line inside it. A line whose side strokes
    go on past it is a row of a table, the writing line of the row above: kept, as is a table's last line.
    """
    def ends(h: Seg) -> list[list[Seg]]:  # the strokes touching each end of the line
        return [[v for v in verticals if abs(v.pos - x) <= 2 and v.a <= h.pos + 2 and v.b >= h.pos - 2]
                for x in (h.a, h.b)]

    out: set[int] = set()
    for h in horizontals:
        sides = ends(h)
        if not all(sides):
            continue
        y = h.pos
        if all(any(v.a <= y - 45 for v in vs) and not any(v.b > y + 2 for v in vs) for vs in sides):
            out.add(id(h))  # top edge: the sides go down only
        elif all(any(v.b >= y + 45 for v in vs) and not any(v.a < y - 2 for v in vs) for vs in sides):
            top = min(max(v.b for v in vs) for vs in sides)
            if not any(y + 2 < o.pos < top - 2 and o.a <= h.a + 2 and o.b >= h.b - 2 for o in horizontals):
                out.add(id(h))  # bottom edge of a single box (no row lines inside it)
    return out


def _writing_lines(scan: PageScan, horizontals: list[Seg], rows: list[_Row]) -> list[Candidate]:
    rules = writing_rules(horizontals, _verticals(scan), rows)
    leaders = [(h.a, h.b, h.pos + 0.5) for h in rules]
    leaders += [(t.x0, t.x1, t.y) for t in stitch_leaders(scan) if t.x1 - t.x0 >= 20]

    boxes: list[tuple[float, float, float, float]] = []
    for start, x1, y in leaders:
        x0 = _skip_text_on_line(scan.lines, start, x1, y)
        if x1 - x0 < 20 or heading_on_rule(scan.lines, start, x1, y):
            continue
        top = _clearance(scan, horizontals, rows, x0, x1, y)
        height = min(top - y - 0.4, MAX_WRITABLE_H)
        if height >= MIN_WRITABLE_H:
            boxes.append((x0, y + 0.3, x1, y + 0.3 + height))
    boxes = _dedupe_boxes(boxes)
    return _group_multiline(scan.number, boxes)


STITCH_GAP = 160.0  # max gap between two pieces of one dotted line (a typed phrase fits), pt


def _verticals(scan: PageScan) -> list[Seg]:
    return [s for s in scan.segments if s.vertical]


def stitch_leaders(scan: PageScan, verticals: list[Seg] | None = None,
                   blocks: Callable[[Char], bool] = lambda _c: True) -> list[Leader]:
    """Pieces of one dotted line at the same height whose gap holds nothing (no printed glyph, no rule).

    Filling tools that type over a dotted line can cut it in two around the typed words; once the
    filled-in text is removed the pieces are one writing line again. A gap holding printed words
    ('od ...... do ......') separates two different blanks and is kept. ``blocks`` says which glyphs
    count as printed (the harvester passes the printed style while typed text is still on the page).
    """
    verticals = _verticals(scan) if verticals is None else verticals
    out: list[Leader] = []
    for t in sorted(scan.text_leaders, key=lambda t: (round(t.y), t.x0)):
        last = out[-1] if out else None
        if (last is not None and abs(last.y - t.y) <= 1.0 and 0 <= t.x0 - last.x1 <= STITCH_GAP
                and not any(last.x1 - 0.5 < c.cx < t.x0 + 0.5 and abs(c.cy - t.y) <= 8 and blocks(c) for c in scan.chars)
                and not any(last.x1 < v.pos < t.x0 and v.a - 1 <= t.y <= v.b + 1 for v in verticals)):
            out[-1] = Leader(last.x0, t.x1, (last.y + t.y) / 2)
        else:
            out.append(t)
    return out


def _skip_text_on_line(lines: list[Line], x0: float, x1: float, y: float) -> float:
    """Printed words sitting on the start of the line ('1. ....', 'Name ____') are not writable."""
    for ln in sorted(lines, key=lambda ln: ln.box[0]):
        on_line = y - 4 <= ln.box[1] <= y + 4
        if on_line and ln.box[0] <= x0 + 6 and ln.box[2] > x0 and ln.box[2] < x1 - 20:
            x0 = ln.box[2] + 2
    return x0


_HEAVY = re.compile(r"bold|black|heavy|demi|semibold", re.IGNORECASE)


def font_family(name: str) -> str:
    """'ABCDEF+TimesNewRomanPS-BoldMT', 'Times New Roman,Bold' -> 'timesnewroman'; 'Lato-Bold' -> 'lato'."""
    base = re.split(r"[-,]", name.split("+")[-1])[0].replace(" ", "").lower()
    return re.sub(r"(ps|mt)+$", "", base) or base


def heading_on_rule(lines: list[Line], start: float, x1: float, y: float, family: str | None = None) -> bool:
    """A rule under a heading ('3. Dane do zameldowania / Details …' + a line to the margin) is not a blank.

    The text sitting on the start of the line is in a heavy font and takes at least 40% of it; a label before
    a blank ('Nazwisko ______') is short or in the body font. ``family``: the heading must also be in this
    font family (the printed form's), so bold fill-in text typed on a line is never taken for a heading.
    """
    x0 = _skip_text_on_line(lines, start, x1, y)
    if x0 <= start or (x0 - start) < 0.4 * (x1 - start):
        return False
    on_line = [ln for ln in lines if y - 4 <= ln.box[1] <= y + 4 and ln.box[0] <= start + 6 and ln.box[2] > start]
    first = min(on_line, key=lambda ln: ln.box[0], default=None)
    if first is None or not first.chars:
        return False
    font = first.chars[0].style[0]
    return bool(_HEAVY.search(font)) and (family is None or font_family(font) == family)


def _clearance(scan: PageScan, horizontals: list[Seg], rows: list[_Row], x0: float, x1: float, y: float) -> float:
    top = y + 40.0
    for c in scan.chars:
        if c.box[2] > x0 + 1 and c.box[0] < x1 - 1 and c.box[1] >= y - 0.5 and not (c.box[1] < y + 1 and c.box[3] < y + 3):
            top = min(top, c.box[1])
    for h in horizontals:
        if h.b > x0 + 1 and h.a < x1 - 1 and h.pos > y + 1.0:
            top = min(top, h.pos)
    for r in rows:
        if r.xs[-1] > x0 and r.xs[0] < x1 and r.y0 > y + 0.5:
            top = min(top, r.y0)
    return top


def _dedupe_boxes(boxes: list[Box]) -> list[Box]:
    out: list[Box] = []
    for b in sorted(boxes, key=lambda b: (-b[1], b[0])):
        if any(abs(b[1] - o[1]) < 2 and b[0] < o[2] and o[0] < b[2] for o in out):
            continue
        out.append(b)
    return out


def _group_multiline(page: int, boxes: list[Box]) -> list[Candidate]:
    out: list[Candidate] = []
    used: set[int] = set()
    for i, b in enumerate(boxes):
        if i in used:
            continue
        group = [b]
        for j in range(i + 1, len(boxes)):
            o, last = boxes[j], group[-1]
            spacing = last[1] - o[1]
            if j not in used and abs(o[0] - b[0]) <= 8 and abs(o[2] - b[2]) <= 8 and 9 <= spacing <= 24:
                if len(group) >= 2 and abs(spacing - (group[0][1] - group[1][1])) > 3:
                    break
                group.append(o)
                used.add(j)
        used.add(i)
        if len(group) == 1:
            out.append(Candidate(id="", kind="text", page=page, box=b))
        else:
            spacing = group[0][1] - group[1][1]
            line_h = round(min(spacing - 0.6, min(g[3] - g[1] for g in group)), 2)
            x0, x1 = max(g[0] for g in group), min(g[2] for g in group)
            out.append(Candidate(
                id="", kind="multiline", page=page, box=(x0, group[-1][1], x1, group[0][1] + line_h),
                lines=[round(g[1], 2) for g in group], line_h=line_h,
            ))
    return out


# --------------------------------------------------------------------------- labels


def _with_labels(c: Candidate, scan: PageScan, all_cands: list[Candidate]) -> Candidate:
    x0, y0, x1, y1 = c.box
    lines = [ln for ln in scan.lines if _clean(ln.text)]

    def same_row(ln: Line) -> bool:
        lo, hi = max(ln.box[1], y0 - 2), min(ln.box[3], y1 + 2)
        return hi - lo >= 0.4 * (ln.box[3] - ln.box[1])

    def blocked(a: float, b: float) -> bool:
        return any(o is not c and o.page == c.page and a < o.box[0] < b and o.box[1] < y1 and o.box[3] > y0
                   for o in all_cands)

    label_line: Line | None = None
    if c.kind == "checkbox":
        right = [ln for ln in lines if same_row(ln) and ln.box[0] >= x1 - 1 and ln.box[0] - x1 <= 160
                 and not blocked(x1, ln.box[0])]
        label_line = min(right, key=lambda ln: ln.box[0], default=None)
    if label_line is None:
        left = [ln for ln in lines if same_row(ln) and ln.box[2] <= x0 + 3 and x0 - ln.box[2] <= 300
                and not blocked(ln.box[2], x0)]
        label_line = max(left, key=lambda ln: ln.box[2], default=None)
    if label_line is None:
        above = [ln for ln in lines if y1 - 1 <= ln.box[1] <= y1 + 18 and ln.box[0] < x1 and ln.box[2] > x0]
        label_line = min(above, key=lambda ln: ln.box[1], default=None)

    label = "" if c.kind == "checkbox" else _inline_label(c, lines, all_cands, same_row)
    if not label and label_line is not None:
        first = _clean(label_line.text)[:1]
        lead: list[Line] = []
        if first == "(" or first.islower():  # the last line of a paragraph: its beginning is above
            lead = [ln for ln in lines if label_line.box[1] + 2 < ln.box[1] <= label_line.box[3] + 14  # may touch
                    and abs(ln.box[0] - label_line.box[0]) <= 40]
            lead = sorted(lead, key=lambda ln: ln.box[1])[:2][::-1]
            if lead and _ends_sentence(lead[-1].text):
                lead = []  # '… mark at least one checkbox.' above 'numeru telefonu': another sentence ended there
            # ... unless a field already stands beside those lines: then this row continues that field
            # (the second row of a two-row 'Nazwisko' comb must not become another 'Nazwisko')
            if any(o is not c and o.page == c.page and o.box[1] < ln.box[3] and o.box[3] > ln.box[1]
                   and o.box[0] >= ln.box[2] - 3 for ln in lead for o in all_cands):
                lead = []
        if lead:
            label = " ".join(_clean(ln.text) for ln in [*lead, label_line])
        else:
            follow = [ln for ln in lines if ln.block == label_line.block and ln.box[3] < label_line.box[1] + 1
                      and ln.box[1] >= label_line.box[1] - 28 and abs(ln.box[0] - label_line.box[0]) <= 40]
            follow.sort(key=lambda ln: -ln.box[1])
            label = " ".join(_clean(ln.text) for ln in [label_line, *follow[:2]])

    if not label:  # a caption printed under the blank: '(miejsce i data złożenia wniosku)', '(podpis)'
        below = sorted((ln for ln in lines if y0 - 36 <= ln.box[3] <= y0 + 1 and ln.box[0] < x1 and ln.box[2] > x0
                        and _clean(ln.text).startswith("(")), key=lambda ln: -ln.box[3])
        if below:
            cap = below[0]
            more = [ln for ln in lines if ln.block == cap.block and cap.box[1] - 24 <= ln.box[3] <= cap.box[1] + 1
                    and ln is not cap and ln.box[0] < x1 and ln.box[2] > x0]
            label = " ".join(_clean(ln.text) for ln in [cap, *sorted(more, key=lambda ln: -ln.box[3])[:2]])

    hint = ""
    if c.kind == "comb" and len(c.segments or []) > 1:  # sub-labels like 'rok / miesiąc / dzień'
        below = [ln for ln in lines if y0 - 14 <= ln.box[3] <= y0 + 1 and ln.box[0] < x1 and ln.box[2] > x0]
        hint = " ".join(_clean(ln.text) for ln in sorted(below, key=lambda ln: ln.box[0]))
    return c.model_copy(update={"label": label[:200], "hint_below": hint[:120]})


def _inline_label(c: Candidate, lines: list[Line], all_cands: list[Candidate], same_row) -> str:
    """Label of a blank inside a printed sentence ('… na okres od ______ do ______').

    The words just before the blank name it. When they are too few to stand alone ('do'), the sentence
    before the previous blank comes first: 'Zapraszam … na okres od … do'. Ordinary labels to the left
    of a field are not touched: this applies only when the sentence goes on past the field or already
    held another blank on the same row.
    """
    x0 = c.box[0]
    before = [o for o in all_cands if o is not c and o.page == c.page and o.box[2] <= x0 + 1
              and o.box[1] < c.box[3] and o.box[3] > c.box[1]]
    prev = max(before, key=lambda o: o.box[2], default=None)
    for ln in lines:
        if not same_row(ln) or ln.box[0] >= x0 or not ln.chars:
            continue
        in_sentence = ln.box[2] > x0 + 2 or (prev is not None and ln.box[0] < prev.box[0] < ln.box[2])
        if not in_sentence:
            continue
        start = prev.box[2] - 1 if prev is not None and prev.box[2] > ln.box[0] else float("-inf")
        own = _clean(text_of([ch for ch in ln.chars if start < ch.cx < x0]))
        if not own:
            continue
        if len(own.split()) < 3 and start > float("-inf"):
            lead = _clean(text_of([ch for ch in ln.chars if ch.cx < prev.box[0]]))
            own = f"{lead} … {own}" if lead else own
        return own
    return ""


_SENTENCE_END = re.compile(r"[^\W\d_]{4,}[.!?]$")


def _ends_sentence(text: str) -> bool:
    """'… one checkbox.' ends a sentence; 'ul.', 'nr.', 'np.' (short abbreviations) do not."""
    return bool(_SENTENCE_END.search(_clean(text)))


def _clean(text: str) -> str:
    return " ".join(text.replace("…", " ").split()).strip(" :")


# --------------------------------------------------------------------------- transcript


def candidate_token(c: Candidate) -> str:
    if c.kind == "comb":
        assert c.segments is not None
        if len(c.segments) == 1:
            desc = f"comb {c.capacity} cells (one character per cell)"
        else:
            parts = "/".join(str(s.cells) for s in c.segments)
            desc = f"comb {parts} cells, printed separators {' '.join(repr(s) for s in c.separators or [])}"
    elif c.kind == "multiline":
        desc = f"multiline {len(c.lines or [])} lines"
    elif c.kind == "text":
        desc = "text box" if c.framed else "text line"
    else:
        desc = "checkbox"
    return f"[[{c.id} {desc}]]"


def build_transcript(layout: DetectedLayout) -> str:
    """The form as reading-order text with ``[[id kind]]`` placeholders where fields are."""
    out: list[str] = []
    for page in range(1, layout.pages + 1):
        mid = lambda b: (b[1] + b[3]) / 2  # noqa: E731 - rows are grouped by vertical centre
        items = [(mid(t.box), t.box[0], _clean(t.text)) for t in layout.text if t.page == page and _clean(t.text)]
        items += [(mid(c.box), c.box[0], candidate_token(c)) for c in layout.candidates if c.page == page]
        if not any(i[2].startswith("[[") for i in items):
            continue
        out.append(f"--- page {page} ---")
        items.sort(key=lambda i: -i[0])
        row: list[tuple[float, float, str]] = []
        for item in items:
            if row and row[0][0] - item[0] > 5:
                out.append("  ".join(i[2] for i in sorted(row, key=lambda i: i[1])))
                row = []
            row.append(item)
        if row:
            out.append("  ".join(i[2] for i in sorted(row, key=lambda i: i[1])))
    return "\n".join(out)
