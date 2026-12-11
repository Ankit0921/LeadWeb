"""Import, copy and download tests."""

import datetime
import io
import re
import zipfile
from unittest import mock

from django.core.files.uploadedfile import InMemoryUploadedFile, SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from openpyxl import Workbook

from . import importer
from .models import AuditLog, ClientType, Lead
from .services import safe_cell
from .tests import CSV, Base


def workbook(rows):
    book, out = Workbook(), io.BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(out)
    return out.getvalue()


def with_sheet_change(xlsx, pattern, replacement):
    """The same .xlsx, with one place in the XML of its first sheet rewritten."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(xlsx)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.infolist():
            data = old.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                data, swapped = re.subn(pattern, replacement, data)
                assert swapped == 1, "the test workbook has nothing to rewrite there"
            new.writestr(item, data)
    return out.getvalue()


def with_size_tag(xlsx, size):
    """The same .xlsx, with the tag inside it that claims the sheet's size rewritten to `size`."""
    return with_sheet_change(xlsx, rb'<dimension ref="[^"]*"', b'<dimension ref="%s"' % size.encode())


class ImportTests(Base):
    def test_csv_keeps_every_column_and_row(self):
        self.assertRedirects(self.do_import(), self.url, fetch_redirect_response=False)
        self.type.refresh_from_db()
        self.assertEqual(self.type.columns, ["Name", "Location", "Number", "Website"])
        self.assertEqual(self.lead(1).data, {
            "Name": "Asha", "Location": "Kent", "Number": "07911 123456", "Website": "https://example.com",
        })
        self.do_import(b"Name,Email\nCara,cara@example.com\n")  # a later file with a new column
        self.type.refresh_from_db()
        self.assertEqual(self.type.columns[-1], "Email")
        self.assertEqual(self.lead(3).data["Email"], "cara@example.com")
        self.assertTrue(AuditLog.objects.filter(action="leads.import", actor=self.a).exists())

    def test_file_box_takes_a_drop_or_a_click(self):
        page = self.get(reverse("setup", args=[self.type.pk]))
        self.assertContains(page, '<label class="drop" data-max-mb="50">')
        # The input lies unseen over the whole box. "required" is what the page's style reads to say a file is in it.
        self.assertContains(page, '<input type="file" name="file" accept=".csv,.xlsx" required id="id_file">', html=True)

    def test_semicolons_and_windows_encoding(self):
        self.do_import("Name;Town\nZoë;Köln\n".encode("cp1252"))
        self.assertEqual(self.lead(1).data, {"Name": "Zoë", "Town": "Köln"})

    def test_untitled_duplicate_and_extra_columns(self):
        self.do_import(b"Name,,Name\nA,B,C,D\n")
        self.assertEqual(self.lead(1).data, {"Name": "A", "Column 2": "B", "Name (2)": "C", "Column 4": "D"})

    def test_excel(self):
        book, out = Workbook(), io.BytesIO()
        book.active.append(["Name", "Phone", "Since"])
        book.active.append(["Asha", 447911123456, datetime.datetime(2026, 1, 5)])
        book.save(out)
        self.do_import(out.getvalue(), "leads.xlsx")
        self.assertEqual(self.lead(1).data, {"Name": "Asha", "Phone": "447911123456", "Since": "2026-01-05"})

    def test_excel_with_a_wrong_size_tag_keeps_every_row_and_column(self):
        book = workbook([["Name", "Phone", "City"], ["Asha", 1, "Kent"], ["Ben", 2, "Leeds"], ["Cara", 3, "York"]])
        for size in ("A1", "A1:B2"):  # what the file claims; it really holds A1:C4
            Lead.objects.all().delete()
            self.do_import(with_size_tag(book, size), "leads.xlsx")
            self.assertEqual([lead.data.get("City") for lead in Lead.objects.all()], ["Kent", "Leeds", "York"], size)
        self.type.refresh_from_db()
        self.assertEqual(self.type.columns, ["Name", "Phone", "City"])

    def test_excel_with_a_row_numbered_beyond_excels_last_row_is_refused(self):
        # The reader makes one empty row for every row number a file skips. With no stop, a damaged file that
        # jumps to row 4,000,000,000,000 would keep the import, and the database write lock, busy for good.
        book = workbook([["Name"], ["Asha"], ["Ben"]])
        self.do_import(with_sheet_change(book, rb'<row r="3"', b'<row r="1048577"'), "leads.xlsx")
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "beyond the last row Excel can have")
        self.assertEqual(Lead.objects.count(), 0)  # refused whole: Asha's row did not stay either
        self.do_import(with_sheet_change(book, rb'<row r="3"', b'<row r="1048576"'), "leads.xlsx")
        self.assertEqual([lead.data["Name"] for lead in Lead.objects.all()], ["Asha", "Ben"])  # Excel's real last row

    def test_excel_cell_that_is_far_too_long_is_refused_like_a_csv_one(self):
        # openpyxl cuts a long text when it writes a file, so the long cell is put into the sheet's XML by hand.
        book = with_sheet_change(workbook([["Name"], ["Asha"]]), rb"<t>Asha</t>", b"<t>%s</t>" % (b"x" * 200_000))
        self.do_import(book, "leads.xlsx")
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "a cell with more than 131,072 characters")
        self.assertEqual(Lead.objects.count(), 0)

    def test_a_big_upload_is_never_written_to_a_temporary_file(self):
        big = b"Name\n" + (b"x" * 1023 + b"\n") * 3000  # about 3 MB: over the size at which Django writes one
        with mock.patch.object(importer, "run", return_value=(3000, 1, None)) as run:
            self.do_import(big)
        self.assertIsInstance(run.call_args.args[0], InMemoryUploadedFile)  # a lead file leaves no copy on disk

    def test_too_many_titles_are_refused_before_any_work(self):
        with mock.patch.object(importer, "_add_title") as add_title:
            self.do_import(b",".join([b"a"] * 1600) + b"\nx\n")
        add_title.assert_not_called()  # telling 1,600 equal titles apart is what used to take minutes
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "at most 200 columns")
        self.assertEqual(Lead.objects.count(), 0)

    def test_row_numbers_are_never_used_twice(self):
        self.do_import(b"Name\nA\nB\nC\nD\n")
        Lead.objects.filter(number__gte=3).delete()
        self.do_import(b"Name\nE\nF\n")
        self.assertEqual([lead.number for lead in Lead.objects.all()], [1, 2, 5, 6])
        with self.settings(IMPORT_MAX_ROWS=1):
            self.do_import(b"Name\nG\nH\n")  # refused
        self.type.refresh_from_db()
        self.assertEqual(self.type.last_number, 6)  # a refused import uses up no numbers

    def test_one_import_form_cannot_be_sent_twice(self):
        setup = self.get(reverse("setup", args=[self.type.pk]))
        nonce = setup.context["nonce"]
        self.assertContains(setup, f'name="nonce" value="{nonce}"')
        self.do_import(nonce=nonce)
        self.assertRedirects(self.do_import(nonce=nonce), self.url, fetch_redirect_response=False)
        self.assertEqual(Lead.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="leads.import").count(), 1)
        self.assertContains(self.get(self.url), "was not imported a second time")

    def test_second_press_on_a_file_that_is_then_refused_says_what_to_do(self):
        first, second = Client(), []  # the browser drops the answer to the first press when the button is pressed again
        first.force_login(self.a)

        def refused_after_the_second_press(*args, **kwargs):
            second.append(self.do_import(nonce="same-page"))  # arrives while the first press is still being read
            raise importer.BadFile("This file has more than 200,000 rows. Split it and import the parts.")

        upload = {"file": SimpleUploadedFile("leads.csv", CSV), "nonce": "same-page", "new_region": "UK"}
        with mock.patch.object(importer, "run", side_effect=refused_after_the_second_press):
            self.post(reverse("import", args=[self.type.pk]), upload, client=first)
        page = self.get(second[0]["Location"])  # all the person ever sees
        self.assertContains(page, "If the rows are not there, the file was refused: import it again")
        self.assertNotContains(page, "to see the rows")  # no promise of rows that never come
        self.do_import(nonce="same-page")  # and the page it points to can send a file again
        self.assertEqual(Lead.objects.count(), 2)

    def test_failed_import_leaves_the_form_free_for_another_try(self):
        self.do_import(b"Name\n", nonce="same-page")  # titles only: refused
        crash = mock.patch.object(importer, "run", side_effect=RuntimeError)
        # assertLogs also keeps this made-up server error out of the real log file.
        with crash, self.assertRaises(RuntimeError), self.assertLogs("django.request", "ERROR"):
            self.do_import(nonce="same-page")  # a crash: nothing came in either
        self.assertEqual(Lead.objects.count(), 0)
        self.do_import(nonce="same-page")
        self.assertEqual(Lead.objects.count(), 2)

    def test_bad_files_import_nothing(self):  # checks 21, 22
        bad = {
            "binary": b"\x89PNG\x00\x00binary",
            "old xls": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest",
            "fake xlsx": b"PK\x03\x04 not really a zip",
            "empty": b"",
            "titles only": b"Name,Phone\n",
        }
        for label, content in bad.items():
            response = self.do_import(content, "../../evil.csv")
            self.assertRedirects(response, reverse("setup", args=[self.type.pk]), fetch_redirect_response=False)
            self.assertEqual(Lead.objects.count(), 0, label)
        self.type.refresh_from_db()
        self.assertEqual(self.type.columns, [])

    @override_settings(IMPORT_MAX_ROWS=1)
    def test_over_the_row_limit_rolls_everything_back(self):
        with mock.patch.object(importer, "BATCH", 1):  # row 1 is really in the database when row 2 trips the limit
            self.do_import()
        self.assertEqual(Lead.objects.count(), 0)
        self.type.refresh_from_db()
        self.assertEqual(self.type.columns, [])

    def test_over_the_column_limit_imports_nothing(self):
        titles = ",".join(f"T{n}" for n in range(201))
        self.do_import(f"{titles}\nx\n".encode())
        self.assertEqual(Lead.objects.count(), 0)
        self.type.refresh_from_db()
        self.assertEqual(self.type.columns, [])

    @override_settings(IMPORT_MAX_COLUMNS=5)
    def test_columns_over_the_limit_together_roll_the_file_back(self):
        self.do_import()  # 4 columns, 2 rows
        self.do_import(b"Email,Notes\na@example.com,call back\n")  # 6 in all; only known once its row is written
        self.assertEqual(Lead.objects.count(), 2)
        self.type.refresh_from_db()
        self.assertEqual((len(self.type.columns), self.type.last_number), (4, 2))

    @override_settings(IMPORT_MAX_UNZIPPED_BYTES=10)
    def test_excel_that_unpacks_too_big_imports_nothing(self):
        self.do_import(workbook([["Name"], ["Asha"]]), "leads.xlsx")
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "too large when unpacked")
        self.assertEqual(Lead.objects.count(), 0)

    def test_region_must_belong_to_this_client_type(self):
        other = ClientType.objects.create(name="Other").regions.create(name="Elsewhere")
        self.do_import(region=other.pk)
        self.assertEqual(Lead.objects.count(), 0)
        mine = self.type.regions.create(name="Kent")
        self.do_import(region=mine.pk)
        self.assertEqual(self.lead(1).region, mine)

    def test_cells_are_escaped_and_links_are_clickable(self):  # check 19
        self.do_import(b'Name,Site\n<img src=x onerror=alert(1)>,https://example.com\n"=HYPERLINK(""x"")",\n')
        page = self.get(self.url)
        self.assertContains(page, "&lt;img src=x onerror=alert(1)&gt;")
        self.assertNotContains(page, "<img src=x")
        self.assertContains(page, '<a href="https://example.com"')
        self.assertEqual(self.lead(2).data["Name"], '=HYPERLINK("x")')  # kept as plain text


