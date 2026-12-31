"""Synthetic QQ Bots, registered Dashboard API and signed loopback GitHub deliveries."""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

import pytest
from astrbot.api.web import request

from astrbot_plugin_webhook_notifier.core import endpoint_page
from astrbot_plugin_webhook_notifier.core.github_comment import added_mentions
from astrbot_plugin_webhook_notifier.core.models import TargetAlias
from core.qq_delivery import _message
from .test_endpoint_lifecycle import onebot_sessions as onebot_sessions
from .test_endpoint_move import onebot, reload_plugin
from .test_endpoint_page import page as page
from .test_github import ISSUE, parse, payload_for
from .test_github_http import BOT, event, local_upload as local_upload, whn as whn
from .test_github_qq import GROUP, MEDIA, STATE, png_bytes


@pytest.mark.parametrize("kind,action,source", [
    ("issues", "opened", "issue"), ("pull_request", "opened", "pull_request"),
    ("issue_comment", "created", "comment"), ("pull_request_review_comment", "created", "comment"),
    ("pull_request_review", "submitted", "review"), ("discussion_comment", "created", "comment"),
    ("commit_comment", "created", "comment"),
])
def test_only_this_body_mentions_real_users(kind, action, source):
    data = payload_for(kind, action=action)
    for key in ("issue", "pull_request", "discussion"):
        if key in data:
            data[key].update(title="@title", body="@parent")
    data[source]["body"] = (
        "    @indent\n@Me（请核对） @me @org/team @actions[bot] foo@bar.com \\@escaped\n"
        "`@inline` `` `@nested` `` <!-- @note --> [x](https://invalid.example/@url)\n"
        "<blockquote>\n@quoted\n</blockquote> <pre>@example</pre>\n"
        "~~~python\n@hidden\n~~~\n```\n@sample\n```\n- > @nested\n\n> @cited\n@lazy\n\n再请@Other-User。"
    )
    assert parse(kind, data).mention_logins == ("me", "other-user")


@pytest.mark.parametrize("bullet", ["- ", "1. ", "  + ", "1) - "])
@pytest.mark.parametrize("marker", ["~~~", "```"])
def test_list_code_and_quote_boundaries(bullet, marker):
    indent = " " * len(bullet)
    body = (
        f"> cited @quote\n{bullet}{marker}python\n{indent}@example\n{indent}{marker}\n"
        "> another quote\nlazy @continuation\n- @actual\n> cited\n# @heading"
    )
    assert added_mentions(body, "created", None) == ("actual", "heading")


@pytest.mark.parametrize("prefix", ["[](", "<code", "<blockquote", "<pre"])
def test_unclosed_markers_do_not_swallow_valid_text(prefix):
    body = prefix * 2048 + " @actual [@linked](https://example.org/@path)"
    assert added_mentions(body, "created", None) == ("actual",)


@pytest.mark.parametrize("plain", [True, False])
def test_neutralize_native_at_syntax_without_rewriting_destinations(plain):
    payload = payload_for("issue_comment")
    url = "https://example.org/@everyone-guide?ref=@everyone"
    auto = "https://example.org/@everyone"
    bare = "https://example.org/start?who=@everyone"
    payload["comment"]["body"] = (
        f"[@everyone]({url}) <{auto}> {bare} user@everyone.test @everyone-guide "
        "请 @everyone，<qqbot-at-everyone />"
    )
    message = _message(parse("issue_comment", payload), text=plain, image=None)
    text = message["content"] if plain else message["markdown"]["content"]
    assert (f"＠everyone（{url}）" if plain else f"[＠everyone]({url})") in text
    assert auto in text and bare in text and "user@everyone.test @everyone-guide" in text
    assert "请 ＠everyone，" in text and "<qqbot-at-everyone" not in text


def test_edited_body_needs_a_known_previous_value_and_never_repeats_old_names():
    assert added_mentions("@old @new", "edited", {"body": {"from": "@Old `@new`"}}) == ("new",)
    assert not added_mentions("@old @new", "edited", {})
    for kind in ("issues", "pull_request"):
        for action in ("reopened", "closed"):
            data = payload_for(kind, action=action)
            data["issue" if kind == "issues" else "pull_request"].update(body="@old", merged=True)
            assert not parse(kind, data).mention_logins


