import csv
import datetime
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telethon import errors, functions, types

import scraperbot


NOW = datetime.datetime(2026, 7, 25, 12, tzinfo=datetime.timezone.utc)
GROUP = SimpleNamespace(id=77, title="Private")
INPUT_GROUP = types.InputPeerChannel(77, 777)
REACTION = types.ReactionEmoji("👍")


def human(user_id, username):
    return types.User(
        id=user_id,
        username=username,
        access_hash=user_id * 100,
    )


def service_message(
    message_id,
    observed_at,
    sender,
    action,
    *,
    action_entities=(),
):
    message = types.MessageService(
        id=message_id,
        peer_id=types.PeerChannel(GROUP.id),
        date=observed_at,
        from_id=types.PeerUser(sender.id),
        action=action,
    )
    message._sender = sender
    message._action_entities = list(action_entities)
    return message


def reaction_message(
    message_id=501,
    *,
    can_see_list=True,
    sender=None,
    observed_at=NOW,
):
    message = types.Message(
        id=message_id,
        peer_id=types.PeerChannel(GROUP.id),
        date=observed_at,
        message="visible",
        from_id=types.PeerUser(sender.id) if sender is not None else None,
        reactions=types.MessageReactions(
            results=[
                types.ReactionCount(
                    reaction=REACTION,
                    count=1,
                )
            ],
            can_see_list=can_see_list,
        ),
    )
    if sender is not None:
        message._sender = sender
    return message


def peer_reaction(peer, *, observed_at=NOW):
    return types.MessagePeerReaction(
        peer_id=peer,
        date=observed_at,
        reaction=REACTION,
    )


def reaction_page(
    *reactions,
    users=(),
    chats=(),
    next_offset=None,
):
    return types.messages.MessageReactionsList(
        count=len(reactions),
        reactions=list(reactions),
        chats=list(chats),
        users=list(users),
        next_offset=next_offset,
    )


class EvidenceClient:
    def __init__(self, messages, reaction_outcomes=()):
        self.messages = list(messages)
        self.reaction_outcomes = list(reaction_outcomes)
        self.requests = []
        self.requested_limit = object()
        self.input_entity_calls = 0

    def iter_messages(self, group, limit=None):
        self.requested_limit = limit
        return iter(self.messages)

    def get_input_entity(self, group):
        self.input_entity_calls += 1
        return INPUT_GROUP

    def __call__(self, request):
        self.requests.append(request)
        if not self.reaction_outcomes:
            raise AssertionError("unexpected reaction-list request")
        outcome = self.reaction_outcomes.pop(0)
        if outcome == "broadcast_forbidden":
            raise errors.BroadcastForbiddenError(request)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def export_rows(client, **kwargs):
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "hidden_members.csv"
        with patch("builtins.print"):
            result = scraperbot.export_observed_authors(
                client,
                GROUP,
                None,
                output=output,
                **kwargs,
            )
        with output.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    return result, rows


