"""Font metrics read directly from the TTF (fontTools) so the layout engine stays PDF-library agnostic.

Widths are plain ``hmtx`` advances without kerning, which is exactly how PDF simple-font text
operators advance the pen — so measured widths match what any backend will draw.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont

Bounds = tuple[float, float, float, float]  # x0, y0, x1, y1 relative to the pen origin on the baseline


class FontMetrics:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._font = TTFont(str(self.path), lazy=True)
        self._upm = self._font["head"].unitsPerEm
        self._cmap = self._font.getBestCmap()
        self._hmtx = self._font["hmtx"]
        self._glyphs = self._font.getGlyphSet()
        hhea = self._font["hhea"]
        self._ascent = hhea.ascent / self._upm
        self._descent = -hhea.descent / self._upm  # stored as positive depth
        os2 = self._font["OS/2"]
        cap = getattr(os2, "sCapHeight", 0) or 0
        if not cap:  # old OS/2 tables (e.g. DejaVu 2.37) lack sCapHeight: measure the 'H'
            cap = self._raw_bounds("H")[3] if self.has_char("H") else self._ascent * self._upm * 0.7
        self._cap = cap / self._upm
        self._bounds_cache: dict[str, Bounds | None] = {}

    # ---- per-em values scaled by the requested size
    def cap_height(self, size: float) -> float:
        return self._cap * size

    def ascent(self, size: float) -> float:
        return self._ascent * size

    def descent(self, size: float) -> float:
        return self._descent * size

    # ---- characters
    def has_char(self, ch: str) -> bool:
        return ord(ch) in self._cmap

    def missing_chars(self, text: str) -> list[str]:
        return sorted({c for c in text if not self.has_char(c)})

    def advance(self, ch: str, size: float) -> float:
        return self._hmtx[self._cmap[ord(ch)]][0] / self._upm * size

    def text_width(self, text: str, size: float) -> float:
        return sum(self.advance(c, size) for c in text)

    def ink_bounds(self, text: str, size: float) -> Bounds | None:
        """Union of the glyph outlines of ``text`` drawn from origin (0, 0); None for blank text."""
        pen_x = 0.0
        box: list[float] | None = None
        for ch in text:
            b = self._char_bounds(ch)
            if b is not None:
                gx0, gy0, gx1, gy1 = (v / self._upm * size for v in b)
                cur = [pen_x + gx0, gy0, pen_x + gx1, gy1]
                box = cur if box is None else [min(box[0], cur[0]), min(box[1], cur[1]),
                                               max(box[2], cur[2]), max(box[3], cur[3])]
            pen_x += self.advance(ch, size)
        return tuple(box) if box is not None else None  # type: ignore[return-value]

    def _char_bounds(self, ch: str) -> Bounds | None:
        if ch not in self._bounds_cache:
            self._bounds_cache[ch] = self._raw_bounds(ch)
        return self._bounds_cache[ch]

    def _raw_bounds(self, ch: str) -> Bounds | None:
        pen = BoundsPen(self._glyphs)
        self._glyphs[self._cmap[ord(ch)]].draw(pen)
        return pen.bounds


@lru_cache(maxsize=None)
def load_font(path: Path) -> FontMetrics:
    return FontMetrics(Path(path))
