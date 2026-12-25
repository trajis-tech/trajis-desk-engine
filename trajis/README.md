# Trajis Desk engine

A modified build of [RustDesk](https://github.com/rustdesk/rustdesk), licensed under the GNU AGPL v3. It is not an official RustDesk release and is not endorsed by Purslane Tech Pte. Ltd.

Each engine version is a tag such as `1.5.5-trajis.1`. A tag holds two commits: an unmodified copy of the upstream release, and our changes. Compare the two to see exactly what was changed.

## What is changed

`patch_engine.py` edits these files and nothing else:

| File | Change |
|---|---|
| `src/common.rs` | Public key that verifies the signed client config |
| `src/platform/windows.rs` | Windows: the servers no longer come from the name of the file |
| `flutter/windows/runner/Runner.rc` | Windows: company, product name and description of the executable |
| `flutter/windows/runner/resources/app_icon.ico` | Windows: executable icon |
| `flutter/lib/desktop/pages/desktop_setting_page.dart` | Modification notice and source link on the About page |
| `flutter/lib/mobile/pages/settings_page.dart` | The same notice and link in the mobile settings |
| `flutter/lib/models/native_model.dart`, `MainService.kt` | Android: read the signed client config from the APK |
| `flutter/android/app/build.gradle` | Android: application ID, so the app can be installed next to RustDesk |
| `AndroidManifest.xml` | Android: app name and link scheme |
| `ic_launcher.png`, `ic_launcher_foreground.png` | Android: launcher icon, in five sizes |

RustDesk for Windows takes a server, key and API address from the name of its own file, such as `rustdesk-host=example.com.exe`, and prefers them to the signed config. A file name is not covered by the signature of a program, so anyone could pass on a signed program with a server of their own. This engine ignores the name. `--config`, which needs administrator rights, still works.

It adds `flutter/assets/custom.txt`, a placeholder for the client config of the Android app.

Upstream's copyright notices stay in place. The product name, server addresses and policies are not in the source; they come from a signed `custom.txt`, a mechanism RustDesk already has. On Windows and Linux the file is next to the executable, on macOS it is in the app's Resources folder. RustDesk's Android app has no way to receive it, which is why the script changes two files there.

Nothing in the source is changed for Linux and macOS. There the program takes its name from the signed config, and the packaging scripts rename the files around it. The Linux package leaves out `libdrmtap`, an optional library that captures the login screen: the program only looks for it in the folder of the official package.

The Windows build leaves out the two prebuilt parts that upstream adds for remote printing, `printer_driver_adapter.dll` and the `drivers` folder. Their source is not in the RustDesk repository, and the first one ends the program when `custom.txt` is signed with a key other than RustDesk's. Remote printing is therefore not available.

## Build it yourself

1. Check out a tag with submodules: `git clone --recurse-submodules --branch <tag> <this repo>`.
2. Run the `Trajis Windows build`, `Trajis Android build`, `Trajis Linux build` or `Trajis macOS build` workflow in your own fork, or follow its steps locally. They need no secrets.
3. To use your own config, generate an Ed25519 key pair, put the public key in `trajis/engine.toml`, and run the script on a pristine upstream checkout:

```
python patch_engine.py --tree <rustdesk checkout> --upstream-version 1.5.5 \
    --upstream-commit <full sha> --date <YYYY-MM-DD>
python make_workflow.py --tree <rustdesk checkout>
```

`custom.txt` is base64 of the 64-byte Ed25519 signature followed by the JSON config.

**Windows:** before installing, put `custom.txt` into the compiled folder and rename `rustdesk.exe` to the `app-name` in it, for example `TrajisDesk.exe`. Then run `TrajisDesk.exe --silent-install`. The installer copies the folder as it is, so without the new name the service does not start.

**Windows, for a single support session:** RustDesk has a program that unpacks and starts a client from a single file (`libs/portable`). The build also makes it without any content, as the artifact `rustdesk-unsigned-packer-template-x86_64`. This script puts the compiled folder and a config into it, and replaces the icon and file details. It has to run on Windows:

```
python assist_package.py --template rustdesk-template-x86_64.exe --engine <compiled folder> \
    --upstream-version 1.5.5 --config custom.txt --out TrajisAssist.exe
```

The config needs `conn-type` `incoming`, `disable-installation` `Y` and the `assist_name` of `engine.toml` as `app-name`, so that it does not share settings with an installed client. Keep the file name: with `-qs-` in it, for example, the program asks for administrator rights when it starts.

**Android:** the build signs the app with a throwaway key and leaves the placeholder in it, so it is a plain client without our settings. Put your config in, then align and sign the app with your own key:

```
python apk_config.py --apk rustdesk-1.5.5-aarch64.apk --config custom.txt --out unsigned.apk
zipalign -P 16 4 unsigned.apk aligned.apk
apksigner sign --ks my.jks aligned.apk
```

**Linux:** the build makes a package with upstream's names. This script turns it into a `.deb` and an `.rpm` that can be installed next to the official one. It needs `dpkg-deb` and `rpmbuild`:

```
python linux_package.py --deb rustdesk-1.5.5-x86_64.deb --config custom.txt --icon icon.png --out <folder>
```

The config is installed as `/usr/share/trajisdesk/custom.txt`. If you change that file, updates keep your version.

**macOS:** this script has to run on a Mac. Without `--identity` the app gets a signature that is only good for tests:

```
python3 mac_package.py --dmg rustdesk-1.5.5-aarch64.dmg --config custom.txt --icon icon.png \
    --tree <checkout of the tag> --out <folder> --identity "Developer ID Application: ..."
```

The config is part of the signed app, so changing it means signing again.

The `app-name` in lower case has to be the `url_scheme` in `engine.toml`, otherwise links do not open the app. The Linux and macOS scripts check this.

## Test a build

The `Engine smoke test` workflow takes the run ID of a finished Windows build. On a clean Windows machine it installs the engine with a test config, enrols it, opens a real remote session to it, swaps the config, updates and uninstalls. On a second machine it opens the program for a support session as a user without administrator rights, connects with the password on the screen, and checks that closing the window ends everything and that another file name does not change the server.

The `Android smoke test` workflow takes the run ID of a finished Android build. In an emulator it checks the name, the application ID and the links, installs the app next to the official one, makes sure that a forged config is ignored, then opens a `trajisdesk://` link and controls a Linux desktop with a finger and a keyboard.

The `Linux smoke test` and `macOS smoke test` workflows take the run ID of a finished Linux or macOS build. They package it with a test config and run it for a logged-in user, on Intel and ARM machines. Both check the enrolment, a remote session, an update that keeps the ID and settings, and removal. On Linux this includes the `.deb` next to the official package, and installing, updating and removing the `.rpm` on Fedora and openSUSE. Nobody can click on "Allow" on a test machine, so the picture of a macOS screen has to be tested on a real Mac.

The test configs in `tests/` only name 127.0.0.1.

## Safety

The script works offline, reads no environment variables and takes no secrets. Every edit must match exactly once; otherwise it stops and writes nothing.
