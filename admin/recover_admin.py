#!/usr/bin/env python3
"""Recuperación de emergencia del administrador principal de MeshPulse.

Ejecutar únicamente desde la consola del servidor (acceso físico o local).
Nunca exponer este script a través de la web: si se detecta un entorno CGI
se niega a ejecutarse.

Uso:
  recover_admin.py status
  recover_admin.py reset-password [--password NUEVA]
  recover_admin.py disable-2fa

Cada operación queda registrada en el log de auditoría (ADMIN_RECOVERY_LOG).
Tras `reset-password` la cuenta queda con `must_change_password`, así que la
web obligará a establecer una contraseña nueva antes de permitir el acceso.
Tras `disable-2fa` el siguiente inicio de sesión exigirá configurar el 2FA
de nuevo.
"""

import argparse
import fcntl
import json
import os
import secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.security import generate_password_hash

if os.environ.get("REMOTE_ADDR") or os.environ.get("GATEWAY_INTERFACE"):
    sys.exit("Este script sólo puede ejecutarse desde la consola del servidor.")

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "")
if not ADMIN_USERNAME:
    sys.exit("Falta la variable de entorno ADMIN_USERNAME.")

WEB_USERS_FILE = Path(os.environ.get("WEB_USERS_FILE", "/app-data/web-users.json"))
WEB_USERS_LOCK = WEB_USERS_FILE.with_suffix(".lock")
WEB_MFA_FILE = Path(os.environ.get("WEB_MFA_FILE", "/app-data/web-mfa.json"))
WEB_MFA_LOCK = WEB_MFA_FILE.with_suffix(".lock")
RECOVERY_LOG = Path(os.environ.get("ADMIN_RECOVERY_LOG", "/app-data/admin-recovery.log"))


def audit(action, detail):
    RECOVERY_LOG.parent.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now(timezone.utc).isoformat()} user={ADMIN_USERNAME} action={action} {detail}\n"
    with RECOVERY_LOG.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(line)
    RECOVERY_LOG.chmod(0o600)


def load(path):
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        return values if isinstance(values, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(path, lock_path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch(exist_ok=True)
    with lock_path.open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + "-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(values, output, ensure_ascii=False, indent=2, sort_keys=True)
                output.write("\n")
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def find_key(values, username):
    return next((name for name in values if name.casefold() == username.casefold()), None)


def cmd_status(_args):
    users = load(WEB_USERS_FILE)
    mfa = load(WEB_MFA_FILE)
    key = find_key(users, ADMIN_USERNAME)
    record = users.get(key, {}) if key else {}
    mfa_key = find_key(mfa, ADMIN_USERNAME)
    mfa_record = mfa.get(mfa_key, {}) if mfa_key else {}
    print(f"admin_username={ADMIN_USERNAME}")
    print(f"web_user_record={'presente' if key else 'ausente'}")
    print(f"must_change_password={bool(record.get('must_change_password'))}")
    print(f"message_id={record.get('message_id', '')!r}")
    print(f"mfa_enabled={bool(mfa_record.get('enabled'))}")


def cmd_reset_password(args):
    password = args.password or secrets.token_urlsafe(24)
    users = load(WEB_USERS_FILE)
    key = find_key(users, ADMIN_USERNAME)
    if key:
        record = users[key]
    else:
        key = ADMIN_USERNAME
        record = users.setdefault(key, {"role": "admin", "message_id": "", "channels": [], "primary": True})
    record.update(
        password_hash=generate_password_hash(password),
        credential_version=secrets.token_urlsafe(16),
        must_change_password=True,
    )
    save(WEB_USERS_FILE, WEB_USERS_LOCK, users)
    audit("reset-password", "must_change_password=1 credential_version=rotated")
    print("Contraseña del administrador principal restablecida.")
    if not args.password:
        print(f"Contraseña temporal (cámbiala en el primer acceso): {password}")
    print("Al entrar en la web se exigirá una contraseña nueva antes de continuar.")


def cmd_disable_2fa(_args):
    mfa = load(WEB_MFA_FILE)
    key = find_key(mfa, ADMIN_USERNAME)
    if key:
        del mfa[key]
        save(WEB_MFA_FILE, WEB_MFA_LOCK, mfa)
        audit("disable-2fa", "registro MFA eliminado")
        print("2FA del administrador principal eliminado. El siguiente acceso exigirá configurar uno nuevo.")
    else:
        audit("disable-2fa", "sin registro MFA previo")
        print("No había configuración 2FA registrada para el administrador principal.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Muestra el estado de la cuenta del administrador principal").set_defaults(func=cmd_status)
    reset = sub.add_parser("reset-password", help="Restablece la contraseña del administrador principal")
    reset.add_argument("--password", help="Nueva contraseña; si no se indica se genera una temporal")
    reset.set_defaults(func=cmd_reset_password)
    sub.add_parser("disable-2fa", help="Elimina el 2FA del administrador principal").set_defaults(func=cmd_disable_2fa)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
