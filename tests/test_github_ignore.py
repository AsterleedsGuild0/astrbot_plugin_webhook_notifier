"""Owner commands, persisted ignore rules and signed GitHub deliveries on loopback."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from astrbot_plugin_webhook_notifier.core.registry import (
    REGISTRY_FILENAME,
    RegistryPersistenceError,
)
from .test_command_security import collect
from .test_endpoint_move import apply, onebot, reload_plugin, reply
from .test_github import payload_for
from .test_github_http import BOT, event, issue, whn as whn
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
    secret = await whn.create(
        options="--ignore-sender 12345 --ignore-sender Old --ignore-sender Actions[bot]"
    )
    await reload_plugin(whn)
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
    verify = await apply(whn, event("new group current team --provider github"))
    await reply(whn, event(verify, group=True, user="admin"))
    team = await issue(whn.plugin, f"confirm {verify.split()[1]}")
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
    await whn.create(options="--ignore-sender Legacy")
    await whn.create("default", options="--ignore-sender Keep")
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
        "12345",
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
    assert "未修改" in await reply(whn, event("ignore repo remove 12345"))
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
