# Security Policy

## Privacy & Threat Model

FormFill is designed for sensitive personal documents (passports, IDs, addresses, administrative forms):

- **Offline by Default:** By default, FormFill operates 100% locally. No PDF contents, field values, or profiles leave your machine.
- **Optional Cloud Binder (`ClaudeBinder`):** Cloud mapping is strictly disabled unless **both** `ANTHROPIC_API_KEY` is present in the environment **and** the user explicitly opts in (checkbox in UI or `--binder auto`/`claude` in CLI).
- **Local Web UI Hardening (`formfill/ui/server.py`):**
  - Binds exclusively to `127.0.0.1` by default.
  - Validates `Host` headers to prevent DNS-rebinding attacks.
  - Rejects `POST` requests without `Content-Type: application/json` and sets zero permissive CORS headers to block cross-origin CSRF.
  - Encodes download filenames via RFC 6266 / RFC 5987 (`filename*=UTF-8''...`).
- **Untrusted Network Exposure:** Passing `--host 0.0.0.0` exposes the HTTP interface on the network **without authentication**. Never bind `0.0.0.0` on untrusted public networks.

## Browser Build (formfill.help)

- **No server-side processing:** the site is static files. The engine (Pyodide: CPython + PyMuPDF in WebAssembly) runs in a Web Worker on the visitor's device; PDFs, typed data, previews and the filled PDF stay in the browser's memory and are handed to the person as `blob:` downloads.
- **Enforced by the browser, not only promised:** `Content-Security-Policy` allows scripts, styles and connections to the site's own origin only (`connect-src 'self' blob:`), no inline scripts or `eval` (only `'wasm-unsafe-eval'` to compile WebAssembly), `frame-ancestors 'none'`, plus COOP/COEP/CORP, `Referrer-Policy: no-referrer` and `nosniff`. See [`web/README.md`](web/README.md) for the full header set.
- **No cloud mode:** the browser bridge (`formfill/ui/bridge.py`) always uses the offline binder; `allow_cloud` is ignored.
- **No cookies, no analytics, no third-party requests at runtime:** every engine file is served from the same origin; none is loaded from a CDN.
- **Supply chain:** Pyodide core files are pinned by SHA-256 in `web/engine.lock.json`; the wheels are verified against Pyodide's own lock file at build time.
- **Offline cache:** the service worker caches the app's own files only; a user's PDF never passes through it. Clearing the site data in the browser removes everything.
- **Memory:** only the last two jobs are kept in the engine's in-memory file system; closing the tab discards all of it.

## ⚠️ Reporting Issues Without Leaking Personal Data

**NEVER attach real passports, ID documents, personal filled PDFs, or screenshots containing real names, addresses, or document numbers to public GitHub issues or pull requests.**

Always reproduce bugs using synthetic data (see `data/input_data.json` and `tests/forms.py`).

## Reporting Security Vulnerabilities

If you discover a security vulnerability (path traversal, XSS in the local UI or on formfill.help, a way for the website to send data off the device, DNS-rebinding bypass, header injection, etc.), please report it privately via **GitHub Private Vulnerability Reporting** under the **Security** tab of this repository rather than opening a public issue.
