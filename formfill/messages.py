"""User-facing messages that the UI can translate.

``Msg`` is a ``str`` (English text, so the CLI, logs and existing comparisons keep working) that also
carries a stable ``code`` and ``params``. The web UI looks the code up in its dictionary
(``ui/static/i18n/<lang>.json`` → ``msg.<code>``) and falls back to the English text.
"""

from __future__ import annotations

from typing import Any


class Msg(str):
    code: str
    params: dict[str, Any]

    def __new__(cls, code: str, text: str, **params: Any) -> "Msg":
        obj = super().__new__(cls, text)
        obj.code = code
        obj.params = {k: _plain(v) for k, v in params.items()}
        return obj

    def __reduce__(self):  # keep code/params through copy/pickle
        return (_rebuild, (self.code, str(self), self.params))


def _rebuild(code: str, text: str, params: dict[str, Any]) -> Msg:
    return Msg(code, text, **params)


def _plain(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return str(value)


def as_json(message: Any) -> dict[str, Any]:
    """``{"code", "params", "text"}`` for the UI; plain strings (e.g. Claude's questions) get no code."""
    return {"code": getattr(message, "code", None), "params": getattr(message, "params", {}), "text": str(message)}


__all__ = ["Msg", "as_json"]
