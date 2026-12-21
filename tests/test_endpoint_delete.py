"""Direct deletion via the plugin entry point, disk Registry and loopback HTTP."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from astrbot_plugin_webhook_notifier.core import registry as registry_module
from .test_command_security import collect, sent_credential
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_github_http import BOT, event, whn as whn
from .test_github_qq import GROUP, USER
from .test_markdown import _payload


def url(app, path):
    port = app.plugin._server._runner.addresses[0][1]
    return f"http://127.0.0.1:{port}/webhook/{path}"


async def post(app, address, token, status, *, delivery="initial"):
    async with app.session.post(
        address, headers={"Authorization": f"Bearer {token}"}, json=_payload(id=delivery)
    ) as response:
        assert response.status == status
        body = await response.json()
        if status == 404:
            assert body["data"]["error"] == "not_found"
        elif status == 200:
            assert body["data"]["delivered"]


@pytest.mark.asyncio
async def test_onebot_group_credential_lifecycle_over_http(whn):
    await whn.create("anchor")
    del whn.context.get_platform_inst
    scope = ("aiocqhttp", "10001", "demo")
    create = onebot("new group 20002 demo")
    verify = await apply(whn, create)
    key = sent_credential(create).removeprefix("Bearer Token: ")
    pending = whn.plugin._registry.get_scoped(*scope)
    address = url(whn, pending.path)
    await post(whn, address, key, 403)
    await reload_plugin(whn)
    for item in (
        onebot(verify, group="30003"),
        onebot(verify, group="20002", user="other"),
        onebot(verify + "x", group="20002"),
    ):
        assert "已生效" not in await reply(whn, item)
        assert whn.plugin._registry.get_scoped(*scope) == pending
    assert "已生效" in await reply(whn, onebot(verify, group="20002"))
    await post(whn, address, key, 200)
    assert whn.context._sent_messages[-1][0] == "aiocqhttp:GroupMessage:20002"
    rotate = onebot("rotate demo")
    await collect(whn.plugin, rotate)
    rotated = sent_credential(rotate).removeprefix("Bearer Token: ")
    await post(whn, address, key, 401)
    await post(whn, address, rotated, 200, delivery="rotated")
    await reply(whn, onebot("revoke demo"))
    await post(whn, address, rotated, 403)
    await reply(whn, onebot("delete demo"))
    await post(whn, address, rotated, 404)
    fresh = onebot("new group 20002 demo")
    next_verify = await apply(whn, fresh)
    assert "不存在" in await reply(whn, onebot(verify, group="20002"))
    assert "已生效" in await reply(whn, onebot(next_verify, group="20002"))
    new_address = url(whn, whn.plugin._registry.get_scoped(*scope).path)
    assert address != new_address
    await post(whn, new_address, rotated, 401)
    await post(whn, new_address, sent_credential(fresh).removeprefix("Bearer Token: "), 200)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["delete", "revoke"])
async def test_onebot_verification_cannot_overwrite_reloaded_registry(whn, action):
    await whn.create("anchor")
    create = onebot("new group 20002 demo")
    verify = await apply(whn, create)
    token = sent_credential(create).removeprefix("Bearer Token: ")
    scope = ("aiocqhttp", "10001", "demo")
    address = url(whn, whn.plugin._registry.get_scoped(*scope).path)
    group = onebot(verify, group="20002")
    entered, resume = asyncio.Event(), asyncio.Event()

    async def get_group():
        entered.set()
        await resume.wait()
        return SimpleNamespace(group_owner="10001")

    group.get_group = get_group
    task = asyncio.create_task(reply(whn, group))
    await asyncio.wait_for(entered.wait(), 2)
    await reload_plugin(whn)
    await reply(whn, onebot(f"{action} demo"))
    snapshot = (whn.path / registry_module.REGISTRY_FILENAME).read_bytes()
    resume.set()
    assert "重载" in await asyncio.wait_for(task, 2)
    assert (whn.path / registry_module.REGISTRY_FILENAME).read_bytes() == snapshot
    await reload_plugin(whn)
    assert "不存在" in await reply(whn, onebot(verify, group="20002"))
    await post(whn, address, token, 404 if action == "delete" else 403)


@pytest.mark.asyncio
async def test_late_delivery_failure_warns_against_deleting_replacement(whn):
    original = event("new group current repo")
    replacement = event("new group current repo")

    async def fail_after_recreation(chain):
        await reply(whn, event("delete repo"))
        await apply(whn, replacement)
        raise RuntimeError("late failure")

    original.send = fail_after_recreation
    (warning,) = await collect(whn.plugin, original)
    assert whn.record().path not in warning.text
    assert "同名重建，请忽略" in warning.text and "核对 Endpoint Path" in warning.text
    assert "token delete repo" in warning.text
    assert whn.record().token_hash and whn.record().status == "pending_verification"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["expire", "revoke"])
async def test_unused_credential_cannot_activate_after_expiry_or_revoke(whn, monkeypatch, action):
    await whn.create("anchor")
    if action == "expire":
        monkeypatch.setattr(registry_module, "PENDING_EXPIRY_SECONDS", -1)
    create = event("new group current repo --provider github")
    verify = await apply(whn, create)
    secret = sent_credential(create).removeprefix("GitHub Secret: ")
    if action == "revoke":
        assert "已撤销" in await reply(whn, event("revoke repo"))
    await reload_plugin(whn)
    assert "不存在" in await reply(whn, event(verify, group=True))
    assert (await whn.post(secret))[0] == 403
    assert not whn.http.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [False, True])
async def test_owner_can_delete_without_losing_independent_revoke_semantics(whn, revoke):
    # Keep the listener available on reload even when the tested record is gone.
    await whn.create("anchor")
    create = onebot("new private demo")
    await collect(whn.plugin, create)
    token = sent_credential(create).removeprefix("Bearer Token: ")
    scope = create.get_platform_id(), create.get_sender_id(), "demo"
    original = whn.plugin._registry.get_scoped(*scope)
    address = url(whn, original.path)
    await post(whn, address, token, 200)
    if revoke:
        assert "已撤销" in await reply(whn, onebot("revoke demo"))
        revoked = whn.plugin._registry.get_scoped(*scope)
        assert revoked.status == "revoked" and revoked.revoked_at
        assert "创建失败" in await reply(whn, onebot("new private demo"))
        await reload_plugin(whn)
        assert whn.plugin._registry.get_scoped(*scope) == revoked
        await post(whn, address, token, 403)
    assert "已永久删除" in await reply(whn, onebot("delete demo"))
    await post(whn, address, token, 404)
    assert "不存在" in await reply(whn, onebot("delete demo"))
    await reload_plugin(whn)
    assert whn.plugin._registry.get_scoped(*scope) is None
    await post(whn, address, token, 404)
    reuse = onebot("new private demo")
    await collect(whn.plugin, reuse)
    fresh = whn.plugin._registry.get_scoped(*scope)
    new_token = sent_credential(reuse).removeprefix("Bearer Token: ")
    assert fresh.path != original.path and new_token != token
    await post(whn, address, token, 404)
    await post(whn, url(whn, fresh.path), token, 401)
    await post(whn, url(whn, fresh.path), new_token, 200)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["verify", "expired", "move"])
async def test_delete_cancels_only_its_own_request_and_survives_reload(whn, monkeypatch, stage):
    await whn.create("anchor")
    other_verify = await apply(whn, event("new group current repo", bot="other"))
    if stage == "move":
        await whn.create()
        verify = await apply(whn, event("move repo group current"))
    else:
        with monkeypatch.context() as patch:
            if stage == "expired":
                patch.setattr(registry_module, "PENDING_EXPIRY_SECONDS", -1)
            verify = await apply(whn, event("new group current repo"))
    request_id = whn.record().pending_request_id
    other_request = whn.record(bot="other").pending_request_id
    if stage == "expired":
        await reload_plugin(whn)
        assert whn.record().status == "expired"
    old_url = url(whn, whn.record().path)
    assert "已永久删除" in await reply(whn, event("delete repo"))
    assert whn.record() is None
    assert whn.plugin._registry.get_pending_descriptor(BOT, request_id) is None
    snapshot = json.loads((whn.path / registry_module.REGISTRY_FILENAME).read_bytes())
    assert [item["request_id"] for item in snapshot["pending"].values()] == [other_request]
    await post(whn, old_url, "invalid", 404)
    await reload_plugin(whn)
    assert whn.record() is None
    assert "不存在" in await reply(whn, event(verify, group=True))
    fresh_verify = await apply(whn, event("new group current repo --provider github"))
    fresh = whn.record()
    assert "不存在" in await reply(whn, event(verify, group=True))
    assert whn.record() == fresh
    assert "已生效" in await reply(whn, event(fresh_verify, group=True))
    assert whn.record().status == "active"
    await post(whn, old_url, "invalid", 404)
    assert "已生效" in await reply(whn, event(other_verify, group=True, bot="other"))


@pytest.mark.asyncio
async def test_delete_takes_one_exact_name_including_legacy_records(whn):
    for name in ("default", "demo", "demo-extra"):
        await whn.create(name)
    legacy, _ = whn.plugin._registry.create_private_endpoint(
        BOT, "person", "_demo_", f"{BOT}:FriendMessage:person"
    )
    await reload_plugin(whn)
    assert whn.record("_demo_") == legacy
    path = whn.path / registry_module.REGISTRY_FILENAME
    saved = path.read_bytes()
    for command in ("delete", "delete demo extra"):
        assert "token delete <名称>" in await reply(whn, event(command))
        assert path.read_bytes() == saved
    for command in ("delete !!!", "delete demo!", "delete Demo"):
        assert "不存在" in await reply(whn, event(command))
        assert path.read_bytes() == saved
    assert "已永久删除" in await reply(whn, event("delete _demo_"))
    await reload_plugin(whn)
    assert whn.record("_demo_") is None
    assert all(whn.record(name) for name in ("default", "demo", "demo-extra"))


@pytest.mark.asyncio
async def test_direct_delete_is_owner_only_even_for_admin_and_requires_private_identity(whn):
    await whn.create()
    await apply(whn, event("move repo group current"))
    original = whn.record()
    path = whn.path / registry_module.REGISTRY_FILENAME
    saved = path.read_bytes()
    guild = event("delete repo")
    guild.message_obj.raw_message = SimpleNamespace(author=SimpleNamespace(id="person"))
    for item, reason in (
        (event("delete repo", group=True), "私聊"),
        (event("delete repo", user="other"), "不存在"),
        (event("delete repo", bot="other"), "不存在"),
        (guild, "频道私信"),
    ):
        assert reason in await reply(whn, item)
        assert path.read_bytes() == saved and whn.record() == original
    owner = event("delete repo")
    owner._admin = False
    assert "已永久删除" in await reply(whn, owner)


@pytest.mark.asyncio
async def test_deleted_github_queue_and_secret_cannot_reach_same_name_group(whn):
    secret = await whn.create()
    old = whn.record()
    whn.http.block = USER + "/info"
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    assert (await whn.post(secret, delivery="queued"))[0] == 202
    assert "已永久删除" in await reply(whn, event("delete repo"))
    create = event("new group current repo --provider github")
    verify = await apply(whn, create)
    assert "已生效" in await reply(whn, event(verify, group=True))
    fresh = sent_credential(create).removeprefix("GitHub Secret: ")
    assert fresh != secret and whn.record().path != old.path
    whn.http.resume.set()
    await whn.drain()
    assert whn.http.paths == [USER + "/info"]
    assert (await whn.post(secret))[0] == 401
    assert (await whn.post(fresh, delivery="queued"))[0] == 202
    await whn.drain()
    assert whn.http.paths == [USER + "/info", GROUP + "/bot_state", GROUP + "/messages"]
