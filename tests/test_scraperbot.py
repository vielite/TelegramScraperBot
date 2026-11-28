import csv
import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from telethon import errors, types

import scraperbot
import useradderbot


class ParticipantClient:
    def __init__(self, participants=(), participant_error=None):
        self.participants = participants
        self.participant_error = participant_error

    def iter_participants(self, group, aggressive=False):
        if self.participant_error is not None:
            raise self.participant_error
        return iter(self.participants)


class ForbiddenBasicChatClient(ParticipantClient):
    def __init__(self):
        super().__init__()
        self.iter_participants_calls = 0

    def __call__(self, request):
        return SimpleNamespace(
            full_chat=SimpleNamespace(
                participants=types.ChatParticipantsForbidden(chat_id=7)
            )
        )

    def iter_participants(self, group, aggressive=False):
        self.iter_participants_calls += 1
        return super().iter_participants(group, aggressive)


class FakeMessage:
    def __init__(
        self,
        sender_id,
        sender,
        date,
        *,
        resolved_sender=None,
    ):
        self.sender_id = sender_id
        self.sender = sender
        self.date = date
        self.resolved_sender = resolved_sender
        self.get_sender_calls = 0

    def get_sender(self):
        self.get_sender_calls += 1
        return self.resolved_sender


class HistoryClient:
    def __init__(self, messages):
        self.messages = messages
        self.requested_limit = object()

    def iter_messages(self, group, limit=None):
        self.requested_limit = limit
        return iter(self.messages)


class InterruptedHistoryClient(HistoryClient):
    def iter_messages(self, group, limit=None):
        self.requested_limit = limit

        def messages():
            yield self.messages[0]
            raise errors.FloodWaitError(None, capture=5)

        return messages()


class UnavailableHistoryClient(HistoryClient):
    def iter_messages(self, group, limit=None):
        self.requested_limit = limit
        raise errors.ChatAdminRequiredError(None)


class MemberExportTests(unittest.TestCase):
    def test_forbidden_basic_chat_preflight_skips_silent_empty_iterator(self):
        group = types.Chat(
            id=7,
            title="Private",
            photo=types.ChatPhotoEmpty(),
            participants_count=42,
            date=None,
            version=1,
        )
        client = ForbiddenBasicChatClient()

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "members.csv"
            output.write_text("existing export\n", encoding="utf-8")

            with patch("builtins.print"):
                result = scraperbot.export_members(
                    client,
                    group,
                    0,
                    output=output,
                )

            self.assertEqual(
                result,
                scraperbot.MemberExportResult(0, True, False),
            )
            self.assertEqual(client.iter_participants_calls, 0)
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "existing export\n",
            )

    def test_hidden_member_error_is_distinct_and_preserves_existing_export(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "members.csv"
            output.write_text("existing export\n", encoding="utf-8")
            client = ParticipantClient(
                participant_error=errors.ChatAdminRequiredError(None)
            )

            with patch("builtins.print"):
                result = scraperbot.export_members(
                    client,
                    SimpleNamespace(id=1, title="Private"),
                    0,
                    output=output,
                )

            self.assertEqual(
                result,
                scraperbot.MemberExportResult(0, True, False),
            )
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "existing export\n",
            )
            self.assertFalse(output.with_name("members.csv.part").exists())

    def test_silent_empty_member_list_triggers_fallback_and_preserves_export(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "members.csv"
            output.write_text("existing export\n", encoding="utf-8")

            with patch("builtins.print"):
                result = scraperbot.export_members(
                    ParticipantClient(),
                    SimpleNamespace(id=1, title="Private"),
                    0,
                    output=output,
                )

            self.assertEqual(
                result,
                scraperbot.MemberExportResult(0, True, False),
            )
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "existing export\n",
            )
            self.assertFalse(output.with_name("members.csv.part").exists())

    def test_known_participant_shortfall_marks_export_incomplete(self):
        participants = [
            SimpleNamespace(
                id=index,
                username=f"user{index}",
                access_hash=index,
                status=None,
                bot=False,
            )
            for index in range(1, 4)
        ]
        group = SimpleNamespace(id=1, title="Private")

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "members.csv"
            with (
                patch.object(
                    scraperbot,
                    "participant_list_info",
                    return_value=SimpleNamespace(count=5, unavailable=False),
                ),
                patch("builtins.print"),
            ):
                result = scraperbot.export_members(
                    ParticipantClient(participants),
                    group,
                    0,
                    output=output,
                )

        self.assertEqual(
            result,
            scraperbot.MemberExportResult(3, False, False),
        )
        self.assertEqual(result.current_member_ids, frozenset({1, 2, 3}))

    def test_complete_enumeration_ignores_filtered_out_bots(self):
        participants = [
            SimpleNamespace(
                id=1,
                username="alice",
                access_hash=1,
                status=None,
                bot=False,
            ),
            SimpleNamespace(
                id=2,
                username="helper",
                access_hash=2,
                status=None,
                bot=True,
            ),
        ]
        group = SimpleNamespace(id=1, title="Private")

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "members.csv"
            with (
                patch.object(
                    scraperbot,
                    "participant_list_info",
                    return_value=SimpleNamespace(count=2, unavailable=False),
                ),
                patch("builtins.print"),
            ):
                result = scraperbot.export_members(
                    ParticipantClient(participants),
                    group,
                    0,
                    output=output,
                )

        self.assertEqual(
            result,
            scraperbot.MemberExportResult(1, False, True),
        )
        self.assertEqual(result.current_member_ids, frozenset({1}))


