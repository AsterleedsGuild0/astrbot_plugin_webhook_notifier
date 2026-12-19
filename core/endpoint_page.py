"""Plugin Page projection and per-operation policy for managed endpoints only."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from astrbot.api import logger

from .github_ignore import IgnoreError, is_id_rule, is_login
from .models import CARD_THEMES, EndpointRecord, EndpointStatus, THEMED_PROVIDER, TargetAlias
from .registry import EndpointRegistry, RegistryConflictError, VISIBLE_STATUSES


class PageError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Access:
    identities: frozenset[tuple[str, str]]
    admin: bool

    def owns(self, record: EndpointRecord) -> bool:
        return (record.owner_platform_id, record.owner_user_id) in self.identities

    def actions(self, record: EndpointRecord) -> list[str]:
        owner = self.owns(record)
        actions = ["delete"] if owner else []
        if record.status in VISIBLE_STATUSES:
            if owner or self.admin:
                actions.append("revoke")
            if owner:
                actions.append("rename")
                if record.provider == THEMED_PROVIDER:
                    actions.append("theme")
                if record.provider == "github" and record.status == EndpointStatus.ACTIVE.value:
                    actions.extend(("add", "remove"))
        return actions


def _target(target: TargetAlias, owner: bool) -> str:
    # Never expose a complete routing string. Admin queries do not confer access to chat IDs.
    _, _, session = target.umo.partition(":")
    kind, _, identifier = session.partition(":")
    label = {"GroupMessage": "群聊", "FriendMessage": "私聊"}.get(kind, "会话")
    alias = "" if target.name == "default" else f"{target.name} · "
    if not owner or not identifier:
        identifier = "#" + sha256(target.umo.encode()).hexdigest()[:8]
    return f"{alias}{label} {identifier}"


def _revision(record: EndpointRecord) -> str:
    # A confirmation must refer to this instance, name, lifecycle and route, even after a chat edit.
    snapshot = [record.path, record.created_at, record.owner_platform_id, record.owner_user_id,
                record.name, record.status, [(t.name, t.umo) for t in record.targets]]
    return sha256(json.dumps(snapshot).encode()).hexdigest()


def list_endpoints(registry: EndpointRegistry, access: Access, base_url: str) -> list[dict[str, Any]]:
    if not access.identities:
        return []
    records = registry.list_managed(None if access.admin else access.identities)
    rows = []
    for record in records:
        owner = access.owns(record)
        latest = registry.deliveries.get(record.path)
        row = {
            "path": record.path, "revision": _revision(record), "name": record.name,
            "bot": record.owner_platform_id, "owner": record.owner_user_id, "mine": owner,
            "provider": record.provider, "status": record.status,
            "targets": [_target(t, owner) for t in record.targets],
            "url": f"{base_url}/{record.path}" if record.status == "active" else None,
            "actions": access.actions(record), "delivery": latest.public() if latest else None,
        }
        if record.provider == THEMED_PROVIDER:
            row["theme"] = record.theme
        if owner and record.provider == "github":
            row["ignored"] = [
                {"login": record.ignore_sender_logins.get(rule), "id": rule[3:]}
                if is_id_rule(rule) else {"login": rule, "id": None}
                for rule in record.ignore_senders
            ]
        rows.append(row)
    return rows


def authorize(record: EndpointRecord | None, access: Access, body: dict) -> EndpointRecord:
    if record is None or body.get("action") not in access.actions(record):
        raise PageError("无权执行此操作，或该 Endpoint 已不可用。请刷新列表。", 403)
    if body.get("revision") != _revision(record):
        raise PageError("Endpoint 已变更，请刷新后重新核对 Bot、名称和目标。", 409)
    return record


async def change_endpoint(registry: EndpointRegistry, access_for_request, resolve, body: dict) -> None:
    path = body.get("path")
    action = body.get("action")
    value = body.get("value", "")
    if not isinstance(path, str) or not isinstance(value, str):
        raise PageError("参数格式错误。")
    if action == "add":
        with registry.locked_managed(path) as record:
            authorize(record, access_for_request(), body)
        if not (is_login(value) or is_id_rule(value)):
            raise IgnoreError("请填写 GitHub 用户名（不含 @）或 id:数字。")
        # Network lookup must not hold the registry lock. Recheck both access and instance below.
        rules, logins = await resolve(registry, (value,))
    with registry.locked_managed(path) as current:
        access = access_for_request()
        record = authorize(current, access, body)
        scope = (record.owner_platform_id, record.owner_user_id, record.name)
        if action == "rename":
            registry.rename_endpoint(*scope, value)
        elif action == "theme":
            if value not in CARD_THEMES:
                raise PageError("主题只能是 light 或 dark。")
            ok, message = registry.set_endpoint_theme(*scope, value)
            if not ok:
                raise RegistryConflictError(message)
        elif action == "add":
            registry.update_github_ignores(record, action, rules, logins)
        elif action == "remove":
            registry.update_github_ignores(record, action, (value,), {})
        elif action == "revoke":
            revoke = registry.revoke_endpoint if access.owns(record) else registry.revoke_endpoint_by_owner_name
            ok, message = revoke(*scope)
            if not ok:
                raise RegistryConflictError(message)
        elif action == "delete":
            registry.delete_endpoint(*scope)
        logger.info(
            f"[WebhookNotifier] endpoint page operation={action} platform={record.owner_platform_id} "
            f"role={'owner' if access.owns(record) else 'admin'} path_id={sha256(path.encode()).hexdigest()[:12]}"
        )
