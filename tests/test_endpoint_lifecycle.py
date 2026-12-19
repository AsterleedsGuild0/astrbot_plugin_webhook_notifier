"""Dashboard lifecycle against the registered page API, disk registry and loopback server."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot.api.web import request

from astrbot_plugin_webhook_notifier.core.registry import RegistryPersistenceError
from .test_endpoint_move import apply, official, reload_plugin, reply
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
    assert row["owner"] == "Dashboard" and row["targets"] == ["群聊 group-id"]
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
        assert row["url"] == address and row["theme"] == "dark" and row["target_key"] == options[target]
        await send(number, token, target)
    replacement = (await page("rotate", row))["issued"]["credential"]
    await send(5, token, None, 401)
    await send(6, replacement, "person")
    for value in (token, replacement):
        assert value not in caplog.text + str(await page())


async def test_official_known_sessions_bot_boundary_alias_and_guild_dm(whn, page, directory):
    directory.config["enable_guild_direct_message"] = True
    directory._session_scene["guild-dm"] = "friend"
    dm = event("status", user="guild-dm")
    dm.message_obj.raw_message.author = SimpleNamespace(id="guild-dm")
    await whn.plugin.remember_private_session(dm)
    assert set(await keys(page)) == {"group-id", "team"}
    c2c = event("status")
    c2c.get_sender_name = lambda: "日常助手"
    await whn.plugin.remember_private_session(c2c)
    sessions = (await page("sessions"))["sessions"]
    assert {s["id"]: s["name"] for s in sessions} == {"team": "工作群", "group-id": "工作群", "person": "日常助手"}
    first, second = await keys(page), await keys(page, "other")
    assert first["team"] != second["team"] and set(second) == {"team"}
    await page("create", provider="github", bot="other", target=first["team"], status=400)
    await page("create", provider="github", bot=BOT, target=f"{BOT}:GroupMessage:team", status=400)
    await page("create", provider="omp", bot=BOT, ignored=["me"], target=first["team"], status=400)
    await page("create", provider="github", bot=BOT, theme="dark", target=first["team"], status=400)
    await page("create", provider="github", bot=BOT, ignored=["@invalid"], target=first["team"], status=400)
    directory.client_self_id = "replacement"
    await page("create", provider="markdown", bot=BOT, target=first["person"], status=400)
    assert not (await page())["endpoints"] and not whn.lookups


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
    await page("move", row, value=row["target_key"], status=409)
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
    assert changed["target_key"] == (target if action == "move" else row["target_key"])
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
