"""Multilingual lexicon: field concepts, closed values, dates and countries in be · pl · ru · en · uk · de."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest

from formfill.binder.fields import FieldInfo, coerce, parse_date
from formfill.layout.engine import layout_lenient
from formfill.lexicon import LANGS, lexicon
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
    assert value is None and problem.code == "value.needs_latin_name"  # never transliterated, never drawn
    assert coerce(name, "Ковальская", concept=lex.match("Nazwisko"), lang="ru") == ("Ковальская", None)


def check(label: str, value: str, lang: str = "pl", **field):
    info = FieldInfo(key="k", field_ids=["k"], kind="text", label=label, **field)
    value, problem = coerce(info, value, concept=lexicon().match(label), lang=lang)
    return value, problem and problem.code


@pytest.mark.parametrize("label, value, code", [
    ("Numer telefonu komórkowego / Mobile phone number", "вавававава", "value.needs_phone"),  # the live report
    ("Numer telefonu komórkowego / Mobile phone number", "abc", "value.needs_phone"),  # Latin, still not a number
    ("Adres e-mail", "вавава", "value.needs_email"),
    ("Adres e-mail", "jan.kowalski@", "value.needs_email"),
    ("Numer PESEL", "8501O112345", "value.needs_digits"),  # letter O for zero
    ("REGON", "brak danych", "value.needs_digits"),
    ("Nazwisko", "Ковальская", "value.needs_latin_name"),  # names: the passport hint
    ("Imię ojca", "Іван", "value.needs_latin_name"),
    ("Miejscowość", "Київ", "value.needs_latin"),  # any other field: neutral, no word about passports
    ("Uwagi dodatkowe", "Добрый день", "value.needs_latin"),  # a label no concept knows
    ("Miejscowość", "Τbilisi Θεσσαλονίκη", "value.needs_latin"),  # Greek, not only Cyrillic
    ("Miejscowość", "თბილისი", "value.needs_latin"),  # Georgian
])
def test_each_kind_of_field_explains_its_own_problem(label, value, code):
    assert check(label, value) == (None, code)


@pytest.mark.parametrize("label, value, expected", [
    ("Numer telefonu komórkowego", "+48 600 123 456", "+48 600 123 456"),
    ("Numer telefonu komórkowego", "(22) 621-31-41", "(22) 621-31-41"),
    ("Telefon / e-mail", "+48 600 123 456", "+48 600 123 456"),  # a shared label takes either
    ("Numer telefonu komórkowego", "jan@example.com", "jan@example.com"),
    ("Adres e-mail", "jan.kowalski@example.com.pl", "jan.kowalski@example.com.pl"),
    ("Numer PESEL", "850101 12345", "85010112345"),  # spaces and dashes dropped, digits kept
    ("Kod pocztowy", "SW1A 1AA", "SW1A 1AA"),  # foreign postal codes carry letters
    ("Miejscowość", "Łódź", "Łódź"),
    ("Nazwisko", "Müller-Straße ª", "Müller-Straße ª"),  # every Latin letter is Latin
])
def test_good_values_pass_unchanged_or_tidied(label, value, expected):
    assert check(label, value) == (expected, None)


def test_value_kinds_hold_on_any_form_language_scripts_only_on_latin_forms():
    assert check("Телефон", "вавава", lang="ru") == (None, "value.needs_phone")
    assert check("Город", "Минск", lang="ru") == ("Минск", None)
    assert check("Numer telefonu", "abc", pattern=r"[a-z]+") == ("abc", None), "the field's own pattern decides first"


def test_every_message_code_has_a_translation():
    import re
    from importlib import resources

    root = resources.files("formfill")
    codes = {m for path in Path(str(root)).rglob("*.py")
             for m in re.findall(r'Msg\(\s*"([a-z_]+\.[a-z_.]+)"', path.read_text(encoding="utf-8"))}
    assert {"value.needs_latin", "value.needs_latin_name", "value.needs_phone"} <= codes
    for lang in LANGS:
        keys = json.loads((Path(str(root)) / "ui" / "static" / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        assert {c for c in codes if f"msg.{c}" not in keys} == set(), lang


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
