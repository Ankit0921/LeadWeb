"""Build 10, the daily backup (manage.py backup, scripts/backup.sh). Temporary folders only: no real database is
read or written here, and nothing is installed."""

import datetime
import io
import sqlite3
import stat
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from django.utils import timezone


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


class BackupTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.db = self.folder / "leads.sqlite3"
        self.live = sqlite3.connect(self.db)  # held open like the server's, in WAL mode, with rows still in the WAL
        self.addCleanup(self.live.close)
        self.live.execute("PRAGMA journal_mode=WAL")
        self.live.execute("create table leads_lead (id integer primary key, number integer)")
        self.add_rows(3)
        self.today = timezone.localdate()
        self.copy = self.folder / "backups" / f"leads-{self.today:%Y-%m-%d}.sqlite3"

    def add_rows(self, count):
        self.live.executemany("insert into leads_lead (number) values (?)", [(n,) for n in range(count)])
        self.live.commit()

    def backup(self, source=None, *args):
        out = io.StringIO()
        with mock.patch("leads.management.commands.backup.database_file", return_value=source or self.db):
            call_command("backup", *args, stdout=out)
        return out.getvalue()

    def rows(self, path):
        copy = sqlite3.connect(path)
        try:
            return copy.execute("select count(*) from leads_lead").fetchone()[0]
        finally:
            copy.close()

    def test_a_whole_copy_owner_only_with_the_rows_still_in_the_wal(self):
        said = self.backup()
        self.assertEqual(said, f"Backed up to {self.copy} ({self.copy.stat().st_size:,} bytes).\n")
        self.assertEqual(self.rows(self.copy), 3)
        self.assertEqual((mode(self.copy), mode(self.copy.parent)), (0o600, 0o700))
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()), [self.copy.name])  # no ".part" left
        self.assertEqual(self.live.execute("select count(*) from leads_lead").fetchone()[0], 3)  # the source is unchanged

    def test_a_second_run_the_same_day_replaces_that_days_copy(self):
        self.backup()
        self.add_rows(2)
        self.backup()
        self.assertEqual(self.rows(self.copy), 5)
        self.assertEqual(len(list(self.copy.parent.iterdir())), 1)

    def test_the_copy_before_a_start_is_kept_beside_the_days_copy(self):
        self.backup(None, "--before-start")  # the start, before its migration
        self.add_rows(2)
        self.backup()  # a restart's copy or the evening's: it must not replace the one from before the migration
        self.backup()
        start = [p for p in self.copy.parent.iterdir() if p.name != self.copy.name]
        self.assertEqual(len(start), 1)
        self.assertRegex(start[0].name, rf"^leads-{self.today:%Y-%m-%d}-before-start-\d{{4}}\.sqlite3$")
        self.assertEqual((self.rows(start[0]), self.rows(self.copy), mode(start[0])), (3, 5, 0o600))
        old = start[0].parent / f"leads-{self.today - datetime.timedelta(days=30):%Y-%m-%d}-before-start-0930.sqlite3"
        old.write_text("x")
        self.backup(None, "--before-start")  # same minute: replaces its own copy only; the 30-day-old one goes
        self.assertEqual(sorted(p.name for p in self.copy.parent.iterdir()), sorted([self.copy.name, start[0].name]))

    def test_copies_older_than_30_days_go_and_nothing_else_is_touched(self):
        folder = self.folder / "backups"
        folder.mkdir(mode=0o755)  # made by hand with other rights: set to owner-only again
        names = {age: f"leads-{self.today - datetime.timedelta(days=age):%Y-%m-%d}.sqlite3" for age in (29, 30, 45)}
        others = ["notes.txt", "leads-2020-01-01.sqlite3.bak", "my-leads-2020-01-01.sqlite3", "leads-latest.sqlite3"]
        for name in [*names.values(), *others]:
            (folder / name).write_text("x")
        self.backup()
        left = sorted(p.name for p in folder.iterdir())
        self.assertEqual(left, sorted([self.copy.name, names[29], *others]))
        self.assertEqual(mode(folder), 0o700)

    def test_no_database_or_a_damaged_one_is_said_and_leaves_nothing_behind(self):
        with self.assertRaisesMessage(CommandError, "There is no database at"):
            self.backup(self.folder / "missing.sqlite3")
        self.assertFalse((self.folder / "missing.sqlite3").exists())  # never made by the look
        junk = self.folder / "junk" / "leads.sqlite3"
        junk.parent.mkdir()
        junk.write_bytes(b"not a database at all" * 100)
        with self.assertRaisesMessage(CommandError, "The backup failed"):
            self.backup(junk)
        self.assertEqual(list((junk.parent / "backups").iterdir()), [])

    def test_the_scripts_parse_and_the_wifi_start_backs_up_before_it_migrates(self):
        for script in ("backup.sh", "start.sh"):
            path = settings.BASE_DIR / "scripts" / script
            self.assertEqual(subprocess.run(["bash", "-n", str(path)], capture_output=True).returncode, 0, script)
        start = (settings.BASE_DIR / "scripts" / "start.sh").read_text()
        self.assertLess(start.index("manage.py backup"), start.index("manage.py migrate"))
        self.assertIn("so LeadWeb was not started", start)
        daily = (settings.BASE_DIR / "scripts" / "backup.sh").read_text()
        self.assertIn("<key>Hour</key><integer>21</integer>", daily)
        self.assertIn('LEADWEB_ENV_FILE="$LIVE_ENV" $py manage.py backup', daily)
        self.assertIn("backups/", (settings.BASE_DIR / ".gitignore").read_text().split())

    def run_install(self, result):
        """scripts/backup.sh install with a stand-in launchctl and osascript and a home folder of its own: nothing is
        installed, and the real launchctl (/bin) is not on the PATH. The stand-in's test run writes `result` to the log."""
        here = Path(tempfile.mkdtemp(dir=self.folder))
        home, fake = here / "home", here / "bin"
        fake.mkdir()
        for tool in ("bash", "cat", "mkdir", "rm", "sleep", "date"):  # from /bin, which holds the real launchctl
            (fake / tool).symlink_to(f"/bin/{tool}")
        (fake / "osascript").write_text("#!/bin/bash\n")
        (fake / "launchctl").write_text(
            '#!/bin/bash\ncase "$1" in kickstart) [ -n "$RESULT" ] && echo "$RESULT" >>"$HOME/LeadWebData/backup.log";;\n'
            'print) echo "state = not running";; esac\nexit 0\n'
        )
        for tool in ("osascript", "launchctl"):
            (fake / tool).chmod(0o700)
        env = {"HOME": str(home), "PATH": f"{fake}:/usr/bin", "RESULT": result}
        script = settings.BASE_DIR / "scripts" / "backup.sh"
        done = subprocess.run(["/bin/bash", str(script), "install"], capture_output=True, text=True, env=env, timeout=60)
        return done, home / "Library" / "LaunchAgents" / "local.leadweb.backup.plist"

    def test_install_says_on_only_after_its_first_run_worked(self):
        done, plist = self.run_install("RESULT: ok")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Daily backup on: every day at 21:00, and one copy was just made.", done.stdout)
        self.assertTrue(plist.is_file())
        for result in ("RESULT: FAILED", ""):  # failed, or blocked before it could write anything
            done, plist = self.run_install(result)
            self.assertEqual(done.returncode, 1, result)
            self.assertIn("The daily backup is NOT on", done.stdout)
            self.assertNotIn("Daily backup on", done.stdout)
            self.assertFalse(plist.exists())  # nothing left that would fail every evening
        daily = (settings.BASE_DIR / "scripts" / "backup.sh").read_text()
        self.assertIn('display notification "The LeadWeb backup FAILED', daily)  # a failed evening run is said on screen
