"""Serve the viewer (web/) and the baked data (/data/ -> bake output dir).

Usage: python serve.py [data_dir] [port]
"""
import functools
import http.server
import sys
from pathlib import Path

WEB = Path(__file__).parent / "web"
DATA = Path(sys.argv[1] if len(sys.argv) > 1 else "/Volumes/SSD/wikiart-3d")
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8790


class Handler(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        path = path.split("?")[0]
        if path.startswith("/data/"):
            return str(DATA / path[len("/data/"):])
        return super().translate_path(path)

    def end_headers(self):
        # data is immutable; viewer code must never be served stale
        if self.path.startswith("/data/"):
            self.send_header("Cache-Control", "max-age=86400")
        else:
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *a):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", PORT), functools.partial(Handler, directory=str(WEB))).serve_forever()
