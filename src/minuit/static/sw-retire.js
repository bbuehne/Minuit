// Served as /sw.js when the installable app is off ([features] pwa in
// config.toml; docs/design.md, Mobile). A device that installed Minuit while it
// was on still runs the old service worker and keeps copies of the pages it saw.
// The browser checks /sw.js for an update on each visit and installs this one,
// which deletes those copies, unregisters itself and reloads open pages, so
// they come from the network again. It never caches anything.
"use strict";

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith("minuit-")) await caches.delete(key);
    }
    await self.registration.unregister();
    for (const client of await self.clients.matchAll({ type: "window" })) {
      client.navigate(client.url).catch(() => {});
    }
  })());
});
