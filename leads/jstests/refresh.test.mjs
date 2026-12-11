// Build 11: the rules that keep the live refresh light and right, on the stand-in page of stage.mjs: no tick from a
// hidden tab, during a press or on top of another tick; a full drawing once a minute; a stop lifted by the next page
// drawn; ticks of "Columns to show" applied once they stop; Back with something typed; a taken-over lead page.
// Run: node leads/jstests/refresh.test.mjs (leads.tests_scripts runs it with the other tests when node is installed)
import assert from "node:assert/strict";
import { flush, same, el, boot, event, json } from "./stage.mjs";

let passed = 0;
async function check(name, body) { await body(); passed += 1; console.log("ok", name); }
const live = () => boot({ mainProps: { attrs: { "data-refresh": "" } } });
const answered = async (sent, status) => { sent.answer(new Response(null, { status })); await flush(); await flush(); };

await check("1 a hidden tab asks nothing, neither the page nor the labels; back in view it asks once, at once", () => {
  const box = el({ tag: "SELECT" }), table = el({ tag: "TABLE" });
  box.dataset.label = "7";
  table.dataset.live = "/types/1/live/";
  const env = boot({ select: { "main table[data-live]": table }, selectAll: { "select[data-label]": [box] }, mainProps: { attrs: { "data-refresh": "" } } });
  env.document.visibilityState = "hidden";
  env.advance(60000);
  assert.equal(env.fetched.length, 0);
  env.document.visibilityState = "visible";
  env.fire("visibilitychange", event());
  same(env.fetched.map((f) => f.url), ["/types/1/?tab=all"]);
});

await check("2 no tick while a press or a page is on its way, and never a second one on top of the first", () => {
  const env = live(), x = env.context;
  x.navPost = {};
  x.liveRun();
  x.navPost = null;
  x.navGetCtl = {};
  x.liveRun();
  x.navGetCtl = null;
  x.navHold = true;
  x.liveRun();
  x.navHold = false;
  assert.equal(env.fetched.length, 0);
  x.liveRun();
  x.liveRun();
  assert.equal(env.fetched.length, 1);
});

await check("3 every 12th tick leaves the mark out: the page is drawn in full about once a minute", async () => {
  const env = live(), x = env.context;
  x.liveMark = "m1";
  for (let tick = 0; tick < 12; tick += 1) {
    env.advance(5000);
    await answered(env.fetched.at(-1), 204);
  }
  same(env.fetched.map((f) => f.options.headers["X-LeadWeb-Mark"] ?? null), [...Array(11).fill("m1"), null]);
});

await check("4 a page that is gone stops the refresh; the next page drawn for the person starts it again", async () => {
  const env = live(), x = env.context;
  x.liveRun();
  await answered(env.fetched[0], 404);
  x.liveRun();
  same([x.liveStopped, env.fetched.length], [true, 1]);
  x.liveDrawn("m2", "push");
  x.liveRun();
  same([env.fetched.length, env.fetched[1].options.headers["X-LeadWeb-Mark"]], [2, "m2"]);
});

await check("5 an import being sent holds the page at most 300 s, gunicorn's timeout", () => {
  const env = live(), x = env.context;
  x.navUpload();
  env.advance(299999);
  assert.equal(x.navHold, true);
  env.advance(1);
  assert.equal(x.navHold, false);
});

await check("6 ticks in Columns to show wait for a pause: one drawing for many; a radio applies at once", () => {
  const env = boot();
  const controls = [{ name: "tab", value: "all" }];
  const form = el({ tag: "FORM", attrs: { method: "get" }, closest: { main: env.main }, action: "/types/1/?tab=all", isConnected: true, controls });
  const tick = el({ tag: "INPUT", matches: ['input[type="checkbox"]'], type: "checkbox", form });
  for (let column = 0; column < 4; column += 1) {
    controls.push({ name: "c", value: String(column) });
    env.fire("change", event({ target: tick }));
    env.advance(200);
  }
  assert.equal(env.fetched.length, 0);
  env.advance(100);
  same(env.fetched.map((f) => f.url), ["/types/1/?tab=all&c=0&c=1&c=2&c=3"]);
  controls[0].value = "labeled";
  env.fire("change", event({ target: el({ tag: "INPUT", matches: ['input[type="radio"]'], type: "radio", form }) }));
  same(env.fetched.map((f) => f.url).at(-1), "/types/1/?tab=labeled&c=0&c=1&c=2&c=3");
});

await check("7 Back several steps with a note typed, then Cancel: back to the entry still drawn; no refresh of another address", () => {
  const typed = { type: "textarea", value: "rang", defaultValue: "", form: { method: "post" } };
  const env = boot({ mainProps: { attrs: { "data-refresh": "" }, qa: { "input, textarea": [typed] } } }), x = env.context;
  const went = [];
  x.history.go = (steps) => went.push(steps);
  x.confirm = () => false;
  x.navIndex = 5;
  env.loc.set("/types/2/");  // the browser is on entry 2 already, chosen from Back's long-press list
  env.fire("popstate", { state: { leadweb: 1, y: 0, i: 2 } }, "window");
  x.liveRun();
  same([went, env.fetched.length], [[3], 0]);
});

await check("8 a lead page drawn to work in, then redrawn look only by a refresh (taken over), stops at the first answer that is not its own", async () => {
  const here = "/types/1/leads/5/here/", key = `main form[data-here="${here}"]`, take = el({ tag: "BUTTON", hidden: true }), save = el({ tag: "BUTTON" });
  const form = (token, more = {}) => Object.assign(el({ tag: "FORM", attrs: { "data-here": here, ...more },
    q: { 'input[name="csrfmiddlewaretoken"]': { value: token }, "[data-take]": take, ".here-line": null }, qa: { button: [save, take] } }), { dataset: { here } });
  let current = form("t1");
  const env = boot({ select: { "main form[data-here]": () => current, [key]: () => current } });
  const sent = () => env.fetched.filter((f) => f.url === here);
  current = form("t2", { "data-look": "" });  // ben pressed Take over; asha's 5-s refresh drew her page look only
  env.advance(20000);
  sent()[1].answer(json({ mine: false, name: "ben", since: "11:42", taken: true }));
  await flush(); await flush();
  assert.equal(current.hasAttribute("data-lost"), true);
  env.advance(600000);
  assert.equal(sent().length, 2);  // no more beats: it never claims the lead back once ben has moved on
});

console.log(`refresh: ${passed} cases passed`);
