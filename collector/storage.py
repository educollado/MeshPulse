import json
import logging
import sqlite3
import time
from pathlib import Path

from decoder import node_id
from meshtastic.protobuf import mqtt_pb2
from relink import hex_id, update_files

log = logging.getLogger("meshpulse.storage")

# Un reflash de firmware genera una identidad nueva; se considera el mismo nodo
# físico si otro nodo conocido comparte su macaddr o su clave pública y el
# anterior lleva más de este tiempo sin emitir.
IDENTITY_SILENCE_SECONDS = 600


SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS nodes (
  node_num INTEGER PRIMARY KEY,
  node_id TEXT NOT NULL,
  long_name TEXT,
  short_name TEXT,
  hardware TEXT,
  role TEXT,
  firmware TEXT,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  last_gateway TEXT,
  last_channel TEXT,
  last_kind TEXT,
  battery_level REAL,
  voltage REAL,
  channel_utilization REAL,
  air_util_tx REAL,
  uptime_seconds INTEGER,
  latitude REAL,
  longitude REAL,
  altitude REAL,
  position_time REAL,
  position_precision INTEGER,
  rx_snr REAL,
  rx_rssi INTEGER,
  public_key TEXT,
  macaddr TEXT
);
CREATE TABLE IF NOT EXISTS packets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  received_at REAL NOT NULL,
  topic TEXT NOT NULL,
  gateway_id TEXT,
  channel_id TEXT,
  sender_num INTEGER,
  packet_id INTEGER,
  port_name TEXT,
  kind TEXT NOT NULL,
  decrypted INTEGER NOT NULL,
  error TEXT,
  rx_snr REAL,
  rx_rssi INTEGER,
  hop_limit INTEGER,
  hop_start INTEGER,
  hops_away INTEGER,
  via_mqtt INTEGER NOT NULL DEFAULT 0,
  details_json TEXT NOT NULL,
  raw BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS packets_received ON packets(received_at DESC);
