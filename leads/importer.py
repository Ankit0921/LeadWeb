"""Turn an uploaded CSV or Excel (.xlsx) file into leads.

The file type is decided by its content, never by its name (check 21). The file is only read,
never saved or served, and its name is ignored (check 22): it is held in memory for the length of the
request (settings.FILE_UPLOAD_HANDLERS has no handler that writes to disk). Every import is all-or-nothing.
"""

import codecs
import csv
import datetime
import io
import logging
import zipfile

from django.conf import settings
from django.db import transaction
from django.db.models import Max

from . import phones
from .models import ClientType, Lead, Sheet

logger = logging.getLogger("leadweb")
BATCH = 1000
EXCEL_LAST_ROW = 1_048_576  # no real .xlsx file has a row below this one
MAX_CELL = csv.field_size_limit()  # 131,072 characters: the CSV reader's own limit, applied to Excel cells too


class BadFile(Exception):
    """The message is written for the user and safe to show."""


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))  # Excel hands phone numbers over as 447911123456.0
    if isinstance(value, datetime.datetime) and value.time() == datetime.time(0):
        return value.date().isoformat()
    return str(value).strip()


def _trim(cells):
    cells = [_cell(c) for c in cells]
    while cells and not cells[-1]:
        cells.pop()
    return cells


def _add_title(titles, raw):
    title = raw[:100] or f"Column {len(titles) + 1}"
    base, n = title, 2
    while title in titles:
        title, n = f"{base} ({n})", n + 1
    titles.append(title)


def _csv_rows(f):
    sample = f.read(64 * 1024)
    if b"\x00" in sample:
        raise BadFile("This is not a CSV or .xlsx file. In Excel choose Save As, then CSV UTF-8 or Excel Workbook.")
    f.seek(0)
    encoding = "utf-8-sig"
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while chunk := f.read(1024 * 1024):
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        encoding = "cp1252"  # what Excel on Windows writes for plain "CSV"
    f.seek(0)
    lines = sample.decode(encoding, "replace").splitlines()
    delimiter = max(",;\t|", key=lines[0].count) if lines else ","  # ties go to the comma
    text = io.TextIOWrapper(f, encoding=encoding, errors="replace", newline="")
    try:
        yield from csv.reader(text, delimiter=delimiter)
    except csv.Error:
        raise BadFile("This CSV file is damaged or has a cell that is too large.") from None
    finally:
        text.detach()  # leave the upload open; Django cleans it up


def _xlsx_rows(f):
    from openpyxl import load_workbook  # uses defusedxml when installed (it is)

    try:
        with zipfile.ZipFile(f) as archive:
            if sum(item.file_size for item in archive.infolist()) > settings.IMPORT_MAX_UNZIPPED_BYTES:
                raise BadFile("This Excel file is too large when unpacked. Split it into smaller files.")
        f.seek(0)
        book = load_workbook(f, read_only=True, data_only=True)  # data_only: formula results, not formulas
        try:
            sheet = book.worksheets[0]
            # The file carries a tag that claims the sheet's size, and some programs write it wrong. Drop the
            # claim and read the real cells, or rows and columns would go missing without a word.
            sheet.reset_dimensions()
            # That leaves the row numbers written in the file as the only limit, and the reader hands over one
            # empty row for every number a file skips. A damaged file that jumps to row 4,000,000,000,000 would
            # keep this loop (and the database write lock) busy for good. So stop at the first row past Excel's
            # last one and refuse the file: nothing is left out without a word.
            for at, row in enumerate(sheet.iter_rows(values_only=True)):
                if at == EXCEL_LAST_ROW:
                    raise BadFile(
                        f"This Excel file is damaged: one of its rows is numbered beyond the last row Excel can "
                        f"have ({EXCEL_LAST_ROW:,}). Open it in Excel, save it again, and import that file."
                    )
                yield row
        finally:
            book.close()
    except BadFile:
        raise
    except Exception:
        logger.warning("xlsx import failed", exc_info=True)
        raise BadFile("This Excel file could not be read. Save it again as .xlsx or as CSV.") from None


