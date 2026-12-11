"""The home page ("Your day", your pins, and the client types with their regions) and the left menu's context.
Split from views.py to keep it small."""

import secrets

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from leadweb.security import rate_limit

from . import importer, phones, services
from .followups import due_now, your_day
from .forms import TABS, ClientTypeForm, DeleteListForm, NamedImportForm
from .locks import delete_refusal, describe, refuse_changes_when_locked
from .models import ClientType, Label, Pin, Region
from .services import audit, region_named
from .views import _clash, _show_errors, import_once, writes


@require_http_methods(["GET", "POST"])
@writes
def home(request):
    form = ClientTypeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():  # the client type and its region come together, or neither does
            client_type = form.save()
            region, _ = region_named(client_type, form.cleaned_data["region"])
        audit(request, "type.add", f"client type {client_type.pk} with region {region.pk}")
        return redirect("setup", client_type.pk)

    # Filter above the cards: a name box and a region box. A client type has its own regions; the region box goes
    # by region name, so it finds every client type that has a region of that name. Only a name that really
    # exists is used. The name box is plain text, at most as long as a name, matched by the ORM (no raw SQL).
    names = list(Region.objects.order_by("name").values_list("name", flat=True).distinct())
    chosen = request.GET.get("region", "")
    if chosen not in names:
        chosen = ""
    find = request.GET.get("q", "")[:80].strip()
    here = Q(leads__region__name=chosen) if chosen else Q()  # with a region chosen, the numbers count that region only
    types = ClientType.objects.select_related("locked_by").annotate(
        total=Count("leads", filter=here or None),
        unlabeled=Count("leads", filter=here & Q(leads__status="")),
        mine=Count("leads", filter=here & Q(leads__assigned_to=request.user)),
    )
    if chosen:
        types = types.filter(pk__in=Region.objects.filter(name=chosen).values("client_type"))
    if find:
        types = types.filter(name__icontains=find)
    regions = {}  # client type id -> its regions, each with its number of leads
    for region in Region.objects.annotate(total=Count("leads")):
        regions.setdefault(region.client_type_id, []).append(region)
    cards = []
    for client_type in types:
        own = regions.get(client_type.pk, [])
        cards.append((client_type, own, next((region for region in own if region.name == chosen), None)))

    pins = []  # a pin whose rows have all moved to someone else is simply not shown
    for pin in Pin.objects.filter(user=request.user).select_related("client_type", "created_by"):
        left = pin.client_type.leads.filter(
            number__range=(pin.n_from, pin.n_to), assigned_to=request.user
        ).aggregate(rows=Count("pk"), unlabeled=Count("pk", filter=Q(status="")))
        if left["rows"]:
            pins.append((pin, left))
    context = {
        "day": your_day(request.user),  # "Your day" at the top: the person's own follow-ups that are due
        "cards": cards, "form": form, "pins": pins, "region_names": names, "chosen": chosen, "find": find,
        "import_form": NamedImportForm(auto_id="import_%s"),  # the add box above already has id_name and id_region
        "type_names": ClientType.objects.values_list("name", flat=True),
        "nonce": secrets.token_urlsafe(16),  # marks this page's import form, so sending it twice imports once
        "max_mb": settings.IMPORT_MAX_BYTES // (1024 * 1024),
    }
    return render(request, "leads/home.html", context)


@require_POST
@rate_limit("import", 30, 3600)  # the same allowance as the import box of the set-up page
def import_named(request):
    """The import box of the home page. The client type and the region are found by name, whatever the capitals and
    spaces, or made when new; the file comes in as the region's next sheet ("Data 1", "Data 2", ...). One
    transaction: a refused file leaves no new client type, region or sheet behind. A locked client type takes none."""
    form = NamedImportForm(request.POST, request.FILES)
    if not form.is_valid():
        _show_errors(request, form)
        return redirect("home")
    once = import_once(request)
    if once is None:  # see views.import_file
        messages.error(
            request,
            "This file was already sent from this page, so it was not imported a second time. Look for its rows in a "
            "minute. If they are not there, the file was refused: import it again to see why.",
        )
        return redirect("home")
    name = form.cleaned_data["name"].casefold()
    try:
        with transaction.atomic():  # takes the write lock first (IMMEDIATE): two imports cannot both make one name
            # ponytail: looks at every client type, so "solar  PANEL" finds "Solar panel"; fine for a household.
            client_type = next((t for t in ClientType.objects.all() if " ".join(t.name.split()).casefold() == name), None)
            made_type = client_type is None
            if made_type:
                client_type = ClientType.objects.create(name=form.cleaned_data["name"])
            elif client_type.locked_at:
                raise importer.BadFile(f"{describe(client_type)} Unlock it first, on its set-up page.")
            region, made_region = region_named(client_type, form.cleaned_data["region"])
            count, new, sheet = importer.run(form.cleaned_data["file"], client_type, region, request.user)
            note = phones.repeat_note(client_type, count)  # " 2 rows have a phone number already ..." or ""
    except Exception as error:
        cache.delete(once)  # nothing came in: the same page may send a file again
        if not isinstance(error, importer.BadFile):
            raise
        messages.error(request, f"Nothing was imported. {error}")
        return redirect("home")
    pk = client_type.pk
    if made_type:
        audit(request, "type.add", f"client type {pk} with region {region.pk}")
    elif made_region:
        audit(request, "region.add", f"client type {pk}: region {region.pk}")
    audit(request, "leads.import", f"client type {pk}: {count} rows, {new} new columns, region {region.pk} {sheet}")
    said = f"Imported {count:,} rows into {client_type.name}, region {region.name}, as {sheet}.{note}"
    if made_type:
        said = f"Made the new client type “{client_type.name}”. {said}"
    elif made_region:
        said = f"Made the new region “{region.name}”. {said}"
    if services.is_divided(client_type):
        said += " Nobody has them yet: press Divide to share them out."
    messages.success(request, said)
    return redirect(f"{reverse('leads', args=[pk])}?region={region.pk}&sheet={sheet.pk}&assigned=")


