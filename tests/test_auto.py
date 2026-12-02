"""End-to-end automatic filling: new form -> cache -> instant refill; curated templates win."""

from __future__ import annotations

import shutil
from collections import Counter
from pathlib import Path

import pymupdf
import pytest

from formfill.auto import TemplateRegistry, auto_fill
from formfill.auto.pipeline import prepare
from formfill.binder import HeuristicBinder
from formfill.cli import main
from formfill.errors import DataError, Issue
from formfill.layout.engine import build_render_plan, layout_lenient
from tests.conftest import ROOT, WOJEWODA
from tests.forms import make_generic_form

DATA = """Surname: Wiśniewska
First name: Zofia
Date of birth: 1990-05-07
Postal code: 00-950
[x] Female
Address: ul. Długa 5, Warszawa
Remarks: Proszę o dostęp do czytelni."""


@pytest.fixture
def registry(tmp_path) -> TemplateRegistry:
    """Isolated registry: one curated template (wojewoda) and an empty cache."""
    templates = tmp_path / "templates"
    shutil.copytree(WOJEWODA, templates / WOJEWODA.name)
    manifest = templates / WOJEWODA.name / "manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("../../fonts/", f"{ROOT.as_posix()}/fonts/"), encoding="utf-8")
    return TemplateRegistry(templates_dir=templates)


def overlay_text(pdf: Path) -> str:
    with pymupdf.open(pdf) as doc:
        return " ".join(
            "".join(c["c"] for c in span["chars"])
            for page in doc for block in page.get_text("rawdict")["blocks"]
            for line in block.get("lines", []) for span in line["spans"] if span["color"] == 0x0F3786
        )


def test_new_form_is_detected_filled_and_cached(tmp_path, registry, monkeypatch):
    blank = make_generic_form(tmp_path / "library.pdf")
    first = auto_fill(blank, DATA, tmp_path / "out1.pdf", HeuristicBinder(), registry=registry)
    assert first.prepared.source == "new"
    filled = {f.key: f.value for f in first.fields if f.status == "filled"}
    assert filled == {"surname": "Wiśniewska", "first_name": "Zofia", "date_of_birth": "07.05.1990",
                      "postal_code": "00-950", "female": True, "address": "ul. Długa 5, Warszawa",
                      "remarks": "Proszę o dostęp do czytelni."}
    drawn = overlay_text(tmp_path / "out1.pdf")
    for expected in ("W I Ś N I E W S K A".split(), ["Proszę o dostęp do czytelni."], ["X"]):
        for token in expected:
            assert token in drawn
    sha_dir = next(registry.cache_dir.iterdir())
    assert {p.name for p in sha_dir.iterdir()} == {"template.pdf", "manifest.json", "meta.json", "detection.json", "labels.json",
                                                  "prefilled.json"}

    def boom(*_a, **_k):
        raise AssertionError("a cached form must not be detected again")

    monkeypatch.setattr("formfill.auto.pipeline.detect_layout", boom)
    second = auto_fill(blank.read_bytes(), "Surname: Nowak", tmp_path / "out2.pdf", HeuristicBinder(), registry=registry)
    assert second.prepared.source == "cache" and {f.key: f.value for f in second.fields if f.status == "filled"} == {
        "surname": "Nowak"}


def test_known_curated_form_uses_the_hand_made_manifest(tmp_path, registry):
    data = "Nazwisko lub firma: Kowalska\nImię: Anna\nPłeć: K\nData urodzenia: 07.03.1981"
    result = auto_fill(WOJEWODA / "template.pdf", data, tmp_path / "w.pdf", HeuristicBinder(), registry=registry)
    assert result.prepared.source == "curated"
    filled = {f.key: f.value for f in result.fields if f.status == "filled"}
    assert filled["inviter.surname"] == "Kowalska" and filled["inviter.birth_date"] == "1981-03-07"
    assert filled["guest.sex"] == "K"
    assert not registry.cache_dir.exists() or not any(registry.cache_dir.iterdir()), "curated forms are not cached"


