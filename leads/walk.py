"""Going down a list (owner's answer 5, 2026-12-10): a lead opened from the lead table knows that table's filters,
and Save (or "No answer") opens the next lead of the same list, as the table orders it, skipping leads someone else
is working on. "Next lead →" does the same without saving. After the last one: back to the table.

The table's filters travel as a query string, are checked again by the table's own form (junk is dropped) and are
only ever put after a path of this site (X03). Also the tags on the table's rows ("on it", "Repeat")."""

from django.contrib import messages
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import urlencode
from django.views.decorators.http import require_GET

from . import phones, presence, tabs
from .forms import FilterForm
from .locks import LOCKED
from .models import UNLOCKED, ClientType

CHUNK = 50  # leads looked at per cache read while skipping the ones others are working on


def table_query(client_type, text):
    """(the table's filter form, its valid filters as a QueryDict) from a query string. "assigned" always goes in,
    empty for Everyone, so the table does not switch to Mine by itself."""
    raw = QueryDict(text[:4000])
    form = FilterForm(client_type, raw)
    form.is_valid()  # cleaned_data then holds the valid filters only
    query = QueryDict(mutable=True)
    query["assigned"] = form.cleaned_data.get("assigned") or ""  # a junk person is dropped, which is Everyone
    for name, value in form.cleaned_data.items():
        if name == "c":
            query.setlist(name, value)
        elif value not in (None, "") and name != "assigned":
            query[name] = str(value)
    page = raw.get("page", "")
    if page.isdecimal() and len(page) < 8:
        query["page"] = page
    return form, query


def lead_url(client_type_pk, lead_pk, back="", back_qs="", fu=None):
    """A lead's page, with where it was opened from when there is one (Save goes back there), and the follow-up that
    brought the person there (`fu`, a checked pk: it starts ticked as done)."""
    url = reverse("lead", args=[client_type_pk, lead_pk])
    query = {**({"back": back, "qs": back_qs} if back else {}), **({"fu": fu} if fu else {})}
    return f"{url}?{urlencode(query)}" if query else url


def next_lead(client_type, user, form, number, reading=False):
    """The pk of the first lead after row `number` in the table's list (same filters, same order: row number),
    that nobody else is working on and whose file is not locked (nothing can be logged there); None after the last
    one. It is claimed for this person at once, so two people who save at the same moment are not both sent to it
    (its page's first beat would come too late). `reading` (going on from a lead of a locked file, which is looked
    at only): the leads of locked files come too, claimed by nobody. In a locked list (`client_type` read in the
    request) every lead is looked at only: the next one comes, claimed by nobody."""
    rows = form.apply(client_type.leads.all(), user).filter(number__gt=number).order_by("number")
    if client_type.locked_at:
        return rows.values_list("pk", flat=True).first()
    rows = (rows if reading else rows.filter(UNLOCKED)).values_list("pk", "sheet__locked_at")
    start = 0
    while chunk := list(rows[start : start + CHUNK]):
        claims = presence.holders([pk for pk, _ in chunk])
        for pk, locked in chunk:
            free = pk not in claims or claims[pk]["user"] == user.pk
            if locked or (free and presence.beat(pk, user)["user"] == user.pk):
                return pk
        start += CHUNK
    return None


def next_url(request, client_type, lead):
    """Where Save, "No answer" and "Next lead →" go from a lead opened from the lead table."""
    source = request.POST if request.method == "POST" else request.GET
    form, query = table_query(client_type, source.get("qs", ""))
    reading = client_type.leads.filter(LOCKED, pk=lead.pk).exists()
    found = next_lead(client_type, request.user, form, lead.number, reading)
    if found:
        return lead_url(client_type.pk, found, "leads", query.urlencode())
    locked_after = not reading and form.apply(client_type.leads.filter(LOCKED, number__gt=lead.number), request.user).exists()
    messages.info(request, f"That was the last lead in this list{' outside locked files' if locked_after else ''}.")
    return f"{reverse('leads', args=[client_type.pk])}?{query.urlencode()}"


@require_GET
def lead_next(request, pk, lead_pk):
    """"Next lead →" on a lead's page: skip this one without logging anything."""
    client_type = get_object_or_404(ClientType, pk=pk)
    lead = get_object_or_404(client_type.leads.only("pk", "number"), pk=lead_pk)
    return redirect(next_url(request, client_type, lead))


def rows(client_type, user, page, labels, columns, sheet=None):
    """The rows of a lead table page: (lead, its Label or None, its cells, its "on it" words, the row it repeats, its
    row in the open file `sheet` or None). One cache read for the claims, one query for the repeats and, with a file
    open, one for the rows in it, whatever is on the page."""
    leads = list(page)
    marks = {label.key: label for label in labels}
    claims = presence.holders([lead.pk for lead in leads])
    repeats = phones.repeat_of(client_type, leads)
    places = tabs.places(sheet, leads) if sheet else {}
    return [
        (lead, marks.get(lead.status), [lead.data.get(t, "") for t in columns], presence.words(claims.get(lead.pk), user),
         repeats.get(lead.pk), places.get(lead.pk))
        for lead in leads
    ]
