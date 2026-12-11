"""Locking a client type: while it is locked, nothing in it can be changed by anyone.

Any signed-in person can lock a client type and chooses a password for that lock. The pages then say who
locked it and when. Looking, searching, copying and downloading still work; labels, bulk changes, deletes,
imports, giving and dividing rows, and region changes are all refused by the server (not only hidden).
Unlocking takes the lock's password. Only its hash (argon2id) is stored.

Who can undo a lock whose password is forgotten: the host, on the server laptop itself, with
`manage.py removelock "<name>"`. There is no way round the password inside the site, on purpose: every
account has the same rights, so any in-site way round it would make the lock worth nothing.

One imported file ("Bhaktapur · Data 1") can be locked on its own (build 12, owner's answers of 2026-12-11): one
press, no password, anyone signed in locks or unlocks it. It guards against slips, not against people. Its rows
then take no change: a change of one of them is refused, and a change of many rows, a delete, a Divide or a give
leaves them as they are and says how many. Deleting a region or a client type that holds a locked file is refused.
Imports, adding a lead by hand, looking, copying and downloading still work.
"""

import operator
import time
from functools import reduce, wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponseBadRequest, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from leadweb.security import rate_limit

from .models import UNLOCKED, ClientType, Lead, Sheet
from .services import audit


# Wrong unlock tries on one client type per hour, whoever sends them. The limit per person alone is not enough:
# every account can add accounts, and each new account would bring ten more tries.
TRIES_PER_LIST = 20

# Views of one lead that refuse a change to a locked file's lead themselves (record.py, followups.py), with the
# typed text kept or back on Your day; refuse_changes_when_locked refuses it for every other view of one lead.
OWN_FILE_CHECK = {"lead", "lead_edit", "lead_take", "followup_done", "followup_remove"}
# Of those, the ones with boxes to type in refuse a locked client type themselves too (type_refusal), drawing the form
# again with what was typed: the decorator's way back to the lead would throw it away.
OWN_TYPE_CHECK = {"lead", "lead_edit", "lead_take"}


def describe(client_type):
    """"Locked by ankit on 28 Nov 2026, 00:45 Nepal time." for a locked client type."""
    who = client_type.locked_by.username if client_type.locked_by else "someone"
    return f"Locked by {who} on {timezone.localtime(client_type.locked_at):%d %b %Y, %H:%M} Nepal time."


def type_refusal(client_type, typed=False):
    """For the views in OWN_TYPE_CHECK: the refusal of a change while the client type is locked, or "". `typed` as in
    file_refusal. Read inside refuse_changes_when_locked's transaction, so a lock put on while the press waited counts."""
    if not client_type.locked_at:
        return ""
    again = " When it is unlocked, press Save again: what you typed stays here." if typed else " Unlock it first, on the set-up page."
    return f"{describe(client_type)} Nothing was saved.{again}"


def refuse_changes_when_locked(view):
    """Put on every view that changes a client type's rows or set-up (its `pk` is the client type's).
    While that client type is locked, a POST changes nothing and the person is told who locked it and when."""

    @wraps(view)
    def wrapped(request, pk, *args, **kwargs):
        if request.method != "POST":
            return view(request, pk, *args, **kwargs)
        # One transaction around the look at the lock and the change itself. It takes the database's write lock
        # first (settings: transaction_mode IMMEDIATE), so a change that had to wait its turn behind a long import
        # sees a lock that was put on while it waited. The views' own transactions nest inside this one.
        with transaction.atomic():
            locked = ClientType.objects.filter(pk=pk, locked_at__isnull=False).select_related("locked_by").first()
            if locked and request.resolver_match.url_name not in OWN_TYPE_CHECK:
                messages.error(request, f"{describe(locked)} Nothing was changed. Unlock it first, on the set-up page.")
                if "lead_pk" in kwargs:  # one of a lead's follow-ups, or another change of one lead: back to that lead
                    return redirect("lead", pk, kwargs["lead_pk"])
                # Back to the table or the board it came from; every other change goes to the set-up page.
                back = {"leads": "leads", "file_lock": "leads", "board_move": "board"}.get(request.resolver_match.url_name, "setup")
                return redirect(back, pk)
            # A lead of a locked file takes no change either. The views in OWN_FILE_CHECK look at that themselves, in
            # this same transaction, so a refusal keeps what was typed or goes back to where it was pressed.
            if "lead_pk" in kwargs and request.resolver_match.url_name not in OWN_FILE_CHECK:
                refusal = file_refusal(Lead.objects.filter(pk=kwargs["lead_pk"], client_type_id=pk))
                if refusal:
                    messages.error(request, refusal)
                    return redirect("lead", pk, kwargs["lead_pk"])
            return view(request, pk, *args, **kwargs)

    return wrapped


