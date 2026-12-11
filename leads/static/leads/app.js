// LeadWeb's own scripts: app.js (the page's conveniences), nav.js (moving around and sending forms without a full
// page load) and live.js (pages that update themselves, filters without Apply, search while typing). Every page
// still works with scripts switched off. Loaded from this server only (CSP default-src 'self'); no data leaves it.

// Page lifecycle (build 11). nav.js draws pages in place, so a behaviour that belongs to one page is a "part":
// registered once, started when a page is drawn for the person (fresh) and stopped before the next one is drawn.
// After a live refresh merged new nodes in, pageCheck stops the parts whose element went and starts the ones that
// now apply (not fresh). A part's start returns {key: a selector that finds its element, stop} or nothing.
var pageParts = [], pageRunning = [], pageTimers = [];
function pagePart(start) { pageParts.push(start); }
function pageStart(fresh) {
  pageParts.forEach(function (start, index) {
    var handle = start(fresh);
    if (handle) pageRunning.push({ part: index, handle: handle });
  });
}
function pageStop() {
  pageRunning.forEach(function (run) { run.handle.stop(); });
  pageRunning = [];
  pageCancelTimers();
}
function pageCheck() {
  pageRunning = pageRunning.filter(function (run) {
    if (document.querySelector(run.handle.key)) return true;
    run.handle.stop();
    return false;
  });
  pageParts.forEach(function (start, index) {
    if (pageRunning.some(function (run) { return run.part === index; })) return;
    var handle = start(false);
    if (handle) pageRunning.push({ part: index, handle: handle });
  });
}
// A timeout that belongs to the page on screen (a filter or search waiting for the typing to stop): moving to
// another page or sending a form cancels it.
function pageTimer(fn, ms) {
  var id = setTimeout(function () {
    pageTimers = pageTimers.filter(function (other) { return other !== id; });
    fn();
  }, ms);
  pageTimers.push(id);
  return id;
}
function pageCancelTimers() {
  pageTimers.forEach(function (id) { clearTimeout(id); });
  pageTimers = [];
}
function pageAll(root, selector) {
  var found = Array.prototype.slice.call(root.querySelectorAll(selector));
  if (root.matches && root.matches(selector)) found.unshift(root);
  return found;
}
// Sets up nodes; safe to run again on any part of a page, also one not yet on screen. Run on the whole page at load,
// so a page loaded in full and one drawn by the script look alike.
function pageFresh(root) {
  pageAll(root, "noscript").forEach(function (node) { node.remove(); });  // with the script there, Set and Move are not needed
  pageAll(root, "details.fold[id]").forEach(function (fold) {
    try { fold.open = sessionStorage.getItem(fold.id) === "open"; } catch (error) { /* storage off: they start folded */ }
  });
  pageAll(root, "[data-board-card]").forEach(function (card) {
    if (card.querySelector("select[data-label]")) card.draggable = true;
  });
  pageAll(root, ".drop").forEach(dropShow);
}
// The open folds and the sideways scroll of a part of the page, to carry them over to its new drawing: folds by id,
// else by position when the counts match; scroll boxes by position (only once the new part is on screen).
function pageKeep(root) {
  var opens = pageAll(root, "details").map(function (fold) { return [fold.id, fold.open]; });
  var scrolls = pageAll(root, ".scroll").map(function (box) { return [box.scrollLeft, box.scrollTop]; });
  return {
    open: function (fresh) {
      var folds = pageAll(fresh, "details");
      folds.forEach(function (fold, index) {
        var same = fold.id && opens.filter(function (old) { return old[0] === fold.id; })[0];
        if (same) fold.open = same[1];
        else if (!fold.id && opens.length === folds.length) fold.open = opens[index][1];
      });
    },
    scroll: function (fresh) {
      var boxes = pageAll(fresh, ".scroll");
      if (boxes.length === scrolls.length) boxes.forEach(function (box, index) {
        box.scrollLeft = scrolls[index][0];
        box.scrollTop = scrolls[index][1];
      });
    },
  };
}
// A form's press: in place through nav.js, else as before (hidden boxes, then a full send).
function formSend(form, extra) {
  if (typeof navOn !== "undefined" && navOn) return navSend(form, extra, null);
  (extra || []).forEach(function (pair) {
    var old = form.querySelector('input[name="' + pair[0] + '"]');
    if (old) old.remove();
    var send = document.createElement("input");
    send.type = "hidden";
    send.name = pair[0];
    send.value = pair[1];
    form.appendChild(send);
  });
  form.submit();
}
function pageReload() {
  if (typeof navOn !== "undefined" && navOn) navReload();
  else location.reload();
}
// One line of the scripts' own (logged out, not saved, still saving) in the page's message box, as text only.
function pageLine(text, focus, link) {
  var box = document.querySelector("main .msgs");
  if (!box) return;
  box.querySelectorAll(".live-line").forEach(function (old) { old.remove(); });
  var line = document.createElement("p");
  line.className = "flash error live-line";
  line.textContent = text;
  if (link) {
    var to = document.createElement("a");
    to.href = link[0];
    to.textContent = link[1];
    line.append(" ", to);
  }
  box.appendChild(line);
  if (!focus) return;
  box.tabIndex = -1;
  box.scrollIntoView({ block: "nearest" });
  box.focus({ preventScroll: true });
}
// A drop-down that acts when chosen: with the mouse or by touch at once; with the keyboard on Enter or on leaving
// the box. On some systems the arrow keys step through the choices, and a step on the way must not count.
function pageSelectRule(match, act) {
  var typing = null;
  function box(event) {
    return event.target.matches && event.target.matches(match) ? event.target : null;
  }
  function go(found) { typing = null; act(found); }
  document.addEventListener("keydown", function (event) {
    var found = box(event);
    if (!found) return;
    if (event.key === "Enter") {
      if (typing === found) { event.preventDefault(); go(found); }
    } else if (event.key !== "Tab" && event.key !== "Shift") {
      typing = found;
    }
  });
  document.addEventListener("change", function (event) {
    var found = box(event);
    if (found && typing !== found) go(found);
  });
  document.addEventListener("focusout", function (event) {
    var found = box(event);
    if (found && typing === found) go(found);
  });
}

