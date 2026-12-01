from __future__ import annotations

import csv
import datetime
import os
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path
from time import sleep

import pyfiglet
from colorama import Fore, init
from telethon import errors, functions, types
from telethon.sync import TelegramClient
from telethon.tl.types import (
    ChannelParticipantsAdmins,
    UserStatusLastMonth,
    UserStatusLastWeek,
    UserStatusOffline,
    UserStatusOnline,
    UserStatusRecently,
)

from account_store import ConfigurationError, load_settings
from telegram_auth import authorize
from telegram_groups import GroupResolutionError, participant_list_info, resolve_group


init()

lg = Fore.LIGHTGREEN_EX
rs = Fore.RESET
r = Fore.RED
w = Fore.WHITE
cy = Fore.CYAN

info = lg + "(" + w + "i" + lg + ")" + rs
error = lg + "(" + r + "!" + lg + ")" + rs
INPUT = lg + "(" + cy + "~" + lg + ")" + rs
colors = [lg, w, r, cy]

PROJECT_ROOT = Path(__file__).resolve().parent
SESSIONS_DIR = PROJECT_ROOT / "sessions"
MEMBERS_DIR = PROJECT_ROOT / "members"
MEMBERS_FILE = MEMBERS_DIR / "members.csv"
HIDDEN_MEMBERS_FILE = MEMBERS_DIR / "hidden_members.csv"
SCAN_FRAMES = ("[|]", "[/]", "[-]", "[\\]")
SCAN_PROGRESS_INTERVAL = 25
MEMBER_FIELDS = [
    "username",
    "user id",
    "access hash",
    "group",
    "group id",
    "status",
]
OBSERVED_EVIDENCE_FIELDS = [
    "username",
    "user_id",
    "access_hash",
    "group",
    "group_id",
    "status",
    "authored_messages",
    "join_events",
    "reaction_messages",
    "leave_events",
    "last_membership_event",
    "last_membership_event_type",
    "first_observed",
    "last_observed",
    "sources",
    "source_account",
    "membership_status",
]
REACTION_PAGE_SIZE = 100


@dataclass(frozen=True)
class MemberExportResult:
    written: int
    list_unavailable: bool = False
    complete: bool = True
    current_member_ids: frozenset[int] = field(
        default_factory=frozenset,
        compare=False,
        repr=False,
    )


@dataclass(frozen=True)
class ObservedExportResult:
    messages_scanned: int
    authors_written: int
    interrupted: bool = False
    history_unavailable: bool = False
    output_saved: bool = True
    reaction_messages_scanned: int = 0
    reaction_pages_scanned: int = 0
    reaction_visibility_limited: bool = False


@dataclass
class ObservedAuthor:
    user: types.User | None = None
    user_id: int | None = None
    authored_messages: int = 0
    join_events: int = 0
    reaction_messages: int = 0
    leave_events: int = 0
    first_observed: datetime.datetime | None = None
    last_observed: datetime.datetime | None = None
    last_activity: datetime.datetime | None = None
    last_membership_event: datetime.datetime | None = None
    last_membership_event_type: str = ""
    last_membership_message_id: int = 0
    sources: set[str] = field(default_factory=set)
    source_account: str = ""
    current_member_verified: bool = False

    def __post_init__(self) -> None:
        if self.user_id is None and self.user is not None:
            self.user_id = self.user.id

    @property
    def message_count(self) -> int:
        """Backward-compatible alias for the old observed-author field."""

        return self.authored_messages


def banner() -> None:
    figure = pyfiglet.Figlet(font="slant")
    print(random.choice(colors) + figure.renderText("Telegram") + rs)


def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def session_name(phone: str) -> str:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return str(SESSIONS_DIR / phone)


def choose_account(accounts: list[str]) -> str:
    print(f"{INPUT}{cy} Choose an account to scrape members\n")
    for index, phone in enumerate(accounts):
        print(f"{lg}({w}{index}{lg}) {phone}")

    try:
        selected = int(input(f"\n{INPUT}{cy} Enter choice: "))
        if selected < 0:
            raise IndexError
        return accounts[selected]
    except (ValueError, IndexError) as exc:
        raise ValueError("Invalid account selection.") from exc


