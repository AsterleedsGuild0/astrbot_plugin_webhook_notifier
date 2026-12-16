"""真实命令绑定、插件重载和 Webhook；只替代截图、适配器及 QQ 网络。"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from PIL import Image
from astrbot.api.star import Context

from core.models import ServerConfig
from core.registry import EndpointRegistry
from core.security import hash_token
from core.sender import Sender
from core.server import WebhookServer

from .test_command_security import sent_credential
from .test_endpoint_move import apply, reload_plugin, reply
from .test_github_http import BOT, event, whn as whn
from .test_github_qq import BotHTTP, GROUP, STATE, platform, png_bytes
from .test_omp_signals import SIGNALS
from .test_omp_timeline import timeline_envelope
from .test_omp_v2 import envelope
from .test_registry import _legacy_record, _write_legacy
from .test_server import RequestStub, _make_provider_registry

STATE_PATH = GROUP + "/bot_state"
UPLOAD = GROUP + "/files"
SEND = GROUP + "/messages"


@pytest.mark.asyncio
async def test_v1_cross_instance_alias_keeps_only_verified_onebot_route(tmp_path):
    seed = EndpointRegistry(tmp_path)
    token = "whn_legacy_token"
    legacy = _legacy_record(
        token_hash=hash_token(seed.server_secret, token),
        targets=[
            {"name": "room", "umo": "one:GroupMessage:123"},
            {"name": "official", "umo": "two:GroupMessage:group-id"},
            {"name": "wrong", "umo": "three:GroupMessage:123"},
        ],
    )
    _write_legacy(tmp_path, {"owner\x1flegacy": legacy})
    registry = EndpointRegistry(tmp_path)
    record = registry.authenticate_delivery(legacy["path"], f"Bearer {token}").record
    assert record.management_state == "quarantined_legacy" and not record.owner_platform_id
    ctx = Context()
    http = BotHTTP()
    one = ctx.get_platform_inst("one")
    ctx.get_platform_inst = {"one": one, "two": platform(http, "two"), "three": one}.get
    server = WebhookServer(
        ServerConfig(), registry, Sender(ctx), plugin_config={"render_mode": "text"},
        provider_registry=_make_provider_registry(),
    )

    async def post(alias):
        request = RequestStub("/webhook/" + legacy["path"], token)
        body = json.dumps(dict(envelope(), target_alias=alias)).encode()
        request.content_length = len(body)
        request.read = AsyncMock(return_value=body)
        response = await server._process_request(request, "legacy-" + alias)
        assert response.status == 200
        return json.loads(response.body)["data"]

    assert (await post("room"))["delivered"]
    assert (await post("official"))["skip_reason"] == "target_scope_mismatch"
    assert (await post("wrong"))["skip_reason"] == "adapter_capability_unknown"
    assert [umo for umo, _ in ctx._sent_messages] == ["one:GroupMessage:123"]
    assert not http.calls


@pytest_asyncio.fixture
async def group(whn):
    create = event("new group current work --provider omp --theme dark")
    verify = await apply(whn, create)
    assert "已生效" in await reply(whn, event(verify, group=True, user="admin"))
    key = sent_credential(create).removeprefix("Bearer Token: ")
    whn.config["render_mode"] = "html_image"
    await reload_plugin(whn)
    adapter = platform(whn.http, BOT)
    platforms = {BOT: adapter, "other": platform(whn.other, "other")}
    whn.context.get_platform_inst = platforms.get
    whn.http.responses[UPLOAD] = {"file_info": "opaque", "file_uuid": "asset", "ttl": 300}
    whn.http.responses[SEND] = {"id": "ROBOT1.0_private", "timestamp": "2026-07-21T10:00:00+08:00"}
    html = []
    png = png_bytes()

    async def render(tmpl, data, **kwargs):
        html.append(data["rendered_html"])
        return png

    server = whn.plugin._server
    server._html_render = render
    port = server._runner.addresses[0][1]
    url = f"http://127.0.0.1:{port}/webhook/{whn.record('work').path}"

    async def send(number=1, body=None):
        payload = dict(body or envelope(), id=f"{number:032x}")
        async with whn.session.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload) as response:
            assert response.status == 200
            result = await response.json()
        assert not whn.context._sent_messages and not whn.other.calls
        return result

    return SimpleNamespace(send=send, http=whn.http, adapter=adapter, platforms=platforms,
                           html=html, png=png, server=server)


@pytest.mark.asyncio
async def test_cold_then_warm_group_each_accepts_one_card(group, caplog):
    caplog.set_level(logging.INFO)
    assert (await group.send())["data"]["delivered"]
    assert not group.adapter._session_scene and not group.adapter._session_last_message_id
    group.adapter._session_scene["group-id"] = "group"
    group.adapter._session_last_message_id["group-id"] = "passive-id"
    assert (await group.send())["data"]["skip_reason"] == "idempotency_replay"
    assert (await group.send(2))["data"]["delivered"]
    assert group.http.paths == [STATE_PATH, UPLOAD, SEND] * 2
    assert len(group.html) == 2 and all('data-theme="dark"' in page for page in group.html)
    for method, path, options in group.http.calls:
        if path == UPLOAD:
            assert method == "POST" and options["json"] == {
                "file_type": 1, "file_name": "notification.png", "srv_send_msg": False,
                "file_data": base64.b64encode(group.png).decode(),
            }
        elif path == SEND:
            payload = options["json"]
            assert method == "POST" and payload["msg_type"] == 7
            assert payload["media"] == {"file_info": "opaque"}
            assert "已完成" in payload["content"] and "msg_id" not in payload
    assert caplog.text.count("reason=message_sent") == 2
    assert "ROBOT1.0_private" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("case,reason", [
    ("disabled", "proactive_messages_disabled"), ("channel", "invalid_target"),
    ("wrong_bot", "adapter_capability_unknown"), ("missing", "adapter_capability_unknown"),
    ("forbidden", "bot_state_forbidden"), ("opt_out", "proactive_messages_disabled"),
    ("unknown", "group_membership_unknown"),
])
async def test_unsent_never_reports_acceptance(group, case, reason, caplog):
    caplog.set_level(logging.INFO)
    if case == "disabled":
        group.adapter._allow_group_proactive_send = False
    elif case == "channel":
        group.adapter._session_scene["group-id"] = "channel"
    elif case == "wrong_bot":
        group.platforms[BOT] = group.platforms["other"]
    elif case == "missing":
        del group.platforms[BOT]
    else:
        group.http.responses[STATE_PATH] = {
            "forbidden": (403, {"code": 11253}), "opt_out": dict(STATE, allow_proactive_msg=False),
            "unknown": {"allow_proactive_msg": True},
        }[case]
    result = await group.send()
    assert result["message"] == "skipped" and result["data"]["skip_reason"] == reason
    assert not result["data"]["delivered"] and not result["data"]["retryable"]
    assert not group.html and group.http.paths in ([], [STATE_PATH])
    assert f"reason={reason}" in caplog.text and "message_sent" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("response,reason", [
    ((403, {"code": 40034105, "message": "PRIVATE"}), "qq_rejected"),
    ({"code": 304061, "id": "PRIVATE"}, "qq_rejected"),
    ({"id": " "}, "send_failed"), (TimeoutError("PRIVATE"), "send_failed"),
])
async def test_rejection_or_unknown_does_not_resend(group, response, reason, caplog):
    caplog.set_level(logging.INFO)
    group.http.responses[SEND] = response
    result = await group.send()
    assert result["message"] == "partial_failure" and not result["data"]["delivered"]
    assert result["data"]["send_results"][0]["error"] == reason
    assert result["data"]["retryable"] is True
    assert (await group.send())["data"]["skip_reason"] == "idempotency_replay"
    assert group.http.paths == [STATE_PATH, UPLOAD, SEND]
    assert f"reason={reason}" in caplog.text and "message_sent" not in caplog.text
    assert "PRIVATE" not in caplog.text and "PRIVATE" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    {"file_uuid": "incomplete"}, TimeoutError("PRIVATE"), (403, {"code": 304080}),
])
async def test_upload_has_no_send_side_effect_and_releases_claim(group, response, caplog):
    group.http.responses[UPLOAD] = response
    result = await group.send()
    assert result["message"] == "partial_failure"
    assert not result["data"]["delivered"] and not result["data"]["retryable"]
    (failure,) = result["data"]["send_results"]
    assert failure["error"] == "qq_preparation_failed" and not failure["retryable"]
    assert "reason=qq_preparation_failed" in caplog.text and "PRIVATE" not in caplog.text
    group.http.responses[UPLOAD] = {"file_info": "valid"}
    assert (await group.send())["data"]["delivered"]
    assert group.http.paths == [STATE_PATH, UPLOAD, STATE_PATH, UPLOAD, SEND]


@pytest.mark.asyncio
async def test_adapter_replaced_during_render_never_redirects(group):
    replacement = BotHTTP()

    async def replace(*args, **kwargs):
        group.platforms[BOT] = platform(replacement, BOT)
        return group.png

    group.server._html_render = replace
    result = await group.send()
    assert not result["data"]["delivered"] and result["data"]["skip_reason"] == "adapter_changed"
    assert group.http.paths == [STATE_PATH] and not replacement.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("main_ext,timeline_ext", [("png", "jpg"), ("jpg", "png")])
async def test_timeline_follows_main_once_without_caption(group, main_ext, timeline_ext):
    jpeg = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(jpeg, format="JPEG")
    images = {"jpg": jpeg.getvalue(), "png": group.png}

    async def render(tmpl, data, **kwargs):
        group.html.append(data["rendered_html"])
        return images[main_ext if len(group.html) == 1 else timeline_ext]

    group.server._html_render = render
    result = await group.send(body=timeline_envelope())
    assert result["data"]["delivered"]
    assert group.http.paths == [STATE_PATH, UPLOAD, SEND, UPLOAD, SEND]
    assert all('data-theme="dark"' in page for page in group.html)
    uploads = [opts["json"] for _, path, opts in group.http.calls if path == UPLOAD]
    assert [item["file_name"] for item in uploads] == [
        f"notification.{main_ext}", f"timeline.{timeline_ext}",
    ]
    assert [base64.b64decode(item["file_data"]) for item in uploads] == [
        images[main_ext], images[timeline_ext],
    ]
    main, timeline = group.http.messages
    assert main["content"] and "content" not in timeline
    assert main["msg_type"] == timeline["msg_type"] == 7


def paged_ask():
    body = envelope("action_required")
    body["interaction"].update(questionCount=3, questions=[
        {"text": f"第{i}题选什么？", "options": [
            {"label": f"题{i}选项{n}", "description": "保留发布记录并通知项目成员"}
            for n in range(4)
        ]} for i in range(1, 4)
    ])
    return body


@pytest.mark.asyncio
async def test_main_pages_keep_questions_together_and_preview_last(group):
    async def render(tmpl, data, **kwargs):
        group.html.append(data["rendered_html"])
        return group.png + bytes([len(group.html)])

    group.server._html_render = render
    result = await group.send(body=paged_ask())
    assert result["message"] == "ok" and result["data"]["delivered"]
    assert len(group.html) == 3
    for i, html in enumerate(group.html, 1):
        assert f"{i} / 3" in html and f"第{i}题" in html
        assert all(f"题{i}选项{n}" in html for n in range(4))
    uploads = [opts["json"] for _, path, opts in group.http.calls if path == UPLOAD]
    assert [base64.b64decode(item["file_data"]) for item in uploads] == [
        group.png + bytes([i]) for i in range(1, 4)
    ]
    assert all(item["file_name"] == "notification.png" for item in uploads)
    assert [msg.get("content") for msg in group.http.messages] == [None, None, "【待回答】测试会话"]
    assert all(msg["msg_type"] == 7 for msg in group.http.messages)


@pytest.mark.asyncio
async def test_paged_run_keeps_one_separate_timeline(group):
    result = await group.send(body=dict(timeline_envelope(), signals=SIGNALS))
    assert result["data"]["delivered"]
    uploads = [opts["json"]["file_name"] for _, path, opts in group.http.calls if path == UPLOAD]
    assert len(uploads) >= 3
    assert uploads == ["notification.png"] * (len(uploads) - 1) + ["timeline.png"]
    assert [i for i, msg in enumerate(group.http.messages) if "content" in msg] == [len(uploads) - 2]


@pytest.mark.asyncio
async def test_later_page_failure_never_replays_accepted_page(group):
    group.http.block = SEND
    task = asyncio.create_task(group.send(body=paged_ask()))
    await asyncio.wait_for(group.http.entered.wait(), 2)
    group.http.responses[UPLOAD] = {}
    group.http.resume.set()
    result = await task
    assert result["message"] == "partial_failure" and not result["data"]["delivered"]
    assert result["data"]["send_results"][0]["error"] == "send_failed"
    assert (await group.send(body=paged_ask()))["data"]["skip_reason"] == "idempotency_replay"
    assert group.http.paths == [STATE_PATH, UPLOAD, SEND, UPLOAD]


@pytest.mark.asyncio
async def test_later_render_failure_sends_only_complete_fallback(group):
    async def render(tmpl, data, **kwargs):
        group.html.append(data["rendered_html"])
        if len(group.html) == 2:
            raise RuntimeError("render failed")
        return group.png

    group.server._html_render = render
    result = await group.send(body=paged_ask())
    assert result["data"]["render_mode"] == "text"
    assert group.http.paths == [STATE_PATH, SEND]
    [message] = group.http.messages
    assert message["msg_type"] == 0
    assert all(f"第{i}题" in message["content"] for i in range(1, 4))


@pytest.mark.asyncio
async def test_unsupported_group_image_is_not_mislabeled_as_png(group):
    async def render(*args, **kwargs):
        return b"RIFF\x10\x00\x00\x00WEBPVP8 "

    group.server._html_render = render
    result = await group.send()
    assert not result["data"]["delivered"] and not result["data"]["retryable"]
    assert result["data"]["send_results"][0]["error"] == "qq_preparation_failed"
    assert group.http.paths == [STATE_PATH]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["adapter_lost", "upload_failed"])
async def test_timeline_failure_after_main_is_not_an_unsent_skip(group, failure):
    group.http.block = SEND
    task = asyncio.create_task(group.send(body=timeline_envelope()))
    await asyncio.wait_for(group.http.entered.wait(), 2)
    if failure == "adapter_lost":
        del group.platforms[BOT]
    else:
        group.http.responses[UPLOAD] = {"file_uuid": "incomplete"}
    group.http.resume.set()
    result = await task
    assert result["message"] == "partial_failure" and not result["data"]["delivered"]
    assert result["data"]["retryable"] is True
    assert (await group.send(body=timeline_envelope()))["data"]["skip_reason"] == "idempotency_replay"
    assert group.http.paths == [STATE_PATH, UPLOAD, SEND] + (
        [UPLOAD] if failure == "upload_failed" else []
    )