// "Copy to clipboard" button: <button data-copy="id-of-textarea">
document.addEventListener("click", function (event) {
  var button = event.target.closest && event.target.closest("[data-copy]");
  if (!button) return;
  var box = document.getElementById(button.dataset.copy);
  box.select();
  navigator.clipboard.writeText(box.value).then(
    function () { button.textContent = "Copied ✓"; },
    function () { button.textContent = "Press ⌘C / Ctrl+C to copy"; }  // text is already selected
  );
});

// "Tick all rows on this page" box in the table header: <input type="checkbox" data-tick-all>
document.addEventListener("change", function (event) {
  if (!event.target.matches("[data-tick-all]")) return;
  document.querySelectorAll('input[name="ids"]').forEach(function (box) {
    box.checked = event.target.checked;
  });
});

// Clocks in the top bar: <div class="clocks" data-now="server time, ms"> with one <b data-zone="Australia/Sydney">
// each. The server already wrote the right time; this keeps it moving, by the server's clock so that every
// laptop shows the same minute. Same shape as the server's text: "23:05 Thu". The top bar is never redrawn.
(function () {
  var box = document.querySelector(".clocks");
  if (!box || !window.Intl) return;
  var ahead = Number(box.dataset.now) - Date.now();
  var formats = {};
  function tick() {
    var now = new Date(Date.now() + ahead);
    box.querySelectorAll("[data-zone]").forEach(function (clock) {
      var zone = clock.dataset.zone, part = {};
      formats[zone] = formats[zone] || new Intl.DateTimeFormat("en-GB", {
        timeZone: zone, hour: "2-digit", minute: "2-digit", weekday: "short", hourCycle: "h23",
      });
      formats[zone].formatToParts(now).forEach(function (p) { part[p.type] = p.value; });
      clock.textContent = part.hour + ":" + part.minute + " " + part.weekday;
    });
  }
  tick();
  setInterval(tick, 1000);
  // An open city list closes on a click anywhere else, or on Escape.
  function close(except) {
    box.querySelectorAll(".clock[open]").forEach(function (open) {
      if (open !== except) open.open = false;
    });
  }
  document.addEventListener("click", function (event) { close(event.target.closest && event.target.closest(".clock")); });
  document.addEventListener("keydown", function (event) { if (event.key === "Escape") close(); });
})();

