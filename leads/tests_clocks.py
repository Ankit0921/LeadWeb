"""The three clocks in the top bar (leads/clocks.py): shown to every signed-in person, city chosen per person."""

import datetime
import zoneinfo
from unittest import mock

from defusedxml import ElementTree
from django.contrib.staticfiles import finders
from django.urls import reverse

from .clocks import PLACES
from .models import ClockChoice
from .tests import LOGIN, Base, Client

CLOCKS = reverse("clocks")
NOON = datetime.datetime(2026, 1, 15, 12, 0, tzinfo=datetime.UTC)  # a Thursday; summer in Sydney, winter in London


class ClockTests(Base):
    def page(self, url=None, client=None):
        # Only the clocks see this moment: the name "timezone" is swapped inside leads/clocks.py alone,
        # so sessions and everything else in the request keep the real time.
        with mock.patch("leads.clocks.timezone", now=lambda: NOON):
            return self.get(url or reverse("home"), client=client)

    def test_every_signed_in_page_shows_the_four_clocks(self):
        for name in ["home", "users", "activity", "password"]:
            page = self.page(reverse(name))
            # Nepal first, fixed on Kathmandu (UTC+5:45), with no city list of its own
            self.assertContains(page, '<img src="/static/leads/flags/np.svg?v=', msg_prefix=name)
            self.assertContains(page, '<span>Kathmandu</span> <b data-zone="Asia/Kathmandu">17:45 Thu</b>', msg_prefix=name)
            self.assertNotContains(page, 'name="country" value="np"', msg_prefix=name)
            for flag, city, text in [("au", "Sydney", "23:00 Thu"), ("us", "New York", "07:00 Thu"), ("uk", "London", "12:00 Thu")]:
                self.assertContains(page, f'src="/static/leads/flags/{flag}.svg?v=', msg_prefix=name)
                self.assertContains(page, f'<span>{city}</span> <b data-zone="{PLACES[flag][1][city]}">{text}</b>', msg_prefix=name)
            self.assertContains(page, f'data-now="{int(NOON.timestamp() * 1000)}"')  # what the script counts on from
            self.assertContains(page, "leads/app.js", count=1)  # the script that keeps them moving, loaded once
        self.assertNotContains(self.get(LOGIN, client=Client()), "data-zone")  # nothing before login

    def test_a_person_picks_a_city_and_only_their_own_clock_changes(self):
        back = self.url + "?tab=unlabeled&q=a+b"
        self.assertContains(self.page(back), 'name="next" value="/types/%d/?tab=unlabeled&amp;q=a+b"' % self.type.pk)
        done = self.post(CLOCKS, {"country": "au", "city": "Perth", "next": back})
        self.assertRedirects(done, back, fetch_redirect_response=False)  # back on the page she was on
        self.assertContains(self.page(), '<span>Perth</span> <b data-zone="Australia/Perth">20:00 Thu</b>')
        self.assertContains(self.page(), "<option selected>Perth</option>")
        self.assertContains(self.page(), '<span>New York</span> <b data-zone="America/New_York">07:00 Thu</b>')  # the others stay
        self.post(CLOCKS, {"country": "us", "city": "Honolulu", "next": "/"})
        choice = ClockChoice.objects.get()
        self.assertEqual((choice.user, choice.au, choice.us, choice.uk), (self.a, "Perth", "Honolulu", "London"))
        ben = Client()
        ben.force_login(self.b)
        self.assertContains(self.page(client=ben), '<span>Sydney</span> <b data-zone="Australia/Sydney">23:00 Thu</b>')

    def test_only_cities_on_the_list_and_only_pages_of_this_site(self):
        for data in [
            {"country": "au", "city": "Atlantis"},
            {"country": "au", "city": "London"},  # a real city, but of another country's list
            {"country": "fr", "city": "Paris"},
            {"country": "user", "city": "Sydney"},  # the country names a field of the row: only au, us, uk pass
            {"city": "Perth"},
            {},
        ]:
            self.assertRedirects(self.post(CLOCKS, {**data, "next": "/users/"}), "/users/", fetch_redirect_response=False)
        self.assertFalse(ClockChoice.objects.exists())
        self.assertContains(self.get(reverse("home")), "That city is not on the list")
        elsewhere_or_not_a_path = [
            "https://evil.example/", "//evil.example/", "/\\evil.example", "javascript:alert(1)", "",
            "x", "leads", "logout", "?a=1",  # bare words must not be read as the name of a page (that was an error page)
        ]
        for elsewhere in elsewhere_or_not_a_path:
            done = self.post(CLOCKS, {"country": "uk", "city": "Leeds", "next": elsewhere})
            self.assertRedirects(done, "/", fetch_redirect_response=False)
        self.assertEqual(ClockChoice.objects.get().uk, "Leeds")

    def test_a_city_that_left_the_list_falls_back_to_the_first_one(self):
        ClockChoice.objects.create(user=self.a, au="Atlantis", us="Miami")
        page = self.page()
        self.assertContains(page, '<span>Sydney</span> <b data-zone="Australia/Sydney">23:00 Thu</b>')
        self.assertContains(page, '<span>Miami</span> <b data-zone="America/New_York">07:00 Thu</b>')
        self.assertNotContains(page, "Atlantis")

    def test_menu_width_comes_from_the_cookie_only_when_it_is_one_of_two_words(self):
        for value, body in [("small", '<body class="app menu-small">'), ("big", '<body class="app menu-big">'),
                            ('"><script>alert(1)</script>', '<body class="app">'), ("", '<body class="app">')]:
            self.client.cookies["menu"] = value
            page = self.get(reverse("home"))
            self.assertContains(page, body, msg_prefix=value)
            self.assertNotContains(page, "<script>alert", msg_prefix=value)
        self.assertContains(page, "data-menu hidden")  # the button shows only once the script is there to work it

    def test_signed_out_or_not_a_post_changes_nothing(self):
        self.assertEqual(self.get(CLOCKS).status_code, 405)
        stranger = Client()
        done = self.post(CLOCKS, {"country": "au", "city": "Perth", "next": "/"}, client=stranger)
        self.assertRedirects(done, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertFalse(ClockChoice.objects.exists())

    def test_a_page_built_by_a_button_sends_the_person_home_afterwards(self):
        # The copy page only exists as the answer to a button, so it cannot simply be opened again.
        self.do_import()
        page = self.post(reverse("copy", args=[self.type.pk]), {"scope": "all"})
        self.assertContains(page, 'name="next" value="/"')

    def test_every_city_has_a_real_time_zone_and_every_country_a_flag(self):
        for code, (country, cities) in PLACES.items():
            self.assertTrue(hasattr(ClockChoice, code))
            self.assertEqual(ClockChoice._meta.get_field(code).default, next(iter(cities)))
            for city, zone in cities.items():
                self.assertLessEqual(len(city), 40)
                zoneinfo.ZoneInfo(zone)  # raises if the name is wrong
        for code in [*PLACES, "np"]:
            path = finders.find(f"leads/flags/{code}.svg")
            self.assertTrue(path, code)
            with open(path) as flag:
                text = flag.read()
            self.assertTrue(ElementTree.fromstring(text).tag.endswith("}svg"))
            self.assertNotIn("script", text.lower())  # a picture only
            self.assertNotIn("href", text.lower())  # and it loads nothing from anywhere
