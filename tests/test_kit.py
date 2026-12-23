"""Tests for the public kit. The sample tree only has the parts the scripts touch."""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest
import yaml

KIT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KIT))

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
FILES = {
    "Cargo.toml": '[package]\nname = "rustdesk"\nversion = "1.5.5"\n',
    "src/common.rs": COMMON_RS,
    "flutter/windows/runner/Runner.rc": RUNNER_RC,
    "flutter/lib/desktop/pages/desktop_setting_page.dart": ABOUT,
}


@pytest.fixture(params=["\n", "\r\n"], ids=["lf", "crlf"])
def tree(tmp_path, request):
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.replace("\n", request.param).encode())
    icon = tmp_path / "flutter/windows/runner/resources/app_icon.ico"
    icon.parent.mkdir(parents=True)
    icon.write_bytes(b"upstream icon")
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
    assert changed == {*FILES, "flutter/windows/runner/resources/app_icon.ico"} - {"Cargo.toml"}
    assert all(p.replace("\\", "/").startswith("trajis/") for p in after.keys() - before.keys())


def test_replaces_the_config_key_but_not_the_sample(tree, cfg):
    patch(tree, cfg)
    text = (tree / "src/common.rs").read_text(encoding="utf-8")
    assert text.count(OLD_KEY) == 1
    assert text.index(OLD_KEY) < text.index("read_custom_client") < text.index(cfg.config_public_key)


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
        ("flutter/lib/desktop/pages/desktop_setting_page.dart", "0xFF2c8cff", "0xFF000000"),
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
    [("publisher", "O'Brien"), ("product_name", "a$b"), ("config_public_key", base64.b64encode(b"x").decode())],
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
"""


def test_workflow_has_no_secrets_and_stops_at_the_unsigned_upload():
    doc = yaml.safe_load(make_workflow.generate(UPSTREAM_WORKFLOW))
    steps = doc["jobs"]["build-for-windows-flutter"]["steps"]
    assert [s["name"] for s in steps] == [
        "Ensure unzip is available for Flutter",
        "Build rustdesk",
        "Leave out the prebuilt printer files",
        "Upload unsigned",
    ]
    assert doc["env"] == {"VERSION": "1.5.5", "UPLOAD_ARTIFACT": "true"}
    assert doc["on"]["push"]["tags"] == ["*-trajis.*"]
    assert doc["permissions"] == {"contents": "read"}
    for job in ("build-RustDeskTempTopMostWindow", "build-for-windows-flutter"):
        assert len(doc["jobs"][job]["strategy"]["matrix"]["job"]) == 1


def test_workflow_keeps_upstreams_own_unzip_step():
    step = "- {name: Ensure unzip is available for Flutter, run: upstream}\n      - {name: Build rustdesk"
    text = UPSTREAM_WORKFLOW.replace("- {name: Build rustdesk", step)
    steps = yaml.safe_load(make_workflow.generate(text))["jobs"]["build-for-windows-flutter"]["steps"]
    assert [s["run"] for s in steps if "unzip" in s["name"]] == ["upstream"]


def test_workflow_rejects_a_secret_before_the_upload_step():
    text = UPSTREAM_WORKFLOW.replace('run: "one\\ntwo"', 'run: "${{ secrets.NEW }}"')
    with pytest.raises(make_workflow.WorkflowError, match="secrets.NEW"):
        make_workflow.generate(text)
