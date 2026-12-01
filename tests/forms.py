"""Synthetic blank forms drawn the many different ways real forms draw fields."""

from __future__ import annotations

from pathlib import Path

import pymupdf

H = 842.0
FONT = Path(__file__).resolve().parents[1] / "fonts" / "DejaVuSans-Bold.ttf"


def _y(y_pdf: float) -> float:
    """PDF (bottom-left) y -> MuPDF (top-left) y."""
    return H - y_pdf


def make_generic_form(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=H)
    text = lambda x, y, s, size=10: page.insert_text((x, _y(y)), s, fontsize=size, fontname="helv")  # noqa: E731

    text(50, 800, "APPLICATION FOR A LIBRARY CARD", 14)
    text(50, 780, "A. Applicant", 11)

    # 1. Surname: 15 closed boxes drawn as stroked rectangles
    text(50, 744, "1. Surname / Nazwisko")
    for i in range(15):
        page.draw_rect(pymupdf.Rect(200 + i * 18, _y(756), 218 + i * 18, _y(738)), color=(0, 0, 0), width=0.6)

    # 2. First name: open comb, vertical ticks on a base line
    text(50, 714, "2. First name / Imie")
    page.draw_line((200, _y(708)), (200 + 12 * 17, _y(708)), color=(0, 0, 0), width=0.6)
    for i in range(13):
        page.draw_line((200 + i * 17, _y(708)), (200 + i * 17, _y(720)), color=(0, 0, 0), width=0.6)

    # 3. Date of birth: dd . mm . yyyy as three separate box rows with printed dots between them
    text(50, 684, "3. Date of birth")
    x = 200.0
    for n, sep in ((2, "."), (2, "."), (4, None)):
        for i in range(n):
            page.draw_rect(pymupdf.Rect(x + i * 16, _y(696), x + 16 + i * 16, _y(678)), color=(0, 0, 0), width=0.6)
        x += n * 16
        if sep:
            text(x + 3, 682, sep, 12)
            x += 10
    text(205, 668, "dd        mm        yyyy", 7)

    # 4. Postal code: 6 boxes, the dash is printed inside the third box
    text(50, 644, "4. Postal code")
    for i in range(6):
        page.draw_rect(pymupdf.Rect(200 + i * 16, _y(656), 216 + i * 16, _y(638)), color=(0, 0, 0), width=0.6)
    text(237, 643, "-", 12)

    # 5. Gender: two checkboxes, labels to the right
    text(50, 610, "5. Gender:")
    page.draw_rect(pymupdf.Rect(200, _y(616), 210, _y(606)), color=(0, 0, 0), width=0.6)
    text(214, 608, "Female")
    page.draw_rect(pymupdf.Rect(280, _y(616), 290, _y(606)), color=(0, 0, 0), width=0.6)
    text(294, 608, "Male")

    # 6. Address on an underscore leader
    text(50, 570, "6. Address: ______________________________________________________________")

    # 7. E-mail on a solid vector line
    text(50, 532, "7. E-mail")
    page.draw_line((150, _y(530)), (520, _y(530)), color=(0, 0, 0), width=0.5)

    # 8. Remarks: three dashed writing lines
    text(50, 500, "8. Remarks")
    for i in range(3):
        y = 480 - i * 18
        page.draw_line((50, _y(y)), (540, _y(y)), color=(0, 0, 0), width=0.5, dashes="[1 1] 0")

    # 9. Framed box for the library card number (office use)
    text(50, 380, "9. Card number (office use only)")
    page.draw_rect(pymupdf.Rect(250, _y(392), 450, _y(372)), color=(0, 0, 0), width=0.8)

    doc.save(path)
    doc.close()
    return path


