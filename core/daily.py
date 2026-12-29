"""OMP natural-day snapshots. Each public call owns its SQLite connection."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .daily_card import DailyReport
from .delivery_status import history_path
from .display import DEFAULT_DISPLAY_TIMEZONE
from .models import EndpointRecord, NormalizedEvent

_DEVICE = re.compile(r"[A-Za-z0-9\u3400-\u4dbf\u4e00-\u9fff._-]{1,32}")
_INSTANT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
_KEYS = {"event", "version", "device", "timezone", "observedAt", "latestAt", "days"}
_DAY_KEYS = {"day", "requests", "totalTokens", "costUsd"}
_MAX_DEVICES = 16
_RETENTION = timedelta(days=29)  # Including today, retain 30 natural days.


def _instant(value: object) -> datetime:
    if not isinstance(value, str) or not _INSTANT.fullmatch(value):
        raise ValueError("invalid daily timestamp")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("invalid daily timestamp") from exc


def _validate(payload: dict, now: datetime, timezone_name: str) -> tuple[ZoneInfo, str, str | None]:
    if (
        not isinstance(payload, dict) or payload.keys() != _KEYS
        or payload["event"] != "omp.daily_usage"
        or type(payload["version"]) is not int or payload["version"] != 1
        or payload["timezone"] != timezone_name
        or not isinstance(payload["device"], str) or not _DEVICE.fullmatch(payload["device"])
        or not isinstance(payload["days"], list) or not 1 <= len(payload["days"]) <= 8
        or now.utcoffset() is None
    ):
        raise ValueError("invalid daily snapshot")
    observed = _instant(payload["observedAt"])
    if observed > now + timedelta(minutes=5) or observed < now - timedelta(days=8):
        raise ValueError("daily snapshot outside acceptance window")
    latest = _instant(payload["latestAt"]) if payload["latestAt"] is not None else None
    if latest is not None and latest > observed:
        raise ValueError("latestAt after observedAt")
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("unknown daily timezone") from exc
    sampled = observed.astimezone(zone).date()
    seen = set()
    for item in payload["days"]:
        if not isinstance(item, dict) or item.keys() != _DAY_KEYS or not isinstance(item["day"], str):
            raise ValueError("invalid daily entry")
        day = date.fromisoformat(item["day"])
        if item["day"] != day.isoformat() or day in seen or not 0 <= (sampled - day).days <= 7:
            raise ValueError("invalid daily date")
        seen.add(day)
        for key in ("requests", "totalTokens"):
            if type(item[key]) is not int or not 0 <= item[key] <= 2**53 - 1:
                raise ValueError("invalid daily count")
        cost = item["costUsd"]
        if cost is not None and (type(cost) not in (float, int) or not 0 <= cost <= 2**53 - 1):
            raise ValueError("invalid daily cost")
    return zone, observed.isoformat(), latest.isoformat() if latest else None


class DailyUsage:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "daily_usage.sqlite3"

    def _key(self, record: EndpointRecord) -> str:
        # Same route lifetime as delivery history, independent of name and token rotation.
        return history_path(self.path.parent, record).stem

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE IF NOT EXISTS usage (
                    route TEXT, zone TEXT, day TEXT, device TEXT,
                    observed TEXT, latest TEXT, requests INTEGER, tokens INTEGER, cost REAL,
                    PRIMARY KEY (route, zone, day, device)
                );
                CREATE INDEX IF NOT EXISTS usage_day ON usage(day);
                CREATE TABLE IF NOT EXISTS claims (
                    route TEXT, zone TEXT, day TEXT, PRIMARY KEY (route, zone, day)
                );
                CREATE INDEX IF NOT EXISTS claims_day ON claims(day);
            """)
            yield db

    @staticmethod
    def _prune(db: sqlite3.Connection, today: date) -> None:
        cutoff = (today - _RETENTION).isoformat()
        db.execute("DELETE FROM usage WHERE day < ?", (cutoff,))
        db.execute("DELETE FROM claims WHERE day < ?", (cutoff,))

    def save(self, record: EndpointRecord, payload: dict, now: datetime, timezone_name: str) -> None:
        zone, observed, latest = _validate(payload, now, timezone_name)
        route = self._key(record)
        with self._db() as db:
            # Start a write transaction before counting devices, even on concurrent first uploads.
            self._prune(db, now.astimezone(zone).date())
            db.executemany("""
                INSERT INTO usage VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(route, zone, day, device) DO UPDATE SET
                    observed=excluded.observed, latest=excluded.latest,
                    requests=excluded.requests, tokens=excluded.tokens, cost=excluded.cost
                WHERE excluded.observed > usage.observed
            """, ((route, timezone_name, item["day"], payload["device"], observed, latest,
                   item["requests"], item["totalTokens"], item["costUsd"]) for item in payload["days"]))
            count = db.execute("SELECT count(DISTINCT device) FROM usage WHERE route=? AND zone=?",
                               (route, timezone_name)).fetchone()[0]
            if count > _MAX_DEVICES:
                raise ValueError("too many daily devices")

    def due_records(self, records: Iterable[EndpointRecord], day: date, timezone_name: str) -> list[EndpointRecord]:
        """Caller filters endpoint lifecycle. A first sample today cannot enable yesterday."""
        if not self.path.exists():
            return []
        with self._db() as db:
            self._prune(db, day + timedelta(days=1))
            routes = {row[0] for row in db.execute("""
                SELECT route FROM usage WHERE zone=? AND day BETWEEN ? AND ?
                EXCEPT SELECT route FROM claims WHERE zone=? AND day=?
            """, (timezone_name, (day - timedelta(days=6)).isoformat(), day.isoformat(),
                  timezone_name, day.isoformat()))}
        return [record for record in records if self._key(record) in routes] if routes else []

    def claim(self, record: EndpointRecord, day: date, timezone_name: str = DEFAULT_DISPLAY_TIMEZONE) -> bool:
        with self._db() as db:
            return db.execute("INSERT OR IGNORE INTO claims VALUES (?, ?, ?)",
                              (self._key(record), timezone_name, day.isoformat())).rowcount == 1

    def report(self, record: EndpointRecord, day: date, timezone_name: str) -> NormalizedEvent | None:
        if not self.path.exists():
            return None
        week = {(day - timedelta(days=i)).isoformat(): {} for i in reversed(range(7))}
        devices = {}
        with self._db() as db:
            for row in db.execute("""
                SELECT * FROM usage WHERE route=? AND zone=? AND day BETWEEN ? AND ?
                ORDER BY day, device
            """, (self._key(record), timezone_name, next(iter(week)), day.isoformat())):
                week[row["day"]][row["device"]] = row
                devices[row["device"]] = row
        if not devices:
            return None
        return _report(record, day, ZoneInfo(timezone_name), week, devices)


