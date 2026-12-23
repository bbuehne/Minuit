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
  // the width). Hover only highlights it; a click or tap anywhere but its links
  // opens it in place, and again closes it. Its button, seen only when focused,
  // does the same for the keyboard and screen readers. Only one block is open at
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
    group.querySelector(".ev-more")?.setAttribute("aria-expanded", String(open));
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
      const button = group.querySelector(".ev-more");
      if (button) button.hidden = !expandable;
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
    if (!group) return;
    if (event.target.closest(".ev-more")) { toggleBlock(group); return; }
    if (event.target.closest("a, button, input, select, summary")) return;
    if (String(window.getSelection())) return;  // selecting text to copy, not a toggle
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

  // Said to a screen reader, seen by no one. The page's own warnings are not live regions:
  // they are put back with every update, and would be read out again each time.
  const announceEl = document.getElementById("announce");
  function say(text) {
    if (!announceEl || !text) return;
    // The same words twice are only heard twice if the text differs.
    announceEl.textContent = announceEl.textContent === text ? `${text}\u00a0` : text;
  }

  // Copy path (_issue.html): the button says for a moment how it went. Some browsers don't
  // let a page copy: then the whole path is shown and selected, ready for the person to copy.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy]");
    if (!button) return;
    let done = true;
    try {
      await navigator.clipboard.writeText(button.dataset.copy);
    } catch (err) {  // refused, or a browser without it
      done = false;
    }
    if (!done) {
      const shown = button.closest("li").querySelector("code");
      shown.textContent = button.dataset.copy;
      window.getSelection().selectAllChildren(shown);
    }
    const keys = /Mac/.test(navigator.platform) ? "\u2318C" : "Ctrl+C";
    button.textContent = done ? "Copied" : `Press ${keys}`;
    say(done ? "Path copied" : `The browser did not allow copying. The path is selected: press ${keys}.`);
    setTimeout(() => { button.textContent = "Copy path"; }, done ? 2000 : 8000);
  });

  // Open in Folio (_issue.html, minuit.openfile): the click carries the key the server gave this
  // button. Folio may ask the person first and never says what came of it, so neither does this.
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-open]");
    if (!button || button.dataset.busy) return;  // not .disabled: that drops the keyboard focus
    button.dataset.busy = "1";
    let asked = false;
    let message = "Minuit did not answer. Is it still running?";
    try {
      const response = await fetch(button.dataset.open, {
        method: "POST", headers: { "X-Minuit-Key": button.dataset.keyFor }, redirect: "error",
      });
      const answer = await response.json();
      asked = answer.asked === true;
      message = answer.message || answer.detail || message;
    } catch (err) {  // no answer, or not Minuit's: the message above says so
    }
    button.textContent = asked ? "Asked Folio" : "Not asked";
    const row = button.closest("li");
    let note = row.querySelector("[data-open-note]");
    if (!note) {
      note = document.createElement("p");
      note.dataset.openNote = "";
      note.className = "muted w-full text-xs";
      row.append(note);
    }
    note.textContent = message;
    say(message);
    setTimeout(() => {
      button.textContent = "Open in Folio";
      delete button.dataset.busy;
    }, 2000);
    setTimeout(() => { if (note.textContent === message) note.remove(); }, 15000);
  });

  // Warnings by their words, so that a time or a count in one doesn't make it a new one.
  function warnings() {
    return new Map([...live.querySelectorAll(".alert")].map((el) => {
      const text = el.textContent.replace(/\s+/g, " ").trim();
      return [text.replace(/\d+/g, "#"), text];
    }));
  }

  document.addEventListener("htmx:afterSettle", (event) => {
    if (!live || event.detail?.target !== live) return;
    const projects = live.querySelectorAll("article[data-project]").length;
    say(live.querySelector("[data-summary]")?.dataset.summary
      || (projects ? `${projects} project${projects === 1 ? "" : "s"} shown` : "List updated"));
  });

  // An update replaces everything in #live. Keep what the reader had there: the focused
  // control, sections they opened, and how far they scrolled a wide board or table. A
  // control is known again by its block and address (or words), and its place among equals.
  const CONTROLS = "a, button, summary, input, select, textarea, [tabindex]";
  const SCROLLERS = ".board, .overflow-x-auto";

  function nameOf(el) {
    const block = el.closest("[data-key]")?.dataset.key;
    const project = el.closest("[data-project]")?.dataset.project;
    const what = el.getAttribute("href") ?? (block ? "" : el.textContent.replace(/\d+/g, "#").trim());
    return [el.tagName, block, project, what].join("|");
  }

  function named(selector) {
    const seen = new Map();
    return [...live.querySelectorAll(selector)].map((el) => {
      const name = nameOf(el);
      const n = seen.get(name) || 0;
      seen.set(name, n + 1);
      return [`${name}|${n}`, el];
    });
  }

  function keepPlace() {
    const active = document.activeElement;
    const inside = Boolean(active) && active !== live && live.contains(active);
    const focused = inside ? named(CONTROLS).find(([, el]) => el === active)?.[0] : null;
    const opened = new Map(named("summary").map(([name, el]) => [name, el.parentElement.open]));
    const scrolled = [...live.querySelectorAll(SCROLLERS)].map((el) => el.scrollLeft);
    return {
      sections() {
        for (const [name, el] of named("summary")) {
          if (opened.has(name)) el.parentElement.open = opened.get(name);
        }
        live.querySelectorAll(SCROLLERS).forEach((el, i) => { if (scrolled[i]) el.scrollLeft = scrolled[i]; });
      },
      focus() {
        if (!inside) return;
        let target = named(CONTROLS).find(([name]) => name === focused)?.[1];
        if (!target || target.hidden) {  // gone from the page: stay here rather than start at the top
          target = live;
          live.tabIndex = -1;
        }
        target.focus({ preventScroll: true });
      },
    };
  }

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
    if (offlineEl.hidden) say("PC offline. Showing the last state this device saw.");
    offlineEl.hidden = false;
    setState("offline", "PC offline");
  }

  function hideOffline() {
    if (!offlineEl || offlineEl.hidden) return;
    offlineEl.hidden = true;
    say("The PC is back. Live updates resumed.");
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
    const place = keepPlace();
    const known = warnings();
    live.innerHTML = html;
    place.sections();
    document.dispatchEvent(new CustomEvent("minuit:rerendered"));
    place.focus();
    say([...warnings()].filter(([key]) => !known.has(key)).map(([, text]) => text).slice(0, 3).join(" "));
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
