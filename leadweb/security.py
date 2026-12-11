"""Project-wide security pieces Django does not ship: body size limits, two headers, rate limits,
the lockout key, where a signed-out click goes, and log redaction.

The log settings load this module before Django's apps are ready, so nothing at the top of this file may
import django.contrib.auth.middleware or django.contrib.auth.views (they need the apps). Those two are
imported inside the functions that use them.
"""

import logging
import re
import secrets
import threading
import time
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.http import HttpResponse, HttpResponseBadRequest
from django.urls import Resolver404, resolve
from django.utils.crypto import salted_hmac

PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
LOGGED_OUT = "You were logged out, so that last action was not saved. Log in and do it again."


class BaselineSecurityMiddleware:
    """Reject oversized request bodies before any middleware parses them (X22); add headers (46, X18)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            length = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            return HttpResponseBadRequest()
        if length < 0:
            return HttpResponseBadRequest()
        if length > settings.MAX_REQUEST_BYTES:
            return HttpResponse("Request too large.", status=413, content_type="text/plain")
        response = self.get_response(request)
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        response.setdefault("Cache-Control", "no-store")  # every page is private (X18)
        return response


SCRIPT_HEADER = "X-LeadWeb"  # "nav": a person's click sent by nav.js; "live": live.js re-reading the page on screen
MARK_HEADER = "X-LeadWeb-Mark"
# Pages live.js may read: GET only, read nothing into the session, write nothing, claim nothing.
# Deny by default (rule 4): an address not listed here answers a live request with 400.
LIVE_PAGES = {"home", "leads", "setup", "lead", "board", "followups", "dashboard", "search", "activity", "users", "labels"}
_BOOT = secrets.token_hex(4)  # a restarted server never answers an old page's mark with "nothing changed"
_changes = [0]
_changes_lock = threading.Lock()


def change_mark():
    return f"{_BOOT}.{_changes[0]}"


def _changed():
    # ponytail: kept in this one process, like the rate limits and the claims; several workers would need a shared store
    with _changes_lock:
        _changes[0] += 1


class ScriptRequestMiddleware:
    """Requests from LeadWeb's own scripts (build 11). A live re-read must change nothing in the browser or on the
    server: no message used up, no cookie set (an old CSRF cookie arriving late would undo a login in another tab),
    no session saved, nothing claimed. Placed second in MIDDLEWARE so that its response step runs after the CSRF,
    session and message middlewares have added their cookies, and its process_view runs before the CSRF check and
    LoginRequired. Both headers only ever make the server do less; another site cannot send them (no CORS package,
    so a cross-site fetch with a custom header fails its preflight)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        kind = request.headers.get(SCRIPT_HEADER, "")
        request.live, request.nav, request.refreshable = kind == "live", kind == "nav", False
        response = self.get_response(request)
        if request.live:
            response.cookies.clear()
        if (request.live or request.nav) and hasattr(request, "mark"):
            response[MARK_HEADER] = request.mark
        match, user = getattr(request, "resolver_match", None), getattr(request, "user", None)
        # Looked at after the answer, so a login counts and a logout does not; a signed-out press (sent to the login
        # page) never does, or a device without an account could make every open page draw itself in full (X22).
        if (request.method == "POST" and not request.live and response.status_code < 400 and match and match.url_name != "here"
                and user is not None and user.is_authenticated):
            _changed()  # a refused press also moves it: one more drawing, never a missed change
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        # Checked here, not in __call__, so a refused header still passes the security headers and CSP on its way out.
        if request.headers.get(SCRIPT_HEADER, "") not in ("", "nav", "live"):
            return HttpResponseBadRequest()
        name = request.resolver_match.url_name
        # Page 2 onward of the Activity log shifts with every new line: only its first page may be read again.
        readable = request.method == "GET" and name in LIVE_PAGES and not (
            name == "activity" and request.GET.get("page", "1") != "1")
        # ponytail: search scans every cell; its results redraw when the words change, not by themselves
        request.refreshable = readable and name != "search"
        if request.live and not readable:
            return HttpResponseBadRequest()
        if not request.user.is_authenticated:
            return None  # no mark for a device without an account: LoginRequired answers it
        request.mark = change_mark()  # read before the page is drawn: a change made meanwhile draws it again
        if request.live and request.headers.get(MARK_HEADER) == request.mark:
            return HttpResponse(status=204)  # nothing changed since this page was drawn: nothing to draw
        return None


