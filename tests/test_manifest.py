from __future__ import annotations

import json
import shutil

import pytest

from formfill.errors import ManifestError, TemplateMismatchError
from formfill.manifest.compiler import load_template
from formfill.manifest.models import CombGeometry, CompositeField, Manifest
from tests.conftest import ROOT, WOJEWODA

COMB = {"type": "comb", "bind": "a", "page": 1, "x0": 100, "pitch": 16, "count": 3, "y": 500, "cell_h": 10}


def test_wojewoda_manifest_loads_and_matches_template(wojewoda):
    assert wojewoda.id == "pl.wojewoda.zaproszenie"
    # 50 + Załączniki 1..10 (Sprint 4.1) + date of filing (p1, p6), REGON, Możliwości majątkowe (Sprint 4.4)
    assert len(wojewoda.manifest.fields) == 64
    assert "application.place" not in {spec.bind for spec in wojewoda.manifest.fields.values()}, \
        "no field where the paper has no line or cells"
    assert wojewoda.verify_template() == wojewoda.template_pdf


def test_wojewoda_comb_cells_have_plausible_paper_geometry(wojewoda):
    wide = {("p6.data_podpisu", "dzien", 0)}  # printed so: the first 'dzień' cell by the signature is 21 pt wide
    for fid, spec in wojewoda.manifest.fields.items():
        if isinstance(spec, CompositeField):
            geoms = list(spec.parts.items())
        elif isinstance(spec, CombGeometry):
            geoms = [("", spec), *((f"continuation.{i}", g) for i, g in enumerate(getattr(spec, "continuation", [])))]
        else:
            continue
        for name, geom in geoms:
            for i, (x, y, w, h) in enumerate(wojewoda.comb_row(geom).cells):
                limit = 21.5 if (fid, name, i) in wide else 18.5  # the paper grid is irregular
                assert 12.5 < w < limit, f"{fid}.{name}[{i}]: cell width {w}"
                assert 9.5 < h < 11.5, f"{fid}.{name}[{i}]: cell height {h}"


def test_published_json_schema_is_in_sync_with_models():
    published = json.loads((ROOT / "formfill/manifest/schema/template_manifest.v1.json").read_text(encoding="utf-8"))
    assert published == Manifest.model_json_schema(by_alias=True), "regenerate the schema file"


def test_template_hash_mismatch_is_refused(wojewoda, tmp_path):
    tampered = tmp_path / "template.pdf"
    shutil.copy(wojewoda.template_pdf, tampered)
    with tampered.open("ab") as fh:
        fh.write(b"\n% edited\n")
    with pytest.raises(TemplateMismatchError, match="re-calibrate"):
        wojewoda.verify_template(tampered)


def test_missing_manifest_file_is_reported(tmp_path):
    with pytest.raises(ManifestError, match="not found"):
        load_template(tmp_path / "nope.json")


@pytest.mark.parametrize(
    "fields, grids, expected",
    [
        ({"f": {"type": "comb", "bind": "a", "grid": "nope", "y": 1}}, None, "unknown grid 'nope'"),
        ({"f": {**COMB, "edges_x": [1, 2]}}, None, "exactly one of"),
        ({"f": {**COMB, "style": "ghost"}}, None, "unknown style 'ghost'"),
        ({"f": {**COMB, "transform": ["shout"]}}, None, "unknown transform 'shout'"),
        ({"f": {**COMB, "page": 3}}, None, "page 3 > template pages"),
        ({"f": {"type": "comb", "bind": "a", "page": 1, "edges_x": [10, 30, 20], "y": 1, "cell_h": 10}}, None,
         "must increase"),
        ({"f": {"type": "comb", "bind": "a", "grid": "g", "count": 9, "y": 1}},
         {"g": {"page": 1, "x0": 0, "pitch": 16, "count": 4, "cell_h": 10}}, "count 9 > 4 cells"),
        ({"f": {"type": "composite", "bind": "d", "pattern": "^(?<a>\\d)(?<b>\\d)$",
                "parts": {"a": {k: v for k, v in COMB.items() if k not in ("type", "bind")}}}}, None,
         "pattern groups"),
        ({"f": {"type": "text", "bind": "t", "page": 1, "rect": [0, 0, 10, 10], "pattern": "^(?<d>\\d+)$",
                "format": "{d}.{m}"}}, None, "format uses \\['m'\\]"),
        ({"f": {"type": "text", "bind": "t", "page": 1, "rect": [0, 0, -5, 10]}}, None, "must be positive"),
    ],
)
def test_broken_manifests_are_rejected_with_precise_messages(make_manifest, fields, grids, expected):
    with pytest.raises(ManifestError, match=expected):
        load_template(make_manifest(fields, grids))


