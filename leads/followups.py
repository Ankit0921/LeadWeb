"""Follow-ups: the next steps planned in "Log what happened" on a lead's page, each due on a day for one person.
The follow-ups page lists them (Overdue / Today / Upcoming / Done), "Your day" on the home page shows the signed-in
person's own, and the left menu counts what is due. Done and Remove are POSTs; split from views.py to keep it small.

Done and Remove take the client type from the URL, find the lead only among its rows and the follow-up only among
that lead's, so anything of another client type is a 404 (checks 06, 33). A locked client type takes neither
(refuse_changes_when_locked). Neither changes the lead's row itself, so the conflict check of divided lists has
nothing to look at, as with a "Log what happened" that moves no label."""

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, Q, When
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import presence, walk
from .forms_crm import MAX_TEXT
from .locks import file_refusal, refuse_changes_when_locked
from .models import Activity, ClientType, FollowUp
from .record import _came_from, lead_name
from .views import PAGE_SIZE, _pk, audit, writes

TABS = [("overdue", "Overdue"), ("today", "Today"), ("upcoming", "Upcoming"), ("done", "Done")]
DONE_DAYS = 30  # the Done tab looks this far back
YOUR_DAY = 8  # open follow-ups listed in "Your day" on the home page
# Open follow-ups that can be worked come first: those of a locked list or a locked file (no Done, no Log) after.
LOCKED = Q(lead__client_type__locked_at__isnull=False) | Q(lead__sheet__locked_at__isnull=False)
LOCKED_LAST = (Case(When(LOCKED, then=1), default=0), "due", "id")


