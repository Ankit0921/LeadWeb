"""LeadWeb settings. Secrets and per-machine values come from the environment or a .env file.

Dev:  .env in the project folder (DJANGO_DEBUG=1, runserver on localhost).
Live: LEADWEB_ENV_FILE=/path/outside/repo/live.env (DJANGO_DEBUG=0, gunicorn with TLS).
"""

import os
import sys
import tempfile
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.csp import CSP

# Everything this server creates (the database, its WAL files, the logs, new folders) is readable by the
# owner of the server only, wherever the data folder sits. Set before any file is made.
os.umask(0o077)

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file(path):
    # ponytail: tiny KEY=VALUE reader instead of a dotenv package; real environment variables win
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def _require(name):
    value = os.environ.get(name, "")
    if not value or value == "replace_me":
        raise ImproperlyConfigured(f"Set {name} in .env (see .env.example)")
    return value


_load_env_file(Path(os.environ.get("LEADWEB_ENV_FILE", BASE_DIR / ".env")))

SECRET_KEY = _require("DJANGO_SECRET_KEY")  # never hardcoded (rule 5, check 03)
DEBUG = os.environ.get("DJANGO_DEBUG") == "1"  # off unless explicitly turned on (check 10)
if DEBUG and "gunicorn" in sys.argv[0]:  # the Wi-Fi server must never come up with the dev settings
    raise ImproperlyConfigured(
        "gunicorn must not run with DJANGO_DEBUG=1. Start it with LEADWEB_ENV_FILE=~/LeadWebData/live.env in front."
    )
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]

INSTALLED_APPS = [
    # Django admin stays out (deny by default, rule 4): only a password would protect it. Users are managed in the app.
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "axes",
    "leads",
]

MIDDLEWARE = [
    "leadweb.security.BaselineSecurityMiddleware",  # first: rejects oversized bodies before anything reads them
    "leadweb.security.ScriptRequestMiddleware",  # second: requests from LeadWeb's own scripts change nothing (build 11)
    "django.middleware.security.SecurityMiddleware",
    # Serves the CSS and the one script from STATIC_ROOT when DEBUG is off (public files, no login needed).
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Django's LoginRequiredMiddleware (every view needs login unless marked public), plus: a signed-out
    # click on a button goes to the login page with a message instead of ending on an empty error page.
    "leadweb.security.LoginRequired",
    "django.contrib.messages.middleware.MessageMiddleware",
    # Big bodies only from signed-in users on the two import URLs. Below the messages line, so it can tell a signed-out
    # person that the file was not imported; still above every step that reads the body.
    "leadweb.security.UploadGateMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "axes.middleware.AxesMiddleware",  # must be last
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "leads.clocks.top_bar",  # the three clocks in the top bar
                "leads.views_home.left_menu",  # the "Leads" group of the left menu
            ],
        },
    },
]
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"  # filled by `manage.py collectstatic` (scripts/start.sh does it); git-ignored
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "leadweb.static.VersionedStaticStorage"},  # app.css?v=<change time>: no stale styles
}

ROOT_URLCONF = "leadweb.urls"
WSGI_APPLICATION = "leadweb.wsgi.application"
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = LOGIN_URL
# Messages for the next page travel in a signed cookie and nowhere else. Django's default would put what does
# not fit into the session table, and a device that never logged in could then fill the database with rows.
# ponytail: a full cookie (about 2 KB) drops its oldest message; dev mode shows an error page instead.
MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"

# Login lockout (checks 28, X05): 5 wrong passwords for one username from one address = locked for 1 hour.
AUTHENTICATION_BACKENDS = ["axes.backends.AxesStandaloneBackend", "django.contrib.auth.backends.ModelBackend"]
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = 1  # hours
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
# The hour runs from the 5th wrong password; tries during the lock do not restart it.
AXES_RESET_COOL_OFF_ON_FAILURE_DURING_LOCKOUT = False
AXES_COOLOFF_MESSAGE = (
    "Too many wrong passwords. This username is locked for 1 hour. To get in sooner, ask another person to open "
    "Users and press New password next to your name. Use the browser's Back button to return."
)
# The lockout table keeps a keyed hash of the typed username, never the text: people sometimes type their
# password into the username box.
AXES_USERNAME_CALLABLE = "leadweb.security.axes_username"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        # Dev and live use different files (check 29). An absolute path replaces BASE_DIR.
        "NAME": BASE_DIR / Path(_require("DATABASE_PATH")).expanduser(),
        # WAL + IMMEDIATE so writers queue up instead of failing with "database is locked". The timeout is how
        # many seconds a writer waits in that queue: it must outlast the longest import, which holds the write
        # lock from its first row to its last. A shorter wait turns other people's clicks into server errors.
        "OPTIONS": {"init_command": "PRAGMA journal_mode=WAL;", "transaction_mode": "IMMEDIATE", "timeout": 120},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Passwords are stored as argon2id hashes only (check 48).
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
# No password rules: the owner decided on 2026-11-27 that easy passwords are fine for this household site
# (SECURITY_TODO.md row 22). Guessing is still slowed by the login lock above: 5 wrong tries, 1 hour.
# To bring rules back, list Django's validators here again (MinimumLengthValidator, CommonPasswordValidator,
# UserAttributeSimilarityValidator, NumericPasswordValidator); they apply the next time a password is set.
AUTH_PASSWORD_VALIDATORS = []

