"""Install a compiled Android app in an emulator and control a computer with it.

Only for throwaway machines such as a CI runner: it installs the official
RustDesk package as the computer to be controlled and sets a password for it.
The app only talks to this machine, which the emulator reaches through adb.

  python smoke.py --apk built.apk --official official.apk --build-tools <dir> --out <folder>

Needs a running emulator, an X server on $DISPLAY, xdotool and xinput.
test.txt is a config signed for the public key in engine.toml.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import secrets
import struct
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

import apk_config  # noqa: E402

APP_ID = "com.trajis.desk"
OFFICIAL_ID = "com.carriez.flutter_hbb"
ACTIVITY = "com.carriez.flutter_hbb.MainActivity"
PEER = "/usr/bin/rustdesk"
PORT = 21118
# The remote desktop is one flat colour, so it is easy to recognise on the phone.
COLOUR = (0xC0, 0x20, 0x80)

results: list[tuple[bool, str, str]] = []


def check(name: str, ok: object, detail: object = "") -> bool:
    results.append((bool(ok), name, str(detail)))
    print(f"{'ok  ' if ok else 'FAIL'} {name} {detail}", flush=True)
    return bool(ok)


def wait_for(action, seconds: float, pause: float = 1):
    """The first true result of action, or None."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = action()
        if value:
            return value
        time.sleep(pause)
    return None


def run(*args: object, timeout: float = 120, ok: bool = True) -> str:
    r = subprocess.run([str(a) for a in args], capture_output=True, timeout=timeout)
    text = (r.stdout + r.stderr).decode("utf-8", "replace").strip()
    if ok and r.returncode:
        raise RuntimeError(f"{args[0]} {args[1]}: {text[-1500:]}")
    return text


def adb(*args: object, timeout: float = 120, ok: bool = True) -> str:
    return run("adb", *args, timeout=timeout, ok=ok)


def package(built: Path, config: str, name: str, tools: Path, work: Path) -> Path:
    unsigned, aligned = work / f"{name}-unsigned.apk", work / f"{name}.apk"
    apk_config.insert(built, config, unsigned)
    run(tools / "zipalign", "-P", "16", "4", unsigned, aligned)
    keystore = work / "throwaway.jks"
    if not keystore.exists():
        run(
            "keytool", "-genkeypair", "-keystore", keystore, "-storepass", "throwaway", "-alias", "test",
            "-keyalg", "RSA", "-keysize", "2048", "-validity", "2", "-dname", "CN=Test",
        )  # fmt: skip
    run(tools / "apksigner", "sign", "--ks", keystore, "--ks-pass", "pass:throwaway", aligned)
    run(tools / "apksigner", "verify", aligned)
    return aligned


def elements() -> list[ET.Element]:
    raw = adb("exec-out", "uiautomator", "dump", "/dev/tty", ok=False)
    start, end = raw.find("<?xml"), raw.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return []
    return list(ET.fromstring(raw[start : end + len("</hierarchy>")]).iter("node"))


def nodes() -> list[tuple[str, tuple[int, int, int, int]]]:
    """Every text on the screen with its box. Flutter puts its texts into content-desc."""
    found = []
    for node in elements():
        text = node.get("content-desc") or node.get("text") or ""
        if text:
            found.append((text, tuple(int(n) for n in re.findall(r"\d+", node.get("bounds", "")))))
    return found


def find(text: str):
    return next((n for n in nodes() if text in n[0]), None)


