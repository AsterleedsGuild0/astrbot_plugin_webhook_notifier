from __future__ import annotations

import hmac
import json
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
from itertools import chain
from pathlib import Path
from typing import Any, Callable, TypeVar
from uuid import uuid4

from astrbot.api import logger

from .delivery_status import DeliverySlot, history_path, load_history
from .endpoint_sessions import _onebot_target
from .github_ignore import is_id_rule, is_login, removal_keys
from .models import (
    CARD_THEMES,
    DEFAULT_CARD_THEME,
    DeliveryAuthentication,
    EndpointRecord,
    EndpointStatus,
    TargetAlias,
)
from .notification_policy import validate_omp_policy
from .providers import DEFAULT_PROVIDER
from .security import (
    TOKEN_HASH_ALGORITHM,
    generate_request_id,
    generate_token,
    generate_verification_code,
    github_secret,
    hash_token,
    load_server_secret,
    verify_token,
)

REGISTRY_FILENAME = "webhook_tokens.json"
REGISTRY_VERSION = 2
GITHUB_REGISTRY_VERSION = 3
OPTIONAL_SETTINGS_VERSION = 4
GITHUB_ADAPTER_VERSION = 5
PENDING_EXPIRY_SECONDS = 600
MANAGED = "managed"
# Reserved outside the numeric OneBot and QQ OpenID namespaces.
DASHBOARD_OWNER = "dashboard:admin"
QUARANTINED_LEGACY = "quarantined_legacy"
PREBOUND_GROUP = "prebound_group"
BIND_CURRENT_GROUP = "bind_current_group"
GROUP_BINDING_MODES = {PREBOUND_GROUP, BIND_CURRENT_GROUP}
AWAITING_GROUP_ADMIN = "awaiting_group_admin"
GROUP_VERIFIED_WAITING_OWNER = "group_verified_waiting_owner"
AWAITING_MOVE_ADMIN = "awaiting_move_admin"
ADMIN_CHALLENGES = {AWAITING_GROUP_ADMIN, AWAITING_MOVE_ADMIN}
PENDING_PHASES = ADMIN_CHALLENGES | {GROUP_VERIFIED_WAITING_OWNER}
VISIBLE_STATUSES = {
    EndpointStatus.ACTIVE.value,
    EndpointStatus.PENDING_VERIFICATION.value,
}


class RegistryError(RuntimeError):
    """Registry 基础错误。"""


class RegistryLoadError(RegistryError):
    """Registry 加载或迁移失败。"""


class RegistryPersistenceError(RegistryError):
    """Registry durable write 失败。"""


class RegistryConflictError(RegistryError):
    """请求与 Endpoint 约束冲突。"""


class PendingCreationExpired(RegistryConflictError):
    """群创建申请已到期，但尚未清理为终态。"""


def normalize_endpoint_name(name: str, fallback: str = "default") -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", name.strip())
    normalized = normalized.strip("-._")
    return normalized or fallback


def _find_by_path(
    path: str, records: dict[str, EndpointRecord], quarantine: dict[str, EndpointRecord]
) -> EndpointRecord | None:
    for record in chain(records.values(), quarantine.values()):
        if record.path == path:
            return record
    return None


def _new_endpoint_path(
    records: dict[str, EndpointRecord], quarantine: dict[str, EndpointRecord]
) -> str:
    while True:
        path = f"u/{uuid4()}"
        if _find_by_path(path, records, quarantine) is None:
            return path


def _record_key(platform_id: str, owner_user_id: str, name: str) -> str:
    return json.dumps(
        [platform_id, owner_user_id, name], ensure_ascii=False, separators=(",", ":")
    )


def _scoped_record(
    records: dict[str, EndpointRecord], key: str, adapter: str | None,
) -> EndpointRecord | None:
    """聊天请求须匹配原适配器；Dashboard 管理和内部查询使用完整管理键。"""
    record = records.get(key)
    if record and adapter is not None and not record.matches_adapter(adapter):
        return None
    return record


def _pending_key(platform_id: str, request_id: str) -> str:
    return json.dumps(
        [platform_id, request_id], ensure_ascii=False, separators=(",", ":")
    )


def _decode_key(key: str, length: int, label: str) -> list[str]:
    try:
        value = json.loads(key)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RegistryLoadError(f"非法 {label} key") from exc
    if (
        not isinstance(value, list)
        or len(value) != length
        or not all(isinstance(part, str) and part for part in value)
    ):
        raise RegistryLoadError(f"非法 {label} key")
    canonical = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if key != canonical:
        raise RegistryLoadError(f"非 canonical {label} key")
    return value


