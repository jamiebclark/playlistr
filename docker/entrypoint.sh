#!/bin/sh
# Started as root: make DATA_DIR belong to PUID:PGID (default 99:100, Unraid's nobody:users),
# then drop to that user. Started with --user / `user:` instead: nothing to do, just run.
set -e

if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-99}"
  PGID="${PGID:-100}"
  mkdir -p "$DATA_DIR"
  chown -R "$PUID:$PGID" "$DATA_DIR"
  exec env HOME=/tmp setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
fi

exec "$@"
