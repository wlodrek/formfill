"""End-to-end on the real wojewoda template with synthetic data: plan quality (Q1) and backend fidelity."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from formfill.cli import main
from formfill.layout.engine import build_render_plan, get_path
from formfill.render.pymupdf_backend import PyMuPDFBackend
from tests.conftest import WOJEWODA

INK_RGB = 0x0F3786


@pytest.fixture(scope="module")
def plan(wojewoda, synthetic):
    return build_render_plan(wojewoda, synthetic)


@pytest.fixture(scope="module")
def rendered(wojewoda, plan, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("out") / "filled.pdf"
    PyMuPDFBackend().render(wojewoda.template_pdf, plan, out)
    return out


def test_every_glyph_stays_inside_its_cell_or_box(plan):
    """Q1: outlines (including Polish diacritics above caps and ogonek below baseline) never leave the target."""
    for run in plan.runs:
        x, y, w, h = run.target
        ix0, iy0, ix1, iy1 = run.ink_box
        assert x <= ix0 and ix1 <= x + w, f"{run.field_id} {run.text!r} leaves its box horizontally"
        assert y <= iy0 and iy1 <= y + h, f"{run.field_id} {run.text!r} leaves its box vertically"


def test_every_provided_value_is_drawn(wojewoda, synthetic, plan):
    drawn = {r.field_id.split(".")[0] + "." + r.field_id.split(".")[1] for r in plan.runs}
    expected = {
        fid for fid, spec in wojewoda.manifest.fields.items()
        if get_path(synthetic, spec.bind) not in (None, "", False)
    }
    assert drawn == expected


def test_backend_places_glyphs_exactly_where_the_plan_says(plan, rendered):
    with pymupdf.open(rendered) as doc:
        drawn = []
        for page in doc:
            h = page.rect.height
            for block in page.get_text("rawdict")["blocks"]:
                for line in block.get("lines", []):
                    for span in line["spans"]:
                        if span["color"] == INK_RGB:
                            drawn.append((page.number + 1, span["origin"][0], h - span["origin"][1],
                                          "".join(c["c"] for c in span["chars"])))
    assert len(drawn) == len(plan.runs)
    for run in plan.runs:
        page, x, y, text = min(drawn, key=lambda d: (d[0] != run.page) * 1e9 + abs(d[1] - run.x) + abs(d[2] - run.baseline))
        assert (page, text) == (run.page, run.text)
        assert x == pytest.approx(run.x, abs=0.005) and y == pytest.approx(run.baseline, abs=0.005), run.field_id


def test_output_keeps_the_original_form_and_embeds_a_subset_font(wojewoda, rendered):
    with pymupdf.open(rendered) as doc, pymupdf.open(wojewoda.template_pdf) as blank:
        assert doc.page_count == blank.page_count == 8
        assert "DANE ZAPRASZAJĄCEGO" in doc[0].get_text()
        fonts = {f[3] for page in doc for f in page.get_fonts()}
        assert any("DejaVu Sans Bold" in name and "+" in name for name in fonts), fonts  # "ABCDEF+" = subset
        assert "ŚLĄSKA-ŻÓŁTOWSKA".replace("-", "") in "".join(
            ch for ch in doc[0].get_text() if ch.isalpha()
        ).replace(" ", "")


def test_cli_fill_success_and_data_error_exit_codes(tmp_path, capsys):
    manifest = str(WOJEWODA / "manifest.json")
    ok = main(["fill", "--manifest", manifest, "--data", str(WOJEWODA / "fixtures/synthetic.json"),
               "--output", str(tmp_path / "out.pdf"), "--plan", str(tmp_path / "plan.json")])
    assert ok == 0 and (tmp_path / "out.pdf").is_file() and (tmp_path / "plan.json").is_file()

    bad = tmp_path / "bad.json"
    bad.write_text('{"guest": {"sex": "X"}}', encoding="utf-8")
    assert main(["fill", "--manifest", manifest, "--data", str(bad), "--output", str(tmp_path / "x.pdf")]) == 1
    err = capsys.readouterr().err
    assert "required value is missing" in err and "'X' is not one of ['K', 'M']" in err
    assert not (tmp_path / "x.pdf").exists()


def test_multiline_fields_are_reported_line_by_line(tmp_path):
    """Each dotted line has its own box and text, so the UI edits them one by one; one long text still wraps."""
    from formfill.auto.pipeline import prepare, render
    from formfill.binder import HeuristicBinder

    prepared = prepare((WOJEWODA / "template.pdf").read_bytes(), HeuristicBinder())
    purpose = "ODWIEDZINY RODZINNE ORAZ WSPÓLNE ZWIEDZANIE ZABYTKÓW ZIELONEJ GÓRY I OKOLIC W OKRESIE WAKACYJNYM"
    result = render(prepared, {"visit.purpose": purpose, "inviter.financial_means": "umowa o pracę\n8500 zł"},
                    tmp_path / "out.pdf")
    fields = {f.key: f for f in result.fields}
    cel, means = fields["visit.purpose"], fields["inviter.financial_means"]
    assert len(cel.boxes) == len(cel.lines) == 6, "Cel pobytu has six dotted lines on paper"
    assert " ".join(x for x in cel.lines if x) == purpose and cel.lines[1] and not cel.lines[2]
    assert means.lines == ["UMOWA O PRACĘ", "8500 ZŁ"] and len(means.boxes) == 2
    assert fields["inviter.housing.other_place_description"].lines == ["", ""]
    assert fields["visit.purpose"].limits == {"lines": 6}


def test_inviter_kind_by_number_is_drawn_and_saved_as_the_option(tmp_path):
    from formfill.auto.pipeline import extract, prepare, render
    from formfill.binder import HeuristicBinder

    prepared = prepare((WOJEWODA / "template.pdf").read_bytes(), HeuristicBinder())
    values, _ = extract(prepared, "Osoba fizyczna / Osoba prawna: 2", HeuristicBinder())
    result = render(prepared, values, tmp_path / "out.pdf")
    kind = next(f for f in result.fields if f.key == "inviter.kind")
    assert kind.status == "filled" and kind.value == "osoba_prawna" and kind.limits["numbered"]
    assert "osoba_prawna" in result.profile()["fields"].values() and "2" not in result.profile()["fields"].values()