class LockForm(forms.Form):
    """The password is typed twice: a slip in a password nobody can read back would lock the list for good."""

    password1 = forms.CharField(max_length=128, strip=False, widget=forms.PasswordInput, label="Password for this lock")
    password2 = forms.CharField(max_length=128, strip=False, widget=forms.PasswordInput, label="The same password again")

    def clean(self):
        data = super().clean()
        if data.get("password1") and data.get("password2") and data["password1"] != data["password2"]:
            raise forms.ValidationError("The two passwords are not the same. Nothing was locked.")
        return data


class UnlockForm(forms.Form):
    password = forms.CharField(max_length=128, strip=False, widget=forms.PasswordInput, label="Password of this lock")


@require_POST
@rate_limit("lock", 30, 3600)
def lock(request, pk):
    form = LockForm(request.POST)
    with transaction.atomic():  # two people locking at the same moment: the first one's lock and password stand
        client_type = get_object_or_404(ClientType.objects.select_related("locked_by"), pk=pk)
        if client_type.locked_at:
            messages.error(request, f"{describe(client_type)} It cannot be locked a second time.")
        elif not form.is_valid():
            messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))
        else:
            client_type.locked_at, client_type.locked_by = timezone.now(), request.user
            client_type.lock_password = make_password(form.cleaned_data["password1"])
            client_type.save(update_fields=["locked_at", "locked_by", "lock_password"])
            audit(request, "type.lock", f"client type {pk}")
            messages.success(request, "Locked. Nothing in this list can be changed until it is unlocked with that password.")
    return redirect("setup", pk)


@require_POST
@rate_limit("unlock", 10, 3600)  # ten tries an hour per person: a guessed lock password takes a long time
def unlock(request, pk):
    form = UnlockForm(request.POST)
    with transaction.atomic():
        client_type = get_object_or_404(ClientType, pk=pk)
        tries = f"unlock-tries:{pk}:{int(time.time() // 3600)}"  # kept in this server process, like the rate limits
        if not client_type.locked_at:
            messages.error(request, "This list is not locked.")
        elif cache.get(tries, 0) >= TRIES_PER_LIST:
            messages.error(request, "Too many wrong passwords were tried on this lock in the last hour. It stays locked until the next full hour.")
        elif form.is_valid() and check_password(form.cleaned_data["password"], client_type.lock_password):
            client_type.locked_at, client_type.locked_by, client_type.lock_password = None, None, ""
            client_type.save(update_fields=["locked_at", "locked_by", "lock_password"])
            audit(request, "type.unlock", f"client type {pk}")
            messages.success(request, "Unlocked. The list can be changed again.")
        else:
            cache.add(tries, 0, 3600)
            cache.incr(tries)
            audit(request, "type.unlock.refused", f"client type {pk}")  # shows on the Activity page who tried
            messages.error(request, "That is not the password of this lock. The list stays locked.")
    return redirect("setup", pk)


# --- One file's lock (build 12) ---

LOCKED = Q(sheet__locked_at__isnull=False)  # leads of a locked file: the other side of models.UNLOCKED


def file_name(sheet):
    """"Bhaktapur · Data 1"."""
    return f"{sheet.region.name} · {sheet}"


def describe_file(sheet):
    """"Bhaktapur · Data 1 locked by asha on 11 Dec 2026, 10:40 Nepal time." for a locked file."""
    who = sheet.locked_by.username if sheet.locked_by else "someone"
    return f"{file_name(sheet)} locked by {who} on {timezone.localtime(sheet.locked_at):%d %b %Y, %H:%M} Nepal time."


def file_lock_of(lead):
    """describe_file of the lead's file when that file is locked, else "". Needs lead.sheet with its region."""
    return describe_file(lead.sheet) if lead.sheet and lead.sheet.locked_at else ""


