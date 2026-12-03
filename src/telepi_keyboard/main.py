from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .app import BridgeApplication
from .config import load_config


def parse_args() -> argparse.Namespace:
	parser = argparse.ArgumentParser(description="Direct NVDA Remote to Bluetooth HID keyboard bridge")
	parser.add_argument("--config", default="/etc/telepi-keyboard/config.ini")
	parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
	return parser.parse_args()


def main() -> int:
	args = parse_args()
	logging.basicConfig(
		level=getattr(logging, args.log_level),
		format="%(asctime)s %(levelname)s %(name)s: %(message)s",
	)
	try:
		config = load_config(args.config)
		asyncio.run(BridgeApplication(config).run())
	except KeyboardInterrupt:
		return 0
	except Exception:
		logging.getLogger(__name__).exception("TelePi Keyboard stopped because of an error")
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
