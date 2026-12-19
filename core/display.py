"""通用通知展示层格式化。

这里的转换只作用于 NormalizedEvent 的展示副本，不改变 provider envelope
或服务端契约字段。
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import DisplayContext
from .omp_layout import short_name


DEFAULT_DISPLAY_TIMEZONE = "Asia/Shanghai"
INVALID_DISPLAY_TIMEZONE_WARNING = (
    "[WebhookNotifier] display_timezone 无效，已回退到 Asia/Shanghai"
)
MISSING_DEFAULT_TIMEZONE_WARNING = (
    "[WebhookNotifier] 系统缺少 Asia/Shanghai 时区数据，已回退到 UTC"
)


_STATUS_LABELS = {
    "success": "已完成",
    "ok": "已完成",
    "succeeded": "已完成",
    "completed": "已完成",
    "完成": "已完成",
    "已完成": "已完成",
    "error": "失败",
    "failed": "失败",
    "fail": "失败",
    "错误": "失败",
    "失败": "失败",
    "aborted": "已中止",
    "unknown": "未知",
    "warning": "待处理",
    "warn": "待处理",
    "action_required": "待处理",
    "警告": "待处理",
    "告警": "待处理",
    "待处理": "待处理",
}

_FIELD_LABELS = {
    "projectName": "项目",
    "sessionName": "会话名称",
    "sessionRootName": "所属主会话",
    "会话": "会话名称",
    "agent": "执行代理",
    "model": "模型",
    "modelProvider": "模型提供方",
    "duration": "当前任务耗时",
    "durationMs": "当前任务耗时",
    "startedAt": "会话开始时间",
    "taskStartedAt": "当前任务开始时间",
    "endedAt": "当前任务结束时间",
    "sessionRef": "匿名会话标识",
    "questionCount": "问题数量",
    "optionCount": "选项数量",
    "question.summary": "问题摘要",
    "permissionCount": "权限请求数",
    "messageCount": "消息数量",
    "toolCount": "工具数量",
    "changeCount": "变更数量",
    "permission.category": "权限类型",
    "permission.title": "权限标题",
    "permission.summary": "权限摘要",
    "permission.description": "权限说明",
    "permission.action": "权限操作",
    "permission.target": "权限目标",
    "permission.patterns": "权限范围",
    "error.category": "错误类型",
    "error.code": "错误代码",
}

_QUESTION_LABEL_RE = re.compile(
    r"^question\[(\d+)\](?:\.(header|multi|options|recommended))?$"
)
_PERMISSION_LABEL_RE = re.compile(
    r"^permission\[(\d+)\]\.(category|summary|title|description|action|target|patterns)$"
)
_PERMISSION_PART_LABELS = {
    "category": "类型",
    "summary": "摘要",
    "title": "标题",
    "description": "说明",
    "action": "操作",
    "target": "目标",
    "patterns": "范围",
}
_ENGLISH_DURATION_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>ms|[smhd])", re.IGNORECASE
)
_MODEL_PROVIDERS = {
    "anthropic",
    "aws-bedrock",
    "azure",
    "azure-openai",
    "bedrock",
    "cohere",
    "copilot",
    "cpa",
    "deepseek",
    "fireworks",
    "gemini",
    "github-copilot",
    "google",
    "groq",
    "lmstudio",
    "mistral",
    "ollama",
    "openai",
    "openrouter",
    "perplexity",
    "together",
    "vertex",
    "vertexai",
    "xai",
}
_OPENCODE_FIELD_ORDER = {
    "项目": 0,
    "会话名称": 10,
    "所属主会话": 11,
    "执行代理": 20,
    "模型提供方": 29,
    "模型": 30,
    "当前任务耗时": 40,
    "会话已持续": 50,
    "会话开始时间": 60,
    "当前任务开始时间": 70,
    "当前任务结束时间": 80,
}


def status_label(status: Any) -> str:
    """返回状态的简洁中文展示文案；未知状态保留原值。"""

    raw = "" if status is None else str(status)
    return _STATUS_LABELS.get(raw.strip().lower(), raw)


IMAGE_CAPTION_MAX_CHARS = 60


def build_image_caption(data: dict[str, Any], *, built_in: bool = True) -> str:
    """图片前的单行摘要：通知栏、手表和会话列表预览只能显示这一行文字。

    `data` 是 `build_display_event_data()` 的结果；仅已知状态加【】前缀，
    会话名优先、缺失时用标题。OMP 内置卡合并待处理提示，其他卡保留原摘要。
    """

    status = _STATUS_LABELS.get(str(data.get("status") or "").strip().lower(), "")
    prefix = f"【{status}】" if status else ""
    action = data.get("action_view")
    headline = (
        " ".join(str(action.get("headline") or "").split())
        if isinstance(action, dict)
        else ""
    )
    fields = data.get("fields") if isinstance(data.get("fields"), list) else []
    name = next(
        (
            str(field.get("value") or "")
            for field in fields
            if isinstance(field, dict) and field.get("label") == "会话名称"
        ),
        "",
    )
    name = " ".join((name or str(data.get("title") or "")).split())
    if data.get("event") == "omp.attention_required" and isinstance(action, dict):
        prefix = "【紧急待决定】" if action["urgent"] else "【待决定】"
        return prefix + short_name(name, 16 - len(prefix))
    if built_in and data.get("provider") == "omp":
        # 预览只留一条状态，不在会话名后再重复待处理提示。
        status = {"等待问题回答": "待回答", "等待工具审批": "待审批", "等待计划审阅": "待审阅"}.get(headline, status)
        prefix = f"【{status}】" if status else ""
        return prefix + short_name(name, 16 - len(prefix))
    suffix = f" · {headline}" if headline and name else headline
    budget = max(1, IMAGE_CAPTION_MAX_CHARS - len(prefix) - len(suffix))
    if len(name) > budget:
        name = name[: budget - 1].rstrip() + "…"
    return f"{prefix}{name}{suffix}"


def localize_field_label(label: Any) -> str:
    """映射已知字段，动态 question index 和未知字段保留原键名。"""

    raw = "" if label is None else str(label)
    if raw in _FIELD_LABELS:
        return _FIELD_LABELS[raw]
    match = _QUESTION_LABEL_RE.match(raw)
    if match:
        index, suffix = match.groups()
        if suffix == "header":
            return f"问题 {index} 标题"
        if suffix == "multi":
            return f"问题 {index} 选择方式"
        if suffix == "options":
            return f"问题 {index} 选项"
        if suffix == "recommended":
            return f"问题 {index} 推荐选项"
        return f"问题 {index}"
    permission_match = _PERMISSION_LABEL_RE.match(raw)
    if permission_match:
        index, suffix = permission_match.groups()
        return f"权限 {index} {_PERMISSION_PART_LABELS[suffix]}"
    return raw


def format_duration_ms(duration_ms: int | float) -> str:
    """将毫秒转换为自然中文时长。"""

    total_ms = max(0, int(duration_ms))
    if total_ms < 1000:
        return f"{total_ms} 毫秒"

    total_seconds = total_ms / 1000
    if total_seconds < 60:
        seconds = f"{total_seconds:.1f}".rstrip("0").rstrip(".")
        return f"{seconds} 秒"

    total_seconds_int = total_ms // 1000
    minutes, seconds = divmod(total_seconds_int, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)

    parts: list[str] = []
    if days:
        parts.append(f"{days} 天")
    if hours:
        parts.append(f"{hours} 小时")
    if minutes:
        parts.append(f"{minutes} 分钟")
    if seconds and len(parts) < 3:
        parts.append(f"{seconds} 秒")
    return " ".join(parts) or "0 秒"


def _parse_english_duration(value: str) -> int | None:
    matches = list(_ENGLISH_DURATION_RE.finditer(value.strip()))
    if not matches or "".join(match.group(0) for match in matches).replace(
        " ", ""
    ) not in value.replace(" ", ""):
        return None
    total_ms = 0.0
    multipliers = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}
    for match in matches:
        total_ms += (
            float(match.group("value")) * multipliers[match.group("unit").lower()]
        )
    return int(total_ms)


def format_duration_value(value: Any) -> Any:
    """格式化 duration/durationMs 的展示值，未知值原样保留。"""

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return format_duration_ms(value)
    if isinstance(value, str):
        if value.strip().isdigit():
            return format_duration_ms(int(value.strip()))
        parsed = _parse_english_duration(value)
        if parsed is not None:
            return format_duration_ms(parsed)
    return value


@lru_cache(maxsize=32)
def _load_timezone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def create_display_context(
    value: Any = DEFAULT_DISPLAY_TIMEZONE,
    *,
    warn: Callable[[str], None] | None = None,
) -> DisplayContext:
    """校验展示时区；非法配置不回显原值，默认 zoneinfo 缺失时回退 UTC。"""

    timezone_name = (
        value.strip()
        if isinstance(value, str) and value.strip()
        else DEFAULT_DISPLAY_TIMEZONE
    )
    invalid_config = value is not None and (
        not isinstance(value, str) or not value.strip()
    )
    try:
        display_timezone = _load_timezone(timezone_name)
    except ZoneInfoNotFoundError:
        invalid_config = timezone_name != DEFAULT_DISPLAY_TIMEZONE or invalid_config
        if invalid_config and warn is not None:
            warn(INVALID_DISPLAY_TIMEZONE_WARNING)
        try:
            display_timezone = _load_timezone(DEFAULT_DISPLAY_TIMEZONE)
            timezone_name = DEFAULT_DISPLAY_TIMEZONE
        except ZoneInfoNotFoundError:
            if warn is not None:
                warn(MISSING_DEFAULT_TIMEZONE_WARNING)
            return DisplayContext(timezone_name="UTC", timezone=timezone.utc)
    else:
        if invalid_config and warn is not None:
            warn(INVALID_DISPLAY_TIMEZONE_WARNING)

    return DisplayContext(timezone_name=timezone_name, timezone=display_timezone)


@lru_cache(maxsize=1)
def default_display_context() -> DisplayContext:
    return create_display_context()


def _utc_offset_label(dt: datetime) -> str:
    offset = dt.utcoffset()
    if offset is None:
        return "UTC+00:00"
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)
    return f"UTC{sign}{hours:02d}:{minutes:02d}"


def parse_aware_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt


def format_timestamp(value: Any, display_context: DisplayContext | None = None) -> Any:
    """把带时区 ISO 时间转换到统一展示时区；naive/非法值安全保留。"""

    dt = parse_aware_timestamp(value)
    if dt is None:
        return value
    context = display_context or default_display_context()
    localized = dt.astimezone(context.timezone)
    zone_name = localized.tzname() or context.timezone_name
    return f"{localized:%Y-%m-%d %H:%M:%S} {zone_name} ({_utc_offset_label(localized)})"


def _is_recommended(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "recommended", "推荐"}
    return False


def _split_option_text(value: Any) -> tuple[str, str, bool]:
    text = "" if value is None else str(value).strip()
    recommended = bool(re.search(r"\(recommended=true\)", text, flags=re.IGNORECASE))
    text = re.sub(
        r"\s*\(recommended=(?:true|false)\)", "", text, flags=re.IGNORECASE
    ).strip()
    if ": " in text:
        label, description = text.split(": ", 1)
        return label.strip(), description.strip(), recommended
    if "：" in text:
        label, description = text.split("：", 1)
        return label.strip(), description.strip(), recommended
    return text, "", recommended


def _normalise_option_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        options = value.get("options")
        return options if isinstance(options, list) else [value]
    if not isinstance(value, str):
        return [value]

    text = value.strip()
    if not text:
        return []
    if text[:1] in {"[", "{"}:
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = None
        if parsed is not None:
            return _normalise_option_items(parsed)
    if "|" in text:
        return [item.strip() for item in re.split(r"\s*\|\s*", text) if item.strip()]
    return [text]


def _option_items(value: Any) -> list[dict[str, Any]]:
    """把结构化或 `label: description (recommended=…)` 文本选项统一成展示项。"""

    items: list[dict[str, Any]] = []
    for item in _normalise_option_items(value):
        if isinstance(item, dict):
            label = item.get("label", item.get("name", item.get("text", "")))
            description = item.get("description", item.get("summary", ""))
            recommended = _is_recommended(item.get("recommended"))
            label_text = "" if label is None else str(label).strip()
            description_text = "" if description is None else str(description).strip()
        else:
            label_text, description_text, recommended = _split_option_text(item)

        if not label_text and description_text:
            label_text, description_text = description_text, ""
        if label_text:
            items.append(
                {
                    "label": label_text,
                    "description": description_text,
                    "recommended": recommended,
                }
            )
    return items


def _format_option_lines(value: Any, *, multi: bool = False) -> Any:
    lines: list[str] = []
    for index, item in enumerate(_option_items(value), start=1):
        marker = "（推荐）" if item["recommended"] else ""
        prefix = f"{index}. [ ] " if multi else f"{index}. "
        lines.append(f"{prefix}{item['label']}{marker}")
        if item["description"]:
            lines.append(f"   {item['description']}")
    return "\n".join(lines) if lines else value


def _normalise_compare_text(value: Any) -> str:
    return re.sub(r"\s+", " ", "" if value is None else str(value)).strip()


def _is_provider_only_model(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower()
    return "/" not in normalized and normalized in _MODEL_PROVIDERS


def _display_model_variant(fields: list[Any], fallback: Any) -> str | None:
    """从展示字段优先取得安全 variant，缺失时使用 NormalizedEvent 副本值。"""

    for field in fields:
        if not isinstance(field, dict):
            continue
        raw_label = str(field.get("label", field.get("name", field.get("key", ""))))
        value = field.get("value")
        if raw_label == "modelVariant" and isinstance(value, str) and value:
            return value
    if isinstance(fallback, str) and fallback:
        return fallback
    return None


def prepare_display_fields(
    fields: Any,
    *,
    title: str = "",
    display_context: DisplayContext | None = None,
    model_variant: str | None = None,
) -> list[dict[str, Any]]:
    """复制并本地化 fields，消除普通卡片中的重复信息。"""

    if not isinstance(fields, list):
        return []
    display_model_variant = _display_model_variant(fields, model_variant)
    has_duration = any(
        isinstance(field, dict)
        and str(field.get("label", "")) in {"duration", "耗时", "当前任务耗时"}
        for field in fields
    )
    question_details = [
        field
        for field in fields
        if isinstance(field, dict)
        and _QUESTION_LABEL_RE.match(str(field.get("label", "")))
    ]
    permission_details = [
        field
        for field in fields
        if isinstance(field, dict)
        and _PERMISSION_LABEL_RE.match(str(field.get("label", "")))
    ]
    question_texts: list[Any] = []
    multi_questions: set[str] = set()
    for field in question_details:
        match = _QUESTION_LABEL_RE.match(str(field.get("label", "")))
        if match and match.group(2) is None:
            question_texts.append(field.get("value", ""))
        elif match and match.group(2) == "multi" and field.get("value") is True:
            multi_questions.add(match.group(1))
    summary_values = [
        field.get("value", "")
        for field in fields
        if isinstance(field, dict) and field.get("label") == "question.summary"
    ]
    duplicate_summary = (
        len(question_texts) == 1
        and len(summary_values) == 1
        and _normalise_compare_text(question_texts[0])
        == _normalise_compare_text(summary_values[0])
    )
    result: list[dict[str, Any]] = []
    for field in fields:
        if not isinstance(field, dict):
            continue
        raw_label = str(field.get("label", field.get("name", field.get("key", "字段"))))
        value = field.get("value", "")
        if raw_label == "modelVariant":
            continue
        if raw_label in {"sessionRef", "匿名会话标识"}:
            continue
        if raw_label in {"questionCount", "optionCount"} and question_details:
            continue
        if raw_label == "permissionCount" and permission_details:
            continue
        if raw_label == "question.summary" and duplicate_summary:
            continue
        if raw_label == "durationMs" and has_duration:
            continue
        question_match = _QUESTION_LABEL_RE.match(raw_label)
        if question_match and question_match.group(2) == "multi":
            if value is not True:
                continue
            value = "可多选"
        item = dict(field)
        item["label"] = (
            "模型提供方"
            if raw_label == "model" and _is_provider_only_model(value)
            else localize_field_label(raw_label)
        )
        if raw_label in {"duration", "durationMs", "耗时", "当前任务耗时"}:
            value = format_duration_value(value)
        elif (
            raw_label == "model"
            and display_model_variant is not None
            and isinstance(value, str)
            and value.strip()
        ):
            value = f"{value}({display_model_variant})"
        elif raw_label in {
            "startedAt",
            "taskStartedAt",
            "endedAt",
            "开始时间",
            "结束时间",
            "会话开始时间",
            "当前任务开始时间",
            "当前任务结束时间",
        }:
            value = format_timestamp(value, display_context)
        if "options" in raw_label:
            is_multi = bool(
                question_match
                and question_match.group(2) == "options"
                and question_match.group(1) in multi_questions
            )
            value = _format_option_lines(value, multi=is_multi)
        item["value"] = value if value is not None else ""
        result.append(item)
    return result


def _derive_session_elapsed(data: dict[str, Any]) -> str | None:
    """按 startedAt 的会话创建时间语义派生会话已持续时长（创建至今，不是活跃运行时长）。

    OpenCode 与 OMP 的 ``startedAt`` 字段都表示会话创建时间；其他 provider 不派生。
    """

    if data.get("provider") not in {"opencode", "omp"}:
        return None
    emitted_at = parse_aware_timestamp(data.get("emitted_at"))
    if emitted_at is None:
        return None

    fields = data.get("fields")
    if not isinstance(fields, list):
        return None
    started_at: datetime | None = None
    for field in fields:
        if not isinstance(field, dict):
            continue
        raw_label = str(field.get("label", field.get("name", field.get("key", ""))))
        if raw_label != "startedAt":
            continue
        started_at = parse_aware_timestamp(field.get("value"))
        if started_at is not None:
            break
    if started_at is None:
        return None

    duration_ms = (emitted_at - started_at).total_seconds() * 1000
    if not math.isfinite(duration_ms) or duration_ms < 0:
        return None
    return format_duration_ms(duration_ms)


def _order_opencode_display_fields(
    fields: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """稳定排列 OpenCode 的任务、会话时间与交互内容。"""

    def sort_key(indexed_field: tuple[int, dict[str, Any]]) -> tuple[int, int]:
        index, field = indexed_field
        label = str(field.get("label", ""))
        if label in _OPENCODE_FIELD_ORDER:
            return _OPENCODE_FIELD_ORDER[label], index
        if label.startswith(("问题 ", "权限")):
            return 100, index
        return 90, index

    return [field for _, field in sorted(enumerate(fields), key=sort_key)]


_ACTION_CARD_PROVIDERS = {"omp", "opencode"}
_ACTION_ELAPSED_LABELS = ("当前任务耗时", "耗时")
_ACTION_START_LABELS = ("当前任务开始时间", "开始时间", "会话开始时间")
_ACTION_META_LABELS = ("项目", "执行代理", "模型", "模型提供方")
_ACTION_SUBJECT_LABELS = ("审批工具", "计划标题")
_INTERACTION_DISPLAY_LABEL_RE = re.compile(r"^(?:问题|权限) \d+")
_DISPLAY_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})\b")


def _action_start_text(value: Any, event_time: Any) -> str:
    """开始时间与事件同日时只保留时分秒，跨日补月日；无法解析时原样保留。"""

    text = "" if value is None else str(value)
    start = _DISPLAY_TIME_RE.match(text)
    if start is None:
        return f"开始 {text}"
    event = _DISPLAY_TIME_RE.match("" if event_time is None else str(event_time))
    if event is not None and event.group(1) == start.group(1):
        return f"{start.group(2)} 开始"
    return f"{start.group(1)[5:]} {start.group(2)} 开始"


def _action_questions(
    raw_fields: list[Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按序号聚合问题；问题级推荐值只在能对应到选项时并入选项。"""

    grouped: dict[int, dict[str, Any]] = {}
    for field in raw_fields:
        if not isinstance(field, dict):
            continue
        match = _QUESTION_LABEL_RE.match(str(field.get("label", "")))
        if match is None:
            continue
        index, suffix = int(match.group(1)), match.group(2)
        question = grouped.setdefault(
            index,
            {"header": "", "text": "", "options": [], "recommended": None, "multi": False},
        )
        value = field.get("value")
        if suffix is None:
            question["text"] = "" if value is None else str(value).strip()
        elif suffix == "header":
            question["header"] = "" if value is None else str(value).strip()
        elif suffix == "multi":
            question["multi"] = value is True
        elif suffix == "options":
            question["options"] = _option_items(value)
        else:
            question["recommended"] = value

    blocks: list[dict[str, Any]] = []
    extras: list[dict[str, Any]] = []
    for index in sorted(grouped):
        question = grouped[index]
        recommended = question["recommended"]
        if recommended is not None:
            target = str(recommended).strip()
            matched = [
                option for option in question["options"] if option["label"] == target
            ]
            if matched and not any(
                option["recommended"] for option in question["options"]
            ):
                matched[0]["recommended"] = True
            elif (
                not matched
                and not _is_recommended(recommended)
                and target.lower() != "false"
            ):
                extras.append({"label": f"问题 {index} 推荐选项", "value": target})
        if not question["text"] and not question["options"]:
            continue
        title = question["header"] or (f"问题 {index}" if len(grouped) > 1 else "")
        blocks.append(
            {
                "title": title,
                "text": question["text"],
                "multi": question["multi"],
                "options": question["options"],
                "details": [],
            }
        )
    return blocks, extras


