from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from core.daily import DailyUsage
from core.models import EndpointRecord, TargetAlias
from core.renderer import render_html_default, render_image_caption, render_text_default

ZONE = "Asia/Shanghai"
NOW = datetime(2026, 12, 28, 16, 5, tzinfo=timezone.utc)
DAY = date(2026, 12, 28)
TODAY = DAY + timedelta(days=1)


@pytest.fixture
def record():
    return EndpointRecord(
        name="工作机", path="u/a/work", provider="omp", token_hash="unused",
        token_hash_algorithm="hmac-sha256", owner_user_id="alice", owner_platform_id="bot1",
        targets=[TargetAlias("self", "bot1:FriendMessage:alice")], status="active",
        created_at="2026-11-01T00:00:00Z",
    )


def entry(day=DAY, requests=2, tokens=400, cost=1.2):
    return {"day": day.isoformat(), "requests": requests, "totalTokens": tokens, "costUsd": cost}


def snapshot(*days, **changes):
    return {
        "event": "omp.daily_usage", "version": 1, "device": "Mac", "timezone": ZONE,
        "observedAt": "2026-12-28T16:05:00.000Z", "latestAt": "2026-12-28T23:58:03+08:00",
        "days": list(days), **changes,
    }


def test_overwrite_is_per_day_and_device_not_arrival_order(tmp_path, record):
    store = DailyUsage(tmp_path)
    for payload in (
        snapshot(entry(requests=30), observedAt="2026-12-29T00:01:00+08:00"),
        snapshot(entry()), snapshot(entry()),
        snapshot(entry(requests=90), entry(DAY - timedelta(days=1), 1, 350, .9),
                 observedAt="2026-12-29T00:04:59+08:00"),
        snapshot(entry(requests=99)),  # Equal timestamp cannot replace the accepted value.
        snapshot(entry(requests=3), entry(DAY - timedelta(days=1)), device="主机_2"),
    ):
        store.save(record, payload, NOW, ZONE)
    event = DailyUsage(tmp_path).report(record, DAY, ZONE)
    assert event.event == "omp.daily_report"
    assert event.summary == "5 次请求 · 800 Token · $2.4000"
    rendered = render_text_default(event)
    for part in ("2026-12-28", "Mac", "主机_2", "近七天趋势", "12-22", "12-28 23:58",
                 "12-29 00:05", "请求 +2 次", "Token +50", "+$0.3000", "估算费用", "非实际扣费"):
        assert part in rendered
    assert "未结算" not in rendered
    html = render_html_default(event)
    for part in ("2026-12-28", "Mac", "主机_2", "+66.7%", "+6.7%", "+14.3%", "160 Token", "2 天有数据"):
        assert part in html
    assert "报告日排第" not in html and not render_image_caption(event)


def test_partial_unknown_unsettled_and_expired_reports(tmp_path, record):
    store = DailyUsage(tmp_path)
    assert store.report(record, DAY, ZONE) is None
    assert store.due_records([record], DAY, ZONE) == []
    assert not store.path.exists()
    store.save(record, snapshot(entry(TODAY, cost=None), latestAt=None), NOW, ZONE)
    assert store.due_records([record], DAY, ZONE) == []
    store.save(record, snapshot(entry(), device="TokenPC"), NOW, ZONE)
    event = store.report(record, TODAY, ZONE)
    assert event.summary == "已报小计：2 次请求 · 400 Token · 费用未知（未结算）"
    text = render_text_default(event)
    assert "TokenPC · 缺报" in text and "缺少可比数据" in text
    assert "最近入库消息 未知" in text
    html = render_html_default(event)
    for part in ("TokenPC", "部分设备缺报", "未结算", "未知", "缺少可比数据"):
        assert part in html
    assert "$0.00" not in html
    tomorrow = TODAY + timedelta(days=1)
    assert "当日暂无数据" in render_text_default(store.report(record, tomorrow, ZONE))
    assert "当日暂无数据" in render_html_default(store.report(record, tomorrow, ZONE))
    stale = TODAY + timedelta(days=7)
    assert store.due_records([record], stale, ZONE) == []
    assert store.report(record, stale, ZONE) is None
    store.due_records([], TODAY + timedelta(days=31), ZONE)
    assert store.report(record, TODAY, ZONE) is None


