"""Server-side validation for every input (check 16). Choices are rebuilt per client type, so IDs from
another section or made-up values are rejected, not trusted."""

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Q

from .models import ClientType, Label, Sheet

KEEP = ("", "Keep as is")


def _labels():
    """(key, name) of every label, for the label boxes. A key not listed is refused by the form."""
    return list(Label.objects.values_list("key", "name"))


SCOPES = [("selected", "Ticked rows"), ("all", "All rows in this filter")]
TABS = [("all", "All"), ("unlabeled", "Unlabeled"), ("labeled", "Labeled")]
MAX_NUMBER = 2_000_000_000  # fits the database integer


def _active_users():
    return get_user_model().objects.filter(is_active=True).order_by("username")


class ClientTypeForm(forms.ModelForm):
    # The owner's rule (2026-12-01): a client type is never made without a region. Its first region comes with it.
    region = forms.CharField(
        max_length=80,
        error_messages={"required": "Type a region for the new client type, e.g. Kent. Nothing was added."},
        widget=forms.TextInput(attrs={
            "placeholder": "Its region, e.g. Kent", "aria-label": "Region of the new client type", "list": "region-names",
        }),
    )

    class Meta:
        model = ClientType
        fields = ["name"]
        widgets = {"name": forms.TextInput(attrs={
            "placeholder": "New client type, e.g. Solar panel clients", "aria-label": "Name of the new client type",
        })}


class RegionForm(forms.Form):
    name = forms.CharField(max_length=80)


class DeleteListForm(forms.Form):
    """Delete a whole client type, or one of its regions with that region's rows (views_home.type_delete).
    The name of the client type must be typed again, so a slip of the mouse deletes nothing. The choices are this
    client type's own regions, rebuilt on the server: a region of another client type is not a valid choice."""

    what = forms.ChoiceField(error_messages={
        "required": "Choose what to delete. Nothing was deleted.",
        "invalid_choice": "That is not a choice on this page. Nothing was deleted. Press Sync and try again.",
    })
    name = forms.CharField(max_length=80, widget=forms.TextInput(attrs={"autocomplete": "off"}))

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.client_type = client_type
        regions = list(client_type.regions.annotate(total=Count("leads")))
        only = len(regions) == 1  # a client type keeps one region (owner's rule): its rows go, the region stays

        def region_choice(region):
            if only:
                return f"Rows of {region.name}: {region.total:,} (the only region stays)"
            return f"Region {region.name}: {region.total:,} rows"

        self.fields["what"].choices = [
            ("", "Choose what to delete"),
            ("all", f"Whole client type: {client_type.leads.count():,} rows"),
            *[(str(region.pk), region_choice(region)) for region in regions],
        ]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if name.casefold() != self.client_type.name.casefold():  # capitals and extra spaces do not matter
            raise forms.ValidationError(f"That is not the name “{self.client_type.name}”. Nothing was deleted.")
        return name


class ImportForm(forms.Form):
    file = forms.FileField(widget=forms.FileInput(attrs={"accept": ".csv,.xlsx"}))  # a hint for the chooser only
    region = forms.ModelChoiceField(queryset=None, required=False, empty_label="Choose a region")
    # A region can be made right here: pressing "Add region" first reloads the page, and a browser empties
    # the chosen file on every reload.
    new_region = forms.CharField(max_length=80, required=False)

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].queryset = client_type.regions.all()
        # Optional: right after the file came in, divide its region's unlabeled rows between the ticked people.
        self.people = list(_active_users())
        for person in self.people:
            self.fields[f"then_{person.pk}"] = forms.BooleanField(required=False)

    def ticks(self):
        """(person, tick box) for the template."""
        return [(p, self[f"then_{p.pk}"]) for p in self.people]

    def clean(self):
        # The owner's rule (2026-12-01): every imported row has a region, so a file comes in only with one.
        data = super().clean()
        if not data.get("region") and not data.get("new_region") and "region" not in self.errors:
            raise forms.ValidationError("Choose a region for the rows in this file, or type a new one. Nothing was imported.")
        self.divide_between = [p for p in self.people if data.get(f"then_{p.pk}")]
        return data

    def clean_file(self):
        return _not_too_big(self.cleaned_data["file"])