// "Narrow menu" button in the left menu: <button data-menu hidden>. The choice is kept on this device in
// a cookie holding one word, so the server draws the menu at that width straight away on the next page.
(function () {
  var button = document.querySelector("[data-menu]");
  if (!button) return;
  button.hidden = false;
  button.addEventListener("click", function () {
    if (window.matchMedia("(max-width: 699px)").matches) {  // small window: open over the page, not kept
      document.body.classList.toggle("menu-open");
      return;
    }
    var next = document.querySelector(".menu").offsetWidth < 120 ? "big" : "small";
    document.body.classList.remove("menu-small", "menu-big");
    document.body.classList.add("menu-" + next);
    document.cookie = "menu=" + next + "; path=/; max-age=31536000; SameSite=Lax" +
      (location.protocol === "https:" ? "; Secure" : "");
  });
  document.addEventListener("click", function (event) {  // a click on the page closes the menu opened over it
    if (!(event.target.closest && event.target.closest(".menu"))) document.body.classList.remove("menu-open");
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") document.body.classList.remove("menu-open");
  });
})();

// Folded tool boxes above the lead table: <details class="fold" id="...">. One that was opened stays open on the
// next page of this browser tab (pageFresh opens it), so a person working through many rows opens it once.
document.addEventListener("toggle", function (event) {
  var fold = event.target;
  if (!fold.matches || !fold.matches("details.fold[id]")) return;
  try { sessionStorage.setItem(fold.id, fold.open ? "open" : ""); } catch (error) { /* storage off */ }
}, true);  // toggle does not bubble

// Drop box for an import file: <label class="drop" data-max-mb="50"> around the file input. The input covers the
// whole box, so the browser itself opens the chooser on a click and takes a file dropped on the box. This names the
// file in it, lights the box while a file is dragged over it, and stops a file dropped beside the box from opening
// in this tab and leaving the page (files only: text dragged into a box still drops). The server checks it again.
function dropShow(box) {
  var input = box.querySelector('input[type="file"]'), name = box.querySelector("[data-file-name]");
  if (!input || !name) return;
  if (!name.dataset.empty) name.dataset.empty = name.textContent;
  var max = Number(box.dataset.maxMb), file = input.files && input.files[0];
  var tooBig = file && file.size > max * 1048576;
  box.classList.toggle("bad", !!tooBig);
  if (tooBig) {
    input.value = "";  // the server would refuse it; keep the button from sending it for nothing
    name.textContent = file.name + " is larger than " + max + " MB. Split it into smaller files.";
  } else {
    name.textContent = !file ? name.dataset.empty : file.name + " (" +
      (file.size < 1048576 ? Math.ceil(file.size / 1024) + " KB" : (file.size / 1048576).toFixed(1) + " MB") + ")";
  }
}
document.addEventListener("change", function (event) {
  if (event.target.matches('.drop input[type="file"]')) dropShow(event.target.closest(".drop"));
});
document.addEventListener("dragenter", function (event) {
  var box = event.target.closest && event.target.closest(".drop");
  if (box) box.classList.add("over");
});
["dragleave", "drop"].forEach(function (type) {
  document.addEventListener(type, function (event) {
    var box = event.target.closest && event.target.closest(".drop");
    if (box) box.classList.remove("over");
  });
});
["dragover", "drop"].forEach(function (type) {
  document.addEventListener(type, function (event) {
    var types = event.dataTransfer ? event.dataTransfer.types : [];
    var onBox = event.target.matches && event.target.matches('.drop input[type="file"]');
    if (Array.prototype.indexOf.call(types, "Files") >= 0 && !onBox) event.preventDefault();
  });
});

// Label box on a row of the lead table: <select data-label="lead id">, and on a card of the board: <select data-label>
// (no id: the card's own small form sends it). Saved when chosen (pageSelectRule); with scripts off, a small Set or
// Move button beside the box does the same.
pageSelectRule("select[data-label]", function (box) {
  if (box.options[box.selectedIndex].defaultSelected) return;  // back on the label it had: nothing to save
  formSend(box.form, box.dataset.label ? [["quick", box.dataset.label + ":" + box.value]] : []);  // the table: say which row
});

