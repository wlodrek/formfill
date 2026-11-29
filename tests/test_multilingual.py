"""The offline mapper understands 'Label: value' data written in any of the six languages."""

from __future__ import annotations

import pytest

from formfill.binder import HeuristicBinder
from formfill.binder.fields import coerce, describe_fields, form_context

DATA = {
    "pl": "Nazwisko: Kowalska\nImię: Anna\nData urodzenia: 07.03.1981\nObywatelstwo: polskie\nNazwisko: Petrenko\n"
          "Imię: Olena\nPłeć: K\nImię ojca: Ivan\nKod pocztowy: 00-950",
    "en": "Surname: Kowalska\nFirst name: Anna\nDate of birth: 7 March 1981\nCitizenship: Polish\nSurname: Petrenko\n"
          "First name: Olena\nSex: F\nFather's name: Ivan\nPostal code: 00-950",
    "ru": "Фамилия: Kowalska\nИмя: Anna\nДата рождения: 7 марта 1981 г.\nГражданство: Польша\nФамилия: Petrenko\n"
          "Имя: Olena\nПол: Ж\nИмя отца: Ivan\nПочтовый индекс: 00-950",
    "be": "Прозвішча: Kowalska\nІмя: Anna\nДата нараджэння: 7 сакавіка 1981\nГрамадзянства: Польшча\nПрозвішча: Petrenko\n"
          "Імя: Olena\nПол: Ж\nІмя бацькі: Ivan\nПаштовы індэкс: 00-950",
    "uk": "Прізвище: Kowalska\nІм’я: Anna\nДата народження: 7 березня 1981\nГромадянство: Польща\nПрізвище: Petrenko\n"
          "Ім'я: Olena\nСтать: Ж\nІм'я батька: Ivan\nПоштовий індекс: 00-950",
    "de": "Nachname: Kowalska\nVorname: Anna\nGeburtsdatum: 7. März 1981\nStaatsangehörigkeit: polnisch\nNachname: Petrenko\n"
          "Vorname: Olena\nGeschlecht: W\nVorname des Vaters: Ivan\nPostleitzahl: 00-950",
}
EXPECTED = {
    "inviter.surname": "Kowalska", "inviter.given_names": "Anna", "inviter.birth_date": "1981-03-07",
    "inviter.citizenship": "polskie", "guest.surname": "Petrenko", "guest.given_names": "Olena", "guest.sex": "K",
    "guest.father_name": "Ivan", "inviter.address.postal_code": "00-950",
}


@pytest.mark.parametrize("lang", DATA)
def test_wojewoda_form_from_data_in_each_language(lang, wojewoda):
    fields = describe_fields(wojewoda)
    ctx = form_context(fields, wojewoda.manifest.template.locale)
    by_key = {f.key: f for f in fields}
    extraction = HeuristicBinder().extract(fields, DATA[lang])
    got = {k: coerce(by_key[k], v, concept=ctx.concept(k), lang=ctx.lang)[0] for k, v in extraction.values.items()}
    assert got == EXPECTED, f"{lang}: {got}"
    assert not extraction.questions


def test_unknown_labels_become_coded_questions(wojewoda):
    extraction = HeuristicBinder().extract(describe_fields(wojewoda), "Ulubiony kolor: zielony")
    assert [(q.code, q.params) for q in extraction.questions] == [("binder.no_field", {"label": "Ulubiony kolor"})]
