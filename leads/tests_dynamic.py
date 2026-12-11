"""Build 11, the live site (leadweb.security.ScriptRequestMiddleware): what the server does for requests from
LeadWeb's own scripts. A re-read (X-LeadWeb: live) changes nothing anywhere and answers 204 when nothing changed; a
person's click sent by the script (X-LeadWeb: nav) behaves like a plain one; every page still works without them."""

import contextlib
import datetime
import re
from html.parser import HTMLParser
from unittest import mock

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.cache import caches
from django.db import connection
from django.db.models import Max
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from leadweb.security import LIVE_PAGES, LOGGED_OUT, MARK_HEADER, SCRIPT_HEADER, change_mark

from . import presence
from .models import Activity, AuditLog, ClientType, FollowUp, Lead, Pin
from .tests import LOGIN, PASSWORD, Client
from .tests_live import OnItBase

SCRIPTS = re.compile(r'<script src="/static/leads/(app|nav|live)\.js(\?v=\d+)?" defer></script>')
POLICY = "default-src 'self'; base-uri 'none'; object-src 'none'; form-action 'self'; frame-ancestors 'none'"  # build 10's
TOKEN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class Page(HTMLParser):
    """A drawn page as a tree of {tag, attrs, kids, text}: enough to look at the parts the scripts take from it."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self, answer):
        super().__init__()
        self.html = answer.content.decode()
        self.root = {"tag": "", "attrs": {}, "kids": [], "text": ""}
        self.stack = [self.root]
        self.feed(self.html)

    def handle_starttag(self, tag, attrs):
        node = {"tag": tag, "attrs": {name: value or "" for name, value in attrs}, "kids": [], "text": ""}
        self.stack[-1]["kids"].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        tags = [node["tag"] for node in self.stack]
        if tag in tags[1:]:
            del self.stack[len(tags) - 1 - tags[::-1].index(tag):]

    def handle_data(self, data):
        self.stack[-1]["text"] += data

    def all(self, tag=None, cls=None, root=None):
        found, todo = [], list((root or self.root)["kids"])
        while todo:
            node = todo.pop(0)
            if (tag is None or node["tag"] == tag) and (cls is None or cls in node["attrs"].get("class", "").split()):
                found.append(node)
            todo[:0] = node["kids"]
        return found

    def parts(self):
        """What live.js pairs when it merges (liveKey: tag, id, class) under main and the menu, and every id."""
        menu = self.all("nav", root=self.all("aside", "menu")[0])[0]
        keys = [[(n["tag"], n["attrs"].get("id"), n["attrs"].get("class")) for n in p["kids"]] for p in (self.all("main")[0], menu)]
        return keys, [node["attrs"]["id"] for node in self.all() if "id" in node["attrs"]]


class DynamicTests(OnItBase):
    def setUp(self):
        super().setUp()
        FollowUp.objects.create(lead=self.one, user=self.a, due=timezone.localdate(), what="Ring back")
        self.table = f"{self.url}?assigned="
        self.board = reverse("board", args=[self.type.pk])
        self.pages = {  # one address for each name in LIVE_PAGES
            "home": reverse("home"), "leads": self.table, "setup": reverse("setup", args=[self.type.pk]),
            "lead": self.page, "board": self.board, "followups": reverse("followups"), "dashboard": reverse("dashboard"),
            "search": reverse("search") + "?q=ab", "activity": reverse("activity"), "users": reverse("users"),
            "labels": reverse("labels"),
        }
        self.assertEqual(self.pages.keys(), LIVE_PAGES)
        self.get(self.table)  # shows the import's message, so each test starts with none waiting

    # (OnItBase uses self.live for the /live/ address, so the helper has another name.)
    def ask(self, url, kind="live", client=None, mark=None, post=None):
        headers = {SCRIPT_HEADER: kind, **({MARK_HEADER: mark} if mark else {})}
        client = client or self.client
        if post is not None:
            return client.post(url, post, secure=True, headers=headers)
        return client.get(url, secure=True, headers=headers)

    def bulk(self, client=None, kind=None):
        data = {"bulk": "1", "scope": "selected", "ids": [self.one.pk], "status": "closed", "qs": "assigned="}
        return self.ask(self.url, kind, client, post=data) if kind else self.post(self.url, data, client=client)

    def state(self):
        return (Lead.objects.count(), Activity.objects.count(), FollowUp.objects.count(), AuditLog.objects.count(),
                Pin.objects.count(), Lead.objects.aggregate(Max("changed_at")), presence.holders([self.one.pk, self.lead(2).pk]))

    def frame(self, answer, name):
        """What nav.js needs to draw a page in place (navFramed), each there once; the ids unique; our scripts only."""
        page = Page(answer)
        self.assertIn("app", page.all("body")[0]["attrs"]["class"].split(), name)
        mains, menus, tops = page.all("main"), page.all("aside", "menu"), page.all("header", "top")
        self.assertEqual((len(mains), len(menus), len(tops)), (1, 1, 1), name)
        first = mains[0]["kids"][0]
        self.assertEqual((first["tag"], first["attrs"].get("class"), first["attrs"].get("role")), ("div", "msgs", "status"), name)
        self.assertEqual((len(page.all("nav", root=menus[0])), len(page.all("form", "find", root=tops[0]))), (1, 1), name)
        ids = page.parts()[1]
        self.assertEqual(sorted({i for i in ids if ids.count(i) > 1}), [], name)
        tags = re.findall(r"<script\b[^>]*>(?:</script>)?", page.html)
        self.assertEqual([SCRIPTS.fullmatch(tag) and SCRIPTS.fullmatch(tag).group(1) for tag in tags], ["app", "nav", "live"], name)
        self.assertNotRegex(page.html, r"<[a-z][^>]*\s(on[a-z]+|style)=", name)
        return page

    def test_a_refresh_leaves_the_message_for_the_page_the_person_sees(self):
        self.assertEqual(self.bulk().status_code, 302)  # not followed: its message waits in the cookie
        refresh = self.ask(self.table)
        self.assertEqual(refresh.status_code, 200)
        self.assertNotContains(refresh, "Changed 1 rows.")
        self.assertEqual(dict(refresh.cookies), {})
        self.assertEqual(self.said(self.get(self.table)), "Changed 1 rows.")

    def test_a_refresh_sets_no_cookie_and_leaves_the_session_expiry_alone(self):
        self.assertFalse(settings.SESSION_SAVE_EVERY_REQUEST)
        key = self.client.session.session_key
        before = Session.objects.get(session_key=key).expire_date
        with mock.patch("django.utils.timezone.now", return_value=timezone.now() + datetime.timedelta(hours=2)):
            for name, url in self.pages.items():
                answer = self.ask(url)
                self.assertEqual((answer.status_code, dict(answer.cookies)), (200, {}), name)
                same = self.ask(url, mark=answer[MARK_HEADER])
                self.assertEqual((same.status_code, same.content, dict(same.cookies)), (204, b"", {}), name)
        self.assertEqual(Session.objects.get(session_key=key).expire_date, before)

    def test_a_refresh_changes_nothing_and_claims_nothing(self):
        before = self.state()
        for name, url in self.pages.items():
            self.assertEqual(self.ask(url).status_code, 200, name)
            self.assertEqual(self.ask(url, client=self.ben).status_code, 200, name)
        self.assertEqual(self.state(), before)
        self.assertEqual(presence.holders([self.one.pk]), {})  # the lead page was read twice and nobody is on it

    def test_a_refresh_of_a_table_drawn_for_everyone_stays_on_everyone(self):
        Lead.objects.filter(pk=self.one.pk).update(assigned_to=self.a)
        before = self.state()
        refresh = self.ask(self.url)
        self.assertEqual(refresh.status_code, 200)  # not sent to "Mine": the page on screen is redrawn as it is
        self.assertEqual(self.state(), before)
        plain, nav = self.get(self.url), self.ask(self.url, "nav")
        self.assertEqual((plain.status_code, nav.status_code), (302, 302))
        self.assertEqual(plain["Location"], nav["Location"])
        self.assertIn("assigned=", plain["Location"])

    def test_only_pages_safe_to_repeat_answer_a_refresh(self):
        before = self.state()
        self.assertEqual(self.ask(reverse("lead_next", args=[self.type.pk, self.one.pk])).status_code, 400)
        refused = [
            reverse("lead_add", args=[self.type.pk]), self.edit_url, reverse("password"),
            reverse("user_password", args=[self.b.pk]), f"{self.live}?ids={self.one.pk}", reverse("copy", args=[self.type.pk]),
            reverse("activity") + "?page=2",
        ]
        for url in refused:
            self.assertEqual(self.ask(url).status_code, 400, url)
        self.assertEqual(self.ask(reverse("activity") + "?page=1").status_code, 200)
        sent = self.ask(self.url, post={"quick": f"{self.one.pk}:closed"})
        self.assertEqual(sent.status_code, 400)
        self.assertEqual(self.lead(1).status, "")
        for url in (self.table, self.page, reverse("home")):
            self.assertEqual(self.ask(url, "junk").status_code, 400, url)
        self.assertEqual(self.ask(self.url, "junk", post={"quick": f"{self.one.pk}:closed"}).status_code, 400)
        self.assertEqual(self.lead(1).status, "")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.said(self.get(self.table)), "")  # no message was added for a page nobody sees

    def test_signed_out_the_scripts_get_401_and_nothing_else(self):
        out, mark = Client(), change_mark()
        answers = [self.ask(self.table, client=out), self.ask(self.table, client=out, mark=change_mark()),
                   self.ask(self.table, "nav", out), self.bulk(out, "nav")]
        for answer in answers:
            self.assertEqual((answer.status_code, answer.content, dict(answer.cookies)), (401, b"", {}))
            self.assertNotIn(MARK_HEADER, answer)  # how much the household saves is not told to a device without an account
        self.assertNotIn("messages", out.cookies)
        self.assertEqual(self.lead(1).status, "")
        self.assertRedirects(self.get(self.table, client=out), f"{LOGIN}?next={self.url}%3Fassigned%3D", fetch_redirect_response=False)
        posted = self.bulk(out)
        self.assertEqual(posted.status_code, 302)
        self.assertTrue(posted["Location"].startswith(LOGIN))
        self.assertContains(self.get(posted["Location"], client=out), LOGGED_OUT)
        self.assertEqual(change_mark(), mark)  # so its presses cannot make every open page draw itself again

    def test_a_page_names_its_account_so_the_scripts_take_nothing_from_another_accounts_page(self):
        browser, origin = Client(enforce_csrf_checks=True), {"Origin": "https://testserver"}  # both tabs: one cookie jar

        def login(name):
            door = browser.get(LOGIN, secure=True).content.decode()
            sent = {"username": name, "password": PASSWORD, "csrfmiddlewaretoken": TOKEN.search(door).group(1)}
            self.assertEqual(browser.post(LOGIN, sent, secure=True, headers=origin).status_code, 302)

        login("asha")
        tab = browser.get(self.page, secure=True)  # tab 1: asha's lead page
        self.assertContains(tab, f'<p class="who" data-who="{self.a.pk}" title="Signed in as asha">')
        old = TOKEN.search(tab.content.decode()).group(1)
        browser.post(reverse("logout"), {"csrfmiddlewaretoken": old}, secure=True, headers=origin)  # tab 2
        login("ben")
        before = Activity.objects.count()
        sent = {"kind": "call", "text": "rang", "csrfmiddlewaretoken": old}
        self.assertEqual(browser.post(self.page, sent, secure=True, headers={**origin, SCRIPT_HEADER: "nav"}).status_code, 403)
        # navRecover's quiet read and live.js's re-read come back drawn for ben: the scripts see that it is not the
        # account tab 1 names, so they take no token and merge nothing (leads/jstests), and tab 1 saves nothing.
        for url in (reverse("search"), self.page):
            self.assertContains(browser.get(url, secure=True, headers={SCRIPT_HEADER: "live"}), f'data-who="{self.b.pk}"')
        self.assertEqual((Activity.objects.count(), presence.holders([self.one.pk])), (before, {}))
        again = browser.get(self.page, secure=True)  # reloaded: the page and its menu name ben
        self.assertContains(again, f'data-who="{self.b.pk}"')
        self.assertContains(again, "Signed in as <b>ben</b>")

    def test_refreshable_pages_say_so_and_the_rest_do_not(self):
        for name, url in self.pages.items():
            page = self.get(url)
            self.assertEqual(page.status_code, 200, name)
            self.assertContains(page, "<main>" if name == "search" else "<main data-refresh>", msg_prefix=name)
        plain = [self.get(url) for url in (reverse("lead_add", args=[self.type.pk]), self.edit_url, reverse("password"))]
        plain.append(self.log(kind="meeting", result="spoke", text="x"))  # refused: drawn again with what was typed
        plain.append(self.post(self.take, {"kind": "call", "text": "typed"}))
        plain.append(self.post(reverse("copy", args=[self.type.pk]), {"scope": "selected", "ids": [self.one.pk], "qs": ""}))
        for page in plain:
            self.assertContains(page, "<main>")
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.a)
        refused = strict.post(reverse("users"), {"username": "eve"}, secure=True)
        self.assertContains(refused, "<main>", status_code=403)

    def test_messages_sit_in_their_own_box(self):
        self.bulk()
        self.assertContains(self.get(self.table), '<div class="msgs" role="status"><p class="flash success">Changed 1 rows.</p></div>')
        self.bulk()
        self.assertContains(self.ask(self.table), '<div class="msgs" role="status"></div>')

    def test_every_answer_to_the_scripts_keeps_the_security_headers(self):
        fresh = self.ask(self.table)
        answers = {
            "live 200": fresh, "live 204": self.ask(self.table, mark=fresh[MARK_HEADER]),
            "live 400 not listed": self.ask(self.edit_url), "live 400 junk": self.ask(self.table, "junk"),
            "live 401": self.ask(self.table, client=Client()), "nav 401": self.ask(self.table, "nav", Client()),
        }
        for name, answer in answers.items():
            self.assertIn("Content-Security-Policy", answer, name)
            self.assertEqual(answer["X-Frame-Options"], "DENY", name)
            self.assertIn("no-store", answer["Cache-Control"], name)
            self.assertEqual(answer["X-Content-Type-Options"], "nosniff", name)
        self.assertEqual([answer.status_code for answer in answers.values()], [200, 204, 400, 400, 401, 401])

    def test_an_unchanged_page_is_answered_204_without_drawing(self):
        fresh = self.ask(self.table)
        mark = fresh[MARK_HEADER]
        self.assertEqual(fresh.status_code, 200)
        with CaptureQueriesContext(connection) as queries:
            same = self.ask(self.table, mark=mark)
        self.assertEqual((same.status_code, same.content, dict(same.cookies)), (204, b"", {}))
        self.assertLessEqual(len(queries), 2)  # the session and the user
        self.assertEqual(self.ask(self.table, mark="0.0").status_code, 200)  # another drawing: drawn again
        self.assertEqual(self.ask(self.table, "nav")[MARK_HEADER], mark)
        self.assertNotIn(MARK_HEADER, self.get(self.table))

    def test_a_change_moves_the_mark_and_a_beat_does_not(self):
        mark = self.ask(self.table)[MARK_HEADER]
        self.beat()
        self.ask(self.page)
        self.get(self.table)
        self.assertEqual(self.ask(self.table, mark=mark).status_code, 204)
        self.post(self.url, {"quick": f"{self.lead(2).pk}:closed"})
        moved = self.ask(self.table, mark=mark)
        self.assertEqual(moved.status_code, 200)
        mark = moved[MARK_HEADER]
        refused = self.post(self.url, {"noop": "1"})  # Enter in a box: nothing done, a message instead
        self.assertEqual(refused.status_code, 302)
        self.assertEqual(self.ask(self.table, mark=mark).status_code, 200)

    def test_a_person_request_from_the_script_behaves_like_a_plain_one(self):
        Lead.objects.filter(pk=self.lead(2).pk).update(assigned_to=self.a)
        self.assertEqual(self.ask(self.url, "nav")["Location"], self.get(self.url)["Location"])
        plain, nav = self.bulk(), self.bulk(kind="nav")
        self.assertEqual((plain.status_code, nav.status_code), (302, 302))
        self.assertEqual(plain["Location"], nav["Location"])
        shown = self.ask(nav["Location"], "nav")
        self.assertEqual(self.said(shown), "Changed 1 rows. Changed 1 rows.")  # both presses' messages, as without
        self.assertEqual(dict(self.ask(self.here, "nav", post={}).json()), self.beat())

    def test_pages_load_only_our_three_scripts(self):
        urls = [*self.pages.values(), reverse("lead_add", args=[self.type.pk]), self.edit_url, reverse("password")]
        for url in urls:
            html = self.get(url).content.decode()
            tags = re.findall(r"<script\b[^>]*>(?:</script>)?", html)
            self.assertEqual([SCRIPTS.fullmatch(tag).group(1) if SCRIPTS.fullmatch(tag) else tag for tag in tags],
                             ["app", "nav", "live"], url)
            self.assertNotRegex(html, r"<[a-z][^>]*\son[a-z]+=", url)
            self.assertNotIn('style="', html, url)

    def test_every_page_still_works_without_the_scripts(self):
        table, board = self.get(self.table), self.get(self.board)
        for page in (table, board):
            self.assertContains(page, "<button>Apply</button>")
        self.assertContains(self.get(reverse("home")), "<button>Filter</button>")
        for url in (reverse("followups"), reverse("dashboard")):
            self.assertContains(self.get(url), "<button>Show</button>")
        self.assertContains(table, f'<noscript><button name="quick_row" value="{self.one.pk}" class="chip">Set</button></noscript>')
        self.assertContains(board, '<noscript><button class="chip">Move</button></noscript>')
        for label in ("Download CSV</button>", "Download Excel</button>", "Full report (Excel)</button>"):
            self.assertRegex(table.content.decode(), r"data-reload>" + re.escape(label))
        self.assertRegex(self.get(reverse("home")).content.decode(), r'<form method="post" action="[^"]+" enctype="multipart/form-data" class="stack" data-reload>')
        self.assertRegex(self.get(self.pages["setup"]).content.decode(), r'<form method="post" action="[^"]+" enctype="multipart/form-data" class="stack" data-reload>')
        self.assertContains(self.get(self.page), '<div class="record" data-whole>')
        self.assertContains(table, f'<form method="get" action="{reverse("search")}" class="find" role="search">')

    def test_every_page_the_scripts_draw_has_one_frame_and_its_parts_keep_their_place(self):
        for name, url in self.pages.items():
            drawn = self.frame(self.get(url), name)
            self.assertEqual(Page(self.ask(url)).parts(), drawn.parts(), name)  # a refresh pairs part with part
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.a)
        answers = {
            "add": self.get(reverse("lead_add", args=[self.type.pk])), "edit": self.get(self.edit_url),
            "password": self.get(reverse("password")), "user password": self.get(reverse("user_password", args=[self.b.pk])),
            "refused log": self.ask(self.page, "nav", post={"kind": "meeting", "result": "spoke", "text": "x"}),
            "take": self.ask(self.take, "nav", post={"kind": "call", "text": "typed"}),
            "copy": self.ask(reverse("copy", args=[self.type.pk]), "nav", post={"scope": "selected", "ids": [self.one.pk], "qs": ""}),
            "not saved": strict.post(reverse("users"), {"username": "eve"}, secure=True, headers={SCRIPT_HEADER: "nav"}),
        }
        for name, answer in answers.items():
            self.assertIn(answer.status_code, (200, 403), name)
            self.frame(answer, name)
        door = Page(self.get(LOGIN, client=Client()))  # never drawn in place: no frame, no script
        self.assertEqual((door.all("body")[0]["attrs"]["class"], door.all("aside")), ("door", []))
        self.assertNotIn("<script", door.html)

    def test_live_filters_take_over_only_the_apply_buttons_of_the_pages_own_get_forms(self):
        found = {}
        for name, url in self.pages.items():
            page = Page(self.get(url))
            self.assertNotIn("live-filters", page.html, name)  # set by live.js: without it, Apply, Filter and Show stay
            for form in page.all("form", root=page.all("main")[0]):
                if form["attrs"].get("method", "").lower() != "get":
                    continue
                direct = [kid for kid in form["kids"] if kid["tag"] == "button"]
                self.assertEqual(page.all("button", root=form), direct, name)  # the CSS hides only children of the form
                self.assertNotIn("action", form["attrs"], name)  # it filters the page on screen
                found.setdefault(name, []).extend(button["text"] for button in direct)
        self.assertEqual(found, {"home": ["Filter"], "leads": ["Apply"], "board": ["Apply"], "followups": ["Show"], "dashboard": ["Show"]})

    def test_presses_sent_by_the_script_get_answers_it_can_draw(self):
        mark = self.ask(self.table)[MARK_HEADER]
        sent = self.ask(self.url, "nav", post={"quick": f"{self.one.pk}:closed", "qs": "assigned="})
        self.assertEqual((sent.status_code, self.lead(1).status), (302, "closed"))
        saved = self.ask(sent["Location"], "nav")  # fetch follows it with the same header
        self.assertContains(saved, "<main data-refresh>")  # the table again, which then re-reads itself
        self.assertNotEqual(saved[MARK_HEADER], mark)  # the others' pages draw again
        self.assertEqual(self.ask(self.table, mark=saved[MARK_HEADER]).status_code, 204)
        refused = self.ask(self.page, "nav", post={"kind": "meeting", "result": "spoke", "text": "typed words"})
        self.assertContains(refused, "typed words</textarea>")
        self.assertContains(refused, "<main>")  # drawn at the POST address: never re-read by itself
        self.assertIn(MARK_HEADER, refused)

    def test_a_press_from_a_page_older_than_the_login_is_refused_then_saved_with_the_token_of_a_quiet_read(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.a)
        old = TOKEN.search(strict.get(self.page, secure=True).content.decode()).group(1)
        strict.cookies[settings.CSRF_COOKIE_NAME] = "a" * 32  # a login in another tab: a new secret in the cookie
        sent = {"kind": "call", "text": "rang"}
        nav = {SCRIPT_HEADER: "nav", "Origin": "https://testserver"}
        before = Activity.objects.count()
        refused = strict.post(self.page, {**sent, "csrfmiddlewaretoken": old}, secure=True, headers=nav)
        self.assertEqual(refused.status_code, 403)
        self.frame(refused, "not saved")  # nav.js keeps what was typed (recover), it does not draw this
        quiet = strict.get(reverse("search"), secure=True, headers={SCRIPT_HEADER: "live"})  # navRecover's read
        self.assertEqual((quiet.status_code, dict(quiet.cookies)), (200, {}))
        again = strict.post(self.page, {**sent, "csrfmiddlewaretoken": TOKEN.search(quiet.content.decode()).group(1)},
                            secure=True, headers=nav)
        self.assertEqual((again.status_code, Activity.objects.count()), (302, before + 1))
        self.assertEqual(Client().get(reverse("search"), secure=True, headers={SCRIPT_HEADER: "live"}).status_code, 401)

    def test_a_lead_of_another_client_type_or_a_deleted_list_is_refused_to_the_scripts(self):
        other = ClientType.objects.create(name="Wind", columns=["Name"])
        stranger = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, region=other.regions.create(name="Kent"))
        wrong = reverse("lead", args=[self.type.pk, stranger.pk])
        answers = [self.ask(wrong), self.ask(wrong, "nav"), self.ask(wrong, "nav", post={"kind": "call", "text": "x"}),
                   self.ask(reverse("here", args=[self.type.pk, stranger.pk]), "nav", post={})]
        board = reverse("board", args=[other.pk])
        self.assertEqual(self.ask(board).status_code, 200)
        other.delete()
        answers.append(self.ask(board))
        for answer in answers:
            self.assertEqual(answer.status_code, 404)
            self.assertNotIn(b"<main", answer.content)  # nothing to draw: the script says it is no longer there
            self.assertNotIn(b"Zed", answer.content)
        self.assertEqual((presence.holders([stranger.pk]), Activity.objects.count()), ({}, 0))

    def test_a_refresh_writes_no_row_no_session_and_no_cache_entry(self):
        self.beat()  # asha is on No. 1, so ben's refresh of it draws it look only
        claim = presence.holders([self.one.pk])
        backend = caches["default"]
        writers = ("set", "add", "delete", "incr", "decr", "set_many", "delete_many", "touch", "clear")
        with CaptureQueriesContext(connection) as queries, contextlib.ExitStack() as stack:
            spies = {name: stack.enter_context(mock.patch.object(backend, name, wraps=getattr(backend, name))) for name in writers}
            writes = lambda: [q["sql"] for q in queries if q["sql"].split()[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE", "BEGIN", "SAVEPOINT")]  # noqa: E731
            for name, url in self.pages.items():
                for client in (self.client, self.ben):
                    self.assertEqual(self.ask(url, client=client).status_code, 200, name)
            self.assertContains(self.ask(self.page, client=self.ben), "data-look>")
            used, wrote = [name for name, spy in spies.items() if spy.called], writes()
            self.post(self.url, {"quick": f"{self.lead(2).pk}:closed", "qs": ""})  # a press: the spies do see its writes
            self.assertTrue(any(spy.called for spy in spies.values()) and writes())
        self.assertEqual((used, wrote), ([], []))
        self.assertEqual(presence.holders([self.one.pk]), claim)  # not taken, and not kept alive either

    def test_the_scripts_get_the_same_strict_policy_as_any_page(self):
        fresh = self.ask(self.table)
        answers = [self.get(self.table), fresh, self.ask(self.table, mark=fresh[MARK_HEADER]), self.ask(self.table, "nav"),
                   self.ask(self.edit_url), self.ask(self.table, "junk"), self.ask(self.table, client=Client()),
                   self.ask(self.url, "nav", post={"quick": f"{self.lead(2).pk}:closed", "qs": ""})]
        self.assertEqual([answer["Content-Security-Policy"] for answer in answers], [POLICY] * len(answers))