def _not_too_big(upload):
    if upload.size > settings.IMPORT_MAX_BYTES:
        raise forms.ValidationError("This file is too large. Split it into smaller files.")
    return upload


class NamedImportForm(forms.Form):
    """The import box of the home page (views_home.import_named): the client type and the region are typed by name.
    A name already in use, whatever its capitals and spaces, adds the file to that client type or that region; a new
    name makes it. Every import is one more sheet of its region: "Data 1", "Data 2", ..."""

    name = forms.CharField(
        max_length=80,
        error_messages={"required": "Type the client type. Nothing was imported."},
        widget=forms.TextInput(attrs={
            "placeholder": "Client type, e.g. Solar panel clients", "list": "type-names", "autocomplete": "off",
        }),
    )
    region = forms.CharField(
        max_length=80,
        error_messages={"required": "Type the region. Nothing was imported."},
        widget=forms.TextInput(attrs={"placeholder": "Region, e.g. Kent", "list": "region-names", "autocomplete": "off"}),
    )
    file = forms.FileField(
        widget=forms.FileInput(attrs={"accept": ".csv,.xlsx"}),
        error_messages={"required": "Choose a CSV or Excel file. Nothing was imported."},
    )

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean_file(self):
        return _not_too_big(self.cleaned_data["file"])


class GiveForm(forms.Form):
    """The ways to give rows to people. There is one set of boxes per active person and one person box per region;
    which boxes count depends on the mode. clean() turns them into self.plan: the ticked people for "split"
    (services.divide, which ignores pool; self.region narrows it to one region), the filled boxes for the others
    (services.give). Regions and people are this client type's and the active accounts: nothing else is a choice."""

    mode = forms.ChoiceField(choices=[(m, m) for m in ("split", "count", "range", "region")])
    pool = forms.ChoiceField(choices=[("free", "free"), ("all", "all")], required=False)
    start = forms.ChoiceField(choices=[("top", "top"), ("bottom", "bottom")], required=False)
    # "split" only; empty = every region. Its own id: the filter bar and the import box have a "region" box too.
    region = forms.ChoiceField(required=False, widget=forms.Select(attrs={"id": "divide_region"}))
    # Where to go afterwards. A fixed word, never an address, so it cannot send anyone off this site (X03).
    back = forms.ChoiceField(choices=[("leads", "leads")], required=False)

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.people = list(_active_users())
        for person in self.people:
            self.fields[f"pick_{person.pk}"] = forms.BooleanField(required=False)
            for name in ("count", "from", "to"):
                self.fields[f"{name}_{person.pk}"] = forms.IntegerField(
                    required=False, min_value=1, max_value=MAX_NUMBER
                )
        self.regions = list(
            client_type.regions.annotate(  # unlabeled: outside locked files, what a divide of that region shares
                total=Count("leads"),
                unlabeled=Count("leads", filter=Q(leads__status="") & (Q(leads__sheet=None) | Q(leads__sheet__locked_at=None))),
            )
        )
        self.fields["region"].choices = [("", "Every region")] + [
            (str(r.pk), f"{r.name} ({r.unlabeled} unlabeled)") for r in self.regions
        ]
        names = [("", "Nobody: leave as it is")] + [(str(p.pk), p.username) for p in self.people]
        for region in self.regions:
            self.fields[f"whole_{region.pk}"] = forms.ChoiceField(choices=names, required=False)

    def boxes(self):
        """(person, tick box, how-many box, from box, to box) for the template."""
        return [
            (p, self[f"pick_{p.pk}"], self[f"count_{p.pk}"], self[f"from_{p.pk}"], self[f"to_{p.pk}"])
            for p in self.people
        ]

    def region_boxes(self):
        """(region with its total, person box) for the "whole regions" card."""
        return [(r, self[f"whole_{r.pk}"]) for r in self.regions]

    def clean(self):
        data = super().clean()

        def box(name, person):
            return data.get(f"{name}_{person.pk}")

        regions = {str(r.pk): r for r in self.regions}
        self.region = regions.get(data.get("region") or "")
        if data.get("mode") == "split":
            plan = [p for p in self.people if box("pick", p)]
            missing = "Tick at least one person."
        elif data.get("mode") == "count":
            plan = [(p, box("count", p)) for p in self.people if box("count", p)]
            missing = "Type how many rows for at least one person."
        elif data.get("mode") == "region":
            people = {str(p.pk): p for p in self.people}
            plan = [(people[data[f"whole_{r.pk}"]], r) for r in self.regions if data.get(f"whole_{r.pk}")]
            missing = "Choose a person for at least one region."
        else:
            if any(bool(box("from", p)) != bool(box("to", p)) for p in self.people):
                raise forms.ValidationError("A person needs both a “From” and a “To” number. Nothing was given.")
            plan = [(p, box("from", p), box("to", p)) for p in self.people if box("from", p)]
            missing = "Type a From and a To number for at least one person."
            if any(first > last for _, first, last in plan):
                raise forms.ValidationError("“From” must not be bigger than “To”. Nothing was given.")
            spans = sorted((first, last) for _, first, last in plan)
            if any(last >= following for (_, last), (following, _) in zip(spans, spans[1:])):
                raise forms.ValidationError("Two people have overlapping row numbers. Nothing was given.")
        if not plan:
            raise forms.ValidationError(missing)
        self.plan = plan
        return data


