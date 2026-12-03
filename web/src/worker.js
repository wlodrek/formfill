// FormFill engine worker: Python (Pyodide) with PyMuPDF compiled to WebAssembly, running on this device.
// It lives in engine/app/<hash>/ with FormFill's own files; Pyodide and the libraries are in engine/vendor/<hash>/
// (web/build.py writes that path below). The page talks to it with
//   {id, endpoint: "api/fill" | "api/harvest" | "api/rerender", payload: "<JSON>"}  ->  {type: "reply", id, reply, files}
// where reply is formfill.ui.bridge's answer and files maps result URLs to bytes (preview pages, the filled PDF).
"use strict";
const here = new URL("./", self.location.href).href;
const vendor = new URL("__VENDOR__", here).href;
importScripts(vendor + "pyodide.js");

const started = performance.now();
const layer = { vendor, app: here };

// Download one file and count its bytes for the progress bar. It lands in the HTTP (and service-worker) cache,
// so Pyodide's own request for it moments later is served locally. Only data.zip's bytes are kept.
async function pull(url, onBytes, keep) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  const reader = r.body.getReader();
  const chunks = [];
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    onBytes(value.length);
    if (keep) chunks.push(value);
  }
  return keep ? new Blob(chunks) : null;
}

async function boot() {
  const marks = {};
  const mark = (k) => { marks[k] = Math.round(performance.now() - started); };
  const files = await (await fetch(here + "files.json")).json();
  let done = 0, last = 0;
  const tick = (n) => {
    done = Math.min(done + n, files.total);
    const now = performance.now();
    if (now - last > 100 || done === files.total) { last = now; postMessage({ type: "progress", done, total: files.total }); }
  };
  tick(0);
  // The packages download while CPython itself starts: on a slow line this overlap saves seconds.
  let data = null;
  const prefetch = Promise.all(files.prefetch.map((f) =>
    pull(layer[f.layer] + f.name, tick, f.name === files.data).then((blob) => { if (blob) data = blob; })));
  const pyodide = await loadPyodide({ indexURL: vendor });
  mark("core");
  tick(files.core_bytes);
  await prefetch;
  mark("downloaded");
  const errors = [];
  const quiet = { messageCallback: () => {}, errorCallback: (e) => errors.push(e) };
  await pyodide.loadPackage(files.packages, quiet);
  mark("packages");
  await pyodide.loadPackage(here + files.formfill, quiet);
  if (errors.length) throw new Error(errors.join(" "));
  pyodide.unpackArchive(await data.arrayBuffer(), "zip", { extractDir: "/ff" });
  pyodide.runPython(`
import os
os.environ["FORMFILL_HOME"] = "/ff"   # fonts + curated templates from data.zip
from pathlib import Path
from formfill.ui.bridge import Bridge
bridge = Bridge(Path("/jobs"))
`);
  mark("engine");
  const bridge = pyodide.globals.get("bridge");
  // every engine file, for the service worker to keep for offline use (each layer in a cache of its own)
  const urls = [here + "worker.js", here + "files.json",
    ...files.core.map((n) => vendor + n), ...files.prefetch.map((f) => layer[f.layer] + f.name)];
  return { pyodide, marks, urls, call: (endpoint, payload) => bridge.call(endpoint, payload) };
}

const engine = boot().then(
  (e) => { postMessage({ type: "ready", ms: Math.round(performance.now() - started), marks: e.marks, urls: e.urls }); return e; },
  (err) => { postMessage({ type: "failed", error: String((err && err.message) || err) }); throw err; },
);

self.onmessage = async ({ data }) => {
  const { id, endpoint, payload } = data;
  try {
    const e = await engine;
    const reply = JSON.parse(e.call(endpoint, payload));
    const files = {};
    const transfer = [];
    if (reply.ok) {
      for (const [url, path] of Object.entries(reply.files)) {
        const bytes = e.pyodide.FS.readFile(path);
        files[url] = bytes;
        transfer.push(bytes.buffer);
      }
    }
    postMessage({ type: "reply", id, reply, files }, transfer);
  } catch (err) {
    const detail = String((err && err.message) || err);
    postMessage({ type: "reply", id, reply: { ok: false, status: 500, error: detail, code: "srv.internal", params: { detail } } });
  }
};
