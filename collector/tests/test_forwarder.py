import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import paho.mqtt.client as mqtt
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2

from decoder import DecodedPacket
from forwarder import MqttForwarder


class FakeClient:
    def __init__(self, acknowledged=True):
        self.published = []
        self.acknowledged = acknowledged
        self.waited_with = None

    def publish(self, topic, payload, qos, retain):
        self.published.append((topic, payload, qos, retain))
        client = self

        class PublishResult:
            rc = mqtt.MQTT_ERR_SUCCESS

            def wait_for_publish(self, timeout=None):
                client.waited_with = timeout

            def is_published(self):
                return client.acknowledged

        return PublishResult()


class FakeNetworkClient:
    def __init__(self, client_id):
        self.client_id = client_id
        self.connection = None
        self.started = False

    def username_pw_set(self, username, password):
        self.credentials = (username, password)

    def reconnect_delay_set(self, minimum, maximum):
        self.reconnect_delay = (minimum, maximum)

    def connect_async(self, host, port, keepalive):
        self.connection = (host, port, keepalive)

    def loop_start(self):
        self.started = True

    def disconnect(self):
        pass

    def loop_stop(self):
        pass


class JoiningDisconnectClient(FakeNetworkClient):
    """Espera en loop_stop() al hilo que ejecuta on_disconnect, como paho.

    Si _replace_clients detiene al cliente reteniendo forwarder.lock, ese
    hilo se queda esperando el lock dentro de _set_state y el join nunca
    termina: entonces el colector deja de procesar paquetes.
    """

    def __init__(self, client_id):
        super().__init__(client_id)
        self.on_disconnect = None
        self.stop_blocked = False

    def loop_stop(self):
        thread = threading.Thread(
            target=self.on_disconnect, args=(self, None, None, "Disconnected", None),
            daemon=True,
        )
        thread.start()
        thread.join(5)
        self.stop_blocked = thread.is_alive()


