"""Who is working on which lead right now ("on it"), the same for every account (owner's answers 1 to 4,
2026-12-10). An open lead page (and its Edit details page) sends a beat every 20 s (app.js); the first beat on a
free lead makes it that person's. While it is theirs, everyone else sees "<name> is working on this lead", their
Log form is look-only, and the server refuses their saves, label clicks, board moves and bulk changes that take in
that lead, until the page closes (TIMEOUT without beats), they save, or someone presses Take over (record.lead_take).
A look-only page beats too: once the lead is free it is that person's, and the page is drawn again with its boxes on.

With scripts off no page beats, so nothing is claimed but the next lead Save & next opens (walk.next_lead), which
then ends after TIMEOUT. Claims hold IDs and a username, never lead text.
ponytail: kept in the cache of this one server process, like the rate limits: lost when the server restarts, which
is fine for something that lives a minute. One lock makes each look-and-change exact between the server's threads.
"""

import threading

from django.core.cache import cache
from django.db.models import F
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from leadweb.security import rate_limit

from .forms_crm import NO_LABEL
from .models import Label, Lead

# Seconds a claim lasts after its page's last beat. The page beats every 20 s, but Chrome wakes the timers of a tab
# hidden for 5 minutes (during a call in another app) only once a minute: 90 s leaves room for that.
TIMEOUT = 90
LIVE_MOST = 1000  # leads one live request may ask about (X17)
_lock = threading.Lock()


def _key(lead_pk):
    return f"on:{lead_pk}"


def _took(lead_pk, user_pk):
    """Where a Take over leaves word for the person whose lead it took, until their page has heard it."""
    return f"took:{lead_pk}:{user_pk}"


def _claim(user, taken=False):
    return {"user": user.pk, "name": user.username, "since": timezone.now(), "taken": taken}


def holders(lead_pks):
    """{lead pk: its claim} for those of these leads someone is working on. One cache read."""
    found = cache.get_many([_key(pk) for pk in lead_pks])
    return {pk: found[_key(pk)] for pk in lead_pks if _key(pk) in found}


def other(lead_pk, user):
    """The claim on this lead when it is someone else's, else None."""
    claim = cache.get(_key(lead_pk))
    return claim if claim and claim["user"] != user.pk else None


def since(claim):
    return f"{timezone.localtime(claim['since']):%H:%M}"  # Nepal time


def busy(lead_pk, user):
    """The refusal for a change to a lead that someone else is working on, or "" when it is free or yours. Also when
    someone took it over from this person and has saved and moved on since, until this person's page is drawn again:
    what that page still shows is from before."""
    claim = other(lead_pk, user)
    if claim:
        return f"{claim['name']} is working on this lead (since {since(claim)}). Nothing was saved."
    took = cache.get(_took(lead_pk, user.pk))
    return f"{took['name']} took over this lead at {since(took)}. Nothing was saved." if took else ""


def busy_rows(rows, user):
    """The refusal for a bulk change or delete of `rows` (a queryset) when someone else is working on one of them,
    or "". ponytail: one cache read per row of the list (0.2 s for 200,000 rows, measured, inside the bulk change's
    own transaction); keep the claimed pks in a set of their own if lists ever grow past that."""
    theirs = {pk: claim for pk, claim in holders(list(rows.values_list("pk", flat=True))).items() if claim["user"] != user.pk}
    if not theirs:
        return ""
    pk, claim = min(theirs.items())
    number = Lead.objects.filter(pk=pk).values_list("number", flat=True).first()
    return (
        f"{claim['name']} is working on No. {number} (since {since(claim)}). Nothing was done. Leave that row out, "
        "or try again when they have moved on."
    )


def words(claim, user):
    """The tag on a lead table row: "" (free), "You", or "asha on it"."""
    if not claim:
        return ""
    return "You" if claim["user"] == user.pk else f"{claim['name']} on it"