def _json_no_duplicates(data: bytes) -> Any:
    def hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise RegistryLoadError(f"JSON 存在重复 key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=hook)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryLoadError(f"Registry JSON 非法: {exc}") from exc


def _platform_from_targets(targets: list[TargetAlias]) -> str | None:
    if not targets:
        return None
    platforms: set[str] = set()
    for target in targets:
        if not all(
            isinstance(value, str) and value for value in (target.name, target.umo)
        ):
            return None
        parts = target.umo.split(":")
        if len(parts) < 3 or any(not part for part in parts[:3]):
            return None
        platforms.add(parts[0])
    return next(iter(platforms)) if len(platforms) == 1 else None


def supports_omp_policy(record: EndpointRecord) -> bool:
    return (
        record.management_state == MANAGED
        and record.provider == "omp"
        and record.status == EndpointStatus.ACTIVE.value
    )


def active_github(record: EndpointRecord) -> bool:
    return (record.provider == "github" and record.status == EndpointStatus.ACTIVE.value
            and bool(record.token_hash) and not record.revoked_at)


def _can_move(record: EndpointRecord) -> bool:
    return bool(
        record.status == EndpointStatus.ACTIVE.value
        and record.revoked_at is None
        and record.token_hash
        and len(record.targets) == 1
        and _platform_from_targets(record.targets) == record.owner_platform_id
    )


def _pending_expired(expires_at: str | None, now: datetime) -> bool:
    try:
        expires = datetime.fromisoformat(expires_at or "")
    except (TypeError, ValueError):
        return True
    return expires.tzinfo is None or now > expires


def visible_to_owner(record: EndpointRecord) -> bool:
    """An expired creation is hidden before cleanup; a move never hides the live route."""
    return record.status in VISIBLE_STATUSES and not (
        record.status == EndpointStatus.PENDING_VERIFICATION.value
        and _pending_expired(record.pending_expires_at, datetime.now(timezone.utc))
    )


def _matches_pending(record: EndpointRecord, phase: str) -> bool:
    if phase == AWAITING_MOVE_ADMIN:
        return _can_move(record) and record.pending_code is None
    return record.status == EndpointStatus.PENDING_VERIFICATION.value


T = TypeVar("T")


def _snapshot_version(records: dict[str, EndpointRecord]) -> int:
    # 旧版初始化时即会重写快照、丢弃不认识的字段。待验证和终态记录也须保护。
    if any(record.github_adapter == "aiocqhttp" for record in records.values()):
        return GITHUB_ADAPTER_VERSION
    if any(record.paused or record.policy for record in records.values()):
        return OPTIONAL_SETTINGS_VERSION
    if any(record.provider == "github" for record in records.values()):
        return GITHUB_REGISTRY_VERSION
    return REGISTRY_VERSION


class EndpointRegistry:
    """带 durable transaction、v1 安全迁移和 quarantine 的 Registry。"""

    def __init__(self, data_dir: str | Path) -> None:
        self._data_dir = Path(data_dir)
        self._registry_path = self._data_dir / REGISTRY_FILENAME
        self._backup_path = self._data_dir / f"{REGISTRY_FILENAME}.v1.bak"
        self._server_secret = load_server_secret(self._data_dir)
        self._lock = threading.RLock()
        self._history_dir = self._data_dir / "delivery_history"
        self._records: dict[str, EndpointRecord] = {}
        self._quarantine: dict[str, EndpointRecord] = {}
        self._pending: dict[str, dict[str, Any]] = {}
        self._load()
        self.deliveries = load_history(self._history_dir, self._records.values())

    @property
    def server_secret(self) -> str:
        return self._server_secret

    def _load(self) -> None:
        with self._lock:
            if not self._registry_path.exists():
                return
            try:
                original = self._registry_path.read_bytes()
                raw = _json_no_duplicates(original)
                if not isinstance(raw, dict):
                    raise RegistryLoadError("Registry 顶层必须是 JSON object")
                if "version" not in raw:
                    records, quarantine, pending = self._migrate_v1(raw)
                    self._validate_snapshot(records, quarantine, pending)
                    payload = self._serialize(records, quarantine, pending)
                    self._write_backup(original)
                    self._atomic_write_bytes(payload, rollback_bytes=original)
                else:
                    records, quarantine, pending = self._parse_snapshot(raw)
                    # 旧版申请（含已批准待领取）及中断的私聊发送都没有交付哈希。
                    before = len(pending)
                    for key, info in list(pending.items()):
                        if info["phase"] == AWAITING_MOVE_ADMIN:
                            continue
                        record = records[_record_key(
                            info["owner_platform_id"], info["owner_user_id"], info["endpoint_name"]
                        )]
                        if not record.token_hash or info["phase"] == GROUP_VERIFIED_WAITING_OWNER:
                            self._expire_pending_candidate(record, key, pending)
                    if len(pending) != before:
                        self._atomic_write_bytes(
                            self._serialize(records, quarantine, pending),
                            parent_fsync_required=False,
                        )
            except RegistryLoadError:
                raise
            except RegistryPersistenceError as exc:
                raise RegistryLoadError(f"Registry 迁移持久化失败: {exc}") from exc
            except (OSError, TypeError, ValueError, KeyError) as exc:
                raise RegistryLoadError(f"Registry 加载失败: {exc}") from exc
            self._records = records
            self._quarantine = quarantine
            self._pending = pending
            logger.info(
                "[WebhookNotifier] 已加载 "
                f"{len(records)} 个 managed endpoint，{len(quarantine)} 个 quarantine"
            )

    def _migrate_v1(
        self, raw: dict[str, Any]
    ) -> tuple[dict[str, EndpointRecord], dict[str, EndpointRecord], dict[str, Any]]:
        if set(raw) != {"records", "pending"}:
            raise RegistryLoadError("v1 顶层字段非法")
        records_raw = raw.get("records", {})
        pending_raw = raw.get("pending", {})
        if not isinstance(records_raw, dict) or not isinstance(pending_raw, dict):
            raise RegistryLoadError("v1 records/pending 必须是 object")
        records: dict[str, EndpointRecord] = {}
        quarantine: dict[str, EndpointRecord] = {}
        for legacy_key, data in records_raw.items():
            if not isinstance(legacy_key, str) or not legacy_key:
                raise RegistryLoadError("v1 record key 非法")
            record = self._parse_record(data, legacy_key=legacy_key)
            platform_id = _platform_from_targets(record.targets)
            if record.status == EndpointStatus.PENDING_VERIFICATION.value:
                record.status = EndpointStatus.EXPIRED.value
            record.pending_request_id = None
            record.pending_code = None
            record.pending_expires_at = None
            record.legacy_record_key = legacy_key
            if platform_id:
                record.owner_platform_id = platform_id
                record.management_state = MANAGED
                key = _record_key(platform_id, record.owner_user_id, record.name)
                if key in records:
                    raise RegistryLoadError("v1 迁移产生重复 managed key")
                records[key] = record
            else:
                record.owner_platform_id = ""
                record.management_state = QUARANTINED_LEGACY
                quarantine[legacy_key] = record
        return records, quarantine, {}

    def _parse_snapshot(
        self, raw: dict[str, Any]
    ) -> tuple[dict[str, EndpointRecord], dict[str, EndpointRecord], dict[str, Any]]:
        if raw.get("version") not in (
            REGISTRY_VERSION, GITHUB_REGISTRY_VERSION, OPTIONAL_SETTINGS_VERSION, GITHUB_ADAPTER_VERSION,
        ):
            raise RegistryLoadError(f"不支持的 Registry version: {raw.get('version')!r}")
        if set(raw) != {"version", "records", "quarantine", "pending"}:
            raise RegistryLoadError("Registry 顶层字段非法")
        records_raw = raw.get("records")
        quarantine_raw = raw.get("quarantine")
        pending_raw = raw.get("pending")
        if not all(
            isinstance(value, dict)
            for value in (records_raw, quarantine_raw, pending_raw)
        ):
            raise RegistryLoadError("Registry records/quarantine/pending 必须是 object")
        records: dict[str, EndpointRecord] = {}
        quarantine: dict[str, EndpointRecord] = {}
        for key, data in records_raw.items():
            platform_id, owner_id, name = _decode_key(key, 3, "record")
            record = self._parse_record(data, explicit_adapter=raw["version"] == GITHUB_ADAPTER_VERSION)
            if (
                record.owner_platform_id != platform_id
                or record.owner_user_id != owner_id
                or record.name != name
                or record.management_state != MANAGED
            ):
                raise RegistryLoadError("managed key 与 record 字段不一致")
            records[key] = record
        if raw["version"] != _snapshot_version(records):
            raise RegistryLoadError("Registry version 与 Endpoint 设置不匹配")
        for key, data in quarantine_raw.items():
            if not isinstance(key, str) or not key:
                raise RegistryLoadError("非法 quarantine key")
            record = self._parse_record(data)
            if record.management_state != QUARANTINED_LEGACY:
                raise RegistryLoadError("quarantine management_state 非法")
            quarantine[key] = record
        pending: dict[str, dict[str, Any]] = {}
        for key, info in pending_raw.items():
            platform_id, request_id = _decode_key(key, 2, "pending")
            if not isinstance(info, dict):
                raise RegistryLoadError("pending value 必须是 object")
            if (
                info.get("owner_platform_id") != platform_id
                or info.get("request_id") != request_id
            ):
                raise RegistryLoadError("pending key 与字段不一致")
            pending[key] = deepcopy(info)
        self._validate_snapshot(
            records, quarantine, pending, upgrading=raw["version"] < GITHUB_ADAPTER_VERSION,
        )
        return records, quarantine, pending

    def _parse_record(
        self, data: Any, legacy_key: str | None = None, *, explicit_adapter: bool = False,
    ) -> EndpointRecord:
        if not isinstance(data, dict):
            raise RegistryLoadError("record 必须是 object")
        targets_raw = data.get("targets", [])
        if not isinstance(targets_raw, list):
            raise RegistryLoadError("record targets 必须是 array")
        targets: list[TargetAlias] = []
        for target in targets_raw:
            if not isinstance(target, dict):
                raise RegistryLoadError("target 格式非法")
            targets.append(TargetAlias(name=target["name"], umo=target["umo"]))
        if data.get("provider") == "github" and "ignore_senders" not in data:
            raise RegistryLoadError("GitHub endpoint 缺少过滤名单")
        if ("github_adapter" in data) != (explicit_adapter and data.get("provider") == "github"):
            raise RegistryLoadError("GitHub 适配器字段与 Registry 版本或 Provider 不匹配")
        if "provider" not in data:
            logger.warning(
                f"[WebhookNotifier] 旧 Endpoint 记录缺少 provider，按默认 {DEFAULT_PROVIDER} 读取；"
                "请核对调用方的 Webhook 协议。"
            )
        return EndpointRecord(
            name=data.get("name"),
            path=data.get("path"),
            provider=data.get("provider", DEFAULT_PROVIDER),
            token_hash=data.get("token_hash", ""),
            token_hash_algorithm=data.get("token_hash_algorithm", TOKEN_HASH_ALGORITHM),
            owner_user_id=data.get("owner_user_id"),
            targets=targets,
            status=data.get("status", EndpointStatus.REVOKED.value),
            created_at=data.get("created_at", ""),
            revoked_at=data.get("revoked_at"),
            pending_request_id=data.get("pending_request_id"),
            pending_code=data.get("pending_code"),
            pending_expires_at=data.get("pending_expires_at"),
            description=data.get("description"),
            owner_platform_id=data.get("owner_platform_id", ""),
            management_state=data.get("management_state", MANAGED),
            legacy_record_key=data.get("legacy_record_key", legacy_key),
            # 旧记录没有 theme，按浅色读取，无需迁移。
            theme=data.get("theme", DEFAULT_CARD_THEME),
            github_instance=data.get("github_instance", ""),
            github_adapter=data.get("github_adapter", "qq_official"),
            ignore_senders=data.get("ignore_senders", []),
            ignore_sender_logins=data.get("ignore_sender_logins", {}),
            paused=data.get("paused", False),
            policy=data.get("policy", {}),
        )

    def _validate_snapshot(
        self,
        records: dict[str, EndpointRecord],
        quarantine: dict[str, EndpointRecord],
        pending: dict[str, dict[str, Any]],
        *,
        upgrading: bool = False,
    ) -> None:
        paths: set[str] = set()
        for key, record in records.items():
            self._validate_record(key, record, MANAGED)
            if record.path in paths:
                raise RegistryLoadError(f"重复 endpoint path: {record.path}")
            paths.add(record.path)
        for key, record in quarantine.items():
            self._validate_record(key, record, QUARANTINED_LEGACY)
            if record.status == EndpointStatus.PENDING_VERIFICATION.value:
                raise RegistryLoadError(
                    "quarantine record 不得处于 pending_verification"
                )
            if record.path in paths:
                raise RegistryLoadError(f"managed/quarantine path 冲突: {record.path}")
            paths.add(record.path)
        pending_records: set[str] = set()
        for key, info in pending.items():
            platform_id, request_id = _decode_key(key, 2, "pending")
            if (
                set(info)
                != {
                    "owner_platform_id",
                    "endpoint_name",
                    "request_id",
                    "code_hash",
                    "owner_user_id",
                    "group_binding_mode",
                    "phase",
                    "target_group_id",
                    "verified_group_id",
                    "expires_at",
                }
                or info.get("owner_platform_id") != platform_id
                or info.get("request_id") != request_id
            ):
                raise RegistryLoadError("pending 不变量失败")
            required_pending_strings = (
                "owner_platform_id",
                "endpoint_name",
                "request_id",
                "owner_user_id",
                "group_binding_mode",
                "phase",
                "expires_at",
            )
            if not all(
                isinstance(info.get(field), str) and info[field]
                for field in required_pending_strings
            ):
                raise RegistryLoadError("pending 字段必须是非空字符串")
            binding_mode = info["group_binding_mode"]
            phase = info["phase"]
            code_hash = info["code_hash"]
            target_group_id = info["target_group_id"]
            verified_group_id = info["verified_group_id"]
            if binding_mode not in GROUP_BINDING_MODES:
                raise RegistryLoadError("pending group_binding_mode 非法")
            if phase not in PENDING_PHASES:
                raise RegistryLoadError("pending phase 非法")
            if not isinstance(code_hash, str):
                raise RegistryLoadError("pending code_hash 必须是字符串")
            if binding_mode == PREBOUND_GROUP:
                if not isinstance(target_group_id, str) or not target_group_id:
                    raise RegistryLoadError("prebound_group 必须包含 target_group_id")
                if (
                    phase not in ADMIN_CHALLENGES
                    or verified_group_id is not None
                    or not code_hash
                ):
                    raise RegistryLoadError("prebound_group phase 组合非法")
            elif target_group_id is not None:
                raise RegistryLoadError("bind_current_group 不得预设 target_group_id")
            elif phase in ADMIN_CHALLENGES:
                if verified_group_id is not None or not code_hash:
                    raise RegistryLoadError("awaiting_group_admin 组合非法")
            elif (
                not isinstance(verified_group_id, str)
                or not verified_group_id
                or code_hash != ""
            ):
                raise RegistryLoadError("group_verified_waiting_owner 组合非法")
            record_key = _record_key(
                platform_id, info["owner_user_id"], info["endpoint_name"]
            )
            record = records.get(record_key)
            if (
                record is None
                or not _matches_pending(record, phase)
                or record.pending_request_id != request_id
                or record.owner_platform_id != platform_id
                or record.owner_user_id != info["owner_user_id"]
                or record.name != info["endpoint_name"]
                or record.pending_expires_at != info["expires_at"]
            ):
                raise RegistryLoadError("pending 未绑定对应 record")
            # Before v5 the Registry API allowed undelivered prebound GitHub
            # requests. They expire immediately on load, never acquire a route.
            expires_on_upgrade = upgrading and phase == AWAITING_GROUP_ADMIN and not record.token_hash
            if record.provider == "github" and not expires_on_upgrade:
                onebot = record.github_adapter == "aiocqhttp"
                if onebot != (binding_mode == PREBOUND_GROUP) or (
                    onebot and not re.fullmatch(r"[1-9][0-9]*", target_group_id)
                ):
                    raise RegistryLoadError("GitHub 群验证方式或群号与适配器不匹配")
            pending_records.add(record_key)
        for key, record in records.items():
            if key in pending_records:
                continue
            if record.status == EndpointStatus.PENDING_VERIFICATION.value:
                raise RegistryLoadError("pending record 双向绑定失败")
            if any(
                value is not None
                for value in (
                    record.pending_request_id,
                    record.pending_code,
                    record.pending_expires_at,
                )
            ):
                raise RegistryLoadError("非 pending record 含 pending 字段")

    @staticmethod
    def _validate_record(
        key: str, record: EndpointRecord, expected_management_state: str
    ) -> None:
        required_strings = {
            "owner_user_id": record.owner_user_id,
            "name": record.name,
            "path": record.path,
            "provider": record.provider,
            "token_hash_algorithm": record.token_hash_algorithm,
            "created_at": record.created_at,
        }
        for field, value in required_strings.items():
            if not isinstance(value, str) or not value:
                raise RegistryLoadError(f"record {field} 必须是非空字符串")
        if not isinstance(record.token_hash, str):
            raise RegistryLoadError("record token_hash 必须是字符串")
        if record.token_hash_algorithm != TOKEN_HASH_ALGORITHM:
            raise RegistryLoadError("record token_hash_algorithm 非法")
        if not isinstance(record.owner_platform_id, str):
            raise RegistryLoadError("record owner_platform_id 必须是字符串")
        if not isinstance(record.management_state, str):
            raise RegistryLoadError("record management_state 必须是字符串")
        if record.management_state != expected_management_state:
            raise RegistryLoadError("record management_state 与分区不一致")
        if not isinstance(record.status, str) or record.status not in {
            status.value for status in EndpointStatus
        }:
            raise RegistryLoadError(f"非法 endpoint status: {record.status}")
        if not isinstance(record.paused, bool) or (
            record.paused and (
                expected_management_state != MANAGED or record.status != EndpointStatus.ACTIVE.value
                or record.revoked_at is not None or not record.token_hash
            )
        ):
            raise RegistryLoadError("record paused 非法")
        if record.path.startswith("/"):
            raise RegistryLoadError("endpoint path 含不受支持的前导斜杠")
        if not isinstance(record.targets, list):
            raise RegistryLoadError("record targets 必须是 array")
        for target in record.targets:
            if not isinstance(target, TargetAlias) or not all(
                isinstance(value, str) and value for value in (target.name, target.umo)
            ):
                raise RegistryLoadError("target name/umo 必须是非空字符串")
        if record.legacy_record_key is not None and (
            not isinstance(record.legacy_record_key, str)
            or not record.legacy_record_key
        ):
            raise RegistryLoadError("record legacy_record_key 非法")
        labels = record.ignore_sender_logins
        if not isinstance(labels, dict):
            raise RegistryLoadError("GitHub 忽略名单的用户名映射非法")
        if record.provider == "github":
            if (
                expected_management_state != MANAGED
                or record.github_adapter not in ("qq_official", "aiocqhttp")
                or not isinstance(record.github_instance, str)
                or not record.github_instance
                or not isinstance(record.ignore_senders, list)
                or not all(isinstance(login, str) and login for login in record.ignore_senders)
                or (labels and not labels.keys() <= set(record.ignore_senders))
                or not all(is_id_rule(rule) and is_login(login) for rule, login in labels.items())
                or (record.targets and _platform_from_targets(record.targets) != record.owner_platform_id)
            ):
                raise RegistryLoadError("GitHub endpoint 实例、过滤名单或目标 scope 非法")
            if record.github_adapter == "aiocqhttp" and any(
                _onebot_target(record.owner_platform_id, target.umo) != target.umo
                for target in record.targets
            ):
                raise RegistryLoadError("OneBot GitHub 目标必须使用数字群号或私聊 QQ 号")
        elif record.github_adapter != "qq_official" or record.github_instance or record.ignore_senders or labels:
            raise RegistryLoadError("只有 GitHub endpoint 可以设置 GitHub 专属字段")
        try:
            validate_omp_policy(record.policy)
        except ValueError as exc:
            raise RegistryLoadError(str(exc)) from exc
        if record.policy and not supports_omp_policy(record):
            raise RegistryLoadError("只有已激活的受管 OMP 入口可以设置通知策略。")
        if record.theme not in CARD_THEMES:
            raise RegistryLoadError("record theme 非法")
        if not record.supports_theme and record.theme != DEFAULT_CARD_THEME:
            raise RegistryLoadError("只有 OMP 和 OneBot GitHub 入口可以设置非默认卡片主题")

        if expected_management_state == MANAGED:
            scope = (record.owner_platform_id, record.owner_user_id, record.name)
            if not all(isinstance(value, str) and value for value in scope):
                raise RegistryLoadError("managed record scope 不能为空")
            if key != _record_key(*scope):
                raise RegistryLoadError("managed record key 与 scope 不一致")
        elif (
            not isinstance(key, str)
            or not key
            or record.owner_platform_id != ""
            or record.legacy_record_key != key
        ):
            raise RegistryLoadError("quarantine record 不变量失败")

    def _serialize(
        self,
        records: dict[str, EndpointRecord],
        quarantine: dict[str, EndpointRecord],
        pending: dict[str, dict[str, Any]],
    ) -> bytes:
        version = _snapshot_version(records)

        def record_dict(record: EndpointRecord) -> dict[str, Any]:
            data = asdict(record)
            if not record.paused:
                del data["paused"]
            if not record.policy:
                del data["policy"]
            if not record.ignore_sender_logins:
                del data["ignore_sender_logins"]
            if version != GITHUB_ADAPTER_VERSION or record.provider != "github":
                del data["github_adapter"]
            if record.provider != "github":
                del data["github_instance"], data["ignore_senders"]
            return data

        raw = {
            "version": version,
            "records": {key: record_dict(value) for key, value in records.items()},
            "quarantine": {
                key: record_dict(value) for key, value in quarantine.items()
            },
            "pending": deepcopy(pending),
        }
        return (json.dumps(raw, ensure_ascii=False, indent=2) + "\n").encode()

    def _write_backup(self, original: bytes) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        if self._backup_path.exists():
            try:
                if self._backup_path.read_bytes() == original:
                    return
            except OSError as exc:
                raise RegistryLoadError(f"读取迁移备份失败: {exc}") from exc
            raise RegistryLoadError("迁移备份已存在且内容不匹配")
        tmp_path: str | None = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                dir=self._data_dir, prefix=f".{REGISTRY_FILENAME}.v1.bak."
            )
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(original)
                handle.flush()
                os.fsync(handle.fileno())
            if self._backup_path.exists():
                raise RegistryLoadError("迁移备份已存在，拒绝覆盖")
            os.replace(tmp_path, self._backup_path)
            tmp_path = None
            self._fsync_parent_required("迁移备份")
        except (OSError, RegistryPersistenceError) as exc:
            try:
                self._backup_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RegistryLoadError(f"写入迁移备份失败: {exc}") from exc
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _atomic_write_bytes(
        self,
        payload: bytes,
        rollback_bytes: bytes | None = None,
        *,
        parent_fsync_required: bool = True,
    ) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        tmp_path: str | None = None
        replaced = False
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self._data_dir,
                prefix=f".{REGISTRY_FILENAME}.",
                delete=False,
            ) as handle:
                tmp_path = handle.name
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._registry_path)
            replaced = True
            tmp_path = None
            if parent_fsync_required:
                self._fsync_parent_required("Registry")
            else:
                self._fsync_parent_best_effort("Registry")
        except OSError as exc:
            raise RegistryPersistenceError(f"Registry 持久化失败: {exc}") from exc
        except RegistryPersistenceError:
            if replaced and rollback_bytes is not None:
                self._restore_registry_bytes(rollback_bytes)
            raise
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _restore_registry_bytes(self, payload: bytes) -> None:
        """迁移 replace 后 parent fsync 失败时，尽力恢复原始 v1 文件。"""
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self._data_dir,
                prefix=f".{REGISTRY_FILENAME}.rollback.",
                delete=False,
            ) as handle:
                tmp_path = handle.name
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._registry_path)
            tmp_path = None
            self._fsync_parent_required("Registry rollback")
        except (OSError, RegistryPersistenceError) as exc:
            raise RegistryPersistenceError(f"Registry 迁移回滚失败: {exc}") from exc
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _fsync_parent_required(self, label: str) -> None:
        try:
            fd = os.open(self._data_dir, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            raise RegistryPersistenceError(f"{label} parent fsync 失败: {exc}") from exc

    def _fsync_parent_best_effort(self, label: str) -> None:
        # Windows 的 os.open 无法打开目录；文件 fsync 和 replace 仍会执行。
        if sys.platform == "win32":
            return
        try:
            self._fsync_parent_required(label)
        except RegistryPersistenceError as exc:
            logger.warning(f"[WebhookNotifier] {exc}；replace 已成功，继续发布内存快照")

    def _transaction(
        self,
        mutate: Callable[
            [
                dict[str, EndpointRecord],
                dict[str, EndpointRecord],
                dict[str, dict[str, Any]],
            ],
            T,
        ],
    ) -> T:
        with self._lock:
            records = deepcopy(self._records)
            quarantine = deepcopy(self._quarantine)
            pending = deepcopy(self._pending)
            result = mutate(records, quarantine, pending)
            self._validate_snapshot(records, quarantine, pending)
            self._atomic_write_bytes(
                self._serialize(records, quarantine, pending),
                parent_fsync_required=False,
            )
            self._records = records
            self._quarantine = quarantine
            self._pending = pending
            return deepcopy(result)

    def _issue_credential(self, record: EndpointRecord) -> str:
        token = generate_token()
        record.token_hash = hash_token(self._server_secret, token)
        if record.provider == "github":
            return github_secret(self._server_secret, record.github_instance, record.token_hash)
        return token

    def create_private_endpoint(
        self,
        owner_platform_id: str,
        owner_user_id: str,
        name: str,
        target_umo: str,
        description: str | None = None,
        provider: str = DEFAULT_PROVIDER,
        theme: str = DEFAULT_CARD_THEME,
        ignore_senders: tuple[str, ...] = (),
        ignore_sender_logins: dict[str, str] | None = None,
        github_adapter: str = "qq_official",
    ) -> tuple[EndpointRecord, str]:
        def mutate(records, quarantine, pending):
            key = _record_key(owner_platform_id, owner_user_id, name)
            if key in records:
                raise RegistryConflictError(
                    "owner/platform/name 对应的 endpoint 已存在"
                )
            record = EndpointRecord(
                name=name,
                path=_new_endpoint_path(records, quarantine),
                provider=provider,
                token_hash="",
                github_instance=generate_request_id() if provider == "github" else "",
                github_adapter=github_adapter,
                ignore_senders=list(ignore_senders),
                ignore_sender_logins=ignore_sender_logins.copy() if ignore_sender_logins else {},
                token_hash_algorithm=TOKEN_HASH_ALGORITHM,
                owner_user_id=owner_user_id,
                targets=[TargetAlias(name="default", umo=target_umo)],
                status=EndpointStatus.ACTIVE.value,
                created_at=datetime.now(timezone.utc).isoformat(),
                description=description or f"私聊 endpoint for {owner_user_id}",
                owner_platform_id=owner_platform_id,
                theme=theme,
            )
            records[key] = record
            return record, self._issue_credential(record)

        return self._transaction(mutate)

    def create_group_pending(
        self,
        owner_platform_id: str,
        owner_user_id: str,
        name: str,
        group_binding_mode: str,
        target_group_id: str | None,
        description: str | None = None,
        provider: str = DEFAULT_PROVIDER,
        theme: str = DEFAULT_CARD_THEME,
        ignore_senders: tuple[str, ...] = (),
        ignore_sender_logins: dict[str, str] | None = None,
        github_adapter: str = "qq_official",
    ) -> tuple[EndpointRecord, str, str, str]:
        def mutate(records, quarantine, pending):
            key = _record_key(owner_platform_id, owner_user_id, name)
            if key in records:
                raise RegistryConflictError(
                    "owner/platform/name 对应的 endpoint 已存在"
                )
            record = EndpointRecord(
                name=name,
                path=_new_endpoint_path(records, quarantine),
                provider=provider,
                token_hash="",
                token_hash_algorithm=TOKEN_HASH_ALGORITHM,
                owner_user_id=owner_user_id,
                targets=[],
                status=EndpointStatus.PENDING_VERIFICATION.value,
                created_at=datetime.now(timezone.utc).isoformat(),
                description=description or f"群聊 endpoint for {owner_user_id}",
                github_instance=generate_request_id() if provider == "github" else "",
                github_adapter=github_adapter,
                ignore_senders=list(ignore_senders),
                ignore_sender_logins=ignore_sender_logins.copy() if ignore_sender_logins else {},
                owner_platform_id=owner_platform_id,
                theme=theme,
            )
            records[key] = record
            request_id, code = self._start_verification(
                record, pending, group_binding_mode, target_group_id, AWAITING_GROUP_ADMIN
            )
            return record, request_id, code

        # 只在返回给命令层的副本上签发。私聊发送成功前，磁盘和内存都不能验证。
        draft, request_id, code = self._transaction(mutate)
        credential = self._issue_credential(draft)
        return draft, request_id, code, credential

    def record_group_delivery(self, draft: EndpointRecord) -> bool:
        """按原申请提交凭据哈希，不延长有效期，也不覆盖同名重建的记录。"""
        def mutate(records, quarantine, pending):
            info = pending.get(_pending_key(draft.owner_platform_id, draft.pending_request_id))
            if (
                not info or info["phase"] != AWAITING_GROUP_ADMIN
                or info["owner_user_id"] != draft.owner_user_id
            ):
                return False
            record = records[_record_key(
                draft.owner_platform_id, draft.owner_user_id, info["endpoint_name"]
            )]
            if record.path != draft.path or record.token_hash:
                return False
            record.token_hash = draft.token_hash
            return True

        return self._transaction(mutate)

    def _start_verification(
        self,
        record: EndpointRecord,
        pending: dict[str, dict[str, Any]],
        binding_mode: str,
        group_id: str | None,
        phase: str,
    ) -> tuple[str, str]:
        request_id = generate_request_id()
        # 同一份 Registry 内不发放重复短码，避免在另一 Bot 上误批同码申请。
        for _ in range(8):
            code = generate_verification_code()
            if not any(self._code_matches(info, code) for info in pending.values()):
                break
        else:
            raise RegistryConflictError("无法分配唯一短码，请重新申请。")
        record.pending_request_id = request_id
        record.pending_expires_at = datetime.fromtimestamp(
            time.time() + PENDING_EXPIRY_SECONDS, tz=timezone.utc
        ).isoformat()
        pending[_pending_key(record.owner_platform_id, request_id)] = {
            "owner_platform_id": record.owner_platform_id,
            "endpoint_name": record.name,
            "request_id": request_id,
            "code_hash": hash_token(
                self._server_secret, f"pending:{request_id}:{code}"
            ),
            "owner_user_id": record.owner_user_id,
            "group_binding_mode": binding_mode,
            "phase": phase,
            "target_group_id": group_id,
            "verified_group_id": None,
            "expires_at": record.pending_expires_at,
        }
        return request_id, code

    def rename_endpoint(
        self, owner_platform_id: str, owner_user_id: str, name: str, new_name: str, *,
        adapter: str | None = None,
    ) -> None:
        """同步更换管理键和待验证申请的名称，不触碰投递身份。"""
        if any(value != normalize_endpoint_name(value) for value in (name, new_name)):
            raise RegistryConflictError(
                "名称只能用英文字母、数字、点、下划线和短横线，首尾须为字母或数字。"
            )

        def mutate(records, quarantine, pending):
            key = _record_key(owner_platform_id, owner_user_id, name)
            record = _scoped_record(records, key, adapter)
            if record is None:
                raise RegistryConflictError("Endpoint 不存在。")
            if record.status not in VISIBLE_STATUSES:
                raise RegistryConflictError("已撤销或已过期的 Endpoint 不能改名。")
            # 创建申请到期后可能尚未清理；迁移申请到期不影响原 Endpoint。
            if (
                record.status == EndpointStatus.PENDING_VERIFICATION.value
                and _pending_expired(record.pending_expires_at, datetime.now(timezone.utc))
            ):
                raise PendingCreationExpired("群验证申请已过期，不能改名。")
            new_key = _record_key(owner_platform_id, owner_user_id, new_name)
            if new_key in records:
                raise RegistryConflictError("该名称已被占用。")

            del records[key]
            record.name = new_name
            records[new_key] = record
            if record.pending_request_id:
                request = _pending_key(owner_platform_id, record.pending_request_id)
                pending[request]["endpoint_name"] = new_name

        self._transaction(mutate)

    def _detach_deliveries(self, path: str) -> None:
        slot = self.deliveries.pop(path, None)
        if slot is not None:
            slot.detach()

    @contextmanager
    def _moving_target(self):
        """Detach the old route's receipts only after the durable transaction succeeds."""
        changed_path = None

        def retarget(record: EndpointRecord, umo: str) -> None:
            nonlocal changed_path
            if record.targets[0].umo != umo:
                record.targets[0].umo = umo
                changed_path = record.path

        with self._lock:
            yield retarget
            if changed_path is not None:
                self._detach_deliveries(changed_path)

    def move_endpoint(
        self,
        owner_platform_id: str,
        owner_user_id: str,
        name: str,
        adapter_kind: str,
        group: str | None,
    ) -> tuple[str, str] | None:
        """只换目标。群申请返回一次性挑战；迁回本人私聊立即生效。"""
        if adapter_kind == "aiocqhttp":
            if group is not None and not group.isdigit():
                raise RegistryConflictError("OneBot 请指定数字群号。")
            mode = PREBOUND_GROUP
        elif adapter_kind == "qq_official":
            if group is not None and group != "current":
                raise RegistryConflictError("QQ 官方 Bot 请使用 group current。")
            mode = BIND_CURRENT_GROUP
        else:
            raise RegistryConflictError("当前平台不支持迁移。")

        def mutate(records, quarantine, pending):
            record = records.get(_record_key(owner_platform_id, owner_user_id, name))
            if not record:
                raise RegistryConflictError("Endpoint 不存在。")
            if not _can_move(record):
                raise RegistryConflictError(
                    "只能迁移已激活且已领取凭据的单目标 Endpoint。"
                )
            if not record.matches_adapter(adapter_kind):
                raise RegistryConflictError("当前 Bot 的适配器与创建 GitHub 入口时不一致，无法迁移。")
            if record.provider == "github" and mode == PREBOUND_GROUP and group is not None:
                if not re.fullmatch(r"[1-9][0-9]*", group):
                    raise RegistryConflictError("OneBot 请指定数字群号。")

            # 同一 Endpoint 只保留最后一次申请，包括直接迁回私聊的决定。
            self._clear_pending(record, pending)
            if group is None:
                retarget(record, f"{owner_platform_id}:FriendMessage:{owner_user_id}")
                return None
            return self._start_verification(
                record,
                pending,
                mode,
                group if mode == PREBOUND_GROUP else None,
                AWAITING_MOVE_ADMIN,
            )

        with self._moving_target() as retarget:
            return self._transaction(mutate)

    def move_known_target(
        self, owner_platform_id: str, owner_user_id: str, name: str, target_umo: str, *,
        adapter: str = "qq_official",
    ) -> None:
        """An administrator has selected a known session; supersede any chat challenge."""
        def mutate(records, quarantine, pending):
            record = records.get(_record_key(owner_platform_id, owner_user_id, name))
            if not record or not _can_move(record):
                raise RegistryConflictError("只能迁移已激活且已领取凭据的单目标 Endpoint。")
            if not record.matches_adapter(adapter):
                raise RegistryConflictError("当前 Bot 的适配器与创建 GitHub 入口时不一致，无法迁移。")
            bot, kind, identifier = target_umo.split(":", 2)
            if bot != owner_platform_id or kind not in ("FriendMessage", "GroupMessage") or not identifier:
                raise RegistryConflictError("只能迁移到同一 Bot 下的私聊或群聊。")
            if record.targets[0].umo == target_umo:
                raise RegistryConflictError("请选择与当前目标不同的会话。")
            self._clear_pending(record, pending)
            retarget(record, target_umo)

        with self._moving_target() as retarget:
            self._transaction(mutate)

    def _code_matches(self, info: dict[str, Any], code: str) -> bool:
        supplied = hash_token(self._server_secret, f"pending:{info['request_id']}:{code}")
        return hmac.compare_digest(info["code_hash"], supplied)

    def request_for_code(self, platform_id: str, code: str) -> str | None:
        """只检索当前 Bot。保留独立请求 ID，角色查询后仍由原事务复核并消费。"""
        with self._lock:
            match = None
            for info in self._pending.values():
                if info["owner_platform_id"] != platform_id or not self._code_matches(info, code):
                    continue
                if match is not None:
                    return None
                match = info["request_id"]
            return match

    def get_pending_descriptor(
        self, owner_platform_id: str, request_id: str
    ) -> dict[str, Any] | None:
        with self._lock:
            return deepcopy(self._pending.get(_pending_key(owner_platform_id, request_id)))

    def verify_group_endpoint(
        self,
        owner_platform_id: str,
        request_id: str,
        code: str,
        stable_owner_user_id: str | None,
        group_id: str,
        verified_role: str,
    ) -> tuple[str, str, str | None]:
        def mutate(records, quarantine, pending):
            key = _pending_key(owner_platform_id, request_id)
            info = pending.get(key)
            if not info:
                return ("error", "验证请求不存在或已过期", None)
            record_key = _record_key(
                owner_platform_id,
                str(info.get("owner_user_id", "")),
                str(info.get("endpoint_name", "")),
            )
            record = records.get(record_key)
            phase = info["phase"]
            if (
                not record
                or record.owner_platform_id != owner_platform_id
                or record.owner_user_id != info.get("owner_user_id")
                or record.name != info.get("endpoint_name")
                or not _matches_pending(record, phase)
                or record.pending_request_id != request_id
                or record.pending_expires_at != info.get("expires_at")
            ):
                pending.pop(key, None)
                return ("error", "验证请求已失效", None)
            try:
                expires_at = datetime.fromisoformat(str(info.get("expires_at", "")))
                if expires_at.tzinfo is None:
                    raise ValueError
            except (TypeError, ValueError):
                self._expire_pending_candidate(record, key, pending)
                return ("error", "验证请求数据无效，请重新申请", None)
            if datetime.now(timezone.utc) > expires_at:
                self._expire_pending_candidate(record, key, pending)
                return ("error", "验证请求已过期", None)
            if not record.token_hash:
                return ("error", "私聊凭据尚未交付，暂不能验证", None)
            if not self._code_matches(info, code):
                return ("error", "验证码不匹配", None)
            if verified_role not in {"owner", "admin"}:
                return ("error", "权限不足：群聊 token 验证需要群主或群管理员", None)
            if not isinstance(group_id, str) or not group_id:
                return ("error", "验证失败：无法确定当前群", None)
            binding_mode = info.get("group_binding_mode")
            if binding_mode == PREBOUND_GROUP:
                if info.get("owner_user_id") != stable_owner_user_id:
                    return ("error", "验证失败：执行者不是申请者", None)
                if info.get("target_group_id") != group_id:
                    return ("error", "验证失败：当前群不是申请目标群", None)
            if (
                binding_mode == BIND_CURRENT_GROUP
                and info.get("target_group_id") is not None
            ):
                return ("error", "验证请求数据无效，请重新申请", None)
            if binding_mode not in GROUP_BINDING_MODES:
                return ("error", "验证请求数据无效，请重新申请", None)
            if binding_mode == BIND_CURRENT_GROUP and stable_owner_user_id is not None:
                return ("error", "验证平台与申请不一致", None)
            if phase == AWAITING_MOVE_ADMIN:
                retarget(record, f"{owner_platform_id}:GroupMessage:{group_id}")
                self._clear_pending(record, pending)
                if record.paused:
                    return ("moved", "迁移成功，入口仍暂停。恢复后新通知将发到本群。", None)
                return ("moved", "迁移成功，后续通知将发到本群。", None)
            record.status = EndpointStatus.ACTIVE.value
            record.targets = [
                TargetAlias(
                    name="default",
                    umo=f"{owner_platform_id}:GroupMessage:{group_id}",
                )
            ]
            self._clear_pending(record, pending)
            return ("ok", "验证成功", record.name)

        with self._moving_target() as retarget:
            return self._transaction(mutate)

    @staticmethod
    def _clear_pending(record: EndpointRecord, pending: dict[str, dict[str, Any]]) -> None:
        if record.pending_request_id:
            pending.pop(_pending_key(record.owner_platform_id, record.pending_request_id), None)
        record.pending_request_id = None
        record.pending_code = None
        record.pending_expires_at = None

    def _expire_pending_candidate(self, record, key, pending) -> None:
        if record:
            if record.status == EndpointStatus.PENDING_VERIFICATION.value:
                record.status = EndpointStatus.EXPIRED.value
            self._clear_pending(record, pending)
        else:
            pending.pop(key, None)

    def get_scoped(
        self, owner_platform_id: str, owner_user_id: str, name: str, *, adapter: str | None = None,
    ) -> EndpointRecord | None:
        with self._lock:
            key = _record_key(owner_platform_id, owner_user_id, name)
            return deepcopy(_scoped_record(self._records, key, adapter))

    def get_by_owner_name(
        self, owner_platform_id: str, owner_user_id: str, name: str
    ) -> EndpointRecord | None:
        return self.get_scoped(owner_platform_id, owner_user_id, name)

    def list_by_owner(
        self, owner_platform_id: str, owner_user_id: str
    ) -> list[EndpointRecord]:
        with self._lock:
            return deepcopy(
                [
                    record
                    for record in self._records.values()
                    if record.owner_platform_id == owner_platform_id
                    and record.owner_user_id == owner_user_id
                ]
            )

    def list_visible_by_owner(
        self, owner_platform_id: str, owner_user_id: str, *, adapter: str | None = None,
    ) -> list[EndpointRecord]:
        with self._lock:
            return [
                deepcopy(record) for record in self._records.values()
                if record.owner_platform_id == owner_platform_id and record.owner_user_id == owner_user_id
                and (adapter is None or record.matches_adapter(adapter)) and visible_to_owner(record)
            ]

    @staticmethod
    def _management_copy(record: EndpointRecord) -> EndpointRecord:
        current = deepcopy(record)
        if current.pending_request_id and _pending_expired(current.pending_expires_at, datetime.now(timezone.utc)):
            if current.status == EndpointStatus.PENDING_VERIFICATION.value:
                current.status = EndpointStatus.EXPIRED.value
            else:
                # An expired move no longer affects the active route. Leave disk cleanup to verification.
                current.pending_request_id = current.pending_expires_at = None
        return current

    @contextmanager
    def locked_managed(self, path: str):
        """Keep path selection and name-based mutation atomic. Never await in this scope."""
        with self._lock:
            record = next((r for r in self._records.values() if r.path == path), None)
            yield self._management_copy(record) if record else None

    def list_all_for_admin(self) -> list[EndpointRecord]:
        with self._lock:
            return sorted(
                (self._management_copy(record) for record in self._records.values()),
                key=lambda record: (
                    record.created_at,
                    record.owner_platform_id,
                    record.owner_user_id,
                    record.path,
                ),
            )

    def official_github_bots(self) -> set[str]:
        with self._lock:
            return {r.owner_platform_id for r in self._records.values()
                    if r.provider == "github" and r.github_adapter == "qq_official"}

    def has_github_target(self, umo: str, adapter: str) -> bool:
        with self._lock:
            return any(
                active_github(record) and record.github_adapter == adapter
                and any(target.umo == umo for target in record.targets)
                for record in self._records.values()
            )

    def count_active(self) -> int:
        with self._lock:
            return sum(
                record.status == EndpointStatus.ACTIVE.value
                for record in self._records.values()
            )

    def count_deliverable(self, *, include_paused: bool = False) -> int:
        with self._lock:
            return sum(
                record.status == EndpointStatus.ACTIVE.value
                and record.revoked_at is None
                and bool(record.token_hash)
                and (include_paused or not record.paused)
                for record in chain(self._records.values(), self._quarantine.values())
            )

    def count_active_omp_by_theme(self) -> dict[str, int]:
        """按卡片主题统计 active OMP endpoint，供全局状态展示，不含 owner 或名称。"""
        counts = dict.fromkeys(CARD_THEMES, 0)
        with self._lock:
            for record in self._records.values():
                if (
                    record.provider == "omp"
                    and record.status == EndpointStatus.ACTIVE.value
                ):
                    counts[record.theme] += 1
        return counts

    def set_paused(
        self, owner_platform_id: str, owner_user_id: str, name: str, *, paused: bool,
        adapter: str | None = None,
    ) -> str:
        """Change delivery only. Invalidate unfinished sends after the durable write."""
        key = _record_key(owner_platform_id, owner_user_id, name)

        def mutate(records, quarantine, pending):
            record = _scoped_record(records, key, adapter)
            if not record:
                raise RegistryConflictError("Endpoint 不存在。")
            if record.status != EndpointStatus.ACTIVE.value or record.revoked_at is not None or not record.token_hash:
                raise RegistryConflictError("只有已激活且已领取凭据的入口才能暂停或恢复。")
            if record.paused == paused:
                raise RegistryConflictError("入口已暂停。" if paused else "入口未暂停。")
            record.paused = paused
            return record.path

        with self._lock:
            path = self._transaction(mutate)
            if paused and (slot := self.deliveries.get(path)) is not None:
                slot.pause()
            return path

    def rotate_token(
        self, owner_platform_id: str, owner_user_id: str, name: str, *, cancel_move: bool = False,
        adapter: str | None = None,
    ) -> tuple[bool, str]:
        def mutate(records, quarantine, pending):
            record = _scoped_record(records, _record_key(owner_platform_id, owner_user_id, name), adapter)
            if not record:
                return (False, "endpoint 不存在")
            if record.status != EndpointStatus.ACTIVE.value:
                return (False, "只有 active 状态的 endpoint 可以轮换 token")
            if cancel_move:
                self._clear_pending(record, pending)
            return (True, self._issue_credential(record))

        return self._transaction(mutate)

    def github_ignore_target(
        self, owner_platform_id: str, owner_user_id: str, name: str, *, adapter: str | None = None,
    ) -> EndpointRecord:
        record = self.get_scoped(owner_platform_id, owner_user_id, name, adapter=adapter)
        if record is None:
            raise RegistryConflictError("Endpoint 不存在。")
        if record.provider != "github":
            raise RegistryConflictError("忽略名单只适用于 GitHub Endpoint。")
        if record.status != EndpointStatus.ACTIVE.value:
            raise RegistryConflictError("只能管理已激活的 GitHub Endpoint 的忽略名单。")
        return record

    def update_github_ignores(
        self,
        target: EndpointRecord,
        action: str,
        rules: tuple[str, ...],
        logins: dict[str, str],
    ) -> EndpointRecord:
        """查询期间不持锁。只合并到同一实例的最新名单，不能改到同名重建的 Endpoint。"""
        key = _record_key(target.owner_platform_id, target.owner_user_id, target.name)
        with self._lock:
            record = self._records.get(key)
            if (
                not record
                or record.github_instance != target.github_instance
                or record.github_adapter != target.github_adapter
                or record.status != EndpointStatus.ACTIVE.value
            ):
                raise RegistryConflictError("Endpoint 已变更，忽略名单未修改，请重新查看。")

            current = record.ignore_senders
            labels = record.ignore_sender_logins
            if action == "add":
                updated = list(dict.fromkeys(chain(current, rules)))
                updated_labels = labels | logins
            elif action == "remove":
                removed = removal_keys(rules, labels)
                updated = [rule for rule in current if rule not in removed]
                updated_labels = {k: v for k, v in labels.items() if k not in removed}
            elif action == "clear":
                updated = []
                updated_labels = {}
            else:
                raise RegistryConflictError("不支持的忽略名单操作。")
            if updated == current and updated_labels == labels:
                return deepcopy(record)

            def mutate(records, quarantine, pending):
                records[key].ignore_senders = updated
                records[key].ignore_sender_logins = updated_labels
                return records[key]

            return self._transaction(mutate)

    def set_endpoint_policy(
        self, owner_platform_id: str, owner_user_id: str, name: str, policy: dict[str, Any],
    ) -> None:
        """Replace explicit OMP preferences without freezing any inherited settings."""
        validate_omp_policy(policy)
        key = _record_key(owner_platform_id, owner_user_id, name)
        with self._lock:
            record = self._records.get(key)
            if not record or not supports_omp_policy(record):
                raise RegistryConflictError("该入口不支持修改 OMP 通知策略。")
            if record.policy == policy:
                return

            def mutate(records, quarantine, pending):
                records[key].policy = deepcopy(policy)

            self._transaction(mutate)

    def set_endpoint_theme(
        self, owner_platform_id: str, owner_user_id: str, name: str, theme: str, *,
        adapter: str | None = None,
    ) -> tuple[bool, str]:
        """切换当前 scope 中入口的卡片主题；拒绝时不写 Registry。"""
        if theme not in CARD_THEMES:
            return (False, f"不支持的主题：{theme}，可选 {' / '.join(CARD_THEMES)}")
        key = _record_key(owner_platform_id, owner_user_id, name)
        with self._lock:
            record = _scoped_record(self._records, key, adapter)
            if not record:
                return (False, "endpoint 不存在")
            if not record.supports_theme:
                return (False, "卡片主题只适用于 OMP 和 OneBot GitHub 入口")
            if record.status not in VISIBLE_STATUSES:
                return (False, "该 endpoint 已是终态，无法切换主题")
            if record.theme == theme:
                return (True, f"卡片主题已是 {theme}，无需修改")

            def mutate(records, quarantine, pending):
                records[key].theme = theme

            self._transaction(mutate)
        return (True, f"卡片主题已切换为 {theme}")

    def revoke_endpoint(
        self, owner_platform_id: str, owner_user_id: str, name: str, *, adapter: str | None = None,
    ) -> tuple[bool, str]:
        return self._revoke_managed(owner_platform_id, owner_user_id, name, adapter=adapter)

    def delete_endpoint(
        self, owner_platform_id: str, owner_user_id: str, name: str, *, adapter: str | None = None,
    ) -> tuple[str, str | None]:
        """原子删除所有者的 managed Endpoint 和关联的创建或迁移申请。"""
        key = _record_key(owner_platform_id, owner_user_id, name)

        def mutate(records, quarantine, pending):
            record = records.pop(key)
            self._clear_pending(record, pending)
            return ("deleted", record.status)

        with self._lock:
            record = _scoped_record(self._records, key, adapter)
            if not record:
                return ("not_found", None)
            path = record.path
            result = self._transaction(mutate)
            self._detach_deliveries(path)
            return result

    def revoke_endpoint_by_owner_name(
        self, owner_platform_id: str, owner_user_id: str, name: str
    ) -> tuple[bool, str]:
        return self._revoke_managed(owner_platform_id, owner_user_id, name, admin=True)

    def _revoke_managed(
        self, platform_id: str, owner_id: str, name: str, *, admin: bool = False, adapter: str | None = None,
    ) -> tuple[bool, str]:
        def mutate(records, quarantine, pending):
            key = _record_key(platform_id, owner_id, name)
            record = _scoped_record(records, key, adapter)
            if not record:
                return (
                    False,
                    "owner/name 对应的 endpoint 不存在" if admin else "endpoint 不存在",
                )
            if record.status == EndpointStatus.REVOKED.value:
                return (True, "endpoint 已撤销，无需重复操作")
            if record.status not in VISIBLE_STATUSES:
                return (False, "该 endpoint 已是终态，无法撤销")
            record.status = EndpointStatus.REVOKED.value
            record.paused = False
            record.revoked_at = datetime.now(timezone.utc).isoformat()
            record.policy.clear()
            self._clear_pending(record, pending)
            return (True, "endpoint 已撤销")

        return self._transaction(mutate)

    def revoke_endpoint_by_path(self, path: str) -> tuple[bool, str]:
        normalized = path.strip().lstrip("/")
        if not normalized:
            return (False, "endpoint path 不能为空")

        def mutate(records, quarantine, pending):
            matches = [
                ("records", key, record)
                for key, record in records.items()
                if record.path == normalized
            ]
            matches += [
                ("quarantine", key, record)
                for key, record in quarantine.items()
                if record.path == normalized
            ]
            if not matches:
                return (False, "endpoint path 不存在")
            if len(matches) != 1:
                return (False, "Registry 数据异常：该 path 存在重复记录，未执行撤销")
            section, key, record = matches[0]
            if record.status == EndpointStatus.REVOKED.value:
                return (True, "endpoint 已撤销，无需重复操作")
            if record.status not in VISIBLE_STATUSES:
                return (False, "该 endpoint 已是终态，无法撤销")

            selected = records[key] if section == "records" else quarantine[key]
            selected.status = EndpointStatus.REVOKED.value
            selected.paused = False
            selected.revoked_at = datetime.now(timezone.utc).isoformat()
            selected.policy.clear()
            self._clear_pending(selected, pending)
            return (True, "endpoint 已撤销")

        return self._transaction(mutate)

    def expire_stale_pending(self) -> int:
        now = datetime.now(timezone.utc)

        def mutate(records, quarantine, pending):
            stale = [
                key for key, info in pending.items()
                if _pending_expired(info.get("expires_at"), now)
            ]
            if not stale:
                return 0
            for key in stale:
                info = pending.get(key, {})
                record = records.get(
                    _record_key(
                        str(info.get("owner_platform_id", "")),
                        str(info.get("owner_user_id", "")),
                        str(info.get("endpoint_name", "")),
                    )
                )
                self._expire_pending_candidate(record, key, pending)
            return len(stale)

        return self._transaction(mutate)

    def is_endpoint_active(
        self, owner_platform_id: str, owner_user_id: str, name: str
    ) -> bool:
        record = self.get_scoped(owner_platform_id, owner_user_id, name)
        return bool(
            record
            and record.status == EndpointStatus.ACTIVE.value
            and record.revoked_at is None
            and record.token_hash
        )

    def matches_test_snapshot(self, snapshot: EndpointRecord) -> bool:
        """Recheck the effective route and policy, ignoring unrelated pending move metadata."""
        key = _record_key(snapshot.owner_platform_id, snapshot.owner_user_id, snapshot.name)
        with self._lock:
            record = self._records.get(key)
            return bool(
                record and record.path == snapshot.path and record.created_at == snapshot.created_at
                and not record.paused
                and record.status == EndpointStatus.ACTIVE.value and record.revoked_at is None
                and record.token_hash and record.token_hash == snapshot.token_hash
                and record.provider == snapshot.provider and record.targets == snapshot.targets
                and record.theme == snapshot.theme and record.github_instance == snapshot.github_instance
                and record.github_adapter == snapshot.github_adapter
                and record.policy == snapshot.policy
                and record.ignore_senders == snapshot.ignore_senders
            )

    def is_current_github(self, snapshot: EndpointRecord) -> bool:
        """改名和轮换不换实例；撤销、重建或目标变更均禁止旧任务继续投递。"""
        with self._lock:
            record = _find_by_path(snapshot.path, self._records, self._quarantine)
            return bool(
                record and record.provider == "github" and not record.paused
                and record.owner_platform_id == snapshot.owner_platform_id
                and record.owner_user_id == snapshot.owner_user_id
                and record.github_instance == snapshot.github_instance
                and record.github_adapter == snapshot.github_adapter
                and record.targets == snapshot.targets
                and record.status == EndpointStatus.ACTIVE.value
                and record.revoked_at is None and record.token_hash
            )

    def delivery_slot(self, record: EndpointRecord) -> DeliverySlot:
        with self._lock:
            slot = self.deliveries.get(record.path)
            if slot is None:
                path = history_path(self._history_dir, record) if record.management_state == MANAGED else None
                slot = self.deliveries[record.path] = DeliverySlot(path)
            return slot

    def _authorized(self, record: EndpointRecord) -> DeliveryAuthentication:
        slot = self.delivery_slot(record)
        return DeliveryAuthentication(True, None, "ok", deepcopy(record), record.provider, slot)

    def authenticate_delivery(
        self, path: str, authorization_header: str | None, *,
        body: bytes | None = None, signature: str | None = None,
    ) -> DeliveryAuthentication:
        normalized = path.lstrip("/")
        with self._lock:
            record = _find_by_path(normalized, self._records, self._quarantine)
            if not record:
                return DeliveryAuthentication(False, "not_found", "endpoint 未找到")
            if record.status == EndpointStatus.REVOKED.value:
                return DeliveryAuthentication(
                    False, "endpoint_revoked", "endpoint 已撤销", provider=record.provider
                )
            if (
                record.status != EndpointStatus.ACTIVE.value
                or record.revoked_at is not None
            ):
                return DeliveryAuthentication(
                    False, "endpoint_disabled", f"endpoint 状态: {record.status}", provider=record.provider
                )
            if not record.token_hash:
                return DeliveryAuthentication(
                    False,
                    "token_unclaimed",
                    "Token 尚未领取，请先在私聊中执行 token rotate",
                    provider=record.provider,
                )
            if record.provider == "github":
                if body is not None and signature and signature.isascii():
                    secret = github_secret(self._server_secret, record.github_instance, record.token_hash)
                    expected = "sha256=" + hmac.new(secret.encode(), body, sha256).hexdigest()
                    if hmac.compare_digest(expected, signature):
                        return self._authorized(record)
                return DeliveryAuthentication(False, "invalid_signature", "GitHub 签名无效", provider=record.provider)
            if not authorization_header:
                return DeliveryAuthentication(
                    False, "missing_authorization", "缺少 Authorization 请求头", provider=record.provider
                )
            if not authorization_header.startswith("Bearer "):
                return DeliveryAuthentication(
                    False, "invalid_token", "Authorization 格式必须为 Bearer <token>", provider=record.provider
                )
            bearer_token = authorization_header[7:].strip()
            if not verify_token(
                self._server_secret,
                bearer_token,
                record.token_hash,
                record.token_hash_algorithm,
            ):
                return DeliveryAuthentication(
                    False, "invalid_token", "Bearer Token 不匹配", provider=record.provider
                )
            return self._authorized(record)
