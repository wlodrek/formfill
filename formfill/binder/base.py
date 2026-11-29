"""Binder contract: (1) name the fields a blank form offers, (2) pull their values out of free text."""

from __future__ import annotations

import re
from typing import Any, Protocol

from pydantic import BaseModel, Field

from formfill.binder.fields import FieldInfo
from formfill.errors import FormFillError
from formfill.geometry.models import DetectedLayout

KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,3}$")


class BinderError(FormFillError):
    """The binder could not produce a result (no credentials, refusal, unparseable answer...)."""


class FieldLabel(BaseModel):
    id: str = Field(description="candidate id from the transcript, e.g. p1_03")
    key: str = Field(description="snake_case dot path naming the value, e.g. applicant.surname")
    description: str = ""
    fill: bool = True


class Extraction(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    questions: list[Any] = Field(default_factory=list)  # str or formfill.messages.Msg (keeps its code)


class Binder(Protocol):
    name: str

    def label(self, layout: DetectedLayout) -> list[FieldLabel]:
        """One label per candidate (``fill=False`` for office-use areas)."""
        ...

    def extract(self, fields: list[FieldInfo], text: str) -> Extraction:
        """Values keyed by ``FieldInfo.key``; unknown values are simply absent."""
        ...


def sanitize_labels(labels: list[FieldLabel], layout: DetectedLayout, fallback: dict[str, FieldLabel]) -> list[FieldLabel]:
    """Make keys valid, unique and free of prefix clashes ('a' vs 'a.b'); fill gaps from ``fallback``."""
    by_id = {lab.id: lab for lab in labels if lab.id in fallback}
    out: list[FieldLabel] = []
    used: set[str] = set()
    for cand in layout.candidates:
        lab = by_id.get(cand.id, fallback[cand.id])
        key = lab.key.strip().lower() if KEY_RE.match(lab.key.strip().lower()) else fallback[cand.id].key
        base, n = key, 2
        while key in used:
            key, n = f"{base}_{n}", n + 1
        used.add(key)
        out.append(lab.model_copy(update={"key": key}))
    keys = {lab.key for lab in out}
    fixed = []
    for lab in out:
        if any(other.startswith(lab.key + ".") for other in keys):
            lab = lab.model_copy(update={"key": lab.key + "_value"})
        fixed.append(lab)
    return fixed
