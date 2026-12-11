"""Milestone 2 baseline checks. Run: .venv/bin/python manage.py test"""

import json
import logging
import os
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.test import SimpleTestCase, TestCase

from leadweb.security import RedactingFormatter, redact


class BaselineTests(TestCase):
    def test_signed_out_is_sent_to_login(self):  # check 04
        response = self.client.get("/", secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(settings.LOGIN_URL))

    def test_signed_in_user_gets_page(self):
        self.client.force_login(get_user_model().objects.create_user("a", password="x" * 12))
        self.assertEqual(self.client.get("/", secure=True).status_code, 200)

    def test_style_address_changes_when_the_file_changes(self):  # a browser never keeps old styles for a new page
        self.client.force_login(get_user_model().objects.create_user("a", password="x" * 12))
        stamp = int((Path(settings.BASE_DIR) / "leads/static/leads/app.css").stat().st_mtime)
        self.assertContains(self.client.get("/", secure=True), f'href="/static/leads/app.css?v={stamp}"')

    def test_app_can_be_installed(self):  # manifest and icons reachable signed out, so the browser offers "Install"
        get_user_model().objects.create_user("a", password="x" * 12)  # with no account yet, login goes to first-account page
        self.assertContains(self.client.get(settings.LOGIN_URL, secure=True), 'rel="manifest" href="/static/leads/manifest.json?v=')
        with self.settings(WHITENOISE_USE_FINDERS=True):  # the live server serves the collected copy the same way
            client = self.client_class()  # new client, so whitenoise starts with the setting above
            manifest = json.loads(b"".join(client.get("/static/leads/manifest.json", secure=True).streaming_content))
            self.assertEqual((manifest["start_url"], manifest["display"]), ("/", "standalone"))
            sizes = set()
            for icon in manifest["icons"]:
                png = b"".join(client.get(f"/static/leads/{icon['src']}", secure=True).streaming_content)
                width, height = struct.unpack(">II", png[16:24])  # PNG header: width and height
                self.assertEqual(f"{width}x{height}", icon["sizes"])
                sizes.add(icon["sizes"])
        self.assertLessEqual({"192x192", "512x512"}, sizes)  # Chrome needs both

    def test_security_headers(self):  # checks 46, X04, X18
        response = self.client.get("/", secure=True)
        expected = {
            "Content-Security-Policy": "frame-ancestors 'none'",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Permissions-Policy": "camera=()",
            "Cache-Control": "no-store",
        }
        for header, value in expected.items():
            self.assertIn(value, response.get(header, ""), header)
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])

    def test_not_found_page_is_generic(self):  # check 12
        response = self.client.get("/no-such-page/?q=<script>", secure=True)
        self.assertEqual(response.status_code, 404)
        for leak in ("no-such-page", "<script>", "Traceback", "settings"):
            self.assertNotContains(response, leak, status_code=404)

    def test_oversized_body_rejected_before_parsing(self):  # X22
        body = b"x" * (settings.FORM_MAX_BYTES + 1)  # bigger than any ordinary form, signed out
        response = self.client.generic("POST", "/", body, content_type="text/plain", secure=True)
        self.assertEqual(response.status_code, 413)
        with self.settings(MAX_REQUEST_BYTES=10):  # absolute ceiling, applies to everyone
            response = self.client.generic("POST", "/", b"x" * 11, content_type="text/plain", secure=True)
        self.assertEqual(response.status_code, 413)

    def test_passwords_hashed_with_argon2id(self):  # check 48
        self.assertTrue(make_password("correct horse battery").startswith("argon2$argon2id$"))


class RedactionTests(SimpleTestCase):  # check 35
    def test_redact(self):
        cases = {
            "login failed password=hunter2 user=bob": "login failed password=[REDACTED] user=bob",
            "Authorization: Bearer abc.def": "Authorization: [REDACTED]",
            "Cookie: __Host-sessionid=abc; csrftoken=xyz": "Cookie: [REDACTED]; csrftoken=[REDACTED]",
            "{'password': 'abc', 'name': 'Sam'}": "{'password': [REDACTED], 'name': 'Sam'}",
            "DJANGO_SECRET_KEY=s3cr3t": "DJANGO_SECRET_KEY=[REDACTED]",
            "Not Found: /accounts/password/": "Not Found: /accounts/password/",
        }
        for raw, clean in cases.items():
            self.assertEqual(redact(raw), clean)

    def test_formatter_redacts_tracebacks(self):
        try:
            raise ValueError("token=abc123")
        except ValueError:
            record = logging.makeLogRecord({"msg": "boom", "exc_info": sys.exc_info()})
        self.assertNotIn("abc123", RedactingFormatter().format(record))


