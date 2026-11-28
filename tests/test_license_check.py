import datetime
import json
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import license_check
from license_check import LicenseError, check_license


UTC = datetime.timezone.utc
PRIVATE_KEY = Ed25519PrivateKey.generate()
PUBLIC_KEY = license_check._b64encode(
    PRIVATE_KEY.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
)


def make_key(issued: str, expires: str, signer=PRIVATE_KEY) -> str:
    payload = json.dumps(
        {"client": "Acme", "issued": issued, "expires": expires}
    ).encode()
    return (
        license_check._b64encode(payload)
        + "."
        + license_check._b64encode(signer.sign(payload))
    )


def at(day: str) -> datetime.datetime:
    return datetime.datetime.fromisoformat(day + "T12:00:00").replace(tzinfo=UTC)


class LicenseCheckTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "state"

    def check(self, key: str, day: str):
        return check_license(key, at(day), self.state, PUBLIC_KEY)

    def test_valid_key_within_period_is_accepted(self):
        licence = self.check(make_key("2026-10-01", "2026-10-31"), "2026-10-15")
        self.assertEqual(licence.client, "Acme")
        self.assertEqual(licence.days_left(datetime.date(2026, 10, 15)), 16)

    def test_last_day_is_still_valid(self):
        self.check(make_key("2026-10-01", "2026-10-31"), "2026-10-31")

    def test_expired_key_is_rejected(self):
        with self.assertRaisesRegex(LicenseError, "expired"):
            self.check(make_key("2026-10-01", "2026-10-31"), "2026-11-01")

    def test_edited_expiry_is_rejected(self):
        payload, signature = make_key("2026-10-01", "2026-10-31").split(".")
        forged = json.dumps(
            {"client": "Acme", "issued": "2026-10-01", "expires": "2099-01-01"}
        ).encode()
        with self.assertRaisesRegex(LicenseError, "not valid"):
            self.check(license_check._b64encode(forged) + "." + signature, "2026-10-15")

    def test_key_signed_by_another_vendor_is_rejected(self):
        key = make_key("2026-10-01", "2026-10-31", Ed25519PrivateKey.generate())
        with self.assertRaisesRegex(LicenseError, "not valid"):
            self.check(key, "2026-10-15")

    def test_garbage_is_rejected(self):
        for key in ("", "abc", "a.b.c", "!!!.???"):
            with self.subTest(key=key), self.assertRaises(LicenseError):
                self.check(key, "2026-10-15")

    def test_clock_before_issue_date_is_rejected(self):
        with self.assertRaisesRegex(LicenseError, "clock"):
            self.check(make_key("2026-10-01", "2026-10-31"), "2026-09-20")

    def test_clock_rolled_back_after_use_is_rejected(self):
        key = make_key("2026-10-01", "2026-10-31")
        self.check(key, "2026-10-25")
        with self.assertRaisesRegex(LicenseError, "clock"):
            self.check(key, "2026-10-10")


if __name__ == "__main__":
    unittest.main()
