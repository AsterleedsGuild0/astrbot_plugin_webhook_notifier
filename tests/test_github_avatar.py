from __future__ import annotations

import asyncio
import base64
import io

import aiohttp
import pytest
from PIL import Image
from aiohttp import web
from aiohttp.test_utils import TestServer as LocalServer

from core.github_avatar import github_avatar
from core.renderer import render_html_default
from .test_github import parse, payload_for

URL = "https://avatars.githubusercontent.com/in/42?v=4"


@pytest.mark.asyncio
async def test_avatar_failure_keeps_initial_without_external_resources(monkeypatch):
    attempts = []

    def timeout(session, url, **options):
        attempts.append(url)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(aiohttp.ClientSession, "get", timeout)
    for url in ("", "https://localhost/u/1", URL + "&token=x", URL.replace("/in/", "@example.org/in/"), URL):
        payload = payload_for("issue_comment")
        payload["comment"]["user"]["avatar_url"] = url
        event = parse("issue_comment", payload)
        assert not await github_avatar(event.avatar_url)
        html = render_html_default(event)
        assert 'class="avatar">W</div>' in html and "<img" not in html
    assert attempts == [URL]


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_avatar_reencodes_only_complete_bounded_matching_images(fmt, monkeypatch):
    buffer = io.BytesIO()
    Image.new("RGB", (400, 400), "red").save(buffer, fmt)
    image = buffer.getvalue()
    mime = "image/" + fmt.lower()
    responses = [
        web.Response(body=image, content_type=mime),
        web.Response(body=image[:-1], content_type=mime),
        web.Response(body=image, content_type="image/jpeg" if fmt == "PNG" else "image/png"),
        web.Response(body=image, content_type="image/svg+xml"),
        web.Response(body=image + bytes(512 * 1024), content_type=mime),
        web.Response(status=302, headers={"Location": "/redirect"}),
    ]

    async def serve(request):
        assert request.path == "/avatar" and "Authorization" not in request.headers
        return responses.pop(0)

    app = web.Application()
    app.router.add_get("/avatar", serve)
    original_get = aiohttp.ClientSession.get
    async with LocalServer(app, host="127.0.0.1") as server:
        def local_get(client, url, **options):
            assert url == URL and not options["allow_redirects"]
            return original_get(client, server.make_url("/avatar"), **options)

        monkeypatch.setattr(aiohttp.ClientSession, "get", local_get)
        uri = await github_avatar(URL)
        assert uri.startswith("data:image/png;base64,")
        with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as avatar:
            assert avatar.format == "PNG" and avatar.width == avatar.height <= 208
            assert avatar.getpixel((0, 0))[0] > 240
        for _ in range(len(responses)):
            assert not await github_avatar(URL)
