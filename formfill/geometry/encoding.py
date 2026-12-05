"""Readable text from PDFs whose fonts do not say which character each glyph is.

A PDF font may carry glyph ids without a ``/ToUnicode`` map: a Type0 font with ``Identity-H`` encoding over an
embedded TrueType subset that has no ``cmap``/``post`` table (typical of Adobe Illustrator / InDesign exports).
MuPDF then reports the glyph ids as characters: 'Zgłoszenie' reads '=JÊRV]HQLH' (glyph 3 is the space and 'A' is
glyph 36 in the Macintosh standard order: a shift of -29), so every label and the title of such a form are garbage
while the page itself looks perfect.

``repair_text_encoding(doc)`` writes a ToUnicode map for such fonts into a document opened for *reading* (the form
that gets filled is never touched), and completes maps that miss glyphs (MuPDF would print the glyph id: 'Details'
-> '\tetails'). Each glyph is identified, most reliable source first:

1. the embedded font's own ``cmap`` / ``post`` glyph names, when the subset kept them;
2. the same font program used by another font of the document that has a ToUnicode map - complete fonts of one
   family (thousands of glyphs in the designer's order) pool their maps when they agree: Lato Bold names glyph 402
   '3' for Lato Regular too;
3. the same outline drawn by a glyph whose character is known (another subset of the same typeface);
4. the Macintosh standard order - ASCII only, and only for a subset that keeps glyphs at their standard positions
   (glyph 3 is the empty space glyph, the drawn glyphs are spread over 4..97 with gaps) and agrees with what
   steps 1-3 identified;
5. a plain horizontal bar at mid height: a dash (hyphen / en dash / em dash by its width);
   an accented letter built from two components - a known base letter and a mark whose place and shape tell the
   accent (acute, grave, dot, dieresis, ring, circumflex, caron above; ogonek, cedilla below; the stroke of 'ł'):
   's' + acute -> 'ś', 'a' + ogonek -> 'ą';
6. words: a glyph still unknown inside a word ('zg?oszenie') takes the letter the same word has where the form
   prints it in a readable font ('zgłoszenie'), or in a built-in list of frequent form words ('WYPE?NIAJ' ->
   'WYPEŁNIAJ', 'o?cial' -> 'official': ligatures too) - only when the votes agree.

An invisible glyph reads as a space; anything else left becomes U+FFFD - a visible gap is better than a wrong letter
in a passport form. Read the text with ``READ_FLAGS`` (no glyph ids for unknown characters).
"""

from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pymupdf

READ_FLAGS = pymupdf.TEXTFLAGS_RAWDICT & ~getattr(pymupdf, "TEXT_CID_FOR_UNKNOWN_UNICODE", 0)  # no gids as text
MAC_ASCII = range(3, 98)  # Macintosh standard glyph order: glyph 3 = U+0020 ... glyph 97 = U+007E
MAX_MAC_SUBSET = 400  # full fonts in their designer's order have thousands of glyphs; Mac-order subsets ~260
UNKNOWN = "�"
CODES = 0x10000  # Identity-H: two-byte codes, so a font has at most 65 536 of them
CMAP_BUDGET = 4 * CODES  # entries one ToUnicode map may write: a real one writes each code once


@dataclass
class _CIDFont:
    xref: int  # the Type0 font
    program: int  # xref of the embedded TrueType program (FontFile2)
    cid_to_gid: dict[int, int] | None  # None: Identity
    to_unicode: dict[int, str] = field(default_factory=dict)

    def gid(self, cid: int) -> int:
        return cid if self.cid_to_gid is None else self.cid_to_gid.get(cid, 0)


