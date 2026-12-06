"""Hostile input, local only: what a poisoned PDF, profile or request can and cannot make FormFill do.

- text from a PDF or a profile is data: the page never turns it into markup and runs under a strict CSP;
- the local server answers only its own page (Host, Origin, JSON), reads only its own files and bounded bodies;
- a damaged, locked or booby-trapped PDF gets a plain answer, quickly, without the folders of the computer;
- a PDF that explodes in memory (flate / LZW bomb, giant image or page, a thousand pages) is measured and refused
  before anything unpacks it;
- a manifest cannot point FormFill at other files of the computer.
(The browser side of the same promises, under the production CSP, is web/tests/e2e.mjs.)
"""

from __future__ import annotations

import base64
import http.client
import json
import re
import threading
import time
import zlib
from importlib import resources
from pathlib import Path

import pymupdf
import pytest

from formfill.auto import TemplateRegistry
from formfill.binder import HeuristicBinder
from formfill.errors import FormFillError, ManifestError
from formfill.geometry.detector import detect_layout
from formfill.geometry.encoding import CMAP_BUDGET, _parse_cmap
from formfill.harvest import harvest
from formfill import cli, pdfcheck
from formfill.manifest.compiler import load_template
from formfill.pdfcheck import MAX_PAGES, MAX_STREAM, check_pdf, unpacked_size
from formfill.render.pymupdf_backend import MAX_PREVIEW_PIXELS, PyMuPDFBackend
from formfill.ui.bridge import Bridge
from formfill.ui.server import MAX_UPLOAD, App, _filename, download_name, hide_paths, make_server
from tests.conftest import FONT
from tests.forms import make_generic_form

XSS = '"><img src=x onerror=alert(1)><script>alert(2)</script><svg onload=alert(3)>'
STATIC = resources.files("formfill.ui").joinpath("static")
WEB = Path(__file__).resolve().parents[1] / "web" / "src"


@pytest.fixture
def server(tmp_path):
    app = App(workdir=tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "templates"),
              binder_factory=lambda _name: HeuristicBinder())
    srv = make_server(app, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def raw(port: int, method: str, path: str, body: bytes = b"", headers: dict[str, str] | None = None):
    """A request exactly as written: no client-side normalising of the path or the headers."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    sent = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json", "Content-Length": str(len(body)),
            **(headers or {})}
    for k, v in sent.items():
        if v is not None:
            conn.putheader(k, v)
    conn.endheaders(body or None)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, resp, data


def payload(pdf: bytes, **extra) -> bytes:
    return json.dumps({"pdf": "data:application/pdf;base64," + base64.b64encode(pdf).decode(), **extra}).encode()


def poisoned_form(title: str = XSS) -> bytes:
    """A one-line form whose label, metadata and file name are markup."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 100), "<svg onload=alert(4)> Nazwisko:", fontsize=11)
    page.draw_line((260, 102), (520, 102))
    doc.set_metadata({"title": title, "author": XSS})
    data = doc.tobytes()
    doc.close()
    return data


# --------------------------------------------------------------------------- poisoned text stays text


def test_markup_from_a_pdf_and_a_profile_comes_back_as_json_data(server):
    status, resp, body = raw(server, "POST", "/api/fill", payload(
        poisoned_form(), filename=XSS + ".pdf", text=f"Nazwisko: {XSS}"))
    result = json.loads(body)
    assert status == 200 and resp.headers["Content-Type"].startswith("application/json")
    assert resp.headers["X-Content-Type-Options"] == "nosniff", "a JSON answer is never sniffed as a page"
    assert any("<svg onload=alert(4)>" in f["label"] for f in result["fields"]), "kept as the PDF says it"
    assert any(f["value"] == XSS for f in result["fields"]), "and a profile value as typed"
    status, resp, _ = raw(server, "GET", result["download"])
    disposition = resp.headers["Content-Disposition"]
    assert status == 200 and not re.search(r"[<>\r\n]", disposition) and disposition.count('"') == 2


@pytest.mark.parametrize("title", [XSS, 'a"\r\nSet-Cookie: x=1', "../../etc/passwd", "..\\..\\boot.ini", "\x00\x1f",
                                   "Wniosek o zameldowanie — ÓŁŻ"])
def test_download_names_cannot_break_out(title):
    name = download_name(title, "_filled.pdf")
    assert re.fullmatch(r"[\w.-]+", name) and not name.startswith(".") and "/" not in name and "\\" not in name
    header = _filename(title, "_filled.pdf")
    plain = re.fullmatch(r'attachment; filename="([A-Za-z0-9_.-]+)"; filename\*=UTF-8\'\'([A-Za-z0-9%._~-]+)', header)
    assert plain, header


def test_the_page_never_writes_markup_from_data():
    sources = {name: STATIC.joinpath(name).read_text(encoding="utf-8") for name in ("app.js", "i18n.js")}
    sources |= {p.name: p.read_text(encoding="utf-8") for p in WEB.glob("*.js")}
    sinks = re.compile(r"\.(innerHTML|outerHTML)\s*[+]?=|insertAdjacentHTML|document\.write|\beval\(|new Function\(|"
                       r"setAttribute\(\s*[\"']on|\.srcdoc\s*=|createContextualFragment")
    assert {n: sinks.findall(s) for n, s in sources.items() if sinks.search(s)} == {}
    page = STATIC.joinpath("index.html").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)", page), "no inline script: the CSP needs none"
    assert not re.search(r"\son[a-z]+\s*=|\sstyle\s*=|javascript:", page, re.I), "no inline handlers or styles"


