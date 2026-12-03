"""The browser engine folder (web/dist/engine/<hash>/) is named after its content only: two builds of the same code
give the same folder, so visitors keep their cached 21 MB when a release changes only the page or the docs."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"formfill_web_{name}", WEB / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(WEB))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(WEB))
    return module


repack = _load("repack")
build = _load("build")


def _wheel(path: Path, when: tuple, mode: int, system: int) -> Path:
    """The same wheel as different machines and times write it: other times, permissions, OS, a directory entry."""
    files = {"pkg/__init__.py": b"X = 1\n", "pkg/data/words.json": b"{}", "pkg-1.0.dist-info/METADATA": b"Name: pkg\n"}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        d = zipfile.ZipInfo("pkg/", date_time=when)
        d.external_attr = (0o40755 << 16) | 0x10
        z.writestr(d, b"")
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=when)
            info.external_attr, info.create_system = mode << 16, system
            z.writestr(info, data)
        z.writestr(zipfile.ZipInfo("pkg-1.0.dist-info/RECORD", date_time=when), b"stale\n")
    return path


@pytest.mark.parametrize("to_pyc", [False, True])
def test_repacked_wheels_depend_on_names_and_contents_only(tmp_path, to_pyc):
    a = _wheel(tmp_path / "a.whl", (2026, 12, 3, 21, 39, 22), 0o100664, 3)
    b = _wheel(tmp_path / "b.whl", (2019, 5, 1, 8, 0, 0), 0o100600, 0)  # older, other rights, made on Windows
    for w in (a, b):
        repack._repack(w, to_pyc)
    assert a.read_bytes() == b.read_bytes()
    with zipfile.ZipFile(a) as z:
        infos = z.infolist()
        assert all(i.date_time == repack.ZIP_TIME and i.create_system == 3 and not i.is_dir() for i in infos)
        assert infos[-1].filename.endswith("RECORD"), "RECORD stays last"
        record = z.read(infos[-1]).decode().splitlines()
        code = "pkg/__init__.pyc" if to_pyc else "pkg/__init__.py"
        digest = base64.urlsafe_b64encode(hashlib.sha256(z.read(code)).digest()).rstrip(b"=").decode()
        assert f"{code},sha256={digest},{len(z.read(code))}" in record, "RECORD lists what the wheel holds now"
        assert record[-1] == "pkg-1.0.dist-info/RECORD,,"


def test_data_zip_ignores_file_times(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "fonts").mkdir(parents=True)
    (root / "fonts" / "A.ttf").write_bytes(b"font")
    (root / "templates" / "x").mkdir(parents=True)
    (root / "templates" / "x" / "manifest.json").write_text("{}", encoding="utf-8")
    (root / "templates" / "x" / "template.pdf").write_bytes(b"%PDF-")
    monkeypatch.setattr(build, "ROOT", root)

    def data_zip(run: str) -> bytes:
        (tmp_path / run).mkdir()
        return build.build_data(tmp_path / run).read_bytes()

    first = data_zip("1")
    for f in root.rglob("*"):
        os.utime(f, (1_000_000_000, 1_000_000_000))  # a fresh checkout: every file has another time
    assert data_zip("2") == first
    (root / "fonts" / "A.ttf").write_bytes(b"font v2")
    assert data_zip("3") != first


def test_the_folder_name_is_a_hash_of_names_and_contents(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d, order in ((a, ("x.whl", "y.zip")), (b, ("y.zip", "x.whl"))):
        d.mkdir()
        for name in order:
            (d / name).write_bytes(name.encode())
    os.utime(b / "x.whl", (1_000_000_000, 1_000_000_000))
    assert build.version_of(list(a.iterdir())) == build.version_of(list(b.iterdir()))
    (b / "x.whl").write_bytes(b"changed")
    assert build.version_of(list(a.iterdir())) != build.version_of(list(b.iterdir()))


def _cached_engine() -> bool:
    """True when web/.cache holds every pinned Pyodide file: a build then needs no network."""
    def no_network(url, target):
        raise LookupError(url)

    pins = json.loads((WEB / "engine.lock.json").read_text(encoding="utf-8"))
    original, build.download = build.download, no_network
    try:
        build.fetch_engine(pins, WEB / ".cache", update=False)
        return True
    except (LookupError, SystemExit, OSError, KeyError):
        return False
    finally:
        build.download = original


@pytest.mark.skipif(not _cached_engine(), reason="needs the Pyodide files in web/.cache (python web/build.py once)")
def test_two_builds_of_the_same_code_give_the_same_engine_folder(tmp_path):
    folders = []
    for run in ("one", "two"):
        out = tmp_path / run
        subprocess.run([sys.executable, str(WEB / "build.py"), "--no-compress", "--out", str(out)], check=True,
                       capture_output=True)
        folders.append([p.name for p in (out / "engine").iterdir()])
    assert folders[0] == folders[1] and len(folders[0]) == 1, folders
    engine = tmp_path / "one" / "engine" / folders[0][0]
    wheel = next(engine.glob("formfill-*.whl"))
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
        metadata = z.read(next(n for n in names if n.endswith(".dist-info/METADATA")))
    assert not any(n.startswith("formfill/ui/static/") for n in names), "the page comes from web/dist, not the wheel"
    assert b"\n\n" not in metadata.rstrip(b"\n"), "no README body: editing the docs keeps the engine"
    assert "formfill/lexicon/data/concepts.json" in names, "what the engine reads is kept"
