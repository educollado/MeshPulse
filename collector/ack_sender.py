"""Confirmaciones Meshtastic para las identidades virtuales de MeshPulse."""

import base64
import json
import secrets
import struct
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
from meshtastic.util import generate_channel_hash


DEFAULT_PSK = base64.b64decode("1PG7OiApB1nwvP+rz05pAQ==")
ACK_CACHE_SECONDS = 10 * 60


def expand_psk(encoded):
    key = base64.b64decode(encoded, validate=True)
    if len(key) == 1:
        if key[0] == 0:
            raise ValueError("El canal no tiene cifrado")
        expanded = bytearray(DEFAULT_PSK)
        expanded[-1] = (expanded[-1] + key[0] - 1) & 0xFF
        return bytes(expanded)
    if len(key) not in (16, 32):
        raise ValueError("PSK no válida")
    return key


class AckSender:
    """Emite el ROUTING_APP ACK que emitiría una identidad Meshtastic real."""

    def __init__(self, identity_file, channel_keys_file, mqtt_root, channel_resolver, log):
        self.identity_file = Path(identity_file)
        self.channel_keys_file = Path(channel_keys_file)
        self.mqtt_root = mqtt_root.rstrip("/")
        self.channel_resolver = channel_resolver
        self.log = log
        self.sent = {}

    @staticmethod
    def _json(path):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}

    def _identity(self, node_num):
        for identity in self._json(self.identity_file).get("identities", {}).values():
            if int(identity.get("node_num", 0)) == node_num:
                return identity
        return None

    def _already_sent(self, key, now):
        self.sent = {
            item: timestamp for item, timestamp in self.sent.items()
            if now - timestamp < ACK_CACHE_SECONDS
        }
        if key in self.sent:
            return True
        self.sent[key] = now
        return False

    def send_for(self, client, decoded):
        packet = decoded.envelope.packet
        if not (
            decoded.decrypted
            and decoded.kind == "message"
            and decoded.details.get("direction") == "incoming"
            and packet.want_ack
            and packet.id
        ):
            return False

        virtual_num = int(packet.to)
        peer_num = int(getattr(packet, "from"))
        identity = self._identity(virtual_num)
        channel = self.channel_resolver(peer_num)
        encoded_psk = self._json(self.channel_keys_file).get(channel) if channel else None
        if not identity or not encoded_psk:
            self.log.warning(
                "No se puede confirmar el mensaje PKI 0x%08x: falta identidad o canal compartido",
                packet.id,
            )
            return False

        now = time.time()
        dedupe_key = (virtual_num, peer_num, int(packet.id))
        if self._already_sent(dedupe_key, now):
            return False

        try:
            key = expand_psk(encoded_psk)
            routing = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.Error.NONE)
            data = mesh_pb2.Data(
                portnum=portnums_pb2.PortNum.ROUTING_APP,
                payload=routing.SerializeToString(),
                request_id=packet.id,
            )
            ack_id = secrets.randbits(32) or 1
            nonce = struct.pack("<QI", ack_id, virtual_num) + b"\0" * 4
            encrypted = Cipher(algorithms.AES(key), modes.CTR(nonce)).encryptor().update(
                data.SerializeToString()
            )
            ack = mesh_pb2.MeshPacket(**{
                "from": virtual_num,
                "to": peer_num,
                "id": ack_id,
                "channel": generate_channel_hash(channel, encoded_psk),
                "hop_limit": 3,
                "hop_start": 3,
                "want_ack": True,
                "encrypted": encrypted,
            })
            sender_id = f"!{virtual_num:08x}"
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=ack, channel_id=channel, gateway_id=sender_id
            )
            topic = f"{self.mqtt_root}/2/e/{channel}/{sender_id}"
            result = client.publish(topic, envelope.SerializeToString(), qos=1, retain=False)
            if result.rc != 0:
                raise RuntimeError(f"MQTT rc={result.rc}")
        except Exception:
            self.sent.pop(dedupe_key, None)
            self.log.exception("No se pudo confirmar el mensaje PKI 0x%08x", packet.id)
            return False

        self.log.info(
            "ACK PKI 0x%08x enviado por %s a !%08x en %s",
            packet.id, sender_id, peer_num, channel,
        )
        return True
