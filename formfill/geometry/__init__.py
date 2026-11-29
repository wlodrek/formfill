"""Geometry Extractor: find fillable areas (combs, checkboxes, writing lines) in any blank PDF."""

from formfill.geometry.detector import build_transcript, candidate_token, detect_layout
from formfill.geometry.models import Candidate, CombSegment, DetectedLayout, TextLine

__all__ = ["Candidate", "CombSegment", "DetectedLayout", "TextLine", "build_transcript", "candidate_token", "detect_layout"]
