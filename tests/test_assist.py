"""Tests for the program for a single support session. Writing it needs Windows, the rest does not."""

import base64
import hashlib
import json
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import brotli
import pytest

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

import assist_package  # noqa: E402
import package_common  # noqa: E402
import patch_engine  # noqa: E402

GOOD = {"app-name": "TrajisAssist", "conn-type": "incoming", "disable-installation": "Y"}
FILES = {
    "rustdesk.exe": b"program",
    "librustdesk.dll": b"library" * 1000,
    "data/flutter_assets/assets/icon.png": b"icon",
    "custom.txt": b"the config of the installed program",
}


def signed(**changes):
    return base64.b64encode(b"s" * 64 + json.dumps(GOOD | changes).encode()).decode()


@pytest.fixture
def cfg():
    return patch_engine.load_config(KIT / "engine.toml")


@pytest.fixture
def content(tmp_path, cfg):
    for name, data in FILES.items():
        package_common.write(tmp_path / "engine" / name, data)
    engine = assist_package.pack_engine(tmp_path / "engine", cfg, quality=1)
    return assist_package.payload(engine, signed(), cfg)


def unpack(blob: bytes) -> tuple[dict[str, bytes], str]:
    """Reads it like BinaryReader in libs/portable/src/bin_reader.rs does."""
    assert blob[:8] == b"rustdesk"
    at, files = 8, {}

    def take(count):
        nonlocal at
        at += count
        return blob[at - count : at]

    while blob[at : at + 8] != b"rustdesk":
        name = take(struct.unpack(">I", take(4))[0]).decode()
        data = brotli.decompress(take(struct.unpack(">I", take(4))[0]))
        assert take(32).decode() == hashlib.md5(data).hexdigest()
        files[name] = data
    return files, blob[at + 8 :].decode()


def test_template_finds_the_client_and_the_config(content):
    files, program = unpack(content)
    assert program == "./TrajisAssist.exe"
    assert files == {
        "./TrajisAssist.exe": FILES["rustdesk.exe"],
        "./librustdesk.dll": FILES["librustdesk.dll"],
        "./data/flutter_assets/assets/icon.png": b"icon",
        "./custom.txt": signed().encode(),
    }


@pytest.mark.parametrize(
    "changes",
    [{"app-name": "TrajisDesk"}, {"conn-type": "outgoing"}, {"conn-type": None}, {"disable-installation": "N"}],
)
def test_only_takes_a_config_for_a_support_session(cfg, changes):
    assert assist_package.read_config(signed() + "\n", cfg) == signed()
    with pytest.raises(package_common.PackageError, match="support session"):
        assist_package.read_config(signed(**changes), cfg)


def test_name_has_to_differ_from_the_installed_program(tmp_path):
    settings = (KIT / "engine.toml").read_text(encoding="utf-8")
    (tmp_path / "engine.toml").write_text(settings.replace('"TrajisAssist"', '"TrajisDesk"'), encoding="utf-8")
    with pytest.raises(patch_engine.PatchError, match="assist_name"):
        patch_engine.load_config(tmp_path / "engine.toml")


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows can write into a program")
def test_replaces_icon_and_details_in_a_real_program(tmp_path, cfg, content):
    # Any program does as a template, as long as it has a version and no content yet.
    template, out = tmp_path / "template.exe", tmp_path / "TrajisAssist.exe"
    shutil.copyfile(sys._base_executable, template)
    ico = (KIT / "assets/app.ico").read_bytes()
    assist_package.package(template, content, ico, "1.5.5", cfg, out)

    script = f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; (Get-Item -LiteralPath '{out}').VersionInfo | ConvertTo-Json"
    shown = json.loads(subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True).stdout)
    assert shown["FileDescription"] == "Trajis Assist (modified RustDesk)"
    assert (shown["CompanyName"], shown["ProductName"]) == ("Trajis", "Trajis Desk")
    assert shown["OriginalFilename"] == "TrajisAssist.exe"
    assert shown["FileVersion"] == cfg.tag("1.5.5")
    assert (shown["FileMajorPart"], shown["FileMinorPart"], shown["FileBuildPart"]) == (1, 5, 5)
    assert "Python Software Foundation" in shown["LegalCopyright"]  # of whoever made the template

    windows = assist_package._Windows()
    held = windows.read(out, (3, 10, 14, 16))
    assert held[10, "RDPKG", 0x409] == content
    assert len([key for key in held if key[0] == 3]) == struct.unpack_from("<H", ico, 4)[0]
    with pytest.raises(package_common.PackageError, match="already has content"):
        assist_package.package(out, content, ico, "1.5.5", cfg, tmp_path / "twice.exe")
    with pytest.raises(FileExistsError):
        assist_package.package(template, content, ico, "1.5.5", cfg, out)
