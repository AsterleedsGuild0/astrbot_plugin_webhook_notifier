from __future__ import annotations

import os
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

from jinja2 import BaseLoader
from jinja2.sandbox import SandboxedEnvironment
from jinja2.utils import Namespace
from markupsafe import Markup

from .models import CARD_THEMES, DEFAULT_CARD_THEME, DisplayContext, NormalizedEvent
from .display import (
    build_display_event_data,
    build_image_caption,
    format_duration_ms,
    format_timestamp,
)
from .github import GitHubEvent
from .github_card import github_card_template, github_card_view
from .markdown import render_markdown_html, render_markdown_text

DEFAULT_FALLBACK_VIEWPORT_WIDTH = 1280
DEVICE_SCALE_CANDIDATES = (1.0, 1.3, 1.8)
HTML_BODY_PADDING = 16
HTML_CARD_WIDTH = 780
RIGHT_VISUAL_CROP_PADDING = 12
MAX_RENDERED_HTML_BYTES = 2 * 1024 * 1024
MAX_PREVIEW_EVENT_BYTES = 64 * 1024
MAX_PREVIEW_DEPTH = 10
MAX_PREVIEW_NODES = 2000
MAX_PREVIEW_CONTAINER = 200
MAX_PREVIEW_STRING = 8192
SUBAGENT_TIMELINE_MISSING_RATIO_LIMIT = 0.25
SUBAGENT_TIMELINE_SIMPLE_BASE_ITEMS = 5
SUBAGENT_TIMELINE_SIMPLE_MAX_DEPTH = 2
SUBAGENT_TIMELINE_SIMPLE_MAX_CONCURRENCY = 2
SUBAGENT_TIMELINE_COMPLEXITY_THRESHOLD = 4
SUBAGENT_TIMELINE_MAIN_ITEM_LIMIT = 8
SUBAGENT_TIMELINE_MAX_ITEMS = 64
SUBAGENT_TIMELINE_MIN_VIEWPORT_WIDTH = 1440
SUBAGENT_TIMELINE_MAX_VIEWPORT_WIDTH = 2400
SUBAGENT_TIMELINE_MIN_VIEWPORT_HEIGHT = 1200
SUBAGENT_TIMELINE_MAX_VIEWPORT_HEIGHT = 8192
SUBAGENT_TIMELINE_BODY_PADDING = 16
SUBAGENT_TIMELINE_INNER_PADDING = 32
SUBAGENT_TIMELINE_BORDER_WIDTH = 1
SUBAGENT_TIMELINE_STATE_COLUMN_WIDTH = 136
SUBAGENT_TIMELINE_MIN_NAME_COLUMN_WIDTH = 320
SUBAGENT_TIMELINE_MAX_NAME_COLUMN_WIDTH = 560
SUBAGENT_TIMELINE_MIN_PLOT_WIDTH = 880
SUBAGENT_TIMELINE_MAX_PLOT_WIDTH = 1680
SUBAGENT_TIMELINE_MIN_BAR_WIDTH = 8
SUBAGENT_TIMELINE_SOFT_HEIGHT = 3000
SUBAGENT_TIMELINE_MAX_TIMEOUT_MS = 15000
SUBAGENT_TIMELINE_SESSION_CONTEXT_HEIGHT = 74
SUBAGENT_TIMELINE_FOLD_WIDTH_PX = 88
SUBAGENT_TIMELINE_FOLD_MIN_DURATION_MS = 180_000
SUBAGENT_TIMELINE_FOLD_MIN_RATIO = 0.12
SUBAGENT_TIMELINE_FOLD_BANNER_HEIGHT = 48
_OMP_FOLDABLE_WAIT_KINDS = ("ask", "approval", "plan_review")
CSP_META = (
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; base-uri 'none'; form-action 'none'; "
    "style-src 'unsafe-inline'; img-src data:\">"
)
_SENSITIVE_KEYS = {
    "token",
    "password",
    "secret",
    "authorization",
    "cookie",
    "apikey",
    "accesstoken",
}
_FORBIDDEN_TAGS = {"script", "iframe", "object", "embed", "base", "form"}
_CSS_DANGEROUS = re.compile(r"url\s*\(|@import\b|expression\s*\(", re.I)
_EXTERNAL_RESOURCE = re.compile(r"(?:https?|file)\s*:", re.I)
_INLINE_CODE_RE = re.compile(r"(?<!`)`([^`\r\n]+)`(?!`)")
_TIMELINE_REF_LIKE_RE = re.compile(r"^[a-f0-9]{32,64}$", re.I)
_TIMELINE_WINDOWS_PATH_RE = re.compile(r"^[a-z]:[\\/]", re.I)
_SESSION_FALLBACK_RE = re.compile(r"^(?:OpenCode|OMP) Session [0-9a-f]{12}$", re.I)
_TIMELINE_STATUSES = ("completed", "failed", "running", "cancelled", "unknown", "aborted", "continued")
_TIMELINE_STATUS_VIEW = {
    "completed": ("已完成", "✓"),
    "failed": ("失败", "!"),
    "running": ("进行中", "…"),
    "cancelled": ("已取消", "×"),
    "unknown": ("状态未知", "?"),
    "aborted": ("已中止", "×"),
    "continued": ("将续跑", "…"),
}
_USER_WAIT_KIND_VIEW = {
    "question": ("Question", "问题"),
    "permission": ("Permission", "权限"),
    "ask": ("Ask", "工具调用观察"),
    "approval": ("审批", "请求到解决"),
    "plan_review": ("计划审阅", "打开到解决"),
    "background_wait": ("后台等待", "暂停到恢复"),
}
_USER_WAIT_RESULT_VIEW = {
    "replied": "已响应",
    "rejected": "已拒绝",
    "resolved": "已解决",
    "cancelled": "已取消或拒绝",
    "unknown": "解决结果未知",
}
_USER_WAIT_REASON_VIEW = {
    "open_at_cycle_end": "结束时仍在等待",
    "orphan_resolution": "仅观测到等待结束",
    "missing_request_id": "部分等待无法关联",
    "evicted": "部分记录未保留",
    "truncated": "等待记录已截断",
    "clock_invalid": "时间信息不完整",
}
_OMP_OBSERVATION_REASON_VIEW = {
    "missing_parent": "父关系缺失", "ambiguous_parent": "父关系有歧义",
    "missing_start": "开始边界缺失", "missing_end": "结束边界缺失",
    "loading_gap": "实例加载或历史有缺口", "invalid_parent_graph": "父关系证据不一致",
    "depth_limit": "深层记录已省略", "truncated": "观察记录已截断",
    "clamped": "边界已裁剪", "clock_changed": "墙钟发生变化",
}
_TIMELINE_DENSITY_VIEW = {
    "comfortable": {
        "row_min_height": 54,
        "task_font_size": 15,
        "task_line_height": 1.36,
        "task_padding_y": 8,
        "bar_height": 20,
        "axis_height": 48,
        "agent_font_size": 11,
        "show_agent": True,
        "base_timeout_ms": 8000,
    },
    "compact": {
        "row_min_height": 42,
        "task_font_size": 14,
        "task_line_height": 1.33,
        "task_padding_y": 6,
        "bar_height": 18,
        "axis_height": 44,
        "agent_font_size": 10,
        "show_agent": True,
        "base_timeout_ms": 10000,
    },
    "dense": {
        "row_min_height": 36,
        "task_font_size": 13,
        "task_line_height": 1.30,
        "task_padding_y": 4,
        "bar_height": 16,
        "axis_height": 42,
        "agent_font_size": 10,
        "show_agent": False,
        "base_timeout_ms": 12000,
    },
}


@dataclass(frozen=True)
class SubagentTimelineLayout:
    """Deterministic render metadata shared by the template and T2I caller."""

    viewport_width: int
    card_width: int
    name_column_width: int
    plot_width: int
    state_column_width: int
    density: str
    row_min_height: int
    task_font_size: int
    task_line_height: float
    task_padding_y: int
    bar_height: int
    axis_height: int
    tick_target_count: int
    located_rows_height: int
    unlocated_rows_height: int
    vertical_chrome_height: int
    estimated_height: int
    viewport_height: int
    soft_height_exceeded: bool
    render_timeout_ms: int
    prefer_normal_scale: bool
    body_padding: int = SUBAGENT_TIMELINE_BODY_PADDING

    def to_view(self) -> dict[str, Any]:
        return {
            "viewport_width": self.viewport_width,
            "card_width": self.card_width,
            "name_column_width": self.name_column_width,
            "plot_width": self.plot_width,
            "state_column_width": self.state_column_width,
            "density": self.density,
            "row_min_height": self.row_min_height,
            "task_font_size": self.task_font_size,
            "task_line_height": self.task_line_height,
            "task_padding_y": self.task_padding_y,
            "bar_height": self.bar_height,
            "axis_height": self.axis_height,
            "tick_target_count": self.tick_target_count,
            "located_rows_height": self.located_rows_height,
            "unlocated_rows_height": self.unlocated_rows_height,
            "vertical_chrome_height": self.vertical_chrome_height,
            "estimated_height": self.estimated_height,
            "viewport_height": self.viewport_height,
            "soft_height_exceeded": self.soft_height_exceeded,
            "render_timeout_ms": self.render_timeout_ms,
            "prefer_normal_scale": self.prefer_normal_scale,
            "body_padding": self.body_padding,
        }

    @classmethod
    def from_view(cls, value: dict[str, Any]) -> SubagentTimelineLayout:
        return cls(**value)


@dataclass(frozen=True)
class RenderedSubagentTimeline:
    html: str
    layout: SubagentTimelineLayout


class PreparedSubagentTimeline:
    """Request-local lazy cache so main and attachment rendering share one view."""

    def __init__(self, event: NormalizedEvent) -> None:
        self._event = event
        self._resolved = False
        self._view: dict[str, Any] | None = None

    @property
    def view(self) -> dict[str, Any] | None:
        if not self._resolved:
            self._view = _build_subagent_timeline_view(self._event)
            self._resolved = True
        return self._view


# 默认文本模板（与 FSD 一致）
DEFAULT_TEXT_TEMPLATE = """\
{% if event.event == 'omp.attention_required' and event.action_view.urgent %}【紧急】{% endif %}[{{ event.source.name }}] {{ event.title }}

状态：{{ event.status_display }}

{% if event.summary %}{{ event.summary }}
{% endif %}{% for field in event.fields %}
{{ field.label }}：{{ field.value }}{% endfor %}
"""

