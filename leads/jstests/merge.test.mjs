// Build 11: the merge (live.js liveMerge) and a press drawn in place (nav.js navShow), run on small page trees in the
// tiny stand-in DOM of tree.mjs. Not a browser: no layout, no events dispatched.
// Run: node leads/jstests/merge.test.mjs (leads.tests_scripts runs it with the other tests when node is installed)
import assert from "node:assert/strict";
import { SITE, doc, fetched, timers, h, page, boot, kids, line, answer } from "./tree.mjs";

let passed = 0;
async function check(name, body) { await body(); passed += 1; console.log("ok", name); }

// The set-up page, as drawn: its head, then a grid of cards. `file` puts a chosen file in the import box.
function setup({ synced, regions, locked = false, file = false, typed = "", who = "1" }) {
  const chosen = h("input", { type: "file", name: "file" });
  if (file) chosen._files = [{ name: "leads.csv" }];
  Object.defineProperty(chosen, "files", { get() { return this._files || []; } });
  const grid = locked
    ? [h("section", { class: "card stack wide locked", id: "lock" }, h("h2", {}, "This list is locked"))]
    : [h("section", { class: "card stack" }, h("h2", {}, "Import"), h("form", { method: "post", action: "/types/1/import/" },
        h("input", { type: "hidden", name: "nonce", value: synced }), h("input", { type: "hidden", name: "seen", value: synced }), chosen, h("p", {}, "Regions: " + regions.join(", "))))];
  const add = h("form", { method: "post", action: "/types/1/regions/add/" }, h("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "t" + synced }),
    h("input", { name: "name", value: "" }), h("button", {}, "Add region"));
  add.querySelector('input[name="name"]').value = typed;
  grid.push(h("section", { class: "card stack" }, h("h2", { id: "regions" }, "Regions"), h("ul", {}, ...regions.map((r) => h("li", {}, r))), ...(locked ? [] : [add])));
  if (!locked) grid.push(h("section", { class: "card stack", id: "lock" }, h("form", { method: "post", action: "/types/1/lock/" },
    h("input", { type: "password", name: "password1", value: "" }), h("button", {}, "Lock"))));
  return page([h("div", { class: "head" }, h("h1", {}, "Solar"), h("small", { "data-synced": "" }, "Synced " + synced)), h("div", { class: "grid" }, ...grid)], { who });
}

await check("1 Add region pressed with a file chosen: the regions card is drawn anew, the import box keeps its file", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"], file: true, typed: "Leeds" }));
  const sent = doc.querySelector('form[action="/types/1/regions/add/"]'), file = doc.querySelector('input[type="file"]');
  sent.querySelector("button").focus();
  x.navShow(setup({ synced: "2", regions: ["Kent", "Leeds"] }), answer("/types/1/setup/"), { url: SITE + "/types/1/regions/add/", how: "push", post: sent });
  assert.equal(doc.querySelector('input[type="file"]'), file);  // the same box, with its file
  assert.deepEqual(file.files.map((f) => f.name), ["leads.csv"]);
  assert.deepEqual(doc.querySelectorAll("ul li").map((li) => li.textContent), ["Kent", "Leeds"]);
  assert.equal(doc.querySelector(".head small").textContent, "Synced 2");
  assert.equal(x.liveMark, "");  // the import box still shows the old region list: the next refresh draws again
});

await check("2 Lock pressed with a file chosen: the press shows its result, and no part of the page goes missing", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"], file: true }));
  const sent = doc.querySelector('form[action="/types/1/lock/"]');
  sent.querySelector('input[name="password1"]').value = "secret";
  sent.querySelector("button").focus();
  x.navShow(setup({ synced: "2", regions: ["Kent"], locked: true }), answer("/types/1/setup/"), { url: SITE + "/types/1/lock/", how: "push", post: sent });
  const main = doc.querySelector("main");
  assert.deepEqual(kids(main).map((k) => k.getAttribute("class")), ["head", "grid"]);
  assert.equal(doc.querySelector(".head small")?.textContent, "Synced 2");
  assert.equal(doc.querySelector('form[action="/types/1/lock/"]'), null, "the Lock form is still on screen after the lock");
  assert.equal(doc.querySelector(".locked h2")?.textContent, "This list is locked");
});