class ServerStartTests(SimpleTestCase):
    def load_settings_as_gunicorn(self, debug):
        """Import the settings in a fresh Python that looks like gunicorn. No server starts, no database opens."""
        code = "import sys; sys.argv[0] = '/somewhere/.venv/bin/gunicorn'; import leadweb.settings"
        return subprocess.run(
            [sys.executable, "-c", code], cwd=settings.BASE_DIR, env={**os.environ, "DJANGO_DEBUG": debug},
            capture_output=True, text=True, timeout=60,
        )

    def test_gunicorn_refuses_to_start_in_dev_mode(self):
        refused = self.load_settings_as_gunicorn("1")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("gunicorn must not run with DJANGO_DEBUG=1.", refused.stderr)
        self.assertIn("Start it with LEADWEB_ENV_FILE=~/LeadWebData/live.env in front.", refused.stderr)
        self.assertEqual(self.load_settings_as_gunicorn("0").returncode, 0)

    def test_new_files_are_readable_by_the_owner_only(self):  # the database, its WAL files and the logs
        with tempfile.TemporaryDirectory() as folder:
            made = Path(folder, "leads.sqlite3")
            made.touch()
            self.assertEqual(stat.S_IMODE(made.stat().st_mode) & 0o077, 0)


class CarryOverTests(SimpleTestCase):
    """scripts/carry_over.py: the first Wi-Fi start brings over what was made on this laptop. Scratch files only."""

    def run_copy(self, folder):
        script = settings.BASE_DIR / "scripts" / "carry_over.py"
        return subprocess.run(
            [sys.executable, str(script), "laptop.sqlite3", "wifi.sqlite3"], cwd=folder,
            capture_output=True, text=True, timeout=60,
        )

    def laptop(self, folder, accounts=2, sessions=True):
        made = sqlite3.connect(Path(folder, "laptop.sqlite3"))
        made.execute("create table auth_user (id integer primary key, username text)")
        made.executemany("insert into auth_user (username) values (?)", [(f"person{n}",) for n in range(accounts)])
        made.execute("create table leads_lead (id integer primary key, number integer)")
        made.executemany("insert into leads_lead (number) values (?)", [(n,) for n in range(1, 8)])
        if sessions:
            made.execute("create table django_session (session_key text)")
            made.execute("insert into django_session values ('a login of the laptop site')")
        made.commit()
        made.close()

    def count(self, folder, table):
        copy = sqlite3.connect(Path(folder, "wifi.sqlite3"))
        try:
            return copy.execute(f"select count(*) from {table}").fetchone()[0]
        finally:
            copy.close()

    def test_accounts_and_leads_come_over_and_logins_do_not(self):
        with tempfile.TemporaryDirectory() as folder:
            self.laptop(folder)
            done = self.run_copy(folder)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Brought over the 2 account(s)", done.stdout)
            self.assertEqual((self.count(folder, "auth_user"), self.count(folder, "leads_lead")), (2, 7))
            self.assertEqual(self.count(folder, "django_session"), 0)
            self.assertEqual(stat.S_IMODE(Path(folder, "wifi.sqlite3").stat().st_mode) & 0o077, 0)  # owner only
            self.assertEqual(sorted(os.listdir(folder)), ["laptop.sqlite3", "wifi.sqlite3"])  # nothing half-made left
            laptop = sqlite3.connect(Path(folder, "laptop.sqlite3"))
            self.assertEqual(laptop.execute("select count(*) from django_session").fetchone()[0], 1)  # source untouched
            laptop.close()

    def test_nothing_to_bring_makes_no_wifi_database(self):
        for prepare in [lambda folder: Path(folder, "laptop.sqlite3").touch(), lambda folder: self.laptop(folder, accounts=0)]:
            with tempfile.TemporaryDirectory() as folder:
                prepare(folder)
                done = self.run_copy(folder)
                self.assertEqual((done.returncode, done.stdout), (0, ""))
                self.assertEqual(os.listdir(folder), ["laptop.sqlite3"])

    def test_a_copy_that_fails_stops_the_start_and_leaves_no_wifi_database(self):
        with tempfile.TemporaryDirectory() as folder:  # the laptop file cannot be read as a database at all
            Path(folder, "laptop.sqlite3").write_bytes(b"this is not a database, " * 200)
            failed = self.run_copy(folder)
            self.assertNotEqual(failed.returncode, 0)  # start.sh runs with "set -e": it stops before migrate
            self.assertIn("so it was not started. Nothing was changed or lost.", failed.stderr)
            self.assertEqual(os.listdir(folder), ["laptop.sqlite3"])
        with tempfile.TemporaryDirectory() as folder:  # it fails after the copy was written, before it got its name
            self.laptop(folder, sessions=False)
            Path(folder, "wifi.sqlite3.part").write_text("left by an earlier start that was stopped")
            failed = self.run_copy(folder)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(os.listdir(folder), ["laptop.sqlite3"])  # no Wi-Fi database, so the next start tries again
