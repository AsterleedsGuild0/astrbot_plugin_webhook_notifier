"""Run standalone with AstrBot 4.30.5 and this plugin's parent on PYTHONPATH.

Uses real adapter parsers, command filters and handler dispatch. No QQ transport.
"""

import asyncio
import functools
import os
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock


async def smoke():
    from aiocqhttp import Event
    from astrbot import __version__
    from astrbot.api.platform import MessageType, PlatformMetadata
    from astrbot.core.pipeline.process_stage.method.star_request import (
        StarRequestSubStage,
    )
    from astrbot.core.pipeline.waking_check.stage import WakingCheckStage
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import (
        AiocqhttpAdapter,
    )
    from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import (
        PatchedC2CMessage,
        PatchedGroupMessage,
        QQOfficialPlatformAdapter,
    )
    from astrbot.core.star.star_handler import star_handlers_registry
    from astrbot_plugin_webhook_notifier.main import WebhookNotifierPlugin

    assert __version__ == "4.30.5"
    config = {
        "admins_id": [],
        "wake_prefix": ["/", "!!"],
        "platform_settings": {},
        "provider_settings": {"prompt_prefix": "", "identifier": ""},
    }
    platforms = {}
    context = SimpleNamespace(
        get_config=lambda umo: config,
        register_web_api=Mock(),
        get_platform_inst=platforms.get,
    )
    pipeline = SimpleNamespace(
        astrbot_config=config,
        plugin_manager=SimpleNamespace(context=context),
        db_helper=None,
        astrbot_config_id="smoke",
    )
    waking, request = WakingCheckStage(), StarRequestSubStage()
    await waking.initialize(pipeline)
    await request.initialize(pipeline)
    plugin = WebhookNotifierPlugin(
        context, {"server": {"host": "127.0.0.1", "port": 0}, "render_mode": "text"}
    )
    for handler in star_handlers_registry.get_handlers_by_module_name(
        plugin.__module__
    ):
        handler.handler = functools.partial(handler.handler, plugin)
    await plugin.initialize()

    async def action(action, **kwargs):
        if action == "get_group_member_list":
            return [{"user_id": 10001, "role": "admin"}]
        if action == "get_group_member_info":
            return {"card": "bot"}
        assert action == "get_group_info"
        return {"group_name": "test"}

    async def onebot(text, group, mention):
        adapter = object.__new__(AiocqhttpAdapter)
        adapter.metadata = PlatformMetadata("aiocqhttp", "test", "one")
        adapter.bot = SimpleNamespace(call_action=action)
        segments = [{"type": "text", "data": {"text": text}}]
        if mention:
            segments.insert(0, {"type": "at", "data": {"qq": "10002"}})
        raw = Event(
            post_type="message",
            message_type="group" if group else "private",
            group_id=20002,
            self_id=10002,
            sender={"user_id": 10001},
            message_id=1,
            message=segments,
        )
        return adapter.create_event(await adapter._convert_handle_message_event(raw))

    async def official(text, group, mention):
        adapter = object.__new__(QQOfficialPlatformAdapter)
        adapter.config = {"id": "official"}
        adapter.client = None
        adapter.appid = "test-app"
        adapter._session_scene = {"room": "group"}
        platforms["official"] = adapter
        data = {"id": "1", "content": text, "author": {"user_openid": "c2c"}}
        if group:
            data.update(
                group_openid="room",
                author={"member_openid": "member", "member_role": "admin"},
            )
        raw = (PatchedGroupMessage if group else PatchedC2CMessage)(None, None, data)
        message = await adapter._parse_from_qqofficial(
            raw,
            MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE,
            force_group_mention=mention,
        )
        if group:
            message.group_id = raw.group_openid
        message.session_id = message.group_id if group else message.sender.user_id
        return adapter.create_event(message)

    async def dispatch(make, text, group=False, mention=False):
        event = await make(text, group, mention)
        direct, replies = [], []

        async def send(chain):
            assert (
                not group and chain.use_t2i_ is False and chain.use_markdown_ is False
            )
            direct.append(chain.chain[0].text)

        event.send = send
        await waking.process(event)
        async for _ in request.process(event):
            result = event.get_result()
            if result:
                replies.append(result.chain[0].text)
        return direct, replies

    try:
        for make, command in [
            (onebot, "whn group omp 20002 repo"),
            (official, "whn group github repo"),
        ]:
            assert await dispatch(make, "whn status", True) == ([], [])
            assert await dispatch(make, "!whn status", True, True) == ([], [])
            for prefix, mention in [("", True), ("!!", True), ("!!", False)]:
                direct, replies = await dispatch(make, command)
                assert not replies and len(direct) == 2
                code = re.search(r"whn verify ([A-HJ-NP-Z2-9]{8})", direct[0])[1]
                assert direct[1].startswith(
                    "GitHub Secret: " if make is official else "Bearer Token: "
                )
                _, result = await dispatch(
                    make, prefix + "whn verify " + code.lower(), True, mention
                )
                assert (
                    len(result) == 1 and "已生效" in result[0] and code not in result[0]
                )
                assert "repo" in (await dispatch(make, "whn token list"))[1][0]
                assert "repo" in (await dispatch(make, "whn list --text"))[1][0]
                address, details = await dispatch(make, "whn info repo")
                assert len(address) == len(details) == 1
                assert "Endpoint Path: u/" in address[0] and "Plugin Page" in address[0]
                assert "暂无投递记录" in details[0] and "u/" not in details[0]
                assert "已永久删除" in (await dispatch(make, "whn delete repo"))[1][0]
            print(
                make.__name__,
                "private, native @, @ + full prefix, prefix, sleeping group, old list, list --text, info: OK",
            )
    finally:
        await plugin.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        os.environ["ASTRBOT_ROOT"] = root
        asyncio.run(smoke())
