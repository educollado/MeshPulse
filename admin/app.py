import fcntl
import base64
import hashlib
import hmac
import io
import ipaddress
import contextlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import tempfile
import time
from collections import defaultdict, deque
from functools import wraps
from pathlib import Path

from flask import Flask, abort, flash, redirect, render_template, request, send_from_directory, session, url_for
from meshtastic.protobuf import apponly_pb2, config_pb2
import pyotp
import qrcode
from qrcode.image.svg import SvgPathImage
from werkzeug.security import check_password_hash, generate_password_hash

from mesh_sender import MAX_TEXT_BYTES, MeshSender, SendError


USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9]{1,12}$")
WEB_ROLES = {"admin", "messaging"}
MESSAGING_ENDPOINTS = {
    "groups", "send_group_message", "direct_messages", "send_direct_message",
    "my_nodes", "create_node", "rotate_node_password", "link_observed_node",
    "delete_node", "purge_node",
    "security_settings", "regenerate_recovery_codes",
    "reset_own_mfa", "forget_trusted_devices", "logout", "mfa_recovery_codes",
}
NETWORK_VIEW_ENDPOINTS = {
    "dashboard", "node_detail", "api_nodes", "api_positions", "api_node_history",
    "favorites", "save_node_favorite", "remove_node_favorite",
}
DEVICE_GENERATION_ENDPOINTS = {"devices", "api_device_channel_url"}
PASSWORD_FILE = Path(os.environ.get("PASSWORD_FILE", "/mosquitto-data/passwords"))
LOCK_FILE = PASSWORD_FILE.with_suffix(".lock")
DATABASE_FILE = Path(os.environ.get("DATABASE_FILE", "/app-data/meshpulse.db"))
CHANNEL_KEYS_FILE = Path(os.environ.get("CHANNEL_KEYS_FILE", "/app-data/channel-keys.json"))
CHANNEL_KEYS_LOCK = CHANNEL_KEYS_FILE.with_suffix(".lock")
NODE_LINKS_FILE = Path(os.environ.get("NODE_LINKS_FILE", "/app-data/node-links.json"))
NODE_LINKS_LOCK = NODE_LINKS_FILE.with_suffix(".lock")
NODE_OWNERS_FILE = Path(os.environ.get("NODE_OWNERS_FILE", "/app-data/node-owners.json"))
NODE_OWNERS_LOCK = NODE_OWNERS_FILE.with_suffix(".lock")
FAVORITES_FILE = Path(os.environ.get("FAVORITES_FILE", "/app-data/web-favorites.json"))
FAVORITES_LOCK = FAVORITES_FILE.with_suffix(".lock")
MQTT_SHARING_FILE = Path(os.environ.get("MQTT_SHARING_FILE", "/app-data/mqtt-sharing.json"))
MQTT_SHARING_LOCK = MQTT_SHARING_FILE.with_suffix(".lock")
MQTT_SHARING_STATE_FILE = Path(os.environ.get("MQTT_SHARING_STATE_FILE", "/app-data/mqtt-sharing-state.json"))
WEB_USERS_FILE = Path(os.environ.get("WEB_USERS_FILE", "/app-data/web-users.json"))
WEB_USERS_LOCK = WEB_USERS_FILE.with_suffix(".lock")
WEB_MFA_FILE = Path(os.environ.get("WEB_MFA_FILE", "/app-data/web-mfa.json"))
WEB_MFA_LOCK = WEB_MFA_FILE.with_suffix(".lock")
MFA_TRUST_COOKIE = "meshpulse_mfa_trust"
MFA_TRUST_SECONDS = 30 * 24 * 60 * 60
BACKUP_DIR = Path(os.environ.get("NODE_BACKUP_DIR", "/app-data/node-backups"))
BACKUP_LOCK = BACKUP_DIR / ".backup.lock"
BACKUPS_PER_NODE = 5
DASHBOARD_NODE_LIMIT = 300
NEIGHBOR_MAX_AGE_SECONDS = 24 * 60 * 60
DEFAULT_RETENTION_DAYS = max(1, int(os.environ.get("RETENTION_DAYS", "90")))
HISTORY_RANGES = {
    "1d": 24 * 60 * 60,
    "7d": 7 * 24 * 60 * 60,
    "30d": 30 * 24 * 60 * 60,
}
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 3650
BACKUP_TIMESTAMP_RE = re.compile(r"-\d{4}-\d{2}-\d{2}(?:-\d{6})?$")
INTERNAL_MQTT_USERS = {"meshpulse-collector"}
CHANNEL_RE = re.compile(r"^[^/\x00-\x1f]{1,64}$")
CHANNEL_SHARE_LIMIT = 8
# Radio profile exported from the network node at 192.168.101.53. These are
# deliberately only LoRa settings; device credentials and module config never
# belong in a channel sharing URL.
CHANNEL_SHARE_LORA = {
    "bandwidth": 62,
    "spread_factor": 7,
    "coding_rate": 5,
    "region": config_pb2.Config.LoRaConfig.RegionCode.EU_868,
    "hop_limit": 7,
    "tx_enabled": True,
    "tx_power": 27,
    "sx126x_rx_boosted_gain": True,
    "override_frequency": 869.6179809570312,
    "config_ok_to_mqtt": True,
    "ignore_mqtt": False,
    "fem_lna_mode": config_pb2.Config.LoRaConfig.FEM_LNA_Mode.ENABLED,
}
NODE_ID_RE = re.compile(r"^![0-9a-fA-F]{8}$")
SHAREABLE_PACKET_KINDS = {
    "map_report": "Mapa público",
    "position": "Posición",
    "telemetry": "Telemetría",
    "nodeinfo": "Información del nodo",
    "neighborinfo": "Información de vecinos",
}
MQTT_DESTINATION_PRESETS = {
    "meshtastic_es": {
        "id": "meshtastic-es", "name": "Meshtastic España", "host": "mqtt.meshtastic.es", "port": 1883,
        "username": "meshdev", "password": "large4cats", "tls": False, "root": "msh/EU_868",
    },
    "meshtastic_org": {
        "id": "meshtastic-org", "name": "Meshtastic.org", "host": "mqtt.meshtastic.org", "port": 1883,
        "username": "meshdev", "password": "large4cats", "tls": False, "root": "msh/EU_868",
    },
}
PACKET_KIND_LABELS = {
    "message": "Mensajes de texto",
    "position": "Posición",
    "map_report": "Map Reporting",
    "telemetry": "Telemetría",
    "nodeinfo": "Información del nodo",
    "encrypted": "Paquetes cifrados",
    "routing": "Enrutamiento",
    "neighborinfo": "Nodos vecinos",
    "unknown": "Otros paquetes",
}

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", ""),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_SAMESITE="Strict",
    PERMANENT_SESSION_LIFETIME=int(os.environ.get("SESSION_LIFETIME_SECONDS", "604800")),
    MAX_CONTENT_LENGTH=16 * 1024,
    # Los estáticos se reutilizan durante 5 minutos y el service worker cubre
    # los fallos puntuales de red; las vistas sensibles fijan sus propias cabeceras.
    SEND_FILE_MAX_AGE_DEFAULT=300,
)
login_attempts = defaultdict(deque)
mesh_sender = MeshSender()


def neighbor_is_recent(item, now=None, fallback_time=None):
    """Keep neighbors heard during the last 24 hours, using report time for legacy entries."""
    last_rx_time = item.get("last_rx_time", fallback_time)
    if last_rx_time in (None, ""):
        return False
    try:
        last_rx_time = float(last_rx_time)
    except (TypeError, ValueError):
        return False
    return last_rx_time >= (time.time() if now is None else now) - NEIGHBOR_MAX_AGE_SECONDS


def require_configuration():
    required = ("ADMIN_USERNAME", "ADMIN_PASSWORD", "SECRET_KEY")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"Faltan variables obligatorias: {', '.join(missing)}")
    if os.environ["ADMIN_PASSWORD"].startswith("CAMBIA-") or len(os.environ["ADMIN_PASSWORD"]) < 16:
        raise RuntimeError("ADMIN_PASSWORD debe ser una contraseña real de al menos 16 caracteres")
    if os.environ["SECRET_KEY"].startswith("CAMBIA-") or len(os.environ["SECRET_KEY"]) < 32:
        raise RuntimeError("SECRET_KEY debe ser aleatoria y tener al menos 32 caracteres")
    PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
    PASSWORD_FILE.touch(exist_ok=True)
    PASSWORD_FILE.chmod(0o600)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.chmod(0o700)
    WEB_USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    WEB_MFA_FILE.parent.mkdir(parents=True, exist_ok=True)


require_configuration()


def node_users():
    users = []
    for line in PASSWORD_FILE.read_text(encoding="utf-8").splitlines():
        if ":" in line:
            username = line.split(":", 1)[0]
            if username not in INTERNAL_MQTT_USERS:
                users.append(username)
    return sorted(set(users), key=str.casefold)


