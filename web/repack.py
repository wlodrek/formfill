"""Repack wheels for the browser (used by web/build.py).

* every ``.py`` becomes its compiled ``.pyc`` (sourceless import, as Pyodide ships its own packages): the browser
  then skips compiling ~4 MB of Python source on every start (PyMuPDF import: 1.0 s -> 0.15 s);
* the zip is *stored* (not deflated), so the HTTP layer's brotli/gzip compresses it far better than zip's deflate
  (PyMuPDF over the wire: 16.9 -> 13.1 MB with brotli).

The build Python must have Pyodide's minor version (bytecode format); otherwise sources are kept (still works,
starts slower). Wheels listed in Pyodide's lock file get their new sha256 written there, so its integrity check passes.

Every zip entry is written the same way whatever the build machine (:func:`entry`): a fixed time, plain file
permissions, Unix as the creating system. A zip then depends on its file names and contents only, so the engine
folder name (a hash of the files) changes only when the engine really does - not with the build time, a fresh
``git checkout`` or the build OS - and visitors keep their cached 21 MB across releases that change only the page.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import marshal
import sys
import zipfile
from pathlib import Path

SITE = "/lib/python{}.{}/site-packages/"
# Not SOURCE_DATE_EPOCH (usually the commit time): the engine must not change with a commit that leaves it alone.
ZIP_TIME = (1980, 1, 1, 0, 0, 0)  # the earliest time a zip can hold


def entry(name: str) -> zipfile.ZipInfo:
    """A zip entry that depends on its name only: fixed time, rw-r--r-- regular file, created on Unix."""
    info = zipfile.ZipInfo(name, date_time=ZIP_TIME)
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    info.compress_type = zipfile.ZIP_STORED
    return info


def _pyc(source: bytes, name: str) -> bytes:
    code = compile(source, SITE.format(*sys.version_info[:2]) + name, "exec", dont_inherit=True)
    flags = (0b01).to_bytes(4, "little")  # PEP 552 unchecked hash-based pyc: valid without the source next to it
    return importlib.util.MAGIC_NUMBER + flags + importlib.util.source_hash(source) + marshal.dumps(code)


def _repack(path: Path, to_pyc: bool) -> None:
    tmp = path.with_name(path.name + ".tmp")
    record_name = None
    written: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as dst:
        for info in src.infolist():  # in the wheel's own order, directories skipped
            if info.is_dir():
                continue
            data, name = src.read(info), info.filename
            if name.endswith(".dist-info/RECORD"):
                record_name = name  # rewritten last, for the files really in the wheel
                continue
            if to_pyc and name.endswith(".py") and ".dist-info/" not in name:
                data, name = _pyc(data, name), name + "c"
            dst.writestr(entry(name), data)
            written.append((name, data))
        if record_name:
            dst.writestr(entry(record_name), _record(written, record_name))
    tmp.replace(path)


def _record(files: list[tuple[str, bytes]], record_name: str) -> bytes:
    """RECORD listing what the wheel holds now (.pyc instead of .py, files left out gone)."""
    def digest(data: bytes) -> str:
        return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()

    lines = [f"{name},sha256={digest(data)},{len(data)}" for name, data in files] + [f"{record_name},,"]
    return ("\n".join(lines) + "\n").encode()


def repack(lock_path: Path, wheels: list[Path], keep_source: tuple[str, ...] = (), write_lock: bool = True) -> None:
    """``write_lock``: store the repacked wheels' sha256 in ``lock_path`` (Pyodide's own wheels); FormFill's wheel
    is not in that file, so its layer only reads it (for Pyodide's Python version)."""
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
    if write_lock:
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
