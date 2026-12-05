"""Local web UI (stdlib only): fill any blank PDF from text, or harvest the values of a filled one.

Binds to 127.0.0.1 by default. Requests must carry a local Host header (DNS-rebinding guard) and API
calls must be ``application/json`` (a foreign web page cannot send that cross-origin without CORS,
which this server never grants) from the page's own origin when the browser names one. The page runs under a
strict Content-Security-Policy, so text from a PDF or a profile can only ever be shown, never run. Error replies
name files without their folders. Jobs (filled PDFs, previews) are written under ``output/ui-jobs``.

Headless use (server, Docker, WSL): ``--host`` binds another address on purpose. There is no login,
so anyone who can reach that address can use the app and see its jobs: the start-up line says so.
The Host guard then also accepts that address (or any name for a wildcard bind such as 0.0.0.0).

Errors carry a stable ``code`` (+ ``params``) next to the English text; the page translates it.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import json
import re
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import unicodedata
import webbrowser
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit

from formfill import __version__
from formfill.auto.pipeline import Prepared, binder_for, extract, prepare, render, scanned_warning
from formfill.auto.registry import TemplateRegistry, home
from formfill.binder import claude_available, get_binder
from formfill.errors import FormFillError
from formfill.harvest import HarvestResult, harvest
from formfill.lexicon import LANGS
from formfill.messages import Msg, as_json
from formfill.render.base import get_backend

MAX_UPLOAD = 40 * 1024 * 1024
PREVIEW_DPI = 110
_JOB_ID = re.compile(r"[0-9a-f]{16}")
_ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
WILDCARD = {"0.0.0.0", "::", ""}
# the page's own files only: no inline script or style, nothing from elsewhere, never framed (clickjacking)
PAGE_CSP = ("default-src 'self'; img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'")
PAGE_HEADERS = {"Content-Security-Policy": PAGE_CSP, "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}
# an absolute path (POSIX or Windows) of two or more parts, not inside a word, a URL or a relative path
_ABS_PATH = re.compile(r"(?<![\w.:/\\])(?:[A-Za-z]:)?(?:[\\/][^\s'\"\\/:]+){2,}[\\/]?")


@dataclass
class Job:
    id: str
    dir: Path
    kind: str  # fill | harvest
    values: dict[str, Any]
    prepared: Prepared | None = None
    harvested: HarvestResult | None = None
    questions: list[str] = field(default_factory=list)
    binder: str = ""
    warnings: list[str] = field(default_factory=list)
    revision: int = 0
    profile: dict[str, Any] = field(default_factory=dict)

    @property
    def title(self) -> str:
        if self.prepared is not None:
            return self.prepared.title
        return self.harvested.title if self.harvested is not None else "form"


class App:
    def __init__(self, workdir: Path | None = None, registry: TemplateRegistry | None = None,
                 binder_factory: Callable[[str], Any] = get_binder):
        self.workdir = workdir or home() / "output" / "ui-jobs"
        self.registry = registry or TemplateRegistry()
        self.binder_factory = binder_factory
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def status(self) -> dict[str, Any]:
        return {"version": __version__, "claude": claude_available(), "langs": list(LANGS)}

    def fill(self, payload: dict[str, Any]) -> dict[str, Any]:
        pdf = _decode_pdf(payload.get("pdf"))
        text = str(payload.get("text") or "")
        binder = binder_for(text, self.binder_factory("auto" if payload.get("allow_cloud") else "heuristic"))
        prepared = prepare(pdf, binder, self.registry, name=str(payload.get("filename") or "form.pdf"),
                           refresh=bool(payload.get("refresh")))
        values, questions = extract(prepared, text, binder)
        job = Job(secrets.token_hex(8), Path(), "fill", values, prepared=prepared, questions=questions,
                  binder=binder.name, warnings=[*prepared.warnings, *getattr(binder, "warnings", [])])
        job.dir = self.workdir / job.id
        self._add(job)
        return self._render(job)

    def harvest(self, payload: dict[str, Any]) -> dict[str, Any]:
        pdf = _decode_pdf(payload.get("pdf"))
        result = harvest(pdf)
        job = Job(secrets.token_hex(8), Path(), "harvest", result.values(), harvested=result, binder="harvest",
                  warnings=[scanned_warning(result.scanned_pages)] if result.scanned_pages else [])
        job.dir = self.workdir / job.id
        job.dir.mkdir(parents=True, exist_ok=True)
        (job.dir / "source.pdf").write_bytes(pdf)
        self._add(job)
        return self._render(job)

    def rerender(self, payload: dict[str, Any]) -> dict[str, Any]:
        job = self.job(str(payload.get("job")))
        edits = payload.get("values") or {}
        if not isinstance(edits, dict):
            raise FormFillError(Msg("srv.values_object", "values must be an object"))
        known = set(job.values) | ({f.key for f in job.prepared.fields} if job.prepared else set())
        job.values.update({k: v for k, v in edits.items() if k in known})
        return self._render(job)

    def job(self, job_id: str) -> Job:
        with self.lock:
            job = self.jobs.get(job_id) if _JOB_ID.fullmatch(job_id) else None
        if job is None:
            raise FormFillError(Msg("srv.job_missing", "job not found - fill the document again"))
        return job

    def _add(self, job: Job) -> None:
        with self.lock:
            self.jobs[job.id] = job

    def _render(self, job: Job) -> dict[str, Any]:
        job.dir.mkdir(parents=True, exist_ok=True)
        job.revision += 1
        if job.kind == "harvest":
            return self._render_harvest(job)
        assert job.prepared is not None
        result = render(job.prepared, job.values, job.dir / "filled.pdf", questions=job.questions, binder=job.binder)
        job.profile = result.profile()
        pages = sorted({page for f in result.fields for page, _ in f.boxes}) or [1]
        self._rasterize(job, result.output_pdf, pages)
        fields = [{
            "key": f.key, "label": f.label, "kind": f.kind, "constraints": f.constraints, "value": f.value,
            "status": f.status, "message": f.message, "issues": f.issues, "limits": f.limits, "boxes": f.boxes,
            "lines": f.lines,
        } for f in result.fields]
        return _result_json(job, job.prepared.template.template_pdf, fields, pages,
                            source=job.prepared.source, labeled_by=job.prepared.labeled_by,
                            filled=result.filled, questions=result.questions,
                            prefilled=result.prefilled)

    def _render_harvest(self, job: Job) -> dict[str, Any]:
        assert job.harvested is not None
        h = job.harvested  # its items keep the values read from the sheet; edits only reach the profile
        items = [dataclasses.replace(it, value=job.values.get(f"h{i:03d}", it.value)) for i, it in enumerate(h.items)]
        job.profile = dataclasses.replace(h, items=items).profile()
        pages = sorted({it.page for it in items}) or [1]
        self._rasterize(job, job.dir / "source.pdf", pages)
        fields = [{
            "key": f"h{i:03d}", "label": it.label, "kind": it.kind, "constraints": "", "value": it.value,
            "status": "filled" if it.value not in (None, "") else "empty", "message": "", "issues": [], "limits": {},
            "boxes": [(it.page, it.box)], "source": it.source,
            "original": h.items[i].value, "edited": it.value != h.items[i].value,
        } for i, it in enumerate(items)]
        return _result_json(job, job.dir / "source.pdf", fields, pages, source="harvest", labeled_by="harvest",
                            filled=sum(f["status"] == "filled" for f in fields), questions=[])

    def _rasterize(self, job: Job, pdf: Path, pages: list[int]) -> None:
        for old in job.dir.glob("page_*.png"):
            old.unlink()
        get_backend().rasterize(pdf, job.dir, dpi=PREVIEW_DPI, pages=pages)


def _decode_pdf(data: Any) -> bytes:
    if not isinstance(data, str) or not data:
        raise FormFillError(Msg("srv.no_pdf", "no PDF file was sent"))
    try:
        pdf = base64.b64decode(data.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError):
        raise FormFillError(Msg("srv.bad_upload", "the PDF was damaged in transfer")) from None
    if not pdf.startswith(b"%PDF"):
        raise FormFillError(Msg("srv.not_pdf", "this is not a PDF file"))
    if len(pdf) > MAX_UPLOAD:  # the same limit in the browser build, where no HTTP layer counts the bytes
        raise FormFillError(Msg("srv.too_large", f"file larger than {MAX_UPLOAD >> 20} MB", mb=MAX_UPLOAD >> 20))
    _check_opens(pdf)
    return pdf


def _check_opens(pdf: bytes) -> None:
    """A damaged or password-protected PDF gets a plain answer instead of the PDF library's error."""
    import pymupdf

    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            locked, pages = doc.needs_pass, doc.page_count
    except (RuntimeError, ValueError):  # pymupdf.FileDataError is a RuntimeError
        locked, pages = False, 0
    if locked:
        raise FormFillError(Msg("srv.encrypted_pdf", "this PDF is protected with a password"))
    if pages == 0:
        raise FormFillError(Msg("srv.damaged_pdf", "this PDF is damaged and cannot be opened"))


