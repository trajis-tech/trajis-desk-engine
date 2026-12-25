#!/usr/bin/env python3
"""Make the Trajis Desk packages for Linux from the package that the build made.

The compiled package uses upstream's names. This script takes the program out of it,
gives it our names, adds a signed client config, and writes a .deb and an .rpm:

  python linux_package.py --deb rustdesk-1.5.5-x86_64.deb --config custom.txt \
      --icon icon.png --out DIR

Nothing is compiled again. The program takes its name from the signed config, so only
paths and package files change, and it can be installed next to the official RustDesk.
It needs dpkg-deb and rpmbuild, works offline and takes no secrets.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from apk_config import ApkError
from package_common import ICON_SIZE, PackageError, check_icon, notice, read_config, run, source_url, write
from patch_engine import KIT_DIR, EngineConfig, PatchError, load_config

PACKAGE = "trajis-desk"
RPM_ARCH = {"amd64": "x86_64", "arm64": "aarch64"}
UPSTREAM_SHARE = "usr/share/rustdesk"
APP_ICON = "data/flutter_assets/assets/icon.png"

# What the upstream package holds besides its program folder. Anything else means that upstream
# added something, and a person has to decide what to do with it.
KNOWN_FILES = re.compile(
    r"usr/share/applications/rustdesk(-link)?\.desktop"
    r"|usr/share/icons/hicolor/(256x256/apps/rustdesk\.png|scalable/apps/rustdesk\.svg)"
    # Optional capture of the login screen. The program only looks for it in the folder of the
    # official package, so ours leaves it out and the program uses its normal way.
    r"|usr/lib/rustdesk/libdrmtap\.so[.0-9]*"
)
# Libraries that come with the program. They are not requirements for the system.
OWN_LIBRARIES = r"^lib(rustdesk|app|flutter_linux_gtk|.*_plugin)\.so.*$"


@dataclass(frozen=True)
class Info:
    cfg: EngineConfig
    upstream_version: str
    arch: str
    depends: str
    recommends: str

    @property
    def name(self) -> str:
        """Name of the program, its folder, service and link scheme."""
        return self.cfg.url_scheme

    @property
    def revision(self) -> str:
        return f"trajis.{self.cfg.revision}"

    @property
    def notice(self) -> str:
        return notice(self.cfg, self.upstream_version)


def read_info(deb: Path, cfg: EngineConfig) -> Info:
    fields = {}
    for line in run("dpkg-deb", "--field", deb).splitlines():
        key, _, value = line.partition(": ")
        fields[key] = value
    if fields.get("Package") != "rustdesk" or fields.get("Architecture") not in RPM_ARCH:
        raise PackageError(f"{deb.name} is not a RustDesk package for {' or '.join(RPM_ARCH)}")
    return Info(cfg, fields["Version"], fields["Architecture"], fields["Depends"], fields.get("Recommends", ""))


def rename(text: str, info: Info) -> str:
    text = text.replace("RustDesk", info.cfg.product_name).replace("rustdesk", info.name)
    # Upstream lists other companies' products as search words.
    return re.sub(r"(?m)^Keywords=.*$", "Keywords=remote;desktop;support;", text)


def service_file(text: str, info: Info) -> str:
    text = rename(text, info)
    # Older systemd versions refuse a service whose commands have no absolute path.
    text = re.sub(r"(?m)^(ExecStop=)(?=pkill )", r"\1/usr/bin/", text)
    if f"ExecStart=/usr/bin/{info.name} --service\n" not in text or "ExecStop=/usr/bin/pkill " not in text:
        raise PackageError("the service file of this version looks different")
    return text


def build_root(source: Path, root: Path, info: Info, config: str, icon: bytes) -> None:
    """Lay out the files of our package. source holds the files of upstream's package."""
    bundle = source / UPSTREAM_SHARE
    files = [p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_symlink() or not p.is_dir()]
    unknown = [f for f in files if not f.startswith(f"{UPSTREAM_SHARE}/") and not KNOWN_FILES.fullmatch(f)]
    if unknown:
        raise PackageError(f"unknown files in the package: {', '.join(sorted(unknown))}")
    if (bundle / "custom.txt").exists():
        raise PackageError("the package already has a config")

    share = root / "usr/share" / info.name
    shutil.copytree(bundle, share, symlinks=True, ignore=lambda folder, _: ["files"] if Path(folder) == bundle else [])
    (share / "rustdesk").rename(share / info.name)
    for path in share.rglob("*"):
        # rpmbuild only reads the requirements of files that are executable.
        path.chmod(0o755 if path.is_dir() or path.name == info.name or ".so" in path.name else 0o644)
    write(share / "custom.txt", config)
    write(share / APP_ICON, icon)

    write(
        root / f"usr/lib/systemd/system/{info.name}.service",
        service_file((bundle / "files/systemd/rustdesk.service").read_text(encoding="utf-8"), info),
    )
    for suffix in ("", "-link"):
        text = (source / f"usr/share/applications/rustdesk{suffix}.desktop").read_text(encoding="utf-8")
        write(root / f"usr/share/applications/{info.name}{suffix}.desktop", rename(text, info))
    write(root / f"usr/share/icons/hicolor/{ICON_SIZE}x{ICON_SIZE}/apps/{info.name}.png", icon)
    write(root / f"usr/share/doc/{PACKAGE}/copyright", info.notice)