class FilterForm(forms.Form):
    """The GET filters above the lead table. Invalid values are dropped and reported, never used."""

    tab = forms.ChoiceField(choices=TABS, required=False)
    status = forms.ChoiceField(required=False, label="Label")
    region = forms.ChoiceField(required=False)
    assigned = forms.ChoiceField(required=False, label="Given to")
    n_from = forms.IntegerField(min_value=1, max_value=MAX_NUMBER, required=False, label="No. from")
    n_to = forms.IntegerField(min_value=1, max_value=MAX_NUMBER, required=False, label="to")
    q = forms.CharField(max_length=100, required=False, label="Search")
    c = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple, label="Columns")
    sheet = forms.ChoiceField(required=False, label="Data")  # one imported file: the sheet tabs under the table

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        regions = [(str(r.pk), r.name) for r in client_type.regions.all()]
        sheets = list(Sheet.objects.filter(region__client_type=client_type).select_related("region"))
        self.fields["sheet"].choices = [("", "All data"), *((str(s.pk), f"{s.region.name} · {s}") for s in sheets)]
        self.sheet_regions = {str(s.pk): str(s.region_id) for s in sheets}
        # A file chosen with no region box at all (an address from before the region tabs): its region counts as
        # chosen, so the Region box shows it and the next filter change, which sends that box, keeps the file.
        if self.is_bound and "region" not in self.data and self.data.get("sheet") in self.sheet_regions:
            self.data = self.data.copy()
            self.data["region"] = self.sheet_regions[self.data["sheet"]]
        # A switched-off person who still holds rows here stays in this list (and only in this one), so their
        # rows can be found and moved on. BulkForm and GiveForm stay active-only: nothing new can go to them.
        holding = client_type.leads.exclude(assigned_to=None).values("assigned_to")
        people = get_user_model().objects.filter(Q(is_active=True) | Q(pk__in=holding)).order_by("username")
        users = [(str(u.pk), u.username if u.is_active else f"{u.username} (switched off)") for u in people]
        self.fields["status"].choices = [("", "Any label"), *_labels()]
        self.fields["region"].choices = [("", "Any region"), ("none", "No region"), *regions]
        self.fields["assigned"].choices = [("", "Everyone"), ("me", "Mine"), ("none", "Nobody yet"), *users]
        self.fields["c"].choices = [(str(i), title) for i, title in enumerate(client_type.columns)]

    def clean(self):
        data = super().clean()
        # The Region box changed while a file of another region was open (its hidden box came along): the region wins,
        # "Any region" too. A file chosen with no region box at all keeps its own region.
        region = data.get("region") or ""
        if data.get("sheet") and "region" in self.data and self.sheet_regions.get(data["sheet"]) != region:
            data["sheet"] = ""
        # A label chosen on the Unlabeled tab: that label's rows are labeled ones, and its tab is the one shown as on.
        if data.get("status") and data.get("tab") == "unlabeled":
            data["tab"] = "labeled"
        return data

    def apply(self, leads, user, tab=True, status=True, sheet=True, region=True):
        """Narrow a Lead queryset by the valid filters. Call is_valid() first. tab=False / status=False / sheet=False /
        region=False leave that filter out, for the counts on the tabs above and under the table (leads/tabs.py)."""
        d = self.cleaned_data
        if sheet and d.get("sheet"):
            leads = leads.filter(sheet=int(d["sheet"]))
        if tab and d.get("tab") == "unlabeled":
            leads = leads.filter(status="")
        elif tab and d.get("tab") == "labeled":
            leads = leads.exclude(status="")
        if status and d.get("status"):
            leads = leads.filter(status=d["status"])
        if region and d.get("region"):
            leads = leads.filter(region=None if d["region"] == "none" else int(d["region"]))
        if d.get("assigned") == "me":
            leads = leads.filter(assigned_to=user)
        elif d.get("assigned"):
            leads = leads.filter(assigned_to=None if d["assigned"] == "none" else int(d["assigned"]))
        if d.get("n_from"):
            leads = leads.filter(number__gte=d["n_from"])
        if d.get("n_to"):
            leads = leads.filter(number__lte=d["n_to"])
        if d.get("q"):
            leads = leads.filter(search__contains=d["q"].lower())
        return leads


