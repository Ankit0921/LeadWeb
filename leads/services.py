"""Work that is more than one query: building a table for copy/download, and giving rows to people."""

import re

from django.contrib.auth import get_user_model
from django.db.models import BigIntegerField, Case, Count, DateTimeField, F, Max, Min, Q, Value, When
from django.utils import timezone

from .models import UNLOCKED, AuditLog, Label, Pin, Region

def audit(request, action, detail=""):
    """One line in the audit log: who, what, from where. Counts and IDs only, never lead data."""
    AuditLog.objects.create(actor=request.user, action=action, detail=detail[:300], ip=request.META.get("REMOTE_ADDR"))


def region_named(client_type, name):
    """The region of this client type with this name, made if it is not there yet: (region, was it made).
    Capitals and extra spaces do not make a second region: "kent" and "Kent " are the region "Kent". A name some
    other client type already uses keeps that spelling, so the home page shows one tab for it."""
    name = " ".join(name.split())
    region = client_type.regions.filter(name__iexact=name).first()
    if region:
        return region, False
    known = Region.objects.filter(name__iexact=name).values_list("name", flat=True).first()
    return client_type.regions.create(name=known or name), True


EXTRA_BEFORE = ["No."]
EXTRA_AFTER = ["Label", "Region", "Given to", "Label changed"]

_FORMULA_START = re.compile(r"^[=+\-@\t\r]")
_ONLY_NUMBER_OR_PHONE = re.compile(r"^[+-][\d\s().]*$")


def safe_cell(text):
    """Stop a cell from running as a spreadsheet formula when pasted or opened (CSV injection).

    Cells starting with = + - @ tab or CR get a leading apostrophe, which spreadsheets read as "plain
    text". Exception: + or - followed only by digits, spaces, brackets and dots (a phone number or a
    negative number). Without letters such a cell cannot name a function, a cell or a program, so it is
    harmless, and phone numbers stay clean when pasted into a message. A hyphen further in is not part of
    the exception: Excel would do the subtraction, so "+977-9841234567" gets the apostrophe and keeps its digits.
    """
    if _FORMULA_START.match(text) and not _ONLY_NUMBER_OR_PHONE.match(text):
        return "'" + text
    return text


def table(leads, columns, titles=True, extras=False, safe=True):
    """Yield one list of cell texts per row, for the given Lead queryset and column titles. `safe` puts the
    apostrophe in front of formula-like cells (copy and CSV); the Excel export stores text cells and passes False."""
    clean = safe_cell if safe else str
    if titles:
        yield [clean(t) for t in (EXTRA_BEFORE + columns + EXTRA_AFTER if extras else columns)]
    rows = leads.select_related("region", "assigned_to") if extras else leads
    names = dict(Label.objects.values_list("key", "name")) if extras else {}
    for lead in rows.iterator(chunk_size=2000):
        cells = [lead.data.get(title, "") for title in columns]
        if extras:
            when = lead.status_changed_at  # stored in UTC; shown in Nepal time like everywhere else
            changed = timezone.localtime(when).strftime("%Y-%m-%d %H:%M") if when else ""
            cells = [
                str(lead.number),
                *cells,
                names.get(lead.status, ""),
                lead.region.name if lead.region else "",
                lead.assigned_to.username if lead.assigned_to else "",
                changed,
            ]
        yield [clean(cell) for cell in cells]


def as_tsv(rows):
    """Tab-separated text for the clipboard. Tabs and line breaks inside a cell become spaces.

    A cell that then starts with a double quote gets a leading apostrophe. A spreadsheet reads a pasted
    cell that begins with a quote as quoted text: it strips the quotes (so "=1+1" would arrive as a
    formula that safe_cell never saw) and lets the cell run on across tabs and lines to the next quote.
    The CSV download does not need this: csv.writer quotes such cells itself.
    """
    lines = []
    for row in rows:
        cells = (" ".join(cell.split()) for cell in row)
        lines.append("\t".join("'" + cell if cell.startswith('"') else cell for cell in cells))
    return "\n".join(lines)


def change(leads, user, status="", region="", assign=""):
    """Apply label / region / person in ONE update statement, so the row set cannot shift halfway.
    The label date and author move only on rows whose label really changes. Every changed row also
    records who touched it last and when (changed_by / changed_at), which conflict checks rely on."""
    now, changes = timezone.now(), {}
    if region:
        changes["region_id"] = int(region)  # never cleared: every row keeps a region
    if assign:
        changes["assigned_to_id"] = None if assign == "clear" else int(assign)
    if region or assign:
        changes.update(changed_at=now, changed_by_id=user.pk)
    if status:
        new = "" if status == "clear" else status
        differs = ~Q(status=new)

        def only_if_label_differs(value, field, kind):
            return Case(When(differs, then=Value(value)), default=F(field), output_field=kind)

        changes["status"] = new
        changes["status_changed_at"] = only_if_label_differs(now, "status_changed_at", DateTimeField())
        changes["status_changed_by_id"] = only_if_label_differs(user.pk, "status_changed_by_id", BigIntegerField())
        if "changed_at" not in changes:
            changes["changed_at"] = only_if_label_differs(now, "changed_at", DateTimeField())
            changes["changed_by_id"] = only_if_label_differs(user.pk, "changed_by_id", BigIntegerField())
    return leads.update(**changes) if changes else 0


