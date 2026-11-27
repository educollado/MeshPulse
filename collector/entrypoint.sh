#!/bin/sh
set -eu
mkdir -p /app-data
chown -R meshpulse:meshpulse /app-data
exec su-exec meshpulse:meshpulse python /app/collector.py
