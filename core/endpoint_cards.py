"""Private endpoint queries. Only presentation fields cross the T2I boundary."""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from astrbot.api import logger

from .display import DisplayContext, format_timestamp
from .endpoint_sessions import Session, SessionDirectory
from .github_avatar import qq_avatar
from .github_ignore import ignore_text
from .models import EndpointRecord, EndpointStatus
from .omp_layout import _lines as estimate_lines
from .registry import EndpointRegistry
from .renderer import render_html_template

_STATES = {"active": "已启用", "pending": "待验证", "paused": "已暂停"}
_DELIVERY = {
    "processing": "处理中",
    "queued": "排队中",
    "accepted": "平台已受理",
    "submitted": "已交给 AstrBot，暂无平台回执",
    "failed": "投递失败",
    "skipped": "已跳过",
    "uncertain": "结果未确认",
}
_TYPES = {
    "completed": "完成",
    "failed": "失败",
    "action_required": "待处理",
    "aborted": "中止",
    "unknown": "未知",
}
_PROVIDERS = {
    "omp": "OMP",
    "opencode": "OpenCode",
    "github": "GitHub",
    "markdown": "Markdown",
}


def _state(record: EndpointRecord) -> str:
    if record.status == EndpointStatus.PENDING_VERIFICATION.value:
        return "pending"
    return "paused" if record.paused else "active"


def _label(value: str) -> str:
    # Session aliases may themselves contain an account number or a pasted route.
    value = " ".join(value.split())
    if re.search(r":(?:Group|Friend)Message:|(?:https?://|\bu/|whn_)", value, re.I):
        return ""
    return re.sub(r"[0-9]{5,}", lambda m: "…" + m[0][-4:], value)[:48]


def _target(session: Session, alias: str) -> tuple[str, str]:
    profile = session.public()
    kind = {"group": "群聊", "private": "私聊"}.get(profile["kind"], "会话")
    name = _label(profile["name"])
    alias = _label(alias) if alias != "default" else ""
    identifier = session.group_number or profile["id"]
    if identifier.isascii() and identifier.isdigit() and len(identifier) > 4:
        marker = "尾号 " + identifier[-4:] + " · #" + session.key[:4]
    else:
        marker = "#" + session.key[:6]
    label = name or alias
    if label:
        if alias and alias != label:
            label += f"（{alias}）"
        if not name:
            label += f" · {marker}"
        elif session.group_number:
            label += (
                f" · 尾号 {identifier[-4:]}" if len(identifier) > 4 else f" · {marker}"
            )
    return f"{kind} · {label or marker}", (name or alias or kind)[0]


def _settings(record: EndpointRecord, defaults: dict) -> list[tuple[str, str]]:
    fields = []
    if record.provider == "omp":
        fields.append(("卡片主题", "深色" if record.theme == "dark" else "浅色"))
    if record.provider in ("omp", "opencode"):
        policy = defaults | record.policy
        focused = policy["notification_mode"] == "focused"
        seconds = policy["min_completion_duration_seconds"]
        duration = f"成功完成至少 {seconds} 秒" if seconds else "不限时长"
        fields.append(("降噪", ("聚焦" if focused else "全部会话") + " · " + duration))
        if record.provider == "omp":
            fields.append(("通知类型", "、".join(_TYPES[t] for t in policy["types"])))
    elif record.provider == "github":
        fields.append(("忽略名单", ignore_text(record)))
    return fields


