"""The lead record (leads/record.py): one page per lead with its cells, follow-ups and timeline, the "Log what
happened" form, and adding or changing a lead by hand."""

import datetime
import re
from html import unescape

from django.urls import reverse
from django.utils import timezone

from . import importer
from .models import Activity, AuditLog, ClientType, FollowUp, Lead
from .tests import LOGIN, Base, Client, User


class RecordBase(Base):
    def setUp(self):
        super().setUp()
        self.do_import()  # rows 1 Asha and 2 Ben, region UK, "Data 1"
        self.type.refresh_from_db()  # its columns came with the file
        self.uk = self.type.regions.get()
        self.one = self.lead(1)
        self.page = reverse("lead", args=[self.type.pk, self.one.pk])
        self.edit_url = reverse("lead_edit", args=[self.type.pk, self.one.pk])
        self.add_url = reverse("lead_add", args=[self.type.pk])
        self.day = timezone.localdate() + datetime.timedelta(days=2)

    def log(self, client=None, **data):
        return self.post(self.page, {"kind": "call", **data}, client=client)

    def seen(self, page):
        return unescape(re.findall(r'name="seen" value="([^"]*)"', page.content.decode())[0])

    def said(self, page):
        return " ".join(str(message) for message in page.context["messages"])

    def state(self):
        rows = Lead.objects.order_by("pk").values_list(
            "number", "data", "search", "status", "region", "assigned_to", "changed_at", "client_type"
        )
        return list(rows), Activity.objects.count(), FollowUp.objects.count(), ClientType.objects.get(pk=self.type.pk).last_number

    def as_sent(self, page, **change):
        """What a browser sends for the edit form drawn on `page`, with some boxes changed: every box with the value
        it had when the page opened, also in its hidden "initial-" field, and line breaks as CRLF, as browsers do."""
        found = re.findall(r'<input type="hidden" name="initial-(\w+)"(?: value="([^"]*)")?', page.content.decode())
        boxes = {name: unescape(value).replace("\n", "\r\n") for name, value in found}
        return {**boxes, **{f"initial-{name}": value for name, value in boxes.items()}, "seen": self.seen(page), **change}

    def cells(self, **change):
        """Every box of the edit form for row 1 as it is now, with changes."""
        lead = self.lead(1)
        boxes = {f"c{at}": lead.data.get(title, "") for at, title in enumerate(self.type.columns)}
        return {
            **boxes, "region": lead.region_id, "assigned": lead.assigned_to_id or "", "status": lead.status, **change
        }


