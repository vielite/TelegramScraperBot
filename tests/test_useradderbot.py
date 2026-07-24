import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import useradderbot
from account_store import TelegramSettings
from useradderbot import (
    input_user,
    parse_account_selection,
    prompt_positive_int,
)


class InputUserTests(unittest.TestCase):
    def test_cached_id_is_used_without_username(self):
        user = {
            "username": "",
            "user_id": "123",
            "access_hash": "456",
            "group": "source",
            "group_id": "1",
        }
        client = Mock()
        client.get_input_entity.return_value = "cached-user"

        result = input_user(client, user)

        self.assertEqual(result, "cached-user")
        client.get_input_entity.assert_called_once_with(123)


class MenuInputTests(unittest.TestCase):
    def test_account_count_is_limited_to_configured_accounts(self):
        with (
            patch("builtins.input", side_effect=["0", "four", "5", "2"]),
            patch("builtins.print"),
        ):
            result = prompt_positive_int("count: ", maximum=3)

        self.assertEqual(result, 2)

    def test_specific_phone_numbers_can_be_selected(self):
        accounts = ["+111", "+222", "+333"]

        selected = parse_account_selection("3,1,3", accounts)

        self.assertEqual(selected, ["+333", "+111"])

    def test_all_selects_every_phone_number(self):
        accounts = ["+111", "+222", "+333"]

        self.assertEqual(parse_account_selection("all", accounts), accounts)

    def test_invalid_phone_selection_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "outside the range"):
            parse_account_selection("4", ["+111", "+222", "+333"])

    def test_operation_uses_selected_accounts_and_batch_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "members.csv"
            job = root / "job"
            job.mkdir()
            users = [
                {
                    "username": f"user{index}",
                    "user_id": str(index),
                    "access_hash": str(index * 10),
                    "group": "source",
                    "group_id": "1",
                    "status": "",
                }
                for index in range(8)
            ]
            useradderbot.write_users(source, users)
            settings = TelegramSettings(
                123,
                "shared-hash",
                ["+111", "+222", "+333"],
            )
            captured_assignments = []

            def launch(assignments, references):
                captured_assignments.extend(assignments)
                return [assignment.phone for assignment in assignments], []

            with (
                patch.object(useradderbot, "load_settings", return_value=settings),
                patch.object(useradderbot, "prompt_csv_path", return_value=source),
                patch.object(
                    useradderbot,
                    "prompt_account_selection",
                    return_value=["+111", "+222"],
                ),
                patch.object(useradderbot, "prompt_positive_int", return_value=3),
                patch(
                    "builtins.input",
                    side_effect=["destination", "y"],
                ),
                patch.object(
                    useradderbot,
                    "prepare_accounts",
                    return_value=(
                        ["+111", "+222"],
                        {"+111": "-1001", "+222": "-1001"},
                    ),
                ),
                patch.object(
                    useradderbot,
                    "create_job_directory",
                    return_value=job,
                ),
                patch.object(useradderbot, "launch_workers", side_effect=launch),
                patch.object(useradderbot, "rotate_accounts"),
                patch("builtins.print"),
            ):
                result = useradderbot.run_operation()

            self.assertTrue(result)
            self.assertEqual(
                [len(assignment.users) for assignment in captured_assignments],
                [3, 3],
            )
            self.assertEqual(len(useradderbot.read_users(source)), 2)
            self.assertEqual(
                len(useradderbot.read_users(job / "source_backup.csv")),
                8,
            )


if __name__ == "__main__":
    unittest.main()
