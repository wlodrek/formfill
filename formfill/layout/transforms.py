"""Named, deterministic text transforms referenced from manifests (``"transform": ["upper"]``)."""

from __future__ import annotations

import re
from typing import Callable

TRANSFORMS: dict[str, Callable[[str], str]] = {
    "upper": str.upper,
    "strip": str.strip,
    # runs of spaces become one; line breaks stay (a multiline field keeps the lines the user chose)
    "collapse_spaces": lambda s: "\n".join(re.sub(r"[^\S\n]+", " ", line).strip() for line in s.split("\n")).strip("\n"),
    "digits_only": lambda s: re.sub(r"\D", "", s),
}


def apply_transforms(text: str, names: tuple[str, ...] | list[str]) -> str:
    for name in names:
        text = TRANSFORMS[name](text)
    return text
