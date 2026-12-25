# Modifications

This is a modified version of RustDesk 1.5.5, changed by Trajis on 2026-12-25. It is not an official RustDesk release and is not endorsed by Purslane Tech Pte. Ltd.

- Upstream: https://github.com/rustdesk/rustdesk/tree/c8fcee54fa301850cbe22190e0c2dc38ba4f67bf
- License: GNU AGPL v3, see `LICENCE`. Original copyright notices are kept.

Changed files:

- `flutter/android/app/build.gradle`: application ID
- `flutter/android/app/src/main/AndroidManifest.xml`: app name, input service name, link scheme
- `flutter/android/app/src/main/kotlin/com/carriez/flutter_hbb/MainService.kt`: read the client config from the APK
- `flutter/android/app/src/main/res/mipmap-hdpi/ic_launcher.png`: icon
- `flutter/android/app/src/main/res/mipmap-hdpi/ic_launcher_foreground.png`: icon
- `flutter/android/app/src/main/res/mipmap-mdpi/ic_launcher.png`: icon
- `flutter/android/app/src/main/res/mipmap-mdpi/ic_launcher_foreground.png`: icon
- `flutter/android/app/src/main/res/mipmap-xhdpi/ic_launcher.png`: icon
- `flutter/android/app/src/main/res/mipmap-xhdpi/ic_launcher_foreground.png`: icon
- `flutter/android/app/src/main/res/mipmap-xxhdpi/ic_launcher.png`: icon
- `flutter/android/app/src/main/res/mipmap-xxhdpi/ic_launcher_foreground.png`: icon
- `flutter/android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png`: icon
- `flutter/android/app/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.png`: icon
- `flutter/lib/desktop/pages/desktop_setting_page.dart`: About page notice
- `flutter/lib/mobile/pages/settings_page.dart`: About section notice
- `flutter/lib/models/native_model.dart`: read the client config from the APK
- `flutter/windows/runner/Runner.rc`: file info CompanyName, file info FileDescription, file info ProductName
- `flutter/windows/runner/resources/app_icon.ico`: icon
- `src/common.rs`: config verification key
- `src/platform/windows.rs`: no servers from the file name, import that is no longer used

Added:

- `flutter/assets/custom.txt`: placeholder for the signed client config in the APK
- `trajis/`: the scripts that made the changes
- `.github/workflows/trajis-*.yml`: build workflows generated from upstream's own
