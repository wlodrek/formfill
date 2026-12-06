"""Build the static FormFill site (formfill.help): the UI plus the engine running in the browser (Pyodide).

    python web/build.py                 -> web/dist/ (upload as is to any static host)
    python web/build.py --update-pins   re-pin web/engine.lock.json after changing the Pyodide version there
    python web/build.py --requirements engine.txt   only list the engine's packages as name==version (pip-audit)

Nothing here runs on the server: the host only serves files. Layout of web/dist:

    index.html, static/, i18n/          the same UI as `formfill ui` (formfill/ui/static), in web mode, with the
                                        search / link preview tags (title, description, Open Graph, JSON-LD)
    robots.txt, sitemap.xml             for search engines (static/social-preview.png: the link preview image)
    favicon.ico                         for browsers and crawlers that ask for it (the page links static/icon.svg)
    sw.js, manifest.webmanifest         offline use and "install as an app"
    examples/                           the "Try an example" form and its synthetic data
    engine/vendor/<hash>/               Pyodide + PyMuPDF + pydantic + fontTools (~20.5 MB): changes only with Pyodide
    engine/app/<hash>/                  FormFill + fonts/templates + the worker (~0.6 MB): changes with FormFill's code
                                        Folder names are content hashes (reproducible), so the host caches them forever
                                        and a FormFill release costs a returning visitor ~0.6 MB, not 21 MB.

Every downloaded file is checked against web/engine.lock.json (Pyodide core) or Pyodide's own lock file (wheels).
Wheels are repacked for the browser (web/repack.py): sources -> .pyc, zips stored so brotli/gzip can compress them.
Next to every file a .br (if brotli is installed) and a .gz twin are written for hosts that serve them precompressed.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

WEB = Path(__file__).resolve().parent
ROOT = WEB.parent
STATIC = ROOT / "formfill" / "ui" / "static"
PINS = WEB / "engine.lock.json"
CORE = ["pyodide.js", "pyodide.asm.js", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json"]
EXAMPLE = "pl.wojewoda.zaproszenie"

# What search engines and link previews (LinkedIn, Telegram, X) show. Their crawlers read the HTML as served,
# without running JavaScript, so this is in English like the page's built-in text (the UI language switches later).
SITE = "https://formfill.help/"
TITLE = "FormFill — Fill Static PDF Forms Offline in Your Browser"
DESCRIPTION = ("Fill official PDF forms (comb boxes, dates, checkboxes) or extract the data of filled ones. "
               "Runs in your browser: nothing is uploaded, works offline.")
SOCIAL = ("Built by a migrant, for migrants. Fill official PDF forms (comb grids, dates, checkboxes) or extract data "
          "locally in WebAssembly — zero uploads, works offline.")
IMAGE_ALT = "FormFill: a PDF form with comb boxes filled in the browser, nothing uploaded"
LOCALES = ("en_US", "pl_PL", "uk_UA", "be_BY", "de_DE", "ru_RU")
# served for crawlers and link previews only: not part of the offline app (the service worker does not cache them)
SITE_ONLY = ("robots.txt", "sitemap.xml", "static/social-preview.png")
NOT_OFFLINE = (*SITE_ONLY, "favicon.ico")  # the page itself links static/icon.svg

sys.path.insert(0, str(WEB))
from repack import entry, repack  # noqa: E402


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as resp, open(tmp, "wb") as out:  # noqa: S310 (pinned https URL)
        shutil.copyfileobj(resp, out)
    tmp.replace(target)


def fetch_engine(pins: dict, cache: Path, update: bool) -> tuple[Path, list[str]]:
    """Pyodide core + the wheels FormFill needs, verified. Returns (folder, wheel file names)."""
    folder = cache / f"pyodide-{pins['pyodide']}"
    for name in CORE:
        path = folder / name
        if not path.is_file():
            print(f"  download {name}")
            download(pins["cdn"] + name, path)
        if update:
            pins["files"][name] = sha256(path)
        elif sha256(path) != pins["files"].get(name):
            sys.exit(f"{name}: sha256 differs from web/engine.lock.json (corrupt download or a changed release)")
    lock = json.loads((folder / "pyodide-lock.json").read_text(encoding="utf-8"))
    wheels = []
    for pkg in engine_packages(lock, pins["packages"]):
        wheels.append(pkg["file_name"])
        path = folder / pkg["file_name"]
        if not path.is_file():
            print(f"  download {pkg['file_name']}")
            download(pins["cdn"] + pkg["file_name"], path)
        if sha256(path) != pkg["sha256"]:
            sys.exit(f"{pkg['file_name']}: sha256 differs from pyodide-lock.json")
    return folder, sorted(wheels)


def engine_packages(lock: dict, packages: list[str]) -> list[dict]:
    """The pinned packages and everything they depend on, as entries of Pyodide's lock file."""
    norm = lambda n: n.lower().replace("_", "-")  # noqa: E731
    todo, seen, found = [norm(n) for n in packages], set(), []
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        found.append(lock["packages"][name])
        todo += [norm(d) for d in found[-1]["depends"]]
    return found