def test_bad_values_are_reported_per_field_and_never_half_drawn(tmp_path, registry):
    blank = make_generic_form(tmp_path / "library.pdf")
    data = "Surname: " + "X" * 30 + "\nPostal code: 123\nFirst name: Jan"
    result = auto_fill(blank, data, tmp_path / "out.pdf", HeuristicBinder(), registry=registry)
    status = {f.key: f.status for f in result.fields}
    assert status["surname"] == "error" and status["postal_code"] == "error"
    assert status["first_name"] == "filled"
    assert "J" in overlay_text(tmp_path / "out.pdf") and "X" not in overlay_text(tmp_path / "out.pdf")


def test_lenient_layout_keeps_other_fields_strict_layout_raises(wojewoda, synthetic):
    data = {**synthetic, "guest": {**synthetic["guest"], "sex": "X"}}
    plan, issues = layout_lenient(wojewoda, data)
    assert issues == [Issue("p3.plec", "'X' is not one of ['K', 'M']")]
    assert not any(r.field_id == "p3.plec" for r in plan.runs) and len(plan.runs) > 200
    with pytest.raises(DataError):
        build_render_plan(wojewoda, data)


def test_cli_auto_end_to_end(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FORMFILL_HOME", str(tmp_path))
    shutil.copytree(ROOT / "fonts", tmp_path / "fonts")
    blank = make_generic_form(tmp_path / "library.pdf")
    code = main(["auto", str(blank), "--text", DATA, "--output", str(tmp_path / "out.pdf"), "--binder", "heuristic",
                 "--report", str(tmp_path / "report.json")])
    out = capsys.readouterr().out
    assert code == 0 and "new form, manifest cached" in out and "filled 7/" in out
    assert (tmp_path / "out.pdf").is_file() and (tmp_path / "report.json").is_file()
    assert list((tmp_path / "templates" / "cache").iterdir())


# --------------------------------------------------------------------------- Sprint 4.1b: completing a filled PDF


def test_a_filled_pdf_is_completed_not_overprinted(registry, tmp_path):
    """Upload a form someone already filled: its values are kept, only empty fields get the new data."""
    from formfill.auto.pipeline import extract, prepare, render

    filled = tmp_path / "filled.pdf"
    assert main(["fill", "--manifest", str(WOJEWODA / "manifest.json"),
                 "--data", str(WOJEWODA / "fixtures" / "synthetic.json"), "--output", str(filled)]) == 0
    prepared = prepare(filled.read_bytes(), HeuristicBinder(), registry)
    assert prepared.source == "new" and len(prepared.prefilled) >= 40
    assert "ŚLĄSKA-ŻÓŁTOWSKA-WIERZBICKA" in prepared.prefilled.values(), "both rows of the long surname, joined"
    assert all(f.key not in prepared.prefilled for f in prepared.open_fields)

    values, questions = extract(prepared, "Nazwisko: NOWAK\nZałączniki:\n1. Kopia paszportu\n2. Akt notarialny",
                                HeuristicBinder())
    assert sorted(values.values()) == ["Akt notarialny", "Kopia paszportu"]
    assert [q.code for q in questions] == ["binder.prefilled"], "the surname is already on the sheet"

    out = tmp_path / "completed.pdf"
    result = render(prepared, {**values, next(iter(prepared.prefilled)): "SOMETHING ELSE"}, out)
    statuses = {f.status for f in result.fields}
    assert {"prefilled", "filled", "empty"} <= statuses and result.prefilled == len(prepared.prefilled)
    clash = next(f for f in result.fields if f.status == "prefilled" and f.issues)
    assert clash.issues[0]["code"] == "value.prefilled"
    before, after = _glyphs(filled), _glyphs(out)
    added = Counter(after) - Counter(before)
    assert Counter(before) - Counter(after) == Counter(), "every glyph already on the sheet is still there"
    assert added == Counter("Kopia paszportu Akt notarialny".replace(" ", "")), \
        "only the two attachments were drawn, nothing over filled fields"
    assert "\x00" not in after, "new text does not reuse the old subset font of an earlier FormFill run"
    assert result.profile()["person"]["surname"] == "ŚLĄSKA-ŻÓŁTOWSKA-WIERZBICKA"

    again = prepare(filled.read_bytes(), HeuristicBinder(), registry)
    assert again.source == "cache" and again.prefilled == prepared.prefilled


def _glyphs(pdf: Path) -> list[str]:
    with pymupdf.open(pdf) as doc:
        return [c["c"] for page in doc for b in page.get_text("rawdict")["blocks"] for ln in b.get("lines", [])
                for span in ln["spans"] for c in span["chars"] if c["c"].strip()]


# --------------------------------------------------------------------------- scans and PDFs without fields


def _scan_pdf(path: Path, *, vector_first_page: Path | None = None) -> Path:
    """An image-only page (like a scanner's output), optionally after the pages of a normal PDF."""
    doc = pymupdf.open(vector_first_page) if vector_first_page else pymupdf.open()
    page = doc.new_page(width=595, height=842)
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 124, 175), False)
    pix.set_rect(pix.irect, (235,))
    page.insert_image(page.rect, pixmap=pix)
    doc.save(path)
    return path


