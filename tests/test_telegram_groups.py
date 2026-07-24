import unittest
from types import SimpleNamespace

from telethon import errors, functions, types as tl_types

from telegram_groups import (
    ParticipantListInfo,
    extract_invite_hash,
    participant_list_info,
    resolve_group,
)


class InviteHashTests(unittest.TestCase):
    def test_modern_invite_link(self):
        self.assertEqual(
            extract_invite_hash("https://t.me/+AbC_123"),
            "AbC_123",
        )

    def test_legacy_invite_link(self):
        self.assertEqual(
            extract_invite_hash("telegram.me/joinchat/AbC_123"),
            "AbC_123",
        )

    def test_tg_invite_link(self):
        self.assertEqual(
            extract_invite_hash("tg://join?invite=AbC_123"),
            "AbC_123",
        )

    def test_public_link_is_not_an_invite(self):
        self.assertIsNone(extract_invite_hash("https://t.me/public_group"))


class FakeClient:
    def __init__(self):
        self.requests = []
        self.entity_argument = None
        self.dialogs = []

    def __call__(self, request):
        self.requests.append(request)
        return SimpleNamespace(chats=[SimpleNamespace(id=42, title="Private")])

    def get_entity(self, argument):
        self.entity_argument = argument
        return SimpleNamespace(id=7, title="Public")

    def iter_dialogs(self):
        return iter(self.dialogs)


class GroupResolutionTests(unittest.TestCase):
    def test_private_invite_is_imported(self):
        client = FakeClient()

        group = resolve_group(client, "https://t.me/+secret")

        self.assertEqual(group.title, "Private")
        self.assertIsInstance(
            client.requests[0],
            functions.messages.ImportChatInviteRequest,
        )
        self.assertEqual(client.requests[0].hash, "secret")

    def test_public_link_resolves_as_username(self):
        client = FakeClient()

        resolve_group(client, "https://t.me/example_group")

        self.assertEqual(client.entity_argument, "@example_group")

    def test_exact_joined_group_name_is_supported(self):
        client = FakeClient()
        client.get_entity = lambda argument: (_ for _ in ()).throw(ValueError())
        expected = SimpleNamespace(id=99, title="Private Team")
        client.dialogs = [
            SimpleNamespace(
                is_group=True,
                name="Private Team",
                entity=expected,
            )
        ]

        group = resolve_group(client, "Private Team")

        self.assertIs(group, expected)

    def test_already_joined_invite_uses_invite_preview(self):
        expected = SimpleNamespace(id=99, title="Private Team")

        class AlreadyJoinedClient(FakeClient):
            def __call__(self, request):
                if isinstance(request, functions.messages.ImportChatInviteRequest):
                    raise errors.UserAlreadyParticipantError(request)
                return SimpleNamespace(chat=expected)

        group = resolve_group(AlreadyJoinedClient(), "https://t.me/+secret")

        self.assertIs(group, expected)


class ParticipantListInfoTests(unittest.TestCase):
    def test_forbidden_basic_chat_participants_are_reported_as_unavailable(self):
        group = tl_types.Chat(
            id=7,
            title="Private",
            photo=tl_types.ChatPhotoEmpty(),
            participants_count=42,
            date=None,
            version=1,
        )
        client = lambda request: SimpleNamespace(
            full_chat=SimpleNamespace(
                participants=tl_types.ChatParticipantsForbidden(chat_id=7)
            )
        )

        info = participant_list_info(client, group)

        self.assertEqual(info, ParticipantListInfo(42, True))

    def test_hidden_channel_without_view_rights_is_reported_as_unavailable(self):
        group = tl_types.Channel(
            id=8,
            title="Private",
            photo=tl_types.ChatPhotoEmpty(),
            date=None,
            megagroup=True,
        )
        client = lambda request: SimpleNamespace(
            full_chat=SimpleNamespace(
                participants_count=100,
                participants_hidden=True,
                can_view_participants=None,
            )
        )

        info = participant_list_info(client, group)

        self.assertEqual(info, ParticipantListInfo(100, True))

    def test_hidden_channel_admin_can_still_view_participants(self):
        group = tl_types.Channel(
            id=8,
            title="Private",
            photo=tl_types.ChatPhotoEmpty(),
            date=None,
            megagroup=True,
        )
        client = lambda request: SimpleNamespace(
            full_chat=SimpleNamespace(
                participants_count=100,
                participants_hidden=True,
                can_view_participants=True,
            )
        )

        info = participant_list_info(client, group)

        self.assertEqual(info, ParticipantListInfo(100, False))

    def test_channel_without_view_rights_is_unavailable_even_if_not_hidden(self):
        group = tl_types.Channel(
            id=8,
            title="Private",
            photo=tl_types.ChatPhotoEmpty(),
            date=None,
            megagroup=True,
        )
        client = lambda request: SimpleNamespace(
            full_chat=SimpleNamespace(
                participants_count=100,
                participants_hidden=False,
                can_view_participants=None,
            )
        )

        info = participant_list_info(client, group)

        self.assertEqual(info, ParticipantListInfo(100, True))

    def test_accessible_basic_chat_uses_participant_container_not_count(self):
        group = tl_types.Chat(
            id=7,
            title="Private",
            photo=tl_types.ChatPhotoEmpty(),
            participants_count=0,
            date=None,
            version=1,
        )
        client = lambda request: SimpleNamespace(
            full_chat=SimpleNamespace(
                participants=tl_types.ChatParticipants(
                    chat_id=7,
                    participants=[],
                    version=1,
                )
            )
        )

        info = participant_list_info(client, group)

        self.assertEqual(info, ParticipantListInfo(0, False))


if __name__ == "__main__":
    unittest.main()
