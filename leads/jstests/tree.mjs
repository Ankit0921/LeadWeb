// The tiny stand-in DOM of the merge tests (merge.test.mjs, samepage.test.mjs): elements, text, attributes, simple
// selectors (tag, #id, .class, [attr], [attr=v], descendants), and a page of LeadWeb with the real app.js, nav.js and
// live.js loaded read only. Not a browser: no layout, no events dispatched. `doc`, `fetched` and `timers` are the
// booted page's, read by the cases.
import { readFileSync } from "node:fs";
import vm from "node:vm";

const DIR = new URL("../static/leads/", import.meta.url);
export const SITE = "https://lw.test";
export let doc = null, fetched = [], timers = [];
class T {
  constructor(data) { this.data = data; this.parentNode = null; }
  get textContent() { return this.data; }
  cloneNode() { return new T(this.data); }
  isEqualNode(o) { return o instanceof T && o.data === this.data; }
  remove() { if (this.parentNode) this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1); this.parentNode = null; }
}
function compound(sel) {
  const m = sel.match(/^([a-zA-Z0-9]+)?((?:#[\w-]+|\.[\w-]+|\[[\w-]+(?:="?[^\]"]*"?)?\])*)$/);
  if (!m) throw new Error("selector not handled: " + sel);
  const tag = m[1] && m[1].toUpperCase(), parts = [...m[2].matchAll(/#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:="?([^\]"]*)"?)?\]/g)];
  return (e) => (!tag || e.tagName === tag) && parts.every(([, id, cls, attr, val]) =>
    id ? e.getAttribute("id") === id : cls ? e.classList.contains(cls) : val !== undefined ? e.getAttribute(attr) === val : e.hasAttribute(attr));
}
function matcher(list) {
  const chains = list.split(",").map((s) => s.trim().split(/\s+/).map(compound));
  return (e) => chains.some((chain) => {
    if (!chain.at(-1)(e)) return false;
    let at = chain.length - 2;
    for (let node = e.parentNode; node && at >= 0; node = node.parentNode) if (chain[at](node)) at -= 1;
    return at < 0;
  });
}
class E {
  constructor(tag, attrs = {}) { this.tagName = tag.toUpperCase(); this.attributes = new Map(Object.entries(attrs)); this.childNodes = []; this.parentNode = null; this.listeners = {}; this.scrollLeft = 0; this.scrollTop = 0; }
  get children() { return this.childNodes.filter((n) => n instanceof E); }
  getAttribute(n) { return this.attributes.has(n) ? this.attributes.get(n) : null; }
  setAttribute(n, v) { this.attributes.set(n, String(v)); }
  hasAttribute(n) { return this.attributes.has(n); }
  removeAttribute(n) { this.attributes.delete(n); }
  toggleAttribute(n, on) { if (on ?? !this.hasAttribute(n)) this.setAttribute(n, ""); else this.removeAttribute(n); }
  get id() { return this.getAttribute("id") || ""; }
  set id(v) { this.setAttribute("id", v); }
  set className(v) { this.setAttribute("class", v); }
  get name() { return this.getAttribute("name") || ""; }
  get hidden() { return this.hasAttribute("hidden"); }
  set hidden(on) { this.toggleAttribute("hidden", !!on); }
  get open() { return this.hasAttribute("open"); }
  set open(on) { this.toggleAttribute("open", !!on); }
  get disabled() { return this.hasAttribute("disabled"); }
  get type() { return this.tagName === "TEXTAREA" ? "textarea" : this.tagName === "SELECT" ? "select-one" : (this.getAttribute("type") || "text").toLowerCase(); }
  get defaultValue() { return this.tagName === "TEXTAREA" ? this.textContent : this.getAttribute("value") ?? ""; }
  get value() { return this.tagName === "SELECT" ? this.options[this.selectedIndex]?.value ?? "" : this._value ?? this.defaultValue; }
  set value(v) { if (this.tagName === "SELECT") this._index = this.options.findIndex((o) => o.value === String(v)); else this._value = String(v); }
  get options() { return this.querySelectorAll("option"); }  // a drop-down: one choice, as every drop-down of LeadWeb's forms
  get defaultSelected() { return this.hasAttribute("selected"); }
  get selectedIndex() { return this._index ?? Math.max(this.options.findLastIndex((o) => o.defaultSelected), 0); }
  get defaultChecked() { return this.hasAttribute("checked"); }
  get checked() { return this._checked ?? this.defaultChecked; }
  set checked(on) { this._checked = !!on; }
  get form() { return this.closest("form"); }
  get method() { return (this.getAttribute("method") || "get").toLowerCase(); }
  reset() { this.querySelectorAll("input, select, textarea").forEach((b) => { b._value = b._checked = b._index = undefined; }); }
  get dataset() { return Object.fromEntries([...this.attributes].filter(([n]) => n.startsWith("data-")).map(([n, v]) => [n.slice(5).replace(/-(\w)/g, (_, c) => c.toUpperCase()), v])); }
  get classList() {
    const names = () => (this.getAttribute("class") || "").split(/\s+/).filter(Boolean), put = (l) => this.setAttribute("class", l.join(" "));
    return { contains: (c) => names().includes(c), add: (...c) => put([...new Set([...names(), ...c])]), remove: (...c) => put(names().filter((n) => !c.includes(n))),
      toggle: (c, on) => ((on ?? !names().includes(c)) ? put([...new Set([...names(), c])]) : put(names().filter((n) => n !== c))) };
  }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(text) { this.replaceChildren(new T(String(text))); }
  matches(sel) { return matcher(sel)(this); }
  closest(sel) { const f = matcher(sel); for (let n = this; n instanceof E; n = n.parentNode) if (f(n)) return n; return null; }
  querySelectorAll(sel) { const f = matcher(sel), out = []; const walk = (n) => n.children.forEach((k) => { if (f(k)) out.push(k); walk(k); }); walk(this); return out; }
  querySelector(sel) { return this.querySelectorAll(sel)[0] ?? null; }
  contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
  appendChild(node) { node.remove(); this.childNodes.push(node); node.parentNode = this; return node; }
  append(...items) { items.forEach((i) => this.appendChild(typeof i === "string" ? new T(i) : i)); }
  replaceChildren(...items) { [...this.childNodes].forEach((n) => n.remove()); this.append(...items); }
  remove() { if (this.parentNode) this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1); this.parentNode = null; }
  replaceWith(node) { const parent = this.parentNode; node.remove(); parent.childNodes.splice(parent.childNodes.indexOf(this), 1, node); node.parentNode = parent; this.parentNode = null; }
  cloneNode(deep) {
    const copy = new E(this.tagName, Object.fromEntries(this.attributes));
    copy._value = this._value; copy._checked = this._checked; copy._index = this._index;
    if (deep) this.childNodes.forEach((n) => copy.appendChild(n.cloneNode(true)));
    return copy;
  }
  isEqualNode(o) {
    return o instanceof E && o.tagName === this.tagName && o.attributes.size === this.attributes.size &&
      [...this.attributes].every(([n, v]) => o.getAttribute(n) === v) && o.childNodes.length === this.childNodes.length &&
      this.childNodes.every((n, i) => n.isEqualNode(o.childNodes[i]));
  }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  focus() { doc.activeElement = this; }
  scrollIntoView() {}
}
export function h(tag, attrs = {}, ...kids) { const e = new E(tag, attrs); kids.forEach((k) => e.appendChild(typeof k === "string" ? new T(k) : k)); return e; }
export function page(mainKids, { refresh = true, title = "LeadWeb", who = "1" } = {}) {
  const root = h("#document", {}, h("html", {}, h("body", { class: "app" },
    h("aside", { class: "menu" }, h("nav", {}, h("a", { href: "/" }, "Your day")), h("div", { class: "foot" }, h("p", { class: "who", "data-who": who }))),
    h("header", { class: "top" }, h("form", { class: "find", action: "/search/" }, h("input", { name: "q", type: "search" }))),
    h("main", refresh ? { "data-refresh": "" } : {}, h("div", { class: "msgs", role: "status" }), ...mainKids))));
  root.title = title;
  root.body = root.querySelector("body");  // as on a parsed document
  return root;
}

// `at`: the address the page was loaded at. Fetches and the beats' intervals are kept, so a case can look at them.
export function boot(tree, at = "/types/1/setup/") {
  doc = tree;
  fetched = [];
  timers = [];
  Object.assign(doc, {
    documentElement: doc.querySelector("html"), body: doc.querySelector("body"), activeElement: null, visibilityState: "visible",
    createElement: (tag) => new E(tag), importNode: (node, deep) => node.cloneNode(deep), adoptNode: (node) => { node.remove(); return node; },
    getElementById: (id) => doc.querySelector("#" + id),
  });
  doc.activeElement = doc.body;
  const loc = { assigned: [], set(url) { const u = new URL(url, SITE + "/"); Object.assign(this, { href: u.href, origin: u.origin, pathname: u.pathname, search: u.search, hash: u.hash }); }, assign(url) { this.assigned.push(String(url)); }, reload() {} };
  loc.set(at);
  const history = { state: null, replaceState(s, t, url) { this.state = s; if (url) loc.set(url); }, pushState(s, t, url) { this.state = s; loc.set(url); } };
  const context = { document: doc, location: loc, history, URL, URLSearchParams, AbortController, Response, JSON, console,
    DOMParser: class {}, FormData: class { constructor() { this.list = []; } append(n, v) { this.list.push([n, String(v)]); } },
    Event: class {}, sessionStorage: { getItem: () => "", setItem() {} },
    setTimeout: () => 0, clearTimeout() {}, clearInterval(id) { if (timers[id - 1]) timers[id - 1].on = false; },
    setInterval: (fn, ms) => timers.push({ fn, ms, on: true }),
    fetch: (url, options = {}) => { fetched.push({ url: String(url), options }); return new Promise(() => {}); },
    getSelection: () => null, scrollTo() {}, scrollY: 0, confirm: () => true, addEventListener() {} };
  context.window = context;
  vm.createContext(context);
  for (const name of ["app.js", "nav.js", "live.js"]) vm.runInContext(readFileSync(new URL(name, DIR), "utf8"), context, { filename: name });
  return context;
}
export const kids = (node) => node.children.filter((k) => !k.matches(".msgs"));
export const line = () => doc.querySelector(".msgs .live-line")?.textContent ?? null;
export const answer = (url) => ({ url: SITE + url, redirected: true, status: 200, headers: { get: () => "mark-2" } });
