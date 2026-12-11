// Moving around LeadWeb without full page loads (build 11). A click on a link of this site, and a press of a form
// in the page, is fetched with the header X-LeadWeb: nav; the answer is a whole page drawn by the server as always,
// and its <main> and left menu are put in place of the old ones. The top bar (clocks, search box) stays. Each press
// that changes data still takes its one press. Downloads, imports, Log out and the clock city stay full browser
// loads (data-reload, or forms outside <main>). Answers are parsed with DOMParser and their nodes moved in: no HTML
// is ever written as text. Only addresses of this site reach the address bar (X03).

var navOn = !!(window.fetch && window.DOMParser && window.AbortController && window.URLSearchParams &&
  window.history && history.pushState);
var navSeq = 0, navPost = null, navGetCtl = null, navStale = false, navHold = false, navDrawn = "", navIndex = 0;
var navIgnore = false, navFiltered = false, navAssets = "";
var NAV_LINES = {
  net: "LeadWeb could not be reached, so it is not known whether that was saved. Look at the page again before you press it a second time.",
  gone: "That is no longer there: someone may have deleted it. Nothing was saved.",
  server: "Something went wrong on the server. Look at the page again before you press it a second time.",
  refused: "That was not accepted. Reload the page, then try again.",
  again: "That click was not saved because this page is older than your last login. What you typed is still here; press the button again.",
  out: "You are logged out, so that was not saved. Copy anything you typed, then reload the page to log in again.",
  draw: "Something went wrong while drawing the page. Look at the page again before you press it a second time.",
  slow: "Still saving. LeadWeb is waiting for another change to finish, such as an import. Do not press it again.",
  upload: "The file is uploading. Stay on this page: LeadWeb opens the list by itself when it is done.",
  leave: "You typed something on this page that is not saved. Leave it?",
  enter: "This filter needs the page loaded in full, which loses what you typed. Press Enter to apply it; you are asked first.",
  kept: "Nothing was loaded, so the page and its filter are as they were. Copy what you typed, then try again.",
  who: "Someone else logged in on this browser, so this page no longer updates and saves nothing. Copy anything you typed, then reload the page.",
};

// --- Pure deciding parts (the node harness calls them) ---

function navSameOrigin(url, here) {
  here = here || location;
  try { return new URL(url, here.href).origin === here.origin; } catch (error) { return false; }
}

// A click on a link is taken over unless the person asked for something else (a new tab, a download), the link is
// marked data-reload, leaves this site, is a static file, or only jumps within this page.
function navTakesLink(link, here) {
  if (link.button !== 0 || link.mods || link.download || link.reload) return false;
  if (link.target && link.target !== "_self") return false;
  var url, now;
  try { url = new URL(link.href, here.href); now = new URL(here.href); } catch (error) { return false; }
  if (url.origin !== here.origin || url.pathname.indexOf("/static/") === 0) return false;
  return !(url.hash && url.pathname === now.pathname && url.search === now.search);
}

// The address a GET form goes to: its action with its query replaced by the form's boxes, empty ones kept.
function navGetUrl(action, entries, here) {
  var url = new URL(action, (here || location).href);
  url.search = new URLSearchParams(entries).toString();
  return url.pathname + url.search;
}

// The same page: same path, and the same query pairs in any order.
function navSameAddress(a, b, here) {
  var base = (here || location).href, x = new URL(a, base), y = new URL(b, base);
  function pairs(url) { return JSON.stringify(Array.from(url.searchParams).sort()); }
  return x.origin === y.origin && x.pathname === y.pathname && pairs(x) === pairs(y);
}

