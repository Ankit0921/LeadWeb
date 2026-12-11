// Build 12, fourth review: a press answered on the page it was pressed on (nav.js navShow, "samePage"), on the lead's
// page and the lead table, in the stand-in DOM of tree.mjs. Which part is drawn anew, which is kept, and that a kept
// Log form never offers a follow-up the press took away.
// Run: node leads/jstests/samepage.test.mjs (leads.tests_scripts runs it with the other tests when node is installed)
import assert from "node:assert/strict";
import { SITE, doc, h, page, boot, answer } from "./tree.mjs";

let passed = 0;
async function check(name, body) { await body(); passed += 1; console.log("ok", name); }
const same = (a, b) => assert.deepEqual(a, b);
const texts = (sel) => doc.querySelectorAll(sel).map((node) => node.textContent);
const HERE = "/types/1/leads/1/here/", LEAD = "/types/1/leads/1/";

// The lead page as lead.html draws it: `followups` are [pk, what]; `ticked` the pks the Log form's "Done with" starts
// with; `text` typed into the note; `log: false` draws no Log form; `banner` someone else is on it (look only).
function lead({ followups = [[9, "Ring back"], [10, "Send price"]], ticked = [], text = "", log = true, banner = false, timeline = [] } = {}) {
  const token = () => h("input", { type: "hidden", name: "csrfmiddlewaretoken", value: "t" });
  const note = h("textarea", banner ? { name: "text", disabled: "" } : { name: "text" });
  if (text) note.value = text;
  const done = followups.length ? [h("fieldset", { class: "next" }, h("legend", {}, "Done with"), ...followups.map(([pk, what]) =>
    h("label", { class: "tick" }, h("input", { type: "checkbox", name: "done", value: String(pk), ...(ticked.includes(pk) ? { checked: "" } : {}) }), what)))] : [];
  const form = h("form", { method: "post", action: LEAD, "data-here": HERE }, token(), h("input", { type: "hidden", name: "seen", value: "s" }),
    h("h2", {}, "Log what happened"), note, ...done, h("button", {}, "Save"));
  const items = followups.map(([pk, what]) => h("li", {}, h("span", {}, what),
    h("form", { method: "post", action: `/types/1/followups/${pk}/remove/` }, token(), h("button", {}, "Remove"))));
  return page([h("div", { class: "head" }, h("h1", {}, "No. 1"), h("a", { href: "/types/1/" }, "Lead table")),
    ...(banner ? [h("p", { class: "flash locked on-it-banner" }, "ben is working on this lead")] : []),
    h("div", { class: "record", "data-whole": "" }, h("section", { class: "card stack" }, h("p", {}, "Phone 01632 960 001")),
      h("div", { class: "stack" }, ...(log ? [form] : []),
        h("section", { class: "card stack" }, h("h2", {}, "Open follow-ups"), h("ul", { class: "list" }, ...items)),
        h("section", { class: "card stack" }, h("h2", {}, "Timeline"), h("ol", { class: "timeline" }, ...timeline.map((entry) => h("li", {}, entry))))))]);
}
const removeOf = (pk) => doc.querySelector(`form[action="/types/1/followups/${pk}/remove/"]`);
const removed = (x, pk, tree, to = LEAD) => x.navShow(tree, answer(to), { url: SITE + `/types/1/followups/${pk}/remove/`, how: "push", post: removeOf(pk), hash: "" });
const doneBoxes = () => doc.querySelectorAll('form[data-here] input[name="done"]').map((box) => [box.value, box.checked]);
const said = (tree, text) => { tree.querySelector(".msgs").appendChild(h("p", { class: "flash" }, text)); return tree; };
const selectDetails = (x) => {  // the phone number selected in Details, to copy it into the phone app
  const details = doc.querySelector(".record section");
  x.getSelection = () => ({ isCollapsed: false, rangeCount: 1, getRangeAt: () => ({ intersectsNode: (node) => node.contains(details) }) });
};