await check("3 a refresh while someone else locks it and a file is chosen: nothing moves, and it is not taken as done", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"], file: true }));
  const before = doc.querySelector(".grid");
  const out = x.liveMerge(doc.querySelector("main"), setup({ synced: "2", regions: ["Kent"], locked: true }).querySelector("main"), {});
  assert.equal(doc.querySelector(".grid"), before);
  assert.notEqual(doc.querySelector('form[action="/types/1/lock/"]'), null);
  assert.equal(out.complete, false);
});

// The lead page: its head, then the record (Details and the Log form), kept or replaced as one.
function record(label, { seen = "s1", text = "" } = {}) {
  const note = h("textarea", { name: "text" });
  if (text) note.value = text;
  return page([h("div", { class: "head" }, h("h1", {}, "No. 1")),
    h("div", { class: "record", "data-whole": "" }, h("section", { class: "details" }, h("p", {}, "Label: " + label)),
      h("form", { method: "post", "data-here": "/types/1/leads/1/here/" }, h("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "t" }),
        h("input", { type: "hidden", name: "seen", value: seen }), note, h("button", {}, "Save")))]);
}

await check("4 the lead record is kept whole while a note is typed, and replaced whole when nothing is", () => {
  let x = boot(record("Demo", { text: "rang, no answer" }));
  let out = x.liveMerge(doc.querySelector("main"), record("Closed", { seen: "s2" }).querySelector("main"), {});
  assert.equal(doc.querySelector(".details p").textContent, "Label: Demo");  // Details stay with the seen they go with
  assert.equal(doc.querySelector('input[name="seen"]').value, "s1");
  assert.equal(doc.querySelector("textarea").value, "rang, no answer");
  assert.equal(out.complete, false);
  x = boot(record("Demo"));
  out = x.liveMerge(doc.querySelector("main"), record("Closed", { seen: "s2" }).querySelector("main"), {});
  same([doc.querySelector(".details p").textContent, doc.querySelector('input[name="seen"]').value, out.complete], ["Label: Closed", "s2", true]);
});

await check("5 a part that differs only in its token, seen or nonce is kept as it is", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"] }));
  const grid = doc.querySelector(".grid"), regions = grid.children[1];
  const fresh = setup({ synced: "1", regions: ["Kent"] });
  fresh.querySelector('input[name="nonce"]').setAttribute("value", "other");
  fresh.querySelector('input[name="csrfmiddlewaretoken"]').setAttribute("value", "other");
  const out = x.liveMerge(doc.querySelector("main"), fresh.querySelector("main"), {});
  same([doc.querySelector(".grid") === grid, grid.children[1] === regions, out.changed, out.complete], [true, true, false, true]);
});

await check("6 a page drawn for another account (a login in another tab) is not put in place: it is loaded in full", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"], typed: "Leeds" }));
  const grid = doc.querySelector(".grid"), token = doc.querySelector('input[name="csrfmiddlewaretoken"]');
  x.navShow(setup({ synced: "2", regions: ["Kent", "Leeds"], who: "2" }), answer("/types/1/setup/"), { url: SITE + "/types/1/setup/", how: "push" });
  same([doc.querySelector(".grid") === grid, token.value, x.location.assigned], [true, "t1", [SITE + "/types/1/setup/"]]);
});

