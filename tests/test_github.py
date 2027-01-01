from __future__ import annotations

import re
from html import unescape

import pytest

from core.github import GitHubProviderAdapter, GitHubSkip
from core.providers import ProviderError
from core.display import create_display_context
from core.github_card import github_card_template, github_onebot_caption
from core.renderer import render_html_data, render_html_default, render_html_template
from core.qq_delivery import _message

REPO = "https://github.com/example/project"
ISSUE = f"{REPO}/issues/43"
PR = f"{REPO}/pull/43"
COMMENT = "测试" * 100 + "保留结尾"
DISCUSSION = REPO + "/discussions/43"
SHA = "6113728f27ae82c7b1a177c8d03f9e96e0adf246"
COMMIT = REPO + "/commit/" + SHA
RUN = REPO + "/actions/runs/123"
RELEASE = REPO + "/releases/tag/v1"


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
    # 精简自 https://github.com/octokit/webhooks/tree/main/payload-examples/api.github.com
    if kind in ("create", "delete"):
        data.update(ref_type="branch", ref="topic/a#1")
    elif kind == "release":
        data.update(action=action, release={
            "name": "第一版", "tag_name": "v1", "draft": False, "prerelease": False,
            "author": {"login": "Publisher"}, "html_url": RELEASE,
            "published_at": "2026-12-01T07:00:00Z",
        })
    elif kind == "workflow_run":
        data.update(action=action, workflow={"name": "Build"}, workflow_run={
            "workflow_id": 42, "name": "Build", "head_branch": "main",
            "head_repository": {"full_name": "example/project"},
            "conclusion": "failure", "html_url": RUN,
        })
    elif kind == "push":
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
        if kind in ("discussion", "discussion_comment"):
            item["html_url"] = DISCUSSION
            data["discussion"] = item
        elif kind == "commit_comment":
            item["html_url"] = COMMIT
        elif kind in ("issue_comment", "issues"):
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
            if kind == "commit_comment":
                data["comment"].update(commit_id=SHA, html_url=COMMIT + "#commitcomment-9")
            elif kind == "discussion_comment":
                data["comment"]["html_url"] = DISCUSSION + "#discussioncomment-9"
            elif kind == "pull_request_review_comment":
                data["comment"].update(
                    path="src/hello.py", html_url=PR + "#discussion_r9"
                )
        if kind == "pull_request_review_thread":
            data["thread"] = {"node_id": "PRRT_9", "comments": [
                {"html_url": PR + "#discussion_r9", "path": "src/app.py", "line": 17}
            ]}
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
            assert "Writer" in text and COMMENT in text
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
    assert "<time>2022-04-10 11:04</time>" in html
    assert "接收时间" not in html and "2026-12-01" not in html
    utc = render_html_default(event, create_display_context("UTC"))
    assert "<time>2022-04-10 03:04</time>" in utc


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
    assert not event.emitted_at and "事件时间" not in html
    assert "<time>接收时间 2026-12-01 16:00</time>" in html


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize(
    "kind,action,headline,tone,actor",
    [
        ("ping", "", "Webhook 已连通", "green", None),
        ("push", "", "分支推送", "blue", "Pusher"),
        ("issues", "opened", "新建 Issue", "green", "Author"),
        ("issues", "reopened", "重新打开 Issue", "green", "Author"),
        ("issues", "closed", "Issue 已关闭", "purple", "Author"),
        ("pull_request", "opened", "新建 PR", "green", "Author"),
        ("pull_request", "reopened", "重新打开 PR", "green", "Author"),
        ("pull_request", "closed", "PR 关闭未合并", "red", "Author"),
        ("pull_request", "merged", "PR 已合并", "purple", "Author"),
        ("issue_comment", "created", "Issue 新评论", "blue", "Writer"),
        ("issue_comment", "pr", "PR 新评论", "blue", "Writer"),
        ("pull_request_review_comment", "created", "代码行评论", "blue", "Writer"),
        ("pull_request_review", "approved", "PR 审查", "green", "Reviewer"),
        ("pull_request_review", "changes_requested", "PR 审查", "red", "Reviewer"),
        ("pull_request_review", "commented", "PR 审查", "blue", "Reviewer"),
    ],
)
def test_github_card_leads_with_specific_action(
    kind, action, headline, tone, actor, theme
):
    if kind == "pull_request_review":
        payload = payload_for(kind, action="submitted")
        payload["review"]["state"] = action
    elif action == "merged":
        payload = payload_for(kind, action="closed")
        payload["pull_request"]["merged"] = True
    elif action == "pr":
        payload = payload_for(kind, pr_comment=True)
    else:
        payload = payload_for(kind, action=action)
    event = parse(kind, payload)
    data = render_html_data(event, theme=theme)["event"]
    html = render_html_template(github_card_template(), data)
    assert f'data-tone="{tone}"' in html
    text = " ".join(re.sub(r"<[^>]+>", " ", html.split("<body>")[1]).split())
    assert text.startswith(f"example / project {headline}")
    assert text.endswith("GitHub") and "样式预览" not in text
    assert html.count("<time>") == 1 and "GitHub" in text
    assert not any(s in text for s in ("详细信息", "生成时间", "info", "查看"))
    assert not re.search(r"<(?:table|img|script|button|a)\b", html)
    if actor:
        assert f"<strong>{actor}</strong>" in html
    if kind == "ping":
        assert "签名验证通过" in text
    elif kind == "push":
        assert "stable · 12 条提交" in text and "Pusher 推送人" in text
        assert "另有 2 条" in text
        assert html.count("<li>") == 10 and "0000009 Commit 9" in text
        assert "Details" not in text and "Commit 10" not in text
    else:
        assert "#43 解决渲染问题" in text
        if kind.endswith("comment"):
            assert "测试" not in html and "保留结尾" not in html
            if kind == "pull_request_review_comment":
                assert "src/hello.py" in text


