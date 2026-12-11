"""Build 10, Save & next (leads/walk.py): a lead opened from the lead table goes on, after Save or "No answer", to the
next lead of the same list (same filters, tab and order), skipping leads someone else is working on; after the last
one, back to the table. "Next lead →" skips without saving. Your day, the follow-ups page and a lead opened directly
are as before."""

import datetime
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

from django.urls import reverse
from django.utils import timezone

from .models import Activity, FollowUp, Lead
from .tests import Base, Client

ROWS = b"Name,Town\nA1,Kent\nA2,Leeds\nA3,Kent\nA4,Kent\nA5,Leeds\nA6,Kent\n"


class NextTests(Base):
    def setUp(self):
        super().setUp()
        self.do_import(ROWS)
        self.pk = {lead.number: lead.pk for lead in Lead.objects.all()}

    def page(self, number):
        return reverse("lead", args=[self.type.pk, self.pk[number]])

    def opened(self, number, qs):
        """The lead's page as the table's row link opens it."""
        return self.get(self.page(number), {"back": "leads", "qs": qs})

    def save(self, number, qs, client=None, **data):
        sent = {"kind": "call", "text": "Rang", "back": "leads", "qs": qs, **data}
        return self.post(self.page(number), sent, client=client)

    def where(self, response):
        """(path, back, the table's query) of a redirect."""
        parts = urlsplit(response["Location"])
        query = parse_qs(parts.query, keep_blank_values=True)
        return parts.path, query.get("back", [""])[0], query.get("qs", [""])[0]

    def said(self, response):
        return " ".join(str(m) for m in self.get(response["Location"]).context["messages"])

    def test_the_row_link_carries_the_table_and_the_lead_page_offers_the_way_on(self):
        table = self.get(self.url, {"q": "kent", "assigned": ""})
        self.assertContains(table, f'<a href="{self.page(1)}?back=leads&amp;qs=q%3Dkent%26assigned%3D" title="Open No. 1">1</a>')
        page = self.opened(1, "q=kent&assigned=")
        self.assertContains(page, f'<a class="button ghost" href="{self.url}?assigned=&amp;q=kent">← Lead table</a>')
        nxt = reverse("lead_next", args=[self.type.pk, self.pk[1]])
        self.assertContains(page, f'href="{nxt}?qs=assigned%3D%26q%3Dkent"')
        self.assertContains(page, '<input type="hidden" name="back" value="leads">')
        self.assertContains(page, '<input type="hidden" name="qs" value="assigned=&amp;q=kent">')
        plain = self.get(self.page(1))  # opened directly: as before
        self.assertNotContains(plain, "Next lead")
        self.assertContains(plain, f'<a class="button ghost" href="{self.url}?assigned=">Lead table</a>')

    def test_save_and_no_answer_open_the_next_lead_of_the_same_list_then_the_table(self):
        qs = "q=kent&assigned="
        walked, number = [], 1
        for press in ({}, {"no_answer": "1"}, {}, {}):
            sent = self.save(number, qs, **press)
            path, back, query = self.where(sent)
            if path == self.url:
                break
            self.assertEqual((back, query), ("leads", "assigned=&q=kent"))
            number = next(n for n, pk in self.pk.items() if self.page(n) == path)
            walked.append(number)
        self.assertEqual(walked, [3, 4, 6])  # Kent only, in row order: Leeds rows 2 and 5 are not in this list
        self.assertEqual(sent["Location"], f"{self.url}?assigned=&q=kent")
        self.assertIn("That was the last lead in this list.", self.said(sent))
        self.assertEqual(Activity.objects.filter(kind="call").count(), 4)  # every press saved first
        self.assertEqual(Activity.objects.filter(result="no_answer").count(), 1)

    def test_a_lead_someone_else_is_working_on_is_skipped(self):
        ben = Client()
        ben.force_login(self.b)
        self.post(reverse("here", args=[self.type.pk, self.pk[3]]), client=ben)  # ben has No. 3 open
        self.post(reverse("here", args=[self.type.pk, self.pk[4]]))  # asha's own open lead is not skipped
        self.assertEqual(self.where(self.save(1, "q=kent&assigned="))[0], self.page(4))
        self.assertEqual(self.where(self.get(reverse("lead_next", args=[self.type.pk, self.pk[2]]), {"qs": "q=kent"}))[0], self.page(4))

    def test_the_list_keeps_its_tab_after_the_label_moves_the_lead_out_of_it(self):
        qs = "tab=unlabeled&assigned="
        Lead.objects.filter(pk=self.pk[2]).update(status="closed")
        sent = self.save(1, qs, move="demo")  # No. 1 leaves the Unlabeled tab; No. 2 was never in it
        self.assertEqual(self.where(sent), (self.page(3), "leads", "assigned=&tab=unlabeled"))
        self.assertEqual(self.lead(1).status, "demo")

    def test_next_lead_skips_without_saving(self):
        nxt = reverse("lead_next", args=[self.type.pk, self.pk[5]])
        self.assertEqual(self.where(self.get(nxt, {"qs": "assigned="}))[0], self.page(6))
        last = self.get(reverse("lead_next", args=[self.type.pk, self.pk[6]]), {"qs": "assigned=&region=999"})
        self.assertEqual(last["Location"], f"{self.url}?assigned=")  # the junk region is dropped
        self.assertIn("That was the last lead in this list.", self.said(last))
        self.assertEqual(Activity.objects.count(), 0)

    def test_junk_in_the_list_is_dropped_and_the_way_on_stays_on_this_site(self):
        qs = "tab=junk&q=kent&n_from=-5&assigned=999999&page=//evil.example&next=https://evil.example&c=7"
        sent = self.save(1, qs)
        path, back, query = self.where(sent)
        self.assertEqual((path, back, query), (self.page(3), "leads", "assigned=&q=kent"))
        self.assertTrue(sent["Location"].startswith("/types/"))
        self.assertNotIn("evil", sent["Location"])
        page = self.get(sent["Location"])
        self.assertContains(page, f'href="{self.url}?assigned=&amp;q=kent">← Lead table</a>')

    def test_your_day_and_a_lead_opened_directly_are_as_before(self):
        self.assertRedirects(self.save(1, "", back="home"), reverse("home"), fetch_redirect_response=False)
        direct = self.post(self.page(2), {"kind": "call", "text": "Rang"})
        self.assertRedirects(direct, self.page(2), fetch_redirect_response=False)
        followups = self.save(3, "tab=done", back="followups")
        self.assertEqual(followups["Location"], f"{reverse('followups')}?tab=done")

    def test_a_double_press_of_save_goes_on_like_the_first(self):
        first = self.save(1, "assigned=", once="same-page")
        second = self.save(1, "assigned=", once="same-page")
        self.assertEqual(self.where(first)[0], self.page(2))
        self.assertEqual(self.where(second)[0], self.page(2))
        self.assertEqual(Activity.objects.count(), 1)

    def test_two_people_saving_at_the_same_moment_are_sent_to_different_leads(self):
        ben = Client()
        ben.force_login(self.b)
        self.post(reverse("here", args=[self.type.pk, self.pk[1]]))
        self.post(reverse("here", args=[self.type.pk, self.pk[2]]), client=ben)
        mine = self.save(1, "assigned=")
        his = self.save(2, "assigned=", client=ben)  # before asha's next page has sent its first beat
        self.assertEqual((self.where(mine)[0], self.where(his)[0]), (self.page(3), self.page(4)))
        page = self.get(mine["Location"])
        self.assertContains(page, "No. 1 saved.")  # the message sits on No. 3's page: it names the lead it was about
        self.assertEqual(self.said(self.save(3, "assigned=", result="spoke")).split(" Moved")[0], "No. 3 saved: Spoke.")

    def test_edit_details_and_remove_keep_the_way_on(self):
        qs = "q=kent&assigned="
        came = "back=leads&qs=assigned%3D%26q%3Dkent"
        edit = reverse("lead_edit", args=[self.type.pk, self.pk[1]])
        self.assertContains(self.opened(1, qs), f'href="{edit}?{came.replace("&", "&amp;")}">Edit details</a>')
        html = self.get(f"{edit}?{came}").content.decode()
        self.assertIn(f'href="{self.page(1)}?{came.replace("&", "&amp;")}">← Back</a>', html)
        boxes = {n: unescape(v) for n, v in re.findall(r'<input type="hidden" name="(?:initial-)?(\w+)" value="([^"]*)"', html)}
        sent = self.post(edit, {**boxes, **{f"initial-{n}": v for n, v in boxes.items() if n.startswith("c")}, "c0": "A1 Ltd"})
        self.assertEqual(sent["Location"], f"{self.page(1)}?{came}")
        self.assertEqual(self.lead(1).data["Name"], "A1 Ltd")
        self.assertEqual(self.where(self.save(1, qs))[0], self.page(3))  # Save after the edit still goes on
        ring = FollowUp.objects.create(lead=self.lead(3), user=self.a, due=timezone.localdate() + datetime.timedelta(days=1), what="Ring", created_by=self.a)
        page = self.opened(3, qs)
        remove = reverse("followup_remove", args=[self.type.pk, self.pk[3], ring.pk])
        self.assertContains(page, f'<input type="hidden" name="qs" value="{came.replace("&", "&amp;")}">')
        gone = self.post(remove, {"back": "lead", "qs": came})
        self.assertEqual(gone["Location"], f"{self.page(3)}?{came}")
        self.assertEqual(self.post(remove.replace(str(ring.pk), "0"), {"back": "lead"}).status_code, 404)
        plain = self.post(reverse("followup_remove", args=[self.type.pk, self.pk[3], FollowUp.objects.create(
            lead=self.lead(3), user=self.a, due=timezone.localdate(), what="x", created_by=self.a).pk]), {"back": "lead", "qs": "back=//evil"})
        self.assertEqual(plain["Location"], self.page(3))  # junk: the plain lead page
