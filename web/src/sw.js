// FormFill service worker: after the first visit the app opens and works without a connection.
// It caches the app's own files only (page, scripts, translations, engine). A person's PDF never passes through
// here: the page reads it from disk and hands it straight to the engine worker. web/build.py fills the constants.
//
// Three caches, so a FormFill release does not throw away what did not change:
//   formfill-shell-<release>    the page, scripts, translations, examples (small, renewed with every release)
//   formfill-vendor-<hash>      engine/vendor/<hash>/: Pyodide + libraries, ~20.5 MB, kept until Pyodide changes
//   formfill-app-<hash>         engine/app/<hash>/: FormFill's code and data, ~0.6 MB
"use strict";
const VERSION = "__VERSION__";
const VENDOR = "__VENDOR__";
const APP = "__APP__";
const SHELL = [/*__SHELL__*/];
const SHELL_CACHE = "formfill-shell-" + VERSION;
const CURRENT = new Set([SHELL_CACHE, "formfill-vendor-" + VENDOR, "formfill-app-" + APP]);

// engine/vendor/<hash>/… -> formfill-vendor-<hash>; engine/app/<hash>/… -> formfill-app-<hash>; else null
function engineCache(url) {
  const m = new URL(url).pathname.match(/\/engine\/(vendor|app)\/([^/]+)\//);
  return m ? `formfill-${m[1]}-${m[2]}` : null;
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    // older releases' shells and engine layers go; the current vendor layer stays across FormFill releases
    for (const key of await caches.keys()) if (key.startsWith("formfill-") && !CURRENT.has(key)) await caches.delete(key);
    await self.clients.claim();
  })());
});

// The page sends the engine files it runs on once the engine is up: by then they are in the HTTP cache, so this
// costs no download. Each goes into its layer's cache (named after the folder in its URL), whichever release
// of this worker happens to be active.
self.addEventListener("message", (event) => {
  if (!event.data || event.data.type !== "cache-engine" || !Array.isArray(event.data.urls)) return;
  event.waitUntil((async () => {
    for (const raw of event.data.urls) {
      const url = new URL(raw, self.registration.scope);
      const name = url.origin === self.location.origin && engineCache(url.href);
      if (!name) continue;
      const cache = await caches.open(name);
      if (!(await cache.match(url.href))) await cache.add(url.href).catch(() => {});
    }
  })());
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (req.mode === "navigate") {  // the page: fresh when online, the cached one when offline
    const home = new URL("./", self.registration.scope).pathname;
    if (url.pathname !== home && url.pathname !== home + "index.html") return;  // robots.txt, the preview image…:
    // opened in a tab they go to the network as usual and are never stored as the offline app page
    event.respondWith(fetch(req).then((res) => {
      if (res.ok) { const copy = res.clone(); caches.open(SHELL_CACHE).then((c) => c.put("./", copy)); }
      return res;
    }).catch(() => caches.match("./")));
    return;
  }
  const layer = engineCache(url.href);
  if (layer) {  // versioned folders never change: the cached copy, else the network
    event.respondWith(caches.open(layer).then((c) => c.match(req, { ignoreSearch: true })).then((hit) => hit || fetch(req)));
    return;
  }
  event.respondWith(caches.open(SHELL_CACHE).then(async (cache) => {
    const hit = await cache.match(req, { ignoreSearch: true });
    const net = fetch(req).then((res) => {
      if (res.ok) cache.put(req, res.clone());
      return res;
    });
    return hit || net;  // the app's small files: cached copy now, refreshed for next time
  }));
});