# 默认 HTML 卡片模板，由 designer 设计。
# 自包含、无外部资源，使用 Jinja2 模板语法。
# 上下文根变量为 event，其值由 render_html_data() 生成的 dict 提供。
DEFAULT_HTML_TEMPLATE = """\
<!doctype html>
<html lang="zh-CN" data-theme="{% if event.theme == 'dark' %}dark{% else %}light{% endif %}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    :root {
      --page: #ffffff;
      --text: #1d1d1f;
      --title: #1d1d1f;
      --text-body: #3a3a3c;
      --muted: #6e6e73;
      --faint: #8a8a8e;
      --quiet: #5f6065;
      --meta-label: #9a9aa0;
      --sep: #b0b0b5;
      --card-border: rgba(0, 0, 0, 0.10);
      --card-bg: linear-gradient(180deg, rgba(255, 255, 255, 0.96), rgba(250, 250, 252, 0.94));
      --card-shadow: 0 18px 46px rgba(0, 0, 0, 0.12), 0 1px 0 rgba(255, 255, 255, 0.80) inset;
      --ambient: rgba(255, 255, 255, 0.88);
      --pill-border: rgba(0, 0, 0, 0.08);
      --eyebrow-bg: rgba(255, 255, 255, 0.72);
      --badge-text: #4f5866;
      --badge-bg: rgba(255, 255, 255, 0.78);
      --badge-dot: #8e8e93;
      --badge-dot-ring: rgba(142, 142, 147, 0.12);
      --success-text: #24663f;
      --success-bg: rgba(52, 199, 89, 0.11);
      --success-chip-bg: rgba(52, 199, 89, 0.10);
      --success-border: rgba(52, 199, 89, 0.22);
      --success-dot: #34c759;
      --success-ring: rgba(52, 199, 89, 0.14);
      --error-text: #9f2d2f;
      --error-bg: rgba(255, 59, 48, 0.10);
      --error-chip-bg: rgba(255, 59, 48, 0.09);
      --error-border: rgba(255, 59, 48, 0.22);
      --error-dot: #ff3b30;
      --error-ring: rgba(255, 59, 48, 0.13);
      --warning-text: #8a5a00;
      --warning-bg: rgba(255, 204, 0, 0.14);
      --warning-chip-bg: rgba(255, 204, 0, 0.13);
      --warning-border: rgba(255, 204, 0, 0.30);
      --warning-dot: #ffcc00;
      --warning-ring: rgba(255, 204, 0, 0.16);
      --soft-border: rgba(0, 0, 0, 0.07);
      --summary-bg: rgba(255, 255, 255, 0.64);
      --code-border: rgba(60, 60, 67, 0.14);
      --code-text: #34343a;
      --code-bg: rgba(118, 118, 128, 0.10);
      --md-text: #2c2c2e;
      --md-bg: rgba(255, 255, 255, 0.72);
      --link: #315f91;
      --link-underline: rgba(49, 95, 145, 0.35);
      --strong: #202124;
      --code-block-text: #2f343b;
      --code-block-bg: #f2f4f7;
      --panel-border: rgba(0, 0, 0, 0.08);
      --panel-bg: rgba(255, 255, 255, 0.74);
      --divider: rgba(60, 60, 67, 0.12);
      --head-bg: rgba(245, 245, 247, 0.55);
      --summary-head-bg: rgba(245, 245, 247, 0.52);
      --wait-border: rgba(181, 113, 72, 0.18);
      --wait-text: #744f39;
      --wait-bg: linear-gradient(135deg, rgba(252, 237, 224, 0.82), rgba(247, 239, 244, 0.76));
      --wait-detail: #806858;
      --chip-border: rgba(142, 142, 147, 0.20);
      --chip-bg: rgba(255, 255, 255, 0.78);
      --notice-border: rgba(142, 142, 147, 0.34);
      --notice-bg: rgba(245, 245, 247, 0.56);
      --item-border: rgba(60, 60, 67, 0.13);
      --item-bg: rgba(255, 255, 255, 0.88);
      --item-shadow: 0 2px 8px rgba(0, 0, 0, 0.025);
      --depth-line: rgba(65, 108, 157, 0.42);
      --depth-connector: rgba(65, 108, 157, 0.34);
      --status-chip-border: rgba(142, 142, 147, 0.22);
      --status-chip-bg: rgba(245, 245, 247, 0.78);
      --parallel-border: rgba(65, 108, 157, 0.40);
      --parallel-text: #416c9d;
      --parallel-bg: #f2f6fb;
      --metrics-bg: rgba(255, 255, 255, 0.82);
      --action-border: #ece7d6;
      --action-bg: #ffffff;
      --band: #ffd23f;
      --band-text: #1d1d1f;
      --band-muted: #3d3200;
      --action-meta: #4b505a;
      --action-sep: #b5b9c0;
      --block-bg: #f4f4f1;
      --block-title: #6b5300;
      --option-bg: #ffffff;
      --option-rec-bg: #fff1bf;
      --number-bg: #e7e7e2;
      --rec-number-text: #ffd23f;
      --rec-number-bg: #1d1d1f;
      --option-tag: #7a5c00;
      --action-detail: #2e3239;
      --action-label: #6b707a;
      --multi-text: #24578a;
      --multi-bg: #e7f0fb;
      --multi-border: rgba(36, 87, 138, 0.28);
      --multi-box-border: rgba(36, 87, 138, 0.34);
    }

    :root[data-theme="dark"] {
      --page: #18191c;
      --text: #e6e6e8;
      --title: #f0f0f2;
      --text-body: #d6d6da;
      --muted: #a1a1a8;
      --faint: #8e8e95;
      --quiet: #b4b4ba;
      --meta-label: #8c8c93;
      --sep: #5c5c62;
      --card-border: rgba(255, 255, 255, 0.10);
      --card-bg: #171717;
      --card-shadow: 0 18px 46px rgba(0, 0, 0, 0.36), 0 1px 0 rgba(255, 255, 255, 0.04) inset;
      --ambient: rgba(255, 255, 255, 0.05);
      --pill-border: rgba(255, 255, 255, 0.10);
      --eyebrow-bg: rgba(255, 255, 255, 0.04);
      --badge-text: #b8bdc6;
      --badge-bg: rgba(255, 255, 255, 0.06);
      --badge-dot: #8e8e93;
      --badge-dot-ring: rgba(142, 142, 147, 0.20);
      --success-text: #6fbf8a;
      --success-bg: rgba(52, 199, 89, 0.14);
      --success-chip-bg: rgba(52, 199, 89, 0.12);
      --success-border: rgba(52, 199, 89, 0.32);
      --success-dot: #34c759;
      --success-ring: rgba(52, 199, 89, 0.22);
      --error-text: #e0726d;
      --error-bg: rgba(255, 59, 48, 0.14);
      --error-chip-bg: rgba(255, 59, 48, 0.12);
      --error-border: rgba(255, 69, 58, 0.34);
      --error-dot: #ff453a;
      --error-ring: rgba(255, 69, 58, 0.22);
      --warning-text: #e6b84a;
      --warning-bg: rgba(255, 204, 0, 0.12);
      --warning-chip-bg: rgba(255, 204, 0, 0.11);
      --warning-border: rgba(255, 204, 0, 0.30);
      --warning-dot: #ffcc00;
      --warning-ring: rgba(255, 204, 0, 0.20);
      --soft-border: rgba(255, 255, 255, 0.07);
      --summary-bg: rgba(255, 255, 255, 0.03);
      --code-border: rgba(255, 255, 255, 0.12);
      --code-text: #e2e2e6;
      --code-bg: rgba(118, 118, 128, 0.24);
      --md-text: #d6d6da;
      --md-bg: rgba(255, 255, 255, 0.03);
      --link: #8db7e6;
      --link-underline: rgba(141, 183, 230, 0.40);
      --strong: #f0f0f2;
      --code-block-text: #d6dae0;
      --code-block-bg: #1f2125;
      --panel-border: rgba(255, 255, 255, 0.08);
      --panel-bg: #171717;
      --divider: rgba(255, 255, 255, 0.07);
      --head-bg: #1c1c1d;
      --summary-head-bg: #1c1c1d;
      --wait-border: rgba(217, 149, 87, 0.26);
      --wait-text: #e8bf9c;
      --wait-bg: linear-gradient(135deg, rgba(217, 149, 87, 0.14), rgba(185, 130, 165, 0.10));
      --wait-detail: #c9a68c;
      --chip-border: rgba(255, 255, 255, 0.10);
      --chip-bg: rgba(255, 255, 255, 0.05);
      --notice-border: rgba(255, 255, 255, 0.18);
      --notice-bg: rgba(255, 255, 255, 0.03);
      --item-border: rgba(255, 255, 255, 0.08);
      --item-bg: #1c1c1d;
      --item-shadow: 0 2px 8px rgba(0, 0, 0, 0.20);
      --depth-line: rgba(120, 160, 210, 0.50);
      --depth-connector: rgba(120, 160, 210, 0.40);
      --status-chip-border: rgba(255, 255, 255, 0.12);
      --status-chip-bg: rgba(255, 255, 255, 0.06);
      --parallel-border: rgba(120, 160, 210, 0.45);
      --parallel-text: #94b8e0;
      --parallel-bg: rgba(65, 108, 157, 0.18);
      --metrics-bg: #1c1c1d;
      --action-border: #2e2b22;
      --action-bg: #171717;
      --band: #ffd23f;
      --band-text: #1d1d1f;
      --band-muted: #3d3200;
      --action-meta: #aeb2ba;
      --action-sep: #5a5e66;
      --block-bg: #1c1c1d;
      --block-title: #e0bc52;
      --option-bg: #252527;
      --option-rec-bg: #2b2004;
      --number-bg: #333336;
      --rec-number-text: #1d1d1f;
      --rec-number-bg: #ffd23f;
      --option-tag: #f0c445;
      --action-detail: #c9cdd3;
      --action-label: #9a9ea7;
      --multi-text: #9bc3f2;
      --multi-bg: rgba(58, 114, 178, 0.24);
      --multi-border: rgba(138, 184, 238, 0.38);
      --multi-box-border: rgba(138, 184, 238, 0.42);
    }

    * {
      box-sizing: border-box;
    }

    html,
    body {
      margin: 0;
      padding: 0;
      width: fit-content;
      min-width: 0;
      min-height: 0;
      height: auto;
      color: var(--text);
      background: var(--page);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    }

    body {
      padding: 16px;
      display: block;
      overflow-x: hidden;
    }

    .card {
      position: relative;
      width: 780px;
      max-width: 780px;
      overflow: hidden;
      border: 1px solid var(--card-border);
      border-radius: 22px;
      background: var(--card-bg);
      box-shadow: var(--card-shadow);
    }

    .card-inner {
      position: relative;
      padding: 28px 32px 24px;
    }

    .ambient-line {
      position: absolute;
      left: 0;
      right: 0;
      top: 0;
      height: 1px;
      background: var(--ambient);
    }

    .topbar {
      display: table;
      width: 100%;
      margin-bottom: 18px;
    }

    .source-wrap,
    .status-wrap {
      display: table-cell;
      vertical-align: top;
    }

    .status-wrap {
      text-align: right;
    }

    .eyebrow {
      display: inline-block;
      max-width: 520px;
      padding: 5px 10px;
      border: 1px solid var(--pill-border);
      border-radius: 999px;
      color: var(--muted);
      background: var(--eyebrow-bg);
      font-size: 17px;
      font-weight: 500;
      line-height: 1.3;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .status-badge {
      position: relative;
      display: inline-block;
      min-width: 0;
      padding: 5px 11px 5px 24px;
      border: 1px solid var(--pill-border);
      border-radius: 999px;
      color: var(--badge-text);
      background: var(--badge-bg);
      font-size: 17px;
      font-weight: 600;
      line-height: 1.3;
      text-align: center;
      overflow-wrap: anywhere;
    }

    .status-badge:before {
      content: "";
      position: absolute;
      left: 10px;
      top: 50%;
      width: 8px;
      height: 8px;
      margin-top: -4px;
      border-radius: 50%;
      background: var(--badge-dot);
      box-shadow: 0 0 0 2px var(--badge-dot-ring);
    }

    .status-success {
      color: var(--success-text);
      background: var(--success-bg);
      border-color: var(--success-border);
    }

    .status-success:before {
      background: var(--success-dot);
      box-shadow: 0 0 0 2px var(--success-ring);
    }

    .status-error {
      color: var(--error-text);
      background: var(--error-bg);
      border-color: var(--error-border);
    }

    .status-error:before {
      background: var(--error-dot);
      box-shadow: 0 0 0 2px var(--error-ring);
    }

    .status-warning {
      color: var(--warning-text);
      background: var(--warning-bg);
      border-color: var(--warning-border);
    }

    .status-warning:before {
      background: var(--warning-dot);
      box-shadow: 0 0 0 2px var(--warning-ring);
    }

    h1 {
      margin: 0;
      color: var(--title);
      font-size: 34px;
      font-weight: 700;
      line-height: 1.18;
      letter-spacing: -0.02em;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .summary {
      margin-top: 14px;
      padding: 14px 16px;
      border: 1px solid var(--soft-border);
      border-radius: 14px;
      color: var(--text-body);
      background: var(--summary-bg);
      font-size: 21px;
      line-height: 1.48;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .summary code,
    .field-value code,
    .markdown-body code,
    .action-card code {
      padding: 0.08em 0.34em;
      border: 1px solid var(--code-border);
      border-radius: 6px;
      color: var(--code-text);
      background: var(--code-bg);
      font-family: "SFMono-Regular", Consolas, "Liberation Mono", "PingFang SC", monospace;
      font-size: 0.88em;
      line-height: inherit;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      word-break: break-all;
      -webkit-box-decoration-break: clone;
      box-decoration-break: clone;
    }

    .markdown-body {
      margin-top: 16px;
      padding: 18px 20px;
      border: 1px solid var(--soft-border);
      border-radius: 16px;
      color: var(--md-text);
      background: var(--md-bg);
      font-size: 19px;
      line-height: 1.58;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .markdown-body > :first-child { margin-top: 0; }
    .markdown-body > :last-child { margin-bottom: 0; }
    .markdown-body .md-heading { margin: 1.1em 0 0.45em; color: var(--title); line-height: 1.25; }
    .markdown-body h1.md-heading { font-size: 27px; }
    .markdown-body h2.md-heading { font-size: 24px; }
    .markdown-body h3.md-heading { font-size: 21px; }
    .markdown-body h4.md-heading,
    .markdown-body h5.md-heading,
    .markdown-body h6.md-heading { font-size: 19px; }
    {% if event.md_layout|default(none) %}
    {% set layout = event.md_layout %}
    .md-window { overflow: hidden; }
    {% if layout.height is not none %}
    .md-window { height: {{ layout.height|int }}px; }
    .md-flow { height: {{ layout.column_height|int }}px; }
    {% endif %}
    .md-flow {
      column-count: 1;
      width: {{ layout.column_width|int }}px;
      column-gap: {{ layout.column_gap|int }}px;
      column-fill: auto;
      transform: translateX(-{{ layout.offset|int }}px);
      transform-origin: top left;
    }
    .md-flow :is(.md-heading, p, li, pre) { break-inside: avoid; }
    .md-flow .md-heading { break-after: avoid; }
    .md-flow ol.md-list { list-style-position: inside; padding-left: 0; }
    .md-flow > :first-child { margin-top: 0; }
    .md-flow > :last-child { margin-bottom: 0; }
    .markdown-body .md-flow pre.md-code-block { overflow: visible; }
    {% if layout.probe %}
    body { padding: 0; }
    .markdown-body.md-window {
      visibility: hidden;
      margin: 0;
      padding: 0;
      border: 0;
      border-radius: 0;
      width: {{ layout.probe_width|int }}px;
      height: {{ layout.probe_height|int }}px;
    }
    .md-flow { transform: translateY(8px) scale(0.03125, 0.125); }
    /* Zero-height marker: measuring must not add a line or force a new column. */
    .md-flow::after {
      content: "";
      display: block;
      visibility: visible;
      height: 0;
      margin: 0 16px;
      box-shadow: 0 -16px 0 16px lime;
    }
    {% endif %}
    {% endif %}
    .markdown-body .md-paragraph { margin: 0.75em 0; white-space: normal; }
    .markdown-body .md-list { margin: 0.7em 0; padding-left: 1.55em; }
    .markdown-body .md-list li + li { margin-top: 0.28em; }
    .markdown-body a { color: var(--link); text-decoration: underline; text-decoration-color: var(--link-underline); text-underline-offset: 0.16em; }
    .markdown-body strong { color: var(--strong); font-weight: 750; }
    .markdown-body .md-code-block {
      margin: 0.9em 0;
      padding: 14px 16px;
      overflow: hidden;
      border: 1px solid var(--code-border);
      border-radius: 12px;
      color: var(--code-block-text);
      background: var(--code-block-bg);
      font-family: "SFMono-Regular", Consolas, "Liberation Mono", "PingFang SC", monospace;
      font-size: 16px;
      line-height: 1.48;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .markdown-body .md-code-block code {
      padding: 0;
      border: 0;
      border-radius: 0;
      background: transparent;
      font-size: inherit;
    }

    .section-label {
      margin: 22px 0 8px;
      color: var(--faint);
      font-size: 14px;
      font-weight: 700;
      letter-spacing: 0.12em;
    }

    .fields {
      margin: 0;
      padding: 0;
      list-style: none;
      border: 1px solid var(--panel-border);
      border-radius: 16px;
      background: var(--panel-bg);
      overflow: hidden;
    }

    .field {
      display: table;
      width: 100%;
      border-top: 1px solid var(--divider);
    }

    .field:first-child {
      border-top: 0;
    }

    .field-name,
    .field-value {
      display: table-cell;
      vertical-align: top;
      padding: 12px 16px;
      font-size: 19px;
      line-height: 1.42;
    }

    .field-name {
      width: 190px;
      color: var(--muted);
      font-weight: 600;
      background: var(--head-bg);
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .field-name-secondary,
    .field-value-secondary {
      color: var(--faint);
      font-size: 16px;
      font-weight: 500;
    }

    .field-value {
      color: var(--text);
      overflow-wrap: anywhere;
      word-break: break-word;
      white-space: pre-wrap;
    }

    .empty-fields {
      padding: 14px 16px;
      color: var(--faint);
      font-size: 18px;
      line-height: 1.45;
    }

    .subagent-panel {
      overflow: hidden;
      border: 1px solid var(--panel-border);
      border-radius: 16px;
      background: var(--panel-bg);
    }

    .subagent-summary {
      padding: 14px 16px;
      border-bottom: 1px solid var(--divider);
      background: var(--summary-head-bg);
    }

    .subagent-summary-main {
      color: var(--text);
      font-size: 18px;
      font-weight: 700;
      line-height: 1.4;
    }

    .subagent-summary-meta {
      margin-top: 4px;
      color: var(--muted);
      font-size: 15px;
      line-height: 1.45;
    }

    .user-wait-summary {
      margin-top: 10px;
      padding: 9px 11px;
      border: 1px solid var(--wait-border);
      border-radius: 11px;
      color: var(--wait-text);
      background: var(--wait-bg);
    }

    .user-wait-summary-main {
      font-size: 15px;
      font-weight: 750;
      line-height: 1.4;
    }

    .user-wait-summary-detail {
      margin-top: 2px;
      color: var(--wait-detail);
      font-size: 13px;
      line-height: 1.4;
      overflow-wrap: anywhere;
    }

    .subagent-flags {
      margin-top: 8px;
    }

    .subagent-flag,
    .subagent-status,
    .subagent-parallel {
      display: inline-block;
      border-radius: 999px;
      font-weight: 700;
      line-height: 1.25;
    }

    .subagent-flag {
      margin: 0 6px 4px 0;
      padding: 3px 8px;
      border: 1px solid var(--chip-border);
      color: var(--muted);
      background: var(--chip-bg);
      font-size: 13px;
    }

    .subagent-notice {
      margin: 12px 14px 0;
      padding: 10px 12px;
      border: 1px dashed var(--notice-border);
      border-radius: 11px;
      color: var(--quiet);
      background: var(--notice-bg);
      font-size: 14px;
      line-height: 1.45;
    }

    .subagent-list {
      margin: 0;
      padding: 8px 14px 12px;
      list-style: none;
    }

    .subagent-item {
      position: relative;
      margin-top: 8px;
      padding: 11px 12px;
      border: 1px solid var(--item-border);
      border-radius: 12px;
      background: var(--item-bg);
      box-shadow: var(--item-shadow);
    }

    .subagent-item.depth-2,
    .subagent-item.depth-3,
    .subagent-item.depth-4 {
      border-left-width: 3px;
      border-left-color: var(--depth-line);
    }

    .subagent-item.depth-2 {
      margin-left: 18px;
    }

    .subagent-item.depth-3 {
      margin-left: 36px;
    }

    .subagent-item.depth-4 {
      margin-left: 54px;
    }

    .subagent-item.depth-2:before,
    .subagent-item.depth-3:before,
    .subagent-item.depth-4:before {
      content: "";
      position: absolute;
      top: 50%;
      right: 100%;
      width: 14px;
      border-top: 1px solid var(--depth-connector);
    }

    .subagent-item-head {
      display: table;
      width: 100%;
    }

    .subagent-name-wrap,
    .subagent-state-wrap {
      display: table-cell;
      vertical-align: top;
    }

    .subagent-state-wrap {
      width: 1%;
      padding-left: 12px;
      white-space: nowrap;
      text-align: right;
    }

    .subagent-name {
      color: var(--text);
      font-size: 17px;
      font-weight: 700;
      line-height: 1.35;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .subagent-agent {
      margin-top: 2px;
      color: var(--faint);
      font-size: 14px;
      line-height: 1.35;
      overflow-wrap: anywhere;
    }

    .subagent-status {
      padding: 3px 8px;
      border: 1px solid var(--status-chip-border);
      color: var(--quiet);
      background: var(--status-chip-bg);
      font-size: 13px;
    }

    .subagent-status.completed {
      color: var(--success-text);
      border-color: var(--success-border);
      background: var(--success-chip-bg);
    }

    .subagent-status.failed {
      color: var(--error-text);
      border-color: var(--error-border);
      background: var(--error-chip-bg);
    }

    .subagent-status.running, .subagent-status.continued {
      color: var(--warning-text);
      border-color: var(--warning-border);
      background: var(--warning-chip-bg);
    }

    .subagent-item-meta {
      margin-top: 7px;
      color: var(--muted);
      font-size: 14px;
      line-height: 1.4;
    }

    .subagent-item-meta span + span:before {
      content: " · ";
      color: var(--sep);
    }

    .subagent-parallel {
      margin-left: 7px;
      padding: 2px 7px;
      border: 1px dashed var(--parallel-border);
      color: var(--parallel-text);
      background: var(--parallel-bg);
      font-size: 12px;
    }

    .subagent-more {
      padding: 4px 14px 14px;
      color: var(--muted);
      font-size: 14px;
      font-weight: 600;
      text-align: center;
    }

    .subagent-complex {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      width: calc(100% - 28px);
      margin: 12px 14px 14px;
      overflow: hidden;
      border: 1px solid var(--divider);
      border-radius: 12px;
      background: var(--metrics-bg);
    }

    .subagent-metric {
      grid-column: span 2;
      min-width: 0;
      padding: 11px 8px;
      border-left: 1px solid var(--divider);
      text-align: center;
    }

    .subagent-metric:nth-child(4),
    .subagent-metric:nth-child(5),
    .subagent-metric:nth-child(6) {
      border-top: 1px solid var(--divider);
    }

    .subagent-metric:first-child,
    .subagent-metric:nth-child(4) {
      border-left: 0;
    }

    .subagent-metric-value {
      display: block;
      color: var(--text);
      font-size: 18px;
      font-weight: 750;
      line-height: 1.25;
    }

    .subagent-metric-label {
      display: block;
      margin-top: 3px;
      color: var(--faint);
      font-size: 12px;
      line-height: 1.3;
      overflow-wrap: anywhere;
    }

    .meta {
      display: table;
      width: 100%;
      margin-top: 16px;
      padding-top: 14px;
      border-top: 1px solid var(--divider);
      color: var(--muted);
      font-size: 15px;
      line-height: 1.45;
    }

    .meta-item {
      display: table-cell;
      width: 50%;
      vertical-align: top;
      overflow-wrap: anywhere;
      word-break: break-word;
    }

    .meta-item + .meta-item {
      text-align: right;
      padding-left: 24px;
    }

    .meta-label {
      color: var(--meta-label);
    }

    .action-card {
      width: 780px;
      max-width: 780px;
      overflow: hidden;
      border: 2px solid var(--action-border);
      border-radius: 20px;
      background: var(--action-bg);
    }

    .action-band {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 24px;
      padding: 22px 32px 20px;
      background: var(--band);
    }

    .attention-urgent {
      --action-border: #a31932;
      --band: #b51d36;
      --band-text: #fff;
      --band-muted: #fff;
    }
    [data-theme="dark"] .attention-urgent {
      --action-border: #a43745;
      --band: #ff8088;
      --band-text: #26090e;
      --band-muted: #26090e;
    }
    .action-headline { color: var(--band-text); font-size: 30px; font-weight: 800; line-height: 1.25; letter-spacing: -0.01em; }
    .action-elapsed { flex: none; color: var(--band-muted); font-size: 22px; font-weight: 600; }
    .action-body { padding: 26px 32px 28px; }
    .action-body h1 { font-size: 28px; line-height: 1.32; font-weight: 750; letter-spacing: -0.01em; }
    .action-meta { margin: 10px 0 0; color: var(--action-meta); font-size: 19px; line-height: 1.5; overflow-wrap: anywhere; }
    .action-meta-sep { padding: 0 8px; color: var(--action-sep); }
    .action-block { margin-top: 24px; padding: 24px; border-radius: 16px; background: var(--block-bg); }
    .action-block + .action-block { margin-top: 14px; }
    .action-block-title { margin-bottom: 6px; color: var(--block-title); font-size: 19px; font-weight: 700; line-height: 1.4; overflow-wrap: anywhere; }
    .action-block-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
    .action-multi-badge {
      display: inline-flex;
      align-items: center;
      padding: 2px 10px;
      border: 1px solid var(--multi-border);
      border-radius: 999px;
      background: var(--multi-bg);
      color: var(--multi-text);
      font-size: 16px;
      font-weight: 800;
      line-height: 1.35;
      letter-spacing: 0.01em;
    }
    .action-block-text { margin: 0; font-size: 25px; font-weight: 700; line-height: 1.42; overflow-wrap: anywhere; word-break: break-word; white-space: pre-wrap; }
    .action-options { margin: 16px 0 0; padding: 0; list-style: none; }
    .action-option { display: flex; gap: 14px; padding: 16px 18px; border-radius: 12px; background: var(--option-bg); }
    .action-option + .action-option { margin-top: 10px; }
    .action-option-recommended { background: var(--option-rec-bg); }
    .action-option-number {
      flex: none;
      width: 34px;
      height: 34px;
      border-radius: 50%;
      background: var(--number-bg);
      font-size: 19px;
      font-weight: 800;
      line-height: 34px;
      text-align: center;
    }
    .action-option-recommended .action-option-number { color: var(--rec-number-text); background: var(--rec-number-bg); }
    .action-options-multi .action-option-number {
      border-radius: 9px;
      border: 1.5px solid var(--multi-box-border);
      line-height: 31px;
    }
    .action-options-multi .action-option-recommended .action-option-number { border-color: transparent; }
    .action-option-main { min-width: 0; }
    .action-option-label { font-size: 22px; font-weight: 700; line-height: 1.42; overflow-wrap: anywhere; }
    .action-option-tag { margin-left: 10px; color: var(--option-tag); font-size: 18px; font-weight: 800; }
    .action-option-description,
    .action-detail { margin-top: 4px; color: var(--action-detail); font-size: 19px; line-height: 1.55; overflow-wrap: anywhere; word-break: break-word; white-space: pre-wrap; }
    .action-detail-label,
    .action-extra-label { color: var(--action-label); font-weight: 600; }
    .action-extras { margin: 20px 0 0; padding: 0; list-style: none; color: var(--action-detail); font-size: 18px; line-height: 1.55; }
    .action-extras li { overflow-wrap: anywhere; word-break: break-word; white-space: pre-wrap; }
    .action-footer { margin: 22px 0 0; color: var(--action-label); font-size: 16px; }
    {% if event.compact|default(false) %}
    .action-band { padding: 12px 24px; }
    .action-body, .card-inner { padding: 16px 24px; }
    .action-meta { margin-top: 4px; }
    .action-block, .action-block + .action-block { margin-top: 12px; padding: 12px 16px; }
    .action-options, .action-footer, .action-extras { margin-top: 10px; }
    .action-option { padding: 8px 12px; }
    .action-option + .action-option { margin-top: 6px; }
    .action-option-tag { white-space: nowrap; }
    .action-extras { display: flex; flex-wrap: wrap; column-gap: 20px; }
    .action-extras li, .action-block-head span { min-width: 0; }
    .topbar { margin-bottom: 8px; }
    .section-label { margin-top: 12px; }
    .field { table-layout: fixed; }
    .fields { margin-top: 12px; }
    .field-name, .field-value { padding: 5px 12px; }
    .field-name { width: 156px; }
    .meta { margin-top: 10px; padding-top: 8px; }
    .page-number { font-variant-numeric: tabular-nums; font-weight: 600; font-size: 19px; }
    .action-band .page-number { color: var(--band-muted); }
    .topbar .page-number { padding-left: 16px; color: var(--muted); }
    {% endif %}
  </style>
</head>
<body>
  {% set title = event.title|default('Webhook 通知', true) %}
  {% set source = event.source|default('AstrBot', true) %}
  {% set status = event.status|default('info', true)|string %}
  {% set status_display = event.status_display|default(status, true)|string %}
  {% set status_text = status|lower %}
  {% set status_tone = 'default' %}
  {% if status_text in ['success', 'ok', 'succeeded', 'completed', '成功', '完成', '已完成'] %}
    {% set status_tone = 'success' %}
  {% elif status_text in ['error', 'failed', 'fail', '错误', '失败', '异常'] %}
    {% set status_tone = 'error' %}
  {% elif status_text in ['warning', 'warn', 'action_required', '警告', '告警'] %}
    {% set status_tone = 'warning' %}
  {% endif %}
  {% set summary = event.summary|default('', true) %}
  {% set generated_time = event.generated_at|default('', true) %}
  {% set event_time = event.event_time|default(event.emitted_at|default('', true), true) %}

  {% set action = event.action_view|default(none) %}
  {% if layout is defined and layout.probe %}
  <main class="markdown-body md-window"><div class="md-flow">{{ event.markdown_html }}</div></main>
  {% elif action %}
  <main class="action-card{% if action.urgent|default(false) %} attention-urgent{% endif %}">
    <div class="action-band">
      <div class="action-headline">{% if action.urgent|default(false) %}紧急 · {% endif %}{{ action.headline|e }}</div>
      {% if action.progress|default('') %}<div class="action-elapsed">{{ action.progress|e }}</div>
      {% elif action.elapsed %}<div class="action-elapsed">已运行 {{ action.elapsed|e }}</div>{% endif %}
      {% if event.page_label|default('') %}<span class="page-number">{{ event.page_label|e }}</span>{% endif %}
    </div>
    <div class="action-body">
      <h1>{{ action.session|e }}</h1>
      {% if action.meta %}
      <p class="action-meta">{% for item in action.meta %}{% if not loop.first %}<span class="action-meta-sep">·</span>{% endif %}{{ item|e }}{% endfor %}</p>
      {% endif %}
      {% for block in action.blocks %}
      <section class="action-block">
        {% if block.title and block.multi %}<div class="action-block-title action-block-head"><span>{{ block.title|e }}</span><span class="action-multi-badge">可多选</span></div>{% elif block.title %}<div class="action-block-title">{{ block.title|e }}</div>{% elif block.multi %}<div class="action-block-title action-block-head"><span class="action-multi-badge">可多选</span></div>{% endif %}
        {% if block.text %}<p class="action-block-text">{{ block.text|inline_code }}</p>{% endif %}
        {% for detail in block.details %}
        <div class="action-detail"><span class="action-detail-label">{{ detail.label|e }}：</span>{{ detail.value|inline_code }}</div>
        {% endfor %}
        {% if block.options %}
        <ol class="action-options{% if block.multi %} action-options-multi{% endif %}">
          {% for option in block.options %}
          <li class="action-option{% if option.recommended %} action-option-recommended{% endif %}">
            <div class="action-option-number">{{ loop.index + block.offset|default(0) }}</div>
            <div class="action-option-main">
              <div class="action-option-label">{{ option.label|inline_code }}{% if option.recommended %}<span class="action-option-tag">推荐</span>{% endif %}</div>
              {% if option.description %}<div class="action-option-description">{{ option.description|inline_code }}</div>{% endif %}
            </div>
          </li>
          {% endfor %}
        </ol>
        {% endif %}
      </section>
      {% endfor %}
      {% if action.extras %}
      <ul class="action-extras">
        {% for extra in action.extras %}
        <li><span class="action-extra-label">{{ extra.label|e }}：</span>{{ extra.value|inline_code }}</li>
        {% endfor %}
      </ul>
      {% endif %}
      <p class="action-footer">{{ source|e }} · {{ event_time|default('未提供', true)|e }}</p>
    </div>
  </main>
  {% else %}
  <main class="card">
    <div class="ambient-line"></div>
    <div class="card-inner">
      <div class="topbar">
        <div class="source-wrap">
          <span class="eyebrow">来源：{{ source|e }}</span>
          {% if event.page_label|default('') %}<span class="page-number">{{ event.session_hint|default('')|e }}　{{ event.page_label|e }}</span>{% endif %}
        </div>
        <div class="status-wrap">
          <span class="status-badge status-{{ status_tone }}">{{ status_display|e }}</span>
        </div>
      </div>

      <h1>{{ title|e }}</h1>

      {% if event.provider == 'markdown' and event.markdown_html|default('', true) %}
      <section class="markdown-body">{% if event.md_layout|default(none) %}<div class="md-window"><div class="md-flow">{{ event.markdown_html }}</div></div>{% else %}{{ event.markdown_html }}{% endif %}</section>
      {% elif summary|string|trim %}
      <div class="summary">{{ summary|inline_code }}</div>
      {% endif %}

      {% if event.provider != 'markdown' and (event.fields or not event.page_label|default('')) %}
      {% if not event.compact|default(false) %}<div class="section-label">详细信息</div>{% endif %}
      <ul class="fields">
        {% set visible_count = namespace(value=0) %}
        {% if event.fields %}
          {% if event.fields is mapping %}
            {% for field_name, field_value in event.fields.items() %}
              {% set safe_name = field_name|string %}
              {% set safe_key = safe_name|lower %}
              {% set safe_value = field_value if field_value is not none else '' %}
              {% if 'token' not in safe_key and 'raw' not in safe_key and 'prompt' not in safe_key %}
                {% set visible_count.value = visible_count.value + 1 %}
        <li class="field">
          <div class="field-name">{{ safe_name|e }}</div>
          <div class="field-value">{{ safe_value|inline_code }}</div>
        </li>
              {% endif %}
            {% endfor %}
          {% else %}
            {% for field in event.fields %}
              {% set safe_name = field.label|default(field.name|default(field.key|default('字段', true), true), true)|string %}
              {% set safe_value = field.value|default('') %}
              {% if safe_value is none %}
                {% set safe_value = '' %}
              {% endif %}
              {% set safe_key = safe_name|lower %}
              {% if 'token' not in safe_key and 'raw' not in safe_key and 'prompt' not in safe_key %}
                {% set visible_count.value = visible_count.value + 1 %}
        <li class="field">
          <div class="field-name{% if field.secondary %} field-name-secondary{% endif %}">{{ safe_name|e }}</div>
          <div class="field-value{% if field.secondary %} field-value-secondary{% endif %}">{{ safe_value|inline_code }}</div>
        </li>
              {% endif %}
            {% endfor %}
          {% endif %}
        {% endif %}
        {% if visible_count.value == 0 %}
        <li class="empty-fields">暂无可展示字段</li>
        {% endif %}
      </ul>
      {% endif %}

      {% set timeline = event.subagent_timeline_view|default(none) %}
      {% if timeline %}
      <div class="section-label">{{ timeline.section_label|e }}</div>
      <section class="subagent-panel">
        <div class="subagent-summary">
          <div class="subagent-summary-main">{{ timeline.summary_text|e }}</div>
          {% if timeline.timing_summary %}
          <div class="subagent-summary-meta">{{ timeline.timing_summary|e }}</div>
          {% endif %}
          {% if timeline.wait_visible %}
          <div class="user-wait-summary">
            <div class="user-wait-summary-main">{{ timeline.wait_summary_text|e }}</div>
            {% if timeline.wait_summary_detail %}<div class="user-wait-summary-detail">{{ timeline.wait_summary_detail|e }}</div>{% endif %}
          </div>
          {% endif %}
          {% if timeline.flags %}
          <div class="subagent-flags">
            {% for flag in timeline.flags %}<span class="subagent-flag">{{ flag|e }}</span>{% endfor %}
          </div>
          {% endif %}
        </div>

        {% if timeline.notice %}
        <div class="subagent-notice">{{ timeline.notice|e }}</div>
        {% endif %}

        {% if timeline.mode in ['simple', 'degraded'] %}
        <ol class="subagent-list">
          {% for item in timeline.main_items %}
          <li class="subagent-item depth-{{ item.depth_class }}">
            <div class="subagent-item-head">
              <div class="subagent-name-wrap">
                <div class="subagent-name">{{ item.name|e }}{% if item.parallel %}<span class="subagent-parallel">并行</span>{% endif %}</div>
                {% if item.identity %}<div class="subagent-agent">{{ item.identity|e }}</div>{% endif %}
              </div>
              <div class="subagent-state-wrap"><span class="subagent-status {{ item.status_class }}">{{ item.status_symbol|e }} {{ item.status_label|e }}</span></div>
            </div>
            {% if item.meta_labels %}
            <div class="subagent-item-meta">{% for meta in item.meta_labels %}<span>{{ meta|e }}</span>{% endfor %}</div>
            {% endif %}
          </li>
          {% endfor %}
        </ol>
        {% if timeline.main_hidden_count > 0 %}<div class="subagent-more">另有 {{ timeline.main_hidden_count }} 项未展开</div>{% endif %}
        {% elif not timeline.observation_only %}
        <div class="subagent-complex">
          {% for metric in timeline.metrics %}
          <div class="subagent-metric"><span class="subagent-metric-value">{{ metric.value|e }}</span><span class="subagent-metric-label">{{ metric.label|e }}</span></div>
          {% endfor %}
        </div>
        {% endif %}
      </section>
      {% endif %}

      <div class="meta">
        {% if event.provider != 'omp' %}<div class="meta-item"><span class="meta-label">生成时间：</span>{{ generated_time|default('未提供', true)|e }}</div>{% endif %}
        <div class="meta-item"><span class="meta-label">{{ '接收时间' if event.received_at is defined else '事件时间' }}：</span>{{ event.received_at|default(event_time)|default('未提供', true)|e }}</div>
      </div>
    </div>
  </main>
  {% endif %}
</body>
</html>"""