def test_the_local_page_runs_under_a_strict_csp(server):
    status, resp, _ = raw(server, "GET", "/")
    csp = resp.headers["Content-Security-Policy"]
    assert status == 200 and "default-src 'self'" in csp and "unsafe" not in csp
    assert "frame-ancestors 'none'" in csp and resp.headers["X-Frame-Options"] == "DENY", "no clickjacking"
    assert "object-src 'none'" in csp and "base-uri 'none'" in csp


# --------------------------------------------------------------------------- the local server's door


@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "127.0.0.1.evil.example", "localhost.evil",
                                  "", None, "[::ffff:7f00:1]"])
def test_dns_rebinding_is_refused(server, host):
    assert raw(server, "GET", "/", headers={"Host": host})[0] == 403
    assert raw(server, "POST", "/api/fill", b"{}", {"Host": host})[0] == 403


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://127.0.0.1:1", "http://localhost.evil"])
def test_a_foreign_page_cannot_post(server, origin):
    status, _, body = raw(server, "POST", "/api/fill", payload(poisoned_form()), {"Origin": origin})
    assert status == 403 and b"Nazwisko" not in body


def test_the_app_own_page_and_plain_clients_can_post(server):
    own = raw(server, "POST", "/api/harvest", payload(poisoned_form()), {"Origin": f"http://127.0.0.1:{server}"})
    assert own[0] == 200
    assert raw(server, "POST", "/api/harvest", payload(poisoned_form()), {"Origin": None})[0] == 200


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data", None])
def test_only_json_is_accepted(server, ctype):
    assert raw(server, "POST", "/api/fill", b'{"pdf": "x"}', {"Content-Type": ctype})[0] == 415


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"pdf"', b"\xff\xfe", b"{" * 100_000, b"[" * 100_000])
def test_malformed_bodies_get_a_400(server, body):
    status, _, data = raw(server, "POST", "/api/fill", body)
    assert status == 400 and json.loads(data)["code"] == "srv.bad_json"


@pytest.mark.parametrize("length", ["-1", "abc", "1e9", " -5"])
def test_a_bad_content_length_is_refused_at_once(server, length):
    t = time.monotonic()
    status, _, data = raw(server, "POST", "/api/fill", b"{}", {"Content-Length": length})
    assert status == 400 and json.loads(data)["code"] == "srv.bad_json" and time.monotonic() - t < 5


