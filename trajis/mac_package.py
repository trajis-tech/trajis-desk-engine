#!/usr/bin/env python3
"""Make the Trajis Desk disk image for macOS from the one that the build made.

The compiled app uses upstream's names. This script takes the app out of the image,
gives it our names, adds a signed client config, signs it and writes a new image:

  python3 mac_package.py --dmg rustdesk-1.5.5-aarch64.dmg --config custom.txt \
      --icon icon.png --tree ENGINE_SOURCE --out DIR [--identity "Developer ID Application: ..."]

Nothing is compiled again. The config is part of the signed app, so it cannot be changed
afterwards. Without --identity the app gets a signature that only works for tests.
It runs on macOS only and takes no secrets: codesign reads the key from the keychain.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from apk_config import ApkError
from package_common import PackageError, check_icon, notice, read_config, run, write
from patch_engine import KIT_DIR, EngineConfig, PatchError, load_config

DMG = re.compile(r"rustdesk-(\d+\.\d+\.\d+)-(x86_64|aarch64)\.dmg")
APP_ICON = "Contents/Frameworks/App.framework/Resources/flutter_assets/assets/icon.png"


def icns(png: bytes) -> bytes:
    """An icon file for macOS that holds one PNG of 256x256."""
    entry = b"ic08" + (len(png) + 8).to_bytes(4, "big") + png
    return b"icns" + (len(entry) + 8).to_bytes(4, "big") + entry


def rename_app(app: Path, cfg: EngineConfig, config: str, name: str, icon: bytes) -> None:
    """Change the unpacked app in place. The app starts as RustDesk.app and is ours afterwards."""
    contents = app / "Contents"
    if (contents / "Resources/custom.txt").exists():
        raise PackageError("the app already has a config")
    with (contents / "Info.plist").open("rb") as f:
        info = plistlib.load(f)
    links = info.get("CFBundleURLTypes", [])
    if info["CFBundleExecutable"] != "RustDesk" or [t["CFBundleURLSchemes"] for t in links] != [["rustdesk"]]:
        raise PackageError("the Info.plist of this version looks different")

    # The program starts itself and its service by these names, which it takes from the config.
    (contents / "MacOS/RustDesk").rename(contents / "MacOS" / name)
    info["CFBundleExecutable"] = info["CFBundleName"] = name
    info["CFBundleDisplayName"] = cfg.product_name
    info["CFBundleIdentifier"] = links[0]["CFBundleURLName"] = cfg.macos_bundle_id
    links[0]["CFBundleURLSchemes"] = [cfg.url_scheme]
    # This would take the icon from the compiled asset catalog instead of the icon file.
    info.pop("CFBundleIconName", None)
    with (contents / "Info.plist").open("wb") as f:
        plistlib.dump(info, f)

    write(contents / "Resources" / info["CFBundleIconFile"], icns(icon))
    if (app / APP_ICON).exists():
        write(app / APP_ICON, icon)
    write(contents / "Resources/custom.txt", config)
    write(contents / "Resources/NOTICE.txt", notice(cfg, info["CFBundleShortVersionString"]))


@contextmanager
def opened(dmg: Path, folder: Path):
    run("hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", folder, dmg)
    try:
        yield folder
    finally:
        run("hdiutil", "detach", "-force", folder)


def sign(app: Path, tree: Path, identity: str | None) -> None:
    entitlements = tree / "flutter/macos/Runner/Release.entitlements"
    if identity:
        # Upstream's own script, so that the order and options stay in step with the app.
        run("bash", tree / ".github/scripts/sign-macos-app.sh", app, identity, entitlements)
        return
    # The hardened runtime that upstream's script turns on needs a real identity: without one,
    # macOS does not let the app load its own frameworks.
    run("codesign", "--force", "--deep", "--sign", "-", "--entitlements", entitlements, app)
    run("codesign", "--verify", "--deep", "--strict", app)


def package(
    dmg: Path, config: str, icon: bytes, cfg: EngineConfig, tree: Path, out: Path, identity: str | None = None
) -> Path:
    match = DMG.fullmatch(dmg.name)
    if not match:
        raise PackageError(f"{dmg.name}: expected rustdesk-<version>-<arch>.dmg")
    version, arch = match.groups()
    config, name = read_config(config, cfg)
    check_icon(icon)
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"trajis-desk-{cfg.tag(version)}-{arch}.dmg"
    if target.exists():
        raise PackageError(f"{target} already exists")
    with tempfile.TemporaryDirectory(prefix="trajis-") as folder:
        work = Path(folder)
        image, content = work / "image", work / "content"
        image.mkdir()
        content.mkdir()
        app = content / f"{name}.app"
        with opened(dmg, image):
            shutil.copytree(image / "RustDesk.app", app, symlinks=True)
        rename_app(app, cfg, config, name, icon)
        sign(app, tree, identity)
        os.symlink("/Applications", content / "Applications")
        run("hdiutil", "create", "-volname", cfg.product_name, "-srcfolder", content, "-format", "UDZO", target)
    if identity:
        run("codesign", "--force", "--timestamp", "--sign", identity, target)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dmg", type=Path, required=True, help="image from the public build")
    parser.add_argument("--config", type=Path, required=True, help="signed client config")
    parser.add_argument("--icon", type=Path, required=True, help="PNG, 256x256")
    parser.add_argument("--tree", type=Path, required=True, help="engine source of the same version")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--identity", help="name of the signing certificate in the keychain")
    parser.add_argument("--settings", type=Path, default=KIT_DIR / "engine.toml")
    args = parser.parse_args()
    try:
        made = package(
            args.dmg, args.config.read_text(encoding="utf-8"), args.icon.read_bytes(), load_config(args.settings),
            args.tree, args.out, args.identity,
        )  # fmt: skip
    except (PackageError, ApkError, PatchError, KeyError, ValueError, OSError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {made}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
