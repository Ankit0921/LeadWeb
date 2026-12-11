"""Phone calls written up by hand (owner's choices of 2026-12-10; no link to Sonetel): the call result on "Log what
happened", the pasted Sonetel summary kept apart from the note, the one-press "No answer" button, and the calls on
the dashboard."""

import datetime
import re
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from .models import Activity, AuditLog, ClientType, FollowUp, Lead
from .tests import LOGIN, Client, User
from .tests_crm_dashboard import DASH, DashboardBase
from .tests_crm_record import RecordBase

NO_ANSWER_BUTTON = '<button class="button ghost" name="no_answer" value="1">No answer · call again tomorrow</button>'


def _day(day):
    return f"{day.day} {day:%b %Y}"


class CallLogTests(RecordBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.tomorrow = self.today + datetime.timedelta(days=1)

    def as_ben(self):
        ben = Client()
        ben.force_login(self.b)
        return ben

    def test_the_form_has_the_results_the_summary_box_and_save_as_its_first_button(self):
        page = self.get(self.page)
        html = page.content.decode()
        start = html.rindex("<form", 0, html.index("<h2>Log what happened</h2>"))
        form = html[start:html.index("</form>", start)]
        buttons = re.findall(r"<button[^>]*>[^<]*</button>", form)
        take = f'<button formaction="{reverse("lead_take", args=[self.type.pk, self.one.pk])}" data-take hidden>Take over</button>'
        self.assertEqual(buttons, ["<button>Save</button>", NO_ANSWER_BUTTON, take])  # Enter in a box presses Save
        self.assertNotIn('type="submit"', form)
        self.assertIn('<input type="radio" name="result" value="" id="id_result_0" checked> No result</label>', form)
        for at, name in enumerate(("Spoke", "No answer", "Voicemail", "Call back later", "Wrong number"), start=1):
            self.assertIn(f'id="id_result_{at}"> {name}</label>', form)
        self.assertIn("<legend>Call result <small>(for a Call)</small></legend>", form)
        self.assertRegex(form, r'<textarea name="summary" [^>]*maxlength="10000"')
        self.assertIn('placeholder="Paste the call summary from the Sonetel app"', form)
        self.assertLess(form.index('name="text"'), form.index('name="summary"'))  # right under "What happened"
        self.assertNotIn('style="', form)  # strict CSP: no inline style

    def test_a_call_result_and_a_summary_are_saved_and_shown(self):
        summary = "Caller: Asha\nWants 10 panels <img src=x onerror=alert(1)>"
        sent = self.log(result="spoke", text="Talked prices", summary=summary)
        self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        entry = Activity.objects.get()
        self.assertEqual(
            (entry.kind, entry.result, entry.text, entry.summary, entry.created_by),
            ("call", "spoke", "Talked prices", summary, self.a),
        )
        page = self.get(self.page)
        self.assertIn("Saved: Spoke.", self.said(page))
        self.assertContains(page, "<b>Call</b> · Spoke · asha · ")
        self.assertContains(page, "<p>Talked prices</p>")
        self.assertContains(
            page,
            '<div class="summary"><small>Sonetel summary</small>'
            "<p>Caller: Asha<br>Wants 10 panels &lt;img src=x onerror=alert(1)&gt;</p></div>",
        )
        self.assertNotContains(page, "<img src=x")
        self.assertEqual(
            AuditLog.objects.get(action="lead.log").detail,
            f"client type {self.type.pk}: lead {self.one.pk}; kind call; result spoke; label -; follow-up -",
        )

        self.log(result="voicemail")  # a result alone is enough
        self.log(kind="meeting", summary="Met at the site")  # and a summary alone, with any kind
        entries = list(Activity.objects.order_by("id").values_list("kind", "result", "text", "summary"))[1:]
        self.assertEqual(entries, [("call", "voicemail", "", ""), ("meeting", "", "", "Met at the site")])
        page = self.get(self.page)
        self.assertContains(page, "<b>Call</b> · Voicemail · asha · ")
        self.assertContains(page, "<b>Meeting</b> · asha · ")  # no result: the line as before
        self.assertContains(page, 'class="summary"', count=2)

    def test_a_result_goes_only_with_a_call_and_wrong_input_writes_nothing(self):
        ring = FollowUp.objects.create(lead=self.one, user=self.a, due=self.today, what="Ring back")
        plan = {"due": self.day.isoformat(), "what": "Ring", "person": self.a.pk, "done": [ring.pk], "move": "demo"}
        before = self.state()
        cases = [
            ({"kind": "meeting", "result": "spoke", "text": "x", "summary": "y", **plan}, "A call result goes only with Call: choose Call, or “No result”. Nothing was saved."),
            ({"kind": "note", "result": "no_answer"}, "A call result goes only with Call"),
            ({"kind": "email", "result": "wrong_number", "text": "x"}, "A call result goes only with Call"),
            ({"kind": "call", "result": "maybe", "text": "x"}, "That is not a choice on this page."),
            ({"kind": "call", "summary": "x" * 10_001}, "The Sonetel summary can be at most 10000 characters. Nothing was saved."),
            ({"kind": "call", "summary": "   "}, "Write what happened, pick a call result, paste a summary"),
        ]
        for data, reason in cases:
            refused = self.post(self.page, data)
            self.assertEqual(refused.status_code, 200, reason)  # the page again, with the reason
            self.assertContains(refused, reason, msg_prefix=reason)
            self.assertEqual(self.state(), before, reason)
        self.assertEqual(FollowUp.objects.get(pk=ring.pk).done_at, None)
        self.assertEqual(self.lead(1).status, "")
        self.assertFalse(AuditLog.objects.filter(action__in=("lead.log", "followup.done")).exists())

    def test_the_note_and_the_summary_never_reach_the_audit_log(self):
        self.log(result="spoke", text="NOTE-WORDS", summary="SUMMARY-WORDS")
        self.log(no_answer="1", text="NOTE-WORDS again", summary="SUMMARY-WORDS again", move="demo")
        self.assertEqual(AuditLog.objects.filter(action="lead.log").count(), 2)
        for detail in AuditLog.objects.values_list("detail", flat=True):
            self.assertNotIn("WORDS", detail)
        self.assertEqual(Activity.objects.filter(summary__startswith="SUMMARY-WORDS").count(), 2)

    def test_no_answer_from_your_day_closes_the_follow_up_plans_call_again_and_goes_back(self):
        """The daily loop with one press: Your day, the lead, "No answer", back to Your day for the next one."""
        ring = FollowUp.objects.create(lead=self.one, user=self.a, due=self.today, what="Ring back", created_by=self.b)
        page = self.get(self.page, {"fu": ring.pk, "back": "home"})
        self.assertContains(page, f'name="done" value="{ring.pk}" id="id_done_0" checked> Ring back')
        self.assertContains(page, NO_ANSWER_BUTTON)
        # The radios said Meeting and Spoke: the button makes it a Call with no answer all the same.
        sent = self.log(kind="meeting", result="spoke", done=[ring.pk], back="home", no_answer="1", seen=self.seen(page))
        self.assertRedirects(sent, reverse("home"), fetch_redirect_response=False)
        ring.refresh_from_db()
        self.assertEqual(ring.done_by, self.a)
        tomorrow = _day(self.tomorrow)
        self.assertEqual(
            list(Activity.objects.order_by("id").values_list("kind", "result", "text")),
            [("done", "", "Ring back"), ("call", "no_answer", f"Planned: Call again on {tomorrow}")],
        )
        again = FollowUp.objects.get(done_at=None)
        self.assertEqual(
            (again.lead, again.user, again.due, again.what, again.created_by), (self.one, self.a, self.tomorrow, "Call again", self.a)
        )
        self.assertEqual(
            AuditLog.objects.get(action="lead.log").detail,
            f"client type {self.type.pk}: lead {self.one.pk}; kind call; result no_answer; label -; follow-up {again.pk}",
        )
        home = self.get(reverse("home"))
        self.assertIn(f"Saved: No answer. Done: Ring back. Call again on {tomorrow}.", self.said(home))
        self.assertContains(self.get(self.page), "<b>Call</b> · No answer · asha · ")

    def test_a_second_press_the_same_day_plans_no_second_call_again_and_it_is_for_the_presser(self):
        Lead.objects.filter(pk=self.one.pk).update(assigned_to=self.a)  # asha's row; ben rings it
        ben = self.as_ben()
        for _ in range(2):
            self.assertRedirects(self.log(client=ben, no_answer="1"), self.page, fetch_redirect_response=False)
        again = FollowUp.objects.get()
        self.assertEqual((again.user, again.due, again.what, again.created_by), (self.b, self.tomorrow, "Call again", self.b))
        self.assertIn(
            f"Saved: No answer. You already have a follow-up for this lead on {_day(self.tomorrow)}, so no second “Call again”.",
            self.said(self.get(self.page, client=ben)),
        )
        self.log(no_answer="1")  # asha's own press plans her own
        self.assertEqual(sorted(FollowUp.objects.values_list("user__username", flat=True)), ["asha", "ben"])
        self.assertEqual(Activity.objects.filter(kind="call", result="no_answer").count(), 3)  # every press is a call
        FollowUp.objects.filter(user=self.b).update(done_at=timezone.now())  # done: no longer open, so a new one comes
        self.log(client=ben, no_answer="1")
        self.assertEqual(FollowUp.objects.filter(user=self.b, done_at=None, what="Call again").count(), 1)

    def test_no_answer_with_its_own_next_follow_up_uses_that_one(self):
        sent = self.log(
            no_answer="1", text="Rang twice", summary="No pickup", move="demo",
            due=self.day.isoformat(), what="Try the office", person=self.b.pk,
        )
        self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        follow_up = FollowUp.objects.get()
        self.assertEqual((follow_up.user, follow_up.due, follow_up.what), (self.b, self.day, "Try the office"))
        entry = Activity.objects.get()
        self.assertEqual(
            (entry.kind, entry.result, entry.text, entry.summary, entry.label), ("call", "no_answer", "Rang twice", "No pickup", "Demo")
        )
        self.assertEqual(self.lead(1).status, "demo")
        self.assertIn(
            f"Saved: No answer. Moved to Demo. Next follow-up: Try the office, on {_day(self.day)}, for ben.", self.said(self.get(self.page))
        )

    def once(self, page):
        return re.findall(r'<input type="hidden" name="once" value="([^"]+)">', page.content.decode())[0]

    def test_a_double_press_saves_once_and_both_answers_go_back(self):
        """A double-click sends the form twice. From Your day the second one's ticked follow-up is done by then; from
        the lead table nothing is ticked, so it would be a second call. Either way: saved once, both go back."""
        ring = FollowUp.objects.create(lead=self.one, user=self.a, due=self.today, what="Ring back")
        page = self.get(self.page, {"fu": ring.pk, "back": "home"})
        sent = {"no_answer": "1", "done": [ring.pk], "back": "home", "once": self.once(page), "seen": self.seen(page)}
        for _ in range(2):
            self.assertRedirects(self.log(**sent), reverse("home"), fetch_redirect_response=False)
        self.assertIn("That was saved already, so the second press saved nothing.", self.said(self.get(reverse("home"))))
        self.assertEqual(list(Activity.objects.values_list("kind", flat=True).order_by("id")), ["done", "call"])
        self.assertEqual(FollowUp.objects.filter(done_at=None, what="Call again").count(), 1)

        once = self.once(self.get(self.page))  # opened from the lead table: the second press is a valid form too
        for _ in range(2):
            self.assertRedirects(self.log(result="spoke", once=once), self.page, fetch_redirect_response=False)
        self.assertEqual(Activity.objects.filter(kind="call").count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="lead.log").count(), 2)

        once = self.once(self.get(self.page))  # a refused form marks nothing: sent again, put right, it is saved
        self.assertContains(self.log(kind="meeting", result="spoke", once=once), "goes only with Call")
        self.assertRedirects(self.log(result="spoke", once=once), self.page, fetch_redirect_response=False)
        self.assertEqual(Activity.objects.filter(kind="call").count(), 3)

    def test_line_breaks_count_once_as_in_the_browsers_box(self):
        pasted = "ab\r\n" * 2600  # 7,800 characters in the box; the browser sends each line break as two
        self.assertRedirects(self.log(result="spoke", summary=pasted, text="x\r\n" * 700), self.page, fetch_redirect_response=False)
        entry = Activity.objects.get()
        self.assertEqual((entry.summary, entry.text), (("ab\n" * 2600).strip(), ("x\n" * 700).strip()))
        self.assertContains(self.log(text="x" * 2001), "“What happened” can be at most 2000 characters. Nothing was saved.")

    def test_locked_signed_out_and_another_client_types_lead_change_nothing(self):
        other = ClientType.objects.create(name="Wind", columns=["Name"])
        stranger = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, region=other.regions.create(name="Kent"))
        before = self.state()
        sent = {"kind": "call", "result": "spoke", "summary": "x", "no_answer": "1"}
        out = self.post(self.page, sent, client=Client())
        self.assertTrue(out["Location"].startswith(LOGIN))
        url = reverse("lead", args=[self.type.pk, stranger.pk])  # this client type in the URL, the other's row
        self.assertEqual(self.post(url, sent).status_code, 404)

        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        page = self.get(self.page)
        for missing in ('name="result"', 'name="summary"', 'name="no_answer"'):
            self.assertNotContains(page, missing)
        for client in (self.client, self.as_ben()):  # the person who locked it is held to it too; what was typed stays
            self.assertContains(self.post(self.page, sent, client=client), "Nothing was saved. When it is unlocked, press Save again")
        self.assertEqual(self.state(), before)
        self.assertFalse(AuditLog.objects.filter(action="lead.log").exists())


