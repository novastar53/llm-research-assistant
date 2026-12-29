#!/bin/sh
# Preferences creates one absolute link. Keep the caller's working directory and arguments.
set -eu
launcher=$0
if [ -L "$launcher" ]; then launcher=$(/usr/bin/readlink "$launcher"); fi
resources=$(CDPATH= cd -P "$(/usr/bin/dirname "$launcher")/.." && pwd -P)
if [ -x "$resources/Runtime/bin/python3.12" ]; then
    exec "$resources/Runtime/bin/python3.12" -IB -m scientist.desktop_cli "$@"
fi
checkout=$(/usr/bin/plutil -extract ScientistCheckout raw "$resources/../Info.plist") || exit 1
PATH="$resources/Agent:$checkout/.venv/bin:$PATH" exec "$checkout/.venv/bin/python" -IB -m scientist.cli "$@"
