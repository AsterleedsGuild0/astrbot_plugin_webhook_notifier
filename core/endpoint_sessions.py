"""Resolve Dashboard choices against the current adapter, never a client-supplied UMO."""

from __future__ import annotations

import re
from dataclasses import dataclass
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


def _onebot_target(bot: str, umo: str) -> str | None:
    """AstrBot unique_session isolates group history by sender, not the delivery address."""
    platform, _, session = umo.partition(":")
    if platform != bot:
        return None
    if re.fullmatch(r"FriendMessage:[1-9][0-9]*", session):
        return umo
    group = re.fullmatch(r"GroupMessage:(?:[1-9][0-9]*_)?([1-9][0-9]*)", session)
    return f"{bot}:GroupMessage:{group[1]}" if group else None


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
        return {umo for (umo,) in rows}


class SessionDirectory:
    def __init__(self, context):
        self.context = context
        self._observed: dict[str, tuple[str, dict[str, str]]] = {}

    def remember(self, event) -> None:
        """Remember OneBot sessions and verified QQ C2C metadata for this adapter only."""
        bot = event.get_platform_id()
        platform = self.context.get_platform_inst(bot)
        if platform is None or platform.meta().name != event.get_platform_name() or event.bot is not platform.get_client():
            return
        target = event.unified_msg_origin
        if platform.meta().name == "aiocqhttp":
            target = _onebot_target(bot, target)
            if not target:
                return
        if target.startswith(f"{bot}:GroupMessage:"):
            if target != f"{bot}:GroupMessage:{event.get_group_id()}":
                return
            group = getattr(event.message_obj, "group", None)
            name = getattr(group, "group_name", None)
        else:
            if target != f"{bot}:FriendMessage:{event.get_sender_id()}":
                return
            name = event.get_sender_name()
        if bot not in self._observed or self._observed[bot][0] != platform.client_self_id:
            self._observed[bot] = platform.client_self_id, {}
        contacts = self._observed[bot][1]
        if name and name != "N/A":
            contacts[target] = name
        else:
            contacts.setdefault(target, "")

    def _contacts(self, platform, bot: str) -> dict[str, str]:
        cached = self._observed.get(bot)
        return cached[1] if cached and cached[0] == platform.client_self_id else {}

    def bots(self) -> dict[str, str]:
        return {meta.id: meta.name for platform in self.context.platform_manager.platform_insts
                if (meta := platform.meta()).name in ("aiocqhttp", "qq_official")
                and meta.id and ":" not in meta.id}

    async def _routes(self, platform, bot: str) -> dict[str, str]:
        """Map original namespaced UMO keys to their actual notification targets."""
        if platform.meta().name == "aiocqhttp":
            umos = await _onebot_umos(self.context.get_db(), bot)
            if self.context.get_platform_inst(bot) is not platform:
                raise SessionError("Bot 已切换，请重新选择会话。")
            routes = {umo: target for umo in umos if (target := _onebot_target(bot, umo))}
            for target in self._contacts(platform, bot):
                routes[target] = target
            return routes

        # The official adapter calls both guild DMs and C2C 'friend'.
        contacts = self._contacts(platform, bot)
        mixed = platform.config.get("enable_guild_direct_message", True)
        routes = {}
        for identifier, scene in platform._session_scene.items():
            if not re.fullmatch(r"[\w-]+", identifier):
                continue
            if scene == "group":
                target = f"{bot}:GroupMessage:{identifier}"
            elif scene == "friend":
                target = f"{bot}:FriendMessage:{identifier}"
                if mixed and target not in contacts:
                    continue
            else:
                continue
            routes[target] = target
        return routes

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
        routes = await self._routes(platform, bot)
        umos = list(routes)
        names: dict[str, tuple[bool, bool, str]] = {}
        for offset in range(0, len(umos), 500):
            for alias in await db.get_umo_aliases(umos[offset:offset + 500]):
                target = routes.get(alias.umo)
                name = alias.user_alias or alias.auto_name
                if target and name and name != "N/A":
                    # Prefer a manual alias, then the group-wide name over a sender-specific one.
                    candidate = (bool(alias.user_alias), alias.umo == target, name)
                    if target not in names or candidate > names[target]:
                        names[target] = candidate
        if self.context.get_platform_inst(bot) is not platform:
            raise SessionError("Bot 已切换，请重新选择会话。")
        contacts = self._contacts(platform, bot)
        sessions = [Session(target, names[target][2] if target in names else contacts.get(target, ""))
                    for target in set(routes.values())]
        return sorted(sessions, key=lambda s: (not s.name, s.name, s.umo))

    async def resolve(self, bot: str, provider: str, key: str) -> str:
        platform = self._platform(bot)
        official = platform.meta().name == "qq_official"
        if provider == "github" and not official:
            raise SessionError("GitHub 通知仅支持 QQ 官方 Bot（WebSocket）。")
        # Resolve again on write, without querying display names or sorting the directory.
        routes = await self._routes(platform, bot)
        for umo in set(routes.values()):
            if Session(umo, "").key == key:
                _, kind, identifier = umo.split(":", 2)
                # QQOfficial.send_by_session strips everything through the last underscore.
                if official and kind == "GroupMessage" and "_" in identifier and provider not in ("omp", "github"):
                    raise SessionError("当前 QQ 官方适配器无法按此群标识安全投递该 Provider。")
                return umo
        raise SessionError("会话不属于当前 Bot 或已不可用，请刷新会话后重新选择。")
