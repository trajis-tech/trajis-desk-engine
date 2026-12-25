#!/usr/bin/env python3
"""Put a signed client config into a compiled APK.

The compiled APK holds a placeholder where the app looks for custom.txt. This
script writes a new APK with the config in its place and without the old
signature. Align and sign the result before installing it:

  python apk_config.py --apk built.apk --config custom.txt --out unsigned.apk
  zipalign -P 16 4 unsigned.apk aligned.apk
  apksigner sign --ks my.jks aligned.apk

It works offline and takes no secrets; the config is public and only the
engine's public key decides whether the app accepts it.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import re
import sys
import zipfile
from pathlib import Path

CONFIG = "assets/flutter_assets/assets/custom.txt"
OLD_SIGNATURE = re.compile(r"META-INF/(MANIFEST\.MF|[^/]+\.(SF|RSA|DSA|EC))")


class ApkError(RuntimeError):
    pass


def check_config(text: str) -> str:
    text = text.strip()
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ApkError("the config is not base64") from exc
    if len(data) <= 64 or data[64:65] != b"{":
        raise ApkError("the config is not a signature followed by JSON")
    return text


def insert(apk: Path, config: str, out: Path) -> None:
    config = check_config(config)
    with zipfile.ZipFile(apk) as src:
        names = src.namelist()
        if names.count(CONFIG) != 1:
            raise ApkError(f"{apk.name} has no single {CONFIG}")
        if src.read(CONFIG).strip():
            raise ApkError(f"{apk.name} already has a config")
        # "x": never write over another package.
        with zipfile.ZipFile(out, "x") as dst:
            for item in src.infolist():
                if OLD_SIGNATURE.fullmatch(item.filename):
                    continue
                data = config.encode() if item.filename == CONFIG else src.read(item)
                # Native libraries and resources.arsc must stay uncompressed, so keep each method.
                entry = zipfile.ZipInfo(item.filename, item.date_time)
                entry.compress_type = item.compress_type
                entry.external_attr = item.external_attr
                dst.writestr(entry, data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        insert(args.apk, args.config.read_text(encoding="utf-8"), args.out)
    except (ApkError, OSError, zipfile.BadZipFile) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    print(f"Wrote {args.out}: align and sign it before installing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