class ObservedAuthorExportTests(unittest.TestCase):
    def test_observed_authors_are_unique_human_users_with_evidence(self):
        newer = datetime.datetime(2026, 7, 24, 12, tzinfo=datetime.timezone.utc)
        older = datetime.datetime(2026, 7, 20, 8, tzinfo=datetime.timezone.utc)
        alice = types.User(
            id=11,
            username="alice",
            access_hash=111,
            status=types.UserStatusOnline(expires=newer),
        )
        bot = types.User(id=12, username="helperbot", bot=True, access_hash=222)
        deleted = types.User(id=13, deleted=True, access_hash=333)
        bob = types.User(id=14, username="bob", access_hash=444)
        unresolved_first = FakeMessage(14, None, newer, resolved_sender=bob)
        unresolved_duplicate = FakeMessage(14, None, older, resolved_sender=None)
        messages = [
            FakeMessage(11, alice, newer),
            FakeMessage(11, alice, older),
            FakeMessage(12, bot, newer),
            FakeMessage(13, deleted, newer),
            FakeMessage(-10099, SimpleNamespace(id=99), newer),
            FakeMessage(None, None, newer),
            unresolved_first,
            unresolved_duplicate,
        ]
        client = HistoryClient(messages)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hidden_members.csv"
            with patch("builtins.print"):
                result = scraperbot.export_observed_authors(
                    client,
                    SimpleNamespace(id=1, title="Private"),
                    250,
                    output=output,
                )

            with output.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))

        self.assertEqual(client.requested_limit, 250)
        self.assertEqual(result.messages_scanned, len(messages))
        self.assertEqual(result.authors_written, 2)
        self.assertFalse(result.interrupted)
        self.assertEqual(len(rows), 2)
        rows_by_username = {row["username"]: row for row in rows}
        self.assertEqual(rows_by_username["alice"]["user_id"], "11")
        self.assertEqual(rows_by_username["alice"]["access_hash"], "111")
        self.assertEqual(rows_by_username["alice"]["authored_messages"], "2")
        self.assertEqual(
            rows_by_username["alice"]["first_observed"],
            older.isoformat(),
        )
        self.assertEqual(
            rows_by_username["alice"]["last_observed"],
            newer.isoformat(),
        )
        self.assertEqual(rows_by_username["bob"]["authored_messages"], "2")
        self.assertEqual(
            rows_by_username["alice"]["sources"],
            "message_author",
        )
        self.assertEqual(
            rows_by_username["alice"]["membership_status"],
            "observed_active",
        )
        self.assertEqual(unresolved_first.get_sender_calls, 1)
        self.assertEqual(unresolved_duplicate.get_sender_calls, 0)

    def test_minimal_user_access_hash_is_not_exported(self):
        observed_at = datetime.datetime(
            2026,
            7,
            24,
            tzinfo=datetime.timezone.utc,
        )
        minimal = types.User(
            id=21,
            username="partial",
            access_hash=999,
            min=True,
        )
        message = SimpleNamespace(
            sender_id=21,
            sender=minimal,
            date=observed_at,
        )

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hidden_members.csv"
            with patch("builtins.print"):
                scraperbot.export_observed_authors(
                    HistoryClient([message]),
                    SimpleNamespace(id=1, title="Private"),
                    10,
                    output=output,
                )
            with output.open(encoding="utf-8", newline="") as handle:
                row = next(csv.DictReader(handle))

        self.assertEqual(row["access_hash"], "")

    def test_flood_wait_preserves_partial_observed_export(self):
        observed_at = datetime.datetime(
            2026,
            7,
            24,
            tzinfo=datetime.timezone.utc,
        )
        alice = types.User(id=11, username="alice", access_hash=111)
        client = InterruptedHistoryClient(
            [FakeMessage(11, alice, observed_at)]
        )

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hidden_members.csv"
            with patch("builtins.print"):
                result = scraperbot.export_observed_authors(
                    client,
                    SimpleNamespace(id=1, title="Private"),
                    None,
                    output=output,
                )
            users = useradderbot.read_users(output)

        self.assertEqual(result.messages_scanned, 1)
        self.assertEqual(result.authors_written, 1)
        self.assertTrue(result.interrupted)
        self.assertFalse(result.history_unavailable)
        self.assertTrue(result.output_saved)
        self.assertEqual(users[0]["username"], "alice")

    def test_unavailable_history_preserves_existing_observed_export(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "hidden_members.csv"
            output.write_text("existing observed export\n", encoding="utf-8")
            with patch("builtins.print"):
                result = scraperbot.export_observed_authors(
                    UnavailableHistoryClient([]),
                    SimpleNamespace(id=1, title="Private"),
                    10,
                    output=output,
                )

            self.assertTrue(result.interrupted)
            self.assertTrue(result.history_unavailable)
            self.assertFalse(result.output_saved)
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "existing observed export\n",
            )

    def test_activity_filter_uses_last_authored_or_reaction_date(self):
        today = datetime.date(2026, 7, 24)
        user = types.User(id=11, username="alice")
        recent = scraperbot.ObservedAuthor(
            user=user,
            last_observed=datetime.datetime(2026, 7, 20),
            last_activity=datetime.datetime(2026, 7, 20),
        )
        old = scraperbot.ObservedAuthor(
            user=user,
            last_observed=datetime.datetime(2026, 6, 1),
            last_activity=datetime.datetime(2026, 6, 1),
        )
        service_only = scraperbot.ObservedAuthor(
            user=user,
            last_observed=datetime.datetime(2026, 7, 24),
            join_events=1,
        )

        self.assertTrue(scraperbot.include_observation(recent, 2, today))
        self.assertFalse(scraperbot.include_observation(old, 2, today))
        self.assertFalse(scraperbot.include_observation(recent, 4, today))
        self.assertTrue(scraperbot.include_observation(old, 4, today))
        self.assertFalse(
            scraperbot.include_observation(service_only, 1, today)
        )
        self.assertTrue(
            scraperbot.include_observation(service_only, 4, today)
        )


