"""Divide on demand: sharing a list's unlabeled rows between the people who work on it.

In owners() strings each letter is the holder of one row, in row order, and "-" is nobody.
"""

import datetime
import re
from html import unescape

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from . import services
from .models import AuditLog, Lead, Pin
from .tests import LOGIN, PASSWORD, Base, User


class DivideBase(Base):
    def setUp(self):
        super().setUp()
        self.c = User.objects.create_user("cara", password=PASSWORD)
        self.do_import(b"Name\n" + b"".join(b"Person %d\n" % i for i in range(1, 11)))  # rows No. 1 to 10
        self.ben = Client()
        self.ben.force_login(self.b)
        self.allocate = reverse("allocate", args=[self.type.pk])
        self.setup_url = reverse("setup", args=[self.type.pk])

    def divide(self, *people, client=None, **extra):
        ticks = {f"pick_{person.pk}": "on" for person in people}
        return self.post(self.allocate, {"mode": "split", **ticks, **extra}, client=client)

    def owners(self):
        names = Lead.objects.filter(client_type=self.type).values_list("assigned_to__username", flat=True)
        return "".join((name or "-")[0] for name in names)

    def label(self, number, status="closed", client=None, **extra):
        return self.post(self.url, {"quick": f"{self.lead(number).pk}:{status}", **extra}, client=client)

    def everyone(self, client=None):
        """The lead table with "Given to: Everyone", which never redirects to "Mine"."""
        return self.get(self.url, {"assigned": ""}, client=client)

    def seen(self, page):
        """The moment a page was loaded, as its forms would send it back."""
        return unescape(re.findall(r'name="seen" value="([^"]*)"', page.content.decode())[0])

    def press(self, page, client=None):
        """Send exactly what the one-press Divide button on this lead table page holds."""
        form = re.search(rf'<form method="post" action="{self.allocate}">(.*?)</form>', page.content.decode(), re.S)
        fields = re.findall(r'name="([^"]+)" value="([^"]*)"', form.group(1))
        return self.post(self.allocate, {name: unescape(value) for name, value in fields}, client=client)

    def team(self, page):
        """The status line above the lead table with its one-press button, or "" when there is none."""
        found = re.search(r'<div class="team">(.*?)</div>', page.content.decode(), re.S)
        return found.group(1) if found else ""

    def said(self, page):
        """The messages a page showed, as plain text."""
        return " ".join(str(message) for message in page.context["messages"])


