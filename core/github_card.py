"""GitHub 仓库通知的内置卡片；不解析降级文本，也不向模板传递原始载荷。"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .display import default_display_context, parse_aware_timestamp
from .github import GitHubEvent
from .github_comment import comment_text, release_excerpt
from .markdown import parse_markdown_blocks
from .models import DisplayContext


@lru_cache(maxsize=1)
def github_card_template() -> str:
    path = Path(__file__).resolve().parents[1] / "templates" / "github_card.html"
    return path.read_text(encoding="utf-8")


_REVIEW_HEADLINES = {
    "approved": "PR 审查通过",
    "changes_requested": "PR 要求修改",
    "commented": "PR 审查意见",
}


def _onebot_headline(event: GitHubEvent, headline: str) -> str:
    if event.event == "workflow_run" and event.action == "timed_out":
        return "CI 超时"
    if event.event == "pull_request_review":
        return _REVIEW_HEADLINES.get(event.action, headline)
    return headline


def _short_name(value: str) -> str:
    name = " ".join(value.split())
    return name if len(name) <= 48 else name[:47] + "…"


def github_onebot_caption(event: GitHubEvent) -> str:
    """OneBot 消息首行；链接和真正的群提及由投递层单独构造。"""
    if event.is_probe:
        return "测试通知 · GitHub 议题示例"
    headline = _onebot_headline(event, _headline(event)[0])
    if event.event == "workflow_run":
        return f"{_short_name(event.subject)} {headline.removeprefix('CI ')}"
    if event.event == "push":
        return f"{_short_name(event.branch)} 推送了 {event.commit_count} 条提交"
    if event.event == "release":
        return f"{headline} {_short_name(event.tag)}"
    if event.event in ("create", "delete"):
        return f"{headline} {_short_name(event.summary)}"
    if event.event == "commit_comment":
        return f"提交 {event.summary} 有新评论"
    if not event.number:
        return headline
    target = f"{event.subject} #{event.number}"
    if event.event in ("issue_comment", "discussion_comment"):
        return f"{target} 有新评论"
    if event.event == "pull_request_review_comment":
        return f"{target} 有新文件评论" if event.file_comment else f"{target} 有新代码评论"
    if event.event == "pull_request_review_thread":
        return f"{target} {headline}"
    if event.event == "pull_request_review" and event.action not in _REVIEW_HEADLINES:
        return f"{target} 有新审查"
    if event.action in ("opened", "created"):
        return f"新建 {target}"
    if event.action == "reopened":
        return f"{target} 已重新打开"
    return f"{target} {headline.removeprefix(event.subject).lstrip()}"


def _comment_parts(event: GitHubEvent) -> list[tuple[str, bool]]:
    """只展示当前评论的短文本；不把 Markdown、图片或提及解释为消息组件。"""
    body = re.sub(r"<!--.*?(?:-->|\Z)", "", event.comment_body[:4096], flags=re.S)
    text = " ".join(comment_text(body, plain=True, truncate=False).split())
    if len(text) > 240:
        text = text[:239].rstrip() + "…"
    parts = []
    start = 0
    for match in re.finditer(r"(?<![a-z0-9_@/\\])@([a-z0-9_-]+)", text, re.I | re.ASCII):
        if match[1].lower() in event.mention_logins:
            parts.append((text[start:match.start()], False))
            parts.append((match[0], True))
            start = match.end()
    if start < len(text):
        parts.append((text[start:], False))
    return parts


def _release_notes(event: GitHubEvent) -> list[tuple[bool, list[tuple[str, bool]]]]:
    """Bound the data sent to T2I; the browser also clamps wrapped lines."""
    titles = {event.subject.casefold(), event.tag.casefold(), event.tag.removeprefix("v").casefold()}
    rows = []
    remaining = 480
    for block in parse_markdown_blocks(release_excerpt(event.release_body)):
        if block.kind == "code":
            continue
        for index, item in enumerate(block.items or (block.text,)):
            line = " ".join(item.split())
            heading = block.kind == "heading" or bool(re.fullmatch(r"(\*\*|__).+\1", line))
            line = re.sub(r"`[^`]+`|(\*\*|__)(.+?)\1", lambda m: m[2] or m[0], line)
            if not line or re.fullmatch(r"[-*_]+|(?:full changelog|完整更新日志)[:：]?", line, re.I):
                continue
            if not block.items:
                title = re.sub(r"\s*(?:[-–—]\s*)?\(?\d{4}-\d{2}-\d{2}\)?$", "", line)
                if title.strip(" `[]").casefold() in titles or line == "更新内容":
                    continue
            if len(rows) == 6 or not remaining:
                rows[-1][1].append(("…", False))
                return rows
            if block.items:
                prefix = f"{block.start + index}. " if block.kind == "ordered_list" else "• "
                line = prefix + line
            clipped = len(line) > remaining
            if clipped:
                line = line[:remaining].rstrip() + "…"
            parts = [(part, i % 2 == 1) for i, part in enumerate(re.split(r"`([^`]+)`", line)) if part]
            rows.append((heading, parts))
            if clipped:
                return rows
            remaining -= len(line)
    return rows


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
    if event.onebot:
        headline = _onebot_headline(event, headline)
        if event.event == "pull_request_review":
            detail = ""
        elif event.event == "release" and detail:
            detail = event.tag
    notes = _release_notes(event) if event.onebot and event.release_body else []
    section = ""
    if len(notes) > 1 and notes[0][0]:
        first = notes[0][1]
        if len(first) == 1 and not first[0][1] and len(first[0][0]) <= 24:
            section = first[0][0]
            notes.pop(0)
    return {
        "onebot": event.onebot,
        "comment": _comment_parts(event) if event.onebot and event.comment_body else (),
        "release_heading": section,
        "release_notes": notes,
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
