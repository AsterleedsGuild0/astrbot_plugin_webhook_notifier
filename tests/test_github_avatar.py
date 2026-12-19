from __future__ import annotations

import asyncio
import base64
import io

import aiohttp
import pytest
from PIL import Image
from aiohttp import web
from aiohttp.test_utils import TestServer as LocalServer

from core.github_avatar import GitHubAvatarCache
from core.renderer import render_html_default
from .test_github import parse, payload_for

URL = "https://avatars.githubusercontent.com/in/42?v=4"


@pytest.mark.asyncio
async def test_avatar_failure_keeps_initial_without_external_resources(monkeypatch, tmp_path):
    cache = GitHubAvatarCache(tmp_path)
    attempts = []

    def timeout(session, url, **options):
        attempts.append(url)
        raise asyncio.TimeoutError()

    monkeypatch.setattr(aiohttp.ClientSession, "get", timeout)
    for url in ("", "https://localhost/u/1", URL + "&token=x", URL.replace("/in/", "@example.org/in/"), URL):
        payload = payload_for("issue_comment")
        payload["comment"]["user"]["avatar_url"] = url
        event = parse("issue_comment", payload)
        assert not await cache.get(event.avatar_url)
        html = render_html_default(event)
        assert 'class="avatar">W</div>' in html and "<img" not in html
    assert attempts == [URL]


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_avatar_reencodes_only_complete_bounded_matching_images(fmt, monkeypatch, tmp_path):
    cache = GitHubAvatarCache(tmp_path)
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
            assert url.startswith(URL) and not options["allow_redirects"]
            assert options["params"] == {"s": "208"}
            return original_get(client, server.make_url("/avatar"), **options)

        monkeypatch.setattr(aiohttp.ClientSession, "get", local_get)
        uri = await cache.get(URL)
        assert uri.startswith("data:image/png;base64,")
        with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as avatar:
            assert avatar.format == "PNG" and avatar.width == avatar.height <= 208
            assert avatar.getpixel((0, 0))[0] > 240
        [stored] = (tmp_path / "github_avatars").glob("*.png")
        assert stored.read_bytes() == base64.b64decode(uri.split(",")[1])
        for i in range(len(responses)):
            assert not await cache.get(URL + str(i))
        assert not responses and list(stored.parent.iterdir()) == [stored]


@pytest.mark.asyncio
async def test_parallel_cold_requests_share_download_despite_cancellation(tmp_path, monkeypatch):
    cache = GitHubAvatarCache(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()
    requests = []
    buffer = io.BytesIO()
    Image.new("RGB", (24, 24), "blue").save(buffer, "PNG")

    async def serve(request):
        requests.append(request.path)
        started.set()
        await release.wait()
        return web.Response(body=buffer.getvalue(), content_type="image/png")

    app = web.Application()
    app.router.add_get("/avatar", serve)
    original = aiohttp.ClientSession.get
    async with LocalServer(app, host="127.0.0.1") as server:
        def local_get(client, url, **options):
            return original(client, server.make_url("/avatar"), **options)

        monkeypatch.setattr(aiohttp.ClientSession, "get", local_get)
        first = asyncio.create_task(cache.get(URL))
        await asyncio.wait_for(started.wait(), 1)
        second = asyncio.create_task(cache.get(URL))
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        uri = await second
        assert uri.startswith("data:image/png;base64,") and requests == ["/avatar"]

        [stored] = (tmp_path / "github_avatars").glob("*.png")
        stored.write_bytes(b"not an image")
        assert await cache.get(URL) == uri
        assert requests == ["/avatar", "/avatar"]
        assert stored.read_bytes() == base64.b64decode(uri.split(",")[1])


@pytest.mark.asyncio
async def test_lru_survives_reload_and_evicts_second_of_500(tmp_path, monkeypatch):
    now = 1_800_000_000
    cache = GitHubAvatarCache(tmp_path, clock=lambda: now)
    requests = []
    buffer = io.BytesIO()
    Image.new("RGB", (1, 1), "red").save(buffer, "PNG")

    async def serve(request):
        requests.append(request.path)
        return web.Response(body=buffer.getvalue(), content_type="image/png")

    app = web.Application()
    app.router.add_get("/{number}", serve)
    original = aiohttp.ClientSession.get
    async with LocalServer(app, host="127.0.0.1") as server:
        def local_get(client, url, **options):
            return original(client, server.make_url("/" + url.split("=")[1]), **options)

        monkeypatch.setattr(aiohttp.ClientSession, "get", local_get)
        prefix = URL.removesuffix("4")
        for i in range(1, 501):
            now += 1
            assert await cache.get(prefix + str(i))
        now += 1
        assert await cache.get(prefix + "1")
        await cache.close()
        cache = GitHubAvatarCache(tmp_path, clock=lambda: now)
        now += 1
        assert await cache.get(prefix + "501")
        assert len(list((tmp_path / "github_avatars").glob("*.png"))) == 500
        assert await cache.get(prefix + "1")
        assert await cache.get(prefix + "3")
        assert await cache.get(prefix + "2")
        assert requests == [f"/{i}" for i in range(1, 502)] + ["/2"]
