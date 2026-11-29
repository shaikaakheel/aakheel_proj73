import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HOST = "0.0.0.0"
PORT = 8000
MAX_MESSAGE = 2000
ONLINE_TIMEOUT = 20
HISTORY_LIMIT = 200
ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"

_lock = threading.RLock()
_clients = {}   # session token -> {"name": str, "last_seen": float}
_history = {}   # sorted username pair -> list of messages


def clean_name(value):
    return " ".join(str(value or "").split())[:32]


def pair_key(a, b):
    return tuple(sorted((a.casefold(), b.casefold())))


def prune_clients():
    cutoff = time.time() - ONLINE_TIMEOUT
    stale = [token for token, info in _clients.items()
             if info["last_seen"] < cutoff]
    for token in stale:
        _clients.pop(token, None)


class Handler(BaseHTTPRequestHandler):
    server_version = "SimpleWebChat/1.0"

    def log_message(self, fmt, *args):
        # Keep the terminal output readable.
        print("%s - %s" % (self.address_string(), fmt % args))

    def send_json(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 10000:
                return None
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return None

    def serve_static(self, filename):
        path = (STATIC / filename).resolve()
        if STATIC.resolve() not in path.parents and path != STATIC.resolve():
            self.send_error(403)
            return
        if not path.is_file():
            self.send_error(404)
            return
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
        }.get(path.suffix, "application/octet-stream")
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self.serve_static("index.html")
        if path == "/style.css":
            return self.serve_static("style.css")
        if path == "/app.js":
            return self.serve_static("app.js")
        if path == "/api/users":
            with _lock:
                prune_clients()
                users = [{"name": v["name"]} for v in _clients.values()]
            return self.send_json(200, {"users": users})
        if path == "/api/poll":
            query = urlparse(self.path).query
            params = dict(part.split("=", 1) for part in query.split("&") if "=" in part)
            token = params.get("token", "")
            since = params.get("since", "0")
            try:
                since = float(since)
            except ValueError:
                since = 0
            with _lock:
                prune_clients()
                client = _clients.get(token)
                if not client:
                    return self.send_json(401, {"error": "Session expired. Please join again."})
                client["last_seen"] = time.time()
                active_name = params.get("with", "")
                messages = []
                if active_name:
                    messages = [
                        m for m in _history.get(pair_key(client["name"], active_name), [])
                        if m["id"] > since
                    ]
                users = [{"name": v["name"]} for v in _clients.values()]
            return self.send_json(200, {"messages": messages, "users": users, "now": time.time()})
        return self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        data = self.read_json()
        if data is None:
            return self.send_json(400, {"error": "Invalid JSON request."})

        if path == "/api/join":
            name = clean_name(data.get("name"))
            if not name:
                return self.send_json(400, {"error": "Please enter a display name."})
            with _lock:
                prune_clients()
                if any(v["name"].casefold() == name.casefold() for v in _clients.values()):
                    return self.send_json(409, {"error": "That username is already online. Choose another."})
                token = uuid.uuid4().hex
                _clients[token] = {"name": name, "last_seen": time.time()}
            return self.send_json(200, {"token": token, "name": name})

        if path == "/api/send":
            token = str(data.get("token", ""))
            target = clean_name(data.get("target"))
            message_text = str(data.get("text", "")).strip()
            if not message_text:
                return self.send_json(400, {"error": "Message cannot be empty."})
            if len(message_text) > MAX_MESSAGE:
                return self.send_json(400, {"error": f"Messages must be {MAX_MESSAGE} characters or fewer."})
            with _lock:
                prune_clients()
                sender = _clients.get(token)
                if not sender:
                    return self.send_json(401, {"error": "Your session expired. Please join again."})
                recipient = next((v for v in _clients.values()
                                  if v["name"].casefold() == target.casefold()), None)
                if not recipient:
                    return self.send_json(404, {"error": f"{target} is offline. Messages are delivered only to online users."})
                msg = {
                    "id": time.time_ns(),
                    "from": sender["name"],
                    "to": recipient["name"],
                    "text": message_text,
                    "time": time.strftime("%H:%M"),
                }
                history = _history.setdefault(pair_key(sender["name"], recipient["name"]), [])
                history.append(msg)
                del history[:-HISTORY_LIMIT]
                sender["last_seen"] = time.time()
            return self.send_json(200, {"ok": True, "message": msg})

        if path == "/api/history":
            token = str(data.get("token", ""))
            target = clean_name(data.get("target"))
            with _lock:
                prune_clients()
                sender = _clients.get(token)
                if not sender:
                    return self.send_json(401, {"error": "Session expired. Please join again."})
                messages = list(_history.get(pair_key(sender["name"], target), []))
                online = any(v["name"].casefold() == target.casefold() for v in _clients.values())
                sender["last_seen"] = time.time()
            return self.send_json(200, {"messages": messages, "online": online})

        if path == "/api/leave":
            token = str(data.get("token", ""))
            with _lock:
                _clients.pop(token, None)
            return self.send_json(200, {"ok": True})

        return self.send_error(404)


def get_lan_ip():
    """Find the LAN IPv4 address used by this computer."""
    import socket
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # This only asks the OS which network interface it would use.
        # It does not send application data to the destination.
        probe.connect(("192.0.2.1", 80))
        return probe.getsockname()[0]
    except OSError:
        try:
            addresses = socket.gethostbyname_ex(socket.gethostname())[2]
            for address in addresses:
                if not address.startswith("127."):
                    return address
        except OSError:
            pass
        return "YOUR-COMPUTER-IP"
    finally:
        probe.close()


if __name__ == "__main__":
    lan_ip = get_lan_ip()
    print("\\nWeb Chat server is running.")
    print(f"Open this address on this computer: http://{lan_ip}:{PORT}")
    print(f"Open the SAME address on other devices on your Wi-Fi: http://{lan_ip}:{PORT}")
    print("The server listens on all network interfaces (0.0.0.0).")
    print("If other devices cannot connect, allow Python through Windows Firewall")
    print("on Private networks. Press Ctrl+C to stop the server.\\n")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
