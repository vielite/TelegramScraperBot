"""Backward-compatible entry point for the interactive member-adder menu."""

from __future__ import annotations

import sys

from useradderbot import (
    Assignment,
    distribute_users,
    launch_workers,
    menu_main,
    read_users,
    rotate_accounts,
    write_users,
)


def main() -> int:
    return menu_main()


if __name__ == "__main__":
    sys.exit(main())
