"""Shared test base, plus login, access, user and session tests. Run all: .venv/bin/python manage.py test"""

import datetime
from unittest import mock

from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.cookie import CookieStorage
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from leadweb.security import lockout_key, rate_limit

from .models import AuditLog, ClientType, Lead

User = get_user_model()
PASSWORD = "correct horse battery"  # test accounts only
CSV = b"Name,Location,Number,Website\nAsha,Kent,07911 123456,https://example.com\nBen,Leeds,07911 654321,\n"
LOGIN = reverse("login")


class Base(TestCase):
    def setUp(self):
        cache.clear()  # rate-limit counters
        self.a = User.objects.create_user("asha", password=PASSWORD)
        self.b = User.objects.create_user("ben", password=PASSWORD)
        self.client.force_login(self.a)
        self.type = ClientType.objects.create(name="Solar")
        self.url = reverse("leads", args=[self.type.pk])

    def get(self, url, data=None, client=None):
        return (client or self.client).get(url, data, secure=True)

    def post(self, url, data=None, client=None):
        return (client or self.client).post(url, data or {}, secure=True)

    def do_import(self, content=CSV, name="leads.csv", **extra):
        url = reverse("import", args=[self.type.pk])
        if "region" not in extra:  # an import needs a region (owner's rule, 2026-12-01)
            extra.setdefault("new_region", "UK")
        return self.post(url, {"file": SimpleUploadedFile(name, content), **extra})

    def lead(self, number):
        return Lead.objects.get(client_type=self.type, number=number)


