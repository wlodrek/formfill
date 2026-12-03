// formfill.help: the FormFill engine runs in a Web Worker in this browser - nothing is uploaded anywhere.
// This file gives the shared UI (static/app.js) the two calls the local server answers - status() and post() -
// and drives the web-only parts of the page: engine progress, "Try an example", offline support.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const meta = (name) => (document.querySelector(`meta[name="${name}"]`) || {}).content;
  const base = meta("formfill-engine");
  const example = meta("formfill-example");
  const KEEP = 3;  // results whose blob: URLs stay alive (the UI only shows the last one)

  const state = { phase: "loading", done: 0, total: 0, error: "" };
  let readyOk, readyFail;
  const ready = new Promise((ok, fail) => { readyOk = ok; readyFail = fail; });
  ready.catch(() => {});  // reported in the page, not as an unhandled rejection

  const worker = new Worker(base + "worker.js");  // starts at once: the engine loads while the person picks a file
  const pending = new Map();
  let seq = 0;
  worker.onmessage = ({ data: m }) => {
    if (m.type === "progress") {
      state.done = m.done; state.total = m.total;
      if (m.done >= m.total) state.phase = "starting";
      paint();
    } else if (m.type === "ready") {
      state.phase = "ready"; state.ms = m.ms;
      window.__formfillReadyAt = Math.round(performance.now());
      window.__formfillMarks = m.marks;  // stage timings, read by web/tests/e2e.mjs
      paint(); readyOk(); keepOffline(m.urls);
    } else if (m.type === "failed") {
      fail(m.error);
    } else if (m.type === "reply") {
      const done = pending.get(m.id);
      pending.delete(m.id);
      if (done) done(m);
    }
  };
  worker.onerror = (e) => { e.preventDefault(); fail(e.message || "worker error"); };
  function fail(error) {
    state.phase = "failed"; state.error = error;
    paint(); readyFail(new Error(error));
  }

  const toError = (text, code, params) => Object.assign(new Error(text || "error"), { payload: { code, params, text } });

  const recent = [];
  async function post(url, body) {
    try { await ready; } catch (e) { throw toError(e.message, "srv.internal", { detail: e.message }); }
    const m = await new Promise((done) => {
      const id = ++seq;
      pending.set(id, done);
      worker.postMessage({ id, endpoint: url, payload: JSON.stringify(body) });
    });
    const r = m.reply;
    if (!r.ok) throw toError(r.error, r.code, r.params);
    const result = r.result;
    const made = [];
    const blobUrl = (bytes, type) => { const u = URL.createObjectURL(new Blob([bytes], { type })); made.push(u); return u; };
    const urls = {};
    for (const [u, bytes] of Object.entries(m.files)) urls[u] = blobUrl(bytes, /\.pdf\b/.test(u) ? "application/pdf" : "image/png");
    result.pages.forEach((p) => { p.url = urls[p.url] || p.url; });
    if (result.download) result.download = urls[result.download];
    result.profile_url = blobUrl(JSON.stringify(result.profile, null, 2), "application/json");
    recent.push(made);
    while (recent.length > KEEP) recent.shift().forEach((u) => URL.revokeObjectURL(u));
    return result;
  }

  window.FormFillEngine = {
    status: () => Promise.resolve({ version: meta("formfill-version"), claude: false, langs: I18N.SUPPORTED }),
    post,
    ready,
  };

  // ---- engine line under the file picker
  const tr = (key, params) => (window.I18N && I18N.t(key, params)) || "";
  function paint() {
    const box = $("engine");
    if (!box) return;
    box.classList.toggle("ready", state.phase === "ready");
    box.classList.toggle("failed", state.phase === "failed");
    const pct = state.total ? Math.min(99, Math.floor((state.done / state.total) * 100)) : 0;
    $("engine-bar").style.width = (state.phase === "loading" ? pct : 100) + "%";
    $("engine-text").textContent = {
      loading: tr("engine.loading", { pct }),
      starting: tr("engine.starting"),
      ready: tr("engine.ready"),
      failed: tr("engine.failed", { error: state.error }),
    }[state.phase];
  }
  I18N.onChange(paint);
  paint();

  // ---- "Try an example": a real form with synthetic data, through the same path as a dropped file
  $("example").addEventListener("click", async () => {
    const [pdf, text] = await Promise.all([
      fetch(example + ".pdf").then((r) => r.blob()),
      fetch(example + ".json").then((r) => r.text()),
    ]);
    window.FormFillUI.fill(text);
    window.FormFillUI.open(new File([pdf], example.split("/").pop() + ".pdf", { type: "application/pdf" }));
  });

  // ---- offline: the service worker keeps the app's own files (never a user's file) after the first visit
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }
  function keepOffline(urls) {  // the engine files this page runs on: whichever service worker is active keeps them
    if (!("serviceWorker" in navigator)) return;
    navigator.serviceWorker.ready.then((reg) => reg.active && reg.active.postMessage({ type: "cache-engine", urls }));
  }
})();
