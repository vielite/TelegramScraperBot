# TelegramScraperBot

TelegramScraperBot exports member lists that Telegram exposes to the selected
account. When that list is unavailable, it can create a separate
evidence-based export from message history visible to the account. It can
distribute consented member invitations across multiple user accounts.

## Features

- Telegram API credentials loaded from a local `.env` file
- Automatic phone-account migration from the old `vars.txt` format
- Public groups by username or link
- Private groups by invite link or the exact name of an already joined group
- Member activity filters and a separate administrator export
- Secondary evidence export from accessible messages, service events, and
  visible reaction lists
- Multiple account sessions and CSV work distribution
- Windows and Linux worker launching

Private-group support does not bypass Telegram access controls. Each account
must already be a member or have a valid invite link. Direct member export
also depends on whether Telegram allows that account to view the group's
member list. The secondary scan reads only message history already visible to
the account and cannot discover silent or otherwise unobserved members.

## Install

Python 3.10 or newer is recommended.

```bash
python -m pip install -r requirements.txt
```

## Configure API credentials

Copy the example environment file:

```bash
cp .env.example .env
```

On Windows Command Prompt, use `copy .env.example .env`. Then set:

```dotenv
TELEGRAM_API_ID=your_numeric_api_id
TELEGRAM_API_HASH=your_api_hash
```

The bot reads these values directly from `.env`. The file is ignored by Git;
never commit or share it.

## Configure accounts

```bash
python manager.py
```

Choose option 1 and add as many phone numbers as needed. API credentials are
never requested interactively. Phone numbers are saved locally in
`telegram_config.json`, which is ignored by Git and contains no API
credentials.

If an older `vars.txt` or credential-bearing `telegram_config.json` exists,
the manager retains the phone numbers and ignores the old stored credentials.
Credentials are removed from `telegram_config.json` on first load; after
confirming migration, the obsolete `vars.txt` can be deleted.
`TELEGRAM_API_ID` and `TELEGRAM_API_HASH` always come from `.env`.

## Export members

```bash
python scraperbot.py
```

Choose an account, then enter one of:

- `group_username` or `@group_username`
- `https://t.me/group_username`
- `https://t.me/+INVITE_HASH`
- `https://t.me/joinchat/INVITE_HASH`
- the exact title of a private group the selected account already joined

Direct exports are written to `members/members.csv` and, when requested,
`members/admins.csv`. If Telegram does not expose the member list, interrupts
the export, or returns fewer participants than the group's reported count, the
tool offers to scan all accessible history for user evidence. A complete direct
enumeration skips that prompt even when activity filters or bot exclusion
reduce the number of CSV rows. The secondary scan starts immediately after
confirmation without a separate history-limit prompt.

The secondary result is written separately to
`members/hidden_members.csv`. It combines:

- human users who authored visible messages;
- users named by visible add, join-by-link, join-by-request, and leave/removal
  service messages; and
- human reaction identities that Telegram makes visible. Reaction lists are
  fetched page by page only when Telegram reports `can_see_list`; denied,
  anonymous, bot, deleted-user, and send-as-channel reactions are skipped.

Evidence columns include `user_id`, `username`, `authored_messages`,
`join_events`, `reaction_messages`, `last_membership_event`, `first_observed`,
`last_observed`, `sources`, `source_account`, and `membership_status`.
Membership status means:

- `current_member_verified`: also seen in the direct member enumeration;
- `historically_joined`: an add or join event was observed;
- `observed_active`: the user authored or reacted to a visible message;
- `left_or_removed`: the newest relevant evidence is a leave/removal event;
- `membership_unverified`: evidence exists but current membership is unknown.

An old join event or a reaction does not prove current membership. Activity
filters use the latest authored-message or reaction activity, not join/leave
events or the user's possibly private presence status. “Not active in the last
month” therefore means no visible authored message or reaction was found in
that window; it does not prove inactivity.

This export is not a complete membership list: silent members are absent,
inaccessible or deleted history is unavailable, and anonymous or
send-as-channel activity cannot identify a user. Access hashes are tied to the
account/session that obtained them, so keep each value with its
`source_account` and do not assume it is portable to another account.

## Add members

```bash
python useradderbot.py
```

The interactive menu lets you:

1. Choose a CSV file (`members/members.csv` is the default).
2. Select the exact configured phone accounts to use, such as `1,3`, or enter
   `all`.
3. Set how many CSV member rows each phone account should process.
4. Enter the destination public username/link, private invite link, or exact
   joined-group title.
5. Review and confirm the operation before any CSV is changed.

`python tgadderbot.py` remains available as an alias for the same menu.

Each operation creates a directory under `members/jobs/` containing an
untouched source backup and a resumable batch CSV for every phone account.
Rows that were not distributed remain in the source CSV. If a worker cannot
be launched, its rows are returned to the source CSV.

For a private group, every selected sending account must be able to access it.
Accounts also need permission to invite members. “Members per phone” is the
number of CSV rows assigned to that account; actual additions may be fewer
because of privacy settings, existing membership, permissions, or rate limits.

Only invite users who have consented. Appearing in message history or an
observed-author export does not establish consent. Follow Telegram's Terms of
Service, rate limits, privacy settings, and the rules of both groups.

See [HOW_TO_USE.txt](HOW_TO_USE.txt) for the step-by-step flow.

## Author

vielite
