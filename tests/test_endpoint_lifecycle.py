"""Dashboard lifecycle against the registered page API, disk registry and loopback server."""

import asyncio
from copy import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot.api.web import request

from astrbot_plugin_webhook_notifier.core import endpoint_sessions, registry
from astrbot_plugin_webhook_notifier.core.registry import RegistryPersistenceError
from .test_endpoint_move import apply, official, onebot, reload_plugin, reply
from .test_endpoint_page import page as page
from .test_github_http import BOT, event, raw, signed, whn as whn
from .test_github_qq import GROUP, STATE, USER
from .test_omp_v2 import envelope

pytestmark = pytest.mark.asyncio


@pytest.fixture
def directory(whn):
    first, second = (whn.context.get_platform_inst(bot) for bot in (BOT, "other"))
    for adapter in (first, second):
        adapter.client_self_id = adapter.meta().id
        adapter.config = {"enable_guild_direct_message": False}
    first._session_scene.update({"person": "friend", "group-id": "group", "team": "group", "news": "channel"})
    second._session_scene.update({"team": "group"})
    whn.context.platform_manager = SimpleNamespace(platform_insts=[first, second])
    aliases = [SimpleNamespace(umo=f"{BOT}:GroupMessage:{group}", user_alias="工作群", auto_name="原名")
               for group in ("group-id", "team")]
    db = SimpleNamespace(get_umo_aliases=AsyncMock(return_value=aliases))
    whn.context.get_db = lambda: db
    return first


async def keys(page, bot=BOT):
    return {s['id']: s['key'] for s in (await page('sessions', bot=bot))['sessions']}


async def github(app, url, secret, delivery, status, expected=()):
    body = raw()
    app.http.calls.clear()
    headers = {"X-GitHub-Event": "issue_comment", "X-GitHub-Delivery": delivery,
               "X-Hub-Signature-256": signed(body, secret), "Content-Type": "application/json"}
    async with app.session.post(url, headers=headers, data=body) as response:
        assert response.status == status
    await app.drain()
    assert app.http.paths == list(expected)
    assert not app.other.calls


async def test_group_github_creation_ownership_secrets_and_platform_policy(whn, page, directory, caplog):
    assert not (await page())["endpoints"]
    options = await keys(page)
    new = await page("create", provider="github", name="repo", bot=BOT, owner="person",
                     ignored=["me"], target=options["group-id"])
    row, = new["endpoints"]
    secret = new["issued"]["credential"]
    assert row["owner"] == "Dashboard" and row["targets"][0]["key"] == options["group-id"]
    assert row["ignored"] == [{"login": "Me", "id": "102"}]
    assert "不存在" in await reply(whn, event("delete repo"))
    assert "不存在" in await reply(whn, event("rotate repo", user="group-id"))
    await github(whn, row["url"], secret, "initial", 202, [GROUP + "/bot_state", GROUP + "/messages"])
    directory._allow_group_proactive_send = False
    await github(whn, row["url"], secret, "off", 202)
    directory._allow_group_proactive_send = True
    moved, = (await page("move", row, value=options["person"]))["endpoints"]
    assert moved["ignored"] == row["ignored"] and moved["url"] == row["url"]
    await reload_plugin(whn)
    paths = [USER + "/info", USER + "/messages"]
    await github(whn, row["url"], secret, "private", 202, paths)
    rotated = await page("rotate", moved)
    replacement = rotated["issued"]["credential"]
    await page("rotate", moved, status=409)
    await github(whn, row["url"], secret, "old", 401)
    await github(whn, row["url"], replacement, "new", 202, paths)
    for value in (secret, replacement):
        assert value not in str(await page()) + str(rotated["endpoints"]) + caplog.text
        assert not any(value.encode() in p.read_bytes() for p in whn.path.rglob('*') if p.is_file())


