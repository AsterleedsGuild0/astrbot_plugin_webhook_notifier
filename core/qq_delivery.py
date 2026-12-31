"""QQ 官方 WebSocket 的主动消息、实时关系检查与临时 Markdown 素材。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import re
import ssl
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import aiohttp
from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Plain
from yarl import URL

from .github import GitHubEvent
from .github_avatar import GitHubAvatarCache
from .github_comment import comment_text, neutralize_tags
from .github_mentions import GitHubMentions
from .models import NormalizedEvent, TargetAlias

_API = "https://api.bot.qq.com"
# botpy 1.2.1 的 connector 默认上下文不校验证书，ssl=True 仍会沿用它。
_QQ_TLS = ssl.create_default_context()
_TIMEOUT = aiohttp.ClientTimeout(total=10)
_MAX_IMAGE = 10 * 1024 * 1024
_RELATION_TTL = 10.0
RenderCard = Callable[[NormalizedEvent, tuple[str, ...]], Awaitable[str | bytes]]


class QQError(Exception):
    def __init__(self, code: str = "") -> None:
        self.code = code
        super().__init__("QQ API error")


class QQPreparationFailed(QQError):
    """图片准备或上传失败，尚未提交任何群消息。"""


class QQRejected(QQError):
    """平台明确返回业务错误或拒绝请求。"""


class Skipped(Exception):
    """未跨过消息发送边界；仅携带固定原因。"""


def _group_resource(target: TargetAlias) -> str:
    _, kind, openid = target.umo.split(":", 2)
    if kind != "GroupMessage" or not re.fullmatch(r"[A-Za-z0-9_-]+", openid):
        raise Skipped("invalid_target")
    return f"/v2/groups/{openid}"


def _omp_image_name(encoded: str, *, timeline: bool) -> str:
    # QQ 群图片直传只支持 PNG/JPEG。只解码文件头，不使用渲染路径或会话名。
    header = base64.b64decode(encoded[:12])
    stem = "timeline" if timeline else "notification"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return stem + ".png"
    if header.startswith(b"\xff\xd8\xff"):
        return stem + ".jpg"
    raise QQError()


def verified_png(image: str | bytes) -> tuple[bytes, int, int]:
    from PIL import Image

    if isinstance(image, str):
        with Path(image).open("rb") as stream:
            image = stream.read(_MAX_IMAGE + 1)
    if len(image) > _MAX_IMAGE:
        raise ValueError("PNG too large")
    with Image.open(io.BytesIO(image), formats=("PNG",)) as png:
        width, height = png.size
        png.verify()
    return image, width, height


async def _put_png(signed_url: str, data: bytes, md5: str) -> None:
    # COS 签名涵盖原始转义与参数顺序；绝不复用携带 Bot 鉴权的请求头。
    url = URL(signed_url, encoded=True)
    if url.scheme != "https" or not url.host or url.user is not None:
        raise QQError()
    async with aiohttp.ClientSession(timeout=_TIMEOUT) as session:
        async with session.put(
            url,
            data=data,
            headers={"Content-Type": "image/png"},
            allow_redirects=False,
        ) as response:
            etag = response.headers.get("ETag", "").strip('"').lower()
            if not 200 <= response.status < 300 or etag != md5:
                raise QQError()


def _message(event: NormalizedEvent, *, text: bool, image: str | None) -> dict:
    comment = ""
    if isinstance(event, GitHubEvent) and event.comment_body:
        if not text or event.event != "pull_request_review":
            # 讨论和提交评论降级时保留完整正文及行号链接；既有评论的预览规则不变。
            truncate = not text and (
                image is not None or event.event not in ("discussion_comment", "commit_comment")
            )
            comment = comment_text(event.comment_body, plain=text, truncate=truncate)
    if image is None:
        lines = [event.title, event.summary]
        lines.extend(f"{field['label']}：{field['value']}" for field in event.fields)
        content = neutralize_tags("\n".join(filter(None, lines)))
        if text:
            parts = [content]
            if comment:
                parts.append(f"评论：{comment}")
            parts.extend(f"{link['label']}：{link['url']}" for link in event.links)
            return {"msg_type": 0, "content": "\n".join(parts)}
        # 标题、作者和路径不作为 Markdown 解析；正文单独重建安全链接。
        markdown = {"content": content.translate(str.maketrans("[]<>", "［］＜＞"))}
    else:
        markdown = {"content": image, "force_verify_image_resource": True}
    if comment:
        markdown["content"] += "\n\n" + comment
    buttons = [
        {
            "id": str(i),
            "render_data": {
                "label": link["label"],
                "visited_label": link["label"],
                "style": 1,
            },
            "action": {"type": 0, "permission": {"type": 2}, "data": link["url"]},
        }
        for i, link in enumerate(event.links)
    ]
    return {
        "msg_type": 2,
        "markdown": markdown,
        "keyboard": {"content": {"rows": [{"buttons": buttons}]}},
    }


async def _finish_material(step: Awaitable[dict]) -> dict:
    """仅保护有外部副作用的完成、删除步骤；停服时收尾后仍传播取消。"""
    task = asyncio.create_task(asyncio.wait_for(step, timeout=_TIMEOUT.total))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


class QQDelivery:
    """一次投递只绑定一个 Bot、一个已验证的目标集合和至多一张素材。"""

    def __init__(self, http: Any, check: Callable[[TargetAlias | None], None]) -> None:
        self._http = http
        self._check = check
        self._image_id: str | None = None

    async def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        await self._http.check_session()
        return await self._request_ready(method, path, body)

    async def _request_ready(
        self, method: str, path: str, body: dict | None = None
    ) -> dict:
        # 与 AstrBot QQOfficialChunkedUploader 一样借用 botpy 已认证会话，保留业务错误码。
        # 不经 SDK 的请求重试或原始响应日志，避免重复发送及预签名 URL 泄漏。
        async with self._http._session.request(
            method,
            _API + path,
            headers=self._http._headers,
            ssl=_QQ_TLS,
            json=body,
            allow_redirects=False,
            timeout=_TIMEOUT,
        ) as response:
            data = await response.json(content_type=None)
            if not isinstance(data, dict):
                raise QQError()
            for field in ("code", "biz_code", "err_code"):
                if field in data and str(data[field]) != "0":
                    raise QQRejected(str(data[field]))
            if 400 <= response.status < 500:
                raise QQRejected()
            if not 200 <= response.status < 300:
                raise QQError()
            return data

    async def _relationship(
        self, target: TargetAlias, resource: str, expires: float | None = None
    ) -> float:
        self._check(target)
        group = resource.startswith("/v2/groups/")
        try:
            # 刷新鉴权本身可能跨过有效期。只在刷新后判断是否需要重新查询。
            await self._http.check_session()
            if expires is not None and time.monotonic() < expires:
                return expires
            data = await self._request_ready(
                "GET", resource + ("/bot_state" if group else "/info")
            )
        except QQError as exc:
            if exc.code == "40184001" and not group:
                raise Skipped("friend_relationship_missing") from exc
            if exc.code == "11253" and group:
                raise Skipped("bot_state_forbidden") from exc
            raise Skipped("target_existence_unknown") from exc
        except Exception as exc:
            raise Skipped("target_existence_unknown") from exc
        if group and not (
            isinstance(data.get("member_openid"), str)
            and data["member_openid"].strip()
            and data.get("member_role") in ("member", "admin", "owner")
        ):
            raise Skipped("group_membership_unknown")
        if data.get("allow_proactive_msg") is False:
            raise Skipped("proactive_messages_disabled")
        if data.get("allow_proactive_msg") is not True:
            raise Skipped("target_existence_unknown")
        return time.monotonic() + _RELATION_TTL

    async def check_group(self, target: TargetAlias, expires: float | None = None) -> float:
        return await self._relationship(target, _group_resource(target), expires)

    async def send_omp(
        self, target: TargetAlias, chain: MessageChain, mark: Callable[[], None],
        expires: float | None, *, preceding: Sequence[MessageChain] = (),
        on_page_accepted: Callable[[], None] | None = None,
    ) -> None:
        """普通群富媒体每条只支持一张图。预览只跟主卡末页，时间线单独发一次。"""
        resource = _group_resource(target)
        caption = "".join(part.text for part in chain.chain if isinstance(part, Plain))
        images = [page.chain[0] for page in preceding]
        images.extend(part for part in chain.chain if isinstance(part, Image))
        for index, image in enumerate(images or [None]):
            try:
                expires = await self.check_group(target, expires)
                body: dict[str, Any] = {"msg_type": 0, "content": caption}
                if image is not None:
                    encoded = await image.convert_to_base64()
                    await self._http.check_session()
                    self._check(target)
                    upload = await self._request_ready(
                        "POST", resource + "/files",
                        {
                            "file_type": 1,
                            "file_name": _omp_image_name(encoded, timeline=index > len(preceding)),
                            "file_data": encoded,
                            "srv_send_msg": False,
                        },
                    )
                    info = upload.get("file_info")
                    if not isinstance(info, str) or not info.strip():
                        raise QQError()
                    body = {"msg_type": 7, "media": {"file_info": info}}
                    if caption and index == len(preceding):
                        body["content"] = caption
                    expires = await self.check_group(target, expires)
                self._check(target)
            except Skipped as exc:
                if index:
                    # 主卡已受理，不能把整次投递标为未发送。
                    raise QQError() from exc
                raise
            except Exception as exc:
                # 以本目标首次 /messages 为界，不借用其他目标的 attempted 状态。
                if not index:
                    raise QQPreparationFailed() from exc
                raise
            if not index:
                mark()
            response = await self._request_ready("POST", resource + "/messages", body)
            if not isinstance(response.get("id"), str) or not response["id"].strip():
                raise QQError()
            if on_page_accepted and index + 1 < len(images):
                on_page_accepted()

    async def _upload(self, image: str | bytes) -> str:
        data, width, height = await asyncio.to_thread(verified_png, image)
        md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
        prepared = await self._request(
            "POST",
            "/v2/media-images/prepare",
            {
                "file_name": "notification.png",
                "file_size": len(data),
                "content_type": "image/png",
                "md5": md5,
                "sha1": hashlib.sha1(data, usedforsecurity=False).hexdigest(),
            },
        )
        upload_id = prepared["upload_id"]
        if not isinstance(upload_id, str) or not upload_id:
            raise QQError()
        await _put_png(prepared["presigned_url"], data, md5)
        await self._http.check_session()
        self._check(None)
        completed = await _finish_material(self._complete(upload_id, md5))
        url = completed["url"]
        if not re.fullmatch(r"qqbot-media://image/v1/[^\s()]+", url):
            raise QQError()
        return f"![通知卡片 #{width}px #{height}px]({url})"

    async def _complete(self, upload_id: str, md5: str) -> dict:
        completed = await self._request_ready(
            "POST", "/v2/media-images/complete", {"upload_id": upload_id, "md5": md5}
        )
        image_id = completed["image_id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", image_id):
            raise QQError()
        # ID 必须在受保护的任务内接收，外层被取消时仍能在 finally 中删除。
        self._image_id = image_id
        return completed

    async def _delete(self, context: str) -> None:
        try:
            await _finish_material(
                self._request("DELETE", f"/v2/media-images/{self._image_id}/delete")
            )
        except Exception:
            logger.warning(f"{context} reason=material_cleanup_failed")
        else:
            logger.info(f"{context} reason=material_deleted")

    async def deliver(
        self,
        targets: list[TargetAlias],
        event: NormalizedEvent,
        render: RenderCard | None,
        fallback_to_text: bool,
        avatars: GitHubAvatarCache | None,
        *, on_attempt: Callable[[], None] | None = None,
        mentions: GitHubMentions | None = None,
    ) -> list[dict]:
        results: list[dict] = []
        ready: list[tuple[TargetAlias, str, float]] = []
        # 关联 GitHub 的投递记录，不记录原始请求头、会话或 QQ 消息 ID。
        delivery = hashlib.sha256(event.id.encode()).hexdigest()[:12]
        context = (
            f"[WebhookNotifier] provider=github phase=delivery event={event.event} "
            f"delivery={delivery}"
        )

        def skip(target: TargetAlias, reason: str) -> None:
            results.append(
                {
                    "name": target.name,
                    "ok": True,
                    "skipped": True,
                    "reason": reason,
                    "retryable": False,
                }
            )
            logger.info(f"{context} skipped=true reason={reason} retryable=false")

        for target in targets:
            try:
                _, kind, openid = target.umo.split(":", 2)
                if kind not in ("GroupMessage", "FriendMessage") or not re.fullmatch(
                    r"[\w-]+", openid
                ):
                    raise Skipped("invalid_target")
                resource = (
                    f"/v2/{'groups' if kind == 'GroupMessage' else 'users'}/{openid}"
                )
                expires = await self._relationship(target, resource)
                ready.append((target, resource, expires))
            except Skipped as exc:
                skip(target, str(exc))
        if not ready:
            return results

        image = None
        try:
            if render is not None:
                try:
                    self._check(None)
                    if isinstance(event, GitHubEvent) and event.avatar_url and avatars:
                        event.avatar_data = await avatars.get(event.avatar_url)
                        # 读取或下载期间目标可能已变；复核后再选 T2I。
                        for target, _, _ in ready:
                            self._check(target)
                    png = await render(
                        event, tuple(target.umo for target, _, _ in ready)
                    )
                    self._check(None)
                    image = await self._upload(png)
                except Skipped as exc:
                    for target, _, _ in ready:
                        skip(target, str(exc))
                    return results
                except Exception as exc:
                    logger.warning(
                        f"{context} reason=card_failed type={type(exc).__name__}"
                    )
                    if not fallback_to_text:
                        results.extend(
                            {"name": t.name, "ok": False, "error": "card_failed"}
                            for t, _, _ in ready
                        )
                        return results
            body = _message(event, text=render is None, image=image)
            resolved = {}
            if mentions and isinstance(event, GitHubEvent) and event.mention_logins:
                resolved = await mentions.resolve(event, (target for target, _, _ in ready), native="markdown" in body)
            for target, resource, expires in ready:
                scene = "group" if resource.startswith("/v2/groups/") else "private"
                details = f"{context} scene={scene} msg_type={body['msg_type']}"
                try:
                    await self._relationship(target, resource, expires)
                    self._check(target)
                    message = body
                    if resolved and mentions and (tags := mentions.claim(target.umo, resolved)):
                        markdown = body["markdown"]
                        message = {**body, "markdown": {**markdown, "content": tags + "\n\n" + markdown["content"]}}
                    if on_attempt:
                        on_attempt()
                    response = await self._request_ready(
                        "POST", resource + "/messages", message
                    )
                    if not isinstance(response.get("id"), str) or not response["id"].strip():
                        raise QQError()
                except Skipped as exc:
                    skip(target, str(exc))
                except Exception as exc:
                    results.append(
                        {"name": target.name, "ok": False,
                         "error": "qq_rejected" if isinstance(exc, QQRejected) else "send_failed"}
                    )
                    error = "QQError" if isinstance(exc, QQError) else type(exc).__name__
                    if isinstance(exc, QQError) and re.fullmatch(
                        r"[0-9]{1,8}", exc.code
                    ):
                        error = exc.code
                    logger.error(f"{details} reason=send_failed qq_error={error}")
                else:
                    results.append({"name": target.name, "ok": True})
                    logger.info(f"{details} reason=qq_accepted")
            return results
        finally:
            if self._image_id:
                await self._delete(context)
