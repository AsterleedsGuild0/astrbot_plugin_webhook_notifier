from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from .group_creation import delivered_group
from .test_command_security import (
    CommandEvent,
    assert_url_free,
    collect,
    plugin as plugin,
    sent_credential,
    verification_code,
)
from .test_github_http import event
from astrbot_plugin_webhook_notifier import main
from astrbot_plugin_webhook_notifier.core import registry
from astrbot_plugin_webhook_notifier.core.daily import DailyUsage
from astrbot_plugin_webhook_notifier.core.security import hash_token

pytestmark = pytest.mark.asyncio


async def test_daily_query_private_owner_and_date(plugin):
    app, _, root = plugin
    app._daily = DailyUsage(root)
    record, _ = app._registry.create_private_endpoint("first", "person", "work", "first:FriendMessage:person", provider="omp")

    async def query(args, **kwargs):
        item = event("", **({"bot": "first", "user": "person"} | kwargs))
        item.message_str = "whn daily " + args
        (reply,) = await collect(app, item)
        return reply.text

    assert "暂无" in await query("work")
    now = datetime.now(app._display_context.timezone)
    yesterday = now.date() - timedelta(days=1)
    app._daily.save(record, {
        "event": "omp.daily_usage", "version": 1, "device": "Desktop", "timezone": "Asia/Shanghai",
        "observedAt": now.isoformat(), "latestAt": now.isoformat(),
        "days": [{"day": yesterday.isoformat(), "requests": 2, "totalTokens": 12, "costUsd": None}],
    }, now, "Asia/Shanghai")
    assert "Desktop" in await query("work yesterday")
    assert now.date().isoformat() in await query("work")
    assert "用法" in await query("work tomorrow")
    for scope in ({"user": "other"}, {"bot": "second"}, {"group": True}):
        assert "Desktop" not in await query("work yesterday", **scope)


@pytest.mark.parametrize("kind", ["private", "group"])
async def test_short_github_binds_numeric_onebot_session(plugin, kind):
    app, _, _ = plugin
    command = "private github repo" if kind == "private" else "group github 20002 repo"
    item = CommandEvent("whn " + command, private=True)
    (summary,) = await collect(app, item)
    assert sent_credential(item).startswith("GitHub Secret: ")
    assert "light" in summary.text
    assert "Endpoint Path: u/" in summary.text and "Plugin Page" in summary.text
    assert_url_free(summary.text)
    assert_url_free(sent_credential(item))
    if kind == "group":
        code = verification_code(summary.text)
        verify = CommandEvent("whn verify " + code, private=False, group_id="20002")
        (reply,) = await collect(app, verify)
        assert "验证成功" in reply.text
    else:
        assert "enable_private_notifications" in summary.text
    record = app._registry.get_scoped("aiocqhttp", "10001", "repo")
    assert record.github_adapter == "aiocqhttp"
    assert record.targets[0].umo == (item.unified_msg_origin if kind == "private" else verify.unified_msg_origin)
    app.config["render_mode"] = "text"
    detail = CommandEvent("whn info repo", private=True)
    replies = await collect(app, detail)
    assert any(f"Endpoint Path: {record.path}" in r.text and "Plugin Page" in r.text for r in replies)
    assert not detail.sent_chains
    for result in replies:
        assert_url_free(result.text)


