// The stand-in page for the script tests (engine.test.mjs): the project's app.js, nav.js and live.js, loaded read only
// into one node vm context with a stand-in document, location, history, fetch and a fake clock. Not a browser: the
// merge, focus, scroll and history on a real page are for the browser check. No package: node's own vm, URL, Response.
import { readFileSync } from "node:fs";
import vm from "node:vm";
import assert from "node:assert/strict";

const DIR = new URL("../static/leads/", import.meta.url);  // this folder sits beside static/
const SOURCES = ["app.js", "nav.js", "live.js"].map((name) => [name, readFileSync(new URL(name, DIR), "utf8")]);
export const SITE = "https://lw.test";
export const flush = () => new Promise((done) => setImmediate(done));
// Objects made inside the vm have its prototypes, so they are compared as JSON.
export const same = (a, b, message) => assert.deepEqual(JSON.parse(JSON.stringify(a)), JSON.parse(JSON.stringify(b)), message);

// ponytail: selectors are matched by exact string from per-case maps; a real matcher only if the stand-ins grow.
export function el({ tag = "DIV", attrs = {}, classes = [], matches = [], closest = {}, q = {}, qa = {}, ...props } = {}) {
  const attributes = new Map(Object.entries(attrs)), names = new Set(classes), listeners = {};
  return {
    tagName: tag, dataset: {}, textContent: "", children: [], listeners,
    classList: {
      add: (...n) => n.forEach((c) => names.add(c)), remove: (...n) => n.forEach((c) => names.delete(c)),
      contains: (c) => names.has(c), toggle: (c, on) => ((on ?? !names.has(c)) ? names.add(c) : names.delete(c)),
      [Symbol.iterator]: () => names.values(),
    },
    getAttribute: (n) => (attributes.has(n) ? attributes.get(n) : null),
    setAttribute: (n, v) => attributes.set(n, String(v)),
    hasAttribute: (n) => attributes.has(n),
    removeAttribute: (n) => attributes.delete(n),
    toggleAttribute: (n, on) => (on ? attributes.set(n, "") : attributes.delete(n)),
    matches: (sel) => matches.includes(sel),
    closest: (sel) => closest[sel] ?? null,
    querySelector: (sel) => (typeof q[sel] === "function" ? q[sel]() : q[sel]) ?? null,
    querySelectorAll: (sel) => (typeof qa[sel] === "function" ? qa[sel]() : qa[sel]) ?? [],
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter((f) => f !== fn); },
    appendChild(child) { this.children.push(child); return child; },
    insertBefore(child) { this.children.push(child); return child; },
    append(...parts) { this.textContent += parts.map((p) => (typeof p === "string" ? p : p.textContent)).join(""); },
    remove() {}, focus() {}, scrollIntoView() {},
    replaceChildren(...kids) { this.children = kids; },
    ...props,
  };
}

// A form as FormData sees it: its controls, without the switched-off ones (as in a browser).
export class FakeFormData {
  constructor(form) { this.list = form ? form.controls.filter((c) => !c.disabled).map((c) => [c.name, c.value]) : []; }
  append(name, value) { this.list.push([name, String(value)]); }
  [Symbol.iterator]() { return this.list[Symbol.iterator](); }
}

export function boot({ select = {}, selectAll = {}, mainProps = {} } = {}) {
  const clock = { now: 1_000_000, timers: [], seq: 0 };
  const add = (fn, ms, repeat) => { const id = ++clock.seq; clock.timers.push({ id, fn, at: clock.now + ms, ms, repeat }); return id; };
  const clear = (id) => { clock.timers = clock.timers.filter((t) => t.id !== id); };
  const advance = (ms) => {
    const end = clock.now + ms;
    for (let due; (due = clock.timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0]);) {
      clock.now = due.at;
      if (due.repeat) due.at += due.ms; else clear(due.id);
      due.fn();
    }
    clock.now = end;
  };
  const fetched = [], assigned = [], pushed = [], listeners = [];
  const loc = {
    set(url) { const u = new URL(url, SITE + "/"); Object.assign(this, { href: u.href, origin: u.origin, pathname: u.pathname, search: u.search, hash: u.hash, protocol: u.protocol }); },
    assign: (url) => assigned.push(String(url)), reload() { assigned.push("reload"); },
  };
  loc.set("/types/1/?tab=all");
  const history = {
    state: null, scrollRestoration: "auto",
    replaceState(state, title, url) { this.state = state; if (url) loc.set(url); },
    pushState(state, title, url) { this.state = state; loc.set(url); pushed.push(String(url)); },
    go() {},
  };
  const msgs = el({ classes: ["msgs"], qa: { ".live-line": [] } });
  const main = el({ tag: "MAIN", q: { ".msgs": msgs }, qa: { "input, textarea": [] }, ...mainProps });
  main.contains = () => true;
  const map = { main, "main .msgs": msgs, ".foot [data-who]": el({ attrs: { "data-who": "1" } }), ...select };  // drawn for account 1
  const listen = (target) => (type, fn, opts) => listeners.push({ target, type, fn, capture: opts === true || !!(opts && opts.capture) });
  const document = {
    visibilityState: "visible", activeElement: null, title: "",
    documentElement: el(), body: el(),
    querySelector: (sel) => (typeof map[sel] === "function" ? map[sel]() : map[sel]) ?? null,
    querySelectorAll: (sel) => (typeof selectAll[sel] === "function" ? selectAll[sel]() : selectAll[sel]) ?? [],
    createElement: (tag) => el({ tag: tag.toUpperCase() }),
    getElementById: () => null,
    addEventListener: listen("document"),
  };
  const context = {
    document, location: loc, history, URL, URLSearchParams, Response, AbortController, JSON, console,
    FormData: FakeFormData, DOMParser: class {}, Event: class { constructor(type) { this.type = type; } },
    sessionStorage: { getItem: () => "", setItem() {} },
    Date: { now: () => clock.now },
    setTimeout: (fn, ms) => add(fn, ms, false), clearTimeout: clear,
    setInterval: (fn, ms) => add(fn, ms, true), clearInterval: clear,
    confirm: () => true, scrollTo() {}, scrollY: 0, getSelection: () => null,
    addEventListener: listen("window"),
    fetch(url, options = {}) {
      let answer;
      const promise = new Promise((done) => { answer = done; });
      fetched.push({ url: String(url), options, answer });
      return promise;
    },
  };
  context.window = context;
  vm.createContext(context);
  for (const [name, source] of SOURCES) vm.runInContext(source, context, { filename: name });
  const fire = (type, event, target = "document") => {
    for (const capture of [true, false]) {
      for (const l of listeners.filter((x) => x.type === type && x.target === target && x.capture === capture)) l.fn(event);
    }
  };
  return { context, clock, advance, fetched, assigned, pushed, fire, main, msgs, map, loc, document };
}
export const event = (props = {}) => ({ defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...props });
export const json = (body) => new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
export const bodyOf = (sent) => new URLSearchParams([...sent.options.body]).toString();