def node_owners():
    """Map MQTT credentials to the MeshPulse account that created them."""
    try:
        values = json.loads(NODE_OWNERS_FILE.read_text(encoding="utf-8"))
        return {
            str(username): str(owner) for username, owner in values.items()
            if isinstance(username, str) and isinstance(owner, str)
        } if isinstance(values, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def write_node_owners(values):
    NODE_OWNERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    NODE_OWNERS_LOCK.touch(exist_ok=True)
    NODE_OWNERS_LOCK.chmod(0o600)
    with NODE_OWNERS_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        descriptor, temporary = tempfile.mkstemp(dir=NODE_OWNERS_FILE.parent, prefix="node-owners-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, NODE_OWNERS_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def node_owner(username, owners=None):
    owners = node_owners() if owners is None else owners
    return next((owner for name, owner in owners.items() if name.casefold() == username.casefold()), None)


def can_manage_node(username):
    if current_web_role() == "admin":
        return True
    owner = node_owner(username)
    return bool(owner and owner.casefold() == str(session.get("username", "")).casefold())


def visible_node_users():
    users = node_users()
    if current_web_role() == "admin":
        return users
    return [username for username in users if can_manage_node(username)]


def forget_node_owner(username):
    owners = node_owners()
    canonical = next((name for name in owners if name.casefold() == username.casefold()), None)
    if canonical is not None:
        del owners[canonical]
        write_node_owners(owners)


def retention_days():
    """Return the persisted data retention period, falling back to the environment default."""
    try:
        with contextlib.closing(sqlite3.connect(DATABASE_FILE, timeout=20)) as connection:
            row = connection.execute(
                "SELECT value FROM settings WHERE key='retention_days'"
            ).fetchone()
        value = int(row[0]) if row else DEFAULT_RETENTION_DAYS
        return min(MAX_RETENTION_DAYS, max(MIN_RETENTION_DAYS, value))
    except (OSError, sqlite3.Error, TypeError, ValueError) as error:
        app.logger.warning("No se pudo leer el periodo de retención: %s", error)
        return DEFAULT_RETENTION_DAYS


def save_retention_days(days):
    with contextlib.closing(sqlite3.connect(DATABASE_FILE, timeout=20)) as connection:
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute(
                """INSERT INTO settings(key,value) VALUES('retention_days',?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                (str(days),),
            )


def registered_nodes(users, observed_nodes, links=None):
    """Join MQTT accounts to observed nodes without storing credentials in SQLite."""
    links = links or {}
    def normalized(value):
        return re.sub(r"[^a-z0-9]", "", (value or "").casefold())

    result = []
    for username in users:
        username_folded = username.casefold()
        username_normalized = normalized(username)
        best = None
        best_score = 0
        for node in observed_nodes:
            if node.get("node_id", "").casefold() == links.get(username, "").casefold():
                best = node
                best_score = 10
                break
            aliases = (node.get("long_name"), node.get("short_name"), node.get("node_id"))
            score = 3 if any((alias or "").casefold() == username_folded for alias in aliases) else 0
            if not score and username_normalized and any(normalized(alias) == username_normalized for alias in aliases):
                score = 2
            if score > best_score or (
                score == best_score and score and node.get("last_seen", 0) > (best or {}).get("last_seen", 0)
            ):
                best = node
                best_score = score
        result.append({"username": username, "node": best})
    return result


def mark_owned_routes(nodes, registrations):
    owned_ids = {
        item["node"]["node_id"].casefold()
        for item in registrations if item.get("node") and item["node"].get("node_id")
    }
    for node in nodes:
        node_id_value = node.get("node_id", "").casefold()
        gateway_id = (node.get("last_hop_gateway") or "").casefold()
        node["is_owned"] = node_id_value in owned_ids
        node["last_route_is_own"] = bool(
            node["is_owned"] and node.get("last_hops_away") == 0 and gateway_id == node_id_value
        )


def change_password(username, password, delete=False):
    LOCK_FILE.touch(exist_ok=True)
    with LOCK_FILE.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        command = ["mosquitto_passwd"]
        if delete:
            command.extend(["-D", str(PASSWORD_FILE), username])
        else:
            command.extend(["-b", str(PASSWORD_FILE), username, password])
        result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
        if result.returncode:
            app.logger.error("mosquitto_passwd: %s", result.stderr.strip())
            raise RuntimeError("No se pudo actualizar el fichero de credenciales")
        PASSWORD_FILE.chmod(0o600)


def web_users():
    try:
        values = json.loads(WEB_USERS_FILE.read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            return {}
        return {name: value for name, value in values.items() if isinstance(name, str) and isinstance(value, dict)}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def update_web_users(mutator):
    WEB_USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    WEB_USERS_LOCK.touch(exist_ok=True)
    WEB_USERS_LOCK.chmod(0o600)
    with WEB_USERS_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = web_users()
        mutator(values)
        descriptor, temporary = tempfile.mkstemp(dir=WEB_USERS_FILE.parent, prefix="web-users-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, WEB_USERS_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def find_web_user(username):
    return next(
        ((name, value) for name, value in web_users().items() if name.casefold() == username.casefold()),
        (None, None),
    )


def ensure_primary_admin_record():
    """Migrate the primary admin into web-users.json so it gets the same options as other users."""
    username = os.environ["ADMIN_USERNAME"]

    def ensure(values):
        if any(name.casefold() == username.casefold() for name in values):
            return
        values[username] = {
            "password_hash": generate_password_hash(os.environ["ADMIN_PASSWORD"]),
            "credential_version": secrets.token_urlsafe(16),
            "created_at": int(time.time()),
            "role": "admin",
            "message_id": os.environ.get("ADMIN_MESSAGE_ID", "").strip().upper(),
            "channels": [],
            "primary": True,
        }

    update_web_users(ensure)


def current_web_user_record():
    if session.get("is_primary_admin"):
        return find_web_user(os.environ.get("ADMIN_USERNAME", ""))[1]
    return find_web_user(session.get("username", ""))[1]


def current_web_role():
    if session.get("is_primary_admin"):
        return "admin"
    value = current_web_user_record()
    # Las cuentas creadas antes de existir roles conservan el acceso completo.
    return value.get("role", "admin") if value else None


def can_manage_web_users():
    return bool(session_is_valid() and current_web_role() == "admin")


def allowed_channel_names():
    keys = channel_keys()
    if current_web_role() != "messaging":
        return list(keys)
    allowed = {
        str(name).casefold() for name in (current_web_user_record() or {}).get("channels", [])
    }
    return [name for name in keys if name.casefold() in allowed]


def can_view_network():
    if current_web_role() != "messaging":
        return True
    return bool((current_web_user_record() or {}).get("view_network"))


def can_read_node_messages():
    if current_web_role() != "messaging":
        return True
    record = current_web_user_record() or {}
    return bool(record.get("view_network")) and bool(record.get("read_node_messages"))


def can_generate_devices():
    if current_web_role() != "messaging":
        return True
    return bool((current_web_user_record() or {}).get("generate_devices"))


def messaging_endpoint_allowed(endpoint):
    """Endpoints extra que una cuenta de usuario puede usar según sus permisos."""
    if endpoint in MESSAGING_ENDPOINTS:
        return True
    record = current_web_user_record() or {}
    if record.get("view_network") and endpoint in NETWORK_VIEW_ENDPOINTS:
        return True
    return bool(record.get("generate_devices")) and endpoint in DEVICE_GENERATION_ENDPOINTS


def messaging_channel_clause(column):
    """SQL extra que limita una consulta a los canales permitidos de la cuenta de usuario."""
    if current_web_role() != "messaging":
        return "", []
    folded = [name.casefold() for name in allowed_channel_names()]
    if not folded:
        return " AND 0", []
    placeholders = ",".join("?" for _ in folded)
    return f" AND LOWER({column}) IN ({placeholders})", folded


def current_message_id():
    return str((current_web_user_record() or {}).get("message_id", "")).strip().upper()


def current_mesh_identity():
    """Stable key and Meshtastic display names for the signed-in web account."""
    username = session.get("username") or os.environ.get("ADMIN_USERNAME", "MeshPulse")
    short_name = current_message_id()[:4]
    if not short_name:
        short_name = re.sub(r"[^A-Za-z0-9]", "", username).upper()[:4] or "MP"
    return username.casefold(), username[:40], short_name


def must_change_password():
    return bool((current_web_user_record() or {}).get("must_change_password"))


def post_login_endpoint():
    return "groups" if current_web_role() == "messaging" else "dashboard"


def ensure_unique_message_id(values, message_id, exclude=None):
    normalized = message_id.strip().upper()
    for name, value in values.items():
        if exclude is not None and name.casefold() == exclude.casefold():
            continue
        if str(value.get("message_id", "")).strip().upper() == normalized:
            raise ValueError("Ese ID de mensajes ya está en uso por otro usuario")


def requested_web_access():
    role = request.form.get("role", "").strip().lower()
    if role not in WEB_ROLES:
        raise ValueError("Selecciona un rol válido")
    message_id = request.form.get("message_id", "").strip().upper()
    if not MESSAGE_ID_RE.fullmatch(message_id):
        raise ValueError("El ID de mensajes debe tener entre 1 y 12 letras o números")
    available = {name.casefold(): name for name in channel_keys() if name.casefold() != "pki"}
    channels = []
    if role == "messaging":
        for supplied in request.form.getlist("channels"):
            canonical = available.get(supplied.casefold())
            if canonical and canonical not in channels:
                channels.append(canonical)
        if not channels:
            raise ValueError("Selecciona al menos un canal para el usuario")
    view_network = role == "messaging" and bool(request.form.get("view_network"))
    read_node_messages = view_network and bool(request.form.get("read_node_messages"))
    generate_devices = role == "messaging" and bool(request.form.get("generate_devices"))
    return role, message_id, channels, view_network, read_node_messages, generate_devices


def mfa_records():
    try:
        values = json.loads(WEB_MFA_FILE.read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            return {}
        return {name: value for name, value in values.items() if isinstance(name, str) and isinstance(value, dict)}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def update_mfa_records(mutator):
    WEB_MFA_FILE.parent.mkdir(parents=True, exist_ok=True)
    WEB_MFA_LOCK.touch(exist_ok=True)
    WEB_MFA_LOCK.chmod(0o600)
    with WEB_MFA_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = mfa_records()
        mutator(values)
        descriptor, temporary = tempfile.mkstemp(dir=WEB_MFA_FILE.parent, prefix="web-mfa-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, WEB_MFA_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def find_mfa_record(username, values=None):
    records = mfa_records() if values is None else values
    return next(
        ((name, value) for name, value in records.items() if name.casefold() == username.casefold()),
        (None, None),
    )


def ensure_mfa_record(username):
    result = {}

    def ensure(values):
        canonical, value = find_mfa_record(username, values)
        if value is None:
            canonical = username
            value = {
                "secret": pyotp.random_base32(),
                "enabled": False,
                "version": secrets.token_urlsafe(16),
                "created_at": int(time.time()),
            }
            values[canonical] = value
        result.update(username=canonical, record=dict(value))

    update_mfa_records(ensure)
    return result["username"], result["record"]


def trusted_device_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def trusted_device_is_valid(username, token, now=None):
    if not token:
        return False
    checked_at = int(time.time() if now is None else now)
    _, value = find_mfa_record(username)
    if not value or not value.get("enabled"):
        return False
    supplied = trusted_device_digest(token)
    return any(
        int(device.get("expires_at", 0)) > checked_at
        and hmac.compare_digest(device.get("digest", ""), supplied)
        for device in value.get("trusted_devices", [])
        if isinstance(device, dict)
    )


def remember_trusted_device(response, username):
    token = secrets.token_urlsafe(32)
    now = int(time.time())

    def remember(values):
        _, value = find_mfa_record(username, values)
        if value is None or not value.get("enabled"):
            raise ValueError("No existe una configuración 2FA activa")
        active = [
            device for device in value.get("trusted_devices", [])
            if isinstance(device, dict) and int(device.get("expires_at", 0)) > now
        ][-9:]
        active.append({
            "digest": trusted_device_digest(token),
            "created_at": now,
            "expires_at": now + MFA_TRUST_SECONDS,
        })
        value["trusted_devices"] = active

    update_mfa_records(remember)
    response.set_cookie(
        MFA_TRUST_COOKIE,
        token,
        max_age=MFA_TRUST_SECONDS,
        secure=True,
        httponly=True,
        samesite="Strict",
    )
    return response


def recovery_digest(code):
    normalized = re.sub(r"[^A-Za-z0-9]", "", code).upper()
    return hashlib.sha256(normalized.encode("ascii")).hexdigest()


def new_recovery_codes():
    codes = []
    for _ in range(10):
        raw = base64.b32encode(secrets.token_bytes(5)).decode("ascii").rstrip("=")
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def matched_totp_counter(secret, code, now=None):
    if not re.fullmatch(r"\d{6}", code):
        return None
    totp = pyotp.TOTP(secret)
    current = int((time.time() if now is None else now) // totp.interval)
    for counter in range(current - 1, current + 2):
        if hmac.compare_digest(totp.at(counter * totp.interval), code):
            return counter
    return None


def consume_second_factor(username, supplied):
    accepted = {"value": False}

    def consume(values):
        _, value = find_mfa_record(username, values)
        if not value or not value.get("enabled"):
            return
        code = supplied.strip().replace(" ", "")
        counter = matched_totp_counter(value.get("secret", ""), code)
        if counter is not None and counter > int(value.get("last_counter", -1)):
            value["last_counter"] = counter
            accepted["value"] = True
            return
        digest = recovery_digest(code)
        recovery_codes = value.get("recovery_codes", [])
        match = next((item for item in recovery_codes if hmac.compare_digest(item, digest)), None)
        if match:
            recovery_codes.remove(match)
            accepted["value"] = True

    update_mfa_records(consume)
    return accepted["value"]


PASSWORD_CHANGE_ENDPOINTS = {"change_own_password", "logout", "security_settings", "static"}


def logged_in(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session_is_valid():
            session.clear()
            return redirect(url_for("login"))
        if must_change_password() and request.endpoint not in PASSWORD_CHANGE_ENDPOINTS:
            return redirect(url_for("security_settings"))
        if current_web_role() == "messaging" and not messaging_endpoint_allowed(request.endpoint):
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def session_is_valid():
    if not session.get("authenticated") or not session.get("mfa_verified"):
        return False
    canonical_mfa, mfa = find_mfa_record(session.get("username", ""))
    if not canonical_mfa or not mfa or not mfa.get("enabled"):
        return False
    if not hmac.compare_digest(session.get("mfa_version", ""), mfa.get("version", "")):
        return False
    if session.get("is_primary_admin"):
        if not hmac.compare_digest(session.get("username", ""), os.environ["ADMIN_USERNAME"]):
            return False
        _, primary_value = find_web_user(session.get("username", ""))
        expected_primary = (primary_value or {}).get("credential_version", "")
        if not expected_primary:
            return True
        return hmac.compare_digest(session.get("credential_version", ""), expected_primary)
    _, value = find_web_user(session.get("username", ""))
    expected = value.get("credential_version", "") if value else ""
    supplied = session.get("credential_version", "")
    return bool(expected and supplied and hmac.compare_digest(expected, supplied))


def is_primary_admin():
    # Antes de existir usuarios múltiples, todas las sesiones válidas pertenecían al administrador.
    return bool(session_is_valid() and session.get("is_primary_admin", "username" not in session))


def primary_admin(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session_is_valid():
            session.clear()
            return redirect(url_for("login"))
        if not can_manage_web_users():
            abort(403)
        return view(*args, **kwargs)
    return wrapper


@app.context_processor
def session_identity():
    identity = {
        "can_manage_users": can_manage_web_users(),
        "messaging_only": current_web_role() == "messaging",
        "can_view_network": can_view_network(),
        "can_generate_devices": can_generate_devices(),
        "is_primary_admin": is_primary_admin(),
        "current_web_user": session.get("username", os.environ.get("ADMIN_USERNAME", "")),
    }
    if session_is_valid():
        identity["collector"] = collector_status()
    return identity


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def validate_csrf():
    if request.method == "POST" and not hmac.compare_digest(
        request.form.get("csrf", ""), session.get("csrf", "")
    ):
        abort(400, "Token CSRF inválido")


@app.after_request
def security_headers(response):
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' https://cdn.jsdelivr.net; style-src-attr 'unsafe-inline'; "
        "img-src 'self' data: https://tile.openstreetmap.org https://cdn.jsdelivr.net"
    )
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    if request.path == "/login" or request.path.startswith("/2fa"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/service-worker.js")
def service_worker():
    response = app.send_static_file("service-worker.js")
    response.headers["Cache-Control"] = "no-cache"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET" and session.get("pending_username"):
        session.clear()
    if request.method == "POST":
        client = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
        now = time.monotonic()
        attempts = login_attempts[client]
        while attempts and attempts[0] < now - 300:
            attempts.popleft()
        if len(attempts) >= 10:
            abort(429, "Demasiados intentos; prueba de nuevo en unos minutos")
        supplied_username = request.form.get("username", "")
        supplied_password = request.form.get("password", "")
        primary = hmac.compare_digest(supplied_username, os.environ["ADMIN_USERNAME"])
        canonical_username = os.environ["ADMIN_USERNAME"]
        value = None
        valid = False
        if primary:
            _, value = find_web_user(canonical_username)
            if value and value.get("password_hash"):
                try:
                    valid = check_password_hash(value["password_hash"], supplied_password)
                except (TypeError, ValueError):
                    valid = False
            if not valid:
                valid = hmac.compare_digest(supplied_password, os.environ["ADMIN_PASSWORD"])
        else:
            canonical_username, value = find_web_user(supplied_username)
            try:
                valid = bool(value and check_password_hash(value.get("password_hash", ""), supplied_password))
            except (TypeError, ValueError):
                valid = False
        if valid:
            attempts.clear()
            session.clear()
            session["pending_username"] = canonical_username
            session["pending_primary"] = primary
            session["pending_credential_version"] = (value or {}).get("credential_version", "")
            csrf_token()
            _, mfa = ensure_mfa_record(canonical_username)
            if mfa.get("enabled") and trusted_device_is_valid(
                canonical_username, request.cookies.get(MFA_TRUST_COOKIE, "")
            ):
                finish_mfa_login(canonical_username, mfa)
                return redirect(url_for(post_login_endpoint()))
            return redirect(url_for("mfa_verify" if mfa.get("enabled") else "mfa_setup"))
        attempts.append(now)
        flash("Usuario o contraseña incorrectos.", "error")
    return render_template("login.html")


def pending_identity():
    username = session.get("pending_username", "")
    if not username:
        return None
    if session.get("pending_primary"):
        return username if hmac.compare_digest(username, os.environ["ADMIN_USERNAME"]) else None
    canonical, value = find_web_user(username)
    if not canonical or not value:
        return None
    if not hmac.compare_digest(
        session.get("pending_credential_version", ""), value.get("credential_version", "")
    ):
        return None
    return canonical


def finish_mfa_login(username, mfa):
    primary = bool(session.get("pending_primary"))
    credential_version = session.get("pending_credential_version", "")
    session.clear()
    session["authenticated"] = True
    session["mfa_verified"] = True
    session["mfa_version"] = mfa.get("version", "")
    session["username"] = username
    session["is_primary_admin"] = primary
    session["credential_version"] = credential_version
    session.permanent = True
    csrf_token()


@app.route("/2fa", methods=["GET", "POST"])
def mfa_verify():
    username = pending_identity()
    if not username:
        session.clear()
        return redirect(url_for("login"))
    _, mfa = find_mfa_record(username)
    if not mfa or not mfa.get("enabled"):
        return redirect(url_for("mfa_setup"))
    if request.method == "POST":
        client = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
        now = time.monotonic()
        attempts = login_attempts[f"2fa:{client}"]
        while attempts and attempts[0] < now - 300:
            attempts.popleft()
        if len(attempts) >= 10:
            abort(429, "Demasiados intentos; prueba de nuevo en unos minutos")
        if consume_second_factor(username, request.form.get("code", "")):
            attempts.clear()
            _, current_mfa = find_mfa_record(username)
            finish_mfa_login(username, current_mfa)
            response = redirect(url_for(post_login_endpoint()))
            if request.form.get("remember_device") == "yes":
                remember_trusted_device(response, username)
            return response
        attempts.append(now)
        flash("Código incorrecto o ya utilizado.", "error")
    return render_template("mfa.html", mode="verify", username=username)


@app.route("/2fa/configurar", methods=["GET", "POST"])
def mfa_setup():
    username = pending_identity()
    if not username:
        session.clear()
        return redirect(url_for("login"))
    _, mfa = ensure_mfa_record(username)
    if mfa.get("enabled"):
        return redirect(url_for("mfa_verify"))
    if request.method == "POST":
        counter = matched_totp_counter(mfa.get("secret", ""), request.form.get("code", "").strip())
        if counter is None:
            flash("El código no es válido. Comprueba la hora del móvil e inténtalo de nuevo.", "error")
        else:
            recovery_codes = new_recovery_codes()

            def enable(values):
                _, value = find_mfa_record(username, values)
                if value is None:
                    raise ValueError("No existe la configuración 2FA")
                value.update(
                    enabled=True,
                    enabled_at=int(time.time()),
                    last_counter=counter,
                    recovery_codes=[recovery_digest(code) for code in recovery_codes],
                    version=secrets.token_urlsafe(16),
                )

            update_mfa_records(enable)
            _, current_mfa = find_mfa_record(username)
            finish_mfa_login(username, current_mfa)
            session["new_recovery_codes"] = recovery_codes
            response = redirect(url_for("mfa_recovery_codes"))
            if request.form.get("remember_device") == "yes":
                remember_trusted_device(response, username)
            return response
    return render_template("mfa.html", mode="setup", username=username, secret=mfa.get("secret", ""))


@app.get("/2fa/qr.svg")
def mfa_qr():
    username = pending_identity()
    if not username:
        abort(403)
    _, mfa = ensure_mfa_record(username)
    if mfa.get("enabled"):
        abort(404)
    uri = pyotp.TOTP(mfa["secret"]).provisioning_uri(name=username, issuer_name="MeshPulse")
    output = io.BytesIO()
    qrcode.make(uri, image_factory=SvgPathImage, box_size=8, border=2).save(output)
    return app.response_class(output.getvalue(), mimetype="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.get("/2fa/recuperacion")
@logged_in
def mfa_recovery_codes():
    codes = session.pop("new_recovery_codes", None)
    if not codes:
        return redirect(url_for(post_login_endpoint()))
    return render_template(
        "mfa.html", mode="recovery", recovery_codes=codes,
        recovery_return=session.pop("recovery_return", post_login_endpoint()),
    )


@app.get("/seguridad")
@logged_in
def security_settings():
    username = session.get("username", "")
    _, mfa = find_mfa_record(username)
    now = int(time.time())
    trusted_devices = [
        device for device in (mfa or {}).get("trusted_devices", [])
        if isinstance(device, dict) and int(device.get("expires_at", 0)) > now
    ]
    return render_template(
        "security.html",
        mfa=mfa or {},
        recovery_count=len((mfa or {}).get("recovery_codes", [])),
        trusted_devices=trusted_devices,
        must_change_password=must_change_password(),
    )


@app.post("/seguridad/password/cambiar")
@logged_in
def change_own_password():
    if not must_change_password():
        abort(403)
    try:
        password = validate_web_password()

        def change(values):
            canonical = next(
                (name for name in values if name.casefold() == session.get("username", "").casefold()), None
            )
            if canonical is None:
                raise ValueError("El usuario no existe")
            values[canonical]["password_hash"] = generate_password_hash(password)
            values[canonical]["credential_version"] = secrets.token_urlsafe(16)
            values[canonical].pop("must_change_password", None)

        update_web_users(change)
        session.clear()
        flash("Contraseña actualizada. Inicia sesión de nuevo y configura el 2FA si se te ha pedido.", "success")
    except ValueError as error:
        flash(str(error), "error")
    return redirect(url_for("login"))


@app.post("/seguridad/2fa/regenerar")
@logged_in
def reset_own_mfa():
    username = session.get("username", "")
    if not is_primary_admin():
        abort(403)
    if not consume_second_factor(username, request.form.get("code", "")):
        flash("Código incorrecto o ya utilizado. Espera al siguiente código del autenticador.", "error")
        return redirect(url_for("users"))

    def reset(values):
        stored_name, _ = find_mfa_record(username, values)
        if stored_name:
            del values[stored_name]

    update_mfa_records(reset)
    session.clear()
    response = redirect(url_for("login"))
    response.delete_cookie(MFA_TRUST_COOKIE, secure=True, httponly=True, samesite="Strict")
    flash("2FA eliminado. Inicia sesión para configurar un autenticador nuevo.", "success")
    return response


@app.post("/seguridad/codigos-recuperacion")
@logged_in
def regenerate_recovery_codes():
    username = session.get("username", "")
    if not consume_second_factor(username, request.form.get("code", "")):
        flash("Código incorrecto o ya utilizado. Espera al siguiente código del autenticador.", "error")
        return redirect(url_for("users"))
    recovery_codes = new_recovery_codes()

    def replace(values):
        _, value = find_mfa_record(username, values)
        if value is None:
            raise ValueError("No existe la configuración 2FA")
        value["recovery_codes"] = [recovery_digest(code) for code in recovery_codes]

    update_mfa_records(replace)
    session["new_recovery_codes"] = recovery_codes
    session["recovery_return"] = "users"
    return redirect(url_for("mfa_recovery_codes"))


@app.post("/seguridad/dispositivos/eliminar")
@logged_in
def forget_trusted_devices():
    username = session.get("username", "")

    def forget(values):
        _, value = find_mfa_record(username, values)
        if value is not None:
            value["trusted_devices"] = []

    update_mfa_records(forget)
    flash("Se han olvidado todos los dispositivos. El 2FA volverá a pedirse tras iniciar sesión.", "success")
    response = redirect(url_for("users"))
    response.delete_cookie(MFA_TRUST_COOKIE, secure=True, httponly=True, samesite="Strict")
    return response


@app.post("/logout")
@logged_in
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/usuarios")
@primary_admin
def users():
    records = mfa_records()
    _, primary_mfa = find_mfa_record(os.environ["ADMIN_USERNAME"], records)
    _, primary_record = find_web_user(os.environ["ADMIN_USERNAME"])
    current_mfa = find_mfa_record(session.get("username", ""))[1]
    now = int(time.time())
    trusted_devices = [
        device for device in (current_mfa or {}).get("trusted_devices", [])
        if isinstance(device, dict) and int(device.get("expires_at", 0)) > now
    ]
    primary_folded = os.environ["ADMIN_USERNAME"].casefold()
    additional_users = [
        {
            "username": name,
            "created_at": value.get("created_at"),
            "role": value.get("role", "admin"),
            "message_id": value.get("message_id", ""),
            "channels": value.get("channels", []),
            "view_network": bool(value.get("view_network")),
            "read_node_messages": bool(value.get("read_node_messages")),
            "generate_devices": bool(value.get("generate_devices")),
            "mfa_enabled": bool((find_mfa_record(name, records)[1] or {}).get("enabled", False)),
        }
        for name, value in sorted(web_users().items(), key=lambda item: item[0].casefold())
        if name.casefold() != primary_folded
    ]
    return render_template(
        "users.html",
        primary_username=os.environ["ADMIN_USERNAME"],
        primary_message_id=str((primary_record or {}).get("message_id", "")),
        primary_mfa_enabled=bool(primary_mfa and primary_mfa.get("enabled")),
        additional_users=additional_users,
        recovery_count=len((current_mfa or {}).get("recovery_codes", [])),
        trusted_devices=trusted_devices,
        channel_names=sorted((name for name in channel_keys() if name.casefold() != "pki"), key=str.casefold),
    )


@app.get("/usuarios/<username>")
@primary_admin
def web_user_detail(username):
    canonical, value = find_web_user(username)
    if canonical is None:
        abort(404)
    _, mfa = find_mfa_record(canonical)
    return render_template(
        "user_detail.html",
        user={
            "username": canonical,
            "created_at": value.get("created_at"),
            "mfa_enabled": bool(mfa and mfa.get("enabled")),
            "mfa_enabled_at": (mfa or {}).get("enabled_at"),
            "recovery_count": len((mfa or {}).get("recovery_codes", [])),
            "trusted_devices": len([
                device for device in (mfa or {}).get("trusted_devices", [])
                if isinstance(device, dict) and int(device.get("expires_at", 0)) > int(time.time())
            ]),
            "role": value.get("role", "admin"),
            "message_id": value.get("message_id", ""),
            "channels": value.get("channels", []),
            "view_network": bool(value.get("view_network")),
            "read_node_messages": bool(value.get("read_node_messages")),
            "generate_devices": bool(value.get("generate_devices")),
        },
        is_primary_user=canonical.casefold() == os.environ["ADMIN_USERNAME"].casefold(),
        channel_names=sorted((name for name in channel_keys() if name.casefold() != "pki"), key=str.casefold),
    )


def validate_web_password():
    password = request.form.get("password", "")
    if password != request.form.get("confirmation", ""):
        raise ValueError("Las contraseñas no coinciden")
    if not 12 <= len(password) <= 128:
        raise ValueError("La contraseña debe tener entre 12 y 128 caracteres")
    return password


@app.post("/usuarios")
@primary_admin
def create_web_user():
    username = request.form.get("username", "").strip()
    try:
        if not USERNAME_RE.fullmatch(username):
            raise ValueError("El usuario sólo puede contener letras, números, punto, guion y guion bajo")
        if username.casefold() == os.environ["ADMIN_USERNAME"].casefold():
            raise ValueError("Ese nombre pertenece al administrador principal")
        password_hash = generate_password_hash(validate_web_password())
        role, message_id, channels, view_network, read_node_messages, generate_devices = requested_web_access()

        def add(values):
            if len(values) >= 50:
                raise ValueError("Se ha alcanzado el límite de 50 usuarios adicionales")
            if any(name.casefold() == username.casefold() for name in values):
                raise ValueError("Ya existe un usuario con ese nombre")
            ensure_unique_message_id(values, message_id)
            values[username] = {
                "password_hash": password_hash,
                "credential_version": secrets.token_urlsafe(16),
                "created_at": int(time.time()),
                "role": role,
                "message_id": message_id,
                "channels": channels,
                "view_network": view_network,
                "read_node_messages": read_node_messages,
                "generate_devices": generate_devices,
            }

        update_web_users(add)
        flash(f"Usuario {username} creado.", "success")
    except ValueError as error:
        flash(str(error), "error")
    return redirect(url_for("users"))


@app.post("/usuarios/<username>/acceso")
@primary_admin
def update_web_user_access(username):
    try:
        role, message_id, channels, view_network, read_node_messages, generate_devices = requested_web_access()

        def update(values):
            canonical = next((name for name in values if name.casefold() == username.casefold()), None)
            if canonical is None:
                raise ValueError("El usuario no existe")
            ensure_unique_message_id(values, message_id, exclude=canonical)
            values[canonical].update(
                role=role, message_id=message_id, channels=channels,
                view_network=view_network, read_node_messages=read_node_messages,
                generate_devices=generate_devices,
                credential_version=secrets.token_urlsafe(16),
            )

        update_web_users(update)
        flash(f"Permisos de {username} actualizados. Sus sesiones anteriores se han cerrado.", "success")
    except ValueError as error:
        flash(str(error), "error")
    canonical, _ = find_web_user(username)
    return redirect(url_for("web_user_detail", username=canonical)) if canonical else redirect(url_for("users"))


@app.post("/usuarios/<username>/password")
@primary_admin
def rotate_web_user_password(username):
    try:
        password_hash = generate_password_hash(validate_web_password())

        def rotate(values):
            canonical = next((name for name in values if name.casefold() == username.casefold()), None)
            if canonical is None:
                raise ValueError("El usuario no existe")
            values[canonical]["password_hash"] = password_hash
            values[canonical]["credential_version"] = secrets.token_urlsafe(16)

        update_web_users(rotate)
        flash(f"Contraseña de {username} actualizada.", "success")
    except ValueError as error:
        flash(str(error), "error")
    canonical, _ = find_web_user(username)
    return redirect(url_for("web_user_detail", username=canonical)) if canonical else redirect(url_for("users"))


@app.post("/usuarios/<username>/eliminar")
@primary_admin
def delete_web_user(username):
    if username.casefold() == os.environ["ADMIN_USERNAME"].casefold():
        abort(400, "El administrador principal no puede eliminarse desde la web")
    try:
        def delete(values):
            canonical = next((name for name in values if name.casefold() == username.casefold()), None)
            if canonical is None:
                raise ValueError("El usuario no existe")
            del values[canonical]

        update_web_users(delete)
        update_mfa_records(lambda values: values.pop(
            next((name for name in values if name.casefold() == username.casefold()), ""), None
        ))
        canonical_casefold = username.casefold()

        def forget_favorites(values):
            values.pop(next((name for name in values if name.casefold() == canonical_casefold), ""), None)

        update_favorites(forget_favorites)
        owners = node_owners()
        remaining_owners = {
            node_name: owner for node_name, owner in owners.items()
            if owner.casefold() != canonical_casefold
        }
        if remaining_owners != owners:
            write_node_owners(remaining_owners)
        mesh_sender.delete_identity(username)
        try:
            if DATABASE_FILE.exists():
                with sqlite3.connect(DATABASE_FILE, timeout=20) as connection:
                    columns = {row[1] for row in connection.execute("PRAGMA table_info(messages)")}
                    if "private_user" in columns:
                        connection.execute(
                            "DELETE FROM messages WHERE private_user=?", (username.casefold(),)
                        )
        except sqlite3.Error as error:
            app.logger.warning("No se pudo borrar el historial PKI de %s: %s", username, error)
        flash(f"Usuario {username} eliminado.", "success")
    except ValueError as error:
        flash(str(error), "error")
    return redirect(url_for("users"))


@app.post("/usuarios/<username>/2fa/reiniciar")
@primary_admin
def reset_web_user_mfa(username):
    if username.casefold() == os.environ["ADMIN_USERNAME"].casefold():
        abort(400, "El 2FA del administrador principal sólo puede recuperarse con sus códigos de emergencia")
    canonical, _ = find_web_user(username)
    if canonical is None:
        abort(404)

    def reset(values):
        stored_name, _ = find_mfa_record(canonical, values)
        if stored_name:
            del values[stored_name]

    update_mfa_records(reset)
    flash(f"2FA de {canonical} eliminado. Sus sesiones se han cerrado y deberá configurarlo de nuevo.", "success")
    return redirect(url_for("web_user_detail", username=canonical))


@app.get("/")
@logged_in
def dashboard():
    snapshot = network_snapshot()
    users = visible_node_users()
    registrations = registered_nodes(users, snapshot["nodes"], node_links())
    mark_owned_routes(snapshot["nodes"], registrations)
    visible_nodes = snapshot["nodes"][:DASHBOARD_NODE_LIMIT]
    return render_template(
        "dashboard.html",
        users=users,
        registered_nodes=registrations,
        observed_nodes=visible_nodes,
        observed_total=len(snapshot["nodes"]),
        observed_limit=DASHBOARD_NODE_LIMIT,
        network_stats=snapshot["stats"],
        collector=snapshot["collector"],
        channel_names=sorted(channel_keys(), key=str.casefold),
    )


@app.get("/favoritos")
@logged_in
def favorites():
    snapshot = network_snapshot()
    nodes_by_id = {node["node_id"].lower(): node for node in snapshot["nodes"]}
    items = []
    for node_id, entry in user_favorites(session.get("username", "")).items():
        items.append({
            "node_id": node_id,
            "comment": entry.get("comment", ""),
            "created_at": entry.get("created_at"),
            "node": nodes_by_id.get(node_id),
        })
    items.sort(key=lambda item: (-(item["created_at"] or 0), item["node_id"]))
    return render_template("favorites.html", favorite_nodes=items)


def favorite_node_exists(node_id_value):
    try:
        connection = database()
        if connection is None:
            return False
        with contextlib.closing(connection):
            return connection.execute(
                "SELECT 1 FROM nodes WHERE node_id=?", (node_id_value,)
            ).fetchone() is not None
    except sqlite3.Error as error:
        app.logger.warning("No se pudo comprobar el nodo %s: %s", node_id_value, error)
        return False


@app.post("/favoritos/<node_id_value>/guardar")
@logged_in
def save_node_favorite(node_id_value):
    if not NODE_ID_RE.fullmatch(node_id_value):
        abort(404)
    comment = request.form.get("comment", "").strip()
    if len(comment.encode("utf-8")) > FAVORITE_COMMENT_MAX:
        flash(f"El comentario no puede superar {FAVORITE_COMMENT_MAX} bytes", "error")
        return redirect(url_for("node_detail", node_id_value=node_id_value))
    node_id_value = node_id_value.lower()
    if not favorite_node_exists(node_id_value):
        flash("Ese nodo no pertenece a la red observada.", "error")
        return redirect(url_for("favorites"))
    username = session.get("username", "")

    def save(values):
        entries = values.setdefault(username, {})
        if node_id_value in entries:
            entries[node_id_value]["comment"] = comment
        else:
            entries[node_id_value] = {"comment": comment, "created_at": int(time.time())}

    update_favorites(save)
    flash("Favorito guardado.", "success")
    return redirect(url_for("node_detail", node_id_value=node_id_value))


@app.post("/favoritos/<node_id_value>/quitar")
@logged_in
def remove_node_favorite(node_id_value):
    if not NODE_ID_RE.fullmatch(node_id_value):
        abort(404)
    node_id_value = node_id_value.lower()
    username = session.get("username", "")

    def remove(values):
        entries = values.get(username)
        if isinstance(entries, dict):
            entries.pop(node_id_value, None)
            if not entries:
                values.pop(username, None)

    update_favorites(remove)
    flash("Favorito eliminado.", "success")
    return redirect(url_for("favorites"))


@app.get("/canales")
@logged_in
def configuration():
    return render_template(
        "configuration.html",
        channel_names=sorted(channel_keys(), key=str.casefold),
    )


@app.post("/canales/compartir")
@logged_in
def share_channels():
    try:
        selected, uplinks, downlinks, positions, precise_positions = requested_channel_share()
        share_url = channel_share_url(
            selected,
            uplinks=uplinks,
            downlinks=downlinks,
            positions=positions,
            precise_positions=precise_positions,
        )
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("configuration"))

    output = io.BytesIO()
    qrcode.make(share_url, image_factory=SvgPathImage, box_size=7, border=2).save(output)
    response = app.make_response(render_template(
        "configuration.html",
        channel_names=sorted(channel_keys(), key=str.casefold),
        share_url=share_url,
        share_qr=base64.b64encode(output.getvalue()).decode("ascii"),
        shared_channels=selected,
        shared_uplinks=uplinks,
        shared_downlinks=downlinks,
        shared_positions=positions,
        shared_precise_positions=precise_positions,
    ))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/configuracion")
@primary_admin
def settings():
    return render_template(
        "settings.html",
        retention_days=retention_days(),
        min_retention_days=MIN_RETENTION_DAYS,
        max_retention_days=MAX_RETENTION_DAYS,
    )


@app.post("/configuracion/retencion")
@primary_admin
def update_retention():
    try:
        days = int(request.form.get("retention_days", ""))
        if not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS:
            raise ValueError
        save_retention_days(days)
        flash(f"Periodo de retención actualizado a {days} días.", "success")
    except (TypeError, ValueError):
        flash(
            f"Introduce un periodo entre {MIN_RETENTION_DAYS} y {MAX_RETENTION_DAYS} días.",
            "error",
        )
    except (OSError, sqlite3.Error) as error:
        app.logger.error("No se pudo guardar el periodo de retención: %s", error)
        flash("No se pudo guardar el periodo de retención.", "error")
    return redirect(url_for("settings"))


def mqtt_sharing_config():
    try:
        values = json.loads(MQTT_SHARING_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        values = {}
    destinations = values.get("destinations", {}) if isinstance(values, dict) else {}
    rules = values.get("rules", []) if isinstance(values, dict) else []
    return {
        "destinations": destinations if isinstance(destinations, dict) else {},
        "rules": rules if isinstance(rules, list) else [],
    }


def mqtt_sharing_state():
    try:
        values = json.loads(MQTT_SHARING_STATE_FILE.read_text(encoding="utf-8"))
        return values if isinstance(values, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def write_mqtt_sharing_config(values):
    MQTT_SHARING_FILE.parent.mkdir(parents=True, exist_ok=True)
    MQTT_SHARING_LOCK.touch(exist_ok=True)
    with MQTT_SHARING_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        descriptor, temporary = tempfile.mkstemp(dir=MQTT_SHARING_FILE.parent, prefix="mqtt-sharing-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, MQTT_SHARING_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def remove_node_sharing_rules(node_id_value):
    """Remove forwarding rules and destinations left unused by a deleted node."""
    node_id_value = node_id_value.casefold()
    config = mqtt_sharing_config()
    config["rules"] = [
        rule for rule in config["rules"]
        if rule.get("node_id", "").casefold() != node_id_value
    ]
    used_destinations = {
        rule.get("destination") for rule in config["rules"] if rule.get("destination")
    }
    config["destinations"] = {
        destination_id: destination
        for destination_id, destination in config["destinations"].items()
        if destination_id in used_destinations
    }
    write_mqtt_sharing_config(config)


def remove_node_favorites(node_id_value):
    """Forget the node from every web user's private favorites."""
    node_id_value = node_id_value.casefold()

    def remove(values):
        for username, entries in list(values.items()):
            for stored_id in list(entries):
                if stored_id.casefold() == node_id_value:
                    del entries[stored_id]
            if not entries:
                del values[username]

    update_favorites(remove)


def delete_observed_node(node_id_value):
    """Delete a node and all data that could recreate it from stored history."""
    node_num = int(node_id_value[1:], 16)
    if not DATABASE_FILE.exists():
        return False
    with contextlib.closing(sqlite3.connect(DATABASE_FILE, timeout=20)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        exists = connection.execute(
            "SELECT 1 FROM nodes WHERE node_num=?", (node_num,)
        ).fetchone()
        if exists is None:
            return False
        with connection:
            for table in ("positions", "telemetry", "messages"):
                connection.execute(f"DELETE FROM {table} WHERE node_num=?", (node_num,))
            # Keeping packets received through this gateway would make the
            # collector recreate the node after a restart.
            connection.execute(
                "DELETE FROM packets WHERE sender_num=? OR LOWER(gateway_id)=LOWER(?)",
                (node_num, node_id_value),
            )
            connection.execute("DELETE FROM nodes WHERE node_num=?", (node_num,))
    return True


def owned_nodes_for_sharing():
    snapshot = network_snapshot()
    registrations = registered_nodes(node_users(), snapshot["nodes"], node_links())
    result = []
    seen = set()
    for registration in registrations:
        node = registration.get("node")
        if not node or not node.get("node_id") or node["node_id"].lower() in seen:
            continue
        seen.add(node["node_id"].lower())
        result.append(node)
    return sorted(result, key=lambda node: (node.get("long_name") or node.get("node_id")).casefold())


@app.get("/mqtt")
@logged_in
def mqtt_sharing():
    config = mqtt_sharing_config()
    states = mqtt_sharing_state().get("connections", {})
    nodes = owned_nodes_for_sharing()
    node_names = {
        node["node_id"].lower(): node.get("long_name") or node.get("short_name") or node["node_id"]
        for node in nodes
    }
    rules = []
    for rule in config["rules"]:
        item = dict(rule)
        item["state_key"] = f"{item.get('destination', '')}:{item.get('node_id', '').lower()}"
        item["node_name"] = node_names.get(item.get("node_id", "").lower(), item.get("node_id", "Nodo"))
        item["destination_name"] = config["destinations"].get(item.get("destination"), {}).get(
            "name", item.get("destination", "Destino")
        )
        rules.append(item)
    return render_template(
        "mqtt_sharing.html", destinations=config["destinations"], connection_states=states,
        rules=rules, owned_nodes=nodes, shareable_kinds=SHAREABLE_PACKET_KINDS,
        destination_presets=MQTT_DESTINATION_PRESETS, users=node_users(),
    )


@app.post("/mqtt/reglas")
@logged_in
def save_mqtt_sharing_rule():
    node_id_value = request.form.get("node_id", "").strip().lower()
    preset_name = request.form.get("destination", "").strip()
    preset = MQTT_DESTINATION_PRESETS.get(preset_name)
    kinds = sorted(set(request.form.getlist("kinds")) & set(SHAREABLE_PACKET_KINDS))
    try:
        owned_ids = {node["node_id"].lower() for node in owned_nodes_for_sharing()}
        config = mqtt_sharing_config()
        if node_id_value not in owned_ids:
            raise ValueError("Selecciona uno de tus nodos MQTT.")
        if not preset:
            raise ValueError("Selecciona Meshtastic España o Meshtastic.org.")
        if not kinds:
            raise ValueError("Selecciona al menos un tipo de información.")
        destination_id = preset["id"]
        config["destinations"][destination_id] = {
            key: value for key, value in preset.items() if key != "id"
        } | {"enabled": True}
        config["rules"] = [
            rule for rule in config["rules"]
            if not (rule.get("node_id", "").lower() == node_id_value and rule.get("destination") == destination_id)
        ]
        config["rules"].append({"node_id": node_id_value, "destination": destination_id, "kinds": kinds})
        write_mqtt_sharing_config(config)
        flash("Regla de compartición guardada.", "success")
    except (ValueError, OSError) as error:
        flash(str(error), "error")
    return redirect(url_for("mqtt_sharing"))


@app.post("/mqtt/reglas/<int:rule_index>/eliminar")
@logged_in
def delete_mqtt_sharing_rule(rule_index):
    config = mqtt_sharing_config()
    if rule_index < 0 or rule_index >= len(config["rules"]):
        abort(404)
    destination_id = config["rules"].pop(rule_index).get("destination")
    if destination_id and not any(rule.get("destination") == destination_id for rule in config["rules"]):
        config["destinations"].pop(destination_id, None)
    write_mqtt_sharing_config(config)
    flash("Regla de compartición eliminada.", "success")
    return redirect(url_for("mqtt_sharing"))


@app.get("/equipos")
@logged_in
def devices():
    return render_template(
        "devices.html",
        mqtt_domain=os.environ.get("MQTT_DOMAIN", "mqtt.dominio.com"),
        mqtt_plain_port=os.environ.get("MQTT_PLAIN_PORT", "1883"),
        mqtt_root=os.environ.get("MQTT_ROOT", "meshpulse"),
        channel_names=sorted(allowed_channel_names(), key=str.casefold),
    )


@app.post("/api/equipos/canales")
@logged_in
def api_device_channel_url():
    try:
        selected, uplinks, downlinks, positions, precise_positions = requested_channel_share()
        allowed = set(allowed_channel_names())
        if any(name not in allowed for name in selected):
            raise ValueError("No tienes permiso para usar uno de los canales seleccionados.")
        share_url = channel_share_url(
            selected,
            uplinks=uplinks,
            downlinks=downlinks,
            positions=positions,
            precise_positions=precise_positions,
        )
        response = app.make_response({"url": share_url})
        response.headers["Cache-Control"] = "no-store"
        return response
    except ValueError as error:
        return {"error": str(error)}, 400


def backup_node_label(path):
    label = path.stem
    previous = None
    while label != previous:
        previous = label
        label = BACKUP_TIMESTAMP_RE.sub("", label)
    return label


def enforce_backup_limit():
    grouped = defaultdict(list)
    for path in BACKUP_DIR.iterdir():
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml", ".cfg"}:
            grouped[backup_node_label(path).casefold()].append(path)
    for paths in grouped.values():
        paths.sort(key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
        for expired in paths[BACKUPS_PER_NODE:]:
            expired.unlink(missing_ok=True)


def backup_files():
    enforce_backup_limit()
    result = []
    for path in BACKUP_DIR.iterdir():
        if path.suffix.lower() not in {".yaml", ".yml", ".cfg"}:
            continue
        if not path.is_file():
            continue
        stat = path.stat()
        result.append({
            "name": path.name, "size": stat.st_size, "created_at": stat.st_mtime,
            "node": backup_node_label(path),
            "direct_restore": path.suffix.lower() in {".yaml", ".yml"},
        })
    return sorted(result, key=lambda item: item["created_at"], reverse=True)


def backup_groups():
    grouped = defaultdict(list)
    for backup in backup_files():
        grouped[backup["node"]].append(backup)
    return [
        {"node": node, "backups": backups}
        for node, backups in sorted(grouped.items(), key=lambda item: item[0].casefold())
    ]


def connection_arguments(target):
    try:
        ipaddress.ip_address(target)
    except ValueError as error:
        raise ValueError("Introduce una dirección IP válida") from error
    return ["--host", target]


def safe_backup_path(filename):
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.(?:yaml|yml|cfg)", filename or "", re.IGNORECASE):
        abort(404)
    path = BACKUP_DIR / filename
    if not path.is_file():
        abort(404)
    return path


@app.get("/equipos/backups")
@logged_in
def device_backups():
    backups = backup_files()
    return render_template(
        "device_backups.html", backups=backups, groups=backup_groups()
    )


@app.post("/equipos/backups")
@logged_in
def create_device_backup():
    target = request.form.get("target", "").strip()
    label = re.sub(r"[^A-Za-z0-9_-]+", "-", request.form.get("label", "").strip()).strip("-")[:48]
    label = label or "nodo-meshtastic"
    filename = f"{label}-{time.strftime('%Y-%m-%d-%H%M%S')}.yaml"
    destination = BACKUP_DIR / filename
    try:
        args = connection_arguments(target)
        with BACKUP_LOCK.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run(
                ["python", "/app/node_backup.py", "export", *args, "--output", str(destination)],
                capture_output=True, text=True, timeout=120, check=False,
            )
        if result.returncode or not destination.is_file():
            destination.unlink(missing_ok=True)
            raise RuntimeError(result.stderr.strip() or "El nodo no devolvió una configuración")
        destination.chmod(0o600)
        enforce_backup_limit()
        flash(f"Backup {filename} creado correctamente.", "success")
    except BlockingIOError:
        flash("Ya hay otra operación de backup o restauración en curso.", "warning")
    except (ValueError, subprocess.TimeoutExpired, RuntimeError) as error:
        destination.unlink(missing_ok=True)
        app.logger.warning("Backup Meshtastic fallido: %s", error)
        flash(f"No se pudo crear el backup: {error}", "error")
    return redirect(url_for("device_backups"))


@app.post("/equipos/backups/importar")
@logged_in
def import_device_backup():
    uploaded = request.files.get("backup")
    original = Path(uploaded.filename or "").name if uploaded else ""
    suffix = Path(original).suffix.lower()
    if not uploaded or suffix not in {".yaml", ".yml", ".cfg"}:
        flash("Selecciona un backup .yaml, .yml o .cfg válido.", "error")
        return redirect(url_for("device_backups"))
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(original).stem).strip("-")[:60] or "backup-usb"
    destination = BACKUP_DIR / f"{stem}-{time.strftime('%Y-%m-%d-%H%M%S')}{suffix}"
    uploaded.save(destination)
    if not destination.stat().st_size:
        destination.unlink(missing_ok=True)
        flash("El backup seleccionado está vacío.", "error")
    else:
        destination.chmod(0o600)
        enforce_backup_limit()
        flash(f"Backup {destination.name} guardado en MeshPulse.", "success")
    return redirect(url_for("device_backups"))


@app.get("/equipos/backups/<filename>")
@logged_in
def download_device_backup(filename):
    path = safe_backup_path(filename)
    response = send_from_directory(BACKUP_DIR, path.name, as_attachment=True)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/equipos/backups/<filename>/borrar")
@logged_in
def delete_device_backup(filename):
    path = safe_backup_path(filename)
    path.unlink()
    flash(f"Backup {path.name} borrado.", "success")
    return redirect(url_for("device_backups"))


@app.post("/equipos/backups/<filename>/restaurar")
@logged_in
def restore_device_backup(filename):
    path = safe_backup_path(filename)
    if path.suffix.lower() == ".cfg":
        flash("Los backups .cfg se restauran desde Chrome con Meshtastic Web después de descargarlos.", "warning")
        return redirect(url_for("device_backups"))
    if request.form.get("confirmation", "").strip() != "RESTAURAR":
        flash("Escribe RESTAURAR para confirmar la operación.", "error")
        return redirect(url_for("device_backups"))
    try:
        args = connection_arguments(request.form.get("target", "").strip())
        with BACKUP_LOCK.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run(
                ["python", "/app/node_backup.py", "restore", *args, "--input", str(path)],
                capture_output=True, text=True, timeout=180, check=False,
            )
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "El nodo rechazó la configuración")
        flash(f"Backup {path.name} restaurado. El nodo puede tardar unos segundos en reiniciarse.", "success")
    except BlockingIOError:
        flash("Ya hay otra operación de backup o restauración en curso.", "warning")
    except (ValueError, subprocess.TimeoutExpired, RuntimeError) as error:
        app.logger.warning("Restauración Meshtastic fallida: %s", error)
        flash(f"No se pudo restaurar el backup: {error}", "error")
    return redirect(url_for("device_backups"))


@app.get("/grupos")
@logged_in
def groups():
    requested_channel = request.args.get("canal", "").strip()
    try:
        page = max(1, int(request.args.get("pagina", "1")))
    except ValueError:
        page = 1
    per_page = 200
    grouped = {}

    def add_group(name, count=0, last_message_at=None):
        if not name or name.casefold() == "pki":
            return
        key = name.casefold()
        current = grouped.setdefault(key, {"name": name, "count": 0, "last_message_at": None})
        current["count"] += count
        if last_message_at and (not current["last_message_at"] or last_message_at > current["last_message_at"]):
            current["last_message_at"] = last_message_at

    allowed_channels = allowed_channel_names()
    allowed_folded = {name.casefold() for name in allowed_channels}
    for channel_name in allowed_channels:
        add_group(channel_name)

    messages = []
    total_messages = 0
    total_pages = 1
    connection = None
    try:
        connection = database()
        if connection is not None:
            for row in connection.execute(
                """SELECT channel_id,COUNT(*) count,MAX(last_message_at) last_message_at FROM (
                     SELECT channel_id,node_num,
                       COALESCE('p:' || packet_id,'m:' || id) message_key,
                       MAX(received_at) last_message_at
                     FROM messages WHERE channel_id IS NOT NULL AND TRIM(channel_id) != ''
                     AND UPPER(channel_id) != 'PKI'
                     GROUP BY channel_id COLLATE NOCASE,node_num,message_key
                   ) GROUP BY channel_id COLLATE NOCASE"""
            ):
                if row["channel_id"].casefold() in allowed_folded:
                    add_group(row["channel_id"], row["count"], row["last_message_at"])

        group_list = sorted(
            grouped.values(),
            key=lambda item: (item["last_message_at"] is None, -(item["last_message_at"] or 0), item["name"].casefold()),
        )
        selected_channel = grouped.get(requested_channel.casefold(), {}).get("name")
        if selected_channel is None and group_list:
            selected_channel = group_list[0]["name"]

        if connection is not None and selected_channel:
            total_messages = connection.execute(
                """SELECT COUNT(*) FROM (
                     SELECT 1 FROM messages WHERE channel_id=? COLLATE NOCASE
                     GROUP BY node_num,COALESCE('p:' || packet_id,'m:' || id)
                   )""",
                (selected_channel,),
            ).fetchone()[0]
            total_pages = max(1, (total_messages + per_page - 1) // per_page)
            page = min(page, total_pages)
            rows = connection.execute(
                """SELECT MIN(m.received_at) received_at,MIN(m.channel_id) channel_id,
                   MIN(m.text) text,m.node_num,n.node_id,
                   COALESCE(n.long_name,n.short_name,n.node_id,'Nodo ' || m.node_num) node_name,
                   GROUP_CONCAT(DISTINCT m.gateway_id) gateway_ids
                   FROM messages m LEFT JOIN nodes n ON n.node_num=m.node_num
                   WHERE m.channel_id=? COLLATE NOCASE
                   GROUP BY m.node_num,COALESCE('p:' || m.packet_id,'m:' || m.id)
                   ORDER BY MAX(m.received_at) DESC
                   LIMIT ? OFFSET ?""",
                (selected_channel, per_page, (page - 1) * per_page),
            ).fetchall()
            messages = [dict(row) for row in reversed(rows)]
            gateway_nodes = {
                row["node_id"].lower(): dict(row)
                for row in connection.execute(
                    "SELECT node_id,long_name,short_name FROM nodes WHERE node_id IS NOT NULL"
                )
            }
            for message in messages:
                gateway_ids = dict.fromkeys(filter(None, (message.pop("gateway_ids", "") or "").split(",")))
                message["gateways"] = []
                for gateway_id in gateway_ids:
                    gateway = gateway_nodes.get(gateway_id.lower(), {})
                    message["gateways"].append({
                        "node_id": gateway_id.lower(),
                        "name": gateway.get("long_name") or gateway.get("short_name") or gateway_id.lower(),
                    })
    except sqlite3.Error as error:
        app.logger.warning("No se pudieron cargar los grupos: %s", error)
        group_list = sorted(grouped.values(), key=lambda item: item["name"].casefold())
        selected_channel = grouped.get(requested_channel.casefold(), {}).get("name")
    finally:
        if connection is not None:
            connection.close()

    return render_template(
        "groups.html", groups=group_list, selected_channel=selected_channel,
        messages=messages, total_messages=total_messages, page=page, total_pages=total_pages,
        max_message_bytes=MAX_TEXT_BYTES,
        message_id=current_message_id(),
        can_send=bool(selected_channel and any(
            name.casefold() == selected_channel.casefold() for name in allowed_channels
        )),
    )


@app.post("/grupos/<path:channel>/enviar")
@logged_in
def send_group_message(channel):
    keys = channel_keys()
    allowed = {name.casefold() for name in allowed_channel_names()}
    configured_channel = next(
        (name for name in keys if name.casefold() == channel.casefold() and name.casefold() in allowed), None
    )
    if configured_channel is None or configured_channel.casefold() == "pki":
        abort(404)
    message = request.form.get("message", "")
    identity_key, long_name, short_name = current_mesh_identity()
    try:
        sender_id = mesh_sender.send(
            configured_channel, keys[configured_channel], message,
            identity_key=identity_key, long_name=long_name, short_name=short_name,
        )
        identity = long_name
        flash(f"Mensaje enviado a {configured_channel} como {identity} ({sender_id}).", "success")
    except SendError as error:
        app.logger.warning("Envío Meshtastic rechazado en %s: %s", configured_channel, error)
        flash(str(error), "error")
    return redirect(url_for("groups", canal=configured_channel))


@app.post("/network/nodes/<node_id_value>/enviar")
@app.post("/mensajes/<node_id_value>/enviar")
@logged_in
def send_direct_message(node_id_value):
    if not NODE_ID_RE.fullmatch(node_id_value):
        abort(404)
    node_id_value = node_id_value.lower()
    keys = channel_keys()
    allowed = {name.casefold() for name in allowed_channel_names()}
    try:
        connection = database()
        if connection is None:
            abort(404)
        with contextlib.closing(connection):
            row = connection.execute(
                "SELECT node_num,node_id,long_name,short_name,last_channel,public_key "
                "FROM nodes WHERE node_id=?",
                (node_id_value,),
            ).fetchone()
            if row is None:
                abort(404)
            node = dict(row)
            configured_channel = latest_shared_channel(
                connection, node["node_num"], keys, allowed
            )
        registrations = registered_nodes(visible_node_users(), [node], node_links())
        if not any(item.get("node") for item in registrations):
            abort(404)

        if configured_channel is None:
            raise SendError("No hay un canal compartido disponible para presentar la identidad al nodo")
        if not node.get("public_key"):
            raise SendError("El nodo todavía no ha publicado su clave pública PKI")

        message = request.form.get("message", "")
        identity_key, long_name, short_name = current_mesh_identity()
        sender_id = mesh_sender.send_direct(
            configured_channel, keys[configured_channel], node["node_num"], node["public_key"],
            message, identity_key, long_name, short_name,
        )
        target_name = node.get("long_name") or node.get("short_name") or node_id_value
        flash(
            f"Mensaje privado PKI enviado a {target_name} como {long_name} ({sender_id}).",
            "success",
        )
    except SendError as error:
        app.logger.warning("Envío Meshtastic directo rechazado para %s: %s", node_id_value, error)
        flash(str(error), "error")
    except sqlite3.Error as error:
        app.logger.warning("No se pudo comprobar el destinatario %s: %s", node_id_value, error)
        abort(404)
    return redirect(url_for("direct_messages", nodo=node_id_value))


@app.get("/mensajes")
@logged_in
def direct_messages():
    """Conversaciones PKI privadas agrupadas por nodo MQTT registrado."""
    connection = database()
    if connection is None:
        return render_template(
            "messages.html", nodes=[], selected_node=None, direct_messages=[],
            total_messages=0, direct_available=False,
            direct_unavailable_reason="Todavía no hay nodos observados.",
            max_direct_message_bytes=MAX_TEXT_BYTES,
        )

    try:
        observed = [dict(row) for row in connection.execute(
            """SELECT node_num,node_id,long_name,short_name,last_seen,last_channel,public_key
               FROM nodes ORDER BY last_seen DESC"""
        )]
        registrations = registered_nodes(visible_node_users(), observed, node_links())
        identity_key, _, _ = current_mesh_identity()
        keys = channel_keys()
        allowed = {name.casefold() for name in allowed_channel_names()}
        nodes = []
        for registration in registrations:
            node = registration.get("node")
            if not node:
                continue
            channel = latest_shared_channel(connection, node["node_num"], keys, allowed)
            summary = connection.execute(
                """SELECT COUNT(*) count,MAX(last_message_at) last_message_at FROM (
                     SELECT MAX(received_at) last_message_at
                     FROM messages WHERE private_user=? AND private_peer_num=?
                     GROUP BY direction,node_num,COALESCE('p:' || packet_id,'m:' || id)
                   )""",
                (identity_key, node["node_num"]),
            ).fetchone()
            nodes.append({
                **node,
                "mqtt_username": registration["username"],
                "direct_channel": channel,
                "direct_available": bool(channel and node.get("public_key")),
                "message_count": int(summary["count"] or 0),
                "last_message_at": summary["last_message_at"],
            })
        nodes.sort(key=lambda node: (
            node["last_message_at"] is None,
            -(node["last_message_at"] or node.get("last_seen") or 0),
            (node.get("long_name") or node.get("short_name") or node["node_id"]).casefold(),
        ))

        requested = request.args.get("nodo", "").lower()
        selected_node = next((node for node in nodes if node["node_id"].lower() == requested), None)
        if selected_node is None and nodes:
            selected_node = nodes[0]
        conversation = []
        unavailable_reason = ""
        if selected_node:
            conversation = [dict(row) for row in connection.execute(
                """SELECT MIN(received_at) received_at,MIN(text) text,MIN(direction) direction
                   FROM messages
                   WHERE private_user=? AND private_peer_num=?
                   GROUP BY direction,node_num,COALESCE('p:' || packet_id,'m:' || id)
                   ORDER BY MIN(received_at) ASC LIMIT 200""",
                (identity_key, selected_node["node_num"]),
            )]
            if not selected_node.get("public_key"):
                unavailable_reason = "El nodo todavía no ha publicado su clave pública PKI."
            elif not selected_node.get("direct_channel"):
                unavailable_reason = "No se conoce un canal compartido para presentar tu identidad al nodo."
        return render_template(
            "messages.html", nodes=nodes, selected_node=selected_node,
            direct_messages=conversation,
            total_messages=sum(node["message_count"] for node in nodes),
            direct_available=bool(selected_node and selected_node["direct_available"]),
            direct_unavailable_reason=unavailable_reason,
            max_direct_message_bytes=MAX_TEXT_BYTES,
        )
    except sqlite3.Error as error:
        app.logger.warning("No se pudieron cargar los mensajes privados: %s", error)
        abort(500)
    finally:
        connection.close()


def database():
    if not DATABASE_FILE.exists():
        return None
    connection = sqlite3.connect(f"file:{DATABASE_FILE}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def collector_status():
    empty = {"connected": False, "last_message_at": None, "last_error": None}
    try:
        connection = database()
        if connection is None:
            return empty
        with connection:
            state = connection.execute("SELECT * FROM collector_state WHERE id=1").fetchone()
            return dict(state) if state else empty
    except sqlite3.Error as error:
        app.logger.warning("Estado del colector todavía no disponible: %s", error)
        return empty


def latest_shared_channel(connection, node_num, keys, allowed_folded):
    """Return the newest observed channel that this user may use to announce its PKI key."""
    candidates = {
        name.casefold(): name for name in keys
        if name.casefold() in allowed_folded and name.casefold() != "pki"
    }
    if not candidates:
        return None
    placeholders = ",".join("?" for _ in candidates)
    row = connection.execute(
        f"""SELECT channel_id FROM packets WHERE sender_num=?
            AND LOWER(channel_id) IN ({placeholders})
            ORDER BY received_at DESC LIMIT 1""",
        (node_num, *candidates),
    ).fetchone()
    return candidates.get(str(row["channel_id"]).casefold()) if row else None


def network_snapshot():
    empty = {
        "nodes": [],
        "stats": {"packets": 0, "packets_24h": 0, "positions": 0},
        "collector": {"connected": False, "last_message_at": None, "last_error": None},
    }
    try:
        connection = database()
        if connection is None:
            return empty
        with connection:
            nodes = [dict(row) for row in connection.execute(
                """SELECT n.*,p.hops_away last_hops_away,p.gateway_id last_hop_gateway,
                   COALESCE(g.long_name,g.short_name,p.gateway_id) last_hop_gateway_name,
                   p.received_at last_hop_at FROM nodes n LEFT JOIN packets p ON p.id=(
                     SELECT ph.id FROM packets ph WHERE ph.sender_num=n.node_num
                     AND ph.hops_away IS NOT NULL ORDER BY ph.received_at DESC LIMIT 1
                   ) LEFT JOIN nodes g ON LOWER(g.node_id)=LOWER(p.gateway_id)
                   ORDER BY n.last_seen DESC"""
            )]
            stats = dict(connection.execute(
                """SELECT COUNT(*) packets,
                   SUM(CASE WHEN received_at >= ? THEN 1 ELSE 0 END) packets_24h
                   FROM packets""",
                (time.time() - 86400,),
            ).fetchone())
            stats["positions"] = connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            state = connection.execute("SELECT * FROM collector_state WHERE id=1").fetchone()
            return {"nodes": nodes, "stats": stats, "collector": dict(state) if state else empty["collector"]}
    except sqlite3.Error as error:
        app.logger.warning("Base de datos todavía no disponible: %s", error)
        return empty


def channel_keys():
    try:
        values = json.loads(CHANNEL_KEYS_FILE.read_text(encoding="utf-8"))
        return values if isinstance(values, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def channel_share_url(names, uplinks=None, downlinks=None, positions=None, precise_positions=None):
    """Build an official Meshtastic URL from selected stored channel keys."""
    uplinks = uplinks or set()
    downlinks = downlinks or set()
    positions = positions or set()
    precise_positions = precise_positions or set()
    keys = channel_keys()
    if not names:
        raise ValueError("Selecciona al menos un canal para compartir.")
    if len(names) > CHANNEL_SHARE_LIMIT:
        raise ValueError(f"Meshtastic admite un máximo de {CHANNEL_SHARE_LIMIT} canales.")
    if len(names) != len(set(names)) or any(name not in keys for name in names):
        raise ValueError("La selección contiene un canal que ya no existe.")

    channel_set = apponly_pb2.ChannelSet()
    for name in names:
        try:
            psk = base64.b64decode(keys[name], validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError(f"La clave almacenada para {name} no es válida.") from error
        if len(psk) not in (1, 16, 32):
            raise ValueError(f"La clave almacenada para {name} no tiene una longitud válida.")
        setting = channel_set.settings.add(
            name=name,
            psk=psk,
            uplink_enabled=name in uplinks,
            downlink_enabled=name in downlinks,
        )
        # Meshtastic position precision: 0 disables position on the channel,
        # 13 bits is approximately 2.9 km and 32 bits is full precision.
        setting.module_settings.position_precision = (
            32 if name in precise_positions else 13 if name in positions else 0
        )

    for field, value in CHANNEL_SHARE_LORA.items():
        setattr(channel_set.lora_config, field, value)
    encoded = base64.urlsafe_b64encode(channel_set.SerializeToString()).decode("ascii").rstrip("=")
    return f"https://meshtastic.org/e/#{encoded}"


def requested_channel_share():
    selected = request.form.getlist("channels")
    primary = request.form.get("primary", "")
    uplinks = set(request.form.getlist("uplinks"))
    downlinks = set(request.form.getlist("downlinks"))
    positions = set(request.form.getlist("positions"))
    precise_positions = set(request.form.getlist("precise_positions"))
    selected_set = set(selected)
    if primary and primary not in selected_set:
        raise ValueError("El canal principal debe estar incluido.")
    if any(values - selected_set for values in (uplinks, downlinks, positions, precise_positions)):
        raise ValueError("Las opciones sólo pueden aplicarse a canales incluidos.")
    if precise_positions - positions:
        raise ValueError("La posición precisa requiere activar la posición en ese canal.")
    if primary in selected:
        selected = [primary, *(name for name in selected if name != primary)]
    return selected, uplinks, downlinks, positions, precise_positions


def node_links():
    try:
        values = json.loads(NODE_LINKS_FILE.read_text(encoding="utf-8"))
        return values if isinstance(values, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def write_node_links(values):
    NODE_LINKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    NODE_LINKS_LOCK.touch(exist_ok=True)
    with NODE_LINKS_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        descriptor, temporary = tempfile.mkstemp(dir=NODE_LINKS_FILE.parent, prefix="node-links-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, NODE_LINKS_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


FAVORITE_COMMENT_MAX = 200


def favorite_entries():
    try:
        values = json.loads(FAVORITES_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    if not isinstance(values, dict):
        return {}
    return {
        username: {
            node_id: entry for node_id, entry in nodes.items()
            if isinstance(node_id, str) and isinstance(entry, dict)
        }
        for username, nodes in values.items()
        if isinstance(username, str) and isinstance(nodes, dict)
    }


def user_favorites(username):
    entries = favorite_entries().get(username, {})
    return {node_id.lower(): entry for node_id, entry in entries.items()}


def update_favorites(mutator):
    FAVORITES_FILE.parent.mkdir(parents=True, exist_ok=True)
    FAVORITES_LOCK.touch(exist_ok=True)
    with FAVORITES_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = favorite_entries()
        mutator(values)
        descriptor, temporary = tempfile.mkstemp(dir=FAVORITES_FILE.parent, prefix="web-favorites-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, FAVORITES_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def write_channel_keys(values):
    CHANNEL_KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    CHANNEL_KEYS_LOCK.touch(exist_ok=True)
    with CHANNEL_KEYS_LOCK.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        descriptor, temporary = tempfile.mkstemp(dir=CHANNEL_KEYS_FILE.parent, prefix="channel-keys-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, CHANNEL_KEYS_FILE)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


@app.get("/api/nodes")
@logged_in
def api_nodes():
    nodes = network_snapshot()["nodes"]
    return {"nodes": nodes}


@app.get("/api/positions")
@logged_in
def api_positions():
    try:
        connection = database()
        if connection is None:
            return {"positions": []}
        rows = connection.execute(
            """SELECT p.node_num,n.node_id,n.long_name,p.received_at,p.latitude,p.longitude,
               p.altitude,p.precision_bits,p.source FROM positions p
               JOIN nodes n ON n.node_num=p.node_num ORDER BY p.received_at DESC LIMIT 2000"""
        ).fetchall()
        return {"positions": [dict(row) for row in reversed(rows)]}
    except sqlite3.Error:
        return {"positions": []}


def packet_summary(row):
    packet = dict(row)
    try:
        details = json.loads(packet.pop("details_json", "{}"))
    except json.JSONDecodeError:
        details = {}
    if packet.get("kind") == "message":
        packet["summary"] = details.get("text", "")[:160]
    elif packet.get("kind") == "position":
        packet["summary"] = "Actualización de posición"
    elif packet.get("kind") == "telemetry":
        variants = details.get("telemetry", {})
        packet["summary"] = ", ".join(name.replace("_", " ") for name in variants if name != "time")
    elif packet.get("kind") == "nodeinfo":
        user = details.get("user", {})
        packet["summary"] = user.get("long_name") or "Información del nodo"
    elif packet.get("kind") == "neighborinfo":
        count = len(details.get("neighbor_info", {}).get("neighbors", []))
        packet["summary"] = f"{count} vecino{'s' if count != 1 else ''} directo{'s' if count != 1 else ''}"
    elif packet.get("kind") == "encrypted":
        packet["summary"] = packet.get("error") or "Contenido cifrado"
    else:
        packet["summary"] = packet.get("port_name") or packet.get("kind", "")
    return packet


@app.get("/activity")
@logged_in
def activity():
    packets = []
    packet_kinds = []
    selected_kind = request.args.get("tipo", "").strip()
    try:
        connection = database()
        if connection is not None:
            kind_rows = connection.execute(
                "SELECT kind,COUNT(*) count FROM packets "
                "WHERE UPPER(COALESCE(channel_id,'')) != 'PKI' "
                "GROUP BY kind ORDER BY count DESC,kind"
            ).fetchall()
            packet_kinds = [
                {"kind": row["kind"], "count": row["count"],
                 "label": PACKET_KIND_LABELS.get(row["kind"], row["kind"].replace("_", " ").title())}
                for row in kind_rows
            ]
            available_kinds = {item["kind"] for item in packet_kinds}
            if selected_kind not in available_kinds:
                selected_kind = ""
            where = "WHERE UPPER(COALESCE(p.channel_id,'')) != 'PKI'"
            if selected_kind:
                where += " AND p.kind=?"
            parameters = (selected_kind,) if selected_kind else ()
            rows = connection.execute(
                f"""SELECT p.received_at,p.gateway_id,p.channel_id,p.sender_num,p.port_name,p.kind,
                   p.decrypted,p.error,p.rx_snr,p.rx_rssi,p.hop_limit,p.details_json,
                   COALESCE(n.long_name,n.short_name,n.node_id) node_name,n.node_id,
                   COALESCE(g.long_name,g.short_name,p.gateway_id) gateway_name
                   FROM packets p LEFT JOIN nodes n ON n.node_num=p.sender_num
                   LEFT JOIN nodes g ON LOWER(g.node_id)=LOWER(p.gateway_id)
                   {where} ORDER BY p.received_at DESC LIMIT 250""",
                parameters,
            ).fetchall()
            packets = [packet_summary(row) for row in rows]
    except sqlite3.Error as error:
        app.logger.warning("No se pudo cargar la actividad: %s", error)
    return render_template(
        "activity.html", packets=packets, packet_kinds=packet_kinds,
        selected_kind=selected_kind, total_packets=sum(item["count"] for item in packet_kinds),
    )


@app.get("/network/nodes/<node_id_value>")
@logged_in
def node_detail(node_id_value):
    if not NODE_ID_RE.fullmatch(node_id_value):
        abort(404)
    try:
        connection = database()
        if connection is None:
            abort(404)
        node_row = connection.execute("SELECT * FROM nodes WHERE node_id=?", (node_id_value.lower(),)).fetchone()
        if node_row is None:
            abort(404)
        node = dict(node_row)
        latest_hop = connection.execute(
            """SELECT p.hops_away,p.gateway_id,p.received_at,
               COALESCE(g.long_name,g.short_name,p.gateway_id) gateway_name
               FROM packets p LEFT JOIN nodes g ON LOWER(g.node_id)=LOWER(p.gateway_id)
               WHERE p.sender_num=? AND p.hops_away IS NOT NULL
               ORDER BY p.received_at DESC LIMIT 1""",
            (node["node_num"],),
        ).fetchone()
        node.update(
            last_hops_away=latest_hop["hops_away"] if latest_hop else None,
            last_hop_gateway=latest_hop["gateway_id"] if latest_hop else None,
            last_hop_gateway_name=latest_hop["gateway_name"] if latest_hop else None,
            last_hop_at=latest_hop["received_at"] if latest_hop else None,
        )
        registrations = registered_nodes(visible_node_users(), [node], node_links())
        mark_owned_routes([node], registrations)
        owned_registration = next(
            (item for item in registrations if item.get("node") is not None), None
        )
        favorite_entry = user_favorites(session.get("username", "")).get(node_id_value.lower())
        channel_clause, channel_params = messaging_channel_clause("channel_id")
        if not can_read_node_messages():
            channel_clause += " AND kind != 'message'"
        packets = [packet_summary(row) for row in connection.execute(
            f"""SELECT received_at,gateway_id,channel_id,port_name,kind,decrypted,error,
               rx_snr,rx_rssi,hop_limit,hop_start,hops_away,via_mqtt,details_json FROM packets
               WHERE sender_num=? AND UPPER(COALESCE(channel_id,'')) != 'PKI'{channel_clause}
               ORDER BY received_at DESC LIMIT 100""",
            (node["node_num"], *channel_params),
        )]
        latest_telemetry_row = connection.execute(
            "SELECT metrics_json FROM telemetry WHERE node_num=? ORDER BY received_at DESC LIMIT 1",
            (node["node_num"],),
        ).fetchone()
        latest_telemetry = json.loads(latest_telemetry_row["metrics_json"]) if latest_telemetry_row else {}
        neighbor_packet = connection.execute(
            """SELECT received_at,details_json FROM packets
               WHERE sender_num=? AND kind='neighborinfo'
               ORDER BY received_at DESC LIMIT 1""",
            (node["node_num"],),
        ).fetchone()
        neighbors = []
        neighbor_report_at = None
        if neighbor_packet:
            neighbor_report_at = neighbor_packet["received_at"]
            neighbor_info = json.loads(neighbor_packet["details_json"]).get("neighbor_info", {})
            known_nodes = {
                row["node_num"]: dict(row)
                for row in connection.execute("SELECT node_num,node_id,long_name,short_name FROM nodes")
            }
            now = time.time()
            for item in neighbor_info.get("neighbors", []):
                if not neighbor_is_recent(item, now, neighbor_report_at):
                    continue
                try:
                    neighbor_num = int(item.get("node_id", 0))
                except (TypeError, ValueError):
                    continue
                known = known_nodes.get(neighbor_num, {})
                neighbor_id = known.get("node_id") or f"!{neighbor_num:08x}"
                neighbors.append({
                    **item,
                    "node_id_hex": neighbor_id,
                    "name": known.get("long_name") or known.get("short_name") or neighbor_id,
                    "has_profile": bool(known),
                })
            neighbors.sort(key=lambda item: item.get("snr", -999), reverse=True)
        kinds = [dict(row) for row in connection.execute(
            "SELECT kind,COUNT(*) count FROM packets WHERE sender_num=? "
            "AND UPPER(COALESCE(channel_id,'')) != 'PKI' GROUP BY kind ORDER BY count DESC",
            (node["node_num"],),
        )]
        current_retention_days = retention_days()
        return render_template(
            "node_detail.html", node=node, packets=packets,
            latest_telemetry=latest_telemetry, neighbors=neighbors,
            neighbor_report_at=neighbor_report_at, kinds=kinds,
            history_retention_days=current_retention_days,
            favorite_comment=(favorite_entry or {}).get("comment", ""),
            is_favorite=favorite_entry is not None,
            owned_username=(owned_registration or {}).get("username"),
            message_id=current_message_id(),
        )
    except sqlite3.Error as error:
        app.logger.warning("No se pudo cargar el nodo %s: %s", node_id_value, error)
        abort(404)


def sample_history_rows(rows, limit=1200):
    """Conserva extremos y muestras uniformes para no enviar gráficas gigantes."""
    if len(rows) <= limit:
        return rows
    last = len(rows) - 1
    return [rows[round(index * last / (limit - 1))] for index in range(limit)]


@app.get("/api/nodes/<node_id_value>/history")
@logged_in
def api_node_history(node_id_value):
    if not NODE_ID_RE.fullmatch(node_id_value):
        abort(404)
    node_num = int(node_id_value[1:], 16)
    selected_range = request.args.get("range")
    current_retention_days = retention_days()
    history_ranges = {
        **HISTORY_RANGES,
        "all": current_retention_days * 24 * 60 * 60,
    }
    if selected_range is not None and selected_range not in history_ranges:
        abort(400)
    result = {
        "telemetry": [], "signal": [], "positions": [],
        "range": selected_range, "retention_days": current_retention_days,
    }
    try:
        connection = database()
        if connection is None:
            return result
        if selected_range is not None:
            cutoff = time.time() - history_ranges[selected_range]
            telemetry_rows = connection.execute(
                """SELECT received_at,metrics_json FROM telemetry
                   WHERE node_num=? AND received_at>=? ORDER BY received_at""",
                (node_num, cutoff),
            ).fetchall()
            signal_rows = connection.execute(
                """SELECT received_at,rx_snr,rx_rssi FROM packets WHERE sender_num=?
                   AND received_at>=? AND (rx_snr IS NOT NULL OR rx_rssi IS NOT NULL)
                   AND (gateway_id IS NULL OR LOWER(gateway_id) != LOWER(?))
                   ORDER BY received_at""",
                (node_num, cutoff, node_id_value),
            ).fetchall()
            telemetry_rows = sample_history_rows(telemetry_rows)
            signal_rows = sample_history_rows(signal_rows)
        else:
            telemetry_rows = reversed(connection.execute(
                """SELECT received_at,metrics_json FROM telemetry
                   WHERE node_num=? ORDER BY received_at DESC LIMIT 500""",
                (node_num,),
            ).fetchall())
            signal_rows = reversed(connection.execute(
                """SELECT received_at,rx_snr,rx_rssi FROM packets WHERE sender_num=?
                   AND (rx_snr IS NOT NULL OR rx_rssi IS NOT NULL)
                   AND (gateway_id IS NULL OR LOWER(gateway_id) != LOWER(?))
                   ORDER BY received_at DESC LIMIT 500""",
                (node_num, node_id_value),
            ).fetchall())
        for row in telemetry_rows:
            metrics = json.loads(row["metrics_json"])
            metrics["received_at"] = row["received_at"]
            result["telemetry"].append(metrics)
        result["signal"] = [dict(row) for row in signal_rows]
        if selected_range is not None:
            position_rows = connection.execute(
                """SELECT received_at,latitude,longitude,altitude,precision_bits,source FROM positions
                   WHERE node_num=? AND received_at>=? ORDER BY received_at""",
                (node_num, cutoff),
            ).fetchall()
            position_rows = sample_history_rows(position_rows)
        else:
            position_rows = reversed(connection.execute(
                """SELECT received_at,latitude,longitude,altitude,precision_bits,source FROM positions
                   WHERE node_num=? ORDER BY received_at DESC LIMIT 1000""",
                (node_num,),
            ).fetchall())
        result["positions"] = [dict(row) for row in position_rows]
        return result
    except sqlite3.Error:
        return result


@app.post("/channels")
@logged_in
def create_channel_key():
    name = request.form.get("channel", "").strip()
    encoded = request.form.get("psk", "").strip()
    try:
        if not CHANNEL_RE.fullmatch(name):
            raise ValueError("Nombre de canal inválido.")
        if name.upper() == "PKI":
            raise ValueError("PKI no usa una PSK de canal: los mensajes directos sólo los descifra el nodo destinatario.")
        raw = base64.b64decode(encoded, validate=True)
        if len(raw) not in (1, 16, 32):
            raise ValueError("La PSK debe estar en Base64 y contener 1, 16 o 32 bytes.")
        values = channel_keys()
        values[name] = encoded
        write_channel_keys(values)
        flash(f"Clave del canal {name} guardada. El colector la cargará automáticamente.", "success")
    except (ValueError, OSError) as error:
        flash(str(error), "error")
    return redirect(url_for("configuration"))


@app.post("/channels/<name>/delete")
@logged_in
def delete_channel_key(name):
    values = channel_keys()
    if name not in values:
        abort(404)
    del values[name]
    write_channel_keys(values)
    flash(f"Clave del canal {name} eliminada; los paquetes nuevos se conservarán cifrados.", "success")
    return redirect(url_for("configuration"))


def validated_credentials():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    confirmation = request.form.get("confirmation", "")
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("El usuario sólo puede contener letras, números, punto, guion y guion bajo (máximo 64).")
    if not 12 <= len(password) <= 128 or "\n" in password or "\x00" in password:
        raise ValueError("La contraseña debe tener entre 12 y 128 caracteres.")
    if password != confirmation:
        raise ValueError("Las contraseñas no coinciden.")
    return username, password


@app.get("/mis-nodos")
@app.get("/nodos")
@logged_in
def my_nodes():
    """Manage only the MQTT credentials owned by this account; admins see all."""
    snapshot = network_snapshot()
    users = visible_node_users()
    links = node_links()
    owners = node_owners()
    registrations = registered_nodes(users, snapshot["nodes"], links)
    rows = [{**registration, "owner": node_owner(registration["username"], owners)}
            for registration in registrations]
    claimed_by_others = {
        node_id.casefold() for username, node_id in links.items()
        if not can_manage_node(username)
    }
    candidates = [
        node for node in snapshot["nodes"][:DASHBOARD_NODE_LIMIT]
        if current_web_role() == "admin" or node.get("node_id", "").casefold() not in claimed_by_others
    ]
    return render_template(
        "my_nodes.html", registered_nodes=rows, observed_nodes=candidates,
        observed_total=len(snapshot["nodes"]), is_node_admin=current_web_role() == "admin",
        web_usernames=sorted(web_users(), key=str.casefold),
    )


@app.post("/nodes/<username>/owner")
@primary_admin
def assign_node_owner(username):
    """Assign an MQTT node to a MeshPulse account; only administrators may do it."""
    canonical_node = next(
        (name for name in node_users() if name.casefold() == username.casefold()), None
    )
    if canonical_node is None:
        abort(404)
    requested_owner = request.form.get("owner", "").strip()
    owners = node_owners()
    stored_node = next(
        (name for name in owners if name.casefold() == canonical_node.casefold()), canonical_node
    )
    if not requested_owner:
        owners.pop(stored_node, None)
        write_node_owners(owners)
        flash(f"Nodo {canonical_node} dejado sin propietario.", "success")
        return redirect(url_for("my_nodes"))

    canonical_owner, _ = find_web_user(requested_owner)
    if canonical_owner is None:
        abort(404)
    if stored_node != canonical_node:
        owners.pop(stored_node, None)
    owners[canonical_node] = canonical_owner
    write_node_owners(owners)
    flash(f"Nodo {canonical_node} asignado a {canonical_owner}.", "success")
    return redirect(url_for("my_nodes"))


@app.post("/nodes")
@logged_in
def create_node():
    try:
        username, password = validated_credentials()
        if username in node_users():
            raise ValueError("Ese usuario ya existe.")
        change_password(username, password)
        owners = node_owners()
        owners[username] = str(session.get("username", os.environ["ADMIN_USERNAME"]))
        write_node_owners(owners)
        flash(f"Nodo {username} creado. Ya puede conectarse a meshpulse/#.", "success")
    except (ValueError, RuntimeError) as error:
        flash(str(error), "error")
    return redirect(url_for("my_nodes"))


@app.post("/nodes/<username>/password")
@logged_in
def rotate_node_password(username):
    try:
        form_username, password = validated_credentials()
        if form_username != username or username not in node_users() or not can_manage_node(username):
            abort(404)
        change_password(username, password)
        flash(f"Contraseña de {username} actualizada.", "success")
    except (ValueError, RuntimeError) as error:
        flash(str(error), "error")
    return redirect(url_for("my_nodes"))


@app.post("/nodes/<username>/link")
@logged_in
def link_observed_node(username):
    if username not in node_users() or not can_manage_node(username):
        abort(404)
    node_id_value = request.form.get("node_id", "").strip().lower()
    links = node_links()
    if not node_id_value:
        links.pop(username, None)
        write_node_links(links)
        flash(f"Asociación manual de {username} eliminada.", "success")
        return redirect(url_for("my_nodes"))
    if not NODE_ID_RE.fullmatch(node_id_value):
        abort(400, "Identificador de nodo inválido")
    observed_ids = {node["node_id"].lower() for node in network_snapshot()["nodes"]}
    if node_id_value not in observed_ids:
        abort(404)
    if current_web_role() != "admin" and any(
        other_username.casefold() != username.casefold()
        and other_node_id.casefold() == node_id_value
        and not can_manage_node(other_username)
        for other_username, other_node_id in links.items()
    ):
        abort(403, "Ese nodo observado ya pertenece a otra cuenta")
    links[username] = node_id_value
    write_node_links(links)
    flash(f"{username} asociado a {node_id_value}.", "success")
    return redirect(url_for("my_nodes"))


@app.post("/nodes/<username>/delete")
@logged_in
def delete_node(username):
    if not USERNAME_RE.fullmatch(username) or username not in node_users() or not can_manage_node(username):
        abort(404)
    try:
        change_password(username, "", delete=True)
        links = node_links()
        if username in links:
            del links[username]
            write_node_links(links)
        forget_node_owner(username)
        flash(f"Nodo {username} revocado.", "success")
    except RuntimeError as error:
        flash(str(error), "error")
    return redirect(url_for("my_nodes"))


@app.post("/nodes/<username>/purge")
@logged_in
def purge_node(username):
    """Remove an owned node, its MQTT account and all local references."""
    if not USERNAME_RE.fullmatch(username) or username not in node_users() or not can_manage_node(username):
        abort(404)
    links = node_links()
    registration = registered_nodes(
        [username], network_snapshot()["nodes"], links
    )[0]
    node = registration.get("node")
    node_id_value = node.get("node_id", "").lower() if node else None

    try:
        # Revoke access first: a missing device cannot publish more data even
        # if one of the following cleanup operations fails.
        change_password(username, "", delete=True)
    except RuntimeError as error:
        flash(str(error), "error")
        return redirect(url_for("my_nodes"))

    try:
        if username in links:
            del links[username]
            write_node_links(links)
        forget_node_owner(username)
        if node_id_value:
            remove_node_sharing_rules(node_id_value)
            remove_node_favorites(node_id_value)
            delete_observed_node(node_id_value)
            flash(
                f"Nodo {username} ({node_id_value}) eliminado por completo, incluida su credencial MQTT.",
                "success",
            )
        else:
            flash(
                f"Credencial MQTT {username} eliminada; no había un nodo observado asociado.",
                "success",
            )
    except (OSError, sqlite3.Error, ValueError) as error:
        app.logger.error("Limpieza incompleta del nodo %s: %s", username, error)
        flash(
            f"La credencial MQTT de {username} se eliminó, pero no se pudo completar toda la limpieza.",
            "error",
        )
    return redirect(url_for("my_nodes"))


try:
    ensure_primary_admin_record()
except OSError:
    # Modo de emergencia: sin registro en web-users.json el login usa ADMIN_PASSWORD del entorno.
    app.logger.warning("No se pudo registrar el administrador principal en web-users.json; se usará ADMIN_PASSWORD del entorno")
