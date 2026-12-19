"""OMP 内置主卡：按 CSS 行高预排，浏览器仍按内容自然撑开每一页。"""

from __future__ import annotations

import math
import unicodedata
from typing import Any


# 以全角字为单位，不依赖接收端的窗口宽度或 DPI。
def _width(char: str) -> float:
    if unicodedata.category(char) in {"Mn", "Me", "Cf"}:
        return 0
    if char.isspace():
        return 0.35
    if char in "MWmw@" or unicodedata.east_asian_width(char) in "WFA":
        return 1
    return 0.65 if char.isupper() else 0.56


def short_name(name: str, budget: float) -> str:
    used = 0.0
    end = 0
    for index, char in enumerate(name):
        used += _width(char)
        if used > budget:
            return name[:end].rstrip() + "…"
        if used <= budget - 1:
            end = index + 1
    return name


def _lines(text: str, measure: int) -> int:
    return sum(max(1, math.ceil(sum(map(_width, line)) / measure)) for line in text.split("\n"))


def _option_height(option: dict) -> int:
    label = option["label"] + (" 推荐" if option.get("recommended") else "")
    height = 22 + max(34, 32 * _lines(label, 27))
    if option.get("description"):
        height += 4 + 30 * _lines(option["description"], 31)
    return height


def _actions(action: dict, width: int) -> list[dict]:
    # 状态条、页脚、页边距和会话标题。项目、模型、时间等只需在首页出现。
    base = 164 + 37 * _lines(action["session"], 25)
    meta = 34 * _lines(" · ".join(action["meta"]), 36) if action["meta"] else 0
    extras = sum(29 * _lines(f'{x["label"]}：{x["value"]}', 39) for x in action["extras"])
    used = base + meta + extras
    pages = [dict(action, blocks=[])]

    def next_page() -> int:
        pages.append(dict(action, blocks=[], meta=[], extras=[], session=short_name(action["session"], 23)))
        return 201

    for index, block in enumerate(action["blocks"], 1):
        title = block["title"]
        heading = 38 * _lines(title + (" 可多选" if block["multi"] else ""), 34) if title or block["multi"] else 0
        prompt = 40 + heading + 36 * _lines(block["text"], 26)
        options = block["options"]
        heights = [_option_height(option) for option in options]
        total = prompt + sum(heights)
        # 整题能在新页放下就不拆。超长题只在选项之间断开，保留原序号和推荐标记。
        if used + total > width * 1.1 and (
            pages[-1]["blocks"] or used + prompt > width * 1.15
            or (201 + total <= width * 1.1 and used > width * 0.6)
        ):
            used = next_page()
        # 独占一页的整题允许略高，给浏览器换行留出余量；不放宽拼题或续页预算。
        split = used + total > width * 1.16
        fragment = dict(block, options=[])
        if split and "progress" not in action and title != f"问题 {index}":
            fragment["title"] = f"问题 {index} · {title}" if title else f"问题 {index}"
            if not title:
                prompt += 38
        pages[-1]["blocks"].append(fragment)
        used += prompt
        for offset, (option, height) in enumerate(zip(options, heights)):
            if split and used + height > width * 1.1:
                label = f"问题 {index}"
                if title and title != label:
                    label += f" · {title}"
                fragment = dict(block, title=label + "（续）", text="", options=[], offset=offset)
                used = next_page() + 40 + 38 * _lines(fragment["title"], 32)
                pages[-1]["blocks"].append(fragment)
            fragment["options"].append(option)
            used += height
    # 短卡沿用原间距；长卡先收紧留白，不缩字号。
    compact = len(pages) > 1 or used + 110 + 20 * sum(len(b["options"]) for b in action["blocks"]) > width
    return [dict(action_view=page, compact=compact) for page in pages]


def _runs(data: dict, width: int) -> list[dict]:
    # 表头、标题和页脚；表格每行 19px × 1.42，另计上下留白。
    base = 172
    used = base
    pages: list[dict] = [dict(fields=[], subagent_timeline_view=None)]
    for field in data["fields"]:
        value = str(field["value"])
        # 一项可能合并八条长待办；不要把整段挤在一张图上。
        while value:
            cut = len(value)
            if field["label"] == "未完成待办" and _lines(value, 28) > 20:
                cut = value.rfind("；", 0, 20 * 28) + 1 or 20 * 28
            part, value = value[:cut], value[cut:]
            height = 11 + 27 * _lines(part, 28)
            if used + height > width * 1.06 and pages[-1]["fields"]:
                pages.append(dict(fields=[], subagent_timeline_view=None))
                used = base
            pages[-1]["fields"].append(dict(field, value=part))
            used += height

    timeline = data.get("subagent_timeline_view")
    if timeline:
        summary = 120 + 100 * timeline["wait_visible"] + 90 * bool(timeline["notice"]) + 40 * bool(timeline["flags"])
        items = timeline["main_items"] if timeline["mode"] in {"simple", "degraded"} else []
        heights = [90 + 24 * _lines(item["name"], 25) + 21 * _lines(item["identity"], 32) for item in items]
        if used + summary + sum(heights) > width * 1.1:
            pages.append(dict(fields=[]))
            used = base
        used += summary
        view = dict(timeline, main_items=[])
        pages[-1]["subagent_timeline_view"] = view
        for item, height in zip(items, heights):
            if view["main_items"] and used + height > width * 1.1:
                view["main_hidden_count"] = 0
                view = dict(timeline, main_items=[])
                pages.append(dict(fields=[], subagent_timeline_view=view))
                used = base + summary
            view["main_items"].append(item)
            used += height

    compact = len(pages) > 1 or used + 110 + 14 * len(data["fields"]) > width
    session = next((f["value"] for f in data["fields"] if f["label"] == "会话名称"), "")
    for page in pages:
        page["compact"] = compact
        if page is not pages[0]:
            page["session_hint"] = short_name(str(session), 20)
    return pages


def main_pages(data: dict[str, Any], width: int) -> list[dict[str, Any]]:
    action = data.get("action_view")
    pages = _actions(action, width) if action else _runs(data, width)
    return [dict(data, **page, page_label=f"{i} / {len(pages)}" if len(pages) > 1 else "")
            for i, page in enumerate(pages, 1)]
