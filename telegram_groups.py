"""Resolve public and private Telegram group references."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlparse

from telethon import errors, functions, types


class GroupResolutionError(RuntimeError):
    """Raised when an account cannot access the requested Telegram group."""


@dataclass(frozen=True)
class ParticipantListInfo:
    count: int | None
    unavailable: bool = False


_TELEGRAM_HOSTS = {
    "t.me",
    "www.t.me",
    "telegram.me",
    "www.telegram.me",
}


def extract_invite_hash(reference: str) -> str | None:
    """Extract the hash from modern, legacy, or ``tg://`` invite links."""

    value = reference.strip()
    if not value:
        return None

    candidate = value
    if value.startswith(("t.me/", "telegram.me/", "www.t.me/", "www.telegram.me/")):
        candidate = "https://" + value

    parsed = urlparse(candidate)
    if parsed.scheme.lower() == "tg" and parsed.netloc.lower() == "join":
        invite_hash = parse_qs(parsed.query).get("invite", [""])[0]
        return unquote(invite_hash).strip() or None

    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if parsed.netloc.lower() not in _TELEGRAM_HOSTS:
        return None

    path = parsed.path.strip("/")
    if path.startswith("+"):
        return path[1:].split("/", 1)[0] or None
    if path.lower().startswith("joinchat/"):
        return path.split("/", 1)[1].split("/", 1)[0] or None
    return None


def _public_reference(reference: str) -> str:
    value = reference.strip()
    if value.startswith("@"):
        return value

    candidate = value
    if value.startswith(("t.me/", "telegram.me/", "www.t.me/", "www.telegram.me/")):
        candidate = "https://" + value
    parsed = urlparse(candidate)
    if (
        parsed.scheme.lower() in {"http", "https"}
        and parsed.netloc.lower() in _TELEGRAM_HOSTS
    ):
        path = parsed.path.strip("/")
        if path and "/" not in path and not path.startswith("+"):
            return "@" + path
    return value


def _entity_from_invite(client, invite_hash: str):
    try:
        updates = client(functions.messages.ImportChatInviteRequest(invite_hash))
    except errors.UserAlreadyParticipantError:
        try:
            preview = client(functions.messages.CheckChatInviteRequest(invite_hash))
        except errors.RPCError as exc:
            raise GroupResolutionError(
                f"Could not resolve the already-joined private group: {exc}"
            ) from exc
        chat = getattr(preview, "chat", None)
        if chat is not None:
            return chat
        raise GroupResolutionError(
            "This account is already a member, but Telegram did not return the group."
        )
    except errors.InviteRequestSentError as exc:
        raise GroupResolutionError(
            "The join request was sent for administrator approval; "
            "run the command again after it is approved."
        ) from exc
    except (errors.InviteHashExpiredError, errors.InviteHashInvalidError) as exc:
        raise GroupResolutionError(
            "The private-group invite link is invalid or expired."
        ) from exc
    except errors.RPCError as exc:
        raise GroupResolutionError(f"Telegram rejected the invite link: {exc}") from exc

    chats = getattr(updates, "chats", ())
    if not chats:
        raise GroupResolutionError(
            "Telegram accepted the invite, but did not return a group entity."
        )
    return chats[0]


def _joined_group_by_name(client, name: str):
    matches = []
    lowered = name.casefold()
    for dialog in client.iter_dialogs():
        if not getattr(dialog, "is_group", False):
            continue
        if str(getattr(dialog, "name", "")).casefold() == lowered:
            matches.append(dialog.entity)

    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise GroupResolutionError(
            "More than one joined group has that name. Use its username or invite link."
        )
    return None


def resolve_group(client, reference: str):
    """Resolve a public reference or join/resolve a private invite.

    A private group remains subject to Telegram's normal access controls: the
    account must already be a member or possess a valid invite link.
    """

    value = reference.strip()
    if not value:
        raise GroupResolutionError("The group reference cannot be empty.")

    invite_hash = extract_invite_hash(value)
    if invite_hash is not None:
        return _entity_from_invite(client, invite_hash)

    normalized = _public_reference(value)
    try:
        if normalized.lstrip("-").isdigit():
            return client.get_entity(int(normalized))
        return client.get_entity(normalized)
    except (ValueError, TypeError, errors.RPCError) as direct_error:
        try:
            joined = _joined_group_by_name(client, value)
        except errors.RPCError as dialog_error:
            raise GroupResolutionError(
                f"Telegram could not search this account's joined groups: {dialog_error}"
            ) from dialog_error
        if joined is not None:
            return joined
        raise GroupResolutionError(
            "Group not found. Enter a public username/link, a valid private invite "
            "link, a cached group ID, or the exact name of a joined private group."
        ) from direct_error


def join_group(client, reference: str):
    """Join a public/private group when needed and return its entity."""

    entity = resolve_group(client, reference)
    if isinstance(entity, types.Channel):
        try:
            client(functions.channels.JoinChannelRequest(entity))
        except errors.UserAlreadyParticipantError:
            pass
        except errors.RPCError as exc:
            raise GroupResolutionError(f"Could not join the group: {exc}") from exc
    return entity


def participant_list_info(client, group) -> ParticipantListInfo:
    """Return the participant count and whether this account can enumerate it."""

    try:
        if isinstance(group, types.Channel):
            full = client(functions.channels.GetFullChannelRequest(group))
            details = full.full_chat
            can_view = bool(getattr(details, "can_view_participants", False))
            return ParticipantListInfo(
                getattr(details, "participants_count", None),
                not can_view,
            )
        if isinstance(group, types.Chat):
            full = client(functions.messages.GetFullChatRequest(group.id))
            participants = getattr(full.full_chat, "participants", None)
            if isinstance(participants, types.ChatParticipantsForbidden):
                return ParticipantListInfo(
                    getattr(group, "participants_count", None),
                    True,
                )
            if isinstance(participants, types.ChatParticipants):
                return ParticipantListInfo(len(participants.participants))
    except errors.RPCError:
        return ParticipantListInfo(None)
    return ParticipantListInfo(None)


def participant_count(client, group) -> int | None:
    """Return a participant count for channels, supergroups, and basic chats."""

    return participant_list_info(client, group).count
