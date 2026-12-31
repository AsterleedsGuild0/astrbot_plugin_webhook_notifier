from __future__ import annotations

import asyncio
import json
import inspect
import sqlite3
from collections import OrderedDict
from datetime import datetime, time, timedelta, timezone
from functools import partial
from typing import Any, Callable, NoReturn
from weakref import WeakKeyDictionary

from aiohttp import web

from astrbot.api import logger

from .daily import DailyUsage
from .daily_card import DailyReport
from .daily_template import DAILY_TEMPLATE
from .delivery_status import DeliveryGuard, DeliverySlot, DeliveryStatus
from .display import DEFAULT_DISPLAY_TIMEZONE, create_display_context
from .endpoint_probe import sample_event
from .github import FORM_TYPE, GitHubEvent, GitHubProviderAdapter, GitHubSkip, decode_github
from .github_card import github_card_template
from .idempotency import (
    ClaimResult,
    ClaimStatus,
    IdempotencyStore,
    make_idempotency_key,
)
from .markdown_layout import markdown_layout, measured_pages, needs_measurement
from .models import (
    DEFAULT_CARD_THEME,
    DisplayContext,
    EndpointRecord,
    NormalizedEvent,
    ServerConfig,
)
from .notification_policy import (
    OMP_NOTIFICATION_TYPES,
    normalize_min_completion_duration,
    notification_defaults,
    should_filter_by_duration,
    should_notify,
)
from .omp_layout import main_pages
from .providers import ProviderError, ProviderRegistry, ProviderRegistryError
from .registry import EndpointRegistry
from .renderer import (
    DEFAULT_HTML_TEMPLATE,
    PreparedSubagentTimeline,
    SUBAGENT_TIMELINE_MAX_TIMEOUT_MS,
    prepare_subagent_timeline,
    render_html_data,
    render_html_template,
    render_image_caption,
    render_subagent_timeline,
    render_text_default,
    trim_viewport_whitespace,
    validate_image_result,
)
from .template_registry import BUILT_IN_ID, ActiveTemplate, TemplateRegistry
from .sender import DeliveryAttemptTracker, DeliveryContext, Sender

GITHUB_QUEUE_CAPACITY = 64
GITHUB_FAILED_WORKFLOWS_PER_TARGET = 2048

DEFAULT_RENDER_OPTIONS: dict[str, Any] = {
    "full_page": True,
    "type": "png",
    "quality": 90,
    "timeout": 5000,
    "viewport_width": 812,
    "viewport_height": 1200,
    "device_scale_factor_level": "high",
    "wait_until": "domcontentloaded",
}

_RENDER_FAILURE_MESSAGES: dict[str, str] = {
    "render_failed": "HTML 图片渲染失败",
    "html_render_not_available": "HTML 渲染不可用",
    "template_render_failed": "HTML 模板渲染失败",
    "html_render_failed": "HTML 图片截图失败",
    "image_validation_failed": "图片结果校验失败",
    "image_trim_failed": "图片裁切失败",
    "timeline_render_failed": "时间线图片渲染失败",
    "timeline_template_render_failed": "时间线模板渲染失败",
    "timeline_html_render_failed": "时间线图片截图失败",
    "timeline_image_validation_failed": "时间线图片校验失败",
    "timeline_image_trim_failed": "时间线图片裁切失败",
    "send_image_failed": "发送图片失败",
}


def _safe_failure_reason(error: BaseException, default: str = "render_failed") -> str:
    reason = getattr(error, "reason", None)
    if isinstance(reason, str) and reason in _RENDER_FAILURE_MESSAGES:
        return reason
    return default


def _safe_exception_type(error: BaseException) -> str:
    exception_type = getattr(error, "exception_type", None)
    if isinstance(exception_type, str) and exception_type:
        return exception_type
    return type(error).__name__


def _safe_failure_message(reason: str) -> str:
    return _RENDER_FAILURE_MESSAGES.get(
        reason, _RENDER_FAILURE_MESSAGES["render_failed"]
    )


def _raise_render_failure(
    reason: str,
    message: str,
    cause: BaseException | None = None,
) -> NoReturn:
    error = RuntimeError(message)
    error.reason = reason  # type: ignore[attr-defined]
    error.exception_type = type(cause).__name__ if cause is not None else "RuntimeError"  # type: ignore[attr-defined]
    if cause is None:
        raise error
    raise error from cause


