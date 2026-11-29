"""Portable data profile: the values of one form as form-independent JSON, reusable on any other form.

    {
      "formfill_profile": 1,
      "source": {"title": "...", "kind": "fill" | "harvest", "created": "2026-11-23"},
      "person":   {"surname": "KOWALSKA", "given_names": "ANNA", "birth_date": "1981-03-07",
                   "address": {"city": "...", "postal_code": "..."}, "document": {"number": "..."}},
      "person_2": {...},                       # the second person on the form (e.g. the invited guest)
      "visit":    {"purpose": "..."},
      "fields":   {"Tytuł prawny do lokalu": "własność"}   # values without a known concept, by label
    }

Paths come from :func:`assign_slots`: a field's concept (from its label, any of six languages) plus its
position. Forms list people one after another, so a person-level concept seen twice ("Nazwisko" of the
inviter, then of the guest) starts the next person; addresses and documents are numbered per person.
Applying a profile runs the same assignment on the target form and copies values path by path, so the
first person goes to the first person block, the second to the second, regardless of form language.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import json
from dataclasses import dataclass, field
from typing import Any

from formfill.binder.fields import FieldInfo, form_context, parse_date
from formfill.lexicon import ConceptMatch, lexicon, nfc

PROFILE_KEY = "formfill_profile"
PROFILE_VERSION = 1
EXTRA = "fields"
META = {PROFILE_KEY, "source"}
GROUPED = ("address", "document")


@dataclass(frozen=True)
class Slot:
    path: str  # "person.surname", "person_2.address.city", "visit.purpose"
    concept: ConceptMatch


@dataclass
class _Subject:
    index: int = 0
    seen: set[tuple[str, str | None]] = field(default_factory=set)
    groups: dict[str, tuple[int, set[tuple[str, str | None]]]] = field(default_factory=dict)


def assign_slots(fields: list[FieldInfo], concepts: dict[str, ConceptMatch] | None = None) -> dict[str, Slot]:
    """Profile path of every field whose label names a known concept (fields in document order)."""
    concepts = form_context(fields).concepts if concepts is None else concepts
    subject = _Subject()
    visit_seen: dict[str, int] = {}
    out: dict[str, Slot] = {}
    for f in sorted(fields, key=lambda f: f.order):
        m = concepts.get(f.key)
        if m is None or (f.kind == "checkbox" and m.value is None):
            continue  # a ticked box only carries meaning when its label is a value ('Kobieta')
        signature = (m.attr, m.value)
        if m.entity == "form":
            continue  # office-use areas carry no personal data
        if m.entity == "visit":
            visit_seen[m.attr] = visit_seen.get(m.attr, 0) + 1
            n = visit_seen[m.attr]
            out[f.key] = Slot(f"visit.{m.attr}" + (f"_{n}" if n > 1 else ""), m)
            continue
        if subject.index == 0:
            subject.index = 1
        if m.entity == "person":
            if signature in subject.seen:  # the same question again: the next person starts here
                subject = _Subject(index=subject.index + 1)
            subject.seen.add(signature)
            out[f.key] = Slot(f"{_numbered('person', subject.index)}.{m.attr}", m)
        elif m.entity in GROUPED:
            index, seen = subject.groups.get(m.entity, (0, set()))
            if index == 0 or signature in seen:
                index, seen = index + 1, set()
            seen.add(signature)
            subject.groups[m.entity] = (index, seen)
            out[f.key] = Slot(f"{_numbered('person', subject.index)}.{_numbered(m.entity, index)}.{m.attr}", m)
    return out


def _numbered(name: str, index: int) -> str:
    return name if index <= 1 else f"{name}_{index}"


# --------------------------------------------------------------------------- export


def export_profile(fields: list[FieldInfo], values: dict[str, Any], *, title: str = "", kind: str = "fill",
                   locale: str | None = None) -> dict[str, Any]:
    """Profile JSON from a form's values (keys of ``values`` are field keys)."""
    ctx = form_context(fields, locale)
    slots = assign_slots(fields, _by_content(ctx.concepts, values))
    profile: dict[str, Any] = {
        PROFILE_KEY: PROFILE_VERSION,
        "source": {"title": title, "kind": kind, "created": _dt.date.today().isoformat()},
    }
    extra: dict[str, Any] = {}
    for f in sorted(fields, key=lambda f: f.order):
        value = values.get(f.key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        slot = slots.get(f.key)
        if slot is None:
            if f.label.strip():  # unlabelled values cannot be matched on another form
                extra[_unique(extra, _label_key(f))] = _clean(value)
            continue
        if slot.concept.value is not None:  # checkbox 'Kobieta' ticked -> person.sex = female
            if value is True:
                _put(profile, slot.path, slot.concept.value)
            continue
        _put(profile, slot.path, _canonical(slot.concept, value))
    if extra:
        profile[EXTRA] = extra
    return profile


def _by_content(concepts: dict[str, ConceptMatch], values: dict[str, Any]) -> dict[str, ConceptMatch]:
    """'(miejsce i data złożenia wniosku)' covers two answers: under it, text that is not a date is the place."""
    out = dict(concepts)
    for key, m in concepts.items():
        value = values.get(key)
        if m.concept == "visit.application_date" and isinstance(value, str) and value.strip() and not parse_date(value):
            out[key] = dataclasses.replace(m, concept="visit.application_place")
    return out


_DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-"})


def _canonical(concept: ConceptMatch, value: Any) -> Any:
    if isinstance(value, bool):
        return value
    text = " ".join(nfc(str(value)).split())
    is_date = "date" in concept.attr.split("_")  # birth_date, issue_date, date_from, date_to
    if concept.attr in ("postal_code", "phone", "pesel", "number", "series", "series_number", "house_number",
                        "apartment_number") or is_date:
        text = text.translate(_DASHES)
    if is_date and (date := parse_date(text)):
        return "-".join(date)
    if concept.concept == "person.sex":
        return lexicon().closed("sex", text) or text
    return text


def _clean(value: Any) -> Any:
    return value if isinstance(value, bool) else " ".join(nfc(str(value)).split())


def _label_key(f: FieldInfo) -> str:
    return " ".join(f.label.split())[:80]


def _unique(existing: dict[str, Any], key: str) -> str:
    out, n = key, 2
    while out in existing:
        out, n = f"{key} ({n})", n + 1
    return out


def _put(profile: dict[str, Any], path: str, value: Any) -> None:
    *parents, last = path.split(".")
    cur = profile
    for p in parents:
        cur = cur.setdefault(p, {})
    cur.setdefault(last, value)  # first value wins if two fields share a slot


# --------------------------------------------------------------------------- import


def load_profile(text: str) -> dict[str, Any] | None:
    """The profile if ``text`` is one (JSON object with the ``formfill_profile`` marker)."""
    stripped = text.strip()
    if not stripped.startswith("{") or PROFILE_KEY not in stripped:
        return None
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) and PROFILE_KEY in data else None


