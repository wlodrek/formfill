// End-to-end test of the browser build (web/dist) in headless Chrome, served with production headers (web/serve.py).
//   node web/tests/e2e.mjs   env: CHROME (browser binary), CHROME_FLAGS, PYTHON (default python3), MBPS/RTT (slow link)
// Checks: the engine starts under the strict CSP; "Try an example" fills the form; an edit re-renders; the filled PDF
// can be harvested; a reload starts from cache without downloading the engine again; a new FormFill release
// downloads only its app layer (~0.6 MB), never the vendor layer (~20.5 MB); with the server gone the app still
// opens and fills (service worker). Fails on any console error, page exception or CSP violation.
// It serves a temporary copy of web/dist (the release step edits that copy; web/dist itself is left as built).
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, existsSync, cpSync, readFileSync, writeFileSync, renameSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const CHROME = process.env.CHROME || ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"].find(existsSync);
const PYTHON = process.env.PYTHON || "python3";
const port = 8700 + Math.floor(Math.random() * 200);
const results = { steps: [] };
const problems = [];
let server, chrome, ws, profile;

const site = mkdtempSync(join(tmpdir(), "formfill-site-"));
cpSync(join(web, "dist"), site, { recursive: true });
const appName = readdirSync(join(site, "engine", "app"))[0];
const vendorName = readdirSync(join(site, "engine", "vendor"))[0];

// A FormFill release as the next build would make it: a new app folder, the same vendor folder.
function nextRelease() {
  const next = appName.slice(0, -4) + "beef";
  renameSync(join(site, "engine", "app", appName), join(site, "engine", "app", next));
  for (const name of ["index.html", "sw.js"]) {
    const path = join(site, name);
    writeFileSync(path, readFileSync(path, "utf8").replaceAll(appName, next));
    for (const twin of [".br", ".gz"]) rmSync(path + twin, { force: true });  // the server would send the old text
  }
  return next;
}

function startServer() {
  const args = [join(web, "serve.py"), "--port", String(port), "--log", "--root", site];
  if (process.env.MBPS) args.push("--mbps", process.env.MBPS, "--rtt", process.env.RTT || "40");
  server = spawn(PYTHON, args, { stdio: ["ignore", "pipe", "inherit"] });
  server.sent = [];
  let buf = "";
  server.stdout.on("data", (d) => {
    buf += d;
    const lines = buf.split("\n"); buf = lines.pop();
    for (const l of lines) if (l.startsWith("SENT\t")) { const [, path, status, bytes] = l.split("\t"); server.sent.push({ path, status: +status, bytes: +bytes }); }
  });
}
const sentSince = (mark) => server.sent.slice(mark);
const bytes = (list, pred = () => true) => list.filter(pred).reduce((n, s) => n + s.bytes, 0);

