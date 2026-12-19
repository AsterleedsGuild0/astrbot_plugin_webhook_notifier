"""Dashboard preferences, durable Registry and loopback OMP deliveries."""
from __future__ import annotations

import json

import pytest

from astrbot_plugin_webhook_notifier.core import registry
from astrbot_plugin_webhook_notifier.core.registry import EndpointRegistry, RegistryConflictError, RegistryLoadError
from .test_command_security import collect, sent_credential
from .test_endpoint_move import apply, reload_plugin
from .test_endpoint_page import page as page
from .test_github_http import BOT, event, whn as whn
from .test_omp_attention import attention
from .test_omp_qq import group as group
from .test_omp_v2 import envelope

pytestmark = pytest.mark.asyncio


async def create(whn, bot=BOT):
    command = event("new private work --provider omp", bot=bot)
    await collect(whn.plugin, command)
    return sent_credential(command).removeprefix("Bearer Token: ")


async def send(whn, row, token, body, reason=None):
    whn.context.clear_sent()
    async with whn.session.post(row["url"], json=body, headers={"Authorization": f"Bearer {token}"}) as response:
        result = await response.json()
        assert response.status == 200, result
    data = result["data"]
    if reason:
        assert result["message"] == "skipped" and data["skip_reason"] == reason
        assert not data["rendered"] and not data["delivered"] and not data["retryable"]
        assert not whn.context._sent_messages
    else:
        assert data["delivered"], result
        assert [umo for umo, _ in whn.context._sent_messages] == [f"{row['bot']}:FriendMessage:person"]


async def test_same_name_other_bot_keeps_inheritance_and_own_history(whn, page):
    daily = await create(whn)
    watch = await create(whn, "other")
    initial = await page()
    rows = {r["bot"]: r for r in initial["endpoints"]}
    assert rows[BOT]["policy"] == {} and rows[BOT]["effective_policy"] == initial["omp_defaults"]
    assert "policy" in rows["other"]["actions"]
    policy = {"types": ["failed", "action_required"], "min_completion_duration_seconds": 3600}
    await page("policy", rows["other"], policy=policy)
    await page("policy", rows["other"], status=409, policy={})
    await page("test", rows["other"], status=409)
    await reload_plugin(whn)
    rows = {r["bot"]: r for r in (await page())["endpoints"]}
    assert rows["other"]["policy"] == policy
    assert rows["other"]["effective_policy"] == {**policy, "notification_mode": "focused"}
    trial = (await page("test", rows["other"]))["test"]
    assert trial["state"] == "skipped" and "通知类型" in trial["message"]
    assert not (await page("history", rows["other"]))["records"]

    for index, (status, scope) in enumerate((
        ("completed", "root"), ("failed", "subagent"), ("action_required", "root"),
        ("aborted", "root"), ("unknown", "root"), ("completed", "subagent"),
    ), 1):
        body = dict(envelope(status), id=f"{index:032x}")
        body["session"]["scope"] = scope
        muted = status == "completed" and scope == "subagent"
        await send(whn, rows[BOT], daily, body, "notification_mode_filtered" if muted else None)
        await send(whn, rows["other"], watch, body,
                   None if status in policy["types"] else "notification_type_filtered")
    assert (await page("history", rows["other"]))["records"][0]["code"] == "notification_type_filtered"
    assert (await page("history", rows[BOT]))["records"][0]["code"] == "notification_mode_filtered"


@pytest.mark.parametrize("resume_first", [True, False])
async def test_pause_and_policy_survive_independent_changes_and_reload(whn, page, resume_first):
    token = await create(whn)
    path = whn.path / "webhook_tokens.json"
    original, = (await page())["endpoints"]
    policy = {"types": ["failed", "action_required"]}
    paused, = (await page("pause", original))["endpoints"]
    await page("policy", original, policy=policy, status=409)
    await page("policy", paused, policy=policy)
    await page("resume", paused, status=409)
    await reload_plugin(whn)
    row, = (await page())["endpoints"]
    assert row["paused"] and row["policy"] == policy
    assert row["url"] == original["url"] and "test" not in row["actions"]
    await send(whn, row, token, envelope(), "endpoint_paused")
    if resume_first:
        await page("resume", row)
    else:
        await page("policy", row, policy={})
    assert json.loads(path.read_bytes())["version"] == 4
    await reload_plugin(whn)
    row, = (await page())["endpoints"]
    if resume_first:
        await send(whn, row, token, envelope(), "notification_type_filtered")
        await send(whn, row, token, dict(envelope("failed"), id="7" * 32))
        await page("policy", row, policy={})
    else:
        await send(whn, row, token, envelope(), "endpoint_paused")
        await page("resume", row)
    assert json.loads(path.read_bytes())["version"] == 2
    await reload_plugin(whn)
    await send(whn, original, token, dict(envelope(), id="6" * 32))