def config_path(info: Info) -> str:
    return f"/usr/share/{info.name}/custom.txt"


def start_script(first_install: str, name: str) -> str:
    """Start at the first installation. Later, leave a service alone that somebody turned off."""
    return (
        "if [ -d /run/systemd/system ]; then\n"
        "  systemctl daemon-reload\n"
        f"  if {first_install}; then systemctl enable {name}; fi\n"
        f"  if systemctl is-enabled --quiet {name}; then systemctl restart {name}; fi\n"
        "fi\n"
    )


def stop_script(name: str) -> str:
    return f"if [ -d /run/systemd/system ]; then systemctl disable --now {name} || true; fi\n"


RELOAD = "if [ -d /run/systemd/system ]; then systemctl daemon-reload || true; fi\n"


def deb_control(info: Info, installed_kib: int) -> dict[str, str]:
    script = "#!/bin/sh\nset -e\n"
    control = {
        "Package": PACKAGE,
        "Version": f"{info.upstream_version}-{info.revision}",
        "Section": "net",
        "Priority": "optional",
        "Architecture": info.arch,
        "Installed-Size": str(installed_kib),
        "Maintainer": info.cfg.publisher,
        "Homepage": info.cfg.public_repo,
        "Depends": info.depends,
        "Recommends": info.recommends,
        "Description": f"Remote desktop\n {info.notice.splitlines()[0]}",
    }
    return {
        "control": "".join(f"{key}: {value}\n" for key, value in control.items() if value),
        # A config that was changed on the computer, such as one for a customer's own server, stays.
        "conffiles": f"{config_path(info)}\n",
        "postinst": script + 'if [ "$1" = configure ]; then\n' + start_script('[ -z "$2" ]', info.name) + "fi\n",
        "prerm": script + 'if [ "$1" = remove ]; then\n' + stop_script(info.name) + "fi\n",
        "postrm": script + 'if [ "$1" = remove ]; then\n' + RELOAD + "fi\n",
    }


