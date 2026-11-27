import json
import logging
import os
import threading
import time
import zlib
from pathlib import Path

import paho.mqtt.client as mqtt
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2

from decoder import node_id


ALLOWED_KINDS = {"map_report", "position", "telemetry", "nodeinfo", "neighborinfo"}
PUBACK_TIMEOUT_SECONDS = 10
PUBLIC_DESTINATION_OVERRIDES = {
    "meshtastic-es": {
        "host": "mqtt.meshtastic.es", "port": 1883, "tls": False, "root": "msh/EU_868",
        # La instancia española actualiza el nodo con POSITION_APP, pero no
        # refleja los MapReport reenviados aunque el broker confirme ambos
        # formatos. Se publica una posición equivalente en un canal reservado:
        # Meshview la ingiere y los gateways no la bajan a LoRa.
        "map_report_as_position": True,
    },
    "meshtastic-org": {
        "host": "mqtt.meshtastic.org", "port": 1883, "tls": False, "root": "msh/EU_868",
    },
}


class MqttForwarder:
    """Copy selected packets from owned nodes to independently configured brokers."""

    def __init__(self, config_path, state_path, local_root, logger=None):
        self.config_path = Path(config_path)
        self.state_path = Path(state_path)
        self.local_root = local_root.strip("/")
        self.log = logger or logging.getLogger("meshpulse.forwarder")
        self.modified = None
        self.config = {"destinations": {}, "rules": []}
        self.clients = {}
        self.states = {}
        self.seen = {}
        self.lock = threading.RLock()

    def refresh(self, force=False):
        try:
            modified = self.config_path.stat().st_mtime_ns
        except FileNotFoundError:
            modified = None
        if not force and modified == self.modified:
            return False
        try:
            values = json.loads(self.config_path.read_text(encoding="utf-8")) if modified else {}
        except (OSError, json.JSONDecodeError) as error:
            self.log.warning("Configuración de compartición MQTT inválida: %s", error)
            return False
        destinations = values.get("destinations", {}) if isinstance(values, dict) else {}
        rules = values.get("rules", []) if isinstance(values, dict) else []
        destinations = destinations if isinstance(destinations, dict) else {}
        rules = rules if isinstance(rules, list) else []
        destinations = {
            destination_id: destination | PUBLIC_DESTINATION_OVERRIDES.get(destination_id, {})
            for destination_id, destination in destinations.items()
            if isinstance(destination, dict)
        }
        self._replace_clients(destinations, rules)
        self.config = {
            "destinations": destinations,
            "rules": rules,
        }
        self.modified = modified
        return True

    @staticmethod
    def connection_key(destination_id, node_id):
        return f"{destination_id}:{node_id.lower()}"

    def _replace_clients(self, destinations, rules):
        replaced = {}
        with self.lock:
            replaced, self.clients = self.clients, {}
            connections = {}
            for rule in rules:
                destination_id = rule.get("destination", "")
                node_id_value = rule.get("node_id", "").lower()
                destination = destinations.get(destination_id)
                if destination and node_id_value:
                    connections[self.connection_key(destination_id, node_id_value)] = (
                        destination_id, node_id_value, destination
                    )
            self.states = {
                key: {
                    "connected": False,
                    "forwarded": self.states.get(key, {}).get("forwarded", 0),
                    "publish_timeouts": self.states.get(key, {}).get("publish_timeouts", 0),
                    "pending_puback": 0,
                }
                for key in connections
            }
            for key, (destination_id, node_id_value, destination) in connections.items():
                if not destination.get("enabled", True):
                    continue
                client = mqtt.Client(
                    mqtt.CallbackAPIVersion.VERSION2,
                    client_id=node_id_value, clean_session=True,
                )
                if destination.get("username"):
                    client.username_pw_set(destination["username"], destination.get("password", ""))
                if destination.get("tls"):
                    client.tls_set()
                client.on_connect = self._on_connect(key)
                client.on_disconnect = self._on_disconnect(key)
                client.on_connect_fail = self._on_connect_fail(key)
                client.reconnect_delay_set(2, 60)
                self.clients[key] = client
                try:
                    client.connect_async(destination["host"], int(destination.get("port", 1883)), keepalive=60)
                    client.loop_start()
                except Exception as error:
                    self._set_state(key, connected=False, error=str(error))
            self._write_state()
        # Los clientes salientes se detienen sin retener el lock: sus callbacks
        # de desconexión (on_disconnect -> _set_state) lo necesitan, y
        # loop_stop() espera a ese mismo hilo; hacerlo con el lock tomado
        # interbloquea el colector y deja de ingirir paquetes.
        for client in replaced.values():
            try:
                client.disconnect()
                client.loop_stop()
            except Exception:
                pass

    def _on_connect(self, key):
        def callback(_client, _userdata, _flags, reason_code, _properties):
            if reason_code == 0:
                self.log.info("Conectado al MQTT externo %s", key)
                self._set_state(key, connected=True, error=None)
            else:
                error = f"Conexión rechazada por el broker: {reason_code}"
                self.log.warning("%s: %s", key, error)
                self._set_state(key, connected=False, error=error)
        return callback

    def _on_connect_fail(self, key):
        def callback(_client, _userdata):
            self.log.warning("No se pudo conectar al MQTT externo %s", key)
            self._set_state(key, connected=False, error="No se pudo establecer la conexión TCP")
        return callback

    def _on_disconnect(self, key):
        def callback(_client, _userdata, _flags, reason_code, _properties):
            previous_error = self.states.get(key, {}).get("error")
            error = None if reason_code == 0 else previous_error or f"Conexión cerrada: {reason_code}"
            if error:
                self.log.warning("Desconectado del MQTT externo %s: %s", key, error)
            self._set_state(key, connected=False, error=error)
        return callback

    def _set_state(self, key, **changes):
        with self.lock:
            state = self.states.setdefault(key, {"connected": False, "forwarded": 0})
            state.update(changes)
            state["updated_at"] = time.time()
            self._write_state()

    def _write_state(self):
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
            temporary.write_text(
                json.dumps({"connections": self.states}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.chmod(0o600)
            os.replace(temporary, self.state_path)
        except OSError as error:
            self.log.warning("No se pudo guardar el estado MQTT externo: %s", error)

    def _target_message(self, destination, raw, decoded, gateway_id):
        target_root = destination["root"].strip("/")
        envelope = decoded.envelope
        if decoded.kind == "map_report":
            if destination.get("map_report_as_position"):
                report = mqtt_pb2.MapReport.FromString(envelope.packet.decoded.payload)
                position = mesh_pb2.Position(
                    latitude_i=report.latitude_i,
                    longitude_i=report.longitude_i,
                    altitude=report.altitude,
                    precision_bits=report.position_precision,
                )
                compatible = mqtt_pb2.ServiceEnvelope(
                    channel_id="_map",
                    gateway_id=gateway_id,
                )
                compatible.packet.CopyFrom(envelope.packet)
                compatible.packet.id = zlib.crc32(
                    gateway_id.encode("ascii") + position.SerializeToString()
                ) or 1
                compatible.packet.ClearField("encrypted")
                compatible.packet.decoded.portnum = portnums_pb2.POSITION_APP
                compatible.packet.decoded.payload = position.SerializeToString()
                compatible.packet.decoded.want_response = False
                return (
                    f"{target_root}/2/e/{envelope.channel_id}/{gateway_id}",
                    compatible.SerializeToString(),
                )
            return f"{target_root}/2/map/", raw
        return f"{target_root}/2/e/{envelope.channel_id}/{gateway_id}", raw

    def _wait_for_puback(self, key, result, target_topic, attempted_at):
        """Wait for the QoS 1 acknowledgement and record only confirmed delivery."""
        self._set_state(
            key,
            pending_puback=1,
            last_publish_attempt_at=attempted_at,
            last_attempted_topic=target_topic,
        )
        try:
            result.wait_for_publish(timeout=PUBACK_TIMEOUT_SECONDS)
            acknowledged = result.is_published()
        except (RuntimeError, ValueError) as error:
            self.log.warning("Error esperando PUBACK de %s: %s", key, error)
            self._set_state(
                key,
                pending_puback=0,
                publish_timeouts=self.states.get(key, {}).get("publish_timeouts", 0) + 1,
                error=f"Error esperando PUBACK: {error}",
            )
            return False

        if not acknowledged:
            self.log.warning(
                "Sin PUBACK de %s para %s tras %ss", key, target_topic, PUBACK_TIMEOUT_SECONDS
            )
            self._set_state(
                key,
                pending_puback=0,
                publish_timeouts=self.states.get(key, {}).get("publish_timeouts", 0) + 1,
                error=f"Sin PUBACK tras {PUBACK_TIMEOUT_SECONDS}s",
            )
            return False

        acknowledged_at = time.time()
        state = self.states.get(key, {})
        self._set_state(
            key,
            pending_puback=0,
            forwarded=state.get("forwarded", 0) + 1,
            last_forwarded_at=acknowledged_at,
            last_puback_at=acknowledged_at,
            last_topic=target_topic,
            error=None,
        )
        self.log.info("PUBACK confirmado por %s para %s", key, target_topic)
        return True

    def forward(self, topic, raw, decoded):
        self.refresh()
        if decoded.kind not in ALLOWED_KINDS:
            return 0
        sender = getattr(decoded.envelope.packet, "from") or 0
        if not sender:
            return 0
        sender_id = node_id(sender).lower()
        now = time.time()
        self.seen = {key: timestamp for key, timestamp in self.seen.items() if timestamp > now - 600}
        forwarded = 0
        for rule in self.config["rules"]:
            destination_id = rule.get("destination")
            if rule.get("node_id", "").lower() != sender_id or decoded.kind not in rule.get("kinds", []):
                continue
            destination = self.config["destinations"].get(destination_id)
            key = self.connection_key(destination_id, sender_id)
            client = self.clients.get(key)
            if not destination or not client or not self.states.get(key, {}).get("connected"):
                continue
            packet = decoded.envelope.packet
            dedupe_key = (destination_id, sender_id, int(packet.id), decoded.kind)
            if packet.id and dedupe_key in self.seen:
                continue
            target_topic, target_payload = self._target_message(
                destination, raw, decoded, sender_id
            )
            result = client.publish(target_topic, target_payload, qos=1, retain=False)
            if result.rc != mqtt.MQTT_ERR_SUCCESS:
                self._set_state(key, error=f"Error al publicar: {result.rc}")
                continue
            if not self._wait_for_puback(key, result, target_topic, now):
                continue
            self.seen[dedupe_key] = now
            forwarded += 1
        return forwarded

    def close(self):
        with self.lock:
            for client in self.clients.values():
                try:
                    client.disconnect()
                    client.loop_stop()
                except Exception:
                    pass
            self.clients = {}
