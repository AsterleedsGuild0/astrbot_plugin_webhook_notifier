"""Resolve Dashboard choices against the current adapter, never a client-supplied UMO."""

from __future__ import annotations

import re
from dataclasses import dataclass
from collections.abc import Iterable
from hashlib import sha256


class SessionError(ValueError):
    pass


@dataclass(frozen=True)
class Session:
    umo: str
    name: str

    @property
    def key(self) -> str:
        return sha256(self.umo.encode()).hexdigest()

    def public(self) -> dict[str, str]:
        _, kind, identifier = self.umo.split(":", 2)
        return {"key": self.key, "id": identifier, "name": self.name,
                "kind": "group" if kind == "GroupMessage" else "private"}


async def _onebot_umos(db, bot: str) -> set[str]:
    # Same sources as Dashboard's list_known_umos; never load conversations or their titles.
    from astrbot.core.db import po
    from sqlmodel import select

    columns = [po.UmoAlias.umo]
    columns.append(po.ConversationV3.umo if hasattr(po, "ConversationV3") else po.ConversationV2.user_id)
    if hasattr(po, "UmoSender"):
        columns.append(po.UmoSender.umo)
    queries = [select(c).where(c.startswith(bot + ":", autoescape=True)) for c in columns]
    async with db.get_db() as connection:
        rows = await connection.execute(queries[0].union(*queries[1:]))
        return {umo for (umo,) in rows if re.fullmatch(
            rf"{re.escape(bot)}:(?:GroupMessage|FriendMessage):[1-9][0-9]*", umo
        )}


class SessionDirectory:
    def __init__(self, context):
        self.context = context
        self._c2c: dict[str, tuple[str, dict[str, str]]] = {}

    def remember_c2c(self, event) -> None:
        # The official adapter calls both guild DMs and C2C 'friend'. Only a C2C
        # event carries author.user_openid. Keep names/IDs, not events or messages.
        bot = event.get_platform_id()
        platform = self.context.get_platform_inst(bot)
        if platform is None or platform.meta().name != "qq_official":
            return
        if bot not in self._c2c or self._c2c[bot][0] != platform.client_self_id:
            self._c2c[bot] = platform.client_self_id, {}
        self._c2c[bot][1][event.get_sender_id()] = event.get_sender_name() or ""

    def bots(self) -> dict[str, str]:
        return {meta.id: meta.name for platform in self.context.platform_manager.platform_insts
                if (meta := platform.meta()).name in ("aiocqhttp", "qq_official")
                and meta.id and ":" not in meta.id}

    def _official(self, platform, bot: str) -> dict[str, str]:
        instance, contacts = self._c2c.get(bot, (None, {}))
        if instance != platform.client_self_id:
            contacts = {}
        mixed = platform.config.get("enable_guild_direct_message", True)
        known = {}
        for identifier, scene in platform._session_scene.items():
            if not re.fullmatch(r"[\w-]+", identifier):
                continue
            if scene == "group":
                known[f"{bot}:GroupMessage:{identifier}"] = ""
            elif scene == "friend" and (not mixed or identifier in contacts):
                known[f"{bot}:FriendMessage:{identifier}"] = contacts.get(identifier, "")
        return known

    def _platform(self, bot: str):
        platform = self.context.get_platform_inst(bot)
        if not platform or platform.meta().id != bot or ":" in bot:
            raise SessionError("Bot 不可用，请刷新后重新选择。")
        if platform.meta().name not in ("qq_official", "aiocqhttp"):
            raise SessionError("此 Bot 不支持 Webhook 通知。")
        return platform

    async def sessions(self, bot: str) -> list[Session]:
        platform = self._platform(bot)
        db = self.context.get_db()
        official = platform.meta().name == "qq_official"
        known = self._official(platform, bot) if official else dict.fromkeys(await _onebot_umos(db, bot), "")
        umos = list(known)
        for offset in range(0, len(umos), 500):
            for alias in await db.get_umo_aliases(umos[offset:offset + 500]):
                if alias.umo in known:
                    known[alias.umo] = alias.user_alias or alias.auto_name or known[alias.umo]
        if self.context.get_platform_inst(bot) is not platform:
            raise SessionError("Bot 已切换，请重新选择会话。")
        return [Session(umo, name) for umo, name in sorted(known.items(), key=lambda pair: (not pair[1], pair[1], pair[0]))]

    async def resolve(self, bot: str, provider: str, key: str) -> str:
        platform = self._platform(bot)
        official = platform.meta().name == "qq_official"
        if provider == "github" and not official:
            raise SessionError("GitHub 通知仅支持 QQ 官方 Bot（WebSocket）。")
        # Resolve again on write, without querying display names or sorting the directory.
        known: Iterable[str] = self._official(platform, bot) if official else await _onebot_umos(self.context.get_db(), bot)
        if self.context.get_platform_inst(bot) is not platform:
            raise SessionError("Bot 已切换，请重新选择会话。")
        for umo in known:
            if Session(umo, "").key == key:
                _, kind, identifier = umo.split(":", 2)
                # QQOfficial.send_by_session strips everything through the last underscore.
                if official and kind == "GroupMessage" and "_" in identifier and provider not in ("omp", "github"):
                    raise SessionError("当前 QQ 官方适配器无法按此群标识安全投递该 Provider。")
                return umo
        raise SessionError("会话不属于当前 Bot 或已不可用，请刷新会话后重新选择。")