def rpm_spec(root: Path, info: Info) -> str:
    share = f"/usr/share/{info.name}"
    entries = [f'%dir "{share}"', f'%dir "/usr/share/doc/{PACKAGE}"']
    for path in sorted(root.rglob("*")):
        name = f"/{path.relative_to(root).as_posix()}"
        if path.is_dir() and not path.is_symlink():
            if name.startswith(f"{share}/"):
                entries.append(f'%dir "{name}"')
        else:
            entries.append(f'{"%config(noreplace) " if name == config_path(info) else ""}"{name}"')
    listing = "\n".join(entries)
    return f"""\
# The files are complete. Do not strip or rewrite them.
%global __os_install_post %{{nil}}
%global debug_package %{{nil}}
%global _build_id_links none
%global _binary_payload w6.xzdio
%global __provides_exclude_from ^{share}/.*$
%global __requires_exclude {OWN_LIBRARIES}

Name: {PACKAGE}
Version: {info.upstream_version}
Release: {info.revision}
Summary: Remote desktop
License: AGPL-3.0-only
URL: {source_url(info.cfg, info.upstream_version)}
Vendor: {info.cfg.publisher}
Recommends: libayatana-appindicator-gtk3
Recommends: libxdo
Recommends: pipewire-gstreamer

%description
{info.notice.splitlines()[0]}

%install
cp -a "%{{package_root}}/." "%{{buildroot}}/"

%post
{start_script('[ "$1" = 1 ]', info.name)}
%preun
if [ "$1" = 0 ]; then
{stop_script(info.name)}fi

%postun
if [ "$1" = 0 ]; then
{RELOAD}fi

%files
%defattr(-,root,root,-)
{listing}
"""


def build_deb(root: Path, info: Info, work: Path, out: Path) -> Path:
    staging = work / "deb"
    shutil.copytree(root, staging, symlinks=True)
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
    size = sum(p.stat().st_size for p in files)
    sums = "".join(f"{hashlib.md5(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}\n" for p in files)
    for name, text in {**deb_control(info, size // 1024), "md5sums": sums}.items():
        write(staging / "DEBIAN" / name, text, 0o755 if text.startswith("#!") else 0o644)
    staging.chmod(0o755)
    target = out / f"{PACKAGE}_{info.upstream_version}-{info.revision}_{info.arch}.deb"
    # xz, because Debian 11 cannot read zstd.
    run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", staging, target)
    return target


def build_rpm(root: Path, info: Info, work: Path, out: Path) -> Path:
    arch = RPM_ARCH[info.arch]
    spec = work / f"{PACKAGE}.spec"
    write(spec, rpm_spec(root, info))
    # rpm 6 makes a new kind of package by default, which older systems cannot read.
    run(
        "rpmbuild", "-bb", "--target", arch, "--define", "_rpmformat 4",
        "--define", f"_topdir {work / 'rpm'}", "--define", f"package_root {root}", spec,
    )  # fmt: skip
    built = work / "rpm/RPMS" / arch / f"{PACKAGE}-{info.upstream_version}-{info.revision}.{arch}.rpm"
    return Path(shutil.copy(built, out / built.name))


def package(deb: Path, config: str, icon: bytes, cfg: EngineConfig, out: Path) -> list[Path]:
    config, _ = read_config(config, cfg)
    check_icon(icon)
    info = read_info(deb, cfg)
    out.mkdir(parents=True, exist_ok=True)
    # rpmbuild cannot handle spaces in paths, so work in the system's temporary folder.
    with tempfile.TemporaryDirectory(prefix="trajis-") as folder:
        work = Path(folder)
        source, root = work / "source", work / "root"
        run("dpkg-deb", "--extract", deb, source)
        build_root(source, root, info, config, icon)
        link = root / "usr/bin" / info.name
        link.parent.mkdir(parents=True)
        os.symlink(f"/usr/share/{info.name}/{info.name}", link)
        return [build_deb(root, info, work, out), build_rpm(root, info, work, out)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--deb", type=Path, required=True, help="package from the public build")
    parser.add_argument("--config", type=Path, required=True, help="signed client config")
    parser.add_argument("--icon", type=Path, required=True, help=f"PNG, {ICON_SIZE}x{ICON_SIZE}")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--settings", type=Path, default=KIT_DIR / "engine.toml")
    args = parser.parse_args()
    try:
        made = package(
            args.deb, args.config.read_text(encoding="utf-8"), args.icon.read_bytes(), load_config(args.settings), args.out
        )
    except (PackageError, ApkError, PatchError, KeyError, ValueError, OSError) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    for path in made:
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
