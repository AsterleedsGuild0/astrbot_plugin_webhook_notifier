from __future__ import annotations

import base64
import io
import json
import subprocess

import pytest
from PIL import Image as Raster

from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context
from core.delivery_status import DeliverySlot
from core.markdown_layout import PROBE_HEIGHT, PROBE_WIDTH, markdown_layout, measured_pages
from core.models import DeliveryAuthentication, ServerConfig
from core.renderer import DEFAULT_HTML_TEMPLATE, render_html_data, render_html_template, render_text_default
from core.sender import Sender
from core.server import WebhookServer
from tests.browser_timeline_smoke import resolve_chrome_executable
from tests.test_markdown import _Request, _adapter, _endpoint, _payload, _provider_registry


@pytest.mark.parametrize("body", [
    "\n".join(f"- 第{i}项 " + "中文说明" * 18 + "abcdef" * 9 for i in range(142)),
    "1. " + "连续文字" * 4800,
    "```\n" + "x" * 30000 + "\n```",
], ids=["142-items", "long-item", "long-code-line"])
def test_chromium_measures_fragmented_body_without_expanding_surface(tmp_path, body):
    event = _adapter().parse(headers={}, payload=_payload(markdown=body), received_at="now")
    data = render_html_data(event)["event"]
    probe = render_html_template(
        DEFAULT_HTML_TEMPLATE, dict(data, md_layout=markdown_layout(probe=True))
    )
    html = tmp_path / "probe.html"
    html.write_text(probe, encoding="utf-8")
    shot = tmp_path / "probe.png"
    subprocess.run([
        resolve_chrome_executable(), "--headless=new", "--disable-gpu",
        "--disable-background-networking", "--disable-component-update", "--disable-sync",
        "--no-first-run", "--no-default-browser-check", "--force-device-scale-factor=1.3",
        f"--user-data-dir={tmp_path / 'profile'}", f"--screenshot={shot}",
        f"--window-size={PROBE_WIDTH},{PROBE_HEIGHT}", html.as_uri(),
    ], check=True, timeout=20, capture_output=True)
    pages = measured_pages(str(shot), data)
    assert len(pages) >= 3
    assert pages[-1]["page_label"] == f"{len(pages)} / {len(pages)}"


def _png(probe=False):
    image = Raster.new("RGB", (PROBE_WIDTH, PROBE_HEIGHT), "white")
    if probe:
        image.paste("lime", (48, 100, 69, 104))
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def test_probe_formats_preserve_page_count_and_tail(tmp_path):
    raw = _png(probe=True)
    path = tmp_path / "probe.png"
    path.write_bytes(raw)
    encoded = base64.b64encode(raw).decode("ascii")
    expected = measured_pages(raw, {})
    assert [page["page_label"] for page in expected] == ["1 / 3", "2 / 3", "3 / 3"]
    for image in (str(path), encoded, "base64://" + encoded, "data:image/png;base64," + encoded):
        assert measured_pages(image, {}) == expected


@pytest.mark.parametrize("image", [
    "!invalid!", "base64://!invalid!", "data:image/png;base64,!!!", "data:image/png,missing",
    "data:image/png;base64,bm90LWFuLWltYWdl", "https://example.invalid/probe.png",
])
def test_probe_rejects_invalid_or_remote_images(image):
    with pytest.raises((ValueError, Raster.UnidentifiedImageError)):
        measured_pages(image, {})


@pytest.mark.parametrize("scale", [1, 1.3, 1.8])
@pytest.mark.parametrize("height", [PROBE_HEIGHT, 720])
def test_legacy_probe_stays_at_left_without_accepting_margin_markers(tmp_path, scale, height):
    path = tmp_path / "legacy.png"
    shot = Raster.new("RGB", (round(1280 * scale), round(height * scale)), "white")
    shot.paste("lime", tuple(round(v * scale) for v in (48, 100, 69, 104)))
    shot.save(path)
    pages = measured_pages(str(path), {})
    assert pages[-1]["page_label"] == "3 / 3"
    assert abs(pages[-1]["md_layout"]["height"] - 792) <= 5
    for x, y in [(840, 100), (48, 568)]:
        if y >= height:
            continue
        shot.paste("white", (0, 0, *shot.size))
        shot.paste("lime", tuple(round(v * scale) for v in (x, y, x + 21, y + 4)))
        shot.save(path)
        with pytest.raises(ValueError):
            measured_pages(str(path), {})


