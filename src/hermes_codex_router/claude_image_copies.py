"""Allocate a single Claude frame without modifying verified inbound originals."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

from .claude_image_input import (
    MAX_CLAUDE_IMAGE_AGGREGATE_BYTES,
    MAX_CLAUDE_IMAGE_BYTES,
    VerifiedClaudeImage,
    image_signature_matches,
)


def image_budgets(sizes: dict[int, int]) -> dict[int, int]:
    """Reserve small originals first, then share the remaining bytes equally."""
    remaining = MAX_CLAUDE_IMAGE_AGGREGATE_BYTES
    budgets: dict[int, int] = {}
    for position in sorted(sizes, key=sizes.__getitem__):
        share = remaining // (len(sizes) - len(budgets))
        budget = min(sizes[position], MAX_CLAUDE_IMAGE_BYTES, share)
        budgets[position] = budget
        remaining -= budget
    return budgets


def fit_image(original: VerifiedClaudeImage, budget: int) -> VerifiedClaudeImage | None:
    if len(original.data) <= budget:
        return original
    # The codec only receives bytes, a verified type and a numeric output bound.
    # In particular it never reopens a user file or inherits worker credentials.
    codec = Path(__file__).with_name("_claude_image_codec.py")
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(codec), original.media_type, str(budget)],
            input=original.data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={},
            timeout=6,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    data = result.stdout
    if result.returncode or not 0 < len(data) <= budget:
        return None
    for mime in ("image/png", "image/jpeg"):
        if image_signature_matches(data, mime):
            return VerifiedClaudeImage(
                original.position, mime, data, hashlib.sha256(data).hexdigest()
            )
    return None