class WebhookServer:
    """Webhook HTTP Server。

    使用 aiohttp.web，提供 POST /webhook/{endpoint} 端点。

    支持 text 和 html_image 两种渲染模式。
    html_image 模式使用 AstrBot html_render 回调生成图片，
    失败时可按 fallback_to_text 降级为纯文本。
    """

    def __init__(
        self,
        config: ServerConfig,
        registry: EndpointRegistry,
        sender: Sender,
        html_render: Callable | None = None,
        plugin_config: dict[str, Any] | None = None,
        template_registry: TemplateRegistry | None = None,
        provider_registry: ProviderRegistry | None = None,
        display_context: DisplayContext | None = None,
        idempotency_store: IdempotencyStore | None = None,
        daily: DailyUsage | None = None,
    ) -> None:
        self._config = config
        self._registry = registry
        self._sender = sender
        self._html_render: Callable | None = html_render
        self._plugin_config: dict[str, Any] = plugin_config or {}
        self.notification_defaults = notification_defaults(self._plugin_config)
        self._template_registry = template_registry
        self._provider_registry = provider_registry or ProviderRegistry()
        self._display_context = display_context or create_display_context(
            self._plugin_config.get("display_timezone", DEFAULT_DISPLAY_TIMEZONE),
            warn=logger.warning,
        )
        self._idempotency_store = idempotency_store or IdempotencyStore()
        self._github_store = IdempotencyStore()
        # 改名、轮换保留记录；迁移后新目标不继承旧会话的失败。
        self._failed_workflows: WeakKeyDictionary[
            DeliverySlot, OrderedDict[bytes, None]
        ] = WeakKeyDictionary()
        self._github_queue: asyncio.Queue[
            tuple[EndpointRecord, NormalizedEvent, ClaimResult, DeliveryStatus, DeliveryGuard]
        ] = asyncio.Queue(maxsize=GITHUB_QUEUE_CAPACITY)
        self._github_worker: asyncio.Task[None] | None = None
        self._daily = daily
        self._daily_worker: asyncio.Task[None] | None = None
        self._daily_updated = asyncio.Event()
        self._closing = False
        self._app: web.Application | None = None
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    async def start(self) -> None:
        """启动 HTTP 服务。"""
        self._closing = False
        # aiohttp 旧版对 >= client_max_size 拒绝；业务上限本身是合法大小。
        self._app = web.Application(client_max_size=self._config.body_limit_bytes + 1)

        # 注册 POST 路由
        base = self._config.base_path.rstrip("/")
        self._app.router.add_post(f"{base}/{{tail:.*}}", self._handle_webhook)

        # 健康检查
        self._app.router.add_get(f"{base}/health", self._handle_health)

        self._runner = web.AppRunner(self._app)
        await self._runner.setup()
        self._site = web.TCPSite(
            self._runner,
            self._config.host,
            self._config.port,
        )
        try:
            await self._site.start()
        except BaseException:
            self._site = None
            await self._runner.cleanup()
            raise
        logger.info(
            f"[WebhookNotifier] HTTP 服务已启动: "
            f"http://{self._config.host}:{self._config.port}{base}"
        )

        schedule = self._plugin_config.get("omp_daily_time", "09:00")
        if self._daily and schedule:
            try:
                at = datetime.strptime(str(schedule), "%H:%M").time()
            except ValueError:
                logger.warning("[WebhookNotifier] omp_daily_time 格式应为 HH:MM，已停用定时日报")
            else:
                self._daily_worker = asyncio.create_task(self._daily_loop(at))

    async def _daily_loop(self, at: time) -> None:
        while not self._closing:
            self._daily_updated.clear()
            now = datetime.now(self._display_context.timezone)
            due = datetime.combine(now.date(), at, now.tzinfo)
            if now >= due:
                try:
                    await self._send_daily(now, at)
                except (OSError, sqlite3.Error) as exc:
                    logger.error(f"[WebhookNotifier] 日报存储不可用: {type(exc).__name__}")
                due += timedelta(days=1)
            # 按下一次本地钟点重算等待时间，跨夏令时不能固定睡 24 小时。
            delay = due.timestamp() - datetime.now(timezone.utc).timestamp()
            try:
                await asyncio.wait_for(self._daily_updated.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _send_daily(self, now: datetime, at: time) -> None:
        daily = self._daily
        if not daily or now.time() < at or not daily.path.is_file():
            return
        day = now.date() - timedelta(days=1)
        zone = self._display_context.timezone_name
        records = [
            record for record in self._registry.list_all_for_admin()
            if record.provider == "omp" and self._registry.matches_test_snapshot(record)
        ]
        for record in await asyncio.to_thread(daily.due_records, records, day, zone):
            event = await asyncio.to_thread(daily.report, record, day, zone)
            if self._closing:
                return
            if not event or not self._registry.matches_test_snapshot(record):
                continue
            if not await asyncio.to_thread(daily.claim, record, day, zone):
                continue
            if not self._registry.matches_test_snapshot(record):
                continue
            slot = self._registry.delivery_slot(record)
            try:
                await self._dispatch_event(event, record, None, f"daily-{day}", slot)
            except Exception as exc:
                # 发送可能已被平台受理，不自动重发，也不阻断其他入口。
                logger.error(f"[WebhookNotifier] 日报投递异常: {type(exc).__name__}")

    async def stop(self) -> None:
        """停止 HTTP 服务。"""
        self._closing = True
        if self._daily_worker:
            self._daily_worker.cancel()
            await asyncio.gather(self._daily_worker, return_exceptions=True)
            self._daily_worker = None
        if self._site:
            await self._site.stop()
            self._site = None
        if self._github_worker:
            self._github_worker.cancel()
            await asyncio.gather(self._github_worker, return_exceptions=True)
            self._github_worker = None
        while not self._github_queue.empty():
            _, _, claim, delivery, _ = self._github_queue.get_nowait()
            delivery.update("skipped", "queue_stopped")
            self._github_store.release(claim)
            self._github_queue.task_done()
        if self._runner:
            await self._runner.cleanup()
        logger.info("[WebhookNotifier] HTTP 服务已停止")

    @property
    def bound_port(self) -> int:
        if self._runner and self._runner.addresses:
            return self._runner.addresses[0][1]
        return self._config.port

    @property
    def running(self) -> bool:
        return self._site is not None

    async def _handle_health(self, request: web.Request) -> web.Response:
        """健康检查端点。"""
        return web.json_response(
            {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}
        )

    async def _handle_webhook(self, request: web.Request) -> web.Response:
        """处理 Webhook 请求的主入口。"""
        request_id = str(request.headers.get("X-Request-ID", ""))
        if not request_id:
            import uuid

            request_id = str(uuid.uuid4())

        try:
            return await self._process_request(request, request_id)
        except web.HTTPException:
            raise
        except Exception as exc:
            logger.error(
                f"[WebhookNotifier] request_id={request_id} "
                "reason=internal_error "
                f"type={type(exc).__name__}"
            )
            return self._error_response(
                500,
                "internal_error",
                "服务器内部错误",
                request_id,
                retryable=True,
            )

    # ─── 内部辅助方法 ────────────────────────────────────────

    def _get_render_mode(self) -> str:
        """读取插件全局渲染模式。

        MVP 阶段 render_mode 为全局配置，所有 endpoint 共享。
        endpoint 级渲染模式已在 EndpointRecord 中移除。
        """
        pm = str(self._plugin_config.get("render_mode", "html_image"))
        return pm if pm in ("text", "html_image") else "text"

    def _get_fallback_to_text(self) -> bool:
        return bool(self._plugin_config.get("fallback_to_text", True))

    @staticmethod
    def _session_scope_value(event: NormalizedEvent) -> str:
        scope = event.session_scope
        return scope.value if hasattr(scope, "value") else str(scope)

    def set_min_completion_duration_seconds(self, value: int) -> None:
        """Replace rather than mutate a defaults snapshot held by an in-flight list request."""
        self.notification_defaults = self.notification_defaults | {
            "min_completion_duration_seconds": normalize_min_completion_duration(value),
        }

    def _get_render_options(self) -> dict[str, Any]:
        raw = self._plugin_config.get("render_options", "")
        if not raw:
            return dict(DEFAULT_RENDER_OPTIONS)
        if isinstance(raw, dict):
            return DEFAULT_RENDER_OPTIONS | raw
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return DEFAULT_RENDER_OPTIONS | parsed
            except (json.JSONDecodeError, TypeError):
                logger.warning("[WebhookNotifier] render_options 解析失败，使用默认值")
                return dict(DEFAULT_RENDER_OPTIONS)
        return dict(DEFAULT_RENDER_OPTIONS)

    # ─── 请求处理 ────────────────────────────────────────────

    async def _process_request(
        self, request: web.Request, request_id: str
    ) -> web.Response:
        # 1. 检查 Content-Type
        content_type = request.content_type or ""
        if content_type not in ("application/json", FORM_TYPE) and not content_type.endswith(
            "+json"
        ):
            return self._error_response(
                415,
                "unsupported_media_type",
                f"不支持的 Content-Type: {content_type}",
                request_id,
            )

        # 2. 检查 body 大小（Content-Length 方式）
        content_length = request.content_length
        if (
            content_length is not None
            and content_length > self._config.body_limit_bytes
        ):
            return self._error_response(
                413,
                "payload_too_large",
                f"请求体超过大小限制 ({self._config.body_limit_bytes} bytes)",
                request_id,
            )

        # 3. 读取 body（带大小限制）
        try:
            body_bytes = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return self._error_response(413, "payload_too_large", "请求体超过大小限制", request_id)
        except Exception:
            return self._error_response(
                400, "invalid_json", "读取请求体失败", request_id
            )

        if len(body_bytes) > self._config.body_limit_bytes:
            return self._error_response(
                413,
                "payload_too_large",
                f"请求体超过大小限制 ({self._config.body_limit_bytes} bytes)",
                request_id,
            )

        # Registry 一次选定 Endpoint、鉴权方式和目标快照。GitHub 未验签不解码。
        base = self._config.base_path.rstrip("/")
        path = request.path
        endpoint_path = (
            path[len(base) :].lstrip("/") if path.startswith(base) else path.lstrip("/")
        )
        auth = self._registry.authenticate_delivery(
            endpoint_path, request.headers.get("Authorization"),
            body=body_bytes, signature=request.headers.get("X-Hub-Signature-256"),
        )
        github = auth.provider == "github"
        if github:
            if (content_type not in ("application/json", FORM_TYPE)
                    or request.headers.get("Content-Encoding", "identity").lower() != "identity"):
                return self._error_response(415, "unsupported_media_type", "GitHub 媒体类型或编码不支持", request_id)
        else:
            # 其他 Provider 保持原有的媒体类型、JSON 和鉴权错误优先级。
            if content_type == FORM_TYPE:
                return self._error_response(415, "unsupported_media_type", "不支持表单", request_id)
            try:
                body = json.loads(body_bytes)
            except (ValueError, RecursionError):
                return self._error_response(400, "invalid_json", "JSON 解析失败", request_id)
            if not isinstance(body, dict):
                return self._error_response(400, "invalid_payload", "请求体必须是 JSON object", request_id)
        if not auth.authorized:
            status = 404 if auth.error_code == "not_found" else 401
            if auth.error_code in {
                "token_unclaimed",
                "endpoint_revoked",
                "endpoint_disabled",
            }:
                status = 403
            logger.warning(
                f"[WebhookNotifier] request_id={request_id} "
                f"endpoint 鉴权失败: {auth.error_code}"
            )
            return self._error_response(
                status,
                auth.error_code or "invalid_token",
                auth.message,
                request_id,
            )
        endpoint = auth.record
        if endpoint is None or auth.delivery_slot is None:
            return self._error_response(
                500, "internal_error", "Registry 鉴权结果无效", request_id
            )

        # 7. 通过 ProviderRegistry 精确选择 adapter
        adapter = self._provider_registry.get(endpoint.provider)
        if adapter is None:
            logger.warning(
                f"[WebhookNotifier] request_id={request_id} "
                f"endpoint={endpoint.name} provider={endpoint.provider} "
                "adapter 未注册"
            )
            return self._error_response(
                500,
                "provider_unavailable",
                f"Provider adapter 未注册: {endpoint.provider}",
                request_id,
                retryable=True,
            )

        if github:
            if not isinstance(adapter, GitHubProviderAdapter):
                return self._error_response(500, "provider_unavailable", "GitHub adapter 不可用", request_id)
            return self._accept_github(request, request_id, endpoint, adapter, body_bytes, auth.delivery_slot)

        if endpoint.provider == "omp" and body.get("event") == "omp.daily_usage":
            if self._daily is None:
                return self._error_response(503, "daily_unavailable", "日报存储未就绪", request_id)
            try:
                await asyncio.to_thread(
                    self._daily.save, endpoint, body, datetime.now(timezone.utc),
                    self._display_context.timezone_name,
                )
            except ValueError:
                return self._error_response(
                    400, "invalid_daily_usage", "请核对日报格式、日期和展示时区", request_id
                )
            self._daily_updated.set()
            return web.json_response({
                "code": 0, "message": "stored",
                "data": {"request_id": request_id, "event": "omp.daily_usage", "provider": "omp"},
            })

        # 8. 通过 adapter 解析并标准化事件
        request_time = datetime.now(timezone.utc).isoformat()
        try:
            headers_dict = dict(request.headers)
            event = adapter.parse(
                headers=headers_dict, payload=body, received_at=request_time
            )
        except ProviderError as e:
            # 不泄露底层异常原文或 payload 片段；如需根因查看 debug 级别日志
            logger.info(
                f"[WebhookNotifier] request_id={request_id} "
                f"endpoint={endpoint.name} provider={endpoint.provider} "
                f"parse 拒绝: code={e.code}"
            )
            return self._error_response(
                400, e.code, str(e), request_id, retryable=e.retryable
            )
        except ProviderRegistryError as e:
            logger.warning(
                f"[WebhookNotifier] request_id={request_id} "
                f"endpoint={endpoint.name} provider={endpoint.provider} "
                f"registry 错误: {e}"
            )
            return self._error_response(
                500, "provider_unavailable", str(e), request_id, retryable=True
            )
        except Exception as e:
            logger.error(
                f"[WebhookNotifier] request_id={request_id} "
                f"endpoint={endpoint.name} provider={endpoint.provider} "
                f"adapter 内部异常: {type(e).__name__}"
            )
            return self._error_response(
                500,
                "internal_error",
                "Provider adapter 内部错误",
                request_id,
                retryable=True,
            )

        logger.info(
            f"[WebhookNotifier] request_id={request_id} "
            f"endpoint={endpoint.name} provider={endpoint.provider} "
            f"event={event.event}"
        )

        # 9. 解析 payload 中的 target alias。优先使用明确的兼容字段，不能用
        # truthiness fallback，否则空值会悄悄改成另一个路由选择器。
        if "target_alias" in body:
            payload_target_alias = body["target_alias"]
        else:
            payload_target_alias = body.get("target")

        return await self._dispatch_event(
            event, endpoint, payload_target_alias, request_id, auth.delivery_slot
        )

    def _accept_github(
        self, request: web.Request, request_id: str, endpoint: EndpointRecord,
        adapter: GitHubProviderAdapter, body: bytes, slot: DeliverySlot,
    ) -> web.Response:
        kind = request.headers.get("X-GitHub-Event", "")

        def skipped(reason: str) -> web.Response:
            slot.start("skipped", reason, event=kind)
            return web.json_response({
                "code": 0, "message": "skipped",
                "data": {"request_id": request_id, "provider": "github", "skipped": True,
                         "skip_reason": reason, "retryable": False, "delivered": False},
            })

        try:
            event = adapter.parse(
                headers={
                    "x-github-event": kind,
                    "x-github-delivery": request.headers.get("X-GitHub-Delivery", ""),
                },
                payload=decode_github(body, request.content_type),
                received_at=datetime.now(timezone.utc).isoformat(),
                ignore_senders=endpoint.ignore_senders,
            )
        except GitHubSkip as exc:
            return skipped(str(exc))
        except ProviderError as exc:
            return self._error_response(400, exc.code, str(exc), request_id)
        if endpoint.paused:
            return skipped("endpoint_paused")
        if self._sender.preflight_private_notification_policy(endpoint):
            return skipped("private_notifications_disabled")
        if self._closing:
            return self._error_response(503, "shutting_down", "服务正在关闭", request_id, retryable=True)

        # 同一个事件循环中 claim 和 put_nowait 之间不让出控制权。重复请求不等待投递。
        key = make_idempotency_key(
            endpoint_provider=endpoint.provider, endpoint_path=endpoint.path,
            event_name="delivery", event_id=event.id,
            session_scope=endpoint.github_instance, target_alias=None,
        )
        workflow = event.workflow_key
        quiet_success = (
            workflow is not None and event.action == "success"
            and workflow not in self._failed_workflows.get(slot, ())
        )
        claim = self._github_store.claim(
            key, allow_create=quiet_success or not self._github_queue.full()
        )
        if claim.status in (ClaimStatus.WAITER, ClaimStatus.REPLAY):
            return self._build_idempotency_skip_response(request_id, event)
        if claim.status == ClaimStatus.CAPACITY:
            slot.start("failed", "queue_full", event=kind)
            return self._error_response(503, "queue_full", "投递队列已满", request_id, retryable=True)
        if quiet_success:
            # 普通成功也要去重，否则失败后重投旧成功会误报恢复。
            self._github_store.finalize(claim)
            return skipped("workflow_not_failed")
        delivery = slot.start("queued", event=kind)
        self._github_queue.put_nowait((endpoint, event, claim, delivery, slot.guard))
        if workflow is not None:
            if event.action == "success":
                del self._failed_workflows[slot][workflow]
            else:
                failures = self._failed_workflows.get(slot)
                if failures is None:
                    failures = self._failed_workflows[slot] = OrderedDict()
                if workflow in failures:
                    failures.move_to_end(workflow)
                else:
                    if len(failures) >= GITHUB_FAILED_WORKFLOWS_PER_TARGET:
                        failures.popitem(last=False)
                    failures[workflow] = None
        if self._github_worker is None or self._github_worker.done():
            self._github_worker = asyncio.create_task(self._deliver_github())
        return web.json_response({
            "code": 0, "message": "accepted",
            "data": {"request_id": request_id, "provider": "github", "queued": True,
                     "delivered": False, "retryable": False},
        }, status=202)

    def discard_paused(self, path: str) -> None:
        """Release queue capacity immediately, preserving other endpoints' FIFO order."""
        slot = self._registry.deliveries.get(path)
        if slot is not None:
            self._failed_workflows.pop(slot, None)
        for _ in range(self._github_queue.qsize()):
            item = self._github_queue.get_nowait()
            endpoint, _, claim, delivery, _ = item
            if endpoint.path == path:
                delivery.update("skipped", "endpoint_paused")
                self._github_store.finalize(claim)
            else:
                self._github_queue.put_nowait(item)
            self._github_queue.task_done()

    async def send_test(
        self, endpoint: EndpointRecord, authorized: Callable[[], bool], *, timeout: float,
    ) -> DeliveryStatus:
        """Run outbound policy and rendering with a private receipt, not an inbound claim."""
        guard = self._registry.delivery_slot(endpoint).guard

        def current() -> bool:
            return not self._closing and guard() and authorized() and self._registry.matches_test_snapshot(endpoint)

        if not current():
            return DeliveryStatus("skipped", "endpoint_changed")
        if not endpoint.targets:
            return DeliveryStatus("failed", "no_targets")
        for target in endpoint.targets:
            bot, _, suffix = target.umo.partition(":")
            kind, _, session = suffix.partition(":")
            if bot != endpoint.owner_platform_id:
                return DeliveryStatus("skipped", "target_scope_mismatch")
            if kind not in ("FriendMessage", "GroupMessage") or not session:
                return DeliveryStatus("skipped", "invalid_target")
        try:
            event = sample_event(endpoint, self._provider_registry)
        except GitHubSkip as exc:
            return DeliveryStatus("skipped", str(exc))
        if event is None:
            return DeliveryStatus("failed", "test_unavailable")

        slot = DeliverySlot()
        tracker = DeliveryAttemptTracker(current)
        if isinstance(event, GitHubEvent):
            if self._sender.preflight_private_notification_policy(endpoint):
                return DeliveryStatus("skipped", "private_notifications_disabled")
            operation = self._send_github(endpoint, event, slot.start("processing"), current, tracker.mark)
        else:
            operation = self._dispatch_event(event, endpoint, None, "test", slot, test_tracker=tracker)
        try:
            await asyncio.wait_for(operation, timeout=timeout)
        except asyncio.TimeoutError:
            if tracker.attempted:
                return DeliveryStatus("uncertain")
            return DeliveryStatus("failed", "test_timeout")
        except Exception as exc:
            logger.error(f"[WebhookNotifier] operation=test type={type(exc).__name__}")
            return DeliveryStatus("uncertain" if tracker.attempted else "failed")
        assert slot.latest is not None
        return slot.latest

    async def _send_github(
        self, endpoint: EndpointRecord, event: NormalizedEvent, delivery: DeliveryStatus,
        is_current: Callable[[], bool], on_attempt: Callable[[], None] | None = None,
    ) -> None:
        try:
            results = await self._sender.send_github(
                endpoint, event,
                render=partial(self._github_image, theme=endpoint.theme)
                if self._get_render_mode() == "html_image" else None,
                fallback_to_text=self._get_fallback_to_text(),
                is_current=is_current, on_attempt=on_attempt,
            )
            delivery.finish(results, accepted=True)
        except Exception as exc:
            delivery.update("uncertain")
            # 不把 QQ 响应、素材地址、载荷或异常正文写入日志。
            logger.error(f"[WebhookNotifier] provider=github reason=delivery_failed type={type(exc).__name__}")

    async def _deliver_github(self) -> None:
        while not self._closing and not self._github_queue.empty():
            endpoint, event, claim, delivery, guard = self._github_queue.get_nowait()
            try:
                if not guard():
                    delivery.update("skipped", guard.reason)
                    continue
                await self._send_github(
                    endpoint, event, delivery,
                    lambda: not self._closing and guard() and self._registry.is_current_github(endpoint),
                )
            except asyncio.CancelledError:
                delivery.update("uncertain", "interrupted")
                raise
            finally:
                self._github_store.finalize(claim)
                self._github_queue.task_done()

    async def _github_image(
        self, event: GitHubEvent, umos: tuple[str, ...], *, theme: str = DEFAULT_CARD_THEME,
    ) -> str | bytes:
        if not self._html_render:
            _raise_render_failure("html_render_not_available", "HTML 渲染不可用")
        # 4.26.8 的 html_render 不接受 umo。不得在渲染抛出 TypeError 后改投默认服务。
        umo = self._sender.github_render_umo(
            umos, supports_umo="umo" in inspect.signature(self._html_render).parameters
        )
        template = ActiveTemplate(BUILT_IN_ID, "Built-in", github_card_template(), 780, 0, "")
        [image] = await self._render_image_attempt(event, template, "github", theme=theme, umo=umo)
        return image

    async def _dispatch_event(
        self,
        event: NormalizedEvent,
        endpoint: EndpointRecord,
        target_alias: str | None,
        request_id: str,
        slot: DeliverySlot | None = None,
        *,
        test_tracker: DeliveryAttemptTracker | None = None,
    ) -> web.Response:
        """应用发送策略后按全局渲染模式处理已标准化事件。"""
        if slot is None:
            slot = DeliverySlot()
        if target_alias is not None and (
            not isinstance(target_alias, str) or not target_alias
        ):
            return self._error_response(
                400,
                "invalid_target_alias",
                "target_alias 必须是 null 或非空字符串",
                request_id,
            )
        if target_alias is not None and not any(
            target.name == target_alias for target in endpoint.targets
        ):
            return self._error_response(
                400,
                "invalid_target_alias",
                "target_alias 未绑定到当前 endpoint",
                request_id,
            )

        defaults = self.notification_defaults
        policy = endpoint.policy
        notification_mode = policy.get("notification_mode", defaults["notification_mode"])
        types = policy.get("types")
        reason = None
        if endpoint.paused:
            reason = "endpoint_paused"
        # Only a known, explicitly deselected status is filtered. Future values still pass.
        elif types is not None and event.status in OMP_NOTIFICATION_TYPES and event.status not in types:
            reason = "notification_type_filtered"
        elif not should_notify(notification_mode, event.session_scope, event.status):
            reason = "notification_mode_filtered"
        if reason:
            scope = self._session_scope_value(event)
            logger.info(
                "[WebhookNotifier] notification filtered "
                f"provider={event.provider} event={event.event} "
                f"mode={notification_mode} scope={scope} status={event.status} reason={reason}"
            )
            slot.start("skipped", reason, event=event.event)
            return self._build_policy_skip_response(
                request_id=request_id,
                provider=event.provider,
                event_name=event.event,
                scope=scope,
                reason=reason,
            )

        # 时长过滤：notification_mode 放行后才判断；仅 canonical completed 参与。
        duration_threshold = policy.get(
            "min_completion_duration_seconds", defaults["min_completion_duration_seconds"]
        )
        if should_filter_by_duration(
            status=event.status,
            task_duration_ms=event.task_duration_ms,
            threshold_seconds=duration_threshold,
        ):
            duration_seconds = (event.task_duration_ms or 0) / 1000
            duration_display = f"{duration_seconds:.3f}".rstrip("0").rstrip(".")
            logger.info(
                "[WebhookNotifier] 已跳过短任务完成通知："
                f"Provider={event.provider}，任务耗时={duration_display} 秒，"
                f"通知阈值={duration_threshold} 秒；"
                f"provider={event.provider} event={event.event} "
                f"status={event.status} "
                f"duration_ms={event.task_duration_ms} "
                f"threshold_seconds={duration_threshold} "
                "reason=completion_below_duration_threshold"
            )
            slot.start("skipped", "completion_below_duration_threshold", event=event.event)
            return self._build_duration_skip_response(
                request_id=request_id,
                provider=event.provider,
                event_name=event.event,
                duration_ms=event.task_duration_ms,
                threshold_seconds=duration_threshold,
            )

        logger.info(
            f"event.provider={event.provider} endpoint.provider={endpoint.provider} "
            f"event={event.event}"
        )
        render_mode = self._get_render_mode()

        skipped_results = self._sender.preflight_private_notification_policy(
            endpoint, target_alias
        )
        if skipped_results is not None:
            slot.start("skipped", "private_notifications_disabled", event=event.event)
            logger.info(
                f"[WebhookNotifier] request_id={request_id} "
                f"provider={event.provider} event={event.event} result=skipped "
                "reason=private_notifications_disabled "
                f"skipped_target_count={len(skipped_results)} rendered=false"
            )
            return self._build_render_response(
                request_id=request_id,
                provider=event.provider,
                event_name=event.event,
                render_mode=render_mode,
                requested_render_mode=render_mode,
                fallback_to_text=False,
                fallback_reason=None,
                send_results=skipped_results,
                rendered=False,
            )

        # 13. 过滤与私聊 preflight 之后才进入幂等 single-flight。
        if test_tracker is not None or not event.id:
            return await self._dispatch_owned_event(
                event,
                endpoint,
                target_alias,
                request_id,
                slot,
                claim=None,
                tracker=test_tracker,
            )

        guard = slot.guard
        key = make_idempotency_key(
            endpoint_provider=endpoint.provider,
            endpoint_path=endpoint.path,
            event_name=event.event,
            event_id=event.id,
            session_scope=self._session_scope_value(event),
            target_alias=target_alias,
        )
        claim = self._idempotency_store.claim(key)
        if claim.status is ClaimStatus.WAITER:
            self._log_idempotency(request_id, "waited")
            claim = await self._idempotency_store.wait(claim)
            if claim.status is ClaimStatus.OWNER and not guard():
                self._idempotency_store.release(claim)
                slot.start("skipped", guard.reason, event=event.event)
                return self._build_policy_skip_response(
                    request_id=request_id, provider=event.provider, event_name=event.event,
                    scope=self._session_scope_value(event), reason=guard.reason,
                )
        if claim.status is ClaimStatus.REPLAY:
            self._log_idempotency(request_id, "replayed")
            return self._build_idempotency_skip_response(request_id, event)
        if claim.status is ClaimStatus.CAPACITY:
            self._log_idempotency(request_id, "capacity")
            slot.start("failed", "idempotency_capacity", event=event.event)
            return self._error_response(
                503,
                "idempotency_capacity",
                "幂等执行容量暂时耗尽",
                request_id,
                retryable=True,
            )

        self._log_idempotency(request_id, "claimed")
        return await self._dispatch_owned_event(
            event,
            endpoint,
            target_alias,
            request_id,
            slot,
            claim=claim,
            tracker=DeliveryAttemptTracker(guard),
        )

    async def _dispatch_owned_event(
        self,
        event: NormalizedEvent,
        endpoint: EndpointRecord,
        target_alias: str | None,
        request_id: str,
        slot: DeliverySlot,
        *,
        claim: ClaimResult | None,
        tracker: DeliveryAttemptTracker | None = None,
    ) -> web.Response:
        if tracker is None:
            tracker = DeliveryAttemptTracker(slot.guard)
        delivery = slot.start("processing", event=event.event)
        try:
            response = await self._dispatch_render_send(
                event,
                endpoint,
                target_alias,
                request_id,
                tracker,
            )
            results = response.get("delivery_results")
            if results is None:
                if tracker.attempted:
                    delivery.update("uncertain")
                else:
                    delivery.update("failed", "render_failed")
            else:
                delivery.finish(
                    results, accepted=tracker.accepted_groups == len(results),
                    page_submitted=tracker.page_submitted,
                )
        except BaseException:
            delivery.update("uncertain" if tracker.attempted else "failed")
            if claim is not None:
                self._finish_idempotency_claim(
                    claim, tracker, request_id=request_id, response=None
                )
            raise

        if claim is not None:
            self._finish_idempotency_claim(
                claim, tracker, request_id=request_id, response=response
            )
        return response

    async def _dispatch_render_send(
        self,
        event: NormalizedEvent,
        endpoint: EndpointRecord,
        target_alias: str | None,
        request_id: str,
        tracker: DeliveryAttemptTracker,
    ) -> web.Response:
        """进入渲染/发送分支；调用方负责 owner 终态。"""
        render_mode = self._get_render_mode()
        fallback_to_text = self._get_fallback_to_text()
        if endpoint.provider == "omp" and any(
            t.umo.partition(":")[2].startswith("GroupMessage:") for t in endpoint.targets
        ):
            skipped = await self._sender.preflight_omp_groups(
                endpoint, target_alias, tracker,
                DeliveryContext(request_id, event.provider, endpoint.name),
            )
            if skipped:
                return self._build_render_response(
                    request_id=request_id, provider=event.provider, event_name=event.event,
                    render_mode=render_mode, requested_render_mode=render_mode,
                    fallback_to_text=False, fallback_reason=None,
                    send_results=skipped, rendered=False,
                )
        if render_mode == "html_image":
            return await self._handle_html_image(
                event,
                endpoint,
                target_alias,
                request_id,
                fallback_to_text,
                tracker,
            )
        else:
            return await self._handle_text(
                event,
                endpoint,
                target_alias,
                request_id,
                tracker,
            )

    async def _send_with_attempt_tracker(
        self,
        method_name: str,
        *args: Any,
        tracker: DeliveryAttemptTracker | None,
        delivery_context: DeliveryContext | None = None,
        caption: str = "",
    ) -> list[dict[str, Any]]:
        method = getattr(self._sender, method_name)
        kwargs: dict[str, Any] = {}
        if tracker is not None:
            kwargs["delivery_attempt_callback"] = tracker
        if delivery_context is not None:
            parameters = inspect.signature(method).parameters.values()
            if any(
                parameter.name == "delivery_context"
                or parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters
            ):
                kwargs["delivery_context"] = delivery_context
        if caption:
            kwargs["caption"] = caption
        if not kwargs:
            return await method(*args)
        return await method(*args, **kwargs)

    def _finish_idempotency_claim(
        self,
        claim: ClaimResult,
        tracker: DeliveryAttemptTracker,
        *,
        request_id: str,
        response: web.Response | None,
    ) -> None:
        if tracker.attempted:
            if self._idempotency_store.finalize(claim):
                self._log_idempotency(request_id, "finalized")
        else:
            if self._idempotency_store.release(claim):
                self._log_idempotency(request_id, "released")

    def _log_idempotency(self, request_id: str, state: str) -> None:
        logger.info(f"[WebhookNotifier] request_id={request_id} idempotency={state}")

    def _build_idempotency_skip_response(
        self,
        request_id: str,
        event: NormalizedEvent,
    ) -> web.Response:
        render_mode = self._get_render_mode()
        return web.json_response(
            {
                "code": 0,
                "message": "skipped",
                "data": {
                    "request_id": request_id,
                    "provider": event.provider,
                    "event": event.event,
                    "delivered": False,
                    "targets": [],
                    "render_mode": render_mode,
                    "requested_render_mode": render_mode,
                    "fallback_to_text": False,
                    "fallback_reason": None,
                    "skipped": True,
                    "skip_reason": "idempotency_replay",
                    "deduplicated": True,
                    "rendered": False,
                    "retryable": False,
                },
            }
        )

    async def _handle_text(
        self,
        event: NormalizedEvent,
        endpoint: EndpointRecord,
        target_alias: str | None,
        request_id: str,
        tracker: DeliveryAttemptTracker | None = None,
    ) -> web.Response:
        """纯文本渲染与发送。"""
        dc = DeliveryContext(
            request_id=request_id,
            provider=event.provider,
            endpoint_name=endpoint.name,
        )
        try:
            rendered = render_text_default(event, self._display_context)
        except Exception as exc:
            logger.error(
                f"[WebhookNotifier] request_id={request_id} "
                "reason=text_render_failed "
                f"type={type(exc).__name__}"
            )
            return self._error_response(
                500, "render_failed", "文本渲染失败", request_id
            )

        send_results = await self._send_with_attempt_tracker(
            "send_text",
            rendered,
            endpoint,
            target_alias,
            tracker=tracker,
            delivery_context=dc,
        )
        return self._build_render_response(
            request_id=request_id,
            provider=event.provider,
            event_name=event.event,
            render_mode="text",
            requested_render_mode="text",
            fallback_to_text=False,
            fallback_reason=None,
            send_results=send_results,
        )

    async def _handle_html_image(
        self,
        event: NormalizedEvent,
        endpoint: EndpointRecord,
        target_alias: str | None,
        request_id: str,
        fallback_to_text: bool,
        tracker: DeliveryAttemptTracker | None = None,
    ) -> web.Response:
        """渲染一次 active 快照；custom 失败时在发送前尝试 built-in。"""
        active = (
            self._template_registry.get_active()
            if self._template_registry
            else ActiveTemplate(
                BUILT_IN_ID, "Built-in", DEFAULT_HTML_TEMPLATE, 812, 0, ""
            )
        )
        attempts = [active]
        if active.id != BUILT_IN_ID:
            attempts.append(
                ActiveTemplate(
                    BUILT_IN_ID, "Built-in", DEFAULT_HTML_TEMPLATE, 812, 0, ""
                )
            )
        failure_reason = "render_failed"
        prepared_timeline = prepare_subagent_timeline(event)
        for template in attempts:
            try:
                pages = await self._render_image_attempt(
                    event, template, request_id, prepared_timeline, endpoint.theme
                )
                break
            except Exception as exc:
                failure_reason = _safe_failure_reason(exc)
                logger.error(
                    f"[WebhookNotifier] request_id={request_id} "
                    f"template={template.id} reason={failure_reason} "
                    f"type={_safe_exception_type(exc)}"
                )
        else:
            if fallback_to_text:
                return await self._fallback_to_text(
                    event,
                    endpoint,
                    target_alias,
                    request_id,
                    failure_reason,
                    tracker,
                )
            return self._error_response(
                500,
                "render_failed",
                _safe_failure_message(failure_reason),
                request_id,
            )

        timeline_image: Any = None
        try:
            timeline_image = await self._render_timeline_image_attempt(
                event, request_id, prepared_timeline, endpoint.theme
            )
        except Exception as exc:
            failure_reason = _safe_failure_reason(exc, "timeline_render_failed")
            logger.warning(
                f"[WebhookNotifier] request_id={request_id} "
                f"reason={failure_reason} type={_safe_exception_type(exc)} "
                "action=main_image_only"
            )

        dc = DeliveryContext(
            request_id=request_id,
            provider=event.provider,
            endpoint_name=endpoint.name,
        )
        try:
            caption = render_image_caption(
                event, self._display_context, built_in=template.id == BUILT_IN_ID
            )
        except Exception as exc:
            # 文字只是预览辅助；生成失败时仍发送图片，不阻塞投递。
            caption = ""
            logger.warning(
                f"[WebhookNotifier] request_id={request_id} "
                f"reason=image_caption_failed type={_safe_exception_type(exc)}"
            )

        async def send(attachment: Any) -> list[dict[str, Any]]:
            if len(pages) > 1:
                return await self._send_with_attempt_tracker(
                    "send_image_pages", pages, attachment, endpoint, target_alias,
                    tracker=tracker, delivery_context=dc, caption=caption,
                )
            return await self._send_with_attempt_tracker(
                "send_image" if attachment is None else "send_images",
                pages[0] if attachment is None else [pages[0], attachment],
                endpoint, target_alias, tracker=tracker, delivery_context=dc, caption=caption,
            )

        try:
            send_results = await send(timeline_image)
        except Exception as exc:
            logger.error(
                f"[WebhookNotifier] request_id={request_id} "
                "reason=send_image_failed "
                f"type={type(exc).__name__}"
            )
            if fallback_to_text and not (tracker and tracker.attempted):
                return await self._fallback_to_text(
                    event,
                    endpoint,
                    target_alias,
                    request_id,
                    "send_image_failed",
                    tracker,
                )
            return self._error_response(
                500,
                "render_failed",
                _safe_failure_message("send_image_failed"),
                request_id,
            )

        # Phase 4b: 检查是否为图片构造失败（message_build 阶段）
        # 如果全部目标都因 unsupported_image_result 失败，属于构造失败而非真实发送失败，
        # 应触发降级而非按正常发送失败返回。
        if send_results and all(
            not r.get("ok", False) and r.get("error") == "unsupported_image_result"
            for r in send_results
        ):
            if timeline_image is not None and not (tracker and tracker.attempted):
                logger.warning(
                    f"[WebhookNotifier] request_id={request_id} "
                    "reason=image_construction_failed action=main_image_only"
                )
                try:
                    send_results = await send(None)
                except Exception as exc:
                    logger.error(
                        f"[WebhookNotifier] request_id={request_id} "
                        "reason=send_image_failed "
                        f"type={type(exc).__name__}"
                    )
                    if fallback_to_text and not (tracker and tracker.attempted):
                        return await self._fallback_to_text(
                            event,
                            endpoint,
                            target_alias,
                            request_id,
                            "send_image_failed",
                            tracker,
                        )
                    return self._error_response(
                        500,
                        "render_failed",
                        _safe_failure_message("send_image_failed"),
                        request_id,
                    )
            else:
                logger.error(
                    f"[WebhookNotifier] request_id={request_id} "
                    "reason=image_construction_failed action=fallback"
                )
                if fallback_to_text and not (tracker and tracker.attempted):
                    return await self._fallback_to_text(
                        event,
                        endpoint,
                        target_alias,
                        request_id,
                        "image_construction_failed",
                        tracker,
                    )
                return self._error_response(
                    500,
                    "render_failed",
                    "图片构造失败（不支持的图片结果类型）",
                    request_id,
                )

        return self._build_render_response(
            request_id=request_id,
            provider=event.provider,
            event_name=event.event,
            render_mode="html_image",
            requested_render_mode="html_image",
            fallback_to_text=fallback_to_text,
            fallback_reason=None,
            send_results=send_results,
        )

    async def _render_timeline_image_attempt(
        self,
        event: NormalizedEvent,
        request_id: str,
        prepared_timeline: PreparedSubagentTimeline | None = None,
        theme: str = DEFAULT_CARD_THEME,
    ) -> Any:
        """生成复杂时间线附图；失败由调用方安全降级为主卡。"""
        if not self._html_render:
            _raise_render_failure("html_render_not_available", "HTML 渲染不可用")

        try:
            rendered_timeline = render_subagent_timeline(event, prepared_timeline, theme)
        except Exception as exc:
            _raise_render_failure(
                "timeline_template_render_failed", "时间线模板渲染失败", exc
            )

        if rendered_timeline is None:
            return None

        rendered_html = rendered_timeline.html
        layout = rendered_timeline.layout
        render_options = self._get_render_options()
        render_options["full_page"] = True
        render_options["viewport_width"] = layout.viewport_width
        render_options["viewport_height"] = layout.viewport_height
        configured_timeout = render_options.get(
            "timeout", DEFAULT_RENDER_OPTIONS["timeout"]
        )
        try:
            configured_timeout_ms = int(configured_timeout)
        except (TypeError, ValueError):
            configured_timeout_ms = int(DEFAULT_RENDER_OPTIONS["timeout"])
        render_options["timeout"] = min(
            SUBAGENT_TIMELINE_MAX_TIMEOUT_MS,
            max(configured_timeout_ms, layout.render_timeout_ms),
        )
        configured_scale = str(
            render_options.get("device_scale_factor_level", "high")
        ).lower()
        if layout.prefer_normal_scale and configured_scale in {"high", "ultra"}:
            render_options["device_scale_factor_level"] = "normal"
        try:
            image_result = await self._html_render(
                "{{ rendered_html | safe }}",
                {"rendered_html": rendered_html},
                return_url=False,
                options=render_options,
            )
        except Exception as exc:
            _raise_render_failure(
                "timeline_html_render_failed", "时间线图片截图失败", exc
            )

        try:
            validate_image_result(image_result)
        except Exception as exc:
            _raise_render_failure(
                "timeline_image_validation_failed", "时间线图片校验失败", exc
            )

        try:
            trimmed_image = trim_viewport_whitespace(
                image_result,
                canvas_width=layout.viewport_width,
                card_width=layout.card_width,
                body_padding=layout.body_padding,
            )
            if trimmed_image is None:
                _raise_render_failure(
                    "timeline_image_trim_failed", "时间线图片裁切失败"
                )
            return trimmed_image
        except Exception as exc:
            if _safe_failure_reason(exc) == "timeline_image_trim_failed":
                raise
            _raise_render_failure(
                "timeline_image_trim_failed", "时间线图片裁切失败", exc
            )

    async def _render_image_attempt(
        self,
        event: NormalizedEvent,
        template: ActiveTemplate,
        request_id: str,
        prepared_timeline: PreparedSubagentTimeline | None = None,
        theme: str = DEFAULT_CARD_THEME,
        *,
        umo: str | None = None,
    ) -> list[str | bytes]:
        """所有主卡页都准备成功后再进入发送阶段，避免中途渲染失败而重复通知。"""
        if not self._html_render:
            _raise_render_failure("html_render_not_available", "HTML 渲染不可用")
        try:
            event_data = render_html_data(
                event, self._display_context, prepared_timeline, theme
            )["event"]
            builtin_omp = event.provider == "omp" and template.id == BUILT_IN_ID
            builtin_markdown = event.provider == "markdown" and template.id == BUILT_IN_ID
            daily = builtin_omp and isinstance(event, DailyReport)
            pages = main_pages(event_data, template.canvas_width) if builtin_omp and not daily else [event_data]
        except Exception as exc:
            _raise_render_failure("template_render_failed", "HTML 模板渲染失败", exc)
        render_options = self._get_render_options()
        render_options["viewport_width"] = template.canvas_width
        if builtin_omp or builtin_markdown:
            render_options.update(viewport_height=160, full_page=True)
        if builtin_markdown:
            render_options.pop("clip", None)
        if builtin_markdown and event.markdown and needs_measurement(event.markdown):
            try:
                probe = render_html_template(
                    template.content, dict(event_data, md_layout=markdown_layout(probe=True))
                )
                options = dict(render_options, type="png")
                options.pop("quality", None)
                shot = await self._html_render(
                    "{{ rendered_html | safe }}", {"rendered_html": probe},
                    return_url=False, options=options,
                )
                pages = measured_pages(shot, event_data)
            except Exception as exc:
                _raise_render_failure("html_render_failed", "Markdown 分页测量失败", exc)
        if isinstance(event, GitHubEvent):
            render_options.update(type="png", viewport_height=160, full_page=True)
            render_options.pop("quality", None)
        images = []
        for page in pages:
            try:
                html = render_html_template(DAILY_TEMPLATE if daily else template.content, page)
            except Exception as exc:
                _raise_render_failure("template_render_failed", "HTML 模板渲染失败", exc)
            images.append(await self._capture_main(html, template, request_id, render_options, umo))
        return images

    async def _capture_main(
        self, rendered_html: str, template: ActiveTemplate, request_id: str,
        render_options: dict[str, Any], umo: str | None,
    ) -> str | bytes:
        try:
            image_result = await self._html_render(
                "{{ rendered_html | safe }}",
                {"rendered_html": rendered_html},
                return_url=False,
                options=render_options,
                **({"umo": umo} if umo is not None else {}),
            )
        except Exception as exc:
            _raise_render_failure("html_render_failed", "HTML 图片截图失败", exc)
        try:
            validate_image_result(image_result)
        except Exception as exc:
            _raise_render_failure("image_validation_failed", "图片结果校验失败", exc)
        try:
            image_result = trim_viewport_whitespace(
                image_result, canvas_width=template.canvas_width
            )
            if image_result is None:
                _raise_render_failure("image_trim_failed", "图片裁切失败")
        except Exception as exc:
            if _safe_failure_reason(exc) == "image_trim_failed":
                raise
            _raise_render_failure("image_trim_failed", "图片裁切失败", exc)
        logger.info(
            f"[WebhookNotifier] request_id={request_id} template={template.id} "
            f"html_length={len(rendered_html)} canvas_width={template.canvas_width}"
        )
        return image_result

    async def _fallback_to_text(
        self,
        event: NormalizedEvent,
        endpoint: EndpointRecord,
        target_alias: str | None,
        request_id: str,
        fallback_reason: str,
        tracker: DeliveryAttemptTracker | None = None,
    ) -> web.Response:
        """html_image 失败后降级为纯文本。

        记录降级摘要，渲染纯文本并发送，返回带 fallback 标记的响应。
        """
        logger.warning(
            f"[WebhookNotifier] request_id={request_id} "
            f"html_image 回退到 text: {fallback_reason}"
        )

        try:
            rendered = render_text_default(event, self._display_context)
        except Exception as exc:
            logger.error(
                f"[WebhookNotifier] request_id={request_id} "
                "reason=text_fallback_render_failed "
                f"type={type(exc).__name__}"
            )
            return self._error_response(
                500, "render_failed", "降级文本渲染失败", request_id
            )

        dc = DeliveryContext(
            request_id=request_id,
            provider=event.provider,
            endpoint_name=endpoint.name,
        )
        send_results = await self._send_with_attempt_tracker(
            "send_text",
            rendered,
            endpoint,
            target_alias,
            tracker=tracker,
            delivery_context=dc,
        )

        return self._build_render_response(
            request_id=request_id,
            provider=event.provider,
            event_name=event.event,
            render_mode="text",
            requested_render_mode="html_image",
            fallback_to_text=True,
            fallback_reason=fallback_reason,
            send_results=send_results,
        )

    @staticmethod
    def _build_render_response(
        request_id: str,
        provider: str,
        event_name: str,
        render_mode: str,
        requested_render_mode: str,
        fallback_to_text: bool,
        fallback_reason: str | None,
        send_results: list[dict[str, Any]],
        rendered: bool = True,
    ) -> web.Response:
        """构造统一渲染响应 JSON。"""
        skipped_results = [r for r in send_results if r.get("skipped", False)]
        failed_results = [r for r in send_results if not r.get("ok", False)]
        delivered = any(
            r.get("ok", False) and not r.get("skipped", False) for r in send_results
        )
        all_skipped = bool(send_results) and len(skipped_results) == len(send_results)
        target_names = [r.get("name", "unknown") for r in send_results]

        data: dict[str, Any] = {
            "request_id": request_id,
            "provider": provider,
            "event": event_name,
            "delivered": delivered,
            "targets": target_names,
            "render_mode": render_mode,
            "requested_render_mode": requested_render_mode,
            "fallback_to_text": fallback_to_text,
            "fallback_reason": fallback_reason,
            "skipped": bool(skipped_results),
            "rendered": rendered,
            "retryable": any(r.get("retryable", True) for r in failed_results),
        }

        if skipped_results:
            data["skip_reason"] = skipped_results[0]["reason"]

        if failed_results or skipped_results:
            data["send_results"] = send_results

        if failed_results:
            message = "partial_failure"
        elif all_skipped:
            message = "skipped"
        elif skipped_results:
            message = "partial_delivery"
        else:
            message = "ok"
        response = web.json_response({"code": 0, "message": message, "data": data})
        # aiohttp 的响应状态不进入 JSON，供本次投递区分部分失败和策略跳过。
        response["delivery_results"] = send_results
        return response

    def _build_duration_skip_response(
        self,
        *,
        request_id: str,
        provider: str,
        event_name: str,
        duration_ms: int | None = None,
        threshold_seconds: int = 0,
    ) -> web.Response:
        """Return the non-retryable response for a duration-filtered event."""
        render_mode = self._get_render_mode()
        data: dict[str, Any] = {
            "request_id": request_id,
            "provider": provider,
            "event": event_name,
            "delivered": False,
            "targets": [],
            "render_mode": render_mode,
            "requested_render_mode": render_mode,
            "fallback_to_text": False,
            "fallback_reason": None,
            "skipped": True,
            "skip_reason": "completion_below_duration_threshold",
            "reason": "completion_below_duration_threshold",
            "rendered": False,
            "retryable": False,
        }
        if duration_ms is not None:
            data["duration_ms"] = duration_ms
        data["threshold_seconds"] = threshold_seconds
        return web.json_response({"code": 0, "message": "skipped", "data": data})

    def _build_policy_skip_response(
        self,
        *,
        request_id: str,
        provider: str,
        event_name: str,
        scope: str,
        reason: str,
    ) -> web.Response:
        """Return the non-retryable response for a policy-filtered event."""
        render_mode = self._get_render_mode()
        return web.json_response(
            {
                "code": 0,
                "message": "skipped",
                "data": {
                    "request_id": request_id,
                    "provider": provider,
                    "event": event_name,
                    "scope": scope,
                    "delivered": False,
                    "targets": [],
                    "render_mode": render_mode,
                    "requested_render_mode": render_mode,
                    "fallback_to_text": False,
                    "fallback_reason": None,
                    "skipped": True,
                    "skip_reason": reason,
                    "reason": reason,
                    "rendered": False,
                    "retryable": False,
                },
            }
        )

    @staticmethod
    def _error_response(
        http_status: int,
        error_code: str,
        message: str,
        request_id: str,
        *,
        retryable: bool = False,
    ) -> web.Response:
        return web.json_response(
            {
                "code": 1,
                "message": message,
                "data": {
                    "request_id": request_id,
                    "error": error_code,
                    "retryable": retryable,
                },
            },
            status=http_status,
        )