def active_within(member, days: int, today: datetime.date) -> bool:
    status = member.status
    if isinstance(status, (UserStatusOnline, UserStatusRecently)):
        return True
    if isinstance(status, UserStatusLastWeek):
        return days >= 7
    if isinstance(status, UserStatusLastMonth):
        return days >= 30
    if isinstance(status, UserStatusOffline):
        earliest = today - datetime.timedelta(days=days - 1)
        return earliest <= status.was_online.date() <= today
    return False


def include_member(member, choice: int, today: datetime.date) -> bool:
    if choice == 0:
        return True
    if choice == 1:
        return active_within(member, 2, today)
    if choice == 2:
        return active_within(member, 7, today)
    if choice == 3:
        return active_within(member, 30, today)
    if choice == 4:
        return not active_within(member, 30, today)
    return False


def status_value(member) -> object:
    status = getattr(member, "status", None)
    if isinstance(status, UserStatusOffline):
        return status.was_online
    return type(status).__name__ if status is not None else ""


def member_row(group, member) -> list[object]:
    access_hash = getattr(member, "access_hash", None)
    if getattr(member, "min", False):
        access_hash = None
    return [
        getattr(member, "username", None) or "",
        member.id,
        access_hash or "",
        group.title,
        group.id,
        status_value(member),
    ]


def write_member(writer: csv.writer, group, member) -> None:
    writer.writerow(member_row(group, member))


def _is_human_user(user: object) -> bool:
    return (
        isinstance(user, types.User)
        and not getattr(user, "bot", False)
        and not getattr(user, "deleted", False)
    )


def _normalized_time(
    value: datetime.datetime | None,
) -> datetime.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc)


def _user_quality(user: types.User | None) -> tuple[int, int, int, int]:
    if not _is_human_user(user):
        return (0, 0, 0, 0)
    return (
        int(not getattr(user, "min", False)),
        int(getattr(user, "access_hash", None) is not None),
        int(bool(getattr(user, "username", None))),
        int(getattr(user, "status", None) is not None),
    )


def _preferred_user(
    current: types.User | None,
    candidate: types.User | None,
) -> types.User | None:
    if _user_quality(candidate) > _user_quality(current):
        return candidate
    return current


def _exclude_user_id(
    observations: dict[int, ObservedAuthor],
    excluded_user_ids: set[int],
    user_id: int,
) -> None:
    excluded_user_ids.add(user_id)
    observations.pop(user_id, None)


def _resolved_message_user(
    message,
    sender_cache: dict[int, types.User | None],
) -> types.User | None:
    sender_id = getattr(message, "sender_id", None)
    if sender_id is None or sender_id <= 0:
        return None

    cached_present = sender_id in sender_cache
    cached = sender_cache.get(sender_id)
    raw_sender = getattr(message, "sender", None)
    if isinstance(raw_sender, types.User) and not _is_human_user(raw_sender):
        return None

    sender = raw_sender if _is_human_user(raw_sender) else None
    if (
        (sender is None or getattr(sender, "min", False))
        and (cached is None or getattr(cached, "min", False))
        and not cached_present
    ):
        get_sender = getattr(message, "get_sender", None)
        if callable(get_sender):
            try:
                resolved = get_sender()
                if _is_human_user(resolved):
                    sender = _preferred_user(sender, resolved)
            except (errors.FloodWaitError, errors.FloodPremiumWaitError):
                raise
            except (errors.RPCError, ValueError, ConnectionError):
                pass

    sender = _preferred_user(cached, sender)
    if sender is None:
        sender_cache[sender_id] = None
        return None

    sender_cache[sender_id] = sender
    return sender


