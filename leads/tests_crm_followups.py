"""Follow-ups (leads/followups.py): Done and Remove, the follow-ups page, "Your day" on the home page and the badge of
"Follow-ups" in the left menu."""

import datetime
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import Activity, AuditLog, ClientType, FollowUp, Lead
from .tests import LOGIN, Client
from .tests_crm_record import RecordBase

PAGE = reverse("followups")


class FollowUpBase(RecordBase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def plan(self, what="Send the price", days=0, user=None, lead=None, **extra):
        return FollowUp.objects.create(
            lead=lead or self.one, user=user or self.a, due=self.today + datetime.timedelta(days=days), what=what,
            created_by=self.b, **extra,
        )

    def done_url(self, item, pk=None, lead_pk=None):
        return reverse("followup_done", args=[pk or self.type.pk, lead_pk or item.lead_id, item.pk])

    def remove_url(self, item, pk=None, lead_pk=None):
        return reverse("followup_remove", args=[pk or self.type.pk, lead_pk or item.lead_id, item.pk])

    def snapshot(self):
        return (
            list(FollowUp.objects.order_by("pk").values_list("pk", "done_at", "done_by")),
            Activity.objects.count(),
            AuditLog.objects.filter(action__startswith="followup.").count(),
        )

    def counts(self, page):
        return {value: count for value, _, count in page.context["tabs"]}

    def shown(self, page):
        return [item.what for item, _, _ in page.context["lines"]]


class DoneAndRemoveTests(FollowUpBase):
    def test_signed_out_goes_to_login_and_changes_nothing(self):
        item = self.plan()
        before = self.snapshot()
        self.assertRedirects(self.get(PAGE, client=Client()), f"{LOGIN}?next={PAGE}", fetch_redirect_response=False)
        for url in (self.done_url(item), self.remove_url(item)):
            sent = self.post(url, {"back": "home"}, client=Client())
            self.assertEqual(sent.status_code, 302, url)
            self.assertTrue(sent["Location"].startswith(LOGIN), url)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.get(self.done_url(item)).status_code, 405)  # changes by POST only

    def test_a_follow_up_of_another_client_type_or_lead_is_not_found_here(self):
        other = ClientType.objects.create(name="Wind", columns=["Name"])
        stranger = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, region=other.regions.create(name="Kent"))
        theirs = self.plan(lead=stranger)
        mine = self.plan(lead=self.lead(2))
        before = self.snapshot()
        wrong = [
            (self.type.pk, stranger.pk, theirs),  # this client type in the URL, the other's lead
            (self.type.pk, self.one.pk, theirs),  # a lead of this client type, a follow-up of the other's
            (self.type.pk, self.one.pk, mine),  # a follow-up of another lead of this client type
            (other.pk + 100, self.one.pk, mine),  # no such client type
        ]
        for pk, lead_pk, item in wrong:
            for url in (self.done_url(item, pk, lead_pk), self.remove_url(item, pk, lead_pk)):
                self.assertEqual(self.post(url, {"back": "lead"}).status_code, 404, url)
        self.assertEqual(self.snapshot(), before)

    def test_done_goes_on_the_timeline_once_and_a_second_press_changes_nothing(self):
        item = self.plan(user=self.b)
        sent = self.post(self.done_url(item), {"back": "lead", "note": "Price sent by post", "done_by": self.b.pk, "lead": 9})
        self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        item.refresh_from_db()
        self.assertIsNotNone(item.done_at)
        self.assertEqual(item.done_by, self.a)  # who pressed it, not a field from the request
        entry = Activity.objects.get()
        self.assertEqual(
            (entry.lead, entry.kind, entry.text, entry.label, entry.created_by),
            (self.one, "done", "Send the price\nPrice sent by post", "", self.a),
        )
        line = AuditLog.objects.get(action="followup.done")
        self.assertEqual(line.detail, f"client type {self.type.pk}: lead {self.one.pk}; follow-up {item.pk}")  # IDs only
        page = self.get(self.page)
        self.assertIn("Done: Send the price. It is on the timeline of No. 1.", self.said(page))
        self.assertContains(page, "<b>Follow-up done</b> · asha · ")
        self.assertContains(page, "<p>Send the price<br>Price sent by post</p>")
        self.assertContains(page, "Open follow-ups <small>0</small>")
        self.assertEqual(self.lead(1).changed_at, self.one.changed_at)  # the row itself is not touched

        before = self.snapshot()
        self.assertRedirects(self.post(self.done_url(item), {"back": "lead"}), self.page, fetch_redirect_response=False)
        self.assertEqual(self.snapshot(), before)
        self.assertIn("That follow-up was already done. Nothing changed.", self.said(self.get(self.page)))

    def test_remove_takes_an_open_one_away_and_keeps_a_done_one(self):
        item, kept = self.plan(), self.plan("Visit", days=1)
        page = self.get(self.page)
        self.assertNotContains(page, f'action="{self.done_url(item)}"')  # done there by ticking it in the Log form
        self.assertContains(page, f'action="{self.remove_url(item)}"')
        self.assertContains(page, 'aria-label="Remove: Send the price"')
        self.assertRedirects(self.post(self.remove_url(item), {"back": "lead"}), self.page, fetch_redirect_response=False)
        self.assertFalse(FollowUp.objects.filter(pk=item.pk).exists())
        self.assertEqual(
            AuditLog.objects.get(action="followup.remove").detail,
            f"client type {self.type.pk}: lead {self.one.pk}; follow-up {item.pk}",
        )
        self.assertEqual(Activity.objects.count(), 0)

        self.post(self.done_url(kept), {"back": "lead"})
        before = self.snapshot()
        self.post(self.remove_url(kept), {"back": "lead"})
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(FollowUp.objects.filter(pk=kept.pk).exists())
        self.assertIn("That follow-up is done, so it stays in the lead's history.", self.said(self.get(self.page)))

    def test_a_note_too_long_is_refused_and_nothing_is_written(self):
        item = self.plan()
        before = self.snapshot()
        self.post(self.done_url(item), {"back": "lead", "note": "x" * 2001})
        self.assertEqual(self.snapshot(), before)
        self.assertIn("The note can be at most 2,000 characters. Nothing was saved.", self.said(self.get(self.page)))

    def test_a_locked_client_type_takes_neither_and_shows_no_buttons(self):
        item = self.plan()
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        before = self.snapshot()
        for url in (self.done_url(item), self.remove_url(item)):
            sent = self.post(url, {"back": "home"})
            self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        self.assertEqual(self.snapshot(), before)
        for page in (self.get(PAGE), self.get(reverse("home")), self.get(self.page)):
            self.assertNotContains(page, self.done_url(item))
            self.assertNotContains(page, self.remove_url(item))
        self.assertContains(self.get(PAGE), "🔒 Locked")
        self.assertContains(self.get(reverse("home")), "🔒 Locked")

    def test_back_goes_only_to_fixed_pages(self):
        first, second, third, fourth = self.plan(), self.plan("Visit"), self.plan("Ring"), self.plan("Write")
        qs = "tab=done&whose=junk&page=x&next=https://evil.example/&evil=1"
        sent = self.post(self.done_url(first), {"back": "followups", "qs": qs})
        self.assertRedirects(sent, f"{PAGE}?tab=done", fetch_redirect_response=False)
        sent = self.post(self.done_url(second), {"back": "home"})
        self.assertRedirects(sent, reverse("home"), fetch_redirect_response=False)
        sent = self.post(self.remove_url(third), {"back": "https://evil.example/"})
        self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        sent = self.post(self.remove_url(fourth), {"back": "followups", "qs": f"whose={self.b.pk}&tab=today&page=2"})
        self.assertRedirects(sent, f"{PAGE}?tab=today&whose={self.b.pk}&page=2", fetch_redirect_response=False)


