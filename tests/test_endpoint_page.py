"""Actual command handlers, registered Plugin Page APIs and local Webhook traffic."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
from astrbot import core as astrbot_core
from astrbot.api.web import request
from .test_command_security import collect, sent_credential
from .test_endpoint_delete import post, url
from astrbot_plugin_webhook_notifier.core import endpoint_sessions
from astrbot_plugin_webhook_notifier.core.models import TargetAlias
from astrbot_plugin_webhook_notifier.core.registry import RegistryPersistenceError
from .test_endpoint_move import apply, official, onebot, reload_plugin, reply
from .test_github_http import BOT, event, raw, whn as whn
from .test_github_qq import GROUP, STATE, USER
from .test_omp_qq import SEND, UPLOAD, group as group, paged_ask
from .test_omp_v2 import envelope

pytestmark = pytest.mark.asyncio
KEY = "synthetic-dashboard-test-key-of-sufficient-length"


def credential(*, key=KEY, **claims):
    return jwt.encode({"username": "operator", "exp": int(time.time()) + 300, **claims}, key, algorithm="HS256")


@pytest.fixture
def page(whn, monkeypatch):
    whn.context._configs[None] = {"dashboard": {"username": "operator", "jwt_secret": KEY}}
    if not hasattr(whn.context, "get_db"):
        db = SimpleNamespace(get_umo_aliases=AsyncMock(return_value=[]))
        whn.context.get_db = lambda: db

    async def isolated(db, groups):
        for alias in db.get_umo_aliases.return_value:
            if alias.umo.rpartition(":")[2].count("_") == 1:
                yield alias

    monkeypatch.setattr(endpoint_sessions, "_isolated_aliases", isolated)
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
        for action in ("sessions", "create", "move", "rotate", "pause", "resume"):
            await page(action, row, status=403, admin=True)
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
        for action in (
            "list", "history", "sessions", "create", "move", "rotate", "rename", "add", "remove",
            "theme", "policy", "pause", "resume", "revoke", "delete",
            "mention_list", "mention_lookup", "mention_save", "mention_delete",
        ):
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
    target, = original["targets"]
    assert (target["kind"], target["id"], target["name"]) == ("private", "person", "")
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
    assert mine["url"] != other["url"] and other["targets"][0]["id"] == "another"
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
    submitted, = (await page("history", row))["records"]
    assert (submitted["event"], submitted["state"]) == ("markdown.message", "submitted")
    revoked, = (await page("revoke", row))["endpoints"]
    assert revoked["actions"] == ["delete"] and not revoked["url"]
    assert "创建失败" in await reply(whn, event("new private repo"))
    await post(whn, address, key, 403)
    assert not (await page("delete", revoked))["endpoints"]
    assert not list((whn.path / "delivery_history").iterdir())
    await page("history", revoked, status=409)
    await post(whn, address, key, 404)
    await collect(whn.plugin, event("new private repo"))
    fresh, = (await page())["endpoints"]
    assert fresh["path"] != row["path"] and fresh["delivery"] is None
    assert not (await page("history", fresh))["records"]
    await page("delete", revoked, status=409)
    await post(whn, url(whn, fresh["path"]), key, 401)
    await page("delete", fresh)
    assert whn.record() is None


async def test_history_reload_scope_and_untrusted_fields(whn, page):
    secret = await whn.create()
    await whn.create(bot="other")
    row, other = sorted((await page())["endpoints"], key=lambda r: r["bot"] != BOT)
    await page("history", path=row["path"], revision=other["revision"], status=409)
    assert (await whn.post("wrong"))[0] == 401
    assert (await whn.post(secret, data=b"{"))[0] == 400
    assert not (await page("history", row))["records"]

    payload = json.loads(raw())
    payload["comment"]["body"] = "message-body-canary"
    assert (await whn.post(secret, data=json.dumps(payload).encode(),
                           delivery="delivery-canary", headers={"X-Request-ID": "request-canary"}))[0] == 202
    await whn.drain()
    assert (await whn.post(secret, delivery="delivery-canary"))[0] == 200
    whn.http.responses[USER + "/messages"] = TimeoutError("error-canary")
    await whn.post(secret, delivery="timeout")
    await whn.drain()
    whn.http.responses[USER + "/messages"] = (403, {"code": 304061, "message": "error-canary"})
    await whn.post(secret, delivery="rejected")
    await whn.drain()
    assert (await whn.post(secret, kind="event-canary", data=b"{}"))[0] == 200
    history = (await page("history", row))["records"]
    assert [(r["state"], r["code"]) for r in history] == [
        ("skipped", "unsupported_event"), ("failed", "qq_rejected"),
        ("uncertain", "send_failed"), ("accepted", ""),
    ]
    assert history[0]["event"] == "" and history[-1]["event"] == "issue_comment"
    assert "订阅" in history[0]["reason"] and "避免重复" in history[2]["reason"]
    assert not (await page("history", other))["records"]
    file, = (whn.path / "delivery_history").iterdir()
    saved = file.read_text()
    assert all(set(item) == {"at", "event", "state", "code"} for item in json.loads(saved))
    for private in ("canary", secret, whn.record().token_hash, row["path"], BOT, "person"):
        assert private not in saved and private not in str(history)

    await page("rename", row, value="renamed")
    await page("history", row, status=409)
    renamed = next(r for r in (await page())["endpoints"] if r["bot"] == BOT)
    await page("rotate", renamed)
    await reload_plugin(whn)
    current = next(r for r in (await page())["endpoints"] if r["bot"] == BOT)
    assert current["delivery"] == history[0]
    assert (await page("history", current))["records"] == history
    assert not (await page("history", other))["records"]


async def test_history_bound_across_reload_and_evicted_completion(whn, page):
    secret = await whn.create(options="--ignore-sender Author")
    row, = (await page())["endpoints"]
    limit = (await page("history", row))["limit"]
    assert 1 < limit <= 100
    whn.http.block = USER + "/messages"
    assert (await whn.post(secret, kind="ping"))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    try:
        for _ in range(limit):
            assert (await whn.post(secret))[0] == 200
        snapshot = (await page("history", row))["records"]
        assert len(snapshot) == limit and all(r["code"] == "ignored_sender" for r in snapshot)
    finally:
        whn.http.resume.set()
        await whn.drain()
    await reload_plugin(whn)
    assert (await page("history", row))["records"] == snapshot
    await whn.post(secret, kind="unknown", data=b"{}")
    await reload_plugin(whn)
    latest, *remaining = (await page("history", row))["records"]
    assert latest["code"] == "unsupported_event" and remaining == snapshot[:-1]
    file, = (whn.path / "delivery_history").iterdir()
    assert len(json.loads(file.read_text())) == limit


async def test_history_omp_policy_skips_precede_dispatch_and_are_not_failures(whn, group, page):
    group.server.set_min_completion_duration_seconds(30)
    await group.send()
    body = envelope()
    body["session"]["scope"] = "subagent"
    await group.send(2, body)
    assert not group.http.messages
    await reload_plugin(whn)
    row, = (await page())["endpoints"]
    history = (await page("history", row))["records"]
    assert [(r["state"], r["event"], r["code"]) for r in history] == [
        ("skipped", "omp.run_finished", "notification_mode_filtered"),
        ("skipped", "omp.run_finished", "completion_below_duration_threshold"),
    ]


async def test_history_storage_faults_do_not_turn_success_into_failure(whn, page):
    secret = await whn.create()
    directory = whn.path / "delivery_history"
    directory.write_text("unavailable")
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    row, = (await page())["endpoints"]
    assert row["delivery"]["state"] == "accepted"
    directory.unlink()
    assert (await whn.post(secret, data=b"{}"))[0] == 200
    file, = directory.iterdir()
    entries = json.loads(file.read_text())
    assert entries[0]["code"] == "action_filtered"
    entries[0].update(event="private-canary", code="private-canary")
    file.write_text(json.dumps(entries))
    await reload_plugin(whn)
    restored = (await page("history", row))["records"]
    assert "private-canary" not in str(restored)
    assert restored[-1] == row["delivery"]
    file.write_bytes(b"[")
    await reload_plugin(whn)
    assert not (await page("history", row))["records"]
    assert (await whn.post(secret, delivery="next"))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == 2


async def test_history_interrupted_dispatch_is_unknown_and_never_replayed(whn, page):
    secret = await whn.create()
    row, = (await page())["endpoints"]
    whn.http.block = USER + "/messages"
    await whn.post(secret)
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    file, = (whn.path / "delivery_history").iterdir()
    interrupted = file.read_bytes()
    whn.http.resume.set()
    await whn.drain()
    await whn.plugin.terminate()
    file.write_bytes(interrupted)
    await whn.start()
    result, = (await page("history", row))["records"]
    assert (result["state"], result["code"]) == ("uncertain", "interrupted")
    assert len(whn.http.messages) == 1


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
    uncertain = (await page())["endpoints"][0]["delivery"]
    assert uncertain["state"] == "uncertain" and "可能已有消息被受理" in uncertain["reason"]
    assert secret not in str(uncertain) and "private-message" not in str(uncertain)
    assert (await whn.post(secret))[0] == 200
    assert (await page())["endpoints"][0]["delivery"] == uncertain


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
    row, = (await page())["endpoints"]
    skipped, accepted = (await page("history", row))["records"]
    assert skipped == latest and accepted["state"] == "accepted"


async def test_listing_cannot_mix_old_target_with_new_receipt_during_alias_lookup(whn, page):
    secret = await whn.create(options="--ignore-sender Author")
    verify = await apply(whn, event("move repo group current"))

    async def move_while_reading(umos):
        assert "迁移成功" in await reply(whn, official(verify, group="group-id"))
        assert (await whn.post(secret, delivery="new-group"))[0] == 200
        return []

    lookup = whn.context.get_db().get_umo_aliases
    lookup.side_effect = move_while_reading
    original, = (await page())["endpoints"]
    assert original["targets"][0]["id"] == "person" and original["delivery"] is None
    lookup.side_effect = None
    moved, = (await page())["endpoints"]
    assert moved["targets"][0]["id"] == "group-id" and moved["delivery"]["state"] == "skipped"


async def test_move_detaches_queued_receipt_only_on_commit_and_keeps_new_result(whn, page, monkeypatch):
    secret = await whn.create(options="--ignore-sender Author")
    whn.http.block = USER + "/messages"
    assert (await whn.post(secret, kind="ping"))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    try:
        initial, = (await page())["endpoints"]
        verify = await apply(whn, event("move repo group current"))
        assert initial["delivery"]["state"] == "queued"
        with monkeypatch.context() as patch:
            def fail(*args, **kwargs):
                raise RegistryPersistenceError("write failed")

            patch.setattr(whn.plugin._registry, "_atomic_write_bytes", fail)
            assert "保存失败" in await reply(whn, official(verify, group="group-id"))
            assert (await page())["endpoints"][0]["delivery"] == initial["delivery"]
        assert "迁移成功" in await reply(whn, official(verify, group="group-id"))
        moved, = (await page())["endpoints"]
        assert moved["url"] == initial["url"] and moved["delivery"] is None
        await page("history", initial, status=409)
        assert not (await page("history", moved))["records"]
        assert (await whn.post(secret, delivery="new-group"))[0] == 200
        latest = (await page())["endpoints"][0]["delivery"]
        assert latest["state"] == "skipped" and "忽略名单" in latest["reason"]
    finally:
        whn.http.resume.set()
        await whn.drain()
    await reload_plugin(whn)
    assert (await page())["endpoints"][0]["delivery"] == latest
    assert (await page("history", moved))["records"] == [latest]
    await reply(whn, event("move repo private"))
    await reload_plugin(whn)
    original, = (await page())["endpoints"]
    assert original["delivery"] is None and not (await page("history", original))["records"]
    assert not list((whn.path / "delivery_history").iterdir())


async def test_old_waiter_reacquiring_claim_cannot_publish_to_new_group(whn, group, page, monkeypatch):
    store = group.server._idempotency_store
    waiting = asyncio.Event()
    wait = store.wait

    async def joined(claim):
        waiting.set()
        return await wait(claim)

    monkeypatch.setattr(store, "wait", joined)
    group.http.block = UPLOAD
    group.http.responses[UPLOAD] = {}
    owner = asyncio.create_task(group.send())
    await asyncio.wait_for(group.http.entered.wait(), 2)
    waiter = asyncio.create_task(group.send())
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        verify = await apply(whn, event("move work group current"))
        assert "迁移成功" in await reply(whn, official(verify, group="next"))
        group.http.responses["/v2/groups/next/bot_state"] = STATE
        group.http.responses["/v2/groups/next/files"] = {"file_info": "valid"}
        assert (await group.send(2))["data"]["delivered"]
        current = (await page())["endpoints"][0]["delivery"]
        assert current["state"] == "accepted"
    finally:
        group.http.resume.set()
        results = await asyncio.gather(owner, waiter)
    assert results[0]["data"]["send_results"][0]["error"] == "qq_preparation_failed"
    assert results[1]["data"]["skip_reason"] == "endpoint_changed"
    assert results[1]["data"]["rendered"] is False
    assert (await page())["endpoints"][0]["delivery"] == current


@pytest.mark.parametrize("other", ["accepted", "skipped", "rejected"])
async def test_github_multiple_targets_do_not_mask_partial_acceptance(whn, page, other):
    secret = await whn.create()
    whn.http.responses[USER + "/messages"] = (403, {"code": 304061})
    if other == "skipped":
        whn.http.responses[USER + "/info"] = {"allow_proactive_msg": False}
    if other != "rejected":
        record = next(iter(whn.plugin._registry._records.values()))
        record.targets.append(TargetAlias("group", f"{BOT}:GroupMessage:group-id"))
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    result = (await page())["endpoints"][0]["delivery"]
    if other == "rejected":
        assert result["state"] == "failed" and "QQ 拒绝" in result["reason"]
    else:
        assert GROUP + "/messages" in whn.http.paths
        assert result["state"] == "uncertain" and "可能已有消息被受理" in result["reason"]
        if other == "skipped":
            assert "目标会话" in result["reason"] and "群" not in result["reason"]


async def test_private_opt_out_does_not_refer_to_a_group(whn, page):
    secret = await whn.create()
    whn.http.responses[USER + "/info"] = {"allow_proactive_msg": False}
    await whn.post(secret)
    await whn.drain()
    result = (await page())["endpoints"][0]["delivery"]
    assert result["state"] == "skipped" and "目标会话" in result["reason"]
    assert "群" not in result["reason"] and not whn.http.messages


@pytest.mark.parametrize("response,expected,error", [
    (TimeoutError(), "uncertain", "send_failed"),
    ((403, {"code": 304061}), "failed", "qq_rejected"),
])
async def test_first_send_timeout_and_rejection_have_distinct_receipts(group, page, response, expected, error):
    group.http.responses[SEND] = response
    result = await group.send()
    assert result["data"]["send_results"][0]["error"] == error
    assert (await page())["endpoints"][0]["delivery"]["state"] == expected
    assert (await group.send())["data"]["skip_reason"] == "idempotency_replay"
    assert len(group.http.messages) == 1


async def test_rejection_after_accepted_page_is_not_total_failure(group, page):
    group.http.block = SEND
    task = asyncio.create_task(group.send(body=paged_ask()))
    await asyncio.wait_for(group.http.entered.wait(), 2)
    group.http.responses[UPLOAD] = (403, {"code": 304061})
    group.http.resume.set()
    result = await task
    assert result["data"]["send_results"][0]["error"] == "qq_rejected"
    receipt = (await page())["endpoints"][0]["delivery"]
    assert receipt["state"] == "uncertain" and "可能已有消息被受理" in receipt["reason"]
    assert (await group.send(body=paged_ask()))["data"]["skip_reason"] == "idempotency_replay"
    assert len(group.http.messages) == 1


async def test_legacy_active_onebot_needs_owner_rotation_not_page_activation(whn, page):
    del whn.context.get_platform_inst
    create = onebot("new group 20002 legacy --provider markdown")
    verify = await apply(whn, create)
    await reply(whn, onebot(verify, group="20002"))
    record = next(iter(whn.plugin._registry._records.values()))
    record.token_hash = ""
    row, = (await page())["endpoints"]
    assert row["status"] == "active" and row["credential_unclaimed"]
    await page("rotate", row, status=400)
    await post(whn, url(whn, row["path"]), "unclaimed", 403)
    rotate = onebot("rotate legacy")
    await collect(whn.plugin, rotate)
    current, = (await page())["endpoints"]
    assert not current.get("credential_unclaimed")
    assert {"move", "rotate"}.issubset(current["actions"])
    await post(whn, url(whn, row["path"]), sent_credential(rotate).removeprefix("Bearer Token: "), 200)


async def test_omp_group_theme_and_actual_acceptance_or_skip(whn, group, page):
    row, = (await page())["endpoints"]
    target, = row["targets"]
    assert (target["kind"], target["id"], row["theme"]) == ("group", "group-id", "dark")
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
