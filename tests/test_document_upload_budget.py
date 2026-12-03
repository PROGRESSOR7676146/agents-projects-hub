"""Document uploads get a size-aware time budget and a send lease that outlives it."""

from __future__ import annotations

import hashlib
import inspect
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

from hermes_codex_router.agent_letter_state import LETTER_SEND_LEASE_SECONDS
from hermes_codex_router.agent_mail import MAX_LETTER_BYTES
from hermes_codex_router.artifacts import artifact_spool_root
from hermes_codex_router.state import HubState
from hermes_codex_router.state_runtime_health import RuntimeHealthStateFacade
from hermes_codex_router.telegram import TelegramBotApi
from hermes_codex_router.telegram_transport import (
    CONNECT_ATTEMPTS,
    CONNECT_TIMEOUT_SECONDS,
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
        connect = CONNECT_TIMEOUT_SECONDS * CONNECT_ATTEMPTS
        self.assertLess(
            connect + DOCUMENT_UPLOAD_MAX_TIMEOUT_SECONDS + 15, stale_after.total_seconds()
        )

    def test_invalid_size_is_refused(self) -> None:
        for size in (-1, True, 1.5):
            with self.subTest(size=size), self.assertRaises(ValueError):
                document_upload_timeout(size)  # type: ignore[arg-type]

    def test_lease_outlives_every_bounded_phase_of_one_send(self) -> None:
        for size in (0, MIB, 4 * MIB, 50 * MIB):
            with self.subTest(size=size):
                lease = document_send_lease_seconds(size)
                connect = CONNECT_TIMEOUT_SECONDS * CONNECT_ATTEMPTS
                # Upload and response wait each have the request budget.
                self.assertGreater(lease, connect + 2 * document_upload_timeout(size))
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

    def test_text_send_keeps_the_ordinary_lease(self) -> None:
        started, expires = self.observed_lease(95, None)
        self.assertLessEqual(expires, started + timedelta(seconds=120))


if __name__ == "__main__":
    unittest.main()