def make_glyph_id_form(path: Path) -> Path:
    """A PDF whose heading font says nothing about its characters, like Adobe Illustrator exports of public forms:
    Type0 / Identity-H over a TrueType subset in the Macintosh standard glyph order, no ToUnicode, no cmap, no post.
    MuPDF reads 'Zgłoszenie' as '=J…' (glyph ids). 'ł', 'Ł', 'ß', 'Ø', 'ę', the fi/ffi ligatures and the en dash are
    single glyphs outside the ASCII range; 'ś' (s + acute) and 'ą' (a + ogonek) are composites. Below, in a normal
    font, the form also prints 'zgłoszenie' - readable context."""
    import io

    from fontTools import subset
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.standardGlyphOrder import standardGlyphOrder
    from fontTools.ttLib.tables._g_l_y_f import Glyph

    heading = ["Zgłoszenie pobytu", "Wpisz, jeśli trzeba", "Straße Ølqz", "WYPEŁNIAJ się ząb", "\ufb01rst name, o\ufb03cial",
               "City \u2013 district"]
    font = TTFont(FONT)
    options = subset.Options()
    options.glyph_names = True
    options.layout_features = []
    options.notdef_outline = True
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes={ord(c) for line in heading for c in line})
    subsetter.subset(font)
    glyf, hmtx = font["glyf"], font["hmtx"]
    used = font.getGlyphOrder()
    order = list(standardGlyphOrder[:98])  # the ASCII glyphs at their Macintosh positions, the unused ones empty
    order += [name for name in used if name not in order]
    for name in order:
        if name not in glyf.glyphs:
            glyf.glyphs[name] = Glyph()
            hmtx.metrics[name] = (0, 0)
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    glyphs = font.getGlyphSet()
    pen = TTGlyphPen(glyphs)
    glyphs["eogonek"].draw(pen)  # 'ę' as one drawing, not 'e' + ogonek: only the word 'się' can name it
    glyf["eogonek"] = pen.glyph()
    for name in used:  # a different cut of the typeface: no outline equals the readable DejaVu's
        g = glyf[name]  # (decompiled on access)
        if g.numberOfContours > 0:
            g.coordinates.translate((1, 0))
    for table in ("GSUB", "GPOS", "GDEF", "kern", "hdmx", "LTSH", "VDMX"):
        if table in font:
            del font[table]
    font.setGlyphOrder(order)
    glyf.glyphOrder = order
    buf = io.BytesIO()
    font.save(buf)
    mac_font = buf.getvalue()

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=H)
    page.insert_font(fontname="mac", fontbuffer=mac_font)
    page.insert_font(fontname="dv", fontfile=str(FONT))
    for i, line in enumerate(heading):
        page.insert_text((50, _y(790 - 36 * i)), line, fontsize=16 - i, fontname="mac")
    page.insert_text((50, _y(520)), "Dane do zgłoszenie: Nazwisko", fontsize=10, fontname="dv")
    page.draw_line((200, _y(480)), (450, _y(480)), width=0.6)
    page.insert_text((50, _y(482)), "Nazwisko", fontsize=10, fontname="dv")

    for xref, *_rest in page.get_fonts(full=True):  # now take the font's character knowledge away
        if "mac" in doc.xref_get_key(xref, "BaseFont")[1].lower() or doc.xref_get_key(xref, "ToUnicode")[0] == "xref":
            desc = doc.xref_get_key(xref, "DescendantFonts")[1]
            desc_xref = int(desc.strip("[] ").split()[0]) if desc.strip("[] ") else 0
            fd = doc.xref_get_key(desc_xref, "FontDescriptor")[1]
            ff = doc.xref_get_key(int(fd.split()[0]), "FontFile2")[1] if fd != "null" else "null"
            if ff == "null":
                continue
            ff_xref = int(ff.split()[0])
            program = TTFont(io.BytesIO(doc.xref_stream(ff_xref)))
            if len(program.getGlyphOrder()) > 300:
                continue  # the readable DejaVu font (thousands of glyphs): keep it as it is
            for table in ("cmap", "post"):
                if table in program:
                    del program[table]
            out = io.BytesIO()
            program.save(out)
            doc.update_stream(ff_xref, out.getvalue())
            doc.xref_set_key(xref, "ToUnicode", "null")
    doc.save(path)
    return path