ONEBOT_CARDS = [
    ("issues", "opened", "新建 Issue"),
    ("issues", "reopened", "重新打开 Issue"),
    ("issues", "completed", "已标记为完成"),
    ("issues", "duplicate", "重复议题"),
    ("issues", "not_planned", "不计划处理"),
    ("issue_comment", "created", "Issue 新评论"),
    ("issue_comment", "pr", "PR 新评论"),
    ("pull_request", "opened", "新建 PR"),
    ("pull_request", "merged", "PR 已合并"),
    ("pull_request", "closed", "PR 关闭未合并"),
    ("pull_request", "reopened", "重新打开 PR"),
    ("push", "", "分支推送"),
    ("pull_request_review", "approved", "PR 审查通过"),
    ("pull_request_review", "changes_requested", "PR 要求修改"),
    ("pull_request_review", "commented", "PR 审查意见"),
    ("pull_request_review_comment", "line", "代码行评论"),
    ("pull_request_review_comment", "file", "文件评论"),
    ("commit_comment", "created", "提交新评论"),
    ("discussion", "created", "新建讨论"),
    ("discussion_comment", "created", "讨论新评论"),
    ("discussion", "closed", "讨论已关闭"),
    ("discussion", "reopened", "重新打开讨论"),
    ("pull_request_review_thread", "resolved", "审查讨论已解决"),
    ("pull_request_review_thread", "unresolved", "重新打开审查讨论"),
    ("workflow_run", "failure", "CI 失败"),
    ("workflow_run", "timed_out", "CI 超时"),
    ("workflow_run", "success", "CI 恢复"),
    ("release", "release", "正式版发布"),
    ("release", "prerelease", "预发布版"),
    ("ping", "", "签名验证通过"),
    ("create", "branch", "创建分支"),
    ("delete", "branch", "删除分支"),
    ("create", "tag", "创建标签"),
    ("delete", "tag", "删除标签"),
]


