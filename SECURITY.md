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

## ⚠️ Reporting Issues Without Leaking Personal Data

**NEVER attach real passports, ID documents, personal filled PDFs, or screenshots containing real names, addresses, or document numbers to public GitHub issues or pull requests.**

Always reproduce bugs using synthetic data (see `data/input_data.json` and `tests/forms.py`).

## Reporting Security Vulnerabilities

If you discover a security vulnerability (path traversal, XSS in the local UI, DNS-rebinding bypass, header injection, etc.), please report it privately via **GitHub Private Vulnerability Reporting** under the **Security** tab of this repository rather than opening a public issue.