def test_an_oversized_body_is_refused_before_it_is_read(server):
    status, _, data = raw(server, "POST", "/api/fill", b"{}", {"Content-Length": str(MAX_UPLOAD * 2)})
    assert status == 413 and json.loads(data)["code"] == "srv.too_large"


@pytest.mark.parametrize("path", [
    "/../../../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "/static/../server.py", "/static/..%2fserver.py",
    "/i18n/../../server.py", "/i18n/xx.json", "/jobs/0123456789abcdef/../../../server.py",
    "/jobs/0123456789abcdef/source.pdf", "/jobs/0123456789abcdef/filled.pdf%00.png", "/static/app.js%00.png",
    "/jobs/0123456789ABCDEF/filled.pdf", "/jobs/../jobs/0123456789abcdef/filled.pdf", "//etc/passwd",
    "/static/app.js/..", "/\\..\\..\\server.py",
])
def test_only_the_apps_own_files_are_served(server, path):
    status, _, body = raw(server, "GET", path)
    assert status == 404 and b"root:" not in body and b"import " not in body


@pytest.mark.parametrize("job", ["../../etc", "0123456789ABCDEF", "0123456789abcdef0", "", "0123456789abcdef\n", 7])
def test_unknown_jobs_are_not_found(server, job):
    status, _, data = raw(server, "POST", "/api/rerender", json.dumps({"job": job, "values": {}}).encode())
    assert status == 422 and json.loads(data)["code"] == "srv.job_missing"


def test_edits_reach_only_the_fields_of_the_job(server, tmp_path):
    _, _, body = raw(server, "POST", "/api/fill", payload(make_generic_form(tmp_path / "f.pdf").read_bytes()))
    job = json.loads(body)["job"]
    bad = raw(server, "POST", "/api/rerender", json.dumps({"job": job, "values": ["surname"]}).encode())
    assert bad[0] == 422 and json.loads(bad[2])["code"] == "srv.values_object"
    _, _, body = raw(server, "POST", "/api/rerender", json.dumps(
        {"job": job, "values": {"__class__": "x", "../dir": "y", "surname": XSS}}).encode())
    fields = {f["key"] for f in json.loads(body)["fields"]}
    assert "surname" in fields and not {"__class__", "../dir"} & fields


# --------------------------------------------------------------------------- broken and booby-trapped PDFs


def _locked() -> bytes:
    doc = pymupdf.open()
    doc.new_page()
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    doc.close()
    return data


@pytest.mark.parametrize("pdf, code", [
    (b"%PDF-1.7\n", "srv.damaged_pdf"),
    (b"%PDF-1.7\n" + bytes(range(256)) * 64, "srv.damaged_pdf"),
    (b"%PDF-1.4\n1 0 obj << /Type /Catalog /Pages 1 0 R >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF", "srv.damaged_pdf"),
    (_locked(), "srv.encrypted_pdf"),
    (b"<html><script>alert(1)</script>", "srv.not_pdf"),
])
@pytest.mark.parametrize("endpoint", ["/api/fill", "/api/harvest"])
def test_a_pdf_that_cannot_be_read_gets_a_plain_answer(server, endpoint, pdf, code):
    status, _, data = raw(server, "POST", endpoint, payload(pdf))
    assert status == 422 and json.loads(data)["code"] == code