def _action_permissions(raw_fields: list[Any]) -> list[dict[str, Any]]:
    grouped: dict[int, dict[str, str]] = {}
    for field in raw_fields:
        if not isinstance(field, dict):
            continue
        match = _PERMISSION_LABEL_RE.match(str(field.get("label", "")))
        value = field.get("value")
        if match is None or value is None or not str(value).strip():
            continue
        grouped.setdefault(int(match.group(1)), {})[match.group(2)] = str(value).strip()

    blocks: list[dict[str, Any]] = []
    for index in sorted(grouped):
        parts = grouped[index]
        text_key = next((key for key in ("summary", "title") if key in parts), None)
        details = [
            {"label": _PERMISSION_PART_LABELS[key], "value": parts[key]}
            for key in ("title", "description", "action", "target", "patterns")
            if key in parts and key != text_key
        ]
        blocks.append(
            {
                "title": parts.get("category")
                or (f"权限 {index}" if len(grouped) > 1 else ""),
                "text": parts[text_key] if text_key else "",
                "multi": False,
                "options": [],
                "details": details,
            }
        )
    return blocks


def _build_action_view(
    result: dict[str, Any],
    raw_fields: Any,
    display_fields: list[dict[str, Any]],
    context: DisplayContext,
) -> dict[str, Any]:
    """待处理卡视图：状态条、会话标题、单行元信息、交互块与剩余字段。"""

    by_label: dict[str, Any] = {}
    for field in display_fields:
        by_label.setdefault(str(field.get("label", "")), field.get("value", ""))

    elapsed_label = next(
        (label for label in _ACTION_ELAPSED_LABELS if by_label.get(label)), None
    )
    start_label = next(
        (label for label in _ACTION_START_LABELS if by_label.get(label)), None
    )
    meta = [
        str(by_label[label]) for label in _ACTION_META_LABELS if by_label.get(label)
    ]
    if start_label is not None:
        meta.append(
            _action_start_text(
                by_label[start_label],
                format_timestamp(result.get("emitted_at"), context),
            )
        )

    if result.get("event") == "omp.attention_required":
        # 保持待处理卡的会话与项目位置，但待决事项既不是 ask，也没有可选答案。
        return {
            "headline": result["title"],
            "urgent": by_label["紧急程度"] == "紧急",
            "progress": result["summary"],
            "session": by_label["会话名称"],
            "meta": [*meta, f"待决定 {by_label['待决定事项']}"],
            "blocks": [
                {"title": label, "text": value, "multi": False, "options": [], "details": []}
                for label, value in by_label.items() if label == "摘要" or label.startswith("决定 ")
            ],
            "extras": [
                field for field in display_fields
                if field["label"] in {"实例", "观察范围", "模型与档位"}
            ],
        }

    fields = raw_fields if isinstance(raw_fields, list) else []
    question_blocks, extras = _action_questions(fields)
    subject_blocks = [
        {"title": label, "text": str(by_label[label]), "multi": False, "options": [], "details": []}
        for label in _ACTION_SUBJECT_LABELS
        if by_label.get(label)
    ]

    consumed = {"会话名称", *_ACTION_META_LABELS, *_ACTION_SUBJECT_LABELS}
    consumed.update(label for label in (elapsed_label, start_label) if label)
    for field in display_fields:
        label = str(field.get("label", ""))
        if label in consumed or _INTERACTION_DISPLAY_LABEL_RE.match(label):
            continue
        extras.append({"label": label, "value": field.get("value", "")})

    return {
        "headline": str(result.get("summary") or "") or "需要处理",
        "elapsed": str(by_label[elapsed_label]) if elapsed_label else "",
        "session": str(by_label.get("会话名称") or result.get("title") or "需要处理"),
        "meta": meta,
        "blocks": subject_blocks + question_blocks + _action_permissions(fields),
        "extras": extras,
    }


