"""What a binder needs to know about a template's fields, and deterministic value coercion.

Binders (LLM or heuristic) return loosely formatted strings. ``coerce`` turns them into what the
layout engine accepts: booleans for checkboxes, an exact option for radios, and — when a field
carries a pattern — the first spelling variant that matches it (``15.10.1988`` -> ``1988-10-15``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from formfill.manifest.compiler import CompiledTemplate
from formfill.manifest.models import CheckboxField, CombField, CompositeField, MultilineField, RadioField, TextField
from formfill.manifest.patterns import compile_pattern
from formfill.lexicon import LANGS, LATIN_LANGS, ConceptMatch, fold, lexicon, nfc, non_latin_letters
from formfill.messages import Msg


# '1', '2.', '3)', 'nr 2', '№ 2', '#2', and '-1' / '0' (so out-of-range numbers are reported, not ignored)
_ORDINAL = re.compile(r"\s*(?:nr\.?\s*|№\s*|#\s*)?(-?\d{1,2})\s*[.)]?\s*", re.IGNORECASE)


class FieldInfo(BaseModel):
    """One value the user may provide (several form fields can share it through the same ``key``)."""

    key: str
    field_ids: list[str]
    kind: Literal["comb", "composite", "text", "multiline", "checkbox", "radio"]
    label: str
    hint: str = ""
    max_chars: int | None = None
    parts: list[int] | None = None
    options: list[str] | None = None
    pattern: str | None = None
    lines: int | None = None  # writing lines of a multiline field
    order: int = 0

    def limits(self) -> dict[str, Any]:
        """The same constraints as data, for the UI to phrase in the user's language."""
        out: dict[str, Any] = {}
        if self.kind == "checkbox":
            out["bool"] = True
        if self.options:
            out["options"] = list(self.options)
        if self.parts:
            out["parts"] = list(self.parts)
        elif self.max_chars:
            out["max"] = self.max_chars
        if self.numbered:
            out["numbered"] = True  # options are listed in paper order: 1 = the first box on the form
        if self.lines:
            out["lines"] = self.lines
        return out

    @property
    def numbered(self) -> bool:
        """Can a choice be given by its number (1 = the first box on paper)?

        Only for one-of-several boxes (radio). Never when the options are numbers themselves ('0', '1', '2')
        or a yes/no or sex pair, where '1' already means a value ('1' = yes), never for independent
        checkboxes (several may be ticked, so a number cannot say which one is meant).
        """
        if self.kind != "radio" or not self.options or len(self.options) < 2:
            return False
        if any(_ORDINAL.fullmatch(o.replace("_", " ")) for o in self.options):
            return False
        lex = lexicon()
        return not any(all(lex.closed(kind, o.replace("_", " ")) for o in self.options) for kind in ("bool", "sex"))

    def format_note(self) -> str:
        """Human-readable constraint summary shown to binders and in the UI."""
        notes: list[str] = []
        if self.kind == "checkbox":
            notes.append("true or false")
        if self.options:
            notes.append("one of: " + ", ".join(self.options))
        if self.numbered:
            notes.append(f"or its number 1-{len(self.options)} in the order printed on the form")
        if self.parts:
            notes.append("boxes of " + " + ".join(map(str, self.parts)) + " characters")
        elif self.max_chars:
            notes.append(f"max {self.max_chars} characters")
        if self.pattern:
            notes.append(f"must match {self.pattern}")
        return "; ".join(notes)


def describe_fields(template: CompiledTemplate) -> list[FieldInfo]:
    by_key: dict[str, FieldInfo] = {}
    for order, (fid, spec) in enumerate(template.manifest.fields.items()):
        if spec.bind in by_key:
            by_key[spec.bind].field_ids.append(fid)
            continue
        info: dict[str, Any] = {"key": spec.bind, "field_ids": [fid], "kind": spec.type,
                                "label": spec.label or "", "hint": spec.hint or "", "order": order}
        if isinstance(spec, CombField):
            info["max_chars"] = sum(len(row.cells) for row in template.comb_rows(spec))
            info["options"] = spec.enum
            info["pattern"] = spec.pattern
        elif isinstance(spec, CompositeField):
            info["parts"] = [len(template.comb_row(g).cells) for g in spec.parts.values()]
            info["pattern"] = spec.pattern
        elif isinstance(spec, TextField):
            info["pattern"] = spec.pattern
        elif isinstance(spec, RadioField):  # in paper order (page, top to bottom, left to right): '1' = first box
            info["options"] = sorted(spec.options, key=lambda k: (spec.options[k].page,
                                                                  -round((spec.options[k].rect[1] + spec.options[k].rect[3]) / 4),
                                                                  spec.options[k].rect[0]))
        elif isinstance(spec, MultilineField):
            info["lines"] = len(spec.lines)
        elif isinstance(spec, CheckboxField):
            pass
        by_key[spec.bind] = FieldInfo(**info)
    return list(by_key.values())


# --------------------------------------------------------------------------- form context


