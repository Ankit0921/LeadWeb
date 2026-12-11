"""The board of a client type (leads/board.py): one column per label with its cards, moving a card, and the links to
the board from the left menu, the lead table and a lead's page."""

import datetime

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .board import CARDS
from .models import Activity, AuditLog, ClientType, FollowUp, Lead
from .tests import LOGIN, Client
from .tests_crm_record import RecordBase


class BoardBase(RecordBase):
    def setUp(self):
        super().setUp()
        self.board = reverse("board", args=[self.type.pk])
        self.move_url = reverse("board_move", args=[self.type.pk])

    def move(self, lead, status, client=None, **extra):
        return self.post(self.move_url, {"lead": lead.pk, "status": status, **extra}, client=client)

    def columns(self, page):
        """{column: (count, [row numbers of its cards], more)}"""
        return {c["name"]: (c["count"], [lead.number for lead, _ in c["cards"]], c["more"]) for c in page.context["columns"]}

    def snapshot(self):
        rows = Lead.objects.order_by("pk").values_list("status", "status_changed_at", "status_changed_by", "changed_at")
        return list(rows), Activity.objects.count(), AuditLog.objects.filter(action="board.move").count()

    def more_rows(self, count, **fields):
        """`count` more rows of this client type, numbered after the last, each changed a minute after the one before."""
        start, now = Lead.objects.filter(client_type=self.type).count() + 1, timezone.now()
        Lead.objects.bulk_create(
            Lead(client_type=self.type, number=n, data={"Name": f"Row {n}"}, search=f"row {n}", region=self.uk,
                 changed_at=now - datetime.timedelta(minutes=1000 - n), **fields)
            for n in range(start, start + count)
        )


class BoardPageTests(BoardBase):
    def test_signed_out_goes_to_login_and_changes_nothing(self):
        before = self.snapshot()
        self.assertRedirects(self.get(self.board, client=Client()), f"{LOGIN}?next={self.board}", fetch_redirect_response=False)
        sent = self.move(self.one, "demo", client=Client())
        self.assertEqual(sent.status_code, 302)
        self.assertTrue(sent["Location"].startswith(LOGIN))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.get(self.move_url).status_code, 405)  # moves by POST only
        self.assertEqual(self.get(reverse("board", args=[self.type.pk + 100])).status_code, 404)

    def test_one_column_per_label_in_order_with_its_count_and_cards(self):
        self.move(self.one, "demo")
        FollowUp.objects.create(lead=self.one, user=self.a, due=timezone.localdate() - datetime.timedelta(days=1), what="Ring")
        FollowUp.objects.create(lead=self.one, user=self.a, due=timezone.localdate() - datetime.timedelta(days=9), what="Old",
                                done_at=timezone.now())  # done: not the next one
        FollowUp.objects.create(lead=self.lead(2), user=self.a, due=timezone.localdate() + datetime.timedelta(days=3), what="Visit")
        page = self.get(self.board)
        self.assertEqual(
            self.columns(page),
            {"No label": (1, [2], 0), "Demo": (1, [1], 0), "Closed": (0, [], 0), "Cancel": (0, [], 0)},
        )
        self.assertEqual([c["value"] for c in page.context["columns"]], ["clear", "demo", "closed", "cancel"])
        self.assertContains(page, '<section class="board-col c-blue" data-board-column="demo"')
        self.assertContains(page, '<section class="board-col" data-board-column="clear"')
        lead_page = reverse("lead", args=[self.type.pk, self.one.pk])
        self.assertContains(page, f'<a href="{lead_page}"><b>No. 1</b> Asha · Kent</a>')  # the first two filled cells
        self.assertContains(page, "<small>UK · nobody</small>")
        self.assertContains(page, '<small class="late">Next follow-up')  # overdue: red, and said in words
        self.assertContains(page, " · overdue</small>", count=1)
        self.assertContains(page, "<small>Next follow-up", count=1)  # row 2's is ahead
        self.assertContains(page, '<option value="demo" selected>Demo</option>', count=1)
        self.assertContains(page, "<title>Board · Solar · LeadWeb</title>")  # no lead text in the browser's history

        Lead.objects.filter(pk=self.one.pk).update(data={"Name": '<img src=x onerror="alert(1)">'})
        page = self.get(self.board)
        self.assertNotContains(page, "<img src=x")
        self.assertContains(page, "&lt;img src=x")

    def test_filters_given_to_region_and_search_and_junk_is_left_out(self):
        kent = self.type.regions.create(name="Kent")
        Lead.objects.filter(pk=self.one.pk).update(assigned_to=self.a, region=kent)
        shown = lambda **query: sorted(n for _, cards, _ in self.columns(self.get(self.board, query)).values() for n in cards)
        self.assertEqual(shown(), [1, 2])
        self.assertEqual(shown(assigned="me"), [1])
        self.assertEqual(shown(assigned="none"), [2])
        self.assertEqual(shown(assigned=self.b.pk), [])
        self.assertEqual(shown(region=kent.pk), [1])
        self.assertEqual(shown(q="BEN"), [2])
        self.assertEqual(shown(q="' OR 1=1--"), [])  # check 17: text, not SQL
        junk = self.get(self.board, {"region": "999", "assigned": "x", "q": "a" * 101, "status": "demo", "tab": "labeled"})
        self.assertEqual(sorted(n for _, cards, _ in self.columns(junk).values() for n in cards), [1, 2])  # all left out
        self.assertContains(junk, '<p class="flash error">Region: Select a valid choice.')

    def test_a_column_shows_at_most_30_cards_newest_change_first_and_links_the_rest(self):
        self.more_rows(CARDS + 5)  # rows 3 to 37, row 37 changed last; rows 1 and 2 were never changed
        page = self.get(self.board)
        count, cards, more = self.columns(page)["No label"]
        self.assertEqual((count, len(cards), more), (37, CARDS, 7))
        self.assertEqual(cards[:3], [37, 36, 35])
        self.assertEqual(cards[-1], 8)
        table = reverse("leads", args=[self.type.pk])
        self.assertContains(page, f'<a href="{table}?assigned=&amp;tab=unlabeled">+ 7 more: open in the table</a>')
        self.assertContains(self.get(table, {"assigned": "", "tab": "unlabeled"}), "Page 1 of 1 · 37 rows")

        Lead.objects.filter(client_type=self.type, number__gte=3).update(status="closed")
        page = self.get(self.board, {"region": self.uk.pk, "q": "row"})
        self.assertEqual(self.columns(page)["Closed"][2], 5)
        self.assertContains(page, f'<a href="{table}?assigned=&amp;region={self.uk.pk}&amp;q=row&amp;tab=labeled&amp;status=closed">')

    def test_no_query_per_card(self):
        def queries():
            with CaptureQueriesContext(connection) as seen:
                self.assertEqual(self.get(self.board).status_code, 200)
            return len(seen)

        few = queries()
        self.more_rows(CARDS, assigned_to=self.b)
        for lead in Lead.objects.filter(client_type=self.type):
            FollowUp.objects.create(lead=lead, user=self.a, due=timezone.localdate(), what="Ring")
        self.assertEqual(queries(), few)

    def test_the_cards_are_picked_before_their_details_are_read(self):
        # At 200,000 rows the window over every row costs about 0.6 s when it also carries each row's cells, people
        # and next follow-up, and about 0.1 s over the ids alone; the details are then read for the kept cards only.
        with CaptureQueriesContext(connection) as seen:
            self.assertEqual(self.get(self.board).status_code, 200)
        sql = [query["sql"] for query in seen if "ROW_NUMBER" in query["sql"]]
        self.assertEqual(len(sql), 1)
        at = sql[0].index("ROW_NUMBER")
        self.assertRegex(sql[0][sql[0].rindex("SELECT", 0, at):at], r'^SELECT "\w+"\."id" AS "\w+", $')


