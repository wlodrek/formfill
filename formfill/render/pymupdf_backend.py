"""PyMuPDF overlay backend (AGPL-3.0 dependency, isolated behind ``RenderBackend``).

Text is appended to the original page content streams, so everything already in the PDF
(vector art, annotations, metadata, AcroForm fields) is preserved. Fonts are embedded and subset.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

from formfill.errors import BackendError
from formfill.layout.plan import RenderPlan

MAX_PREVIEW_PIXELS = 40_000_000  # one preview image (~120 MB as RGB in memory); A0 at 144 dpi is 32 M


def _rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


class PyMuPDFBackend:
    name = "pymupdf"

    def render(self, template_pdf: Path, plan: RenderPlan, output_pdf: Path) -> None:
        doc = pymupdf.open(template_pdf)
        try:
            aliases: dict[str, str] = {}
            registered: set[tuple[int, str]] = set()
            # Resource names already on the pages (a PDF FormFill filled before carries 'ff0'): reusing one
            # would draw new text with that old, subset font - missing glyphs come out as blanks.
            taken = {f[4] for page in doc for f in page.get_fonts()}
            for run in plan.runs:
                if run.page > doc.page_count:
                    raise BackendError(f"plan targets page {run.page}, PDF has {doc.page_count}")
                page = doc[run.page - 1]
                if page.rotation:
                    raise BackendError(f"page {run.page} is rotated {page.rotation}°; not supported yet")
                if run.font not in aliases:
                    n = len(aliases)
                    while f"ff{n}" in taken:
                        n += 1
                    aliases[run.font] = f"ff{n}"
                    taken.add(aliases[run.font])
                alias = aliases[run.font]
                if (run.page, alias) not in registered:
                    page.insert_font(fontname=alias, fontfile=run.font)
                    registered.add((run.page, alias))
                # PDF user space (origin bottom-left) -> MuPDF page space (origin top-left, CropBox-relative)
                origin = pymupdf.Point(run.x, run.baseline) * page.transformation_matrix
                page.insert_text(origin, run.text, fontname=alias, fontsize=run.size, color=_rgb(run.ink))
            doc.subset_fonts()
            output_pdf.parent.mkdir(parents=True, exist_ok=True)
            doc.save(output_pdf, garbage=3, deflate=True)
        finally:
            doc.close()

    def rasterize(self, pdf: Path, out_dir: Path, dpi: int = 144, pages: list[int] | None = None) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        with pymupdf.open(pdf) as doc:
            for number in pages or range(1, doc.page_count + 1):
                target = out_dir / f"page_{number}.png"
                page = doc[number - 1]
                # a page may declare any size (200 x 200 inches is valid): the image stays under MAX_PREVIEW_PIXELS
                fits = int(72 * (MAX_PREVIEW_PIXELS / max(page.rect.width * page.rect.height, 1.0)) ** 0.5)
                page.get_pixmap(dpi=max(1, min(dpi, fits))).save(target)
                written.append(target)
        return written
