"""Tests for the Linux and macOS packaging scripts. They need neither dpkg nor a Mac."""

import base64
import plistlib
import sys
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(KIT), str(KIT / "tools")]

import linux_package  # noqa: E402
import mac_package  # noqa: E402
import make_placeholder_icons  # noqa: E402
import package_common  # noqa: E402
import patch_engine  # noqa: E402

CONFIG = base64.b64encode(b"s" * 64 + b'{"app-name":"TrajisDesk"}').decode()
ICON = make_placeholder_icons.as_png(make_placeholder_icons.render(256))
SERVICE_FILE = """[Unit]
Description=RustDesk
[Service]
ExecStart=/usr/bin/rustdesk --service
ExecStop=pkill -f "rustdesk --"
PIDFile=/run/rustdesk.pid
"""
DESKTOP_FILE = """[Desktop Entry]
Name=RustDesk
Exec=rustdesk %u
Icon=rustdesk
Keywords=internet;rust;another-product;
"""
UPSTREAM_PACKAGE = {
    "usr/share/rustdesk/rustdesk": "program",
    "usr/share/rustdesk/lib/librustdesk.so": "library",
    "usr/share/rustdesk/data/flutter_assets/assets/icon.png": "upstream icon",
    "usr/share/rustdesk/files/polkit": "unused",
    "usr/share/rustdesk/files/systemd/rustdesk.service": SERVICE_FILE,
    "usr/share/applications/rustdesk.desktop": DESKTOP_FILE,
    "usr/share/applications/rustdesk-link.desktop": "MimeType=x-scheme-handler/rustdesk;\n",
    "usr/share/icons/hicolor/256x256/apps/rustdesk.png": "upstream icon",
    "usr/share/icons/hicolor/scalable/apps/rustdesk.svg": "upstream icon",
    "usr/lib/rustdesk/libdrmtap.so.0.6.1": "library",
}


@pytest.fixture
def cfg():
    return patch_engine.load_config(KIT / "engine.toml")


@pytest.fixture
def linux(tmp_path, cfg):
    """The unpacked upstream package, a folder for ours, and what ours is made for."""
    for name, text in UPSTREAM_PACKAGE.items():
        package_common.write(tmp_path / "upstream" / name, text)
    info = linux_package.Info(cfg, "1.5.5", "amd64", "libgtk-3-0", "")
    return tmp_path / "upstream", tmp_path / "root", info


def test_linux_package_uses_only_our_names(linux):
    upstream, root, info = linux
    linux_package.build_root(upstream, root, info, CONFIG, ICON)
    files = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    # Nothing may share a path with the official package. The library keeps its name in our folder.
    assert [f for f in files if "rustdesk" in f] == ["usr/share/trajisdesk/lib/librustdesk.so"]
    assert files["usr/share/trajisdesk/trajisdesk"] == b"program"
    assert files["usr/share/trajisdesk/custom.txt"].decode() == CONFIG
    assert files["usr/share/trajisdesk/data/flutter_assets/assets/icon.png"] == ICON
    service = files["usr/lib/systemd/system/trajisdesk.service"].decode()
    assert "ExecStart=/usr/bin/trajisdesk --service" in service and "rustdesk" not in service.lower()
    assert 'ExecStop=/usr/bin/pkill -f "trajisdesk --"' in service
    desktop = files["usr/share/applications/trajisdesk.desktop"].decode()
    assert "Name=Trajis Desk\n" in desktop and "another-product" not in desktop
    assert b"x-scheme-handler/trajisdesk;" in files["usr/share/applications/trajisdesk-link.desktop"]
    notice = files["usr/share/doc/trajis-desk/copyright"].decode()
    assert "modified version of RustDesk 1.5.5" in notice
    assert notice.endswith(f"trajis-desk-engine/tree/1.5.5-trajis.{info.cfg.revision}\n")


