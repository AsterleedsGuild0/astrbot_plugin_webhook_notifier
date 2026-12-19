"""QQ official group identities. Only an observed group author can become a recipient."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from hashlib import sha256
from pathlib import Path

from astrbot.api import logger

from .github_ignore import resolve_people
from .registry import RegistryConflictError

# A platform ID can be reused for another application. Both must still match.
Scope = tuple[str, str]  # group UMO, QQ application ID
_OPENID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def official_group(context, umo: str) -> Scope | None:
    bot, _, route = umo.partition(":")
    kind, _, group = route.partition(":")
    if kind != "GroupMessage" or not _OPENID.fullmatch(group):
        return None
    platform = context.get_platform_inst(bot)
    if not platform or platform.meta().id != bot or platform.meta().name != "qq_official":
        return None
    appid = str(getattr(platform, "appid", "") or "").strip()
    if not appid or platform._session_scene.get(group) not in (None, "group"):
        return None
    return umo, appid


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
        scope = official_group(self.context, umo)
        if (not scope or event.bot is not self.context.get_platform_inst(bot).get_client()
                or not registry.has_github_target(umo)):
            return
        data = getattr(event.message_obj.raw_message, "raw_data", None)
        if not isinstance(data, dict) or data.get("group_openid") != group:
            return
        author = data.get("author")
        if not isinstance(author, dict) or author.get("bot"):
            return
        member = author.get("member_openid")
        if (not isinstance(member, str) or not _OPENID.fullmatch(member)
                or member != event.get_sender_id()):
            return
        name = author.get("member_nickname") or author.get("username")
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

            members = [
                {"member_openid": member, "name": name, "last_seen": seen}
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
                    if not any(m["member_openid"] == body["member_openid"] for m in members):
                        raise RegistryConflictError("请选择本群与当前 Bot 互动过的成员。")
                    db.execute("INSERT INTO mappings VALUES (?,?,?,?,?)",
                               (*scope, user["id"], user["login"], body["member_openid"]))
                mappings = self._mappings(scope)
            return {"members": members, "mapping_revision": revision(), "mappings": [
                {**profile(user_id, login), "member_openid": member} for user_id, login, member in mappings
            ]}

    async def resolve(self, event, targets, *, native: bool) -> dict[Scope, tuple[bytes, tuple[str, ...]]]:
        """Only look up logins if an eligible, not-yet-notified group has mappings."""
        pending = {}
        needs_lookup = False
        try:
            for target in targets:
                scope = official_group(self.context, target.umo)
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
        """Read the current mapping and reserve the group/object before the only QQ POST."""
        scope = official_group(self.context, umo)
        if not scope or scope not in resolved:
            return ""
        key, ids = resolved[scope]
        try:
            with self.db as db:
                # A submitted ordinary notification is a decision too. Replaying it
                # after a rename, mapping change or text-mode switch must not page anyone.
                if not db.execute("INSERT OR IGNORE INTO notified VALUES (?)", (key,)).rowcount or not ids:
                    return ""
                members = dict.fromkeys(row[0] for row in db.execute(
                    "SELECT member FROM mappings JOIN members USING (umo,appid,member) "
                    "WHERE umo=? AND appid=? AND user_id IN ("
                    + ",".join("?" for _ in ids) + ")", (*scope, *ids)
                ) if _OPENID.fullmatch(row[0]))
        except (sqlite3.Error, OSError):
            logger.warning("[WebhookNotifier] GitHub 群映射或去重记录不可用，本次不点名。")
            return ""
        return " ".join(f'<qqbot-at-user id="{member}" />' for member in members)