// What to do with an answer: "show" it in place, "assign" (a full load of the address), "recover" (a press refused
// as logged out or from an old page: keep everything typed, renew the tokens) or a "line" of plain words.
function navSort(answer, post) {
  if (answer.failed) return post ? { act: "line", text: NAV_LINES.net } : { act: "assign" };
  var html = /html/.test(answer.type || ""), plain = /text\/plain/.test(answer.type || "");
  if (answer.status === 401) return { act: post ? "recover" : "assign" };
  if (answer.status === 403 && answer.framed) return { act: post ? "recover" : "show" };
  if (html && answer.framed) return { act: "show" };
  if (!post) return { act: "assign" };
  if (html) return { act: "line", text: answer.status === 404 ? NAV_LINES.gone : NAV_LINES.server };
  if (plain && answer.body) return { act: "line", text: String(answer.body).slice(0, 300) };  // 413, 429: the server's words
  return { act: "line", text: NAV_LINES.refused };
}

// Something typed in the page that a move to another page would lose (ticks and drop-downs are quick to redo).
// A form the server drew again after refusing a press (data-typed) holds what was typed as its first values.
function navTypedBox(box) {
  if (box.disabled || box.hidden || box.type === "hidden" || (box.form && box.form.method === "get")) return false;
  if (box.type === "file") return !!(box.files && box.files.length);
  if (box.type === "checkbox" || box.type === "radio") return false;
  return box.value !== box.defaultValue || !!(box.value && box.form && box.form.hasAttribute("data-typed"));
}
function navTyped(main) { return Array.prototype.some.call(main.querySelectorAll("input, textarea"), navTypedBox); }
// A filter applied or Sync, and a press whose answer draws the whole page anew, ask nothing, so what was set in the
// page's other forms (the import box on Your day with its chosen file, a new region's name, a lock password) is
// carried into the new drawing. A box is found again by its form's action and method, its name (and
// value, for a tick) and its order among those, so a form that came or went elsewhere moves nothing. A typed box is
// moved itself, so a chosen file stays chosen; drop-downs and ticks pass on their choice. Never into a form that holds
// a "seen" box (Divide, Give, Delete, the set-up import, the lead table with its ticks, scope and label boxes, Log,
// Edit details, a board card): the server refuses what was chosen on a page older than a change, and the new drawing's
// "seen" is newer than the choice. Those forms come back as drawn.
function navKept(box) {
  var form = box.form;
  if (!form || !box.name || form.querySelector('input[name="seen"]')) return false;
  if (box.tagName !== "SELECT" && !/checkbox|radio/.test(box.type)) return navTypedBox(box);
  return (form.getAttribute("method") || "").toLowerCase() === "post" && typeof liveDirty === "function" && liveDirty(box);
}
function navTwins(main, was) {
  return Array.prototype.filter.call(main.querySelectorAll("input, select, textarea"), function (box) {
    var form = box.form;
    return form && box.name === was.name && box.type === was.type && (!was.tick || box.value === was.value) &&
      form.getAttribute("action") === was.action && form.getAttribute("method") === was.method;
  });
}
function navTypedKeep(main, sent) {
  return Array.prototype.filter.call(main.querySelectorAll("input, select, textarea"), function (box) {
    return navKept(box) && !(sent && sent.contains(box));  // the form that was sent starts empty
  }).map(function (box) {
    var was = { box: box, name: box.name, type: box.type, value: box.value, checked: box.checked, tick: /checkbox|radio/.test(box.type),
                action: box.form.getAttribute("action"), method: box.form.getAttribute("method") };
    was.nth = navTwins(main, was).indexOf(box);
    return was;
  });
}
function navTypedBack(kept, main) {
  kept.forEach(function (was) {
    var twin = navTwins(main, was)[was.nth];
    if (!twin || twin.disabled || twin.tagName !== was.box.tagName) return;  // a box drawn switched off is never sent
    if (was.tick) twin.checked = was.checked;
    else if (twin.tagName !== "SELECT") twin.replaceWith(was.box);
    // ponytail: one choice per drop-down, as in every form of LeadWeb; a multiple one would need each option's choice
    else if (Array.prototype.some.call(twin.options, function (option) { return option.value === was.value; })) twin.value = was.value;
  });
}

// --- The engine ---

