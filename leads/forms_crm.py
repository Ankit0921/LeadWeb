"""Forms of the CRM pages (leads/record.py and the stages after it). Choices are rebuilt on the server from this
client type, the labels and the active accounts, so a made-up value is refused (check 16). Only the fields named
here are ever read from a request (check 51)."""

import datetime

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone

from . import services
from .importer import MAX_CELL
from .models import Activity, Label

NO_LABEL = "No label"  # a word the Labels page keeps for itself (forms.TAKEN), so no real label is called that
MAX_TEXT = 2000
MAX_SUMMARY = 10_000  # Sonetel's call summary, pasted by hand
NOT_ON_PAGE = {"invalid_choice": "That is not a choice on this page. Nothing was saved. Press Sync and try again."}


def day_range():
    """The days a follow-up may fall on: from a year back (to log one that was missed) to three years ahead."""
    today = timezone.localdate()
    return today - datetime.timedelta(days=366), today + datetime.timedelta(days=3 * 365 + 1)


def check_day(day):
    first, last = day_range()
    if not first <= day <= last:
        raise forms.ValidationError(f"Choose a day between {first:%d %b %Y} and {last:%d %b %Y}.")
    return day


def _active_users():
    return get_user_model().objects.filter(is_active=True).order_by("username")


class DayInput(forms.DateInput):
    input_type = "date"  # the browser's own date picker; the server checks the day again (check_day)

    def __init__(self):
        super().__init__(format="%Y-%m-%d")

    def get_context(self, name, value, attrs):
        first, last = day_range()
        return super().get_context(name, value, {**(attrs or {}), "min": first.isoformat(), "max": last.isoformat()})


class TextBox(forms.CharField):
    """A textarea's text with each line break as one character, as the box's maxlength counted it in the browser,
    which then sends it as CRLF: else text the box took could be refused here as too long."""

    def to_python(self, value):
        return super().to_python(value).replace("\r\n", "\n")


