from __future__ import annotations

import csv
import datetime
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import pyfiglet
from colorama import Fore, init
from dotenv import dotenv_values
from telethon import errors, functions, types
from telethon.sync import TelegramClient
from telethon.utils import get_peer_id

from account_store import (
    ConfigurationError,
    TelegramSettings,
    load_settings,
    save_settings,
)
from telegram_auth import authorize
from telegram_groups import GroupResolutionError, join_group


init()

r = Fore.RED
g = Fore.GREEN
rs = Fore.RESET
w = Fore.WHITE
cy = Fore.CYAN
ye = Fore.YELLOW
colors = [r, g, w, ye, cy]
info = g + "[" + w + "i" + g + "]" + rs
attempt = g + "[" + w + "+" + g + "]" + rs
sleep_notice = g + "[" + w + "*" + g + "]" + rs
error = g + "[" + r + "!" + g + "]" + rs

PROJECT_ROOT = Path(__file__).resolve().parent
ENV_PATH = PROJECT_ROOT / ".env"
SESSIONS_DIR = PROJECT_ROOT / "sessions"
MEMBERS_DIR = PROJECT_ROOT / "members"
JOBS_DIR = MEMBERS_DIR / "jobs"
DEFAULT_CSV = MEMBERS_DIR / "members.csv"
CSV_FIELDS = [
    "username",
    "user id",
    "access hash",
    "group",
    "group id",
    "status",
]
EVIDENCE_CSV_FIELDS = [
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
LEGACY_REQUIRED_CSV_FIELDS = set(CSV_FIELDS[:5])
EVIDENCE_REQUIRED_CSV_FIELDS = set(EVIDENCE_CSV_FIELDS[:5])
EVIDENCE_OPTIONAL_CSV_FIELDS = EVIDENCE_CSV_FIELDS[6:]
REQUIRED_CSV_FIELDS = LEGACY_REQUIRED_CSV_FIELDS

# Invite pacing. The defaults are deliberately conservative because Telegram
# rate-limits invites per account. They can be lowered (or raised) in .env once
# an account has proven that it can safely invite faster.
DEFAULT_ADD_DELAY_SECONDS = 1200.0
DEFAULT_ADD_BATCH_SIZE = 50
DEFAULT_ADD_BATCH_DELAY_SECONDS = 120.0


def _env_number(name: str, default: float, *, minimum: float = 0.0) -> float:
    """Read a non-negative numeric setting from the environment or .env."""

    raw = os.environ.get(name)
    if raw is None:
        try:
            raw = dotenv_values(ENV_PATH).get(name)
        except (OSError, UnicodeError):
            raw = None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value < minimum:
        return default
    return value


ADD_DELAY_SECONDS = _env_number(
    "TELEGRAM_ADD_DELAY_SECONDS",
    DEFAULT_ADD_DELAY_SECONDS,
)
ADD_BATCH_SIZE = int(
    _env_number(
        "TELEGRAM_ADD_BATCH_SIZE",
        DEFAULT_ADD_BATCH_SIZE,
        minimum=1,
    )
)
ADD_BATCH_DELAY_SECONDS = _env_number(
    "TELEGRAM_ADD_BATCH_DELAY_SECONDS",
    DEFAULT_ADD_BATCH_DELAY_SECONDS,
)


def _format_duration(seconds: float) -> str:
    total = int(round(seconds))
    if total <= 0:
        return "0 seconds"
    minutes, remainder = divmod(total, 60)
    if minutes and remainder:
        return f"{minutes} min {remainder} s"
    if minutes:
        return f"{minutes} minute(s)"
    return f"{total} second(s)"


@dataclass(frozen=True)
class Assignment:
    phone: str
    path: Path
    users: list[dict[str, str]]


def banner() -> None:
    figure = pyfiglet.Figlet(font="slant")
    print(random.choice(colors) + figure.renderText("Telegram") + rs)
    print(f"{info}{g} Telegram Adder V1.4{rs}")
    print(f"{info}{g} Author: vielite{rs}\n")


def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def pause() -> None:
    input(f"\n{info}{g} Press enter to return to the menu...{rs}")


def session_name(phone: str) -> str:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return str(SESSIONS_DIR / phone)


def read_users(path: Path) -> list[dict[str, str]]:
    users: list[dict[str, str]] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.DictReader(handle)
        fieldnames = set(rows.fieldnames or ())
        legacy_schema = LEGACY_REQUIRED_CSV_FIELDS.issubset(fieldnames)
        evidence_schema = EVIDENCE_REQUIRED_CSV_FIELDS.issubset(fieldnames)
        if not legacy_schema and not evidence_schema:
            raise ValueError(
                f"{path} must contain either: "
                + ", ".join(sorted(LEGACY_REQUIRED_CSV_FIELDS))
                + " or "
                + ", ".join(sorted(EVIDENCE_REQUIRED_CSV_FIELDS))
            )
        for row in rows:
            user = {
                "username": row.get("username", ""),
                "user_id": row.get(
                    "user_id",
                    row.get("user id", ""),
                ),
                "access_hash": row.get(
                    "access_hash",
                    row.get("access hash", ""),
                ),
                "group": row.get("group", ""),
                "group_id": row.get(
                    "group_id",
                    row.get("group id", ""),
                ),
                "status": row.get("status", ""),
            }
            for field_name in EVIDENCE_OPTIONAL_CSV_FIELDS:
                if field_name in fieldnames:
                    user[field_name] = row.get(field_name, "")
            users.append(user)
    return users


def _write_user_rows(handle, users: list[dict[str, str]]) -> None:
    evidence_schema = any(
        any(field_name in user for field_name in EVIDENCE_OPTIONAL_CSV_FIELDS)
        for user in users
    )
    if evidence_schema:
        writer = csv.DictWriter(
            handle,
            fieldnames=EVIDENCE_CSV_FIELDS,
            lineterminator="\n",
        )
        writer.writeheader()
        for user in users:
            writer.writerow(
                {
                    field_name: user.get(field_name, "")
                    for field_name in EVIDENCE_CSV_FIELDS
                }
            )
        return

    writer = csv.writer(handle, lineterminator="\n")
    writer.writerow(CSV_FIELDS)
    for user in users:
        writer.writerow(
            [
                user["username"],
                user["user_id"],
                user["access_hash"],
                user["group"],
                user["group_id"],
                user.get("status", ""),
            ]
        )


def write_users(
    path: Path,
    users: list[dict[str, str]],
    *,
    atomic: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not atomic:
        with path.open("w", encoding="utf-8", newline="") as handle:
            _write_user_rows(handle, users)
        return

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            _write_user_rows(handle, users)
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def save_remaining(path: Path, users: list[dict[str, str]]) -> None:
    write_users(path, users, atomic=True)


def input_user(client: TelegramClient, user: dict[str, str]):
    if user["username"]:
        return client.get_input_entity(user["username"])
    if user["user_id"]:
        try:
            return client.get_input_entity(int(user["user_id"]))
        except ValueError as exc:
            raise ValueError(
                "member has no username and this sending account has not "
                "encountered the user"
            ) from exc
    raise ValueError("member has neither a username nor a usable user ID")


def invite_user(client: TelegramClient, group, user) -> None:
    if isinstance(group, types.Channel):
        client(functions.channels.InviteToChannelRequest(group, [user]))
        return
    if isinstance(group, types.Chat):
        client(
            functions.messages.AddChatUserRequest(
                chat_id=group.id,
                user_id=user,
                fwd_limit=0,
            )
        )
        return
    raise GroupResolutionError("The destination is not a Telegram group.")


def add_members(
    client: TelegramClient,
    group,
    users: list[dict[str, str]],
    source: Path,
) -> int:
    added = 0
    processed = 0
    total = len(users)

    for index, user in enumerate(users):
        try:
            if index > 0 and index % ADD_BATCH_SIZE == 0:
                delay = ADD_BATCH_DELAY_SECONDS
                if delay > 0:
                    print(
                        f"{sleep_notice}{g} Sleeping {_format_duration(delay)} "
                        f"to reduce flood risk.{rs}"
                    )
                    time.sleep(delay)

            target_user = input_user(client, user)
            invite_user(client, group, target_user)
            added += 1
            processed = index + 1
            print(f"{attempt}{g} Added user {user['user_id']}.{rs}")

            # Persist progress before the long wait. If the worker is
            # interrupted or crashes, an already-added user must not be kept in
            # the resumable CSV and invited a second time.
            save_remaining(source, users[processed:])

            if processed < total:
                delay = ADD_DELAY_SECONDS
                if delay > 0:
                    print(
                        f"{sleep_notice}{g} Sleeping {_format_duration(delay)}.{rs}"
                    )
                    time.sleep(delay)
        except errors.UserAlreadyParticipantError:
            processed = index + 1
            print(f"{info}{ye} User {user['user_id']} is already a member.{rs}")
        except errors.UserPrivacyRestrictedError:
            processed = index + 1
            print(f"{error}{r} User {user['user_id']} blocks group invitations.{rs}")
        except errors.PeerFloodError:
            save_remaining(source, users[processed:])
            print(
                f"{error}{r} Telegram raised PeerFloodError. "
                f"The current and remaining users were kept in {source}.{rs}"
            )
            return added
        except errors.FloodError as exc:
            save_remaining(source, users[processed:])
            print(
                f"{error}{r} Telegram requested a {exc.seconds}-second wait. "
                f"The current and remaining users were kept in {source}.{rs}"
            )
            return added
        except (errors.ChatAdminRequiredError, errors.ChatWriteForbiddenError) as exc:
            save_remaining(source, users[processed:])
            print(f"{error}{r} This account cannot invite users: {exc}{rs}")
            return added
        except (ValueError, TypeError) as exc:
            processed = index + 1
            print(f"{error}{r} Skipped user {user['user_id']}: {exc}{rs}")
        except errors.RPCError as exc:
            processed = index + 1
            print(
                f"{error}{r} Telegram rejected user {user['user_id']}: {exc}{rs}"
            )
        except KeyboardInterrupt:
            save_remaining(source, users[processed:])
            print(f"\n{error}{r} Interrupted. Remaining users kept in {source}.{rs}")
            return added
        except Exception as exc:
            save_remaining(source, users[processed:])
            print(
                f"{error}{r} Unexpected error: {exc}. "
                f"The current and remaining users were kept in {source}.{rs}"
            )
            return added

    save_remaining(source, users[processed:])
    return added


def prompt_positive_int(prompt: str, maximum: int | None = None) -> int:
    while True:
        raw = input(prompt).strip()
        try:
            value = int(raw)
        except ValueError:
            print(f"{error}{r} Enter a whole number.{rs}")
            continue
        if value < 1:
            print(f"{error}{r} Enter a number greater than zero.{rs}")
            continue
        if maximum is not None and value > maximum:
            print(f"{error}{r} Choose a number from 1 to {maximum}.{rs}")
            continue
        return value


def prompt_csv_path() -> Path:
    raw = input(
        f"{info}{g} CSV file [{DEFAULT_CSV.relative_to(PROJECT_ROOT)}]: {rs}"
    ).strip()
    if not raw:
        return DEFAULT_CSV
    cleaned = raw.strip("\"'")
    path = Path(cleaned).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def display_accounts(accounts: list[str]) -> None:
    print(f"\n{info}{g} Configured phone accounts:{rs}")
    for index, phone in enumerate(accounts, start=1):
        print(f"  {index}. {phone}")


def parse_account_selection(
    value: str,
    accounts: list[str],
) -> list[str]:
    selection = value.strip().lower()
    if selection in {"all", "a", "*"}:
        return list(accounts)
    if not selection:
        raise ValueError("Select at least one phone number.")

    selected: list[str] = []
    seen_indexes: set[int] = set()
    for item in selection.split(","):
        item = item.strip()
        try:
            index = int(item)
        except ValueError as exc:
            raise ValueError(
                "Use list numbers separated by commas, or enter 'all'."
            ) from exc
        if index < 1 or index > len(accounts):
            raise ValueError(
                f"Phone selection {index} is outside the range 1-{len(accounts)}."
            )
        if index not in seen_indexes:
            selected.append(accounts[index - 1])
            seen_indexes.add(index)
    return selected


def prompt_account_selection(accounts: list[str]) -> list[str]:
    while True:
        raw = input(
            f"\n{info}{g} Select phone numbers to use "
            f"(for example 1,3 or all): {r}"
        )
        try:
            return parse_account_selection(raw, accounts)
        except ValueError as exc:
            print(f"{error}{r} {exc}{rs}")


def prepare_accounts(
    settings: TelegramSettings,
    accounts: list[str],
    group_reference: str,
) -> tuple[list[str], dict[str, str]]:
    ready: list[str] = []
    worker_references: dict[str, str] = {}
    print(f"\n{info}{g} Checking account sessions and destination access...{rs}")

    for phone in accounts:
        client = TelegramClient(
            session_name(phone),
            settings.api_id,
            settings.api_hash,
        )
        try:
            if not authorize(client, phone):
                print(f"{error}{ye} Skipped {phone}.{rs}")
                continue
            group = join_group(client, group_reference)
            ready.append(phone)
            worker_references[phone] = str(get_peer_id(group))
            print(f"{attempt}{g} Ready: {phone}{rs}")
        except errors.PhoneNumberBannedError:
            print(f"{error}{r} {phone} is banned. Remove it with manager.py.{rs}")
        except GroupResolutionError as exc:
            print(f"{error}{r} {phone} cannot access the destination: {exc}{rs}")
        except errors.RPCError as exc:
            print(f"{error}{r} Telegram rejected {phone}: {exc}{rs}")
        finally:
            client.disconnect()
    return ready, worker_references


def create_job_directory() -> Path:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    return Path(tempfile.mkdtemp(prefix=f"{timestamp}-", dir=JOBS_DIR))


def safe_phone_label(phone: str) -> str:
    return re.sub(r"[^0-9+_-]", "_", phone)


def distribute_users(
    users: list[dict[str, str]],
    accounts: list[str],
    members_per_account: int,
    job_directory: Path,
) -> tuple[list[Assignment], list[dict[str, str]]]:
    if members_per_account < 1:
        raise ValueError("members_per_account must be greater than zero")

    assignments: list[Assignment] = []
    cursor = 0
    for index, phone in enumerate(accounts, start=1):
        assigned = users[cursor : cursor + members_per_account]
        if not assigned:
            break
        cursor += len(assigned)
        output = (
            job_directory
            / f"batch_{index:02d}_{safe_phone_label(phone)}.csv"
        )
        write_users(output, assigned)
        assignments.append(Assignment(phone, output, assigned))
    return assignments, users[cursor:]


def launch_workers(
    assignments: list[Assignment],
    group_references: dict[str, str],
) -> tuple[list[str], list[Assignment]]:
    program = PROJECT_ROOT / "useradderbot.py"
    windows_flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    launched: list[str] = []
    failed: list[Assignment] = []

    for assignment in assignments:
        command = [
            sys.executable,
            str(program),
            "--worker",
            assignment.phone,
            str(assignment.path),
            group_references[assignment.phone],
        ]
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = windows_flags
        try:
            process = subprocess.Popen(command, cwd=PROJECT_ROOT, **kwargs)
        except OSError as exc:
            failed.append(assignment)
            print(f"{error}{r} Could not launch {assignment.phone}: {exc}{rs}")
            continue
        launched.append(assignment.phone)
        print(
            f"{attempt}{g} Launched {assignment.phone} "
            f"(PID {process.pid}, {len(assignment.users)} rows).{rs}"
        )
    return launched, failed


def rotate_accounts(settings: TelegramSettings, used: list[str]) -> None:
    used_set = set(used)
    original = list(settings.accounts)
    settings.accounts = [
        phone for phone in original if phone not in used_set
    ] + [phone for phone in original if phone in used_set]
    save_settings(settings)


def operation_summary(
    source: Path,
    selected: list[str],
    members_per_account: int,
    available_rows: int,
) -> None:
    assigned_rows = min(
        available_rows,
        len(selected) * members_per_account,
    )
    print(f"\n{info}{g} Operation summary{rs}")
    print(f"  CSV: {source}")
    print(f"  Phone accounts to use: {len(selected)}")
    print(f"  CSV rows per phone: {members_per_account}")
    print(f"  Rows scheduled: {assigned_rows}/{available_rows}")
    print("  Planned batches:")
    rows_left = available_rows
    for phone in selected:
        batch_size = min(rows_left, members_per_account)
        print(f"    - {phone}: {batch_size} row(s)")
        rows_left -= batch_size
    print(
        f"\n{ye}Actual additions may be fewer because of existing membership, "
        f"privacy settings, permissions, or Telegram rate limits.{rs}"
    )
    print(
        f"{ye}Only invite people who have consented and follow Telegram's "
        f"rules and the destination group's rules.{rs}"
    )


def run_operation() -> bool:
    settings = load_settings()
    if not settings.accounts:
        raise ConfigurationError("No phone accounts found. Run manager.py first.")

    source = prompt_csv_path()
    users = read_users(source)
    if not users:
        raise ValueError(f"No member rows found in {source}")

    display_accounts(settings.accounts)
    requested_accounts = prompt_account_selection(settings.accounts)
    members_per_account = prompt_positive_int(
        f"{info}{g} How many CSV members should each phone process? {r}",
        maximum=len(users),
    )
    group_reference = input(
        f"{info}{g} Destination public username/link, private invite link, "
        f"or exact joined-group name: {r}"
    ).strip()
    if not group_reference:
        raise ValueError("Destination group cannot be empty.")

    accounts_needed = min(
        len(requested_accounts),
        (len(users) + members_per_account - 1) // members_per_account,
    )
    selected = requested_accounts[:accounts_needed]
    if accounts_needed < len(requested_accounts):
        print(
            f"\n{info}{ye} The CSV has only {len(users)} rows, so "
            f"{accounts_needed} of the selected {len(requested_accounts)} "
            f"phone account(s) will receive work.{rs}"
        )

    operation_summary(
        source,
        selected,
        members_per_account,
        len(users),
    )
    confirmation = input(f"\n{info}{g} Start this operation? [y/n]: {r}").strip()
    if confirmation.lower() != "y":
        print(f"{info}{ye} Operation cancelled; the CSV was not changed.{rs}")
        return False

    ready, worker_references = prepare_accounts(
        settings,
        selected,
        group_reference,
    )
    if len(ready) != len(selected):
        print(
            f"\n{error}{r} Operation cancelled because only {len(ready)} of "
            f"{len(selected)} selected account(s) are ready. "
            f"The CSV was not changed.{rs}"
        )
        return False

    job_directory = create_job_directory()
    backup = job_directory / "source_backup.csv"
    shutil.copy2(source, backup)
    assignments, remaining = distribute_users(
        users,
        ready,
        members_per_account,
        job_directory,
    )

    launched, failed = launch_workers(assignments, worker_references)
    failed_phones = {assignment.phone for assignment in failed}
    failed_users = [
        user
        for assignment in assignments
        if assignment.phone in failed_phones
        for user in assignment.users
    ]
    write_users(source, failed_users + remaining, atomic=True)
    rotate_accounts(settings, launched)

    print(f"\n{info}{g} Job directory: {job_directory}{rs}")
    print(f"{info}{g} Original CSV backup: {backup}{rs}")
    print(f"{info}{g} Workers launched: {len(launched)}{rs}")
    print(f"{info}{g} Rows left in source CSV: {len(failed_users) + len(remaining)}{rs}")
    if failed:
        print(
            f"{error}{ye} {len(failed)} worker(s) failed to launch; "
            f"their rows were returned to the source CSV.{rs}"
        )
    return bool(launched)


def worker_main(args: list[str]) -> int:
    if len(args) != 3:
        print(
            "Usage: python useradderbot.py --worker "
            "<phone> <members.csv> <group-id>"
        )
        return 2

    phone, file_name, group_reference = args
    source = Path(file_name)
    print(f"\n{info}{g} Worker account: {phone}{rs}")

    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"{error}{r} {exc}{rs}")
        return 1
    if phone not in settings.accounts:
        print(f"{error}{r} {phone} is not configured in manager.py.{rs}")
        return 1

    try:
        users = read_users(source)
    except (OSError, ValueError) as exc:
        print(f"{error}{r} Could not read {source}: {exc}{rs}")
        return 1

    client = TelegramClient(
        session_name(phone),
        settings.api_id,
        settings.api_hash,
    )
    try:
        client.connect()
        if not client.is_user_authorized():
            print(
                f"{error}{r} {phone} is not authorized. "
                f"Run manager.py or the useradderbot.py menu first.{rs}"
            )
            return 1
        try:
            group = join_group(client, group_reference)
        except GroupResolutionError as exc:
            print(f"{error}{r} {exc}{rs}")
            return 1

        print(
            f"{info}{g} Processing {len(users)} CSV row(s) "
            f"for {group.title}.{rs}\n"
        )
        added = add_members(client, group, users, source)
        print(f"\n{info}{g} Complete: {added} user(s) added.{rs}")
        return 0
    finally:
        client.disconnect()


def menu_main() -> int:
    while True:
        clear_screen()
        banner()
        print(f"{g}[1] Start a new CSV adding operation{rs}")
        print(f"{g}[2] Show configured phone accounts{rs}")
        print(f"{g}[3] Quit{rs}")
        choice = input(f"\n{info}{g} Choose an option: {r}").strip()

        if choice == "1":
            try:
                run_operation()
            except (ConfigurationError, OSError, ValueError) as exc:
                print(f"\n{error}{r} {exc}{rs}")
            except KeyboardInterrupt:
                print(f"\n{error}{ye} Operation cancelled.{rs}")
            pause()
        elif choice == "2":
            try:
                settings = load_settings()
                display_accounts(settings.accounts)
            except ConfigurationError as exc:
                print(f"\n{error}{r} {exc}{rs}")
            pause()
        elif choice == "3":
            return 0
        else:
            print(f"{error}{r} Choose 1, 2, or 3.{rs}")
            time.sleep(1)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        return menu_main()
    if args[0] == "--worker":
        return worker_main(args[1:])
    if len(args) == 3:
        # Compatibility with the Version 1.2 worker invocation.
        return worker_main(args)
    print(
        "Usage:\n"
        "  python useradderbot.py\n"
        "  python useradderbot.py --worker <phone> <members.csv> <group-id>"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