@pytest.fixture
def bots(whn):
    for bot in (BOT, "other"):
        platform = whn.context.get_platform_inst(bot)
        platform.appid = "app-" + bot
        platform._session_scene.update({"group-id": "group", "team": "group"})
    whn.users["me"]["type"] = whn.users["author"]["type"] = "User"
    whn.users["org"] = {"type": "Organization", "id": 101, "login": "org"}
    whn.users["me"]["avatar_url"] = "https://untrusted.invalid/portrait"
    return whn


async def endpoint(app, page, *, bot=BOT, group="group-id", name="repo"):
    secret = await app.create(name, bot=bot)
    app.plugin._registry.move_known_target(bot, "person", name, f"{bot}:GroupMessage:{group}")
    row = next(r for r in (await page())["endpoints"] if r["name"] == name and r["bot"] == bot)
    target, = row["targets"]
    assert target["mentions"]
    return secret, row, target["key"]


async def interact(app, member, *, bot=BOT, group="group-id", awake=True, client=None, **author):
    item = event("never store this content", bot=bot, group=True, user=member)
    item.bot = client or app.context.get_platform_inst(bot).get_client()
    item._group_id = group
    item.unified_msg_origin = f"{bot}:GroupMessage:{group}"
    item.is_at_or_wake_command = awake
    raw = item.message_obj.raw_message.raw_data
    raw.update(group_openid=group, content="never store this content")
    raw["author"].update(author)
    observer = app.plugin.remember_github_member
    if observer._custom_filter.filter(item, app.config):
        await observer(item)
    assert not item.sent_chains


async def bind(app, page, row, key, member, login="me", user_id="102"):
    target = next(t for t in row["targets"] if t["key"] == key)
    await interact(app, member, bot=row["bot"], group=target["id"], member_nickname="小明")
    snapshot = await page("mention_list", row, target=key)
    return await page("mention_save", row, target=key, login=login, id=user_id, member_openid=member,
                      mapping_revision=snapshot["mapping_revision"])


@pytest.mark.asyncio
async def test_observe_only_bound_interactions_and_admin_managed_group_scope(bots, page):
    app = bots
    await interact(app, "before-binding")
    _, row, key = await endpoint(app, page)
    _, shared, shared_key = await endpoint(app, page, name="second")
    _, other_bot, alternate = await endpoint(app, page, bot="other")
    _, other_group, team = await endpoint(app, page, name="team", group="team")
    assert shared_key == key
    await interact(app, "not-awake", awake=False)
    await interact(app, "wrong-client", client=app.context.get_platform_inst("other").get_client())
    await interact(app, "wrong-user", member_openid="different")
    await interact(app, "unsafe\" />")
    await interact(app, "other-only", bot="other")
    await interact(app, "team-only", group="team")
    assert not (await page("mention_list", row, target=key))["members"]
    for different, target, member in ((other_bot, alternate, "other-only"), (other_group, team, "team-only")):
        snapshot = await page("mention_list", different, target=target)
        assert [m["member_openid"] for m in snapshot["members"]] == [member]
        await page("mention_list", row, target=target, status=400)
    request.username = "not-admin"
    for action in ("mention_list", "mention_lookup", "mention_save", "mention_delete"):
        await page(action, row, target=key, status=403, login="me")
    request.username = "operator"
    assert not app.lookups
    user = (await page("mention_lookup", row, target=key, login="ME"))["user"]
    assert user == {"login": "Me", "id": "102", "avatar": "https://avatars.githubusercontent.com/u/102?v=4"}
    for bad in ("@me", "id:102", "org", "missing", "a/b", "actions[bot]"):
        await page("mention_lookup", row, target=key, login=bad, status=400)
    saved = await bind(app, page, row, key, "real-member")
    await interact(app, "real-member")
    me, = (await page("mention_list", shared, target=key))["members"]
    assert me["name"] == "小明" and me["last_seen"] > 0
    assert saved["mappings"] == [{**user, "member_openid": "real-member"}]
    assert not (await page("mention_list", other_bot, target=alternate))["mappings"]
    change = dict(target=key, mapping_revision=saved["mapping_revision"], id="102", login="me")
    await page("mention_save", row, **change, member_openid="real-member", status=409)
    await page("mention_save", row, **change, previous_id="102", member_openid="team-only", status=409)
    assert (await page("mention_list", shared, target=key))["mappings"] == saved["mappings"]
    await interact(app, "replacement")
    updated = await page("mention_save", shared, target=key, previous_id="102", login="author", id="101",
                         member_openid="replacement", mapping_revision=saved["mapping_revision"])
    assert [(m["id"], m["member_openid"]) for m in updated["mappings"]] == [("101", "replacement")]
    await page("mention_delete", row, target=key, id="101", mapping_revision=saved["mapping_revision"], status=409)
    await reload_plugin(app)
    assert (await page("mention_list", row, target=key)) == updated
    assert not any(b"never store this content" in p.read_bytes() for p in app.path.glob("github_mentions*"))
    deleted = await page("mention_delete", row, target=key, id="101", mapping_revision=updated["mapping_revision"])
    assert not deleted["mappings"] and len(deleted["members"]) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("change,status", [("username", 403), ("route", 409), ("appid", 409), ("owner", 409)])
