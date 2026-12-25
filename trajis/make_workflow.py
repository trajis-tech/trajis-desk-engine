#!/usr/bin/env python3
"""Generate our build workflows from upstream's flutter-build.yml.

Upstream pins toolchains and download hashes in its own workflow and changes
them between releases. Deriving ours from the same file keeps them in step.

There is one workflow for each platform: the unsigned Windows x64 folder and the template
for a program in a single file, the Android
app, the Linux package and the macOS app. They are separate so that one platform can fail
without the others. They use no repository secrets and publish nothing; signing and our
own packages happen elsewhere.

Usage:
  python make_workflow.py --tree PATH
"""

from __future__ import annotations

import argparse
import copy
import re
import sys
from pathlib import Path

import yaml

UPSTREAM = ".github/workflows/flutter-build.yml"

BRIDGE = "generate-bridge"
TOPMOST = "build-RustDeskTempTopMostWindow"
WINDOWS = "build-for-windows-flutter"
WINDOWS_LAST_STEP = "Upload unsigned"
# Upstream's program that unpacks and starts a client in a single file. Theirs already holds most
# of the client. Ours is empty: assist_package.py adds everything after it has been signed.
TEMPLATE = ("Build template packer", "Upload unsigned template packer")
TEMPLATE_SOURCE = (
    "python3 ./generate.py -f ../../rustdesk/ ",
    "mkdir ../../no-content && touch ../../no-content/rustdesk.exe\n"
    "python3 ./generate.py -f ../../no-content/ ",
)
ANDROID = "build-rustdesk-android"
ANDROID_LAST_STEP = "Build rustdesk"
# arm64 is what phones use; x86_64 only serves to test in an emulator.
ANDROID_ARCHS = ("aarch64", "x86_64")
LINUX = "build-rustdesk-linux"
# The step after it publishes a release. Up to here the package is built and checked.
LINUX_LAST_STEP = "Check the deb carries libdrmtap"
LINUX_UPLOAD = "Upload deb"
MACOS = "build-for-macOS"
MACOS_LAST_STEP = "Upload unsigned macOS app"
# Set from a secret upstream. The steps that ask for it sign with upstream's certificate.
MACOS_CERTIFICATE = "MACOS_P12_BASE64"
# Homebrew has no ready-made LLVM for Intel Macs any more and would compile it for hours.
# The build only needs its libclang, which Xcode has too. Upstream left it out after 1.5.5.
MACOS_TOOLS = "Install build runtime"
MACOS_LLVM = ("brew install llvm create-dmg\n", "brew install create-dmg\n")

# GitHub's Windows images lost unzip in December 2026, and the Flutter action then
# fails while reporting success. Upstream added this same step after 1.5.5.
UNZIP_STEP = {
    "name": "Ensure unzip is available for Flutter",
    "shell": "bash",
    "run": (
        "if ! command -v unzip >/dev/null; then\n"
        "  choco install unzip --yes --no-progress\n"
        '  echo "C:/ProgramData/chocolatey/bin" >> "$GITHUB_PATH"\n'
        "fi\n"
    ),
}

# Upstream adds two prebuilt files for printing to a remote printer. Their source is not in
# the RustDesk repository, and printer_driver_adapter.dll ends the program as soon as custom.txt
# is signed with another key than RustDesk's own. The engine works without them.
NO_PRINTER_STEP = {
    "name": "Leave out the prebuilt printer files",
    "shell": "bash",
    "run": (
        "mkdir left-out\n"
        "for item in printer_driver_adapter.dll drivers; do\n"
        '  if [ -e "rustdesk/$item" ]; then mv "rustdesk/$item" left-out/; fi\n'
        "done\n"
    ),
}


class WorkflowError(RuntimeError):
    pass


class _Dumper(yaml.SafeDumper):
    pass


def _str(dumper: yaml.SafeDumper, value: str):
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str)


def _only(items: list[dict], key: str, value: str, what: str) -> list[dict]:
    kept = [item for item in items if item.get(key) == value]
    if len(kept) != 1:
        raise WorkflowError(f"{what}: expected one entry with {key}={value}, found {len(kept)}")
    return kept


