from __future__ import annotations

import os
import random
from pathlib import Path
from time import sleep

import pyfiglet
from colorama import Fore, init
from telethon.errors import PhoneNumberBannedError
from telethon.sync import TelegramClient

from account_store import (
    ENV_PATH,
    ConfigurationError,
    TelegramSettings,
    load_settings,
    migrate_legacy_settings,
    migrate_session_name,
    normalize_phone,
    save_settings,
    validate_phone,
)
from telegram_auth import authorize


init()

lg = Fore.LIGHTGREEN_EX
w = Fore.WHITE
cy = Fore.CYAN
ye = Fore.YELLOW
r = Fore.RED
n = Fore.RESET
colors = [lg, r, w, cy, ye]

PROJECT_ROOT = Path(__file__).resolve().parent
SESSIONS_DIR = PROJECT_ROOT / "sessions"


def banner() -> None:
    figure = pyfiglet.Figlet(font="slant")
    print(f"{random.choice(colors)}{figure.renderText('Telegram')}{n}")
    print(f"{r}  Version: 1.4 | Author: vielite{n}\n")


def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def pause() -> None:
    input(f"\n{lg}Press enter to return to the main menu...{n}")


def session_name(phone: str) -> str:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return str(SESSIONS_DIR / phone)


def require_settings(
    settings: TelegramSettings | None,
) -> TelegramSettings:
    if settings is not None:
        return settings
    loaded = load_settings(required=False)
    assert loaded is not None
    return loaded


def add_accounts(settings: TelegramSettings | None) -> TelegramSettings:
    settings = require_settings(settings)
    assert settings is not None

    newly_added: list[str] = []
    while True:
        raw_phone = input(f"\n{lg}Enter Phone Number: {r}").strip()
        phone = normalize_phone(raw_phone)
        problem = validate_phone(phone)
        if problem:
            print(f"{r}[!] {problem}{n}")
            print(
                f"{ye}[i] German numbers can be entered as +49..., 0049..., "
                f"0151..., or +49 (0) 151....{n}"
            )
            continue
        migrate_session_name(raw_phone, phone)
        if phone in settings.accounts or phone in newly_added:
            print(f"{ye}[i] {phone} is already stored.{n}")
        else:
            newly_added.append(phone)

        again = input("\nDo you want to add another account? [y/n]: ").strip()
        if again.lower() != "y":
            break

    settings.accounts.extend(newly_added)
    save_settings(settings)
    print(
        f"\n{lg}[i] Saved {len(newly_added)} account(s). "
        f"API credentials were loaded from {ENV_PATH.name}."
        f"{n}"
    )

    if newly_added:
        print(f"\n{lg}[*] Logging in from new accounts...{n}\n")
    for phone in newly_added:
        client = TelegramClient(
            session_name(phone),
            settings.api_id,
            settings.api_hash,
        )
        try:
            if authorize(client, phone):
                print(f"{lg}[+] Logged in - {phone}{n}")
            else:
                print(f"{ye}[i] Skipped login for {phone}.{n}")
        except PhoneNumberBannedError:
            print(f"{r}[!] {phone} is banned; use option 2 to remove it.{n}")
        except Exception as exc:
            print(f"{r}[!] Could not log in {phone}: {exc}{n}")
        finally:
            client.disconnect()
    pause()
    return settings


def filter_banned_accounts(settings: TelegramSettings | None) -> TelegramSettings | None:
    if settings is None or not settings.accounts:
        print(f"\n{r}[!] There are no accounts. Add one first.{n}")
        sleep(2)
        return settings

    banned: list[str] = []
    for phone in settings.accounts:
        client = TelegramClient(
            session_name(phone),
            settings.api_id,
            settings.api_hash,
        )
        try:
            client.connect()
            if not client.is_user_authorized():
                authorize(client, phone)
        except PhoneNumberBannedError:
            print(f"{r}[!] {phone} is banned.{n}")
            banned.append(phone)
        except Exception as exc:
            print(f"{ye}[i] Could not check {phone}; keeping it: {exc}{n}")
        finally:
            client.disconnect()

    if banned:
        settings.accounts = [
            phone for phone in settings.accounts if phone not in banned
        ]
        save_settings(settings)
        print(f"\n{lg}[i] Removed {len(banned)} banned account(s).{n}")
    else:
        print(f"\n{lg}Congrats! No banned accounts were found.{n}")
    pause()
    return settings


def list_accounts(settings: TelegramSettings | None) -> None:
    if settings is None:
        print(f"\n{ye}[i] Telegram settings could not be loaded.{n}")
        pause()
        return

    print(f"\n{lg}API credentials: loaded from {ENV_PATH.name}")
    print("Accounts")
    print("========")
    if not settings.accounts:
        print("(none)")
    for index, phone in enumerate(settings.accounts):
        print(f"[{index}] {phone}")
    print(n)
    pause()


def delete_account(settings: TelegramSettings | None) -> TelegramSettings | None:
    if settings is None or not settings.accounts:
        print(f"\n{r}[!] There are no accounts to delete.{n}")
        sleep(2)
        return settings

    print(f"\n{lg}[i] Choose an account to delete{n}\n")
    for index, phone in enumerate(settings.accounts):
        print(f"{lg}[{index}] {phone}{n}")

    try:
        index = int(input(f"\n{lg}[+] Enter a choice: {n}"))
        if index < 0:
            raise IndexError
        phone = settings.accounts[index]
    except (ValueError, IndexError):
        print(f"{r}[!] Invalid account selection.{n}")
        sleep(2)
        return settings

    del settings.accounts[index]
    save_settings(settings)
    for suffix in (".session", ".session-journal"):
        session_file = SESSIONS_DIR / f"{phone}{suffix}"
        try:
            session_file.unlink()
        except FileNotFoundError:
            pass

    print(f"\n{lg}[+] Account and local session deleted: {phone}{n}")
    pause()
    return settings


def load_initial_settings() -> tuple[TelegramSettings | None, str | None]:
    try:
        migration = migrate_legacy_settings()
        if migration is not None:
            message = (
                f"Migrated {len(migration.settings.accounts)} legacy account(s). "
                f"API credentials are loaded from {ENV_PATH.name}; credentials "
                "stored in vars.txt were ignored."
            )
            return migration.settings, message
        return load_settings(required=False, migrate=False), None
    except ConfigurationError as exc:
        return None, f"Configuration error: {exc}"


def main() -> None:
    settings, notice = load_initial_settings()
    while True:
        clear_screen()
        banner()
        if notice:
            print(f"{ye}[i] {notice}{n}\n")
            notice = None

        print(f"{lg}[1] Add new accounts{n}")
        print(f"{lg}[2] Filter all banned accounts{n}")
        print(f"{lg}[3] List all accounts{n}")
        print(f"{lg}[4] Delete a specific account{n}")
        print(f"{lg}[5] Quit{n}")
        choice = input(f"\nEnter your choice: {r}").strip()

        if choice == "1":
            try:
                settings = add_accounts(settings)
            except ConfigurationError as exc:
                notice = f"Configuration error: {exc}"
        elif choice == "2":
            settings = filter_banned_accounts(settings)
        elif choice == "3":
            list_accounts(settings)
        elif choice == "4":
            settings = delete_account(settings)
        elif choice == "5":
            clear_screen()
            banner()
            return
        else:
            notice = "Enter a number from 1 to 5."


if __name__ == "__main__":
    main()
