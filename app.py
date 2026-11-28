"""Unified interactive menu for TelegramScraperBot.

Run ``python app.py`` to reach every operation from one place:

* phone-account management (add, filter banned, list, delete)
* member / administrator / observed-author exports
* CSV-based member adding
* configuration, export, and job-history inspection

The menu delegates to the existing modules so their behaviour, safety
prompts, and worker launching stay unchanged.
"""

from __future__ import annotations

import csv
import datetime
import os
import sys
import time
from pathlib import Path

try:
    from colorama import Fore, init

    init()
    LG = Fore.LIGHTGREEN_EX
    R = Fore.RED
    G = Fore.GREEN
    W = Fore.WHITE
    CY = Fore.CYAN
    YE = Fore.YELLOW
    RESET = Fore.RESET
except ImportError:  # Keep the launcher usable enough to show a helpful error.
    class _NoColor:
        def __getattr__(self, _name: str) -> str:
            return ""

    Fore = _NoColor()  # type: ignore[assignment]
    LG = R = G = W = CY = YE = RESET = ""


PROJECT_ROOT = Path(__file__).resolve().parent
MEMBERS_DIR = PROJECT_ROOT / "members"
JOBS_DIR = MEMBERS_DIR / "jobs"
SESSIONS_DIR = PROJECT_ROOT / "sessions"


def banner() -> None:
    try:
        import pyfiglet
    except ImportError:
        print(f"{LG}Telegram Scraper Bot{RESET}")
    else:
        figure = pyfiglet.Figlet(font="slant")
        print(f"{LG}{figure.renderText('Telegram')}{RESET}")
    print(f"{R}  Unified Menu | Version 1.4 | Author: vielite{RESET}\n")


def clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def pause() -> None:
    try:
        input(f"\n{LG}Press enter to return to the menu...{RESET}")
    except (EOFError, KeyboardInterrupt):
        print()


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def csv_summary(path: Path) -> str:
    try:
        stat = path.stat()
    except OSError:
        return "unreadable"

    modified = datetime.datetime.fromtimestamp(stat.st_mtime).strftime(
        "%Y-%m-%d %H:%M"
    )
    rows: int | None = None
    try:
        with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
            reader = csv.reader(handle)
            next(reader, None)
            rows = sum(1 for _ in reader)
    except OSError:
        pass

    row_text = f"{rows} row(s)" if rows is not None else "row count unavailable"
    return f"{row_text}, {human_size(stat.st_size)}, modified {modified}"


def dependency_error(exc: ImportError) -> None:
    print(f"\n{R}[!] Missing dependency: {exc}{RESET}")
    print(
        f"{YE}Install the requirements with: "
        f"python -m pip install -r requirements.txt{RESET}"
    )
    pause()


