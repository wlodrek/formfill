"""RenderPlan — the contract between the layout engine and render backends.

A plan is a flat list of positioned glyph runs in PDF coordinates (points, origin bottom-left).
Backends execute it verbatim; they never make typographic decisions.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from formfill.manifest.models import Rect

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 (absolute)


class GlyphRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    field_id: str
    page: int
    text: str
    x: float
    """Pen origin x."""
    baseline: float
    font: str
    size: float
    ink: str
    advance: float
    """Total advance width of ``text`` at ``size``."""
    target: Rect
    """The cell / box this run must stay inside ([x, y, w, h])."""
    ink_box: Box | None
    """Absolute outline bounds of the drawn glyphs (for geometric QA)."""


class RenderPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    template_id: str
    runs: list[GlyphRun]

    def pages(self) -> list[int]:
        return sorted({r.page for r in self.runs})
