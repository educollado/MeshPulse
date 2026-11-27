import logging
import os
import signal
import time
from pathlib import Path

import paho.mqtt.client as mqtt

from ack_sender import AckSender
from decoder import KeyStore, decode_message
from forwarder import MqttForwarder
from storage import Storage


logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("meshpulse.collector")

MQTT_HOST = os.environ.get("MQTT_HOST", "mqtt")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_ROOT = os.environ.get("MQTT_ROOT", "meshpulse")
MQTT_USERNAME = os.environ.get("MQTT_USERNAME", "meshpulse-collector")
PASSWORD_FILE = Path(os.environ.get("MQTT_PASSWORD_FILE", "/mosquitto-data/collector-password"))
KEYS_FILE = os.environ.get("CHANNEL_KEYS_FILE", "/app-data/channel-keys.json")
DB_FILE = os.environ.get("DATABASE_FILE", "/app-data/meshpulse.db")
DEFAULT_RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "90"))
MQTT_SHARING_FILE = os.environ.get("MQTT_SHARING_FILE", "/app-data/mqtt-sharing.json")
MQTT_SHARING_STATE_FILE = os.environ.get("MQTT_SHARING_STATE_FILE", "/app-data/mqtt-sharing-state.json")
IDENTITY_FILE = os.environ.get("MESH_SENDER_STATE_FILE", "/app-data/mesh-sender.json")

storage = Storage(DB_FILE)
keys = KeyStore(KEYS_FILE, IDENTITY_FILE, storage.public_key)
forwarder = MqttForwarder(MQTT_SHARING_FILE, MQTT_SHARING_STATE_FILE, MQTT_ROOT, log)
ack_sender = AckSender(
    IDENTITY_FILE, KEYS_FILE, MQTT_ROOT, storage.last_shared_channel, log
)
last_prune = 0
last_key_check = 0


def refresh_keys():
    global last_key_check
    if time.time() - last_key_check < 10:
        return
    last_key_check = time.time()
    if keys.reload():
        updated = storage.reprocess(decode_message, keys)
        log.info("Claves recargadas; %s paquetes históricos reprocesados", updated)


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code == 0:
        log.info("Conectado a MQTT; escuchando %s/#", MQTT_ROOT)
        storage.state(True)
        refresh_keys()
        client.subscribe(f"{MQTT_ROOT}/#", qos=1)
    else:
        message = f"MQTT rechazó la conexión: {reason_code}"
        log.error(message)
        storage.state(False, message)


def on_disconnect(client, userdata, disconnect_flags, reason_code, properties):
    storage.state(False, str(reason_code) if reason_code else None)
    log.warning("Desconectado de MQTT: %s", reason_code)


def on_message(client, userdata, message):
    global last_prune
    refresh_keys()
    try:
        decoded = decode_message(message.topic, message.payload, keys)
        storage.record(message.topic, message.payload, decoded)
        ack_sender.send_for(client, decoded)
        forwarded = forwarder.forward(message.topic, message.payload, decoded)
        log.info("%s %s %s", decoded.kind, decoded.envelope.channel_id, decoded.envelope.gateway_id)
        if forwarded:
            log.info("Paquete compartido con %s destino(s) MQTT", forwarded)
    except Exception as exc:
        log.exception("Paquete inválido en %s", message.topic)
        storage.state(True, f"{message.topic}: {exc}")
    if time.time() - last_prune > 3600:
        storage.prune(storage.retention_days(DEFAULT_RETENTION_DAYS))
        last_prune = time.time()


def main():
    while not PASSWORD_FILE.exists():
        log.info("Esperando credencial interna de MQTT")
        time.sleep(2)
    forwarder.refresh(force=True)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="meshpulse-collector", clean_session=False)
    client.username_pw_set(MQTT_USERNAME, PASSWORD_FILE.read_text(encoding="utf-8").strip())
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(1, 30)
    signal.signal(signal.SIGTERM, lambda *_: (forwarder.close(), client.disconnect()))
    Path("/app-data/collector.ready").touch()
    client.connect(MQTT_HOST, MQTT_PORT, keepalive=60)
    client.loop_forever(retry_first_connection=True)


if __name__ == "__main__":
    main()