def repair_text_encoding(doc: pymupdf.Document) -> int:
    """Give glyph-id-only Type0 fonts of ``doc`` a ToUnicode map and complete incomplete ones.

    Returns how many fonts were changed; a PDF whose fonts all say what they draw costs one pass over its fonts."""
    fonts = _cid_fonts(doc)
    if all(f.to_unicode for f in fonts):  # the usual PDF: one pass over the font list, no font is parsed
        return 0
    from fontTools.ttLib import TTFont

    programs: dict[int, Any] = {}
    outlines: dict[int, dict[int, str | None]] = {}

    def program(xref: int) -> Any:
        if xref not in programs:
            try:
                programs[xref] = TTFont(io.BytesIO(doc.xref_stream(xref)), lazy=True)
                outlines[xref] = {gid: _outline(programs[xref], gid) for gid in range(programs[xref]["maxp"].numGlyphs)}
            except Exception:  # a broken font program: nothing to learn from it
                programs[xref], outlines[xref] = None, {}
        return programs[xref]

    by_program: dict[int, dict[int, str]] = {}
    shapes: dict[str, set[str]] = {}
    for ref in (f for f in fonts if f.to_unicode):
        program(ref.program)
        for cid, text in ref.to_unicode.items():
            if not text or text == UNKNOWN:
                continue
            gid = ref.gid(cid)
            by_program.setdefault(ref.program, {}).setdefault(gid, text)
            outline = outlines[ref.program].get(gid)
            if outline:
                shapes.setdefault(outline, set()).add(text)
    for f in fonts:
        program(f.program)
    _pool_full_fonts(by_program, {xref: len(o) for xref, o in outlines.items() if o})

    identified: dict[int, dict[int, str]] = {}
    maps: dict[int, dict[int, str]] = {}  # font xref -> the new ToUnicode map
    placeholders: dict[str, tuple[int, int]] = {}  # private-use character -> (program, gid) still unknown
    for font in fonts:
        if program(font.program) is None:
            continue
        if font.program not in identified:
            identified[font.program] = _identify(programs[font.program], outlines[font.program],
                                                 by_program.get(font.program, {}), shapes)
        chars = identified[font.program]
        drawn = outlines[font.program]
        cids = range(1, len(drawn)) if font.cid_to_gid is None else sorted(font.cid_to_gid)
        mapping = dict(font.to_unicode)
        for cid in cids:
            gid = font.gid(cid)
            if cid in mapping or gid not in chars or (font.to_unicode and not drawn.get(gid)):
                continue
            text = chars[gid]
            if text == UNKNOWN:  # a stand-in that is unique per glyph, resolved from the words around it below
                text = next((k for k, v in placeholders.items() if v == (font.program, gid)), None) \
                    or chr(PRIVATE + len(placeholders))
                placeholders[text] = (font.program, gid)
            mapping[cid] = text
        if len(mapping) > len(font.to_unicode):
            maps[font.xref] = mapping
    if placeholders:
        streams = _write_maps(doc, maps)
        learned = _learn_from_words(pymupdf.open(stream=doc.tobytes(), filetype="pdf"), set(placeholders))
        for xref, mapping in maps.items():
            for cid, text in mapping.items():
                if text in placeholders:
                    mapping[cid] = learned.get(text, UNKNOWN)
            doc.update_stream(streams[xref], _cmap(mapping))
    else:
        _write_maps(doc, maps)
    return len(maps)


FULL_FONT = 1000  # glyphs: a complete font in its designer's glyph order, not a renumbered subset


def _pool_full_fonts(by_program: dict[int, dict[int, str]], counts: dict[int, int]) -> None:
    """Complete font programs of one family share their glyph order across styles (Lato Regular / Bold / Italic:
    glyph 402 is '3' in all of them). Two such programs pool what their ToUnicode maps say - only when they have the
    same glyph count and agree on at least 95 % of 20+ glyphs both maps name."""
    full = sorted(x for x, n in counts.items() if n >= FULL_FONT)
    for _round in range(2):  # a third program may link two others
        for i, a in enumerate(full):
            for b in full[i + 1:]:
                ka, kb = by_program.setdefault(a, {}), by_program.setdefault(b, {})
                common = ka.keys() & kb.keys()
                if counts[a] != counts[b] or len(common) < 20:
                    continue
                if sum(ka[g] == kb[g] for g in common) >= 0.95 * len(common):
                    for g, t in kb.items():
                        ka.setdefault(g, t)
                    for g, t in ka.items():
                        kb.setdefault(g, t)