def _result_json(job: Job, pdf_path: Path, fields: list[dict[str, Any]], pages: list[int], *, source: str,
                 labeled_by: str, filled: int, questions: list[Any], prefilled: int = 0) -> dict[str, Any]:
    import pymupdf  # page sizes for the preview overlay

    sizes: dict[int, tuple[float, float]] = {}
    with pymupdf.open(pdf_path) as doc:
        for n in pages:
            if 1 <= n <= doc.page_count:
                box = doc[n - 1].mediabox
                sizes[n] = (box.width, box.height)

    def pct(page: int, box: tuple[float, float, float, float]) -> dict[str, float]:
        w, h = sizes.get(page, (595.0, 842.0))
        x0, y0, x1, y1 = box
        return {"page": page, "x": x0 / w * 100, "y": (h - y1) / h * 100, "w": (x1 - x0) / w * 100, "h": (y1 - y0) / h * 100}

    for f in fields:
        f["boxes"] = [pct(p, b) for p, b in f["boxes"] if p in sizes]
    return {
        "job": job.id,
        "kind": job.kind,
        "title": job.title,
        "source": source,
        "binder": job.binder,
        "labeled_by": labeled_by,
        "filled": filled,
        "prefilled": prefilled,
        "total": len(fields),
        "questions": [as_json(q) for q in questions],
        "warnings": [as_json(w) for w in job.warnings],
        "download": f"/jobs/{job.id}/filled.pdf?r={job.revision}" if job.kind == "fill" else None,
        "profile_url": f"/jobs/{job.id}/profile.json?r={job.revision}",
        "profile": job.profile,
        "pages": [{"n": n, "url": f"/jobs/{job.id}/page_{n}.png?r={job.revision}",
                   "w": sizes[n][0], "h": sizes[n][1]} for n in pages if n in sizes],
        "fields": fields,
    }


