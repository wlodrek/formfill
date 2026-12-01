"""Multilingual lexicon (be · pl · ru · en · uk · de): what a label means and what a value says.

Everything is plain JSON under ``data/`` so translators can review it without reading code:

* ``concepts.json``  – field concepts (``person.surname``) with phrases per language. Labels and user
                       keys are matched on whole words after folding; the longest phrase wins, so
                       "Imię ojca" is ``person.father_name`` and never ``person.given_names``.
* ``values.json``    – closed vocabularies: yes/no and sex in six languages and both scripts.
* ``months.json``    – month names for dates written with words ("7 marca 1981", "7 сакавіка 1981").
* ``countries.json`` – country names and citizenship adjectives (reference values may be translated;
                       personal names never are).
"""

from __future__ import annotations

import json
import os.path as _os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

LANGS = ("be", "pl", "ru", "en", "uk", "de")
LATIN_LANGS = {"pl", "en", "de"}
APOSTROPHES = "'’ʼ‘`´"
_SPLIT = re.compile(r"[\W_]+")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")

# A concept phrase followed or preceded by one of these words describes someone else ("Nazwisko ojca").
QUALIFIERS = {
    "ojca", "matki", "rodzicow", "malzonka", "father", "fathers", "mother", "mothers", "spouse", "spouses",
    "отца", "матери", "супруга", "супруги", "бацькі", "бацькоў", "маці", "мужа", "жонкі", "батька", "матері",
    "чоловіка", "дружини", "vaters", "mutter", "ehegatten", "eltern",
}


def nfc(text: str) -> str:
    """Composed Unicode: 'Ą' must be one character, not 'A' + ogonek (macOS often pastes NFD)."""
    return unicodedata.normalize("NFC", text)


def fold(text: str) -> str:
    """Lower-case, strip diacritics ('Łódź' -> 'lodz', 'Ўладзімір' -> 'уладзімір') for tolerant comparisons."""
    text = text.lower().replace("ł", "l").replace("ø", "o").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def words(text: str) -> list[str]:
    """Folded words without apostrophes (so Belarusian 'імя' and Ukrainian 'ім'я' are the same word)."""
    folded = fold(text)
    for a in APOSTROPHES:
        folded = folded.replace(a, "")
    return [w for w in _SPLIT.split(folded) if w]


def same_word(a: str, b: str) -> bool:
    """Equal, or sharing a long prefix (tolerates inflection: 'nazwiska' ~ 'nazwisko', 'telefonu' ~ 'telefon')."""
    if a == b:
        return True
    common = len(_os.commonprefix([a, b]))
    return common >= 5 and common >= max(len(a), len(b)) - 2  # 'miejsce' is not 'miejscowość', 'local' not 'locality'


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC.search(text))


def non_latin_letters(text: str) -> str:
    """The letters of ``text`` that are not Latin ('Kowalski Ковальский' -> 'Ковальский'): Cyrillic, Greek,
    Georgian, Arabic... A Latin-script form cannot take them; digits and punctuation are not letters."""
    return "".join(c for c in text
                   if c.isalpha() and c not in "ªº" and not unicodedata.name(c, "").startswith("LATIN"))


@dataclass(frozen=True)
class Phrase:
    words: tuple[str, ...]
    concept: str
    value: str | None
    langs: tuple[str, ...]


@dataclass(frozen=True)
class ConceptMatch:
    concept: str  # e.g. "person.surname"
    value: str | None  # e.g. "female" for a checkbox labelled "Kobieta"
    langs: tuple[str, ...]
    start: int
    size: int

    @property
    def entity(self) -> str:
        return self.concept.split(".", 1)[0]

    @property
    def attr(self) -> str:
        return self.concept.split(".", 1)[1]


