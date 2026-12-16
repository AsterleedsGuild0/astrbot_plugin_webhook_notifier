"""GitHub 仓库通知的内置卡片；不解析降级文本，也不向模板传递原始载荷。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from .display import default_display_context, parse_aware_timestamp
from .github import GitHubEvent
from .models import DisplayContext


@lru_cache(maxsize=1)
def github_card_template() -> str:
    path = Path(__file__).resolve().parents[1] / "templates" / "github_card.html"
    return path.read_text(encoding="utf-8")


def _headline(event: GitHubEvent) -> tuple[str, str, str]:
    """动作文字、语义色和本地图标。未知审查结论只展示原值，不推断通过。"""
    if event.event == "ping":
        return "Webhook 已连通", "green", "check"
    if event.event == "push":
        return "分支推送", "blue", "push"
    if event.event == "issue_comment":
        return f"{event.subject} 新评论", "blue", "comment"
    if event.event == "pull_request_review_comment":
        return "PR 代码评论", "blue", "code"
    if event.event == "pull_request_review":
        if event.action == "approved":
            return "PR 审查通过", "green", "check"
        if event.action == "changes_requested":
            return "PR 要求修改", "orange", "review"
        if event.action == "commented":
            return "PR 审查评论", "blue", "comment"
        return f"PR 审查：{event.action}", "blue", "review"
    if event.action == "merged":
        return "PR 已合并", "purple", "merge"
    if event.action == "closed":
        if event.subject == "PR":
            return "PR 关闭未合并", "red", "closed"
        return "Issue 已关闭", "purple", "check"
    if event.action == "reopened":
        return f"重新打开 {event.subject}", "green", "reopen"
    return (
        f"新建 {event.subject}",
        "green",
        "issue" if event.subject == "Issue" else "pr",
    )


def github_card_view(
    event: GitHubEvent, context: DisplayContext | None
) -> dict[str, Any]:
    headline, tone, icon = _headline(event)
    timestamp = parse_aware_timestamp(event.emitted_at or event.received_at)
    zone = (context or default_display_context()).timezone
    return {
        "headline": headline,
        "tone": tone,
        "icon": icon,
        "time": timestamp.astimezone(zone).strftime("%Y-%m-%d %H:%M")
        if timestamp
        else "",
        "received": not event.emitted_at,
        "repository": event.repository,
        "number": event.number,
        "title": event.summary,
        "author": event.author,
        "is_comment": bool(event.comment_body),
        "file_path": event.file_path,
        "branch": event.branch,
        "count": event.commit_count,
        "shown": event.shown_commits,
        "remaining": event.commit_count - event.shown_commits,
    }
