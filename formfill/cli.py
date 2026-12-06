"""Command line interface.

    formfill fill     --manifest M --data D --output O [--plan P] [--preview DIR]
    formfill validate --manifest M [--data D]
    formfill preview  PDF --out DIR [--dpi N] [--pages 1,2]
    formfill auto     BLANK.pdf --text "..." | --text-file F --output O [--profile-out P.json]
    formfill harvest  FILLED.pdf --output profile.json      read the values out of an already filled PDF
    formfill detect   PDF [--json J] [--transcript]
    formfill ui       [--port 8765] [--host 127.0.0.1] [--no-browser]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from formfill.errors import FormFillError
from formfill.layout.engine import build_render_plan
from formfill.manifest.compiler import load_template
from formfill.render.base import get_backend


def _load_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FormFillError(f"data file not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise FormFillError(f"{path} is not valid JSON: {exc}") from None


def _form_pdf(path: Path) -> Path:
    """A PDF to read as a form: it exists, opens, and is a form's size - not a flate bomb (formfill.pdfcheck)."""
    from formfill.pdfcheck import check_pdf

    if not path.is_file():
        raise FormFillError(f"PDF not found: {path}")
    check_pdf(path)
    return path


def _pages(spec: str | None) -> list[int] | None:
    return [int(p) for p in spec.split(",")] if spec else None


