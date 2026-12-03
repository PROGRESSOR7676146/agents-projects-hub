"""Document uploads get a size-aware time budget and a send lease that outlives it."""

from __future__ import annotations

import hashlib
import inspect
import io
import threading
import time
import unittest
import urllib.error
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.message import Message
from typing import Any
from unittest.mock import patch

from hermes_codex_router.agent_letter_state import LETTER_SEND_LEASE_SECONDS
from hermes_codex_router.agent_mail import MAX_LETTER_BYTES
from hermes_codex_router.artifacts import artifact_spool_root
from hermes_codex_router.state import HubState
from hermes_codex_router.state_runtime_health import RuntimeHealthStateFacade
from hermes_codex_router.telegram import TelegramBotApi, TelegramError
from hermes_codex_router.telegram_transport import (
    DOCUMENT_UPLOAD_MAX_TIMEOUT_SECONDS,
    DOCUMENT_UPLOAD_MIN_TIMEOUT_SECONDS,
    document_send_lease_seconds,
    document_upload_timeout,
)
from tests import test_outbox_sender as fixtures

MIB = 1024 * 1024


class DocumentUploadBudgetTests(unittest.TestCase):
    def test_small_files_keep_the_minimum_budget(self) -> None:
        for size in (0, 1, 64 * 1024, 400 * 1024):
            self.assertEqual(document_upload_timeout(size), DOCUMENT_UPLOAD_MIN_TIMEOUT_SECONDS)

    def test_budget_grows_with_size_and_is_capped(self) -> None:
        sizes = (512 * 1024, MIB, 2 * MIB, 4 * MIB, 50 * MIB)
        budgets = [document_upload_timeout(size) for size in sizes]
        self.assertEqual(budgets, sorted(budgets))
        self.assertGreater(document_upload_timeout(MIB), DOCUMENT_UPLOAD_MIN_TIMEOUT_SECONDS)
        self.assertEqual(document_upload_timeout(50 * MIB), DOCUMENT_UPLOAD_MAX_TIMEOUT_SECONDS)
        # 1 MiB at 13 KiB/s needs ~79 s; 4 MiB fits at 28 KiB/s within the cap.
        self.assertGreaterEqual(document_upload_timeout(MIB), MIB / (13 * 1024))
        self.assertGreaterEqual(document_upload_timeout(4 * MIB), 4 * MIB / (28 * 1024))

    def test_capped_send_stays_below_the_sender_stale_threshold(self) -> None:
        stale_after = (
            inspect.signature(RuntimeHealthStateFacade.runtime_health_status)
            .parameters["stale_after"]
            .default
        )
        # The total deadline includes connect, TLS, upload and response.
        self.assertLess(DOCUMENT_UPLOAD_MAX_TIMEOUT_SECONDS + 15, stale_after.total_seconds())

    def test_invalid_size_is_refused(self) -> None:
        for size in (-1, True, 1.5):
            with self.subTest(size=size), self.assertRaises(ValueError):
                document_upload_timeout(size)  # type: ignore[arg-type]

    def test_lease_outlives_the_total_deadline_and_receipt(self) -> None:
        for size in (0, MIB, 4 * MIB, 50 * MIB):
            with self.subTest(size=size):
                lease = document_send_lease_seconds(size)
                self.assertGreaterEqual(lease, document_upload_timeout(size) + 15)
                self.assertLessEqual(lease, 3600)

    def test_letter_lease_covers_the_largest_letter(self) -> None:
        self.assertGreaterEqual(
            LETTER_SEND_LEASE_SECONDS, document_send_lease_seconds(MAX_LETTER_BYTES)
        )

    def test_send_document_bytes_uses_the_size_aware_budget(self) -> None:
        telegram = TelegramBotApi("123456:example")
        for size in (10, 3 * MIB):
            with (
                self.subTest(size=size),
                patch.object(
                    telegram, "_call_multipart", return_value={"message_id": 9}
                ) as api_call,
            ):
                telegram.send_document_bytes(-1001234567890, 77, b"x" * size, file_name="a.jpg")
                self.assertEqual(
                    api_call.call_args.kwargs["request_timeout"], document_upload_timeout(size)
                )
                self.assertEqual(
                    api_call.call_args.kwargs["deadline_seconds"], document_upload_timeout(size)
                )

    def test_total_deadline_abandons_a_slow_exchange_as_a_timeout(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_opener(request: Any, *, timeout: float) -> Any:
            release.wait(5)
            raise AssertionError("abandoned exchange must not be awaited")

        telegram = TelegramBotApi("123456:example")
        telegram._opener = slow_opener  # type: ignore[assignment]
        started = time.monotonic()
        with self.assertRaises(TelegramError) as raised:
            telegram._call_multipart(
                "sendDocument",
                fields={"chat_id": "-1001234567890"},
                files={"document": ("a.jpg", b"x", "image/jpeg")},
                request_timeout=5,
                deadline_seconds=0.2,
            )
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(raised.exception.failure_class, "network_timeout")

    def test_http_error_body_is_read_under_the_deadline(self) -> None:
        reads: list[str] = []

        class SlowBody(io.BytesIO):
            def read(self, *args: Any) -> bytes:
                reads.append(threading.current_thread().name)
                return super().read(*args)

        body = b'{"ok": false, "error_code": 400, "description": "Bad Request"}'

        def rejecting_opener(request: Any, *, timeout: float) -> Any:
            raise urllib.error.HTTPError(
                "https://api.telegram.org/x", 400, "Bad Request", Message(), SlowBody(body)
            )

        telegram = TelegramBotApi("123456:example")
        telegram._opener = rejecting_opener  # type: ignore[assignment]
        with self.assertRaises(TelegramError) as raised:
            telegram._call_multipart(
                "sendDocument",
                fields={"chat_id": "-1001234567890"},
                files={"document": ("a.jpg", b"x", "image/jpeg")},
                deadline_seconds=5.0,
            )
        self.assertEqual(raised.exception.failure_class, "api_rejection")
        self.assertEqual(reads, ["telegram-exchange"])

    def test_exchange_failure_keeps_its_classification_under_a_deadline(self) -> None:
        def failing_opener(request: Any, *, timeout: float) -> Any:
            raise ConnectionResetError("reset")

        classes = []
        for deadline in (None, 5.0):
            telegram = TelegramBotApi("123456:example")
            telegram._opener = failing_opener  # type: ignore[assignment]
            with self.assertRaises(TelegramError) as raised:
                telegram._call_multipart(
                    "sendDocument",
                    fields={"chat_id": "-1001234567890"},
                    files={"document": ("a.jpg", b"x", "image/jpeg")},
                    deadline_seconds=deadline,
                )
            classes.append(raised.exception.signature)
        self.assertEqual(classes[0], classes[1])


class DocumentSendLeaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = fixtures.TelegramOutboxSenderTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)

    def make_document_part(self, state: HubState, job_id: str, size: int) -> None:
        outbox = state.get_telegram_outbox_for_job(job_id)
        root = artifact_spool_root(self.fixture.config.state_path)
        root.mkdir(parents=True, exist_ok=True)
        path = root / "example.jpg"
        data = b"e" * size
        path.write_bytes(data)
        path.chmod(0o600)
        with state._connection:
            state._connection.execute(
                """UPDATE telegram_outbox_parts SET part_type='document', file_path=?,
                   file_name='example.jpg', file_size=?, file_sha256=? WHERE outbox_id=?""",
                (str(path), len(data), hashlib.sha256(data).hexdigest(), outbox.outbox_id),
            )

    def observed_lease(self, index: int, size: int | None) -> tuple[datetime, datetime]:
        job_id = self.fixture.ready_outbox("opencode", index)
        observed: list[datetime] = []

        class Bot(fixtures.Bot):
            def _lease(self) -> None:
                outbox = sender.state.get_telegram_outbox_for_job(job_id)
                assert outbox.lease_expires_at is not None
                observed.append(datetime.fromisoformat(outbox.lease_expires_at))

            def send_document(self, *args: Any, **kwargs: Any) -> int:
                self._lease()
                return super().send_document(*args, **kwargs)

            def send_html(self, *args: Any, **kwargs: Any) -> int:
                self._lease()
                return super().send_html(*args, **kwargs)

        sender = self.fixture.sender(opencode=Bot(), antigravity=fixtures.Bot())
        try:
            if size is not None:
                self.make_document_part(sender.state, job_id, size)
            started = datetime.now(timezone.utc)
            self.assertTrue(sender._deliver_one("opencode"))
            self.assertEqual(sender.state.get_telegram_outbox_for_job(job_id).status, "delivered")
        finally:
            sender.close()
        self.assertEqual(len(observed), 1)
        return started, observed[0]

    def test_document_send_extends_the_lease_beyond_its_upload_budget(self) -> None:
        size = 3 * MIB
        started, expires = self.observed_lease(94, size)
        self.assertGreaterEqual(
            expires, started + timedelta(seconds=document_send_lease_seconds(size) - 5)
        )

    def fenced_document(self, state: HubState, index: int, lease: int) -> tuple[str, datetime]:
        job_id = self.fixture.ready_outbox("opencode", index)
        self.make_document_part(state, job_id, MIB)
        when = datetime.now(timezone.utc) + timedelta(seconds=1)
        outbox = state.lease_telegram_outbox("opencode", "sender-a", now=when)
        assert outbox is not None and outbox.lease_token is not None
        part = state.delivery.next_outbox_part(outbox.outbox_id, outbox.lease_token, now=when)
        state.delivery.begin_outbox_send(
            outbox.outbox_id, outbox.lease_token, part.part_index, now=when, lease_seconds=lease
        )
        return job_id, when

    def test_extended_lease_survives_recovery_until_it_expires(self) -> None:
        with closing(
            HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        ) as state:
            job_id, t0 = self.fenced_document(state, 96, 300)
            state.recover_stale_telegram_outbox(
                sender_agent_ids=("opencode",), now=t0 + timedelta(seconds=120)
            )
            during = state.get_telegram_outbox_for_job(job_id)
            self.assertEqual(during.status, "sending")
            self.assertIsNotNone(during.lease_token)
            self.assertIsNone(state.lease_telegram_outbox("opencode", "sender-b", now=t0))
            state.recover_stale_telegram_outbox(
                sender_agent_ids=("opencode",), now=t0 + timedelta(seconds=301)
            )
            self.assertEqual(state.get_telegram_outbox_for_job(job_id).status, "unknown")

    def test_lease_extension_never_shrinks_and_rejects_invalid_values(self) -> None:
        with closing(
            HubState.open(self.fixture.config.state_path, codex_permission_profile=None)
        ) as state:
            job_id, t0 = self.fenced_document(state, 97, 1)
            expires = state.get_telegram_outbox_for_job(job_id).lease_expires_at
            assert expires is not None
            self.assertGreaterEqual(datetime.fromisoformat(expires), t0 + timedelta(seconds=89))
            outbox = state.get_telegram_outbox_for_job(job_id)
            for invalid in (0, 3601, True):
                with self.subTest(lease=invalid), self.assertRaises(Exception):
                    state.delivery.begin_outbox_send(
                        outbox.outbox_id,
                        str(outbox.lease_token),
                        0,
                        now=t0,
                        lease_seconds=invalid,  # type: ignore[arg-type]
                    )

    def test_text_send_keeps_the_ordinary_lease(self) -> None:
        started, expires = self.observed_lease(95, None)
        self.assertLessEqual(expires, started + timedelta(seconds=120))


if __name__ == "__main__":
    unittest.main()