def onebot_event(kind, state):
    payload = payload_for(kind, action=state, pr_comment=state == "pr")
    if kind == "issues":
        if state == "opened":
            payload["issue"]["body"] = "公开摘要"
        elif state != "reopened":
            payload.update(action="closed")
            payload["issue"]["state_reason"] = state
    elif kind == "pull_request" and state == "opened":
        payload["pull_request"].update(commits=4, changed_files=8, additions=218, deletions=46)
    elif kind == "pull_request" and state == "merged":
        payload.update(action="closed")
        payload["pull_request"].update(merged=True, head={"ref": "topic"}, base={"ref": "main"})
    elif kind == "pull_request_review":
        payload.update(action="submitted")
        payload["review"].update(state=state, body="当前审查内容")
    elif kind == "pull_request_review_comment":
        payload.update(action="created")
        payload["comment"].update(subject_type=state, start_line=248, line=256)
    elif kind == "issue_comment":
        payload.update(action="created")
        payload["issue"]["body"] = "父级内容"
    elif kind == "pull_request_review_thread":
        payload["thread"]["comments"][0]["body"] = "父级内容"
    elif kind == "workflow_run":
        payload.update(action="completed")
        payload["workflow_run"]["conclusion"] = state
    elif kind == "release":
        payload.update(action="published")
        payload["release"]["prerelease"] = state == "prerelease"
    elif kind in ("create", "delete"):
        payload.update(ref_type=state)
    event = parse(kind, payload)
    event.onebot = True
    return event


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("kind,state,expected", ONEBOT_CARDS)
def test_onebot_github_card(kind, state, expected, theme):
    event = onebot_event(kind, state)
    data = render_html_data(event, theme=theme)["event"]
    html = render_html_template(github_card_template(), data)
    assert f'<html lang="zh-CN" data-theme="{theme}">' in html
    body = html.split("<body>")[1]
    assert expected in body and "父级内容" not in body
    assert ('class="avatar"' in body.split("<footer>")[1]) == bool(event.author)
    assert 'class="avatar"' not in body.split("<footer>")[0]
    assert ("<blockquote>" in body) == bool(event.comment_body)
    assert body.count("<time>") == 1
    caption = github_onebot_caption(event)
    assert "\n" not in caption and "https://" not in caption
    if event.number:
        assert "#43" in caption
    if kind == "pull_request_review_comment":
        assert (":248–256" in body) == (state == "line")
        assert caption == ("PR #43 有新代码评论" if state == "line" else "PR #43 有新文件评论")
    elif kind == "workflow_run":
        assert caption == f"Build {expected[3:]}"
    elif kind == "pull_request_review":
        assert "当前审查内容" in body
    elif state == "merged":
        assert caption == "PR #43 已合并"
        assert "topic" in body and "main" in body
    elif kind == "pull_request" and state == "opened":
        assert "8 个文件" in body and "+218" in body and "−46" in body


def test_onebot_comment_is_bounded_literal_text_and_does_not_change_official_card():
    payload = payload_for("issue_comment")
    payload["comment"]["body"] = (
        "@Lin-Zhou 复现了 <!--不可见--> <script>alert(1)</script> {{ event.id }} "
        "![示意图](https://example.invalid/image) url(foo) @import "
        + "长" * 500 + "隐藏尾部"
    )
    event = parse("issue_comment", payload)
    event.onebot = True
    html = render_html_default(event)
    assert github_onebot_caption(event) == "Issue #43 有新评论"
    assert "<b>@Lin-Zhou</b>" in unescape(html)
    assert "{{ event.id }}" in html and "url(foo)" in unescape(html)
    assert "示意图" in html and "example.invalid" not in html
    assert "<script" not in html and "<img" not in html
    assert "不可见" not in html and "隐藏尾部" not in html
    event.onebot = False
    official = render_html_default(event)
    assert "复现了" not in official and "<blockquote>" not in official
    assert 'class="avatar"' in official.split("<footer>")[0]


def test_onebot_timeout_does_not_relabel_official_ci():
    event = onebot_event("workflow_run", "timed_out")
    event.onebot = False
    html = render_html_default(event)
    assert "CI 失败" in html and "CI 超时" not in html


def test_card_preserves_long_untrusted_text_without_echoing_links_or_payload():
    payload = payload_for("pull_request_review_comment", private=True)
    repo = "example/" + "project_" * 12
    title = "完整标题 " + "VeryLongIdentifier" * 12 + ' & <img src="bad">'
    path = "src/" + "long/path/" * 35 + "file<1>.py"
    excerpt = '示例：<script>run()</script> & {{ 6*7 }}\n第二行 "quoted"'
    payload["repository"]["full_name"] = repo
    payload["pull_request"]["title"] = title
    payload["comment"].update(path=path, body=excerpt)
    payload["comment"]["user"]["login"] = "Writer<&>"
    payload["unrelated"] = "private-metadata"
    event = parse("pull_request_review_comment", payload)
    html = render_html_default(event)
    assert (
        "<img" not in html and "<script" not in html and "private-metadata" not in html
    )
    assert ISSUE not in html and PR not in html
    decoded = unescape(html)
    assert excerpt not in decoded
    for value in (repo.split("/")[1], title, path, "Writer<&>"):
        assert value in decoded
    for text in (True, False):
        message = _message(event, text=text, image=None)
        if text:
            assert (
                PR + "#discussion_r9" in message["content"]
                and repo in message["content"]
            )
        else:
            assert "Writer" in message["markdown"]["content"]
            buttons = message["keyboard"]["content"]["rows"][0]["buttons"]
            assert [button["action"]["data"] for button in buttons] == [
                PR + "#discussion_r9",
                PR,
            ]


