"""Acceptance tests by the independent tester, who did not write the application.

They cover what the two build specs (Task A: login, server, import/export; Task B: lead table and Divide)
promise but the developers' own tests left open, and they try to break the new behaviour with odd input.
A test that fails here is a defect in the application, not in the test: see the tester's report.

In owners() strings each letter is the holder of one row, in row order, and "-" is nobody.
"""

import datetime
import re
from unittest import mock

from axes.models import AccessAttempt
from django.contrib.sessions.models import Session
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from leadweb.security import lockout_key

from . import services
from .models import AuditLog, ClientType, Lead, Pin
from .tests import CSV, LOGIN, PASSWORD, Base, User
from .tests_divide import DivideBase

NEW_PASSWORD = "another long phrase 9"  # test accounts only
NEW_PASSWORDS = {"new_password1": NEW_PASSWORD, "new_password2": NEW_PASSWORD}


class LoginAcceptance(Base):
    def setUp(self):
        super().setUp()
        self.client.logout()

    def login(self, username="asha", password="wrong", **extra):
        return self.client.post(LOGIN, {"username": username, "password": password}, secure=True, **extra)

    def assertLoggedIn(self, response):
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.client.logout()

    def test_a_wrong_password_during_the_lock_does_not_restart_the_hour(self):  # A1
        for _ in range(5):
            self.login()
        locked_at = timezone.now() - datetime.timedelta(minutes=59)
        AccessAttempt.objects.update(attempt_time=locked_at)
        page = self.login()  # wrong again, while locked
        self.assertContains(page, "This username is locked for 1 hour.", status_code=429)
        self.assertContains(page, "press New password next to your name", status_code=429)
        self.assertEqual(AccessAttempt.objects.get().attempt_time, locked_at)
        AccessAttempt.objects.update(attempt_time=timezone.now() - datetime.timedelta(minutes=61))
        self.assertContains(self.login(), "Wrong username or password.")  # the hour is over: counted from one again
        self.assertEqual(AccessAttempt.objects.get().failures_since_start, 1)
        self.assertLoggedIn(self.login(password=PASSWORD))

    def test_the_ceiling_per_address_counts_right_passwords_too_and_ends_with_the_hour(self):  # A2
        home, other = {"REMOTE_ADDR": "192.168.1.50"}, {"REMOTE_ADDR": "192.168.1.51"}
        with mock.patch("leadweb.security.time") as clock:  # held still, so no new hour can start halfway
            clock.time.return_value = 1_000_000.0
            self.assertEqual({self.login(f"guess{n}", **home).status_code for n in range(30)}, {200})
            self.assertEqual(self.login("asha", PASSWORD, **home).status_code, 429)
            self.assertEqual(self.login("guess", **other).status_code, 200)  # another device is not held back
            clock.time.return_value += 3600
            self.assertLoggedIn(self.login("asha", PASSWORD, **home))

    def test_spaces_another_spelling_or_another_browser_cannot_dodge_the_lock(self):  # A3
        for n, typed in enumerate(["ben", " ben", "ben ", "ｂｅｎ", "ben"]):  # the form reads each as "ben"
            self.login(typed, HTTP_USER_AGENT=f"browser {n}")
        self.assertEqual(self.login("ben", PASSWORD).status_code, 429)
        self.assertEqual(set(AccessAttempt.objects.values_list("username", flat=True)), {lockout_key("ben")})

    def test_a_right_login_clears_the_count_and_a_lock_holds_one_username_only(self):  # A3
        for _ in range(2):  # four wrong tries, then the right password, twice: locked if the first four still counted
            for _ in range(4):
                self.login("ben")
            self.assertLoggedIn(self.login("ben", PASSWORD))
        for _ in range(5):
            self.login("ben")
        self.assertEqual(self.login("ben", PASSWORD).status_code, 429)
        self.assertLoggedIn(self.login("asha", PASSWORD))  # same device, other person

    def test_a_password_typed_as_username_does_not_reach_the_log_file_either(self):  # A3
        secret = "MySecretPassw0rd!"
        with self.assertLogs(level="INFO") as written:  # everything the server would write to its log file
            for _ in range(6):
                self.login(secret, "anything")
        self.assertNotIn(secret, "\n".join(written.output))
        self.assertEqual(lockout_key(secret), salted_hmac("leadweb.lockout", secret, algorithm="sha256").hexdigest())
        self.assertEqual(lockout_key(None), lockout_key(""))  # a login post without a username must not crash

    def test_new_password_unlocks_a_username_that_was_typed_in_another_spelling(self):  # A3
        zoe = User.objects.create_user("zoë", password=PASSWORD)
        for _ in range(5):
            self.login("zoë")  # the same name typed as e + two dots; Django reads both as one name
        self.assertEqual(self.login("zoë", PASSWORD).status_code, 429)
        self.assertEqual(AccessAttempt.objects.get().username, lockout_key("zoë"))
        self.client.force_login(self.a)
        self.post(reverse("user_password", args=[zoe.pk]), NEW_PASSWORDS)
        self.client.logout()
        self.assertLoggedIn(self.login("zoë", NEW_PASSWORD))


