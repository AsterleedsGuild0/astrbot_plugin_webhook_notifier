"""GitHub repository Webhooks: decode signed bytes, keep only notification fields."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, quote

from .display import parse_aware_timestamp
from .github_comment import added_mentions
from .models import NormalizedEvent
from .providers import ProviderAdapter, ProviderError

FORM_TYPE = "application/x-www-form-urlencoded"
_ACTIONS = {
    "issues": {"opened", "closed", "reopened"},
    "pull_request": {"opened", "closed", "reopened"},
    "issue_comment": {"created"},
    "pull_request_review": {"submitted"},
    "pull_request_review_comment": {"created"},
    "release": {"published"},
    "workflow_run": {"completed"},
    "discussion": {"created", "closed", "reopened"},
    "discussion_comment": {"created"},
    "pull_request_review_thread": {"resolved", "unresolved"},
    "commit_comment": {"created"},
}


@dataclass(kw_only=True)
class GitHubEvent(NormalizedEvent):
    """卡片需要的结构化事实，避免从降级文案反解仓库、动作或作者。"""

    repository: str
    action: str = ""
    subject: str = ""
    number: int | None = None
    author: str = ""
    avatar_url: str = ""
    avatar_data: str = ""
    comment_body: str = ""
    mention_logins: tuple[str, ...] = ()
    mention_key: str = ""
    file_path: str = ""
    file_comment: bool = False
    line: str = ""
    excerpt: str = ""
    close_reason: str = ""
    head: str = ""
    base: str = ""
    changed_files: int | None = None
    additions: int | None = None
    deletions: int | None = None
    branch: str = ""
    tag: str = ""
    release_body: str = ""
    workflow_key: bytes | None = None
    commit_count: int | None = None
    shown_commits: int = 0
    onebot: bool = False
    is_probe: bool = False


class GitHubSkip(Exception):
    """An authenticated delivery that does not need a notification."""


def decode_github(body: bytes, media_type: str) -> dict[str, Any]:
    try:
        text = body.decode("utf-8")
        if media_type == FORM_TYPE:
            fields = parse_qs(
                text, keep_blank_values=True, strict_parsing=True, errors="strict"
            )
            if len(fields.get("payload", ())) != 1:
                raise ValueError
            text = fields["payload"][0]
        payload = json.loads(text)
        if not isinstance(payload, dict):
            raise ValueError
        return payload
    except (ValueError, RecursionError) as exc:
        raise ProviderError("invalid_payload", "GitHub 请求体格式错误") from exc


def _object(parent: dict, key: str) -> dict:
    value = parent.get(key)
    if not isinstance(value, dict):
        raise ProviderError("invalid_payload", f"缺少 GitHub 对象 {key}")
    return value


def _text(parent: dict, key: str) -> str:
    value = parent.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProviderError("invalid_payload", f"缺少 GitHub 字段 {key}")
    return value


def _link(label: str, url: str) -> dict[str, str]:
    if not isinstance(url, str) or not re.fullmatch(
        r"https://github\.com/[^\s\\<>]+", url
    ):
        raise ProviderError("invalid_payload", "GitHub 链接无效")
    return {"label": label, "url": url}


def _event_time(item: dict, key: str) -> str:
    value = item.get(key)
    return value if parse_aware_timestamp(value) is not None else ""


def _field(label: str, value: str) -> dict[str, str]:
    return {"label": label, "value": value}


def _optional_text(item: dict, key: str) -> str:
    value = item.get(key)
    return value.strip() if isinstance(value, str) else ""


def _count(item: dict, key: str) -> int | None:
    value = item.get(key)
    return value if type(value) is int and value >= 0 else None


def _location(comment: dict) -> str:
    for prefix in ("", "original_"):
        end = _count(comment, prefix + "line")
        if end:
            start = _count(comment, prefix + "start_line")
            return f"{start}–{end}" if start and start < end else str(end)
    return ""


def _ref(item: dict, key: str) -> str:
    branch = item.get(key)
    return _optional_text(branch, "ref") if isinstance(branch, dict) else ""


def _push(event: GitHubEvent, payload: dict, repository: dict, sender: str) -> None:
    branch = _text(repository, "default_branch")
    if payload.get("deleted") or payload.get("ref") != f"refs/heads/{branch}":
        raise GitHubSkip("branch_filtered")
    commits = payload.get("commits")
    if not isinstance(commits, list):
        raise ProviderError("invalid_payload", "GitHub commits 必须是数组")
    count = payload.get("size", len(commits))
    if type(count) is not int or count < len(commits):
        raise ProviderError("invalid_payload", "GitHub 提交数量无效")
    pusher = (
        _text(_object(payload, "pusher"), "name") if "pusher" in payload else sender
    )
    event.author = pusher
    event.branch = branch
    event.commit_count = count
    event.title += " · 推送"
    event.summary = f"{pusher} 推送到 {branch} · {count} 条提交"
    event.links = [_link("查看变更", _text(payload, "compare"))]
    for commit in commits[:10]:
        if not isinstance(commit, dict):
            raise ProviderError("invalid_payload", "GitHub 提交格式错误")
        sha = _text(commit, "id")[:7]
        message = commit.get("message")
        if not isinstance(message, str):
            raise ProviderError("invalid_payload", "GitHub 提交信息无效")
        message = message.partition("\n")[0].rstrip("\r") or "（无提交信息）"
        event.fields.append(_field(sha, message))
    event.shown_commits = len(event.fields)
    if count > event.shown_commits:
        event.fields.append(
            _field("其余提交", f"另有 {count - event.shown_commits} 条")
        )
    if not count:
        event.fields.append(_field("分支", branch))


def _author(event: GitHubEvent, user: dict) -> None:
    event.author = _text(user, "login")
    event.avatar_url = _optional_text(user, "avatar_url")


def _release(event: GitHubEvent, release: dict) -> None:
    if release.get("draft"):
        raise GitHubSkip("action_filtered")
    event.tag = _text(release, "tag_name")
    event.subject = _optional_text(release, "name") or event.tag
    event.release_body = _optional_text(release, "body")[:4096]
    event.action = "prerelease" if release.get("prerelease") else "release"
    event.title += " · 预发布版" if event.action == "prerelease" else " · 正式版发布"
    event.summary = event.subject
    if event.tag != event.subject:
        event.summary += f" · {event.tag}"
    _author(event, _object(release, "author"))
    event.fields = [_field("发布人", event.author)]
    event.emitted_at = _event_time(release, "published_at")
    event.links = [_link("查看发布", _text(release, "html_url"))]


def _workflow(event: GitHubEvent, payload: dict) -> None:
    run = _object(payload, "workflow_run")
    conclusion = run.get("conclusion")
    if conclusion not in ("failure", "timed_out", "success"):
        raise GitHubSkip("conclusion_filtered")
    workflow_id = run.get("workflow_id")
    if type(workflow_id) is not int or workflow_id <= 0:
        raise ProviderError("invalid_payload", "GitHub 工作流编号无效")
    branch = _text(run, "head_branch") if run.get("head_branch") is not None else ""
    source = event.repository
    if run.get("head_repository") is not None:
        source = _text(_object(run, "head_repository"), "full_name")
    # 失败状态不保留私仓名、分支或整份事件。分支名区分大小写。
    identity = (event.repository.casefold(), workflow_id, source.casefold(), branch)
    event.workflow_key = sha256(json.dumps(identity).encode()).digest()
    event.subject = _optional_text(run, "name") or _text(_object(payload, "workflow"), "name")
    event.branch = branch or "无来源分支"
    if source.casefold() != event.repository.casefold():
        event.branch = f"{source}:{event.branch}"
    event.action = conclusion
    event.status = "success" if conclusion == "success" else "failed"
    event.title += " · CI 恢复" if conclusion == "success" else " · CI 失败"
    event.summary = f"{event.subject} · {event.branch}"
    event.links = [_link("查看运行", _text(run, "html_url"))]


def _ref_change(event: GitHubEvent, payload: dict, repo: dict) -> None:
    kind = payload.get("ref_type")
    if kind not in ("branch", "tag"):
        raise GitHubSkip("ref_filtered")
    event.subject = "分支" if kind == "branch" else "标签"
    event.summary = _text(payload, "ref")
    event.fields = [_field("操作者", event.author)]
    url = _text(repo, "html_url")
    if event.event == "create":
        event.title += f" · 创建{event.subject}"
        namespace = "heads" if kind == "branch" else "tags"
        target = f"{url}/tree/refs/{namespace}/{quote(event.summary, safe='/')}"
        event.links = [_link(f"查看{event.subject}", target)]
    else:
        event.title += f" · 删除{event.subject}"
        event.links = [_link("查看仓库", url)]


def _mentions(event: GitHubEvent, payload: dict, source: dict) -> None:
    # Never create an extra notification for an edit or reuse a parent/thread body.
    event.mention_logins = added_mentions(source.get("body"), payload["action"], payload.get("changes"))
    if event.mention_logins:
        source_id = source.get("id")
        identity = str(source_id) if type(source_id) is int and source_id > 0 else source["html_url"]
        event.mention_key = f"{event.event}:{identity}"


def _comment(event: GitHubEvent, comment: dict) -> None:
    event.emitted_at = _event_time(comment, "created_at")
    _author(event, _object(comment, "user"))
    event.comment_body = _text(comment, "body")
    event.fields = [_field("评论人", event.author)]
    if event.event == "pull_request_review_comment":
        event.file_path = _text(comment, "path")
        event.file_comment = comment.get("subject_type") == "file"
        if not event.file_comment:
            event.line = _location(comment)
        event.fields.append(_field("文件", event.file_path))
    event.links.insert(0, _link("查看评论", _text(comment, "html_url")))


def _thread(event: GitHubEvent, payload: dict, action: str, sender: str) -> None:
    event.action = action
    event.author = sender
    verb = "已解决审查讨论" if action == "resolved" else "重新打开审查讨论"
    event.fields = [_field("动作", verb), _field("操作者", sender)]
    # thread.node_id 是 GraphQL ID；网页锚点来自讨论里的审查评论。
    thread = payload.get("thread")
    comments = thread.get("comments") if isinstance(thread, dict) else None
    if not isinstance(comments, list):
        return
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        if not event.file_path:
            event.file_path = _optional_text(comment, "path")
            if event.file_path:
                if comment.get("subject_type") != "file":
                    event.line = _location(comment)
                suffix = f":{event.line}" if event.line else ""
                event.fields.append(_field("文件", event.file_path + suffix))
        url = comment.get("html_url")
        if isinstance(url, str) and re.fullmatch(
            re.escape(event.links[0]["url"]) + r"#discussion_r\d+", url
        ):
            event.links.insert(0, _link("查看讨论", url))
            break


class GitHubProviderAdapter(ProviderAdapter):
    provider = "github"

    def parse(
        self,
        *,
        headers: dict[str, str],
        payload: dict[str, Any],
        received_at: str,
        ignore_senders: Sequence[str] = (),
    ) -> GitHubEvent:
        kind = headers.get("x-github-event", "")
        delivery = headers.get("x-github-delivery", "").strip()
        if not kind or not delivery:
            raise ProviderError("invalid_headers", "缺少 GitHub 事件名或投递 ID")
        action = payload.get("action")
        if kind not in ("ping", "push", "create", "delete"):
            if kind not in _ACTIONS:
                raise GitHubSkip("unsupported_event")
            if not isinstance(action, str) or action not in _ACTIONS[kind]:
                raise GitHubSkip("action_filtered")
        sender = ""
        if kind != "ping":
            actor = _object(payload, "sender")
            sender = _text(actor, "login")
            sender_id = actor.get("id")
            # 登录名不含冒号，纯数字登录名也不能匹配 ID 规则。
            if ignore_senders and (
                (":" not in sender and sender.lower() in ignore_senders)
                or (type(sender_id) is int and f"id:{sender_id}" in ignore_senders)
            ):
                raise GitHubSkip("ignored_sender")
        repo = _object(payload, "repository")
        name = _text(repo, "full_name")
        event = GitHubEvent(
            repository=name,
            provider=self.provider,
            event=kind,
            id=delivery,
            received_at=received_at,
            title=name,
            status="info",
            source={"name": "GitHub"},
            actor={"name": sender},
        )
        if kind == "ping":
            event.title += " · 已连通"
            event.status = "success"
            event.fields = [_field("Webhook", "签名验证通过")]
            event.links = [
                _link("查看仓库", repo.get("html_url") or f"https://github.com/{name}")
            ]
            return event
        if kind == "push":
            _push(event, payload, repo, sender)
            if event.author.casefold() == sender.casefold():
                event.avatar_url = _optional_text(actor, "avatar_url")
            return event

        if kind == "release":
            _release(event, _object(payload, "release"))
            return event
        if kind == "workflow_run":
            _workflow(event, payload)
            _author(event, actor)
            return event
        if kind in ("create", "delete"):
            _author(event, actor)
            _ref_change(event, payload, repo)
            return event
        if kind == "commit_comment":
            comment = _object(payload, "comment")
            sha = _text(comment, "commit_id")
            if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
                raise ProviderError("invalid_payload", "GitHub 提交编号无效")
            event.title += " · 提交评论"
            event.summary = sha[:7]
            event.links = [_link("查看提交", f"{_text(repo, 'html_url')}/commit/{sha}")]
            _comment(event, comment)
            _mentions(event, payload, comment)
            return event

        if kind in ("discussion", "discussion_comment"):
            item = _object(payload, "discussion")
            event.subject = "讨论"
        elif kind in ("issues", "issue_comment"):
            item = _object(payload, "issue")
            event.subject = "PR" if "pull_request" in item else "Issue"
        else:
            item = _object(payload, "pull_request")
            event.subject = "PR"
        number = item.get("number", payload.get("number"))
        if type(number) is not int or number <= 0:
            raise ProviderError("invalid_payload", "GitHub 编号无效")
        event.number = number
        event.title += f" · {event.subject} #{number}"
        event.summary = _text(item, "title")
        label = {"PR": "查看 PR", "Issue": "查看议题", "讨论": "查看讨论"}[event.subject]
        event.links = [_link(label, _text(item, "html_url"))]
        if kind == "pull_request_review_thread":
            _thread(event, payload, action, sender)
        elif kind in ("issues", "pull_request", "discussion"):
            event.author = sender
            event.action = action
            verb = {
                "opened": "新建", "created": "新建",
                "closed": "已关闭", "reopened": "重新打开",
            }[action]
            if kind in ("issues", "pull_request") and action in ("opened", "edited"):
                _mentions(event, payload, item)
            if action in ("opened", "created"):
                event.emitted_at = _event_time(item, "created_at")
                if kind == "pull_request":
                    event.commit_count = _count(item, "commits")
                    event.changed_files = _count(item, "changed_files")
                    event.additions = _count(item, "additions")
                    event.deletions = _count(item, "deletions")
                elif kind == "issues":
                    body = _optional_text(item, "body")
                    body = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)
                    event.excerpt = " ".join(body.split())[:160]
            elif action == "closed":
                event.emitted_at = _event_time(item, "closed_at")
                if kind == "issues":
                    event.close_reason = _optional_text(item, "state_reason")
                elif kind == "pull_request":
                    merged = item.get("merged") is True
                    verb = "已合并" if merged else "已关闭（未合并）"
                    if merged:
                        event.action = "merged"
                        event.head = _ref(item, "head")
                        event.base = _ref(item, "base")
                        merger = item.get("merged_by")
                        if isinstance(merger, dict) and _optional_text(merger, "login"):
                            actor = merger
                            event.author = _optional_text(actor, "login")
                        event.emitted_at = (
                            _event_time(item, "merged_at") or event.emitted_at
                        )
            event.fields = [_field("动作", verb), _field("操作者", sender)]
        elif kind == "pull_request_review":
            review = _object(payload, "review")
            event.emitted_at = _event_time(review, "submitted_at")
            state = _text(review, "state").lower()
            event.action = state
            actor = _object(review, "user")
            event.author = _text(actor, "login")
            body = review.get("body")
            if isinstance(body, str) and body.strip():
                event.comment_body = body
            verdict = {
                "approved": "通过",
                "changes_requested": "要求修改",
                "commented": "评论",
            }
            event.fields = [
                _field("审查结论", verdict.get(state, state)),
                _field("审查人", event.author),
            ]
            event.links.insert(0, _link("查看审查", _text(review, "html_url")))
            _mentions(event, payload, review)
        else:
            comment = _object(payload, "comment")
            _comment(event, comment)
            _mentions(event, payload, comment)
            return event
        event.avatar_url = _optional_text(actor, "avatar_url")
        return event
