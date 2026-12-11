"""Lead table, giving rows, pins, Sync and conflict tests. Divide has its own module, tests_divide.py."""

import re
from html import unescape

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from .models import AuditLog, ClientType, Lead, Pin
from .tests import PASSWORD, Base, User


class LeadTableTests(Base):
    def setUp(self):
        super().setUp()
        self.do_import()

    def quick(self, number, status):
        return self.post(self.url, {"quick": f"{self.lead(number).pk}:{status}", "qs": "tab=unlabeled"})

    def test_label_sets_date_and_author_only_when_it_changes(self):
        response = self.quick(1, "demo")
        self.assertEqual(response["Location"], f"{self.url}?tab=unlabeled#lead-{self.lead(1).pk}")
        first = self.lead(1)
        self.assertEqual((first.status, first.status_changed_by), ("demo", self.a))
        self.assertIsNotNone(first.status_changed_at)
        self.assertIsNone(self.lead(2).status_changed_at)
        self.quick(1, "demo")  # same label again: date stays
        self.assertEqual(self.lead(1).status_changed_at, first.status_changed_at)
        self.quick(1, "closed")
        self.assertGreater(self.lead(1).status_changed_at, first.status_changed_at)
        self.quick(1, "clear")
        self.assertEqual(self.lead(1).status, "")

    def test_bad_label_is_rejected(self):
        for value in (f"{self.lead(1).pk}:hacked", "abc:demo", "9" * 30 + ":demo"):
            self.assertEqual(self.post(self.url, {"quick": value}).status_code, 400)
        self.assertEqual(self.lead(1).status, "")

    def test_enter_presses_no_button_in_the_form_that_changes_many_rows(self):
        """A browser presses a form's first button when Enter is hit in a box of that form. Here the first
        button is an unseen one that does nothing, so no change or delete of many rows goes off by a stray Enter."""
        self.do_import()
        page = self.get(self.url).content.decode()
        form = page.rindex("<form", 0, page.index('name="shown"'))  # "shown": the form of many rows only
        self.assertTrue(page[page.index("<button", form):].startswith('<button name="noop" value="1"'))
        self.post(self.url, {"noop": "1"})
        self.assertContains(self.get(self.url), "Nothing was sent.")

    def test_tabs_filters_search_and_column_choice(self):
        self.quick(1, "cancel")
        rows = lambda **query: [lead.number for lead, *_ in self.get(self.url, query).context["rows"]]
        self.assertEqual(rows(tab="unlabeled"), [2])
        self.assertEqual(rows(tab="labeled"), [1])
        self.assertEqual(rows(status="cancel"), [1])
        self.assertEqual(rows(q="KENT"), [1])
        self.assertEqual(rows(q="' OR 1=1--"), [])  # check 17: treated as text
        self.assertEqual(rows(n_from=2, n_to=2), [2])
        self.assertEqual(rows(assigned="none"), [1, 2])
        page = self.get(self.url, {"c": ["0", "1"]})
        self.assertEqual(page.context["columns"], ["Name", "Location"])
        self.assertNotContains(page, "07911 123456")

    def test_junk_filter_input_is_harmless(self):  # check 16
        page = self.get(self.url, {"n_from": "abc", "status": "<script>", "region": "999", "c": "77", "page": "999"})
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "<script>")
        self.assertEqual(len(page.context["rows"]), 2)

    def test_bulk_change_ticked_rows_stays_inside_this_client_type(self):
        other = Lead.objects.create(client_type=ClientType.objects.create(name="Other"), number=1)
        region = self.type.regions.create(name="Kent")
        data = {"scope": "selected", "ids": [self.lead(1).pk, other.pk], "status": "closed",
                "region": region.pk, "assign": self.b.pk}
        self.post(self.url, data)
        first = self.lead(1)
        self.assertEqual((first.status, first.region, first.assigned_to), ("closed", region, self.b))
        other.refresh_from_db()
        self.assertEqual((other.status, other.assigned_to), ("", None))
        self.assertEqual(self.lead(2).status, "")

    def test_bulk_change_cannot_take_a_region_away(self):  # owner's rule, 2026-12-01
        region = self.type.regions.create(name="Kent")
        self.post(self.url, {"scope": "all", "qs": "", "region": region.pk})
        self.assertNotContains(self.get(self.url), "Remove region")
        page = self.get(self.post(self.url, {"scope": "all", "qs": "", "region": "clear"})["Location"])
        self.assertEqual(Lead.objects.filter(client_type=self.type, region=None).count(), 0)
        self.assertNotContains(page, "Changed 2 rows")

    def test_bulk_change_all_rows_in_filter(self):
        self.post(self.url, {"scope": "all", "qs": "n_from=2&n_to=2", "assign": self.b.pk, "status": "demo"})
        self.assertIsNone(self.lead(1).assigned_to)
        self.assertEqual((self.lead(2).assigned_to, self.lead(2).status), (self.b, "demo"))
        # A filter that stopped being valid must not turn into "every row".
        self.post(self.url, {"scope": "all", "qs": "region=999", "status": "closed"})
        self.assertEqual(self.lead(1).status, "")

    def test_delete_takes_the_word_and_its_own_button(self):
        """Enter in a box of the form presses the form's first button. Neither that one nor "Apply change"
        may delete, even with "all rows" chosen and DELETE typed into the folded box."""
        armed = {"scope": "all", "qs": "", "confirm_delete": "DELETE", "ids": [self.lead(1).pk]}
        for pressed in [{"noop": "1"}, {"bulk": "1"}, {"bulk": "1", "status": "closed"}, {}]:
            self.post(self.url, {**armed, **pressed})
            self.assertEqual(Lead.objects.count(), 2, pressed)
            self.assertEqual(self.lead(1).status, "", pressed)  # and nothing else was changed in its place
        self.post(self.url, {"scope": "all", "qs": "", "delete": "1"})  # the button without the word
        self.assertEqual(Lead.objects.count(), 2)
        self.assertFalse(AuditLog.objects.filter(action="leads.delete").exists())
        self.post(self.url, {"scope": "all", "qs": "", "status": "closed", "noop": "1"})  # Enter with a change chosen
        self.assertEqual(self.lead(1).status, "")
        self.post(self.url, {**armed, "delete": "1"})
        self.assertEqual(Lead.objects.count(), 0)

    def test_delete_needs_the_word(self):
        self.post(self.url, {"scope": "all", "qs": "", "confirm_delete": "delete", "delete": "1"})
        self.assertEqual(Lead.objects.count(), 2)
        self.post(self.url, {"scope": "selected", "ids": [self.lead(1).pk], "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual([lead.number for lead in Lead.objects.all()], [2])
        self.assertTrue(AuditLog.objects.filter(action="leads.delete").exists())

    def test_rows_of_a_switched_off_person_can_be_listed_and_moved(self):
        Lead.objects.filter(number=1).update(assigned_to=self.b)
        self.post(reverse("user_active", args=[self.b.pk]), {"active": "0"})
        page = self.get(self.url, {"assigned": self.b.pk})
        self.assertEqual(page.context["form"].errors, {})
        self.assertEqual([lead.number for lead, *_ in page.context["rows"]], [1])  # his rows only
        self.assertContains(page, "ben (switched off)</option>", count=1)  # in the filter, not in "Give to"
        self.post(self.url, {"scope": "selected", "ids": [self.lead(2).pk], "assign": self.b.pk})
        self.assertIsNone(self.lead(2).assigned_to)  # nothing new can be given to him
        moved = self.post(self.url, {"scope": "all", "qs": f"assigned={self.b.pk}", "assign": self.a.pk})
        self.assertEqual([self.lead(1).assigned_to, self.lead(2).assigned_to], [self.a, None])
        # He holds nothing here now and is no longer a choice, so the page does not go back to that filter.
        self.assertEqual(moved["Location"], f"{self.url}?")
        back = self.get(self.get(moved["Location"])["Location"])  # on to her own rows, which now hold his
        self.assertEqual((back.context["form"].errors, [lead.number for lead, *_ in back.context["rows"]]), ({}, [1]))
        self.assertNotContains(back, "Given to: Select a valid choice")
        Lead.objects.filter(number=2).update(assigned_to=self.b)
        his = {"scope": "all", "qs": f"assigned={self.b.pk}&tab=all", "confirm_delete": "DELETE", "delete": "1"}
        self.assertEqual(self.post(self.url, his)["Location"], f"{self.url}?tab=all")  # the same after a delete
        self.assertNotContains(self.get(self.url, {"assigned": ""}), "ben (switched off)")  # he holds nothing now

    def test_all_rows_acts_only_on_what_the_page_showed(self):
        shown = re.search(r'name="shown" value="(\d+)"', self.get(self.url).content.decode()).group(1)
        ben = Client()
        ben.force_login(self.b)
        more = SimpleUploadedFile("more.csv", b"Name\nCara\nDan\nEve\n")
        self.post(reverse("import", args=[self.type.pk]), {"file": more, "new_region": "UK"}, client=ben)  # after asha's page loaded
        old_page = {"scope": "all", "qs": "", "shown": shown}
        self.post(self.url, {**old_page, "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual(Lead.objects.count(), 5)
        self.assertContains(
            self.get(self.url),
            "The list has changed since you opened this page (it had 2 rows, now 5). Nothing was done. "
            "Press Sync, then try again.",
        )
        self.post(self.url, {**old_page, "status": "cancel"})  # a change is held back like a delete
        self.assertFalse(Lead.objects.exclude(status="").exists())
        self.post(self.url, {**old_page, "shown": "5", "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual(Lead.objects.count(), 0)

    def test_bulk_scope_says_how_many_rows_it_will_hit(self):
        self.assertContains(self.get(self.url), "ALL 2 rows in this filter, on every page")
        one = self.get(self.url, {"q": "kent"})
        self.assertContains(one, '<option value="all">ALL 1 rows in this filter, on every page</option>')
        self.assertContains(one, '<option value="selected">Ticked rows on this page</option>')
        self.assertContains(one, "data-tick-all")
        self.assertContains(one, "> All</label></th>")  # the tick-all box has a visible name

    def test_label_click_on_a_deleted_row_says_so(self):
        gone = self.lead(1).pk
        Lead.objects.filter(pk=gone).delete()
        response = self.post(self.url, {"quick": f"{gone}:closed"})
        self.assertEqual(response["Location"], f"{self.url}?")  # no row to jump to
        self.assertContains(self.get(self.url), "That row no longer exists. Press Sync.")
        self.assertEqual((self.lead(2).status, self.lead(2).changed_at), ("", None))

    def test_regions(self):
        add = reverse("region_add", args=[self.type.pk])
        self.post(add, {"name": "Kent"})
        self.post(add, {"name": "Kent"})  # duplicate is ignored
        region = self.type.regions.get(name="Kent")
        self.lead(1).__class__.objects.filter(number=1).update(region=region)
        delete = reverse("region_delete", args=[self.type.pk, region.pk])
        self.post(delete)  # still in use: kept
        self.assertTrue(self.type.regions.exists())
        wrong_type = reverse("region_delete", args=[ClientType.objects.create(name="Other").pk, region.pk])
        self.assertEqual(self.post(wrong_type).status_code, 404)


class GiveTests(Base):
    def setUp(self):
        super().setUp()
        self.c = User.objects.create_user("cara", password=PASSWORD)
        self.do_import(b"Name\n" + b"".join(b"Person %d\n" % i for i in range(1, 11)))  # rows No. 1 to 10

    def give(self, mode, **boxes):
        return self.post(reverse("allocate", args=[self.type.pk]), {"mode": mode, **boxes})

    def owners(self):
        names = Lead.objects.filter(client_type=self.type).values_list("assigned_to__username", flat=True)
        return "".join((name or "-")[0] for name in names)  # one letter per row, in row order

    def test_split_equally(self):  # "split" is Divide now; tests_divide.py has the full set
        self.give("split", **{f"pick_{self.a.pk}": "on", f"pick_{self.b.pk}": "on"})
        self.assertEqual(self.owners(), "aaaaabbbbb")
        everyone = {f"pick_{u.pk}": "on" for u in (self.a, self.b, self.c)}
        self.give("split", pool="all", **everyone)  # tops up: nobody's block is cut afresh, and pool is ignored
        self.assertEqual(self.owners(), "aaaacbbbcc")
        self.give("split", **{f"pick_{self.c.pk}": "on"})  # unticked people lose their unlabeled rows
        self.assertEqual(self.owners(), "cccccccccc")

    def test_a_number_each_from_top_or_bottom(self):
        self.give("count", **{f"count_{self.a.pk}": 2, f"count_{self.b.pk}": 3})
        self.assertEqual(self.owners(), "aabbb-----")
        self.give("count", start="bottom", **{f"count_{self.c.pk}": 2})
        self.assertEqual(self.owners(), "aabbb---cc")
        self.give("count", **{f"count_{self.a.pk}": 2, f"count_{self.b.pk}": 2})  # 4 asked, 3 free: nothing given
        self.assertEqual(self.owners(), "aabbb---cc")
        self.give("count", **{f"count_{self.a.pk}": 1, f"count_{self.b.pk}": 1, f"count_{self.c.pk}": 1})
        self.assertEqual(self.owners(), "aabbbabccc")

    def test_exact_row_numbers(self):
        a, b = self.a.pk, self.b.pk
        self.give("range", **{f"from_{a}": 1, f"to_{a}": 3, f"from_{b}": 4, f"to_{b}": 6})
        self.assertEqual(self.owners(), "aaabbb----")
        bad = [
            {f"from_{a}": 7, f"to_{a}": 9, f"from_{b}": 9, f"to_{b}": 10},  # overlap
            {f"from_{a}": 7},  # half filled
            {f"from_{a}": 9, f"to_{a}": 7},  # backwards
            {f"from_{a}": "x", f"to_{a}": 8},  # not a number
            {},  # nobody
        ]
        for boxes in bad:
            self.give("range", **boxes)
        self.give("teleport", **{f"pick_{a}": "on"})  # made-up mode
        self.assertEqual(self.owners(), "aaabbb----")
        ben = Client()
        ben.force_login(self.b)
        mine = self.get(self.url, {"assigned": "me"}, client=ben)
        self.assertEqual([lead.number for lead, *_ in mine.context["rows"]], [4, 5, 6])

    def test_pins(self):
        a, b = self.a.pk, self.b.pk
        self.give("range", **{f"from_{b}": 1, f"to_{b}": 3})
        pin = Pin.objects.get()
        self.assertEqual((pin.user, pin.created_by, pin.n_from, pin.n_to, pin.count), (self.b, self.a, 1, 3, 3))
        self.assertTrue(AuditLog.objects.filter(action="leads.give", detail__contains="No. 1-3 (3 rows)").exists())
        ben = Client()
        ben.force_login(self.b)
        ben_home = self.get("/", client=ben)
        self.assertContains(ben_home, "Your pins")
        self.assertContains(ben_home, "<b>3</b> rows are yours here")
        self.assertNotContains(self.get("/"), "Your pins")  # asha gave the rows; she has no pin
        remove = reverse("pin_remove", args=[pin.pk])
        self.assertEqual(self.post(remove).status_code, 404)  # not asha's pin (check 33)
        self.assertTrue(Pin.objects.filter(pk=pin.pk).exists())
        # Rows 1 to 3 move on to asha: ben's pin is finished, asha gets one.
        self.give("range", **{f"from_{a}": 1, f"to_{a}": 3})
        self.assertEqual([p.user for p in Pin.objects.all()], [self.a])
        self.assertEqual(self.post(reverse("pin_remove", args=[Pin.objects.get().pk])).status_code, 302)
        self.assertFalse(Pin.objects.exists())

    def test_a_wider_range_replaces_the_pin_inside_it(self):
        a, b = self.a.pk, self.b.pk
        self.give("range", **{f"from_{a}": 1, f"to_{a}": 3, f"from_{b}": 4, f"to_{b}": 5})
        self.give("range", **{f"from_{a}": 1, f"to_{a}": 6})
        self.assertEqual([(pin.n_from, pin.n_to) for pin in Pin.objects.filter(user=self.a)], [(1, 6)])
        self.assertContains(self.get("/"), "rows are yours here", count=1)  # the home page counts her rows once

    def test_one_persons_pins_never_overlap(self):
        a = self.a.pk

        def pins():
            return [(pin.n_from, pin.n_to, pin.count) for pin in Pin.objects.filter(user=self.a)]

        self.give("range", **{f"from_{a}": 1, f"to_{a}": 5})
        self.give("range", **{f"from_{a}": 2, f"to_{a}": 3})  # inside her older pin
        self.assertEqual(pins(), [(1, 5, 5)])
        self.give("range", **{f"from_{a}": 4, f"to_{a}": 8})  # half over it
        self.assertEqual(pins(), [(1, 8, 8)])
        home = self.get("/")
        self.assertContains(home, "<b>8</b> rows are yours here", count=1)  # each of her rows is counted once
        # The message and the audit log still say what was just given, not what the pin covers now.
        self.assertContains(home, "Gave 5 rows (No. 4 to 8) to asha.")
        self.assertTrue(AuditLog.objects.filter(action="leads.give", detail__contains="No. 4-8 (5 rows)").exists())
        self.give("range", **{f"from_{a}": 10, f"to_{a}": 10})  # touches no older pin: a pin of its own
        self.assertEqual(pins(), [(10, 10, 1), (1, 8, 8)])

    def test_a_pin_that_took_in_older_pins_names_only_its_last_giver(self):
        a, ben = self.a.pk, Client()
        ben.force_login(self.b)
        self.post(reverse("allocate", args=[self.type.pk]), {"mode": "range", f"from_{a}": 1, f"to_{a}": 5}, client=ben)
        self.give("range", **{f"from_{a}": 4, f"to_{a}": 8})  # she takes 5 more herself: one pin, No. 1 to 8
        home = self.get("/")
        self.assertContains(home, '<p class="muted">Last given by asha on ')
        self.assertNotContains(home, "8 given by")  # nobody gave her 8 rows in one go
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "<small>last given by asha, ")

    def test_bulk_give_and_bulk_delete_tidy_the_pins(self):
        a, b = self.a.pk, self.b.pk
        self.give("range", **{f"from_{a}": 1, f"to_{a}": 3, f"from_{b}": 4, f"to_{b}": 6})
        self.post(self.url, {"scope": "all", "qs": f"assigned={b}", "assign": a})  # all of ben's rows go to asha
        self.assertEqual([pin.user for pin in Pin.objects.all()], [self.a])  # ben's pin is gone
        self.post(self.url, {"scope": "all", "qs": "n_to=3", "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual(self.owners(), "aaa----")
        self.assertFalse(Pin.objects.exists())  # the rows of asha's pin (No. 1 to 3) no longer exist


class SyncAndConflictTests(Base):
    """Two people changing the same given-out rows: the later one is stopped and told who and when."""

    def setUp(self):
        super().setUp()
        self.do_import()
        self.ben = Client()
        self.ben.force_login(self.b)
        self.setup_url = reverse("setup", args=[self.type.pk])

    def opened(self, url=None):
        """Load a page as asha and return its 'seen' moment exactly as her browser would send it back:
        the value of the hidden field, read out of the page HTML."""
        page = self.get(url or self.url, None if url else {"assigned": ""})  # assigned= : everyone's rows
        self.assertContains(page, "Sync</a>")
        html = page.content.decode()
        values = re.findall(r'name="seen" value="([^"]*)"', html)
        # Every form that changes rows must carry it: the bulk form (it also sends "qs") and each form
        # that gives rows (they send "mode": four on the set-up page, the Divide button on the lead table), the
        # Delete card of the set-up page (it sends "what") and its import box, which can divide (it sends "nonce").
        forms = ('name="qs"', 'name="mode"', 'name="what"', 'name="nonce"')
        # "+ Label" (to the Labels page) and a file's lock button send "qs" too, but change no row: no "seen".
        others = html.count(f'action="{reverse("labels")}"') + html.count('name="do"')
        self.assertEqual(len(values), sum(html.count(field) for field in forms) - others)
        self.assertEqual(len(set(values)), 1)  # and they all carry the same moment
        return unescape(values[0])

    def quick(self, number, status, seen=None, client=None):
        data = {"quick": f"{self.lead(number).pk}:{status}"}
        return self.post(self.url, {**data, "seen": seen} if seen else data, client=client)

    def test_later_change_is_stopped_and_names_who_and_when(self):
        Lead.objects.update(assigned_to=self.b)  # allocation is on for these rows
        stale = self.opened()
        self.quick(1, "closed", client=self.ben)  # ben changes the row after asha loaded her page
        self.quick(1, "demo", seen=stale)  # asha clicks on her old page
        self.assertEqual(self.lead(1).status, "closed")  # ben's label is kept
        self.assertContains(self.get(self.url), "Conflict: ben changed row No. 1 at ")
        self.assertTrue(AuditLog.objects.filter(action="leads.conflict", actor=self.a).exists())
        self.quick(1, "demo", seen=self.opened())  # after Sync it goes through
        self.assertEqual(self.lead(1).status, "demo")

    def test_refused_label_stays_at_the_top_and_a_saved_one_jumps_to_its_row(self):
        Lead.objects.update(assigned_to=self.b)
        stale = self.opened()
        self.quick(1, "closed", client=self.ben)
        refused = self.quick(1, "demo", seen=stale)
        self.assertNotIn("#", refused["Location"])  # an anchor would scroll the red message out of sight
        saved = self.quick(1, "demo", seen=self.opened())
        self.assertTrue(saved["Location"].endswith(f"#lead-{self.lead(1).pk}"))

    def test_no_conflict_in_an_undivided_list_or_for_your_own_changes(self):
        stale = self.opened()
        self.quick(1, "closed", client=self.ben)  # nothing is given to anyone here: last change wins
        self.quick(1, "demo", seen=stale)
        self.assertEqual(self.lead(1).status, "demo")
        Lead.objects.update(assigned_to=self.a)
        stale = self.opened()
        self.quick(2, "closed")  # asha's own change in another tab
        self.quick(2, "cancel", seen=stale)
        self.assertEqual(self.lead(2).status, "cancel")
        for junk in ("yesterday", "2026-13-45T99:99", "2026-11-27T10:00:00"):  # unusable 'seen' = no check
            self.assertEqual(self.quick(2, "closed", seen=junk).status_code, 302)
        self.assertFalse(AuditLog.objects.filter(action="leads.conflict").exists())

    def test_bulk_change_and_delete_stop_on_conflict(self):
        Lead.objects.update(assigned_to=self.b)
        stale = self.opened()
        self.quick(2, "closed", client=self.ben)
        self.post(self.url, {"scope": "all", "qs": "", "status": "cancel", "seen": stale})
        self.assertEqual([self.lead(1).status, self.lead(2).status], ["", "closed"])  # all or nothing
        self.post(self.url, {"scope": "all", "qs": "", "confirm_delete": "DELETE", "delete": "1", "seen": stale})
        self.assertEqual(Lead.objects.count(), 2)

    def test_giving_rows_stops_on_conflict(self):
        a, b = self.a.pk, self.b.pk
        give = reverse("allocate", args=[self.type.pk])
        # one per form that gives rows (since 2026-12-01 also whole regions), Delete, and the import box (it can divide)
        self.assertContains(self.get(self.setup_url), 'name="seen"', count=6)
        stale = self.opened(self.setup_url)
        self.post(give, {"mode": "range", f"from_{b}": 1, f"to_{b}": 2}, client=self.ben)  # ben takes rows 1-2
        mine = {"mode": "range", f"from_{a}": 1, f"to_{a}": 2}
        self.post(give, {**mine, "seen": stale})  # asha, on her old page, tries to take the same rows
        self.assertEqual({lead.assigned_to for lead in Lead.objects.all()}, {self.b})
        self.assertEqual(Pin.objects.filter(user=self.a).count(), 0)
        self.assertContains(self.get(self.setup_url), "Conflict: ben changed row No. ")
        self.assertTrue(AuditLog.objects.filter(action="leads.conflict", actor=self.a).exists())
        self.post(give, {**mine, "seen": self.opened(self.setup_url)})
        self.assertEqual({lead.assigned_to for lead in Lead.objects.all()}, {self.a})
