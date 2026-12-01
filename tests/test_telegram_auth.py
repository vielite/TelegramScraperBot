import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from telethon import errors
from telethon.tl.types import auth

from telegram_auth import authorize, authorize_with_qr, describe_code_destination


class FakeClient:
    def __init__(self, authorized=False, sign_in_errors=None):
        self.authorized = authorized
        self.sent = SimpleNamespace(type=auth.SentCodeTypeSms(length=5))
        self.connect_calls = 0
        self.code_requests = []
        self.sign_ins = []
        self.sign_in_errors = list(sign_in_errors or [])

    def connect(self):
        self.connect_calls += 1

    def is_user_authorized(self):
        return self.authorized

    def send_code_request(self, phone):
        self.code_requests.append(phone)
        return self.sent

    def sign_in(self, phone=None, code=None, password=None):
        self.sign_ins.append((phone, code, password))
        if self.sign_in_errors:
            raise self.sign_in_errors.pop(0)
        return True

    def get_me(self):
        return SimpleNamespace(phone="4915112345678")


class FakeQR:
    def __init__(self, phone="4915112345678"):
        self.url = "tg://login?token=test"
        self.phone = phone
        self.expires = datetime.now(timezone.utc) + timedelta(seconds=30)

    def wait(self, timeout=None):
        return SimpleNamespace(phone=self.phone)


class FakeLoop:
    def is_running(self):
        return False

    def run_until_complete(self, coro):
        return coro


class Fake2FAQR(FakeQR):
    def wait(self, timeout=None):
        raise errors.SessionPasswordNeededError(request=None)


class FakeQRClient(FakeClient):
    def __init__(self, phone="4915112345678", qr=None):
        super().__init__()
        self.loop = FakeLoop()
        self.qr = qr or FakeQR(phone)
        self.logged_out = False

    def qr_login(self):
        return self.qr

    def log_out(self):
        self.logged_out = True


class CodeDestinationTests(unittest.TestCase):
    def test_known_destinations(self):
        cases = [
            (auth.SentCodeTypeApp(length=5), "the Telegram app"),
            (auth.SentCodeTypeSms(length=5), "an SMS"),
            (auth.SentCodeTypeCall(length=5), "a phone call"),
            (auth.SentCodeTypeFlashCall(pattern="123"), "a flash call"),
            (auth.SentCodeTypeMissedCall(prefix="123", length=5), "a missed call"),
            (auth.SentCodeTypeEmailCode(email_pattern="x", length=5), "the account email"),
            (auth.SentCodeTypeFragmentSms(url="https://x", length=5), "a Fragment SMS"),
        ]
        for code_type, expected in cases:
            with self.subTest(code_type=type(code_type).__name__):
                sent = SimpleNamespace(type=code_type)
                self.assertIn(expected, describe_code_destination(sent))


class AuthorizeTests(unittest.TestCase):
    def test_normalizes_phone_and_logs_in(self):
        client = FakeClient()
        ok = authorize(client, "0151 12345678", prompt=lambda _: "12345")
        self.assertTrue(ok)
        self.assertEqual(client.code_requests, ["+4915112345678"])
        self.assertEqual(
            client.sign_ins,
            [("+4915112345678", "12345", None)],
        )

    def test_resend_requests_a_new_code(self):
        client = FakeClient()
        responses = iter(["r", "12345"])
        ok = authorize(
            client,
            "+4915112345678",
            prompt=lambda _: next(responses),
        )
        self.assertTrue(ok)
        self.assertEqual(len(client.code_requests), 2)

    def test_skip_returns_false(self):
        client = FakeClient()
        ok = authorize(client, "+4915112345678", prompt=lambda _: "s")
        self.assertFalse(ok)
        self.assertEqual(client.sign_ins, [])

    def test_two_step_password_is_handled(self):
        client = FakeClient(
            sign_in_errors=[errors.SessionPasswordNeededError(request=None)]
        )
        ok = authorize(
            client,
            "+4915112345678",
            prompt=lambda _: "12345",
            password_prompt=lambda _: "secret",
        )
        self.assertTrue(ok)
        self.assertEqual(client.sign_ins[-1], (None, None, "secret"))

    def test_invalid_code_retries(self):
        client = FakeClient(
            sign_in_errors=[errors.PhoneCodeInvalidError(request=None)]
        )
        responses = iter(["11111", "22222"])
        ok = authorize(
            client,
            "+4915112345678",
            prompt=lambda _: next(responses),
        )
        self.assertTrue(ok)
        self.assertEqual(len(client.sign_ins), 2)

    def test_banned_account_is_raised_to_caller(self):
        client = FakeClient()
        client.send_code_request = lambda phone: (_ for _ in ()).throw(
            errors.PhoneNumberBannedError(request=None)
        )
        with self.assertRaises(errors.PhoneNumberBannedError):
            authorize(client, "+4915112345678", prompt=lambda _: "12345")


class QRLoginTests(unittest.TestCase):
    def test_qr_login_normalizes_and_succeeds(self):
        client = FakeQRClient()
        with (
            patch("telegram_auth._qrcode_available", return_value=True),
            patch("telegram_auth._render_qr") as render,
        ):
            ok = authorize_with_qr(client, "0151 12345678")

        self.assertTrue(ok)
        render.assert_called_once()
        self.assertFalse(client.logged_out)

    def test_qr_login_rejects_a_different_account(self):
        client = FakeQRClient(phone="4915199999999")
        with (
            patch("telegram_auth._qrcode_available", return_value=True),
            patch("telegram_auth._render_qr"),
        ):
            ok = authorize_with_qr(client, "0151 12345678")

        self.assertFalse(ok)
        self.assertTrue(client.logged_out)

    def test_qr_login_handles_two_step_password(self):
        client = FakeQRClient(qr=Fake2FAQR())
        with (
            patch("telegram_auth._qrcode_available", return_value=True),
            patch("telegram_auth._render_qr"),
        ):
            ok = authorize_with_qr(
                client,
                "0151 12345678",
                password_prompt=lambda _: "secret",
            )

        self.assertTrue(ok)
        self.assertEqual(client.sign_ins[-1], (None, None, "secret"))

    def test_authorize_prefers_qr_by_default(self):
        client = FakeQRClient()
        with (
            patch("telegram_auth._qrcode_available", return_value=True),
            patch("telegram_auth.authorize_with_qr", return_value=True) as qr,
        ):
            ok = authorize(client, "+4915112345678", prompt=lambda _: "1")

        self.assertTrue(ok)
        qr.assert_called_once()

    def test_authorize_can_choose_sms(self):
        client = FakeQRClient()
        responses = iter(["2", "12345"])
        with patch("telegram_auth._qrcode_available", return_value=True):
            ok = authorize(
                client,
                "+4915112345678",
                prompt=lambda _: next(responses),
            )

        self.assertTrue(ok)
        self.assertEqual(client.code_requests, ["+4915112345678"])

    def test_authorize_falls_back_to_code_when_qr_fails(self):
        client = FakeQRClient()
        responses = iter(["1", "y", "12345"])
        with (
            patch("telegram_auth._qrcode_available", return_value=True),
            patch("telegram_auth.authorize_with_qr", return_value=False),
        ):
            ok = authorize(
                client,
                "+4915112345678",
                prompt=lambda _: next(responses),
            )

        self.assertTrue(ok)
        self.assertEqual(client.code_requests, ["+4915112345678"])


if __name__ == "__main__":
    unittest.main()
