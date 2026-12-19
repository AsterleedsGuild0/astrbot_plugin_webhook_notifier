"""Actual command handlers, registered Plugin Page APIs and local Webhook traffic."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

import jwt
import pytest
from astrbot import core as astrbot_core
from astrbot.api.web import request
from .test_command_security import collect, sent_credential
from .test_endpoint_delete import post, url
from .test_endpoint_move import apply, reply
from .test_github_http import BOT, event, whn as whn
from .test_github_qq import USER
from .test_omp_qq import group as group

pytestmark = pytest.mark.asyncio
KEY = "synthetic-dashboard-test-key-of-sufficient-length"


def credential(*, key=KEY, **claims):
    return jwt.encode({"username": "operator", "exp": int(time.time()) + 300, **claims}, key, algorithm="HS256")


@pytest.fixture
def page(whn, monkeypatch):
    whn.context._configs[None] = {"dashboard": {"username": "operator", "jwt_secret": KEY}}
    monkeypatch.setattr(request, "username", "operator", raising=False)
    monkeypatch.setattr(request, "headers", {}, raising=False)
    monkeypatch.setattr(request, "cookies", {"astrbot_dashboard_jwt": credential()}, raising=False)
    monkeypatch.setattr(request, "query", {}, raising=False)
    monkeypatch.setattr(request, "content_type", "application/json;charset=utf-8", raising=False)
    monkeypatch.setattr(request, "json", None)

    async def call(action="list", record=None, *, status=200, **params):
        if record:
            params.update(path=record["path"], revision=record["revision"])
        request.json = {"action": action, **params}
        handler = next(fn for route, fn, methods, _ in reversed(whn.context.web_apis)
                       if route.endswith("/endpoints") and methods == ["POST"])
        data, actual = await handler()
        assert actual == status, data
        serialized = json.dumps(data)
        assert not any(k in serialized for k in (
            KEY, "token_hash", "github_instance", "pending_code", "pending_request_id",
            "FriendMessage:", "GroupMessage:",
        ))
        return data

    return call


async def test_requires_current_signed_dashboard_login_not_scope_or_claimed_role(whn, page, monkeypatch):
    await whn.create()
    row, = (await page())["endpoints"]
    request.cookies.clear()
    for principal in (None, "", "ordinary", "api_key:operator", "operator"):
        request.username = principal
        await page(status=403, username="operator", admin=True)
        await page("delete", row, status=403, owner="person", admin=True)
    request.username = "operator"
    for invalid in (
        "not-a-login", credential(key="other-test-signing-key-of-sufficient-length"),
        credential(exp=1), credential(username="ordinary"), credential(auth_source="chat"),
        credential(token_type="plugin_page_asset"), credential(token_type="plugin_page_icon"),
        jwt.encode({"username": "operator"}, KEY, algorithm="HS256"),
    ):
        request.cookies["astrbot_dashboard_jwt"] = invalid
        await page(status=403)
        await page("delete", row, status=403)
    request.cookies["astrbot_dashboard_jwt"] = credential()
    request.headers["Authorization"] = "Bearer " + credential(auth_source="desktop")
    assert (await page())["endpoints"] == [row]
    request.headers.clear()
    request.content_type = "text/plain"
    await page("delete", row, status=415)
    request.content_type = "application/json"
    monkeypatch.setattr(astrbot_core, "DEMO_MODE", True)
    await page("delete", row, status=403)
    assert whn.record().path == row["path"]


async def test_api_key_direct_calls_cannot_read_lookup_or_write_even_with_login_cookie(whn, page):
    await whn.create()
    row, = (await page())["endpoints"]
    for headers, query in (
        ({"Authorization": "ApiKey synthetic"}, {}), ({"Authorization": "Bearer synthetic"}, {}),
        ({"X-API-Key": "synthetic"}, {}), ({}, {"api_key": "synthetic"}), ({}, {"key": "synthetic"}),
    ):
        request.headers, request.query = headers, query
        for action in ("list", "rename", "add", "remove", "theme", "revoke", "delete"):
            await page(action, row, value="author", status=403, username="operator", admin=True)
    request.headers, request.query = {}, {}
    request.username = "api_key:operator"
    await page("delete", row, status=403)
    request.username = "operator"
    assert (await page())["endpoints"] == [row]
    assert not whn.lookups


async def test_same_names_real_signed_url_and_ignore_rules_work_both_ways(whn, page):
    whn.plugin._server_config.public_base_url = "https://hooks.example.invalid/inbox/"
    secret = await whn.create()
    other = await whn.create(bot="other")
    data = await page()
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
    await page("theme", renamed, value="dark", status=400)
    await page("add", renamed, value="@me", status=400)
    await page("add", renamed, value="not-found", status=400)


async def test_dashboard_manages_other_owners_but_chat_admin_stays_owner_scoped(whn, page):
    await whn.create()
    await collect(whn.plugin, event("new private repo --provider github", user="another"))
    await collect(whn.plugin, event("new private work --provider omp", user="another"))
    rows = {(r["owner"], r["name"]): r for r in (await page())["endpoints"]}
    mine, other = rows["person", "repo"], rows["another", "repo"]
    assert mine["url"] != other["url"] and other["targets"] == ["私聊 another"]
    await page("theme", rows["another", "work"], value="dark")
    assert "dark（深色）" in await reply(whn, event("list", user="another"))
    await page("add", other, value="me")
    assert "Me（id:102）" in await reply(whn, event("ignore repo list", user="another"))
    await page("remove", other, value="Me")
    await page("rename", other, value="renamed", owner="person", bot="other")
    assert "不存在" in await reply(whn, event("delete renamed", user="person"))
    assert "不存在" in await reply(whn, event("rename renamed stolen", user="person"))
    current = next(r for r in (await page())["endpoints"] if r["path"] == other["path"])
    assert not current["ignored"] and current["name"] == "renamed" and current["url"] == other["url"]
    await page("revoke", current)
    revoked = next(r for r in (await page())["endpoints"] if r["path"] == other["path"])
    assert revoked["actions"] == ["delete"] and revoked["status"] == "revoked"
    await page("delete", revoked)
    assert whn.plugin._registry.get_scoped(BOT, "another", "renamed") is None
    assert (await page())["endpoints"][0] == mine


async def test_login_is_rechecked_after_async_github_lookup(whn, page, monkeypatch):
    await whn.create()
    row, = (await page())["endpoints"]
    resolve = whn.plugin._resolve_github_senders

    async def during(*args):
        whn.context._configs[None]["dashboard"]["username"] = "new-operator"
        return await resolve(*args)

    monkeypatch.setattr(whn.plugin, "_resolve_github_senders", during)
    await page("add", row, value="me", status=403)
    assert not whn.record().ignore_senders


async def test_revoke_reserves_name_delete_releases_it_and_never_reuses_credentials(whn, page):
    create = event("new private repo")
    await collect(whn.plugin, create)
    key = sent_credential(create).removeprefix("Bearer Token: ")
    address = url(whn, whn.record().path)
    row, = (await page())["endpoints"]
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
    await page("delete", revoked, status=409)
    await post(whn, url(whn, fresh["path"]), key, 401)
    await page("delete", fresh)
    assert whn.record() is None


async def test_last_delivery_queue_and_final_outcomes_are_not_payloads(whn, page):
    whn.http.block = USER + "/messages"
    secret = await whn.create()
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
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    await reply(whn, event("ignore repo add Author"))
    assert (await whn.post(secret, delivery="ignored"))[0] == 200
    whn.http.resume.set()
    await whn.drain()
    latest = (await page())["endpoints"][0]["delivery"]
    assert latest["state"] == "skipped" and "忽略名单" in latest["reason"]


async def test_omp_group_theme_and_actual_acceptance_or_skip(whn, group, page):
    row, = (await page())["endpoints"]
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
    data = await page()
    assert all(value not in str(data) for value in verify.split()[1:])
    row, = data["endpoints"]
    assert row["status"] == "pending_verification" and not row["url"]
    await reply(whn, event(verify, group=True, user="admin"))
    await page("delete", row, status=409)
    assert whn.record("demo").status == "active"
