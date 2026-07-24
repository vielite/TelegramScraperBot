"""Telegram API credential loading and phone-account storage.

API credentials are loaded from the project's local ``.env`` file. Phone
numbers are stored separately in ``telegram_config.json``. Version 1.1 stored
``[api_id, api_hash, phone]`` records in ``vars.txt``; those phone numbers are
still imported automatically, but the embedded credentials are ignored.
"""

from __future__ import annotations

import json
import os
import pickle
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parent
ENV_PATH = PROJECT_ROOT / ".env"
CONFIG_PATH = PROJECT_ROOT / "telegram_config.json"
LEGACY_CONFIG_PATH = PROJECT_ROOT / "vars.txt"
API_ID_KEY = "TELEGRAM_API_ID"
API_HASH_KEY = "TELEGRAM_API_HASH"


class ConfigurationError(ValueError):
    """Raised when the Telegram configuration is missing or invalid."""


@dataclass
class TelegramSettings:
    api_id: int
    api_hash: str
    accounts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MigrationResult:
    settings: TelegramSettings
    credential_pair_count: int


def normalize_phone(phone: object) -> str:
    """Return a phone number without whitespace."""

    return "".join(str(phone).split())


def _deduplicate_phones(phones: Iterable[object]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in phones:
        phone = normalize_phone(value)
        if phone and phone not in seen:
            result.append(phone)
            seen.add(phone)
    return result


def load_api_credentials(
    env_path: Path | str = ENV_PATH,
) -> tuple[int, str]:
    """Load and validate Telegram API credentials from a specific .env file."""

    path = Path(env_path)
    if not path.is_file():
        raise ConfigurationError(
            f"No .env file found at {path}. Copy .env.example to .env and "
            f"set {API_ID_KEY} and {API_HASH_KEY}."
        )

    try:
        values = dotenv_values(path)
    except (OSError, UnicodeError) as exc:
        raise ConfigurationError(f"Cannot read {path}: {exc}") from exc

    raw_api_id = values.get(API_ID_KEY)
    raw_api_hash = values.get(API_HASH_KEY)
    try:
        if isinstance(raw_api_id, bool) or raw_api_id is None:
            raise TypeError
        api_id = int(raw_api_id)
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(
            f"{API_ID_KEY} in {path.name} must be a positive integer"
        ) from exc

    if api_id <= 0:
        raise ConfigurationError(
            f"{API_ID_KEY} in {path.name} must be a positive integer"
        )
    if not isinstance(raw_api_hash, str) or not raw_api_hash.strip():
        raise ConfigurationError(
            f"{API_HASH_KEY} in {path.name} cannot be empty"
        )
    return api_id, raw_api_hash.strip()


def _validate_accounts(data: object) -> list[str]:
    if not isinstance(data, dict):
        raise ConfigurationError("telegram_config.json must contain a JSON object")

    accounts = data.get("accounts", [])
    if not isinstance(accounts, list):
        raise ConfigurationError("accounts must be a JSON list")
    if any(not isinstance(phone, str) for phone in accounts):
        raise ConfigurationError("every account must be stored as a phone-number string")
    return _deduplicate_phones(accounts)


def save_settings(
    settings: TelegramSettings,
    config_path: Path | str = CONFIG_PATH,
) -> None:
    """Atomically save phone numbers without persisting API credentials."""

    path = Path(config_path)
    accounts = _validate_accounts({"accounts": settings.accounts})
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"accounts": accounts}

    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.chmod(temporary_name, 0o600)
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def _read_legacy_records(path: Path) -> list[object]:
    records: list[object] = []
    try:
        with path.open("rb") as handle:
            while True:
                try:
                    records.append(pickle.load(handle))
                except EOFError:
                    break
    except FileNotFoundError:
        return []
    except (pickle.UnpicklingError, AttributeError, ValueError) as exc:
        raise ConfigurationError(f"Cannot read legacy account file {path}") from exc
    except OSError as exc:
        raise ConfigurationError(
            f"Cannot read legacy account file {path}: {exc}"
        ) from exc
    return records


def migrate_legacy_settings(
    config_path: Path | str = CONFIG_PATH,
    legacy_path: Path | str = LEGACY_CONFIG_PATH,
    env_path: Path | str = ENV_PATH,
) -> MigrationResult | None:
    """Import phone numbers while ignoring credentials embedded in vars.txt."""

    destination = Path(config_path)
    if destination.exists():
        return None

    records = _read_legacy_records(Path(legacy_path))
    credential_pairs: list[tuple[int, str]] = []
    phones: list[str] = []

    for record in records:
        if not isinstance(record, (list, tuple)) or len(record) < 3:
            continue
        phone = normalize_phone(record[2])
        if phone:
            phones.append(phone)
        try:
            api_id = int(record[0])
        except (TypeError, ValueError):
            continue
        api_hash = str(record[1]).strip()
        if api_id > 0 and api_hash:
            credential_pairs.append((api_id, api_hash))

    if not phones:
        return None

    api_id, api_hash = load_api_credentials(env_path)
    settings = TelegramSettings(
        api_id=api_id,
        api_hash=api_hash,
        accounts=_deduplicate_phones(phones),
    )
    save_settings(settings, destination)
    return MigrationResult(
        settings=settings,
        credential_pair_count=len(set(credential_pairs)),
    )


def load_settings(
    config_path: Path | str = CONFIG_PATH,
    legacy_path: Path | str = LEGACY_CONFIG_PATH,
    env_path: Path | str = ENV_PATH,
    *,
    required: bool = True,
    migrate: bool = True,
) -> TelegramSettings | None:
    """Load .env credentials and the separately stored phone-account list."""

    path = Path(config_path)
    if not path.exists() and migrate:
        migrated = migrate_legacy_settings(path, legacy_path, env_path)
        if migrated is not None:
            return migrated.settings

    api_id, api_hash = load_api_credentials(env_path)
    if not path.exists():
        if required:
            raise ConfigurationError(
                "No Telegram phone accounts found. Run manager.py first."
            )
        return TelegramSettings(api_id=api_id, api_hash=api_hash, accounts=[])

    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"Invalid JSON in {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigurationError(f"Cannot read {path}: {exc}") from exc

    settings = TelegramSettings(
        api_id=api_id,
        api_hash=api_hash,
        accounts=_validate_accounts(data),
    )
    if isinstance(data, dict) and ("api_id" in data or "api_hash" in data):
        save_settings(settings, path)
    return settings