class SignedOutAcceptance(Base):
    def state(self):
        ben = User.objects.get(pk=self.b.pk)
        return (
            list(Lead.objects.values_list("number", "status", "assigned_to", "region")),
            [ClientType.objects.count(), self.type.regions.count(), Pin.objects.count(), User.objects.count()],
            [ben.is_active, ben.password, AuditLog.objects.count()],
        )

    def test_a_signed_out_click_on_any_button_goes_to_login_says_so_and_changes_nothing(self):  # A4
        self.do_import()
        Lead.objects.filter(number=1).update(assigned_to=self.b)
        pin = Pin.objects.create(client_type=self.type, user=self.a, created_by=self.b, n_from=1, n_to=1, count=1)
        region, pk = self.type.regions.create(name="Kent"), self.type.pk
        posts = {
            reverse("home"): {"name": "Wind"},
            self.url: {"quick": f"{self.lead(1).pk}:closed"},
            f"{self.url}?assigned=me": {"scope": "all", "qs": "", "confirm_delete": "DELETE", "delete": "1"},
            reverse("import", args=[pk]): {"file": SimpleUploadedFile("x.csv", CSV), "nonce": "n", "new_region": "UK"},
            reverse("allocate", args=[pk]): {"mode": "split", f"pick_{self.a.pk}": "on", "back": "leads"},
            reverse("copy", args=[pk]): {"scope": "all"},
            reverse("download", args=[pk]): {"scope": "all"},
            reverse("pin_remove", args=[pin.pk]): {},
            reverse("region_add", args=[pk]): {"name": "Leeds"},
            reverse("region_delete", args=[pk, region.pk]): {},
            reverse("users"): {"username": "eve", "password1": PASSWORD, "password2": PASSWORD},
            reverse("user_active", args=[self.b.pk]): {"active": "0"},
            reverse("user_password", args=[self.b.pk]): NEW_PASSWORDS,
            reverse("password"): {"old_password": PASSWORD, **NEW_PASSWORDS},
        }
        self.client.logout()
        before = self.state()
        for url, data in posts.items():
            browser = Client()
            lost = self.post(url, data, client=browser)
            self.assertEqual((lost.status_code, lost["Location"]), (302, f"{LOGIN}?next=/"), url)
            self.assertContains(self.get(lost["Location"], client=browser), "was not saved", msg_prefix=url)
        self.assertEqual(self.state(), before)

    def test_a_real_click_after_the_session_ended_passes_the_forgery_check_and_reaches_login(self):  # A4
        self.do_import()
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.a)
        html = self.get(self.url, client=browser).content.decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html).group(1)
        Session.objects.all().delete()  # what a new password, or being switched off, does to an open session
        click = {"quick": f"{self.lead(1).pk}:closed", "csrfmiddlewaretoken": token}
        lost = browser.post(self.url, click, secure=True, HTTP_ORIGIN="https://testserver")
        self.assertEqual((lost.status_code, lost["Location"]), (302, f"{LOGIN}?next=/"))  # not a "Forbidden" page
        self.assertContains(self.get(lost["Location"], client=browser), "was not saved")
        self.assertEqual(self.lead(1).status, "")

    def test_switching_off_ends_every_device_of_that_person_and_nobody_elses(self):  # A5
        phone, laptop, cara = Client(), Client(), Client()
        phone.force_login(self.b)
        laptop.force_login(self.b)
        cara.force_login(User.objects.create_user("cara", password=PASSWORD))
        switch = reverse("user_active", args=[self.b.pk])
        self.post(switch, {"active": "0"})
        self.post(switch, {"active": "1"})
        for device in (phone, laptop):
            self.assertEqual(self.get("/", client=device)["Location"], f"{LOGIN}?next=/")
        self.assertEqual(self.get("/", client=cara).status_code, 200)


