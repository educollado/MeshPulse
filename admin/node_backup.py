#!/usr/bin/env python3
"""Export and restore a Meshtastic node over TCP without optional reads."""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def export_config(host, output):
    from meshtastic.__main__ import export_config as render_config
    from meshtastic.tcp_interface import TCPInterface

    interface = TCPInterface(hostname=host, timeout=60)
    try:
        # These optional module requests can remain unanswered on some nodes
        # and are not needed to restore config, modules, position or channels.
        interface.getCannedMessage = lambda: ""
        interface.getRingtone = lambda: ""
        content = render_config(interface)
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=output.parent, delete=False, encoding="utf-8") as handle:
            handle.write(content)
            temporary = Path(handle.name)
        temporary.chmod(0o600)
        os.replace(temporary, output)
    finally:
        interface.close()


def restore_config(host, source):
    result = subprocess.run(
        ["meshtastic", "--host", host, "--configure", str(source), "--timeout", "60", "--no-nodes"],
        timeout=150,
        check=False,
    )
    raise SystemExit(result.returncode)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("export", "restore"))
    parser.add_argument("--host", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--input", type=Path)
    arguments = parser.parse_args()
    if arguments.action == "export":
        if not arguments.output:
            parser.error("se necesita --output")
        export_config(arguments.host, arguments.output)
    else:
        if not arguments.input or not arguments.input.is_file():
            parser.error("se necesita un --input válido")
        restore_config(arguments.host, arguments.input)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from error