@dataclass(frozen=True)
class FormContext:
    """What the lexicon knows about a form: its language and the concept behind each field key."""

    lang: str | None
    concepts: dict[str, ConceptMatch]

    def concept(self, key: str) -> ConceptMatch | None:
        return self.concepts.get(key)


def form_context(fields: list[FieldInfo], locale: str | None = None) -> FormContext:
    lex = lexicon()
    concepts: dict[str, ConceptMatch] = {}
    for f in fields:
        m = lex.match(f.label) if f.label else None
        if m is not None and m.value is not None and f.kind != "checkbox":
            m = None  # 'Kobieta' as a checkbox label means sex=female; on a text field it means nothing
        elif m is not None and m.value is None and f.kind == "checkbox" and m.concept != "form.office_use":
            m = None  # a box ticked for 'numeru telefonu' (consent to share it) holds no phone number
        if m is not None:
            concepts[f.key] = m
    lang = (locale or "").split("-")[0].lower()
    if lang not in LANGS:
        lang = lex.form_lang([f.label for f in fields if f.label]) or ""
    return FormContext(lang or None, concepts)


# --------------------------------------------------------------------------- coercion

SEX_WORDS = {
    "pl": ("K", "M", "kobieta", "mężczyzna"), "en": ("F", "M", "female", "male"), "de": ("W", "M", "weiblich", "männlich"),
    "ru": ("Ж", "М", "женский", "мужской"), "be": ("Ж", "М", "жаночы", "мужчынскі"), "uk": ("Ж", "Ч", "жіноча", "чоловіча"),
}


def coerce(field: FieldInfo, value: Any, *, concept: ConceptMatch | None = None,
           lang: str | None = None) -> tuple[Any, str | None]:
    """Return ``(value, problem)``; ``value`` is None when nothing usable was given (or must not be drawn).

    ``concept`` and ``lang`` (from :func:`form_context`) enable the multilingual rules: 'Ж' fills a 'K'
    box, 'Беларусь' becomes 'białoruskie' on a Polish form, and Cyrillic never lands on a Latin-script form.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    lex = lexicon()
    if isinstance(value, str):
        value = nfc(value)
    if field.kind == "checkbox":
        if isinstance(value, bool):
            return value, None
        if concept is not None and concept.value is not None and concept.concept == "person.sex":
            sex = lex.closed("sex", str(value))
            if sex is not None:
                return sex == concept.value, None  # 'Kobieta' box, value 'Ж'
        answer = lex.boolean(str(value))
        if answer is not None:
            return answer, None
        return None, Msg("value.not_bool", f"cannot read {value!r} as yes/no", value=str(value))
    if field.kind == "multiline":  # keep the user's line breaks, tidy each line
        text = "\n".join(" ".join(line.split()) for line in str(value).splitlines()).strip("\n")
    else:
        text = " ".join(str(value).split())
    if field.options:
        wanted = fold(text).replace("_", " ")
        for option in field.options:
            if fold(option).replace("_", " ") == wanted:
                return option, None
        for kind in ("sex", "bool"):  # the same answer spelled in another language: 'Ж' / 'F' -> 'K'
            canonical = lex.closed(kind, text)
            if canonical is not None:
                for option in field.options:
                    if lex.closed(kind, option.replace("_", " ")) == canonical:
                        return option, None
        if field.numbered and (m := _ORDINAL.fullmatch(text)):
            n = int(m[1])
            if 1 <= n <= len(field.options):
                return field.options[n - 1], None  # stored as the option itself, never as '1'
            return None, Msg("value.ordinal_range", f"{text!r}: choose a number from 1 to {len(field.options)}",
                             value=text, count=len(field.options))
        return None, Msg("value.not_option", f"{text!r} is not one of {field.options}", value=text, options=field.options)
    if concept is not None and lang:
        text = _localize(text, concept, lang, field)
    if field.pattern:
        regex = compile_pattern(field.pattern)
        for variant in _variants(text, field.parts):
            if regex.fullmatch(variant):
                return variant, None
        return text, Msg("value.format", f"{text!r} does not match the expected format", value=text)
    if concept is not None and (kind := VALUE_KINDS.get(concept.concept)):
        text, problem = _check_kind(text, kind)
        if problem:
            return None, problem
    if lang in LATIN_LANGS and non_latin_letters(text):
        if concept is not None and concept.concept in PASSPORT_NAMES:
            return None, Msg("value.needs_latin_name",
                             f"{text!r}: this form needs Latin letters (names exactly as in the passport)", value=text)
        return None, Msg("value.needs_latin", f"{text!r}: this form takes Latin letters only", value=text)
    return text, None


# Names go on the form exactly as in the passport: FormFill never transliterates them, the person must.
PASSPORT_NAMES = {
    "person.surname", "person.previous_surnames", "person.given_names", "person.patronymic",
    "person.father_name", "person.mother_name", "person.mother_maiden_name",
}
# What a value of these concepts must look like when the field itself has no pattern (the postal code is not
# here: foreign codes carry letters, 'SW1A 1AA').
VALUE_KINDS = {"person.phone": "phone", "person.email": "email", "person.pesel": "digits", "person.regon": "digits"}
_PHONE = re.compile(r"\+?[\d\s()./-]+")
_EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@.]+")
_DIGITS = re.compile(r"[\d\s-]+")


def _check_kind(text: str, kind: str) -> tuple[str, Msg | None]:
    """``(value, problem)`` for a phone, e-mail or number written with digits only (spaces and dashes dropped)."""
    if kind == "digits":
        if _DIGITS.fullmatch(text) and any(c.isdigit() for c in text):
            return "".join(c for c in text if c.isdigit()), None
        return text, Msg("value.needs_digits", f"{text!r}: digits only", value=text)
    phone = bool(_PHONE.fullmatch(text)) and sum(c.isdigit() for c in text) >= 5
    if phone or _EMAIL.fullmatch(text):  # 'Telefon / e-mail' labels take either
        return text, None
    if kind == "phone":
        return text, Msg("value.needs_phone", f"{text!r}: write the phone number in digits", value=text)
    return text, Msg("value.needs_email", f"{text!r}: write an e-mail address", value=text)


def _localize(text: str, concept: ConceptMatch, lang: str, field: FieldInfo) -> str:
    """Translate reference values (country, sex, dates written with words) into the form's language."""
    lex = lexicon()
    if concept.concept in ("person.citizenship", "person.birth_country", "address.country"):
        found = lex.country(text)
        if found and lang not in found[1]:
            return lex.country_text(found[0], lang, citizenship=concept.concept == "person.citizenship") or text
    elif concept.concept == "person.sex" and lang in SEX_WORDS:
        sex = lex.closed("sex", text)
        if sex is not None:
            female_letter, male_letter, female_word, male_word = SEX_WORDS[lang]
            short = field.max_chars is not None and field.max_chars <= 3
            return (female_letter if short else female_word) if sex == "female" else (male_letter if short else male_word)
    elif concept.attr.endswith("date") and not field.pattern and any(c.isalpha() for c in text):
        if date := parse_date(text):
            y, m, d = date
            return f"{d}.{m}.{y}"
    return text