def test_a_truncated_pdf_is_repaired_or_refused_never_a_crash(server, tmp_path):
    whole = make_generic_form(tmp_path / "f.pdf").read_bytes()
    for cut in (len(whole) // 3, len(whole) // 2, len(whole) - 40):
        for endpoint in ("/api/fill", "/api/harvest"):
            status, _, data = raw(server, "POST", endpoint, payload(whole[:cut]))
            assert status in (200, 422), (cut, endpoint, data[:200])


def test_the_browser_build_answers_the_same_and_caps_the_size(tmp_path):
    bridge = Bridge(tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "t"))
    for pdf, code in ((b"%PDF-1.7\n", "srv.damaged_pdf"), (_locked(), "srv.encrypted_pdf"),
                      (b"%PDF-1.7\n" + b"0" * (MAX_UPLOAD + 1), "srv.too_large")):
        reply = json.loads(bridge.call("api/harvest", payload(pdf).decode()))
        assert (reply["ok"], reply["status"], reply["code"]) == (False, 422, code)


def test_failures_name_files_without_their_folders(tmp_path, monkeypatch):
    bridge = Bridge(tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "t"))

    def boom(_payload):
        raise FileNotFoundError(2, "No such file", "/Users/anna/Documents/private/tax.pdf")

    monkeypatch.setitem(bridge.routes, "api/fill", boom)
    reply = json.loads(bridge.call("api/fill", "{}"))
    assert reply["status"] == 500 and "/Users/anna" not in json.dumps(reply) and "…/tax.pdf" in reply["error"]
    assert hide_paths(r"bad font C:\Users\anna\fonts\x.ttf") == "bad font …/x.ttf"
    assert hide_paths("/home/anna/.ssh/id_rsa: denied") == "…/id_rsa: denied"
    for kept in ("Imię/Imiona/Name", "Nazwisko / Surname", "dd/mm/rrrr", "see https://formfill.help/a/b", "/Root"):
        assert hide_paths(kept) == kept


# ToUnicode maps come from the PDF: a hostile one must neither crash the reader nor keep it busy for minutes
_HEAD = b"begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange\n"


def _cid_form(cmap: bytes | None = None, program: bytes | None = None) -> bytes:
    """A Type0 (Identity-H) font form; its ToUnicode map or embedded TrueType program replaced."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_font(fontname="dv", fontfile=str(FONT))
    page.insert_text((72, 100), "Nazwisko: KOWALSKA", fontname="dv", fontsize=11)
    page.draw_line((150, 102), (400, 102))
    for x in range(1, doc.xref_length()):
        if doc.xref_get_key(x, "Subtype")[1] != "/Type0":
            continue
        if cmap is not None:
            doc.update_stream(int(doc.xref_get_key(x, "ToUnicode")[1].split()[0]), cmap)
        if program is not None:
            doc.xref_set_key(x, "ToUnicode", "null")
            desc = int(doc.xref_get_key(x, "DescendantFonts")[1].strip("[]").split()[0])
            descriptor = int(doc.xref_get_key(desc, "FontDescriptor")[1].split()[0])
            doc.update_stream(int(doc.xref_get_key(descriptor, "FontFile2")[1].split()[0]), program)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.parametrize("name, pdf", [
    ("past U+10FFFF", _cid_form(cmap=_HEAD + b"1 beginbfrange <0000> <FFFF> <DBFFDFFF> endbfrange endcmap")),
    ("codes beyond two bytes", _cid_form(cmap=_HEAD + b"1 beginbfrange <FFFFFFFFFFFF0000> <FFFFFFFFFFFFFFFF> <0041> "
                                                      b"endbfrange 1 beginbfchar <FFFFFFFFFF> <0041> endbfchar endcmap")),
    ("2000 full ranges", _cid_form(cmap=_HEAD + b"beginbfrange " + b"".join(
        b"<0000> <FFFF> <%04X>\n" % (0x41 + i % 26) for i in range(2000)) + b"endbfrange endcmap")),
    ("garbage map", _cid_form(cmap=b"beginbfrange <zz> <0041 " * 5000)),
    ("broken font program", _cid_form(program=b"\x00\x01\x00\x00" + b"\xff" * 5000)),
    ("empty font program", _cid_form(program=b"")),
])
def test_hostile_fonts_are_read_quickly_without_a_crash(name, pdf):
    t = time.monotonic()
    harvest(pdf)
    detect_layout(pdf)
    assert time.monotonic() - t < 30, name


def test_a_tounicode_map_is_read_within_bounds():
    huge = _parse_cmap(b"beginbfrange " + b"<0000> <FFFF> <0041>\n" * 50 + b"endbfrange")
    assert len(huge) == 0x10000 and huge[0] == "A"
    assert sum(1 for _ in huge) <= CMAP_BUDGET
    assert _parse_cmap(b"beginbfrange <0000> <0005> <DBFFDFFF> endbfrange") == {0: "\U0010ffff"}
    arr = _parse_cmap(b"beginbfrange <0010> <0011> [<0041> <0042> <0043> <0044>] endbfrange")
    assert arr == {0x10: "A", 0x11: "B"}, "an array never writes past the range it belongs to"
    real = _parse_cmap(b"beginbfchar <0003> <0020> <0024> <0041> endbfchar beginbfrange <0025> <0027> <0042> endbfrange")
    assert real == {3: " ", 0x24: "A", 0x25: "B", 0x26: "C", 0x27: "D"}


# --------------------------------------------------------------------------- PDFs that explode in memory


def _with_content(raw: bytes, filters: str, pages: int = 1) -> bytes:
    """A form whose first page's content stream is ``raw``, declared as packed with ``filters``."""
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page().insert_text((60, 100), "Nazwisko:", fontsize=11)
    xref = doc[0].get_contents()[0]
    doc.update_stream(xref, raw, compress=False)
    doc.xref_set_key(xref, "Filter", filters)
    data = doc.tobytes()
    doc.close()
    return data


