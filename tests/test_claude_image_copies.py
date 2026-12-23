"""Offline codec fixtures use generated pixels and the real worker material path."""

from __future__ import annotations

import hashlib
import io
import json
import random
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from hermes_codex_router.claude_image_copies import ClaudeImageCopyError, fit_image, image_budgets
from hermes_codex_router.claude_image_input import (
    MAX_CLAUDE_IMAGE_AGGREGATE_BYTES,
    MAX_CLAUDE_IMAGE_BYTES,
    encode_claude_image_input,
)
from hermes_codex_router.claude_image_receipt import ClaudeImageReceipt
from hermes_codex_router.claude_stream import ClaudeStreamError
from hermes_codex_router.incoming_materials import prepare_incoming_materials
from tests import test_claude_image_worker as workers
from tests.test_claude_image_input import JPEG, SESSION, image


def encoded(pixels: Image.Image, fmt: str = "PNG", **options: object) -> bytes:
    stream = io.BytesIO()
    pixels.save(stream, format=fmt, **options)
    return stream.getvalue()


def screenshot() -> bytes:
    pixels = Image.new("RGB", (1400, 1000), "white")
    ImageDraw.Draw(pixels).text((15, 10), "Order 4826   Total 930", fill="black", font_size=10)
    return encoded(pixels, compress_level=0)