await check("1 Save or No answer that worked, pressed with the phone number selected in Details, draws the record anew", () => {
  for (const text of ["", "Rang, no answer"]) {
    const x = boot(lead({ text }), LEAD);  // opened from the board: Save comes back to the lead itself
    selectDetails(x);
    const sent = doc.querySelector("form[data-here]");
    sent.querySelector("button").focus();
    x.navShow(said(lead({ followups: [[9, "Ring back"], [10, "Send price"], [11, "Call again"]], timeline: ["Call · No answer"] }),
      "Saved: No answer. Call again on 12 Dec 2026."), answer(LEAD), { url: SITE + LEAD, how: "push", post: sent, hash: "" });
    same([texts("ul.list li span"), texts(".timeline li"), doc.querySelector("textarea").value, x.navTyped(doc.querySelector("main")), x.liveMark],
      [["Ring back", "Send price", "Call again"], ["Call · No answer"], "", false, "mark-2"]);
  }
});

await check("2 Remove beside a typed note takes that follow-up out of the kept Log form's \"Done with\" too, ticked or not", () => {
  const x = boot(lead({ text: "Spoke, wants a demo", ticked: [9] }), LEAD + "?fu=9&back=home");  // opened from Your day
  removed(x, 9, lead({ followups: [[10, "Send price"]] }), LEAD + "?back=home&qs=&fu=9");
  same([texts("ul.list li span"), doneBoxes(), doc.querySelector("textarea").value], [["Send price"], [["10", false]], "Spoke, wants a demo"]);
  removed(x, 10, lead({ followups: [] }), LEAD + "?back=home&qs=&fu=9");  // the last one: "Done with" goes with it
  same([texts("ul.list li span"), doc.querySelector("form[data-here] fieldset"), doc.querySelector("textarea").value], [[], null, "Spoke, wants a demo"]);
});

await check("3 a press from outside the record answered at the same path with another query draws the page whole (the Divide box)", () => {
  const table = (rows, region) => page([h("div", { class: "head" }, h("h1", {}, "Solar")),
    h("form", { method: "get", class: "bar" }, h("input", { name: "region", value: region })),
    h("details", { class: "give" }, h("form", { method: "post", action: "/types/1/allocate/" }, h("input", { type: "hidden", name: "seen", value: "s" }),
      h("input", { type: "checkbox", name: "pick_2", checked: "" }), h("button", {}, "Divide"))),
    h("form", { method: "post" }, h("input", { type: "hidden", name: "seen", value: "s" }),
      h("table", {}, ...rows.map((n) => h("tr", {}, h("td", {}, h("input", { type: "checkbox", name: "ids", value: n }), n)))))], {});
  const x = boot(table(["1", "2", "3"], "Kent"), "/types/1/?tab=all&region=1");
  doc.querySelector('input[name="ids"]').checked = true;  // a row ticked in the bulk form
  const sent = doc.querySelector('form[action="/types/1/allocate/"]');
  sent.querySelector("button").focus();
  x.navShow(table(["4", "5"], ""), answer("/types/1/?assigned=me"), { url: SITE + "/types/1/allocate/", how: "push", post: sent, hash: "" });
  same([texts("td"), doc.querySelector('input[name="region"]').value, doc.querySelectorAll('input[name="ids"]').map((box) => box.checked)],
    [["4", "5"], "", [false, false]]);  // never the new filter bar over the old rows
});

await check("4 a lost Log form with nothing typed: Remove refused (someone took over) draws the look-only page whole", () => {
  const x = boot(lead(), LEAD);
  doc.querySelector("form[data-here]").setAttribute("data-lost", "");
  removed(x, 9, said(lead({ banner: true }), "ben is working on this lead (since 11:40). Nothing was saved."));
  same([!!doc.querySelector(".on-it-banner"), doc.querySelector("textarea").disabled], [true, true]);
});

await check("5 a Save whose answer cannot be merged is drawn: the form that was sent never holds the page", () => {
  const x = boot(lead({ text: "Spoke, wants a demo" }), LEAD);
  const sent = doc.querySelector("form[data-here]");
  sent.querySelector("button").focus();
  doc.querySelector(".head a").focus();  // the person moved on while the answer was on its way
  x.navShow(said(lead({ banner: true, timeline: ["Call · Spoke"] }), "Saved."), answer(LEAD), { url: SITE + LEAD, how: "push", post: sent, hash: "" });
  same([!!doc.querySelector(".on-it-banner"), texts(".timeline li"), doc.querySelector("textarea").value], [true, ["Call · Spoke"], ""]);
});

console.log(`samepage: ${passed} cases passed`);
