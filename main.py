from __future__ import annotations

import asyncio
import inspect
import ipaddress
import os
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, Awaitable, cast
from urllib.parse import urlsplit

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.api.web import error_response, json_response, request
from astrbot.core.platform.message_type import MessageType

from .core.delivery_status import DeliveryStatus
from .core.endpoint_cards import page_html, page_text, query_pages
from .core.endpoint_page import (
    PageError, change_endpoint, create_endpoint, delivery_history, endpoint_for_test, list_endpoints,
    mention_action, require_dashboard_admin, session_options,
)
from .core.endpoint_probe import describe_probe
from .core.endpoint_sessions import SessionDirectory, SessionError, ambiguous_official_group
from .core.help_card import (
    HELP_CARD_BODY_PADDING,
    HELP_CARD_CANVAS_WIDTH,
    HELP_CARD_RENDER_OPTIONS,
    HELP_CARD_WIDTH,
    build_help_text,
    render_help_card_html,
)
from .core.daily import DailyUsage
from .core.display import DEFAULT_DISPLAY_TIMEZONE, create_display_context
from .core.models import (
    CARD_THEMES,
    DEFAULT_CARD_THEME,
    EndpointRecord,
    EndpointStatus,
    ServerConfig,
    supports_theme,
)
from .core.notification_policy import (
    MIN_COMPLETION_DURATION_DEFAULT,
    MIN_COMPLETION_DURATION_MAX,
    MIN_COMPLETION_DURATION_MIN,
    normalize_min_completion_duration,
    normalize_notification_mode,
    notification_defaults,
)
from .core.github import GitHubProviderAdapter
from .core.github_avatar import GitHubAvatarCache
from .core.github_ignore import IgnoreError, ignore_text, resolve_senders
from .core.github_mentions import GitHubMentions
from .core.omp import OmpProviderAdapter
from .core.opencode import OpenCodeProviderAdapter
from .core.markdown import MARKDOWN_EVENT, MarkdownProviderAdapter
from .core.providers import DEFAULT_PROVIDER, ProviderRegistry
from .core.registry import (
    BIND_CURRENT_GROUP,
    DASHBOARD_OWNER,
    PREBOUND_GROUP,
    EndpointRegistry,
    PendingCreationExpired,
    RegistryConflictError,
    RegistryPersistenceError,
    normalize_endpoint_name,
    visible_to_owner,
)
from .core.renderer import (
    render_preview,
    render_text_default,
    trim_viewport_whitespace,
    validate_image_result,
)
from .core.sender import Sender
from .core.security import TOKEN_PREFIX
from .core.server import WebhookServer
from .core.template_registry import (
    MAX_TEMPLATE_BYTES,
    MAX_TEMPLATES,
    TemplateConflictError,
    TemplateReadOnlyError,
    TemplateRegistry,
    TemplateRegistryError,
)

PLUGIN_NAME = "Webhook Notifier"
COMMAND = "whn"
WAKE_PREFIX_PLACEHOLDER = "<AstrBot唤醒词>"
WAKE_PREFIX_DIAGNOSTIC = "无法读取当前会话唤醒词，请检查 AstrBot 配置和插件日志"
THEME_LABELS = {"light": "浅色", "dark": "深色"}
# Bound the interactive wait even for adapters that provide no send deadline.
_TEST_TIMEOUT_SECONDS = 45


def _theme_text(theme: str) -> str:
    return f"{theme}（{THEME_LABELS.get(theme, theme)}）"


@dataclass(frozen=True)
class _CommandRoots:
    short: str
    long: str
    config_error: bool = False


PLACEHOLDER_COMMAND_ROOTS = _CommandRoots(
    short=f"{WAKE_PREFIX_PLACEHOLDER}whn",
    long=f"{WAKE_PREFIX_PLACEHOLDER}webhook_notifier",
    config_error=True,
)


class _SafeStatusText(str):
    """由受控字段构造、可绕过通用 URL/domain 清洗的状态文本。"""


class _PrivateSummary(str):
    """含完整地址或群验证短码；与凭据分开发送，不经过 RespondStage 日志。"""


class _TokenDeliveryText(str):
    """仅用于 direct send 的敏感 Token 文本，禁止转为 yield result。"""

    endpoint_name: str
    group_draft: EndpointRecord | None = None

    def __new__(cls, value: str, endpoint_name: str):
        instance = super().__new__(cls, value)
        instance.endpoint_name = endpoint_name
        return instance


def _credential_message(provider: str, token: str, name: str) -> _TokenDeliveryText:
    label = "GitHub Secret" if provider == "github" else "Bearer Token"
    return _TokenDeliveryText(f"{label}: {token}", name)


TOKEN_PLAINTEXT_PATTERN = re.compile(
    rf"{re.escape(TOKEN_PREFIX)}[A-Za-z0-9_-]{{43}}"
)


def _command_positional_args_compat(handler: Any) -> Any:
    """Allow legacy positional command args without exposing varargs to filters.

    AstrBot versions that inspect command handler signatures should see only
    ``self`` and ``event``. Older runtimes may still pass parsed command words
    positionally, which the underlying function accepts via ``*args``.
    """
    signature = inspect.signature(handler)
    visible_parameters = list(signature.parameters.values())[:2]
    setattr(
        handler,
        "__signature__",
        signature.replace(parameters=visible_parameters),
    )
    return handler


