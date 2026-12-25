"""Tests for the public kit. The sample tree only has the parts the scripts touch."""

from __future__ import annotations

import base64
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

import apk_config  # noqa: E402
import make_workflow  # noqa: E402
import patch_engine  # noqa: E402

COMMIT = "a" * 40
OLD_KEY = "5Qbwsde3unUcJBtrx9ZkvUmwFNoExHzpryHuPUdqlWM="

COMMON_RS = f"""pub fn sample() {{
    const KEY: &str = "{OLD_KEY}";
}}
pub fn read_custom_client(config: &str) {{
    let Ok(data) = decode64(config) else {{
        return;
    }};
    const KEY: &str = "{OLD_KEY}";
}}
"""
WINDOWS_RS = """use crate::{
    common::PORTABLE_APPNAME_RUNTIME_ENV_KEY,
    custom_server::*,
};
pub fn get_license_from_exe_name() -> ResultType<CustomServer> {
    let mut exe = std::env::current_exe()?.to_str().unwrap_or("").to_owned();
    // if defined portable appname entry, replace original executable name with it.
    if let Ok(portable_exe) = std::env::var(PORTABLE_APPNAME_RUNTIME_ENV_KEY) {
        exe = portable_exe;
    }
    get_custom_server_from_string(&exe)
}

pub fn bootstrap() -> bool {
    if let Ok(lic) = get_license_from_exe_name() {
    }
}
"""
RUNNER_RC = """            VALUE "CompanyName", "Purslane Tech Pte. Ltd." "\\0"
            VALUE "FileDescription", "RustDesk Remote Desktop" "\\0"
            VALUE "LegalCopyright", "Copyright © 2026 Purslane Tech Pte. Ltd." "\\0"
            VALUE "ProductName", "RustDesk" "\\0"
"""
ABOUT = """class _AboutState extends State<_About> {
      const linkStyle = TextStyle(decoration: TextDecoration.underline);
              InkWell(),
              Container(
                decoration: const BoxDecoration(color: Color(0xFF2c8cff)),
                'Copyright © ${DateTime.now()} Purslane Tech Pte. Ltd.\\n$license',
}
"""
NATIVE_MODEL = """      await _ffiBind.mainInit(
        appDir: _dir,
        customClientConfig: '',
      );
"""
MAIN_SERVICE = """            ?: applicationContext.filesDir.absolutePath
        FFI.startServer(configPath, homePath, "")
        FFI.setInputServiceOpen(InputService.isOpen)
"""
GRADLE = """    namespace "com.carriez.flutter_hbb"
        // TODO: Specify your own unique Application ID
        applicationId "com.carriez.flutter_hbb"
"""
MANIFEST = """    package="com.carriez.flutter_hbb">
        android:label="RustDesk"
            android:label="RustDesk Input"
                <data android:scheme="rustdesk" />
"""
MOBILE_SETTINGS = """            SettingsTile(
                leading: Icon(Icons.perm_identity)),
            SettingsTile(
              title: Text(translate("Privacy Statement")),
              leading: Icon(Icons.privacy_tip),
            )
"""
ANDROID = "flutter/android/app"
SERVICE = f"{ANDROID}/src/main/kotlin/com/carriez/flutter_hbb/MainService.kt"
FILES = {
    "flutter/lib/models/native_model.dart": NATIVE_MODEL,
    "flutter/lib/mobile/pages/settings_page.dart": MOBILE_SETTINGS,
    f"{ANDROID}/build.gradle": GRADLE,
    f"{ANDROID}/src/main/AndroidManifest.xml": MANIFEST,
    SERVICE: MAIN_SERVICE,
    "Cargo.toml": '[package]\nname = "rustdesk"\nversion = "1.5.5"\n',
    "src/common.rs": COMMON_RS,
    "src/platform/windows.rs": WINDOWS_RS,
    "flutter/windows/runner/Runner.rc": RUNNER_RC,
    "flutter/lib/desktop/pages/desktop_setting_page.dart": ABOUT,
}


def other_png(target: str) -> bytes:
    """An image with the size of ours but other content, like the upstream icon."""
    return (KIT / "assets" / patch_engine.ICON_TARGETS[target]).read_bytes() + b"upstream"


