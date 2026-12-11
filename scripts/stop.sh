#!/bin/bash
# Turn LeadWeb off (same as Ctrl+C in the window where it runs). Data stays on disk, nothing is lost.
if pkill -TERM -f "gunicorn leadweb.wsgi"; then
    echo "LeadWeb is OFF."
else
    echo "LeadWeb was not running."
fi
