#!/usr/bin/env python3
"""Parity report: engine RenderPlan vs. a reference PDF produced by another renderer (legacy Swift).

For every glyph run in the plan, the nearest reference glyph(s) with the same text on the same page
are matched, and the horizontal centre shift (dx) and baseline shift (dy) are reported per field.
Glyph *centres* are compared (not left edges) because the two renderers use different fonts.

    python tools/parity_check.py --plan engine.plan.json --reference swift.pdf [--ink 0f3786]

The reference ink colour selects the overlay glyphs and ignores the form's own printed text.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pymupdf

MATCH_RADIUS = 30.0  # pt; farther candidates are treated as "not drawn by the reference"


@dataclass
class RefGlyph:
    page: int
    text: str
    cx: float
    baseline: float
    used: bool = False


def reference_runs(pdf: Path, ink: int) -> tuple[list[RefGlyph], list[RefGlyph]]:
    """Return (single characters, whole spans) drawn in ``ink`` colour, in PDF coordinates."""
    chars: list[RefGlyph] = []
    spans: list[RefGlyph] = []
    with pymupdf.open(pdf) as doc:
        for page in doc:
            height = page.rect.height
            for block in page.get_text("rawdict")["blocks"]:
                for line in block.get("lines", []):
                    for span in line["spans"]:
                        if span["color"] != ink:
                            continue
                        glyphs = [c for c in span["chars"] if c["c"].strip()]
                        if not glyphs:
                            continue
                        text = "".join(c["c"] for c in span["chars"]).strip()
                        base = height - span["origin"][1]
                        x0, x1 = glyphs[0]["bbox"][0], glyphs[-1]["bbox"][2]
                        target = chars if len(text) == 1 else spans
                        target.append(RefGlyph(page.number + 1, text, (x0 + x1) / 2, base))
    return chars, spans


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--reference", type=Path, required=True)
    ap.add_argument("--ink", default="0f3786", help="reference overlay colour, hex RRGGBB")
    args = ap.parse_args()

    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    ref_chars, ref_spans = reference_runs(args.reference, int(args.ink, 16))

    per_field: dict[str, list[tuple[float, float]]] = defaultdict(list)
    unmatched: list[str] = []
    for run in plan["runs"]:
        pool = ref_chars if len(run["text"]) == 1 else ref_spans
        cx, base = run["x"] + run["advance"] / 2, run["baseline"]
        candidates = [g for g in pool if not g.used and g.page == run["page"] and g.text == run["text"]]
        best = min(candidates, key=lambda g: abs(g.cx - cx) + abs(g.baseline - base), default=None)
        if best is None or abs(best.cx - cx) + abs(best.baseline - base) > MATCH_RADIUS:
            unmatched.append(f"p{run['page']} {run['field_id']}: {run['text']!r}")
            continue
        best.used = True
        per_field[".".join(run["field_id"].split(".")[:2])].append(
            (cx - best.cx, base - best.baseline)
        )

    print(f"{'field':32s} {'n':>3s} {'dx mean':>8s} {'|dx| max':>8s} {'dy mean':>8s} {'dy min..max':>14s}")
    all_dx: list[float] = []
    for field, pairs in per_field.items():
        dxs, dys = [p[0] for p in pairs], [p[1] for p in pairs]
        all_dx += dxs
        print(f"{field:32s} {len(pairs):3d} {statistics.mean(dxs):8.2f} {max(map(abs, dxs)):8.2f} "
              f"{statistics.mean(dys):8.2f} {min(dys):6.2f}..{max(dys):6.2f}")
    print(f"\nmatched glyph runs: {sum(map(len, per_field.values()))}, "
          f"|dx| median {statistics.median(map(abs, all_dx)):.2f} pt, max {max(map(abs, all_dx)):.2f} pt")
    print(f"engine runs with no reference counterpart ({len(unmatched)}):")
    for u in unmatched:
        print(f"  + {u}")
    leftovers = [g for g in ref_chars + ref_spans if not g.used]
    print(f"reference runs not reproduced ({len(leftovers)}):")
    for g in leftovers:
        print(f"  - p{g.page} {g.text!r} at x={g.cx:.1f} baseline={g.baseline:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