@pytest.mark.parametrize("count", [2, 10, 11])
def test_push_card_counts_only_commits_not_shown(count):
    payload = payload_for("push")
    payload["commits"] = payload["commits"][:count]
    html = render_html_default(parse("push", payload))
    text = " ".join(re.sub(r"<[^>]+>", " ", html.split("<body>")[1]).split())
    assert f"分支推送 stable · {count} 条提交" in text
    assert re.findall(r"(\d{7}) Commit (\d+)", text) == [
        (f"{n:07d}", str(n)) for n in range(min(count, 10))
    ]
    assert re.findall(r"另有 \d+ 条", text) == (["另有 1 条"] if count == 11 else [])


def test_push_uses_payload_branch_and_count_including_zero_and_truncated_lists():
    data = payload_for("push")
    branch = "release/稳定版-2026/<candidate>&next"
    data["repository"]["default_branch"] = branch
    data.update(ref=f"refs/heads/{branch}", commits=[], size=0)
    html = render_html_default(parse("push", data))
    assert "<candidate>" not in html
    assert branch in unescape(html) and "分支推送" in html
    assert "0 条提交" in html and "<li>" not in html
    data.update(
        size=22,
        commits=[{"id": "abcdef0123", "message": "fix <index> & cache\nprivate"}],
    )
    html = render_html_default(parse("push", data))
    assert "22 条提交" in html and "另有 21 条" in html
    assert (
        "abcdef0" in html
        and "fix &lt;index&gt; &amp; cache" in html
        and "private" not in html
    )


def test_css_like_github_text_is_literal_in_card_but_not_allowed_in_css():
    literal = 'new URL("a") & url (b) @import "c" expression(d) <img src="bad">'
    issue = payload_for("issues", action="opened")
    issue["issue"].update(body=literal, title=literal)
    html = render_html_default(parse("issues", issue))
    assert unescape(html).count(literal) == 2 and "<img" not in html

    push = payload_for("push")
    push["commits"][0]["message"] = literal
    push["repository"]["default_branch"] = "release/url(foo)"
    push["ref"] = "refs/heads/release/url(foo)"
    html = render_html_default(parse("push", push))
    assert literal in unescape(html) and "release/url(foo)" in unescape(html)

    review = payload_for("pull_request_review_comment")
    review["comment"]["path"] = "src/@import/url(foo).ts"
    assert "src/@import/url(foo).ts" in unescape(
        render_html_default(parse("pull_request_review_comment", review))
    )
    for template in ('<style>p{background:{{ event.value }}}</style>',
                     '<p style="background:{{ event.value }}">text</p>'):
        with pytest.raises(ValueError, match="危险 CSS"):
            render_html_template(template, {"value": "url(https://example.invalid/a)"})


def test_opened_pr_keeps_zero_stats_but_omits_unavailable_values():
    payload = payload_for("pull_request", action="opened")
    pr = payload["pull_request"]
    pr.update(commits=3, changed_files=2, additions=12, deletions=0, user={"login": "Original"})
    html = render_html_default(parse("pull_request", payload))
    assert all(value in html for value in ("3 条提交", "2 个文件", "+12", "−0", "Author"))
    assert "Original" not in html
    pr.update(commits=None, changed_files=-1, additions=True, deletions="0")
    assert 'class="stats"' not in render_html_default(parse("pull_request", payload))


def test_issue_excerpt_is_short_escaped_and_only_for_opening():
    payload = payload_for("issues", action="opened")
    payload["issue"]["body"] = "<!-- hidden -->\n修复 <img> " + "细节" * 200 + "末尾"
    html = render_html_default(parse("issues", payload))
    assert "修复 &lt;img&gt;" in html and "末尾" not in html and "<!-- hidden" not in html
    payload["action"] = "closed"
    for reason, expected in (("completed", "已标记为完成"), ("not_planned", "不计划处理"),
                             ("duplicate", "重复议题"), (None, "Issue 已关闭")):
        payload["issue"]["state_reason"] = reason
        html = render_html_default(parse("issues", payload))
        assert expected in html and "修复" not in html
        assert ("已标记为完成" in html) == (reason == "completed")


