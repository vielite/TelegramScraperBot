import csv
import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from telethon import errors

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


class CsvCompatibilityTests(unittest.TestCase):
    def test_enriched_evidence_csv_is_read_and_preserved(self):
        row = {
            "username": "alice",
            "user_id": "11",
            "access_hash": "111",
            "group": "source",
            "group_id": "1",
            "status": "",
            "authored_messages": "2",
            "join_events": "1",
            "reaction_messages": "3",
            "leave_events": "0",
            "last_membership_event": "2026-07-24T12:00:00+00:00",
            "last_membership_event_type": "service_join",
            "first_observed": "2026-07-20T12:00:00+00:00",
            "last_observed": "2026-07-24T12:00:00+00:00",
            "sources": "message_author;reaction;service_join",
            "source_account": "+111",
            "membership_status": "historically_joined",
        }

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "hidden_members.csv"
            with source.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=useradderbot.EVIDENCE_CSV_FIELDS,
                )
                writer.writeheader()
                writer.writerow(row)

            users = useradderbot.read_users(source)
            rewritten = Path(directory) / "rewritten.csv"
            useradderbot.write_users(rewritten, users)
            with rewritten.open(encoding="utf-8", newline="") as handle:
                rewritten_row = next(csv.DictReader(handle))

        self.assertEqual(users[0]["user_id"], "11")
        self.assertEqual(rewritten_row, row)

    def test_legacy_csv_remains_legacy_when_rewritten(self):
        users = [
            {
                "username": "alice",
                "user_id": "11",
                "access_hash": "111",
                "group": "source",
                "group_id": "1",
                "status": "",
            }
        ]

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "members.csv"
            useradderbot.write_users(output, users)
            with output.open(encoding="utf-8", newline="") as handle:
                rows = csv.DictReader(handle)
                fieldnames = rows.fieldnames
                loaded = list(rows)

        self.assertEqual(fieldnames, useradderbot.CSV_FIELDS)
        self.assertEqual(loaded[0]["user id"], "11")


class AddMembersPacingTests(unittest.TestCase):
    @staticmethod
    def _users() -> list[dict[str, str]]:
        return [
            {
                "username": f"user{index}",
                "user_id": str(index),
                "access_hash": str(index * 10),
                "group": "source",
                "group_id": "1",
                "status": "",
            }
            for index in range(2)
        ]

    def test_no_post_add_wait_after_last_user(self):
        users = self._users()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "batch.csv"
            useradderbot.write_users(source, users)
            with (
                patch.object(useradderbot, "input_user", return_value="target"),
                patch.object(useradderbot, "invite_user"),
                patch.object(useradderbot, "ADD_DELAY_SECONDS", 999),
                patch.object(useradderbot, "ADD_BATCH_DELAY_SECONDS", 0),
                patch.object(useradderbot, "save_remaining"),
                patch("useradderbot.time.sleep") as sleep,
                patch("builtins.print"),
            ):
                added = useradderbot.add_members(Mock(), Mock(), users, source)

        self.assertEqual(added, 2)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [999])

    def test_interrupt_during_post_add_wait_excludes_added_user(self):
        users = self._users()
        saved_remaining = []

        def record_save(_source, remaining):
            saved_remaining.append([row["user_id"] for row in remaining])

        with (
            patch.object(useradderbot, "input_user", return_value="target"),
            patch.object(useradderbot, "invite_user"),
            patch.object(useradderbot, "ADD_DELAY_SECONDS", 999),
            patch.object(useradderbot, "ADD_BATCH_DELAY_SECONDS", 0),
            patch.object(useradderbot, "save_remaining", side_effect=record_save),
            patch("useradderbot.time.sleep", side_effect=KeyboardInterrupt),
            patch("builtins.print"),
        ):
            added = useradderbot.add_members(
                Mock(),
                Mock(),
                users,
                Path("batch.csv"),
            )

        self.assertEqual(added, 1)
        self.assertEqual(saved_remaining[-1], [users[1]["user_id"]])

    def test_premium_flood_wait_preserves_remaining_rows(self):
        users = self._users()
        saved_remaining = []

        def record_save(_source, remaining):
            saved_remaining.append([row["user_id"] for row in remaining])

        with (
            patch.object(useradderbot, "input_user", return_value="target"),
            patch.object(
                useradderbot,
                "invite_user",
                side_effect=errors.FloodPremiumWaitError(None, capture=5),
            ),
            patch.object(useradderbot, "ADD_DELAY_SECONDS", 0),
            patch.object(useradderbot, "ADD_BATCH_DELAY_SECONDS", 0),
            patch.object(useradderbot, "save_remaining", side_effect=record_save),
            patch("builtins.print"),
        ):
            added = useradderbot.add_members(
                Mock(),
                Mock(),
                users,
                Path("batch.csv"),
            )

        self.assertEqual(added, 0)
        self.assertEqual(
            saved_remaining[-1],
            [user["user_id"] for user in users],
        )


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
                patch.object(
                    useradderbot,
                    "prompt_positive_int",
                    return_value=3,
                ) as prompt_count,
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
            self.assertEqual(prompt_count.call_args.kwargs["maximum"], 8)


if __name__ == "__main__":
    unittest.main()
