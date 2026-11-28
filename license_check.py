"""Subscription licence verification.

A licence key is ``<payload>.<signature>``: both parts are URL-safe base64.
The payload is JSON with ``client``, ``issued`` and ``expires`` dates, signed
with the vendor's Ed25519 private key. Only the public key ships here, so a
client cannot extend or forge a key.
"""

from __future__ import annotations

import base64
import datetime
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


PROJECT_ROOT = Path(__file__).resolve().parent
LICENSE_FILE = PROJECT_ROOT / "license.key"
STATE_FILE = PROJECT_ROOT / ".license_state"
PUBLIC_KEY_B64 = "KV2fyyswOM0cr88mr8TV4sM7C8d8G6aTXKZwdsr81wY"
CONTACT = "vielite"
WARN_DAYS = 5
# Tolerate small clock corrections before treating a rollback as tampering.
CLOCK_TOLERANCE = datetime.timedelta(hours=12)


class LicenseError(Exception):
    """The licence is missing, invalid, or expired."""


@dataclass(frozen=True)
class License:
    client: str
    issued: datetime.date
    expires: datetime.date

    def days_left(self, today: datetime.date) -> int:
        return (self.expires - today).days


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def parse_license(key: str, public_key_b64: str = PUBLIC_KEY_B64) -> License:
    try:
        payload_part, signature_part = key.strip().split(".")
        payload = _b64decode(payload_part)
        signature = _b64decode(signature_part)
        public_key = Ed25519PublicKey.from_public_bytes(
            _b64decode(public_key_b64)
        )
    except ValueError as exc:
        raise LicenseError("The licence key is malformed.") from exc

    try:
        public_key.verify(signature, payload)
    except InvalidSignature as exc:
        raise LicenseError("The licence key is not valid.") from exc

    try:
        data = json.loads(payload)
        return License(
            client=str(data["client"]),
            issued=datetime.date.fromisoformat(data["issued"]),
            expires=datetime.date.fromisoformat(data["expires"]),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise LicenseError("The licence key is malformed.") from exc


def _read_last_seen(state_file: Path) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(
            state_file.read_text(encoding="utf-8").strip()
        )
    except (OSError, ValueError):
        return None


def _write_last_seen(state_file: Path, now: datetime.datetime) -> None:
    try:
        state_file.write_text(now.isoformat(), encoding="utf-8")
    except OSError:
        pass


def check_license(
    key: str,
    now: datetime.datetime | None = None,
    state_file: Path = STATE_FILE,
    public_key_b64: str = PUBLIC_KEY_B64,
) -> License:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    licence = parse_license(key, public_key_b64)

    last_seen = _read_last_seen(state_file)
    if now.date() < licence.issued or (
        last_seen is not None and now < last_seen - CLOCK_TOLERANCE
    ):
        raise LicenseError(
            "The system clock appears to be wrong. Correct the date and time."
        )
    if now.date() > licence.expires:
        raise LicenseError(
            f"The subscription expired on {licence.expires.isoformat()}."
        )

    if last_seen is None or now > last_seen:
        _write_last_seen(state_file, now)
    return licence


def _prompt_for_key(license_file: Path) -> str | None:
    if not sys.stdin.isatty():
        return None
    key = input("Paste your licence key: ").strip()
    if key:
        license_file.write_text(key + "\n", encoding="utf-8")
    return key or None


def require_license(license_file: Path = LICENSE_FILE) -> License:
    """Exit the program unless a valid, unexpired licence is installed."""
    try:
        key = license_file.read_text(encoding="utf-8").strip()
    except OSError:
        key = ""

    try:
        if not key:
            key = _prompt_for_key(license_file) or ""
            if not key:
                raise LicenseError("No licence key is installed.")
        licence = check_license(key)
    except LicenseError as exc:
        print(f"(!) {exc} Contact {CONTACT} to renew your subscription.")
        sys.exit(1)

    days_left = licence.days_left(datetime.date.today())
    if days_left <= WARN_DAYS:
        print(
            f"(i) Your subscription expires in {max(days_left, 0)} day(s) "
            f"on {licence.expires.isoformat()}. Contact {CONTACT} to renew."
        )
    return licence
