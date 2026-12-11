"""The dashboard and the search box of the top bar (leads/dashboard.py), and the order of the left menu. Both pages
only read, so there is no lead of another client type to refuse, no lock to obey and no audit line to write: the
tests check instead that looking changes nothing and works on a locked list too."""

import datetime

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .models import Activity, AuditLog, ClientType, FollowUp, Lead
from .tests import LOGIN, PASSWORD, Client, User
from .tests_crm_record import RecordBase

DASH = reverse("dashboard")
SEARCH = reverse("search")


class DashboardBase(RecordBase):
    """Solar: No. 1 Asha (Demo, set now by asha, given to asha), No. 2 Ben (no label, given to ben).
    Wind: No. 1 Zed (Closed, set 40 days ago by ben, given to nobody).
    Activities: a call on Asha by asha now; a note on Zed by ben 20 days ago.
    Follow-ups: asha's overdue one on Asha, ben's for today on Ben, ben's for tomorrow on Zed, and a done one."""

    def setUp(self):
        super().setUp()
        now, day = timezone.now(), datetime.timedelta(days=1)
        self.today = timezone.localdate()
        Lead.objects.filter(pk=self.one.pk).update(
            status="demo", status_changed_at=now, status_changed_by=self.a, assigned_to=self.a
        )
        self.two = self.lead(2)
        Lead.objects.filter(pk=self.two.pk).update(assigned_to=self.b)
        self.wind = ClientType.objects.create(name="Wind", columns=["Name"])
        self.zed = Lead.objects.create(
            client_type=self.wind, number=1, data={"Name": "Zed"}, search="zed", region=self.wind.regions.create(name="Kent"),
            status="closed", status_changed_at=now - 40 * day, status_changed_by=self.b,
        )
        Activity.objects.create(lead=self.one, kind="call", text="Rang", created_by=self.a)
        old = Activity.objects.create(lead=self.zed, kind="note", text="Old note", created_by=self.b)
        Activity.objects.filter(pk=old.pk).update(created_at=now - 20 * day)
        FollowUp.objects.create(lead=self.one, user=self.a, due=self.today - day, what="Overdue one", created_by=self.a)
        FollowUp.objects.create(lead=self.two, user=self.b, due=self.today, what="Today one", created_by=self.a)
        FollowUp.objects.create(lead=self.zed, user=self.b, due=self.today + day, what="Later one", created_by=self.b)
        FollowUp.objects.create(
            lead=self.zed, user=self.a, due=self.today - day, what="Done one", created_by=self.b, done_at=now, done_by=self.a
        )

    def dash(self, **query):
        page = self.get(DASH, query)
        self.assertEqual(page.status_code, 200)
        return page

    def snapshot(self):
        rows = Lead.objects.order_by("pk").values_list("status", "status_changed_at", "assigned_to", "changed_at")
        return list(rows), Activity.objects.count(), FollowUp.objects.count(), AuditLog.objects.count()

    def found(self, q):
        page = self.get(SEARCH, {"q": q})
        self.assertEqual(page.status_code, 200)
        return page, [(lead.client_type.name, lead.number) for lead, _, _ in page.context["results"] or []]


