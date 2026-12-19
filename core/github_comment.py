"""GitHub 评论转 QQ 正文：仅重建允许的链接，绝不提交评论里的图片资源。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# 未识别的方括号和尖括号只作文字显示，包括嵌套标记、HTML 和引用式链接。
_LITERAL = str.maketrans("[]<>", "［］＜＞")
_INLINE = re.compile(
    r"`(?P<code>[^`]+)`"
    r"|(?P<image>!)?\[(?P<label>[^\[\]]*)\]\((?P<url>(?:[^()]|\([^()]*\))*)\)"
    r"|<(?P<auto>https?://[^<>\s]+)>"
    r"|<img\b(?P<attrs>[^<>]*)>",
    re.IGNORECASE,
)
_ALT = re.compile(r'''\balt\s*=\s*(["'])(.*?)\1''', re.IGNORECASE)
_DESTINATION = re.compile(r'''(?:<([^<>]+)>|(\S+?))(?:\s+(?:"[^"]*"|'[^']*'))?''')
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)")


def _link(label: str, url: str, plain: bool) -> str:
    # 不把用户提供的协议、凭据或能跳出 Markdown 目标的字符带入 QQ。
    destination = _DESTINATION.fullmatch(url.strip())
    if not destination:
        return label
    url = destination[1] or destination[2]
    if re.search(r'[\s\x00-\x1f\x7f\\<>\[\]"]', url):
        return label
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
        ):
            return label
        # urlsplit 延迟校验端口。
        _ = parsed.port
    except ValueError:
        return label
    if plain:
        return f"{label}（{url}）" if label and label != url else url
    # QQ 不需要理解嵌套圆括号；不要对整个 URL 编码或重组，以免丢失行号。
    target = url.replace("(", "%28").replace(")", "%29").replace("'", "%27")
    return f"[{label or parsed.hostname}]({target})"


def _literal(text: str, plain: bool) -> str:
    # 纯文本不解析 Markdown，保留可复制的下标、泛型及比较运算符。
    return text if plain else text.translate(_LITERAL)


def _inline(line: str, plain: bool) -> str:
    parts = []
    start = 0
    for match in _INLINE.finditer(line):
        parts.append(_literal(line[start:match.start()], plain))
        start = match.end()
        if match["code"] is not None:
            parts.append("「" + _literal(match["code"], plain) + "」")
            continue
        label = _literal(match["label"] or "", plain)
        if match["attrs"] is not None or match["image"]:
            if match["attrs"] is not None:
                alt = _ALT.search(match["attrs"])
                label = _literal(alt[2], plain) if alt else ""
            parts.append(f"［图片：{label}］" if label else "［图片］")
            continue
        parts.append(_link(label, match["auto"] or match["url"], plain))
    parts.append(_literal(line[start:], plain))
    # !<https://...> 等相邻片段不能在转换后拼出新图片。
    return "".join(parts).replace("![", "！[")


def comment_text(body: str, *, plain: bool, truncate: bool) -> str:
    """保留段落、列表、加粗及引用；代码中的链接和图片语法不生效。"""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    fence = ""
    for index, line in enumerate(lines):
        marker = _FENCE.match(line)
        if marker and not fence:
            fence = marker[1]
        elif marker and marker[1].startswith(fence) and not marker[2].strip():
            fence = ""
        elif not fence:
            prefix = re.match(r"[ \t]*(?:>[ \t]*)*", line)[0]
            text = line[len(prefix):]
            if text.startswith(("* ", "+ ")):
                text = "-" + text[1:]
            lines[index] = prefix + _inline(text, plain)
            continue
        lines[index] = _literal(line, plain)
    content = "\n".join(lines)
    if not truncate or len(content) <= 1800:
        return content
    # 只裁剪重建后的 QQ 正文，不留下半个可点击目标。
    preview = content[:1800]
    opening = preview.rfind("[")
    if opening >= 0 and not re.search(r"\]\([^)]*\)", preview[opening:]):
        preview = preview[:opening]
    return preview.rstrip() + "\n\n（正文已截断，请查看原文）"
