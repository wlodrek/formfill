# Third-Party Notices & Licenses

FormFill (`formfill`) incorporates or depends on the following third-party software and assets:

1. **PyMuPDF (`pymupdf`)**
   - **License:** GNU Affero General Public License v3.0 (AGPL-3.0)
   - **Role:** PDF content stream inspection, overlay text embedding, and PNG rasterization behind `formfill.render.base.RenderBackend`.
   - **URL:** https://github.com/pymupdf/PyMuPDF

2. **DejaVu Sans Bold (`fonts/DejaVuSans-Bold.ttf`)**
   - **License:** Bitstream Vera Fonts Copyright / DejaVu Fonts License (permissive; allows PDF subsetting and embedding).
   - **Full License Text:** [`fonts/LICENSE-DejaVu.txt`](fonts/LICENSE-DejaVu.txt)
   - **URL:** https://dejavu-fonts.github.io/

3. **fontTools (`fonttools`)**
   - **License:** MIT License
   - **Role:** Pure-Python TTF `hmtx` glyph advance and bounding-box metrics for PDF-agnostic typography layout.
   - **URL:** https://github.com/fonttools/fonttools

4. **Pydantic (`pydantic`)**
   - **License:** MIT License
   - **Role:** Template manifest validation and JSON Schema generation.
   - **URL:** https://github.com/pydantic/pydantic

5. **Anthropic Python SDK (`anthropic`)** *(optional cloud binder, strictly opt-in)*
   - **License:** MIT License
   - **URL:** https://github.com/anthropics/anthropic-sdk-python

---

## Browser build (`web/dist`, served at formfill.help)

The static website redistributes the following software in compiled (WebAssembly / bytecode) form. Versions are
pinned in [`web/engine.lock.json`](web/engine.lock.json) and Pyodide's `pyodide-lock.json`; sources are available
at the URLs below (and FormFill's own source in this repository, linked from the site's footer).

6. **Pyodide** (`pyodide.js`, `pyodide.asm.js`, `pyodide.asm.wasm`, `python_stdlib.zip`)
   - **License:** Mozilla Public License 2.0 (MPL-2.0)
   - **Role:** CPython compiled to WebAssembly, the Python runtime of the browser build.
   - **URL:** https://github.com/pyodide/pyodide

7. **CPython** (inside Pyodide, including the standard library)
   - **License:** Python Software Foundation License 2.0 (PSF-2.0)
   - **URL:** https://github.com/python/cpython

8. **PyMuPDF / MuPDF for Pyodide** (`pymupdf-*-pyemscripten_*.whl`)
   - **License:** GNU Affero General Public License v3.0 (AGPL-3.0); MuPDF bundles further libraries under their own
     licenses (see the MuPDF source distribution).
   - **URL:** https://github.com/pymupdf/PyMuPDF · https://mupdf.com

9. **pydantic-core** — MIT License — https://github.com/pydantic/pydantic-core
10. **typing_extensions** — PSF-2.0 — https://github.com/python/typing_extensions
11. **annotated-types** — MIT License — https://github.com/annotated-types/annotated-types
12. **typing-inspection** — MIT License — https://github.com/pydantic/typing-inspection

(Pydantic, fontTools and the DejaVu font, listed above, are part of the browser build as well; the Anthropic SDK is not.)