class DivideRowsTests(DivideBase):
    """Who ends up with which rows."""

    def test_ten_free_rows_between_two_people(self):
        response = self.divide(self.a, self.b)
        self.assertRedirects(response, self.setup_url, fetch_redirect_response=False)
        self.assertEqual(self.owners(), "aaaaabbbbb")
        ids = [self.a.pk, self.b.pk]
        self.assertEqual(
            AuditLog.objects.get(action="leads.divide").detail,
            f"client type {self.type.pk}: between users {ids}; adopted 0, freed 0, moved 10 rows",
        )
        self.assertEqual(AuditLog.objects.filter(action="leads.give").count(), 2)  # one per pin, as before
        self.assertIn(
            "Divided. Unlabeled rows now: asha 5, ben 5. Each person's list opens on their own rows.",
            self.said(self.get(self.setup_url)),
        )

    def test_someone_joins_then_someone_stops_and_rows_that_stay_are_not_touched(self):
        self.divide(self.a, self.b)
        before = dict(Lead.objects.values_list("number", "changed_at"))
        self.divide(self.a, self.b, self.c)  # shares 4, 3, 3: asha gives up row 5, ben his two highest
        self.assertEqual(self.owners(), "aaaacbbbcc")
        after = dict(Lead.objects.values_list("number", "changed_at"))
        self.assertEqual([number for number in before if after[number] == before[number]], [1, 2, 3, 4, 6, 7, 8])
        self.divide(self.a, self.c)  # ben is unticked: his unlabeled rows go to the others
        self.assertEqual(self.owners(), "aaaacacccc")

    def test_labeled_rows_never_move(self):
        self.divide(self.a, self.b)
        self.label(1)
        self.label(6, client=self.ben)
        self.label(7, client=self.ben)
        labeled = list(Lead.objects.exclude(status="").values_list("number", "assigned_to", "changed_at"))
        self.divide(self.a, self.c)  # ben stops: only his unlabeled rows 8, 9 and 10 change hands
        self.assertEqual(self.owners(), "aaaaabbccc")
        still = list(Lead.objects.exclude(status="").values_list("number", "assigned_to", "changed_at"))
        self.assertEqual(still, labeled)

    def test_rows_labeled_before_the_divide_go_to_whoever_labeled_them(self):
        self.label(1, client=self.ben)
        self.label(2, client=self.ben)
        self.divide(self.a, self.b)
        # ben is given rows 1 and 2 and, because he now holds the lowest row, the top block of the other 8.
        self.assertEqual(self.owners(), "bbbbbbaaaa")
        self.assertEqual((self.lead(1).status, self.lead(1).changed_by), ("closed", self.a))  # stamped by the giver
        self.assertIn("adopted 2, freed 0, moved 8 rows", AuditLog.objects.get(action="leads.divide").detail)
        pins = [(pin.user, pin.n_from, pin.n_to, pin.count) for pin in Pin.objects.order_by("n_from")]
        self.assertEqual(pins, [(self.b, 3, 6, 4), (self.a, 7, 10, 4)])  # the two adopted rows leave no pin

    def test_a_labeled_row_of_someone_who_is_not_ticked_stays_with_nobody(self):
        cara = Client()
        cara.force_login(self.c)
        self.label(1, client=cara)
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "-aaaaabbbb")  # not adopted, and not dealt out with the unlabeled rows

    def test_the_same_divide_twice_changes_nothing_the_second_time(self):
        self.divide(self.a, self.b)
        before = list(Lead.objects.values_list("number", "assigned_to", "changed_at"))
        pins = list(Pin.objects.values_list("pk", flat=True))
        self.get(self.setup_url)  # shows the first message, so only the second one is left to read
        self.divide(self.a, self.b)
        self.assertEqual(list(Lead.objects.values_list("number", "assigned_to", "changed_at")), before)
        self.assertEqual(list(Pin.objects.values_list("pk", flat=True)), pins)
        self.assertEqual(AuditLog.objects.filter(action="leads.divide").count(), 1)
        self.assertEqual(
            self.said(self.get(self.setup_url)),
            "The unlabeled rows are already shared equally between the ticked people. Nothing was changed.",
        )

    def test_rows_with_gaps_in_their_numbers_get_equal_shares(self):
        Lead.objects.filter(number__in=[2, 3, 7]).delete()  # rows left: No. 1, 4, 5, 6, 8, 9, 10
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "aaaabbb")
        self.divide(self.a, self.b, self.c)  # shares 3, 2, 2: asha gives up No. 6, ben No. 10
        self.assertEqual(self.owners(), "aaacbbc")

    def test_a_switched_off_person_cannot_be_ticked_and_gives_up_unlabeled_rows(self):
        self.divide(self.a, self.b)
        self.label(6, client=self.ben)
        self.post(reverse("user_active", args=[self.b.pk]), {"active": "0"})
        self.divide(self.a, self.b)  # the tick for ben is ignored: only active people can be ticked
        self.assertEqual(self.owners(), "aaaaabaaaa")  # his labeled row No. 6 stays his

    def test_divide_leaves_one_pin_per_person_who_received_rows(self):
        def pins():
            return sorted((pin.user.username, pin.n_from, pin.n_to, pin.count) for pin in Pin.objects.all())

        self.divide(self.a, self.b)
        self.assertEqual(pins(), [("asha", 1, 5, 5), ("ben", 6, 10, 5)])
        self.divide(self.a, self.b, self.c)  # only cara receives rows (No. 5, 9 and 10): one new pin, hers
        self.assertEqual(pins(), [("asha", 1, 5, 5), ("ben", 6, 10, 5), ("cara", 5, 10, 3)])
        self.divide(self.c)  # asha and ben end with no rows at all, so their pins are finished
        self.assertEqual({name for name, *_ in pins()}, {"cara"})

    def test_signed_out_divide_goes_to_login_and_changes_nothing(self):
        self.client.logout()
        response = self.divide(self.a, self.b, back="leads")
        self.assertRedirects(response, f"{LOGIN}?next=/", fetch_redirect_response=False)
        self.assertEqual(self.owners(), "----------")
        self.assertFalse(Pin.objects.exists())


