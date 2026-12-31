"""Only a group author observed by this QQ account can become a recipient."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

from astrbot.api import logger

from .github_ignore import resolve_people
from .registry import RegistryConflictError

_OPENID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_ONEBOT = "aiocqhttp:"


class Scope(NamedTuple):
    # Preserve the existing (UMO, appid) database and deduplication keys for official Bots.
    umo: str
    account: str

    @property
    def bot_qq(self) -> str:
        return self.account[len(_ONEBOT):] if self.account.startswith(_ONEBOT) else ""

    @property
    def member_field(self) -> str:
        return "member_qq" if self.bot_qq else "member_openid"


def _onebot_id(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[1-9][0-9]{0,18}", value)) and int(value) < 2**63


def onebot_account(platform) -> str | None:
    """CQHttp keys reverse API connections by X-Self-ID. AstrBot's client_self_id is a UUID."""
    clients = getattr(platform.get_client(), "_wsr_api_clients", None)
    if not isinstance(clients, dict) or len(clients) != 1:
        return None
    account, = clients
    return account if _onebot_id(account) else None


def mention_group(context, umo: str, adapter: str | None = None) -> Scope | None:
    bot, _, route = umo.partition(":")
    kind, _, group = route.partition(":")
    if kind != "GroupMessage" or not _OPENID.fullmatch(group):
        return None
    platform = context.get_platform_inst(bot)
    if not platform:
        return None
    meta = platform.meta()
    if meta.id != bot or (adapter is not None and meta.name != adapter):
        return None
    if meta.name == "aiocqhttp":
        account = onebot_account(platform) if _onebot_id(group) else None
        return Scope(umo, _ONEBOT + account) if account else None
    if meta.name != "qq_official":
        return None
    appid = str(getattr(platform, "appid", "") or "").strip()
    if not appid or appid.startswith(_ONEBOT) or platform._session_scene.get(group) not in (None, "group"):
        return None
    return Scope(umo, appid)


def _onebot_author(event, scope: Scope, group: str) -> tuple[str, object] | None:
    from aiocqhttp import Event

    account = scope.bot_qq
    raw = event.message_obj.raw_message
    if (not isinstance(raw, Event) or raw.get("post_type") != "message"
            or raw.get("message_type") != "group" or raw.get("sub_type", "normal") != "normal"
            or raw.get("anonymous") is not None or str(raw.get("group_id")) != group
            or str(raw.get("self_id")) != account or getattr(event.message_obj, "self_id", None) != account):
        return None
    sender = raw.get("sender")
    member = event.get_sender_id()
    if (not _onebot_id(member) or member == account or not isinstance(sender, dict)
            or str(sender.get("user_id")) != member or str(raw.get("user_id")) != member):
        return None
    # AstrBot's unique_session can prefix the group with this sender's QQ.
    bot = event.get_platform_id()
    if event.unified_msg_origin not in (scope.umo, f"{bot}:GroupMessage:{member}_{group}"):
        return None
    return member, sender.get("card") or sender.get("nickname")


def _official_author(event, group: str) -> tuple[str, object] | None:
    data = getattr(event.message_obj.raw_message, "raw_data", None)
    if not isinstance(data, dict) or data.get("group_openid") != group:
        return None
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot"):
        return None
    member = author.get("member_openid")
    if (not isinstance(member, str) or not _OPENID.fullmatch(member)
            or member != event.get_sender_id()):
        return None
    return member, author.get("member_nickname") or author.get("username")


def profile(user_id: str, login: str) -> dict[str, str]:
    return {"login": login, "id": user_id, "avatar": f"https://avatars.githubusercontent.com/u/{user_id}?v=4"}


_SCHEMA = """
BEGIN;
CREATE TABLE members (
    umo TEXT, appid TEXT, member TEXT, name TEXT NOT NULL, seen INTEGER NOT NULL,
    PRIMARY KEY (umo, appid, member)
) WITHOUT ROWID;
CREATE TABLE mappings (
    umo TEXT, appid TEXT, user_id TEXT, login TEXT NOT NULL, member TEXT NOT NULL,
    PRIMARY KEY (umo, appid, user_id),
    FOREIGN KEY (umo, appid, member) REFERENCES members ON DELETE CASCADE
) WITHOUT ROWID;
CREATE TABLE notified (fingerprint BLOB PRIMARY KEY) WITHOUT ROWID;
PRAGMA user_version=1;
COMMIT;
"""