def test_merge_uses_merger_not_author_and_does_not_guess_branches():
    payload = payload_for("pull_request", action="closed")
    pr = payload["pull_request"]
    pr.update(merged=True, user={"login": "Original"}, merged_by={"login": "Merger"},
              head={"ref": "work/" + "feature-" * 24}, base={"ref": "stable"})
    html = render_html_default(parse("pull_request", payload))
    assert all(value in html for value in ("Merger", "合并人", pr["head"]["ref"], "→", "stable"))
    assert "Original" not in html and "Author" not in html
    pr.update(head=None, base={})
    html = render_html_default(parse("pull_request", payload))
    assert "→" not in html and "stable" not in html


def test_push_never_uses_another_users_avatar_or_commit_author():
    payload = payload_for("push")
    payload["sender"]["avatar_url"] = "https://avatars.githubusercontent.com/u/123?v=4"
    payload["commits"][0]["author"] = {"username": "Committer"}
    event = parse("push", payload)
    assert not event.avatar_url and "Committer" not in render_html_default(event)
    payload["sender"]["login"] = "pusher"
    assert parse("push", payload).avatar_url == payload["sender"]["avatar_url"]


@pytest.mark.parametrize("location,expected", [
    ({"line": 42, "original_line": 12}, ":42"),
    ({"start_line": 13, "line": 18}, ":13–18"),
    ({"line": None, "original_line": 72}, ":72"),
    ({"line": None, "position": 99}, ""),
    ({"subject_type": "file", "original_line": 42}, ""),
])
def test_review_comment_location_and_link(location, expected):
    payload = payload_for("pull_request_review_comment")
    target = REPO + "/blob/ab12345/src/hello.py#L13-L18"
    payload["comment"].update(location, body=f"[源码]({target})")
    event = parse("pull_request_review_comment", payload)
    html = render_html_default(event)
    path = re.search(r'<p class="path">(.*?)</p>', html)[1]
    assert re.sub("<[^>]*>", "", path) == "src/hello.py" + expected
    headline = "文件评论" if location.get("subject_type") == "file" else "代码行评论"
    assert headline in html
    assert _message(event, text=False, image="pic")["markdown"]["content"] == f"pic\n\n[源码]({target})"


@pytest.mark.parametrize("state,verdict", [
    ("APPROVED", "审查通过"), ("changes_requested", "要求修改"), ("commented", "提交了审查意见"),
])
def test_review_body_uses_native_safe_links_once_and_preserves_buttons(state, verdict):
    payload = payload_for("pull_request_review", action="submitted")
    body = f"改这里 [源码]({REPO}/blob/main/a.py#L22) ![图](https://invalid.example/p.png)"
    payload["review"].update(state=state, body=body)
    event = parse("pull_request_review", payload)
    html = render_html_default(event)
    assert verdict in html and "改这里" not in html
    plain = _message(event, text=True, image=None)["content"]
    assert "改这里" not in plain and "源码" not in plain
    assert "审查人：Reviewer" in plain and "审查结论：" in plain
    assert f"查看审查：{PR}#pullrequestreview-9" in plain and f"查看 PR：{PR}" in plain
    for image in ("pic", None):
        message = _message(event, text=False, image=image)
        content = message["markdown"]["content"]
        assert content.count("改这里") == 1 and f"[源码]({REPO}/blob/main/a.py#L22)" in content
        assert "invalid.example" not in content
        buttons = message["keyboard"]["content"]["rows"][0]["buttons"]
        assert [b["action"]["data"] for b in buttons] == [PR + "#pullrequestreview-9", PR]
    payload["review"]["body"] = None
    event = parse("pull_request_review", payload)
    assert _message(event, text=False, image="pic")["markdown"]["content"] == "pic"


def test_long_native_body_does_not_cut_a_link_in_half_or_change_plain_text():
    payload = payload_for("issue_comment")
    payload["comment"]["body"] = "长" * 1790 + f"[说明(一)]({REPO})" + "结尾"
    event = parse("issue_comment", payload)
    for image in ("pic", None):
        content = _message(event, text=False, image=image)["markdown"]["content"]
        assert "正文已截断" in content and "[说明" not in content and "结尾" not in content
    assert "结尾" in _message(event, text=True, image=None)["content"]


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
        ("release", {"action": "edited"}),
        ("release", {"action": "published", "release": {"draft": True}}),
        ("discussion", {"action": "answered"}),
        ("discussion_comment", {"action": "edited"}),
        ("commit_comment", {"action": "deleted"}),
        ("pull_request_review_thread", {"action": "created"}),
        ("workflow_run", {"action": "requested"}),
        ("create", {"ref_type": "repository"}),
        ("delete", {"ref_type": "other"}),
        ("star", {}),
    ],
)
def test_filtered_events(kind, change):
    with pytest.raises(GitHubSkip):
        parse(kind, payload_for(kind) | change)


