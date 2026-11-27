import fcntl
import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger("meshpulse.relink")


def hex_id(node_num):
    return f"!{node_num:08x}"


def _replace_id(value, old, new):
    if isinstance(value, dict):
        return {key: _replace_id(item, old, new) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_id(item, old, new) for item in value]
    if isinstance(value, str) and value.casefold() == old:
        return new
    return value


def update_files(app_data, old_hex, new_hex):
    """Reapunta los ficheros del panel a la nueva identidad de un nodo.

    Sustituye en node-links.json y mqtt-sharing.json toda referencia exacta
    al identificador antiguo, usando el mismo cerrojo y formato que la web.
    """
    changed = []
    old = (old_hex or "").casefold()
    new = (new_hex or "").lower()
    if not old.startswith("!") or new == old:
        return changed
    for name in ("node-links.json", "mqtt-sharing.json"):
        path = Path(app_data) / name
        if not path.is_file():
            continue
        lock = path.with_suffix(".lock")
        lock.touch(exist_ok=True)
        with lock.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                values = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                log.warning("No se pudo leer %s: %s", name, error)
                continue
            updated = _replace_id(values, old, new)
            if updated == values:
                continue
            descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.")
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                    json.dump(updated, output, ensure_ascii=False, indent=2, sort_keys=True)
                    output.write("\n")
                os.chmod(temporary, 0o600)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        changed.append(name)
    return changed
