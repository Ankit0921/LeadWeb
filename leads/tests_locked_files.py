"""Build 12 review: the lock of one file on the paths the first round missed. A row moved out of a locked file into
another region, the walk down a list and the "on it" beat, a Log or Edit refused while typed, follow-ups on Your
day, the Divide counts and messages, a give by number, the label row's tabs and a file of another region."""

import datetime

from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from . import presence
from .models import Activity, AuditLog, ClientType, FollowUp, Label, Lead
from .tests_files import FileBase


class LockedFilePathTests(FileBase):
    def test_deleting_a_region_that_holds_a_moved_row_of_a_locked_file_is_refused(self):
        moved = {"scope": "selected", "ids": [self.lead(1).pk], "region": str(self.leeds.pk), "bulk": "1", "qs": "assigned="}
        self.post(self.url, moved)  # No. 1 of Kent · Data 1 now lives in Leeds; its file stays Kent · Data 1
        self.lock(self.d1)
        self.post(reverse("type_delete", args=[self.type.pk]), {"what": str(self.leeds.pk), "name": "Solar"}, self.ben)
        self.assertIn("Kent · Data 1 is locked. Unlock it first. Nothing was deleted.", self.said(self.ben))
        self.assertEqual(Lead.objects.count(), 7)

    def test_next_lead_skips_a_locked_file_and_a_beat_there_makes_no_new_claim(self):
        here = reverse("here", args=[self.type.pk, self.lead(3).pk])
        self.post(here, {"first": "1"}, self.ben)  # ben was on No. 3 before its file was locked
        self.lock(self.d2)  # No. 3 to 5
        reply = self.get(reverse("lead_next", args=[self.type.pk, self.lead(2).pk]), {"qs": "assigned="})
        self.assertTrue(reply["Location"].startswith(reverse("lead", args=[self.type.pk, self.lead(6).pk])), reply["Location"])
        beat = self.post(here, {}, self.ben)
        self.assertTrue(beat.json()["mine"])  # the page goes on; its Save is refused with what was typed (below)
        self.assertTrue(self.post(reverse("here", args=[self.type.pk, self.lead(4).pk]), {}, self.ben).json()["mine"])
        locked = [self.lead(n).pk for n in (3, 4, 5)]
        self.assertEqual(list(presence.holders(locked)), locked[:1])  # the claim from before the lock is kept; none is made

    def test_a_log_or_edit_pressed_after_the_file_was_locked_comes_back_with_what_was_typed(self):
        one, qs = self.lead(1), "assigned=&tab=unlabeled"
        self.lock(self.d1, client=self.ben)
        typed = {"kind": "call", "result": "spoke", "text": "Wants a quote", "summary": "Pasted from Sonetel",
                 "what": "Send the quote", "back": "leads", "qs": qs}
        log = self.post(reverse("lead", args=[self.type.pk, one.pk]), typed)
        self.assertEqual(log.status_code, 200)
        for words in ("Kent · Data 1 locked by ben on", "Nothing was saved.", "Wants a quote", "Pasted from Sonetel",
                      "Send the quote", '<input type="hidden" name="qs" value="assigned=&amp;tab=unlabeled">', "Next lead →"):
            self.assertContains(log, words)
        self.assertContains(log, " data-lost data-typed>")  # no beat, no redrawing over it, "Leave it?" before a move
        self.assertContains(log, "<button>Save</button>")  # pressed again once the file is unlocked
        edit = self.post(reverse("lead_edit", args=[self.type.pk, one.pk]), {"c0": "Typed name", "region": str(self.kent.pk),
                                                                               "back": "leads", "qs": qs})
        self.assertEqual(edit.status_code, 200)
        for words in ("Kent · Data 1 locked by ben on", "Typed name", '<input type="hidden" name="back" value="leads">'):
            self.assertContains(edit, words)
        self.assertNotContains(edit, "data-here")
        take = reverse("lead_take", args=[self.type.pk, one.pk])  # Take over under a refused form: the same
        self.assertContains(self.post(take, typed), "Wants a quote")
        self.assertIn("back=leads", self.post(take, {"back": "leads", "qs": qs})["Location"])  # without boxes: the way back
        self.assertEqual((Activity.objects.count(), self.lead(1).data), (0, {"Name": "A1"}))
        self.assertFalse(presence.holders([one.pk]))

    def test_your_day_and_the_follow_ups_page_show_a_locked_files_follow_up_as_locked_and_a_press_stays_there(self):
        one = self.lead(1)
        fu = FollowUp.objects.create(lead=one, user=self.a, due=timezone.localdate(), what="Ring back")
        done = reverse("followup_done", args=[self.type.pk, one.pk, fu.pk])
        self.lock(self.d1)
        for page in (self.get(reverse("home")), self.get(reverse("followups"), {"whose": "me"})):
            self.assertContains(page, "Ring back")
            self.assertContains(page, "🔒 Locked")
            self.assertNotContains(page, done)
        reply = self.post(done, {"back": "home"})
        self.assertEqual(reply["Location"], reverse("home"))
        self.assertIn("Kent · Data 1 locked by asha on", self.said())
        self.assertIsNone(FollowUp.objects.get(pk=fu.pk).done_at)

    def test_divide_is_not_offered_when_every_unlabeled_row_is_in_a_locked_file(self):
        Lead.objects.exclude(sheet=self.d1).update(status="demo")
        Lead.objects.filter(number=2).update(assigned_to=self.b)  # a divided list
        self.lock(self.d1)
        table = self.table()
        self.assertNotContains(table, 'value="split"')  # neither the one-press button nor the Divide box's form
        self.assertContains(table, "Divided: no unlabeled rows are left (2 more in locked files).")
        setup = self.get(reverse("setup", args=[self.type.pk]))
        self.assertNotContains(setup, 'value="split"')
        self.assertContains(setup, "Every unlabeled row is in a locked file")

    def test_after_a_divide_the_shares_count_only_rows_outside_locked_files(self):
        Lead.objects.filter(sheet=self.d2).update(assigned_to=self.a)  # asha holds No. 3 to 5
        self.lock(self.d2)
        self.post(reverse("allocate", args=[self.type.pk]), {"mode": "split", f"pick_{self.a.pk}": "on", f"pick_{self.b.pk}": "on"})
        self.assertIn("Unlabeled rows now: asha 2, ben 2. Each person's list opens on their own rows. 3 rows of locked "
                      "files were left as they are.", self.said())
        self.assertContains(self.table(), "Divided: asha 2 left · ben 2 left (3 more in locked files).")

    def test_a_give_by_number_counts_only_the_locked_rows_it_stepped_over(self):
        allocate = reverse("allocate", args=[self.type.pk])
        Lead.objects.filter(number=1).update(assigned_to=self.a)  # not free: a give of free rows never looks at it
        self.lock(self.d1)  # No. 1-2, above
        self.lock(self.leeds.sheets.get())  # No. 6-7, below
        self.post(allocate, {"mode": "count", f"count_{self.b.pk}": 1})
        self.assertIn("Gave 1 rows (No. 3 to 3) to ben. Each person now has a pin on their home page. 1 row of a locked "
                      "file was left as it is.", self.said())
        self.post(allocate, {"mode": "count", f"count_{self.b.pk}": 1, "start": "bottom"})
        self.assertIn("(No. 5 to 5) to ben. Each person now has a pin on their home page. 2 rows of locked files were "
                      "left as they are.", self.said())

    def test_a_row_of_a_locked_file_says_why_its_label_box_is_off(self):
        self.lock(self.d1)
        table = self.table()
        self.assertContains(table, '<small title="Kent · Data 1 is locked: its rows cannot be changed">🔒</small>', count=2)


