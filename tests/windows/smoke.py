"""Install a compiled engine on a clean Windows machine and use it.

Only for throwaway machines such as a CI runner: it installs a service, sets a
password and uninstalls again. Everything talks to servers on this machine.

  python smoke.py --engine <build folder> --server <hbbs folder> --out <folder>

test-a.txt and test-b.txt are configs signed for the public key in engine.toml.
They only name 127.0.0.1 and differ in the API port.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "tools"))

import make_placeholder_icons  # noqa: E402

APP = "TrajisDesk"
INSTALLED = Path(os.environ["ProgramFiles"]) / APP
ASSETS = "data/flutter_assets/assets"
EXE = INSTALLED / f"{APP}.exe"
API_A, API_B, DIRECT_PORT = 21121, 21122, 21200

results: list[tuple[bool, str, str]] = []
requests: list[dict] = []
close_connections = threading.Event()


def check(name: str, ok: object, detail: object = "") -> bool:
    results.append((bool(ok), name, str(detail)))
    print(f"{'ok  ' if ok else 'FAIL'} {name} {detail}", flush=True)
    return bool(ok)


def wait_for(action, seconds: float):
    """The first true result of action, or None."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = action()
        if value:
            return value
        time.sleep(0.5)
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


def seen(path: str, port: int | None = None, since: float = 0, **fields) -> dict | None:
    for r in requests:
        if r["path"] == path and r["time"] >= since and port in (None, r["port"]):
            if all(isinstance(r["body"], dict) and r["body"].get(k) == v for k, v in fields.items()):
                return r
    return None


def powershell(command: str) -> str:
    r = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, errors="replace", timeout=60,
    )  # fmt: skip
    return (r.stdout + r.stderr).strip()


def engine(*args: str, exe: Path = EXE, timeout: float = 120) -> str:
    # Not a pipe: the background programs that it starts would keep a pipe open forever.
    with tempfile.TemporaryFile() as output:
        subprocess.run([exe, *args], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL, timeout=timeout)
        output.seek(0)
        return output.read().decode(errors="replace").strip()


def screenshot(path: Path) -> None:
    powershell(
        "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
        "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
        "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
        "[System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
        f"$i.Save('{path}')"
    )


def service_state() -> str:
    return powershell(f"(Get-Service {APP} -ErrorAction SilentlyContinue).Status")


def window_titles(name: str) -> str:
    return powershell(f"(Get-Process {name} -ErrorAction SilentlyContinue).MainWindowTitle | Where-Object {{ $_ }}")


def processes(*first_args: str) -> list[int]:
    """IDs of the running engine processes that were started with one of these arguments."""
    listed = powershell(
        f"Get-CimInstance Win32_Process -Filter \"Name='{APP}.exe'\" | ForEach-Object {{ $_.ProcessId.ToString() + ' ' + $_.CommandLine }}"
    )
    found = []
    for line in listed.splitlines():
        pid, _, command = line.partition(" ")
        args = command.rpartition('.exe"' if '.exe"' in command else ".exe")[2].split()
        if pid.isdigit() and args and args[0] in first_args:
            found.append(int(pid))
    return found


def as_system(folder: Path, *command: object, timeout: float = 300) -> str:
    """Run a program the way a Windows service does, and return what it prints. The folder must be new."""
    folder.mkdir()
    script, output, done = folder / "run.cmd", folder / "output.txt", folder / "done.txt"
    line = subprocess.list2cmdline([str(c) for c in command])
    script.write_text(f'@{line} > "{output}" 2>&1\n@echo done > "{done}"\n', encoding="utf-8")
    task = "TrajisSmoke"
    subprocess.run(
        ["schtasks", "/create", "/f", "/tn", task, "/ru", "SYSTEM", "/sc", "once", "/st", "00:00", "/tr", str(script)],
        check=True, capture_output=True,
    )  # fmt: skip
    subprocess.run(["schtasks", "/run", "/tn", task], check=True, capture_output=True)
    if not wait_for(done.is_file, timeout):
        raise TimeoutError(line)
    return output.read_text(encoding="utf-8", errors="replace").strip()


def portable(build: Path, folder: Path, config: Path | str) -> Path:
    """A package. The installer copies this folder and expects the program under the name in the config."""
    shutil.copytree(build, folder)
    (folder / "rustdesk.exe").rename(folder / f"{APP}.exe")
    (folder / ASSETS / "icon.png").write_bytes(make_placeholder_icons.as_png(make_placeholder_icons.render(256)))
    shutil.copyfile(HERE.parent.parent / "assets/app.ico", folder / ASSETS / "icon.ico")
    target = folder / "custom.txt"
    if isinstance(config, Path):
        shutil.copyfile(config, target)
    else:
        target.write_text(config)
    return folder / f"{APP}.exe"