SUBAGENT_TIMELINE_HTML_TEMPLATE = """\
<!doctype html>
<html lang="zh-CN" data-theme="{% if event.theme == 'dark' %}dark{% else %}light{% endif %}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    :root {
      --timeline-page: #eef2f6;
      --timeline-shell: #f8fafc;
      --timeline-axis: #e9eff6;
      --timeline-row-odd: #ffffff;
      --timeline-row-even: #f4f7fa;
      --timeline-plot-odd-top: #f0f5fa;
      --timeline-plot-odd-bottom: #eaf1f7;
      --timeline-plot-even-top: #f5f8fb;
      --timeline-plot-even-bottom: #eef3f8;
      --timeline-border: #cbd5e1;
      --timeline-divider: #d5dee8;
      --timeline-text: #243247;
      --timeline-muted: #607086;
      --timeline-axis-text: #43546a;
      --timeline-completed: #6fae88;
      --timeline-failed: #d9878d;
      --timeline-running: #d8ad55;
      --timeline-unknown: #7f9dbe;
      --wait-question: #d99557;
      --wait-question-border: #ae6b32;
      --wait-permission: #b982a5;
      --wait-permission-border: #8d5c7e;
      --card-border: #d7e0e9;
      --card-bg: #ffffff;
      --card-shadow: 0 18px 46px rgba(62,79,101,.11), 0 1px 0 rgba(255,255,255,.9) inset;
      --card-highlight: rgba(255,255,255,.9);
      --pill-border: rgba(0,0,0,.08);
      --pill-bg: rgba(255,255,255,.76);
      --gray: #6e6e73;
      --faint: #8a8a8e;
      --badge-text: #5f6065;
      --badge-border: rgba(142,142,147,.22);
      --badge-bg: rgba(245,245,247,.78);
      --badge-dot: #8e8e93;
      --session-line: #91a9c1;
      --session-text: #43546a;
      --session-bg: linear-gradient(90deg, rgba(231,238,245,.82), rgba(244,247,250,.44) 72%, transparent);
      --session-icon: #647d97;
      --session-icon-fill: #f4f7fa;
      --session-label: #718198;
      --session-sep: #9aa8b8;
      --overview-border: rgba(60,60,67,.12);
      --overview-bg: rgba(245,245,247,.54);
      --wait-overview-border: rgba(174,107,50,.18);
      --wait-overview-text: #704c37;
      --wait-overview-bg: linear-gradient(135deg, rgba(252,238,225,.88), rgba(247,239,245,.82));
      --wait-overview-detail: #7c6658;
      --timeline-shadow: 0 8px 20px rgba(73,91,115,.08);
      --axis-track-bg: linear-gradient(180deg, #edf3f8, #e4ecf4);
      --gridline: rgba(100,116,139,.13);
      --row-border: rgba(148,163,184,.24);
      --wait-row-border: rgba(148,163,184,.28);
      --wait-row-bg: #fffaf6;
      --wait-cell-bg: linear-gradient(180deg, #fffaf6, #faf4f1);
      --wait-track-bg: linear-gradient(180deg, #faf1e9, #f6edf1);
      --wait-task-line: rgba(174,107,50,.46);
      --wait-kind-border: rgba(118,88,72,.16);
      --wait-kind-text: #775d4d;
      --wait-kind-bg: rgba(255,255,255,.7);
      --wait-track-line: rgba(125,90,75,.09);
      --wait-bar-shadow: 0 2px 5px rgba(112,70,42,.15);
      --question-censored-bg: repeating-linear-gradient(135deg, rgba(217,149,87,.58) 0, rgba(217,149,87,.58) 5px, rgba(255,250,246,.72) 5px, rgba(255,250,246,.72) 9px);
      --permission-censored-bg: repeating-linear-gradient(135deg, rgba(185,130,165,.58) 0, rgba(185,130,165,.58) 5px, rgba(250,244,248,.76) 5px, rgba(250,244,248,.76) 9px);
      --depth-2-line: rgba(84,116,153,.28);
      --depth-3-line: rgba(84,116,153,.35);
      --depth-4-line: rgba(84,116,153,.42);
      --bar-shadow: 0 2px 6px rgba(66,83,105,.16);
      --bar-completed-border: #4d8c69;
      --bar-failed-border: #b85b63;
      --bar-running-border: #b1842e;
      --bar-cancelled-border: #7b8795;
      --bar-cancelled: #a8b3c0;
      --bar-unknown-border: #5f7f9f;
      --bar-partial-bg: repeating-linear-gradient(135deg, #b8c6d6 0, #b8c6d6 6px, #dce4ed 6px, #dce4ed 11px);
      --state-default: #53657a;
      --state-completed: #2f7550;
      --state-failed: #a43e48;
      --state-running: #8a6218;
      --state-unknown: #4b6d90;
      --state-cancelled: #5f6b7a;
      --unlocated-border: #a8b6c7;
      --legend-partial: #cbd6e2;
      --legend-partial-border: #7e8fa3;
      --legend-censored: #f1d9ca;
      --legend-censored-border: #a47457;
      --fold-banner-border: rgba(100,116,139,.24);
      --fold-banner-bg: linear-gradient(90deg, rgba(236,242,248,.92), rgba(251,243,235,.82));
      --fold-banner-text: #33465d;
      --fold-banner-detail: #607086;
      --fold-axis-bg: repeating-linear-gradient(135deg, rgba(174,107,50,.13) 0, rgba(174,107,50,.13) 5px, rgba(255,251,247,.84) 5px, rgba(255,251,247,.84) 10px);
      --fold-axis-border: rgba(174,107,50,.56);
      --fold-axis-tag: #8a5224;
      --fold-axis-time: #4c2f19;
      --fold-track-bg: repeating-linear-gradient(135deg, rgba(100,116,139,.085) 0, rgba(100,116,139,.085) 5px, rgba(255,255,255,.26) 5px, rgba(255,255,255,.26) 10px);
      --fold-wait-track-bg: repeating-linear-gradient(135deg, rgba(174,107,50,.11) 0, rgba(174,107,50,.11) 5px, rgba(255,250,246,.32) 5px, rgba(255,250,246,.32) 10px);
      --fold-track-border: rgba(132,148,168,.52);
      --fold-notch-bg: #fffaf5;
      --fold-notch-border: rgba(142,84,37,.58);
      --fold-notch-text: #7a461d;
    }
    :root[data-theme="dark"] {
      --timeline-page: #18191c;
      --timeline-shell: #1a1b1e;
      --timeline-axis: #202226;
      --timeline-row-odd: #19191b;
      --timeline-row-even: #1d1e21;
      --timeline-plot-odd-top: #1c1f23;
      --timeline-plot-odd-bottom: #1a1d21;
      --timeline-plot-even-top: #202328;
      --timeline-plot-even-bottom: #1e2126;
      --timeline-border: #34373d;
      --timeline-divider: #2c2f34;
      --timeline-text: #e4e6ea;
      --timeline-muted: #9ba4af;
      --timeline-axis-text: #b3bcc7;
      --card-border: #2f3237;
      --card-bg: #171717;
      --card-shadow: 0 18px 46px rgba(0,0,0,.36), 0 1px 0 rgba(255,255,255,.04) inset;
      --card-highlight: rgba(255,255,255,.05);
      --pill-border: rgba(255,255,255,.10);
      --pill-bg: rgba(255,255,255,.04);
      --gray: #a1a1a8;
      --faint: #8e8e95;
      --badge-text: #b4b4ba;
      --badge-border: rgba(255,255,255,.12);
      --badge-bg: rgba(255,255,255,.06);
      --session-line: #56708c;
      --session-text: #bccad9;
      --session-bg: linear-gradient(90deg, rgba(86,112,140,.22), rgba(86,112,140,.08) 72%, transparent);
      --session-icon: #8ea6bf;
      --session-icon-fill: #1c1f23;
      --session-label: #97a5b5;
      --session-sep: #5f6b78;
      --overview-border: rgba(255,255,255,.08);
      --overview-bg: #1c1c1d;
      --wait-overview-border: rgba(217,149,87,.26);
      --wait-overview-text: #e8bf9c;
      --wait-overview-bg: linear-gradient(135deg, rgba(217,149,87,.14), rgba(185,130,165,.10));
      --wait-overview-detail: #c9a68c;
      --timeline-shadow: 0 8px 20px rgba(0,0,0,.28);
      --axis-track-bg: linear-gradient(180deg, #23262b, #202328);
      --gridline: rgba(148,163,184,.12);
      --row-border: rgba(148,163,184,.14);
      --wait-row-border: rgba(148,163,184,.16);
      --wait-row-bg: #201c1a;
      --wait-cell-bg: linear-gradient(180deg, #211d1b, #1f1b1c);
      --wait-track-bg: linear-gradient(180deg, #27201c, #251f22);
      --wait-task-line: rgba(217,149,87,.50);
      --wait-kind-border: rgba(217,149,87,.24);
      --wait-kind-text: #d9bba6;
      --wait-kind-bg: rgba(255,255,255,.05);
      --wait-track-line: rgba(217,149,87,.14);
      --wait-bar-shadow: 0 2px 5px rgba(0,0,0,.30);
      --question-censored-bg: repeating-linear-gradient(135deg, rgba(217,149,87,.62) 0, rgba(217,149,87,.62) 5px, rgba(39,32,28,.72) 5px, rgba(39,32,28,.72) 9px);
      --permission-censored-bg: repeating-linear-gradient(135deg, rgba(185,130,165,.62) 0, rgba(185,130,165,.62) 5px, rgba(37,31,34,.76) 5px, rgba(37,31,34,.76) 9px);
      --depth-2-line: rgba(120,160,210,.34);
      --depth-3-line: rgba(120,160,210,.44);
      --depth-4-line: rgba(120,160,210,.54);
      --bar-shadow: 0 2px 6px rgba(0,0,0,.35);
      --bar-partial-bg: repeating-linear-gradient(135deg, #5d6b7c 0, #5d6b7c 6px, #3a4350 6px, #3a4350 11px);
      --state-default: #a7b4c2;
      --state-completed: #7cc497;
      --state-failed: #e58a90;
      --state-running: #dcb560;
      --state-unknown: #94b3d5;
      --state-cancelled: #a3adb9;
      --unlocated-border: #4a5563;
      --legend-partial: #4a5563;
      --legend-censored: #4a362a;
      --fold-banner-border: rgba(217,149,87,.28);
      --fold-banner-bg: linear-gradient(90deg, rgba(56,69,84,.34), rgba(217,149,87,.14));
      --fold-banner-text: #e6d5c3;
      --fold-banner-detail: #aeb7c2;
      --fold-axis-bg: repeating-linear-gradient(135deg, rgba(217,149,87,.20) 0, rgba(217,149,87,.20) 5px, rgba(31,34,39,.86) 5px, rgba(31,34,39,.86) 10px);
      --fold-axis-border: rgba(217,149,87,.64);
      --fold-axis-tag: #ebb684;
      --fold-axis-time: #f7dfc7;
      --fold-track-bg: repeating-linear-gradient(135deg, rgba(148,163,184,.10) 0, rgba(148,163,184,.10) 5px, rgba(24,26,30,.24) 5px, rgba(24,26,30,.24) 10px);
      --fold-wait-track-bg: repeating-linear-gradient(135deg, rgba(217,149,87,.14) 0, rgba(217,149,87,.14) 5px, rgba(33,28,25,.28) 5px, rgba(33,28,25,.28) 10px);
      --fold-track-border: rgba(148,163,184,.38);
      --fold-notch-bg: #26211e;
      --fold-notch-border: rgba(235,182,132,.68);
      --fold-notch-text: #f3caa2;
    }
    * { box-sizing: border-box; }
    html, body {
      margin: 0;
      padding: 0;
      width: fit-content;
      min-width: 0;
      min-height: 0;
      color: var(--timeline-text);
      background: var(--timeline-page);
      font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    }
    body { padding: 16px; overflow-x: hidden; }
    .card {
      position: relative;
      width: var(--card-width);
      max-width: var(--card-width);
      overflow: hidden;
      border: 1px solid var(--card-border);
      border-radius: 22px;
      background: var(--card-bg);
      box-shadow: var(--card-shadow);
    }
    .card:before {
      content: "";
      position: absolute;
      inset: 0 0 auto;
      height: 1px;
      background: var(--card-highlight);
    }
    .inner { padding: 27px 32px 23px; }
    .topbar { display: table; width: 100%; margin-bottom: 16px; }
    .eyebrow-wrap, .status-wrap { display: table-cell; vertical-align: top; }
    .status-wrap { text-align: right; }
    .eyebrow, .status-badge, .flag {
      display: inline-block;
      border: 1px solid var(--pill-border);
      border-radius: 999px;
      background: var(--pill-bg);
    }
    .eyebrow { padding: 5px 10px; color: var(--gray); font-size: 16px; font-weight: 550; }
    .status-badge {
      position: relative;
      padding: 5px 11px 5px 24px;
      color: var(--badge-text);
      border-color: var(--badge-border);
      background: var(--badge-bg);
      font-size: 16px;
      font-weight: 700;
    }
    .status-badge:before {
      content: "";
      position: absolute;
      left: 10px;
      top: 50%;
      width: 8px;
      height: 8px;
      margin-top: -4px;
      border-radius: 50%;
      background: var(--badge-dot);
    }
    h1 { margin: 0; font-size: 31px; line-height: 1.18; letter-spacing: -.025em; }
    .session-context {
      display: flex;
      align-items: flex-start;
      gap: 9px;
      width: min(1180px, 100%);
      margin-top: 10px;
      padding: 8px 12px 8px 10px;
      border-left: 3px solid var(--session-line);
      border-radius: 4px 11px 11px 4px;
      color: var(--session-text);
      background: var(--session-bg);
    }
    .session-icon {
      position: relative;
      flex: 0 0 17px;
      width: 17px;
      height: 17px;
      margin-top: 2px;
      opacity: .82;
    }
    .session-icon:before, .session-icon:after {
      content: "";
      position: absolute;
      width: 6px;
      height: 6px;
      border: 1.5px solid var(--session-icon);
      border-radius: 50%;
      background: var(--session-icon-fill);
    }
    .session-icon:before { left: 0; top: 1px; }
    .session-icon:after { right: 0; bottom: 1px; }
    .session-icon span {
      position: absolute;
      left: 5px;
      top: 8px;
      width: 8px;
      height: 1.5px;
      background: var(--session-icon);
      transform: rotate(43deg);
      transform-origin: center;
    }
    .session-copy {
      display: -webkit-box;
      min-width: 0;
      max-height: 46.4px;
      overflow: hidden;
      color: var(--session-text);
      font-size: 16px;
      font-weight: 680;
      line-height: 1.45;
      overflow-wrap: anywhere;
      -webkit-box-orient: vertical;
      -webkit-line-clamp: 2;
    }
    .session-label { color: var(--session-label); font-size: 14px; font-weight: 650; }
    .session-separator { color: var(--session-sep); font-weight: 500; }
    .subtitle { margin-top: 8px; color: var(--gray); font-size: 16px; line-height: 1.45; }
    .overview {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      width: 100%;
      margin-top: 16px;
      overflow: hidden;
      border: 1px solid var(--overview-border);
      border-radius: 14px;
      background: var(--overview-bg);
    }
    .metric {
      grid-column: span 2;
      min-width: 0;
      padding: 11px 8px;
      border-left: 1px solid var(--overview-border);
      text-align: center;
    }
    .metric:nth-child(4), .metric:nth-child(5), .metric:nth-child(6) {
      border-top: 1px solid var(--overview-border);
    }
    .metric:first-child, .metric:nth-child(4) { border-left: 0; }
    .metric-value { display: block; font-size: 18px; font-weight: 780; }
    .metric-label { display: block; margin-top: 3px; color: var(--faint); font-size: 12px; line-height: 1.3; overflow-wrap: anywhere; }
    .wait-overview {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 12px;
      align-items: center;
      margin-top: 10px;
      padding: 10px 12px;
      border: 1px solid var(--wait-overview-border);
      border-radius: 12px;
      color: var(--wait-overview-text);
      background: var(--wait-overview-bg);
    }
    .wait-overview-main { min-width: 0; font-size: 14px; font-weight: 780; line-height: 1.4; overflow-wrap: anywhere; }
    .wait-overview-detail { min-width: 0; color: var(--wait-overview-detail); font-size: 12px; line-height: 1.4; text-align: right; overflow-wrap: anywhere; }
    .fold-banner {
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 12px;
      align-items: center;
      margin-top: 8px;
      padding: 8px 12px;
      border: 1px dashed var(--fold-banner-border);
      border-radius: 11px;
      color: var(--fold-banner-text);
      background: var(--fold-banner-bg);
    }
    .fold-banner-main { min-width: 0; font-size: 13px; font-weight: 780; line-height: 1.4; overflow-wrap: anywhere; }
    .fold-banner-mark { display: inline-block; margin-right: 6px; padding: 1px 6px; border: 1px solid var(--fold-axis-border); border-radius: 999px; color: var(--fold-axis-tag); font-size: 11px; font-weight: 800; letter-spacing: .04em; vertical-align: 1px; }
    .fold-banner-detail { min-width: 0; color: var(--fold-banner-detail); font-size: 12px; line-height: 1.4; text-align: right; overflow-wrap: anywhere; }
    .flags { margin-top: 10px; }
    .flag { margin: 0 6px 4px 0; padding: 3px 8px; color: var(--gray); font-size: 12px; font-weight: 700; }
    .section-label { margin: 20px 0 8px; color: var(--faint); font-size: 13px; font-weight: 750; letter-spacing: .12em; }
    .timeline {
      overflow: hidden;
      border: 1px solid var(--timeline-border);
      border-radius: 16px;
      background: var(--timeline-shell);
      box-shadow: var(--timeline-shadow);
    }
    .axis, .row {
      display: grid;
      grid-template-columns: var(--name-column) var(--plot-column) var(--state-column);
    }
    .axis {
      min-height: var(--axis-height);
      color: var(--timeline-axis-text);
      background: var(--timeline-axis);
      font-size: 12px;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
    }
    .axis-name, .axis-state { display: flex; align-items: center; padding: 0 12px; }
    .axis-state { justify-content: flex-end; }
    .axis-track, .track {
      position: relative;
      border-right: 1px solid var(--timeline-divider);
      border-left: 1px solid var(--timeline-divider);
    }
    .axis-track { background: var(--axis-track-bg); }
    .track { overflow: hidden; }
    .tick { position: absolute; bottom: 9px; transform: translateX(-50%); white-space: nowrap; }
    .tick.first { transform: none; }
    .tick.last { transform: translateX(-100%); }
    .gridline {
      position: absolute;
      top: 0;
      bottom: 0;
      width: 1px;
      background: var(--gridline);
    }
    .axis-fold {
      position: absolute;
      top: 0;
      bottom: 0;
      z-index: 2;
      display: flex;
      flex-direction: column;
      justify-content: center;
      align-items: center;
      gap: 2px;
      padding: 2px 3px;
      border-left: 1.5px dashed var(--fold-axis-border);
      border-right: 1.5px dashed var(--fold-axis-border);
      background: var(--fold-axis-bg);
      text-align: center;
      white-space: nowrap;
    }
    .axis-fold-head { color: var(--fold-axis-tag); font-size: 10px; font-weight: 800; line-height: 1.1; letter-spacing: .02em; }
    .axis-fold-slash { margin: 0 2px; opacity: .88; font-weight: 850; }
    .axis-fold-time { color: var(--fold-axis-time); font-size: 11px; font-weight: 800; line-height: 1.15; font-variant-numeric: tabular-nums; }
    .track-fold {
      position: absolute;
      top: 0;
      bottom: 0;
      z-index: 0;
      border-left: 1px dashed var(--fold-track-border);
      border-right: 1px dashed var(--fold-track-border);
      background: var(--fold-track-bg);
    }
    .wait-track .track-fold { background: var(--fold-wait-track-bg); border-color: var(--fold-axis-border); }
    .wait-fold-notch {
      position: absolute;
      top: 50%;
      z-index: 2;
      padding: 0 4px;
      transform: translate(-50%, -50%);
      border: 1px solid var(--fold-notch-border);
      border-radius: 4px;
      color: var(--fold-notch-text);
      background: var(--fold-notch-bg);
      font-size: 9px;
      font-weight: 850;
      line-height: 13px;
      letter-spacing: -.5px;
      pointer-events: none;
    }
    .row {
      min-height: var(--row-min-height);
      border-top: 1px solid var(--row-border);
    }
    .wait-row {
      min-height: 70px;
      border-top: 1px solid var(--wait-row-border);
      background: var(--wait-row-bg);
    }
    .wait-row .task, .wait-row .state { background: var(--wait-cell-bg); }
    .wait-row .track { background: var(--wait-track-bg); }
    .wait-task { display: flex; flex-direction: column; justify-content: center; gap: 6px; border-left-color: var(--wait-task-line); }
    .wait-task-name { font-size: 14px; font-weight: 780; line-height: 1.3; }
    .wait-kind-list { display: flex; flex-wrap: wrap; gap: 5px; }
    .wait-kind {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 7px;
      border: 1px solid var(--wait-kind-border);
      border-radius: 999px;
      color: var(--wait-kind-text);
      background: var(--wait-kind-bg);
      font-size: 10px;
      font-weight: 720;
      white-space: nowrap;
    }
    .wait-kind:before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: var(--wait-question); }
    .wait-kind.permission:before { background: var(--wait-permission); }
    .wait-kind.approval:before, .wait-kind.plan_review:before { background: var(--wait-permission); }
    .wait-kind.background_wait:before { background: var(--timeline-unknown); }
    .wait-track:after {
      content: "";
      position: absolute;
      left: 0;
      right: 0;
      top: 50%;
      height: 1px;
      background: var(--wait-track-line);
    }
    .wait-bar {
      position: absolute;
      z-index: 1;
      height: 13px;
      border: 1px solid var(--wait-question-border);
      border-radius: 6px;
      background: var(--wait-question);
      box-shadow: var(--wait-bar-shadow);
    }
    .wait-bar.ask, .wait-bar.approval, .wait-bar.plan_review, .wait-bar.background_wait { top: 50%; transform: translateY(-50%); }
    .wait-bar.approval, .wait-bar.plan_review { background: var(--wait-permission); border-color: var(--wait-permission-border); }
    .wait-bar.background_wait { background: var(--timeline-unknown); border-color: var(--timeline-unknown); }
    .wait-bar.question { top: 14px; }
    .wait-bar.permission { top: 42px; border-color: var(--wait-permission-border); background: var(--wait-permission); }
    .wait-bar.right-censored, .wait-bar.left-censored {
      border-style: dashed;
      opacity: .82;
      background: var(--question-censored-bg);
    }
    .wait-bar.permission.right-censored, .wait-bar.permission.left-censored {
      background: var(--permission-censored-bg);
    }
    .wait-bar.right-censored:after, .wait-bar.left-censored:before {
      content: "";
      position: absolute;
      top: -4px;
      bottom: -4px;
      width: 2px;
      border-radius: 2px;
      background: currentColor;
    }
    .wait-bar.right-censored:after { right: -1px; }
    .wait-bar.left-censored:before { left: -1px; }
    .timeline-row:nth-child(odd) .task,
    .timeline-row:nth-child(odd) .state { background: var(--timeline-row-odd); }
    .timeline-row:nth-child(odd) .track { background: linear-gradient(180deg, var(--timeline-plot-odd-top), var(--timeline-plot-odd-bottom)); }
    .timeline-row:nth-child(even) .task,
    .timeline-row:nth-child(even) .state { background: var(--timeline-row-even); }
    .timeline-row:nth-child(even) .track { background: linear-gradient(180deg, var(--timeline-plot-even-top), var(--timeline-plot-even-bottom)); }
    .task {
      min-width: 0;
      padding: var(--task-padding-y) 12px;
      border-left: 3px solid transparent;
      color: var(--timeline-text);
    }
    .task.depth-2 { padding-left: 21px; border-left-color: var(--depth-2-line); }
    .task.depth-3 { padding-left: 31px; border-left-color: var(--depth-3-line); }
    .task.depth-4 { padding-left: 41px; border-left-color: var(--depth-4-line); }
    .task-name {
      white-space: normal;
      overflow-wrap: anywhere;
      word-break: normal;
      hyphens: auto;
    }
    .task-name { font-size: var(--task-font-size); font-weight: 730; line-height: var(--task-line-height); }
    .task-agent {
      margin-top: 3px;
      color: var(--timeline-muted);
      font-size: var(--agent-font-size);
      line-height: 1.25;
      white-space: normal;
      overflow-wrap: anywhere;
      word-break: normal;
    }
    .density-dense .task-agent { display: none; }
    .bar {
      position: absolute;
      z-index: 1;
      top: 50%;
      height: var(--bar-height);
      min-width: 0;
      transform: translateY(-50%);
      border: 1px solid var(--bar-unknown-border);
      border-radius: 7px;
      background: var(--timeline-unknown);
      box-shadow: var(--bar-shadow);
    }
    .bar.completed { border-color: var(--bar-completed-border); background: var(--timeline-completed); }
    .bar.failed { border-color: var(--bar-failed-border); background: var(--timeline-failed); }
    .bar.running, .bar.continued { border-color: var(--bar-running-border); background: var(--timeline-running); }
    .bar.cancelled, .bar.aborted { border-color: var(--bar-cancelled-border); background: var(--bar-cancelled); }
    .bar.unknown { border-color: var(--bar-unknown-border); background: var(--timeline-unknown); }
    .bar.partial {
      border-style: dashed;
      background: var(--bar-partial-bg);
    }
    .state {
      display: flex;
      flex-direction: column;
      justify-content: center;
      align-items: flex-end;
      min-width: 0;
      padding: var(--task-padding-y) 11px;
      text-align: right;
    }
    .state-label { color: var(--state-default); font-size: 12px; font-weight: 750; white-space: nowrap; }
    .state-label.completed { color: var(--state-completed); }
    .state-label.failed { color: var(--state-failed); }
    .state-label.running, .state-label.continued { color: var(--state-running); }
    .state-label.unknown { color: var(--state-unknown); }
    .state-label.cancelled, .state-label.aborted { color: var(--state-cancelled); }
    .state-time { margin-top: 3px; color: var(--timeline-muted); font-size: 11px; white-space: nowrap; }
    .unlocated {
      margin-top: 12px;
      padding: 12px;
      border: 1px dashed var(--unlocated-border);
      border-radius: 13px;
      background: var(--timeline-row-even);
    }
    .unlocated-title { color: var(--timeline-text); font-size: 14px; font-weight: 750; }
    .unlocated-list { margin: 8px 0 0; padding: 0; list-style: none; }
    .unlocated-item {
      display: grid;
      grid-template-columns: minmax(0,1fr) auto;
      gap: 14px;
      width: 100%;
      min-height: var(--row-min-height);
      padding: var(--task-padding-y) 0;
      border-top: 1px solid var(--row-border);
    }
    .unlocated-item:first-child { border-top: 0; }
    .unlocated-name, .unlocated-state { align-self: center; font-size: 13px; }
    .unlocated-name { color: var(--timeline-text); font-weight: 680; white-space: normal; overflow-wrap: anywhere; word-break: normal; }
    .unlocated-state { color: var(--timeline-muted); white-space: nowrap; text-align: right; }
    .legend {
      margin-top: 12px;
      color: var(--timeline-muted);
      font-size: 12px;
      line-height: 1.5;
    }
    .legend-item { display: inline-block; margin: 0 14px 5px 0; white-space: nowrap; }
    .legend-mark { display: inline-block; width: 17px; height: 8px; margin-right: 5px; border-radius: 3px; vertical-align: 1px; }
    .legend-mark.completed { background: var(--timeline-completed); border: 1px solid var(--bar-completed-border); }
    .legend-mark.failed { background: var(--timeline-failed); border: 1px solid var(--bar-failed-border); }
    .legend-mark.running, .legend-mark.continued { background: var(--timeline-running); border: 1px solid var(--bar-running-border); }
    .legend-mark.cancelled, .legend-mark.aborted { background: var(--bar-cancelled); border: 1px solid var(--bar-cancelled-border); }
    .legend-mark.unknown { background: var(--timeline-unknown); border: 1px solid var(--bar-unknown-border); }
    .legend-mark.partial { background: var(--legend-partial); border: 1px dashed var(--legend-partial-border); }
    .legend-mark.wait-question, .legend-mark.wait-ask { background: var(--wait-question); border: 1px solid var(--wait-question-border); }
    .legend-mark.wait-permission, .legend-mark.wait-approval, .legend-mark.wait-plan_review { background: var(--wait-permission); border: 1px solid var(--wait-permission-border); }
    .legend-mark.wait-background_wait { background: var(--timeline-unknown); border: 1px solid var(--timeline-unknown); }
    .legend-mark.wait-censored { background: var(--legend-censored); border: 1px dashed var(--legend-censored-border); }
    .legend-mark.fold-break { background: var(--fold-axis-bg); border: 1px dashed var(--fold-axis-border); }
    @media (max-width: 1500px) {
      .wait-overview, .fold-banner { grid-template-columns: 1fr; }
      .wait-overview-detail, .fold-banner-detail { text-align: left; }
    }
  </style>
</head>
<body>
  <main class="card density-{{ event.layout.density }}" style="--card-width: {{ event.layout.card_width }}px; --name-column: {{ event.layout.name_column_width }}px; --plot-column: {{ event.layout.plot_width }}px; --state-column: {{ event.layout.state_column_width }}px; --row-min-height: {{ event.layout.row_min_height }}px; --task-font-size: {{ event.layout.task_font_size }}px; --task-line-height: {{ event.layout.task_line_height }}; --task-padding-y: {{ event.layout.task_padding_y }}px; --bar-height: {{ event.layout.bar_height }}px; --axis-height: {{ event.layout.axis_height }}px; --agent-font-size: {% if event.layout.density == 'comfortable' %}11{% else %}10{% endif %}px;">
    <div class="inner">
      <div class="topbar">
        <div class="eyebrow-wrap"><span class="eyebrow">根任务 · 相对时间</span></div>
        <div class="status-wrap"><span class="status-badge">相对时间线</span></div>
      </div>
      <h1>{{ event.timeline_title|e }}</h1>
      {% if event.session_name %}<div class="session-context"><span class="session-icon" aria-hidden="true"><span></span></span><div class="session-copy"><span class="session-label">所属会话</span><span class="session-separator"> · </span>{{ event.session_name|e }}</div></div>{% endif %}
      <div class="subtitle">{{ event.subtitle|e }}</div>
      <div class="overview">
        {% for metric in event.metrics %}<div class="metric"><span class="metric-value">{{ metric.value|e }}</span><span class="metric-label">{{ metric.label|e }}</span></div>{% endfor %}
      </div>
      <div class="wait-overview"><div class="wait-overview-main">{{ event.wait_summary_text|e }}</div><div class="wait-overview-detail">{{ event.wait_summary_detail|e }}</div></div>
      {% if event.axis_folded %}<div class="fold-banner"><div class="fold-banner-main"><span class="fold-banner-mark" aria-hidden="true">//</span>{{ event.fold_summary_text|e }}</div><div class="fold-banner-detail">{{ event.fold_summary_detail|e }}</div></div>{% endif %}
      {% if event.flags %}<div class="flags">{% for flag in event.flags %}<span class="flag">{{ flag|e }}</span>{% endfor %}</div>{% endif %}

      <div class="section-label">{{ event.interval_label|e }}</div>
      <section class="timeline">
        <div class="axis">
          <div class="axis-name">{{ event.axis_name|e }}</div>
          <div class="axis-track">{% for fold in event.fold_segments %}<div class="axis-fold" title="{{ fold.break_label|e }}" style="left: {{ fold.left_px }}px; width: {{ fold.width_px }}px;"><span class="axis-fold-head"><span class="axis-fold-slash" aria-hidden="true">//</span>折叠<span class="axis-fold-slash" aria-hidden="true">//</span></span><span class="axis-fold-time">{{ fold.duration_label|e }}</span></div>{% endfor %}{% for tick in event.axis_ticks %}<span class="tick {{ tick.edge_class }}" style="left: {{ tick.left_px }}px;">{{ tick.label|e }}</span>{% endfor %}</div>
          <div class="axis-state">状态 / 耗时</div>
        </div>
        {% for track in event.wait_tracks %}
        <div class="row wait-row" style="min-height: {{ event.wait_row_height }}px;">
          <div class="task wait-task"><div class="wait-task-name">{{ track.label|e }}</div><div class="wait-kind-list">{% for kind in track.kinds %}<span class="wait-kind {{ kind.key }}">{{ kind.label|e }}</span>{% endfor %}</div></div>
          <div class="track wait-track">{% for fold in event.fold_segments %}<span class="track-fold" style="left: {{ fold.left_px }}px; width: {{ fold.width_px }}px;" aria-hidden="true"></span>{% endfor %}{% for line in event.grid_lines %}<span class="gridline" style="left: {{ line.left_px }}px;"></span>{% endfor %}{% for wait in track.intervals %}<span class="wait-bar {{ wait.kind }} {{ wait.state_class }}{% if wait.spans_fold %} spans-fold{% endif %}" title="{{ wait.title|e }}" data-counted-duration="{{ 'true' if wait.counted_duration else 'false' }}" style="left: {{ wait.left_px }}px; width: {{ wait.width_px }}px;"></span>{% endfor %}{% for notch in track.fold_notches %}<span class="wait-fold-notch" style="left: {{ notch.center_px }}px;" aria-hidden="true">//</span>{% endfor %}</div>
          <div class="state wait-state"><span class="state-label{% if event.wait_partial or event.wait_truncated %} running{% endif %}">{{ track.state_label|e }}</span><span class="state-time">{{ track.state_time|e }}</span></div>
        </div>
        {% endfor %}
        {% for item in event.gantt_items %}
        <div class="row timeline-row" style="min-height: {{ item.estimated_row_height }}px;">
          <div class="task depth-{{ item.depth_class }}"><div class="task-name">{{ item.name|e }}</div>{% if item.identity %}<div class="task-agent">{{ item.identity|e }}</div>{% endif %}</div>
          <div class="track">{% for fold in event.fold_segments %}<span class="track-fold" style="left: {{ fold.left_px }}px; width: {{ fold.width_px }}px;" aria-hidden="true"></span>{% endfor %}{% for line in event.grid_lines %}<span class="gridline" style="left: {{ line.left_px }}px;"></span>{% endfor %}<span class="bar {{ item.status_class }}{% if item.partial_interval %} partial{% endif %}{% if item.minimum_width_applied %} minimum-width{% endif %}" style="left: {{ item.left_px }}px; width: {{ item.width_px }}px;"></span></div>
          <div class="state"><span class="state-label {{ item.status_class }}">{{ item.status_symbol|e }} {{ item.status_label|e }}</span><span class="state-time">{{ item.timing_label|e }}</span></div>
        </div>
        {% endfor %}
      </section>

      {% if event.unlocated_items %}
      <section class="unlocated">
        <div class="unlocated-title">未定位任务 · 缺少完整起止时间</div>
        <ul class="unlocated-list">
          {% for item in event.unlocated_items %}<li class="unlocated-item" style="min-height: {{ item.estimated_row_height }}px;"><span class="unlocated-name">{{ item.name|e }}{% if item.identity %} · {{ item.identity|e }}{% endif %}</span><span class="unlocated-state">{{ item.status_symbol|e }} {{ item.status_label|e }} · 区间不完整</span></li>{% endfor %}
        </ul>
      </section>
      {% endif %}

      <div class="legend">
        {% for status in event.status_legend %}<span class="legend-item"><span class="legend-mark {{ status.key }}"></span>{{ status.label|e }}</span>{% endfor %}
        <span class="legend-item"><span class="legend-mark partial"></span>区间不完整</span>
        {% for kind in event.wait_kinds %}<span class="legend-item"><span class="legend-mark wait-{{ kind.key }}"></span>{{ kind.legend|e }}</span>{% endfor %}
        <span class="legend-item"><span class="legend-mark wait-censored"></span>边界可见但不计时</span>
        {% if event.axis_folded %}<span class="legend-item"><span class="legend-mark fold-break"></span>断轴折叠（无子代理交互等待）</span>{% endif %}
      </div>
    </div>
  </main>
</body>
</html>"""


