import os
import tempfile
import unittest
import base64
import hashlib
import struct
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2

import mesh_sender


class MeshSenderTest(unittest.TestCase):
    def test_publishes_node_info_and_encrypted_text_with_stable_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            password_file = Path(directory) / "password"
            password_file.write_text("mqtt-secret\n", encoding="utf-8")
            state_file = Path(directory) / "sender.json"
            sender = mesh_sender.MeshSender(state_file)
            environment = {
                "MQTT_HOST": "broker",
                "MQTT_PORT": "1883",
                "MQTT_ROOT": "meshpulse",
                "MQTT_PASSWORD_FILE": str(password_file),
            }
            with patch.dict(os.environ, environment), patch.object(
                mesh_sender.publish, "multiple"
            ) as publish_multiple:
                node_id = sender.send("Casa", "AQ==", "Hola desde MeshPulse", now=100000)

            messages = publish_multiple.call_args.args[0]
            self.assertEqual(len(messages), 2)
            self.assertTrue(messages[0]["topic"].endswith(f"/Casa/{node_id}"))
            self.assertEqual(messages[0]["qos"], 1)
            self.assertFalse(messages[0]["retain"])

            decoded = []
            for item in messages:
                service_envelope = mqtt_pb2.ServiceEnvelope.FromString(item["payload"])
                packet = service_envelope.packet
                key = mesh_sender.expand_psk("AQ==")
                nonce = packet.id.to_bytes(8, "little") + getattr(packet, "from").to_bytes(4, "little") + b"\0" * 4
                plaintext = Cipher(algorithms.AES(key), modes.CTR(nonce)).decryptor().update(packet.encrypted)
                decoded.append(mesh_pb2.Data.FromString(plaintext))
                self.assertEqual(service_envelope.gateway_id, node_id)
                self.assertEqual(packet.to, mesh_sender.BROADCAST_NUM)

            self.assertEqual(decoded[0].portnum, portnums_pb2.PortNum.NODEINFO_APP)
            user = mesh_pb2.User.FromString(decoded[0].payload)
            self.assertEqual((user.long_name, user.short_name, user.id), ("MeshPulse", "MP", node_id))
            self.assertEqual(len(user.public_key), 32)
            self.assertEqual(decoded[1].portnum, portnums_pb2.PortNum.TEXT_MESSAGE_APP)
            self.assertEqual(decoded[1].payload.decode(), "Hola desde MeshPulse")

            with patch.dict(os.environ, environment), patch.object(
                mesh_sender.publish, "multiple"
            ) as second_publish:
                second_id = sender.send("Casa", "AQ==", "Segundo", now=100006)
            self.assertEqual(second_id, node_id)
            self.assertEqual(len(second_publish.call_args.args[0]), 1)

    def test_rejects_oversized_and_repeated_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            password_file = Path(directory) / "password"
            password_file.write_text("mqtt-secret", encoding="utf-8")
            sender = mesh_sender.MeshSender(Path(directory) / "sender.json")
            with self.assertRaisesRegex(mesh_sender.SendError, "200 bytes"):
                sender.send("Casa", "AQ==", "á" * 101, now=100000)

            with patch.dict(os.environ, {"MQTT_PASSWORD_FILE": str(password_file)}), patch.object(
                mesh_sender.publish, "multiple"
            ):
                sender.send("Casa", "AQ==", "Primero", now=100000)
                with self.assertRaisesRegex(mesh_sender.SendError, "Espera 5 segundos"):
                    sender.send("Casa", "AQ==", "Demasiado pronto", now=100000)

    def test_direct_message_targets_one_node_and_requests_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            password_file = Path(directory) / "password"
            password_file.write_text("mqtt-secret\n", encoding="utf-8")
            sender = mesh_sender.MeshSender(Path(directory) / "sender.json")
            target_private = X25519PrivateKey.generate()
            target_public = target_private.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
            environment = {"MQTT_PASSWORD_FILE": str(password_file)}
            with patch.dict(os.environ, environment), patch.object(
                mesh_sender.publish, "multiple"
            ) as publish_multiple:
                sender.send_direct(
                    "Casa", "AQ==", 0x12345678,
                    base64.b64encode(target_public).decode(), "Privado",
                    "radio", "radio", "EC", now=100000,
                )

            published = publish_multiple.call_args.args[0]
            text_envelope = mqtt_pb2.ServiceEnvelope.FromString(published[-1]["payload"])
            self.assertEqual(text_envelope.packet.to, 0x12345678)
            self.assertTrue(text_envelope.packet.want_ack)
            self.assertTrue(text_envelope.packet.pki_encrypted)
            self.assertEqual(text_envelope.channel_id, "PKI")
            self.assertTrue(published[-1]["topic"].endswith(f"/PKI/{text_envelope.gateway_id}"))

            packet = text_envelope.packet
            shared = target_private.exchange(
                mesh_sender.X25519PublicKey.from_public_bytes(packet.public_key)
            )
            extra_nonce = packet.encrypted[-4:]
            nonce = (
                struct.pack("<I", packet.id) + extra_nonce
                + struct.pack("<I", getattr(packet, "from")) + b"\0"
            )
            plaintext = AESCCM(hashlib.sha256(shared).digest(), tag_length=8).decrypt(
                nonce, packet.encrypted[:-4], None
            )
            data = mesh_pb2.Data.FromString(plaintext)
            self.assertEqual(data.payload, b"Privado")
            # The periodic identity announcement remains a broadcast.
            info_envelope = mqtt_pb2.ServiceEnvelope.FromString(published[0]["payload"])
            self.assertEqual(info_envelope.packet.to, mesh_sender.BROADCAST_NUM)
            self.assertFalse(info_envelope.packet.want_ack)
            announced_user = mesh_pb2.User.FromString(
                mesh_pb2.Data.FromString(
                    Cipher(
                        algorithms.AES(mesh_sender.expand_psk("AQ==")),
                        modes.CTR(
                            info_envelope.packet.id.to_bytes(8, "little")
                            + getattr(info_envelope.packet, "from").to_bytes(4, "little") + b"\0" * 4
                        ),
                    ).decryptor().update(info_envelope.packet.encrypted)
                ).payload
            )
            self.assertEqual((announced_user.long_name, announced_user.short_name), ("radio", "EC"))
            self.assertEqual(announced_user.public_key, packet.public_key)


if __name__ == "__main__":
    unittest.main()