class RecordPageTests(RecordBase):
    def test_signed_out_goes_to_login_and_changes_nothing(self):
        before = self.state()
        for url in (self.page, self.edit_url, self.add_url):
            self.assertRedirects(self.get(url, client=Client()), f"{LOGIN}?next={url}", fetch_redirect_response=False)
            sent = self.post(url, {"kind": "note", "text": "x", "c0": "Eve", "region": self.uk.pk}, client=Client())
            self.assertEqual(sent.status_code, 302, url)
            self.assertTrue(sent["Location"].startswith(LOGIN), url)
        self.assertEqual(self.state(), before)

    def test_a_lead_of_another_client_type_is_not_found_here(self):
        other = ClientType.objects.create(name="Wind", columns=["Name"])
        stranger = Lead.objects.create(client_type=other, number=1, data={"Name": "Zed"}, region=other.regions.create(name="Kent"))
        before = self.state()
        for name in ("lead", "lead_edit"):
            url = reverse(name, args=[self.type.pk, stranger.pk])  # this client type in the URL, the other's row
            self.assertEqual(self.get(url).status_code, 404, name)
            sent = {"kind": "call", "text": "x", "move": "demo", "c0": "Hacked", "region": self.uk.pk}
            self.assertEqual(self.post(url, sent).status_code, 404, name)
        self.assertEqual(self.get(reverse("lead_add", args=[other.pk + 100])).status_code, 404)
        self.assertEqual(self.state(), before)

    def test_every_cell_in_full_and_the_rows_own_facts(self):
        page = self.get(self.page)
        self.assertContains(page, "No. 1 · Asha <small>Solar</small>")
        self.assertContains(page, "<title>No. 1 · Solar · LeadWeb</title>")  # no lead text in the browser's history
        self.assertContains(page, '<dt>Website</dt><dd><a href="https://example.com" rel="nofollow">https://example.com</a></dd>')
        self.assertContains(page, "<dt>Label</dt><dd>No label</dd>")
        self.assertContains(page, "<dt>Given to</dt><dd>Nobody yet</dd>")
        self.assertContains(page, "<dt>Sheet</dt><dd>UK · Data 1</dd>")
        self.assertContains(page, f'href="{self.edit_url}">Edit details</a>')
        self.assertContains(page, '<input type="radio" name="kind" value="call" id="id_kind_0" required checked>')
        self.assertContains(page, f'<option value="{self.a.pk}" selected>asha</option>')  # a follow-up is for me by default
        self.assertContains(page, "Nothing yet.")
        two = self.get(reverse("lead", args=[self.type.pk, self.lead(2).pk]))
        self.assertContains(two, '<dt>Website</dt><dd><span class="muted">–</span></dd>')  # an empty cell is a dash

        Lead.objects.filter(pk=self.one.pk).update(data={"Name": '<img src=x onerror="alert(1)">\nsecond line'})
        page = self.get(self.page)
        self.assertContains(page, "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;<br>second line")
        self.assertNotContains(page, "<img src=x")

        table = self.get(self.url, {"assigned": ""})
        # build 10: the link carries the table's filters, so Save on the lead's page opens the next lead of this list
        self.assertContains(table, f'<a href="{self.page}?back=leads&amp;qs=assigned%3D" title="Open No. 1">1</a>')
        self.assertContains(table, f'<a class="button" href="{self.add_url}">+ Add lead</a>')
        self.assertContains(self.get(self.page), f'<details name="lists" open>\n        <summary title="Solar">')  # menu

    def test_a_locked_list_shows_no_forms_and_takes_no_change(self):
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)
        page = self.get(self.page)
        self.assertContains(page, "🔒 Locked by ben on")
        for missing in ("Log what happened", "Edit details", 'name="seen"'):
            self.assertNotContains(page, missing)
        self.assertNotContains(self.get(self.add_url), 'name="c0"')
        self.assertNotContains(self.get(self.edit_url), 'name="c0"')
        self.assertNotContains(self.get(self.url, {"assigned": ""}), "+ Add lead")
        before = self.state()
        tries = [
            (self.page, {"kind": "call", "text": "Called", "move": "demo", "due": self.day.isoformat(), "what": "Ring"}),
            (self.edit_url, self.cells(c0="Changed", status="demo")),
            (self.add_url, {"c0": "Cara", "region": self.uk.pk}),  # last: its message is read below
        ]
        for person in (self.client, None):
            for url, data in tries:
                client = person or Client()
                if person is None:
                    client.force_login(self.b)  # the person who locked it is held to it too
                sent = self.post(url, data, client=client)
                if url == self.add_url:
                    self.assertRedirects(sent, reverse("setup", args=[self.type.pk]), fetch_redirect_response=False)
                else:  # Log and Edit details come back with what was typed (tests_locked_files.FourthReviewTests)
                    self.assertContains(sent, "Called" if url == self.page else "Changed")
        self.assertEqual(self.state(), before)
        self.assertIn("Nothing was changed. Unlock it first", self.said(self.get(self.page)))
        self.assertFalse(AuditLog.objects.filter(action__startswith="lead.").exists())


