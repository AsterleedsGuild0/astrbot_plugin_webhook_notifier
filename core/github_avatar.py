"""Bounded thumbnails from allowlisted avatar paths; never pass remote URLs to T2I."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import re
import tempfile
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

import aiohttp

_AVATAR = re.compile(r"https://avatars\.githubusercontent\.com/(?:u|in)/[0-9]{1,20}(?:\?v=[0-9]+)?")
_MAX_BYTES = 512 * 1024
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
_TTL = 7 * 24 * 60 * 60
_RETRY = 60
_CAPACITY = 500
_PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def _thumbnail(data: bytearray, fmt: str) -> bytes:
    from PIL import Image

    if fmt == "JPEG" and not data.endswith(b"\xff\xd9"):
        return b""
    if fmt == "PNG" and not data.endswith(_PNG_END):
        return b""
    if fmt == "WEBP" and int.from_bytes(data[4:8], "little") + 8 != len(data):
        return b""
    stream = io.BytesIO(data)
    try:
        with Image.open(stream, formats=[fmt]) as image:
            if max(image.size) > 1024:
                return b""
            image.verify()
        with Image.open(stream, formats=[fmt]) as image:
            image.thumbnail((208, 208))
            output = io.BytesIO()
            image.convert("RGBA").save(output, "PNG")
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, EOFError):
        return b""
    return output.getvalue()


async def _download(url: str, *, github: bool = False) -> bytes:
    started = time.monotonic()
    status = 0

    def failed(reason: str) -> bytes:
        if github:
            # The standalone acceptance packager also uses this downloader without AstrBot.
            try:
                from astrbot.api import logger
            except ModuleNotFoundError as exc:
                if exc.name != "astrbot":
                    raise
                return b""
            elapsed_ms = int((time.monotonic() - started) * 1000)
            logger.warning(
                f"[WebhookNotifier] provider=github phase=avatar reason={reason} "
                f"http_status={status} elapsed_ms={elapsed_ms}"
            )
        return b""

    try:
        # AstrBot sets https_proxy/no_proxy. Do not route QQ contact pictures through it.
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=5 if github else 2, ceil_threshold=6),
            trust_env=github, auto_decompress=False,
        ) as session:
            params = {"s": "208"} if github else None
            async with session.get(url, params=params, allow_redirects=False) as response:
                status = response.status
                if status != 200:
                    return failed("http_error")
                fmt = _FORMATS.get(response.content_type)
                if not fmt:
                    return failed("unsupported_type")
                size = response.content_length
                if size is not None and size > _MAX_BYTES:
                    return failed("too_large")
                data = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(data) + len(chunk) > _MAX_BYTES:
                        return failed("too_large")
                    data.extend(chunk)
                if size is not None and size != len(data):
                    return failed("length_mismatch")
        png = await asyncio.to_thread(_thumbnail, data, fmt)
        return png or failed("invalid_image")
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ImportError, ValueError) as exc:
        if isinstance(exc, aiohttp.ClientResponseError):
            status = exc.status or status
        return failed(type(exc).__name__)


async def qq_avatar(url: str) -> str:
    """Only the three QQ avatar forms already used by SessionDirectory."""
    if not re.fullmatch(
        r"https://(?:p\.qlogo\.cn/gh/([1-9][0-9]*)/\1/100"
        r"|q1\.qlogo\.cn/g\?b=qq&nk=[1-9][0-9]*&s=100"
        r"|thirdqq\.qlogo\.cn/qqapp/[1-9][0-9]*/[A-Za-z0-9_-]+/(?:0|40|100|640))",
        url,
    ):
        return ""
    png = await _download(url)
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii") if png else ""


class GitHubAvatarCache:
    """mtime 只记录下载时间；文件名前缀记录使用顺序，不依赖文件系统的 atime。"""

    def __init__(self, data_dir: str | Path, *, clock: Callable[[], float] = time.time):
        self._dir = Path(data_dir) / "github_avatars"
        self._clock = clock
        self._used: OrderedDict[str, Path] | None = None
        self._sequence = 0
        self._retry: OrderedDict[str, float] = OrderedDict()
        self._pending: dict[str, asyncio.Task[bytes]] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    def _next_path(self, key: str) -> Path:
        self._sequence += 1
        return self._dir / f"{self._sequence:016d}-{key}.png"

    def _touch(self, key: str) -> None:
        used = self._used
        if used is None or key == next(reversed(used)):
            return
        try:
            used[key] = used[key].replace(self._next_path(key))
        except OSError:
            pass  # 只读目录仍可使用旧图。
        used.move_to_end(key)

    def _read(self, key: str) -> tuple[bytes, bool]:
        if self._used is None:
            self._dir.mkdir(exist_ok=True)
            used = OrderedDict()
            for path in sorted(self._dir.iterdir()):
                match = re.fullmatch(r"([0-9]{16})-([0-9a-f]{64})\.png", path.name)
                if match and not path.is_symlink() and path.is_file():
                    self._sequence = int(match[1])
                    used[match[2]] = path
            self._used = used
        if key not in self._used:
            return b"", False

        from PIL import Image

        with self._used[key].open("rb") as stream:
            fetched = os.fstat(stream.fileno()).st_mtime
            png = stream.read(_MAX_BYTES + 1)
        if len(png) > _MAX_BYTES or not png.endswith(_PNG_END):
            return b"", False
        try:
            with Image.open(io.BytesIO(png), formats=["PNG"]) as image:
                if max(image.size) > 208:
                    return b"", False
                image.verify()
        except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, EOFError):
            return b"", False
        self._touch(key)
        return png, self._clock() - fetched >= _TTL

    def _store(self, key: str, png: bytes, refresh: bool) -> None:
        used = self._used
        if used is None or (refresh and key not in used):
            return  # 初始化失败，或下载期间已被淘汰。
        now = self._clock()
        path = used.get(key) or self._next_path(key)
        stream = tempfile.NamedTemporaryFile(dir=self._dir, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(png)
            os.utime(temp, (now, now))
            while key not in used and len(used) >= _CAPACITY:
                oldest = next(iter(used))
                used[oldest].unlink(missing_ok=True)
                del used[oldest]
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        used[key] = path
        if not refresh:
            self._touch(key)

    async def _fetch(self, url: str, key: str, refresh: bool) -> bytes:
        try:
            png = await _download(url, github=True)
            async with self._lock:
                if png:
                    try:
                        await asyncio.to_thread(self._store, key, png, refresh)
                    except OSError:
                        pass  # 磁盘不可写不妨碍本次使用已校验的图片。
                elif not refresh:
                    self._retry[key] = self._clock() + _RETRY
                    if len(self._retry) > _CAPACITY:
                        self._retry.popitem(last=False)
            return png
        finally:
            del self._pending[key]

    async def get(self, url: str) -> str:
        if not _AVATAR.fullmatch(url):
            return ""
        key = hashlib.sha256(url.encode()).hexdigest()
        async with self._lock:
            if self._closed:
                return ""
            if key in self._retry:
                if self._clock() < self._retry[key]:
                    return ""
                del self._retry[key]
            png, stale = b"", False
            if self._used is None or key in self._used:
                # 读也会更新使用顺序。取消投递时等线程退出，再把目录交给下一实例。
                read = asyncio.create_task(asyncio.to_thread(self._read, key))
                try:
                    png, stale = await asyncio.shield(read)
                except asyncio.CancelledError:
                    await asyncio.gather(read, return_exceptions=True)
                    raise
                except (OSError, ImportError):
                    pass
            if stale or not png:
                task = self._pending.get(key)
                if task is None:
                    task = asyncio.create_task(self._fetch(url, key, bool(png)))
                    self._pending[key] = task
        if not png:
            png = await asyncio.shield(task)
        return "data:image/png;base64," + base64.b64encode(png).decode("ascii") if png else ""

    async def close(self) -> None:
        # 等已开始的原子写入结束再取消网络请求，避免旧实例在重载后覆盖新图。
        async with self._lock:
            self._closed = True
            tasks = list(self._pending.values())
            for task in tasks:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pending.clear()
