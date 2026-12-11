import secrets

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db import models
from django.db.models.functions import Lower
from django.dispatch import receiver


class ClientType(models.Model):
    """A section of leads, e.g. "Solar panel clients". Its columns grow as files are imported."""

    name = models.CharField(max_length=80, unique=True)
    columns = models.JSONField(default=list, editable=False)  # column titles, in display order
    # Highest row number ever used; never goes down, so a deleted row's number is not handed out again.
    last_number = models.PositiveIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    # The lock (leads/locks.py). While locked_at is set, nothing in this client type can be changed by anyone.
    # lock_password is the hash (argon2id) of the password chosen when it was locked, never the text.
    locked_at = models.DateTimeField(null=True, blank=True, editable=False)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+"
    )
    lock_password = models.CharField(max_length=128, blank=True, editable=False)
    # Which column holds the phone number, for the "Repeat" marks (leads/phones.py): its place in `columns`.
    # None: not decided yet (the next import picks one by its title); -1: none, chosen on the set-up page.
    phone_column = models.SmallIntegerField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Region(models.Model):
    """A location a lead of this client type can belong to."""

    client_type = models.ForeignKey(ClientType, on_delete=models.CASCADE, related_name="regions")
    name = models.CharField(max_length=80)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["client_type", "name"], name="unique_region_per_type")]

    def __str__(self):
        return self.name


class Sheet(models.Model):
    """One imported file: its rows show as "Data 1", "Data 2", ... of their region, like the sheet tabs at the foot
    of a workbook. Numbered per region in import order; a number is never handed out twice, like row numbers."""

    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="sheets")
    number = models.PositiveIntegerField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # The file's own lock (leads/locks.py): while locked_at is set, none of its rows can be changed by anyone. One
    # press locks or unlocks it, no password (owner's choice of 2026-12-11), unlike the lock of a whole client type.
    locked_at = models.DateTimeField(null=True, blank=True, editable=False)
    locked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["region__name", "number"]
        constraints = [models.UniqueConstraint(fields=["region", "number"], name="unique_sheet_number_per_region")]

    def __str__(self):
        return f"Data {self.number}"


# Leads no file lock freezes: added by hand (no file), or of a file nobody has locked. Here, not in locks.py, because
# services.py needs it and locks.py imports services.py.
UNLOCKED = models.Q(sheet=None) | models.Q(sheet__locked_at=None)


def new_label_key():
    return secrets.token_hex(4)


class Label(models.Model):
    """A label a row can carry (Demo, Closed, Cancel, ...), the same for every client type. Added, renamed,
    recoloured and removed on the Labels page (leads/labels.py). A row keeps the label's key in Lead.status. The
    key never changes, so a new name or colour moves no row; a label is removed only while no row carries it."""

    class Colour(models.TextChoices):  # each has its class c-<value> in app.css: no inline style (CSP)
        BLUE = "blue", "Blue"
        GREEN = "green", "Green"
        RED = "red", "Red"
        AMBER = "amber", "Amber"
        ORANGE = "orange", "Orange"
        PURPLE = "purple", "Purple"
        TEAL = "teal", "Teal"
        PINK = "pink", "Pink"
        BROWN = "brown", "Brown"
        GREY = "grey", "Grey"

    key = models.CharField(max_length=10, unique=True, default=new_label_key, editable=False)
    name = models.CharField(max_length=30)
    colour = models.CharField(max_length=10, choices=Colour.choices, default=Colour.BLUE)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), name="unique_label_name", violation_error_message="There is already a label with this name."
            )
        ]

    def __str__(self):
        return self.name


