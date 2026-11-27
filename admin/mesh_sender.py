"""Envío de mensajes Meshtastic cifrados a través del broker MQTT local."""

import base64
import fcntl
import json
import os
import secrets
import struct
import tempfile
import time
import zlib
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2
from meshtastic.util import generate_channel_hash
from paho.mqtt import publish


DEFAULT_PSK = base64.b64decode("1PG7OiApB1nwvP+rz05pAQ==")
BROADCAST_NUM = 0xFFFFFFFF
LONG_NAME = "MeshPulse"
SHORT_NAME = "MP"
MAX_TEXT_BYTES = 200
MIN_SEND_INTERVAL = 5
NODE_INFO_INTERVAL = 24 * 60 * 60


class SendError(RuntimeError):
    """Error seguro para mostrar al administrador."""


def expand_psk(encoded):
    try:
        key = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as error:
        raise SendError("La clave del canal no es Base64 válida") from error
    if len(key) == 1:
        if key[0] == 0:
            raise SendError("El canal no tiene cifrado y no se puede usar para enviar")
        expanded = bytearray(DEFAULT_PSK)
        expanded[-1] = (expanded[-1] + key[0] - 1) & 0xFF
        return bytes(expanded)
    if len(key) not in (16, 32):
        raise SendError("La PSK del canal debe contener 1, 16 o 32 bytes")
    return key


def encrypted_packet(node_num, channel, encoded_psk, data, destination_num=BROADCAST_NUM):
    key = expand_psk(encoded_psk)
    packet_id = secrets.randbits(32) or 1
    nonce = struct.pack("<QI", packet_id, node_num) + b"\x00" * 4
    encrypted = Cipher(algorithms.AES(key), modes.CTR(nonce)).encryptor().update(
        data.SerializeToString()
    )
    return mesh_pb2.MeshPacket(
        **{
            "from": node_num,
            "to": destination_num,
            "id": packet_id,
            "channel": generate_channel_hash(channel, encoded_psk),
            "hop_limit": 3,
            "hop_start": 3,
            "want_ack": destination_num != BROADCAST_NUM,
            "encrypted": encrypted,
        }
    )


def envelope(node_num, channel, encoded_psk, data, destination_num=BROADCAST_NUM):
    sender_id = f"!{node_num:08x}"
    return mqtt_pb2.ServiceEnvelope(
        packet=encrypted_packet(node_num, channel, encoded_psk, data, destination_num),
        channel_id=channel,
        gateway_id=sender_id,
    )


def text_data(message):
    return mesh_pb2.Data(
        portnum=portnums_pb2.PortNum.TEXT_MESSAGE_APP,
        payload=message.encode("utf-8"),
    )


def node_info_data(node_num, long_name=LONG_NAME, short_name=SHORT_NAME, public_key=b""):
    user = mesh_pb2.User(
        id=f"!{node_num:08x}",
        long_name=long_name[:40],
        short_name=short_name[:4],
        public_key=public_key,
    )
    return mesh_pb2.Data(
        portnum=portnums_pb2.PortNum.NODEINFO_APP,
        payload=user.SerializeToString(),
    )


