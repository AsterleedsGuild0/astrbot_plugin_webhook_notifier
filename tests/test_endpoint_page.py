"""Actual command handlers, registered Plugin Page APIs and local Webhook traffic."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from datetime import datetime

import pytest
from astrbot.api.web import request
from astrbot_plugin_webhook_notifier.core import page_pairing
from .test_command_security import collect, sent_credential
from .test_endpoint_delete import post, url
from .test_endpoint_move import apply, reply
from .test_github_http import BOT, event, whn as whn
from .test_github_qq import USER
from .test_omp_qq import group as group

pytestmark = pytest.mark.asyncio
TAB = "a" * 64


def credential(**claims):
    payload = json.dumps({"username": "operator", **claims}).encode()
    return "header." + base64.urlsafe_b64encode(payload).decode().rstrip("=") + ".signature"


async def issue(app, *, admin=False, **params):
    item = event("", **params)
    item.message_str = "whn pair"
    item._admin = admin
    assert not await collect(app.plugin, item)
    return re.search(r"配对码：([0-9a-f]{16})", sent_credential(item))[1]


@pytest.fixture
def page(whn, monkeypatch):
    whn.context._configs[None] = {"dashboard": {"username": "operator"}, "admins_id": ["super"]}
    monkeypatch.setattr(request, "username", "operator", raising=False)
    monkeypatch.setattr(request, "headers", {}, raising=False)
    monkeypatch.setattr(request, "cookies", {"astrbot_dashboard_jwt": credential()}, raising=False)
    monkeypatch.setattr(request, "json", None)

    async def call(action="list", record=None, *, status=200, tab=TAB, **params):
        if record:
            params.update(path=record["path"], revision=record["revision"])
        request.json = {"tab": tab, "action": action, **params}
        handler = next(fn for route, fn, methods, _ in reversed(whn.context.web_apis)
                       if route.endswith("/endpoints") and methods == ["POST"])
        data, actual = await handler()
        assert actual == status, data
        serialized = json.dumps(data)
        assert tab not in serialized and not any(k in serialized for k in (
            "token_hash", "github_instance", "pending_code", "pending_request_id", "FriendMessage:", "GroupMessage:",
        ))
        if params.get("code"):
            assert params["code"] not in serialized
        return data

    return call


async def test_pairing_is_one_time_tab_and_login_scoped(whn, page, monkeypatch, caplog):
    await whn.create()
    assert not (await page())["endpoints"]
    item = event("", group=True)
    item.message_str = "whn pair"
    assert "私聊" in await reply(whn, item)
    item = event("")
    item.message_str = "whn pair"
    item.unified_msg_origin = "other:FriendMessage:person"
    assert "C2C" in await reply(whn, item)
    old = await issue(whn)
    code = await issue(whn)
    await page("pair", code=old, status=400)
    for principal in (None, "", "another", "api_key:operator"):
        request.username = principal
        await page("pair", code=code, status=403)
    request.username = "operator"
    request.headers["Authorization"] = "Bearer " + credential(token_type="plugin_page_asset")
    await page("pair", code=code, status=403)
    request.headers.clear()
    result = await page("pair", code=code)
    assert result["bindings"] == [{"bot": BOT, "owner": "person"}]
    assert not result["admin"] and old not in caplog.text and code not in caplog.text
    other = "f" * 64
    await page("pair", tab=other, code=code, status=400)
    assert not (await page(tab=other))["bindings"]
    await page("delete", result["endpoints"][0], tab=other, owner="person", admin=True, status=403)
    request.headers["Authorization"] = "Bearer " + credential(exp=42)
    assert not (await page())["endpoints"]
    request.headers.clear()
    assert (await page())["endpoints"] == result["endpoints"]
    assert not (await page("unpair", bot=BOT, owner="person"))["endpoints"]
    await page("delete", result["endpoints"][0], status=403)
    now = 10
    monkeypatch.setattr(page_pairing, "time", type("Clock", (), {"monotonic": lambda: now}))
    expired = await issue(whn)
    now += 301
    await page("pair", code=expired, status=400)
    await page("pair", code=await issue(whn))
    now += 7201
    assert not (await page())["bindings"]


async def test_same_names_real_signed_url_and_ignore_rules_work_both_ways(whn, page):
    whn.plugin._server_config.public_base_url = "https://hooks.example.invalid/inbox/"
    secret = await whn.create()
    other = await whn.create(bot="other")
    first = await page("pair", code=await issue(whn))
    assert [r["bot"] for r in first["endpoints"]] == [BOT]
    data = await page("pair", code=await issue(whn, bot="other"))
    assert secret not in str(data) and other not in str(data)
    rows = {r["bot"]: r for r in data["endpoints"]}
    assert rows[BOT]["name"] == rows["other"]["name"] == "repo"
    assert rows[BOT]["url"] != rows["other"]["url"]
    original = rows[BOT]
    assert original["url"] == f"https://hooks.example.invalid/inbox/{whn.record().path}"
    assert original["targets"] == ["私聊 person"]
    await page("rename", original, value="updated")
    await page("delete", original, status=409)
    renamed = next(r for r in (await page())["endpoints"] if r["bot"] == BOT)
    assert renamed["url"] == original["url"] and renamed["name"] == "updated"
    assert (await whn.post(secret, name="updated"))[0] == 202
    await whn.drain()
    await page("add", renamed, value="me")
    assert "Me（id:102）" in await reply(whn, event("ignore updated list"))
    await page("remove", renamed, value="ME")
    assert "空" in await reply(whn, event("ignore updated list"))
    await reply(whn, event("ignore updated add Actions[bot] id:9007199254740993"))
    latest = {r["bot"]: r for r in (await page())["endpoints"]}
    assert latest[BOT]["ignored"] == [
        {"login": "Actions[bot]", "id": "103"}, {"login": None, "id": "9007199254740993"},
    ]
    assert latest["other"] == rows["other"]
    await page("theme", renamed, value="dark", status=403)
    await page("add", renamed, value="@me", status=400)
    await page("add", renamed, value="not-found", status=400)


async def test_admin_must_be_confirmed_by_chat_and_current_configuration(whn, page):
    await whn.create(options="--ignore-sender Me")
    await whn.create(bot="other")
    assert not (await page("pair", code=await issue(whn, user="super")))["admin"]
    assert not (await page("pair", code=await issue(whn, user="ordinary", admin=True)))["endpoints"]
    access = await page("pair", code=await issue(whn, user="super", admin=True))
    assert access["admin"] and len(access["endpoints"]) == 2
    row = access["endpoints"][0]
    assert not row["mine"] and row["actions"] == ["revoke"] and "ignored" not in row
    for action in ("add", "remove", "rename", "delete", "theme", "move", "rotate", "create"):
        await page(action, row, status=403, value="Me", mine=True)
    assert whn.lookups == ["Me"]
    whn.context._configs[None]["admins_id"] = []
    await page("revoke", row, status=403)
    assert not (await page())["endpoints"]
    whn.context._configs[None]["admins_id"] = ["super"]
    result = await page("revoke", row)
    assert [item["status"] for item in result["endpoints"]] == ["revoked", "active"]
    await page("delete", result["endpoints"][0], status=403)


async def test_unpair_while_github_lookup_is_pending(whn, page, monkeypatch):
    await whn.create()
    row, = (await page("pair", code=await issue(whn)))["endpoints"]
    resolve = whn.plugin._resolve_github_senders

    async def during(*args):
        await page("unpair", bot=BOT, owner="person")
        return await resolve(*args)

    monkeypatch.setattr(whn.plugin, "_resolve_github_senders", during)
    await page("add", row, value="me", status=403)
    assert not whn.record().ignore_senders


async def test_revoke_reserves_name_delete_releases_it_and_never_reuses_credentials(whn, page):
    create = event("new private repo")
    await collect(whn.plugin, create)
    key = sent_credential(create).removeprefix("Bearer Token: ")
    address = url(whn, whn.record().path)
    row, = (await page("pair", code=await issue(whn)))["endpoints"]
    assert key not in str(row) and row["delivery"] is None
    await post(whn, address, key, 200)
    assert (await page())["endpoints"][0]["delivery"]["state"] == "submitted"
    revoked, = (await page("revoke", row))["endpoints"]
    assert revoked["actions"] == ["delete"] and not revoked["url"]
    assert "创建失败" in await reply(whn, event("new private repo"))
    await post(whn, address, key, 403)
    assert not (await page("delete", revoked))["endpoints"]
    await post(whn, address, key, 404)
    await collect(whn.plugin, event("new private repo"))
    fresh, = (await page())["endpoints"]
    assert fresh["path"] != row["path"] and fresh["delivery"] is None
    await page("delete", revoked, status=403)
    await post(whn, url(whn, fresh["path"]), key, 401)
    await page("delete", fresh)
    assert whn.record() is None


async def test_last_delivery_queue_and_final_outcomes_are_not_payloads(whn, page):
    whn.http.block = USER + "/messages"
    secret = await whn.create()
    await page("pair", code=await issue(whn))
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    queued = (await page())["endpoints"][0]["delivery"]
    assert queued["state"] == "queued" and not queued["reason"]
    whn.http.resume.set()
    await whn.drain()
    accepted = (await page())["endpoints"][0]["delivery"]
    assert accepted["state"] == "accepted"
    assert datetime.fromisoformat(accepted["at"]) >= datetime.fromisoformat(queued["at"])
    whn.http.responses[USER + "/messages"] = RuntimeError(f"{secret} private-message")
    await whn.post(secret, delivery="retry")
    await whn.drain()
    failed = (await page())["endpoints"][0]["delivery"]
    assert failed["state"] == "failed" and "权限" in failed["reason"]
    assert secret not in str(failed) and "private-message" not in str(failed)
    assert (await whn.post(secret))[0] == 200
    assert (await page())["endpoints"][0]["delivery"] == failed


async def test_late_completion_does_not_hide_a_newer_delivery_result(whn, page):
    whn.http.block = USER + "/messages"
    secret = await whn.create()
    await page("pair", code=await issue(whn))
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    await reply(whn, event("ignore repo add Author"))
    assert (await whn.post(secret, delivery="ignored"))[0] == 200
    whn.http.resume.set()
    await whn.drain()
    latest = (await page())["endpoints"][0]["delivery"]
    assert latest["state"] == "skipped" and "忽略名单" in latest["reason"]


async def test_omp_group_theme_and_actual_acceptance_or_skip(whn, group, page):
    row, = (await page("pair", code=await issue(whn)))["endpoints"]
    assert row["targets"] == ["群聊 group-id"] and row["theme"] == "dark"
    await page("theme", row, value="light")
    assert "light（浅色）" in await reply(whn, event("list"))
    await reply(whn, event("theme work dark"))
    assert (await page())["endpoints"][0]["theme"] == "dark"
    await group.send()
    assert (await page())["endpoints"][0]["delivery"]["state"] == "accepted"
    group.adapter._allow_group_proactive_send = False
    await group.send(2)
    skipped = (await page())["endpoints"][0]["delivery"]
    assert skipped["state"] == "skipped" and "主动消息" in skipped["reason"]


async def test_pending_application_does_not_leak_verification_or_stale_confirmation(whn, page):
    verify = await apply(whn, event("new group current demo --provider omp"))
    data = await page("pair", code=await issue(whn))
    assert all(value not in str(data) for value in verify.split()[1:])
    row, = data["endpoints"]
    assert row["status"] == "pending_verification" and not row["url"]
    await reply(whn, event(verify, group=True, user="admin"))
    await page("delete", row, status=409)
    assert whn.record("demo").status == "active"
