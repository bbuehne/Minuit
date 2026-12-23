// How static/live.js keeps the page up to date (minuit-5u7), run by test_live_js.py with Node.
// The page, the clock and the network are stand-ins, so each order of events can be played out.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SCRIPT = readFileSync(new URL("../src/minuit/static/live.js", import.meta.url), "utf-8");

// A control, section, scrolled box or warning inside #live.
function part(tagName, { href = null, text = "", key, open: isOpen = false, ...extra } = {}) {
  return { tagName, textContent: text, hidden: false, scrollLeft: 0, parentElement: { open: isOpen },
    getAttribute: (name) => name === "href" ? href : null,
    closest: (q) => q === "[data-key]" && key ? { dataset: { key } } : null,
    focus() { this.focusedOn = true; }, ...extra };
}

function open({ waits = false, times = [], parts = {}, active = null, clipboard = null } = {}) {
  let now = 0, nextId = 1;
  const timers = new Map();
  const requests = [], clicks = [];
  const element = (extra = {}) => ({ dataset: {}, textContent: "", innerHTML: "", hidden: true,
    querySelector: () => element(), addEventListener() {}, ...extra });
  const els = { live: element({ innerHTML: "first" }), "live-state": element(), "last-change": element(),
    offline: element(), announce: element() };
  if (waits) els.live.dataset.waits = "";
  // What is inside #live: parts[html] says which controls and warnings that HTML holds.
  const inside = (q) => (parts[els.live.innerHTML] ?? []).filter((el) =>
    q === ".alert" ? el.alert : q === "summary" ? el.tagName === "SUMMARY"
      : q.startsWith("a, button") ? !el.alert && !el.scroller : q.startsWith(".board") ? el.scroller : false);
  els.live.querySelectorAll = inside;
  els.live.querySelector = () => null;
  els.live.contains = () => true;
  els.live.focus = () => { page.focused = els.live; };
  const location = { href: "http://minuit.test/", reloads: 0, reload() { this.reloads++; } };
  class EventSource {
    static OPEN = 1; static CLOSED = 2;
    readyState = 1; on = {};
    constructor() { EventSource.last = this; }
    addEventListener(kind, fn) { this.on[kind] = fn; }
    close() { this.readyState = 2; }
  }
  const setTimeout = (fn, ms) => { timers.set(nextId, { at: now + ms, fn }); return nextId++; };
  const clearTimeout = (id) => timers.delete(id);
  const context = vm.createContext({
    document: { activeElement: active, getElementById: (id) => els[id] ?? null, createElement: () => element({ remove() { this.removed = true; } }), querySelectorAll: (q) => q.startsWith("time[") ? times : [], querySelector: () => null,
      addEventListener(kind, fn) { if (kind === "click") clicks.push(fn); }, dispatchEvent() {}, documentElement: { dataset: {} } },
    window: { location, getSelection: () => ({ selectAllChildren: (el) => { page.selected = el.textContent; } }), addEventListener() {}, isSecureContext: false },
    navigator: { clipboard }, localStorage: { getItem: () => null, setItem() {} },
    CustomEvent: class {}, EventSource, URL, AbortController, setTimeout, clearTimeout, setInterval() {}, Date,
    fetch: (url, options) => url === "/healthz" ? Promise.resolve(page.signedOut ? { type: "opaqueredirect" }
      : { type: "basic", ok: true, status: 200, headers: new Map([["x-minuit", "1"]]) })
      : new Promise((resolve, reject) => {
      requests.push({ url, options, resolve, reject });
      options.signal?.addEventListener("abort", () => reject(new Error("aborted")));
    }),
  });
  vm.runInContext(SCRIPT, context);
  const settle = async () => { for (let i = 0; i < 10; i++) await null; };
  const page = {
    els, location, requests, settle, stream: EventSource.last,
    get state() { return els["live-state"].textContent; },
    async pass(ms) {
      const end = now + ms;
      for (;;) {
        const due = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!due) break;
        timers.delete(due[0]);
        now = due[1].at;
        due[1].fn();
        await settle();
      }
      now = end;
    },
    async click(target) { for (const fn of clicks) fn({ target }); await settle(); },
    async change() { page.stream.on.status(); await page.pass(150); return requests.at(-1); },
    async answer(request, body, { status = 200, minuit = true, redirected = false } = {}) {
      const headers = new Map([["content-type", "text/html"], ...(minuit ? [["x-minuit", "1"]] : [])]);
      request.resolve({ ok: status < 400, status, redirected, headers, text: async () => body });
      await settle();
    },
  };
  page.stream.on.open();
  return page;
}

test("a change is shown", async () => {
  const p = open();
  await p.answer(await p.change(), "second");
  assert.equal(p.els.live.innerHTML, "second");
  assert.equal(p.state, "connected");
});

