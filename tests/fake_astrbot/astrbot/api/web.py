"""Minimal astrbot.api.web request/response stubs."""

from __future__ import annotations

from typing import Any


class _Request:
    def __init__(self) -> None:
        self.json: Any = None
        self.view_args: dict[str, Any] = {}
        self.method = "GET"


request = _Request()


def json_response(data: Any, *, status_code: int = 200, headers=None):
    return data, status_code


def error_response(message: str, *, status_code: int = 400):
    return {"status": "error", "message": message, "data": None}, status_code