def download_name(title: str, suffix: str) -> str:
    """File name for a download, derived from the form title (Unicode kept, anything else becomes ``_``)."""
    return (re.sub(r"[^\w.-]+", "_", title)[:60].strip("_.") or "form") + suffix  # no hidden '.name' file


def _filename(title: str, suffix: str) -> str:
    """``Content-Disposition`` value with an ASCII fallback and the UTF-8 name (RFC 6266)."""
    raw_name = download_name(title, "")
    ascii_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", unicodedata.normalize("NFKD", raw_name).encode("ascii", "ignore")
                        .decode("ascii")).strip("_.") or "form"
    return f'attachment; filename="{ascii_name}{suffix}"; filename*=UTF-8\'\'{quote(raw_name + suffix)}'


def hide_paths(text: str) -> str:
    """``/Users/anna/forms/tax.pdf`` -> ``…/tax.pdf``: what went wrong, without the folders of the computer."""
    return _ABS_PATH.sub(lambda m: "…/" + re.split(r"[\\/]", m[0].rstrip("\\/"))[-1], text)


def _error(exc: Exception) -> dict[str, Any]:
    message = exc.args[0] if exc.args else str(exc)
    out = as_json(message)
    params = {k: hide_paths(v) if isinstance(v, str) else v for k, v in (out["params"] or {}).items()}
    return {"error": hide_paths(str(exc)), "code": out["code"], "params": params}


