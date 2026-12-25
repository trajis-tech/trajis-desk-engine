"""Install the macOS app from its disk image and use it.

Only for throwaway machines such as a CI runner: it gives the app permissions behind
the back of macOS, installs a service and sets a password. Everything talks to a fake
API server on this machine.

  python3 smoke.py --first a.dmg --second b.dmg --out <folder>

--second is a later version of --first. Both hold the config ../windows/test-a.txt.
Needs a logged-in desktop and sudo without a password.
"""

from __future__ import annotations

import argparse
import base64
import os
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTS))

from lab import (  # noqa: E402
    check, close_connections, connected_peer, finish, reported_connections, seen, start_api, wait_for,
)  # fmt: skip

APP, NAME, BUNDLE_ID = "TrajisDesk", "trajisdesk", "com.trajis.desk.engine"
INSTALLED = Path("/Applications") / f"{APP}.app"
EXE = INSTALLED / "Contents/MacOS" / APP
HELPER = INSTALLED / "Contents/MacOS/service"
CONFIG_A = TESTS / "windows/test-a.txt"
API, DIRECT_PORT = 21121, 21200
DAEMON = Path(f"/Library/LaunchDaemons/com.carriez.{APP}_service.plist")
AGENT = Path(f"/Library/LaunchAgents/com.carriez.{APP}_server.plist")
LSREGISTER = Path(
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
)


def run(*command: object, ok: bool = True, timeout: float = 180) -> str:
    # Not a pipe: background programs that a command starts would keep a pipe open forever.
    with tempfile.TemporaryFile() as output:
        r = subprocess.run(
            [str(c) for c in command], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, timeout=timeout
        )
        output.seek(0)
        text = output.read().decode(errors="replace").strip()
    if ok and r.returncode:
        raise RuntimeError(f"{' '.join(map(str, command))[:200]}: {text[-1500:]}")
    return text


def sudo(*command: object, **options) -> str:
    return run("sudo", "-n", *command, **options)


def session() -> str:
    """How launchctl names the desktop of the user that runs this."""
    return f"gui/{os.getuid()}"


def engine(*args: object) -> str:
    """The last line, because libraries may print warnings before it.

    With root's own home folder. sudo keeps the one of the user on macOS, and the engine
    then leaves settings there that belong to root, which its service cannot read any more.
    """
    return (sudo("-H", EXE, *args, ok=False, timeout=90).splitlines() or [""])[-1]


def processes(program: Path, *args: str) -> dict[int, str]:
    """Process ID -> user of the running processes with exactly this program and these arguments."""
    wanted = " ".join([str(program), *args])
    found = {}
    for line in run("ps", "-axo", "pid=,user=,args=").splitlines():
        pid, user, command = line.split(None, 2)
        if command.strip() == wanted:
            found[int(pid)] = user
    return found


def servers() -> dict[int, str]:
    return processes(EXE, "--server")


def picture(path: Path) -> None:
    run("screencapture", "-x", path, ok=False)


def unpack(dmg: Path, target: Path, image: Path) -> None:
    image.mkdir()
    run("hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", image, dmg)
    try:
        run("ditto", image / f"{APP}.app", target)
    finally:
        run("hdiutil", "detach", "-force", image)


def allow(service: str) -> None:
    """What a person allows in System Settings. macOS offers no command for it."""
    row = f"'{service}','{BUNDLE_ID}',0,2,4,1,NULL,NULL,NULL,'UNUSED',NULL,0,{int(time.time())}"
    columns = (
        "service,client,client_type,auth_value,auth_reason,auth_version,csreq,policy_id,"
        "indirect_object_identifier_type,indirect_object_identifier,indirect_object_code_identity,flags,last_modified"
    )
    database = "Library/Application Support/com.apple.TCC/TCC.db"
    for command in (["sudo", "-n", "sqlite3", f"/{database}"], ["sqlite3", str(Path.home() / database)]):
        print(service, run(*command, f"INSERT OR REPLACE INTO access ({columns}) VALUES ({row});", ok=False) or "allowed")


def install_service() -> None:
    """What the app does when somebody presses Install and types the administrator's password."""
    sudo(HELPER, "--write-plists")
    sudo("launchctl", "bootstrap", "system", DAEMON)
    run("launchctl", "bootstrap", session(), AGENT)


def stop_service() -> None:
    run("launchctl", "bootout", session(), AGENT, ok=False)
    sudo("launchctl", "bootout", "system", DAEMON, ok=False)
    wait_for(lambda: not servers() and not processes(HELPER), 30)


def forged_config_is_ignored(work: Path) -> None:
    """The engine keeps its log under the name from the config that it accepted."""
    app = work / "forged" / f"{APP}.app"
    run("ditto", INSTALLED, app)
    raw = base64.b64decode(CONFIG_A.read_text()).replace(APP.encode(), b"TamperDesk")
    (app / "Contents/Resources/custom.txt").write_text(base64.b64encode(raw).decode())
    verdict = run("codesign", "--verify", "--strict", app, ok=False)
    check("a changed config breaks the signature", "sealed resource" in verdict, verdict)
    # Signed again, only the engine's own check is left.
    run("codesign", "--force", "--deep", "--sign", "-", app)
    run(app / "Contents/MacOS" / APP, "--get-id", ok=False, timeout=90)
    logs = Path.home() / "Library/Logs"
    used = [name for name in ("TamperDesk", APP, "RustDesk") if (logs / name).is_dir()]
    check("changed config is ignored", used == ["RustDesk"], used)