def profile_paths(profile: dict[str, Any]) -> dict[str, Any]:
    """Flat ``{"person.address.city": value}`` without metadata and without the ``fields`` extras."""
    out: dict[str, Any] = {}

    def walk(node: dict[str, Any], prefix: str) -> None:
        for k, v in node.items():
            path = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                walk(v, path)
            elif v is not None and v != "":
                out[path] = v

    walk({k: v for k, v in profile.items() if k not in META and k != EXTRA}, "")
    return out


def apply_profile(fields: list[FieldInfo], profile: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, Any]]]:
    """``(values by field key, extras still to place)``. Extras are ``(label, value)`` pairs from ``fields``."""
    slots = assign_slots(fields)
    paths = profile_paths(profile)
    values: dict[str, Any] = {}
    for key, slot in slots.items():
        if slot.path not in paths:
            continue
        value = paths[slot.path]
        if slot.concept.value is not None:  # checkbox 'Kobieta': ticked when the profile says female
            sex = lexicon().closed("sex", str(value))
            if sex is None:
                continue
            value = sex == slot.concept.value
        values[key] = value
    extras = [(k, v) for k, v in (profile.get(EXTRA) or {}).items() if v is not None and v != ""]
    return values, extras


__all__ = ["PROFILE_KEY", "Slot", "apply_profile", "assign_slots", "export_profile", "load_profile", "profile_paths"]