class LogTests(RecordBase):
    def test_log_a_call_move_the_label_and_plan_the_next_follow_up(self):
        page = self.get(self.page)
        sent = self.log(
            text="Spoke to the owner", move="demo", due=self.day.isoformat(), what="Send the price", person=self.b.pk,
            seen=self.seen(page), status="closed", lead=self.lead(2).pk, created_by=self.b.pk,  # extra fields: ignored
        )
        self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        lead = self.lead(1)
        self.assertEqual((lead.status, lead.status_changed_by, lead.changed_by), ("demo", self.a, self.a))
        self.assertEqual(self.lead(2).status, "")
        entry = Activity.objects.get()
        self.assertEqual(
            (entry.lead, entry.kind, entry.text, entry.label, entry.created_by),
            (lead, "call", "Spoke to the owner", "Demo", self.a),
        )
        follow_up = FollowUp.objects.get()
        self.assertEqual(
            (follow_up.lead, follow_up.user, follow_up.due, follow_up.what, follow_up.created_by, follow_up.done_at),
            (lead, self.b, self.day, "Send the price", self.a, None),
        )
        self.assertEqual(
            AuditLog.objects.get(action="lead.log").detail,
            f"client type {self.type.pk}: lead {lead.pk}; kind call; result -; label demo; follow-up {follow_up.pk}",
        )
        page = self.get(self.page)
        when = f"{self.day.day} {self.day:%b %Y}"
        self.assertIn(f"Saved. Moved to Demo. Next follow-up: Send the price, on {when}, for ben.", self.said(page))
        self.assertContains(page, "<b>Call</b> · asha · ")
        self.assertContains(page, " · moved to <b>Demo</b></p>")
        self.assertContains(page, "<p>Spoke to the owner</p>")
        self.assertContains(page, "Send the price</span><small>for ben</small>")
        self.assertContains(page, '<i class="dot c-blue" aria-hidden="true"></i> Demo <small>set ')
        self.assertNotContains(page, "Label changed")  # the entry made the label stamp: one line, not two
        self.assertNotContains(page, 'class="late"')

    def test_a_plan_alone_is_a_note_and_a_day_gone_by_is_overdue(self):
        past = timezone.localdate() - datetime.timedelta(days=3)
        self.log(kind="meeting", due=past.isoformat(), what="Ring back", person=self.a.pk)
        entry = Activity.objects.get()
        self.assertEqual((entry.kind, entry.text, entry.label), ("note", f"Planned: Ring back on {past.day} {past:%b %Y}", ""))
        self.assertEqual(self.lead(1).status, "")
        self.assertTrue(AuditLog.objects.get(action="lead.log").detail.endswith(f"label -; follow-up {FollowUp.objects.get().pk}"))
        page = self.get(self.page)
        self.assertContains(page, '<b class="late">')
        self.assertContains(page, " · overdue</b> Ring back")

    def test_a_label_set_elsewhere_shows_on_the_timeline_and_no_label_is_a_move_too(self):
        self.post(self.url, {"quick": f"{self.one.pk}:closed"})  # the label box of the lead table
        page = self.get(self.page)
        self.assertContains(page, "<b>Label changed</b> · asha · ")
        self.assertContains(page, " · moved to <b>Closed</b></p>")
        self.log(kind="email", move="clear")
        self.assertEqual(self.lead(1).status, "")
        entry = Activity.objects.get()
        self.assertEqual((entry.kind, entry.text, entry.label), ("email", "", "No label"))
        self.assertIn("label clear", AuditLog.objects.get(action="lead.log").detail)

    def test_one_save_closes_the_follow_up_that_brought_you_and_goes_back_for_the_next(self):
        """The daily loop (owner, 2026-12-07): Your day, the lead, one Save, back for the next item."""
        today = timezone.localdate()
        ring = FollowUp.objects.create(lead=self.one, user=self.a, due=today, what="Ring back", created_by=self.b)
        later = FollowUp.objects.create(lead=self.one, user=self.b, due=self.day, what="Visit", created_by=self.b)
        theirs = FollowUp.objects.create(lead=self.lead(2), user=self.a, due=today, what="Other lead")
        page = self.get(self.page, {"fu": ring.pk, "back": "home"})
        self.assertContains(page, f'name="done" value="{ring.pk}" id="id_done_0" checked> Ring back · {today.day} {today:%b %Y} · for asha')
        self.assertContains(page, f'name="done" value="{later.pk}" id="id_done_1"> Visit')
        self.assertNotContains(page, "/done/")  # no second form on this page that would throw away what is typed
        self.assertContains(page, '<input type="hidden" name="back" value="home">')
        self.assertContains(page, f'<a class="button ghost" href="{reverse("home")}">← Your day</a>')
        self.assertContains(page, f'<a class="button ghost" href="{self.url}?assigned=">Lead table</a>')
        sent = {"text": "No answer", "done": [ring.pk], "due": self.day.isoformat(), "what": "Ring again", "person": self.a.pk, "back": "home"}
        self.assertRedirects(self.log(**sent), reverse("home"), fetch_redirect_response=False)
        ring.refresh_from_db()
        self.assertEqual((ring.done_by, FollowUp.objects.get(pk=later.pk).done_at), (self.a, None))
        self.assertEqual(
            list(Activity.objects.order_by("id").values_list("kind", "text")), [("done", "Ring back"), ("call", "No answer")]
        )
        self.assertEqual(
            AuditLog.objects.get(action="followup.done").detail, f"client type {self.type.pk}: lead {self.one.pk}; follow-up {ring.pk}"
        )
        self.assertIn("Saved. Done: Ring back. Next follow-up: Ring again", self.said(self.get(reverse("home"))))

        before = self.state()
        for again in ({**sent}, {"done": [theirs.pk]}, {"done": ["x"]}):  # a second press, another lead's, junk
            self.assertContains(self.log(**again), "That is not a choice on this page.")
            self.assertEqual(self.state(), before)
        qs = "tab=today&whose=junk&next=https://evil.example/"
        ticked_alone = self.log(done=[later.pk], back="followups", qs=qs)  # a tick alone is enough; no empty note
        self.assertRedirects(ticked_alone, f"{reverse('followups')}?tab=today", fetch_redirect_response=False)
        self.assertEqual(Activity.objects.filter(kind="done").count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="lead.log").count(), 1)
        self.assertContains(self.log(done=[later.pk]), "That is not a choice on this page.")  # none open: still said

    def test_wrong_input_is_refused_and_nothing_is_written(self):
        off = User.objects.create_user("cara", is_active=False)
        today = timezone.localdate()
        day = self.day.isoformat()
        self.log(move="demo")
        before = self.state()
        cases = [
            ({"kind": "call"}, "Write what happened, pick a call result, paste a summary, move the label or plan a follow-up."),
            ({"kind": "call", "text": "   "}, "Write what happened"),
            ({"text": "Called"}, "Choose Call, Meeting, Email or Note."),
            ({"kind": "done", "text": "Called"}, "That is not a choice on this page."),
            ({"kind": "fax", "text": "Called"}, "That is not a choice on this page."),
            ({"kind": "call", "text": "x" * 2001}, "at most 2000 characters"),
            ({"kind": "call", "move": "nope"}, "That is not a choice on this page."),
            ({"kind": "call", "move": "demo"}, "The row already has that label"),
            ({"kind": "call", "due": day}, "Say what the next follow-up is"),
            ({"kind": "call", "what": "Ring"}, "Choose a day for the next follow-up"),
            ({"kind": "call", "due": "2026-02-30", "what": "Ring"}, "Enter a valid date."),
            ({"kind": "call", "due": (today + datetime.timedelta(days=4 * 365)).isoformat(), "what": "Ring"}, "Choose a day between"),
            ({"kind": "call", "due": (today - datetime.timedelta(days=400)).isoformat(), "what": "Ring"}, "Choose a day between"),
            ({"kind": "call", "due": day, "what": "x" * 201}, "at most 200 characters"),
            ({"kind": "call", "due": day, "what": "Ring", "person": off.pk}, "That is not a choice on this page."),
            ({"kind": "call", "due": day, "what": "Ring", "person": "99999"}, "That is not a choice on this page."),
        ]
        for data, reason in cases:
            refused = self.post(self.page, {**data, "person": data.get("person", self.a.pk)})
            self.assertEqual(refused.status_code, 200, data)  # the page again, with the reason and what was typed
            self.assertContains(refused, reason, msg_prefix=str(data)[:80])
            self.assertEqual(self.state(), before, data)
        self.assertEqual(AuditLog.objects.filter(action="lead.log").count(), 1)


