// Live LeadWeb (build 11). The page on screen re-reads itself every 5 s (main[data-refresh]) and takes in what the
// others changed; filters apply as they change, with no Apply button; the search box at the top lists leads while
// typing. A re-read sends X-LeadWeb: live and the change mark of the page's drawing: the server answers 204 when
// nothing changed, and never uses up a message, sets a cookie or claims a lead. The new page is merged into the old
// one: a part the person is using (the keyboard in it, a typed or ticked box, a chosen file, a drag, selected text,
// a lead page taken over) stays as it is, the rest is replaced where it changed. Nothing moves under a pointer that
// is in use. Short polling of this site only; nodes are moved from DOMParser documents, never written as HTML.

var liveMark = "", liveKept = "", liveCtl = null, liveStopped = false, liveTicks = 0, liveState = { fails: 0, retried: false };
var liveUsed = { main: 0, menu: 0 }, liveSettled = { main: 0, menu: 0 }, livePressed = 0, liveSent = "", liveWait = null;
var LIVE_LINES = {
  out: "You are logged out, so this page no longer updates. Copy anything you typed, then reload the page to log in again.",
  gone: "This page is no longer there: someone may have deleted it. It no longer updates.",
};
var LIVE_BLANK = 'input[name="csrfmiddlewaretoken"], input[name="seen"], input[name="once"], input[name="nonce"]';

// --- Pure deciding parts (the node harness calls them) ---

function liveWantsSearch(text) {
  var length = text.trim().length;
  return length >= 2 && length <= 80;
}

// What a re-read's answer means: same (204), apply, retry (401 once: a login in another tab may be settling), out,
// gone (404), stop (400, or the third server error in a row) or skip. `state` keeps the counts between answers.
function liveNext(status, html, state) {
  if (status >= 500) return ++state.fails >= 3 ? "stop" : "skip";
  state.fails = 0;
  if (status === 401) {
    if (state.retried) return "out";
    state.retried = true;
    return "retry";
  }
  state.retried = false;
  if (status === 204) return "same";
  if (status === 404) return "gone";
  if (status === 400) return "stop";
  return status === 200 && html ? "apply" : "skip";
}

// The drop-down shows what form.reset() would show: the last option marked selected, else the first one that can
// be chosen. A drop-down drawn with no option marked (the bulk "For these rows") is therefore not "changed".
function liveResetIndex(select) {
  var last = -1, first = -1;
  for (var at = 0; at < select.options.length; at++) {
    if (select.options[at].defaultSelected) last = at;
    if (first < 0 && !select.options[at].disabled) first = at;
  }
  return last >= 0 ? last : first;
}
function liveDirty(box) {
  if (box.disabled || box.type === "hidden") return false;
  if (box.type === "checkbox" || box.type === "radio") return box.checked !== box.defaultChecked;
  if (box.type === "file") return !!(box.files && box.files.length);
  if (box.tagName === "SELECT") {
    if (box.multiple || box.size > 1) {
      return Array.prototype.some.call(box.options, function (option) { return option.selected !== option.defaultSelected; });
    }
    return box.selectedIndex !== liveResetIndex(box);
  }
  // A form the server drew again after refusing a press, or by Take over (data-typed), holds what was typed as its
  // first values: in use as long as it holds any (as nav.js navTypedBox asks "Leave it?").
  return box.value !== box.defaultValue || !!(box.value && box.form && box.form.hasAttribute("data-typed"));
}

// The plan for one level of the page: olds[i] = {key, busy, same, deep} for the old children, news = the new keys.
// Something appeared, went or moved: replace them all, or wait when one is in use. Else per child: keep it when the
// same, swap it when not in use, go down into it when in use and it has parts, keep it otherwise (not complete).
function livePlan(olds, news) {
  var keys = olds.map(function (old) { return old.key; });
  if (keys.join("\n") !== news.join("\n")) {
    var busy = olds.some(function (old) { return old.busy; });
    return { mode: busy ? "skip" : "all", ops: [], complete: !busy };
  }
  var ops = olds.map(function (old) { return old.same ? "keep" : !old.busy ? "swap" : old.deep ? "down" : "keep"; });
  var complete = olds.every(function (old, at) { return ops[at] !== "keep" || old.same; });
  return { mode: "each", ops: ops, complete: complete };
}

