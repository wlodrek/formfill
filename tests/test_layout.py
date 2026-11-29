"""Layout Engine unit tests — pure typography, no PDF rendering involved."""

from __future__ import annotations

import pytest

from formfill.errors import DataError
from formfill.layout.engine import build_render_plan
from formfill.layout.fonts import load_font
from formfill.manifest.compiler import load_template
from tests.conftest import FONT

CELL = {"page": 1, "x0": 100.0, "pitch": 16.0, "count": 3, "y": 500.0, "cell_h": 10.8}
font = load_font(FONT)


def plan_for(make_manifest, fields, data, **kw):
    return build_render_plan(load_template(make_manifest(fields, **kw)), data)


def test_comb_glyph_is_centred_and_capitals_are_vertically_centred(make_manifest):
    plan = plan_for(make_manifest, {"f": {"type": "comb", "bind": "v", **CELL}}, {"v": "w"})
    (run,) = plan.runs
    assert run.text == "W"  # style transform: upper
    assert run.x + run.advance / 2 == pytest.approx(108.0, abs=1e-3)
    assert run.baseline == pytest.approx(500.0 + (10.8 - font.cap_height(8.5)) / 2, abs=1e-3)


def test_space_leaves_an_empty_cell_and_right_alignment(make_manifest):
    fields = {"a": {"type": "comb", "bind": "a", **CELL}, "b": {"type": "comb", "bind": "b", "align": "right", **CELL}}
    plan = plan_for(make_manifest, fields, {"a": "A B", "b": "7"})
    centres = {(r.field_id, r.text): round(r.x + r.advance / 2, 3) for r in plan.runs}
    assert centres == {("a", "A"): 108.0, ("a", "B"): 140.0, ("b", "7"): 140.0}


def test_comb_overflow_is_an_error_unless_truncation_is_explicit(make_manifest):
    with pytest.raises(DataError, match="4 characters do not fit 3 cells"):
        plan_for(make_manifest, {"f": {"type": "comb", "bind": "v", **CELL}}, {"v": "ABCD"})
    plan = plan_for(make_manifest, {"f": {"type": "comb", "bind": "v", "on_overflow": "truncate", **CELL}}, {"v": "ABCD"})
    assert [r.text for r in plan.runs] == ["A", "B", "C"]


def test_composite_splits_one_canonical_value_into_combs(make_manifest):
    part = {k: v for k, v in CELL.items()}
    fields = {"d": {"type": "composite", "bind": "d", "pattern": r"^(?<y>\d{2})-(?<m>\d{2})$",
                    "parts": {"y": {**part, "count": 2}, "m": {**part, "x0": 200.0, "count": 2}}}}
    plan = plan_for(make_manifest, fields, {"d": "27-05"})
    assert [(r.field_id, r.text) for r in plan.runs] == [("d.y", "2"), ("d.y", "7"), ("d.m", "0"), ("d.m", "5")]
    with pytest.raises(DataError, match="does not match pattern"):
        plan_for(make_manifest, fields, {"d": "2027-05"})


def test_data_errors_are_collected_not_raised_one_by_one(make_manifest):
    fields = {
        "req": {"type": "comb", "bind": "missing", "required": True, **CELL},
        "enum": {"type": "comb", "bind": "sex", "enum": ["K", "M"], **CELL},
        "bool": {"type": "checkbox", "bind": "flag", "page": 1, "rect": [10, 10, 12, 12]},
    }
    with pytest.raises(DataError) as err:
        plan_for(make_manifest, fields, {"sex": "X", "flag": "yes"})
    assert {i.where for i in err.value.issues} == {"req", "enum", "bool"}


def test_blank_optional_values_draw_nothing(make_manifest):
    plan = plan_for(make_manifest, {"f": {"type": "comb", "bind": "a.b", **CELL}}, {"a": {"b": "  "}})
    assert plan.runs == []


