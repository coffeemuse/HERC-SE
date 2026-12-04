#!/bin/sh
# Start the console in this container: "se" or "hmc" (or any other command).
# Configuration and data live in /data, so they survive restarts.  The console's
# output is also kept in /data/console.log, where autosetup.py finds the
# first-run setup key.
set -e
# Started as root only to let the hercules user open /dev/net/tun (OSA and CTCI
# devices; compose.yaml passes it in), then run everything as hercules.  When
# the container has NET_ADMIN (compose.yaml), the console keeps it as an
# ambient capability: the SE joins the partitions of a shared OSA-Express
# channel on a bridge.  It drops it for the Hercules processes it starts.
if [ "$(id -u)" = 0 ]; then
  if [ -c /dev/net/tun ]; then chgrp hercules /dev/net/tun && chmod 660 /dev/net/tun || true; fi
  bnd=$(awk '/^CapBnd:/ {print $2}' /proc/self/status)
  if [ $(( 0x${bnd:-0} >> 12 & 1 )) = 1 ]; then
    exec setpriv --reuid=hercules --regid=hercules --init-groups --inh-caps=+net_admin --ambient-caps=+net_admin "$0" "$@"
  fi
  exec setpriv --reuid=hercules --regid=hercules --init-groups "$0" "$@"
fi
role="${1:-se}"
case "$role" in
  se)
    shift || true
    python3 -m hmcse.se_server --port "${PORT:-9950}" --config /data/se_config.json \
         --data /data/se_data --background "${BACKGROUND:-auto}" "$@" 2>&1 | tee -a /data/console.log ;;
  hmc)
    shift || true
    python3 -m hmcse.hmc_server --port "${PORT:-9960}" --config /data/hmc_config.json "$@" 2>&1 | tee -a /data/console.log ;;
  *)
    exec "$@" ;;
esac
