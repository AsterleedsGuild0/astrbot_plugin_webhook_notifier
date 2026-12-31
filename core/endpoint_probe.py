"""Local outbound samples. Never read a delivery payload, credential or target into a sample."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from .delivery_status import DeliveryStatus
from .github import GitHubProviderAdapter
from .markdown import MARKDOWN_EVENT
from .models import EndpointRecord, NormalizedEvent
from .notification_policy import SessionScope
from .omp import OMP_SOURCE_NAME
from .providers import ProviderRegistry


def sample_event(endpoint: EndpointRecord, providers: ProviderRegistry) -> NormalizedEvent | None:
    provider = endpoint.provider
    adapter = providers.get(provider)
    if adapter is None:
        return None
    now = datetime.now(timezone.utc).isoformat()
    if isinstance(adapter, GitHubProviderAdapter):
        # An issue exercises sender filtering and card rendering. A GitHub ping would
        # wrongly tell recipients that an external signature had been verified.
        event = adapter.parse(
            headers={"x-github-event": "issues", "x-github-delivery": f"test-{uuid4().hex}"},
            payload={
                "action": "opened", "sender": {"login": "whn-test"},
                "repository": {"full_name": "示例仓库/测试通知"},
                "issue": {"number": 1, "title": "测试通知 · GitHub 议题示例，并非真实变更",
                          "created_at": now, "html_url": "https://github.com/github/docs"},
            },
            received_at=now, ignore_senders=endpoint.ignore_senders,
        )
        event.is_probe = True
        event.links[0]["label"] = "GitHub 文档库"
        return event
    if provider == "markdown":
        return NormalizedEvent(
            provider=provider, event=MARKDOWN_EVENT, emitted_at=now, status="info",
            title="测试通知 · Markdown", source={"name": "Webhook Notifier"},
            markdown="**测试通知**\n\n这是一条 Markdown 示例消息，无需处理。",
        )
    if provider in ("omp", "opencode"):
        omp = provider == "omp"
        title = "测试通知 · OMP" if omp else "测试通知 · OpenCode"
        return NormalizedEvent(
            provider=provider, event="omp.run_finished" if omp else "opencode.session_idle",
            version=2 if omp else 1, emitted_at=now, status="completed", title=title,
            source={"name": OMP_SOURCE_NAME if omp else "OpenCode"},
            session_scope=SessionScope.ROOT, summary="这是任务完成示例，并非真实任务。",
            task_duration_ms=60_000,
            fields=[{"label": "sessionName", "value": title, "short": True},
                    {"label": "耗时" if omp else "duration", "value": "60s", "short": True}],
        )
    return None


def describe_probe(result: DeliveryStatus) -> str:
    if result.state == "accepted":
        return "平台已受理测试通知。请在目标会话确认是否收到。"
    if result.state == "submitted":
        return "测试通知已交给 AstrBot，暂无平台回执。请在目标会话确认。"
    if result.state == "uncertain":
        return f"测试结果未确认。{result.reason_text()}"
    if result.state == "skipped":
        return f"已跳过测试。{result.reason_text()}"
    return f"测试失败。{result.reason_text()}"
