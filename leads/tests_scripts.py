"""Build 11: static checks of LeadWeb's own scripts (leads/static/leads/*.js). They write no HTML as text, run no
strings, talk only to this site, agree with the server on their headers and with the templates on their marks."""

import re
import shutil
import subprocess
from pathlib import Path

from django.test import SimpleTestCase

from leadweb.security import MARK_HEADER, SCRIPT_HEADER

HERE = Path(__file__).resolve().parent
SCRIPTS = sorted((HERE / "static" / "leads").glob("*.js"))
JSTESTS = sorted((HERE / "jstests").glob("*.test.mjs"))  # run by node, outside static/ so never served
TEMPLATES = "\n".join(path.read_text() for path in sorted((HERE / "templates").rglob("*.html")))


def source(name):
    return (HERE / "static" / "leads" / name).read_text()


def function(text, name, indent=""):
    """The whole of one function in a script, from its first line to its closing brace."""
    return re.search(rf"\n{indent}function {name}\(.*?\n{indent}\}}", text, re.S).group(0)


class ScriptTests(SimpleTestCase):
    def test_the_three_scripts_are_there(self):
        self.assertEqual([path.name for path in SCRIPTS], ["app.js", "live.js", "nav.js"])

    def test_scripts_write_no_html_and_run_no_strings(self):
        banned = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|createContextualFragment|"
                            r"\beval\(|new Function|set(?:Timeout|Interval)\(\s*[\"'`]|setHTMLUnsafe|parseHTMLUnsafe|srcdoc|javascript:")
        for path in SCRIPTS:
            self.assertEqual(banned.findall(path.read_text()), [], path.name)

    def test_scripts_talk_only_to_this_site(self):  # X16, X18: no other address, no push channel, nothing kept
        banned = re.compile(r"https?://|WebSocket|EventSource|serviceWorker|localStorage|caches\.")
        for path in SCRIPTS:
            self.assertEqual(banned.findall(path.read_text()), [], path.name)

    def test_scripts_and_server_agree_on_the_headers(self):
        nav, live = source("nav.js"), source("live.js")
        self.assertIn(f'"{SCRIPT_HEADER}": "nav"', nav)
        self.assertIn(f'"{SCRIPT_HEADER}": "live"', live)
        self.assertIn(f'"{MARK_HEADER}"', live)
        self.assertIn(f'"{MARK_HEADER}"', nav)  # a page drawn by nav.js hands its mark to live.js

    def test_answers_are_parsed_and_addresses_checked(self):
        nav, live = source("nav.js"), source("live.js")
        parse = re.search(r"function navParse\(text\) \{(.*?)\n\}", nav, re.S).group(1)
        self.assertIn("new DOMParser().parseFromString(text, \"text/html\")", parse)
        self.assertIn("navParse(", live)  # live.js parses through the same function
        self.assertFalse("new DOMParser" in live, "live.js parses only through navParse")
        body = re.search(r"function navWrite\(push, url, y\) \{(.*?)\n\}", nav, re.S).group(1)
        self.assertTrue(body.strip().startswith("if (!navSameOrigin(url)) return;"), body)
        for path in SCRIPTS:
            text = path.read_text().replace(body, "")
            self.assertNotRegex(text, r"(pushState|replaceState)\(", path.name)  # only navWrite writes the address bar

    def test_every_data_mark_the_scripts_use_is_drawn_or_set(self):
        everything = "\n".join(path.read_text() for path in SCRIPTS)
        used = set(re.findall(r"\[data-([a-z-]+)", everything))
        self.assertGreater(len(used), 10)
        for mark in sorted(used):
            drawn = re.search(rf"\bdata-{mark}\b", TEMPLATES)
            camel = re.sub(r"-([a-z])", lambda found: found.group(1).upper(), mark)
            set_here = re.search(rf'(?:set|toggle)Attribute\("data-{mark}"|dataset\.{camel}\s*=', everything)
            self.assertTrue(drawn or set_here, f"data-{mark} is looked for but never drawn or set")

    def test_scripts_are_valid_javascript(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for path in SCRIPTS:
            checked = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=60)
            self.assertEqual(checked.returncode, 0, f"{path.name}: {checked.stderr}")

    def test_the_scripts_own_logic_passes_its_node_tests(self):  # leads/jstests: merge, dirty check, answers, account
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        self.assertEqual([path.name for path in JSTESTS], ["engine.test.mjs", "merge.test.mjs", "refresh.test.mjs", "samepage.test.mjs"])
        for path in JSTESTS:
            ran = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=120)
            self.assertEqual(ran.returncode, 0, f"{path.name}:\n{ran.stdout[-3000:]}\n{ran.stderr[-3000:]}")
            self.assertRegex(ran.stdout, r"cases passed\n$", path.name)

    def test_scripts_stay_under_500_lines(self):
        for path in [*SCRIPTS, *(HERE / "jstests").glob("*.mjs")]:
            self.assertLess(len(path.read_text().splitlines()), 500, path.name)

    def test_scripts_set_no_inline_style(self):  # CSP: classes and the hidden attribute only
        for path in SCRIPTS:
            self.assertEqual(re.findall(r"\.style\b|cssText|setAttribute\(\s*[\"']style|insertRule", path.read_text()), [], path.name)

    def test_every_fetch_goes_to_an_address_of_this_site(self):  # X03, 23: a new fetch must be added here on purpose
        calls = {path.name: sorted(re.findall(r"\bfetch\((.+?),\s*\{", path.read_text())) for path in SCRIPTS}
        self.assertEqual(calls, {
            "app.js": ["url", 'url + "?ids=" + ids.join(",")'],  # data-here and data-live, drawn by the server
            "live.js": ['base + "?" + query', "location.pathname + location.search"],  # base: the search form's action
            "nav.js": ['"/search/"', "action", "url"],
        })
        nav = source("nav.js")
        for name in ("navGo", "navSend"):  # addresses from links and forms: checked before they are fetched
            body = function(nav, name)
            self.assertLess(body.index("navSameOrigin("), body.index("fetch("), name)
        for path in SCRIPTS:
            self.assertNotRegex(path.read_text(), r"credentials:\s*\"include\"|mode:\s*\"no-cors\"", path.name)

    def test_typing_waits_for_a_pause_and_late_answers_are_dropped(self):
        live, nav = source("live.js"), source("nav.js")
        self.assertEqual(len(re.findall(r"pageTimer\(.*?,\s*300\)", live)), 2)  # the filters and the search box
        self.assertIn("url === liveSent", function(live, "liveFilter"))  # the same filter is not asked for twice
        self.assertIn("seq !== navSeq", function(live, "liveRun"))  # a refresh from before a click is dropped
        self.assertIn("mine !== seq", function(live, "run", "  "))  # an older search answer is dropped
        go = function(nav, "navGo")
        self.assertEqual((go.count("navAnswer("), go.count("if (seq === navSeq) navAnswer(")), (1, 1))  # the newest click wins

    def test_only_the_script_hides_the_filter_buttons(self):
        css = re.sub(r"/\*.*?\*/", "", source("app.css") + source("crm.css"), flags=re.S)
        hiding = [rule.strip() for rule in re.findall(r"([^{}]+)\{[^}]*display:\s*none", css) if re.search(r"button|form", rule)]
        self.assertEqual(hiding, ['.live-filters main form[method="get" i] > button'])
        self.assertIn('document.documentElement.classList.add("live-filters")', source("live.js"))
        self.assertNotIn("live-filters", TEMPLATES)  # so with live.js missing, Apply, Filter and Show stay