class DashboardTests(DashboardBase):
    def test_signed_out_goes_to_login(self):
        for url in (DASH, SEARCH):
            self.assertRedirects(self.get(url, client=Client()), f"{LOGIN}?next={url}", fetch_redirect_response=False)
        sent = self.get(SEARCH, {"q": "asha"}, client=Client())
        self.assertTrue(sent["Location"].startswith(LOGIN))
        self.assertNotIn(b"Asha", sent.content)
        self.assertNotContains(Client().get(LOGIN, secure=True), 'class="find"')  # no search box before login
        self.assertEqual(self.post(DASH).status_code, 405)  # both pages only read
        self.assertEqual(self.post(SEARCH, {"q": "asha"}).status_code, 405)

    def test_numbers_on_a_small_known_data_set(self):
        page = self.dash()
        self.assertEqual(
            page.context["tiles"], {"leads": 3, "unlabeled": 1, "labeled": 1, "logged": 1, "overdue": 1, "today": 1}
        )
        self.assertContains(page, "<b>3</b><span>Leads</span>")
        stages = [(s["name"], s["count"], s["share"], s["url"]) for s in page.context["pipeline"]]
        self.assertEqual(stages, [("No label", 1, 33, ""), ("Demo", 1, 33, ""), ("Closed", 1, 33, ""), ("Cancel", 0, 0, "")])
        self.assertContains(page, '<progress max="3" value="1" aria-label="Demo: share of all leads">33%</progress>')
        by_type = [(t["type"].name, t["total"], t["unlabeled"], t["labels"], t["share"]) for t in page.context["by_type"]]
        self.assertEqual(by_type, [("Solar", 2, 1, [1, 0, 0], 50), ("Wind", 1, 0, [0, 1, 0], 100)])
        team = {t["person"].username: (t["rows"], t["unlabeled"], t["labeled"], t["logged"], t["open"], t["overdue"])
                for t in page.context["team"]}
        self.assertEqual(team, {"asha": (1, 0, 1, 1, 1, 1), "ben": (1, 1, 0, 0, 2, 0)})
        self.assertEqual([entry.text for entry, _, _ in page.context["recent"]], ["Rang", "Old note"])
        self.assertContains(page, f'<a href="{self.page}">Solar · No. 1 · Asha</a>')

        longer = self.dash(period="90")
        self.assertEqual((longer.context["tiles"]["labeled"], longer.context["tiles"]["logged"]), (2, 2))
        self.assertContains(longer, "Last 90 days · every client type")

    def test_one_client_type_narrows_every_number_and_links_its_stages(self):
        page = self.dash(period="90", type=str(self.type.pk))
        self.assertEqual(
            page.context["tiles"], {"leads": 2, "unlabeled": 1, "labeled": 1, "logged": 1, "overdue": 1, "today": 1}
        )
        self.assertEqual([t["type"].name for t in page.context["by_type"]], ["Solar"])
        team = {t["person"].username: (t["rows"], t["labeled"], t["logged"], t["open"]) for t in page.context["team"]}
        self.assertEqual(team, {"asha": (1, 1, 1, 1), "ben": (1, 0, 0, 1)})  # Zed's follow-up and note are Wind's
        self.assertEqual([entry.text for entry, _, _ in page.context["recent"]], ["Rang"])
        urls = [s["url"] for s in page.context["pipeline"]]
        self.assertEqual(urls[:2], [f"{self.url}?tab=unlabeled&assigned=", f"{self.url}?tab=labeled&status=demo&assigned="])
        self.assertContains(page, f'<a href="{reverse("board", args=[self.type.pk])}">Open the board</a>')
        self.assertContains(page, f'<option value="{self.type.pk}" selected>Solar</option>')
        self.assertContains(page, "<b>1</b><span>Follow-ups overdue in Solar</span></div>")  # counted here, so no
        self.assertNotContains(page, "whose=all")  # link to a page that shows every client type's
        self.assertContains(self.dash(), "<span>Follow-ups overdue, everyone's</span></a>")

    def test_junk_in_the_filters_is_dropped_and_looking_changes_nothing(self):
        default = self.dash().context["tiles"]
        before = self.snapshot()
        for period in ("", "8", "-7", "7.0", "7 OR 1=1", "x" * 5000, "30\x00"):
            for kind in ("", "abc", "-1", str(self.wind.pk + 99), "' OR 1=1--", "1e3"):
                page = self.dash(period=period, type=kind)
                self.assertEqual(page.context["tiles"], default, (period, kind))
                self.assertEqual((page.context["period"], page.context["chosen"]), ("7", ""))
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now())  # a locked list is still counted
        self.assertEqual(self.dash().context["tiles"], default)
        self.assertEqual(self.snapshot(), before)  # no row, entry or audit line

    def test_the_number_of_queries_does_not_grow_with_rows_or_people(self):
        def queries():
            with CaptureQueriesContext(connection) as seen:
                self.dash(period="90")
            return len(seen)

        before = queries()
        people = [User.objects.create_user(f"p{n}", password=PASSWORD) for n in range(5)]
        now = timezone.now()
        Lead.objects.bulk_create(
            Lead(client_type=self.wind, number=n, data={"Name": f"Row {n}"}, search=f"row {n}", status="cancel",
                 status_changed_at=now, status_changed_by=people[n % 5], assigned_to=people[n % 5])
            for n in range(2, 32)
        )
        rows = list(Lead.objects.filter(client_type=self.wind))
        results = ["", "spoke", "no_answer", "voicemail", "call_back", "wrong_number"]  # calls of every result, by 5 people
        Activity.objects.bulk_create(
            Activity(lead=lead, kind="call", text="x", result=results[n % 6], created_by=people[n % 5]) for n, lead in enumerate(rows)
        )
        FollowUp.objects.bulk_create(
            FollowUp(lead=lead, user=people[1], due=self.today, what="x") for lead in rows[:10]
        )
        self.assertEqual(queries(), before)
        self.assertEqual(self.dash().context["tiles"]["leads"], 33)
        self.assertEqual(self.dash().context["calls_today"], 32)  # "Rang", and one on each of the 31 Wind rows

    def test_menu_order_and_the_search_box_on_every_page(self):
        page = self.dash().content.decode()
        marks = (
            'title="Your day and the client types"', 'title="Dashboard" class="on" aria-current="page"', 'title="Follow-ups',
            'id="menu-leads"', ">Settings</summary>",
        )
        places = [page.index(mark) for mark in marks]
        self.assertEqual(places, sorted(places))
        for url in (reverse("home"), self.url, self.page, reverse("followups"), reverse("board", args=[self.type.pk]), DASH):
            shown = self.get(url, {"assigned": ""})
            self.assertContains(shown, f'<form method="get" action="{SEARCH}" class="find" role="search">', msg_prefix=url)
            self.assertContains(shown, '<input type="search" name="q" value="" maxlength="80"', msg_prefix=url)
        self.assertNotContains(self.get(reverse("home")), 'title="Dashboard" class="on"')
        self.assertContains(self.get(reverse("home")), '<span>Your day</span></a>')
        found = self.get(SEARCH, {"q": "asha"})
        self.assertNotContains(found, 'class="on"')  # the search page marks nothing in the menu
        self.assertContains(found, '<input type="search" name="q" value="asha" maxlength="80"')  # the box keeps it