def _render_inline_code(value: Any) -> Markup:
    """安全渲染成对单反引号，不解释其他 Markdown 或 HTML。"""

    text = "" if value is None else str(value)
    parts: list[Markup] = []
    cursor = 0
    for match in _INLINE_CODE_RE.finditer(text):
        parts.append(Markup.escape(text[cursor : match.start()]))
        parts.append(
            Markup("<code>") + Markup.escape(match.group(1)) + Markup("</code>")
        )
        cursor = match.end()
    parts.append(Markup.escape(text[cursor:]))
    return Markup("").join(parts)


def _is_finite_timeline_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def _safe_timeline_display_text(value: Any, *, fallback: str = "") -> str:
    """Return bounded display text without surfacing refs, paths, or raw JSON."""

    if not isinstance(value, str):
        return fallback
    text = re.sub(r"\s+", " ", value).strip()
    if not text:
        return fallback
    lowered = text.lower()
    path_like = (
        text.startswith(("/", "~/", "file:"))
        or _TIMELINE_WINDOWS_PATH_RE.match(text) is not None
        or re.search(r"/(?:users|home|var|tmp|volumes|private)/", lowered) is not None
    )
    json_like = (text.startswith("{") and text.endswith("}")) or (
        text.startswith("[") and text.endswith("]")
    )
    if path_like or json_like or _TIMELINE_REF_LIKE_RE.fullmatch(text):
        return fallback
    return text


def _timeline_identity_text(
    agent: Any,
    model: Any,
    model_variant: Any,
    thinking: Any = None,
) -> str:
    """Compose the bounded public identity for one timeline item."""

    agent_text = _safe_timeline_display_text(agent)
    model_text = _safe_timeline_display_text(model)
    variant_text = _safe_timeline_display_text(model_variant)
    if model_text and variant_text.lower() != "default":
        model_text = f"{model_text}({variant_text})" if variant_text else model_text
    thinking_text = _safe_timeline_display_text(thinking)
    if model_text and thinking_text and not variant_text:
        # 与 OpenCode 的 model(variant) 一致：OMP 实际 thinking 放进模型括号。
        model_text, thinking_text = f"{model_text}({thinking_text})", ""
    return " · ".join(value for value in (agent_text, model_text, f"thinking {thinking_text}" if thinking_text else "") if value)


def _timeline_identity_from_item(item: dict[str, Any]) -> str:
    if item.get("metadataChanged"):
        return " · ".join(part for part in (_safe_timeline_display_text(item.get("agent")), "模型／thinking 发生变化") if part)
    return _timeline_identity_text(
        item.get("agent"),
        item.get("model"),
        item.get("modelVariant"),
        item.get("thinking"),
    )


def _is_auxiliary_timeline_item(item: dict[str, Any]) -> bool:
    for key in ("name", "agent"):
        value = item.get(key)
        if isinstance(value, str) and value.strip().lower() == "smartfetch-secondary":
            return True
    return False


def _timeline_interval(item: dict[str, Any]) -> tuple[float, float] | None:
    start = item.get("startOffsetMs")
    end = item.get("endOffsetMs")
    if (
        isinstance(start, bool)
        or not isinstance(start, (int, float))
        or not math.isfinite(start)
        or start < 0
        or isinstance(end, bool)
        or not isinstance(end, (int, float))
        or not math.isfinite(end)
        or end < 0
    ):
        return None
    start_value = float(start)
    end_value = float(end)
    if end_value < start_value:
        return None
    return start_value, end_value


def _timeline_reliable_interval(item: dict[str, Any]) -> tuple[float, float] | None:
    interval = _timeline_interval(item)
    if interval is None or item.get("timingQuality") not in {"observed", "fallback"}:
        return None
    return interval


def _timeline_peak_concurrency(intervals: list[tuple[float, float]]) -> int:
    events: list[tuple[float, int]] = []
    for start, end in intervals:
        if end <= start:
            continue
        events.append((start, 1))
        events.append((end, -1))
    current = 0
    peak = 0
    for _, delta in sorted(events, key=lambda event: (event[0], event[1])):
        current += delta
        peak = max(peak, current)
    if intervals and peak == 0:
        return 1
    return peak


def _timeline_coverage_union_ms(
    intervals: list[tuple[float, float]], total_duration_ms: Any
) -> float | None:
    """Return the clipped union of complete, reliable subagent intervals."""

    if not _is_finite_timeline_number(total_duration_ms):
        return None
    total_duration = float(total_duration_ms)
    clipped: list[tuple[float, float]] = []
    for start, end in intervals:
        if (
            not _is_finite_timeline_number(start)
            or not _is_finite_timeline_number(end)
            or end < start
        ):
            continue
        clipped_start = min(total_duration, max(0.0, float(start)))
        clipped_end = min(total_duration, max(0.0, float(end)))
        if clipped_end > clipped_start:
            clipped.append((clipped_start, clipped_end))
    if not clipped:
        return 0.0

    union_ms = 0.0
    clipped.sort()
    current_start, current_end = clipped[0]
    for start, end in clipped[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
            continue
        union_ms += current_end - current_start
        current_start, current_end = start, end
    union_ms += current_end - current_start
    return min(total_duration, max(0.0, union_ms))


def _timeline_interval_union_ms(
    intervals: list[tuple[float, float]], *, axis_end_ms: float
) -> float:
    """Return the clipped union for intervals whose duration semantics are reliable."""

    clipped: list[tuple[float, float]] = []
    limit = max(0.0, axis_end_ms)
    for start, end in intervals:
        if (
            not _is_finite_timeline_number(start)
            or not _is_finite_timeline_number(end)
            or end < start
        ):
            continue
        clipped_start = min(limit, max(0.0, float(start)))
        clipped_end = min(limit, max(0.0, float(end)))
        if clipped_end > clipped_start:
            clipped.append((clipped_start, clipped_end))
    if not clipped:
        return 0.0

    clipped.sort()
    union_ms = 0.0
    current_start, current_end = clipped[0]
    for start, end in clipped[1:]:
        if start <= current_end:
            current_end = max(current_end, end)
            continue
        union_ms += current_end - current_start
        current_start, current_end = start, end
    return min(limit, max(0.0, union_ms + current_end - current_start))


def _user_wait_boundary(interval: dict[str, Any]) -> float | None:
    state = interval.get("intervalState")
    key = "startOffsetMs" if state == "right_censored" else "endOffsetMs"
    value = interval.get(key)
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ):
        return float(value)
    return None


def _user_wait_complete_interval(
    interval: dict[str, Any],
) -> tuple[float, float] | None:
    if interval.get("intervalState") != "complete":
        return None
    start = interval.get("startOffsetMs")
    end = interval.get("endOffsetMs")
    duration = interval.get("durationMs")
    if not (
        isinstance(start, (int, float))
        and not isinstance(start, bool)
        and math.isfinite(start)
        and isinstance(end, (int, float))
        and not isinstance(end, bool)
        and math.isfinite(end)
        and _is_finite_timeline_number(duration)
    ):
        return None
    start_value = float(start) if isinstance(start, (int, float)) else 0.0
    end_value = float(end) if isinstance(end, (int, float)) else 0.0
    if end_value < start_value:
        return None
    return start_value, end_value


def _timeline_clip_span(
    start: float, end: float, *, axis_end_ms: float
) -> tuple[float, float]:
    limit = max(0.0, axis_end_ms)
    clipped_start = min(limit, max(0.0, start))
    clipped_end = min(limit, max(0.0, end))
    if clipped_end < clipped_start:
        clipped_end = clipped_start
    return clipped_start, clipped_end


def _timeline_complete_span_on_axis(
    start: float, end: float, *, axis_end_ms: float
) -> tuple[float, float, bool, bool]:
    """Return clipped bounds plus intersection and clipping semantics."""

    clipped_start, clipped_end = _timeline_clip_span(
        start, end, axis_end_ms=axis_end_ms
    )
    zero_point_on_axis = start == end and 0 <= start <= max(0.0, axis_end_ms)
    intersects = clipped_end > clipped_start or zero_point_on_axis
    clipped = clipped_start != start or clipped_end != end
    return clipped_start, clipped_end, intersects, clipped


def _format_timeline_percentage(value: float) -> str:
    bounded = min(100.0, max(0.0, value))
    rounded = round(bounded, 1)
    text = str(int(rounded)) if rounded.is_integer() else f"{rounded:.1f}"
    return f"{text}%"


def _timeline_coverage_rate(
    coverage_union_ms: float | None, total_duration_ms: float | None
) -> float | None:
    if coverage_union_ms is None or total_duration_ms is None or total_duration_ms <= 0:
        return None
    return min(100.0, max(0.0, coverage_union_ms / total_duration_ms * 100))


def _timeline_overlap_data(
    intervals: list[tuple[int, float, float]],
) -> tuple[set[int], int]:
    parallel_indices: set[int] = set()
    overlap_pairs = 0
    for left_index, (item_index, start, end) in enumerate(intervals):
        if end <= start:
            continue
        for other_index, other_start, other_end in intervals[left_index + 1 :]:
            if other_end <= other_start:
                continue
            if max(start, other_start) < min(end, other_end):
                parallel_indices.update((item_index, other_index))
                overlap_pairs += 1
    return parallel_indices, overlap_pairs


def _format_timeline_scale(value_ms: float) -> str:
    value = max(0.0, value_ms)
    if value < 1:
        text = f"{value:.2f}".rstrip("0").rstrip(".")
        return f"{text}毫秒"
    if value < 1000:
        return f"{int(round(value))}毫秒"
    seconds = value / 1000
    if seconds < 60:
        text = f"{seconds:.1f}".rstrip("0").rstrip(".")
        return f"{text}秒"
    total_seconds = int(round(seconds))
    minutes, remaining_seconds = divmod(total_seconds, 60)
    if minutes < 60:
        return (
            f"{minutes}分{remaining_seconds}秒" if remaining_seconds else f"{minutes}分"
        )
    if minutes >= 24 * 60:
        days, remaining_day_minutes = divmod(minutes, 24 * 60)
        remaining_hours, remaining_minutes = divmod(remaining_day_minutes, 60)
        if remaining_hours or remaining_minutes:
            suffix = f"{remaining_hours}小时" if remaining_hours else ""
            if remaining_minutes:
                suffix += f"{remaining_minutes}分"
            return f"{days}天{suffix}"
        return f"{days}天"
    hours, remaining_minutes = divmod(minutes, 60)
    return f"{hours}小时{remaining_minutes}分" if remaining_minutes else f"{hours}小时"


def _timeline_visual_units(value: str) -> float:
    """Approximate rendered width while keeping layout independent from a browser pass."""

    units = 0.0
    for char in value:
        if char.isspace():
            units += 0.35
        elif unicodedata.east_asian_width(char) in {"W", "F", "A"}:
            units += 1.0
        else:
            units += 0.55
    return max(1.0, units)


def _timeline_percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 1.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * ratio) - 1))
    return ordered[index]


def _timeline_density(item_count: int) -> str:
    if item_count <= 24:
        return "comfortable"
    if item_count <= 48:
        return "compact"
    return "dense"


def _timeline_estimated_lines(
    text: str,
    *,
    column_width: int,
    font_size: int,
    depth_class: int = 1,
) -> int:
    depth_padding = 22 + max(0, min(depth_class, 4) - 1) * 10
    available_width = max(120, column_width - depth_padding)
    estimated_width = _timeline_visual_units(text) * font_size
    return max(1, math.ceil(estimated_width / available_width))


