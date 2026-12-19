"""Real HTTP on loopback; synthetic GitHub responses and a recording QQ boundary."""

from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer as LocalServer
import pytest

from integrations.github_inbox import client

PAT = "ghp_synthetic"
BASELINE = "Thu, 10 Dec 2026 10:00:00 GMT"
MODIFIED = "Thu, 25 Oct 2012 15:16:27 GMT"


def thread(key, second, kind="Issue", reason="mention"):
    path = "pulls" if kind == "PullRequest" else "issues"
    return {
        "id": str(key), "reason": reason, "unread": True,
        "updated_at": f"2026-12-10T10:00:{second:02d}Z", "last_read_at": None,
        "repository": {"full_name": "octo/my_demo_repo", "private": True},
        "subject": {
            "title": "修复 *parser*! [v1.0]", "type": kind,
            "url": f"https://api.github.com/repos/octo/my_demo_repo/{path}/{key}",
            "latest_comment_url": "https://api.github.com/repos/octo/my_demo_repo/issues/comments/123",
        },
        "url": f"https://api.github.com/notifications/threads/{key}",
    }


@pytest.fixture
def clock(monkeypatch):
    now = [1000]

    async def sleep(delay):
        now[0] += delay

    monkeypatch.setattr(client, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(client, "asyncio", SimpleNamespace(sleep=sleep))
    return now


@pytest.mark.parametrize("private,group", [
    ("", ""),
    ("https://example.invalid/private", "https://example.invalid/group"),
    ("", "http://example.invalid/group"),
    ("", "https://example.invalid/group?token=secret"),
    ("https://:secret@example.invalid/private", ""),
])
def test_reject_ambiguous_or_unsafe_endpoint(monkeypatch, private, group):
    monkeypatch.setenv("WHN_PRIVATE_URL", private)
    monkeypatch.setenv("WHN_TRUSTED_GROUP_URL", group)
    with pytest.raises(SystemExit) as error:
        client._endpoint()
    assert "secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("setting,recipient", [
    ("WHN_PRIVATE_URL", "qq:FriendMessage:me"),
    ("WHN_TRUSTED_GROUP_URL", "qq:GroupMessage:trusted"),
])
async def test_markdown_loopback(tmp_path, monkeypatch, clock, setting, recipient):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tests/fake_astrbot"))
    from core.markdown import MarkdownProviderAdapter, render_markdown_html
    from core.models import ServerConfig
    from core.providers import ProviderRegistry
    from core.registry import DASHBOARD_OWNER, EndpointRegistry
    from core.server import WebhookServer

    posts, deliveries, gets = [], [], []

    class Recorder:
        def preflight_private_notification_policy(self, *args, **kwargs):
            return None

        async def send_text(self, text, endpoint, target_alias=None, **kwargs):
            deliveries.append((endpoint.targets[0].umo, target_alias, text))
            return [{"name": target_alias, "ok": True, "error": None}]

    class Server(WebhookServer):
        async def _handle_webhook(self, request):
            posts.append((dict(request.headers), await request.json()))
            return await super()._handle_webhook(request)

    registry = EndpointRegistry(tmp_path)
    private = registry.create_private_endpoint("qq", "me", "inbox", "qq:FriendMessage:me")
    group = registry.create_private_endpoint(
        "qq", DASHBOARD_OWNER, "inbox", "qq:GroupMessage:trusted", description="Dashboard",
    )
    record, token = private if setting == "WHN_PRIVATE_URL" else group
    providers = ProviderRegistry()
    providers.register(MarkdownProviderAdapter())
    providers.freeze()
    whn = Server(ServerConfig(port=0), registry, Recorder(),
                 plugin_config={"render_mode": "text"}, provider_registry=providers)
    pages = [[thread(1, 1)], [thread(2, 1, "PullRequest", "comment")]]

    async def github(request):
        gets.append((request.method, dict(request.query), dict(request.headers), clock[0]))
        page = int(request.query["page"])
        if not pages:
            return web.Response(status=304, headers={"X-Poll-Interval": "125"})
        headers = {"X-Poll-Interval": "90", "Last-Modified": MODIFIED if page == 1 else "other",
                   "Date": BASELINE if page == 1 else "Thu, 10 Dec 2026 10:01:00 GMT"}
        if page == 1:
            headers["Link"] = f'<{request.url.with_query(participating="true", per_page=50, page=2)}>; rel="next"'
        if pages[page - 1] is None:
            return web.Response(status=503)
        return web.json_response(pages[page - 1], headers=headers)

    app = web.Application()
    app.router.add_route("*", "/notifications", github)
    state = tmp_path / "inbox.db"
    await whn.start()
    try:
        port = whn._runner.addresses[0][1]
        monkeypatch.delenv("WHN_PRIVATE_URL", raising=False)
        monkeypatch.delenv("WHN_TRUSTED_GROUP_URL", raising=False)
        monkeypatch.setenv(setting, f"https://127.0.0.1:{port}/webhook/{record.path}")
        endpoint = client._endpoint().with_scheme("http")  # In-process loopback only.
        async with LocalServer(app) as api, aiohttp.ClientSession() as session:
            monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))

            async def restart():
                with closing(client.open_state(state)) as db:
                    await client.poll(session, db, PAT, endpoint, token)

            await restart()
            await restart()
            assert not posts
            pages[0] = [thread(3, 2), thread(4, 2, "CheckSuite"), thread(5, 2, "PullRequest", "ci_activity")]
            pages[1] = None
            with pytest.raises(client.PollError, match="503"):
                await restart()
            assert not posts
            pages[1] = [thread(2, 2, "PullRequest", "comment"), thread(3, 1)]
            with closing(client.open_state(state)) as db:
                await client.poll(session, db, PAT, endpoint, token)
                await client.poll(session, db, PAT, endpoint, token)
            await restart()
            assert len(posts) == 2
            pages.clear()
            await restart()
            pages.extend([[thread(3, 3)], []])
            await restart()
    finally:
        await whn.stop()

    assert [item[:2] for item in deliveries] == [(recipient, "default")] * 3
    assert len(posts) == len({p["id"] for _, p in posts}) == 3
    for (headers, payload), (_, _, text), path in zip(posts, deliveries, ["issues/3", "pull/2", "issues/3"]):
        assert headers["Authorization"] == f"Bearer {token}"
        assert PAT not in str((headers, payload))
        assert set(payload) == {"event", "id", "target_alias", "title", "markdown"}
        assert payload["event"] == "markdown.message"
        html = render_markdown_html(payload["markdown"])
        assert f">https://github.com/octo/my_demo_repo/{path}<" in html
        assert "octo/my_demo_repo：修复 *parser*! [v1.0]" in html
        assert text == f"[Markdown] 讨论有更新\n\nocto/my_demo_repo：修复 *parser*! [v1.0]\n\nhttps://github.com/octo/my_demo_repo/{path}"
    assert [t for _, q, _, t in gets if q["page"] == "1"] == [1000, 1090, 1180, 1270, 1360, 1450, 1540, 1665]
    for index, (method, query, headers, _) in enumerate(gets):
        assert method == "GET" and query == {"participating": "true", "per_page": "50", "page": query["page"]}
        assert headers["Authorization"] == f"Bearer {PAT}" and token not in str(headers)
        assert headers.get("If-Modified-Since") == (MODIFIED if index and query["page"] == "1" else None)