// The lead page as drawn: Details, and beside them the Log form, the open follow-ups (each with Remove) and the timeline.
const HERE = "/types/1/leads/1/here/", LEAD = "/types/1/leads/1/";
// `look`: drawn look only (someone else is on the lead): a banner above, the Log boxes switched off. `typed`: drawn
// again after a refused press (data-typed), the note as its first value. `locked`: its file is locked: no Log form.
function lead({ label = "Demo", followups = ["Ring back"], text = "", look = false, typed = "", locked = false } = {}) {
  const note = h("textarea", look ? { name: "text", disabled: "" } : { name: "text" }, ...(typed ? [typed] : []));
  if (text) note.value = text;
  const token = () => h("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "t" });
  const items = followups.map((what, at) => h("li", {}, what, h("form", { method: "post", action: `/types/1/followups/${at + 9}/remove/` }, token(), h("button", {}, "Remove"))));
  return page([h("div", { class: "head" }, h("h1", {}, "No. 1")), ...(look ? [h("p", { class: "flash locked on-it-banner" }, "ben is on it")] : []),
    ...(locked ? [h("p", { class: "flash locked" }, "Kent · Data 1 locked")] : []),
    h("div", { class: "record", "data-whole": "" }, h("section", { class: "card stack" }, h("p", {}, "Label: " + label)),
      h("div", { class: "stack" }, ...(locked ? [] : [h("form", { method: "post", action: LEAD, "data-here": HERE, ...(typed ? { "data-typed": "" } : {}) },
          token(), h("input", { type: "hidden", name: "seen", value: "s" }), h("h2", {}, "Log what happened"), note, h("button", {}, "Save"))]),
        h("section", { class: "card stack" }, h("h2", {}, "Open follow-ups"), h("ul", { class: "list" }, ...items)),
        h("section", { class: "card stack" }, h("h2", {}, "Timeline"))))]);
}
const beats = () => fetched.filter((f) => f.url === HERE).map((f) => (f.options.body.list.find(([n]) => n === "first") || [])[1] ?? null);
const removed = (x, sent, to = LEAD, tree = lead({ followups: [] })) => x.navShow(tree, answer(to), { url: SITE + "/types/1/followups/9/remove/", how: "push", post: sent, hash: "" });
const removeForm = () => doc.querySelector('form[action="/types/1/followups/9/remove/"]');

// Opened from Your day or the lead table, the page's address and Remove's way back hold the same lead in other words.
await check("7 Remove pressed beside a typed note: the follow-up goes, the note stays, and its kept form beats without first", () => {
  for (const [at, to] of [[LEAD, LEAD], [LEAD + "?fu=12&back=home", LEAD + "?back=home&qs="],
    [LEAD + "?back=leads&qs=tab%3Dunlabeled%26assigned%3D", LEAD + "?back=leads&qs=assigned%3D%26tab%3Dunlabeled"]]) {
    const x = boot(lead({ text: "Spoke, wants a demo" }), at);
    const log = doc.querySelector("form[data-here]"), sent = removeForm();
    sent.querySelector("button").focus();
    removed(x, sent, to);
    same([doc.querySelectorAll("ul.list li").length, doc.querySelector("form[data-here]") === log, doc.querySelector("textarea").value],
      [0, true, "Spoke, wants a demo"], at);
    same(beats(), ["1", null]);  // the page as loaded, then the same form: the server did not draw it again
  }
});

await check("7b a refused Log drawn again with its note (data-typed) keeps it through a press on the page and a re-read", () => {
  const x = boot(lead({ typed: "Spoke, wants a demo" }), LEAD);
  removed(x, removeForm());
  x.liveMerge(doc.querySelector("main"), lead({ followups: [] }).querySelector("main"), {});
  same([doc.querySelectorAll("ul.list li").length, doc.querySelector("textarea").value], [0, "Spoke, wants a demo"]);
});

await check("7c its file locked while a note is typed: Remove refused keeps the page and the note, with the answer's message", () => {
  const x = boot(lead({ text: "Spoke, wants a demo" }), LEAD), tree = lead({ locked: true });
  tree.querySelector(".msgs").appendChild(h("p", { class: "flash error" }, "Kent · Data 1 locked. Nothing was saved."));
  removed(x, removeForm(), LEAD, tree);
  same([doc.querySelector("textarea")?.value, doc.querySelector(".msgs p")?.textContent], ["Spoke, wants a demo", "Kent · Data 1 locked. Nothing was saved."]);
});

await check("8 a taken-over Log form kept by a press on the same page never beats again, so it never claims the lead back", () => {
  const x = boot(lead(), LEAD);
  doc.querySelector("form[data-here]").setAttribute("data-lost", "");  // ben took over (app.js marks it so)
  removed(x, doc.querySelector('form[action="/types/1/followups/9/remove/"]'));
  timers.filter((t) => t.on && t.ms === 20000).forEach((t) => t.fn());
  same([doc.querySelector("form[data-here]").hasAttribute("data-lost"), beats()], [true, ["1"]]);
});

await check("8b with text selected in Details and the Log form clean, a press draws the record anew: a selection holds back no press's answer", () => {
  const x = boot(lead(), LEAD);
  const details = doc.querySelector(".record section"), log = doc.querySelector("form[data-here]");
  x.getSelection = () => ({ isCollapsed: false, rangeCount: 1, getRangeAt: () => ({ intersectsNode: (node) => node.contains(details) }) });
  removed(x, doc.querySelector('form[action="/types/1/followups/9/remove/"]'));
  same([doc.querySelector(".record section") === details, doc.querySelector("form[data-here]") === log, doc.querySelectorAll("ul.list li").length, x.liveMark],
    [false, false, 0, "mark-2"]);  // the follow-up removed is gone, and the Log form came with its new seen
});

await check("9 a lead page opened in place claims the lead with first=1, the page after it stops that beat, and the mark is passed on", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"] }));
  const open = (tree, url) => x.navShow(tree, answer(url), { url: SITE + url, how: "push", hash: "" });
  open(lead(), LEAD);
  x.liveRun();
  same([beats(), fetched.at(-1).url, fetched.at(-1).options.headers["X-LeadWeb-Mark"]], [["1"], LEAD, "mark-2"]);
  open(setup({ synced: "2", regions: ["Kent"] }), "/types/1/setup/");
  open(lead(), LEAD);  // the lead again: only its new beat runs
  timers.filter((t) => t.on && t.ms === 20000).forEach((t) => t.fn());
  same(beats(), ["1", "1", null]);
});

