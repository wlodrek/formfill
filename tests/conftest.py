from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from formfill.manifest.compiler import CompiledTemplate, load_template

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "fonts" / "DejaVuSans-Bold.ttf"
WOJEWODA = ROOT / "templates" / "pl.wojewoda.zaproszenie"


@pytest.fixture(scope="session")
def wojewoda() -> CompiledTemplate:
    return load_template(WOJEWODA / "manifest.json")


@pytest.fixture(scope="session")
def synthetic() -> dict[str, Any]:
    return json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))


@pytest.fixture
def make_manifest(tmp_path: Path):
    """Write a minimal one-page template + manifest; returns the manifest path."""

    def _make(fields: dict, grids: dict | None = None, styles: dict | None = None, **template_overrides) -> Path:
        pdf = tmp_path / "blank.pdf"
        if not pdf.exists():
            doc = pymupdf.open()
            doc.new_page(width=595.276, height=841.89)
            doc.save(pdf)
            doc.close()
        try:
            font = os.path.relpath(FONT, tmp_path)
        except ValueError:  # Windows CI: the temp folder (C:) and the checkout (D:) are on different drives
            font = Path(FONT).as_posix()
        manifest = {
            "manifest_version": "1.0",
            "template": {
                "id": "test.blank",
                "title": "Blank test page",
                "locale": "pl-PL",
                "kind": "static_vector",
                "source": {"file": "blank.pdf", "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(), "pages": 1},
                **template_overrides,
            },
            "styles": styles
            or {
                "comb": {"font": font, "size": 8.5, "ink": "#0F3786", "transform": ["upper"], "valign": "center"},
                "free": {"extends": "comb", "size": 10, "valign": "bottom", "fit": {"mode": "shrink", "min_size": 6}},
                "mark": {"extends": "comb", "size": 11, "glyph": "X"},
            },
            "defaults": {"comb": "comb", "composite": "comb", "text": "free", "multiline": "free",
                         "checkbox": "mark", "radio": "mark"},
            "grids": grids or {},
            "fields": fields,
        }
        path = tmp_path / "manifest.json"
        path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        return path

    return _make
