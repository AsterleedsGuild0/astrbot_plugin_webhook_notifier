"""Pause/resume through registered chat, Dashboard and loopback Webhook handlers."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from astrbot_plugin_webhook_notifier.core import registry, server
from .test_command_security import collect, sent_credential
from .test_endpoint_delete import url
from .test_endpoint_lifecycle import directory as directory, keys
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_endpoint_page import page as page
from .test_endpoint_probe import command
from .test_github_http import BOT, event, post_run, whn as whn
from .test_github_qq import USER
from .test_markdown import _payload
from .test_markdown_pages import _png
from .test_omp_qq import SEND, UPLOAD, group as group
from .test_omp_v2 import envelope
from .test_server import _VALID_OPENCODE_BODY

pytestmark = pytest.mark.asyncio


def assert_paused(status, body):
    assert (status, body["code"], body["message"]) == (200, 0, "skipped")
    data = body["data"]
    assert data["skip_reason"] == "endpoint_paused" and data["skipped"] is True
    assert data["delivered"] is False and data["retryable"] is False and not data.get("queued")


@pytest.mark.parametrize("provider", ["markdown", "omp", "opencode"])
async def test_only_endpoint_paused_still_authenticates_after_reload(whn, page, provider):
    create = onebot(f"new private work --provider {provider}" + (" --theme dark" if provider == "omp" else ""))
    await collect(whn.plugin, create)
    token = sent_credential(create).removeprefix("Bearer Token: ")
    scope = (create.get_platform_id(), create.get_sender_id(), "work")
    original = whn.plugin._registry.get_scoped(*scope)
    address = url(whn, original.path)
    path = whn.path / registry.REGISTRY_FILENAME
    assert "已暂停" in await reply(whn, onebot("pause work"))
    assert json.loads(path.read_bytes())["version"] == 4
    await reload_plugin(whn)
    assert whn.plugin._registry.get_scoped(*scope) == replace(original, paused=True)
    assert "已暂停" in await reply(whn, onebot("list"))
    assert whn.plugin._registry.count_deliverable() == 0
    payload = {"markdown": _payload(), "omp": envelope(), "opencode": dict(_VALID_OPENCODE_BODY)}[provider]

    async def post(body, credential=token):
        headers = {"Authorization": f"Bearer {credential}"} if credential else {}
        if provider == "opencode":
            headers["X-OpenCode-Event"] = payload["event"]
        async with whn.session.post(address, json=body, headers=headers) as response:
            return response.status, await response.json()

    for bad in (None, "wrong"):
        assert (await post(payload, bad))[0] == 401
    assert (await post({}))[0] == 400
    if provider == "markdown":
        assert (await post(dict(payload, target_alias="not-bound")))[0] == 400
    assert (await page())["endpoints"][0]["delivery"] is None
    status, body = await post(payload)
    assert_paused(status, body)
    assert body["data"]["rendered"] is False and body["data"]["targets"] == []
    assert not whn.context._sent_messages and not whn.http.calls
    assert "已恢复" in await reply(whn, onebot("resume work"))
    assert json.loads(path.read_bytes())["version"] == 2
    assert whn.plugin._registry.get_scoped(*scope) == original
    status, body = await post(dict(payload, id="7" * 32))
    assert status == 200 and body["data"]["delivered"]
    assert [umo for umo, _ in whn.context._sent_messages] == [create.unified_msg_origin]


async def test_dashboard_actions_revision_and_signed_receipts(whn, page):
    secret = await whn.create(options="--ignore-sender Me")
    before = whn.record()
    row, = (await page())["endpoints"]
    assert row["paused"] is False and {"pause", "test"} <= set(row["actions"])
    assert "resume" not in row["actions"]
    await page("resume", row, status=400)
    await page("pause", row, value="", status=400)
    result = await page("pause", row)
    assert "issued" not in result and secret not in str(result)
    paused, = result["endpoints"]
    assert paused["status"] == "active" and paused["paused"] is True and paused["url"] == row["url"]
    assert "resume" in paused["actions"] and not {"test", "pause"}.intersection(paused["actions"])
    await page("test", row, status=409)
    await page("test", paused, status=400)
    await page("resume", paused, value="enabled", status=400)
    await reload_plugin(whn)
    assert whn.record() == replace(before, paused=True)
    assert "已暂停" in await reply(whn, command())
    assert "已暂停" in await reply(whn, event("list"))
    for bad in (None, "wrong"):
        status, body = await whn.post(bad)
        assert (status, body["data"]["error"]) == (401, "invalid_signature")
    assert (await whn.post(secret, data=b"{"))[0] == 400
    assert (await whn.post(secret, delivery=""))[0] == 400
    assert (await page("history", paused))["records"] == []
    assert_paused(*await whn.post(secret, delivery="during"))
    await whn.drain()
    assert not whn.http.calls
    await reload_plugin(whn)
    receipt, = (await page("history", paused))["records"]
    assert (receipt["state"], receipt["code"], receipt["event"]) == ("skipped", "endpoint_paused", "issue_comment")
    assert "已暂停" in receipt["reason"]
    resumed, = (await page("resume", paused))["endpoints"]
    assert resumed["paused"] is False and resumed["delivery"] == receipt
    assert whn.record() == before
    assert json.loads((whn.path / registry.REGISTRY_FILENAME).read_bytes())["version"] == 3
    assert (await whn.post(secret, delivery="fresh"))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == 1
    assert (await page())["endpoints"][0]["delivery"]["state"] == "accepted"


async def test_dashboard_owned_endpoint_and_same_bot_owner_rules(whn, page, directory):
    target = (await keys(page))["person"]
    row, = (await page("create", bot=BOT, provider="markdown", name="work", target=target))["endpoints"]
    paused, = (await page("pause", row))["endpoints"]
    assert "不存在" in await reply(whn, event("resume work"))
    assert "不能" in await reply(whn, event("resume work", user=registry.DASHBOARD_OWNER))
    assert (await page("resume", paused))["endpoints"][0]["paused"] is False
    await whn.create()
    for action in ("pause", "resume"):
        cmd = f"{action} repo"
        guild = event(cmd)
        guild.message_obj.raw_message.author = SimpleNamespace(id="person")
        for item, reason in (
            (guild, "频道私信"), (event(cmd, user="another"), "不存在"),
            (event(cmd, bot="other"), "不存在"), (event(cmd, group=True), "私聊"),
            (event(cmd + " extra"), "用法"), (event(action), "用法"),
        ):
            assert reason in await reply(whn, item)
        assert whn.record().paused == (action == "resume")
        owner = event(cmd)
        owner._admin = False
        await reply(whn, owner)
        assert whn.record().paused == (action == "pause")


@pytest.mark.parametrize("state", ["pending_verification", "expired", "revoked", "unclaimed"])
async def test_neither_operation_can_activate_ineligible_record(whn, page, monkeypatch, state):
    if state in ("expired", "pending_verification"):
        if state == "expired":
            monkeypatch.setattr(registry, "PENDING_EXPIRY_SECONDS", -1)
        await apply(whn, event("new group current repo --provider github"))
        if state == "expired":
            whn.plugin._registry.expire_stale_pending()
    elif state == "revoked":
        secret = await whn.create()
        await reply(whn, event("pause repo"))
        await reply(whn, event("revoke repo"))
        assert (await whn.post(secret))[0] == 403
    else:
        await collect(whn.plugin, event("new private repo"))
        next(iter(whn.plugin._registry._records.values())).token_hash = ""
    original = whn.record()
    row, = (await page())["endpoints"]
    assert not row["paused"] and row["status"] == ("active" if state == "unclaimed" else state)
    for action in ("pause", "resume"):
        assert action not in row["actions"]
        await page(action, row, status=400)
        assert "已激活" in await reply(whn, event(f"{action} repo"))
        assert whn.record() == original


async def test_pending_move_rotation_and_settings_cannot_unpause(whn):
    old = await whn.create()
    verify = await apply(whn, event("move repo group current"))
    await reply(whn, event("pause repo"))
    await reply(whn, event("rename repo changed"))
    await reply(whn, event("ignore changed add id:102"))
    rotate = event("rotate changed")
    await collect(whn.plugin, rotate)
    new = sent_credential(rotate).removeprefix("GitHub Secret: ")
    await reload_plugin(whn)
    assert "仍暂停" in await reply(whn, event(verify, group=True))
    assert whn.record("changed").ignore_senders == ["id:102"]
    assert (await whn.post(old, name="changed"))[0] == 401
    assert_paused(*await whn.post(new, name="changed"))
    assert not whn.http.calls
    await reply(whn, event("resume changed"))
    assert (await whn.post(new, name="changed", delivery="fresh"))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == 1


@pytest.mark.parametrize("pause_in_chat,block", [(True, "/info"), (False, "/messages")])
async def test_pause_then_immediate_resume_frees_queue_without_retracting_submitted(
    whn, page, monkeypatch, pause_in_chat, block,
):
    monkeypatch.setattr(server, "GITHUB_QUEUE_CAPACITY", 2)
    secret = await whn.create()
    other = await whn.create(bot="other")
    whn.http.block = USER + block
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    try:
        assert await post_run(whn, secret, "old-failure", "failure") == 202
        assert (await whn.post(other, bot="other"))[0] == 202
        row = next(r for r in (await page())["endpoints"] if r["bot"] == BOT)
        if pause_in_chat:
            await reply(whn, event("pause repo"))
        else:
            await page("pause", row)
        paused = next(r for r in (await page())["endpoints"] if r["bot"] == BOT)
        assert paused["delivery"]["code"] == "endpoint_paused"
        assert_paused(*await whn.post(secret, delivery="during"))
        await reply(whn, event("resume repo"))
        assert await post_run(whn, secret, "new-success", "success") == 200
        assert (await whn.post(other, bot="other", delivery="next"))[0] == 202
    finally:
        whn.http.resume.set()
    await whn.drain()
    already_submitted = int(block == "/messages")
    assert len(whn.http.messages) == already_submitted and len(whn.other.messages) == 2
    history = (await page("history", row))["records"]
    assert history[-1]["state"] == ("accepted" if already_submitted else "skipped")
    assert history[-2]["code"] == "endpoint_paused"
    assert (await whn.post(secret, delivery="fresh"))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == already_submitted + 1


async def test_probe_already_preparing_cannot_cross_pause_resume(whn, page):
    await whn.create()
    row, = (await page())["endpoints"]
    whn.http.block = USER + "/info"
    task = asyncio.create_task(page("test", row))
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    try:
        await reply(whn, event("pause repo"))
        await reply(whn, event("resume repo"))
    finally:
        whn.http.resume.set()
    assert (await task)["test"]["state"] == "skipped"
    assert not whn.http.messages and not (await page("history", row))["records"]


async def test_omp_upload_and_test_cannot_cross_pause_resume(whn, page, group):
    group.http.block = UPLOAD
    sending = asyncio.create_task(group.send())
    await asyncio.wait_for(group.http.entered.wait(), 2)
    try:
        await reply(whn, event("pause work"))
        row, = (await page())["endpoints"]
        changed, = (await page("theme", row, value="light"))["endpoints"]
        assert changed["paused"] and changed["theme"] == "light"
        assert_paused(200, await group.send(2))
        assert len(group.html) == 1 and "已暂停" in await reply(whn, command("work"))
        await page("resume", changed)
    finally:
        group.http.resume.set()
    assert (await sending)["data"]["skipped"] and SEND not in group.http.paths
    assert (await group.send(3))["data"]["delivered"]


async def markdown_sender(whn, mode, markdown):
    whn.config["render_mode"] = mode
    create = onebot("new private notes")
    await collect(whn.plugin, create)
    token = sent_credential(create).removeprefix("Bearer Token: ")
    record = whn.plugin._registry.get_scoped(create.get_platform_id(), create.get_sender_id(), "notes")
    address = url(whn, record.path)

    async def post():
        async with whn.session.post(
            address, json=_payload(markdown=markdown), headers={"Authorization": f"Bearer {token}"},
        ) as response:
            assert response.status == 200
            return await response.json()

    return post


@pytest.mark.parametrize("move_first", [False, True])
async def test_held_render_and_waiter_stay_cancelled_after_pause_and_resume(whn, page, monkeypatch, move_first):
    post = await markdown_sender(whn, "html_image", "仅供原会话")
    started, waiting, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    renders = 0

    async def render(*args, **kwargs):
        nonlocal renders
        renders += 1
        started.set()
        await release.wait()
        return _png()

    store = whn.plugin._server._idempotency_store
    wait = store.wait

    async def joined(claim):
        waiting.set()
        return await wait(claim)

    monkeypatch.setattr(store, "wait", joined)
    whn.plugin._server._html_render = render
    owner = asyncio.create_task(post())
    await asyncio.wait_for(started.wait(), 2)
    waiter = asyncio.create_task(post())
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        if move_first:
            del whn.context.get_platform_inst
            verify = await apply(whn, onebot("move notes group 20002"))
            assert "迁移成功" in await reply(whn, onebot(verify, group="20002"))
        await reply(whn, onebot("pause notes"))
        await reply(whn, onebot("resume notes"))
    finally:
        release.set()
        first, duplicate = await asyncio.gather(owner, waiter)
    assert first["message"] == "skipped" and not whn.context._sent_messages
    assert duplicate["message"] == "skipped" and duplicate["data"]["rendered"] is False
    assert duplicate["data"]["skip_reason"] == ("endpoint_changed" if move_first else "endpoint_paused")
    assert renders == 1
    if move_first:
        assert (await page())["endpoints"][0]["delivery"] is None
    # Neither cancelled attempt crossed the send boundary or retained ownership of the ID.
    assert (await post())["data"]["delivered"]
    target = "GroupMessage:20002" if move_first else "FriendMessage:10001"
    assert [umo for umo, _ in whn.context._sent_messages] == [f"aiocqhttp:{target}"]


@pytest.mark.parametrize("mode", ["text", "html_image"])
async def test_pause_after_first_markdown_page_reports_partial_failure_without_replay(whn, page, mode):
    post = await markdown_sender(whn, mode, "- update\n" * 260)
    send = whn.context.send_message

    async def render(_, data, **kwargs):
        return _png(probe="markdown-body md-window" in data["rendered_html"])

    async def pause_during_send(umo, chain):
        await reply(whn, onebot("pause notes"))
        return await send(umo, chain)

    whn.context.send_message = pause_during_send
    whn.plugin._server._html_render = render
    result = await post()
    assert result["message"] == "partial_failure"
    assert not result["data"]["skipped"] and result["data"]["retryable"] is False
    assert result["data"]["send_results"][0]["error"] == "endpoint_changed"
    assert (await page())["endpoints"][0]["delivery"]["state"] == "uncertain"
    await reply(whn, onebot("resume notes"))
    assert (await post())["data"]["skip_reason"] == "idempotency_replay"
    assert len(whn.context._sent_messages) == 1


async def test_persistence_failure_does_not_cancel_queued_or_resume(whn, page, monkeypatch):
    secret = await whn.create()
    whn.http.block = USER + "/info"
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    assert (await whn.post(secret, delivery="second"))[0] == 202

    def fail(*args, **kwargs):
        raise registry.RegistryPersistenceError("disk full")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(whn.plugin._registry, "_atomic_write_bytes", fail)
            row, = (await page())["endpoints"]
            await page("pause", row, status=503)
            assert not whn.record().paused
    finally:
        whn.http.resume.set()
    await whn.drain()
    assert len(whn.http.messages) == 2
    await reply(whn, event("pause repo"))
    monkeypatch.setattr(whn.plugin._registry, "_atomic_write_bytes", fail)
    assert "保存失败" in await reply(whn, event("resume repo"))
    assert_paused(*await whn.post(secret, delivery="third"))
