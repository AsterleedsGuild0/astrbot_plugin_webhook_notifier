"""Signed local GitHub requests through commands, queue, renderer and OneBot v11 actions."""

from __future__ import annotations

import base64
import json
import sys
from types import SimpleNamespace

import pytest
import pytest_asyncio

from .test_command_security import CommandEvent, collect, sent_credential, verification_code
from .test_endpoint_lifecycle import onebot_sessions as onebot_sessions
from .test_endpoint_move import onebot, reply
from .test_endpoint_page import page as page
from .test_github import ISSUE, RELEASE, payload_for
from .test_github_http import whn as whn
from .test_github_mentions import _observe_onebot, onebot_group as onebot_group
from .test_github_qq import png_bytes
from .test_phase2_multiplatform import ActionFailed

pytestmark = pytest.mark.asyncio


class Client:
    def __init__(self):
        self._wsr_api_clients = {"10002": object()}
        self.member = {"group_id": 20002, "user_id": 10002, "role": "member"}
        self.friends = [{"user_id": 10001}]
        self.sent = []
        self.receipt = {"message_id": 39}
        self.checks = []
        self.rendered = []

    async def call_action(self, action, *, self_id, **kwargs):
        assert str(self_id) == "10002"
        if action == "get_group_member_info":
            self.checks.append(kwargs)
            return self.member
        if action == "get_friend_list":
            self.checks.append(kwargs)
            return self.friends
        self.sent.append((action, kwargs))
        if isinstance(self.receipt, Exception):
            raise self.receipt
        return self.receipt

    async def render(self, template, data, *, umo=None, **kwargs):
        self.rendered.append((umo, data["rendered_html"]))
        return png_bytes()


@pytest_asyncio.fixture
async def client(whn, onebot_group, monkeypatch):
    monkeypatch.setitem(sys.modules, "aiocqhttp.exceptions", SimpleNamespace(ActionFailed=ActionFailed))
    client = Client()
    onebot_group.get_client = lambda: client
    whn.config["render_mode"] = "html_image"
    whn.plugin.html_render = client.render
    whn.record = lambda name="repo", bot="aiocqhttp": whn.plugin._registry.get_scoped(bot, "10001", name)
    return client


async def create(whn, *, group=True):
    item = CommandEvent("whn group github 20002 repo" if group else "whn private github repo", private=True)
    (summary,) = await collect(whn.plugin, item)
    secret = sent_credential(item).removeprefix("GitHub Secret: ")
    if group:
        verify = onebot("verify " + verification_code(summary.text), group="20002")
        assert "已生效" in await reply(whn, verify)
    return secret


async def notify(whn, secret, delivery="sample", body="修复了换行问题。"):
    payload = payload_for("issue_comment")
    payload["comment"]["body"] = body
    status, result = await whn.post(secret, data=json.dumps(payload).encode(), delivery=delivery, bot="aiocqhttp")
    assert status == 202, result
    await whn.drain()
    return whn.plugin._registry.delivery_slot(whn.record()).latest


@pytest.mark.parametrize("prerelease", [True, False])
async def test_release_notes_stay_in_the_image_and_do_not_trigger_mentions(whn, client, prerelease):
    secret = await create(whn)
    payload = payload_for("release", action="published")
    payload["release"].update(prerelease=prerelease, body=(
        "## 第一版\n\n**修复**\n- 支持 `TLS` 和 [自定义配置](https://example.org/doc)\n"
        "  并修复连接中断\n- 感谢 @me\n![截图](https://example.org/image)\n<!-- internal -->"
    ))
    status, _ = await whn.post(secret, kind="release", bot="aiocqhttp", data=json.dumps(payload).encode())
    assert status == 202
    await whn.drain()
    (_, html), = client.rendered
    assert ("预发布版" if prerelease else "正式版发布") in html
    assert html.count("第一版") == 1 and "更新内容" in html
    assert "<strong>修复</strong>" in html and "• 支持 <code>TLS</code>" in html
    assert "自定义配置 并修复连接中断" in html and "感谢" in html
    assert "example.org" not in html and "截图" not in html and "internal" not in html
    (image,), (link,) = [args["message"] for _, args in client.sent]
    assert image["type"] == "image"
    assert link == {"type": "text", "data": {"text": RELEASE}}


