#!/bin/sh
# Start a Support Element (one per Linux server that runs Hercules).
cd "$(dirname "$0")" && exec python3 -m hmcse.se_server "$@"
