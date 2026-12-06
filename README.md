<p align="center">
  <img src="formfill/ui/static/icon.svg" alt="FormFill Logo" width="84" height="84">
</p>

<h1 align="center">FormFill — Universal PDF Form Filling Engine</h1>

<p align="center">
  <strong>Manifest-driven, offline-first engine for detecting, extracting, and filling static PDF forms with sub-pixel typographic precision.</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.5.1-blue?style=flat-square" alt="Version 0.5.1">
  <img src="https://img.shields.io/badge/python-%3E%3D3.10-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platforms-Web%20%7C%20macOS%20%7C%20Linux%20%7C%20Windows-lightgrey?style=flat-square" alt="Platforms">
  <img src="https://img.shields.io/badge/privacy-Offline%20by%20default-2ea44f?style=flat-square" alt="Offline by default">
  <img src="https://img.shields.io/badge/license-AGPL--3.0-orange?style=flat-square" alt="License AGPL-3.0">
  <a href="https://github.com/wlodrek/formfill/actions/workflows/ci.yml"><img src="https://github.com/wlodrek/formfill/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

---

**FormFill** (`formfill`) turns static vector PDF forms—comb character grids, segmented date/postal boxes, checkboxes, single-line fields, multiline writing lines, and numbered lists—into cleanly filled documents using the core pipeline:

```text
template.pdf + manifest.json + data.json  ──▶  RenderPlan  ──▶  filled.pdf
```

No interactive AcroForm fields are required. Text is appended directly into the original PDF content streams with subsetted TrueType fonts (`DejaVu Sans Bold`, full Latin & Cyrillic diacritics), preserving all underlying vector graphics, rules, annotations, and metadata.

