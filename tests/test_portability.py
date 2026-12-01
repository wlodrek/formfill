"""Windows one-click start and platform-neutral file handling."""

from __future__ import annotations

import re
from pathlib import Path

from tests.conftest import ROOT


def test_windows_launcher_is_crlf_and_self_installing():
    raw = (ROOT / "FormFill.bat").read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n"), "cmd.exe needs CRLF line endings"
    text = raw.decode("ascii")
    assert "chcp 65001" in text and "PYTHONUTF8=1" in text       # UTF-8 console and file I/O
    assert "py -3" in text and "python -c" in text                # python.org launcher or PATH python
    assert "-m venv .venv" in text and "pip install" in text and "-m formfill.cli ui" in text
    assert "winget install Python.Python" in text                # a way out when Python is missing


def test_package_text_io_always_names_an_encoding():
    """Windows defaults to a legacy code page; every text read/write must say UTF-8."""
    offenders = []
    for path in [*(ROOT / "formfill").rglob("*.py"), *(ROOT / "web").glob("*.py")]:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\.(read_text|write_text)\(", line) and "encoding" not in line:
                offenders.append(f"{path.relative_to(ROOT)}:{n}")
    assert offenders == []


def test_cached_manifests_use_portable_font_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMFILL_HOME", str(tmp_path))
    from formfill.auto.registry import TemplateRegistry

    path = TemplateRegistry(templates_dir=tmp_path / "t").font_for(tmp_path / "templates" / "cache" / "abc")
    assert "\\" not in path and path.endswith("fonts/DejaVuSans-Bold.ttf")


def test_font_path_across_windows_drives_is_absolute(tmp_path, monkeypatch):
    """Windows: cache on C:, FormFill on D: - os.path.relpath raises; the manifest gets the absolute path."""
    import formfill.auto.registry as registry

    def other_drive(path, start=None):
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(registry.os.path, "relpath", other_drive)
    path = registry.TemplateRegistry(templates_dir=tmp_path / "t").font_for(tmp_path / "cache" / "abc")
    assert Path(path).is_absolute() and Path(path).is_file() and "\\" not in path


def test_new_data_files_ship_with_the_package():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "lexicon/data/*.json" in text and "ui/static/i18n/*.json" in text
    assert Path(ROOT / "formfill" / "ui" / "static" / "i18n.js").is_file()


# --------------------------------------------------------------------------- Sprint 4: Linux


import os
import shutil
import stat
import subprocess
import sys

import pytest

# bash, desktop entries and the XDG menu exist on Linux/macOS only; Windows has FormFill.bat (tested above)
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="bash launcher / XDG desktop entries: Linux & macOS")

FIELD_CODES = {"%f", "%F", "%u", "%U", "%i", "%c", "%k"}
MAIN_CATEGORIES = {"AudioVideo", "Audio", "Video", "Development", "Education", "Game", "Graphics", "Network",
                   "Office", "Science", "Settings", "System", "Utility"}


def parse_desktop(text: str) -> dict[str, dict[str, str]]:
    """Desktop Entry spec 1.5 checks that matter for launchers; returns {group: {key: value}}."""
    groups: dict[str, dict[str, str]] = {}
    current = None
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith("["):
            assert re.fullmatch(r"\[[^\[\]\x00-\x1f]+\]", line), f"line {n}: bad group header"
            current = line[1:-1]
            assert current not in groups, f"line {n}: duplicate group"
            assert groups or current == "Desktop Entry", "the first group must be [Desktop Entry]"
            groups[current] = {}
            continue
        assert current is not None, f"line {n}: key before any group"
        key, sep, value = line.partition("=")
        assert sep and re.fullmatch(r"[A-Za-z0-9-]+(\[[A-Za-z_@.]+\])?", key.strip()), f"line {n}: bad key {key!r}"
        assert key.strip() not in groups[current], f"line {n}: duplicate key {key!r}"
        groups[current][key.strip()] = value.strip()
    entry = groups["Desktop Entry"]
    assert entry.get("Type") == "Application" and entry.get("Name") and entry.get("Exec")
    assert entry.get("Version", "1.5") in {"1.0", "1.1", "1.2", "1.3", "1.4", "1.5"}
    for key in ("Terminal", "StartupNotify", "NoDisplay", "Hidden"):
        assert entry.get(key, "false") in {"true", "false"}, key
    for key in ("Categories", "Keywords"):
        assert entry.get(key, ";").endswith(";"), f"{key} is a list and ends with ';'"
    assert set(entry.get("Categories", "").split(";")) & MAIN_CATEGORIES, "a main category puts it in a menu"
    icon = entry.get("Icon", "")
    assert icon.startswith("/") or ("/" not in icon and not icon.endswith((".png", ".svg"))), "icon: path or theme name"
    return groups


