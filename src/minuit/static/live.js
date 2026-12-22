// Minuit live updates: listen to /api/stream and re-render the page's live
// region from the server whenever something changes. The server renders all
// HTML (and escapes agent-written text); this script only swaps it in.
//
// Behind Cloudflare (docs/design.md, Security and Mobile) the stream can stop
// for three reasons, told apart by probing /healthz:
//   - the PC is asleep or unreachable: Cloudflare answers with its own page
//     (no X-Minuit header) or the network fails. Show "PC offline since" and
//     keep retrying, so updates resume when the PC wakes;
//   - the Cloudflare Access session expired: the probe is redirected to the
//     sign-in page (or refused by Access). Reload so the owner can sign in;
//   - Minuit is up: reconnect.
"use strict";

(function () {
  const live = document.getElementById("live");
  const stateEl = document.getElementById("live-state");
  const lastChangeEl = document.getElementById("last-change");
  const offlineEl = document.getElementById("offline");
  const SEEN_KEY = "minuit.lastSeen";

  // The installable app is optional ([features] pwa). With it off, take away a
  // service worker and offline copies left from when it was on.
  if ("serviceWorker" in navigator && window.isSecureContext) {
    if (document.documentElement.dataset.pwa === "1") {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    } else {
      // Ask for an update rather than unregistering here: the server now answers
      // /sw.js with sw-retire.js, which takes over from the old worker, deletes
      // its caches and unregisters. Unregistering from the page would leave the
      // old worker controlling it, still saving pages after we cleared them.
      navigator.serviceWorker.getRegistrations()
        .then((regs) => Promise.all(regs.map((r) => r.update().catch(() => r.unregister()))))
        .catch(() => {});
      if (window.caches && !navigator.serviceWorker.controller) {
        caches.keys()
          .then((keys) => Promise.all(keys.filter((k) => k.startsWith("minuit-")).map((k) => caches.delete(k))))
          .catch(() => {});
      }
    }
  }

  // Today's change times read "5 min ago" (feedview.time_label). Keep them true
  // while the page sits open. A page left open past midnight keeps its day
  // headings until the next change re-renders it.
  function refreshRelativeTimes() {
    for (const el of document.querySelectorAll("time[data-rel]")) {
      const seconds = (Date.now() - Date.parse(el.dateTime)) / 1000;
      if (Number.isNaN(seconds) || seconds < 0) continue;
      if (seconds < 60) el.textContent = "just now";
      else if (seconds < 3600) el.textContent = `${Math.floor(seconds / 60)} min ago`;
      else el.textContent = `${Math.floor(seconds / 3600)} h ago`;
    }
  }
  setInterval(refreshRelativeTimes, 60000);

  // Change-list blocks (feedview, the event_feed macro) have a bounded height:
  // two-line titles and details, newest three changes. A block that hides
  // something is .expandable (measured here, since what is cut off depends on
  // the width). Hover only highlights it; a click or tap anywhere but its links,
  // or Enter, opens it in place, and again closes it. Only one block is open at
  // a time (the owner's rule), and it stays open when the page re-renders on a
  // change: it is found again by its key (project, issue, oldest event), or by
  // its issue if that block has changed shape.
  let openKey = null;
  let openIssue = null;

  function hidesSomething(group) {
    if (group.querySelector(".ev-earlier")) return true;
    for (const el of group.querySelectorAll(".ev-detail, .ev-title")) {
      if (el.scrollHeight > el.clientHeight + 1) return true;
    }
    return false;
  }

  function setOpen(group, open) {
    group.classList.toggle("open", open);
    group.setAttribute("aria-expanded", String(open));
  }

  function refreshBlocks() {
    let reopened = false;
    for (const group of document.querySelectorAll(".ev-group")) {
      if (!reopened && openKey && group.dataset.key === openKey) {
        setOpen(group, true);
        reopened = true;
      }
    }
    if (!reopened && openIssue) {
      const group = document.querySelector(`.ev-group[data-issue="${CSS.escape(openIssue)}"]`);
      if (group) { setOpen(group, true); openKey = group.dataset.key; reopened = true; }
    }
    if (!reopened) openKey = openIssue = null;
    for (const group of document.querySelectorAll(".ev-group")) {
      const expandable = group.classList.contains("open") || hidesSomething(group);
      group.classList.toggle("expandable", expandable);
      if (expandable) {
        group.tabIndex = 0;
        if (!group.hasAttribute("aria-expanded")) group.setAttribute("aria-expanded", "false");
      } else {
        group.removeAttribute("tabindex");
        group.removeAttribute("aria-expanded");
      }
    }
  }

  function toggleBlock(group) {
    const open = !group.classList.contains("open");
    for (const other of document.querySelectorAll(".ev-group.open")) {
      if (other !== group) setOpen(other, false);
    }
    setOpen(group, open);
    openKey = open ? group.dataset.key : null;
    openIssue = open ? group.dataset.issue : null;
    if (!open) refreshBlocks();  // closed again: re-measure what it hides
  }

  document.addEventListener("click", (event) => {
    const group = event.target.closest(".ev-group.expandable");
    if (!group || event.target.closest("a, button, input, select, summary")) return;
    if (String(window.getSelection())) return;  // selecting text to copy, not a toggle
    toggleBlock(group);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const group = event.target;
    if (!(group instanceof HTMLElement) || !group.matches(".ev-group.expandable")) return;
    event.preventDefault();
    toggleBlock(group);
  });

  refreshBlocks();
  document.addEventListener("minuit:rerendered", refreshBlocks);
  document.addEventListener("htmx:afterSettle", refreshBlocks);
  let resizeTimer;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(refreshBlocks, 150);
  });

  // Raw `bd show` output: fetched only when its panel is opened.
  const raw = document.getElementById("raw");
  if (raw) {
    raw.addEventListener("toggle", async () => {
      if (!raw.open || raw.dataset.loaded) return;
      const pre = raw.querySelector("pre");
      try {
        const response = await fetch(raw.dataset.src, { credentials: "same-origin" });
        const body = await response.text();
        pre.textContent = response.ok ? JSON.stringify(JSON.parse(body), null, 2) : `Failed: ${body}`;
        raw.dataset.loaded = "1";
      } catch (err) {
        pre.textContent = `Failed: ${err}`;
      }
    });
  }

  if (!live || !stateEl) return;

  let pending = null;
  let source = null;
  let opened = false;
  let retryDelay = 2000;
  let retryTimer = null;
  // Updates of the page itself, numbered as they are asked for. `shown` is the newest one on
  // the page: an answer older than that is dropped, so it never replaces newer data.
  const FIRST_RETRY = 2000;
  const REQUEST_LIMIT = 30000;  // a request that hangs must not count as "retrying"
  let asked = 0;
  let shown = 0;
  let updateDelay = FIRST_RETRY;
  let updateRetry = null;

  function setState(state, text) {
    stateEl.dataset.state = state;
    stateEl.textContent = text;
  }

  function markSeen() {
    try { localStorage.setItem(SEEN_KEY, new Date().toISOString()); } catch (err) { /* private mode */ }
  }

  function showOffline() {
    if (!offlineEl) return;
    let since = null;
    try { since = localStorage.getItem(SEEN_KEY); } catch (err) { /* private mode */ }
    offlineEl.querySelector("[data-since]").textContent = since ? new Date(since).toLocaleString() : "unknown";
    offlineEl.hidden = false;
    setState("offline", "PC offline");
  }

  function hideOffline() {
    if (offlineEl) offlineEl.hidden = true;
  }

  // "up", "offline" or "signin".
  async function probe() {
    try {
      const r = await fetch("/healthz", { cache: "no-store", redirect: "manual", credentials: "same-origin" });
      if (r.type === "opaqueredirect") return "signin";
      if (r.headers.get("x-minuit") === "1") return r.ok ? "up" : "offline";
      // Not Minuit's answer: Access refusing an expired session, or Cloudflare's error page.
      return r.status === 401 || r.status === 403 ? "signin" : "offline";
    } catch (err) {
      return "offline";
    }
  }

  function partialUrl() {
    const url = new URL(window.location.href);
    url.searchParams.set("partial", "1");
    return url.toString();
  }

  async function rerender() {
    pending = null;
    clearTimeout(updateRetry);
    updateRetry = null;
    const mine = ++asked;
    const url = partialUrl();
    const limit = new AbortController();
    const timer = setTimeout(() => limit.abort(), REQUEST_LIMIT);
    let response, html;
    try {
      response = await fetch(url, { credentials: "same-origin", signal: limit.signal });
      html = await response.text();
    } catch (err) {
      // The browser also reports a redirect to a sign-in page on another site as a failure
      // (access.py, PROTECTION). Trying again would never help then: reload to sign in.
      if (await probe() === "signin") { window.location.reload(); return; }
      updateFailed(mine);
      return;
    } finally {
      clearTimeout(timer);
    }
    if (mine < shown) return;  // a newer answer is on the page already
    // A redirect goes to a sign-in page (an expired Cloudflare Access session): reload to sign in.
    if (response.redirected) { window.location.reload(); return; }
    if (response.headers.get("x-minuit") !== "1") {
      showOffline();  // Cloudflare's page while the PC sleeps; keep what is shown
      updateFailed(mine, "PC offline");
      return;
    }
    if (live.dataset.waits !== undefined) {
      // The project had no data when this page opened (loading.html). Once it has, the
      // page that belongs here is another one: open it.
      if (response.status !== 503) { window.location.reload(); return; }
    } else if (response.status >= 500) {
      updateFailed(mine);
      return;
    } else if (!response.ok || !(response.headers.get("content-type") || "").startsWith("text/html")) {
      // Refused, gone, or not a page: reload rather than swap junk in.
      window.location.reload();
      return;
    }
    if (partialUrl() !== url) {
      scheduleRerender();  // a filter changed meanwhile: this answers the old question
      return;
    }
    shown = mine;
    live.innerHTML = html;
    document.dispatchEvent(new CustomEvent("minuit:rerendered"));
    if (mine === asked) updateWorked();
  }

  // Try again by itself, waiting longer each time. Only the newest request speaks for the
  // page: when an older one fails, a newer one is already on its way.
  function updateFailed(mine, offline) {
    if (mine !== asked) return;
    setState(offline ? "offline" : "error", offline || "update failed; retrying");
    updateRetry = setTimeout(rerender, updateDelay);
    updateDelay = Math.min(updateDelay * 2, 60000);
  }

  function updateWorked() {
    updateDelay = FIRST_RETRY;
    if (stateEl.dataset.state !== "error" && stateEl.dataset.state !== "offline") return;
    hideOffline();
    const connected = source && source.readyState === EventSource.OPEN;
    setState(connected ? "live" : "reconnecting", connected ? "connected" : "reconnecting");
  }

  function scheduleRerender() {
    // Several messages often arrive together; render once.
    if (pending === null) pending = setTimeout(rerender, 150);
  }

  function seen() {
    markSeen();
    hideOffline();
  }

  async function onError() {
    setState("reconnecting", "reconnecting");
    const state = await probe();
    if (state === "signin") { window.location.reload(); return; }
    if (state === "offline") showOffline();
    // EventSource retries a dropped connection by itself, but gives up for good
    // after an error status (Cloudflare's 530). Then reconnect here, backing off.
    if (source.readyState === EventSource.CLOSED && retryTimer === null) {
      retryTimer = setTimeout(() => { retryTimer = null; connect(); }, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 60000);
    }
  }

  function connect() {
    if (source) source.close();
    source = new EventSource("/api/stream");
    source.addEventListener("open", () => {
      retryDelay = 2000;
      setState("live", "connected");
      seen();
      // After a reconnect the page may have missed changes: refresh it once.
      if (opened) scheduleRerender();
      opened = true;
    });
    source.addEventListener("error", onError);
    source.addEventListener("status", () => { seen(); scheduleRerender(); });
    source.addEventListener("events", () => {
      seen();
      lastChangeEl.textContent = new Date().toLocaleTimeString();
      scheduleRerender();
    });
    // A check found nothing new: only its time changes, so the page is not asked for again.
    source.addEventListener("checked", (event) => {
      seen();
      const { project, at } = JSON.parse(event.data);
      for (const el of document.querySelectorAll("time[data-checked]")) {
        if (el.dataset.checked === project) el.dateTime = at;
      }
      refreshRelativeTimes();
    });
    source.addEventListener("waiting", () => { seen(); scheduleRerender(); });
    source.addEventListener("resync", () => window.location.reload());
  }

  connect();
})();
