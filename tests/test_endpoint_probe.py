"""Exercise both management entry points against local AstrBot and QQ fixtures only."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot.api.web import request

from .test_command_security import collect, sent_credential
from astrbot_plugin_webhook_notifier.core.models import TargetAlias
from astrbot_plugin_webhook_notifier.core.registry import DASHBOARD_OWNER
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_endpoint_page import page as page
from .test_github_http import BOT, event, local_upload as local_upload, whn as whn
from .test_github_qq import DELETE, GROUP, STATE, USER, png_bytes
from .test_omp_qq import SEND, UPLOAD, group as group

pytestmark = pytest.mark.asyncio


def command(name="repo", **kwargs):
    item = event("", **kwargs)
    item.message_str = f"whn test {name}"
    return item


async def test_private_owner_only_even_for_chat_admin(whn, page):
    await whn.create()
    guild = command()
    guild.message_obj.raw_message.author = SimpleNamespace(id="person")
    for item in (command(group=True), guild, command(user="admin"), command(bot="other"),
                 command(user=DASHBOARD_OWNER), command("repo --target other"), command("")):
        assert "受理" not in await reply(whn, item)
    assert not whn.http.calls and not whn.other.calls and not whn.context._sent_messages
    assert "平台已受理" in await reply(whn, command())
    assert whn.http.paths == [USER + "/info", USER + "/messages"]
    assert "测试通知" in whn.http.messages[0]["content"]
    assert not whn.other.calls and not whn.avatar_urls
    assert (await page())["endpoints"][0]["delivery"] is None


async def test_dashboard_login_revision_and_exact_request_required(whn, page):
    await whn.create()
    row, = (await page())["endpoints"]
    request.headers["X-API-Key"] = "not-a-login"
    await page("test", row, status=403)
    request.headers.clear()
    for field in ("value", "target", "bot", "target_alias", "provider", "message"):
        await page("test", row, status=400, **{field: "other"})
    whn.plugin._registry.move_known_target(BOT, "person", "repo", f"{BOT}:GroupMessage:group-id")
    await page("test", row, status=409)
    assert not whn.http.calls and not whn.other.calls
    current, = (await page())["endpoints"]
    assert (await page("test", current))["test"]["state"] == "accepted"
    assert whn.http.paths == [GROUP + "/bot_state", GROUP + "/messages"]


async def test_pending_revoked_unclaimed_and_mismatched_bot_are_not_sendable(whn, page):
    await apply(whn, event("new group current repo --provider github"))
    pending, = (await page())["endpoints"]
    assert "test" not in pending["actions"]
    await page("test", pending, status=400)
    assert "跳过" in await reply(whn, command())
    await page("revoke", pending)
    revoked, = (await page())["endpoints"]
    await page("test", revoked, status=400)
    assert "已撤销" in await reply(whn, command())
    await collect(whn.plugin, event("new private notes"))
    record = next(r for r in whn.plugin._registry._records.values() if r.name == "notes")
    record.targets[0].umo = "other:FriendMessage:person"
    assert "不匹配" in await reply(whn, command("notes"))
    record.token_hash = ""
    row = next(r for r in (await page())["endpoints"] if r["name"] == "notes")
    await page("test", row, status=400)
    assert "领取凭据" in await reply(whn, command("notes"))
    assert not whn.http.calls and not whn.other.calls and not whn.context._sent_messages


@pytest.mark.parametrize("provider,marker", [("markdown", "Markdown"), ("omp", "OMP"), ("opencode", "OpenCode")])
async def test_astrbot_submission_is_not_a_platform_receipt(whn, page, provider, marker):
    create = event(f"new private private-work --provider {provider}")
    await collect(whn.plugin, create)
    token = sent_credential(create).split()[-1]
    row, = (await page())["endpoints"]
    result = await page("test", row)
    assert set(result) == {"test"} and result["test"]["state"] == "submitted"
    assert "暂无平台回执" in result["test"]["message"]
    (umo, chain), = whn.context._sent_messages
    assert umo == f"{BOT}:FriendMessage:person"
    text = chain.chain[0].text
    assert marker in text and "测试通知" in text
    assert all(value not in text + str(result) for value in (row["path"], token, "private-work", "person"))
    assert not whn.http.calls and not whn.other.calls
    assert (await page())["endpoints"][0]["delivery"] is None


@pytest.mark.parametrize("provider", ["github", "markdown", "opencode", "omp"])
async def test_private_disabled_never_renders_or_sends(whn, page, provider):
    await collect(whn.plugin, event(f"new private repo --provider {provider}"))
    whn.config.update(enable_private_notifications=False, render_mode="html_image")
    await reload_plugin(whn)
    render = whn.plugin._server._html_render = AsyncMock()
    assert "私聊通知" in await reply(whn, command())
    row, = (await page())["endpoints"]
    assert (await page("test", row))["test"]["state"] == "skipped"
    assert not render.await_count and not whn.http.calls and not whn.context._sent_messages


@pytest.mark.parametrize("response,state,hint", [
    ((403, {"code": 304061, "message": "opaque-denial"}), "failed", "发送额度"),
    (TimeoutError("opaque-denial"), "uncertain", "避免重复"),
    ({"id": "   "}, "uncertain", "避免重复"),
    ({"id": "opaque-receipt"}, "accepted", "确认是否收到"),
])
async def test_qq_outcome_is_final_and_does_not_replace_business(whn, page, response, state, hint):
    secret = await whn.create()
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    row, = (await page())["endpoints"]
    assert row["delivery"]["state"] == "accepted"
    history = await page("history", row)
    assert len(history["records"]) == 1
    whn.http.calls.clear()
    whn.http.responses[USER + "/messages"] = response
    result = (await page("test", row))["test"]
    assert result["state"] == state and hint in result["message"]
    assert "opaque-" not in str(result) and secret not in str(result) + str(whn.http.messages)
    assert len(whn.http.messages) == 1 and "测试通知" in whn.http.messages[0]["content"]
    assert (await page())["endpoints"] == [row]
    assert await page("history", row) == history


async def test_github_card_is_marked_and_uses_target_renderer_and_material_cleanup(whn, local_upload):
    whn.config.update(render_mode="html_image", fallback_to_text=False)
    rendered = []

    async def render(template, data, *, umo=None, **kwargs):
        rendered.append((umo, data["rendered_html"]))
        return png_bytes()

    whn.plugin.html_render = render
    await whn.create()
    assert "平台已受理" in await reply(whn, command())
    (umo, html), = rendered
    assert umo == f"{BOT}:FriendMessage:person" and "测试通知" in html and "签名验证通过" not in html
    assert whn.http.messages[0]["msg_type"] == 2 and whn.http.paths[-1] == DELETE
    assert not whn.avatar_urls


@pytest.mark.parametrize("failure,expected", [(False, "失败"), (TimeoutError(), "未确认")])
async def test_onebot_missing_session_and_ambiguous_error(whn, failure, expected):
    platform = SimpleNamespace(meta=lambda: SimpleNamespace(id="aiocqhttp", name="aiocqhttp"))
    whn.context.get_platform_inst = {"aiocqhttp": platform}.get
    await collect(whn.plugin, onebot("new private release"))
    send = whn.context.send_message = AsyncMock(return_value=False, side_effect=failure or None)
    item = onebot("")
    item.message_str = "whn test release"
    result = await reply(whn, item)
    assert expected in result and "平台已受理" not in result
    assert send.await_count == 1 and send.await_args.args[0] == "aiocqhttp:FriendMessage:10001"


async def test_dashboard_created_endpoint_is_not_owned_by_recipient(whn, page):
    whn.plugin._registry.create_private_endpoint(
        BOT, DASHBOARD_OWNER, "repo", f"{BOT}:FriendMessage:person", provider="github",
        ignore_senders=("whn-test",),
    )
    await whn.plugin._ensure_server_running()
    assert "没有您名下" in await reply(whn, command())
    row, = (await page())["endpoints"]
    result = (await page("test", row))["test"]
    assert result["state"] == "skipped" and "忽略名单" in result["message"]
    assert not whn.http.calls and not whn.context._sent_messages


async def test_multiple_configured_recipients_are_not_all_accepted(whn, page):
    await whn.create()
    record = next(iter(whn.plugin._registry._records.values()))
    record.targets.append(TargetAlias("work", f"{BOT}:GroupMessage:group-id"))
    whn.http.responses[GROUP + "/messages"] = (403, {"code": 304061})
    row, = (await page())["endpoints"]
    result = (await page("test", row))["test"]
    assert result["state"] == "uncertain" and "避免重复" in result["message"]
    assert len(whn.http.messages) == 2 and not whn.other.calls


async def test_omp_uses_group_policy_theme_and_duration(whn, group, page):
    row, = (await page())["endpoints"]
    group.server.set_min_completion_duration_seconds(61)
    assert "耗时低于" in await reply(whn, command("work"))
    group.server.set_min_completion_duration_seconds(60)
    group.adapter._allow_group_proactive_send = False
    assert "主动消息" in await reply(whn, command("work"))
    assert not group.html and not group.http.calls
    group.adapter._allow_group_proactive_send = True
    result = (await page("test", row))["test"]
    assert result["state"] == "accepted"
    assert 'data-theme="dark"' in group.html[0] and "测试通知" in group.html[0]
    assert "测试通知" in group.http.messages[0]["content"]
    assert (await page())["endpoints"][0]["delivery"] is None


@pytest.mark.parametrize("change", ["revoke", "move", "policy", "login"])
async def test_no_send_after_await_or_duplicate_while_in_flight(whn, page, group, change):
    row, = (await page())["endpoints"]
    group.http.block = UPLOAD
    task = asyncio.create_task(page("test", row, status=403 if change == "login" else 200))
    await asyncio.wait_for(group.http.entered.wait(), 2)
    try:
        assert "正在测试" in await reply(whn, command("work"))
        if change == "login":
            request.cookies.clear()
        elif change == "move":
            whn.plugin._registry.move_known_target(BOT, "person", "work", f"{BOT}:FriendMessage:person")
        elif change == "policy":
            await page("policy", row, policy={"types": ["failed"]})
        else:
            await reply(whn, event("revoke work"))
    finally:
        group.http.resume.set()
    result = await task
    if change != "login":
        assert result["test"]["state"] == "skipped"
    assert SEND not in group.http.paths and not whn.context._sent_messages


@pytest.mark.parametrize("provider", ["markdown", "opencode", "omp", "github"])
async def test_official_group_underscore_never_falls_through_to_truncated_session(whn, page, provider):
    whn.plugin._registry.create_private_endpoint(
        BOT, "person", "repo", f"{BOT}:GroupMessage:team_alpha", provider=provider,
    )
    await whn.plugin._ensure_server_running()
    path = "/v2/groups/team_alpha"
    whn.http.responses[path + "/bot_state"] = STATE
    row, = (await page())["endpoints"]
    result = (await page("test", row))["test"]
    if provider in ("omp", "github"):
        assert result["state"] == "accepted"
        assert whn.http.paths == [path + "/bot_state", path + "/messages"]
    else:
        assert result["state"] == "skipped" and "群标识" in result["message"]
        assert "群标识" in await reply(whn, command())
        assert not whn.http.calls
    assert not whn.context._sent_messages


async def test_onebot_isolated_group_is_not_an_official_openid(whn):
    platform = SimpleNamespace(meta=lambda: SimpleNamespace(id="aiocqhttp", name="aiocqhttp"))
    whn.context.get_platform_inst = {"aiocqhttp": platform}.get
    target = "aiocqhttp:GroupMessage:10001_20002"
    whn.plugin._registry.create_private_endpoint("aiocqhttp", "10001", "notes", target)
    await whn.plugin._ensure_server_running()
    item = onebot("")
    item.message_str = "whn test notes"
    assert "已交给 AstrBot" in await reply(whn, item)
    assert [umo for umo, _ in whn.context._sent_messages] == [target]


@pytest.mark.parametrize("stage", ["render", "github_lookup", "github_send", "astrbot_send"])
async def test_interactive_deadline_uses_actual_submission_boundary(whn, page, monkeypatch, stage):
    monkeypatch.setattr("astrbot_plugin_webhook_notifier.main._TEST_TIMEOUT_SECONDS", 0.1)
    entered = asyncio.Event()

    async def stalled(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    if stage.startswith("github"):
        await whn.create()
        whn.http.block = USER + ("/info" if stage == "github_lookup" else "/messages")
        entered = whn.http.entered
    else:
        if stage == "render":
            whn.config["render_mode"] = "html_image"
            whn.plugin.html_render = stalled
        else:
            whn.context.send_message = stalled
        await collect(whn.plugin, event("new private repo"))
    row, = (await page())["endpoints"]
    result = (await page("test", row))["test"]
    assert entered.is_set()
    if stage.endswith("_send"):
        assert result["state"] == "uncertain" and "避免重复" in result["message"]
    else:
        assert result["state"] == "failed" and "未提交消息" in result["message"]
        assert not whn.http.messages and not whn.context._sent_messages
    assert (await page())["endpoints"][0]["delivery"] is None


async def test_no_text_fallback_to_a_changed_route_after_render(whn):
    await collect(whn.plugin, event("new private notes"))
    whn.config.update(render_mode="html_image", fallback_to_text=True)
    await reload_plugin(whn)

    async def render(*args, **kwargs):
        whn.plugin._registry.move_known_target(BOT, "person", "notes", f"{BOT}:GroupMessage:group-id")
        raise ValueError("synthetic render failure")

    whn.plugin._server._html_render = render
    assert "已变更" in await reply(whn, command("notes"))
    assert not whn.context._sent_messages and not whn.http.calls