class ClaudeImageCopiesTests(unittest.TestCase):
    def worker_fixture(self) -> workers.ClaudeImageWorkerTests:
        fixture = workers.ClaudeImageWorkerTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_small_files_keep_their_bytes_and_large_ones_share_the_remainder(self) -> None:
        cap = MAX_CLAUDE_IMAGE_BYTES
        sizes = {1: cap, 2: cap}
        self.assertEqual(image_budgets(sizes), sizes)
        sizes = {1: cap * 3, 2: 300, 4: cap, 5: 100, 7: cap}
        budgets = image_budgets(sizes)
        self.assertEqual((budgets[2], budgets[5]), (300, 100))
        self.assertEqual(sum(budgets.values()), MAX_CLAUDE_IMAGE_AGGREGATE_BYTES)
        self.assertLessEqual(abs(budgets[1] - budgets[7]), 1)
        self.assertEqual(image_budgets({1: cap + 1}), {1: cap})
        original = image()
        with patch("subprocess.run", side_effect=AssertionError):
            self.assertIs(fit_image(original, len(original.data)), original)

    def test_screenshot_pixels_survive_and_receipt_still_required(self) -> None:
        original = image(screenshot())
        self.assertGreater(len(original.data), MAX_CLAUDE_IMAGE_BYTES)
        copy = fit_image(original, MAX_CLAUDE_IMAGE_AGGREGATE_BYTES // 10)
        self.assertEqual(copy, fit_image(original, MAX_CLAUDE_IMAGE_AGGREGATE_BYTES // 10))
        with (
            Image.open(io.BytesIO(copy.data)) as after,
            Image.open(io.BytesIO(original.data)) as before,
        ):
            self.assertEqual(after.size, before.size)
            self.assertEqual(after.tobytes(), before.tobytes())
        data = encode_claude_image_input("compressed copy", [copy], SESSION)
        ack = dict(json.loads(data), isReplay=True)
        result: dict[str, object] = dict(
            type="result", subtype="success", is_error=False, session_id=SESSION
        )
        good = ClaudeImageReceipt(data, expected_session_id=SESSION)
        good.observe(ack)
        good.observe(result)
        good.finish()
        bad = ClaudeImageReceipt(data, expected_session_id=SESSION)
        with self.assertRaises(ClaudeStreamError):
            bad.observe(result)
            bad.finish()

    def test_orientation_metadata_and_transparency(self) -> None:
        pixels = Image.new("RGB", (700, 400), "white")
        pixels.paste("black", (0, 0, 350, 400))
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = "private example"
        jpeg = encoded(pixels, "JPEG", exif=exif)
        copy = fit_image(image(jpeg + bytes(100_000), "image/jpeg"), 50_000)
        self.assertNotIn(b"private example", copy.data)
        with Image.open(io.BytesIO(copy.data)) as output:
            self.assertEqual(output.size, (400, 700))
            self.assertEqual(output.convert("L").getpixel((10, 10)), 0)
            self.assertFalse(output.getexif())
        png = encoded(pixels.convert("P"), transparency=0, compress_level=0)
        copy = fit_image(image(png), 50_000)
        with Image.open(io.BytesIO(copy.data)) as output:
            self.assertEqual(output.format, "PNG")
            self.assertEqual(output.convert("RGBA").getchannel("A").getextrema(), (0, 255))

    def test_opaque_rgba_uses_jpeg_before_reducing_resolution(self) -> None:
        rgb = Image.frombytes("RGB", (900, 600), random.Random(17).randbytes(900 * 600 * 3))
        original = image(encoded(rgb.convert("RGBA")))
        copy = fit_image(original, MAX_CLAUDE_IMAGE_AGGREGATE_BYTES // 10)
        self.assertEqual(copy.media_type, "image/jpeg")
        with Image.open(io.BytesIO(copy.data)) as output:
            self.assertEqual(output.size, rgb.size)

    def test_sixteen_bit_scan_retains_midtones(self) -> None:
        row = b"\x00\x00" * 200 + b"\x00\x80" * 400 + b"\xff\xff" * 200
        gray = Image.frombytes("I;16", (800, 200), row * 200)
        self.assertEqual(gray.getpixel((400, 10)), 32768)
        copy = fit_image(image(encoded(gray, compress_level=0)), 50_000)
        with Image.open(io.BytesIO(copy.data)) as output:
            values = [output.convert("L").getpixel((x, 10)) for x in (50, 400, 700)]
            self.assertEqual(values, [0, 128, 255])

    def test_stop_during_conversion_prevents_more_work_and_native_launch(self) -> None:
        for n in (1, 2):
            with self.subTest(count=n):
                fixture = self.worker_fixture()
                job = fixture.enqueue(1, (screenshot(),) * n)
                record = fixture.worker.state.incoming_materials_for_job(job)[0]

                def stop_and_fit(original, budget):
                    fixture.worker.state.request_emergency_stop(
                        topic_id=record.topic_id,
                        chat_id=record.chat_id,
                        message_id=20,
                        target_agent_id="claude",
                    )
                    return fit_image(original, budget)

                with patch(
                    "hermes_codex_router.incoming_materials.fit_image", side_effect=stop_and_fit
                ) as convert:
                    self.assertTrue(fixture.worker.run_cycle())
                self.assertEqual(convert.call_count, 1)
                self.assertEqual(fixture.adapter.calls, [])
                self.assertEqual(fixture.worker.state.get_provider_job(job).status, "cancelled")

    def test_transparent_screenshot_keeps_text_area_at_album_budget(self) -> None:
        # A large noisy region with a compact opaque header just misses the
        # budget at 1024 pixels. A full drop to 768 loses small print.
        pixels = Image.new("RGBA", (1400, 1000), "white")
        ImageDraw.Draw(pixels).text((20, 10), "Order 4826", fill="black", font_size=10)
        noise = Image.frombytes("RGBA", (1400, 710), random.Random(1).randbytes(1400 * 710 * 4))
        pixels.paste(noise, (0, 290))
        original = image(encoded(pixels))
        copy = fit_image(original, MAX_CLAUDE_IMAGE_BYTES)
        self.assertLessEqual(len(copy.data), MAX_CLAUDE_IMAGE_BYTES)
        with Image.open(io.BytesIO(copy.data)) as output:
            self.assertEqual(output.mode, "RGBA")
            self.assertGreaterEqual(output.width, 1000)
            self.assertEqual(output.getchannel("A").getpixel((12, 10)), 255)

    def test_bad_animation_dimensions_and_codec_failure_are_unavailable(self) -> None:
        animation = encoded(
            Image.new("RGB", (20, 20)),
            save_all=True,
            append_images=[Image.new("RGB", (20, 20), "white")],
        )
        large = encoded(Image.new("1", (5000, 4001)))
        for raw, reason in (
            (animation, "single-frame"),
            (large, "20 megapixels"),
            (b"\x89PNG\r\n\x1a\ncorrupt", "decode"),
        ):
            with self.assertRaisesRegex(ClaudeImageCopyError, reason):
                fit_image(image(raw + bytes(20000)), 10000)
        for failure, reason in (
            (OSError(), "could not start"),
            (subprocess.TimeoutExpired("codec", 5), "timed out"),
        ):
            with (
                patch("subprocess.run", side_effect=failure),
                self.assertRaisesRegex(ClaudeImageCopyError, reason),
            ):
                fit_image(image(screenshot()), 10000)

    def test_under_individual_limit_album_uses_copies_and_keeps_original_files(self) -> None:
        worker = self.worker_fixture()
        raw = encoded(Image.frombytes("RGB", (800, 640), random.Random(1).randbytes(800 * 640 * 3)))
        job = worker.enqueue(1, (raw, JPEG, raw, raw))
        records = worker.worker.state.incoming_materials_for_job(job)
        prepared = prepare_incoming_materials(
            records,
            state_path=worker.fixture.path,
            execution_root=worker.fixture.root,
            job_id=job,
            runtime="claude",
            claude_image_input=True,
        )
        self.assertEqual([item.position for item in prepared.claude_images], [1, 2, 3, 4])
        self.assertEqual(prepared.claude_images[1].data, JPEG)
        self.assertLessEqual(sum(len(i.data) for i in prepared.claude_images), 4 * 1024**2)
        self.assertNotIn("UNAVAILABLE", prepared.prompt_suffix)
        self.assertIn("compressed copy", prepared.prompt_suffix)
        self.assertIn("1, 3, 4", prepared.visible_notice)
        self.assertNotIn("unavailable", prepared.visible_notice)
        assert prepared.materialized_directory is not None
        for position in (1, 3, 4):
            local = prepared.materialized_directory / f"material-{position:02d}.png"
            self.assertEqual(local.read_bytes(), raw)
            self.assertEqual(prepared.raw_paths[position - 1].read_bytes(), raw)
            copy = prepared.claude_images[position - 1]
            self.assertEqual(copy.media_type, "image/jpeg")
            self.assertEqual(hashlib.sha256(copy.data).hexdigest(), copy.sha256)

    def test_success_cleans_up_after_consumption_and_next_turn_is_unchanged(self) -> None:
        worker = self.worker_fixture()
        job = worker.enqueue(1, (screenshot(),))
        record = worker.worker.state.incoming_materials_for_job(job)[0]
        assert record.storage_path is not None
        self.assertTrue(worker.worker.run_cycle())
        self.assertEqual(worker.worker.state.incoming_materials_for_job(job)[0].status, "consumed")
        self.assertFalse(Path(record.storage_path).exists())
        self.assertFalse((worker.fixture.root / ".hub" / "incoming" / job).exists())
        visible = worker.worker.state.get_provider_result(job).visible_response
        self.assertEqual(visible.count("сжаты изображения № 1"), 1)
        self.assertNotIn("unavailable", visible)
        worker.deliver()
        next_job = worker.enqueue(2, (JPEG,))
        self.assertTrue(worker.worker.run_cycle())
        next_response = worker.worker.state.get_provider_result(next_job).visible_response
        self.assertNotIn("сжаты изображения", next_response)
        self.assertEqual(worker.adapter.calls[1]["claude_images"][0].data, JPEG)

    def test_ambiguous_completion_retains_verified_original_without_replay(self) -> None:
        worker = self.worker_fixture()
        worker.adapter.outcome = "contradictory"
        original = screenshot()
        job = worker.enqueue(1, (original,))
        self.assertTrue(worker.worker.run_cycle())
        worker.fixture.assert_uncertain_and_not_replayed(worker.worker, worker.adapter, job)
        record = worker.worker.state.incoming_materials_for_job(job)[0]
        assert record.storage_path is not None
        self.assertEqual(Path(record.storage_path).read_bytes(), original)
        self.assertEqual(record.status, "stored")
        self.assertLess(len(worker.adapter.calls[0]["claude_images"][0].data), len(original))

    def test_copy_notice_survives_delivery_recovery_without_a_second_call(self) -> None:
        worker = self.worker_fixture()
        job = worker.enqueue(1, (screenshot(),), unavailable=("Example unsupported file",))
        with patch(
            "hermes_codex_router.external_worker.prepare_worker_artifacts",
            side_effect=RuntimeError("Example delivery fault"),
        ):
            self.assertTrue(worker.worker.run_cycle())
        self.assertFalse(worker.worker.run_cycle())
        self.assertEqual(len(worker.adapter.calls), 1)
        visible = worker.worker.state.get_provider_result(job).visible_response
        self.assertEqual(visible.count("сжаты изображения № 1"), 1)
        self.assertEqual(visible.count("Example unsupported file"), 1)
        self.assertIn("compressed copy", worker.adapter.calls[0]["prompt"])
        self.assertEqual(worker.worker.state.incoming_materials_for_job(job)[0].status, "consumed")

    def test_oversized_tampering_stops_before_conversion_or_invocation(self) -> None:
        worker = self.worker_fixture()
        original = screenshot()
        job = worker.enqueue(1, (original,))
        record = worker.worker.state.incoming_materials_for_job(job)[0]
        assert record.storage_path is not None
        Path(record.storage_path).write_bytes(original[:-1] + b"x")
        with patch("hermes_codex_router.incoming_materials.fit_image", side_effect=AssertionError):
            self.assertTrue(worker.worker.run_cycle())
        self.assertFalse(worker.adapter.calls)
        self.assertEqual(worker.worker.state.get_provider_job(job).status, "failed")