class MoveTests(BoardBase):
    def test_move_a_card_to_another_column(self):
        page = self.get(self.board)
        other = ClientType.objects.create(name="Wind")
        sent = self.move(
            self.one, "demo", seen=page.context["seen"].isoformat(), qs=f"assigned=&region={self.uk.pk}&q=asha",
            assigned_to=self.b.pk, number=99, client_type=other.pk, data="{}",  # not read: ignored
        )
        self.assertRedirects(sent, f"{self.board}?assigned=&region={self.uk.pk}&q=asha#card-{self.one.pk}", fetch_redirect_response=False)
        lead = self.lead(1)
        self.assertEqual((lead.status, lead.status_changed_by, lead.changed_by, lead.assigned_to), ("demo", self.a, self.a, None))
        self.assertEqual((lead.number, lead.client_type, lead.data["Name"]), (1, self.type, "Asha"))
        self.assertEqual(self.lead(2).status, "")
        entry = Activity.objects.get()
        self.assertEqual((entry.lead, entry.kind, entry.label, entry.created_by), (lead, "note", "Demo", self.a))
        self.assertEqual(
            list(AuditLog.objects.filter(action="board.move").values_list("detail", flat=True)),
            [f"client type {self.type.pk}: lead {lead.pk} (No. 1) to label demo"],
        )
        self.assertIn("Moved No. 1 to Demo.", self.said(self.get(self.board)))
        self.assertContains(self.get(reverse("lead", args=[self.type.pk, lead.pk])), "moved to <b>Demo</b>")

        self.move(self.one, "clear")
        self.assertEqual(self.lead(1).status, "")
        self.assertEqual(Activity.objects.first().label, "No label")
        before = self.snapshot()
        self.assertRedirects(self.move(self.one, "clear"), f"{self.board}?assigned=#card-{self.one.pk}", fetch_redirect_response=False)
        self.assertIn("No. 1 is already in No label. Nothing changed.", self.said(self.get(self.board)))
        self.assertEqual(self.snapshot(), before)

    def test_junk_is_refused_and_changes_nothing(self):
        before = self.snapshot()
        for data in (
            {"lead": self.one.pk, "status": "hacked"}, {"lead": self.one.pk, "status": ""}, {"lead": self.one.pk},
            {"lead": "abc", "status": "demo"}, {"lead": "9" * 30, "status": "demo"}, {"status": "demo"},
        ):
            sent = self.post(self.move_url, {**data, "qs": "next=https://evil.example"})
            self.assertRedirects(sent, f"{self.board}?assigned=", fetch_redirect_response=False)  # never off this site (X03)
            self.assertIn("That is not a choice on this page. Nothing was moved.", self.said(self.get(self.board)), data)
        self.assertEqual(self.snapshot(), before)

    def test_a_lead_of_another_client_type_is_not_found_here(self):
        other = ClientType.objects.create(name="Wind", columns=["Name"])
        stranger = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, region=other.regions.create(name="Kent"))
        before = self.snapshot()
        self.assertEqual(self.move(stranger, "demo").status_code, 404)  # this client type in the URL, the other's row
        self.assertEqual(self.post(reverse("board_move", args=[other.pk + 100]), {"lead": self.one.pk, "status": "demo"}).status_code, 404)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(Lead.objects.get(pk=stranger.pk).status, "")

    def test_the_redirect_keeps_only_valid_filters(self):
        sent = self.move(self.one, "demo", qs="assigned=me&region=999&q=x&tab=labeled&next=//evil.example")
        self.assertEqual(sent["Location"], f"{self.board}?assigned=me&q=x#card-{self.one.pk}")

    def test_in_a_divided_list_a_move_from_an_old_page_is_refused(self):
        Lead.objects.filter(client_type=self.type).update(assigned_to=self.a)  # divided: asha holds both rows
        stale = self.get(self.board).context["seen"].isoformat()
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.one.pk}:closed"}, client=ben)  # ben labels the row after that
        refused = self.move(self.one, "demo", seen=stale)
        self.assertRedirects(refused, f"{self.board}?assigned=", fetch_redirect_response=False)
        self.assertIn("Conflict: ben changed row No. 1", self.said(self.get(self.board)))
        self.assertEqual(self.lead(1).status, "closed")
        self.assertFalse(Activity.objects.exists())
        self.assertFalse(AuditLog.objects.filter(action="board.move").exists())
        self.assertTrue(AuditLog.objects.filter(action="leads.conflict").exists())

        self.move(self.one, "demo", seen=self.get(self.board).context["seen"].isoformat())  # after Sync it goes through
        self.assertEqual(self.lead(1).status, "demo")

    def test_in_a_list_nobody_divided_the_last_change_wins(self):
        stale = self.get(self.board).context["seen"].isoformat()
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.one.pk}:closed"}, client=ben)
        self.move(self.one, "demo", seen=stale)
        self.assertEqual(self.lead(1).status, "demo")

    def test_a_locked_list_shows_no_move_forms_and_takes_no_move(self):
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        page = self.get(self.board)
        self.assertContains(page, "🔒 Locked by ben on")
        for missing in (self.move_url, "data-label", 'name="seen"', "+ Add lead"):
            self.assertNotContains(page, missing)
        self.assertContains(page, "<b>No. 1</b>")  # looking still works
        before = self.snapshot()
        ben = Client()
        ben.force_login(self.b)  # the person who locked it is held to it too
        for client in (self.client, ben):
            sent = self.move(self.one, "demo", client=client)
            self.assertRedirects(sent, self.board, fetch_redirect_response=False)
        self.assertIn("Nothing was changed. Unlock it first", self.said(self.get(self.board)))
        self.assertEqual(self.snapshot(), before)


class BoardLinkTests(BoardBase):
    def test_the_menu_the_lead_table_and_a_leads_page_link_to_the_board(self):
        page = self.get(self.board)
        self.assertContains(page, f'<a href="{self.board}" class="on" aria-current="page">Board</a>')
        self.assertContains(page, '<details name="lists" open>\n        <summary title="Solar">', count=1)
        self.assertContains(self.get(reverse("users")), f'<a href="{self.board}">Board</a>')  # in the menu everywhere
        self.assertContains(self.get(self.url, {"assigned": ""}), f'<a class="button ghost" href="{self.board}">Board</a>')
        self.assertContains(self.get(self.page), f'<a class="button ghost" href="{self.board}#card-{self.one.pk}">Board</a>')
        self.assertContains(page, f'<a class="button ghost" href="{self.url}?assigned=">Table</a>')