class TabFilterTests(FileBase):
    def test_a_region_chosen_while_a_file_of_another_region_is_open_shows_that_region(self):
        page = self.table(region=self.leeds.pk, sheet=self.d1.pk)
        self.assertEqual(self.numbers(page), [6, 7])
        self.assertNotContains(page, "<small>Kent · Data 1</small>")
        self.assertNotContains(page, reverse("file_lock", args=[self.type.pk, self.d1.pk]))
        self.assertContains(page, "<th>No.</th>")

    def test_a_label_chosen_on_the_unlabeled_tab_lists_that_labels_rows(self):
        Lead.objects.filter(number__in=[1, 3]).update(status="demo")
        page = self.table(tab="unlabeled", status="demo")
        self.assertEqual(self.numbers(page), [1, 3])
        self.assertContains(page, 'class="on" aria-current="page"><i class="dot c-blue" aria-hidden="true"></i>Demo <span>2</span>')

    def test_a_label_cannot_be_named_all(self):
        self.post(reverse("labels"), {"new-name": "All", "new-colour": "red"})
        self.assertFalse(Label.objects.filter(name__iexact="all").exists())


class SecondReviewTests(FileBase):
    """The second review round of build 12."""

    def here(self, number, client=None, **data):
        return self.post(reverse("here", args=[self.type.pk, self.lead(number).pk]), data, client).json()

    def test_a_take_over_before_the_lock_is_told_at_a_beat_during_it(self):
        self.here(1, first="1")  # asha is on No. 1
        self.post(reverse("lead_take", args=[self.type.pk, self.lead(1).pk]), {}, self.ben)
        self.lock(self.d1, client=self.ben)  # before asha's next beat
        beat = self.here(1)
        self.assertEqual((beat["mine"], beat["name"], beat["taken"]), (False, "ben", True))  # her page goes lost

    def test_a_lock_keeps_the_claim_of_a_page_open_before_it_and_makes_none(self):
        self.here(1, first="1")  # asha is typing on No. 1
        self.lock(self.d1, client=self.ben)
        self.assertTrue(self.here(1)["mine"])  # her page beats on through the lock
        self.assertTrue(self.here(2, self.ben)["mine"])  # a beat on a free lead of the file makes no claim
        self.lock(self.d1, "unlock", client=self.ben)
        self.assertEqual(list(presence.holders([self.lead(1).pk, self.lead(2).pk])), [self.lead(1).pk])
        beat = self.here(1, self.ben, first="1")  # opened by someone else just after the unlock
        self.assertEqual((beat["mine"], beat["name"]), (False, "asha"))

    def test_a_delete_that_reaches_only_rows_of_locked_files_deletes_nothing_and_says_so(self):
        self.lock(self.d1)
        ticked = [self.lead(n).pk for n in (1, 2)]
        delete = {"scope": "selected", "ids": ticked, "confirm_delete": "DELETE", "delete": "1", "qs": "assigned="}
        self.post(self.url, delete, self.ben)
        self.assertIn("Nothing was deleted. 2 rows of locked files were left as they are.", self.said(self.ben))
        self.assertEqual(Lead.objects.count(), 7)
        self.assertFalse(AuditLog.objects.filter(action="leads.delete").exists())

    def test_a_locked_file_with_no_rows_keeps_its_tab_so_it_can_be_unlocked(self):
        file = self.leeds.sheets.get()
        Lead.objects.filter(sheet=file).delete()  # every row of Leeds · Data 1 went, then it was locked
        self.lock(file)
        leeds = self.table(region=self.leeds.pk)
        self.assertContains(leeds, f"region={self.leeds.pk}&amp;sheet={file.pk}\">🔒 Data 1 <span>0</span></a>")
        opened = self.table(region=self.leeds.pk, sheet=file.pk)
        self.assertContains(opened, '<button name="do" value="unlock" class="button ghost">Unlock Data 1</button>')

    def test_the_left_menu_marks_the_label_the_table_shows(self):
        Lead.objects.filter(number__in=[1, 3]).update(status="demo")
        demo = f'href="{self.url}?tab=labeled&amp;status=demo&amp;assigned=" class="on" aria-current="page"'
        for tab in ("unlabeled", "all"):  # the Label box chose Demo on that tab: the table lists Demo rows
            page = self.table(tab=tab, status="demo")
            self.assertContains(page, demo)
            self.assertContains(page, '<details class="labels" open>')
            self.assertNotContains(page, f'href="{self.url}?tab={tab}&amp;assigned=" class="on"')

    def test_next_lead_reads_on_through_a_locked_file_and_save_says_when_the_rest_is_locked(self):
        self.lock(self.d2)  # No. 3 to 5
        locked = f"region={self.kent.pk}&sheet={self.d2.pk}&assigned="
        reply = self.get(reverse("lead_next", args=[self.type.pk, self.lead(3).pk]), {"qs": locked})
        self.assertTrue(reply["Location"].startswith(reverse("lead", args=[self.type.pk, self.lead(4).pk])), reply["Location"])
        self.assertEqual(presence.holders([self.lead(4).pk]), {})  # read only: nobody's
        kent = f"region={self.kent.pk}&assigned="
        self.post(reverse("lead", args=[self.type.pk, self.lead(2).pk]), {"kind": "call", "text": "Rang", "back": "leads", "qs": kent})
        self.assertIn("That was the last lead in this list outside locked files.", self.said())

    def test_a_log_or_edit_refused_by_a_file_lock_saves_once_it_is_unlocked(self):
        one = self.lead(1)
        self.lock(self.d1, client=self.ben)
        typed = {"kind": "call", "result": "spoke", "text": "Wants a quote"}
        log = self.post(reverse("lead", args=[self.type.pk, one.pk]), typed)
        self.assertContains(log, "When it is unlocked, press Save again: what you typed stays here.")
        self.assertContains(log, "<button>Save</button>")
        self.assertContains(log, " data-typed")  # nav.js asks "Leave it?" before a move throws it away
        edit_url = reverse("lead_edit", args=[self.type.pk, one.pk])
        edit = self.post(edit_url, {"c0": "Typed name", "region": str(self.kent.pk)})
        self.assertContains(edit, "<button>Save changes</button>")
        self.assertContains(edit, " data-typed")
        self.lock(self.d1, "unlock", client=self.ben)
        self.assertEqual(self.post(reverse("lead", args=[self.type.pk, one.pk]), typed).status_code, 302)
        self.assertEqual(Activity.objects.get().text, "Wants a quote")
        self.assertEqual(self.post(edit_url, {"c0": "Typed name", "region": str(self.kent.pk)}).status_code, 302)
        self.assertEqual(self.lead(1).data, {"Name": "Typed name"})

    def test_any_region_chosen_with_a_file_open_shows_every_region(self):
        page = self.table(region="", sheet=self.d1.pk)  # the Region box set to "Any region" on Kent · Data 1
        self.assertEqual(self.numbers(page), [1, 2, 3, 4, 5, 6, 7])
        self.assertNotContains(page, "<small>Kent · Data 1</small>")
        self.assertEqual(self.numbers(self.table(sheet=self.d1.pk)), [1, 2])  # a file chosen alone keeps its region

    def test_your_day_and_the_follow_ups_page_list_workable_follow_ups_before_locked_ones(self):
        today = timezone.localdate()
        FollowUp.objects.bulk_create(
            FollowUp(lead=self.lead(1), user=self.a, due=today - datetime.timedelta(days=n), what=f"Locked {n}") for n in range(2, 10)
        )
        FollowUp.objects.create(lead=self.lead(3), user=self.a, due=today, what="Ring today")
        FollowUp.objects.create(lead=self.lead(4), user=self.a, due=today - datetime.timedelta(days=1), what="Ring late")
        self.lock(self.d1)
        home = self.get(reverse("home"))
        self.assertEqual([item.what for item, *_ in home.context["day"]["lines"]][:2], ["Ring late", "Ring today"])
        overdue = self.get(reverse("followups"), {"tab": "overdue", "whose": "me"})
        self.assertEqual([item.what for item, *_ in overdue.context["lines"]][0], "Ring late")