PRIVATE = 0xF0000  # supplementary private use area: never part of a real form's text


def _write_maps(doc: pymupdf.Document, maps: dict[int, dict[int, str]]) -> dict[int, int]:
    streams = {}
    for xref, mapping in maps.items():
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.update_stream(stream, _cmap(mapping))
        doc.xref_set_key(xref, "ToUnicode", f"{stream} 0 R")
        streams[xref] = stream
    return streams


LIGATURES = {"ff", "fi", "fl", "ffi", "ffl", "ft", "tt", "ti"}  # what one glyph may stand for besides a letter
STRIP = ".,:;()[]/\\\"'!?-–«»„”“"


def _learn_from_words(copy: pymupdf.Document, unknown: set[str]) -> dict[str, str]:
    """Stand-in -> text, from the readable spelling of the same words: elsewhere in the document, or in the built-in
    list of frequent form words (``lexicon/data/form_words.json`` + the lexicon's label phrases).

    'zg\U000f0000oszenie' ~ 'zgłoszenie': one vote for 'ł'. A glyph may also be a ligature ('applica?on' ~
    'application': 'ti'; only ff, fi, fl, ffi, ffl, ft, tt, ti). Short words (2-3 letters: 'si?', 's?') count only
    against the built-in list and only for an accented letter ('się', 'są'); a word may hold two unknown glyphs
    ('?andwri?en' ~ 'handwritten': 'H', 'tt'). A stand-in is resolved when its votes agree (a clear majority);
    rounds repeat while they resolve more. The letter case follows the rest of the word ('WYPE?NIAJ' -> 'Ł')."""
    with copy:
        words = [w[4] for page in copy for w in page.get_text("words", flags=READ_FLAGS)]
    own: set[str] = set()
    for word in words:
        core = word.strip(STRIP)
        if len(core) >= 3 and all(c.isalpha() for c in core):
            own.add(core.lower())
    builtin = _form_words()
    pools: dict[bool, dict[int, list[str]]] = {True: {}, False: {}}  # short word? -> length -> spellings
    for w in builtin:
        pools[True].setdefault(len(w), []).append(w)
    for w in own | builtin:
        pools[False].setdefault(len(w), []).append(w)
    gap = "([^\\W\\d_]|" + "|".join(sorted(LIGATURES, key=len)) + ")"  # one letter, else a ligature
    learned: dict[str, str] = {}
    for _round in range(3):
        votes: dict[str, Counter[str]] = {}
        cases: dict[str, Counter[str]] = {}
        for word in words:
            core = "".join(learned.get(c, c) for c in word.strip(STRIP))
            holes = [i for i, c in enumerate(core) if c in unknown]
            if len(core) < 2 or not 1 <= len(holes) <= 2 or not all(c.isalpha() or c in unknown for c in core):
                continue
            short = len(core) <= 3
            for i in holes:
                rest = "".join(c for c in core if c not in unknown)
                cases.setdefault(core[i], Counter())[_case(rest, i)] += 1
            pattern = re.compile("".join(gap if c in unknown else re.escape(c.lower()) for c in core))
            for extra in range(2 * len(holes) + 1):  # the shortest reading wins
                found = set()
                for candidate in pools[short].get(len(core) + extra, ()):
                    m = pattern.fullmatch(candidate)
                    if m and all((len(t) == 1 and (not short or not t.isascii())) or t in LIGATURES for t in m.groups()):
                        found.add(m.groups())
                if found:
                    if len(found) == 1:  # a word that fits several spellings proves nothing
                        reading = found.pop()
                        marks = [core[i] for i in holes]
                        if all(reading[k] == reading[n] for k in range(len(marks)) for n in range(len(marks))
                               if marks[k] == marks[n]):
                            for mark, text in zip(marks, reading):
                                votes.setdefault(mark, Counter())[text] += 1
                    break
        new = {}
        for mark, count in votes.items():
            (text, best), *rest_votes = count.most_common()
            if mark not in learned and (not rest_votes or (best >= 2 and best >= 3 * rest_votes[0][1])):
                new[mark] = _with_case(text, cases.get(mark, Counter()))
        if not new:
            break
        learned.update(new)
    return learned


