from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from .providers import DEFAULT_PROVIDER
from .renderer import render_html_template

HELP_CARD_CANVAS_WIDTH = 812
HELP_CARD_WIDTH = 780
HELP_CARD_BODY_PADDING = 16
HELP_CARD_RENDER_OPTIONS: dict[str, Any] = {
    "full_page": True,
    "type": "png",
    "quality": 90,
    "timeout": 5000,
    "viewport_width": HELP_CARD_CANVAS_WIDTH,
    "viewport_height": 1600,
    "device_scale_factor_level": "high",
    "wait_until": "domcontentloaded",
}

PUBLIC_HELP_SECTIONS: tuple[dict[str, Any], ...] = (
    {
        "number": "01",
        "title": "快速开始与状态",
        "description": "先确认插件状态，再进入创建或管理流程。",
        "commands": (
            {
                "syntax": "status",
                "description": "查看服务状态、Endpoint 数量与渲染模式",
            },
            {
                "syntax": "help",
                "description": "再次打开帮助；中文别名为“帮助”",
            },
        ),
    },
    {
        "number": "02",
        "title": "创建与验证",
        "description": "私聊领取凭据，10 分钟内向同一 Bot 验证，群验证通过后生效。误绑先 revoke，复用名称再 delete 后重建。",
        "commands": (
            {
                "syntax": "private <provider> <名称>",
                "description": "私聊创建。下方 token new 写法可选主题或忽略账号",
            },
            {
                "syntax": "group <provider> <名称>",
                "description": "QQ 官方 Bot 单聊申请，在哪个普通群验证就绑定哪个群",
            },
            {
                "syntax": "group <provider> <数字群号> <名称>",
                "description": "OneBot 私聊申请；本人须在指定群任群主或管理员",
            },
            {
                "syntax": "verify <短码>",
                "description": "新建或迁移：群主或管理员在目标群原生 @ 同一 Bot，唤醒词可省略。只发验证命令",
            },
            {
                "syntax": "token new private [名称] [--provider <{providers}>]",
                "description": f"创建私聊 Endpoint；默认 {DEFAULT_PROVIDER}，OMP/OpenCode 需显式指定。OMP 和 OneBot GitHub 可加 --theme dark",
            },
            {
                "syntax": "token new group <数字群号> [名称] [--provider <{providers}>]",
                "description": "aiocqhttp：私聊申请并预绑定数字群号。GitHub 私聊或群通知可重复加 --ignore-sender <用户名或 id:数字>",
            },
            {
                "syntax": "token new group current [名称] [--provider <{providers}>]",
                "description": "qq_official：仅限单聊（C2C）申请，验证时绑定当前群。GitHub 私聊或群通知可重复加 --ignore-sender <用户名或 id:数字>",
            },
            {
                "syntax": "token verify <request_id> <code>",
                "description": "aiocqhttp 须原申请者在指定群以群主或管理员身份验证；QQ 官方允许目标普通群任一群主或管理员批准",
            },
        ),
    },
    {
        "number": "03",
        "title": "管理自己的 Endpoint",
        "description": "在同一 Bot 私聊中管理。迁移只换接收会话，URL 和凭据不变。",
        "commands": (
            {
                "syntax": "list [--text]",
                "description": "按接收会话找入口；加 --text 复制文本列表",
            },
            {
                "syntax": "info <名称>",
                "description": "查看目标、设置和最近投递。私聊只发路径，Base URL 从插件页复制，不要按名称拼接 URL",
            },
            {
                "syntax": "daily <名称> [today|yesterday]",
                "description": "查看 OMP 今日用量；加 yesterday 查昨天，需先在设备上启用采集",
            },
            {
                "syntax": "test <名称>",
                "description": "向已启用入口的当前接收会话发送测试通知，不验证外部 Webhook",
            },
            {
                "syntax": "token ignore <名称> add <用户名或 id:数字> [...]",
                "description": "填 GitHub 主页用户名，不是显示名。查询失败可用 id:数字（见投递记录 sender.id）",
            },
            {
                "syntax": "token ignore <名称> remove <规则> [规则 ...]",
                "description": "按保存的用户名或 id:数字 移除。纯数字视为用户名，移除旧规则用 login:登录名",
            },
            {
                "syntax": "token ignore <名称> <list|clear>",
                "description": "查看保存的用户名和 ID，或清空这个 GitHub Endpoint 的忽略名单",
            },
            {
                "syntax": "rename <原名称> <新名称>",
                "description": "只改名称，URL 和凭据不变；之后用新名称管理",
            },
            {
                "syntax": "token move <名称> group <数字群号|current>",
                "description": "转群或换群：OneBot 用群号，QQ 官方用 current。目标群 verify 通过即切换",
            },
            {
                "syntax": "token move <名称> private",
                "description": "立即迁回本人私聊，保留 URL 和凭据",
            },
            {
                "syntax": "pause <名称>",
                "description": "暂停通知和测试，保留 URL、凭据和设置。已提交的消息无法撤回",
            },
            {
                "syntax": "resume <名称>",
                "description": "恢复已暂停的入口，只接收新通知，不补发",
            },
            {
                "syntax": "token rotate <名称>",
                "description": "轮换凭据并立即停用旧凭据",
            },
            {
                "syntax": "token theme <名称> <light|dark>",
                "description": "切换 OMP 或 OneBot GitHub 入口的通知卡片主题（浅色/深色）",
            },
            {
                "syntax": "token revoke <名称>",
                "description": "凭据失效且不可恢复，保留名称和撤销时间",
            },
            {
                "syntax": "delete <名称>",
                "description": "直接永久删除并释放名称，无需先撤销，不再确认",
            },
        ),
    },
)