await check("10 a drawing that differs only in its Synced time is no change: the time is put in as text", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"] }));
  const head = doc.querySelector(".head");
  const out = x.liveMerge(doc.querySelector("main"), setup({ synced: "2", regions: ["Kent"] }).querySelector("main"), {});
  same([doc.querySelector(".head") === head, doc.querySelector(".head small").textContent, out.changed, out.complete], [true, "Synced 2", false, true]);
});

await check("11 a row whose classes the label check put in another order is no change", () => {
  const rows = () => page([h("form", { method: "post" }, h("table", {}, h("tr", { class: "lab c-blue theirs" }, h("td", {}, "1"))))]);
  const x = boot(rows());
  const row = doc.querySelector("tr");
  row.classList.remove("c-blue");
  row.classList.add("c-blue");  // as app.js paint() does at every /live/ answer
  assert.equal(row.getAttribute("class"), "lab theirs c-blue");
  const out = x.liveMerge(doc.querySelector("main"), rows().querySelector("main"), {});
  same([doc.querySelector("tr") === row, out.changed], [true, false]);
});

await check("12 Back to an address the server now sends elsewhere: the address bar shows the page drawn, and the refresh asks for it", () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"] }));
  x.history.replaceState({ leadweb: 1, y: 40, i: 0 }, "", "/types/1/");  // the entry Back chose
  x.navShow(page([h("h1", {}, "Mine")]), answer("/types/1/?assigned=me"), { url: SITE + "/types/1/", how: "pop", hash: "" });
  x.liveRun();
  same([x.location.pathname + x.location.search, x.history.state.y, fetched.at(-1).url], ["/types/1/?assigned=me", 40, "/types/1/?assigned=me"]);
});

await check("13 the keyboard comes back to the filter's box, not to a box of the same name in a form that saves", () => {
  const home = () => page([h("form", { method: "post", class: "add" }, h("input", { name: "region", id: "id_region" })),
    h("form", { method: "get", class: "filter" }, h("select", { name: "region" }, h("option", { value: "" }, "All"), h("option", { value: "Kent" }, "Kent")))]);
  const x = boot(home(), "/");
  doc.querySelector("form.filter select").focus();
  x.navShow(home(), answer("/?region=Kent"), { url: SITE + "/?region=Kent", how: "filter", hash: "" });
  assert.equal(doc.activeElement, doc.querySelector("form.filter select"));
});