def _case(rest: str, i: int) -> str:
    letters = [c for c in rest if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return "upper"
    if letters and all(c.islower() for c in letters):
        return "lower" if i > 0 else "title"
    return "mixed"


def _with_case(text: str, seen: Counter[str]) -> str:
    """A glyph has one case: lower if it ever sits inside a lower-case word, upper if it stands in capitals or only
    starts words ('?etails' -> 'Details'); ligatures stay lower case."""
    if len(text) != 1 or seen["lower"]:
        return text
    return text.upper() if seen["upper"] or seen["title"] else text


_WORDS: set[str] | None = None


def _form_words() -> set[str]:
    global _WORDS
    if _WORDS is None:
        import json
        from importlib import resources

        data = resources.files("formfill.lexicon").joinpath("data")
        words = json.loads(data.joinpath("form_words.json").read_text(encoding="utf-8"))
        found = {w for lang, ws in words.items() if not lang.startswith("_") for w in ws}
        concepts = json.loads(data.joinpath("concepts.json").read_text(encoding="utf-8"))
        for key, entry in concepts.items():
            if key.startswith("_") or not isinstance(entry, dict):
                continue
            for phrases in entry.values():
                if isinstance(phrases, list):
                    for phrase in phrases:
                        if isinstance(phrase, str):
                            found |= {w.strip(STRIP).lower() for w in phrase.lstrip("=").split()}
        _WORDS = {w for w in found if len(w) >= 2 and all(c.isalpha() for c in w)}
    return _WORDS


# --------------------------------------------------------------------------- the PDF side


def _cid_fonts(doc: pymupdf.Document) -> list[_CIDFont]:
    """Type0 fonts over an embedded TrueType program with Identity-H/V encoding (the ones MuPDF reads as gids)."""
    seen: set[int] = set()
    out: list[_CIDFont] = []
    for page in doc:
        for xref, _ext, kind, *_rest in page.get_fonts(full=True):
            if kind != "Type0" or xref in seen:
                continue
            seen.add(xref)
            if doc.xref_get_key(xref, "Encoding")[1] not in ("/Identity-H", "/Identity-V"):
                continue
            desc = _descendant(doc, xref)
            if desc is None or doc.xref_get_key(desc, "Subtype")[1] != "/CIDFontType2":
                continue
            descriptor = _ref(doc.xref_get_key(desc, "FontDescriptor")[1])
            program = _ref(doc.xref_get_key(descriptor, "FontFile2")[1]) if descriptor else None
            if program is None:
                continue
            kind_map, value = doc.xref_get_key(desc, "CIDToGIDMap")
            cid_to_gid = None
            if kind_map == "xref":
                raw = doc.xref_stream(_ref(value))
                raw = raw[:2 * CODES]
                cid_to_gid = {i // 2: int.from_bytes(raw[i:i + 2], "big") for i in range(0, len(raw) - 1, 2)}
            kind_tu, tu = doc.xref_get_key(xref, "ToUnicode")
            to_unicode = _parse_cmap(doc.xref_stream(_ref(tu))) if kind_tu == "xref" else {}
            out.append(_CIDFont(xref, program, cid_to_gid, to_unicode))
    return out


def _descendant(doc: pymupdf.Document, xref: int) -> int | None:
    kind, value = doc.xref_get_key(xref, "DescendantFonts")
    if kind == "xref":  # an indirect array
        value = doc.xref_object(_ref(value), compressed=True)
    return _ref(value)


def _ref(value: str | None) -> int | None:
    m = re.search(r"(\d+)\s+0\s+R", value or "")
    return int(m.group(1)) if m else None


def _hex_text(h: str) -> str:
    data = bytes.fromhex(h if len(h) % 2 == 0 else "0" + h)
    return data.decode("utf-16-be", errors="replace") if len(data) >= 2 else data.decode("latin-1")


def _parse_cmap(raw: bytes | None) -> dict[int, str]:
    """``bfchar`` / ``bfrange`` entries of a ToUnicode CMap (all three bfrange forms).

    The map comes from the PDF, so it is read within bounds: codes beyond two bytes are skipped, a range never
    steps past U+10FFFF, and the whole map writes at most ``CMAP_BUDGET`` entries (a few hundred ranges of 65 536
    codes each would otherwise keep the page busy for minutes)."""
    text = (raw or b"").decode("latin-1")
    out: dict[int, str] = {}
    budget = CMAP_BUDGET
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", block):
            if (code := int(src, 16)) < CODES and budget > 0:
                out[code], budget = _hex_text(dst), budget - 1
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for lo, hi, rest in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(\[[^\]]*\]|<[0-9A-Fa-f]*>)", block):
            lo_i, hi_i = int(lo, 16), min(int(hi, 16), CODES - 1)
            if lo_i > hi_i or budget <= 0:
                continue
            if rest.startswith("["):
                for i, dst in enumerate(re.findall(r"<([0-9A-Fa-f]*)>", rest)[:min(hi_i - lo_i + 1, budget)]):
                    out[lo_i + i] = _hex_text(dst)
                    budget -= 1
            else:
                first = _hex_text(rest[1:-1])
                last = ord(first[-1]) if first else 0
                count = min(hi_i - lo_i + 1, budget, 0x110000 - last)
                for i in range(count):
                    out[lo_i + i] = first[:-1] + chr(last + i) if first else ""
                budget -= count
    return out


def _cmap(mapping: dict[int, str]) -> bytes:
    """A ToUnicode CMap for two-byte codes (Identity-H)."""
    items = sorted(mapping.items())
    body = []
    for i in range(0, len(items), 100):
        chunk = items[i:i + 100]
        body.append(f"{len(chunk)} beginbfchar")
        body += [f"<{cid:04X}> <{text.encode('utf-16-be').hex().upper()}>" for cid, text in chunk]
        body.append("endbfchar")
    return ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
            "/CMapName /FormFill-Repaired-UCS def\n/CMapType 2 def\n"
            "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n" + "\n".join(body) +
            "\nendcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n").encode("ascii")