def test_complete_daily_card_and_zero_baseline(tmp_path, record):
    store = DailyUsage(tmp_path)
    days = [entry(DAY - timedelta(days=i), requests=0, tokens=0, cost=0) for i in range(1, 7)]
    store.save(record, snapshot(*days, entry(requests=6091, tokens=435539842, cost=434.30379)), NOW, ZONE)
    html = render_html_default(store.report(record, DAY, ZONE))
    for part in ("4.36", "435,539,842", "71,505 Token", "报告日排第 1", "前日为零", "$434.30"):
        assert part in html
    assert "434.30379" not in html and "A2 版" not in html

    empty = render_html_default(store.report(record, DAY - timedelta(days=1), ZONE))
    assert "持平" in empty and "报告日排第" not in empty


def test_claim_is_atomic_scoped_and_survives_reload(tmp_path, record):
    store = DailyUsage(tmp_path)
    store.save(record, snapshot(entry()), NOW, ZONE)
    renamed = replace(record, name="重命名", token_hash="rotated")
    others = [replace(record, **update) for update in (
        {"owner_user_id": "bob"}, {"owner_platform_id": "bot2"}, {"path": "u/b/work"},
        {"created_at": NOW.isoformat()}, {"targets": [TargetAlias("new", "bot2:FriendMessage:alice")]},
    )]
    for other in others:
        assert store.report(other, DAY, ZONE) is None
    assert store.report(record, DAY, "UTC") is None
    assert store.due_records([*others, renamed], DAY, ZONE) == [renamed]
    with ThreadPoolExecutor(max_workers=4) as pool:
        claimed = list(pool.map(lambda _: DailyUsage(tmp_path).claim(record, DAY, ZONE), range(8)))
    assert sum(claimed) == 1
    assert not DailyUsage(tmp_path).claim(renamed, DAY)
    assert store.due_records([renamed], DAY, ZONE) == []
    assert store.report(renamed, DAY, ZONE).source["name"] == renamed.name
    assert store.claim(record, TODAY, ZONE)
    assert store.claim(record, DAY, "UTC")
    assert all(store.claim(other, DAY, ZONE) for other in others)


@pytest.mark.parametrize("payload", [
    snapshot(), snapshot(entry(), entry()), snapshot(entry(TODAY + timedelta(days=1))),
    snapshot(entry(DAY - timedelta(days=7))), snapshot(entry(), session="not allowed"),
    snapshot({**entry(), "path": "not allowed"}), snapshot(entry(), event="other"),
    snapshot(entry(), version=True), snapshot(entry(), timezone="UTC"),
    snapshot(entry(), observedAt="2026-12-28T16:05:00"),
    snapshot(entry(), observedAt="2026-12-28T16:11:00Z"),
    snapshot(entry(), latestAt="2026-12-29T16:00:00Z"),
    snapshot(entry(), device="a/b"), snapshot(entry(), device="x" * 33),
    snapshot(entry(requests=True)), snapshot(entry(tokens=-1)), snapshot(entry(tokens=2**64)),
    snapshot(entry(), entry(TODAY, cost=float("nan"))), snapshot(entry(cost=float("inf"))),
    snapshot(entry(cost=False)), snapshot(entry(cost=-1)),
])
def test_invalid_snapshot_never_partially_saved(tmp_path, record, payload):
    store = DailyUsage(tmp_path)
    with pytest.raises(ValueError):
        store.save(record, payload, NOW, ZONE)
    assert store.report(record, TODAY, ZONE) is None


def test_device_limit_rolls_back_without_blocking_updates(tmp_path, record):
    store = DailyUsage(tmp_path)
    for i in range(16):
        store.save(record, snapshot(entry(), device=str(i)), NOW, ZONE)
    with pytest.raises(ValueError):
        store.save(record, snapshot(entry(), device="extra"), NOW, ZONE)
    store.save(record, snapshot(entry(requests=10), device="0", observedAt="2026-12-28T16:05:01Z"), NOW, ZONE)
    assert store.report(record, DAY, ZONE).summary.startswith("40 次请求")
