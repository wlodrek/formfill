"""End-to-end automatic filling: any blank PDF + free-form text -> filled PDF.

    prepare()  sha256 -> curated manifest | cached manifest | detect + label + build + cache
    extract()  binder pulls values for the template's fields out of the user's text
    render()   coerce values -> lenient layout -> overlay -> per-field report

A PDF that is already partly filled in (in any program) is completed, never overwritten: fields are
detected as if the form were blank, values already on the sheet are found by the harvester
(:mod:`formfill.harvest`) and those fields are reported as ``prefilled`` and left alone. FormFill draws
on top of a page and cannot erase what is printed there.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from formfill.auto.manifest_builder import build_manifest
from formfill.auto.registry import TemplateRegistry
from formfill.binder.base import Binder
from formfill.binder.fields import FieldInfo, FormContext, coerce, describe_fields, form_context, nest
from formfill.binder.heuristic import HeuristicBinder
from formfill.errors import FormFillError
from formfill.lexicon import fold
from formfill.messages import Msg, as_json
from formfill.geometry.detector import detect_layout
from formfill.layout.engine import layout_lenient
from formfill.manifest.compiler import CompiledTemplate, load_template
from formfill.manifest.models import CompositeField, MultilineField, RadioField
from formfill.render.base import get_backend

Progress = Callable[[str], None]
Box = tuple[float, float, float, float]
DETECTOR_VERSION = 3  # cached manifests built by an older detector are rebuilt (v2: fill-aware, in-line labels;
# v3: no fields on heading rules and frame borders, printed hints and lettering are not fill-in)
PREFILLED = "prefilled.json"


@dataclass
class Prepared:
    template: CompiledTemplate
    source: str  # curated | cache | new
    fields: list[FieldInfo]
    labeled_by: str
    _context: FormContext | None = None
    prefilled: dict[str, Any] = field(default_factory=dict)  # field key -> value already on the sheet
    warnings: list[Any] = field(default_factory=list)  # Msg: e.g. scanned pages that were skipped

    @property
    def open_fields(self) -> list[FieldInfo]:
        """Fields still empty on the sheet: the only ones FormFill may draw into."""
        return [f for f in self.fields if f.key not in self.prefilled]

    @property
    def title(self) -> str:
        return self.template.manifest.template.title

    @property
    def context(self) -> FormContext:
        """Form language + field concepts (multilingual lexicon), computed once."""
        if self._context is None:
            self._context = form_context(self.fields, self.template.manifest.template.locale)
        return self._context


@dataclass
class FieldResult:
    key: str
    label: str
    kind: str
    constraints: str
    value: Any
    status: str  # filled | empty | error | prefilled (already on the sheet, left untouched)
    message: str = ""
    boxes: list[tuple[int, Box]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)  # [{"code", "params", "text"}] for the UI
    limits: dict[str, Any] = field(default_factory=dict)
    lines: list[str] | None = None  # multiline: the text drawn on each writing line ("" = empty line)


@dataclass
class FillResult:
    prepared: Prepared
    output_pdf: Path
    fields: list[FieldResult]
    questions: list[str]
    binder: str
    values: dict[str, Any]
    raw_values: dict[str, Any] = field(default_factory=dict)

    def profile(self) -> dict[str, Any]:
        """Portable profile of the data entered (coerced where valid, as given otherwise)."""
        from formfill.profile import export_profile

        values = {k: v for k, v in self.raw_values.items() if v is not None and v != ""}
        values.update(self.values)
        values.update(self.prepared.prefilled)  # the sheet is what the document says
        p = self.prepared
        return export_profile(p.fields, values, title=p.title, kind="fill", locale=p.template.manifest.template.locale)

    @property
    def filled(self) -> int:
        return sum(f.status == "filled" for f in self.fields)

    @property
    def prefilled(self) -> int:
        return sum(f.status == "prefilled" for f in self.fields)

    @property
    def errors(self) -> list[FieldResult]:
        return [f for f in self.fields if f.status == "error"]


def prepare(pdf: bytes, binder: Binder, registry: TemplateRegistry | None = None, *, name: str = "form.pdf",
            refresh: bool = False, progress: Progress | None = None) -> Prepared:
    say = progress or (lambda _msg: None)
    registry = registry or TemplateRegistry()
    sha = hashlib.sha256(pdf).hexdigest()
    found = None if refresh else registry.find(sha)
    if found and found[1] == "cache" and registry.meta(sha).get("labeled_by") == "heuristic" and binder.name != "heuristic":
        say("form was labelled offline before - refining the labels with Claude")
        found = None
    if found and found[1] == "cache" and (registry.meta(sha).get("detector") != DETECTOR_VERSION
                                          or not (found[0].parent / PREFILLED).is_file()
                                          or not registry.meta(sha).get("candidates")):
        found = None  # built before fill-aware detection, interrupted, or empty (scans used to be cached): rebuild
    if found:
        path, source = found
        say(f"form recognised ({'curated template' if source == 'curated' else 'cache'})")
        labeled_by = registry.meta(sha).get("labeled_by", "manual") if source == "cache" else "manual"
        template = load_template(path)
        prefilled = _read_json(path.parent / PREFILLED) if source == "cache" else {}
        return Prepared(template, source, describe_fields(template), labeled_by, prefilled=prefilled)

    say("new form: looking for cells, checkboxes and lines")
    from formfill.harvest import harvest  # the harvester builds on the detector

    harvested = harvest(pdf)  # raises form.scanned for an image-only PDF: nothing is cached
    layout = (harvested.layout if harvested.items and harvested.layout is not None
              else detect_layout(pdf, harvested.scans))  # a blank form: the raw scans, not scanned twice
    if not layout.candidates:
        raise FormFillError(Msg("form.no_fields", "no fillable fields found (no comb cells, writing lines, boxes "
                                "or checkboxes): this PDF is not a form FormFill can fill"))
    if harvested.items:
        say(f"the PDF already holds {len(harvested.items)} values: only empty fields will be filled")
    say(f"found {len(layout.candidates)} fields; labelling them ({binder.name})")
    labels = binder.label(layout)
    target_dir = registry.cache_dir / sha
    title = harvested.title if harvested.title not in ("", "PDF") else _title(layout, name)  # largest heading
    manifest = build_manifest(layout, labels, registry.font_for(target_dir), title)
    path = registry.store(sha, pdf, manifest, {
        "meta.json": {"labeled_by": binder.name, "source_name": name, "candidates": len(layout.candidates),
                      "detector": DETECTOR_VERSION},
        "detection.json": layout.model_dump(mode="json"),
        "labels.json": [lab.model_dump() for lab in labels],
    })
    template = load_template(path)
    fields = describe_fields(template)
    prefilled = _prefilled(template, fields, harvested.items)
    (path.parent / PREFILLED).write_text(json.dumps(prefilled, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    warnings = [scanned_warning(harvested.scanned_pages)] if harvested.scanned_pages else []
    return Prepared(template, "new", fields, binder.name, prefilled=prefilled, warnings=warnings)


def scanned_warning(pages: list[int]) -> Msg:
    listed = ", ".join(map(str, pages))
    return Msg("form.scanned_pages", f"page(s) {listed} are scans (only an image) and were skipped", pages=listed)


def _prefilled(template: CompiledTemplate, fields: list[FieldInfo], items: list[Any]) -> dict[str, Any]:
    """Field key -> value for every field that a harvested value sits in (boxes overlap by half or more)."""
    boxes = field_boxes(template)
    out: dict[str, Any] = {}
    for info in fields:
        for item in items:
            if item.value in (None, "") or info.key in out:
                continue
            if any(page == item.page and _overlap(box, item.box) >= 0.5 * min(_area(box), _area(item.box))
                   for fid in info.field_ids for page, box in boxes.get(fid, [])):
                out[info.key] = item.value
    return out


def _overlap(a: Box, b: Box) -> float:
    w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _area(b: Box) -> float:
    return max((b[2] - b[0]) * (b[3] - b[1]), 1e-6)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _drawn_lines(plan: Any, info: FieldInfo, value: Any) -> list[str]:
    """Text on each writing line as laid out; the value's own lines when nothing could be drawn (an error)."""
    count = info.lines or 1
    lines = [""] * count
    drawn = False
    for run in plan.runs:
        for fid in info.field_ids:
            if run.field_id.startswith(f"{fid}.line."):
                index = int(run.field_id.rsplit(".", 1)[1])
                if index < count:
                    lines[index], drawn = run.text, True
    if not drawn and isinstance(value, str) and value:
        given = value.split("\n")
        lines = (given + [""] * count)[:max(count, len(given))]
    return lines


