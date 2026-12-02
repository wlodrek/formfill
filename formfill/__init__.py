"""Universal Form Filling Engine.

Pipeline (RFC-001):  manifest + data  ->  Layout Engine  ->  RenderPlan  ->  RenderBackend  ->  PDF

* ``formfill.manifest``  – template manifest models (what/where) and the compiler that resolves them.
* ``formfill.layout``    – pure typography: turns values into positioned glyph runs (no PDF, no LLM).
* ``formfill.render``    – thin backends that execute a RenderPlan on top of the original PDF.
* ``formfill.geometry``  – finds fillable areas (combs, checkboxes, writing lines) in any blank PDF.
* ``formfill.binder``    – names those areas and maps free-form user data onto them (Claude or offline).
* ``formfill.auto``      – the end-to-end pipeline with a sha256-keyed manifest cache.
* ``formfill.ui``        – the local web app.
"""

__version__ = "0.5.1"
