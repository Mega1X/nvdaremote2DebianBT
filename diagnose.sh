#!/usr/bin/env bash
set -u

echo "TelePi Keyboard Debian diagnostic report"
echo "Date: $(date --iso-8601=seconds 2>/dev/null || date)"
echo "System: $(uname -a)"
echo "Operating system: $(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}")"
echo "Virtualization: $(systemd-detect-virt 2>/dev/null || echo none)"
echo "Network addresses: $(hostname -I 2>/dev/null | xargs || echo unavailable)"
echo
echo "USB devices:"
lsusb 2>&1 || true
echo
echo "Bluetooth adapters:"
bluetoothctl list 2>&1 || true
bluetoothctl show 2>&1 | sed -n '1,22p' || true
echo "Paired devices:"
PAIRED_LIST=$(bluetoothctl devices Paired 2>&1 || bluetoothctl paired-devices 2>&1 || true)
echo "$PAIRED_LIST"
while read -r label address remainder; do
  if [[ $label == Device && $address =~ ^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$ ]]; then
    echo "Details for $address ${remainder}:"
    bluetoothctl info "$address" 2>&1 || true
  fi
done <<< "$PAIRED_LIST"
echo "Connected devices:"
bluetoothctl devices Connected 2>&1 || true
echo
echo "Bluetooth management capabilities:"
btmgmt info 2>&1 || true
echo
echo "Radio blocks:"
rfkill list bluetooth 2>&1 || true
echo
echo "Listening port:"
ss -ltnp 2>&1 | grep ':6837' || echo "Port 6837 is not listening."
echo "NVDA Remote TCP sessions:"
ss -tnap 2>&1 | grep ':6837' || echo "No NVDA Remote TCP sessions."
echo
echo "Service status:"
systemctl --no-pager --full status telepi-keyboard.service 2>&1 | sed -n '1,30p'
echo
echo "Recent TelePi messages:"
journalctl --no-pager -u telepi-keyboard.service -n 100 2>&1
echo
echo "Recent BlueZ messages:"
journalctl --no-pager -u bluetooth.service -n 60 2>&1
echo
if [[ -f /etc/telepi-keyboard/server.crt ]]; then
  echo "TLS certificate fingerprint:"
  openssl x509 -in /etc/telepi-keyboard/server.crt -noout -fingerprint -sha256 2>&1
fi
if [[ -f /etc/telepi-keyboard/config.ini ]]; then
  echo "Non-secret configuration:"
  grep -E '^[[:space:]]*(bind|port|adapter_address|name|pairing_timeout|max_bonds)[[:space:]]*=' /etc/telepi-keyboard/config.ini || true
  PYTHONPATH=/opt/telepi-keyboard/src python3 -m telepi_keyboard.preflight \
    --config /etc/telepi-keyboard/config.ini --skip-socket-probe 2>&1 || true
fi
echo "The channel key and encryption password are intentionally omitted."