test("a failed update is tried again without another change, and the state recovers", async () => {
  const p = open();
  (await p.change()).reject(new Error("network"));
  await p.settle();
  assert.equal(p.state, "update failed; retrying");
  await p.pass(2000);
  assert.equal(p.requests.length, 2);
  await p.answer(p.requests[1], "", { status: 500 });
  await p.pass(3900);
  assert.equal(p.requests.length, 2);  // it waits longer each time
  await p.pass(100);
  assert.equal(p.requests.length, 3);
  await p.answer(p.requests[2], "second");
  assert.equal(p.els.live.innerHTML, "second");
  assert.equal(p.state, "connected");
  await p.pass(300000);
  assert.equal(p.requests.length, 3);  // and then it stops
  assert.equal(p.location.reloads, 0);
});

test("a request that hangs counts as failed", async () => {
  const p = open();
  await p.change();
  await p.pass(30000);
  assert.equal(p.state, "update failed; retrying");
  await p.pass(2000);
  assert.equal(p.requests.length, 2);
});

test("an older answer never replaces a newer one", async () => {
  const p = open();
  const older = await p.change(), newer = await p.change();
  await p.answer(newer, "newer");
  await p.answer(older, "older");
  assert.equal(p.els.live.innerHTML, "newer");
});

test("answers that arrive in order are all shown, so a busy page keeps moving", async () => {
  const p = open();
  const one = await p.change(), two = await p.change();
  await p.answer(one, "one");
  assert.equal(p.els.live.innerHTML, "one");
  await p.answer(two, "two");
  assert.equal(p.els.live.innerHTML, "two");
});

test("an older failure says nothing about the page", async () => {
  const p = open();
  const older = await p.change(), newer = await p.change();
  older.reject(new Error("network"));
  await p.settle();
  assert.equal(p.state, "connected");
  await p.answer(newer, "newer");
  await p.pass(300000);
  assert.equal(p.requests.length, 2);
});

test("an answer to a filter that has changed since is asked again", async () => {
  const p = open();
  const request = await p.change();
  p.location.href = "http://minuit.test/?q=new";
  await p.answer(request, "old filter");
  assert.equal(p.els.live.innerHTML, "first");
  await p.pass(150);
  assert.match(p.requests[1].url, /q=new/);
  await p.answer(p.requests[1], "new filter");
  assert.equal(p.els.live.innerHTML, "new filter");
});

test("Cloudflare's error page means offline, and is tried again", async () => {
  const p = open();
  await p.answer(await p.change(), "530", { status: 530, minuit: false });
  assert.equal(p.state, "PC offline");
  assert.equal(p.els.live.innerHTML, "first");
  await p.pass(2000);
  await p.answer(p.requests[1], "back");
  assert.equal(p.els.live.innerHTML, "back");
  assert.equal(p.state, "connected");
  assert.equal(p.els.offline.hidden, true);
});

test("a sign-in page or a page that is gone reloads", async () => {
  for (const options of [{ redirected: true, minuit: false }, { status: 404 }]) {
    const p = open();
    await p.answer(await p.change(), "x", options);
    assert.equal(p.location.reloads, 1);
    assert.equal(p.els.live.innerHTML, "first");
  }
});

test("an update that fails because the sign-in expired reloads", async () => {
  const p = open();
  p.signedOut = true;
  (await p.change()).reject(new Error("blocked redirect"));
  await p.settle();
  assert.equal(p.location.reloads, 1);
});

test("a page waiting for its project shows why, and opens the real page once there is data", async () => {
  const p = open({ waits: true });
  await p.answer(await p.change(), "still loading", { status: 503 });
  assert.equal(p.els.live.innerHTML, "still loading");
  assert.equal(p.location.reloads, 0);
  await p.answer(await p.change(), "the board");
  assert.equal(p.location.reloads, 1);
});

test("a check that found nothing new only moves that project's time", async () => {
  const old = new Date(Date.now() - 600000).toISOString();
  const time = (checked) => ({ dataset: { checked }, dateTime: old, textContent: "10 min ago" });
  const times = [time("a"), time("b")];
  const p = open({ times });
  const asked = p.requests.length;
  p.stream.on.checked({ data: JSON.stringify({ project: "a", at: new Date().toISOString() }) });
  await p.pass(1000);
  assert.deepEqual(times.map((t) => t.textContent), ["just now", "10 min ago"]);
  assert.equal(p.requests.length, asked);
});

test("an update keeps the keyboard focus, opened sections and sideways scroll", async () => {
  const was = part("A", { href: "/p/a/issues/a-1" });
  const again = part("A", { href: "/p/a/issues/a-1" }), other = part("A", { href: "/p/a/issues/a-2" });
  const section = part("SUMMARY", { text: "Closed (4)" }), board = part("DIV", { scroller: true });
  const p = open({ active: was, parts: {
    first: [was, part("SUMMARY", { text: "Closed (3)", open: true }), part("DIV", { scroller: true, scrollLeft: 240 })],
    second: [other, again, section, board] } });
  await p.answer(await p.change(), "second");
  assert.equal(again.focusedOn, true);
  assert.equal(other.focusedOn, undefined);
  assert.equal(section.parentElement.open, true);
  assert.equal(board.scrollLeft, 240);
});