def conflict_message(leads, user, seen):
    """A sentence naming who changed which of these rows, and when, if another person changed any of
    them after `seen` (the moment this user's page was loaded). "" when there is no conflict.

    Every row counts, given to someone or not. The caller decides when to check at all (only in a divided
    list). Each row also says whose it is now, because a divide may just have moved it.
    """
    clash = leads.filter(changed_at__gt=seen).exclude(changed_by=user)
    latest = list(clash.select_related("changed_by", "assigned_to").order_by("-changed_at")[:3])
    if not latest:
        return ""

    def whose(lead):
        if lead.assigned_to_id == user.pk:
            return "yours"
        return f"{lead.assigned_to.username}'s" if lead.assigned_to else "nobody's"

    parts = [
        f"{lead.changed_by.username if lead.changed_by else 'someone'} changed row No. {lead.number} "
        f"at {timezone.localtime(lead.changed_at):%H:%M:%S on %d %b %Y} (now {whose(lead)})"
        for lead in latest
    ]
    more = clash.count() - len(latest)
    return (
        "Conflict: " + "; ".join(parts) + (f"; and {more:,} more rows" if more else "")
        + ", Nepal time, after you opened this page. Nothing was changed. Press Sync to see the latest, then try again."
    )


class NothingGiven(Exception):
    """The message is written for the user."""


class Conflict(NothingGiven):
    """Someone else changed the same rows after this user's page was loaded."""


def give(
    client_type, mode, plan, giver, free_only=True, from_bottom=False, guard=None, unlabeled_only=False, region=None
):
    """Give rows of client_type to people and leave each of them a pin. Call inside a transaction.

    mode "count": plan = [(user, how_many), ...] blocks taken in order from the top or the bottom
    mode "range": plan = [(user, first_no, last_no), ...] exact row numbers, whoever has them now
    mode "region": plan = [(user, region), ...] every row of each region, whoever has them now
    For "count" the pool is the rows nobody has yet (free_only) or all rows, and with unlabeled_only just
    the ones without a label. `region` keeps every mode inside that one region. Returns the pins as created:
    each says what was just given to one person. Sharing equally is divide(), further down.
    guard(rows) may return a conflict message for a block of rows; then nothing at all is given.
    Rows of a locked file are left out: they keep their holder (locks.left_out counts them for the message).
    """
    leads = client_type.leads.filter(UNLOCKED)
    if region:
        leads = leads.filter(region=region)
    if mode == "range":
        blocks = [(user, leads.filter(number__range=(first, last))) for user, first, last in plan]
    elif mode == "region":
        blocks = [(user, leads.filter(region=place)) for user, place in plan]
    else:
        pool = leads.filter(assigned_to=None) if free_only else leads
        if unlabeled_only:
            pool = pool.filter(status="")
        numbers = list(pool.order_by("number").values_list("number", flat=True))
        people, sizes = zip(*plan)
        if sum(sizes) > len(numbers):
            raise NothingGiven(
                f"Only {len(numbers):,} rows are available but {sum(sizes):,} were asked for. Nothing was given."
            )
        if from_bottom:
            numbers.reverse()
        blocks, at = [], 0
        for user, size in zip(people, sizes):
            chunk = numbers[at : at + size]
            at += size
            if chunk:  # a chunk is a run of neighbours in the pool, so its number range picks exactly it
                blocks.append((user, pool.filter(number__range=(min(chunk), max(chunk)))))

    for _, rows in blocks:
        message = guard(rows) if guard else ""
        if message:
            raise Conflict(message)
    pins, now = [], timezone.now()
    for user, rows in blocks:
        found = rows.aggregate(first=Min("number"), last=Max("number"), count=Count("pk"))
        if found["count"]:
            rows.update(assigned_to=user, changed_at=now, changed_by=giver)
            pins.append(
                Pin.objects.create(
                    client_type=client_type, user=user, created_by=giver,
                    n_from=found["first"], n_to=found["last"], count=found["count"],
                )
            )
            _take_in_older_pins(pins[-1])
    if not pins:
        raise NothingGiven("There were no rows to give.")
    tidy_pins(client_type)
    return pins