def internal_error(exc: Exception) -> dict[str, Any]:
    """An unexpected failure as the page shows it (``srv.internal``)."""
    detail = hide_paths(f"{type(exc).__name__}: {exc}")
    return {"error": detail, "code": "srv.internal", "params": {"detail": detail}}


# --------------------------------------------------------------------------- HTTP


def make_handler(app: App, allowed_hosts: set[str] | None = None) -> type[BaseHTTPRequestHandler]:
    """``allowed_hosts``: Host header names served (default: loopback names); ``set()`` serves any name."""
    allowed = _ALLOWED_HOSTS if allowed_hosts is None else allowed_hosts
    root = resources.files("formfill.ui").joinpath("static")

    def static(name: str) -> bytes:
        return root.joinpath(name).read_bytes()

    index = static("index.html")

    class Handler(BaseHTTPRequestHandler):
        server_version = f"formfill/{__version__}"
        timeout = 120  # a client that announces a body and never sends it does not hold a thread forever

        def log_message(self, fmt: str, *args: Any) -> None:  # keep the terminal quiet
            pass

        def _local(self) -> bool:
            raw = (self.headers.get("Host") or "").strip()
            host = raw[1:].split("]", 1)[0] if raw.startswith("[") else raw.rsplit(":", 1)[0]
            return not allowed or host in allowed

        def _same_origin(self) -> bool:
            """A browser names the page that sends a POST: it must be this app (any other site, ``null``: no)."""
            origin = self.headers.get("Origin")
            if origin is None:  # not a browser (curl, scripts); the Host and JSON checks still apply
                return True
            return urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").strip().lower()

        def do_GET(self) -> None:  # noqa: N802
            if not self._local():
                return self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
            path = self.path.split("?", 1)[0]
            if path == "/":
                return self._send(HTTPStatus.OK, index, "text/html; charset=utf-8", PAGE_HEADERS)
            if path == "/api/status":
                return self._json(HTTPStatus.OK, app.status())
            if path in ("/static/i18n.js", "/static/app.js"):
                return self._send(HTTPStatus.OK, static(path.rsplit("/", 1)[1]), "text/javascript; charset=utf-8")
            if path == "/static/app.css":
                return self._send(HTTPStatus.OK, static("app.css"), "text/css; charset=utf-8")
            if path in ("/static/icon.svg", "/favicon.ico"):
                return self._send(HTTPStatus.OK, static("icon.svg"), "image/svg+xml")
            if path == "/static/icon-256.png":
                return self._send(HTTPStatus.OK, static("icon-256.png"), "image/png")
            m = re.fullmatch(r"/i18n/([a-z]{2})\.json", path)
            if m and m[1] in LANGS:
                return self._send(HTTPStatus.OK, static(f"i18n/{m[1]}.json"), "application/json; charset=utf-8",
                                  {"Cache-Control": "no-cache"})
            m = re.fullmatch(r"/jobs/([0-9a-f]{16})/(filled\.pdf|profile\.json|page_\d{1,3}\.png)", path)
            if m:
                try:
                    job = app.job(m[1])
                except FormFillError as exc:
                    return self._json(HTTPStatus.NOT_FOUND, _error(exc))
                if m[2] == "profile.json":
                    body = json.dumps(job.profile, ensure_ascii=False, indent=2).encode()
                    return self._send(HTTPStatus.OK, body, "application/json; charset=utf-8",
                                      {"Content-Disposition": _filename(job.title, "_profile.json")})
                target = job.dir / m[2]
                if not target.is_file():
                    return self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")
                if m[2] == "filled.pdf":
                    return self._send(HTTPStatus.OK, target.read_bytes(), "application/pdf",
                                      {"Content-Disposition": _filename(job.title, "_filled.pdf")})
                return self._send(HTTPStatus.OK, target.read_bytes(), "image/png", {"Cache-Control": "no-store"})
            self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            if not self._local() or not self._same_origin():
                return self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain")
            if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
                return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "expected application/json", "code": "srv.media_type"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0:  # rfile.read(-1) would read until the client hangs up
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "malformed request", "code": "srv.bad_json"})
            if length > MAX_UPLOAD * 4 // 3 + 4096:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                  {"error": "file larger than 40 MB", "code": "srv.too_large", "params": {"mb": 40}})
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(payload, dict):
                    raise ValueError("payload must be an object")
            except (ValueError, RecursionError):  # '[[[[…' nests deeper than the JSON parser goes
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "malformed JSON", "code": "srv.bad_json"})
            routes = {"/api/fill": app.fill, "/api/harvest": app.harvest, "/api/rerender": app.rerender}
            handler = routes.get(self.path)
            if handler is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            try:
                self._json(HTTPStatus.OK, handler(payload))
            except FormFillError as exc:
                self._json(HTTPStatus.UNPROCESSABLE_ENTITY, _error(exc))
            except Exception as exc:  # surface unexpected failures to the UI instead of a dead socket
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, internal_error(exc))

        def _json(self, status: HTTPStatus, payload: Any) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _send(self, status: HTTPStatus, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class _Server6(_Server):
    address_family = socket.AF_INET6


def make_server(app: App, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Loopback by default; another ``host`` exposes the app to that network (see the module notes)."""
    cls = _Server6 if ":" in host else _Server
    return cls((host, port), make_handler(app, allowed_hosts_for(host)))


def allowed_hosts_for(host: str) -> set[str]:
    """Host header names to serve for a bind address: loopback names, plus the address itself; any for 0.0.0.0."""
    if host in WILDCARD:
        return set()
    return _ALLOWED_HOSTS | {"::1"} | ({host} if host not in LOOPBACK else set())


def launch_browser(url: str) -> bool:
    """Open ``url`` in the desktop browser; False when there is no desktop (SSH, server, container).

    Linux: ``xdg-open`` (the desktop's own choice of browser), only inside a graphical session.
    """
    if sys.platform.startswith("linux"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False
        if opener := shutil.which("xdg-open"):
            subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return True
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


def serve(port: int = 8765, open_browser: bool = True, host: str = "127.0.0.1") -> None:
    app = App()
    for attempt in range(10):
        try:
            server = make_server(app, host=host, port=port + attempt)
            break
        except OSError:
            continue
    else:
        raise FormFillError(f"no free port on {host} in {port}..{port + 9}")
    bound = server.server_address[1]
    shown = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)  # a wildcard is reached locally
    url = f"http://{'[' + shown + ']' if ':' in shown else shown}:{bound}/"
    mode = "Claude + offline mapper" if claude_available() else "offline mapper (ANTHROPIC_API_KEY not set)"
    print(f"FormFill {__version__}: {url}   mode: {mode}   (Ctrl+C to quit)", flush=True)
    if host not in LOOPBACK:
        where = "every network interface" if host in WILDCARD else host
        print(f"WARNING: listening on {where}, port {bound}. There is no password: anyone who can reach it can "
              "use FormFill and see its documents. Use it only on a trusted network or behind a port mapped "
              "to 127.0.0.1 (docker run -p 127.0.0.1:8765:8765 ...).", flush=True)
    if open_browser:
        def launch() -> None:
            if not launch_browser(url):
                print(f"No desktop browser here: open {url} in a browser.", flush=True)
        threading.Timer(0.6, launch).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()


__all__ = ["App", "allowed_hosts_for", "hide_paths", "internal_error", "launch_browser", "make_server", "serve"]
