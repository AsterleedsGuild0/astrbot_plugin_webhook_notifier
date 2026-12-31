"""Plugin commands, durable Registry and loopback HTTP; no real QQ traffic."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from .group_creation import delivered_group

from .test_command_security import CommandEvent, collect, sent_credential
from .test_github_http import BOT, event, whn as whn
from .test_github_qq import GROUP, STATE, USER
from .test_markdown import _payload
from .test_omp_v2 import envelope
from .test_server import _VALID_OPENCODE_BODY
from astrbot_plugin_webhook_notifier.core import registry as registry_module
from astrbot_plugin_webhook_notifier.core.models import TargetAlias
from astrbot_plugin_webhook_notifier.core.registry import (
    EndpointRegistry,
    RegistryConflictError,
    RegistryLoadError,
    RegistryPersistenceError,
)


def onebot(command, *, group=None, user="10001"):
    return CommandEvent(
        ("whn " if command.startswith("verify ") else "whn token ") + command,
        private=group is None, sender_id=user, group_id=group
    )


def official(command, *, group=None):
    if group is None:
        return event(command)
    item = event(command, group=True, user="group-admin")
    item.message_obj.raw_message.raw_data["group_openid"] = group
    item.unified_msg_origin = f"{BOT}:GroupMessage:{group}"
    return item


async def reply(app, item):
    (message,) = await collect(app.plugin, item)
    assert not item.sent_chains
    assert "Bearer Token:" not in message.text and "GitHub Secret:" not in message.text
    return message.text


async def apply(app, item):
    if "token new group" in item.message_str:
        (summary,) = await collect(app.plugin, item)
        text = summary.text
        assert sent_credential(item).split()[-1] not in text
    else:
        text = await reply(app, item)
    match = re.search(r"^whn (verify [A-HJ-NP-Z2-9]{8})$", text, re.M)
    assert match, text
    return match[1]


async def reload_plugin(app):
    # Keep the entire original URL, even though the first startup used port 0.
    if app.plugin._server is not None:
        app.config["server"]["port"] = app.plugin._server._runner.addresses[0][1]
    await app.plugin.terminate()
    await app.start()


@pytest.mark.asyncio
@pytest.mark.parametrize("make_event", [onebot, official])
@pytest.mark.parametrize("provider", ["markdown", "omp", "opencode"])
async def test_bearer_moves_with_same_client_and_reload(whn, make_event, provider):
    options = " --theme dark" if provider == "omp" else ""
    create = make_event(f"new private work --provider {provider}{options}")
    (summary,) = await collect(whn.plugin, create)
    token = sent_credential(create)
    path = re.search(r"Endpoint Path: (\S+)", summary.text)[1]
    port = whn.plugin._server._runner.addresses[0][1]
    url = f"http://127.0.0.1:{port}/webhook/{path}"
    headers = {"Authorization": token.replace("Bearer Token: ", "Bearer ")}
    bot = create.get_platform_id()
    scope = bot, create.get_sender_id(), "work"
    original = whn.plugin._registry.get_scoped(*scope)
    private = create.unified_msg_origin
    if provider == "opencode":
        body = dict(_VALID_OPENCODE_BODY)
        headers["X-OpenCode-Event"] = body["event"]
    else:
        body = envelope() if provider == "omp" else _payload()

    if make_event is onebot:
        del whn.context.get_platform_inst  # 恢复测试 Context 的 OneBot 实例查询。
    for target in ("20002", "30003"):
        whn.http.responses[f"/v2/groups/{target}/bot_state"] = STATE

    async def send(number, expected):
        body["id"] = f"{number:032x}"
        whn.http.calls.clear()
        whn.context.clear_sent()
        async with whn.session.post(url, headers=headers, json=body) as response:
            result = await response.json()
            assert response.status == 200 and result["data"]["delivered"], result
        if provider == "omp" and make_event is official and ":GroupMessage:" in expected:
            resource = "/v2/groups/" + expected.split(":")[2]
            assert whn.http.paths == [resource + "/bot_state", resource + "/messages"]
            assert not whn.context._sent_messages
        else:
            assert [umo for umo, _ in whn.context._sent_messages] == [expected]
            assert not whn.http.calls

    await send(1, private)
    previous = private
    for index, target in enumerate(("20002", "30003")):
        selector = target if make_event is onebot else "current"
        verify = await apply(whn, make_event(f"move work group {selector}"))
        await reload_plugin(whn)
        assert "不匹配" in await reply(whn, make_event(verify + "x", group=target))
        await send(2 + index * 3, previous)
        text = await reply(whn, make_event(verify, group=target))
        assert "迁移成功" in text and "confirm" not in text and "rotate" not in text
        assert token.split()[-1] not in text and path not in text
        previous = f"{bot}:GroupMessage:{target}"
        await send(3 + index * 3, previous)
        assert "不存在" in await reply(whn, make_event(verify, group="40004"))
        await reload_plugin(whn)
        await send(4 + index * 3, previous)
        assert whn.plugin._registry.get_scoped(*scope) == replace(
            original, targets=[TargetAlias("default", previous)]
        )
    assert "本人私聊" in await reply(whn, make_event("move work private"))
    await send(8, private)
    await reload_plugin(whn)
    await send(9, private)
    assert whn.plugin._registry.get_scoped(*scope) == original


@pytest.mark.asyncio
async def test_onebot_github_group_verification_move_theme_and_ignore_survive_reload(whn):
    create = onebot("new group 20002 repo --provider github --theme dark --ignore-sender Me")
    verify = await apply(whn, create)
    assert sent_credential(create).startswith("GitHub Secret: ")
    scope = ("aiocqhttp", "10001", "repo")
    await reload_plugin(whn)
    pending = whn.plugin._registry.get_scoped(*scope)
    assert pending.github_adapter == "aiocqhttp" and pending.status == "pending_verification"
    assert pending.theme == "dark" and pending.ignore_senders == ["id:102"]
    member = onebot(verify, group="20002")
    member.get_group = AsyncMock(return_value=SimpleNamespace(group_owner="10002"))
    for item in (
        onebot(verify, group="20002", user="10002"), onebot(verify, group="30003"),
        member, event(verify, group=True, bot="aiocqhttp", user="10001"),
    ):
        assert "验证成功" not in await reply(whn, item)
        assert whn.plugin._registry.get_scoped(*scope) == pending
    assert "验证成功" in await reply(whn, onebot(verify, group="20002"))
    original = whn.plugin._registry.get_scoped(*scope)
    assert original.targets[0].umo == "aiocqhttp:GroupMessage:20002"
    assert "id:102" in await reply(whn, onebot("ignore repo list"))
    assert "id:103" in await reply(whn, onebot("ignore repo add id:103"))
    assert "id:102" not in await reply(whn, onebot("ignore repo remove Me"))
    assert "light" in await reply(whn, onebot("theme repo light"))
    assert "本人私聊" in await reply(whn, onebot("move repo private"))
    verify = await apply(whn, onebot("move repo group 30003"))
    await reload_plugin(whn)
    assert whn.plugin._registry.get_scoped(*scope).targets[0].umo == create.unified_msg_origin
    assert "迁移成功" in await reply(whn, onebot(verify, group="30003"))
    assert whn.plugin._registry.get_scoped(*scope) == replace(
        original, targets=[TargetAlias("default", "aiocqhttp:GroupMessage:30003")],
        theme="light", ignore_senders=["id:103"], ignore_sender_logins={},
    )
    listing = await reply(whn, onebot("list"))
    assert "id:103" in listing and "light" in listing
    await reply(whn, onebot("ignore repo clear"))
    assert not whn.plugin._registry.get_scoped(*scope).ignore_senders


@pytest.mark.asyncio
@pytest.mark.parametrize("official_first", [True, False])
async def test_reused_bot_id_cannot_manage_other_github_adapter(whn, official_first):
    def qq(command):
        return event(command, bot="aiocqhttp", user="10001")

    owner, other = (qq, onebot) if official_first else (onebot, qq)
    create = owner("new private repo --provider github --ignore-sender id:42")
    await collect(whn.plugin, create)
    assert sent_credential(create).startswith("GitHub Secret: ")
    scope = ("aiocqhttp", "10001", "repo")
    original = whn.plugin._registry.get_scoped(*scope)
    for command in (
        "list", "pause repo", "rename repo renamed", "move repo private", "rotate repo",
        "theme repo dark", "ignore repo add Me", "ignore repo list", "revoke repo", "delete repo",
    ):
        text = await reply(whn, other(command))
        assert original.path not in text and "id:42" not in text
        assert whn.plugin._registry.get_scoped(*scope) == original
    for command in ("list --text", "info repo", "test repo"):
        item = other("")
        item.message_str = f"whn {command}"
        text = await reply(whn, item)
        assert not item.direct_summaries and original.path not in text and "id:42" not in text
    assert not whn.lookups and not whn.http.calls and not whn.context._sent_messages


@pytest.mark.asyncio
async def test_github_move_keeps_secret_filters_and_delivery_policy(whn):
    secret = await whn.create(options="--ignore-sender Author")
    original = whn.record()
    whn.http.responses["/v2/groups/next/bot_state"] = STATE

    async def send(number, resource):
        whn.http.calls.clear()
        assert whn.record().path == original.path
        assert (await whn.post(secret, kind="ping", delivery=str(number)))[0] == 202
        await whn.drain()
        assert whn.http.paths == [
            resource + ("/info" if resource == USER else "/bot_state"),
            resource + "/messages",
        ]

    await send(1, USER)
    verify = await apply(whn, event("move repo group current"))
    await send(2, USER)
    text = await reply(whn, official(verify, group="group-id"))
    assert "迁移成功" in text and secret not in text
    await send(3, GROUP)
    verify = await apply(whn, event("move repo group current"))
    await send(4, GROUP)
    await reply(whn, official(verify, group="next"))
    await reload_plugin(whn)
    await send(5, "/v2/groups/next")
    assert whn.record() == replace(
        original, targets=[TargetAlias("default", f"{BOT}:GroupMessage:next")]
    )
    assert (await whn.post(secret))[1]["data"]["skip_reason"] == "ignored_sender"
    whn.http.responses["/v2/groups/next/bot_state"] = dict(
        STATE, allow_proactive_msg=False
    )
    whn.http.calls.clear()
    await whn.post(secret, kind="ping", delivery="denied")
    await whn.drain()
    assert whn.http.paths == ["/v2/groups/next/bot_state"]
    await reply(whn, event("move repo private"))
    await send(6, USER)
    assert whn.record() == original
    whn.config["enable_private_notifications"] = False
    await reload_plugin(whn)
    assert "跳过" in await reply(whn, event("move repo private"))
    whn.http.calls.clear()
    status, response = await whn.post(secret, kind="ping", delivery="disabled")
    assert (
        status == 200
        and response["data"]["skip_reason"] == "private_notifications_disabled"
    )
    assert not whn.http.calls and not whn.other.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup", ["reload", "verify"])
async def test_expired_move_clears_disk_only_for_request_and_allows_retry(
    whn, monkeypatch, cleanup
):
    secret = await whn.create()
    original = whn.record()
    with monkeypatch.context() as patch:
        patch.setattr(registry_module, "PENDING_EXPIRY_SECONDS", -1)
        verify = await apply(whn, event("move repo group current"))
    path = whn.path / "webhook_tokens.json"
    assert json.loads(path.read_text())["pending"]
    if cleanup == "reload":
        await reload_plugin(whn)
    else:
        assert "已过期" in await reply(whn, official(verify, group="group-id"))
    assert json.loads(path.read_text())["pending"] == {}
    assert EndpointRegistry(whn.path).get_scoped(BOT, "person", "repo") == original
    assert "不存在" in await reply(whn, official(verify, group="group-id"))
    assert whn.record() == original
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    assert whn.http.paths == [USER + "/info", USER + "/messages"]
    retry = await apply(whn, event("move repo group current"))
    assert "迁移成功" in await reply(whn, official(retry, group="group-id"))
    assert (await whn.post(secret, delivery="retry"))[0] == 202
    await whn.drain()
    assert whn.http.paths[-2:] == [GROUP + "/bot_state", GROUP + "/messages"]


@pytest.mark.asyncio
async def test_official_owner_scope_pending_replacement_and_failed_write(
    whn, monkeypatch
):
    await whn.create()
    original = whn.record()
    move = "move repo group current"
    guild = event(move)
    guild.message_obj.raw_message = SimpleNamespace(author=SimpleNamespace(id="person"))
    unsupported = event(move)
    unsupported.get_platform_name = lambda: "qq_official_webhook"
    for item in (
        event(move, user="other"),
        event(move, bot="other"),
        event(move, group=True),
        event("move repo private other"),
        event("move repo group 123"),
        guild,
        unsupported,
    ):
        assert "whn verify" not in await reply(whn, item)
        assert whn.record() == original
    first = await apply(whn, event(move))
    verify = await apply(whn, event(move))
    pending = whn.record()
    for item in (
        event(first, group=True),
        event(verify, bot="other", group=True),
        event(verify, group=True, role="member"),
        event(verify, group=True, role="unknown"),
        event(verify),
    ):
        assert "迁移成功" not in await reply(whn, item)
        assert whn.record() == pending
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise RegistryPersistenceError("write failed")

        patch.setattr(whn.plugin._registry, "_atomic_write_bytes", fail)
        assert "保存失败" in await reply(whn, event(verify, group=True))
        assert whn.record() == pending
    await reload_plugin(whn)
    assert "迁移成功" in await reply(whn, event(verify, group=True))
    stale = await apply(whn, event(move))
    for item in (
        event("move repo private other"),
        event("move repo private", user="other"),
    ):
        await reply(whn, item)
        assert whn.record().targets[0].umo == f"{BOT}:GroupMessage:group-id"
    await reply(whn, event("move repo private"))
    assert "不存在" in await reply(whn, event(stale, group=True))
    assert whn.record() == original


@pytest.mark.asyncio
async def test_onebot_move_requires_original_applicant_as_admin_in_named_group(whn):
    await collect(whn.plugin, onebot("new private work"))
    assert "数字群号" in await reply(whn, onebot("move work group current"))
    verify = await apply(whn, onebot("move work group 20002"))
    member = onebot(verify, group="20002")
    member.get_group = AsyncMock(
        return_value=SimpleNamespace(group_owner="someone-else")
    )
    for item in (
        onebot(verify, group="30003"),
        onebot(verify, group="20002", user="other"),
        member,
    ):
        assert "迁移成功" not in await reply(whn, item)
        assert (
            whn.plugin._registry.get_scoped("aiocqhttp", "10001", "work").targets[0].umo
            == "aiocqhttp:FriendMessage:10001"
        )
    admin = onebot(verify, group="20002")
    admin.get_group = AsyncMock(return_value=SimpleNamespace(group_admins=[10001]))
    assert "迁移成功" in await reply(whn, admin)


@pytest.mark.parametrize("revoke", ["owner", "admin", "path"])
def test_revocation_and_same_name_recreation_invalidate_move(tmp_path, revoke):
    registry = EndpointRegistry(tmp_path)
    scope = ("bot", "user", "work")
    original, token = registry.create_private_endpoint(*scope, "bot:FriendMessage:user")
    request, code = registry.move_endpoint(*scope, "qq_official", "current")
    if revoke == "path":
        registry.revoke_endpoint_by_path(original.path)
    elif revoke == "admin":
        registry.revoke_endpoint_by_owner_name(*scope)
    else:
        registry.revoke_endpoint(*scope)
    registry = EndpointRegistry(tmp_path)
    assert registry.get_pending_descriptor("bot", request) is None
    assert not registry.authenticate_delivery(
        original.path, f"Bearer {token}"
    ).authorized
    assert registry.delete_endpoint(*scope)[0] == "deleted"
    replacement, _ = registry.create_private_endpoint(*scope, "bot:FriendMessage:user")
    assert (
        registry.verify_group_endpoint("bot", request, code, None, "group", "admin")[0]
        == "error"
    )
    assert registry.get_scoped(*scope) == replacement
    assert not registry.authenticate_delivery(
        original.path, f"Bearer {token}"
    ).authorized


def test_creation_and_tokenless_are_not_movable(tmp_path):
    registry = EndpointRegistry(tmp_path)
    scope = ("bot", "user", "work")
    _, request, code = delivered_group(registry, *scope, "123")
    with pytest.raises(RegistryConflictError):
        registry.move_endpoint(*scope, "aiocqhttp", "456")
    assert (
        registry.verify_group_endpoint("bot", request, code, "user", "123", "owner")[0]
        == "ok"
    )
    # 旧版已验证但尚未领取凭据的 OneBot 记录。
    next(iter(registry._records.values())).token_hash = ""
    with pytest.raises(RegistryConflictError):
        registry.move_endpoint(*scope, "aiocqhttp", None)
    assert registry.rotate_token(*scope)[0]
    registry.move_endpoint(*scope, "aiocqhttp", None)
    assert registry.get_scoped(*scope).targets == [
        TargetAlias("default", "bot:FriendMessage:user")
    ]


def test_legacy_alias_concurrent_single_use_and_invalid_move_snapshots(tmp_path):
    registry = EndpointRegistry(tmp_path)
    scope = ("bot", "user", "work")
    original, _ = registry.create_private_endpoint(*scope, "bot:FriendMessage:user")
    path = tmp_path / "webhook_tokens.json"
    data = json.loads(path.read_text())
    target = next(iter(data["records"].values()))["targets"][0]
    target["name"] = "ops"
    path.write_text(json.dumps(data))
    registry = EndpointRegistry(tmp_path)
    request, code = registry.move_endpoint(*scope, "qq_official", "current")
    pending = json.loads(path.read_text())
    assert next(iter(pending["records"].values()))["pending_code"] is None
    assert code not in next(iter(pending["pending"].values())).values()

    def verify(group):
        return registry.verify_group_endpoint(
            "bot", request, code, None, group, "owner"
        )[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(verify, ["a", "b"]))
    assert sorted(results) == ["error", "moved"]
    winner = ["a", "b"][results.index("moved")]
    assert EndpointRegistry(tmp_path).get_scoped(*scope) == replace(
        original, targets=[TargetAlias("ops", f"bot:GroupMessage:{winner}")]
    )
    targets = next(iter(pending["records"].values()))["targets"]
    targets.append({"name": "other", "umo": "bot:GroupMessage:other"})
    path.write_text(json.dumps(pending))
    with pytest.raises(RegistryLoadError):
        EndpointRegistry(tmp_path)
    next(iter(data["records"].values()))["targets"] = targets
    path.write_text(json.dumps(data))
    with pytest.raises(RegistryConflictError):
        EndpointRegistry(tmp_path).move_endpoint(*scope, "qq_official", "current")