class ServiceEvidenceTests(unittest.TestCase):
    def test_all_supported_service_actions_use_the_correct_user_target(self):
        admin = human(900, "admin")
        inviter = human(901, "inviter")
        added = human(11, "added")
        removed = human(12, "removed")
        link_joiner = human(13, "link_joiner")
        request_joiner = human(14, "request_joiner")

        messages = [
            service_message(
                4,
                NOW,
                admin,
                types.MessageActionChatDeleteUser(removed.id),
                action_entities=[removed],
            ),
            service_message(
                3,
                NOW - datetime.timedelta(minutes=1),
                request_joiner,
                types.MessageActionChatJoinedByRequest(),
            ),
            service_message(
                2,
                NOW - datetime.timedelta(minutes=2),
                link_joiner,
                types.MessageActionChatJoinedByLink(inviter.id),
                action_entities=[inviter],
            ),
            service_message(
                1,
                NOW - datetime.timedelta(minutes=3),
                admin,
                types.MessageActionChatAddUser([added.id, removed.id]),
                action_entities=[added, removed],
            ),
        ]

        result, rows = export_rows(EvidenceClient(messages))
        rows_by_id = {int(row["user_id"]): row for row in rows}

        self.assertEqual(result.messages_scanned, 4)
        self.assertEqual(set(rows_by_id), {11, 12, 13, 14})
        self.assertNotIn(admin.id, rows_by_id)
        self.assertNotIn(inviter.id, rows_by_id)

        self.assertEqual(rows_by_id[11]["join_events"], "1")
        self.assertEqual(
            rows_by_id[11]["last_membership_event_type"],
            "service_add",
        )
        self.assertEqual(
            rows_by_id[11]["membership_status"],
            "historically_joined",
        )

        self.assertEqual(rows_by_id[12]["join_events"], "1")
        self.assertEqual(rows_by_id[12]["leave_events"], "1")
        self.assertEqual(
            rows_by_id[12]["last_membership_event_type"],
            "service_remove",
        )
        self.assertEqual(
            rows_by_id[12]["membership_status"],
            "left_or_removed",
        )

        for user_id in (13, 14):
            self.assertEqual(rows_by_id[user_id]["join_events"], "1")
            self.assertEqual(
                rows_by_id[user_id]["last_membership_event_type"],
                "service_join",
            )
            self.assertEqual(
                rows_by_id[user_id]["membership_status"],
                "historically_joined",
            )

    def test_join_events_with_known_bot_or_deleted_senders_are_skipped(self):
        bot = types.User(id=15, username="helper", bot=True)
        deleted = types.User(id=16, deleted=True)
        messages = [
            service_message(
                2,
                NOW,
                bot,
                types.MessageActionChatJoinedByLink(900),
            ),
            service_message(
                1,
                NOW - datetime.timedelta(minutes=1),
                deleted,
                types.MessageActionChatJoinedByRequest(),
            ),
        ]

        _, rows = export_rows(EvidenceClient(messages))

        self.assertEqual(rows, [])

    def test_newest_membership_event_wins_regardless_of_iteration_order(self):
        admin = human(900, "admin")
        left_last = human(21, "left_last")
        rejoined = human(22, "rejoined")
        old = NOW - datetime.timedelta(days=2)
        new = NOW - datetime.timedelta(days=1)

        messages = [
            service_message(
                1,
                old,
                left_last,
                types.MessageActionChatJoinedByRequest(),
            ),
            service_message(
                4,
                new,
                rejoined,
                types.MessageActionChatJoinedByRequest(),
            ),
            service_message(
                3,
                new,
                admin,
                types.MessageActionChatDeleteUser(left_last.id),
                action_entities=[left_last],
            ),
            service_message(
                2,
                old,
                admin,
                types.MessageActionChatDeleteUser(rejoined.id),
                action_entities=[rejoined],
            ),
        ]

        _, rows = export_rows(EvidenceClient(messages))
        rows_by_id = {int(row["user_id"]): row for row in rows}

        self.assertEqual(
            rows_by_id[left_last.id]["membership_status"],
            "left_or_removed",
        )
        self.assertEqual(
            rows_by_id[rejoined.id]["membership_status"],
            "historically_joined",
        )


