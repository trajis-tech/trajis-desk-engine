"""What linux_package.py and mac_package.py share."""

from __future__ import annotations

import base64
import json
import subprocess
from pathlib import Path

from apk_config import check_config
from patch_engine import EngineConfig

ICON_SIZE = 256


class PackageError(RuntimeError):
    pass


def run(*command: object) -> str:
    result = subprocess.run([str(c) for c in command], capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise PackageError(f"{command[0]} failed: {(result.stderr or result.stdout).strip()[-2000:]}")
    return result.stdout


def write(path: Path, content: str | bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    path.chmod(mode)


def check_icon(data: bytes) -> bytes:
    size = (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
    if data[:8] != b"\x89PNG\r\n\x1a\n" or size != (ICON_SIZE, ICON_SIZE):
        raise PackageError(f"the icon must be a PNG of {ICON_SIZE}x{ICON_SIZE}")
    return data


def read_config(text: str, cfg: EngineConfig) -> tuple[str, str]:
    """The signed config, and the name that the program will take from it."""
    text = check_config(text)
    name = json.loads(base64.b64decode(text)[64:]).get("app-name", "")
    if name.lower() != cfg.url_scheme:
        raise PackageError(f"the config is for {name!r}, but the package is for {cfg.url_scheme!r}")
    return text, name


def notice(cfg: EngineConfig, upstream_version: str) -> str:
    return (
        f"{cfg.product_name} is a modified version of RustDesk {upstream_version}, changed by {cfg.publisher}.\n"
        "It is not an official RustDesk release and is not endorsed by Purslane Tech Pte. Ltd.\n\n"
        "License: GNU Affero General Public License, version 3\n"
        f"Source code, list of changes and license: {source_url(cfg, upstream_version)}\n"
    )


def source_url(cfg: EngineConfig, upstream_version: str) -> str:
    return f"{cfg.public_repo}/tree/{cfg.tag(upstream_version)}"
