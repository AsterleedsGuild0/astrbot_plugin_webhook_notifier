"""Static seven-day Token chart for the daily report card."""

from __future__ import annotations

_BASELINE = 204


def _amount(value: int | float, *, tick: bool = False) -> str:
    if value < 10_000:
        return f"{value:.2f}".rstrip("0").rstrip(".")
    # Keep adjacent values such as 0.97亿 and 1.04亿 in the same unit.
    for divisor, unit in ((10**16, "亿亿"), (10**12, "万亿"), (10**8, "亿"), (10**4, "万")):
        if value >= divisor / 2:
            break
    scaled = value / divisor
    if tick:
        return f"{scaled:g}{unit}"
    digits = 2 if scaled < 100 else 1 if scaled < 1000 else 0
    return f"{scaled:.{digits}f}{unit}"


def _status(day: dict) -> str:
    if day["tokens"] is None:
        return ""
    if day["partial"]:
        return "缺报·未结算" if day["pending"] else "部分缺报"
    return "未结算" if day["pending"] else ""


def build_chart(days: list[dict]) -> dict:
    """Project seven consecutive days, oldest first, onto the A2 SVG grid."""
    peak = max(day["tokens"] or 0 for day in days)
    step = 10 ** max(0, len(str(peak)) - 2)
    ceiling = ((peak + step - 1) // step) * step or 1
    top_tick = peak // (2 * step) * (2 * step)
    # Reserve a line above the values for provisional figures, without giving
    # tiny bars a minimum height or changing the scale between columns.
    plot_height = 158 if any(_status(day) for day in days) else 176
    ticks = [
        {"y": _BASELINE - plot_height * value / ceiling, "label": _amount(value, tick=True)}
        for value in (top_tick, top_tick // 2) if value
    ]
    bars = []
    for i, day in enumerate(days):
        tokens = day["tokens"]
        height = plot_height * (tokens or 0) / ceiling
        bars.append({
            "date": day["date"][5:].replace("-", "/"),
            "x": round(56 + (i + 0.5) * 628 / 7, 2),
            "height": height,
            "label": _amount(tokens) if tokens is not None else "无数据",
            "label_y": _BASELINE - height - (10 if i == 6 else 8),
            "status": _status(day),
        })

    average = None
    if all(day["tokens"] is not None and not day["partial"] and not day["pending"] for day in days):
        total = sum(day["tokens"] for day in days)
        y = _BASELINE - plot_height * total / (7 * ceiling)
        # A2 places the badge between two short historical bars. If even one
        # value would touch it, try another pair, then use the legend instead.
        x = None
        for i in range(5, 0, -1):
            left, right = bars[i - 1], bars[i]
            if min(left["label_y"], right["label_y"]) >= y + 30:
                x = round((left["x"] + right["x"]) / 2, 2)
                break
        average = {"label": _amount(total / 7), "x": x, "y": y}
    return {
        "bars": bars,
        "ticks": ticks,
        "axis_x": 60 if any(len(t["label"]) >= 5 for t in ticks) else 44,
        "average": average,
    }


CHART_TEMPLATE = """
{% set chart = d.chart %}
<style>
.chart-panel {
  background:var(--panel); border:1px solid var(--border); border-radius:14px;
  padding:14px 20px 10px; display:flex; flex-direction:column; gap:4px;
  font-variant-numeric:tabular-nums;
}
.chart-panel .chart-header {
  display:flex; align-items:baseline; justify-content:space-between; gap:12px;
}
.chart-panel .chart-title {
  margin:0; font-size:20px; font-weight:800; color:var(--ink);
  display:flex; align-items:center; gap:8px;
}
.chart-panel .chart-title-sub { font-size:14px; font-weight:600; color:var(--muted); }
.chart-panel .chart-legend {
  display:flex; align-items:center; gap:14px; font-size:13px; font-weight:600; color:var(--muted);
}
.chart-panel .legend-item { display:inline-flex; align-items:center; gap:6px; }
.chart-panel .legend-swatch { width:12px; height:12px; border-radius:3px; background:var(--past); }
.chart-panel .legend-swatch.today { background:var(--accent); }
.chart-panel .legend-line { width:18px; height:0; border-top:2px dashed var(--accent); }
.chart-panel .chart-svg { display:block; width:100%; height:auto; text-anchor:middle; }
.chart-panel .chart-value { paint-order:stroke fill; stroke-width:5px; stroke-linejoin:round; }
.chart-panel .yesterday-bar { fill:color-mix(in srgb, var(--past) 76%, var(--accent)); }
</style>
<section class="chart-panel" aria-label="近 7 日 Token 用量趋势">
  <div class="chart-header">
    <h2 class="chart-title">近 7 日 Token 用量
      <span class="chart-title-sub">{{ chart.bars[0].date|e }} – {{ chart.bars[-1].date|e }} · 真实比例</span>
    </h2>
    <div class="chart-legend">
      <span class="legend-item"><span class="legend-swatch today"></span>报告日</span>
      <span class="legend-item"><span class="legend-swatch"></span>前 6 日</span>
      {% if chart.average %}
      <span class="legend-item"><span class="legend-line"></span>7 日均值{% if chart.average.x is none %} {{ chart.average.label|e }}{% endif %}</span>
      {% endif %}
    </div>
  </div>
  <svg class="chart-svg" viewBox="0 0 706 250" xmlns="http://www.w3.org/2000/svg" role="img"
       aria-label="近7日Token用量柱状图{% for bar in chart.bars %}，{{ bar.date|e }} {{ bar.label|e }}{{ bar.status|e }}{% endfor %}">
    <rect x="598" y="8" width="82" height="236" rx="10" fill="var(--soft)" stroke="var(--border)"/>
    <g fill="var(--muted)" text-anchor="end" font-size="13" font-weight="600">
      {% for tick in chart.ticks %}
      <line x1="{{ chart.axis_x + 8 }}" y1="{{ tick.y }}" x2="686" y2="{{ tick.y }}" stroke="var(--border)"/>
      <text x="{{ chart.axis_x }}" y="{{ tick.y + 5 }}">{{ tick.label|e }}</text>
      {% endfor %}
      <line x1="{{ chart.axis_x + 8 }}" y1="204" x2="686" y2="204" stroke="var(--muted)" stroke-opacity=".65" stroke-width="1.2"/>
      <text x="{{ chart.axis_x }}" y="209">0</text>
    </g>
    {% for bar in chart.bars %}
    {% if bar.height %}
    <rect x="{{ bar.x - 25 }}" y="{{ 204 - bar.height }}" width="50" height="{{ bar.height }}"
          {% if loop.index == 6 %}class="yesterday-bar"{% endif %}
          rx="{{ 4 if bar.height < 16 else 5 }}" fill="{{ 'var(--accent)' if loop.last else 'var(--past)' }}"/>
    {% endif %}
    {% endfor %}
    {% if chart.average %}
    <g transform="translate(0 {{ chart.average.y }})">
      <line x1="{{ chart.axis_x + 8 }}" x2="686" stroke="var(--accent)" stroke-width="1.5" stroke-dasharray="6 4"/>
      {% if chart.average.x is not none %}
      <rect x="{{ chart.average.x - 57 }}" y="-11.5" width="114" height="23" rx="6" fill="var(--panel)" stroke="var(--past)"/>
      <text x="{{ chart.average.x }}" y="4.5" font-size="12.5" font-weight="700" fill="var(--accent)">7日均值 {{ chart.average.label|e }}</text>
      {% endif %}
    </g>
    {% endif %}
    {% for bar in chart.bars %}
    <g fill="{{ 'var(--accent)' if loop.last else 'var(--ink)' }}">
      {% if bar.status %}
      <text x="{{ bar.x }}" y="{{ bar.label_y - 18 }}" font-size="12" font-weight="600" fill="var(--muted)">{{ bar.status|e }}</text>
      {% endif %}
      <text class="chart-value" x="{{ bar.x }}" y="{{ bar.label_y }}" font-size="{{ 15.5 if loop.last else 14 }}"
            font-weight="{{ 800 if loop.last else 700 }}" stroke="{{ 'var(--soft)' if loop.last else 'var(--panel)' }}">{{ bar.label|e }}</text>
      {% if loop.last %}
      <text x="{{ bar.x }}" y="224" font-size="15.5" font-weight="800">{{ bar.date|e }}</text>
      <text x="{{ bar.x }}" y="239" font-size="11.5" font-weight="700">报告日</text>
      {% else %}
      <text x="{{ bar.x }}" y="226" font-size="14.5" font-weight="600" fill="var(--muted)">{{ bar.date|e }}</text>
      {% if loop.index == 6 %}<text x="{{ bar.x }}" y="239" font-size="11" font-weight="500" fill="var(--muted)">昨日</text>{% endif %}
      {% endif %}
    </g>
    {% endfor %}
  </svg>
</section>
"""
