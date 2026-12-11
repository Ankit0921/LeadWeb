"""The tab rows of the lead table (build 12, owner's answers of 2026-12-11). Split from views.py to keep it small.

Above the table, one row: All, Unlabeled, All labeled and one tab per label, then "+ Label". Under the table, the
regions of the client type; under a chosen region, "All <region>" and that region's files ("Data 1", "Data 2", ...),
like the sheet tabs of a workbook. No tab mixes the files of different regions. With a file open, its rows are
numbered 1 to N like the imported sheet; the list-wide No. stays beside them."""

from django.db.models import Case, Count, F, When, Window
from django.db.models.functions import RowNumber

from .locks import describe_file, file_name
from .models import Lead, Sheet


def label_row(form, leads, user, labels):
    """[(tab, label key, name, colour, count, on)]: All, Unlabeled, All labeled, then each label. One grouped query.
    The counts follow every filter but the tab and the label, so choosing one never changes the others' numbers. A
    label is on when it is the chosen label, whatever the tab (the Label box may choose it on All); else the tab is."""
    per = dict(form.apply(leads, user, tab=False, status=False).values_list("status").annotate(rows=Count("pk")))
    total, unlabeled = sum(per.values()), per.get("", 0)
    row = [("all", "", "All", "", total), ("unlabeled", "", "Unlabeled", "", unlabeled)]
    row += [("labeled", "", "All labeled", "", total - unlabeled)]
    row += [("labeled", label.key, label.name, label.colour, per.get(label.key, 0)) for label in labels]
    tab, status = form.cleaned_data.get("tab") or "all", form.cleaned_data.get("status") or ""
    return [(t, key, name, colour, count, key == status if status else not key and t == tab) for t, key, name, colour, count in row]


def file_rows(form, client_type, user):
    """What goes under the table. "regions": [(region, rows, on)], counted in every filter but the region and the
    file. Once a region is chosen (or a file, whose region then counts as chosen): "region", its "all" count and its
    "files" [(sheet, rows)] with rows in every filter but the file; a chosen file with no rows left still shows, as
    the way back, and so does a locked one: else nobody could unlock it, and its region and client type could never
    be deleted. Rows added by hand have no file: they count under "All <region>" only. "sheet": the open file."""
    leads, chosen = client_type.leads.all(), form.cleaned_data
    regions = list(client_type.regions.all())
    sheet = Sheet.objects.select_related("region", "locked_by").filter(pk=chosen["sheet"]).first() if chosen.get("sheet") else None
    region = next((r for r in regions if str(r.pk) == chosen.get("region")), sheet.region if sheet else None)
    per_region = dict(form.apply(leads, user, region=False, sheet=False).values_list("region").annotate(rows=Count("pk")))
    found = {"sheet": sheet, "region": region, "files": [], "all": 0, "shown": bool(region or any(per_region.values()))}
    found["regions"] = [(r, per_region.get(r.pk, 0), r == region) for r in regions]
    if region:
        here = form.apply(leads.filter(region=region), user, region=False, sheet=False)
        per_sheet = dict(here.values_list("sheet").annotate(rows=Count("pk")))
        found["all"] = sum(per_sheet.values())
        files = region.sheets.select_related("locked_by")
        found["files"] = [(s, per_sheet.get(s.pk, 0)) for s in files if s.pk in per_sheet or s == sheet or s.locked_at]
    if sheet:
        found["name"] = file_name(sheet)  # the heading's small name: "Bhaktapur · Data 1"
        found["locked"] = describe_file(sheet) if sheet.locked_at else ""
    return found


def places(sheet, leads):
    """{lead pk: its row in its file}: 1 to N by row number, counted over the whole file whatever the filters, like
    the rows of the imported sheet. A deleted row moves the rows after it up by one; the No. never changes. One query.
    ponytail: the window numbers every row of the file on each drawing (a sort of the file's rows; fine at household
    size). Store the place on the row if files grow past ~100,000 rows and this shows."""
    pks = [lead.pk for lead in leads if lead.sheet_id == sheet.pk]
    if not pks:
        return {}
    # Django runs a filter on a window in an outer query, but keeps plain filters inside it, before the window counts:
    # filtered on these pks, the window would number the page's rows alone. So the inner query is the whole file and
    # the window is kept (CASE) only for the page's rows, which the outer query picks.
    row = Case(When(pk__in=pks, then=Window(RowNumber(), order_by=F("number").asc())))
    return dict(Lead.objects.filter(sheet=sheet).annotate(row=row).filter(row__isnull=False).values_list("pk", "row"))
