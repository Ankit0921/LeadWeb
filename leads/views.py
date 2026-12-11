"""Pages. LoginRequiredMiddleware makes every view here signed-in only. All accounts have equal rights
(SECURITY.md), so each view checks: signed in, object belongs to the client type in the URL, input valid."""

import csv
import datetime
import itertools
import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponseBadRequest, QueryDict, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from leadweb.security import rate_limit

from . import importer, locks, phones, presence, services, tabs, walk
from .locks import refuse_changes_when_locked
from .services import audit  # other modules import it from here
from .forms import BulkForm, CopyForm, DeleteListForm, FilterForm, GiveForm, ImportForm, LabelForm, RegionForm
from .models import ClientType, Label, Region

PAGE_SIZE = 50  # fixed on the server; the browser cannot ask for more (X17, X22)
User = get_user_model()
writes = rate_limit("write", 120, 60)


def _show_errors(request, form):
    messages.error(request, " ".join(error for errors in form.errors.values() for error in errors))


def _pk(text):
    return int(text) if text.isdecimal() and len(text) < 13 else None


@require_http_methods(["GET", "POST"])
@writes
@refuse_changes_when_locked
def leads(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    if request.method == "POST":
        return _change_leads(request, client_type)
    # A list you hold rows in opens on your own rows; "assigned=" (Everyone) is a choice and is left alone, and so
    # is a live re-read of the page on screen. Fixed path + re-encoded query, like _back, so it cannot leave (X03).
    if "assigned" not in request.GET and not request.live and client_type.leads.filter(assigned_to=request.user).exists():
        query = request.GET.copy()
        query["assigned"] = "me"
        return redirect(f"{reverse('leads', args=[pk])}?{query.urlencode()}")
    seen = timezone.now()  # taken before any row is read: a change in between is flagged, never missed
    form = FilterForm(client_type, request.GET)
    form.is_valid()  # invalid filters are shown as errors and left out
    tab = form.cleaned_data.get("tab") or "all"
    labels = list(Label.objects.all())
    files = tabs.file_rows(form, client_type, request.user)  # the region and file tabs under the table, the open file
    matching = form.apply(client_type.leads.all(), request.user)
    page = Paginator(
        matching.select_related("region", "assigned_to", "status_changed_by", "sheet__region"), PAGE_SIZE
    ).get_page(request.GET.get("page"))
    columns = _columns(client_type, form)
    team = services.team_status(client_type, request.user)
    bulk = BulkForm(client_type, auto_id="bulk_%s")
    bulk.fields["scope"].choices = [  # same two values; the words say how far "all" reaches before it is pressed
        ("selected", "Ticked rows on this page"),
        ("all", f"ALL {page.paginator.count:,} rows in this filter, on every page"),
    ]
    context = {
        "client_type": client_type,
        "form": form,
        "bulk": bulk,
        "tab": tab,
        "label_row": tabs.label_row(form, client_type.leads.all(), request.user, labels),  # the tabs above the table
        "label_form": LabelForm(prefix="new"),  # "+ Label" at the end of that row
        "files": files,
        "sheet": form.cleaned_data.get("sheet") or "",
        "page": page,
        "columns": columns,
        # (lead, Label, cells, on it, repeat of, row in the open file)
        "rows": walk.rows(client_type, request.user, page, labels, columns, files["sheet"]),
        "labels": labels,
        "seen": seen,
        "team": team,
        # The Divide box in the filter bar: the set-up page's three ways to give rows, with the same people ticked.
        "give": GiveForm(
            client_type,
            initial={"region": form.cleaned_data.get("region"), **{f"pick_{p.pk}": True for p in team["people"]}},
        ),
    }
    return render(request, "leads/leads.html", context)


def _columns(client_type, filters):
    """The column titles ticked in "Columns to show", or all of them."""
    shown = [int(i) for i in filters.cleaned_data.get("c", [])] or range(len(client_type.columns))
    return [client_type.columns[i] for i in shown]


def _back(request, client_type, rows_left=False):
    """Where to return after a POST from the lead table: fixed path + re-encoded filters, so the
    redirect can never leave this page (X03).

    rows_left: rows were just deleted or given to someone else. The page may have been filtered on a
    switched-off person whose last row here went with that; such a person is no longer a choice under
    "Given to". That one filter is then left out, so the page opens as usual and not on a form error."""
    query = QueryDict(request.POST.get("qs", ""), mutable=True)  # the filters the user was looking at
    if rows_left and "assigned" in FilterForm(client_type, query).errors:
        del query["assigned"]
    return f"{reverse('leads', args=[client_type.pk])}?{query.urlencode()}"


def _target(request, client_type, scope):
    """(rows a bulk action applies to, the page's filter form). Rows are None when "all rows in
    this filter" was chosen but the filter is no longer valid: it must never widen to every row."""
    filters = FilterForm(client_type, QueryDict(request.POST.get("qs", "")))
    valid = filters.is_valid()
    if scope == "all":
        return (filters.apply(client_type.leads.all(), request.user) if valid else None), filters
    ids = [pk for pk in map(_pk, request.POST.getlist("ids")[:PAGE_SIZE]) if pk]
    return client_type.leads.filter(pk__in=ids), filters  # scoped: IDs from another client type match nothing


STALE_FILTER = "The filter is no longer valid. Nothing was done. Apply the filter again."


def _seen(request):
    """When the page this POST came from was loaded (hidden "seen" field), as a moment in UTC, or None."""
    try:
        seen = parse_datetime(request.POST.get("seen", ""))
        # Turned into UTC here because the database does the same before it compares. A value at the very edge of
        # the calendar (year 1 or 9999 with a time zone) is no moment in UTC: unusable, like any other junk.
        return seen.astimezone(datetime.UTC) if seen and timezone.is_aware(seen) else None
    except (ValueError, OverflowError):
        return None


def _guard(request, client_type):
    """The conflict check for a give or a divide: a function the services call on the rows they are about to move.
    It runs inside their transaction, so "divided" is judged at that moment."""
    seen = _seen(request)

    def guard(rows):
        return services.conflict_message(rows, request.user, seen) if _check_conflicts(client_type, seen) else ""

    return guard


def _check_conflicts(client_type, seen):
    """The owner's rule: conflicts count only while the list is divided. Then every row counts, given or
    not. In a list nobody has divided, the last change wins. An unusable "seen" also means no check."""
    return bool(seen) and services.is_divided(client_type)


def _clash(request, client_type, leads):
    """Conflict sentence for the user ("" when none); a conflict is also written to the audit log."""
    seen = _seen(request)
    message = services.conflict_message(leads, request.user, seen) if _check_conflicts(client_type, seen) else ""
    if message:
        audit(request, "leads.conflict", f"client type {client_type.pk}: {message}")
    return message


@transaction.atomic  # the conflict check, the timestamp and the change are one unit: nobody else's change fits between
def _change_leads(request, client_type):
    back = redirect(_back(request, client_type))
    if "noop" in request.POST:  # Enter in a box of the form: the browser pressed its first, unseen button
        messages.error(request, "Nothing was sent. To change rows, click one of the buttons.")
        return back

    quick = request.POST.get("quick")
    if not quick and request.POST.get("quick_row"):  # scripts off: the Set button beside a row's label box
        quick = f"{request.POST['quick_row']}:{request.POST.get('label_' + request.POST['quick_row'], '')}"
    if quick:  # the label box of one row: "<lead id>:<label>"
        lead_pk, _, status = quick.partition(":")
        # Looked up inside this transaction, which holds the write lock: a label being removed cannot slip in.
        if _pk(lead_pk) is None or (status != "clear" and not Label.objects.filter(key=status).exists()):
            return HttpResponseBadRequest()
        row = client_type.leads.filter(pk=_pk(lead_pk))
        # Someone is on it, it is in a locked file, or someone changed it since the page was drawn.
        clash = presence.busy(_pk(lead_pk), request.user) or locks.file_refusal(row) or _clash(request, client_type, row)
        # Only a saved label jumps back to its row. A refusal stays at the top of the page, where the message is.
        if clash:
            messages.error(request, clash)
        elif services.change(row, request.user, status=status):
            back["Location"] += f"#lead-{_pk(lead_pk)}"
        else:
            messages.error(request, "That row no longer exists. Press Sync.")
        return back

    form = BulkForm(client_type, request.POST)
    if not form.is_valid():
        _show_errors(request, form)
        return back
    data = form.cleaned_data
    # Deleting takes both: the word in the box and a click on the Delete rows button itself.
    wants_delete = "delete" in request.POST
    if wants_delete != bool(data["confirm_delete"]):
        messages.error(
            request,
            "To delete rows, type DELETE in the box and press “Delete rows”. To change them instead, "
            "empty that box. Nothing was done.",
        )
        return back
    target, _ = _target(request, client_type, data["scope"])
    if target is None:
        messages.error(request, STALE_FILTER)
        return back

    kept, frozen = locks.skip_locked(target)  # rows of locked files are left as they are, and the message says so
    note = locks.left_note(frozen)
    clash = presence.busy_rows(kept, request.user) or _clash(request, client_type, kept)  # someone is on one
    if clash:
        messages.error(request, clash)
        return back
    if data["scope"] == "all":
        # "All rows" means the rows the page showed, not rows that arrived in the filter since (a fresh import).
        shown, now = _pk(request.POST.get("shown", "")), target.count()
        if shown is not None and shown != now:
            messages.error(
                request,
                f"The list has changed since you opened this page (it had {shown:,} rows, now {now:,}). "
                "Nothing was done. Press Sync, then try again.",
            )
            return back
    if wants_delete:
        _, gone = kept.only("pk").delete()  # see views_home.type_delete
        count = gone.get("leads.Lead", 0)
        if not count:  # only rows of locked files (or rows gone meanwhile): like a change of none, no audit line
            messages.error(request, f"Nothing was deleted.{note}")
            return back
        services.tidy_pins(client_type)
        audit(request, "leads.delete", f"client type {client_type.pk}: {count} rows")
        messages.success(request, f"Deleted {count:,} rows.{note}")
        return redirect(_back(request, client_type, rows_left=True))
    count = services.change(kept, request.user, data["status"], data["region"], data["assign"])
    if count:
        if data["assign"]:
            services.tidy_pins(client_type)
            back = redirect(_back(request, client_type, rows_left=True))
        audit(
            request,
            "leads.change",
            f"client type {client_type.pk}: {count} rows; label={data['status'] or '-'} "
            f"region={data['region'] or '-'} to={data['assign'] or '-'}",
        )
        messages.success(request, f"Changed {count:,} rows.{note}")
    else:
        none = note or " Tick some rows (or choose all rows) and pick a change."
        messages.error(request, f"Nothing changed.{none}")
    return back


@require_GET
def setup(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    holders = services.holders(client_type)
    context = {
        "seen": timezone.now(),
        "client_type": client_type,
        "regions": client_type.regions.annotate(total=Count("leads")),
        "region_form": RegionForm(),
        "delete_form": DeleteListForm(client_type, auto_id="delete_%s"),  # the region box already has id_name
        "import_form": ImportForm(client_type),
        "phone_form": phones.PhoneColumnForm(client_type, auto_id="phone_%s"),
        # The people already working on this list are ticked for a divide.
        "give": GiveForm(
            client_type, initial={f"pick_{p.pk}": True for p in services.working(client_type, request.user)}
        ),
        "pins": client_type.pins.select_related("user", "created_by")[:30],
        "holders": holders,
        "total": client_type.leads.count(),
        "unlabeled": sum(holder["open"] for holder in holders),  # outside locked files: the Divide card shows from 2 up
        "locked_unlabeled": sum(holder["unlabeled"] - holder["open"] for holder in holders),
        "max_mb": settings.IMPORT_MAX_BYTES // (1024 * 1024),
        "max_rows": f"{settings.IMPORT_MAX_ROWS:,}",
        "nonce": secrets.token_urlsafe(16),  # marks this page's import form, so sending it twice imports once
    }
    return render(request, "leads/setup.html", context)


@require_POST
@writes
@refuse_changes_when_locked
def region_add(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    form = RegionForm(request.POST)
    if form.is_valid():
        region, created = services.region_named(client_type, form.cleaned_data["name"])
        if created:
            audit(request, "region.add", f"client type {pk}: region {region.pk}")
    else:
        _show_errors(request, form)
    return redirect("setup", pk)


@require_POST
@writes
@refuse_changes_when_locked
def region_delete(request, pk, region_pk):
    region = get_object_or_404(Region, pk=region_pk, client_type_id=pk)  # must belong to the type in the URL
    if region.leads.exists():
        messages.error(request, "This region still has leads. Move them to another region first.")
    elif refusal := locks.delete_refusal(pk, region):  # a locked file with no rows left still holds the region
        messages.error(request, refusal)
    elif not Region.objects.filter(client_type_id=pk).exclude(pk=region.pk).exists():
        # A client type always keeps one region (owner's rule, 2026-12-01). refuse_changes_when_locked holds the
        # write lock around this look and the delete, so two people cannot each remove one of the last two.
        messages.error(request, "A client type needs at least one region. Add another region before removing this one.")
    else:
        region.delete()
        audit(request, "region.delete", f"client type {pk}: region {region_pk}")
    return redirect("setup", pk)


def import_once(request):
    """One form, one import: a second press of the button sends the same hidden nonce again and is turned away.
    The key that marks this form as sent (delete it when the file is refused), or None when it was sent before.
    ponytail: remembered in this server process for an hour, like the rate limits (one process with threads)."""
    nonce = request.POST.get("nonce", "")[:40]
    once = f"import-once:{request.user.pk}:{nonce}"
    return once if not nonce or cache.add(once, 1, 3600) else None


@require_POST
@rate_limit("import", 30, 3600)
@refuse_changes_when_locked
def import_file(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    form = ImportForm(client_type, request.POST, request.FILES)
    if not form.is_valid():
        _show_errors(request, form)
        return redirect("setup", pk)
    once = import_once(request)
    if once is None:
        # The first press may still be running, and may yet be refused: its own answer went to a page the browser
        # has dropped, so this is the only message the person sees. It must be true whichever way that ends.
        messages.error(
            request,
            "This file was already sent from this page, so it was not imported a second time. Press Sync in a "
            "minute. If the rows are not there, the file was refused: import it again from the set-up page to see why.",
        )
        if services.is_divided(client_type):  # where the first press lands; the plain address would open on "Mine"
            return redirect(f"{reverse('leads', args=[pk])}?assigned=none")
        return redirect("leads", pk)
    try:
        with transaction.atomic():  # a region typed in the import box is made only if the file comes in
            region = form.cleaned_data["region"]
            if form.cleaned_data["new_region"]:  # the typed name wins over the list
                region, created = services.region_named(client_type, form.cleaned_data["new_region"])
                if created:
                    audit(request, "region.add", f"client type {pk}: region {region.pk}")
            count, new, sheet = importer.run(form.cleaned_data["file"], client_type, region, request.user)
            note = phones.repeat_note(client_type, count)  # " 2 rows have a phone number already ..." or ""
    except Exception as error:
        cache.delete(once)  # an import is all-or-nothing, so nothing came in: the same page may send a file again
        if not isinstance(error, importer.BadFile):
            raise
        messages.error(request, f"Nothing was imported. {error}")
        return redirect("setup", pk)
    audit(request, "leads.import", f"client type {pk}: {count} rows, {new} new columns, region {region.pk} {sheet}")
    people = form.divide_between
    if people:  # ticked in the import box: divide the region the file came into, now. The file stays in either way.
        try:
            with transaction.atomic():
                guard = _guard(request, client_type)
                divided = services.divide(client_type, people, request.user, guard=guard, region=region)
        except services.NothingGiven as error:
            if isinstance(error, services.Conflict):
                audit(request, "leads.conflict", f"client type {pk}: {error}")
            messages.error(request, f"Imported {count:,} rows, but they were not divided. {error}{note}")
        else:
            messages.success(request, f"Imported {count:,} rows.{note}")
            _say_divided(request, client_type, people, region, divided)
            return redirect(f"{reverse('leads', args=[pk])}?assigned=me")
    if services.is_divided(client_type):  # import never gives rows to anyone: show the new ones and say what to do
        if not people:  # a refused divide has already said what happened
            messages.success(
                request, f"Imported {count:,} rows. Nobody has them yet: press Divide again to share them out.{note}"
            )
        return redirect(f"{reverse('leads', args=[pk])}?assigned=none")
    if not people:
        messages.success(request, f"Imported {count:,} rows.{note}")
    return redirect("leads", pk)


@require_POST
@writes
@refuse_changes_when_locked
def allocate(request, pk):
    client_type = get_object_or_404(ClientType, pk=pk)
    form = GiveForm(client_type, request.POST)
    valid = form.is_valid()
    # Where to go afterwards is the form's fixed choice ("leads" or nothing), never an address from the request.
    to_table = form.cleaned_data.get("back") == "leads"
    failed = redirect("leads" if to_table else "setup", pk)
    if not valid:
        _show_errors(request, form)
        return failed
    data, guard = form.cleaned_data, _guard(request, client_type)
    region = form.region if data["mode"] == "split" else None  # the other modes take no region
    note = locks.left_note(locks.left_out(client_type, data["mode"], form.plan, region, data.get("pool") != "all"))
    try:
        with transaction.atomic():  # all blocks or none
            if data["mode"] == "split":
                divided = services.divide(client_type, form.plan, request.user, guard=guard, region=region)
                pins = divided["pins"]
            else:
                divided = None
                pins = services.give(
                    client_type, data["mode"], form.plan, request.user,
                    free_only=data.get("pool") != "all", from_bottom=data.get("start") == "bottom", guard=guard,
                )
    except services.NothingGiven as error:
        if isinstance(error, services.Conflict):  # logged here, outside the rolled-back transaction
            audit(request, "leads.conflict", f"client type {pk}: {error}")
        messages.error(request, str(error) if isinstance(error, services.Conflict) else f"{error}{note}")
        return failed
    for pin in pins:
        audit(
            request,
            "leads.give",
            f"client type {pk}: No. {pin.n_from}-{pin.n_to} ({pin.count} rows) to user {pin.user_id}",
        )
    if divided:
        _say_divided(request, client_type, form.plan, region, divided)
    else:
        parts = [f"{pin.count:,} rows (No. {pin.n_from} to {pin.n_to}) to {pin.user.username}" for pin in pins]
        if data["mode"] == "count":  # only the locked rows it stepped over, not every one of the list
            free, bottom = data.get("pool") != "all", data.get("start") == "bottom"
            note = locks.left_note(locks.left_out(client_type, "count", free_only=free, given=pins, from_bottom=bottom))
        messages.success(request, f"Gave {'; '.join(parts)}. Each person now has a pin on their home page.{note}")
    if to_table:  # rows given to others: the plain table opens on "Mine" only when the giver still holds rows
        return redirect(f"{reverse('leads', args=[pk])}?assigned=me" if divided else reverse("leads", args=[pk]))
    return redirect("setup", pk)


def _say_divided(request, client_type, people, region, divided):
    """Audit a divide and tell the person how many unlabeled rows each ticked person has now."""
    where = f" region {region.pk}" if region else ""
    audit(
        request,
        "leads.divide",
        f"client type {client_type.pk}{where}: between users {[person.pk for person in people]}; "
        f"adopted {divided['adopted']}, freed {divided['freed']}, moved {divided['moved']} rows",
    )
    left = {holder["user_id"]: holder["open"] for holder in services.holders(client_type, region)}  # what was shared
    shares = ", ".join(f"{person.username} {left.get(person.pk, 0):,}" for person in people)
    said = f"Divided {region.name}. Unlabeled rows there now" if region else "Divided. Unlabeled rows now"
    note = locks.left_note(locks.left_out(client_type, "split", region=region))  # rows of locked files took no part
    messages.success(request, f"{said}: {shares}. Each person's list opens on their own rows.{note}")


def _rows_to_take_out(request, pk, safe=True):
    """Shared by copy, download and the Excel export: (client type, table rows, row count, column count),
    or a redirect back to the lead table with a message when there is nothing valid to take out."""
    client_type = get_object_or_404(ClientType, pk=pk)
    back = redirect(_back(request, client_type))
    form = CopyForm(client_type, request.POST)
    if not form.is_valid():
        _show_errors(request, form)
        return back
    target, filters = _target(request, client_type, form.cleaned_data["scope"])
    if target is None:
        messages.error(request, STALE_FILTER)
        return back
    count = target.count()
    if not count:
        messages.error(request, "No rows chosen. Tick some rows, or choose all rows of the filter under “For these rows”.")
        return back
    taken = sorted(int(i) for i in form.cleaned_data["take"])  # ticked in the copy box, in the table's order
    columns = [client_type.columns[i] for i in taken] or _columns(client_type, filters)
    extras = form.cleaned_data["extras"]
    rows = services.table(target, columns, form.cleaned_data["titles"], extras, safe)
    width = len(columns) + (len(services.EXTRA_BEFORE) + len(services.EXTRA_AFTER) if extras else 0)
    return client_type, rows, count, width


@require_POST
@rate_limit("copy", 120, 3600)
def copy_rows(request, pk):
    found = _rows_to_take_out(request, pk)
    if not isinstance(found, tuple):
        return found
    client_type, rows, count, width = found
    if count > settings.COPY_MAX_ROWS:
        messages.error(
            request,
            f"{count:,} rows is too many to copy in one go (limit {settings.COPY_MAX_ROWS:,}). "
            "Use Download CSV, or narrow the filter.",
        )
        return redirect(_back(request, client_type))
    audit(request, "leads.copy", f"client type {pk}: {count} rows, {width} columns")
    context = {
        "client_type": client_type,
        "text": services.as_tsv(rows),
        "count": count,
        "width": width,
        "back": _back(request, client_type),
    }
    return render(request, "leads/copy.html", context)


class _Echo:
    """csv.writer wants a file; this hands each written line straight back for streaming."""

    def write(self, value):
        return value


@require_POST
@rate_limit("export", 10, 3600)
def download(request, pk):
    found = _rows_to_take_out(request, pk)
    if not isinstance(found, tuple):
        return found
    client_type, rows, count, width = found
    audit(request, "leads.download", f"client type {pk}: {count} rows, {width} columns")
    writer = csv.writer(_Echo())
    lines = itertools.chain(["\ufeff"], (writer.writerow(row) for row in rows))  # BOM: Excel reads UTF-8
    response = StreamingHttpResponse(lines, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="leadweb-{pk}-{timezone.localdate():%Y-%m-%d}.csv"'
    return response
