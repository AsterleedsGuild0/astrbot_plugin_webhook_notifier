"""GitHub notifications over OneBot v11. Bind every action to one live connection."""

from __future__ import annotations

import asyncio
import base64
import re
import time
from collections.abc import Callable
from hashlib import sha256

from astrbot.api import logger
from astrbot.api.star import Context

from .github import GitHubEvent
from .github_avatar import GitHubAvatarCache
from .github_card import github_onebot_caption
from .github_comment import comment_text, neutralize_tags
from .github_mentions import GitHubMentions, onebot_account
from .models import TargetAlias
from .qq_delivery import RenderCard, Skipped, verified_png


def _encode_card(image: str | bytes) -> str:
    data, _, _ = verified_png(image)
    return 'base64://' + base64.b64encode(data).decode('ascii')


def _plain_text(event: GitHubEvent, *, text_mode: bool) -> str:
    lines = [github_onebot_caption(event), event.repository, event.summary]
    lines.extend(f"{f['label']}：{f['value']}" for f in event.fields)
    if event.line and event.event == "pull_request_review_comment":
        lines.append(f'行号：{event.line}')
    if event.excerpt:
        lines.append(event.excerpt)
    if event.comment_body and not (text_mode and event.event == "pull_request_review"):
        lines.append(comment_text(event.comment_body, plain=True, truncate=True))
    return neutralize_tags('\n'.join(filter(None, lines)))


class OneBotDelivery:
    def __init__(self, context: Context, bot: str, current: Callable[[], bool], private: bool):
        self.context = context
        self.bot = bot
        self.current = current
        self.private = private
        self.platform = context.get_platform_inst(bot)
        self.account = None
        if self.platform:
            meta = self.platform.meta()
            if meta.id == bot and meta.name == 'aiocqhttp':
                self.account = onebot_account(self.platform)
                if self.account:
                    self.client = self.platform.get_client()

    def _check(self) -> None:
        if not self.current():
            raise Skipped('endpoint_changed')
        if not self.account:
            raise Skipped('adapter_capability_unknown')
        if (self.context.get_platform_inst(self.bot) is not self.platform
                or self.platform.get_client() is not self.client
                or onebot_account(self.platform) != self.account):
            raise Skipped('adapter_changed')

    async def _relationship(self, group: bool, number: int) -> None:
        self._check()
        try:
            if group:
                member = await asyncio.wait_for(self.client.call_action(
                    'get_group_member_info', self_id=self.account, group_id=number,
                    user_id=int(self.account), no_cache=True,
                ), 5)
                if (not isinstance(member, dict) or str(member.get('group_id')) != str(number)
                        or str(member.get('user_id')) != self.account
                        or member.get('role') not in ('member', 'admin', 'owner')):
                    raise Skipped('group_membership_unknown')
                if int(member.get('shut_up_timestamp', 0)) > time.time():
                    raise Skipped('proactive_messages_disabled')
            else:
                friends = await asyncio.wait_for(
                    self.client.call_action('get_friend_list', self_id=self.account), 5,
                )
                if not isinstance(friends, list):
                    raise Skipped('target_existence_unknown')
                if not any(isinstance(f, dict) and str(f.get('user_id')) == str(number) for f in friends):
                    raise Skipped('friend_relationship_missing')
        except Skipped:
            raise
        except Exception as exc:
            raise Skipped('target_existence_unknown') from exc
        self._check()

    async def deliver(
        self, targets: list[TargetAlias], event: GitHubEvent, render: RenderCard | None,
        fallback: bool, avatars: GitHubAvatarCache | None, mentions: GitHubMentions | None,
        on_attempt: Callable[[], None] | None,
    ) -> list[dict]:
        results = []
        ready = []
        context = ('[WebhookNotifier] provider=github adapter=aiocqhttp phase=delivery '
                   f'event={event.event} delivery={sha256(event.id.encode()).hexdigest()[:12]}')

        def skip(target: TargetAlias, reason: str) -> None:
            results.append(dict(name=target.name, ok=True, skipped=True, reason=reason, retryable=False))
            logger.info(f'{context} skipped=true reason={reason} retryable=false')

        for target in targets:
            try:
                bot, _, route = target.umo.partition(':')
                kind, _, number = route.partition(':')
                if bot != self.bot:
                    raise Skipped('target_scope_mismatch')
                if kind not in ('FriendMessage', 'GroupMessage') or not re.fullmatch(r'[1-9][0-9]{0,18}', number):
                    raise Skipped('invalid_target')
                group = kind == 'GroupMessage'
                if not group and not self.private:
                    raise Skipped('private_notifications_disabled')
                await self._relationship(group, int(number))
                ready.append((target, group, int(number)))
            except Skipped as exc:
                skip(target, str(exc))
        if not ready:
            return results

        image = None
        if render:
            try:
                if avatars and event.avatar_url:
                    event.avatar_data = await avatars.get(event.avatar_url)
                self._check()
                png = await render(event, tuple(t.umo for t, _, _ in ready))
                image = await asyncio.to_thread(_encode_card, png)
            except Skipped as exc:
                for target, _, _ in ready:
                    skip(target, str(exc))
                return results
            except Exception as exc:
                logger.warning(f'{context} reason=card_failed type={type(exc).__name__}')
                if not fallback:
                    results.extend(dict(name=t.name, ok=False, error='card_failed') for t, _, _ in ready)
                    return results

        # Keep the adapter dependency optional on official-only installations.
        from aiocqhttp.exceptions import ActionFailed

        card = [{'type': 'image', 'data': {'file': image}}] if image else None
        text = event.links[0]['url']
        if not card:
            text = _plain_text(event, text_mode=render is None) + '\n' + text
        plain = [{'type': 'text', 'data': {'text': text}}]
        resolved = {}
        if mentions and event.mention_logins:
            groups = (t for t, group, _ in ready if group)
            resolved = await mentions.resolve(event, groups, native=True)

        async def submit(target: TargetAlias, group: bool, number: int) -> None:
            # Each receipt is final. Keep it even if a later part is refused or interrupted.
            async def send(message: list[dict]) -> None:
                self._check()
                if on_attempt:
                    on_attempt()
                response = await self.client.call_action(
                    "send_group_msg" if group else "send_private_msg",
                    self_id=self.account, message=message,
                    **({"group_id": number} if group else {"user_id": number}),
                )
                if not isinstance(response, dict) or not re.fullmatch(r'-?[0-9]+', str(response.get('message_id'))):
                    raise ValueError('missing OneBot receipt')
                results.append(dict(name=target.name, ok=True))

            if card:
                await send(card)
            # Claim only when the combined mention and text are ready to submit.
            message = plain
            if group and resolved and mentions:
                self._check()
                members = mentions.claim_onebot(target.umo, resolved)
                if members:
                    message = [{"type": "at", "data": {"qq": qq}} for qq in members]
                    message.append({"type": "text", "data": {"text": " " + text}})
            await send(message)

        for target, group, number in ready:
            try:
                # Revalidate after rendering and any GitHub lookups. No retry once submitted.
                if render or event.mention_logins or len(targets) > 1:
                    await self._relationship(group, number)
                await asyncio.wait_for(submit(target, group, number), 10)
            except Skipped as exc:
                skip(target, str(exc))
            except Exception as exc:
                reason = "qq_rejected" if isinstance(exc, ActionFailed) else "send_failed"
                results.append(dict(name=target.name, ok=False, error=reason))
                logger.error(f"{context} reason={reason} type={type(exc).__name__}")
            else:
                logger.info(f'{context} reason=qq_accepted')
        return results