_DMY = re.compile(r"^(\d{1,2})[./\- ](\d{1,2})[./\- ](\d{4})$")
_YMD = re.compile(r"^(\d{4})[./\- ](\d{1,2})[./\- ](\d{1,2})$")
_DATE_TOKENS = re.compile(r"\d+|[^\W\d_]+")


def parse_date(text: str) -> tuple[str, str, str] | None:
    """``(yyyy, mm, dd)`` for day-first and ISO numbers and for months written as words or Roman numerals
    in six languages: '7 marca 1981', '7 сакавіка 1981 г.', 'March 7, 1981', '7 III 1981'."""
    text = nfc(text).strip().rstrip(".")
    if m := _YMD.match(text):
        y, mo, d = m.groups()
    elif m := _DMY.match(text):
        d, mo, y = m.groups()
    else:
        lex = lexicon()
        tokens = [t for t in _DATE_TOKENS.findall(text) if fold(t) not in lex.noise]
        if len(tokens) != 3:
            return None
        a, b, c = tokens
        if a.isdigit() and not b.isdigit() and c.isdigit():
            d, month, y = a, lex.month(b), c
            if len(a) == 4:  # 1981 March 7
                y, d = a, c
        elif not a.isdigit() and b.isdigit() and c.isdigit():
            month, d, y = lex.month(a), b, c
        else:
            return None
        if month is None:
            return None
        mo = str(month)
    if len(y) != 4 or not (1 <= int(mo) <= 12 and 1 <= int(d) <= 31):
        return None
    return y, mo.zfill(2), d.zfill(2)


def _variants(text: str, parts: list[int] | None) -> list[str]:
    out = [text, text.upper()]
    if date := parse_date(text):
        y, m, d = date
        out += [f"{y}-{m}-{d}", f"{d}.{m}.{y}", f"{d}-{m}-{y}", f"{y}{m}{d}", f"{d}{m}{y}"]
    out.append(text.translate(_DASHES))
    out.append(re.sub(r"[\W_]", "", text))
    return list(dict.fromkeys(out))


_DASHES = str.maketrans({"–": "-", "—": "-", "‑": "-", "−": "-"})


# --------------------------------------------------------------------------- helpers


def nest(values: dict[str, Any]) -> dict[str, Any]:
    """``{"a.b": 1}`` -> ``{"a": {"b": 1}}``."""
    out: dict[str, Any] = {}
    for key, value in values.items():
        cur = out
        *parents, last = key.split(".")
        for p in parents:
            nxt = cur.setdefault(p, {})
            if not isinstance(nxt, dict):
                raise ValueError(f"key {key!r} conflicts with a value at {p!r}")
            cur = nxt
        cur[last] = value
    return out