class GitHubMentions:
    def __init__(self, context, data_dir: str | Path):
        self.context = context
        self.path = Path(data_dir) / "github_mentions.sqlite3"
        self._connection: sqlite3.Connection | None = None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    @property
    def db(self) -> sqlite3.Connection:
        if self._connection is None:
            if not self.path.exists():
                self.path.touch(mode=0o600)
            db = sqlite3.connect(self.path, timeout=0)
            try:
                db.execute("PRAGMA foreign_keys=ON")
                version, = db.execute("PRAGMA user_version").fetchone()
                if version == 0:
                    db.executescript(_SCHEMA)
                elif version != 1:
                    raise sqlite3.DatabaseError("Unsupported GitHub mapping schema")
            except sqlite3.Error:
                db.close()
                raise
            self._connection = db
        return self._connection

    def remember(self, event, registry) -> None:
        bot = event.get_platform_id()
        group = event.get_group_id()
        umo = f"{bot}:GroupMessage:{group}"
        adapter = event.get_platform_name()
        if not registry.has_github_target(umo, adapter):
            return
        scope = mention_group(self.context, umo, adapter)
        if not scope or getattr(event, "bot", None) is not self.context.get_platform_inst(bot).get_client():
            return
        author = _onebot_author(event, scope, group) if scope.bot_qq else _official_author(event, group)
        if not author:
            return
        member, name = author
        name = name.strip()[:100] if isinstance(name, str) else ""
        with self.db as db:
            db.execute("""
                INSERT INTO members VALUES (?,?,?,?,?)
                ON CONFLICT(umo, appid, member) DO UPDATE SET
                    name=coalesce(nullif(excluded.name,''),members.name), seen=excluded.seen
                WHERE members.seen != excluded.seen OR (excluded.name != '' AND excluded.name != members.name)
            """, (*scope, member, name, int(time.time())))

    def _mappings(self, scope: Scope) -> list[tuple[str, str, str]]:
        return self.db.execute(
            "SELECT user_id,login,member FROM mappings WHERE umo=? AND appid=? ORDER BY user_id", scope
        ).fetchall()

    def page(self, scope: Scope, body: dict, user: dict | None = None) -> dict:
        """Synchronous snapshot or compare-and-swap, after any network work and reauthorization."""
        action = body["action"]
        with self.db as db:
            if action != "mention_list":
                db.execute("BEGIN IMMEDIATE")
            mappings = self._mappings(scope)

            def revision() -> str:
                return sha256(json.dumps([scope, mappings]).encode()).hexdigest()

            field = scope.member_field
            members = [
                {field: member, "name": name, "last_seen": seen}
                for member, name, seen in db.execute(
                    "SELECT member,name,seen FROM members WHERE umo=? AND appid=? ORDER BY seen DESC,member", scope
                )
            ]
            if action != "mention_list":
                if body.get("mapping_revision") != revision():
                    raise RegistryConflictError("群映射已变更，请刷新后重新核对。")
                ids = {row[0] for row in mappings}
                previous = body.get("previous_id") if user else body["id"]
                if previous is not None:
                    if previous not in ids:
                        raise RegistryConflictError("原映射已不存在，请刷新后重试。")
                    db.execute("DELETE FROM mappings WHERE umo=? AND appid=? AND user_id=?", (*scope, previous))
                if user:
                    if user["id"] in ids and previous != user["id"]:
                        raise RegistryConflictError("该 GitHub 账号已有映射，请编辑原映射。")
                    if not any(m[field] == body[field] for m in members):
                        raise RegistryConflictError("请选择本群与当前 Bot 互动过的成员。")
                    db.execute("INSERT INTO mappings VALUES (?,?,?,?,?)",
                               (*scope, user["id"], user["login"], body[field]))
                mappings = self._mappings(scope)
            result = {"members": members, "mapping_revision": revision(), "mappings": [
                {**profile(user_id, login), field: member} for user_id, login, member in mappings
            ]}
            if scope.bot_qq:
                result["bot_qq"] = scope.bot_qq
            return result

    async def resolve(self, event, targets, *, native: bool) -> dict[Scope, tuple[bytes, tuple[str, ...]]]:
        """Only look up logins if an eligible, not-yet-notified group has mappings."""
        pending = {}
        needs_lookup = False
        try:
            for target in targets:
                scope = mention_group(self.context, target.umo)
                if not scope:
                    continue
                key = sha256(json.dumps([scope, event.mention_key]).encode()).digest()
                if native:
                    row = self.db.execute(
                        "SELECT EXISTS(SELECT 1 FROM mappings WHERE umo=? AND appid=?) "
                        "WHERE NOT EXISTS(SELECT 1 FROM notified WHERE fingerprint=?)", (*scope, key)
                    ).fetchone()
                    if not row:
                        continue
                    needs_lookup = needs_lookup or bool(row[0])
                pending[scope] = key
        except (sqlite3.Error, OSError):
            logger.warning("[WebhookNotifier] GitHub 群映射不可读，本次不点名。")
            return {}
        ids = tuple(await resolve_people(event.mention_logins, best_effort=True)) if needs_lookup else ()
        return {scope: (key, ids) for scope, key in pending.items()}

    def claim(self, umo: str, resolved: dict) -> str:
        members = self._claim(umo, resolved, "qq_official")
        return " ".join(f'<qqbot-at-user id="{member}" />' for member in members)

    def claim_onebot(self, umo: str, resolved: dict) -> tuple[str, ...]:
        return self._claim(umo, resolved, "aiocqhttp")

    def _claim(self, umo: str, resolved: dict, adapter: str) -> tuple[str, ...]:
        """Read the current mapping and reserve the account/group/object before sending."""
        scope = mention_group(self.context, umo, adapter)
        if not scope or scope not in resolved:
            return ()
        key, ids = resolved[scope]
        try:
            with self.db as db:
                # A submitted ordinary notification is a decision too. Replaying it
                # after a rename, mapping change or text-mode switch must not page anyone.
                if not db.execute("INSERT OR IGNORE INTO notified VALUES (?)", (key,)).rowcount or not ids:
                    return ()
                members = db.execute(
                    "SELECT DISTINCT member FROM mappings JOIN members USING (umo,appid,member) "
                    "WHERE umo=? AND appid=? AND user_id IN ("
                    + ",".join("?" for _ in ids) + ")", (*scope, *ids)
                )
                if account := scope.bot_qq:
                    return tuple(m for (m,) in members if _onebot_id(m) and m != account)
                return tuple(m for (m,) in members if _OPENID.fullmatch(m))
        except (sqlite3.Error, OSError):
            logger.warning("[WebhookNotifier] GitHub 群映射或去重记录不可用，本次不点名。")
            return ()
