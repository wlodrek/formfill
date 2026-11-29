#!/usr/bin/env python3
"""Porting aid (stage 1): build the wojewoda manifest from the template's vector ticks.

Semantics (which field is where, bind paths) come from the legacy Swift script and the form labels;
geometry (divider centre lines, cell bottoms, heights) is measured from the PDF itself.
Prototype of the stage-2 GeometryExtractor.

    python tools/build_wojewoda_manifest.py .
"""
import hashlib
import json
import sys
from pathlib import Path

import pymupdf

ROOT = Path(sys.argv[1])
TPL_DIR = ROOT / "templates/pl.wojewoda.zaproszenie"
PDF = TPL_DIR / "template.pdf"
doc = pymupdf.open(PDF)

_tick_cache = {}


def ticks(page):
    if page not in _tick_cache:
        p = doc[page - 1]
        H = p.rect.height
        out = set()
        for d in p.get_drawings():
            r = d["rect"]
            if r.width < 1.2 and 8 < r.height < 14:
                out.add((round(r.x0, 3), round(r.x1, 3), round(H - r.y1, 2), round(r.height, 2)))
        _tick_cache[page] = sorted(out)
    return _tick_cache[page]


def row(page, y, xlo, xhi):
    ts = [t for t in ticks(page) if abs(t[2] - y) < 0.05 and xlo <= t[0] <= xhi]
    dedup = []
    for t in ts:
        if not dedup or t[0] - dedup[-1][0] > 0.2:
            dedup.append(t)
    edges = [round((t[0] + t[1]) / 2, 2) for t in dedup]
    hs = {t[3] for t in dedup}
    assert len(hs) == 1, (page, y, hs)
    return edges, dedup[0][2], hs.pop()


def x_source(edges):
    n = len(edges) - 1
    pitch = (edges[-1] - edges[0]) / n
    resid = max(abs(e - (edges[0] + i * pitch)) for i, e in enumerate(edges))
    if resid < 0.15:
        return {"x0": edges[0], "pitch": round(pitch, 4), "count": n}, resid
    return {"edges_x": edges}, resid


GRIDS = {}
GRID_EDGES = {}
REPORT = []


def grid(name, page, y, xlo, xhi):
    edges, _, h = row(page, y, xlo, xhi)
    src, resid = x_source(edges)
    GRIDS[name] = {"page": page, **src, "cell_h": h}
    GRID_EDGES[name] = edges
    REPORT.append((name, len(edges) - 1, "parametric" if "x0" in src else "explicit", round(resid, 3)))


def comb_on_grid(gname, page, y, xlo, xhi, count=None):
    edges, bottom, h = row(page, y, xlo, xhi)
    ref = GRID_EDGES[gname][: len(edges)]
    dev = max(abs(a - b) for a, b in zip(edges, ref))
    assert dev < 0.15, (gname, y, dev)
    g = {"grid": gname, "y": bottom}
    if count:
        g["count"] = count
    if abs(h - GRIDS[gname]["cell_h"]) > 0.02:
        g["cell_h"] = h
    return g


def comb_local(page, y, xlo, xhi, slice_=None):
    edges, bottom, h = row(page, y, xlo, xhi)
    if slice_:
        edges = edges[slice_[0] : slice_[1] + 1]
    src, _ = x_source(edges)
    return {"page": page, **src, "y": bottom, "cell_h": h}


# ----------------------------------------------------------------------------- grids
grid("p1.surname", 1, 271.24, 200, 545)
grid("p1.main", 1, 233.63, 200, 545)
grid("p2.main", 2, 727.24, 200, 545)
grid("p3.main", 3, 731.90, 200, 545)
grid("p3.address", 3, 249.87, 200, 545)

ISO_DATE = r"^(?<rok>\d{4})-(?<mies>\d{2})-(?<dzien>\d{2})$"

F = {}


def date_comb(page, y, xlo, xhi):
    """'rok / miesiąc / dzień' cells: 4 + printed '/' + 2 + printed '/' + 2."""
    return {"rok": comb_local(page, y, xlo, xhi, (0, 4)), "mies": comb_local(page, y, xlo, xhi, (5, 7)),
            "dzien": comb_local(page, y, xlo, xhi, (8, 10))}


# ----------------------------------------------------------------------------- page 1
# Fields follow the printed form only: no field is added where the paper has no line or cells (the header
# caption reads '(miejsce i data …)', but only the date has cells).
# One date, written twice: in the header (date of filing) and next to the inviter's signature on page 6.
F["p1.data_zlozenia"] = {"type": "composite", "bind": "application.date",
                         "label": "Data złożenia wniosku (rok / miesiąc / dzień)",
                         "hint": "ISO date YYYY-MM-DD; also printed next to the signature on page 6",
                         "pattern": ISO_DATE, "parts": date_comb(1, 654.23, 350, 545)}