class ImportAcceptance(Base):
    def test_row_numbers_go_on_after_every_row_was_deleted(self):  # A11
        self.do_import(b"Name\nA\nB\n")
        self.post(self.url, {"scope": "all", "qs": "", "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual(Lead.objects.count(), 0)
        self.do_import(b"Name\nC\n")
        self.assertEqual([lead.number for lead in Lead.objects.all()], [3])

    def test_the_import_token_is_per_person_and_a_form_refused_early_does_not_use_it_up(self):  # A15
        elsewhere = ClientType.objects.create(name="Other").regions.create(name="Elsewhere")
        self.do_import(nonce="page-1", region=elsewhere.pk)  # refused by the form, before the file was looked at
        self.do_import(nonce="page-1")
        self.assertEqual(Lead.objects.count(), 2)
        ben = Client()
        ben.force_login(self.b)
        for _ in range(2):  # ben's page happens to carry the same token: his first file counts, his second does not
            upload = {"file": SimpleUploadedFile("b.csv", CSV), "nonce": "page-1", "new_region": "UK"}
            self.post(reverse("import", args=[self.type.pk]), upload, client=ben)
        self.assertEqual(Lead.objects.count(), 4)
        self.assertEqual(AuditLog.objects.filter(action="leads.import").count(), 2)


class TableAcceptance(Base):
    def setUp(self):
        super().setUp()
        self.do_import()  # No. 1 Asha of Kent, No. 2 Ben of Leeds

    def test_rows_of_a_switched_off_person_can_be_copied_and_downloaded(self):  # B1
        Lead.objects.filter(number=1).update(assigned_to=self.b)
        cara = User.objects.create_user("cara", password=PASSWORD, is_active=False)
        Lead.objects.create(client_type=ClientType.objects.create(name="Other"), number=1, assigned_to=cara)
        self.post(reverse("user_active", args=[self.b.pk]), {"active": "0"})
        his = {"scope": "all", "qs": f"assigned={self.b.pk}&c=0"}
        self.assertEqual(self.post(reverse("copy", args=[self.type.pk]), his).context["text"], "Asha")
        download = self.post(reverse("download", args=[self.type.pk]), his)
        self.assertEqual(b"".join(download.streaming_content).decode("utf-8-sig").split(), ["Asha"])
        page = self.get(self.url, {"assigned": cara.pk})  # switched off, and her only row is in another client type
        self.assertIn("assigned", page.context["form"].errors)
        self.assertNotContains(page, "cara")

    def test_the_shown_count_guards_all_rows_only_and_only_when_it_is_a_number(self):  # B2
        self.post(self.url, {"scope": "selected", "ids": [self.lead(1).pk], "status": "cancel", "shown": "99"})
        self.assertEqual(self.lead(1).status, "cancel")  # ticked rows are named one by one: there is no count to compare
        for shown, status in (("", "demo"), ("abc", "closed"), ("-2", "cancel")):  # unusable means no check
            self.post(self.url, {"scope": "all", "qs": "", "status": status, "shown": shown})
            self.assertEqual(self.lead(2).status, status, shown)
        self.post(self.url, {"scope": "all", "qs": "q=kent", "status": "demo", "shown": "2"})  # that filter has 1 row
        self.assertEqual(self.lead(1).status, "cancel")
        self.assertContains(self.get(self.url), "(it had 2 rows, now 1)")

    def test_a_bulk_change_that_fails_halfway_is_undone_whole(self):  # B3: the check and the change are one unit
        crash = mock.patch("leads.views.audit", side_effect=RuntimeError)  # the step right after the rows are deleted
        # assertLogs also keeps this made-up server error out of the real log file.
        with crash, self.assertRaises(RuntimeError), self.assertLogs("django.request", "ERROR"):
            self.post(self.url, {"scope": "all", "qs": "", "confirm_delete": "DELETE", "delete": "1"})
        self.assertEqual(Lead.objects.count(), 2)

    def test_big_row_counts_are_written_with_thousands_separators(self):  # B6, B2
        Lead.objects.bulk_create(Lead(client_type=self.type, number=number) for number in range(3, 1002))
        self.assertContains(self.get(self.url), "ALL 1,001 rows in this filter, on every page")
        self.post(self.url, {"scope": "all", "qs": "", "status": "cancel", "shown": "1000"})
        self.assertContains(self.get(self.url), "(it had 1,000 rows, now 1,001)")

    def test_a_label_click_for_a_row_of_another_client_type_finds_no_row(self):  # B7
        other = Lead.objects.create(client_type=ClientType.objects.create(name="Other"), number=1)
        response = self.post(self.url, {"quick": f"{other.pk}:closed"})
        self.assertNotIn("#", response["Location"])
        self.assertContains(self.get(self.url), "That row no longer exists. Press Sync.")
        other.refresh_from_db()
        self.assertEqual((other.status, other.changed_at), ("", None))


class Giving(DivideBase):
    """Helpers only: ten rows (No. 1 to 10), asha signed in, ben on self.ben, cara as a third account."""

    def give(self, mode, client=None, **boxes):
        return self.post(self.allocate, {"mode": mode, **boxes}, client=client)

    def pins(self):
        return sorted((pin.user.username, pin.n_from, pin.n_to, pin.count) for pin in Pin.objects.all())

    def rows(self):
        return list(Lead.objects.values_list("number", "assigned_to", "status", "changed_at"))


class PinAcceptance(Giving):
    def test_every_way_of_moving_rows_away_removes_the_finished_pin(self):  # B4
        a, b, c = self.a.pk, self.b.pk, self.c.pk
        self.give("range", **{f"from_{b}": 1, f"to_{b}": 3, f"from_{c}": 4, f"to_{c}": 6})
        two = [self.lead(1).pk, self.lead(2).pk]
        self.post(self.url, {"scope": "selected", "ids": two, "assign": a})  # two of ben's three rows: his pin stays
        self.assertEqual(self.pins(), [("ben", 1, 3, 3), ("cara", 4, 6, 3)])
        self.post(self.url, {"scope": "selected", "ids": [self.lead(3).pk], "assign": "clear"})  # his last: to nobody
        self.assertEqual(self.pins(), [("cara", 4, 6, 3)])
        self.give("count", pool="all", **{f"count_{a}": 6})  # "All rows, also rows someone already has"
        self.assertEqual(self.pins(), [("asha", 1, 6, 6)])

    def test_loading_a_page_never_removes_a_pin(self):  # B4: never tidy in a GET view
        pin = Pin.objects.create(client_type=self.type, user=self.b, created_by=self.a, n_from=1, n_to=3, count=3)
        for client in (self.client, self.ben):
            for url in ("/", self.url, self.setup_url, reverse("activity"), reverse("users")):
                self.assertEqual(self.get(url, client=client).status_code, 200)
        self.assertTrue(Pin.objects.filter(pk=pin.pk).exists())  # finished (ben has none of its rows), but still there

    def test_home_page_counts_each_row_once_after_someone_joins_and_then_stops(self):  # B4, B9 check 10
        self.divide(self.a, self.b)
        self.divide(self.a, self.b, self.c)  # cara joins: she gets No. 5, 9 and 10
        self.divide(self.a, self.b)  # cara stops: asha gets No. 5 back, ben No. 9 and 10
        self.assertEqual(self.owners(), "aaaaabbbbb")
        for person, client in ((self.a, self.client), (self.b, self.ben)):
            pins = self.get("/", client=client).context["pins"]
            mine = Lead.objects.filter(assigned_to=person).values_list("number", flat=True)
            under_a_pin = {number for pin, _ in pins for number in mine if pin.n_from <= number <= pin.n_to}
            # "N rows are yours here", added up over the pins: a new pin inside an older one counts its rows twice.
            self.assertEqual(sum(left["rows"] for _, left in pins), len(under_a_pin), person.username)


class DivideAcceptance(Giving):
    def test_one_person_alone_gets_every_unlabeled_row(self):
        self.label(4)
        self.divide(self.a)
        self.assertEqual(self.owners(), "a" * 10)  # nine dealt out, and No. 4 because she labeled it
        self.assertEqual(self.pins(), [("asha", 1, 10, 9)])
        self.assertIn("Divided. Unlabeled rows now: asha 9. Each", self.said(self.get(self.setup_url)))

    def test_more_people_than_rows(self):  # refused since the owner's rule of 2026-12-01: everyone gets a row
        Lead.objects.filter(number__gt=2).delete()
        self.divide(self.a, self.b, self.c)
        self.assertEqual(self.owners(), "--")
        self.assertEqual(self.pins(), [])
        self.assertIn("Only 2 rows are unlabeled, too few for 3 people", self.said(self.get(self.setup_url)))
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "ab")
        self.assertEqual(self.pins(), [("asha", 1, 1, 1), ("ben", 2, 2, 1)])

    def test_a_list_with_no_unlabeled_rows(self):  # nothing to divide, so no adopting either (2026-12-01)
        Lead.objects.update(status="closed", status_changed_by=self.b, status_changed_at=timezone.now())
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "-" * 10)
        self.assertIn("Every row in this list has a label", self.said(self.get(self.setup_url)))
        self.assertFalse(AuditLog.objects.filter(action="leads.divide").exists())
        Lead.objects.filter(number=10).update(status="")  # one row to share: ben takes on the nine he labeled
        self.divide(self.b)
        self.assertEqual(self.owners(), "b" * 10)
        self.assertIn("adopted 9, freed 0, moved 1 rows", AuditLog.objects.get(action="leads.divide").detail)

    def test_whoever_holds_the_lowest_row_even_a_labeled_one_keeps_the_top(self):
        Lead.objects.filter(number=10).update(assigned_to=self.c, status="closed")  # all cara holds is labeled
        self.divide(self.a, self.c)  # nine unlabeled rows: cara comes first (No. 10), asha holds nothing yet
        self.assertEqual(self.owners(), "cccccaaaac")

    def test_divide_again_after_an_import_deals_out_only_the_new_rows(self):
        self.divide(self.a, self.b)
        before = self.rows()
        self.do_import(b"Name\nNew 1\nNew 2\nNew 3\n")
        self.divide(self.a, self.b)  # 13 unlabeled rows: asha 7, ben 6
        self.assertEqual(self.owners(), "aaaaabbbbb" + "aab")
        self.assertEqual(self.rows()[:10], before)  # nobody's open page is disturbed
        self.assertEqual(self.pins(), [("asha", 1, 5, 5), ("asha", 11, 12, 2), ("ben", 6, 10, 5), ("ben", 13, 13, 1)])

    def test_a_second_press_changes_nothing_after_a_third_person_joined(self):  # B9a worked example 5
        self.do_import(b"Name\nOne more\n")  # eleven rows
        self.divide(self.b, self.c)  # ben 6, cara 5
        self.divide(self.a, self.b, self.c)  # asha joins
        owners, rows, pins = self.owners(), self.rows(), self.pins()
        self.assertEqual(sorted(map(owners.count, "abc")), [3, 4, 4])  # as equal as eleven rows can be
        self.get(self.setup_url)  # shows the messages so far, so only the next one is left to read
        self.divide(self.a, self.b, self.c)  # the same three ticks again
        self.assertEqual((self.owners(), self.rows(), self.pins()), (owners, rows, pins))
        self.assertIn("already shared equally", self.said(self.get(self.setup_url)))

    def test_a_stale_divide_after_rows_were_given_is_refused_before_anything_changes(self):  # B9 check 4
        self.label(1)  # undivided: a divide would give this row back to asha ("adopted")
        stale = self.seen(self.get(self.setup_url))
        self.give("range", client=self.ben, **{f"from_{self.c.pk}": 2, f"to_{self.c.pk}": 4})  # then ben gives rows
        before = self.rows()
        self.divide(self.a, self.b, seen=stale)
        self.assertEqual(self.rows(), before)  # not even No. 1 was taken on
        fresh = self.get(self.setup_url)
        self.assertRegex(self.said(fresh), r"Conflict: ben changed row No\. [234] at [\d:]+ on [\w ]+ \(now cara's\)")
        self.assertEqual(AuditLog.objects.filter(action="leads.conflict", actor=self.a).count(), 1)
        self.assertFalse(AuditLog.objects.filter(action="leads.divide").exists())
        self.divide(self.a, self.b, seen=self.seen(fresh))
        self.assertEqual(self.owners(), "aaaaaabbbb")  # asha: No. 1 and five unlabeled rows; ben: four

    def test_a_divide_in_a_list_nobody_divided_is_never_a_conflict(self):  # B9f
        stale = self.seen(self.get(self.setup_url))
        region = self.type.regions.create(name="Kent")
        self.post(self.url, {"scope": "all", "qs": "", "region": region.pk}, client=self.ben)  # ben changes every row
        self.assertEqual(Lead.objects.filter(changed_by=self.b).count(), 10)
        self.divide(self.a, self.b, seen=stale)
        self.assertEqual(self.owners(), "aaaaabbbbb")
        self.assertFalse(AuditLog.objects.filter(action="leads.conflict").exists())

    def test_a_free_row_conflicts_in_bulk_changes_and_gives_only_while_the_list_is_divided(self):  # B9f
        free = {"scope": "selected", "ids": [self.lead(10).pk]}
        stale = self.seen(self.everyone())
        self.label(10, client=self.ben)
        self.post(self.url, {**free, "seen": stale, "status": "cancel"})  # nothing is given yet: the last change wins
        self.assertEqual(self.lead(10).status, "cancel")
        self.give("range", **{f"from_{self.b.pk}": 1, f"to_{self.b.pk}": 1})  # one row is given: the list is divided
        stale = self.seen(self.everyone())
        self.label(10, client=self.ben)
        self.post(self.url, {**free, "seen": stale, "status": "demo"})
        self.post(self.url, {**free, "seen": stale, "confirm_delete": "DELETE", "delete": "1"})
        self.give("count", seen=stale, start="bottom", **{f"count_{self.a.pk}": 1})  # the bottom free row is No. 10
        self.assertEqual((self.lead(10).status, self.lead(10).assigned_to), ("closed", None))  # ben's label, untouched
        self.assertEqual(AuditLog.objects.filter(action="leads.conflict", actor=self.a).count(), 3)
        self.assertIn("ben changed row No. 10 at ", self.said(self.everyone()))

    def test_the_hop_to_my_rows_keeps_every_other_part_of_the_address(self):  # B9c
        self.divide(self.a, self.b)
        hops = {
            "c=0&c=0&page=2&q=": "c=0&c=0&page=2&q=&assigned=me",  # repeated keys and empty values
            "n_from=abc&status=%3Cscript%3E": "n_from=abc&status=%3Cscript%3E&assigned=me",  # junk is passed on as is
            "next=//evil.example/&q=a%26assigned%3D": "next=%2F%2Fevil.example%2F&q=a%26assigned%3D&assigned=me",
        }
        for asked, sent_to in hops.items():
            hop = self.get(f"{self.url}?{asked}")
            self.assertEqual((hop.status_code, hop["Location"]), (302, f"{self.url}?{sent_to}"))
            self.assertEqual(self.get(hop["Location"]).status_code, 200, asked)
        for chosen in ("assigned", "assigned=", "assigned=none", "assigned=999", "assigned=&assigned=me"):
            self.assertEqual(self.get(f"{self.url}?{chosen}").status_code, 200, chosen)  # a choice was made: no hop
        everyone = self.get(f"{self.url}?tab=unlabeled&assigned=")  # the home page's "Unlabeled" link
        self.assertEqual(everyone.context["page"].paginator.count, 10)  # the whole list, as the number on the card
        cara = Client()
        cara.force_login(self.c)
        self.assertEqual(self.get(f"{self.url}?q=person", client=cara).status_code, 200)  # she holds nothing here
        saved = self.label(1)  # a POST is answered as before, never with the hop
        self.assertEqual(saved["Location"], f"{self.url}?#lead-{self.lead(1).pk}")

    def test_ticks_for_people_who_are_switched_off_or_do_not_exist_count_for_nothing(self):
        self.post(reverse("user_active", args=[self.c.pk]), {"active": "0"})
        ghosts = {f"pick_{self.c.pk}": "on", "pick_999999": "on", "pick_abc": "on", "pick_": "on"}
        refused = self.post(self.allocate, {"mode": "split", "back": "leads", **ghosts})
        self.assertEqual(refused["Location"], self.url)
        self.assertEqual(self.owners(), "-" * 10)
        self.assertIn("Tick at least one person.", self.said(self.get(self.url)))
        self.post(self.allocate, {"mode": "split", f"pick_{self.a.pk}": "on", **ghosts})
        self.assertEqual(self.owners(), "a" * 10)  # the one real tick counts
        self.assertEqual(self.pins(), [("asha", 1, 10, 10)])

    def test_rows_left_with_a_switched_off_person_are_taken_over_with_one_press(self):
        self.divide(self.b)  # ben has every row
        self.label(1, client=self.ben)
        self.post(reverse("user_active", args=[self.b.pk]), {"active": "0"})
        page = self.everyone()
        self.assertContains(page, "Divided: ben 9 left.")
        self.press(page)  # the only tick is asha's own
        self.assertEqual(self.owners(), "b" + "a" * 9)  # his labeled row stays his

    def test_a_seen_value_outside_the_calendar_means_no_check_not_an_error_page(self):  # B9f, B2: unusable = no check
        self.divide(self.a, self.b)
        for seen in ("0001-01-01T00:00:00+05:45", "9999-12-31T23:59:59-05:45"):  # readable, but no moment in UTC
            self.assertEqual(self.label(1, seen=seen).status_code, 302, seen)
            self.assertEqual(self.divide(self.a, self.b, self.c, seen=seen).status_code, 302, seen)
        self.assertEqual(self.lead(1).status, "closed")

    def test_the_divide_button_is_its_own_form_and_carries_the_pages_seen(self):  # B9d
        self.label(3, client=self.ben)
        html = self.get(self.url).content.decode()
        button = html.index(f'action="{self.allocate}"')
        end = html.index("</form>", button)
        self.assertLess(end, html.index('name="qs"'))  # closed before the big bulk form begins
        self.assertEqual(html[:button].count("<form") - 1, html[:button].count("</form>"))  # and inside no other form
        for field in ('name="csrfmiddlewaretoken"', 'name="mode" value="split"', 'name="back" value="leads"'):
            self.assertIn(field, html[button:end])
        seen = re.findall(r'name="seen" value="([^"]*)"', html)
        # The same moment as the bulk form's; since 2026-12-01 also in the four forms of the Divide box in the filter bar.
        self.assertEqual((len(seen), len(set(seen))), (6, 1))

    def test_the_answer_to_a_divide_is_still_shown_after_the_hop_to_my_rows(self):  # B9b + B9c
        self.divide(self.a, self.b, back="leads")
        self.get(f"{self.url}?assigned=me")  # shows the first answer
        again = self.divide(self.a, self.b, back="leads")  # nothing to do: sent to the plain address ...
        hop = self.get(again["Location"])
        self.assertEqual(hop["Location"], f"{self.url}?assigned=me")  # ... which opens on her own rows
        self.assertIn("already shared equally", self.said(self.get(hop["Location"])))

    def test_services_say_who_holds_what_and_who_is_working(self):  # B9a 1, 2, 3, 4, 7
        def held():
            return [(h["user_id"], h["total"], h["unlabeled"], h["first"]) for h in services.holders(self.type)]

        self.assertFalse(services.is_divided(self.type))
        self.assertEqual(held(), [(None, 10, 10, 1)])
        Lead.objects.filter(number__in=[2, 4]).update(status="closed")
        pins = services.give(self.type, "count", [(self.c, 2), (self.b, 1)], self.a, unlabeled_only=True)
        self.assertEqual(self.owners(), "c-c-b-----")  # labeled rows are passed over
        self.assertEqual([(p.user, p.n_from, p.n_to, p.count) for p in pins], [(self.c, 1, 3, 2), (self.b, 5, 5, 1)])
        self.assertTrue(services.is_divided(self.type))
        self.assertEqual(held(), [(self.c.pk, 2, 2, 1), (None, 7, 5, 2), (self.b.pk, 1, 1, 5)])
        User.objects.filter(pk=self.c.pk).update(is_active=False)
        self.assertEqual(services.working(self.type, self.a), [self.a, self.b])  # by name; switched-off cara left out
        team = services.team_status(self.type, self.a)
        self.assertEqual((team["divided"], team["unlabeled"], team["free"]), (True, 8, 5))
        self.assertEqual(team["left"], [("cara", 2), ("ben", 1)])  # by lowest row held; cara still holds hers
        self.assertEqual((team["others"], team["people"], team["names"]), ([], [self.a, self.b], ["ben"]))
        self.assertEqual(team["button"], "again")
        Lead.objects.filter(assigned_to=None, status="").update(assigned_to=self.a)
        self.assertEqual(services.team_status(self.type, self.a)["button"], "")  # none free, and she has unlabeled rows
        Lead.objects.filter(assigned_to=self.b).update(status="closed")
        self.assertEqual(services.team_status(self.type, self.b)["button"], "again")  # none free, but he has none left

    def test_today_starts_at_midnight_nepal_time_and_only_active_people_count(self):  # B9a 3 and 7
        now = datetime.datetime(2026, 11, 27, 20, 15, tzinfo=datetime.timezone.utc)  # 02:00 on the 28th in Nepal
        late, early = now - datetime.timedelta(hours=3), now - datetime.timedelta(hours=1)  # 23:00 and 01:00 there
        Lead.objects.filter(number=1).update(status="closed", status_changed_by=self.b, status_changed_at=late)
        Lead.objects.filter(number=2).update(status="closed", status_changed_by=self.c, status_changed_at=early)
        with mock.patch("django.utils.timezone.now", return_value=now):
            self.assertEqual(services.working(self.type, self.a), [self.a, self.c])  # ben's label was yesterday
            team = services.team_status(self.type, self.a)
            self.assertEqual((team["others"], team["names"], team["button"]), ([("cara", "01:00")], ["cara"], "divide"))
            self.assertEqual(services.team_status(self.type, self.c)["button"], "")  # her own label offers nothing
            User.objects.filter(pk=self.c.pk).update(is_active=False)
            team = services.team_status(self.type, self.a)
            self.assertEqual((team["others"], team["people"], team["button"]), ([], [self.a], ""))
