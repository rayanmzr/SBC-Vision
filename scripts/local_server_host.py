"""Installe et lance le serveur SBC Vision à la demande depuis Chrome sur macOS."""

import fcntl
import hashlib
import http.client
import json
import os
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / "data/processed/models/yolo26s-easysbc-ft-s0.onnx"
DATABASE = ROOT / "data/processed/futbin_fc27.sqlite3"
LOG = DATABASE.parent / "local-server.log"
HOST_NAME = "com.sbcvision.local_server"
ADDRESS = ("127.0.0.1", 8000)


def install():
    if sys.platform != "darwin":
        raise RuntimeError("Cette installation est prévue pour Chrome sur macOS.")
    extension = (ROOT / "frontend/dist").resolve()
    if not (extension / "manifest.json").is_file():
        raise RuntimeError("Construire l’extension avec pnpm build dans frontend.")
    python = ROOT / ".venv/bin/python"
    tesseract = shutil.which("tesseract")
    if not python.is_file() or not tesseract:
        raise RuntimeError("Préparer .venv et installer Tesseract avant d’installer le lanceur.")
    # Chrome dérive l'identifiant d'une extension non empaquetée de son chemin.
    digest = hashlib.sha256(os.fsencode(extension)).hexdigest()[:32]
    extension_id = digest.translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    directory = Path.home() / "Library/Application Support/Google/Chrome/NativeMessagingHosts"
    directory.mkdir(parents=True, exist_ok=True)
    wrapper = directory / HOST_NAME
    wrapper.write_text(
        f"#!/bin/sh\nexport PATH={shlex.quote(str(Path(tesseract).parent))}:$PATH\n"
        f'exec {shlex.quote(str(python))} {shlex.quote(str(Path(__file__).resolve()))} "$@"\n'
    )
    wrapper.chmod(0o700)
    manifest = {
        "name": HOST_NAME,
        "description": "Lance le serveur local de SBC Vision",
        "path": str(wrapper),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{extension_id}/"],
    }
    (directory / f"{HOST_NAME}.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Lanceur installé pour {extension_id}. Recharger SBC Vision dans chrome://extensions.")


def ready():
    connection = http.client.HTTPConnection(*ADDRESS, timeout=0.25)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        return (
            response.status == 200 and json.loads(response.read(4096)).get("model_loaded") is True
        )
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def start():
    if not MODEL.is_file() or not DATABASE.is_file():
        raise RuntimeError("Le modèle ONNX ou la base SQLite locale est introuvable.")
    # Deux fenêtres Chrome peuvent demander le démarrage en même temps.
    with LOG.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if ready():
            return
        with socket.socket() as listener:
            if listener.connect_ex(ADDRESS) == 0:
                raise RuntimeError("Le port 8000 est déjà utilisé. Vérifie le serveur local.")
        env = os.environ | {
            "SBC_ACCESS_MODE": "local",
            "SBC_PERCEPTION_MODE": "detector",
            "SBC_DETECTOR": f"yolo:{MODEL}",
            "SBC_CARD_LAYOUT": "club-list",
            "SBC_OCR_MODE": "tesseract-regions",
            "SBC_ENGINE_MODE": "local",
            "SBC_ENGINE_DATABASE": str(DATABASE),
        }
        tessdata = DATABASE.parent / "tessdata"
        if (tessdata / "eng.traineddata").is_file() and (
            tessdata / "script/Latin.traineddata"
        ).is_file():
            env.setdefault("TESSDATA_PREFIX", str(tessdata))
        args = [
            sys.executable,
            "-m",
            "uvicorn",
            "sbc_vision.api.main:app",
            "--host",
            ADDRESS[0],
            "--port",
            str(ADDRESS[1]),
            "--no-access-log",
        ]
        with LOG.open("a") as log:
            server = subprocess.Popen(
                args,
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        deadline = time.monotonic() + 15
        while server.poll() is None and time.monotonic() < deadline:
            if ready():
                return
            time.sleep(0.15)
        if server.poll() is None:
            server.terminate()
        raise RuntimeError(
            "Le serveur local n’a pas démarré. Voir data/processed/local-server.log."
        )


def main():
    if sys.argv[1:] == ["--install"]:
        install()
        return
    try:
        stream = sys.stdin.buffer
        size = struct.unpack("=I", stream.read(4))[0]
        if size > 256 or json.loads(stream.read(size)) != {"action": "start"}:
            raise ValueError("Commande de démarrage invalide.")
        start()
        response = {"ok": True}
    except (ValueError, struct.error, OSError, RuntimeError) as error:
        response = {"ok": False, "error": str(error)}
    payload = json.dumps(response).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(payload)) + payload)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
