"""The lead record: one page per lead with every cell, its open follow-ups and its timeline, and the one form of
the daily work, "Log what happened" (what was done, a label move and the next follow-up, in one go). Also adding a
lead by hand and changing one. Split from views.py to keep it small.

Every view takes the client type from the URL and finds the lead only among that client type's rows, so a lead
of another client type is a 404 (checks 06, 33). A locked client type shows no forms, and its POSTs change nothing
(refuse_changes_when_locked); the same for a lead of a locked file. A Log, Edit details or Take over pressed after
such a lock went on comes back drawn again with what was typed (locks.OWN_TYPE_CHECK, OWN_FILE_CHECK)."""

import datetime
import secrets

from django.contrib import messages
from django.core.cache import cache
from django.db import transaction
from django.db.models import Max
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import urlencode
from django.views.decorators.http import require_http_methods, require_POST

from . import locks, presence, services, walk
from .forms_crm import NO_LABEL, LeadForm, LogForm, search_text
from .locks import describe, file_lock_of, refuse_changes_when_locked
from .models import Activity, ClientType, FollowUp, Label, Lead
from .phones import key_for, same_phone
from .views import _clash, _pk, _seen, audit, writes

TIMELINE = 200  # newest entries shown on a lead's page (X17)
OPEN_FOLLOW_UPS = 50
CALL_AGAIN = "Call again"  # what the "No answer" button plans for tomorrow


def lead_name(client_type, lead):
    """The lead's first filled cell, in column order: what the pages call it after its number."""
    return next((lead.data[title] for title in client_type.columns if lead.data.get(title)), "")


def _day(day):
    return f"{day.day} {day:%b %Y}"


def _client_type(pk):
    return get_object_or_404(ClientType.objects.select_related("locked_by"), pk=pk)


def _lead(client_type, lead_pk):
    """The lead, looked for only among this client type's rows."""
    rows = client_type.leads.select_related(
        "region", "assigned_to", "status_changed_by", "changed_by", "sheet__region", "sheet__locked_by"
    )
    return get_object_or_404(rows, pk=lead_pk)


@require_http_methods(["GET", "POST"])
@writes
@refuse_changes_when_locked
def lead(request, pk, lead_pk):
    # A refused form comes back with the time of the page it was sent from, so its resend is still checked against
    # what changed in between. Else now, taken before the row is read: a change in between is flagged, never missed.
    seen = (_seen(request) if request.method == "POST" else None) or timezone.now()
    client_type = _client_type(pk)
    row = _lead(client_type, lead_pk)
    fu = _pk(request.GET.get("fu", ""))  # the follow-up that brought the person here (Your day) starts ticked as done
    form = LogForm(row, request.user, request.POST if request.method == "POST" else None, initial={"done": [fu]} if fu else None)
    if request.method == "POST":
        once = _once(request)
        if form.is_valid():
            return _log(request, client_type, row, form, once)
        if once and cache.get(once):  # a second press of a saved form: the follow-up it ticked is done by now
            return _saved_already(request, client_type, row)
    return render(request, "leads/lead.html", _page(request, client_type, row, form, seen))  # a refused form: its reasons


def _came_from(request, client_type, source=None):
    """Where this lead was opened from, to go back there after Save for the next item: "home" (Your day),
    "followups" or "leads" (the lead table, whose next lead Save opens) with that page's filters, re-encoded (X03).
    ("", "") from anywhere else. Read from the request, or from `source` (a QueryDict) when given."""
    from .followups import FilterForm  # followups imports this module

    if source is None:
        source = request.POST if request.method == "POST" else request.GET
    back = source.get("back", "")
    if back == "followups":
        return back, FilterForm(QueryDict(source.get("qs", ""))).query()
    if back == "leads":
        return back, walk.table_query(client_type, source.get("qs", ""))[1].urlencode()
    return ("home", "") if back == "home" else ("", "")


def _once(request):
    """The key that marks this page's Log form as saved (its hidden "once"), or "" for a form sent without one.
    ponytail: remembered in this server process for an hour, like import_once (one process with threads)."""
    nonce = request.POST.get("once", "")[:40]
    return f"log-once:{request.user.pk}:{nonce}" if nonce else ""


def _saved_already(request, client_type, lead):
    """A double press: the first press saved it all. Back where Save goes, as if this press had saved it."""
    from .followups import _back  # followups imports this module

    messages.info(request, "That was saved already, so the second press saved nothing.")
    return _back(request, client_type, lead)