> 🌐 **Use it online at [`formfill.help`](https://formfill.help)** — built by a migrant, for migrants: the whole engine runs inside your browser (WebAssembly) so your PDF and passport data are never uploaded, works offline after the first visit, and installs as an app. See [In the Browser](#-in-the-browser-formfillhelp).

---

## 📑 Table of Contents

- [Key Features](#-key-features)
- [Architecture & Pipelines](#-architecture--pipelines)
- [Quick Start (1-Click Launchers)](#-quick-start-1-click-launchers)
- [CLI Reference](#-cli-reference)
- [Module Breakdown](#-module-breakdown)
- [Data & Manifest Formats](#-data--manifest-formats)
- [In the Browser (formfill.help)](#-in-the-browser-formfillhelp)
- [Local Web UI & HTTP API](#-local-web-ui--http-api)
- [Testing & Verification](#-testing--verification)
- [Disclaimer, Limitations & Licensing](#-disclaimer-limitations--licensing)
- [Why & How This Was Built](#why--how-this-was-built)

---

## ✨ Key Features

- **Universal PDF Auto-Detection (`geometry` + `auto`):** Drop any blank digital/vector PDF form. The geometric detector identifies comb cells, split segments (`YYYY / MM / DD`, `XX-XXX`), framed boxes, checkboxes, dotted writing leaders, and numbered lists (`1..10`), caching compiled manifests by `sha256`.
- **Offline by Default · Private:** Runs 100% locally with zero network calls. Free-form text (`Label: value`), messenger questionnaires, or structured JSON profiles are mapped deterministically offline. Optional Claude API mapping (`ANTHROPIC_API_KEY`) is strictly opt-in.
- **Multilingual Engine (`pl`, `en`, `uk`, `be`, `de`, `ru`):**
  - On-the-fly Web UI translation across 6 languages — Polish, English, Ukrainian, Belarusian, German, Russian (Polish by default; the browser's language when supported).
  - Semantic field and value matching across languages: spelled-out dates (*"7 сакавіка 1981"*, *"7. März 1981"*, *"7 III 1981"*), gender markers, yes/no values, and country/nationality translations.
  - **Strict Identity Policy:** Personal names are never auto-transliterated; non-Latin characters in Latin fields are blocked and flagged so exact passport spelling is always preserved; phone numbers, e-mail addresses and digit-only IDs (PESEL, REGON) are checked for their shape, each with its own hint.
- **Reverse PDF Extraction (`harvest`) & Portable JSON Profiles (`profile`):**
  - Extract filled values from previously completed PDFs (AcroForm widgets, FreeText annotations, or drawn text overlays) into a reusable `formfill_profile` JSON file.
  - Apply any saved JSON profile to any other form locally.
- **Non-Destructive Partial Fill & UX Guards:**
  - Upload a partially filled PDF: already filled slots on the paper are detected, locked (`prefilled`), and never overwritten—new values fill only remaining blank fields.
  - Ordinal checkbox selection (`1`, `2`, ...) with safeguards against numeric options and multi-select groups.
  - Unsaved-work tab guard warns before closing if changes haven't been downloaded yet.
- **Pure Typographic Layout Engine:** Font metrics are read directly via `fontTools` (`hmtx` advance widths), completely decoupled from PDF libraries. Vertical centering aligns uppercase glyphs and diacritics cleanly inside comb cells.

---

## 🏗 Architecture & Pipelines

### End-to-End Workflows

```mermaid
flowchart LR
    subgraph Input["Inputs"]
        PDF["Blank / Partial PDF"]
        TXT["Free-form Text or Profile JSON"]
        FPDF["Already Filled PDF"]
    end

    subgraph AutoPipeline["Fill & Auto Pipeline"]
        PREP["prepare() — Registry / Geometry Detect"]
        HARV_PRE["harvest() — Detect Pre-filled Slots"]
        BIND["Binder — Heuristic (Offline) / Optional Claude"]
        LAYOUT["Layout Engine — Pure Font Metrics"]
        RENDER["PyMuPDF Backend — Overlay Streams"]
    end

    subgraph Harvester["Reverse Extraction"]
        HARV["harvest() — Style & Widget Analysis"]
        PROF["profile.py — Canonical JSON"]
    end

    PDF --> PREP
    PREP --> HARV_PRE
    TXT --> BIND
    HARV_PRE --> BIND
    BIND --> LAYOUT
    LAYOUT --> RENDER
    RENDER --> OUT["filled.pdf + profile.json"]

    FPDF --> HARV
    HARV --> PROF
    PROF -.->|"Reuse on any form"| TXT
```

### Package Layering

```mermaid
flowchart TD
    CLI["cli.py / ui/server.py"] --> AUTO["auto/ (pipeline, registry, manifest_builder)"]
    CLI --> HARVEST["harvest.py"]
    AUTO --> GEO["geometry/ (primitives, detector, models)"]
    AUTO --> BINDER["binder/ (base, heuristic, claude, fields)"]
    AUTO --> COMPILER["manifest/ (models, compiler, patterns)"]
    AUTO --> ENGINE["layout/ (engine, fonts, plan, transforms)"]
    AUTO --> RENDER["render/ (base, pymupdf_backend)"]
    HARVEST --> GEO
    HARVEST --> PROFILE["profile.py"]
    BINDER --> LEXICON["lexicon/ (6-language JSON dicts)"]
    ENGINE --> COMPILER
    RENDER -->|"Executes RenderPlan verbatim"| ENGINE
```

---

## 🚀 Quick Start (1-Click Launchers)

On first launch, each launcher checks for Python 3.10+, creates a local `.venv`, installs `formfill`, and opens `http://127.0.0.1:8765` in your browser.

### Linux (Ubuntu/Debian, Fedora, Arch/Manjaro, openSUSE)

```bash
./FormFill.sh                 # Creates .venv on first run and opens browser via xdg-open
./FormFill.sh --install       # Installs desktop entry & icon into GNOME/KDE/XFCE menu
./FormFill.sh --uninstall     # Removes desktop entry & icon
```

- Double-clicking `FormFill.desktop` launches the app from your file manager.
- If Python 3.10+ or `venv` is missing, `FormFill.sh` prints the exact package command for your distro (`apt`, `dnf`, `pacman`, or `zypper`).

### macOS

- **Finder:** Double-click `FormFill.command`.
- **Terminal:** Run `./app.sh`.

### Windows

- **Explorer:** Double-click `FormFill.bat`.
- Requires Python 3.10+ from [python.org](https://www.python.org/downloads/windows/) (tick *"Add python.exe to PATH"*) or `winget install Python.Python.3.12`.

### Headless / Server / Docker / WSL Mode

```bash
./FormFill.sh --no-browser --host 127.0.0.1 --port 8765
```

> [!WARNING]
> Binding `--host 0.0.0.0` exposes the local HTTP interface to your network **without authentication**. Use it only on trusted networks or inside isolated containers.

---

## 💻 CLI Reference

| Command | Purpose | Example |
|---|---|---|
| `formfill ui` | Start the local Web UI server | `formfill ui --port 8765 --no-browser` |
| `formfill auto` | Auto-detect, map text/JSON, and fill any blank PDF | `formfill auto blank.pdf --text-file data.txt --output out.pdf --profile-out prof.json` |
| `formfill harvest` | Extract values from an already filled PDF to JSON | `formfill harvest filled.pdf --output profile.json` |
| `formfill detect` | Inspect fillable areas detected in a PDF | `formfill detect blank.pdf --transcript` |
| `formfill fill` | Render a curated manifest with canonical JSON data | `formfill fill --manifest templates/pl.wojewoda.zaproszenie/manifest.json --data data/input_data.json --output output/filled.pdf` |
| `formfill validate` | Validate manifest schema, template SHA-256, and data | `formfill validate --manifest M --data D` |
| `formfill preview` | Rasterize PDF pages to PNG images | `formfill preview output/filled.pdf --out verification/ --dpi 144 --pages 1,2` |

---

## 📦 Module Breakdown

```text
.
├── formfill/
│   ├── manifest/               # Manifest v1 specification & compilation
│   │   ├── models.py           # Pydantic models: comb, composite, text, multiline, checkbox, radio
│   │   ├── compiler.py         # Style inheritance, grid expansion, SHA-256 verification
│   │   ├── patterns.py         # Portable (?<name>...) regex adapter for Python
│   │   └── schema/             # JSON Schema (template_manifest.v1.json)
│   ├── geometry/               # Blank form structure detection
│   │   ├── primitives.py       # Vector segments, chars, lines, dotted/underscore leaders
│   │   ├── detector.py         # Comb cells, split combs, checkboxes, writing lines, numbered lists
│   │   └── models.py           # DetectedLayout, Candidate, CombSegment
│   ├── lexicon/                # Multilingual semantic matching (pl, en, uk, be, de, ru)
│   │   ├── __init__.py         # Concept/value matchers, word-folding, date/gender/country parsers
│   │   └── data/               # concepts.json, values.json, months.json, countries.json
│   ├── binder/                 # Mapping user input to template fields
│   │   ├── base.py             # Binder protocol, Extraction, FieldLabel
│   │   ├── heuristic.py        # Offline deterministic mapper (labels, profiles, key-value lines)
│   │   ├── claude.py           # Optional Anthropic API binder (opt-in)
│   │   └── fields.py           # FieldInfo normalization, ordinal selection & coercion
│   ├── auto/                   # End-to-end orchestration & caching
│   │   ├── pipeline.py         # prepare() -> extract() -> render(), partial-fill handling
│   │   ├── manifest_builder.py # DetectedLayout + labels -> Manifest v1
│   │   └── registry.py         # Curated templates priority + SHA-256 cache lookup
│   ├── layout/                 # Pure PDF-agnostic typography engine
│   │   ├── engine.py           # CompiledTemplate + data -> RenderPlan (no PDF/network I/O)
│   │   ├── fonts.py            # Direct TTF hmtx glyph advance metrics via fontTools
│   │   ├── plan.py             # Positioned glyph run contract (RenderPlan)
│   │   └── transforms.py       # Deterministic text transforms
│   ├── render/                 # Thin PDF rendering layer
│   │   ├── base.py             # RenderBackend protocol
│   │   └── pymupdf_backend.py  # Appends glyph runs into PDF streams + PNG rasterizer
│   ├── ui/                     # Stdlib HTTP server & frontend
│   │   ├── server.py           # ThreadingHTTPServer, Host/CORS guards, RFC 6266 downloads
│   │   └── static/             # UI (index.html), i18n.js, 6 i18n JSONs, icons
│   ├── harvest.py              # Extracts AcroForm widgets, FreeText annotations & overlaid text
│   ├── profile.py              # Portable canonical JSON profile exporter/importer
│   ├── messages.py             # Translatable message catalog
│   ├── errors.py               # Structured exception hierarchy
│   └── cli.py                  # Command-line entrypoint (`formfill`)
├── templates/                  # Curated templates (first example: pl.wojewoda.zaproszenie)
├── fonts/                      # Bundled DejaVuSans-Bold.ttf + Bitstream Vera license
├── tools/                      # build_wojewoda_manifest.py, parity_check.py
├── data/                       # Synthetic input_data.json example
├── tests/                      # Pytest suite (406 tests)
├── FormFill.sh / FormFill.desktop   # Linux launcher & Freedesktop menu entry
├── FormFill.command / app.sh        # macOS launcher
├── FormFill.bat                     # Windows launcher
└── run.sh                      # Developer test + fill + preview pipeline
```

---

## 📄 Data & Manifest Formats

### Manifest v1 (`manifest.json`)
Manifests store **paper geometry** (rectangles `[x, y, w, h]` in PDF points, bottom-left origin) rather than draw positions:
- **Explicit comb grids (`edges_x`):** Stores exact vertical divider coordinates (`N + 1` edges) to respect uneven printed grids, plus `continuation` rows for multi-row fields.
- **`id` vs. `bind`:** Field `id` names the slot on a specific PDF; `bind` points to a canonical data path.
- **Portable Regexes:** Composite patterns use ECMAScript/PCRE named groups `(?<name>...)`.

### Portable Profile JSON (`formfill_profile: 1`)
Generated by `harvest` or exported after any `fill` session for form-independent reuse:

```json
{
  "formfill_profile": 1,
  "source": {
    "title": "OFFICIAL FORM TITLE",
    "kind": "harvest",
    "created": "2026-11-29"
  },
  "person": {
    "surname": "KOWALSKA",
    "given_names": "ANNA",
    "birth_date": "1981-03-07",
    "address": { "city": "GDAŃSK", "postal_code": "80-749" },
    "document": { "type": "PASSPORT", "series": "AB", "number": "123456" }
  }
}
```

---

## 🌐 In the Browser (formfill.help)

The website is a static build of the same UI with the engine compiled to WebAssembly ([Pyodide](https://pyodide.org)): Python, PyMuPDF/MuPDF, pydantic and fontTools run in a Web Worker on the visitor's device. The page sends its calls to that worker instead of a server (`formfill/ui/bridge.py` answers them with the same JSON as the local HTTP API), so the results are identical to the desktop app — verified pixel by pixel on the bundled forms.

- **Nothing is uploaded:** the server only hands out files; a strict Content-Security-Policy (`connect-src 'self'`) keeps the page from sending data anywhere, and there are no cookies or analytics.
- **Offline & installable:** a service worker keeps the app's own files after the first visit (never a user's PDF); browsers offer "Install app" / "Add to Dock".
- **Size & speed:** first visit ~21 MB (cached afterwards); the page is usable at once while the engine starts (~3–5 s, longer on a slow line); filling runs about 1.2–1.5× slower than native.

```bash
python web/build.py && python web/serve.py      # build web/dist and preview it with production headers
node web/tests/e2e.mjs                          # end-to-end test in headless Chrome
```

Details, the hosting contract (headers, caching) and an nginx example: [`web/README.md`](web/README.md).

---

## 🌐 Local Web UI & HTTP API

Built on Python's stdlib `ThreadingHTTPServer`:
- **Security:** Binds to `127.0.0.1` by default, enforces local `Host` checks (DNS-rebinding protection), rejects POSTs from any other `Origin`, requires `Content-Type: application/json` and a valid, bounded body on mutations, sets zero CORS headers, serves the page under a strict Content-Security-Policy (no inline script, never framed), names files without their folders in error replies, and encodes downloads with RFC 6266 / RFC 5987. Manifests can only use a blank PDF from their own folder and fonts from there or `fonts/`. Every PDF is measured before it is read (`formfill/pdfcheck.py`, the same in the CLI, the local app and the browser): at most 100 pages, every compressed stream unpacked in 64 KB pieces and counted (64 MB each, 256 MB in all: flate/LZW bombs), images up to 100 megapixels, previews up to 40 megapixels. Hostile input (markup in a PDF, a file name or a profile, broken or locked PDFs, booby-trapped ToUnicode maps, PDFs that explode in memory) is covered by `tests/test_security.py` and the browser e2e. CI runs `pip-audit` on the Python dependencies and on the exact package versions of the browser engine, also weekly.

| Method | Route | Description |
|---|---|---|
| `GET` | `/` | Single-page Web UI |
| `GET` | `/api/status` | Version, available languages, and optional Claude API status |
| `GET` | `/i18n/<lang>.json` | UI translation dictionary (`pl`, `en`, `uk`, `be`, `de`, `ru`) |
| `POST` | `/api/fill` | Prepare PDF, bind values, render preview |
| `POST` | `/api/harvest` | Extract values and portable profile JSON from a filled PDF |
| `POST` | `/api/rerender` | Apply per-line/field edits and re-render PDF + PNGs |
| `GET` | `/jobs/<job_id>/filled.pdf` | Download rendered PDF |
| `GET` | `/jobs/<job_id>/profile.json` | Download portable JSON profile |
| `GET` | `/jobs/<job_id>/page_<n>.png` | Fetch rasterized page preview |

---

## 🧪 Testing & Verification

```bash
./run.sh                    # Create .venv, run all tests, fill synthetic fixture & render PNGs
.venv/bin/python -m pytest -q
python web/build.py && node web/tests/e2e.mjs   # the browser build, end to end in headless Chrome
```

---

## ⚠️ Disclaimer, Limitations & Licensing

- **Disclaimer:** FormFill is an independent technical utility. It is **not** affiliated with any government agency, office, or institution, and does **not** provide legal advice. Always verify that your form version is up to date and inspect the final generated PDF before signing or submitting it.
- **Limitations:** Image-only scanned PDFs (without text/vector layers) and rotated pages are currently not supported (FormFill detects image scans and warns the user immediately). Current bundled font covers Latin, Cyrillic, and Greek alphabets (RTL scripts and CJK require additional fonts/shaping).
- **Licensing:** FormFill is licensed under the **GNU Affero General Public License v3.0** ([`LICENSE`](LICENSE)) due to its integration with PyMuPDF (`AGPL-3.0`). The browser build also redistributes Pyodide/CPython and the Python packages it loads; their source is linked from the site's footer and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) lists every bundled component.

---

## Why & How This Was Built

**Built by a migrant, for migrants — and anyone tired of filling out strict official PDF forms by hand.**

Moving to a new country means endless bureaucratic paperwork: residence registrations, invitations, and applications full of narrow comb grid boxes where every letter has to land in the right cell, while handing your passport data over to unknown cloud websites simply isn't an option. **FormFill** solves that problem offline-first — either right inside your browser at [`formfill.help`](https://formfill.help) (zero uploads) or locally on your own computer.

- 🇵🇱 **Polski:** Stworzone przez migranta dla migrantów w Polsce — wypełniaj urzędowe formularze PDF bezpośrednio w przeglądarce (`formfill.help`) lub lokalnie, bez wysyłania dokumentów i danych paszportowych do chmury.
- 🇧🇾 **Беларуская:** Зроблена мігрантам для мігрантаў — запаўняйце афіцыйныя PDF-бланкі проста ў браўзеры (`formfill.help`) або лакальна, без перадачы пашпартных дадзеных і дакументаў у воблака.
- 🇺🇦 **Українська:** Створено мігрантом для мігрантів — заповнюйте офіційні PDF-бланки прямо у браузері (`formfill.help`) або локально, без завантаження паспортних даних і документів у хмару.

This project was directed and tested on real forms by a human author inside **Antigravity IDE**, using **Gemini** (product spec, architecture, DevOps) and **Claude** (code architecture and implementation) in a strict test-driven workflow where every glyph coordinate and privacy rule is verified automatically.
