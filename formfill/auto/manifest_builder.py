"""DetectedLayout + field labels -> manifest v1 (a plain dict, validated by the normal loader)."""

from __future__ import annotations

import statistics
from typing import Any

from formfill.binder.base import FieldLabel
from formfill.geometry.models import Candidate, CombSegment, DetectedLayout

INK = "#0F3786"
MAX_COMB_SIZE = 8.5
MAX_TEXT_SIZE = 10.0


def build_manifest(layout: DetectedLayout, labels: list[FieldLabel], font: str, title: str) -> dict[str, Any]:
    styles: dict[str, Any] = {
        "comb": {"font": font, "size": MAX_COMB_SIZE, "ink": INK, "transform": ["upper", "collapse_spaces"],
                 "valign": "center"},
        "free": {"font": font, "size": MAX_TEXT_SIZE, "ink": INK, "transform": ["collapse_spaces"],
                 "valign": "bottom", "fit": {"mode": "shrink", "min_size": 5.5}},
        "boxed": {"extends": "free", "valign": "center"},
        "mark": {"font": font, "size": 11.0, "ink": INK, "glyph": "X"},
    }

    def sized(base: str, size: float, default: float) -> str:
        if size >= default:
            return base
        name = f"{base}_{size:g}"
        styles.setdefault(name, {"extends": base, "size": size})
        return name

    by_id = {lab.id: lab for lab in labels}
    fields: dict[str, Any] = {}
    for cand in layout.candidates:
        lab = by_id.get(cand.id)
        if lab is None or not lab.fill:
            continue
        common = {"bind": lab.key, "label": cand.label or lab.description, "hint": lab.description}
        spec = _field(cand, common, sized)
        if spec is not None:
            fields[cand.id] = spec

    return {
        "manifest_version": "1.0",
        "template": {
            "id": f"auto.{layout.sha256[:12]}",
            "title": title,
            "locale": "und",
            "kind": "static_vector",
            "source": {"file": "template.pdf", "sha256": layout.sha256, "pages": layout.pages},
        },
        "styles": styles,
        "defaults": {"comb": "comb", "composite": "comb", "text": "free", "multiline": "free",
                     "checkbox": "mark", "radio": "mark"},
        "fields": fields,
    }


def _field(cand: Candidate, common: dict[str, Any], sized) -> dict[str, Any] | None:
    x0, y0, x1, y1 = cand.box
    if cand.kind == "checkbox":
        return {"type": "checkbox", **common, "page": cand.page, "rect": _rect(cand.box)}
    if cand.kind == "comb":
        assert cand.segments
        size = comb_font_size(cand.segments[0])
        style = sized("comb", size, MAX_COMB_SIZE)
        if len(cand.segments) == 1:
            return {"type": "comb", **common, "style": style, **_comb_geometry(cand.page, cand.segments[0])}
        names = [f"s{i}" for i in range(1, len(cand.segments) + 1)]
        pattern = r"^[\W_]*" + r"[\W_]*".join(
            f"(?<{n}>[^\\W_]{{{s.cells}}})" for n, s in zip(names, cand.segments)
        ) + r"[\W_]*$"
        return {"type": "composite", **common, "style": style, "pattern": pattern,
                "parts": {n: _comb_geometry(cand.page, s) for n, s in zip(names, cand.segments)}}
    if cand.kind == "text":
        size = round(min(MAX_TEXT_SIZE, (y1 - y0) / 1.25), 1)
        style = sized("boxed" if cand.framed else "free", size, MAX_TEXT_SIZE)
        return {"type": "text", **common, "style": style, "page": cand.page, "rect": _rect(cand.box)}
    if cand.kind == "multiline":
        assert cand.lines and cand.line_h
        size = round(min(MAX_TEXT_SIZE, cand.line_h / 1.25), 1)
        return {"type": "multiline", **common, "style": sized("free", size, MAX_TEXT_SIZE), "page": cand.page,
                "x0": round(x0, 2), "x1": round(x1, 2), "lines": cand.lines, "line_h": cand.line_h}
    return None


def comb_font_size(seg: CombSegment) -> float:
    """Largest size (<= 8.5 pt) whose capitals and diacritics stay inside the cell."""
    pitch = statistics.median(b - a for a, b in zip(seg.edges_x, seg.edges_x[1:]))
    return max(5.0, round(min(MAX_COMB_SIZE, 0.78 * seg.cell_h, 0.62 * pitch), 1))


def _comb_geometry(page: int, seg: CombSegment) -> dict[str, Any]:
    edges = seg.edges_x
    n = len(edges) - 1
    pitch = (edges[-1] - edges[0]) / n
    regular = max(abs(e - (edges[0] + i * pitch)) for i, e in enumerate(edges)) < 0.15
    xs: dict[str, Any] = {"x0": edges[0], "pitch": round(pitch, 4), "count": n} if regular else {"edges_x": edges}
    return {"page": page, **xs, "y": seg.y, "cell_h": seg.cell_h}


def _rect(box: tuple[float, float, float, float]) -> list[float]:
    x0, y0, x1, y1 = box
    return [round(x0, 2), round(y0, 2), round(x1 - x0, 2), round(y1 - y0, 2)]
