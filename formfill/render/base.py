"""RenderBackend contract. Backends are thin executors of a RenderPlan; all typography lives in layout."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from formfill.layout.plan import RenderPlan


class RenderBackend(Protocol):
    name: str

    def render(self, template_pdf: Path, plan: RenderPlan, output_pdf: Path) -> None:
        """Draw ``plan`` on top of the untouched ``template_pdf`` and write ``output_pdf``."""
        ...

    def rasterize(self, pdf: Path, out_dir: Path, dpi: int = 144, pages: list[int] | None = None) -> list[Path]:
        """Render pages to PNG for visual inspection; returns the written files."""
        ...


def get_backend(name: str = "pymupdf") -> RenderBackend:
    if name == "pymupdf":
        from formfill.render.pymupdf_backend import PyMuPDFBackend

        return PyMuPDFBackend()
    raise ValueError(f"unknown render backend {name!r}; available: ['pymupdf']")
