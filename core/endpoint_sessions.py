"""Resolve Dashboard choices against the current adapter, never a client-supplied UMO."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from hashlib import sha256


class SessionError(ValueError):
    pass


@dataclass(frozen=True)
class Session:
    umo: str
    name: str
    avatar: str = ""
    group_number: str = ""

    @property
    def key(self) -> str:
        return sha256(self.umo.encode()).hexdigest()

    def public(self) -> dict[str, str]:
        _, _, session = self.umo.partition(":")
        kind, _, identifier = session.partition(":")
        profile = {"key": self.key, "id": identifier, "name": self.name if self.name != identifier else "",
                   "avatar": self.avatar, "kind": {"GroupMessage": "group", "FriendMessage": "private"}.get(kind, "other")}
        if self.group_number:
            profile["group_number"] = self.group_number
        return profile


def ambiguous_official_group(provider: str, umo: str) -> bool:
    # QQOfficial.send_by_session strips everything through the last underscore.
    # OMP and GitHub use the exact group OpenID via the platform API instead.
    _, _, session = umo.partition(":")
    kind, _, identifier = session.partition(":")
    return kind == "GroupMessage" and "_" in identifier and provider not in ("omp", "github")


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


async def _isolated_aliases(db, groups: list[str]):
    """Fetch only alias rows for the listed OneBot groups, including sender-isolated names."""
    from astrbot.core.db import po
    from sqlalchemy import and_, or_
    from sqlmodel import select

    column = po.UmoAlias.umo
    async with db.get_db() as connection:
        for offset in range(0, len(groups), 100):
            conditions = []
            for target in groups[offset:offset + 100]:
                prefix, _, group = target.rpartition(":")
                conditions.append(and_(column.startswith(prefix + ":", autoescape=True),
                                       column.endswith("_" + group, autoescape=True)))
            result = await connection.execute(select(po.UmoAlias).where(or_(*conditions)))
            for alias in result.scalars():
                yield alias


def _onebot_avatar(umo: str) -> str:
    bot = umo.partition(":")[0]
    if _onebot_target(bot, umo) != umo:
        return ""
    _, kind, identifier = umo.split(":", 2)
    if kind == "GroupMessage":
        return f"https://p.qlogo.cn/gh/{identifier}/{identifier}/100"
    return f"https://q1.qlogo.cn/g?b=qq&nk={identifier}&s=100"


def _c2c_avatar(platform, event) -> str:
    # qq-botpy 1.2.1 drops avatar from C2CMessage.author; AstrBot preserves the payload.
    data = getattr(event.message_obj.raw_message, "raw_data", None)
    author = data.get("author") if isinstance(data, dict) else None
    if not isinstance(author, dict) or author.get("user_openid") != event.get_sender_id():
        return ""
    source = author.get("avatar")
    if not isinstance(source, str):
        return ""
    match = re.fullmatch(r"https://thirdqq\.qlogo\.cn/qqapp/([1-9][0-9]*)/([A-Za-z0-9_-]+)/(?:0|40|100|640)", source)
    if match and match[1] == str(platform.appid) and match[2] == author["user_openid"]:
        return source
    return ""


class SessionDirectory:
    def __init__(self, context):
        self.context = context
        self._observed: dict[str, tuple[tuple[str, str], dict[str, Session]]] = {}
        # UMO history has no adapter column. Never reinterpret known official IDs as QQ numbers.
        self.official_bots: set[str] = set()

    def remember(self, event) -> None:
        """Remember OneBot sessions and verified QQ C2C metadata for this adapter only."""
        bot = event.get_platform_id()
        platform = self.context.get_platform_inst(bot)
        if platform is None or platform.meta().name != event.get_platform_name() or event.bot is not platform.get_client():
            return
        target = event.unified_msg_origin
        if platform.meta().name == "qq_official":
            self.official_bots.add(bot)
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
        identity = (platform.meta().name, platform.client_self_id)
        if bot not in self._observed or self._observed[bot][0] != identity:
            self._observed[bot] = identity, {}
        contacts = self._observed[bot][1]
        previous = contacts.get(target)
        avatar = _c2c_avatar(platform, event) if platform.meta().name == "qq_official" else ""
        if not name or name in ("N/A", target.split(":", 2)[2]):
            name = previous.name if previous else ""
        contacts[target] = Session(target, name, avatar)

    def _contacts(self, platform, bot: str) -> dict[str, Session]:
        cached = self._observed.get(bot)
        return cached[1] if cached and cached[0] == (platform.meta().name, platform.client_self_id) else {}

    def bots(self) -> dict[str, str]:
        return {meta.id: meta.name for platform in self.context.platform_manager.platform_insts
                if (meta := platform.meta()).name in ("aiocqhttp", "qq_official")
                and meta.id and ":" not in meta.id}

    async def _routes(self, platform, bot: str) -> dict[str, str]:
        """Map original namespaced UMO keys to their actual notification targets."""
        if platform.meta().name == "aiocqhttp":
            if bot in self.official_bots:
                return {target: target for target in self._contacts(platform, bot)}
            umos = await _onebot_umos(self.context.get_db(), bot)
            if self.context.get_platform_inst(bot) is not platform:
                raise SessionError("Bot 已切换，请重新选择会话。")
            routes = {umo: target for umo in umos if (target := _onebot_target(bot, umo))}
            for target in self._contacts(platform, bot):
                routes[target] = target
            return routes

        # The official adapter calls both guild DMs and C2C 'friend'.
        self.official_bots.add(bot)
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

    async def _official_groups(self, platforms, targets) -> dict[str, dict]:
        """Optional presentation lookup only. Never introduce routes from the service."""
        services = getattr(self.context, "service", None)
        if services is None:
            return {}
        requests = {}
        for target in targets:
            bot, _, session = target.partition(":")
            platform = platforms[bot]
            if not platform or platform.meta().name != "qq_official":
                continue
            appid = str(getattr(platform, "appid", "") or "").strip()
            kind, _, openid = session.partition(":")
            if appid and kind == "GroupMessage" and openid:
                requests.setdefault((bot, appid), []).append(openid)
        if not requests:
            return {}
        try:
            bridge = await services.require(
                plugin_id="asterleedsguild0/astrbot_plugin_qq_group_bridge",
                service_id="group-profiles", timeout=0,
            )
            replies = await asyncio.gather(*(
                asyncio.wait_for(bridge.lookup(bot, appid, ids), timeout=1)
                for (bot, appid), ids in requests.items()
            ), return_exceptions=True)
        except Exception:
            # An optional plugin can disappear or fail independently of the Dashboard.
            return {}

        groups = {}
        for ((bot, appid), ids), reply in zip(requests.items(), replies, strict=True):
            platform = self.context.get_platform_inst(bot)
            if (not isinstance(reply, dict) or platform is not platforms[bot]
                    or str(platform.appid).strip() != appid):
                continue
            for openid in ids:
                profile = reply.get(openid)
                if isinstance(profile, dict) and isinstance(profile.get("number"), str):
                    if re.fullmatch(r"[1-9][0-9]{0,9}", profile["number"]):
                        groups[f"{bot}:GroupMessage:{openid}"] = profile
        return groups

    async def _profiles(self, routes: dict[str, str], *, include_isolated: bool) -> dict[str, Session]:
        if not routes:
            return {}
        db = self.context.get_db()
        names: dict[str, tuple[bool, bool, str]] = {}

        def use_alias(alias, target):
            if not target:
                return
            missing = (None, "", "N/A", target.split(":", 2)[-1])
            manual = alias.user_alias not in missing
            name = alias.user_alias if manual else alias.auto_name
            if name in missing:
                return
            # Manual alias first, then the group-wide name over a sender-specific one.
            candidate = (manual, alias.umo == target, name)
            if target not in names or candidate > names[target]:
                names[target] = candidate

        targets = set(routes.values())
        bots = {target.partition(":")[0] for target in targets}
        platforms = {bot: self.context.get_platform_inst(bot) for bot in bots}
        onebot = {bot for bot, platform in platforms.items() if platform and platform.meta().name == "aiocqhttp"}
        reused = onebot & self.official_bots
        umos = [umo for umo in routes if umo.partition(":")[0] not in reused]
        for offset in range(0, len(umos), 500):
            for alias in await db.get_umo_aliases(umos[offset:offset + 500]):
                if alias.umo.partition(":")[0] not in reused:
                    use_alias(alias, routes.get(alias.umo))
        if include_isolated and onebot:
            groups = []
            for target in targets:
                bot, _, session = target.partition(":")
                if bot in onebot and bot not in reused and re.fullmatch(r"GroupMessage:[1-9][0-9]*", session):
                    if target not in names or not names[target][0]:
                        groups.append(target)
            if groups:
                async for alias in _isolated_aliases(db, groups):
                    bot = alias.umo.partition(":")[0]
                    if bot in onebot and bot not in reused:
                        use_alias(alias, routes.get(_onebot_target(bot, alias.umo)))

        groups = await self._official_groups(platforms, targets)
        profiles = {}
        for target in targets:
            bot = target.partition(":")[0]
            platform = platforms[bot]
            observed = self._contacts(platform, bot).get(target) if platform else None
            name = observed.name if observed else ""
            avatar = observed.avatar if observed else ""
            number = ""
            if bot in onebot:
                avatar = _onebot_avatar(target)
            elif target in groups:
                group = groups[target]
                number = group["number"]
                # Never load arbitrary URLs supplied by another plugin.
                avatar = f"https://p.qlogo.cn/gh/{number}/{number}/100"
                if not name and isinstance(group.get("name"), str):
                    name = group["name"]
            profiles[target] = Session(target, names[target][2] if target in names else name, avatar, number)
        return profiles

    async def recipients(
        self, targets: set[str], *, include_isolated: bool = True,
    ) -> dict[str, Session]:
        """Only Dashboard administrators may use sender-isolated aliases."""
        return await self._profiles({target: target for target in targets}, include_isolated=include_isolated)

    async def sessions(self, bot: str) -> list[Session]:
        platform = self._platform(bot)
        profiles = await self._profiles(await self._routes(platform, bot), include_isolated=False)
        if self.context.get_platform_inst(bot) is not platform:
            raise SessionError("Bot 已切换，请重新选择会话。")
        return sorted(profiles.values(), key=lambda s: (not s.name, s.name, s.umo))

    async def resolve(self, bot: str, provider: str, key: str) -> tuple[str, str]:
        platform = self._platform(bot)
        adapter = platform.meta().name
        # Resolve again on write, without querying display names or sorting the directory.
        routes = await self._routes(platform, bot)
        for umo in set(routes.values()):
            if Session(umo, "").key == key:
                if adapter == "qq_official" and ambiguous_official_group(provider, umo):
                    raise SessionError("当前 QQ 官方适配器无法按此群标识安全投递该 Provider。")
                return umo, adapter
        raise SessionError("会话不属于当前 Bot 或已不可用，请刷新会话后重新选择。")