def _log(request, client_type, lead, form, once=""):
    """What happened (with how a call went and a pasted summary), the label move, the follow-ups done and the next
    one: all saved, or none of it. The "No answer" button also plans "Call again" tomorrow for the presser."""
    from .followups import _back  # followups imports this module

    data, now = form.cleaned_data, timezone.now()
    result, summary = data["result"], data["summary"]
    tomorrow = timezone.localdate() + datetime.timedelta(days=1)
    with transaction.atomic():
        # Two presses of one form take turns here (IMMEDIATE transaction): the second finds the first's mark.
        if once and cache.get(once):
            return _saved_already(request, client_type, lead)
        row = client_type.leads.filter(pk=lead.pk)
        # Its file was locked after the page was drawn, or someone else is working on it now (Take over makes it
        # yours): the page again, with everything typed still in it.
        busy = locks.type_refusal(client_type, typed=True) or locks.file_refusal(row, typed=True) or presence.busy(lead.pk, request.user)
        if busy:
            form.add_error(None, busy)
            return render(request, "leads/lead.html", _page(request, client_type, lead, form, _seen(request) or timezone.now()))
        if form.move_to:  # only a label move can clash with someone else's change of the row
            clash = _clash(request, client_type, row)
            if clash:  # the page again, with the row as it is now and everything that was typed still in the form
                form.add_error(None, clash)
                seen = timezone.now()  # the page now shows the latest: a resend from it is checked from here
                return render(request, "leads/lead.html", _page(request, client_type, _lead(client_type, lead.pk), form, seen))
            services.change(row, request.user, status=form.move_to)
        done = []
        for item in data["done"]:  # like the Done button: two presses at the same moment mark it once, log it once
            if FollowUp.objects.filter(pk=item.pk, done_at=None).update(done_at=now, done_by=request.user):
                Activity.objects.create(lead=lead, kind=Activity.Kind.DONE, text=item.what, created_by=request.user)
                audit(request, "followup.done", f"client type {client_type.pk}: lead {lead.pk}; follow-up {item.pk}")
                done.append(item.what)
        follow_up = again = None
        if data["due"]:
            follow_up = FollowUp.objects.create(
                lead=lead, user=data["person"], due=data["due"], what=data["what"], created_by=request.user
            )
        # No answer without a follow-up of one's own: "Call again" tomorrow, unless one is open for that day already
        # (a second press). Exact: the transaction is IMMEDIATE (settings), so two presses take turns.
        elif form.no_answer and not lead.follow_ups.filter(user=request.user, due=tomorrow, done_at=None).exists():
            again = FollowUp.objects.create(lead=lead, user=request.user, due=tomorrow, what=CALL_AGAIN, created_by=request.user)
        planned = follow_up or again
        if data["text"] or form.move_to or planned or result or summary:  # a follow-up ticked done alone has its own entry above
            # With nothing typed, the plan is what the timeline says. The Call radio starts checked, so a call is
            # only one with a note, a result or a summary (the dashboard counts calls); a move or a plan alone is
            # a note, as a move on the board is. Meeting and Email are chosen, so a move keeps them.
            text = data["text"] or (f"Planned: {planned.what} on {_day(planned.due)}" if planned else "")
            noted = data["text"] or result or summary
            kind = data["kind"] if noted or (form.move_to and data["kind"] != Activity.Kind.CALL) else Activity.Kind.NOTE
            Activity.objects.create(
                lead=lead, kind=kind, text=text, label=form.moved_name, result=result, summary=summary, created_by=request.user
            )
            audit(  # keys and IDs only: never the note or the summary (check 35)
                request,
                "lead.log",
                f"client type {client_type.pk}: lead {lead.pk}; kind {kind}; result {result or '-'}; "
                f"label {form.move_to or '-'}; follow-up {planned.pk if planned else '-'}",
            )
        if once:
            cache.set(once, 1, 3600)  # last in the transaction: a press refused above leaves no mark
    presence.release(lead.pk, request.user)  # saved and moving on: the lead is free for the others at once
    head = f"No. {lead.number} saved" if request.POST.get("back") == "leads" else "Saved"  # on the next lead's page
    said = f"{head}: {Activity.Result(result).label}." if result else f"{head}."
    if done:
        said += f" Done: {'; '.join(done)}."
    if form.move_to:
        said += f" Moved to {form.moved_name}."
    if follow_up:
        said += f" Next follow-up: {data['what']}, on {_day(data['due'])}, for {data['person'].username}."
    elif again:
        said += f" {CALL_AGAIN} on {_day(tomorrow)}."
    elif form.no_answer:
        said += f" You already have a follow-up for this lead on {_day(tomorrow)}, so no second “{CALL_AGAIN}”."
    messages.success(request, said)
    return _back(request, client_type, lead)  # Your day, the follow-ups page, the table's next lead or this lead


