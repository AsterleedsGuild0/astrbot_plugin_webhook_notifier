"""Short-lived chat proofs bound to one authenticated Plugin Page, never a shared login."""

from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import time
from dataclasses import dataclass
from hashlib import sha256

from .endpoint_page import Access, PageError


@dataclass(frozen=True)
class _Proof:
    identity: tuple[str, str]
    admin: bool
    expires: float


def dashboard_session(request, config, tab: str) -> bytes:
    """The extensions route verifies the JWT. Reject API keys and pre-4.30 asset principals."""
    denied = PageError("请使用当前 Dashboard 账号重新登录后打开插件页。", 403)
    user = getattr(request, "username", None)
    if (not isinstance(user, str) or not user.strip() or user.startswith("api_key:")
            or user != config.get("dashboard", {}).get("username")):
        raise denied
    if not isinstance(tab, str) or not re.fullmatch(r"[0-9a-f]{64}", tab):
        raise PageError("页签信息无效，请重新打开插件页。", 403)
    header = request.headers.get("Authorization", "").strip()
    if header and not header.startswith("Bearer "):
        raise denied
    credential = header[7:].strip() if header else request.cookies.get("astrbot_dashboard_jwt", "")
    # This only narrows the already authenticated principal; never grant access from decoded claims.
    try:
        _, payload, _ = credential.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, binascii.Error):
        raise denied from None
    if not isinstance(claims, dict) or "token_type" in claims or claims.get("username") != user:
        raise denied
    return sha256(f"{credential}:{tab}".encode()).digest()


class PagePairing:
    def __init__(self) -> None:
        self._codes: dict[str, _Proof] = {}
        self._tabs: dict[bytes, dict[tuple[str, str], _Proof]] = {}

    def _prune_tab(self, tab: bytes, now: float) -> None:
        bindings = self._tabs.get(tab)
        if not bindings:
            return
        for identity, proof in list(bindings.items()):
            if now >= proof.expires:
                del bindings[identity]
        if not bindings:
            del self._tabs[tab]

    def issue(self, bot: str, sender: str, admin: bool) -> str:
        now = time.monotonic()
        identity = (bot, sender)
        for old, proof in list(self._codes.items()):
            if proof.identity == identity or now >= proof.expires:
                del self._codes[old]
        for tab in list(self._tabs):
            self._prune_tab(tab, now)
        code = secrets.token_hex(8)
        self._codes[code] = _Proof(identity, admin, now + 300)
        return code

    def discard(self, code: str) -> None:
        self._codes.pop(code, None)

    def pair(self, tab: bytes, code: str) -> None:
        proof = self._codes.pop(code, None) if isinstance(code, str) else None
        if proof is None or time.monotonic() >= proof.expires:
            raise PageError("配对码无效、已使用或已过期，请重新私聊原 Bot 获取。")
        self._tabs.setdefault(tab, {})[proof.identity] = _Proof(
            proof.identity, proof.admin, time.monotonic() + 7200
        )

    def unpair(self, tab: bytes, bot: str, sender: str) -> None:
        if not isinstance(bot, str) or not isinstance(sender, str):
            raise PageError("请选择要解绑的身份。")
        bindings = self._tabs.get(tab)
        if bindings:
            bindings.pop((bot, sender), None)
            if not bindings:
                del self._tabs[tab]

    def expires_in(self, tab: bytes) -> int | None:
        bindings = self._tabs.get(tab)
        if not bindings:
            return None
        return max(1, int(min(item.expires for item in bindings.values()) - time.monotonic()) + 1)

    def access(self, tab: bytes, admins: list[str]) -> Access:
        self._prune_tab(tab, time.monotonic())
        bindings = self._tabs.get(tab, {})
        admin = isinstance(admins, list) and any(
            proof.admin and proof.identity[1] in admins for proof in bindings.values()
        )
        return Access(frozenset(bindings), admin)