async def test_group_card_and_migration_keep_same_webhook(whn, client):
    secret = await create(whn)
    assert "dark" in await reply(whn, onebot("theme repo dark"))
    assert (await notify(whn, secret)).state == "accepted"
    assert client.checks == [dict(group_id=20002, user_id=10002, no_cache=True)] * 2
    (umo, html), = client.rendered
    assert umo == "aiocqhttp:GroupMessage:20002" and "修复了换行问题" in html and "dark" in html
    image = {"type": "image", "data": {"file": "base64://" + base64.b64encode(png_bytes()).decode()}}
    link = {"type": "text", "data": {"text": ISSUE + "#issuecomment-9"}}
    assert client.sent == [
        ("send_group_msg", {"group_id": 20002, "message": [part]}) for part in (image, link)
    ]
    client.sent.clear()
    await reply(whn, onebot("move repo private"))
    assert (await notify(whn, secret, "after-move")).state == "accepted"
    assert client.sent == [
        ("send_private_msg", {"user_id": 10001, "message": [part]}) for part in (image, link)
    ]
    assert not whn.http.calls and not whn.context._sent_messages


@pytest.mark.parametrize("lost_part", [None, "image", "text"])
async def test_mapped_native_at_only_with_link_even_if_receipt_was_lost(whn, client, page, lost_part):
    secret = await create(whn)
    await _observe_onebot(whn)
    row, = (await page())["endpoints"]
    key = row["targets"][0]["key"]
    snapshot = await page("mention_list", row, target=key)
    for login, user_id in (("me", "102"), ("author", "101")):
        snapshot = await page("mention_save", row, target=key, login=login, id=user_id, member_qq="10001",
                              mapping_revision=snapshot["mapping_revision"])
    body = "@me @Author 请看 [CQ:at,qq=all]"
    call = client.call_action

    async def intercept(action, **kwargs):
        result = await call(action, **kwargs)
        if action == "send_group_msg" and kwargs["message"][-1]["type"] == lost_part:
            return None
        return result

    client.call_action = intercept
    assert (await notify(whn, secret, body=body)).state == ("uncertain" if lost_part else "accepted")
    first, *rest = [args["message"] for _, args in client.sent]
    assert [s["type"] for s in first] == ["image"]
    combined = [{"type": "at", "data": {"qq": "10001"}},
                {"type": "text", "data": {"text": " " + ISSUE + "#issuecomment-9"}}]
    assert rest == ([] if lost_part == "image" else [combined])
    client.sent.clear()
    client.call_action = call
    assert (await notify(whn, secret, "repeat", body)).state == "accepted"
    (image,), message = [args["message"] for _, args in client.sent]
    assert image["type"] == "image"
    assert message == (combined if lost_part == "image" else [
        {"type": "text", "data": {"text": ISSUE + "#issuecomment-9"}}
    ])


async def test_probe_is_labeled_inside_the_card(whn, client):
    await create(whn)
    result, = await collect(whn.plugin, CommandEvent("whn test repo", private=True))
    assert "已受理" in result.text
    assert "测试通知" in client.rendered[0][1]
    (image,), (link,) = [args["message"] for _, args in client.sent]
    assert image["type"] == "image"
    assert link == {"type": "text", "data": {"text": "https://github.com/github/docs"}}


@pytest.mark.parametrize("stop,code", [("reject", "qq_rejected"), ("switch", "adapter_changed"),
                                        ("missing", "send_failed")])
async def test_partial_delivery_is_not_retried_or_reported_as_unattempted(whn, client, stop, code):
    secret = await create(whn)
    call = client.call_action

    async def intercept(action, **kwargs):
        result = await call(action, **kwargs)
        if action == "send_group_msg" and len(client.sent) == 1:
            if stop == "switch":
                client._wsr_api_clients = {"50005": object()}
            else:
                client.receipt = ActionFailed() if stop == "reject" else None
        return result

    client.call_action = intercept
    status = await notify(whn, secret)
    assert (status.state, status.code) == ("uncertain", code)
    count = 1 if stop == "switch" else 2
    assert len(client.sent) == count
    assert client.sent[0][1]["message"][0]["type"] == "image"
    replay, _ = await whn.post(secret, data=json.dumps(payload_for("issue_comment")).encode(),
                               delivery="sample", bot="aiocqhttp")
    assert replay == 200 and len(client.sent) == count


async def test_private_switch_and_sender_filter_skip_before_lookup(whn, client):
    secret = await create(whn, group=False)
    whn.plugin._sender._enable_private_notifications = False
    status, result = await whn.post(secret, bot="aiocqhttp")
    assert status == 200 and result["data"]["skip_reason"] == "private_notifications_disabled"
    whn.plugin._sender._enable_private_notifications = True
    await reply(whn, onebot("ignore repo add id:101"))
    payload = payload_for("issue_comment")
    payload["sender"]["id"] = 101
    status, result = await whn.post(secret, bot="aiocqhttp", data=json.dumps(payload).encode(), delivery="ignore")
    assert status == 200 and result["data"]["skip_reason"] == "ignored_sender"
    assert not client.checks and not client.rendered and not client.sent


