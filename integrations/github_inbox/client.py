"""Forward participating GitHub threads to one dedicated Markdown Endpoint."""

import argparse
import asyncio
import hashlib
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path

import aiohttp
from yarl import URL


NOTIFICATIONS = URL("https://api.github.com/notifications")
QUERY = {"participating": "true", "per_page": "50"}
MAX_BACKOFF = 30 * 60


class PollError(Exception):
    """Safe to print; never include response bodies, credentials or URLs."""


class EndpointError(PollError):
    """An endpoint-wide failure: stop this batch rather than repeat it."""


REQUEST_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError)


def message(thread):
    subject = thread["subject"]
    kind = subject["type"]
    if kind not in ("Issue", "PullRequest") or thread["reason"] == "ci_activity":
        return None
    repo = thread["repository"]["full_name"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII):
        return None
    api, web = ("issues", "issues") if kind == "Issue" else ("pulls", "pull")
    match = re.fullmatch(
        rf"https://api\.github\.com/repos/{re.escape(repo)}/{api}/([1-9][0-9]*)",
        subject["url"] or "",
        re.IGNORECASE,
    )
    if not match:
        return None
    # The Markdown renderer parses paired underscores even inside bare URLs.
    # Keep the full address visible in text and in rendered images.
    literal_repo = repo.replace("_", r"\_")
    link = f"https://github.com/{literal_repo}/{web}/{match[1]}"
    title = " ".join(subject["title"].split())
    title = re.sub(r"([\\`*_\[\]])", r"\\\1", title)
    key = f"{thread['id']}:{thread['updated_at']}"
    return {
        "event": "markdown.message",
        "target_alias": "default",
        "id": hashlib.sha256(key.encode()).hexdigest(),
        "title": "讨论有更新",
        "markdown": f"{literal_repo}：{title}\n\n{link}",
    }


