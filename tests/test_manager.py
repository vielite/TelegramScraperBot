import unittest
from unittest.mock import patch

import manager


class ManagerAccountTests(unittest.TestCase):
    def test_accounts_use_env_loaded_credentials_without_prompt(self):
        env_settings = manager.TelegramSettings(
            api_id=123,
            api_hash="env-hash",
            accounts=[],
        )
        with (
            patch.object(
                manager,
                "load_settings",
                return_value=env_settings,
            ) as settings_loader,
            patch.object(manager, "save_settings"),
            patch.object(manager, "TelegramClient") as client_class,
            patch.object(manager, "pause"),
            patch(
                "builtins.input",
                side_effect=["+111", "y", "+222", "n"],
            ),
        ):
            settings = manager.add_accounts(None)

        self.assertEqual(settings.accounts, ["+111", "+222"])
        self.assertEqual(settings.api_id, 123)
        self.assertEqual(settings.api_hash, "env-hash")
        settings_loader.assert_called_once_with(required=False)
        self.assertEqual(client_class.call_count, 2)


if __name__ == "__main__":
    unittest.main()