async def test_private_omp_auto_name_move_reload_and_rotate(whn, page, directory, caplog):
    options = await keys(page)
    new = await page("create", bot=BOT, provider="omp", theme="dark", target=options["person"])
    row, = new["endpoints"]
    token, address = new["issued"]["credential"], row["url"]
    assert row["name"] and row["owner"] == "Dashboard"
    assert "不存在" in await reply(whn, event("delete " + row["name"]))
    whn.http.responses["/v2/groups/team/bot_state"] = STATE

    async def send(number, value, target, status=200):
        whn.http.calls.clear()
        whn.context.clear_sent()
        async with whn.session.post(address, headers={"Authorization": f"Bearer {value}"},
                                    json={**envelope(), "id": f"{number:032x}"}) as response:
            assert response.status == status
        assert [u for u, _ in whn.context._sent_messages] == ([f"{BOT}:FriendMessage:person"] if target == "person" else [])
        assert whn.http.paths == ([f"/v2/groups/{target}/{part}" for part in ("bot_state", "messages")]
                                  if target in ("team", "group-id") else [])

    await send(1, token, "person")
    for number, target in enumerate(("group-id", "team", "person"), 2):
        await page("move", row, value=options[target])
        await reload_plugin(whn)
        row, = (await page())["endpoints"]
        assert row["url"] == address and row["theme"] == "dark" and row["targets"][0]["key"] == options[target]
        await send(number, token, target)
    replacement = (await page("rotate", row))["issued"]["credential"]
    await send(5, token, None, 401)
    await send(6, replacement, "person")
    for value in (token, replacement):
        assert value not in caplog.text + str(await page())


def replace_adapter(whn, previous):
    replacement = copy(previous)
    replacement.client_self_id = "replacement"
    client = copy(previous.get_client())
    replacement.get_client = lambda: client
    platforms = whn.context.platform_manager.platform_insts
    platforms[platforms.index(previous)] = replacement
    whn.context.get_platform_inst = {p.meta().id: p for p in platforms}.get
    return replacement


@pytest.mark.parametrize("streaming", [False, True])
async def test_official_known_sessions_bot_boundary_alias_and_guild_dm(whn, page, directory, streaming):
    async def observe(item):
        if streaming:
            await whn.plugin.remember_llm_session(item, object())
        else:
            await whn.plugin.remember_session(item)
    directory.config["enable_guild_direct_message"] = True
    directory._session_scene["guild-dm"] = "friend"
    dm = event("status", user="guild-dm")
    dm.bot = directory.get_client()
    dm.message_obj.raw_message.author = SimpleNamespace(id="guild-dm")
    await observe(dm)
    assert set(await keys(page)) == {"group-id", "team"}
    c2c = event("status")
    c2c.bot = directory.get_client()
    c2c.get_sender_name = lambda: "日常助手"
    await observe(c2c)
    sessions = (await page("sessions"))["sessions"]
    assert {s["id"]: s["name"] for s in sessions} == {"team": "工作群", "group-id": "工作群", "person": "日常助手"}
    first, second = await keys(page), await keys(page, "other")
    assert first["team"] != second["team"] and set(second) == {"team"}
    await page("create", provider="github", bot="other", target=first["team"], status=400)
    await page("create", provider="github", bot=BOT, target=f"{BOT}:GroupMessage:team", status=400)
    await page("create", provider="omp", bot=BOT, ignored=["me"], target=first["team"], status=400)
    await page("create", provider="github", bot=BOT, theme="dark", target=first["team"], status=400)
    await page("create", provider="github", bot=BOT, ignored=["@invalid"], target=first["team"], status=400)
    replacement = replace_adapter(whn, directory)
    replacement._session_scene = {"person": "friend"}
    await observe(c2c)
    assert "person" not in await keys(page)
    await page("create", provider="markdown", bot=BOT, target=first["person"], status=400)
    assert not (await page())["endpoints"] and not whn.lookups
    fresh = event("status")
    fresh.bot = replacement.get_client()
    fresh.get_sender_name = lambda: "新实例联系人"
    await observe(fresh)
    await observe(c2c)
    current, = (await page("sessions"))["sessions"]
    assert current["key"] == first["person"] and current["name"] == "新实例联系人"