def open_state(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS seen (thread TEXT PRIMARY KEY, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS poll (
            baseline TEXT, modified TEXT, next_poll REAL NOT NULL
        );
        INSERT INTO poll (baseline, modified, next_poll)
            SELECT NULL, NULL, 0 WHERE NOT EXISTS (SELECT 1 FROM poll);
    """)
    if not any(column[1] == "backoff" for column in db.execute("PRAGMA table_info(poll)")):
        db.execute("ALTER TABLE poll ADD COLUMN backoff INTEGER NOT NULL DEFAULT 0")
    return db


def _retry_after(value, now):
    try:
        return int(value)
    except ValueError:
        try:
            return parsedate_to_datetime(value).timestamp() - now
        except (ValueError, OverflowError, OSError):
            return 0  # Ignore malformed hints, not the minimum polling interval.


def schedule(db, headers, *, github_status=None):
    now = time.time()
    deadline = now + max(60, _retry_after(headers.get("Retry-After", "0"), now))
    backoff = 0
    if github_status is not None:
        deadline = max(deadline, now + int(headers.get("X-Poll-Interval", 0)))
        if headers.get("X-RateLimit-Remaining") == "0" and "X-RateLimit-Reset" in headers:
            deadline = max(deadline, int(headers["X-RateLimit-Reset"]) + 1)
        elif github_status in (403, 429):
            previous = db.execute("SELECT backoff FROM poll").fetchone()[0]
            backoff = min(MAX_BACKOFF, max(60, previous * 2))
            deadline = max(deadline, now + backoff)
    with db:
        db.execute(
            "UPDATE poll SET next_poll = max(next_poll, ?), backoff = max(backoff, ?)",
            (deadline, backoff),
        )
    if backoff == MAX_BACKOFF:
        raise SystemExit(f"GitHub HTTP {github_status} 连续限流或拒绝访问，已停止。请核对权限和配额后重启")


async def inbox(session, db, pat, modified):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": f"Bearer {pat}",
    }
    if modified:
        headers["If-Modified-Since"] = modified
    updates = {}
    page = 1
    while True:
        url = NOTIFICATIONS.with_query({**QUERY, "page": page})
        async with session.get(url, headers=headers, allow_redirects=False) as response:
            schedule(db, response.headers, github_status=response.status)
            if response.status == 304 and page == 1 and modified:
                return None
            if response.status != 200:
                raise PollError(f"GitHub HTTP {response.status}")
            if page == 1:
                started = response.headers["Date"]
                modified = response.headers.get("Last-Modified")
                headers.pop("If-Modified-Since", None)
            threads = await response.json()
            if not isinstance(threads, list):
                raise PollError("GitHub 通知列表格式错误")
            for thread in threads:
                payload = message(thread)
                if payload is None:
                    continue
                key, stamp = thread["id"], thread["updated_at"]
                if key not in updates or updates[key][0] < stamp:
                    updates[key] = stamp, payload
            if "next" not in response.links:
                return started, modified, updates
            if response.headers.get("X-RateLimit-Remaining") == "0":
                raise PollError("GitHub 配额已耗尽，等待下次轮询")
            # Pagination must never choose the PAT destination or change the filter.
            following = response.links["next"]["url"]
            page += 1
            if following.with_query(None) != NOTIFICATIONS or following.query.get("page") != str(page):
                raise PollError("GitHub 分页链接异常")


async def deliver(session, db, endpoint, token, payload):
    async with session.post(
        endpoint, json=payload, headers={"Authorization": f"Bearer {token}"},
        allow_redirects=False,
    ) as response:
        if response.status == 429:
            schedule(db, response.headers)
        if response.status in (401, 403, 404, 429) or 300 <= response.status < 400:
            raise EndpointError(f"Markdown HTTP {response.status}")
        if response.status != 200:
            raise PollError(f"Markdown HTTP {response.status}")
        result = await response.json()
    data = result["data"]
    if result["code"] == 0 and data["provider"] == "markdown":
        status = result["message"]
        if status == "ok" and data["delivered"] is True:
            return "服务端报告送达"
        if status == "skipped" and data["retryable"] is False:
            return "幂等重放" if data["skip_reason"] == "idempotency_replay" else "策略跳过"
        if status in ("partial_failure", "partial_delivery"):
            return "投递未全部成功，请检查目标绑定和平台状态"
    raise PollError("Markdown 响应异常")


async def poll(session, db, pat, endpoint, token):
    baseline, modified, deadline, backoff = db.execute(
        "SELECT baseline, modified, next_poll, backoff FROM poll"
    ).fetchone()
    await asyncio.sleep(max(0, deadline - time.time()))
    schedule(db, {})
    snapshot = await inbox(session, db, pat, modified)
    if backoff:  # Only a complete scan or 304 ends the GitHub failure streak.
        with db:
            db.execute("UPDATE poll SET backoff = 0")
    if snapshot is None:
        return
    started, modified, updates = snapshot
    if baseline is None:
        # Reading a thread during pagination can shift an older, unseen thread
        # onto an already scanned page. Keep GitHub's UTC cutoff across restarts.
        baseline = parsedate_to_datetime(started).strftime("%Y-%m-%dT%H:%M:%SZ")
        with db:
            db.executemany(
                "INSERT INTO seen VALUES (?, ?)",
                ((key, stamp) for key, (stamp, _) in updates.items()),
            )
            db.execute("UPDATE poll SET baseline = ?, modified = ?", (baseline, modified))
        print("首次同步完成，未补发已有通知", flush=True)
        return

    # Keep POSTs outside transactions: an endpoint error must not roll back
    # its cooldown or any earlier terminal result.
    failed = False
    for key, (stamp, payload) in updates.items():
        previous = db.execute("SELECT updated FROM seen WHERE thread = ?", (key,)).fetchone()
        if stamp <= (previous[0] if previous else baseline):
            continue
        try:
            status = await deliver(session, db, endpoint, token, payload)
        except EndpointError:
            raise
        except (PollError, *REQUEST_ERRORS) as exc:
            failed = True
            print(exc if isinstance(exc, PollError) else type(exc).__name__, file=sys.stderr)
            continue
        with db:
            db.execute("INSERT OR REPLACE INTO seen VALUES (?, ?)", (key, stamp))
        print(status, flush=True)
    if not failed:
        with db:
            db.execute("UPDATE poll SET modified = ?", (modified,))


def _endpoint():
    private = os.environ.get("WHN_PRIVATE_URL")
    group = os.environ.get("WHN_TRUSTED_GROUP_URL")
    if bool(private) == bool(group):
        raise SystemExit("请只设置 WHN_PRIVATE_URL（推荐）或管理员指定的 WHN_TRUSTED_GROUP_URL 之一")
    try:
        endpoint = URL(private or group)
        if (endpoint.scheme == "https" and endpoint.host and endpoint.user is None
                and endpoint.password is None and not endpoint.query_string and not endpoint.fragment):
            return endpoint
    except ValueError:
        pass
    raise SystemExit("Markdown Endpoint 必须是无凭据、查询参数或片段的完整 HTTPS 地址")


async def run(state):
    pat = os.environ.get("WHN_GITHUB_PAT", "")
    token = os.environ.get("WHN_TOKEN", "")
    endpoint = _endpoint()
    if not re.fullmatch(r"ghp_[A-Za-z0-9]+", pat) or not re.fullmatch(r"whn_[A-Za-z0-9_-]+", token):
        raise SystemExit("请分别设置 WHN_GITHUB_PAT（classic PAT）和 WHN_TOKEN（Markdown Token）")
    with closing(open_state(state)) as db:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=60), cookie_jar=aiohttp.DummyCookieJar(),
        ) as session:
            while True:
                try:
                    await poll(session, db, pat, endpoint, token)
                except PollError as exc:
                    print(exc, file=sys.stderr)
                except REQUEST_ERRORS as exc:
                    print(f"请求或解析失败：{type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path.home() / ".whn-inbox" / "state.sqlite3")
    try:
        asyncio.run(run(parser.parse_args().state))
    except KeyboardInterrupt:
        pass
