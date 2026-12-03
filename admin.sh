#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo telepi-admin"
  exit 1
fi

exec env PYTHONPATH=/opt/telepi-keyboard/src /usr/bin/python3 -m telepi_keyboard.admin "$@"