def _take_in_older_pins(pin):
    """One person's pins in a client type must never overlap, or the home page counts a row once under each.
    So a new pin takes the place of that person's older pins that it touches (inside it, around it or half
    over it): they are removed and, in the database, the new pin covers their rows too and counts what the
    person holds there now. The object handed in is left as it is: it says what was just given, and the
    message and the audit log quote those numbers."""
    older = Pin.objects.filter(
        client_type=pin.client_type_id, user=pin.user_id, n_from__lte=pin.n_to, n_to__gte=pin.n_from
    ).exclude(pk=pin.pk)
    span = older.aggregate(first=Min("n_from"), last=Max("n_to"))
    if span["first"] is None:
        return
    older.delete()
    first, last = min(pin.n_from, span["first"]), max(pin.n_to, span["last"])
    held = pin.client_type.leads.filter(number__range=(first, last), assigned_to=pin.user_id).count()
    Pin.objects.filter(pk=pin.pk).update(n_from=first, n_to=last, count=held)


def tidy_pins(client_type):
    """Remove the pins that are finished: none of their rows is with that person any more (moved or deleted)."""
    for pin in Pin.objects.filter(client_type=client_type):
        if not client_type.leads.filter(number__range=(pin.n_from, pin.n_to), assigned_to=pin.user_id).exists():
            pin.delete()


def is_divided(client_type):
    """Divided is not stored anywhere: a client type is divided while at least one of its rows is given to someone."""
    return client_type.leads.exclude(assigned_to=None).exists()


def holders(client_type, region=None, leads=None):
    """Who holds what, in one query: a dict per holder, ordered by the lowest row number they hold.
    The rows nobody has form the entry whose user_id is None. With a region, only that region's rows count;
    with `leads` (a queryset), only those. "open": the unlabeled ones outside locked files, what a divide shares."""
    rows = leads if leads is not None else client_type.leads.filter(region=region) if region else client_type.leads.all()
    rows = rows.values(
        user_id=F("assigned_to_id"), username=F("assigned_to__username"), is_active=F("assigned_to__is_active")
    )
    counted = rows.annotate(
        total=Count("pk"), unlabeled=Count("pk", filter=Q(status="")), open=Count("pk", filter=Q(status="") & UNLOCKED),
        first=Min("number"),
    )
    return list(counted.order_by("first"))


def _labeled_today(client_type):
    """Rows of this client type whose label changed since midnight, Nepal time."""
    midnight = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return client_type.leads.filter(status_changed_at__gte=midnight)


def working(client_type, viewer):
    """The active people to pre-tick for a divide, by username: whoever holds an unlabeled row here,
    whoever labeled a row here today, and the viewer."""
    holding = client_type.leads.filter(status="").values("assigned_to")
    labeling = _labeled_today(client_type).values("status_changed_by")
    users = get_user_model().objects.filter(is_active=True).order_by("username")
    return list(users.filter(Q(pk__in=holding) | Q(pk__in=labeling) | Q(pk=viewer.pk)))