def _upsert_observation(
    observations: dict[int, ObservedAuthor],
    user_id: int,
    user: types.User | None,
    *,
    source_account: str,
    excluded_user_ids: set[int],
) -> ObservedAuthor | None:
    if user_id <= 0 or user_id in excluded_user_ids:
        return None
    if user is not None and not _is_human_user(user):
        _exclude_user_id(observations, excluded_user_ids, user_id)
        return None

    observation = observations.get(user_id)
    if observation is None:
        observation = ObservedAuthor(
            user=user,
            user_id=user_id,
            source_account=source_account,
        )
        observations[user_id] = observation
    else:
        observation.user = _preferred_user(observation.user, user)
        if not observation.source_account:
            observation.source_account = source_account
    return observation


def _touch_observation(
    observation: ObservedAuthor,
    observed_at: datetime.datetime | None,
    *,
    activity: bool,
) -> None:
    observed_at = _normalized_time(observed_at)
    if observed_at is None:
        return
    if (
        observation.first_observed is None
        or observed_at < observation.first_observed
    ):
        observation.first_observed = observed_at
    if (
        observation.last_observed is None
        or observed_at > observation.last_observed
    ):
        observation.last_observed = observed_at
    if activity and (
        observation.last_activity is None
        or observed_at > observation.last_activity
    ):
        observation.last_activity = observed_at


def _record_author_observation(
    observations: dict[int, ObservedAuthor],
    user: types.User,
    observed_at: datetime.datetime | None,
    *,
    source_account: str,
    excluded_user_ids: set[int],
) -> None:
    observation = _upsert_observation(
        observations,
        user.id,
        user,
        source_account=source_account,
        excluded_user_ids=excluded_user_ids,
    )
    if observation is None:
        return
    observation.authored_messages += 1
    observation.sources.add("message_author")
    _touch_observation(observation, observed_at, activity=True)


def _record_membership_evidence(
    observations: dict[int, ObservedAuthor],
    user_id: int,
    user: types.User | None,
    observed_at: datetime.datetime | None,
    message_id: int,
    event_type: str,
    *,
    source_account: str,
    excluded_user_ids: set[int],
) -> None:
    observation = _upsert_observation(
        observations,
        user_id,
        user,
        source_account=source_account,
        excluded_user_ids=excluded_user_ids,
    )
    if observation is None:
        return

    source = f"service_{event_type}"
    observation.sources.add(source)
    if event_type in {"join", "add"}:
        observation.join_events += 1
    elif event_type in {"leave", "remove"}:
        observation.leave_events += 1

    observed_at = _normalized_time(observed_at)
    _touch_observation(observation, observed_at, activity=False)
    current_at = observation.last_membership_event
    if (
        current_at is None
        or (observed_at is not None and observed_at > current_at)
        or (
            observed_at == current_at
            and message_id > observation.last_membership_message_id
        )
    ):
        observation.last_membership_event = observed_at
        observation.last_membership_event_type = source
        observation.last_membership_message_id = message_id


def _service_action_entities(message) -> dict[int, types.User]:
    entities: dict[int, types.User] = {}
    for entity in getattr(message, "action_entities", None) or ():
        if isinstance(entity, types.User):
            entities[entity.id] = entity
    return entities


