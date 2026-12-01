"""Offline binder: no network, deterministic, good for structured input.

* Labeling – the key is a slug of the label's first language part ("1. Nazwisko / Surname" -> nazwisko).
* Extraction – understands ``Label: value`` lines (also ``-``, ``=``, tab separated, bullets, ``[x]``),
  JSON objects and saved profiles (:mod:`formfill.profile`). Labels are compared through the
  multilingual lexicon first ("Фамилия" / "Прозвішча" / "Nachname" all mean ``person.surname`` and
  find "Nazwisko / Surname"), then by shared words (diacritics ignored, inflection tolerated). Items
  that repeat a label ("Nazwisko: A" … "Nazwisko: B") fill same-concept fields in document order.

Free-form prose (no labels at all) needs the Claude binder.
"""

from __future__ import annotations

import json
import re
from typing import Any

from formfill.binder.base import Extraction, FieldLabel
from formfill.binder.fields import FieldInfo, FormContext, form_context, parse_date
from formfill.geometry.models import DetectedLayout
from formfill.lexicon import ConceptMatch, fold, lexicon, same_word
from formfill.messages import Msg

STOPWORDS = {
    "i", "w", "z", "na", "do", "od", "o", "lub", "albo", "oraz", "a", "the", "of", "or", "and", "in", "to", "for",
    "de", "du", "la", "le", "les", "des", "et", "ou", "en", "nr", "no", "по", "и", "в", "на", "или",
}
_NUMBERING = re.compile(r"^\s*(?:[ivxlcdm]+|\d+|[a-z])\s*[.)]\s*", re.IGNORECASE)
_LINE = re.compile(r"^\s*(?:[-*•·]\s*)?(?:\[[xх✓✔ ]?\]\s*)?(?P<key>[^:=\t]+?)\s*(?::|=|\t| - | — | – )\s*(?P<value>.*)$")
# a label printed with a dash in it ('Miejscowość - dzielnica: GDAŃSK'): the colon separates, unless what stands
# before it is not a label ('Godzina - 10:30')
_COLON_LINE = re.compile(r"^\s*(?:[-*•·]\s*)?(?:\[[xх✓✔ ]?\]\s*)?(?P<key>[^:=\t\d]+?)\s*(?::|=|\t)\s*(?P<value>.*)$")
_LIST_ITEM = re.compile(r"^\s*(?:\d{1,2}\s*[.)]|[-*•·])\s*(?P<value>\S.*)$")
_CHECKED = re.compile(r"^\s*(?:[-*•·]\s*)?(?:\[[xх✓✔]\]|☑|☒|✓|✔)\s*(?P<key>.+)$", re.IGNORECASE)
MIN_SCORE = 0.5
OFFICE_USE = "form.office_use"  # 'For office use only' fields are never filled


