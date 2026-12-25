#!/usr/bin/env python3
"""Make the program for a single support session: one file, and nothing is installed.

The build makes a template, which is RustDesk's own program for a client in a single file
(libs/portable) without any content. This script puts the compiled client and a signed config
into it, and replaces RustDesk's icon and file details with ours:

  python assist_package.py --template rustdesk-template-x86_64.exe --engine DIR \
      --upstream-version 1.5.5 --config custom.txt --out TrajisAssist.exe

Nothing is compiled again. When somebody opens the file, it unpacks itself into
%LOCALAPPDATA%\\trajisassist and starts the client there. The config decides what the client can
do: it has to allow incoming connections only, and no installation.

It runs on Windows, works offline and takes no secrets. Sign the result before giving it away.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import shutil
import struct
import sys
from pathlib import Path

import brotli

from apk_config import ApkError, check_config
from package_common import PackageError
from patch_engine import KIT_DIR, EngineConfig, PatchError, load_config

# Names in the format of libs/portable/generate.py, and the resource that the template reads.
MARK = b"rustdesk"
RESOURCE = "RDPKG"
STOCK_PROGRAM = "rustdesk.exe"

RT_ICON, RT_RCDATA, RT_GROUP_ICON, RT_VERSION = 3, 10, 14, 16
ENGLISH_US = 0x0409
UNICODE = 1200


def read_config(text: str, cfg: EngineConfig) -> str:
    text = check_config(text)
    settings = json.loads(base64.b64decode(text)[64:])
    wanted = {"app-name": cfg.assist_name, "conn-type": "incoming", "disable-installation": "Y"}
    wrong = {key: settings.get(key) for key, value in wanted.items() if settings.get(key) != value}
    if wrong:
        raise PackageError(f"the config is not for a support session, it has {wrong}")
    return text


def pack(path: str, content: bytes, quality: int) -> bytes:
    """One file the way the template reads it."""
    name, packed = f"./{path}".encode(), brotli.compress(content, quality=quality)
    digest = hashlib.md5(content).hexdigest().encode()
    return struct.pack(">I", len(name)) + name + struct.pack(">I", len(packed)) + packed + digest


def pack_engine(folder: Path, cfg: EngineConfig, program: str = STOCK_PROGRAM, quality: int = 11) -> bytes:
    """The client without a config. It takes a minute, and the result fits every customer."""
    if not (folder / program).is_file():
        raise PackageError(f"{folder} has no {program}")
    parts = []
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        name = path.relative_to(folder).as_posix()
        if name == "custom.txt":
            continue
        # The client finds its own windows by this name, so it has to be the one in the config.
        parts.append(pack(f"{cfg.assist_name}.exe" if name == program else name, path.read_bytes(), quality))
    return b"".join(parts)


def payload(engine: bytes, config: str, cfg: EngineConfig) -> bytes:
    return MARK + engine + pack("custom.txt", config.encode(), 11) + MARK + f"./{cfg.assist_name}.exe".encode()


def _block(key: str, value: bytes = b"", children: bytes = b"", text: bool = False) -> bytes:
    """A node of a version resource. Everything in it starts at a multiple of four bytes."""

    def padded(data: bytes) -> bytes:
        return data + bytes(-len(data) % 4)

    head = padded(bytes(6) + key.encode("utf-16-le") + b"\0\0")
    body = head + (padded(value) if children else value) + children
    return struct.pack("<HHH", len(body), len(value) // 2 if text else len(value), text) + body[6:]


def version_resource(numbers: tuple[int, int, int, int], strings: dict[str, str]) -> bytes:
    high, low = numbers[0] << 16 | numbers[1], numbers[2] << 16 | numbers[3]
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, high, low, high, low, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    table = b""
    for key, value in strings.items():
        entry = _block(key, f"{value}\0".encode("utf-16-le"), text=True)
        table += entry + bytes(-len(entry) % 4)
    names = _block("StringFileInfo", children=_block(f"{ENGLISH_US:04x}{UNICODE:04x}", children=table))
    names += bytes(-len(names) % 4)
    languages = _block("VarFileInfo", children=_block("Translation", struct.pack("<HH", ENGLISH_US, UNICODE)))
    return _block("VS_VERSION_INFO", fixed, names + languages)


def icon_resources(ico: bytes) -> tuple[bytes, list[bytes]]:
    """The list of the images, and the images. Their numbers start at 1."""
    reserved, kind, count = struct.unpack_from("<HHH", ico)
    if (reserved, kind) != (0, 1) or not count:
        raise PackageError("the icon must be an .ico file")
    group, images = ico[:6], []
    for number in range(count):
        entry = ico[6 + 16 * number : 22 + 16 * number]
        size, start = struct.unpack("<II", entry[8:])
        images.append(ico[start : start + size])
        group += entry[:12] + struct.pack("<H", number + 1)
    return group, images


class _Windows:
    """The few functions of Windows that read and write what is embedded in a program."""

    def __init__(self) -> None:
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        p, w, d = ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32
        k.LoadLibraryExW.argtypes, k.LoadLibraryExW.restype = [w, p, d], p
        k.FreeLibrary.argtypes = [p]
        k.FindResourceExW.argtypes, k.FindResourceExW.restype = [p, p, p, ctypes.c_uint16], p
        k.SizeofResource.argtypes, k.SizeofResource.restype = [p, p], d
        k.LoadResource.argtypes, k.LoadResource.restype = [p, p], p
        k.LockResource.argtypes, k.LockResource.restype = [p], p
        k.BeginUpdateResourceW.argtypes, k.BeginUpdateResourceW.restype = [w, ctypes.c_int], p
        k.UpdateResourceW.argtypes = [p, p, p, ctypes.c_uint16, p, d]
        k.EndUpdateResourceW.argtypes = [p, ctypes.c_int]
        self.on_name = ctypes.WINFUNCTYPE(ctypes.c_int, p, p, p, p)
        self.on_language = ctypes.WINFUNCTYPE(ctypes.c_int, p, p, p, ctypes.c_uint16, p)
        k.EnumResourceNamesW.argtypes = [p, p, self.on_name, p]
        k.EnumResourceLanguagesW.argtypes = [p, p, p, self.on_language, p]

    @staticmethod
    def _name(value: int | str) -> ctypes.c_void_p:
        """Windows takes a small number or a text in the same place."""
        return ctypes.c_void_p(value) if isinstance(value, int) else ctypes.cast(ctypes.c_wchar_p(value), ctypes.c_void_p)

    def _check(self, result):
        if not result:
            raise PackageError(str(ctypes.WinError(ctypes.get_last_error())))
        return result

    def read(self, program: Path, kinds: tuple[int, ...]) -> dict[tuple[int, int | str, int], bytes]:
        """Everything of these kinds: (kind, name, language) -> content."""
        module = self._check(self.k.LoadLibraryExW(str(program), None, 0x22))  # as data, never run
        found = {}
        try:
            for kind in kinds:
                names: list[int | str] = []

                def add_name(_module, _kind, name, _parameter, names=names):
                    names.append(name or 0 if (name or 0) < 0x10000 else ctypes.wstring_at(name))
                    return 1

                self.k.EnumResourceNamesW(module, kind, self.on_name(add_name), None)
                for name in names:
                    languages: list[int] = []

                    def add_language(_module, _kind, _name, language, _parameter, languages=languages):
                        languages.append(language)
                        return 1

                    self.k.EnumResourceLanguagesW(module, kind, self._name(name), self.on_language(add_language), None)
                    for language in languages:
                        info = self._check(self.k.FindResourceExW(module, kind, self._name(name), language))
                        data = self.k.LockResource(self._check(self.k.LoadResource(module, info)))
                        found[kind, name, language] = ctypes.string_at(data, self.k.SizeofResource(module, info))
        finally:
            self.k.FreeLibrary(module)
        return found

    def write(self, program: Path, changes: dict[tuple[int, int | str, int], bytes | None]) -> None:
        """None takes something out."""
        handle = self._check(self.k.BeginUpdateResourceW(str(program), 0))
        try:
            for (kind, name, language), data in changes.items():
                self._check(self.k.UpdateResourceW(handle, kind, self._name(name), language, data, len(data or b"")))
        except PackageError:
            self.k.EndUpdateResourceW(handle, 1)
            raise
        self._check(self.k.EndUpdateResourceW(handle, 0))


def _copyright(version: bytes) -> str:
    """Upstream's copyright line stays the way it is."""
    key = "LegalCopyright\0".encode("utf-16-le")
    start = version.find(key)
    if start < 0:
        raise PackageError("the template has no copyright line")
    text = version[start + len(key) :].decode("utf-16-le", errors="ignore").lstrip("\0")
    return text.partition("\0")[0]


