"""Bounded dispatch receipts. Never retain payloads, IDs, target names or adapter text."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import deque
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any

from astrbot.api import logger

if TYPE_CHECKING:
    from .models import EndpointRecord


HISTORY_LIMIT = 20
_MAX_SNAPSHOT_BYTES = 16 * 1024
_PENDING = {"processing", "queued"}
_STATES = _PENDING | {"accepted", "submitted", "failed", "skipped", "uncertain"}
# GitHub event names can come straight from a header, even on signed requests.
_EVENTS = {
    "ping", "push", "issues", "issue_comment", "pull_request", "pull_request_review",
    "create", "delete", "release", "workflow_run", "discussion", "discussion_comment",
    "pull_request_review_thread", "commit_comment",
    "pull_request_review_comment", "markdown.message", "omp.session_stop", "omp.run_finished",
    "omp.daily_report",
    "omp.action_required", "omp.attention_required", "omp.credential_disabled", "opencode.session_idle",
    "opencode.session_error", "opencode.permission_asked", "opencode.question_asked",
}


_REASONS = {
    "proactive_messages_disabled": "目标会话未开启主动消息。请检查会话设置和 Bot 的主动发送开关。",
    "private_notifications_disabled": "插件未开启私聊通知。需要私聊推送时，请在插件设置中开启。",
    "friend_relationship_missing": "请先添加 Bot 为好友。",
    "bot_state_forbidden": "平台拒绝查询群关系，请检查 Bot 权限。",
    "group_membership_unknown": "无法确认 Bot 是否仍在目标群，请核对群成员和 Bot 权限。",
    "target_existence_unknown": "无法确认目标是否存在，请检查好友或群关系。",
    "adapter_capability_unknown": "无法确认 Bot 的投递能力，请检查平台实例和连接。",
    "adapter_changed": "平台实例已变更，请核对 Bot 实例和连接。",
    "endpoint_changed": "Endpoint 已变更或停用，请刷新后核对入口状态。",
    "endpoint_paused": "入口已暂停，恢复后只处理新通知。",
    "target_scope_mismatch": "目标与 Bot 不匹配，请核对接收会话所属实例。",
    "invalid_target": "目标会话无效，请核对会话类型和标识。",
    "ignored_sender": "发起人在忽略名单中，请核对下方的用户名和数字 ID。",
    "branch_filtered": "只通知默认分支的非删除推送，请核对仓库默认分支和推送类型。",
    "action_filtered": "该操作不在通知范围内，请核对 GitHub 事件的 action。",
    "unsupported_event": "不支持此 GitHub 事件，请检查仓库的 Webhook 事件订阅。",
    "notification_type_filtered": "此入口未选择该通知类型，请核对 OMP 入口的通知设置。",
    "notification_mode_filtered": "当前通知模式已过滤此事件，请核对生效的降噪模式和会话范围。",
    "completion_below_duration_threshold": "任务耗时低于通知阈值，请核对生效的最短完成时长。",
    "idempotency_capacity": "并发处理的事件过多，本次未发送。请稍后再试。",
    "interrupted": "处理期间服务中断，未记录最终结果。",
    "queue_stopped": "服务停止时事件仍在排队，未提交发送。",
    "send_failed": "发送调用未返回明确结果，请检查 Bot 连接。",
    "ref_filtered": "只通知分支和标签变更。",
    "conclusion_filtered": "该工作流结果不在通知范围内。",
    "workflow_not_failed": "该工作流此前没有待恢复的失败。",
    "test_unavailable": "请确认插件已启用、服务已启动且支持该 Provider。",
    "test_in_progress": "同一入口正在测试，请等待本次结果。",
    "test_inactive": "请确认入口已启用、已完成验证并已领取凭据。",
    "test_revoked": "入口已撤销，请改用已启用的入口。",
    "ambiguous_group": "QQ 官方适配器会截断此群标识，无法安全投递。请核对接收会话。",
    "test_timeout": "发送前准备超时，未提交消息。请检查渲染服务和 Bot 连接。",
    "queue_full": "投递队列已满，请稍后再试。",
    "card_failed": "卡片生成失败，请检查渲染服务。",
    "render_failed": "无法生成通知，请检查模板和渲染服务。",
    "qq_preparation_failed": "QQ 素材准备失败，请检查图片和平台连接。",
    "qq_rejected": "QQ 拒绝发送，请检查平台权限和发送额度。",
    "no_targets": "没有可用的投递目标，请核对接收会话。",
    "session_not_found": "AstrBot 未找到目标会话，请检查 Bot 连接。",
}


class DeliveryStatus:
    """Each new request replaces the object, so late completions only update their own attempt."""

    def __init__(self, state: str, reason: str = "", *, event: str = "", at: str = "") -> None:
        self.event = event if event in _EVENTS else ""
        self.on_finish: Callable[[], None] | None = None
        self.state = state
        self.code = reason if reason in _REASONS else ""
        self.at = at or datetime.now(timezone.utc).isoformat()

    def update(self, state: str, reason: str = "") -> None:
        self.state = state
        self.at = datetime.now(timezone.utc).isoformat()
        self.code = reason if reason in _REASONS else ""
        if self.on_finish:
            self.on_finish()
            self.on_finish = None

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

    def metadata(self) -> dict[str, str]:
        return {"state": self.state, "at": self.at, "event": self.event, "code": self.code}

    def reason_text(self) -> str:
        reason = _REASONS.get(self.code, "")
        if self.state == "uncertain":
            reason = "未能确认全部发送结果，可能已有消息被受理。" + reason + "请先核对目标会话，避免重复发送。"
        elif self.state == "failed" and not reason:
            reason = "发送失败，请检查 Bot 连接、发送权限和插件日志。"
        elif self.state == "skipped" and not reason:
            reason = "未提交发送，请核对通知策略和目标会话权限。"
        return reason

    def public(self) -> dict[str, str]:
        return {**self.metadata(), "reason": self.reason_text()}

    @classmethod
    def restore(cls, row: dict) -> DeliveryStatus:
        if not isinstance(row, dict) or row.keys() != {"state", "at", "event", "code"}:
            raise ValueError
        state, at = row["state"], row["at"]
        if not all(isinstance(v, str) for v in row.values()) or state not in _STATES:
            raise ValueError
        # Re-encode the timestamp too: fromisoformat accepts arbitrary separators.
        instant = datetime.fromisoformat(at)
        if instant.tzinfo != timezone.utc or instant.isoformat() != at:
            raise ValueError
        if state in _PENDING:
            return cls("uncertain", "interrupted", event=row["event"], at=at)
        return cls(state, row["code"], event=row["event"], at=at)


def history_path(directory: Path, record: EndpointRecord) -> Path:
    # A rename or credential rotation preserves the route. An offline platform rebind
    # must not inherit history, even if cleanup was interrupted before the next load.
    route = [record.path, record.created_at, record.provider, record.github_instance,
             record.owner_platform_id, record.owner_user_id, [(t.name, t.umo) for t in record.targets]]
    return directory / (sha256(json.dumps(route).encode()).hexdigest() + ".json")


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("[WebhookNotifier] 无法清除旧投递记录，请检查插件数据目录权限。")


class DeliveryGuard:
    """Shared by unfinished work on one route until pause, move or deletion."""

    reason = ""

    def __call__(self) -> bool:
        return not self.reason


class DeliverySlot:
    """One route, newest dispatch first. Late completions never reinsert evicted entries."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self.records: deque[DeliveryStatus] = deque(maxlen=HISTORY_LIMIT)
        self.guard = DeliveryGuard()

    def pause(self) -> None:
        self.guard.reason = "endpoint_paused"
        self.guard = DeliveryGuard()

    @property
    def latest(self) -> DeliveryStatus | None:
        return self.records[0] if self.records else None

    def start(self, state: str, reason: str = "", *, event: str = "") -> DeliveryStatus:
        entry = DeliveryStatus(state, reason, event=event)
        if len(self.records) == HISTORY_LIMIT:
            self.records[-1].on_finish = None
        self.records.appendleft(entry)
        if state in _PENDING and self._path:
            entry.on_finish = self._save
        self._save()
        return entry

    def detach(self) -> None:
        # Old queued requests and waiters retain this slot after a committed move.
        self.guard.reason = "endpoint_changed"
        path, self._path = self._path, None
        if path:
            _remove(path)

    def _save(self) -> None:
        path = self._path
        if not path:
            return
        tmp = None
        try:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=".receipt-", mode="w", delete=False
            ) as handle:
                tmp = Path(handle.name)
                handle.write(json.dumps([entry.metadata() for entry in self.records]))
            os.replace(tmp, path)
        except OSError:
            # Observability must never turn a successful send into a retry.
            logger.warning("[WebhookNotifier] 无法保存投递记录，请检查插件数据目录和可用空间。")
            if tmp:
                _remove(tmp)


