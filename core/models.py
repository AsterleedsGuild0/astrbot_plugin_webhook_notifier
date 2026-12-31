from __future__ import annotations

import enum
from datetime import tzinfo
from dataclasses import dataclass, field
from typing import Any

from .delivery_status import DeliverySlot
from .notification_policy import SessionScope


class EndpointStatus(str, enum.Enum):
    """Endpoint 生命周期状态。"""

    PENDING_VERIFICATION = "pending_verification"
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


CARD_THEMES = ("light", "dark")
DEFAULT_CARD_THEME = "light"


def supports_theme(provider: str, adapter: str) -> bool:
    return provider == "omp" or (provider == "github" and adapter == "aiocqhttp")


@dataclass
class TargetAlias:
    """目标别名。"""

    name: str
    umo: str  # Unified Message Origin, e.g. aiocqhttp:GroupMessage:123456789


@dataclass
class EndpointRecord:
    """端到端注册记录。

    每条记录对应一个独立 endpoint/token 绑定关系。
    渲染模式（render_mode）属于插件全局配置，不在 endpoint 级保存；
    OMP 和 OneBot GitHub 的卡片主题（theme）按 endpoint 保存。
    token_hash 保存随机凭据的摘要；GitHub 用它作为轮换材料，另行派生 Secret。
    """

    name: str
    path: str
    provider: str
    token_hash: str
    token_hash_algorithm: str
    owner_user_id: str
    targets: list[TargetAlias]  # 目标白名单
    status: str  # EndpointStatus 的值
    created_at: str  # ISO-8601 UTC
    revoked_at: str | None = None  # ISO-8601 UTC, None 表示未撤销
    pending_request_id: str | None = None  # 群聊验证的 request_id
    pending_code: str | None = None  # 群聊验证的 code
    pending_expires_at: str | None = None  # 验证码过期时间 ISO-8601
    description: str | None = None
    owner_platform_id: str = ""
    management_state: str = "managed"
    legacy_record_key: str | None = None
    theme: str = DEFAULT_CARD_THEME
    github_instance: str = ""
    ignore_senders: list[str] = field(default_factory=list)
    # Optional v3 labels for id: rules, never used to match an incoming event.
    ignore_sender_logins: dict[str, str] = field(default_factory=dict)
    paused: bool = False
    # 仅保存 OMP 入口的显式选择，缺失项在投递时继承。
    policy: dict[str, Any] = field(default_factory=dict)
    # v3/v4 的 GitHub 入口只支持官方 Bot；不能根据实例名或目标 ID 猜测适配器。
    github_adapter: str = "qq_official"

    def matches_adapter(self, adapter: str) -> bool:
        return self.provider != "github" or self.github_adapter == adapter

    @property
    def supports_theme(self) -> bool:
        return supports_theme(self.provider, self.github_adapter)


@dataclass(frozen=True)
class DeliveryAuthentication:
    """一次一致性快照中的投递鉴权结果。"""

    authorized: bool
    error_code: str | None
    message: str
    record: EndpointRecord | None = None
    provider: str | None = None
    delivery_slot: DeliverySlot | None = field(default=None, compare=False, repr=False)


@dataclass
class NormalizedEvent:
    """标准化事件对象，作为 renderer 和 sender 的统一输入。"""

    provider: str
    event: str
    version: int = 1
    id: str = ""
    emitted_at: str = ""  # ISO-8601 UTC
    title: str = ""
    status: str = "success"  # success | warning | failed | info | unknown
    session_scope: SessionScope = SessionScope.UNKNOWN
    summary: str = ""
    source: dict[str, Any] = field(default_factory=lambda: {"name": "", "url": None})
    actor: dict[str, Any] = field(default_factory=lambda: {"name": None, "url": None})
    fields: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    model_variant: str | None = None
    subagent_timeline: dict[str, Any] | None = None
    # 用户等待时间线（root session 独立字段）。None 表示旧 client 未携带；
    # 空完整 timeline 表示可靠 0 等待。内容已经过 strict adapter 校验，不包含
    # 任何 ID/ref/title/name/text/answer/pattern/target/url/token 等敏感字段。
    user_wait_timeline: dict[str, Any] | None = None
    # 受限 Markdown provider 的原始文本。只由受限 parser 渲染，不进入 Jinja 执行。
    markdown: str | None = None
    # 内部策略字段：Provider 能证明是当前任务/round 耗时时赋值，None 表示不可靠/缺失。
    # 仅用于服务端时长过滤策略，不通过 to_dict() 对外暴露。
    task_duration_ms: int | None = None
    # GitHub 缺少可靠发生时间时供内置卡片标注接收时间，不充当 emitted_at。
    received_at: str = ""
    # 单次图片消息的图外预览，不传给卡片模板。
    show_caption: bool = True
    # OMP 主会话自身累计估算费用，缺失时不注入模板。
    session_cost_usd: float | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "provider": self.provider,
            "event": self.event,
            "version": self.version,
            "id": self.id,
            "emitted_at": self.emitted_at,
            "title": self.title,
            "status": self.status,
            "summary": self.summary,
            "source": self.source,
            "actor": self.actor,
            "fields": self.fields,
            "links": self.links,
            "raw": self.raw,
        }
        if self.session_cost_usd is not None:
            result["session_cost_usd"] = self.session_cost_usd
        if self.model_variant is not None:
            result["model_variant"] = self.model_variant
        if self.subagent_timeline is not None:
            result["subagent_timeline"] = self.subagent_timeline
        if self.user_wait_timeline is not None:
            result["user_wait_timeline"] = self.user_wait_timeline
        if self.markdown is not None:
            result["markdown"] = self.markdown
        return result


@dataclass(frozen=True)
class DisplayContext:
    """Renderer 共用的展示上下文，不进入 provider 或 endpoint 契约。"""

    timezone_name: str
    timezone: tzinfo


@dataclass
class ServerConfig:
    """Webhook 服务器配置。"""

    host: str = "127.0.0.1"
    port: int = 18080
    base_path: str = "/webhook"
    public_base_url: str = ""
    body_limit_bytes: int = 262144  # 256 KiB

    @classmethod
    def from_plugin_config(cls, config: dict) -> ServerConfig:
        server_cfg = config.get("server", {})
        if isinstance(server_cfg, str):
            import json

            try:
                server_cfg = json.loads(server_cfg)
            except (json.JSONDecodeError, TypeError):
                server_cfg = {}
        if not isinstance(server_cfg, dict):
            server_cfg = {}
        return cls(
            host=server_cfg.get("host", "127.0.0.1"),
            port=int(server_cfg.get("port", 18080)),
            base_path=server_cfg.get("base_path", "/webhook").rstrip("/"),
            public_base_url=server_cfg.get("public_base_url", ""),
            body_limit_bytes=int(server_cfg.get("body_limit_bytes", 262144)),
        )
