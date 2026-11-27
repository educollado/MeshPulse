import base64
import hashlib
import json
import struct
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from google.protobuf.json_format import MessageToDict
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2, telemetry_pb2


DEFAULT_PSK = base64.b64decode("1PG7OiApB1nwvP+rz05pAQ==")


def node_id(number):
    return f"!{number:08x}"


def signed32(value):
    return value if value < 0x80000000 else value - 0x100000000


def coordinates(latitude_i, longitude_i):
    return signed32(latitude_i) / 1e7, signed32(longitude_i) / 1e7


def enum_name(enum_descriptor, value):
    item = enum_descriptor.values_by_number.get(value)
    return item.name if item else str(value)


def expand_psk(encoded):
    key = base64.b64decode(encoded, validate=True)
    if len(key) == 1:
        if key[0] == 0:
            return b""
        expanded = bytearray(DEFAULT_PSK)
        expanded[-1] = (expanded[-1] + key[0] - 1) & 0xFF
        return bytes(expanded)
    if len(key) not in (16, 32):
        raise ValueError("La PSK debe contener 1, 16 o 32 bytes")
    return key


class KeyStore:
    def __init__(self, path, identity_path=None, public_key_resolver=None):
        self.path = Path(path)
        self.modified = None
        self.keys = {}
        self.identity_path = Path(identity_path) if identity_path else None
        self.identity_modified = None
        self.identities = {}
        self.public_key_resolver = public_key_resolver

    def reload(self):
        try:
            modified = self.path.stat().st_mtime_ns
        except FileNotFoundError:
            self.keys = {}
            self.modified = None
            return False
        if modified == self.modified:
            return False
        values = json.loads(self.path.read_text(encoding="utf-8"))
        self.keys = {name: expand_psk(value) for name, value in values.items()}
        self.modified = modified
        return True

    def get(self, channel):
        self.reload()
        return self.keys.get(channel)

    def _reload_identities(self):
        if self.identity_path is None:
            return
        try:
            modified = self.identity_path.stat().st_mtime_ns
        except FileNotFoundError:
            self.identities = {}
            self.identity_modified = None
            return
        if modified == self.identity_modified:
            return
        try:
            values = json.loads(self.identity_path.read_text(encoding="utf-8"))
            loaded = {}
            for username, item in values.get("identities", {}).items():
                private = base64.b64decode(item.get("private_key", ""), validate=True)
                public = base64.b64decode(item.get("public_key", ""), validate=True)
                node_num = int(item.get("node_num", 0))
                if len(private) == 32 and len(public) == 32 and 0 < node_num < 0xFFFFFFFF:
                    loaded[node_num] = (username.casefold(), private, public)
            self.identities = loaded
            self.identity_modified = modified
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            self.identities = {}

    def decrypt_pki(self, packet):
        self._reload_identities()
        sender = getattr(packet, "from")
        if packet.to in self.identities:
            username, private, _ = self.identities[packet.to]
            peer_num, direction = sender, "incoming"
        elif sender in self.identities:
            username, private, _ = self.identities[sender]
            peer_num, direction = packet.to, "outgoing"
        else:
            return None

        encoded_peer = self.public_key_resolver(peer_num) if self.public_key_resolver else None
        try:
            peer_public = base64.b64decode(encoded_peer or "", validate=True)
        except (TypeError, ValueError):
            peer_public = b""
        if len(peer_public) != 32 and direction == "incoming" and len(packet.public_key) == 32:
            peer_public = bytes(packet.public_key)
        if len(peer_public) != 32 or len(packet.encrypted) <= 12:
            return None

        shared = X25519PrivateKey.from_private_bytes(private).exchange(
            X25519PublicKey.from_public_bytes(peer_public)
        )
        session_key = hashlib.sha256(shared).digest()
        extra_nonce = packet.encrypted[-4:]
        nonce = struct.pack("<I", packet.id) + extra_nonce + struct.pack("<I", sender) + b"\0"
        plaintext = AESCCM(session_key, tag_length=8).decrypt(
            nonce, packet.encrypted[:-4], None
        )
        data = mesh_pb2.Data.FromString(plaintext)
        return data, {
            "private_user": username,
            "private_peer_num": peer_num,
            "direction": direction,
        }


