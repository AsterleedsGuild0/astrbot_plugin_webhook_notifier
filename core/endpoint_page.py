"""Dashboard administration of managed endpoints."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from hashlib import sha256
from typing import Any
from uuid import uuid4

import jwt
from astrbot import core as astrbot_core
from astrbot.api import logger
from astrbot.api.web import request

from .delivery_status import HISTORY_LIMIT
from .endpoint_sessions import Session, SessionDirectory
from .github_ignore import IgnoreError, is_id_rule, is_login, resolve_people
from .github_mentions import GitHubMentions, mention_group, profile
from .models import CARD_THEMES, DEFAULT_CARD_THEME, EndpointRecord, EndpointStatus, supports_theme
from .registry import (
    DASHBOARD_OWNER, EndpointRegistry, RegistryConflictError, VISIBLE_STATUSES,
    active_github, normalize_endpoint_name, supports_omp_policy,
)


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
        if record.supports_theme:
            actions.append("theme")
        if supports_omp_policy(record):
            actions.append("policy")
        if record.provider == "github" and record.status == EndpointStatus.ACTIVE.value:
            actions.extend(("add", "remove"))
        if record.status == EndpointStatus.ACTIVE.value and record.token_hash and not record.revoked_at:
            actions.append("rotate")
            if record.paused:
                actions.append("resume")
            else:
                actions.extend(("pause", "test"))
            if len(record.targets) == 1:
                actions.append("move")
    return actions


def _revision(record: EndpointRecord) -> str:
    # A confirmation must refer to this instance, owner, name, lifecycle and route after chat edits.
    snapshot = [record.path, record.created_at, record.owner_platform_id, record.owner_user_id,
                record.name, record.status, record.paused, record.token_hash, record.pending_request_id,
                [(t.name, t.umo) for t in record.targets], record.policy, record.github_adapter]
    return sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


async def list_endpoints(
    registry: EndpointRegistry, base_url: str, directory: SessionDirectory, omp_defaults: dict[str, Any],
    *, include_profiles: bool,
) -> list[dict[str, Any]]:
    records = registry.list_all_for_admin()
    rows = []
    for record in records:
        slot = registry.deliveries.get(record.path)
        latest = slot.latest if slot else None
        row = {
            "path": record.path, "revision": _revision(record), "name": record.name,
            "bot": record.owner_platform_id,
            "owner": "Dashboard" if record.owner_user_id == DASHBOARD_OWNER else record.owner_user_id,
            "provider": record.provider, "status": record.status, "paused": record.paused,
            "url": f"{base_url}/{record.path}" if record.status == "active" else None,
            "actions": _actions(record), "delivery": latest.public() if latest else None,
        }
        if record.pending_request_id and record.status == EndpointStatus.ACTIVE.value:
            row["move_pending"] = True
        if record.status == EndpointStatus.ACTIVE.value and not record.token_hash:
            row["credential_unclaimed"] = True
        if record.supports_theme:
            row["theme"] = record.theme
        if "policy" in row["actions"]:
            row["policy"] = record.policy
            row["effective_policy"] = omp_defaults | record.policy
        if record.provider == "github":
            row["github_adapter"] = record.github_adapter
            row["ignored"] = [
                {"login": record.ignore_sender_logins.get(rule), "id": rule[3:]}
                if is_id_rule(rule) else {"login": rule, "id": None}
                for rule in record.ignore_senders
            ]
        rows.append(row)

    # Snapshot the delivery and route together before yielding. Writes must not depend
    # on a display lookup after credentials have been issued.
    # 同一实例名切换适配器后，数字 OpenID 也不能当作 OneBot 的 QQ 号查询或展示。
    profiles = {}
    mismatched = set()
    if include_profiles:
        for record in records:
            if record.provider == "github":
                platform = directory.context.get_platform_inst(record.owner_platform_id)
                if platform is not None and not record.matches_adapter(platform.meta().name):
                    mismatched.add(record.path)
        profiles = await directory.recipients({
            target.umo for record in records if record.path not in mismatched for target in record.targets
        })
    for record, row in zip(records, rows, strict=True):
        row["targets"] = []
        for target in record.targets:
            session = profiles.get(target.umo) if record.path not in mismatched else None
            info = (session or Session(target.umo, "")).public()
            info["alias"] = "" if target.name == "default" else target.name
            if active_github(record) and mention_group(directory.context, target.umo, record.github_adapter):
                info["mentions"] = True
            row["targets"].append(info)
    return rows


def _check_revision(record: EndpointRecord | None, body: dict) -> EndpointRecord:
    if record is None or body.get("revision") != _revision(record):
        raise PageError("Endpoint 已变更，请刷新后重新核对 Bot、所有者、名称、目标和通知设置。", 409)
    return record


async def mention_action(registry: EndpointRegistry, mentions: GitHubMentions,
                         reauthorize: Callable[[], None], body: dict) -> dict:
    def group(record):
        record = _check_revision(record, body)
        if active_github(record):
            for target in record.targets:
                if Session(target.umo, "").key == body.get("target"):
                    scope = mention_group(mentions.context, target.umo, record.github_adapter)
                    if scope:
                        return scope
        raise PageError("请选择当前 GitHub Endpoint 已绑定的普通群，并确认 Bot 在线且只连接一个账号。")

    action = body["action"]
    path = body.get("path")
    if not isinstance(path, str):
        raise PageError("请选择 Endpoint。")
    if action in ("mention_save", "mention_delete"):
        ids = [body.get("id")]
        if "previous_id" in body:
            ids.append(body["previous_id"])
        if not all(isinstance(value, str) and is_id_rule("id:" + value) for value in ids):
            raise PageError("请先核对 GitHub 数字 ID。")
    with registry.locked_managed(path) as record:
        scope = group(record)
        if action == "mention_list":
            return mentions.page(scope, body)
        if action == "mention_delete":
            result = mentions.page(scope, body)
    if action != "mention_delete":
        login = body.get("login")
        if not is_login(login) or len(login) > 39 or login.endswith("[bot]"):
            raise PageError("请输入 GitHub 个人用户名（不含 @）。")
        if action == "mention_save" and not isinstance(body.get(scope.member_field), str):
            raise PageError("请选择互动过的群成员。")
        people = await resolve_people((login,))
        reauthorize()
        with registry.locked_managed(path) as record:
            if scope != group(record):
                raise PageError("Bot 或群已变更，请刷新后重试。", 409)
            (user_id, canonical), = people.items()
            user = profile(user_id, canonical)
            if action == "mention_lookup":
                return {"user": user}
            if user["id"] != body["id"]:
                raise PageError("该用户名对应的 GitHub 数字 ID 已变更，请重新查询。", 409)
            result = mentions.page(scope, body, user)
    logger.info(f"[WebhookNotifier] endpoint page operation={action} role=dashboard_admin "
                f"path_id={sha256(path.encode()).hexdigest()[:12]} target={body['target'][:12]}")
    return result


def delivery_history(registry: EndpointRegistry, body: dict) -> dict:
    with registry.locked_managed(body.get("path")) as current:
        record = _check_revision(current, body)
        slot = registry.deliveries.get(record.path)
        return {"limit": HISTORY_LIMIT, "records": [r.public() for r in slot.records] if slot else []}


def _check_action(record: EndpointRecord | None, body: dict) -> EndpointRecord:
    record = _check_revision(record, body)
    if body.get("action") not in _actions(record):
        raise PageError("此 Endpoint 不支持该操作。", 400)
    return record


def endpoint_for_test(registry: EndpointRegistry, body: dict) -> EndpointRecord:
    if body.keys() != {"action", "path", "revision"} or not isinstance(body["path"], str):
        raise PageError("测试只使用当前 Endpoint，不接受其他参数。")
    with registry.locked_managed(body["path"]) as current:
        return _check_action(current, body)


async def session_options(directory: SessionDirectory, body: dict) -> dict:
    bots = directory.bots()
    bot = body.get("bot", next(iter(bots), ""))
    if not isinstance(bot, str) or (bot not in bots and (bot or bots)):
        raise PageError("Bot 不可用，请刷新后重新选择。")
    sessions = await directory.sessions(bot) if bot else []
    return {"bots": [{"id": key, "adapter": value} for key, value in bots.items()],
            "bot": bot, "sessions": [s.public() for s in sessions]}


async def create_endpoint(registry: EndpointRegistry, directory: SessionDirectory, providers,
                          reauthorize: Callable[[], None], resolve, body: dict) -> tuple[EndpointRecord, str]:
    bot, provider, target = (body.get(key) for key in ("bot", "provider", "target"))
    if not all(isinstance(value, str) and value for value in (bot, provider, target)):
        raise PageError("请选择 Bot、Provider 和接收会话。")
    if provider not in providers:
        raise PageError("Provider 不可用。")
    name = body.get("name", "")
    if not isinstance(name, str) or (name and name != normalize_endpoint_name(name)):
        raise PageError("名称只能用英文字母、数字、点、下划线和短横线，首尾须为字母或数字。")
    name = name or f"{provider}-{uuid4().hex[:8]}"
    theme = body.get("theme", DEFAULT_CARD_THEME)
    ignored = body.get("ignored", [])
    if (not isinstance(ignored, list) or not all(isinstance(v, str) for v in ignored)
            or (ignored and provider != "github")):
        raise PageError("只有 GitHub 支持忽略名单，请填写用户名或 id:数字。")
    scope = (bot, DASHBOARD_OWNER, name)
    umo, adapter = await directory.resolve(bot, provider, target)
    # Older pages only offered GitHub for official Bots.
    if provider == "github" and body.get("github_adapter", "qq_official") != adapter:
        raise PageError("Bot 适配器已变更，请刷新后重新选择会话。", 409)
    if theme not in CARD_THEMES or ("theme" in body and not supports_theme(provider, adapter)):
        raise PageError("只有 OMP 和 OneBot GitHub 入口支持浅色或深色卡片主题。")
    rules, logins = await resolve(registry, tuple(ignored), creating=scope)
    if ignored:
        umo, current_adapter = await directory.resolve(bot, provider, target)
        if current_adapter != adapter:
            raise PageError("Bot 适配器已变更，请刷新后重新选择会话。", 409)
    reauthorize()
    return registry.create_private_endpoint(
        *scope, umo, description="Dashboard", provider=provider, theme=theme,
        github_adapter=adapter if provider == "github" else "qq_official",
        ignore_senders=rules, ignore_sender_logins=logins,
    )


async def change_endpoint(registry: EndpointRegistry, directory: SessionDirectory,
                          reauthorize: Callable[[], None], resolve, body: dict) -> str | None:
    path = body.get("path")
    action = body.get("action")
    value = body.get("value", "")
    if not isinstance(path, str) or not isinstance(value, str):
        raise PageError("参数格式错误。")
    credential = None
    if action in ("move", "add"):
        with registry.locked_managed(path) as current:
            snapshot = _check_action(current, body)
        if action == "move":
            target, adapter = await directory.resolve(snapshot.owner_platform_id, snapshot.provider, value)
        else:
            if not (is_login(value) or is_id_rule(value)):
                raise IgnoreError("请填写 GitHub 用户名（不含 @）或 id:数字。")
            rules, logins = await resolve(registry, (value,))
        reauthorize()
    with registry.locked_managed(path) as current:
        record = _check_action(current, body)
        scope = (record.owner_platform_id, record.owner_user_id, record.name)
        if action == "move":
            registry.move_known_target(*scope, target, adapter=adapter)
        elif action in ("pause", "resume"):
            if body.keys() != {"action", "path", "revision"}:
                raise PageError("暂停和恢复不接受其他参数。")
            registry.set_paused(*scope, paused=action == "pause")
        elif action == "rotate":
            ok, credential = registry.rotate_token(*scope, cancel_move=True)
            if not ok:
                raise RegistryConflictError(credential)
        elif action == "rename":
            registry.rename_endpoint(*scope, value)
        elif action == "policy":
            if body.keys() != {"action", "path", "revision", "policy"}:
                raise PageError("请提交当前入口的通知策略。")
            try:
                registry.set_endpoint_policy(*scope, body["policy"])
            except ValueError as exc:
                raise PageError(str(exc)) from exc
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
    return credential