async def test_save_rechecks_authorization_route_and_identity_after_lookup(bots, page, monkeypatch, change, status):
    _, row, target = await endpoint(bots, page)
    await interact(bots, "member")
    snapshot = await page("mention_list", row, target=target)
    resolve = endpoint_page.resolve_people

    async def changed(names):
        if change == "username":
            request.username = "logged-out"
        elif change == "route":
            bots.plugin._registry.move_known_target(BOT, "person", "repo", f"{BOT}:GroupMessage:team")
        elif change == "appid":
            bots.context.get_platform_inst(BOT).appid = "different"
        else:
            bots.users["me"]["id"] = 999
        return await resolve(names)

    monkeypatch.setattr(endpoint_page, "resolve_people", changed)
    await page("mention_save", row, target=target, login="me", id="102", member_openid="member",
               mapping_revision=snapshot["mapping_revision"], status=status)
    request.username = "operator"
    bots.context.get_platform_inst(BOT).appid = "app-" + BOT
    if change == "route":
        bots.plugin._registry.move_known_target(BOT, "person", "repo", f"{BOT}:GroupMessage:group-id")
    assert await page("mention_list", row, target=target) == snapshot


@pytest.mark.asyncio
async def test_write_snapshot_recomputes_mapping_access_without_contact_lookup(bots, page, monkeypatch):
    _, group, key = await endpoint(bots, page)

    async def no_contacts(*args):
        pytest.fail("write responses must not perform profile lookups")

    monkeypatch.setattr(bots.plugin._sessions, "recipients", no_contacts)
    renamed, = (await page("rename", group, value="renamed"))["endpoints"]
    assert renamed["targets"][0]["mentions"] and renamed["targets"][0]["key"] == key
    bots.context.get_platform_inst(BOT)._session_scene["group-id"] = "channel"
    renamed_again, = (await page("rename", renamed, value="again"))["endpoints"]
    assert "mentions" not in renamed_again["targets"][0]


@pytest.mark.asyncio
async def test_private_revoked_and_channel_targets_are_not_mapping_scopes(bots, page):
    await bots.create()
    row, = (await page())["endpoints"]
    target, = row["targets"]
    assert "mentions" not in target
    await page("mention_list", row, target=target["key"], status=400)
    _, group, key = await endpoint(bots, page, name="group")
    adapter = bots.context.get_platform_inst(BOT)
    adapter._session_scene["group-id"] = "channel"
    await page("mention_lookup", group, target=key, login="me", status=400)
    adapter._session_scene["group-id"] = "group"
    await page("revoke", group)
    await page("mention_list", group, target=key, status=409)
    revoked = next(r for r in (await page())["endpoints"] if r["name"] == "group")
    await page("mention_list", revoked, target=key, status=400)
    assert not bots.lookups


class _OneBotEvent(dict):
    """The native aiocqhttp.Event is a dict subclass, not an object with raw_data."""


@pytest.fixture
def onebot_group(whn, onebot_sessions, monkeypatch):
    monkeypatch.setitem(sys.modules, "aiocqhttp", SimpleNamespace(Event=_OneBotEvent))
    platform, _, umos = onebot_sessions
    platform.get_client()._wsr_api_clients = {"10002": object()}
    umos.update(("aiocqhttp:GroupMessage:20002", "aiocqhttp:GroupMessage:20003"))
    whn.users["me"]["type"] = whn.users["author"]["type"] = "User"
    return platform