def file_refusal(rows, typed=False):
    """The refusal for a change to these rows (a queryset of one row, mostly) when one is in a locked file, or "".
    typed: for a form drawn again with what was typed in it (Log, Edit details), whose Save stays on."""
    lead = rows.filter(LOCKED).select_related("sheet__region", "sheet__locked_by").first()
    again = " When it is unlocked, press Save again: what you typed stays here." if typed else ""
    return f"{describe_file(lead.sheet)} Its rows cannot be changed. Nothing was saved.{again}" if lead else ""


def skip_locked(rows):
    """(the rows of `rows` in no locked file, how many rows of locked files were left out) for a change of many rows."""
    return rows.filter(UNLOCKED), rows.filter(LOCKED).count()


def left_note(count):
    """What a change of many rows adds to its message about the rows it left out ("" for none)."""
    if not count:
        return ""
    return " 1 row of a locked file was left as it is." if count == 1 else f" {count:,} rows of locked files were left as they are."


def left_out(client_type, mode, plan=(), region=None, free_only=True, given=(), from_bottom=False):
    """How many rows of locked files a give or a divide (services.give / services.divide) left as they are: the
    locked rows among the ones it would have looked at. `mode` and `plan` as in GiveForm. For "count", `given` (the
    pins it made) narrows that to the rows it stepped over on its way from the top (or the bottom)."""
    rows = client_type.leads.filter(LOCKED)
    if region:
        rows = rows.filter(region=region)
    if mode == "split":
        rows = rows.filter(status="")
    elif mode == "count":
        if free_only:
            rows = rows.filter(assigned_to=None)
        if given and from_bottom:
            rows = rows.filter(number__gte=min(pin.n_from for pin in given))
        elif given:
            rows = rows.filter(number__lte=max(pin.n_to for pin in given))
    elif mode == "range":
        rows = rows.filter(reduce(operator.or_, (Q(number__range=(first, last)) for _, first, last in plan)))
    elif mode == "region":
        rows = rows.filter(region__in=[place for _, place in plan])
    return rows.count()


def delete_refusal(client_type_pk, region=None):
    """The refusal for deleting a client type, or one region of it, that holds a locked file, or "". A region holds a
    locked file when the file is its own, or when a row of that file was moved into it (Edit or a bulk Region change)."""
    sheets = Sheet.objects.filter(region__client_type_id=client_type_pk, locked_at__isnull=False).select_related("region")
    if region:
        sheets = sheets.filter(Q(region=region) | Q(leads__region=region)).distinct()
    names = [file_name(sheet) for sheet in sheets]
    if not names:
        return ""
    one = len(names) == 1
    return f"{', '.join(names)} {'is' if one else 'are'} locked. Unlock {'it' if one else 'them'} first. Nothing was deleted."


@require_POST
@rate_limit("write", 120, 60)  # the allowance of views.writes (same name, same counter); views imports this module
@refuse_changes_when_locked  # a locked client type takes no file lock either; its transaction holds the write lock
def file_lock(request, pk, sheet_pk):
    """Lock or unlock one file with one press. "do" says which, so a second press or an old page never undoes it."""
    sheet = get_object_or_404(Sheet.objects.select_related("region", "locked_by"), pk=sheet_pk, region__client_type_id=pk)
    do = request.POST.get("do")
    if do not in ("lock", "unlock"):
        return HttpResponseBadRequest()
    name = file_name(sheet)
    if (do == "lock") == bool(sheet.locked_at):
        messages.info(request, f"{name} was {'locked' if sheet.locked_at else 'not locked'} already. Nothing changed.")
    else:
        sheet.locked_at, sheet.locked_by = (timezone.now(), request.user) if do == "lock" else (None, None)
        sheet.save(update_fields=["locked_at", "locked_by"])
        audit(request, f"sheet.{do}", f"client type {pk}: region {sheet.region_id} ({sheet.region.name}), sheet {sheet.pk} ({sheet})")
        said = "Its rows cannot be changed until it is unlocked." if do == "lock" else "Its rows can be changed again."
        messages.success(request, f"{'Locked' if do == 'lock' else 'Unlocked'} {name}. {said}")
    return redirect(f"{reverse('leads', args=[pk])}?{QueryDict(request.POST.get('qs', '')).urlencode()}")  # X03