async function connect() {
  profile = mkdtempSync(join(tmpdir(), "formfill-e2e-"));
  const cdp = 9200 + Math.floor(Math.random() * 500);
  chrome = spawn(CHROME, ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
    "--no-proxy-server", `--remote-debugging-port=${cdp}`, `--user-data-dir=${profile}`,
    ...(process.env.CHROME_FLAGS || "").split(" ").filter(Boolean), "about:blank"], { stdio: "ignore" });
  let targets;
  for (let i = 0; i < 80 && !targets; i++) { await sleep(250); try { targets = await (await fetch(`http://127.0.0.1:${cdp}/json`)).json(); } catch {} }
  if (!targets) throw new Error("Chrome did not start: set CHROME to the browser binary");
  ws = new WebSocket(targets.find((t) => t.type === "page").webSocketDebuggerUrl);
  await new Promise((r) => (ws.onopen = r));
  let id = 0; const wait = {};
  ws.onmessage = (m) => {
    const d = JSON.parse(m.data);
    if (d.id && wait[d.id]) { wait[d.id](d); delete wait[d.id]; }
    if (d.method === "Runtime.exceptionThrown") problems.push("exception: " + (d.params.exceptionDetails.exception?.description || d.params.exceptionDetails.text));
    if (d.method === "Runtime.consoleAPICalled" && d.params.type === "error") problems.push("console: " + d.params.args.map((a) => a.value ?? a.description).join(" "));
    if (d.method === "Log.entryAdded" && d.params.entry.level === "error" && !allowOffline(d.params.entry)) problems.push("log: " + d.params.entry.text + " " + (d.params.entry.url || ""));
  };
  const send = (method, params = {}) => new Promise((r) => { const i = ++id; wait[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  return send;
}
let offline = false;
const allowOffline = (entry) => offline && /ERR_CONNECTION_REFUSED|Failed to fetch|net::/.test(entry.text + entry.url);

const send = await (async () => { startServer(); await sleep(800); return connect(); })();
const ev = async (expr) => {
  const r = await send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.result.exceptionDetails) throw new Error(r.result.exceptionDetails.exception?.description || r.result.exceptionDetails.text);
  return r.result.result.value;
};
async function until(expr, what, ms = 180000) {
  const t = Date.now();
  while (Date.now() - t < ms) { if (await ev(expr).catch(() => false)) return Date.now() - t; await sleep(150); }
  throw new Error(`timeout: ${what}`);
}
function check(ok, what, detail = "") {
  results.steps.push({ ok: !!ok, what, detail });
  console.log(`${ok ? "ok  " : "FAIL"}  ${what}${detail ? "  — " + detail : ""}`);
  if (!ok) process.exitCode = 1;
}

const ready = `!!window.__formfillReadyAt`;
const settled = `!document.querySelector("#status .spinner") && !document.getElementById("result").classList.contains("hidden")`;
async function openPage() {
  await send("Page.navigate", { url: `http://127.0.0.1:${port}/` });
  await until(`document.readyState === "complete" && !!window.FormFillEngine`, "page");
  await until(ready, "engine ready");
  const marks = await ev("window.__formfillMarks");
  console.log("      worker stages (ms since worker start): " + JSON.stringify(marks));
  return ev("window.__formfillReadyAt");
}

try {
  await send("Runtime.enable"); await send("Log.enable"); await send("Page.enable");
  await send("Page.addScriptToEvaluateOnNewDocument", { source:
    `window.__csp = []; document.addEventListener("securitypolicyviolation", e => window.__csp.push(e.violatedDirective + " " + e.blockedURI));` });

  // 1. first visit: empty cache
  let mark = server.sent.length;
  const cold = await openPage();
  const coldSent = sentSince(mark);
  results.cold_ready_ms = cold;
  results.cold_bytes = bytes(coldSent);
  const engineFiles = coldSent.filter((s) => s.path.startsWith("engine/") && s.status === 200);
  const dupes = engineFiles.length - new Set(engineFiles.map((s) => s.path)).size;
  check(await ev(`document.getElementById("engine").classList.contains("ready")`), "engine starts under the strict CSP", `${cold} ms`);
  check(dupes === 0, "every engine file downloaded once", `${(results.cold_bytes / 1e6).toFixed(1)} MB over the wire, ${engineFiles.length} engine files`);
  check(await ev(`document.documentElement.dataset.mode === "web" && getComputedStyle(document.querySelector(".intro")).display !== "none"`), "web mode: privacy line shown");

  // 1b. search engines and link previews: the tags their crawlers read and the files they fetch
  const seo = await ev(`(async () => {
    const m = (k) => document.querySelector('meta[property="' + k + '"], meta[name="' + k + '"]')?.content || "";
    const get = async (p) => { const r = await fetch(p); return { s: r.status, t: r.headers.get("content-type") || "", text: await r.text() }; };
    const ld = JSON.parse(document.querySelector('script[type="application/ld+json"]').textContent);
    const shell = (await get("sw.js")).text.split("const SHELL")[1].split(";")[0];
    const img = await fetch("static/social-preview.png").then(async r => ({ s: r.status, t: r.headers.get("content-type"), n: (await r.arrayBuffer()).byteLength }));
    return { title: document.title, desc: m("description").length, image: m("og:image"), card: m("twitter:card"),
      canonical: document.querySelector('link[rel="canonical"]')?.href, ld: ld["@type"] + " " + ld.softwareVersion,
      version: m("formfill-version"), img, robots: await get("robots.txt"), sitemap: await get("sitemap.xml"),
      ico: await fetch("favicon.ico").then(async r => ({ s: r.status, head: [...new Uint8Array(await r.arrayBuffer(), 0, 4)].join(",") })),
      offline: /social-preview|robots[.]txt|sitemap[.]xml|favicon/.test(shell) };
  })()`);
  check(seo.title.startsWith("FormFill — ") && seo.desc >= 120 && seo.desc <= 160 && seo.canonical === "https://formfill.help/",
    "search: title, description, canonical", `${seo.title} · ${seo.desc} chars`);
  check(seo.image === "https://formfill.help/static/social-preview.png" && seo.card === "summary_large_image"
    && seo.img.s === 200 && seo.img.t === "image/png" && seo.img.n > 50000, "link preview: absolute og:image, served", `${seo.img.n} bytes`);
  check(seo.ld === "WebApplication " + seo.version, "JSON-LD data block parsed (no CSP violation: it never runs)", seo.ld);
  check(seo.robots.s === 200 && seo.robots.text.includes("Disallow: /engine/") && seo.sitemap.s === 200
    && seo.sitemap.t.includes("xml") && seo.sitemap.text.includes("<loc>https://formfill.help/</loc>"), "robots.txt and sitemap.xml");
  check(seo.ico.s === 200 && seo.ico.head === "0,0,1,0", "favicon.ico served (an ICO)");
  check(!seo.offline, "preview image, robots.txt, sitemap.xml, favicon.ico: not in the offline cache list");

  // 2. "Try an example": the wojewoda form with synthetic data
  await ev(`document.getElementById("example").click(), 1`);
  await until(settled + ` && document.querySelectorAll(".box.filled").length > 0`, "example filled");
  const filled = await ev(`document.querySelectorAll(".box.filled").length`);
  const dl = await ev(`(() => { const a = document.getElementById("r-download"); return { href: a.href, name: a.getAttribute("download") }; })()`);
  const pdf = await ev(`fetch(document.getElementById("r-download").href).then(r => r.arrayBuffer()).then(b => ({ n: b.byteLength, head: String.fromCharCode(...new Uint8Array(b, 0, 5)) }))`);
  check(filled >= 40, "example: fields filled", `${filled} filled boxes`);
  check(dl.href.startsWith("blob:") && /_filled\.pdf$/.test(dl.name || ""), "download is a local blob with a file name", dl.name);
  check(pdf.head === "%PDF-" && pdf.n > 100000, "the filled PDF is a PDF", `${pdf.n} bytes`);
  check(await ev(`!!document.getElementById("r-profile").getAttribute("download")`), "profile download is named");

  // 3. an edit is applied and re-rendered
  const before = await ev(`document.querySelector('.field[data-status="filled"] input').value`);
  await ev(`(() => { const i = document.querySelector('.field[data-status="filled"] input'); i.value = "EDITED"; i.dispatchEvent(new Event("input")); document.getElementById("apply").click(); return 1; })()`);
  await until(`!document.getElementById("apply").disabled && !document.querySelector("#status .spinner") && document.getElementById("apply-count").classList.contains("hidden")`, "edit applied");
  check(await ev(`[...document.querySelectorAll('.field input')].some(i => i.value === "EDITED")`), "an edit is applied", `${before} → EDITED`);

  // 4. harvest the filled PDF
  await ev(`(async () => { const b = await (await fetch(document.getElementById("r-download").href)).blob();
    document.getElementById("tab-harvest").click();
    window.FormFillUI.open(new File([b], "filled.pdf", { type: "application/pdf" })); return 1; })()`);
  await until(settled + ` && !document.getElementById("r-use").classList.contains("hidden")`, "harvest");
  const found = await ev(`document.querySelectorAll(".field").length`);
  check(found >= 40, "harvest reads the values back", `${found} values`);

  // 5. second visit: from cache, the engine is not downloaded again
  await until(`navigator.serviceWorker.controller !== null || true`, "sw");
  mark = server.sent.length;
  const warm = await openPage();
  const warmEngine = sentSince(mark).filter((s) => s.path.startsWith("engine/") && s.status === 200);
  results.warm_ready_ms = warm;
  check(warmEngine.length === 0, "second visit: engine from cache", `${warm} ms, ${bytes(sentSince(mark))} bytes sent`);

  // 6. a FormFill release: only the app layer is downloaded; the vendor layer comes from the offline cache and
  //    its cache survives the new service worker, the old app layer's cache does not
  const cached = (prefix) => `caches.keys().then(ks => Promise.all(ks.filter(k => k.startsWith("${prefix}")).map(k => caches.open(k).then(c => c.keys().then(r => k + ":" + r.length)))))`;
  await until(`${cached("formfill-vendor-")}.then(v => v.length === 1 && +v[0].split(":")[1] >= 10)`, "vendor layer cached", 60000);
  await until(`${cached("formfill-app-")}.then(v => v.length === 1 && +v[0].split(":")[1] >= 4)`, "app layer cached", 60000);
  const next = nextRelease();
  mark = server.sent.length;
  const upd = await openPage();
  const got = sentSince(mark).filter((s) => s.path.startsWith("engine/") && s.status === 200);
  const vendorGot = got.filter((s) => s.path.startsWith("engine/vendor/"));
  const appGot = got.filter((s) => s.path.startsWith(`engine/app/${next}/`));
  check(vendorGot.length === 0 && appGot.length >= 3, "new FormFill release: only the app layer is downloaded",
    `${upd} ms, ${(bytes(appGot) / 1e6).toFixed(2)} MB app, ${vendorGot.length} vendor files`);
  await until(`${cached("formfill-app-")}.then(v => v.length === 1 && v[0].startsWith("formfill-app-${next}:") && +v[0].split(":")[1] >= 4)`, "new app layer cached, old one gone", 60000);
  const layers = await ev(`${cached("formfill-")}`);
  check(layers.some((k) => k.startsWith(`formfill-vendor-${vendorName}:`)) && !layers.some((k) => k.includes(appName)),
    "the vendor cache outlives the release", layers.join(" "));

  // 7. offline: the server is gone, the service worker serves the app and the engine
  await until(`navigator.serviceWorker.controller && caches.keys().then(ks => Promise.all(ks.map(k => caches.open(k).then(c => c.keys())))).then(ls => ls.flat().filter(r => r.url.includes("/engine/")).length >= 10)`, "engine cached for offline", 60000);
  // robots.txt opened in a tab must not become the offline app page
  await send("Page.navigate", { url: `http://127.0.0.1:${port}/robots.txt` });
  await until(`document.readyState === "complete" && document.body.innerText.includes("Disallow")`, "robots.txt in a tab");
  offline = true;
  server.kill(); await sleep(300);
  const off = await openPage();
  await ev(`document.getElementById("tab-fill").click(), document.getElementById("example").click(), 1`);
  await until(settled + ` && document.querySelectorAll(".box.filled").length > 0`, "offline example");
  check(true, "offline: opens and fills without a server", `${off} ms`);

  const csp = await ev("window.__csp");
  check(csp.length === 0, "no CSP violations", csp.join("; "));
  check(problems.length === 0, "no console errors or exceptions", problems.slice(0, 5).join(" | "));
} catch (e) {
  check(false, "e2e run", e.message);
  if (problems.length) console.log(problems.slice(0, 10).join("\n"));
} finally {
  console.log(JSON.stringify({ cold_ready_ms: results.cold_ready_ms, cold_mb: +((results.cold_bytes || 0) / 1e6).toFixed(1), warm_ready_ms: results.warm_ready_ms }));
  try { ws.close(); } catch {}
  chrome?.kill(); server?.kill();
  await sleep(300);
  try { rmSync(profile, { recursive: true, force: true }); } catch {}
  try { rmSync(site, { recursive: true, force: true }); } catch {}
}
