"""Error hierarchy. Every user-facing failure carries enough context to be fixed without reading code."""

from __future__ import annotations

from dataclasses import dataclass


class FormFillError(Exception):
    """Base class for all engine errors."""


@dataclass(frozen=True)
class Issue:
    """One problem tied to a location (a field id, a style name, a manifest path...)."""

    where: str
    message: str

    def __str__(self) -> str:
        return f"[{self.where}] {self.message}"


class _IssueListError(FormFillError):
    title = "errors"

    def __init__(self, issues: list[Issue]):
        self.issues = list(issues)
        lines = "\n".join(f"  - {issue}" for issue in self.issues)
        super().__init__(f"{len(self.issues)} {self.title}:\n{lines}")


class ManifestError(_IssueListError):
    """The manifest is structurally valid JSON but semantically broken (unknown grid, missing font...)."""

    title = "manifest error(s)"


class DataError(_IssueListError):
    """User data cannot be laid out: missing required value, overflow, pattern mismatch..."""

    title = "data error(s)"


class TemplateMismatchError(FormFillError):
    """The PDF on disk is not the file the manifest was calibrated against."""


class BackendError(FormFillError):
    """A render backend cannot execute the plan (e.g. unsupported page rotation)."""