def test_text_shrinks_to_fit_and_fails_below_min_size(make_manifest):
    fields = {"t": {"type": "text", "bind": "t", "page": 1, "rect": [50, 100, 120, 12]}}
    (run,) = plan_for(make_manifest, fields, {"t": "ODWIEDZINY RODZINNE"}).runs
    assert run.size < 10 and run.advance <= 120
    assert run.baseline == pytest.approx(100 + font.descent(run.size), abs=1e-3)
    with pytest.raises(DataError, match="box is 120.0 pt"):
        plan_for(make_manifest, fields, {"t": "BARDZO DŁUGI TEKST " * 4})


def test_text_pattern_and_format_reformat_iso_dates(make_manifest):
    fields = {"t": {"type": "text", "bind": "d", "page": 1, "rect": [50, 100, 200, 12], "align": "center",
                    "pattern": r"^(?<y>\d{4})-(?<m>\d{2})-(?<d>\d{2})$", "format": "{d}.{m}.{y}"}}
    (run,) = plan_for(make_manifest, fields, {"d": "2027-05-24"}).runs
    assert run.text == "24.05.2027"
    assert run.x + run.advance / 2 == pytest.approx(150, abs=1e-3)


def test_multiline_wraps_over_writing_lines(make_manifest):
    fields = {"m": {"type": "multiline", "bind": "m", "page": 1, "x0": 50, "x1": 200, "lines": [300, 287], "line_h": 12}}
    runs = plan_for(make_manifest, fields, {"m": "ODWIEDZINY RODZINNE ORAZ ZWIEDZANIE MIASTA"}).runs
    assert len(runs) == 2 and runs[0].baseline > runs[1].baseline
    assert all(r.advance <= 150 for r in runs)
    with pytest.raises(DataError, match="only 2 available"):
        plan_for(make_manifest, fields, {"m": "SŁOWO " * 60})


def test_checkbox_mark_is_centred_by_outline_and_shrunk_into_small_boxes(make_manifest):
    fields = {"big": {"type": "checkbox", "bind": "a", "page": 1, "rect": [55.93, 291.32, 22.38, 19.81]},
              "tiny": {"type": "checkbox", "bind": "b", "page": 1, "rect": [100, 100, 6, 6]},
              "off": {"type": "checkbox", "bind": "c", "page": 1, "rect": [10, 10, 9, 9]}}
    runs = {r.field_id: r for r in plan_for(make_manifest, fields, {"a": True, "b": True, "c": False}).runs}
    assert set(runs) == {"big", "tiny"}
    x0, y0, x1, y1 = runs["big"].ink_box
    assert ((x0 + x1) / 2, (y0 + y1) / 2) == pytest.approx((55.93 + 11.19, 291.32 + 9.905), abs=1e-3)
    tx0, ty0, tx1, ty1 = runs["tiny"].ink_box
    assert runs["tiny"].size < 11 and tx0 >= 100 and tx1 <= 106 and ty0 >= 100 and ty1 <= 106


def test_radio_marks_the_selected_option_only(make_manifest):
    fields = {"r": {"type": "radio", "bind": "kind", "options": {
        "a": {"page": 1, "rect": [10, 10, 12, 12]}, "b": {"page": 1, "rect": [40, 10, 12, 12]}}}}
    (run,) = plan_for(make_manifest, fields, {"kind": "b"}).runs
    assert run.target == (40, 10, 12, 12)
    with pytest.raises(DataError, match="not one of \\['a', 'b'\\]"):
        plan_for(make_manifest, fields, {"kind": "c"})


def test_characters_missing_from_the_font_are_rejected(make_manifest):
    with pytest.raises(DataError, match="not in font"):
        plan_for(make_manifest, {"f": {"type": "comb", "bind": "v", **CELL}}, {"v": "中"})


def test_layout_is_deterministic(wojewoda, synthetic):
    assert build_render_plan(wojewoda, synthetic) == build_render_plan(wojewoda, synthetic)