async def _observe_onebot(app, *, member="10001", group="20002", awake=True, client=None,
                         raw_type=_OneBotEvent, **changes):
    item = onebot("status", group=group, user=member)
    item.bot = client or app.context.get_platform_inst("aiocqhttp").get_client()
    item.is_at_or_wake_command = awake
    item.unified_msg_origin = f"aiocqhttp:GroupMessage:{member}_{group}"
    raw = raw_type(post_type="message", message_type="group", sub_type="normal", group_id=int(group),
                   self_id=10002, user_id=member, sender={"user_id": member, "card": "群名片", "nickname": "昵称"})
    raw.update(changes)
    item.message_obj = SimpleNamespace(raw_message=raw, self_id="10002")
    observer = app.plugin.remember_github_member
    if observer._custom_filter.filter(item, app.config):
        await observer(item)


async def _onebot_endpoint(page, group="20002"):
    sessions = (await page("sessions", bot="aiocqhttp"))["sessions"]
    key = next(item["key"] for item in sessions if item["id"] == group)
    result = await page("create", bot="aiocqhttp", provider="github", github_adapter="aiocqhttp",
                        target=key, name="repo" + group)
    row = next(row for row in result["endpoints"] if row["targets"][0]["key"] == key)
    assert row["targets"][0]["mentions"]
    return row, key


@pytest.mark.asyncio
async def test_onebot_only_native_addressed_group_authors_can_be_mapped(whn, page, onebot_group):
    await _observe_onebot(whn)
    row, key = await _onebot_endpoint(page)
    other, other_key = await _onebot_endpoint(page, "20003")
    for changes in (
        {"awake": False}, {"client": object()}, {"raw_type": dict}, {"post_type": "notice"},
        {"message_type": "private"}, {"sub_type": "anonymous"}, {"anonymous": {"id": 42}},
        {"group_id": 20003}, {"self_id": 10003}, {"user_id": 10004}, {"sender": {"user_id": 10004}},
        {"member": "10002"}, {"member": "all"}, {"member": "0"}, {"member": "010001"}, {"member": "１２３"},
    ):
        await _observe_onebot(whn, **changes)
    assert not (await page("mention_list", row, target=key))["members"]
    await _observe_onebot(whn, user_id=10001, sender={"user_id": 10001, "card": "群名片", "nickname": "昵称"})
    snapshot = await page("mention_list", row, target=key)
    member, = snapshot["members"]
    assert snapshot["bot_qq"] == "10002" and member["member_qq"] == "10001" and member["name"] == "群名片"
    assert "member_openid" not in member
    empty = await page("mention_list", other, target=other_key)
    assert not empty["members"]
    params = dict(login="me", id="102", mapping_revision=snapshot["mapping_revision"])
    await page("mention_save", row, target=key, **params, member_openid="10001", status=400)
    await page("mention_save", row, target=key, **params, member_qq="10004", status=409)
    await page("mention_save", other, target=other_key, login="me", id="102", member_qq="10001",
               mapping_revision=empty["mapping_revision"], status=409)
    saved = await page("mention_save", row, target=key, **params, member_qq="10001")
    assert saved["mappings"][0]["member_qq"] == "10001"
    await _observe_onebot(whn, member="10004", sender={"user_id": 10004, "nickname": "昵称"})
    updated = await page("mention_save", row, target=key, login="me", id="102", previous_id="102",
                         member_qq="10004", mapping_revision=saved["mapping_revision"])
    assert updated["mappings"][0]["member_qq"] == "10004"
    result = await page("mention_delete", row, target=key, id="102", mapping_revision=updated["mapping_revision"])
    assert not result["mappings"]


@pytest.mark.asyncio
async def test_onebot_account_switch_and_replay_do_not_reuse_mentions(whn, page, onebot_group):
    row, key = await _onebot_endpoint(page)
    await _observe_onebot(whn)
    snapshot = await page("mention_list", row, target=key)
    for login, user_id in (("me", "102"), ("author", "101")):
        snapshot = await page("mention_save", row, target=key, login=login, id=user_id, member_qq="10001",
                              mapping_revision=snapshot["mapping_revision"])
    mentions = whn.plugin._github_mentions
    umo = "aiocqhttp:GroupMessage:20002"
    targets = [TargetAlias("default", umo)]
    notification = parse("issue_comment", json.loads(comment("@me @author", 42)))
    resolved = await mentions.resolve(notification, targets, native=True)
    client = onebot_group.get_client()
    client._wsr_api_clients = {"10003": object()}
    assert not mentions.claim_onebot(umo, resolved)
    current = await page("mention_list", row, target=key)
    assert current["bot_qq"] == "10003" and not current["members"] and not current["mappings"]
    await page("mention_delete", row, target=key, id="102", mapping_revision=snapshot["mapping_revision"], status=409)
    for invalid in (None, {}, ["10002"], {"*": object()}, {10002: object()}, {"10002": object(), "10003": object()}):
        client._wsr_api_clients = invalid
        await page("mention_list", row, target=key, status=400)
        assert not mentions.claim_onebot(umo, resolved)
    client._wsr_api_clients = {"10002": object()}
    assert not mentions.claim(umo, resolved)
    assert mentions.claim_onebot(umo, resolved) == ("10001",)
    assert not mentions.claim_onebot(umo, resolved)
    await reload_plugin(whn)
    whn.lookups.clear()
    assert not await whn.plugin._github_mentions.resolve(notification, targets, native=True)
    assert not whn.lookups
    onebot_group.meta = lambda: SimpleNamespace(name="qq_official", id="aiocqhttp")
    onebot_group.appid = "10002"
    onebot_group._session_scene = {"20002": "group"}
    await page("mention_list", row, target=key, status=400)