def left_menu(request):
    """Template context for every signed-in page: the "Leads" group of the left menu. One entry per client type,
    each opening to its All / Unlabeled / Labeled rows with their numbers, so the entries follow whatever client
    types exist. The entry of the client type on screen is open, and the tab on screen is marked."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    match = request.resolver_match
    page = match.url_name if match else ""
    of_a_type = ("leads", "setup", "copy", "lead", "lead_add", "lead_edit", "lead_take", "board")  # pk is a client type
    here = match.kwargs.get("pk") if page in of_a_type else None
    tab = (request.GET.get("tab") or "all") if page == "leads" else ""
    status = request.GET.get("status", "")  # only compared with the label keys below, never used as is
    labels = list(Label.objects.all())
    if tab in ("all", "unlabeled") and any(label.key == status for label in labels):
        tab = "labeled"  # a label chosen in the Label box: the table lists its rows, and marks it, as the menu does
    # ponytail: one counting query on every page, one count per label; fine for a household. Cache it if lists
    # reach millions of rows.
    types = ClientType.objects.annotate(
        total=Count("leads"),
        unlabeled=Count("leads", filter=Q(leads__status="")),
        **{f"n_{label.pk}": Count("leads", filter=Q(leads__status=label.key)) for label in labels},
    )
    lists = []
    for client_type in types:
        mine = client_type.pk == here
        per_label = [(label.key, label.name, label.colour, getattr(client_type, f"n_{label.pk}")) for label in labels]
        labeled = client_type.total - client_type.unlabeled
        counts = {"all": client_type.total, "unlabeled": client_type.unlabeled}
        links = [(value, label, counts[value], mine and value == tab) for value, label in TABS if value != "labeled"]
        # "Labeled" folds open to "All labeled" and one line per label; open while one of them is on screen
        on_labeled = mine and tab == "labeled"
        lines = [("", "All labeled", "", labeled), *per_label]
        lines = [(key, name, colour, count, on_labeled and key == status) for key, name, colour, count in lines]
        labeled_fold = {"count": labeled, "open": on_labeled, "links": lines}
        lists.append((client_type, mine, links, labeled_fold, mine and page == "board"))  # last: its Board is on screen
    return {"menu_lists": lists, "menu_due": due_now(user)}  # the badge of "Follow-ups"


@require_POST
@writes
@refuse_changes_when_locked  # a locked list cannot be deleted, as a whole or in part
def type_delete(request, pk):
    """The Delete card of the set-up page: the whole client type (its regions, rows and pins go with it), or one
    region with its rows. Takes the client type's name typed again (DeleteListForm)."""
    client_type = get_object_or_404(ClientType, pk=pk)
    form = DeleteListForm(client_type, request.POST)
    if not form.is_valid():
        _show_errors(request, form)
        return redirect("setup", pk)
    what = form.cleaned_data["what"]
    region = None if what == "all" else client_type.regions.get(pk=int(what))  # the form offers this type's only
    rows = client_type.leads.all() if region is None else region.leads.all()
    # Refused while it holds a locked file, and in a divided list when someone changed one of these rows.
    clash = delete_refusal(pk, region) or _clash(request, client_type, rows)
    if clash:
        messages.error(request, clash)
        return redirect("setup", pk)
    if region is None:
        _, deleted = client_type.delete()
        count = deleted.get("leads.Lead", 0)
        # The name goes in too: once the client type is gone, its number alone says nothing on the Activity page.
        audit(request, "type.delete", f"client type {pk} ({client_type.name}): {count} rows")
        messages.success(request, f"Deleted the client type “{client_type.name}” and its {count:,} rows.")
        return redirect("home")
    # Rows only: the total would count their timeline entries and follow-ups too. Django reads each row before it
    # deletes its timeline; .only("pk") keeps it to the ids. ponytail: models.DB_CASCADE would skip that read, but
    # Django refuses it (fields.E323) while Lead's own keys are Python-level; that is the upgrade if deletes get slow.
    _, gone = rows.only("pk").delete()
    count = gone.get("leads.Lead", 0)
    services.tidy_pins(client_type)
    if client_type.regions.exclude(pk=region.pk).exists():
        region.delete()  # clears region.pk; `what` still holds it
        audit(request, "region.delete", f"client type {pk}: region {what} ({region.name}) and its {count} rows")
        messages.success(request, f"Deleted the region “{region.name}” and its {count:,} rows.")
    else:  # the only region stays (owner's rule: no client type without a region)
        audit(request, "leads.delete", f"client type {pk}: all {count} rows of region {region.pk} ({region.name})")
        messages.success(request, f"Deleted the {count:,} rows of “{region.name}”. The region stays: it is the only one.")
    return redirect("setup", pk)


@require_POST
@writes
def pin_remove(request, pk):
    get_object_or_404(Pin, pk=pk, user=request.user).delete()  # only your own pins
    return redirect("home")
