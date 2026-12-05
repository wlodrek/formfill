"""Turns a validated ``Manifest`` into a ``CompiledTemplate``: styles flattened, grids resolved,
file references checked. All semantic problems are collected and reported together."""

from __future__ import annotations

import hashlib
import json
import re
import string
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from formfill.errors import Issue, ManifestError, TemplateMismatchError
from formfill.manifest.models import (
    CombField,
    CombGeometry,
    CompositeField,
    FieldSpec,
    FitSpec,
    Manifest,
    RadioField,
    Rect,
    StyleSpec,
)
from formfill.layout.transforms import TRANSFORMS
from formfill.manifest.patterns import compile_pattern
from formfill.paths import fonts_dir, inside


@dataclass(frozen=True)
class ResolvedStyle:
    name: str
    font: Path
    size: float
    ink: str
    transform: tuple[str, ...] = ()
    valign: str = "center"
    baseline_shift: float = 0.0
    fit: FitSpec = field(default_factory=FitSpec)
    glyph: str = "X"


@dataclass(frozen=True)
class CombRow:
    """A comb resolved to concrete cell rectangles on one page."""

    page: int
    cells: tuple[Rect, ...]


@dataclass(frozen=True)
class CompiledTemplate:
    manifest: Manifest
    manifest_path: Path
    template_pdf: Path
    styles: dict[str, ResolvedStyle]

    @property
    def id(self) -> str:
        return self.manifest.template.id

    def style_for(self, spec: FieldSpec) -> ResolvedStyle:
        name = spec.style or self.manifest.defaults[spec.type]
        return self.styles[name]

    def comb_row(self, geom: CombGeometry) -> CombRow:
        return _resolve_comb(self.manifest, geom)

    def comb_rows(self, spec: CombField) -> list[CombRow]:
        """The field's row of cells followed by its continuation rows."""
        return [self.comb_row(g) for g in (spec, *spec.continuation)]

    def verify_template(self, pdf: Path | None = None) -> Path:
        """Refuse to draw on a PDF that differs from the one the manifest was calibrated on."""
        path = pdf or self.template_pdf
        if not path.is_file():
            raise TemplateMismatchError(f"template PDF not found: {path}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        expected = self.manifest.template.source.sha256
        if digest != expected:
            raise TemplateMismatchError(
                f"{path} has sha256 {digest}, manifest {self.id!r} expects {expected}. "
                "The form was probably updated: re-calibrate the manifest instead of drawing blindly."
            )
        return path


def load_template(manifest_path: str | Path) -> CompiledTemplate:
    """Parse, validate and compile a manifest file."""
    path = Path(manifest_path).resolve()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError([Issue(str(path), "manifest file not found")]) from None
    except json.JSONDecodeError as exc:
        raise ManifestError([Issue(str(path), f"invalid JSON: {exc}")]) from None
    try:
        manifest = Manifest.model_validate(raw)
    except ValidationError as exc:
        issues = [
            Issue(".".join(str(p) for p in err["loc"]) or "<root>", err["msg"]) for err in exc.errors()
        ]
        raise ManifestError(issues) from None
    return compile_manifest(manifest, path)


def compile_manifest(manifest: Manifest, manifest_path: Path) -> CompiledTemplate:
    base = manifest_path.parent
    issues: list[Issue] = []

    styles = _resolve_styles(manifest.styles, base, issues)
    pages = manifest.template.source.pages

    for ftype, sname in manifest.defaults.items():
        if sname not in manifest.styles:
            issues.append(Issue(f"defaults.{ftype}", f"unknown style {sname!r}"))

    for gname, grid in manifest.grids.items():
        if grid.page > pages:
            issues.append(Issue(f"grids.{gname}", f"page {grid.page} > template pages ({pages})"))

    for fid, spec in manifest.fields.items():
        where = f"fields.{fid}"
        sname = spec.style or manifest.defaults.get(spec.type)
        if sname is None:
            issues.append(Issue(where, f"no style set and no default style for type {spec.type!r}"))
        elif sname not in manifest.styles:
            issues.append(Issue(where, f"unknown style {sname!r}"))
        for t in spec.transform or ():
            if t not in TRANSFORMS:
                issues.append(Issue(where, f"unknown transform {t!r}; known: {sorted(TRANSFORMS)}"))
        for page in _pages_of(spec):
            if page > pages:
                issues.append(Issue(where, f"page {page} > template pages ({pages})"))
        for part_name, geom in _combs_of(spec):
            try:
                _resolve_comb(manifest, geom)
            except ValueError as exc:
                issues.append(Issue(f"{where}{part_name}", str(exc)))
        pattern = getattr(spec, "pattern", None)
        if pattern is not None:
            try:
                compiled = compile_pattern(pattern)
            except re.error as exc:
                issues.append(Issue(where, f"invalid pattern {pattern!r}: {exc}"))
            else:
                fmt = getattr(spec, "format", None)
                unknown = _format_fields(fmt) - set(compiled.groupindex) if fmt else set()
                if unknown:
                    issues.append(Issue(where, f"format uses {sorted(unknown)} not captured by pattern"))

    template_pdf = (base / manifest.template.source.file).resolve()
    if not inside(template_pdf, base):
        issues.append(Issue("template.source.file", "the blank PDF must be in the manifest's folder"))
    if issues:
        raise ManifestError(issues)
    return CompiledTemplate(manifest=manifest, manifest_path=manifest_path, template_pdf=template_pdf, styles=styles)


# --------------------------------------------------------------------------- helpers


def _resolve_styles(specs: dict[str, StyleSpec], base: Path, issues: list[Issue]) -> dict[str, ResolvedStyle]:
    resolved: dict[str, ResolvedStyle] = {}

    def chain(name: str) -> list[StyleSpec] | None:
        seen: list[str] = []
        out: list[StyleSpec] = []
        cur: str | None = name
        while cur is not None:
            if cur in seen:
                issues.append(Issue(f"styles.{name}", f"inheritance cycle: {' -> '.join(seen + [cur])}"))
                return None
            if cur not in specs:
                issues.append(Issue(f"styles.{name}", f"extends unknown style {cur!r}"))
                return None
            seen.append(cur)
            out.append(specs[cur])
            cur = specs[cur].extends
        return list(reversed(out))  # root first, so children override

    for name in specs:
        layers = chain(name)
        if layers is None:
            continue
        merged: dict = {}
        for layer in layers:
            merged.update({k: v for k, v in layer.model_dump(exclude={"extends"}).items() if v is not None})
        missing = [k for k in ("font", "size", "ink") if k not in merged]
        if missing:
            issues.append(Issue(f"styles.{name}", f"missing {missing} (directly or via 'extends')"))
            continue
        font = (base / merged.pop("font")).resolve()
        if not inside(font, base, fonts_dir()):
            issues.append(Issue(f"styles.{name}", f"font {font.name!r} is outside the manifest's folder and fonts/"))
            continue
        if not font.is_file():
            issues.append(Issue(f"styles.{name}", f"font file not found: {font}"))
            continue
        transform = tuple(merged.pop("transform", ()))
        for t in transform:
            if t not in TRANSFORMS:
                issues.append(Issue(f"styles.{name}", f"unknown transform {t!r}; known: {sorted(TRANSFORMS)}"))
        fit = merged.pop("fit", None)
        resolved[name] = ResolvedStyle(
            name=name,
            font=font,
            transform=transform,
            fit=FitSpec.model_validate(fit) if fit else FitSpec(),
            **merged,
        )
    return resolved


def _resolve_comb(manifest: Manifest, geom: CombGeometry) -> CombRow:
    if geom.grid is not None:
        grid = manifest.grids.get(geom.grid)
        if grid is None:
            raise ValueError(f"unknown grid {geom.grid!r}")
        if geom.page is not None and geom.page != grid.page:
            raise ValueError(f"page {geom.page} contradicts grid {geom.grid!r} on page {grid.page}")
        edges = grid.edges()
        if geom.count is not None:
            if geom.count > len(edges) - 1:
                raise ValueError(f"count {geom.count} > {len(edges) - 1} cells in grid {geom.grid!r}")
            edges = edges[: geom.count + 1]
        page, cell_h = grid.page, geom.cell_h or grid.cell_h
    else:
        edges = geom.edges() or []
        if geom.cell_h is None:
            raise ValueError("comb without a grid must set cell_h")
        assert geom.page is not None
        page, cell_h = geom.page, geom.cell_h
    if any(b <= a for a, b in zip(edges, edges[1:])):
        raise ValueError(f"divider positions must increase strictly: {edges}")
    return CombRow(page=page, cells=tuple((a, geom.y, b - a, cell_h) for a, b in zip(edges, edges[1:])))


def _format_fields(fmt: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(fmt) if name}


def _combs_of(spec: FieldSpec) -> list[tuple[str, CombGeometry]]:
    if isinstance(spec, CompositeField):
        return [(f".parts.{k}", g) for k, g in spec.parts.items()]
    if isinstance(spec, CombField):
        return [("", spec), *((f".continuation.{i}", g) for i, g in enumerate(spec.continuation))]
    if isinstance(spec, CombGeometry):
        return [("", spec)]
    return []


def _pages_of(spec: FieldSpec) -> list[int]:
    if isinstance(spec, RadioField):
        return [o.page for o in spec.options.values()]
    if isinstance(spec, CompositeField):
        return [g.page for g in spec.parts.values() if g.page is not None]
    if isinstance(spec, CombField):
        return [g.page for g in [spec, *spec.continuation] if g.page is not None]
    page = getattr(spec, "page", None)
    return [page] if page is not None else []


__all__ = ["CombRow", "CompiledTemplate", "ResolvedStyle", "load_template", "compile_manifest"]
