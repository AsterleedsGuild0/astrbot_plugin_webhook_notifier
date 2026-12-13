from __future__ import annotations

import pytest

from core.github import GitHubProviderAdapter, GitHubSkip
from core.providers import ProviderError
from core.renderer import render_html_default
from core.qq_delivery import _message

REPO = "https://github.com/example/project"
ISSUE = f"{REPO}/issues/43"
PR = f"{REPO}/pull/43"
COMMENT = "测试" * 100 + "不要显示"


def payload_for(kind, *, private=False, action="created", pr_comment=False):
    data = {
        "repository": {
            "full_name": "example/project",
            "html_url": REPO,
            "default_branch": "stable",
            "private": private,
        },
        "sender": {"login": "Author"},
    }
    if kind == "push":
        data.update(
            ref="refs/heads/stable",
            deleted=False,
            compare=REPO + "/compare/a...b",
            pusher={"name": "Pusher"},
            commits=[
                {"id": f"{n:07d}" + "a" * 33, "message": f"Commit {n}\nDetails"}
                for n in range(12)
            ],
        )
    elif kind != "ping":
        data["action"] = action
        item = {"number": 43, "title": "解决渲染问题", "html_url": PR}
        if kind in ("issue_comment", "issues"):
            if pr_comment:
                item["pull_request"] = {"html_url": PR}
            else:
                item["html_url"] = ISSUE
            data["issue"] = item
        else:
            data["pull_request"] = item
        if kind.endswith("comment"):
            data["comment"] = {
                "user": {"login": "Writer"},
                "body": COMMENT,
                "html_url": item["html_url"] + "#issuecomment-9",
            }
            if kind == "pull_request_review_comment":
                data["comment"].update(
                    path="src/hello.py", html_url=PR + "#discussion_r9"
                )
        if kind == "pull_request_review":
            data["review"] = {
                "user": {"login": "Reviewer"},
                "state": "changes_requested",
                "html_url": PR + "#pullrequestreview-9",
            }
    return data


def parse(kind, payload, ignore=()):
    return GitHubProviderAdapter().parse(
        headers={"x-github-event": kind, "x-github-delivery": "delivery"},
        payload=payload,
        received_at="2026-12-01T08:00:00Z",
        ignore_senders=ignore,
    )


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize(
    "kind,action,pr_comment,expected,urls",
    [
        ("ping", "", False, "已连通", [REPO]),
        (
            "push",
            "",
            False,
            "Pusher 推送到 stable · 12 条提交",
            [REPO + "/compare/a...b"],
        ),
        ("issues", "opened", False, "新建", [ISSUE]),
        ("issues", "reopened", False, "重新打开", [ISSUE]),
        ("issues", "closed", False, "已关闭", [ISSUE]),
        ("pull_request", "opened", False, "新建", [PR]),
        ("pull_request", "reopened", False, "重新打开", [PR]),
        ("pull_request", "closed", False, "已关闭（未合并）", [PR]),
        (
            "issue_comment",
            "created",
            False,
            "Writer",
            [ISSUE + "#issuecomment-9", ISSUE],
        ),
        ("issue_comment", "created", True, "Writer", [PR + "#issuecomment-9", PR]),
        (
            "pull_request_review",
            "submitted",
            False,
            "要求修改",
            [PR + "#pullrequestreview-9", PR],
        ),
        (
            "pull_request_review_comment",
            "created",
            False,
            "src/hello.py",
            [PR + "#discussion_r9", PR],
        ),
    ],
)
def test_public_and_private_notification_and_button_targets(
    kind, action, pr_comment, expected, urls, private
):
    payload = payload_for(kind, private=private, action=action, pr_comment=pr_comment)
    event = parse(kind, payload)
    text = _message(event, text=True, image=None)["content"]
    assert "example/project" in event.title and expected in text
    assert all(url in text for url in urls)
    buttons = _message(event, text=False, image=None)["keyboard"]["content"]["rows"][0][
        "buttons"
    ]
    assert [button["action"]["data"] for button in buttons] == urls
    if kind == "push":
        assert buttons[0]["render_data"]["label"] == "查看变更"
        assert "0000009：Commit 9" in text and "另有 2 条" in text
        assert "Commit 10" not in text and "Details" not in text
    elif kind != "ping":
        assert (
            event.title
            == f"example/project · {'PR' if urls[-1] == PR else 'Issue'} #43"
        )
        assert "解决渲染问题" in text
        if kind.endswith("comment"):
            assert "Writer" in text and COMMENT[:200] in text and "不要显示" not in text
            assert buttons[0]["render_data"]["label"] == "查看评论"
        elif kind == "pull_request_review":
            assert "Reviewer" in text
        else:
            assert "Author" in text