def divide(client_type, people, giver, guard=None, region=None):
    """Share the unlabeled rows equally between `people`. Call inside a transaction.
    With a region, only that region's rows take part: every row of the other regions stays as it is.

    A row that stays with the same person is not touched at all, so that person's open page keeps working.
    Labeled rows never change hands; the one exception is a labeled row nobody has, which goes to the ticked
    person who labeled it. The person already working at the top keeps the top. Row numbers may have gaps.
    When the ticked people already hold equal shares, nothing moves, so a second press changes nothing.
    Returns {"pins": the new pins, "adopted": labeled rows taken on, "freed": rows that went back to nobody,
    "moved": rows dealt out to a person}. guard(rows) may return a conflict message; then nothing changes.
    Rows of a locked file take no part: they keep their holder, and the shares are made of the other rows.
    """
    every = client_type.leads.filter(region=region) if region else client_type.leads.all()
    leads = every.filter(UNLOCKED)
    where = f"the region {region.name}" if region else "this list"
    inside = f" in {where}" if region else ""  # the messages for a whole list stay as they were
    unlabeled = leads.filter(status="")
    message = guard(unlabeled) if guard else ""
    if message:
        raise Conflict(message)
    # The owner's rule (2026-12-01): Divide only once a file came in, and only when every ticked person gets at
    # least one unlabeled row. The pot is every unlabeled row of the list (or the region), whoever holds it now.
    pot = unlabeled.count()
    if not pot:
        if not every.exists():
            raise NothingGiven(
                f"Nothing has been imported into {where} yet, so there is nothing to divide. "
                "Import a file first. Nothing was changed."
            )
        if every.filter(status="").exists():
            raise NothingGiven(f"Every unlabeled row in {where} is in a locked file, so there is nothing to divide. Nothing was changed.")
        raise NothingGiven(f"Every row in {where} has a label, so there is nothing to divide. Nothing was changed.")
    if pot < len(people):
        if pot == 1:
            raise NothingGiven(
                f"Only 1 row{inside} is unlabeled, and one row cannot be divided between {len(people)} people. "
                "To hand it to one person, use “Give rows: exact row numbers”. Nothing was changed."
            )
        raise NothingGiven(
            f"Only {pot} rows{inside} are unlabeled, too few for {len(people)} people: everyone ticked must get "
            f"at least one row. Tick {pot} people or fewer. Nothing was changed."
        )
    stamp = {"changed_at": timezone.now(), "changed_by": giver}
    adopted = leads.filter(assigned_to=None, status_changed_by__in=people).exclude(status="").update(
        assigned_to_id=F("status_changed_by_id"), **stamp
    )
    # Someone who is not ticked has stopped working here: their unlabeled rows go back into the pot.
    freed = unlabeled.exclude(assigned_to=None).exclude(assigned_to__in=people).update(assigned_to=None, **stamp)
    held = {holder["user_id"]: holder for holder in holders(client_type, leads=leads)}
    people = sorted(people, key=lambda p: (held[p.pk]["first"] if p.pk in held else float("inf"), p.username))
    base, extra = divmod(sum(holder["unlabeled"] for holder in held.values()), len(people))
    shares = [base + (place < extra) for place in range(len(people))]
    haves = [held[person.pk]["unlabeled"] if person.pk in held else 0 for person in people]
    # Already equal: the ticked people hold exactly these shares between them, so no unlabeled row is free. Then
    # everyone keeps what they have. Dealing by place would only pass an odd row from the person who has it to
    # whoever now holds a lower row number, and a second press of the same Divide must change nothing.
    if sorted(haves, reverse=True) == shares:
        shares = haves
    needs = []
    for person, have, share in zip(people, haves, shares):
        if have > share:  # too many: the highest-numbered ones go back, so the rows being worked on at the top stay
            mine = unlabeled.filter(assigned_to=person)
            cut = mine.order_by("number").values_list("number", flat=True)[share]
            freed += mine.filter(number__gte=cut).update(assigned_to=None, **stamp)
        elif have < share:
            needs.append((person, share - have))
    # What is free and unlabeled now is exactly the sum of the needs. give() deals it from the top and leaves pins.
    pins = give(client_type, "count", needs, giver, unlabeled_only=True, region=region) if needs else []
    moved = sum(pin.count for pin in pins)
    if not (adopted or freed or moved):
        raise NothingGiven(
            f"The unlabeled rows{inside} are already shared equally between the ticked people. Nothing was changed."
        )
    tidy_pins(client_type)
    return {"pins": pins, "adopted": adopted, "freed": freed, "moved": moved}


def team_status(client_type, viewer):
    """Everything the status line above the lead table needs: is the list divided, who has how much left,
    who else is working here, and which one-press button (if any) to offer. What is left, and what a divide can
    share, are the unlabeled rows outside locked files ("open"); the ones inside are counted apart."""
    held = holders(client_type)
    divided = any(holder["user_id"] for holder in held)
    unlabeled = sum(holder["open"] for holder in held)
    free = sum(holder["open"] for holder in held if holder["user_id"] is None)
    mine = sum(holder["open"] for holder in held if holder["user_id"] == viewer.pk)
    others = []
    if not divided:  # active people other than the viewer who labeled a row here today, and when they last did
        theirs = _labeled_today(client_type).filter(status_changed_by__is_active=True).exclude(status_changed_by=viewer)
        name = "status_changed_by__username"
        latest = theirs.values_list(name).annotate(last=Max("status_changed_at")).order_by(name)
        others = [(username, f"{timezone.localtime(last):%H:%M}") for username, last in latest]
    people = working(client_type, viewer)
    # The button ticks `people`, and divide() needs at least one unlabeled row for each of them. The viewer is
    # always one of them, so an empty or a finished list never offers it either.
    fits = len(people) <= unlabeled
    if divided:
        button = "again" if fits and (free or not mine) else ""
    else:
        button = "divide" if others and fits else ""
    return {
        "divided": divided,
        "total": sum(holder["total"] for holder in held),
        "unlabeled": unlabeled,
        "locked_unlabeled": sum(holder["unlabeled"] for holder in held) - unlabeled,
        "free": free,
        "left": [(h["username"], h["open"]) for h in held if h["user_id"] and h["open"]],
        "others": others,
        "people": people,
        "names": [person.username for person in people if person.pk != viewer.pk],
        "button": button,
    }
