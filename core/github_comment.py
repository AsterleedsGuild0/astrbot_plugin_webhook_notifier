"""GitHub 评论转 QQ 正文：仅重建允许的链接，绝不提交评论里的图片资源。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# 未识别的方括号和尖括号只作文字显示，包括嵌套标记、HTML 和引用式链接。
_LITERAL = str.maketrans("[]<>", "［］＜＞")
# One shared link grammar. Neither a label nor a destination can scan through
# another '[': a run of incomplete links must cost only one pass.
_LINK = r"(?P<image>!)?\[(?P<label>[^\[\]]*)\]\((?P<url>(?:[^()\[\]]|\([^()\[\]]*\))*)\)"
_INLINE = re.compile(
    r"`(?P<code>[^`]+)`"
    rf"|{_LINK}"
    r"|<(?P<auto>https?://[^<>\s]+)>"
    r"|<img\b(?P<attrs>[^<>]*)>",
    re.IGNORECASE,
)
_ALT = re.compile(r'''\balt\s*=\s*(["'])(.*?)\1''', re.IGNORECASE)
_DESTINATION = re.compile(r'''(?:<([^<>]+)>|(\S+?))(?:\s+(?:"[^"]*"|'[^']*'))?''')
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)")


# Match complete personal logins, never a prefix of a team, bot, email or URL.
_MENTION_TOKEN = re.compile(
    r"(?P<ticks>`+)|(?P<comment><!--)|<(?P<block>pre|code|blockquote)\b[^<>]*>"
    rf"|<[^<>]*>|https?://\S+|{_LINK}"
    r"|(?<![a-z0-9_@/\\])@(?P<login>[a-z0-9][a-z0-9_-]{0,38})"
    r"(?![a-z0-9_/-]|\[bot\]|\.[a-z0-9])",
    re.ASCII | re.IGNORECASE,
)


_MENTION_CLOSE = re.compile(r"`+|-->|</(?:pre|code|blockquote)>", re.IGNORECASE)
_LIST_ITEM = re.compile(r" {0,3}(?:[-*+]|\d{1,9}[.)])[ \t]+")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")


def _list_indent(line: str) -> int:
    offset = 0
    while marker := _LIST_ITEM.match(line, offset):
        offset = marker.end()
    return offset


def _closes_fence(line: str, fence: str, indent: int) -> bool:
    if indent and line[:indent].isspace():
        line = line[indent:]
    marker = _FENCE.match(line)
    return bool(marker and marker[1].startswith(fence) and not marker[2].strip())


def _personal_logins(body: str) -> dict[str, None]:
    names = {}
    if "@" not in body:
        return names
    fence = closing = ""
    indent = 0
    quoted = False
    for line in body.splitlines():
        if fence:
            if _closes_fence(line, fence, indent):
                fence = ""
            continue
        if not closing:
            if not line.strip():
                quoted = False
                continue
            indent = _list_indent(line)
            content = line[indent:]
            if content.lstrip().startswith(">"):
                quoted = True
                continue
            marker = _FENCE.match(content)
            # A new list, heading or fence interrupts lazy paragraph continuation.
            if indent or marker or _HEADING.match(line):
                quoted = False
            if quoted or line.startswith(("    ", "\t")):
                continue
            if marker:
                fence = marker[1]
                continue
        start = 0
        while start < len(line):
            if closing:
                end = next((m for m in _MENTION_CLOSE.finditer(line, start) if m[0].lower() == closing), None)
                if not end:
                    break
                start = end.end()
                closing = ""
            match = _MENTION_TOKEN.search(line, start)
            if not match:
                break
            start = match.end()
            if match["login"]:
                names[match["login"].lower()] = None
            elif match["ticks"]:
                closing = match["ticks"]
            elif match["comment"]:
                closing = "-->"
            elif match["block"]:
                closing = f"</{match['block'].lower()}>"
    return names


def added_mentions(body: object, action: str, changes: object) -> tuple[str, ...]:
    if not isinstance(body, str):
        return ()
    current = _personal_logins(body)
    if action == "edited":
        changed = changes.get("body") if isinstance(changes, dict) else None
        before = changed.get("from") if isinstance(changed, dict) else None
        if not isinstance(before, str):
            return ()
        for old in _personal_logins(before):
            current.pop(old, None)
    return tuple(current)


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


# Preserve bare URLs too. Markdown destinations never pass through this function.
_QQ_ESCAPE = str.maketrans("<@", "＜＠")
_QQ_SYNTAX = re.compile(
    r"https?://[^\s<>]+|<(?=qqbot-at-|@)|(?<![\w./@-])@(?=everyone(?![\w/-]|\.\w))",
    re.ASCII | re.IGNORECASE,
)


def neutralize_tags(text: str) -> str:
    if "@" not in text and "<" not in text:
        return text
    return _QQ_SYNTAX.sub(lambda m: m[0].translate(_QQ_ESCAPE) if len(m[0]) == 1 else m[0], text)


def _literal(text: str, plain: bool) -> str:
    # 纯文本不解析 Markdown，保留可复制的下标、泛型及比较运算符。
    text = neutralize_tags(text)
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


def release_excerpt(body: str) -> str:
    """Keep link labels, not destinations or media, in the image-only preview."""
    body = re.sub(r"<!--.*?(?:-->|\Z)", "", body, flags=re.S)
    body = _INLINE.sub(lambda m: m[0] if m["code"] else ("" if m["image"] else m["label"] or ""), body)
    body = re.sub(
        r"(`[^`]+`)|!\[[^\]\n]*\]\[[^\]\n]*\]|</?[a-z][^<>\n]*>",
        lambda m: m[1] or "", body, flags=re.I,
    )
    body = re.sub(r"(?im)^ {0,3}\[[^\]\n]+\]:[^\n]*", "", body)
    body = re.sub(r"(?i)https?://[^\s<>`]+", "", body)
    lines = []
    for line in body.splitlines():
        if lines and lines[-1] and re.fullmatch(r" {0,3}(?:={2,}|-{2,})\s*", line):
            lines[-1] = "## " + lines[-1]
        elif (lines and _LIST_ITEM.match(lines[-1]) and line.startswith(("  ", "\t"))
              and line.strip() and not _LIST_ITEM.match(line)):
            lines[-1] += " " + line.strip()
        else:
            lines.append(line.rstrip())
    return "\n".join(lines)


def comment_text(body: str, *, plain: bool, truncate: bool) -> str:
    """保留段落、列表、加粗及引用；代码中的链接和图片语法不生效。"""
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    fence = ""
    indent = 0
    for index, line in enumerate(lines):
        if not fence:
            indent = _list_indent(line)
        if fence:
            if _closes_fence(line, fence, indent):
                fence = ""
        elif marker := _FENCE.match(line[indent:]):
            fence = marker[1]
        else:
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
    if not plain:
        opening = preview.rfind("[")
        if opening >= 0 and not re.search(r"\]\([^)]*\)", preview[opening:]):
            preview = preview[:opening]
    return preview.rstrip() + "\n\n（正文已截断，请查看原文）"