@pytest.fixture(params=["\n", "\r\n"], ids=["lf", "crlf"])
def tree(tmp_path, request):
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", request.param).encode())
    for target in patch_engine.ICON_TARGETS:
        icon = tmp_path / target
        icon.parent.mkdir(parents=True, exist_ok=True)
        icon.write_bytes(other_png(target) if icon.suffix == ".png" else b"upstream icon")
    (tmp_path / "flutter/assets").mkdir()
    return tmp_path


@pytest.fixture
def cfg():
    return patch_engine.load_config(KIT / "engine.toml")


def snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def patch(tree, cfg, version="1.5.5"):
    return patch_engine.patch_tree(tree, cfg, version, COMMIT, "2026-12-23")


def test_patches_only_the_listed_files(tree, cfg):
    before = snapshot(tree)
    patch(tree, cfg)
    after = snapshot(tree)
    changed = {p.replace("\\", "/") for p in before if before[p] != after[p]}
    assert changed == {*FILES, *patch_engine.ICON_TARGETS} - {"Cargo.toml"}
    added = {p.replace("\\", "/") for p in after.keys() - before.keys()}
    assert {p for p in added if not p.startswith("trajis/")} == {"flutter/assets/custom.txt"}


def test_android_reads_the_config_and_has_its_own_identity(tree, cfg):
    patch(tree, cfg)
    text = {rel: (tree / rel).read_text(encoding="utf-8") for rel in FILES}
    dart = text["flutter/lib/models/native_model.dart"]
    assert "customClientConfig: isAndroid\n" in dart
    assert "rootBundle.loadString('assets/custom.txt')).trim()" in dart
    assert 'assets.open("flutter_assets/assets/custom.txt")' in text[SERVICE]
    assert "FFI.startServer(configPath, homePath, customConfig)" in text[SERVICE]
    # The code keeps its package; only the identity of the installed app changes.
    assert 'namespace "com.carriez.flutter_hbb"' in text[f"{ANDROID}/build.gradle"]
    assert 'applicationId "com.trajis.desk"' in text[f"{ANDROID}/build.gradle"]
    manifest = text[f"{ANDROID}/src/main/AndroidManifest.xml"]
    assert 'label="Trajis Desk"' in manifest and 'label="Trajis Desk Input"' in manifest
    assert 'scheme="trajisdesk"' in manifest and 'package="com.carriez.flutter_hbb"' in manifest
    settings = text["flutter/lib/mobile/pages/settings_page.dart"]
    assert f"trajis-desk-engine/tree/1.5.5-trajis.{cfg.revision}" in settings
    assert "Privacy Statement" in settings
    # Flutter cannot load an asset of zero bytes.
    assert (tree / "flutter/assets/custom.txt").read_bytes() == b"\n"


def test_rejects_an_icon_of_another_size(tree, cfg):
    small, large = (t for t in patch_engine.ICON_TARGETS if "mipmap-mdpi" in t)
    (tree / large).write_bytes((tree / small).read_bytes())
    with pytest.raises(patch_engine.PatchError, match="must be 48x48"):
        patch(tree, cfg)


APK_CONFIG = base64.b64encode(b"s" * 64 + b'{"app-name":"TrajisDesk"}').decode()


def make_apk(path: Path, placeholder: str = "\n") -> Path:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("lib/x86_64/librustdesk.so", b"native", zipfile.ZIP_STORED)
        z.writestr("classes.dex", b"code" * 50, zipfile.ZIP_DEFLATED)
        z.writestr("META-INF/CERT.RSA", b"old signature")
        z.writestr("META-INF/services/kept", b"kept")
        z.writestr(apk_config.CONFIG, placeholder)
    return path


def test_config_goes_into_the_apk_and_the_old_signature_out(tmp_path):
    out = tmp_path / "out.apk"
    apk_config.insert(make_apk(tmp_path / "in.apk"), APK_CONFIG + "\n", out)
    with zipfile.ZipFile(out) as z:
        assert z.read(apk_config.CONFIG).decode() == APK_CONFIG
        assert "META-INF/CERT.RSA" not in z.namelist() and "META-INF/services/kept" in z.namelist()
        assert z.getinfo("lib/x86_64/librustdesk.so").compress_type == zipfile.ZIP_STORED
        assert z.getinfo("classes.dex").compress_type == zipfile.ZIP_DEFLATED