class SecondaryExportDefaultsTests(unittest.TestCase):
    def test_default_secondary_filename_is_hidden_members(self):
        self.assertEqual(
            scraperbot.HIDDEN_MEMBERS_FILE.name,
            "hidden_members.csv",
        )

    def test_ascii_scan_progress_shows_spinner_and_users_found(self):
        self.assertEqual(
            scraperbot.scan_progress_text(25, 7),
            "[/] Scanning user(s)... 7 user(s) found",
        )
        self.assertEqual(
            scraperbot.scan_progress_text(50, 12),
            "[-] Scanning user(s)... 12 user(s) found",
        )


class MainFallbackTests(unittest.TestCase):
    def setUp(self):
        licence = patch.object(scraperbot, "require_license")
        licence.start()
        self.addCleanup(licence.stop)
        self.client = Mock()
        self.group = SimpleNamespace(id=1, title="Private")
        self.settings = SimpleNamespace(
            accounts=["+111"],
            api_id=123,
            api_hash="hash",
        )

    def common_patches(self):
        return (
            patch.object(scraperbot, "clear_screen"),
            patch.object(scraperbot, "banner"),
            patch.object(scraperbot, "load_settings", return_value=self.settings),
            patch.object(scraperbot, "choose_account", return_value="+111"),
            patch.object(scraperbot, "TelegramClient", return_value=self.client),
            patch.object(scraperbot, "resolve_group", return_value=self.group),
            patch("builtins.print"),
        )

    def test_main_runs_secondary_scan_after_hidden_list_confirmation(self):
        observed_result = scraperbot.ObservedExportResult(25, 3)
        (
            clear_screen,
            banner,
            load_settings,
            choose_account,
            client_class,
            resolve_group,
            print_output,
        ) = self.common_patches()
        with (
            clear_screen,
            banner,
            load_settings,
            choose_account,
            client_class,
            resolve_group,
            print_output,
            patch(
                "builtins.input",
                side_effect=["Private", "0", "n", "y"],
            ) as input_mock,
            patch.object(
                scraperbot,
                "export_members",
                return_value=scraperbot.MemberExportResult(0, True),
            ),
            patch.object(
                scraperbot,
                "export_observed_authors",
                return_value=observed_result,
            ) as observed_export,
        ):
            result = scraperbot.main()

        self.assertEqual(result, 0)
        observed_export.assert_called_once_with(
            self.client,
            self.group,
            None,
            activity_choice=0,
            source_account="+111",
            verified_current_ids=frozenset(),
        )
        self.assertEqual(input_mock.call_count, 4)
        self.assertIn("[y/n]", input_mock.call_args_list[3].args[0])
        self.client.disconnect.assert_called_once_with()

    def test_main_does_not_scan_history_after_normal_member_export(self):
        (
            clear_screen,
            banner,
            load_settings,
            choose_account,
            client_class,
            resolve_group,
            print_output,
        ) = self.common_patches()
        with (
            clear_screen,
            banner,
            load_settings,
            choose_account,
            client_class,
            resolve_group,
            print_output,
            patch("builtins.input", side_effect=["Private", "0", "n"]),
            patch.object(
                scraperbot,
                "export_members",
                return_value=scraperbot.MemberExportResult(4, False),
            ),
            patch.object(scraperbot, "export_observed_authors") as observed_export,
        ):
            result = scraperbot.main()

        self.assertEqual(result, 0)
        observed_export.assert_not_called()
        self.client.disconnect.assert_called_once_with()

    def test_main_offers_hidden_scan_after_incomplete_member_export(self):
        observed_result = scraperbot.ObservedExportResult(25, 3)
        (
            clear_screen,
            banner,
            load_settings,
            choose_account,
            client_class,
            resolve_group,
            print_output,
        ) = self.common_patches()
        with (
            clear_screen,
            banner,
            load_settings,
            choose_account,
            client_class,
            resolve_group,
            print_output,
            patch(
                "builtins.input",
                side_effect=["Private", "0", "n", "y"],
            ) as input_mock,
            patch.object(
                scraperbot,
                "export_members",
                return_value=scraperbot.MemberExportResult(4, False, False),
            ),
            patch.object(
                scraperbot,
                "export_observed_authors",
                return_value=observed_result,
            ) as observed_export,
        ):
            result = scraperbot.main()

        self.assertEqual(result, 0)
        self.assertIn("[y/n]", input_mock.call_args_list[3].args[0])
        observed_export.assert_called_once_with(
            self.client,
            self.group,
            None,
            activity_choice=0,
            source_account="+111",
            verified_current_ids=frozenset(),
        )
        self.client.disconnect.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