def beat(lead_pk, user, first=False, make=True):
    """A beat of an open lead page: a free lead becomes this person's, their own claim is kept for another minute,
    someone else's is left alone. Returns the claim as it is now. A page whose lead was taken over is answered with
    that take over, also when the taker has saved since, so it never claims the lead back by itself; the first beat
    of a page drawn afresh (first) starts clean. make=False (a lead of a locked file): a free lead stays free (None)."""
    with _lock:
        if first:
            cache.delete(_took(lead_pk, user.pk))
        claim = cache.get(_key(lead_pk))
        if claim is None:
            claim = cache.get(_took(lead_pk, user.pk)) or (_claim(user) if make else None)
            if claim is None or claim["user"] != user.pk:
                return claim
        elif claim["user"] != user.pk:
            return claim
        cache.set(_key(lead_pk), claim, TIMEOUT)
        return claim


def take(lead_pk, user):
    """Take over: the lead is this person's from now, whoever had it. Returns the claim it replaced, or None."""
    with _lock:
        before = cache.get(_key(lead_pk))
        claim = _claim(user, taken=True)
        cache.set(_key(lead_pk), claim, TIMEOUT)
        cache.delete(_took(lead_pk, user.pk))
        if before and before["user"] != user.pk:  # their page is told at its next beat, even if this one saves first
            cache.set(_took(lead_pk, before["user"]), claim, TIMEOUT * 2)
        return before


def release(lead_pk, user):
    """After a save: the lead is free again at once, if it was this person's."""
    with _lock:
        claim = cache.get(_key(lead_pk))
        if claim and claim["user"] == user.pk:
            cache.delete(_key(lead_pk))


@require_POST
@rate_limit("here", 3600, 3600)  # its own allowance: one open page beats 180 times an hour, so 20 open pages fit
def here(request, pk, lead_pk):
    """The beat. Changes no data, so a locked list does not refuse it (its pages send none: they have no form).
    A lead of another client type is a 404. On a lead of a locked file or list (only a page drawn before the lock beats) no
    claim is made, but one held from before is kept and a take over from before is told, so a quick unlock gives
    nobody else the lead and the page that lost it never takes it back; its Save is refused with what was typed."""
    lead = get_object_or_404(
        Lead.objects.only("pk").annotate(file_locked=F("sheet__locked_at"), type_locked=F("client_type__locked_at")),
        pk=lead_pk, client_type_id=pk,
    )
    make = not (lead.file_locked or lead.type_locked)
    claim = beat(lead.pk, request.user, first=request.POST.get("first") == "1", make=make)
    if claim is None:  # a free lead of a locked file or list: it stays free, and the page goes on
        return JsonResponse({"mine": True, "name": request.user.username, "since": "", "taken": False})
    mine = claim["user"] == request.user.pk
    return JsonResponse({"mine": mine, "name": claim["name"], "since": since(claim), "taken": bool(claim.get("taken")) and not mine})


@require_GET
def live(request, pk):
    """The labels and "on it" of the leads on an open lead table or board (app.js asks every 5 s): ?ids=1,2,3.
    Leads of another client type are left out; a non-number is refused. One query for the leads, one for the
    labels and one cache read, however many leads. Reads nothing into or out of the session."""
    ids = [part for part in request.GET.get("ids", "").split(",")[:LIVE_MOST] if part]
    if not all(part.isdecimal() and len(part) < 13 for part in ids):
        return HttpResponseBadRequest()
    leads = list(Lead.objects.filter(client_type_id=pk, pk__in=[int(part) for part in ids]).values_list("pk", "status"))
    marks = {label.key: label for label in Label.objects.all()}
    claims = holders([lead_pk for lead_pk, _ in leads])
    answer = {}
    for lead_pk, status in leads:
        mark, claim = marks.get(status), claims.get(lead_pk)
        answer[lead_pk] = {
            "label": status, "name": mark.name if mark else NO_LABEL, "colour": mark.colour if mark else "",
            "on": claim["name"] if claim else "", "by": claim["user"] if claim else None,
        }
    return JsonResponse({"me": request.user.pk, "leads": answer})
