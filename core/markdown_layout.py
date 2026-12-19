"""Measure Chromium's fragmented Markdown flow through AstrBot's screenshot-only API."""

from __future__ import annotations

from io import BytesIO
from typing import Any

# 812 viewport - body/card/section padding and borders = 672 CSS px of text.
# 4096 leaves room for a 200-character title and card chrome even at 1.8x
# (16384 per side, 24M pixels). The probe scales paint only, never layout.
COLUMN_HEIGHT = 4096
COLUMN_WIDTH = 672
COLUMN_GAP = 96
COLUMN_STEP = COLUMN_WIDTH + COLUMN_GAP
PROBE_WIDTH = 812
PROBE_HEIGHT = COLUMN_HEIGHT // 8 + 16


def needs_measurement(markdown: str) -> bool:
    # Fast path only: allow ample room for short, densely styled lines. The
    # actual breakpoints (including inside oversized items) belong to Chromium.
    return len(markdown) + 32 * markdown.count("\n") > 1600


def markdown_layout(*, probe: bool = False, index: int = 0, height: int = COLUMN_HEIGHT) -> dict:
    return {
        "probe": probe,
        "probe_width": PROBE_WIDTH,
        "probe_height": PROBE_HEIGHT,
        "column_height": COLUMN_HEIGHT,
        "column_width": COLUMN_WIDTH,
        "column_gap": COLUMN_GAP,
        "offset": index * COLUMN_STEP,
        "height": height,
    }


def measured_pages(image: str | bytes, data: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the end-of-flow mark; an absent mark must never mean one page."""
    from PIL import Image, ImageChops

    with Image.open(BytesIO(image) if isinstance(image, bytes) else image) as shot:
        scale = shot.width / PROBE_WIDTH
        if not 0.95 <= scale <= 2 or abs(shot.height - PROBE_HEIGHT * scale) > 2:
            raise ValueError("unexpected Markdown probe viewport")
        red, green, _ = shot.convert("RGB").split()
        bounds = ImageChops.subtract(green, red).point(lambda v: 255 if v > 180 else 0).getbbox()
    if not bounds:
        raise ValueError("missing Markdown end marker")
    left, top, right, bottom = (value / scale for value in bounds)
    last = round(left * 32 / COLUMN_STEP)
    if (
        (last * COLUMN_STEP + COLUMN_WIDTH) / 32 > PROBE_WIDTH
        or abs(left - last * COLUMN_STEP / 32) > 1
        or abs(right - left - COLUMN_WIDTH / 32) > 2
        or bottom - top < 2
    ):
        raise ValueError("invalid Markdown end marker")
    if not last:
        return [data]
    # At fractional DPR some Chromium screenshots repeat the marker vertically.
    # Its column is still unambiguous, but only trim a single 4px mark.
    tail = COLUMN_HEIGHT
    if bottom - top <= 6:
        tail = min(COLUMN_HEIGHT, round((bottom - 8) * 8) + 24)
    return [
        dict(
            data,
            page_label=f"{i + 1} / {last + 1}",
            md_layout=markdown_layout(index=i, height=tail if i == last else COLUMN_HEIGHT),
        )
        for i in range(last + 1)
    ]
