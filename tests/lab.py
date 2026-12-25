"""What the tests on real machines share: a list of results, and a fake API server."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

results: list[tuple[bool, str, str]] = []
requests: list[dict] = []
close_connections = threading.Event()


def check(name: str, ok: object, detail: object = "") -> bool:
    results.append((bool(ok), name, str(detail)))
    print(f"{'ok  ' if ok else 'FAIL'} {name} {detail}", flush=True)
    return bool(ok)


def wait_for(action, seconds: float, pause: float = 0.5):
    """The first true result of action, or None."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = action()
        if value:
            return value
        time.sleep(pause)
    return None


class Api(BaseHTTPRequestHandler):
    """Answers like the server an engine reports to, and keeps what it receives."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
        try:
            data = json.loads(body)
        except ValueError:
            data = body
        requests.append({
            "time": time.monotonic(), "port": self.server.server_port, "path": self.path,
            "authorization": self.headers.get("Authorization"), "body": data,
        })  # fmt: skip
        answer = b""
        if self.path == "/api/heartbeat":
            reply = {}
            if close_connections.is_set() and data.get("conns"):
                reply["disconnect"] = data["conns"]
            answer = json.dumps(reply).encode()
        elif self.path == "/api/sysinfo":
            answer = b"SYSINFO_UPDATED"
        self.send_response(200)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def do_GET(self):
        requests.append({"time": time.monotonic(), "port": self.server.server_port, "path": self.path, "body": None})
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def start_api(*ports: int) -> None:
    for port in ports:
        threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), Api).serve_forever, daemon=True).start()


def seen(path: str, port: int | None = None, since: float = 0, **fields) -> dict | None:
    for r in requests:
        if r["path"] == path and r["time"] >= since and port in (None, r["port"]):
            if all(isinstance(r["body"], dict) and r["body"].get(k) == v for k, v in fields.items()):
                return r
    return None


def connected_peer() -> dict | None:
    """The report that names who connected."""
    return next((r for r in requests if r["path"] == "/api/audit/conn" and r["body"].get("peer")), None)


def reported_connections() -> dict | None:
    return next((r for r in requests if r["path"] == "/api/heartbeat" and r["body"].get("conns")), None)


def start_id_server(server: Path, folder: Path, log: Path, env: dict[str, str], suffix: str = "") -> str | None:
    """Run copies of hbbs and hbbr in a folder. Returns the public key once they are up."""
    shutil.copytree(server, folder)
    output = log.open("w")
    env = env | {"DB_URL": str(folder / "db_v2.sqlite3")}
    for name, *args in (("hbbs", "-r", "127.0.0.1"), ("hbbr",)):
        subprocess.Popen([folder / f"{name}{suffix}", *args], cwd=folder, env=env, stdout=output, stderr=output)
    key = folder / "id_ed25519.pub"
    return wait_for(lambda: key.is_file() and key.read_text(), 30)


def finish(out: Path) -> int:
    """Write down what the API received, print the result, and return the exit code."""
    for r in requests:
        r.pop("time", None)
    (out / "requests.json").write_text(json.dumps(requests, indent=1, ensure_ascii=False), encoding="utf-8")
    failed = [name for ok, name, _ in results if not ok]
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed: {failed}")
    return 1 if failed else 0