class HeuristicBinder:
    name = "heuristic"

    # ------------------------------------------------------------------ labeling
    def label(self, layout: DetectedLayout) -> list[FieldLabel]:
        counts: dict[str, int] = {}
        out: list[FieldLabel] = []
        for cand in layout.candidates:
            base = slug(primary_label(cand.label)) or f"field_{cand.id}"
            counts[base] = counts.get(base, 0) + 1
            key = base if counts[base] == 1 else f"{base}_{counts[base]}"
            description = cand.label + (f" ({cand.hint_below})" if cand.hint_below else "")
            out.append(FieldLabel(id=cand.id, key=key, description=description.strip()))
        return out

    # ------------------------------------------------------------------ extraction
    def extract(self, fields: list[FieldInfo], text: str) -> Extraction:
        from formfill.profile import apply_profile, load_profile  # profile builds on this module's package

        ctx = form_context(fields)
        values: dict[str, Any] = {}
        profile = load_profile(text)
        if profile is not None:  # a saved profile: copy values slot by slot, then place the extras by label
            values, items = apply_profile(fields, profile)
        else:
            items = parse_items(text)
        by_key = {f.key: f for f in fields}
        unmatched: list[str] = []
        for key_text, value in items:
            if key_text in by_key and key_text not in values:  # JSON keyed exactly like the template
                values[key_text] = value
                continue
            targets = self._targets(key_text, value, fields, values, ctx)
            if not targets:
                unmatched.append(key_text)
            for target, target_value in targets:
                values[target.key] = target_value
        used = self._derive(fields, values, ctx, items, profile)
        unmatched = [k for k in unmatched if k not in used]
        questions: list[str] = [Msg("binder.no_field", f"No field found for '{k}'", label=k) for k in unmatched[:20]]
        return Extraction(values=values, questions=questions)

    # ------------------------------------------------------------------ derived values
    @staticmethod
    def _derive(fields: list[FieldInfo], values: dict[str, Any], ctx: FormContext, items: list[tuple[str, Any]],
                profile: dict[str, Any] | None) -> set[str]:
        """Fill the document's own date line from what the input already says; returns the keys used.

        * 'Miejsce złożenia wniosku'           <- the place given, else the first person's town
        * '(miejscowość, data)' / 'Ort, Datum'  <- 'GDAŃSK, 02.05.2027' (that place + the filing date)
        * 'Data' / 'Data i podpis'              <- the filing date
        """
        known: dict[str, tuple[str, Any]] = {}  # concept -> (input key, value), first mention wins
        for key_text, value in items:
            m = lexicon().match(key_text)
            if m is not None and m.value is None and value not in (None, "") and not isinstance(value, bool):
                known.setdefault(m.concept, (key_text, value))
        if profile is not None:
            from formfill.profile import profile_paths

            paths = profile_paths(profile)
            for concept, path in (("visit.application_date", "visit.application_date"),
                                  ("visit.application_place", "visit.application_place"),
                                  ("address.city", "person.address.city"), ("visit.dateline", "visit.dateline")):
                if paths.get(path) not in (None, ""):
                    known.setdefault(concept, (path, paths[path]))
        place = known.get("visit.application_place") or known.get("address.city")
        date = known.get("visit.application_date")
        rules = {  # concept -> (value, the input items it comes from)
            "visit.application_place": (place[1] if place else None, [place]),
            "visit.dateline": (dateline(place[1] if place else None, date[1]) if date else None, [place, date]),
            "visit.application_date": (date[1] if date else None, [date]),
        }
        used: set[str] = set()
        for f in fields:
            m = ctx.concept(f.key)
            if f.key in values or m is None or f.kind == "checkbox" or m.concept not in rules:
                continue
            value, sources = rules[m.concept]
            if value is not None:
                values[f.key] = value
                used.update(src[0] for src in sources if src)
        return used

    def _targets(self, key_text: str, value: Any, fields: list[FieldInfo], taken: dict[str, Any],
                 ctx: FormContext) -> list[tuple[FieldInfo, Any]]:
        """Where one ``label: value`` item goes. Usually one field; a sex value may tick a pair of boxes."""
        item = lexicon().match(key_text)
        free = [f for f in sorted(fields, key=lambda f: f.order)
                if f.key not in taken and not ((m := ctx.concept(f.key)) and m.concept == OFFICE_USE)]
        wanted = fold(primary_label(key_text)).replace("_", " ")
        for f in free:  # "[x] Osoba fizyczna" answers the radio whose option is called that
            if f.kind == "radio" and f.options and (value is True or lexicon().boolean(str(value)) is True):
                named = [o for o in f.options if fold(o).replace("_", " ") in fold(key_text).replace("_", " ")]
                if len(named) != 1:
                    continue  # 'Osoba fizyczna / Osoba prawna: 2' asks the question: the value (a number) answers it
                for option in f.options:
                    if fold(option).replace("_", " ") == wanted:
                        return [(f, option)]
        if item is not None:
            same = [f for f in free if (m := ctx.concept(f.key)) and m.concept == item.concept]
            if item.value is not None:  # "[x] Kobieta" -> the box labelled Kobieta / Female / Ж
                boxes = [f for f in same if ctx.concept(f.key).value == item.value and _boolish(value)]
                return boxes[:1] and [(boxes[0], value)]
            plain = [f for f in same if ctx.concept(f.key).value is None and (f.kind != "checkbox" or _boolish(value))]
            if (number := _item_number(key_text)) and len(plain) > 1:  # 'Załącznik 3' -> the line numbered 3
                plain = [f for f in plain if number in re.findall(r"\d+", f.label)] or plain
            if plain:
                return [(plain[0], value)]
            boxes = [f for f in same if ctx.concept(f.key).value is not None]
            if boxes and lexicon().closed("sex", str(value)) is not None:  # "Płeć: K" on a form with two boxes
                sex = lexicon().closed("sex", str(value))
                seen: set[str | None] = set()
                out = []
                for f in boxes:
                    option = ctx.concept(f.key).value
                    if option not in seen:
                        seen.add(option)
                        out.append((f, option == sex))
                return out
        target = self._best_field(key_text, value, free, item, ctx)
        return [(target, value)] if target is not None else []

    def _best_field(self, key_text: str, value: Any, free: list[FieldInfo], item: ConceptMatch | None,
                    ctx: FormContext) -> FieldInfo | None:
        """Highest word overlap wins; among equals the earliest field in the document (fills repeat in order).

        A field whose label names a *different* concept than the item is never a candidate, so
        'First name' cannot drift into 'authority.name' just because both mention a name.
        """
        wanted = tokens(key_text)
        exact = fold(primary_label(key_text)).strip(" :")
        best: tuple[float, int] | None = None
        best_field: FieldInfo | None = None
        for f in free:
            if f.kind == "checkbox" and not _boolish(value):
                continue
            known = ctx.concept(f.key)
            if item is not None and known is not None and known.concept != item.concept:
                continue
            if exact and exact == fold(primary_label(f.label)):
                score = 1.0  # the label copied verbatim (also catches labels made only of stopwords, e.g. "Do")
            elif wanted:
                have = tokens(f"{f.label} {f.hint} {f.key.replace('_', ' ').replace('.', ' ')}")
                score = sum(1 for w in wanted if any(same_word(w, h) for h in have)) / len(wanted)
            else:
                continue
            rank = (round(score, 3), -f.order)
            if score >= MIN_SCORE and (best is None or rank > best):
                best, best_field = rank, f
        return best_field


