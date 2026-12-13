from __future__ import annotations

import asyncio
import hashlib
import io
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from astrbot.api.star import Context

from core import qq_delivery
from core.models import TargetAlias
from core.registry import EndpointRegistry
from core.sender import Sender
from .test_github import ISSUE, parse, payload_for

USER = "/v2/users/person"
GROUP = "/v2/groups/group-id"
STATE = {
    "allow_proactive_msg": True,
    "member_openid": "bot-member",
    "member_role": "member",
}
PREPARE = "/v2/media-images/prepare"
COMPLETE = "/v2/media-images/complete"
DELETE = "/v2/media-images/asset_1/delete"
SIGNED_URL = "https://upload.example.invalid/x%2Fy?a=%2B%3D&b=%2F"
MEDIA = "qqbot-media://image/v1/opaque"


def png_bytes():
    buffer = io.BytesIO()
    Image.new("RGB", (812, 372), "white").save(buffer, format="PNG")
    return buffer.getvalue()


class BotHTTP:
    def __init__(self):
        self._session = self
        self.calls = []
        self.responses = {
            USER + "/info": {"allow_proactive_msg": True},
            GROUP + "/bot_state": STATE,
            PREPARE: {"upload_id": "upload", "presigned_url": SIGNED_URL},
            COMPLETE: {"image_id": "asset_1", "url": MEDIA},
            DELETE: {},
        }
        self.block = None
        self.entered = asyncio.Event()
        self.resume = asyncio.Event()

    async def check_session(self):
        self._headers = {"Authorization": "synthetic", "X-Union-Appid": "example"}

    @asynccontextmanager
    async def request(self, method, url, **kwargs):
        path = url.removeprefix("https://api.bot.qq.com")
        self.calls.append((method, path, kwargs))
        if path == self.block:
            self.entered.set()
            await self.resume.wait()
        data = self.responses.get(path, {"id": "sent"})
        if isinstance(data, Exception):
            raise data
        status, body = data if isinstance(data, tuple) else (200, data)
        yield SimpleNamespace(status=status, json=AsyncMock(return_value=body))

    @property
    def paths(self):
        return [path for _, path, _ in self.calls]

    @property
    def messages(self):
        return [
            opts["json"] for _, path, opts in self.calls if path.endswith("/messages")
        ]


def platform(http, bot="bot"):
    client = SimpleNamespace(api=SimpleNamespace(_http=http))
    return SimpleNamespace(
        meta=lambda: SimpleNamespace(id=bot, name="qq_official"),
        get_client=lambda: client,
    )


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    registry = EndpointRegistry(tmp_path)
    ep, _ = registry.create_private_endpoint(
        "bot", "person", "repo", "bot:FriendMessage:person", provider="github"
    )
    ep.targets.append(TargetAlias("group", "bot:GroupMessage:group-id"))
    http = BotHTTP()
    ctx = Context()
    platforms = {"bot": platform(http)}
    ctx.get_platform_inst = platforms.get
    sender = Sender(ctx, True)
    cos = SimpleNamespace(status=200, headers={}, calls=[])

    @asynccontextmanager
    async def put(url, **kwargs):
        cos.calls.append((str(url), kwargs))
        cos.headers.setdefault(
            "ETag", '"' + hashlib.md5(kwargs["data"]).hexdigest() + '"'
        )
        yield cos

    @asynccontextmanager
    async def session(**kwargs):
        yield SimpleNamespace(put=put)

    monkeypatch.setattr(qq_delivery, "aiohttp", SimpleNamespace(ClientSession=session))
    render = AsyncMock(return_value=png_bytes())
    event = parse("issue_comment", payload_for("issue_comment"))

    async def send(*, image=True, fallback=True):
        return await sender.send_github(
            ep,
            event,
            render=render if image else None,
            fallback_to_text=fallback,
            is_current=lambda: True,
        )

    return SimpleNamespace(
        send=send,
        bot=http,
        cos=cos,
        render=render,
        ep=ep,
        platforms=platforms,
        sender=sender,
    )