class BulkForm(forms.Form):
    """Change many leads at once: the ticked rows, or every row in the current filter."""

    scope = forms.ChoiceField(choices=SCOPES)
    status = forms.ChoiceField(required=False, label="Label")
    region = forms.ChoiceField(required=False)
    assign = forms.ChoiceField(required=False, label="Give to")
    confirm_delete = forms.CharField(required=False, max_length=10, label="To delete them instead, type DELETE")

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        regions = [(str(r.pk), r.name) for r in client_type.regions.all()]
        users = [(str(u.pk), u.username) for u in _active_users()]
        self.fields["status"].choices = [KEEP, *_labels(), ("clear", "Remove label")]
        # No "Remove region": every row keeps a region (owner's rule, 2026-12-01). A choice not listed is refused.
        self.fields["region"].choices = [KEEP, *regions]
        self.fields["assign"].choices = [KEEP, *users, ("clear", "Nobody")]

    def clean_confirm_delete(self):
        value = self.cleaned_data["confirm_delete"]
        if value and value != "DELETE":
            raise forms.ValidationError("To delete, type DELETE in capitals. Nothing was changed.")
        return value


# Words the pages already use around the label boxes; a label with one of these names would read like them.
TAKEN = {"no label", "any label", "remove label", "keep as is", "all", "all labeled", "labeled", "unlabeled"}


class ColourSwatches(forms.RadioSelect):
    option_template_name = "leads/colour_option.html"  # each choice is a round swatch of its colour


class LabelForm(forms.ModelForm):
    """A label's name and colour: Settings → Labels (leads/labels.py), and "+ Label" on the lead table."""

    class Meta:
        model = Label
        fields = ["name", "colour"]
        widgets = {"colour": ColourSwatches}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs["autocomplete"] = "off"
        self.fields["name"].error_messages["required"] = "Type a name for the label."
        if not self.instance.pk:
            self.fields["name"].widget.attrs["placeholder"] = "e.g. Follow up"

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())  # extra spaces do not make a second label
        if name.lower() in TAKEN:
            raise forms.ValidationError(f"“{name}” is already a word on the lead pages. Choose another name.")
        return name


class CopyForm(forms.Form):
    """Copy or download: which rows, and whether to add the title row and the LeadWeb columns."""

    scope = forms.ChoiceField(choices=SCOPES)
    titles = forms.BooleanField(required=False)
    extras = forms.BooleanField(required=False)
    # Column numbers ticked in the copy box. None ticked: the columns shown in the table.
    take = forms.MultipleChoiceField(required=False, label="Columns to take")

    def __init__(self, client_type, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["take"].choices = [(str(i), title) for i, title in enumerate(client_type.columns)]
