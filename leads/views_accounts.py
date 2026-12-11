"""Account pages: login, the first-account page, users, password changes and the Activity log.
Split from views.py to keep both files small. The same rule applies: signed-in only, except the two
views marked login_not_required."""

from urllib.parse import urlsplit

from axes.utils import reset as clear_lockout
from django.contrib import messages
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth import login as start_session
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.forms import SetPasswordForm, UserCreationForm
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.contrib.sessions.models import Session
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import Resolver404, resolve, reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from leadweb.security import lockout_key, rate_limit

from .models import AuditLog
from .views import audit

User = get_user_model()
user_admin = rate_limit("users", 30, 3600)


def _first_run(request):
    """True only on a brand-new database AND only for a browser on the server machine itself.
    REMOTE_ADDR is the real TCP peer (no proxy in front), so another device cannot fake it."""
    return request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"} and not User.objects.exists()


_login_page = LoginView.as_view(template_name="leads/login.html")


@login_not_required
@rate_limit("login", 30, 3600)  # signed-out callers are counted per address, whatever usernames they try
def login(request):
    if _first_run(request):
        return redirect("first_user")
    return _login_page(request)


@login_not_required  # public on purpose, see the docstring
@require_http_methods(["GET", "POST"])
@rate_limit("first", 20, 3600)
def first_user(request):
    """Create the very first account without a terminal.

    Public on purpose, and documented in SECURITY.md (F9). It exists only while the database has
    no users at all, and only for the server machine itself; in every other case it is a 404.
    """
    if not _first_run(request):
        raise Http404
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            if User.objects.exists():  # two submits at once: only the first one wins
                raise Http404
            person = form.save()
        start_session(request, person, backend="django.contrib.auth.backends.ModelBackend")
        audit(request, "user.first", f"user {person.pk}")
        messages.success(request, "Account created and logged in. Add the other people below.")
        return redirect("users")
    context = {"form": form, "title": "Create the first account", "button": "Create account"}
    return render(request, "leads/password.html", context)


@require_http_methods(["GET", "POST"])
@user_admin
def users(request):
    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        person = form.save()
        audit(request, "user.add", f"user {person.pk}")
        messages.success(request, f"Added {person.username}. Tell them the password in person.")
        return redirect("users")
    return render(request, "leads/users.html", {"form": form, "people": User.objects.order_by("username")})


@require_POST
@user_admin
def user_active(request, pk):
    person = get_object_or_404(User, pk=pk)
    if person == request.user:  # so at least one working account always remains
        messages.error(request, "You cannot switch off your own account. Ask someone else to do it.")
    else:
        with transaction.atomic():  # the account goes off and all its sessions end, or neither
            person.is_active = request.POST.get("active") == "1"
            person.save(update_fields=["is_active"])  # an inactive user's open sessions stop working at once
            if not person.is_active:
                # Delete those sessions too, or they would wake up when the account is switched back on.
                # ponytail: reads every open session to find theirs; fine for a household.
                for session in Session.objects.filter(expire_date__gt=timezone.now()):
                    if session.get_decoded().get(SESSION_KEY) == str(person.pk):
                        session.delete()
            audit(request, "user.enable" if person.is_active else "user.disable", f"user {person.pk}")
    return redirect("users")


@require_http_methods(["GET", "POST"])
@user_admin
def user_password(request, pk):
    person = get_object_or_404(User, pk=pk)
    if person == request.user:
        return redirect("password")  # own password: the form that asks for the old one
    form = SetPasswordForm(person, request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()  # also ends that person's open sessions
        clear_lockout(username=lockout_key(person.username))  # the lockout table knows the name by this key only
        audit(request, "user.password_reset", f"user {person.pk}")
        messages.success(request, f"New password set for {person.username}. Tell them in person.")
        return redirect("users")
    return render(request, "leads/password.html", {"form": form, "title": f"New password for {person.username}"})


class PasswordChange(PasswordChangeView):
    template_name = "leads/password.html"
    success_url = reverse_lazy("home")
    extra_context = {"title": "Change your password"}

    def form_valid(self, form):
        response = super().form_valid(form)  # keeps this session, ends the user's other sessions
        audit(self.request, "user.password_change", f"user {self.request.user.pk}")
        messages.success(self.request, "Password changed.")
        return response


ACTIVITY_FILTERS = {"logins": "login", "conflicts": "leads.conflict", "given": "leads.give"}


@require_GET
def activity(request):
    entries, only = AuditLog.objects.select_related("actor"), request.GET.get("only")
    if only in ACTIVITY_FILTERS:  # anything else simply shows everything
        entries = entries.filter(action__startswith=ACTIVITY_FILTERS[only])
    page = Paginator(entries, 100).get_page(request.GET.get("page"))
    return render(request, "leads/activity.html", {"page": page, "only": only})


def stale_form(request, reason=""):
    """Shown in place of Django's bare "Forbidden (403) CSRF verification failed" (settings.CSRF_FAILURE_VIEW).

    The usual cause is harmless: the page was open in one tab while the person logged in again in another,
    which renews the hidden safety token every form carries. The click is still refused; the page only says
    so in plain words and offers the way back. The reason is not shown (it is in the private log).
    """
    back = request.META.get("HTTP_REFERER", "")
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        back = "/"
    try:
        page = resolve(urlsplit(back).path)
    except Resolver404:
        back = "/"
    else:
        if page.url_name == "copy":  # that page only exists as the answer to a button; its list can be opened
            back = reverse("leads", args=[page.kwargs["pk"]])
    return render(request, "leads/stale.html", {"back": back}, status=403)
