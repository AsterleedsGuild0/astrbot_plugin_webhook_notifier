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
    if event.event == "release":
        if event.action == "prerelease":
            return "预发布版", "blue", "tag"
        return "正式版发布", "green", "tag"
    if event.event == "workflow_run":
        if event.action == "success":
            return "CI 恢复", "green", "check"
        return "CI 失败", "red", "closed"
    if event.event == "create":
        return f"创建{event.subject}", "green", "tag" if event.subject == "标签" else "branch"
    if event.event == "delete":
        return f"删除{event.subject}", "red", "closed"
    if event.event == "pull_request_review_thread":
        if event.action == "resolved":
            return "审查讨论已解决", "green", "check"
        return "重新打开审查讨论", "green", "reopen"
    if event.event == "discussion":
        if event.action == "closed":
            return "讨论已关闭", "purple", "check"
        if event.action == "created":
            return "新建讨论", "green", "comment"
        return "重新打开讨论", "green", "reopen"
    if event.event == "discussion_comment":
        return "讨论新评论", "blue", "comment"
    if event.event == "commit_comment":
        return "提交新评论", "blue", "code"
    if event.event == "issue_comment":
        return f"{event.subject} 新评论", "blue", "comment"
    if event.event == "pull_request_review_comment":
        return "文件评论" if event.file_comment else "代码行评论", "blue", "code"
    if event.event == "pull_request_review":
        if event.action == "approved":
            return "PR 审查", "green", "check"
        if event.action == "changes_requested":
            return "PR 审查", "red", "review"
        if event.action == "commented":
            return "PR 审查", "blue", "review"
        return f"PR 审查：{event.action}", "blue", "review"
    if event.action == "merged":
        return "PR 已合并", "purple", "merge"
    if event.action == "closed":
        if event.subject == "PR":
            return "PR 关闭未合并", "red", "closed"
        return "Issue 已关闭", "purple", "check" if event.close_reason == "completed" else "closed"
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
    owner, _, repo = event.repository.rpartition("/")
    title = event.summary
    if event.event == "release":
        title = event.subject
        detail = f"标签：{event.tag}" if event.tag != title else ""
    elif event.event == "workflow_run":
        title = event.subject
        detail = event.branch
    elif event.event == "pull_request_review":
        detail = {
            "approved": "审查通过",
            "changes_requested": "要求修改",
            "commented": "提交了审查意见",
        }.get(event.action, "")
    elif event.close_reason:
        detail = {
            "completed": "已标记为完成",
            "not_planned": "不计划处理",
            "duplicate": "重复议题",
        }.get(event.close_reason, event.close_reason)
    else:
        detail = event.excerpt
    return {
        "headline": headline,
        "tone": tone,
        "icon": icon,
        "time": timestamp.astimezone(zone).strftime("%Y-%m-%d %H:%M")
        if timestamp
        else "",
        "received": not event.emitted_at,
        "owner": owner,
        "repo": repo,
        "number": event.number,
        "title": title,
        "author": event.author,
        "avatar": event.avatar_data,
        "initial": event.author[:1].upper(),
        "detail": detail,
        "head": event.head,
        "base": event.base,
        "commits": event.commit_count if event.event == "pull_request" else None,
        "files": event.changed_files,
        "additions": event.additions,
        "deletions": event.deletions,
        "file_path": event.file_path,
        "line": event.line,
        "branch": event.branch,
        "count": event.commit_count,
        "shown": event.shown_commits,
        "remaining": (event.commit_count or 0) - event.shown_commits,
    }