def _strip_inputs(node):
    """The build always runs in upstream's 'publishing' mode, i.e. without shared caches."""
    if isinstance(node, dict):
        # YAML 1.1 reads a key called "on" as true. Upstream's Linux matrix has one.
        return {"on" if k is True else k: _strip_inputs(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_strip_inputs(v) for v in node]
    if isinstance(node, str):
        return re.sub(r"\binputs\.upload-artifact\b", "true", node)
    return node


def _bridge(jobs: dict) -> dict:
    bridge = copy.deepcopy(jobs[BRIDGE])
    bridge.pop("needs", None)
    return bridge


def _index_of(job: dict, step: str, name: str) -> int:
    names = [s.get("name") for s in job["steps"]]
    if names.count(step) != 1:
        raise WorkflowError(f"{name}: expected one step named {step!r}")
    return names.index(step)


def windows_jobs(jobs: dict) -> dict:
    topmost = copy.deepcopy(jobs[TOPMOST])
    topmost.pop("needs", None)
    matrix = topmost["strategy"]["matrix"]
    matrix["job"] = _only(matrix["job"], "platform", "x64", TOPMOST)

    windows = copy.deepcopy(jobs[WINDOWS])
    windows["needs"] = [TOPMOST, BRIDGE]
    matrix = windows["strategy"]["matrix"]
    matrix["job"] = _only(matrix["job"], "arch", "x86_64", WINDOWS)
    last = _index_of(windows, WINDOWS_LAST_STEP, WINDOWS)
    build, upload = (windows["steps"][_index_of(windows, name, WINDOWS)] for name in TEMPLATE)
    if build["run"].count(TEMPLATE_SOURCE[0]) != 1 or "--exclude-exe" not in build["run"]:
        raise WorkflowError(f"{WINDOWS}: {TEMPLATE[0]!r} no longer works as expected")
    build["run"] = build["run"].replace(*TEMPLATE_SOURCE)
    # Upstream only makes it when it can sign the files inside.
    for step in (build, upload):
        step.pop("if", None)
    windows["steps"] = [*windows["steps"][:last], NO_PRINTER_STEP, windows["steps"][last], build, upload]
    if UNZIP_STEP["name"] not in [step.get("name") for step in windows["steps"]]:
        windows["steps"].insert(0, UNZIP_STEP)
    return {BRIDGE: _bridge(jobs), TOPMOST: topmost, WINDOWS: windows}


def android_jobs(jobs: dict) -> dict:
    android = copy.deepcopy(jobs[ANDROID])
    android["needs"] = [BRIDGE]
    matrix = android["strategy"]["matrix"]
    matrix["job"] = [_only(matrix["job"], "arch", arch, ANDROID)[0] for arch in ANDROID_ARCHS]
    # Without a signing key upstream only publishes a release, so the upload step is ours.
    # The app is signed with a throwaway key that the build machine makes up.
    upload = {
        "name": "Upload the app without a release signature",
        "uses": android["steps"][_index_of(android, "Upload Artifacts", ANDROID)]["uses"],
        "with": {
            "name": "rustdesk-unsigned-android-${{ matrix.job.arch }}",
            "path": "signed-apk/*.apk",
            "if-no-files-found": "error",
        },
    }
    last = _index_of(android, ANDROID_LAST_STEP, ANDROID)
    android["steps"] = [*android["steps"][: last + 1], upload]
    return {BRIDGE: _bridge(jobs), ANDROID: android}


def linux_jobs(jobs: dict) -> dict:
    linux = copy.deepcopy(jobs[LINUX])
    linux["needs"] = [BRIDGE]
    steps = linux["steps"]
    # The package under upstream's names. linux_package.py makes ours from its content.
    upload = {
        "name": "Upload the package under upstream's names",
        "uses": steps[_index_of(linux, LINUX_UPLOAD, LINUX)]["uses"],
        "with": {
            "name": "rustdesk-unsigned-linux-${{ matrix.job.arch }}",
            "path": "rustdesk-*-${{ matrix.job.arch }}.deb",
            "if-no-files-found": "error",
        },
    }
    linux["steps"] = [*steps[: _index_of(linux, LINUX_LAST_STEP, LINUX) + 1], upload]
    return {BRIDGE: _bridge(jobs), LINUX: linux}


def macos_jobs(jobs: dict) -> dict:
    macos = copy.deepcopy(jobs[MACOS])
    macos["needs"] = [BRIDGE]
    tools = macos["steps"][_index_of(macos, MACOS_TOOLS, MACOS)]
    tools["run"] = tools["run"].replace(*MACOS_LLVM)
    if re.search(r"^\s*brew install\b.*\bllvm", tools["run"], re.MULTILINE):
        raise WorkflowError(f"{MACOS}: {MACOS_TOOLS!r} installs LLVM in a new way")
    last = _index_of(macos, MACOS_LAST_STEP, MACOS)
    macos["steps"] = [s for s in macos["steps"][: last + 1] if MACOS_CERTIFICATE not in str(s.get("if"))]
    return {BRIDGE: _bridge(jobs), MACOS: macos}


OUTPUTS = {
    ".github/workflows/trajis-windows.yml": ("Trajis Windows build", windows_jobs),
    ".github/workflows/trajis-android.yml": ("Trajis Android build", android_jobs),
    ".github/workflows/trajis-linux.yml": ("Trajis Linux build", linux_jobs),
    ".github/workflows/trajis-macos.yml": ("Trajis macOS build", macos_jobs),
}


def generate(upstream_text: str) -> dict[str, str]:
    """Path -> content of every workflow. Raises before anything is written."""
    doc = yaml.safe_load(upstream_text)
    for name in (BRIDGE, TOPMOST, WINDOWS, ANDROID, LINUX, MACOS):
        if name not in doc["jobs"]:
            raise WorkflowError(f"upstream workflow has no job {name}")
    env = {
        key: value
        for key, value in doc["env"].items()
        if not (isinstance(value, str) and ("secrets." in value or "inputs." in value))
    }
    env["UPLOAD_ARTIFACT"] = "true"
    return {path: _render(title, env, make(doc["jobs"])) for path, (title, make) in OUTPUTS.items()}


def _render(title: str, env: dict, jobs: dict) -> str:
    result = _strip_inputs(
        {
            "name": title,
            "on": {"push": {"tags": ["*-trajis.*"]}, "workflow_dispatch": None},
            "permissions": {"contents": "read"},
            "env": env,
            "jobs": jobs,
        }
    )
    body = yaml.dump(result, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000)
    leftovers = sorted(set(re.findall(r"\b(?:secrets|inputs|vars)\.[\w-]+", body)))
    if leftovers:
        raise WorkflowError(f"{title}: still refers to {', '.join(leftovers)}")
    if "action-gh-release" in body:
        raise WorkflowError(f"{title}: would publish a release")
    return "# Generated by trajis/make_workflow.py from flutter-build.yml. Do not edit.\n" + body


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", type=Path, required=True)
    args = parser.parse_args()
    try:
        workflows = generate((args.tree / UPSTREAM).read_text(encoding="utf-8"))
    except (WorkflowError, KeyError, TypeError, OSError, yaml.YAMLError) as exc:
        print(f"[error] {exc!r}", file=sys.stderr)
        return 1
    for path, text in workflows.items():
        (args.tree / path).write_text(text, encoding="utf-8", newline="\n")
        print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
