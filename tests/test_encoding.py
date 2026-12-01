"""PDFs whose fonts carry glyph ids only (no ToUnicode, no cmap): titles and labels must still read as words."""

from __future__ import annotations

import unicodedata

import pymupdf

from formfill.geometry.encoding import READ_FLAGS, _pool_full_fonts, repair_text_encoding
from formfill.geometry.primitives import scan_page
from formfill.harvest import harvest
from tests.forms import make_generic_form, make_glyph_id_form


def lines_of(doc: pymupdf.Document) -> list[str]:
    return [ln.text for page in doc for ln in scan_page(page).lines]


def test_the_fixture_reproduces_glyph_ids_as_text(tmp_path):
    """Guard: without the repair MuPDF reads 'Zgłoszenie' as glyph ids shifted by -29 ('Z' 90 -> '=' 61)."""
    with pymupdf.open(make_glyph_id_form(tmp_path / "f.pdf")) as doc:
        raw = doc[0].get_text()
    assert "Zgłoszenie" not in raw and "=J" in raw


def test_glyph_ids_become_letters_again(tmp_path):
    with pymupdf.open(make_glyph_id_form(tmp_path / "f.pdf")) as doc:
        assert repair_text_encoding(doc) >= 1
        lines = lines_of(doc)
    text = "\n".join(lines)
    assert "Zgłoszenie pobytu" in text, "ASCII from the Mac order, 'ł' from the readable 'zgłoszenie' below"
    assert "Wpisz, jeśli trzeba" in text, "'ś' = composite 's' + acute"
    assert "WYPEŁNIAJ" in text, "'Ł' from the built-in form words, in the case of the word around it"
    assert "się" in text, "'ę' drawn as one glyph: the short word 'się' from the built-in list"
    assert "ząb" in text, "'ą' = composite 'a' + ogonek below"
    assert "first name, official" in text, "ligature glyphs fi / ffi read back as letters"
    assert "City – district" in text, "a plain bar at mid height is a dash (en dash by its width)"
    assert "Straße" in text, "the lexicon's label phrases count as known words too"
    assert "�lqz" in text, "a glyph nothing identifies stays a visible gap, never a wrong letter"
    assert not any(unicodedata.category(c) in ("Cc", "Co") for line in lines for c in line), "no control/private chars"


def test_harvest_reads_the_title_and_labels_of_such_a_form(tmp_path):
    result = harvest(make_glyph_id_form(tmp_path / "f.pdf").read_bytes())
    assert result.title.startswith("Zgłoszenie pobytu")
    assert any("Nazwisko" in t.text for t in result.layout.text)


def test_normal_pdfs_are_left_alone(tmp_path):
    with pymupdf.open(make_generic_form(tmp_path / "g.pdf")) as doc:
        assert repair_text_encoding(doc) == 0


def test_text_is_read_without_glyph_id_fallback():
    assert not READ_FLAGS & getattr(pymupdf, "TEXT_CID_FOR_UNKNOWN_UNICODE", 0)


def test_complete_fonts_of_one_family_pool_their_maps_only_when_they_agree():
    """Lato Regular and Bold share their glyph order: Bold's map names glyph 402 '3' for Regular too."""
    regular = {g: chr(0x61 + g % 26) for g in range(10, 40)}  # 30 glyphs named by its ToUnicode
    bold = {**{g: chr(0x61 + g % 26) for g in range(10, 35)}, 402: "3"}  # agrees on 25, also knows '3'
    italic = {g: "x" for g in range(10, 40)}  # names the same glyphs differently: another glyph order
    maps = {1: dict(regular), 2: dict(bold), 3: dict(italic)}
    _pool_full_fonts(maps, {1: 3023, 2: 3023, 3: 3023})
    assert maps[1][402] == "3" and maps[2][39] == regular[39], "agreeing programs share what they know"
    assert 402 not in maps[3] and maps[3][10] == "x", "a program with another glyph order is left alone"
    small = {1: dict(regular), 2: dict(bold)}
    _pool_full_fonts(small, {1: 277, 2: 277})
    assert 402 not in small[1], "renumbered subsets never pool"