def parse_items(text: str) -> list[tuple[str, Any]]:
    """``[(label, value)]`` in input order from JSON or 'Label: value' lines."""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict):
            return list(_flatten(data))
    items: list[tuple[str, Any]] = []
    header: str | None = None  # 'Załączniki:' with nothing after it, possibly followed by a numbered list
    listed = False
    for raw in text.splitlines():
        if not raw.strip():
            continue
        if header is not None and (m := _LIST_ITEM.match(raw)) and not re.search(r"[:=\t]", m["value"]):
            items.append((header, m["value"].strip()))  # '1. Kopia paszportu' under 'Załączniki:'
            listed = True
            continue
        if header is not None and not listed:
            items.append((header, ""))
        header, listed = None, False
        if m := _CHECKED.match(raw):
            items.append((m["key"].strip(), True))
        elif m := _COLON_LINE.match(raw) or _LINE.match(raw):
            if m["value"].strip():
                items.append((m["key"].strip(), m["value"].strip()))
            else:
                header = m["key"].strip()
    if header is not None and not listed:
        items.append((header, ""))
    return items


def _flatten(data: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for k, v in data.items():
        if k.startswith("_"):
            continue
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out += _flatten(v, path)
        elif isinstance(v, list):  # "attachments": ["…", "…"] -> attachments.1, attachments.2 (paper forms count from 1)
            out += _flatten({str(i): item for i, item in enumerate(v, 1)}, path)
        else:
            out.append((path, v))
    return out


def _item_number(key_text: str) -> str | None:
    """The item number a key names ('Załącznik nr 3', 'attachments.3'), not its leading list numbering."""
    found = re.findall(r"\d+", primary_label(key_text))
    return str(int(found[-1])) if found else None


def dateline(place: Any, date: Any) -> str:
    """'GDAŃSK, 02.05.2027': the place and date line of a document (the date as Polish forms write it)."""
    parsed = parse_date(" ".join(str(date).split()))
    when = f"{parsed[2]}.{parsed[1]}.{parsed[0]}" if parsed else str(date).strip()
    return f"{str(place).strip()}, {when}" if place not in (None, "") else when


def primary_label(label: str) -> str:
    first = label.split(" / ")[0].split("/")[0]
    return _NUMBERING.sub("", first).strip(" :")


def slug(text: str, max_words: int = 5) -> str:
    words = [w for w in re.split(r"[^a-z0-9]+", fold(text)) if w][:max_words]
    key = "_".join(words)[:48].strip("_")
    return f"f_{key}" if key and key[0].isdigit() else key


def tokens(text: str) -> list[str]:
    words = re.split(r"[^\w]+", fold(text).replace("_", " "))
    return [w for w in words if w and w not in STOPWORDS and not w.isdigit()]


def _boolish(value: Any) -> bool:
    return isinstance(value, bool) or lexicon().boolean(str(value)) is not None