async def test_same_name_management_and_exact_arguments(plugin):
    app, _, _ = plugin

    async def run(command, bot="first", user="person", group=False):
        item = event("", bot=bot, user=user, group=group)
        item.message_str = "whn " + command
        (reply,) = await collect(app, item)
        if group:
            assert not item.sent_chains and not item.direct_summaries
        return reply.text

    for command in [
        "private omp",
        "private omp .demo",
        "private omp demo extra",
        "private unknown demo",
        "group github 123 demo",
    ]:
        await run(command)
    await run("group github demo", group=True)
    assert not app._registry.list_visible_by_owner("first", "person")
    for bot in ("first", "second"):
        assert "创建成功" in await run("private omp demo", bot)
    first = app._registry.get_scoped("first", "person", "demo")
    second = app._registry.get_scoped("second", "person", "demo")
    listing = await run("list")
    assert "demo" in listing and "已启用" in listing
    assert first.path not in listing and second.path not in listing
    assert "已暂停" in await run("pause demo")
    assert "已恢复" in await run("resume demo")
    assert "已改名" in await run("rename demo team")
    await run("delete team extra")
    await run("delete team", user="other")
    await run("delete team", group=True)
    assert first.path in await run("token list")
    assert "team" in await run("list --text")
    assert "已永久删除" in await run("delete team")
    assert "还没有入口" in await run("list")
    assert app._registry.get_scoped("second", "person", "demo") == second


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://hooks.example/path",
        "https://127.0.0.1/",
        "https://user:pw@hooks.example",
        "https://[broken",
        "https://hooks.example/?key=hidden",
        "https://hooks.example/#frag",
    ],
)
async def test_no_trusted_public_address(plugin, url):
    app, _, _ = plugin
    app.config["server"]["public_base_url"] = url
    item = CommandEvent("whn private markdown demo", private=True)
    (reply,) = await collect(app, item)
    assert "Plugin Page" in reply.text and "Endpoint Path: u/" in reply.text
    assert "://" not in reply.text and "hidden" not in reply.text


async def test_short_code_collision_and_attempt_window(plugin, monkeypatch, caplog):
    app, _, root = plugin
    codes = iter(["ABCDEFGH", "ABCDEFGH", "JKLMNP23"])
    monkeypatch.setattr(registry, "generate_verification_code", lambda: next(codes))
    monkeypatch.setattr(main, "time", SimpleNamespace(monotonic=lambda: 100))
    for name, code in [("one", "ABCDEFGH"), ("two", "JKLMNP23")]:
        item = CommandEvent(f"whn group omp 20002 {name}", private=True)
        assert not [out async for out in app.status_short(item)]
        assert verification_code(item.direct_summaries[0].text) == code
        assert code not in (root / registry.REGISTRY_FILENAME).read_text()
        assert code not in caplog.text

    async def verify(code, group="20002"):
        item = CommandEvent(f"whn verify {code}", private=False, group_id=group)
        (reply,) = await collect(app, item)
        assert not item.sent_chains and code not in reply.text
        return reply.text

    for wrong in ("ABCDEFＧH", "ABCDEF0H", "ABCDEFGJ", "ABCDEFGK", "ABCDEFGM"):
        assert "成功" not in await verify(wrong)
    assert "尝试过多" in await verify("abcdefgh")
    assert "目标群" in await verify("abcdefgh", "30003")
    monkeypatch.setattr(main, "time", SimpleNamespace(monotonic=lambda: 161))
    assert "已生效" in await verify("abcdefgh")
    assert "不存在" in await verify("ABCDEFGH")
    assert "已生效" in await verify("jklmnp23")


async def test_inflight_six_digit_legacy_code_and_ambiguous_short_code(
    plugin, monkeypatch
):
    app, _, root = plugin
    with monkeypatch.context() as patch:
        patch.setattr(registry, "generate_verification_code", lambda: "a01def")
        _, request, code = delivered_group(
            app._registry, "aiocqhttp", "10001", "old", "20002"
        )
    app._registry = registry.EndpointRegistry(root)
    old = CommandEvent(f"whn token verify {request} {code}", private=False)
    assert "已生效" in (await collect(app, old))[0].text

    for name in ("one", "two"):
        delivered_group(app._registry, "aiocqhttp", "10001", name, "20002")
    path = root / registry.REGISTRY_FILENAME
    snapshot = json.loads(path.read_text())
    for pending in snapshot["pending"].values():
        pending["code_hash"] = hash_token(
            app._registry.server_secret, f"pending:{pending['request_id']}:ABCDEFGH"
        )
    path.write_text(json.dumps(snapshot))
    app._registry = registry.EndpointRegistry(root)
    ambiguous = CommandEvent("whn verify ABCDEFGH", private=False)
    assert "不存在" in (await collect(app, ambiguous))[0].text
    assert all(
        not app._registry.get_scoped("aiocqhttp", "10001", name).targets
        for name in ("one", "two")
    )
