import base64
import hashlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import integration

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class Handshake(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        valid = (
            "upgrade" in self.headers["Connection"].lower()
            and self.headers["Upgrade"].lower() == "websocket"
        )
        self.send_response(101 if valid else 400)
        if valid:
            key = (self.headers["Sec-WebSocket-Key"] + GUID).encode()
            accept = base64.b64encode(hashlib.sha1(key).digest()).decode()
            self.send_header("Sec-WebSocket-Accept", accept)
        self.send_header("Content-Length", "0")
        self.end_headers()
        self.close_connection = True

    def log_message(self, *args):
        pass


def test_websocket_check_sends_a_real_upgrade(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), Handshake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(integration, "URL", f"http://127.0.0.1:{server.server_port}")
        assert integration.websocket_status() == 101
    finally:
        server.shutdown()
