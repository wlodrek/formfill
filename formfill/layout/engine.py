"""Layout Engine: ``CompiledTemplate`` + data  ->  ``RenderPlan``.

Pure and deterministic: no PDF access, no network, no randomness. Every data problem is collected
and raised together as one ``DataError`` so a user can fix all fields in a single pass.

Typographic rules
* comb    – one character per cell, centred horizontally by advance width; a space leaves a cell empty.
* vertical – ``valign=center`` centres capital letters in the box (diacritics above caps and ogonek
             below the baseline then stay inside a standard comb cell); ``bottom`` puts the
             descender line on the box bottom (free text written over a leader line).
* marks   – the mark glyph is centred by its outline in both axes and shrunk to fit small boxes.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Any

from formfill.messages import Msg
from formfill.errors import DataError, Issue
from formfill.layout.fonts import FontMetrics, load_font
from formfill.layout.plan import GlyphRun, RenderPlan
from formfill.layout.transforms import apply_transforms
from formfill.manifest.compiler import CombRow, CompiledTemplate, ResolvedStyle
from formfill.manifest.models import (
    CheckboxField,
    CombField,
    CompositeField,
    FieldSpec,
    MultilineField,
    RadioField,
    Rect,
    TextField,
)
from formfill.manifest.patterns import compile_pattern

MARK_PADDING = 1.0  # minimum clearance between a mark glyph and its box, pt
SHRINK_STEP = 0.25  # font-size step used when shrinking multiline text, pt
DEFAULT_MIN_SCALE = 0.6  # shrink floor when a style sets fit.mode=shrink without min_size


def build_render_plan(template: CompiledTemplate, data: dict[str, Any]) -> RenderPlan:
    """Strict layout: any data problem raises one ``DataError`` listing all of them."""
    plan, issues = layout_lenient(template, data)
    if issues:
        raise DataError(issues)
    return plan


def layout_lenient(template: CompiledTemplate, data: dict[str, Any]) -> tuple[RenderPlan, list[Issue]]:
    """Best-effort layout for automatic filling: a field with a problem is left out entirely
    (never half-drawn) and reported; every other field is still laid out."""
    if not isinstance(data, dict):
        raise DataError([Issue("<data>", f"top-level data must be a JSON object, got {type(data).__name__}")])
    return _Layout(template).run(data)


def get_path(data: dict[str, Any], path: str) -> Any:
    """Resolve a dot path; a missing key anywhere along the way yields None.

    A numeric step into a list counts from 1, like the numbered lines on paper forms:
    ``attachments.1`` is the first item of ``"attachments": ["…", "…"]``.
    """
    cur: Any = data
    for key in path.split("."):
        if isinstance(cur, list) and key.isdigit() and 1 <= int(key) <= len(cur):
            cur = cur[int(key) - 1]
        elif isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


def wrap_cells(text: str, sizes: list[int]) -> list[str] | None:
    """Split ``text`` over rows of ``sizes`` cells, or None when it does not fit them all.

    A row ends at the last space that fits (the space is not written) or right after a hyphen
    ('ŚLĄSKA-' / 'ŻÓŁTOWSKA'); a word longer than the row is cut at the last cell. A word break is
    taken only when the rest still fits the remaining rows.
    """
    rows: list[str] = []
    rest = text
    for i, n in enumerate(sizes):
        if len(rest) <= n:
            return rows + [rest] + [""] * (len(sizes) - i - 1)
        room = sum(sizes[i + 1:])
        space, hyphen = rest.rfind(" ", 1, n + 1), rest.rfind("-", 1, n)
        cuts = [(space, space + 1)] if space > 0 else []
        cuts += [(hyphen + 1, hyphen + 1)] if hyphen > 0 else []
        cuts = [c for c in cuts if len(rest[c[1]:].lstrip(" ")) <= room]
        end, start = max(cuts) if cuts else (n, n)
        rows.append(rest[:end].rstrip(" "))
        rest = rest[start:].lstrip(" ")
    return None


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


class _Layout:
    def __init__(self, template: CompiledTemplate):
        self.t = template
        self.runs: list[GlyphRun] = []
        self.issues: list[Issue] = []

    def run(self, data: dict[str, Any]) -> tuple[RenderPlan, list[Issue]]:
        handlers = {
            "comb": self._comb,
            "composite": self._composite,
            "text": self._text,
            "multiline": self._multiline,
            "checkbox": self._checkbox,
            "radio": self._radio,
        }
        for fid, spec in self.t.manifest.fields.items():
            value = get_path(data, spec.bind)
            if _is_blank(value):
                if spec.required:
                    self._issue(fid, Msg("value.required", f"required value is missing (bind: {spec.bind})"))
                continue
            runs_before, issues_before = len(self.runs), len(self.issues)
            handlers[spec.type](fid, spec, value, self.t.style_for(spec))
            if len(self.issues) > issues_before:
                del self.runs[runs_before:]  # all or nothing per field
        return RenderPlan(template_id=self.t.id, runs=self.runs), self.issues

    # ------------------------------------------------------------------ field types

    def _comb(self, fid: str, spec: CombField, value: Any, style: ResolvedStyle) -> None:
        text = self._text_value(fid, spec, value, style)
        if text is None:
            return
        if spec.enum is not None and text not in spec.enum:
            return self._issue(fid, Msg("value.not_option", f"{text!r} is not one of {spec.enum}", value=text, options=spec.enum))
        if spec.pattern is not None and not compile_pattern(spec.pattern).fullmatch(text):
            return self._issue(fid, Msg("value.format", f"{text!r} does not match pattern {spec.pattern!r}", value=text))
        if not spec.continuation:
            return self._place_comb(fid, self.t.comb_row(spec), text, style, spec.align, spec.on_overflow)
        rows = self.t.comb_rows(spec)
        sizes = [len(r.cells) for r in rows]
        chunks = wrap_cells(text, sizes)
        if chunks is None:
            if spec.on_overflow != "truncate":
                return self._issue(fid, Msg("value.too_long_cells", f"{len(text)} characters do not fit "
                                            f"{sum(sizes)} cells: {text!r}", count=len(text), cells=sum(sizes)))
            chunks = [text[sum(sizes[:i]):sum(sizes[:i + 1])] for i in range(len(sizes))]
        for i, (row, chunk) in enumerate(zip(rows, chunks)):
            self._place_comb(fid if i == 0 else f"{fid}.continuation.{i - 1}", row, chunk, style, "left", "error")

    def _composite(self, fid: str, spec: CompositeField, value: Any, style: ResolvedStyle) -> None:
        text = self._text_value(fid, spec, value, style)
        if text is None:
            return
        match = compile_pattern(spec.pattern).fullmatch(text)
        if match is None:
            return self._issue(fid, Msg("value.format", f"{text!r} does not match pattern {spec.pattern!r}", value=text))
        for name, geom in spec.parts.items():
            part = match.group(name)
            if part:
                self._place_comb(f"{fid}.{name}", self.t.comb_row(geom), part, style, "left", "error")

    def _text(self, fid: str, spec: TextField, value: Any, style: ResolvedStyle) -> None:
        text = self._text_value(fid, spec, value, style)
        if text is None:
            return
        if spec.pattern is not None:
            match = compile_pattern(spec.pattern).fullmatch(text)
            if match is None:
                return self._issue(fid, Msg("value.format", f"{text!r} does not match pattern {spec.pattern!r}", value=text))
            if spec.format is not None:
                text = spec.format.format(**match.groupdict())
        font = load_font(style.font)
        size = self._fit_line(fid, font, text, style, spec.rect[2])
        if size is not None:
            self._place_line(fid, spec.page, spec.rect, text, style, font, size, spec.align)

    def _multiline(self, fid: str, spec: MultilineField, value: Any, style: ResolvedStyle) -> None:
        text = self._text_value(fid, spec, value, style)
        if text is None:
            return
        font = load_font(style.font)
        width = spec.x1 - spec.x0
        size = style.size
        floor = self._min_size(style)
        while True:
            lines = _wrap(text, font, size, width)
            if lines is not None and len(lines) <= len(spec.lines):
                break
            if style.fit.mode != "shrink" or size - SHRINK_STEP < floor - 1e-9:
                need = "a word wider than the line" if lines is None else f"{len(lines)} lines"
                return self._issue(fid, Msg("value.too_many_lines", f"text needs {need}, only {len(spec.lines)} available at {size:g} pt", need=need, lines=len(spec.lines)))
            size = round(size - SHRINK_STEP, 2)
        for i, (line, y) in enumerate(zip(lines, spec.lines)):
            if line:  # a blank line the user left empty draws nothing
                self._place_line(f"{fid}.line.{i}", spec.page, (spec.x0, y, width, spec.line_h), line, style, font, size,
                                 spec.align)

    def _checkbox(self, fid: str, spec: CheckboxField, value: Any, style: ResolvedStyle) -> None:
        if not isinstance(value, bool):
            return self._issue(fid, Msg("value.not_bool", f"expected true/false, got {value!r}", value=str(value)))
        if value:
            self._place_mark(fid, spec.page, spec.rect, style)

    def _radio(self, fid: str, spec: RadioField, value: Any, style: ResolvedStyle) -> None:
        option = spec.options.get(str(value))
        if option is None:
            return self._issue(fid, Msg("value.not_option", f"{value!r} is not one of {list(spec.options)}", value=str(value), options=list(spec.options)))
        self._place_mark(fid, option.page, option.rect, style)

    # ------------------------------------------------------------------ placement primitives

    def _place_comb(
        self, fid: str, row: CombRow, text: str, style: ResolvedStyle, align: str, on_overflow: str
    ) -> None:
        n = len(row.cells)
        if len(text) > n:
            if on_overflow != "truncate":
                return self._issue(fid, Msg("value.too_long_cells", f"{len(text)} characters do not fit {n} cells: {text!r}", count=len(text), cells=n))
            text = text[:n]
        font = load_font(style.font)
        start = n - len(text) if align == "right" else 0
        for i, ch in enumerate(text):
            if ch == " ":
                continue  # a space is an empty cell, as on a paper form
            cell = row.cells[start + i]
            adv = font.advance(ch, style.size)
            x = cell[0] + (cell[2] - adv) / 2
            self._emit(fid, row.page, ch, x, _baseline(cell, style, font, style.size), style, font, style.size, cell)

    def _place_line(
        self, fid: str, page: int, rect: Rect, text: str, style: ResolvedStyle,
        font: FontMetrics, size: float, align: str,
    ) -> None:
        width = font.text_width(text, size)
        x = {"left": rect[0], "center": rect[0] + (rect[2] - width) / 2, "right": rect[0] + rect[2] - width}[align]
        self._emit(fid, page, text, x, _baseline(rect, style, font, size), style, font, size, rect)

    def _place_mark(self, fid: str, page: int, rect: Rect, style: ResolvedStyle) -> None:
        font = load_font(style.font)
        glyph = style.glyph
        if font.missing_chars(glyph):
            return self._issue(fid, Msg("value.glyph_missing", f"mark glyph {glyph!r} is not in font {font.path.name}", chars=glyph))
        size = style.size
        b = font.ink_bounds(glyph, size)
        assert b is not None
        scale = min(1.0, (rect[2] - 2 * MARK_PADDING) / (b[2] - b[0]), (rect[3] - 2 * MARK_PADDING) / (b[3] - b[1]))
        if scale < 1.0:
            size = math.floor(size * scale * 100) / 100
            b = font.ink_bounds(glyph, size)
            assert b is not None
        cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
        x = cx - (b[0] + b[2]) / 2
        baseline = cy - (b[1] + b[3]) / 2
        self._emit(fid, page, glyph, x, baseline, style, font, size, rect)

    def _emit(
        self, fid: str, page: int, text: str, x: float, baseline: float,
        style: ResolvedStyle, font: FontMetrics, size: float, target: Rect,
    ) -> None:
        ink = font.ink_bounds(text, size)
        ink_box = None if ink is None else (x + ink[0], baseline + ink[1], x + ink[2], baseline + ink[3])
        self.runs.append(
            GlyphRun(
                field_id=fid, page=page, text=text, x=round(x, 3), baseline=round(baseline, 3),
                font=str(font.path), size=size, ink=style.ink, advance=round(font.text_width(text, size), 3),
                target=target, ink_box=ink_box,
            )
        )

    # ------------------------------------------------------------------ helpers

    def _text_value(self, fid: str, spec: FieldSpec, value: Any, style: ResolvedStyle) -> str | None:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            self._issue(fid, Msg("value.type", f"expected text or number, got {type(value).__name__}: {value!r}"))
            return None
        # NFC first: a decomposed 'Ą' (A + combining ogonek, as macOS often pastes) would take two comb cells.
        text = unicodedata.normalize("NFC", str(value)).replace("\r\n", "\n").replace("\r", "\n")
        if spec.type != "multiline":  # only writing lines keep line breaks; cells and single lines get a space
            text = re.sub(r"[^\S\n]*\n\s*", " ", text)
        text = apply_transforms(text, style.transform + tuple(spec.transform or ()))
        missing = load_font(style.font).missing_chars(text.replace("\n", ""))
        if missing:
            self._issue(fid, Msg("value.glyph_missing", f"characters {missing} are not in font {style.font.name}", chars="".join(missing)))
            return None
        return text

    def _fit_line(self, fid: str, font: FontMetrics, text: str, style: ResolvedStyle, avail: float) -> float | None:
        size = style.size
        width = font.text_width(text, size)
        if width <= avail:
            return size
        if style.fit.mode == "shrink":
            shrunk = math.floor(size * avail / width * 100) / 100
            if shrunk >= self._min_size(style):
                return shrunk
        self._issue(fid, Msg("value.too_wide", f"text is {width:.1f} pt wide, box is {avail:.1f} pt: {text!r}"))
        return None

    @staticmethod
    def _min_size(style: ResolvedStyle) -> float:
        if style.fit.mode != "shrink":
            return style.size
        return style.fit.min_size or style.size * DEFAULT_MIN_SCALE

    def _issue(self, fid: str, message: str) -> None:
        self.issues.append(Issue(fid, message))


def _baseline(rect: Rect, style: ResolvedStyle, font: FontMetrics, size: float) -> float:
    if style.valign == "center":
        base = rect[1] + (rect[3] - font.cap_height(size)) / 2
    else:
        base = rect[1] + font.descent(size)
    return base + style.baseline_shift


def _wrap(text: str, font: FontMetrics, size: float, width: float) -> list[str] | None:
    """Greedy word wrap; a line break in ``text`` starts a new line (an empty one keeps a blank line).
    Returns None when a single word is wider than the line."""
    lines: list[str] = []
    for paragraph in text.split("\n"):
        wrapped = _wrap_paragraph(paragraph, font, size, width)
        if wrapped is None:
            return None
        lines += wrapped or [""]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _wrap_paragraph(text: str, font: FontMetrics, size: float, width: float) -> list[str] | None:
    lines: list[str] = []
    current = ""
    for word in text.split():
        if font.text_width(word, size) > width:
            return None
        candidate = f"{current} {word}" if current else word
        if font.text_width(candidate, size) <= width:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines
