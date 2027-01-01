from __future__ import annotations

import io
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from astrbot.api.event import MessageChain
from astrbot_plugin_webhook_notifier.core import (
    endpoint_sessions,
    github_avatar,
    registry,
)
from astrbot_plugin_webhook_notifier.core.endpoint_sessions import Session
from astrbot_plugin_webhook_notifier.core.models import TargetAlias
from astrbot_plugin_webhook_notifier.core.registry import (
    BIND_CURRENT_GROUP,
    PREBOUND_GROUP,
)

from .test_command_security import CommandEvent, assert_url_free, plugin as plugin
from .test_github_http import event

pytestmark = pytest.mark.asyncio
BOT = "test-bot"
OWNER = "person"
GROUP = f"{BOT}:GroupMessage:opaque-group-id"
LONG = "release-to-staging-and-integration-notifications-for-the-test-team"


def query(command, **kwargs):
    item = event("", bot=kwargs.pop("bot", BOT), **kwargs)
    item.message_str = "whn " + command
    item.chain_result = MessageChain
    return item


def create(app, name, *, bot=BOT, user=OWNER, target=GROUP, **kwargs):
    return app._registry.create_private_endpoint(bot, user, name, target, **kwargs)


@pytest.fixture
def cards(plugin, monkeypatch):
    app, context, _ = plugin
    platform = SimpleNamespace(
        meta=lambda: SimpleNamespace(name="qq_official"),
        appid="123",
        client_self_id="bot",
    )
    context.get_platform_inst = lambda bot: platform
    context.get_db = lambda: SimpleNamespace(get_umo_aliases=AsyncMock(return_value=[]))
    reader = SimpleNamespace(
        lookup=AsyncMock(
            return_value={
                "opaque-group-id": {"name": "构建 <测试> & 发布", "number": "123456789"}
            }
        )
    )
    context.service = SimpleNamespace(require=AsyncMock(return_value=reader))
    out = io.BytesIO()
    Image.new("RGB", (20, 20), "teal").save(out, "PNG")
    download = AsyncMock(return_value=out.getvalue())
    monkeypatch.setattr(github_avatar, "_download", download)
    app.html_render = AsyncMock(return_value=out.getvalue())
    return app, reader, download


async def images(app, item):
    app.html_render.reset_mock()
    results = [result async for result in app.status_short(item)]
    assert results and len(results) == app.html_render.await_count
    for result in results:
        assert isinstance(result, MessageChain) and not result.get_use_t2i()
        assert (
            len(result.chain) == 1
            and result.chain[0].file == app.html_render.return_value
        )
    return [call.args[1]["rendered_html"] for call in app.html_render.await_args_list]


@pytest.mark.parametrize("size", [0, 1, 5, 6, 7, 13])
async def test_image_only_counts_and_page_boundaries(cards, size):
    app, reader, download = cards
    names = [f"project-{n:02}" for n in range(size)]
    for name in names:
        create(app, name, provider="omp")
    item = query("list")
    pages = await images(app, item)
    assert not item.direct_summaries and not item.sent_chains
    assert [
        n for page in pages for n in re.findall(r'class="name">([^<]+)', page)
    ] == names
    assert len(pages) == max(1, (size + 5) // 6)
    for i, page in enumerate(pages, 1):
        assert f"我的入口 · {size}" in page and f"已启用 {size}" in page
        assert f"{i} / {len(pages)}" in page and f"Bot · {BOT}" in page
        assert "待验证 0" in page and "已暂停 0" in page
        assert "https:" not in page and "123456789" not in page and GROUP not in page
        if size:
            assert "群聊 · 构建 &lt;测试&gt; &amp; 发布 · 尾号 6789" in page
            assert "data:image/png;base64," in page
        else:
            assert "/whn private markdown work" in page
    if size:
        download.assert_awaited_once_with(
            "https://p.qlogo.cn/gh/123456789/123456789/100"
        )
        reader.lookup.assert_awaited_once_with(BOT, "123", ["opaque-group-id"])
    else:
        reader.lookup.assert_not_awaited()


async def test_status_separate_from_failure_and_long_name_detail(cards):
    app, _, _ = cards
    reg = app._registry
    record, token = create(app, LONG, provider="omp", theme="dark")
    reg.set_endpoint_policy(
        BOT, OWNER, LONG, {"types": ["failed"], "min_completion_duration_seconds": 30}
    )
    reg.delivery_slot(record).start("failed", "qq_rejected")
    create(app, "sleep", target=f"{BOT}:GroupMessage:unknown-group")
    reg.set_paused(BOT, OWNER, "sleep", paused=True)
    _, request, code, credential = reg.create_group_pending(
        BOT, OWNER, "waiting", BIND_CURRENT_GROUP, None
    )
    (listing,) = await images(app, query("list"))
    assert "已启用 1    待验证 1    已暂停 1" in listing
    assert LONG in listing and "投递失败" in listing and "验证后绑定" in listing
    assert "群聊 · #" in listing and "unknown-group" not in listing
    item = query("info " + LONG)
    (detail,) = await images(app, item)
    assert all(
        s in detail
        for s in (LONG, "创建时间", "深色", "聚焦", "30 秒", "通知类型", "QQ 拒绝发送")
    )
    assert not item.sent_chains and len(item.direct_summaries) == 1
    summary = item.direct_summaries[0].text
    assert f"Endpoint Path: {record.path}" in summary and "Plugin Page" in summary
    assert_url_free(summary)
    assert not item.direct_summaries[0].t2i
    for value in (
        request,
        code,
        credential,
        token,
        record.token_hash,
        record.path,
        "configured.example",
    ):
        assert value not in listing + detail


async def test_scoped_detail_and_text_list_never_resolve_hidden_targets(cards):
    app, reader, download = cards
    record, secret = create(
        app,
        "repo",
        provider="github",
        ignore_senders=("id:42",),
        ignore_sender_logins={"id:42": "author"},
    )
    for bot, user in [("other", OWNER), (BOT, "stranger")]:
        create(app, "repo", bot=bot, user=user, target=f"{bot}:GroupMessage:foreign")
        create(app, "hidden", bot=bot, user=user, target=f"{bot}:GroupMessage:foreign")
    create(app, "revoked")
    app._registry.revoke_endpoint_by_owner_name(BOT, OWNER, "revoked")
    rejected = [
        query("info " + name) for name in ("hidden", "absent", "revoked", "Repo")
    ]
    messages = []
    for item in rejected:
        (reply,) = [r async for r in app.status_short(item)]
        messages.append(reply.text)
        assert not item.direct_summaries and not item.sent_chains
    assert len(set(messages)) == 1 and "没有" in messages[0]
    for cmd in ("list", "list --text", "info repo", "token list"):
        guild = query(cmd)
        guild.message_obj.raw_message.author = SimpleNamespace(id=OWNER)
        for item in (query(cmd, group=True), guild):
            (reply,) = [r async for r in app.status_short(item)]
            assert (
                "repo" not in reply.text
                and not item.direct_summaries
                and not item.sent_chains
            )
    reader.lookup.assert_not_awaited()
    (reply,) = [r async for r in app.status_short(query("list --text"))]
    assert (
        "我的入口 · 1" in reply.text and "repo" in reply.text and "构建" in reply.text
    )
    download.assert_not_awaited()
    app.html_render.assert_not_awaited()
    item = query("info repo")
    (detail,) = await images(app, item)
    assert (
        "author（id:42）" in detail
        and "暂无投递记录" in detail
        and "降噪" not in detail
    )
    assert (
        secret not in detail
        and record.path not in detail
        and record.path in item.direct_summaries[0].text
    )
    assert all(
        call.args == (BOT, "123", ["opaque-group-id"])
        for call in reader.lookup.await_args_list
    )


@pytest.mark.parametrize("mode", ["text", "invalid", "exception"])
async def test_fallback_multiple_targets_and_untrusted_address(
    cards, mode, monkeypatch
):
    app, _, download = cards
    app.config["server"]["public_base_url"] = "https://unsafe.invalid/?key=private"
    record, _ = create(app, "multi", provider="omp")
    record.targets.append(TargetAlias("备用", f"{BOT}:FriendMessage:987654321"))
    monkeypatch.setattr(app._registry, "list_visible_by_owner", lambda *_, adapter: [record])
    monkeypatch.setattr(app._registry, "get_scoped", lambda *_, adapter: record)
    if mode == "text":
        app.config["render_mode"] = "text"
    elif mode == "invalid":
        app.html_render.return_value = b"<html>bad gateway</html>"
    else:
        app.html_render.side_effect = TimeoutError()
    for command in ("list", "info multi"):
        item = query(command)
        (result,) = [r async for r in app.status_short(item)]
        assert not result.t2i and "multi" in result.text and "构建" in result.text
        assert "私聊 · 备用" in result.text and "987654321" not in result.text
        assert record.path not in result.text and "unsafe" not in result.text
        if command.startswith("info"):
            (address,) = item.direct_summaries
            assert (
                record.path in address.text
                and "Plugin Page" in address.text
                and "unsafe" not in address.text
            )
            assert "暂无投递记录" in result.text and "卡片主题" in result.text
    if mode == "text":
        download.assert_not_awaited()
        app.html_render.assert_not_awaited()
    else:
        assert app.html_render.await_count == 2


async def test_private_address_failure_never_yields_address_or_exception(cards, caplog):
    app, _, _ = cards
    record, secret = create(app, "work")
    item = query("info work")
    item.send = AsyncMock(side_effect=RuntimeError(secret))
    image, note = [r async for r in app.status_short(item)]
    assert isinstance(image, MessageChain) and "路径发送未确认" in note.text
    item.send.assert_awaited_once()
    for value in (record.path, "configured.example", secret):
        assert value not in note.text + caplog.text


async def test_pasted_credential_in_alias_or_base_never_reaches_query(cards):
    app, _, _ = cards
    record, token = create(app, "work")
    app._sessions.recipients = AsyncMock(return_value={GROUP: Session(GROUP, token)})
    app.config["server"]["public_base_url"] = f"https://configured.example/{token}"
    item = query("info work")
    (page,) = await images(app, item)
    (address,) = item.direct_summaries
    assert record.path in address.text and "Plugin Page" in address.text
    assert token not in page + address.text and "群聊 · #" in page


async def test_partial_failure_does_not_repeat_first_page(cards):
    app, _, _ = cards
    for i in range(8):
        create(app, f"entry-{i}")
    app.html_render.side_effect = [app.html_render.return_value, TimeoutError()]
    image, text = [r async for r in app.status_short(query("list"))]
    assert isinstance(image, MessageChain) and "2 / 2" in text.text
    assert (
        "entry-5" not in text.text and "entry-6" in text.text and "entry-7" in text.text
    )


async def test_unverified_onebot_group_does_not_lookup_private_profile(cards):
    app, _, _ = cards
    app._sessions.recipients = AsyncMock()
    app._registry.create_group_pending(
        "aiocqhttp", "10001", "one", PREBOUND_GROUP, "123456789"
    )
    item = CommandEvent("whn list --text", private=True)
    (reply,) = [r async for r in app.status_short(item)]
    assert (
        "待验证 1" in reply.text
        and "尾号 6789" in reply.text
        and "123456789" not in reply.text
    )
    app._sessions.recipients.assert_not_awaited()


async def test_expired_creation_hidden_but_move_keeps_live_route(cards, monkeypatch):
    app, reader, _ = cards
    reg = app._registry
    current, _ = create(app, "keep")
    monkeypatch.setattr(registry, "PENDING_EXPIRY_SECONDS", -1)
    reg.create_group_pending(BOT, OWNER, "expired", BIND_CURRENT_GROUP, None)
    reg.move_endpoint(BOT, OWNER, "keep", "qq_official", "current")
    before = reg.list_by_owner(BOT, OWNER)
    item = query("info expired")
    (reply,) = [r async for r in app.status_short(item)]
    assert "没有" in reply.text and not item.direct_summaries
    reader.lookup.assert_not_awaited()
    app.html_render.assert_not_awaited()
    (listing,) = await images(app, query("list"))
    (text,) = [r async for r in app.status_short(query("list --text"))]
    for body in (listing, text.text):
        assert "我的入口 · 1" in body and "待验证 0" in body and "expired" not in body
        assert "keep" in body and "尾号 6789" in body
    item = query("info keep")
    (detail,) = await images(app, item)
    assert "尾号 6789" in detail and current.path in item.direct_summaries[0].text
    assert reg.list_by_owner(BOT, OWNER) == before


def onebot(command):
    item = CommandEvent("whn " + command, private=True)
    item.chain_result = MessageChain
    return item


async def test_onebot_github_info_shows_card_theme_and_ignore_rules(cards):
    app, _, _ = cards
    bot = "aiocqhttp"
    app.context.get_platform_inst(bot).meta = lambda: SimpleNamespace(name=bot)
    record, _ = create(
        app, "repo", bot=bot, user="10001", target=f"{bot}:GroupMessage:20002",
        provider="github", github_adapter=bot, theme="dark", ignore_senders=("id:42",),
    )
    (detail,) = await images(app, onebot("info repo"))
    assert "深色" in detail and "id:42" in detail
    assert "降噪" not in detail and "通知类型" not in detail and record.path not in detail


async def test_onebot_no_isolated_alias_and_mask_only_legacy_card_name(
    cards, monkeypatch
):
    app, _, _ = cards
    bot, user = "aiocqhttp", "10001"
    app.context.get_platform_inst(bot).meta = lambda: SimpleNamespace(name=bot)
    prefix = f"{bot}:GroupMessage:"
    number = "123456789"
    legacy = f"group_{number}"
    record, _ = create(app, legacy, bot=bot, user=user, target=prefix + number)
    create(app, "release_20261221", bot=bot, user=user, target=prefix + "555555555")
    create(
        app, "group_20261221_dev", bot=bot, user=user, target=prefix + "88888_444444444"
    )
    alias = SimpleNamespace(
        umo=prefix + "88888_" + number, user_alias="其他成员备注", auto_name=""
    )
    db = SimpleNamespace(
        get_umo_aliases=AsyncMock(
            return_value=[
                SimpleNamespace(umo=prefix + n, auto_name="同名群", user_alias="")
                for n in [number, "555555555", "444444444"]
            ]
        )
    )
    app.context.get_db = lambda: db

    async def isolated(db, groups):
        yield alias

    monkeypatch.setattr(endpoint_sessions, "_isolated_aliases", isolated)
    dashboard = await app._sessions.recipients({prefix + number})
    assert dashboard[prefix + number].name == "其他成员备注"
    (listing,) = await images(app, onebot("list"))
    (text,) = [r async for r in app.status_short(onebot("list --text"))]
    item = onebot("info " + legacy)
    (detail,) = await images(app, item)
    for body in (listing, detail, text.text):
        assert "其他成员备注" not in body and "同名群 · 尾号 6789" in body
    for body in (listing, detail):
        assert number not in body and "group_…6789" in body
    assert "同名群 · 尾号 5555" in listing and "同名群 · 尾号 4444" in listing
    assert "release_20261221" in listing and "group_20261221_dev" in listing
    assert all(
        "88888_" not in route
        for call in db.get_umo_aliases.await_args_list
        for route in call.args[0]
    )
    assert legacy in text.text and record.path in item.direct_summaries[0].text


async def test_official_unmapped_names_use_distinct_stable_route_markers(cards):
    app, reader, _ = cards
    reader.lookup.return_value = {}
    routes = [
        f"{BOT}:GroupMessage:{identifier}" for identifier in ("123456789", "team_b")
    ]
    app.context.get_db = lambda: SimpleNamespace(
        get_umo_aliases=AsyncMock(
            return_value=[
                SimpleNamespace(umo=route, user_alias="测试群", auto_name="")
                for route in routes
            ]
        )
    )
    for i, route in enumerate(routes):
        create(app, f"group_{i}", target=route)
    (listing,) = await images(app, query("list"))
    markers = re.findall(r"测试群 · #[0-9a-f]{6}", listing)
    assert len(set(markers)) == 2 and "尾号" not in listing
    for i, marker in enumerate(markers):
        (detail,) = await images(app, query(f"info group_{i}"))
        assert marker in detail


async def test_unclaimed_legacy_is_not_counted_as_enabled(cards):
    app, _, _ = cards
    create(app, "legacy")
    next(iter(app._registry._records.values())).token_hash = ""
    (listing,) = await images(app, query("list"))
    (text,) = [r async for r in app.status_short(query("list --text"))]
    for body in (listing, text.text):
        assert "已启用 0" in body and "未领凭据 1" in body
    (detail,) = await images(app, query("info legacy"))
    assert "未领凭据" in detail and "token rotate" in detail and "已启用" not in detail


async def test_untrusted_avatar_and_profile_outage(cards):
    app, _, download = cards
    create(app, "repo")
    app._sessions.recipients = AsyncMock(
        return_value={GROUP: Session(GROUP, "测试", "https://unsafe.invalid/a")}
    )
    (page,) = await images(app, query("list"))
    assert 'class="avatar">测<' in page and "unsafe.invalid" not in page
    download.assert_not_awaited()
    app._sessions.recipients.side_effect = RuntimeError("private detail")
    (page,) = await images(app, query("list"))
    assert "群聊 · #" in page and "private detail" not in page and GROUP not in page