class ReactionEvidenceTests(unittest.TestCase):
    def test_visible_reactions_paginate_and_deduplicate_each_message(self):
        alice = human(31, "alice")
        bob = human(32, "bob")
        first_page = reaction_page(
            peer_reaction(types.PeerUser(alice.id)),
            users=[alice],
            next_offset="page-2",
        )
        second_page = reaction_page(
            peer_reaction(types.PeerUser(alice.id)),
            peer_reaction(types.PeerUser(bob.id)),
            users=[alice, bob],
        )
        client = EvidenceClient(
            [reaction_message()],
            [first_page, second_page],
        )

        result, rows = export_rows(client)
        rows_by_id = {int(row["user_id"]): row for row in rows}

        self.assertEqual(set(rows_by_id), {alice.id, bob.id})
        self.assertEqual(rows_by_id[alice.id]["reaction_messages"], "1")
        self.assertEqual(rows_by_id[bob.id]["reaction_messages"], "1")
        self.assertEqual(result.reaction_messages_scanned, 1)
        self.assertEqual(result.reaction_pages_scanned, 2)
        self.assertEqual(len(client.requests), 2)
        self.assertTrue(
            all(
                isinstance(
                    request,
                    functions.messages.GetMessageReactionsListRequest,
                )
                for request in client.requests
            )
        )
        self.assertEqual(
            [request.offset for request in client.requests],
            [None, "page-2"],
        )
        self.assertEqual(
            [request.limit for request in client.requests],
            [scraperbot.REACTION_PAGE_SIZE] * 2,
        )
        self.assertTrue(all(request.reaction is None for request in client.requests))

    def test_repeated_next_offset_stops_pagination(self):
        alice = human(31, "alice")
        pages = [
            reaction_page(
                peer_reaction(types.PeerUser(alice.id)),
                users=[alice],
                next_offset="loop",
            ),
            reaction_page(
                peer_reaction(types.PeerUser(alice.id)),
                users=[alice],
                next_offset="loop",
            ),
        ]
        client = EvidenceClient([reaction_message()], pages)

        result, rows = export_rows(client)

        self.assertEqual(len(client.requests), 2)
        self.assertEqual(result.reaction_pages_scanned, 2)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["reaction_messages"], "1")

    def test_only_concrete_human_user_reactors_are_exported(self):
        alice = human(31, "alice")
        bot = types.User(
            id=32,
            username="helperbot",
            access_hash=3200,
            bot=True,
        )
        deleted = types.User(id=33, access_hash=3300, deleted=True)
        send_as = types.Channel(
            id=99,
            title="send-as",
            photo=types.ChatPhotoEmpty(),
            date=None,
            broadcast=True,
            access_hash=9900,
        )
        page = reaction_page(
            peer_reaction(types.PeerUser(alice.id)),
            peer_reaction(types.PeerUser(bot.id)),
            peer_reaction(types.PeerUser(deleted.id)),
            peer_reaction(types.PeerChannel(send_as.id)),
            peer_reaction(types.PeerUser(404)),
            users=[alice, bot, deleted],
            chats=[send_as],
        )

        _, rows = export_rows(
            EvidenceClient([reaction_message()], [page])
        )

        self.assertEqual([row["user_id"] for row in rows], [str(alice.id)])

    def test_hidden_reaction_list_makes_no_request(self):
        client = EvidenceClient(
            [reaction_message(can_see_list=False)],
        )

        result, rows = export_rows(client)

        self.assertEqual(client.requests, [])
        self.assertEqual(client.input_entity_calls, 0)
        self.assertEqual(rows, [])
        self.assertEqual(result.reaction_messages_scanned, 0)
        self.assertTrue(result.reaction_visibility_limited)

    def test_broadcast_forbidden_is_nonfatal_and_preserves_authors(self):
        alice = human(31, "alice")
        bob = human(32, "bob")
        client = EvidenceClient(
            [
                reaction_message(sender=alice),
                reaction_message(message_id=502, sender=bob),
            ],
            ["broadcast_forbidden"],
        )

        result, rows = export_rows(client)
        rows_by_id = {int(row["user_id"]): row for row in rows}

        self.assertEqual(set(rows_by_id), {alice.id, bob.id})
        self.assertEqual(len(client.requests), 1)
        self.assertEqual(result.messages_scanned, 2)
        self.assertFalse(result.interrupted)
        self.assertTrue(result.reaction_visibility_limited)
        self.assertEqual(rows_by_id[alice.id]["authored_messages"], "1")
        self.assertEqual(rows_by_id[bob.id]["authored_messages"], "1")
        self.assertEqual(
            rows_by_id[alice.id]["membership_status"],
            "observed_active",
        )


class EvidenceMetadataTests(unittest.TestCase):
    def test_source_account_and_verified_current_member_are_exported(self):
        alice = human(31, "alice")
        client = EvidenceClient([reaction_message(sender=alice)])
        client.messages[0].reactions = None

        _, rows = export_rows(
            client,
            source_account="+2348012345678",
            verified_current_ids={alice.id},
        )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_account"], "+2348012345678")
        self.assertEqual(
            rows[0]["membership_status"],
            "current_member_verified",
        )
        self.assertEqual(
            set(rows[0]["sources"].split(";")),
            {"direct_member_list", "message_author"},
        )


if __name__ == "__main__":
    unittest.main()
