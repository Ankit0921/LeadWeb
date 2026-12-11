"""Build 12 (owner's answers of 2026-12-11): one label row above the lead table with "+ Label"; under it the region
tabs and the chosen region's file tabs, with a file's rows numbered 1 to N; and the lock of one file."""

import datetime
from unittest import mock

from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import locks
from .models import Activity, AuditLog, ClientType, FollowUp, Label, Lead, Pin, Sheet
from .tests import LOGIN, Base


class FileBase(Base):
    def setUp(self):
        super().setUp()
        self.do_import(b"Name\nA1\nA2\n", new_region="Kent")  # No. 1-2: Kent · Data 1
        self.do_import(b"Name\nB1\nB2\nB3\n", new_region="Kent")  # No. 3-5: Kent · Data 2
        self.do_import(b"Name\nC1\nC2\n", new_region="Leeds")  # No. 6-7: Leeds · Data 1
        self.kent, self.leeds = (self.type.regions.get(name=name) for name in ("Kent", "Leeds"))
        self.d1, self.d2 = self.kent.sheets.all()
        self.ben = Client()
        self.ben.force_login(self.b)

    def table(self, client=None, **query):
        return self.get(self.url, {"assigned": "", **query}, client)

    def said(self, client=None):
        """The messages the next page shows, as one text."""
        return " ".join(str(message) for message in self.table(client).context["messages"])

    def lock(self, sheet, do="lock", client=None, qs=""):
        return self.post(reverse("file_lock", args=[self.type.pk, sheet.pk]), {"do": do, "qs": qs}, client)

    def numbers(self, page):
        return [lead.number for lead, *_ in page.context["rows"]]


