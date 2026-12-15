"""Stubs for astrbot.api.message_components."""

from __future__ import annotations

import base64
from pathlib import Path


class Plain:
    """纯文本组件。"""

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return f"Plain({self.text!r})"


class Image:
    """图片组件。

    支持 file（URL/base64/bytes/path）、path（本地路径）、url（URL）等。
    """

    def __init__(
        self,
        file: str | bytes | None = None,
        path: str | None = None,
        url: str | None = None,
        base64: str | None = None,
    ) -> None:
        self.file = file
        self.path = path
        self.url = url
        self.base64 = base64

    @staticmethod
    def fromBytes(data: bytes) -> Image:
        return Image(file="base64://" + base64.b64encode(data).decode())

    async def convert_to_base64(self) -> str:
        assert isinstance(self.file, str)
        if self.file.startswith("base64://"):
            return self.file.removeprefix("base64://")
        if self.file.startswith("data:"):
            return self.file.split(",", 1)[1]
        return base64.b64encode(Path(self.file).read_bytes()).decode()

    def __repr__(self) -> str:
        return f"Image(file={self.file!r})"
