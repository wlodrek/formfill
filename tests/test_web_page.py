"""The page of formfill.help as search engines and link previews (LinkedIn, Telegram) read it: no JavaScript runs."""

from __future__ import annotations

import importlib.util
import json
import re
import struct
from html.parser import HTMLParser
from pathlib import Path

from formfill import __version__

WEB = Path(__file__).resolve().parents[1] / "web"


def _build():
    spec = importlib.util.spec_from_file_location("formfill_web_build", WEB / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Head(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, list[str]] = {}
        self.links: dict[str, str] = {}
        self.title = ""
        self.ld = ""
        self._in: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and (key := a.get("property") or a.get("name")):
            self.meta.setdefault(key, []).append(a.get("content") or "")
        elif tag == "link":
            self.links[a.get("rel") or ""] = a.get("href") or ""
        elif tag == "title" or (tag == "script" and a.get("type") == "application/ld+json"):
            self._in = tag

    def handle_endtag(self, tag):
        self._in = None

    def handle_data(self, data):
        if self._in == "title":
            self.title += data
        elif self._in == "script":
            self.ld += data


def test_search_and_link_preview_tags():
    build = _build()
    head = _Head()
    head.feed(build.page("engine/abc/", __version__))
    one = {k: v[0] for k, v in head.meta.items()}
    assert head.title == build.TITLE and one["og:title"] == one["twitter:title"] == build.TITLE
    assert 120 <= len(one["description"]) <= 160, "what Google shows under the link"
    assert head.links["canonical"] == one["og:url"] == "https://formfill.help/"
    assert one["og:image"] == one["twitter:image"] == "https://formfill.help/static/social-preview.png", "absolute"
    assert (one["og:image:width"], one["og:image:height"], one["twitter:card"]) == ("1280", "640", "summary_large_image")
    assert head.meta["og:locale:alternate"] == ["pl_PL", "uk_UA", "be_BY", "de_DE", "ru_RU"]
    ld = json.loads(head.ld)
    assert ld["@type"] == "WebApplication" and ld["softwareVersion"] == __version__ and "<" not in head.ld


def test_crawler_files_ship_and_stay_out_of_the_offline_app():
    build = _build()
    for name in build.SITE_ONLY:  # favicon.ico is generated from the SVG icon
        assert (WEB / "src" / Path(name).name).is_file(), f"{name} is tracked in web/src (CI builds the site too)"
    png = (WEB / "src" / "social-preview.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png[16:24]) == (1280, 640)
    robots = (WEB / "src" / "robots.txt").read_text(encoding="utf-8")
    assert "Disallow: /engine/" in robots and "Sitemap: https://formfill.help/sitemap.xml" in robots
    assert "<loc>https://formfill.help/</loc>" in (WEB / "src" / "sitemap.xml").read_text(encoding="utf-8")
    sw = (WEB / "src" / "sw.js").read_text(encoding="utf-8")
    assert re.search(r'url\.pathname !== home && url\.pathname !== home \+ "index\.html"\) return', sw), \
        "only the app page itself is stored as the offline page"


def test_version_is_one_everywhere():
    pyproject = (WEB.parent / "pyproject.toml").read_text(encoding="utf-8")
    readme = (WEB.parent / "README.md").read_text(encoding="utf-8")
    assert f'version = "{__version__}"' in pyproject and f"version-{__version__}-blue" in readme


def test_the_service_worker_keeps_each_engine_layer_in_a_cache_of_its_own():
    sw = (WEB / "src" / "sw.js").read_text(encoding="utf-8")
    worker = (WEB / "src" / "worker.js").read_text(encoding="utf-8")
    assert 'new Set([SHELL_CACHE, "formfill-vendor-" + VENDOR, "formfill-app-" + APP])' in sw, \
        "activation deletes old releases' caches, never the current vendor layer"
    assert "/\\/engine\\/(vendor|app)\\/([^/]+)\\//" in sw, "an engine file's cache is named after its folder"
    assert 'importScripts(vendor + "pyodide.js")' in worker and '"__VENDOR__"' in worker
    build = _build()
    assert build.fill('a "__VENDOR__" b', {'"__VENDOR__"': '"x"'}, "t") == 'a "x" b'
    for broken in ({'"__APP__"': '"x"'}, {}):
        try:
            build.fill('a "__VENDOR__" b', broken, "t")
        except SystemExit:
            continue
        raise AssertionError("a missing or unfilled placeholder stops the build")