def remote_session(out: Path) -> None:
    """A real remote session to this machine, opened the way the web page does it."""
    password = secrets.token_urlsafe(12)
    answer = engine("--password", password)
    check("password can be set", answer == "Done!", answer)
    listening = wait_for(lambda: f".{DIRECT_PORT} " in run("netstat", "-an", "-p", "tcp"), 60)
    check("accepts direct connections", listening)
    run("open", f"{NAME}://connect/127.0.0.1:{DIRECT_PORT}?password={password}")
    opened = wait_for(lambda: seen("/api/audit/conn", action="new"), 90)
    check("reports a new connection", opened, opened and opened["body"])
    login = wait_for(connected_peer, 60)
    check("reports who connected", login, login and login["body"])
    listed = wait_for(reported_connections, 30)
    check("heartbeat lists the connection", listed, listed and listed["body"])
    time.sleep(5)
    picture(out / "session.png")
    close_connections.set()
    closed = wait_for(lambda: seen("/api/audit/conn", action="close"), 30)
    check("server can close the connection", closed, closed and closed["body"])
    close_connections.clear()


def use(args: argparse.Namespace, out: Path, work: Path) -> None:
    start_api(API)
    unpack(args.first, INSTALLED, work / "first")
    run("codesign", "--verify", "--deep", "--strict", INSTALLED)
    info = plistlib.loads((INSTALLED / "Contents/Info.plist").read_bytes())
    check("bundle ID", info["CFBundleIdentifier"] == BUNDLE_ID, info["CFBundleIdentifier"])
    config = (INSTALLED / "Contents/Resources/custom.txt").read_text()
    check("signed config is in the app", config == CONFIG_A.read_text().strip())
    forged_config_is_ignored(work)

    names = out / "dns.log"
    watcher = subprocess.Popen(
        ["sudo", "-n", "tcpdump", "-l", "-n", "-i", "any", "port", "53"], stdout=names.open("w"), stderr=subprocess.DEVNULL
    )
    run(LSREGISTER, "-f", INSTALLED, ok=False)
    for service in ("kTCCServiceScreenCapture", "kTCCServiceAccessibility", "kTCCServiceListenEvent", "kTCCServicePostEvent"):
        allow(service)
    sudo("killall", "tccd", ok=False)

    install_service()
    if not check("the service runs for the user on the desktop", wait_for(servers, 60), servers()):
        raise RuntimeError("nothing to test")
    helper = processes(HELPER)
    check("its helper runs as root", list(helper.values()) == ["root"], helper)
    first_server = servers()
    time.sleep(10)
    check("keeps running", first_server == servers(), first_server)
    device_id = wait_for(lambda: (i := engine("--get-id")).isdigit() and i, 60) or ""
    check("has an ID", device_id, device_id)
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
    call = seen("/api/devices/cli", API, id=device_id, device_name="SMOKE")
    check("enrolment reaches the API", answer == "Done!" and call and call["authorization"] == "Bearer one-time-test-token", answer)
    beat = wait_for(lambda: seen("/api/heartbeat", API, id=device_id), 60)
    check("sends heartbeats", beat, beat and beat["body"])
    system = wait_for(lambda: seen("/api/sysinfo", API, id=device_id), 60)
    check("sends system info", system, system and {k: system["body"].get(k) for k in ("hostname", "os", "version")})
    remote_session(out)

    # A picture of the main window, for a person to look at
    run("open", INSTALLED)
    time.sleep(12)
    picture(out / "main.png")

    sudo("killall", "tcpdump", ok=False)
    watcher.wait(10)
    asked = sorted(set(re.findall(r"\b(?:A|AAAA|HTTPS|Type65)\? (\S+)", names.read_text(errors="replace"))))
    check("does not contact RustDesk's servers", not [n for n in asked if "rustdesk" in n], asked)

    # Update: put the next version in the place of this one
    stop_service()
    run("killall", APP, ok=False)
    shutil.move(INSTALLED, work / "old.app")
    unpack(args.second, INSTALLED, work / "second")
    start = time.monotonic()
    install_service()
    check("the next version starts", wait_for(servers, 60) and not set(first_server) & set(servers()), servers())
    check("ID survives an update", wait_for(lambda: engine("--get-id") == device_id, 60), engine("--get-id"))
    check("settings survive an update", engine("--option", "enable-clipboard") == "N")
    check("works after the update", wait_for(lambda: seen("/api/heartbeat", API, since=start, id=device_id), 90))

    stop_service()
    check("the service stops for good", not servers() and not processes(HELPER))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--first", "--second", "--out"):
        parser.add_argument(name, type=lambda p: Path(p).resolve(), required=True)
    args = parser.parse_args()
    if INSTALLED.exists():
        sys.exit(f"{INSTALLED} is already installed. Use a clean machine.")
    work = args.out / "work"
    work.mkdir(parents=True)
    try:
        use(args, args.out, work)
    except Exception as exc:  # keep the evidence of what worked so far
        check("finished", False, repr(exc))
        picture(args.out / "failure.png")
    finally:
        for name in (APP, "RustDesk"):
            logs = Path.home() / "Library/Logs" / name
            if logs.is_dir():
                shutil.copytree(logs, args.out / "logs" / name, dirs_exist_ok=True)
        (args.out / "launchd.log").write_text(run("launchctl", "print", session(), ok=False), encoding="utf-8")
    return finish(args.out)


if __name__ == "__main__":
    raise SystemExit(main())
