"""Loopback HTTP through the registered plugin, with local GitHub users and synthetic QQ."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import re
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import unquote, urlencode

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer as LocalServer
from PIL import Image

from astrbot.api import AstrBotConfig
from astrbot.api.star import Context, StarTools

from .test_command_security import (
    CommandEvent,
    QQOfficialCommandEvent,
    collect,
    sent_credential,
)
from .test_github import COMMIT, DISCUSSION, ISSUE, PR, RELEASE, RUN, SHA, payload_for
from .test_github_qq import BotHTTP, USER, GROUP, COMPLETE, DELETE, MEDIA, platform, png_bytes

from astrbot_plugin_webhook_notifier.core import qq_delivery, server
from astrbot_plugin_webhook_notifier.main import WebhookNotifierPlugin

BOT = "qq-bot-a"
JSON = "application/json"
FORM = "application/x-www-form-urlencoded"
AVATAR = "https://avatars.githubusercontent.com/u/23?v=4"


def event(command, *, bot=BOT, user="person", group=False, role="admin"):
    item = QQOfficialCommandEvent(
        ("whn " if command.startswith("verify ") else "whn token ") + command,
        private=not group,
        sender_id=user,
        raw_data={
            "group_openid": "group-id",
            "author": {"member_openid": user, "member_role": role},
        }
        if group
        else {"author": {"user_openid": user}},
    )
    raw_message = item.message_obj.raw_message
    raw_message.author = SimpleNamespace(**raw_message.raw_data["author"])
    item.get_platform_id = lambda: bot
    item.unified_msg_origin = (
        f"{bot}:GroupMessage:group-id" if group else f"{bot}:FriendMessage:{user}"
    )
    return item


async def issue(plugin, command, *, bot=BOT):
    item = event(command, bot=bot)
    results = await collect(plugin, item)
    assert len(results) == 1 and "Endpoint Path" in results[0].text
    credential = sent_credential(item)
    assert credential.startswith("GitHub Secret: ")
    secret = credential.removeprefix("GitHub Secret: ")
    assert secret not in results[0].text and "Bearer" not in results[0].text
    return secret


def raw(kind="issue_comment"):
    data = payload_for(kind)
    data["sender"]["id"] = 101
    data.update(provider="omp", target="intruder", target_alias="intruder")
    return json.dumps(data, indent=2, ensure_ascii=False).encode() + b"\n"


def signed(body, secret):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Harness:
    def __init__(self, tmp_path, session):
        self.path = tmp_path
        self.session = session
        self.http = BotHTTP()
        self.other = BotHTTP()
        self.lookups = []
        self.avatar_urls = []
        self.avatar_entered = asyncio.Event()
        self.avatar_release = asyncio.Event()
        self.avatar_release.set()
        self.avatar_timeout = False
        self.avatar_image = None
        self.users = {
            "author": {"login": "Author", "id": 101},
            "me": {"login": "Me", "id": 102},
            "actions[bot]": {"login": "Actions[bot]", "id": 103},
        }
        self.context = Context()
        self.context.get_platform_inst = {
            BOT: platform(self.http, BOT),
            "other": platform(self.other, "other"),
        }.get
        self.config = AstrBotConfig(
            server={"host": "127.0.0.1", "port": 0, "body_limit_bytes": 4096},
            render_mode="text",
            enable_private_notifications=True,
        )

    async def start(self):
        self.plugin = WebhookNotifierPlugin(self.context, self.config)
        await self.plugin.initialize()

    async def create(self, name="repo", *, bot=BOT, options=""):
        return await issue(
            self.plugin, f"new private {name} --provider github {options}", bot=bot
        )

    def record(self, name="repo", bot=BOT):
        return self.plugin._registry.get_scoped(bot, "person", name)

    async def post(
        self,
        secret,
        *,
        kind="issue_comment",
        data=None,
        delivery="delivery",
        media=JSON,
        name="repo",
        bot=BOT,
        headers=None,
        chunked=False,
    ):
        body = raw(kind) if data is None else data
        fields = {
            "Content-Type": media,
            "X-GitHub-Event": kind,
            "X-GitHub-Delivery": delivery,
        }
        if secret is not None:
            fields["X-Hub-Signature-256"] = signed(body, secret)
        fields.update(headers or {})
        port = self.plugin._server._runner.addresses[0][1]
        url = f"http://127.0.0.1:{port}/webhook/{self.record(name, bot).path}"
        async with self.session.post(
            url, headers=fields, data=body, chunked=True if chunked else None
        ) as resp:
            return resp.status, await resp.json()

    async def drain(self):
        await asyncio.wait_for(self.plugin._server._github_queue.join(), 3)


@pytest_asyncio.fixture
async def whn(tmp_path, monkeypatch):
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("NETRC", str(tmp_path / "empty.netrc"))
    monkeypatch.setattr(
        StarTools, "get_data_dir", staticmethod(lambda plugin_name: str(tmp_path))
    )
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
        app = Harness(tmp_path, session)

        async def profile(request):
            assert "Authorization" not in request.headers
            value = app.users.get(request.match_info["login"].lower())
            if value is None:
                return web.Response(status=404)
            if isinstance(value, web.Response):
                return value
            return web.json_response(value)

        async def avatar(request):
            assert "Authorization" not in request.headers
            response = web.StreamResponse(headers={"Content-Type": "image/png"})
            await response.prepare(request)
            data = app.avatar_image or png_bytes()
            await response.write(data[:24])
            await response.write(data[24:])
            return response

        users = web.Application()
        users.router.add_get("/users/{login}", profile)
        users.router.add_get("/avatar", avatar)
        original_get = aiohttp.ClientSession.get

        @asynccontextmanager
        async def local_avatar(client, url, **options):
            app.avatar_urls.append(url)
            app.avatar_entered.set()
            await app.avatar_release.wait()
            if app.avatar_timeout:
                raise asyncio.TimeoutError()
            async with original_get(client, api.make_url("/avatar"), **options) as response:
                yield response

        def local_get(client, url, **options):
            if url in (AVATAR, AVATAR[:-1] + "5"):
                assert not options["allow_redirects"] and client.timeout.total == 5
                return local_avatar(client, url, **options)
            assert url.startswith("https://api.github.com/users/")
            assert not options["allow_redirects"] and 0 < client.timeout.total <= 5
            login = url.rsplit("/", 1)[-1]
            app.lookups.append(login)
            value = app.users.get(unquote(login).lower())
            if isinstance(value, Exception):
                raise value
            return original_get(client, api.make_url(f"/users/{login}"), **options)

        async with LocalServer(users, host="127.0.0.1") as api:
            monkeypatch.setattr(aiohttp.ClientSession, "get", local_get)
            await app.start()
            try:
                yield app
            finally:
                await app.plugin.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [
    "new private repo --provider github --ignore-sender Me",
    "new group current repo --provider github --ignore-sender Me",
    "new group current repo",
    "new group current repo --provider omp",
    "new group current repo --provider opencode",
])
async def test_creation_rejects_guild_direct_message_and_mismatched_openid(whn, command):
    guild = event(command)
    guild.message_obj.raw_message = SimpleNamespace(
        author=SimpleNamespace(id="person", username="guild-user"),
        direct_message=True,
        guild_id="guild",
        channel_id="channel",
        raw_data={
            "author": {"id": "person", "username": "guild-user"},
            "direct_message": True,
            "guild_id": "guild",
            "channel_id": "channel",
        },
    )
    registry = whn.path / "webhook_tokens.json"
    before = registry.read_bytes() if registry.exists() else None
    (result,) = await collect(whn.plugin, guild)
    assert "频道私信" in result.text and not guild.sent_chains
    assert whn.record() is None
    assert (registry.read_bytes() if registry.exists() else None) == before
    mismatched = event(command)
    mismatched.message_obj.raw_message.author.user_openid = "someone-else"
    await collect(whn.plugin, mismatched)
    assert not mismatched.sent_chains and whn.record() is None
    assert not whn.lookups

    assert (registry.read_bytes() if registry.exists() else None) == before


@pytest.mark.asyncio
async def test_signed_json_form_scope_and_real_reload(whn, caplog):
    secret = await whn.create(options="--ignore-sender Me --ignore-sender Actions[bot]")
    other = await whn.create(bot="other", options="--ignore-sender Author")
    assert secret != other
    await whn.plugin.terminate()
    await whn.start()
    assert whn.record().ignore_senders == ["id:102", "id:103"]
    assert whn.record().ignore_sender_logins == {"id:102": "Me", "id:103": "Actions[bot]"}
    assert whn.lookups == ["Me", "Actions%5Bbot%5D", "Author"]
    assert secret not in (whn.path / "webhook_tokens.json").read_text()
    body = raw()
    form = urlencode({"payload": body.decode()}).encode()
    for data, media, delivery in [(body, JSON, "a"), (form, FORM, "b")]:
        status, result = await whn.post(
            secret, data=data, media=media + "; charset=utf-8", delivery=delivery
        )
        assert (
            status == 202
            and result["message"] == "accepted"
            and result["data"]["queued"]
        )
    await whn.drain()
    first, second = whn.http.messages
    assert first == second and "example/project · Issue #43" in first["content"]
    assert whn.http.paths == [USER + "/info", USER + "/messages"] * 2
    status, result = await whn.post(other, bot="other", delivery="a")
    assert status == 200 and result["data"]["skip_reason"] == "ignored_sender"
    assert (await whn.post(other, bot="other", delivery="a", kind="ping"))[0] == 202
    await whn.drain()
    assert len(whn.other.messages) == 1 and "已连通" in whn.other.messages[0]["content"]
    assert secret not in caplog.text and other not in caplog.text


@pytest.mark.asyncio
async def test_signature_before_decode_and_filter_and_media_size_limits(whn):
    secret = await whn.create()
    other = await whn.create("second")
    body = raw()
    form = urlencode({"payload": body.decode()}).encode()
    signature = {"X-Hub-Signature-256": signed(body, secret)}
    for kwargs in [
        {},
        {
            "headers": {
                "X-Hub-Signature": "sha1="
                + hmac.new(secret.encode(), body, "sha1").hexdigest()
            }
        },
        {"headers": {"Authorization": f"Bearer {secret}"}},
        {"data": b"not-json"},
        {"kind": "release"},
        {"data": body.rstrip(), "headers": signature},
        {"media": FORM, "data": form, "headers": signature},
    ]:
        assert (await whn.post(None, **kwargs))[0] == 401
    assert (await whn.post(other))[0] == 401
    assert (await whn.post(secret, kind="release"))[0] == 200
    assert (await whn.post(secret, delivery=""))[0] == 400
    assert (await whn.post(secret, data=b"not-json"))[0] == 400
    for malformed in (b"other=value", b"payload={}&payload={}", b"payload=%FF"):
        assert (await whn.post(secret, media=FORM, data=malformed))[0] == 400
    for media in ("text/plain", "application/vendor+json"):
        assert (await whn.post(secret, media=media))[0] == 415
    for chunked in (False, True):
        assert (await whn.post(secret, data=body.ljust(4097), chunked=chunked))[
            0
        ] == 413
    await whn.drain()
    assert not whn.http.calls
    assert (await whn.post(secret, data=body.ljust(4096), chunked=True))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == 1


@pytest.mark.asyncio
async def test_rotate_recreate_and_endpoint_dedupe_identity(whn):
    initial = await whn.create()
    path = whn.record().path
    assert (await whn.post(initial))[0] == 202
    await whn.drain()
    rotated = await issue(whn.plugin, "rotate repo")
    assert (await whn.post(initial, delivery="old"))[0] == 401
    assert (await whn.post(rotated))[0] == 200
    await whn.plugin.terminate()
    await whn.start()
    assert (await whn.post(initial))[0] == 401
    assert (await whn.post(rotated))[0] == 202
    await whn.drain()
    await collect(whn.plugin, event("revoke repo"))
    assert (await whn.post(rotated))[0] == 403
    assert (await whn.post(rotated, media=FORM, data=b"payload=%7B%7D"))[0] == 403
    await collect(whn.plugin, event("delete repo"))
    fresh = await whn.create()
    assert whn.record().path != path and len({initial, rotated, fresh}) == 3
    assert (await whn.post(rotated))[0] == 401
    assert (await whn.post(fresh))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == 3


@pytest.mark.asyncio
async def test_official_group_verification_and_owner_only_secret(whn):
    request = event("new group current team --provider github --ignore-sender Me")
    (summary,) = await collect(whn.plugin, request)
    secret = sent_credential(request).removeprefix("GitHub Secret: ")
    assert request.actions == ["send", "send"] and secret not in summary.text
    assert "Me（id:102）" in summary.text and "群验证通过后生效" in summary.text
    verify = re.search(r"whn (verify \S+)", summary.text)[1]
    pending = whn.record("team")
    assert pending.token_hash and not pending.targets
    saved = (whn.path / "webhook_tokens.json").read_text()
    assert secret not in saved and json.loads(saved)["version"] == 3
    await whn.create("anchor")
    assert (await whn.post(secret, name="team"))[0] == 403
    await whn.plugin.terminate()
    await whn.start()
    for target in [
        event(verify, bot="other", group=True),
        event(verify, group=True, role="member"),
        event(verify + "x", group=True),
    ]:
        (result,) = await collect(whn.plugin, target)
        assert "❌" in result.text and not target.sent_chains
        assert whn.record("team") == pending
    admin = event(verify, group=True, user="admin")
    (result,) = await collect(whn.plugin, admin)
    assert "已生效" in result.text and secret not in result.text and not admin.sent_chains
    assert not whn.context._sent_messages and not whn.http.calls
    assert whn.record("team").token_hash == pending.token_hash
    assert whn.record("team").ignore_senders == ["id:102"]
    assert whn.record("team").ignore_sender_logins == {"id:102": "Me"}
    assert (await whn.post(secret, name="team"))[0] == 202
    await whn.drain()
    assert whn.http.paths == [GROUP + "/bot_state", GROUP + "/messages"]
    again = event(verify, group=True)
    again.message_obj.raw_message.raw_data["group_openid"] = "wrong"
    assert "不存在" in (await collect(whn.plugin, again))[0].text
    assert not again.sent_chains and whn.record("team").targets[0].umo == f"{BOT}:GroupMessage:group-id"
    rotated = await issue(whn.plugin, "rotate team")
    assert (await whn.post(secret, name="team"))[0] == 401
    assert (await whn.post(rotated, name="team", delivery="rotated"))[0] == 202
    await whn.drain()
    await collect(whn.plugin, event("revoke team"))
    assert (await whn.post(rotated, name="team"))[0] == 403
    await collect(whn.plugin, event("delete team"))
    fresh = event("new group current team --provider github")
    (summary,) = await collect(whn.plugin, fresh)
    next_verify = re.search(r"whn (verify \S+)", summary.text)[1]
    await collect(whn.plugin, event(next_verify, group=True, role="owner"))
    assert whn.record("team").path != pending.path
    assert (await whn.post(rotated, name="team"))[0] == 401
    key = sent_credential(fresh).removeprefix("GitHub Secret: ")
    assert (await whn.post(key, name="team"))[0] == 202
    await whn.drain()


@pytest.mark.asyncio
async def test_unsupported_commands_and_private_switch(whn):
    unsupported = CommandEvent("whn token new private bad --provider github", private=True)
    unsupported.get_platform_name = lambda: "qq_official_webhook"
    (result,) = await collect(whn.plugin, unsupported)
    assert "OneBot 或 QQ 官方 Bot" in result.text and not unsupported.sent_chains
    for target in [
        event("new private bad --ignore-sender author"),
        event("new private bad --provider github --ignore-sender"),
        event("new private bad --provider github --ignore-sender=me"),
        event("new private bad --provider github --ignore-sender --theme dark"),
        event("new private bad --provider github", group=True),
    ]:
        (result,) = await collect(whn.plugin, target)
        assert "❌" in result.text and not target.sent_chains
    assert not whn.plugin._registry.list_all_for_admin()
    whn.plugin._sender._enable_private_notifications = False
    secret = await whn.create()
    status, result = await whn.post(secret)
    assert (
        status == 200
        and result["data"]["skip_reason"] == "private_notifications_disabled"
    )
    await whn.drain()
    assert not whn.http.calls


@pytest.mark.asyncio
async def test_concurrent_replay_queue_full_and_release(whn, monkeypatch):
    monkeypatch.setattr(server, "GITHUB_QUEUE_CAPACITY", 1)
    whn.http.block = USER + "/messages"
    secret = await whn.create()
    responses = await asyncio.gather(*(whn.post(secret) for _ in range(8)))
    assert sorted(status for status, _ in responses) == [200] * 7 + [202]
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    assert (await whn.post(secret, delivery="two"))[0] == 202
    assert (await whn.post(secret, delivery="two"))[0] == 200
    assert (await whn.post(secret, delivery="three"))[0] == 503
    whn.http.resume.set()
    await whn.drain()
    assert (await whn.post(secret, delivery="three"))[0] == 202
    assert (await whn.post(secret))[0] == 200
    await whn.drain()
    assert len(whn.http.messages) == 3


@pytest.mark.asyncio
async def test_queue_rejection_does_not_evict_completed_delivery(whn, monkeypatch):
    monkeypatch.setattr(server, "GITHUB_QUEUE_CAPACITY", 1)
    secret = await whn.create()
    whn.plugin._server._github_store = server.IdempotencyStore(capacity=3)

    async def post(label):
        payload = payload_for("issue_comment")
        payload["comment"]["body"] = f"delivery-{label}"
        status, _ = await whn.post(
            secret, delivery=label, data=json.dumps(payload).encode()
        )
        return status

    assert await post("A") == 202
    await whn.drain()
    whn.http.block = USER + "/messages"
    assert await post("B") == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    assert await post("C") == 202
    assert await post("D") == 503
    assert await post("B") == 200
    assert await post("C") == 200
    whn.http.resume.set()
    await whn.drain()
    assert await post("A") == 200
    assert await post("D") == 202
    await whn.drain()
    assert len(whn.http.messages) == 4
    for label, message in zip("ABCD", whn.http.messages):
        assert f"delivery-{label}" in message["content"]


@pytest.mark.asyncio
async def test_delivery_cache_expires_after_processing(whn, monkeypatch):
    secret = await whn.create()
    clock = [1]
    store = whn.plugin._server._github_store
    monkeypatch.setattr(store, "_clock", lambda: clock[0])
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    clock[0] += store.ttl_seconds - 1
    assert (await whn.post(secret))[0] == 200
    clock[0] += 1
    assert (await whn.post(secret))[0] == 202
    await whn.drain()
    assert len(whn.http.messages) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revoke", "migrate", "renderer"])
async def test_target_is_checked_after_avatar_before_t2i(whn, monkeypatch, local_upload, change):
    whn.config["render_mode"] = "html_image"
    started, resume = whn.avatar_entered, whn.avatar_release
    resume.clear()
    calls = []

    async def render(template, data, *, umo=None, **kwargs):
        calls.append(umo)
        return png_bytes()

    whn.plugin.html_render = render
    secret = await whn.create()
    sender = whn.plugin._server._sender
    select = sender.github_render_umo
    choices = []

    def select_renderer(umos, **options):
        choices.append(resume.is_set())
        return select(umos, **options)

    monkeypatch.setattr(sender, "github_render_umo", select_renderer)
    payload = payload_for("issue_comment")
    payload["comment"]["user"]["avatar_url"] = AVATAR
    assert (await whn.post(secret, data=json.dumps(payload).encode()))[0] == 202
    await asyncio.wait_for(started.wait(), 3)
    if change == "revoke":
        await collect(whn.plugin, event("revoke repo"))
    elif change == "migrate":
        (summary,) = await collect(whn.plugin, event("move repo group current"))
        verify = re.search(r"whn (verify \S+)", summary.text)[1]
        await collect(whn.plugin, event(verify, group=True))
        assert whn.record().targets[0].umo == f"{BOT}:GroupMessage:group-id"
    resume.set()
    await whn.drain()
    if change == "renderer":
        assert choices == [True] and calls == [f"{BOT}:FriendMessage:person"]
        assert whn.http.paths.count(USER + "/info") == 1
    else:
        assert not choices and not calls
        assert whn.http.paths == [USER + "/info"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rebuild", [False, True])
async def test_revocation_during_render_drops_running_and_queued_work(whn, rebuild):
    whn.config["render_mode"] = "html_image"
    started, resume = asyncio.Event(), asyncio.Event()

    async def render(template, data, *, umo=None, **kwargs):
        assert umo == f"{BOT}:FriendMessage:person"
        assert "Issue 新评论" in data["rendered_html"]
        started.set()
        await resume.wait()
        return png_bytes()

    whn.plugin.html_render = render
    secret = await whn.create()
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(started.wait(), 3)
    assert (await whn.post(secret, delivery="queued"))[0] == 202
    await collect(whn.plugin, event("revoke repo"))
    if rebuild:
        await collect(whn.plugin, event("delete repo"))
        await whn.create()
    resume.set()
    await whn.drain()
    assert whn.http.paths == [USER + "/info"]


@pytest.fixture
def local_upload(monkeypatch):
    @asynccontextmanager
    async def put(url, **kwargs):
        yield SimpleNamespace(
            status=200, headers={"ETag": hashlib.md5(kwargs["data"]).hexdigest()}
        )

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(put=put)

    monkeypatch.setattr(qq_delivery, "aiohttp", SimpleNamespace(ClientSession=session))


@pytest_asyncio.fixture
async def avatar_card(whn, local_upload, monkeypatch):
    whn.config["render_mode"] = "html_image"
    whn.now = 1_800_000_000
    whn.plugin._github_avatars._clock = lambda: whn.now
    rendered = []
    card = png_bytes()

    async def render(self, template, data, *, umo=None, **kwargs):
        rendered.append(data["rendered_html"])
        return card

    monkeypatch.setattr(WebhookNotifierPlugin, "html_render", render)
    secrets = {"repo": await whn.create()}

    async def send(name="repo", url=AVATAR):
        if name not in secrets:
            secrets[name] = await whn.create(name)
        payload = payload_for("issue_comment")
        payload["comment"]["user"]["avatar_url"] = url
        body = json.dumps(payload).replace("example/project", f"example/{name}").encode()
        count = len(whn.http.messages)
        assert (await whn.post(
            secrets[name], data=body, delivery=f"card-{count}", name=name,
        ))[0] == 202
        await whn.drain()
        assert len(whn.http.messages) == count + 1
        assert MEDIA in whn.http.messages[-1]["markdown"]["content"]
        [html] = rendered
        rendered.clear()
        assert name in html and "githubusercontent" not in html
        match = re.search(r"data:image/png;base64,([A-Za-z0-9+/=]+)", html)
        if not match:
            assert 'class="avatar">W</div>' in html and "<img" not in html
            return None
        with Image.open(io.BytesIO(base64.b64decode(match[1]))) as avatar:
            return avatar.getpixel((0, 0))[:3]

    return send


def blue_avatar():
    buffer = io.BytesIO()
    Image.new("RGB", (48, 48), "blue").save(buffer, "PNG")
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_avatar_cross_repo_reload_and_new_version(whn, avatar_card):
    white = (255, 255, 255)
    assert await avatar_card() == white
    whn.avatar_image = blue_avatar()
    assert await avatar_card() == white
    assert await avatar_card("another") == white
    await whn.plugin.terminate()
    await whn.start()
    whn.plugin._github_avatars._clock = lambda: whn.now
    assert await avatar_card() == white
    version = AVATAR[:-1] + "5"
    assert await avatar_card(url=version) == (0, 0, 255)
    assert await avatar_card() == white
    assert whn.avatar_urls == [AVATAR, version]


@pytest.mark.asyncio
async def test_avatar_stale_cards_do_not_wait_for_timeout_or_refresh(whn, avatar_card):
    white = (255, 255, 255)
    assert await avatar_card() == white
    whn.now += 7 * 86400 - 1
    assert await avatar_card() == white
    assert whn.avatar_urls == [AVATAR]
    whn.now += 1
    whn.avatar_image = blue_avatar()
    for timeout in (True, False):
        whn.avatar_timeout = timeout
        whn.avatar_release.clear()
        whn.avatar_entered.clear()
        assert await avatar_card() == white
        await asyncio.wait_for(whn.avatar_entered.wait(), 1)
        [refresh] = whn.plugin._github_avatars._pending.values()
        assert await avatar_card() == white
        assert not refresh.done()
        whn.avatar_release.set()
        await asyncio.wait_for(refresh, 2)
    assert await avatar_card() == (0, 0, 255)
    assert whn.avatar_urls == [AVATAR] * 3


@pytest.mark.asyncio
async def test_avatar_cold_timeout_uses_initial_until_retry(whn, avatar_card):
    whn.avatar_timeout = True
    assert await avatar_card() is None
    whn.avatar_timeout = False
    whn.now += 59
    assert await avatar_card() is None
    assert whn.avatar_urls == [AVATAR]
    whn.now += 1
    assert await avatar_card() == (255, 255, 255)
    assert whn.avatar_urls == [AVATAR, AVATAR]


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_unload_cancels_avatar_download_and_preserves_prior_png(whn, avatar_card, stale):
    if stale:
        assert await avatar_card() == (255, 255, 255)
        whn.now += 7 * 86400
    whn.avatar_entered.clear()
    whn.avatar_release.clear()
    if stale:
        assert await avatar_card() == (255, 255, 255)
    else:
        payload = payload_for("issue_comment")
        payload["comment"]["user"]["avatar_url"] = AVATAR
        secret = await whn.create("blocked")
        assert (await whn.post(secret, name="blocked", data=json.dumps(payload).encode()))[0] == 202
    await asyncio.wait_for(whn.avatar_entered.wait(), 1)
    [download] = whn.plugin._github_avatars._pending.values()
    await asyncio.wait_for(whn.plugin.terminate(), 2)
    assert download.cancelled()
    assert len(list((whn.path / "github_avatars").glob("*.png"))) == int(stale)
    assert len(whn.http.messages) == (2 if stale else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [False, True])
async def test_review_avatar_and_native_body_through_queue(whn, local_upload, fallback):
    whn.config["render_mode"] = "html_image"
    payload = payload_for("pull_request_review", action="submitted")
    payload["review"]["user"]["avatar_url"] = AVATAR
    payload["review"]["body"] = f"建议 [定位]({PR}#discussion_r12)"
    payload["sender"]["avatar_url"] = "https://avatars.githubusercontent.com/u/99?v=4"
    seen = []

    async def render(template, data, *, umo=None, **kwargs):
        seen.append(data["rendered_html"])
        if fallback:
            raise TimeoutError()
        return png_bytes()

    whn.plugin.html_render = render
    secret = await whn.create()
    assert (await whn.post(secret, data=json.dumps(payload).encode(), kind="pull_request_review"))[0] == 202
    await whn.drain()
    [html] = seen
    assert "data:image/png;base64," in html and "githubusercontent" not in html
    assert "Reviewer" in html and "建议" not in html
    [message] = whn.http.messages
    content = message["markdown"]["content"]
    assert content.count(payload["review"]["body"]) == 1
    assert (MEDIA in content) != fallback
    buttons = message["keyboard"]["content"]["rows"][0]["buttons"]
    assert [b["action"]["data"] for b in buttons] == [PR + "#pullrequestreview-9", PR]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,parent,size,count,anchor",
    [
        ("issue_comment", ISSUE, 0, 0, "#issuecomment-9"),
        ("issue_comment", PR, 516, 1, "#issuecomment-9"),
        ("pull_request_review_comment", PR, 1099, 5, "#discussion_r9"),
        ("discussion_comment", DISCUSSION, 516, 2, "#discussioncomment-9"),
        ("commit_comment", COMMIT, 516, 2, "#commitcomment-9"),
    ],
)
@pytest.mark.parametrize("fallback", [False, True])
async def test_comment_delivery(whn, local_upload, kind, parent, size, count, anchor, fallback):
    whn.config["render_mode"] = "html_image"
    payload = payload_for(kind, pr_comment=parent == PR)
    body = "**已复测**，请运行 `check`。"
    if size:
        refs = "\n".join(
            f"- [源码 {i}](https://github.com/example/lib/blob/v1/file.py#L{i}-L{i+10})"
            for i in range(1, count + 1)
        )
        body += "\n\n> 验证记录\n\n" + refs + "\n\n完整结尾"
        body = body.replace("验证记录", "验证记录" + "测" * (size - len(body)))
    payload["comment"]["body"] = body
    seen = []

    async def render(template, data, *, options, umo=None, **kwargs):
        seen.append((data["rendered_html"], options))
        if fallback:
            raise TimeoutError()
        return png_bytes()

    whn.plugin.html_render = render
    secret = await whn.create()
    data = json.dumps(payload, ensure_ascii=False).encode()
    assert (await whn.post(secret, data=data, kind=kind))[0] == 202
    await whn.drain()
    [(html, options)] = seen
    title = SHA[:7] if kind == "commit_comment" else "解决渲染问题"
    assert "已复测" not in html and "Writer" in html and title in html
    assert options["viewport_width"] == 780 and options["full_page"]
    if kind == "pull_request_review_comment":
        assert "src/hello.py" in html
    [message] = whn.http.messages
    assert message["msg_type"] == 2
    header, content = message["markdown"]["content"].split("\n\n", 1)
    assert content == body.replace("`check`", "「check」")
    if fallback:
        assert "Writer" in header and MEDIA not in header and COMPLETE not in whn.http.paths
    else:
        assert header == f"![通知卡片 #812px #372px]({MEDIA})"
        assert whn.http.paths[-1] == DELETE and whn.http.paths.count(DELETE) == 1
    [row] = message["keyboard"]["content"]["rows"]
    assert [b["action"]["data"] for b in row["buttons"]] == [parent + anchor, parent]


@pytest.mark.asyncio
async def test_signed_repository_events_share_delivery_and_sender_checks(whn):
    secret = await whn.create(options="--ignore-sender id:102")
    for kind, action in [
        ("release", "published"), ("workflow_run", "completed"),
        ("discussion", "created"), ("discussion_comment", "created"),
        ("pull_request_review_thread", "resolved"), ("create", ""),
        ("delete", ""), ("commit_comment", "created"),
    ]:
        payload = payload_for(kind, action=action)
        payload["sender"]["id"] = 102
        status, response = await whn.post(
            secret, kind=kind, delivery=kind, data=json.dumps(payload).encode()
        )
        assert status == 200 and response["data"]["skip_reason"] == "ignored_sender"
        payload["sender"]["id"] = 101
        args = dict(kind=kind, delivery=kind, data=json.dumps(payload).encode())
        assert (await whn.post(None, **args))[0] == 401
        assert (await whn.post(secret, **args))[0] == 202
        assert (await whn.post(secret, **args))[0] == 200
    await whn.drain()
    assert len(whn.http.messages) == 8
    assert "第一版 · v1" in whn.http.messages[0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["commit_comment", "discussion_comment"])
async def test_new_comment_plain_text(whn, kind):
    secret = await whn.create()
    payload = payload_for(kind)
    link = "https://github.com/example/lib/blob/v1/file.py#L2-L9"
    payload["comment"]["body"] = "测" * 300 + f"\n- [源码]({link})\n- 完整结尾"
    data = json.dumps(payload, ensure_ascii=False).encode()
    assert (await whn.post(secret, kind=kind, data=data))[0] == 202
    await whn.drain()
    [message] = whn.http.messages
    assert message["msg_type"] == 0
    assert "测" * 300 + f"\n- 源码（{link}）\n- 完整结尾" in message["content"]
    assert payload["comment"]["html_url"] in message["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("prerelease,label", [(False, "正式版发布"), (True, "预发布版")])
async def test_official_release_notes_in_card_only_with_release_button(whn, local_upload, prerelease, label):
    whn.config["render_mode"] = "html_image"
    cards = []

    async def render(template, data, *, umo=None, **kwargs):
        cards.append(data["rendered_html"])
        return png_bytes()

    whn.plugin.html_render = render
    secret = await whn.create()
    payload = payload_for("release", action="published", private=True)
    payload["release"].update(prerelease=prerelease, body=(
        "## 修复\n- 恢复 `TLS` 连接\n- 兼容 [代理](https://example.org/notes)\n"
        "![截图](https://example.org/image)\n<!-- hidden -->"
    ))
    status, _ = await whn.post(secret, kind="release", data=json.dumps(payload).encode())
    assert status == 202
    await whn.drain()
    [html] = cards
    assert label in html and "更新内容" in html and "• 恢复 <code>TLS</code>" in html
    assert "兼容 代理" in html and "example.org" not in html and "hidden -->" not in html
    [message] = whn.http.messages
    assert MEDIA in message["markdown"]["content"] and "恢复" not in message["markdown"]["content"]
    [button] = message["keyboard"]["content"]["rows"][0]["buttons"]
    assert button["render_data"]["label"] == "查看发布" and button["action"]["data"] == RELEASE


@pytest.mark.asyncio
async def test_release_and_comment_reuse_displayed_accounts_avatar(whn, local_upload):
    whn.config["render_mode"] = "html_image"
    cards = []

    async def render(template, data, *, umo=None, **kwargs):
        assert umo == f"{BOT}:FriendMessage:person"
        cards.append(data["rendered_html"])
        return png_bytes()

    whn.plugin.html_render = render
    secret = await whn.create()
    release = payload_for("release", action="published")
    comment = payload_for("discussion_comment")
    release["release"]["author"]["avatar_url"] = AVATAR
    comment["comment"]["user"].update(login="Publisher", avatar_url=AVATAR)
    for kind, payload in (("release", release), ("discussion_comment", comment)):
        payload["sender"]["avatar_url"] = AVATAR[:-1] + "5"
        assert (await whn.post(
            secret, kind=kind, delivery=kind, data=json.dumps(payload).encode(),
        ))[0] == 202
    await whn.drain()
    assert whn.avatar_urls == [AVATAR]
    assert len(cards) == len(whn.http.messages) == 2
    for card in cards:
        assert "Publisher" in card and "data:image/png;base64," in card
        assert "githubusercontent" not in card and "Author" not in card


async def post_run(whn, secret, delivery, conclusion, *, name="repo",
                   repo="example/project", sender=101, **run):
    payload = payload_for("workflow_run", action="completed")
    payload["repository"]["full_name"] = repo
    payload["sender"]["id"] = sender
    payload["workflow_run"].update(conclusion=conclusion, **run)
    status, _ = await whn.post(
        secret, kind="workflow_run", name=name, delivery=delivery,
        data=json.dumps(payload).encode(),
    )
    return status


@pytest.mark.asyncio
async def test_workflow_transition_isolation_and_replays(whn):
    secret = await whn.create(options="--ignore-sender id:102")
    other = await whn.create("other")
    assert await post_run(whn, secret, "first", "success") == 200
    assert await post_run(whn, secret, "bad", "failure") == 202
    assert await post_run(whn, secret, "cancel", "cancelled") == 200
    assert await post_run(whn, secret, "skip", "skipped") == 200
    assert await post_run(whn, secret, "first", "success") == 200
    assert await post_run(whn, secret, "ignored", "success", sender=102) == 200
    assert await post_run(whn, other, "ok", "success", name="other") == 200
    for i, change in enumerate([
        {"head_branch": "dev"}, {"workflow_id": 43}, {"repo": "example/other"},
        {"head_repository": {"full_name": "fork/project"}},
    ]):
        assert await post_run(whn, secret, f"other-{i}", "success", **change) == 200
    assert await post_run(whn, secret, "ok", "success") == 202
    assert await post_run(whn, secret, "bad", "failure") == 200
    assert await post_run(whn, secret, "again", "success") == 200
    await whn.drain()
    failure, recovery = whn.http.messages
    assert "CI 失败" in failure["content"] and RUN in failure["content"]
    assert "CI 恢复" in recovery["content"] and "Build · main" in recovery["content"]


@pytest.mark.asyncio
async def test_workflow_limit_evicts_least_recent_failure_per_target(whn, monkeypatch):
    monkeypatch.setattr(server, "GITHUB_FAILED_WORKFLOWS_PER_TARGET", 2)
    secret = await whn.create()
    other = await whn.create("other")
    assert await post_run(whn, other, "b", "failure", name="other", head_branch="b") == 202
    assert await post_run(whn, secret, "a", "failure", head_branch="a") == 202
    assert await post_run(whn, secret, "b", "failure", head_branch="b") == 202
    assert await post_run(whn, secret, "a2", "timed_out", head_branch="a") == 202
    # 重投旧失败不刷新顺序，新增 c 应淘汰 b 而不是 a。
    assert await post_run(whn, secret, "b", "failure", head_branch="b") == 200
    assert await post_run(whn, secret, "c", "failure", head_branch="c") == 202
    assert await post_run(whn, secret, "b-ok", "success", head_branch="b") == 200
    assert await post_run(whn, secret, "a-ok", "success", head_branch="a") == 202
    assert await post_run(whn, secret, "c-ok", "success", head_branch="c") == 202
    assert await post_run(whn, other, "b-ok", "success", name="other", head_branch="b") == 202
    await whn.drain()
    recoveries = [m["content"] for m in whn.http.messages if "CI 恢复" in m["content"]]
    assert [line.splitlines()[1] for line in recoveries] == ["Build · a", "Build · c", "Build · b"]


@pytest.mark.asyncio
async def test_workflow_recovery_does_not_follow_target_change(whn):
    secret = await whn.create()
    assert await post_run(whn, secret, "failure", "failure") == 202
    await whn.drain()
    (summary,) = await collect(whn.plugin, event("move repo group current"))
    verify = re.search(r"whn (verify \S+)", summary.text)[1]
    await collect(whn.plugin, event(verify, group=True))
    assert whn.record().targets[0].umo == f"{BOT}:GroupMessage:group-id"
    assert await post_run(whn, secret, "success", "success") == 200
    await whn.drain()
    assert len(whn.http.messages) == 1 and "CI 失败" in whn.http.messages[0]["content"]


@pytest.mark.asyncio
async def test_workflow_queue_rejection_does_not_change_state(whn, monkeypatch):
    monkeypatch.setattr(server, "GITHUB_QUEUE_CAPACITY", 1)
    secret = await whn.create()
    whn.http.block = USER + "/messages"
    assert (await whn.post(secret, delivery="running"))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 2)
    assert await post_run(whn, secret, "bad", "timed_out") == 202
    assert await post_run(whn, secret, "recovery", "success") == 503
    assert await post_run(whn, secret, "dev", "failure", head_branch="dev") == 503
    whn.http.resume.set()
    await whn.drain()
    assert await post_run(whn, secret, "dev-ok", "success", head_branch="dev") == 200
    assert await post_run(whn, secret, "recovery", "success") == 202
    await whn.drain()
    assert await post_run(whn, secret, "dev", "failure", head_branch="dev") == 202
    await whn.drain()
    _, failure, recovery, dev = whn.http.messages
    assert "CI 失败" in failure["content"] and "CI 恢复" in recovery["content"]
    assert "CI 失败" in dev["content"] and "dev" in dev["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["send", "complete", "complete_timeout"])
async def test_shutdown_cancels_delivery_and_cleans_known_material(
    whn, monkeypatch, tmp_path, blocked, local_upload
):
    whn.config["render_mode"] = "html_image"
    whn.http.block = USER + "/messages" if blocked == "send" else COMPLETE
    if blocked == "complete_timeout":
        monkeypatch.setattr(qq_delivery, "_TIMEOUT", aiohttp.ClientTimeout(total=0.25))
    png = png_bytes()
    path = tmp_path / "render.png"
    path.write_bytes(png)
    seen = []

    async def render(template, data, *, umo=None, **kwargs):
        assert umo == f"{BOT}:FriendMessage:person"
        seen.append((data["rendered_html"], kwargs))
        return str(path)

    whn.plugin.html_render = render
    secret = await whn.create()
    assert (await whn.post(secret))[0] == 202
    await asyncio.wait_for(whn.http.entered.wait(), 3)
    assert (await whn.post(secret, delivery="queued"))[0] == 202
    worker = whn.plugin._server._github_worker
    if blocked == "complete":
        # Site 停止后同一轮循环即取消 worker；下一轮才允许 complete 返回 ID。
        site = whn.plugin._server._site
        original_stop = site.stop

        async def stop_and_release(self):
            await original_stop()
            asyncio.get_running_loop().call_soon(whn.http.resume.set)

        monkeypatch.setattr(type(site), "stop", stop_and_release)
    await asyncio.wait_for(whn.plugin.terminate(), 3)
    await whn.drain()
    assert worker.cancelled() and not whn.plugin._server.running
    assert len(seen) == 1 and whn.http.paths.count(COMPLETE) == 1
    if blocked == "complete_timeout":
        assert DELETE not in whn.http.paths
    else:
        assert whn.http.paths.count(DELETE) == 1 and whn.http.paths[-1] == DELETE
    if blocked == "send":
        assert len(whn.http.messages) == 1 and whn.http.messages[0]["msg_type"] == 2
    else:
        assert not whn.http.messages
    html, options = seen[0]
    assert "Writer" in html and "Issue 新评论" in html
    assert "example / " in html and "project" in html
    assert "#43" in html and "解决渲染问题" in html and "保留结尾" not in html
    assert "详细信息" not in html and "生成时间" not in html
    assert options["return_url"] is False and options["options"]["type"] == "png"
