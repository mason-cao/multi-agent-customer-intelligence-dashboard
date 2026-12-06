#!/bin/sh
# Start the API as the unprivileged app user.
#
# Railway mounts the data volume owned by root, which the app user could not
# write to. While still root, hand /app/data to the app user, then drop root
# for good before running the command.
set -e

if [ "$(id -u)" = "0" ]; then
  chown -R app:app /app/data
  exec setpriv --reuid=app --regid=app --init-groups "$@"
fi

exec "$@"