@pytest.mark.parametrize(
    "kind,action,resource,field",
    [
        ("issue_comment", "created", "comment", "created_at"),
        ("pull_request_review_comment", "created", "comment", "created_at"),
        ("pull_request_review", "submitted", "review", "submitted_at"),
        ("issues", "opened", "issue", "created_at"),
        ("issues", "closed", "issue", "closed_at"),
        ("pull_request", "opened", "pull_request", "created_at"),
        ("pull_request", "closed", "pull_request", "closed_at"),
        ("pull_request", "closed", "pull_request", "merged_at"),
    ],
)
def test_historical_delivery_shows_action_time_not_redelivery(
    kind, action, resource, field
):
    payload = payload_for(kind, action=action)
    payload[resource].update(
        updated_at="2025-12-21T00:00:00Z", created_at="2019-01-01T00:00:00Z"
    )
    if field == "merged_at":
        payload[resource].update(merged=True, closed_at="2020-01-01T00:00:00Z")
    payload[resource][field] = "2022-04-10T03:04:05Z"
    event = parse(kind, payload)
    html = render_html_default(event)
    assert event.emitted_at == "2022-04-10T03:04:05Z"
    assert "事件时间：</span>2022-04-10 11:04:05" in html
    assert "接收时间：" not in html and "2026-12-01 16:00:00" not in html


@pytest.mark.parametrize(
    "kind",
    ["ping", "push", "issue_comment", "pull_request_review", "issues", "pull_request"],
)
def test_missing_or_ambiguous_timestamp_is_labeled_as_receipt(kind):
    action = "submitted" if kind == "pull_request_review" else "created"
    if kind in ("issues", "pull_request"):
        action = "reopened"
    payload = payload_for(kind, action=action)
    if kind == "push":
        payload["head_commit"] = {"timestamp": "2021-06-02T12:00:00Z"}
    elif kind == "pull_request_review":
        payload["review"]["submitted_at"] = "not-a-date"
    elif action == "reopened":
        payload["issue" if kind == "issues" else "pull_request"].update(
            created_at="2021-06-02T12:00:00Z", updated_at="2022-01-01T00:00:00Z"
        )
    event = parse(kind, payload)
    html = render_html_default(event)
    assert not event.emitted_at and "事件时间：" not in html
    assert "接收时间：</span>2026-12-01 16:00:00" in html


def test_merge_does_not_also_announce_closed_and_push_is_independent():
    payload = payload_for("pull_request", action="closed")
    payload["pull_request"]["merged"] = True
    text = _message(parse("pull_request", payload), text=True, image=None)["content"]
    assert text.count("已合并") == 1 and "已关闭" not in text
    push = payload_for("push")
    push["commits"] = push["commits"][:10]
    assert "另有" not in _message(parse("push", push), text=True, image=None)["content"]
    push["size"] = 2000
    assert (
        "另有 1990 条"
        in _message(parse("push", push), text=True, image=None)["content"]
    )


@pytest.mark.parametrize(
    "kind,change",
    [
        ("push", {"deleted": True}),
        ("push", {"ref": "refs/heads/main"}),
        ("push", {"ref": "refs/tags/stable"}),
        ("issues", {"action": "edited"}),
        ("issue_comment", {"action": "deleted"}),
        ("pull_request", {"action": "synchronize"}),
        ("pull_request_review", {"action": "dismissed"}),
        ("pull_request_review_comment", {"action": "edited"}),
        ("release", {}),
    ],
)
def test_filtered_events(kind, change):
    with pytest.raises(GitHubSkip):
        parse(kind, payload_for(kind) | change)


def test_only_sender_login_filters_except_ping():
    comment = payload_for("issue_comment")
    assert parse("issue_comment", comment, ("writer",)).title.endswith("Issue #43")
    with pytest.raises(GitHubSkip, match="ignored_sender"):
        parse("issue_comment", comment, ("author",))
    assert "已连通" in parse("ping", payload_for("ping"), ("author",)).title


def test_comment_is_not_remote_media_or_executable_template():
    payload = payload_for("issue_comment")
    payload["comment"]["body"] = (
        '![fetch](https://example.invalid/pic) <img src="bad"> {{7*7}}'
    )
    event = parse("issue_comment", payload)
    html = render_html_default(event)
    assert "<img" not in html and "{{7*7}}" in html and "&lt;img" in html
    markdown = _message(event, text=False, image=None)["markdown"]["content"]
    assert "![" not in markdown and "<img" not in markdown
    payload["comment"]["html_url"] = "https://github.com@example.invalid/"
    with pytest.raises(ProviderError):
        parse("issue_comment", payload)
