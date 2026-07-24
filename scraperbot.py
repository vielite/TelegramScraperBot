from __future__ import annotations

import csv
import datetime
import os
import random
import sys
from dataclasses import dataclass
from pathlib import Path
from time import sleep

import pyfiglet
from colorama import Fore, init
from telethon import errors, types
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
OBSERVED_AUTHOR_FIELDS = [
    *MEMBER_FIELDS,
    "observed messages",
    "first observed message",
    "last observed message",
    "source",
]


@dataclass(frozen=True)
class MemberExportResult:
    written: int
    list_unavailable: bool = False
    complete: bool = True


@dataclass(frozen=True)
class ObservedExportResult:
    messages_scanned: int
    authors_written: int
    interrupted: bool = False
    history_unavailable: bool = False
    output_saved: bool = True


@dataclass
class ObservedAuthor:
    user: types.User
    message_count: int = 0
    first_observed: datetime.datetime | None = None
    last_observed: datetime.datetime | None = None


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


def _resolved_message_user(
    message,
    sender_cache: dict[int, types.User | None],
) -> types.User | None:
    sender_id = getattr(message, "sender_id", None)
    if sender_id is None or sender_id <= 0:
        return None
    if sender_id in sender_cache:
        return sender_cache[sender_id]

    sender = getattr(message, "sender", None)
    if sender is None or getattr(sender, "min", False):
        get_sender = getattr(message, "get_sender", None)
        if callable(get_sender):
            try:
                sender = get_sender()
            except errors.FloodWaitError:
                raise
            except (errors.RPCError, ValueError, ConnectionError):
                sender = None

    if (
        not isinstance(sender, types.User)
        or getattr(sender, "bot", False)
        or getattr(sender, "deleted", False)
    ):
        sender_cache[sender_id] = None
        return None

    sender_cache[sender_id] = sender
    return sender


def _record_observation(
    observations: dict[int, ObservedAuthor],
    user: types.User,
    observed_at: datetime.datetime | None,
) -> None:
    observation = observations.setdefault(user.id, ObservedAuthor(user=user))
    observation.message_count += 1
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


def _date_text(value: datetime.datetime | None) -> str:
    return value.isoformat() if value is not None else ""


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
    if observation.last_observed is None:
        return False

    observed_date = observation.last_observed.date()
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
) -> ObservedExportResult:
    MEMBERS_DIR.mkdir(parents=True, exist_ok=True)
    output = output or HIDDEN_MEMBERS_FILE
    partial_output = output.with_name(output.name + ".part")
    observations: dict[int, ObservedAuthor] = {}
    sender_cache: dict[int, types.User | None] = {}
    messages_scanned = 0
    interrupted = False
    history_unavailable = False

    try:
        for message in client.iter_messages(group, limit=message_limit):
            messages_scanned += 1
            if not isinstance(message, types.MessageService):
                user = _resolved_message_user(message, sender_cache)
                if user is not None:
                    _record_observation(
                        observations,
                        user,
                        getattr(message, "date", None),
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
    except errors.FloodWaitError as exc:
        interrupted = True
        print(
            f"\n{error}{r} Telegram requested a {exc.seconds}-second flood wait. "
            "The observed authors found so far will be saved."
            f"{rs}"
        )
    except errors.RPCError as exc:
        interrupted = True
        print(
            f"\n{error}{r} Telegram stopped the history scan: {exc}. "
            "The observed authors found so far will be saved."
            f"{rs}"
        )
    except (ConnectionError, ValueError) as exc:
        interrupted = True
        print(
            f"\n{error}{r} The history scan stopped: {exc}. "
            "The observed authors found so far will be saved."
            f"{rs}"
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    with partial_output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(OBSERVED_AUTHOR_FIELDS)
        today = datetime.datetime.now().date()
        filtered_observations = [
            observation
            for observation in observations.values()
            if include_observation(observation, activity_choice, today)
        ]
        for observation in filtered_observations:
            writer.writerow(
                [
                    *member_row(group, observation.user),
                    observation.message_count,
                    _date_text(observation.first_observed),
                    _date_text(observation.last_observed),
                    "visible message history; membership unverified",
                ]
            )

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
                if not member.bot and include_member(member, choice, today):
                    write_member(writer, group, member)
                    written += 1
            enumeration_completed = True
        except errors.FloodWaitError as exc:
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
    return MemberExportResult(written, list_unavailable, complete)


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
            client.start(phone=phone)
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
            )
            if not observed.output_saved:
                return 1
            partial_text = (
                " Partial results were saved." if observed.interrupted else ""
            )
            print(
                f"\n{lg}{observed.authors_written} unique observed author(s) "
                f"found in {observed.messages_scanned} visible message(s) and "
                f"saved in {HIDDEN_MEMBERS_FILE}.{partial_text}{rs}\n"
            )
            return 0

        return 0
    finally:
        client.disconnect()


if __name__ == "__main__":
    sys.exit(main())