def package(template: Path, content: bytes, icon: bytes, version: str, cfg: EngineConfig, out: Path) -> None:
    windows = _Windows()
    old = windows.read(template, (RT_ICON, RT_GROUP_ICON, RT_VERSION, RT_RCDATA))
    versions = [data for (kind, _, _), data in old.items() if kind == RT_VERSION]
    if len(versions) != 1:
        raise PackageError(f"{template.name} is not a template: {len(versions)} version resources")
    if any(kind == RT_RCDATA for kind, _, _ in old):
        raise PackageError(f"{template.name} already has content")
    numbers = (*map(int, version.split(".")), cfg.revision)
    details = {
        "CompanyName": cfg.publisher,
        "FileDescription": cfg.assist_description,
        "FileVersion": cfg.tag(version),
        "InternalName": cfg.assist_name,
        "LegalCopyright": _copyright(versions[0]),
        "OriginalFilename": f"{cfg.assist_name}.exe",
        "ProductName": cfg.product_name,
        "ProductVersion": cfg.tag(version),
        "Comments": f"Source code: {cfg.public_repo}/tree/{cfg.tag(version)}",
    }
    group, images = icon_resources(icon)
    new = {(RT_ICON, number, ENGLISH_US): image for number, image in enumerate(images, 1)}
    new[RT_GROUP_ICON, 1, ENGLISH_US] = group
    new[RT_VERSION, 1, ENGLISH_US] = version_resource(numbers, details)
    new[RT_RCDATA, RESOURCE, ENGLISH_US] = content
    # "x": never write over another package.
    with template.open("rb") as source, out.open("xb") as target:
        shutil.copyfileobj(source, target)
    windows.write(out, dict.fromkeys(old) | new)
    if windows.read(out, (RT_ICON, RT_GROUP_ICON, RT_VERSION, RT_RCDATA)) != new:
        raise PackageError(f"{out.name} does not hold what was put into it")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--template", type=Path, required=True, help="from the public build")
    parser.add_argument("--engine", type=Path, required=True, help="folder with the client from the same build")
    parser.add_argument("--upstream-version", required=True)
    parser.add_argument("--config", type=Path, required=True, help="signed client config")
    parser.add_argument("--icon", type=Path, default=KIT_DIR / "assets/app.ico")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--quality", type=int, default=11, help="of the compression, 0 to 11; low is fast and large")
    parser.add_argument("--settings", type=Path, default=KIT_DIR / "engine.toml")
    args = parser.parse_args()
    try:
        cfg = load_config(args.settings)
        config = read_config(args.config.read_text(encoding="utf-8"), cfg)
        content = payload(pack_engine(args.engine, cfg, quality=args.quality), config, cfg)
        package(args.template, content, args.icon.read_bytes(), args.upstream_version, cfg, args.out)
    except (ApkError, PackageError, PatchError, OSError, ValueError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {args.out}: sign it before giving it away")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