def run(upload, client_type, region=None, user=None):
    """Import every row of the upload into client_type. Returns (rows imported, new columns added, sheet).
    The rows of one file are one sheet of their region ("Data 1", "Data 2", ...): made here, so a refused file
    leaves none behind."""
    f = upload.file
    head = f.read(8)
    f.seek(0)
    if head.startswith(b"PK\x03\x04"):
        rows = _xlsx_rows(f)
    elif head.startswith(b"\xd0\xcf\x11\xe0"):
        raise BadFile("Old .xls files are not supported. Open it in Excel and save as .xlsx or CSV.")
    else:
        rows = _csv_rows(f)
    rows = (_trim(row) for row in rows)

    # Kept as text and wrapped in BadFile where it is raised: an exception object stored here would keep this
    # function's variables alive after it was raised, and the file reader would be closed too late.
    too_wide = f"A section can hold at most {settings.IMPORT_MAX_COLUMNS} columns."
    first = next(rows, [])
    if len(first) > settings.IMPORT_MAX_COLUMNS:
        raise BadFile(too_wide)  # before the titles are built: telling thousands of equal titles apart takes minutes
    titles = []
    for raw in first:
        _add_title(titles, raw)
    if not titles:
        raise BadFile("The file is empty. The first row must hold the column titles.")

    with transaction.atomic():
        client_type = ClientType.objects.get(pk=client_type.pk)  # fresh column list inside the transaction
        if client_type.locked_at:  # locked after this upload was let in (it may have waited for its turn): the lock wins
            raise BadFile("This list was locked while the file was on its way. Unlock it first.")
        # Start after the highest number ever used, not the highest that exists now: pins and the audit log
        # name rows by number, so a deleted row's number must never come back as a different lead.
        number = max(client_type.last_number, client_type.leads.aggregate(top=Max("number"))["top"] or 0)
        sheet = None
        if region:  # numbered after the highest ever used in this region, so "Data 2" never comes back as other rows
            top = region.sheets.aggregate(top=Max("number"))["top"] or 0
            sheet = Sheet.objects.create(region=region, number=top + 1, created_by=user)
        # The phone column, for the "Repeat" marks: the client type's, or else the first title that says phone.
        columns = client_type.columns + [title for title in titles if title not in client_type.columns]
        picked = client_type.phone_column is None and phones.pick_column(columns) is not None
        if picked:
            client_type.phone_column = phones.pick_column(columns)
        phone = phones.phone_titles(client_type, columns)  # the phone column first, then any other that says phone
        count, batch = 0, []
        for cells in rows:
            if not cells:
                continue  # blank row
            count += 1
            if count > settings.IMPORT_MAX_ROWS:
                raise BadFile(
                    f"This file has more than {settings.IMPORT_MAX_ROWS:,} rows. Split it and import the parts."
                )
            if len(cells) > settings.IMPORT_MAX_COLUMNS:
                raise BadFile(too_wide)
            if max(map(len, cells)) > MAX_CELL:  # Excel itself stops at 32,767; only a made-up file has more
                raise BadFile(f"This file has a cell with more than {MAX_CELL:,} characters. Shorten that cell.")
            while len(titles) < len(cells):
                _add_title(titles, "")  # row is wider than the title row
            data = {title: cell for title, cell in zip(titles, cells) if cell}
            batch.append(
                Lead(
                    client_type=client_type,
                    number=number + count,
                    data=data,
                    search="\n".join(cells).lower(),
                    region=region,
                    sheet=sheet,
                    phone_key=phones.key_of(data, phone),
                )
            )
            if len(batch) == BATCH:
                Lead.objects.bulk_create(batch)
                batch = []
        Lead.objects.bulk_create(batch)
        if not count:
            raise BadFile("The file has column titles but no rows.")
        new = [title for title in titles if title not in client_type.columns]
        if len(client_type.columns) + len(new) > settings.IMPORT_MAX_COLUMNS:
            raise BadFile(too_wide)
        client_type.columns = client_type.columns + new
        client_type.last_number = number + count
        if picked:  # the rows from before this file get their phone keys too, so a repeat of them is seen
            phones.recompute(client_type, client_type.leads.filter(number__lte=number))
        client_type.save(update_fields=["columns", "last_number", "phone_column"])
    return count, len(new), sheet
