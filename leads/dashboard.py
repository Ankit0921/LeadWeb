"""The dashboard (the household's reports) and the search box of the top bar. Split from views.py to keep it small.

Both pages only read: nothing here changes a row, so no rate limit for writes, lock or conflict check applies, and
both work on locked client types, like every other look. Every lead is shared by every account (SECURITY.md), so
neither page narrows by person.

The dashboard counts with ORM aggregates (Count with filter=Q) in a fixed handful of queries, however many rows,
people or client types there are (X22). The search looks only through Lead.search, the lowercased cell text the
importer and the lead forms write, through the ORM (check 17); never through a page's HTML."""

import datetime
from urllib.parse import urlencode

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from .followups import _open_split
from .forms_crm import NO_LABEL
from .models import Activity, ClientType, FollowUp, Label, Lead
from .record import lead_name

PERIODS = [("7", "Last 7 days"), ("30", "Last 30 days"), ("90", "Last 90 days")]
RECENT = 15  # newest timeline entries on the dashboard
RESULTS = 100  # most search results on one page (X17)
SEARCH_MIN, SEARCH_MAX = 2, 80


class DashboardForm(forms.Form):
    """The dashboard's filters. A junk value is dropped, never used: then the last 7 days of every client type."""

    period = forms.ChoiceField(choices=PERIODS, required=False)
    type = forms.ChoiceField(required=False, label="Client type")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        types = ClientType.objects.values_list("pk", "name")
        self.fields["type"].choices = [("", "All client types"), *((str(pk), name) for pk, name in types)]

    def value(self, name):
        self.is_valid()  # cleaned_data then holds the valid fields only
        return self.cleaned_data.get(name) or ""


def _share(part, whole):
    return round(100 * part / whole) if whole else 0