class Lexicon:
    def __init__(self, concepts: dict, values: dict, months: dict, countries: dict):
        merged: dict[tuple[tuple[str, ...], str, str | None], set[str]] = {}
        self._whole: dict[str, tuple[str, set[str]]] = {}  # word -> (concept, languages) of '=word' phrases
        for key, per_lang in concepts.items():
            if key.startswith("_"):
                continue
            concept, _, value = key.partition("=")
            for lang, phrases in per_lang.items():
                for phrase in phrases:
                    if phrase.startswith("="):  # only a label made of such words alone: 'Data', 'Data / Date'
                        for w in words(phrase[1:]):
                            self._whole.setdefault(w, (concept, set()))[1].add(lang)
                        continue
                    merged.setdefault((tuple(words(phrase)), concept, value or None), set()).add(lang)
        self.phrases = [Phrase(w, c, v, tuple(sorted(langs))) for (w, c, v), langs in merged.items() if w]
        self._index: dict[str, list[Phrase]] = {}
        for p in self.phrases:
            self._index.setdefault(_key(p.words[0]), []).append(p)
        self.concepts = sorted({p.concept for p in self.phrases})

        self._closed: dict[str, dict[str, str]] = {}
        for kind in ("bool", "sex"):
            table = {}
            for canonical, spellings in values[kind].items():
                for s in spellings:
                    table[fold(s)] = canonical
            self._closed[kind] = table
        self.noise = {fold(w) for w in values["noise"]}
        self._months = {fold(name): int(num) for num, names in months.items() if not num.startswith("_") for name in names}

        self._countries = {code: data for code, data in countries.items() if not code.startswith("_")}
        self._country_index: list[tuple[tuple[str, ...], str, str, bool]] = []  # words, code, lang, is_adjective
        for code, per_lang in self._countries.items():
            for lang, entry in per_lang.items():
                for name in entry["names"]:
                    self._country_index.append((tuple(words(name)), code, lang, False))
                self._country_index.append((tuple(words(entry["adj"])), code, lang, True))

    # ------------------------------------------------------------------ concepts
    def match(self, text: str) -> ConceptMatch | None:
        """The concept a label (or a user's key) names, or None."""
        tokens = [w for w in words(text) if not w.isdigit()]
        found: list[tuple[int, int, Phrase]] = []
        for i, tok in enumerate(tokens):
            for p in self._index.get(_key(tok), ()):
                n = len(p.words)
                if i + n <= len(tokens) and all(same_word(tokens[i + k], p.words[k]) for k in range(n)):
                    found.append((n, i, p))
        found.sort(key=lambda f: (-f[0], f[1]))
        for n, i, p in found:
            neighbours = tokens[max(0, i - 1):i] + tokens[i + n:i + n + 1]
            about_someone_else = any(w in QUALIFIERS for w in p.words)  # 'Imię ojca / Father's name' is fine
            if (p.value is None and p.concept.startswith("person.") and not about_someone_else
                    and any(t in QUALIFIERS for t in neighbours)):
                continue  # "Nazwisko ojca": a surname, but not the person's own
            return ConceptMatch(p.concept, p.value, p.langs, i, n)
        whole = {self._whole[t][0] for t in tokens if t in self._whole}
        if tokens and len(whole) == 1 and all(t in self._whole for t in tokens):
            langs = set().union(*(self._whole[t][1] for t in tokens))
            return ConceptMatch(whole.pop(), None, tuple(sorted(langs)), 0, len(tokens))
        return None

    def form_lang(self, labels: list[str]) -> str | None:
        """Language most labels are written in (the first language part of bilingual labels counts)."""
        votes: Counter[str] = Counter()
        for label in labels:
            m = self.match(label.split("/")[0]) or self.match(label)
            if m:
                for lang in m.langs:
                    votes[lang] += 1 / len(m.langs)
        if not votes:
            return None
        lang, score = votes.most_common(1)[0]
        return lang if score >= 1 else None

    # ------------------------------------------------------------------ closed values
    def closed(self, kind: str, text: str) -> str | None:
        """Canonical value of a closed vocabulary: ``closed("sex", "Ж") == "female"``."""
        key = fold(" ".join(str(text).split())).strip(" .:[]()")
        return self._closed[kind].get(key)

    def boolean(self, text: str) -> bool | None:
        value = self.closed("bool", text)
        return None if value is None else value == "true"

    def month(self, word: str) -> int | None:
        word = fold(word).strip(".")
        if word in self._months:
            return self._months[word]
        return _ROMAN.get(word)

    # ------------------------------------------------------------------ countries
    def country(self, text: str) -> tuple[str, set[str]] | None:
        """``(iso_code, languages_the_text_is_written_in)`` for a country name or citizenship adjective."""
        tokens = tuple(words(text))
        if not tokens:
            return None
        hits: dict[str, set[str]] = {}
        for name, code, lang, adjective in self._country_index:
            if len(name) != len(tokens):
                continue
            if all((same_word(a, b) if adjective else a == b) for a, b in zip(tokens, name)):
                hits.setdefault(code, set()).add(lang)
        if len(hits) != 1:
            return None
        code, langs = next(iter(hits.items()))
        return code, langs

    def country_text(self, code: str, lang: str, *, citizenship: bool = False) -> str | None:
        entry = self._countries.get(code, {}).get(lang)
        if entry is None:
            return None
        if citizenship and lang in LATIN_LANGS:
            return entry["adj"]  # Polish/German/English forms ask for 'białoruskie' / 'belarussisch' / 'Belarusian'
        return entry["names"][0]


_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12}


def _key(word: str) -> str:
    return word[:5] if len(word) >= 5 else word


@lru_cache(maxsize=1)
def lexicon() -> Lexicon:
    root = resources.files("formfill.lexicon").joinpath("data")
    load = lambda name: json.loads(root.joinpath(name).read_text(encoding="utf-8"))  # noqa: E731
    return Lexicon(load("concepts.json"), load("values.json"), load("months.json"), load("countries.json"))


__all__ = [
    "LANGS", "LATIN_LANGS", "ConceptMatch", "Lexicon", "fold", "has_cyrillic", "lexicon", "nfc", "non_latin_letters", "same_word", "words",
]
