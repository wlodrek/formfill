"""Where manifests live: hand-curated templates first, then the auto-generated cache keyed by sha256."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

import formfill

_PACKAGE_ROOT = Path(formfill.__file__).resolve().parents[1]


def home() -> Path:
    """Project root holding ``templates/`` and ``fonts/`` (override with FORMFILL_HOME)."""
    env = os.environ.get("FORMFILL_HOME")
    return Path(env).expanduser().resolve() if env else _PACKAGE_ROOT


class TemplateRegistry:
    def __init__(self, templates_dir: Path | None = None, cache_dir: Path | None = None):
        self.templates_dir = templates_dir or home() / "templates"
        self.cache_dir = cache_dir or self.templates_dir / "cache"

    def find(self, sha256: str) -> tuple[Path, str] | None:
        """``(manifest path, 'curated' | 'cache')`` for a known PDF, else None."""
        for manifest in sorted(self.templates_dir.glob("*/manifest.json")):
            if manifest.parent.parent == self.templates_dir and manifest.parent != self.cache_dir:
                if _sha_of(manifest) == sha256:
                    return manifest, "curated"
        cached = self.cache_dir / sha256 / "manifest.json"
        if cached.is_file():
            return cached, "cache"
        return None

    def meta(self, sha256: str) -> dict[str, Any]:
        path = self.cache_dir / sha256 / "meta.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def store(self, sha256: str, pdf: bytes, manifest: dict[str, Any], extras: dict[str, Any]) -> Path:
        """Write ``template.pdf`` + ``manifest.json`` + extras atomically into ``cache/<sha256>/``."""
        target = self.cache_dir / sha256
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{sha256[:8]}-", dir=self.cache_dir))
        try:
            (staging / "template.pdf").write_bytes(pdf)
            _write_json(staging / "manifest.json", manifest)
            for name, payload in extras.items():
                _write_json(staging / name, payload)
            if target.exists():
                shutil.rmtree(target)
            staging.rename(target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        return target / "manifest.json"

    def font_for(self, manifest_dir: Path) -> str:
        """Font path relative to a manifest directory."""
        font = home() / "fonts" / "DejaVuSans-Bold.ttf"
        try:  # both sides resolved: a symlinked folder (macOS /var -> /private/var) would point the path astray
            return Path(os.path.relpath(font, manifest_dir.resolve())).as_posix()
        except ValueError:  # Windows: the cache and FormFill on different drives (C: / D:) - no relative path exists
            return font.as_posix()


def _sha_of(manifest: Path) -> str | None:
    try:
        return json.loads(manifest.read_text(encoding="utf-8"))["template"]["source"]["sha256"]
    except (OSError, KeyError, ValueError, TypeError):
        return None


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