class FollowUpsPageTests(FollowUpBase):
    def test_each_line_names_its_lead_and_who_and_the_tabs_count(self):
        self.plan("<b>Ring</b> back", days=-2)
        self.plan("Send the price")
        self.plan("Visit", days=5, lead=self.lead(2))
        self.plan("Old one", days=-40, done_at=timezone.now() - datetime.timedelta(days=31), done_by=self.a)
        self.plan("Sent", days=-1, done_at=timezone.now(), done_by=self.b)
        page = self.get(PAGE)
        self.assertEqual(self.counts(page), {"overdue": 1, "today": 1, "upcoming": 1, "done": 1})
        self.assertEqual(page.context["tab"], "overdue")  # opens on what is overdue, when there is some
        self.assertContains(page, "&lt;b&gt;Ring&lt;/b&gt; back")
        self.assertNotContains(page, "<b>Ring</b>")
        first = FollowUp.objects.get(what="<b>Ring</b> back")
        back = "back=followups&amp;qs=tab%3Doverdue%26whose%3Dme%26page%3D1"
        self.assertContains(page, f'<a href="{self.page}?fu={first.pk}&amp;{back}">Solar · No. 1 · Asha</a>')
        self.assertContains(page, "for asha · planned by ben")
        self.assertContains(page, 'class="due late"')
        self.assertContains(page, '<input type="hidden" name="qs" value="tab=overdue&amp;whose=me&amp;page=1">')
        self.assertContains(page, f'<a href="{PAGE}" title="Follow-ups: 2 due today or earlier" aria-label="Follow-ups, 2 due" class="on" aria-current="page">')
        self.assertEqual(self.shown(self.get(PAGE, {"tab": "today"})), ["Send the price"])
        self.assertEqual(self.shown(self.get(PAGE, {"tab": "upcoming"})), ["Visit"])
        done = self.get(PAGE, {"tab": "done"})
        self.assertEqual(self.shown(done), ["Sent"])  # the one done 31 days ago is past the Done tab
        self.assertContains(done, "done ")
        self.assertNotContains(done, "/done/")  # a done one has no buttons

    def test_whose_filter_and_junk_is_harmless(self):
        self.plan("Mine")
        self.plan("Bens", user=self.b)
        self.assertEqual(self.shown(self.get(PAGE, {"tab": "today"})), ["Mine"])  # Mine by default
        self.assertEqual(self.shown(self.get(PAGE, {"tab": "today", "whose": self.b.pk})), ["Bens"])
        self.assertEqual(self.shown(self.get(PAGE, {"tab": "today", "whose": "all"})), ["Mine", "Bens"])
        for junk in ({"whose": "' OR 1=1--"}, {"whose": "99999999999999"}, {"whose": ["all", "me"], "tab": "nope"},
                     {"tab": "<script>", "page": "-1"}, {"page": "abc"}, {"whose": {"$ne": None}}):
            page = self.get(PAGE, junk)
            self.assertEqual(page.status_code, 200, junk)
            self.assertEqual(page.context["whose"], "me", junk)
            self.assertEqual(self.shown(page), ["Mine"], junk)
            self.assertNotContains(page, "<script>")
        off = self.b
        off.is_active = False
        off.save()
        self.assertEqual(self.get(PAGE, {"whose": off.pk}).context["whose"], "me")  # only active people are choices

    def test_fifty_per_page(self):
        FollowUp.objects.bulk_create(
            FollowUp(lead=self.one, user=self.a, due=self.today, what=f"Step {n}") for n in range(51)
        )
        first, second = self.get(PAGE, {"tab": "today"}), self.get(PAGE, {"tab": "today", "page": 2})
        self.assertEqual((len(first.context["lines"]), len(second.context["lines"])), (50, 1))
        self.assertContains(first, "Page 1 of 2 · 51 follow-ups")
        self.assertContains(first, 'href="?tab=today&amp;whose=me&amp;page=2"')

    def test_overdue_today_and_upcoming_split_at_midnight_nepal_time(self):
        day = self.today - datetime.timedelta(days=3)
        for what, due in (("Before", day - datetime.timedelta(days=1)), ("On the day", day), ("After", day + datetime.timedelta(days=1))):
            FollowUp.objects.create(lead=self.one, user=self.a, due=due, what=what)
        utc = datetime.timezone.utc
        just_before = datetime.datetime.combine(day - datetime.timedelta(days=1), datetime.time(18, 14), utc)  # 23:59 Nepal time
        just_after = datetime.datetime.combine(day - datetime.timedelta(days=1), datetime.time(18, 16), utc)  # 00:01 on the day
        with mock.patch("django.utils.timezone.now", return_value=just_before):
            page = self.get(PAGE, {"tab": "today"})
            self.assertEqual(self.counts(page), {"overdue": 0, "today": 1, "upcoming": 2, "done": 0})
            self.assertEqual(self.shown(page), ["Before"])
        with mock.patch("django.utils.timezone.now", return_value=just_after):
            page = self.get(PAGE, {"tab": "today"})
            self.assertEqual(self.counts(page), {"overdue": 1, "today": 1, "upcoming": 1, "done": 0})
            self.assertEqual(self.shown(page), ["On the day"])
            self.assertEqual(self.get(reverse("home")).context["day"]["counts"], {"overdue": 1, "today": 1, "upcoming": 1})


