"""Where FormFill's own files are, and which files a manifest may point at.

A manifest is data that can come from elsewhere (a shared template folder). Its ``template.source.file`` must be in
the manifest's own folder and its fonts there or in FormFill's ``fonts/``: a manifest cannot make FormFill read, embed
or print another file of the computer (``../../.ssh/id_rsa`` as a font, ``/home/me/tax.pdf`` as the blank).
"""

from __future__ import annotations

import os
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def home() -> Path:
    """Project root holding ``templates/`` and ``fonts/`` (override with FORMFILL_HOME)."""
    env = os.environ.get("FORMFILL_HOME")
    return Path(env).expanduser().resolve() if env else _PACKAGE_ROOT


def fonts_dir() -> Path:
    return home() / "fonts"


def inside(path: Path, *roots: Path) -> bool:
    """True when ``path`` (symlinks resolved) lies in one of ``roots``: ``..`` and links cannot lead out."""
    real = path.resolve()
    return any(real.is_relative_to(root.resolve()) for root in roots)


__all__ = ["fonts_dir", "home", "inside"]