class Registry:
    def __init__(self):
        self.slot = DeliverySlot()

    def authenticate_delivery(self, *_args, **_kwargs):
        return DeliveryAuthentication(True, None, "ok", _endpoint(), delivery_slot=self.slot)


def _server(ctx, render, **config):
    return WebhookServer(
        ServerConfig(), Registry(), Sender(ctx), html_render=render,
        plugin_config={"render_mode": "html_image", **config}, provider_registry=_provider_registry(),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("caption", [True, False])
async def test_pages_ready_before_delivery_and_caption_only_on_last(caption):
    ctx = Context()
    rendered = []

    async def render(_, data, *, options, return_url):
        assert not ctx._sent_messages and not return_url
        assert options["viewport_width"] == 812 and "clip" not in options
        assert options["full_page"]
        if "markdown-body md-window" in data["rendered_html"]:
            return _png(probe=True)
        rendered.append(data["rendered_html"])
        return _png() + bytes([len(rendered)])

    server = _server(ctx, render, render_options={"clip": {"height": 10}, "full_page": False})
    payload = _payload(markdown="- 更新\n" * 320, show_caption=caption)
    first = await server._process_request(_Request(payload), "pages")
    replay = await server._process_request(_Request(payload), "duplicate")
    assert json.loads(first.body)["data"]["delivered"]
    assert json.loads(replay.body)["data"]["skip_reason"] == "idempotency_replay"
    assert len(rendered) == len(ctx._sent_messages) == 3
    for i, (umo, chain) in enumerate(ctx._sent_messages, 1):
        assert umo == "test:GroupMessage:1" and not chain.get_use_t2i()
        assert payload["title"] in rendered[i - 1] and f"{i} / 3" in rendered[i - 1]
        assert isinstance(chain.chain[-1], Image)
        assert base64.b64decode(await chain.chain[-1].convert_to_base64()) == _png() + bytes([i])
        assert [part.text for part in chain.chain[:-1]] == ([payload["title"]] if caption and i == 3 else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["probe", "second", "disabled", "text"])
async def test_complete_text_split_independent_of_images(failure):
    ctx = Context()
    calls = 0

    async def render(_, data, *, options, **kwargs):
        nonlocal calls
        calls += 1
        if "markdown-body md-window" in data["rendered_html"]:
            return _png(probe=failure != "probe")
        if calls == 3:
            raise RuntimeError("failed page")
        return _png()

    server = _server(ctx, render, fallback_to_text=failure != "disabled",
                     render_mode="text" if failure == "text" else "html_image")
    payload = _payload(markdown="## 分段\n\n" + "\U00020000" * 4500 + "\n\n最后一段", show_caption=False)
    response = await server._process_request(_Request(payload), "fallback")
    assert calls == {"probe": 1, "second": 3, "disabled": 3, "text": 0}[failure]
    if failure == "disabled":
        assert response.status == 500 and not ctx._sent_messages
        return
    assert json.loads(response.body)["data"]["render_mode"] == "text"
    expected = render_text_default(_adapter().parse(headers={}, payload=payload, received_at="now"))
    pieces = []
    for _, chain in ctx._sent_messages:
        [part] = chain.chain
        assert isinstance(part, Plain) and not chain.get_use_t2i()
        assert 0 < len(part.text.encode("utf-16-le")) <= 3600
        pieces.append(part.text)
    assert "".join(pieces) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["text", "html_image"])
@pytest.mark.parametrize("with_id", [True, False])
async def test_partial_page_failure_is_uncertain_without_full_replay(mode, with_id):
    ctx = Context()
    sent = []

    async def send(umo, chain):
        sent.append(chain.chain[-1])
        return len(sent) != 2

    async def render(_, data, *, options, **kwargs):
        return _png(probe="markdown-body md-window" in data["rendered_html"])

    ctx.send_message = send
    server = _server(ctx, render, render_mode=mode)
    payload = _payload(markdown="正文" * 3000)
    if not with_id:
        payload.pop("id")
    response = await server._process_request(_Request(payload), "partial")
    assert json.loads(response.body)["message"] == "partial_failure"
    assert server._registry.slot.latest.state == "uncertain"
    if with_id:
        replay = await server._process_request(_Request(payload), "retry")
        assert json.loads(replay.body)["data"]["skip_reason"] == "idempotency_replay"
    assert len(sent) == 2 and all(isinstance(p, Image if mode == "html_image" else Plain) for p in sent)