def engine_requirements(pins: dict, cache: Path) -> list[str]:
    """``name==version`` of every package the browser engine loads, for pip-audit: these versions come from
    Pyodide's (verified) lock file, not from pyproject.toml, so they are audited on their own. Needs only that file."""
    path = cache / f"pyodide-{pins['pyodide']}" / "pyodide-lock.json"
    if not path.is_file():
        download(pins["cdn"] + path.name, path)
    if sha256(path) != pins["files"][path.name]:
        sys.exit(f"{path.name}: sha256 differs from web/engine.lock.json")
    lock = json.loads(path.read_text(encoding="utf-8"))
    return sorted(f"{pkg['name']}=={pkg['version']}" for pkg in engine_packages(lock, pins["packages"]))


# In the browser the page, scripts and translations come from web/dist, not from the wheel; the README is only the
# long description in METADATA. Leaving both out keeps the engine folder when only the page or the docs change.
BROWSER_DROPS = ("formfill/ui/static/",)


def build_formfill_wheel(out: Path) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-m", "pip", "wheel", "-q", "--no-deps", "--disable-pip-version-check",
                        "-w", tmp, str(ROOT)], check=True)
        shutil.rmtree(ROOT / "build", ignore_errors=True)
        wheel = next(Path(tmp).glob("formfill-*.whl"))
        target = out / wheel.name
        with zipfile.ZipFile(wheel) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as dst:
            for info in src.infolist():
                if info.is_dir() or info.filename.startswith(BROWSER_DROPS):
                    continue
                data = src.read(info)
                if info.filename.endswith(".dist-info/METADATA"):
                    data = data.split(b"\n\n", 1)[0] + b"\n"  # the headers; the body is the README
                dst.writestr(entry(info.filename), data)
        return target


def build_data(out: Path) -> Path:
    """Fonts and curated templates, unpacked at /ff (FORMFILL_HOME) inside the browser."""
    path = out / "data.zip"
    fonts = sorted(f for f in (ROOT / "fonts").glob("*") if f.is_file() and not f.name.startswith("."))
    files = [(f, f"fonts/{f.name}") for f in fonts]
    for manifest in sorted((ROOT / "templates").glob("*/manifest.json")):
        folder = manifest.parent
        if folder.name != "cache":
            files += [(folder / f, f"templates/{folder.name}/{f}") for f in ("manifest.json", "template.pdf")]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for f, name in files:  # same bytes for the same files: no mtimes (a fresh checkout changes them all)
            z.writestr(entry(name), f.read_bytes())
    return path