def accounts_menu() -> None:
    import manager

    settings, notice = manager.load_initial_settings()

    while True:
        clear_screen()
        banner()
        print(f"{LG}Manage phone accounts{RESET}\n")
        if notice:
            print(f"{YE}[i] {notice}{RESET}\n")
            notice = None

        print(f"{LG}[1]{RESET} Add new accounts")
        print(f"{LG}[2]{RESET} Filter all banned accounts")
        print(f"{LG}[3]{RESET} List all accounts")
        print(f"{LG}[4]{RESET} Delete a specific account")
        print(f"{LG}[5]{RESET} Back to main menu")

        try:
            choice = input(f"\nEnter your choice: {R}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return

        if choice == "1":
            try:
                settings = manager.add_accounts(settings)
            except Exception as exc:  # Configuration or login/save failure.
                notice = f"Could not add accounts: {exc}"
        elif choice == "2":
            try:
                settings = manager.filter_banned_accounts(settings)
            except Exception as exc:
                notice = f"Could not filter accounts: {exc}"
        elif choice == "3":
            manager.list_accounts(settings)
        elif choice == "4":
            try:
                settings = manager.delete_account(settings)
            except Exception as exc:
                notice = f"Could not delete account: {exc}"
        elif choice == "5":
            return
        else:
            print(f"{R}[!] Enter a number from 1 to 5.{RESET}")
            time.sleep(1)


def export_members_menu() -> None:
    import scraperbot

    clear_screen()
    banner()
    print(f"{LG}Export group members{RESET}")
    print(
        f"{YE}This runs the same export flow as scraperbot.py: choose an "
        f"account, group, activity filter, and optional hidden-member scan.{RESET}\n"
    )
    try:
        scraperbot.main()
    except KeyboardInterrupt:
        print(f"\n{YE}Export cancelled.{RESET}")
    except Exception as exc:
        print(f"\n{R}[!] Export failed: {exc}{RESET}")
    pause()


def add_members_menu() -> None:
    import useradderbot

    clear_screen()
    banner()
    print(f"{LG}Add members to a group{RESET}")
    print(
        f"{YE}This runs the same CSV distribution flow as useradderbot.py. "
        f"Review the summary and confirm before any CSV is changed.{RESET}\n"
    )
    try:
        useradderbot.run_operation()
    except KeyboardInterrupt:
        print(f"\n{YE}Operation cancelled.{RESET}")
    except Exception as exc:
        print(f"\n{R}[!] Could not run the adding operation: {exc}{RESET}")
    pause()


def show_status() -> None:
    clear_screen()
    banner()
    print(f"{LG}Configuration & status{RESET}\n")

    env_path = PROJECT_ROOT / ".env"
    if env_path.is_file():
        try:
            from account_store import load_api_credentials

            load_api_credentials(env_path)
            print("  .env: found (API ID and hash configured)")
        except Exception as exc:
            print(f"  .env: found but invalid: {exc}")
    else:
        print(
            f"  .env: {R}MISSING{RESET} "
            f"(copy .env.example to .env and set the API credentials)"
        )

    settings = None
    try:
        from account_store import load_settings

        settings = load_settings(required=False)
    except Exception as exc:
        print(f"  Accounts: could not load ({exc})")

    if settings is not None:
        print(f"  Accounts: {len(settings.accounts)} configured")
        for index, phone in enumerate(settings.accounts):
            print(f"    [{index}] {phone}")
    else:
        print("  Accounts: unavailable")

    session_files = (
        sorted(SESSIONS_DIR.glob("*.session"))
        if SESSIONS_DIR.exists()
        else []
    )
    print(f"\n  Session files: {len(session_files)}")
    for path in session_files:
        print(f"    {path.name}")

    print("\n  Output files:")
    for name in ("members.csv", "admins.csv", "hidden_members.csv"):
        path = MEMBERS_DIR / name
        relative = path.relative_to(PROJECT_ROOT)
        if path.exists():
            print(f"    {relative}: {csv_summary(path)}")
        else:
            print(f"    {relative}: not created yet")

    jobs = (
        [path for path in JOBS_DIR.iterdir() if path.is_dir()]
        if JOBS_DIR.exists()
        else []
    )
    print(f"\n  Job directories: {len(jobs)}")
    pause()


def show_exports() -> None:
    clear_screen()
    banner()
    print(f"{LG}Exported files{RESET}\n")

    if not MEMBERS_DIR.exists():
        print("  members/ does not exist yet.")
    else:
        files = sorted(
            path for path in MEMBERS_DIR.glob("*.csv") if path.is_file()
        )
        if not files:
            print("  No CSV exports found in members/.")
        for path in files:
            print(f"  {path.relative_to(PROJECT_ROOT)}")
            print(f"    {csv_summary(path)}")

    print()
    pause()


def show_jobs() -> None:
    clear_screen()
    banner()
    print(f"{LG}Job history{RESET}\n")

    if not JOBS_DIR.exists():
        print("  No jobs have been created yet.")
    else:
        jobs = sorted(
            path for path in JOBS_DIR.iterdir() if path.is_dir()
        )
        if not jobs:
            print("  No job directories found.")
        for job in jobs:
            files = sorted(job.glob("*.csv"))
            print(f"  {job.name}")
            print(f"    CSV files: {len(files)}")
            for path in files:
                print(f"      {path.name}: {csv_summary(path)}")

    print()
    pause()


def main() -> int:
    while True:
        clear_screen()
        banner()
        print(f"{LG}[1]{RESET} Manage phone accounts")
        print(f"{LG}[2]{RESET} Export group members")
        print(f"{LG}[3]{RESET} Add members to a group")
        print(f"{LG}[4]{RESET} Configuration & status")
        print(f"{LG}[5]{RESET} Show exported files")
        print(f"{LG}[6]{RESET} Show job history")
        print(f"{LG}[7]{RESET} Quit")

        try:
            choice = input(f"\nEnter your choice: {R}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0

        try:
            if choice == "1":
                accounts_menu()
            elif choice == "2":
                export_members_menu()
            elif choice == "3":
                add_members_menu()
            elif choice == "4":
                show_status()
            elif choice == "5":
                show_exports()
            elif choice == "6":
                show_jobs()
            elif choice == "7":
                clear_screen()
                banner()
                return 0
            else:
                print(f"{R}[!] Enter a number from 1 to 7.{RESET}")
                time.sleep(1)
        except ImportError as exc:
            dependency_error(exc)
        except KeyboardInterrupt:
            print(f"\n{YE}Cancelled.{RESET}")
            pause()
        except Exception as exc:
            print(f"\n{R}[!] Unexpected error: {exc}{RESET}")
            pause()


if __name__ == "__main__":
    sys.exit(main())