await check("14 a filter or Sync keeps what was typed in the page's other forms, not in one that holds seen (the import box); a move keeps nothing", () => {
  const filtered = (synced, extra = []) => {
    const tree = setup({ synced, regions: ["Kent"] });
    tree.querySelector(".grid").appendChild(h("form", { method: "get", class: "filter" }, h("input", { name: "q", value: "" }), ...extra));
    return tree;
  };
  for (const how of ["filter", "refresh"]) {
    const x = boot(setup({ synced: "1", regions: ["Kent"], file: true, typed: "Leeds" }));
    const file = doc.querySelector('input[type="file"]'), name = doc.querySelector('input[name="name"]');
    doc.querySelector('input[name="password1"]').value = "secret";
    x.navShow(filtered("2"), answer("/types/1/setup/?q=x"), { url: SITE + "/types/1/setup/?q=x", how, hash: "" });
    same([doc.querySelector('input[type="file"]') === file, doc.querySelector('input[name="name"]') === name, name.value,
      doc.querySelector('input[name="password1"]').value, doc.querySelector(".head small").textContent, x.navTyped(doc.querySelector("main"))],
    [false, true, "Leeds", "secret", "Synced 2", true], how);  // the import box (seen) comes back as drawn, with no file
  }
  const x = boot(setup({ synced: "1", regions: ["Kent"], typed: "Leeds" }));
  x.navShow(setup({ synced: "2", regions: ["Kent"] }), answer("/types/1/setup/?page=2"), { url: SITE + "/types/1/setup/?page=2", how: "push", hash: "" });
  assert.equal(doc.querySelector('input[name="name"]').value, "");  // "Leave it?" was asked before this move, and answered
});

const choice = (name, ...values) => h("select", { name }, ...values.map((v) => h("option", { value: v }, v)));
const filtered = (x, tree, how = "filter") => x.navShow(tree, answer("/types/1/?region=Kent"), { url: SITE + "/types/1/?region=Kent", how, hash: "" });
const box = (name) => doc.querySelector(`[name="${name}"]`);

// Forms with no seen box (as on the set-up, Labels and Users pages). The second drawing leaves out the GET form and the
// other "name" form above, a tick and an option, adds a text box named as the password box, and draws one box off.
function plain(again) {
  const f = (action, method, ...boxes) => h("form", { action, method }, ...boxes);
  return page([...(again ? [] : [f("/add/", "get", h("input", { name: "name" })), f("/lock/", "post", h("input", { name: "name" }))]),
    f("/add/", "post", h("input", { name: "name" }), ...(again ? [h("input", { name: "pw" })] : []), h("input", { name: "pw", type: "password" })),
    f("/done/", "post", ...(again ? [] : [h("input", { type: "checkbox", name: "done", value: "9" })]),
      h("input", { type: "checkbox", name: "done", value: "10" }), choice("pool", "free", ...(again ? [] : ["all"]))),
    f("/off/", "post", h("input", again ? { name: "code", disabled: "" } : { name: "code" })), f("", "get", choice("region", "", "Kent"))]);
}

await check("15 a box goes back by address, method, name, type, tick value and order; a filter box, a gone option or a box drawn off stay as drawn", () => {
  const x = boot(plain(false), "/types/1/");
  [["/lock/", "name", "L"], ["/add/", "name", "A"], ["/add/", "pw", "P"], ["/done/", "pool", "all"], ["/off/", "code", "C"], ["", "region", "Kent", "get"]]
    .forEach(([action, name, value, method = "post"]) => { doc.querySelector(`form[action="${action}"][method="${method}"] [name="${name}"]`).value = value; });
  doc.querySelector('[value="9"]').checked = true;  // a follow-up that is gone in the next drawing
  filtered(x, plain(true), "refresh");
  same([doc.querySelectorAll('form[action="/add/"] input').map((b) => [b.type, b.value]), box("done").checked, box("pool").value, box("region").value,
    box("code").disabled, box("code").value], [[["text", "A"], ["text", ""], ["password", "P"]], false, "free", "", true, ""]);
});

