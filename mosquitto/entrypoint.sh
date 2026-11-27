#!/bin/sh
set -eu

mkdir -p /mosquitto/data
touch /mosquitto/data/passwords
collector_password_file=/mosquitto/data/collector-password
if [ ! -s "$collector_password_file" ]; then
  umask 077
  od -An -N15 -tx1 /dev/urandom | tr -d ' \n' > "$collector_password_file"
fi
# Cuenta interna persistente para el archivador; nunca se muestra en el panel.
mosquitto_passwd -b /mosquitto/data/passwords meshpulse-collector "$(cat "$collector_password_file")"
chmod 0600 /mosquitto/data/passwords
chmod 0600 "$collector_password_file"
chown -R mosquitto:mosquitto /mosquitto/data

mosquitto -c /mosquitto/config/mosquitto.conf &
broker_pid=$!

stop() {
  kill -TERM "$broker_pid" 2>/dev/null || true
  wait "$broker_pid" 2>/dev/null || true
}
trap stop INT TERM

# El panel modifica el fichero compartido. Recarga altas y rotaciones; una baja
# termina el broker para que Docker lo reinicie y expulse la sesión revocada.
(
  previous="$(sha256sum /mosquitto/data/passwords | cut -d ' ' -f 1)"
  previous_count="$(wc -l < /mosquitto/data/passwords)"
  while kill -0 "$broker_pid" 2>/dev/null; do
    sleep 2
    current="$(sha256sum /mosquitto/data/passwords | cut -d ' ' -f 1)"
    if [ "$current" != "$previous" ]; then
      previous="$current"
      current_count="$(wc -l < /mosquitto/data/passwords)"
      if [ "$current_count" -lt "$previous_count" ]; then
        # A reload does not disconnect an already authenticated client. End
        # the broker so Docker restarts the container and revocation is immediate.
        kill -TERM "$broker_pid"
      else
        kill -HUP "$broker_pid"
      fi
      previous_count="$current_count"
    fi
  done
) &

wait "$broker_pid"