class ImportRegionTests(Base):
    """A region can be typed in the import box, so the chosen file is not lost to a page reload."""

    def test_a_file_comes_in_only_with_a_region(self):  # owner's rule, 2026-12-01
        for data in [{"region": ""}, {"new_region": "   "}]:  # none chosen, or only spaces typed
            page = self.get(self.do_import(**data)["Location"])
            self.assertContains(page, "Choose a region for the rows in this file, or type a new one. Nothing was imported.")
        self.assertEqual((Lead.objects.count(), self.type.regions.count()), (0, 0))
        self.assertFalse(AuditLog.objects.filter(action="leads.import").exists())
        self.assertContains(self.get(reverse("setup", args=[self.type.pk])), "Choose a region")

    def test_a_region_typed_in_the_import_box_is_made_and_used(self):
        self.do_import(new_region="Toowoomba")
        region = self.type.regions.get()
        self.assertEqual(region.name, "Toowoomba")
        self.assertEqual(Lead.objects.filter(region=region).count(), 2)
        self.assertTrue(AuditLog.objects.filter(action="region.add", detail__endswith=f"region {region.pk}").exists())
        other = self.type.regions.create(name="Kent")
        self.do_import(new_region="Toowoomba", region=other.pk)  # typed name wins, and is not made twice
        self.assertEqual((self.type.regions.count(), Lead.objects.filter(region=region).count()), (2, 4))
        self.do_import(region=other.pk)  # nothing typed: the list is used, as before
        self.assertEqual(Lead.objects.filter(region=other).count(), 2)
        self.do_import(new_region="x" * 81)  # too long: nothing imported, nothing made
        self.assertEqual((Lead.objects.count(), self.type.regions.count()), (6, 2))

    def test_a_refused_file_leaves_no_region_behind(self):
        self.do_import(b"Name,Phone\n", new_region="Ghost")  # titles only: refused
        self.assertFalse(self.type.regions.exists())
        self.assertFalse(AuditLog.objects.filter(action="region.add").exists())
        self.assertEqual(Lead.objects.count(), 0)

    def test_capitals_and_extra_spaces_do_not_make_a_second_region(self):
        add = reverse("region_add", args=[self.type.pk])
        for typed in ["New York", "new  york", " NEW YORK "]:
            self.post(add, {"name": typed})
        self.do_import(new_region="new york")
        self.assertEqual(list(self.type.regions.values_list("name", flat=True)), ["New York"])
        self.assertEqual(Lead.objects.filter(region__name="New York").count(), 2)
        other = ClientType.objects.create(name="Wind")  # another client type takes over the spelling already in use
        self.post(reverse("region_add", args=[other.pk]), {"name": "NEW york"})
        self.assertEqual(list(other.regions.values_list("name", flat=True)), ["New York"])