function liveWhere(node) {
  if (!node || !node.closest) return "";
  return node.closest("main") ? "main" : node.closest("aside.menu") ? "menu" : "";
}
function liveHeld(where, now) { return now - liveUsed[where] < 2000; }  // the pointer was used there in the last 2 s
function liveGuard(where, now) { return now - liveSettled[where] < 1000; }  // a press right after a change there

// --- The merge ---

function liveKids(parent) {
  return Array.prototype.filter.call(parent.children, function (node) { return !node.matches(".msgs, .live-line, #find-list"); });
}
function liveKey(node) { return node.tagName + "#" + node.id + "." + (node.getAttribute("class") || ""); }
function liveSame(old, fresh) {
  var copies = [old.cloneNode(true), fresh.cloneNode(true)];
  copies.forEach(function (copy) {
    pageAll(copy, LIVE_BLANK).forEach(function (input) { input.setAttribute("value", ""); });  // new on every drawing
    pageAll(copy, "h1[tabindex]").forEach(function (heading) { heading.removeAttribute("tabindex"); });
    pageAll(copy, ".here-line, .live-line").forEach(function (line) { line.remove(); });
    pageAll(copy, "[class]").forEach(function (node) {  // the order of classes is no change (app.js paints a row's colour last)
      node.setAttribute("class", node.getAttribute("class").split(/\s+/).filter(Boolean).sort().join(" "));
    });
  });
  return copies[0].isEqualNode(copies[1]);
}
// The time a page was drawn ("Synced 11:40:05") is put in as text: on its own it is no change, so it never swaps a
// part nor holds back a click (the settle guard).
function liveSynced(oldParent, newParent) {
  var olds = pageAll(oldParent, "[data-synced]"), news = pageAll(newParent, "[data-synced]");
  if (olds.length === news.length) olds.forEach(function (old, at) { old.textContent = news[at].textContent; });
}
// The person is using it. Under `force` (a press answered on the same page), the form that was sent is never busy,
// and a selection holds nothing back: a number selected in Details to copy into the phone app stays selected through
// the Save, and the press must show what it saved.
function liveBusy(node, opts) {
  var force = opts.force, active = document.activeElement;
  function mine(inner) { return !force || !force.contains(inner); }
  if (active && active !== document.body && node.contains(active) && mine(active) &&
      !(active.matches("h1") && active.getAttribute("tabindex") === "-1")) return true;
  if (pageAll(node, ".dragging, form[data-lost]").some(mine)) return true;
  var picked = !force && window.getSelection && getSelection();
  if (picked && !picked.isCollapsed && picked.rangeCount && picked.getRangeAt(0).intersectsNode(node)) return true;
  return pageAll(node, "input, select, textarea").some(function (box) { return mine(box) && liveDirty(box); });
}
// The merge may go inside. Under `force`, also into a part kept whole (the lead's record) that holds the form sent,
// when nothing in it is in use but its Log form: the press shows its result (a follow-up removed) and a typed note
// stays. Details are then newer than the kept form's "seen", the safe way round (a stale label move is refused),
// never older: focus in Details keeps the record whole.
function liveDeep(node, opts) {
  if (!node.children.length) return false;
  if (!node.matches("form, table, select, textarea, [data-whole]")) return true;
  var force = opts.force, log = force && node.matches("[data-whole]") && node.contains(force) && node.querySelector("form[data-here]");
  return !!log && !liveBusy(node, { force: { contains: function (inner) { return force.contains(inner) || log.contains(inner); } } });
}
function liveReplace(old, fresh) {
  var keep = pageKeep(old), active = document.activeElement;
  var heading = active && active.matches && active.matches("h1[tabindex]") && old.contains(active);
  var node = document.adoptNode(fresh);
  old.replaceWith(node);
  keep.scroll(node);
  var found = heading && pageAll(node, "h1")[0];
  if (found) { found.setAttribute("tabindex", "-1"); found.focus({ preventScroll: true }); }
}
function liveMerge(oldParent, newParent, opts) {
  liveSynced(oldParent, newParent);
  var olds = liveKids(oldParent), news = liveKids(newParent), keys = news.map(liveKey);
  var paired = olds.length === news.length && olds.every(function (old, at) { return liveKey(old) === keys[at]; });
  var plan = livePlan(olds.map(function (old, at) {
    if (paired) {
      if (opts.carry !== false) pageKeep(old).open(news[at]);
      pageFresh(news[at]);
    }
    return { key: liveKey(old), busy: liveBusy(old, opts), same: paired && liveSame(old, news[at]), deep: liveDeep(old, opts) };
  }), keys);
  var out = { complete: plan.complete, changed: false, skip: plan.mode === "skip" };
  if (plan.mode === "all") {
    if (opts.carry !== false) pageKeep(oldParent).open(newParent);
    olds.forEach(function (node) { node.remove(); });
    news.forEach(function (node) { pageFresh(node); oldParent.appendChild(document.adoptNode(node)); });
    out.changed = olds.length + news.length > 0;
  }
  plan.ops.forEach(function (op, at) {
    if (op === "keep" && opts.force && olds[at].matches("form[data-here]")) liveDoneOnly(olds[at], news[at]);
    if (op === "swap") {
      liveReplace(olds[at], news[at]);
      out.changed = true;
    } else if (op === "down") {
      var inner = liveMerge(olds[at], news[at], opts);
      out.skip = out.skip || inner.skip;  // a change left waiting further down: a person's press then draws all of main
      out.complete = out.complete && inner.complete && !inner.skip;
      out.changed = out.changed || inner.changed;
    }
  });
  return out;
}

