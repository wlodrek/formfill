"""Automatic filling of any blank PDF: detect -> label -> cache -> extract -> render."""

from formfill.auto.pipeline import FieldResult, FillResult, Prepared, auto_fill, extract, field_boxes, prepare, render
from formfill.auto.registry import TemplateRegistry, home

__all__ = ["FieldResult", "FillResult", "Prepared", "TemplateRegistry", "auto_fill", "extract", "field_boxes",
           "home", "prepare", "render"]