class CopyTests(Base):
    def setUp(self):
        super().setUp()
        self.do_import()

    def take(self, name, **data):
        return self.post(reverse(name, args=[self.type.pk]), data)

    def test_copy_ticked_rows_with_chosen_columns(self):
        page = self.take("copy", scope="selected", ids=[self.lead(1).pk], qs="c=0&c=1", titles="on")
        self.assertEqual(page.context["text"], "Name\tLocation\nAsha\tKent")
        self.assertContains(page, 'data-copy="copy-box"')
        self.assertTrue(AuditLog.objects.filter(action="leads.copy", detail__contains="1 rows, 2 columns").exists())

    def test_copy_one_column_or_everything_in_the_filter(self):
        numbers = self.take("copy", scope="all", qs="c=2")
        self.assertEqual(numbers.context["text"], "07911 123456\n07911 654321")
        full = self.take("copy", scope="all", qs="q=leeds", titles="on", extras="on").context["text"].split("\n")
        self.assertEqual(full[0], "No.\tName\tLocation\tNumber\tWebsite\tLabel\tRegion\tGiven to\tLabel changed")
        self.assertTrue(full[1].startswith("2\tBen\tLeeds\t07911 654321"))
        self.assertEqual(len(full), 2)

    def test_formulas_cannot_run_when_pasted(self):  # CSV injection
        cases = {
            '=HYPERLINK("x")': "'=HYPERLINK(\"x\")",
            "@SUM(A1)": "'@SUM(A1)",
            "+1+cmd|' /C calc'!A0": "'+1+cmd|' /C calc'!A0",
            "-2+3+cmd": "'-2+3+cmd",
            "\t=1+1": "'\t=1+1",
            "+44 7911 123456": "+44 7911 123456",  # phone numbers and negative numbers stay clean
            "+9779841234567": "+9779841234567",
            "-5.50": "-5.50",
            "+977-9841234567": "'+977-9841234567",  # Excel would do the subtraction, so hyphens get the apostrophe
            "-5-3": "'-5-3",
            "Asha": "Asha",
            "": "",
        }
        for raw, safe in cases.items():
            self.assertEqual(safe_cell(raw), safe)
        self.do_import(b'Name\n"=HYPERLINK(""x"")"\n')
        text = self.take("copy", scope="all", qs="q=hyperlink&c=0").context["text"]
        self.assertEqual(text, "'=HYPERLINK(\"x\")")

    def test_copied_cell_that_starts_with_a_quote_cannot_fool_a_spreadsheet(self):
        self.do_import(b'Name\n"""=1+1"""\n')  # the cell's text is "=1+1" with the quotes; it becomes row 3
        self.assertEqual(self.lead(3).data["Name"], '"=1+1"')
        self.assertEqual(self.take("copy", scope="all", qs="n_from=3&c=0").context["text"], "'\"=1+1\"")

    def test_copy_page_keeps_an_empty_first_cell(self):
        self.do_import(b"Name,Email\nCara,\nDan,dan@example.com\n")  # rows 3 and 4; Email is column 4
        page = self.take("copy", scope="all", qs="n_from=3&c=4")
        self.assertEqual(page.context["text"], "\ndan@example.com")
        # A browser drops one line break right after <textarea>, so the page sends one of its own first.
        self.assertContains(page, 'aria-label="Rows to copy">\n\ndan@example.com</textarea>')

    def test_copy_refuses_what_it_should(self):
        other = Lead.objects.create(client_type=ClientType.objects.create(name="Other"), number=1)
        refused = [
            {"scope": "selected"},  # nothing ticked
            {"scope": "selected", "ids": [other.pk]},  # row of another client type
            {"scope": "all", "qs": "region=999"},  # filter no longer valid
            {"scope": "everything"},  # made-up scope
        ]
        for data in refused:
            self.assertEqual(self.take("copy", **data).status_code, 302, data)
        with self.settings(COPY_MAX_ROWS=1):
            self.assertEqual(self.take("copy", scope="all").status_code, 302)
        self.assertFalse(AuditLog.objects.filter(action="leads.copy").exists())

    def test_columns_ticked_in_the_copy_box_win_over_the_columns_shown(self):
        page = self.get(self.url)
        self.assertContains(page, '<input type="checkbox" name="take" value="2"> Number</label>')
        # "Columns to show" has Name only; the copy box asks for Website and Name. They come in the table's order.
        text = self.take("copy", scope="all", qs="c=0", take=["3", "0"], titles="on").context["text"]
        self.assertEqual(text, "Name\tWebsite\nAsha\thttps://example.com\nBen\t")
        body = b"".join(self.take("download", scope="all", qs="c=0", take=["2"]).streaming_content).decode("utf-8-sig")
        self.assertEqual(body.splitlines(), ["07911 123456", "07911 654321"])
        refused = self.take("copy", scope="all", take=["99"])  # no such column: nothing taken out
        self.assertEqual(refused.status_code, 302)
        self.assertContains(self.get(refused["Location"]), "Select a valid choice. 99 is not one of the available choices.")
        self.assertEqual(AuditLog.objects.filter(action="leads.copy").count(), 1)  # only the first copy

    def test_download_csv(self):
        response = self.take("download", scope="all", qs="c=0&c=3", titles="on")
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment; filename=", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        body = b"".join(response.streaming_content).decode("utf-8-sig")
        self.assertEqual(body.splitlines(), ["Name,Website", "Asha,https://example.com", "Ben,"])
        self.assertTrue(AuditLog.objects.filter(action="leads.download", actor=self.a).exists())