@pytest.mark.asyncio
async def test_unavailable_mapping_store_keeps_original_notification(bots, page):
    bots.config["render_mode"] = "html_image"
    secret, row, key = await endpoint(bots, page)
    bots.plugin._github_mentions.path.write_bytes(b"damaged")
    await interact(bots, "someone")
    await page("mention_list", row, target=key, status=503)
    assert (await bots.post(secret, data=comment("review @me", 11)))[0] == 202
    await bots.drain()
    message, = bots.http.messages
    assert message["markdown"]["content"].endswith("review @me")
    assert "<qqbot-at-" not in message["markdown"]["content"] and not bots.lookups


def comment(body, number, action="created"):
    data = payload_for("issue_comment", action=action)
    data["comment"].update(body=body, id=number, member_openid="injected")
    data.update(member_openid="injected", mappings={"102": "injected"}, mention_logins=["author"])
    return json.dumps(data).encode()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["different-id", "no-mapping", "lookup-failed", "text"])
async def test_ordinary_delivery_freezes_original_group_decision_even_after_rename(bots, page, first):
    app = bots
    app.config["render_mode"] = "text" if first == "text" else "html_image"
    secret, row, key = await endpoint(app, page)
    other, _, _ = await endpoint(app, page, name="other")
    if first != "no-mapping":
        await bind(app, page, row, key, "member")
    app.users["old"] = {"login": "Old", "id": 987, "type": "User"}
    if first == "lookup-failed":
        app.users["old"] = asyncio.TimeoutError()
    app.lookups.clear()
    body = comment("请 @old 确认", 175)
    assert (await app.post(secret, data=body))[0] == 202
    await app.drain()
    original, = app.http.messages
    assert "<qqbot-at-user" not in original.get("markdown", original)["content"]
    assert app.lookups == (["old"] if first in ("different-id", "lookup-failed") else [])

    app.config["render_mode"] = "html_image"
    await reload_plugin(app)
    if first == "no-mapping":
        await bind(app, page, row, key, "member")
    app.users["old"] = {"login": "Old", "id": 102, "type": "User"}
    app.lookups.clear()
    assert (await app.post(other, name="other", data=body))[0] == 202
    await app.drain()
    assert "<qqbot-at-user" not in app.http.messages[-1]["markdown"]["content"]
    assert not app.lookups
    assert (await app.post(other, name="other", data=comment("请 @old 确认", 176), delivery="new"))[0] == 202
    await app.drain()
    assert '<qqbot-at-user id="member" />' in app.http.messages[-1]["markdown"]["content"]


@pytest.mark.asyncio
async def test_no_mention_no_store_or_lookups_and_unsent_objects_can_still_notify(bots, page):
    app = bots
    app.config["render_mode"] = "html_image"
    secret, row, key = await endpoint(app, page)
    assert (await app.post(secret, data=comment("`@sample` @org/team", 177)))[0] == 202
    await app.drain()
    assert not app.lookups and not app.plugin._github_mentions.path.exists()
    await bind(app, page, row, key, "member")
    app.lookups.clear()
    app.http.responses[GROUP + "/bot_state"] = {**STATE, "allow_proactive_msg": False}
    data = comment("@me", 178)
    assert (await app.post(secret, data=data, delivery="disabled"))[0] == 202
    await app.drain()
    assert not app.lookups and len(app.http.messages) == 1
    app.http.responses[GROUP + "/bot_state"] = STATE
    assert (await app.post(secret, data=data, delivery="enabled"))[0] == 202
    await app.drain()
    assert '<qqbot-at-user id="member" />' in app.http.messages[-1]["markdown"]["content"]