@require_GET
def dashboard(request):
    today, now = timezone.localdate(), timezone.now()
    form = DashboardForm(request.GET)
    period, chosen = form.value("period") or PERIODS[0][0], form.value("type")
    since = now - datetime.timedelta(days=int(period))
    labels = list(Label.objects.all())

    # By client type: one query, one count per label (like the left menu).
    types = ClientType.objects.order_by("name")
    if chosen:
        types = types.filter(pk=int(chosen))
    types = list(types.annotate(
        total=Count("leads"),
        unlabeled=Count("leads", filter=Q(leads__status="")),
        **{f"n_{label.pk}": Count("leads", filter=Q(leads__status=label.key)) for label in labels},
    ))
    by_type = [
        {"type": t, "total": t.total, "unlabeled": t.unlabeled, "share": _share(t.total - t.unlabeled, t.total),
         "labels": [getattr(t, f"n_{label.pk}") for label in labels]}
        for t in types
    ]
    total = sum(t.total for t in types)
    unlabeled = sum(t.unlabeled for t in types)
    one = types[0] if chosen and types else None  # the chosen client type, unless it was deleted a moment ago

    def table(**query):  # a stage of the chosen client type on its lead table, for Everyone (no switch to Mine)
        return f"{reverse('leads', args=[one.pk])}?{urlencode({**query, 'assigned': ''})}"

    stages = [(NO_LABEL, "", unlabeled, {"tab": "unlabeled"})] + [
        (label.name, label.colour, sum(getattr(t, f"n_{label.pk}") for t in types),
         {"tab": "labeled", "status": label.key})
        for label in labels
    ]
    pipeline = [
        {"name": name, "colour": colour, "count": count, "share": _share(count, total), "url": table(**query) if one else ""}
        for name, colour, count, query in stages
    ]

    # The rest, narrowed to the chosen client type. Each one query, grouped: never a query per row or person.
    leads, acts, follow_ups = Lead.objects.all(), Activity.objects.all(), FollowUp.objects.all()
    if one:
        leads, acts, follow_ups = leads.filter(client_type=one), acts.filter(lead__client_type=one), follow_ups.filter(lead__client_type=one)
    elif chosen:  # deleted a moment ago: nothing to count
        leads, acts, follow_ups = leads.none(), acts.none(), follow_ups.none()
    # A row counts as labeled in the period when its label was set then and it still carries one.
    labeled = dict(
        leads.filter(status_changed_at__gte=since).exclude(status="").order_by()
        .values_list("status_changed_by").annotate(rows=Count("pk"))
    )
    logged = dict(acts.filter(created_at__gte=since).order_by().values_list("created_by").annotate(entries=Count("pk")))
    held = {
        row["assigned_to"]: row
        for row in leads.exclude(assigned_to=None).order_by().values("assigned_to")
        .annotate(rows=Count("pk"), unlabeled=Count("pk", filter=Q(status="")))
    }
    planned = {
        row["user"]: row
        for row in follow_ups.filter(done_at=None).order_by().values("user")
        .annotate(open=Count("pk"), overdue=Count("pk", filter=Q(due__lt=today)))
    }
    split = _open_split(follow_ups, today)  # everyone's, switched-off people included
    team = [
        {"person": person, "rows": held.get(person.pk, {}).get("rows", 0),
         "unlabeled": held.get(person.pk, {}).get("unlabeled", 0), "labeled": labeled.get(person.pk, 0),
         "logged": logged.get(person.pk, 0), "open": planned.get(person.pk, {}).get("open", 0),
         "overdue": planned.get(person.pk, {}).get("overdue", 0)}
        for person in get_user_model().objects.filter(is_active=True).order_by("username")
    ]
    # Calls, logged with Call on a lead's page: one grouped query for everyone's (switched-off and deleted accounts
    # too, for the tile) with a count per result. The period (7 days at least) always holds today since midnight.
    midnight = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
    tomorrow = timezone.make_aware(datetime.datetime.combine(today + datetime.timedelta(days=1), datetime.time()))
    results = Activity.Result.choices
    callers = {
        row["created_by"]: row
        for row in acts.filter(kind=Activity.Kind.CALL, created_at__gte=since).order_by().values("created_by").annotate(
            today=Count("pk", filter=Q(created_at__gte=midnight, created_at__lt=tomorrow)),
            period=Count("pk"),
            **{key: Count("pk", filter=Q(result=key)) for key, _ in results},
        )
    }
    calls = []
    for person in team:
        row = callers.get(person["person"].pk, {})
        counts = [row.get(key, 0) for key, _ in results]
        with_result = sum(counts)  # the period's calls with a result; "Answered" is the share of them that was Spoke
        spoke = row.get(Activity.Result.SPOKE, 0)
        made = row.get("period", 0)  # the last column, "No result", makes each line add up to it
        calls.append({"person": person["person"], "today": row.get("today", 0), "period": made,
                      "results": [*counts, made - with_result], "answered": _share(spoke, with_result) if with_result else None})
    recent = acts.select_related("created_by", "lead__client_type")[:RECENT]
    context = {
        "form": form,
        "periods": PERIODS,
        "period": period,
        "period_name": dict(PERIODS)[period],
        "since": since,
        "chosen": chosen,
        "one": one,
        "tiles": {
            "leads": total, "unlabeled": unlabeled, "labeled": sum(labeled.values()), "logged": sum(logged.values()),
            "overdue": split["overdue"], "today": split["today"],
        },
        "pipeline": pipeline,
        "total": total,
        "labels": labels,
        "by_type": by_type,
        "team": team,
        "calls": calls,
        "calls_today": sum(row["today"] for row in callers.values()),
        "results": results,
        "recent": [(a, f"{a.lead.client_type.name} · No. {a.lead.number}", lead_name(a.lead.client_type, a.lead)) for a in recent],
    }
    return render(request, "leads/dashboard.html", context)


class SearchForm(forms.Form):
    q = forms.CharField(
        min_length=SEARCH_MIN, max_length=SEARCH_MAX, required=False,
        error_messages={
            "min_length": f"Type at least {SEARCH_MIN} characters. Nothing was searched.",
            "max_length": f"Type at most {SEARCH_MAX} characters. Nothing was searched.",
        },
    )


@require_GET
def search(request):
    """"Who is this caller?": every client type's rows whose cells hold the typed text, whatever the capitals."""
    form = SearchForm(request.GET)
    q = (request.GET.get("q") or "").strip()[:SEARCH_MAX]  # only for the box; the search itself takes the form's
    context = {"search_q": q, "error": "", "results": None, "more": 0, "most": RESULTS, "shortest": SEARCH_MIN, "longest": SEARCH_MAX}
    if not form.is_valid():
        context["error"] = " ".join(form.errors["q"])
    elif form.cleaned_data["q"]:
        # Lead.search is lowercase; the ORM escapes % and _ (check 17)
        matches = Lead.objects.filter(search__contains=form.cleaned_data["q"].lower())
        found = list(matches.select_related("client_type", "assigned_to").order_by("client_type__name", "number")[: RESULTS + 1])
        if len(found) > RESULTS:
            context["more"], found = matches.count(), found[:RESULTS]
        marks = {label.key: label for label in Label.objects.all()}
        context["results"] = [
            (lead, [lead.data[title] for title in lead.client_type.columns if lead.data.get(title)][:3], marks.get(lead.status))
            for lead in found
        ]
    return render(request, "leads/search.html", context)