function navParse(text) {
  var doc = new DOMParser().parseFromString(text, "text/html");
  // A parsed page has scripting off, so its noscript Set and Move buttons would become real buttons.
  doc.querySelectorAll("noscript").forEach(function (node) { node.remove(); });
  return doc;
}
function navFramed(doc) {
  return !!(doc.body && doc.body.classList.contains("app") && doc.querySelector("main .msgs") && doc.querySelector("aside.menu nav"));
}
function navAssetsOf(doc) {
  return Array.prototype.map.call(doc.querySelectorAll("script[src], link[rel=stylesheet]"), function (node) {
    return node.getAttribute("src") || node.getAttribute("href");
  }).join(" ");
}
function navIdle() { return !navPost && !navHold && !navGetCtl; }
// The account a page was drawn for ("Signed in as" in the menu, data-who). A page drawn for another one, after a login
// in another tab of this browser, is never put in place and its tokens are never taken: this page's presses would be
// saved under that account while its menu still names this one (42, X01).
function navWho(doc) { var who = doc.querySelector(".foot [data-who]"); return who && who.getAttribute("data-who"); }
function navSameWho(doc) { var who = navWho(doc); return !!who && who === navWho(document); }
function navBusy(on) { document.documentElement.classList.toggle("busy", on || navHold); }

// Every address put in the address bar is checked first (X03). History holds {leadweb, y, i} only: never page text.
function navWrite(push, url, y) {
  if (!navSameOrigin(url)) return;
  if (push) {
    history.replaceState({ leadweb: 1, y: y || 0, i: navIndex }, "");
    history.pushState({ leadweb: 1, y: 0, i: ++navIndex }, "", url);
  } else {
    history.replaceState({ leadweb: 1, y: y || 0, i: navIndex }, "", url);
  }
}

function navLeave() {
  var main = document.querySelector("main");
  return !main || !navTyped(main) || window.confirm(NAV_LINES.leave);
}
// A full load in place of a drawing. A filter or Sync was not asked "Leave it?" as a move to another page was: ask
// now, but never from the filter's timer, where the next key typed would answer it. Not loaded, the same filter can be
// asked for again, and a filter declined goes back to the one drawn: the bulk box acts on that one, so the bar never
// shows a filter that was not applied.
function navLoad(url, how, timer) {
  var main = document.querySelector("main");
  if ((how === "filter" || how === "refresh") && main && navTyped(main) && (timer || !window.confirm(NAV_LINES.leave))) {
    if (typeof liveSent === "string") liveSent = "";
    if (!timer && how === "filter") main.querySelectorAll("form").forEach(function (form) {
      if ((form.getAttribute("method") || "get").toLowerCase() === "get") form.reset();
    });
    pageLine(timer ? NAV_LINES.enter : NAV_LINES.kept, false);
    return false;
  }
  location.assign(url);
  return true;
}

// A person's GET: how is push (a new page), filter (a filter applied: the first pushes, later ones replace),
// refresh (the same page again) or pop (Back or Forward).
function navGo(url, how, fromTimer) {
  if (navHold || !navSameOrigin(url)) return;  // fetches go to this site only
  if (!fromTimer) pageCancelTimers();
  if (navPost) { if (navPost.slow) navLoad(url, how, fromTimer); return; }
  if (navStale) { navLoad(url, how, fromTimer); return; }  // the scripts or styles changed on the server: a full load
  if (navGetCtl) navGetCtl.abort();
  var ctl = navGetCtl = new AbortController(), seq = ++navSeq, hash = new URL(url, location.href).hash;
  navBusy(true);
  fetch(url, { headers: { "X-LeadWeb": "nav" }, cache: "no-store", credentials: "same-origin", signal: ctl.signal })
    .then(function (response) {
      return response.text().then(function (text) {
        if (seq === navSeq) navAnswer(response, text, { url: url, how: how, hash: hash, timer: fromTimer });
      });
    })
    .catch(function (error) {
      if (seq !== navSeq || error.name === "AbortError") return;
      navDone();
      navLoad(url, how, fromTimer);
    });
}
function navReload() {
  if (navIdle()) navGo(location.href, "refresh");  // a person's request on its way draws the page anyway
}

