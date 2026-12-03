#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo bash uninstall.sh"
  exit 1
fi

systemctl disable --now telepi-keyboard.service 2>/dev/null || true
rm -f /etc/systemd/system/telepi-keyboard.service
rm -f /usr/local/sbin/telepi-admin
rm -f /etc/systemd/system/bluetooth.service.d/telepi-keyboard.conf
rm -rf /opt/telepi-keyboard
systemctl daemon-reload
systemctl restart bluetooth.service || true

echo "TelePi Keyboard software was removed and the normal BlueZ input plugin restored."
echo "Configuration and Bluetooth bonds remain in /etc/telepi-keyboard and /var/lib/bluetooth."
echo "Remove those manually only if you also intend to erase credentials and pairings."
