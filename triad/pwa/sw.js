// Tags: server, cli
// Links: triad/pwa/index.html, triad/pwa/manifest.json
// Queries: "how does the Triad PWA cache app shell assets and bypass auth JSON routes"

const CACHE_NAME = "triad-pwa-v1";
const SHELL_ASSETS = [
  "/app",
  "/app/app.css",
  "/app/app.js",
  "/manifest.webmanifest",
  "/app/icons/icon.svg",
  "/app/icons/icon-192.png",
  "/app/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== CACHE_NAME)
            .map((oldKey) => caches.delete(oldKey))
        )
      )
      .then(() => self.clients.claim())
  );
});

function isShellUrl(pathname) {
  return SHELL_ASSETS.includes(pathname) || pathname === "/app/" || pathname === "/app/index.html";
}

function cacheIfOk(request, response) {
  if (!response || !response.ok) {
    return;
  }
  const copy = response.clone();
  void caches
    .open(CACHE_NAME)
    .then((cache) => cache.put(request, copy))
    .catch(() => {});
}

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") {
    return;
  }
  const reqUrl = new URL(event.request.url);
  if (reqUrl.origin !== self.location.origin || !isShellUrl(reqUrl.pathname)) {
    return;
  }
  // Network-first ensures upgrades reach clients immediately while preserving offline cache fallback.
  event.respondWith(
    fetch(event.request)
      .then((networkResp) => {
        cacheIfOk(event.request, networkResp);
        return networkResp;
      })
      .catch(() => caches.match(event.request))
  );
});