F["p1.organ"] = {"type": "text", "bind": "authority.name", "required": True,
                 "label": "Do / nazwa organu, do którego jest składany wniosek",
                 "page": 1, "rect": [92.0, 385.6, 441.9, 13.0]}
F["p1.typ_zapraszajacego"] = {"type": "radio", "bind": "inviter.kind", "required": True,
                              "label": "Osoba fizyczna / Osoba prawna lub jednostka organizacyjna",
                              "options": {"osoba_fizyczna": {"page": 1, "rect": [55.93, 291.32, 22.38, 19.81]},
                                          "osoba_prawna": {"page": 1, "rect": [207.51, 291.32, 22.48, 19.81]}}}
F["p1.nazwisko"] = {"type": "comb", "bind": "inviter.surname", "required": True,
                    "label": "1. Nazwisko lub firma albo nazwa", **comb_on_grid("p1.surname", 1, 271.24, 200, 545),
                    "continuation": [comb_on_grid("p1.main", 1, 251.15, 200, 545)]}
F["p1.imiona"] = {"type": "comb", "bind": "inviter.given_names", "required": True,
                  "label": "2. Imię (imiona)", **comb_on_grid("p1.main", 1, 233.63, 200, 545),
                  "continuation": [comb_on_grid("p1.main", 1, 210.47, 200, 545)]}
F["p1.data_urodzenia"] = {"type": "composite", "bind": "inviter.birth_date", "required": True,
                          "label": "3. Data urodzenia (rok / miesiąc / dzień)",
                          "hint": "ISO date YYYY-MM-DD", "pattern": ISO_DATE,
                          "parts": {"rok": comb_local(1, 193.17, 200, 400, (0, 4)),
                                    "mies": comb_local(1, 193.17, 200, 400, (5, 7)),
                                    "dzien": comb_local(1, 193.17, 200, 400, (8, 10))}}
F["p1.miejsce_urodzenia"] = {"type": "comb", "bind": "inviter.birth_place", "label": "4. Miejsce urodzenia",
                             **comb_on_grid("p1.main", 1, 163.21, 200, 545),
                             "continuation": [comb_on_grid("p1.main", 1, 140.61, 200, 545)]}
F["p1.obywatelstwo"] = {"type": "comb", "bind": "inviter.citizenship", "label": "5. Obywatelstwo",
                        **comb_on_grid("p1.main", 1, 118.57, 200, 545)}

# ----------------------------------------------------------------------------- page 2
F["p2.miejscowosc"] = {"type": "comb", "bind": "inviter.address.city", "required": True,
                       "label": "I.1. Miejscowość", **comb_on_grid("p2.main", 2, 727.24, 200, 545),
                       "continuation": [comb_on_grid("p2.main", 2, 709.94, 200, 545)]}
F["p2.ulica"] = {"type": "comb", "bind": "inviter.address.street", "label": "I.2. Ulica",
                 **comb_on_grid("p2.main", 2, 692.64, 200, 545)}
F["p2.numer_domu"] = {"type": "comb", "bind": "inviter.address.house_number", "required": True,
                      "label": "I.3. Numer domu", **comb_on_grid("p2.main", 2, 675.34, 200, 260, count=3)}
F["p2.numer_mieszkania"] = {"type": "comb", "bind": "inviter.address.apartment_number",
                            "label": "I.4. Numer mieszkania", **comb_local(2, 675.34, 315, 395)}
F["p2.kod_pocztowy"] = {"type": "composite", "bind": "inviter.address.postal_code", "required": True,
                        "label": "I.5. Kod pocztowy", "hint": "the dash is pre-printed in the third cell",
                        "pattern": r"^(?<a>\d{2})-(?<b>\d{3})$",
                        "parts": {"a": comb_local(2, 675.34, 435, 545, (0, 2)),
                                  "b": comb_local(2, 675.34, 435, 545, (3, 6))}}
F["p2.telefon"] = {"type": "comb", "bind": "inviter.phone", "label": "I.6. Numer telefonu",
                   **comb_local(2, 633.76, 200, 545)}
F["p2.dokument_rodzaj"] = {"type": "comb", "bind": "inviter.id_document.type",
                           "label": "II. Rodzaj dokumentu", **comb_local(2, 572.60, 200, 545)}
