"""Bring over what was made on this laptop before the Wi-Fi site existed. Run once by scripts/start.sh.

    carry_over.py <laptop database> <Wi-Fi database>

Copies the laptop database (accounts, leads, labels, pins, clock cities) to the Wi-Fi database's place.
Logins are not copied: each site signs them with its own secret key.

It cannot overwrite anything: start.sh calls it only while the Wi-Fi database does not exist, and the copy
is written under another name ("....part") and given its real name as the very last step. A copy that
stops halfway therefore leaves no Wi-Fi database behind, and the next start simply tries again.
A laptop file without an accounts table, or with no account in it, is "nothing to bring" and is fine.
Any other trouble reading it stops the start, so an empty Wi-Fi site is never built by mistake.
"""

import os
import sqlite3
import sys
from pathlib import Path


def carry_over(laptop, wifi):
    """Returns the number of accounts brought over (0 = there was nothing to bring)."""
    source = sqlite3.connect(Path(laptop).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if not source.execute("select count(*) from sqlite_master where name = 'auth_user'").fetchone()[0]:
            return 0  # not a LeadWeb database yet
        accounts = source.execute("select count(*) from auth_user").fetchone()[0]
        if not accounts:
            return 0
        part = f"{wifi}.part"
        try:
            if os.path.exists(part):  # left by a start that was stopped halfway
                os.remove(part)
            copy = sqlite3.connect(part)
            source.backup(copy)  # SQLite's own backup: a whole, consistent copy even while the laptop site runs
            copy.execute("delete from django_session")
            copy.commit()
            copy.close()
            os.replace(part, wifi)
        except BaseException:  # also Ctrl+C: leave nothing half-made behind
            if os.path.exists(part):
                os.remove(part)
            raise
        return accounts
    finally:
        source.close()


if __name__ == "__main__":
    try:
        brought = carry_over(sys.argv[1], sys.argv[2])
    except sqlite3.Error as error:
        sys.exit(
            "The accounts and leads made on this laptop could not be copied to the Wi-Fi site, so it was not "
            f"started. Nothing was changed or lost. Show this line to whoever looks after LeadWeb: {error}"
        )
    if brought:
        print(f"Brought over the {brought} account(s) and all leads made on this laptop at localhost:8000.")
        print("From now on use the Wi-Fi address below. Changes made at localhost:8000 stay on this laptop only.")
        print("No backup of this data is set up yet. Ask for one before many leads go in.")
