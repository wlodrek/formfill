"""Synthetic blank forms drawn the many different ways real forms draw fields."""

from __future__ import annotations

from pathlib import Path

import pymupdf

H = 842.0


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