class FilterForm(forms.Form):
    """The GET filters of the follow-ups page. A junk value is dropped, never used."""

    tab = forms.ChoiceField(choices=TABS, required=False)
    whose = forms.ChoiceField(required=False)
    page = forms.IntegerField(min_value=1, max_value=1_000_000, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        people = get_user_model().objects.filter(is_active=True).order_by("username").values_list("pk", "username")
        self.fields["whose"].choices = [("me", "Mine"), ("all", "Everyone"), *((str(pk), name) for pk, name in people)]

    def value(self, name):
        self.is_valid()  # cleaned_data then holds the valid fields only
        return self.cleaned_data.get(name)

    def query(self):
        """The valid filters only, encoded again: what a Done or Remove on this page returns to (X03)."""
        self.is_valid()
        query = QueryDict(mutable=True)
        query.update({name: value for name, value in self.cleaned_data.items() if value not in (None, "")})
        return query.urlencode()


def _open_split(follow_ups, today):
    """Counts of the open follow-ups by Overdue / Today / Upcoming, and the Done ones of the last 30 days."""
    since = timezone.now() - datetime.timedelta(days=DONE_DAYS)
    return follow_ups.aggregate(
        overdue=Count("pk", filter=Q(done_at=None, due__lt=today)),
        today=Count("pk", filter=Q(done_at=None, due=today)),
        upcoming=Count("pk", filter=Q(done_at=None, due__gt=today)),
        done=Count("pk", filter=Q(done_at__gte=since)),
    )


def _lines(follow_ups):
    """Each follow-up with the words for its lead: "Solar · No. 4 · Asha"."""
    return [
        (item, f"{item.lead.client_type.name} · No. {item.lead.number}", lead_name(item.lead.client_type, item.lead))
        for item in follow_ups
    ]


@require_GET
def followups(request):
    today = timezone.localdate()
    form = FilterForm(request.GET)  # junk is dropped: an unknown person means Mine, an unknown tab the first one due
    whose = form.value("whose") or "me"
    every = FollowUp.objects.all()
    if whose != "all":
        every = every.filter(user=request.user if whose == "me" else int(whose))
    counts = _open_split(every, today)
    tab = form.value("tab") or ("overdue" if counts["overdue"] else "today")
    shown = {
        "overdue": every.filter(done_at=None, due__lt=today),
        "today": every.filter(done_at=None, due=today),
        "upcoming": every.filter(done_at=None, due__gt=today),
        "done": every.filter(done_at__gte=timezone.now() - datetime.timedelta(days=DONE_DAYS)).order_by("-done_at", "-id"),
    }[tab]
    if tab != "done":
        shown = shown.order_by(*LOCKED_LAST)
    shown = shown.select_related("lead__client_type", "lead__sheet__region", "user", "created_by", "done_by")
    page = Paginator(shown, PAGE_SIZE).get_page(form.value("page"))
    context = {
        "tabs": [(value, label, counts[value]) for value, label in TABS],
        "tab": tab,
        "whose": whose,
        "people": form.fields["whose"].choices,
        "page": page,
        "lines": _lines(page),
        "today": today,
        "qs": FilterForm({"tab": tab, "whose": whose, "page": page.number}).query(),  # what Done and Remove return to
        "done_days": DONE_DAYS,
    }
    return render(request, "leads/followups.html", context)


def your_day(user):
    """"Your day" on the home page: the person's own open follow-ups, counted, and the first few that are due."""
    today = timezone.localdate()
    own = FollowUp.objects.filter(user=user, done_at=None)
    counts = own.aggregate(
        overdue=Count("pk", filter=Q(due__lt=today)),
        today=Count("pk", filter=Q(due=today)),
        upcoming=Count("pk", filter=Q(due__gt=today)),  # what the Upcoming tab it links to counts
    )
    due = own.filter(due__lte=today).order_by(*LOCKED_LAST).select_related("lead__client_type", "lead__sheet__region")[:YOUR_DAY]
    return {"counts": counts, "lines": _lines(due), "today": today, "more": counts["overdue"] + counts["today"] > YOUR_DAY}


def due_now(user):
    """The badge of "Follow-ups" in the left menu: the person's open follow-ups due today or earlier. One COUNT."""
    return FollowUp.objects.filter(user=user, done_at=None, due__lte=timezone.localdate()).count()


class DoneForm(forms.Form):
    note = forms.CharField(max_length=MAX_TEXT, required=False)


def _find(pk, lead_pk, fu_pk):
    """The follow-up, looked for only among this lead's, and the lead only among this client type's rows."""
    client_type = get_object_or_404(ClientType, pk=pk)
    lead = get_object_or_404(client_type.leads, pk=lead_pk)
    return client_type, lead, get_object_or_404(lead.follow_ups, pk=fu_pk)


def _back(request, client_type, lead, go_on=True):
    """Where a Done, a Remove or a Save returns to: a fixed page of this site, never an address from the request (X03).
    "leads" (a Save on a lead opened from the lead table) is the next lead of that table's list, which it claims;
    go_on=False (a refused press) stays on this lead, still knowing the table, and claims nothing."""
    back = request.POST.get("back")
    if back == "followups":
        return redirect(f"{reverse('followups')}?{FilterForm(QueryDict(request.POST.get('qs', ''))).query()}")
    if back == "home":
        return redirect("home")
    if back == "leads" and go_on:
        return redirect(walk.next_url(request, client_type, lead))
    if back == "leads":
        return redirect(walk.lead_url(client_type.pk, lead.pk, *_came_from(request, client_type)))
    # The lead's page, still knowing where it was opened from (its "qs" holds that page's back, qs and fu).
    came = QueryDict(request.POST.get("qs", ""))
    return redirect(walk.lead_url(client_type.pk, lead.pk, *_came_from(request, client_type, came), fu=_pk(came.get("fu", ""))))


@require_POST
@writes
@refuse_changes_when_locked
def followup_done(request, pk, lead_pk, fu_pk):
    client_type, lead, item = _find(pk, lead_pk, fu_pk)
    refused = _back(request, client_type, lead, go_on=False)  # worked out before the checks, so it claims nothing
    form = DoneForm(request.POST)
    # Its file is locked (refused here, not by the decorator, so the person stays on Your day), or someone is
    # writing this lead up, maybe ticking this very one.
    busy = file_refusal(client_type.leads.filter(pk=lead.pk)) or presence.busy(lead.pk, request.user)
    if busy:
        messages.error(request, busy)
        return refused
    if not form.is_valid():
        messages.error(request, f"The note can be at most {MAX_TEXT:,} characters. Nothing was saved.")
        return refused
    with transaction.atomic():
        # Only an open one is marked: two presses at the same moment mark it once and log it once.
        if not FollowUp.objects.filter(pk=item.pk, done_at=None).update(done_at=timezone.now(), done_by=request.user):
            messages.info(request, "That follow-up was already done. Nothing changed.")
            return _back(request, client_type, lead)
        note = form.cleaned_data["note"]
        text = f"{item.what}\n{note}" if note else item.what
        Activity.objects.create(lead=lead, kind=Activity.Kind.DONE, text=text, created_by=request.user)
        audit(request, "followup.done", f"client type {pk}: lead {lead.pk}; follow-up {item.pk}")
    messages.success(request, f"Done: {item.what}. It is on the timeline of No. {lead.number}.")
    return _back(request, client_type, lead)


@require_POST
@writes
@refuse_changes_when_locked
def followup_remove(request, pk, lead_pk, fu_pk):
    client_type, lead, item = _find(pk, lead_pk, fu_pk)
    busy = file_refusal(client_type.leads.filter(pk=lead.pk)) or presence.busy(lead.pk, request.user)
    if busy:
        messages.error(request, busy)
        return _back(request, client_type, lead, go_on=False)  # refused: no next lead, so no claim
    with transaction.atomic():
        removed, _ = FollowUp.objects.filter(pk=item.pk, done_at=None).delete()  # a done one stays in the history
        if not removed:
            messages.error(request, "That follow-up is done, so it stays in the lead's history. Nothing was removed.")
            return _back(request, client_type, lead, go_on=False)
        audit(request, "followup.remove", f"client type {pk}: lead {lead.pk}; follow-up {item.pk}")
    messages.success(request, f"Removed the follow-up “{item.what}”.")
    return _back(request, client_type, lead)
