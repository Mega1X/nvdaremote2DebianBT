#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo bash install.sh"
  exit 1
fi

if [[ ! -r /etc/os-release ]]; then
  echo "This installer requires Debian Linux with systemd."
  exit 1
fi
. /etc/os-release
if [[ ${ID:-} != debian && " ${ID_LIKE:-} " != *" debian "* ]]; then
  echo "This package targets Debian and Debian-family systems. Detected: ${PRETTY_NAME:-unknown}."
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  echo "systemd is required."
  exit 1
fi

SOURCE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
INSTALL_DIR=/opt/telepi-keyboard
CONFIG_DIR=/etc/telepi-keyboard
STATE_DIR=/var/lib/telepi-keyboard

REQUIRED_PACKAGES=(
  bluez dbus python3 python3-dbus python3-gi python3-cryptography
  openssl rfkill iproute2 usbutils
)
MISSING_PACKAGES=()
for package in "${REQUIRED_PACKAGES[@]}"; do
  if ! dpkg-query -W -f='${Status}\n' "$package" 2>/dev/null | grep -qx 'install ok installed'; then
    MISSING_PACKAGES+=("$package")
  fi
done

if (( ${#MISSING_PACKAGES[@]} )); then
  echo "Missing Debian packages: ${MISSING_PACKAGES[*]}"
  echo "Updating package lists and installing only the missing packages."
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y "${MISSING_PACKAGES[@]}"
else
  echo "All required Debian packages are already installed."
  echo "Skipping apt-get update and package downloads."
fi

# On an upgrade, release the raw HID PSMs before replacing files and running
# preflight. systemctl stop is harmless on a first installation.
systemctl stop telepi-keyboard.service 2>/dev/null || true

echo "Installing TelePi Keyboard."
install -d -m 0755 "$INSTALL_DIR" "$CONFIG_DIR" "$STATE_DIR" /usr/local/sbin
cp -a "$SOURCE_DIR/src" "$SOURCE_DIR/sdp" "$INSTALL_DIR/"
install -m 0755 "$SOURCE_DIR/configure.sh" "$INSTALL_DIR/configure.sh"
install -m 0755 "$SOURCE_DIR/diagnose.sh" "$INSTALL_DIR/diagnose.sh"
install -m 0755 "$SOURCE_DIR/admin.sh" /usr/local/sbin/telepi-admin
install -m 0644 "$SOURCE_DIR/systemd/telepi-keyboard.service" /etc/systemd/system/telepi-keyboard.service

if [[ ! -f "$CONFIG_DIR/config.ini" ]]; then
  install -m 0600 "$SOURCE_DIR/config.example.ini" "$CONFIG_DIR/config.ini"
  CHANNEL=$(openssl rand -hex 16)
  sed -i "s/channel = CHANGE-ME-NOW/channel = ${CHANNEL}/" "$CONFIG_DIR/config.ini"
  echo "Generated a random NVDA Remote channel key."
else
  echo "Keeping existing configuration in $CONFIG_DIR/config.ini."
fi

# Version 0.2.10 used Num Lock in the default chord, but NVDA normally
# reserves that key as its modifier and never sends it to TelePi.
if grep -Eq '^[[:space:]]*num_lock[[:space:]]*=[[:space:]]*(left_ctrl|ctrl|control)\+num_lock[[:space:]]*$' "$CONFIG_DIR/config.ini"; then
  sed -i -E 's|^[[:space:]]*num_lock[[:space:]]*=.*$|num_lock = left_ctrl+left_alt+f9|' "$CONFIG_DIR/config.ini"
  echo "Migrated the TelePi Num Lock chord to Left Ctrl+Left Alt+F9."
fi

if [[ ! -f "$CONFIG_DIR/server.key" || ! -f "$CONFIG_DIR/server.crt" ]]; then
  SHORT_HOST=$(hostname)
  FULL_HOST=$(hostname --fqdn 2>/dev/null || hostname)
  echo "Creating a self-signed TLS certificate for ${FULL_HOST}."
  openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 3650 \
    -subj "/CN=${FULL_HOST}" -addext "subjectAltName=DNS:${FULL_HOST},DNS:${SHORT_HOST}" \
    -keyout "$CONFIG_DIR/server.key" -out "$CONFIG_DIR/server.crt"
  chmod 0600 "$CONFIG_DIR/server.key"
  chmod 0644 "$CONFIG_DIR/server.crt"
fi

BLUETOOTHD=$(command -v bluetoothd || true)
if [[ -z "$BLUETOOTHD" ]]; then
  echo "bluetoothd is unavailable after package installation."
  exit 1
fi

# The built-in input-host plugin claims the HID service. This dedicated server
# acts as the input device, so its external HID implementation needs the plugin off.
install -d -m 0755 /etc/systemd/system/bluetooth.service.d
cat > /etc/systemd/system/bluetooth.service.d/telepi-keyboard.conf <<EOF
[Service]
ExecStart=
ExecStart=${BLUETOOTHD} --noplugin=input
EOF

rfkill unblock bluetooth || true
systemctl daemon-reload
systemctl restart bluetooth.service
sleep 2

echo "Testing the configured Bluetooth adapter."
export PYTHONPATH="$INSTALL_DIR/src"
if ! python3 -m telepi_keyboard.preflight --config "$CONFIG_DIR/config.ini"; then
  echo
  echo "Installation files are present, but the adapter preflight failed."
  echo "For VMware, disable Bluetooth sharing and pass a complete USB adapter to the VM."
  echo "If several adapters exist, run sudo $INSTALL_DIR/configure.sh and select one by address."
  echo "Then rerun: sudo PYTHONPATH=$INSTALL_DIR/src python3 -m telepi_keyboard.preflight"
  exit 1
fi

# Peripheral major class, keyboard minor class. BlueZ versions vary, so the SDP
# record remains authoritative if this best-effort cosmetic setting is rejected.
SELECTED_INDEX=$(python3 - "$CONFIG_DIR/config.ini" <<'PY'
import dbus
from telepi_keyboard.adapters import discover_adapters, select_adapter
from telepi_keyboard.config import load_config
c = load_config(__import__('sys').argv[1])
print(select_adapter(discover_adapters(dbus.SystemBus(), dbus), c.bluetooth.adapter_address).name)
PY
)
btmgmt --index "$SELECTED_INDEX" class 5 64 >/dev/null 2>&1 || true

systemctl enable --now telepi-keyboard.service

ADDRESSES=$(hostname -I 2>/dev/null | xargs || true)
CHANNEL=$(sed -n 's/^[[:space:]]*channel[[:space:]]*=[[:space:]]*//p' "$CONFIG_DIR/config.ini" | head -n 1)
FINGERPRINT=$(openssl x509 -in "$CONFIG_DIR/server.crt" -noout -fingerprint -sha256 | cut -d= -f2)
echo
echo "Installation completed."
echo "Server addresses: ${ADDRESSES:-not detected}"
echo "NVDA Remote port: 6837"
echo "NVDA Remote channel key: $CHANNEL"
echo "TLS SHA-256 fingerprint: $FINGERPRINT"
echo "SSH administration: sudo telepi-admin"
echo "Run sudo $INSTALL_DIR/diagnose.sh for a diagnostic report."
