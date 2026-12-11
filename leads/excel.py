"""Excel (.xlsx) export: the chosen rows with the columns shown, or a full report of one client type.

Every lead cell is written as plain text, never as a formula. That is what keeps a cell such as "=1+1"
from running when the file is opened: in an Excel file the cell's type decides, so no apostrophe is put
in front as in the CSV download and the copied text. Only row numbers and the summary's counts are numbers.

openpyxl builds the file in write-only mode, so a long list is not held in memory cell by cell. While it
builds, openpyxl keeps each sheet in a file of this Mac user's private temporary folder and removes it
when the file is done; the finished file itself is only ever in memory.
"""

import io

from django.contrib import messages
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from leadweb.security import rate_limit

from . import services
from .forms import CopyForm
from .models import ClientType, Label
from .views import _back, _rows_to_take_out, audit

MAX_ROWS = 1_048_575  # an Excel sheet holds 1,048,576 rows; one of them is the title row
MAX_CELL = 32_767  # the longest text one Excel cell can hold; anything longer is cut there
MAX_CELLS = 5_000_000  # rows x columns of one export: about half a minute of work for the one server process
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
BOLD = Font(bold=True)


def _text(sheet, value, bold=False):
    """One cell holding text. Setting the type by hand is what stops "=..." from being stored as a formula.
    Characters an Excel file cannot hold (stray control characters) are dropped."""
    text = ILLEGAL_CHARACTERS_RE.sub("", str(value))[:MAX_CELL]
    if not text:
        return None
    cell = WriteOnlyCell(sheet, value="")
    cell.value = text
    cell.data_type = "s"
    if bold:
        cell.font = BOLD
    return cell


def _leads_sheet(book, rows, count, width, titles, numbered):
    """The rows as they come from services.table. With titles the first row is bold, stays in view while
    scrolling and carries Excel's filter buttons. `numbered` says the first column is the row number."""
    sheet = book.create_sheet("Leads")
    for column in range(1, width + 1):  # in write-only mode widths and the frozen row must be set before the rows
        sheet.column_dimensions[get_column_letter(column)].width = 9 if numbered and column == 1 else 22
    if titles:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = f"A1:{get_column_letter(width)}{count + 1}"
    for at, row in enumerate(rows):
        is_title = titles and at == 0
        cells = [_text(sheet, cell, bold=is_title) for cell in row]
        if numbered and not is_title:
            cells[0] = int(row[0])
        sheet.append(cells)


def _summary_sheet(book, client_type, user, count):
    """First sheet of the full report: what this file is, and the counts by label, person and region."""
    sheet = book.create_sheet("Summary")
    sheet.column_dimensions["A"].width = 28
    sheet.column_dimensions["B"].width = 16
    sheet.column_dimensions["C"].width = 16

    def line(*cells, bold=False):
        sheet.append([cell if isinstance(cell, int) else _text(sheet, cell, bold=bold) for cell in cells])

    line("LeadWeb full report", client_type.name, bold=True)
    line("Made", f"{timezone.localtime():%d %b %Y, %H:%M} Nepal time, by {user.username}")
    line("Rows", count)
    line("")
    line("By label", "Rows", bold=True)
    by_label = dict(client_type.leads.values_list("status").annotate(rows=Count("pk")))
    for label in Label.objects.all():
        line(label.name, by_label.get(label.key, 0))
    line("Unlabeled", by_label.get("", 0))
    line("")
    line("By person", "Rows", "Still unlabeled", bold=True)
    for holder in services.holders(client_type):
        line(holder["username"] or "Nobody yet", holder["total"], holder["unlabeled"])
    line("")
    line("By region", "Rows", bold=True)
    for name, rows in client_type.leads.values_list("region__name").annotate(rows=Count("pk")).order_by("region__name"):
        line(name or "No region", rows)


@require_POST
@rate_limit("export", 10, 3600)  # one allowance for every kind of download, CSV included
def export(request, pk):
    """Download leads as an Excel file. With `full`: every row and column of the client type plus a summary
    sheet, whatever is ticked or filtered. Without: the chosen rows with the columns shown, like Download CSV."""
    full = "full" in request.POST
    if full:
        client_type = get_object_or_404(ClientType, pk=pk)
        leads, columns = client_type.leads.all(), list(client_type.columns)
        count, titles, numbered = leads.count(), True, True
        width = len(columns) + len(services.EXTRA_BEFORE) + len(services.EXTRA_AFTER)
        rows = services.table(leads, columns, titles=True, extras=True, safe=False)
        if not count:
            messages.error(request, "There are no rows to put in a report yet. Import a file first.")
            return redirect(_back(request, client_type))
    else:
        found = _rows_to_take_out(request, pk, safe=False)
        if not isinstance(found, tuple):
            return found
        client_type, rows, count, width = found
        chosen = CopyForm(client_type, request.POST)
        chosen.is_valid()  # it is: _rows_to_take_out has just accepted the same fields
        titles, numbered = chosen.cleaned_data["titles"], chosen.cleaned_data["extras"]
    if count > MAX_ROWS:
        messages.error(
            request,
            f"{count:,} rows do not fit in one Excel sheet (it holds {MAX_ROWS:,}). Use Download CSV, or narrow the filter.",
        )
        return redirect(_back(request, client_type))
    if count * width > MAX_CELLS:
        messages.error(
            request,
            f"{count:,} rows of {width} columns are more than {MAX_CELLS:,} cells, too many for one Excel file here. "
            "Use Download CSV, show fewer columns, or narrow the filter.",
        )
        return redirect(_back(request, client_type))

    book = Workbook(write_only=True)
    if full:
        _summary_sheet(book, client_type, request.user, count)
    _leads_sheet(book, rows, count, width, titles, numbered)
    made = io.BytesIO()
    book.save(made)
    audit(request, "leads.excel", f"client type {pk}: {'full report, ' if full else ''}{count} rows, {width} columns")
    response = HttpResponse(made.getvalue(), content_type=XLSX)
    name = f"leadweb-{pk}-{timezone.localdate():%Y-%m-%d}{'-full-report' if full else ''}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response