def version_of(files: list[Path]) -> str:
    """The engine folder name: a hash of the files' names and contents (never their times or paths)."""
    h = hashlib.sha256()
    for f in sorted(files, key=lambda p: p.name):
        h.update(f.name.encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()[:12]


def page(engine_dir: str, version: str) -> str:
    html_text = (STATIC / "index.html").read_text(encoding="utf-8")
    attr = lambda text: html.escape(text, quote=True)  # noqa: E731
    image = SITE + "static/social-preview.png"
    meta = [
        ("name", "description", DESCRIPTION), ("name", "robots", "index, follow"),
        ("property", "og:type", "website"), ("property", "og:url", SITE), ("property", "og:site_name", "FormFill"),
        ("property", "og:title", TITLE), ("property", "og:description", SOCIAL),
        ("property", "og:image", image), ("property", "og:image:type", "image/png"),
        ("property", "og:image:width", "1280"), ("property", "og:image:height", "640"),
        ("property", "og:image:alt", IMAGE_ALT), ("property", "og:locale", LOCALES[0]),
        *(("property", "og:locale:alternate", loc) for loc in LOCALES[1:]),
        ("name", "twitter:card", "summary_large_image"), ("name", "twitter:title", TITLE),
        ("name", "twitter:description", SOCIAL), ("name", "twitter:image", image),
        ("name", "twitter:image:alt", IMAGE_ALT),
    ]
    # JSON-LD is a data block, not a script: the browser never runs it, so script-src (no 'unsafe-inline') does not
    # apply; '<' is escaped so the text can never close the element
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "WebApplication", "name": "FormFill", "url": SITE,
        "description": DESCRIPTION, "applicationCategory": "UtilitiesApplication",
        "operatingSystem": "Any (web browser with WebAssembly)", "browserRequirements": "Requires WebAssembly",
        "softwareVersion": version, "inLanguage": ["pl", "en", "uk", "be", "de", "ru"], "isAccessibleForFree": True,
        "offers": {"@type": "Offer", "price": "0", "priceCurrency": "EUR"},
        "license": "https://www.gnu.org/licenses/agpl-3.0.html", "image": image,
        "sameAs": ["https://github.com/wlodrek/formfill"],
    }, ensure_ascii=False).replace("<", "\\u003c")
    head = (f'<meta name="formfill-engine" content="{engine_dir}">\n'
            f'<meta name="formfill-version" content="{version}">\n'
            f'<meta name="formfill-example" content="examples/{EXAMPLE}">\n'
            + "".join(f'<meta {kind}="{key}" content="{attr(value)}">\n' for kind, key, value in meta)
            + f'<link rel="canonical" href="{SITE}">\n'
            '<meta name="theme-color" content="#0f3786">\n'
            '<link rel="manifest" href="manifest.webmanifest">\n'
            f'<script type="application/ld+json">{ld}</script>\n')
    replacements = [
        ('<html lang="en">', '<html lang="en" data-mode="web">'),
        ("<title>FormFill</title>", f"<title>{attr(TITLE)}</title>"),
        ('<link rel="stylesheet" href="static/app.css">', head + '<link rel="stylesheet" href="static/app.css">'),
        ('<script src="static/app.js"></script>', '<script src="static/engine.js"></script>\n<script src="static/app.js"></script>'),
    ]
    for old, new in replacements:
        if old not in html_text:
            sys.exit(f"index.html changed: cannot find {old!r}")
        html_text = html_text.replace(old, new, 1)
    return html_text


def icons(svg: Path, out: Path) -> None:
    """PNG icons for "install as an app" (Chrome wants 192 and 512 px), rendered from the SVG by PyMuPDF."""
    import pymupdf

    with pymupdf.open(svg) as doc:
        page = doc[0]
        for px in (192, 512):
            zoom = px / page.rect.width
            page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True).save(out / f"icon-{px}.png")


def favicon(svg: Path, target: Path, px: int = 48) -> None:
    """/favicon.ico: browsers ask for it on pages without an icon link (robots.txt opened in a tab), and so do
    crawlers. An ICO holding one PNG image (supported by every current browser)."""
    import struct

    import pymupdf

    with pymupdf.open(svg) as doc:
        zoom = px / doc[0].rect.width
        png = doc[0].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True).tobytes("png")
    header = struct.pack("<HHH", 0, 1, 1)  # reserved, type 1 = icon, one image
    directory = struct.pack("<BBBBHHII", px, px, 0, 0, 1, 32, len(png), 6 + 16)
    target.write_bytes(header + directory + png)


