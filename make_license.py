"""Vendor tool: issue subscription licence keys. Do not give this to clients.

    python make_license.py init                  # once: create the keypair
    python make_license.py issue "Client name"   # 30-day key
    python make_license.py issue "Client name" --days 31 --start 2026-10-01

The private key lives outside the project, in ~/.config/tgscraper/, so it
is never committed or shipped. Back it up: without it you cannot issue keys
that existing installs accept.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import license_check


PRIVATE_KEY_FILE = Path.home() / ".config" / "tgscraper" / "license_private.pem"


def load_private_key() -> Ed25519PrivateKey:
    try:
        data = PRIVATE_KEY_FILE.read_bytes()
    except OSError:
        sys.exit(f"No private key at {PRIVATE_KEY_FILE}. Run 'init' first.")
    return serialization.load_pem_private_key(data, password=None)


def public_key_b64(private_key: Ed25519PrivateKey) -> str:
    raw = private_key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return license_check._b64encode(raw)


def init() -> int:
    if PRIVATE_KEY_FILE.exists():
        sys.exit(f"{PRIVATE_KEY_FILE} already exists; refusing to overwrite.")
    private_key = Ed25519PrivateKey.generate()
    PRIVATE_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRIVATE_KEY_FILE.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    PRIVATE_KEY_FILE.chmod(0o600)
    print(f"Private key saved to {PRIVATE_KEY_FILE}")
    print(f"Set PUBLIC_KEY_B64 in license_check.py to:\n{public_key_b64(private_key)}")
    return 0


def issue(client: str, days: int, start: datetime.date) -> int:
    private_key = load_private_key()
    if public_key_b64(private_key) != license_check.PUBLIC_KEY_B64:
        sys.exit("Private key does not match PUBLIC_KEY_B64 in license_check.py.")

    expires = start + datetime.timedelta(days=days)
    payload = json.dumps(
        {"client": client, "issued": start.isoformat(), "expires": expires.isoformat()},
        separators=(",", ":"),
    ).encode("utf-8")
    key = (
        license_check._b64encode(payload)
        + "."
        + license_check._b64encode(private_key.sign(payload))
    )
    print(f"Client:  {client}\nExpires: {expires.isoformat()}\n\n{key}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create the signing keypair")
    issue_parser = commands.add_parser("issue", help="issue a licence key")
    issue_parser.add_argument("client")
    issue_parser.add_argument("--days", type=int, default=30)
    issue_parser.add_argument(
        "--start",
        type=datetime.date.fromisoformat,
        default=datetime.date.today(),
        help="first valid day, YYYY-MM-DD (default: today)",
    )
    args = parser.parse_args()

    if args.command == "init":
        return init()
    return issue(args.client, args.days, args.start)


if __name__ == "__main__":
    sys.exit(main())