class LogForm(forms.Form):
    """"Log what happened" on a lead's page: what was done, a label move and the next follow-up, in one go."""

    kind = forms.ChoiceField(
        choices=[(k, name) for k, name in Activity.Kind.choices if k != Activity.Kind.DONE],  # "done" is the Done button's
        initial=Activity.Kind.CALL, widget=forms.RadioSelect,
        error_messages={"required": "Choose Call, Meeting, Email or Note. Nothing was saved.", **NOT_ON_PAGE},
    )
    result = forms.ChoiceField(
        choices=[("", "No result"), *Activity.Result.choices], initial="", required=False, widget=forms.RadioSelect,
        label="Call result", error_messages=NOT_ON_PAGE,
    )
    text = TextBox(
        max_length=MAX_TEXT, required=False, label="What happened",
        error_messages={"max_length": "“What happened” can be at most %(limit_value)s characters. Nothing was saved."},
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "e.g. Spoke to the owner, wants a price for 10 panels"}),
    )
    # Kept apart from "What happened": that is the person's own note, this is what the phone app wrote.
    summary = TextBox(
        max_length=MAX_SUMMARY, required=False, label="Sonetel summary (paste)",
        error_messages={"max_length": "The Sonetel summary can be at most %(limit_value)s characters. Nothing was saved."},
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "Paste the call summary from the Sonetel app"}),
    )
    move = forms.ChoiceField(required=False, label="Move to label", error_messages=NOT_ON_PAGE)
    due = forms.DateField(required=False, widget=DayInput(), label="Next follow-up")
    what = forms.CharField(
        max_length=200, required=False, label="What to do then", widget=forms.TextInput(attrs={"placeholder": "e.g. Send the price"})
    )
    person = forms.ModelChoiceField(queryset=None, required=False, empty_label=None, label="For", error_messages=NOT_ON_PAGE)
    # The lead's open follow-ups, to tick as done with this save: no second form to send (and lose what was typed).
    done = forms.ModelMultipleChoiceField(
        queryset=None, required=False, widget=forms.CheckboxSelectMultiple, label="Done with",
        error_messages={"invalid_choice": NOT_ON_PAGE["invalid_choice"], "invalid_pk_value": NOT_ON_PAGE["invalid_choice"]},
    )

    def __init__(self, lead, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lead = lead
        # The "No answer" button (name no_answer): a Call that got no answer, whatever the radios said.
        self.no_answer = self.is_bound and self.data.get("no_answer") == "1"
        if self.no_answer:
            self.data = self.data.copy()
            self.data["kind"], self.data["result"] = Activity.Kind.CALL, Activity.Result.NO_ANSWER
        self.fields["done"].queryset = lead.follow_ups.filter(done_at=None).select_related("user")
        self.fields["done"].label_from_instance = lambda item: (
            f"{item.what} · {item.due.day} {item.due:%b %Y} · for {item.user.username}"
        )
        self.names = dict(Label.objects.values_list("key", "name"))
        self.fields["move"].choices = [("", "Keep as is"), *self.names.items(), ("clear", NO_LABEL)]
        self.fields["person"].queryset = _active_users()
        holder = lead.assigned_to
        self.fields["person"].initial = holder.pk if holder and holder.is_active else user.pk

    def clean_due(self):
        day = self.cleaned_data["due"]
        return check_day(day) if day else day

    def clean(self):
        data = super().clean()
        move = data.get("move") or ""
        # A move to the label the row already has is no move: it would stamp nothing and only say "moved" for nothing.
        if move and (move == "clear" and not self.lead.status or move == self.lead.status):
            move = ""
        self.move_to = move  # a label key, "clear" for no label, or "" for no move
        self.moved_name = NO_LABEL if move == "clear" else self.names.get(move, "")
        if self.errors:
            return data
        if data.get("due") and not data.get("what"):
            raise forms.ValidationError("Say what the next follow-up is, or empty its day. Nothing was saved.")
        if data.get("what") and not data.get("due"):
            raise forms.ValidationError("Choose a day for the next follow-up, or empty “What to do then”. Nothing was saved.")
        if data.get("due") and not data.get("person"):
            raise forms.ValidationError("Choose who the follow-up is for. Nothing was saved.")
        if data.get("result") and data.get("kind") != Activity.Kind.CALL:
            raise forms.ValidationError("A call result goes only with Call: choose Call, or “No result”. Nothing was saved.")
        filled = ("text", "due", "done", "result", "summary")
        if not (move or any(data.get(name) for name in filled)):
            if data.get("move"):
                raise forms.ValidationError("The row already has that label, and nothing else was filled in. Nothing was saved.")
            raise forms.ValidationError(
                "Write what happened, pick a call result, paste a summary, move the label or plan a follow-up. Nothing was saved."
            )
        return data


class LeadForm(forms.Form):
    """Add a lead by hand, or change one: a box for every column the client type already has (no new columns
    here), its region, its person and its label."""

    region = forms.ChoiceField(error_messages={"required": "Choose a region. Nothing was saved.", **NOT_ON_PAGE})
    assigned = forms.ChoiceField(required=False, label="Given to", error_messages=NOT_ON_PAGE)
    status = forms.ChoiceField(required=False, label="Label", error_messages=NOT_ON_PAGE)

    def __init__(self, client_type, user, *args, lead=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.columns = list(client_type.columns)
        cells = lead.data if lead else {}
        for at, title in enumerate(self.columns):
            value = cells.get(title, "")
            long = len(value) > 60 or "\n" in value
            self.fields[f"c{at}"] = forms.CharField(
                max_length=MAX_CELL, required=False, label=title, initial=value,
                widget=forms.Textarea(attrs={"rows": 3}) if long else forms.TextInput(attrs={"autocomplete": "off"}),
            )
        self.fields["region"].choices = [("", "Choose a region"), *((str(r.pk), r.name) for r in client_type.regions.all())]
        people = [(str(p.pk), p.username) for p in _active_users()]
        holder = lead.assigned_to if lead else None
        if holder and not holder.is_active:  # a switched-off holder stays a choice, so saving keeps the row with them
            people.append((str(holder.pk), f"{holder.username} (switched off)"))
        self.fields["assigned"].choices = [("", "Nobody"), *people]
        self.fields["status"].choices = [("", NO_LABEL), *Label.objects.values_list("key", "name")]
        if lead:
            self.fields["region"].initial = str(lead.region_id or "")
            self.fields["assigned"].initial = str(lead.assigned_to_id or "")
            self.fields["status"].initial = lead.status
            for field in self.fields.values():  # each box's value from when the page opened comes back hidden
                field.show_hidden_initial = True  # ("initial-..."), so a save writes only what was changed there
        elif services.is_divided(client_type):  # given to me by default only where rows are given out already:
            self.fields["assigned"].initial = str(user.pk)  # one row given to me would divide a list nobody divided

    def cells(self):
        """(column title, its box) for the template."""
        return [(title, self[f"c{at}"]) for at, title in enumerate(self.columns)]

    def clean(self):
        data = super().clean()
        values = [data.get(f"c{at}") or "" for at in range(len(self.columns))]
        if not any(values) and not any(f"c{at}" in self.errors for at in range(len(self.columns))):
            raise forms.ValidationError("Fill in at least one box. Nothing was saved.")
        self.data_cells = {title: value for title, value in zip(self.columns, values) if value}
        return data


def search_text(cells):
    """What the search box looks through, like the importer writes it: every cell, lowercased."""
    return "\n".join(cells.values()).lower()
