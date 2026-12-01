"""Interactive Telegram login, preferring the Telegram app.

Telethon's ``start()`` helper hides where the login code was sent. That is a
problem for numbers where Telegram prefers the app or a call over SMS. This
module keeps the login flow explicit: it offers Telegram app QR login first,
then falls back to a code, shows where the code was sent, and allows resending
or skipping an account.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from getpass import getpass

from telethon import errors
from telethon.tl.types import auth as auth_types

from account_store import DEFAULT_COUNTRY_CODE, normalize_phone, phone_warning


def describe_code_destination(sent) -> str:
    """Return a human-readable description of where the code was sent."""

    code_type = getattr(sent, "type", None)
    if isinstance(code_type, auth_types.SentCodeTypeApp):
        return "the Telegram app on another logged-in device"
    if isinstance(code_type, auth_types.SentCodeTypeSms):
        return "an SMS"
    if isinstance(code_type, auth_types.SentCodeTypeCall):
        return "a phone call"
    if isinstance(code_type, auth_types.SentCodeTypeFlashCall):
        return "a flash call"
    if isinstance(code_type, auth_types.SentCodeTypeMissedCall):
        return "a missed call"
    if isinstance(code_type, auth_types.SentCodeTypeEmailCode):
        return "the account email"
    if isinstance(code_type, auth_types.SentCodeTypeFragmentSms):
        return "a Fragment SMS"
    return "Telegram"


def _qrcode_available() -> bool:
    try:
        import qrcode  # noqa: F401
    except ImportError:
        return False
    return True


def _render_qr(url: str) -> None:
    import qrcode

    qr = qrcode.QRCode(border=1)
    qr.add_data(url)
    qr.make(fit=True)
    qr.print_ascii(invert=True)


def _finish_qr_login(client, phone: str, user=None) -> bool:
    """Verify that the app authorized the expected account."""

    me = user or client.get_me()
    authorized_phone = (
        normalize_phone(me.phone) if me and getattr(me, "phone", None) else ""
    )
    if authorized_phone and authorized_phone != phone:
        print(
            f"[!] The Telegram app authorized {authorized_phone}, "
            f"but this account is stored as {phone}."
        )
        print("[!] Remove this account and add it with the number you scanned.")
        try:
            client.log_out()
        except Exception:
            pass
        return False

    print(f"[+] Logged in via Telegram app - {authorized_phone or phone}")
    return True


def authorize_with_qr(
    client,
    phone: str,
    *,
    timeout: float = 90.0,
    qr_timeout: float = 30.0,
    password_prompt=getpass,
) -> bool:
    """Log in by scanning a QR code with an already-authorized Telegram app."""

    phone = normalize_phone(phone)
    client.connect()
    if client.is_user_authorized():
        return True

    if not _qrcode_available():
        print("[i] Install 'qrcode' to use Telegram app QR login: pip install qrcode")
        return False

    loop = client.loop
    if loop.is_running():
        print("[!] QR login requires the synchronous Telegram client.")
        return False

    print("[i] Preferred login: Telegram app QR code (no SMS needed).")
    print("[i] In Telegram, open Settings > Devices > Link Desktop Device.")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qr = client.qr_login()
        print("\n[i] Scan this QR code with the Telegram app:\n")
        _render_qr(qr.url)
        print(f"\n[i] Or open this link on the phone: {qr.url}\n")

        expires_in = (qr.expires - datetime.now(timezone.utc)).total_seconds()
        wait_for = max(
            1.0,
            min(qr_timeout, expires_in, deadline - time.monotonic()),
        )
        try:
            user = loop.run_until_complete(qr.wait(timeout=wait_for))
        except asyncio.TimeoutError:
            print("[i] QR code expired; generating a new one...")
            continue
        except errors.SessionPasswordNeededError:
            try:
                client.sign_in(password=password_prompt("Two-step password: "))
            except errors.PasswordHashInvalidError:
                print("[!] Invalid two-step password.")
                return False
            return _finish_qr_login(client, phone)
        except Exception as exc:
            print(f"[!] QR login failed: {exc}")
            return False

        return _finish_qr_login(client, phone, user)

    print("[!] QR login timed out.")
    return False


def authorize_with_code(
    client,
    phone: str,
    *,
    allow_skip: bool = True,
    max_attempts: int = 5,
    prompt=input,
    password_prompt=getpass,
) -> bool:
    """Connect ``client`` and log in with a Telegram login code."""

    phone = normalize_phone(phone)
    client.connect()
    if client.is_user_authorized():
        return True

    try:
        sent = client.send_code_request(phone)
    except errors.PhoneNumberInvalidError:
        print(f"[!] Telegram rejected {phone}.")
        warning = phone_warning(phone)
        if warning:
            print(f"[!] {warning}")
        else:
            print(f"[!] Use international format (+{DEFAULT_COUNTRY_CODE}...).")
        return False
    except errors.FloodWaitError as exc:
        print(f"[!] Telegram flood wait: {exc.seconds}s. Try again later.")
        return False

    print(f"[i] Login code sent to {describe_code_destination(sent)}.")
    if isinstance(getattr(sent, "type", None), auth_types.SentCodeTypeApp):
        print("[i] Open Telegram on a device where this account is already signed in.")

    for _ in range(max_attempts):
        hint = " [r=resend, s=skip]" if allow_skip else ""
        code = prompt(f"Login code{hint}: ").strip()

        if allow_skip and code.lower() == "s":
            return False

        if code.lower() == "r":
            try:
                sent = client.send_code_request(phone)
            except errors.FloodWaitError as exc:
                print(f"[!] Telegram flood wait: {exc.seconds}s.")
                continue
            print(f"[i] New code sent to {describe_code_destination(sent)}.")
            continue

        try:
            client.sign_in(phone, code=code)
            print("[+] Logged in.")
            return True
        except errors.SessionPasswordNeededError:
            try:
                client.sign_in(password=password_prompt("Two-step password: "))
                print("[+] Logged in.")
                return True
            except errors.PasswordHashInvalidError:
                print("[!] Invalid two-step password.")
                return False
        except errors.PhoneCodeInvalidError:
            print("[!] Invalid code.")
        except errors.PhoneCodeEmptyError:
            print("[!] Enter the code.")
        except errors.PhoneCodeExpiredError:
            print("[!] Code expired; requesting a new one.")
            try:
                sent = client.send_code_request(phone)
            except errors.FloodWaitError as exc:
                print(f"[!] Telegram flood wait: {exc.seconds}s.")
                return False
            print(f"[i] New code sent to {describe_code_destination(sent)}.")
        except errors.FloodWaitError as exc:
            print(f"[!] Telegram flood wait: {exc.seconds}s.")
            return False

    print("[!] Too many invalid code attempts.")
    return False


def authorize(
    client,
    phone: str,
    *,
    prefer_qr: bool = True,
    allow_sms_fallback: bool = True,
    allow_skip: bool = True,
    max_attempts: int = 5,
    prompt=input,
    password_prompt=getpass,
) -> bool:
    """Connect and log in, preferring the Telegram app QR code.

    ``PhoneNumberBannedError`` is intentionally not caught here so callers can
    remove or report banned accounts.
    """

    phone = normalize_phone(phone)
    warning = phone_warning(phone)
    if warning:
        print(f"[i] {warning}")
    client.connect()
    if client.is_user_authorized():
        return True

    if prefer_qr and hasattr(client, "qr_login"):
        if not _qrcode_available():
            print(
                "[i] Install 'qrcode' to log in with the Telegram app: "
                "pip install qrcode"
            )
            print("[i] Falling back to a login code.")
        else:
            choice = prompt(
                "Login method: [1] Telegram app QR (recommended), "
                "[2] SMS/login code [1]: "
            ).strip().lower()
            if choice not in {"2", "sms", "code"}:
                if authorize_with_qr(
                    client,
                    phone,
                    password_prompt=password_prompt,
                ):
                    return True
                if not allow_sms_fallback:
                    return False
                answer = prompt("Use a login code instead? [y/N]: ").strip().lower()
                if answer != "y":
                    return False

    return authorize_with_code(
        client,
        phone,
        allow_skip=allow_skip,
        max_attempts=max_attempts,
        prompt=prompt,
        password_prompt=password_prompt,
    )