// A person's press of a POST form. The body is the form's boxes, the pressed button and `extra`; it is complete
// before anything is switched off. While it is on its way every label box is off and further presses do nothing.
function navSend(form, extra, submitter) {
  if (navPost || navHold) return;
  pageCancelTimers();
  if (navGetCtl) navGetCtl.abort();
  var action = submitter && submitter.hasAttribute("formaction") ? submitter.formAction : form.action;
  if (!navSameOrigin(action)) return;
  var data = new FormData(form);
  if (submitter && submitter.name) data.append(submitter.name, submitter.value);
  (extra || []).forEach(function (pair) { data.append(pair[0], pair[1]); });
  var boxes = Array.prototype.filter.call(document.querySelectorAll("main select[data-label]"), function (box) { return !box.disabled; });
  boxes.forEach(function (box) { box.disabled = true; box.setAttribute("aria-busy", "true"); });
  if (submitter) submitter.setAttribute("aria-busy", "true");
  navSeq++;
  navPost = { boxes: boxes, submitter: submitter, slow: false };
  navPost.timer = setTimeout(function () {  // a save waiting behind an import: say so, and let links leave in full
    if (!navPost) return;
    navPost.slow = true;
    pageLine(NAV_LINES.slow, false);
  }, 3000);
  navBusy(true);
  fetch(action, { method: "POST", body: new URLSearchParams(data), headers: { "X-LeadWeb": "nav" }, cache: "no-store", credentials: "same-origin" })
    .then(function (response) {
      return response.text().then(function (text) { navAnswer(response, text, { url: action, how: "push", post: form }); });
    })
    .catch(function () { navDone(); pageLine(NAV_LINES.net, true); });  // never sent again by the script
}

function navAnswer(response, text, ctx) {
  var type = response.headers.get("Content-Type") || "", doc = /html/.test(type) ? navParse(text) : null;
  var sorted = navSort({ status: response.status, type: type, framed: !!doc && navFramed(doc), body: text }, !!ctx.post);
  if (sorted.act === "show") return navShow(doc, response, ctx);
  navDone();
  if (sorted.act === "assign") navLoad(ctx.url, ctx.how, ctx.timer);
  else if (sorted.act === "recover") navRecover();
  else pageLine(sorted.text, true);
}

// A press refused as logged out (401) or from a page older than the last login (403): nothing on the page is
// replaced. A quiet read of the cheapest page tells which; its token, a mask of the one secret in the browser's
// cookie now, is copied into every form, and the person presses again.
function navRecover() {
  setTimeout(function () {
    fetch("/search/", { headers: { "X-LeadWeb": "live" }, cache: "no-store", credentials: "same-origin" })
      .then(function (response) {
        if (response.status === 401) { pageLine(NAV_LINES.out, true); return; }
        return response.text().then(function (text) {
          var doc = response.status === 200 && navParse(text), token = doc && doc.querySelector('input[name="csrfmiddlewaretoken"]');
          if (!token) { pageLine(NAV_LINES.net, true); return; }
          if (!navSameWho(doc)) { pageLine(NAV_LINES.who, true); return; }
          document.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach(function (input) { input.value = token.value; });
          pageLine(NAV_LINES.again, true);
        });
      })
      .catch(function () { pageLine(NAV_LINES.net, true); });
  }, 2000);  // a login or a password change in another tab may still be settling its cookie
}

function navDone() {
  if (navPost) {
    clearTimeout(navPost.timer);
    navPost.boxes.forEach(function (box) { box.disabled = false; box.removeAttribute("aria-busy"); });
    if (navPost.submitter) navPost.submitter.removeAttribute("aria-busy");
    navPost = null;
  }
  navGetCtl = null;
  navBusy(false);
}

