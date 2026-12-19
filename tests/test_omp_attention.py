"""主动提醒：独立信封、内容范围、内置卡和线上入口的过滤边界。"""
from __future__ import annotations

import json

import pytest
from astrbot.api.star import Context

from core.delivery_status import DeliverySlot
from core.models import ServerConfig, TargetAlias
from core.omp_layout import main_pages
from core.providers import ProviderError
from core.renderer import (
    DEFAULT_HTML_TEMPLATE, render_html_data, render_html_template, render_image_caption,
    render_subagent_timeline, render_text, render_text_default,
)
from core.sender import Sender
from core.server import WebhookServer
from core.template_registry import BUILT_IN_WIDTH
from tests.test_omp_v2 import envelope, parse
from tests.test_server import FakeRegistry, FakeSender, RequestStub, _make_endpoint, _make_provider_registry


def attention(*, urgent=True, blocks=True, strict=False):
    body = envelope("action_required")
    del body["interaction"]
    body["event"] = "omp.attention_required"
    body["cycle"]["timeBasis"] = "receipt_monotonic"
    body["attention"] = {
        "urgency": "urgent" if urgent else "normal", "blocksProgress": blocks, "decisionCount": 2,
    }
    if not strict:
        body["attention"].update(summary="选择下一阶段的验证方案", decisions=["使用哪组样例？", "先检查浅色还是深色？"])
    return body


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("urgent", [True, False])
@pytest.mark.parametrize("blocks", [True, False])
@pytest.mark.parametrize("strict", [True, False])
def test_attention_card_and_text_distinguish_priority_and_progress(theme, urgent, blocks, strict):
    body = attention(urgent=urgent, blocks=blocks, strict=strict)
    body.update(instance="测试实例", target_alias="default")
    event = parse(body, {"X-OMP-Event": body["event"]})
    assert (event.status, event.session_scope, event.title) == ("action_required", "root", "需要你决定")
    assert event.task_duration_ms is event.user_wait_timeline is event.subagent_timeline is None
    assert render_subagent_timeline(event) is None
    [page] = main_pages(render_html_data(event, theme=theme)["event"], BUILT_IN_WIDTH)
    html = render_html_template(DEFAULT_HTML_TEMPLATE, page)
    assert f'data-theme="{theme}"' in html
    assert ('class="action-card attention-urgent"' in html) is urgent
    assert ("紧急 · 需要你决定" in html) is urgent
    assert render_image_caption(event) == ("【紧急待决定】" if urgent else "【待决定】") + "测试会话"
    for text in [render_text_default(event), render_text(event)]:
        assert text.startswith("【紧急】") is urgent
        for rendered in (text, html):
            for label in ("需要你决定", "测试会话", "project", "测试实例", "2 项", "相关后续工作在等待" if blocks else "其他工作可继续"):
                assert label in rendered
            for content in ("选择下一阶段的验证方案", "使用哪组样例？", "先检查浅色还是深色？"):
                assert (content in rendered) is not strict
            assert "等待问题回答" not in rendered and "已完成" not in rendered


def test_long_decisions_keep_numbers_escape_html_and_never_become_questions():
    body = attention()
    decisions = [f"{i}<b>" + "测" * 196 for i in range(8)]
    body["attention"].update(summary="测" * 200, decisions=decisions, decisionCount=8)
    pages = main_pages(render_html_data(parse(body))["event"], BUILT_IN_WIDTH)
    assert len(pages) > 1
    rendered = "".join(render_html_template(DEFAULT_HTML_TEMPLATE, page) for page in pages)
    assert "问题 " not in rendered
    for i, item in enumerate(decisions, 1):
        assert f"决定 {i}" in rendered
        assert item not in rendered and rendered.count(item.replace("<b>", "&lt;b&gt;")) == 1