@pytest.mark.asyncio
async def test_one_material_until_last_target_and_real_keyboard(delivery, caplog):
    d = delivery
    d.bot.responses[USER + "/messages"] = {"code": 304061, "message": "sensitive"}
    d.bot.block = GROUP + "/messages"
    task = asyncio.create_task(d.send())
    await asyncio.wait_for(d.bot.entered.wait(), 2)
    assert DELETE not in d.bot.paths
    d.bot.resume.set()
    results = await task
    assert [r["ok"] for r in results] == [False, True]
    assert d.bot.paths == [
        USER + "/info",
        GROUP + "/bot_state",
        PREPARE,
        COMPLETE,
        USER + "/messages",
        GROUP + "/messages",
        DELETE,
    ]
    assert [method for method, _, _ in d.bot.calls] == [
        "GET",
        "GET",
        "POST",
        "POST",
        "POST",
        "POST",
        "DELETE",
    ]
    assert all(
        opt["headers"] == d.bot._headers and opt["allow_redirects"] is False
        for _, _, opt in d.bot.calls
    )
    assert len(d.cos.calls) == d.render.await_count == 1
    url, opts = d.cos.calls[0]
    png = opts["data"]
    md5 = hashlib.md5(png).hexdigest()
    assert (
        url == SIGNED_URL
        and opts["headers"] == {"Content-Type": "image/png"}
        and not opts["allow_redirects"]
    )
    assert d.bot.calls[2][2]["json"] == {
        "file_size": len(png),
        "file_name": "notification.png",
        "content_type": "image/png",
        "md5": md5,
        "sha1": hashlib.sha1(png).hexdigest(),
    }
    assert d.bot.calls[3][2]["json"] == {"upload_id": "upload", "md5": md5}
    first, second = d.bot.messages
    assert first == second and set(first) == {"msg_type", "markdown", "keyboard"}
    assert first["msg_type"] == 2 and first["markdown"] == {
        "content": f"![通知卡片 #812px #372px]({MEDIA})",
        "force_verify_image_resource": True,
    }
    buttons = first["keyboard"]["content"]["rows"][0]["buttons"]
    assert [b["render_data"]["label"] for b in buttons] == ["查看评论", "查看议题"]
    assert [b["action"] for b in buttons] == [
        {"type": 0, "permission": {"type": 2}, "data": url}
        for url in [ISSUE + "#issuecomment-9", ISSUE]
    ]
    assert all(
        value not in caplog.text
        for value in (MEDIA, SIGNED_URL, "sensitive", "material_cleanup_failed")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [{}, {"id": "bad", "err_code": 40034005}, (403, {"id": "bad"}), TimeoutError()],
)
async def test_send_errors_do_not_fall_back_or_repeat(delivery, response):
    delivery.bot.responses[GROUP + "/messages"] = response
    results = await delivery.send()
    assert results[0]["ok"] and results[1]["error"] == "send_failed"
    assert len(delivery.bot.messages) == 2 and delivery.bot.paths[-1] == DELETE


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [(403, {}), {"err_code": 40035008}, TimeoutError()])
async def test_cleanup_does_not_retry_or_change_send_outcome(delivery, error, caplog):
    delivery.bot.responses[DELETE] = error
    assert all(r["ok"] for r in await delivery.send())
    assert delivery.bot.paths.count(DELETE) == 1 and len(delivery.bot.messages) == 2
    assert "material_cleanup_failed" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        "render",
        "invalid_png",
        "http",
        "business",
        "etag",
        "redirect",
        "unsafe",
        "complete",
        "bad_url",
    ],
)
@pytest.mark.parametrize("fallback", [False, True])
async def test_image_failure_only_falls_back_before_sending(
    delivery, failure, fallback
):
    d = delivery
    if failure == "render":
        d.render.side_effect = TimeoutError()
    elif failure == "invalid_png":
        d.render.return_value = png_bytes()[:40]
    elif failure == "http":
        d.bot.responses[PREPARE] = (403, {})
    elif failure == "business":
        d.bot.responses[PREPARE] = {"code": 40035007}
    elif failure == "etag":
        d.cos.headers["ETag"] = "wrong"
    elif failure == "redirect":
        d.cos.status = 302
    elif failure == "unsafe":
        d.bot.responses[PREPARE]["presigned_url"] = "http://example.invalid/"
    elif failure == "complete":
        d.bot.responses[COMPLETE] = {"biz_code": "40035003"}
    else:
        d.bot.responses[COMPLETE]["url"] = "https://example.invalid/untrusted"
    results = await d.send(fallback=fallback)
    assert [r["ok"] for r in results] == [fallback, fallback]
    assert len(d.bot.messages) == (2 if fallback else 0)
    for msg in d.bot.messages:
        assert msg["msg_type"] == 2 and "Writer" in msg["markdown"]["content"]
        assert len(msg["keyboard"]["content"]["rows"][0]["buttons"]) == 2
    if failure in ("etag", "redirect", "unsafe"):
        assert COMPLETE not in d.bot.paths
    if failure == "unsafe":
        assert not d.cos.calls
    assert (DELETE in d.bot.paths) == (failure == "bad_url")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user,group,expected",
    [
        (
            {"allow_proactive_msg": False},
            {"code": 11253},
            ["proactive_messages_disabled", "bot_state_forbidden"],
        ),
        (
            (403, {"err_code": 40184001}),
            {},
            ["friend_relationship_missing", "group_membership_unknown"],
        ),
        (
            {},
            {"allow_proactive_msg": True},
            ["target_existence_unknown", "group_membership_unknown"],
        ),
        (
            TimeoutError(),
            STATE | {"allow_proactive_msg": False},
            ["target_existence_unknown", "proactive_messages_disabled"],
        ),
        (
            {"allow_proactive_msg": 1},
            STATE | {"member_role": "left"},
            ["target_existence_unknown", "group_membership_unknown"],
        ),
    ],
)
async def test_no_eligible_target_skips_before_render(delivery, user, group, expected):
    delivery.bot.responses.update({USER + "/info": user, GROUP + "/bot_state": group})
    results = await delivery.send()
    assert [r["reason"] for r in results] == expected
    assert all(r["skipped"] and not r["retryable"] for r in results)
    assert delivery.bot.paths == [USER + "/info", GROUP + "/bot_state"]
    delivery.render.assert_not_awaited()