function navSwap(main, fresh) {
  Array.prototype.slice.call(main.children).forEach(function (node) { if (!node.classList.contains("msgs")) node.remove(); });
  Array.prototype.slice.call(fresh.children).forEach(function (node) {
    if (!node.classList.contains("msgs")) main.appendChild(document.importNode(node, true));
  });
}

// The box that had the keyboard, to give it back in the new drawing of the same page: by id, else by name (and value
// for ticks), in a form of the same method, so a filter's "region" never sends it to the "region" of a form that
// saves. After a filter apply its typing is kept, also what was typed while the answer was on its way.
function navMethodOf(box) { var form = box.form; return form ? (form.getAttribute("method") || "get").toLowerCase() : ""; }
function navFocusOf(main) {
  var box = document.activeElement;
  if (!box || !main.contains(box) || !(box.id || box.name)) return null;
  var was = { id: box.id, name: box.name, value: box.value, type: box.type, text: box.tagName === "TEXTAREA" || box.tagName === "INPUT",
              method: navMethodOf(box) };
  try { was.start = box.selectionStart; was.end = box.selectionEnd; } catch (error) { /* not a text box */ }
  return was;
}
function navFocusBack(was, main, typing) {
  if (!was) return false;
  var box = was.id ? document.getElementById(was.id) : null;
  if (!box || !main.contains(box) || navMethodOf(box) !== was.method) {
    var named = main.querySelectorAll('[name="' + (window.CSS ? CSS.escape(was.name) : was.name) + '"]');
    box = Array.prototype.filter.call(named, function (node) {
      return navMethodOf(node) === was.method && (!/checkbox|radio/.test(node.type) || node.value === was.value);
    })[0];
  }
  if (!box) return false;
  box.focus({ preventScroll: true });
  if (typing && was.text && !/checkbox|radio|file/.test(was.type) && box.value !== was.value) {
    box.value = was.value;
    box.dispatchEvent(new Event("input", { bubbles: true }));  // live.js applies what was typed meanwhile
  }
  if (typeof was.start === "number") try { box.setSelectionRange(was.start, was.end); } catch (error) { /* not text */ }
  return true;
}
function navHeading(main) {
  var heading = main.querySelector("h1");
  if (!heading) return;
  heading.setAttribute("tabindex", "-1");
  heading.focus({ preventScroll: true });
  heading.addEventListener("blur", function () { heading.removeAttribute("tabindex"); }, { once: true });
}