def compress(dist: Path) -> None:
    try:
        import brotli  # type: ignore[import-not-found]
    except ImportError:
        brotli = None
    cli = shutil.which("brotli")
    for f in sorted(p for p in dist.rglob("*") if p.is_file() and p.suffix not in (".br", ".gz")):
        data = f.read_bytes()
        gz = gzip.compress(data, compresslevel=9, mtime=0)
        if len(gz) < len(data) * 0.95:
            f.with_name(f.name + ".gz").write_bytes(gz)
        if brotli is not None:
            br = brotli.compress(data, quality=11)
            if len(br) < len(data) * 0.95:
                f.with_name(f.name + ".br").write_bytes(br)
        elif cli:
            subprocess.run([cli, "-q", "11", "-f", "-k", str(f)], check=True)
            br = f.with_name(f.name + ".br")
            if br.stat().st_size >= len(data) * 0.95:
                br.unlink()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=WEB / "dist")
    ap.add_argument("--cache", type=Path, default=WEB / ".cache")
    ap.add_argument("--update-pins", action="store_true")
    ap.add_argument("--no-compress", action="store_true")
    ap.add_argument("--requirements", type=Path, help="write the engine's packages (name==version) here and stop")
    args = ap.parse_args()

    pins = json.loads(PINS.read_text(encoding="utf-8"))
    if args.requirements:
        args.requirements.write_text("\n".join(engine_requirements(pins, args.cache)) + "\n", encoding="utf-8")
        return
    print(f"Pyodide {pins['pyodide']}:")
    folder, wheels = fetch_engine(pins, args.cache, args.update_pins)
    if args.update_pins:
        PINS.write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")
        print("  pins updated")

    dist = args.out
    shutil.rmtree(dist, ignore_errors=True)
    print("repacking wheels (.pyc, stored zips):")
    vendor, vendor_wheels = build_vendor(dist, folder, wheels)
    app = build_app(dist, vendor, vendor_wheels, pins["packages"])

    from formfill import __version__

    (dist / "index.html").write_text(page(f"engine/app/{app.name}/", __version__), encoding="utf-8")
    shutil.copytree(STATIC / "i18n", dist / "i18n", ignore=shutil.ignore_patterns(".*"))  # no .DS_Store
    (dist / "static").mkdir()
    for name in ("app.css", "app.js", "i18n.js", "icon.svg", "icon-256.png"):
        shutil.copy2(STATIC / name, dist / "static" / name)
    shutil.copy2(WEB / "src" / "engine.js", dist / "static" / "engine.js")
    icons(STATIC / "icon.svg", dist / "static")
    favicon(STATIC / "icon.svg", dist / "favicon.ico")
    shutil.copy2(WEB / "src" / "manifest.webmanifest", dist / "manifest.webmanifest")
    for name in SITE_ONLY:
        shutil.copy2(WEB / "src" / Path(name).name, dist / name)
    examples = dist / "examples"
    examples.mkdir()
    shutil.copy2(ROOT / "templates" / EXAMPLE / "template.pdf", examples / f"{EXAMPLE}.pdf")
    shutil.copy2(ROOT / "templates" / EXAMPLE / "fixtures" / "synthetic.json", examples / f"{EXAMPLE}.json")

    shell = sorted(str(p.relative_to(dist)).replace("\\", "/") for p in dist.rglob("*")
                   if p.is_file() and not str(p.relative_to(dist)).startswith("engine/") and not p.name.startswith("."))
    offline = [name for name in shell if name not in NOT_OFFLINE]
    sw = fill((WEB / "src" / "sw.js").read_text(encoding="utf-8"), {
        '"__VERSION__"': json.dumps(f"{__version__}-{vendor.name}-{app.name}"),
        '"__VENDOR__"': json.dumps(vendor.name), '"__APP__"': json.dumps(app.name),
        "[/*__SHELL__*/]": json.dumps(["./"] + [s for s in offline if s != "index.html"]),
    }, "sw.js")
    (dist / "sw.js").write_text(sw, encoding="utf-8")

    if not args.no_compress:
        compress(dist)
    sizes = ", ".join(f"engine/{d.parent.name}/{d.name}/ {_mb(d)}" for d in (vendor, app))
    print(f"web/dist ready: {sizes}; {len(shell)} site files")