# --------------------------------------------------------------------------- the font side


def _outline(font: Any, gid: int) -> str | None:
    """A fingerprint of a glyph's drawing (components resolved), or None for an empty / missing glyph."""
    if font is None or "glyf" not in font or not 0 <= gid < font["maxp"].numGlyphs:
        return None
    glyf = font["glyf"]
    try:
        glyph = glyf[font.getGlyphName(gid)]
        if glyph.numberOfContours == 0:
            return None
        coords, ends, flags = glyph.getCoordinates(glyf)
    except Exception:
        return None
    return hashlib.sha1(repr((list(coords), list(ends), [f & 1 for f in flags])).encode()).hexdigest()


def _identify(font: Any, outlines: dict[int, str | None], same_program: dict[int, str],
              shapes: dict[str, set[str]]) -> dict[int, str]:
    """gid -> text for one embedded TrueType program (see the module docstring for the order of the sources)."""
    count = len(outlines)
    out: dict[int, str] = dict(_own_tables(font))
    for gid in range(1, count):
        if gid in out:
            continue
        if gid in same_program:
            out[gid] = same_program[gid]
        elif outlines[gid] and len(shapes.get(outlines[gid], ())) == 1:
            out[gid] = next(iter(shapes[outlines[gid]]))
    if _mac_order(count, outlines, out):
        for gid in MAC_ASCII:
            out.setdefault(gid, chr(gid + 29))
    for gid in range(1, count):
        if gid not in out and outlines[gid]:
            accented = _accented(font, gid, out)
            if accented:
                out[gid] = accented
    for gid in range(1, count):
        if gid not in out and outlines[gid]:
            bar = _bar(font, gid)
            if bar:
                out[gid] = bar
    for gid in range(1, count):
        if gid not in out:
            out[gid] = UNKNOWN if outlines[gid] else " "  # an invisible glyph reads as a space
    return out