def _lzw_codes(codes: list[int]) -> bytes:
    """Pack LZW codes the way a PDF writer does (EarlyChange 1, the width grows as the reader's table does)."""
    width, size, bits, n, out = 9, 258, 0, 0, bytearray()
    for i, code in enumerate(codes):
        bits, n = (bits << width) | code, n + width
        while n >= 8:
            n -= 8
            out.append((bits >> n) & 255)
            bits &= (1 << n) - 1
        size += i >= 1 and size < 4096
        width += size + 1 >= 1 << width and width < 12
    return bytes(out + (bytes([(bits << (8 - n)) & 255]) if n else b""))


_FLATE = zlib.compress(b" " * (300 << 20), 9)  # ~300 KB on disk, 300 MB unpacked
_LZW = _lzw_codes([0, *range(258, 4096), *[4095] * 30_000])  # ~60 KB of codes, ~115 MB of zero bytes


def _ref_filter() -> bytes:
    doc = pymupdf.open(stream=_with_content(_FLATE, "/FlateDecode"), filetype="pdf")
    name = doc.get_new_xref()
    doc.update_object(name, "/FlateDecode")
    doc.xref_set_key(doc[0].get_contents()[0], "Filter", f"[{name} 0 R]")
    return doc.tobytes()


def _giant_image() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(50, 50, 150, 150), stream=_png())
    image = page.get_images()[0][0]
    doc.xref_set_key(image, "Width", "100000")
    doc.xref_set_key(image, "Height", "100000")
    return doc.tobytes()


def _png() -> bytes:
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 4, 4), False)
    pix.clear_with(200)
    return pix.tobytes("png")


def _many_streams() -> bytes:
    """Every stream under the per-stream limit, all of them together far over the total."""
    doc = pymupdf.open(stream=_with_content(b"q Q", "[]"), filetype="pdf")
    packed = zlib.compress(b" " * (MAX_STREAM - 1024), 9)
    for _ in range(6):
        xref = doc.get_new_xref()
        doc.update_object(xref, "<<>>")
        doc.update_stream(xref, packed, compress=False)
        doc.xref_set_key(xref, "Filter", "/FlateDecode")
    return doc.tobytes()


