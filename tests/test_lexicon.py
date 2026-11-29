"""Multilingual lexicon: field concepts, closed values, dates and countries in be · pl · ru · en · uk · de."""

from __future__ import annotations

import json
import unicodedata

import pytest

from formfill.binder.fields import FieldInfo, coerce, parse_date
from formfill.layout.engine import layout_lenient
from formfill.lexicon import lexicon
from tests.conftest import WOJEWODA

CORE = {
    "person.surname": ["Nazwisko", "Прозвішча", "Фамилия", "Прізвище", "Surname", "Nachname"],
    "person.given_names": ["Imię (imiona)", "Імя", "Имя", "Ім’я", "First name", "Vorname"],
    "person.birth_date": ["Data urodzenia", "Дата нараджэння", "Дата рождения", "Дата народження", "Date of birth", "Geburtsdatum"],
    "person.sex": ["Płeć", "Пол", "Пол", "Стать", "Sex", "Geschlecht"],
    "person.citizenship": ["Obywatelstwo", "Грамадзянства", "Гражданство", "Громадянство", "Nationality", "Staatsangehörigkeit"],
    "address.street": ["Ulica", "Вуліца", "Улица", "Вулиця", "Street", "Straße"],
    "address.postal_code": ["Kod pocztowy", "Паштовы індэкс", "Почтовый индекс", "Поштовий індекс", "Postal code", "Postleitzahl"],
    "person.phone": ["Numer telefonu", "Нумар тэлефона", "Номер телефона", "Номер телефону", "Phone number", "Telefonnummer"],
}


@pytest.mark.parametrize("concept, labels", CORE.items())
def test_core_concepts_in_six_languages(concept, labels):
    assert [lexicon().match(label).concept for label in labels] == [concept] * 6


@pytest.mark.parametrize("label, concept", [
    ("B.4. Imię ojca", "person.father_name"),               # longest phrase wins over 'Imię'
    ("4. Imię ojca / Father’s name / Prénom du père", "person.father_name"),
    ("Nazwisko ojca", None),                                 # someone else's surname: not the person's own
    ("B.2. Nazwiska poprzednie", "person.previous_surnames"),
    ("Імя па бацьку", "person.patronymic"),
    ("B.11. Seria i numer dokumentu podróży", "document.series_number"),
    ("B.8. Kraj urodzenia", "person.birth_country"),
    ("IV. Inne miejsce zakwaterowania", None),               # 'miejsce' is not 'miejscowość'
    ("Surface utile du local", None),                        # 'local' is not 'locality'
    ("Card number (office use only)", "form.office_use"),
    ("Remarks", None),
])
def test_phrases_qualifiers_and_false_friends(label, concept):
    m = lexicon().match(label)
    assert (m.concept if m else None) == concept


def test_checkbox_labels_carry_a_value():
    m = lexicon().match("Kobieta / Female")
    assert (m.concept, m.value) == ("person.sex", "female")


@pytest.mark.parametrize("text, kind, expected", [
    ("Ж", "sex", "female"), ("М", "sex", "male"), ("M", "sex", "male"), ("K", "sex", "female"), ("W", "sex", "female"),
    ("ч", "sex", "male"), ("жаночы", "sex", "female"), ("weiblich", "sex", "female"),
    ("так", "bool", "true"), ("ні", "bool", "false"), ("не", "bool", "false"), ("ja", "bool", "true"),
    ("nein", "bool", "false"), ("tak", "bool", "true"), ("нет", "bool", "false"), ("☒", "bool", "true"),
])
def test_closed_vocabularies(text, kind, expected):
    assert lexicon().closed(kind, text) == expected


@pytest.mark.parametrize("text", [
    "7 marca 1981", "7 сакавіка 1981", "7 марта 1981 г.", "7 березня 1981 р.", "March 7, 1981", "7. März 1981",
    "7 III 1981", "07.03.1981", "1981-03-07", "7/3/1981",
])
def test_dates_with_month_words_in_six_languages(text):
    assert parse_date(text) == ("1981", "03", "07")


def test_reference_values_are_translated_into_the_form_language_names_never():
    lex = lexicon()
    info = FieldInfo(key="c", field_ids=["c"], kind="comb", label="Obywatelstwo", max_chars=20)
    assert coerce(info, "Беларусь", concept=lex.match("Obywatelstwo"), lang="pl") == ("białoruskie", None)
    assert coerce(info, "POLSKIE", concept=lex.match("Obywatelstwo"), lang="pl") == ("POLSKIE", None)  # already Polish
    sex = FieldInfo(key="s", field_ids=["s"], kind="comb", label="Płeć", options=["K", "M"])
    assert coerce(sex, "Ж") == ("K", None) and coerce(sex, "male") == ("M", None)
    name = FieldInfo(key="n", field_ids=["n"], kind="comb", label="Nazwisko", max_chars=20)
    value, problem = coerce(name, "Ковальская", concept=lex.match("Nazwisko"), lang="pl")
    assert value is None and problem.code == "value.needs_latin"  # never transliterated, never drawn
    assert coerce(name, "Ковальская", concept=lex.match("Nazwisko"), lang="ru") == ("Ковальская", None)


def test_decomposed_unicode_takes_one_cell_per_letter(wojewoda):
    data = json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))
    data["inviter"]["surname"] = unicodedata.normalize("NFD", "ZAJĄC")  # 'A' + combining ogonek, as macOS pastes
    plan, issues = layout_lenient(wojewoda, data)
    assert not issues
    assert [r.text for r in plan.runs if r.field_id.endswith("nazwisko")][:5] == ["Z", "A", "J", "Ą", "C"]


def test_form_language_comes_from_the_first_part_of_bilingual_labels():
    assert lexicon().form_lang(["1. Nazwisko / Surname", "Imię / Name", "Data urodzenia / Date of birth"]) == "pl"
    assert lexicon().form_lang(["Familienname", "Vorname", "Geburtsdatum"]) == "de"


# --------------------------------------------------------------------------- the document's own place and date


@pytest.mark.parametrize("label, concept", [
    ("(miejsce i data złożenia wniosku)", "visit.application_date"),
    ("(miejscowość, data)", "visit.dateline"), ("Miejscowość, dnia", "visit.dateline"), ("Ort, Datum", "visit.dateline"),
    ("place and date", "visit.dateline"), ("место и дата", "visit.dateline"), ("месца і дата", "visit.dateline"),
    ("Data", "visit.application_date"), ("Data / Date / Date", "visit.application_date"), ("Дата:", "visit.application_date"),
    ("Data i podpis", "visit.application_date"), ("Date and signature", "visit.application_date"),
    ("Miejsce złożenia wniosku", "visit.application_place"),
    # a bare date word never swallows a precise label
    ("Data wydania", "document.issue_date"), ("Data urodzenia", "person.birth_date"),
    ("Data ważności", "document.expiry_date"), ("Data wjazdu", "visit.date_from"), ("1. Miejscowość / Town", "address.city"),
    ("Podpis", None),
])
def test_header_place_and_date_labels(label, concept):
    m = lexicon().match(label)
    assert (m.concept if m else None) == concept