def _page(request, client_type, lead, form, seen):
    marks = {label.key: label for label in Label.objects.all()}
    entries = list(lead.activities.select_related("created_by")[: TIMELINE + 1])
    more, entries = len(entries) > TIMELINE, entries[:TIMELINE]
    timeline = [
        {"when": a.created_at, "who": a.created_by, "kind": a.get_kind_display(), "text": a.text, "moved": a.label,
         "result": a.get_result_display() if a.result else "", "summary": a.summary}
        for a in entries
    ]
    mark = marks.get(lead.status)
    # The row's own label stamp, unless an entry here made it (that entry already says "moved to").
    stamp = lead.status_changed_at
    if stamp and not any(a.label and a.created_at >= stamp for a in entries):
        moved = mark.name if mark else NO_LABEL
        timeline.append({"when": stamp, "who": lead.status_changed_by, "kind": "Label changed", "text": "", "moved": moved})
        timeline.sort(key=lambda entry: entry["when"], reverse=True)
    back, back_qs = _came_from(request, client_type)
    source = request.POST if request.method == "POST" else request.GET
    fu = _pk(source.get("fu", ""))  # the follow-up that brought the person here; kept by Take over and Remove
    came = {"back": back, "qs": back_qs} if back else {}
    if fu:
        came["fu"] = fu
    file_locked = file_lock_of(lead)  # its file is locked: no Log form either, so no "on it" beat
    holder = None if client_type.locked_at or file_locked else presence.other(lead.pk, request.user)
    if holder and not form.is_bound:  # look only: the boxes are shown switched off, and Take over makes it yours
        for field in form.fields.values():
            field.disabled = True
    return {
        "client_type": client_type,
        "lead": lead,
        "back": back,
        "back_qs": back_qs,
        "came": urlencode(came),  # for Edit details and Remove: back here as now
        "fu": fu,
        "holder": holder,
        # The Log form. A press refused because the list or the file was locked meanwhile draws it again with what was
        # typed (data-lost: no beat, and live.js never draws over it); its Save stays on for after the unlock.
        "log": form.is_bound or not (client_type.locked_at or file_locked),
        "look": holder and not form.is_bound,  # boxes off: app.js draws the page again once the lead is free
        "since": presence.since(holder) if holder else "",
        "same_phone": same_phone(client_type, lead),
        "name": lead_name(client_type, lead),
        "cells": [(title, lead.data.get(title, "")) for title in client_type.columns],
        "mark": mark,
        "form": form,
        "seen": seen,
        "once": secrets.token_urlsafe(16),  # marks this drawing of the Log form: a double press saves it once
        "locked": describe(client_type) if client_type.locked_at else "",
        "file_locked": file_locked,
        "follow_ups": list(lead.follow_ups.filter(done_at=None).select_related("user")[:OPEN_FOLLOW_UPS]),
        "today": timezone.localdate(),
        "timeline": timeline,
        "more": more,
        "most": TIMELINE,
    }


def _form_page(request, client_type, form, lead=None, seen=None):
    back, back_qs = _came_from(request, client_type)
    context = {
        "back": back,
        "back_qs": back_qs,
        "came": urlencode({"back": back, "qs": back_qs}) if back else "",
        "client_type": client_type,
        "form": form,
        "lead": lead,
        "name": lead_name(client_type, lead) if lead else "",
        "seen": seen,
        "locked": describe(client_type) if client_type.locked_at else "",
        "file_locked": file_lock_of(lead) if lead else "",
        "has_regions": client_type.regions.exists(),
    }
    holder = presence.other(lead.pk, request.user) if lead and not client_type.locked_at and not context["file_locked"] else None
    context.update(holder=holder, since=presence.since(holder) if holder else "")
    return render(request, "leads/lead_form.html", context)


@require_http_methods(["GET", "POST"])
@writes
@refuse_changes_when_locked
def lead_add(request, pk):
    """A lead typed in by hand: a box for each column the client type already has, its region, person and label."""
    client_type = _client_type(pk)
    form = LeadForm(client_type, request.user, request.POST if request.method == "POST" else None)
    ready = client_type.columns and client_type.regions.exists()  # else the page says what to do first
    if request.method != "POST" or not ready or not form.is_valid():
        return _form_page(request, client_type, form)
    data, cells, now = form.cleaned_data, form.data_cells, timezone.now()
    with transaction.atomic():
        # After the highest number ever used, like an import: a deleted row's number never comes back.
        top = client_type.leads.aggregate(top=Max("number"))["top"] or 0
        number = max(ClientType.objects.get(pk=pk).last_number, top) + 1
        ClientType.objects.filter(pk=pk).update(last_number=number)
        label = data["status"]
        new = Lead.objects.create(
            client_type=client_type, number=number, data=cells, search=search_text(cells), phone_key=key_for(client_type, cells),
            region_id=int(data["region"]), assigned_to_id=int(data["assigned"]) if data["assigned"] else None,
            status=label, status_changed_at=now if label else None, status_changed_by=request.user if label else None,
            changed_at=now, changed_by=request.user,
        )
        audit(request, "lead.add", f"client type {pk}: lead {new.pk} (No. {number})")
    messages.success(request, f"Added No. {number}.")
    return redirect("lead", pk, new.pk)


