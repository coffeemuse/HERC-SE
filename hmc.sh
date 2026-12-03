#!/bin/sh
# Start a Hardware Management Console (manages one or more SEs).
cd "$(dirname "$0")" && exec python3 -m hmcse.hmc_server "$@"
