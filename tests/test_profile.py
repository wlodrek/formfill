"""Portable JSON profile: export from one form, apply to any other (person blocks keep their order)."""

from __future__ import annotations

import json
import shutil

import pytest

from formfill.auto import TemplateRegistry, auto_fill
from formfill.binder import HeuristicBinder
from formfill.binder.base import BinderError
from formfill.binder.fields import describe_fields
from formfill.profile import assign_slots, export_profile, load_profile
from tests.conftest import ROOT, WOJEWODA
from tests.forms import make_generic_form


@pytest.fixture
def registry(tmp_path) -> TemplateRegistry:
    templates = tmp_path / "templates"
    shutil.copytree(WOJEWODA, templates / WOJEWODA.name)
    manifest = templates / WOJEWODA.name / "manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace("../../fonts/", f"{ROOT.as_posix()}/fonts/"), encoding="utf-8")
    return TemplateRegistry(templates_dir=templates)


def test_slots_group_people_addresses_and_documents(wojewoda):
    slots = {k: s.path for k, s in assign_slots(describe_fields(wojewoda)).items()}
    assert slots["inviter.surname"] == "person.surname"
    assert slots["inviter.address.city"] == "person.address.city"
    assert slots["inviter.id_document.number"] == "person.document.number"
    assert slots["guest.surname"] == "person_2.surname"            # the same question again: the next person
    assert slots["guest.father_name"] == "person_2.father_name"
    assert slots["guest.address_abroad.city"] == "person_2.address.city"
    assert slots["guest.address_in_poland.city"] == "person_2.address_2.city"
    assert slots["visit.purpose"] == "visit.purpose"
    assert "authority.name" not in slots and "inviter.housing.own_dwelling" not in slots


def test_exported_profile_is_clean_and_canonical(tmp_path, registry):
    text = "Nazwisko: Kowalska\nImię: Anna\nData urodzenia: 7 marca 1981\nPłeć: Ж\nNazwisko: Petrenko\nPłeć: K\nDo: Wojewoda"
    result = auto_fill(WOJEWODA / "template.pdf", text, tmp_path / "w.pdf", HeuristicBinder(), registry=registry)
    profile = result.profile()
    assert profile["formfill_profile"] == 1 and profile["source"]["kind"] == "fill"
    assert profile["person"] == {"surname": "Kowalska", "given_names": "Anna", "birth_date": "1981-03-07"}
    assert profile["person_2"] == {"surname": "Petrenko", "sex": "female"}
    assert profile["fields"] == {"Do / nazwa organu, do którego jest składany wniosek": "Wojewoda"}


def test_profile_fills_a_different_form_without_any_cloud_call(tmp_path, registry):
    class NoCloud:
        name = "claude"

        def label(self, layout):
            return HeuristicBinder().label(layout)

        def extract(self, fields, text):
            raise BinderError("a saved profile must never be sent to the cloud")

    profile = {"formfill_profile": 1, "person": {"surname": "Wiśniewska", "given_names": "Zofia", "birth_date": "1990-05-07",
                                                 "sex": "female", "address": {"postal_code": "00-950"}},
               "fields": {"Remarks": "Proszę o kartę."}}
    blank = make_generic_form(tmp_path / "library.pdf")
    result = auto_fill(blank, json.dumps(profile, ensure_ascii=False), tmp_path / "out.pdf", NoCloud(), registry=registry)
    filled = {f.key: f.value for f in result.fields if f.status == "filled"}
    assert filled == {"surname": "Wiśniewska", "first_name": "Zofia", "date_of_birth": "07.05.1990",
                      "postal_code": "00-950", "female": True, "male": False, "remarks": "Proszę o kartę."}
    assert result.binder == "heuristic"  # the profile was mapped offline even though a cloud binder was passed


def test_round_trip_between_two_forms(tmp_path, registry):
    blank = make_generic_form(tmp_path / "library.pdf")
    first = auto_fill(blank, "Nachname: Nowak\nVorname: Jan\nGeburtsdatum: 01.02.1980", tmp_path / "a.pdf",
                      HeuristicBinder(), registry=registry)
    profile = first.profile()
    second = auto_fill(WOJEWODA / "template.pdf", json.dumps(profile), tmp_path / "b.pdf", HeuristicBinder(), registry=registry)
    filled = {f.key: f.value for f in second.fields if f.status == "filled"}
    assert filled["inviter.surname"] == "Nowak" and filled["inviter.given_names"] == "Jan"
    assert filled["inviter.birth_date"] == "1980-02-01"


def test_load_profile_only_accepts_marked_json():
    assert load_profile('{"formfill_profile": 1, "person": {}}') == {"formfill_profile": 1, "person": {}}
    assert load_profile('{"person": {}}') is None and load_profile("Nazwisko: X") is None
    assert export_profile([], {})["formfill_profile"] == 1


def test_text_under_a_place_and_date_caption_that_is_not_a_date_is_the_place():
    from formfill.binder.fields import FieldInfo
    from formfill.profile import export_profile

    fields = [FieldInfo(key="place", field_ids=["place"], kind="text", label="(miejsce i data złożenia wniosku)", order=0),
              FieldInfo(key="date", field_ids=["date"], kind="composite", label="(miejsce i data złożenia wniosku)", order=1)]
    profile = export_profile(fields, {"place": "GDAŃSK", "date": "2027/05/02"})
    assert profile["visit"] == {"application_place": "GDAŃSK", "application_date": "2027-05-02"}
