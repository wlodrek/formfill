"""Local web app: full round trip over HTTP plus the request guards."""

from __future__ import annotations

import base64
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from formfill.auto import TemplateRegistry
from formfill.binder import HeuristicBinder
from formfill.ui.server import App, make_server
from tests.forms import make_generic_form


@pytest.fixture
def server(tmp_path):
    app = App(workdir=tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "templates"),
              binder_factory=lambda _name: HeuristicBinder())
    srv = make_server(app, port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ui_source() -> str:
    """The page as the browser gets it: markup + styles + script (split into files for a strict CSP)."""
    from importlib import resources

    static = resources.files("formfill.ui").joinpath("static")
    return "\n".join(static.joinpath(n).read_text(encoding="utf-8") for n in ("index.html", "app.css", "app.js"))


def call(url, payload=None, headers=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with _opener.open(req, timeout=30) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers, err.read()


def test_fill_preview_download_and_edit(server, tmp_path):
    status, _, body = call(server + "/")
    assert status == 200 and b"FormFill" in body

    pdf = base64.b64encode(make_generic_form(tmp_path / "f.pdf").read_bytes()).decode()
    status, _, body = call(server + "/api/fill", {
        "pdf": "data:application/pdf;base64," + pdf, "filename": "f.pdf",
        "text": "Surname: Nowak\nPostal code: 00-950\n[x] Male", "allow_cloud": False,
    })
    result = json.loads(body)
    assert status == 200, result
    assert result["source"] == "new" and result["filled"] == 3 and result["total"] == 10
    surname = next(f for f in result["fields"] if f["key"] == "surname")
    assert surname["status"] == "filled" and surname["boxes"][0]["page"] == 1
    assert 0 < surname["boxes"][0]["x"] < 100 and 0 < surname["boxes"][0]["y"] < 100

    status, headers, png = call(server + result["pages"][0]["url"])
    assert status == 200 and headers["Content-Type"] == "image/png" and png.startswith(b"\x89PNG")
    status, headers, filled = call(server + result["download"])
    assert status == 200 and filled.startswith(b"%PDF") and "attachment" in headers["Content-Disposition"]

    status, _, body = call(server + "/api/rerender", {"job": result["job"], "values": {"surname": "", "first_name": "Jan"}})
    edited = {f["key"]: f for f in json.loads(body)["fields"]}
    assert status == 200 and edited["surname"]["status"] == "empty" and edited["first_name"]["value"] == "Jan"


def test_request_guards(server):
    assert call(server + "/", headers={"Host": "evil.example"})[0] == 403
    req = urllib.request.Request(server + "/api/fill", data=b'{"pdf": "x"}', headers={"Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=10)
    assert err.value.code == 415
    status, _, body = call(server + "/api/fill", {"pdf": base64.b64encode(b"not a pdf").decode(), "text": ""})
    assert status == 422 and json.loads(body)["code"] == "srv.not_pdf"
    assert call(server + "/api/rerender", {"job": "../../etc", "values": {}})[0] == 422
    assert call(server + "/jobs/0123456789abcdef/filled.pdf")[0] == 404


def test_download_polish_title(server):
    pdf = Path("templates/pl.wojewoda.zaproszenie/template.pdf").read_bytes()
    status, _, body = call(server + "/api/fill", {
        "pdf": "data:application/pdf;base64," + base64.b64encode(pdf).decode(),
        "text": "Nazwisko: Test", "allow_cloud": False,
    })
    result = json.loads(body)
    assert status == 200
    status, headers, content = call(server + result["download"])
    assert status == 200
    assert content.startswith(b"%PDF")
    assert "filename*=" in headers["Content-Disposition"]



def test_freeze_panes_keep_download_and_apply_on_screen():
    """Sprint 2.1: summary (with download) and the field toolbar (filters + apply) are sticky; only the list scrolls."""
    import re
    from importlib import resources

    html = ui_source()
    css = lambda sel: re.search(r"\n\s*" + re.escape(sel) + r"\s*\{([^}]*)\}", html).group(1)  # noqa: E731
    summary, side, fields = css(".summary"), css(".side"), css(".fields")
    assert "position: sticky" in summary and "top: var(--hdr)" in summary and "z-index: 20" in summary
    assert "position: sticky" in side and "var(--sum)" in side
    assert "overflow: auto" in fields and "sticky" not in fields
    toolbar = re.search(r'<div class="side-bar">(.*?)<div class="fields"', html, re.S).group(1)
    assert 'id="filter"' in toolbar and 'id="apply"' in toolbar and 'class="apply"' in toolbar
    summary_html = re.search(r'<div class="summary" id="summary">(.*?)<ul class="notes"', html, re.S).group(1)
    assert 'id="r-download"' in summary_html


def test_profile_download_and_harvest_round_trip(server, tmp_path):
    """Fill -> download profile.json; harvest the filled PDF -> the same values come back as a profile."""
    pdf = base64.b64encode(make_generic_form(tmp_path / "f.pdf").read_bytes()).decode()
    status, _, body = call(server + "/api/fill", {
        "pdf": "data:application/pdf;base64," + pdf, "text": "Фамилия: Nowak\nИмя: Jan\nДата рождения: 7 марта 1981", "allow_cloud": False,
    })
    result = json.loads(body)
    assert status == 200 and result["profile"]["person"] == {"surname": "Nowak", "given_names": "Jan", "birth_date": "1981-03-07"}
    status, headers, raw = call(server + result["profile_url"])
    assert status == 200 and "_profile.json" in headers["Content-Disposition"]
    assert json.loads(raw)["formfill_profile"] == 1

    filled = base64.b64encode(call(server + result["download"])[2]).decode()
    status, _, body = call(server + "/api/harvest", {"pdf": filled, "filename": "filled.pdf"})
    harvested = json.loads(body)
    assert status == 200 and harvested["kind"] == "harvest" and harvested["download"] is None
    assert harvested["profile"]["person"]["surname"] == "NOWAK"  # the form draws capitals
    assert harvested["pages"] and all(f["boxes"] for f in harvested["fields"])


def test_i18n_assets_are_served_and_complete(server):
    status, headers, body = call(server + "/static/i18n.js")
    assert status == 200 and headers["Content-Type"].startswith("text/javascript") and b"I18N" in body
    assert call(server + "/i18n/xx.json")[0] == 404 and call(server + "/i18n/../index.json")[0] == 404
    dicts = {}
    for lang in ("be", "pl", "ru", "en", "uk", "de"):
        status, _, body = call(server + f"/i18n/{lang}.json")
        assert status == 200
        dicts[lang] = json.loads(body)
    assert all(set(d) == set(dicts["en"]) for d in dicts.values()), "every language has every key"
    status, _, html = call(server + "/")
    html += call(server + "/static/app.js")[2]
    used = set(re.findall(r'data-i18n(?:-placeholder|-title|-aria)?="([^"]+)"', html.decode()))
    prefixes = {k.split(".")[0] for k in dicts["en"]} - {"msg"}
    used |= {k for k in re.findall(r'"([a-z_]+\.[a-z_]+)"', html.decode()) if k.split(".")[0] in prefixes}
    assert {"summary.found", "status.use_profile", "data.profile_loaded"} <= used
    assert used - set(dicts["en"]) == set(), "keys used by the page exist in the dictionaries"


def test_drop_zone_keeps_the_file_and_offline_hides_cloud_switches():
    """Sprint 4.1: I18N.apply() must not reset the chosen file; offline there are no (disabled) cloud checkboxes."""
    from importlib import resources

    html = ui_source()
    fname = re.search(r"<[^>]*\bid=\"fname\"[^>]*>", html).group(0)
    assert "data-i18n" not in fname, "the translator would overwrite the file name"
    assert re.search(r'id="drop".*?class="drop-empty".*?data-i18n="drop.prompt".*?class="drop-file hidden"', html, re.S)
    assert "#drop.has-file" in html and 'id="fsize"' in html and 'id="fready"' in html
    opts = re.search(r'<div id="cloud-opts" class="hidden"[^>]*>(.*?)</div>', html, re.S).group(1)
    assert 'id="cloud"' in opts and 'id="refresh"' in opts, "both cloud switches live in the hidden block"
    assert '$("cloud-opts").classList.toggle("hidden", !claude)' in html


def test_harvest_edits_reach_the_profile_and_keep_the_sheet_value(server, tmp_path):
    """Values read from the sheet are marked; a correction changes the profile only and is flagged as such."""
    pdf = base64.b64encode(make_generic_form(tmp_path / "f.pdf").read_bytes()).decode()
    filled = json.loads(call(server + "/api/fill", {"pdf": pdf, "text": "Nazwisko: Nowak\nImię: Jan"})[2])
    source = base64.b64encode(call(server + filled["download"])[2]).decode()
    first = json.loads(call(server + "/api/harvest", {"pdf": source})[2])
    surname = next(f for f in first["fields"] if f["value"] == "NOWAK")
    assert surname["source"] == "content" and surname["original"] == "NOWAK" and surname["edited"] is False

    status, _, body = call(server + "/api/rerender", {"job": first["job"], "values": {surname["key"]: "KOWALSKI"}})
    again = {f["key"]: f for f in json.loads(body)["fields"]}
    assert status == 200 and again[surname["key"]]["value"] == "KOWALSKI"
    assert again[surname["key"]]["original"] == "NOWAK" and again[surname["key"]]["edited"] is True
    assert json.loads(body)["profile"]["person"]["surname"] == "KOWALSKI"
    status, _, body = call(server + "/api/rerender", {"job": first["job"], "values": {surname["key"]: "NOWAK"}})
    assert {f["key"]: f for f in json.loads(body)["fields"]}[surname["key"]]["edited"] is False


def test_filling_a_filled_pdf_reports_what_is_already_on_the_sheet(server, tmp_path):
    pdf = base64.b64encode(make_generic_form(tmp_path / "f.pdf").read_bytes()).decode()
    first = json.loads(call(server + "/api/fill", {"pdf": pdf, "text": "Surname: Nowak"})[2])
    filled = base64.b64encode(call(server + first["download"])[2]).decode()
    status, _, body = call(server + "/api/fill", {"pdf": filled, "text": "Surname: Kowalski\nFirst name: Jan"})
    second = json.loads(body)
    by_status = {f["status"] for f in second["fields"]}
    assert status == 200 and second["prefilled"] == 1 and "prefilled" in by_status
    surname = next(f for f in second["fields"] if f["status"] == "prefilled")
    assert surname["value"] == "NOWAK"
    assert [q["code"] for q in second["questions"]] == ["binder.prefilled"]
    assert any(f["value"] == "Jan" and f["status"] == "filled" for f in second["fields"])


def test_icon_is_served_and_any_host_is_accepted_only_for_a_wildcard_bind(tmp_path):
    app = App(workdir=tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "templates"),
              binder_factory=lambda _name: HeuristicBinder())
    from formfill.ui.server import make_handler
    from http.server import ThreadingHTTPServer

    for allowed, status_for_foreign in ((None, 403), (set(), 200)):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, allowed))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            status, headers, body = call(base + "/static/icon.svg")
            assert status == 200 and headers["Content-Type"] == "image/svg+xml" and b"<svg" in body
            assert call(base + "/api/status", headers={"Host": "nas.local:8765"})[0] == status_for_foreign
        finally:
            srv.shutdown()
            srv.server_close()


def test_a_scan_gets_a_translatable_banner_not_an_empty_result(server, tmp_path):
    from tests.test_auto import _scan_pdf

    scan = base64.b64encode(_scan_pdf(tmp_path / "scan.pdf").read_bytes()).decode()
    for route in ("/api/fill", "/api/harvest"):
        status, _, body = call(server + route, {"pdf": scan, "text": "Nazwisko: Nowak"})
        assert status == 422 and json.loads(body)["code"] == "form.scanned"
    html = (call(server + "/")[2] + call(server + "/static/app.js")[2]).decode()
    assert 'id="notice"' in html and "/^form\\./.test(" in html, "form.* errors become the banner"


def test_multiline_fields_get_one_input_per_line_without_numbers():
    from importlib import resources

    html = ui_source()
    assert 'f.kind === "multiline" && Array.isArray(f.lines)' in html and 'input.className = "line"' in html
    assert 'inputs.map(i => i.value).join("\\n")' in html, "the lines are sent back as one value with line breaks"
    assert "input.dataset.line = k" in html and "placeholder" not in html.split('input.className = "line"')[1][:40]


def test_a_dropped_pdf_opens_at_once_and_only_locally():
    """Sprint 4.7: picking a file runs fill / harvest straight away; the automatic run never uses the cloud."""
    from importlib import resources

    html = ui_source()
    assert "setFile(file, reader.result); status(null); autoRun();" in html
    assert 'const cloud = !auto && $("cloud").checked;' in html, "an automatic preview never sends data to Claude"
    assert 'refresh: !auto && $("refresh").checked' in html, "nor throws the cache away"
    assert '$("go").addEventListener("click", () => runFill());' in html, "the button still runs with the user's choices"
    assert "if (seq !== runSeq) return;" in html, "a late answer for a replaced file is ignored"
    use = html[html.index('$("r-use").addEventListener'):]
    assert use.index("setFile(null)") < use.index('setMode("fill")'), "'use for another form' must not refill the old PDF"
    assert 'r.opened = auto && !$("text").value.trim();' in html and "m.code === 'value.required'" in html, \
        "a form just opened without data shows no 'required value missing' errors"


def test_numbered_choices_show_their_key_under_the_field():
    from importlib import resources

    html = ui_source()
    assert "f.limits && f.limits.numbered" in html and 'hint.className = "choice-hint"' in html
    assert "`${i + 1} = ${o.replace(/_/g, \" \")}`" in html, "'1 = osoba fizyczna · 2 = osoba prawna'"


def test_closing_the_tab_asks_only_when_there_is_unsaved_work():
    """Sprint 4.8: beforeunload guard. Asks for a filled-in result not yet downloaded, corrected harvest values,
    or typed edits not applied; never for a form just opened, a partly filled PDF, a scan or a saved version."""
    from importlib import resources

    html = ui_source()
    assert 'worth = r.kind === "harvest" ? r.fields.some(f => f.edited) : r.filled > 0;' in html
    assert "const unsaved = () => pending.size > 0 || (worth && savedVersion !== version);" in html
    assert '$("r-download").addEventListener("click", markSaved);' in html
    assert '$("r-profile").addEventListener("click", markSaved);' in html
    assert 'window.addEventListener("beforeunload"' in html and "e.preventDefault();" in html
    assert html.count("track(r); show(r);") == 3, "every new result from the server (fill, harvest, apply) is tracked"
    assert "worth = false;" in html, "a scan banner replaces the result: nothing left to lose"


def test_language_menu_order_and_polish_default():
    """PO: Polish first and the default, then English, Ukrainian, the others, Russian last."""
    from importlib import resources

    static = resources.files("formfill.ui").joinpath("static")
    html = static.joinpath("index.html").read_text(encoding="utf-8")
    js = static.joinpath("i18n.js").read_text(encoding="utf-8")
    menu = re.findall(r'<option value="([a-z]{2})">', re.search(r'<select class="lang".*?</select>', html, re.S).group(0))
    assert menu == ["pl", "en", "uk", "be", "de", "ru"]
    assert 'const SUPPORTED = ["pl", "en", "uk", "be", "de", "ru"];' in js and 'const DEFAULT = "pl";' in js
    assert "return DEFAULT;" in js and "code = DEFAULT;" in js, "unknown or unsupported languages fall back to Polish"
