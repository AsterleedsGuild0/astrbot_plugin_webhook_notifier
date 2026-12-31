from __future__ import annotations

import re
import time
import traceback as tb_module
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Callable, cast

from astrbot import core as astrbot_core
from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context

from .github import GitHubEvent
from .github_avatar import GitHubAvatarCache
from .github_mentions import GitHubMentions
from .markdown import markdown_text_parts
from .models import EndpointRecord, NormalizedEvent, TargetAlias
from .onebot_delivery import OneBotDelivery
from .qq_delivery import QQDelivery, QQPreparationFailed, QQRejected, RenderCard, Skipped

DeliveryAttemptCallback = Callable[[], None]


@dataclass(frozen=True)
class DeliveryContext:
    """用于投递日志的可选上下文，由 Server 层传递到 Sender 进行关联日志记录。

    request_id 来自 HTTP 请求头或自动生成。
    provider  为事件来源 provider（如 ``omp``、``opencode``）。
    endpoint_name 为 EndpointRecord.name。
    """

    request_id: str = ""
    provider: str = ""
    endpoint_name: str = ""


# ─── 凭据清洗 ───────────────────────────────────────────────

_SENSITIVE_HEADER_PATTERN = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie)\s*[=:]\s*[^\r\n]+"
)
_SENSITIVE_VALUE_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|password|passwd|secret|token"
    r"|access[_-]?token|refresh[_-]?token)"
    r"\s*[=:]\s*(?:\"[^\"]*\"|'[^']*'|[^\s&#;,]+)"
)
_TOKEN_PATTERN = re.compile(r"\bwhn_[A-Za-z0-9_-]{43}\b")
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+\S+")
_TOKEN_SCHEME_PATTERN = re.compile(r"(?i)\bToken\s+(?!\[REDACTED_TOKEN\])\S+")
_URL_USERINFO_PATTERN = re.compile(r"(?i)(https?://)[^/@\s]+:[^@\s]+@")


def sanitize_log_text(text: object) -> str:
    """移除日志文本中已知的凭据模式，保留其余诊断原文。"""
    try:
        rendered = text if isinstance(text, str) else str(text)
    except Exception:
        return "[UNPRINTABLE]"
    rendered = _TOKEN_PATTERN.sub("[REDACTED_TOKEN]", rendered)
    rendered = _BEARER_PATTERN.sub("Bearer [REDACTED]", rendered)
    rendered = _TOKEN_SCHEME_PATTERN.sub("Token [REDACTED]", rendered)
    rendered = _URL_USERINFO_PATTERN.sub(r"\1[REDACTED]@", rendered)
    rendered = _SENSITIVE_HEADER_PATTERN.sub(
        lambda m: f"{m.group(1)}=[REDACTED]",
        rendered,
    )
    rendered = _SENSITIVE_VALUE_PATTERN.sub(
        lambda m: f"{m.group(1)}=[REDACTED]",
        rendered,
    )
    return rendered


def sanitize_exception(exc: BaseException) -> str:
    """格式化异常完整 traceback 后清洗凭据。

    保留异常类型、stack frame 路径、行号、函数名等非敏感原文。
    non-BaseException 输入安全返回空字符串。
    """
    if not isinstance(exc, BaseException):
        return ""
    raw = "".join(tb_module.format_exception(type(exc), exc, exc.__traceback__))
    return sanitize_log_text(raw)


class DeliveryAttemptTracker:
    """记录当前 owner 是否已经跨过平台发送边界。"""

    def __init__(self, is_current: Callable[[], bool] | None = None) -> None:
        self.is_current = is_current
        self.attempted = False
        self.accepted_groups = 0
        self.page_submitted = False
        # 仅本次请求复用群关系；渲染后仍校验实例和时效。
        self.groups: dict[str, tuple[QQDelivery, float] | str] = {}

    def mark(self) -> None:
        self.attempted = True

    def mark_page(self) -> None:
        self.page_submitted = True


def _mark_attempt(
    callback: DeliveryAttemptCallback | DeliveryAttemptTracker | None,
) -> None:
    if callback is None:
        return
    mark = getattr(callback, "mark", None)
    if callable(mark):
        mark()
        return
    cast(DeliveryAttemptCallback, callback)()


