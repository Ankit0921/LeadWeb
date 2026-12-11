"""The Labels page (leads/labels.py): labels with colours, the same for every client type, kept in their own table."""

import importlib

from django.apps import apps
from django.urls import reverse

from . import services
from .labels import MAX_LABELS
from .models import AuditLog, Label, Lead
from .tests import LOGIN, Base, Client

first_labels = importlib.import_module("leads.migrations.0007_labels").first_labels
PAGE = reverse("labels")
OWNERS = [("demo", "Demo", "blue"), ("closed", "Closed", "green"), ("cancel", "Cancel", "red")]


class LabelTests(Base):
    def add(self, name, colour="teal"):
        return self.post(PAGE, {"new-name": name, "new-colour": colour})

    def edit(self, label, name, colour):
        return self.post(reverse("label_change", args=[label.pk]), {f"l{label.pk}-name": name, f"l{label.pk}-colour": colour})

    def label(self, number, key):
        return self.post(self.url, {"quick": f"{self.lead(number).pk}:{key}"})

    def keys(self):
        return list(Label.objects.values_list("key", "name", "colour"))

    def test_the_owners_labels_come_first_and_an_old_label_still_on_a_row_stays(self):
        self.assertEqual(self.keys(), OWNERS)  # made by migration 0007
        Label.objects.all().delete()
        self.do_import()
        Lead.objects.filter(number=1).update(status="pending")  # a row labeled before 0007
        Lead.objects.filter(number=2).update(status="closed")
        first_labels(apps, None)
        self.assertEqual(self.keys(), [*OWNERS, ("pending", "Pending", "amber")])  # Low chance and No change: no rows

    def test_signed_out_changes_nothing(self):
        demo = Label.objects.get(key="demo")
        for url in (PAGE, reverse("label_change", args=[demo.pk]), reverse("label_remove", args=[demo.pk])):
            response = self.post(url, {"new-name": "X", f"l{demo.pk}-name": "X", f"l{demo.pk}-colour": "red"}, Client())
            self.assertEqual(response.status_code, 302, url)
            self.assertTrue(response["Location"].startswith(LOGIN), url)
        self.assertEqual(self.get(PAGE, client=Client()).status_code, 302)
        self.assertEqual(self.keys(), OWNERS)
        self.assertEqual(self.get(reverse("label_change", args=[demo.pk])).status_code, 405)  # changes by POST only

    def test_a_new_label_with_its_colour_is_on_every_page_that_uses_labels(self):
        self.do_import()
        menu = self.get(PAGE)
        self.assertContains(menu, f'<a href="{PAGE}" title="Labels" class="on" aria-current="page">')
        self.assertContains(menu, '<input type="radio" name="new-colour" value="blue" required id="id_new-colour_0" checked>')
        self.assertRedirects(self.add("  Follow   up ", "teal"), PAGE, fetch_redirect_response=False)
        label = Label.objects.get(name="Follow up")  # extra spaces dropped
        self.assertEqual(label.colour, "teal")
        self.assertRegex(label.key, r"^[0-9a-f]{8}$")
        self.assertTrue(AuditLog.objects.filter(action="label.add", detail=f"label {label.pk} (Follow up, teal)").exists())

        self.label(1, label.key)
        self.assertEqual(self.lead(1).status, label.key)
        page = self.get(self.url, {"assigned": ""})
        self.assertContains(page, f'<tr id="lead-{self.lead(1).pk}" class="lab c-teal">')
        self.assertContains(page, 'class="pill lab c-teal"')
        self.assertContains(page, f'<option value="{label.key}" selected>Follow up</option>')
        self.assertContains(page, f'<a href="{self.url}?tab=labeled&amp;status={label.key}&amp;assigned=">'
                                  '<i class="dot c-teal" aria-hidden="true"></i>Follow up <b>1</b></a>')  # left menu
        chips = self.get(self.url, {"tab": "labeled", "assigned": ""})
        self.assertContains(chips, '<i class="dot c-teal" aria-hidden="true"></i>Follow up <span>1</span></a>')
        export = list(services.table(Lead.objects.filter(number=1), ["Name"], titles=False, extras=True))
        self.assertEqual(export[0][:3], ["1", "Asha", "Follow up"])  # copy, CSV and Excel name the label

        self.post(self.url, {"scope": "all", "qs": "", "status": label.key})  # the bulk change offers it too
        self.assertEqual(Lead.objects.filter(status=label.key).count(), 2)
        filtered = self.get(self.url, {"status": label.key, "assigned": ""})
        self.assertEqual([lead.number for lead, *_ in filtered.context["rows"]], [1, 2])

    def test_a_name_is_taken_once_whatever_its_capitals_and_a_colour_comes_from_the_list(self):
        self.assertContains(self.add(" DEMO "), "There is already a label with this name.")
        self.assertContains(self.add("Unlabeled"), "already a word on the lead pages")
        for name in ("", "   ", "x" * 31, "no label", "All labeled"):
            self.assertEqual(self.add(name).status_code, 200, name)  # the page again, with the reason
        for colour in ("", "black", "#ff0000", "red; background:url(x)", "c-red"):
            self.assertEqual(self.add("Fine", colour).status_code, 200, colour)
        self.assertEqual(self.keys(), OWNERS)

    def test_at_most_twenty_labels(self):
        for n in range(MAX_LABELS - len(OWNERS)):
            self.add(f"Label {n}")
        self.assertEqual(Label.objects.count(), MAX_LABELS)
        self.add("One more")
        self.assertContains(self.get(PAGE), f"There are {MAX_LABELS} labels already.")
        self.assertEqual(Label.objects.count(), MAX_LABELS)

    def test_a_new_name_or_colour_moves_no_row(self):
        self.do_import()
        self.label(1, "demo")
        when = self.lead(1).status_changed_at
        demo = Label.objects.get(key="demo")
        self.edit(demo, "Demo booked", "purple")
        self.assertEqual(Label.objects.get(pk=demo.pk).colour, "purple")
        self.assertEqual((self.lead(1).status, self.lead(1).status_changed_at), ("demo", when))
        self.assertContains(self.get(self.url, {"assigned": ""}), '<option value="demo" selected>Demo booked</option>')
        self.assertTrue(AuditLog.objects.filter(action="label.change", detail=f"label {demo.pk} (Demo booked, purple)").exists())
        self.edit(demo, "closed", "red")  # another label's name: refused
        self.assertContains(self.get(PAGE), "There is already a label with this name.")
        self.edit(demo, "DEMO BOOKED", "purple")  # its own name in other capitals is fine
        self.assertEqual(self.keys()[0], ("demo", "DEMO BOOKED", "purple"))

    def test_a_label_is_removed_only_while_no_row_carries_it(self):
        self.do_import()
        cancel = Label.objects.get(key="cancel")
        remove = reverse("label_remove", args=[cancel.pk])
        self.label(1, "cancel")
        self.assertNotContains(self.get(PAGE), f'formaction="{remove}"')
        self.post(remove)  # sent anyway
        self.assertContains(self.get(PAGE), "1 row still carries “Cancel”, so it stays.")
        self.assertTrue(Label.objects.filter(pk=cancel.pk).exists())

        self.label(1, "clear")
        self.assertContains(self.get(PAGE), f'formaction="{remove}"')
        self.post(remove)
        self.assertFalse(Label.objects.filter(pk=cancel.pk).exists())
        self.assertTrue(AuditLog.objects.filter(action="label.remove", detail=f"label {cancel.pk} (Cancel)").exists())
        self.assertEqual(self.label(1, "cancel").status_code, 400)  # its key is no longer a choice anywhere
        self.post(self.url, {"scope": "all", "qs": "", "status": "cancel"})
        self.assertEqual(Lead.objects.exclude(status="").count(), 0)
        self.assertNotContains(self.get(self.url), 'value="cancel"')
        self.assertEqual(self.post(remove).status_code, 404)
