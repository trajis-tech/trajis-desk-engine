"""Install the Linux package on a computer with a desktop and use it.

Only for throwaway machines such as a CI runner: it installs services, sets a
password and uninstalls again. Everything talks to servers on this machine.

  sudo python3 smoke.py --first a.deb --second b.deb --official rustdesk.deb \
      --server <hbbs folder> --user <who is logged in on the desktop> --out <folder>

--second is a later version of --first. Both hold the config ../windows/test-a.txt.
Needs a session of that user on display :0, xdg-utils, ImageMagick and tcpdump.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import pwd
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTS))

from lab import (  # noqa: E402
    check, close_connections, connected_peer, finish, reported_connections, seen, start_api, start_id_server, wait_for,
)  # fmt: skip

APP, NAME, PACKAGE = "TrajisDesk", "trajisdesk", "trajis-desk"
EXE = Path("/usr/bin") / NAME
SHARE = Path("/usr/share") / NAME
CONFIG = SHARE / "custom.txt"
CONFIG_A, CONFIG_B = (TESTS / f"windows/test-{x}.txt" for x in "ab")
# One package for all customers: its servers can be changed, the ones of the other two cannot.
CONFIG_GENERAL = TESTS / "windows/test-general.txt"
API_A, API_B, DIRECT_PORT = 21121, 21122, 21200


def run(*command: object, ok: bool = True, timeout: float = 300, env: dict | None = None) -> str:
    # Not a pipe: background programs that a command starts would keep a pipe open forever.
    with tempfile.TemporaryFile() as output:
        r = subprocess.run(
            [str(c) for c in command], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            timeout=timeout, env=os.environ | (env or {}),
        )  # fmt: skip
        output.seek(0)
        text = output.read().decode(errors="replace").strip()
    if ok and r.returncode:
        raise RuntimeError(f"{' '.join(map(str, command))[:200]}: {text[-1500:]}")
    return text


def engine(*args: object, exe: Path = EXE) -> str:
    """The last line with text, because libraries may print warnings before it."""
    return ([line for line in run(exe, *args, ok=False, timeout=90).splitlines() if line.strip()] or [""])[-1]


def apt(*args: object) -> str:
    return run("apt-get", "-y", "-o", "Dpkg::Options::=--force-confold", *args, env={"DEBIAN_FRONTEND": "noninteractive"})


def service_state(name: str = NAME) -> str:
    return run("systemctl", "is-active", name, ok=False)


def processes(argument: str) -> dict[int, str]:
    """Process ID -> user of every engine process that was started with this argument."""
    found = {}
    for line in run("ps", "-eo", "pid=,user:32=,args=").splitlines():
        pid, user, *command = line.split()
        if len(command) > 1 and Path(command[0]).name == NAME and command[1] == argument:
            found[int(pid)] = user
    return found


def running(user: str) -> bool:
    return service_state() == "active" and user in processes("--server").values()


class Desktop:
    def __init__(self, user: str):
        self.user = user
        entry = pwd.getpwnam(user)
        self.env = {
            "DISPLAY": ":0", "XAUTHORITY": f"{entry.pw_dir}/.Xauthority", "HOME": entry.pw_dir,
            "XDG_RUNTIME_DIR": f"/run/user/{entry.pw_uid}",
            "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{entry.pw_uid}/bus",
        }  # fmt: skip

    def run(self, *command: object, **options) -> str:
        return run("runuser", "-u", self.user, "--", *command, env=self.env, **options)

    def start(self, *command: object) -> subprocess.Popen:
        return subprocess.Popen(
            ["runuser", "-u", self.user, "--", *map(str, command)], env=os.environ | self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip

    def picture(self, path: Path) -> None:
        run("import", "-window", "root", path, ok=False, env=self.env)


def forged_config_is_ignored(package: Path, work: Path) -> None:
    """The engine keeps its log under the name from the config that it accepted."""
    run("dpkg-deb", "--extract", package, work / "forged")
    folder = work / "forged/usr/share" / NAME
    raw = base64.b64decode(CONFIG_A.read_text()).replace(APP.encode(), b"TamperDesk")
    (folder / "custom.txt").write_text(base64.b64encode(raw).decode())
    home = work / "forged-home"
    home.mkdir()
    said = run(folder / NAME, "--get-id", ok=False, timeout=90, env={"HOME": str(home)})
    used = sorted(p.name for p in (home / ".local/share/logs").glob("*"))
    check("changed config is ignored", used == ["RustDesk"], used or said[-500:])


def remote_session(desktop: Desktop, out: Path) -> None:
    """A real remote session to this machine, opened the way the web page does it."""
    password = secrets.token_urlsafe(12)
    answer = engine("--password", password)
    check("password can be set", answer == "Done!", answer)
    listening = wait_for(lambda: f":{DIRECT_PORT} " in run("ss", "-ltn"), 60)
    check("accepts direct connections", listening)
    desktop.start("xdg-open", f"{NAME}://connect/127.0.0.1:{DIRECT_PORT}?password={password}")
    opened = wait_for(lambda: seen("/api/audit/conn", action="new"), 90)
    check("reports a new connection", opened, opened and opened["body"])
    login = wait_for(connected_peer, 60)
    check("reports who connected", login, login and login["body"])
    listed = wait_for(reported_connections, 30)
    check("heartbeat lists the connection", listed, listed and listed["body"])
    check("a connection shows in the process list", wait_for(lambda: processes("--cm"), 30))
    time.sleep(5)
    desktop.picture(out / "session.png")
    close_connections.set()
    closed = wait_for(lambda: seen("/api/audit/conn", action="close"), 30)
    check("server can close the connection", closed, closed and closed["body"])
    close_connections.clear()
    check("and is gone from it afterwards", wait_for(lambda: not processes("--cm"), 90))


def use(args: argparse.Namespace, out: Path, work: Path) -> None:
    desktop = Desktop(args.user)
    start_api(API_A, API_B)
    database = work / "hbbs/db_v2.sqlite3"
    key = start_id_server(args.server, work / "hbbs", out / "hbbs.log", dict(os.environ))
    check("official ID server started", key)

    # The ID server asks RustDesk for new versions when it starts. From here on only the engine can.
    names = out / "dns.log"
    watcher = subprocess.Popen(["tcpdump", "-l", "-n", "-i", "any", "port", "53"], stdout=names.open("w"), stderr=subprocess.DEVNULL)

    # Install
    apt("install", args.first)
    if not check("installs and runs for the user on the desktop", wait_for(lambda: running(args.user), 90), processes("--server")):
        raise RuntimeError(f"nothing to test: service {service_state()}")
    first_server = processes("--server")
    time.sleep(10)
    check("keeps running", first_server == processes("--server"), first_server)
    check("signed config is installed", CONFIG.read_text() == CONFIG_A.read_text().strip())
    opener = desktop.run("xdg-mime", "query", "default", f"x-scheme-handler/{NAME}", ok=False)
    check("web links open the client", opener == f"{NAME}-link.desktop", opener)
    entries = [f"/usr/share/applications/{NAME}{x}.desktop" for x in ("", "-link")]
    problems = [line for line in run("desktop-file-validate", *entries, ok=False).splitlines() if "error" in line]
    check("menu entries are valid", not problems, problems)
    device_id = wait_for(lambda: (i := engine("--get-id")).isdigit() and i, 60) or ""
    check("has an ID", device_id, device_id)
    check("idle without a connection", not processes("--cm"))
    forged_config_is_ignored(args.first, work)  # needs the libraries that the package brought
    engine("--option", "enable-clipboard", "N")

    # Locked settings and enrolment
    engine("--option", "custom-rendezvous-server", "198.51.100.1")
    for name, option, wanted in (
        ("server address is locked", "custom-rendezvous-server", "127.0.0.1"),
        ("built-in update is off", "allow-auto-update", "N"),
    ):
        value = engine("--option", option)
        check(name, value == wanted, value)
    answer = engine("--assign", "--token", "one-time-test-token", "--device_name", "SMOKE")
    call = seen("/api/devices/cli", API_A, id=device_id, device_name="SMOKE")
    check("enrolment reaches the API", answer == "Done!" and call and call["authorization"] == "Bearer one-time-test-token", answer)
    beat = wait_for(lambda: seen("/api/heartbeat", API_A, id=device_id), 60)
    check("sends heartbeats", beat, beat and beat["body"])
    info = wait_for(lambda: seen("/api/sysinfo", API_A, id=device_id), 60)
    check("sends system info", info, info and {k: info["body"].get(k) for k in ("hostname", "os", "version")})

    def registered():
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
            return db.execute("select count(*) from peer where id = ?", [device_id]).fetchone()[0]

    check("registers with the ID server", wait_for(registered, 60))
    remote_session(desktop, out)

    # A picture of the main window, for a person to look at
    window = desktop.start(EXE)
    time.sleep(12)
    desktop.picture(out / "main.png")
    window.terminate()

    watcher.terminate()
    asked = sorted(set(re.findall(r"\b(?:A|AAAA|HTTPS)\? (\S+)", names.read_text())))
    check("does not contact RustDesk's servers", not [n for n in asked if "rustdesk" in n], asked)

    # Another customer's servers: replace the config, keep everything else
    shutil.copyfile(CONFIG_B, CONFIG)
    start = time.monotonic()
    run("systemctl", "restart", NAME)
    check("new config takes effect", wait_for(lambda: seen("/api/heartbeat", API_B, id=device_id), 90))
    check("old server is no longer used", not seen("/api/heartbeat", API_A, since=start + 30))
    check("ID survives a config change", engine("--get-id") == device_id)
    general_package(args.user, device_id)

    # Update: install the next version over this one
    before = processes("--server")
    start = time.monotonic()
    apt("install", args.second)
    updated = wait_for(lambda: running(args.user) and not set(before) & set(processes("--server")), 90)
    check("the update restarts it", updated, processes("--server"))
    check("the update keeps this computer's config", CONFIG.read_text() == CONFIG_B.read_text())
    check("ID survives an update", wait_for(lambda: engine("--get-id") == device_id, 60), engine("--get-id"))
    check("settings survive an update", engine("--option", "enable-clipboard") == "N")
    check("works after the update", wait_for(lambda: seen("/api/heartbeat", API_B, since=start, id=device_id), 90))

    run("systemctl", "disable", "--now", NAME)
    apt("install", "--reinstall", args.second)
    check("a service that was turned off stays off", service_state() == "inactive", service_state())
    run("systemctl", "enable", "--now", NAME)

    # Next to the official client
    apt("install", args.official)
    start = time.monotonic()
    check("still works next to RustDesk", wait_for(lambda: seen("/api/heartbeat", API_B, since=start, id=device_id), 90))
    check("both services run", (service_state(), service_state("rustdesk")) == ("active", "active"))

    apt("purge", PACKAGE)
    left = [str(p) for p in (EXE, SHARE, Path(f"/usr/lib/systemd/system/{NAME}.service")) if os.path.lexists(p)]
    check("uninstalls", not left and not processes("--server"), left)
    check("leaves RustDesk alone", service_state("rustdesk") == "active" and Path("/usr/bin/rustdesk").exists())


def use_config(config: Path) -> float:
    shutil.copyfile(config, CONFIG)
    start = time.monotonic()
    run("systemctl", "restart", NAME)
    return start


def general_package(user: str, device_id: str) -> None:
    """Point the package that everybody gets to the servers of one customer."""
    start = use_config(CONFIG_GENERAL)
    check("general config uses the shared servers", wait_for(lambda: seen("/api/heartbeat", API_A, since=start, id=device_id), 90))
    # The text that members copy from the web page, see config_string() of trajis-desk-saas
    servers = {"host": "127.0.0.1:21116", "relay": "127.0.0.1:21117", "api": f"http://127.0.0.1:{API_B}", "key": "TEST-B"}
    text = base64.urlsafe_b64encode(json.dumps(servers, separators=(",", ":")).encode()).decode()[::-1]
    names = {"host": "custom-rendezvous-server", "relay": "relay-server", "api": "api-server", "key": "key"}

    def taken_over() -> bool:
        return all(engine("--option", option) == servers[name] for name, option in names.items())

    run("runuser", "-u", user, "--", EXE, "--config", text, ok=False, timeout=90)
    check("only administrators can change its servers", not taken_over())
    start = time.monotonic()
    engine("--config", text)
    check("--config changes its servers", wait_for(taken_over, 30), {o: engine("--option", o) for o in names.values()})
    check("it reports to the new servers", wait_for(lambda: seen("/api/heartbeat", API_B, since=start, id=device_id), 90))
    start = use_config(CONFIG_GENERAL)
    check("and still does after a restart", wait_for(lambda: seen("/api/heartbeat", API_B, since=start, id=device_id), 90))
    check("no longer to the shared ones", not seen("/api/heartbeat", API_A, since=start))

    start = use_config(CONFIG_B)
    engine("--config", text)
    check("a locked config wins over changed servers", engine("--option", "key") != servers["key"], engine("--option", "key"))
    check("works with the locked config again", wait_for(lambda: seen("/api/heartbeat", API_B, since=start, id=device_id), 90))


def keep_logs(out: Path, user: str) -> None:
    for home in (Path("/root"), Path(pwd.getpwnam(user).pw_dir)):
        for name in (APP, "RustDesk"):
            logs = home / ".local/share/logs" / name
            if logs.is_dir():
                shutil.copytree(logs, out / "logs" / f"{home.name}-{name}", dirs_exist_ok=True)
    (out / "journal.log").write_text(run("journalctl", "-u", NAME, "--no-pager", ok=False), encoding="utf-8")
    (out / "sessions.log").write_text(run("loginctl", "list-sessions", ok=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--first", "--second", "--official", "--server", "--out"):
        parser.add_argument(name, type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--user", required=True)
    args = parser.parse_args()
    if os.geteuid():
        sys.exit("Run this as root, on a machine that can be thrown away.")
    if EXE.exists():
        sys.exit(f"{EXE} is already installed. Use a clean machine.")
    work = args.out / "work"
    work.mkdir(parents=True)
    try:
        use(args, args.out, work)
    except Exception as exc:  # keep the evidence of what worked so far
        check("finished", False, repr(exc))
        Desktop(args.user).picture(args.out / "failure.png")
    finally:
        keep_logs(args.out, args.user)
    return finish(args.out)


if __name__ == "__main__":
    raise SystemExit(main())
