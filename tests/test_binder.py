"""Binders: offline heuristic mapping, value coercion and the Claude binder (with a fake API client)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from formfill.binder import (
    BinderError, ClaudeBinder, FallbackBinder, FieldInfo, FieldLabel, HeuristicBinder, coerce, nest,
)
from formfill.binder.base import sanitize_labels
from formfill.binder.heuristic import parse_items, slug
from formfill.geometry.models import Candidate, CombSegment, DetectedLayout


def field(key, kind="comb", label="", order=0, **kw):
    return FieldInfo(key=key, field_ids=[key], kind=kind, label=label, order=order, **kw)


FIELDS = [
    field("surname_inviter", label="1. Nazwisko lub firma / Surname", order=0),
    field("given_inviter", label="2. Imię (imiona) / Name", order=1),
    field("natural_person", kind="checkbox", label="Osoba fizyczna / Private individual", order=2),
    field("surname_guest", label="1. Nazwisko / Surname", order=3),
    field("previous_guest", label="2. Nazwiska poprzednie / Previous surnames", order=4),
    field("given_guest", label="3. Imię (imiona) / Name", order=5),
    field("organ", kind="text", label="Do/ to / à", order=6),
]


def test_repeated_labels_fill_fields_in_document_order():
    text = "Do: Wojewoda Lubuski\nNazwisko: Kowalska\nImię: Anna\n[x] Osoba fizyczna\nNazwisko: Petrenko\nImię: Olena"
    values = HeuristicBinder().extract(FIELDS, text).values
    assert values == {"organ": "Wojewoda Lubuski", "surname_inviter": "Kowalska", "given_inviter": "Anna",
                      "natural_person": True, "surname_guest": "Petrenko", "given_guest": "Olena"}


def test_json_input_with_exact_keys_and_unknown_items():
    text = '{"surname_guest": "Kowalenko", "_comment": "x", "hobby": {"music": "jazz"}}'
    result = HeuristicBinder().extract(FIELDS, text)
    assert result.values == {"surname_guest": "Kowalenko"}
    assert any("hobby.music" in q for q in result.questions)


def test_line_parsing_accepts_common_separators_and_bullets():
    items = parse_items("- Imię: Jan\nUlica = Lipowa\nKod\t00-950\n☑ Osoba fizyczna\nNazwisko — Nowak\n\njust prose")
    assert items == [("Imię", "Jan"), ("Ulica", "Lipowa"), ("Kod", "00-950"), ("Osoba fizyczna", True),
                     ("Nazwisko", "Nowak")]


def test_heuristic_labels_are_slugs_of_the_first_language_part():
    cands = [Candidate(id=f"p1_0{i}", kind="comb", page=1, box=(0, 0, 1, 1), label=lab)
             for i, lab in enumerate(["1. Nazwisko / Surname", "II. Imię ojca / Father", "1. Nazwisko / Surname", ""])]
    layout = DetectedLayout(sha256="0" * 64, pages=1, page_sizes=[(595, 842)], candidates=cands, text=[])
    keys = [lab.key for lab in HeuristicBinder().label(layout)]
    assert keys == ["nazwisko", "imie_ojca", "nazwisko_2", "field_p1_03"]
    assert slug("3. Łódź – miasto") == "f_3_lodz_miasto"


@pytest.mark.parametrize("info, raw, expected", [
    (field("d", "composite", parts=[4, 2, 2], pattern=r"^(?<a>\d{4})(?<b>\d{2})(?<c>\d{2})$"), "15.10.1988", "19881015"),
    (field("d", "composite", parts=[2, 2, 4], pattern=r"^[\W_]*(?<s1>[^\W_]{2})[\W_]*(?<s2>[^\W_]{2})[\W_]*(?<s3>[^\W_]{4})[\W_]*$"),
     "1990-05-07", "07.05.1990"),
    (field("d", "text", pattern=r"^(?<y>\d{4})-(?<m>\d{2})-(?<d>\d{2})$"), "7/3/2027", "2027-03-07"),
    (field("b", "checkbox"), "Tak", True),
    (field("b", "checkbox"), "нет", False),
    (field("r", "radio", options=["osoba_fizyczna", "osoba_prawna"]), "Osoba fizyczna", "osoba_fizyczna"),
    (field("s", "comb", options=["K", "M"]), "k", "K"),
    (field("t", "text"), "  many   spaces ", "many spaces"),
])
def test_coercion_finds_the_spelling_the_form_expects(info, raw, expected):
    assert coerce(info, raw) == (expected, None)


def test_coercion_reports_values_it_cannot_use():
    assert coerce(field("b", "checkbox"), "maybe")[1] == "cannot read 'maybe' as yes/no"
    value, problem = coerce(field("d", "text", pattern=r"^\d{4}$"), "abc")
    assert value == "abc" and "expected format" in problem
    assert coerce(field("x"), "  ") == (None, None)


def test_nest_builds_objects_and_rejects_conflicts():
    assert nest({"a.b": 1, "a.c": 2, "d": 3}) == {"a": {"b": 1, "c": 2}, "d": 3}
    with pytest.raises(ValueError):
        nest({"a": 1, "a.b": 2})


def test_sanitize_labels_fixes_invalid_duplicate_and_prefix_keys():
    cands = [Candidate(id=i, kind="comb", page=1, box=(0, 0, 1, 1)) for i in ("a", "b", "c", "d")]
    layout = DetectedLayout(sha256="0" * 64, pages=1, page_sizes=[], candidates=cands, text=[])
    fallback = {i: FieldLabel(id=i, key=f"field_{i}") for i in "abcd"}
    labels = [FieldLabel(id="a", key="Bad Key!"), FieldLabel(id="b", key="guest.name"),
              FieldLabel(id="c", key="guest.name"), FieldLabel(id="d", key="guest")]
    assert [lab.key for lab in sanitize_labels(labels, layout, fallback)] == [
        "field_a", "guest.name", "guest.name_2", "guest_value"]


# --------------------------------------------------------------------------- Claude binder


class FakeMessages:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(stop_reason="end_turn", parsed_output=kwargs["output_format"].model_validate(self.answers.pop(0)))


def fake_client(*answers):
    messages = FakeMessages(answers)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def test_claude_labeling_sends_the_transcript_and_sanitizes_keys():
    seg = CombSegment(edges_x=[200 + 18 * i for i in range(16)], y=700, cell_h=18)
    cands = [Candidate(id="p1_01", kind="comb", page=1, box=(200, 700, 470, 718), label="1. Surname", segments=[seg]),
             Candidate(id="p1_02", kind="checkbox", page=1, box=(200, 600, 210, 610), label="Female")]
    layout = DetectedLayout(sha256="0" * 64, pages=1, page_sizes=[(595, 842)], candidates=cands, text=[])
    client, messages = fake_client({"fields": [
        {"id": "p1_01", "key": "applicant.surname", "description": "Surname", "fill": True},
        {"id": "p1_02", "key": "APPLICANT SEX", "description": "Female", "fill": True},
    ]})
    labels = ClaudeBinder(client=client).label(layout)
    assert [lab.key for lab in labels] == ["applicant.surname", "female"]
    call = messages.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["fallbacks"] == "default"
    assert "[[p1_01 comb 15 cells" in call["messages"][0]["content"]
    assert "[[p1_02 checkbox]]" in call["messages"][0]["content"]


def test_claude_extraction_keeps_only_known_keys_and_non_empty_values():
    client, messages = fake_client({"values": [
        {"key": "surname_guest", "value": "Kowalenko"}, {"key": "invented", "value": "x"},
        {"key": "given_guest", "value": None},
    ], "questions": ["Какое отчество?"]})
    result = ClaudeBinder(client=client).extract(FIELDS, "Гостья: Оксана Коваленко")
    assert result.values == {"surname_guest": "Kowalenko"} and result.questions == ["Какое отчество?"]
    assert "Гостья" in messages.calls[0]["messages"][0]["content"]


def test_claude_refusal_becomes_a_binder_error():
    client, messages = fake_client({"values": [], "questions": []})
    messages.parse = lambda **kw: SimpleNamespace(stop_reason="refusal", parsed_output=None)
    with pytest.raises(BinderError, match="refused") as err:
        ClaudeBinder(client=client).extract(FIELDS, "data")
    assert err.value.args[0].code == "claude.refused"


def test_fallback_binder_switches_to_the_local_mapper_and_says_why():
    class Broken:
        name = "claude"

        def extract(self, fields, text):
            raise BinderError("нет соединения")

    binder = FallbackBinder(Broken(), HeuristicBinder())
    result = binder.extract(FIELDS, "Nazwisko: Nowak")
    assert result.values == {"surname_inviter": "Nowak"}
    assert binder.name == "heuristic" and "нет соединения" in binder.warnings[0]
    assert binder.warnings[0].code == "claude.fallback" and binder.warnings[0].params["reason"] == "нет соединения"


# --------------------------------------------------------------------------- Sprint 4.1: lists (Załączniki 1..10)

ATTACHMENTS = [field(f"attachments.{n}", kind="text", label=f"Załącznik nr {n}", order=10 + n) for n in range(1, 11)]


def test_numbered_list_under_an_empty_heading_becomes_items():
    items = parse_items("Załączniki do wniosku:\n1. Kopia paszportu\n2) Akt notarialny – własność\n- Umowa najmu\n"
                        "Cel pobytu: wizyta\nPuste:\nImię: Anna")
    assert items == [("Załączniki do wniosku", "Kopia paszportu"), ("Załączniki do wniosku", "Akt notarialny – własność"),
                     ("Załączniki do wniosku", "Umowa najmu"), ("Cel pobytu", "wizyta"), ("Puste", ""), ("Imię", "Anna")]


def test_json_lists_count_from_one_like_the_paper_form():
    assert parse_items('{"attachments": ["a", "b"], "x": {"y": 1}}') == [("attachments.1", "a"), ("attachments.2", "b"),
                                                                       ("x.y", 1)]


@pytest.mark.parametrize("text", [
    "Załączniki:\n1. Kopia paszportu\n2. Akt notarialny\nZałącznik nr 5: Umowa najmu",
    "Attachments:\n- Kopia paszportu\n- Akt notarialny\nДадатак 5: Umowa najmu",
    '{"attachments": ["Kopia paszportu", "Akt notarialny", "", "", "Umowa najmu"]}',
])
def test_attachments_go_line_by_line_and_by_number(text):
    values = HeuristicBinder().extract(ATTACHMENTS, text).values
    assert {k: v for k, v in values.items() if v} == {"attachments.1": "Kopia paszportu", "attachments.2": "Akt notarialny",
                                                       "attachments.5": "Umowa najmu"}


def test_layout_paths_index_lists_from_one():
    from formfill.layout.engine import get_path

    data = {"attachments": ["a", "b"], "visit": {"purpose": "x"}}
    assert get_path(data, "attachments.1") == "a" and get_path(data, "attachments.2") == "b"
    assert get_path(data, "attachments.3") is None and get_path(data, "attachments.0") is None
    assert get_path(data, "visit.purpose") == "x" and get_path(data, "visit.purpose.1") is None


# --------------------------------------------------------------------------- place and date line (Sprint 4.5)

HEADER = [field("city", kind="comb", label="1. Miejscowość / Town", order=1),
          field("dateline", kind="text", label="(miejscowość, data)", order=0),
          field("date", kind="text", label="Data i podpis", order=2),
          field("place", kind="text", label="Miejsce złożenia wniosku", order=3)]


def test_date_line_is_built_from_the_town_and_the_filing_date():
    result = HeuristicBinder().extract(HEADER, "Miejscowość: Gdańsk\nData złożenia wniosku: 2 maja 2027")
    assert result.values == {"city": "Gdańsk", "dateline": "Gdańsk, 02.05.2027", "date": "2 maja 2027", "place": "Gdańsk"}
    assert result.questions == [], "the filing date was used, it is not an unknown item"


def test_date_line_from_a_profile_and_nothing_without_a_date():
    profile = '{"formfill_profile": 1, "person": {"address": {"city": "GDAŃSK"}}, "visit": {"application_date": "2027-05-02"}}'
    values = HeuristicBinder().extract(HEADER, profile).values
    assert values["dateline"] == "GDAŃSK, 02.05.2027" and values["date"] == "2027-05-02" and values["place"] == "GDAŃSK"
    assert "dateline" not in HeuristicBinder().extract(HEADER, "Miejscowość: Gdańsk").values


def test_an_explicit_place_and_date_win_over_derived_ones():
    text = "Miejscowość: Gdańsk\nMiejsce złożenia wniosku: Sopot\n(miejscowość, data): Gdynia, 1 maja 2027\nData złożenia wniosku: 2 maja 2027"
    values = HeuristicBinder().extract(HEADER, text).values
    assert values["dateline"] == "Gdynia, 1 maja 2027" and values["place"] == "Sopot"


def test_the_date_line_is_not_reparsed_as_a_date_in_profiles():
    from formfill.profile import export_profile

    profile = export_profile(HEADER, {"dateline": "Gdańsk, 2 maja 2027"})
    assert profile["visit"]["dateline"] == "Gdańsk, 2 maja 2027"


# --------------------------------------------------------------------------- choice by number (Sprint 4.8)

KIND = field("kind", kind="radio", label="Osoba fizyczna / Osoba prawna lub jednostka organizacyjna",
             options=["osoba_fizyczna", "osoba_prawna"])


@pytest.mark.parametrize("raw, expected", [("1", "osoba_fizyczna"), ("2", "osoba_prawna"), ("2.", "osoba_prawna"),
                                           ("nr 2", "osoba_prawna"), (" 1) ", "osoba_fizyczna"), (2, "osoba_prawna"),
                                           ("osoba prawna", "osoba_prawna")])
def test_a_choice_can_be_given_by_its_number(raw, expected):
    assert coerce(KIND, raw) == (expected, None), "stored as the option itself, never as the number"


@pytest.mark.parametrize("raw", ["0", "3", "-1", "12"])
def test_numbers_outside_the_choice_are_refused(raw):
    value, problem = coerce(KIND, raw)
    assert value is None and problem.code == "value.ordinal_range" and problem.params["count"] == 2


@pytest.mark.parametrize("options, raw, expected", [
    (["0", "1", "2"], "1", "1"),             # numbers printed on the form are values, not positions
    (["0", "1", "2"], "3", None),
    (["tak", "nie"], "2", None),             # yes/no: '1' already means yes, so numbers are not positions
    (["K", "M"], "2", None),                 # sex pair
])
def test_numbers_are_not_positions_when_the_options_are_numbers_or_yes_no(options, raw, expected):
    f = field("f", kind="radio", label="x", options=options)
    assert not f.numbered and not f.limits().get("numbered")
    assert coerce(f, raw)[0] == expected


def test_single_and_independent_checkboxes_never_take_a_number():
    box = field("b", kind="checkbox", label="Kobieta")
    assert not box.numbered and coerce(box, "1") == (True, None)  # '1' on a checkbox is 'yes', as before
    assert not field("c", kind="comb", label="Płeć", options=["K", "M"]).numbered


def test_numbers_follow_the_boxes_on_paper_not_the_manifest_order(make_manifest):
    from formfill.binder.fields import describe_fields
    from formfill.manifest.compiler import load_template

    radio = {"type": "radio", "bind": "r", "options": {  # listed backwards; on paper: a (top), then b, c on one row
        "c": {"page": 1, "rect": [300, 500, 10, 10]}, "b": {"page": 1, "rect": [100, 500.6, 10, 10]},
        "a": {"page": 1, "rect": [100, 700, 10, 10]}}}
    (info,) = describe_fields(load_template(make_manifest({"r": radio})))
    assert info.options == ["a", "b", "c"] and info.limits() == {"options": ["a", "b", "c"], "numbered": True}
    assert coerce(info, "2")[0] == "b"


@pytest.mark.parametrize("text, expected", [
    ("Osoba fizyczna / Osoba prawna lub jednostka organizacyjna: 2", "2"),  # the question, answered by a number
    ("[x] Osoba prawna", "osoba_prawna"),                                   # one option named and ticked
    ("Osoba fizyczna: tak", "osoba_fizyczna"),
])
def test_a_label_names_one_option_only_when_it_is_ticked(text, expected):
    assert HeuristicBinder().extract([KIND], text).values == {"kind": expected}