async def query_pages(
    registry: EndpointRegistry,
    directory: SessionDirectory,
    records: list[EndpointRecord],
    *,
    bot: str,
    command: str,
    detail: bool,
    defaults: dict,
    display: DisplayContext,
    sanitize: Callable[[str], str],
    images: bool,
) -> list[dict]:
    header = {
        "title": "入口详情" if detail else f"我的入口 · {len(records)}",
        "bot": sanitize(_label(bot)) or "当前会话",
        "summary": "",
        "hint": "",
    }
    # Snapshot delivery and pending state before waiting for optional profile data.
    rows, pending = [], {}
    for record in records:
        state = _state(record)
        slot = registry.deliveries.get(record.path)
        latest = slot.latest if slot else None
        fields = []
        if detail:
            fields.append(("创建时间", format_timestamp(record.created_at, display)))
            fields.extend(_settings(record, defaults))
            result = "暂无投递记录"
            if latest:
                result = f"{_DELIVERY[latest.state]} · {format_timestamp(latest.at, display)}"
                if reason := latest.reason_text():
                    result += "\n" + reason
            fields.append(("最近投递", result))
        if state == "pending" and record.pending_request_id:
            request = registry.get_pending_descriptor(bot, record.pending_request_id)
            if request and request["target_group_id"]:
                # A prebound group has not approved this request. Never query its profile.
                pending[record.name] = Session(
                    f"{bot}:GroupMessage:{request['target_group_id']}", ""
                )
        rows.append(
            {
                "name": sanitize(record.name),
                "provider": _PROVIDERS.get(record.provider)
                or sanitize(record.provider),
                "state": state,
                "status": _STATES[state],
                "failed": bool(latest and latest.state == "failed"),
                "fields": [(k, sanitize(v)) for k, v in fields],
                "avatar": "",
                "initial": "群",
            }
        )

    if not detail:
        counts = Counter(row["state"] for row in rows)
        header["summary"] = "    ".join(
            f"{label} {counts[key]}" for key, label in _STATES.items()
        )
        header["hint"] = sanitize(
            f"{command} info <名称>"
            if rows
            else f"还没有入口，试试 {command} private markdown work"
        )

    targets = {
        t.umo
        for record in records
        for t in record.targets
        if t.umo.startswith(bot + ":")
    }
    try:
        profiles = await directory.recipients(targets) if targets else {}
    except Exception as exc:
        logger.warning(f"[WebhookNotifier] 会话资料不可用: {type(exc).__name__}")
        profiles = {}
    avatars = {}
    for record, row in zip(records, rows, strict=True):
        labels = []
        for target in record.targets:
            session = profiles.get(target.umo) or Session(target.umo, "")
            label, initial = _target(session, target.name)
            if not labels:
                row["initial"] = initial
                if images and session.avatar:
                    avatars.setdefault(session.avatar, []).append(row)
            labels.append(sanitize(label))
        if record.name in pending:
            labels.append(_target(pending[record.name], "")[0])
        row["targets"] = "\n".join(labels) or "群聊 · 验证后绑定"

    # One fetch per distinct Dashboard avatar, bounded independently of list size.
    if avatars:
        limit = asyncio.Semaphore(4)

        async def fill(url):
            async with limit:
                data = await qq_avatar(url)
                for row in avatars[url]:
                    row["avatar"] = data

        try:
            await asyncio.wait_for(asyncio.gather(*(fill(url) for url in avatars)), 2.5)
        except asyncio.TimeoutError:
            pass

    pages = [[]]
    height = 0
    for row in rows:
        # ~520 CSS pixels between avatar and provider; one line each at 28/21px.
        cost = 1 + estimate_lines(row["name"], 18) + estimate_lines(row["targets"], 24)
        if pages[-1] and height + cost > 20:
            pages.append([])
            height = 0
        pages[-1].append(row)
        height += cost
    return [
        dict(header, rows=page, page=f"{i} / {len(pages)}")
        for i, page in enumerate(pages, 1)
    ]


def page_text(page: dict) -> str:
    lines = [f"{page['title']} · Bot {page['bot']} · {page['page']}", page["summary"]]
    for row in page["rows"]:
        failure = " · 投递失败" if row["failed"] and not row["fields"] else ""
        lines.extend(
            (
                f"{row['name']} · {row['provider']} · {row['status']}{failure}",
                row["targets"],
            )
        )
        lines.extend(f"{key}：{value}" for key, value in row["fields"])
    lines.append(page["hint"])
    return "\n".join(filter(None, lines))


@lru_cache(maxsize=1)
def _template() -> str:
    return (
        Path(__file__).resolve().parents[1] / "templates/endpoint_card.html"
    ).read_text(encoding="utf-8")


def page_html(page: dict) -> str:
    return render_html_template(_template(), page)