// A Log form kept with what was typed in it, beside a press that took a follow-up away (Remove): that follow-up
// leaves its "Done with" too, else Save would be refused for a choice no longer on the page.
function liveDoneOnly(old, fresh) {
  var still = pageAll(fresh, 'input[name="done"]').map(function (box) { return box.value; });
  pageAll(old, 'input[name="done"]').forEach(function (box) {
    if (still.indexOf(box.value) >= 0) return;
    var set = box.closest("fieldset");
    (box.closest("label") || box).remove();
    if (set && !set.querySelector('input[name="done"]')) set.remove();
  });
}

// --- The refresh loop ---

// An answer, drawn at `mark`, merged where it can be. What cannot be taken now (the pointer in use there, a part in use,
// a press meanwhile) is kept: the next tick sends this mark, so the server draws nothing more for it, and on its 204
// the kept answer is merged again.
function liveApply(text, mark, pressed) {
  var doc = navParse(text), fresh = doc.querySelector("main"), menu = doc.querySelector("aside.menu nav"), now = Date.now();
  if (!fresh || !menu || !fresh.hasAttribute("data-refresh")) return;
  if (!navSameWho(doc)) { liveStopped = true; pageLine(NAV_LINES.who, false); return; }  // drawn for another account
  liveMark = mark;
  liveKept = text;
  if (pressed) return;
  var complete = true;
  [["main", document.querySelector("main"), fresh], ["menu", document.querySelector("aside.menu nav"), menu]].forEach(function (part) {
    if (liveHeld(part[0], now)) { complete = false; return; }  // the pointer is in use there: next time
    var result = liveMerge(part[1], part[2], {});
    complete = complete && result.complete && !result.skip;
    if (result.changed) liveSettled[part[0]] = Date.now();
  });
  if (document.title !== doc.title) document.title = doc.title;
  if (complete) liveKept = "";
  pageCheck();
}
function liveAct(action) {
  if (action === "retry") setTimeout(liveRun, 2000);
  else if (action === "out") { liveStopped = true; pageLine(LIVE_LINES.out, false); }
  else if (action === "gone") { liveStopped = true; pageLine(LIVE_LINES.gone, false, ["/", "Go to Your day"]); }
  else if (action === "stop") liveStopped = true;
}
function liveRun() {
  var main = document.querySelector("main"), started = Date.now();
  if (liveStopped || liveCtl || document.visibilityState !== "visible" || !main || !main.hasAttribute("data-refresh") || !navIdle() ||
      (navDrawn && location.pathname + location.search !== navDrawn) ||  // the address bar is not the page drawn
      liveHeld("main", started)) return;  // the pointer in use on the page: no tick, so nothing is drawn for nothing
  var seq = navSeq, ctl = liveCtl = new AbortController(), headers = { "X-LeadWeb": "live" };
  if (++liveTicks % 12 && liveMark) headers["X-LeadWeb-Mark"] = liveMark;  // about once a minute: drawn in full
  fetch(location.pathname + location.search, { headers: headers, redirect: "manual", cache: "no-store", credentials: "same-origin", signal: ctl.signal })
    .then(function (response) {
      return (response.status === 200 ? response.text() : Promise.resolve("")).then(function (text) {
        if (liveCtl === ctl) liveCtl = null;
        if (seq !== navSeq) return;  // the person moved on: the page drawn for them brings its own mark
        var status = response.type === "opaqueredirect" ? 0 : response.status, pressed = livePressed > started - 1000;
        var action = liveNext(status, /html/.test(response.headers.get("Content-Type") || ""), liveState);
        if (action === "apply") liveApply(text, response.headers.get("X-LeadWeb-Mark") || "", pressed);
        else if (pressed) return;  // a press meanwhile: a kept answer waits for the next tick
        else if (action === "same" && liveKept) liveApply(liveKept, liveMark, false);
        else liveAct(action);
      });
    })
    .catch(function () { if (liveCtl === ctl) liveCtl = null; });
}
function liveAbort() {
  if (liveCtl) liveCtl.abort();
  liveCtl = null;
}
// A page drawn for the person (nav.js): its mark, and the loop starts over.
function liveDrawn(mark, how) {
  liveMark = mark;
  liveKept = "";
  liveStopped = false;
  liveState = { fails: 0, retried: false };
  liveSent = "";
  if (how === "filter") liveSay("List updated.");
}
function liveSay(text) {
  var said = document.getElementById("said");
  if (!said) return;
  said.textContent = "";
  setTimeout(function () { said.textContent = text; }, 100);  // the same words again are read out again
}