def load_history(directory: Path, records: Iterable[EndpointRecord]) -> dict[str, DeliverySlot]:
    slots = {}
    try:
        files = set(directory.iterdir())
    except FileNotFoundError:
        return slots
    except OSError:
        logger.warning("[WebhookNotifier] 无法读取投递记录目录，请检查插件数据目录权限。")
        return slots
    for record in records:
        path = history_path(directory, record)
        if path not in files:
            continue
        files.remove(path)
        slot = DeliverySlot(path)
        try:
            with path.open("rb") as handle:
                raw = handle.read(_MAX_SNAPSHOT_BYTES + 1)
            if len(raw) > _MAX_SNAPSHOT_BYTES:
                raise ValueError
            rows = json.loads(raw)
            if not isinstance(rows, list):
                raise ValueError
            slot.records.extend(DeliveryStatus.restore(row) for row in rows[:HISTORY_LIMIT])
            if len(rows) > HISTORY_LIMIT or any(
                entry.metadata() != row for entry, row in zip(slot.records, rows)
            ):
                slot._save()
        except (ValueError, RecursionError, OSError):
            slot.records.clear()
            logger.warning("[WebhookNotifier] 无法读取投递记录，已跳过该入口的历史。")
        slots[record.path] = slot
    for path in files:
        if re.fullmatch(r"[0-9a-f]{64}\.json|\.receipt-[a-z0-9_]+", path.name):
            _remove(path)
    return slots