class SearchTests(DashboardBase):
    def test_finds_a_row_by_any_cell_whatever_the_capitals(self):
        self.assertEqual(self.found("ASHA")[1], [("Solar", 1)])
        self.assertEqual(self.found(" leeds ")[1], [("Solar", 2)])
        self.assertEqual(self.found("ZeD")[1], [("Wind", 1)])
        page, found = self.found("07911")
        self.assertEqual(found, [("Solar", 1), ("Solar", 2)])
        self.assertContains(page, "2 rows match.")
        self.assertContains(page, f'<a href="{self.page}" title="Open row 1">No. 1</a>')
        self.assertContains(page, '<td class="cells-3">Asha · Kent · 07911 123456</td>')  # the first three filled cells
        self.assertContains(page, '<i class="dot c-blue" aria-hidden="true"></i> Demo')
        self.assertContains(page, "<td>ben</td>")
        self.assertContains(self.found("zed")[0], "<td>Nobody yet</td>")
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now())  # looking works on a locked list
        self.assertEqual(self.found("asha")[1], [("Solar", 1)])
        page, found = self.found("nobody has this")
        self.assertEqual(found, [])
        self.assertContains(page, "No row holds “nobody has this”.")

    def test_two_to_eighty_characters_or_nothing_is_searched(self):
        for q in ("a", "  a  ", "x" * 81):
            with CaptureQueriesContext(connection) as seen:
                page = self.get(SEARCH, {"q": q})
            self.assertIsNone(page.context["results"], q)
            self.assertContains(page, "Nothing was searched.")
            self.assertFalse([query for query in seen if '"leads_lead"."search"' in query["sql"]], q)  # nothing searched
        for query in ({}, {"q": ""}, {"q": "   "}):
            page = self.get(SEARCH, query)
            self.assertIsNone(page.context["results"])
            self.assertNotContains(page, "Nothing was searched.")
            self.assertContains(page, "2 to 80 characters")
        self.assertEqual(self.found("as")[1], [("Solar", 1)])
        self.assertEqual(self.found("x" * 80)[1], [])

    def test_at_most_100_results_by_client_type_then_number(self):
        alpha = ClientType.objects.create(name="Alpha", columns=["Name"])
        Lead.objects.create(client_type=alpha, number=7, data={"Name": "Row seven"}, search="row seven")
        Lead.objects.bulk_create(
            Lead(client_type=self.type, number=n, data={"Name": f"Row {n}"}, search=f"row {n}") for n in range(3, 108)
        )
        page, found = self.found("ROW")
        self.assertEqual(len(found), 100)
        self.assertEqual(found[:3], [("Alpha", 7), ("Solar", 3), ("Solar", 4)])
        self.assertEqual(page.context["more"], 106)
        self.assertContains(page, "106 rows match; here are the first 100")

    def test_search_never_matches_rows_by_html_and_shows_cells_as_text(self):
        Lead.objects.create(
            client_type=self.type, number=3, data={"Name": "<img src=x onerror=alert(1)>", "Location": "Paris"},
            search="<img src=x onerror=alert(1)>\nparis",
        )
        page, found = self.found("<IMG")
        self.assertEqual(found, [("Solar", 3)])
        self.assertContains(page, "&lt;img src=x onerror=alert(1)&gt; · Paris")
        self.assertNotContains(page, "<img src=x")
        # Words of the pages' HTML, SQL and the LIKE wildcards (% and _) match no row: only cell text is searched.
        for q in ("href", "nofollow", "class=", "<td", "c-blue", "' OR 1=1--", "%%", "__", "No. 1"):
            self.assertEqual(self.found(q)[1], [], q)
