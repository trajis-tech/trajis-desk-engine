"""Get help with the program for a single support session, on a clean Windows machine.

Only for throwaway machines such as a CI runner: it adds a user and moves the mouse. The
person who needs help is that user, who has no administrator rights. The helper is a client
that runs as the current user. Everything talks to servers on this machine.

  python assist.py --engine <build folder> --template <template> --server <hbbs folder> --out <folder>

test-assist.txt is a config signed for the public key in engine.toml. It only names 127.0.0.1.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

from lab import check, connected_peer, finish, requests, seen, start_api, start_id_server, wait_for  # noqa: E402
from smoke import API_A, API_B, portable, powershell, screenshot, with_our_icons  # noqa: E402

APP = "TrajisAssist"
USER = "helped"
KIT = HERE.parent.parent
DOWNLOADS = Path(os.environ["PUBLIC"]) / "Downloads"
SERVER_IN_LOG = re.compile(r"(?:start rendezvous mediator of|start udp:|register_pk of) ([\d.]+)")

user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)


class StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR), ("numbers", wintypes.DWORD * 8), ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p), ("handles", wintypes.HANDLE * 3),
    ]  # fmt: skip


class ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]  # fmt: skip


def open_as(user: str, password: str, program: Path) -> None:
    """Open a file on this desktop as another user, with that user's profile."""
    info, process = StartupInfo(), ProcessInformation()
    info.cb = ctypes.sizeof(info)
    command = ctypes.create_unicode_buffer(f'"{program}"')
    if not advapi32.CreateProcessWithLogonW(
        user, ".", password, 1, None, command, 0, None, str(program.parent), ctypes.byref(info), ctypes.byref(process)
    ):
        raise ctypes.WinError(ctypes.get_last_error())


def processes(name: str = APP) -> list[str]:
    listed = powershell(f"Get-CimInstance Win32_Process -Filter \"Name='{name}.exe'\" | ForEach-Object {{ $_.CommandLine }}")
    return listed.splitlines()


def window() -> int | None:
    """The visible window of the program."""
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(handle, _parameter):
        title = ctypes.create_unicode_buffer(200)
        user32.GetWindowTextW(handle, title, 200)
        if user32.IsWindowVisible(handle) and title.value == APP:
            found.append(handle)
        return True

    user32.EnumWindows(look, 0)
    return found[0] if found else None


def rectangle(handle: int) -> wintypes.RECT:
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(handle), ctypes.byref(rect))
    return rect


def click(x: int, y: int, times: int = 1) -> None:
    user32.SetCursorPos(x, y)
    time.sleep(0.05)
    for _ in range(times):
        user32.mouse_event(2, 0, 0, 0, 0)
        user32.mouse_event(4, 0, 0, 0, 0)
        time.sleep(0.05)


def copy() -> str:
    for key, flags in ((0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2)):  # Ctrl+C
        user32.keybd_event(key, 0, flags, 0)
    time.sleep(0.3)
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [ctypes.c_void_p], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.GetClipboardData.restype = ctypes.c_void_p
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(13)
        text = ctypes.wstring_at(kernel32.GlobalLock(handle)) if handle else ""
        if handle:
            kernel32.GlobalUnlock(handle)
        user32.EmptyClipboard()
        return text.strip()
    finally:
        user32.CloseClipboard()


def shown_texts(handle: int) -> list[str]:
    """What a person can copy from the window: a double click down the left side, line by line."""
    rect, found = rectangle(handle), []
    user32.SetForegroundWindow(wintypes.HWND(handle))
    copy()
    for y in range(rect.top + 50, rect.bottom - 70, 12):
        click(rect.left + 48, y, times=2)
        text = copy()
        if text and text not in found:
            found.append(text)
        time.sleep(0.5)  # or the next click would count as a third one
    return found


def one_time_password(texts: list[str]) -> str | None:
    return next((t for t in texts if re.fullmatch(r"[a-z0-9]{6,10}", t) and not t.isdigit()), None)


