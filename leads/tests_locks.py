"""Locking a client type (leads/locks.py), the label box of a row, the filter of the home page and the "Leads"
group of the left menu."""

import io
from unittest import mock

from django.core.management import CommandError, call_command
from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from . import services
from .locks import refuse_changes_when_locked
from .models import AuditLog, ClientType, Lead, Pin, Region
from .tests import CSV, LOGIN, PASSWORD, Base, Client, User

SECRET = "open sesame"


class LockTests(Base):
    def setUp(self):
        super().setUp()
        self.kent = Region.objects.create(client_type=self.type, name="Kent")
        self.do_import(region=self.kent.pk)
        self.setup = reverse("setup", args=[self.type.pk])
        self.lock_url, self.unlock_url = reverse("lock", args=[self.type.pk]), reverse("unlock", args=[self.type.pk])
        self.ben = Client()
        self.ben.force_login(self.b)

    def lock(self, password=SECRET, again=None, client=None):
        return self.post(self.lock_url, {"password1": password, "password2": password if again is None else again}, client)

    def state(self):
        """Everything a lock must keep still."""
        leads = list(Lead.objects.order_by("pk").values_list("number", "status", "region", "assigned_to", "data"))
        return leads, list(Region.objects.values_list("name", flat=True)), ClientType.objects.get(pk=self.type.pk).columns

    def test_locking_shows_who_and_when_and_unlocking_takes_the_locks_password(self):
        self.assertRedirects(self.lock(), self.setup, fetch_redirect_response=False)
        locked = ClientType.objects.get(pk=self.type.pk)
        self.assertEqual(locked.locked_by, self.a)
        self.assertTrue(locked.lock_password.startswith("argon2$argon2id$"))  # the hash, never the text
        self.assertNotIn(SECRET, locked.lock_password)
        for url in [self.url, self.setup, reverse("home")]:  # ben sees it everywhere, with the name and the time
            self.assertContains(self.get(url, client=self.ben), f"Locked by {'<b>' if url == self.setup else ''}asha")
        table = self.get(self.url, client=self.ben)
        self.assertContains(table, " disabled>", count=2)  # the label box of each of the two rows
        self.assertNotContains(table, 'name="bulk"')
        self.assertNotContains(table, 'name="delete"')
        self.assertContains(table, "Download Excel")  # taking a copy out is still offered
        setup = self.get(self.setup, client=self.ben)
        for gone in ["Import all rows", "Add region", "Divide the unlabeled rows", "Give these row numbers", "Remove</button>"]:
            self.assertNotContains(setup, gone)
        # Unlocking: a wrong password changes nothing and is written down; the right one opens it for everyone.
        self.post(self.unlock_url, {"password": "open sesame "}, client=self.ben)
        self.assertTrue(ClientType.objects.get(pk=self.type.pk).locked_at)
        self.assertContains(self.get(self.setup, client=self.ben), "That is not the password of this lock.")
        self.post(self.unlock_url, {"password": SECRET}, client=self.ben)
        opened = ClientType.objects.get(pk=self.type.pk)
        self.assertEqual((opened.locked_at, opened.locked_by, opened.lock_password), (None, None, ""))
        self.assertContains(self.get(self.setup), "Import all rows")
        said = list(AuditLog.objects.filter(action__startswith="type.").order_by("id").values_list("action", "actor__username"))
        self.assertEqual(said, [("type.lock", "asha"), ("type.unlock.refused", "ben"), ("type.unlock", "ben")])
        self.assertFalse(AuditLog.objects.filter(detail__contains=SECRET).exists())

    def test_nothing_at_all_can_be_changed_while_it_is_locked(self):
        services.change(Lead.objects.filter(pk=self.lead(1).pk), self.a, status="demo", assign=str(self.a.pk))
        self.lock()
        before = self.state()
        pk, one = self.type.pk, self.lead(1).pk
        everyone = {"scope": "all", "qs": ""}
        tries = [
            (self.url, {"quick": f"{one}:closed"}),  # the label box of a row
            (self.url, {"quick_row": one, f"label_{one}": "closed"}),  # the same with scripts off
            (self.url, {**everyone, "bulk": "1", "status": "closed"}),
            (self.url, {**everyone, "bulk": "1", "region": str(self.kent.pk)}),
            (self.url, {**everyone, "bulk": "1", "assign": str(self.b.pk)}),
            (self.url, {**everyone, "confirm_delete": "DELETE", "delete": "1"}),
            (reverse("allocate", args=[pk]), {"mode": "split", f"pick_{self.a.pk}": "on", f"pick_{self.b.pk}": "on"}),
            (reverse("allocate", args=[pk]), {"mode": "range", f"from_{self.b.pk}": 1, f"to_{self.b.pk}": 2}),
            (reverse("region_add", args=[pk]), {"name": "Leeds"}),
            (reverse("region_delete", args=[pk, self.kent.pk]), {}),
        ]
        for person in [self.client, self.ben]:  # the person who locked it is held to it like everyone else
            for url, data in tries:
                self.assertEqual(self.post(url, data, client=person).status_code, 302, url)
            self.assertEqual(self.state(), before)
        self.assertEqual(self.do_import().status_code, 302)  # nothing comes in either
        self.assertEqual(self.state(), before)
        # An upload that was let in a moment before the lock, and only then gets its turn at the database, is refused too.
        from django.core.files.uploadedfile import SimpleUploadedFile

        from . import importer
        with self.assertRaisesMessage(importer.BadFile, "locked while the file was on its way"):
            importer.run(SimpleUploadedFile("late.csv", CSV), self.type)
        self.assertEqual(self.state(), before)
        refused = self.get(self.url, {"assigned": ""})
        self.assertContains(refused, "Nothing was changed. Unlock it first, on the set-up page.")
        self.assertFalse(AuditLog.objects.filter(action__in=["leads.change", "leads.delete", "leads.give", "region.add"]).exists())
        # Looking and taking a copy out still work.
        self.assertEqual(self.post(reverse("copy", args=[pk]), everyone).status_code, 200)
        self.assertEqual(self.post(reverse("download", args=[pk]), everyone).status_code, 200)
        self.assertEqual(self.post(reverse("excel", args=[pk]), {"full": "1"}).status_code, 200)
        # Another client type is not touched by this lock.
        other = ClientType.objects.create(name="Wind")
        self.post(reverse("region_add", args=[other.pk]), {"name": "Leeds"})
        self.assertTrue(other.regions.filter(name="Leeds").exists())

    def test_a_lock_needs_its_password_twice_and_cannot_be_put_on_twice(self):
        for password, again in [("one", "two"), ("", ""), ("x" * 129, "x" * 129)]:
            self.lock(password, again)
            self.assertIsNone(ClientType.objects.get(pk=self.type.pk).locked_at, password[:5])
        self.assertContains(self.get(self.setup), "The two passwords are not the same. Nothing was locked.")
        self.lock()
        self.lock("bens own", client=self.ben)  # ben cannot swap the lock for his own
        self.assertContains(self.get(self.setup, client=self.ben), "It cannot be locked a second time.")
        self.post(self.unlock_url, {"password": "bens own"}, client=self.ben)
        self.assertEqual(ClientType.objects.get(pk=self.type.pk).locked_by, self.a)
        self.post(self.unlock_url, {"password": SECRET})
        self.post(self.unlock_url, {"password": SECRET})  # unlocking an open list says so and does nothing
        self.assertContains(self.get(self.setup), "This list is not locked.")

    def test_only_signed_in_people_only_by_button_and_guesses_are_limited(self):
        for url in [self.lock_url, self.unlock_url]:
            self.assertEqual(self.get(url).status_code, 405)
            stranger = self.post(url, {"password": SECRET, "password1": SECRET, "password2": SECRET}, client=Client())
            self.assertRedirects(stranger, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertIsNone(ClientType.objects.get(pk=self.type.pk).locked_at)
        self.assertEqual(self.post(reverse("lock", args=[self.type.pk + 99]), {"password1": "a", "password2": "a"}).status_code, 404)
        self.lock()
        for guess in range(10):
            self.post(self.unlock_url, {"password": f"guess {guess}"}, client=self.ben)
        self.assertEqual(self.post(self.unlock_url, {"password": SECRET}, client=self.ben).status_code, 429)
        self.assertTrue(ClientType.objects.get(pk=self.type.pk).locked_at)  # even the right one must now wait
        self.assertEqual(AuditLog.objects.filter(action="type.unlock.refused", actor=self.b).count(), 10)

    def test_the_lock_is_looked_at_in_the_same_transaction_as_the_change(self):
        """A change that had to wait its turn at the database must see a lock that was put on while it waited.
        So the look at the lock and the view run in one transaction, which takes the write lock first. The real
        order of events was tried with two connections on a scratch database; this test holds the
        mechanism in place: a POST reaches the view one transaction deeper than the caller, a GET does not."""
        depth = {}

        @refuse_changes_when_locked
        def view(request, pk):
            depth[request.method] = len(connection.savepoint_ids)
            return HttpResponse()

        outside = len(connection.savepoint_ids)
        view(RequestFactory().post("/"), self.type.pk)
        view(RequestFactory().get("/"), self.type.pk)
        self.assertEqual(depth, {"POST": outside + 1, "GET": outside})

    def test_wrong_tries_are_counted_per_list_so_new_accounts_bring_no_new_tries(self):
        self.lock()
        guessers = [self.ben]
        for name in ["ben2", "ben3"]:  # every account can add accounts: each would bring ten fresh tries
            self.post(reverse("users"), {"username": name, "password1": PASSWORD, "password2": PASSWORD}, client=self.ben)
            guessers.append(Client())
            guessers[-1].force_login(User.objects.get(username=name))
        answers = [self.post(self.unlock_url, {"password": f"guess {n}"}, client=who).status_code for who in guessers for n in range(10)]
        self.assertEqual(answers.count(302), 30)  # none of the three accounts ran into its own limit of ten
        self.assertEqual(AuditLog.objects.filter(action="type.unlock.refused").count(), 20)  # the list took twenty
        self.post(self.unlock_url, {"password": SECRET})  # now even the right password, from the one who locked it
        self.assertTrue(ClientType.objects.get(pk=self.type.pk).locked_at)
        self.assertContains(self.get(self.setup), "Too many wrong passwords were tried on this lock in the last hour.")
        with mock.patch("leads.locks.time.time", return_value=__import__("time").time() + 3600):
            self.post(self.unlock_url, {"password": SECRET})  # the next hour
        self.assertIsNone(ClientType.objects.get(pk=self.type.pk).locked_at)

    def test_the_host_can_remove_a_lock_whose_password_is_forgotten(self):
        said = io.StringIO()
        call_command("removelock", stdout=said)
        self.assertIn("No client type is locked.", said.getvalue())
        self.lock()
        before = self.state()
        call_command("removelock", stdout=said)
        self.assertIn('"Solar": locked by asha on ', said.getvalue())
        with self.assertRaises(CommandError):
            call_command("removelock", "No such list", stdout=said)
        call_command("removelock", "Solar", stdout=said)
        self.assertIsNone(ClientType.objects.get(pk=self.type.pk).locked_at)
        self.assertEqual(self.state(), before)  # rows untouched
        self.assertTrue(AuditLog.objects.filter(action="type.lock.removed", actor=None).exists())


class LabelBoxTests(Base):
    def test_each_row_has_one_label_box_and_it_saves_with_or_without_scripts(self):
        self.do_import()
        one, two = self.lead(1).pk, self.lead(2).pk
        self.post(self.url, {"quick": f"{one}:demo"})  # what the script sends when a label is chosen
        page = self.get(self.url)
        self.assertContains(page, f'<select name="label_{one}" data-label="{one}" class="pill lab c-blue"')
        self.assertContains(page, '<option value="demo" selected>Demo</option>', count=1)
        self.assertContains(page, f'<select name="label_{two}" data-label="{two}" class="pill"')
        self.assertContains(page, '<option value="clear" selected>No label</option>', count=1)  # row two has none
        self.assertNotContains(page, 'name="quick" value=')  # the four buttons per row are gone
        self.assertContains(page, f'<noscript><button name="quick_row" value="{two}"')
        # Scripts off: the Set button beside the box sends the row and that row's box, among all the other boxes.
        self.post(self.url, {"quick_row": two, f"label_{one}": "demo", f"label_{two}": "closed"})
        self.assertEqual((self.lead(1).status, self.lead(2).status), ("demo", "closed"))
        self.assertEqual(self.lead(2).status_changed_by, self.a)
        self.post(self.url, {"quick_row": two, f"label_{two}": "clear"})
        self.assertEqual(self.lead(2).status, "")
        for junk in [{"quick_row": two, f"label_{two}": "won"}, {"quick_row": two}, {"quick_row": "x", "label_x": "closed"}]:
            self.assertEqual(self.post(self.url, junk).status_code, 400)
        self.assertEqual((self.lead(1).status, self.lead(2).status), ("demo", ""))


class HomeRegionTests(Base):
    def test_cards_say_their_regions_and_the_filter_keeps_the_client_types_that_have_one(self):
        self.do_import(CSV + b"Cara,York,3,\n")  # Solar: 3 leads
        kent = Region.objects.create(client_type=self.type, name="Kent")
        Region.objects.create(client_type=self.type, name="Leeds & York")
        services.change(Lead.objects.filter(number__in=[1, 2]), self.a, region=str(kent.pk), assign=str(self.a.pk))
        services.change(Lead.objects.filter(number=3), self.a, assign=str(self.a.pk))  # hers too, but not in Kent
        services.change(Lead.objects.filter(number=1), self.a, status="closed")
        wind = ClientType.objects.create(name="Wind")
        wind_kent = Region.objects.create(client_type=wind, name="Kent")
        Lead.objects.create(client_type=wind, number=1, data={}, search="", region=wind_kent)
        ClientType.objects.create(name="Other")
        home = reverse("home")

        everything = self.get(home)
        for name in ["Solar", "Wind", "Other"]:
            self.assertContains(everything, f">{name}</a></h2>")
        self.assertContains(everything, '<option value="Kent">Kent</option>')  # the region box above the cards
        self.assertContains(everything, '<option value="Leeds &amp; York">Leeds &amp; York</option>')
        self.assertContains(everything, f'?region={kent.pk}&amp;assigned=" title="Open the Kent rows of Solar">Kent <span>2</span>')
        self.assertContains(everything, "No region yet")  # the card of "Other"
        self.assertContains(everything, '<p class="big">3 <small>leads</small></p>')

        in_kent = self.get(home, {"region": "Kent"})
        self.assertContains(in_kent, "with the region Kent")
        self.assertNotContains(in_kent, ">Other</a></h2>")
        self.assertContains(in_kent, '<p class="big">2 <small>leads in Kent</small></p>')  # Solar: its Kent rows only
        self.assertContains(in_kent, '<p class="big">1 <small>leads in Kent</small></p>')  # Wind
        self.assertContains(in_kent, f'?tab=unlabeled&amp;assigned=&amp;region={kent.pk}">Unlabeled <span>1</span>')
        self.assertContains(in_kent, f'?assigned=me&amp;region={kent.pk}">Mine <span>2</span>')  # of her three rows
        self.assertContains(everything, "Mine <span>3</span>")
        self.assertContains(in_kent, f'/types/{wind.pk}/?region={wind_kent.pk}&amp;assigned=">Wind</a>')
        opened = self.get(self.url, {"region": kent.pk, "assigned": ""})  # where the card's link leads
        self.assertContains(opened, "Page 1 of 1 · 2 rows")

        for junk in ["Nowhere", "<script>", ""]:  # a name that is not a region changes nothing
            page = self.get(home, {"region": junk})
            self.assertContains(page, ">Other</a></h2>")
            self.assertNotContains(page, "<script>")

    def test_name_box_and_region_box_filter_the_cards(self):
        wind = ClientType.objects.create(name="Wind")
        ClientType.objects.create(name="Other")
        Region.objects.create(client_type=self.type, name="Kent")
        Region.objects.create(client_type=wind, name="Kent")
        home = reverse("home")

        for typed in ["sol", "SOL", "  ol "]:  # part of the name, any capitals, spaces around it
            page = self.get(home, {"q": typed})
            self.assertContains(page, ">Solar</a></h2>")
            self.assertNotContains(page, ">Wind</a></h2>")
            self.assertContains(page, f"named like “{typed.strip()}”")
        both = self.get(home, {"q": "i", "region": "Kent"})  # "Wind" has an i and Kent; "Solar" has no i
        self.assertContains(both, ">Wind</a></h2>")
        self.assertNotContains(both, ">Solar</a></h2>")
        self.assertNotContains(both, ">Other</a></h2>")
        self.assertContains(both, '<option value="Kent" selected>Kent</option>')

        for typed in ["nothing like it", "%", "_", "<script>"]:  # % and _ are letters here, not wildcards
            page = self.get(home, {"q": typed})
            self.assertContains(page, "No client type matches this filter.")
            self.assertNotContains(page, "No client types yet")
            self.assertNotContains(page, "<script>")
        long = self.get(home, {"q": "s" * 500})
        self.assertContains(long, f'value="{"s" * 80}"')  # cut to the length of a name, not an error
        self.assertNotContains(long, f"“{'s' * 81}")  # nor in the heading
        self.assertEqual(self.get(home, {"q": "sol"}, Client()).status_code, 302)  # signed out: login first

    def test_a_client_type_comes_only_with_a_region(self):  # owner's rule, 2026-12-01
        home = reverse("home")
        for region in ["", "   "]:  # no region, or only spaces: nothing is made
            page = self.post(home, {"name": "Wind", "region": region})
            self.assertContains(page, "Type a region for the new client type, e.g. Kent. Nothing was added.")
            self.assertFalse(ClientType.objects.filter(name="Wind").exists())
        Region.objects.create(client_type=self.type, name="Kent")
        self.assertContains(self.get(home), '<datalist id="region-names"><option value="Kent"></datalist>')

        response = self.post(home, {"name": "Wind", "region": "  kent "})  # a name in use keeps its spelling
        wind = ClientType.objects.get(name="Wind")
        self.assertRedirects(response, reverse("setup", args=[wind.pk]), fetch_redirect_response=False)
        self.assertEqual(list(wind.regions.values_list("name", flat=True)), ["Kent"])
        self.assertTrue(AuditLog.objects.filter(action="type.add", detail__endswith=f"region {wind.regions.get().pk}").exists())

        before = Region.objects.count()  # a name already taken: refused, and no region is left behind
        self.assertContains(self.post(home, {"name": "Wind", "region": "York"}), "already exists")
        self.assertEqual(Region.objects.count(), before)
        self.assertEqual(self.post(home, {"name": "Hydro", "region": "Kent"}, Client()).status_code, 302)  # signed out
        self.assertFalse(ClientType.objects.filter(name="Hydro").exists())

    def test_the_last_region_of_a_client_type_cannot_be_removed(self):
        kent = Region.objects.create(client_type=self.type, name="Kent")
        york = Region.objects.create(client_type=self.type, name="York")
        setup = reverse("setup", args=[self.type.pk])
        self.assertContains(self.get(setup), "Remove</button>", count=2)
        self.post(reverse("region_delete", args=[self.type.pk, york.pk]))
        self.assertContains(self.get(setup), "Remove</button>", count=0)  # Kent is the last one: no button
        sent_anyway = self.client.post(reverse("region_delete", args=[self.type.pk, kent.pk]), secure=True, follow=True)
        self.assertContains(sent_anyway, "A client type needs at least one region.")
        self.assertEqual(list(self.type.regions.values_list("name", flat=True)), ["Kent"])

    def test_left_menu_lists_every_client_type_with_its_unlabeled_and_labeled_rows(self):
        self.do_import(CSV + b"Cara,York,3,\n")  # Solar: 3 leads
        services.change(Lead.objects.filter(number=1), self.a, status="closed")
        wind = ClientType.objects.create(name="<b>Wind</b>")
        solar = f"/types/{self.type.pk}/"

        page = self.get(reverse("users"))  # any signed-in page
        self.assertContains(page, '<p class="group" id="menu-leads">Leads</p>')
        self.assertContains(page, '<details class="set" open>\n    <summary class="group">Settings</summary>')  # open on its own page
        self.assertContains(self.get(reverse("home")), '<details class="set">\n')  # folded elsewhere
        self.assertContains(page, '<summary title="Solar">Solar</summary>')
        self.assertContains(page, f'<a href="{solar}?tab=all&amp;assigned=">All <b>3</b></a>')
        self.assertContains(page, f'<a href="{solar}?tab=unlabeled&amp;assigned=">Unlabeled <b>2</b></a>')
        self.assertContains(page, '<summary>Labeled <b>1</b></summary>')  # folds open to its labels
        self.assertContains(page, f'<a href="{solar}?tab=labeled&amp;assigned=">All labeled <b>1</b></a>')
        self.assertContains(page, "&lt;b&gt;Wind&lt;/b&gt;</summary>")  # a name is text, never markup
        self.assertContains(page, f'<a href="/types/{wind.pk}/?tab=unlabeled&amp;assigned=">Unlabeled <b>0</b></a>')
        self.assertNotContains(page, "<details name=\"lists\" open>")  # not on a list: every entry is folded

        self.post(reverse("home"), {"name": "Hydro", "region": "Kent"})  # a new client type joins the menu by itself
        self.assertContains(self.get(reverse("users")), '<summary title="Hydro">Hydro</summary>')

        opened = self.get(self.url, {"tab": "labeled", "assigned": ""})  # where a menu link leads
        self.assertContains(opened, "Page 1 of 1 · 1 rows")
        self.assertContains(opened, f'<a href="{solar}?tab=labeled&amp;assigned=" class="on" aria-current="page">')
        self.assertContains(opened, '<details name="lists" open>\n        <summary title="Solar">', count=1)
        self.assertContains(self.get(self.url, {"tab": "unlabeled", "assigned": ""}), "Page 1 of 1 · 2 rows")

    def test_labeled_shows_each_label_with_its_number_or_all_of_them(self):
        self.do_import(CSV + b"Cara,York,3,\n")  # Solar: 3 leads
        services.change(Lead.objects.filter(number=1), self.a, status="closed")
        services.change(Lead.objects.filter(number=2), self.a, status="demo")
        solar = f"/types/{self.type.pk}/"
        dot = '<i class="dot c-{}" aria-hidden="true"></i>'

        menu = self.get(reverse("users"))  # left menu: "Labeled" folds open to All labeled and one line per label
        self.assertContains(menu, '<summary>Labeled <b>2</b></summary>')
        self.assertContains(menu, f'<a href="{solar}?tab=labeled&amp;assigned=">All labeled <b>2</b></a>')
        self.assertContains(menu, f'<a href="{solar}?tab=labeled&amp;status=demo&amp;assigned=">{dot.format("blue")}Demo <b>1</b></a>')
        self.assertContains(menu, f'<a href="{solar}?tab=labeled&amp;status=cancel&amp;assigned=">{dot.format("red")}Cancel <b>0</b></a>')
        self.assertNotContains(menu, '<details class="labels" open>')

        every = self.get(self.url, {"tab": "all", "assigned": ""})  # build 12: one row of tabs, the labels on every tab
        self.assertNotContains(every, 'class="chips"')
        self.assertContains(every, f'{dot.format("green")}Closed <span>1</span></a>')
        labeled = self.get(self.url, {"tab": "labeled", "assigned": ""})
        self.assertContains(labeled, "Page 1 of 1 · 2 rows")
        self.assertContains(labeled, 'class="on" aria-current="page">All labeled <span>2</span></a>')
        self.assertContains(labeled, f'{dot.format("green")}Closed <span>1</span></a>')

        pending = self.get(self.url, {"tab": "labeled", "status": "demo", "assigned": ""})
        self.assertContains(pending, "Page 1 of 1 · 1 rows")
        self.assertContains(pending, f'class="on" aria-current="page">{dot.format("blue")}Demo <span>1</span></a>')
        self.assertContains(pending, f'{dot.format("green")}Closed <span>1</span></a>')  # the other labels keep their numbers
        self.assertContains(pending, "?tab=labeled&amp;assigned=\">All labeled <span>2</span></a>")  # back to every label
        self.assertContains(pending, '<details class="labels" open>', count=1)
        self.assertContains(pending, f'<a href="{solar}?tab=labeled&amp;status=demo&amp;assigned=" class="on" aria-current="page">')

        junk = self.get(self.url, {"tab": "labeled", "status": "<script>", "assigned": ""})  # junk: dropped, never shown
        self.assertContains(junk, "Page 1 of 1 · 2 rows")
        self.assertNotContains(junk, "<script>")
        self.assertEqual(self.get(self.url, {"tab": "labeled", "status": "demo"}, Client()).status_code, 302)


class DeleteListTests(Base):
    """The Delete card of the set-up page (views_home.type_delete): the whole client type, or one region with its
    rows, only with the client type's name typed again."""

    def setUp(self):
        super().setUp()
        self.kent = Region.objects.create(client_type=self.type, name="Kent")
        self.do_import(region=self.kent.pk)  # rows 1 and 2 in Kent
        self.do_import()  # rows 3 and 4 in a new region, UK
        self.delete_url, self.setup = reverse("type_delete", args=[self.type.pk]), reverse("setup", args=[self.type.pk])
        self.give_kent_to_ben = {"mode": "range", f"from_{self.b.pk}": 1, f"to_{self.b.pk}": 2}

    def delete(self, what, name="Solar", client=None, **extra):
        return self.post(self.delete_url, {"what": what, "name": name, **extra}, client)

    def test_the_whole_client_type_goes_only_with_its_name_typed_again(self):
        wind = ClientType.objects.create(name="Wind")
        wind_kent = wind.regions.create(name="Kent")
        self.post(reverse("allocate", args=[self.type.pk]), self.give_kent_to_ben)  # leaves ben a pin
        refused = [("", "Solar"), ("all", ""), ("all", "Sola"), ("all", "Wind"), (str(wind_kent.pk), "Solar"), ("x", "Solar")]
        for what, name in refused:
            self.assertRedirects(self.delete(what, name), self.setup, fetch_redirect_response=False)
        self.assertEqual((Lead.objects.count(), Pin.objects.count(), Region.objects.count()), (4, 1, 3))
        page = self.get(self.setup)
        self.assertContains(page, "That is not the name “Solar”. Nothing was deleted.")
        self.assertContains(page, "That is not a choice on this page. Nothing was deleted.")
        self.assertContains(page, "Whole client type: 4 rows")
        self.assertContains(page, "Region Kent: 2 rows")

        self.assertRedirects(self.delete("all", "  sOLAR "), reverse("home"), fetch_redirect_response=False)
        self.assertFalse(ClientType.objects.filter(pk=self.type.pk).exists())
        self.assertEqual((Lead.objects.count(), Pin.objects.count()), (0, 0))
        self.assertEqual(list(Region.objects.values_list("pk", flat=True)), [wind_kent.pk])  # Wind is untouched
        entry = AuditLog.objects.get(action="type.delete")
        self.assertEqual((entry.actor, entry.detail), (self.a, f"client type {self.type.pk} (Solar): 4 rows"))
        self.assertContains(self.get(reverse("home")), "Deleted the client type “Solar” and its 4 rows.")

    def test_one_region_goes_with_its_rows_and_the_last_region_stays(self):
        self.post(reverse("allocate", args=[self.type.pk]), self.give_kent_to_ben)
        self.assertRedirects(self.delete(str(self.kent.pk), "solar"), self.setup, fetch_redirect_response=False)
        self.assertEqual(list(Lead.objects.values_list("number", flat=True)), [3, 4])
        self.assertEqual(list(self.type.regions.values_list("name", flat=True)), ["UK"])
        self.assertFalse(Pin.objects.exists())  # ben's rows are gone, so is his pin
        page = self.get(self.setup)
        self.assertContains(page, "Deleted the region “Kent” and its 2 rows.")
        self.assertContains(page, "Rows of UK: 2 (the only region stays)")

        uk = self.type.regions.get()
        self.delete(str(uk.pk))
        self.assertEqual((Lead.objects.count(), list(self.type.regions.values_list("pk", flat=True))), (0, [uk.pk]))
        self.assertContains(self.get(self.setup), "Deleted the 2 rows of “UK”. The region stays: it is the only one.")
        said = AuditLog.objects.filter(action__in=["region.delete", "leads.delete"]).order_by("id")
        self.assertEqual(list(said.values_list("action", "detail")), [
            ("region.delete", f"client type {self.type.pk}: region {self.kent.pk} (Kent) and its 2 rows"),
            ("leads.delete", f"client type {self.type.pk}: all 2 rows of region {uk.pk} (UK)"),
        ])

    def test_refused_signed_out_while_locked_or_after_someone_elses_change(self):
        self.assertTrue(self.delete("all", client=Client())["Location"].startswith(LOGIN))  # signed out: to the login page
        self.post(reverse("lock", args=[self.type.pk]), {"password1": SECRET, "password2": SECRET})
        self.assertNotContains(self.get(self.setup), "Delete for good")
        self.delete("all")
        self.delete(str(self.kent.pk))
        self.assertEqual((ClientType.objects.count(), Lead.objects.count()), (1, 4))
        self.post(reverse("unlock", args=[self.type.pk]), {"password": SECRET})

        # A divided list: ben labels one of his Kent rows after asha's page was loaded. Her delete names him.
        self.post(reverse("allocate", args=[self.type.pk]), self.give_kent_to_ben)
        seen = timezone.now().isoformat()
        ben = Client()
        ben.force_login(self.b)
        self.post(self.url, {"quick": f"{self.lead(1).pk}:closed"}, ben)
        self.delete(str(self.kent.pk), seen=seen)
        self.assertEqual(Lead.objects.count(), 4)
        self.assertContains(self.get(self.setup), "Conflict: ben changed row No. 1")
        self.delete(str(self.kent.pk), seen=timezone.now().isoformat())  # after Sync: a fresh page goes through
        self.assertEqual(Lead.objects.count(), 2)