class LabelRowTests(FileBase):
    def test_one_row_with_all_unlabeled_all_labeled_and_each_label_counted_without_the_label_filter(self):
        Lead.objects.filter(number__in=[1, 3, 6]).update(status="demo")
        Lead.objects.filter(number=4).update(status="closed")
        dot = '<i class="dot c-{}" aria-hidden="true"></i>'
        page = self.table(status="demo")  # the Label box chose Demo on the All tab
        self.assertNotContains(page, 'class="chips"')
        self.assertContains(page, '<nav class="tabs"', count=1)
        self.assertEqual(self.numbers(page), [1, 3, 6])  # the Label box still filters
        for tab in ("All <span>7</span>", "Unlabeled <span>3</span>", "All labeled <span>4</span>",
                    f'{dot.format("green")}Closed <span>1</span>', f'{dot.format("red")}Cancel <span>0</span>'):
            self.assertContains(page, f"{tab}</a>")
        self.assertContains(page, f'class="on" aria-current="page">{dot.format("blue")}Demo <span>3</span></a>', count=1)
        self.assertContains(page, 'aria-current="page"', count=2)  # Demo, and Demo in the left menu's Labeled fold
        self.assertContains(page, f'href="?assigned=&amp;status=closed&amp;tab=labeled">{dot.format("green")}Closed')
        self.assertContains(page, 'href="?assigned=&amp;tab=unlabeled">Unlabeled')  # the label filter goes, the rest stays

        on = {"unlabeled": "Unlabeled <span>3</span>", "labeled": "All labeled <span>4</span>", "all": "All <span>7</span>"}
        for tab, words in on.items():
            self.assertContains(self.table(tab=tab), f'class="on" aria-current="page">{words}</a>')
        kent = self.table(region=self.kent.pk, tab="labeled")  # other filters count: Kent has 5 rows, 3 labeled
        self.assertContains(kent, "All <span>5</span>")
        self.assertContains(kent, f'{dot.format("blue")}Demo <span>2</span></a>')

    def test_plus_label_adds_a_label_and_comes_back_to_the_same_table(self):
        page = self.table(q="a", region=self.kent.pk)
        self.assertContains(page, '<details class="add-label" id="add-label">')
        self.assertContains(page, f'<input type="hidden" name="back" value="{self.type.pk}">')
        self.assertContains(page, f'<input type="hidden" name="qs" value="assigned=&amp;q=a&amp;region={self.kent.pk}">')
        self.assertContains(page, f'<a href="{reverse("labels")}">Rename, recolour or remove labels →</a>')
        self.assertContains(page, 'name="new-colour" value="blue" required id="id_new-colour_0" checked>')
        reply = self.post(reverse("labels"), {
            "new-name": " Follow  up", "new-colour": "teal", "back": str(self.type.pk), "qs": f"q=a&region={self.kent.pk}"
        })
        self.assertEqual(reply["Location"], f"{self.url}?q=a&region={self.kent.pk}")
        self.assertEqual(Label.objects.get(name="Follow up").colour, "teal")
        self.assertTrue(AuditLog.objects.filter(action="label.add").exists())
        self.assertContains(self.get(reply["Location"]), "Added the label “Follow up”.")
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now())
        self.assertContains(self.table(), 'id="add-label"')  # labels are for every list: a locked one too

    def test_a_refused_label_comes_back_to_the_table_with_the_reason(self):
        back = {"back": str(self.type.pk), "qs": "tab=labeled"}
        for name, reason in [("", "Type a name for the label."), (" DEMO", "There is already a label with this name."),
                             ("Unlabeled", "already a word on the lead pages")]:
            reply = self.post(reverse("labels"), {"new-name": name, "new-colour": "red", **back})
            self.assertEqual(reply["Location"], f"{self.url}?tab=labeled")
            self.assertIn(f"The label was not added. ", self.said())
        self.assertEqual(Label.objects.count(), 3)
        reply = self.post(reverse("labels"), {"new-name": "", "new-colour": "red", **back})
        self.assertContains(self.get(reply["Location"]), "Type a name for the label.")
        Label.objects.bulk_create(Label(name=f"Extra {n}") for n in range(17))  # 20 labels
        reply = self.post(reverse("labels"), {"new-name": "One more", "new-colour": "red", **back})
        self.assertEqual(reply["Location"], f"{self.url}?tab=labeled")
        self.assertContains(self.get(reply["Location"]), "There are 20 labels already.")
        self.assertFalse(Label.objects.filter(name="One more").exists())

    def test_without_back_the_labels_page_is_as_before_and_back_cannot_leave_this_site(self):
        self.assertRedirects(self.post(reverse("labels"), {"new-name": "Hot", "new-colour": "red"}), reverse("labels"),
                             fetch_redirect_response=False)
        refused = self.post(reverse("labels"), {"new-name": "", "new-colour": "red"})
        self.assertEqual(refused.status_code, 200)  # the page itself, with the reason beside the box
        self.assertContains(refused, "Type a name for the label.")
        for at, junk in enumerate(("https://evil.example", "//evil.example", "1/../../x", "-1", "9" * 20, "")):
            reply = self.post(reverse("labels"), {"new-name": f"Junk {at}", "new-colour": "red", "back": junk})
            self.assertEqual(reply["Location"], reverse("labels"), junk)
        reply = self.post(reverse("labels"), {"new-name": "Far", "new-colour": "red", "back": str(self.type.pk),
                                              "qs": "//evil.example/?next=https://evil.example"})
        self.assertTrue(reply["Location"].startswith(f"{self.url}?"), reply["Location"])  # X03: a fixed path first


