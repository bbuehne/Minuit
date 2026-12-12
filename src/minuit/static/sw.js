// Minuit service worker: keeps the last state this device saw, for when the PC
// is unreachable (docs/design.md, Mobile).
//
// Network first. A response counts as Minuit's only when it carries the
// X-Minuit marker header: while the PC sleeps Cloudflare still answers, with
// its own error page (a 530), and that must be treated as offline, not shown.
// Redirects pass through untouched so an expired Cloudflare Access session
// reaches its sign-in page.
"use strict";

const CACHE = "minuit-v2";  // v2: static URLs carry ?v=<hash>
const SHELL = [
  "/",
  "/static/app.css",
  "/static/live.js",
  "/static/vendor/htmx.min.js",
  "/static/icons/icon-192.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) if (key !== CACHE) await caches.delete(key);
    await self.clients.claim();
  })());
});

function cacheable(url, request) {
  if (url.pathname.startsWith("/static/")) return true;
  // Full pages only; fragments (?partial=1) are re-fetched live and never cached.
  return request.mode === "navigate" && !url.searchParams.has("partial");
}

async function fallback(request) {
  const cache = await caches.open(CACHE);
  // Static URLs carry ?v=<hash>; offline, any cached version of the file will do.
  const hit = await cache.match(request) || await cache.match(request, { ignoreSearch: true })
    || (request.mode === "navigate" ? await cache.match("/") : undefined);
  return hit || new Response("Minuit is offline and this page was never opened on this device.",
    { status: 503, headers: { "content-type": "text/plain; charset=utf-8" } });
}

async function networkFirst(request, url) {
  let response;
  try {
    response = await fetch(request);
  } catch (err) {
    return fallback(request);
  }
  if (response.type === "opaqueredirect" || response.redirected) return response;  // Access sign-in
  if (response.headers.get("x-minuit") !== "1") return fallback(request);  // Cloudflare's page, not Minuit's
  if (response.ok && cacheable(url, request)) {
    const copy = response.clone();
    caches.open(CACHE).then(async (cache) => {
      // One copy per static file: drop older versions (other ?v=) before keeping this one.
      if (url.pathname.startsWith("/static/")) {
        for (const old of await cache.keys(request, { ignoreSearch: true })) await cache.delete(old);
      }
      await cache.put(request, copy);
    });
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  // The live stream, JSON and the health probe always go to the network as is.
  if (url.pathname.startsWith("/api/") || url.pathname === "/healthz" || url.pathname === "/sw.js") return;
  if (!cacheable(url, request)) return;  // fragments and the rest go straight to the network
  event.respondWith(networkFirst(request, url));
});
