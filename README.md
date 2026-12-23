# Trajis Desk engine

A modified build of [RustDesk](https://github.com/rustdesk/rustdesk), licensed under the GNU AGPL v3. It is not an official RustDesk release and is not endorsed by Purslane Tech Pte. Ltd.

Each engine version is a tag such as `1.5.5-trajis.1`. A tag holds two commits: an unmodified copy of the upstream release, and our changes. Compare the two to see exactly what was changed.

## What is changed

`patch_engine.py` edits four files and nothing else:

| File | Change |
|---|---|
| `src/common.rs` | Public key that verifies the signed client config |
| `flutter/windows/runner/Runner.rc` | Company, product name and description of the executable |
| `flutter/windows/runner/resources/app_icon.ico` | Executable icon |
| `flutter/lib/desktop/pages/desktop_setting_page.dart` | Modification notice and source link on the About page |

Upstream's copyright notices stay in place. The product name, server addresses and policies are not in the source; they come from a signed `custom.txt` next to the executable, a mechanism RustDesk already has.

The build leaves out the two prebuilt parts that upstream adds for remote printing, `printer_driver_adapter.dll` and the `drivers` folder. Their source is not in the RustDesk repository, and the first one ends the program when `custom.txt` is signed with a key other than RustDesk's. Remote printing is therefore not available.

## Build it yourself

1. Check out a tag with submodules: `git clone --recurse-submodules --branch <tag> <this repo>`.
2. Run the `Trajis Windows build` workflow in your own fork, or follow its steps locally. It needs no secrets.
3. To use your own config, generate an Ed25519 key pair, put the public key in `trajis/engine.toml`, and run the script on a pristine upstream checkout:

```
python patch_engine.py --tree <rustdesk checkout> --upstream-version 1.5.5 \
    --upstream-commit <full sha> --date <YYYY-MM-DD>
python make_workflow.py --tree <rustdesk checkout>
```

`custom.txt` is base64 of the 64-byte Ed25519 signature followed by the JSON config.

Before installing, put `custom.txt` into the compiled folder and rename `rustdesk.exe` to the `app-name` in it, for example `TrajisDesk.exe`. Then run `TrajisDesk.exe --silent-install`. The installer copies the folder as it is, so without the new name the service does not start.

## Test a build

The `Engine smoke test` workflow takes the run ID of a finished build. On a clean Windows machine it installs the engine with a test config, enrols it, opens a real remote session to it, swaps the config, updates and uninstalls. The test configs in `tests/windows/` only name 127.0.0.1.

## Safety

The script works offline, reads no environment variables and takes no secrets. Every edit must match exactly once; otherwise it stops and writes nothing.