@pytest.mark.parametrize(("placeholder", "config"), [("signed", APK_CONFIG), ("\n", "not base64"), ("\n", "")])
def test_config_step_refuses_bad_input(tmp_path, placeholder, config):
    with pytest.raises(apk_config.ApkError):
        apk_config.insert(make_apk(tmp_path / "in.apk", placeholder), config, tmp_path / "out.apk")


def test_replaces_the_config_key_but_not_the_sample(tree, cfg):
    patch(tree, cfg)
    text = (tree / "src/common.rs").read_text(encoding="utf-8")
    assert text.count(OLD_KEY) == 1
    assert text.index(OLD_KEY) < text.index("read_custom_client") < text.index(cfg.config_public_key)


def test_the_file_name_does_not_set_the_servers(tree, cfg):
    patch(tree, cfg)
    text = (tree / "src/platform/windows.rs").read_text(encoding="utf-8")
    function = text.split("pub fn get_license_from_exe_name")[1].split("\n}")[0]
    code = [line.strip() for line in function.splitlines()[1:] if not line.strip().startswith("//")]
    assert code == ['bail!("The servers do not come from the file name");']
    assert text.startswith("use crate::{\n    custom_server::*,\n};\n")
    assert "pub fn bootstrap() -> bool {\n    if let Ok(lic) = get_license_from_exe_name() {" in text


def test_keeps_copyright_and_adds_source_link(tree, cfg):
    patch(tree, cfg)
    about = (tree / "flutter/lib/desktop/pages/desktop_setting_page.dart").read_text(encoding="utf-8")
    assert "Purslane Tech Pte. Ltd." in about
    assert f"trajis-desk-engine/tree/1.5.5-trajis.{cfg.revision}" in about
    assert "Modified version of RustDesk 1.5.5 by Trajis, 2026-12-23" in about
    rc = (tree / "flutter/windows/runner/Runner.rc").read_text(encoding="utf-8")
    assert "Copyright © 2026 Purslane" in rc


def test_line_endings_are_preserved(tree, cfg):
    path = tree / "flutter/lib/desktop/pages/desktop_setting_page.dart"
    crlf = b"\r\n" in path.read_bytes()
    patch(tree, cfg)
    data = path.read_bytes()
    assert data.count(b"\r\n") == (data.count(b"\n") if crlf else 0)


@pytest.mark.parametrize(
    ("rel", "old", "new"),
    [
        ("src/common.rs", "pub fn read_custom_client(config: &str)", "pub fn load_config(config: &str)"),
        ("flutter/windows/runner/Runner.rc", '"ProductName"', '"Product"'),
        ("src/platform/windows.rs", "get_custom_server_from_string(&exe)", "read_server(&exe)"),
        ("flutter/lib/desktop/pages/desktop_setting_page.dart", "0xFF2c8cff", "0xFF000000"),
        ("flutter/lib/models/native_model.dart", "customClientConfig: ''", "customClientConfig: x"),
        (SERVICE, 'homePath, "")', "homePath, config)"),
        ("flutter/lib/mobile/pages/settings_page.dart", "Privacy Statement", "Privacy"),
    ],
)
def test_stops_without_writing_when_upstream_moved(tree, cfg, rel, old, new):
    path = tree / rel
    path.write_bytes(path.read_bytes().replace(old.encode(), new.encode()))
    before = snapshot(tree)
    with pytest.raises(patch_engine.PatchError, match="matched 0 times"):
        patch(tree, cfg)
    assert snapshot(tree) == before


def test_rejects_wrong_version_and_second_run(tree, cfg):
    with pytest.raises(patch_engine.PatchError, match="expected 1.5.6"):
        patch(tree, cfg, version="1.5.6")
    patch(tree, cfg)
    with pytest.raises(patch_engine.PatchError, match="pristine"):
        patch(tree, cfg)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("publisher", "O'Brien"),
        ("product_name", "a$b"),
        ("config_public_key", base64.b64encode(b"x").decode()),
        ("android_application_id", "desk"),
        ("url_scheme", "trajis desk"),
    ],
)
def test_rejects_unsafe_config(tmp_path, field, value):
    lines = (KIT / "engine.toml").read_text(encoding="utf-8").splitlines()
    text = "\n".join(f'{field} = "{value}"' if line.startswith(f"{field} =") else line for line in lines)
    path = tmp_path / "engine.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(patch_engine.PatchError):
        patch_engine.load_config(path)