def test_non_object_data_is_rejected(wojewoda):
    with pytest.raises(DataError, match="JSON object"):
        build_render_plan(wojewoda, ["not", "a", "dict"])  # type: ignore[arg-type]


# --------------------------------------------------------------------------- two-row combs (Sprint 4.4)

ROW2 = {"page": 1, "x0": 100.0, "pitch": 16.0, "count": 3, "y": 480.0, "cell_h": 10.8}


@pytest.mark.parametrize("text, sizes, rows", [
    ("ŚLĄSKA-ŻÓŁTOWSKA", [10, 20], ["ŚLĄSKA-", "ŻÓŁTOWSKA"]),          # after a hyphen, the hyphen stays above
    ("KĘDZIERZYN-KOŹLE ZACHODNI", [20, 20], ["KĘDZIERZYN-KOŹLE", "ZACHODNI"]),  # at a space, not written
    ("KOWALSKA", [20, 20], ["KOWALSKA", ""]),
    ("A" * 25, [20, 20], ["A" * 20, "A" * 5]),                         # one long word is cut at the last cell
    ("MARIA JOLANTA KONSTANCJA ALEKSANDRA", [20, 20], ["MARIA JOLANTA KONSTA", "NCJA ALEKSANDRA"]),  # rest must fit
    ("A" * 41, [20, 20], None),
])
def test_wrap_cells_keeps_words_whole_when_the_rest_still_fits(text, sizes, rows):
    from formfill.layout.engine import wrap_cells

    assert wrap_cells(text, sizes) == rows


def test_comb_continues_into_its_second_row(make_manifest):
    field = {"f": {"type": "comb", "bind": "v", **CELL, "continuation": [ROW2]}}
    plan = plan_for(make_manifest, field, {"v": "ab cd"})
    assert [(r.text, r.baseline < 490, r.field_id) for r in plan.runs] == [
        ("A", False, "f"), ("B", False, "f"), ("C", True, "f.continuation.0"), ("D", True, "f.continuation.0")]
    with pytest.raises(DataError) as err:
        plan_for(make_manifest, field, {"v": "abcdefg"})
    assert "7 characters do not fit 6 cells" in str(err.value)


def test_continuation_rows_are_filled_from_the_left_only(make_manifest):
    from formfill.errors import ManifestError

    with pytest.raises(ManifestError, match="continuation"):
        load_template(make_manifest({"f": {"type": "comb", "bind": "v", "align": "right", **CELL,
                                           "continuation": [ROW2]}}))


# --------------------------------------------------------------------------- line by line (Sprint 4.6)

ML = {"m": {"type": "multiline", "bind": "m", "page": 1, "x0": 50, "x1": 400, "lines": [300, 287, 274], "line_h": 12}}


def test_multiline_keeps_the_users_line_breaks_and_blank_lines(make_manifest):
    runs = plan_for(make_manifest, ML, {"m": "wizyta rodzinna\n\nzwiedzanie gdańska"}).runs
    assert [(r.text, r.field_id) for r in runs] == [("WIZYTA RODZINNA", "m.line.0"), ("ZWIEDZANIE GDAŃSKA", "m.line.2")]
    with pytest.raises(DataError, match="only 3 available"):
        plan_for(make_manifest, ML, {"m": "a\nb\nc\nd"})


def test_line_breaks_become_spaces_outside_multiline_fields(make_manifest):
    fields = {"c": {"type": "comb", "bind": "c", "page": 1, "x0": 100.0, "pitch": 16.0, "count": 5, "y": 500.0,
                    "cell_h": 10.8},
              "t": {"type": "text", "bind": "t", "page": 1, "rect": [50, 400, 300, 12]}}
    runs = plan_for(make_manifest, fields, {"c": "a\nb", "t": "Gdańsk\r\nul. Długa"}).runs
    assert [r.text for r in runs if r.field_id == "c"] == ["A", "B"] and runs[-1].text == "GDAŃSK UL. DŁUGA"
