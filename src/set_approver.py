"""Set who may approve:  python -m src.set_approver

Saves the approver name and a hash of the PIN to approver_config.json
(git-ignored). The PIN itself is never stored.
"""

from __future__ import annotations

import getpass
import json

from src.approval import APPROVER_CONFIG_PATH, pin_hash


def main() -> int:
    name = input("Approver name (e.g. Lead Architect): ").strip()
    pin = getpass.getpass("Choose a PIN (typing is hidden): ")
    again = getpass.getpass("Type the PIN again: ")
    if not name or len(pin) < 4:
        print("Name is required and the PIN must be at least 4 characters.")
        return 1
    if pin != again:
        print("The two PINs do not match. Nothing was saved.")
        return 1
    APPROVER_CONFIG_PATH.write_text(
        json.dumps({"name": name, "pin_sha256": pin_hash(pin)}, indent=2),
        encoding="utf-8",
    )
    print(f"Saved. Only {name} can now approve or reject.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
