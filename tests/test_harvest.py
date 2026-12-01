"""Data harvester: values come back out of PDFs filled elsewhere; blank forms yield nothing."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from formfill.cli import main
from formfill.harvest import harvest
from tests.conftest import WOJEWODA
from tests.forms import make_generic_form


def test_blank_forms_have_no_values(tmp_path):
    assert harvest(WOJEWODA / "template.pdf").items == []
    assert harvest(make_generic_form(tmp_path / "g.pdf")).items == []


def test_overlay_filled_form_gives_back_its_data(tmp_path, capsys):
    filled = tmp_path / "filled.pdf"
    assert main(["fill", "--manifest", str(WOJEWODA / "manifest.json"),
                 "--data", str(WOJEWODA / "fixtures" / "synthetic.json"), "--output", str(filled)]) == 0
    result = harvest(filled)
    assert result.title.startswith("WNIOSEK O WPISANIE ZAPROSZENIA")
    profile = result.profile()
    synthetic = json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))
    inviter, guest = synthetic["inviter"], synthetic["guest"]
    assert profile["person"]["surname"] == inviter["surname"].upper()
    assert profile["person"]["birth_date"] == inviter["birth_date"]
    assert profile["person"]["address"]["postal_code"] == inviter["address"]["postal_code"]
    assert profile["person_2"]["surname"] == guest["surname"].upper()
    assert profile["person_2"]["sex"] == "female" and profile["person_2"]["birth_date"] == guest["birth_date"]
    assert profile["person_2"]["address_2"]["city"] == guest["address_in_poland"]["city"].upper()
    assert all(it.label for it in result.items if it.kind == "comb"), "labels come from the printed form only"

    out = tmp_path / "profile.json"
    assert main(["harvest", str(filled), "--output", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["person"]["surname"] == inviter["surname"].upper()
    assert "values ->" in capsys.readouterr().out


def test_acroform_widgets_and_text_notes(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 100), "Surname", fontsize=10)
    page.insert_text((80, 180), "Female", fontsize=10)
    page.insert_text((80, 210), "Male", fontsize=10)
    page.insert_text((50, 252), "City", fontsize=10)
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.rect, w.field_value = "f1", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(200, 88, 400, 104), "Kowalska"
    page.add_widget(w)
    for name, y, on in [("female", 170, True), ("male", 200, False)]:
        box = pymupdf.Widget()
        box.field_name, box.field_type, box.rect, box.field_value = name, pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.Rect(60, y, 72, y + 12), on
        page.add_widget(box)
    page.add_freetext_annot(pymupdf.Rect(200, 240, 400, 256), "Warszawa", fontsize=10)
    doc.save(tmp_path / "acro.pdf")

    result = harvest(tmp_path / "acro.pdf")
    assert [(i.source, i.label, i.value) for i in result.items] == [
        ("acroform", "Surname", "Kowalska"), ("acroform", "Female", True), ("annotation", "City", "Warszawa")]
    assert result.profile()["person"] == {"surname": "Kowalska", "sex": "female", "address": {"city": "Warszawa"}}


# --------------------------------------------------------------------------- Sprint 4.1


def _page_chars(tmp_path, draw) -> list:
    from formfill.geometry.primitives import scan_page

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    draw(page)
    doc.save(tmp_path / "t.pdf")
    with pymupdf.open(tmp_path / "t.pdf") as doc:
        return scan_page(doc[0]).chars


@pytest.mark.parametrize("text", ["WOJEWODA POMORSKI", "WIZYTA RODZINNA", "Grano Hotel : UL. PSZENNA 3, 80-749 Gdansk",
                                  "0 (BRAK)"])
def test_words_keep_their_spaces(tmp_path, text):
    """A normal space is ~0.2 glyph heights wide: narrower than the old 0.25 threshold, so words glued together."""
    from formfill.harvest import _text_of

    chars = _page_chars(tmp_path, lambda p: p.insert_text((60, 100), text, fontname="helv", fontsize=10))
    assert all(c.c.strip() for c in chars), "spaces are not kept as glyphs"
    assert _text_of(chars) == text


def test_word_gaps_without_space_glyphs():
    """Glyphs positioned word by word (no space character) are split by the gap alone; kerning gaps are not."""
    from formfill.geometry.primitives import Char
    from formfill.harvest import _text_of

    def word(text, x, gap_after=0.1):
        out = []
        for c in text:
            out.append(Char(c, (x, 100, x + 7, 112)))
            x += 7 + gap_after
        return out, x

    first, x = word("WIZYTA", 60)
    second, _ = word("RODZINNA", x - 0.1 + 0.2 * 12)  # a typeset space: ~0.2 glyph heights
    assert _text_of(first + second) == "WIZYTA RODZINNA"
    tight, x = word("AB", 60)
    kerned, _ = word("CD", x - 0.1 + 0.05 * 12)
    assert _text_of(tight + kerned) == "ABCD"


def test_spaces_survive_a_real_fill_and_harvest(tmp_path):
    filled = tmp_path / "filled.pdf"
    data = json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))
    data["authority"]["name"] = "WOJEWODA POMORSKI"
    data["visit"]["purpose"] = "WIZYTA RODZINNA"
    (tmp_path / "data.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert main(["fill", "--manifest", str(WOJEWODA / "manifest.json"), "--data", str(tmp_path / "data.json"),
                 "--output", str(filled)]) == 0
    values = {it.value for it in harvest(filled).items}
    assert {"WOJEWODA POMORSKI", "WIZYTA RODZINNA"} <= values


def test_numbered_writing_lines_are_separate_fields():
    """'Załączniki do wniosku' 1.–10. on page 4: ten one-line answers with the heading as label, not one paragraph."""
    from formfill.geometry.detector import _detect_page
    from formfill.geometry.primitives import scan_page

    with pymupdf.open(WOJEWODA / "template.pdf") as doc:
        cands = _detect_page(scan_page(doc[3]))
    numbered = [c for c in cands if "Załączniki do wniosku" in c.label]
    assert [c.label.split(".")[0] for c in numbered] == [str(n) for n in range(1, 11)]
    assert all(c.kind == "text" for c in numbered)
    assert all(not c.label.startswith(("1.", "2.")) or "(załącza" not in c.label for c in numbered)
    assert any(c.kind == "multiline" and c.label.startswith("III. Cel pobytu") for c in cands), "real paragraphs stay"


def test_attachments_fill_harvest_and_move_to_another_form(tmp_path):
    from formfill.auto.pipeline import auto_fill
    from formfill.binder import HeuristicBinder
    from formfill.profile import profile_paths

    template = WOJEWODA / "template.pdf"
    data = json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))
    data["attachments"] = ["Kopia paszportu", "Akt notarialny – tytuł prawny do lokalu", "Zaświadczenie o dochodach"]
    filled = tmp_path / "filled.pdf"
    result = auto_fill(template, json.dumps(data, ensure_ascii=False), filled, HeuristicBinder())
    drawn = {f.key: f.value for f in result.fields if f.key.startswith("attachments.") and f.status == "filled"}
    assert drawn == {"attachments.1": data["attachments"][0], "attachments.2": data["attachments"][1],
                     "attachments.3": data["attachments"][2]}

    profile = harvest(filled).profile()
    paths = profile_paths(profile)
    assert [paths[k] for k in ("visit.attachment", "visit.attachment_2", "visit.attachment_3")] == \
        [a.upper() for a in data["attachments"]]

    again = auto_fill(template, json.dumps(profile, ensure_ascii=False), tmp_path / "again.pdf", HeuristicBinder())
    assert {f.key: f.value for f in again.fields if f.key.startswith("attachments.") and f.value} == {
        "attachments.1": "KOPIA PASZPORTU", "attachments.2": "AKT NOTARIALNY – TYTUŁ PRAWNY DO LOKALU",
        "attachments.3": "ZAŚWIADCZENIE O DOCHODACH"}


# --------------------------------------------------------------------------- Sprint 4.1b: extraction quality


@pytest.mark.parametrize("ink, expected", [("0", "230017"), ("-", "23-017"), ("", "23-017")])
def test_ink_over_a_printed_separator_belongs_to_the_value(ink, expected):
    """A 6-digit Belarusian code in the Polish XX-XXX grid: the third digit sits on the printed '-' cell."""
    from formfill.geometry.models import Candidate, CombSegment
    from formfill.geometry.primitives import Char
    from formfill.harvest import _read

    a = CombSegment(edges_x=[0, 10, 20], y=0, cell_h=10)
    b = CombSegment(edges_x=[30, 40, 50, 60], y=0, cell_h=10)
    comb = Candidate(id="", kind="comb", page=1, box=(0, 0, 60, 10), segments=[a, b], separators=["-"])
    cell = lambda c, x: Char(c, (x + 2, 1, x + 8, 9))  # noqa: E731
    fill = [cell("2", 0), cell("3", 10), cell("0", 30), cell("1", 40), cell("7", 50)] + ([cell(ink, 20)] if ink else [])
    used: set[int] = set()
    assert _read(comb, fill, used, []) == expected
    assert used == set(range(len(fill))), "nothing is left over to become a stray unlabelled value"


def test_blanks_inside_a_sentence_get_the_words_before_them():
    """'Zapraszam … na okres od ______ do ______': both blanks are labelled and mean date_from / date_to."""
    from formfill.geometry.detector import _detect_page
    from formfill.geometry.primitives import scan_page
    from formfill.lexicon import lexicon

    with pymupdf.open(WOJEWODA / "template.pdf") as doc:
        cands = _detect_page(scan_page(doc[3]))
    row = sorted((c for c in cands if c.kind == "text" and 470 < c.box[1] < 480), key=lambda c: c.box[0])
    assert [c.label for c in row] == ["Zapraszam wyżej wymienionego cudzoziemca na okres od",
                                      "Zapraszam wyżej wymienionego cudzoziemca na okres od … do"]
    assert [lexicon().match(c.label).concept for c in row] == ["visit.date_from", "visit.date_to"]


def test_harvested_visit_dates_reach_the_profile_as_iso(tmp_path):
    filled = tmp_path / "filled.pdf"
    assert main(["fill", "--manifest", str(WOJEWODA / "manifest.json"),
                 "--data", str(WOJEWODA / "fixtures" / "synthetic.json"), "--output", str(filled)]) == 0
    result = harvest(filled)
    visit = json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))["visit"]
    assert result.profile()["visit"]["date_from"] == visit["date_from"]
    assert result.profile()["visit"]["date_to"] == visit["date_to"]
    assert all(it.label for it in result.items), "every harvested value has a label"
    synthetic = json.loads((WOJEWODA / "fixtures" / "synthetic.json").read_text(encoding="utf-8"))
    person = result.profile()["person"]
    assert person["surname"] == synthetic["inviter"]["surname"], "two rows of cells read back as one surname"
    assert person["address"]["city"] == synthetic["inviter"]["address"]["city"]
    assert person["financial_means"] == synthetic["inviter"]["financial_means"]
    assert result.profile()["visit"]["application_date"] == synthetic["application"]["date"]


# --------------------------------------------------------------------------- Sprint 4.2: 'UMOWA NAJMU' on a dotted line


DEJAVU = Path(__file__).resolve().parents[1] / "fonts" / "DejaVuSans-Bold.ttf"
ROWS = ["Nazwisko / Surname:", "Imię / Name:", "1. Tytuł prawny do lokalu / Legal title:"]


def _dotted_form(path, *, leader: str, fill=(), cut: tuple[float, float] | None = None, gap_word: str = ""):
    """A small form: printed labels and dotted writing lines (DejaVu, black); ``fill`` is typed text on top in
    another font and colour, glyph by glyph (to reproduce kerning overlaps). ``cut`` = (x0, x1) leaves a gap in
    the third dotted line, optionally holding a printed ``gap_word``."""
    font = pymupdf.Font(fontfile=str(DEJAVU))
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname="dv", fontfile=str(DEJAVU))
    write = lambda x, y, t: page.insert_text((x, y), t, fontname="dv", fontsize=9)  # noqa: E731
    dot = font.text_length(leader, fontsize=9)
    for i, label in enumerate(ROWS):
        y = 200 + 40 * i
        write(60, y, label)
        if cut is None or i < 2:
            write(280, y, leader * int(250 / dot))
        else:
            write(280, y, leader * int((cut[0] - 280) / dot))
            write(cut[1], y, leader * int((530 - cut[1]) / dot))
            if gap_word:
                write((cut[0] + cut[1]) / 2 - 6, y, gap_word)
    for x, y, glyph in fill:
        page.insert_text((x, y), glyph, fontname="tiro", fontsize=10, color=(0.06, 0.22, 0.53))
    doc.save(path)
    return path


def _typed(text: str, x: float, y: float, overlap: float = 0.2) -> list[tuple[float, float, str]]:
    """Glyph positions with a slight overlap between letters, as tight kerning ('WA', 'OW') produces."""
    out = []
    for ch in text:
        if ch != " ":
            out.append((x, y, ch))
        x += pymupdf.get_text_length(ch, fontname="tiro", fontsize=10) - (0 if ch == " " else overlap)
    return out


def _typed_end(text: str, x: float) -> float:
    return _typed(text + "|", x, 0)[-1][0]


@pytest.mark.parametrize("leader", ["…", "«"])  # '«': the ellipsis glyph after macOS re-saved the PDF
def test_typed_words_on_a_dotted_line_are_one_value(tmp_path, leader):
    fill = _typed("KOWALSKA", 290, 197) + _typed("ANNA", 290, 237) + _typed("UMOWA NAJMU", 290, 277)
    result = harvest(_dotted_form(tmp_path / "f.pdf", leader=leader, fill=fill))
    values = {it.label.split(" /")[0]: it.value for it in result.items}
    assert values == {"Nazwisko": "KOWALSKA", "Imię": "ANNA", "1. Tytuł prawny do lokalu": "UMOWA NAJMU"}


def test_one_guillemet_is_text_not_a_writing_line(tmp_path):
    from formfill.geometry.primitives import scan_page

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_font(fontname="dv", fontfile=str(DEJAVU))
    page.insert_text((60, 100), "«M» – pour un homme, «K» – pour une femme", fontname="dv", fontsize=9)
    doc.save(tmp_path / "q.pdf")
    with pymupdf.open(tmp_path / "q.pdf") as doc:
        scan = scan_page(doc[0])
    assert not scan.text_leaders and "«M»" in scan.lines[0].text


def test_dotted_line_cut_by_typed_text_is_stitched(tmp_path):
    """Some tools cut the dots around the typed words: once the typed text is removed it is one line again."""
    end = _typed_end("UMOWA NAJMU", 312)
    fill = _typed("KOWALSKA", 290, 197) + _typed("ANNA", 290, 237) + _typed("UMOWA NAJMU", 312, 277)
    result = harvest(_dotted_form(tmp_path / "cut.pdf", leader=".", fill=fill, cut=(310, end + 2)))
    assert [it.value for it in result.items if "Tytuł" in it.label] == ["UMOWA NAJMU"]
    assert all(it.label for it in result.items)


def test_printed_words_between_dots_keep_two_blanks(tmp_path):
    from formfill.geometry.detector import _detect_page
    from formfill.geometry.primitives import scan_page

    with pymupdf.open(_dotted_form(tmp_path / "two.pdf", leader=".", cut=(350, 380), gap_word="do")) as doc:
        cands = _detect_page(scan_page(doc[0]))
    row = [c for c in cands if 555 < c.box[1] < 570]
    assert len(row) == 2, "'…… do ……' are two blanks"


def test_paragraph_tail_label_reads_from_its_beginning():
    from formfill.geometry.detector import _detect_page
    from formfill.geometry.primitives import scan_page
    from formfill.lexicon import lexicon

    with pymupdf.open(WOJEWODA / "template.pdf") as doc:
        page1, page2 = (_detect_page(scan_page(doc[i])) for i in (0, 1))
    assert any(c.label.startswith("Liczba osób pozostających na utrzymaniu") for c in page2)
    surname_rows = [c for c in page1 if c.kind == "comb" and lexicon().match(c.label)
                    and lexicon().match(c.label).concept == "person.surname"]
    assert len(surname_rows) == 1, "the second row of the 'Nazwisko' comb continues it, it is not another surname"


@pytest.mark.parametrize("make", ["generic", "wojewoda"])
def test_reusing_the_harvest_scans_detects_exactly_the_same_layout(make, tmp_path):
    """prepare() hands the harvester's raw page scans to the detector (no second scan): same result as a fresh run."""
    from formfill.geometry.detector import detect_layout
    from tests.conftest import WOJEWODA
    from tests.forms import make_generic_form

    pdf = (make_generic_form(tmp_path / "f.pdf") if make == "generic" else WOJEWODA / "template.pdf").read_bytes()
    result = harvest(pdf)
    assert result.scans and not result.items
    assert detect_layout(pdf, result.scans).model_dump() == detect_layout(pdf).model_dump()
