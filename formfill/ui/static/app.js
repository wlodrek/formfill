(() => {
  const $ = (id) => document.getElementById(id);
  const t = (key, params) => I18N.t(key, params) ?? key;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };
  let lastNotice = null;  // the banner shown instead of a result (a scan, no fields)
  let pdf = null, filename = "", filesize = 0, job = null, filter = "all", mode = "fill", claude = false, last = null, lastStatus = null;
  const edits = {}, pending = new Set();

  // Sticky offsets follow the real header/summary height (the summary wraps on narrow windows).
  const css = document.documentElement.style;
  const sizes = new ResizeObserver(() => {
    css.setProperty("--hdr", document.querySelector("header").offsetHeight + "px");
    css.setProperty("--sum", $("summary").offsetHeight + "px");
  });
  [document.querySelector("header"), $("summary")].forEach(el => sizes.observe(el));
  function markPending() {
    $("apply").classList.toggle("dirty", pending.size > 0);
    $("apply-count").classList.toggle("hidden", pending.size === 0);
    $("apply-count").textContent = pending.size;
    $("apply-count").title = t("apply.pending", { n: pending.size });
  }

  // ---- language: switch on the fly, re-render everything that was built from data
  $("lang").addEventListener("change", e => I18N.setLang(e.target.value));
  I18N.onChange(lang => {
    $("lang").value = lang;
    paintMode(); paintStatus(); paintFile();
    if (last) show(last);
    if (lastNotice) notice(lastNotice);
  });

  // formfill.help runs the engine in this browser (web/engine.js sets window.FormFillEngine); the local app asks
  // its own server. Both answer the same calls with the same JSON.
  const engine = window.FormFillEngine || null;
  (engine ? engine.status() : fetch("api/status").then(r => r.json())).then(s => {
    claude = !!s.claude;
    $("cloud").disabled = !claude;
    $("cloud").checked = claude && store.get("formfill.cloud") === "1";
    $("refresh").checked = false;
    $("cloud-opts").classList.toggle("hidden", !claude);  // offline: no cloud switches at all, nothing to distrust
    paintMode();
  });
  $("cloud").addEventListener("change", e => store.set("formfill.cloud", e.target.checked ? "1" : "0"));

  // ---- mode: fill a blank form | harvest a filled one
  $("tab-fill").addEventListener("click", () => setMode("fill"));
  $("tab-harvest").addEventListener("click", () => setMode("harvest"));
  function setMode(m) {
    mode = m;
    document.querySelectorAll(".fill-only").forEach(el => el.classList.toggle("hidden", m !== "fill"));
    document.querySelectorAll(".harvest-only").forEach(el => el.classList.toggle("hidden", m !== "harvest"));
    ["fill", "harvest"].forEach(x => $("tab-" + x).classList.toggle("active", x === m));
    $("pdf-title").dataset.i18n = m === "fill" ? "pdf.title_fill" : "pdf.title_harvest";
    $("placeholder").dataset.i18n = m === "fill" ? "placeholder.fill" : "placeholder.harvest";
    I18N.apply();
    paintFile();
    if (pdf && (!last || last.kind !== m) && !lastNotice) autoRun();  // the open file, seen the other way
  }
  function paintMode() {
    $("mode").textContent = t(claude ? "mode.claude" : "mode.offline");
    $("mode").classList.toggle("on", claude);
    $("mode").title = claude ? "" : t("mode.offline_hint");
  }

  // ---- the chosen PDF: name, size and "ready" stay visible until the file is replaced or dropped
  function setFile(file, data) {
    pdf = file ? data : null; filename = file ? file.name : ""; filesize = file ? file.size : 0;
    paintFile();
    if (file && lastNotice) notice(null);  // a new file: the banner about the old one goes away
  }
  function paintFile() {
    const has = !!pdf;
    $("drop").classList.toggle("has-file", has);
    $("drop").querySelector(".drop-empty").classList.toggle("hidden", has);
    $("drop").querySelector(".drop-file").classList.toggle("hidden", !has);
    $("drop").title = has ? t("drop.change") : "";
    if (!has) return;
    $("fname").textContent = filename;
    $("fsize").textContent = fileSize(filesize);
    // no "check the fields" hint while the banner says this PDF cannot be used
    $("fready").textContent = lastNotice ? "" : t(mode === "fill" ? "drop.ready_fill" : "drop.ready_harvest");
  }
  function fileSize(bytes) {
    const mb = bytes >= 1e6, n = mb ? bytes / 1e6 : Math.max(bytes / 1e3, 1);
    try {
      return new Intl.NumberFormat(I18N.lang, { style: "unit", unit: mb ? "megabyte" : "kilobyte",
        maximumFractionDigits: mb ? 1 : 0 }).format(n);
    } catch { return Math.round(n) + (mb ? " MB" : " kB"); }
  }

  // ---- file selection
  const drop = $("drop");
  drop.addEventListener("click", () => $("file").click());
  drop.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") $("file").click(); });
  $("file").addEventListener("change", e => e.target.files[0] && pick(e.target.files[0]));
  ["dragenter", "dragover"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => drop.addEventListener(ev, e => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", e => e.dataTransfer.files[0] && pick(e.dataTransfer.files[0]));
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", e => {
    e.preventDefault();
    const f = e.dataTransfer.files[0];
    if (!f) return;
    if (/\.json$/i.test(f.name) || f.type === "application/json") loadProfile(f); else pick(f);
  });

  function pick(file) {
    if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") return status("status.need_pdf_file", {}, true);
    const reader = new FileReader();
    reader.onload = () => { setFile(file, reader.result); status(null); autoRun(); };  // show the document at once
    reader.readAsDataURL(file);
  }

  // ---- profile: load a saved .json into the data box (read locally, nothing is uploaded until "Fill")
  $("load-profile").addEventListener("click", () => $("profile-file").click());
  $("profile-file").addEventListener("change", e => { if (e.target.files[0]) loadProfile(e.target.files[0]); e.target.value = ""; });
  function loadProfile(file) {
    const reader = new FileReader();
    reader.onload = () => {
      let data = null;
      try { data = JSON.parse(reader.result); } catch { /* handled below */ }
      if (!data || typeof data !== "object" || !("formfill_profile" in data)) return status("data.profile_bad", {}, true);
      setMode("fill");
      $("text").value = JSON.stringify(data, null, 2);
      status("data.profile_loaded", { title: (data.source && data.source.title) || file.name });
    };
    reader.readAsText(file);
  }

  // status line keeps its key so a language switch re-translates it
  function status(key, params = {}, error = false, busy = false, raw = null) {
    lastStatus = key || raw ? { key, params, error, busy, raw } : null;
    paintStatus();
  }
  function paintStatus() {
    const el = $("status");
    el.className = lastStatus && lastStatus.error ? "error" : "";
    el.textContent = "";
    if (!lastStatus) return;
    if (lastStatus.busy) { const s = document.createElement("span"); s.className = "spinner"; el.appendChild(s); }
    const text = lastStatus.raw ? I18N.msg(lastStatus.raw) : t(lastStatus.key, lastStatus.params);
    el.appendChild(document.createTextNode(text));
  }

  async function post(url, body) {
    if (engine) return engine.post(url, body);
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await r.json().catch(() => ({ error: "bad response", code: "srv.bad_json" }));
    if (!r.ok) { const err = new Error(data.error || r.statusText); err.payload = { code: data.code, params: data.params, text: data.error }; throw err; }
    return data;
  }
  // A PDF FormFill cannot work with (a scan, no fields) gets a banner in place of the result, not just a status line.
  function notice(payload) {
    lastNotice = payload && /^form\./.test(payload.code || "") ? payload : null;
    $("notice").classList.toggle("hidden", !lastNotice);
    $("notice").textContent = lastNotice ? I18N.msg(lastNotice) : "";
    if (lastNotice) { last = null; job = null; worth = false; $("result").classList.add("hidden"); $("placeholder").classList.add("hidden"); }
    else if (!last) $("placeholder").classList.remove("hidden");
    paintFile();
  }
  const fail = e => {
    notice(e.payload);
    if (lastNotice) status(null); else status(null, {}, true, false, e.payload || { text: e.message });  // no duplicate
  };

  // ---- runs. The buttons run with the user's choices; opening a file runs at once, always locally:
  // an automatic preview never sends anything to the cloud and never discards the cache.
  let runSeq = 0;  // a newer run (another file dropped meanwhile) wins; late answers of older runs are ignored
  async function runFill({ auto = false } = {}) {
    if (!pdf) return status("status.need_pdf", {}, true);
    const cloud = !auto && $("cloud").checked;
    const seq = ++runSeq;
    $("go").disabled = true;
    status(auto ? "status.busy_open" : cloud ? "status.busy_cloud" : "status.busy", {}, false, true);
    try {
      const r = await post("api/fill", { pdf, filename, text: $("text").value, allow_cloud: cloud,
                                          refresh: !auto && $("refresh").checked });
      if (seq !== runSeq) return;
      Object.keys(edits).forEach(k => delete edits[k]); pending.clear(); markPending();
      r.opened = auto && !$("text").value.trim();  // just opened, no data yet: missing values are not mistakes
      track(r); show(r);
      status(r.opened ? "status.opened_fill" : "status.done");  // opened with data already typed: it is filled
    } catch (e) { if (seq === runSeq) fail(e); }
    finally { if (seq === runSeq) $("go").disabled = false; }
  }
  async function runHarvest({ auto = false } = {}) {
    if (!pdf) return status("status.need_pdf", {}, true);
    const seq = ++runSeq;
    $("harvest").disabled = true;
    status("status.busy_harvest", {}, false, true);
    try {
      const r = await post("api/harvest", { pdf, filename });
      if (seq !== runSeq) return;
      Object.keys(edits).forEach(k => delete edits[k]); pending.clear(); markPending();
      track(r); show(r);
      status(auto ? "status.opened_harvest" : "status.done");
    } catch (e) { if (seq === runSeq) fail(e); }
    finally { if (seq === runSeq) $("harvest").disabled = false; }
  }
  // ---- leaving with unsaved work: ask before the tab is closed or reloaded.
  // Unsaved = FormFill wrote something into the form (or values were corrected in "Extract data") and that
  // version has not been downloaded (PDF or profile) yet, or there are typed edits not applied. Just opening a
  // blank form, a partly filled PDF (its values are already in the file) or a scan never asks.
  let version = 0, savedVersion = 0, worth = false;
  function track(r) {
    version++;
    worth = r.kind === "harvest" ? r.fields.some(f => f.edited) : r.filled > 0;
  }
  const markSaved = () => { savedVersion = version; };
  $("r-download").addEventListener("click", markSaved);
  $("r-profile").addEventListener("click", markSaved);
  const unsaved = () => pending.size > 0 || (worth && savedVersion !== version);
  window.addEventListener("beforeunload", e => {
    if (!unsaved()) return;
    e.preventDefault();
    e.returnValue = "";  // browsers show their own "Leave site? Changes may not be saved" text
  });

  const autoRun = () => (mode === "fill" ? runFill : runHarvest)({ auto: true });
  $("go").addEventListener("click", () => runFill());
  $("harvest").addEventListener("click", () => runHarvest());

  $("r-use").addEventListener("click", () => {
    if (!last || !last.profile) return;
    const profile = JSON.stringify(last.profile, null, 2);
    setFile(null);  // first: switching tabs with the filled PDF still open would open it for filling
    setMode("fill");
    $("text").value = profile;
    status("status.use_profile");
  });

  $("apply").addEventListener("click", async () => {
    if (!job) return;
    $("apply").disabled = true; status("status.rerender", {}, false, true);
    try { const r = await post("api/rerender", { job, values: edits }); track(r); show(r); pending.clear(); markPending(); status("status.applied"); }
    catch (e) { fail(e); }
    finally { $("apply").disabled = false; }
  });

  $("filter").addEventListener("click", e => {
    const f = e.target.dataset && e.target.dataset.f; if (!f) return;
    filter = f;
    [...$("filter").children].forEach(b => b.classList.toggle("active", b.dataset.f === f));
    applyFilter();
  });
  function applyFilter() {
    const shown = s => filter === "all" || s === filter || (filter === "filled" && s === "prefilled");
    [...$("fields").children].forEach(el => el.classList.toggle("hidden", !shown(el.dataset.status)));
  }

  // '1 = osoba fizyczna · 2 = osoba prawna': options come in paper order, so 1 is the first box on the form
  const numberedOptions = options => options.map((o, i) => `${i + 1} = ${o.replace(/_/g, " ")}`).join(" · ");
  function limits(l) {
    if (!l) return "";
    const out = [];
    if (l.options && l.numbered) out.push(t("limit.numbered", { options: numberedOptions(l.options) }));
    else if (l.options) out.push(t("limit.options", { options: l.options }));
    if (l.parts) out.push(t("limit.parts", { parts: l.parts.join(" + ") }));
    else if (l.max) out.push(t("limit.max", { n: l.max }));
    return out.join("; ");
  }

  // the local server names downloads itself (Content-Disposition); blob: links of the browser build carry the name
  function link(a, url, name) {
    a.href = url;
    if (name) a.setAttribute("download", name); else a.removeAttribute("download");
  }

  function show(r) {
    last = r; job = r.job;
    notice(null);
    const harvest = r.kind === "harvest";
    $("placeholder").classList.add("hidden");
    $("result").classList.remove("hidden");
    $("r-title").textContent = r.title; $("r-title").title = r.title;
    const meta = [t("source." + r.source)];
    if (!harvest) meta.push(t("meta.data", { binder: t(r.binder === "claude" ? "binder.claude" : "binder.heuristic") }));
    if (!harvest && r.labeled_by && r.labeled_by !== "manual")
      meta.push(t("meta.labels", { by: t(r.labeled_by === "claude" ? "labels.claude" : "labels.local") }));
    $("r-meta").textContent = meta.join(" · ");
    const errors = r.fields.filter(f => f.status === "error").length;
    const pre = r.prefilled || 0;
    $("r-stat-main").textContent = harvest ? t("summary.found", { n: r.filled })
      : t("summary.filled", { n: r.filled, total: r.total }) + (pre ? " · " + t("summary.prefilled", { n: pre }) : "");
    $("r-stat-errors").textContent = t("summary.errors", { n: errors });
    $("r-stat-errors").classList.toggle("hidden", harvest);
    $("r-download").classList.toggle("hidden", harvest);
    if (r.download) link($("r-download"), r.download, r.download_name);
    link($("r-profile"), r.profile_url, r.profile_name);
    $("r-use").classList.toggle("hidden", !harvest);
    // what the user must know about a sheet that already carries data
    const info = harvest ? t("harvest.notice") : pre ? t("fill.prefilled_notice", { n: pre }) : "";
    $("r-info").textContent = info || ""; $("r-info").classList.toggle("hidden", !info);
    document.querySelector(".legend-pre").classList.toggle("hidden", !pre);

    const notes = $("r-notes"); notes.textContent = "";
    [...r.warnings, ...r.questions].forEach(q => { const li = document.createElement("li"); li.textContent = I18N.msg(q); notes.appendChild(li); });

    const pages = $("pages"); pages.textContent = "";
    const byPage = {};
    r.pages.forEach(p => {
      const wrap = document.createElement("div"); wrap.className = "page"; wrap.id = "page-" + p.n;
      const img = document.createElement("img"); img.src = p.url; img.alt = t("page.alt", { n: p.n }); img.loading = "lazy";
      const num = document.createElement("span"); num.className = "num"; num.textContent = t("page.n", { n: p.n });
      wrap.append(img, num); pages.appendChild(wrap); byPage[p.n] = wrap;
    });

    const list = $("fields"); list.textContent = "";
    r.fields.forEach((f, i) => {
      const row = document.createElement("div"); row.className = "field"; row.dataset.status = f.status; row.id = "f-" + i;
      const lbl = document.createElement("div"); lbl.className = "lbl";
      const name = document.createElement("span"); name.textContent = f.label || (harvest ? t("field.no_label") : f.key);
      name.title = [f.label, f.key, f.constraints].filter(Boolean).join("\n");
      const dot = document.createElement("i"); dot.className = "dot " + f.status;
      const tags = document.createElement("span"); tags.className = "tags";
      if (f.status === "prefilled") {  // the uploaded PDF already answers this field: shown, never drawn over
        const tag = document.createElement("span");
        tag.className = "tag on-sheet"; tag.textContent = t("badge.on_sheet"); tag.title = t("badge.on_sheet_hint");
        tags.appendChild(tag);
      }
      if (harvest && f.status === "filled") {  // already on the sheet: FormFill overlays, it never erases
        const edited = !!f.edited;
        const tag = document.createElement("span");
        tag.className = "tag " + (edited ? "edited" : "in-pdf");
        tag.textContent = t(edited ? "badge.profile_only" : "badge.in_pdf");
        tag.title = t(edited ? "badge.profile_only_hint" : "badge.in_pdf_hint");
        tags.appendChild(tag);
      }
      tags.appendChild(dot);
      lbl.append(name, tags);
      // A field written over several dotted lines gets one input per line (like the lines on paper, no numbers);
      // the lines are joined with line breaks, and a long line still wraps onto the next one when re-rendered.
      const perLine = !harvest && f.kind === "multiline" && Array.isArray(f.lines) && f.lines.length > 1;
      const shown = f.key in edits ? edits[f.key] : f.value;
      const texts = perLine ? (f.key in edits ? String(edits[f.key]).split("\n") : f.lines) : [shown];
      const count = perLine ? Math.max(f.lines.length, texts.length) : 1;
      const inputs = [];
      for (let k = 0; k < count; k++) {
        const input = document.createElement("input"); input.type = "text";
        const v = perLine ? (texts[k] ?? "") : shown;
        input.value = v === true ? t("value.yes") : v === false ? t("value.no") : (v ?? "");
        if (perLine) { input.className = "line"; input.dataset.line = k; }
        else input.placeholder = f.kind === "checkbox" ? t("field.checkbox_placeholder") : limits(f.limits);
        if (f.status === "prefilled") { input.readOnly = true; input.title = t("badge.on_sheet_hint"); }
        input.addEventListener("input", () => {
          edits[f.key] = perLine ? inputs.map(i => i.value).join("\n").replace(/\n+$/, "") : input.value;
          pending.add(f.key); markPending();
        });
        input.addEventListener("keydown", e => { if (e.key === "Enter" && !$("apply").disabled) $("apply").click(); });
        inputs.push(input);
      }
      row.append(lbl, ...inputs);
      if (f.limits && f.limits.numbered) {  // the key stays visible after a value is typed (a placeholder would not)
        const hint = document.createElement("div"); hint.className = "choice-hint";
        hint.textContent = numberedOptions(f.limits.options); row.appendChild(hint);
      }
      const issues = (f.issues || []).filter(m => !(r.opened && m.code === 'value.required'));  // a server code, not a UI key
      const problems = issues.length ? issues.map(m => I18N.msg(m)) : (f.message && !r.opened ? [f.message] : []);
      if (problems.length) { const m = document.createElement("div"); m.className = "msg"; m.textContent = problems.join("; "); row.appendChild(m); }
      list.appendChild(row);

      const boxes = [];  // boxes[k] belongs to inputs[k] for per-line fields
      f.boxes.forEach((b, k) => {
        const page = byPage[b.page]; if (!page) return;
        const own = perLine ? inputs[Math.min(k, inputs.length - 1)] : inputs[0];
        const state = perLine && f.status === "filled" && !own.value ? "empty" : f.status;  // an unused line stays grey
        const el = document.createElement("div"); el.className = "box " + state;
        Object.assign(el.style, { left: b.x + "%", top: b.y + "%", width: b.w + "%", height: b.h + "%" });
        el.title = `${f.label || f.key}: ${own.value || "—"}`;
        el.addEventListener("mouseenter", () => hot(true, own)); el.addEventListener("mouseleave", () => hot(false));
        el.addEventListener("click", () => { row.scrollIntoView({ block: "center", behavior: "smooth" }); own.focus(); });
        el.dataset.line = k;
        page.appendChild(el); boxes.push(el);
      });
      function hot(on, only = null) {
        row.classList.toggle("hot", on);
        boxes.forEach((b, k) => b.classList.toggle("hot", on && (!only || !perLine || inputs[Math.min(k, inputs.length - 1)] === only)));
        inputs.forEach(i => i.classList.toggle("hot", on && perLine && i === only));
      }
      if (perLine) inputs.forEach(i => { i.addEventListener("focus", () => hot(true, i)); i.addEventListener("mouseenter", () => hot(true, i)); });
      row.addEventListener("mouseenter", () => hot(true)); row.addEventListener("mouseleave", () => hot(false));
      row.addEventListener("click", e => { if (!inputs.includes(e.target) && boxes[0]) boxes[0].scrollIntoView({ block: "center", behavior: "smooth" }); });
    });
    applyFilter();
  }

  // what the browser build's extras (the example button) may drive: the same paths a person's clicks take
  window.FormFillUI = {
    open: pick,
    fill: (text) => { setFile(null); setMode("fill"); $("text").value = text; },
  };

  I18N.init();
})();