async def test_official_group_bridge_keeps_same_name_selection_and_delivery_scoped(whn, page, directory):
    original = await keys(page)
    directory.appid = "app-a"
    whn.context.get_platform_inst("other").appid = "app-b"
    numbers = {"group-id": "10001", "team": "10002"}

    async def lookup(bot, appid, ids):
        if (bot, appid) != (BOT, "app-a"):
            return {}
        assert set(ids) <= numbers.keys()
        return {key: {"number": value, "name": "平台群名", "avatar": "https://example.invalid/untrusted"}
                for key, value in {**numbers, "unlisted": "10003", "person": "10004"}.items()}

    reader = SimpleNamespace(lookup=AsyncMock(side_effect=lookup))
    whn.context.service = SimpleNamespace(require=AsyncMock(return_value=reader))
    choices = {s["id"]: s for s in (await page("sessions", bot=BOT))["sessions"]}
    assert {key: value["key"] for key, value in choices.items()} == original
    whn.context.service.require.assert_awaited_once_with(
        plugin_id="asterleedsguild0/astrbot_plugin_qq_group_bridge", service_id="group-profiles", timeout=0,
    )
    assert set(reader.lookup.await_args.args[2]) == numbers.keys()
    for key, number in numbers.items():
        assert choices[key]["name"] == "工作群"
        assert choices[key]["group_number"] == number
        assert choices[key]["avatar"] == f"https://p.qlogo.cn/gh/{number}/{number}/100"
    assert "group_number" not in choices["person"]
    assert "group_number" not in (await page("sessions", bot="other"))["sessions"][0]
    await page("create", bot=BOT, name="sample", provider="github", target="10001", status=400)
    created = await page("create", bot=BOT, name="sample", provider="github", target=original["group-id"])
    row, = created["endpoints"]
    reader.lookup.reset_mock()
    secret = created["issued"]["credential"]
    await github(whn, row["url"], secret, "mapped", 202, [GROUP + "/bot_state", GROUP + "/messages"])
    reader.lookup.assert_not_awaited()
    displayed, = (await page())["endpoints"]
    assert displayed["targets"][0]["group_number"] == numbers["group-id"]
    assert displayed["revision"] == row["revision"]
    moved, = (await page("move", displayed, value=original["team"]))["endpoints"]
    assert moved["url"] == row["url"] and moved["owner"] == row["owner"]
    whn.http.responses["/v2/groups/team/bot_state"] = STATE
    whn.context.get_db().get_umo_aliases.return_value = []
    target = (await page())["endpoints"][0]["targets"][0]
    assert (target["name"], target["group_number"], target["id"]) == ("平台群名", "10002", "team")
    directory.appid = "changed"
    assert "group_number" not in (await page())["endpoints"][0]["targets"][0]
    del whn.context.service
    await github(whn, row["url"], secret, "moved", 202, ["/v2/groups/team/bot_state", "/v2/groups/team/messages"])


async def test_slow_official_instance_does_not_hide_another_bots_group(whn, page, directory):
    directory.appid = "app-a"
    whn.context.get_platform_inst("other").appid = "app-b"
    for bot in (BOT, "other"):
        await page("create", bot=bot, provider="github", name="sample", target=(await keys(page, bot))["team"])
    before = {row["bot"]: row for row in (await page())["endpoints"]}
    cancelled = asyncio.Event()

    async def lookup(bot, appid, ids):
        if bot == "other":
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return {"team": {"number": "10002", "name": "测试群"}}

    whn.context.service = SimpleNamespace(require=AsyncMock(return_value=SimpleNamespace(lookup=lookup)))
    async with asyncio.timeout(3):
        after = {row["bot"]: row for row in (await page())["endpoints"]}
    assert cancelled.is_set()
    assert after["other"] == before["other"]
    target = after[BOT]["targets"][0]
    assert target["group_number"] == "10002" and target["key"] == before[BOT]["targets"][0]["key"]
    for key in ("owner", "revision", "url"):
        assert after[BOT][key] == before[BOT][key]


