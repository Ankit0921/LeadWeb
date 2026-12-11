"""Build 10, "on it" (leads/presence.py): who is working on which lead, the same for every account; the look-only
page and the server's refusals for everyone else; Take over; the live labels of an open lead table or board."""

import datetime
import re
import time
from html import unescape
from unittest import mock

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import presence
from .models import Activity, AuditLog, ClientType, FollowUp, Lead
from .tests import LOGIN, Client
from .tests_crm_record import RecordBase


class OnItBase(RecordBase):
    def setUp(self):
        super().setUp()
        self.here = reverse("here", args=[self.type.pk, self.one.pk])
        self.take = reverse("lead_take", args=[self.type.pk, self.one.pk])
        self.live = reverse("live", args=[self.type.pk])
        self.ben = Client()
        self.ben.force_login(self.b)

    def beat(self, client=None):
        answer = self.post(self.here, client=client)
        self.assertEqual(answer["Content-Type"], "application/json")
        return answer.json()

    def now(self):
        return f"{timezone.localtime():%H:%M}"


class OnItTests(OnItBase):
    def test_signed_out_gets_the_login_page_and_claims_nothing(self):
        out = Client()
        for url in (self.here, self.take):
            sent = self.post(url, client=out)
            self.assertEqual(sent.status_code, 302, url)
            self.assertTrue(sent["Location"].startswith(LOGIN), url)
        for url in (self.live, reverse("lead_next", args=[self.type.pk, self.one.pk])):
            self.assertRedirects(self.get(url, client=out), f"{LOGIN}?next={url}", fetch_redirect_response=False)
        self.assertEqual(presence.holders([self.one.pk]), {})
        self.assertFalse(AuditLog.objects.filter(action="lead.take").exists())

    def test_a_lead_of_another_client_type_is_not_found_here(self):
        other = ClientType.objects.create(name="Wind", columns=["Name"])
        stranger = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, region=other.regions.create(name="Kent"))
        for name in ("here", "lead_take"):
            self.assertEqual(self.post(reverse(name, args=[self.type.pk, stranger.pk])).status_code, 404, name)
        self.assertEqual(self.get(reverse("lead_next", args=[self.type.pk, stranger.pk])).status_code, 404)
        self.assertEqual(self.get(self.live, {"ids": f"{stranger.pk},{self.one.pk}"}).json()["leads"].keys(), {str(self.one.pk)})
        self.assertEqual(presence.holders([stranger.pk]), {})

    def test_the_first_beat_wins_and_every_account_sees_it_alike(self):
        self.assertEqual(self.beat(), {"mine": True, "name": "asha", "since": self.now(), "taken": False})
        self.assertEqual(self.beat(client=self.ben), {"mine": False, "name": "asha", "since": self.now(), "taken": False})
        self.assertEqual(self.beat()["mine"], True)  # her own claim, kept
        mine = self.get(self.page)
        self.assertContains(mine, f'data-here="{self.here}">')
        self.assertNotContains(mine, "is working on this lead")
        self.assertContains(mine, "<button>Save</button>")
        self.assertContains(mine, f'<button formaction="{self.take}" data-take hidden>Take over</button>')  # app.js shows it
        theirs = self.get(self.page, client=self.ben)
        self.assertContains(theirs, f"<b>asha is working on this lead since {self.now()} (Nepal time).</b>")
        self.assertContains(theirs, f'data-here="{self.here}" data-look>')  # it asks again, and opens once she has gone
        self.assertContains(theirs, "This page is look only until they move on; then it opens for you by itself")
        self.assertContains(theirs, "<button disabled>Save</button>")
        self.assertContains(theirs, 'name="no_answer" value="1" disabled>')
        self.assertContains(theirs, f'<button formaction="{self.take}" data-take>Take over</button>')
        self.assertContains(theirs, '<span class="button ghost" aria-disabled="true" title="asha is working on this lead">Edit details</span>')
        self.assertRegex(theirs.content.decode(), r'<textarea name="text"[^>]* disabled')
        self.assertRegex(theirs.content.decode(), r'<input type="radio" name="kind" value="call"[^>]* disabled')
        # The tag on the lead table, for both of them
        self.assertContains(self.get(self.url, {"assigned": ""}, client=self.ben), f'<small class="on-it" data-on="{self.one.pk}">asha on it</small>')
        self.assertContains(self.get(self.url, {"assigned": ""}), f'<small class="on-it" data-on="{self.one.pk}">You</small>')

    def test_everyone_else_is_refused_on_the_log_the_edit_the_table_and_the_board(self):
        self.beat()  # asha has the lead open
        refusal = f"asha is working on this lead (since {self.now()}). Nothing was saved."
        before = self.state()
        sent = self.log(client=self.ben, text="Ben's notes", move="demo", summary="pasted")
        self.assertEqual(sent.status_code, 200)  # the page again, with what he typed
        self.assertContains(sent, refusal)
        self.assertContains(sent, "Ben&#x27;s notes</textarea>")
        self.assertContains(sent, "pasted</textarea>")
        self.assertContains(sent, f'<button formaction="{self.take}" data-take>Take over</button>')
        edit = self.post(self.edit_url, self.as_sent(self.get(self.edit_url, client=self.ben), c0="Changed"), client=self.ben)
        self.assertContains(edit, refusal)
        self.assertContains(edit, 'value="Changed"')
        table = self.post(self.url, {"quick": f"{self.one.pk}:demo", "qs": "assigned="}, client=self.ben)
        self.assertIn(refusal, self.said(self.get(table["Location"], client=self.ben)))
        board = self.post(reverse("board_move", args=[self.type.pk]), {"lead": self.one.pk, "status": "demo"}, client=self.ben)
        self.assertIn(refusal, self.said(self.get(board["Location"], client=self.ben)))
        self.assertEqual(self.state(), before)
        # The other lead is free: ben's work there goes through
        self.post(self.url, {"quick": f"{self.lead(2).pk}:demo", "qs": ""}, client=self.ben)
        self.assertEqual(self.lead(2).status, "demo")

    def test_a_bulk_change_or_delete_that_takes_in_a_lead_someone_is_on_does_nothing(self):
        self.beat()  # asha is writing up No. 1
        refusal = f"asha is working on No. 1 (since {self.now()}). Nothing was done"
        before = self.state()
        for sent in (
            {"scope": "selected", "ids": [self.one.pk, self.lead(2).pk], "status": "demo"},
            {"scope": "selected", "ids": [self.one.pk], "assign": self.b.pk},
            {"scope": "all", "qs": "assigned=", "status": "closed"},
            {"scope": "selected", "ids": [self.one.pk], "confirm_delete": "DELETE", "delete": "1"},
            {"scope": "all", "qs": "assigned=", "confirm_delete": "DELETE", "delete": "1"},
        ):
            answer = self.post(self.url, sent, client=self.ben)
            self.assertIn(refusal, self.said(self.get(answer["Location"], client=self.ben)), sent)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.log(text="Her notes").status_code, 302)  # her Save still finds the lead
        self.post(self.url, {"scope": "selected", "ids": [self.lead(2).pk], "status": "demo"}, client=self.ben)
        self.assertEqual(self.lead(2).status, "demo")  # a row nobody is on: done as before
        self.post(self.url, {"scope": "selected", "ids": [self.one.pk], "status": "closed"})  # her own: hers to change
        self.assertEqual(self.lead(1).status, "closed")

    def test_take_over_makes_it_yours_and_the_first_page_is_told(self):
        self.beat()
        taken = self.post(self.take, {"back": "home"}, client=self.ben)  # from a look-only page: no boxes are sent
        self.assertRedirects(taken, f"{self.page}?back=home&qs=", fetch_redirect_response=False)
        self.assertIn("You took over this lead from asha.", self.said(self.get(taken["Location"], client=self.ben)))
        log = AuditLog.objects.get(action="lead.take")
        self.assertEqual((log.actor, log.detail), (self.b, f"client type {self.type.pk}: lead {self.one.pk}; from user {self.a.pk}"))
        self.assertEqual(self.beat(), {"mine": False, "name": "ben", "since": self.now(), "taken": True})  # "took over"
        self.assertContains(self.log(text="late"), "ben is working on this lead")
        self.assertRedirects(self.log(client=self.ben, text="Spoke to her"), self.page, fetch_redirect_response=False)
        self.assertEqual(Activity.objects.get().created_by, self.b)
        self.assertEqual(presence.holders([self.one.pk]), {})  # a save frees the lead at once

    def test_take_over_under_a_refused_form_keeps_what_was_typed(self):
        self.beat()
        typed = {"kind": "call", "result": "spoke", "text": "Wants 10 panels", "summary": "From the app", "move": "demo"}
        self.assertEqual(self.log(client=self.ben, **typed).status_code, 200)  # refused
        page = self.post(self.take, typed, client=self.ben)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Wants 10 panels</textarea>")
        self.assertContains(page, "From the app</textarea>")
        self.assertContains(page, 'value="spoke" id="id_result_1" checked>')
        self.assertContains(page, '<option value="demo" selected>Demo</option>')
        self.assertContains(page, "<button>Save</button>")  # his now
        self.assertNotContains(page, "is working on this lead since")
        self.assertEqual(presence.holders([self.one.pk])[self.one.pk]["user"], self.b.pk)
        self.assertEqual(Activity.objects.count(), 0)

    def test_save_on_the_page_take_over_drew_saves_the_call(self):
        self.beat()
        typed = {"kind": "call", "result": "spoke", "text": "Wants 10 panels", "back": "home"}
        self.log(client=self.ben, **typed)  # refused: asha has it
        html = self.post(self.take, typed, client=self.ben).content.decode()
        # A browser sends a form without an action to the page's own address, which here is .../take/.
        found = re.search(r'<form method="post"(?: action="([^"]*)")? class="card stack"', html)
        hidden = dict(re.findall(r'<input type="hidden" name="(seen|once|back)" value="([^"]*)"', html))
        sent = self.post(unescape(found[1] or self.take), {**typed, **{k: unescape(v) for k, v in hidden.items()}}, client=self.ben)
        self.assertRedirects(sent, reverse("home"), fetch_redirect_response=False)
        self.assertEqual((Activity.objects.get().text, Activity.objects.get().created_by), ("Wants 10 panels", self.b))
        self.assertEqual(AuditLog.objects.filter(action="lead.take").count(), 1)

    def test_a_take_over_is_told_even_when_the_taker_saved_first(self):
        self.beat()  # asha has it
        self.post(self.take, client=self.ben)
        self.assertEqual(self.log(client=self.ben, no_answer="1").status_code, 302)  # saved within seconds: lead freed
        self.assertEqual(presence.holders([self.one.pk]), {})
        told = {"mine": False, "name": "ben", "since": self.now(), "taken": True}
        self.assertEqual(self.beat(), told)  # her page is told, and does not take the lead back by itself
        self.assertEqual(self.beat(), told)
        refused = self.log(text="from before", move="demo")  # a Save from her old page
        self.assertContains(refused, f"ben took over this lead at {self.now()}. Nothing was saved.")
        self.assertContains(refused, "from before</textarea>")
        self.assertEqual((self.lead(1).status, Activity.objects.count()), ("", 1))
        self.assertEqual(self.beat(client=self.ben)["mine"], True)  # free for anyone else, as before
        self.post(reverse("lead", args=[self.type.pk, self.one.pk]), {"kind": "note", "text": "x"}, client=self.ben)
        # Her page drawn afresh (its first beat) starts clean: the lead is hers again, and so is Save.
        self.assertEqual(self.post(self.here, {"first": "1"}).json()["mine"], True)
        self.assertEqual(self.log(text="now", move="demo").status_code, 302)
        self.assertEqual(self.lead(1).status, "demo")

    def test_follow_up_done_and_remove_wait_while_someone_is_on_the_lead(self):
        ring = FollowUp.objects.create(lead=self.one, user=self.b, due=self.day, what="Ring back", created_by=self.a)
        done, remove = (reverse(name, args=[self.type.pk, self.one.pk, ring.pk]) for name in ("followup_done", "followup_remove"))
        self.beat()  # asha is writing it up, with "Ring back" ticked as done
        self.assertNotContains(self.get(self.page, client=self.ben), remove)  # not offered on his look-only page
        for url in (done, remove):
            answer = self.post(url, {"back": "home"}, client=self.ben)
            self.assertIn(f"asha is working on this lead (since {self.now()}). Nothing was saved.", self.said(self.get(answer["Location"], client=self.ben)))
        self.assertEqual(FollowUp.objects.get().done_at, None)
        self.assertRedirects(self.log(text="Rang", done=[ring.pk]), self.page, fetch_redirect_response=False)  # her Save goes through
        self.assertEqual(FollowUp.objects.get().done_by, self.a)
        self.assertContains(self.get(self.page), remove, count=0)  # done: no buttons left
        other = FollowUp.objects.create(lead=self.one, user=self.b, due=self.day, what="Send prices", created_by=self.a)
        self.post(reverse("followup_done", args=[self.type.pk, self.one.pk, other.pk]), {"back": "home"}, client=self.ben)
        self.assertIsNotNone(FollowUp.objects.get(pk=other.pk).done_at)  # the lead is free after her Save

    def test_take_over_from_a_look_only_page_keeps_the_follow_up_that_brought_you(self):
        ring = FollowUp.objects.create(lead=self.one, user=self.b, due=self.day, what="Ring back", created_by=self.a)
        self.beat()
        html = self.get(self.page, {"back": "home", "fu": ring.pk}, client=self.ben).content.decode()
        hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', html))
        self.assertEqual(hidden["fu"], str(ring.pk))
        taken = self.post(self.take, {k: unescape(v) for k, v in hidden.items()}, client=self.ben)  # what a look-only form sends
        self.assertEqual(taken["Location"], f"{self.page}?back=home&qs=&fu={ring.pk}")
        self.assertContains(self.get(taken["Location"], client=self.ben), f'name="done" value="{ring.pk}" id="id_done_0" checked>')
        junk = self.post(self.take, {"back": "home", "fu": "1;evil"}, client=self.ben)
        self.assertEqual(junk["Location"], f"{self.page}?back=home&qs=")

    def test_a_claim_ends_a_minute_and_a_half_after_the_last_beat(self):
        self.beat()
        start = time.time()
        with mock.patch("django.core.cache.backends.locmem.time.time", return_value=start + 50):
            self.beat()  # a beat keeps it for another 90 s
        # 80 s on: a tab hidden for 5 minutes, which Chrome wakes only once a minute, has not lost it
        with mock.patch("django.core.cache.backends.locmem.time.time", return_value=start + 130):
            self.assertEqual(presence.holders([self.one.pk])[self.one.pk]["user"], self.a.pk)
        with mock.patch("django.core.cache.backends.locmem.time.time", return_value=start + 141):
            self.assertEqual(presence.holders([self.one.pk]), {})
            self.assertNotContains(self.get(self.page, client=self.ben), "is working on this lead")
            self.assertEqual(self.beat(client=self.ben)["mine"], True)

    def test_a_locked_list_sends_no_beat_and_takes_no_take_over(self):
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        self.assertNotContains(self.get(self.page), "data-here")
        self.assertEqual(self.beat()["mine"], True)  # a beat changes no data, so it is not refused
        taken = self.post(self.take, client=self.ben)
        self.assertRedirects(taken, self.page, fetch_redirect_response=False)
        self.assertIn("Locked by ben", self.said(self.get(self.page, client=self.ben)))
        self.assertFalse(AuditLog.objects.filter(action="lead.take").exists())
        self.assertNotContains(self.get(self.page, client=self.ben), "is working on this lead")  # no banner on a locked list

    def test_beats_have_their_own_allowance(self):
        for _ in range(3):
            self.beat()
        with mock.patch("leadweb.security.cache.incr", return_value=601):  # four open lead pages in one hour fit
            self.assertEqual(self.post(self.here).status_code, 200)
        with mock.patch("leadweb.security.cache.incr", return_value=3601):
            self.assertEqual(self.post(self.here).status_code, 429)