class MeshSender:
    def __init__(self, state_file=None):
        self.state_file = Path(
            state_file or os.environ.get("MESH_SENDER_STATE_FILE", "/app-data/mesh-sender.json")
        )
        self.lock_file = self.state_file.with_suffix(".lock")

    def _load_state(self):
        try:
            value = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            value = {}
        if not isinstance(value, dict):
            value = {}
        value.setdefault("version", 2)
        value.setdefault("identities", {})
        return value

    @staticmethod
    def _new_identity():
        private = X25519PrivateKey.generate()
        private_bytes = private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        public_bytes = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        node_num = zlib.crc32(public_bytes) & 0xFFFFFFFF
        if node_num < 4 or node_num == BROADCAST_NUM:
            return MeshSender._new_identity()
        return {
            "node_num": node_num,
            "private_key": base64.b64encode(private_bytes).decode("ascii"),
            "public_key": base64.b64encode(public_bytes).decode("ascii"),
            "announced_channels": {},
        }

    def _identity(self, state, identity_key):
        identities = state.setdefault("identities", {})
        key = identity_key.casefold()
        identity = identities.get(key)
        try:
            valid = (
                isinstance(identity, dict)
                and 0 < int(identity["node_num"]) < BROADCAST_NUM
                and len(base64.b64decode(identity["private_key"], validate=True)) == 32
                and len(base64.b64decode(identity["public_key"], validate=True)) == 32
            )
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            identity = self._new_identity()
            identities[key] = identity
        return identity

    def _save_state(self, value):
        descriptor, temporary = tempfile.mkstemp(dir=self.state_file.parent, prefix="mesh-sender-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(value, output, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.state_file)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def delete_identity(self, identity_key):
        """Remove a deleted web account's private Meshtastic identity."""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.lock_file.touch(exist_ok=True)
        self.lock_file.chmod(0o600)
        with self.lock_file.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._load_state()
            removed = state.setdefault("identities", {}).pop(identity_key.casefold(), None)
            if removed is not None:
                self._save_state(state)
            return removed is not None

    def send(
        self, channel, encoded_psk, message, now=None, destination_num=BROADCAST_NUM,
        identity_key="meshpulse", long_name=LONG_NAME, short_name=SHORT_NAME,
    ):
        message = message.strip()
        if not message:
            raise SendError("Escribe un mensaje antes de enviarlo")
        if len(message.encode("utf-8")) > MAX_TEXT_BYTES:
            raise SendError(f"El mensaje no puede superar {MAX_TEXT_BYTES} bytes")
        if not isinstance(destination_num, int) or not 0 < destination_num <= BROADCAST_NUM:
            raise SendError("El nodo destinatario no es válido")

        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.lock_file.touch(exist_ok=True)
        self.lock_file.chmod(0o600)
        now = time.time() if now is None else now
        with self.lock_file.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._load_state()
            identity = self._identity(state, identity_key)
            elapsed = now - float(identity.get("last_sent_at", 0))
            if elapsed < MIN_SEND_INTERVAL:
                wait = max(1, int(MIN_SEND_INTERVAL - elapsed + 0.999))
                raise SendError(f"Espera {wait} segundos antes de volver a enviar")

            node_num = identity["node_num"]
            public_key = base64.b64decode(identity["public_key"])
            topic = (
                f"{os.environ.get('MQTT_ROOT', 'meshpulse').rstrip('/')}/2/e/"
                f"{channel}/!{node_num:08x}"
            )
            messages = []
            announced = identity.setdefault("announced_channels", {})
            announce = now - float(announced.get(channel.casefold(), 0)) >= NODE_INFO_INTERVAL
            if announce:
                messages.append({
                    "topic": topic,
                    "payload": envelope(
                        node_num, channel, encoded_psk,
                        node_info_data(node_num, long_name, short_name, public_key),
                    ).SerializeToString(),
                    "qos": 1,
                    "retain": False,
                })
            messages.append({
                "topic": topic,
                "payload": envelope(
                    node_num, channel, encoded_psk, text_data(message), destination_num
                ).SerializeToString(),
                "qos": 1,
                "retain": False,
            })

            self._publish(messages)

            identity["last_sent_at"] = now
            if announce:
                announced[channel.casefold()] = now
            self._save_state(state)
            return f"!{node_num:08x}"

    @staticmethod
    def _pki_payload(private_key, remote_public_key, sender_num, packet_id, plaintext):
        private = X25519PrivateKey.from_private_bytes(private_key)
        remote = X25519PublicKey.from_public_bytes(remote_public_key)
        shared = private.exchange(remote)
        digest = hashes.Hash(hashes.SHA256())
        digest.update(shared)
        session_key = digest.finalize()
        extra_nonce = secrets.token_bytes(4)
        nonce = struct.pack("<I", packet_id) + extra_nonce + struct.pack("<I", sender_num) + b"\0"
        return AESCCM(session_key, tag_length=8).encrypt(nonce, plaintext, None) + extra_nonce

    def send_direct(
        self, bootstrap_channel, encoded_psk, destination_num, destination_public_key,
        message, identity_key, long_name, short_name, now=None,
    ):
        """Send an end-to-end encrypted Meshtastic PKI message for one web identity."""
        message = message.strip()
        if not message:
            raise SendError("Escribe un mensaje antes de enviarlo")
        if len(message.encode("utf-8")) > MAX_TEXT_BYTES:
            raise SendError(f"El mensaje no puede superar {MAX_TEXT_BYTES} bytes")
        if not isinstance(destination_num, int) or not 0 < destination_num < BROADCAST_NUM:
            raise SendError("El nodo destinatario no es válido")
        try:
            remote_public = base64.b64decode(destination_public_key, validate=True)
        except (TypeError, ValueError) as error:
            raise SendError("El nodo destinatario no tiene una clave pública válida") from error
        if len(remote_public) != 32:
            raise SendError("El nodo destinatario no tiene una clave pública válida")

        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.lock_file.touch(exist_ok=True)
        self.lock_file.chmod(0o600)
        now = time.time() if now is None else now
        with self.lock_file.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._load_state()
            identity = self._identity(state, identity_key)
            elapsed = now - float(identity.get("last_sent_at", 0))
            if elapsed < MIN_SEND_INTERVAL:
                wait = max(1, int(MIN_SEND_INTERVAL - elapsed + 0.999))
                raise SendError(f"Espera {wait} segundos antes de volver a enviar")

            sender_num = identity["node_num"]
            sender_id = f"!{sender_num:08x}"
            public_key = base64.b64decode(identity["public_key"])
            private_key = base64.b64decode(identity["private_key"])
            root = os.environ.get("MQTT_ROOT", "meshpulse").rstrip("/")
            bootstrap_topic = f"{root}/2/e/{bootstrap_channel}/{sender_id}"
            direct_topic = f"{root}/2/e/PKI/{sender_id}"
            messages = []
            announced = identity.setdefault("announced_channels", {})
            if now - float(announced.get(bootstrap_channel.casefold(), 0)) >= NODE_INFO_INTERVAL:
                messages.append({
                    "topic": bootstrap_topic,
                    "payload": envelope(
                        sender_num, bootstrap_channel, encoded_psk,
                        node_info_data(sender_num, long_name, short_name, public_key),
                    ).SerializeToString(),
                    "qos": 1, "retain": False,
                })

            packet_id = secrets.randbits(32) or 1
            plaintext = text_data(message).SerializeToString()
            packet = mesh_pb2.MeshPacket(**{
                "from": sender_num,
                "to": destination_num,
                "id": packet_id,
                "channel": 0,
                "hop_limit": 3,
                "hop_start": 3,
                "want_ack": True,
                "encrypted": self._pki_payload(
                    private_key, remote_public, sender_num, packet_id, plaintext
                ),
                "pki_encrypted": True,
                "public_key": public_key,
            })
            messages.append({
                "topic": direct_topic,
                "payload": mqtt_pb2.ServiceEnvelope(
                    packet=packet, channel_id="PKI", gateway_id=sender_id
                ).SerializeToString(),
                "qos": 1, "retain": False,
            })
            self._publish(messages)
            identity["last_sent_at"] = now
            announced[bootstrap_channel.casefold()] = now
            self._save_state(state)
            return sender_id

    @staticmethod
    def _publish(messages):
        password_file = Path(
            os.environ.get("MQTT_PASSWORD_FILE", "/mosquitto-data/collector-password")
        )
        try:
            password = password_file.read_text(encoding="utf-8").strip()
            if not password:
                raise OSError("contraseña vacía")
            publish.multiple(
                messages,
                hostname=os.environ.get("MQTT_HOST", "mqtt"),
                port=int(os.environ.get("MQTT_PORT", "1883")),
                auth={
                    "username": os.environ.get("MQTT_USERNAME", "meshpulse-collector"),
                    "password": password,
                },
            )
        except Exception as error:
            raise SendError("No se pudo publicar el mensaje en MQTT") from error
