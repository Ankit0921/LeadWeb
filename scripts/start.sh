#!/bin/bash
# Start LeadWeb for everyone on the home Wi-Fi.   Run:  scripts/start.sh
# Stop: press Ctrl+C in this window, or run scripts/stop.sh from another one.
# Safe to run any number of times: the one-time setup steps are skipped once they are done.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077 # everything made here is readable by this Mac user only

LAN_IP=192.168.1.82 # this laptop's home Wi-Fi address (keep it fixed with a router DHCP reservation)
HOST_NAME=ankits-macbook-pro-5.local
PORT=8443
DATA=~/LeadWebData # live database, log and settings live here, outside the project folder
LIVE_DB="$DATA/leads.sqlite3"
export LEADWEB_ENV_FILE="$DATA/live.env"
py=.venv/bin/python

# L1: serve on the home network only. On any other Wi-Fi this address is missing and nothing starts.
if ! ifconfig | grep "inet $LAN_IP " >/dev/null; then
    echo "This laptop does not have the address $LAN_IP right now."
    echo "Join the home Wi-Fi first. If the router gave it a new address, change LAN_IP in scripts/start.sh,"
    echo "ALLOWED_HOSTS in $LEADWEB_ENV_FILE, and delete certs/lan.pem so a new certificate is made."
    exit 1
fi
if pgrep -f "gunicorn leadweb.wsgi" >/dev/null; then
    echo "LeadWeb is already running: https://$HOST_NAME:$PORT"
    exit 0
fi

mkdir -p "$DATA" certs

# One time: live settings with their own secret key (never the dev key, check 29).
if [ ! -f "$LEADWEB_ENV_FILE" ]; then
    cat >"$LEADWEB_ENV_FILE" <<EOF
DJANGO_SECRET_KEY=$($py -c "import secrets; print(secrets.token_urlsafe(50))")
DJANGO_DEBUG=0
ALLOWED_HOSTS=$HOST_NAME,$LAN_IP
DATABASE_PATH=$LIVE_DB
LOG_FILE=$DATA/leadweb.log
HSTS_SECONDS=3600
EOF
    echo "Made $LEADWEB_ENV_FILE"
fi

# One time: HTTPS certificate from this laptop's own certificate authority (mkcert).
if [ ! -f certs/lan.pem ]; then
    mkcert -cert-file certs/lan.pem -key-file certs/lan-key.pem "$HOST_NAME" "$LAN_IP"
fi
# One time, asks for the Mac password: make this laptop's own browsers trust that authority.
if [ -t 0 ] && ! security find-certificate -c mkcert /Library/Keychains/System.keychain >/dev/null 2>&1; then
    mkcert -install || echo "Skipped. This laptop's browser will show a certificate warning until 'mkcert -install' is run."
fi
# The file friends install. Only this one: rootCA-key.pem never leaves this laptop (L3).
cp "$(mkcert -CAROOT)/rootCA.pem" "$DATA/give-to-friends-rootCA.pem"

# One time: bring over what was made on this laptop (localhost:8000) before the Wi-Fi site existed.
# Only while the Wi-Fi site has no database, so nothing is ever overwritten (scripts/carry_over.py).
# If the copy fails the script stops here, before an empty Wi-Fi database could be made in its place.
if [ ! -f "$LIVE_DB" ] && [ -f dev.sqlite3 ]; then
    $py scripts/carry_over.py dev.sqlite3 "$LIVE_DB"
fi

# A copy of the Wi-Fi database before every start, so a change made by the start itself (a migration) can be undone.
# Kept in $DATA/backups under a name of its own, which no restart or daily copy replaces, the last 30 days.
if [ -f "$LIVE_DB" ] && ! $py manage.py backup --before-start; then
    echo "The backup before the start failed (the lines above say why), so LeadWeb was not started. Nothing was changed."
    exit 1
fi

$py manage.py migrate --no-input # only ever adds tables and columns
$py manage.py collectstatic --no-input >/dev/null

# One time: the first account. The password is typed here and goes nowhere else.
if [ -t 0 ] && ! $py manage.py shell -c "import sys; from django.contrib.auth import get_user_model as u; sys.exit(not u().objects.exists())" >/dev/null; then
    echo "No account yet. Make the first one (email can stay empty):"
    $py manage.py createsuperuser
fi

echo
echo "LeadWeb is ON.   Open: https://$HOST_NAME:$PORT   (or https://$LAN_IP:$PORT)"
echo "Turn it off: press Ctrl+C here."
echo
# ponytail: one process with 8 threads, so the rate-limit counters, the once-only import tokens and the log
# file have a single owner. Keep it at one process: with more, those counters would no longer be exact.
# caffeinate -s keeps the Mac awake while plugged in. 300 s lets a big import finish.
# --no-control-socket: gunicorn's local remote-control file is not needed, so it is not opened (rule 4).
exec caffeinate -s .venv/bin/gunicorn leadweb.wsgi --bind "$LAN_IP:$PORT" \
    --certfile certs/lan.pem --keyfile certs/lan-key.pem --workers 1 --threads 8 --timeout 300 --no-control-socket
