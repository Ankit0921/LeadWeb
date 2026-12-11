"""A copy of the database, made with SQLite's own backup (a whole, consistent copy even while the server runs; never
a file copy of a live WAL database). On this laptop only (owner's choice, 2026-12-10): a lost or dead laptop loses
the copies too.

    .venv/bin/python manage.py backup                                          (laptop-only site, .env)
    LEADWEB_ENV_FILE=~/LeadWebData/live.env .venv/bin/python manage.py backup  (Wi-Fi site)

The copy goes into a "backups" folder next to the database file (mode 700), named leads-<YYYY-MM-DD>.sqlite3 by the
Nepal date (mode 600). A second run the same day replaces that day's copy; the copy is written under another name and
renamed last, so a run stopped halfway leaves the older copy whole. Each copy is checked with PRAGMA integrity_check.
With --before-start the copy is leads-<YYYY-MM-DD>-before-start-<HHMM>.sqlite3, which no later run that day replaces:
it is the way back from what the start itself changed (a migration), also after a restart or the evening's copy.
Copies of those exact names older than KEEP_DAYS are deleted; nothing else in the folder is touched.
scripts/backup.sh runs this once a day; scripts/start.sh runs it with --before-start before every start of the Wi-Fi
site.
"""

import datetime
import os
import re
import sqlite3
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

KEEP_DAYS = 30  # today's copy and the 29 before it
NAME = re.compile(r"leads-(\d{4}-\d{2}-\d{2})(?:-before-start-\d{4})?\.sqlite3")


def database_file():
    return Path(settings.DATABASES["default"]["NAME"])


def make_backup(source, day, name=""):
    """Copy `source` into its backups folder as that day's copy (or as `name`), check it, prune old copies.
    Returns the copy's path."""
    if not source.is_file():
        raise CommandError(f"There is no database at {source}, so nothing was backed up.")
    folder = source.parent / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    final = folder / (name or f"leads-{day:%Y-%m-%d}.sqlite3")
    part = folder / f"{final.name}.part"
    part.unlink(missing_ok=True)  # left by a run that was stopped halfway
    try:
        reader = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)  # never creates or changes it
        try:
            copy = sqlite3.connect(part)
            try:
                reader.backup(copy)
                checked = copy.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                copy.close()
        finally:
            reader.close()
        if checked != "ok":
            raise CommandError(f"The copy of {source} failed its check ({checked}), so it was not kept.")
        part.chmod(0o600)
        os.replace(part, final)
    except BaseException:  # also Ctrl+C: leave no half-made copy behind
        part.unlink(missing_ok=True)
        raise
    for old in folder.iterdir():
        found = NAME.fullmatch(old.name)
        if found and (day - datetime.date.fromisoformat(found[1])).days >= KEEP_DAYS:
            old.unlink()
    return final


class Command(BaseCommand):
    help = "Copy the database to the backups folder next to it (SQLite's own backup) and keep the last 30 days."

    def add_arguments(self, parser):
        parser.add_argument("--before-start", action="store_true", help="a copy of its own, kept beside the day's copy")

    def handle(self, **options):
        now = timezone.localtime()
        name = f"leads-{now:%Y-%m-%d}-before-start-{now:%H%M}.sqlite3" if options["before_start"] else ""
        try:
            copy = make_backup(database_file(), now.date(), name)
        except sqlite3.Error as error:
            raise CommandError(f"The backup failed: {error}. The database itself was only read.") from None
        self.stdout.write(f"Backed up to {copy} ({copy.stat().st_size:,} bytes).")