class DividePagesTests(DivideBase):
    """What the pages show and where a person is sent."""

    def test_alone_nothing_is_divided_and_nothing_is_offered(self):
        self.label(1)
        self.label(2, "demo")
        page = self.get(self.url)
        self.assertEqual(page.status_code, 200)  # the plain address is not redirected
        self.assertEqual(self.owners(), "----------")
        self.assertNotContains(page, 'class="team"')  # no status line
        self.assertEqual(page.context["team"]["button"], "")

    def test_a_list_you_hold_rows_in_opens_on_your_own_rows(self):
        self.divide(self.a, self.b)
        plain = self.get(self.url, {"tab": "unlabeled", "q": "person"})
        self.assertRedirects(plain, f"{self.url}?tab=unlabeled&q=person&assigned=me", fetch_redirect_response=False)
        mine = self.get(plain["Location"])
        self.assertEqual([lead.number for lead, *_ in mine.context["rows"]], [1, 2, 3, 4, 5])
        everyone = self.everyone()  # "assigned=" is a choice: everyone's rows, no redirect
        self.assertEqual(everyone.status_code, 200)
        self.assertEqual(len(everyone.context["rows"]), 10)
        self.assertContains(everyone, ' theirs">', count=5)  # ben's rows are shown quieter
        cara = Client()
        cara.force_login(self.c)
        self.assertEqual(self.get(self.url, client=cara).status_code, 200)  # she holds nothing here
        nothing = self.get(self.url, {"assigned": "me", "q": "zzz"})
        self.assertContains(nothing, "None of your rows match. Choose Everyone under “Given to”")

    def test_divide_box_in_the_filter_bar_holds_every_way_to_give_rows(self):
        def box(page):
            found = re.search(r'<details class="give">(.*?)</details>', page.content.decode(), re.S)
            return found.group(1) if found else ""

        inside = box(self.get(self.url))
        self.assertIn("<summary>Divide</summary>", inside)
        for mode in ("split", "region", "count", "range"):
            self.assertIn(f'name="mode" value="{mode}"', inside)
        self.assertEqual(inside.count('name="back" value="leads"'), 4)  # each form returns to the table
        self.assertIn("Divide the 10 unlabeled rows</button>", inside)
        given = self.post(self.allocate, {"mode": "count", f"count_{self.b.pk}": "3", "back": "leads"})
        self.assertRedirects(given, self.url, fetch_redirect_response=False)  # not "Mine": asha gave her rows away
        self.assertEqual(self.owners(), "bbb-------")
        self.type.locked_at = timezone.now()
        self.type.save()
        self.assertEqual(box(self.get(self.url)), "")  # locked: nothing to give
        self.type.locked_at = None
        self.type.save()
        Lead.objects.all().delete()
        self.assertEqual(box(self.get(self.url)), "")  # nothing imported yet

    def test_back_can_only_be_the_lead_table(self):
        done = self.divide(self.a, self.b, back="leads")
        self.assertRedirects(done, f"{self.url}?assigned=me", fetch_redirect_response=False)
        nothing_to_do = self.divide(self.a, self.b, back="leads")
        self.assertRedirects(nothing_to_do, self.url, fetch_redirect_response=False)
        nobody_ticked = self.divide(back="leads")
        self.assertRedirects(nobody_ticked, self.url, fetch_redirect_response=False)
        for elsewhere in ("https://evil.example/", "//evil.example/", "/accounts/logout/", "setup"):
            refused = self.divide(self.a, self.b, self.c, back=elsewhere)
            self.assertRedirects(refused, self.setup_url, fetch_redirect_response=False)
        self.assertEqual(self.owners(), "aaaaabbbbb")  # a made-up "back" is refused whole: cara got nothing

    def test_import_into_a_divided_list_lands_on_the_new_rows(self):
        undivided = self.do_import(b"Name\nNew\n")
        self.assertRedirects(undivided, self.url, fetch_redirect_response=False)
        self.assertNotIn("Nobody has them yet", self.said(self.get(self.url)))
        self.divide(self.a, self.b)
        divided = self.do_import(b"Name\nNewer\nNewest\n")
        self.assertRedirects(divided, f"{self.url}?assigned=none", fetch_redirect_response=False)
        page = self.get(divided["Location"])
        self.assertIn("Imported 2 rows. Nobody has them yet: press Divide again to share them out.", self.said(page))
        self.assertEqual([lead.number for lead, *_ in page.context["rows"]], [12, 13])  # import gave them to nobody
        self.assertContains(page, "Divide again between ben and me")

    def test_second_press_of_import_into_a_divided_list_lands_on_the_new_rows_too(self):
        self.divide(self.a, self.b)
        self.do_import(b"Name\nNew\n", nonce="same-page")
        again = self.do_import(b"Name\nNew\n", nonce="same-page")  # the button pressed twice
        self.assertRedirects(again, f"{self.url}?assigned=none", fetch_redirect_response=False)
        page = self.get(again["Location"])  # not on "Mine", where Sync would never show the new row
        self.assertEqual([lead.number for lead, *_ in page.context["rows"]], [11])
        self.assertIn("was not imported a second time", self.said(page))

    def test_a_list_with_no_unlabeled_rows_offers_no_divide_and_says_so_when_asked(self):
        Lead.objects.update(status="closed", status_changed_by=self.b, status_changed_at=timezone.now())
        page = self.get(self.url)  # ben finished the list today; nothing is left to share out
        self.assertEqual(page.context["team"]["button"], "")
        self.assertNotIn("Divide", self.team(page))
        self.assertEqual(self.owners(), "-" * 10)  # a Divide sent anyway: DivideLimitsTests

    def test_one_press_divide_is_offered_when_someone_else_labeled_here_today(self):
        self.label(3, client=self.ben)
        when = timezone.localtime(self.lead(3).status_changed_at)
        page = self.get(self.url)
        self.assertContains(page, f"ben labeled rows in this list today (last at {when:%H:%M}).")  # Nepal time
        self.assertContains(page, "Divide the 9 unlabeled rows between ben and me")
        for person in (self.a, self.b):
            self.assertContains(page, f'<input type="hidden" name="pick_{person.pk}" value="on">')
        self.assertNotIn(f'name="pick_{self.c.pk}"', self.team(page))
        self.assertContains(page, 'name="seen"', count=6)  # the bulk form, the one-press button, the Divide box's 4
        pressed = self.press(page)
        self.assertRedirects(pressed, f"{self.url}?assigned=me", fetch_redirect_response=False)
        self.assertEqual(self.owners(), "bbbbbbaaaa")  # ben keeps the row he labeled and the top block

    def test_a_label_from_yesterday_or_your_own_does_not_offer_divide(self):
        self.label(3, client=self.ben)
        self.label(4)
        yesterday = timezone.now() - datetime.timedelta(days=1)
        Lead.objects.filter(number=3).update(status_changed_at=yesterday)
        self.assertNotIn("Divide", self.team(self.get(self.url)))
        self.assertEqual(services.working(self.type, self.a), [self.a])

    def test_divided_list_shows_who_has_how_much_left_and_offers_divide_again_when_useful(self):
        self.divide(self.a, self.b)
        self.label(6, client=self.ben)
        page = self.everyone()
        self.assertContains(page, "Divided: asha 5 left · ben 4 left.")
        self.assertContains(page, f'href="{self.setup_url}#divide">Change who works on this list</a>')
        self.assertNotContains(page, "Divide again")  # asha has unlabeled rows and none are free
        cara = Client()
        cara.force_login(self.c)
        hers = self.get(self.url, client=cara)  # she has no unlabeled rows here
        self.assertContains(hers, "Divide again between asha, ben and me")
        self.press(hers, client=cara)
        self.assertEqual(self.owners(), "aaacc" + "bbbbc")  # 9 unlabeled rows, 3 each; ben's labeled No. 6 stays
        self.do_import(b"Name\nNew 1\nNew 2\n")
        # In the order of each person's lowest row number: cara's No. 4 comes before ben's No. 6.
        self.assertContains(self.everyone(), "Divided: asha 3 left · cara 3 left · ben 3 left · nobody yet 2.")

    def test_working_alone_on_a_divided_list_offers_the_free_rows(self):
        self.divide(self.a)
        self.do_import(b"Name\nNew 1\nNew 2\n")
        page = self.everyone()
        self.assertContains(page, "Give me the 2 unlabeled rows nobody has")
        self.press(page)
        self.assertEqual(self.owners(), "a" * 12)
        Lead.objects.update(status="closed")  # a finished list has nothing to share out
        done = self.everyone()
        self.assertContains(done, "Divided: no unlabeled rows are left.")
        self.assertNotIn('name="mode"', self.team(done))

    def test_set_up_page_ticks_who_is_working_and_shows_who_has_what(self):
        self.label(3, client=self.ben)
        page = self.get(self.setup_url)
        self.assertContains(page, '<section class="card stack" id="divide">')
        self.assertContains(page, "Divide the 9 unlabeled rows</button>")
        self.assertContains(page, 'name="pool"', count=1)  # only "a number each" still asks which rows
        for person, ticked in ((self.a, True), (self.b, True), (self.c, False)):
            box = re.search(rf'<input type="checkbox" name="pick_{person.pk}"[^>]*>', page.content.decode()).group()
            self.assertEqual("checked" in box, ticked, person.username)
        self.divide(self.a, self.b)
        with self.assertNumQueries(1):
            held = services.holders(self.type)
        ben = {"user_id": self.b.pk, "username": "ben", "is_active": True, "total": 6, "unlabeled": 5, "open": 5, "first": 1}
        asha = {"user_id": self.a.pk, "username": "asha", "is_active": True, "total": 4, "unlabeled": 4, "open": 4, "first": 7}
        self.assertEqual(held, [ben, asha])
        self.assertContains(self.get(self.setup_url), "ben <small>5 still unlabeled</small></span><b>6</b>")
        self.assertContains(self.get("/"), f'href="{self.url}?tab=unlabeled&amp;assigned="')  # matches its number