@pytest.mark.parametrize("kind,action,headline,details,urls", [
    ("release", "published", "正式版发布", ["第一版", "v1", "Publisher"], [RELEASE]),
    ("workflow_run", "completed", "CI 失败", ["Build", "main"], [RUN]),
    ("discussion", "created", "新建讨论", ["#43", "解决渲染问题", "Author"], [DISCUSSION]),
    ("discussion", "closed", "讨论已关闭", ["#43", "Author"], [DISCUSSION]),
    ("discussion", "reopened", "重新打开讨论", ["#43", "Author"], [DISCUSSION]),
    ("discussion_comment", "created", "讨论新评论", ["解决渲染问题", "Writer"],
     [DISCUSSION + "#discussioncomment-9", DISCUSSION]),
    ("commit_comment", "created", "提交新评论", [SHA[:7], "Writer"],
     [COMMIT + "#commitcomment-9", COMMIT]),
    ("pull_request_review_thread", "resolved", "审查讨论已解决", ["Author", "src/app.py:17"],
     [PR + "#discussion_r9", PR]),
    ("pull_request_review_thread", "unresolved", "重新打开审查讨论", ["Author", "#43"],
     [PR + "#discussion_r9", PR]),
    ("create", "", "创建分支", ["Author", "topic/a#1"], [REPO + "/tree/refs/heads/topic/a%231"]),
    ("delete", "", "删除分支", ["Author", "topic/a#1"], [REPO]),
])
def test_repository_events(kind, action, headline, details, urls):
    payload = payload_for(kind, action=action)
    payload["sender"]["id"] = 101
    for rule in ("id:101", "author"):
        with pytest.raises(GitHubSkip, match="ignored_sender"):
            parse(kind, payload, [rule])
    event = parse(kind, payload, ["publisher", "writer"])
    html = render_html_template(github_card_template(), render_html_data(event)["event"])
    assert headline in html and COMMENT not in html and "签名验证通过" not in html
    visible = unescape(re.sub(r"<[^>]+>", "", html.split("<body>")[1]))
    plain = _message(event, text=True, image=None)["content"]
    for value in details:
        assert value in visible and value in plain
    buttons = _message(event, text=False, image=None)["keyboard"]["content"]["rows"][0]["buttons"]
    assert [b["action"]["data"] for b in buttons] == urls
    assert all(url in plain for url in urls)


@pytest.mark.parametrize("kind,action", [
    ("release", "published"), ("workflow_run", "completed"),
    ("discussion", "created"), ("discussion_comment", "created"),
    ("pull_request_review_thread", "resolved"), ("create", ""),
    ("delete", ""), ("commit_comment", "created"),
])
def test_repository_cards_use_displayed_accounts_and_keep_private_fields_out(kind, action):
    payload = payload_for(kind, action=action, private=True)
    user = payload["sender"]
    if kind == "release":
        user = payload["release"]["author"]
        payload["release"]["body"] = "更新了连接池\n<!-- private-notes -->"
    elif kind.endswith("_comment"):
        user = payload["comment"]["user"]
    elif kind == "discussion":
        payload["discussion"]["body"] = "private-notes"
    elif kind == "pull_request_review_thread":
        payload["thread"]["comments"][0]["body"] = "private-notes"
    payload["sender"]["avatar_url"] = "https://avatars.githubusercontent.com/u/1"
    user["avatar_url"] = "https://avatars.githubusercontent.com/u/2?v=4"
    payload["repository"]["description"] = "private-notes"
    event = parse(kind, payload)
    assert event.avatar_url == user["avatar_url"]
    html = render_html_default(event)
    assert f"<strong>{user['login']}</strong>" in html
    assert f'class="avatar">{user["login"][0]}</div>' in html
    assert "githubusercontent" not in html and "private-notes" not in html
    assert "private-notes" not in _message(event, text=True, image=None)["content"]


