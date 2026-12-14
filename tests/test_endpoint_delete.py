"""Direct deletion via the plugin entry point, disk Registry and loopback HTTP."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from astrbot_plugin_webhook_notifier.core import registry as registry_module
from .test_command_security import collect, sent_credential
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_github_http import BOT, event, issue, whn as whn
from .test_github_qq import GROUP, USER
from .test_markdown import _payload


def url(app, path):
    port = app.plugin._server._runner.addresses[0][1]
    return f"http://127.0.0.1:{port}/webhook/{path}"


async def post(app, address, token, status):
    async with app.session.post(
        address, headers={"Authorization": f"Bearer {token}"}, json=_payload()
    ) as response:
        assert response.status == status
        body = await response.json()
        if status == 404:
            assert body["data"]["error"] == "not_found"
        elif status == 200:
            assert body["data"]["delivered"]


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
@pytest.mark.parametrize("stage", ["verify", "confirm", "expired", "move"])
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
    request_id = verify.split()[1]
    confirm = f"confirm {request_id}"
    if stage == "confirm":
        assert confirm in await reply(whn, event(verify, group=True))
    if stage == "expired":
        await reload_plugin(whn)
        assert whn.record().status == "expired"
    old_url = url(whn, whn.record().path)
    assert "已永久删除" in await reply(whn, event("delete repo"))
    assert whn.record() is None
    assert whn.plugin._registry.get_pending_descriptor(BOT, request_id) is None
    snapshot = json.loads((whn.path / registry_module.REGISTRY_FILENAME).read_bytes())
    assert [item["request_id"] for item in snapshot["pending"].values()] == [other_verify.split()[1]]
    await post(whn, old_url, "invalid", 404)
    await reload_plugin(whn)
    assert whn.record() is None
    assert "不存在" in await reply(whn, event(confirm))
    assert "不存在" in await reply(whn, event(verify, group=True))
    fresh_verify = await apply(whn, event("new group current repo --provider github"))
    fresh = whn.record()
    assert "不存在" in await reply(whn, event(verify, group=True))
    assert whn.record() == fresh
    assert "token confirm" in await reply(whn, event(fresh_verify, group=True))
    waiting = whn.record()
    assert "不存在" in await reply(whn, event(confirm))
    assert whn.record() == waiting
    await issue(whn.plugin, f"confirm {waiting.pending_request_id}")
    assert whn.record().status == "active"
    await post(whn, old_url, "invalid", 404)
    assert "token confirm" in await reply(whn, event(other_verify, group=True, bot="other"))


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
    verify = await apply(whn, event("new group current repo --provider github"))
    assert "token confirm" in await reply(whn, event(verify, group=True))
    fresh = await issue(whn.plugin, f"confirm {whn.record().pending_request_id}")
    assert fresh != secret and whn.record().path != old.path
    whn.http.resume.set()
    await whn.drain()
    assert whn.http.paths == [USER + "/info"]
    assert (await whn.post(secret))[0] == 401
    assert (await whn.post(fresh, delivery="queued"))[0] == 202
    await whn.drain()
    assert whn.http.paths == [USER + "/info", GROUP + "/bot_state", GROUP + "/messages"]