def files_in(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


def run(engine: Path, template: Path, server: Path, out: Path) -> None:
    work = out / "work"
    work.mkdir(parents=True)
    start_api(API_A, API_B)
    hbbs = work / "hbbs"
    server_key = start_id_server(server, hbbs, out / "hbbs.log", dict(os.environ), ".exe")
    check("official ID server started", server_key)

    # The file that people download
    program = DOWNLOADS / f"{APP}.exe"
    made = subprocess.run(
        [sys.executable, KIT / "assist_package.py", "--template", template, "--engine", with_our_icons(engine, work / "client"), "--upstream-version", "1.5.5",
         "--config", HERE / "test-assist.txt", "--out", program],
        capture_output=True, text=True,
    )  # fmt: skip
    if not check("a single file is made", made.returncode == 0, made.stdout + made.stderr):
        raise RuntimeError("nothing to test")
    size = program.stat().st_size / 2**20
    check("it is small enough to send around", size < 60, f"{size:.0f} MB")
    details = powershell(f"(Get-Item '{program}').VersionInfo | Select-Object FileDescription,CompanyName,LegalCopyright | Format-List")
    check("it shows our name and upstream's copyright", "Trajis Assist" in details and "Purslane" in details, details)

    # The person who needs help opens it
    password = secrets.token_urlsafe(16) + "aA1!"
    subprocess.run(["net", "user", USER, password, "/add", "/y"], check=True, capture_output=True)
    profile = Path(os.environ["SystemDrive"] + "\\Users") / USER
    began = time.monotonic()
    open_as(USER, password, program)
    handle = wait_for(window, 60)
    if not check("opens a window for an ordinary user", handle, f"after {time.monotonic() - began:.1f} s"):
        raise RuntimeError("nothing to test")

    def registered():
        with sqlite3.connect(f"file:{(hbbs / 'db_v2.sqlite3').as_posix()}?mode=ro", uri=True) as db:
            found = db.execute("select id from peer").fetchone()
        return found and found[0]

    device_id = wait_for(registered, 60)
    check("gets an ID", device_id, f"{device_id} after {time.monotonic() - began:.1f} s")
    time.sleep(3)
    screenshot(out / "window.png")
    texts = shown_texts(handle)
    code = one_time_password(texts)
    check("shows the ID", any(t.replace(" ", "") == device_id for t in texts), texts)
    check("shows a one-time password", code, texts)

    # The helper connects with what they are told. The key in the config cannot be the one of a new server.
    helper = portable(engine, work / "helper", HERE / "test-a.txt")
    session = subprocess.Popen(
        [helper, "--connect", f"{device_id}@127.0.0.1?key={server_key}", "--password", code or ""], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    opened = wait_for(lambda: seen("/api/audit/conn", action="new"), 60)
    check("a helper can connect", opened, opened and opened["body"])
    login = wait_for(connected_peer, 60)
    check("the password is accepted", login, login and login["body"])
    time.sleep(6)
    screenshot(out / "session.png")

    # Closing the window ends everything
    if check("the window stays open during the session", user32.IsWindowVisible(wintypes.HWND(handle))):
        # The helper's window is on the same screen here and covers it.
        user32.SetWindowPos(wintypes.HWND(handle), wintypes.HWND(-1), 0, 0, 0, 0, 3)
        time.sleep(1)
        screenshot(out / "session-helped.png")
        rect = rectangle(handle)
        click(rect.right - 22, rect.top + 14)
    gone = wait_for(lambda: not processes(), 30)
    time.sleep(2)
    screenshot(out / "closed.png")
    check("closing the window ends the program and the session", gone, processes())
    session.kill()

    # Nothing is left that would let somebody in later
    installed = powershell(
        f"@(Get-Service {APP} -ErrorAction SilentlyContinue).Count + @(Get-ItemProperty"
        " HKLM:/SOFTWARE/Microsoft/Windows/CurrentVersion/Uninstall/* | Where-Object PSChildName -eq " + APP + ").Count"
    )
    check("installs nothing", installed == "0" and not (Path(os.environ["ProgramFiles"]) / APP).exists(), installed)
    unpacked = profile / "AppData/Local" / APP.lower()
    left = files_in(unpacked) + files_in(profile / f"AppData/Roaming/{APP}")
    print(f"left behind: {len(left)} files, {sum(p.stat().st_size for p in left) / 2**20:.0f} MB", flush=True)
    own = unpacked / f"{APP}.exe"
    check("cannot be installed later", _said(own, "--silent-install") == "" and not powershell(f"(Get-Service {APP} -ErrorAction SilentlyContinue).Name"))
    check("cannot get a lasting password", "Done" not in _said(own, "--password", "a-lasting-password"), _said(own, "--password", "x"))

    # The next time there is another password
    open_as(USER, password, program)
    handle = wait_for(window, 60)
    time.sleep(5)
    again = one_time_password(shown_texts(handle)) if handle else None
    check("has a new password next time", again and again != code, f"{code} {again}")
    _stop()

    # Upstream takes the servers from the name of the file, even when the config locks them. The name
    # is not part of a signature, so anybody could pass on our program with a server of their own.
    other = {"host": "127.0.0.9", "key": server_key, "api": f"http://127.0.0.1:{API_B}"}
    coded = base64.urlsafe_b64encode(json.dumps(other).encode()).decode().rstrip("=")[::-1]
    for what, name, original in (
        ("a server in the name", f"{APP}-host=127.0.0.9,.exe", program),
        ("servers in code in the name", f"{APP}-licensed-{coded}.exe", program),
        ("a server in the name of the unpacked program", f"{APP}-host=127.0.0.9,.exe", own),
    ):
        renamed = original.with_name(name)
        shutil.copyfile(original, renamed)
        before, began = set(_log(profile)), time.monotonic()
        open_as(USER, password, renamed)
        wait_for(lambda: seen("/api/heartbeat", since=began), 60)
        time.sleep(3)
        used = {m[1] for line in _log(profile) if line not in before for m in SERVER_IN_LOG.finditer(line)}
        ports = {r["port"] for r in requests if r["time"] >= began}
        check(f"ignores {what}", used == {"127.0.0.1"} and ports == {API_A}, f"ID server {used}, API port {ports}")
        _stop()


def _log(profile: Path) -> list[str]:
    files = files_in(profile / f"AppData/Roaming/{APP}/log")
    return [line for p in files for line in p.read_text(encoding="utf-8", errors="replace").splitlines()]


def _said(program: Path, *args: str) -> str:
    return subprocess.run([program, *args], capture_output=True, text=True, errors="replace", timeout=60).stdout.strip()


def _stop() -> None:
    powershell(f"Get-Process {APP}* -ErrorAction SilentlyContinue | Stop-Process -Force")
    wait_for(lambda: not powershell(f"(Get-Process {APP}* -ErrorAction SilentlyContinue).Id"), 20)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("engine", "template", "server", "out"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    if not ctypes.windll.shell32.IsUserAnAdmin() or os.environ.get("GITHUB_ACTIONS") != "true":
        sys.exit("Only for a machine that can be thrown away: it adds a user and moves the mouse.")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    try:
        run(args.engine.resolve(), args.template.resolve(), args.server.resolve(), out)
    except Exception as exc:  # keep the evidence of what worked so far
        check("finished", False, repr(exc))
        screenshot(out / "failure.png")
    finally:
        logs = Path(os.environ["SystemDrive"] + "\\Users") / USER / f"AppData/Roaming/{APP}/log"
        if logs.is_dir():
            shutil.copytree(logs, out / "logs", dirs_exist_ok=True)
    return finish(out)


if __name__ == "__main__":
    raise SystemExit(main())
