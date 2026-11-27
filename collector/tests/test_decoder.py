import base64
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2, telemetry_pb2

from decoder import KeyStore, decode_message


class DecoderTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.key = bytes(range(32))
        path = Path(self.temp.name) / "keys.json"
        path.write_text(json.dumps({"Casa": base64.b64encode(self.key).decode()}))
        self.keys = KeyStore(path)

    def tearDown(self):
        self.temp.cleanup()

    def envelope(self, data):
        packet = mesh_pb2.MeshPacket()
        setattr(packet, "from", 0x496ECC1F)
        packet.id = 123456
        packet.rx_snr = 7.5
        nonce = struct.pack("<QI", packet.id, getattr(packet, "from")) + b"\0" * 4
        packet.encrypted = Cipher(algorithms.AES(self.key), modes.CTR(nonce)).encryptor().update(
            data.SerializeToString()
        )
        envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!c1e2b614")
        return envelope.SerializeToString()

    def test_decrypts_device_telemetry(self):
        telemetry = telemetry_pb2.Telemetry()
        telemetry.device_metrics.battery_level = 82
        telemetry.device_metrics.voltage = 4.12
        data = mesh_pb2.Data(portnum=portnums_pb2.TELEMETRY_APP, payload=telemetry.SerializeToString())
        decoded = decode_message("meshpulse/2/e/Casa/!c1e2b614", self.envelope(data), self.keys)
        self.assertEqual(decoded.kind, "telemetry")
        self.assertTrue(decoded.decrypted)
        self.assertEqual(decoded.details["telemetry"]["device_metrics"]["battery_level"], 82)

    def test_decodes_neighbor_info(self):
        neighbor_info = mesh_pb2.NeighborInfo(node_id=0x496ECC1F)
        neighbor = neighbor_info.neighbors.add(node_id=0xC1E2B614, snr=8.25, last_rx_time=1234)
        neighbor.node_broadcast_interval_secs = 900
        data = mesh_pb2.Data(
            portnum=portnums_pb2.NEIGHBORINFO_APP,
            payload=neighbor_info.SerializeToString(),
        )
        decoded = decode_message("meshpulse/2/e/Casa/!496ecc1f", self.envelope(data), self.keys)
        self.assertEqual(decoded.kind, "neighborinfo")
        self.assertEqual(decoded.details["neighbor_info"]["neighbors"][0]["node_id"], 0xC1E2B614)
        self.assertEqual(decoded.details["neighbor_info"]["neighbors"][0]["snr"], 8.25)

    def test_decodes_unencrypted_map_report(self):
        report = mqtt_pb2.MapReport(long_name="Nomada01", short_name="No01")
        report.latitude_i = int(40.5 * 1e7)
        report.longitude_i = int(-3.9 * 1e7)
        data = mesh_pb2.Data(portnum=portnums_pb2.MAP_REPORT_APP, payload=report.SerializeToString())
        packet = mesh_pb2.MeshPacket(decoded=data)
        setattr(packet, "from", 0x496ECC1F)
        envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="SFNarrow", gateway_id="!496ecc1f")
        decoded = decode_message("meshpulse/2/map/", envelope.SerializeToString(), self.keys)
        self.assertEqual(decoded.kind, "map_report")
        self.assertAlmostEqual(decoded.details["map_report"]["longitude"], -3.9)

    def test_pki_message_does_not_request_channel_psk(self):
        packet = mesh_pb2.MeshPacket(id=7, encrypted=b"private", pki_encrypted=True)
        setattr(packet, "from", 0x496ECC1F)
        envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="PKI", gateway_id="!496ecc1f")
        decoded = decode_message("meshpulse/2/e/PKI/!496ecc1f", envelope.SerializeToString(), self.keys)
        self.assertFalse(decoded.decrypted)
        self.assertIn("solo el nodo destinatario", decoded.error)
        self.assertNotIn("PSK", decoded.error)

    def test_decrypts_pki_reply_for_the_target_web_identity(self):
        identity_private = X25519PrivateKey.generate()
        identity_public = identity_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        remote_private = X25519PrivateKey.generate()
        remote_public = remote_private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        identity_num, remote_num = 0x12345678, 0x496ECC1F
        identity_path = Path(self.temp.name) / "identities.json"
        identity_path.write_text(json.dumps({"identities": {"radio": {
            "node_num": identity_num,
            "private_key": base64.b64encode(identity_private.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                serialization.NoEncryption(),
            )).decode(),
            "public_key": base64.b64encode(identity_public).decode(),
        }}}))
        keys = KeyStore(
            Path(self.temp.name) / "keys.json", identity_path,
            lambda node_num: base64.b64encode(remote_public).decode() if node_num == remote_num else None,
        )
        packet = mesh_pb2.MeshPacket(id=77, to=identity_num, pki_encrypted=True)
        setattr(packet, "from", remote_num)
        data = mesh_pb2.Data(portnum=portnums_pb2.TEXT_MESSAGE_APP, payload=b"respuesta privada")
        shared = remote_private.exchange(X25519PublicKey.from_public_bytes(identity_public))
        extra = b"\x01\x02\x03\x04"
        nonce = struct.pack("<I", packet.id) + extra + struct.pack("<I", remote_num) + b"\0"
        packet.encrypted = AESCCM(hashlib.sha256(shared).digest(), tag_length=8).encrypt(
            nonce, data.SerializeToString(), None
        ) + extra
        envelope = mqtt_pb2.ServiceEnvelope(
            packet=packet, channel_id="PKI", gateway_id="!496ecc1f"
        )
        decoded = decode_message(
            "meshpulse/2/e/PKI/!496ecc1f", envelope.SerializeToString(), keys
        )
        self.assertTrue(decoded.decrypted)
        self.assertEqual(decoded.details["text"], "respuesta privada")
        self.assertEqual(decoded.details["private_user"], "radio")
        self.assertEqual(decoded.details["private_peer_num"], remote_num)
        self.assertEqual(decoded.details["direction"], "incoming")


if __name__ == "__main__":
    unittest.main()
