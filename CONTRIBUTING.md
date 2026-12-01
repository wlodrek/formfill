# Contributing to FormFill

> ⚠️ **CRITICAL PRIVACY RULE — READ FIRST:**  
> **NEVER commit or attach real personal data, filled PDFs, passport numbers, addresses, or screenshots containing personal information in issues or pull requests.**  
> All examples, test fixtures, and bug reports MUST use **100% synthetic (fictional) data**.

Thank you for helping improve FormFill!

---

## Development Setup

```bash
git clone https://github.com/wlodrek/formfill.git
cd formfill
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
```

All 250+ tests must pass before submitting a pull request.

---

## Ways to Contribute

### 1. Adding or Improving UI Translations (`formfill/ui/static/i18n/`)
- Dictionaries are plain JSON files (`en.json`, `pl.json`, `be.json`, `ru.json`, `uk.json`, `de.json`).
- Keep keys identical to `en.json` and preserve `{placeholder}` variables.
- Register new language metadata in `formfill/lexicon/__init__.py` and `formfill/ui/static/i18n.js` if adding a new language.

### 2. Expanding the Offline Multilingual Lexicon (`formfill/lexicon/data/`)
- `concepts.json`: field label phrases per language (`surname`, `birth_date`, `postal_code`, etc.).
- `values.json`, `months.json`, `countries.json`: closed vocabularies and date/country lookups.
- **No Auto-Transliteration Policy:** Personal names are never auto-transliterated; keep this invariant intact.

### 3. Contributing Curated Form Templates (`templates/<country>.<authority>.<form>/`)
Each curated template folder should include:
- `template.pdf` — **official public blank form only** (verify copyright/public-domain status; do not submit private corporate/bank PDFs without permission).
- `manifest.json` — validated against `formfill/manifest/schema/template_manifest.v1.json`.
- `fixtures/synthetic.json` — strictly fictional test data stressing edge cases (diacritics, wrapping, grids).

Validate locally before opening a PR:
```bash
.venv/bin/formfill validate --manifest templates/<id>/manifest.json --data templates/<id>/fixtures/synthetic.json
```

---

### 4. The Browser Build (`web/`)
- `web/build.py` assembles the static site (`web/dist`); use **Python 3.13** (Pyodide's version) so wheels ship as bytecode.
- `web/serve.py` previews it with the production security headers; `node web/tests/e2e.mjs` runs it end to end in headless Chrome (Node 20+, Chrome or Chromium; set `CHROME` if it is not found).
- The UI is shared with the local app (`formfill/ui/static/`): no inline scripts or styles (the site's CSP forbids them), every new text key goes into all six dictionaries (a test checks it).

---

## Code & Style Guidelines
- Keep core dependencies minimal and lightweight—no heavy browser/GUI frameworks.
- Preserve UTF-8 explicit encodings (`encoding="utf-8"`) on all text file reads/writes (checked by `tests/test_portability.py`).
- Add regression tests in `tests/` for every bug fix or geometry detector improvement.
