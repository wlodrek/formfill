"""Detected form geometry: what a blank PDF offers to be filled, before any semantics are known.

All coordinates are PDF user space (points, origin bottom-left), boxes are ``(x0, y0, x1, y1)``.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Box = tuple[float, float, float, float]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True)


class TextLine(_Model):
    page: int
    text: str
    box: Box
    block: int
    """Index of the text block (paragraph) the line belongs to, per page."""


class CombSegment(_Model):
    """A run of contiguous, free (not pre-printed) cells."""

    edges_x: list[float]
    y: float
    cell_h: float

    @property
    def cells(self) -> int:
        return len(self.edges_x) - 1


class Candidate(_Model):
    """One fillable area. ``kind`` decides which geometry attributes are set:

    * ``comb``      – ``segments`` (several segments = one value split by pre-printed separators,
                      e.g. a date ``YYYY / MM / DD``; ``separators`` lists the printed characters);
    * ``checkbox``  – ``box``;
    * ``text``      – ``box`` is the writable rectangle above a leader line or inside a frame;
    * ``multiline`` – ``lines`` (bottom y of each writing line, top to bottom), ``box`` spans them all.
    """

    id: str
    kind: Literal["comb", "checkbox", "text", "multiline"]
    page: int
    box: Box
    segments: list[CombSegment] | None = None
    separators: list[str] | None = None
    lines: list[float] | None = None
    line_h: float | None = None
    framed: bool = False
    """``text`` inside a closed frame (centre the text) rather than above a leader line."""
    label: str = ""
    hint_below: str = ""
    """Small print directly under the field (e.g. 'rok / miesiąc / dzień')."""

    @property
    def capacity(self) -> int | None:
        return sum(s.cells for s in self.segments) if self.segments else None


class DetectedLayout(_Model):
    sha256: str
    pages: int
    page_sizes: list[tuple[float, float]]
    candidates: list[Candidate]
    text: list[TextLine]
