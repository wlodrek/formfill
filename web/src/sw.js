// FormFill service worker: after the first visit the app opens and works without a connection.
// It caches the app's own files only (page, scripts, translations, engine). A person's PDF never passes through
// here: the page reads it from disk and hands it straight to the engine worker. web/build.py fills the lists.
"use strict";
const VERSION = "__VERSION__";
const ENGINE = "__ENGINE__";
const SHELL = [/*__SHELL__*/];
const ENGINE_FILES = [/*__ENGINE_FILES__*/];
const CACHE = "formfill-" + VERSION;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) if (key.startsWith("formfill-") && key !== CACHE) await caches.delete(key);
    await self.clients.claim();
  })());
});

// The page asks once its engine is running: by then every engine file is in the HTTP cache, so this costs no download.
self.addEventListener("message", (event) => {
  if (!event.data || event.data.type !== "cache-engine") return;
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    for (const name of ENGINE_FILES) {
      const url = new URL(ENGINE + name, self.registration.scope).href;
      if (!(await cache.match(url))) await cache.add(url).catch(() => {});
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
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then((c) => c.put("./", copy)); }
      return res;
    }).catch(() => caches.match("./")));
    return;
  }
  const engine = url.pathname.includes("/engine/");
  event.respondWith(caches.open(CACHE).then(async (cache) => {
    const hit = await cache.match(req, { ignoreSearch: true });
    if (hit && engine) return hit;  // versioned folder: never changes
    const net = fetch(req).then((res) => {
      if (res.ok && !engine) cache.put(req, res.clone());
      return res;
    });
    return hit || net;  // the app's small files: cached copy now, refreshed for next time
  }));
});