def build_display_event_data(
    data: dict[str, Any],
    *,
    flatten_source: bool = False,
    display_context: DisplayContext | None = None,
) -> dict[str, Any]:
    """从标准化事件 dict 构造安全展示副本。"""

    result = dict(data)
    context = display_context or default_display_context()
    if flatten_source and isinstance(result.get("source"), dict):
        result["source"] = result["source"].get("name") or "AstrBot"
    result["status_display"] = status_label(result.get("status"))
    display_fields = prepare_display_fields(
        result.get("fields"),
        title=str(result.get("title", "")),
        display_context=context,
        model_variant=result.get("model_variant"),
    )
    session_elapsed = _derive_session_elapsed(result)
    if result.get("provider") == "opencode":
        if session_elapsed is not None:
            display_fields.append({"label": "会话已持续", "value": session_elapsed})
        display_fields = _order_opencode_display_fields(display_fields)
    elif session_elapsed is not None:
        # OMP 字段按标准化顺序展示，“会话已持续”紧跟会话开始时间。
        index = next((i for i, field in enumerate(display_fields) if field.get("label") == "会话开始时间"), len(display_fields) - 1)
        display_fields.insert(index + 1, {"label": "会话已持续", "value": session_elapsed})
    if (
        result.get("provider") in _ACTION_CARD_PROVIDERS
        and str(result.get("status", "")).strip().lower() == "action_required"
    ):
        result["action_view"] = _build_action_view(
            result, data.get("fields"), display_fields, context
        )
    result["fields"] = display_fields
    result["display_timezone"] = context.timezone_name
    return result