// --- Live filters: every GET form in the page (lead table, board, home, follow-ups, dashboard) ---

function liveFilterForm(box) {
  var form = box && box.form;
  return form && form.closest("main") && (form.getAttribute("method") || "").toLowerCase() === "get" ? form : null;
}
// Applied once the typing or ticking has stopped for 300 ms: one drawing for many keys or ticks.
function liveLater(form) {
  clearTimeout(liveWait);
  liveWait = pageTimer(function () { liveFilter(form, true); }, 300);
}
function liveFilter(form, fromTimer) {
  if (!form.isConnected) return;
  var url = navGetUrl(form.action, Array.from(new FormData(form)));
  if (url === liveSent || (!liveSent && navSameAddress(url, location.href))) return;  // nothing new to ask for
  liveSent = url;
  navGo(url, "filter", fromTimer);
}

// --- Search while typing, in the box at the top (never redrawn) ---

function liveFind() {
  var form = document.querySelector("form.find"), box = form && form.querySelector('input[name="q"]');
  if (!box) return;
  var base = form.getAttribute("action"), list = document.createElement("ul"), links = [], chosen = -1, seq = 0, ctl = null, wait = null;
  list.id = "find-list";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Leads found");
  list.hidden = true;
  form.appendChild(list);
  [["role", "combobox"], ["aria-autocomplete", "list"], ["aria-expanded", "false"], ["aria-controls", "find-list"],
   ["autocomplete", "off"]].forEach(function (pair) { box.setAttribute(pair[0], pair[1]); });
  function close() {
    if (ctl) ctl.abort();
    list.hidden = true;
    list.replaceChildren();
    links = [];
    chosen = -1;
    box.setAttribute("aria-expanded", "false");
    box.removeAttribute("aria-activedescendant");
  }
  function option(text, href) {
    var item = document.createElement("li");
    item.id = "find-" + links.length;
    item.setAttribute("role", "option");
    if (!href) item.setAttribute("aria-disabled", "true");
    item.textContent = text;
    links.push(href);
    list.appendChild(item);
  }
  function fill(doc, query) {
    list.replaceChildren();
    links = [];
    chosen = -1;
    var rows = Array.prototype.slice.call(doc.querySelectorAll("main tbody tr"), 0, 8);
    rows.forEach(function (row) {
      var link = row.querySelector("td:nth-child(2) a"), cells = row.querySelector("td:nth-child(3)"), type = row.querySelector("td:first-child");
      if (link && cells && type) option(link.textContent.trim() + " · " + cells.textContent.trim() + " — " + type.textContent.trim(), link.getAttribute("href"));
    });
    if (links.length) option("See every result (Enter)", base + "?" + query);
    else option("No lead holds that.", null);
    list.hidden = false;
    box.setAttribute("aria-expanded", "true");
  }
  function run() {
    var text = box.value.trim(), query = new URLSearchParams({ q: text }).toString();
    if (location.pathname === base) {  // the search page itself: its results follow the words
      if (!text) navGo(base, "filter", true);
      else if (liveWantsSearch(text)) navGo(base + "?" + query, "filter", true);
      return;
    }
    if (!liveWantsSearch(text)) { close(); return; }
    if (ctl) ctl.abort();
    var mine = ++seq;
    ctl = new AbortController();
    fetch(base + "?" + query, { headers: { "X-LeadWeb": "live" }, cache: "no-store", credentials: "same-origin", signal: ctl.signal })
      .then(function (response) {
        return response.status === 200 && /html/.test(response.headers.get("Content-Type") || "") ? response.text() : null;
      })
      .then(function (page) {
        if (mine !== seq || document.activeElement !== box) return;
        if (page === null) close(); else fill(navParse(page), query);
      })
      .catch(function () { /* aborted, or not reached: the list stays as it was */ });
  }
  function pick(at) {
    chosen = (at + links.length) % links.length;
    Array.prototype.forEach.call(list.children, function (item, index) { item.setAttribute("aria-selected", String(index === chosen)); });
    box.setAttribute("aria-activedescendant", "find-" + chosen);
  }
  function open(at) {
    var href = links[at];
    if (!href) return;
    close();
    if (navLeave()) navGo(href, "push");
  }
  box.addEventListener("input", function (event) {
    if (event.isComposing) return;
    clearTimeout(wait);
    wait = pageTimer(run, 300);
  });
  box.addEventListener("keydown", function (event) {
    if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !list.hidden && links.length) {
      event.preventDefault();
      pick(chosen < 0 && event.key === "ArrowUp" ? -1 : chosen + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter" && chosen >= 0 && !list.hidden) {
      event.preventDefault();
      open(chosen);
    } else if (event.key === "Escape") {
      close();
    }
  });
  form.addEventListener("submit", close);  // Enter with no lead chosen: the search page, in place (nav.js)
  list.addEventListener("mousedown", function (event) { event.preventDefault(); });  // the box keeps the keyboard
  list.addEventListener("click", function (event) {
    var item = event.target.closest('[role="option"]');
    if (item) open(Number(item.id.slice(5)));
  });
  form.addEventListener("focusout", function (event) { if (!form.contains(event.relatedTarget)) close(); });
}

