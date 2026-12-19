"""GitHub identities for sender filters and group mentions. Saved names are display only."""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from aiohttp import ClientSession

    from .models import EndpointRecord


_LOGIN = re.compile(r"[a-z0-9][a-z0-9_-]*(?:\[bot\])?", re.ASCII | re.IGNORECASE)
_MAX_LOOKUPS = 10
_MAX_RESPONSE = 64 * 1024


class IgnoreError(ValueError):
    """Safe to return to the requesting owner."""


def is_id_rule(value: str) -> bool:
    return bool(re.fullmatch(r"id:[1-9][0-9]{0,18}", value)) and int(value[3:]) < 2**63


def is_login(value: object) -> bool:
    return isinstance(value, str) and _LOGIN.fullmatch(value) is not None


def ignore_text(record: EndpointRecord) -> str:
    def label(rule: str) -> str:
        if not rule.startswith("id:"):
            return f"login:{rule}"
        login = record.ignore_sender_logins.get(rule)
        return f"{login}（{rule}）" if login else rule

    text = " ".join(map(label, record.ignore_senders)) or "空"
    if any(
        rule.startswith("id:") and rule not in record.ignore_sender_logins
        for rule in record.ignore_senders
    ):
        text += "（只有 ID 的条目请用 id:数字 移除）"
    return text


def removal_keys(values: tuple[str, ...], logins: dict[str, str]) -> set[str]:
    by_login: dict[str, list[str]] = {}
    for rule, login in logins.items():
        by_login.setdefault(login.lower(), []).append(rule)
    removed = set()
    for value in values:
        if is_id_rule(value):
            removed.add(value)
        elif value.startswith("login:") and is_login(value[6:]):
            removed.add(value[6:].lower())
        elif is_login(value):
            matches = by_login.get(value.lower(), [])
            if len(matches) > 1:
                raise IgnoreError(
                    f"{value} 对应多个账号，请指定 {' 或 '.join(matches)}。"
                )
            removed.update(matches)
        else:
            raise IgnoreError("请填写保存的用户名、id:数字 或旧规则 login:登录名。")
    return removed


def _client(timeout: float) -> ClientSession:
    from aiohttp import ClientSession, ClientTimeout

    return ClientSession(
        headers={"Accept": "application/vnd.github+json", "User-Agent": "AstrBot-Webhook-Notifier"},
        timeout=ClientTimeout(total=timeout),
    )


async def _lookup(session: ClientSession, username: str, *, personal: bool = False) -> tuple[str, str]:
    url = "https://api.github.com/users/" + quote(username, safe="")
    async with session.get(url, allow_redirects=False) as response:
        if response.status == 404:
            raise IgnoreError("找不到该用户")
        if response.status == 429 or (
            response.status == 403
            and (
                response.headers.get("X-RateLimit-Remaining") == "0"
                or "Retry-After" in response.headers
            )
        ):
            raise IgnoreError("GitHub 请求已限流")
        if response.status == 403:
            raise IgnoreError("GitHub 拒绝访问（HTTP 403，可能已限流）")
        if response.status != 200:
            raise IgnoreError(f"GitHub 拒绝或无法处理请求（HTTP {response.status}）")
        body = bytearray()
        async for chunk in response.content.iter_chunked(8192):
            if len(body) + len(chunk) > _MAX_RESPONSE:
                raise IgnoreError("GitHub 响应过大")
            body.extend(chunk)
    try:
        profile = json.loads(body)
    except (ValueError, RecursionError):
        raise IgnoreError("GitHub 返回的用户资料无效") from None
    if isinstance(profile, dict):
        if personal and profile.get("type") != "User":
            raise IgnoreError("只能映射 GitHub 个人账号")
        login, user_id = profile.get("login"), profile.get("id")
        if (
            is_login(login)
            and login.lower() == username.lower()
            and type(user_id) is int
            and 0 < user_id < 2**63
        ):
            return f"id:{user_id}", login
    raise IgnoreError("GitHub 返回的用户名或数字 ID 无效")


async def resolve_people(names: tuple[str, ...], *, best_effort: bool = False) -> dict[str, str]:
    """Dashboard requests one profile. A delivery shares a bounded concurrent batch across groups."""
    from aiohttp import ClientError

    async def person(name: str) -> tuple[str, str] | None:
        try:
            rule, login = await _lookup(session, name, personal=True)
            return rule[3:], login
        except (asyncio.TimeoutError, ClientError, IgnoreError) as exc:
            if best_effort:
                return None
            reason = str(exc) if isinstance(exc, IgnoreError) else "网络连接失败或超时"
            raise IgnoreError(f"查询 GitHub 用户失败：{reason}。") from None

    async with _client(2 if best_effort else 4) as session:
        results = await asyncio.gather(*(person(name) for name in names[:_MAX_LOOKUPS]))
    return dict(result for result in results if result)


async def resolve_senders(
    values: tuple[str, ...],
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Validate the whole batch before opening a session, including mixed ID inputs."""
    names: dict[str, str] = {}
    for value in values:
        if is_id_rule(value):
            continue
        if not is_login(value) or len(value) > 100:
            raise IgnoreError(
                "请填写 GitHub 用户名（不含 @）或 id:数字（正整数，不含前导零）。"
            )
        names.setdefault(value.lower(), value)
    if not names:
        return tuple(dict.fromkeys(values)), {}
    if len(names) > _MAX_LOOKUPS:
        raise IgnoreError(
            f"一次最多查询 {_MAX_LOOKUPS} 个不同的 GitHub 用户名，请分批添加。"
        )

    # Keep offline Registry tools independent of the HTTP client.
    from aiohttp import ClientError

    ids: dict[str, str] = {}
    logins: dict[str, str] = {}
    async with _client(4) as session:
        for key, username in names.items():
            try:
                rule, login = await _lookup(session, username)
            except asyncio.TimeoutError:
                reason = "请求超时"
            except ClientError:
                reason = "网络连接失败"
            except IgnoreError as exc:
                reason = str(exc)
            else:
                ids[key] = rule
                logins[rule] = login
                continue
            raise IgnoreError(
                f"查询 GitHub 用户 {username} 失败：{reason}。可改用 id:数字。"
            )
    rules = dict.fromkeys(ids.get(value.lower(), value) for value in values)
    return tuple(rules), logins