@pytest.mark.parametrize("kind", ["discussion_comment", "commit_comment"])
def test_long_comment_keeps_final_link_when_card_cannot_render(kind):
    payload = payload_for(kind)
    url = f"{REPO}/blob/main/src/app.py#L7-L11"
    payload["comment"]["body"] = "长" * 1810 + f"\n- [定位]({url})\n- 结尾"
    event = parse(kind, payload)
    plain = _message(event, text=True, image=None)["content"]
    fallback = _message(event, text=False, image=None)["markdown"]["content"]
    card = _message(event, text=False, image="pic")["markdown"]["content"]
    assert f"定位（{url}）\n- 结尾" in plain
    assert fallback.endswith(payload["comment"]["body"])
    assert "正文已截断" in card and "结尾" not in card


@pytest.mark.parametrize("body", [None, "", "  ", "1 (2026-12-01)\n------\n\n![badge](https://example.org/x)",
                                  "<img src='https://example.org/x'>\n<!-- hidden -->\nhttps://example.org/log"])
@pytest.mark.parametrize("onebot", [False, True])
def test_empty_or_redundant_release_notes_keep_compact_card(body, onebot):
    payload = payload_for("release", action="published")
    payload["release"]["body"] = body
    event = parse("release", payload)
    event.onebot = onebot
    html = render_html_default(event)
    assert "更新内容" not in html and "第一版" in html and "Publisher" in html


@pytest.mark.parametrize("onebot", [False, True])
def test_release_excerpt_limits_lines_and_escapes_input(onebot):
    payload = payload_for("release", action="published")
    payload["release"]["body"] = (
        "## 改进\n1. `A & B` 与 `__init__`\n2. <img src='https://example.org/x'>避免崩溃\n"
        "3. `<Button>` 支持 `List<T>`\n4. <b>支持</b>\n5. 第六行\n6. 不应外发\n"
    )
    event = parse("release", payload)
    assert "避免崩溃" not in str(event.to_dict())
    assert "避免崩溃" not in _message(event, text=True, image=None)["content"]
    assert "避免崩溃" not in _message(event, text=False, image=None)["markdown"]["content"]
    event.onebot = onebot
    html = render_html_default(event)
    assert "更新内容 · <strong>改进</strong>" in html and "1. <code>A &amp; B</code>" in html
    assert "<code>__init__</code>" in html
    assert "<code>&lt;Button&gt;</code> 支持 <code>List&lt;T&gt;</code>" in html
    assert "4. 支持" in html and "<b>支持</b>" not in html
    assert "避免崩溃" in html and "<img" not in html and "第六行…" in html
    assert "不应外发" not in html
    payload["release"]["body"] = "长" * 6000 + "结尾"
    event = parse("release", payload)
    event.onebot = onebot
    html = render_html_default(event)
    assert "长" * 480 + "…" in html and "结尾" not in html


def test_optional_release_thread_and_workflow_fields():
    payload = payload_for("release", action="published")
    payload["release"].update(name="", prerelease=True)
    event = parse("release", payload)
    assert "预发布版" in event.title and event.summary == "v1"
    assert event.emitted_at == payload["release"]["published_at"]
    payload = payload_for("pull_request_review_thread", action="resolved")
    for thread in (None, {"comments": [{"html_url": "https://example.org/bad"}]}):
        payload["thread"] = thread
        assert parse("pull_request_review_thread", payload).links == [{"label": "查看 PR", "url": PR}]
    payload = payload_for("workflow_run", action="completed")
    payload["workflow_run"].update(name=None, head_branch=None)
    assert parse("workflow_run", payload).summary == "Build · 无来源分支"


@pytest.mark.parametrize("ref_type,label,namespace", [
    ("tag", "标签", "tags"), ("branch", "分支", "heads"),
])
def test_same_named_branch_and_tag_links(ref_type, label, namespace):
    ref = "release/版+rc#1%2F"
    payload = payload_for("create") | {"ref_type": ref_type, "ref": ref}
    event = parse("create", payload)
    target = f"{REPO}/tree/refs/{namespace}/release/%E7%89%88%2Brc%231%252F"
    assert event.summary == ref
    for image in (None, "card"):
        message = _message(event, text=False, image=image)
        [button] = message["keyboard"]["content"]["rows"][0]["buttons"]
        assert button["render_data"]["label"] == f"查看{label}"
        assert button["action"]["data"] == target
    assert f"查看{label}：{target}" in _message(event, text=True, image=None)["content"]
    assert parse("delete", payload).links == [{"label": "查看仓库", "url": REPO}]


def test_ref_link_requires_github_repository():
    payload = payload_for("create")
    payload["repository"]["html_url"] = "https://github.com.example.org/example/project"
    with pytest.raises(ProviderError, match="GitHub 链接无效"):
        parse("create", payload)