class FileTabTests(FileBase):
    def test_region_tabs_count_in_the_other_filters_and_files_show_only_under_their_region(self):
        page = self.table()
        self.assertContains(page, f'href="?assigned=&amp;region={self.kent.pk}">Kent <span>5</span></a>')
        self.assertContains(page, "Leeds <span>2</span></a>")
        self.assertNotContains(page, "All Kent")  # no region chosen: no file tabs
        Lead.objects.filter(number__in=[1, 6]).update(status="demo")
        self.assertContains(self.table(tab="labeled"), "Kent <span>1</span></a>")  # the other filters count

        kent = self.table(region=self.kent.pk)
        self.assertContains(kent, f'class="on" aria-current="page">Kent <span>5</span></a>')
        self.assertContains(kent, "Leeds <span>2</span></a>")  # the region filter does not count for the regions
        self.assertContains(kent, f'class="on" aria-current="page">All Kent <span>5</span></a>')
        self.assertContains(kent, f'href="?assigned=&amp;region={self.kent.pk}&amp;sheet={self.d1.pk}">Data 1 <span>2</span>')
        self.assertContains(kent, "Data 2 <span>3</span></a>")
        self.assertNotContains(kent, f"sheet={self.leeds.sheets.get().pk}")  # never a file of another region

        hand = Lead.objects.create(client_type=self.type, number=8, region=self.kent)  # added by hand: no file
        only_file = self.table(sheet=self.d2.pk)  # a file chosen alone: its region counts as chosen
        self.assertContains(only_file, f'class="on" aria-current="page">Kent <span>6</span></a>')
        self.assertContains(only_file, "All Kent <span>6</span></a>")
        self.assertContains(only_file, f'class="on" aria-current="page">Data 2 <span>3</span></a>')
        self.assertContains(only_file, "<h1>Solar <small>Kent · Data 2</small></h1>")
        self.assertIn(hand.number, self.numbers(self.table(region=self.kent.pk)))

    def test_a_files_rows_are_numbered_1_to_n_over_the_whole_file_and_no_stays_beside(self):
        page = self.table(region=self.kent.pk, sheet=self.d2.pk)
        self.assertContains(page, "<th>Row</th>")
        self.assertEqual([(lead.number, place) for lead, *_, place in page.context["rows"]], [(3, 1), (4, 2), (5, 3)])
        self.assertContains(page, f'title="Open No. 4">2</a> <small>No. 4</small>')
        self.assertContains(page, 'aria-label="No. 4">')  # the row's tick box names the No., not its place in the file
        Lead.objects.filter(number__in=[4, 5]).update(status="demo")
        labeled = self.table(region=self.kent.pk, sheet=self.d2.pk, tab="labeled")  # counted over the whole file
        self.assertEqual([(lead.number, place) for lead, *_, place in labeled.context["rows"]], [(4, 2), (5, 3)])
        self.lead(4).delete()  # a deleted row moves the later ones up; No. never changes
        after = self.table(region=self.kent.pk, sheet=self.d2.pk)
        self.assertEqual([(lead.number, place) for lead, *_, place in after.context["rows"]], [(3, 1), (5, 2)])
        plain = self.table(region=self.kent.pk)  # no file open: the table as before
        self.assertContains(plain, "<th>No.</th>")
        self.assertContains(plain, 'title="Open No. 3">3</a> <small class="on-it"')

    def test_the_rows_in_the_file_take_one_query_however_many_rows(self):
        def queries(sheet):
            with CaptureQueriesContext(connection) as seen:
                self.table(region=sheet.region_id, sheet=sheet.pk)
            return len(seen)

        self.do_import(b"Name\n" + b"".join(b"D%d\n" % n for n in range(20)), new_region="Kent")
        self.assertEqual(queries(self.d1), queries(Sheet.objects.get(region=self.kent, number=3)))