class UploadGateMiddleware:
    """Only a signed-in user posting to an import URL may send more than an ordinary form (X22).

    A signed-out upload to an import URL means the session ended while the person was choosing a file:
    it is sent to the login page with the same "not saved" message as any other lost click, and its body
    is never read. Everything else that is too big gets a 413.
    Sits after AuthenticationMiddleware and MessageMiddleware (it needs the user and somewhere to put the
    message) and before anything parses the body.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if int(request.META.get("CONTENT_LENGTH") or 0) > settings.FORM_MAX_BYTES:
            try:
                is_import = resolve(request.path_info).url_name in ("import", "import_named")
            except Resolver404:
                is_import = False
            if not is_import:
                return HttpResponse("Request too large.", status=413, content_type="text/plain")
            if not request.user.is_authenticated:
                messages.error(request, LOGGED_OUT)
                return _to_login()
        return self.get_response(request)


def _to_login():
    """A redirect to the login page that leads on to the home page afterwards."""
    from django.contrib.auth.views import redirect_to_login  # not at the top: see the module docstring

    return redirect_to_login("/")


def __getattr__(name):
    """Builds the LoginRequired middleware class the first time settings.MIDDLEWARE asks for it.

    It cannot be an ordinary class at the top of this file, because its parent class lives in
    django.contrib.auth.middleware (see the module docstring). Python calls this function for a name
    this module does not have yet.
    """
    if name != "LoginRequired":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from django.contrib.auth.middleware import LoginRequiredMiddleware

    class LoginRequired(LoginRequiredMiddleware):
        """Django's "every view needs login", except for a signed-out click on a button (not GET or HEAD).

        Django would send that browser back to the button's address after login. That address only takes
        POST, so the person would see an empty error page and never learn the click was lost. Send them
        to the home page instead and say what happened. Pressing "Log out" loses nothing, so it gets the
        login page without the warning; the logout view itself stays signed-in only.
        """

        def handle_no_permission(self, request, view_func):
            if getattr(request, "live", False) or getattr(request, "nav", False):
                return HttpResponse(status=401)  # the script says "logged out" on the page; no message is added or used up
            if request.method in ("GET", "HEAD"):
                return super().handle_no_permission(request, view_func)
            if request.resolver_match.url_name != "logout":
                messages.error(request, LOGGED_OUT)  # the messages middleware has already set up storage
            return _to_login()

    globals()[name] = LoginRequired  # built once; later lookups find the class directly
    return LoginRequired


def rate_limit(name, limit, seconds):
    """Allow each caller `limit` POSTs per `seconds` on the decorated view, else 429 (check 28).

    The caller is the signed-in user, or the address the request came from when nobody is signed in, so
    the login page has a ceiling per device whatever usernames it tries. The window number is part of the
    key, so a window ends when the clock says so and does not depend on how the cache handles expiry.
    ponytail: windows are clock-aligned, so up to twice the limit can pass across a window boundary.
    Counters live in this server process; the live server is planned as ONE process with threads, which
    makes them exact.
    """

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if request.method == "POST":
                who = request.user.pk or request.META.get("REMOTE_ADDR")
                key = f"rate:{name}:{who}:{int(time.time() // seconds)}"
                cache.add(key, 0, seconds)
                try:
                    used = cache.incr(key)
                except ValueError:  # key expired between add and incr
                    used = 1
                if used > limit:
                    return HttpResponse("Too many requests. Try again later.", status=429, content_type="text/plain")
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def lockout_key(name):
    """What the lockout table stores in place of a typed username: a keyed hash of it.
    People sometimes type their password into the username box, so the text itself is never kept."""
    return salted_hmac("leadweb.lockout", name or "", algorithm="sha256").hexdigest()


def axes_username(request, credentials=None):
    """settings.AXES_USERNAME_CALLABLE: django-axes counts and stores this instead of the typed username."""
    return lockout_key((credentials or request.POST).get("username"))


# Key names that hold secrets, then "=" or ":", then an optional auth scheme, then the value.
# ponytail: pattern-based, so it over-redacts sometimes (safe direction). Real fix for a leak is not logging it.
_SECRET_VALUE = re.compile(
    r"(?i)(\w*(?:password|passwd|secret|token|otp|api[_-]?key|sessionid|csrftoken|authorization|cookie)\w*)"
    r"(['\"]?\s*[=:]\s*)"
    r"(?:(?:bearer|basic|token)\s+)?"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s&,;'\"]+)"
)


def redact(text):
    return _SECRET_VALUE.sub(r"\1\2[REDACTED]", text)


class RedactingFormatter(logging.Formatter):
    """Mask secret-looking values in every log line, tracebacks included (check 35)."""

    def format(self, record):
        return redact(super().format(record))
