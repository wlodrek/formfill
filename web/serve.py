"""Preview web/dist exactly as formfill.help serves it: same security headers, caching and precompressed files.

    python web/serve.py [--port 8780] [--mbps 20 --rtt 60]     then open http://127.0.0.1:8780/

The headers below are the contract with the production web server (nginx on the VPS); web/README.md has the
matching nginx snippet. --mbps/--rtt shape the link (one shared bandwidth + a delay per response) to see the
first visit as on a slow connection.
"""

from __future__ import annotations

import argparse
import mimetypes
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DIST = Path(__file__).resolve().parent / "dist"

# Pyodide compiles WebAssembly ('wasm-unsafe-eval'); everything else is this origin only (blob: = results the page
# made itself). No inline scripts or styles, no eval.
CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' blob:; "
       "connect-src 'self' blob:; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
HEADERS = {
    "Content-Security-Policy": CSP,
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
}
TYPES = {".wasm": "application/wasm", ".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
         ".webmanifest": "application/manifest+json", ".ico": "image/x-icon", ".whl": "application/zip", ".zip": "application/zip"}


def cache_control(rel: str) -> str:
    if rel.startswith("engine/"):
        return "public, max-age=31536000, immutable"  # versioned folder: its name changes with its content
    return "no-cache"  # page, scripts, translations: revalidate (ETag) so a new release shows up at once


class Handler(BaseHTTPRequestHandler):
    root = DIST
    mbps = 0.0
    rtt = 0.0
    log = False
    link = threading.Lock()

    def log_message(self, *_args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        rel = self.path.split("?", 1)[0].lstrip("/") or "index.html"
        if rel.endswith("/"):
            rel += "index.html"
        path = (self.root / rel).resolve()
        if self.root not in path.parents or not path.is_file():
            return self._plain(HTTPStatus.NOT_FOUND, b"not found")
        etag = f'"{int(path.stat().st_mtime_ns)}-{path.stat().st_size}"'
        if self.headers.get("If-None-Match") == etag:
            return self._send(HTTPStatus.NOT_MODIFIED, b"", path, rel, etag, None)
        body, encoding = path.read_bytes(), None
        accept = self.headers.get("Accept-Encoding") or ""
        for enc, suffix in (("br", ".br"), ("gzip", ".gz")):
            twin = path.with_name(path.name + suffix)
            if enc in accept and twin.is_file():
                body, encoding = twin.read_bytes(), enc
                break
        self._send(HTTPStatus.OK, body, path, rel, etag, encoding)

    def _send(self, status, body, path, rel, etag, encoding) -> None:
        if self.rtt:
            time.sleep(self.rtt / 1000)
        self.send_response(status)
        ctype = TYPES.get(path.suffix) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Cache-Control", cache_control(rel))
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if encoding:
            self.send_header("Content-Encoding", encoding)
        for k, v in HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.log:  # for web/tests/e2e.mjs: what went over the wire
            print(f"SENT\t{rel}\t{int(status)}\t{len(body)}", flush=True)
        if not self.mbps:
            self.wfile.write(body)
            return
        chunk = 16 * 1024
        for i in range(0, len(body), chunk):
            with self.link:  # one shared line: parallel downloads split the bandwidth
                time.sleep(chunk * 8 / (self.mbps * 1e6))
            self.wfile.write(body[i:i + chunk])

    def _plain(self, status, body) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--mbps", type=float, default=0.0)
    ap.add_argument("--rtt", type=float, default=0.0)
    ap.add_argument("--log", action="store_true", help="print every response (path, status, bytes sent)")
    ap.add_argument("--root", type=Path, default=DIST, help="the folder to serve (default: web/dist)")
    args = ap.parse_args()
    Handler.mbps, Handler.rtt, Handler.log, Handler.root = args.mbps, args.rtt, args.log, args.root.resolve()
    ThreadingHTTPServer.request_queue_size = 128  # browsers open many parallel downloads
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"FormFill web preview: http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