@pytest.mark.asyncio
async def test_initial_page_shift_does_not_forward_old_threads_after_restart(tmp_path, monkeypatch, clock):
    # After page one, a read removes one entry and #51 shifts off page two.
    pages = [[thread(key, 1) for key in range(1, 51)], []]
    posts = []

    async def github(request):
        page = int(request.query["page"])
        headers = {"Date": "Thu, 10 Dec 2026 10:00:05 GMT"}
        if page < len(pages):
            headers["Link"] = f'<{request.url.update_query(page=page + 1)}>; rel="next"'
        return web.json_response(pages[page - 1], headers=headers)

    async def markdown(request):
        posts.append((await request.json())["markdown"].splitlines()[-1])
        return web.json_response({"code": 0, "message": "ok", "data": {
            "provider": "markdown", "delivered": True,
        }})

    app = web.Application()
    app.router.add_get("/notifications", github)
    app.router.add_post("/private", markdown)
    async with LocalServer(app) as api, aiohttp.ClientSession() as session:
        monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))

        async def restart():
            with closing(client.open_state(tmp_path / "state")) as db:
                await client.poll(session, db, PAT, api.make_url("/private"), "whn_synthetic")

        await restart()
        pages[:] = [[thread(52, 6), thread(51, 1)]]
        await restart()
        assert [url.rsplit("/", 1)[1] for url in posts] == ["52"]
        pages[:] = [[thread(51, 7)]]
        await restart()
        assert [url.rsplit("/", 1)[1] for url in posts] == ["52", "51"]