// Drag and drop on the board: <li data-board-card> cards in <section data-board-column="label key or clear">
// columns. A card dropped on another column gets that label in its own label box, and the card's form is sent,
// as when the box is changed by hand. Only cards with a form can be dragged (none on a locked list, pageFresh);
// keyboard users keep the label box. No drag starts while a press is being saved.
(function () {
  var dragged = null;
  document.addEventListener("dragstart", function (event) {
    dragged = event.target.closest && event.target.closest("[data-board-card]");
    if (!dragged) return;
    if (typeof navPost !== "undefined" && navPost) { event.preventDefault(); dragged = null; return; }
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", "");  // Firefox starts a drag only with some data
    dragged.classList.add("dragging");
  });
  document.addEventListener("dragend", function () {
    if (dragged) dragged.classList.remove("dragging");
    dragged = null;
    document.querySelectorAll("[data-board-column].over").forEach(function (column) { column.classList.remove("over"); });
  });
  function column(event) {
    return dragged && event.target.closest ? event.target.closest("[data-board-column]") : null;
  }
  document.addEventListener("dragover", function (event) {
    var over = column(event);
    if (!over) return;
    event.preventDefault();
    document.querySelectorAll("[data-board-column].over").forEach(function (other) {
      if (other !== over) other.classList.remove("over");
    });
    over.classList.add("over");
  });
  document.addEventListener("drop", function (event) {
    var into = column(event);
    if (!into) return;
    event.preventDefault();
    if (dragged.closest("[data-board-column]") === into) return;  // dropped back on its own column
    var box = dragged.querySelector("select[data-label]");
    box.value = into.dataset.boardColumn;
    formSend(box.form, []);
  });
})();

// The answer of a fetch from this site as JSON, or null when it is not JSON: the session ended and the server sent
// the login page instead (or a refusal, or "not found"), so the caller stops asking.
function jsonOrNull(response) {
  return /json/.test(response.headers.get("Content-Type") || "") ? response.json() : null;
}

// "On it": a lead's page tells the server every 20 s that this person is working on the lead: <form data-here="url">
// (the Log form, or the Edit details form). Everyone else then sees who has it, and cannot save there. One beat per
// lead page: a live refresh that redraws the form does not restart it, it reads the form afresh at each beat.
// - Someone else has it (two opened it at once, or they pressed Take over): the form gets data-lost (a refresh then
//   never redraws it), its buttons are switched off, a line says so and "Take over" is shown. What was typed stays.
// - A page drawn look only (data-look: its boxes are off, nothing is typed in it) keeps asking; once the lead is free
//   it is this person's, and the page is drawn again with its boxes on.
// - Too many beats this hour (429): it goes on beating, and says the others may see the lead as free meanwhile.
// - The answer is not JSON (logged out, or the lead was deleted): it stops, and says so.
// - Only a form the server drew in this drawing for the person sends "first": not one a press on the same page kept
//   (nav.js marks it navOld), and a lost one never beats again. A form that appears by a refresh (a lock lifted)
//   starts to beat once the person presses a key, clicks or moves into the page.
// - "Look only" is the page's start: a page drawn to work in that a refresh redrew look only (taken over) goes the
//   lost way at its next answer, so it never claims the lead back. A look-only page a refresh opened is no longer one.
pagePart(function (fresh) {
  var form = document.querySelector("main form[data-here]");
  if (!form) return null;
  var url = form.dataset.here, key = 'main form[data-here="' + url + '"]', main = document.querySelector("main");
  if (form.hasAttribute("data-lost")) return { key: key, stop: function () {} };
  var first = fresh && !form.navOld, look = form.hasAttribute("data-look"), stopped = false, timer = null;
  function say(text) {
    var line = form.querySelector(".here-line");
    if (!line) {
      line = document.createElement("p");
      line.className = "flash error here-line";
      line.setAttribute("role", "alert");
      form.insertBefore(line, form.querySelector("h2, .cells-form"));
    }
    line.textContent = text;
  }
  function beat() {
    form = document.querySelector(key);
    if (stopped || !form) return;
    var token = form.querySelector('input[name="csrfmiddlewaretoken"]').value, take = form.querySelector("[data-take]");
    look = look && form.hasAttribute("data-look");
    var body = new FormData();
    body.append("csrfmiddlewaretoken", token);
    if (first) body.append("first", "1");  // a page drawn afresh: an old "taken over" no longer holds it back
    first = false;
    fetch(url, { method: "POST", body: body, headers: { "X-CSRFToken": token } })
      .then(function (response) {
        if (stopped) return undefined;
        if (response.status !== 429) return jsonOrNull(response);
        if (!look) say("LeadWeb could not tell the others that you are on this lead (too many lead pages open), so it may show as free to them. Close the lead pages you are not using.");
        return undefined;  // asked again at the next beat
      })
      .then(function (answer) {
        if (stopped || answer === undefined) return;
        if (answer === null) {
          clearInterval(timer);
          if (!look) say("LeadWeb can no longer tell the others that you are on this lead (you may have been logged out, or the lead was deleted). Copy what you typed before you reload this page.");
          return;
        }
        if (answer.mine) {
          if (look) { clearInterval(timer); pageReload(); return; }
          var line = form.querySelector(".here-line");
          if (line) line.remove();  // a "too many" line from before: the beats get through again
          return;
        }
        if (look) {  // still someone else's: the banner keeps their name and time
          var banner = document.querySelector(".on-it-banner b");
          if (banner) banner.textContent = answer.name + " is working on this lead since " + answer.since + " (Nepal time).";
          return;
        }
        clearInterval(timer);  // someone else has the lead: no more beats from this page
        form.setAttribute("data-lost", "");
        say((answer.taken ? answer.name + " took over this lead at " + answer.since + "."
          : answer.name + " is working on this lead since " + answer.since + " (Nepal time).") +
          " Nothing more can be saved here; what you typed is still on the page." +
          (take ? " “Take over” under the form makes it yours, with what you typed." : ""));
        form.querySelectorAll("button").forEach(function (button) { button.disabled = button !== take; });
        if (take) take.hidden = false;
      })
      .catch(function () { /* the server could not be reached: the next beat tries again */ });
  }
  function go() {
    wake(false);
    beat();
    timer = setInterval(beat, 20000);
  }
  function wake(on) {
    ["keydown", "pointerdown", "focusin"].forEach(function (type) {
      if (on) main.addEventListener(type, go, true); else main.removeEventListener(type, go, true);
    });
  }
  if (fresh) go(); else wake(true);
  return { key: key, stop: function () { stopped = true; clearInterval(timer); wake(false); } };
});