F["p2.dokument_seria"] = {"type": "comb", "bind": "inviter.id_document.series", "label": "II. Seria",
                          **comb_local(2, 543.41, 100, 160)}
F["p2.dokument_numer"] = {"type": "comb", "bind": "inviter.id_document.number", "label": "II. Numer",
                          **comb_local(2, 543.41, 200, 545)}
F["p2.regon"] = {"type": "comb", "bind": "inviter.regon", "label": "II. Numer REGON",
                "hint": "only for a company or organisation: 9 or 14 digits",
                **comb_local(2, 513.95, 200, 545)}
F["p2.mozliwosci"] = {"type": "multiline", "bind": "inviter.financial_means", "style": "free_compact",
                      "label": "III. Możliwości majątkowe i zarobkowe zapraszającego",
                      "page": 2, "x0": 58.0, "x1": 540.3, "lines": [467.7, 454.7], "line_h": 11.0}
F["p2.osoby_na_utrzymaniu"] = {"type": "text", "bind": "inviter.dependents_count",
                               "label": "III. Liczba osób pozostających na utrzymaniu",
                               "page": 2, "rect": [232.0, 417.2, 304.5, 12.0]}
F["p2.lokal_zapraszajacego"] = {"type": "checkbox", "bind": "inviter.housing.own_dwelling",
                                "label": "IV. Lokal mieszkalny zapraszającego",
                                "page": 2, "rect": [75.74, 356.37, 12.72, 11.22]}
F["p2.tytul_prawny"] = {"type": "text", "bind": "inviter.housing.legal_title", "style": "free_compact",
                        "label": "IV.1. Tytuł prawny do lokalu", "page": 2, "rect": [200.0, 330.6, 335.7, 12.0]}
F["p2.powierzchnia"] = {"type": "comb", "bind": "inviter.housing.area_m2", "align": "right",
                        "label": "IV.2. Powierzchnia użytkowa lokalu (m²)", **comb_local(2, 307.86, 425, 505)}
F["p2.zameldowani_na_stale"] = {"type": "comb", "bind": "inviter.housing.registered_permanent", "align": "right",
                                "label": "IV.3. Liczba osób zameldowanych — na stałe",
                                **comb_local(2, 280.24, 305, 345)}
F["p2.zameldowani_czasowo"] = {"type": "comb", "bind": "inviter.housing.registered_temporary", "align": "right",
                               "label": "IV.3. Liczba osób zameldowanych — czasowo",
                               **comb_local(2, 280.24, 420, 455)}
F["p2.inne_miejsce"] = {"type": "checkbox", "bind": "inviter.housing.other_place",
                        "label": "IV. Inne miejsce zakwaterowania (proszę określić)",
                        "page": 2, "rect": [75.74, 229.52, 12.72, 12.28]}
F["p2.inne_miejsce_opis"] = {"type": "multiline", "bind": "inviter.housing.other_place_description",
                             "style": "free_compact", "label": "IV. Inne miejsce zakwaterowania — opis",
                             "page": 2, "x0": 58.0, "x1": 540.3, "lines": [216.9, 203.1], "line_h": 11.0}
F["p2.zaproszeni_w_roku"] = {"type": "text", "bind": "inviter.invitations_last_year", "style": "free_compact",
                             "label": "V. Liczba cudzoziemców zaproszonych w ciągu roku",
                             "page": 2, "rect": [58.0, 152.8, 475.7, 12.0]}

# ----------------------------------------------------------------------------- page 3
F["p3.nazwisko"] = {"type": "comb", "bind": "guest.surname", "required": True, "label": "B.1. Nazwisko",
                    **comb_on_grid("p3.main", 3, 731.90, 200, 545),
                    "continuation": [comb_on_grid("p3.main", 3, 713.66, 200, 545)]}
F["p3.nazwiska_poprzednie"] = {"type": "comb", "bind": "guest.previous_surnames", "label": "B.2. Nazwiska poprzednie",
                               **comb_on_grid("p3.main", 3, 696.36, 200, 545)}
F["p3.imiona"] = {"type": "comb", "bind": "guest.given_names", "required": True, "label": "B.3. Imię (imiona)",
                  **comb_on_grid("p3.main", 3, 670.58, 200, 545)}
F["p3.imie_ojca"] = {"type": "comb", "bind": "guest.father_name", "label": "B.4. Imię ojca",
                     **comb_on_grid("p3.main", 3, 647.63, 200, 545)}