def cmd_fill(args: argparse.Namespace) -> int:
    template = load_template(args.manifest)
    pdf = template.verify_template(args.template)
    plan = build_render_plan(template, _load_json(args.data))  # type: ignore[arg-type]
    if args.plan:
        args.plan.parent.mkdir(parents=True, exist_ok=True)
        args.plan.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
    backend = get_backend(args.backend)
    backend.render(pdf, plan, args.output)
    print(f"OK  {template.id}: {len(plan.runs)} glyph runs on pages {plan.pages()} -> {args.output}")
    if args.preview:
        for png in backend.rasterize(args.output, args.preview, dpi=args.dpi):
            print(f"    preview {png}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    template = load_template(args.manifest)
    template.verify_template()
    print(f"OK  manifest {template.id}: {len(template.manifest.fields)} fields, template sha256 verified")
    if args.data:
        plan = build_render_plan(template, _load_json(args.data))  # type: ignore[arg-type]
        print(f"OK  data lays out: {len(plan.runs)} glyph runs")
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    for png in get_backend(args.backend).rasterize(args.pdf, args.out, dpi=args.dpi, pages=_pages(args.pages)):
        print(png)
    return 0


def _read_text(args: argparse.Namespace) -> str:
    if args.text is not None:
        return args.text
    if args.text_file is not None:
        return sys.stdin.read() if str(args.text_file) == "-" else args.text_file.read_text(encoding="utf-8")
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise FormFillError("pass the data with --text, --text-file or on stdin")


def cmd_auto(args: argparse.Namespace) -> int:
    from formfill.auto import auto_fill
    from formfill.binder import get_binder

    binder = get_binder(args.binder)
    result = auto_fill(_form_pdf(args.pdf), _read_text(args), args.output, binder, refresh=args.refresh,
                       progress=lambda msg: print(f"... {msg}", file=sys.stderr))
    sources = {"curated": "curated template", "cache": "cached manifest", "new": "new form, manifest cached"}
    print(f"OK  {result.prepared.title[:70]}")
    print(f"    {sources[result.prepared.source]}; data mapped by {result.binder}; "
          f"filled {result.filled}/{len(result.fields)} fields -> {result.output_pdf}")
    for warning in getattr(binder, "warnings", []):
        print(f"    ! {warning}")
    for f in result.errors:
        print(f"    x {f.key}: {f.message}")
    for q in result.questions:
        print(f"    ? {q}")
    if args.report:
        report = [{"key": f.key, "label": f.label, "status": f.status, "value": f.value, "message": f.message}
                  for f in result.fields]
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.profile_out:
        args.profile_out.write_text(json.dumps(result.profile(), ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"    profile -> {args.profile_out}")
    return 0


def cmd_harvest(args: argparse.Namespace) -> int:
    from formfill.harvest import harvest

    result = harvest(_form_pdf(args.pdf))
    for it in result.items:
        print(f"p{it.page} {it.kind:9s} {(it.label or '(no label)')[:50]:50s} {it.value}")
    profile = result.profile()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"OK  {result.title[:70]}: {len(result.items)} values -> {args.output}")
    if not result.items:
        print("    (no filled-in values found; scanned/image-only PDFs are not supported)")
    return 0


def cmd_detect(args: argparse.Namespace) -> int:
    from formfill.geometry import build_transcript, detect_layout

    layout = detect_layout(_form_pdf(args.pdf))
    if args.json:
        args.json.write_text(layout.model_dump_json(indent=2), encoding="utf-8")
    if args.transcript:
        print(build_transcript(layout))
        return 0
    for c in layout.candidates:
        shape = "/".join(str(s.cells) for s in c.segments) + " cells" if c.segments else (
            f"{len(c.lines)} lines" if c.lines else ("framed" if c.framed else ""))
        print(f"{c.id:7s} {c.kind:9s} {shape:14s} {c.label[:70]}")
    print(f"{len(layout.candidates)} fillable areas on {layout.pages} pages (sha256 {layout.sha256[:12]})")
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    from formfill.ui.server import serve

    serve(port=args.port, open_browser=not args.no_browser, host=args.host)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="formfill", description="Universal Form Filling Engine")
    parser.add_argument("--backend", default="pymupdf", help="render backend (default: pymupdf)")
    sub = parser.add_subparsers(dest="command", required=True)

    fill = sub.add_parser("fill", help="fill a template with data")
    fill.add_argument("--manifest", type=Path, required=True)
    fill.add_argument("--data", type=Path, required=True)
    fill.add_argument("--output", type=Path, required=True)
    fill.add_argument("--template", type=Path, help="override the template PDF path (sha256 is still checked)")
    fill.add_argument("--plan", type=Path, help="also write the RenderPlan as JSON")
    fill.add_argument("--preview", type=Path, help="also render PNG previews into this directory")
    fill.add_argument("--dpi", type=int, default=144)
    fill.set_defaults(func=cmd_fill)

    val = sub.add_parser("validate", help="check a manifest (and optionally data) without rendering")
    val.add_argument("--manifest", type=Path, required=True)
    val.add_argument("--data", type=Path)
    val.set_defaults(func=cmd_validate)

    prev = sub.add_parser("preview", help="render PDF pages to PNG")
    prev.add_argument("pdf", type=Path)
    prev.add_argument("--out", type=Path, required=True)
    prev.add_argument("--dpi", type=int, default=144)
    prev.add_argument("--pages", help="comma separated page numbers, default all")
    prev.set_defaults(func=cmd_preview)

    auto = sub.add_parser("auto", help="fill ANY blank PDF from free-form text (detect -> map -> cache -> render)")
    auto.add_argument("pdf", type=Path)
    src = auto.add_mutually_exclusive_group()
    src.add_argument("--text", help="the data as a string")
    src.add_argument("--text-file", type=Path, help="file with the data ('-' = stdin)")
    auto.add_argument("--output", type=Path, required=True)
    auto.add_argument("--binder", choices=["auto", "claude", "heuristic"], default="auto",
                      help="auto: Claude when ANTHROPIC_API_KEY is set (sends form text + data to Anthropic), "
                           "else the offline heuristic mapper")
    auto.add_argument("--refresh", action="store_true", help="ignore the cached manifest and re-detect the form")
    auto.add_argument("--report", type=Path, help="write a per-field JSON report")
    auto.add_argument("--profile-out", type=Path, help="also save the entered data as a reusable profile JSON")
    auto.set_defaults(func=cmd_auto)

    har = sub.add_parser("harvest", help="extract the values of an already filled PDF into a profile JSON")
    har.add_argument("pdf", type=Path)
    har.add_argument("--output", type=Path, required=True)
    har.set_defaults(func=cmd_harvest)

    det = sub.add_parser("detect", help="show the fillable areas found in a PDF")
    det.add_argument("pdf", type=Path)
    det.add_argument("--json", type=Path, help="write the full DetectedLayout as JSON")
    det.add_argument("--transcript", action="store_true", help="print the reading-order transcript sent to Claude")
    det.set_defaults(func=cmd_detect)

    ui = sub.add_parser("ui", help="start the local web app (http://127.0.0.1:8765)")
    ui.add_argument("--port", type=int, default=8765, help="first port to try (the next 9 are tried if busy)")
    ui.add_argument("--host", default="127.0.0.1",
                    help="address to listen on; anything but 127.0.0.1 exposes the app WITHOUT a password "
                         "(e.g. 0.0.0.0 inside Docker with -p 127.0.0.1:8765:8765)")
    ui.add_argument("--no-browser", action="store_true", help="do not open a browser (servers, SSH, containers)")
    ui.set_defaults(func=cmd_ui)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except FormFillError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
