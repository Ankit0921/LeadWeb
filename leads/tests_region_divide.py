"""Divide by region (owner's request, 2026-12-01): Divide narrowed to one region, whole regions given to one person
each, and a divide of the file's region straight after an import.

In owners() strings each letter is the holder of one row, in row order, and "-" is nobody.
"""

from .models import AuditLog, ClientType, Lead, Pin, Region
from .tests_divide import DivideBase


class RegionDivideTests(DivideBase):
    """Rows No. 1 to 10 are in the region UK (DivideBase), No. 11 to 14 in Kent."""

    def setUp(self):
        super().setUp()
        self.do_import(b"Name\nK1\nK2\nK3\nK4\n", new_region="Kent")
        self.uk = Region.objects.get(client_type=self.type, name="UK")
        self.kent = Region.objects.get(client_type=self.type, name="Kent")

    def test_dividing_one_region_leaves_the_other_regions_as_they_are(self):
        self.divide(self.b, self.c, region=self.kent.pk)
        self.assertEqual(self.owners(), "-" * 10 + "bbcc")
        self.assertIn("Divided Kent. Unlabeled rows there now: ben 2, cara 2.", self.said(self.get(self.setup_url)))
        self.divide(self.a, self.b, region=self.uk.pk)  # cara is not ticked, but she keeps her Kent rows
        self.assertEqual(self.owners(), "aaaaabbbbb" + "bbcc")
        self.assertTrue(AuditLog.objects.filter(action="leads.divide", detail__contains=f"region {self.kent.pk}:"))
        self.divide(self.a, self.b)  # every region at once, as before
        self.assertEqual(self.owners().count("c"), 0)

    def test_a_region_with_too_few_rows_is_refused_by_name(self):
        Lead.objects.filter(client_type=self.type, number__in=(11, 12, 13)).update(status="closed")
        self.divide(self.a, self.b, region=self.kent.pk)
        self.assertIn("Only 1 row in the region Kent is unlabeled", self.said(self.get(self.setup_url)))
        self.assertEqual(self.owners(), "-" * 14)

    def test_whole_regions_go_to_one_person_each(self):
        Lead.objects.filter(client_type=self.type, number=11).update(status="closed", assigned_to=self.b)
        given = self.post(self.allocate, {"mode": "region", f"whole_{self.kent.pk}": self.c.pk})
        self.assertRedirects(given, self.setup_url, fetch_redirect_response=False)
        self.assertEqual(self.owners(), "-" * 10 + "cccc")  # labeled rows too, even the one ben had
        pin = Pin.objects.get(user=self.c)
        self.assertEqual((pin.n_from, pin.n_to, pin.count), (11, 14, 4))
        both = {"mode": "region", f"whole_{self.uk.pk}": self.a.pk, f"whole_{self.kent.pk}": self.b.pk}
        self.post(self.allocate, both)
        self.assertEqual(self.owners(), "a" * 10 + "bbbb")
        self.assertFalse(Pin.objects.filter(user=self.c).exists())  # her pin went with her last row
        self.assertEqual(AuditLog.objects.filter(action="leads.give").count(), 3)

    def test_only_this_client_types_regions_and_active_people(self):
        elsewhere = ClientType.objects.create(name="Wind").regions.create(name="Kent")
        self.divide(self.a, self.b, region=elsewhere.pk)
        self.post(self.allocate, {"mode": "region", f"whole_{elsewhere.pk}": self.a.pk})
        self.c.is_active = False
        self.c.save()
        self.post(self.allocate, {"mode": "region", f"whole_{self.kent.pk}": self.c.pk})
        self.assertEqual(self.owners(), "-" * 14)
        self.assertFalse(AuditLog.objects.filter(action__in=["leads.divide", "leads.give"]).exists())

    def test_the_pages_offer_a_region_only_when_there_is_a_choice(self):
        page = self.get(self.setup_url).content.decode()
        self.assertIn(f'<option value="{self.kent.pk}">Kent (4 unlabeled)</option>', page)
        self.assertIn(f'name="whole_{self.kent.pk}"', page)
        self.assertIn("Divide the unlabeled rows</button>", page)
        table = self.get(self.url, {"assigned": "", "region": self.kent.pk}).content.decode()
        self.assertIn(f'<option value="{self.kent.pk}" selected>Kent (4 unlabeled)</option>', table)  # the filter's
        Lead.objects.filter(region=self.kent).delete()
        self.kent.delete()
        page = self.get(self.setup_url).content.decode()
        self.assertNotIn('id="divide_region"', page)  # one region: nothing to choose
        self.assertIn("Divide the 10 unlabeled rows</button>", page)

    def test_an_import_can_divide_its_region_at_once(self):
        ticks = {f"then_{person.pk}": "on" for person in (self.a, self.b)}
        response = self.do_import(b"Name\nK5\nK6\n", region=self.kent.pk, **ticks)
        self.assertRedirects(response, f"{self.url}?assigned=me", fetch_redirect_response=False)
        self.assertEqual(self.owners(), "-" * 10 + "aaabbb")  # the 4 older Kent rows are shared too, UK is not
        said = self.said(self.everyone())
        self.assertIn("Imported 2 rows.", said)
        self.assertIn("Divided Kent. Unlabeled rows there now: asha 3, ben 3.", said)

    def test_a_refused_divide_still_lets_the_file_in(self):
        ticks = {f"then_{person.pk}": "on" for person in (self.a, self.b, self.c)}
        response = self.do_import(b"Name\nS1\nS2\n", new_region="Surrey", **ticks)
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(self.owners(), "-" * 16)
        said = self.said(self.everyone())
        self.assertIn("Imported 2 rows, but they were not divided. Only 2 rows in the region Surrey are unlabeled", said)
        self.assertNotIn("Imported 2 rows.", said)