BOMBS = {
    "flate": lambda: _with_content(_FLATE, "/FlateDecode"),
    "flate, short name": lambda: _with_content(_FLATE, "/Fl"),
    "flate twice": lambda: _with_content(zlib.compress(_FLATE, 9), "[/FlateDecode /FlateDecode]"),
    "ascii85 then flate": lambda: _with_content(base64.a85encode(_FLATE) + b"~>", "[/ASCII85Decode /FlateDecode]"),
    "filter behind a reference": _ref_filter,
    "lzw": lambda: _with_content(_LZW, "/LZWDecode"),
    "run length": lambda: _with_content(b"\x81\x00" * 600_000, "/RunLengthDecode"),  # 1.2 MB -> 76 MB
    "giant image": _giant_image,
    "many streams": _many_streams,
}


@pytest.mark.parametrize("name", list(BOMBS))
def test_a_pdf_that_explodes_in_memory_is_refused_quickly(name):
    pdf = BOMBS[name]()
    assert len(pdf) < 2 << 20  # small on disk...
    start = time.perf_counter()
    with pytest.raises(FormFillError) as err:
        check_pdf(pdf)  # ...measured in 64 KB pieces, never unpacked whole
    assert err.value.args[0].code == "srv.oversized_pdf"
    assert time.perf_counter() - start < 10


@pytest.mark.parametrize("endpoint", ["/api/fill", "/api/harvest"])
def test_the_server_refuses_a_bomb_before_working_on_it(server, endpoint):
    status, _, data = raw(server, "POST", endpoint, payload(BOMBS["flate"]()))
    assert status == 422 and json.loads(data)["code"] == "srv.oversized_pdf"


def test_the_browser_build_refuses_a_bomb_and_a_book(tmp_path):
    bridge = Bridge(tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "t"))
    for pdf, code in ((BOMBS["lzw"](), "srv.oversized_pdf"),
                      (_with_content(b"q Q", "[]", pages=MAX_PAGES + 1), "srv.too_many_pages")):
        reply = json.loads(bridge.call("api/harvest", payload(pdf).decode()))
        assert (reply["ok"], reply["status"], reply["code"]) == (False, 422, code)
    assert reply["params"] == {"pages": MAX_PAGES + 1, "max": MAX_PAGES}


@pytest.mark.parametrize("command", ["harvest", "detect", "auto"])
def test_the_cli_refuses_a_bomb(tmp_path, capsys, command):
    bomb = tmp_path / "bomb.pdf"
    bomb.write_bytes(BOMBS["flate twice"]())
    extra = {"harvest": ["--output", str(tmp_path / "p.json")], "detect": [],
             "auto": ["--text", "Nazwisko: Kowalski", "--output", str(tmp_path / "o.pdf"), "--binder", "heuristic"]}
    assert cli.main([command, str(bomb), *extra[command]]) == 1
    assert "unpacks to far more data" in capsys.readouterr().err
    assert not (tmp_path / "p.json").exists() and not (tmp_path / "o.pdf").exists()


def test_real_forms_pass_and_are_measured_exactly(tmp_path):
    form = make_generic_form(tmp_path / "f.pdf").read_bytes()
    invitation = (Path(__file__).resolve().parents[1] / "templates" / "pl.wojewoda.zaproszenie" / "template.pdf")
    start = time.perf_counter()
    check_pdf(form)
    check_pdf(invitation)  # a path works too (the CLI)
    check_pdf(_with_content(b"q Q", "[]", pages=MAX_PAGES))
    assert time.perf_counter() - start < 5
    text = b"BT /F1 11 Tf 60 700 Td (Nazwisko:) Tj ET\n" * 1000
    assert unpacked_size(zlib.compress(text), ["FlateDecode"], MAX_STREAM) == len(text)
    assert unpacked_size(base64.a85encode(zlib.compress(text)) + b"~>", ["ASCII85Decode", "FlateDecode"],
                         MAX_STREAM) == len(text)
    assert unpacked_size(text.hex().encode() + b">", ["ASCIIHexDecode"], MAX_STREAM) == len(text)
    assert unpacked_size(bytes.fromhex("800B6050220C0C8501"), ["LZWDecode"], MAX_STREAM) == len(b"-----A---B")
    assert unpacked_size(b"\x02abc\xfdz\x80", ["RunLengthDecode"], MAX_STREAM) == len(b"abczzzz")
    assert unpacked_size(b"\xffJPEG", ["DCTDecode"], MAX_STREAM) == 5  # an image codec is not unpacked here