class LiveTests(OnItBase):
    def test_labels_and_who_is_on_them_for_this_client_type_only(self):
        Lead.objects.filter(pk=self.one.pk).update(status="demo")
        self.beat(client=self.ben)
        two = self.lead(2).pk
        answer = self.get(self.live, {"ids": f"{self.one.pk},{two},999999"})
        self.assertEqual(answer["Cache-Control"], "no-store")
        self.assertEqual(answer.json(), {"me": self.a.pk, "leads": {
            str(self.one.pk): {"label": "demo", "name": "Demo", "colour": "blue", "on": "ben", "by": self.b.pk},
            str(two): {"label": "", "name": "No label", "colour": "", "on": "", "by": None},
        }})

    def test_junk_ids_are_refused_and_too_many_are_cut(self):
        for junk in ("1,x", "-1", "1;2", "%s" % ("9" * 13)):
            self.assertEqual(self.get(self.live, {"ids": junk}).status_code, 400, junk)
        self.assertEqual(self.get(self.live, {"ids": ""}).json()["leads"], {})
        self.assertEqual(self.get(self.live, {"ids": f",{self.one.pk},,"}).json()["leads"].keys(), {str(self.one.pk)})
        many = ",".join(["1"] * 1000 + ["x"])  # the 1,001st is never read
        self.assertEqual(self.get(self.live, {"ids": many}).status_code, 200)

    def test_the_number_of_queries_does_not_grow_with_the_leads(self):
        Lead.objects.bulk_create(Lead(client_type=self.type, number=n, region=self.uk) for n in range(3, 60))
        pks = list(self.type.leads.values_list("pk", flat=True))
        counts = []
        for ids in (pks[:2], pks):
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(len(self.get(self.live, {"ids": ",".join(map(str, ids))}).json()["leads"]), len(ids))
            counts.append(len(queries))
        self.assertEqual(counts[0], counts[1])

    def test_polling_leaves_the_session_expiry_where_it_was(self):
        self.assertFalse(settings.SESSION_SAVE_EVERY_REQUEST)
        key = self.client.session.session_key
        before = Session.objects.get(session_key=key).expire_date
        with mock.patch("django.utils.timezone.now", return_value=timezone.now() + datetime.timedelta(hours=2)):
            for _ in range(3):
                answer = self.get(self.live, {"ids": str(self.one.pk)})
                self.assertNotIn(settings.SESSION_COOKIE_NAME, answer.cookies)
                self.assertNotIn(settings.SESSION_COOKIE_NAME, self.post(self.here).cookies)
        self.assertEqual(Session.objects.get(session_key=key).expire_date, before)

    def test_the_table_and_the_board_carry_the_live_address(self):
        table = self.get(self.url, {"assigned": ""})
        self.assertContains(table, f'<table data-live="{self.live}">')
        self.assertContains(table, f'<small class="on-it" data-on="{self.one.pk}"></small>')  # free: an empty tag
        board = self.get(reverse("board", args=[self.type.pk]))
        self.assertContains(board, f'<div class="board" data-live="{self.live}">')
        self.assertContains(board, f'id="card-{self.one.pk}" data-board-card="{self.one.pk}">')
        self.assertNotRegex(table.content.decode() + board.content.decode(), re.compile(r"<script>|style=\""))

    def test_the_script_and_the_page_agree_on_their_marks(self):
        # app.js keys on these: a look-only form asks again and is drawn anew once free; Take over is shown when lost;
        # the first beat of a page says so (an old take over no longer holds it back); 429 means "keep beating".
        script = (settings.BASE_DIR / "leads/static/leads/app.js").read_text()
        for mark in ('form[data-here]', 'hasAttribute("data-look")', '"[data-take]"', 'append("first", "1")', "status !== 429"):
            self.assertIn(mark, script)