def _record_service_message(
    message,
    observations: dict[int, ObservedAuthor],
    sender_cache: dict[int, types.User | None],
    *,
    source_account: str,
    excluded_user_ids: set[int],
) -> None:
    action = getattr(message, "action", None)
    observed_at = getattr(message, "date", None)
    message_id = int(getattr(message, "id", 0) or 0)
    action_entities = _service_action_entities(message)
    for entity in action_entities.values():
        if _is_human_user(entity):
            sender_cache[entity.id] = _preferred_user(
                sender_cache.get(entity.id),
                entity,
            )
        elif isinstance(entity, types.User):
            _exclude_user_id(
                observations,
                excluded_user_ids,
                entity.id,
            )

    if isinstance(action, types.MessageActionChatAddUser):
        for user_id in action.users:
            user = (
                action_entities.get(user_id)
                or sender_cache.get(user_id)
                or getattr(observations.get(user_id), "user", None)
            )
            _record_membership_evidence(
                observations,
                user_id,
                user,
                observed_at,
                message_id,
                "add",
                source_account=source_account,
                excluded_user_ids=excluded_user_ids,
            )
        return

    if isinstance(
        action,
        (
            types.MessageActionChatJoinedByLink,
            types.MessageActionChatJoinedByRequest,
        ),
    ):
        user_id = getattr(message, "sender_id", None)
        if user_id is None or user_id <= 0:
            return
        raw_sender = getattr(message, "sender", None)
        if isinstance(raw_sender, types.User) and not _is_human_user(
            raw_sender
        ):
            _exclude_user_id(
                observations,
                excluded_user_ids,
                user_id,
            )
            return
        user = _resolved_message_user(message, sender_cache)
        if user is None:
            user = getattr(observations.get(user_id), "user", None)
        _record_membership_evidence(
            observations,
            user_id,
            user,
            observed_at,
            message_id,
            "join",
            source_account=source_account,
            excluded_user_ids=excluded_user_ids,
        )
        return

    if isinstance(action, types.MessageActionChatDeleteUser):
        user_id = action.user_id
        user = (
            action_entities.get(user_id)
            or sender_cache.get(user_id)
            or getattr(observations.get(user_id), "user", None)
        )
        _record_membership_evidence(
            observations,
            user_id,
            user,
            observed_at,
            message_id,
            (
                "leave"
                if getattr(message, "sender_id", None) == user_id
                else "remove"
            ),
            source_account=source_account,
            excluded_user_ids=excluded_user_ids,
        )


def _iter_reaction_pages(client, peer, message_id: int):
    offset: str | None = None
    seen_offsets: set[str] = set()
    while True:
        page = client(
            functions.messages.GetMessageReactionsListRequest(
                peer=peer,
                id=message_id,
                limit=REACTION_PAGE_SIZE,
                reaction=None,
                offset=offset,
            )
        )
        yield page
        next_offset = getattr(page, "next_offset", None)
        if not next_offset or next_offset in seen_offsets:
            return
        seen_offsets.add(next_offset)
        offset = next_offset


def _reaction_users(page) -> list[tuple[types.User, datetime.datetime | None]]:
    users_by_id = {
        user.id: user
        for user in getattr(page, "users", ())
        if _is_human_user(user)
    }
    users: dict[int, tuple[types.User, datetime.datetime | None]] = {}
    for reaction in getattr(page, "reactions", ()):
        peer = getattr(reaction, "peer_id", None)
        if not isinstance(peer, types.PeerUser):
            continue
        user = users_by_id.get(peer.user_id)
        if user is None:
            continue
        observed_at = _normalized_time(getattr(reaction, "date", None))
        existing = users.get(user.id)
        if (
            existing is None
            or (
                observed_at is not None
                and (
                    existing[1] is None
                    or observed_at > existing[1]
                )
            )
        ):
            users[user.id] = (user, observed_at)
    return list(users.values())


def _record_reaction_observation(
    observations: dict[int, ObservedAuthor],
    user: types.User,
    observed_at: datetime.datetime | None,
    *,
    source_account: str,
    excluded_user_ids: set[int],
) -> None:
    observation = _upsert_observation(
        observations,
        user.id,
        user,
        source_account=source_account,
        excluded_user_ids=excluded_user_ids,
    )
    if observation is None:
        return
    observation.reaction_messages += 1
    observation.sources.add("reaction")
    _touch_observation(observation, observed_at, activity=True)


def _membership_status(observation: ObservedAuthor) -> str:
    if observation.current_member_verified:
        return "current_member_verified"
    if observation.last_membership_event_type in {
        "service_leave",
        "service_remove",
    }:
        event_at = observation.last_membership_event
        if (
            event_at is None
            or observation.last_activity is None
            or event_at >= observation.last_activity
        ):
            return "left_or_removed"
    if observation.last_membership_event_type in {
        "service_join",
        "service_add",
    }:
        return "historically_joined"
    if observation.authored_messages or observation.reaction_messages:
        return "observed_active"
    return "membership_unverified"