# HTTPS-only settings switch on whenever DEBUG is off. The live server only speaks HTTPS.
HTTPS = not DEBUG
SECURE_SSL_REDIRECT = HTTPS
SECURE_HSTS_SECONDS = int(os.environ.get("HSTS_SECONDS", "3600")) if HTTPS else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = HTTPS
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = HTTPS
SESSION_COOKIE_NAME = "__Host-sessionid" if HTTPS else "sessionid"
CSRF_COOKIE_NAME = "__Host-csrftoken" if HTTPS else "csrftoken"
SESSION_COOKIE_AGE = 12 * 60 * 60  # the server forgets a session after 12 hours at the latest
SESSION_EXPIRE_AT_BROWSER_CLOSE = True  # and the cookie itself is dropped when the browser is closed
CSRF_COOKIE_HTTPONLY = True  # no JavaScript needs the token
CSRF_FAILURE_VIEW = "leads.views_accounts.stale_form"  # a refused form says so in plain words, still with 403
SILENCED_SYSTEM_CHECKS = ["security.W021"]  # HSTS preload list is meaningless for a LAN-only .local host

# Headers (check 46, X04). nosniff and COOP are Django defaults.
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CSP = {
    "default-src": [CSP.SELF],
    "base-uri": [CSP.NONE],
    "object-src": [CSP.NONE],
    "form-action": [CSP.SELF],
    "frame-ancestors": [CSP.NONE],
}

# Request limits (X22). Ordinary forms are small; only the two import URLs may receive a big body,
# and only from a signed-in user (UploadGateMiddleware). Raise the IMPORT_* numbers here if a real file needs it.
FORM_MAX_BYTES = 256 * 1024
IMPORT_MAX_BYTES = 50 * 1024 * 1024
IMPORT_MAX_UNZIPPED_BYTES = 300 * 1024 * 1024  # .xlsx is a zip; cap what it may unpack to (zip bombs)
IMPORT_MAX_ROWS = 200_000
IMPORT_MAX_COLUMNS = 200
COPY_MAX_ROWS = 5000  # rows shown on the copy page at once; bigger sets go through Download CSV
MAX_REQUEST_BYTES = IMPORT_MAX_BYTES + 64 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = 1
# An imported file is held in memory while it is read and is never written to disk. Django's default would put
# any upload over 2.5 MB in a temporary file, and a server stopped in the middle of an import would leave that
# copy of a lead file behind. The handler that writes such files is not installed at all.
# ponytail: one import can hold up to 50 MB of memory; fine for a household, lower IMPORT_MAX_BYTES if it is not.
FILE_UPLOAD_HANDLERS = ["django.core.files.uploadhandler.MemoryFileUploadHandler"]
FILE_UPLOAD_MAX_MEMORY_SIZE = MAX_REQUEST_BYTES  # no request body is ever bigger (BaselineSecurityMiddleware)

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Asia/Kathmandu"  # every time shown is Nepal time; the database stores UTC
USE_I18N = True
USE_TZ = True

# Private log file with secret redaction (checks 12, 35). Dev also prints errors to the console.
LOG_FILE = BASE_DIR / Path(_require("LOG_FILE")).expanduser()
if sys.argv[1:2] == ["test"]:  # the test suite's own lines do not belong in the real log
    LOG_FILE = Path(tempfile.gettempdir()) / "leadweb-tests.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "redacted": {
            "class": "leadweb.security.RedactingFormatter",
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(LOG_FILE),
            "maxBytes": 5_000_000,
            "backupCount": 5,
            "formatter": "redacted",
        },
    },
    "root": {"handlers": ["file"], "level": "INFO"},
}