class DeleteRowsTests(FollowUpBase):
    """Rows with a timeline and follow-ups: deleting them counts rows only, and reads no cell text to do it."""

    def test_bulk_delete_and_region_delete_count_rows_not_their_timeline(self):
        for lead in (self.one, self.one, self.one, self.lead(2)):
            Activity.objects.create(lead=lead, kind="note", text="x")
        self.plan()
        with CaptureQueriesContext(connection) as queries:
            self.post(self.url, {"scope": "all", "qs": "", "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual(AuditLog.objects.get(action="leads.delete").detail, f"client type {self.type.pk}: 2 rows")
        self.assertIn("Deleted 2 rows.", self.said(self.get(self.url)))
        self.assertFalse(Lead.objects.exists() or Activity.objects.exists() or FollowUp.objects.exists())
        self.assertFalse([q["sql"] for q in queries if '"search"' in q["sql"]])

        self.do_import(region=self.uk.pk)  # rows 3 and 4
        for _ in range(4):
            Activity.objects.create(lead=self.lead(3), kind="note", text="x")
        AuditLog.objects.all().delete()
        with CaptureQueriesContext(connection) as queries:
            self.post(reverse("type_delete", args=[self.type.pk]), {"what": self.uk.pk, "name": "Solar"})
        self.assertEqual(
            AuditLog.objects.get(action="leads.delete").detail, f"client type {self.type.pk}: all 2 rows of region {self.uk.pk} (UK)"
        )
        self.assertFalse(Lead.objects.exists() or Activity.objects.exists())
        self.assertFalse([q["sql"] for q in queries if '"search"' in q["sql"]])


class YourDayTests(FollowUpBase):
    def test_your_day_shows_only_your_own_that_are_due(self):
        self.plan("Ring Asha", days=-2)
        self.plan("Email Ben", lead=self.lead(2))
        self.plan("Visit", days=3)
        self.plan("Later", days=10)
        self.plan("Bens call", user=self.b)
        self.plan("Done already", days=-1, done_at=timezone.now(), done_by=self.a)
        home = self.get(reverse("home"))
        self.assertEqual(home.context["day"]["counts"], {"overdue": 1, "today": 1, "upcoming": 2})
        self.assertEqual([item.what for item, _, _ in home.context["day"]["lines"]], ["Ring Asha", "Email Ben"])
        for gone in ("Bens call", "Visit", "Later", "Done already", "Nothing due today"):
            self.assertNotContains(home, gone)
        self.assertContains(home, f'href="{PAGE}?tab=overdue&amp;whose=me" class="late">Overdue <span>1</span>')
        self.assertContains(home, f'href="{PAGE}?tab=upcoming&amp;whose=me">Upcoming <span>2</span>')
        ring = FollowUp.objects.get(what="Ring Asha")
        self.assertContains(home, f'href="{self.page}?fu={ring.pk}&amp;back=home">Solar · No. 1 · Asha</a>')
        self.assertContains(home, '<input type="hidden" name="back" value="home">')
        self.assertNotContains(home, "/remove/")  # only Done here
        self.assertContains(home, "Solar · No. 2 · Ben</a>")
        self.assertContains(home, "Client types")  # the rest of the home page is still there

        bens = self.get(reverse("home"), client=self._as(self.b))
        self.assertEqual([item.what for item, _, _ in bens.context["day"]["lines"]], ["Bens call"])

    def test_no_template_comment_shows_as_text(self):
        # {# #} is one line only: one over two lines was printed on Your day under every follow-up (browser check).
        from pathlib import Path

        for path in Path(__file__).parent.glob("templates/leads/*.html"):
            for at, line in enumerate(path.read_text().splitlines(), 1):
                self.assertFalse("{#" in line and "#}" not in line, f"{path.name}:{at}")
        self.plan("Ring Asha", days=-2)
        self.assertNotContains(self.get(reverse("home")), "{#")

    def test_nothing_due_says_so_in_one_line(self):
        self.plan("Visit", days=3)
        home = self.get(reverse("home"))
        self.assertContains(home, "Nothing due today. Open a lead and plan its next step.")
        self.assertContains(home, "Upcoming <span>1</span>")

    def test_done_from_your_day_returns_home(self):
        item = self.plan()
        self.assertRedirects(self.post(self.done_url(item), {"back": "home"}), reverse("home"), fetch_redirect_response=False)
        self.assertContains(self.get(reverse("home")), "Nothing due today.")

    def test_menu_badge_counts_your_follow_ups_due_today_or_earlier(self):
        self.plan("Overdue", days=-1)
        self.plan("Today")
        self.plan("Tomorrow", days=1)
        self.plan("Done", days=-3, done_at=timezone.now(), done_by=self.a)
        self.plan("Bens", days=-1, user=self.b)
        self.assertContains(self.get(reverse("home")), '<span>Follow-ups</span><b class="badge">2</b></a>')
        self.assertContains(self.get(self.page), '<b class="badge">2</b>')  # on every signed-in page
        self.assertContains(self.get(reverse("home"), client=self._as(self.b)), '<b class="badge">1</b>')
        FollowUp.objects.filter(user=self.a).update(done_at=timezone.now())
        home = self.get(reverse("home"))
        self.assertNotContains(home, 'class="badge"')
        self.assertContains(home, f'<a href="{PAGE}" title="Follow-ups" aria-label="Follow-ups"><svg')

    def _as(self, user):
        client = Client()
        client.force_login(user)
        return client