@pytest.mark.parametrize("failure", ["missing", "unloaded", "empty", "invalid", "replaced"])
async def test_optional_bridge_failure_preserves_choices_and_original_umo(whn, page, directory, failure):
    directory.appid = "app-a"
    original = (await page("sessions", bot=BOT))["sessions"]

    async def lookup(*args):
        if failure == "unloaded":
            raise RuntimeError("service unloaded")
        if failure == "replaced":
            directory.appid = "another-app"
            return {"team": {"number": "10001"}}
        if failure == "invalid":
            return {"team": {"number": "not-a-number", "avatar": "https://example.invalid/"}}
        return {}

    require = AsyncMock(return_value=SimpleNamespace(lookup=lookup))
    if failure == "missing":
        require.side_effect = RuntimeError("service missing")
    whn.context.service = SimpleNamespace(require=require)
    assert (await page("sessions", bot=BOT))["sessions"] == original
    chosen = next(s for s in original if s["id"] == "group-id")
    created = await page("create", bot=BOT, provider="github", target=chosen["key"])
    row, = created["endpoints"]
    await github(whn, row["url"], created["issued"]["credential"], "fallback", 202,
                 [GROUP + "/bot_state", GROUP + "/messages"])


async def test_dashboard_recipient_names_use_full_umo_and_refresh_in_one_batch(whn, page, directory):
    await whn.create()
    await whn.create(bot="other")
    await whn.create(name="second")
    db = whn.context.get_db()
    alias = SimpleNamespace(umo=f"{BOT}:FriendMessage:person", user_alias="测试用户", auto_name="旧名字")
    db.get_umo_aliases.return_value = [
        alias, SimpleNamespace(umo=f"{BOT}:GroupMessage:person", user_alias="同号群", auto_name=None),
        SimpleNamespace(umo="other:FriendMessage:person", user_alias=None, auto_name="另一个实例"),
    ]
    rows = (await page())["endpoints"]
    assert {(r["bot"], r["targets"][0]["name"]) for r in rows} == {(BOT, "测试用户"), ("other", "另一个实例")}
    assert db.get_umo_aliases.await_count == 1
    assert set(db.get_umo_aliases.await_args.args[0]) == {alias.umo, "other:FriendMessage:person"}
    alias.user_alias = "已改名"
    current = next(row for row in (await page())["endpoints"] if row["bot"] == BOT)
    assert current["targets"][0]["name"] == "已改名"
    assert current["owner"] == "person"
    alias.user_alias = alias.auto_name = "person"
    assert not next(row for row in (await page())["endpoints"] if row["bot"] == BOT)["targets"][0]["name"]


@pytest.mark.parametrize("source,allowed", [
    ("https://thirdqq.qlogo.cn/qqapp/123/person/640", True),
    ("https://thirdqq.qlogo.cn/qqapp/123/another/640", False),
    ("https://thirdqq.qlogo.cn/qqapp/456/person/640", False),
    ("https://thirdqq.qlogo.cn/qqapp/123/person/640?key=private", False),
    ("https://thirdqq.qlogo.cn.evil.invalid/qqapp/123/person/640", False),
    ("https://thirdqq.qlogo.cn/bqqthird?key=private&s=640", False),
])
async def test_official_avatar_is_bound_to_event_user_and_application(whn, page, directory, source, allowed):
    directory.appid = "123"
    directory._session_scene["10001"] = "group"
    item = event("status")
    item.bot = directory.get_client()
    item.get_sender_name = lambda: "联系人"
    item.message_obj.raw_message.raw_data["author"]["avatar"] = source
    await whn.plugin.remember_session(item)
    sessions = {s["id"]: s for s in (await page("sessions"))["sessions"]}
    assert sessions["person"]["avatar"] == (source if allowed else "")
    assert not sessions["10001"]["avatar"]
    await whn.create()
    await whn.create(bot="other")
    recipients = {r["bot"]: r["targets"][0] for r in (await page())["endpoints"]}
    assert recipients[BOT]["avatar"] == sessions["person"]["avatar"]
    assert recipients[BOT]["name"] == "联系人" and not recipients["other"]["name"]
    assert not recipients["other"]["avatar"]