def test_style_inheritance_cycle_and_bad_ink(make_manifest):
    styles = {
        "a": {"extends": "b", "font": "x.ttf", "size": 8, "ink": "#000000"},
        "b": {"extends": "a"},
        "comb": {"font": "x.ttf", "size": 8, "ink": "#000000"},
    }
    with pytest.raises(ManifestError) as err:
        load_template(make_manifest({"f": COMB}, styles=styles))
    text = str(err.value)
    assert "inheritance cycle" in text and "font file not found" in text


def test_all_issues_are_reported_at_once(make_manifest):
    fields = {"f1": {**COMB, "style": "ghost"}, "f2": {"type": "comb", "bind": "a", "grid": "nope", "y": 1}}
    with pytest.raises(ManifestError) as err:
        load_template(make_manifest(fields))
    assert len(err.value.issues) == 2


def test_example_data_file_is_synthetic():
    data = (ROOT / "data" / "input_data.json").read_text(encoding="utf-8")
    assert data == (WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8")
    assert "SYNTHETIC" in data


# --------------------------------------------------------------------------- Sprint 4.4: the whole sheet is covered

NOT_FIELDS = {  # what the geometry detector finds on pages 1-6 that is not a place to write
    "p1_02", "p1_03", "p1_04", "p1_05",  # edges and lines of the 'Przed wypełnieniem wniosku…' instruction frame
    "p4_02",                             # the rule under the 'Załączniki do wniosku' heading
    "p4_15", "p4_16",                    # dots of the English / French translation of 'Zapraszam … od … do …'
    "p5_01",                             # a line of the printed instructions
    "p6_02",                             # the handwritten signature line '(podpis)'
}


def test_curated_manifest_covers_every_place_to_write_on_the_sheet(wojewoda):
    """Pages 1-6 are filled by the applicant: every detected cell row, line or box is a manifest field.
    Page 7 ('C. Adnotacje urzędowe') belongs to the office and stays without fields on purpose."""
    from formfill.auto.pipeline import field_boxes
    from formfill.geometry.detector import detect_layout

    covered = [(page, box) for boxes in field_boxes(wojewoda).values() for page, box in boxes]

    def overlap(a, b):
        w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        return w * h if w > 0 and h > 0 else 0.0

    def area(b):
        return (b[2] - b[0]) * (b[3] - b[1])

    missing = [c.id for c in detect_layout(wojewoda.template_pdf).candidates
               if c.page <= 6 and c.id not in NOT_FIELDS
               and not any(p == c.page and overlap(c.box, b) > 0.3 * min(area(c.box), area(b)) for p, b in covered)]
    assert missing == []
    office = [fid for fid, boxes in field_boxes(wojewoda).items() for page, _ in boxes if page >= 7]
    assert office == [], "nothing is drawn into the office's part of the form"


def test_new_wojewoda_fields_bind_and_map(wojewoda):
    from formfill.binder.fields import describe_fields, form_context

    fields = {f.key: f for f in describe_fields(wojewoda)}
    assert fields["application.date"].field_ids == ["p1.data_zlozenia", "p6.data_podpisu"], "one date, two places"
    assert fields["inviter.surname"].max_chars == 40 and fields["guest.surname"].max_chars == 40
    ctx = form_context(list(fields.values()))
    assert {k: ctx.concept(k).concept for k in ("application.date", "inviter.regon", "inviter.financial_means")} == {
        "application.date": "visit.application_date", "inviter.regon": "person.regon",
        "inviter.financial_means": "person.financial_means"}


def test_manifest_is_reproduced_by_its_generator(tmp_path):
    """tools/build_wojewoda_manifest.py is the source of truth: edits go there, not into the JSON."""
    import subprocess
    import sys

    target = tmp_path / "templates" / "pl.wojewoda.zaproszenie"
    target.mkdir(parents=True)
    shutil.copy(WOJEWODA / "template.pdf", target / "template.pdf")
    subprocess.run([sys.executable, str(ROOT / "tools" / "build_wojewoda_manifest.py"), str(tmp_path)],
                   check=True, capture_output=True)
    assert (target / "manifest.json").read_text(encoding="utf-8") == (WOJEWODA / "manifest.json").read_text(encoding="utf-8")