@dataclass
class DecodedPacket:
    envelope: object
    data: object | None
    port_name: str
    kind: str
    details: dict
    decrypted: bool
    error: str | None = None


def decrypt_data(packet, key):
    nonce = struct.pack("<QI", packet.id, getattr(packet, "from")) + b"\x00" * 4
    plaintext = Cipher(algorithms.AES(key), modes.CTR(nonce)).decryptor().update(packet.encrypted)
    data = mesh_pb2.Data()
    data.ParseFromString(plaintext)
    if data.portnum not in portnums_pb2.PortNum.DESCRIPTOR.values_by_number:
        raise ValueError("portnum desconocido tras descifrar")
    return data


def protobuf_dict(message):
    return MessageToDict(message, preserving_proto_field_name=True)


def decode_payload(data):
    port_name = enum_name(portnums_pb2.PortNum.DESCRIPTOR, data.portnum)
    details = {"port": port_name}
    kind = port_name.removesuffix("_APP").lower()

    if port_name == "TEXT_MESSAGE_APP":
        details["text"] = data.payload.decode("utf-8", errors="replace")
        kind = "message"
    elif port_name == "NODEINFO_APP":
        value = mesh_pb2.User.FromString(data.payload)
        details["user"] = protobuf_dict(value)
        details["user"]["hw_model"] = enum_name(mesh_pb2.HardwareModel.DESCRIPTOR, value.hw_model)
        kind = "nodeinfo"
    elif port_name == "POSITION_APP":
        value = mesh_pb2.Position.FromString(data.payload)
        lat, lon = coordinates(value.latitude_i, value.longitude_i)
        details["position"] = protobuf_dict(value)
        details["position"].update(latitude=lat, longitude=lon)
        kind = "position"
    elif port_name == "NEIGHBORINFO_APP":
        value = mesh_pb2.NeighborInfo.FromString(data.payload)
        details["neighbor_info"] = protobuf_dict(value)
        kind = "neighborinfo"
    elif port_name == "TELEMETRY_APP":
        value = telemetry_pb2.Telemetry.FromString(data.payload)
        details["telemetry"] = protobuf_dict(value)
        kind = "telemetry"
    elif port_name == "MAP_REPORT_APP":
        value = mqtt_pb2.MapReport.FromString(data.payload)
        lat, lon = coordinates(value.latitude_i, value.longitude_i)
        details["map_report"] = protobuf_dict(value)
        details["map_report"].update(
            latitude=lat,
            longitude=lon,
            hw_model=enum_name(mesh_pb2.HardwareModel.DESCRIPTOR, value.hw_model),
        )
        kind = "map_report"
    elif data.payload:
        details["payload_size"] = len(data.payload)
    return port_name, kind, details


def decode_message(topic, payload, key_store):
    envelope = mqtt_pb2.ServiceEnvelope.FromString(payload)
    packet = envelope.packet
    data = None
    decrypted = False
    error = None
    private_details = None

    if packet.HasField("decoded"):
        data = packet.decoded
        decrypted = True
    elif packet.encrypted:
        if packet.pki_encrypted or envelope.channel_id.upper() == "PKI":
            try:
                private = key_store.decrypt_pki(packet)
            except Exception:
                private = None
            if private:
                data, private_details = private
                decrypted = True
            else:
                private_details = None
                error = "Mensaje directo PKI: solo el nodo destinatario puede descifrarlo"
        else:
            key = key_store.get(envelope.channel_id)
            if key:
                try:
                    data = decrypt_data(packet, key)
                    decrypted = True
                except Exception as exc:
                    error = f"No se pudo descifrar: {exc}"
            else:
                error = f"Falta la PSK del canal {envelope.channel_id}"

    if data is None:
        return DecodedPacket(envelope, None, "ENCRYPTED", "encrypted", {}, False, error)
    try:
        port_name, kind, details = decode_payload(data)
        if private_details:
            details.update(private_details)
    except Exception as exc:
        port_name = enum_name(portnums_pb2.PortNum.DESCRIPTOR, data.portnum)
        kind = "decode_error"
        details = {"port": port_name, "payload_size": len(data.payload)}
        error = f"Payload no válido: {exc}"
    return DecodedPacket(envelope, data, port_name, kind, details, decrypted, error)