// The lead table's Divide box (_give.html) and its bulk form: every one holds seen.
function allot() {
  const seen = () => h("input", { type: "hidden", name: "seen", value: "s" });
  const form = (...boxes) => h("form", { method: "post", action: "/types/1/allocate/" }, seen(), ...boxes, h("button", {}, "Give"));
  return page([h("div", { class: "head" }, h("h1", {}, "Solar")), h("details", { class: "give" },
    form(h("input", { type: "checkbox", name: "pick_1" }), h("input", { type: "checkbox", name: "pick_2", checked: "" }), choice("divide_region", "", "1", "2")),
    form(h("input", { type: "number", name: "count_1" }), choice("start", "top", "bottom"))),
  h("form", { method: "post" }, seen(), choice("scope", "selected", "all"), h("input", { name: "confirm_delete" }),
    h("table", {}, h("tr", {}, h("td", {}, h("input", { type: "checkbox", name: "ids", value: "3" })))))]);
}

await check("16 nothing is carried into a form that holds seen: a choice made on the older page never goes with the newer seen", () => {
  const x = boot(allot(), "/types/1/");
  [["count_1", "50"], ["start", "bottom"], ["divide_region", "2"], ["scope", "all"], ["confirm_delete", "DELETE"]].forEach(([name, value]) => { box(name).value = value; });
  box("pick_2").checked = false;  // Ben, who said he was stopping: this page's seen refuses it if he divided since
  box("ids").checked = true;
  filtered(x, allot());
  same(["count_1", "start", "divide_region", "scope", "confirm_delete"].map((name) => box(name).value).concat([box("pick_2").checked, box("ids").checked]),
    ["", "top", "", "selected", "", true, false]);
});

await check("17 a filter or Sync that falls back to a full load asks first when something is typed, never from the filter's timer", async () => {
  const x = boot(setup({ synced: "1", regions: ["Kent"], typed: "Leeds" }));
  const url = "/types/1/setup/?q=x";
  let asked = 0;
  x.confirm = () => { asked += 1; return false; };
  x.navStale = true;  // the scripts changed on the server
  x.navGo(url, "filter");
  x.navGo(url, "refresh");
  x.navGo(url, "filter", true);  // a pause in typing: the next key would answer the question
  const paused = line();
  x.navStale = false;
  x.navPost = { slow: true, boxes: [] };  // a save waiting behind an import
  x.navGo(url, "filter");
  x.navAnswer({ status: 401, headers: { get: () => "" } }, "", { url, how: "filter" });  // logged out
  x.navShow(setup({ synced: "2", regions: ["Kent"], who: "2" }), answer(url), { url: SITE + url, how: "refresh", hash: "" });  // another account
  x.fetch = () => Promise.reject(new Error("not reached"));  // the server is restarting
  x.navGo(url, "refresh");
  await new Promise((done) => setImmediate(done));
  x.fetch = () => Promise.resolve({ status: 401, headers: { get: () => "" }, text: async () => "" });
  x.navGo(url, "filter", true);  // logged out, found at a pause in typing: not asked either
  await new Promise((done) => setImmediate(done));
  same([asked, x.location.assigned, box("name").value, paused, line()], [6, [], "Leeds", x.NAV_LINES.enter, x.NAV_LINES.enter]);
  x.navPost = { slow: true, boxes: [] };
  const sync = Object.assign(h("a", { href: url }), { href: SITE + url });
  doc.querySelector("main").appendChild(sync);
  let prevented = false;
  x.navClick({ target: sync, button: 0, preventDefault() { prevented = true; } });  // Sync clicked while the save is slow
  same([asked, prevented], [7, true]);
  x.navPost = null;
  x.navStale = true;
  x.navGo("/types/1/", "push");  // navClick asked "Leave it?" before this one
  same([asked, x.location.assigned], [7, ["/types/1/"]]);
});

