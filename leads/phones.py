"""Repeats: a lead whose phone number is already on an older lead of the same client type is marked "Repeat of
No. X" (owner's answer 6, 2026-12-10). Every row of a file still comes in; the mark only says so.

Numbers are compared by their last 9 digits (phone_key), kept on each lead and indexed. Which column holds the
number is the client type's phone_column: picked at an import by its title, changed on the set-up page. A row with
nothing in that column is read from any other column whose title says phone, because a later file may call it
"Phone Number" or "Mobile" (a new column then).
Nothing here is ever fetched or sent anywhere."""

import re

from django import forms
from django.contrib import messages
from django.db.models import Exists, Min, OuterRef
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_POST

from leadweb.security import rate_limit

from .locks import refuse_changes_when_locked
from .models import ClientType, Lead
from .services import audit

# A column title that says "phone". Short words only as whole words, so "Hotel" or "Cancellation" is no phone.
PHONE_TITLE = re.compile(r"phone|mobile|whatsapp|contact\s*(?:no\b|number)|\b(?:tel|cell)\b", re.IGNORECASE)
NONE = -1  # phone_column when the set-up page says "No phone column"


def phone_key(text):
    """The last 9 digits of a phone cell; "" when it has fewer than 7 digits (no phone number then).
    ponytail: last 9 digits make "+44 1622 000111" and "01622 000111" match; two numbers from different countries
    could share their last 9 digits, which is rare inside one client type."""
    digits = re.sub(r"[^0-9]", "", text or "")  # ASCII digits only
    return digits[-9:] if len(digits) >= 7 else ""


def pick_column(titles):
    """The place of the first title that says phone, or None."""
    return next((at for at, title in enumerate(titles) if PHONE_TITLE.search(title)), None)


def phone_title(client_type, columns=None):
    """The title of the client type's phone column, or None."""
    columns = client_type.columns if columns is None else columns
    at = client_type.phone_column
    return columns[at] if at is not None and 0 <= at < len(columns) else None


def phone_titles(client_type, columns=None):
    """The titles a lead's phone number is read from, in order: the phone column, then every other title that says
    phone. None at all when the set-up page says "No phone column"."""
    columns = client_type.columns if columns is None else columns
    if client_type.phone_column == NONE:
        return []
    first = phone_title(client_type, columns)
    return ([first] if first else []) + [title for title in columns if title != first and PHONE_TITLE.search(title)]


def key_of(cells, titles):
    """phone_key of the first of these cells ({title: text}) that holds a phone number, or ""."""
    return next((key for key in (phone_key(cells.get(title, "")) for title in titles) if key), "")


def key_for(client_type, cells):
    """phone_key of a lead with these cells ({title: text}), for a lead added or changed by hand."""
    return key_of(cells, phone_titles(client_type))


def recompute(client_type, leads):
    """Set phone_key again on these leads, from the client type's phone column. Call inside a transaction.
    The changes are collected first and written after the read: no update while the read is still open."""
    titles = phone_titles(client_type)
    changed = []
    for pk, data, old in leads.values_list("pk", "data", "phone_key").iterator(chunk_size=2000):
        key = key_of(data, titles)
        if key != old:
            changed.append(Lead(pk=pk, phone_key=key))
    Lead.objects.bulk_update(changed, ["phone_key"], batch_size=1000)
    return len(changed)


def _repeats(leads, client_type):
    """The leads among `leads` whose phone_key is also on a lower-numbered lead of the client type."""
    older = Lead.objects.filter(client_type=client_type, phone_key=OuterRef("phone_key"), number__lt=OuterRef("number"))
    return leads.exclude(phone_key="").filter(Exists(older))


def repeat_note(client_type, count):
    """For the import message: how many of the `count` rows just imported (the newest numbers) are repeats.
    " 2 rows have a phone number ..." with its leading space; when none of them has a phone number, a word that they
    were not checked (unless the set-up page says "No phone column"); else "". Call inside the import's transaction."""
    last, column = ClientType.objects.values_list("last_number", "phone_column").get(pk=client_type.pk)
    new = client_type.leads.filter(number__gt=last - count)
    if column != NONE and not new.exclude(phone_key="").exists():
        return (
            " No phone numbers were found in these rows, so they were not checked for repeats. If they have a phone "
            "column, choose it on the set-up page (Phone column)."
        )
    repeats = _repeats(new, client_type).count()
    if not repeats:
        return ""
    said, marked = ("1 row has", "it is") if repeats == 1 else (f"{repeats:,} rows have", "they are")
    return f" {said} a phone number already in this client type: {marked} marked “Repeat”."


def repeat_of(client_type, leads):
    """{lead pk: the lowest row number with the same phone} for those of `leads` that repeat an older row. One query."""
    keys = {lead.phone_key for lead in leads if lead.phone_key}
    if not keys:
        return {}
    first = dict(client_type.leads.filter(phone_key__in=keys).values_list("phone_key").annotate(first=Min("number")))
    return {lead.pk: first[lead.phone_key] for lead in leads if lead.phone_key and first[lead.phone_key] < lead.number}


def same_phone(client_type, lead):
    """The lowest-numbered other lead with this lead's phone (for "Same phone as No. X" on its page), or None."""
    if not lead.phone_key:
        return None
    return client_type.leads.filter(phone_key=lead.phone_key).exclude(pk=lead.pk).only("pk", "number").first()


class PhoneColumnForm(forms.Form):
    """The "Phone column" box of the set-up page: one of this client type's columns, or none."""

    column = forms.ChoiceField(label="Phone numbers are in")

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["column"].choices = [("none", "No phone column"), *((str(at), t) for at, t in enumerate(client_type.columns))]
        at = client_type.phone_column
        self.fields["column"].initial = str(at) if at is not None and at >= 0 else "none"
        self.title = phone_title(client_type)  # what a locked list's set-up page says instead of the box


@require_POST
@rate_limit("write", 120, 60)  # the same allowance as every other change (views.writes)
@refuse_changes_when_locked  # its transaction holds the write lock: the choice and every row's key change together
def phone_column(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    form = PhoneColumnForm(client_type, request.POST)
    back = f"{reverse('setup', args=[pk])}#phone"
    if not form.is_valid():
        messages.error(request, "That is not a column of this list. Nothing was changed. Press Sync and try again.")
        return redirect(back)
    at = NONE if form.cleaned_data["column"] == "none" else int(form.cleaned_data["column"])
    client_type.phone_column = at
    client_type.save(update_fields=["phone_column"])
    recompute(client_type, client_type.leads.all())
    audit(request, "type.phone_column", f"client type {pk}: column {at}")  # the column's place only, never cell text
    if at == NONE:
        messages.success(request, "No phone column: no row is marked “Repeat”.")
    else:
        repeats = _repeats(client_type.leads.all(), client_type).count()
        messages.success(
            request, f"Phone numbers are now read from “{client_type.columns[at]}”. {repeats:,} rows are marked “Repeat”."
        )
    return redirect(back)