def build_vendor(dist: Path, folder: Path, wheels: list[str]) -> tuple[Path, list[str]]:
    """engine/vendor/<hash>/: Pyodide's core and the wheels FormFill depends on, repacked. Nothing of FormFill."""
    staging = dist / "engine" / "vendor" / "_staging"
    staging.mkdir(parents=True)
    for name in CORE + wheels:
        shutil.copy2(folder / name, staging / name)
    repack(staging / "pyodide-lock.json", [staging / w for w in wheels], keep_source=("fonttools",))
    return _seal(staging), wheels


def build_app(dist: Path, vendor: Path, vendor_wheels: list[str], packages: list[str]) -> Path:
    """engine/app/<hash>/: FormFill's wheel, fonts + templates (data.zip), the worker and the file list.

    The worker loads Pyodide from the vendor folder, whose path is written into it: a new vendor folder (another
    Pyodide) makes a new app folder too, but a FormFill release never touches the vendor folder.
    """
    staging = dist / "engine" / "app" / "_staging"
    staging.mkdir(parents=True)
    own = build_formfill_wheel(staging)
    data = build_data(staging)
    repack(vendor / "pyodide-lock.json", [own], write_lock=False)
    rel = f"../../vendor/{vendor.name}/"
    worker = fill((WEB / "src" / "worker.js").read_text(encoding="utf-8"), {'"__VENDOR__"': json.dumps(rel)}, "worker.js")
    (staging / "worker.js").write_text(worker, encoding="utf-8")
    size = lambda d, n: (d / n).stat().st_size  # noqa: E731
    prefetch = ([{"name": n, "size": size(vendor, n), "layer": "vendor"} for n in vendor_wheels]
                + [{"name": n, "size": size(staging, n), "layer": "app"} for n in (own.name, data.name)])
    core_bytes = sum(size(vendor, n) for n in CORE)
    files = {
        "vendor": rel, "core": CORE, "packages": packages, "formfill": own.name, "data": data.name,
        "core_bytes": core_bytes, "prefetch": prefetch, "total": core_bytes + sum(p["size"] for p in prefetch),
    }
    (staging / "files.json").write_text(json.dumps(files, indent=1) + "\n", encoding="utf-8")
    return _seal(staging)


def _seal(staging: Path) -> Path:
    """Rename the staging folder to the hash of what it holds."""
    target = staging.with_name(version_of([p for p in staging.iterdir() if p.is_file()]))
    staging.rename(target)
    return target


def fill(text: str, values: dict[str, str], name: str) -> str:
    for placeholder, value in values.items():
        if placeholder not in text:
            sys.exit(f"{name}: no {placeholder} to fill")
        text = text.replace(placeholder, value)
    if re.search(r"__[A-Z_]+__", text):
        sys.exit(f"{name}: a placeholder was not filled")
    return text


def _mb(folder: Path) -> str:
    files = [p for p in folder.iterdir() if p.suffix not in (".br", ".gz")]
    raw = sum(p.stat().st_size for p in files)
    wire = sum(min(q.stat().st_size for q in (p, p.with_name(p.name + ".br"), p.with_name(p.name + ".gz")) if q.exists())
               for p in files)
    return f"{raw / 1e6:.1f} MB ({wire / 1e6:.1f} MB compressed)"


if __name__ == "__main__":
    main()
