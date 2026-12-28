#!/bin/bash
# Copyright (C) 2026 Coolbuster10. Added 2026-12-28. SPDX-License-Identifier: GPL-3.0-or-later
# sudo ./install.sh   copies the program, the "fan" command and the service, and starts nothing.
# On a board other than the M5406WA: sudo ./install.sh --untested-model   (see "Other models" in the README)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
option=${1:-}
[ -z "$option" ] || [ "$option" = --untested-model ] || { echo "Unknown option: $option"; exit 1; }
[ "$EUID" = 0 ] && [ "${SUDO_UID:-0}" != 0 ] || { echo "Run it as your normal user with: sudo ./install.sh"; exit 1; }
[ -x asus-fan-control-ec ] || { echo "Run make first, without sudo."; exit 1; }
board=$(cat /sys/class/dmi/id/board_name)
if [ "$board" != M5406WA ] && [ -z "$option" ]; then
	echo "This was tested only on the M5406WA, and this board is $board. Nothing was installed."
	echo "Read \"Other models\" in the README."
	exit 1
fi
if systemctl is-active --quiet fan-curve.service; then systemctl stop fan-curve.service; echo "The running service was stopped."; fi
install -Dm755 asus-fan-control-ec service/fan -t /usr/local/bin
install -Dm755 service/notify service/stopped -t /usr/local/lib/fan-curve
install -Dm755 service/sleep /usr/lib/systemd/system-sleep/fan-curve
sed "s/ *@OPTION@/${option:+ $option}/" service/stopped > /usr/local/lib/fan-curve/stopped
sed "s/@UID@/$SUDO_UID/; s/ *@OPTION@/${option:+ $option}/" service/fan-curve.service > /etc/systemd/system/fan-curve.service
chmod 644 /etc/systemd/system/fan-curve.service
systemctl daemon-reload
echo "Installed, not started. ASUS still controls the fans."
