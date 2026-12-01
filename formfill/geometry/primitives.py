"""Page scanning: vector drawings -> axis-aligned segments, text -> lines / chars / dotted leaders.

Forms draw the same visual line in many ways (stroked paths, stroked rectangles, hair-thin filled
rectangles, dashed strokes, runs of '.' or '_' characters). Everything is normalised here into
``Seg`` objects in PDF user space (points, origin bottom-left) so detection never sees the difference.
"""

from __future__ import annotations

import statistics
import unicodedata

from dataclasses import dataclass, field

import pymupdf

from formfill.geometry.encoding import READ_FLAGS

THIN = 1.6  # a filled rectangle thinner than this is a drawn line, pt
# '«' is an ellipsis glyph whose code got remapped: macOS (Quartz) re-saves such PDFs with '…' read as '«'.
# One guillemet is too light to count as a line, so French quotes («Sexe») stay text.
LEADER_CHARS = {".": 1, "…": 3, "_": 1, "«": 3}
MIN_LEADER_CHARS = 6


@dataclass
class Seg:
    vertical: bool
    pos: float  # x of a vertical segment, y of a horizontal one
    a: float  # start along the segment (y0 or x0)
    b: float  # end along the segment (y1 or x1)
    dashed: bool = False

    @property
    def length(self) -> float:
        return self.b - self.a


@dataclass
class Char:
    c: str
    box: tuple[float, float, float, float]
    style: tuple[str, int] = ("", 0)  # (font name, sRGB colour): tells filled-in text from the printed form
    upright: bool = True  # False for rotated text (side notes); filled-in values are always upright
    space_before: bool = False  # a space preceded this glyph in the text stream (the space itself is not kept)

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2


@dataclass
class Line:
    text: str
    box: tuple[float, float, float, float]
    block: int
    chars: list[Char] = field(default_factory=list)


@dataclass
class Leader:
    """A writing line drawn with characters ('.....', '____')."""

    x0: float
    x1: float
    y: float  # top of the leader ink


@dataclass
class PageScan:
    number: int
    width: float
    height: float
    segments: list[Seg]
    lines: list[Line]
    chars: list[Char]  # printed, non-leader characters
    text_leaders: list[Leader]


def scan_page(page: pymupdf.Page) -> PageScan:
    to_pdf = ~page.transformation_matrix  # MuPDF space (top-left origin) -> PDF user space
    segments = _merge(_segments(page, to_pdf))
    lines, chars, leaders = _text(page, to_pdf)
    rect = page.mediabox
    return PageScan(page.number + 1, rect.width, rect.height, segments, lines, chars, leaders)


# --------------------------------------------------------------------------- vector


def _segments(page: pymupdf.Page, to_pdf: pymupdf.Matrix) -> list[Seg]:
    out: list[Seg] = []
    for d in page.get_drawings():
        kind = d.get("type") or ""
        stroked = "s" in kind
        dashed = _is_dashed(d.get("dashes"))
        for item in d["items"]:
            op = item[0]
            if op == "l":
                p, q = item[1] * to_pdf, item[2] * to_pdf
                if abs(p.x - q.x) < 0.6 and abs(p.y - q.y) >= 1:
                    out.append(Seg(True, (p.x + q.x) / 2, min(p.y, q.y), max(p.y, q.y), dashed))
                elif abs(p.y - q.y) < 0.6 and abs(p.x - q.x) >= 1:
                    out.append(Seg(False, (p.y + q.y) / 2, min(p.x, q.x), max(p.x, q.x), dashed))
            elif op in ("re", "qu"):
                shape = item[1]
                if op == "qu":
                    if not shape.is_rectangular:
                        continue
                    shape = shape.rect
                r = pymupdf.Rect(shape) * to_pdf
                r.normalize()
                out.extend(_rect_segments(r, stroked, dashed))
    return out


def _rect_segments(r: pymupdf.Rect, stroked: bool, dashed: bool) -> list[Seg]:
    w, h = r.width, r.height
    if w <= THIN and h > THIN:
        return [Seg(True, (r.x0 + r.x1) / 2, r.y0, r.y1, dashed)]
    if h <= THIN and w > THIN:
        return [Seg(False, (r.y0 + r.y1) / 2, r.x0, r.x1, dashed)]
    if w <= THIN or not stroked:
        return []  # a dot, or a filled area (cell background, shading) — not a line
    return [
        Seg(False, r.y0, r.x0, r.x1, dashed), Seg(False, r.y1, r.x0, r.x1, dashed),
        Seg(True, r.x0, r.y0, r.y1, dashed), Seg(True, r.x1, r.y0, r.y1, dashed),
    ]


def _is_dashed(dashes: str | None) -> bool:
    if not dashes:
        return False
    inner = dashes.split("]")[0].strip("[ ")
    return bool(inner)


def _merge(segs: list[Seg]) -> list[Seg]:
    """Join collinear, touching pieces (forms often draw one line as many short rectangles)."""
    out: list[Seg] = []
    for vertical in (True, False):
        group = sorted((s for s in segs if s.vertical == vertical), key=lambda s: s.pos)
        clusters: list[list[Seg]] = []
        for s in group:
            if clusters and s.pos - clusters[-1][-1].pos <= 0.5:
                clusters[-1].append(s)
            else:
                clusters.append([s])
        for cluster in clusters:
            cur: Seg | None = None
            for s in sorted(cluster, key=lambda s: s.a):
                if cur and s.a <= cur.b + 1.2:
                    cur.b = max(cur.b, s.b)
                    cur.dashed = cur.dashed or s.dashed
                else:
                    if cur:
                        out.append(cur)
                    cur = Seg(s.vertical, s.pos, s.a, s.b, s.dashed)
            if cur:
                out.append(cur)
    return out