class Sender:
    """QQ 官方群 OMP 以平台受理为准，其他普通消息走 AstrBot 会话。"""

    def __init__(
        self, context: Context, enable_private_notifications: bool = False,
        *, github_avatars: GitHubAvatarCache | None = None,
        github_mentions: GitHubMentions | None = None,
    ) -> None:
        self._context = context
        self._enable_private_notifications = enable_private_notifications
        self._github_avatars = github_avatars
        self._github_mentions = github_mentions

    def preflight_private_notification_policy(
        self,
        endpoint: EndpointRecord,
        target_alias: str | None = None,
    ) -> list[dict[str, Any]] | None:
        """渲染前检查所选目标是否全部被私聊通知策略跳过。"""
        targets = _resolve_targets(endpoint, target_alias)
        if not targets:
            return None

        skipped = [
            _private_policy_result(target)
            for target in targets
            if _should_skip_target(self, target)
        ]
        return skipped if len(skipped) == len(targets) else None

    def _omp_group(
        self, endpoint: EndpointRecord, target: TargetAlias, is_current: Callable[[], bool] | None = None,
    ) -> QQDelivery | None:
        platform_id, _, suffix = target.umo.partition(":")
        kind, _, openid = suffix.partition(":")
        if endpoint.provider != "omp" or kind != "GroupMessage":
            return None
        if not platform_id:
            raise Skipped("target_scope_mismatch")
        platform = self._context.get_platform_inst(platform_id)
        meta = platform.meta() if platform is not None else None
        if meta is None or meta.id != platform_id:
            raise Skipped("adapter_capability_unknown")
        # v1 跨实例白名单迁移后没有唯一 owner，OneBot 仍按原目标 UMO 投递。
        if meta.name == "aiocqhttp":
            return None
        if meta.name != "qq_official":
            raise Skipped("adapter_capability_unknown")
        if platform_id != endpoint.owner_platform_id:
            raise Skipped("target_scope_mismatch")

        def resolve() -> Any:
            if self._context.get_platform_inst(platform_id) is not platform:
                raise Skipped("adapter_changed")
            if not getattr(platform, "_allow_group_proactive_send", False):
                raise Skipped("proactive_messages_disabled")
            scene = platform._session_scene.get(openid)
            if scene not in (None, "group"):
                raise Skipped("invalid_target")
            http = getattr(getattr(platform.get_client(), "api", None), "_http", None)
            if http is None or getattr(http, "is_sandbox", False):
                raise Skipped("adapter_capability_unknown")
            return http

        http = resolve()

        def check(_: TargetAlias | None) -> None:
            if is_current and not is_current():
                raise Skipped("endpoint_changed")
            if resolve() is not http:
                raise Skipped("adapter_changed")

        return QQDelivery(http, check)

    async def preflight_omp_groups(
        self, endpoint: EndpointRecord, alias: str | None, tracker: DeliveryAttemptTracker,
        context: DeliveryContext,
    ) -> list[dict[str, Any]] | None:
        start = time.monotonic()
        targets = _resolve_targets(endpoint, alias)
        skipped = []
        for target in targets:
            if _should_skip_target(self, target):
                skipped.append(_private_policy_result(target))
                continue
            try:
                group = self._omp_group(endpoint, target, tracker.is_current)
                if group is not None:
                    tracker.groups[target.umo] = (group, await group.check_group(target))
            except Skipped as exc:
                tracker.groups[target.umo] = str(exc)
            except Exception:
                tracker.groups[target.umo] = "adapter_capability_unknown"
            reason = tracker.groups.get(target.umo)
            if isinstance(reason, str):
                skipped.append(_group_skip(target, reason))
        if skipped and len(skipped) == len(targets):
            for result in skipped:
                _log_delivery(
                    logger.warning, reason=result["reason"], target_name=result["name"],
                    elapsed_ms=int((time.monotonic() - start) * 1000), delivery_context=context,
                )
            return skipped
        return None

    def github_render_umo(
        self, umos: tuple[str, ...], *, supports_umo: bool
    ) -> str | None:
        """只在获准目标共用同一 T2I 服务时共享卡片。旧版只能用全局服务。"""
        def endpoint(umo: str | None) -> str | None:
            return self._context.get_config(umo).get("t2i_endpoint") or None

        selected = umos[0] if supports_umo else None
        service = endpoint(selected)
        if any(endpoint(umo) != service for umo in umos if umo != selected):
            raise ValueError("无法为目标选择同一 T2I 服务")
        if not supports_umo:
            # 4.26.8 热保存会更新 get_config，但不会重建启动时的全局渲染器。
            startup = getattr(astrbot_core, "t2i_base_url", None)
            if not isinstance(startup, str) or (startup or None) != service:
                raise ValueError("无法确认旧版 T2I 启动地址与目标一致")
        return selected

    async def send_github(
        self, endpoint: EndpointRecord, event: NormalizedEvent, *,
        render: RenderCard | None, fallback_to_text: bool, is_current: Callable[[], bool],
        on_attempt: DeliveryAttemptCallback | None = None,
    ) -> list[dict[str, Any]]:
        """按 Endpoint 所属平台实例投递，不根据请求内容或 adapter 类型挑选 Bot。"""
        platform_id = endpoint.owner_platform_id
        if endpoint.github_adapter == "aiocqhttp":
            if not isinstance(event, GitHubEvent):
                raise ValueError("Expected a GitHub event")
            event.onebot = True
            return await OneBotDelivery(
                self._context, platform_id, is_current, self._enable_private_notifications,
            ).deliver(
                endpoint.targets, event, render, fallback_to_text,
                self._github_avatars, self._github_mentions, on_attempt,
            )

        def resolve_http() -> Any:
            platform = self._context.get_platform_inst(platform_id)
            if platform is None:
                return None
            meta = platform.meta()
            if meta.id != platform_id or meta.name != "qq_official":
                return None
            client = platform.get_client()
            http = getattr(getattr(client, "api", None), "_http", None)
            return None if getattr(http, "is_sandbox", False) else http

        http = resolve_http() if is_current() else None

        def check(target: TargetAlias | None) -> None:
            if not is_current():
                raise Skipped("endpoint_changed")
            if http is None or resolve_http() is not http:
                raise Skipped("adapter_capability_unknown")
            if target is not None:
                if target.umo.partition(":")[0] != platform_id:
                    raise Skipped("target_scope_mismatch")
                if _should_skip_target(self, target):
                    raise Skipped("private_notifications_disabled")
                if target.umo.startswith(f"{platform_id}:GroupMessage:"):
                    platform = self._context.get_platform_inst(platform_id)
                    if not getattr(platform, "_allow_group_proactive_send", False):
                        raise Skipped("proactive_messages_disabled")

        return await QQDelivery(http, check).deliver(
            endpoint.targets, event, render, fallback_to_text, self._github_avatars,
            on_attempt=on_attempt, mentions=self._github_mentions,
        )

    async def send_text(
        self,
        text: str,
        endpoint: EndpointRecord,
        target_alias: str | None = None,
        delivery_attempt_callback: DeliveryAttemptCallback
        | DeliveryAttemptTracker
        | None = None,
        delivery_context: DeliveryContext | None = None,
    ) -> list[dict[str, Any]]:
        """向 endpoint 绑定的目标发送纯文本消息。

        Args:
            text: 要发送的文本。
            endpoint: Endpoint 记录。
            target_alias: 可选的目标别名，必须是 endpoint.targets 白名单内的别名。
                          None 表示发送给所有绑定目标。
            delivery_attempt_callback: 可选发送边界回调。
            delivery_context: 可选投递日志上下文（request_id / provider / endpoint_name）。

        Returns:
            每个目标的发送结果列表：
            [{"name": str, "ok": bool, "error": str | None}, ...]
        """
        targets = _resolve_targets(endpoint, target_alias)
        if not targets:
            logger.warning("[WebhookNotifier] reason=no_targets")
            return [{"name": None, "ok": False, "error": "no_targets"}]

        preflight_results = self.preflight_private_notification_policy(
            endpoint, target_alias
        )
        if preflight_results is not None:
            return preflight_results

        parts = markdown_text_parts(text) if endpoint.provider == "markdown" else [text]
        preceding = [MessageChain([Plain(part)]).use_t2i(False) for part in parts]
        message_chain = preceding.pop()

        results: list[dict[str, Any]] = []
        for tgt in targets:
            result = await self._send_to_target(
                endpoint, tgt, message_chain, delivery_attempt_callback, delivery_context,
                preceding=preceding,
            )
            results.append(result)

        return results

    async def send_image(
        self,
        image_result: str | bytes,
        endpoint: EndpointRecord,
        target_alias: str | None = None,
        delivery_attempt_callback: DeliveryAttemptCallback
        | DeliveryAttemptTracker
        | None = None,
        delivery_context: DeliveryContext | None = None,
        caption: str = "",
    ) -> list[dict[str, Any]]:
        """向 endpoint 绑定的目标发送图片消息。

        图片结果必须是已渲染生成的图片，不再经过 T2I。
        支持的 image_result 类型：
        - str URL（http:// 或 https://）
        - str ``base64://...``
        - str ``data:image/...;base64,...``
        - str 本地文件路径
        - bytes

        Args:
            image_result: 图片渲染结果（URL / base64 / 路径 / bytes）。
            endpoint: Endpoint 记录。
            target_alias: 可选的目标别名。
            delivery_attempt_callback: 可选发送边界回调。
            delivery_context: 可选投递日志上下文。
            caption: 可选图片前单行文字，与图片同一条消息发送。

        Returns:
            每个目标的发送结果列表。
        """
        kwargs: dict[str, Any] = {}
        if delivery_attempt_callback is not None:
            kwargs["delivery_attempt_callback"] = delivery_attempt_callback
        if delivery_context is not None:
            kwargs["delivery_context"] = delivery_context
        if caption:
            kwargs["caption"] = caption
        return await self.send_images([image_result], endpoint, target_alias, **kwargs)

    async def send_images(
        self,
        image_results: Sequence[str | bytes],
        endpoint: EndpointRecord,
        target_alias: str | None = None,
        delivery_attempt_callback: DeliveryAttemptCallback
        | DeliveryAttemptTracker
        | None = None,
        delivery_context: DeliveryContext | None = None,
        caption: str = "",
    ) -> list[dict[str, Any]]:
        """向 endpoint 绑定的目标发送一条多图消息链。

        Args:
            image_results: 图片结果序列（1～2 个）。
            endpoint: Endpoint 记录。
            target_alias: 可选的目标别名。
            delivery_attempt_callback: 可选发送边界回调。
            delivery_context: 可选投递日志上下文。
            caption: 可选单行文字，放在图片前，整条消息只出现一次。
        """
        if isinstance(image_results, (str, bytes)) or not isinstance(
            image_results, Sequence
        ):
            return [{"name": None, "ok": False, "error": "invalid_image_count"}]

        image_values = list(image_results)
        if not 1 <= len(image_values) <= 2:
            return [{"name": None, "ok": False, "error": "invalid_image_count"}]
        return await self._send_image_chains(
            image_values, 0, endpoint, target_alias, delivery_attempt_callback, delivery_context, caption
        )

    async def send_image_pages(
        self,
        pages: Sequence[str | bytes],
        timeline: str | bytes | None,
        endpoint: EndpointRecord,
        target_alias: str | None = None,
        delivery_attempt_callback: DeliveryAttemptTracker | None = None,
        delivery_context: DeliveryContext | None = None,
        caption: str = "",
    ) -> list[dict[str, Any]]:
        """续页各用一条消息链；末页带预览和可选附图，仍然每链至多两图。"""
        if (
            endpoint.provider not in {"omp", "markdown"}
            or (endpoint.provider == "markdown" and timeline is not None)
            or isinstance(pages, (str, bytes))
            or len(pages) < 2
        ):
            return [{"name": None, "ok": False, "error": "invalid_image_count"}]
        images = [*pages, timeline] if timeline is not None else pages
        return await self._send_image_chains(
            images, len(pages) - 1, endpoint, target_alias,
            delivery_attempt_callback, delivery_context, caption,
        )

    async def _send_image_chains(
        self,
        image_values: Sequence[str | bytes],
        last_page: int,
        endpoint: EndpointRecord,
        target_alias: str | None,
        delivery_attempt_callback: DeliveryAttemptCallback | DeliveryAttemptTracker | None,
        delivery_context: DeliveryContext | None,
        caption: str,
    ) -> list[dict[str, Any]]:

        targets = _resolve_targets(endpoint, target_alias)
        if not targets:
            logger.warning("[WebhookNotifier] reason=no_targets")
            return [{"name": None, "ok": False, "error": "no_targets"}]

        preflight_results = self.preflight_private_notification_policy(
            endpoint, target_alias
        )
        if preflight_results is not None:
            return preflight_results

        # 先构造全部图片组件；任一失败时整条消息不发送。
        images: list[Image] = []
        for image_result in image_values:
            try:
                image = self._build_image_component(image_result)
            except Exception as exc:
                logger.warning(
                    "[WebhookNotifier] reason=unsupported_image_result "
                    f"type={type(exc).__name__}"
                )
                image = None
            if image is None:
                logger.warning(
                    "[WebhookNotifier] reason=unsupported_image_result "
                    "action=message_not_sent"
                )
                return [
                    {
                        "name": None,
                        "ok": False,
                        "error": "unsupported_image_result",
                    }
                ]
            images.append(image)

        # 消息链 — 图片已生成，不再 T2I。文字与主卡放在同一条消息，通知预览只看最后一条，
        # 拆开发送会让预览只剩“[图片]”。QQ 官方 Bot 会把这段文字显示在图片之后。
        message_chain = MessageChain()
        if caption:
            message_chain.chain.append(Plain(caption))
        message_chain.chain.extend(images[last_page:])
        message_chain.use_t2i(False)
        preceding = []
        for index in range(last_page):
            chain = MessageChain()
            chain.chain.append(images[index])
            chain.use_t2i(False)
            preceding.append(chain)

        results: list[dict[str, Any]] = []
        for tgt in targets:
            result = await self._send_to_target(
                endpoint, tgt, message_chain, delivery_attempt_callback, delivery_context,
                preceding=preceding,
            )
            results.append(result)

        return results

    @staticmethod
    def _build_image_component(image_result: str | bytes) -> Image | None:
        """根据 image_result 类型构造 Image 组件。

        Args:
            image_result: 图片渲染结果。

        Returns:
            Image 组件，或 None（无法识别的类型）。
        """
        if isinstance(image_result, str):
            result_str = image_result.strip()

            # base64:// 前缀 — 直接传给 Image
            if result_str.startswith("base64://"):
                return Image(file=result_str)

            # data:image/...;base64,... — 直接传给 Image
            if result_str.startswith("data:"):
                return Image(file=result_str)

            # URL
            if result_str.startswith("http://") or result_str.startswith("https://"):
                return Image(file=result_str)

            # 本地路径
            import os

            if os.path.exists(result_str):
                return Image(file=result_str)

            # 尝试作为纯 base64 解码
            try:
                import base64

                decoded = base64.b64decode(result_str)
                return Image.fromBytes(decoded)
            except Exception:
                pass

            logger.warning("[WebhookNotifier] reason=unsupported_image_result")
            return None

        if isinstance(image_result, bytes):
            return Image.fromBytes(image_result)

        logger.warning("[WebhookNotifier] reason=unsupported_image_result")
        return None

    async def _send_to_target(
        self,
        endpoint: EndpointRecord,
        target: TargetAlias,
        message_chain: MessageChain,
        delivery_attempt_callback: DeliveryAttemptCallback
        | DeliveryAttemptTracker
        | None = None,
        delivery_context: DeliveryContext | None = None,
        *,
        preceding: Sequence[MessageChain] = (),
    ) -> dict[str, Any]:
        """发送消息到单个目标。

        Args:
            target: 目标别名。
            message_chain: 消息链。
            delivery_attempt_callback: 可选发送边界回调。
            delivery_context: 可选投递日志上下文。
        """
        if _should_skip_target(self, target):
            return _private_policy_result(target)

        _start = time.monotonic()
        try:
            tracker = delivery_attempt_callback if isinstance(delivery_attempt_callback, DeliveryAttemptTracker) else None
            plan = tracker.groups.get(target.umo) if tracker else None
            if isinstance(plan, str):
                raise Skipped(plan)
            is_current = tracker.is_current if tracker else None
            group, expires = plan or (self._omp_group(endpoint, target, is_current), None)
            if group is not None:
                await group.send_omp(
                    target, message_chain, lambda: _mark_attempt(delivery_attempt_callback), expires,
                    preceding=preceding, on_page_accepted=tracker.mark_page if tracker else None,
                )
                if tracker:
                    tracker.accepted_groups += 1
                sent = True
            else:
                if is_current and not is_current():
                    raise Skipped("endpoint_changed")
                _mark_attempt(delivery_attempt_callback)
                for page in preceding:
                    sent = await self._context.send_message(target.umo, page)
                    if not sent:
                        break
                    if tracker:
                        tracker.mark_page()
                    if is_current and not is_current():
                        # 此目标至少一页已提交，不能再按整条跳过处理或重试。
                        return {
                            "name": target.name, "ok": False,
                            "error": "endpoint_changed", "retryable": False,
                        }
                else:
                    sent = await self._context.send_message(target.umo, message_chain)
            elapsed_ms = int((time.monotonic() - _start) * 1000)
            if not sent:
                _log_delivery(
                    logger.error,
                    reason="session_not_found",
                    target_name=target.name,
                    elapsed_ms=elapsed_ms,
                    delivery_context=delivery_context,
                )
                return {"name": target.name, "ok": False, "error": "session_not_found"}
            _log_delivery(
                logger.info,
                reason="message_sent",
                target_name=target.name,
                elapsed_ms=elapsed_ms,
                delivery_context=delivery_context,
            )
            return {"name": target.name, "ok": True, "error": None}
        except Skipped as exc:
            _log_delivery(
                logger.warning, reason=str(exc), target_name=target.name,
                elapsed_ms=int((time.monotonic() - _start) * 1000),
                delivery_context=delivery_context,
            )
            return _group_skip(target, str(exc))
        except QQPreparationFailed:
            _log_delivery(
                logger.error, reason="qq_preparation_failed", target_name=target.name,
                elapsed_ms=int((time.monotonic() - _start) * 1000),
                delivery_context=delivery_context,
            )
            return {
                "name": target.name, "ok": False,
                "error": "qq_preparation_failed", "retryable": False,
            }
        except QQRejected:
            _log_delivery(
                logger.error, reason="qq_rejected", target_name=target.name,
                elapsed_ms=int((time.monotonic() - _start) * 1000),
                delivery_context=delivery_context,
            )
            return {"name": target.name, "ok": False, "error": "qq_rejected"}
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - _start) * 1000)
            _log_delivery_exception(
                exc,
                target_name=target.name,
                elapsed_ms=elapsed_ms,
                delivery_context=delivery_context,
            )
            return {"name": target.name, "ok": False, "error": "send_failed"}