def exec_argv(value: str) -> list[str]:
    """Unescape a string value, then split Exec per the spec (double quotes; \\ " ` $ escaped inside)."""
    raw = re.sub(r"\\(.)", lambda m: {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(m[1], "\\" + m[1]), value)
    args, cur, quoted, i, have = [], "", False, 0, False
    while i < len(raw):
        ch = raw[i]
        if quoted:
            if ch == "\\":
                assert raw[i + 1] in '"`$\\', f"only \\\" \\` \\$ \\\\ may be escaped in Exec: {raw!r}"
                cur += raw[i + 1]
                i += 2
                continue
            if ch == '"':
                quoted = False
            else:
                cur += ch
        elif ch == '"':
            quoted, have = True, True
        elif ch == " ":
            if cur or have:
                args.append(cur)
            cur, have = "", False
        else:
            assert ch not in "\t\n'><~|&;$*?#()`\\", f"reserved character {ch!r} must be quoted: {raw!r}"
            cur += ch
        i += 1
    assert not quoted, "unterminated quote"
    if cur or have:
        args.append(cur)
    for a in args:
        codes = re.findall(r"%.", a)
        assert all(c in FIELD_CODES or c == "%%" for c in codes), f"unknown field code in {a!r}"
    return args


@posix_only
def test_linux_launcher_is_a_portable_bash_script():
    path = ROOT / "FormFill.sh"
    raw = path.read_bytes()
    assert raw.startswith(b"#!/usr/bin/env bash\n") and b"\r" not in raw, "LF line endings, env bash"
    assert os.stat(path).st_mode & stat.S_IXUSR, "chmod +x FormFill.sh"
    assert subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode == 0, "bash syntax"
    text = raw.decode("utf-8")
    assert "sys.version_info < (3, 10)" in text and "-m venv" in text and "pip install" in text
    assert '-m formfill.cli ui "$@"' in text, "options such as --no-browser / --host / --port go through"
    assert all(hint in text for hint in ("apt install", "dnf install", "pacman -S", "zypper install"))
    if shutil.which("shellcheck"):
        assert subprocess.run(["shellcheck", "-S", "warning", str(path)]).returncode == 0


@posix_only
def test_desktop_entry_in_the_project_folder_launches_the_script(tmp_path):
    text = (ROOT / "FormFill.desktop").read_text(encoding="utf-8")
    assert os.stat(ROOT / "FormFill.desktop").st_mode & stat.S_IXUSR, "file managers launch executable entries"
    entry = parse_desktop(text)["Desktop Entry"]
    assert entry["Terminal"] == "true" and entry["Icon"] == "formfill"
    assert all(f"Comment[{lang}]" in entry for lang in ("be", "pl", "ru", "uk", "de"))
    argv = exec_argv(entry["Exec"])
    assert argv[:2] == ["bash", "-c"] and argv[-1] == "%k", "%k: the entry finds FormFill.sh next to itself"

    folder = tmp_path / "my forms $HOME \"x\""  # spaces, a dollar and quotes in the path stay literal
    folder.mkdir()
    (folder / "FormFill.sh").write_text('#!/bin/sh\necho "started in $(pwd)"\n', encoding="utf-8")
    (folder / "FormFill.sh").chmod(0o755)
    run = subprocess.run([*argv[:-1], str(folder / "FormFill.desktop")], capture_output=True, text=True, cwd=tmp_path)
    assert run.returncode == 0 and run.stdout.startswith("started"), run.stderr
    if shutil.which("desktop-file-validate"):
        assert subprocess.run(["desktop-file-validate", str(ROOT / "FormFill.desktop")]).returncode == 0


@posix_only
def test_install_adds_a_menu_entry_with_absolute_paths(tmp_path):
    project = tmp_path / "Мае дакументы $X `y` \"z\" 100%"
    (project / "formfill" / "ui" / "static").mkdir(parents=True)
    for name in ("FormFill.sh", "FormFill.desktop"):
        shutil.copy2(ROOT / name, project / name)
    for name in ("icon.svg", "icon-256.png"):
        shutil.copy2(ROOT / "formfill" / "ui" / "static" / name, project / "formfill" / "ui" / "static" / name)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "XDG_DATA_HOME": str(tmp_path / "share")}
    run = subprocess.run(["bash", str(project / "FormFill.sh"), "--install"], capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
    menu = tmp_path / "share" / "applications" / "formfill.desktop"
    entry = parse_desktop(menu.read_text(encoding="utf-8"))["Desktop Entry"]
    assert exec_argv(entry["Exec"]) == [str(project / "FormFill.sh").replace("%", "%%")]
    assert entry["Path"] == str(project) and entry["Icon"] == "formfill"
    assert (tmp_path / "share" / "icons" / "hicolor" / "256x256" / "apps" / "formfill.png").is_file()
    assert (tmp_path / "share" / "icons" / "hicolor" / "scalable" / "apps" / "formfill.svg").is_file()

    run = subprocess.run(["bash", str(project / "FormFill.sh"), "--uninstall"], capture_output=True, text=True, env=env)
    assert run.returncode == 0 and not menu.exists()


def test_icon_ships_with_the_package_and_is_a_real_image():
    import pymupdf

    static = ROOT / "formfill" / "ui" / "static"
    with pymupdf.open(static / "icon.svg") as svg:
        assert svg[0].rect.width == svg[0].rect.height == 256
    png = pymupdf.Pixmap(str(static / "icon-256.png"))
    assert (png.width, png.height) == (256, 256) and png.alpha, "hicolor/256x256 needs a 256 px PNG"
    assert "ui/static/*" in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_ui_command_accepts_host_port_and_no_browser():
    from formfill.cli import build_parser

    args = build_parser().parse_args(["ui", "--host", "0.0.0.0", "--port", "9000", "--no-browser"])
    assert (args.host, args.port, args.no_browser) == ("0.0.0.0", 9000, True)
    defaults = build_parser().parse_args(["ui"])
    assert (defaults.host, defaults.port, defaults.no_browser) == ("127.0.0.1", 8765, False)


def test_host_guard_follows_the_bind_address():
    from formfill.ui.server import allowed_hosts_for

    assert allowed_hosts_for("127.0.0.1") == {"127.0.0.1", "localhost", "::1"}
    assert "192.168.1.20" in allowed_hosts_for("192.168.1.20") and "evil.example" not in allowed_hosts_for("192.168.1.20")
    assert allowed_hosts_for("0.0.0.0") == set() == allowed_hosts_for("::"), "wildcard bind: any name (no rebinding target)"


@pytest.mark.parametrize("display, which, opened", [({}, "/usr/bin/xdg-open", False),
                                                     ({"DISPLAY": ":0"}, "/usr/bin/xdg-open", True),
                                                     ({"WAYLAND_DISPLAY": "wayland-0"}, "/usr/bin/xdg-open", True)])
def test_linux_browser_opens_with_xdg_open_only_on_a_desktop(monkeypatch, display, which, opened):
    from formfill.ui import server

    calls = []
    monkeypatch.setattr(server.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    for k, v in display.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(server.shutil, "which", lambda name: which if name == "xdg-open" else None)
    monkeypatch.setattr(server.subprocess, "Popen", lambda argv, **kw: calls.append(argv))
    monkeypatch.setattr(server.webbrowser, "open", lambda url: calls.append(["webbrowser", url]) or True)
    assert server.launch_browser("http://127.0.0.1:8765/") is opened
    assert calls == ([["/usr/bin/xdg-open", "http://127.0.0.1:8765/"]] if opened else [])
