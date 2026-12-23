#!/usr/bin/env python3
"""Turn a pristine RustDesk release tree into the Trajis Desk engine.

This script is published together with the engine. It makes three changes and
nothing else:

  1. the public key that verifies the signed client config (custom.txt)
  2. the Windows executable icon and file description
  3. a modification notice and a source link on the desktop About page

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
    "engine.toml",
    "README.md",
    "requirements.txt",
)

# Only the icon that is compiled into the executable. The tray, shortcut and
# in-app logos are image files the client loads at run time.
ICON_TARGETS = {
    "flutter/windows/runner/resources/app_icon.ico": "app.ico",
}

# Values end up inside Rust, Dart, TOML and RC string literals.
SAFE_TEXT = re.compile(r"[A-Za-z0-9 .,()\-]{1,80}")
SAFE_URL = re.compile(r"https://[A-Za-z0-9./_\-]{1,150}")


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
    public_repo: str
    config_public_key: str
    revision: int

    def tag(self, upstream_version: str) -> str:
        return f"{upstream_version}-trajis.{self.revision}"


def load_config(path: Path) -> EngineConfig:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))["engine"]
    cfg = EngineConfig(
        publisher=raw["publisher"],
        product_name=raw["product_name"],
        file_description=raw["file_description"],
        public_repo=raw["public_repo"].rstrip("/"),
        config_public_key=raw["config_public_key"],
        revision=int(raw["revision"]),
    )
    for name in ("publisher", "product_name", "file_description"):
        if not SAFE_TEXT.fullmatch(getattr(cfg, name)):
            raise PatchError(f"engine.{name} contains unsupported characters")
    if not SAFE_URL.fullmatch(cfg.public_repo):
        raise PatchError("engine.public_repo must be a plain https URL")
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
    return edits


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
        icons[target] = check_ico(kit_dir / "assets" / asset)
        if icons[target] == (tree / target).read_bytes():
            problems.append(f"{target}: replacement is identical to the upstream icon")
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
        f"Added: this `{KIT_DEST}/` directory, which contains the script that made the changes, "
        f"and the Windows build workflow generated from upstream's own workflow.\n"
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