@pytest.mark.asyncio
async def test_text_and_mixed_policy_use_no_material_or_scene(delivery):
    delivery.sender._enable_private_notifications = False
    results = await delivery.send(image=False)
    assert results[0]["reason"] == "private_notifications_disabled" and results[1]["ok"]
    assert delivery.bot.paths == [GROUP + "/bot_state", GROUP + "/messages"]
    (msg,) = delivery.bot.messages
    assert set(msg) == {"content", "msg_type"} and msg["msg_type"] == 0
    assert ISSUE + "#issuecomment-9" in msg["content"] and "Writer" in msg["content"]
    delivery.render.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_expired_permission_before_sending(delivery, monkeypatch):
    clock = [0]
    monkeypatch.setattr(
        qq_delivery, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )

    async def changed(_):
        clock[0] = 60
        delivery.bot.responses[GROUP + "/bot_state"] = {"err_code": 11253}
        return png_bytes()

    delivery.render.side_effect = changed
    results = await delivery.send()
    assert results[0]["ok"] and results[1]["reason"] == "bot_state_forbidden"
    assert delivery.bot.paths.count(GROUP + "/bot_state") == 2
    assert (
        GROUP + "/messages" not in delivery.bot.paths
        and delivery.bot.paths[-1] == DELETE
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [True, False])
async def test_session_refresh_crossing_expiry_rechecks_permission(
    delivery, monkeypatch, allowed
):
    clock = [0]
    monkeypatch.setattr(
        qq_delivery, "time", SimpleNamespace(monotonic=lambda: clock[0])
    )
    delivery.ep.targets.pop()
    original = delivery.bot.check_session

    async def refresh():
        await original()
        if delivery.bot.paths == [USER + "/info"]:
            clock[0] = 60
            delivery.bot.responses[USER + "/info"] = {"allow_proactive_msg": allowed}

    monkeypatch.setattr(delivery.bot, "check_session", refresh)
    (result,) = await delivery.send(image=False)
    assert delivery.bot.paths == [USER + "/info"] * 2 + (
        [USER + "/messages"] if allowed else []
    )
    if allowed:
        assert result["ok"] and not result.get("skipped")
    else:
        assert result["skipped"] and result["reason"] == "proactive_messages_disabled"


@pytest.mark.asyncio
async def test_bot_mismatch_replacement_and_cross_bot_material_isolation(delivery):
    d = delivery
    other = BotHTTP()
    d.platforms["bot"] = platform(other, "other")
    assert all(r["reason"] == "adapter_capability_unknown" for r in await d.send())
    assert not other.calls and not d.bot.calls
    d.platforms["bot"] = platform(d.bot)
    d.bot.block = COMPLETE
    task = asyncio.create_task(d.send())
    await asyncio.wait_for(d.bot.entered.wait(), 2)
    d.platforms["bot"] = platform(other)
    d.bot.resume.set()
    assert all(r["skipped"] for r in await task)
    assert not d.bot.messages and d.bot.paths[-1] == DELETE and not other.calls
    other.responses[COMPLETE]["url"] = MEDIA + "-new"
    await d.send()
    assert other.paths.count(PREPARE) == 1 and other.paths[-1] == DELETE
    assert MEDIA + "-new" in other.messages[0]["markdown"]["content"]