ADMIN_HELP_SECTION: dict[str, Any] = {
    "number": "04",
    "title": "管理员工具",
    "description": "仅 AstrBot 超级管理员 · 仅私聊",
    "commands": (
        {
            "syntax": "admin token list",
            "description": "查看 Registry 中的 Endpoint",
        },
        {
            "syntax": "admin token revoke-path <endpoint-path>",
            "description": "按完整 path 精确撤销",
        },
        {
            "syntax": "admin token revoke-owner <platform_id> <owner_user_id> <名称>",
            "description": "按 owner 与名称精确撤销",
        },
        {
            "syntax": "admin config min-duration",
            "description": "查看当前阈值与过滤状态",
        },
        {
            "syntax": "admin config min-duration <0..3600>",
            "description": "仅过滤短时成功完成通知，0 关闭；不影响 OMP「需要你决定」提醒",
        },
        {
            "syntax": "admin config min-duration reset",
            "description": "恢复默认阈值 15 秒",
        },
    ),
}


@lru_cache(maxsize=1)
def _load_help_card_template() -> str:
    template_path = Path(__file__).resolve().parents[1] / "templates" / "help_card.html"
    return template_path.read_text(encoding="utf-8")


def _sections_with_command_root(
    sections: tuple[dict[str, Any], ...],
    command_root: str,
    providers: frozenset[str],
) -> tuple[dict[str, Any], ...]:
    provider_choices = "|".join(sorted(providers)) or "无可用 Provider"
    return tuple(
        {
            **section,
            "commands": tuple(
                {
                    **command,
                    "syntax": f"{command_root} {command['syntax'].format(providers=provider_choices)}",
                }
                for command in section["commands"]
            ),
        }
        for section in sections
    )


def _section_with_command_root(
    section: dict[str, Any], command_root: str, providers: frozenset[str]
) -> dict[str, Any]:
    return _sections_with_command_root((section,), command_root, providers)[0]


def render_help_card_html(
    is_admin: bool,
    command_root: str,
    config_error: bool = False,
    *,
    providers: frozenset[str],
) -> str:
    """渲染插件内置帮助卡片，不读取或占用 active 通知模板。"""
    event = {
        "command_root": command_root,
        "config_error": config_error,
        "diagnostic": (
            "无法读取当前会话唤醒词，请检查 AstrBot 配置和插件日志"
            if config_error
            else ""
        ),
        "sections": _sections_with_command_root(
            PUBLIC_HELP_SECTIONS, command_root, providers
        ),
        "admin_section": (
            _section_with_command_root(ADMIN_HELP_SECTION, command_root, providers)
            if is_admin
            else None
        ),
    }
    return render_html_template(_load_help_card_template(), event)


def build_help_text(
    is_admin: bool,
    command_root: str,
    config_error: bool = False,
    *,
    providers: frozenset[str],
) -> str:
    """构造卡片失败时使用的结构化纯文本帮助。"""
    provider_choices = "|".join(sorted(providers)) or "无可用 Provider"
    lines = [
        "Webhook Notifier 命令帮助",
        f"当前命令根：{command_root}",
    ]
    if config_error:
        lines.append("无法读取当前会话唤醒词，请检查 AstrBot 配置和插件日志")
    sections = list(PUBLIC_HELP_SECTIONS)
    if is_admin:
        sections.append(ADMIN_HELP_SECTION)

    for section in sections:
        lines.extend(("", f"【{section['title']}】"))
        lines.append(str(section["description"]))
        for command in section["commands"]:
            syntax = command["syntax"].format(providers=provider_choices)
            lines.append(
                f"- {command_root} {syntax}：{command['description']}"
            )

    lines.extend(("", "参数提示：[ ] 为可选参数，< > 为必填参数。"))
    return "\n".join(lines)
