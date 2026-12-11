"""The board of a client type, like a deal board: one column per label (the pipeline stages, in the order of the
Labels page, "No label" first), each card one lead. A card moves to another column with its label box, or by
dragging it there (app.js). Split from views.py to keep it small.

The client type comes from the URL and a card's lead is looked for only among its rows, so a lead of another client
type is a 404 (checks 06, 33). A locked client type shows no move forms, and a move sent anyway changes nothing
(refuse_changes_when_locked); nor does a card of a locked file (locks.file_refusal). In a divided list a move from an old page is refused like any other change (_clash)."""

from django import forms
from django.contrib import messages
from django.db.models import Count, F, OuterRef, Subquery, Window
from django.db.models.functions import RowNumber
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from . import presence, services
from .forms import MAX_NUMBER, FilterForm
from .forms_crm import NO_LABEL
from .locks import describe, file_refusal, refuse_changes_when_locked
from .models import Activity, ClientType, FollowUp, Label
from .views import _clash, audit, writes

CARDS = 30  # cards shown per column; the rest are one click away in the lead table (X17)
FILTERS = ("assigned", "region", "q")  # the only filters the board reads: Given to, Region, Search


def _filters(client_type, source):
    """The board's filters, checked by the lead table's own form. Anything else in `source` is not read."""
    form = FilterForm(client_type, {name: source[name] for name in FILTERS if name in source})
    form.is_valid()  # an invalid filter is shown as an error and left out
    return form


def _query(form):
    """The valid filters, encoded again: never an address from the request (X03). "assigned" always goes in, empty for
    Everyone, so the lead table behind a "more" link does not switch to Mine by itself."""
    query = QueryDict(mutable=True)
    query["assigned"] = form.cleaned_data.get("assigned") or ""
    for name in ("region", "q"):
        if form.cleaned_data.get(name):
            query[name] = form.cleaned_data[name]
    return query


def _title(client_type, lead):
    """The first two filled cells, in column order."""
    return " · ".join([lead.data[title] for title in client_type.columns if lead.data.get(title)][:2])


@require_GET
def board(request, pk):
    seen = timezone.now()  # taken before any row is read: a change in between is flagged, never missed
    client_type = get_object_or_404(ClientType.objects.select_related("locked_by"), pk=pk)
    form = _filters(client_type, request.GET)
    query = _query(form)
    matching = form.apply(client_type.leads.all(), request.user)
    counts = dict(matching.order_by().values_list("status").annotate(rows=Count("pk")))
    next_due = FollowUp.objects.filter(lead=OuterRef("pk"), done_at=None).order_by("due").values("due")[:1]
    # One query for every column: each lead numbered within its label, newest change first, over the ids alone; then
    # only the first 30 of each are read in full, with their next follow-up (at 200,000 rows 0.14 s instead of 0.6 s).
    newest = [F("changed_at").desc(nulls_last=True), F("number").asc()]
    picked = matching.annotate(place=Window(RowNumber(), partition_by=[F("status")], order_by=newest)).filter(place__lte=CARDS)
    ranked = client_type.leads.filter(pk__in=picked.values("pk")).annotate(next_due=Subquery(next_due))
    cards = {}
    for lead in ranked.select_related("region", "assigned_to", "sheet__region").order_by(*newest):
        cards.setdefault(lead.status, []).append((lead, _title(client_type, lead)))
    labels = list(Label.objects.all())
    stages = [("", "clear", NO_LABEL, "")] + [(label.key, label.key, label.name, label.colour) for label in labels]
    columns = []
    for key, value, name, colour in stages:
        more = query.copy()
        more.update({"tab": "labeled", "status": key} if key else {"tab": "unlabeled"})
        shown = cards.get(key, [])
        columns.append({
            "value": value, "name": name, "colour": colour, "count": counts.get(key, 0), "cards": shown,
            "more": counts.get(key, 0) - len(shown), "more_url": f"{reverse('leads', args=[pk])}?{more.urlencode()}",
        })
    context = {
        "client_type": client_type,
        "form": form,
        "columns": columns,
        "choices": [("clear", NO_LABEL)] + [(label.key, label.name) for label in labels],
        "seen": seen,
        "qs": query.urlencode(),
        "table": f"{reverse('leads', args=[pk])}?{query.urlencode()}",
        "locked": describe(client_type) if client_type.locked_at else "",
        "today": timezone.localdate(),
        "most": CARDS,
    }
    return render(request, "leads/board.html", context)


class MoveForm(forms.Form):
    """A card's move: which lead, and to which label ("clear" for No label). Labels are read inside the move's
    transaction, so a label being removed at that moment cannot slip in."""

    lead = forms.IntegerField(min_value=1, max_value=MAX_NUMBER)
    status = forms.ChoiceField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.names = dict(Label.objects.values_list("key", "name"))
        self.fields["status"].choices = [("clear", NO_LABEL), *self.names.items()]


@require_POST
@writes
@refuse_changes_when_locked  # its transaction holds the write lock around the checks and the move
def board_move(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    back = f"{reverse('board', args=[pk])}?{_query(_filters(client_type, QueryDict(request.POST.get('qs', '')))).urlencode()}"
    form = MoveForm(request.POST)
    if not form.is_valid():
        messages.error(request, "That is not a choice on this page. Nothing was moved. Press Sync and try again.")
        return redirect(back)
    lead = get_object_or_404(client_type.leads, pk=form.cleaned_data["lead"])
    key = form.cleaned_data["status"]
    name = form.names.get(key, NO_LABEL)
    if lead.status == ("" if key == "clear" else key):
        messages.info(request, f"No. {lead.number} is already in {name}. Nothing changed.")
        return redirect(f"{back}#card-{lead.pk}")
    row = client_type.leads.filter(pk=lead.pk)
    # Someone is on it, it is in a locked file, or someone changed it since the board was drawn.
    clash = presence.busy(lead.pk, request.user) or file_refusal(row) or _clash(request, client_type, row)
    if clash:
        messages.error(request, clash)
        return redirect(back)
    services.change(row, request.user, status=key)
    # On the lead's timeline, like a move from "Log what happened": the label's name, which stays even if renamed.
    Activity.objects.create(lead=lead, kind=Activity.Kind.NOTE, text="Moved on the board", label=name, created_by=request.user)
    audit(request, "board.move", f"client type {pk}: lead {lead.pk} (No. {lead.number}) to label {key}")
    messages.success(request, f"Moved No. {lead.number} to {name}.")
    return redirect(f"{back}#card-{lead.pk}")
