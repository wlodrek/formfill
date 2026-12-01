"""Repack wheels for the browser (used by web/build.py).

* every ``.py`` becomes its compiled ``.pyc`` (sourceless import, as Pyodide ships its own packages): the browser
  then skips compiling ~4 MB of Python source on every start (PyMuPDF import: 1.0 s -> 0.15 s);
* the zip is *stored* (not deflated), so the HTTP layer's brotli/gzip compresses it far better than zip's deflate
  (PyMuPDF over the wire: 16.9 -> 13.1 MB with brotli).

The build Python must have Pyodide's minor version (bytecode format); otherwise sources are kept (still works,
starts slower). Wheels listed in Pyodide's lock file get their new sha256 written there, so its integrity check passes.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import marshal
import sys
import zipfile
from pathlib import Path

SITE = "/lib/python{}.{}/site-packages/"


def _pyc(source: bytes, name: str) -> bytes:
    code = compile(source, SITE.format(*sys.version_info[:2]) + name, "exec", dont_inherit=True)
    flags = (0b01).to_bytes(4, "little")  # PEP 552 unchecked hash-based pyc: valid without the source next to it
    return importlib.util.MAGIC_NUMBER + flags + importlib.util.source_hash(source) + marshal.dumps(code)


def _repack(path: Path, to_pyc: bool) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as dst:
        for info in src.infolist():
            data, name = src.read(info), info.filename
            if to_pyc and name.endswith(".py") and ".dist-info/" not in name:
                data, name = _pyc(data, name), name + "c"
            dst.writestr(zipfile.ZipInfo(name, date_time=info.date_time), data, zipfile.ZIP_STORED)
    tmp.replace(path)


def repack(lock_path: Path, wheels: list[Path], keep_source: tuple[str, ...] = ()) -> None:
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    pyodide_py = lock["info"]["python"].split(".")[:2]
    same = [str(v) for v in sys.version_info[:2]] == pyodide_py
    if not same:
        print(f"  ! build Python {sys.version_info[0]}.{sys.version_info[1]} != Pyodide's {'.'.join(pyodide_py)}: "
              "keeping sources (use Python " + ".".join(pyodide_py) + " for a faster start)")
    by_file = {pkg["file_name"]: pkg for pkg in lock["packages"].values()}
    for wheel in wheels:
        to_pyc = same and not wheel.name.startswith(keep_source)
        before = wheel.stat().st_size
        _repack(wheel, to_pyc)
        if wheel.name in by_file:
            by_file[wheel.name]["sha256"] = hashlib.sha256(wheel.read_bytes()).hexdigest()
        print(f"  {wheel.name}: {before / 1e6:.2f} -> {wheel.stat().st_size / 1e6:.2f} MB{' .pyc' if to_pyc else ''}")
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