F["p3.plec"] = {"type": "comb", "bind": "guest.sex", "required": True, "enum": ["K", "M"],
                "label": "B.5. Płeć", "hint": "K = kobieta, M = mężczyzna", **comb_local(3, 630.10, 200, 230)}
F["p3.data_urodzenia"] = {"type": "composite", "bind": "guest.birth_date", "required": True,
                          "label": "B.6. Data urodzenia (rok / miesiąc / dzień)", "hint": "ISO date YYYY-MM-DD",
                          "pattern": ISO_DATE,
                          "parts": {"rok": comb_local(3, 612.81, 200, 400, (0, 4)),
                                    "mies": comb_local(3, 612.81, 200, 400, (5, 7)),
                                    "dzien": comb_local(3, 612.81, 200, 400, (8, 10))}}
F["p3.miejsce_urodzenia"] = {"type": "comb", "bind": "guest.birth_place", "label": "B.7. Miejsce urodzenia",
                             **comb_on_grid("p3.main", 3, 579.55, 200, 545)}
F["p3.kraj_urodzenia"] = {"type": "comb", "bind": "guest.birth_country", "label": "B.8. Kraj urodzenia",
                          **comb_on_grid("p3.main", 3, 553.04, 200, 545)}
F["p3.obywatelstwo"] = {"type": "comb", "bind": "guest.citizenship", "required": True, "label": "B.9. Obywatelstwo",
                        **comb_on_grid("p3.main", 3, 519.01, 200, 545)}
F["p3.stopien_pokrewienstwa"] = {"type": "comb", "bind": "guest.relationship",
                                 "label": "B.10. Stopień pokrewieństwa z zapraszającym",
                                 **comb_on_grid("p3.main", 3, 497.19, 200, 545)}
F["p3.dokument_podrozy"] = {"type": "comb", "bind": "guest.travel_document", "required": True,
                            "label": "B.11. Seria i numer dokumentu podróży",
                            **comb_on_grid("p3.main", 3, 463.49, 200, 545)}
# I. Adres zamieszkania (abroad)
F["p3.zagr_miejscowosc"] = {"type": "comb", "bind": "guest.address_abroad.city", "label": "B.I.1. Miejscowość",
                            **comb_on_grid("p3.address", 3, 399.93, 200, 545)}
F["p3.zagr_ulica"] = {"type": "comb", "bind": "guest.address_abroad.street", "label": "B.I.2. Ulica",
                      **comb_on_grid("p3.address", 3, 382.63, 200, 545)}
F["p3.zagr_numer_domu"] = {"type": "comb", "bind": "guest.address_abroad.house_number",
                           "label": "B.I.3. Numer domu", **comb_on_grid("p3.address", 3, 365.33, 200, 325, count=7)}
F["p3.zagr_numer_mieszkania"] = {"type": "comb", "bind": "guest.address_abroad.apartment_number",
                                 "label": "B.I.4. Numer mieszkania", **comb_local(3, 365.33, 415, 545)}
F["p3.zagr_kod_pocztowy"] = {"type": "composite", "bind": "guest.address_abroad.postal_code",
                             "label": "B.I.5. Kod pocztowy",
                             "hint": "the printed grid is XX-XXX; longer foreign codes do not fit",
                             "pattern": r"^(?<a>[0-9A-Z]{2})-?(?<b>[0-9A-Z]{3})$",
                             "parts": {"a": comb_local(3, 332.00, 200, 310, (0, 2)),
                                       "b": comb_local(3, 332.00, 200, 310, (3, 6))}}
F["p3.zagr_kraj"] = {"type": "comb", "bind": "guest.address_abroad.country", "label": "B.I.6. Kraj",
                     **comb_on_grid("p3.address", 3, 313.70, 200, 545)}
# II. Adres w Polsce
F["p3.pl_miejscowosc"] = {"type": "comb", "bind": "guest.address_in_poland.city", "required": True,
                          "label": "B.II.1. Miejscowość", **comb_on_grid("p3.address", 3, 249.87, 200, 545)}
F["p3.pl_ulica"] = {"type": "comb", "bind": "guest.address_in_poland.street", "label": "B.II.2. Ulica",
                    **comb_on_grid("p3.address", 3, 232.57, 200, 545)}
F["p3.pl_numer_domu"] = {"type": "comb", "bind": "guest.address_in_poland.house_number", "required": True,
                         "label": "B.II.3. Numer domu", **comb_on_grid("p3.address", 3, 215.27, 200, 325, count=7)}
F["p3.pl_numer_mieszkania"] = {"type": "comb", "bind": "guest.address_in_poland.apartment_number",
                               "label": "B.II.4. Numer mieszkania", **comb_local(3, 215.27, 415, 545)}
