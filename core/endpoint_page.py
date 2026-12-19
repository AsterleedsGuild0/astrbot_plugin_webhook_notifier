"""Dashboard-only management of existing, non-quarantined endpoints."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Any

import jwt
from astrbot import core as astrbot_core
from astrbot.api import logger
from astrbot.api.web import request

from .github_ignore import IgnoreError, is_id_rule, is_login
from .models import CARD_THEMES, EndpointRecord, EndpointStatus, THEMED_PROVIDER, TargetAlias
from .registry import EndpointRegistry, RegistryConflictError, VISIBLE_STATUSES


class PageError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def require_dashboard_admin(config: Mapping[str, Any]) -> None:
    """Plugin scope also admits API keys. Only accept the host's actual Dashboard login JWT."""
    denied = PageError("请使用 AstrBot Dashboard 管理员账号登录后打开 Endpoint 管理。", 403)
    dashboard = config.get("dashboard")
    principal = getattr(request, "username", None)
    if (
        astrbot_core.DEMO_MODE
        or not isinstance(dashboard, Mapping)
        or not isinstance(principal, str)
        or not principal.strip()
        or principal.startswith("api_key:")
        or principal != dashboard.get("username")
        or request.headers.get("X-API-Key")
        or request.query.get("api_key")
        or request.query.get("key")
    ):
        raise denied
    secret = dashboard.get("jwt_secret")
    if not isinstance(secret, str) or not secret.strip():
        raise denied
    header = request.headers.get("Authorization", "").strip()
    if header:
        scheme, _, credential = header.partition(" ")
        if scheme.lower() != "bearer":
            raise denied
    else:
        credential = request.cookies.get("astrbot_dashboard_jwt", "")
    try:
        claims = jwt.decode(
            credential.strip(), secret, algorithms=["HS256"], options={"require": ["exp", "username"]}
        )
    except jwt.InvalidTokenError:
        raise denied from None
    # AuthService.generate_jwt issues username + exp, plus auth_source for desktop logins.
    # Older hosts also pass signed plugin-page asset tokens through the extensions route.
    if (
        claims.keys() - {"username", "exp", "auth_source"}
        or claims["username"] != principal
        or claims.get("auth_source", "password") not in ("password", "desktop")
    ):
        raise denied
    if (request.content_type or "").partition(";")[0].strip().lower() != "application/json":
        raise PageError("请使用 JSON 请求。", 415)


def _actions(record: EndpointRecord) -> list[str]:
    actions = ["delete"]
    if record.status in VISIBLE_STATUSES:
        actions.extend(("revoke", "rename"))
        if record.provider == THEMED_PROVIDER:
            actions.append("theme")
        if record.provider == "github" and record.status == EndpointStatus.ACTIVE.value:
            actions.extend(("add", "remove"))
    return actions


def _target(target: TargetAlias) -> str:
    _, _, session = target.umo.partition(":")
    kind, _, identifier = session.partition(":")
    label = {"GroupMessage": "群聊", "FriendMessage": "私聊"}.get(kind, "会话")
    alias = "" if target.name == "default" else f"{target.name} · "
    return f"{alias}{label} {identifier}".strip()


def _revision(record: EndpointRecord) -> str:
    # A confirmation must refer to this instance, owner, name, lifecycle and route after chat edits.
    snapshot = [record.path, record.created_at, record.owner_platform_id, record.owner_user_id,
                record.name, record.status, [(t.name, t.umo) for t in record.targets]]
    return sha256(json.dumps(snapshot).encode()).hexdigest()


def list_endpoints(registry: EndpointRegistry, base_url: str) -> list[dict[str, Any]]:
    rows = []
    for record in registry.list_all_for_admin():
        slot = registry.deliveries.get(record.path)
        latest = slot.latest if slot else None
        row = {
            "path": record.path, "revision": _revision(record), "name": record.name,
            "bot": record.owner_platform_id, "owner": record.owner_user_id,
            "provider": record.provider, "status": record.status,
            "targets": [_target(t) for t in record.targets],
            "url": f"{base_url}/{record.path}" if record.status == "active" else None,
            "actions": _actions(record), "delivery": latest.public() if latest else None,
        }
        if record.status == EndpointStatus.ACTIVE.value and not record.token_hash:
            row["credential_unclaimed"] = True
        if record.provider == THEMED_PROVIDER:
            row["theme"] = record.theme
        if record.provider == "github":
            row["ignored"] = [
                {"login": record.ignore_sender_logins.get(rule), "id": rule[3:]}
                if is_id_rule(rule) else {"login": rule, "id": None}
                for rule in record.ignore_senders
            ]
        rows.append(row)
    return rows


def _check_action(record: EndpointRecord | None, body: dict) -> EndpointRecord:
    if record is None or body.get("revision") != _revision(record):
        raise PageError("Endpoint 已变更，请刷新后重新核对 Bot、所有者、名称和目标。", 409)
    if body.get("action") not in _actions(record):
        raise PageError("此 Endpoint 不支持该操作。", 400)
    return record


async def change_endpoint(registry: EndpointRegistry, reauthorize: Callable[[], None], resolve, body: dict) -> None:
    path = body.get("path")
    action = body.get("action")
    value = body.get("value", "")
    if not isinstance(path, str) or not isinstance(value, str):
        raise PageError("参数格式错误。")
    if action == "add":
        with registry.locked_managed(path) as record:
            _check_action(record, body)
        if not (is_login(value) or is_id_rule(value)):
            raise IgnoreError("请填写 GitHub 用户名（不含 @）或 id:数字。")
        # The network lookup may outlive a login or an endpoint. Recheck both before writing.
        rules, logins = await resolve(registry, (value,))
        reauthorize()
    with registry.locked_managed(path) as current:
        record = _check_action(current, body)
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
            ok, message = registry.revoke_endpoint_by_owner_name(*scope)
            if not ok:
                raise RegistryConflictError(message)
        elif action == "delete":
            registry.delete_endpoint(*scope)
        logger.info(
            f"[WebhookNotifier] endpoint page operation={action} platform={record.owner_platform_id} "
            f"role=dashboard_admin path_id={sha256(path.encode()).hexdigest()[:12]}"
        )