def _prefilled_result(info: FieldInfo, on_sheet: Any, wanted: Any, boxes: dict[str, list[tuple[int, Box]]]) -> FieldResult:
    """A field the sheet already answers: shown with that value, never drawn over."""
    messages = []
    if wanted not in (None, "") and fold(" ".join(str(wanted).split())) != fold(" ".join(str(on_sheet).split())):
        messages.append(Msg("value.prefilled", f"already filled in on the sheet ({on_sheet}); FormFill writes on top "
                            "of a page and cannot replace it", sheet=str(on_sheet)))
    return FieldResult(
        key=info.key, label=info.label, kind=info.kind, constraints=info.format_note(), value=on_sheet,
        status="prefilled", message="; ".join(messages),
        boxes=[b for f in info.field_ids for b in boxes.get(f, [])],
        issues=[as_json(m) for m in messages], limits=info.limits(),
    )


def binder_for(text: str, binder: Binder) -> Binder:
    """A saved profile maps deterministically and offline: it is never sent to the cloud."""
    from formfill.profile import load_profile

    return HeuristicBinder() if load_profile(text) is not None else binder


def extract(prepared: Prepared, text: str, binder: Binder, progress: Progress | None = None) -> tuple[dict[str, Any], list[str]]:
    from formfill.profile import load_profile

    binder = binder_for(text, binder)
    (progress or (lambda _m: None))(f"mapping data to fields ({binder.name})")
    # A profile is matched slot by slot over the whole form (person 1, person 2 ...); anything else only
    # competes for the empty fields, so 'Nazwisko: X' completes the form instead of hitting a filled field.
    fields = prepared.fields if load_profile(text) is not None else prepared.open_fields
    result = binder.extract(fields, text)
    values = {k: v for k, v in result.values.items() if k not in prepared.prefilled}
    return values, [_already_on_sheet(q, prepared) for q in result.questions]


