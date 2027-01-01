"""Started by Chrome (Native Messaging) for one message: starts, describes or removes the helper.

Messages are JSON after a 32-bit length. Only the plugin named in native-host.json may call this.
"""
import json
import os
import socket
import struct
import subprocess
import sys
import winreg
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT, LOG = 8765, HERE / "helper.log"
APP = HERE.parent
INSTALLED = Path(os.environ.get("LOCALAPPDATA", "")) / "atmos-mixer"


def build():
    file = APP / "build.txt"
    return file.read_text(encoding="ascii").strip() if file.exists() else "dev"


def running():
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def start():
    if running():
        return {"ok": True, "state": "running"}
    command = [str(HERE / ".venv/Scripts/python.exe"), str(HERE / "main.py"), "--background"]
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    quiet = dict(cwd=HERE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    try:        # so that the helper outlives this process and Chrome
        subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **quiet)
    except PermissionError:
        subprocess.Popen(command, creationflags=flags, **quiet)
    return {"ok": True, "state": "starting"}


def problem():
    lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines() if LOG.exists() else []
    errors = [line for line in lines[-40:] if " ERROR " in line]
    return {"ok": True, "problem": errors[-1].split(" ERROR ", 1)[1] if errors else ""}


def describe():
    return {"ok": True, "build": build()}


def uninstall():
    """Removes the registry key at once. A separate process deletes the folder after this one has ended."""
    note = APP / "installed.json"
    if APP.resolve() != INSTALLED.resolve() or not note.exists():
        return {"ok": False, "error": "This helper was not installed by the plugin."}
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, json.loads(note.read_text(encoding="utf-8"))["registry"])
    except FileNotFoundError:
        pass
    (APP / "removing").touch()
    script = ("for ($i = 0; $i -lt 60 -and (Test-Path -LiteralPath $env:ATMOS_MIXER_REMOVE); $i++) "
              "{ Start-Sleep -Milliseconds 700; cmd /c 'rd /s /q \"%ATMOS_MIXER_REMOVE%\"' 2>$null }")
    subprocess.Popen(["powershell", "-NoProfile", "-Command", script], cwd=os.environ["SYSTEMROOT"],
                     env={**os.environ, "ATMOS_MIXER_REMOVE": str(APP)},
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    return {"ok": True}


def main():
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    size = source.read(4)
    if len(size) < 4:
        return
    try:
        message = json.loads(source.read(min(struct.unpack("=I", size)[0], 65536)))
        reply = {"start": start, "problem": problem, "describe": describe, "uninstall": uninstall}[message["command"]]()
    except Exception as e:
        reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    data = json.dumps(reply).encode()
    sink.write(struct.pack("=I", len(data)) + data)
    sink.flush()


if __name__ == "__main__":
    main()