@pytest.mark.parametrize("payload", [
    None, {}, {"author": None}, {"author": []}, {"author": {"user_openid": "person"}},
    {"author": {"avatar": "https://thirdqq.qlogo.cn/qqapp/123/person/640"}},
    {"author": {"user_openid": "other", "avatar": "https://thirdqq.qlogo.cn/qqapp/123/person/640"}},
])
async def test_official_avatar_requires_matching_raw_author(whn, page, directory, payload):
    directory.appid = "123"
    item = event("status")
    item.bot = directory.get_client()
    item.get_sender_name = lambda: "联系人"
    raw = item.message_obj.raw_message
    source = "https://thirdqq.qlogo.cn/qqapp/123/person/640"
    raw.raw_data["author"]["avatar"] = source
    await whn.plugin.remember_session(item)
    # Newer adapters also expose a parsed avatar. It must not bypass the raw identity check.
    raw.author.avatar = source
    raw.raw_data = payload
    await whn.plugin.remember_session(item)
    contact = next(s for s in (await page("sessions"))["sessions"] if s["id"] == "person")
    assert contact["name"] == "联系人" and not contact["avatar"]


@pytest.fixture
def onebot_sessions(whn, monkeypatch):
    client = SimpleNamespace()
    platform = SimpleNamespace(client_self_id="instance", get_client=lambda: client,
                               meta=lambda: SimpleNamespace(id="aiocqhttp", name="aiocqhttp"))
    whn.context.platform_manager = SimpleNamespace(platform_insts=[platform])
    whn.context.get_platform_inst = {"aiocqhttp": platform}.get
    db = SimpleNamespace(get_umo_aliases=AsyncMock(return_value=[]))
    whn.context.get_db = lambda: db
    umos = set()
    monkeypatch.setattr(endpoint_sessions, "_onebot_umos", AsyncMock(return_value=umos))
    return platform, db, umos


async def test_onebot_github_dashboard_create_move_and_adapter_replacement(whn, page, onebot_sessions):
    platform, _, umos = onebot_sessions
    bot = platform.meta().id
    umos.update({f"{bot}:GroupMessage:10001_222", f"{bot}:FriendMessage:10001"})
    choices = await keys(page, bot)
    params = dict(bot=bot, provider="github", name="repo", theme="dark", ignored=["me"], target=choices["222"])
    await page("create", **params, github_adapter="qq_official", status=409)
    await page("create", bot=bot, provider="github", target=choices["222"], status=409)
    assert not (await page())["endpoints"]
    created = await page("create", **params, github_adapter="aiocqhttp")
    row, = created["endpoints"]
    assert row["github_adapter"] == "aiocqhttp" and row["targets"][0]["id"] == "222"
    assert row["ignored"] == [{"login": "Me", "id": "102"}]
    assert row["theme"] == "dark" and "theme" in row["actions"]
    assert "policy" not in row["actions"]
    row, = (await page("theme", row, value="light"))["endpoints"]
    row, = (await page("move", row, value=choices["10001"]))["endpoints"]
    assert row["theme"] == "light" and row["targets"][0]["kind"] == "private"
    replacement = replace_adapter(whn, platform)
    replacement.meta = lambda: SimpleNamespace(id=bot, name="qq_official")
    replacement._session_scene = {"222": "group"}
    replacement.config = {}
    whn.context.get_db().get_umo_aliases.return_value = [
        SimpleNamespace(umo=f"{bot}:FriendMessage:10001", user_alias="其他账号", auto_name=None),
    ]
    listed, = (await page())["endpoints"]
    assert not listed["targets"][0]["name"]
    await page("move", row, value=choices["222"], status=409)
    result = (await page("test", row))["test"]
    assert result["state"] == "skipped" and "变更" in result["message"]
    assert not whn.http.calls and not whn.context._sent_messages


