"""Data binding: name a form's fields and map free-form user data onto them."""

from formfill.binder.base import Binder, BinderError, Extraction, FieldLabel
from formfill.binder.claude import ClaudeBinder, FallbackBinder, claude_available, get_binder
from formfill.binder.fields import FieldInfo, coerce, describe_fields, nest
from formfill.binder.heuristic import HeuristicBinder

__all__ = [
    "Binder", "BinderError", "ClaudeBinder", "FallbackBinder", "Extraction", "FieldInfo", "FieldLabel", "HeuristicBinder",
    "claude_available", "coerce", "describe_fields", "get_binder", "nest",
]
