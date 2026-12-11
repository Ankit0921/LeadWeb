#!/bin/bash
# Daily backup of LeadWeb's databases, on this laptop only (owner's choice, 2026-12-10). Each run keeps one copy per
# day in a "backups" folder next to each database, the last 30 days (leads/management/commands/backup.py).
# A lost or dead laptop loses these copies too.
#
#   scripts/backup.sh now       back up once, now
#   scripts/backup.sh install   back up every day at 21:00 (a macOS LaunchAgent; a run missed while the Mac slept
#                               happens when it wakes; none happens while it is switched off). It makes one run at
#                               once and says "on" only when that run worked.
#   scripts/backup.sh remove    stop the daily backup
set -euo pipefail
umask 077 # copies and the log are readable by this Mac user only

LABEL=local.leadweb.backup
PLIST=~/Library/LaunchAgents/$LABEL.plist
DATA=~/LeadWebData
LOG=$DATA/backup.log
LIVE_ENV=$DATA/live.env
py=.venv/bin/python

# A failed daily run is said on screen: nobody reads the log, and a backup that fails quietly is no backup.
failed_aloud() {
    echo "RESULT: FAILED"
    osascript -e 'display notification "The LeadWeb backup FAILED. See ~/LeadWebData/backup.log." with title "LeadWeb"' \
        >/dev/null 2>&1 || true
}

cd "$(dirname "$0")/.." || {
    failed_aloud
    exit 1
}

backup_now() {
    local failed=0
    echo "$(date '+%Y-%m-%d %H:%M') backup"
    # The laptop-only site (.env in this folder), then the Wi-Fi site once it exists. One failing does not stop the other.
    $py manage.py backup || failed=1
    if [ -f "$LIVE_ENV" ]; then
        LEADWEB_ENV_FILE="$LIVE_ENV" $py manage.py backup || failed=1
    fi
    if [ $failed = 1 ]; then
        failed_aloud
    else
        echo "RESULT: ok"
    fi
    return $failed
}

case "${1:-}" in
now)
    backup_now
    ;;
install)
    mkdir -p "$DATA" ~/Library/LaunchAgents
    cat >"$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$(pwd)/scripts/backup.sh</string><string>now</string></array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>21</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
EOF
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true # an older copy of it, if one is loaded
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    # One run now, started by launchd as every evening's will be, and a look at what it wrote. macOS may keep a job
    # that launchd starts out of ~/Documents (privacy controls): then every daily run would fail, and only here is
    # anyone watching.
    before=$(wc -l 2>/dev/null <"$LOG" || echo 0)
    launchctl kickstart -p "gui/$(id -u)/$LABEL" >/dev/null || true
    result=""
    for second in $(seq 1 600); do # a big database takes a while to copy and check
        sleep 1
        result=$(tail -n "+$((before + 1))" "$LOG" 2>/dev/null | grep '^RESULT: ' || true)
        [ -n "$result" ] && break
        state=$(launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null || true)
        if [ "$second" -ge 3 ] && [[ "$state" != *"state = running"* ]]; then
            break # it ended without a result: it could not even start
        fi
    done
    if [ "$result" != "RESULT: ok" ]; then
        launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
        rm -f "$PLIST"
        echo "The daily backup is NOT on: its first run, started the way it would run every evening, did not work."
        echo "The last lines of $LOG:"
        tail -n 6 "$LOG" 2>/dev/null || true
        echo "If they say 'Operation not permitted', macOS keeps jobs that run in the background out of ~/Documents,"
        echo "where LeadWeb is. Then the daily backup has to run from a folder outside ~/Documents."
        echo "Until it is on, back up by hand with 'scripts/backup.sh now'. 'scripts/start.sh' still backs up the"
        echo "Wi-Fi database before every start."
        exit 1
    fi
    echo "Daily backup on: every day at 21:00, and one copy was just made. Log: $LOG."
    echo "A failed run shows a notification. Turn it off: scripts/backup.sh remove"
    ;;
remove)
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Daily backup off. The copies made so far stay in the backups folders."
    ;;
*)
    echo "Use: scripts/backup.sh now | install | remove"
    exit 1
    ;;
esac