def _bar(font: Any, gid: int) -> str | None:
    """A plain horizontal bar at mid height is a dash; its advance width tells hyphen, en dash or em dash."""
    name = font.getGlyphName(gid)
    got = _points(font["glyf"], name, 0, 0)
    if not got or len(got[1]) != 1 or not 4 <= len(got[0]) <= 8:
        return None
    pts = got[0]
    x0, y0 = min(x for x, _ in pts), min(y for _, y in pts)
    x1, y1 = max(x for x, _ in pts), max(y for _, y in pts)
    w, h, upm = x1 - x0, y1 - y0, font["head"].unitsPerEm
    if h <= 0 or w < 2.5 * h or not 0.12 * upm < (y0 + y1) / 2 < 0.45 * upm:
        return None
    if not all(abs(y - y0) <= 0.1 * h or abs(y - y1) <= 0.1 * h for _, y in pts):
        return None  # not a straight bar (a tilde, a wave)
    advance = font["hmtx"][name][0] / upm
    return "-" if advance < 0.42 else "\u2013" if advance < 0.75 else "\u2014"


COMBINING = {"acute": "\u0301", "grave": "\u0300", "dot": "\u0307", "dieresis": "\u0308", "ring": "\u030a",
             "circumflex": "\u0302", "caron": "\u030c", "ogonek": "\u0328", "cedilla": "\u0327"}
STROKED = {"l": "ł", "L": "Ł"}  # 'ł' has no Unicode decomposition: a stroke through the stem names it directly


def _accented(font: Any, gid: int, known: dict[int, str]) -> str | None:
    """'ś' from a composite glyph 's' + a mark (above, below, or a stroke through 'l'), if the mark's shape names
    the accent unambiguously."""
    glyf = font["glyf"]
    glyph = glyf[font.getGlyphName(gid)]
    if not glyph.isComposite() or len(glyph.components) != 2:
        return None
    order = {name: i for i, name in enumerate(font.getGlyphOrder())}
    parts = [(order.get(c.glyphName, -1), getattr(c, "x", 0), getattr(c, "y", 0)) for c in glyph.components]
    letters = [i for i, (g, _x, _y) in enumerate(parts) if len(known.get(g, "")) == 1 and known[g].isalpha()]
    if len(letters) != 1:  # exactly one component is a known letter (either order: 's' + acute, acute + 's')
        return None
    (base, bx, by), (mark, mx, my) = parts[letters[0]], parts[1 - letters[0]]
    letter = known[base]
    base_box = _box(glyf, font.getGlyphName(base), bx, by)
    kind = _mark_kind(glyf, font.getGlyphName(mark), mx, my, base_box, font["head"].unitsPerEm)
    if kind is None or base_box is None:
        return None
    if kind == "stroke":
        return STROKED.get(letter)
    composed = unicodedata.normalize("NFC", letter + COMBINING[kind])
    return composed if len(composed) == 1 else None


def _points(glyf: Any, name: str, dx: float, dy: float) -> tuple[list[tuple[float, float]], list[int]] | None:
    try:
        coords, ends, _flags = glyf[name].getCoordinates(glyf)
    except Exception:
        return None
    return [(x + dx, y + dy) for x, y in coords], list(ends)


def _box(glyf: Any, name: str, dx: float, dy: float) -> tuple[float, float, float, float] | None:
    got = _points(glyf, name, dx, dy)
    if not got or not got[0]:
        return None
    pts = got[0]
    return min(x for x, _ in pts), min(y for _, y in pts), max(x for x, _ in pts), max(y for _, y in pts)


