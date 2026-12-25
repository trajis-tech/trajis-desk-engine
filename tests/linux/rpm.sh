#!/bin/bash
# Install, update and remove the .rpm in a clean container of a distribution:
#   rpm.sh <first.rpm> <second.rpm>
# There is no desktop and no systemd here. This shows that the system has every library
# that the program needs, and that an update keeps a changed config.
set -euo pipefail

first=$1
second=$2
share=/usr/share/trajisdesk

if command -v zypper >/dev/null; then
  zypper --non-interactive refresh >/dev/null
  add() { zypper --non-interactive install --allow-unsigned-rpm "$1"; }
  drop() { zypper --non-interactive remove trajis-desk; }
else
  add() { dnf install -y "$1"; }
  drop() { dnf remove -y trajis-desk; }
fi

add "$first" >/tmp/first.log 2>&1 || { tail -40 /tmp/first.log; exit 1; }
echo "ok   installs"

LD_LIBRARY_PATH=$share/lib ldd $share/trajisdesk $share/lib/*.so >/tmp/libraries.log 2>&1
if grep "not found" /tmp/libraries.log; then
  echo "FAIL libraries are missing"
  exit 1
fi
echo "ok   every library is there"

trajisdesk --version >/tmp/version.log 2>&1 || { cat /tmp/version.log; exit 1; }
grep -E '^[0-9]+\.[0-9]+\.[0-9]+' /tmp/version.log
echo "ok   the program starts"

echo changed >$share/custom.txt
add "$second" >/tmp/second.log 2>&1 || { tail -40 /tmp/second.log; exit 1; }
rpm -q trajis-desk
grep -qx changed $share/custom.txt
echo "ok   an update keeps a changed config"

drop >/tmp/drop.log 2>&1 || { tail -40 /tmp/drop.log; exit 1; }
test ! -e $share/trajisdesk
test ! -L /usr/bin/trajisdesk
echo "ok   uninstalls"
