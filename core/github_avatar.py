"""Only fetch GitHub's public avatar paths; never pass remote URLs to T2I."""

from __future__ import annotations

import asyncio
import base64
import io
import re

import aiohttp

_AVATAR = re.compile(r"https://avatars\.githubusercontent\.com/(?:u|in)/[0-9]{1,20}(?:\?v=[0-9]+)?")
_MAX_BYTES = 512 * 1024
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


def _thumbnail(data: bytearray, fmt: str) -> str:
    from PIL import Image

    if fmt == "JPEG" and not data.endswith(b"\xff\xd9"):
        return ""
    if fmt == "PNG" and not data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
        return ""
    if fmt == "WEBP" and int.from_bytes(data[4:8], "little") + 8 != len(data):
        return ""
    stream = io.BytesIO(data)
    try:
        with Image.open(stream, formats=[fmt]) as image:
            if max(image.size) > 1024:
                return ""
            image.verify()
        with Image.open(stream, formats=[fmt]) as image:
            image.thumbnail((208, 208))
            output = io.BytesIO()
            image.convert("RGBA").save(output, "PNG")
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, EOFError):
        return ""
    return "data:image/png;base64," + base64.b64encode(output.getbuffer()).decode("ascii")


async def github_avatar(url: str) -> str:
    if not _AVATAR.fullmatch(url):
        return ""
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=2), auto_decompress=False,
        ) as session:
            async with session.get(url, params={"s": "208"}, allow_redirects=False) as response:
                fmt = _FORMATS.get(response.content_type)
                size = response.content_length
                if response.status != 200 or not fmt or (size and size > _MAX_BYTES):
                    return ""
                data = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(data) + len(chunk) > _MAX_BYTES:
                        return ""
                    data.extend(chunk)
                if size is not None and size != len(data):
                    return ""
        return await asyncio.to_thread(_thumbnail, data, fmt)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ImportError):
        return ""