def test_linux_package_keeps_a_changed_config_and_a_stopped_service(linux):
    upstream, root, info = linux
    linux_package.build_root(upstream, root, info, CONFIG, ICON)
    control = linux_package.deb_control(info, 1)
    assert control["conffiles"] == "/usr/share/trajisdesk/custom.txt\n"
    assert f"Version: 1.5.5-trajis.{info.cfg.revision}\n" in control["control"]
    assert 'if [ -z "$2" ]; then systemctl enable trajisdesk; fi' in control["postinst"]
    spec = linux_package.rpm_spec(root, info)
    assert '%config(noreplace) "/usr/share/trajisdesk/custom.txt"' in spec
    assert spec.count('"/usr/share/trajisdesk/custom.txt"') == 1


def test_linux_package_stops_when_upstream_changed(linux):
    upstream, root, info = linux
    with pytest.raises(package_common.PackageError, match="service file"):
        linux_package.service_file(SERVICE_FILE.replace("--service", "--daemon"), info)
    package_common.write(upstream / "etc/new.conf", "x")
    with pytest.raises(package_common.PackageError, match="etc/new.conf"):
        linux_package.build_root(upstream, root, info, CONFIG, ICON)


@pytest.fixture
def app(tmp_path):
    contents = tmp_path / "TrajisDesk.app/Contents"
    info = {
        "CFBundleExecutable": "RustDesk",
        "CFBundleIconFile": "AppIcon.icns",
        "CFBundleIconName": "AppIcon",
        "CFBundleIdentifier": "com.carriez.rustdesk",
        "CFBundleName": "RustDesk",
        "CFBundleShortVersionString": "1.5.5",
        "CFBundleURLTypes": [{"CFBundleURLName": "com.carriez.rustdesk", "CFBundleURLSchemes": ["rustdesk"]}],
        "NSHumanReadableCopyright": "Copyright Purslane",
    }
    package_common.write(contents / "Info.plist", plistlib.dumps(info))
    package_common.write(contents / "MacOS/RustDesk", "program")
    package_common.write(contents / "MacOS/service", "service")
    package_common.write(contents / "Resources/AppIcon.icns", "upstream icon")
    return contents.parent


def test_mac_app_gets_our_identity(app, cfg):
    mac_package.rename_app(app, cfg, CONFIG, "TrajisDesk", ICON)
    contents = app / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert {p.name for p in (contents / "MacOS").iterdir()} == {"TrajisDesk", "service"}
    assert info["CFBundleExecutable"] == "TrajisDesk" and info["CFBundleIdentifier"] == "com.trajis.desk.engine"
    assert info["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["trajisdesk"]
    assert info["NSHumanReadableCopyright"] == "Copyright Purslane" and "CFBundleIconName" not in info
    assert (contents / "Resources/custom.txt").read_text() == CONFIG
    assert (contents / "Resources/AppIcon.icns").read_bytes().endswith(ICON)
    with pytest.raises(package_common.PackageError, match="already has a config"):
        mac_package.rename_app(app, cfg, CONFIG, "TrajisDesk", ICON)


def test_mac_app_stops_when_upstream_changed(app, cfg):
    plist = app / "Contents/Info.plist"
    plist.write_bytes(plist.read_bytes().replace(b"<string>rustdesk<", b"<string>other<"))
    with pytest.raises(package_common.PackageError, match="Info.plist"):
        mac_package.rename_app(app, cfg, CONFIG, "TrajisDesk", ICON)
    assert (app / "Contents/MacOS/RustDesk").exists()


def test_packages_need_a_config_for_our_name_and_a_fitting_icon(cfg):
    other = base64.b64encode(b"s" * 64 + b'{"app-name":"Other"}').decode()
    with pytest.raises(package_common.PackageError, match="Other"):
        package_common.read_config(other, cfg)
    assert package_common.read_config(CONFIG + "\n", cfg) == (CONFIG, "TrajisDesk")
    with pytest.raises(package_common.PackageError, match="256x256"):
        package_common.check_icon(make_placeholder_icons.as_png(make_placeholder_icons.render(64)))