class ThirdReviewTests(FileBase):
    """The third review round of build 12."""

    def here(self, number, client=None, **data):
        return self.post(reverse("here", args=[self.type.pk, self.lead(number).pk]), data, client).json()

    def test_the_page_take_over_draws_with_what_was_typed_is_marked_typed(self):
        page = self.post(reverse("lead_take", args=[self.type.pk, self.lead(1).pk]), {"kind": "call", "text": "Wants a quote"})
        self.assertContains(page, "Wants a quote")
        self.assertContains(page, " data-typed>")  # nav.js asks "Leave it?", live.js draws nothing over it

    def test_the_unlock_link_of_a_refused_log_opens_in_a_new_tab_so_the_typed_text_stays(self):
        self.lock(self.d1, client=self.ben)
        unlock = f"{self.url}?region={self.kent.pk}&amp;sheet={self.d1.pk}&amp;assigned="
        log = self.post(reverse("lead", args=[self.type.pk, self.lead(1).pk]), {"kind": "call", "text": "Wants a quote"})
        self.assertContains(log, f'<a href="{unlock}" target="_blank" rel="noopener">')
        self.assertContains(self.get(reverse("lead", args=[self.type.pk, self.lead(1).pk])), f'<a href="{unlock}">')

    def test_a_file_opened_without_its_region_shows_that_region_so_the_next_filter_keeps_the_file(self):
        page = self.table(sheet=self.d2.pk)  # an address from before build 12's region tabs
        self.assertContains(page, f'<option value="{self.kent.pk}" selected>Kent</option>')
        self.assertEqual(self.numbers(page), [3, 4, 5])
        self.assertEqual(self.numbers(self.table(sheet=self.d2.pk, region=self.kent.pk, q="b")), [3, 4, 5])  # the bar's next send

    def test_a_take_over_saved_before_the_lock_is_still_told_at_a_beat_during_it(self):
        self.here(1, first="1")  # asha is on No. 1
        self.post(reverse("lead_take", args=[self.type.pk, self.lead(1).pk]), {}, self.ben)
        presence.release(self.lead(1).pk, self.b)  # ben saved and moved on
        self.lock(self.d1, client=self.ben)
        beat = self.here(1)
        self.assertEqual((beat["mine"], beat["name"], beat["taken"]), (False, "ben", True))

    def test_follow_ups_of_a_locked_client_type_come_after_workable_ones(self):
        today = timezone.localdate()
        wind = ClientType.objects.create(name="Wind", columns=["Name"])
        free = Lead.objects.create(client_type=wind, number=1, data={"Name": "W1"}, region=wind.regions.create(name="Kent"))
        FollowUp.objects.bulk_create(
            FollowUp(lead=self.lead(1), user=self.a, due=today - datetime.timedelta(days=n), what=f"Locked {n}") for n in range(2, 10)
        )
        FollowUp.objects.create(lead=free, user=self.a, due=today - datetime.timedelta(days=1), what="Ring late")
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)  # the list, no file
        self.assertEqual(self.get(reverse("home")).context["day"]["lines"][0][0].what, "Ring late")
        overdue = self.get(reverse("followups"), {"tab": "overdue", "whose": "me"})
        self.assertEqual(overdue.context["lines"][0][0].what, "Ring late")


