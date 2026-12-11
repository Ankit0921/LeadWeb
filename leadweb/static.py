"""Addresses of the static files (the CSS, the script, the flags) carry the file's change time: app.css?v=1796094895.

A browser keeps its own copy of these files. When a file changes, its address changes with it, so every browser
fetches the new copy on its next page. Seen on 2026-12-01: the dev server sends these files with no cache header,
and Chrome kept an old app.css for hours, even across a normal reload, so a new page showed without its styles.
"""

import os

from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import StaticFilesStorage


class VersionedStaticStorage(StaticFilesStorage):
    def url(self, name):
        address = super().url(name)
        found = finders.find(name)  # the file in leads/static; the live server serves the copy collectstatic made of it
        return f"{address}?v={int(os.stat(found).st_mtime)}" if found else address