class DivideLimitsTests(DivideBase):
    """The owner's rule of 2026-12-01: Divide only after a file came in, and only when every ticked person
    gets at least one unlabeled row. The pages do not offer it otherwise; the server refuses it whole."""

    def card(self):
        page = self.get(self.setup_url).content.decode()
        return re.search(r'<section class="card stack" id="divide">(.*?)</section>', page, re.S).group(1)

    def refused(self, *people):
        """Send a Divide anyway (an old page, or typed by hand) and return what the next page says."""
        self.divide(*people)
        return self.said(self.get(self.setup_url))

    def test_an_empty_list_offers_no_divide_until_a_file_comes_in(self):
        Lead.objects.all().delete()  # like a client type nobody has imported into yet
        page = self.get(self.setup_url).content.decode()
        self.assertNotIn('id="divide"', page)  # owner's wish: no Divide card and no "Who has what" before rows exist
        self.assertNotIn("Who has what", page)
        self.assertNotIn('name="mode" value="split"', page)
        self.assertEqual(self.get(self.url).context["team"]["button"], "")
        self.assertIn("Nothing has been imported into this list yet", self.refused(self.a, self.b))
        self.assertIn("Nothing has been imported into this list yet", self.refused(self.a))  # alone too
        self.assertFalse(AuditLog.objects.filter(action="leads.divide").exists())
        self.do_import(b"Name\nOne\nTwo\n")
        self.assertIn("Divide the 2 unlabeled rows</button>", self.card())
        self.assertContains(self.get(self.setup_url), "Who has what")
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "ab")

    def test_a_finished_list_offers_no_divide_and_adopts_nothing(self):
        Lead.objects.update(status="closed", status_changed_by=self.b, status_changed_at=timezone.now())
        card = self.card()
        self.assertIn("Every row has a label, so nothing is left to divide.", card)
        self.assertNotIn('name="mode"', card)
        # ben labeled every row, but a finished list is not turned into a divided one after the fact.
        said = self.refused(self.a, self.b)
        self.assertIn("Every row in this list has a label, so there is nothing to divide. Nothing was changed.", said)
        self.assertEqual(self.owners(), "-" * 10)
        self.assertFalse(AuditLog.objects.filter(action="leads.divide").exists())

    def test_one_unlabeled_row_cannot_be_divided_between_people(self):
        Lead.objects.exclude(number=10).update(status="closed")
        card = self.card()
        self.assertIn("Only 1 row is unlabeled, and one row cannot be divided.", card)
        self.assertNotIn('name="mode" value="split"', card)
        self.assertIn('name="mode" value="range"', self.get(self.setup_url).content.decode())  # what it points to
        self.assertIn("one row cannot be divided between 2 people", self.refused(self.a, self.b))
        self.assertEqual(self.owners(), "-" * 10)
        self.divide(self.a)  # one person alone may still take it: nobody is short of a row
        self.assertEqual(self.owners(), "-" * 9 + "a")

    def test_fewer_unlabeled_rows_than_people_is_refused_whole(self):
        self.label(2, client=self.ben)  # labeled rows that ben would adopt stay with nobody too
        Lead.objects.filter(number__gt=3).update(status="closed")  # rows 1 and 3 are left unlabeled
        card = self.card()
        self.assertIn("Divide the 2 unlabeled rows</button>", card)
        self.assertIn("2 people at most", card)  # three accounts, two rows
        said = self.refused(self.a, self.b, self.c)
        self.assertIn("Only 2 rows are unlabeled, too few for 3 people: everyone ticked must get", said)
        self.assertEqual(self.owners(), "-" * 10)
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "bba" + "-" * 7)  # ben keeps the top: he holds No. 2

    def test_rows_held_by_someone_who_stopped_count_towards_the_rows_to_share(self):
        self.divide(self.c)  # cara has all ten, then stops
        self.divide(self.a, self.b)
        self.assertEqual(self.owners(), "aaaaabbbbb")

    def test_the_lead_table_offers_no_divide_that_would_be_refused(self):
        self.divide(self.a, self.b)
        Lead.objects.exclude(number__in=[1, 6]).update(status="closed")  # asha and ben have one row left each
        cara = Client()
        cara.force_login(self.c)
        self.assertEqual(self.everyone(client=cara).context["team"]["button"], "")  # 2 rows for 3 people
        Lead.objects.filter(number=6).update(status="closed")
        self.assertEqual(self.everyone(client=self.ben).context["team"]["button"], "")  # 1 row for asha and ben
        self.assertEqual(self.everyone().context["team"]["button"], "")  # asha holds it already
        Lead.objects.filter(number=1).update(assigned_to=None)
        page = self.everyone()  # alone with the one free row: taking it is not dividing it
        self.assertContains(page, "Give me the 1 unlabeled row nobody has")


