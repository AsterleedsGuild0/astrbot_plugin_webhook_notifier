"""Last dispatch per endpoint in this plugin lifetime; no payloads or adapter text."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


_REASONS = {
    "proactive_messages_disabled": "目标会话未开启主动消息。请检查会话设置和 Bot 的主动发送开关。",
    "private_notifications_disabled": "插件未开启私聊通知。",
    "friend_relationship_missing": "请先添加 Bot 为好友。",
    "bot_state_forbidden": "平台拒绝查询群关系，请检查 Bot 权限。",
    "group_membership_unknown": "无法确认 Bot 是否仍在目标群。",
    "target_existence_unknown": "无法确认目标是否存在，请检查好友或群关系。",
    "adapter_capability_unknown": "无法确认 Bot 的投递能力，请检查平台实例和连接。",
    "adapter_changed": "平台实例已变更。",
    "endpoint_changed": "Endpoint 已变更或停用。",
    "target_scope_mismatch": "目标与 Bot 不匹配。",
    "invalid_target": "目标会话无效。",
    "ignored_sender": "发起人在忽略名单中。",
    "branch_filtered": "分支不在通知范围内。",
    "action_filtered": "该操作不在通知范围内。",
    "unsupported_event": "不支持此 GitHub 事件。",
    "notification_mode_filtered": "当前通知模式已过滤此事件。",
    "completion_below_duration_threshold": "任务耗时低于通知阈值。",
    "queue_full": "投递队列已满，请稍后再试。",
    "card_failed": "卡片生成失败，请检查渲染服务。",
    "render_failed": "无法生成通知，请检查模板和渲染服务。",
    "qq_preparation_failed": "QQ 素材准备失败，请检查图片和平台连接。",
    "qq_rejected": "QQ 拒绝发送，请检查平台权限和发送额度。",
    "no_targets": "没有可用的投递目标。",
    "session_not_found": "AstrBot 未找到目标会话，请检查 Bot 连接。",
}


class DeliveryStatus:
    """Each new request replaces the object, so late completions only update their own attempt."""

    def __init__(self, state: str, reason: str = "") -> None:
        self.update(state, reason)

    def update(self, state: str, reason: str = "") -> None:
        self.state = state
        self.at = datetime.now(timezone.utc).isoformat()
        self.reason = _REASONS.get(reason, "")
        if state == "uncertain":
            self.reason = "未能确认全部发送结果，可能已有消息被受理。" + self.reason
        if state == "failed" and not self.reason:
            self.reason = "发送失败，请检查 Bot 连接、发送权限和插件日志。"

    def finish(
        self, results: list[dict[str, Any]], *, accepted: bool, page_submitted: bool = False,
    ) -> None:
        if not results:
            self.update("failed", "no_targets")
            return
        failed = next((r for r in results if not r.get("ok")), None)
        skipped = next((r for r in results if r.get("skipped")), None)
        if not failed and not skipped:
            self.update("accepted" if accepted else "submitted")
            return
        reason = failed.get("error") if failed else skipped.get("reason")
        if page_submitted or any(
            r.get("error") == "send_failed" or (r.get("ok") and not r.get("skipped"))
            for r in results
        ):
            self.update("uncertain", reason)
        else:
            self.update("failed" if failed else "skipped", reason)

    def public(self) -> dict[str, str]:
        return {"state": self.state, "at": self.at, "reason": self.reason}


class DeliverySlot:
    """Bound to the authenticated route, even while waiting for an idempotency claim."""

    latest: DeliveryStatus | None = None

    def start(self, state: str, reason: str = "") -> DeliveryStatus:
        self.latest = DeliveryStatus(state, reason)
        return self.latest