class FourthReviewTests(FileBase):
    """The fourth review round of build 12: what was typed survives a lock of the whole list, and Remove keeps the
    follow-up that brought the person to the lead."""

    def test_a_log_take_over_or_edit_refused_by_a_lock_of_the_whole_list_comes_back_with_what_was_typed(self):
        one, setup = self.lead(1), reverse("setup", args=[self.type.pk])
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.b)  # while asha typed
        typed = {"kind": "call", "result": "spoke", "text": "Wants a quote", "summary": "Pasted from Sonetel", "back": "leads", "qs": "assigned="}
        for sent in (typed, {**typed, "no_answer": "1"}):
            log = self.post(reverse("lead", args=[self.type.pk, one.pk]), sent)
            self.assertEqual(log.status_code, 200)
            for words in ("Locked by ben on", "Nothing was saved. When it is unlocked, press Save again: what you typed stays here.",
                          "Wants a quote", "Pasted from Sonetel", " data-lost data-typed>", "<button>Save</button>",
                          f'<a href="{setup}#lock" target="_blank" rel="noopener">'):
                self.assertContains(log, words)
        take = reverse("lead_take", args=[self.type.pk, one.pk])
        self.assertContains(self.post(take, typed), "Wants a quote")
        self.assertIn("back=leads", self.post(take, {"back": "leads", "qs": "assigned="})["Location"])  # without boxes: the way back
        edit = self.post(reverse("lead_edit", args=[self.type.pk, one.pk]), {"c0": "Typed name", "region": str(self.kent.pk)})
        self.assertEqual(edit.status_code, 200)
        for words in ("Locked by ben on", "Typed name", f'<a href="{setup}#lock" target="_blank" rel="noopener">'):
            self.assertContains(edit, words)
        self.assertNotContains(edit, "data-here")  # no "on it" beat on a locked list
        self.assertEqual((Activity.objects.count(), self.lead(1).data, list(presence.holders([one.pk]))), (0, {"Name": "A1"}, []))
        self.assertFalse(AuditLog.objects.filter(action__in=["lead.log", "lead.take", "lead.edit"]).exists())
        self.assertNotContains(self.get(reverse("lead", args=[self.type.pk, one.pk])), 'name="text"')  # looking: no Log form
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=None, locked_by=None)
        self.assertEqual(self.post(reverse("lead", args=[self.type.pk, one.pk]), typed).status_code, 302)  # Save again
        self.assertEqual(Activity.objects.get().text, "Wants a quote")

    def test_remove_keeps_the_follow_up_that_brought_the_person_from_your_day_ticked(self):
        one, today = self.lead(1), timezone.localdate()
        ring = FollowUp.objects.create(lead=one, user=self.a, due=today, what="Ring back")
        old = FollowUp.objects.create(lead=one, user=self.a, due=today, what="Old plan")
        page = self.get(reverse("lead", args=[self.type.pk, one.pk]), {"fu": ring.pk, "back": "home"})
        removed = self.post(reverse("followup_remove", args=[self.type.pk, one.pk, old.pk]), {"back": "lead", "qs": page.context["came"]})
        self.assertEqual(removed["Location"], f"{reverse('lead', args=[self.type.pk, one.pk])}?back=home&qs=&fu={ring.pk}")
        self.assertEqual(self.get(removed["Location"]).context["form"]["done"].value(), [ring.pk])  # still ticked as done
        junk = self.post(reverse("followup_remove", args=[self.type.pk, one.pk, ring.pk]), {"back": "lead", "qs": "fu=https://x.example"})
        self.assertEqual(junk["Location"], reverse("lead", args=[self.type.pk, one.pk]))  # X03: a fixed address

    def test_an_edit_refused_by_a_file_lock_offers_its_unlock_in_a_new_tab_so_the_typed_text_stays(self):
        self.lock(self.d1, client=self.ben)
        unlock = f"{self.url}?region={self.kent.pk}&amp;sheet={self.d1.pk}&amp;assigned="
        edit = reverse("lead_edit", args=[self.type.pk, self.lead(1).pk])
        refused = self.post(edit, {"c0": "Typed name", "region": str(self.kent.pk)})
        self.assertContains(refused, f'<a href="{unlock}" target="_blank" rel="noopener">')
        self.assertContains(refused, "(in a new tab: what you typed stays here)")
        self.assertContains(self.get(edit), f'<a href="{unlock}">')