class DivideConflictTests(DivideBase):
    def test_a_divide_from_an_old_page_is_refused(self):
        self.label(1, client=self.ben)
        old_page = self.get(self.url)
        self.divide(self.b, self.c, client=self.ben)  # ben pressed Divide first: unlabeled rows changed hands
        owners = self.owners()
        refused = self.press(old_page)  # asha presses the button on the page she loaded before that
        self.assertRedirects(refused, self.url, fetch_redirect_response=False)
        self.assertEqual(self.owners(), owners)
        fresh = self.everyone()
        self.assertIn("Conflict: ben changed row No. ", self.said(fresh))
        self.assertTrue(AuditLog.objects.filter(action="leads.conflict", actor=self.a).exists())
        self.assertEqual(AuditLog.objects.filter(action="leads.divide").count(), 1)
        self.divide(self.a, self.b, self.c, seen=self.seen(fresh))  # after Sync it goes through
        self.assertEqual(AuditLog.objects.filter(action="leads.divide").count(), 2)
        self.assertEqual(self.owners().count("a"), 3)

    def test_a_row_someone_merely_labeled_does_not_block_a_divide(self):
        self.divide(self.a, self.b)
        stale = self.seen(self.everyone())
        self.label(6, client=self.ben)  # no longer unlabeled, so it cannot move in a divide
        self.divide(self.a, self.b, self.c, seen=stale)
        self.assertEqual(self.owners(), "aaacc" + "bbbbc")
        self.assertFalse(AuditLog.objects.filter(action="leads.conflict").exists())

    def test_conflicts_are_checked_only_in_a_divided_list_and_then_for_every_row(self):
        stale = self.seen(self.everyone())
        self.label(1, client=self.ben)
        self.label(1, "demo", seen=stale)  # not divided: the last change wins
        self.assertEqual(self.lead(1).status, "demo")
        self.assertFalse(AuditLog.objects.filter(action="leads.conflict").exists())

        self.divide(self.a, self.b)  # asha: No. 1 (she labeled it) to 6, ben: No. 7 to 10
        self.do_import(b"Name\nNew\n")  # row No. 11, which nobody has
        stale = self.seen(self.everyone())
        for number, whose in ((11, "nobody's"), (7, "ben's"), (2, "yours")):
            self.label(number, client=self.ben)
            refused = self.label(number, "demo", seen=stale)
            self.assertNotIn("#", refused["Location"])
            self.assertEqual(self.lead(number).status, "closed")  # ben's label is kept
            self.assertRegex(
                self.said(self.everyone()),
                rf"^Conflict: ben changed row No\. {number} at [\d:]+ on [\w ]+ \(now {whose}\), Nepal time, after you opened",
            )
        self.assertEqual(AuditLog.objects.filter(action="leads.conflict", actor=self.a).count(), 3)
