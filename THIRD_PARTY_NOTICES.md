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