async def test_official_history_cannot_supply_onebot_targets_or_aliases_after_reload(whn, page, onebot_sessions):
    platform, db, umos = onebot_sessions
    bot = platform.meta().id
    private = f"{bot}:FriendMessage:10001"
    group = f"{bot}:GroupMessage:10001_222"
    umos.update({private, group})
    old = await keys(page, bot)
    whn.plugin._registry.create_private_endpoint(bot, "owner", "old", group, provider="github")
    await reload_plugin(whn)
    db.get_umo_aliases.return_value = [
        SimpleNamespace(umo=umo, user_alias="旧官方别名", auto_name=None) for umo in umos
    ]
    assert not await keys(page, bot)
    params = dict(bot=bot, provider="github", github_adapter="aiocqhttp", name="new")
    for key in old.values():
        await page("create", **params, target=key, status=400)
    message = onebot("status")
    message.bot = platform.get_client()
    message.get_sender_name = lambda: "当前好友"
    await whn.plugin.remember_session(message)
    contact, = (await page("sessions", bot=bot))["sessions"]
    assert contact["id"] == "10001" and contact["name"] == "当前好友"
    await page("create", **params, target=contact["key"])
    row = next(r for r in (await page())["endpoints"] if r["name"] == "new")
    assert row["targets"][0]["name"] == "当前好友"
    await page("move", row, value=old["222"], status=400)
    group_message = onebot("status", group="222")
    group_message.bot = platform.get_client()
    group_message.message_obj = SimpleNamespace(group=SimpleNamespace(group_name="当前群"))
    await whn.plugin.remember_session(group_message)
    await page("move", row, value=(await keys(page, bot))["222"])
    moved = next(r for r in (await page())["endpoints"] if r["name"] == "new")
    assert moved["targets"][0]["name"] == "当前群"


async def test_onebot_isolated_groups_share_one_route_and_keep_real_alias(page, onebot_sessions):
    _, db, umos = onebot_sessions
    bot = "aiocqhttp"
    group = bot + ":GroupMessage:"
    private = bot + ":FriendMessage:"
    umos.update(group + value for value in (
        "10001_222", "10002_222", "333", "10003_333", "junk_444", "_555", "1_2_666",
        "0_777", "888_", "123_0", "01_999", "123_456:a", "123_-456", "12_３４",
    ))
    umos.update({private + "10001_222", private + "222", "other:GroupMessage:123_444"})
    db.get_umo_aliases.return_value = [
        SimpleNamespace(umo=group + "10001_222", user_alias="项目组", auto_name=None),
        SimpleNamespace(umo=group + "10002_222", user_alias=None, auto_name="旧群名"),
        SimpleNamespace(umo=group + "333", user_alias="讨论组", auto_name=None),
        SimpleNamespace(umo=group + "10003_333", user_alias="个人别名", auto_name=None),
    ]
    rows = (await page("sessions"))["sessions"]
    assert {(s["kind"], s["id"], s["name"]) for s in rows} == {
        ("group", "222", "项目组"), ("group", "333", "讨论组"), ("private", "222", ""),
    }
    assert len(rows) == 3
    targets = {(s["kind"], s["id"]): s["key"] for s in rows}
    first = targets["group", "222"]
    row, = (await page("create", bot=bot, provider="omp", target=first))["endpoints"]
    assert row["targets"][0]["key"] == first
    listed, = (await page())["endpoints"]
    target, = listed["targets"]
    assert target["name"] == "项目组" and target["avatar"] == "https://p.qlogo.cn/gh/222/222/100"
    umos.remove(group + "10001_222")
    assert first in {s["key"] for s in (await page("sessions"))["sessions"]}
    changed, = (await page("move", row, value=targets["private", "222"]))["endpoints"]
    assert changed["targets"][0]["key"] == targets["private", "222"]
    listed, = (await page())["endpoints"]
    target, = listed["targets"]
    assert not target["name"] and target["avatar"] == "https://q1.qlogo.cn/g?b=qq&nk=222&s=100"
    moved, = (await page("move", changed, value=first))["endpoints"]
    assert moved["targets"][0]["key"] == first


async def test_onebot_observation_does_not_unlock_c2c_on_reused_bot_id(whn, page, onebot_sessions):
    platform, _, _ = onebot_sessions
    message = onebot("status")
    message.bot = platform.get_client()
    message.get_sender_name = lambda: "OneBot 联系人"
    await whn.plugin.remember_session(message)
    assert "10001" in await keys(page, "aiocqhttp")
    replacement = replace_adapter(whn, platform)
    replacement.client_self_id = platform.client_self_id
    replacement.meta = lambda: SimpleNamespace(id="aiocqhttp", name="qq_official")
    replacement._session_scene = {"10001": "friend"}
    replacement.config = {"enable_guild_direct_message": True}
    assert not await keys(page, "aiocqhttp")