def _date_text(value: datetime.datetime | None) -> str:
    return value.isoformat() if value is not None else ""


def _evidence_row(group, observation: ObservedAuthor) -> dict[str, object]:
    user = observation.user
    access_hash = getattr(user, "access_hash", None) if user is not None else None
    if user is not None and getattr(user, "min", False):
        access_hash = None
    sources = set(observation.sources)
    if observation.current_member_verified:
        sources.add("direct_member_list")
    return {
        "username": getattr(user, "username", None) or "",
        "user_id": observation.user_id or "",
        "access_hash": access_hash or "",
        "group": group.title,
        "group_id": group.id,
        "status": status_value(user) if user is not None else "",
        "authored_messages": observation.authored_messages,
        "join_events": observation.join_events,
        "reaction_messages": observation.reaction_messages,
        "leave_events": observation.leave_events,
        "last_membership_event": _date_text(
            observation.last_membership_event
        ),
        "last_membership_event_type": (
            observation.last_membership_event_type
        ),
        "first_observed": _date_text(observation.first_observed),
        "last_observed": _date_text(observation.last_observed),
        "sources": ";".join(sorted(sources)),
        "source_account": observation.source_account,
        "membership_status": _membership_status(observation),
    }


def scan_progress_text(messages_scanned: int, users_found: int) -> str:
    frame_index = (messages_scanned // SCAN_PROGRESS_INTERVAL) % len(SCAN_FRAMES)
    return (
        f"{SCAN_FRAMES[frame_index]} Scanning user(s)... "
        f"{users_found} user(s) found"
    )


def include_observation(
    observation: ObservedAuthor,
    choice: int,
    today: datetime.date,
) -> bool:
    if choice == 0:
        return True
    if observation.last_activity is None:
        return choice == 4

    observed_date = observation.last_activity.date()
    if choice == 1:
        earliest = today - datetime.timedelta(days=1)
        return earliest <= observed_date <= today
    if choice == 2:
        earliest = today - datetime.timedelta(days=6)
        return earliest <= observed_date <= today
    if choice == 3:
        earliest = today - datetime.timedelta(days=29)
        return earliest <= observed_date <= today
    if choice == 4:
        earliest = today - datetime.timedelta(days=29)
        return observed_date < earliest
    return False


def export_observed_authors(
    client,
    group,
    message_limit: int | None,
    *,
    activity_choice: int = 0,
    output: Path | None = None,
    source_account: str = "",
    verified_current_ids: frozenset[int] | set[int] | None = None,
    scan_reactions: bool = True,
) -> ObservedExportResult:
    MEMBERS_DIR.mkdir(parents=True, exist_ok=True)
    output = output or HIDDEN_MEMBERS_FILE
    partial_output = output.with_name(output.name + ".part")
    observations: dict[int, ObservedAuthor] = {}
    sender_cache: dict[int, types.User | None] = {}
    excluded_user_ids: set[int] = set()
    verified_current_ids = set(verified_current_ids or ())
    seen_reaction_pairs: set[tuple[int, int]] = set()
    messages_scanned = 0
    reaction_messages_scanned = 0
    reaction_pages_scanned = 0
    reaction_visibility_limited = False
    reaction_scan_enabled = scan_reactions
    reaction_peer = None
    interrupted = False
    history_unavailable = False

    try:
        for message in client.iter_messages(group, limit=message_limit):
            messages_scanned += 1
            if isinstance(message, types.MessageService):
                _record_service_message(
                    message,
                    observations,
                    sender_cache,
                    source_account=source_account,
                    excluded_user_ids=excluded_user_ids,
                )
            else:
                raw_sender = getattr(message, "sender", None)
                if isinstance(raw_sender, types.User) and not _is_human_user(
                    raw_sender
                ):
                    _exclude_user_id(
                        observations,
                        excluded_user_ids,
                        raw_sender.id,
                    )
                else:
                    user = _resolved_message_user(message, sender_cache)
                    if user is not None:
                        _record_author_observation(
                            observations,
                            user,
                            getattr(message, "date", None),
                            source_account=source_account,
                            excluded_user_ids=excluded_user_ids,
                        )

            message_reactions = getattr(message, "reactions", None)
            if message_reactions is not None and not getattr(
                message_reactions,
                "can_see_list",
                False,
            ):
                reaction_visibility_limited = True
            if (
                reaction_scan_enabled
                and message_reactions is not None
                and getattr(message_reactions, "can_see_list", False)
            ):
                try:
                    if reaction_peer is None:
                        reaction_peer = client.get_input_entity(group)
                    reaction_messages_scanned += 1
                    message_id = int(message.id)
                    for page in _iter_reaction_pages(
                        client,
                        reaction_peer,
                        message_id,
                    ):
                        reaction_pages_scanned += 1
                        for page_user in getattr(page, "users", ()):
                            if (
                                isinstance(page_user, types.User)
                                and not _is_human_user(page_user)
                            ):
                                _exclude_user_id(
                                    observations,
                                    excluded_user_ids,
                                    page_user.id,
                                )
                        for reactor, reacted_at in _reaction_users(page):
                            reaction_key = (message_id, reactor.id)
                            if reaction_key in seen_reaction_pairs:
                                continue
                            seen_reaction_pairs.add(reaction_key)
                            _record_reaction_observation(
                                observations,
                                reactor,
                                reacted_at or getattr(message, "date", None),
                                source_account=source_account,
                                excluded_user_ids=excluded_user_ids,
                            )
                except (
                    errors.FloodWaitError,
                    errors.FloodPremiumWaitError,
                ):
                    raise
                except errors.MessageIdInvalidError:
                    continue
                except (
                    errors.BroadcastForbiddenError,
                    errors.ChannelInvalidError,
                    errors.ChatAdminRequiredError,
                ) as exc:
                    reaction_scan_enabled = False
                    reaction_visibility_limited = True
                    print(
                        f"\n{error}{r} Telegram did not expose the remaining "
                        f"reaction user lists: {exc}{rs}"
                    )
                except (errors.RPCError, ValueError, ConnectionError) as exc:
                    reaction_scan_enabled = False
                    reaction_visibility_limited = True
                    print(
                        f"\n{error}{r} Reaction-user retrieval stopped: {exc}. "
                        "The history scan will continue."
                        f"{rs}"
                    )
            if (
                messages_scanned == 1
                or messages_scanned % SCAN_PROGRESS_INTERVAL == 0
            ):
                print(
                    f"\r{cy}"
                    f"{scan_progress_text(messages_scanned, len(observations))}"
                    f"{rs}",
                    end="",
                    flush=True,
                )
    except (errors.ChatAdminRequiredError, errors.ChannelPrivateError) as exc:
        interrupted = True
        history_unavailable = True
        print(
            f"\n{error}{r} Telegram did not allow this account to read the "
            f"message history: {exc}{rs}"
        )
    except (errors.FloodWaitError, errors.FloodPremiumWaitError) as exc:
        interrupted = True
        print(
            f"\n{error}{r} Telegram requested a {exc.seconds}-second flood wait. "
            "The evidence found so far will be saved."
            f"{rs}"
        )
    except errors.RPCError as exc:
        interrupted = True
        print(
            f"\n{error}{r} Telegram stopped the history scan: {exc}. "
            "The evidence found so far will be saved."
            f"{rs}"
        )
    except (ConnectionError, ValueError) as exc:
        interrupted = True
        print(
            f"\n{error}{r} The history scan stopped: {exc}. "
            "The evidence found so far will be saved."
            f"{rs}"
        )
    except KeyboardInterrupt:
        interrupted = True
        print(
            f"\n{error}{r} History scan interrupted. "
            "The evidence found so far will be saved."
            f"{rs}"
        )

    for observation in observations.values():
        if observation.user_id in verified_current_ids:
            observation.current_member_verified = True

    output.parent.mkdir(parents=True, exist_ok=True)
    with partial_output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=OBSERVED_EVIDENCE_FIELDS,
            lineterminator="\n",
        )
        writer.writeheader()
        today = datetime.datetime.now(datetime.timezone.utc).date()
        filtered_observations = [
            observation
            for observation in observations.values()
            if include_observation(observation, activity_choice, today)
        ]
        filtered_observations.sort(
            key=lambda observation: observation.user_id or 0
        )
        for observation in filtered_observations:
            writer.writerow(_evidence_row(group, observation))

    output_saved = not interrupted or bool(observations)
    if output_saved:
        partial_output.replace(output)
    else:
        partial_output.unlink(missing_ok=True)

    return ObservedExportResult(
        messages_scanned=messages_scanned,
        authors_written=len(filtered_observations),
        interrupted=interrupted,
        history_unavailable=history_unavailable,
        output_saved=output_saved,
        reaction_messages_scanned=reaction_messages_scanned,
        reaction_pages_scanned=reaction_pages_scanned,
        reaction_visibility_limited=reaction_visibility_limited,
    )


