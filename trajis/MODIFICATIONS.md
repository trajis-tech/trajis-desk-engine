# Modifications

This is a modified version of RustDesk 1.5.5, changed by Trajis on 2026-12-23. It is not an official RustDesk release and is not endorsed by Purslane Tech Pte. Ltd.

- Upstream: https://github.com/rustdesk/rustdesk/tree/c8fcee54fa301850cbe22190e0c2dc38ba4f67bf
- License: GNU AGPL v3, see `LICENCE`. Original copyright notices are kept.

Changed files:

- `flutter/lib/desktop/pages/desktop_setting_page.dart`: About page notice
- `flutter/windows/runner/Runner.rc`: file info CompanyName, file info FileDescription, file info ProductName
- `flutter/windows/runner/resources/app_icon.ico`: icon
- `src/common.rs`: config verification key

Added: this `trajis/` directory, which contains the script that made the changes, and the Windows build workflow generated from upstream's own workflow.
