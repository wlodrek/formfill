"""The UI's API as a function call instead of HTTP, for the browser build (Pyodide in a Web Worker).

    bridge = Bridge(Path("/jobs"))                       # a folder on the browser's in-memory file system
    bridge.status()                                      # the same JSON as GET /api/status
    bridge.call("api/fill", payload_json)                # JSON text, see below

Replies: ``{"ok": true, "result": {...}, "files": {url: path}}`` or ``{"ok": false, "status": 422, "error": ...,
"code": ..., "params": ...}`` - ``result`` and the error body are exactly what the local server answers, so the page
does not care where the engine runs. Files are not copied: ``files`` maps every URL the result mentions (preview
pages, the filled PDF) to its path on the in-memory file system, the worker reads them and the page gets ``blob:``
URLs. The local server names downloads with ``Content-Disposition``; here the names travel in the result
(``download_name``, ``profile_name``).

Offline only: the binder is the heuristic one whatever the page asks (``allow_cloud`` is ignored), and only the last
``keep`` jobs stay in memory, so a long session does not grow the tab without bound.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from formfill.auto.registry import TemplateRegistry
from formfill.binder import HeuristicBinder
from formfill.errors import FormFillError
from formfill.ui.server import App, _error, download_name


class Bridge:
    def __init__(self, workdir: Path, registry: TemplateRegistry | None = None, keep: int = 2):
        self.app = App(workdir=workdir, registry=registry, binder_factory=lambda _name: HeuristicBinder())
        self.routes = {"api/fill": self.app.fill, "api/harvest": self.app.harvest, "api/rerender": self.app.rerender}
        self.keep = keep
        self._recent: list[str] = []

    def status(self) -> dict[str, Any]:
        return {**self.app.status(), "claude": False}

    def call(self, endpoint: str, payload: str) -> str:
        return json.dumps(self._call(endpoint.lstrip("/"), payload), ensure_ascii=False)

    def _call(self, endpoint: str, payload: str) -> dict[str, Any]:
        handler = self.routes.get(endpoint)
        if handler is None:
            return {"ok": False, "status": 404, "error": "not found"}
        try:
            body = json.loads(payload or "{}")
            if not isinstance(body, dict):
                raise ValueError("payload must be an object")
        except ValueError:
            return {"ok": False, "status": 400, "error": "malformed JSON", "code": "srv.bad_json"}
        body.pop("allow_cloud", None)
        try:
            result = handler(body)
        except FormFillError as exc:
            return {"ok": False, "status": 422, **_error(exc)}
        except Exception as exc:  # the page shows it like the server's 500, the worker keeps running
            detail = f"{type(exc).__name__}: {exc}"
            return {"ok": False, "status": 500, "error": detail, "code": "srv.internal", "params": {"detail": detail}}

        job = self.app.job(result["job"])
        files = {page["url"]: str(job.dir / f"page_{page['n']}.png") for page in result["pages"]}
        if result.get("download"):
            files[result["download"]] = str(job.dir / "filled.pdf")
        result["download_name"] = download_name(job.title, "_filled.pdf") if result.get("download") else None
        result["profile_name"] = download_name(job.title, "_profile.json")
        self._remember(job.id)
        return {"ok": True, "result": result, "files": files}

    def _remember(self, job_id: str) -> None:
        if job_id in self._recent:
            self._recent.remove(job_id)
        self._recent.append(job_id)
        while len(self._recent) > self.keep:
            old = self._recent.pop(0)
            with self.app.lock:
                job = self.app.jobs.pop(old, None)
            if job is not None:
                shutil.rmtree(job.dir, ignore_errors=True)


__all__ = ["Bridge"]
