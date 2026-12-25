#!/usr/bin/env python3
"""Turn a pristine RustDesk release tree into the Trajis Desk engine.

This script is published together with the engine. It makes five changes and
nothing else:

  1. the public key that verifies the signed client config (custom.txt)
  2. the Windows executable icon and file description
  3. a modification notice and a source link on the About pages
  4. Android: read custom.txt from the APK, which upstream has no way to do,
     and an application ID, name, link scheme and icon of its own
  5. Windows: the servers no longer come from the name of the file, which anyone
     can change without breaking the signature of the program

It works offline, uses only the standard library, reads no environment
variables and accepts no secrets. Server addresses, policies and the product
name live in the signed config, not here.

Every edit must match exactly once. If upstream moved something, the script
stops before writing anything.

Usage:
  python patch_engine.py --tree PATH --upstream-version 1.5.5 \
      --upstream-commit SHA --date 2026-12-23
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import re
import shutil
import struct
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

KIT_DIR = Path(__file__).resolve().parent
KIT_DEST = "trajis"
KIT_FILES = (
    "patch_engine.py",
    "make_workflow.py",
    "apk_config.py",
    "assist_package.py",
    "package_common.py",
    "linux_package.py",
    "mac_package.py",
    "engine.toml",
    "README.md",
    "requirements.txt",
)

# Only the icons that are compiled into the programs. The tray, shortcut and
# in-app logos are image files the client loads at run time.
ANDROID_RES = "flutter/android/app/src/main/res"
ICON_TARGETS = {
    "flutter/windows/runner/resources/app_icon.ico": "app.ico",
    **{
        f"{ANDROID_RES}/mipmap-{density}/{name}.png": f"android/{density}/{name}.png"
        for density in ("mdpi", "hdpi", "xhdpi", "xxhdpi", "xxxhdpi")
        for name in ("ic_launcher", "ic_launcher_foreground")
    },
}

# Placeholder for the signed config inside the APK, replaced after compiling (apk_config.py).
# Not empty: Flutter refuses to load an asset without any data.
NEW_FILES = {"flutter/assets/custom.txt": b"\n"}

# Values end up inside Rust, Dart, TOML and RC string literals.
SAFE_TEXT = re.compile(r"[A-Za-z0-9 .,()\-]{1,80}")
SAFE_URL = re.compile(r"https://[A-Za-z0-9./_\-]{1,150}")
SAFE_APPLICATION_ID = re.compile(r"[a-z][a-z0-9]*(\.[a-z][a-z0-9]*){1,5}")
SAFE_SCHEME = re.compile(r"[a-z][a-z0-9]{1,30}")


class PatchError(RuntimeError):
    """The tree does not look the way the script expects."""


@dataclass(frozen=True)
class Edit:
    """One regex replacement that has to match exactly once."""

    path: str
    label: str
    pattern: re.Pattern[str]
    replace: Callable[[re.Match[str]], str]


@dataclass(frozen=True)
class EngineConfig:
    publisher: str
    product_name: str
    file_description: str
    assist_name: str
    assist_description: str
    public_repo: str
    config_public_key: str
    android_application_id: str
    macos_bundle_id: str
    url_scheme: str
    revision: int

    def tag(self, upstream_version: str) -> str:
        return f"{upstream_version}-trajis.{self.revision}"


def load_config(path: Path) -> EngineConfig:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))["engine"]
    cfg = EngineConfig(
        publisher=raw["publisher"],
        product_name=raw["product_name"],
        file_description=raw["file_description"],
        assist_name=raw["assist_name"],
        assist_description=raw["assist_description"],
        public_repo=raw["public_repo"].rstrip("/"),
        config_public_key=raw["config_public_key"],
        android_application_id=raw["android_application_id"],
        macos_bundle_id=raw["macos_bundle_id"],
        url_scheme=raw["url_scheme"],
        revision=int(raw["revision"]),
    )
    for name in ("publisher", "product_name", "file_description", "assist_description"):
        if not SAFE_TEXT.fullmatch(getattr(cfg, name)):
            raise PatchError(f"engine.{name} contains unsupported characters")
    if not SAFE_URL.fullmatch(cfg.public_repo):
        raise PatchError("engine.public_repo must be a plain https URL")
    for name in ("android_application_id", "macos_bundle_id"):
        if not SAFE_APPLICATION_ID.fullmatch(getattr(cfg, name)):
            raise PatchError(f"engine.{name} must look like com.example.app")
    if not SAFE_SCHEME.fullmatch(cfg.url_scheme):
        raise PatchError("engine.url_scheme must be lower-case letters and digits")
    # With the same name, it would use the settings of the installed program.
    if not SAFE_SCHEME.fullmatch(cfg.assist_name.lower()) or cfg.assist_name.lower() == cfg.url_scheme:
        raise PatchError("engine.assist_name must be letters and digits, and not the installed program's name")
    try:
        key = base64.b64decode(cfg.config_public_key, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise PatchError("engine.config_public_key is not valid base64") from exc
    if len(key) != 32:
        raise PatchError("engine.config_public_key must be a 32-byte Ed25519 key")
    if cfg.revision < 1:
        raise PatchError("engine.revision must be 1 or higher")
    return cfg


def _swap(value: str) -> Callable[[re.Match[str]], str]:
    return lambda m: m.group(1) + value + m.group(2)


def build_edits(cfg: EngineConfig, upstream_version: str, date: str) -> list[Edit]:
    edits = [
        Edit(
            "src/common.rs",
            "config verification key",
            # Scoped to the function body: the same literal is used elsewhere as sample text.
            re.compile(
                r"(pub fn read_custom_client\(config: &str\) \{(?:(?!\n\}).)*?"
                r'const KEY: &str = ")[A-Za-z0-9+/]{43}=(";)',
                re.DOTALL,
            ),
            _swap(cfg.config_public_key),
        )
    ]

    for field, value in (
        ("CompanyName", cfg.publisher),
        ("FileDescription", cfg.file_description),
        ("ProductName", cfg.product_name),
    ):
        edits.append(
            Edit(
                "flutter/windows/runner/Runner.rc",
                f"file info {field}",
                re.compile(rf'(VALUE "{field}", ")[^"\r\n]*(" "\\0")'),
                _swap(value),
            )
        )

    source_url = f"{cfg.public_repo}/tree/{cfg.tag(upstream_version)}"
    notice = (
        f"Modified version of RustDesk {upstream_version} by {cfg.publisher}, {date}. "
        "Not an official RustDesk release."
    )

    def add_notice(m: re.Match[str]) -> str:
        nl, pad = m.group("nl"), m.group("pad")
        lines = [
            "SelectionArea(",
            f"    child: Text('{notice}')",
            "        .marginSymmetric(vertical: 4.0)),",
            "InkWell(",
            "    onTap: () {",
            f"      launchUrlString('{source_url}');",
            "    },",
            "    child: Text(",
            "      'Source code (AGPL-3.0)',",
            "      style: linkStyle,",
            "    ).marginSymmetric(vertical: 4.0)),",
        ]
        block = "".join(nl + pad + line for line in lines)
        return m.group("head") + block + m.group("anchor")

    edits.append(
        Edit(
            "flutter/lib/desktop/pages/desktop_setting_page.dart",
            "About page notice",
            re.compile(
                r"(?P<head>class _AboutState extends State<_About> \{(?:(?!\n\}).)*?"
                r"const linkStyle = (?:(?!\n\}).)*?)"
                r"(?P<anchor>(?P<nl>\r?\n)(?P<pad> +)Container\(\r?\n"
                r" +decoration: const BoxDecoration\(color: Color\(0xFF2c8cff\)\),"
                r"(?:(?!\n\}).)*?Copyright © (?:(?!\n\}).)*?Purslane Tech Pte\. Ltd\.)",
                re.DOTALL,
            ),
            add_notice,
        )
    )
    edits += build_android_edits(cfg, notice, source_url)
    edits += build_file_name_edits()
    return edits


def build_android_edits(cfg: EngineConfig, notice: str, source_url: str) -> list[Edit]:
    manifest = "flutter/android/app/src/main/AndroidManifest.xml"

    def read_config_in_dart(m: re.Match[str]) -> str:
        nl, pad = m.group("nl"), m.group("pad")
        return (
            f"{m.group('head')}isAndroid"
            f"{nl}{pad}    ? (await rootBundle.loadString('assets/custom.txt')).trim()"
            f"{nl}{pad}    : '',"
        )

    def read_config_in_kotlin(m: re.Match[str]) -> str:
        nl, pad = m.group("nl"), m.group("pad")
        lines = (
            'val customConfig = assets.open("flutter_assets/assets/custom.txt")',
            "    .bufferedReader().use { it.readText().trim() }",
            "FFI.startServer(configPath, homePath, customConfig)",
        )
        return "".join(nl + pad + line for line in lines)

    def add_mobile_notice(m: re.Match[str]) -> str:
        nl, pad = m.group("nl"), m.group("pad")
        lines = (
            "SettingsTile(",
            "    title: Text('Source code (AGPL-3.0)'),",
            "    onPressed: (context) => launchUrlString(",
            f"        '{source_url}'),",
            "    value: Padding(",
            "      padding: EdgeInsets.symmetric(vertical: 8),",
            f"      child: Text('{notice}'),",
            "    ),",
            "    leading: Icon(Icons.code)),",
        )
        return "".join(nl + pad + line for line in lines) + m.group(0)

    return [
        Edit(
            "flutter/lib/models/native_model.dart",
            "read the client config from the APK",
            re.compile(
                r"(?P<head>await _ffiBind\.mainInit\(\r?\n +appDir: _dir,"
                r"(?P<nl>\r?\n)(?P<pad> +)customClientConfig: )'',"
            ),
            read_config_in_dart,
        ),
        Edit(
            "flutter/android/app/src/main/kotlin/com/carriez/flutter_hbb/MainService.kt",
            "read the client config from the APK",
            re.compile(
                r'(?P<nl>\r?\n)(?P<pad> +)FFI\.startServer\(configPath, homePath, ""\)(?=\r?\n)'
            ),
            read_config_in_kotlin,
        ),
        Edit(
            "flutter/android/app/build.gradle",
            "application ID",
            re.compile(r'(\n +applicationId ")com\.carriez\.flutter_hbb(")'),
            _swap(cfg.android_application_id),
        ),
        Edit(manifest, "app name", re.compile(r'(android:label=")RustDesk(")'), _swap(cfg.product_name)),
        Edit(
            manifest,
            "input service name",
            re.compile(r'(android:label=")RustDesk Input(")'),
            _swap(f"{cfg.product_name} Input"),
        ),
        Edit(manifest, "link scheme", re.compile(r'(android:scheme=")rustdesk(")'), _swap(cfg.url_scheme)),
        Edit(
            "flutter/lib/mobile/pages/settings_page.dart",
            "About section notice",
            re.compile(
                r"(?P<nl>\r?\n)(?P<pad> +)SettingsTile\(\r?\n"
                r' +title: Text\(translate\("Privacy Statement"\)\),'
            ),
            add_mobile_notice,
        ),
    ]


def build_file_name_edits() -> list[Edit]:
    """Everything that looks for a server, key or API address asks this function first, even
    before the locked settings of the signed config."""
    windows = "src/platform/windows.rs"

    def ignore_name(m: re.Match[str]) -> str:
        lines = (
            "    // Trajis: renaming the signed program must not change its servers. They come from custom.txt.",
            '    bail!("The servers do not come from the file name");',
        )
        return m.group("head") + "".join(m.group("nl") + line for line in lines) + m.group("end")

    return [
        Edit(
            windows,
            "no servers from the file name",
            re.compile(
                r"(?P<head>pub fn get_license_from_exe_name\(\) -> ResultType<CustomServer> \{)"
                r"(?P<nl>\r?\n)(?:(?!\n\}).)*?PORTABLE_APPNAME_RUNTIME_ENV_KEY(?:(?!\n\}).)*?"
                r"\n    get_custom_server_from_string\(&exe\)(?P<end>\r?\n\})",
                re.DOTALL,
            ),
            ignore_name,
        ),
        Edit(
            windows,
            "import that is no longer used",
            re.compile(r"\n    common::PORTABLE_APPNAME_RUNTIME_ENV_KEY,\r?(?=\n)"),
            lambda m: "",
        ),
    ]


def read_text(path: Path) -> str:
    # newline="" keeps the line endings the checkout produced.
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def write_text(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check_ico(path: Path) -> bytes:
    data = path.read_bytes()
    if len(data) < 22:
        raise PatchError(f"{path.name} is not an icon")
    reserved, kind, count = struct.unpack_from("<HHH", data)
    if reserved != 0 or kind != 1 or count < 1:
        raise PatchError(f"{path.name} is not an icon")
    return data


def png_size(data: bytes, name: str) -> tuple[int, int]:
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise PatchError(f"{name} is not a PNG image")
    return struct.unpack(">II", data[16:24])


def load_icon(asset: Path, target: Path) -> bytes:
    if asset.suffix == ".ico":
        return check_ico(asset)
    data = asset.read_bytes()
    wanted = png_size(target.read_bytes(), target.name)
    if png_size(data, asset.name) != wanted:
        raise PatchError(f"{asset.name} for {target.parent.name} must be {wanted[0]}x{wanted[1]}")
    return data


def tree_version(tree: Path) -> str:
    text = read_text(tree / "Cargo.toml")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)
    if not match:
        raise PatchError("Cargo.toml has no version")
    return match.group(1)


def plan_text_edits(tree: Path, edits: list[Edit]) -> tuple[dict[str, str], list[str]]:
    """Apply edits in memory. Raises if any edit does not match exactly once."""
    texts: dict[str, str] = {}
    problems: list[str] = []
    for edit in edits:
        path = tree / edit.path
        if edit.path not in texts:
            if not path.is_file():
                problems.append(f"{edit.path}: file not found ({edit.label})")
                continue
            texts[edit.path] = read_text(path)
        text = texts[edit.path]
        found = len(edit.pattern.findall(text))
        if found != 1:
            problems.append(f"{edit.path}: {edit.label} matched {found} times, expected 1")
            continue
        texts[edit.path] = edit.pattern.sub(edit.replace, text, count=1)
    return texts, problems


def patch_tree(
    tree: Path,
    cfg: EngineConfig,
    upstream_version: str,
    upstream_commit: str,
    date: str,
    kit_dir: Path = KIT_DIR,
) -> dict:
    if not re.fullmatch(r"\d+\.\d+\.\d+", upstream_version):
        raise PatchError("upstream version must look like 1.5.5")
    if not re.fullmatch(r"[0-9a-f]{40}", upstream_commit):
        raise PatchError("upstream commit must be a full SHA-1")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise PatchError("date must look like 2026-12-23")
    if (tree / KIT_DEST).exists():
        raise PatchError(f"{KIT_DEST}/ already exists: start from a pristine tree")
    found_version = tree_version(tree)
    if found_version != upstream_version:
        raise PatchError(f"tree is RustDesk {found_version}, expected {upstream_version}")

    edits = build_edits(cfg, upstream_version, date)
    texts, problems = plan_text_edits(tree, edits)

    icons: dict[str, bytes] = {}
    for target, asset in ICON_TARGETS.items():
        if not (tree / target).is_file():
            problems.append(f"{target}: file not found (icon)")
            continue
        icons[target] = load_icon(kit_dir / "assets" / asset, tree / target)
        if icons[target] == (tree / target).read_bytes():
            problems.append(f"{target}: replacement is identical to the upstream icon")
    problems += [f"{rel}: upstream now has this file" for rel in NEW_FILES if (tree / rel).exists()]
    if problems:
        raise PatchError("nothing was written:\n  - " + "\n  - ".join(problems))

    changes = []
    for rel, text in texts.items():
        path = tree / rel
        before = path.read_bytes()
        write_text(path, text)
        labels = [e.label for e in edits if e.path == rel]
        changes.append(
            {"path": rel, "edits": labels, "before": sha256(before), "after": sha256(path.read_bytes())}
        )
    for rel, data in icons.items():
        path = tree / rel
        before = path.read_bytes()
        path.write_bytes(data)
        changes.append(
            {"path": rel, "edits": ["icon"], "before": sha256(before), "after": sha256(data)}
        )

    for rel, data in NEW_FILES.items():
        (tree / rel).write_bytes(data)

    dest = tree / KIT_DEST
    dest.mkdir()
    for name in KIT_FILES:
        shutil.copyfile(kit_dir / name, dest / name)
    shutil.copytree(kit_dir / "assets", dest / "assets")

    report = {
        "engine_version": cfg.tag(upstream_version),
        "upstream_version": upstream_version,
        "upstream_commit": upstream_commit,
        "modified_on": date,
        "changes": sorted(changes, key=lambda c: c["path"]),
        "added": sorted(NEW_FILES),
    }
    (dest / "PATCH_REPORT.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    (dest / "MODIFICATIONS.md").write_text(
        render_notice(cfg, report), encoding="utf-8", newline="\n"
    )
    return report


def render_notice(cfg: EngineConfig, report: dict) -> str:
    rows = "\n".join(f"- `{c['path']}`: {', '.join(c['edits'])}" for c in report["changes"])
    return (
        f"# Modifications\n\n"
        f"This is a modified version of RustDesk {report['upstream_version']}, changed by "
        f"{cfg.publisher} on {report['modified_on']}. It is not an official RustDesk release "
        f"and is not endorsed by Purslane Tech Pte. Ltd.\n\n"
        f"- Upstream: https://github.com/rustdesk/rustdesk/tree/{report['upstream_commit']}\n"
        f"- License: GNU AGPL v3, see `LICENCE`. Original copyright notices are kept.\n\n"
        f"Changed files:\n\n{rows}\n\n"
        f"Added:\n\n"
        f"- `flutter/assets/custom.txt`: placeholder for the signed client config in the APK\n"
        f"- `{KIT_DEST}/`: the scripts that made the changes\n"
        f"- `.github/workflows/trajis-*.yml`: build workflows generated from upstream's own\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", type=Path, required=True, help="pristine RustDesk checkout")
    parser.add_argument("--upstream-version", required=True)
    parser.add_argument("--upstream-commit", required=True)
    parser.add_argument("--date", required=True, help="modification date, YYYY-MM-DD")
    parser.add_argument("--config", type=Path, default=KIT_DIR / "engine.toml")
    args = parser.parse_args()
    try:
        report = patch_tree(
            args.tree.resolve(),
            load_config(args.config),
            args.upstream_version,
            args.upstream_commit,
            args.date,
        )
    except (PatchError, KeyError, OSError, tomllib.TOMLDecodeError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    print(f"Patched {report['engine_version']} ({len(report['changes'])} files)")
    for change in report["changes"]:
        print(f"  {change['path']}: {', '.join(change['edits'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
