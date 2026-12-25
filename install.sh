#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 philymaniz
# install.sh - install or update adf-autoscan on a Debian / Raspberry Pi OS host. Run as root from the repo.
#
# Purpose:  Install adf-autoscan: packages, udev rule, system user adfscan, /usr/local/bin/adf-autoscan and its
#           Python package, /etc/default/adf-autoscan (kept if present), the systemd unit (enabled and restarted).
#           An edited udev rule is kept too.
# Usage:    sudo sh install.sh [-h]
# Changes:  yes  apt packages python3-usb python3-pil libjpeg-turbo-progs; /etc/udev/rules.d/65-adf-autoscan.rules;
#           user adfscan; /usr/local/bin/adf-autoscan; /usr/local/lib/adf-autoscan/ (the package; the version
#           before this one is kept there as adf_autoscan.old); /etc/default/adf-autoscan;
#           /etc/systemd/system/adf-autoscan.service; /var/local/adf-autoscan (and out/ in it)
# Undo:     README.md "Uninstall" (stored documents in /var/local/adf-autoscan are never removed by it)
# Verify:   systemctl is-active adf-autoscan; journal tag adf-autoscan shows kind=start and kind=state
set -eu
case "${1:-}" in -h|--help) sed -n '4,15p' "$0"; exit 0 ;; ?*) echo "no arguments expected (-h)" >&2; exit 2 ;; esac
cd "$(dirname "$0")" || exit 1
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
DEBIAN_FRONTEND=noninteractive apt-get update -q >/dev/null
DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends python3-usb python3-pil libjpeg-turbo-progs >/dev/null
getent group scanner >/dev/null || groupadd -r scanner
RULE=/etc/udev/rules.d/65-adf-autoscan.rules
cat > "$RULE.new" <<'R'
# adf-autoscan: Epson ES-580W readable by group scanner
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="04b8", ATTR{idProduct}=="017f", MODE="0660", GROUP="scanner", ENV{libsane_matched}="yes"
R
# udev reads only names that end in .rules, so not the .new one
if [ -e "$RULE" ] && ! cmp -s "$RULE" "$RULE.new"; then
    rm "$RULE.new"
    echo "note: $RULE is not the one of this version (edited for another scanner?); kept as it is"
else
    mv "$RULE.new" "$RULE"
fi
udevadm control --reload
udevadm trigger --subsystem-match=usb --attr-match=idVendor=04b8
id adfscan >/dev/null 2>&1 || useradd -r -M -d /nonexistent -s /usr/sbin/nologin -g scanner adfscan
install -d -m 2770 -o root -g scanner /var/local/adf-autoscan
install -d -m 2770 -o root -g scanner /var/local/adf-autoscan/out
[ -e /var/local/adf-autoscan/scan.lock ] || install -m 0660 -o root -g scanner /dev/null /var/local/adf-autoscan/scan.lock
# the package: copy and compile next to the live one, then swap the folders
LIB=/usr/local/lib/adf-autoscan
install -d -m 0755 "$LIB"
rm -rf "$LIB/adf_autoscan.new"
install -d -m 0755 "$LIB/adf_autoscan.new"
install -m 0644 adf_autoscan/*.py "$LIB/adf_autoscan.new/"
python3 -m compileall -q "$LIB/adf_autoscan.new"
if [ -d "$LIB/adf_autoscan" ]; then rm -rf "$LIB/adf_autoscan.old"; mv "$LIB/adf_autoscan" "$LIB/adf_autoscan.old"; fi
mv "$LIB/adf_autoscan.new" "$LIB/adf_autoscan"
install -m 0755 adf-autoscan /usr/local/bin/adf-autoscan.new && mv /usr/local/bin/adf-autoscan.new /usr/local/bin/adf-autoscan
if [ -e /etc/default/adf-autoscan ]; then
    # kept as it is; a settings file from before 0.1.0 still drops blank sides and trims pages
    if grep -Eq '^[[:space:]]*(BLANK=drop|TRIM=yes)' /etc/default/adf-autoscan; then
        echo "note: /etc/default/adf-autoscan has BLANK=drop or TRIM=yes (kept); the new defaults keep"
        echo "      every side at full size: README.md \"Safe defaults\""
    fi
else
    install -m 0644 adf-autoscan.conf.example /etc/default/adf-autoscan
fi
install -m 0644 adf-autoscan.service /etc/systemd/system/adf-autoscan.service
systemctl daemon-reload
systemctl enable adf-autoscan >/dev/null 2>&1
systemctl restart adf-autoscan
echo "adf-autoscan $(/usr/local/bin/adf-autoscan --version | cut -d" " -f2) installed; settings in /etc/default/adf-autoscan"