def _already_on_sheet(question: Any, prepared: Prepared) -> Any:
    """'No field for Nazwisko' becomes 'Nazwisko is already filled in on the sheet' when that is the reason."""
    if not prepared.prefilled or getattr(question, "code", None) != "binder.no_field":
        return question
    label = question.params.get("label", "")
    filled = [f for f in prepared.fields if f.key in prepared.prefilled]
    if HeuristicBinder().extract(filled, f"{label}: x").values:
        return Msg("binder.prefilled", f"'{label}' is already filled in on the sheet; only empty fields are filled",
                   label=label)
    return question


def render(prepared: Prepared, values: dict[str, Any], output: Path, *, questions: list[str] | None = None,
           binder: str = "", backend: str = "pymupdf") -> FillResult:
    problems: dict[str, str] = {}
    clean: dict[str, Any] = {}
    ctx = prepared.context
    for info in prepared.open_fields:
        value, problem = coerce(info, values.get(info.key), concept=ctx.concept(info.key), lang=ctx.lang)
        if value is not None:
            clean[info.key] = value
        if problem:
            problems[info.key] = problem

    template = prepared.template
    plan, issues = layout_lenient(template, nest(clean))
    pdf = template.verify_template()
    get_backend(backend).render(pdf, plan, output)

    boxes = field_boxes(template)
    results: list[FieldResult] = []
    for info in prepared.fields:
        if info.key in prepared.prefilled:
            results.append(_prefilled_result(info, prepared.prefilled[info.key], values.get(info.key), boxes))
            continue
        messages = [problems[info.key]] if info.key in problems else []
        messages += [i.message for i in issues if any(i.where == f or i.where.startswith(f + ".") for f in info.field_ids)]
        messages = list(dict.fromkeys(messages))
        value = clean.get(info.key, values.get(info.key))
        drawn = any(r.field_id == f or r.field_id.startswith(f + ".") for r in plan.runs for f in info.field_ids)
        if info.kind == "checkbox" and value is False:
            drawn = True  # an unchecked box is a deliberate answer
        status = "error" if messages and value is not None else ("filled" if drawn else "empty")
        results.append(FieldResult(
            key=info.key, label=info.label, kind=info.kind, constraints=info.format_note(), value=value,
            status=status, message="; ".join(messages),
            boxes=[b for f in info.field_ids for b in boxes.get(f, [])],
            issues=[as_json(m) for m in messages], limits=info.limits(),
            lines=_drawn_lines(plan, info, value) if info.kind == "multiline" else None,
        ))
    return FillResult(prepared, output, results, questions or [], binder, clean, dict(values))


def auto_fill(pdf: bytes | str | Path, text: str, output: str | Path, binder: Binder, *,
              registry: TemplateRegistry | None = None, refresh: bool = False,
              progress: Progress | None = None) -> FillResult:
    name = "form.pdf"
    if not isinstance(pdf, bytes):
        name = Path(pdf).name
        pdf = Path(pdf).read_bytes()
    prepared = prepare(pdf, binder, registry, name=name, refresh=refresh, progress=progress)
    values, questions = extract(prepared, text, binder, progress)
    return render(prepared, values, Path(output), questions=questions, binder=binder_for(text, binder).name)


# --------------------------------------------------------------------------- helpers


def field_boxes(template: CompiledTemplate) -> dict[str, list[tuple[int, Box]]]:
    """Paper area of every field, for highlighting in previews."""
    out: dict[str, list[tuple[int, Box]]] = {}
    for fid, spec in template.manifest.fields.items():
        if isinstance(spec, CompositeField):
            rows = [template.comb_row(g) for g in spec.parts.values()]
            out[fid] = [(r.page, _union(r.cells)) for r in rows]
        elif spec.type == "comb":
            out[fid] = [(row.page, _union(row.cells)) for row in template.comb_rows(spec)]  # type: ignore[arg-type]
        elif isinstance(spec, MultilineField):  # one box per writing line, top to bottom
            out[fid] = [(spec.page, (spec.x0, y, spec.x1, y + spec.line_h)) for y in spec.lines]
        elif isinstance(spec, RadioField):
            out[fid] = [(o.page, _box(o.rect)) for o in spec.options.values()]
        else:
            out[fid] = [(spec.page, _box(spec.rect))]  # type: ignore[union-attr]
    return out


def _union(cells) -> Box:
    return (cells[0][0], cells[0][1], cells[-1][0] + cells[-1][2], cells[0][1] + cells[0][3])


def _box(rect) -> Box:
    return (rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3])


def _title(layout, name: str) -> str:
    first_page = sorted((t for t in layout.text if t.page == 1), key=lambda t: -t.box[3])
    for line in first_page:
        if len(line.text.split()) >= 3 and sum(ch.isalpha() for ch in line.text) >= 12:
            return line.text[:120]
    return name