# --------------------------------------------------------------------------- text


def _text(page: pymupdf.Page, to_pdf: pymupdf.Matrix) -> tuple[list[Line], list[Char], list[Leader]]:
    lines: list[Line] = []
    chars: list[Char] = []
    leaders: list[Leader] = []
    # READ_FLAGS: an unidentified glyph reads U+FFFD, never its glyph id ('Details' must not become '\tetails')
    for bi, block in enumerate(page.get_text("rawdict", flags=READ_FLAGS)["blocks"]):
        for raw_line in block.get("lines", []):
            upright = abs(raw_line.get("dir", (1, 0))[1]) < 0.05
            line_chars: list[Char] = []
            text = ""
            spaced = False  # whitespace seen since the last kept glyph: word boundaries survive dropping spaces
            for span in raw_line["spans"]:
                baseline = (pymupdf.Point(span["origin"]) * to_pdf).y
                run: list[Char] = []
                for c in span["chars"]:
                    if unicodedata.category(c["c"][:1] or " ") == "Cc":  # \x00, \x03 ... from broken fonts
                        spaced = True
                        continue
                    box = pymupdf.Rect(c["bbox"]) * to_pdf
                    box.normalize()
                    ch = Char(c["c"], (box.x0, box.y0, box.x1, box.y1), (span["font"], span["color"]), upright)
                    if c["c"] in LEADER_CHARS:
                        run.append(ch)
                        continue
                    flushed, spaced = _flush_run(run, baseline, leaders, line_chars, spaced)
                    text += flushed
                    run = []
                    if c["c"].strip():
                        ch.space_before = spaced and bool(line_chars)
                        spaced = False
                        line_chars.append(ch)
                    else:
                        spaced = True
                    text += c["c"]
                flushed, spaced = _flush_run(run, baseline, leaders, line_chars, spaced)
                text += flushed + " "
            clean = " ".join(text.split())
            if line_chars and clean:
                xs0 = min(c.box[0] for c in line_chars)
                ys0 = min(c.box[1] for c in line_chars)
                xs1 = max(c.box[2] for c in line_chars)
                ys1 = max(c.box[3] for c in line_chars)
                lines.append(Line(clean, (xs0, ys0, xs1, ys1), bi, line_chars))
                chars.extend(line_chars)
    return lines, chars, leaders


def _flush_run(run: list[Char], baseline: float, leaders: list[Leader], line_chars: list[Char],
               spaced: bool) -> tuple[str, bool]:
    """Flush pending leader characters; returns their text and whether a word boundary is still pending."""
    if not run:
        return "", spaced
    kept_before = len(line_chars)
    flushed = _flush_leader(run, baseline, leaders, line_chars)
    if len(line_chars) == kept_before:  # a writing line ('.....') separates whatever stands around it
        return flushed, True
    run[0].space_before = spaced and kept_before > 0  # short punctuation ('ul.', '1.') stays text
    return flushed, False


def _flush_leader(run: list[Char], baseline: float, leaders: list[Leader], line_chars: list[Char]) -> str:
    """Record a run of leader characters; returns the text it contributes to the line."""
    if not run:
        return ""
    weight = sum(LEADER_CHARS[c.c] for c in run)
    if weight >= MIN_LEADER_CHARS:
        underscore = run[0].c == "_"
        leaders.append(Leader(run[0].box[0], run[-1].box[2], baseline + (0.2 if underscore else 1.0)))
        return " "
    line_chars.extend(run)  # a few dots are punctuation ("1.", "ul."), keep them as text
    return "".join(c.c for c in run)


WORD_GAP = 0.15  # glyph gap (share of glyph height) that reads as a space when the PDF has no space glyph


def text_of(chars: list[Char]) -> str:
    """Reading-order text of loose glyphs: lines top to bottom, words split where the PDF had a space.

    Spaces are not glyphs we keep, so word boundaries come from ``Char.space_before`` (set while
    scanning the text stream) and, for PDFs that position words without a space character, from a
    gap wider than ~0.15 glyph heights (a space is ~0.2, kerning well below 0.05).
    """
    if not chars:
        return ""
    lines: list[list[Char]] = []
    for ch in sorted(chars, key=lambda c: -c.cy):
        h = ch.box[3] - ch.box[1]
        if lines and abs(lines[-1][0].cy - ch.cy) <= max(0.45 * h, 1.5):
            lines[-1].append(ch)
        else:
            lines.append([ch])
    out = []
    for line in lines:
        line.sort(key=lambda c: c.box[0])
        height = statistics.median(c.box[3] - c.box[1] for c in line)
        text = line[0].c
        for prev, ch in zip(line, line[1:]):
            gap = ch.box[0] - prev.box[2]
            text += (" " if ch.space_before or gap > WORD_GAP * height else "") + ch.c
        out.append(text)
    return " ".join(" ".join(out).split())