function liveInit() {
  document.documentElement.classList.add("live-filters");  // CSS hides Apply, Filter and Show
  var said = document.createElement("p");
  said.id = "said";
  said.className = "unseen";
  said.setAttribute("aria-live", "polite");
  document.body.appendChild(said);
  // The pointer rule: where the pointer was used last, and when; a window scroll counts for the page.
  ["pointermove", "pointerdown", "wheel", "touchstart", "scroll"].forEach(function (type) {
    document.addEventListener(type, function (event) {
      var where = liveWhere(event.target) || (type === "scroll" ? "main" : "");
      if (where) liveUsed[where] = Date.now();
      if (type === "pointerdown") livePressed = Date.now();
    }, { capture: true, passive: true });
  });
  // The settle guard: a mouse press in the second after a refresh changed that area is not taken (it may have
  // landed on something that just slid under the pointer). Keyboard presses are not affected.
  ["mousedown", "click", "dragstart"].forEach(function (type) {
    document.addEventListener(type, function (event) {
      var where = liveWhere(event.target);
      if (!where || !liveGuard(where, Date.now()) || (type === "click" && event.detail === 0)) return;
      event.preventDefault();
      event.stopPropagation();
    }, true);
  });
  document.addEventListener("input", function (event) {
    var box = event.target, form = liveFilterForm(box);
    if (!form || !box.matches("input") || /checkbox|radio/.test(box.type) || event.isComposing) return;
    liveLater(form);
  });
  document.addEventListener("keydown", function (event) {
    var box = event.target, form = liveFilterForm(box);
    if (!form || event.key !== "Enter" || !box.matches("input") || event.isComposing) return;
    event.preventDefault();  // no implicit submit through a hidden button
    clearTimeout(liveWait);
    liveFilter(form, false);
  });
  document.addEventListener("change", function (event) {
    var box = event.target, form = liveFilterForm(box);
    if (!form) return;
    if (box.matches('input[type="checkbox"]')) liveLater(form);  // "Columns to show": ticked one after another
    else if (box.matches('input[type="radio"]')) liveFilter(form, false);
  });
  pageSelectRule("main form[method=get] select", function (select) { liveFilter(select.form, false); });
  liveFind();
  setInterval(liveRun, 5000);
  document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") liveRun(); });
}
if (typeof navOn !== "undefined" && navOn) liveInit();
