"""Printed furniture of real forms is neither a field nor a value: headings on rules, instruction frames,
italic hints, consent and signature boxes (Załącznik nr 2 / EL/ZC/1 draws all of them)."""

from __future__ import annotations

import pymupdf

from formfill.auto.pipeline import prepare
from formfill.auto.registry import TemplateRegistry
from formfill.binder.fields import FieldInfo, form_context
from formfill.binder.heuristic import HeuristicBinder, parse_items
from formfill.geometry.detector import detect_layout, font_family
from formfill.geometry.primitives import scan_page
from formfill.harvest import _fill_styles, harvest
from tests.forms import make_instruction_form

FILLED = {"surname": "KOWALSKA", "phone": "48600123456", "email": "anna@example.com"}


def test_only_real_blanks_are_fields(tmp_path):
    layout = detect_layout(make_instruction_form(tmp_path / "f.pdf").read_bytes())
    found = [(c.kind, c.label) for c in layout.candidates]
    assert found == [
        ("text", "Nazwisko / Surname"),
        ("comb", "Numer telefonu / Mobile phone number"),
        ("text", "Adres e-mail"),
        ("checkbox", "numeru telefonu komorkowego"),  # not glued to '… mark at least one checkbox.' above it
        ("checkbox", "adresu poczty elektronicznej"),
        ("text", "Imie ojca / Father's name"),  # a table's row lines stay writing lines
        ("text", "Miejsce urodzenia / Place of birth"),
    ], "no field on the title or section rules, the consent box or the signature box"


def test_a_blank_form_has_no_values_and_nothing_prefilled(tmp_path):
    pdf = make_instruction_form(tmp_path / "f.pdf").read_bytes()
    assert harvest(pdf).items == [], "instruction lettering, italic hints and headings are printed, not typed"
    prepared = prepare(pdf, HeuristicBinder(), TemplateRegistry(tmp_path / "reg"))
    assert prepared.prefilled == {} and len(prepared.fields) == 7


def test_values_come_back_without_hints(tmp_path):
    result = harvest(make_instruction_form(tmp_path / "f.pdf", FILLED))
    assert [(it.label, it.value) for it in result.items] == [
        ("Nazwisko / Surname", "KOWALSKA"),
        ("Numer telefonu / Mobile phone number", "48600123456"),
        ("Adres e-mail", "anna@example.com"),
    ]


def test_one_value_typed_on_top_of_the_page_is_still_a_value(tmp_path):
    """A style found in one field only counts when it was drawn after the printed form (as filling tools do)."""
    result = harvest(make_instruction_form(tmp_path / "f.pdf", {"surname": "KOWALSKA"}))
    assert [(it.label, it.value) for it in result.items] == [("Nazwisko / Surname", "KOWALSKA")]


def test_why_each_printed_style_is_not_fill_in(tmp_path):
    with pymupdf.open(make_instruction_form(tmp_path / "f.pdf")) as doc:
        scan = scan_page(doc[0])
    assert _fill_styles([scan], set()) == set()
    styles = {c.style[0] for c in scan.chars}
    assert {"Courier", "Helvetica-Oblique", "Helvetica-Bold", "Times-Bold"} <= styles, "the fixture draws them all"


def test_font_family_ignores_subset_prefix_weight_and_vendor_suffixes():
    assert font_family("ABCDEF+TimesNewRomanPS-BoldMT") == font_family("Times New Roman,Bold") == "timesnewroman"
    assert font_family("Lato-Bold") == font_family("Lato,Italic") == font_family("Lato") == "lato"
    assert font_family("DejaVu Sans Bold") != font_family("Lato-Bold")


def test_a_checkbox_never_takes_a_value_concept():
    def concept(kind: str, label: str):
        m = form_context([FieldInfo(key="k", field_ids=["k"], kind=kind, label=label)]).concept("k")
        return m and (m.concept, m.value)

    assert concept("checkbox", "numeru telefonu komórkowego") is None, "consent to share the phone, not the phone"
    assert concept("checkbox", "Wyrażam zgodę na przekazanie numeru PESEL") is None
    assert concept("comb", "Numer telefonu komórkowego") == ("person.phone", None)
    assert concept("checkbox", "Kobieta") == ("person.sex", "female"), "a checkbox that names a value keeps it"
    assert concept("checkbox", "Wypełnia urząd") == ("form.office_use", None), "office-use boxes stay recognisable"


def test_a_label_with_a_dash_keeps_its_colon_value():
    assert parse_items("Miejscowość - dzielnica: GDAŃSK\nGodzina - 10:30\nNazwisko - Kowalska") == [
        ("Miejscowość - dzielnica", "GDAŃSK"), ("Godzina", "10:30"), ("Nazwisko", "Kowalska"),
    ]
