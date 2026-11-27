import os
import json
import sqlite3
import subprocess
import sys
import time
import unittest
import pyotp
from meshtastic.protobuf import apponly_pb2
from types import SimpleNamespace
from unittest.mock import patch


os.environ.update(
    ADMIN_USERNAME="admin",
    ADMIN_PASSWORD="a-secure-admin-password",
    SECRET_KEY="0123456789abcdef0123456789abcdef",
    PASSWORD_FILE="/tmp/meshpulse-test-passwords",
    CHANNEL_KEYS_FILE="/tmp/meshpulse-test-channel-keys.json",
    NODE_LINKS_FILE="/tmp/meshpulse-test-node-links.json",
    NODE_OWNERS_FILE="/tmp/meshpulse-test-node-owners.json",
    FAVORITES_FILE="/tmp/meshpulse-test-favorites.json",
    MQTT_SHARING_FILE="/tmp/meshpulse-test-mqtt-sharing.json",
    MQTT_SHARING_STATE_FILE="/tmp/meshpulse-test-mqtt-sharing-state.json",
    MESH_SENDER_STATE_FILE="/tmp/meshpulse-test-mesh-sender.json",
    MQTT_PASSWORD_FILE="/tmp/meshpulse-test-mqtt-password",
    WEB_USERS_FILE="/tmp/meshpulse-test-web-users.json",
    WEB_MFA_FILE="/tmp/meshpulse-test-web-mfa.json",
    DATABASE_FILE="/tmp/meshpulse-test.db",
    NODE_BACKUP_DIR="/tmp/meshpulse-test-backups",
)

import app as application  # noqa: E402