def test_damaged_packed_data_counts_what_readers_get(tmp_path):
    good = zlib.compress(b"x" * 10_000)
    assert unpacked_size(good[: len(good) // 2], ["FlateDecode"], MAX_STREAM) <= 10_000
    assert unpacked_size(b"not zlib at all", ["FlateDecode"], MAX_STREAM) == 0
    assert unpacked_size(b"\xff" * 64, ["LZWDecode"], MAX_STREAM) <= 64
    check_pdf(_with_content(b"garbage", "/FlateDecode"))  # MuPDF shows nothing for it; not a bomb


def test_the_slow_old_filters_have_a_small_allowance(monkeypatch):
    monkeypatch.setattr(pdfcheck, "MAX_SLOW_INPUT", 100_000)
    plain = _lzw_codes(list(range(256)) * 600)  # ~200 KB of codes, no expansion at all: just slow to read
    start = time.perf_counter()
    with pytest.raises(FormFillError):
        check_pdf(_with_content(plain, "/LZWDecode"))
    assert time.perf_counter() - start < 2


def test_a_giant_page_is_previewed_at_a_bounded_size(tmp_path):
    doc = pymupdf.open()
    doc.new_page(width=14400, height=14400).insert_text((100, 100), "Nazwisko:", fontsize=40)  # 200 x 200 inches
    doc.save(tmp_path / "big.pdf")
    (png,) = PyMuPDFBackend().rasterize(tmp_path / "big.pdf", tmp_path / "out", dpi=110)
    pix = pymupdf.Pixmap(str(png))
    assert pix.width * pix.height <= MAX_PREVIEW_PIXELS and pix.width > 1000


# --------------------------------------------------------------------------- manifests cannot reach other files


def _styles(font: str) -> dict:
    return {"comb": {"font": font, "size": 8, "ink": "#000000"}, "free": {"extends": "comb"},
            "mark": {"extends": "comb"}}


def test_a_manifest_cannot_use_a_font_from_elsewhere(make_manifest, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-secret"
    outside.mkdir()
    (outside / "id_rsa").write_bytes(FONT.read_bytes())  # a real font file: only the place is wrong
    fonts = ["../" + outside.name + "/id_rsa", str(outside / "id_rsa")]
    try:
        (tmp_path / "linked.ttf").symlink_to(outside / "id_rsa")
        fonts.append("linked.ttf")  # a link inside the folder leads out of it
    except OSError:  # Windows without the symlink privilege
        pass
    for font in fonts:
        path = make_manifest({}, styles=_styles(font))
        with pytest.raises(ManifestError, match="outside the manifest's folder"):
            load_template(path)


def test_a_manifest_cannot_use_a_pdf_from_elsewhere(make_manifest, tmp_path):
    for source in ("../other.pdf", "/etc/hosts", str(tmp_path.parent / "tax.pdf")):
        with pytest.raises(ManifestError, match="must be in the manifest's folder"):
            load_template(make_manifest({}, source={"file": source, "sha256": "0" * 64, "pages": 1}))


def test_the_bundled_font_and_a_font_next_to_the_manifest_are_fine(make_manifest, tmp_path):
    assert load_template(make_manifest({})).styles["comb"].font == FONT.resolve()
    (tmp_path / "own.ttf").write_bytes(FONT.read_bytes())
    path = make_manifest({}, styles=_styles("own.ttf"))
    assert load_template(path).styles["comb"].font == (tmp_path / "own.ttf").resolve()
