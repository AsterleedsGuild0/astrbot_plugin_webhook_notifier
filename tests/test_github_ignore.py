"""Owner commands, persisted ignore rules and signed GitHub deliveries on loopback."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web

from astrbot_plugin_webhook_notifier.core import github_ignore
from astrbot_plugin_webhook_notifier.core.registry import (
    REGISTRY_FILENAME,
    RegistryPersistenceError,
)
from .test_command_security import collect, sent_credential
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_github import payload_for
from .test_github_http import BOT, event, whn as whn
from .test_github_qq import GROUP, USER


async def deliver(app, secret, kind, payload, delivery, *, name="repo", bot=BOT):
    status, result = await app.post(
        secret,
        kind=kind,
        data=json.dumps(payload).encode(),
        delivery=delivery,
        name=name,
        bot=bot,
    )
    await app.drain()
    if status == 200:
        assert result["data"]["skip_reason"] == "ignored_sender"
    else:
        assert status == 202 and result["data"]["queued"]
    return status


@pytest.mark.asyncio
async def test_batch_ignore_survives_reload_without_changing_url_secret_or_target(whn):
    _, secret = whn.plugin._registry.create_private_endpoint(
        BOT,
        "person",
        "repo",
        f"{BOT}:FriendMessage:person",
        provider="github",
        ignore_senders=("12345", "old", "actions[bot]"),
    )
    await whn.plugin.terminate()
    await whn.start()
    original = whn.record()
    assert original.ignore_senders == ["12345", "old", "actions[bot]"]
    payload = payload_for("issue_comment")
    actor = payload["sender"] = {"id": 12345, "login": "renamed"}
    assert await deliver(whn, secret, "issue_comment", payload, "before") == 202
    actor.update(id=42, login="12345")
    assert await deliver(whn, secret, "issue_comment", payload, "numeric-login") == 200
    text = await reply(whn, event("ignore repo add id:12345 id:67890 id:12345"))
    assert text.count("id:12345") == 1 and "id:67890" in text
    assert (
        "login:12345" in text and "login:old" in text and "login:actions[bot]" in text
    )
    assert secret not in text and original.path not in text
    await reload_plugin(whn)
    assert whn.record() == replace(
        original, ignore_senders=[*original.ignore_senders, "id:12345", "id:67890"]
    )
    snapshot = json.loads((whn.path / REGISTRY_FILENAME).read_bytes())
    assert snapshot["version"] == 3
    (saved,) = snapshot["records"].values()
    assert saved["ignore_senders"] == whn.record().ignore_senders
    assert await reply(whn, event("ignore repo list")) == text
    listing = await reply(whn, event("list"))
    assert "id:12345" in listing and "login:12345" in listing
    result = await reply(whn, event("ignore repo remove id:12345"))
    assert "login:12345" in result and "id:12345" not in result
    assert await deliver(whn, secret, "issue_comment", payload, "still-login") == 200
    await reply(whn, event("ignore repo add id:12345"))
    text = await reply(whn, event("ignore repo remove login:12345 login:ACTIONS[bot]"))
    assert (
        "login:12345" not in text and "actions[bot]" not in text and "id:12345" in text
    )
    assert await deliver(whn, secret, "issue_comment", payload, "released-login") == 202
    actor.update(id=12345, login="renamed-again")
    assert await deliver(whn, secret, "issue_comment", payload, "same-id") == 200
    actor.update(id=67890)
    assert await deliver(whn, secret, "issue_comment", payload, "second-id") == 200
    await reply(whn, event("ignore repo remove id:12345 id:67890"))
    await reload_plugin(whn)
    assert whn.record() == replace(original, ignore_senders=["old"])
    assert await deliver(whn, secret, "issue_comment", payload, "after-remove") == 202
    actor.update(login="OLD")
    assert await deliver(whn, secret, "issue_comment", payload, "casefold") == 200
    await reply(whn, event("ignore repo add id:67890"))
    assert "空" in await reply(whn, event("ignore repo clear"))
    await reload_plugin(whn)
    assert whn.record() == replace(original, ignore_senders=[])
    assert "空" in await reply(whn, event("ignore repo list"))
    assert await deliver(whn, secret, "issue_comment", payload, "cleared") == 202
    assert whn.http.paths == [USER + "/info", USER + "/messages"] * 4


@pytest.mark.asyncio
async def test_only_webhook_sender_filters_pushes_replies_and_reviews(whn):
    secret = await whn.create()
    await reply(whn, event("ignore repo add id:12345"))
    me = {"login": "dev", "id": 12345, "name": "Same Name"}
    other = {"login": "collaborator", "id": 67890, "name": "Same Name"}
    push = payload_for("push")
    push["sender"] = me
    push["pusher"] = {"name": "dev", "email": "dev@example.invalid"}
    push["commits"] = [
        {
            "id": "0123456789abcdef" * 2 + "01234567",
            "message": "fix a problem",
            "author": {
                "username": "collaborator",
                "name": "Same Name",
                "email": "other@example.invalid",
            },
        }
    ]
    assert await deliver(whn, secret, "push", push, "my-push") == 200
    push["sender"] = other
    push["commits"][0]["author"].update(username="dev", email="dev@example.invalid")
    assert await deliver(whn, secret, "push", push, "their-push") == 202
    assert "fix a problem" in whn.http.messages[-1]["content"]

    comment = payload_for("issue_comment")
    comment["issue"]["user"] = me
    comment["sender"] = comment["comment"]["user"] = other
    assert await deliver(whn, secret, "issue_comment", comment, "their-reply") == 202
    assert "collaborator" in whn.http.messages[-1]["content"]
    for kind, action in (
        ("issues", "opened"),
        ("pull_request", "closed"),
        ("issue_comment", "created"),
        ("pull_request_review", "submitted"),
        ("pull_request_review_comment", "created"),
    ):
        payload = payload_for(kind, action=action)
        payload["sender"] = dict(me, login="new-login")
        assert await deliver(whn, secret, kind, payload, kind) == 200
    assert len(whn.http.messages) == 2
    ping = payload_for("ping") | {"sender": me}
    assert await deliver(whn, secret, "ping", ping, "ping") == 202
    assert "已连通" in whn.http.messages[-1]["content"]


@pytest.mark.asyncio
async def test_ignore_is_scoped_to_one_bot_owner_and_endpoint(whn):
    private = await whn.create()
    other_bot = await whn.create(bot="other")
    await collect(whn.plugin, event("new private repo --provider github", user="other"))
    create = event("new group current team --provider github")
    verify = await apply(whn, create)
    await reply(whn, event(verify, group=True, user="admin"))
    team = sent_credential(create).removeprefix("GitHub Secret: ")
    original = whn.record("team")
    await reply(whn, event("ignore repo add id:12345"))
    for params in ({"bot": "other"}, {"user": "other"}):
        assert "空" in await reply(whn, event("ignore repo list", **params))
        await reply(whn, event("ignore repo add id:67890", **params))
        await reply(whn, event("ignore repo clear", **params))
    payload = payload_for("issue_comment")
    payload["sender"]["id"] = 12345
    assert await deliver(whn, private, "issue_comment", payload, "a") == 200
    assert (
        await deliver(whn, other_bot, "issue_comment", payload, "a", bot="other") == 202
    )
    assert await deliver(whn, team, "issue_comment", payload, "a", name="team") == 202
    assert whn.other.paths[-1] == USER + "/messages"
    assert whn.http.paths[-1] == GROUP + "/messages"
    await reply(whn, event("ignore team add id:12345"))
    await reply(whn, event("ignore repo remove id:12345"))
    await reload_plugin(whn)
    assert whn.record("team") == replace(original, ignore_senders=["id:12345"])
    assert await deliver(whn, private, "issue_comment", payload, "b") == 202
    assert await deliver(whn, team, "issue_comment", payload, "b", name="team") == 200
    assert whn.http.paths[-1] == USER + "/messages"


@pytest.mark.asyncio
async def test_ignore_rejects_wrong_identity_and_invalid_batches_without_writes(
    whn, monkeypatch
):
    whn.plugin._registry.create_private_endpoint(
        BOT,
        "person",
        "repo",
        f"{BOT}:FriendMessage:person",
        provider="github",
        ignore_senders=("legacy",),
    )
    await whn.create("default", options="--ignore-sender id:789")
    await collect(whn.plugin, event("new private plain"))
    await reply(whn, event("ignore repo add id:12345"))
    registry = whn.plugin._registry
    before = registry.list_all_for_admin()
    path = whn.path / REGISTRY_FILENAME
    saved = path.read_bytes()
    command = "ignore repo clear"
    guild = event(command)
    guild.message_obj.raw_message = SimpleNamespace(author=SimpleNamespace(id="person"))
    mismatched = event(command)
    mismatched.message_obj.raw_message.author.user_openid = "someone-else"
    wrong_origin = event("ignore repo list")
    wrong_origin.unified_msg_origin = f"{BOT}:FriendMessage:someone-else"
    for item, reason in (
        (guild, "频道私信"),
        (mismatched, "C2C"),
        (wrong_origin, "C2C"),
        (onebot(command), "QQ 官方"),
        (event(command, group=True), "私聊"),
        (event("ignore repo list", group=True), "私聊"),
        (event(command, user="other"), "不存在"),
        (event("ignore repo list", bot="other"), "不存在"),
        (event("ignore plain add id:123"), "只适用于 GitHub"),
        (event("ignore .repo clear"), "不存在"),
        (event("ignore ... clear"), "不存在"),
    ):
        text = await reply(whn, item)
        assert reason in text and "id:12345" not in text and "legacy" not in text
    for args in (
        "",
        "repo",
        "repo add",
        "repo remove",
        "repo list extra",
        "repo clear id:12345",
        "repo set id:45",
    ):
        usage = await reply(whn, event(f"ignore {args}"))
        assert "/whn token ignore" in usage and "sender.id" in usage
    for rule in (
        "id:",
        "id:0",
        "id:-1",
        "id:01",
        "id:３",
        "id:1.0",
        "id:9223372036854775808",
        "login:old",
    ):
        assert "未修改" in await reply(whn, event(f"ignore repo add id:77 {rule}"))
    assert "未修改" in await reply(whn, event("ignore repo remove id:12345 login:"))
    assert "id:12345" in await reply(whn, event("ignore repo remove 12345"))
    assert not whn.lookups
    assert path.read_bytes() == saved and registry.list_all_for_admin() == before

    def fail(*args, **kwargs):
        raise RegistryPersistenceError("write failed")

    with monkeypatch.context() as patch:
        patch.setattr(registry, "_atomic_write_bytes", fail)
        for action in ("list", "add id:12345", "remove id:999"):
            assert "id:12345" in await reply(whn, event(f"ignore repo {action}"))
        assert "保存失败" in await reply(whn, event(command))
    assert path.read_bytes() == saved and registry.list_all_for_admin() == before
    text = await reply(whn, event("ignore repo remove login:LEGACY id:12345"))
    assert "空" in text


@pytest.mark.asyncio
async def test_username_batch_persists_ids_only_for_filtering_and_never_resolves_on_read(
    whn,
):
    whn.users["12345"] = {"id": 77, "login": "12345", "name": "Display Name"}
    create = event(
        "new private repo --provider github --ignore-sender 12345 --ignore-sender id:12345"
    )
    (summary,) = await collect(whn.plugin, create)
    assert "12345（id:77）" in summary.text and "id:12345" in summary.text
    assert "Display Name" not in summary.text
    original = whn.record()
    text = await reply(whn, event("ignore repo add me ME Actions[bot] id:102 id:99"))
    assert text.count("Me（id:102）") == 1 and "Actions[bot]（id:103）" in text
    assert whn.lookups == ["12345", "me", "Actions%5Bbot%5D"]
    whn.lookups.clear()
    await reload_plugin(whn)
    assert whn.record() == replace(
        original,
        ignore_senders=["id:77", "id:12345", "id:102", "id:103", "id:99"],
        ignore_sender_logins={
            "id:77": "12345",
            "id:102": "Me",
            "id:103": "Actions[bot]",
        },
    )
    assert await reply(whn, event("ignore repo list")) == text
    assert "Me（id:102）" in await reply(whn, event("list"))
    await reply(whn, event("ignore repo remove 12345 ME actions[BOT] id:99"))
    assert whn.record().ignore_senders == ["id:12345"]
    assert not whn.record().ignore_sender_logins
    assert "id:数字 移除" in await reply(whn, event("ignore repo list"))
    assert "空" in await reply(whn, event("ignore repo clear"))
    assert not whn.lookups


@pytest.mark.asyncio
async def test_renamed_actor_and_reused_login_are_not_confused_with_legacy_rules(whn):
    _, secret = whn.plugin._registry.create_private_endpoint(
        BOT,
        "person",
        "repo",
        f"{BOT}:FriendMessage:person",
        provider="github",
        ignore_senders=("me", "id:455"),
    )
    await whn.plugin.terminate()
    await whn.start()
    before = whn.record()
    assert "Me（id:102）" in await reply(whn, event("ignore repo add Me"))
    await reply(whn, event("ignore repo remove login:me"))
    await reload_plugin(whn)
    assert whn.record() == replace(
        before,
        ignore_senders=["id:455", "id:102"],
        ignore_sender_logins={"id:102": "Me"},
    )
    whn.lookups.clear()
    payload = payload_for("issue_comment")
    payload["sender"] = {"id": 102, "login": "Renamed"}
    assert await deliver(whn, secret, "issue_comment", payload, "renamed") == 200
    payload["sender"] = {"id": 104, "login": "Me"}
    assert await deliver(whn, secret, "issue_comment", payload, "reused") == 202
    assert not whn.lookups

    whn.users["me"] = {"login": "Me", "id": 104}
    await reply(whn, event("ignore repo add Me"))
    await reload_plugin(whn)
    path = whn.path / REGISTRY_FILENAME
    snapshot = path.read_bytes()
    error = await reply(whn, event("ignore repo remove id:455 me"))
    assert "未修改" in error and "id:102" in error and "id:104" in error
    assert path.read_bytes() == snapshot
    whn.users["renamed"] = {"login": "Renamed", "id": 102}
    text = await reply(whn, event("ignore repo add renamed id:104"))
    assert "Renamed（id:102）" in text and "Me（id:104）" in text
    await reply(whn, event("ignore repo remove Me"))
    assert await deliver(whn, secret, "issue_comment", payload, "released") == 202
    assert whn.record().ignore_sender_logins == {"id:102": "Renamed"}
    await reply(whn, event("ignore repo clear"))
    await reload_plugin(whn)
    assert not whn.record().ignore_senders and not whn.record().ignore_sender_logins
    assert whn.lookups == ["Me", "renamed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response,reason",
    [
        (None, "找不到"),
        (asyncio.TimeoutError(), "超时"),
        (aiohttp.ClientConnectionError("private detail"), "网络"),
        (web.Response(status=403, headers={"X-RateLimit-Remaining": "0"}), "限流"),
        (web.Response(status=403), "403"),
        (web.Response(status=429), "限流"),
        (web.Response(status=503, text="private detail"), "503"),
        (
            web.Response(status=302, headers={"Location": "https://example.invalid"}),
            "302",
        ),
        (web.Response(text="private detail"), "无效"),
        (web.Response(body=b"x" * 65537), "过大"),
        ({"id": True, "login": "Bad"}, "无效"),
        ({"id": 0, "login": "Bad"}, "无效"),
        ({"id": 2**63, "login": "Bad"}, "无效"),
        ({"id": 77, "login": "SomeoneElse"}, "无效"),
    ],
)
async def test_lookup_failure_discards_mixed_batch_and_identifies_user(
    whn, response, reason
):
    await whn.create(options="--ignore-sender id:456")
    before = whn.record()
    path = whn.path / REGISTRY_FILENAME
    saved = path.read_bytes()
    whn.users["bad"] = response
    text = await reply(whn, event("ignore repo add id:78 Me Bad Author"))
    assert "未修改" in text and "Bad" in text and reason in text and "id:数字" in text
    assert "private detail" not in text
    assert whn.lookups == ["Me", "Bad"]
    assert whn.record() == before and path.read_bytes() == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["private", "group current"])
async def test_failed_creation_never_issues_a_secret_or_pending_challenge(whn, mode):
    await whn.create()
    path = whn.path / REGISTRY_FILENAME
    before = path.read_bytes()
    item = event(
        f"new {mode} other --provider github --ignore-sender Me --ignore-sender Missing"
    )
    text = await reply(whn, item)
    assert "未创建" in text and "Missing" in text and "找不到" in text
    assert whn.record("other") is None and path.read_bytes() == before


@pytest.mark.asyncio
async def test_scope_syntax_and_entire_batch_are_checked_before_lookup(whn):
    await whn.create()
    await collect(whn.plugin, event("new private plain"))
    await apply(whn, event("new group current team --provider github"))
    path = whn.path / REGISTRY_FILENAME
    before = path.read_bytes()
    cmd = "ignore repo add Me"
    for item in (
        event(cmd, bot="other"),
        event(cmd, user="other"),
        event(cmd, group=True),
        onebot(cmd),
        event("ignore team add Me"),
        event("ignore plain add Me"),
        event("ignore absent add Me"),
        event("ignore repo add Me id:01"),
        event("ignore repo add Me bad/path"),
        event("ignore repo add Me @user"),
        event("ignore repo add " + " ".join(f"user-{n}" for n in range(11))),
        event("new private repo --provider github --ignore-sender Me"),
        event("new group 123 team --provider github --ignore-sender Me"),
        event(
            "new private test --provider github --ignore-sender Me --ignore-sender bad?key"
        ),
    ):
        await reply(whn, item)
    assert not whn.lookups
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_ten_usernames_can_be_mixed_with_ids_and_case_duplicates(whn):
    await whn.create()
    names = [f"user-{n}" for n in range(10)]
    whn.users.update(
        {name: {"login": name, "id": n} for n, name in enumerate(names, 1)}
    )
    await reply(
        whn,
        event("ignore repo add " + " ".join(names) + " USER-1 id:9223372036854775807"),
    )
    assert whn.lookups == names
    assert whn.record().ignore_senders == [f"id:{n}" for n in range(1, 11)] + [
        "id:9223372036854775807"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["recreate", "concurrent-add", "reload"])
async def test_lookup_does_not_overwrite_newer_registry_or_new_instance(
    whn, monkeypatch, during
):
    await whn.create()
    entered, resume = asyncio.Event(), asyncio.Event()
    lookup = github_ignore._lookup

    async def pause(session, username):
        entered.set()
        await resume.wait()
        return await lookup(session, username)

    monkeypatch.setattr(github_ignore, "_lookup", pause)
    task = asyncio.create_task(reply(whn, event("ignore repo add Me")))
    await asyncio.wait_for(entered.wait(), 2)
    if during == "recreate":
        await reply(whn, event("delete repo"))
        await whn.create()
    elif during == "reload":
        await reload_plugin(whn)
    await reply(whn, event("ignore repo add id:789"))
    resume.set()
    text = await asyncio.wait_for(task, 2)
    await reload_plugin(whn)
    if during == "concurrent-add":
        assert whn.record().ignore_senders == ["id:789", "id:102"]
    else:
        assert "未修改" in text
        assert whn.record().ignore_senders == ["id:789"]
        assert not whn.record().ignore_sender_logins
