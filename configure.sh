#!/usr/bin/env bash
set -euo pipefail

CONFIG_FILE=/etc/telepi-keyboard/config.ini
if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo /opt/telepi-keyboard/configure.sh"
  exit 1
fi
if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "TelePi Keyboard is not installed."
  exit 1
fi

echo "Available Bluetooth adapters:"
bluetoothctl list 2>&1 || true
echo "Use auto only when exactly one adapter is listed. Otherwise enter its Bluetooth address."
echo "Press Enter at any prompt to keep the current value."
printf "Adapter address or auto: "
IFS= read -r adapter_address
printf "New channel key: "
IFS= read -r channel
printf "New encryption password (type CLEAR to disable): "
IFS= read -r password
printf "New Bluetooth keyboard name: "
IFS= read -r name

TELEPI_ADAPTER=$adapter_address TELEPI_CHANNEL=$channel TELEPI_PASSWORD=$password TELEPI_NAME=$name \
python3 - "$CONFIG_FILE" <<'PY'
import configparser
import os
import re
import sys

path = sys.argv[1]
config = configparser.ConfigParser(interpolation=None)
config.read(path)
adapter = os.environ["TELEPI_ADAPTER"].strip()
channel = os.environ["TELEPI_CHANNEL"]
password = os.environ["TELEPI_PASSWORD"]
name = os.environ["TELEPI_NAME"]
if adapter:
    if adapter.casefold() != "auto" and not re.fullmatch(r"(?i)([0-9a-f]{2}:){5}[0-9a-f]{2}", adapter):
        raise SystemExit("Adapter must be auto or a six-byte Bluetooth address.")
    config["bluetooth"]["adapter_address"] = adapter
if channel:
    if len(channel) < 12:
        raise SystemExit("The channel key must contain at least 12 characters.")
    config["teleNVDA"]["channel"] = channel
if password == "CLEAR":
    config["teleNVDA"]["encryption_password"] = ""
elif password:
    config["teleNVDA"]["encryption_password"] = password
if name:
    config["bluetooth"]["name"] = name
with open(path, "w", encoding="utf-8") as output:
    config.write(output)
PY

chmod 0600 "$CONFIG_FILE"
if systemctl is-active --quiet telepi-keyboard.service; then
  systemctl restart telepi-keyboard.service
  echo "Settings saved and TelePi Keyboard restarted."
else
  echo "Settings saved. Rerun install.sh to perform preflight and enable the service."
fi
grep -E '^(port|adapter_address|channel|name)[[:space:]]*=' "$CONFIG_FILE"
