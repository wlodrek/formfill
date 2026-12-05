# FormFill in the browser (`formfill.help`)

The site is **static files only**. The FormFill engine (CPython + PyMuPDF/MuPDF compiled to WebAssembly by
[Pyodide](https://pyodide.org)) runs in a Web Worker on the visitor's device. PDFs and data never leave the browser:
there is no backend, no upload endpoint, no cookies and no analytics.

```text
index.html + static/app.js (the same UI as `formfill ui`)
        │  FormFillEngine.post("api/fill", payload)          ← static/engine.js
        ▼
engine/app/<hash>/worker.js ── Pyodide (engine/vendor/<hash>/) ──▶ formfill.ui.bridge.Bridge ──▶ the same App as the local server
        │  result JSON + preview PNGs + filled PDF (bytes)
        ▼
blob: URLs in the page (download, previews)
```

## Build, preview, test

```bash
python web/build.py          # -> web/dist  (Python 3.13 = Pyodide's: wheels ship as .pyc, faster start)
python web/serve.py          # http://127.0.0.1:8780/ with the production headers below
python web/serve.py --mbps 20 --rtt 60    # the first visit as on a slow line
node web/tests/e2e.mjs       # headless Chrome: CSP, example fill, edit, harvest, hostile input, cache, offline
```

`web/build.py` downloads Pyodide once into `web/.cache/` and verifies every file: the core against
[`engine.lock.json`](engine.lock.json), the wheels against Pyodide's own lock file. To move to another Pyodide
release, change `pyodide`/`cdn` there and run `python web/build.py --update-pins`. Note: Pyodide **0.29.x** is the
last line that ships a PyMuPDF wheel (1.26.3); newer lines need a PyMuPDF wheel built for them.

## What is in `web/dist`

| Path | Cache | Notes |
|---|---|---|
| `index.html`, `sw.js`, `manifest.webmanifest`, `static/`, `i18n/`, `examples/` | `no-cache` (revalidate) | small; a release shows up at once |
| `robots.txt`, `sitemap.xml`, `favicon.ico`, `static/social-preview.png` | `no-cache` | for search engines, link previews (Open Graph) and browsers asking for `/favicon.ico`; not in the offline cache. `/engine/` is `Disallow`ed: nothing there to index |
| `engine/vendor/<hash>/` | `max-age=31536000, immutable` | Pyodide + PyMuPDF + pydantic + fontTools: ~64 MB raw, **~20.2 MB with brotli**; changes only with the Pyodide pin |
| `engine/app/<hash>/` | `max-age=31536000, immutable` | FormFill's wheel, fonts + templates (`data.zip`), `worker.js`, `files.json`: **~0.9 MB with brotli**; changes with FormFill's code, fonts or templates |

The page's `<head>` carries the title, description, canonical URL, Open Graph / Twitter tags (absolute `https://formfill.help/...` URLs: crawlers do not run JavaScript) and a JSON-LD `WebApplication` block. JSON-LD is a data block the browser never executes, so the CSP needs no `'unsafe-inline'` for it. Change them in `web/build.py` (`SITE`, `TITLE`, `DESCRIPTION`, `SOCIAL`).

Every file has `.br` and `.gz` twins for servers that send precompressed files. The service worker caches the app's
own files after the first visit (the site then opens offline); it never sees a user's PDF.

Both folder names are content hashes and reproducible (`tests/test_web_build.py`): the same code gives the same
folders, a FormFill release gives a new `app` folder only, and a release of the page, translations or docs changes
neither. The service worker keeps each layer in a cache of its own (`formfill-vendor-<hash>`, `formfill-app-<hash>`,
`formfill-shell-<release>`) and drops only what the current release no longer uses, so after a FormFill release a
returning visitor downloads ~0.9 MB, not 21 MB - and stays able to work offline.

Measured (headless Chrome, local link): first visit ~5 s to a ready engine, repeat visit ~3.5 s; on 50 Mbit/s the
first visit is ~9 s, on 20 Mbit/s ~17 s. The page is usable at once - the engine loads while the person picks a file.

## Hosting contract (nginx)

The headers are part of the security model; `web/serve.py` sends exactly these. In nginx an `add_header` inside a
`location` **drops** the server-level ones, so keep them in one snippet and include it in every location:

```nginx
# /etc/nginx/snippets/formfill-headers.conf
add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' blob:; connect-src 'self' blob:; worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
add_header Cross-Origin-Opener-Policy "same-origin" always;
add_header Cross-Origin-Embedder-Policy "require-corp" always;
add_header Cross-Origin-Resource-Policy "same-origin" always;
add_header Referrer-Policy "no-referrer" always;
add_header X-Content-Type-Options "nosniff" always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;
add_header Strict-Transport-Security "max-age=31536000" always;
```

```nginx
server {
    server_name formfill.help;
    root /var/www/formfill/current;          # the contents of web/dist
    index index.html;
    gzip_static on;                          # serve the .gz twins (brotli_static on; needs ngx_brotli)
    access_log off;                          # nothing to log: no user data reaches the server, and IPs are personal data

    location /engine/ {
        include snippets/formfill-headers.conf;
        add_header Cache-Control "public, max-age=31536000, immutable" always;
    }
    location / {
        include snippets/formfill-headers.conf;
        add_header Cache-Control "no-cache" always;
        try_files $uri $uri/ =404;
    }
    # ... listen 443 ssl / certbot lines as usual
}
```

Checks after a deploy: `grep wasm /etc/nginx/mime.types` must list `application/wasm wasm;` (add it if not);
`.webmanifest` should be `application/manifest+json`. When uploading a release, keep the previous
`engine/app/<hash>/` (and, after a Pyodide update, `engine/vendor/<hash>/`) folder for a day, so tabs opened before
the deploy can still load their engine. Both layers live under `/engine/`: the nginx block below and `robots.txt`
need no change.

`'wasm-unsafe-eval'` lets the browser compile WebAssembly; plain `eval` stays forbidden. Supported by current
Chrome/Edge, Firefox and Safari (16.4+).