// The answer, a whole page, drawn in place. Parsed and checked first, so a strange answer leaves the page whole.
function navShow(doc, response, ctx) {
  var main = document.querySelector("main"), url = response.url || new URL(ctx.url, location.href).href;
  var y = window.scrollY, post = !!ctx.post, stopped = false, merged = null;
  var samePath = new URL(url).pathname === location.pathname, sameAddress = navSameAddress(url, location.href);
  // A press in a lead's record answered at that lead's own page is the same page, whatever its way back says: a page
  // opened from Your day (?fu=) or with the table's filters in their own order comes back in other words.
  var samePage = sameAddress || (post && samePath && !!ctx.post.closest("[data-whole]"));
  try {
    if (!navSameWho(doc)) {  // loaded whole
      if (post) location.assign(response.redirected ? url : location.href); else navLoad(url, ctx.how, ctx.timer);
      return;
    }
    var fresh = doc.querySelector("main"), menu = doc.querySelector("aside.menu nav"), msgs = fresh.querySelector(".msgs");
    var focus = samePath ? navFocusOf(main) : null, keep = samePath && !post ? pageKeep(main) : null;
    var typed = (post ? samePage : samePath && (ctx.how === "filter" || ctx.how === "refresh")) ?
      navTypedKeep(main, ctx.post) : null;
    pageStop();
    stopped = true;
    if (typeof liveAbort === "function") liveAbort();
    document.title = doc.title;
    document.querySelector("aside.menu nav").replaceWith(document.importNode(menu, true));
    document.body.classList.remove("menu-open");
    var sel = "header.top input[type=hidden], aside.menu .foot input[type=hidden]";
    var olds = document.querySelectorAll(sel), news = doc.querySelectorAll(sel);  // clock forms' "next", every token
    if (olds.length === news.length) olds.forEach(function (input, at) { input.value = news[at].value; });
    var find = document.querySelector('form.find input[name="q"]'), found = doc.querySelector('form.find input[name="q"]');
    if (find && found && find !== document.activeElement) find.value = found.value;
    main.toggleAttribute("data-refresh", fresh.hasAttribute("data-refresh"));
    var box = main.querySelector(".msgs");
    box.replaceChildren.apply(box, Array.prototype.map.call(msgs.childNodes, function (node) { return document.importNode(node, true); }));
    box.removeAttribute("tabindex");
    // A press answered on the same page: only the part holding the form that was sent is drawn anew, so other parts
    // in use (a chosen import file) stay. If that would leave a change waiting, the whole page is drawn anew.
    var whole = fresh.cloneNode(true);  // the merge moves the parts it draws out of `fresh`; a full drawing needs them all
    main.querySelectorAll("form[data-here]").forEach(function (form) { form.navOld = true; });  // app.js: one kept sends no "first"
    if (post && response.redirected && samePage && typeof liveMerge === "function") merged = liveMerge(main, fresh, { force: ctx.post, carry: false });
    // A drawing that would take away a Log form being written up (the list or its file was locked, or someone took the
    // lead over, so the press was refused): the page stays, with the answer's message; Save or Take over keeps the text.
    var log = merged && merged.skip && main.querySelector("form[data-here]");
    if (!merged || (merged.skip && !(log && log !== ctx.post && navTyped(log)))) {
      navSwap(main, whole);
      if (typed) navTypedBack(typed, main);  // a merge keeps the parts in use as they are
    }
    if (keep) keep.open(main);
    pageFresh(main);
    if (keep) keep.scroll(main);
    var refocused = navFocusBack(focus, main, !post);
    pageStart(true);
    var answered = post && !response.redirected;  // a page drawn at the POST address: a refused form, the copy page
    if (answered) {
      if (!navSameAddress(ctx.url, location.href)) navWrite(true, location.href, y);  // Back returns to the form's page
    } else if (post) {
      navWrite(!sameAddress, url, y);
      if (!sameAddress) navFiltered = false;
    } else if (ctx.how !== "pop") {
      var push = !sameAddress && ctx.how !== "refresh" && !(ctx.how === "filter" && navFiltered);
      navWrite(push, url + ctx.hash, y);
      if (push) navFiltered = ctx.how === "filter";
    } else if (response.redirected) {  // Back to an address the server now sends elsewhere: the bar shows the page drawn
      navWrite(false, url + ctx.hash, (history.state && history.state.y) || 0);
    }
    if (ctx.how === "pop") navFiltered = false;
    navDrawn = answered ? "" : new URL(url).pathname + new URL(url).search;
    var wrong = post && main.querySelector(".msgs .flash.error");
    if (ctx.how === "pop") window.scrollTo(0, (history.state && history.state.y) || 0);
    else if (samePath) window.scrollTo(0, y);
    else {
      var target = ctx.hash && document.getElementById(decodeURIComponent(ctx.hash.slice(1)));
      if (target) target.scrollIntoView(); else window.scrollTo(0, 0);
    }
    if (wrong) {
      box.tabIndex = -1;
      box.scrollIntoView({ block: "nearest" });
      box.focus({ preventScroll: true });
    } else if (!refocused && !(document.activeElement && document.activeElement.closest && document.activeElement.closest("header.top"))) {
      navHeading(main);  // the search box at the top keeps the keyboard while its results are drawn
    }
    if (navAssetsOf(doc) !== navAssets) navStale = true;
    if (typeof liveDrawn === "function") liveDrawn(merged && !merged.complete ? "" : response.headers.get("X-LeadWeb-Mark") || "", ctx.how);
  } catch (error) {
    if (!post && navLoad(url, ctx.how, ctx.timer)) return;
    pageLine(NAV_LINES.draw, true);
    if (stopped) pageStart(false);
  } finally {
    navDone();
  }
}