def test_a_scan_is_refused_with_a_clear_reason_and_not_cached(registry, tmp_path):
    from formfill.auto.pipeline import prepare
    from formfill.errors import FormFillError
    from formfill.harvest import harvest

    scan = _scan_pdf(tmp_path / "scan.pdf").read_bytes()
    for attempt in (lambda: prepare(scan, HeuristicBinder(), registry), lambda: harvest(scan)):
        with pytest.raises(FormFillError) as err:
            attempt()
        assert err.value.args[0].code == "form.scanned"
    assert not registry.cache_dir.exists() or not any(registry.cache_dir.iterdir()), "nothing cached for a scan"


def test_scanned_pages_inside_a_normal_pdf_are_skipped_with_a_warning(registry, tmp_path):
    from formfill.auto.pipeline import prepare

    mixed = _scan_pdf(tmp_path / "mixed.pdf", vector_first_page=make_generic_form(tmp_path / "g.pdf"))
    prepared = prepare(mixed.read_bytes(), HeuristicBinder(), registry)
    assert prepared.fields and [w.code for w in prepared.warnings] == ["form.scanned_pages"]
    assert prepared.warnings[0].params == {"pages": "2"}


def test_a_pdf_without_fields_is_refused_and_not_cached(registry, tmp_path):
    from formfill.auto.pipeline import prepare
    from formfill.errors import FormFillError

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 100), "Just a letter, nothing to fill in.", fontsize=11)
    with pytest.raises(FormFillError) as err:
        prepare(doc.tobytes(), HeuristicBinder(), registry)
    assert err.value.args[0].code == "form.no_fields"
    assert not registry.cache_dir.exists() or not any(registry.cache_dir.iterdir())


def test_cached_manifest_finds_the_font_through_a_symlinked_folder(tmp_path):
    """The cache may sit behind a symlink (macOS: /var -> /private/var); the font path must still resolve."""
    real = tmp_path / "deeper" / "than" / "the" / "link"  # like /private/var behind /var: a different depth
    (real / "templates").mkdir(parents=True)
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not allowed here (Windows without developer mode)")
    registry = TemplateRegistry(templates_dir=link / "templates")
    pdf = make_generic_form(tmp_path / "f.pdf").read_bytes()
    assert prepare(pdf, HeuristicBinder(), registry).source == "new"  # loads the manifest it just cached
    assert prepare(pdf, HeuristicBinder(), registry).source == "cache"
