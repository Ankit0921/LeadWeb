"""The import box of the home page (client type and region typed by name) and the sheet tabs of a region:
every imported file is one sheet, "Data 1", "Data 2", ... (owner's request, 2026-12-01)."""

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from .models import AuditLog, ClientType, Lead, Region, Sheet
from .tests import CSV, LOGIN, Base

URL = reverse("import_named")


class NamedImportTests(Base):
    def send(self, name="Solar", region="Kent", content=CSV, **extra):
        return self.post(URL, {"name": name, "region": region, "file": SimpleUploadedFile("x.csv", content), **extra})

    def test_a_new_name_makes_the_client_type_and_its_region_and_opens_the_new_rows(self):
        reply = self.send(name="Wind  farms", region="Kent")
        wind = ClientType.objects.get(name="Wind farms")  # extra spaces do not make a new spelling
        kent, sheet = wind.regions.get(), Sheet.objects.get()
        self.assertEqual((sheet.region, sheet.number, sheet.created_by), (kent, 1, self.a))
        self.assertRedirects(
            reply, f"{reverse('leads', args=[wind.pk])}?region={kent.pk}&sheet={sheet.pk}&assigned=",
            fetch_redirect_response=False,
        )
        self.assertEqual(list(wind.leads.values_list("sheet", "region")), [(sheet.pk, kent.pk)] * 2)
        self.assertTrue(AuditLog.objects.filter(action="type.add", actor=self.a).exists())
        self.assertContains(self.get(reply["Location"]), "Made the new client type “Wind farms”")

    def test_the_same_name_adds_to_it_and_the_same_region_gets_data_2(self):
        self.send(name="solar", region="Kent")
        self.send(name=" SOLAR ", region="kent ", content=b"Name\nCara\n")
        self.assertEqual(ClientType.objects.count(), 1)  # "Solar" from Base, used both times
        kent = self.type.regions.get()
        first, second = kent.sheets.all()
        self.assertEqual((first.number, first.leads.count(), second.number, second.leads.count()), (1, 2, 2, 1))
        # Tabs under the table, like a workbook's, each with its number of rows; a tab shows only its file's rows.
        page = self.get(self.url, {"region": kent.pk, "assigned": ""})
        for tab in ("All Kent <span>3</span>", "Data 1 <span>2</span>", "Data 2 <span>1</span>"):
            self.assertContains(page, tab)
        only = self.get(self.url, {"region": kent.pk, "sheet": second.pk, "assigned": ""})
        self.assertEqual([lead.data["Name"] for lead in only.context["page"]], ["Cara"])
        self.assertContains(only, "<h1>Solar <small>Kent · Data 2</small></h1>")  # the heading names region and file
        everything = self.get(self.url, {"assigned": ""})  # no region chosen: the regions only, no file tabs (build 12)
        self.assertContains(everything, "Kent <span>3</span>")
        self.assertNotContains(everything, "Data 2")

    def test_a_new_region_of_a_known_client_type_starts_at_data_1(self):
        self.send(region="Kent")
        self.send(region="Leeds")
        self.assertEqual(ClientType.objects.count(), 1)
        self.assertEqual(sorted((s.region.name, s.number) for s in Sheet.objects.all()), [("Kent", 1), ("Leeds", 1)])
        self.assertTrue(AuditLog.objects.filter(action="region.add").exists())

    def test_a_refused_file_leaves_nothing_behind_and_the_page_may_send_again(self):
        reply = self.send(name="Wind", content=b"Name\n", nonce="n1")  # titles but no rows
        self.assertRedirects(reply, reverse("home"), fetch_redirect_response=False)
        self.assertFalse(ClientType.objects.filter(name="Wind").exists())
        self.assertFalse(Region.objects.exists() or Sheet.objects.exists())
        self.assertContains(self.get(reverse("home")), "Nothing was imported")
        self.send(name="Wind", nonce="n1")
        self.assertEqual(Lead.objects.count(), 2)

    def test_one_form_imports_once(self):
        self.send(nonce="abc")
        self.send(nonce="abc")
        self.assertEqual(Lead.objects.count(), 2)

    def test_name_region_and_file_are_all_needed(self):
        self.send(region=" ")
        self.send(name="")
        self.send(name="x" * 81)
        self.post(URL, {"name": "Solar", "region": "Kent"})
        self.assertFalse(Lead.objects.exists() or Region.objects.exists())
        self.assertEqual(ClientType.objects.count(), 1)

    def test_a_locked_client_type_takes_no_file(self):
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        self.send(name="SOLAR")
        self.assertFalse(Lead.objects.exists() or Region.objects.exists())
        self.assertContains(self.get(reverse("home")), "Locked by ben")

    def test_signed_out_gets_nothing_and_a_big_file_passes_the_gate_only_when_signed_in(self):  # 04, X22
        big = b"Name\n" + (b"x" * 1023 + b"\n") * 257  # over FORM_MAX_BYTES
        self.assertEqual(self.send(content=big).status_code, 302)
        self.assertEqual(Lead.objects.count(), 257)
        self.client.logout()
        for content in (CSV, big):
            self.assertTrue(self.send(name="Wind", content=content)["Location"].startswith(LOGIN))
        self.assertFalse(ClientType.objects.filter(name="Wind").exists())

    def test_home_page_offers_the_names_already_in_use(self):
        self.send()
        page = self.get(reverse("home"))
        self.assertContains(page, f'action="{URL}"')
        self.assertContains(page, '<option value="Solar">')
        self.assertContains(page, '<option value="Kent">')


class SheetTests(Base):
    def test_the_set_up_page_import_makes_sheets_too_and_a_number_never_comes_back(self):
        self.do_import()
        self.do_import(b"Name\nCara\n")
        uk = self.type.regions.get()
        self.assertEqual([s.number for s in uk.sheets.all()], [1, 2])
        Lead.objects.filter(sheet__number=2).delete()
        self.do_import(b"Name\nDan\n")
        self.assertEqual(Lead.objects.get(data__Name="Dan").sheet.number, 3)

    def test_a_sheet_of_another_client_type_is_no_choice(self):
        self.post(URL, {"name": "Wind", "region": "Kent", "file": SimpleUploadedFile("x.csv", CSV)})
        other = Sheet.objects.get()
        self.do_import()
        page = self.get(self.url, {"sheet": other.pk, "assigned": ""})
        self.assertEqual(page.context["page"].paginator.count, 2)  # refused and left out, never used
        self.assertContains(page, "Data: Select a valid choice")

    def test_all_rows_of_a_sheet_are_that_sheets_rows_only(self):
        self.do_import()
        self.do_import(b"Name\nCara\n")
        second = Sheet.objects.get(number=2)
        self.post(self.url, {
            "scope": "all", "assign": str(self.b.pk), "bulk": "1", "qs": f"sheet={second.pk}&assigned=", "shown": "1",
        })
        self.assertEqual(list(Lead.objects.filter(assigned_to=self.b).values_list("data__Name", flat=True)), ["Cara"])
