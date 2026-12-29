"""Queue-level Antigravity attachment delivery with a recording CLI."""

from __future__ import annotations

import io
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any, cast

from tests.fault_matrix_support import FaultMatrixHarness, RecordingAdapter
from tests.test_inbound_materials import InboundRecordingBot, document_update


def workbook(*extras: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name in ("[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml", *extras):
            archive.writestr(name, b"<test/>")
    return data.getvalue()


class AntigravityMaterialsTests(unittest.TestCase):
    def execute(self, name: str, data: bytes, mime: str, agent: str = "antigravity") -> str:
        with tempfile.TemporaryDirectory() as directory:
            harness = FaultMatrixHarness(Path(directory))
            harness.select_topic_agent(936, agent)
            controller = harness.controller()
            controller.telegram = cast(Any, InboundRecordingBot({"sample": data}))
            update = document_update(
                harness, message_id=536, thread_id=936, file_id="sample", marker_name=name
            )
            cast(Any, update["message"])["document"]["mime_type"] = mime
            try:
                self.assertTrue(controller.handle_update(update))
                topic = controller.state.find_topic(harness.chat_id, 936)
                assert topic
                controller.state.flush_message_batch(topic.topic_id)
            finally:
                controller.close()
            adapter = RecordingAdapter(agent)
            worker = harness.worker(agent, adapter)
            try:
                self.assertTrue(worker.run_cycle())
                return adapter.calls[0]
            finally:
                worker.close()

    def test_multibyte_document_fits_one_print_argument_without_truncation(self) -> None:
        # Linux limits each argument separately, including the terminating NUL.
        text = "Я" * 70_000
        prompt = self.execute("x.txt", text.encode(), "text/plain")
        self.assertLess(len(os.fsencode(prompt)), 128 * 1024)
        self.assertNotIn("Я" * 100, prompt)
        self.assertIn("read_file", prompt)
        self.assertIn("material-01.txt", prompt)
        subprocess.run(["/bin/true", prompt], check=True)

    def test_print_budget_includes_contract_and_turn(self) -> None:
        text = "Я" * 65_000
        self.assertLess(len(text.encode()), 128 * 1024)
        prompt = self.execute("x.txt", text.encode(), "text/plain")
        self.assertLess(len(os.fsencode(prompt)), 128 * 1024)
        self.assertIn("read_file", prompt)

    def test_document_with_embedded_nul_uses_verified_copy(self) -> None:
        prompt = self.execute("x.txt", b"part\x00two", "text/plain")
        self.assertNotIn("\x00", prompt)
        self.assertIn("read_file", prompt)
        self.assertIn("material-01.txt", prompt)

    def test_small_text_stays_inline(self) -> None:
        prompt = self.execute("x.txt", "Проверка".encode(), "text/plain")
        self.assertIn("Проверка", prompt)
        self.assertIn("material-01.txt", prompt)

    def test_binary_inputs(self) -> None:
        for name, data, mime in (
            ("x.pdf", b"%PDF-1.4\n1 0 obj\nendobj\n%%EOF", "application/pdf"),
            (
                "x.xlsx",
                workbook(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ),
            ("x.png", b"\x89PNG\r\n\x1a\nexample", "image/png"),
            ("x.jpg", b"\xff\xd8\xffexample", "image/jpeg"),
        ):
            with self.subTest(name=name):
                prompt = self.execute(name, data, mime)
                self.assertIn("read_file", prompt)
                self.assertIn("material-01" + Path(name).suffix, prompt)
                self.assertNotIn("localImage", prompt)

    def test_unsupported_or_unsafe_files_are_visible(self) -> None:
        for name, data, mime in (
            ("x.pdf", b"wrong", "application/pdf"),
            ("x.xlsx", workbook("xl/vbaProject.bin"), "application/octet-stream"),
            ("x.xlsx", workbook("../bad"), "application/octet-stream"),
            ("x.pdf", b"%PDF-1.5\n%%EOF", "text/plain"),
        ):
            with self.subTest(name=name):
                self.assertIn("UNAVAILABLE", self.execute(name, data, mime))
        self.assertIn(
            "UNAVAILABLE", self.execute("x.pdf", b"%PDF-1.4\n%%EOF", "application/pdf", "opencode")
        )
