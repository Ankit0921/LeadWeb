"""The clocks in the top bar: Nepal, then Australia, United States, United Kingdom.

Nepal is fixed on Kathmandu (one time zone, and the time of every date in LeadWeb). Every signed-in person
sees them on every page. A click on a clock opens a list of cities; the choice is
saved with that person's account (ClockChoice) and follows them to any device. The server works out the
time when the page is built, so the clocks are right with scripts off; app.js only keeps them moving.
The flags are our own picture files (static/leads/flags), because Windows shows no flag emoji.
"""

import zoneinfo

from django import forms
from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from leadweb.security import rate_limit

from .models import ClockChoice

# country code (also the ClockChoice field and the flag file name) -> country name, {city: time zone}.
# The first city of each list is the one shown until a person picks another.
PLACES = {
    "au": ("Australia", {
        "Sydney": "Australia/Sydney",
        "Melbourne": "Australia/Melbourne",
        "Brisbane": "Australia/Brisbane",
        "Canberra": "Australia/Sydney",
        "Adelaide": "Australia/Adelaide",
        "Darwin": "Australia/Darwin",
        "Perth": "Australia/Perth",
        "Hobart": "Australia/Hobart",
    }),
    "us": ("United States", {
        "New York": "America/New_York",
        "Washington DC": "America/New_York",
        "Boston": "America/New_York",
        "Atlanta": "America/New_York",
        "Miami": "America/New_York",
        "Chicago": "America/Chicago",
        "Dallas": "America/Chicago",
        "Houston": "America/Chicago",
        "Denver": "America/Denver",
        "Phoenix": "America/Phoenix",
        "Los Angeles": "America/Los_Angeles",
        "San Francisco": "America/Los_Angeles",
        "Seattle": "America/Los_Angeles",
        "Las Vegas": "America/Los_Angeles",
        "Anchorage": "America/Anchorage",
        "Honolulu": "Pacific/Honolulu",
    }),
    "uk": ("United Kingdom", {  # one time zone; the choice only changes the name shown
        "London": "Europe/London",
        "Manchester": "Europe/London",
        "Birmingham": "Europe/London",
        "Leeds": "Europe/London",
        "Glasgow": "Europe/London",
        "Edinburgh": "Europe/London",
        "Cardiff": "Europe/London",
        "Belfast": "Europe/London",
    }),
}


def top_bar(request):
    """Template context for every page: the signed-in person's three clocks (one small query) and the
    width of the left menu."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    choice = ClockChoice.objects.filter(user=user).first()
    now = timezone.now()
    clocks = []
    for code, (country, cities) in PLACES.items():
        city = getattr(choice, code, "")
        if city not in cities:  # nothing picked yet, or a city that is no longer on the list
            city = next(iter(cities))
        local = now.astimezone(zoneinfo.ZoneInfo(cities[city]))
        clocks.append({
            "code": code, "country": country, "city": city, "cities": list(cities),
            "zone": cities[city], "text": f"{local:%H:%M %a}", "flag": f"leads/flags/{code}.svg",
        })
    menu = request.COOKIES.get("menu")
    return {
        "menu": menu if menu in ("small", "big") else "",  # this device's choice for the left menu, set by app.js
        "clocks": clocks,
        "nepal": {"zone": settings.TIME_ZONE, "text": f"{now.astimezone(zoneinfo.ZoneInfo(settings.TIME_ZONE)):%H:%M %a}"},  # TIME_ZONE is Asia/Kathmandu
        "clock_now": int(now.timestamp() * 1000),  # the server's clock, so every laptop shows the same minute
        # where to return after picking a city: this page, when it is one that can simply be opened again
        "clock_back": request.get_full_path() if request.method == "GET" else "/",
    }


class ClockForm(forms.Form):
    country = forms.ChoiceField(choices=[(code, name) for code, (name, _) in PLACES.items()])
    city = forms.CharField(max_length=40)

    def clean(self):
        data = super().clean()
        if data.get("country") and data.get("city") not in PLACES[data["country"]][1]:
            raise forms.ValidationError("That city is not on the list.")
        return data


@require_POST
@rate_limit("clocks", 120, 3600)
def choose(request):
    """Save the city this person wants on one clock, then return to the page they were on."""
    form = ClockForm(request.POST)
    if form.is_valid():
        country, city = form.cleaned_data["country"], form.cleaned_data["city"]
        ClockChoice.objects.update_or_create(user=request.user, defaults={country: city})
    else:
        messages.error(request, "That city is not on the list. The clock was not changed.")
    back = request.POST.get("next", "")
    # Only a path on this site (X03): anything else, such as //other.example or a bare word, ends on the home page.
    on_this_site = url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure())
    return HttpResponseRedirect(back if back.startswith("/") and on_this_site else "/")
