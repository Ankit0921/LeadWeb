"""Build 10, repeats (leads/phones.py): every row of a file comes in, a row whose phone number is already in the client
type is marked "Repeat of No. X", and the import message says how many. The phone column is picked by its title at
an import and can be changed on the set-up page; leads added or changed by hand get their key too."""

import re
from html import unescape

from django.conf import settings

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from . import phones
from .models import AuditLog, ClientType, Lead
from .phones import phone_key, pick_column
from .tests import LOGIN, Base, Client

PHONES = b"Name,Hotel,Phone\nAsha,Ritz,+44 1622 000111\nBen,,07911 000222\nCara,,01622 000111\n"


class RepeatTests(Base):
    def setUp(self):
        super().setUp()
        self.first = self.said(self.do_import(PHONES))
        self.type.refresh_from_db()
        self.phone_url = reverse("phone_column", args=[self.type.pk])

    def said(self, response):
        return " ".join(str(m) for m in self.get(response["Location"]).context["messages"])

    def keys(self):
        return dict(Lead.objects.values_list("number", "phone_key"))

    def page(self, number):
        return reverse("lead", args=[self.type.pk, self.lead(number).pk])

    def edit(self, number, **change):
        """Send the Edit details form of a row as a browser would, with some boxes changed."""
        url = reverse("lead_edit", args=[self.type.pk, self.lead(number).pk])
        html = self.get(url).content.decode()
        boxes = {n: unescape(v) for n, v in re.findall(r'<input type="hidden" name="initial-(\w+)"(?: value="([^"]*)")?', html)}
        seen = unescape(re.findall(r'name="seen" value="([^"]*)"', html)[0])
        return self.post(url, {**boxes, **{f"initial-{n}": v for n, v in boxes.items()}, "seen": seen, **change})

    def test_the_key_is_the_last_9_digits_and_the_column_is_picked_by_its_title(self):
        self.assertEqual(phone_key("+44 1622 000111"), "622000111")
        self.assertEqual(phone_key("01622 000111"), phone_key("(0)1622-000111"))
        self.assertEqual((phone_key("1234567"), phone_key("12-34-56"), phone_key(""), phone_key(None)), ("1234567", "", "", ""))
        self.assertEqual(phone_key("९८४१२३४५६७"), "")  # ASCII digits only
        self.assertEqual(pick_column(["Name", "Hotel", "Cancellation", "Contact notes", "Tel."]), 4)  # whole words only
        for title in ("Mobile number", "WhatsApp", "Contact No.", "contact number", "Cell", "Telephone", "PHONE 2"):
            self.assertEqual(pick_column(["Name", title]), 1, title)
        self.assertIsNone(pick_column(["Name", "Email", "Hotel"]))
        self.assertEqual(self.type.phone_column, 2)  # "Phone", not "Hotel"

    def test_every_row_comes_in_and_the_message_says_how_many_repeat(self):
        self.assertEqual(self.keys(), {1: "622000111", 2: "911000222", 3: "622000111"})
        self.assertIn("Imported 3 rows. 1 row has a phone number already in this client type: it is marked “Repeat”.", self.first)
        second = b"Name,Phone\nDan,07911 000222\nGus,0800 123 4567\nHal,08001234567\nFay,\n"  # Hal repeats Gus, same file
        said = self.said(self.do_import(second))
        self.assertIn("Imported 4 rows. 2 rows have a phone number already in this client type: they are marked “Repeat”.", said)
        self.assertEqual(Lead.objects.count(), 7)
        home = self.post(reverse("import_named"), {"name": "solar", "region": "uk", "file": SimpleUploadedFile("x.csv", PHONES)})
        self.assertIn("as Data 3. 3 rows have a phone number already in this client type", self.said(home))
        unique = self.said(self.do_import(b"Name,Phone\nIvy,0777 000 999\n"))
        self.assertIn("Imported 1 rows.", unique)
        self.assertNotIn("Repeat", unique)

    def test_the_table_and_the_lead_page_name_the_older_row(self):
        table = self.get(self.url, {"assigned": ""})
        self.assertContains(table, '<small class="repeat">Repeat of No. 1</small>', count=1)  # Cara; Asha is the first
        cara = self.get(self.page(3))
        self.assertContains(cara, f'<dt>Repeat</dt><dd>Same phone as <a href="{self.page(1)}">No. 1</a></dd>')
        first = self.get(self.page(1))  # the original: its later twin is no "Repeat" of it
        self.assertContains(first, f'<dt>Same phone</dt><dd>Same phone as <a href="{self.page(3)}">No. 3</a></dd>')
        self.assertNotContains(first, "<dt>Repeat</dt>")
        self.assertNotContains(self.get(self.page(2)), "Same phone as")

    def test_the_tags_in_the_number_cell_are_never_cut_off(self):
        # Every td is cut at 26 characters with no ellipsis for a tag; "asha on it" plus "Repeat of No. 1234" is longer.
        css = (settings.BASE_DIR / "leads/static/leads/app.css").read_text()
        exempt = re.search(r"^(td\.[^{]*)\{ max-width: none; overflow: visible; \}", css, re.MULTILINE)[1]
        self.assertIn("td.num", exempt)

    def test_the_set_up_box_changes_the_column_and_marks_every_row_again(self):
        setup = self.get(reverse("setup", args=[self.type.pk]))
        self.assertContains(setup, '<option value="2" selected>Phone</option>')
        self.assertContains(setup, '<option value="1">Hotel</option>')
        said = self.said(self.post(self.phone_url, {"column": "none"}))
        self.assertIn("No phone column: no row is marked “Repeat”.", said)
        self.assertEqual(set(self.keys().values()), {""})
        self.assertEqual(AuditLog.objects.get(action="type.phone_column").detail, f"client type {self.type.pk}: column -1")
        self.do_import(b"Name,Phone\nDan,07911 000222\n")  # "none" was chosen: an import does not pick one again
        self.assertEqual((ClientType.objects.get(pk=self.type.pk).phone_column, self.lead(4).phone_key), (-1, ""))
        self.assertNotContains(self.get(self.url, {"assigned": ""}), "Repeat of")
        said = self.said(self.post(self.phone_url, {"column": "2"}))
        self.assertIn("Phone numbers are now read from “Phone”. 2 rows are marked “Repeat”.", said)
        self.assertEqual(self.keys(), {1: "622000111", 2: "911000222", 3: "622000111", 4: "911000222"})
        self.assertEqual(AuditLog.objects.filter(action="type.phone_column").count(), 2)

    def test_junk_a_locked_list_and_signed_out_change_nothing(self):
        before = self.keys()
        for junk in ("99", "x", "-1", ""):
            self.assertIn("That is not a column of this list", self.said(self.post(self.phone_url, {"column": junk})))
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        self.assertIn("Locked by ben", self.said(self.post(self.phone_url, {"column": "none"})))
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "Phone numbers are in: Phone")
        out = self.post(self.phone_url, {"column": "none"}, client=Client())
        self.assertTrue(out["Location"].startswith(LOGIN))
        self.assertEqual(self.post(reverse("phone_column", args=[self.type.pk + 100]), {"column": "none"}).status_code, 404)
        self.assertEqual((self.keys(), ClientType.objects.get(pk=self.type.pk).phone_column), (before, 2))
        self.assertFalse(AuditLog.objects.filter(action="type.phone_column").exists())

    def test_a_later_import_picks_the_column_and_marks_the_older_rows_too(self):
        # A client type from before build 10: no phone column decided, no keys on its rows.
        ClientType.objects.filter(pk=self.type.pk).update(phone_column=None)
        Lead.objects.update(phone_key="")
        said = self.said(self.do_import(b"Name,Phone\nZed,01622 000111\n"))
        self.assertIn("Imported 1 rows. 1 row has a phone number already", said)  # Zed repeats Asha, an older row
        self.assertEqual(self.keys(), {1: "622000111", 2: "911000222", 3: "622000111", 4: "622000111"})
        self.assertContains(self.get(self.url, {"assigned": ""}), "Repeat of No. 1", count=2)  # Cara again, and Zed

    def test_a_lead_added_or_changed_by_hand_gets_its_key(self):
        uk = self.type.regions.get()
        added = self.post(reverse("lead_add", args=[self.type.pk]), {"c0": "Ivy", "c2": "+44 (0)1622 000111", "region": uk.pk})
        self.assertEqual(added.status_code, 302)
        self.assertEqual(self.lead(4).phone_key, "622000111")
        self.assertContains(self.get(self.url, {"assigned": ""}), "Repeat of No. 1", count=2)
        self.assertEqual(self.edit(2, c2="0161 496 0000").status_code, 302)
        self.assertEqual(self.lead(2).phone_key, "614960000")
        self.edit(2, c1="Savoy")  # another box: the key stays
        self.assertEqual(self.lead(2).phone_key, "614960000")
        self.edit(4, c2="")
        self.assertEqual(self.lead(4).phone_key, "")

    def test_the_repeat_count_uses_its_own_index(self):
        # Without it SQLite walks every lower-numbered row for each row: minutes for a big file, all under the write lock.
        Lead.objects.bulk_create(
            Lead(client_type=self.type, number=n, phone_key=f"{n % 900:09d}", region=self.type.regions.get()) for n in range(4, 3000)
        )
        plan = phones._repeats(self.type.leads.all(), self.type).explain()
        self.assertIn("lead_phone_repeat", plan)
        self.assertIn("phone_key=? AND number<?", plan)

    def test_a_later_file_with_another_phone_title_is_still_checked(self):
        said = self.said(self.do_import(b"Name,Phone Number\nDan,+44 1622 000111\nEd,\n"))  # a new column, not "Phone"
        self.assertIn("Imported 2 rows. 1 row has a phone number already in this client type: it is marked “Repeat”.", said)
        self.assertEqual(self.lead(4).phone_key, "622000111")
        self.assertContains(self.get(self.url, {"assigned": ""}), "Repeat of No. 1", count=2)
        at = ClientType.objects.get(pk=self.type.pk).columns.index("Phone Number")
        self.said(self.post(self.phone_url, {"column": str(at)}))  # the other title chosen: the first file's rows keep their keys
        self.assertEqual(self.keys(), {1: "622000111", 2: "911000222", 3: "622000111", 4: "622000111", 5: ""})
        quiet = self.said(self.do_import(b"Name,Town\nFay,Leeds\n"))  # no phone anywhere: said, not silent
        self.assertIn("No phone numbers were found in these rows, so they were not checked for repeats.", quiet)
        self.said(self.post(self.phone_url, {"column": "none"}))  # "No phone column" chosen: nothing to say
        self.assertNotIn("phone", self.said(self.do_import(b"Name,Town\nGil,Leeds\n")).lower())