class AdminFlowTest(unittest.TestCase):
    def setUp(self):
        application.PASSWORD_FILE.unlink(missing_ok=True)
        application.LOCK_FILE.unlink(missing_ok=True)
        application.CHANNEL_KEYS_FILE.unlink(missing_ok=True)
        application.CHANNEL_KEYS_LOCK.unlink(missing_ok=True)
        application.NODE_LINKS_FILE.unlink(missing_ok=True)
        application.NODE_LINKS_LOCK.unlink(missing_ok=True)
        application.NODE_OWNERS_FILE.unlink(missing_ok=True)
        application.NODE_OWNERS_LOCK.unlink(missing_ok=True)
        application.FAVORITES_FILE.unlink(missing_ok=True)
        application.FAVORITES_LOCK.unlink(missing_ok=True)
        application.MQTT_SHARING_FILE.unlink(missing_ok=True)
        application.MQTT_SHARING_LOCK.unlink(missing_ok=True)
        application.MQTT_SHARING_STATE_FILE.unlink(missing_ok=True)
        application.WEB_USERS_FILE.unlink(missing_ok=True)
        application.WEB_USERS_LOCK.unlink(missing_ok=True)
        application.WEB_MFA_FILE.unlink(missing_ok=True)
        application.WEB_MFA_LOCK.unlink(missing_ok=True)
        application.mesh_sender.state_file.unlink(missing_ok=True)
        application.mesh_sender.lock_file.unlink(missing_ok=True)
        application.DATABASE_FILE.unlink(missing_ok=True)
        for backup in application.BACKUP_DIR.iterdir():
            backup.unlink()
        application.PASSWORD_FILE.touch()
        application.ensure_primary_admin_record()
        self.admin_mfa_secret = pyotp.random_base32()
        application.update_mfa_records(lambda values: values.update({"admin": {
            "secret": self.admin_mfa_secret,
            "enabled": True,
            "version": "admin-mfa-version",
            "recovery_codes": [],
        }}))
        application.app.config.update(TESTING=True)
        self.client = application.app.test_client()

    def csrf(self):
        with self.client.session_transaction(base_url="https://mesh.test") as session:
            return session["csrf"]

    def login(self):
        self.client.get("/login", base_url="https://mesh.test")
        response = self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.headers["Location"], "/2fa")
        return self.client.post(
            "/2fa",
            data={"csrf": self.csrf(), "code": pyotp.TOTP(self.admin_mfa_secret).now()},
            base_url="https://mesh.test",
        )

    def test_login_and_node_lifecycle(self):
        self.assertEqual(application.app.permanent_session_lifetime.total_seconds(), 604800)
        response = self.login()
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            "/nodes",
            data={
                "csrf": self.csrf(),
                "username": "gateway-norte",
                "password": "initial-password-123",
                "confirmation": "initial-password-123",
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(application.node_users(), ["gateway-norte"])
        self.assertEqual(application.node_owners(), {"gateway-norte": "admin"})
        self.assertNotIn("initial-password-123", application.PASSWORD_FILE.read_text())

        response = self.client.post(
            "/nodes/gateway-norte/password",
            data={
                "csrf": self.csrf(),
                "username": "gateway-norte",
                "password": "rotated-password-456",
                "confirmation": "rotated-password-456",
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)

        response = self.client.post(
            "/nodes/gateway-norte/delete",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(application.node_users(), [])
        self.assertEqual(application.node_owners(), {})

    def test_users_only_manage_their_nodes_while_admin_sees_all(self):
        application.PASSWORD_FILE.write_text("radio-node:hash\nother-node:hash\n", encoding="utf-8")
        application.write_node_owners({"radio-node": "radio", "other-node": "other"})
        self.login_radio()

        page = self.client.get("/mis-nodos", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"radio-node", page.data)
        self.assertNotIn(b"other-node", page.data)
        self.assertIn(b"nodes.css?v=2", page.data)
        self.assertIn(b"hacker-theme.css?v=11", page.data)
        self.assertIn(b"COLECTOR EN ESPERA", page.data)
        node_styles = self.client.get("/static/nodes.css", base_url="https://mesh.test")
        theme_styles = self.client.get("/static/hacker-theme.css", base_url="https://mesh.test")
        self.assertIn(b".observed-section .observed-table th", theme_styles.data)
        self.assertIn(b".share-list-heading", theme_styles.data)
        self.assertIn(b"background: #0b1c15", theme_styles.data)
        self.assertIn(b".dashboard > .stat-grid span", theme_styles.data)
        self.assertIn(b"color: #b4d8c7", theme_styles.data)
        self.assertIn(b".node-favorite.is-favorite", theme_styles.data)
        self.assertIn(b"box-shadow: inset 3px 0 var(--lime)", theme_styles.data)
        self.assertIn(b".activity-filter", theme_styles.data)
        self.assertIn(b".observed-section .observed-table tbody tr", theme_styles.data)
        self.assertIn(b".observed-section .observed-table td:first-child", theme_styles.data)
        self.assertIn(b".network-node-count strong", theme_styles.data)
        self.assertIn(b".direct-messages-page .message-bubble.outgoing", theme_styles.data)
        self.assertIn(b"color: #e8fff2", theme_styles.data)
        self.assertIn(b".observed-section .observed-table thead tr", theme_styles.data)
        self.assertIn(b"border-radius: 999px", theme_styles.data)
        self.assertIn(b".mesh-node-tooltip", theme_styles.data)
        self.assertIn(b"color: #f0fff6 !important", theme_styles.data)
        self.assertIn(b"background: transparent", node_styles.data)
        self.assertIn(b".nodes-page .node-management-row:hover", theme_styles.data)
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE collector_state(
                  id INTEGER PRIMARY KEY,connected INTEGER,last_message_at REAL,last_error TEXT
                );
                INSERT INTO collector_state VALUES(1,1,10,NULL);
            """)
        active_page = self.client.get("/mis-nodos", base_url="https://mesh.test")
        self.assertIn(b"COLECTOR ACTIVO", active_page.data)
        denied = self.client.post(
            "/nodes/other-node/delete", data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        self.assertEqual(denied.status_code, 404)

        self.client = application.app.test_client()
        self.login()
        admin_page = self.client.get("/mis-nodos", base_url="https://mesh.test")
        self.assertIn(b"radio-node", admin_page.data)
        self.assertIn(b"other-node", admin_page.data)
        self.assertIn(b"Propietario: radio", admin_page.data)

        reassigned = self.client.post(
            "/nodes/other-node/owner",
            data={"csrf": self.csrf(), "owner": "radio"},
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertIn(b"Nodo other-node asignado a radio", reassigned.data)
        self.assertEqual(application.node_owners()["other-node"], "radio")

        self.client = application.app.test_client()
        self.login_radio()
        user_page = self.client.get("/nodos", base_url="https://mesh.test")
        self.assertIn(b"radio-node", user_page.data)
        self.assertIn(b"other-node", user_page.data)
        self.assertNotIn(b"Asignar usuario", user_page.data)

    def test_messaging_user_cannot_assign_nodes_to_accounts(self):
        application.PASSWORD_FILE.write_text("radio-node:hash\n", encoding="utf-8")
        application.write_node_owners({"radio-node": "radio"})
        self.login_radio()
        response = self.client.post(
            "/nodes/radio-node/owner",
            data={"csrf": self.csrf(), "owner": "admin"},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(application.node_owners()["radio-node"], "radio")

    def test_owned_node_can_be_completely_deleted(self):
        self.login()
        application.PASSWORD_FILE.write_text("gateway-norte:$7$test-hash\n")
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE nodes(
                  node_num INTEGER PRIMARY KEY,node_id TEXT,long_name TEXT,short_name TEXT,
                  first_seen REAL,last_seen REAL
                );
                CREATE TABLE packets(
                  id INTEGER PRIMARY KEY,received_at REAL,gateway_id TEXT,sender_num INTEGER,
                  hops_away INTEGER
                );
                CREATE TABLE positions(id INTEGER PRIMARY KEY,node_num INTEGER);
                CREATE TABLE telemetry(id INTEGER PRIMARY KEY,node_num INTEGER);
                CREATE TABLE messages(id INTEGER PRIMARY KEY,node_num INTEGER);
                CREATE TABLE collector_state(
                  id INTEGER PRIMARY KEY,connected INTEGER,last_message_at REAL,last_error TEXT
                );
                INSERT INTO collector_state VALUES(1,1,10,NULL);
                INSERT INTO nodes VALUES(1,'!00000001','Gateway norte','GN',1,20);
                INSERT INTO nodes VALUES(2,'!00000002','Otro nodo','ON',1,20);
                INSERT INTO packets VALUES(1,10,'!00000001',1,0);
                INSERT INTO packets VALUES(2,11,'!00000001',2,1);
                INSERT INTO packets VALUES(3,12,'!00000002',2,0);
                INSERT INTO positions VALUES(1,1);
                INSERT INTO telemetry VALUES(1,1);
                INSERT INTO messages VALUES(1,1);
            """)
        application.write_node_links({"gateway-norte": "!00000001"})
        application.write_mqtt_sharing_config({
            "destinations": {"publico": {"name": "Público"}},
            "rules": [
                {"node_id": "!00000001", "destination": "publico", "kinds": ["telemetry"]},
                {"node_id": "!00000002", "destination": "publico", "kinds": ["telemetry"]},
            ],
        })
        application.update_favorites(lambda values: values.update({
            "admin": {
                "!00000001": {"comment": "borrar", "created_at": 1},
                "!00000002": {"comment": "conservar", "created_at": 1},
            },
            "otro": {"!00000001": {"comment": "borrar también", "created_at": 1}},
        }))

        mqtt_page = self.client.get("/mqtt", base_url="https://mesh.test")
        self.assertIn(b"/nodes/gateway-norte/purge", mqtt_page.data)

        def revoke(username, _password, delete=False):
            self.assertEqual(username, "gateway-norte")
            self.assertTrue(delete)
            application.PASSWORD_FILE.write_text("")

        with patch.object(application, "change_password", side_effect=revoke):
            response = self.client.post(
                "/nodes/gateway-norte/purge",
                data={"csrf": self.csrf()},
                base_url="https://mesh.test",
                follow_redirects=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("eliminado por completo".encode(), response.data)
        self.assertEqual(application.node_users(), [])
        self.assertEqual(application.node_links(), {})
        config = application.mqtt_sharing_config()
        self.assertEqual([rule["node_id"] for rule in config["rules"]], ["!00000002"])
        self.assertIn("publico", config["destinations"])
        self.assertNotIn("!00000001", application.user_favorites("admin"))
        self.assertIn("!00000002", application.user_favorites("admin"))
        self.assertNotIn("otro", application.favorite_entries())
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            self.assertIsNone(connection.execute("SELECT 1 FROM nodes WHERE node_num=1").fetchone())
            self.assertIsNotNone(connection.execute("SELECT 1 FROM nodes WHERE node_num=2").fetchone())
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM packets").fetchone()[0], 1)
            for table in ("positions", "telemetry", "messages"):
                self.assertEqual(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_post_without_csrf_is_rejected(self):
        self.client.get("/login", base_url="https://mesh.test")
        response = self.client.post(
            "/login",
            data={"username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 400)

    def test_primary_admin_can_manage_additional_web_users(self):
        self.login()
        dashboard = self.client.get("/", base_url="https://mesh.test")
        self.assertIn(b"Usuarios", dashboard.data)

        response = self.client.post(
            "/usuarios",
            data={
                "csrf": self.csrf(),
                "username": "invitado",
                "role": "admin",
                "message_id": "IV",
                "password": "password-for-invitado",
                "confirmation": "password-for-invitado",
            },
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Usuario invitado creado", response.data)
        stored = application.web_users()["invitado"]
        self.assertNotIn("password-for-invitado", application.WEB_USERS_FILE.read_text())
        self.assertTrue(stored["password_hash"].startswith("scrypt:"))
        self.assertEqual(stored["role"], "admin")
        self.assertEqual(stored["message_id"], "IV")
        users_page = self.client.get("/usuarios", base_url="https://mesh.test")
        self.assertIn(b'/usuarios/invitado', users_page.data)
        profile = self.client.get("/usuarios/invitado", base_url="https://mesh.test")
        self.assertEqual(profile.status_code, 200)
        self.assertIn(b"Cambiar contrase\xc3\xb1a", profile.data)
        self.assertIn(b"CONFIGURACI\xc3\x93N PENDIENTE", profile.data)

        self.client.post("/logout", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.client.get("/login", base_url="https://mesh.test")
        login = self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "invitado", "password": "password-for-invitado"},
            base_url="https://mesh.test",
        )
        self.assertEqual(login.status_code, 302)
        self.assertEqual(login.headers["Location"], "/2fa/configurar")
        record = application.find_mfa_record("invitado")[1]
        enrolled = self.client.post(
            "/2fa/configurar",
            data={"csrf": self.csrf(), "code": pyotp.TOTP(record["secret"]).now()},
            base_url="https://mesh.test",
        )
        self.assertEqual(enrolled.headers["Location"], "/2fa/recuperacion")
        self.client.get("/2fa/recuperacion", base_url="https://mesh.test")
        dashboard = self.client.get("/", base_url="https://mesh.test")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"<strong>Usuarios</strong>", dashboard.data)
        self.assertEqual(self.client.get("/usuarios", base_url="https://mesh.test").status_code, 200)
        application.update_web_users(
            lambda values: values["invitado"].update(credential_version="revoked-version")
        )
        revoked = self.client.get("/", base_url="https://mesh.test")
        self.assertEqual(revoked.status_code, 302)
        self.assertEqual(revoked.headers["Location"], "/login")

    def test_primary_admin_can_rotate_and_delete_web_user(self):
        application.update_web_users(lambda values: values.update({
            "operador": {
                "password_hash": application.generate_password_hash("initial-operator-password"),
                "credential_version": "initial-version",
                "created_at": 1,
            }
        }))
        self.login()
        rotated = self.client.post(
            "/usuarios/operador/password",
            data={
                "csrf": self.csrf(),
                "password": "rotated-operator-password",
                "confirmation": "rotated-operator-password",
            },
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertIn("Contraseña de operador actualizada".encode(), rotated.data)
        self.assertTrue(application.check_password_hash(
            application.web_users()["operador"]["password_hash"], "rotated-operator-password"
        ))

        application.update_mfa_records(lambda values: values.update({"operador": {
            "secret": pyotp.random_base32(), "enabled": True, "version": "operator-mfa",
            "recovery_codes": [application.recovery_digest("ABCD-EFGH")],
            "trusted_devices": [],
        }}))
        profile = self.client.get("/usuarios/operador", base_url="https://mesh.test")
        self.assertIn(b"Anular 2FA actual", profile.data)
        reset = self.client.post(
            "/usuarios/operador/2fa/reiniciar",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        self.assertEqual(reset.headers["Location"], "/usuarios/operador")
        self.assertIsNone(application.find_mfa_record("operador")[1])

        deleted = self.client.post(
            "/usuarios/operador/eliminar",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertIn(b"Usuario operador eliminado", deleted.data)
        self.assertNotIn("operador", application.web_users())

    def test_messaging_user_only_sees_assigned_channels_and_uses_own_identity(self):
        application.write_channel_keys({
            "Casa": "MDEyMzQ1Njc4OWFiY2RlZg==",
            "Madrid": "MDEyMzQ1Njc4OWFiY2RlZw==",
        })
        secret = pyotp.random_base32()
        application.update_web_users(lambda values: values.update({"radio": {
            "password_hash": application.generate_password_hash("password-for-radio-user"),
            "credential_version": "radio-version", "created_at": 1,
            "role": "messaging", "message_id": "EC", "channels": ["Casa"],
        }}))
        application.update_mfa_records(lambda values: values.update({"radio": {
            "secret": secret, "enabled": True, "version": "radio-mfa", "recovery_codes": [],
        }}))
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login", data={"csrf": self.csrf(), "username": "radio", "password": "password-for-radio-user"},
            base_url="https://mesh.test",
        )
        logged = self.client.post(
            "/2fa", data={"csrf": self.csrf(), "code": pyotp.TOTP(secret).now()},
            base_url="https://mesh.test",
        )
        self.assertEqual(logged.headers["Location"], "/grupos")
        page = self.client.get("/grupos", base_url="https://mesh.test")
        self.assertIn(b"Casa", page.data)
        self.assertNotIn(b"Madrid", page.data)
        self.assertIn(b"Escribe como radio", page.data)
        self.assertNotIn(b"<summary>Red</summary>", page.data)
        self.assertEqual(self.client.get("/", base_url="https://mesh.test").status_code, 403)
        self.assertEqual(self.client.get("/usuarios", base_url="https://mesh.test").status_code, 403)
        with patch.object(application.mesh_sender, "send", return_value="!12345678") as sender:
            sent = self.client.post(
                "/grupos/Casa/enviar", data={"csrf": self.csrf(), "message": "Hola"},
                base_url="https://mesh.test",
            )
        self.assertEqual(sent.status_code, 302)
        sender.assert_called_once_with(
            "Casa", "MDEyMzQ1Njc4OWFiY2RlZg==", "Hola",
            identity_key="radio", long_name="radio", short_name="EC",
        )
        denied = self.client.post(
            "/grupos/Madrid/enviar", data={"csrf": self.csrf(), "message": "No permitido"},
            base_url="https://mesh.test",
        )
        self.assertEqual(denied.status_code, 404)

    def seed_node_with_messages(self):
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE nodes(
                  node_num INTEGER PRIMARY KEY,node_id TEXT,long_name TEXT,short_name TEXT,
                  hardware TEXT,role TEXT,firmware TEXT,first_seen REAL,last_seen REAL,
                  last_gateway TEXT,last_channel TEXT,last_kind TEXT,battery_level REAL,
                  voltage REAL,channel_utilization REAL,air_util_tx REAL,uptime_seconds INTEGER,
                  latitude REAL,longitude REAL,altitude REAL,position_time REAL,
                  position_precision INTEGER,rx_snr REAL,rx_rssi INTEGER,
                  public_key TEXT,macaddr TEXT
                );
                CREATE TABLE packets(
                  id INTEGER PRIMARY KEY,received_at REAL,gateway_id TEXT,channel_id TEXT,
                  sender_num INTEGER,port_name TEXT,kind TEXT,decrypted INTEGER,error TEXT,
                  rx_snr REAL,rx_rssi INTEGER,hop_limit INTEGER,hop_start INTEGER,
                  hops_away INTEGER,via_mqtt INTEGER,details_json TEXT
                );
                CREATE TABLE messages(
                  id INTEGER PRIMARY KEY,node_num INTEGER,received_at REAL,
                  channel_id TEXT,text TEXT,packet_id INTEGER,gateway_id TEXT,
                  private_user TEXT,private_peer_num INTEGER,direction TEXT
                );
                CREATE TABLE telemetry(id INTEGER PRIMARY KEY,node_num INTEGER,received_at REAL,metrics_json TEXT);
                INSERT INTO nodes(node_num,node_id,long_name,short_name,first_seen,last_seen)
                  VALUES(1,'!00000001','Nodo prueba','NP',1,20);
                INSERT INTO packets VALUES(
                  1,100,'!00000001','Casa',1,'TEXT_MESSAGE_APP','message',1,NULL,4.5,-80,3,3,NULL,1,
                  '{"text":"hola casa"}'
                );
                INSERT INTO packets VALUES(
                  2,101,'!00000001','Madrid',1,'TEXT_MESSAGE_APP','message',1,NULL,4.5,-80,3,3,NULL,1,
                  '{"text":"secreto madrid"}'
                );
                INSERT INTO messages VALUES(1,1,100,'Casa','visible en casa',10,'!00000001',NULL,NULL,NULL);
                INSERT INTO messages VALUES(2,1,101,'Madrid','secreto madrid',11,'!00000001',NULL,NULL,NULL);
            """)

    def login_radio(self, extra_permissions=()):
        secret = pyotp.random_base32()
        application.update_web_users(lambda values: values.update({"radio": {
            "password_hash": application.generate_password_hash("password-for-radio-user"),
            "credential_version": "radio-version", "created_at": 1,
            "role": "messaging", "message_id": "EC", "channels": ["Casa"],
            **{name: True for name in extra_permissions},
        }}))
        application.update_mfa_records(lambda values: values.update({"radio": {
            "secret": secret, "enabled": True, "version": "radio-mfa", "recovery_codes": [],
        }}))
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login", data={"csrf": self.csrf(), "username": "radio", "password": "password-for-radio-user"},
            base_url="https://mesh.test",
        )
        return self.client.post(
            "/2fa", data={"csrf": self.csrf(), "code": pyotp.TOTP(secret).now()},
            base_url="https://mesh.test",
        )

    def test_messaging_user_with_network_view_sees_red_but_not_admin_pages(self):
        application.write_channel_keys({
            "Casa": "MDEyMzQ1Njc4OWFiY2RlZg==",
            "Madrid": "MDEyMzQ1Njc4OWFiY2RlZw==",
        })
        self.seed_node_with_messages()
        logged = self.login_radio(("view_network",))
        self.assertEqual(logged.headers["Location"], "/grupos")

        red_page = self.client.get("/", base_url="https://mesh.test")
        self.assertEqual(red_page.status_code, 200)
        self.assertIn("Estado de la malla".encode(), red_page.data)
        self.assertIn(b"<strong>Seguridad</strong>", red_page.data)
        api_nodes = self.client.get("/api/nodes", base_url="https://mesh.test")
        self.assertEqual(api_nodes.status_code, 200)
        self.assertIn(b'"nodes"', api_nodes.data)
        self.assertEqual(self.client.get("/api/positions", base_url="https://mesh.test").status_code, 200)
        history = self.client.get("/api/nodes/!00000001/history", base_url="https://mesh.test")
        self.assertEqual(history.status_code, 200)
        groups_page = self.client.get("/grupos", base_url="https://mesh.test")
        self.assertIn(b"<summary>Red</summary>", groups_page.data)

        node_page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertEqual(node_page.status_code, 200)
        self.assertIn(b"Nodo prueba", node_page.data)
        self.assertNotIn(b"hola casa", node_page.data)
        self.assertNotIn(b"secreto madrid", node_page.data)
        self.assertNotIn("visible en casa".encode(), node_page.data)

        for denied in ("/activity", "/canales", "/mqtt", "/equipos", "/usuarios"):
            self.assertEqual(self.client.get(denied, base_url="https://mesh.test").status_code, 403)

    def test_private_message_is_only_sent_to_a_registered_mqtt_node(self):
        application.write_channel_keys({"Casa": "MDEyMzQ1Njc4OWFiY2RlZg=="})
        self.seed_node_with_messages()
        application.PASSWORD_FILE.write_text("gateway-casa:hash\n", encoding="utf-8")
        application.write_node_links({"gateway-casa": "!00000001"})
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.execute(
                "UPDATE nodes SET last_channel='Casa',public_key=? WHERE node_num=1",
                ("MDEyMzQ1Njc4OWFiY2RlZg==",),
            )
        self.login()

        node_page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertNotIn("MENSAJE PRIVADO".encode(), node_page.data)
        page = self.client.get("/mensajes?nodo=!00000001", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn("CONVERSACIONES PRIVADAS PKI".encode(), page.data)
        self.assertIn(b"Nodo prueba", page.data)
        with patch.object(application.mesh_sender, "send_direct", return_value="!12345678") as sender:
            sent = self.client.post(
                "/mensajes/!00000001/enviar",
                data={"csrf": self.csrf(), "message": "Hola nodo"},
                base_url="https://mesh.test",
            )
        self.assertEqual(sent.status_code, 302)
        self.assertEqual(sent.headers["Location"], "/mensajes?nodo=!00000001")
        sender.assert_called_once_with(
            "Casa", "MDEyMzQ1Njc4OWFiY2RlZg==", 1, "MDEyMzQ1Njc4OWFiY2RlZg==",
            "Hola nodo", "admin", "admin", "ADMI",
        )
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.execute(
                """INSERT INTO messages(node_num,received_at,channel_id,text,packet_id,gateway_id,
                   private_user,private_peer_num,direction) VALUES(?,?,?,?,?,?,?,?,?)""",
                (1, 200, "PKI", "respuesta para admin", 20, "!00000001", "admin", 1, "incoming"),
            )
            connection.execute(
                """INSERT INTO messages(node_num,received_at,channel_id,text,packet_id,gateway_id,
                   private_user,private_peer_num,direction) VALUES(?,?,?,?,?,?,?,?,?)""",
                (1, 200.1, "PKI", "respuesta para admin", 20, "!00000002", "admin", 1, "incoming"),
            )
            connection.execute(
                """INSERT INTO messages(node_num,received_at,channel_id,text,packet_id,gateway_id,
                   private_user,private_peer_num,direction) VALUES(?,?,?,?,?,?,?,?,?)""",
                (1, 201, "PKI", "secreto de otro", 21, "!00000001", "otro", 1, "incoming"),
            )
        conversation = self.client.get(
            "/mensajes?nodo=!00000001", base_url="https://mesh.test"
        )
        self.assertIn(b"respuesta para admin", conversation.data)
        self.assertEqual(conversation.data.count(b"respuesta para admin"), 1)
        self.assertIn(b"<span>1 mensaje</span>", conversation.data)
        self.assertNotIn(b"secreto de otro", conversation.data)

        application.write_node_links({})
        application.PASSWORD_FILE.write_text("otro:hash\n", encoding="utf-8")
        denied = self.client.post(
            "/mensajes/!00000001/enviar",
            data={"csrf": self.csrf(), "message": "No"},
            base_url="https://mesh.test",
        )
        self.assertEqual(denied.status_code, 404)

    def test_messaging_user_can_open_private_messages_without_network_access(self):
        self.login_radio()
        page = self.client.get("/mensajes", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Mensajes", page.data)
        self.assertNotIn(b"<summary>Red</summary>", page.data)

    def test_node_history_can_be_filtered_by_period(self):
        now = time.time()
        samples = [now - 12 * 3600, now - 2 * 86400, now - 10 * 86400, now - 40 * 86400]
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE telemetry(
                  id INTEGER PRIMARY KEY,node_num INTEGER,received_at REAL,metrics_json TEXT
                );
                CREATE TABLE packets(
                  id INTEGER PRIMARY KEY,received_at REAL,sender_num INTEGER,gateway_id TEXT,
                  rx_snr REAL,rx_rssi INTEGER
                );
                CREATE TABLE positions(
                  id INTEGER PRIMARY KEY,node_num INTEGER,received_at REAL,latitude REAL,
                  longitude REAL,altitude REAL,precision_bits INTEGER,source TEXT
                );
            """)
            for index, received_at in enumerate(samples, 1):
                connection.execute(
                    "INSERT INTO telemetry VALUES(?,?,?,?)",
                    (index, 1, received_at,
                     '{"device_metrics":{"battery_level":80,"voltage":3.95,'
                     '"channel_utilization":1.4,"air_util_tx":0.01,"uptime_seconds":65}}'),
                )
                connection.execute(
                    "INSERT INTO packets VALUES(?,?,?,?,?,?)",
                    (index, received_at, 1, "!00000002", 5.0, -90),
                )
                connection.execute(
                    "INSERT INTO positions VALUES(?,?,?,?,?,?,?,?)",
                    (index, 1, received_at, 40.0, -3.0, 600, 15, "mesh"),
                )
        self.login()

        for selected_range, expected in (("1d", 1), ("7d", 2), ("30d", 3), ("all", 4)):
            response = self.client.get(
                f"/api/nodes/!00000001/history?range={selected_range}",
                base_url="https://mesh.test",
            )
            self.assertEqual(response.status_code, 200)
            history = response.get_json()
            self.assertEqual(history["range"], selected_range)
            self.assertEqual(history["retention_days"], 90)
            self.assertEqual(len(history["telemetry"]), expected)
            self.assertEqual(history["telemetry"][0]["device_metrics"]["voltage"], 3.95)
            self.assertEqual(history["telemetry"][0]["device_metrics"]["channel_utilization"], 1.4)
            self.assertEqual(history["telemetry"][0]["device_metrics"]["air_util_tx"], 0.01)
            self.assertEqual(history["telemetry"][0]["device_metrics"]["uptime_seconds"], 65)
            self.assertEqual(len(history["signal"]), expected)
            self.assertEqual(len(history["positions"]), expected)

        invalid = self.client.get(
            "/api/nodes/!00000001/history?range=year", base_url="https://mesh.test"
        )
        self.assertEqual(invalid.status_code, 400)

    def test_messaging_user_with_network_view_and_message_permission_reads_node_messages(self):
        application.write_channel_keys({
            "Casa": "MDEyMzQ1Njc4OWFiY2RlZg==",
            "Madrid": "MDEyMzQ1Njc4OWFiY2RlZw==",
        })
        self.seed_node_with_messages()
        logged = self.login_radio(("view_network", "read_node_messages"))
        self.assertEqual(logged.headers["Location"], "/grupos")

        node_page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertEqual(node_page.status_code, 200)
        self.assertIn(b"Nodo prueba", node_page.data)
        self.assertIn(b"hola casa", node_page.data)
        self.assertNotIn("visible en casa".encode(), node_page.data)
        self.assertNotIn(b"secreto madrid", node_page.data)

    def test_messaging_user_with_device_generator_sees_generator_but_not_backups(self):
        application.write_channel_keys({"Casa": "MDEyMzQ1Njc4OWFiY2RlZg=="})
        secret = pyotp.random_base32()
        application.update_web_users(lambda values: values.update({"radio": {
            "password_hash": application.generate_password_hash("password-for-radio-user"),
            "credential_version": "radio-version", "created_at": 1,
            "role": "messaging", "message_id": "EC", "channels": ["Casa"],
            "generate_devices": True,
        }}))
        application.update_mfa_records(lambda values: values.update({"radio": {
            "secret": secret, "enabled": True, "version": "radio-mfa", "recovery_codes": [],
        }}))
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login", data={"csrf": self.csrf(), "username": "radio", "password": "password-for-radio-user"},
            base_url="https://mesh.test",
        )
        logged = self.client.post(
            "/2fa", data={"csrf": self.csrf(), "code": pyotp.TOTP(secret).now()},
            base_url="https://mesh.test",
        )
        self.assertEqual(logged.headers["Location"], "/grupos")

        generator = self.client.get("/equipos", base_url="https://mesh.test")
        self.assertEqual(generator.status_code, 200)
        self.assertIn("Generador de configuración".encode(), generator.data)
        self.assertIn(b'data-device-config', generator.data)
        self.assertIn(b'value="Casa"', generator.data)
        self.assertNotIn(b">Backups</a>", generator.data)

        channel_response = self.client.post(
            "/api/equipos/canales",
            data={
                "csrf": self.csrf(), "channels": ["Casa"], "primary": "Casa",
                "uplinks": ["Casa"], "positions": ["Casa"],
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(channel_response.status_code, 200)
        self.assertTrue(channel_response.get_json()["url"].startswith("https://meshtastic.org/e/#"))

        application.write_channel_keys({"Casa": "MDEyMzQ1Njc4OWFiY2RlZg==", "Madrid": "AQ=="})
        forbidden_channel = self.client.post(
            "/api/equipos/canales",
            data={"csrf": self.csrf(), "channels": ["Madrid"]},
            base_url="https://mesh.test",
        )
        self.assertEqual(forbidden_channel.status_code, 400)

        groups_page = self.client.get("/grupos", base_url="https://mesh.test")
        self.assertIn(b"<strong>Configurar equipo</strong>", groups_page.data)

        self.assertEqual(self.client.get("/", base_url="https://mesh.test").status_code, 403)
        self.assertEqual(self.client.get("/equipos/backups", base_url="https://mesh.test").status_code, 403)
        created = self.client.post("/equipos/backups", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.assertEqual(created.status_code, 403)
        deleted = self.client.post(
            "/equipos/backups/informe.yaml/borrar", data={"csrf": self.csrf()}, base_url="https://mesh.test"
        )
        self.assertEqual(deleted.status_code, 403)

    def test_admin_can_edit_user_role_channels_and_message_id(self):
        application.write_channel_keys({"Casa": "AQ==", "Madrid": "Ag=="})
        application.update_web_users(lambda values: values.update({"operador": {
            "password_hash": application.generate_password_hash("initial-operator-password"),
            "credential_version": "initial-version", "created_at": 1, "role": "admin",
            "message_id": "OP", "channels": [],
        }}))
        self.login()
        response = self.client.post(
            "/usuarios/operador/acceso",
            data={
                "csrf": self.csrf(), "role": "messaging", "message_id": "EC", "channels": ["Casa"],
                "view_network": "on", "read_node_messages": "on", "generate_devices": "on",
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(response.headers["Location"], "/usuarios/operador")
        stored = application.web_users()["operador"]
        self.assertEqual((stored["role"], stored["message_id"], stored["channels"]), ("messaging", "EC", ["Casa"]))
        self.assertTrue(stored["view_network"])
        self.assertTrue(stored["read_node_messages"])
        self.assertTrue(stored["generate_devices"])
        self.assertNotEqual(stored["credential_version"], "initial-version")

        removed = self.client.post(
            "/usuarios/operador/acceso",
            data={
                "csrf": self.csrf(), "role": "messaging", "message_id": "EC", "channels": ["Casa"],
                "view_network": "on",
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(removed.headers["Location"], "/usuarios/operador")
        stored = application.web_users()["operador"]
        self.assertTrue(stored["view_network"])
        self.assertFalse(stored["read_node_messages"])
        self.assertFalse(stored["generate_devices"])

        no_access = self.client.post(
            "/usuarios/operador/acceso",
            data={"csrf": self.csrf(), "role": "messaging", "message_id": "EC", "channels": ["Casa"]},
            base_url="https://mesh.test",
        )
        self.assertEqual(no_access.headers["Location"], "/usuarios/operador")
        stored = application.web_users()["operador"]
        self.assertFalse(stored["view_network"])
        self.assertFalse(stored["read_node_messages"])

    def test_message_id_must_be_unique_across_web_users(self):
        application.write_channel_keys({"Casa": "AQ=="})
        application.update_web_users(lambda values: values.update({
            "radio": {
                "password_hash": application.generate_password_hash("password-for-radio-user"),
                "credential_version": "radio-version", "created_at": 1,
                "role": "messaging", "message_id": "EC", "channels": ["Casa"],
            },
            "operador": {
                "password_hash": application.generate_password_hash("password-for-operator"),
                "credential_version": "operator-version", "created_at": 1,
                "role": "admin", "message_id": "OP", "channels": [],
            },
        }))
        self.login()

        # Crear un usuario con un ID ya usado (en minúsculas) debe rechazarse.
        duplicated = self.client.post(
            "/usuarios",
            data={
                "csrf": self.csrf(),
                "username": "invitado",
                "role": "messaging",
                "message_id": "ec",
                "channels": ["Casa"],
                "password": "password-for-invitado",
                "confirmation": "password-for-invitado",
            },
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertIn("Ese ID de mensajes ya está en uso por otro usuario".encode(), duplicated.data)
        self.assertNotIn("invitado", application.web_users())

        # Editar un usuario para ponerle el ID de otro también debe rechazarse.
        taken = self.client.post(
            "/usuarios/operador/acceso",
            data={"csrf": self.csrf(), "role": "admin", "message_id": "EC", "channels": []},
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertIn("Ese ID de mensajes ya está en uso por otro usuario".encode(), taken.data)
        self.assertEqual(application.web_users()["operador"]["message_id"], "OP")

        # Mantener el propio ID al editar debe seguir funcionando.
        kept = self.client.post(
            "/usuarios/operador/acceso",
            data={"csrf": self.csrf(), "role": "admin", "message_id": "op", "channels": []},
            base_url="https://mesh.test",
        )
        self.assertEqual(kept.headers["Location"], "/usuarios/operador")
        self.assertEqual(application.web_users()["operador"]["message_id"], "OP")

        # Tras eliminar al usuario que usaba un ID, otro puede reclamarlo.
        self.client.post("/usuarios/radio/eliminar", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        reclaimed = self.client.post(
            "/usuarios",
            data={
                "csrf": self.csrf(),
                "username": "invitado",
                "role": "messaging",
                "message_id": "EC",
                "channels": ["Casa"],
                "password": "password-for-invitado",
                "confirmation": "password-for-invitado",
            },
            base_url="https://mesh.test",
            follow_redirects=True,
        )
        self.assertIn(b"Usuario invitado creado", reclaimed.data)
        self.assertEqual(application.web_users()["invitado"]["message_id"], "EC")

    def test_primary_admin_is_migrated_and_can_set_message_id(self):
        self.login()
        _, record = application.find_web_user("admin")
        self.assertIsNotNone(record)
        self.assertEqual(record["role"], "admin")
        self.assertTrue(record.get("primary"))
        self.assertTrue(application.check_password_hash(record["password_hash"], "a-secure-admin-password"))

        # El admin principal no aparece como usuario adicional, pero tiene ficha editable.
        users_page = self.client.get("/usuarios", base_url="https://mesh.test")
        self.assertIn(b"Administrador principal", users_page.data)
        self.assertIn(b"/usuarios/admin", users_page.data)
        profile = self.client.get("/usuarios/admin", base_url="https://mesh.test")
        self.assertEqual(profile.status_code, 200)

        # El admin principal no puede eliminarse desde la web.
        deleted = self.client.post("/usuarios/admin/eliminar", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.assertEqual(deleted.status_code, 400)
        self.assertIn("admin", application.web_users())

        # Puede configurar su propio ID de mensajes desde su ficha.
        response = self.client.post(
            "/usuarios/admin/acceso",
            data={"csrf": self.csrf(), "role": "admin", "message_id": "AD", "channels": []},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.headers["Location"], "/usuarios/admin")
        self.assertEqual(application.web_users()["admin"]["message_id"], "AD")

        # El ID del admin principal también es único: nadie más puede usarlo.
        with self.assertRaises(ValueError):
            application.ensure_unique_message_id(application.web_users(), "ad")

        # La edición rotó credential_version y cerró la sesión: hay que entrar de nuevo
        # con un código TOTP de otra ventana temporal.
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        future_code = pyotp.TOTP(self.admin_mfa_secret).at(time.time() + 30)
        self.client.post("/2fa", data={"csrf": self.csrf(), "code": future_code}, base_url="https://mesh.test")

        # Al enviar a un grupo, el mensaje usa la identidad del admin principal.
        application.write_channel_keys({"Casa": "AQ=="})
        with patch.object(application.mesh_sender, "send", return_value="!12345678") as sender:
            sent = self.client.post(
                "/grupos/Casa/enviar", data={"csrf": self.csrf(), "message": "Hola"},
                base_url="https://mesh.test",
            )
        self.assertEqual(sent.status_code, 302)
        sender.assert_called_once_with(
            "Casa", "AQ==", "Hola",
            identity_key="admin", long_name="admin", short_name="AD",
        )

    def test_recovery_flow_forces_password_change(self):
        application.update_web_users(lambda values: values["admin"].update(
            password_hash=application.generate_password_hash("temp-recovery-password"),
            must_change_password=True,
        ))
        self.client.get("/login", base_url="https://mesh.test")
        response = self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "temp-recovery-password"},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.headers["Location"], "/2fa")
        self.client.post(
            "/2fa",
            data={"csrf": self.csrf(), "code": pyotp.TOTP(self.admin_mfa_secret).now()},
            base_url="https://mesh.test",
        )
        # Con must_change_password activo, cualquier página redirige a seguridad.
        blocked = self.client.get("/", base_url="https://mesh.test")
        self.assertEqual(blocked.headers["Location"], "/seguridad")
        security = self.client.get("/seguridad", base_url="https://mesh.test")
        self.assertIn(b"Cambio de contrase\xc3\xb1a obligatorio", security.data)

        changed = self.client.post(
            "/seguridad/password/cambiar",
            data={
                "csrf": self.csrf(),
                "password": "new-recovery-password-789",
                "confirmation": "new-recovery-password-789",
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(changed.headers["Location"], "/login")
        record = application.web_users()["admin"]
        self.assertNotIn("must_change_password", record)
        self.assertTrue(application.check_password_hash(record["password_hash"], "new-recovery-password-789"))

        # Sin el flag, el acceso vuelve a funcionar con la contraseña nueva.
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "new-recovery-password-789"},
            base_url="https://mesh.test",
        )
        self.client.post(
            "/2fa",
            data={"csrf": self.csrf(), "code": pyotp.TOTP(self.admin_mfa_secret).at(time.time() + 30)},
            base_url="https://mesh.test",
        )
        dashboard = self.client.get("/", base_url="https://mesh.test")
        self.assertEqual(dashboard.status_code, 200)

    def test_recover_admin_script_resets_password_and_mfa_with_audit(self):
        env = dict(
            os.environ,
            ADMIN_USERNAME="admin",
            WEB_USERS_FILE="/tmp/meshpulse-test-web-users.json",
            WEB_MFA_FILE="/tmp/meshpulse-test-web-mfa.json",
            ADMIN_RECOVERY_LOG="/tmp/meshpulse-test-recovery.log",
        )
        for path in (env["WEB_USERS_FILE"], env["WEB_MFA_FILE"], env["ADMIN_RECOVERY_LOG"]):
            application.Path(path).unlink(missing_ok=True)
        script = application.Path(application.__file__).parent / "recover_admin.py"

        status = subprocess.run(
            [sys.executable, str(script), "status"], env=env, capture_output=True, text=True, check=True
        )
        self.assertIn("web_user_record=ausente", status.stdout)

        reset = subprocess.run(
            [sys.executable, str(script), "reset-password", "--password", "cli-recovery-password-123"],
            env=env, capture_output=True, text=True, check=True,
        )
        self.assertIn("restablecida", reset.stdout)
        users = json.loads(application.Path(env["WEB_USERS_FILE"]).read_text())
        record = users["admin"]
        self.assertTrue(record["must_change_password"])
        self.assertTrue(application.check_password_hash(record["password_hash"], "cli-recovery-password-123"))
        self.assertEqual(record["role"], "admin")

        application.update_mfa_records(lambda values: values.update({"admin": {
            "secret": pyotp.random_base32(), "enabled": True, "version": "v", "recovery_codes": [],
        }}))
        disabled = subprocess.run(
            [sys.executable, str(script), "disable-2fa"], env=env, capture_output=True, text=True, check=True
        )
        self.assertIn("eliminado", disabled.stdout)
        self.assertIsNone(application.find_mfa_record("admin")[1])

        log = application.Path(env["ADMIN_RECOVERY_LOG"]).read_text()
        self.assertIn("action=reset-password", log)
        self.assertIn("action=disable-2fa", log)
        self.assertEqual(oct(application.Path(env["ADMIN_RECOVERY_LOG"]).stat().st_mode & 0o777), "0o600")

    def test_mfa_recovery_code_is_single_use(self):
        codes = application.new_recovery_codes()
        application.update_mfa_records(lambda values: values["admin"].update(
            recovery_codes=[application.recovery_digest(codes[0])]
        ))
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        accepted = self.client.post(
            "/2fa", data={"csrf": self.csrf(), "code": codes[0]}, base_url="https://mesh.test"
        )
        self.assertEqual(accepted.headers["Location"], "/")
        self.assertEqual(application.find_mfa_record("admin")[1]["recovery_codes"], [])

    def test_password_alone_and_legacy_session_cannot_open_dashboard(self):
        self.client.get("/login", base_url="https://mesh.test")
        password = self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        self.assertEqual(password.headers["Location"], "/2fa")
        self.assertEqual(self.client.get("/", base_url="https://mesh.test").headers["Location"], "/login")

        with self.client.session_transaction(base_url="https://mesh.test") as session:
            session.update(authenticated=True, username="admin", is_primary_admin=True)
        legacy = self.client.get("/", base_url="https://mesh.test")
        self.assertEqual(legacy.headers["Location"], "/login")

    def test_first_factor_setup_exposes_uncached_qr(self):
        application.update_web_users(lambda values: values.update({"nuevo": {
            "password_hash": application.generate_password_hash("password-for-new-user"),
            "credential_version": "new-user-version",
            "created_at": 1,
        }}))
        self.client.get("/login", base_url="https://mesh.test")
        login = self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "nuevo", "password": "password-for-new-user"},
            base_url="https://mesh.test",
        )
        self.assertEqual(login.headers["Location"], "/2fa/configurar")
        qr = self.client.get("/2fa/qr.svg", base_url="https://mesh.test")
        self.assertEqual(qr.status_code, 200)
        self.assertEqual(qr.mimetype, "image/svg+xml")
        self.assertEqual(qr.headers["Cache-Control"], "no-store")

    def test_trusted_device_skips_second_factor_for_thirty_days(self):
        self.client.get("/login", base_url="https://mesh.test")
        self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        verified = self.client.post(
            "/2fa",
            data={
                "csrf": self.csrf(),
                "code": pyotp.TOTP(self.admin_mfa_secret).now(),
                "remember_device": "yes",
            },
            base_url="https://mesh.test",
        )
        cookie = verified.headers.get("Set-Cookie", "")
        self.assertIn("meshpulse_mfa_trust=", cookie)
        self.assertIn("Max-Age=2592000", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        self.assertEqual(len(application.find_mfa_record("admin")[1]["trusted_devices"]), 1)

        self.client.post("/logout", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.client.get("/login", base_url="https://mesh.test")
        trusted_login = self.client.post(
            "/login",
            data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        self.assertEqual(trusted_login.headers["Location"], "/")

    def test_security_menu_regenerates_codes_and_forgets_devices(self):
        old_code = application.new_recovery_codes()[0]
        application.update_mfa_records(lambda values: values["admin"].update(
            recovery_codes=[application.recovery_digest(old_code)]
        ))
        self.login()
        page = self.client.get("/usuarios", base_url="https://mesh.test")
        self.assertIn("Códigos de recuperación".encode(), page.data)

        regenerated = self.client.post(
            "/seguridad/codigos-recuperacion",
            data={"csrf": self.csrf(), "code": old_code},
            base_url="https://mesh.test",
        )
        self.assertEqual(regenerated.headers["Location"], "/2fa/recuperacion")
        self.assertEqual(len(application.find_mfa_record("admin")[1]["recovery_codes"]), 10)
        codes_page = self.client.get("/2fa/recuperacion", base_url="https://mesh.test")
        self.assertIn(b"Ya los he guardado", codes_page.data)
        self.assertIn(b'/usuarios', codes_page.data)

        application.update_mfa_records(lambda values: values["admin"].update(trusted_devices=[{
            "digest": application.trusted_device_digest("temporary-token"),
            "expires_at": int(application.time.time()) + 3600,
        }]))
        forgotten = self.client.post(
            "/seguridad/dispositivos/eliminar",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        self.assertEqual(forgotten.headers["Location"], "/usuarios")
        self.assertEqual(application.find_mfa_record("admin")[1]["trusted_devices"], [])

    def test_primary_admin_can_replace_own_two_factor(self):
        recovery = application.new_recovery_codes()[0]
        application.update_mfa_records(lambda values: values["admin"].update(
            recovery_codes=[application.recovery_digest(recovery)]
        ))
        self.login()
        page = self.client.get("/usuarios", base_url="https://mesh.test")
        self.assertIn(b"Regenerar 2FA", page.data)
        response = self.client.post(
            "/seguridad/2fa/regenerar",
            data={"csrf": self.csrf(), "code": recovery},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.headers["Location"], "/login")
        self.assertIsNone(application.find_mfa_record("admin")[1])
        self.client.get("/login", base_url="https://mesh.test")
        login = self.client.post(
            "/login", data={"csrf": self.csrf(), "username": "admin", "password": "a-secure-admin-password"},
            base_url="https://mesh.test",
        )
        self.assertEqual(login.headers["Location"], "/2fa/configurar")

    def test_channel_key_is_stored_but_not_returned(self):
        self.login()
        response = self.client.post(
            "/channels",
            data={"csrf": self.csrf(), "channel": "Casa", "psk": "MDEyMzQ1Njc4OWFiY2RlZg=="},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("Casa", application.channel_keys())
        page = self.client.get("/canales", base_url="https://mesh.test")
        self.assertIn(b"Casa", page.data)
        self.assertNotIn(b"MDEyMzQ1Njc4OWFiY2RlZg==", page.data)

    def test_channel_keys_and_mqtt_credentials_pages(self):
        self.login()
        page = self.client.get("/canales", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Claves de canales".encode(), page.data)
        self.assertNotIn(b"Credenciales activas", page.data)
        mqtt_page = self.client.get("/mqtt", base_url="https://mesh.test")
        self.assertEqual(mqtt_page.status_code, 200)
        self.assertIn(b"Nueva credencial MQTT", mqtt_page.data)
        self.assertIn(b"Credenciales activas", mqtt_page.data)

    def test_selected_channels_can_be_shared_as_meshtastic_qr(self):
        application.write_channel_keys({
            "Casa": "MDEyMzQ1Njc4OWFiY2RlZg==",
            "Excursion": "AQ==",
        })
        self.login()
        response = self.client.post(
            "/canales/compartir",
            data={
                "csrf": self.csrf(),
                "channels": ["Casa", "Excursion"],
                "primary": "Excursion",
                "uplinks": ["Casa", "Excursion"],
                "downlinks": ["Casa"],
                "positions": ["Casa", "Excursion"],
                "precise_positions": ["Excursion"],
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn(b"QR listo para compartir", response.data)
        self.assertIn(b"data:image/svg+xml;base64,", response.data)

        marker = b'value="https://meshtastic.org/e/#'
        encoded = response.data.split(marker, 1)[1].split(b'"', 1)[0].decode()
        encoded += "=" * (-len(encoded) % 4)
        shared = apponly_pb2.ChannelSet()
        shared.ParseFromString(application.base64.urlsafe_b64decode(encoded))
        self.assertEqual([channel.name for channel in shared.settings], ["Excursion", "Casa"])
        self.assertEqual(shared.settings[0].psk, b"\x01")
        self.assertTrue(shared.settings[0].uplink_enabled)
        self.assertFalse(shared.settings[0].downlink_enabled)
        self.assertEqual(shared.settings[0].module_settings.position_precision, 32)
        self.assertTrue(shared.settings[1].uplink_enabled)
        self.assertTrue(shared.settings[1].downlink_enabled)
        self.assertEqual(shared.settings[1].module_settings.position_precision, 13)
        self.assertEqual(shared.lora_config.region, 3)
        self.assertFalse(shared.lora_config.use_preset)
        self.assertEqual(shared.lora_config.bandwidth, 62)
        self.assertEqual(shared.lora_config.spread_factor, 7)
        self.assertEqual(shared.lora_config.coding_rate, 5)
        self.assertAlmostEqual(shared.lora_config.override_frequency, 869.618, places=2)
        self.assertTrue(shared.lora_config.config_ok_to_mqtt)
        self.assertFalse(shared.lora_config.ignore_mqtt)

    def test_channel_share_rejects_missing_or_unknown_channels(self):
        application.write_channel_keys({"Casa": "AQ=="})
        self.login()
        for channels in ([], ["No existe"]):
            response = self.client.post(
                "/canales/compartir",
                data={"csrf": self.csrf(), "channels": channels},
                base_url="https://mesh.test",
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers["Location"], "/canales")

        response = self.client.post(
            "/canales/compartir",
            data={"csrf": self.csrf(), "channels": ["Casa"], "downlinks": ["No existe"]},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/canales")

        response = self.client.post(
            "/canales/compartir",
            data={"csrf": self.csrf(), "channels": ["Casa"], "precise_positions": ["Casa"]},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/canales")

    def test_channel_share_can_disable_position(self):
        application.write_channel_keys({"Casa": "AQ=="})
        self.login()
        response = self.client.post(
            "/canales/compartir",
            data={"csrf": self.csrf(), "channels": ["Casa"]},
            base_url="https://mesh.test",
        )
        marker = b'value="https://meshtastic.org/e/#'
        encoded = response.data.split(marker, 1)[1].split(b'"', 1)[0].decode()
        encoded += "=" * (-len(encoded) % 4)
        shared = apponly_pb2.ChannelSet()
        shared.ParseFromString(application.base64.urlsafe_b64decode(encoded))
        self.assertEqual(shared.settings[0].module_settings.position_precision, 0)

    def test_admin_can_configure_data_retention(self):
        self.login()
        page = self.client.get("/configuracion", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Periodo de retención".encode(), page.data)
        self.assertIn(b'value="90"', page.data)
        self.assertNotIn("retención de mensajes".encode(), page.data.lower())

        response = self.client.post(
            "/configuracion/retencion",
            data={"csrf": self.csrf(), "retention_days": "45"},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(application.retention_days(), 45)
        page = self.client.get("/configuracion", base_url="https://mesh.test")
        self.assertIn(b'value="45"', page.data)

        response = self.client.post(
            "/configuracion/retencion",
            data={"csrf": self.csrf(), "retention_days": "0"},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(application.retention_days(), 45)

    def test_mqtt_sharing_destination_and_per_node_rule(self):
        self.login()
        node = {"node_id": "!496ecc1f", "long_name": "Nomada01", "short_name": "N01"}
        with patch.object(application, "owned_nodes_for_sharing", return_value=[node]):
            response = self.client.post(
                "/mqtt/reglas",
                data={
                    "csrf": self.csrf(), "node_id": "!496ecc1f", "destination": "meshtastic_es",
                    "kinds": ["map_report", "telemetry", "message"],
                },
                base_url="https://mesh.test",
            )
            self.assertEqual(response.status_code, 302)
            config = application.mqtt_sharing_config()
            self.assertEqual(config["destinations"]["meshtastic-es"]["host"], "mqtt.meshtastic.es")
            rule = application.mqtt_sharing_config()["rules"][0]
            self.assertEqual(rule["kinds"], ["map_report", "telemetry"])
            page = self.client.get("/mqtt", base_url="https://mesh.test")
            self.assertIn(b"Nomada01", page.data)
            self.assertIn(b"mqtt.meshtastic.es", page.data)
            self.assertIn(b"mqtt.meshtastic.org", page.data)
            self.assertIn(b"msh/EU_868", page.data)
            self.assertNotIn(b"large4cats", page.data)

    def test_device_configuration_generator_is_authenticated_and_uses_server_defaults(self):
        response = self.client.get("/equipos", base_url="https://mesh.test")
        self.assertEqual(response.status_code, 302)
        application.write_channel_keys({"SFNarrow": "AQ==", "Casa": "MDEyMzQ1Njc4OWFiY2RlZg=="})
        self.login()
        page = self.client.get("/equipos", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Generador de configuración".encode(), page.data)
        self.assertIn(b"CLIENT_MUTE", page.data)
        self.assertIn(b"mqtt.dominio.com", page.data)
        self.assertIn(b'data-device-config', page.data)
        self.assertIn(b'devices.css?v=2', page.data)
        self.assertIn(b'data-channel-url-endpoint="/api/equipos/canales"', page.data)
        self.assertIn(b'value="SFNarrow"', page.data)
        self.assertIn(b'name="uplinks"', page.data)
        self.assertIn(b'name="positions"', page.data)
        self.assertIn("Información de vecinos por MQTT · activada".encode(), page.data)
        self.assertIn(b"NodeInfo cada 24 horas", page.data)
        self.assertIn(b"18 mensajes r\xc3\xa1pidos incluidos", page.data)
        responsive_styles = self.client.get("/static/devices.css", base_url="https://mesh.test")
        self.assertIn(b"min-inline-size:0", responsive_styles.data)
        self.assertIn(b"grid-template-columns:minmax(0,1fr)", responsive_styles.data)
        generator = self.client.get("/static/device-config.js", base_url="https://mesh.test")
        self.assertIn(b"neighborInfo:", generator.data)
        self.assertIn(b"enabled: true", generator.data)
        self.assertIn(b"transmitOverLora: false", generator.data)
        self.assertIn(b"nodeInfoBroadcastSecs: 86400", generator.data)
        self.assertIn(b"positionBroadcastSecs: 86400", generator.data)
        self.assertIn(b"deviceUpdateInterval: 86400", generator.data)
        self.assertIn(b"configOkToMqtt: true", generator.data)
        self.assertIn(b"ignoreMqtt: false", generator.data)
        self.assertIn(b"--set-canned-message", generator.data)
        self.assertIn(b"Si|No|Vale", generator.data)
        self.assertIn(b"Necesito recogida|Todo bien?", generator.data)
        self.assertIn(b"resolveChannelUrl", generator.data)

        channel_response = self.client.post(
            "/api/equipos/canales",
            data={
                "csrf": self.csrf(), "channels": ["SFNarrow", "Casa"], "primary": "SFNarrow",
                "uplinks": ["SFNarrow", "Casa"], "downlinks": ["Casa"],
                "positions": ["Casa"], "precise_positions": ["Casa"],
            },
            base_url="https://mesh.test",
        )
        self.assertEqual(channel_response.status_code, 200)
        self.assertEqual(channel_response.headers["Cache-Control"], "no-store")

    def test_device_backups_can_be_created_uploaded_and_restored(self):
        self.login()
        page = self.client.get("/equipos/backups", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Backups de equipos".encode(), page.data)
        self.assertIn(b"meshtastic --port /dev/ttyUSB0", page.data)

        def fake_export(command, **_kwargs):
            # The actual path follows --output; using the command lookup keeps
            # this test independent of the timestamped filename.
            output = application.Path(command[command.index("--output") + 1])
            output.write_text("owner: test\nchannel_url: https://meshtastic.org/e/#test\n")
            return SimpleNamespace(returncode=0, stderr="")

        with patch.object(application.subprocess, "run", side_effect=fake_export):
            response = self.client.post(
                "/equipos/backups",
                data={"csrf": self.csrf(), "label": "kalamos", "target": "192.168.101.53"},
                base_url="https://mesh.test",
            )
        self.assertEqual(response.status_code, 302)
        backup = next(application.BACKUP_DIR.glob("kalamos-*.yaml"))

        with backup.open("rb") as handle:
            response = self.client.post(
                "/equipos/backups/importar",
                data={"csrf": self.csrf(), "backup": (handle, "usb-backup.yaml")},
                content_type="multipart/form-data",
                base_url="https://mesh.test",
            )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(any(application.BACKUP_DIR.glob("usb-backup-*.yaml")))

        with patch.object(application.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr="")) as run:
            response = self.client.post(
                f"/equipos/backups/{backup.name}/restaurar",
                data={"csrf": self.csrf(), "target": "192.168.101.53", "confirmation": "RESTAURAR"},
                base_url="https://mesh.test",
            )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(run.called)

        page = self.client.get("/equipos/backups", base_url="https://mesh.test")
        self.assertIn(b">Borrar</button>", page.data)
        response = self.client.post(
            f"/equipos/backups/{backup.name}/borrar",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(backup.exists())

    def test_device_backups_page_groups_them_by_node(self):
        self.login()
        files = [
            ("kalamos-casa-2026-11-01-120000.yaml", 10, "backup: kalamos 1\n"),
            ("kalamos-casa-2026-11-03-120000.yaml", 30, "backup: kalamos 2\n"),
            ("nomada01-2026-11-02-120000.yaml", 100, "backup: nomada 1\n"),
        ]
        for name, stamp, content in files:
            path = application.BACKUP_DIR / name
            path.write_text(content)
            os.utime(path, (stamp, stamp))

        response = self.client.get("/equipos/backups", base_url="https://mesh.test")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data.count(b'<details class="backup-group"'), 2)
        self.assertEqual(response.data.count(b'class="backup-row"'), 3)
        kalamos = response.data.index(b'backup-group-node">kalamos-casa')
        nomada = response.data.index(b'backup-group-node">nomada01')
        self.assertLess(kalamos, nomada)

    def test_device_backups_keep_only_five_per_node(self):
        self.login()
        for index in range(7):
            path = application.BACKUP_DIR / f"kalamos-2026-11-{index + 1:02d}-120000.yaml"
            path.write_text(f"backup: {index}\n")
            os.utime(path, (index + 1, index + 1))
        other = application.BACKUP_DIR / "nomada-2026-11-01-120000.yaml"
        other.write_text("backup: other\n")

        response = self.client.get("/equipos/backups", base_url="https://mesh.test")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(list(application.BACKUP_DIR.glob("kalamos-*.yaml"))), 5)
        self.assertFalse((application.BACKUP_DIR / "kalamos-2026-11-01-120000.yaml").exists())
        self.assertFalse((application.BACKUP_DIR / "kalamos-2026-11-02-120000.yaml").exists())
        self.assertTrue(other.exists())

    def test_pwa_manifest_and_service_worker_are_available(self):
        login = self.client.get("/login", base_url="https://mesh.test")
        self.assertIn(b'manifest.webmanifest', login.data)
        self.assertIn(b'hacker-theme.css?v=11', login.data)
        self.assertIn(b'viewport-fit=cover', login.data)
        manifest_response = self.client.get("/static/manifest.webmanifest", base_url="https://mesh.test")
        manifest = json.loads(manifest_response.data)
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["background_color"], "#050b09")
        self.assertEqual(manifest["theme_color"], "#050b09")
        self.assertEqual({icon["sizes"] for icon in manifest["icons"]}, {"192x192", "512x512"})
        worker = self.client.get("/service-worker.js", base_url="https://mesh.test")
        self.assertEqual(worker.status_code, 200)
        self.assertIn(b"/static/hacker-theme.css", worker.data)
        self.assertEqual(worker.headers["Service-Worker-Allowed"], "/")

    def test_registered_nodes_matches_mqtt_users_to_observed_names(self):
        nodes = [
            {"node_id": "!496ecc1f", "long_name": "Nomada 02", "short_name": "N02", "last_seen": 20},
            {"node_id": "!c1e2b614", "long_name": "kalamos-casa", "short_name": "KALA", "last_seen": 10},
        ]
        result = application.registered_nodes(["Nomada02", "sin-ver"], nodes)
        self.assertEqual(result[0]["node"]["node_id"], "!496ecc1f")
        self.assertIsNone(result[1]["node"])

        linked = application.registered_nodes(["kalamos-casa"], nodes, {"kalamos-casa": "!c1e2b614"})
        self.assertEqual(linked[0]["node"]["node_id"], "!c1e2b614")

        nodes[0].update(last_hops_away=0, last_hop_gateway="!496ecc1f")
        application.mark_owned_routes(nodes, result)
        self.assertTrue(nodes[0]["last_route_is_own"])
        self.assertFalse(nodes[1]["last_route_is_own"])

    def test_activity_can_filter_by_packet_kind(self):
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE nodes(node_num INTEGER PRIMARY KEY,node_id TEXT,long_name TEXT,short_name TEXT);
                CREATE TABLE packets(
                  received_at REAL,gateway_id TEXT,channel_id TEXT,sender_num INTEGER,
                  port_name TEXT,kind TEXT,decrypted INTEGER,error TEXT,rx_snr REAL,
                  rx_rssi INTEGER,hop_limit INTEGER,details_json TEXT
                );
                INSERT INTO nodes VALUES(1,'!00000001','Nodo prueba','NP');
                INSERT INTO packets VALUES(2,'!00000001','Casa',1,'TEXT_MESSAGE_APP','message',1,NULL,4.5,-80,3,'{"text":"hola filtro"}');
                INSERT INTO packets VALUES(1,'!00000001','Casa',1,'TELEMETRY_APP','telemetry',1,NULL,3.5,-85,3,'{"telemetry":{}}');
            """)
        self.login()
        page = self.client.get("/activity?tipo=message", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'data-kind="message"', page.data)
        self.assertNotIn(b'data-kind="telemetry"', page.data)
        self.assertIn("Mensajes de texto (1)".encode(), page.data)
        self.assertIn("vía <span title=\"!00000001\">Nodo prueba</span>".encode(), page.data)

    def test_groups_shows_configured_channels_and_paginated_messages(self):
        application.write_channel_keys({"Casa": "MDEyMzQ1Njc4OWFiY2RlZg==", "Excursion": "AQ=="})
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE nodes(node_num INTEGER PRIMARY KEY,node_id TEXT,long_name TEXT,short_name TEXT);
                CREATE TABLE messages(
                  id INTEGER PRIMARY KEY, node_num INTEGER, received_at REAL,
                  channel_id TEXT, text TEXT, packet_id INTEGER, gateway_id TEXT
                );
                INSERT INTO nodes VALUES(1,'!00000001','Nodo prueba','NP');
                INSERT INTO nodes VALUES(2,'!00000002','Kalamos','KALA');
                INSERT INTO nodes VALUES(3,'!00000003','Nomada02','N02');
                INSERT INTO messages VALUES(1,1,100,'Casa','primer mensaje',10,'!00000002');
                INSERT INTO messages VALUES(2,1,200,'Casa','segundo mensaje',11,'!00000002');
                INSERT INTO messages VALUES(3,1,101,'Casa','primer mensaje',10,'!00000003');
            """)
        self.login()
        page = self.client.get("/grupos?canal=Casa", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"primer mensaje", page.data)
        self.assertIn(b"segundo mensaje", page.data)
        self.assertEqual(page.data.count(b"primer mensaje"), 1)
        self.assertIn(b"Nodo prueba", page.data)
        self.assertIn(b"Recibido v\xc3\xada", page.data)
        self.assertIn(b"Kalamos", page.data)
        self.assertIn(b"Nomada02", page.data)
        self.assertIn(b"2 mensajes", page.data)
        self.assertIn(b"Excursion", page.data)
        self.assertIn(b'data-scroll-bottom', page.data)
        self.assertIn(b'Responder en Casa', page.data)
        self.assertIn(b'Escribe como admin', page.data)
        self.assertIn(b'class="groups-footer"', page.data)
        self.assertIn(b'groups.css?v=12', page.data)
        self.assertIn(b'message-composer', page.data)
        self.assertLess(page.data.index(b"primer mensaje"), page.data.index(b"segundo mensaje"))

        with patch.object(application.mesh_sender, "send", return_value="!12345678") as sender:
            response = self.client.post(
                "/grupos/casa/enviar",
                data={"csrf": self.csrf(), "message": "  Respuesta desde la web  "},
                base_url="https://mesh.test",
                follow_redirects=True,
            )
        self.assertEqual(response.status_code, 200)
        sender.assert_called_once_with(
            "Casa", "MDEyMzQ1Njc4OWFiY2RlZg==", "  Respuesta desde la web  ",
            identity_key="admin", long_name="admin", short_name="ADMI",
        )
        self.assertIn(b"Mensaje enviado a Casa como admin", response.data)

        missing = self.client.post(
            "/grupos/Desconocido/enviar",
            data={"csrf": self.csrf(), "message": "hola"},
            base_url="https://mesh.test",
        )
        self.assertEqual(missing.status_code, 404)

    def test_network_snapshot_includes_latest_hop_count(self):
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE nodes(
                  node_num INTEGER PRIMARY KEY,node_id TEXT,long_name TEXT,short_name TEXT,
                  hardware TEXT,role TEXT,firmware TEXT,first_seen REAL,last_seen REAL,
                  last_gateway TEXT,last_channel TEXT,last_kind TEXT,battery_level REAL,
                  voltage REAL,channel_utilization REAL,air_util_tx REAL,uptime_seconds INTEGER,
                  latitude REAL,longitude REAL,altitude REAL,position_time REAL,
                  position_precision INTEGER,rx_snr REAL,rx_rssi INTEGER
                );
                CREATE TABLE packets(id INTEGER PRIMARY KEY,received_at REAL,sender_num INTEGER,hops_away INTEGER,gateway_id TEXT);
                CREATE TABLE positions(id INTEGER);
                CREATE TABLE collector_state(id INTEGER PRIMARY KEY,connected INTEGER,last_message_at REAL,last_error TEXT);
                INSERT INTO nodes(node_num,node_id,long_name,short_name,first_seen,last_seen,battery_level,voltage,last_channel,last_kind)
                  VALUES(1,'!00000001','Nodo remoto','NR',1,20,82,4.1,'Casa','telemetry');
                INSERT INTO nodes(node_num,node_id,long_name,short_name,first_seen,last_seen)
                  VALUES(2,'!00000002','Gateway casa','GW',1,20);
                INSERT INTO packets VALUES(1,10,1,2,'!00000002');
                INSERT INTO packets VALUES(2,20,1,NULL,'!00000001');
                INSERT INTO collector_state VALUES(1,1,20,NULL);
            """)
        snapshot = application.network_snapshot()
        self.assertEqual(snapshot["nodes"][0]["last_hops_away"], 2)
        self.assertEqual(snapshot["nodes"][0]["last_hop_gateway"], "!00000002")
        self.assertEqual(snapshot["nodes"][0]["last_hop_gateway_name"], "Gateway casa")

        self.login()
        page = self.client.get("/", base_url="https://mesh.test")
        self.assertIn(b'class="topbar-logout"', page.data)
        self.assertIn(b'class="metric network-node-count"', page.data)
        self.assertIn('data-label="Última recepción"'.encode(), page.data)
        self.assertIn('data-label="Batería"'.encode(), page.data)
        styles = self.client.get("/static/style.css", base_url="https://mesh.test")
        self.assertEqual(styles.headers["Cache-Control"], "public, max-age=300")

    def test_owned_node_shows_neighbors(self):
        self.assertTrue(application.neighbor_is_recent({"last_rx_time": 100}, now=86500))
        self.assertFalse(application.neighbor_is_recent({"last_rx_time": 100}, now=86501))
        self.assertTrue(application.neighbor_is_recent({}, now=86500, fallback_time=100))
        self.assertFalse(application.neighbor_is_recent({}, now=86501, fallback_time=100))
        self.assertFalse(application.neighbor_is_recent({}, now=86501))
        application.PASSWORD_FILE.write_text("gateway-norte:hash\n")
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE nodes(
                  node_num INTEGER PRIMARY KEY,node_id TEXT,long_name TEXT,short_name TEXT,
                  hardware TEXT,role TEXT,firmware TEXT,first_seen REAL,last_seen REAL,
                  last_gateway TEXT,last_channel TEXT,last_kind TEXT,battery_level REAL,
                  voltage REAL,channel_utilization REAL,air_util_tx REAL,uptime_seconds INTEGER,
                  latitude REAL,longitude REAL,altitude REAL,position_time REAL,
                  position_precision INTEGER,rx_snr REAL,rx_rssi INTEGER
                );
                CREATE TABLE packets(
                  id INTEGER PRIMARY KEY,received_at REAL,topic TEXT,gateway_id TEXT,
                  channel_id TEXT,sender_num INTEGER,packet_id INTEGER,port_name TEXT,
                  kind TEXT,decrypted INTEGER,error TEXT,rx_snr REAL,rx_rssi INTEGER,
                  hop_limit INTEGER,hop_start INTEGER,hops_away INTEGER,via_mqtt INTEGER,
                  details_json TEXT,raw BLOB
                );
                CREATE TABLE messages(id INTEGER PRIMARY KEY,node_num INTEGER,received_at REAL,channel_id TEXT,text TEXT);
                CREATE TABLE telemetry(id INTEGER PRIMARY KEY,node_num INTEGER,received_at REAL,metrics_json TEXT);
                INSERT INTO nodes(node_num,node_id,long_name,short_name,first_seen,last_seen,last_gateway,last_channel,rx_snr,rx_rssi)
                  VALUES(1,'!00000001','gateway-norte','GN',1,200,'!00000001','Casa',0,-1);
                INSERT INTO nodes(node_num,node_id,long_name,short_name,first_seen,last_seen)
                  VALUES(2,'!00000002','Vecino cercano','VC',1,180);
                INSERT INTO telemetry VALUES(1,1,190,'{"device_metrics":{"battery_level":88}}');
                INSERT INTO packets VALUES(
                  1,195,'meshpulse/2/e/Casa/!00000001','!00000001','Casa',1,10,
                  'NEIGHBORINFO_APP','neighborinfo',1,NULL,0,-1,3,3,0,0,
                  '{"neighbor_info":{"neighbors":[{"node_id":2,"snr":8.5,"last_rx_time":4102444800},{"node_id":4,"snr":1.0,"last_rx_time":1}]}}',X'00'
                );
                INSERT INTO packets VALUES(
                  2,194,'meshpulse/2/e/Casa/!00000002','!00000002','Casa',1,11,
                  'TELEMETRY_APP','telemetry',1,NULL,6.5,-90,3,3,0,0,
                  '{"telemetry":{}}',X'00'
                );
            """)
        self.login()
        page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(b"Noise floor", page.data)
        self.assertIn("Información de vecinos".encode(), page.data)
        self.assertIn(b"durante las \xc3\xbaltimas 24 horas", page.data)
        self.assertIn(b'class="node-data-grid"', page.data)
        self.assertIn(b'data-history-range="1d"', page.data)
        self.assertIn(b'data-history-range="7d"', page.data)
        self.assertIn(b'data-history-range="30d"', page.data)
        self.assertIn(b'data-history-range="all"', page.data)
        self.assertIn(b"Todo (90 d\xc3\xadas)", page.data)
        self.assertIn("Batería y voltaje".encode(), page.data)
        self.assertIn(b'data-series="radio"', page.data)
        self.assertIn(b"chart-card-wide", page.data)
        self.assertIn(b"Vecino cercano", page.data)
        self.assertIn(b"8.5 dB", page.data)
        self.assertIn(b"MQTT directo \xc2\xb7 sin medici\xc3\xb3n LoRa", page.data)
        self.assertNotIn(b"0.0 dB", page.data)
        history = self.client.get("/api/nodes/!00000001/history", base_url="https://mesh.test")
        self.assertEqual(
            history.get_json()["signal"],
            [{"received_at": 194.0, "rx_snr": 6.5, "rx_rssi": -90}],
        )
        self.assertIn(b'href="/network/nodes/!00000002"', page.data)
        self.assertNotIn(b"!00000004", page.data)
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.execute(
                """INSERT INTO nodes(node_num,node_id,long_name,short_name,first_seen,last_seen)
                   VALUES(3,'!00000003','Nodo ajeno','NA',1,200)"""
            )
        other_page = self.client.get("/network/nodes/!00000003", base_url="https://mesh.test")
        self.assertEqual(other_page.status_code, 200)
        self.assertNotIn("Información de vecinos".encode(), other_page.data)

    def seed_positions_and_state(self):
        """Crea las tablas del colector que network_snapshot() necesita en la página de favoritos."""
        with sqlite3.connect(application.DATABASE_FILE) as connection:
            connection.executescript("""
                CREATE TABLE positions(
                  id INTEGER PRIMARY KEY,node_num INTEGER,node_id TEXT,long_name TEXT,
                  received_at REAL,latitude REAL,longitude REAL,altitude REAL,
                  precision_bits INTEGER,source TEXT
                );
                CREATE TABLE collector_state(
                  id INTEGER PRIMARY KEY CHECK(id = 1),started_at REAL,last_message_at REAL,
                  connected INTEGER NOT NULL DEFAULT 0,last_error TEXT
                );
                INSERT OR IGNORE INTO collector_state(id, started_at, connected) VALUES(1, 0, 0);
            """)

    def test_admin_marks_node_as_favorite_and_edits_the_comment(self):
        self.seed_node_with_messages()
        self.seed_positions_and_state()
        self.login()

        node_page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertIn(b"node-favorite", node_page.data)
        self.assertIn(b"Comentario del favorito", node_page.data)
        self.assertIn(b">Guardar</button>", node_page.data)
        self.assertNotIn(b">Quitar</button>", node_page.data)

        saved = self.client.post(
            "/favoritos/!00000001/guardar",
            data={"csrf": self.csrf(), "comment": "  Nodo de pruebas  "},
            base_url="https://mesh.test",
        )
        self.assertEqual(saved.headers["Location"], "/network/nodes/!00000001")
        node_page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertIn(b"is-favorite", node_page.data)
        self.assertIn(b"Nodo de pruebas", node_page.data)
        self.assertIn(b">Quitar</button>", node_page.data)
        self.assertIn(b'formaction="/favoritos/!00000001/quitar"', node_page.data)

        favorites_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertEqual(favorites_page.status_code, 200)
        self.assertIn(b"Nodo prueba", favorites_page.data)
        self.assertIn(b"Nodo de pruebas", favorites_page.data)

        updated = self.client.post(
            "/favoritos/!00000001/guardar",
            data={"csrf": self.csrf(), "comment": "Comentario actualizado"},
            base_url="https://mesh.test",
        )
        self.assertEqual(updated.headers["Location"], "/network/nodes/!00000001")
        favorites_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertIn(b"Comentario actualizado", favorites_page.data)
        self.assertNotIn(b"Nodo de pruebas", favorites_page.data)
        self.assertEqual(
            application.favorite_entries()["admin"]["!00000001"]["created_at"] > 0,
            True,
        )

        removed = self.client.post(
            "/favoritos/!00000001/quitar",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        self.assertEqual(removed.headers["Location"], "/favoritos")
        favorites_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertIn(b"no tienes favoritos", favorites_page.data)
        self.assertEqual(application.favorite_entries(), {})
        node_page = self.client.get("/network/nodes/!00000001", base_url="https://mesh.test")
        self.assertNotIn(b">Quitar</button>", node_page.data)

    def test_favorite_of_unknown_node_is_rejected(self):
        self.login()
        saved = self.client.post(
            "/favoritos/!00000009/guardar",
            data={"csrf": self.csrf(), "comment": "fantasma"},
            base_url="https://mesh.test",
        )
        self.assertEqual(saved.headers["Location"], "/favoritos")
        favorites_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertIn(b"no pertenece a la red", favorites_page.data)
        self.assertEqual(application.favorite_entries(), {})

    def test_favorites_are_private_per_user(self):
        self.seed_node_with_messages()
        self.seed_positions_and_state()
        self.login_radio(("view_network",))
        self.client.post(
            "/favoritos/!00000001/guardar",
            data={"csrf": self.csrf(), "comment": "favorito de radio"},
            base_url="https://mesh.test",
        )
        self.client.post("/logout", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.login()

        favorites_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertIn(b"no tienes favoritos", favorites_page.data)
        self.assertNotIn(b"favorito de radio", favorites_page.data)

        self.client.post(
            "/favoritos/!00000001/guardar",
            data={"csrf": self.csrf(), "comment": "favorito de admin"},
            base_url="https://mesh.test",
        )
        entries = application.favorite_entries()
        self.assertEqual(entries["admin"]["!00000001"]["comment"], "favorito de admin")
        self.assertEqual(entries["radio"]["!00000001"]["comment"], "favorito de radio")

        self.client.post("/logout", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.login_radio(("view_network",))
        radio_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertIn(b"favorito de radio", radio_page.data)
        self.assertNotIn(b"favorito de admin", radio_page.data)

    def test_messaging_user_needs_network_view_for_favorites(self):
        self.seed_node_with_messages()
        self.seed_positions_and_state()
        self.login_radio(())
        self.assertEqual(self.client.get("/favoritos", base_url="https://mesh.test").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/favoritos/!00000001/quitar",
                data={"csrf": self.csrf()},
                base_url="https://mesh.test",
            ).status_code,
            403,
        )
        self.client.post("/logout", data={"csrf": self.csrf()}, base_url="https://mesh.test")

        self.login_radio(("view_network",))
        allowed = self.client.post(
            "/favoritos/!00000001/guardar",
            data={"csrf": self.csrf(), "comment": "visto por radio"},
            base_url="https://mesh.test",
        )
        self.assertEqual(allowed.headers["Location"], "/network/nodes/!00000001")
        favorites_page = self.client.get("/favoritos", base_url="https://mesh.test")
        self.assertIn(b"<strong>Favoritos</strong>", favorites_page.data)
        self.assertIn(b"visto por radio", favorites_page.data)

    def test_deleting_web_user_removes_their_favorites(self):
        self.seed_node_with_messages()
        self.seed_positions_and_state()
        self.login_radio(("view_network",))
        self.client.post(
            "/favoritos/!00000001/guardar",
            data={"csrf": self.csrf(), "comment": "de radio"},
            base_url="https://mesh.test",
        )
        self.client.post("/logout", data={"csrf": self.csrf()}, base_url="https://mesh.test")
        self.login()

        self.client.post(
            "/usuarios/radio/eliminar",
            data={"csrf": self.csrf()},
            base_url="https://mesh.test",
        )
        entries = application.favorite_entries()
        self.assertNotIn("radio", entries)


if __name__ == "__main__":
    unittest.main()