@pytest.mark.asyncio
async def test_failed_post_then_policy_skip_and_redirect_isolation(tmp_path, monkeypatch, clock):
    requests = []
    mode = "baseline"

    async def handle(request):
        requests.append((request.path, request.headers.get("If-Modified-Since")))
        if request.path == "/notifications":
            if mode == "redirect":
                raise web.HTTPFound("/leak")
            headers = {"Last-Modified": MODIFIED, "Date": BASELINE}
            if mode == "link":
                headers["Link"] = f'<{request.url.with_path("/leak")}?page=2>; rel="next"'
            return web.json_response([] if mode == "baseline" else [thread(7, 1)], headers=headers)
        if mode == "fail":
            raise web.HTTPTemporaryRedirect("/leak")
        return web.json_response({"code": 0, "message": "skipped", "data": {
            "provider": "markdown", "retryable": False, "delivered": False,
            "skip_reason": "private_notifications_disabled",
        }})

    app = web.Application()
    app.router.add_route("*", "/{path}", handle)
    async with LocalServer(app) as api, aiohttp.ClientSession() as session:
        monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))
        with closing(client.open_state(tmp_path / "state")) as db:
            async def poll():
                await client.poll(session, db, PAT, api.make_url("/private"), "whn_synthetic")

            await poll()
            for mode in ("link", "redirect", "fail"):
                with pytest.raises(client.PollError):
                    await poll()
            mode = "skip"
            await poll()
            await poll()
    assert [path for path, _ in requests if path != "/notifications"] == ["/private", "/private"]


@pytest.mark.asyncio
async def test_batch_isolates_bad_item_but_stops_on_auth_error(tmp_path, monkeypatch, clock):
    validators, posts = [], []
    newer = "Thu, 25 Oct 2012 15:18:27 GMT"
    items = []
    status = 401

    async def github(request):
        validators.append(request.headers.get("If-Modified-Since"))
        return web.json_response(items, headers={"Last-Modified": newer if items else MODIFIED, "Date": BASELINE})

    async def markdown(request):
        payload = await request.json()
        posts.append(payload["id"])
        if status and payload["markdown"].endswith("/issues/1"):
            return web.Response(status=status)
        if payload["markdown"].endswith("/issues/2"):
            return web.json_response({"code": 0, "message": "partial_failure", "data": {
                "provider": "markdown", "delivered": False, "retryable": True,
            }})
        return web.json_response({"code": 0, "message": "ok", "data": {
            "provider": "markdown", "delivered": True,
        }})

    app = web.Application()
    app.router.add_get("/notifications", github)
    app.router.add_post("/private", markdown)
    async with LocalServer(app) as api, aiohttp.ClientSession() as session:
        monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))

        async def restart():
            with closing(client.open_state(tmp_path / "state")) as db:
                await client.poll(session, db, PAT, api.make_url("/private"), "whn_synthetic")

        await restart()
        items.extend([thread(1, 2), thread(2, 1), thread(3, 1)])
        with pytest.raises(client.PollError, match="401"):
            await restart()
        assert len(posts) == 1
        status = 400
        await restart()
        first, retry, partial, success = posts
        assert first == retry and len({first, partial, success}) == 3
        status = 0
        await restart()
        await restart()
        assert posts == [first, first, partial, success, first]
        assert validators == [None, MODIFIED, MODIFIED, MODIFIED, newer]