UPSTREAM_WORKFLOW = """
on:
  workflow_call:
env:
  VERSION: "1.5.5"
  TAG_NAME: "${{ inputs.upload-tag }}"
  SIGN_BASE_URL: "${{ secrets.SIGN_BASE_URL }}-2"
  UPLOAD_ARTIFACT: "${{ inputs.upload-artifact }}"
jobs:
  generate-bridge:
    needs: [validate]
    uses: ./.github/workflows/bridge.yml
    with: {use-cache: "${{ !inputs.upload-artifact }}"}
  build-RustDeskTempTopMostWindow:
    needs: [validate]
    strategy: {matrix: {job: [{platform: x64}, {platform: ARM64}]}}
    with: {upload-artifact: "${{ inputs.upload-artifact }}"}
  build-for-windows-flutter:
    needs: [build-RustDeskTempTopMostWindow, generate-bridge]
    strategy: {matrix: {job: [{arch: x86_64}, {arch: aarch64}]}}
    steps:
      - {name: Build rustdesk, run: "one\\ntwo"}
      - {name: Upload unsigned, if: "env.UPLOAD_ARTIFACT == 'true'"}
      - {name: Sign rustdesk files, run: "${{ secrets.SIGN_SECRET_KEY }}"}
      - name: Build template packer
        if: "env.UPLOAD_ARTIFACT == 'true' && env.SIGN_BASE_URL != '-2'"
        run: |
          pushd ./libs/portable
          python3 ./generate.py -f ../../rustdesk/ -e rustdesk.exe --exclude-exe
      - {name: Upload unsigned template packer, if: "env.SIGN_BASE_URL != '-2'", uses: actions/upload-artifact@pinned}
      - {name: Build self-extracted executable, run: other}
  build-rustdesk-android:
    needs: [generate-bridge]
    strategy: {matrix: {job: [{arch: aarch64}, {arch: armv7}, {arch: x86_64}]}}
    steps:
      - {name: Build rustdesk, run: build}
      - {name: Sign app APK, with: {key: "${{ secrets.ANDROID_SIGNING_KEY }}"}}
      - {name: Upload Artifacts, uses: actions/upload-artifact@pinned}
      - {name: Publish unsigned apk package, uses: softprops/action-gh-release@pinned}
  build-rustdesk-linux:
    needs: [generate-bridge]
    runs-on: "${{ matrix.job.on }}"
    strategy: {matrix: {job: [{arch: x86_64, on: ubuntu-22.04}, {arch: aarch64, on: ubuntu-22.04-arm}]}}
    steps:
      - {name: Build rustdesk, run: build}
      - {name: Check the deb carries libdrmtap, run: check}
      - {name: Publish debian/rpm package, uses: softprops/action-gh-release@pinned}
      - {name: Upload deb, uses: actions/upload-artifact@pinned}
      - {name: Build archlinux package, run: makepkg}
  build-for-macOS:
    needs: [generate-bridge]
    strategy: {matrix: {job: [{arch: x86_64}, {arch: aarch64}]}}
    steps:
      - {name: Install build runtime, run: "brew install llvm create-dmg\\nother\\n"}
      - {name: Import the codesign cert, if: "env.MACOS_P12_BASE64 != null", with: {p12: "${{ secrets.MACOS_P12 }}"}}
      - {name: Build rustdesk, run: build}
      - {name: Upload unsigned macOS app, uses: actions/upload-artifact@pinned}
      - {name: Codesign app, if: "env.MACOS_P12_BASE64 != null", run: "${{ secrets.MACOS_P12_PASSWORD }}"}
      - {name: Publish DMG package, uses: softprops/action-gh-release@pinned}
"""
WINDOWS_YML = ".github/workflows/trajis-windows.yml"
ANDROID_YML = ".github/workflows/trajis-android.yml"
LINUX_YML = ".github/workflows/trajis-linux.yml"
MACOS_YML = ".github/workflows/trajis-macos.yml"