class Lead(models.Model):
    client_type = models.ForeignKey(ClientType, on_delete=models.CASCADE, related_name="leads")
    number = models.PositiveIntegerField()  # row number inside the client type; used to allocate ranges
    data = models.JSONField(default=dict)  # {column title: cell text}, exactly as imported
    search = models.TextField(blank=True)  # all cell text, lowercased, for the search box
    # The last 9 digits of its phone cell (phones.phone_key), "" without one: rows sharing it are "Repeat"s.
    phone_key = models.CharField(max_length=9, blank=True, default="", editable=False)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads")
    # The imported file the row came from ("Data 1" of its region, ...). None for rows imported before 2026-12-01.
    sheet = models.ForeignKey(Sheet, null=True, blank=True, editable=False, on_delete=models.SET_NULL, related_name="leads")
    status = models.CharField(max_length=10, blank=True, db_index=True)  # its Label's key; "" is no label
    status_changed_at = models.DateTimeField(null=True, blank=True)  # set by the server when the label changes
    status_changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="leads"
    )
    # Last change of any kind (label, region, person). Used to spot two people changing the same row.
    changed_at = models.DateTimeField(null=True, blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]
        constraints = [models.UniqueConstraint(fields=["client_type", "number"], name="unique_number_per_type")]
        # The "Repeat" look-up (phones._repeats): same client type, same phone, a lower row number, one index seek.
        indexes = [models.Index(fields=["client_type", "phone_key", "number"], name="lead_phone_repeat")]


class Activity(models.Model):
    """One entry on a lead's timeline (leads/record.py): a call, a meeting, an email, a note or a follow-up done."""

    class Kind(models.TextChoices):
        CALL = "call", "Call"
        MEETING = "meeting", "Meeting"
        EMAIL = "email", "Email"
        NOTE = "note", "Note"
        DONE = "done", "Follow-up done"

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="activities")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    text = models.TextField(blank=True)  # the forms cap it at 2,000 characters
    # The NAME of the label this entry moved the row to ("No label" when it took the label away), "" for no move.
    # The name, not the key: the timeline keeps saying what it was even after the label is renamed or removed.
    label = models.CharField(max_length=30, blank=True)

    class Result(models.TextChoices):
        """How a call went, picked with one click on the Log form; "" for no result (and for every other kind)."""

        SPOKE = "spoke", "Spoke"
        NO_ANSWER = "no_answer", "No answer"
        VOICEMAIL = "voicemail", "Voicemail"
        CALL_BACK = "call_back", "Call back later"
        WRONG_NUMBER = "wrong_number", "Wrong number"

    result = models.CharField(max_length=20, choices=Result.choices, blank=True, default="")
    # Sonetel's AI call summary, pasted by hand (no link to Sonetel: owner's choice of 2026-12-10). PII like `text`.
    summary = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class FollowUp(models.Model):
    """A next step for a lead, due on a day, for one person. Open while done_at is empty."""

    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="follow_ups")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="follow_ups")
    due = models.DateField(db_index=True)
    what = models.CharField(max_length=200)
    done_at = models.DateTimeField(null=True, blank=True)
    done_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due", "id"]


class Pin(models.Model):
    """Left for a person when rows are given to them: which rows, how many, by whom, when."""

    client_type = models.ForeignKey(ClientType, on_delete=models.CASCADE, related_name="pins")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pins")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    n_from = models.PositiveIntegerField()
    n_to = models.PositiveIntegerField()
    count = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


class ClockChoice(models.Model):
    """The city one person picked for each of the three clocks in the top bar (leads/clocks.py).
    No row means the first city of each list."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="clock_choice")
    au = models.CharField(max_length=40, default="Sydney")
    us = models.CharField(max_length=40, default="New York")
    uk = models.CharField(max_length=40, default="London")


class AuditLog(models.Model):
    """Who did what, when, from where (check 42). Holds IDs and counts only, never lead data. No edit UI exists."""

    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=300, blank=True)
    ip = models.GenericIPAddressField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]


def _ip(request):
    return request.META.get("REMOTE_ADDR") if request else None


@receiver(user_logged_in)
def _log_login(sender, request, user, **kwargs):
    AuditLog.objects.create(actor=user, action="login", ip=_ip(request))


@receiver(user_login_failed)
def _log_failed_login(sender, credentials, request=None, **kwargs):
    # The audit log does not store the typed username: people sometimes type their password into that box.
    # The lockout table (django-axes) keeps only a keyed hash of it (leadweb.security.lockout_key).
    AuditLog.objects.create(action="login.failed", ip=_ip(request))
