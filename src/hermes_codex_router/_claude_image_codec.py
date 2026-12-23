"""One short-lived, resource-limited conversion of a verified PNG or JPEG."""

from __future__ import annotations

import io
import resource
import sys

from PIL import Image, ImageOps, PngImagePlugin

MAX_PIXELS = 20_000_000


def _fit(pixels: Image.Image, budget: int, *, png: bool) -> bytes | None:
    # Avoid cumulative resampling. Try preserving small text at each resolution
    # before reducing dimensions. Never flatten transparency onto a guessed color.
    previous = 0
    for side in (2048, 1568, 1280, 1024, 1000, 896, 768, 640, 512, 320):
        target = min(side, max(pixels.size))
        if target == previous:
            continue
        previous = target
        frame = (
            ImageOps.contain(pixels, (target, target), Image.Resampling.LANCZOS)
            if target < max(pixels.size)
            else pixels
        )
        if png:
            out = io.BytesIO()
            frame.save(out, format="PNG", compress_level=3)
            if out.tell() <= budget:
                return out.getvalue()
            if frame.mode == "RGBA":
                continue
            png = False
        for quality in (88, 68, 46):
            out = io.BytesIO()
            frame.save(out, format="JPEG", quality=quality)
            if out.tell() <= budget:
                return out.getvalue()
    return None


def main() -> int:
    memory_limit = 512 * 1024**2
    resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    PngImagePlugin.MAX_TEXT_MEMORY = 1024**2
    fmt = {"image/png": "PNG", "image/jpeg": "JPEG"}[sys.argv[1]]
    budget = int(sys.argv[2])
    with Image.open(io.BytesIO(sys.stdin.buffer.read()), formats=(fmt,)) as source:
        if source.width * source.height > MAX_PIXELS or max(source.size) > 16384:
            return 3
        if source.format != fmt or getattr(source, "n_frames", 1) != 1:
            return 4
        source.load()
        ImageOps.exif_transpose(source, in_place=True)
        if source.mode.startswith("I;16"):
            # Direct I;16 -> RGB clips every sample above 255 to white.
            if source.has_transparency_data:
                return 5
            gray = source.convert("I").point(lambda value: (value + 128) / 257)
            pixels = gray.convert("L").convert("RGB")
        elif source.has_transparency_data:
            pixels = source.convert("RGBA")
            if pixels.getchannel("A").getextrema() == (255, 255):
                pixels = pixels.convert("RGB")
        else:
            pixels = source.convert("RGB")
        pixels.info.clear()
    data = _fit(pixels, budget, png=fmt == "PNG")
    if not data:
        return 6
    sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Image.DecompressionBombError:
        sys.exit(3)
    except (OSError, ValueError, SyntaxError):
        sys.exit(2)