def test_workflow_has_no_secrets_and_stops_at_the_unsigned_upload():
    doc = yaml.safe_load(make_workflow.generate(UPSTREAM_WORKFLOW)[WINDOWS_YML])
    steps = doc["jobs"]["build-for-windows-flutter"]["steps"]
    assert [s["name"] for s in steps] == [
        "Ensure unzip is available for Flutter",
        "Build rustdesk",
        "Leave out the prebuilt printer files",
        "Upload unsigned",
        "Build template packer",
        "Upload unsigned template packer",
    ]
    # The template is empty, and does not depend on a signing service.
    assert steps[-2]["run"].splitlines()[1:] == [
        "mkdir ../../no-content && touch ../../no-content/rustdesk.exe",
        "python3 ./generate.py -f ../../no-content/ -e rustdesk.exe --exclude-exe",
    ]
    assert not any("if" in s for s in steps[-2:])
    assert doc["env"] == {"VERSION": "1.5.5", "UPLOAD_ARTIFACT": "true"}
    assert doc["on"]["push"]["tags"] == ["*-trajis.*"]
    assert doc["permissions"] == {"contents": "read"}
    for job in ("build-RustDeskTempTopMostWindow", "build-for-windows-flutter"):
        assert len(doc["jobs"][job]["strategy"]["matrix"]["job"]) == 1


def test_android_workflow_only_uploads_the_unsigned_app():
    doc = yaml.safe_load(make_workflow.generate(UPSTREAM_WORKFLOW)[ANDROID_YML])
    assert set(doc["jobs"]) == {"generate-bridge", "build-rustdesk-android"}
    job = doc["jobs"]["build-rustdesk-android"]
    assert [j["arch"] for j in job["strategy"]["matrix"]["job"]] == ["aarch64", "x86_64"]
    assert [s["name"] for s in job["steps"]] == [
        "Build rustdesk",
        "Upload the app without a release signature",
    ]
    assert job["steps"][-1]["uses"] == "actions/upload-artifact@pinned"
    assert doc["permissions"] == {"contents": "read"}


def test_linux_workflow_uploads_the_checked_package_for_both_processors():
    text = make_workflow.generate(UPSTREAM_WORKFLOW)[LINUX_YML]
    job = yaml.safe_load(text)["jobs"]["build-rustdesk-linux"]
    assert [s["name"] for s in job["steps"]] == [
        "Build rustdesk",
        "Check the deb carries libdrmtap",
        "Upload the package under upstream's names",
    ]
    assert len(job["strategy"]["matrix"]["job"]) == 2
    # Written as true, the key that names the machine would be lost.
    assert "'on': ubuntu-22.04-arm" in text and "true: ubuntu" not in text


def test_macos_workflow_leaves_out_upstreams_signing():
    job = yaml.safe_load(make_workflow.generate(UPSTREAM_WORKFLOW)[MACOS_YML])["jobs"]["build-for-macOS"]
    assert [s["name"] for s in job["steps"]] == [
        "Install build runtime",
        "Build rustdesk",
        "Upload unsigned macOS app",
    ]


def test_macos_workflow_does_not_compile_llvm():
    # Newer versions of upstream do not install it either.
    for text in (UPSTREAM_WORKFLOW, UPSTREAM_WORKFLOW.replace("install llvm create-dmg", "install create-dmg")):
        job = yaml.safe_load(make_workflow.generate(text)[MACOS_YML])["jobs"]["build-for-macOS"]
        assert job["steps"][0]["run"].splitlines() == ["brew install create-dmg", "other"]
    text = UPSTREAM_WORKFLOW.replace("brew install llvm create-dmg", "brew install llvm@23")
    with pytest.raises(make_workflow.WorkflowError, match="LLVM"):
        make_workflow.generate(text)


def test_workflow_keeps_upstreams_own_unzip_step():
    step = "- {name: Ensure unzip is available for Flutter, run: upstream}\n      - {name: Build rustdesk"
    text = UPSTREAM_WORKFLOW.replace("- {name: Build rustdesk", step)
    steps = yaml.safe_load(make_workflow.generate(text)[WINDOWS_YML])["jobs"]["build-for-windows-flutter"]["steps"]
    assert [s["run"] for s in steps if "unzip" in s["name"]] == ["upstream"]


def test_workflow_rejects_a_secret_before_the_upload_step():
    text = UPSTREAM_WORKFLOW.replace('run: "one\\ntwo"', 'run: "${{ secrets.NEW }}"')
    with pytest.raises(make_workflow.WorkflowError, match="secrets.NEW"):
        make_workflow.generate(text)
