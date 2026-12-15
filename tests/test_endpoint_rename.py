"""Exercise plugin commands, disk reload and loopback HTTP without a live bot."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from .test_command_security import collect, sent_credential
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_github_http import BOT, event, issue, whn as whn
from .test_github_qq import GROUP, USER
from .test_omp_v2 import envelope
from astrbot_plugin_webhook_notifier.core import registry as registry_module
from astrbot_plugin_webhook_notifier.core.registry import (
    REGISTRY_FILENAME,
    RegistryPersistenceError,
)


async def load_named_path(app, version):
    # Use the actual v2/v3 writer and test credentials, with the pre-rename URL shape.
    app.config["server"]["port"] = app.plugin._server._runner.addresses[0][1]
    await app.plugin.terminate()
    path = app.path / REGISTRY_FILENAME
    snapshot = json.loads(path.read_bytes())
    assert snapshot["version"] == version
    (record,) = snapshot["records"].values()
    record["path"] = f"u/0123456789ab/{record['name']}"
    path.write_text(json.dumps(snapshot))
    await app.start()
    assert app.record(record["name"]).path == record["path"]


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False])
async def test_fixed_bearer_url_and_move_survive_rename_and_immediate_reuse(whn, legacy):
    command = "new private omp --provider omp --theme dark"
    create = event(command)
    (summary,) = await collect(whn.plugin, create)
    token = sent_credential(create).removeprefix("Bearer Token: ")
    assert f"Endpoint Path: {whn.record('omp').path}" in summary.text
    if legacy:
        await load_named_path(whn, 2)
    original = whn.record("omp")
    base = f"http://127.0.0.1:{whn.plugin._server._runner.addresses[0][1]}/webhook/"
    original_url = base + original.path

    async def send(url, key, number, target):
        body = dict(envelope(), id=f"{number:032x}")
        whn.context.clear_sent()
        whn.http.calls.clear()
        async with whn.session.post(
            url, headers={"Authorization": f"Bearer {key}"}, json=body
        ) as response:
            if target is None:
                assert response.status == 401
            else:
                assert response.status == 200 and (await response.json())["data"]["delivered"]
        if target and ":GroupMessage:" in target:
            assert whn.http.paths == [GROUP + "/bot_state", GROUP + "/messages"]
            assert not whn.context._sent_messages
        else:
            assert [umo for umo, _ in whn.context._sent_messages] == ([target] if target else [])
            assert not whn.http.calls

    await send(original_url, token, 1, create.unified_msg_origin)
    verify = await apply(whn, event("move omp group current"))
    pending = whn.record("omp")
    assert "已改名为 coding-agent" in await reply(whn, event("rename omp coding-agent"))
    assert whn.record("coding-agent") == replace(pending, name="coding-agent")
    assert whn.record("omp") is None
    listing = await reply(whn, event("list"))
    assert "coding-agent\n" in listing and f"Endpoint Path: {original.path}" in listing
    assert "不存在" in await reply(whn, event("theme omp light"))
    reuse = event(command)
    await collect(whn.plugin, reuse)
    fresh = whn.record("omp")
    fresh_token = sent_credential(reuse).removeprefix("Bearer Token: ")
    assert fresh.path != original.path and fresh_token != token
    assert UUID(fresh.path.removeprefix("u/")).version == 4
    await reload_plugin(whn)
    assert whn.record("coding-agent") == replace(pending, name="coding-agent")
    await send(original_url, token, 2, create.unified_msg_origin)
    assert "迁移成功" in await reply(whn, event(verify, group=True))
    await reload_plugin(whn)
    assert whn.record("omp") == fresh
    assert whn.record("coding-agent").path == original.path
    await send(original_url, fresh_token, 3, None)
    await send(base + fresh.path, token, 3, None)
    await send(original_url, token, 3, f"{BOT}:GroupMessage:group-id")
    await send(base + fresh.path, fresh_token, 3, reuse.unified_msg_origin)
    await reply(whn, event("theme coding-agent light"))
    assert whn.record("coding-agent").theme == "light" and whn.record("omp") == fresh


@pytest.mark.asyncio
@pytest.mark.parametrize("move_original", [False, True])
async def test_github_queue_follows_instance_not_reused_name(whn, move_original):
    secret = await whn.create(options="--ignore-sender Author")
    await load_named_path(whn, 3)
    original = whn.record()
    whn.http.block = USER + "/info"
    assert (await whn.post(secret, kind="ping"))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    assert (await whn.post(secret, kind="ping", delivery="queued"))[0] == 202
    await reply(whn, event("rename repo news"))
    assert whn.record("news") == replace(original, name="news")
    fresh = await whn.create()
    moved = "news" if move_original else "repo"
    verify = await apply(whn, event(f"move {moved} group current"))
    assert "迁移成功" in await reply(whn, event(verify, group=True))
    whn.http.resume.set()
    await whn.drain()
    # Changing the original target must still cancel both previously accepted jobs.
    assert whn.http.paths == (
        [USER + "/info"] if move_original else [USER + "/info", USER + "/messages"] * 2
    )
    await reload_plugin(whn)
    assert whn.record("news").path == original.path != whn.record().path
    assert (await whn.post(secret, name="news"))[1]["data"]["skip_reason"] == "ignored_sender"
    assert (await whn.post(secret))[0] == 401
    assert (await whn.post(fresh, name="news"))[0] == 401
    for name, key in (("news", secret), ("repo", fresh)):
        whn.http.calls.clear()
        assert (await whn.post(key, name=name, kind="ping"))[0] == 202
        await whn.drain()
        assert whn.http.paths[-1] == (GROUP if name == moved else USER) + "/messages"


@pytest.mark.asyncio
async def test_pending_github_creation_keeps_challenge_and_owner_confirmation(whn):
    verify = await apply(whn, event("new group current repo --provider github"))
    pending = whn.record()
    assert UUID(pending.path.removeprefix("u/")).version == 4
    await reply(whn, event("rename repo team"))
    await whn.create()
    fresh = whn.record()
    await reload_plugin(whn)
    assert whn.record("team") == replace(pending, name="team")
    assert "名称: team" in await reply(whn, event(verify, group=True))
    await reply(whn, event("rename team alerts"))
    await reload_plugin(whn)
    confirm = f"confirm {pending.pending_request_id}"
    assert "不是原申请者" in await reply(whn, event(confirm, user="other"))
    secret = await issue(whn.plugin, confirm)
    assert whn.record() == fresh and whn.record("alerts").path == pending.path
    assert (await whn.post(secret, name="alerts"))[0] == 202
    await whn.drain()
    assert whn.http.paths == [GROUP + "/bot_state", GROUP + "/messages"]


@pytest.mark.asyncio
@pytest.mark.parametrize("waiting_owner", [False, True])
async def test_uncollected_expired_creation_cannot_release_name(whn, monkeypatch, waiting_owner):
    await whn.create("anchor")
    verify = await apply(whn, event("new group current repo"))
    if waiting_owner:
        assert "token confirm" in await reply(whn, event(verify, group=True))
    original = whn.record()
    path = whn.path / REGISTRY_FILENAME
    before = path.read_bytes()

    class AfterExpiry(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(original.pending_expires_at) + timedelta(seconds=1)

    monkeypatch.setattr(registry_module, "datetime", AfterExpiry)
    text = await reply(whn, event("rename repo news"))
    assert "已过期" in text
    assert text.endswith("/whn token delete repo") and "revoke" not in text
    assert whn.record() == original and whn.record("news") is None
    assert path.read_bytes() == before
    assert "创建失败" in await reply(whn, event("new private repo"))
    if waiting_owner:
        await reload_plugin(whn)
        assert whn.record().status == "expired" and whn.record("news") is None
        assert "不能改名" in await reply(whn, event("rename repo news"))
    assert "已永久删除" in await reply(whn, event("delete repo"))
    assert whn.record() is None


@pytest.mark.asyncio
async def test_expired_move_does_not_block_rename_or_change_delivery(whn, monkeypatch):
    secret = await whn.create()
    original = whn.record()
    monkeypatch.setattr(registry_module, "PENDING_EXPIRY_SECONDS", -1)
    verify = await apply(whn, event("move repo group current"))
    assert "已改名为 news" in await reply(whn, event("rename repo news"))
    assert whn.record() is None and whn.record("news").path == original.path
    await reload_plugin(whn)
    assert whn.record("news") == replace(original, name="news")
    assert "不存在" in await reply(whn, event(verify, group=True))
    assert (await whn.post(secret, name="news"))[0] == 202
    await whn.drain()
    assert whn.http.paths == [USER + "/info", USER + "/messages"]


@pytest.mark.asyncio
async def test_onebot_rename_during_role_lookup_uses_current_name_for_claim(whn):
    verify = await apply(whn, onebot("new group 123 old"))
    item = onebot(verify, group="123")

    async def get_group():
        await reply(whn, onebot("rename old new"))
        await collect(whn.plugin, onebot("new private old"))
        return SimpleNamespace(group_owner="10001")

    item.get_group = get_group
    assert "token rotate new" in await reply(whn, item)
    claim = onebot("rotate new")
    await collect(whn.plugin, claim)
    token = sent_credential(claim).removeprefix("Bearer Token: ")
    await reload_plugin(whn)
    registry = whn.plugin._registry
    record = registry.get_scoped("aiocqhttp", "10001", "new")
    auth = registry.authenticate_delivery(record.path, f"Bearer {token}")
    assert auth.authorized and auth.record.targets[0].umo == "aiocqhttp:GroupMessage:123"


@pytest.mark.asyncio
async def test_rejected_rename_never_writes_or_discloses_another_scope(whn, monkeypatch):
    await whn.create()
    await whn.create("taken")
    await reply(whn, event("revoke taken"))
    await apply(whn, event("new group current pending"))
    await whn.create("elsewhere", bot="other")
    await collect(whn.plugin, event("new private elsewhere", user="other"))
    registry = whn.plugin._registry
    before = registry.list_all_for_admin()
    path = whn.path / REGISTRY_FILENAME
    saved = path.read_bytes()
    command = "rename repo elsewhere"
    guild = event(command)
    guild.message_obj.raw_message = SimpleNamespace(author=SimpleNamespace(id="person"))
    for item, reason in (
        (event(command, user="other"), "不存在"),
        (event(command, bot="other"), "不存在"),
        (event(command, group=True), "私聊"),
        (guild, "频道私信"),
        (event("rename repo"), "用法"),
        (event("rename repo two words"), "用法"),
        (event("rename repo repo"), "占用"),
        (event("rename repo pending"), "占用"),
        (event("rename repo taken"), "占用"),
        (event("rename pending repo"), "占用"),
        (event("rename taken reuse"), "不能改名"),
        (event("rename repo bad/name"), "名称只能"),
        (event("rename repo ..."), "名称只能"),
        (event("rename .repo other"), "名称只能"),
    ):
        assert reason in await reply(whn, item)
        assert path.read_bytes() == saved and registry.list_all_for_admin() == before

    def fail(*args, **kwargs):
        raise RegistryPersistenceError("write failed")

    with monkeypatch.context() as patch:
        patch.setattr(registry, "_atomic_write_bytes", fail)
        assert "保存失败" in await reply(whn, event(command))
    assert path.read_bytes() == saved and registry.list_all_for_admin() == before
    assert "已改名为 elsewhere" in await reply(whn, event(command))
    await reload_plugin(whn)
    assert whn.record() is None and whn.record("elsewhere") is not None
    for record in before:
        if record.name == "elsewhere":
            assert whn.plugin._registry.get_scoped(
                record.owner_platform_id, record.owner_user_id, record.name
            ) == record