// Live labels of the lead table: <table data-live="url">. Every 5 s while the tab is in view, it asks for the labels
// and "on it" of the rows on screen and changes each row's label box, colour and tag in place (never a box that has
// the keyboard), also while rows are ticked and the rest of the table waits (live.js). It stops when the session has
// ended. The board is refreshed with the rest of its page by live.js.
pagePart(function () {
  var table = document.querySelector("main table[data-live]");
  if (!table) return null;
  var url = table.dataset.live, stopped = false, timer = setInterval(ask, 5000);
  function paint(element, colour) {
    if (!element) return;
    Array.prototype.slice.call(element.classList).forEach(function (name) {
      if (name.indexOf("c-") === 0) element.classList.remove(name);
    });
    element.classList.toggle("lab", !!colour);
    if (colour) element.classList.add("c-" + colour);
  }
  function rows(answer) {
    Object.keys(answer.leads).forEach(function (pk) {
      var lead = answer.leads[pk], value = lead.label || "clear";
      var select = document.querySelector('select[data-label="' + pk + '"]');
      if (select && select !== document.activeElement && select.querySelector('option[value="' + value + '"]')) {
        Array.prototype.forEach.call(select.options, function (option) { option.defaultSelected = option.value === value; });
        select.value = value;
        paint(select, lead.colour);
        paint(select.closest("tr"), lead.colour);
      }
      var tag = document.querySelector('[data-on="' + pk + '"]');
      if (tag) tag.textContent = !lead.on ? "" : lead.by === answer.me ? "You" : lead.on + " on it";
    });
  }
  function stop() { stopped = true; clearInterval(timer); }
  function ask() {
    if (stopped || document.visibilityState !== "visible") return;
    var ids = Array.prototype.map.call(document.querySelectorAll("select[data-label]"), function (box) { return box.dataset.label; });
    if (!ids.length) return;
    fetch(url + "?ids=" + ids.join(","), { headers: { Accept: "application/json" } })
      .then(jsonOrNull)
      .then(function (answer) {
        if (stopped) return;
        var who = document.querySelector(".foot [data-who]");  // the account this page names
        if (!answer || !who || String(answer.me) !== who.getAttribute("data-who")) { stop(); return; }  // or another one's
        rows(answer);
      })
      .catch(function () { /* the server could not be reached: ask again in 5 s */ });
  }
  return { key: "main table[data-live]", stop: stop };
});

pageFresh(document);
pageStart(true);
