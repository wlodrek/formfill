"""Template manifest v1 — pydantic models.

Design rules (RFC-001, section 3):
* The manifest stores **paper geometry** (cell / box rectangles), never draw points.
  Baselines and glyph positions are derived by the layout engine from font metrics.
* Coordinates: PDF user space, points, origin bottom-left of the MediaBox.
  A rectangle is ``[x, y, w, h]`` where ``(x, y)`` is its bottom-left corner.
* ``id`` (the key in ``fields``) names a slot on this form; ``bind`` is a dot path into the
  canonical data profile, so one profile can fill many different forms.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, Union

from formfill.manifest.patterns import compile_pattern
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

Rect = tuple[float, float, float, float]
"""``[x, y, w, h]`` with ``(x, y)`` = bottom-left corner, in PDF points."""

_HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


def _check_rect(rect: Rect) -> Rect:
    if rect[2] <= 0 or rect[3] <= 0:
        raise ValueError(f"rect width and height must be positive, got {list(rect)}")
    return rect


BoxRect = Annotated[Rect, AfterValidator(_check_rect)]


# --------------------------------------------------------------------------- styles


class FitSpec(_Model):
    """How free text reacts when it does not fit its box."""

    mode: Literal["none", "shrink"] = "none"
    min_size: float | None = Field(default=None, gt=0)


class StyleSpec(_Model):
    """A named, inheritable bundle of typographic settings. Unset keys come from ``extends``."""

    extends: str | None = None
    font: str | None = Field(default=None, description="TTF path, relative to the manifest file")
    size: float | None = Field(default=None, gt=0)
    ink: str | None = Field(default=None, description="#RRGGBB")
    transform: list[str] | None = None
    valign: Literal["center", "bottom"] | None = Field(
        default=None,
        description="center: capital letters centred in the box; bottom: descender line on the box bottom",
    )
    baseline_shift: float | None = Field(default=None, description="optical correction in pt, + is up")
    fit: FitSpec | None = None
    glyph: str | None = Field(default=None, description="mark glyph for checkbox / radio")

    @field_validator("ink")
    @classmethod
    def _ink_is_hex(cls, v: str | None) -> str | None:
        if v is not None and not _HEX_COLOR.match(v):
            raise ValueError(f"ink must be #RRGGBB, got {v!r}")
        return v


# --------------------------------------------------------------------------- comb geometry


def _edges(edges_x: list[float] | None, x0: float | None, pitch: float | None, count: int | None) -> list[float]:
    if edges_x is not None:
        return list(edges_x)
    assert x0 is not None and pitch is not None and count is not None
    return [round(x0 + i * pitch, 3) for i in range(count + 1)]


class CombGeometry(_Model):
    """A row of contiguous character cells, described by the **centre lines of its dividers**.

    ``N`` cells have ``N + 1`` dividers; cell *i* spans ``edges[i] .. edges[i+1]``. Using divider
    centre lines (not "left edge + width") keeps every cell centre exact on irregular paper grids.

    Exactly one source of dividers:
      * ``grid``                      – reuse a named row pattern (optionally only its first ``count`` cells);
      * ``edges_x``                   – explicit divider positions (irregular rows);
      * ``x0`` + ``pitch`` + ``count`` – regular row: dividers at ``x0 + i*pitch``, i = 0..count.
    ``y`` is the bottom of the cell interior (top of the base stroke); ``cell_h`` its height.
    """

    page: int | None = Field(default=None, ge=1)
    grid: str | None = None
    edges_x: list[float] | None = Field(default=None, min_length=2)
    x0: float | None = None
    pitch: float | None = Field(default=None, gt=0)
    count: int | None = Field(default=None, ge=1)
    cell_h: float | None = Field(default=None, gt=0)
    y: float

    @model_validator(mode="after")
    def _one_x_source(self) -> "CombGeometry":
        parametric = self.x0 is not None or self.pitch is not None
        sources = [self.grid is not None, self.edges_x is not None, parametric]
        if sum(sources) != 1:
            raise ValueError("comb geometry needs exactly one of: grid | edges_x | x0+pitch+count")
        if parametric and (self.x0 is None or self.pitch is None or self.count is None):
            raise ValueError("parametric comb needs x0, pitch and count")
        if self.grid is None and self.page is None:
            raise ValueError("comb without a grid must declare its page")
        if self.edges_x is not None and self.count is not None:
            raise ValueError("edges_x already defines the cell count; drop 'count'")
        return self

    def edges(self) -> list[float] | None:
        """Divider positions when defined locally, None when they come from a grid."""
        return None if self.grid is not None else _edges(self.edges_x, self.x0, self.pitch, self.count)


class Grid(_Model):
    """A reusable row pattern shared by several comb rows of one page (they differ only in ``y``)."""

    page: int = Field(ge=1)
    edges_x: list[float] | None = Field(default=None, min_length=2)
    x0: float | None = None
    pitch: float | None = Field(default=None, gt=0)
    count: int | None = Field(default=None, ge=1)
    cell_h: float = Field(gt=0)

    @model_validator(mode="after")
    def _one_x_source(self) -> "Grid":
        parametric = self.x0 is not None and self.pitch is not None and self.count is not None
        if (self.edges_x is not None) == parametric:
            raise ValueError("grid needs exactly one of: edges_x | x0+pitch+count")
        return self

    def edges(self) -> list[float]:
        return _edges(self.edges_x, self.x0, self.pitch, self.count)


# --------------------------------------------------------------------------- fields


class _FieldBase(_Model):
    label: str | None = Field(default=None, description="verbatim label printed on the form")
    hint: str | None = Field(default=None, description="guidance for humans and the data binder")
    required: bool = False
    style: str | None = None
    transform: list[str] | None = Field(default=None, description="appended after the style transforms")


class CombField(CombGeometry, _FieldBase):
    """One value in a row of cells. ``continuation`` lists further rows the value wraps into (a long surname
    or town on a form that prints two rows of cells for it): words stay whole when they can."""

    type: Literal["comb"]
    bind: str
    align: Literal["left", "right"] = "left"
    on_overflow: Literal["error", "truncate"] = "error"
    enum: list[str] | None = None
    pattern: str | None = Field(default=None, description="regex the final text must fully match")
    continuation: list[CombGeometry] = Field(
        default_factory=list, description="further rows of cells, in reading order, the value continues into")

    @model_validator(mode="after")
    def _continuation_reads_left_to_right(self) -> "CombField":
        if self.continuation and self.align != "left":
            raise ValueError("a comb with continuation rows is filled from the left: drop 'align'")
        return self


class CompositeField(_FieldBase):
    """One canonical value split across several combs by a regex with named groups."""

    type: Literal["composite"]
    bind: str
    pattern: str
    parts: dict[str, CombGeometry]

    @model_validator(mode="after")
    def _groups_match_parts(self) -> "CompositeField":
        try:
            groups = set(compile_pattern(self.pattern).groupindex)
        except re.error as exc:
            raise ValueError(f"invalid pattern: {exc}") from exc
        if groups != set(self.parts):
            raise ValueError(f"pattern groups {sorted(groups)} != parts {sorted(self.parts)}")
        return self


class TextField(_FieldBase):
    """A single line of free text inside ``rect``. Optional ``pattern``+``format`` reformat the value."""

    type: Literal["text"]
    bind: str
    page: int = Field(ge=1)
    rect: BoxRect
    align: Literal["left", "center", "right"] = "left"
    pattern: str | None = None
    format: str | None = Field(default=None, description="str.format template using the pattern's named groups")

    @model_validator(mode="after")
    def _format_needs_pattern(self) -> "TextField":
        if self.format is not None and self.pattern is None:
            raise ValueError("'format' requires 'pattern'")
        return self


class MultilineField(_FieldBase):
    """Word-wrapped text over writing lines. ``lines`` are the bottom y of each line, top to bottom."""

    type: Literal["multiline"]
    bind: str
    page: int = Field(ge=1)
    x0: float
    x1: float
    lines: list[float] = Field(min_length=1)
    line_h: float = Field(gt=0)
    align: Literal["left", "center", "right"] = "left"

    @model_validator(mode="after")
    def _sane(self) -> "MultilineField":
        if self.x1 <= self.x0:
            raise ValueError("x1 must be greater than x0")
        return self


class PageRect(_Model):
    page: int = Field(ge=1)
    rect: BoxRect


class CheckboxField(_FieldBase):
    type: Literal["checkbox"]
    bind: str
    page: int = Field(ge=1)
    rect: BoxRect


class RadioField(_FieldBase):
    """Mutually exclusive boxes; the bound value selects which option is marked."""

    type: Literal["radio"]
    bind: str
    options: dict[str, PageRect] = Field(min_length=1)


FieldSpec = Annotated[
    Union[CombField, CompositeField, TextField, MultilineField, CheckboxField, RadioField],
    Field(discriminator="type"),
]


# --------------------------------------------------------------------------- template


class TemplateSource(_Model):
    file: str = Field(description="PDF path, relative to the manifest file")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pages: int = Field(ge=1)


class CoordSpec(_Model):
    units: Literal["pt"] = "pt"
    origin: Literal["bottom-left"] = "bottom-left"
    box: Literal["MediaBox"] = "MediaBox"


class TemplateInfo(_Model):
    id: str
    title: str
    locale: str
    kind: Literal["static_vector"]
    source: TemplateSource
    coords: CoordSpec = CoordSpec()


class Manifest(_Model):
    schema_: str | None = Field(default=None, alias="$schema")
    manifest_version: Literal["1.0"]
    template: TemplateInfo
    styles: dict[str, StyleSpec]
    defaults: dict[str, str] = Field(
        default_factory=dict, description="field type -> style name used when a field sets no style"
    )
    grids: dict[str, Grid] = Field(default_factory=dict)
    fields: dict[str, FieldSpec]
