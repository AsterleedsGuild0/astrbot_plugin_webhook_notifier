"""Presentation for the built-in OMP daily card; never parse the text fallback."""

from dataclasses import dataclass

from .daily_chart import build_chart
from .models import NormalizedEvent


@dataclass(kw_only=True)
class DailyReport(NormalizedEvent):
    week: list[dict]
    devices: list[dict]
    zone: str


def _count(n: int) -> tuple[str, str]:
    for unit, scale in (("万亿", 10**12), ("亿", 10**8), ("万", 10**4)):
        if n >= scale:
            return f"{n / scale:,.2f}", unit
    return f"{n:,}", ""


def _money(n: float | None) -> str:
    if n is None:
        return "未知"
    if 0 < n < .01:
        return "< $0.01"
    if n >= 1_000_000:
        return "$" + "".join(_count(int(n)))
    return f"${n:,.2f}"


def _change(value, old) -> str:
    if old == 0:
        return "持平" if value == 0 else "前日为零"
    if value == old:
        return "持平"
    rate = (value - old) / old * 100
    if abs(rate) > 999999:
        return "增幅超 999,999%"
    if abs(rate) < .05:
        return ("增长" if rate > 0 else "下降") + "不足 0.1%"
    amount = f"{abs(rate):,.1f}%"
    return ("▲ +" if rate > 0 else "▼ −") + amount


def _metrics(today, previous):
    comparable = not any(d["partial"] or d["pending"] for d in (today, previous))
    for key, label, tag in (("tokens", "Token 总量", "核心用量"), ("requests", "请求次数", "单日总量"),
                            ("cost", "估算费用", "非账单")):
        n, old = today[key], previous[key]
        value, unit, detail = "—", "", ""
        delta, baseline = "缺少可比数据", ""
        if key == "cost" and today["tokens"] is not None:
            value = _money(n)
        elif n is not None:
            if key == "tokens":
                value, unit = _count(n)
                if unit:
                    detail = f"精确 {n:,}"
            else:
                value, unit = (_count(n) if n >= 1_000_000 else (f"{n:,}", ""))
                unit += "次"
        if comparable and n is not None and old is not None:
            delta = _change(n, old)
            if key == "requests":
                detail = f"净增 {n - old:+,} 次" if n >= old else f"减少 {old - n:,} 次"
            before = _money(old) if key == "cost" else f"{old:,}" + (" 次" if key == "requests" else "")
            baseline = "前日 " + before
        yield dict(label=label, tag=tag, value=value, unit=unit, detail=detail,
                   delta=delta, previous=baseline)


def daily_card_view(report: DailyReport) -> dict:
    week, devices = report.week, report.devices
    previous, today = week[-2:]
    tokens = today["tokens"]
    single = len(devices) == 1
    notices = []
    if tokens is None:
        notices.append("当日暂无数据")
    elif today["partial"]:
        notices.append("部分设备缺报，仅统计已报用量")
    if today["pending"]:
        notices.append("当日用量未结算")
    values = [d["tokens"] for d in week if d["tokens"] is not None]
    if all(not d["partial"] and not d["pending"] for d in week):
        rank = 1 + sum(v > tokens for v in values)
        label = f"近 7 日累计（报告日排第 {rank}）"
    else:
        label = f"近 7 日已报小计（{len(values)} 天有数据）"
    total, unit = _count(sum(values))
    rows = []
    if not single:
        for dev in sorted(devices, key=lambda d: d["tokens"] if d["tokens"] is not None else -1, reverse=True):
            missing = dev["tokens"] is None
            rows.append(dict(name=dev["name"], state=dev["state"] or "已报",
                             requests="—" if missing else f'{dev["requests"]:,}',
                             tokens="—" if missing else "".join(_count(dev["tokens"])),
                             cost="—" if missing else _money(dev["cost"])))
    freshness = ""
    if single:
        freshness = f'采样 {devices[0]["observed"]} · 最近入库消息 {devices[0]["latest"]}'
    return dict(date=today["date"], zone="北京时间" if report.zone == "Asia/Shanghai" else report.zone,
                scope=devices[0]["name"] + " 单机" if single else f"{len(devices)} 台设备",
                notice=" · ".join(notices), metrics=list(_metrics(today, previous)),
                chart=build_chart(week), week_label=label,
                week_total=f"{total} {unit} Token" if unit else f"{total} Token",
                average=f'{tokens / today["requests"]:,.0f} Token' if today["requests"] else "—",
                devices=rows, freshness=freshness)