async def test_onebot_status_without_history_or_group_name_is_instance_scoped(whn, page, onebot_sessions):
    platform, _, _ = onebot_sessions
    assert not (await page("sessions"))["sessions"]
    message = onebot("status", group="30003")
    message.bot = platform.get_client()
    message.unified_msg_origin = "aiocqhttp:GroupMessage:10001_30003"
    message.message_obj = SimpleNamespace(group=SimpleNamespace(group_name=None))
    del message.message_str
    await whn.plugin.remember_session(message)
    session, = (await page("sessions"))["sessions"]
    assert session["kind"] == "group" and session["id"] == "30003" and not session["name"]
    params = dict(bot="aiocqhttp", provider="markdown", target=session["key"])
    row, = (await page("create", **params))["endpoints"]
    assert row["targets"][0]["key"] == session["key"]
    replacement = replace_adapter(whn, platform)
    await whn.plugin.remember_session(message)
    assert not (await page("sessions"))["sessions"]
    await page("create", status=400, **params)
    fresh = copy(message)
    fresh.bot = replacement.get_client()
    await whn.plugin.remember_session(fresh)
    assert (await page("sessions"))["sessions"] == [session]
    await page("create", **params)


async def test_expired_move_does_not_prompt_or_modify_registry(whn, page, monkeypatch):
    await whn.create()
    monkeypatch.setattr(registry, "PENDING_EXPIRY_SECONDS", -1)
    verify = await apply(whn, event("move repo group current"))
    before = whn.record()
    assert before.pending_request_id
    path = whn.path / "webhook_tokens.json"
    saved = path.read_bytes()
    row, = (await page())["endpoints"]
    assert not row.get("move_pending") and row["status"] == "active" and "move" in row["actions"]
    assert whn.record() == before and path.read_bytes() == saved
    assert "已过期" in await reply(whn, official(verify, group="group-id"))


@pytest.mark.parametrize("action", ["move", "rotate"])
async def test_pending_chat_challenge_superseded_only_after_commit(whn, page, directory, monkeypatch, action):
    secret = await whn.create()
    old, = (await page())["endpoints"]
    verify = await apply(whn, event("move repo group current"))
    row, = (await page())["endpoints"]
    assert row["move_pending"]
    target = (await keys(page))["team"]
    await page(action, old, value=target, status=409)
    await page("move", row, value=(await keys(page, "other"))["team"], status=400)
    await page("move", row, value=row["targets"][0]["key"], status=409)
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RegistryPersistenceError("write failed")

        patch.setattr(whn.plugin._registry, "_atomic_write_bytes", fail)
        await page(action, row, value=target, status=503)
    assert (await page())["endpoints"] == [row]
    await github(whn, row["url"], secret, "untouched", 202, [USER + "/info", USER + "/messages"])
    changed, = (await page(action, row, value=target))["endpoints"]
    await reload_plugin(whn)
    assert "不存在" in await reply(whn, official(verify, group="group-id"))
    assert changed["owner"] == "person" and not changed.get("move_pending")
    assert changed["targets"][0]["key"] == (target if action == "move" else row["targets"][0]["key"])
    assert "repo" in await reply(whn, event("list"))


async def test_github_lookup_rechecks_login_and_current_session(whn, page, directory, monkeypatch):
    target = (await keys(page))["team"]
    original = whn.plugin._resolve_github_senders

    async def lookup(*args, **kwargs):
        result = await original(*args, **kwargs)
        directory._session_scene.pop("team")
        return result

    monkeypatch.setattr(whn.plugin, "_resolve_github_senders", lookup)
    params = dict(provider="github", bot=BOT, target=target, ignored=["me"])
    await page("create", status=400, **params)
    directory._session_scene["team"] = "group"

    async def logout(*args, **kwargs):
        result = await original(*args, **kwargs)
        request.cookies.clear()
        return result

    monkeypatch.setattr(whn.plugin, "_resolve_github_senders", logout)
    await page("create", status=403, **params)
    assert not whn.plugin._registry.list_all_for_admin()