class ConflictTests(RecordBase):
    def test_in_a_divided_list_a_change_from_an_old_page_is_refused(self):
        Lead.objects.filter(client_type=self.type).update(assigned_to=self.a)  # divided: asha holds both rows
        stale = self.seen(self.get(self.page))
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.one.pk}:closed"}, client=ben)  # ben labels the row after that
        refused = self.log(text="Called", move="demo", seen=stale)
        self.assertContains(refused, "Conflict: ben changed row No. 1")  # the page again, the row as it is now
        self.assertContains(refused, " Closed <small>set ")
        self.assertContains(refused, ">\nCalled</textarea>")  # and what was typed, so it need not be typed twice
        self.assertEqual(self.lead(1).status, "closed")
        self.assertFalse(Activity.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="leads.conflict").exists())

        edited = self.post(self.edit_url, self.cells(c0="Asha K", seen=stale))
        self.assertRedirects(edited, self.page, fetch_redirect_response=False)
        self.assertEqual(self.lead(1).data["Name"], "Asha")
        self.assertFalse(AuditLog.objects.filter(action="lead.edit").exists())

        self.log(text="Called", seen=stale)  # a note that moves no label is no change of the row: it goes in
        self.assertEqual(Activity.objects.get().text, "Called")
        self.log(text="Called again", move="demo", seen=self.seen(self.get(self.page)))  # after Sync it goes through
        self.assertEqual(self.lead(1).status, "demo")

    def test_a_refused_form_keeps_the_time_its_page_was_opened(self):
        """A form refused for a slip comes back with the time of the page it was sent from, so its fixed resend is
        still checked against a change made in between (review finding, 2026-12-07)."""
        Lead.objects.filter(client_type=self.type).update(assigned_to=self.a)  # divided: asha holds both rows
        log_page, edit_page = self.get(self.page), self.get(self.edit_url)
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.one.pk}:closed"}, client=ben)  # ben labels the row after that
        slip = self.log(text="Called", move="demo", due=self.day.isoformat(), person=self.a.pk, seen=self.seen(log_page))  # no "what"
        self.assertContains(slip, "Say what the next follow-up is")
        self.log(text="Called", move="demo", due=self.day.isoformat(), what="Ring", person=self.a.pk, seen=self.seen(slip))
        slip = self.post(self.edit_url, self.as_sent(edit_page, c0="", c1="", c2="", c3=""))  # every box emptied
        self.assertContains(slip, "Fill in at least one box.")
        self.post(self.edit_url, self.as_sent(slip, c0="Asha K", c1="", c2="", c3=""))
        lead = self.lead(1)
        self.assertEqual((lead.status, lead.data["Name"]), ("closed", "Asha"))
        self.assertFalse(Activity.objects.exists() or FollowUp.objects.exists())
        self.assertEqual(AuditLog.objects.filter(action="leads.conflict").count(), 2)

    def test_in_a_list_nobody_divided_the_last_change_wins(self):
        stale = self.seen(self.get(self.page))
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.one.pk}:closed"}, client=ben)
        self.log(move="demo", seen=stale)
        self.assertEqual(self.lead(1).status, "demo")


