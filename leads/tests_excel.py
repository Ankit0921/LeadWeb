"""Excel export (leads/excel.py): the chosen rows with the columns shown, or the full report."""

import io
import zipfile
from unittest import mock

from django.urls import reverse
from openpyxl import load_workbook

from . import services
from .models import AuditLog, ClientType, Lead, Region
from .tests import LOGIN, Base, Client

# Three leads. Two cells look like formulas, one holds a character an Excel file cannot store.
SHEET = b'Name,Phone,Note\nAsha,+977-9841234567,"=1+1"\nBen,07911 654321,@SUM(A1)\nCara,,ok\x0bthen\n'


class ExcelTests(Base):
    def setUp(self):
        super().setUp()
        self.do_import(SHEET)
        self.excel = reverse("excel", args=[self.type.pk])

    def book(self, data):
        response = self.post(self.excel, data)
        self.assertEqual(response.status_code, 200, getattr(response, "url", ""))
        self.assertEqual(response["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return response, load_workbook(io.BytesIO(response.content))

    @staticmethod
    def rows(sheet):
        return [[cell.value for cell in row] for row in sheet.iter_rows()]

    def test_the_ticked_rows_with_the_columns_shown(self):
        ticked = {"scope": "selected", "ids": [self.lead(1).pk, self.lead(3).pk], "qs": "c=0&c=2", "titles": "on"}
        response, book = self.book(ticked)
        self.assertEqual(book.sheetnames, ["Leads"])
        self.assertEqual(self.rows(book["Leads"]), [["Name", "Note"], ["Asha", "=1+1"], ["Cara", "okthen"]])
        self.assertRegex(response["Content-Disposition"], rf'^attachment; filename="leadweb-{self.type.pk}-[\d-]+\.xlsx"$')
        self.assertEqual(response["Cache-Control"], "no-store")
        entry = AuditLog.objects.get(action="leads.excel")
        self.assertEqual((entry.actor, entry.detail), (self.a, f"client type {self.type.pk}: 2 rows, 2 columns"))
        self.assertNotIn("Asha", entry.detail)  # counts only, never lead data

    def test_a_cell_that_looks_like_a_formula_arrives_as_plain_text(self):
        response, book = self.book({"scope": "all", "qs": "", "titles": "on"})
        cells = {cell.value: cell.data_type for row in book["Leads"].iter_rows() for cell in row if cell.value}
        self.assertEqual((cells["=1+1"], cells["@SUM(A1)"], cells["+977-9841234567"]), ("s", "s", "s"))
        sheet = zipfile.ZipFile(io.BytesIO(response.content)).read("xl/worksheets/sheet1.xml").decode()
        self.assertNotIn("<f>", sheet)  # no formula anywhere in the file
        self.assertIn("<t>=1+1</t>", sheet)  # the text itself, without the apostrophe the CSV download adds

    def test_all_rows_of_the_filter_with_numbers_labels_and_people(self):
        services.change(Lead.objects.filter(pk=self.lead(2).pk), self.b, status="closed", assign=str(self.b.pk))
        _, book = self.book({"scope": "all", "qs": "q=ben", "titles": "on", "extras": "on"})
        title, ben = self.rows(book["Leads"])
        self.assertEqual(title, ["No.", "Name", "Phone", "Note", "Label", "Region", "Given to", "Label changed"])
        self.assertEqual(ben[:7], [2, "Ben", "07911 654321", "@SUM(A1)", "Closed", "UK", "ben"])  # No. is a number
        self.assertEqual(book["Leads"].freeze_panes, "A2")
        self.assertEqual(book["Leads"].auto_filter.ref, "A1:H2")
        _, plain = self.book({"scope": "all", "qs": "q=ben"})  # no title row asked for
        self.assertEqual(self.rows(plain["Leads"]), [["Ben", "07911 654321", "@SUM(A1)"]])
        _, one = self.book({"scope": "all", "qs": "q=ben", "take": ["1"]})  # one column ticked in the copy box
        self.assertEqual(self.rows(one["Leads"]), [["07911 654321"]])

    def test_full_report_takes_everything_whatever_is_ticked_or_filtered(self):
        kent = Region.objects.create(client_type=self.type, name="Kent")
        services.change(Lead.objects.filter(pk=self.lead(1).pk), self.b, status="demo", region=str(kent.pk))
        services.change(Lead.objects.filter(pk=self.lead(2).pk), self.a, assign=str(self.b.pk))
        Lead.objects.filter(pk=self.lead(3).pk).update(region=None)  # a row imported before regions were required
        narrow = {"full": "1", "scope": "selected", "ids": [self.lead(3).pk], "qs": "q=cara&c=0"}
        response, book = self.book(narrow)
        self.assertEqual(book.sheetnames, ["Summary", "Leads"])
        leads = self.rows(book["Leads"])
        self.assertEqual(leads[0], ["No.", "Name", "Phone", "Note", "Label", "Region", "Given to", "Label changed"])
        self.assertEqual([row[:7] for row in leads[1:]], [
            [1, "Asha", "+977-9841234567", "=1+1", "Demo", "Kent", None],
            [2, "Ben", "07911 654321", "@SUM(A1)", None, "UK", "ben"],
            [3, "Cara", None, "okthen", None, None, None],
        ])
        summary = {row[0]: row[1:] for row in self.rows(book["Summary"]) if row[0]}
        self.assertEqual(summary["LeadWeb full report"][0], "Solar")
        self.assertRegex(summary["Made"][0], r"^\d\d \w{3} \d{4}, \d\d:\d\d Nepal time, by asha$")
        self.assertEqual(summary["Rows"][0], 3)
        self.assertEqual([summary[label][0] for label in ["Demo", "Closed", "Cancel", "Unlabeled"]],
                         [1, 0, 0, 2])
        self.assertEqual((summary["ben"][:2], summary["Nobody yet"][:2]), ([1, 1], [2, 1]))  # rows, still unlabeled
        self.assertEqual((summary["Kent"][0], summary["UK"][0], summary["No region"][0]), (1, 1, 1))
        self.assertIn("-full-report.xlsx", response["Content-Disposition"])
        self.assertEqual(AuditLog.objects.get(action="leads.excel").detail,
                         f"client type {self.type.pk}: full report, 3 rows, 8 columns")

    def test_only_this_client_types_rows_and_only_for_signed_in_people(self):
        other = ClientType.objects.create(name="Other")
        theirs = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, search="zed")
        refused = self.post(self.excel, {"scope": "selected", "ids": [theirs.pk], "qs": ""})
        self.assertEqual(refused.status_code, 302)  # nothing chosen: a row of another client type matches nothing
        _, report = self.book({"full": "1"})
        self.assertNotIn("Zed", [row[1] for row in self.rows(report["Leads"])])
        self.assertEqual(self.post(reverse("excel", args=[other.pk + 99]), {"full": "1"}).status_code, 404)
        self.assertEqual(self.get(self.excel).status_code, 405)  # a download is asked for with a button, not a link
        stranger = self.post(self.excel, {"full": "1"}, client=Client())
        self.assertRedirects(stranger, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertEqual(AuditLog.objects.filter(action="leads.excel").count(), 1)

    def test_nothing_to_export_and_too_much_to_export_say_so(self):
        empty = ClientType.objects.create(name="Empty")
        self.assertEqual(self.post(reverse("excel", args=[empty.pk]), {"full": "1"}).status_code, 302)
        self.assertContains(self.get(reverse("home")), "There are no rows to put in a report yet.")
        self.assertEqual(self.post(self.excel, {"scope": "all", "qs": "region=999"}).status_code, 302)  # a broken filter
        with mock.patch("leads.excel.MAX_ROWS", 2):
            self.assertEqual(self.post(self.excel, {"full": "1"}).status_code, 302)
            self.assertEqual(self.post(self.excel, {"scope": "all", "qs": ""}).status_code, 302)
        self.assertContains(self.get(reverse("home")), "3 rows do not fit in one Excel sheet")
        with mock.patch("leads.excel.MAX_CELLS", 8):  # 3 rows x 3 columns is 9 cells
            self.assertEqual(self.post(self.excel, {"scope": "all", "qs": ""}).status_code, 302)
            self.assertEqual(self.post(self.excel, {"scope": "all", "qs": "c=0&c=1"}).status_code, 200)  # 6 cells
        self.assertContains(self.get(reverse("home")), "3 rows of 3 columns are more than 8 cells")
        self.assertEqual(AuditLog.objects.filter(action="leads.excel").count(), 1)

    def test_a_very_long_cell_is_cut_at_what_excel_can_hold(self):
        Lead.objects.filter(pk=self.lead(3).pk).update(data={"Name": "x" * 40_000})
        _, book = self.book({"scope": "selected", "ids": [self.lead(3).pk], "qs": "c=0"})
        self.assertEqual(len(book["Leads"]["A1"].value), 32_767)
        # A cell made only of characters Excel cannot hold is left empty, not written as a text cell with no text.
        Lead.objects.filter(pk=self.lead(3).pk).update(data={"Name": "\x01\x02", "Note": "kept"})
        response, book = self.book({"scope": "selected", "ids": [self.lead(3).pk], "qs": ""})
        self.assertEqual(self.rows(book["Leads"]), [[None, None, "kept"]])
        self.assertNotIn('t="inlineStr" />', zipfile.ZipFile(io.BytesIO(response.content)).read("xl/worksheets/sheet1.xml").decode())

    def test_excel_and_csv_downloads_share_one_allowance(self):
        for _ in range(10):
            self.assertEqual(self.post(self.excel, {"full": "1"}).status_code, 200)
        self.assertEqual(self.post(self.excel, {"full": "1"}).status_code, 429)
        csv = self.post(reverse("download", args=[self.type.pk]), {"scope": "all", "qs": ""})
        self.assertEqual(csv.status_code, 429)