class CallDashboardTests(DashboardBase):
    """On top of DashboardBase's "Rang" (asha's call now, no result, Solar) and ben's old note on Zed (Wind)."""

    def call(self, lead, who, result="", days_ago=0, kind="call"):
        entry = Activity.objects.create(lead=lead, kind=kind, result=result, created_by=who)
        if days_ago:
            Activity.objects.filter(pk=entry.pk).update(created_at=timezone.now() - datetime.timedelta(days=days_ago))

    def calls(self, page):
        return {line["person"].username: (line["today"], line["period"], line["results"], line["answered"]) for line in page.context["calls"]}

    def test_calls_per_person_by_period_and_client_type(self):
        cara = User.objects.create_user("cara", is_active=False)
        self.call(self.one, self.a, "spoke")
        self.call(self.two, self.a, "no_answer")
        self.call(self.zed, self.b, "voicemail")  # Wind
        self.call(self.one, self.b, "wrong_number", days_ago=20)
        self.call(self.two, self.b, "call_back", days_ago=100)  # outside every period
        self.call(self.two, self.b, kind="meeting")  # not a call
        self.call(self.one, cara, "spoke")  # switched off: in the tile, not in the table
        self.call(self.two, None)  # an account deleted since: in the tile too

        page = self.dash()
        self.assertEqual(self.calls(page), {"asha": (3, 3, [1, 1, 0, 0, 0, 1], 50), "ben": (1, 1, [0, 0, 1, 0, 0, 0], 0)})
        self.assertEqual(page.context["calls_today"], 6)
        self.assertContains(page, "<b>6</b><span>Calls today, everyone's</span></a>")
        self.assertContains(page, "<th>Spoke</th><th>No answer</th><th>Voicemail</th><th>Call back later</th><th>Wrong number</th><th>No result</th><th>Answered</th>")
        self.assertContains(page, '<td class="num">50%</td></tr>')

        self.assertEqual(self.calls(self.dash(period="90"))["ben"], (1, 2, [0, 0, 1, 0, 1, 0], 0))
        solar = self.dash(period="90", type=str(self.type.pk))
        self.assertEqual(self.calls(solar), {"asha": (3, 3, [1, 1, 0, 0, 0, 1], 50), "ben": (0, 1, [0, 0, 0, 0, 1, 0], 0)})
        self.assertEqual(solar.context["calls_today"], 5)  # asha's 3, cara's and the deleted account's; not Zed's
        self.assertContains(solar, "<b>5</b><span>Calls today in Solar</span></a>")
        week = self.dash(type=str(self.type.pk))
        self.assertEqual(self.calls(week)["ben"], (0, 0, [0, 0, 0, 0, 0, 0], None))
        self.assertContains(week, '<td class="num">–</td></tr>')  # no call with a result: no share to show

    def test_a_save_that_says_nothing_about_a_call_is_no_call(self):
        """The Call radio starts checked. A Save with no note, result or summary is a note, like a move on the board."""
        before = self.dash().context["calls_today"]
        self.log(move="closed")  # what a browser sends for a label move alone: the radio as it started
        self.log(move="demo", due=(self.today + datetime.timedelta(days=2)).isoformat(), what="Send the price", person=self.a.pk)
        self.log(kind="email", move="closed")  # Meeting and Email are chosen: they stay
        self.assertEqual(
            list(Activity.objects.filter(created_by=self.a).exclude(text="Rang").order_by("id").values_list("kind", "label")),
            [("note", "Closed"), ("note", "Demo"), ("email", "Closed")],
        )
        self.assertEqual(self.dash().context["calls_today"], before)
        self.log(text="Agreed a demo", move="demo")  # something said: a call
        self.assertEqual(self.dash().context["calls_today"], before + 1)

    def test_calls_today_split_at_midnight_nepal_time(self):
        Activity.objects.all().delete()
        day = self.today - datetime.timedelta(days=3)
        utc = datetime.timezone.utc
        eve = day - datetime.timedelta(days=1)
        at = {  # 00:00 in Nepal is 18:15 UTC the day before
            "x": (self.b, datetime.datetime.combine(eve, datetime.time(18, 14), utc)),  # 23:59 Nepal time, the day before
            "y1": (self.a, datetime.datetime.combine(eve, datetime.time(18, 15), utc)),  # 00:00 on the day
            "y2": (self.a, datetime.datetime.combine(eve, datetime.time(18, 16), utc)),  # 00:01
        }
        for who, when in at.values():
            entry = Activity.objects.create(lead=self.one, kind="call", created_by=who)
            Activity.objects.filter(pk=entry.pk).update(created_at=when)
        just_before = datetime.datetime.combine(eve, datetime.time(18, 14, 30), utc)
        just_after = datetime.datetime.combine(eve, datetime.time(18, 17), utc)
        with mock.patch("django.utils.timezone.now", return_value=just_before):
            page = self.dash()
            self.assertEqual(page.context["calls_today"], 1)
            self.assertEqual({k: v[0] for k, v in self.calls(page).items()}, {"asha": 0, "ben": 1})
        with mock.patch("django.utils.timezone.now", return_value=just_after):
            page = self.dash()
            self.assertEqual(page.context["calls_today"], 2)
            self.assertEqual({k: v[:2] for k, v in self.calls(page).items()}, {"asha": (2, 2), "ben": (0, 1)})

    def test_signed_out_goes_to_login(self):
        self.assertRedirects(self.get(DASH, client=Client()), f"{LOGIN}?next={DASH}", fetch_redirect_response=False)