F["p3.pl_kod_pocztowy"] = {"type": "composite", "bind": "guest.address_in_poland.postal_code", "required": True,
                           "label": "B.II.5. Kod pocztowy", "pattern": r"^(?<a>\d{2})-(?<b>\d{3})$",
                           "parts": {"a": comb_local(3, 188.77, 200, 310, (0, 2)),
                                     "b": comb_local(3, 188.77, 200, 310, (3, 6))}}

# ----------------------------------------------------------------------------- page 4
F["p4.cel_pobytu"] = {"type": "multiline", "bind": "visit.purpose", "required": True, "label": "III. Cel pobytu",
                      "style": "free_compact",
                      "page": 4, "x0": 55.0, "x1": 532.2, "lines": [743.2, 730.2, 717.2, 704.1, 691.1, 678.1], "line_h": 12.0}  # 6 dotted lines
# Załączniki do wniosku: ten numbered dotted lines (one document per line); data may give a list.
ATTACHMENT_LINES = [604.02, 592.86, 581.7, 570.54, 559.38, 548.22, 537.06, 525.9, 514.74, 503.58]
for n, line in enumerate(ATTACHMENT_LINES, 1):
    F[f"p4.zalacznik_{n}"] = {"type": "text", "bind": f"attachments.{n}", "label": f"Załącznik nr {n}",
                              "style": "free_compact", "page": 4, "rect": [73.0, round(line + 0.8, 2), 471.4, 10.0]}
F["p4.zalacznik_1"]["hint"] = ('Załączniki do wniosku / Attachments to the application: one document per line; '
                               'data may give a list ("attachments": ["…", "…"])')

F["p4.okres_od"] = {"type": "text", "bind": "visit.date_from", "required": True, "align": "center",
                    "label": "Zapraszam ... na okres od", "hint": "ISO date YYYY-MM-DD",
                    "pattern": ISO_DATE, "format": "{dzien}.{mies}.{rok}",
                    "page": 4, "rect": [287.0, 474.4, 137.2, 12.0]}
F["p4.okres_do"] = {"type": "text", "bind": "visit.date_to", "required": True, "align": "center",
                    "label": "Zapraszam ... na okres od ... do", "hint": "ISO date YYYY-MM-DD",
                    "pattern": ISO_DATE, "format": "{dzien}.{mies}.{rok}",
                    "page": 4, "rect": [438.7, 474.4, 100.0, 12.0]}

# ----------------------------------------------------------------------------- page 6
F["p6.data_podpisu"] = {"type": "composite", "bind": "application.date",
                        "label": "Data i podpis zapraszającego (rok / miesiąc / dzień)",
                        "hint": "the same date as on page 1; the signature is handwritten",
                        "pattern": ISO_DATE, "parts": date_comb(6, 417.85, 350, 545)}
# Page 7 (C. Adnotacje urzędowe) is filled by the office and deliberately has no fields.

manifest = {
    "$schema": "../../formfill/manifest/schema/template_manifest.v1.json",
    "manifest_version": "1.0",
    "template": {
        "id": "pl.wojewoda.zaproszenie",
        "title": "Wniosek o wpisanie zaproszenia do ewidencji zaproszeń (Dz.U. 2014 poz. 637, zał. 2)",
        "locale": "pl-PL",
        "kind": "static_vector",
        "source": {"file": "template.pdf", "sha256": hashlib.sha256(PDF.read_bytes()).hexdigest(),
                   "pages": doc.page_count},
        "coords": {"units": "pt", "origin": "bottom-left", "box": "MediaBox"},
    },
    "styles": {
        "comb": {"font": "../../fonts/DejaVuSans-Bold.ttf", "size": 8.5, "ink": "#0F3786",
                 "transform": ["upper", "collapse_spaces"], "valign": "center"},
        "free": {"extends": "comb", "size": 10.0, "valign": "bottom", "fit": {"mode": "shrink", "min_size": 6.5}},
        "free_compact": {"extends": "free", "size": 9.0},
        "mark": {"extends": "comb", "size": 11.0, "glyph": "X"},
    },
    "defaults": {"comb": "comb", "composite": "comb", "text": "free", "multiline": "free",
                 "checkbox": "mark", "radio": "mark"},
    "grids": GRIDS,
    "fields": F,
}

out = TPL_DIR / "manifest.json"
out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"wrote {out}: {len(F)} fields, {len(GRIDS)} grids")
for r in REPORT:
    print("  grid", r)
