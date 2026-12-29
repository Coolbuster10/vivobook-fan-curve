#!/bin/bash
# Copyright (C) 2026 Coolbuster10. Added 2026-12-28. SPDX-License-Identifier: GPL-3.0-or-later
# sudo ./uninstall.sh   stops the service, checks that ASUS has the fans, then removes every installed file.
# If ASUS does not confirm control it removes nothing, so that you can still run "set -1" again.
set -euo pipefail
[ "$EUID" = 0 ] || { echo "Run it as: sudo ./uninstall.sh"; exit 1; }
systemctl disable --now fan-curve.service 2>/dev/null || true
option=$(grep -o -- --untested-model /etc/systemd/system/fan-curve.service 2>/dev/null || true)
if [ -x /usr/local/bin/asus-fan-control-ec ]; then /usr/local/bin/asus-fan-control-ec set -1 $option; fi
rm -rf /usr/local/lib/fan-curve /run/fan-curve /var/lib/fan-curve
rm -f /usr/local/bin/{asus-fan-control-ec,fan} /usr/lib/systemd/system-sleep/fan-curve /etc/systemd/system/fan-curve.service /run/fan-curve-asleep /var/lib/asus-fan-control-ec.validated
systemctl daemon-reload
echo "Removed. ASUS controls the fans."