@pytest.mark.asyncio
async def test_exhausted_page_waits_for_reset_after_restart(tmp_path, monkeypatch, clock):
    requests = []

    async def github(request):
        requests.append((request.query["page"], clock[0], request.headers.get("If-Modified-Since")))
        if len(requests) == 2:
            return web.Response(status=429, headers={"Retry-After": "120"})
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1500", "Last-Modified": MODIFIED}
        if len(requests) == 1:
            headers["Link"] = f'<{request.url.update_query(page=2)}>; rel="next"'
        return web.json_response([thread(1, 1)], headers=headers)

    app = web.Application()
    app.router.add_get("/notifications", github)
    async with LocalServer(app) as api, aiohttp.ClientSession() as session:
        monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))

        async def restart():
            with closing(client.open_state(tmp_path / "state")) as db:
                await client.poll(session, db, PAT, api.make_url("/private"), "whn_synthetic")

        with pytest.raises(client.PollError, match="配额"):
            await restart()
        with pytest.raises(client.PollError, match="429"):
            await restart()
        await restart()
        await restart()
    assert requests == [("1", 1000, None), ("1", 1501, None), ("1", 1621, None), ("1", 1681, MODIFIED)]


@pytest.mark.asyncio
async def test_markdown_cooldown_survives_restart_without_replaying_success(tmp_path, monkeypatch, clock):
    scans, posts = [], []
    limits = iter(["180", "Thu, 01 Jan 1970 00:25:00 GMT"])

    async def github(request):
        scans.append((clock[0], request.headers.get("If-Modified-Since")))
        first = len(scans) == 1
        return web.json_response(
            [] if first else [thread(k, 1) for k in (1, 2, 3)],
            headers={"Date": BASELINE, "Last-Modified": MODIFIED if first else BASELINE},
        )

    async def markdown(request):
        payload = await request.json()
        key = payload["markdown"].rsplit("/", 1)[1]
        posts.append((key, payload["id"]))
        if key == "2" and (delay := next(limits, None)):
            return web.Response(status=429, headers={"Retry-After": delay}, text="private reason")
        return web.json_response({"code": 0, "message": "ok", "data": {
            "provider": "markdown", "delivered": True,
        }})

    app = web.Application()
    app.router.add_get("/notifications", github)
    app.router.add_post("/markdown", markdown)
    async with LocalServer(app) as api, aiohttp.ClientSession() as session:
        monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))

        async def restart():
            with closing(client.open_state(tmp_path / "state")) as db:
                await client.poll(session, db, PAT, api.make_url("/markdown"), "whn_synthetic")

        await restart()
        for _ in range(2):
            with pytest.raises(client.EndpointError, match="^Markdown HTTP 429$"):
                await restart()
        await restart()
        await restart()
    assert scans == [(1000, None), (1060, MODIFIED), (1240, MODIFIED), (1500, MODIFIED), (1560, BASELINE)]
    assert [key for key, _ in posts] == ["1", "2", "2", "2", "3"]
    assert posts[1] == posts[2] == posts[3]


@pytest.mark.asyncio
async def test_secondary_limit_is_bounded_and_resets_only_after_complete_scan(tmp_path, monkeypatch, clock):
    requests = []
    status = 200

    async def github(request):
        page = request.query["page"]
        if page == "1":
            requests.append(clock[0])
        headers = {"Date": BASELINE, "Last-Modified": MODIFIED}
        if status == 304:
            return web.Response(status=304)
        if status != 200:
            if page == "2":
                return web.Response(status=status, text="private reason")
            headers["Link"] = f'<{request.url.update_query(page=2)}>; rel="next"'
        return web.json_response([], headers=headers)

    app = web.Application()
    app.router.add_get("/notifications", github)
    async with LocalServer(app) as api, aiohttp.ClientSession() as session:
        monkeypatch.setattr(client, "NOTIFICATIONS", api.make_url("/notifications"))

        async def restart():
            with closing(client.open_state(tmp_path / "state")) as db:
                await client.poll(session, db, PAT, api.make_url("/private"), "whn_synthetic")

        await restart()
        status = 429
        for _ in range(5):
            with pytest.raises(client.PollError, match="^GitHub HTTP 429$"):
                await restart()
        with pytest.raises(SystemExit, match="连续限流"):
            await restart()
        status = 304
        await restart()
        for status in (403, 429):
            with pytest.raises(client.PollError, match=str(status)):
                await restart()
        status = 200
        await restart()
        status = 429
        with pytest.raises(client.PollError, match="429"):
            await restart()
        status = 200
        await restart()

    assert [b - a for a, b in zip(requests, requests[1:])] == [
        60, 60, 120, 240, 480, 960, 1800, 60, 60, 120, 60, 60,
    ]