def _log_delivery(
    log_fn: Any,
    *,
    reason: str,
    target_name: str,
    elapsed_ms: int,
    delivery_context: DeliveryContext | None = None,
) -> None:
    """记录单次投递结果日志（成功或 session_not_found）。"""
    parts = [
        "[WebhookNotifier]",
        "phase=delivery",
        f"reason={reason}",
        f"target={target_name}",
        f"elapsed_ms={elapsed_ms}",
    ]
    if delivery_context:
        parts.append(f"request_id={delivery_context.request_id}")
        parts.append(f"provider={delivery_context.provider}")
        parts.append(f"endpoint={delivery_context.endpoint_name}")
    log_fn(" ".join(parts))


def _log_delivery_exception(
    exc: BaseException,
    *,
    target_name: str,
    elapsed_ms: int,
    delivery_context: DeliveryContext | None = None,
) -> None:
    """OMP 只记录固定失败类别；其他 Provider 保持既有清洗行为。"""
    if delivery_context is not None and delivery_context.provider == "omp":
        _log_delivery(
            logger.error,
            reason="send_failed",
            target_name=target_name,
            elapsed_ms=elapsed_ms,
            delivery_context=delivery_context,
        )
        return
    parts = [
        "[WebhookNotifier]",
        "phase=delivery",
        "reason=send_failed",
        f"target={target_name}",
        f"elapsed_ms={elapsed_ms}",
        f"exc_type={type(exc).__name__}",
    ]
    if delivery_context:
        parts.append(f"request_id={delivery_context.request_id}")
        parts.append(f"provider={delivery_context.provider}")
        parts.append(f"endpoint={delivery_context.endpoint_name}")
    summary = " ".join(parts)
    # 安全格式化 traceback 并清洗凭据后记录
    try:
        sanitized_tb = sanitize_exception(exc)
    except Exception:
        sanitized_tb = (
            f"[WebhookNotifier] sanitize_exception failed for type={type(exc).__name__}"
        )
    logger.error(f"{summary}\n{sanitized_tb}")


def _should_skip_target(sender: Sender, target: TargetAlias) -> bool:
    return not sender._enable_private_notifications and _is_private_umo(target.umo)


def _is_private_umo(umo: str) -> bool:
    parts = umo.split(":", 2)
    return len(parts) >= 2 and parts[1] == "FriendMessage"


def _group_skip(target: TargetAlias, reason: str) -> dict[str, Any]:
    return {"name": target.name, "ok": True, "skipped": True, "error": None,
            "reason": reason, "retryable": False}


def _private_policy_result(target: TargetAlias) -> dict[str, Any]:
    return {
        "name": target.name,
        "ok": True,
        "skipped": True,
        "error": None,
        "reason": "private_notifications_disabled",
    }


def _resolve_targets(
    endpoint: EndpointRecord, target_alias: str | None
) -> list[TargetAlias]:
    """解析目标列表。

    如果指定了 target_alias，则只返回白名单中匹配的别名。
    如果未指定，返回所有目标。
    """
    if not endpoint.targets:
        return []

    if target_alias is None:
        return list(endpoint.targets)

    matched = [t for t in endpoint.targets if t.name == target_alias]
    return matched