def test_login_rule_matches_sender_not_comment_author_except_ping():
    comment = payload_for("issue_comment")
    assert parse("issue_comment", comment, ("writer",)).title.endswith("Issue #43")
    with pytest.raises(GitHubSkip, match="ignored_sender"):
        parse("issue_comment", comment, ("author",))
    assert "已连通" in parse("ping", payload_for("ping"), ("author",)).title


@pytest.mark.parametrize("sender_id", [None, True, "1", 1.0, 12])
def test_id_rule_requires_the_exact_numeric_sender_id(sender_id):
    payload = payload_for("issue_comment")
    payload["sender"] = {"login": "1", "name": "1", "id": sender_id}
    payload["comment"]["user"]["id"] = 1
    assert parse("issue_comment", payload, ("id:1",)).author == "Writer"


def test_id_rule_cannot_be_matched_by_login_text():
    payload = payload_for("issue_comment")
    payload["sender"] = {"login": "id:1"}
    assert parse("issue_comment", payload, ("id:1",)).author == "Writer"


@pytest.mark.parametrize("plain,image", [(True, None), (False, None), (False, "header")])
def test_comment_rebuilds_links_without_reactivating_images(plain, image):
    payload = payload_for("issue_comment")
    target = REPO + "/blob/main/a_b.py?plain=1#L4-L20"
    payload["comment"]["body"] = (
        f'[代码]({target} "查看代码")\n![示意图](https://invalid.example/p.png)\n'
        '<img src="https://invalid.example/html" alt="结果">\n'
        "[错误](javascript:alert(1)) [登录](https://a:b@example.org/)\n"
        "[伪造](qqbot-media://image/v1/other) !<https://example.org/x>\n"
        "`![示例](x)`\n```\n[勿跳转](https://example.org/code)\n```\n"
        "![引用][id]\n[id]: https://example.org/ref\n最后一行"
    )
    message = _message(parse("issue_comment", payload), text=plain, image=image)
    content = message["content"] if plain else message["markdown"]["content"]
    assert (target if plain else f"[代码]({target})") in content
    assert "［图片：示意图］" in content and "［图片：结果］" in content
    assert all(s not in content for s in (
        "![", "<img", "invalid.example", "javascript:", "a:b@", "qqbot-media:",
    ))
    assert "最后一行" in content
    if plain:
        assert message["msg_type"] == 0 and ISSUE + "#issuecomment-9" in content
    else:
        assert message["msg_type"] == 2 and "keyboard" in message
        assert not any(s in content for s in ("[勿跳转](", "[引用]", "[id]:"))


@pytest.mark.parametrize("plain,image", [(True, None), (False, None), (False, "header")])
def test_comment_code_literals_and_apostrophe_links(plain, image):
    payload = payload_for("issue_comment")
    url = "https://en.wikipedia.org/wiki/Occam's_razor"
    payload["comment"]["body"] = (
        "List<T> 的 `names[0]` 与 a[1] > 5\n"
        "```\nif (a[0] < 10)\n```\n"
        f"<{url}> 和 [参考]({url})"
    )
    message = _message(parse("issue_comment", payload), text=plain, image=image)
    if plain:
        content = message["content"]
        assert "List<T> 的 「names[0]」 与 a[1] > 5" in content
        assert "if (a[0] < 10)" in content
        assert f"{url} 和 参考（{url}）" in content
    else:
        content = message["markdown"]["content"]
        assert "「names［0］」" in content and "if (a［0］ ＜ 10)" in content
        target = url.replace("'", "%27")
        assert f"[en.wikipedia.org]({target}) 和 [参考]({target})" in content


def test_comment_is_not_remote_media_or_executable_template():
    payload = payload_for("issue_comment")
    payload["comment"]["body"] = (
        '![fetch](https://example.invalid/pic) <img src="bad"> {{7*7}}'
    )
    event = parse("issue_comment", payload)
    html = render_html_default(event)
    assert "<img" not in html and "{{7*7}}" not in html and "example.invalid" not in html
    markdown = _message(event, text=False, image=None)["markdown"]["content"]
    assert "![" not in markdown and "<img" not in markdown
    assert "［图片：fetch］" in markdown and "{{7*7}}" in markdown
    payload["comment"]["html_url"] = "https://github.com@example.invalid/"
    with pytest.raises(ProviderError):
        parse("issue_comment", payload)