class AddAndEditTests(RecordBase):
    def test_add_a_lead_by_hand(self):
        page = self.get(self.add_url)
        for at, title in enumerate(self.type.columns):
            self.assertContains(page, f'<label>{title} <input type="text" name="c{at}"')
        self.assertContains(page, '<option value="" selected>Nobody</option>')  # a list nobody divided stays so
        other = ClientType.objects.create(name="Wind")
        sent = self.post(self.add_url, {
            "c0": " Cara ", "c2": "07911 000000", "region": self.uk.pk, "assigned": self.b.pk, "status": "demo",
            "number": 99, "client_type": other.pk, "sheet": 1, "data": "{}", "c9": "a new column",  # all ignored
        })
        new = Lead.objects.get(number=3)
        record = reverse("lead", args=[self.type.pk, new.pk])
        self.assertRedirects(sent, record, fetch_redirect_response=False)
        self.assertEqual((new.data, new.search), ({"Name": "Cara", "Number": "07911 000000"}, "cara\n07911 000000"))
        self.assertEqual(
            (new.client_type, new.region, new.assigned_to, new.sheet, new.status, new.status_changed_by, new.changed_by),
            (self.type, self.uk, self.b, None, "demo", self.a, self.a),
        )
        fresh = ClientType.objects.get(pk=self.type.pk)
        self.assertEqual((fresh.columns, fresh.last_number), (["Name", "Location", "Number", "Website"], 3))
        self.assertEqual(AuditLog.objects.get(action="lead.add").detail, f"client type {self.type.pk}: lead {new.pk} (No. 3)")
        page = self.get(record)
        self.assertIn("Added No. 3.", self.said(page))
        self.assertContains(page, "<dt>Sheet</dt><dd>Added by hand</dd>")
        found = self.get(self.url, {"q": "CARA", "assigned": ""})
        self.assertEqual([lead.number for lead, *_ in found.context["rows"]], [3])
        new.delete()
        self.post(self.add_url, {"c0": "Dev", "region": self.uk.pk})  # a deleted row's number never comes back
        self.assertEqual((self.lead(4).data, self.lead(4).assigned_to), ({"Name": "Dev"}, None))

    def test_add_refuses_wrong_input_and_writes_nothing(self):
        off = User.objects.create_user("cara", is_active=False)
        kent = ClientType.objects.create(name="Wind").regions.create(name="Kent")
        uk = self.uk.pk
        before = self.state()
        cases = [
            ({"region": uk}, "Fill in at least one box."),
            ({"c0": "   ", "c1": "", "region": uk}, "Fill in at least one box."),
            ({"c0": "Cara"}, "Choose a region."),
            ({"c0": "Cara", "region": kent.pk}, "That is not a choice on this page."),  # another client type's region
            ({"c0": "Cara", "region": uk, "status": "nope"}, "That is not a choice on this page."),
            ({"c0": "Cara", "region": uk, "assigned": off.pk}, "That is not a choice on this page."),
            ({"c0": "x" * (importer.MAX_CELL + 1), "region": uk}, "at most"),
            ({"c0": "Ca\x00ra", "region": uk}, "Null characters are not allowed."),
        ]
        for data, reason in cases:
            refused = self.post(self.add_url, data)
            self.assertEqual(refused.status_code, 200, str(data)[:80])
            self.assertContains(refused, reason, msg_prefix=str(data)[:80])
            self.assertEqual(self.state(), before, str(data)[:80])
        self.assertFalse(AuditLog.objects.filter(action="lead.add").exists())

    def test_a_lead_comes_only_into_a_list_with_columns_and_a_region(self):
        empty = ClientType.objects.create(name="Wind")
        url = reverse("lead_add", args=[empty.pk])
        self.assertContains(self.get(url), "Wind has no columns yet.")
        self.post(url, {"c0": "Zed"})
        ClientType.objects.filter(pk=empty.pk).update(columns=["Name"])
        page = self.get(url)
        self.assertContains(page, f'<a href="{reverse("setup", args=[empty.pk])}#regions">Add a region')
        self.assertNotContains(page, 'name="c0"')
        self.post(url, {"c0": "Zed", "region": self.uk.pk})  # this client type has no region of its own
        self.assertFalse(Lead.objects.filter(client_type=empty).exists())

    def test_edit_the_cells_the_label_the_region_and_the_person(self):
        kent = self.type.regions.create(name="Kent")
        page = self.get(self.edit_url)
        self.assertContains(page, '<input type="text" name="c0" value="Asha"')
        boxes = self.as_sent(page, c0="Asha K", c3="", region=kent.pk, assigned=self.b.pk, status="closed")
        sent = self.post(self.edit_url, {**boxes, "number": 99, "client_type": 1, "sheet": "", "c9": "new"})
        self.assertRedirects(sent, self.page, fetch_redirect_response=False)
        lead = self.lead(1)  # still No. 1, still in this client type: the extra fields were ignored
        self.assertEqual(lead.data, {"Name": "Asha K", "Location": "Kent", "Number": "07911 123456"})
        self.assertEqual(lead.search, "asha k\nkent\n07911 123456")
        self.assertEqual(
            (lead.region, lead.assigned_to, lead.status, lead.status_changed_by, lead.changed_by, lead.sheet),
            (kent, self.b, "closed", self.a, self.a, self.one.sheet),
        )
        self.assertEqual(
            AuditLog.objects.get(action="lead.edit").detail,
            f"client type {self.type.pk}: lead {lead.pk} (No. 1): cells, label, region, person",
        )
        self.assertNotIn("Asha", " ".join(AuditLog.objects.values_list("detail", flat=True)))
        self.assertIn("Saved the changes.", self.said(self.get(self.page)))

        self.post(self.edit_url, self.cells())  # the same again
        self.assertIn("Nothing changed", self.said(self.get(self.page)))
        self.assertEqual(AuditLog.objects.filter(action="lead.edit").count(), 1)
        self.post(self.edit_url, self.as_sent(self.get(self.edit_url), status="", assigned=""))
        lead = self.lead(1)
        self.assertEqual((lead.status, lead.assigned_to), ("", None))
        self.assertTrue(AuditLog.objects.filter(action="lead.edit", detail__endswith=": label, person").exists())

    def test_saving_writes_only_the_boxes_changed_on_the_page(self):
        """What someone else changed after the edit page was opened stays: only the boxes changed there are written."""
        page = self.get(self.edit_url)
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.one.pk}:closed"}, client=ben)  # ben labels the row
        self.post(self.edit_url, self.as_sent(self.get(self.edit_url, client=ben), c1="Leeds"), client=ben)  # and moves it
        self.post(self.edit_url, self.as_sent(page, c0="Asha K"))  # asha changes the name on her older page
        lead = self.lead(1)
        self.assertEqual(lead.data, {"Name": "Asha K", "Location": "Leeds", "Number": "07911 123456", "Website": "https://example.com"})
        self.assertEqual((lead.status, lead.status_changed_by), ("closed", self.b))
        self.assertEqual(AuditLog.objects.get(action="lead.edit", actor=self.a).detail, f"client type {self.type.pk}: lead {lead.pk} (No. 1): cells")

    def test_an_untouched_cell_with_line_breaks_is_no_change(self):
        Lead.objects.filter(pk=self.one.pk).update(data={**self.one.data, "Location": "Line 1\nLine 2"})
        page = self.get(self.edit_url)
        self.assertContains(page, ">\nLine 1\nLine 2</textarea>")
        before = self.state()
        self.post(self.edit_url, self.as_sent(page))  # unchanged, as a browser sends it: the line break as CRLF
        self.assertIn("Nothing changed", self.said(self.get(self.page)))
        self.assertEqual(self.state(), before)
        self.assertFalse(AuditLog.objects.filter(action="lead.edit").exists())

    def test_a_lead_added_by_hand_is_nobodys_until_the_list_is_divided(self):
        """Given to me by default would divide a list nobody divided (services.is_divided)."""
        self.assertContains(self.get(self.add_url), '<option value="" selected>Nobody</option>')
        self.post(self.add_url, {"c0": "Cara", "region": self.uk.pk, "assigned": ""})  # as sent with the default
        self.assertEqual((self.lead(3).assigned_to, self.get(self.url).status_code), (None, 200))  # still Everyone
        Lead.objects.filter(pk=self.one.pk).update(assigned_to=self.b)  # divided now
        self.assertContains(self.get(self.add_url), f'<option value="{self.a.pk}" selected>asha</option>')

    def test_edit_refuses_wrong_input_and_keeps_a_switched_off_holder(self):
        off = User.objects.create_user("cara", is_active=False)
        Lead.objects.filter(pk=self.one.pk).update(assigned_to=off)
        page = self.get(self.edit_url)
        self.assertContains(page, f'<option value="{off.pk}" selected>cara (switched off)</option>')
        before = self.state()
        kent = ClientType.objects.create(name="Wind").regions.create(name="Kent")
        for change in (
            {"c0": "", "c1": "", "c2": "", "c3": ""},
            {"region": kent.pk},
            {"region": ""},
            {"status": "nope"},
            {"assigned": "99999"},
            {"c1": "x" * (importer.MAX_CELL + 1)},
        ):
            refused = self.post(self.edit_url, self.cells(**change))
            self.assertEqual(refused.status_code, 200, str(change)[:80])
            self.assertEqual(self.state(), before, str(change)[:80])
        self.post(self.edit_url, self.cells(c1="Leeds"))  # a cell changes, the row stays with cara
        self.assertEqual((self.lead(1).data["Location"], self.lead(1).assigned_to), ("Leeds", off))