def _total(rows: dict[str, sqlite3.Row]) -> tuple[int, int, float | None]:
    cost = 0.0
    requests = tokens = 0
    for row in rows.values():
        requests += row["requests"]
        tokens += row["tokens"]
        cost = cost + row["cost"] if cost is not None and row["cost"] is not None else None
    return requests, tokens, cost


def _money(cost: float | None) -> str:
    if cost is None:
        return "费用未知"
    if 0 < cost < 0.0001:
        return "< $0.0001"
    return f"${cost:,.4f}"


def _usage(requests: int, tokens: int, cost: float | None) -> str:
    return f"{requests:,} 次请求 · {tokens:,} Token · {_money(cost)}"


def _report(record: EndpointRecord, day: date, zone: ZoneInfo, week: dict, devices: dict) -> NormalizedEvent:
    def local(stamp: str) -> datetime:
        return datetime.fromisoformat(stamp).astimezone(zone)

    def pending(row: sqlite3.Row) -> bool:
        return local(row["observed"]).date().isoformat() <= row["day"]

    current = week[day.isoformat()]
    previous = week[(day - timedelta(days=1)).isoformat()]
    missing = devices.keys() - current.keys()
    totals = []
    trend = []
    for key, rows in week.items():
        req, tokens, cost = _total(rows) if rows else (None, None, None)
        partial = len(rows) < len(devices)
        unsettled = any(pending(row) for row in rows.values())
        totals.append(dict(date=key, requests=req, tokens=tokens, cost=cost,
                           partial=partial, pending=unsettled))
        value = _usage(req, tokens, cost) if rows else "无数据"
        if rows and partial:
            value += " · 部分设备缺报"
        if unsettled:
            value += " · 未结算"
        trend.append(f"{key[5:]}  {value}")
    yesterday, today = totals[-2:]
    req, tokens, cost = today["requests"], today["tokens"], today["cost"]
    provisional = today["pending"]
    summary = _usage(req, tokens, cost) if current else "当日暂无数据"
    if current and missing:
        summary = "已报小计：" + summary
    if provisional:
        summary += "（未结算）"
    fields = []

    def field(label: str, value: str) -> None:
        fields.append({"label": label, "value": value})

    if missing:
        field("缺报设备", "、".join(sorted(missing)) + "（不计为零）")
    comparison = "缺少可比数据"
    if current and not missing and previous.keys() == current.keys():
        old_req, old_tokens, old_cost = yesterday["requests"], yesterday["tokens"], yesterday["cost"]
        delta = "费用未知"
        if cost is not None and old_cost is not None:
            delta = ("+" if cost >= old_cost else "−") + _money(abs(cost - old_cost))
        comparison = f"请求 {req - old_req:+,} 次 · Token {tokens - old_tokens:+,} · {delta}"
        if provisional or yesterday["pending"]:
            comparison += "（含未结算数据）"
    field("较前一天", comparison)
    details = []
    for device in sorted(devices):
        row = devices[device]
        observed = local(row["observed"]).strftime("%m-%d %H:%M")
        latest = local(row["latest"]).strftime("%m-%d %H:%M") if row["latest"] else "未知"
        value = "缺报" if device in missing else _usage(row["requests"], row["tokens"], row["cost"])
        if device not in missing and pending(row):
            value += "（未结算）"
        field("设备", f"{device} · {value}\n采样 {observed} · 最近入库消息 {latest}")
        details.append({
            "name": device, "requests": row["requests"] if device in current else None,
            "tokens": row["tokens"] if device in current else None,
            "cost": row["cost"] if device in current else None,
            "state": "缺报" if device in missing else "未结算" if pending(row) else "",
            "observed": observed, "latest": latest,
        })
    field("近七天趋势", "\n".join(trend))
    field("统计口径", f"{zone.key} · 仅含已索引消息 · OMP 估算费用，非实际扣费")
    return DailyReport(
        week=totals, devices=details, zone=zone.key, show_caption=False,
        provider="omp", event="omp.daily_report", source={"name": record.name, "url": None},
        title=f"OMP 用量日报 · {day.isoformat()}", status="warning" if missing else "info",
        summary=summary, fields=fields, emitted_at=max(row["observed"] for row in devices.values()),
    )