def export_admins(client, group) -> None:
    MEMBERS_DIR.mkdir(parents=True, exist_ok=True)
    output = MEMBERS_DIR / "admins.csv"
    try:
        with output.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(MEMBER_FIELDS)
            for member in client.iter_participants(
                group,
                filter=ChannelParticipantsAdmins,
            ):
                if not member.bot:
                    write_member(writer, group, member)
    except errors.RPCError as exc:
        print(f"{error}{r} Could not export administrators: {exc}{rs}")


def export_members(
    client,
    group,
    choice: int,
    *,
    output: Path | None = None,
) -> MemberExportResult:
    MEMBERS_DIR.mkdir(parents=True, exist_ok=True)
    output = output or MEMBERS_FILE
    partial_output = output.with_name(output.name + ".part")
    list_info = participant_list_info(client, group)
    total = list_info.count
    today = datetime.datetime.now().date()
    written = 0
    list_unavailable = list_info.unavailable
    participants_seen = 0
    current_member_ids: set[int] = set()
    enumeration_completed = False

    if list_unavailable:
        print(
            f"\n{error}{r} Telegram reports that this account cannot view the "
            f"member list.{rs}"
        )
        return MemberExportResult(0, True, False)

    output.parent.mkdir(parents=True, exist_ok=True)
    with partial_output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(MEMBER_FIELDS)
        try:
            members = client.iter_participants(group)
            for index, member in enumerate(members, start=1):
                participants_seen += 1
                total_text = str(total) if total is not None else "?"
                print(f"{index}/{total_text}", end="\r")
                if index % 100 == 0:
                    sleep(3)
                if (
                    not getattr(member, "bot", False)
                    and not getattr(member, "deleted", False)
                ):
                    current_member_ids.add(member.id)
                    if include_member(member, choice, today):
                        write_member(writer, group, member)
                        written += 1
            enumeration_completed = True
        except (errors.FloodWaitError, errors.FloodPremiumWaitError) as exc:
            print(
                f"\n{error}{r} Telegram requested a {exc.seconds}-second flood wait. "
                f"{written} member(s) were saved before the interruption.{rs}"
            )
        except (errors.ChatAdminRequiredError, errors.ChannelPrivateError) as exc:
            list_unavailable = True
            print(
                f"\n{error}{r} Telegram did not allow this account to view the "
                f"member list: {exc}{rs}"
            )
        except errors.RPCError as exc:
            print(
                f"\n{error}{r} Telegram stopped the member export: {exc}. "
                f"{written} member(s) were saved.{rs}"
            )

    if enumeration_completed and participants_seen == 0:
        list_unavailable = True
        print(
            f"\n{error}{r} Telegram returned no participants. The member list "
            f"may be hidden for this account.{rs}"
        )

    complete = (
        not list_unavailable
        and enumeration_completed
        and (total is None or participants_seen >= total)
    )
    if not complete and not list_unavailable:
        coverage = (
            f"{participants_seen}/{total} participant(s)"
            if total is not None
            else f"{participants_seen} participant(s)"
        )
        print(
            f"\n{error}{r} The direct member export is incomplete: Telegram "
            f"returned {coverage}.{rs}"
        )

    if list_unavailable:
        partial_output.unlink(missing_ok=True)
    else:
        partial_output.replace(output)
    return MemberExportResult(
        written,
        list_unavailable,
        complete,
        frozenset(current_member_ids),
    )