class AccessTests(Base):
    def test_signed_out_gets_nothing(self):  # checks 04, 05
        self.do_import()
        self.client.logout()
        pk = self.type.pk
        pages = ["home", "users", "activity", "password"]
        for url in [reverse(n) for n in pages] + [self.url, reverse("setup", args=[pk])]:
            self.assertRedirects(self.get(url), f"{LOGIN}?next={url}", fetch_redirect_response=False)
        posts = {
            reverse("import", args=[pk]): {"file": SimpleUploadedFile("x.csv", CSV), "new_region": "UK"},
            reverse("allocate", args=[pk]): {"mode": "range", f"from_{self.b.pk}": 1, f"to_{self.b.pk}": 2},
            reverse("copy", args=[pk]): {"scope": "all"},
            reverse("download", args=[pk]): {"scope": "all"},
            reverse("region_add", args=[pk]): {"name": "Kent"},
            reverse("user_active", args=[self.b.pk]): {"active": "0"},
            reverse("users"): {"username": "eve", "password1": PASSWORD, "password2": PASSWORD},
            self.url: {"scope": "all", "confirm_delete": "DELETE", "delete": "1"},
        }
        for url, data in posts.items():
            self.assertEqual(self.post(url, data).status_code, 302, url)
        self.assertEqual(Lead.objects.count(), 2)
        self.assertFalse(Lead.objects.exclude(assigned_to=None).exists())
        self.assertFalse(User.objects.filter(username="eve").exists())
        self.assertTrue(User.objects.get(pk=self.b.pk).is_active)

    def test_login_is_generic_and_next_cannot_leave_site(self):  # X03, X05
        self.client.logout()
        wrong_user = self.post(LOGIN, {"username": "nobody", "password": PASSWORD})
        wrong_pass = self.post(LOGIN, {"username": "asha", "password": "wrong"})
        self.assertContains(wrong_user, "Wrong username or password.")
        self.assertContains(wrong_pass, "Wrong username or password.")
        for page in (wrong_user, wrong_pass):  # the same warning for a real and a made-up username
            self.assertContains(page, "After 5 wrong tries the username is locked for 1 hour.")
        ok = self.post(LOGIN, {"username": "asha", "password": PASSWORD, "next": "https://evil.example/"})
        self.assertRedirects(ok, "/", fetch_redirect_response=False)

    def test_login_lockout(self):  # check 28
        self.client.logout()
        for _ in range(5):
            self.post(LOGIN, {"username": "asha", "password": "wrong"})
        self.assertEqual(self.post(LOGIN, {"username": "asha", "password": PASSWORD}).status_code, 429)

    def test_lock_ends_one_hour_after_the_fifth_wrong_password(self):
        self.client.logout()
        for _ in range(5):
            self.post(LOGIN, {"username": "asha", "password": "wrong"})
        right = {"username": "asha", "password": PASSWORD}
        locked_at = timezone.now() - datetime.timedelta(minutes=59)
        AccessAttempt.objects.update(attempt_time=locked_at)
        self.assertContains(self.post(LOGIN, right), "locked for 1 hour", status_code=429)
        self.assertEqual(AccessAttempt.objects.get().attempt_time, locked_at)  # that try did not restart the hour
        AccessAttempt.objects.update(attempt_time=timezone.now() - datetime.timedelta(minutes=61))
        self.assertRedirects(self.post(LOGIN, right), "/", fetch_redirect_response=False)

    def test_typed_username_is_never_stored_in_clear(self):
        self.client.logout()
        typed = {"username": "MySecretPassw0rd!", "password": "anything"}  # a password typed into the wrong box
        for _ in range(5):
            self.post(LOGIN, typed)
        self.assertEqual(self.post(LOGIN, typed).status_code, 429)  # the lockout still counts it
        self.assertEqual(AccessAttempt.objects.get().username, lockout_key(typed["username"]))
        for table in (AccessAttempt, AccessFailureLog, AccessLog, AuditLog):
            for row in table.objects.values():
                self.assertNotIn(typed["username"], str(row), table.__name__)

    def test_login_has_a_ceiling_per_address(self):
        self.client.logout()

        def guess(n, address):  # a new username each time, so the per-username lockout never trips
            data = {"username": f"guess{n}", "password": "wrong"}
            return self.client.post(LOGIN, data, secure=True, REMOTE_ADDR=address).status_code

        with mock.patch("leadweb.security.time") as clock:  # held still, so no new hour can start halfway
            clock.time.return_value = 1_000_000.0
            self.assertEqual({guess(n, "192.168.1.50") for n in range(30)}, {200})
            self.assertEqual(guess(30, "192.168.1.50"), 429)
            self.assertEqual(guess(31, "192.168.1.51"), 200)

    def test_rate_limit_decorator(self):
        view = rate_limit("test", 2, 60)(lambda request: HttpResponse("ok"))
        request = RequestFactory().post("/")
        request.user = self.a
        self.assertEqual([view(request).status_code for _ in range(3)], [200, 200, 429])

    def test_rate_limit_counts_signed_out_callers_per_address(self):
        view = rate_limit("test", 1, 60)(lambda request: HttpResponse("ok"))

        def call(address):
            request = RequestFactory().post("/", REMOTE_ADDR=address)
            request.user = AnonymousUser()
            return view(request).status_code

        self.assertEqual([call("10.0.0.1"), call("10.0.0.2"), call("10.0.0.1")], [200, 200, 429])

    def test_rate_limit_window_ends(self):
        view = rate_limit("test", 1, 60)(lambda request: HttpResponse("ok"))
        request = RequestFactory().post("/")
        request.user = self.a
        with mock.patch("leadweb.security.time") as clock:  # the limiter's clock only; the cache keeps real time
            clock.time.return_value = 1_000_000.0
            self.assertEqual([view(request).status_code for _ in range(2)], [200, 429])
            clock.time.return_value += 60
            self.assertEqual(view(request).status_code, 200)

    def test_click_after_the_session_ended_goes_to_login_with_a_message(self):
        self.client.logout()
        lost = self.post(reverse("allocate", args=[self.type.pk]), {"mode": "split", f"pick_{self.b.pk}": "on"})
        self.assertRedirects(lost, f"{LOGIN}?next=/", fetch_redirect_response=False)
        login_page = self.get(lost["Location"])
        self.assertContains(login_page, "was not saved")
        account = {"username": "asha", "password": PASSWORD, "next": login_page.context["next"]}
        self.assertRedirects(self.post(lost["Location"], account), "/", fetch_redirect_response=False)
        self.assertEqual(self.get("/").status_code, 200)  # the home page, not a POST-only address

    def test_messages_that_do_not_fit_the_cookie_never_go_into_the_session_table(self):
        # A device with no account can repeat a signed-out click until the messages cookie is full. Django's
        # default then keeps the rest in the session table: one new row in the real database per click.
        self.client.logout()
        self.assertEqual(Session.objects.count(), 0)
        with mock.patch.object(CookieStorage, "max_cookie_size", 20):  # a cookie that is full from the start
            lost = self.post(reverse("allocate", args=[self.type.pk]), {"mode": "split"})
        self.assertRedirects(lost, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertEqual(Session.objects.count(), 0)

    def test_log_out_in_a_second_tab_shows_no_warning(self):
        self.assertRedirects(self.post(reverse("logout")), LOGIN, fetch_redirect_response=False)
        again = self.post(reverse("logout"))  # the button on a page that was still open: the session is gone
        self.assertRedirects(again, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertNotContains(self.get(again["Location"]), "was not saved")  # logging out lost nothing

    def test_big_bodies_only_for_signed_in_import(self):  # X22
        big = b"Name\n" + (b"x" * 1023 + b"\n") * 257  # just over FORM_MAX_BYTES
        self.assertGreater(len(big), settings.FORM_MAX_BYTES)
        self.assertEqual(self.post(reverse("home"), {"name": big.decode()}).status_code, 413)
        self.assertEqual(self.do_import(big).status_code, 302)
        self.assertEqual(Lead.objects.count(), 257)
        self.do_import(b"Name\n" + b"x" * 200_000)  # one absurdly large cell is refused
        self.assertEqual(Lead.objects.count(), 257)
        self.client.logout()  # the session ended while the file was being chosen: login page, not a 413
        lost = self.do_import(big)
        self.assertRedirects(lost, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertContains(self.get(lost["Location"]), "was not saved")  # told, like any other lost click
        self.assertEqual(Lead.objects.count(), 257)


class UserTests(Base):
    def test_add_user(self):
        users = reverse("users")
        self.post(users, {"username": "cara", "password1": PASSWORD, "password2": PASSWORD + "x"})
        self.assertFalse(User.objects.filter(username="cara").exists())  # the two password boxes must match
        # Owner decision 2026-11-27 (SECURITY_TODO.md row 22): no password rules, an easy password is accepted.
        self.post(users, {"username": "dan", "password1": "dan1", "password2": "dan1"})
        self.assertTrue(User.objects.get(username="dan").password.startswith("argon2$argon2id$"))
        self.post(users, {"username": "cara", "password1": PASSWORD, "password2": PASSWORD, "is_superuser": "on"})
        cara = User.objects.get(username="cara")
        self.assertFalse(cara.is_superuser)  # check 51: extra fields ignored
        self.assertTrue(cara.password.startswith("argon2$argon2id$"))
        fresh = Client()
        self.assertRedirects(
            self.post(LOGIN, {"username": "cara", "password": PASSWORD}, client=fresh), "/",
            fetch_redirect_response=False,
        )

    def test_switch_off_ends_sessions_but_never_your_own(self):
        ben = Client()
        ben.force_login(self.b)
        self.assertEqual(self.get("/", client=ben).status_code, 200)
        self.post(reverse("user_active", args=[self.b.pk]), {"active": "0"})
        self.assertEqual(self.get("/", client=ben).status_code, 302)
        self.post(reverse("user_active", args=[self.a.pk]), {"active": "0"})
        self.assertTrue(User.objects.get(pk=self.a.pk).is_active)

    def test_switching_back_on_does_not_revive_old_sessions(self):
        ben = Client()
        ben.force_login(self.b)
        switch = reverse("user_active", args=[self.b.pk])
        self.post(switch, {"active": "0"})
        self.post(switch, {"active": "1"})
        self.assertTrue(User.objects.get(pk=self.b.pk).is_active)
        self.assertRedirects(self.get("/", client=ben), f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertEqual(self.get("/").status_code, 200)  # asha's own session was left alone

    def test_password_reset_for_someone_else(self):
        ben = Client()
        ben.force_login(self.b)
        new = "another long phrase 9"
        self.post(reverse("user_password", args=[self.b.pk]), {"new_password1": new, "new_password2": new})
        self.assertEqual(self.get("/", client=ben).status_code, 302)  # old session ended (check 25)
        self.assertTrue(User.objects.get(pk=self.b.pk).check_password(new))
        self.assertTrue(AuditLog.objects.filter(action="user.password_reset").exists())
        own = self.get(reverse("user_password", args=[self.a.pk]))
        self.assertRedirects(own, reverse("password"), fetch_redirect_response=False)

    def test_new_password_from_someone_else_unlocks_at_once(self):
        ben = Client()
        for _ in range(5):
            self.post(LOGIN, {"username": "ben", "password": "wrong"}, client=ben)
        self.assertEqual(self.post(LOGIN, {"username": "ben", "password": PASSWORD}, client=ben).status_code, 429)
        new = "another long phrase 9"
        self.post(reverse("user_password", args=[self.b.pk]), {"new_password1": new, "new_password2": new})
        unlocked = self.post(LOGIN, {"username": "ben", "password": new}, client=ben)
        self.assertRedirects(unlocked, "/", fetch_redirect_response=False)


class FirstRunTests(TestCase):
    """The public first-account page (SECURITY.md F9): brand-new database + server machine only."""

    first = reverse("first_user")
    account = {"username": "asha", "password1": PASSWORD, "password2": PASSWORD}

    def setUp(self):
        cache.clear()

    def test_first_account_from_the_server_machine(self):
        self.assertRedirects(self.client.get(LOGIN, secure=True), self.first, fetch_redirect_response=False)
        typo = {"username": "asha", "password1": PASSWORD, "password2": PASSWORD + "x"}
        self.client.post(self.first, typo, secure=True)
        self.assertFalse(User.objects.exists())  # the two password boxes must match
        created = self.client.post(self.first, {**self.account, "is_superuser": "on"}, secure=True)
        self.assertRedirects(created, reverse("users"), fetch_redirect_response=False)
        user = User.objects.get()
        self.assertFalse(user.is_superuser)
        page = self.client.get(reverse("users"), secure=True)  # logged in, and the left menu is there
        self.assertContains(page, '<aside class="menu">')
        self.assertTrue(AuditLog.objects.filter(action="user.first", actor=user).exists())
        # The door is now shut for everyone, signed in or not.
        self.assertEqual(self.client.get(self.first, secure=True).status_code, 404)
        other = {"username": "eve", "password1": PASSWORD, "password2": PASSWORD}
        self.assertEqual(Client().post(self.first, other, secure=True).status_code, 404)
        self.assertEqual(User.objects.count(), 1)

    def test_other_devices_never_get_the_page(self):
        lan = {"REMOTE_ADDR": "192.168.1.50"}
        self.assertEqual(self.client.get(self.first, secure=True, **lan).status_code, 404)
        self.assertEqual(self.client.post(self.first, self.account, secure=True, **lan).status_code, 404)
        self.assertFalse(User.objects.exists())
        login_page = self.client.get(LOGIN, secure=True, **lan)  # plain login page, no hint, no menu
        self.assertEqual(login_page.status_code, 200)
        self.assertNotContains(login_page, '<aside class="menu">')


class TimeAndSessionTests(Base):
    def test_every_time_is_nepal_time(self):
        self.assertEqual(settings.TIME_ZONE, "Asia/Kathmandu")
        self.do_import()
        midnight_utc = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        Lead.objects.filter(number=1).update(status="closed", status_changed_at=midnight_utc)
        self.assertContains(self.get(self.url), "1 Jan 2026, 05:45")  # UTC + 5:45
        download = self.post(reverse("download", args=[self.type.pk]), {"scope": "all", "extras": "on"})
        self.assertIn("2026-01-01 05:45", b"".join(download.streaming_content).decode())

    def test_session_ends_with_the_browser_and_after_12_hours(self):
        fresh = Client()
        response = self.post(LOGIN, {"username": "ben", "password": PASSWORD}, client=fresh)
        cookie = response.cookies[settings.SESSION_COOKIE_NAME]
        self.assertEqual((cookie["max-age"], cookie["expires"]), ("", ""))  # browser-session cookie
        self.assertTrue(cookie["httponly"])
        life = Session.objects.get(pk=cookie.value).expire_date - timezone.now()
        self.assertLessEqual(life, datetime.timedelta(hours=12))
        fresh.cookies.clear()  # what closing the browser does
        self.assertRedirects(self.get("/", client=fresh), f"{LOGIN}?next=/", fetch_redirect_response=False)

    def test_a_form_from_before_the_last_login_is_refused_in_plain_words(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.a)
        here = "https://testserver" + self.url + "?tab=unlabeled"
        refused = strict.post(reverse("users"), {"username": "eve", "password1": "x", "password2": "x"}, secure=True,
                              headers={"referer": here})
        self.assertContains(refused, "That click was not saved", status_code=403)
        self.assertContains(refused, f'href="{here}"', status_code=403)  # the way back to the page it came from
        self.assertNotContains(refused, "CSRF", status_code=403)
        self.assertFalse(User.objects.filter(username="eve").exists())
        for elsewhere in ["https://evil.example/x", "//evil.example", "", "https://testserver/no/such/page/"]:
            refused = strict.post(reverse("users"), {}, secure=True, headers={"referer": elsewhere})
            self.assertContains(refused, '<a class="button" href="/">', status_code=403)
        # The copy page only exists as the answer to a button; the way back from it is its lead list.
        copy_page = "https://testserver" + reverse("copy", args=[self.type.pk])
        refused = strict.post(reverse("logout"), {}, secure=True, headers={"referer": copy_page})
        self.assertContains(refused, f'<a class="button" href="{self.url}">', status_code=403)
        signed_out = Client(enforce_csrf_checks=True).post(LOGIN, {"username": "asha", "password": PASSWORD}, secure=True)
        self.assertContains(signed_out, "That click was not saved", status_code=403)

    def test_who_logged_in_and_when(self):
        fresh = Client()
        self.post(LOGIN, {"username": "ben", "password": PASSWORD}, client=fresh)
        self.assertContains(self.get("/", client=fresh), "Nepal time")
        self.assertContains(self.get("/", client=fresh), "Signed in as <b>ben</b><span>Logged in ")
        self.assertContains(self.get(reverse("users")), "Last login (Nepal time)")
        self.do_import()
        activity = reverse("activity")
        logins = self.get(activity, {"only": "logins"})
        self.assertEqual({entry.action for entry in logins.context["page"]}, {"login"})
        self.assertIn(self.b, [entry.actor for entry in logins.context["page"]])
        everything = self.get(activity, {"only": "<script>"})
        self.assertIn("leads.import", [entry.action for entry in everything.context["page"]])
        self.assertNotContains(everything, "<script>")
