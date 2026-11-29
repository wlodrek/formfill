"""Geometry Extractor: synthetic forms drawn in many styles + reproduction of the hand-made manifest."""

from __future__ import annotations

from pathlib import Path

import pytest

from formfill.geometry import build_transcript, detect_layout
from formfill.manifest.models import CombGeometry, CompositeField
from tests.forms import make_generic_form


@pytest.fixture(scope="module")
def generic(tmp_path_factory) -> Path:
    return make_generic_form(tmp_path_factory.mktemp("forms") / "generic.pdf")


@pytest.fixture(scope="module")
def layout(generic):
    return detect_layout(generic)


def by_label(layout, text: str):
    hits = [c for c in layout.candidates if text in c.label]
    assert hits, f"no candidate labelled {text!r}: {[c.label for c in layout.candidates]}"
    return hits[0]


def test_every_field_style_is_found_with_its_label(layout):
    kinds = {c.label.split(" /")[0]: c.kind for c in layout.candidates}
    assert kinds == {
        "1. Surname": "comb", "2. First name": "comb", "3. Date of birth": "comb", "4. Postal code": "comb",
        "Female": "checkbox", "Male": "checkbox", "6. Address": "text", "7. E-mail": "text",
        "8. Remarks": "multiline", "9. Card number (office use only)": "text",
    }


def test_closed_box_comb_cells_and_pitch(layout):
    surname = by_label(layout, "Surname")
    (seg,) = surname.segments
    assert seg.cells == 15
    assert seg.edges_x[0] == pytest.approx(200, abs=0.5) and seg.edges_x[-1] == pytest.approx(470, abs=0.5)
    assert seg.cell_h == pytest.approx(18, abs=0.5)


def test_open_comb_of_ticks_on_a_base_line(layout):
    (seg,) = by_label(layout, "First name").segments
    assert seg.cells == 12 and seg.edges_x[1] - seg.edges_x[0] == pytest.approx(17, abs=0.2)


def test_separately_drawn_date_blocks_merge_into_one_composite(layout):
    dob = by_label(layout, "Date of birth")
    assert [s.cells for s in dob.segments] == [2, 2, 4]
    assert dob.separators == [".", "."]
    assert "dd" in dob.hint_below and "yyyy" in dob.hint_below


def test_printed_dash_inside_a_cell_splits_the_postal_code(layout):
    zip_code = by_label(layout, "Postal code")
    assert [s.cells for s in zip_code.segments] == [2, 3] and zip_code.separators == ["-"]


def test_checkbox_labels_come_from_the_right(layout):
    female, male = by_label(layout, "Female"), by_label(layout, "Male")
    assert female.box[0] < male.box[0]
    assert female.box[2] - female.box[0] == pytest.approx(10, abs=0.5)


def test_writing_lines_get_a_writable_box_above_them(layout):
    address = by_label(layout, "Address")
    assert address.box[0] > 100, "the printed label on the underscore line is not writable"
    assert 7 <= address.box[3] - address.box[1] <= 14
    remarks = by_label(layout, "Remarks")
    assert len(remarks.lines) == 3 and remarks.line_h == pytest.approx(14, abs=0.6)
    card = by_label(layout, "Card number")
    assert card.framed and card.box[0] == pytest.approx(251.5, abs=0.6)


def test_transcript_places_fields_next_to_their_labels(layout):
    lines = build_transcript(layout).splitlines()
    assert any(ln.startswith("1. Surname") and "[[p1_" in ln and "comb 15 cells" in ln for ln in lines)
    assert any("comb 2/2/4 cells" in ln and "'.'" in ln for ln in lines)


def test_detection_reproduces_the_hand_calibrated_wojewoda_manifest(wojewoda):
    """Stage-2 DoD from the RFC: automatic geometry within 0.5 pt of the curated manifest."""
    layout = detect_layout(wojewoda.template_pdf)
    segments = [(c.page, s) for c in layout.candidates if c.kind == "comb" for s in c.segments]
    worst = 0.0
    for fid, spec in wojewoda.manifest.fields.items():
        geoms = list(spec.parts.values()) if isinstance(spec, CompositeField) else (
            [spec] if isinstance(spec, CombGeometry) else [])
        for geom in geoms:
            row = wojewoda.comb_row(geom)
            edges = [c[0] for c in row.cells] + [row.cells[-1][0] + row.cells[-1][2]]
            match = [s for page, s in segments if page == row.page and abs(s.y - row.cells[0][1]) < 0.3
                     and abs(s.edges_x[0] - edges[0]) < 1 and len(s.edges_x) >= len(edges)]
            assert match, f"{fid} not detected"
            worst = max(worst, max(abs(a - b) for a, b in zip(edges, match[0].edges_x)))
    assert worst <= 0.5
    checkboxes = [c for c in layout.candidates if c.kind == "checkbox" and c.page <= 4]
    assert len(checkboxes) == 4
