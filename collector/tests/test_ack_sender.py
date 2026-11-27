import base64
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2

from ack_sender import AckSender
from decoder import DecodedPacket


class AckSenderTest(unittest.TestCase):
    def test_confirms_incoming_private_message_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            virtual_num, peer_num = 0x12345678, 0x496ECC1F
            key = bytes(range(32))
            encoded_psk = base64.b64encode(key).decode()
            (root / "identities.json").write_text(json.dumps({"identities": {"radio": {
                "node_num": virtual_num,
            }}}))
            (root / "keys.json").write_text(json.dumps({"Casa": encoded_psk}))
            packet = mesh_pb2.MeshPacket(id=77, to=virtual_num, want_ack=True)
            setattr(packet, "from", peer_num)
            decoded = DecodedPacket(
                envelope=mqtt_pb2.ServiceEnvelope(
                    packet=packet, channel_id="PKI", gateway_id=f"!{peer_num:08x}"
                ),
                data=mesh_pb2.Data(portnum=portnums_pb2.TEXT_MESSAGE_APP),
                port_name="TEXT_MESSAGE_APP", kind="message", decrypted=True,
                details={"direction": "incoming", "private_user": "radio"},
            )
            client = Mock()
            client.publish.return_value.rc = 0
            sender = AckSender(
                root / "identities.json", root / "keys.json", "meshpulse",
                lambda node_num: "Casa" if node_num == peer_num else None, Mock(),
            )

            self.assertTrue(sender.send_for(client, decoded))
            self.assertFalse(sender.send_for(client, decoded))
            client.publish.assert_called_once()
            topic, raw = client.publish.call_args.args
            self.assertEqual(topic, f"meshpulse/2/e/Casa/!{virtual_num:08x}")
            envelope = mqtt_pb2.ServiceEnvelope.FromString(raw)
            ack = envelope.packet
            self.assertEqual(getattr(ack, "from"), virtual_num)
            self.assertEqual(ack.to, peer_num)
            self.assertTrue(ack.want_ack)
            nonce = struct.pack("<QI", ack.id, virtual_num) + b"\0" * 4
            plaintext = Cipher(algorithms.AES(key), modes.CTR(nonce)).decryptor().update(
                ack.encrypted
            )
            data = mesh_pb2.Data.FromString(plaintext)
            self.assertEqual(data.portnum, portnums_pb2.ROUTING_APP)
            self.assertEqual(data.request_id, packet.id)
            routing = mesh_pb2.Routing.FromString(data.payload)
            self.assertEqual(routing.error_reason, mesh_pb2.Routing.Error.NONE)

    def test_does_not_ack_messages_without_delivery_request(self):
        packet = mesh_pb2.MeshPacket(id=1, to=2, want_ack=False)
        setattr(packet, "from", 3)
        decoded = DecodedPacket(
            envelope=mqtt_pb2.ServiceEnvelope(packet=packet), data=mesh_pb2.Data(),
            port_name="TEXT_MESSAGE_APP", kind="message", decrypted=True,
            details={"direction": "incoming"},
        )
        sender = AckSender("missing", "missing", "meshpulse", lambda _: "Casa", Mock())
        self.assertFalse(sender.send_for(Mock(), decoded))


if __name__ == "__main__":
    unittest.main()