def running() -> bool:
    return bool(wait_for(lambda: EXE.is_file() and service_state() == "Running" and processes("--server"), 90))


def restart_service() -> None:
    powershell(f"Stop-Service {APP} -Force; Get-Process {APP} -ErrorAction SilentlyContinue | Stop-Process -Force; Start-Service {APP}")


def run(build: Path, server: Path, out: Path) -> None:
    work = out / "work"
    work.mkdir(parents=True)
    config_a, config_b = HERE / "test-a.txt", HERE / "test-b.txt"
    for port in (API_A, API_B):
        threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), Api).serve_forever, daemon=True).start()

    hbbs_dir = work / "hbbs"
    shutil.copytree(server, hbbs_dir)
    log = (out / "hbbs.log").open("w")
    for program in (["hbbs.exe", "-r", "127.0.0.1"], ["hbbr.exe"]):
        env = os.environ | {"DB_URL": str(hbbs_dir / "db_v2.sqlite3")}
        subprocess.Popen([hbbs_dir / program[0], *program[1:]], cwd=hbbs_dir, env=env, stdout=log, stderr=log)
    public_key = wait_for(lambda: (hbbs_dir / "id_ed25519.pub").is_file() and (hbbs_dir / "id_ed25519.pub").read_text(), 30)
    check("official ID server started", public_key)

    # A changed config must not be accepted. The engine keeps its data under the name it accepted.
    raw = bytearray(base64.b64decode(config_a.read_text()))
    raw = raw.replace(b"TrajisDesk", b"TamperDesk")
    tampered = portable(build, work / "tampered", base64.b64encode(raw).decode())
    engine("--get-id", exe=tampered)
    used = [name for name in ("TamperDesk", APP, "RustDesk") if (Path(os.environ["APPDATA"]) / name / "log/get-id").is_dir()]
    check("changed config is ignored", used == ["RustDesk"], used)

    # The ID server asks RustDesk for new versions when it starts. From here on only the engine can.
    powershell("Clear-DnsClientCache")

    # Install
    first = portable(build, work / "first", config_a)
    engine("--silent-install", "printer=0", exe=first, timeout=300)
    if not check("installs under our name", running(), f"service {service_state()}"):
        raise RuntimeError("nothing to test")
    first_server = processes("--server")
    time.sleep(10)
    check("keeps running", first_server and first_server == processes("--server"), first_server)
    check("signed config is installed", (INSTALLED / "custom.txt").read_text() == config_a.read_text())
    shown = powershell(
        "Get-ItemProperty HKLM:/SOFTWARE/Microsoft/Windows/CurrentVersion/Uninstall/*"
        f" | Where-Object PSChildName -eq '{APP}' | Select-Object -ExpandProperty DisplayIcon"
    )
    check("our icon is used", Path(shown) == INSTALLED / ASSETS / "icon.ico" and Path(shown).is_file(), shown)
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{APP.lower()}\shell\open\command") as key:
            command = winreg.QueryValue(key, None)
    except OSError as exc:
        command = exc
    check("web links open the client", str(EXE).lower() in str(command).lower(), command)
    device_id = wait_for(lambda: engine("--get-id"), 60) or ""
    check("has an ID", device_id.isdigit(), device_id)
    # The agent that updates the engine is a Windows service.
    seen_by_system = as_system(work / "system-id", EXE, "--get-id")
    check("a service sees the same ID", seen_by_system == device_id, seen_by_system)
    check("idle without a connection", not processes("--cm"))
    engine("--option", "enable-clipboard", "N")

    # Locked settings and enrolment
    engine("--option", "custom-rendezvous-server", "198.51.100.1")
    check("server address is locked", engine("--option", "custom-rendezvous-server") == "127.0.0.1", engine("--option", "custom-rendezvous-server"))
    check("built-in update is off", engine("--option", "allow-auto-update") == "N", engine("--option", "allow-auto-update"))
    answer = as_system(work / "system-assign", EXE, "--assign", "--token", "one-time-test-token", "--device_name", "SMOKE")
    call = seen("/api/devices/cli", API_A, id=device_id, device_name="SMOKE")
    check("enrolment reaches the API", answer == "Done!" and call and call["authorization"] == "Bearer one-time-test-token", answer)
    beat = wait_for(lambda: seen("/api/heartbeat", API_A, id=device_id), 60)
    check("sends heartbeats", beat, beat and beat["body"])
    info = wait_for(lambda: seen("/api/sysinfo", API_A, id=device_id), 60)
    check("sends system info", info, info and {k: info["body"].get(k) for k in ("hostname", "os", "version")})

    def registered():
        with sqlite3.connect(f"file:{(hbbs_dir / 'db_v2.sqlite3').as_posix()}?mode=ro", uri=True) as db:
            return db.execute("select count(*) from peer where id = ?", [device_id]).fetchone()[0]

    check("registers with the ID server", wait_for(registered, 60))

    # A real remote session to this machine, opened the way the web page does it
    password = secrets.token_urlsafe(12)
    check("password can be set", engine("--password", password) == "Done!")
    listening = f"@(Get-NetTCPConnection -State Listen -LocalPort {DIRECT_PORT} -ErrorAction SilentlyContinue).Count"
    check("accepts direct connections", wait_for(lambda: powershell(listening) not in ("", "0"), 60))
    os.startfile(f"{APP.lower()}://connect/127.0.0.1:{DIRECT_PORT}?password={password}")
    opened = wait_for(lambda: seen("/api/audit/conn", action="new"), 90)
    check("reports a new connection", opened, opened and opened["body"])

    def authorized():
        return next((r for r in requests if r["path"] == "/api/audit/conn" and r["body"].get("peer")), None)

    login = wait_for(authorized, 60)
    check("reports who connected", login, login and login["body"])
    with_conns = wait_for(lambda: next((r for r in requests if r["path"] == "/api/heartbeat" and r["body"].get("conns")), None), 30)
    check("heartbeat lists the connection", with_conns, with_conns and with_conns["body"])
    check("a connection shows in the process list", wait_for(lambda: processes("--cm"), 30))
    time.sleep(5)
    screenshot(out / "session.png")
    print("windows:", window_titles(APP), flush=True)
    close_connections.set()
    closed = wait_for(lambda: seen("/api/audit/conn", action="close"), 30)
    check("server can close the connection", closed, closed and closed["body"])
    close_connections.clear()
    check("and is gone from it afterwards", wait_for(lambda: not processes("--cm"), 90))

    # A picture of the main window, for a person to look at
    window = subprocess.Popen([EXE], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(12)
    screenshot(out / "main.png")
    window.kill()

    names = powershell("Get-DnsClientCache | Where-Object Entry -match 'rustdesk' | Select-Object -ExpandProperty Entry -Unique")
    check("does not contact RustDesk's servers", not names, names)

    # Another customer's servers: replace the config, keep everything else
    shutil.copyfile(config_b, INSTALLED / "custom.txt")
    start = time.monotonic()
    restart_service()
    check("new config takes effect", wait_for(lambda: seen("/api/heartbeat", API_B, id=device_id), 90))
    check("old server is no longer used", not seen("/api/heartbeat", API_A, since=start + 30))
    check("ID survives a config change", engine("--get-id") == device_id)

    # Update: install the next build over this one
    second = portable(build, work / "second", config_b)
    before = processes("--server")
    print("update:", as_system(work / "system-update", second, "--silent-install", "printer=0"))
    check("a service can update it", running() and not set(before) & set(processes("--server")))
    check("the update is in place", (INSTALLED / "custom.txt").read_text() == config_b.read_text())
    check("ID survives an update", wait_for(lambda: engine("--get-id") == device_id, 60), engine("--get-id"))
    check("settings survive an update", engine("--option", "enable-clipboard") == "N")
    start = time.monotonic()
    check("works after the update", wait_for(lambda: seen("/api/heartbeat", API_B, since=start, id=device_id), 90))

    engine("--uninstall", timeout=300)
    check("uninstalls", wait_for(lambda: not EXE.exists() and not service_state(), 90), service_state())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not ctypes.windll.shell32.IsUserAnAdmin():
        sys.exit("Run this as administrator, on a machine that can be thrown away.")
    if EXE.exists():
        sys.exit(f"{EXE} is already installed. Use a clean machine.")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    try:
        run(args.engine.resolve(), args.server.resolve(), out)
    except Exception as exc:  # keep the evidence of what worked so far
        check("finished", False, repr(exc))
        screenshot(out / "failure.png")
    finally:
        for r in requests:
            r.pop("time", None)
        (out / "requests.json").write_text(json.dumps(requests, indent=1, ensure_ascii=False), encoding="utf-8")
        print("other hosts looked up:", powershell("(Get-DnsClientCache).Entry | Sort-Object -Unique").split(), flush=True)
        system = Path(os.environ["SystemRoot"]) / "ServiceProfiles/LocalService/AppData/Roaming"
        for place, folder in (("user", Path(os.environ["APPDATA"])), ("system", system)):
            for name in (APP, "RustDesk"):
                if (folder / name / "log").is_dir():
                    shutil.copytree(folder / name / "log", out / "logs" / f"{place}-{name}", dirs_exist_ok=True)
    failed = [name for ok, name, _ in results if not ok]
    print(f"{len(results) - len(failed)} passed, {len(failed)} failed: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