async def test_independent_overrides_track_live_defaults_and_reset_after_reload(whn, page):
    token = await create(whn)
    row, = (await page())["endpoints"]
    whn.plugin._server.set_min_completion_duration_seconds(21)
    response = await page("policy", row, policy={"notification_mode": "all"})
    assert response["omp_defaults"]["min_completion_duration_seconds"] == 21
    row, = response["endpoints"]
    assert row["effective_policy"] == {**response["omp_defaults"], "notification_mode": "all"}
    body = envelope()
    body["session"]["scope"] = "subagent"
    await send(whn, row, token, body, "completion_below_duration_threshold")
    row, = (await page("policy", row, policy={
        "notification_mode": "all", "min_completion_duration_seconds": 20,
    }))["endpoints"]
    # The earlier skip did not consume the event ID. Equality passes the threshold.
    await send(whn, row, token, body)
    row, = (await page("policy", row, policy={"min_completion_duration_seconds": 0}))["endpoints"]
    assert row["effective_policy"]["notification_mode"] == "focused"
    await send(whn, row, token, dict(body, id="2" * 32), "notification_mode_filtered")
    await send(whn, row, token, dict(envelope(), id="3" * 32))
    await page("policy", row, policy={})
    whn.config.update(notification_mode="all", min_completion_duration_seconds=30)
    await reload_plugin(whn)
    data = await page()
    row, = data["endpoints"]
    assert row["policy"] == {} and row["effective_policy"] == data["omp_defaults"]
    await send(whn, row, token, body, "completion_below_duration_threshold")
    body["cycle"] = {"ref": "3" * 32, "partial": True, "reasons": ["missing_start"], "endedAt": body["emittedAt"]}
    await send(whn, row, token, body)


async def test_attention_is_pending_even_when_work_is_not_blocked(whn, page):
    token = await create(whn)
    row, = (await page())["endpoints"]
    pending_only = {"types": ["action_required"], "min_completion_duration_seconds": 3600}
    row, = (await page("policy", row, policy=pending_only))["endpoints"]
    body = attention(urgent=False, blocks=False)
    await send(whn, row, token, body)
    row, = (await page("policy", row, policy={"types": ["completed"]}))["endpoints"]
    await send(whn, row, token, dict(body, id="8" * 32), "notification_type_filtered")


async def test_invalid_policy_and_other_providers_never_change_delivery(whn, page):
    await create(whn)
    secret = await whn.create()
    rows = {r["provider"]: r for r in (await page())["endpoints"]}
    github, row = rows["github"], rows["omp"]
    assert "policy" not in github["actions"] and "policy" not in github and "effective_policy" not in github
    await page("policy", github, policy={"types": ["failed"]}, status=400)
    await page("policy", row, status=400)
    await page("policy", row, policy={}, value="extra", status=400)
    empty = await page("policy", row, policy={"types": []}, status=400)
    assert "暂停" in empty["message"]
    for policy in (
        None, [], {"enable_private_notifications": True}, {"notification_mode": "off"},
        {"notification_mode": None}, {"types": "completed"}, {"types": ["failed", "failed"]},
        {"types": ["failed", {}]}, {"types": ["error"]},
        *({"min_completion_duration_seconds": n} for n in (True, False, None, -1, 3601, 1.5, "0")),
    ):
        await page("policy", row, policy=policy, status=400)
    assert {r["provider"]: r for r in (await page())["endpoints"]} == rows
    path = whn.path / "webhook_tokens.json"
    response = await page("policy", row, policy={"types": ["unknown"]})
    assert json.loads(path.read_bytes())["version"] == 4
    await reload_plugin(whn)
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    current = next(r for r in response["endpoints"] if r["provider"] == "omp")
    await page("policy", current, policy={})
    assert json.loads(path.read_bytes())["version"] == 3