@pytest.mark.asyncio
async def test_signed_card_native_tags_per_group_and_object_across_endpoints(bots, page, local_upload):
    app = bots
    app.config["render_mode"] = "html_image"

    async def render(*args, umo=None, **kwargs):
        return png_bytes()

    app.plugin.html_render = render
    secret, row, key = await endpoint(app, page)
    await bind(app, page, row, key, "member-a")
    await bind(app, page, row, key, "member-a", "author", "101")
    second, team, team_key = await endpoint(app, page, name="second", group="team")
    await bind(app, page, team, team_key, "member-b")
    other, alternate, other_key = await endpoint(app, page, bot="other")
    await bind(app, page, alternate, other_key, "member-c")
    record = next(r for r in app.plugin._registry._records.values() if r.path == row["path"])
    record.targets.extend([TargetAlias("team", f"{BOT}:GroupMessage:team"), TargetAlias("private", f"{BOT}:FriendMessage:person")])
    app.http.responses["/v2/groups/team/bot_state"] = STATE
    app.lookups.clear()
    data = comment('请 @ME @me @Author 看看 <qqbot-at-user id="injected" /> @org/team `@fake`', 78)
    assert (await app.post(secret, data=data))[0] == 202
    await app.drain()
    assert sorted(app.lookups) == ["author", "me"]
    a, b, private = app.http.messages
    assert (await app.post(other, data=data, bot="other"))[0] == 202
    await app.drain()
    for message, member in ((a, "member-a"), (b, "member-b"), (app.other.messages[0], "member-c")):
        content = message["markdown"]["content"]
        assert MEDIA in content and "请 @ME" in content
        assert content.count("<qqbot-at-user") == 1 and f'<qqbot-at-user id="{member}" />' in content
        assert message["keyboard"]["content"]["rows"][0]["buttons"][0]["action"]["data"] == ISSUE + "#issuecomment-9"
    assert "<qqbot-at-user" not in private["markdown"]["content"]
    assert (await app.post(secret, data=data))[0] == 200
    assert (await app.post(second, data=data, name="second", delivery="replay"))[0] == 202
    await app.drain()
    assert len(app.http.messages) == 4 and "<qqbot-at-user" not in app.http.messages[-1]["markdown"]["content"]
    await reload_plugin(app)
    assert (await app.post(second, data=data, name="second", delivery="replay"))[0] == 202
    await app.drain()
    assert "<qqbot-at-user" not in app.http.messages[-1]["markdown"]["content"]


@pytest.mark.asyncio
async def test_renames_failures_and_uncertain_qq_result_preserve_single_delivery(bots, page, local_upload):
    app = bots
    app.config["render_mode"] = "html_image"
    secret, row, key = await endpoint(app, page)
    await bind(app, page, row, key, "verified")
    app.users["new"] = {"type": "User", "login": "New", "id": 102}
    app.users["me"]["id"] = 555
    app.users["slow"] = asyncio.TimeoutError()
    app.lookups.clear()
    for i, body in enumerate(("@me @absent @slow", "@new @slow", "@new", "@new", "@new")):
        if i == 2:
            app.http.responses[GROUP + "/messages"] = asyncio.TimeoutError()
        if i == 3:
            app.http.responses[GROUP + "/messages"] = {"code": 304061}
        if i == 4:
            app.config["render_mode"] = "text"
            await reload_plugin(app)
            body += ' <qqbot-at-user id="injected" /> <qqbot-at-everyone /> @everyone'
        data = comment(body, i + 100)
        assert (await app.post(secret, delivery=str(i), data=data))[0] == 202
        await app.drain()
        assert len(app.http.messages) == i + 1
        message = app.http.messages[-1]
        content = message.get("markdown", message)["content"]
        assert ('<qqbot-at-user id="verified" />' in content) == (i in (1, 2, 3))
        if i == 4:
            assert "<qqbot-at-" not in content and "@everyone" not in content
    assert app.lookups.count("new") == 3
    await page("add", row, value="author")
    for action in ("edited", "created"):
        data = json.loads(comment("@new", 200, action))
        data["sender"]["id"] = 101
        assert (await app.post(secret, delivery=action, data=json.dumps(data).encode()))[0] == 200
    await app.drain()
    assert len(app.http.messages) == 5 and app.lookups.count("new") == 3