class _QQGroupInteraction(filter.CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        # Never wake a sleeping group just to observe a member.
        return (event.is_at_or_wake_command and event.get_platform_name() in ("qq_official", "aiocqhttp")
                and event.session.message_type == MessageType.GROUP_MESSAGE)


@register(
    "astrbot_plugin_webhook_notifier",
    "AsterleedsGuild0",
    "接收外部 Webhook 事件并推送到指定 AstrBot 会话",
    "v2.12.1",
)
class WebhookNotifierPlugin(Star):
    """接收 Webhook 事件并安全投递到 AstrBot 会话。"""

    def __init__(self, context: Context, config: AstrBotConfig) -> None:
        super().__init__(context)
        self.context = context
        self.config = config
        self._display_context = create_display_context(
            self.config.get("display_timezone", DEFAULT_DISPLAY_TIMEZONE),
            warn=logger.warning,
        )

        # 运行时组件（在 initialize 中初始化）
        self._registry: EndpointRegistry | None = None
        self._daily: DailyUsage | None = None
        self._template_registry: TemplateRegistry | None = None
        self._github_avatars: GitHubAvatarCache | None = None
        self._github_mentions: GitHubMentions | None = None
        self._sender: Sender | None = None
        self._server: WebhookServer | None = None
        self._server_lock = asyncio.Lock()
        self._sessions = SessionDirectory(context)
        self._testing: set[str] = set()
        self._verification_attempts: dict[tuple[str, str, str], tuple[float, int]] = {}
        self._server_config: ServerConfig | None = None
        # 构造期注册并冻结全部内置 Provider，供命令校验和 HTTP 路由共用。
        self._provider_registry: ProviderRegistry | None = None
        self._init_default_provider_registry()
        self._register_web_apis()

    async def initialize(self) -> None:
        if not self._enabled:
            logger.info("[WebhookNotifier] 插件已禁用，跳过初始化")
            return

        # 数据目录不可用时直接失败：退回插件目录会在更新或重装时丢失 Endpoint。
        data_dir = StarTools.get_data_dir(plugin_name="astrbot_plugin_webhook_notifier")
        os.makedirs(data_dir, exist_ok=True)
        logger.info(f"[WebhookNotifier] 插件数据目录: {data_dir}")

        # ProviderRegistry 在构造期完成注册并冻结。
        if self._provider_registry is None:
            logger.error("[WebhookNotifier] ProviderRegistry 未初始化，重新初始化")
            self._init_default_provider_registry()

        self._registry = EndpointRegistry(data_dir)
        self._daily = DailyUsage(Path(data_dir))
        self._registry.expire_stale_pending()
        try:
            self._template_registry = TemplateRegistry(data_dir)
        except Exception as e:
            logger.error(f"[WebhookNotifier] 模板 Registry 初始化失败: {e}")

        self._github_avatars = GitHubAvatarCache(data_dir)
        self._github_mentions = GitHubMentions(self.context, data_dir)
        self._sender = Sender(
            self.context,
            bool(self.config.get("enable_private_notifications", False)),
            github_avatars=self._github_avatars,
            github_mentions=self._github_mentions,
        )

        # 初始化服务器配置
        self._server_config = ServerConfig.from_plugin_config(
            self.config  # type: ignore[arg-type]
        )

        # 暂停只关投递，重载后仍需校验请求并返回跳过回执。
        if self._registry.count_deliverable(include_paused=True) > 0:
            await self._start_server()
        else:
            logger.info(
                "[WebhookNotifier] 暂无 active endpoint，HTTP 服务未启动。"
                "创建 endpoint 后服务将自动启动。"
            )

        # 检查早期占位 webhook_token 配置。该键不在 MVP 配置界面展示；
        # 仅当用户从骨架阶段配置升级且本地仍保留该键时提示。
        legacy_token = str(self.config.get("webhook_token", "")).strip()
        if legacy_token:
            logger.warning(
                "[WebhookNotifier] 检测到早期占位 webhook_token 配置，该配置在 MVP 中未启用。"
                "请使用 <AstrBot唤醒词>whn token new 命令创建 managed endpoint。"
            )

        logger.info("[WebhookNotifier] 插件已初始化")

    async def terminate(self) -> None:
        # In-flight user and group lookups must not write a stale snapshot after reload.
        self._registry = None
        try:
            async with self._server_lock:
                if self._server:
                    await self._server.stop()
        finally:
            if self._github_mentions:
                self._github_mentions.close()
            if self._github_avatars:
                await self._github_avatars.close()
        logger.info("[WebhookNotifier] 插件已卸载")

    # ─── Plugin Page ────────────────────────────────────────

    def _register_web_apis(self) -> None:
        """在构造期注册 Plugin Page API。"""
        prefix = "/astrbot_plugin_webhook_notifier"
        routes = (
            ("base-url", self._api_base_url, ["GET"], "Get Webhook Base URL"),
            ("endpoints", self._api_endpoints, ["POST"], "Manage endpoints as Dashboard administrator"),
            ("templates", self._api_templates, ["GET"], "List templates"),
            (
                "templates/<template_id>",
                self._api_template_detail,
                ["GET"],
                "Get template",
            ),
            ("templates/save", self._api_template_save, ["POST"], "Save template"),
            (
                "templates/apply",
                self._api_template_apply,
                ["POST"],
                "Apply template",
            ),
            (
                "templates/delete",
                self._api_template_delete,
                ["POST"],
                "Delete template",
            ),
            (
                "templates/preview",
                self._api_template_preview,
                ["POST"],
                "Preview template",
            ),
        )
        for endpoint, handler, methods, description in routes:
            self.context.register_web_api(
                f"{prefix}/{endpoint}", handler, methods, description
            )

    async def _api_endpoints(self):
        registry = self._registry

        def authorize() -> None:
            require_dashboard_admin(self.context.get_config())
            if self._registry is not registry:
                raise PageError("插件已重载，请重新打开页面。", 409)

        try:
            try:
                body = await self._request_json()
            except ValueError:
                return error_response("请求体必须是 JSON 对象。", status_code=400)
            authorize()
            if not registry or not self._provider_registry:
                return error_response("Endpoint 管理尚未就绪。", status_code=503)
            headers = {"Cache-Control": "no-store"}
            action = body.get("action")
            if "policy" in body and action != "policy":
                raise PageError("请在 OMP 入口详情中单独修改通知策略。")
            if action in ("mention_list", "mention_lookup", "mention_save", "mention_delete"):
                if not self._github_mentions:
                    raise PageError("GitHub 群映射尚未就绪。", 503)
                try:
                    result = await mention_action(registry, self._github_mentions, authorize, body)
                except (sqlite3.Error, OSError):
                    raise PageError("群映射不可用，请检查插件数据目录。", 503) from None
                return json_response(result, headers=headers)
            if action == "history":
                return json_response(delivery_history(registry, body), headers=headers)
            if action == "test":
                record = endpoint_for_test(registry, body)
                result = await self._test_endpoint(record, authorize)
                authorize()
                return json_response(
                    {"test": {"state": result.state, "at": result.at, "message": describe_probe(result)}},
                    headers=headers,
                )
            if action == "sessions":
                options = await session_options(self._sessions, body)
                authorize()
                options["private_enabled"] = bool(self.config.get("enable_private_notifications", False))
                return json_response(options, headers=headers)
            issued = None
            if action == "create":
                record, credential = await create_endpoint(
                    registry, self._sessions, self._provider_registry.providers, authorize,
                    self._resolve_github_senders, body,
                )
                await self._ensure_server_running()
                authorize()
                with registry.locked_managed(record.path) as current:
                    if not current or current.token_hash != record.token_hash or current.status != "active":
                        raise PageError("创建后入口已变更，请刷新列表。", 409)
                issued = {"path": record.path, "credential": credential}
            elif action != "list":
                credential = await change_endpoint(
                    registry, self._sessions, authorize, self._resolve_github_senders, body,
                )
                if action == "pause" and self._server:
                    self._server.discard_paused(body["path"])
                if credential:
                    issued = {"path": body["path"], "credential": credential}
            base = self._base_url()
            defaults = self._server.notification_defaults if self._server else notification_defaults(self.config)
            endpoints = await list_endpoints(
                registry, base["base_url"], self._sessions, defaults, include_profiles=action == "list",
            )
            if action == "list":
                authorize()
            data = {**base, "endpoints": endpoints, "omp_defaults": defaults}
            if issued:
                data["issued"] = issued
                data["listening"] = bool(self._server and self._server.running)
            return json_response(data, headers=headers)
        except SessionError as exc:
            return error_response(str(exc), status_code=400)
        except PageError as exc:
            return error_response(str(exc), status_code=exc.status)
        except IgnoreError as exc:
            return error_response(str(exc), status_code=400)
        except RegistryConflictError as exc:
            return error_response(str(exc), status_code=409)
        except RegistryPersistenceError:
            return error_response("保存失败，请检查插件数据目录。", status_code=503)

    async def _api_base_url(self):
        return json_response(self._base_url())

    def _base_url(self) -> dict[str, Any]:
        config = self._server_config or ServerConfig.from_plugin_config(
            self.config  # type: ignore[arg-type]
        )
        configured_base = str(config.public_base_url).strip()
        if configured_base:
            return {"base_url": configured_base.rstrip("/"), "configured": True}
        base_path = config.base_path.rstrip("/")
        port = config.port or (self._server.bound_port if self._server else 0)
        return {"base_url": f"http://{config.host}:{port}{base_path}", "configured": False}

    def _template_registry_or_response(self):
        if self._template_registry is None:
            return None, error_response("模板 Registry 未初始化", status_code=503)
        return self._template_registry, None

    async def _api_templates(self):
        registry, unavailable = self._template_registry_or_response()
        if unavailable:
            return unavailable
        assert registry is not None
        snapshot = registry.snapshot
        return json_response(
            {
                "templates": registry.list_templates(),
                "active": snapshot.active,
                "requested_active": snapshot.active,
                "effective_active": snapshot.effective_active,
                "read_only": snapshot.read_only,
                "sample_event": self._sample_preview_event(),
                "limits": {
                    "max_templates": MAX_TEMPLATES,
                    "max_template_bytes": MAX_TEMPLATE_BYTES,
                    "canvas_width_min": 320,
                    "canvas_width_max": 2048,
                },
            }
        )

    async def _api_template_detail(self, template_id: str | None = None):
        registry, unavailable = self._template_registry_or_response()
        if unavailable:
            return unavailable
        assert registry is not None
        template_id = template_id or self._request_template_id()
        result = registry.export_template(template_id)
        if result is None:
            return error_response("模板不存在", status_code=404)
        return json_response(result)

    async def _api_template_save(self):
        registry, unavailable = self._template_registry_or_response()
        if unavailable:
            return unavailable
        assert registry is not None
        try:
            body = await self._request_json()
            apply_value = body.get("apply", False)
            if not isinstance(apply_value, bool):
                raise ValueError("apply 必须是 bool")
            result = registry.save(
                body.get("id"),
                body.get("display_name"),
                body.get("content"),
                body.get("canvas_width"),
                body.get("expected_revision"),
                apply_value,
            )
            snapshot = registry.snapshot
            return json_response(
                {
                    "template": registry.export_template(result.id),
                    "active": snapshot.active,
                    "effective_active": snapshot.effective_active,
                }
            )
        except TemplateConflictError as e:
            return error_response(str(e), status_code=409)
        except TemplateReadOnlyError as e:
            return error_response(str(e), status_code=503)
        except (TemplateRegistryError, ValueError, TypeError) as e:
            return error_response(str(e), status_code=400)

    async def _api_template_apply(self):
        registry, unavailable = self._template_registry_or_response()
        if unavailable:
            return unavailable
        assert registry is not None
        try:
            body = await self._request_json()
            registry.apply(body.get("id"), body.get("expected_revision"))
            snapshot = registry.snapshot
            return json_response(
                {
                    "active": snapshot.active,
                    "effective_active": snapshot.effective_active,
                }
            )
        except TemplateConflictError as e:
            return error_response(str(e), status_code=409)
        except TemplateReadOnlyError as e:
            return error_response(str(e), status_code=503)
        except (TemplateRegistryError, ValueError, TypeError) as e:
            return error_response(str(e), status_code=400)

    async def _api_template_delete(self):
        registry, unavailable = self._template_registry_or_response()
        if unavailable:
            return unavailable
        assert registry is not None
        try:
            body = await self._request_json()
            registry.delete(body.get("id"), body.get("expected_revision"))
            snapshot = registry.snapshot
            return json_response(
                {
                    "deleted": True,
                    "active": snapshot.active,
                    "effective_active": snapshot.effective_active,
                }
            )
        except TemplateConflictError as e:
            return error_response(str(e), status_code=409)
        except TemplateReadOnlyError as e:
            return error_response(str(e), status_code=503)
        except (TemplateRegistryError, ValueError, TypeError) as e:
            return error_response(str(e), status_code=400)

    async def _api_template_preview(self):
        registry, unavailable = self._template_registry_or_response()
        if unavailable:
            return unavailable
        assert registry is not None
        try:
            body = await self._request_json()
            content = body.get("content")
            width = body.get("canvas_width")
            template_id = body.get("id")
            if content is None and template_id:
                template = registry.get(str(template_id))
                if template is None or not template.valid:
                    raise TemplateRegistryError("模板不存在或无效")
                content = template.content
                width = template.canvas_width if width is None else width
            if not isinstance(content, str):
                raise ValueError("content 必须是字符串")
            html, width = render_preview(content, body.get("event"), width)
            return json_response({"html": html, "canvas_width": width})
        except (TemplateRegistryError, ValueError, TypeError) as e:
            return error_response(str(e), status_code=400)

    @staticmethod
    async def _request_json() -> dict[str, Any]:
        value = request.json
        if callable(value):
            value = value()
        if inspect.isawaitable(value):
            value = await cast(Awaitable[Any], value)
        if not isinstance(value, dict):
            raise ValueError("请求体必须是 JSON object")
        return value

    @staticmethod
    def _request_template_id() -> str:
        view_args = getattr(request, "view_args", None) or {}
        return str(view_args.get("template_id", ""))

    @staticmethod
    def _sample_preview_event() -> dict[str, Any]:
        return {
            "title": "Webhook 通知",
            "source": "AstrBot",
            "status": "success",
            "summary": "模板预览示例",
            "fields": [{"label": "事件", "value": "preview"}],
        }

    # ─── 状态命令 ───────────────────────────────────────────

    @filter.custom_filter(_QQGroupInteraction, False, priority=100)
    async def remember_github_member(self, event: AstrMessageEvent) -> None:
        """Observe an already-addressed QQ group, even if no reply will be sent."""
        if self._registry and self._github_mentions:
            try:
                self._github_mentions.remember(event, self._registry)
            except (sqlite3.Error, OSError):
                logger.warning("[WebhookNotifier] 无法保存 GitHub 群互动成员。")

    @filter.after_message_sent()
    async def remember_session(self, event: AstrMessageEvent) -> None:
        """Observe replies such as whn status without registering a wake-up filter."""
        if not self._registry:
            return
        adapter = self._get_adapter_kind(event)
        if adapter == "aiocqhttp" or (
            adapter == "qq_official" and self._is_private(event) and self._is_qq_c2c(event)
        ):
            self._sessions.remember(event)

    @filter.on_llm_request()
    async def remember_llm_session(self, event: AstrMessageEvent, req: Any) -> None:
        # Streaming skips after_message_sent and may have no final result chain.
        await self.remember_session(event)

    @filter.command("webhook_notifier")
    async def status_long(self, event: AstrMessageEvent):
        """查看 Webhook Notifier 完整状态。"""
        commands = self._resolve_command_roots(event)
        yield self._plain_text_result(event, self._build_status_text(commands))

    @filter.command("whn")
    @_command_positional_args_compat
    async def status_short(self, event: AstrMessageEvent, *command_args: object):
        """Webhook Notifier 短命令入口。"""
        commands = self._resolve_command_roots(event)
        if command_args:
            injected_text = " ".join(str(arg) for arg in command_args).strip()
            args = self._normalize_whn_args(injected_text)
        else:
            args = self._normalize_whn_args(event.message_str)
        if not args:
            yield self._plain_text_result(event, self._build_status_text(commands))
            return

        result = await self._dispatch_whn_command(event, args, commands)
        if inspect.isasyncgen(result):
            async for reply in result:
                yield reply
        elif isinstance(result, _SafeStatusText):
            yield self._plain_text_result(event, result)
        elif isinstance(result, _PrivateSummary):
            if not await self._send_sensitive_plain(event, result):
                yield self._plain_text_result(event, "迁移验证命令发送未确认，请重新发起迁移。")
        elif isinstance(result, _TokenDeliveryText):
            sent = await self._send_sensitive_plain(event, result)
            if not sent:
                yield self._credential_delivery_failure_result(
                    event, result.endpoint_name, commands
                )
        elif isinstance(result, str):
            yield self._plain_text_result(event, self._sanitize_chat_text(result))
        elif isinstance(result, list):
            summary, delivery = result
            if isinstance(summary, _PrivateSummary):
                if not await self._send_sensitive_plain(event, summary):
                    if delivery.group_draft is not None:
                        yield self._plain_text_result(
                            event,
                            "群申请摘要发送未确认，未发送凭据，不能验证。"
                            f"核对 Endpoint Path: {delivery.group_draft.path}，"
                            "若已同名重建，请忽略。仅仍是本次申请时再执行 "
                            f"{commands.short} token delete {delivery.endpoint_name} 后重新申请。",
                        )
                        return
                    yield self._plain_text_result(
                        event, f"已创建 {delivery.endpoint_name}。地址发送未确认，请用 "
                        f"{commands.short} info {delivery.endpoint_name} 查询地址。"
                    )
            else:
                yield self._plain_text_result(event, self._sanitize_chat_text(summary))
            sent = await self._send_sensitive_plain(event, delivery)
            if delivery.group_draft is not None:
                registry = self._registry
                try:
                    ready = (
                        sent and registry is not None
                        and registry.record_group_delivery(delivery.group_draft)
                    )
                except RegistryPersistenceError:
                    ready = False
                if not ready:
                    yield self._plain_text_result(
                        event,
                        "本次群申请的凭据交付未完成，不能验证。若已同名重建，请忽略此提示。"
                        "先核对 Endpoint Path，只有仍是本次申请时，才在同一 Bot 私聊执行 "
                        f"{commands.short} token delete "
                        f"{delivery.endpoint_name} 后重新申请。",
                    )
            elif not sent:
                yield self._credential_delivery_failure_result(
                    event, delivery.endpoint_name, commands
                )
        elif result is not None:
            yield result

    def _plain_text_result(self, event: AstrMessageEvent, text: str):
        """构造强制纯文本的命令响应，避免 URL/Token 被 AstrBot T2I 转成图片。"""
        return event.plain_result(text).use_t2i(False)

    def _credential_delivery_failure_result(
        self,
        event: AstrMessageEvent,
        endpoint_name: str,
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ):
        return self._plain_text_result(
            event,
            "⚠️ 凭据发送未确认，endpoint 状态已保存。请在同一 Bot 私聊执行 "
            f"{commands.short} token rotate {endpoint_name} 生成并发送新 Token。",
        )

    async def _send_sensitive_plain(
        self, event: AstrMessageEvent, delivery: _TokenDeliveryText | _PrivateSummary
    ) -> bool:
        """绕过 RespondStage 单次发送敏感 Plain；失败只记录异常类型。"""
        text = str(delivery)
        if isinstance(delivery, _PrivateSummary):
            if not self._is_private(event):
                raise ValueError("敏感摘要只能在私聊交付")
        elif not text.startswith(("Bearer Token: ", "GitHub Secret: ")):
            raise ValueError("敏感凭据消息格式非法")
        chain = MessageChain([Plain(text)]).use_t2i(False).use_markdown(False)
        try:
            await event.send(chain)
            return True
        except Exception as exc:
            logger.error(
                "[WebhookNotifier] 敏感凭据 direct send 失败 "
                f"error={type(exc).__name__}"
            )
            return False

    def _sanitize_chat_text(self, text: str) -> str:
        """对所有文本命令回复执行 URL 与配置值的最终防泄漏处理。"""
        sanitized = str(text)
        server_config = self._server_config or ServerConfig.from_plugin_config(
            self.config  # type: ignore[arg-type]
        )
        configured = str(server_config.public_base_url).strip()
        if configured:
            sanitized = sanitized.replace(configured, "[已隐藏]")
            try:
                parsed = urlsplit(configured)
            except ValueError:
                parsed = urlsplit("")
            for sensitive_value in (parsed.netloc, parsed.hostname):
                if sensitive_value:
                    sanitized = sanitized.replace(sensitive_value, "[已隐藏]")
        sanitized = re.sub(r"https?://\S+", "[已隐藏]", sanitized, flags=re.I)
        sanitized = TOKEN_PLAINTEXT_PATTERN.sub("[Token 已隐藏]", sanitized)
        sanitized = re.sub(
            r"(?m)^.*OMP_SESSION_WEBHOOK_URL\s*=.*(?:\n|$)", "", sanitized
        )
        return sanitized.rstrip()

    def _private_creation_summary(self, summary: str, path: str, *, group: bool = False) -> str:
        # 先清洗所有动态字段，只追加管理员明确配置的公开 HTTPS 地址。
        text = self._sanitize_chat_text(summary)
        fallback = f"{text}\nBase URL：请在 Plugin Page 中复制"
        if group:
            fallback = _PrivateSummary(fallback)
        url = self._public_endpoint_url(path)
        return _PrivateSummary(f"{text}\nWebhook URL: {url}") if url else fallback

    def _public_endpoint_url(self, path: str) -> str:
        base = self._base_url()
        url = base["base_url"]
        if not base["configured"] or TOKEN_PLAINTEXT_PATTERN.search(url) or re.search(r"[\s\\?#@\x00-\x1f\x7f]", url):
            return ""
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            if parsed.scheme != "https" or not host or parsed.port == 0:
                return ""
            if ":" in host or re.fullmatch(r"[0-9.]+", host):
                if not ipaddress.ip_address(host).is_global:
                    return ""
            elif not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host):
                return ""
        except ValueError:
            return ""
        return f"{url}/{path}"

    def _resolve_command_roots(self, event: AstrMessageEvent) -> _CommandRoots:
        """同步读取并严格校验当前会话的 AstrBot 唤醒词。"""
        try:
            config = self.context.get_config(event.unified_msg_origin)
        except Exception as exc:
            self._log_wake_prefix_error("get_config_exception", type(exc).__name__)
            return PLACEHOLDER_COMMAND_ROOTS

        if not isinstance(config, Mapping):
            self._log_wake_prefix_error("config_container_type", type(config).__name__)
            return PLACEHOLDER_COMMAND_ROOTS
        if "wake_prefix" not in config:
            self._log_wake_prefix_error("wake_prefix_missing", "missing_key")
            return PLACEHOLDER_COMMAND_ROOTS

        wake_prefix = config["wake_prefix"]
        if not isinstance(wake_prefix, list):
            self._log_wake_prefix_error(
                "wake_prefix_container_type", type(wake_prefix).__name__
            )
            return PLACEHOLDER_COMMAND_ROOTS
        for prefix in wake_prefix:
            if not isinstance(prefix, str):
                self._log_wake_prefix_error(
                    "wake_prefix_element_type", type(prefix).__name__
                )
                return PLACEHOLDER_COMMAND_ROOTS
            if any(unicodedata.category(character) == "Cc" for character in prefix):
                self._log_wake_prefix_error(
                    "wake_prefix_control_character", "unicode_control_character"
                )
                return PLACEHOLDER_COMMAND_ROOTS

        prefix = wake_prefix[0] if wake_prefix else ""
        return _CommandRoots(short=f"{prefix}whn", long=f"{prefix}webhook_notifier")

    @staticmethod
    def _log_wake_prefix_error(category: str, reason: str) -> None:
        logger.error(
            f"[WebhookNotifier] 当前会话 wake_prefix 配置异常 "
            f"category={category} reason={reason}"
        )

    def _normalize_whn_args(self, message: str) -> str:
        """规范化 /whn 命令参数。

        AstrBot v4.26.1 的 `event.message_str` 可能仍包含完整命令文本
        （例如 `whn status`），而不是只包含命令后的参数。这里兼容两种
        形态，避免把根命令 `whn` 当作子命令处理。
        """
        text = (message or "").strip()
        if not text:
            return ""

        if text.startswith("/"):
            text = text[1:].lstrip()

        parts = text.split(maxsplit=1)
        if parts and parts[0].lower() == COMMAND:
            return parts[1].strip() if len(parts) > 1 else ""
        return text

    async def _dispatch_whn_command(
        self,
        event: AstrMessageEvent,
        args: str,
        commands: _CommandRoots | None = None,
    ) -> Any:
        """分发 /whn 子命令。"""
        if commands is None:
            commands = self._resolve_command_roots(event)
        parts = args.split()
        if not parts:
            return self._build_status_text(commands)

        sub = parts[0].lower()

        if sub in ("help", "帮助"):
            return await self._build_help_result(event, commands)
        if sub in ("status", "状态"):
            return self._build_status_text(commands)
        if sub == "test":
            return await self._handle_test_command(event, parts[1:], commands)
        if sub in {"private", "group"}:
            adapter = self._get_adapter_kind(event)
            if not self._is_private(event):
                return "❌ 创建 endpoint 必须在私聊中执行。"
            if adapter == "qq_official" and not self._is_qq_c2c(event):
                return "请在 QQ 官方 Bot 单聊（C2C）中申请，不支持频道私信。"
            if adapter not in {"aiocqhttp", "qq_official"}:
                return "当前平台不支持 QQ 短命令创建。"
            onebot_group = sub == "group" and adapter == "aiocqhttp"
            selector = " <数字群号>" if onebot_group else ""
            if len(parts) != (4 if onebot_group else 3):
                return f"用法: {commands.short} {sub} <provider>{selector} <名称>"
            name = parts[-1]
            if normalize_endpoint_name(name) != name:
                return "请用英文字母或数字开头和结尾，名称中间可用 -、_、.。"
            target = []
            if sub == "group":
                if onebot_group and not re.fullmatch(r"[1-9][0-9]*", parts[2]):
                    return "OneBot 请在 provider 后填写数字群号。"
                target = [parts[2] if onebot_group else "current"]
            return await self._handle_token_command(
                event, ["new", sub, *target, name, "--provider", parts[1]], commands
            )
        if sub in {"list", "info", "daily"}:
            if not self._is_private(event) or event.get_sender_id() == DASHBOARD_OWNER:
                return "请在原 Bot 私聊中查询自己的入口。"
            if self._get_adapter_kind(event) == "qq_official" and not self._is_qq_c2c(event):
                return "请在 QQ 官方 Bot 单聊（C2C）中查询，不支持频道私信。"
            if sub == "daily":
                if len(parts) not in (2, 3) or (len(parts) == 3 and parts[2] not in {"today", "yesterday"}):
                    return f"用法: {commands.short} daily <名称> [today|yesterday]"
                if not self._registry or not self._daily:
                    return "日报服务尚未就绪。"
                record = self._registry.get_scoped(event.get_platform_id(), event.get_sender_id(), parts[1])
                if not record or not visible_to_owner(record) or record.provider != "omp":
                    return "此 Bot 下没有您名下的同名 OMP 入口。"
                display = self._display_context
                day = datetime.now(display.timezone).date()
                if parts[2:] == ["yesterday"]:
                    day -= timedelta(days=1)
                report = await asyncio.to_thread(self._daily.report, record, day, display.timezone_name)
                if not report:
                    return f"{day} 暂无用量数据，请检查 OMP 扩展是否已启用日报上报并完成过一次运行。"
                return render_text_default(report, display)
            if sub == "list" and parts[1:] not in ([], ["--text"]):
                return f"用法: {commands.short} list [--text]"
            if sub == "info" and len(parts) != 2:
                return f"用法: {commands.short} info <名称>"
            return self._endpoint_results(event, commands, parts[1] if sub == "info" else None,
                                          text=sub == "list" and len(parts) == 2)
        if sub in {"pause", "resume", "rename", "delete"}:
            return await self._handle_token_command(event, parts, commands)
        if sub == "verify":
            if event.get_sender_id() == DASHBOARD_OWNER:
                return "该身份不能通过聊天管理 Endpoint。"
            return await self._handle_token_verify(event, parts[1:], commands, short=True)
        if sub == "token":
            return await self._handle_token_command(event, parts[1:], commands)
        if sub == "admin":
            return self._handle_admin_command(event, parts[1:], commands)
        return f"❌ 未知子命令：{sub}\n发送 {commands.short} help 查看可用命令。"

    async def _endpoint_results(
        self, event: AstrMessageEvent, commands: _CommandRoots, name: str | None, *, text: bool,
    ):
        registry = self._ensure_registry()
        if not registry:
            yield self._plain_text_result(event, "Endpoint 管理尚未就绪。")
            return
        bot, owner = event.get_platform_id(), event.get_sender_id()
        adapter = self._github_chat_adapter(event)
        if name is None:
            records = registry.list_visible_by_owner(bot, owner, adapter=adapter)
        else:
            record = registry.get_scoped(bot, owner, name, adapter=adapter)
            if not record or not visible_to_owner(record):
                yield self._plain_text_result(event, "此 Bot 下没有您名下的同名入口，请核对名称。")
                return
            records = [record]
        images = not text and self._get_render_mode() == "html_image"
        pages = await query_pages(
            registry, self._sessions, records, bot=bot, command=commands.short,
            detail=name is not None, images=images, display=self._display_context,
            onebot=self._get_adapter_kind(event) == "aiocqhttp",
            defaults=(self._server.notification_defaults if self._server else notification_defaults(self.config))
            if name is not None else {},
            sanitize=self._sanitize_chat_text,
        )
        for page in pages:
            if images:
                try:
                    result = await self._command_card(event, page_html(page), viewport_height=160)
                except Exception as exc:
                    logger.warning(f"[WebhookNotifier] 入口卡片渲染失败: {type(exc).__name__}")
                    images = False
                else:
                    yield result
                    continue
            yield self._plain_text_result(event, page_text(page))

        if name is not None and visible_to_owner(records[0]):
            path = records[0].path
            if TOKEN_PLAINTEXT_PATTERN.search(path):
                yield self._plain_text_result(event, "路径可能包含凭据，请在管理面板中核对。")
                return
            address = self._public_endpoint_url(path) or (
                f"Endpoint Path: {path}\n请从 Plugin Page 复制 Base URL，在末尾加 / 和上述路径。"
            )
            if not await self._send_sensitive_plain(event, _PrivateSummary(address)):
                yield self._plain_text_result(event, "地址发送未确认，请在原 Bot 私聊重试查询。")

    async def _command_card(
        self, event: AstrMessageEvent, html: str, *, viewport_height: int = HELP_CARD_RENDER_OPTIONS["viewport_height"],
    ):
        image = await self.html_render(
            "{{ rendered_html | safe }}", {"rendered_html": html}, return_url=False,
            options={**HELP_CARD_RENDER_OPTIONS, "viewport_height": viewport_height},
        )
        validate_image_result(image)
        image = trim_viewport_whitespace(
            image, canvas_width=HELP_CARD_CANVAS_WIDTH, card_width=HELP_CARD_WIDTH,
            body_padding=HELP_CARD_BODY_PADDING,
        )
        return event.chain_result([Image(file=image)]).use_t2i(False)

    async def _build_help_result(
        self, event: AstrMessageEvent, commands: _CommandRoots
    ):
        """优先返回内置帮助图片，任何渲染异常都降级为纯文本。"""
        is_admin = self._event_is_super_admin(event)
        provider_registry = self._ensure_provider_registry()
        providers = (
            provider_registry.providers if provider_registry is not None else frozenset()
        )
        try:
            rendered_html = render_help_card_html(
                is_admin, commands.short, commands.config_error, providers=providers
            )
            return await self._command_card(event, rendered_html)
        except Exception as exc:
            logger.warning(f"[WebhookNotifier] 帮助卡片渲染失败，回退纯文本: {exc}")
            return self._plain_text_result(
                event,
                build_help_text(
                    is_admin, commands.short, commands.config_error, providers=providers
                ),
            )

    @staticmethod
    def _event_is_super_admin(event: AstrMessageEvent) -> bool:
        try:
            return event.is_admin() is True
        except (AttributeError, TypeError, NotImplementedError):
            return False

    def _handle_admin_command(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> str:
        """处理仅 AstrBot 全局超级管理员可用的 Registry 命令。"""
        sender_id = event.get_sender_id()
        action = " ".join(args[:2]) or "usage"
        if not event.is_admin():
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作拒绝 sender={sender_id} "
                f"action={action} result=permission_denied"
            )
            return "❌ 权限不足：此命令仅 AstrBot 全局超级管理员可用。"

        if not self._is_private(event):
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作拒绝 sender={sender_id} "
                f"action={action} result=private_only"
            )
            return "❌ 私聊限制：管理员命令请在私聊中执行。"

        if not args:
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=usage result=invalid_input"
            )
            return self._admin_command_usage(commands.short)
        action = args[0].lower()
        if action == "config":
            return self._handle_admin_config_command(event, args[1:], commands.short)
        if action != "token":
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                f"action={action} result=unknown_action"
            )
            return (
                f"❌ 未知 admin 子命令：{action}\n"
                f"发送 {commands.short} help 查看可用命令。"
            )
        if len(args) < 2:
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=token result=invalid_input"
            )
            return self._admin_command_usage(commands.short)

        token_action = args[1].lower()
        if token_action == "list":
            if len(args) != 2:
                logger.warning(
                    f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                    "action=list result=invalid_input"
                )
                return f"❌ 用法: {commands.short} admin token list"
            return self._handle_admin_token_list(sender_id)
        if token_action == "revoke-path":
            return self._handle_admin_token_revoke_path(
                sender_id, args[2:], commands.short
            )
        if token_action == "revoke-owner":
            return self._handle_admin_token_revoke_owner(
                sender_id, args[2:], commands.short
            )
        logger.warning(
            f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
            f"action={token_action} result=unknown_action"
        )
        return (
            f"❌ 未知 admin token 子命令：{token_action}\n"
            f"发送 {commands.short} help 查看可用命令。"
        )

    @staticmethod
    def _admin_command_usage(command_root: str) -> str:
        return (
            "用法:\n"
            f"  {command_root} admin token list\n"
            f"  {command_root} admin token revoke-path <endpoint-path>\n"
            f"  {command_root} admin token revoke-owner <platform_id> <owner_user_id> <名称>\n"
            f"  {command_root} admin config min-duration\n"
            f"  {command_root} admin config min-duration <0..3600>\n"
            f"  {command_root} admin config min-duration reset\n"
            "仅 AstrBot 全局超级管理员可用，且必须在私聊执行。"
        )

    def _handle_admin_config_command(
        self,
        event: AstrMessageEvent,
        args: list[str],
        command_root: str = PLACEHOLDER_COMMAND_ROOTS.short,
    ) -> str:
        """处理 admin config min-duration 查询/设置/reset。"""
        if not args or args[0].lower() != "min-duration":
            return (
                f"❌ 用法:\n"
                f"  {command_root} admin config min-duration  # 查询当前值\n"
                f"  {command_root} admin config min-duration <0..3600>  # 设置阈值\n"
                f"  {command_root} admin config min-duration reset  # 恢复默认 {MIN_COMPLETION_DURATION_DEFAULT} 秒"
            )

        if len(args) == 1:
            current_raw = self.config.get("min_completion_duration_seconds")
            current = normalize_min_completion_duration(current_raw)
            invalid_config = current_raw is not None and (
                not isinstance(current_raw, int)
                or isinstance(current_raw, bool)
                or current_raw < MIN_COMPLETION_DURATION_MIN
                or current_raw > MIN_COMPLETION_DURATION_MAX
            )
            if invalid_config:
                current_info = "0 秒（检测到无效历史配置，已安全关闭过滤）"
                rule_info = "不按耗时跳过成功完成通知"
            elif current == 0:
                current_info = "0 秒（过滤已关闭）"
                rule_info = "不按耗时跳过成功完成通知"
            else:
                current_info = f"{current} 秒"
                rule_info = f"成功完成耗时低于 {current} 秒时跳过通知"
            return (
                "📋 最短完成通知时长\n"
                f"当前：{current_info}\n"
                f"规则：{rule_info}\n"
                f"默认：{MIN_COMPLETION_DURATION_DEFAULT} 秒 · "
                f"范围：{MIN_COMPLETION_DURATION_MIN}–{MIN_COMPLETION_DURATION_MAX} 秒\n"
                "提示：设为 0 可关闭过滤"
            )

        if len(args) != 2:
            return (
                "❌ 参数过多。用法：\n"
                f"  {command_root} admin config min-duration <0..3600|reset>"
            )

        raw_arg = args[1]
        if raw_arg.lower() == "reset":
            new_value = MIN_COMPLETION_DURATION_DEFAULT
            key_display = "reset"
            is_reset = True
        else:
            try:
                parsed = int(raw_arg)
            except (ValueError, TypeError):
                return (
                    "❌ 非法输入：请填写 "
                    f"{MIN_COMPLETION_DURATION_MIN}–{MIN_COMPLETION_DURATION_MAX} "
                    "的整数，或使用 reset 恢复默认值。"
                )
            if (
                parsed < MIN_COMPLETION_DURATION_MIN
                or parsed > MIN_COMPLETION_DURATION_MAX
            ):
                return (
                    "❌ 非法范围：请输入 "
                    f"{MIN_COMPLETION_DURATION_MIN}–{MIN_COMPLETION_DURATION_MAX} 的整数。"
                )
            new_value = parsed
            key_display = str(new_value)
            is_reset = False

        # 持久化前先保存旧值用于回滚
        config_key = "min_completion_duration_seconds"
        old_present = config_key in self.config
        old_raw = self.config.get(config_key)
        old_value = normalize_min_completion_duration(old_raw)

        self.config[config_key] = new_value
        try:
            self.config.save_config()
        except Exception as e:
            # 保存失败：恢复旧 key
            if old_present:
                self.config[config_key] = old_raw
            else:
                self.config.pop(config_key, None)
            logger.error(
                "[WebhookNotifier] 持久化配置失败 "
                f"error_type={type(e).__name__} key={config_key} value={key_display}"
            )
            return (
                "❌ 配置保存失败：新值未应用，"
                f"当前仍为 {old_value} 秒。请稍后重试或检查插件日志。"
            )

        # 保存成功，更新运行时 Server
        if self._server is not None:
            self._server.set_min_completion_duration_seconds(new_value)

        logger.info(
            f"[WebhookNotifier] 管理操作 sender={event.get_sender_id()}"
            f" action=config set"
            f" key=min_completion_duration_seconds value={key_display}"
        )
        if is_reset:
            return (
                f"✅ 已恢复默认值：{new_value} 秒。"
                f"成功完成耗时低于 {new_value} 秒时将跳过通知。"
            )
        if new_value == 0:
            return "✅ 已关闭短任务通知过滤（0 秒）。成功完成通知不再按耗时跳过。"
        return (
            f"✅ 已将最短完成通知时长设为 {new_value} 秒。"
            f"成功完成耗时低于 {new_value} 秒时将跳过通知。"
        )

    def _handle_admin_token_list(self, sender_id: str) -> str:
        registry = self._ensure_registry()
        if not registry:
            logger.error(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=list result=registry_unavailable"
            )
            return "❌ Registry 未初始化，请检查日志。"

        records = registry.list_all_for_admin()
        logger.info(
            f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
            f"action=list result=success count={len(records)}"
        )
        if not records:
            return "📋 Registry 中暂无 endpoint。"

        limit = 50
        lines = [f"📋 全部 Endpoint（共 {len(records)} 条，最多显示 {limit} 条）:"]
        for index, rec in enumerate(records[:limit], start=1):
            target_names = ",".join(target.name for target in rec.targets) or "无"
            lines.append(
                f"{index}. owner={rec.owner_user_id} | name={rec.name} | "
                f"provider={rec.provider} | "
                + (f"theme={rec.theme} | " if rec.supports_theme else "")
                + f"Endpoint Path={rec.path} | "
                f"status={rec.status}{'（已暂停）' if rec.paused else ''} | "
                f"targets={target_names} ({len(rec.targets)}) | "
                f"created={rec.created_at[:19]}"
            )
        if len(records) > limit:
            lines.append(f"… 另有 {len(records) - limit} 条未显示。")
        lines.append("安全提示：此列表不会显示 Token 明文、hash 或完整目标 UMO。")
        return "\n".join(lines)

    def _handle_admin_token_revoke_path(
        self,
        sender_id: str,
        args: list[str],
        command_root: str = PLACEHOLDER_COMMAND_ROOTS.short,
    ) -> str:
        if len(args) != 1 or not args[0].strip():
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=revoke-path result=invalid_input"
            )
            return f"❌ 用法: {command_root} admin token revoke-path <endpoint-path>"

        path = args[0].strip()
        if path.startswith("/"):
            path = path[1:]
        if not path:
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=revoke-path result=empty_path"
            )
            return "❌ endpoint path 不能为空。"
        path_id = sha256(path.encode("utf-8")).hexdigest()[:12]

        registry = self._ensure_registry()
        if not registry:
            logger.error(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                f"action=revoke-path path_id={path_id} result=registry_unavailable"
            )
            return "❌ Registry 未初始化，请检查日志。"

        success, message = registry.revoke_endpoint_by_path(path)
        log_message = (
            f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
            f"action=revoke-path path_id={path_id} "
            f"result={'success' if success else 'failed'}"
        )
        if success:
            logger.info(log_message)
            return f"✅ {message}（Endpoint Path: {path}）"
        logger.warning(log_message)
        return f"❌ {message}（Endpoint Path: {path}）"

    def _handle_admin_token_revoke_owner(
        self,
        sender_id: str,
        args: list[str],
        command_root: str = PLACEHOLDER_COMMAND_ROOTS.short,
    ) -> str:
        if len(args) < 3 or not args[0].strip() or not args[1].strip():
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=revoke-owner result=invalid_input"
            )
            return (
                f"❌ 用法: {command_root} admin token revoke-owner "
                "<platform_id> <owner_user_id> <名称>"
            )

        platform_id = args[0].strip()
        owner_user_id = args[1].strip()
        raw_name = " ".join(args[2:]).strip()
        if not raw_name:
            logger.warning(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                "action=revoke-owner result=empty_name"
            )
            return (
                f"❌ 用法: {command_root} admin token revoke-owner "
                "<platform_id> <owner_user_id> <名称>"
            )
        name = normalize_endpoint_name(raw_name)
        target_id = sha256(
            f"{platform_id}\x1f{owner_user_id}\x1f{name}".encode("utf-8")
        ).hexdigest()[:12]

        registry = self._ensure_registry()
        if not registry:
            logger.error(
                f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
                f"action=revoke-owner target_id={target_id} "
                "result=registry_unavailable"
            )
            return "❌ Registry 未初始化，请检查日志。"

        success, message = registry.revoke_endpoint_by_owner_name(
            platform_id, owner_user_id, name
        )
        log_message = (
            f"[WebhookNotifier] Registry 管理操作 sender={sender_id} "
            f"action=revoke-owner target_id={target_id} "
            f"result={'success' if success else 'failed'}"
        )
        if success:
            logger.info(log_message)
            return f"✅ {message}（platform/owner/name: {platform_id}/{owner_user_id}/{name}）"
        logger.warning(log_message)
        return (
            f"❌ {message}（platform/owner/name: {platform_id}/{owner_user_id}/{name}）"
        )

    async def _handle_test_command(
        self, event: AstrMessageEvent, args: list[str], commands: _CommandRoots,
    ) -> str:
        if not self._is_private(event) or event.get_sender_id() == DASHBOARD_OWNER:
            return "测试通知必须由所有者在原 Bot 私聊中发送。"
        if self._get_adapter_kind(event) == "qq_official" and not self._is_qq_c2c(event):
            return "请在 QQ 官方 Bot 单聊（C2C）中测试，不支持频道私信。"
        if len(args) != 1:
            return f"用法: {commands.short} test <名称>"
        registry = self._registry
        if not registry:
            return "Endpoint 管理尚未就绪。"
        record = registry.get_scoped(
            event.get_platform_id(), event.get_sender_id(), args[0], adapter=self._github_chat_adapter(event),
        )
        if not record:
            return "此 Bot 下没有您名下的同名 Endpoint，请核对名称。"
        return describe_probe(await self._test_endpoint(record))

    async def _test_endpoint(
        self, record: EndpointRecord, reauthorize: Callable[[], None] | None = None,
    ) -> DeliveryStatus:
        if record.status == EndpointStatus.REVOKED.value or record.revoked_at:
            return DeliveryStatus("skipped", "test_revoked")
        if record.status != EndpointStatus.ACTIVE.value or not record.token_hash:
            return DeliveryStatus("skipped", "test_inactive")
        if record.paused:
            return DeliveryStatus("skipped", "endpoint_paused")
        server = self._server
        if not self._enabled or not server or not server.running:
            return DeliveryStatus("failed", "test_unavailable")
        if record.path in self._testing:
            return DeliveryStatus("skipped", "test_in_progress")
        bot = record.owner_platform_id
        platform = self.context.get_platform_inst(bot)
        meta = platform.meta() if platform is not None else None
        if not meta or meta.id != bot or meta.name not in ("aiocqhttp", "qq_official"):
            return DeliveryStatus("skipped", "adapter_capability_unknown")
        if not record.matches_adapter(meta.name):
            return DeliveryStatus("skipped", "adapter_changed")
        if meta.name == "qq_official" and any(
            ambiguous_official_group(record.provider, target.umo) for target in record.targets
        ):
            return DeliveryStatus("skipped", "ambiguous_group")

        def authorized() -> bool:
            if reauthorize:
                try:
                    reauthorize()
                except PageError:
                    # Stop before the next send. The page handler rechecks before returning data.
                    return False
            return (
                self._enabled and self._registry is not None and self._server is server
                and self.context.get_platform_inst(bot) is platform
                and record.matches_adapter(platform.meta().name)
            )

        self._testing.add(record.path)
        try:
            return await server.send_test(record, authorized, timeout=_TEST_TIMEOUT_SECONDS)
        finally:
            self._testing.remove(record.path)

    async def _handle_token_command(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> Any:
        """处理 /whn token 子命令。"""
        if event.get_sender_id() == DASHBOARD_OWNER:
            return "该身份不能通过聊天管理 Endpoint。"
        if not args:
            return (
                "用法:\n"
                f"  {commands.short} token new private [名称] [--provider <provider>] [--theme <light|dark>]\n"
                f"  {commands.short} token new group <数字群号> [名称]  (aiocqhttp)\n"
                f"  {commands.short} token new group current [名称]  (qq_official)\n"
                f"  {commands.short} token verify <request_id> <code>\n"
                f"  {commands.short} token list\n"
                f"  {commands.short} token pause <名称>\n"
                f"  {commands.short} token resume <名称>\n"
                f"  {commands.short} token ignore <名称> <add|remove|list|clear> [账号 ...]  (github)\n"
                f"  {commands.short} token rename <原名称> <新名称>\n"
                f"  {commands.short} token move <名称> group <数字群号|current>\n"
                f"  {commands.short} token move <名称> private\n"
                f"  {commands.short} token rotate <名称>\n"
                f"  {commands.short} token theme <名称> <light|dark>  (OMP / OneBot GitHub)\n"
                f"  {commands.short} token revoke <名称>\n"
                f"  {commands.short} token delete <名称>\n\n"
                "新建群通知：私聊领取凭据，10 分钟内在目标群向同一 Bot 验证，群验证通过后生效。\n"
                "aiocqhttp：原申请者须在预指定群以群主/管理员身份 verify。\n"
                "qq_official：仅限 Bot 单聊（C2C）申请，目标普通群任一群主/管理员可 verify。\n"
                "误绑先 revoke 停止投递，需复用名称再 delete 后重新申请。\n"
                "改名：所有者私聊原 Bot，URL 和凭据不变。请复制完整 Endpoint Path，不要按名称拼接 URL。\n"
                "迁移：群验证通过即换绑，迁回本人私聊立即生效，URL 和凭据不变。\n"
                "--theme 与 token theme 适用于 OMP 和 OneBot GitHub 入口，缺省为 light。\n"
                "GitHub：创建时可重复加 --ignore-sender <用户名或 id:数字>。之后在原 Bot 单聊管理。\n"
                "用户名是主页里的 login，不是显示名。查询失败可用 id:数字（见投递记录 sender.id）。\n"
                "按保存的用户名或 id:数字 移除；旧规则用 remove login:<登录名>。\n"
                "pause 暂停通知，保留 URL 和凭据；resume 恢复，不补发。\n"
                "revoke 使凭据失效且不可恢复，保留名称和撤销时间；delete 直接永久删除并释放名称，不再确认。"
            )

        action = args[0].lower()

        if action == "new":
            return await self._handle_token_new(event, args[1:], commands)
        elif action in ("pause", "resume"):
            return self._handle_token_pause(event, action, args[1:], commands)
        elif action == "rename":
            return self._handle_token_rename(event, args[1:], commands)
        elif action == "move":
            return self._handle_token_move(event, args[1:], commands)
        elif action == "verify":
            return await self._handle_token_verify(event, args[1:], commands)
        elif action == "list":
            return self._handle_token_list(event, commands)
        elif action == "ignore":
            return await self._handle_token_ignore(event, args[1:], commands)
        elif action == "rotate":
            return await self._handle_token_rotate(event, args[1:], commands)
        elif action == "theme":
            return self._handle_token_theme(event, args[1:], commands)
        elif action == "revoke":
            return await self._handle_token_revoke(event, args[1:], commands)
        elif action == "delete":
            return await self._handle_token_delete(event, args[1:], commands)
        else:
            return (
                f"❌ 未知 token 子命令：{action}\n"
                f"发送 {commands.short} help 查看可用命令。"
            )

    # ─── Token 管理 ──────────────────────────────────────────

    async def _handle_token_new(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> list[str] | str:
        """处理 /whn token new 命令。"""
        # 必须是私聊
        if not self._is_private(event):
            return "❌ 创建 endpoint 必须在私聊中执行。"

        if not args:
            return (
                "用法:\n"
                f"  {commands.short} token new private [名称]\n"
                f"  {commands.short} token new group <数字群号> [名称]  (aiocqhttp)\n"
                f"  {commands.short} token new group current [名称]  (qq_official)\n"
                "可选参数：--provider <provider>；OMP 和 OneBot GitHub 可加 --theme <light|dark>；"
                "GitHub 可重复加 --ignore-sender <用户名或 id:数字>"
            )

        # 只在完全省略 flag 时使用默认 Provider；错误参数不得静默回落。
        try:
            flags, filtered_args = self._creation_flags(args)
        except ValueError as exc:
            return f"❌ {exc}"
        provider = flags.get("--provider", [None])[0]
        theme = flags.get("--theme", [None])[0]
        ignore_senders = tuple(flags.get("--ignore-sender", ()))
        if ignore_senders and provider != "github":
            return "❌ --ignore-sender 只适用于 github endpoint。"
        adapter = self._get_adapter_kind(event)
        if provider == "github" and not self._github_chat_adapter(event):
            if adapter == "qq_official":
                return "❌ 请在 QQ 官方 Bot 单聊（C2C）中创建 GitHub 通知，不支持频道私信。"
            return "请在 OneBot 或 QQ 官方 Bot 的本人私聊中创建 GitHub 通知。"
        provider_notice = ""
        if provider is None:
            provider = DEFAULT_PROVIDER
            provider_notice = (
                f"\n\nℹ️ 未指定 --provider，已使用默认 {DEFAULT_PROVIDER} Provider；"
                f"请发送 event={MARKDOWN_EVENT} 的 Markdown 消息。"
                "OMP/OpenCode 接入请显式指定 --provider omp 或 --provider opencode。"
            )

        mode = filtered_args[0].lower() if filtered_args else ""
        name_param = (
            " ".join(filtered_args[1:]).strip() if len(filtered_args) > 1 else ""
        )

        # 验证 provider 值
        provider_ok, provider_msg = self._validate_create_provider(provider)
        if not provider_ok:
            return provider_msg
        theme_ok, theme_msg = self._validate_create_theme(provider, theme, adapter)
        if not theme_ok:
            return theme_msg
        theme = theme or DEFAULT_CARD_THEME

        if mode == "private":
            return await self._create_private_endpoint(
                event,
                name_param,
                provider=provider,
                provider_notice=provider_notice,
                theme=theme,
                ignore_senders=ignore_senders,
            )
        elif mode == "group":
            return await self._create_group_pending(
                event,
                filtered_args[1:],
                commands,
                provider=provider,
                provider_notice=provider_notice,
                theme=theme,
                ignore_senders=ignore_senders,
            )
        else:
            return (
                f"未知类型: {mode}\n"
                f"用法: {commands.short} token new private [名称] [--provider <provider>] [--theme <light|dark>]；"
                "群聊请按当前平台使用数字群号或 current"
            )

    @staticmethod
    def _creation_flags(args: list[str]) -> tuple[dict[str, list[str]], list[str]]:
        """仅 --ignore-sender 可重复；所有选项必须紧跟独立的值。"""
        flags: dict[str, list[str]] = {}
        positional: list[str] = []
        supported = {"--provider", "--theme", "--ignore-sender"}
        items = iter(args)
        for arg in items:
            if arg.partition("=")[0] not in supported:
                positional.append(arg)
                continue
            if "=" in arg:
                raise ValueError(f"{arg.partition('=')[0]} 必须使用独立参数形式")
            if arg in flags and arg != "--ignore-sender":
                raise ValueError(f"{arg} 不能重复指定")
            value = next(items, "").strip()
            if not value or value.startswith("--"):
                raise ValueError(f"{arg} 缺少有效值")
            flags.setdefault(arg, []).append(value)
        return flags, positional

    @staticmethod
    def _validate_create_theme(provider: str, theme: str | None, adapter: str) -> tuple[bool, str]:
        if theme is None:
            return True, ""
        if not supports_theme(provider, adapter):
            return False, "❌ --theme 只适用于 OMP 和 OneBot GitHub 入口。"
        if theme not in CARD_THEMES:
            return (
                False,
                f"❌ 不支持的主题: {theme}。可选: {' / '.join(CARD_THEMES)}",
            )
        return True, ""

    def _validate_create_provider(self, provider: str) -> tuple[bool, str]:
        """验证创建时指定的 provider 值是否可用。

        Returns:
            (is_valid, error_or_empty_message)
        """
        # Registry 是可用 Provider 的唯一运行时来源。
        reg = self._ensure_provider_registry()
        if reg is None:
            return False, "❌ ProviderRegistry 未初始化，请检查日志。"
        if reg.get(provider) is None:
            supported = ", ".join(sorted(reg.providers)) or "无"
            return (
                False,
                f"❌ 不支持的 provider: {provider}。当前支持的 provider: {supported}",
            )
        return True, ""

    def _ensure_provider_registry(self) -> ProviderRegistry | None:
        return self._provider_registry

    def _init_default_provider_registry(self) -> None:
        """构造时初始化并冻结默认 ProviderRegistry。"""
        reg = ProviderRegistry()
        reg.register(OmpProviderAdapter())
        reg.register(OpenCodeProviderAdapter())
        reg.register(MarkdownProviderAdapter())
        reg.register(GitHubProviderAdapter())
        reg.freeze()
        self._provider_registry = reg

    async def _resolve_github_senders(
        self,
        registry: EndpointRegistry,
        values: tuple[str, ...],
        *,
        creating: tuple[str, str, str] | None = None,
    ) -> tuple[tuple[str, ...], dict[str, str]]:
        if not values:
            return (), {}
        if creating and registry.get_scoped(*creating) is not None:
            raise IgnoreError("该名称的 Endpoint 已存在。")
        resolved = await resolve_senders(values)
        if self._registry is not registry:
            raise IgnoreError("插件已重载，请重试。")
        return resolved

    async def _create_private_endpoint(
        self,
        event: AstrMessageEvent,
        name_param: str,
        provider: str = DEFAULT_PROVIDER,
        provider_notice: str = "",
        theme: str = DEFAULT_CARD_THEME,
        ignore_senders: tuple[str, ...] = (),
    ) -> list[str] | str:
        """创建私聊 endpoint。"""
        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        owner_id = event.get_sender_id()
        platform_id = event.get_platform_id()
        target_umo = event.unified_msg_origin
        github_adapter = self._get_adapter_kind(event) if provider == "github" else "qq_official"

        endpoint_name = normalize_endpoint_name(name_param or "private")

        try:
            rules, logins = await self._resolve_github_senders(
                registry, ignore_senders, creating=(platform_id, owner_id, endpoint_name)
            )
            record, token = registry.create_private_endpoint(
                owner_platform_id=platform_id,
                name=endpoint_name,
                owner_user_id=owner_id,
                target_umo=target_umo,
                description=f"私聊 endpoint for {owner_id}",
                provider=provider,
                github_adapter=github_adapter,
                theme=theme,
                ignore_senders=rules,
                ignore_sender_logins=logins,
            )
        except IgnoreError as exc:
            return f"❌ 未创建 Endpoint。{exc}"
        except Exception as e:
            logger.error(f"[WebhookNotifier] 创建私聊 endpoint 失败: {e}")
            return "❌ 创建失败，请检查插件日志。"
        endpoint_path = record.path

        # 如果 HTTP 服务未运行，启动
        await self._ensure_server_running()

        private_notification_notice = ""
        if not bool(self.config.get("enable_private_notifications", False)):
            private_notification_notice = (
                "\n\nℹ️ 当前 Webhook 私聊状态通知已关闭：endpoint 和 Token 仍有效，"
                "但 Webhook 通知会返回 skipped。请在配置中开启 "
                "enable_private_notifications 并 reload 后恢复。"
            )

        ignored = f"忽略账号: {ignore_text(record)}\n" if rules else ""
        summary = (
            "✅ 私聊 endpoint 创建成功\n"
            f"名称: {endpoint_name}\n"
            f"Provider: {record.provider}\n"
            f"{ignored}"
            f"{self._theme_line(record)}"
            f"Endpoint Path: {endpoint_path}\n"
            f"{provider_notice}"
            f"{private_notification_notice}"
        )
        return [
            self._private_creation_summary(summary, endpoint_path),
            _credential_message(provider, token, endpoint_name),
        ]

    async def _create_group_pending(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
        provider: str = DEFAULT_PROVIDER,
        provider_notice: str = "",
        theme: str = DEFAULT_CARD_THEME,
        ignore_senders: tuple[str, ...] = (),
    ) -> list[str] | str:
        """创建群聊待验证 endpoint。"""
        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        owner_id = event.get_sender_id()
        platform_id = event.get_platform_id()
        adapter_kind = self._get_adapter_kind(event)
        if adapter_kind == "aiocqhttp":
            if not args:
                return (
                    f"❌ 请指定 QQ 群号: {commands.short} token new group "
                    "<数字群号> [名称]"
                )
            group_id = args[0].strip()
            if not re.fullmatch(r"[1-9][0-9]*", group_id):
                return "❌ aiocqhttp 群号必须是数字。"
            binding_mode = PREBOUND_GROUP
            target_group_id: str | None = group_id
            name_param = " ".join(args[1:]).strip() if len(args) > 1 else ""
            endpoint_name = normalize_endpoint_name(name_param or f"group_{group_id}")
        elif adapter_kind == "qq_official":
            if not args or args[0].lower() != "current":
                return (
                    f"❌ QQ 官方平台用法: {commands.short} "
                    "token new group current [名称]"
                )
            if not self._is_qq_c2c(event):
                return "❌ 请在 QQ 官方 Bot 单聊（C2C）中申请群通知，不支持频道私信。"
            binding_mode = BIND_CURRENT_GROUP
            target_group_id = None
            name_param = " ".join(args[1:]).strip() if len(args) > 1 else ""
            endpoint_name = normalize_endpoint_name(name_param or "group_current")
        else:
            return "❌ 当前平台不支持群聊 endpoint 验证。"

        try:
            rules, logins = await self._resolve_github_senders(
                registry, ignore_senders, creating=(platform_id, owner_id, endpoint_name)
            )
            record, _, code, credential = registry.create_group_pending(
                owner_platform_id=platform_id,
                name=endpoint_name,
                owner_user_id=owner_id,
                group_binding_mode=binding_mode,
                target_group_id=target_group_id,
                description=f"群聊 endpoint for {owner_id}",
                provider=provider,
                github_adapter=adapter_kind if provider == "github" else "qq_official",
                theme=theme,
                ignore_senders=rules,
                ignore_sender_logins=logins,
            )
        except IgnoreError as exc:
            return f"❌ 未创建 Endpoint。{exc}"
        except Exception as e:
            logger.error(f"[WebhookNotifier] 创建群聊待验证 endpoint 失败: {e}")
            return "❌ 创建失败，请检查插件日志。"
        endpoint_path = record.path

        target_line = (
            f"目标群: {target_group_id}\n"
            if binding_mode == PREBOUND_GROUP
            else "目标群: 验证时绑定当前群\n"
        )
        binding_notice = (
            "请在目标群中由群主或群管理员执行以下命令批准当前群。\n"
            if binding_mode == BIND_CURRENT_GROUP
            else "请本人在指定群以群主或管理员身份执行以下命令：\n"
        )
        ignored = f"忽略账号: {ignore_text(record)}\n" if rules else ""
        summary = (
            f"✅ 待验证申请已创建\n\n"
            f"名称: {endpoint_name}\n"
            f"Provider: {record.provider}\n"
            f"{ignored}"
            f"{self._theme_line(record)}"
            f"{target_line}"
            f"Endpoint Path: {endpoint_path}\n"
            f"有效期: 10 分钟\n\n"
            f"{binding_notice}"
            f"在群里 @ 同一 Bot 或加上群唤醒词：\n{COMMAND} verify {code}\n\n"
            "凭据另发一条私聊消息，群验证通过后生效。只在目标群向同一 Bot 发送验证命令，切勿转发凭据。"
            f"{provider_notice}"
        )
        delivery = _credential_message(provider, credential, endpoint_name)
        delivery.group_draft = record
        return [self._private_creation_summary(summary, endpoint_path, group=True), delivery]

    @staticmethod
    def _is_qq_c2c(event: AstrMessageEvent) -> bool:
        # 频道私信同为 FriendMessage，但 author.id 不是 C2C 身份。
        raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
        openid = getattr(getattr(raw, "author", None), "user_openid", None)
        return (
            isinstance(openid, str)
            and bool(openid.strip())
            and openid == event.get_sender_id()
            and event.unified_msg_origin
            == f"{event.get_platform_id()}:FriendMessage:{openid}"
        )

    def _github_chat_adapter(self, event: AstrMessageEvent) -> str:
        """不同适配器即使复用同一实例名和用户 ID，也不共享 GitHub 管理权限。"""
        adapter = self._get_adapter_kind(event)
        if adapter == "qq_official" and self._is_qq_c2c(event):
            return adapter
        if adapter == "aiocqhttp":
            user = event.get_sender_id()
            if re.fullmatch(r"[1-9][0-9]*", user) and event.unified_msg_origin == (
                f"{event.get_platform_id()}:FriendMessage:{user}"
            ):
                return adapter
        return ""

    def _handle_token_pause(
        self, event: AstrMessageEvent, action: str, args: list[str], commands: _CommandRoots,
    ) -> str:
        if not self._is_private(event):
            return "暂停和恢复必须由所有者在原 Bot 私聊中执行。"
        adapter = self._get_adapter_kind(event)
        if adapter == "qq_official" and not self._is_qq_c2c(event):
            return "请在 QQ 官方 Bot 单聊（C2C）中操作，不支持频道私信。"
        if adapter not in ("aiocqhttp", "qq_official"):
            return "当前平台不支持暂停和恢复。"
        if len(args) != 1:
            return f"用法: {commands.short} token {action} <名称>"
        registry = self._ensure_registry()
        if not registry:
            return "Registry 未初始化，请检查日志。"
        try:
            path = registry.set_paused(
                event.get_platform_id(), event.get_sender_id(), args[0], paused=action == "pause",
                adapter=self._github_chat_adapter(event),
            )
        except RegistryConflictError as exc:
            return str(exc)
        except RegistryPersistenceError:
            return "保存失败，入口状态不变，请稍后重试。"
        if action == "pause":
            if self._server:
                self._server.discard_paused(path)
            return (
                "通知已暂停，URL 和凭据不变。已提交给平台的消息无法撤回。\n"
                f"恢复请发送：{commands.short} token resume {args[0]}"
            )
        return "通知已恢复，只处理新事件，不补发暂停期间的通知。"

    def _handle_token_rename(
        self, event: AstrMessageEvent, args: list[str], commands: _CommandRoots
    ) -> str:
        if not self._is_private(event):
            return "改名必须由所有者在原 Bot 私聊中执行。"
        if len(args) != 2:
            return f"用法: {commands.short} token rename <原名称> <新名称>"
        if self._get_adapter_kind(event) == "qq_official" and not self._is_qq_c2c(event):
            return "请在 QQ 官方 Bot 单聊（C2C）中改名，不支持频道私信。"
        registry = self._ensure_registry()
        if not registry:
            return "Registry 未初始化，请检查日志。"
        name, new_name = args
        try:
            registry.rename_endpoint(
                event.get_platform_id(), event.get_sender_id(), name, new_name,
                adapter=self._github_chat_adapter(event),
            )
        except PendingCreationExpired as exc:
            return (
                f"{exc}如需释放原名称，可直接永久删除申请：\n"
                f"{commands.short} token delete {name}"
            )
        except RegistryConflictError as exc:
            return str(exc)
        except RegistryPersistenceError:
            return "改名保存失败，原名称不变，请稍后重试。"
        return f"Endpoint 已改名为 {new_name}，URL 和凭据不变。"

    def _handle_token_move(
        self, event: AstrMessageEvent, args: list[str], commands: _CommandRoots
    ) -> str:
        if not self._is_private(event):
            return "迁移必须由所有者在同一 Bot 私聊中发起。"
        if len(args) == 2 and args[1] == "private":
            group = None
        elif len(args) == 3 and args[1] == "group":
            group = args[2]
        else:
            return (
                f"用法: {commands.short} token move <名称> group <数字群号|current>\n"
                f"或 {commands.short} token move <名称> private"
            )
        registry = self._ensure_registry()
        if not registry:
            return "Registry 未初始化，请检查日志。"
        adapter = self._get_adapter_kind(event)
        if adapter == "qq_official" and not self._is_qq_c2c(event):
            return "请在 QQ 官方 Bot 单聊（C2C）中迁移，不支持频道私信。"
        if adapter == "aiocqhttp" and not self._github_chat_adapter(event):
            return "请在本人 OneBot 私聊中迁移。"
        try:
            challenge = registry.move_endpoint(
                event.get_platform_id(), event.get_sender_id(), args[0], adapter, group
            )
        except RegistryConflictError as exc:
            return str(exc)
        except RegistryPersistenceError:
            return "迁移保存失败，原绑定不变，请稍后重试。"
        if challenge is None:
            result = "已迁回本人私聊，URL 和凭据不变。"
            if not self.config.get("enable_private_notifications", False):
                result += "当前未开启 enable_private_notifications，私聊通知将跳过。"
            return result

        _, code = challenge
        instruction = (
            "请本人以群主或管理员身份在指定群验证"
            if adapter == "aiocqhttp"
            else "仅将验证命令交给目标群的群主或管理员，验证所在群将成为新目标"
        )
        return _PrivateSummary(
            f"{instruction}。请在 10 分钟内 @ 同一 Bot 或加上目标群的唤醒词：\n"
            f"{COMMAND} verify {code}\n"
            "验证前仍绑定原会话，验证通过即换绑，URL、凭据和暂停状态不变。"
        )

    async def _handle_token_verify(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
        *,
        short: bool = False,
    ) -> str:
        """新旧验证共用群角色检查、限速和原子消费。"""
        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        # 必须在群聊中执行
        if not self._is_group(event):
            return "❌ 验证命令必须在目标群中执行。"

        if short and len(args) != 1:
            return f"❌ 用法: {commands.short} verify <短码>"
        if not short and len(args) != 2:
            return f"❌ 用法: {commands.short} token verify <request_id> <code>"

        platform_id = event.get_platform_id()
        actor = (platform_id, event.get_group_id(), event.get_sender_id())
        now = time.monotonic()
        attempts = self._verification_attempts
        while attempts:
            oldest = next(iter(attempts))
            if attempts[oldest][0] > now:
                break
            del attempts[oldest]
        deadline, count = attempts.get(actor, (now + 60, 0))
        if count >= 5:
            return "❌ 验证尝试过多，请 1 分钟后再试。"
        # 在异步群资料查询前占用次数，避免并发绕过；成功后清除。
        attempts[actor] = (deadline, count + 1)
        code = args[-1].strip()
        if re.fullmatch(r"[A-HJ-NP-Z2-9]{8}", code, re.I | re.ASCII):
            code = code.upper()
        elif short:
            return "❌ 验证码不匹配，请检查 8 位短码。"
        if short:
            request_id = registry.request_for_code(platform_id, code)
            if not request_id:
                return "❌ 验证请求不存在或已过期"
        else:
            request_id = args[0].strip()
            if registry.get_pending_descriptor(platform_id, request_id) is None:
                return "❌ 验证请求不存在或已过期"

        adapter_kind = self._get_adapter_kind(event)
        if adapter_kind == "aiocqhttp":
            stable_owner_user_id = event.get_sender_id()
            verify_group_id = event.get_group_id()
            if not verify_group_id:
                return "❌ 无法获取当前群 ID，请确认 Bot 已在群内。"
            verified_role = await self._check_aiocqhttp_group_role(event)
        elif adapter_kind == "qq_official":
            context = self._get_qq_official_verification_context(event)
            if context is None:
                return "❌ 当前平台无法校验群管理员身份，群聊 token 验证失败。"
            verify_group_id, verified_role = context
            stable_owner_user_id = None
        else:
            return "❌ 当前平台无法校验群管理员身份，群聊 token 验证失败。"
        if verified_role is None:
            return "❌ 当前平台无法校验群管理员身份，群聊 token 验证失败。"

        if self._registry is not registry:
            return "❌ 查询群角色期间插件已重载，请重新验证。"
        try:
            result_status, result_msg, endpoint_name = registry.verify_group_endpoint(
                owner_platform_id=platform_id,
                request_id=request_id,
                code=code,
                stable_owner_user_id=stable_owner_user_id,
                group_id=str(verify_group_id),
                verified_role=verified_role,
            )
        except RegistryPersistenceError:
            return "验证结果保存失败，请稍后重试。"

        if result_status in {"moved", "ok"}:
            attempts.pop(actor, None)
        if result_status == "moved":
            return result_msg
        if result_status == "ok":
            await self._ensure_server_running()

            return f"✅ 群聊验证成功，Endpoint 已生效。\n名称: {endpoint_name}"
        return f"❌ {result_msg}"

    async def _handle_token_ignore(
        self, event: AstrMessageEvent, args: list[str], commands: _CommandRoots
    ) -> str:
        if not self._is_private(event):
            return "忽略名单必须由所有者在原 Bot 私聊中管理。"
        adapter = self._github_chat_adapter(event)
        if not adapter:
            return "请在原 OneBot 私聊或 QQ 官方 Bot 单聊（C2C）中管理忽略名单，不支持频道私信。"

        action = args[1].lower() if len(args) >= 2 else ""
        if not (
            (action in ("list", "clear") and len(args) == 2)
            or (action in ("add", "remove") and len(args) > 2)
        ):
            command = f"{commands.short} token ignore <名称>"
            return (
                f"用法:\n{command} add <用户名|id:数字> [...]\n"
                f"{command} remove <保存的用户名|id:数字|login:登录名> [...]\n"
                f"{command} list\n{command} clear\n"
                "GitHub 用户名是主页里的 login，不是显示名；纯数字也当用户名查询。"
                "查询失败可用 id:数字（见 Webhook 投递记录的 sender.id）。"
            )

        registry = self._ensure_registry()
        if not registry:
            return "Registry 未初始化，请检查日志。"
        name = args[0]
        try:
            current = registry.github_ignore_target(
                event.get_platform_id(), event.get_sender_id(), name, adapter=adapter,
            )
            if action != "list":
                rules, logins = tuple(args[2:]), {}
                if action == "add":
                    rules, logins = await self._resolve_github_senders(registry, rules)
                current = registry.update_github_ignores(current, action, rules, logins)
        except IgnoreError as exc:
            return f"忽略名单未修改。{exc}"
        except RegistryConflictError as exc:
            return str(exc)
        except RegistryPersistenceError:
            return "忽略名单保存失败，原名单不变，请稍后重试。"
        return f"{name} 的 GitHub 忽略名单：{ignore_text(current)}"

    def _handle_token_list(
        self,
        event: AstrMessageEvent,
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> str:
        """列出用户的所有 endpoint。"""
        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        # 必须是私聊
        if not self._is_private(event):
            return "❌ 查看 endpoint 列表请在私聊中执行。"
        if self._get_adapter_kind(event) == "qq_official" and not self._is_qq_c2c(event):
            return "请在 QQ 官方 Bot 单聊（C2C）中查询，不支持频道私信。"

        owner_id = event.get_sender_id()
        platform_id = event.get_platform_id()
        records = registry.list_visible_by_owner(platform_id, owner_id, adapter=self._github_chat_adapter(event))

        if not records:
            return (
                "📋 您当前没有可用的 endpoint。\n"
                "已撤销或已过期的 endpoint 不在默认列表中显示。\n"
                f"使用 {commands.short} token new private [名称] 创建。"
            )

        lines = ["📋 您的 Endpoint 列表:\n"]
        for rec in records:
            status_emoji = {
                EndpointStatus.ACTIVE.value: "🟢",
                EndpointStatus.PENDING_VERIFICATION.value: "🟡",
                EndpointStatus.EXPIRED.value: "🔴",
                EndpointStatus.REVOKED.value: "⚫",
            }.get(rec.status, "⚪")

            targets_str = (
                ", ".join(t.name for t in rec.targets) if rec.targets else "无"
            )

            ignored = ""
            if rec.ignore_senders:
                ignored = f"   忽略账号: {ignore_text(rec)}\n"
            lines.append(
                f"{'' if rec.paused else status_emoji + ' '}{rec.name}\n"
                f"   Provider: {rec.provider}\n"
                f"{ignored}"
                f"{self._theme_line(rec, indent='   ')}"
                f"   Endpoint Path: {rec.path}\n"
                f"   状态: {'已暂停' if rec.paused else rec.status}\n"
                f"   目标: {targets_str}\n"
                f"   创建: {rec.created_at[:19]}\n"
            )
            if rec.revoked_at:
                lines.append(f"   撤销: {rec.revoked_at[:19]}\n")

        return "\n".join(lines).strip()

    async def _handle_token_rotate(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> list[str] | str:
        """轮换 token。"""
        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        if not self._is_private(event):
            return "❌ 轮换 token 请在私聊中执行。"

        if not args:
            return f"❌ 请指定 endpoint 名称: {commands.short} token rotate <名称>"

        name = normalize_endpoint_name(" ".join(args))
        owner_id = event.get_sender_id()
        platform_id = event.get_platform_id()

        success, result = registry.rotate_token(platform_id, owner_id, name, adapter=self._github_chat_adapter(event))
        if not success:
            return f"❌ {result}"

        record = registry.get_by_owner_name(platform_id, owner_id, name)
        if record is None:
            return "❌ endpoint 不存在"
        label = "GitHub Secret" if record.provider == "github" else "Token"
        summary = (
            f"✅ {label} 已轮换\n"
            f"名称: {name}\n"
            f"Endpoint Path: {record.path}\n"
            f"⚠️ 旧 {label} 已立即失效。请更新外部系统配置。"
        )
        return [summary, _credential_message(record.provider, result, name)]

    @staticmethod
    def _theme_line(record: EndpointRecord, indent: str = "") -> str:
        if not record.supports_theme:
            return ""
        return f"{indent}卡片主题: {_theme_text(record.theme)}\n"

    def _handle_token_theme(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> str:
        """切换自己入口的卡片主题。"""
        if not self._is_private(event):
            return "❌ 切换卡片主题请在私聊中执行。"
        if len(args) < 2:
            return (
                f"❌ 用法: {commands.short} token theme <名称> <light|dark>"
            )

        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        name = normalize_endpoint_name(" ".join(args[:-1]))
        theme = args[-1].strip()
        success, message = registry.set_endpoint_theme(
            event.get_platform_id(), event.get_sender_id(), name, theme,
            adapter=self._github_chat_adapter(event),
        )
        if not success:
            return f"❌ {message}"
        return (
            f"✅ {message}\n"
            f"名称: {name}\n"
            f"卡片主题: {_theme_text(theme)}\n"
            "之后这个 endpoint 的图片通知按此主题渲染；纯文本通知不受影响。"
        )

    async def _handle_token_revoke(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> str:
        """撤销 endpoint。"""
        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        if not self._is_private(event):
            return "❌ 撤销 endpoint 请在私聊中执行。"

        if not args:
            return f"❌ 请指定 endpoint 名称: {commands.short} token revoke <名称>"

        name = normalize_endpoint_name(" ".join(args))
        owner_id = event.get_sender_id()
        platform_id = event.get_platform_id()

        success, message = registry.revoke_endpoint(platform_id, owner_id, name, adapter=self._github_chat_adapter(event))
        if not success:
            return f"❌ {message}"

        return f"✅ {message}"

    async def _handle_token_delete(
        self,
        event: AstrMessageEvent,
        args: list[str],
        commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS,
    ) -> str:
        """只有所有者能在原 Bot 私聊中永久删除自己的 Endpoint。"""
        if not self._is_private(event):
            return "❌ 永久删除 endpoint 请在私聊中执行。"
        if self._get_adapter_kind(event) == "qq_official" and not self._is_qq_c2c(event):
            return "请在 QQ 官方 Bot 单聊（C2C）中删除，不支持频道私信。"
        if len(args) != 1:
            return f"❌ 请指定 endpoint 的准确名称: {commands.short} token delete <名称>"

        registry = self._ensure_registry()
        if not registry:
            return "❌ Registry 未初始化，请检查日志。"

        # 删除不可恢复，不能将拼写错误的参数转换成另一个名称或 default。
        name = args[0]
        platform_id = event.get_platform_id()
        try:
            result, status = registry.delete_endpoint(
                platform_id, event.get_sender_id(), name, adapter=self._github_chat_adapter(event),
            )
        except Exception as exc:
            logger.error(
                "[WebhookNotifier] endpoint delete audit "
                f"operation=delete result=error platform={platform_id} "
                f"error={type(exc).__name__}"
            )
            return "❌ 永久删除失败，请检查插件日志。"

        log_message = (
            "[WebhookNotifier] endpoint delete audit "
            f"operation=delete result={result} status={status or 'none'} "
            f"platform={platform_id}"
        )
        if result == "deleted":
            logger.info(log_message)
            return (
                "✅ Endpoint 已永久删除\n"
                f"名称: {name}\n"
                "⚠️ 此操作不可恢复；名称已释放，原地址和凭据已失效。"
            )

        logger.warning(log_message)
        return "❌ endpoint 不存在（可能已永久删除）。"

    # ─── 辅助方法 ───────────────────────────────────────────

    def _ensure_registry(self) -> EndpointRegistry | None:
        return self._registry

    async def _ensure_server_running(self) -> None:
        """如果 HTTP 服务未运行，则启动。"""
        async with self._server_lock:
            if not self._server or not self._server.running:
                await self._start_server()

    async def _start_server(self) -> None:
        """启动 HTTP 服务。"""
        if not self._registry or not self._sender or not self._server_config:
            logger.error("[WebhookNotifier] 无法启动 HTTP 服务：组件未初始化")
            return
        try:
            self._server = WebhookServer(
                config=self._server_config,
                registry=self._registry,
                sender=self._sender,
                html_render=self.html_render,
                plugin_config=dict(self.config),
                template_registry=self._template_registry,
                provider_registry=self._provider_registry,
                display_context=self._display_context,
                daily=self._daily,
            )
            await self._server.start()
        except Exception as e:
            logger.error(f"[WebhookNotifier] 启动 HTTP 服务失败: {e}")

    def _get_render_mode(self) -> str:
        return self.config.get("render_mode", "html_image")

    @staticmethod
    def _is_private(event: AstrMessageEvent) -> bool:
        """检查是否为私聊消息。"""
        return event.session.message_type == MessageType.FRIEND_MESSAGE

    @staticmethod
    def _is_group(event: AstrMessageEvent) -> bool:
        """检查是否为群聊消息。"""
        return event.session.message_type == MessageType.GROUP_MESSAGE

    @staticmethod
    def _get_adapter_kind(event: AstrMessageEvent) -> str:
        try:
            value = event.get_platform_name()
        except (AttributeError, TypeError, NotImplementedError):
            return ""
        return value if isinstance(value, str) else ""

    async def _check_aiocqhttp_group_role(self, event: AstrMessageEvent) -> str | None:
        """仅通过 aiocqhttp 群资料判断 owner/admin/member。"""
        try:
            group_info = await event.get_group()
        except Exception as exc:
            if not self._is_controlled_aiocqhttp_error(exc):
                raise
            logger.warning(
                "[WebhookNotifier] aiocqhttp 群资料查询失败 "
                f"platform={event.get_platform_id()} error={type(exc).__name__}"
            )
            return None
        if group_info is None:
            return None

        sender_id = event.get_sender_id()
        owner_id = (
            getattr(group_info, "group_owner", None)
            or getattr(group_info, "owner", None)
            or getattr(group_info, "owner_id", None)
        )
        if owner_id and str(owner_id) == str(sender_id):
            return "owner"

        admins = (
            getattr(group_info, "group_admins", None)
            or getattr(group_info, "admins", None)
            or getattr(group_info, "admin_ids", None)
        )
        if admins and isinstance(admins, (list, tuple)):
            for admin in admins:
                admin_id = (
                    admin
                    if isinstance(admin, (str, int))
                    else getattr(admin, "user_id", None) or getattr(admin, "id", None)
                )
                if admin_id and str(admin_id) == str(sender_id):
                    return "admin"
        return "member"

    @staticmethod
    def _is_controlled_aiocqhttp_error(exc: Exception) -> bool:
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            return True
        error_type = type(exc)
        return error_type.__name__ in {"ActionFailed", "NetworkError"} and (
            "aiocqhttp" in error_type.__module__.lower()
        )

    @staticmethod
    def _get_qq_official_verification_context(
        event: AstrMessageEvent,
    ) -> tuple[str, str] | None:
        """仅从 QQ 官方群消息 raw_data 提取群与管理员角色。"""
        try:
            raw_data = event.message_obj.raw_message.raw_data
        except AttributeError:
            return None
        if not isinstance(raw_data, dict):
            return None
        group_openid = raw_data.get("group_openid")
        author = raw_data.get("author")
        if not isinstance(group_openid, str) or not group_openid.strip():
            return None
        if not isinstance(author, dict):
            return None
        member_openid = author.get("member_openid")
        member_role = author.get("member_role")
        if not isinstance(member_openid, str) or not member_openid.strip():
            return None
        if not isinstance(member_role, str) or member_role not in {
            "owner",
            "admin",
            "member",
        }:
            return None
        return group_openid, member_role

    # ─── 状态构建 ───────────────────────────────────────────

    def _build_status_text(
        self, commands: _CommandRoots = PLACEHOLDER_COMMAND_ROOTS
    ) -> _SafeStatusText:
        enabled = self._enabled
        server_running = self._server is not None and self._server.running
        active_count = self._registry.count_deliverable() if self._registry else 0
        theme_counts = (
            self._registry.count_active_omp_by_theme()
            if self._registry
            else dict.fromkeys(CARD_THEMES, 0)
        )
        theme_summary = " · ".join(
            f"{THEME_LABELS[theme]} {theme_counts[theme]} 个" for theme in CARD_THEMES
        )
        render_mode = self._get_render_mode()
        fallback = self.config.get("fallback_to_text", True)
        private_notifications = bool(
            self.config.get("enable_private_notifications", False)
        )
        notification_mode = (
            normalize_notification_mode(self.config.get("notification_mode"))
            if "notification_mode" in self.config
            else normalize_notification_mode()
        )
        min_duration_raw = self.config.get("min_completion_duration_seconds")
        min_duration = normalize_min_completion_duration(min_duration_raw)
        if min_duration_raw is not None and (
            not isinstance(min_duration_raw, int)
            or isinstance(min_duration_raw, bool)
            or min_duration_raw < MIN_COMPLETION_DURATION_MIN
            or min_duration_raw > MIN_COMPLETION_DURATION_MAX
        ):
            duration_display = "0 秒（检测到无效配置，已安全关闭过滤）"
        elif min_duration == 0:
            duration_display = "0 秒（过滤已关闭；不按耗时跳过通知）"
        else:
            duration_display = f"{min_duration} 秒（低于此时长的成功完成通知会被跳过）"
        host = self._server_config.host if self._server_config else "127.0.0.1"
        port = self._server_config.port if self._server_config else 18080
        base_path = self._server_config.base_path if self._server_config else "/webhook"

        # 检查早期占位 token。仅兼容用户本地旧配置，不在新配置界面展示。
        legacy_token = bool(str(self.config.get("webhook_token", "")).strip())

        lines = [
            f"{PLUGIN_NAME} 状态",
            "",
            f"启用状态：{'✅ 已启用' if enabled else '❌ 已禁用'}",
            f"HTTP 服务：{'✅ 运行中' if server_running else '⏸ 未启动'}",
            f"Active Endpoint：{active_count} 个",
            f"渲染模式：{render_mode}",
            f"OMP 卡片主题：{theme_summary}（按 Endpoint 设置，token list 查看）",
            f"渲染降级：{'开启' if fallback else '关闭'}",
            f"Webhook 私聊状态通知：{'开启' if private_notifications else '关闭'}",
            f"通知降噪模式：{notification_mode}",
            f"最短完成通知时长：{duration_display}",
            f"展示时区：{self._display_context.timezone_name}",
            f"监听 IP：{host}",
            f"监听端口：{port}",
            f"基础路径：{base_path}",
            "Base URL：请在 Plugin Page 中复制",
        ]

        if legacy_token:
            lines.append("")
            lines.append("⚠️ 检测到早期占位 webhook_token 配置（MVP 未启用）")
            lines.append(
                f"   请使用 {commands.short} token new 命令创建 managed endpoint。"
            )

        if commands.config_error:
            lines.extend(("", f"⚠️ {WAKE_PREFIX_DIAGNOSTIC}"))

        lines.extend(
            [
                "",
                "可用命令：",
                f"  {commands.long}  查看完整状态",
                f"  {commands.short}  查看状态 / 管理 endpoint",
            ]
        )

        return _SafeStatusText("\n".join(lines))

    @property
    def _enabled(self) -> bool:
        return bool(self.config.get("enabled", True))