class FifthReviewTests(FileBase):
    """The fifth review round of build 12: a lock of the whole list makes no "on it" claim, as a file's lock makes
    none, and a Done or Remove refused by a lock goes on to no next lead, so it claims none."""

    def test_a_lock_of_the_whole_list_makes_no_claim_on_the_walk_a_beat_or_a_second_press(self):
        one, three = self.lead(1), self.lead(3)
        self.post(reverse("here", args=[self.type.pk, one.pk]), {"first": "1"}, self.ben)  # ben was on No. 1 before the lock
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=timezone.now(), locked_by=self.a)
        walked = self.get(reverse("lead_next", args=[self.type.pk, one.pk]), {"qs": "assigned="}, self.ben)
        self.assertTrue(walked["Location"].startswith(reverse("lead", args=[self.type.pk, self.lead(2).pk])), walked["Location"])
        self.assertTrue(self.post(reverse("here", args=[self.type.pk, self.lead(4).pk]), {}, self.ben).json()["mine"])
        cache.set(f"log-once:{self.b.pk}:saved", True)  # a second press of a Save that went through before the lock
        again = self.post(reverse("lead", args=[self.type.pk, three.pk]),
                          {"kind": "call", "text": "x", "once": "saved", "back": "leads", "qs": "assigned="}, self.ben)
        self.assertTrue(again["Location"].startswith(reverse("lead", args=[self.type.pk, self.lead(4).pk])), again["Location"])
        everyone = [self.lead(n).pk for n in range(1, 8)]
        self.assertEqual(list(presence.holders(everyone)), [one.pk])  # the claim from before the lock is kept; none is made
        ClientType.objects.filter(pk=self.type.pk).update(locked_at=None, locked_by=None)
        self.get(reverse("lead_next", args=[self.type.pk, one.pk]), {"qs": "assigned="}, self.ben)
        self.assertEqual(list(presence.holders(everyone)), [one.pk, self.lead(2).pk])  # unlocked, the walk claims again

    def test_a_done_or_remove_refused_by_a_file_lock_claims_no_next_lead(self):
        two = self.lead(2)  # the last row of Kent · Data 1; No. 3 opens Kent · Data 2
        item = FollowUp.objects.create(lead=two, user=self.b, due=timezone.localdate(), what="Ring back")
        self.lock(self.d1)
        everyone = [self.lead(n).pk for n in range(1, 8)]
        for name in ("followup_done", "followup_remove"):
            refused = self.post(reverse(name, args=[self.type.pk, two.pk, item.pk]), {"back": "leads", "qs": "assigned="}, self.ben)
            self.assertTrue(refused["Location"].startswith(reverse("lead", args=[self.type.pk, two.pk])), refused["Location"])
            self.assertIn("back=leads", refused["Location"])  # its page, still knowing the table
            self.assertFalse(presence.holders(everyone))
        self.assertTrue(FollowUp.objects.filter(pk=item.pk, done_at=None).exists())
        self.lock(self.d1, "unlock")
        done = self.post(reverse("followup_done", args=[self.type.pk, two.pk, item.pk]), {"back": "leads", "qs": "assigned="}, self.ben)
        self.assertTrue(done["Location"].startswith(reverse("lead", args=[self.type.pk, self.lead(3).pk])), done["Location"])
        self.assertEqual(list(presence.holders(everyone)), [self.lead(3).pk])  # a Done that went through goes on as before