@pytest.mark.parametrize("path,value", [
    ("event", "omp.action_required"), ("event", "omp.run_finished"), ("status", "completed"), ("version", "2"),
    ("session.scope", "subagent"), ("session.scope", "unknown"), ("session.rootName", "other"),
    ("cycle.endedAt", "2026-10-23T00:00:20Z"), ("cycle.durationMs", 999), ("cycle.style", "red"),
    ("key", "private"), ("interaction", {"ref": "1" * 32, "kind": "ask"}), ("signals", {"compaction": {"count": 1}}),
    ("error", {"category": "server"}), ("userWaitTimeline", {}), ("subagentTimeline", {}), ("attention", None),
    ("attention.key", "private"), ("attention.style", "red"), ("attention.urgency", "critical"),
    ("attention.blocksProgress", 1), ("attention.decisionCount", True), ("attention.decisionCount", 1),
    ("attention.decisionCount", 0), ("attention.decisionCount", 9), ("attention.decisions", "ab"),
    ("attention.decisions", ["", "b"]), ("attention.decisions", ["a", "测" * 201]),
    ("attention.decisions", ["https://example.invalid", "b"]), ("attention.summary", "测" * 201),
    ("attention.summary", "\n"), ("attention.summary", "~/private"),
    ("attention.summary", "是否删除 `/Users/private user/private.env`？"),
    ("attention.decisions", [r'移除 "C:\private dir\secret.txt"？', "b"]),
    ("attention.decisions", ["删除“~/secret”吗？", "b"]),
    ("attention.summary", "删除 '/private/token'？"),
])
def test_invalid_attention_rejected(path, value):
    body = attention()
    key, _, sub = path.partition(".")
    if sub:
        body[key][sub] = value
    else:
        body[key] = value
    with pytest.raises(ProviderError) as error:
        parse(body)
    assert error.value.code == "invalid_payload" and not error.value.retryable


@pytest.mark.parametrize("missing", ["urgency", "blocksProgress", "decisionCount", "summary", "decisions"])
def test_attention_never_accepts_partial_detail(missing):
    body = attention()
    del body["attention"][missing]
    with pytest.raises(ProviderError):
        parse(body)


@pytest.mark.asyncio
async def test_attention_http_rejection_never_echoes_fields_or_styles(monkeypatch):
    sentinel = "PRIVATE_ATTENTION_INPUT"
    body = attention()
    body["attention"].update(summary=sentinel, style=sentinel)
    logs = []
    monkeypatch.setattr("core.server.logger.info", logs.append)
    request = RequestStub("/webhook/u/hash/test_ep", "token")
    request.headers["X-OMP-Event"] = body["event"]
    raw = json.dumps(body).encode()
    request.content_length = len(raw)

    async def read():
        return raw

    request.read = read
    sender = FakeSender()
    server = WebhookServer(ServerConfig(), FakeRegistry(), sender, provider_registry=_make_provider_registry())
    response = await server._process_request(request, "attention")
    assert response.status == 400 and "invalid_payload" in response.text
    assert sentinel not in response.text + str(logs)
    assert not sender.sent_images and not sender.sent_texts


@pytest.mark.asyncio
async def test_urgent_attention_passes_both_filters_falls_back_and_keeps_private_gate():
    event = parse(attention())
    endpoint = _make_endpoint()
    endpoint.targets = [TargetAlias(name="default", umo="aiocqhttp:FriendMessage:test")]
    renders = []

    async def unavailable(*args, **kwargs):
        renders.append(True)
        raise RuntimeError("render failed")

    config = {"render_mode": "html_image", "fallback_to_text": True, "notification_mode": "focused", "min_completion_duration_seconds": 3600}
    slot = DeliverySlot()
    server = WebhookServer(ServerConfig(), FakeRegistry(), Sender(Context()), unavailable, config)
    skipped = await server._dispatch_event(event, endpoint, "default", "blocked", slot)
    assert json.loads(skipped.body)["data"]["skip_reason"] == "private_notifications_disabled"
    assert not renders and slot.latest.event == event.event
    sender = FakeSender()
    server = WebhookServer(ServerConfig(), FakeRegistry(), sender, unavailable, config)
    result = await server._dispatch_event(event, endpoint, "default", "enabled", slot)
    assert json.loads(result.body)["data"]["delivered"] is True and renders
    [text] = sender.sent_texts
    assert text.startswith("【紧急】") and "需要你决定" in text and "使用哪组样例？" in text
    assert slot.latest.event == "omp.attention_required"
