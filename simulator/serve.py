"""Serve the interactive simulator and the reference kit on loopback only."""

import argparse
import json
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
KIT = ROOT.parent / "simulations"


def logo_aliases():
    manifest = json.loads((KIT / "manifest.json").read_text(encoding="utf-8"))
    aliases = {}
    for url, asset in manifest["assets"].items():
        match = re.search(r"/(flags|leagues|clubs|positions)/([^?]+\.png)(?:\?|$)", url)
        if match and asset.get("file"):
            aliases[f"/logos/{match[1]}/{match[2]}"] = asset["file"]
    return aliases


class SimulatorHandler(SimpleHTTPRequestHandler):
    aliases = logo_aliases()

    def translate_path(self, path):
        request = unquote(urlsplit(path).path)
        if request == "/":
            return str(ROOT / "index.html")
        if request in {"/app.js", "/style.css", "/catalogue.json"}:
            return str(ROOT / request.lstrip("/"))
        if request in self.aliases:
            return str(KIT / self.aliases[request])
        if request.startswith("/kit/"):
            dest = (KIT / request.removeprefix("/kit/")).resolve()
            if dest.is_relative_to(KIT) and dest.is_file():
                return str(dest)
        return str(ROOT / ".not-found")

    def do_GET(self):
        if urlsplit(self.path).path == "/logo-aliases.json":
            data = json.dumps({v: k for k, v in self.aliases.items()}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            super().do_GET()

    def log_request(self, code="-", size="-"):
        if code not in {200, 304}:
            super().log_request(code, size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4317)
    port = parser.parse_args().port
    with ThreadingHTTPServer(("127.0.0.1", port), SimulatorHandler) as server:
        print(f"Simulation locale : http://127.0.0.1:{port}/", flush=True)
        server.serve_forever()