def _build_subagent_timeline_layout(
    item_views: list[dict[str, Any]],
    *,
    timeline_end_ms: float,
    max_depth: int,
    extra_located_rows_height: int = 0,
    include_session_context: bool = False,
    include_fold_banner: bool = False,
) -> SubagentTimelineLayout:
    item_count = len(item_views)
    density = _timeline_density(item_count)
    density_view = _TIMELINE_DENSITY_VIEW[density]
    name_units = [_timeline_visual_units(str(item["name"])) for item in item_views]
    p90_name_units = _timeline_percentile(name_units, 0.90)
    max_name_units = max(name_units, default=1.0)
    depth_indent = max(0, min(max_depth, 4) - 1) * 10
    name_width_target = max(
        56 + 7.2 * p90_name_units + depth_indent,
        56 + 4.8 * max_name_units + depth_indent,
    )
    name_column_width = int(
        min(
            SUBAGENT_TIMELINE_MAX_NAME_COLUMN_WIDTH,
            max(
                SUBAGENT_TIMELINE_MIN_NAME_COLUMN_WIDTH,
                math.ceil(name_width_target),
            ),
        )
    )

    span_minutes = timeline_end_ms / 60_000
    plot_target = int(
        min(
            SUBAGENT_TIMELINE_MAX_PLOT_WIDTH,
            max(
                SUBAGENT_TIMELINE_MIN_PLOT_WIDTH,
                880 + 8 * min(span_minutes, 90) + 10 * max(item_count - 8, 0),
            ),
        )
    )
    horizontal_chrome = (
        SUBAGENT_TIMELINE_BODY_PADDING * 2
        + SUBAGENT_TIMELINE_INNER_PADDING * 2
        + SUBAGENT_TIMELINE_STATE_COLUMN_WIDTH
    )
    desired_viewport = name_column_width + plot_target + horizontal_chrome
    viewport_width = min(
        SUBAGENT_TIMELINE_MAX_VIEWPORT_WIDTH,
        max(
            SUBAGENT_TIMELINE_MIN_VIEWPORT_WIDTH,
            int(math.ceil(desired_viewport / 32) * 32),
        ),
    )
    card_width = viewport_width - SUBAGENT_TIMELINE_BODY_PADDING * 2
    plot_width = (
        card_width
        - SUBAGENT_TIMELINE_INNER_PADDING * 2
        - SUBAGENT_TIMELINE_BORDER_WIDTH * 4
        - name_column_width
        - SUBAGENT_TIMELINE_STATE_COLUMN_WIDTH
    )

    font_size = int(density_view["task_font_size"])
    line_height = float(density_view["task_line_height"])
    padding_y = int(density_view["task_padding_y"])
    row_min_height = int(density_view["row_min_height"])
    agent_font_size = int(density_view["agent_font_size"])
    show_agent = bool(density_view["show_agent"])
    located_height = 0
    unlocated_height = 0
    for item in item_views:
        name_lines = _timeline_estimated_lines(
            str(item["name"]),
            column_width=name_column_width,
            font_size=font_size,
            depth_class=int(item["depth_class"]),
        )
        identity = str(item.get("identity") or "")
        identity_lines = (
            _timeline_estimated_lines(
                identity,
                column_width=name_column_width,
                font_size=agent_font_size,
                depth_class=int(item["depth_class"]),
            )
            if show_agent and identity
            else 0
        )
        agent_height = (
            math.ceil(identity_lines * agent_font_size * 1.25) + 3
            if identity_lines
            else 0
        )
        estimated_row_height = max(
            row_min_height,
            math.ceil(name_lines * font_size * line_height)
            + padding_y * 2
            + agent_height,
        )
        item["estimated_name_lines"] = name_lines
        item["estimated_row_height"] = estimated_row_height
        if item["located"]:
            located_height += estimated_row_height
        else:
            unlocated_height += estimated_row_height

    located_height += max(0, extra_located_rows_height)
    axis_height = int(density_view["axis_height"]) + (8 if include_fold_banner else 0)
    vertical_chrome_height = 760 + axis_height
    if include_session_context:
        vertical_chrome_height += SUBAGENT_TIMELINE_SESSION_CONTEXT_HEIGHT
    if include_fold_banner:
        vertical_chrome_height += SUBAGENT_TIMELINE_FOLD_BANNER_HEIGHT
    estimated_height = vertical_chrome_height + located_height
    if unlocated_height:
        estimated_height += 60 + unlocated_height
    soft_height_exceeded = estimated_height > SUBAGENT_TIMELINE_SOFT_HEIGHT
    viewport_height = min(
        SUBAGENT_TIMELINE_MAX_VIEWPORT_HEIGHT,
        max(SUBAGENT_TIMELINE_MIN_VIEWPORT_HEIGHT, estimated_height),
    )
    overflow_timeout = (
        math.ceil((estimated_height - SUBAGENT_TIMELINE_SOFT_HEIGHT) / 750) * 1000
        if soft_height_exceeded
        else 0
    )
    render_timeout_ms = min(
        SUBAGENT_TIMELINE_MAX_TIMEOUT_MS,
        int(density_view["base_timeout_ms"]) + overflow_timeout,
    )
    tick_target_count = max(5, min(10, plot_width // 180 + 1))

    return SubagentTimelineLayout(
        viewport_width=viewport_width,
        card_width=card_width,
        name_column_width=name_column_width,
        plot_width=plot_width,
        state_column_width=SUBAGENT_TIMELINE_STATE_COLUMN_WIDTH,
        density=density,
        row_min_height=row_min_height,
        task_font_size=font_size,
        task_line_height=line_height,
        task_padding_y=padding_y,
        bar_height=int(density_view["bar_height"]),
        axis_height=axis_height,
        tick_target_count=tick_target_count,
        located_rows_height=located_height,
        unlocated_rows_height=unlocated_height,
        vertical_chrome_height=vertical_chrome_height,
        estimated_height=estimated_height,
        viewport_height=viewport_height,
        soft_height_exceeded=soft_height_exceeded,
        render_timeout_ms=render_timeout_ms,
        prefer_normal_scale=viewport_width > 1920 or soft_height_exceeded,
    )


_TIMELINE_NICE_STEP_FACTORS = (1.0, 2.0, 2.5, 5.0)
_TIMELINE_FOLDED_STEP_FACTORS = (1.0, 1.5, 2.0, 2.5, 3.0, 5.0)
_TIMELINE_HUMAN_CLOCK_STEPS_MS = (
    1000.0,
    2000.0,
    5000.0,
    10_000.0,
    15_000.0,
    30_000.0,
    60_000.0,
    120_000.0,
    300_000.0,
    600_000.0,
    900_000.0,
    1_800_000.0,
    3_600_000.0,
    5_400_000.0,
    7_200_000.0,
    10_800_000.0,
    14_400_000.0,
    21_600_000.0,
)
_TIMELINE_TICK_SAFETY_GAP_PX = 12.0
_TIMELINE_FOLD_TICK_GAP_PX = 8.0


@dataclass(frozen=True)
class _TimelineAxisSegment:
    kind: str
    start_ms: float
    end_ms: float
    px_start: float
    px_end: float

    @property
    def duration_ms(self) -> float:
        return self.end_ms - self.start_ms

    @property
    def width_px(self) -> float:
        return self.px_end - self.px_start


@dataclass(frozen=True)
class _TimelinePiecewiseAxis:
    timeline_end_ms: float
    plot_width: int
    linear_px_per_ms: float
    segments: tuple[_TimelineAxisSegment, ...]
    folds: tuple[_TimelineAxisSegment, ...]

    @property
    def folded(self) -> bool:
        return bool(self.folds)

    @property
    def folded_duration_ms(self) -> float:
        return sum(segment.duration_ms for segment in self.folds)

    @property
    def linear_duration_ms(self) -> float:
        return max(0.0, self.timeline_end_ms - self.folded_duration_ms)

    @property
    def linear_width_px(self) -> float:
        return sum(
            segment.width_px for segment in self.segments if segment.kind == "linear"
        )

    def contains_in_fold(self, value_ms: float) -> bool:
        return any(
            fold.start_ms <= value_ms <= fold.end_ms for fold in self.folds
        )

    def linear_segment_for_span(
        self, start_ms: float, end_ms: float
    ) -> _TimelineAxisSegment | None:
        for segment in self.segments:
            if (
                segment.kind == "linear"
                and start_ms >= segment.start_ms - 1e-9
                and end_ms <= segment.end_ms + 1e-9
            ):
                return segment
        return None

    def map_ms(self, value_ms: float) -> float:
        if self.timeline_end_ms <= 0:
            return 0.0
        if not self.folded:
            return min(
                float(self.plot_width),
                max(0.0, value_ms * self.linear_px_per_ms),
            )
        clamped = min(self.timeline_end_ms, max(0.0, value_ms))
        for index, segment in enumerate(self.segments):
            if clamped <= segment.end_ms or index == len(self.segments) - 1:
                if segment.duration_ms <= 0:
                    return segment.px_start
                if segment.kind == "linear":
                    return min(
                        segment.px_end,
                        segment.px_start
                        + (clamped - segment.start_ms) * self.linear_px_per_ms,
                    )
                return (
                    segment.px_start
                    + (clamped - segment.start_ms)
                    / segment.duration_ms
                    * segment.width_px
                )
        return float(self.plot_width)


def _merge_sorted_spans(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned = sorted((start, end) for start, end in spans if end > start)
    if not cleaned:
        return []
    merged: list[tuple[float, float]] = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _subtract_spans(
    base_spans: list[tuple[float, float]],
    cut_spans: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    if not base_spans or not cut_spans:
        return list(base_spans)
    remaining: list[tuple[float, float]] = []
    cut_index = 0
    cut_count = len(cut_spans)
    for base_start, base_end in base_spans:
        while cut_index < cut_count and cut_spans[cut_index][1] <= base_start:
            cut_index += 1
        cursor = base_start
        probe = cut_index
        while probe < cut_count and cut_spans[probe][0] < base_end:
            cut_start, cut_end = cut_spans[probe]
            if cut_start > cursor:
                remaining.append((cursor, min(base_end, cut_start)))
            cursor = max(cursor, cut_end)
            if cursor >= base_end:
                break
            probe += 1
        if cursor < base_end:
            remaining.append((cursor, base_end))
    return remaining


def _compute_omp_fold_intervals(
    *,
    omp: bool,
    timeline_available: bool,
    indexed_items: list[tuple[int, dict[str, Any]]],
    wait_intervals: list[dict[str, Any]],
    timeline_end_ms: float,
) -> list[tuple[float, float]]:
    if not omp or not timeline_available or timeline_end_ms <= 0:
        return []

    eligible_raw: list[tuple[float, float]] = []
    blocking_raw: list[tuple[float, float]] = []

    for interval in wait_intervals:
        kind = interval.get("kind")
        if kind in _OMP_FOLDABLE_WAIT_KINDS:
            complete = _user_wait_complete_interval(interval)
            if complete is None:
                continue
            clipped_start, clipped_end = _timeline_clip_span(
                complete[0], complete[1], axis_end_ms=timeline_end_ms
            )
            if clipped_end > clipped_start:
                eligible_raw.append((clipped_start, clipped_end))
        elif kind == "background_wait":
            complete = _user_wait_complete_interval(interval)
            state = interval.get("intervalState")
            if complete is not None:
                b_start, b_end = _timeline_clip_span(
                    complete[0], complete[1], axis_end_ms=timeline_end_ms
                )
            elif state == "right_censored":
                boundary = _user_wait_boundary(interval)
                b_start, b_end = _timeline_clip_span(
                    boundary if boundary is not None else 0.0,
                    timeline_end_ms,
                    axis_end_ms=timeline_end_ms,
                )
            elif state == "left_censored":
                boundary = _user_wait_boundary(interval)
                b_start, b_end = _timeline_clip_span(
                    0.0,
                    boundary if boundary is not None else 0.0,
                    axis_end_ms=timeline_end_ms,
                )
            else:
                b_start, b_end = 0.0, timeline_end_ms
            if b_end == b_start:
                b_start = max(0.0, b_start - 0.5)
                b_end = min(timeline_end_ms, b_end + 0.5)
            if b_end > b_start:
                blocking_raw.append((b_start, b_end))

    eligible_waits = _merge_sorted_spans(eligible_raw)
    if not eligible_waits:
        return []

    for _, item in indexed_items:
        raw_start = item.get("startOffsetMs")
        raw_end = item.get("endOffsetMs")
        valid_start = (
            float(raw_start) if _is_finite_timeline_number(raw_start) else None
        )
        valid_end = float(raw_end) if _is_finite_timeline_number(raw_end) else None
        if valid_start is not None and valid_end is not None:
            if valid_end < valid_start:
                b_start, b_end = 0.0, timeline_end_ms
            else:
                b_start, b_end = _timeline_clip_span(
                    valid_start, valid_end, axis_end_ms=timeline_end_ms
                )
        elif valid_start is not None:
            b_start, b_end = _timeline_clip_span(
                valid_start, timeline_end_ms, axis_end_ms=timeline_end_ms
            )
        elif valid_end is not None:
            b_start, b_end = _timeline_clip_span(
                0.0, valid_end, axis_end_ms=timeline_end_ms
            )
        else:
            b_start, b_end = 0.0, timeline_end_ms
        if b_end == b_start:
            b_start = max(0.0, b_start - 0.5)
            b_end = min(timeline_end_ms, b_end + 0.5)
        if b_end > b_start:
            blocking_raw.append((b_start, b_end))

    merged_blocks = _merge_sorted_spans(blocking_raw)
    candidates = _subtract_spans(eligible_waits, merged_blocks)
    selected = [
        (start, end)
        for start, end in candidates
        if (end - start) >= SUBAGENT_TIMELINE_FOLD_MIN_DURATION_MS
        and ((end - start) / timeline_end_ms) + 1e-12 >= SUBAGENT_TIMELINE_FOLD_MIN_RATIO
    ]
    if not selected:
        return []
    folded_ms = sum(end - start for start, end in selected)
    if timeline_end_ms - folded_ms <= 0:
        return []
    return selected


def _build_piecewise_timeline_axis(
    *,
    timeline_end_ms: float,
    plot_scale_end_ms: float,
    plot_width: int,
    fold_intervals: list[tuple[float, float]],
) -> _TimelinePiecewiseAxis:
    default_scale = plot_width / plot_scale_end_ms
    if not fold_intervals or timeline_end_ms <= 0:
        single = _TimelineAxisSegment(
            kind="linear",
            start_ms=0.0,
            end_ms=max(0.0, timeline_end_ms),
            px_start=0.0,
            px_end=float(plot_width),
        )
        return _TimelinePiecewiseAxis(
            timeline_end_ms=timeline_end_ms,
            plot_width=plot_width,
            linear_px_per_ms=default_scale,
            segments=(single,),
            folds=(),
        )

    fold_width_px = float(SUBAGENT_TIMELINE_FOLD_WIDTH_PX)
    total_fold_px = len(fold_intervals) * fold_width_px
    linear_width_px = float(plot_width) - total_fold_px
    folded_ms = sum(end - start for start, end in fold_intervals)
    linear_ms = timeline_end_ms - folded_ms
    if (
        linear_width_px < 120.0
        or linear_ms <= 0
        or linear_width_px / linear_ms <= default_scale
    ):
        return _build_piecewise_timeline_axis(
            timeline_end_ms=timeline_end_ms,
            plot_scale_end_ms=plot_scale_end_ms,
            plot_width=plot_width,
            fold_intervals=[],
        )

    linear_px_per_ms = linear_width_px / linear_ms
    segments: list[_TimelineAxisSegment] = []
    folds: list[_TimelineAxisSegment] = []
    cursor_ms = 0.0
    cursor_px = 0.0
    for fold_start, fold_end in fold_intervals:
        if fold_start > cursor_ms:
            seg_width = (fold_start - cursor_ms) * linear_px_per_ms
            segments.append(
                _TimelineAxisSegment(
                    kind="linear",
                    start_ms=cursor_ms,
                    end_ms=fold_start,
                    px_start=cursor_px,
                    px_end=cursor_px + seg_width,
                )
            )
            cursor_px += seg_width
        fold_seg = _TimelineAxisSegment(
            kind="folded",
            start_ms=fold_start,
            end_ms=fold_end,
            px_start=cursor_px,
            px_end=cursor_px + fold_width_px,
        )
        segments.append(fold_seg)
        folds.append(fold_seg)
        cursor_px += fold_width_px
        cursor_ms = fold_end

    if cursor_ms < timeline_end_ms:
        segments.append(
            _TimelineAxisSegment(
                kind="linear",
                start_ms=cursor_ms,
                end_ms=timeline_end_ms,
                px_start=cursor_px,
                px_end=float(plot_width),
            )
        )
    elif segments:
        last = segments[-1]
        resolved_last = _TimelineAxisSegment(
            kind=last.kind,
            start_ms=last.start_ms,
            end_ms=last.end_ms,
            px_start=last.px_start,
            px_end=float(plot_width),
        )
        segments[-1] = resolved_last
        if folds and folds[-1] == last:
            folds[-1] = resolved_last

    return _TimelinePiecewiseAxis(
        timeline_end_ms=timeline_end_ms,
        plot_width=plot_width,
        linear_px_per_ms=linear_px_per_ms,
        segments=tuple(segments),
        folds=tuple(folds),
    )


def _timeline_decimal_places(value: float, *, maximum: int = 6) -> int:
    if not math.isfinite(value) or value <= 0:
        return 0
    tolerance = max(1e-12, abs(value) * 1e-12)
    for decimal_places in range(maximum + 1):
        if math.isclose(
            value,
            round(value, decimal_places),
            rel_tol=0,
            abs_tol=tolerance,
        ):
            return decimal_places
    return maximum


def _format_timeline_decimal(value: float, decimals: int) -> str:
    text = f"{value:.{decimals}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _format_timeline_tick(value_ms: float, step_ms: float) -> str:
    value = max(0.0, value_ms)
    if value == 0:
        return "0"
    if value < 1000:
        decimals = max(
            _timeline_decimal_places(step_ms),
            _timeline_decimal_places(value),
        )
        text = _format_timeline_decimal(value, decimals)
        return f"+{text}毫秒"
    if value < 60_000:
        step_seconds = step_ms / 1000
        value_seconds = value / 1000
        decimals = max(
            _timeline_decimal_places(step_seconds),
            _timeline_decimal_places(value_seconds),
        )
        text = _format_timeline_decimal(value_seconds, decimals)
        return f"+{text}秒"
    return f"+{_format_timeline_scale(value)}"



def _format_folded_timeline_tick(value_ms: float, step_ms: float) -> str:
    value = max(0.0, value_ms)
    if value < 60_000:
        return _format_timeline_tick(value, step_ms)
    total_seconds_float = value / 1000.0
    has_fractional_second = step_ms < 1000 or not math.isclose(
        total_seconds_float,
        round(total_seconds_float),
        rel_tol=0,
        abs_tol=1e-6,
    )
    if has_fractional_second:
        whole_minutes = int(value // 60_000)
        rem_seconds = (value - whole_minutes * 60_000) / 1000.0
        days, rem_day_minutes = divmod(whole_minutes, 24 * 60)
        hours, minutes = divmod(rem_day_minutes, 60)
        parts: list[str] = []
        if days:
            parts.append(f"{days}天")
        if hours:
            parts.append(f"{hours}小时")
        if minutes or not parts:
            parts.append(f"{minutes}分")
        if rem_seconds > 1e-9:
            decimals = max(
                _timeline_decimal_places(step_ms / 1000.0),
                _timeline_decimal_places(rem_seconds),
            )
            parts.append(f"{_format_timeline_decimal(rem_seconds, decimals)}秒")
        return "+" + "".join(parts)

    total_seconds = int(round(total_seconds_float))
    total_minutes, remaining_seconds = divmod(total_seconds, 60)
    if total_minutes < 60:
        return (
            f"+{total_minutes}分{remaining_seconds}秒"
            if remaining_seconds
            else f"+{total_minutes}分"
        )
    days, rem_day_minutes = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rem_day_minutes, 60)
    parts = []
    if days:
        parts.append(f"{days}天")
    if hours:
        parts.append(f"{hours}小时")
    if minutes or (remaining_seconds and (days or hours)):
        parts.append(f"{minutes}分")
    if remaining_seconds and (step_ms < 60_000 or not days):
        parts.append(f"{remaining_seconds}秒")
    return "+" + ("".join(parts) or "0分")


def _folded_tick_box(
    position_px: float, label_width_px: float, plot_width: int
) -> tuple[str, float, float]:
    if position_px < label_width_px / 2:
        return "first", position_px, position_px + label_width_px
    if position_px > plot_width - label_width_px / 2:
        return "last", position_px - label_width_px, position_px
    return "", position_px - label_width_px / 2, position_px + label_width_px / 2


def _folded_tick_is_clear(
    value_ms: float,
    *,
    step_ms: float,
    axis: _TimelinePiecewiseAxis,
) -> tuple[bool, str, float, float, str, float, float]:
    if value_ms < -1e-9 or value_ms > axis.timeline_end_ms + 1e-9:
        return False, "", 0.0, 0.0, "", 0.0, 0.0
    clamped = min(axis.timeline_end_ms, max(0.0, value_ms))
    if axis.contains_in_fold(clamped):
        return False, "", 0.0, 0.0, "", 0.0, 0.0
    label = _format_folded_timeline_tick(clamped, step_ms)
    width = _timeline_tick_label_width(label)
    pos = axis.map_ms(clamped)
    edge_class, box_left, box_right = _folded_tick_box(pos, width, axis.plot_width)
    if box_left < -1e-6 or box_right > axis.plot_width + 1e-6:
        return False, label, pos, width, edge_class, box_left, box_right
    for fold in axis.folds:
        if not (
            box_right + _TIMELINE_FOLD_TICK_GAP_PX <= fold.px_start
            or box_left - _TIMELINE_FOLD_TICK_GAP_PX >= fold.px_end
        ):
            return False, label, pos, width, edge_class, box_left, box_right
    return True, label, pos, width, edge_class, box_left, box_right


def _folded_tick_geometry(
    values: list[float],
    *,
    axis: _TimelinePiecewiseAxis,
    step_ms: float,
) -> tuple[list[str], list[float], list[str], int, float]:
    labels: list[str] = []
    positions: list[float] = []
    edge_classes: list[str] = []
    boxes: list[tuple[float, float]] = []
    overlap_count = 0
    minimum_slack = math.inf
    for value in values:
        ok, label, pos, _, edge_class, box_left, box_right = _folded_tick_is_clear(
            value, step_ms=step_ms, axis=axis
        )
        if not ok:
            overlap_count += 1
        labels.append(label)
        positions.append(pos)
        edge_classes.append(edge_class)
        boxes.append((box_left, box_right))
    for index in range(len(values) - 1):
        slack = (
            boxes[index + 1][0] - boxes[index][1] - _TIMELINE_TICK_SAFETY_GAP_PX
        )
        minimum_slack = min(minimum_slack, slack)
        if slack < 0:
            overlap_count += 1
    return labels, positions, edge_classes, overlap_count, minimum_slack


def _folded_tick_values_for_step(
    axis: _TimelinePiecewiseAxis, *, step_ms: float
) -> list[float]:
    if step_ms <= 0 or axis.linear_duration_ms / step_ms > 36:
        return []
    linear_segments = [
        seg for seg in axis.segments if seg.kind == "linear" and seg.duration_ms > 0
    ]
    if not linear_segments:
        return []

    candidates: list[float] = []
    for seg in linear_segments:
        if seg.start_ms == 0.0:
            candidates.append(0.0)
        start_idx = int(math.ceil(seg.start_ms / step_ms))
        end_idx = int(math.floor(seg.end_ms / step_ms))
        if end_idx - start_idx > 40:
            return []
        for idx in range(start_idx, end_idx + 1):
            val = idx * step_ms
            if math.isclose(val, axis.timeline_end_ms, rel_tol=1e-12, abs_tol=1e-9):
                val = axis.timeline_end_ms
            candidates.append(val)

    deduped: list[float] = []
    for val in sorted(candidates):
        if deduped and math.isclose(val, deduped[-1], rel_tol=1e-12, abs_tol=1e-9):
            continue
        ok, *_ = _folded_tick_is_clear(val, step_ms=step_ms, axis=axis)
        if ok:
            deduped.append(val)

    terminal = axis.timeline_end_ms
    terminal_ok, *_ = _folded_tick_is_clear(terminal, step_ms=step_ms, axis=axis)
    if terminal_ok and (
        not deduped
        or not math.isclose(deduped[-1], terminal, rel_tol=1e-12, abs_tol=1e-9)
    ):
        appended = [*deduped, terminal]
        a_labels, _, _, a_overlaps, _ = _folded_tick_geometry(
            appended, axis=axis, step_ms=step_ms
        )
        appended_valid = a_overlaps == 0 and len(a_labels) == len(set(a_labels))
        if not deduped:
            return [terminal] if appended_valid else []
        remainder = terminal - deduped[-1]
        if appended_valid and remainder >= step_ms / 1.75:
            return appended
        if len(deduped) > 1 or linear_segments[-1].start_ms <= deduped[-1]:
            replaced = [*deduped[:-1], terminal]
            r_labels, _, _, r_overlaps, _ = _folded_tick_geometry(
                replaced, axis=axis, step_ms=step_ms
            )
            if r_overlaps == 0 and len(r_labels) == len(set(r_labels)):
                return replaced
        if appended_valid:
            return appended
    return deduped


def _folded_nice_tick_values(
    axis: _TimelinePiecewiseAxis, layout: SubagentTimelineLayout
) -> tuple[list[float], float]:
    linear_ms = max(1e-6, axis.linear_duration_ms)
    target_count = max(
        3, min(10, int(round(axis.linear_width_px / 175.0)) + 1)
    )
    raw_step = linear_ms / max(1, target_count - 1)
    if raw_step >= 86_400_000:
        unit_ms = 86_400_000.0
    elif raw_step >= 3_600_000:
        unit_ms = 3_600_000.0
    elif raw_step >= 60_000:
        unit_ms = 60_000.0
    elif raw_step >= 1000:
        unit_ms = 1000.0
    else:
        unit_ms = 1.0
    scaled_raw = raw_step / unit_ms
    exponent = math.floor(math.log10(scaled_raw)) if scaled_raw > 0 else 0

    step_pool: set[float] = set()
    for power in range(exponent - 2, exponent + 4):
        magnitude = 10.0**power * unit_ms
        for factor in _TIMELINE_FOLDED_STEP_FACTORS:
            step = factor * magnitude
            if step > 0:
                step_pool.add(step)
    for human_step in _TIMELINE_HUMAN_CLOCK_STEPS_MS:
        if 0.15 <= linear_ms / human_step <= 36:
            step_pool.add(human_step)

    wide_linear_segments = [
        seg
        for seg in axis.segments
        if seg.kind == "linear" and seg.width_px >= 190.0
    ]
    candidates: list[tuple[tuple[float, ...], list[float], float]] = []
    for step in sorted(step_pool):
        values = _folded_tick_values_for_step(axis, step_ms=step)
        if not values:
            continue
        labels, positions, _, overlap_count, minimum_slack = _folded_tick_geometry(
            values, axis=axis, step_ms=step
        )
        duplicate_count = len(labels) - len(set(labels))
        non_monotonic = sum(
            right <= left for left, right in zip(positions, positions[1:])
        )
        empty_wide = sum(
            1
            for seg in wide_linear_segments
            if not any(seg.start_ms <= v <= seg.end_ms for v in values)
        )
        count = len(values)
        min_desired = min(4, max(2, len(wide_linear_segments) + 1))
        range_penalty = float(max(0, min_desired - count) + max(0, count - 10))
        target_penalty = float(abs(count - target_count))
        step_penalty = abs(math.log10(step / raw_step)) if raw_step > 0 else 0.0
        candidates.append(
            (
                (
                    float(overlap_count + duplicate_count + non_monotonic),
                    float(empty_wide),
                    range_penalty,
                    max(0.0, -minimum_slack),
                    target_penalty,
                    step_penalty,
                ),
                values,
                step,
            )
        )

    valid_candidates = [item for item in candidates if item[0][0] == 0.0]
    if valid_candidates:
        chosen = min(valid_candidates, key=lambda item: item[0])
        return chosen[1], chosen[2]

    fallback_step = max(1.0, raw_step)
    anchor_candidates: list[float] = [0.0, axis.timeline_end_ms]
    for seg in sorted(
        (s for s in axis.segments if s.kind == "linear" and s.duration_ms > 0),
        key=lambda item: item.width_px,
        reverse=True,
    ):
        anchor_candidates.append((seg.start_ms + seg.end_ms) / 2.0)
    kept: list[float] = []
    for candidate in anchor_candidates:
        if any(math.isclose(candidate, prev, rel_tol=1e-12, abs_tol=1e-9) for prev in kept):
            continue
        trial = sorted([*kept, candidate])
        t_labels, t_pos, _, t_overlaps, _ = _folded_tick_geometry(
            trial, axis=axis, step_ms=fallback_step
        )
        if (
            t_overlaps == 0
            and len(t_labels) == len(set(t_labels))
            and all(right > left for left, right in zip(t_pos, t_pos[1:]))
        ):
            kept = trial
    return kept, fallback_step

def _timeline_tick_label_width(label: str) -> float:
    return max(16.0, _timeline_visual_units(label) * 11.5 + 8.0)


def _timeline_tick_geometry(
    values: list[float],
    *,
    timeline_end_ms: float,
    plot_width: int,
    step_ms: float,
) -> tuple[list[str], list[float], int, float, float]:
    labels = [_format_timeline_tick(value, step_ms) for value in values]
    positions = [value / timeline_end_ms * plot_width for value in values]
    overlap_count = 0
    minimum_slack = math.inf
    gaps: list[float] = []
    for index in range(len(values) - 1):
        gap = positions[index + 1] - positions[index]
        required = (
            _timeline_tick_label_width(labels[index])
            + _timeline_tick_label_width(labels[index + 1])
        ) / 2 + _TIMELINE_TICK_SAFETY_GAP_PX
        slack = gap - required
        minimum_slack = min(minimum_slack, slack)
        if slack < 0:
            overlap_count += 1
        gaps.append(gap)
    imbalance = max(gaps) / min(gaps) if gaps and min(gaps) > 0 else 1.0
    tail_px = plot_width - positions[-1]
    return (
        labels,
        positions,
        overlap_count,
        minimum_slack,
        max(1.0, imbalance) + tail_px / plot_width,
    )


def _timeline_tick_values_for_step(
    timeline_end_ms: float,
    *,
    step_ms: float,
    plot_width: int,
) -> list[float]:
    interval_count = int(math.floor(timeline_end_ms / step_ms))
    if interval_count > 32:
        return []
    values = [index * step_ms for index in range(interval_count + 1)]
    last = values[-1]
    if math.isclose(last, timeline_end_ms, rel_tol=1e-12, abs_tol=1e-9):
        values[-1] = timeline_end_ms
        return values

    appended = [*values, timeline_end_ms]
    appended_labels, _, appended_overlaps, _, _ = _timeline_tick_geometry(
        appended,
        timeline_end_ms=timeline_end_ms,
        plot_width=plot_width,
        step_ms=step_ms,
    )
    appended_is_valid = appended_overlaps == 0 and len(appended_labels) == len(
        set(appended_labels)
    )
    remainder = timeline_end_ms - last
    if appended_is_valid and remainder >= step_ms / 1.75:
        return appended

    if len(values) > 1:
        replaced = [*values[:-1], timeline_end_ms]
        replaced_labels, _, replaced_overlaps, _, _ = _timeline_tick_geometry(
            replaced,
            timeline_end_ms=timeline_end_ms,
            plot_width=plot_width,
            step_ms=step_ms,
        )
        if replaced_overlaps == 0 and len(replaced_labels) == len(set(replaced_labels)):
            return replaced
    if appended_is_valid:
        return appended
    return values


def _timeline_nice_tick_values(
    timeline_end_ms: float, layout: SubagentTimelineLayout
) -> tuple[list[float], float]:
    target_count = layout.tick_target_count
    raw_step = timeline_end_ms / max(1, target_count - 1)
    if raw_step >= 86_400_000:
        unit_ms = 86_400_000.0
    elif raw_step >= 3_600_000:
        unit_ms = 3_600_000.0
    elif raw_step >= 60_000:
        unit_ms = 60_000.0
    elif raw_step >= 1000:
        unit_ms = 1000.0
    else:
        unit_ms = 1.0
    scaled_raw_step = raw_step / unit_ms
    exponent = math.floor(math.log10(scaled_raw_step)) if raw_step > 0 else 0
    candidates: list[tuple[tuple[float, ...], list[float], float]] = []
    for power in range(exponent - 2, exponent + 3):
        magnitude = 10.0**power * unit_ms
        for factor in _TIMELINE_NICE_STEP_FACTORS:
            step = factor * magnitude
            values = _timeline_tick_values_for_step(
                timeline_end_ms,
                step_ms=step,
                plot_width=layout.plot_width,
            )
            if not values:
                continue
            count = len(values)
            labels, positions, overlap_count, minimum_slack, balance_penalty = (
                _timeline_tick_geometry(
                    values,
                    timeline_end_ms=timeline_end_ms,
                    plot_width=layout.plot_width,
                    step_ms=step,
                )
            )
            duplicate_count = len(labels) - len(set(labels))
            non_monotonic_count = sum(
                right <= left for left, right in zip(positions, positions[1:])
            )
            range_penalty = float(max(0, 5 - count) + max(0, count - 10))
            target_penalty = abs(count - target_count)
            step_penalty = abs(math.log10(step / raw_step)) if raw_step > 0 else 0.0
            candidates.append(
                (
                    (
                        float(overlap_count + duplicate_count + non_monotonic_count),
                        range_penalty,
                        max(0.0, -minimum_slack),
                        balance_penalty,
                        float(target_penalty),
                        step_penalty,
                    ),
                    values,
                    step,
                )
            )
    if not candidates:
        return [0.0, timeline_end_ms], timeline_end_ms
    selected = min(candidates, key=lambda candidate: candidate[0])
    return selected[1], selected[2]


def _build_timeline_ticks(
    timeline_end_ms: float,
    layout: SubagentTimelineLayout,
    *,
    axis: _TimelinePiecewiseAxis | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if axis is not None and axis.folded:
        values, step_ms = _folded_nice_tick_values(axis, layout)
        ticks: list[dict[str, Any]] = []
        grid_lines: list[dict[str, Any]] = []
        for value in values:
            ok, label, left_px, width, edge_class, _, _ = _folded_tick_is_clear(
                value, step_ms=step_ms, axis=axis
            )
            if not ok:
                continue
            tick = {
                "value_ms": value,
                "left_px": f"{left_px:.2f}".rstrip("0").rstrip("."),
                "edge_class": edge_class,
                "label": label,
                "label_width_px": width,
            }
            ticks.append(tick)
            if 0.5 < left_px < layout.plot_width - 0.5:
                grid_lines.append({"left_px": tick["left_px"]})
        return ticks, grid_lines

    values, step_ms = _timeline_nice_tick_values(timeline_end_ms, layout)

    ticks = []
    grid_lines = []
    for index, value in enumerate(values):
        left_px = min(
            layout.plot_width, max(0.0, value / timeline_end_ms * layout.plot_width)
        )
        edge_class = (
            "first" if index == 0 else "last" if index == len(values) - 1 else ""
        )
        tick = {
            "value_ms": value,
            "left_px": f"{left_px:.2f}".rstrip("0").rstrip("."),
            "edge_class": edge_class,
            "label": _format_timeline_tick(value, step_ms),
            "label_width_px": _timeline_tick_label_width(
                _format_timeline_tick(value, step_ms)
            ),
        }
        ticks.append(tick)
        if index not in {0, len(values) - 1}:
            grid_lines.append({"left_px": tick["left_px"]})
    return ticks, grid_lines


def _timeline_status_view(status: Any) -> tuple[str, str, str]:
    status_key = (
        status
        if isinstance(status, str) and status in _TIMELINE_STATUSES
        else "unknown"
    )
    label, symbol = _TIMELINE_STATUS_VIEW[status_key]
    return status_key, label, symbol


def _timeline_is_root_completion(event: NormalizedEvent) -> bool:
    scope = getattr(event.session_scope, "value", event.session_scope)
    return scope == "root" and event.event in {"opencode.session_idle", "omp.run_finished"}


def _timeline_session_name(event: NormalizedEvent) -> str:
    """Extract one safe, useful session name from normalized display fields."""

    if event.provider not in {"opencode", "omp"} or not isinstance(event.fields, list):
        return ""
    for label in ("sessionRootName", "sessionName"):
        for field in event.fields:
            if not isinstance(field, dict) or field.get("label") != label:
                continue
            value = _safe_timeline_display_text(field.get("value"))
            if value and not _SESSION_FALLBACK_RE.fullmatch(value):
                return value
    return ""


def _build_subagent_timeline_view(
    event: NormalizedEvent, *, allow_fold: bool = True
) -> dict[str, Any] | None:
    """Build one root-cycle view from independent subagent and user-wait data."""

    if not _timeline_is_root_completion(event):
        return None

    omp = event.provider == "omp"
    wait_label = "交互／后台观察" if omp else "等待用户"
    reason_labels = _OMP_OBSERVATION_REASON_VIEW if omp else _USER_WAIT_REASON_VIEW
    kind_keys = ("ask", "approval", "plan_review", "background_wait") if omp else ("question", "permission")
    wait_kinds = [
        {"key": kind, "label": " · ".join(_USER_WAIT_KIND_VIEW[kind]),
         "legend": f"{_USER_WAIT_KIND_VIEW[kind][0]} {'观察' if omp else '等待'}"}
        for kind in kind_keys
    ]
    session_name = _timeline_session_name(event)
    timeline = event.subagent_timeline
    wait_timeline = event.user_wait_timeline
    raw_items = timeline.get("items") if isinstance(timeline, dict) else []
    if not isinstance(raw_items, list):
        raw_items = []
    if omp and not any(
        isinstance(part, dict)
        and (part.get(count_key) or part.get("partial"))
        for part, count_key in (
            (timeline, "observedItemCount"),
            (wait_timeline, "observedIntervalCount"),
        )
    ):
        # 无子代理、无交互且观察完整：主卡不展示空时间线，也不生成附图。
        return None
    if len(raw_items) > SUBAGENT_TIMELINE_MAX_ITEMS:
        raise ValueError("subagent timeline items exceed renderer wire limit")
    indexed_items = [
        (index, item)
        for index, item in enumerate(raw_items)
        if isinstance(item, dict) and not _is_auxiliary_timeline_item(item)
    ]

    wait_available = isinstance(wait_timeline, dict)
    raw_wait_intervals = wait_timeline.get("intervals") if wait_available else []
    if not isinstance(raw_wait_intervals, list):
        raw_wait_intervals = []
    if len(raw_wait_intervals) > SUBAGENT_TIMELINE_MAX_ITEMS:
        raise ValueError("user wait timeline intervals exceed renderer wire limit")
    wait_intervals = [item for item in raw_wait_intervals if isinstance(item, dict)]

    if not indexed_items and not wait_available:
        return None

    item_count = len(indexed_items)
    excluded_count = len(raw_items) - item_count
    observed_raw = (
        timeline.get("observedItemCount") if isinstance(timeline, dict) else 0
    )
    observed_count = (
        max(item_count, observed_raw - excluded_count)
        if isinstance(observed_raw, int) and not isinstance(observed_raw, bool)
        else item_count
    )
    truncated = (
        isinstance(timeline, dict) and timeline.get("truncated") is True
    ) or observed_count > item_count
    partial = isinstance(timeline, dict) and timeline.get("partial") is True
    raw_subagent_reasons = (
        timeline.get("partialReasons") if isinstance(timeline, dict) else []
    )
    subagent_reasons = (
        [reason for reason in raw_subagent_reasons if isinstance(reason, str)]
        if isinstance(raw_subagent_reasons, list)
        else []
    )

    wait_observed_raw = (
        wait_timeline.get("observedIntervalCount") if wait_available else 0
    )
    wait_observed_count = (
        max(len(wait_intervals), wait_observed_raw)
        if isinstance(wait_observed_raw, int)
        and not isinstance(wait_observed_raw, bool)
        else len(wait_intervals)
    )
    wait_truncated = wait_available and (
        wait_timeline.get("truncated") is True
        or wait_observed_count > len(wait_intervals)
    )
    wait_partial = wait_available and wait_timeline.get("partial") is True
    raw_wait_reasons = wait_timeline.get("partialReasons") if wait_available else []
    wait_reasons = (
        [reason for reason in raw_wait_reasons if isinstance(reason, str)]
        if isinstance(raw_wait_reasons, list)
        else []
    )

    status_counts = {status: 0 for status in _TIMELINE_STATUSES}
    all_intervals: list[tuple[int, float, float]] = []
    reliable_intervals: list[tuple[float, float]] = []
    missing_count = 0
    max_depth = 1
    observable_boundaries: list[float] = []
    for index, item in indexed_items:
        status_key, _, _ = _timeline_status_view(item.get("status"))
        status_counts[status_key] += 1
        depth = item.get("depth")
        if isinstance(depth, int) and not isinstance(depth, bool):
            max_depth = max(max_depth, depth)
        interval = _timeline_interval(item)
        if interval is None:
            missing_count += 1
        else:
            all_intervals.append((index, interval[0], interval[1]))
            observable_boundaries.append(interval[1])
        reliable_interval = _timeline_reliable_interval(item)
        if reliable_interval is not None:
            reliable_intervals.append(reliable_interval)

    wait_complete_candidates: list[tuple[dict[str, Any], float, float]] = []
    wait_censored_count = 0
    for interval in wait_intervals:
        complete_interval = _user_wait_complete_interval(interval)
        if complete_interval is not None:
            wait_complete_candidates.append(
                (interval, complete_interval[0], complete_interval[1])
            )
            observable_boundaries.append(complete_interval[1])
            continue
        boundary = _user_wait_boundary(interval)
        if boundary is not None:
            observable_boundaries.append(boundary)
            wait_censored_count += 1
        elif omp:
            wait_censored_count += 1

    missing_ratio = missing_count / item_count if item_count else 0.0
    parallel_indices, overlap_pairs = _timeline_overlap_data(all_intervals)
    observed_peak = _timeline_peak_concurrency(
        [(start, end) for _, start, end in all_intervals]
    )
    reliable_peak = _timeline_peak_concurrency(reliable_intervals)
    raw_total_duration_ms = event.task_duration_ms
    total_duration_ms = (
        float(raw_total_duration_ms)
        if raw_total_duration_ms is not None
        and _is_finite_timeline_number(raw_total_duration_ms)
        else None
    )
    axis_uses_root_duration = total_duration_ms is not None
    timeline_end_ms = (
        total_duration_ms
        if total_duration_ms is not None
        else max(observable_boundaries, default=0.0)
    )
    plot_scale_end_ms = max(1.0, timeline_end_ms)
    clipped_reliable_intervals: list[tuple[float, float]] = []
    subagent_interval_clipped = False
    for start, end in reliable_intervals:
        clipped_start, clipped_end, intersects, clipped = (
            _timeline_complete_span_on_axis(start, end, axis_end_ms=timeline_end_ms)
        )
        subagent_interval_clipped = subagent_interval_clipped or clipped
        if intersects and clipped_end > clipped_start:
            clipped_reliable_intervals.append((clipped_start, clipped_end))

    wait_complete_intervals: list[tuple[float, float]] = []
    wait_complete_kind_counts = dict.fromkeys(kind_keys, 0)
    wait_kind_intervals: dict[str, list[tuple[float, float]]] = {kind: [] for kind in kind_keys}
    wait_interval_clipped = False
    wait_counted_candidate_ids: set[int] = set()
    wait_clipped_candidate_ids: set[int] = set()
    for interval, start, end in wait_complete_candidates:
        clipped_start, clipped_end, intersects, clipped = (
            _timeline_complete_span_on_axis(start, end, axis_end_ms=timeline_end_ms)
        )
        if clipped:
            wait_interval_clipped = True
            wait_clipped_candidate_ids.add(id(interval))
        if not intersects:
            continue
        wait_counted_candidate_ids.add(id(interval))
        wait_complete_intervals.append((clipped_start, clipped_end))
        kind = interval.get("kind")
        if kind in wait_complete_kind_counts:
            wait_complete_kind_counts[kind] += 1
            wait_kind_intervals[kind].append((clipped_start, clipped_end))
    coverage_union_ms = _timeline_coverage_union_ms(
        reliable_intervals, total_duration_ms
    ) if not omp or (isinstance(timeline, dict) and (not partial or reliable_intervals)) else None
    coverage_rate = _timeline_coverage_rate(coverage_union_ms, total_duration_ms)
    wait_union_ms = (
        _timeline_interval_union_ms(
            wait_complete_intervals, axis_end_ms=timeline_end_ms
        )
        if wait_available and (not omp or wait_complete_intervals or not wait_partial)
        else None
    )
    wait_rate = (
        _timeline_coverage_rate(wait_union_ms, total_duration_ms)
        if wait_union_ms is not None
        else None
    )
    known_union_ms = (
        _timeline_interval_union_ms(
            [*clipped_reliable_intervals, *wait_complete_intervals],
            axis_end_ms=total_duration_ms,
        )
        if total_duration_ms is not None and total_duration_ms > 0
        else None
    )

    complexity_score = max(0, item_count - SUBAGENT_TIMELINE_SIMPLE_BASE_ITEMS)
    complexity_score += 2 * max(0, max_depth - SUBAGENT_TIMELINE_SIMPLE_MAX_DEPTH)
    complexity_score += 2 * max(
        0, observed_peak - SUBAGENT_TIMELINE_SIMPLE_MAX_CONCURRENCY
    )
    if overlap_pairs >= 2:
        complexity_score += 1
    if partial:
        complexity_score += 1
    if truncated:
        complexity_score += 2

    if item_count == 0:
        mode = "summary"
    elif missing_ratio > SUBAGENT_TIMELINE_MISSING_RATIO_LIMIT:
        mode = "degraded"
    else:
        hard_complex = (
            max_depth > SUBAGENT_TIMELINE_SIMPLE_MAX_DEPTH
            or observed_peak > SUBAGENT_TIMELINE_SIMPLE_MAX_CONCURRENCY
            or truncated
        )
        mode = (
            "complex"
            if hard_complex
            or complexity_score >= SUBAGENT_TIMELINE_COMPLEXITY_THRESHOLD
            else "simple"
        )
    if wait_available and (wait_intervals or wait_partial or wait_truncated):
        mode = "complex"

    item_views: list[dict[str, Any]] = []
    cycle_numbers: dict[str, int] = {}
    for index, item in indexed_items:
        status_class, status_label, status_symbol = _timeline_status_view(
            item.get("status")
        )
        name = _safe_timeline_display_text(item.get("name"), fallback="未命名子任务")
        if omp:
            cycle_ref = str(item.get("cycleRef", ""))
            cycle_number = cycle_numbers.setdefault(cycle_ref, len(cycle_numbers) + 1)
            name += f" · 周期 {cycle_number} / 段 {item.get('attempt', 1)}"
        agent = _safe_timeline_display_text(item.get("agent"))
        model = _safe_timeline_display_text(item.get("model"))
        model_variant = _safe_timeline_display_text(item.get("modelVariant"))
        identity = _timeline_identity_from_item(item)
        depth = item.get("depth")
        depth_value = (
            depth if isinstance(depth, int) and not isinstance(depth, bool) else 1
        )
        depth_class = min(4, max(1, depth_value))
        interval = _timeline_interval(item)
        reliable_interval = _timeline_reliable_interval(item)
        duration = item.get("durationMs")
        duration_label = None
        if (
            reliable_interval is not None
            and isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and math.isfinite(duration)
            and duration >= 0
            and item.get("timingQuality") != "partial"
        ):
            duration_label = format_duration_ms(duration)

        meta_labels: list[str] = []
        if reliable_interval is not None:
            meta_labels.append(f"+{_format_timeline_scale(reliable_interval[0])}")
            if duration_label:
                meta_labels.append(duration_label)
        elif interval is not None or item.get("timingQuality") == "partial":
            meta_labels.append("区间不完整")
        else:
            meta_labels.append("时间未定位")
        timing_label = (
            duration_label
            if duration_label
            else "区间不完整"
            if interval is None or item.get("timingQuality") == "partial"
            else "已定位"
        )
        item_views.append(
            {
                "source_index": index,
                "name": name,
                "agent": agent,
                "model": model,
                "model_variant": model_variant,
                "identity": identity,
                "status_class": status_class,
                "status_label": status_label,
                "status_symbol": status_symbol,
                "depth_class": depth_class,
                "parallel": index in parallel_indices,
                "meta_labels": meta_labels,
                "located": interval is not None,
                "partial_interval": interval is not None
                and item.get("timingQuality") == "partial",
                "interval_start": interval[0] if interval is not None else None,
                "interval_end": interval[1] if interval is not None else None,
                "timing_label": timing_label,
                "sort_start": interval[0] if interval is not None else math.inf,
            }
        )

    item_views.sort(key=lambda item: (item["sort_start"], item["source_index"]))
    wait_row_height = 70 if mode == "complex" else 0
    observed_kinds = [kind for kind in kind_keys if any(interval.get("kind") == kind for interval in wait_intervals)]
    wait_track_count = max(1, len(observed_kinds)) if omp else 1
    fold_intervals = (
        _compute_omp_fold_intervals(
            omp=omp,
            timeline_available=isinstance(timeline, dict),
            indexed_items=indexed_items,
            wait_intervals=wait_intervals,
            timeline_end_ms=timeline_end_ms,
        )
        if allow_fold and mode == "complex"
        else []
    )
    layout = _build_subagent_timeline_layout(
        item_views,
        timeline_end_ms=plot_scale_end_ms,
        max_depth=max_depth,
        extra_located_rows_height=wait_row_height * wait_track_count,
        include_session_context=bool(session_name),
        include_fold_banner=bool(fold_intervals),
    )
    axis = _build_piecewise_timeline_axis(
        timeline_end_ms=timeline_end_ms,
        plot_scale_end_ms=plot_scale_end_ms,
        plot_width=layout.plot_width,
        fold_intervals=fold_intervals,
    )
    if not axis.folded and fold_intervals:
        layout = _build_subagent_timeline_layout(
            item_views,
            timeline_end_ms=plot_scale_end_ms,
            max_depth=max_depth,
            extra_located_rows_height=wait_row_height * wait_track_count,
            include_session_context=bool(session_name),
            include_fold_banner=False,
        )
        axis = _build_piecewise_timeline_axis(
            timeline_end_ms=timeline_end_ms,
            plot_scale_end_ms=plot_scale_end_ms,
            plot_width=layout.plot_width,
            fold_intervals=[],
        )
    linear_px_per_ms = axis.linear_px_per_ms
    px_per_ms: float | None = None if axis.folded else linear_px_per_ms
    for item in item_views:
        interval_start = item.pop("interval_start", None)
        interval_end = item.pop("interval_end", None)
        if isinstance(interval_start, (int, float)) and isinstance(
            interval_end, (int, float)
        ):
            clipped_start, clipped_end = _timeline_clip_span(
                float(interval_start),
                float(interval_end),
                axis_end_ms=timeline_end_ms,
            )
            duration_ms = clipped_end - clipped_start
            if axis.folded:
                actual_left_px = axis.map_ms(clipped_start)
                actual_width_px = axis.map_ms(clipped_end) - actual_left_px
            else:
                actual_left_px = clipped_start * linear_px_per_ms
                actual_width_px = duration_ms * linear_px_per_ms
            visual_width_px = (
                max(float(SUBAGENT_TIMELINE_MIN_BAR_WIDTH), actual_width_px)
                if duration_ms > 0
                else 2.0
            )
            visual_width_px = min(float(layout.plot_width), visual_width_px)
            linear_seg = (
                axis.linear_segment_for_span(clipped_start, clipped_end)
                if axis.folded and duration_ms > 0
                else None
            )
            if (
                linear_seg is not None
                and actual_width_px < SUBAGENT_TIMELINE_MIN_BAR_WIDTH
                and linear_seg.width_px >= visual_width_px
            ):
                visual_left_px = max(
                    linear_seg.px_start,
                    min(actual_left_px, linear_seg.px_end - visual_width_px),
                )
            else:
                visual_left_px = min(
                    actual_left_px, max(0.0, layout.plot_width - visual_width_px)
                )
            item["left_px"] = f"{visual_left_px:.2f}".rstrip("0").rstrip(".")
            item["width_px"] = f"{visual_width_px:.2f}".rstrip("0").rstrip(".")
            item["minimum_width_applied"] = (
                duration_ms > 0 and actual_width_px < SUBAGENT_TIMELINE_MIN_BAR_WIDTH
            )
        else:
            item["left_px"] = "0"
            item["width_px"] = "0"
            item["minimum_width_applied"] = False
        item.pop("sort_start", None)
        item.pop("source_index", None)

    wait_interval_views: list[dict[str, Any]] = []
    for interval in wait_intervals:
        state = interval.get("intervalState")
        raw_kind = interval.get("kind")
        kind = (
            raw_kind
            if isinstance(raw_kind, str) and raw_kind in _USER_WAIT_KIND_VIEW
            else "question"
        )
        kind_label, kind_cn = _USER_WAIT_KIND_VIEW[kind]
        raw_result = interval.get("result")
        result_label = (
            _USER_WAIT_RESULT_VIEW.get(raw_result, "")
            if isinstance(raw_result, str)
            else ""
        )
        complete_interval = _user_wait_complete_interval(interval)
        if complete_interval is not None:
            if id(interval) not in wait_counted_candidate_ids:
                continue
            visual_start, visual_end = complete_interval
            state_label = result_label or "已完成"
            clipped_start, clipped_end = _timeline_clip_span(
                visual_start, visual_end, axis_end_ms=timeline_end_ms
            )
            timing_label = format_duration_ms(clipped_end - clipped_start)
            title = f"{kind_label}（{kind_cn}）· {state_label} · {timing_label}"
            if id(interval) in wait_clipped_candidate_ids:
                title += " · 按根任务边界裁剪"
            state_class = "complete"
        elif state == "right_censored":
            boundary = _user_wait_boundary(interval)
            visual_start = boundary if boundary is not None else 0.0
            visual_end = timeline_end_ms
            state_label = "仍在等待"
            timing_label = "未计入时长"
            title = (
                f"{kind_label}（{kind_cn}）· 结束边界未知："
                "从已观测开始延伸至时间轴尾，不计入等待时长"
            )
            state_class = "right-censored"
        elif state == "left_censored":
            boundary = _user_wait_boundary(interval)
            visual_start = 0.0
            visual_end = boundary if boundary is not None else 0.0
            state_label = "仅见结束"
            timing_label = "未计入时长"
            title = (
                f"{kind_label}（{kind_cn}）· 开始边界未知："
                "仅观测到结束边界，不计入等待时长"
            )
            state_class = "left-censored"
        else:
            continue
        clipped_start, clipped_end = _timeline_clip_span(
            visual_start, visual_end, axis_end_ms=timeline_end_ms
        )
        visual_span_ms = clipped_end - clipped_start
        if axis.folded:
            actual_left_px = axis.map_ms(clipped_start)
            actual_width_px = axis.map_ms(clipped_end) - actual_left_px
        else:
            actual_left_px = clipped_start * linear_px_per_ms
            actual_width_px = visual_span_ms * linear_px_per_ms
        spans_fold = axis.folded and any(
            max(clipped_start, fold.start_ms) < min(clipped_end, fold.end_ms)
            for fold in axis.folds
        )
        minimum = (
            6.0 if state_class != "complete" else float(SUBAGENT_TIMELINE_MIN_BAR_WIDTH)
        )
        visual_width_px = max(minimum, actual_width_px) if visual_span_ms > 0 else 4.0
        visual_width_px = min(float(layout.plot_width), visual_width_px)
        visual_left_px = min(
            actual_left_px, max(0.0, layout.plot_width - visual_width_px)
        )
        wait_interval_views.append(
            {
                "kind": kind,
                "kind_label": kind_label,
                "state_class": state_class,
                "state_label": state_label,
                "timing_label": timing_label,
                "title": title,
                "left_px": f"{visual_left_px:.2f}".rstrip("0").rstrip("."),
                "width_px": f"{visual_width_px:.2f}".rstrip("0").rstrip("."),
                "counted_duration": state_class == "complete",
                "spans_fold": spans_fold,
                "_clipped_start_ms": clipped_start,
                "_clipped_end_ms": clipped_end,
            }
        )

    complete_wait_count = len(wait_complete_intervals)
    wait_observation_limited = bool(
        wait_partial
        or wait_truncated
        or wait_reasons
        or wait_censored_count
        or wait_interval_clipped
    )
    if not wait_available:
        wait_summary_text = f"{wait_label}：不可用"
        wait_summary_detail = "客户端未提供等待观测"
        wait_state_label = "信息不可用"
        wait_state_time = "不可推断为 0"
    elif wait_observation_limited:
        if complete_wait_count and wait_union_ms is not None:
            wait_summary_text = (
                f"{wait_label}至少 {format_duration_ms(wait_union_ms)}"
                f" · 至少 {complete_wait_count} 次"
            )
            wait_state_time = f"至少 {format_duration_ms(wait_union_ms)}"
        else:
            wait_summary_text = f"{wait_label}不完整 · 当前展示中无可计时完整区间"
            wait_state_time = "不显示精确总量"
        wait_detail_parts = [
            reason_labels.get(reason, "部分观测不可用")
            for reason in wait_reasons
        ]
        if wait_interval_clipped:
            wait_detail_parts.append("按根任务边界裁剪")
        wait_summary_detail = (
            " · ".join(dict.fromkeys(wait_detail_parts)) or "部分观测不可用"
        )
        wait_state_label = "观测不完整"
    else:
        wait_summary_text = (
            f"{wait_label} {format_duration_ms(wait_union_ms or 0)}"
            f" · {complete_wait_count} 次"
        )
        wait_summary_detail = "" if omp else "观测完整"
        wait_state_label = "观测完整"
        wait_state_time = format_duration_ms(wait_union_ms or 0)

    wait_kind_parts = [
        f"{_USER_WAIT_KIND_VIEW[kind][0]} {count}"
        for kind, count in wait_complete_kind_counts.items()
        if count
    ]
    if wait_kind_parts:
        wait_summary_detail += " · " + " · ".join(wait_kind_parts)
    wait_summary_detail = wait_summary_detail.removeprefix(" · ")
    if wait_censored_count:
        wait_summary_detail += f" · {wait_censored_count} 个边界区间未计时"
    if wait_rate is not None:
        rate_prefix = "已确认至少占" if wait_observation_limited else "占根任务"
        wait_summary_detail += (
            f" · {rate_prefix} {_format_timeline_percentage(wait_rate)}"
        )

    status_parts = [
        f"{_TIMELINE_STATUS_VIEW[status][0]} {count}"
        for status, count in status_counts.items()
        if count
    ]
    summary_text = f"{observed_count} 个子任务" if item_count else "暂无子任务记录"
    if status_parts:
        summary_text += " · " + " · ".join(status_parts)
    if omp:
        summary_text = (
            f"{observed_count} 个子代理观察段 · {len(cycle_numbers)} 个运行周期"
            if observed_count
            else "无子代理观察段"
        )
        if status_parts:
            summary_text += " · " + " · ".join(status_parts)

    observation_limited = (
        partial
        or truncated
        or observed_count > item_count
        or len(reliable_intervals) < item_count
    )
    subagent_unclassified_limited = (
        not isinstance(timeline, dict)
        or observation_limited
        or bool(subagent_reasons)
        or subagent_interval_clipped
    )
    unclassified_observation_limited = (
        subagent_unclassified_limited or not wait_available or wait_observation_limited
    )
    if (
        total_duration_ms is not None
        and total_duration_ms > 0
        and known_union_ms is not None
    ):
        unclassified_ms = max(0.0, total_duration_ms - known_union_ms)
        unclassified_rate = min(
            100.0, max(0.0, unclassified_ms / total_duration_ms * 100)
        )
        unclassified_value = (
            ("至多 " if unclassified_observation_limited else "")
            + format_duration_ms(unclassified_ms)
            + f"（{_format_timeline_percentage(unclassified_rate)}）"
        )
        unclassified_label = "未分类时间 / 占比"
        if unclassified_observation_limited:
            unclassified_label += " · 观测受限"
    else:
        unclassified_ms = None
        unclassified_rate = None
        unclassified_value = "不可计算"
        unclassified_label = "未分类时间 / 占比"
    peak_metric_label = "已观测峰值并发" if observation_limited or omp else "峰值并发"
    coverage_duration_label = (
        "已观测子代理覆盖时长" if omp else "已观测子任务覆盖时长" if observation_limited else "子任务覆盖时长"
    )
    coverage_rate_label = (
        "已观测子代理覆盖率" if omp else "已观测子任务覆盖率" if observation_limited else "子任务覆盖率"
    )
    total_duration_label = "根观察窗口" if omp else "总任务时长"
    timing_parts: list[str] = []
    if reliable_peak:
        timing_parts.append(f"{peak_metric_label} {reliable_peak}")
    timing_parts.append(
        total_duration_label + " "
        + (
            format_duration_ms(total_duration_ms)
            if total_duration_ms is not None
            else "不可用"
        )
    )
    timing_parts.append(
        f"{coverage_duration_label} "
        + (
            format_duration_ms(coverage_union_ms)
            if coverage_union_ms is not None
            else "不可用"
        )
    )
    timing_parts.append(
        f"{coverage_rate_label} "
        + (
            _format_timeline_percentage(coverage_rate)
            if coverage_rate is not None
            else "不可用"
        )
    )
    timing_summary = "" if omp and not observed_count else " · ".join(timing_parts)

    flags: list[str] = []
    if partial:
        flags.append("部分数据")
    if truncated:
        flags.append("记录已截断")
    if observed_count > item_count:
        flags.append(f"已记录 {item_count}/{observed_count}")
    if missing_count:
        flags.append(f"{missing_count} 项时间不完整")
    if subagent_interval_clipped:
        flags.append("子任务区间按根任务边界裁剪")
    if max_depth > 1:
        flags.append("包含嵌套执行")
    if not axis_uses_root_duration:
        flags.append("时间轴仅到已观测边界")
    if not wait_available:
        flags.append("等待信息不可用")
    elif wait_observation_limited:
        flags.append(f"{wait_label}不完整")
    if omp:
        flags.extend(reason_labels.get(reason, "观察不完整") for reason in subagent_reasons)

    if mode == "degraded":
        notice = "部分时间数据缺失，以下仅按已观测信息展示。"
    elif mode == "complex":
        notice = "流程较复杂，主卡仅展示关键摘要。"
    elif partial:
        notice = "部分执行区间不完整，未显示精确耗时。"
    else:
        notice = ""
    if omp:
        # 完整观察不重复免责声明；只有缺口、截断或降级时提示统计范围。
        notice = (
            "部分观察边界缺失或被截断，统计仅覆盖已观测范围；未分类时间不是主代理执行时间。"
            if observation_limited or partial or mode == "degraded"
            else ""
        )

    main_items = item_views[:SUBAGENT_TIMELINE_MAIN_ITEM_LIMIT]
    main_hidden_count = max(0, observed_count - len(main_items))
    metrics = [
        {"value": str(observed_count), "label": "子代理观察段" if omp else "子任务数"},
        {
            "value": str(reliable_peak) if reliable_peak else "—",
            "label": peak_metric_label,
        },
        {
            "value": format_duration_ms(total_duration_ms)
            if total_duration_ms is not None
            else "不可用",
            "label": total_duration_label,
        },
        {
            "value": format_duration_ms(coverage_union_ms)
            if coverage_union_ms is not None
            else "不可用",
            "label": coverage_duration_label,
        },
        {
            "value": _format_timeline_percentage(coverage_rate)
            if coverage_rate is not None
            else "不可用",
            "label": coverage_rate_label,
        },
        {
            "value": unclassified_value,
            "label": unclassified_label,
        },
    ]

    located_items = [item for item in item_views if item["located"]]
    unlocated_items = [item for item in item_views if not item["located"]]
    gantt_displayed_count = len(item_views)
    observation_subtitle = " · 指标按已观测范围计算" if observation_limited else ""
    if timeline_end_ms > 0:
        axis_ticks, grid_lines = _build_timeline_ticks(
            timeline_end_ms, layout, axis=axis
        )
    else:
        axis_ticks = [
            {
                "value_ms": 0.0,
                "left_px": "0",
                "edge_class": "first",
                "label": "0",
                "label_width_px": _timeline_tick_label_width("0"),
            }
        ]
        grid_lines = []
    fold_segment_views = [
        {
            "start_ms": fold.start_ms,
            "end_ms": fold.end_ms,
            "duration_ms": fold.duration_ms,
            "left_px": f"{fold.px_start:.2f}".rstrip("0").rstrip("."),
            "width_px": f"{fold.width_px:.2f}".rstrip("0").rstrip("."),
            "center_px": f"{(fold.px_start + fold.width_px / 2):.2f}".rstrip("0").rstrip("."),
            "duration_label": _format_timeline_scale(fold.duration_ms),
            "break_label": f"折叠 {_format_timeline_scale(fold.duration_ms)}",
        }
        for fold in axis.folds
    ]
    axis_segment_views = [
        {
            "kind": segment.kind,
            "start_ms": segment.start_ms,
            "end_ms": segment.end_ms,
            "duration_ms": segment.duration_ms,
            "left_px": f"{segment.px_start:.2f}".rstrip("0").rstrip("."),
            "width_px": f"{segment.width_px:.2f}".rstrip("0").rstrip("."),
        }
        for segment in axis.segments
    ]
    fold_total_ms = axis.folded_duration_ms
    fold_summary_text = (
        f"已折叠 {len(fold_segment_views)} 段交互等待，共 {format_duration_ms(fold_total_ms)}"
        if axis.folded
        else ""
    )
    fold_summary_detail = (
        "仅折叠无子代理并发的完整交互等待 · 其余时段保持统一线性比例尺"
        if axis.folded
        else ""
    )
    subtitle = (
        f"观测 {observed_count} 个 · 本图展示 {gantt_displayed_count} 个"
        f" · 时间相对根任务起点{observation_subtitle}"
        if item_count
        else "无子任务区间 · 时间相对根任务起点"
    )
    if wait_available:
        subtitle += " · 含交互／后台观察轨道" if omp else " · 含用户等待轨道"

    def _track_fold_notches(intervals: list[dict[str, Any]]) -> list[dict[str, str]]:
        if not axis.folded:
            return []
        notches: list[dict[str, str]] = []
        for fold, fold_view in zip(axis.folds, fold_segment_views):
            if any(
                max(float(item["_clipped_start_ms"]), fold.start_ms)
                < min(float(item["_clipped_end_ms"]), fold.end_ms)
                for item in intervals
            ):
                notches.append({"center_px": fold_view["center_px"]})
        return notches

    wait_tracks = [{
        "label": wait_label, "kinds": wait_kinds, "intervals": wait_interval_views,
        "fold_notches": _track_fold_notches(wait_interval_views),
        "state_label": wait_state_label, "state_time": wait_state_time,
    }]
    wait_visible = not omp or not wait_available or bool(observed_kinds) or wait_observation_limited
    if omp and observed_kinds:
        wait_tracks = []
        for kind in observed_kinds:
            counted = wait_kind_intervals[kind]
            measured = _timeline_interval_union_ms(counted, axis_end_ms=timeline_end_ms)
            track_intervals = [item for item in wait_interval_views if item["kind"] == kind]
            wait_tracks.append({
                "label": f"{_USER_WAIT_KIND_VIEW[kind][0]}观察",
                "kinds": [item for item in wait_kinds if item["key"] == kind],
                "intervals": track_intervals,
                "fold_notches": _track_fold_notches(track_intervals),
                "state_label": "观察受限" if wait_observation_limited else "已观测区间",
                "state_time": (("至少 " if wait_observation_limited else "") + format_duration_ms(measured))
                if counted else "未计时",
            })
    for wait_item in wait_interval_views:
        wait_item.pop("_clipped_start_ms", None)
        wait_item.pop("_clipped_end_ms", None)
    if not wait_visible:
        wait_tracks = []
    return {
        "mode": mode,
        "observation_only": omp,
        "wait_visible": wait_visible,
        "section_label": "OMP 观察时间线" if omp else "根任务时间线" if wait_available else "子任务执行",
        "timeline_title": "OMP 运行观察时间线" if omp else "根任务执行时间线",
        "interval_label": "公开事件观察区间" if omp else "执行区间",
        "axis_name": "观察 / 子代理" if omp else "等待 / 子任务",
        "status_legend": [{"key": status, "label": _TIMELINE_STATUS_VIEW[status][0]} for status in _TIMELINE_STATUSES if (status not in {"cancelled"} if omp else status not in {"aborted", "continued"})],
        "wait_kinds": wait_kinds,
        "wait_tracks": wait_tracks,
        "complexity_score": complexity_score,
        "item_count": item_count,
        "observed_count": observed_count,
        "max_depth": max_depth,
        "peak_concurrency": observed_peak,
        "reliable_peak_concurrency": reliable_peak,
        "total_duration_ms": total_duration_ms,
        "coverage_union_ms": coverage_union_ms,
        "coverage_rate": coverage_rate,
        "known_union_ms": known_union_ms,
        "unclassified_ms": unclassified_ms,
        "unclassified_rate": unclassified_rate,
        "unclassified_observation_limited": unclassified_observation_limited,
        "missing_count": missing_count,
        "missing_ratio": missing_ratio,
        "partial": partial,
        "truncated": truncated,
        "summary_text": summary_text,
        "timing_summary": timing_summary,
        "flags": flags,
        "notice": notice,
        "main_items": main_items,
        "main_hidden_count": main_hidden_count,
        "metrics": metrics,
        "session_name": session_name,
        "subtitle": subtitle,
        "layout": layout.to_view(),
        "timeline_end_ms": timeline_end_ms,
        "timeline_end_source": "root_duration"
        if axis_uses_root_duration
        else "observed_boundary",
        "px_per_ms": px_per_ms,
        "linear_px_per_ms": linear_px_per_ms,
        "axis_folded": axis.folded,
        "axis_segments": axis_segment_views,
        "fold_segments": fold_segment_views,
        "fold_count": len(fold_segment_views),
        "fold_total_ms": fold_total_ms,
        "fold_summary_text": fold_summary_text,
        "fold_summary_detail": fold_summary_detail,
        "axis_ticks": axis_ticks,
        "grid_lines": grid_lines,
        "gantt_items": located_items,
        "unlocated_items": unlocated_items,
        "wait_available": wait_available,
        "wait_partial": wait_partial,
        "wait_truncated": wait_truncated,
        "wait_observation_limited": wait_observation_limited,
        "wait_interval_clipped": wait_interval_clipped,
        "wait_observed_count": wait_observed_count,
        "wait_complete_count": complete_wait_count,
        "wait_union_ms": wait_union_ms,
        "wait_rate": wait_rate,
        "wait_summary_text": wait_summary_text,
        "wait_summary_detail": wait_summary_detail,
        "wait_state_label": wait_state_label,
        "wait_state_time": wait_state_time,
        "wait_intervals": wait_interval_views,
        "wait_row_height": wait_row_height,
    }


def _create_sandbox(autoescape: bool = False) -> SandboxedEnvironment:
    """创建 Jinja2 sandbox 环境。

    SandboxedEnvironment 默认已限制危险操作。
    模板上下文只注入 event 对象，不暴露 Python 内置函数。
    """
    env = SandboxedEnvironment(
        loader=BaseLoader(),
        autoescape=autoescape,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.clear()
    env.globals["namespace"] = Namespace
    env.filters["inline_code"] = _render_inline_code
    return env


class _HTMLPolicyParser(HTMLParser):
    """检查模板和渲染 HTML 的危险标签与属性。"""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._check(tag, attrs)

    def _check(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _FORBIDDEN_TAGS:
            raise ValueError(f"HTML 标签不允许: {tag}")
        lowered = {name.lower(): (value or "") for name, value in attrs}
        if any(name.startswith("on") for name in lowered):
            raise ValueError("HTML 事件属性不允许")
        if tag == "meta":
            http_equiv = lowered.get("http-equiv", "").lower()
            if http_equiv == "refresh":
                raise ValueError("meta refresh 不允许")
            if http_equiv == "content-security-policy":
                raise ValueError("不允许手动设置 CSP")
        for name, value in lowered.items():
            compact = re.sub(r"[\x00-\x20]+", "", value).lower()
            if "javascript:" in compact:
                raise ValueError("javascript URL 不允许")
            if name == "style" and _CSS_DANGEROUS.search(value):
                raise ValueError("危险 CSS 不允许")
            if name in {"src", "action", "poster", "data"}:
                if _EXTERNAL_RESOURCE.search(compact):
                    raise ValueError("外部资源不允许")
            if name == "href" and compact:
                if tag != "a" and _EXTERNAL_RESOURCE.search(compact):
                    raise ValueError("外部资源不允许")
                if tag == "a" and not (
                    compact.startswith("http://")
                    or compact.startswith("https://")
                    or compact.startswith("#")
                ):
                    raise ValueError("链接协议不允许")


def validate_html_policy(html: str) -> None:
    """执行严格 HTML/CSS/外部资源策略校验。"""
    if not isinstance(html, str):
        raise ValueError("HTML 必须是字符串")
    if _CSS_DANGEROUS.search(html):
        raise ValueError("危险 CSS 不允许")
    parser = _HTMLPolicyParser(convert_charrefs=True)
    parser.feed(html)
    parser.close()


def validate_html_template(template_str: str) -> None:
    """校验 HTML 模板策略并提前编译。"""
    validate_html_policy(template_str)
    _create_sandbox(autoescape=True).from_string(template_str)


def normalize_preview_event(event: Any) -> dict[str, Any]:
    """校验并复制 preview event，拒绝超限和敏感键。"""
    if not isinstance(event, dict):
        raise ValueError("event 必须是 JSON object")
    nodes = 0

    def walk(value: Any, depth: int) -> Any:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_PREVIEW_NODES:
            raise ValueError("event 节点数超过限制")
        if depth > MAX_PREVIEW_DEPTH:
            raise ValueError("event 深度超过限制")
        if isinstance(value, dict):
            if len(value) > MAX_PREVIEW_CONTAINER:
                raise ValueError("event 单容器元素数超过限制")
            result: dict[str, Any] = {}
            for key, child in value.items():
                if not isinstance(key, str):
                    raise ValueError("event object key 必须是字符串")
                normalized_key = re.sub(r"[^a-z0-9]", "", key.lower())
                if any(marker in normalized_key for marker in _SENSITIVE_KEYS):
                    raise ValueError("event 包含敏感键")
                result[key] = walk(child, depth + 1)
            return result
        if isinstance(value, list):
            if len(value) > MAX_PREVIEW_CONTAINER:
                raise ValueError("event 单容器元素数超过限制")
            return [walk(child, depth + 1) for child in value]
        if isinstance(value, str):
            if len(value) > MAX_PREVIEW_STRING:
                raise ValueError("event 字符串超过限制")
            return value
        if isinstance(value, bool) or value is None:
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError("event 数字必须是 finite")
            return value
        raise ValueError("event 包含非 JSON 值")

    normalized = walk(event, 0)
    canonical = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if len(canonical) > MAX_PREVIEW_EVENT_BYTES:
        raise ValueError("event canonical JSON 超过 64KiB")
    return normalized


def _inject_csp(html: str) -> str:
    match = re.search(r"<head(?:\s[^>]*)?>", html, re.I)
    if match:
        return html[: match.end()] + CSP_META + html[match.end() :]
    return CSP_META + html


def render_html_template(template_str: str, event: dict[str, Any]) -> str:
    """使用仅含 event 根变量的 sandbox 渲染并校验 HTML。"""
    validate_html_template(template_str)
    env = _create_sandbox(autoescape=True)
    result = env.from_string(template_str).render(event=event)
    if len(result.encode("utf-8")) > MAX_RENDERED_HTML_BYTES:
        raise ValueError("渲染后 HTML 超过 2MiB")
    validate_html_policy(result)
    return _inject_csp(result)


def render_preview(template_str: str, event: Any, canvas_width: Any) -> tuple[str, int]:
    """校验 preview 输入并返回不持久化的 HTML 与宽度。"""
    if isinstance(canvas_width, bool) or not isinstance(canvas_width, int):
        raise ValueError("canvas_width 必须是整数")
    if not 320 <= canvas_width <= 2048:
        raise ValueError("canvas_width 必须在 320..2048")
    normalized = normalize_preview_event(event)
    return render_html_template(template_str, normalized), canvas_width


def render_text(
    event: NormalizedEvent,
    template_str: str | None = None,
    display_context: DisplayContext | None = None,
) -> str:
    """使用 Jinja2 sandbox 将标准化事件渲染为纯文本。

    Args:
        event: 标准化事件对象。
        template_str: Jinja2 模板字符串，None 使用默认模板。

    Returns:
        渲染后的纯文本字符串。

    Raises:
        jinja2.exceptions.TemplateError: 模板渲染失败。
    """
    if template_str is None:
        template_str = DEFAULT_TEXT_TEMPLATE

    env = _create_sandbox()
    template = env.from_string(template_str)
    result = template.render(
        event=build_display_event_data(event.to_dict(), display_context=display_context)
    )
    return result


def render_text_default(
    event: NormalizedEvent, display_context: DisplayContext | None = None
) -> str:
    """将标准化事件渲染为默认纯文本，兼容结构化事件与 Markdown 正文。"""
    if event.provider == "markdown" and isinstance(event.markdown, str):
        body = render_markdown_text(event.markdown)
        return (
            f"[{event.source.get('name', 'Markdown')}] {event.title}\n\n{body}".strip()
        )

    data = build_display_event_data(event.to_dict(), display_context=display_context)
    lines: list[str] = []

    source_name = _get(data, ["source", "name"], "unknown")
    title = _get(data, ["title"], "事件")
    urgent = event.event == "omp.attention_required" and data["action_view"]["urgent"]
    lines.append(f"{'【紧急】' if urgent else ''}[{source_name}] {title}")
    lines.append(
        f"状态：{_get(data, ['status_display'], _get(data, ['status'], '未知'))}"
    )
    lines.append("")

    summary = _get(data, ["summary"], "")
    if summary:
        lines.append(summary)

    for field in _get(data, ["fields"], []):
        label = _get(field, ["label"], "")
        value = _get(field, ["value"], "")
        if label or value:
            lines.append(f"{label}：{value}" if label else value)

    _append_subagent_timeline_text(lines, event)

    return "\n".join(lines)


def _append_subagent_timeline_text(
    lines: list[str], event: NormalizedEvent, *, max_items: int = 12
) -> None:
    """Append a bounded, non-visual summary from the shared root timeline."""

    timeline = event.subagent_timeline
    wait_timeline = event.user_wait_timeline
    omp = event.provider == "omp"
    if not _timeline_is_root_completion(event):
        return
    if omp and _build_subagent_timeline_view(event) is None:
        return
    if not isinstance(timeline, dict):
        if not isinstance(wait_timeline, dict):
            return
        view = _build_subagent_timeline_view(event)
        if view is None:
            return
        lines.append("")
        lines.append(f"{view['section_label']}：")
        if omp and view["notice"]:
            lines.append(str(view["notice"]))
        _append_timeline_aggregate_text(lines, view)
        return

    lines.append("")
    lines.append("OMP 观察时间线：" if omp else "子任务时间线：")
    observed = timeline.get("observedItemCount")
    displayed = timeline.get("displayedItemCount")
    if isinstance(observed, int) and isinstance(displayed, int):
        lines.append(f"{'观察段数' if omp else '任务数'}：{observed}（展示 {displayed}）")

    states: list[str] = []
    if timeline.get("partial") is True:
        states.append("部分数据")
    if timeline.get("truncated") is True:
        states.append("已截断")
    if states or not omp:
        lines.append(f"状态：{'、'.join(states) if states else '完整'}")

    items = timeline.get("items")
    if not isinstance(items, list):
        return
    visible_items = [item for item in items if isinstance(item, dict)]
    cycle_numbers = {cycle: index + 1 for index, cycle in enumerate(dict.fromkeys(item.get("cycleRef") for item in visible_items))} if omp else {}
    for item in visible_items[:max_items]:
        name = _safe_timeline_display_text(item.get("name"))
        identity = _timeline_identity_from_item(item)
        if name:
            label = name
            if identity:
                label = f"{label}（{identity}）"
        elif identity:
            label = identity
        else:
            label = "子任务"
        if omp:
            label += f" · 周期 {cycle_numbers[item.get('cycleRef')]} / 段 {item.get('attempt', 1)}"

        status = item.get("status")
        status_key = status if isinstance(status, str) else ""
        status_text = {
            "running": "运行中",
            "completed": "已完成",
            "failed": "失败",
            "cancelled": "已取消",
            "unknown": "未知",
            "aborted": "已中止",
            "continued": "将续跑",
        }.get(status_key, "未知")
        detail = f"{label}：{status_text}"
        duration = item.get("durationMs")
        timing_quality = item.get("timingQuality")
        partial_reasons = timeline.get("partialReasons")
        clamped = isinstance(partial_reasons, list) and "clamped" in partial_reasons
        if (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and timing_quality in {"observed", "fallback"}
            and not clamped
        ):
            detail += f"，耗时 {format_duration_ms(duration)}"
        elif timing_quality == "partial" or clamped:
            detail += "，区间不完整"
        lines.append(f"- {detail}")

    if len(visible_items) > max_items:
        lines.append(f"其余 {len(visible_items) - max_items} 个{'观察段' if omp else '任务'}未展开")
    if (
        isinstance(observed, int)
        and isinstance(displayed, int)
        and observed > displayed
    ):
        lines.append(f"另有 {observed - displayed} 个{'观察段' if omp else '任务'}未展示")

    view = _build_subagent_timeline_view(event)
    if view is not None:
        if omp:
            for part in (view["timing_summary"], view["notice"]):
                if part:
                    lines.append(str(part))
        _append_timeline_aggregate_text(lines, view)


def _append_timeline_aggregate_text(lines: list[str], view: dict[str, Any]) -> None:
    """Append bounded wait and residual-time summaries without another heading."""

    if view["wait_visible"]:
        lines.append(str(view["wait_summary_text"]))
        if view["wait_summary_detail"]:
            lines.append(str(view["wait_summary_detail"]))
    if view["observation_only"]:
        for track in view["wait_tracks"]:
            lines.append(f"- {track['label']}：{track['state_time']} · {len(track['intervals'])} 个已展示区间")
        if not view["observed_count"]:
            return
    unclassified = next(
        (
            metric
            for metric in view["metrics"]
            if str(metric["label"]).startswith("未分类时间 / 占比")
        ),
        None,
    )
    if unclassified is not None:
        lines.append(f"{unclassified['label']}：{unclassified['value']}")


def prepare_subagent_timeline(event: NormalizedEvent) -> PreparedSubagentTimeline:
    """Create a request-local lazy timeline preparation shared by both images."""

    return PreparedSubagentTimeline(event)


def render_html_data(
    event: NormalizedEvent,
    display_context: DisplayContext | None = None,
    prepared_timeline: PreparedSubagentTimeline | None = None,
    theme: str = DEFAULT_CARD_THEME,
) -> dict[str, Any]:
    """为 HTML 模板准备数据 dict。

    基于 event.to_dict()，添加 HTML 模板所需的辅助字段
    （generated_at、event_time、theme），并将 source 展平为字符串
    （兼容设计师模板对 event.source 的字符串预期）。

    Args:
        event: 标准化事件对象。
        theme: Endpoint 卡片主题，``light`` 或 ``dark``；自定义模板可读取 ``event.theme``。

    Returns:
        包含 event 上下文的 dict：{"event": {...}}。
    """
    _require_card_theme(theme)
    data = build_display_event_data(
        event.to_dict(),
        flatten_source=True,
        display_context=display_context,
    )
    if event.provider == "markdown" and isinstance(event.markdown, str):
        # Raw Markdown 是内部输入，不进入任何内置或自定义 Jinja context。
        # 自定义模板只能读取已由受限 parser 生成的 Markup 和已转义纯文本副本；
        # 即使模板追加 |safe，也无法把原输入中的 HTML 恢复成标签。
        data.pop("markdown", None)
        data["markdown_html"] = render_markdown_html(event.markdown)
        data["markdown_text"] = Markup.escape(render_markdown_text(event.markdown))

    # 添加辅助时间字段
    data["generated_at"] = format_timestamp(
        datetime.now(timezone.utc).isoformat(), display_context
    )
    data["event_time"] = format_timestamp(data.get("emitted_at", ""), display_context)
    if isinstance(event, GitHubEvent):
        data["github"] = github_card_view(event, display_context)
        if not event.emitted_at:
            data["received_at"] = format_timestamp(event.received_at, display_context)
    data["theme"] = theme
    timeline_view = (
        prepared_timeline.view
        if prepared_timeline is not None
        else _build_subagent_timeline_view(event)
    )
    if timeline_view is not None:
        data["subagent_timeline_view"] = timeline_view

    # NormalizedEvent 已用 list[dict] 存储 fields，模板 list 分支可用
    return {"event": data}


def render_html(
    event: NormalizedEvent,
    template_str: str | None = None,
    display_context: DisplayContext | None = None,
) -> str:
    """使用 Jinja2 sandbox 将标准化事件渲染为 HTML。

    生成的 HTML 可直接用于 AstrBot html_render / T2I 截图。

    Args:
        event: 标准化事件对象。
        template_str: Jinja2 HTML 模板字符串，None 使用对应 Provider 的内置模板。

    Returns:
        渲染后的 HTML 字符串。

    Raises:
        jinja2.exceptions.TemplateError: 模板渲染失败。
    """
    if template_str is None:
        template_str = github_card_template() if isinstance(event, GitHubEvent) else DEFAULT_HTML_TEMPLATE

    context = render_html_data(event, display_context)
    return render_html_template(template_str, context["event"])


def render_html_default(
    event: NormalizedEvent, display_context: DisplayContext | None = None
) -> str:
    """使用默认 HTML 模板将标准化事件渲染为 HTML 卡片。"""
    return render_html(event, display_context=display_context)


def render_image_caption(
    event: NormalizedEvent, display_context: DisplayContext | None = None, *, built_in: bool = True
) -> str:
    """图片消息前的单行文字，与卡片共用展示副本。"""

    if not event.show_caption:
        return ""
    return build_image_caption(
        build_display_event_data(
            event.to_dict(), flatten_source=True, display_context=display_context
        ),
        built_in=built_in,
    )



def render_subagent_timeline(
    event: NormalizedEvent,
    prepared_timeline: PreparedSubagentTimeline | None = None,
    theme: str = DEFAULT_CARD_THEME,
) -> RenderedSubagentTimeline | None:
    """Render a complex timeline together with its deterministic screenshot layout."""

    _require_card_theme(theme)
    view = (
        prepared_timeline.view
        if prepared_timeline is not None
        else _build_subagent_timeline_view(event)
    )
    if view is None or view["mode"] != "complex":
        return None
    layout = SubagentTimelineLayout.from_view(view["layout"])
    return RenderedSubagentTimeline(
        html=render_html_template(SUBAGENT_TIMELINE_HTML_TEMPLATE, {**view, "theme": theme}),
        layout=layout,
    )


def _require_card_theme(theme: str) -> None:
    if theme not in CARD_THEMES:
        raise ValueError(f"不支持的卡片主题: {theme!r}")


def render_subagent_timeline_html(
    event: NormalizedEvent,
    prepared_timeline: PreparedSubagentTimeline | None = None,
) -> str | None:
    """Compatibility wrapper returning only the complex timeline HTML."""

    rendered = render_subagent_timeline(event, prepared_timeline)
    return rendered.html if rendered is not None else None


def validate_image_result(result: Any) -> bool:
    """校验图片渲染结果是否有效。

    支持的类型：
    - str URL（不下载校验，信任 AstrBot 图片组件）
    - str ``base64://...``
    - str ``data:image/...;base64,...``
    - str 本地文件路径
    - bytes（检查 PNG/JPEG/WebP magic number）

    Args:
        result: 图片渲染结果。

    Returns:
        True 表示校验通过。

    Raises:
        ValueError: 结果无效或无法识别。
        TypeError: 结果类型不支持。
    """
    if result is None:
        raise ValueError("image result is None")

    if isinstance(result, bytes):
        return _validate_image_bytes(result)

    if isinstance(result, str):
        result_str = result.strip()

        # base64:// 前缀 — 解码后校验
        if result_str.startswith("base64://"):
            import base64

            b64_data = result_str[len("base64://") :].strip()
            try:
                decoded = base64.b64decode(b64_data)
            except Exception as e:
                raise ValueError(f"base64 解码失败: {e}") from e
            return _validate_image_bytes(decoded)

        # data:image/...;base64,... — 解码后校验
        if result_str.startswith("data:"):
            if ";base64," in result_str:
                _, b64_part = result_str.split(";base64,", 1)
                import base64

                try:
                    decoded = base64.b64decode(b64_part.strip())
                except Exception as e:
                    raise ValueError(f"data URL base64 解码失败: {e}") from e
                return _validate_image_bytes(decoded)
            # data URL without base64 — 非标准，跳过校验
            return True

        # 本地文件路径 — 检查存在性
        import os

        if os.path.exists(result_str) and os.path.isfile(result_str):
            with open(result_str, "rb") as f:
                header = f.read(16)
            return _validate_image_bytes(header, is_header=True)
        elif result_str.startswith("http://") or result_str.startswith("https://"):
            # URL — 不下载校验
            return True
        elif os.path.isfile(result_str):
            # 其他路径（含相对路径）
            with open(result_str, "rb") as f:
                header = f.read(16)
            return _validate_image_bytes(header, is_header=True)
        else:
            # 非 URL 且非本地路径 — 尝试作为 base64 解码
            import base64

            try:
                decoded = base64.b64decode(result_str)
            except Exception:
                raise ValueError("无法识别的图片结果: 不是 URL、路径或 base64 编码")
            return _validate_image_bytes(decoded)

    raise TypeError(f"不支持的图片结果类型: {type(result).__name__}")


def _validate_image_bytes(data: bytes, is_header: bool = False) -> bool:
    """校验 bytes 是否为受支持的图片格式。

    检查 PNG（\\x89PNG）、JPEG（\\xff\\xd8\\xff）、WebP（RIFF....WEBP）magic number。

    Args:
        data: 图片 bytes 或文件头部 bytes。
        is_header: 如果 True，data 仅为文件头部（前 16 字节），
                    仍可进行 magic number 检查。

    Returns:
        True 表示匹配已知格式。

    Raises:
        ValueError: 格式不匹配或数据过短。
    """
    if not data:
        raise ValueError("图片数据为空")

    min_len = 3  # JPEG magic 最小长度
    if len(data) < min_len:
        raise ValueError(f"图片数据过短 ({len(data)} bytes)，无法校验 magic number")

    # PNG: \x89PNG\r\n\x1a\n (8 bytes)
    if data[:4] == b"\x89PNG":
        if len(data) >= 8:
            expected = b"\x89PNG\r\n\x1a\n"
            if data[:8] == expected:
                return True
        return True  # 前 4 字节匹配即视为 PNG

    # JPEG: \xff\xd8\xff (3 bytes)
    if data[:3] == b"\xff\xd8\xff":
        return True

    # WebP: RIFF....WEBP (12 bytes)
    if len(data) >= 4 and data[:4] == b"RIFF":
        if len(data) >= 12:
            if data[8:12] == b"WEBP":
                return True
            raise ValueError("RIFF 文件头但非 WEBP 格式")
        # 头部不够 12 字节，仅匹配 RIFF 则视为可能 WebP
        return True

    raise ValueError(f"不支持的图片格式: magic={data[:8].hex()} (支持 PNG/JPEG/WebP)")


def trim_viewport_whitespace(
    image_result: Any,
    canvas_width: int = 812,
    card_width: int = HTML_CARD_WIDTH,
    body_padding: int = HTML_BODY_PADDING,
) -> Any:
    """裁切 HTML 卡片截图视口中右侧/底部多余背景空白。

    检测有效内容区域后直接裁剪保存，不再二次创建新画布。
    页面背景已改为纯白（``#ffffff``），卡片本身自带圆角阴影，
    不再需要额外归一化画布。

    仅处理本地文件路径；URL、base64、data URL、bytes 原样返回。
    修改在原文件上就地执行（保存到临时文件后 os.replace）。

    Args:
        image_result: html_render 返回的图片结果。
        canvas_width: 渲染时使用的视口宽度（CSS 像素），用于推算缩放比。
        card_width: 当前卡片的 CSS 内容宽度。
        body_padding: 卡片左侧的 CSS body padding。

    Returns:
        原 image_result（就地修改或原样返回）。
    """
    if not (isinstance(image_result, str) and os.path.isfile(image_result)):
        return image_result

    temp_path = f"{image_result}.trim"
    try:
        from PIL import Image

        with Image.open(image_result) as img:
            if img.width < 360 or img.height < 240:
                return image_result

            crop_box = _detect_trim_box(
                img,
                canvas_width,
                card_width=card_width,
                body_padding=body_padding,
            )
            if crop_box is None:
                return image_result

            cropped = img.crop(crop_box)
            fmt = (img.format or "PNG").upper()
            save_kwargs: dict[str, Any] = {}
            if fmt in ("JPEG", "JPG"):
                fmt = "JPEG"
                cropped = cropped.convert("RGB")
                save_kwargs = {"quality": 95, "optimize": True}
            elif fmt == "PNG":
                save_kwargs = {"optimize": True}

            cropped.save(temp_path, format=fmt, **save_kwargs)

        # 验证并替换原文件（最小尺寸 256 bytes，有效 PNG/JPEG 头部即视为有效）
        if (
            os.path.exists(temp_path)
            and os.path.getsize(temp_path) > 256
            and _validate_temp_image(temp_path)
        ):
            os.replace(temp_path, image_result)
            _log_debug(f"trim_viewport_whitespace: 已裁切为 {crop_box}")
        elif os.path.exists(temp_path):
            os.remove(temp_path)
    except ImportError:
        # PIL 不可用，静默跳过
        pass
    except Exception as e:
        # 清理临时文件
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass
        _log_debug(f"trim_viewport_whitespace 跳过: {e}")

    return image_result


def _detect_trim_box(
    image: Any,
    canvas_width: int,
    card_width: int = HTML_CARD_WIDTH,
    body_padding: int = HTML_BODY_PADDING,
) -> tuple[int, int, int, int] | None:
    """识别 HTML 卡片截图中左上对齐卡片内容的有效区域。

    右侧按已知画布宽度推算卡片右边缘（view - 右 padding）；
    底部使用像素差异检测。参考 astrbot_plugin_bilibili 的 _detect_card_crop_box。

    Args:
        image: PIL Image 对象。
        canvas_width: 渲染时的浏览器视口 CSS 宽度（如 812）。

    Returns:
        (left, top, right, bottom) 裁剪框，无需处理时返回 None。
    """
    width, height = image.size

    # --- 右侧裁剪 ---
    # 默认通知卡片为 780px；专用卡片可传入自己的宽度和 body padding。
    # 若 T2I 尊重 viewport_width，截图宽度约为 canvas_width * scale；
    # 若旧服务忽略 viewport_width，则常见截图宽度约为 1280 * scale。
    expected_right = _expected_canvas_right(
        width,
        canvas_width,
        card_width=card_width,
        body_padding=body_padding,
    )

    crop_right = width
    right_margin = _scaled_right_crop_padding(width, canvas_width)
    candidate_right = min(width, expected_right + right_margin)
    if width - candidate_right > max(8, int(width * 0.006)):
        crop_right = candidate_right

    # --- 底部裁剪（像素差异检测） ---
    rgb = image.convert("RGB")
    bottom = _find_content_limit(rgb, axis="y")

    crop_bottom = height
    if bottom is not None:
        bottom_margin = max(18, int(height * 0.018))
        candidate = min(height, bottom + bottom_margin)
        if height - candidate > max(24, int(height * 0.03)):
            crop_bottom = candidate

    if crop_right == width and crop_bottom == height:
        return None
    return (0, 0, crop_right, crop_bottom)


def _expected_canvas_right(
    image_width: int,
    canvas_width: int,
    card_width: int = HTML_CARD_WIDTH,
    body_padding: int = HTML_BODY_PADDING,
) -> int:
    """根据截图宽度推断画布右边界，兼容 viewport_width 生效/未生效两类情况。"""
    content_right_css = max(body_padding + card_width, 1)
    scale = _infer_device_scale(image_width, canvas_width)
    return int(content_right_css * scale)


def _scaled_right_crop_padding(image_width: int, canvas_width: int) -> int:
    """将右侧视觉裁剪留白转换到截图像素。

    右侧存在卡片阴影和圆角溢出，若保留完整 body padding，视觉上会比左侧更宽。
    因此右侧只保留略小于 body padding 的视觉 padding，用于平衡阴影带来的视觉宽度。
    """
    return max(
        0,
        int(RIGHT_VISUAL_CROP_PADDING * _infer_device_scale(image_width, canvas_width)),
    )


def _infer_device_scale(image_width: int, canvas_width: int) -> float:
    """推断截图设备缩放，兼容 viewport_width 生效和旧服务默认 1280 视口。"""
    viewport_width = max(canvas_width, 1)
    configured_scale = image_width / viewport_width
    fallback_scale = image_width / DEFAULT_FALLBACK_VIEWPORT_WIDTH

    configured_match = _nearest_known_device_scale(configured_scale)
    fallback_match = _nearest_known_device_scale(fallback_scale)
    if configured_match and fallback_match:
        configured_known, configured_diff = configured_match
        fallback_known, fallback_diff = fallback_match
        return fallback_known if fallback_diff < configured_diff else configured_known
    if configured_match:
        return configured_match[0]
    if fallback_match:
        return fallback_match[0]

    return configured_scale


def _is_known_device_scale(scale: float) -> bool:
    return _nearest_known_device_scale(scale) is not None


def _nearest_known_device_scale(scale: float) -> tuple[float, float] | None:
    nearest = min(
        ((candidate, abs(scale - candidate)) for candidate in DEVICE_SCALE_CANDIDATES),
        key=lambda item: item[1],
    )
    return nearest if nearest[1] <= 0.08 else None


def _find_content_limit(image: Any, axis: str) -> int | None:
    """在指定轴上找到最后一个明显不是纯背景的边缘位置。

    通过采样相邻像素通道差异来定位内容边界。
    axis='x' 从右向左找右侧边界，axis='y' 从下向上找底部边界。
    """
    width, height = image.size
    primary = width if axis == "x" else height
    secondary = height if axis == "x" else width
    primary_step = max(1, primary // 900)
    secondary_step = max(2, secondary // 280)

    scores: list[tuple[int, float]] = []
    for pos in range(0, primary - primary_step, primary_step):
        total = 0.0
        count = 0
        for cross in range(0, secondary, secondary_step):
            if axis == "x":
                px1 = image.getpixel((pos, cross))
                px2 = image.getpixel((pos + primary_step, cross))
            else:
                px1 = image.getpixel((cross, pos))
                px2 = image.getpixel((cross, pos + primary_step))
            total += _pixel_distance(px1, px2)
            count += 1
        if count:
            scores.append((pos, total / count))

    if not scores:
        return None

    # 取尾部 18% 的中位数作为背景噪声基线
    tail_start = int(len(scores) * 0.82)
    tail_scores = sorted(score for _, score in scores[tail_start:]) or [0.0]
    background_score = tail_scores[len(tail_scores) // 2]
    threshold = max(5.0, background_score * 3.2 + 1.5)

    for pos, score in reversed(scores):
        if score >= threshold:
            return pos + primary_step
    return None


def _pixel_distance(px1: Any, px2: Any) -> float:
    """计算两个 RGB 像素的平均通道差。"""
    return (
        abs(int(px1[0]) - int(px2[0]))
        + abs(int(px1[1]) - int(px2[1]))
        + abs(int(px1[2]) - int(px2[2]))
    ) / 3


def _validate_temp_image(img_path: str) -> bool:
    """使用 PIL verify 验证临时图片文件有效。"""
    try:
        from PIL import Image

        with Image.open(img_path) as img:
            img.verify()
        return True
    except Exception:
        return False


def _log_debug(msg: str) -> None:
    """尝试使用 astrbot logger 输出 debug 日志，不可用时静默跳过。"""
    try:
        from astrbot.api import logger

        logger.debug(msg)
    except Exception:
        pass


def _get(obj: Any, keys: list[str], default: Any = None) -> Any:
    """安全地从嵌套字典中获取值。"""
    current = obj
    for key in keys:
        if isinstance(current, dict):
            current = current.get(key)
        else:
            return default
    if current is None or (isinstance(current, str) and not current):
        return default
    return current