class FileLockTests(FileBase):
    def test_any_account_locks_and_unlocks_a_file_audited_and_shown_on_the_tab_the_table_and_the_lead(self):
        qs = f"region={self.kent.pk}&sheet={self.d1.pk}&assigned="
        open_file = self.table(region=self.kent.pk, sheet=self.d1.pk)
        self.assertContains(open_file, '<button name="do" value="lock" class="button ghost">🔒 Lock Data 1</button>')
        reply = self.lock(self.d1, qs=qs)
        self.assertEqual(reply["Location"], f"{self.url}?{qs}")
        sheet = Sheet.objects.get(pk=self.d1.pk)
        self.assertEqual(sheet.locked_by, self.a)
        when = f"{timezone.localtime(sheet.locked_at):%d %b %Y, %H:%M}"
        line = f"Kent · Data 1 locked by asha on {when} Nepal time."
        page = self.get(reply["Location"])
        self.assertContains(page, "Locked Kent · Data 1. Its rows cannot be changed until it is unlocked.")
        self.assertContains(page, f'<p class="flash locked">🔒 {line} Its rows cannot be changed;')  # on top
        self.assertContains(page, f"🔒 Data 1 <span>2</span></a>")  # its tab
        self.assertContains(page, '<button name="do" value="unlock" class="button ghost">Unlock Data 1</button>')
        lead = self.get(reverse("lead", args=[self.type.pk, self.lead(1).pk]))
        self.assertContains(lead, f"🔒 {line} Its rows cannot be changed;")
        self.assertNotContains(lead, "data-here")  # no Log form, so no "on it" beat
        self.assertNotContains(lead, "Edit details</a>")
        self.assertContains(self.get(reverse("lead_edit", args=[self.type.pk, self.lead(1).pk])), f"🔒 {line}")

        self.lock(self.d1, client=self.ben)  # a second press, or an old page: nothing changes
        self.assertIn("Kent · Data 1 was locked already. Nothing changed.", self.said(self.ben))
        self.assertEqual(Sheet.objects.get(pk=self.d1.pk).locked_by, self.a)
        self.lock(self.d1, "unlock", client=self.ben)  # any account unlocks it
        self.assertIsNone(Sheet.objects.get(pk=self.d1.pk).locked_at)
        self.assertIn("Unlocked Kent · Data 1. Its rows can be changed again.", self.said(self.ben))
        self.lock(self.d1, "unlock")
        self.assertIn("was not locked already", self.said())
        detail = f"client type {self.type.pk}: region {self.kent.pk} (Kent), sheet {self.d1.pk} (Data 1)"
        self.assertEqual(list(AuditLog.objects.filter(action__startswith="sheet.").order_by("id").values_list("action", "actor", "detail")),
                         [("sheet.lock", self.a.pk, detail), ("sheet.unlock", self.b.pk, detail)])

    def test_post_only_signed_in_this_client_types_file_and_not_on_a_locked_client_type(self):
        url = reverse("file_lock", args=[self.type.pk, self.d1.pk])
        self.assertEqual(self.get(url).status_code, 405)
        self.assertTrue(self.post(url, {"do": "lock"}, Client())["Location"].startswith(LOGIN))
        wind = ClientType.objects.create(name="Wind")
        self.assertEqual(self.post(reverse("file_lock", args=[wind.pk, self.d1.pk]), {"do": "lock"}).status_code, 404)
        self.assertEqual(self.post(url, {"do": "flip"}).status_code, 400)
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        self.assertRedirects(self.post(url, {"do": "lock"}), self.url, fetch_redirect_response=False)
        self.assertIn("Locked by ben", self.said())
        self.assertNotContains(self.table(region=self.kent.pk, sheet=self.d1.pk), 'name="do"')
        self.assertFalse(Sheet.objects.filter(locked_at__isnull=False).exists())

    def test_every_change_of_one_row_of_a_locked_file_is_refused_for_everyone(self):
        self.lock(self.d1)
        one, page = self.lead(1), reverse("lead", args=[self.type.pk, self.lead(1).pk])
        fu = FollowUp.objects.create(lead=one, user=self.b, due=timezone.localdate(), what="Ring")
        before = list(Lead.objects.order_by("pk").values_list("status", "data", "region", "assigned_to", "changed_at"))
        refused = "Kent · Data 1 locked by asha on"
        presses = [
            (self.url, {"quick": f"{one.pk}:demo"}),  # the lead table's label box
            (page, {"kind": "call", "text": "Spoke to them"}),  # Log what happened
            (page, {"kind": "call", "no_answer": "1"}),  # No answer
            (reverse("lead_edit", args=[self.type.pk, one.pk]), {"c0": "Changed", "region": str(self.kent.pk)}),
            (reverse("lead_take", args=[self.type.pk, one.pk]), {}),  # Take over
            (reverse("followup_done", args=[self.type.pk, one.pk, fu.pk]), {"back": "home"}),
            (reverse("followup_remove", args=[self.type.pk, one.pk, fu.pk]), {"back": "home"}),
            (reverse("board_move", args=[self.type.pk]), {"lead": one.pk, "status": "demo"}),
        ]
        for url, data in presses:
            reply = self.post(url, data, self.ben)  # Log and Edit draw their page again, with what was typed
            self.assertIn(refused, reply.content.decode() if reply.status_code == 200 else self.said(self.ben), url)
        after = list(Lead.objects.order_by("pk").values_list("status", "data", "region", "assigned_to", "changed_at"))
        self.assertEqual(after, before)
        self.assertEqual((Activity.objects.count(), FollowUp.objects.get(pk=fu.pk).done_at), (0, None))
        self.assertFalse(AuditLog.objects.filter(action__in=["lead.take", "lead.log", "board.move"]).exists())
        table = self.table(self.ben)
        self.assertContains(table, 'aria-label="Label of No. 1" disabled>')
        self.assertContains(table, 'aria-label="Label of No. 3">')  # Data 2 is not locked
        board = self.get(reverse("board", args=[self.type.pk]), client=self.ben)
        self.assertContains(board, "🔒 Kent · Data 1 is locked", count=2)
        self.assertNotContains(board, 'aria-label="Move No. 1 to"')
        self.assertContains(board, 'aria-label="Move No. 3 to"')

    def test_a_change_or_delete_of_many_rows_skips_the_rows_of_locked_files_and_says_how_many(self):
        self.lock(self.d1)
        self.post(self.url, {"scope": "all", "status": "demo", "bulk": "1", "qs": "assigned=", "shown": "7"}, self.ben)
        self.assertIn("Changed 5 rows. 2 rows of locked files were left as they are.", self.said(self.ben))
        self.assertEqual(list(Lead.objects.filter(status="demo").values_list("number", flat=True)), [3, 4, 5, 6, 7])
        ticked = [self.lead(n).pk for n in (1, 3)]
        self.post(self.url, {"scope": "selected", "ids": ticked, "assign": str(self.b.pk), "bulk": "1", "qs": "assigned="})
        self.assertIn("Changed 1 rows. 1 row of a locked file was left as it is.", self.said())
        self.post(self.url, {"scope": "selected", "ids": ticked[:1], "status": "closed", "bulk": "1", "qs": "assigned="})
        self.assertIn("Nothing changed. 1 row of a locked file was left as it is.", self.said())
        self.post(self.url, {"scope": "all", "confirm_delete": "DELETE", "delete": "1", "qs": "assigned=", "shown": "7"})
        self.assertIn("Deleted 5 rows. 2 rows of locked files were left as they are.", self.said())
        self.assertEqual(list(Lead.objects.values_list("number", "status", "assigned_to")), [(1, "", None), (2, "", None)])
        self.post(self.url, {"scope": "all", "status": "demo", "bulk": "1", "qs": "assigned=", "shown": "2"})
        self.assertIn("Nothing changed. 2 rows of locked files were left as they are.", self.said())

    def test_divide_and_every_way_to_give_rows_leave_locked_rows_with_their_holder(self):
        allocate = reverse("allocate", args=[self.type.pk])
        Lead.objects.filter(number=2).update(assigned_to=self.b)  # ben holds a row of the file before it is locked
        self.lock(self.d1)
        self.post(allocate, {"mode": "split", f"pick_{self.a.pk}": "on", f"pick_{self.b.pk}": "on"})
        self.assertIn("Unlabeled rows now: asha 3, ben 2. Each person's list opens on their own rows. 2 rows of locked "
                      "files were left as they are.", self.said())  # the shares: ben's locked row is counted apart
        holders = lambda: list(Lead.objects.values_list("assigned_to", flat=True))  # noqa: E731
        self.assertEqual(holders()[:2], [None, self.b.pk])
        self.assertEqual(sorted(holders()[2:]), [self.a.pk] * 3 + [self.b.pk] * 2)

        self.post(allocate, {"mode": "range", f"from_{self.a.pk}": 1, f"to_{self.a.pk}": 7})
        self.assertIn("2 rows of locked files were left as they are.", self.said())
        self.assertEqual(holders(), [None, self.b.pk] + [self.a.pk] * 5)
        self.post(allocate, {"mode": "region", f"whole_{self.kent.pk}": str(self.b.pk)})
        self.assertEqual(holders(), [None, self.b.pk, self.b.pk, self.b.pk, self.b.pk, self.a.pk, self.a.pk])
        self.post(allocate, {"mode": "count", f"count_{self.a.pk}": 2, "pool": "all"})  # from the top: No. 3 and 4
        self.assertEqual(holders()[:4], [None, self.b.pk, self.a.pk, self.a.pk])
        self.post(allocate, {"mode": "range", f"from_{self.a.pk}": 1, f"to_{self.a.pk}": 2})
        self.assertIn("There were no rows to give. 2 rows of locked files were left as they are.", self.said())

        Lead.objects.exclude(sheet=self.d1).update(status="demo")  # only the locked file's rows are unlabeled
        self.post(allocate, {"mode": "split", f"pick_{self.a.pk}": "on"})
        self.assertIn("Every unlabeled row in this list is in a locked file, so there is nothing to divide.", self.said())
        self.assertEqual(holders()[:2], [None, self.b.pk])
        self.assertTrue(Pin.objects.exists())

    def test_deleting_a_region_or_the_client_type_that_holds_a_locked_file_is_refused(self):
        self.lock(self.d2)
        delete = reverse("type_delete", args=[self.type.pk])
        for what in ("all", str(self.kent.pk)):
            self.post(delete, {"what": what, "name": "Solar"})
            self.assertIn("Kent · Data 2 is locked. Unlock it first. Nothing was deleted.", self.said())
        self.assertEqual(Lead.objects.count(), 7)
        self.post(delete, {"what": str(self.leeds.pk), "name": "Solar"})  # a region without a locked file goes
        self.assertEqual(Lead.objects.count(), 5)
        york = self.type.regions.create(name="York")
        Sheet.objects.create(region=york, number=1, locked_at=timezone.now())  # a locked file with no rows left
        self.post(reverse("region_delete", args=[self.type.pk, york.pk]))
        self.assertTrue(self.type.regions.filter(name="York").exists())
        self.assertIn("York · Data 1 is locked.", self.said())

    def test_looking_copying_downloading_importing_and_adding_by_hand_still_work(self):
        self.lock(self.d1)
        copied = self.post(reverse("copy", args=[self.type.pk]), {"scope": "all", "titles": "on", "qs": "assigned="})
        self.assertEqual(copied.context["text"].split("\n"), ["Name", "A1", "A2", "B1", "B2", "B3", "C1", "C2"])
        download = self.post(reverse("download", args=[self.type.pk]), {"scope": "all", "qs": "assigned="})
        self.assertEqual(download.status_code, 200)
        self.do_import(b"Name\nE1\n", region=self.kent.pk)
        self.assertEqual(Sheet.objects.get(region=self.kent, number=3).leads.count(), 1)
        self.post(reverse("lead_add", args=[self.type.pk]), {"c0": "By hand", "region": str(self.kent.pk)})
        self.assertTrue(Lead.objects.filter(data__Name="By hand", sheet=None).exists())
        self.assertEqual(self.get(reverse("lead", args=[self.type.pk, self.lead(1).pk])).status_code, 200)

    def test_the_file_lock_is_looked_at_inside_the_transaction_that_makes_the_change(self):
        """A change that waited its turn at the database must see a file lock put on while it waited: every look at
        the file locks runs one transaction deeper than the request (refuse_changes_when_locked's, which takes the
        write lock first), as for the lock of a client type."""
        depths = []

        def spy(real):
            def look(*args, **kwargs):
                depths.append(len(connection.savepoint_ids))
                return real(*args, **kwargs)
            return look

        self.lock(self.d1)
        outside = len(connection.savepoint_ids)
        with mock.patch.object(locks, "file_refusal", spy(locks.file_refusal)), \
                mock.patch.object(locks, "skip_locked", spy(locks.skip_locked)):
            self.post(self.url, {"quick": f"{self.lead(1).pk}:demo"})  # the table's label box
            self.post(self.url, {"scope": "all", "status": "demo", "bulk": "1", "qs": "assigned=", "shown": "7"})
            self.post(reverse("lead", args=[self.type.pk, self.lead(1).pk]), {"kind": "call", "text": "x"})
        self.assertEqual(len(depths), 3)
        self.assertTrue(all(depth > outside for depth in depths), (outside, depths))
        self.assertEqual(Lead.objects.filter(sheet=self.d1).exclude(status="").count(), 0)