await check("18 a press whose answer draws the whole page keeps what was typed in the other forms; the form sent comes back as drawn", () => {
  const home = (pins, typed = "") => {
    const file = h("input", { type: "file", name: "file" });
    Object.defineProperty(file, "files", { get() { return this._files || []; } });
    return page([h("div", { class: "head" }, h("h1", {}, "Your day")),
      ...(pins ? [h("div", { class: "head" }, h("h1", {}, "Your pins")),
        h("div", { class: "grid pins" }, h("form", { method: "post", action: "/pins/4/remove/" }, h("button", {}, "Remove pin")))] : []),
      h("div", { class: "head" }, h("h1", {}, "Client types"), h("form", { method: "post", class: "add" }, h("input", { name: "name", value: typed }), h("button", {}, "Add"))),
      h("details", { class: "card importer", open: "" }, h("form", { method: "post", action: "/import/" }, h("input", { name: "name" }), file, h("button", {}, "Import")))]);
  };
  for (const [sent, drawn, how] of [["/pins/4/remove/", home(false), answer("/")], ["form.add", home(true, "Solar"), { ...answer("/"), redirected: false }]]) {
    const x = boot(home(true), "/");  // Remove pin: redirected to "/", the pins go. Add refused: drawn at "/", with what was typed
    const form = doc.querySelector(sent.startsWith("/") ? `form[action="${sent}"]` : sent), file = doc.querySelector('input[type="file"]');
    doc.querySelector("form.add input").value = "Solar";
    doc.querySelector('form[action="/import/"] input').value = "Wind";
    file._files = [{ name: "wind.csv" }];
    form.querySelector("button").focus();
    x.navShow(drawn, how, { url: SITE + (sent.startsWith("/") ? sent : "/"), how: "push", post: form, hash: "" });
    same([!!doc.querySelector(".pins"), doc.querySelector("form.add input").value, doc.querySelector('form[action="/import/"] input').value,
      doc.querySelector('input[type="file"]') === file], [!how.redirected, "Solar", "Wind", true], sent);
  }
});

await check("19 a press answered look only (someone took over) with a note in the lost Log form: the page and the note stay, with the answer's message", () => {
  const x = boot(lead({ text: "Spoke, wants a demo" }), LEAD), tree = lead({ followups: [], look: true });
  doc.querySelector("form[data-here]").setAttribute("data-lost", "");
  tree.querySelector(".msgs").appendChild(h("p", { class: "flash error" }, "ben is working on this lead (since 11:40). Nothing was saved."));
  removed(x, removeForm(), LEAD, tree);  // app.js promised "what you typed is still on the page": Take over keeps it
  same([!!doc.querySelector(".on-it-banner"), doc.querySelector("textarea").disabled, doc.querySelector("textarea").value, doc.querySelector(".msgs p")?.textContent],
    [false, false, "Spoke, wants a demo", "ben is working on this lead (since 11:40). Nothing was saved."]);
});

await check("20 \"Leave it?\" declined for a filter: the bar goes back to the filter drawn, a line says so, the same filter can be asked again", () => {
  const x = boot(page([h("form", { method: "post", action: "/types/1/regions/add/" }, h("input", { name: "name" })),
    h("form", { method: "get", class: "filter" }, choice("region", "", "Kent"))]), "/types/1/");
  let asked = 0;
  x.confirm = () => { asked += 1; return false; };
  box("name").value = "Leeds";
  x.navStale = true;
  box("region").value = "Kent";
  x.liveSent = "/types/1/?region=Kent";  // as liveFilter does
  x.navGo(x.liveSent, "filter");
  same([asked, box("region").value, x.liveSent, line(), x.location.assigned], [1, "", "", x.NAV_LINES.kept, []]);
  x.navStale = false;
  const broken = page([]);
  broken.querySelector(".msgs").remove();  // a drawing that fails half-way
  filtered(x, broken);
  same([asked, line(), x.location.assigned], [2, x.NAV_LINES.draw, []]);
});

function same(a, b) { assert.deepEqual(a, b); }
console.log(`merge: ${passed} cases passed`);