def _mark_kind(glyf: Any, name: str, dx: float, dy: float, base: tuple[float, float, float, float] | None,
               upm: int) -> str | None:
    """The accent a mark glyph draws on a letter (``base`` = the letter's box), told by its place and shape."""
    got = _points(glyf, name, dx, dy)
    if not got or not got[0] or base is None:
        return None
    pts, ends = got
    contours, start = [], 0
    for end in ends:
        contours.append(pts[start:end + 1])
        start = end + 1
    box = lambda c: (min(x for x, _ in c), min(y for _, y in c), max(x for x, _ in c), max(y for _, y in c))  # noqa: E731
    x0, y0, x1, y1 = box(pts)
    w, h = x1 - x0, y1 - y0
    bx0, by0, bx1, by1 = base
    base_mid, base_w = (bx0 + bx1) / 2, max(bx1 - bx0, 1)
    if w <= 0 or h <= 0:
        return None
    if y1 <= 0.12 * upm and y0 < 0:  # below the baseline: ogonek hangs at the right, cedilla in the middle
        mid = (x0 + x1) / 2
        if len(contours) != 1:
            return None
        if mid >= base_mid + 0.1 * base_w:
            return "ogonek"
        return "cedilla" if abs(mid - base_mid) <= 0.15 * base_w else None
    if y0 > by0 + 0.2 * (by1 - by0) and y1 < by1 - 0.2 * (by1 - by0) and len(contours) == 1 and w > h:
        return "stroke"  # across the stem, well inside the letter's height: 'l' + stroke = 'ł'
    if y0 < 0.35 * upm:  # neither above the x-height nor below the line: not an accent this module knows
        return None
    if len(contours) == 2:
        (a0, b0, a1, b1), (c0, d0, c1, d1) = box(contours[0]), box(contours[1])
        if (a0 <= c0 and c1 <= a1 and b0 <= d0 and d1 <= b1) or (c0 <= a0 and a1 <= c1 and d0 <= b0 and b1 <= d1):
            return "ring"
        return "dieresis" if a1 < c0 or c1 < a0 else None
    if len(contours) != 1:
        return None
    top = [x for x, y in pts if y >= y1 - 0.15 * h]
    bottom = [x for x, y in pts if y <= y0 + 0.15 * h]
    top_x, bottom_x = sum(top) / len(top), sum(bottom) / len(bottom)
    middle = (x0 + x1) / 2
    if 0.7 <= w / h <= 1.4 and abs(top_x - bottom_x) <= 0.15 * w:
        return "dot"  # round or square, not slanted
    if top_x - bottom_x > 0.15 * w:
        return "acute"
    if bottom_x - top_x > 0.15 * w:
        return "grave"
    if w > 1.3 * h and abs(top_x - middle) < 0.15 * w and min(bottom) < middle - 0.25 * w < middle + 0.25 * w < max(bottom):
        return "circumflex"
    if w > 1.3 * h and abs(bottom_x - middle) < 0.15 * w and min(top) < middle - 0.25 * w < middle + 0.25 * w < max(top):
        return "caron"
    return None


def _own_tables(font: Any) -> dict[int, str]:
    out: dict[int, str] = {}
    order = font.getGlyphOrder()
    if "cmap" in font:
        best = font["cmap"].getBestCmap() or {}
        index = {name: gid for gid, name in enumerate(order)}
        for code, name in sorted(best.items(), reverse=True):  # the lowest code point wins for shared glyphs
            if name in index:
                out[index[name]] = chr(code)
    if "post" in font and getattr(font["post"], "formatType", None) in (1.0, 2.0):
        from fontTools.agl import toUnicode

        for gid, name in enumerate(order):
            if gid not in out and not name.startswith(("glyph", ".")):
                text = toUnicode(name)
                if text:
                    out[gid] = text
    return out


def _mac_order(count: int, outlines: dict[int, str | None], known: dict[int, str]) -> bool:
    """Does this subset keep the Macintosh standard positions for ASCII?"""
    if count > MAX_MAC_SUBSET or count < 98 or outlines.get(3):
        return False
    drawn = [gid for gid in range(4, 98) if outlines.get(gid)]
    if len(drawn) < 5 or len(drawn) > len(range(4, 98)) - 10:  # a dense subset renumbers glyphs in use order
        return False
    checked = [gid for gid in drawn if gid in known]
    agree = sum(1 for gid in checked if known[gid] == chr(gid + 29))
    return not checked or agree >= 0.8 * len(checked)


__all__ = ["repair_text_encoding"]
