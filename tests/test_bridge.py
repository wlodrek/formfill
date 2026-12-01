"""The browser build's API (formfill.ui.bridge): same answers as the local server, offline only, bounded memory."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from formfill.auto import TemplateRegistry
from formfill.ui.bridge import Bridge
from tests.forms import make_generic_form


@pytest.fixture
def bridge(tmp_path):
    return Bridge(tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "templates"))


def pdf_payload(path: Path, **extra) -> str:
    data = "data:application/pdf;base64," + base64.b64encode(path.read_bytes()).decode()
    return json.dumps({"pdf": data, "filename": path.name, **extra})


def test_fill_returns_the_server_result_plus_files_and_download_names(bridge, tmp_path):
    reply = json.loads(bridge.call("api/fill", pdf_payload(make_generic_form(tmp_path / "f.pdf"),
                                                           text="Surname: Nowak\n[x] Male")))
    assert reply["ok"], reply
    result, files = reply["result"], reply["files"]
    assert result["filled"] == 2 and result["kind"] == "fill" and result["binder"] == "heuristic"
    assert set(files) == {p["url"] for p in result["pages"]} | {result["download"]}
    assert all(Path(p).is_file() for p in files.values())
    assert Path(files[result["download"]]).read_bytes().startswith(b"%PDF")
    assert result["download_name"].endswith("_filled.pdf") and result["profile_name"].endswith("_profile.json")
    assert result["profile"]["formfill_profile"] == 1


def test_the_cloud_can_never_be_switched_on(bridge, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    assert bridge.status()["claude"] is False
    reply = json.loads(bridge.call("/api/fill", pdf_payload(make_generic_form(tmp_path / "f.pdf"),
                                                            text="Surname: Nowak", allow_cloud=True)))
    assert reply["ok"] and reply["result"]["binder"] == "heuristic"


def test_harvest_and_rerender_go_through_the_same_call(bridge, tmp_path):
    filled = json.loads(bridge.call("api/fill", pdf_payload(make_generic_form(tmp_path / "f.pdf"), text="Surname: Nowak")))
    pdf = Path(filled["files"][filled["result"]["download"]])
    (tmp_path / "filled.pdf").write_bytes(pdf.read_bytes())
    harvest = json.loads(bridge.call("api/harvest", pdf_payload(tmp_path / "filled.pdf")))
    assert harvest["ok"] and harvest["result"]["download_name"] is None
    assert any(f["value"] == "NOWAK" for f in harvest["result"]["fields"])

    job = filled["result"]["job"]
    surname = next(f["key"] for f in filled["result"]["fields"] if str(f["value"]).upper() == "NOWAK")
    again = json.loads(bridge.call("api/rerender", json.dumps({"job": job, "values": {surname: "Kowalska"}})))
    assert again["ok"] and again["result"]["job"] == job
    assert str(next(f for f in again["result"]["fields"] if f["key"] == surname)["value"]).upper() == "KOWALSKA"


def test_errors_look_like_the_server_errors(bridge, tmp_path):
    assert json.loads(bridge.call("api/nope", "{}")) == {"ok": False, "status": 404, "error": "not found"}
    assert json.loads(bridge.call("api/fill", "[1]"))["code"] == "srv.bad_json"
    missing = json.loads(bridge.call("api/rerender", json.dumps({"job": "0" * 16, "values": {}})))
    assert missing["status"] == 422 and missing["code"] == "srv.job_missing"
    not_pdf = json.loads(bridge.call("api/fill", json.dumps({"pdf": "data:application/pdf;base64,aGVsbG8="})))
    assert not not_pdf["ok"] and not_pdf["status"] in (422, 500) and not_pdf["error"]


def test_only_the_latest_jobs_stay_in_memory(tmp_path):
    bridge = Bridge(tmp_path / "jobs", registry=TemplateRegistry(templates_dir=tmp_path / "templates"), keep=2)
    form = make_generic_form(tmp_path / "f.pdf")
    jobs = [json.loads(bridge.call("api/fill", pdf_payload(form, text=f"Surname: N{i}")))["result"]["job"]
            for i in range(3)]
    assert not (tmp_path / "jobs" / jobs[0]).exists(), "the oldest job's files are gone"
    gone = json.loads(bridge.call("api/rerender", json.dumps({"job": jobs[0], "values": {}})))
    assert gone["code"] == "srv.job_missing"
    assert all((tmp_path / "jobs" / j).is_dir() for j in jobs[1:])
