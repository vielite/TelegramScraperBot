import json
import pickle
import tempfile
import unittest
from pathlib import Path

from account_store import (
    ConfigurationError,
    TelegramSettings,
    load_settings,
    migrate_legacy_settings,
    normalize_phone,
    phone_warning,
    save_settings,
    validate_phone,
)


class AccountStoreTests(unittest.TestCase):
    @staticmethod
    def write_env(
        path: Path,
        api_id: int = 12345,
        api_hash: str = "env-hash",
    ) -> None:
        path.write_text(
            f"TELEGRAM_API_ID={api_id}\n"
            f"TELEGRAM_API_HASH={api_hash}\n",
            encoding="utf-8",
        )

    def test_round_trip_stores_only_phone_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            env = Path(directory) / ".env"
            self.write_env(env)
            save_settings(
                TelegramSettings(12345, "shared-hash", ["+111", "+222"]),
                config,
            )

            raw = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(raw, {"accounts": ["+111", "+222"]})

            loaded = load_settings(config, env_path=env, migrate=False)
            self.assertEqual(
                loaded,
                TelegramSettings(12345, "env-hash", ["+111", "+222"]),
            )

    def test_legacy_records_migrate_phones_and_ignore_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            legacy = Path(directory) / "vars.txt"
            env = Path(directory) / ".env"
            self.write_env(env, api_id=999, api_hash="env-only")
            with legacy.open("wb") as handle:
                pickle.dump([100, "first", " +1 11 "], handle)
                pickle.dump([200, "second", "+222"], handle)

            result = migrate_legacy_settings(config, legacy, env)

            self.assertIsNotNone(result)
            self.assertEqual(result.credential_pair_count, 2)
            self.assertEqual(
                result.settings,
                TelegramSettings(999, "env-only", ["+111", "+222"]),
            )
            self.assertEqual(
                json.loads(config.read_text(encoding="utf-8")),
                {"accounts": ["+111", "+222"]},
            )

    def test_old_json_credentials_are_removed_on_load(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.json"
            env = root / ".env"
            self.write_env(env)
            config.write_text(
                json.dumps(
                    {
                        "api_id": 111,
                        "api_hash": "old-hash",
                        "accounts": ["+111"],
                    }
                ),
                encoding="utf-8",
            )

            loaded = load_settings(config, env_path=env, migrate=False)

            self.assertEqual(
                loaded,
                TelegramSettings(12345, "env-hash", ["+111"]),
            )
            self.assertEqual(
                json.loads(config.read_text(encoding="utf-8")),
                {"accounts": ["+111"]},
            )

    def test_missing_env_has_clear_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ConfigurationError, r"No \.env file"):
                load_settings(
                    root / "config.json",
                    root / "vars.txt",
                    root / ".env",
                )

    def test_missing_configuration_has_clear_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = root / ".env"
            self.write_env(env)
            with self.assertRaisesRegex(ConfigurationError, "Run manager.py"):
                load_settings(
                    root / "missing.json",
                    root / "missing-vars.txt",
                    env,
                )


class PhoneNormalizationTests(unittest.TestCase):
    def test_german_formats_become_e164(self):
        expected = "+4915112345678"
        for raw in (
            "+49 151 12345678",
            "+49 (0) 151 12345678",
            "0049 151 12345678",
            "0151 12345678",
            "151 12345678",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone(raw), expected)

    def test_international_numbers_are_preserved(self):
        self.assertEqual(normalize_phone("+675 8266 1137"), "+67582661137")
        self.assertEqual(normalize_phone("+1 11"), "+111")

    def test_validation_accepts_german_formats(self):
        self.assertIsNone(validate_phone("+4915112345678"))
        self.assertIsNone(validate_phone("0151 12345678"))
        self.assertIsNone(validate_phone("+49 (0) 151 12345678"))

    def test_validation_rejects_unusable_numbers(self):
        self.assertIsNotNone(validate_phone(""))
        self.assertIsNotNone(validate_phone("123"))
        self.assertIsNotNone(validate_phone("+0151123456789"))

    def test_german_landline_warning(self):
        self.assertIsNotNone(phone_warning("+49 5565 532938"))
        self.assertIsNotNone(phone_warning("+49 30 123456"))
        self.assertIsNone(phone_warning("+49 151 12345678"))
        self.assertIsNone(phone_warning("+49 176 12345678"))
        self.assertIsNone(phone_warning("+44 20 7946 0018"))


if __name__ == "__main__":
    unittest.main()
