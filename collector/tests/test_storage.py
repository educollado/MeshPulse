import base64
import json
import sqlite3
import struct
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from meshtastic.protobuf import mesh_pb2, mqtt_pb2, portnums_pb2

from decoder import DecodedPacket, KeyStore, decode_message
from storage import Storage


class StorageTest(unittest.TestCase):
    def test_stores_private_conversation_owner_and_direction(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Storage(Path(directory) / "meshpulse.db")
            packet = mesh_pb2.MeshPacket(id=5, to=0x12345678, pki_encrypted=True)
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=packet, channel_id="PKI", gateway_id="!496ecc1f"
            )
            decoded = DecodedPacket(
                envelope=envelope, data=mesh_pb2.Data(), port_name="TEXT_MESSAGE_APP",
                kind="message", decrypted=True,
                details={"text": "privado", "private_user": "radio",
                         "private_peer_num": 0x496ECC1F, "direction": "incoming"},
            )
            storage.record("meshpulse/2/e/PKI/!496ecc1f", b"raw", decoded)
            self.assertEqual(
                storage.db.execute(
                    "SELECT private_user,private_peer_num,direction,text FROM messages"
                ).fetchone(),
                ("radio", 0x496ECC1F, "incoming", "privado"),
            )

    def test_pki_reply_does_not_replace_the_last_shared_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Storage(Path(directory) / "meshpulse.db")
            sender = 0x496ECC1F
            storage.db.execute(
                """INSERT INTO nodes(node_num,node_id,first_seen,last_seen,last_channel)
                   VALUES(?,?,?,?,?)""",
                (sender, "!496ecc1f", 1, 1, "Casa"),
            )
            storage.db.commit()
            packet = mesh_pb2.MeshPacket(id=6, to=0x12345678, pki_encrypted=True)
            setattr(packet, "from", sender)
            decoded = DecodedPacket(
                envelope=mqtt_pb2.ServiceEnvelope(
                    packet=packet, channel_id="PKI", gateway_id="!496ecc1f"
                ),
                data=mesh_pb2.Data(), port_name="TEXT_MESSAGE_APP", kind="message",
                decrypted=True, details={"text": "respuesta", "private_user": "radio",
                                         "private_peer_num": sender, "direction": "incoming"},
            )
            storage.record("meshpulse/2/e/PKI/!496ecc1f", b"raw", decoded)
            self.assertEqual(
                storage.db.execute(
                    "SELECT last_channel FROM nodes WHERE node_num=?", (sender,)
                ).fetchone()[0],
                "Casa",
            )
            self.assertEqual(storage.last_shared_channel(sender), "Casa")

    def test_updates_node_and_keeps_position_history(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            storage = Storage(path)
            packet = mesh_pb2.MeshPacket(id=42, rx_snr=8.25, rx_rssi=-91)
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!c1e2b614")
            decoded = DecodedPacket(
                envelope=envelope,
                data=mesh_pb2.Data(),
                port_name="POSITION_APP",
                kind="position",
                details={"position": {"latitude": 40.5, "longitude": -3.9, "altitude": 700, "precision_bits": 24}},
                decrypted=True,
            )
            storage.record("meshpulse/2/e/Casa/!c1e2b614", b"raw", decoded)
            connection = sqlite3.connect(path)
            node = connection.execute("SELECT node_id,latitude,longitude,last_gateway FROM nodes").fetchone()
            self.assertEqual(node, ("!496ecc1f", 40.5, -3.9, "!c1e2b614"))
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 1)

    def test_stores_hops_away_from_packet_route(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            storage = Storage(path)
            packet = mesh_pb2.MeshPacket(id=43, hop_start=3, hop_limit=1)
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!c1e2b614")
            decoded = DecodedPacket(
                envelope=envelope, data=mesh_pb2.Data(), port_name="NODEINFO_APP",
                kind="unknown", details={}, decrypted=True,
            )
            storage.record("meshpulse/2/e/Casa/!c1e2b614", b"raw", decoded)
            self.assertEqual(
                storage.db.execute("SELECT hop_start,hop_limit,hops_away FROM packets").fetchone(),
                (3, 1, 2),
            )

    def test_migrates_existing_packets_and_recovers_hops(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            packet = mesh_pb2.MeshPacket(id=44, hop_start=3, hop_limit=2)
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!c1e2b614")
            with sqlite3.connect(path) as connection:
                connection.executescript("""
                    CREATE TABLE packets(
                      id INTEGER PRIMARY KEY AUTOINCREMENT,received_at REAL NOT NULL,topic TEXT NOT NULL,
                      gateway_id TEXT,channel_id TEXT,sender_num INTEGER,packet_id INTEGER,port_name TEXT,
                      kind TEXT NOT NULL,decrypted INTEGER NOT NULL,error TEXT,rx_snr REAL,rx_rssi INTEGER,
                      hop_limit INTEGER,details_json TEXT NOT NULL,raw BLOB NOT NULL
                    );
                """)
                connection.execute(
                    """INSERT INTO packets(received_at,topic,gateway_id,channel_id,sender_num,packet_id,
                       port_name,kind,decrypted,hop_limit,details_json,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (1, "meshpulse/2/e/Casa/!c1e2b614", "!c1e2b614", "Casa", 0x496ECC1F,
                     44, "POSITION_APP", "position", 1, 2, "{}", envelope.SerializeToString()),
                )
            storage = Storage(path)
            self.assertEqual(
                storage.db.execute("SELECT hop_start,hops_away FROM packets").fetchone(), (3, 1)
            )

    def test_reprocesses_packet_after_key_is_added(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            key_path = Path(directory) / "keys.json"
            key_store = KeyStore(key_path)
            storage = Storage(path)
            packet = mesh_pb2.MeshPacket(id=99)
            setattr(packet, "from", 0x496ECC1F)
            data = mesh_pb2.Data(portnum=portnums_pb2.TEXT_MESSAGE_APP, payload=b"hola")
            key = bytes(range(32))
            nonce = struct.pack("<QI", packet.id, getattr(packet, "from")) + b"\0" * 4
            packet.encrypted = Cipher(algorithms.AES(key), modes.CTR(nonce)).encryptor().update(data.SerializeToString())
            envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!496ecc1f")
            raw = envelope.SerializeToString()
            initial = decode_message("meshpulse/2/e/Casa/!496ecc1f", raw, key_store)
            storage.record("meshpulse/2/e/Casa/!496ecc1f", raw, initial)
            key_path.write_text(json.dumps({"Casa": base64.b64encode(key).decode()}))
            key_store.reload()
            self.assertEqual(storage.reprocess(decode_message, key_store), 1)
            connection = sqlite3.connect(path)
            self.assertEqual(connection.execute("SELECT decrypted,kind FROM packets").fetchone(), (1, "message"))
            self.assertEqual(
                connection.execute("SELECT text,packet_id,gateway_id FROM messages").fetchone(),
                ("hola", 99, "!496ecc1f"),
            )

    def test_reprocesses_previously_unknown_neighbor_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            key_path = Path(directory) / "keys.json"
            key = bytes(range(32))
            key_path.write_text(json.dumps({"Casa": base64.b64encode(key).decode()}))
            key_store = KeyStore(key_path)
            storage = Storage(path)
            neighbor_info = mesh_pb2.NeighborInfo(node_id=0x496ECC1F)
            neighbor_info.neighbors.add(node_id=0xC1E2B614, snr=7.5)
            data = mesh_pb2.Data(
                portnum=portnums_pb2.NEIGHBORINFO_APP,
                payload=neighbor_info.SerializeToString(),
            )
            packet = mesh_pb2.MeshPacket(id=101)
            setattr(packet, "from", 0x496ECC1F)
            nonce = struct.pack("<QI", packet.id, getattr(packet, "from")) + b"\0" * 4
            packet.encrypted = Cipher(algorithms.AES(key), modes.CTR(nonce)).encryptor().update(
                data.SerializeToString()
            )
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=packet, channel_id="Casa", gateway_id="!496ecc1f"
            )
            raw = envelope.SerializeToString()
            decoded = DecodedPacket(
                envelope=envelope,
                data=data,
                port_name="NEIGHBORINFO_APP",
                kind="neighborinfo",
                details={"port": "NEIGHBORINFO_APP", "payload_size": len(data.payload)},
                decrypted=True,
            )
            storage.record("meshpulse/2/e/Casa/!496ecc1f", raw, decoded)
            self.assertEqual(storage.reprocess(decode_message, key_store), 1)
            details = json.loads(storage.db.execute("SELECT details_json FROM packets").fetchone()[0])
            self.assertEqual(details["neighbor_info"]["neighbors"][0]["node_id"], 0xC1E2B614)

    def test_prune_removes_old_channel_messages(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            storage = Storage(path)
            packet = mesh_pb2.MeshPacket(id=100)
            setattr(packet, "from", 0x496ECC1F)
            envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!496ecc1f")
            decoded = DecodedPacket(
                envelope=envelope, data=mesh_pb2.Data(), port_name="TEXT_MESSAGE_APP",
                kind="message", details={"channel": "Casa", "text": "mensaje histórico"}, decrypted=True,
            )
            storage.record("meshpulse/2/e/Casa/!496ecc1f", b"raw", decoded)
            old = time.time() - 100 * 86400
            with storage.db:
                storage.db.execute("UPDATE packets SET received_at=?", (old,))
                storage.db.execute("UPDATE messages SET received_at=?", (old,))
            storage.prune(90)
            self.assertEqual(storage.db.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 0)
            self.assertEqual(storage.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_prune_uses_persisted_retention_setting(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = Storage(Path(directory) / "meshpulse.db")
            self.assertEqual(storage.retention_days(90), 90)
            with storage.db:
                storage.db.execute(
                    "INSERT INTO settings(key,value) VALUES('retention_days','30')"
                )
            self.assertEqual(storage.retention_days(90), 30)


if __name__ == "__main__":
    unittest.main()


class RelinkTest(unittest.TestCase):
    def test_update_files_replaces_old_node_id(self):
        with tempfile.TemporaryDirectory() as directory:
            links = Path(directory) / "node-links.json"
            sharing = Path(directory) / "mqtt-sharing.json"
            links.write_text(
                '{\n  "kalamos-casa": "!925490f4"\n}\n', encoding="utf-8"
            )
            sharing.write_text(
                '{"destinations":{},"rules":[{"destination":"meshtastic-es",'
                '"node_id":"!925490f4","kinds":["telemetry"]}]}',
                encoding="utf-8",
            )
            from relink import update_files

            changed = update_files(directory, "!925490F4", "!c071cfae")

            self.assertEqual(changed, ["node-links.json", "mqtt-sharing.json"])
            self.assertEqual(json.loads(links.read_text())["kalamos-casa"], "!c071cfae")
            self.assertEqual(
                json.loads(sharing.read_text())["rules"][0]["node_id"], "!c071cfae"
            )
            # Idempotente: una segunda pasada no toca nada.
            self.assertEqual(update_files(directory, "!925490f4", "!c071cfae"), [])


class IdentityMergeTest(unittest.TestCase):
    def _nodeinfo(self, node_num, macaddr, public_key, long_name):
        packet = mesh_pb2.MeshPacket(id=100)
        setattr(packet, "from", node_num)
        envelope = mqtt_pb2.ServiceEnvelope(
            packet=packet, channel_id="Casa", gateway_id="!c1e2b614"
        )
        return DecodedPacket(
            envelope=envelope,
            data=mesh_pb2.Data(),
            port_name="NODEINFO_APP",
            kind="nodeinfo",
            details={"user": {"long_name": long_name, "short_name": long_name[:2],
                               "macaddr": macaddr, "public_key": public_key}},
            decrypted=True,
        )

    def test_merges_ghost_identity_when_node_is_reflashed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            (Path(directory) / "node-links.json").write_text(
                '{"kalamos-casa": "!00000001"}\n', encoding="utf-8"
            )
            storage = Storage(path)
            storage.record("t", b"r", self._nodeinfo(0x1, "QUJD", "AAAA", "Kalamos viejo"))
            storage.record(
                "t",
                b"r",
                DecodedPacket(
                    envelope=mqtt_pb2.ServiceEnvelope(
                        packet=mesh_pb2.MeshPacket(id=101), channel_id="Casa",
                        gateway_id="!c1e2b614"),
                    data=mesh_pb2.Data(),
                    port_name="POSITION_APP",
                    kind="position",
                    details={"position": {"latitude": 40.5, "longitude": -3.9, "precision_bits": 24}},
                    decrypted=True,
                ),
            )
            # El remitente de la posición se traslada al reescribir `from`.
            connection = sqlite3.connect(path)
            connection.execute("UPDATE packets SET sender_num=1 WHERE id=1")
            connection.execute("UPDATE nodes SET last_seen=last_seen-3600 WHERE node_num=1")
            connection.commit()
            connection.close()

            storage.record("t", b"r", self._nodeinfo(0x2, "QUJD", "AAAA", "Kalamos nuevo"))

            connection = sqlite3.connect(path)
            nodes = connection.execute("SELECT node_num,long_name FROM nodes WHERE node_num IN (1,2)").fetchall()
            self.assertEqual(nodes, [(2, "Kalamos nuevo")])
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM packets WHERE sender_num=1").fetchone()[0], 0
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0
            )
            connection.close()
            self.assertEqual(
                json.loads((Path(directory) / "node-links.json").read_text())["kalamos-casa"],
                "!00000002",
            )

    def test_does_not_merge_when_the_old_node_is_still_active(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            storage = Storage(path)
            storage.record("t", b"r", self._nodeinfo(0x1, "QUJD", "AAAA", "Original"))
            storage.record("t", b"r", self._nodeinfo(0x2, "QUJD", "AAAA", "Copia de seguridad"))
            connection = sqlite3.connect(path)
            nodes = connection.execute("SELECT node_num FROM nodes WHERE node_num IN (1,2) ORDER BY node_num").fetchall()
            self.assertEqual(nodes, [(1,), (2,)])
            connection.close()

    def test_merge_node_moves_history_and_gateway_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meshpulse.db"
            storage = Storage(path)
            packet = mesh_pb2.MeshPacket(id=7)
            setattr(packet, "from", 0x1)
            envelope = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Casa", gateway_id="!00000001")
            storage.record(
                "t", b"r",
                DecodedPacket(envelope=envelope, data=mesh_pb2.Data(), port_name="POSITION_APP",
                              kind="position",
                              details={"position": {"latitude": 40.1, "longitude": -3.1, "precision_bits": 16}},
                              decrypted=True),
            )
            packet2 = mesh_pb2.MeshPacket(id=8)
            setattr(packet2, "from", 0x2)
            envelope2 = mqtt_pb2.ServiceEnvelope(packet=packet2, channel_id="Casa", gateway_id="!00000001")
            storage.record(
                "t", b"r",
                DecodedPacket(envelope=envelope2, data=mesh_pb2.Data(), port_name="POSITION_APP",
                              kind="position",
                              details={"position": {"latitude": 40.2, "longitude": -3.2, "precision_bits": 16}},
                              decrypted=True),
            )
            self.assertTrue(storage.merge_node(0x1, 0x2))
            connection = sqlite3.connect(path)
            self.assertEqual(
                connection.execute("SELECT sender_num,gateway_id FROM packets WHERE packet_id=7").fetchall(),
                [(2, "!00000002")],
            )
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM nodes WHERE node_num=1").fetchone()[0], 0
            )
            connection.close()
            self.assertFalse(storage.merge_node(0x1, 0x2))