@pytest.mark.parametrize("cause,code", [
    ("absent", "group_membership_unknown"), ("muted", "proactive_messages_disabled"),
    ("ambiguous", "adapter_capability_unknown"), ("not_friend", "friend_relationship_missing"),
    ("left", "group_membership_unknown"), ("switched", "adapter_changed"),
])
async def test_relationship_before_render_and_immediately_before_send(whn, client, cause, code):
    async def render(*args, umo=None, **kwargs):
        if cause == "left":
            client.member = None
        if cause == "switched":
            client._wsr_api_clients = {"50005": object()}
        return await client.render(*args, umo=umo, **kwargs)

    whn.plugin.html_render = render
    secret = await create(whn, group=cause != "not_friend")
    if cause == "absent":
        client.member["group_id"] = 22222
    elif cause == "muted":
        client.member["shut_up_timestamp"] = 4102444800
    elif cause == "ambiguous":
        client._wsr_api_clients["40004"] = object()
    elif cause == "not_friend":
        client.friends.clear()
    result = await notify(whn, secret)
    assert (result.state, result.code) == ("skipped", code)
    assert bool(client.rendered) == (cause in {"left", "switched"})
    assert not client.sent


@pytest.mark.parametrize("fallback", [True, False])
async def test_failed_render_obeys_fallback_and_preserves_literal_text(whn, client, fallback):
    async def broken(*args, umo=None, **kwargs):
        client.rendered.append(umo)
        raise TimeoutError()

    whn.plugin.html_render = broken
    whn.config["fallback_to_text"] = fallback
    secret = await create(whn, group=False)
    result = await notify(whn, secret, body="仍可阅读 [CQ:at,qq=all]")
    assert client.rendered == ["aiocqhttp:FriendMessage:10001"]
    if not fallback:
        assert result.code == "card_failed" and not client.sent
        return
    (action, args), = client.sent
    (text,) = args["message"]
    assert action == "send_private_msg" and text["type"] == "text"
    assert "仍可阅读 [CQ:at,qq=all]" in text["data"]["text"]
    assert text["data"]["text"].endswith("\n" + ISSUE + "#issuecomment-9")


async def test_text_preview_does_not_drop_bracketed_label_and_following_content(whn, client):
    whn.config["render_mode"] = "text"
    secret = await create(whn)
    assert (await notify(whn, secret, body="[bug] 需要核对 " + "x" * 1810)).state == "accepted"
    (text,) = client.sent[0][1]["message"]
    assert "[bug] 需要核对" in text["data"]["text"] and "正文已截断" in text["data"]["text"]
    assert not client.rendered


@pytest.mark.parametrize("mode", ["text", "html_image"])
async def test_review_body_is_only_in_image_or_image_fallback(whn, client, mode):
    async def broken(*args, umo=None, **kwargs):
        client.rendered.append(umo)
        raise TimeoutError()

    whn.plugin.html_render = broken
    whn.config["render_mode"] = mode
    secret = await create(whn)
    payload = payload_for("pull_request_review", action="submitted")
    payload["review"]["body"] = "请补充边界用例"
    status, _ = await whn.post(secret, kind="pull_request_review", bot="aiocqhttp", data=json.dumps(payload).encode())
    assert status == 202
    await whn.drain()
    (_, args), = client.sent
    (text,) = args["message"]
    content = text["data"]["text"]
    assert "Reviewer" in content and "要求修改" in content and content.endswith("#pullrequestreview-9")
    assert ("请补充边界用例" in content) == (mode == "html_image")
    assert bool(client.rendered) == (mode == "html_image")


async def test_explicit_rejection_is_final_not_uncertain(whn, client):
    client.receipt = ActionFailed()
    result = await notify(whn, await create(whn))
    assert (result.state, result.code) == ("failed", "qq_rejected")
    assert len(client.sent) == 1


@pytest.mark.parametrize("receipt", [None, {}, TimeoutError()])
async def test_no_resend_after_unclear_platform_receipt(whn, client, receipt):
    client.receipt = receipt
    secret = await create(whn)
    assert (await notify(whn, secret)).state == "uncertain"
    assert len(client.sent) == 1
