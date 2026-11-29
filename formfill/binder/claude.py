"""Claude binder: semantic labeling of a blank form and extraction of values from free text.

Two structured-output calls (``client.beta.messages.parse`` validates the answer against a Pydantic
model). Labeling runs once per new form (the manifest is cached); extraction runs on every fill.

Privacy: the form transcript and the user's text are sent to the Anthropic API. Callers must only use
this binder with the user's consent (the UI shows it; the CLI selects it explicitly or via ``auto``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from formfill.binder.base import BinderError, Extraction, FieldLabel, sanitize_labels
from formfill.binder.fields import FieldInfo
from formfill.messages import Msg
from formfill.binder.heuristic import HeuristicBinder
from formfill.geometry.detector import build_transcript
from formfill.geometry.models import DetectedLayout

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

LABEL_SYSTEM = """You prepare blank PDF forms for automatic filling.
You receive the form as a transcript: printed text in reading order, page by page, with fillable areas shown \
as placeholders [[ID kind]]. For EVERY placeholder return:
- id: the placeholder id, unchanged.
- key: a snake_case dot path in English naming the value asked for, grouped by the party it belongs to \
(e.g. applicant.surname, applicant.address.postal_code, guest.birth_date, stay.date_from). Placeholders that \
ask for different things must get different keys. A comb row that only continues the previous row \
(an empty second line under "Surname") gets the previous key with "_line2".
- description: one short line: what to write there, in the form's language followed by English, including \
any format the form prints (e.g. "Data urodzenia / date of birth, boxes: year / month / day").
- fill: false for areas the applicant must not fill (office use, signatures, stamps, fees paid by the office), \
true otherwise.
Use the section headings to tell parties apart (e.g. the inviting person vs. the invited foreigner)."""

EXTRACT_SYSTEM = """You fill a form from the user's free-form data.
You receive the form's fields (key, label, constraints) and the user's text, which may be in any language.
Return a value for a field only when the user's text states it, or when it follows unambiguously \
(reformatting a date, splitting an address into street / house number / postal code, deriving the authority \
named in the text). Never guess or invent personal data: use null instead, and add a short question \
(in the user's language) for missing information that the form clearly requires.
Value rules:
- Respect max characters, option lists and patterns. Dates: follow the pattern or box layout of the field \
(boxes of 4 + 2 + 2 under "year / month / day" means YYYYMMDD order; otherwise ISO YYYY-MM-DD).
- Checkboxes: "true" or "false".
- Keep names and addresses exactly as the user wrote them (do not translate or transliterate names); \
write other answers in the language of the form.
- Put each value once, under its key."""


class _LabeledField(BaseModel):
    id: str
    key: str
    description: str
    fill: bool


class _LabelAnswer(BaseModel):
    fields: list[_LabeledField]


class _Value(BaseModel):
    key: str
    value: str | None


class _ExtractAnswer(BaseModel):
    values: list[_Value]
    questions: list[str]


def claude_available() -> bool:
    """True when the Anthropic SDK can find credentials without asking the user."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


class ClaudeBinder:
    name = "claude"

    def __init__(self, client: Any = None, model: str = DEFAULT_MODEL, effort: str = "medium"):
        self._client = client
        self.model = model
        self.effort = effort

    @property
    def client(self) -> Any:
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic()
        return self._client

    def label(self, layout: DetectedLayout) -> list[FieldLabel]:
        if not layout.candidates:
            return []
        answer: _LabelAnswer = self._ask(LABEL_SYSTEM, build_transcript(layout), _LabelAnswer)
        fallback = {lab.id: lab for lab in HeuristicBinder().label(layout)}
        labels = [FieldLabel(**f.model_dump()) for f in answer.fields]
        return sanitize_labels(labels, layout, fallback)

    def extract(self, fields: list[FieldInfo], text: str) -> Extraction:
        if not fields or not text.strip():
            return Extraction()
        spec = [
            {"key": f.key, "label": f.label, "hint": f.hint, "kind": f.kind, "constraints": f.format_note()}
            for f in fields
        ]
        prompt = f"FORM FIELDS:\n{json.dumps(spec, ensure_ascii=False, indent=1)}\n\nUSER DATA:\n{text}"
        answer: _ExtractAnswer = self._ask(EXTRACT_SYSTEM, prompt, _ExtractAnswer)
        known = {f.key for f in fields}
        values = {v.key: v.value for v in answer.values if v.key in known and v.value not in (None, "")}
        return Extraction(values=values, questions=answer.questions)

    def _ask(self, system: str, user: str, schema: type[BaseModel]) -> Any:
        import anthropic

        try:
            response = self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                betas=[FALLBACK_BETA],
                fallbacks="default",
                output_config={"effort": self.effort},
                system=system,
                messages=[{"role": "user", "content": user}],
                output_format=schema,
            )
        except anthropic.AuthenticationError as exc:
            raise BinderError(Msg("claude.auth", "Claude: invalid or missing ANTHROPIC_API_KEY")) from exc
        except anthropic.RateLimitError as exc:
            raise BinderError(Msg("claude.rate_limit", "Claude: rate limit reached, try again later")) from exc
        except anthropic.APIStatusError as exc:
            raise BinderError(Msg("claude.api_error", f"Claude API error {exc.status_code}: {exc.message}", status=exc.status_code)) from exc
        except anthropic.APIConnectionError as exc:
            raise BinderError(Msg("claude.offline", "Claude: no connection to the API")) from exc
        if response.stop_reason == "refusal":
            raise BinderError(Msg("claude.refused", "Claude refused to process this request"))
        if response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise BinderError(Msg("claude.incomplete", "Claude returned an incomplete answer"))
        return response.parsed_output


class FallbackBinder:
    """Try Claude first; on any ``BinderError`` (offline, rate limit, refusal) use the local binder.

    ``name`` reports the binder that produced the last result; ``warnings`` collects why it fell back."""

    def __init__(self, primary: Any, secondary: Any):
        self.primary, self.secondary = primary, secondary
        self.name = primary.name
        self.warnings: list[str] = []

    def label(self, layout: DetectedLayout) -> list[FieldLabel]:
        return self._call("label", layout)

    def extract(self, fields: list[FieldInfo], text: str) -> Extraction:
        return self._call("extract", fields, text)

    def _call(self, method: str, *args: Any) -> Any:
        try:
            result = getattr(self.primary, method)(*args)
            self.name = self.primary.name
        except BinderError as exc:
            reason = exc.args[0] if exc.args else str(exc)
            self.warnings.append(Msg("claude.fallback", f"{exc} - the offline mapper was used instead",
                                     reason=str(reason), reason_code=getattr(reason, "code", None)))
            result = getattr(self.secondary, method)(*args)
            self.name = self.secondary.name
        return result


def get_binder(name: str = "auto") -> Any:
    """``auto`` -> Claude (with offline fallback) when credentials are configured, else the heuristic binder."""
    if name == "heuristic" or (name == "auto" and not claude_available()):
        return HeuristicBinder()
    if name == "claude":
        return ClaudeBinder()
    if name == "auto":
        return FallbackBinder(ClaudeBinder(), HeuristicBinder())
    raise ValueError(f"unknown binder {name!r}; use auto | claude | heuristic")