@require_http_methods(["GET", "POST"])
@writes
@refuse_changes_when_locked
def lead_edit(request, pk, lead_pk):
    seen = (_seen(request) if request.method == "POST" else None) or timezone.now()  # as in lead()
    client_type = _client_type(pk)
    row = _lead(client_type, lead_pk)
    form = LeadForm(client_type, request.user, request.POST if request.method == "POST" else None, lead=row)
    refusal = request.method == "POST" and (
        locks.type_refusal(client_type, typed=True) or locks.file_refusal(client_type.leads.filter(pk=row.pk), typed=True)
    )
    if refusal:  # the list or its file was locked after the page was drawn: the page again, with what was typed
        form.add_error(None, refusal)
    if request.method != "POST" or refusal or not client_type.regions.exists() or not form.is_valid():
        return _form_page(request, client_type, form, row, seen)
    data, back = form.cleaned_data, redirect(walk.lead_url(pk, row.pk, *_came_from(request, client_type)))
    # Only the boxes changed on the page (their page-load values come back hidden) where they differ from the row now:
    # what someone else changed meanwhile stays. Label, region and person go through services.change, as everywhere.
    changed = set(form.changed_data)
    cells = dict(row.data)
    for at, title in enumerate(form.columns):
        if f"c{at}" in changed:
            if data.get(f"c{at}"):
                cells[title] = data[f"c{at}"]
            else:
                cells.pop(title, None)
    status = (data["status"] or "clear") if "status" in changed and data["status"] != row.status else ""
    region = data["region"] if "region" in changed and data["region"] != str(row.region_id or "") else ""
    given = str(row.assigned_to_id or "")
    assign = (data["assigned"] or "clear") if "assigned" in changed and data["assigned"] != given else ""
    parts = [
        part for part, change in (("cells", cells != row.data), ("label", status), ("region", region), ("person", assign)) if change
    ]
    if not parts:
        messages.info(request, "Nothing changed: every box already held what the row has.")
        return back
    busy = presence.busy(row.pk, request.user)
    if busy:  # the page again, with everything typed still in it
        form.add_error(None, busy)
        return _form_page(request, client_type, form, row, seen)
    with transaction.atomic():
        rows = client_type.leads.filter(pk=row.pk)
        clash = _clash(request, client_type, rows)
        if clash:
            messages.error(request, clash)
            return back
        if "cells" in parts:
            rows.update(
                data=cells, search=search_text(cells), phone_key=key_for(client_type, cells),
                changed_at=timezone.now(), changed_by=request.user,
            )
        services.change(rows, request.user, status=status, region=region, assign=assign)
        audit(request, "lead.edit", f"client type {pk}: lead {row.pk} (No. {row.number}): {', '.join(parts)}")
    messages.success(request, "Saved the changes.")
    return back


@require_POST
@writes
@refuse_changes_when_locked
def lead_take(request, pk, lead_pk):
    """Take over: this lead is the presser's from now; the page of whoever had it says so at its next beat.
    Pressed under a Log form the server refused, that form's text comes back on the page, which is now yours."""
    client_type = _client_type(pk)
    row = _lead(client_type, lead_pk)
    typed = "kind" in request.POST  # the boxes were switched on: they hold what was typed
    refusal = locks.type_refusal(client_type, typed) or locks.file_refusal(client_type.leads.filter(pk=row.pk), typed)
    if refusal and typed:  # the list or its file was locked meanwhile: nothing taken, what was typed stays
        form = LogForm(row, request.user, request.POST)
        form.add_error(None, refusal)
        return render(request, "leads/lead.html", _page(request, client_type, row, form, _seen(request) or timezone.now()))
    if refusal:
        messages.error(request, refusal)
        return redirect(walk.lead_url(pk, row.pk, *_came_from(request, client_type)))
    before = presence.take(row.pk, request.user)
    had = before["user"] if before and before["user"] != request.user.pk else None
    audit(request, "lead.take", f"client type {pk}: lead {row.pk}; from user {had or '-'}")
    messages.success(request, f"You took over this lead from {before['name']}." if had else "This lead is yours now.")
    if typed:
        boxes = {name: request.POST.get(name, "") for name in ("kind", "result", "text", "summary", "move", "due", "what", "person")}
        form = LogForm(row, request.user, initial={**boxes, "done": request.POST.getlist("done")})
        page = _page(request, client_type, row, form, _seen(request) or timezone.now())
        return render(request, "leads/lead.html", {**page, "typed": True})  # data-typed, as a refused form's
    return redirect(walk.lead_url(pk, row.pk, *_came_from(request, client_type), fu=_pk(request.POST.get("fu", ""))))  # still ticked
