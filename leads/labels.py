"""The Labels page (Settings → Labels): the labels a row can carry, the same for every client type.

Anyone signed in can add a label (a name and one colour of the fixed list), give it a new name or colour, or remove
it while no row carries it. A row keeps its label's key (Lead.status), which never changes, so a new name or colour
moves no row. Colours are CSS classes (c-<colour> in app.css), never a colour typed in: no inline style (CSP).
"+ Label" at the end of the lead table's label row sends the same add form here, and comes back to that table.
"""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from .forms import LabelForm
from .models import Label, Lead
from .views import _pk, _show_errors, audit, writes

MAX_LABELS = 20


@require_http_methods(["GET", "POST"])
@writes
def labels(request):
    form = LabelForm(request.POST or None, prefix="new")
    if request.method == "POST":
        # Sent from "+ Label" on a lead table: back to that table with its filters, a fixed path and the query
        # re-encoded, so it cannot leave this site (X03). Without a usable "back", this page as always.
        table = _pk(request.POST.get("back", ""))
        back = f"{reverse('leads', args=[table])}?{QueryDict(request.POST.get('qs', '')).urlencode()}" if table else "labels"
        with transaction.atomic():  # the count and the new label together, so two clicks cannot pass the limit
            if Label.objects.count() >= MAX_LABELS:
                messages.error(request, f"There are {MAX_LABELS} labels already. Remove one before adding another.")
                return redirect(back)
            if form.is_valid():
                label = form.save()
                audit(request, "label.add", f"label {label.pk} ({label.name}, {label.colour})")
                messages.success(request, f"Added the label “{label.name}”.")
                return redirect(back)
        if table:  # the table has no room for the form's own errors: they come as a message
            reasons = [error for errors in form.errors.values() for error in errors]
            messages.error(request, " ".join(["The label was not added.", *reasons]))
            return redirect(back)
    carried = dict(Lead.objects.exclude(status="").values_list("status").annotate(rows=Count("pk")))
    rows = [
        (label, LabelForm(instance=label, prefix=f"l{label.pk}"), carried.get(label.key, 0))
        for label in Label.objects.all()
    ]
    return render(request, "leads/labels.html", {"form": form, "rows": rows, "most": MAX_LABELS})


@require_POST
@writes
def label_change(request, pk):
    label = get_object_or_404(Label, pk=pk)
    form = LabelForm(request.POST, instance=label, prefix=f"l{pk}")
    if form.is_valid():
        form.save()
        audit(request, "label.change", f"label {pk} ({label.name}, {label.colour})")
        messages.success(request, f"Saved the label “{label.name}”.")
    else:
        _show_errors(request, form)
    return redirect("labels")


@require_POST
@writes
def label_remove(request, pk):
    # One transaction holds the database's write lock (IMMEDIATE) around the look at the rows and the delete, and
    # a row's label is set inside such a transaction too, so no row can take this label in between.
    with transaction.atomic():
        label = get_object_or_404(Label, pk=pk)
        rows = Lead.objects.filter(status=label.key).count()
        if rows:
            messages.error(
                request,
                f"{rows:,} {'row still carries' if rows == 1 else 'rows still carry'} “{label.name}”, so it stays. Give them another "
                "label first: on the Labeled tab of their list choose this label, tick the rows, and use “Change, give or "
                "delete them”. Nothing was removed.",
            )
        else:
            label.delete()
            audit(request, "label.remove", f"label {pk} ({label.name})")
            messages.success(request, f"Removed the label “{label.name}”.")
    return redirect("labels")