def tap(node) -> None:
    left, top, right, bottom = node[1]
    adb("shell", "input", "tap", (left + right) // 2, (top + bottom) // 2)


def picture(out: Path, name: str) -> None:
    (out / f"{name}.png").write_bytes(subprocess.run(["adb", "exec-out", "screencap", "-p"], capture_output=True).stdout)


def share_of_colour() -> float:
    """How much of the phone's screen shows the colour of the remote desktop."""
    raw = subprocess.run(["adb", "exec-out", "screencap"], capture_output=True).stdout
    if len(raw) < 16:
        return 0
    width, height = struct.unpack_from("<II", raw)
    pixels = raw[len(raw) - width * height * 4 :]
    samples = range(0, len(pixels) - 3, 4 * 997)
    return sum(all(abs(pixels[i + c] - COLOUR[c]) < 40 for c in range(3)) for i in samples) / len(samples)


def start_app(app_id: str = APP_ID) -> None:
    adb("shell", "am", "force-stop", app_id)
    adb("shell", "am", "start", "-W", "-n", f"{app_id}/{ACTIVITY}")


def handler(scheme: str) -> str:
    return adb(
        "shell", "cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.VIEW",
        "-c", "android.intent.category.BROWSABLE", "-d", f"{scheme}://x", ok=False,
    ).splitlines()[-1]  # fmt: skip


def start_peer(password: str, log: Path) -> None:
    """The computer to be controlled: the official package, reachable by address."""
    run("sudo", "systemctl", "stop", "rustdesk", ok=False)
    run("xsetroot", "-solid", "#%02x%02x%02x" % COLOUR)
    with log.open("wb") as f:
        subprocess.Popen(
            ["sudo", "--preserve-env=DISPLAY", "env", "XDG_SESSION_TYPE=x11", PEER, "--server"],
            stdin=subprocess.DEVNULL, stdout=f, stderr=f,
        )  # fmt: skip
    # The running server takes the settings; it needs a moment before it answers.
    if not wait_for(lambda: "Done" in run("sudo", PEER, "--password", password, ok=False), 40, 2):
        raise RuntimeError("the computer to control did not take the password")
    for name, value in (
        ("custom-rendezvous-server", "127.0.0.1"),
        ("verification-method", "use-permanent-password"),
        ("approve-mode", "password"),
        ("direct-access-port", str(PORT)),
        ("direct-server", "Y"),
    ):
        run("sudo", PEER, "--option", name, value, ok=False)


def open_link(link: str) -> float:
    """Open a link like a web page would, and return how much of the remote desktop arrives."""
    adb("shell", "am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", f"'{link}'")
    return wait_for(lambda: (share := share_of_colour()) > 0.1 and share, 60) or share_of_colour()


def close_app(app_id: str) -> bool:
    adb("shell", "am", "force-stop", app_id)
    return bool(wait_for(lambda: f"127.0.0.1:{PORT}" not in run("ss", "-tn", "state", "established"), 30))


def listening() -> bool:
    return f":{PORT} " in run("ss", "-ltn")


def mouse() -> tuple[int, int]:
    x, y = re.findall(r"\d+", run("xdotool", "getmouselocation"))[:2]
    return int(x), int(y)


def finger(*path: tuple[int, int]) -> None:
    """Move one finger along the path, from the kernel of the emulated phone upwards.

    Not with "adb shell input": Flutter sees two fingers in what that command injects.
    """
    for x, y in path:
        adb("emu", "event", "mouse", x, y, 0, 1)
        time.sleep(0.04)
    adb("emu", "event", "mouse", *path[-1], 0, 0)


def use_finger_and_keyboard(out: Path) -> None:
    log = out / "input.log"

    def received(event: str, detail: int):
        pattern = rf"{event}\)\s+device: .*\s+(?:time: .*\s+)?detail: {detail}\b"
        return re.search(pattern, log.read_text(encoding="utf-8", errors="replace"))

    run("xdotool", "mousemove", 300, 300)
    with log.open("wb") as f:
        listener = subprocess.Popen(["stdbuf", "-oL", "xinput", "test-xi2", "--root"], stdout=f, stderr=f)
    try:
        time.sleep(1)
        before = mouse()

        def moved():
            finger(*((300 + 40 * i, 1050 + 35 * i) for i in range(12)))
            time.sleep(1)
            x, y = mouse()
            return x > before[0] + 50 and y > before[1] + 50

        check("a finger moves the remote mouse", wait_for(moved, 20), f"{before} -> {mouse()}")

        def clicked():
            finger((540, 1260))
            time.sleep(1)
            return received("RawButtonPress", 1)

        check("a tap clicks on the computer", wait_for(clicked, 20))

        def typed():
            adb("shell", "input", "keyevent", "KEYCODE_K")
            time.sleep(1)
            return received("RawKeyPress", 45)  # K in the usual evdev layout

        check("a key on the phone arrives on the computer", wait_for(typed, 20))
    finally:
        listener.terminate()


def control(app_id: str, link: str, out: Path) -> None:
    # Android's hint about full-screen apps would darken the picture.
    adb("shell", "settings", "put", "secure", "immersive_mode_confirmations", "confirmed")
    # Upstream only listens for links while its connection page is open.
    start_app(app_id)
    wait_for(lambda: find("Connection"), 60)
    check("the phone does not show the remote colour yet", share_of_colour() < 0.02, share_of_colour())
    share = open_link(link)
    picture(out, "3-session")
    if check("a link starts a session, the picture arrives", share > 0.1, f"{share:.0%} of the screen"):
        use_finger_and_keyboard(out)
        picture(out, "4-control")
    check("closing the app ends the session", close_app(app_id))
    share = open_link(link)
    picture(out, "5-cold-start")
    check("a link also works when the app was closed", share > 0.1, f"{share:.0%} of the screen")
    close_app(app_id)


def use(args: argparse.Namespace, out: Path, work: Path) -> None:
    good = (HERE / "test.txt").read_text(encoding="utf-8").strip()
    data = bytearray(base64.b64decode(good))
    data[-3] ^= 1
    forged = base64.b64encode(bytes(data)).decode()
    ours = package(args.apk, good, "ours", args.build_tools, work)
    bad = package(args.apk, forged, "forged", args.build_tools, work)

    badging = run(args.build_tools / "aapt2", "dump", "badging", ours)
    check("application ID", f"package: name='{APP_ID}'" in badging)
    check("app name", "application-label:'Trajis Desk'" in badging)
    icons = set(re.findall(r"application-icon-\d+:'([^']+)'", badging))
    check("launcher icon", icons, sorted(icons))

    # A config with a broken signature must not count.
    adb("install", "-g", bad)
    start_app()
    title = wait_for(lambda: next((t for t, _ in nodes() if t in ("RustDesk", "TrajisDesk")), None), 90)
    picture(out, "0-forged-config")
    check("a forged config is ignored", title == "RustDesk", title)
    adb("uninstall", APP_ID)

    adb("install", "-g", args.official)
    adb("install", "-g", ours)
    installed = adb("shell", "pm", "list", "packages")
    check("installs next to RustDesk", all(f"package:{p}" in installed for p in (APP_ID, OFFICIAL_ID)))
    check("trajisdesk:// opens our app", handler("trajisdesk").startswith(APP_ID + "/"), handler("trajisdesk"))
    check("rustdesk:// stays with RustDesk", handler("rustdesk").startswith(OFFICIAL_ID + "/"), handler("rustdesk"))

    start_app()
    check("the signed config is used", wait_for(lambda: find("TrajisDesk"), 90))
    picture(out, "1-start")
    texts = [t for t, _ in nodes()]
    check("has no page to share its own screen", texts and not any("Share screen" in t for t in texts), texts)

    def settings_page():
        """A single tap right after the start can get lost, so tap until the tab is selected."""
        if any(e.get("selected") == "true" and e.get("content-desc", "").startswith("Settings") for e in elements()):
            return True
        tab = find("Settings\nTab")
        if tab:
            tap(tab)
        return False

    if check("settings page", wait_for(settings_page, 60)):
        notice = None
        for _ in range(16):
            notice = find("Source code (AGPL-3.0)")
            if notice:
                break
            # Shortly after the start the app can go back to its first tab by itself.
            if settings_page():
                adb("shell", "input", "swipe", 500, 1600, 500, 600, 300)
        picture(out, "2-settings")
        check("modification notice and link", notice and "Modified version of RustDesk" in " ".join(t for t, _ in nodes()))
        texts = " ".join(t for t, _ in nodes())
        check("version is shown", re.search(r"Version: \d+\.\d+\.\d+", texts))

    password = secrets.token_hex(6)
    start_peer(password, out / "peer.log")
    if not check("computer to control is ready", wait_for(listening, 40)):
        return
    adb("reverse", f"tcp:{PORT}", f"tcp:{PORT}")
    control(APP_ID, f"trajisdesk://connect/127.0.0.1:{PORT}?password={password}", out)

    crashes = adb("logcat", "-d", "-b", "crash", ok=False)
    check("no crash of our app", APP_ID not in crashes, crashes[-500:] if APP_ID in crashes else "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--official", type=Path, required=True)
    parser.add_argument("--build-tools", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    work = args.out / "work"
    work.mkdir(parents=True)
    try:
        use(args, args.out, work)
    except Exception as exc:  # the evidence below matters more than a clean traceback
        check("test ran to the end", False, repr(exc))
        picture(args.out, "failure")
    (args.out / "logcat.txt").write_text(adb("logcat", "-d", ok=False), encoding="utf-8")
    summary = [{"ok": ok, "name": name, "detail": detail} for ok, name, detail in results]
    (args.out / "results.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    failed = [name for ok, name, _ in results if not ok]
    print(f"{len(results) - len(failed)} of {len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