async def test_override_cannot_enable_private_or_platform_delivery(whn, group, page):
    token = await create(whn, "other")
    rows = {r["bot"]: r for r in (await page())["endpoints"]}
    for row in rows.values():
        await page("policy", row, policy={"notification_mode": "all", "min_completion_duration_seconds": 0})
    body = envelope()
    body["session"]["scope"] = "subagent"
    group.adapter._allow_group_proactive_send = False
    result = await group.send(body=body)
    assert result["data"]["skip_reason"] == "proactive_messages_disabled"
    assert not group.html and not group.http.messages
    whn.config["enable_private_notifications"] = False
    await reload_plugin(whn)
    await send(whn, rows["other"], token, body, "private_notifications_disabled")


@pytest.mark.parametrize("expired", [False, True])
async def test_unverified_group_never_gets_an_override(whn, page, monkeypatch, expired):
    if expired:
        monkeypatch.setattr(registry, "PENDING_EXPIRY_SECONDS", -1)
    await apply(whn, event("new group current work --provider omp"))
    if expired:
        assert whn.plugin._registry.expire_stale_pending() == 1
    row, = (await page())["endpoints"]
    assert row["status"] == ("expired" if expired else "pending_verification")
    assert "policy" not in row["actions"] and "policy" not in row and "effective_policy" not in row
    policy = {"types": ["failed"]}
    await page("policy", row, policy=policy, status=400)
    with pytest.raises(RegistryConflictError):
        whn.plugin._registry.set_endpoint_policy(BOT, "person", "work", policy)
    assert not whn.record("work").policy
    assert json.loads((whn.path / "webhook_tokens.json").read_bytes())["version"] == 2


async def test_revoke_by_name_then_path_releases_only_its_own_policy(whn, page):
    token = await create(whn)
    await create(whn, "other")
    rows = {row["bot"]: row for row in (await page())["endpoints"]}
    await page("policy", rows[BOT], policy={"types": ["failed"]})
    other = {"notification_mode": "all"}
    await page("policy", rows["other"], policy=other)
    await send(whn, rows[BOT], token, envelope(), "notification_type_filtered")
    first = next(row for row in (await page())["endpoints"] if row["bot"] == BOT)
    await page("revoke", first)
    await reload_plugin(whn)
    current = {row["bot"]: row for row in (await page())["endpoints"]}
    assert current[BOT]["actions"] == ["delete"] and "policy" not in current[BOT]
    assert current[BOT]["delivery"]["code"] == "notification_type_filtered"
    assert not whn.record("work").policy and current["other"]["policy"] == other
    path = whn.path / "webhook_tokens.json"
    assert json.loads(path.read_bytes())["version"] == 4
    assert whn.plugin._registry.revoke_endpoint_by_path(rows["other"]["path"])[0]
    assert json.loads(path.read_bytes())["version"] == 2
    loaded = EndpointRegistry(whn.path)
    for bot, row in rows.items():
        record = loaded.get_scoped(bot, "person", "work")
        assert record.status == "revoked" and record.path == row["path"] and not record.policy


@pytest.mark.parametrize("status", ["pending_verification", "expired", "revoked"])
async def test_inactive_override_on_disk_is_rejected(whn, page, status):
    await create(whn)
    row, = (await page())["endpoints"]
    await page("policy", row, policy={"types": ["failed"]})
    path = whn.path / "webhook_tokens.json"
    saved = json.loads(path.read_bytes())
    record, = saved["records"].values()
    record["status"] = status
    path.write_text(json.dumps(saved))
    with pytest.raises(RegistryLoadError, match="已激活"):
        EndpointRegistry(whn.path)


async def test_invalid_saved_policy_does_not_silently_revert_to_sending_all(whn, page):
    await create(whn)
    row, = (await page())["endpoints"]
    await page("policy", row, policy={"types": ["failed"]})
    path = whn.path / "webhook_tokens.json"
    saved = json.loads(path.read_bytes())
    record, = saved["records"].values()
    record["policy"]["types"] = []
    path.write_text(json.dumps(saved))
    with pytest.raises(RegistryLoadError, match="通知类型"):
        EndpointRegistry(whn.path)