// An import being sent by the browser itself: the page holds still until it is done (a full load would cut it off).
function navUpload() {
  navHold = true;
  pageStop();
  navBusy(true);
  setTimeout(function () { navHold = false; navBusy(false); }, 300000);  // gunicorn's --timeout
}

function navClick(event) {
  var link = event.target.closest && event.target.closest("a[href]");
  if (!link || event.defaultPrevented) return;
  var seen = { href: link.href, target: link.target, download: link.hasAttribute("download"), reload: !!link.closest("[data-reload]"),
               button: event.button, mods: event.ctrlKey || event.metaKey || event.shiftKey || event.altKey };
  if (!navTakesLink(seen, location)) return;
  if (navHold) { event.preventDefault(); pageLine(NAV_LINES.upload, false); return; }
  if (navPost) { if (!navPost.slow || !navLeave()) event.preventDefault(); return; }  // after 3 s a click leaves in full
  event.preventDefault();
  if (navSameAddress(link.href, location.href)) navGo(link.href, "refresh");  // Sync: not asked, as a filter is not
  else if (navLeave()) navGo(link.href, "push");
}

function navSubmit(event) {
  var form = event.target, submitter = event.submitter, find = form.matches("form.find");
  if (event.defaultPrevented || !("submitter" in event)) return;  // an older browser: every form as before
  if (!form.closest("main") && !find) return;  // Log out and the clock city
  if (form.hasAttribute("data-reload") || (submitter && submitter.hasAttribute("data-reload"))) {
    if (form.hasAttribute("data-reload") && form.method === "post") navUpload();
    return;
  }
  if (form.target || (submitter && submitter.formTarget)) return;
  event.preventDefault();
  if (navHold) { pageLine(NAV_LINES.upload, false); return; }
  if (navPost) return;  // a second press while the first is on its way
  var method = submitter && submitter.hasAttribute("formmethod") ? submitter.formMethod : form.method;
  if (method !== "get") {
    if (submitter) navSend(form, [], submitter);  // no button pressed (Enter with none): nothing is sent
    return;
  }
  var entries = Array.from(new FormData(form));
  if (submitter && submitter.name) entries.push([submitter.name, submitter.value]);
  var url = navGetUrl(submitter && submitter.hasAttribute("formaction") ? submitter.formAction : form.action, entries);
  if (!find || new URL(url, location.href).pathname === location.pathname) navGo(url, "filter");
  else if (navLeave()) navGo(url, "push");
}

function navPop(event) {
  var state = event.state || {};
  if (navIgnore) { navIgnore = false; return; }
  if (location.pathname + location.search === navDrawn) {  // a jump within this page
    if (typeof state.i === "number") navIndex = state.i;
    return;
  }
  if (navHold) { navReturn(state); pageLine(NAV_LINES.upload, false); return; }
  if (navPost) { location.reload(); return; }  // a full load of the page Back chose; the press is never sent again
  if (!navLeave()) { navReturn(state); return; }
  if (typeof state.i === "number") navIndex = state.i;
  navGo(location.href, "pop");
}
// Back to the entry still drawn, however many steps away the chosen one is (a long press on Back skips several).
function navReturn(state) {
  var steps = typeof state.i === "number" ? navIndex - state.i : 0;
  navIgnore = true;
  history.go(steps || ((state.i || 0) < navIndex ? 1 : -1));
}

function navInit() {
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  var state = history.state || {};
  navIndex = state.i || 0;
  if (state.y) window.scrollTo(0, state.y);
  navWrite(false, location.href, state.y || 0);
  navDrawn = location.pathname + location.search;
  navAssets = navAssetsOf(document);
  window.addEventListener("pagehide", function () { navWrite(false, location.href, window.scrollY); });  // for a reload
  document.addEventListener("click", navClick);
  document.addEventListener("submit", navSubmit);
  window.addEventListener("popstate", navPop);
}
if (navOn) navInit();