CREATE INDEX IF NOT EXISTS packets_sender ON packets(sender_num, received_at DESC);
CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node_num INTEGER NOT NULL,
  received_at REAL NOT NULL,
  latitude REAL NOT NULL,
  longitude REAL NOT NULL,
  altitude REAL,
  precision_bits INTEGER,
  source TEXT NOT NULL,
  FOREIGN KEY(node_num) REFERENCES nodes(node_num)
);
CREATE INDEX IF NOT EXISTS positions_node_time ON positions(node_num, received_at DESC);
CREATE TABLE IF NOT EXISTS telemetry (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node_num INTEGER NOT NULL,
  received_at REAL NOT NULL,
  metrics_json TEXT NOT NULL,
  FOREIGN KEY(node_num) REFERENCES nodes(node_num)
);
CREATE INDEX IF NOT EXISTS telemetry_node_time ON telemetry(node_num, received_at DESC);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  node_num INTEGER NOT NULL,
  received_at REAL NOT NULL,
  channel_id TEXT,
  text TEXT NOT NULL,
  packet_id INTEGER,
  gateway_id TEXT,
  private_user TEXT,
  private_peer_num INTEGER,
  direction TEXT,
  FOREIGN KEY(node_num) REFERENCES nodes(node_num)
);
CREATE INDEX IF NOT EXISTS messages_channel_time ON messages(channel_id, received_at DESC);
CREATE TABLE IF NOT EXISTS collector_state (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  started_at REAL,
  last_message_at REAL,
  connected INTEGER NOT NULL DEFAULT 0,
  last_error TEXT
);
INSERT OR IGNORE INTO collector_state(id, started_at, connected) VALUES(1, 0, 0);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=20)
        self.db.executescript(SCHEMA)
        self._migrate_packets()
        self._migrate_messages()
        self._migrate_nodes_identity()
        self.db.execute(
            """UPDATE packets SET error='Mensaje directo PKI: solo el nodo destinatario puede descifrarlo'
               WHERE decrypted=0 AND UPPER(channel_id)='PKI'"""
        )
        self._backfill_gateways()
        self.db.execute(
            "UPDATE collector_state SET started_at=?, connected=0, last_error=NULL WHERE id=1",
            (time.time(),),
        )
        self.db.commit()

    def _migrate_messages(self):
        """Associate historical messages with their packet and receiving gateway."""
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(messages)")}
        for name, definition in {
            "packet_id": "INTEGER", "gateway_id": "TEXT", "private_user": "TEXT",
            "private_peer_num": "INTEGER", "direction": "TEXT",
        }.items():
            if name not in columns:
                self.db.execute(f"ALTER TABLE messages ADD COLUMN {name} {definition}")
        self.db.execute(
            """UPDATE messages SET
               packet_id=COALESCE(packet_id,(SELECT p.packet_id FROM packets p
                 WHERE p.sender_num=messages.node_num AND p.received_at=messages.received_at
                 AND p.kind='message' LIMIT 1)),
               gateway_id=COALESCE(gateway_id,(SELECT p.gateway_id FROM packets p
                 WHERE p.sender_num=messages.node_num AND p.received_at=messages.received_at
                 AND p.kind='message' LIMIT 1))
               WHERE packet_id IS NULL OR gateway_id IS NULL"""
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS messages_logical_packet ON messages(channel_id, node_num, packet_id)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS messages_private_conversation "
            "ON messages(private_user, private_peer_num, received_at DESC)"
        )
        self.db.commit()

    def _migrate_packets(self):
        """Add routing metadata to existing databases and recover it from raw envelopes."""
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(packets)")}
        additions = {
            "hop_start": "INTEGER",
            "hops_away": "INTEGER",
            "via_mqtt": "INTEGER NOT NULL DEFAULT 0",
        }
        for name, definition in additions.items():
            if name not in columns:
                self.db.execute(f"ALTER TABLE packets ADD COLUMN {name} {definition}")
        rows = self.db.execute(
            "SELECT id,raw,kind FROM packets WHERE hop_start IS NULL"
        ).fetchall()
        for packet_id, raw, kind in rows:
            try:
                packet = mqtt_pb2.ServiceEnvelope.FromString(raw).packet
                hop_start, hops_away = self._routing(packet, kind)
                self.db.execute(
                    "UPDATE packets SET hop_start=?,hops_away=?,via_mqtt=? WHERE id=?",
                    (hop_start, hops_away, int(packet.via_mqtt), packet_id),
                )
            except Exception:
                continue
        self.db.commit()

    def _migrate_nodes_identity(self):
        """Añade macaddr/clave pública a bases existentes y las recupera del histórico."""
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(nodes)")}
        for name in ("public_key", "macaddr"):
            if name not in columns:
                self.db.execute(f"ALTER TABLE nodes ADD COLUMN {name} TEXT")
        for (node_num,) in self.db.execute(
            """SELECT node_num FROM nodes
               WHERE macaddr IS NULL OR macaddr='' OR public_key IS NULL OR public_key=''"""
        ).fetchall():
            latest = self.db.execute(
                """SELECT details_json FROM packets WHERE sender_num=? AND kind='nodeinfo'
                   ORDER BY received_at DESC LIMIT 1""",
                (node_num,),
            ).fetchone()
            if not latest:
                continue
            try:
                user = json.loads(latest[0]).get("user", {})
            except json.JSONDecodeError:
                continue
            self.db.execute(
                "UPDATE nodes SET macaddr=COALESCE(NULLIF(macaddr,''),?), "
                "public_key=COALESCE(NULLIF(public_key,''),?) WHERE node_num=?",
                (user.get("macaddr"), user.get("public_key"), node_num),
            )
        self.db.commit()

    @staticmethod
    def _routing(packet, kind):
        hop_start = int(packet.hop_start)
        if kind == "map_report" or hop_start <= 0:
            return hop_start, None
        return hop_start, max(0, hop_start - int(packet.hop_limit))

    def _backfill_gateways(self):
        for gateway_id, last_seen, channel_id in self.db.execute(
            """SELECT gateway_id,MAX(received_at),channel_id FROM packets
               WHERE gateway_id LIKE '!________' GROUP BY gateway_id"""
        ).fetchall():
            number = self._number_from_id(gateway_id)
            if not number:
                continue
            self.db.execute(
                """INSERT INTO nodes(node_num,node_id,first_seen,last_seen,last_gateway,last_channel,last_kind)
                   VALUES(?,?,?,?,?,?,?) ON CONFLICT(node_num) DO UPDATE SET
                   last_seen=MAX(nodes.last_seen,excluded.last_seen),last_gateway=excluded.last_gateway""",
                (number, gateway_id.lower(), last_seen, last_seen, gateway_id, channel_id, "gateway"),
            )

    def state(self, connected, error=None):
        self.db.execute(
            "UPDATE collector_state SET connected=?, last_error=? WHERE id=1",
            (int(connected), error),
        )
        self.db.commit()

    def public_key(self, node_num):
        row = self.db.execute(
            "SELECT public_key FROM nodes WHERE node_num=?", (node_num,)
        ).fetchone()
        return row[0] if row and row[0] else None

    def _merge_matching_identities(self, sender, now, user):
        """Detecta nodos reflasheados y devuelve sus migraciones (id antiguo, id nuevo)."""
        macaddr = user.get("macaddr") or ""
        public_key = user.get("public_key") or ""
        if not macaddr and not public_key:
            return []
        self.db.execute(
            "UPDATE nodes SET macaddr=COALESCE(NULLIF(macaddr,''),?),"
            "public_key=COALESCE(NULLIF(public_key,''),?) WHERE node_num=?",
            (macaddr, public_key, sender),
        )
        migrations = []
        for old_num, in self.db.execute(
            """SELECT node_num FROM nodes WHERE node_num != ?
               AND ((macaddr != '' AND macaddr=?) OR (public_key != '' AND public_key=?))
               AND last_seen < ?""",
            (sender, macaddr, public_key, now - IDENTITY_SILENCE_SECONDS),
        ).fetchall():
            if self._merge_rows(old_num, sender):
                migrations.append((hex_id(old_num), hex_id(sender)))
        return migrations

    def _merge_rows(self, old_num, new_num):
        """Traslada el histórico del nodo antiguo a su nueva identidad."""
        if old_num == new_num:
            return False
        old = self.db.execute(
            "SELECT first_seen,long_name,short_name,hardware,role,firmware FROM nodes WHERE node_num=?",
            (old_num,),
        ).fetchone()
        if old is None or self.db.execute(
            "SELECT 1 FROM nodes WHERE node_num=?", (new_num,)
        ).fetchone() is None:
            return False
        old_id, new_id = hex_id(old_num), hex_id(new_num)
        self.db.execute("UPDATE packets SET sender_num=? WHERE sender_num=?", (new_num, old_num))
        self.db.execute("UPDATE packets SET gateway_id=? WHERE gateway_id=?", (new_id, old_id))
        for table in ("positions", "telemetry", "messages"):
            self.db.execute(f"UPDATE {table} SET node_num=? WHERE node_num=?", (new_num, old_num))
        self.db.execute(
            """UPDATE nodes SET
               first_seen=MIN(first_seen,?),long_name=COALESCE(long_name,?),
               short_name=COALESCE(short_name,?),hardware=COALESCE(hardware,?),
               role=COALESCE(role,?),firmware=COALESCE(firmware,?)
               WHERE node_num=?""",
            (old[0], old[1], old[2], old[3], old[4], old[5], new_num),
        )
        self.db.execute("DELETE FROM nodes WHERE node_num=?", (old_num,))
        return True

    def merge_node(self, old_num, new_num):
        """Fusión manual de un nodo reflasheado; devuelve True si cambió algo."""
        with self.db:
            return self._merge_rows(old_num, new_num)

    def record(self, topic, raw, decoded):
        now = time.time()
        envelope = decoded.envelope
        packet = envelope.packet
        sender = getattr(packet, "from") or self._number_from_id(envelope.gateway_id)
        details = decoded.details
        details.setdefault("channel", envelope.channel_id)
        with self.db:
            self.db.execute(
                """INSERT INTO packets(received_at,topic,gateway_id,channel_id,sender_num,packet_id,
                   port_name,kind,decrypted,error,rx_snr,rx_rssi,hop_limit,hop_start,hops_away,
                   via_mqtt,details_json,raw) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    now, topic, envelope.gateway_id, envelope.channel_id, sender, packet.id,
                    decoded.port_name, decoded.kind, int(decoded.decrypted), decoded.error,
                    packet.rx_snr, packet.rx_rssi, packet.hop_limit,
                    *self._routing(packet, decoded.kind), int(packet.via_mqtt),
                    json.dumps(details, ensure_ascii=False), raw,
                ),
            )
            self.db.execute(
                """INSERT INTO nodes(node_num,node_id,first_seen,last_seen,last_gateway,last_channel,last_kind,rx_snr,rx_rssi)
                   VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(node_num) DO UPDATE SET
                   last_seen=excluded.last_seen,last_gateway=excluded.last_gateway,
                   last_channel=CASE WHEN UPPER(excluded.last_channel)='PKI'
                     THEN nodes.last_channel ELSE excluded.last_channel END,last_kind=excluded.last_kind,
                   rx_snr=excluded.rx_snr,rx_rssi=excluded.rx_rssi""",
                (sender, node_id(sender), now, now, envelope.gateway_id, envelope.channel_id,
                 decoded.kind, packet.rx_snr, packet.rx_rssi),
            )
            gateway_num = self._number_from_id(envelope.gateway_id)
            if gateway_num and gateway_num != sender:
                self.db.execute(
                    """INSERT INTO nodes(node_num,node_id,first_seen,last_seen,last_gateway,last_channel,last_kind)
                       VALUES(?,?,?,?,?,?,?) ON CONFLICT(node_num) DO UPDATE SET
                       last_seen=excluded.last_seen,last_gateway=excluded.last_gateway,
                       last_channel=CASE WHEN UPPER(excluded.last_channel)='PKI'
                         THEN nodes.last_channel ELSE excluded.last_channel END""",
                    (gateway_num, envelope.gateway_id.lower(), now, now, envelope.gateway_id,
                     envelope.channel_id, "gateway"),
                )
            migrations = self._apply_details(
                sender, now, decoded.kind, details,
                packet_id=packet.id, gateway_id=envelope.gateway_id, detect_identity=True,
            )
            self.db.execute(
                "UPDATE collector_state SET last_message_at=?, connected=1, last_error=NULL WHERE id=1",
                (now,),
            )
        for old_hex, new_hex in migrations or []:
            try:
                changed = update_files(self.path.parent, old_hex, new_hex)
            except Exception as error:
                log.error("No se pudieron actualizar los ficheros del nodo %s: %s", old_hex, error)
                continue
            log.info(
                "Nodo reflasheado: %s pasa a %s; ficheros actualizados: %s",
                old_hex, new_hex, ", ".join(changed) or "ninguno",
            )

    def last_shared_channel(self, node_num):
        """Último canal no PKI observado para poder devolver respuestas de routing."""
        row = self.db.execute(
            "SELECT last_channel FROM nodes WHERE node_num=?", (node_num,)
        ).fetchone()
        if not row or not row[0] or row[0].upper() == "PKI":
            return None
        return row[0]

    def reprocess(self, decoder, key_store, limit=10000):
        rows = self.db.execute(
            """SELECT id,topic,raw,received_at FROM packets
               WHERE decrypted=0 OR (kind='neighborinfo' AND details_json NOT LIKE '%neighbor_info%')
               ORDER BY received_at LIMIT ?""",
            (limit,),
        ).fetchall()
        updated = 0
        with self.db:
            for packet_id, topic, raw, received_at in rows:
                try:
                    decoded = decoder(topic, raw, key_store)
                except Exception:
                    continue
                if not decoded.decrypted:
                    continue
                envelope = decoded.envelope
                packet = envelope.packet
                sender = getattr(packet, "from") or self._number_from_id(envelope.gateway_id)
                decoded.details.setdefault("channel", envelope.channel_id)
                self.db.execute(
                    """UPDATE packets SET port_name=?,kind=?,decrypted=1,error=?,details_json=? WHERE id=?""",
                    (decoded.port_name, decoded.kind, decoded.error,
                     json.dumps(decoded.details, ensure_ascii=False), packet_id),
                )
                self._apply_details(
                    sender, received_at, decoded.kind, decoded.details,
                    packet_id=packet.id, gateway_id=envelope.gateway_id,
                )
                updated += 1
        return updated

    def _apply_details(self, sender, now, kind, details, packet_id=None, gateway_id=None, detect_identity=False):
        if kind == "nodeinfo":
            user = details["user"]
            self.db.execute(
                "UPDATE nodes SET long_name=?,short_name=?,hardware=?,role=? WHERE node_num=?",
                (user.get("long_name"), user.get("short_name"), user.get("hw_model"), user.get("role"), sender),
            )
            if detect_identity:
                return self._merge_matching_identities(sender, now, user)
            return None
        elif kind in ("position", "map_report"):
            position = details["position" if kind == "position" else "map_report"]
            lat, lon = position.get("latitude"), position.get("longitude")
            if lat is not None and lon is not None and (lat != 0 or lon != 0):
                altitude = position.get("altitude")
                precision = position.get("precision_bits", position.get("position_precision"))
                self.db.execute(
                    """UPDATE nodes SET latitude=?,longitude=?,altitude=?,position_time=?,
                       position_precision=? WHERE node_num=?""",
                    (lat, lon, altitude, now, precision, sender),
                )
                self.db.execute(
                    "INSERT INTO positions(node_num,received_at,latitude,longitude,altitude,precision_bits,source) VALUES(?,?,?,?,?,?,?)",
                    (sender, now, lat, lon, altitude, precision, kind),
                )
            if kind == "map_report":
                self.db.execute(
                    """UPDATE nodes SET long_name=?,short_name=?,hardware=?,role=?,firmware=? WHERE node_num=?""",
                    (position.get("long_name"), position.get("short_name"), position.get("hw_model"),
                     position.get("role"), position.get("firmware_version"), sender),
                )
        elif kind == "telemetry":
            telemetry = details["telemetry"]
            self.db.execute(
                "INSERT INTO telemetry(node_num,received_at,metrics_json) VALUES(?,?,?)",
                (sender, now, json.dumps(telemetry, ensure_ascii=False)),
            )
            metrics = telemetry.get("device_metrics", {})
            if metrics:
                self.db.execute(
                    """UPDATE nodes SET battery_level=?,voltage=?,channel_utilization=?,air_util_tx=?,uptime_seconds=?
                       WHERE node_num=?""",
                    (metrics.get("battery_level"), metrics.get("voltage"), metrics.get("channel_utilization"),
                     metrics.get("air_util_tx"), metrics.get("uptime_seconds"), sender),
                )
        elif kind == "message":
            self.db.execute(
                """INSERT INTO messages(node_num,received_at,channel_id,text,packet_id,gateway_id,
                   private_user,private_peer_num,direction) VALUES(?,?,?,?,?,?,?,?,?)""",
                (sender, now, details.get("channel"), details.get("text", ""), packet_id, gateway_id,
                 details.get("private_user"), details.get("private_peer_num"), details.get("direction")),
            )

    def retention_days(self, default=90):
        row = self.db.execute(
            "SELECT value FROM settings WHERE key='retention_days'"
        ).fetchone()
        try:
            return max(1, int(row[0])) if row else max(1, int(default))
        except (TypeError, ValueError):
            return max(1, int(default))

    def prune(self, days=None):
        days = self.retention_days() if days is None else days
        threshold = time.time() - days * 86400
        with self.db:
            for table in ("packets", "positions", "telemetry", "messages"):
                self.db.execute(f"DELETE FROM {table} WHERE received_at < ?", (threshold,))

    @staticmethod
    def _number_from_id(value):
        try:
            return int(value.lstrip("!"), 16)
        except (AttributeError, ValueError):
            return 0