test("when the focused control is gone, focus stays in the updated part of the page", async () => {
  const was = part("A", { href: "/p/a/issues/a-1" });
  const p = open({ active: was, parts: { first: [was], second: [] } });
  await p.answer(await p.change(), "second");
  assert.equal(p.focused, p.els.live);
  assert.equal(p.els.live.tabIndex, -1);
});

test("an update leaves the focus alone when it was elsewhere", async () => {
  const p = open({ parts: { second: [part("A", { href: "/" })] } });
  await p.answer(await p.change(), "second");
  assert.equal(p.focused, undefined);
});

test("a screen reader hears a new warning once, and nothing for one it has heard", async () => {
  const old = (text) => part("P", { alert: true, text });
  const p = open({ parts: { first: [old("a: quiet 5 min")], second: [old("a: quiet 6 min")],
    third: [old("a: quiet 7 min"), old("b: bd failed")], fourth: [old("a: quiet 8 min"), old("b: bd failed")] } });
  await p.answer(await p.change(), "second");
  assert.equal(p.els.announce.textContent, "");
  await p.answer(await p.change(), "third");
  assert.equal(p.els.announce.textContent, "b: bd failed");
  p.els.announce.textContent = "";
  await p.answer(await p.change(), "fourth");
  assert.equal(p.els.announce.textContent, "");
});

test("a screen reader hears that the PC went offline and came back, once each", async () => {
  const p = open();
  await p.answer(await p.change(), "530", { status: 530, minuit: false });
  assert.match(p.els.announce.textContent, /^PC offline/);
  p.els.announce.textContent = "";
  await p.pass(2000);
  await p.answer(p.requests[1], "530", { status: 530, minuit: false });
  assert.equal(p.els.announce.textContent, "");
  await p.pass(4000);
  await p.answer(p.requests[2], "back");
  assert.match(p.els.announce.textContent, /back/);
});

test("Copy path copies the whole path, says so, and goes back to its words", async () => {
  const copied = [];
  const code = { textContent: "docs/a.md" };
  const button = { dataset: { copy: "C:\\repo\\docs\\a.md" }, textContent: "Copy path",
    closest: (q) => q === "[data-copy]" ? button : q === "li" ? { querySelector: () => code } : null };
  const p = open({ clipboard: { writeText: async (text) => { copied.push(text); } } });
  await p.click(button);
  assert.deepEqual(copied, ["C:\\repo\\docs\\a.md"]);
  assert.equal(button.textContent, "Copied");
  assert.equal(p.els.announce.textContent, "Path copied");
  await p.pass(2000);
  assert.equal(button.textContent, "Copy path");

  const refused = open();  // a browser that won't: never claim it worked, and leave a way
  assert.equal(code.textContent, "docs/a.md");
  await refused.click(button);
  assert.equal(button.textContent, "Press Ctrl+C");
  assert.equal(refused.selected, "C:\\repo\\docs\\a.md");
});

test("Open in Folio sends its key once, and says what Minuit answered, never that a file opened", async () => {
  const notes = [];
  const row = { querySelector: () => notes.find((n) => !n.removed) ?? null, append: (n) => notes.push(n) };
  const button = { dataset: { open: "/p/a/open-in-folio?name=a.md", keyFor: "k1" }, textContent: "Open in Folio",
    closest: (q) => q === "[data-open]" ? button : q === "li" ? row : null };
  const p = open();
  await p.click(button);
  await p.click(button);  // a second click while the first is on its way
  assert.equal(p.requests.length, 1);
  assert.equal(p.requests[0].url, "/p/a/open-in-folio?name=a.md");
  assert.equal(p.requests[0].options.method, "POST");
  assert.equal(p.requests[0].options.headers["X-Minuit-Key"], "k1");
  p.requests[0].resolve({ json: async () => ({ asked: true, message: "Asked." }) });
  await p.settle();
  assert.equal(button.textContent, "Asked Folio");
  assert.equal(notes[0].textContent, "Asked.");
  assert.equal(p.els.announce.textContent, "Asked.");
  await p.pass(2000);
  assert.equal(button.textContent, "Open in Folio");

  await p.click(button);
  p.requests[1].resolve({ json: async () => ({ detail: "Reload it." }) });  // refused by Minuit
  await p.settle();
  assert.equal(button.textContent, "Not asked");
  assert.equal(notes[0].textContent, "Reload it.");
  await p.pass(2000);

  await p.click(button);
  p.requests[2].reject(new Error("network"));
  await p.settle();
  assert.equal(button.textContent, "Not asked");
  assert.match(notes[0].textContent, /did not answer/);
  await p.pass(15000);
  assert.equal(notes[0].removed, true);
});