class ForwarderTest(unittest.TestCase):
    def test_refresh_migrates_obsolete_spanish_broker_tls_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(
                '{"destinations":{"meshtastic-es":{"host":"mqtt.meshtastic.es",'
                '"port":8883,"tls":true,"root":"msh/EU_868"}},"rules":[]}',
                encoding="utf-8",
            )
            forwarder = MqttForwarder(config_path, Path(directory) / "state.json", "meshpulse")
            forwarder.refresh(force=True)
            destination = forwarder.config["destinations"]["meshtastic-es"]
            self.assertEqual(destination["port"], 1883)
            self.assertFalse(destination["tls"])
            self.assertTrue(destination["map_report_as_position"])

    def test_forwards_only_selected_type_and_rewrites_root(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarder = MqttForwarder(
                Path(directory) / "missing.json", Path(directory) / "state.json", "meshpulse"
            )
            client = FakeClient()
            forwarder.config = {
                "destinations": {"spain": {"root": "msh/EU_868"}},
                "rules": [{
                    "node_id": "!496ecc1f", "destination": "spain",
                    "kinds": ["map_report", "telemetry"],
                }],
            }
            key = forwarder.connection_key("spain", "!496ecc1f")
            forwarder.clients = {key: client}
            forwarder.states = {key: {"connected": True, "forwarded": 0}}
            packet = mesh_pb2.MeshPacket(id=123)
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=packet, channel_id="Casa", gateway_id="!496ecc1f"
            )
            decoded = DecodedPacket(
                envelope=envelope, data=mesh_pb2.Data(), port_name="TELEMETRY_APP",
                kind="telemetry", details={}, decrypted=True,
            )
            count = forwarder.forward(
                "meshpulse/2/e/Casa/!496ecc1f", b"packet", decoded
            )
            self.assertEqual(count, 1)
            self.assertEqual(client.published[0][0], "msh/EU_868/2/e/Casa/!496ecc1f")
            self.assertEqual(client.waited_with, 10)
            self.assertEqual(forwarder.states[key]["forwarded"], 1)
            self.assertIn("last_puback_at", forwarder.states[key])
            self.assertEqual(forwarder.states[key]["pending_puback"], 0)
            self.assertEqual(forwarder.forward(
                "meshpulse/2/e/Casa/!496ecc1f", b"packet", decoded
            ), 0)

            decoded.kind = "message"
            packet.id = 124
            self.assertEqual(forwarder.forward(
                "meshpulse/2/e/Casa/!496ecc1f", b"message", decoded
            ), 0)

    def test_spanish_map_report_becomes_meshview_position_on_non_lora_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarder = MqttForwarder(
                Path(directory) / "missing.json", Path(directory) / "state.json", "meshpulse"
            )
            client = FakeClient()
            key = forwarder.connection_key("meshtastic-es", "!496ecc1f")
            forwarder.config = {
                "destinations": {"meshtastic-es": {
                    "root": "msh/EU_868", "map_report_as_position": True,
                }},
                "rules": [{
                    "node_id": "!496ecc1f", "destination": "meshtastic-es",
                    "kinds": ["map_report"],
                }],
            }
            forwarder.clients[key] = client
            forwarder.states[key] = {"connected": True, "forwarded": 0}

            report = mqtt_pb2.MapReport(
                latitude_i=404881408,
                longitude_i=-36831232,
                altitude=723,
                position_precision=14,
                has_opted_report_location=True,
            )
            packet = mesh_pb2.MeshPacket(id=0)
            setattr(packet, "from", 0x496ECC1F)
            packet.decoded.portnum = portnums_pb2.MAP_REPORT_APP
            packet.decoded.payload = report.SerializeToString()
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=packet, channel_id="SFNarrow", gateway_id="!496ecc1f"
            )
            raw = envelope.SerializeToString()
            decoded = DecodedPacket(
                envelope=envelope, data=packet.decoded, port_name="MAP_REPORT_APP",
                kind="map_report", details={}, decrypted=True,
            )

            self.assertEqual(forwarder.forward("meshpulse/2/map/", raw, decoded), 1)
            topic, payload, qos, retain = client.published[0]
            compatible = mqtt_pb2.ServiceEnvelope.FromString(payload)
            position = mesh_pb2.Position.FromString(compatible.packet.decoded.payload)
            self.assertEqual(topic, "msh/EU_868/2/e/SFNarrow/!496ecc1f")
            self.assertEqual((qos, retain), (1, False))
            self.assertEqual(compatible.channel_id, "_map")
            self.assertEqual(compatible.gateway_id, "!496ecc1f")
            self.assertNotEqual(compatible.packet.id, 0)
            self.assertEqual(compatible.packet.decoded.portnum, portnums_pb2.POSITION_APP)
            self.assertEqual(position.latitude_i, report.latitude_i)
            self.assertEqual(position.longitude_i, report.longitude_i)
            self.assertEqual(position.altitude, report.altitude)
            self.assertEqual(position.precision_bits, report.position_precision)
            self.assertEqual(envelope.channel_id, "SFNarrow")

    def test_standard_map_report_topic_is_kept_for_other_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarder = MqttForwarder(
                Path(directory) / "missing.json", Path(directory) / "state.json", "meshpulse"
            )
            packet = mesh_pb2.MeshPacket()
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=packet, channel_id="SFNarrow", gateway_id="!496ecc1f"
            )
            decoded = DecodedPacket(
                envelope=envelope, data=mesh_pb2.Data(), port_name="MAP_REPORT_APP",
                kind="map_report", details={}, decrypted=True,
            )
            raw = envelope.SerializeToString()

            self.assertEqual(
                forwarder._target_message(
                    {"root": "msh/EU_868"}, raw, decoded, "!496ecc1f"
                ),
                ("msh/EU_868/2/map/", raw),
            )

    def test_does_not_count_or_dedupe_packet_without_puback(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarder = MqttForwarder(
                Path(directory) / "missing.json", Path(directory) / "state.json", "meshpulse"
            )
            client = FakeClient(acknowledged=False)
            forwarder.config = {
                "destinations": {"spain": {"root": "msh/EU_868"}},
                "rules": [{
                    "node_id": "!496ecc1f", "destination": "spain", "kinds": ["telemetry"],
                }],
            }
            key = forwarder.connection_key("spain", "!496ecc1f")
            forwarder.clients = {key: client}
            forwarder.states = {key: {"connected": True, "forwarded": 0}}
            packet = mesh_pb2.MeshPacket(id=123)
            setattr(packet, "from", 0x496ECC1F)
            decoded = DecodedPacket(
                envelope=mqtt_pb2.ServiceEnvelope(
                    packet=packet, channel_id="Casa", gateway_id="!496ecc1f"
                ),
                data=mesh_pb2.Data(), port_name="TELEMETRY_APP", kind="telemetry",
                details={}, decrypted=True,
            )

            self.assertEqual(forwarder.forward("local", b"packet", decoded), 0)
            self.assertEqual(forwarder.states[key]["forwarded"], 0)
            self.assertEqual(forwarder.states[key]["publish_timeouts"], 1)
            self.assertEqual(forwarder.states[key]["error"], "Sin PUBACK tras 10s")
            self.assertEqual(forwarder.states[key]["pending_puback"], 0)
            self.assertEqual(forwarder.forward("local", b"packet", decoded), 0)
            self.assertEqual(len(client.published), 2)

    def test_creates_one_connection_per_destination_and_node(self):
        with tempfile.TemporaryDirectory() as directory:
            created = []

            def create_client(_api_version, client_id, clean_session):
                self.assertTrue(clean_session)
                client = FakeNetworkClient(client_id)
                created.append(client)
                return client

            forwarder = MqttForwarder(
                Path(directory) / "config.json", Path(directory) / "state.json", "meshpulse"
            )
            destinations = {
                "spain": {
                    "host": "mqtt.meshtastic.es", "port": 1883, "tls": False,
                    "username": "meshdev", "password": "large4cats", "root": "msh/EU_868",
                }
            }
            rules = [
                {"node_id": "!496ecc1f", "destination": "spain", "kinds": ["map_report"]},
                {"node_id": "!c1e2b614", "destination": "spain", "kinds": ["telemetry"]},
            ]
            with patch("forwarder.mqtt.Client", side_effect=create_client):
                forwarder._replace_clients(destinations, rules)

            self.assertEqual({client.client_id for client in created}, {"!496ecc1f", "!c1e2b614"})
            self.assertTrue(all(
                client.connection == ("mqtt.meshtastic.es", 1883, 60) and client.started
                for client in created
            ))
            self.assertEqual(
                set(forwarder.states),
                {"spain:!496ecc1f", "spain:!c1e2b614"},
            )

    def test_replacing_clients_does_not_stop_the_old_client_with_the_lock_taken(self):
        with tempfile.TemporaryDirectory() as directory:
            def create_client(_api_version, client_id, clean_session):
                return JoiningDisconnectClient(client_id)

            forwarder = MqttForwarder(
                Path(directory) / "config.json", Path(directory) / "state.json", "meshpulse"
            )
            destinations = {
                "spain": {"host": "broker.interno", "port": 1883, "root": "msh/EU_868"}
            }
            rules = [{"node_id": "!496ecc1f", "destination": "spain", "kinds": ["map_report"]}]
            with patch("forwarder.mqtt.Client", side_effect=create_client):
                forwarder._replace_clients(destinations, rules)
                old_client = next(iter(forwarder.clients.values()))
                forwarder._replace_clients(destinations, rules)
            self.assertFalse(old_client.stop_blocked)

    def test_disconnect_does_not_hide_broker_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            forwarder = MqttForwarder(
                Path(directory) / "config.json", Path(directory) / "state.json", "meshpulse"
            )
            key = "spain:!496ecc1f"
            forwarder._on_connect(key)(None, None, None, "Not authorized", None)
            forwarder._on_disconnect(key)(None, None, None, "Unspecified error", None)
            self.assertEqual(
                forwarder.states[key]["error"],
                "Conexión rechazada por el broker: Not authorized",
            )


if __name__ == "__main__":
    unittest.main()