def main() -> int:
    clear_screen()
    banner()
    print(f"  {r}Version: {w}1.4 {r}| Author: {w}vielite{rs}\n")

    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"{error}{r} {exc}{rs}")
        return 1

    if not settings.accounts:
        print(f"{error}{r} There are no accounts. Run manager.py first.{rs}")
        return 1

    try:
        phone = choose_account(settings.accounts)
    except ValueError as exc:
        print(f"{error}{r} {exc}{rs}")
        return 1

    client = TelegramClient(
        session_name(phone),
        settings.api_id,
        settings.api_hash,
        raise_last_call_error=True,
    )
    try:
        try:
            if not authorize(client, phone):
                print(f"{error}{r} Login cancelled for {phone}.{rs}")
                return 1
        except errors.PhoneNumberBannedError:
            print(f"{error}{w}{phone}{r} is banned.{rs}")
            print(f"{error}{lg} Run {w}manager.py{lg} to remove it.{rs}")
            return 1
        except errors.RPCError as exc:
            print(f"{error}{r} Could not log in {phone}: {exc}{rs}")
            return 1

        reference = input(
            f"\n{INPUT}{cy} Enter a public username/link, private invite link, "
            f"or exact name of a joined group: {r}"
        )
        try:
            group = resolve_group(client, reference)
        except GroupResolutionError as exc:
            print(f"\n{error}{r} {exc}{rs}")
            return 1

        try:
            choice = int(
                input(
                    f"\n{lg}How would you like to obtain the users?\n\n"
                    f"{r}[{cy}0{r}]{lg} All users\n"
                    f"{r}[{cy}1{r}]{lg} Active today or yesterday\n"
                    f"{r}[{cy}2{r}]{lg} Active in the last week\n"
                    f"{r}[{cy}3{r}]{lg} Active in the last month\n"
                    f"{r}[{cy}4{r}]{lg} Not active in the last month\n\n"
                    "Your choice: "
                )
            )
        except ValueError:
            print(f"{error}{r} Invalid filter selection.{rs}")
            return 1
        if choice not in range(5):
            print(f"{error}{r} Invalid filter selection.{rs}")
            return 1

        admin_choice = input(
            f"{lg}Would you like administrators in a separate CSV file? "
            f"{rs}[y/n] {lg}"
        )
        if admin_choice.lower() == "y":
            export_admins(client, group)

        result = export_members(client, group, choice)
        if not result.list_unavailable:
            print(
                f"\n{lg}{result.written} user(s) saved in "
                f"{MEMBERS_FILE}.{rs}\n"
            )

        if result.list_unavailable or not result.complete:
            fallback = input(
                f"\n{INPUT}{cy} Extract hidden members? {rs}[y/n] {lg}"
            )
            if fallback.strip().lower() != "y":
                return 0

            observed = export_observed_authors(
                client,
                group,
                None,
                activity_choice=choice,
                source_account=phone,
                verified_current_ids=result.current_member_ids,
            )
            if not observed.output_saved:
                return 1
            partial_text = (
                " Partial results were saved." if observed.interrupted else ""
            )
            print(
                f"\n{lg}{observed.authors_written} additional user(s) found "
                f"and saved in {HIDDEN_MEMBERS_FILE}.{partial_text}{rs}\n"
            )
            return 0

        return 0
    finally:
        client.disconnect()


if __name__ == "__main__":
    sys.exit(main())
