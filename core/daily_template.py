"""OMP 用量日报的静态图片模板。"""

from .daily_chart import CHART_TEMPLATE

DAILY_TEMPLATE = (
    """\
{% set d = event.daily -%}
{% autoescape true -%}
<!doctype html>
<html lang="zh-CN" data-theme="{% if event.theme == 'dark' %}dark{% else %}light{% endif %}">
<head>
<meta charset="utf-8">
<title>OMP 用量日报</title>
<style>
  :root {
    --ink: #0F172A;
    --muted: #64748B;
    --accent: #1D4ED8;
    --border: #E2E8F0;
    --panel: #FFFFFF;
    --soft: #EFF6FF;
    --past: #BFDBFE;
    --card: #F8FAFC;
    --date: #1E293B;
    --label: #334155;
    --secondary: #475569;
    --divider: #CBD5E1;
    --primary-border: #93C5FD;
    --primary-label: #1E3A8A;
    --primary-tag: #DBEAFE;
    --primary-unit: #2563EB;
    --primary-detail: #3B5998;
  }

  :root[data-theme="dark"] {
    --ink: #F1F5F9;
    --muted: #A5B4C8;
    --accent: #7DB5FF;
    --border: #334155;
    --panel: #0F172A;
    --soft: #172F51;
    --past: #446A9E;
    --card: #1E293B;
    --date: #E2E8F0;
    --label: #D9E2EF;
    --secondary: #CBD5E1;
    --divider: #475569;
    --primary-border: #4776AF;
    --primary-label: #DBEAFE;
    --primary-tag: #203F69;
    --primary-unit: #93C5FD;
    --primary-detail: #B6D3F8;
  }

  *, *::before, *::after { box-sizing: border-box; }

  html, body {
    width: fit-content;
    margin: 0;
    padding: 0;
    background: var(--panel);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB",
                 "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
    -webkit-font-smoothing: antialiased;
  }

  main {
    width: 812px;
    padding: 20px 32px 18px;
    display: flex;
    flex-direction: column;
    gap: 14px;
    border-top: 6px solid var(--accent);
    overflow-wrap: anywhere;
  }

  .header {
    display: flex;
    align-items: flex-end;
    justify-content: space-between;
    gap: 14px;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--border);
  }

  h1 {
    display: flex;
    align-items: center;
    flex-shrink: 0;
    gap: 12px;
    margin: 0;
    font-size: 32px;
    font-weight: 800;
    line-height: 1.15;
    letter-spacing: -0.02em;
  }

  h1::before {
    content: "";
    width: 10px;
    height: 28px;
    border-radius: 3px;
    background: var(--accent);
  }

  .meta-right {
    text-align: right;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  .date-line {
    font-size: 20px;
    font-weight: 700;
    color: var(--date);
    font-variant-numeric: tabular-nums;
  }

  .scope-line {
    font-size: 14px;
    font-weight: 500;
    color: var(--muted);
  }

  .notice {
    color: var(--primary-label);
    background: var(--soft);
    padding: 8px 16px;
    border-radius: 10px;
    font-size: 15px;
    font-weight: 600;
  }

  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 14px;
    font-variant-numeric: tabular-nums;
  }

  .kpi-card {
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 16px 13px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .kpi-card.primary {
    background: var(--soft);
    border: 1.5px solid var(--primary-border);
  }

  .kpi-label-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    font-size: 16px;
    font-weight: 700;
    color: var(--label);
  }

  .kpi-tag {
    font-size: 12px;
    font-weight: 600;
    color: var(--secondary);
    background: var(--border);
    padding: 2px 7px;
    border-radius: 4px;
  }

  .kpi-value {
    display: flex;
    align-items: baseline;
    gap: 4px;
    min-height: 45px;
    font-size: clamp(18px, 300px / var(--chars), 42px);
    font-weight: 800;
    line-height: 1.08;
    letter-spacing: -0.025em;
  }

  .kpi-unit {
    font-size: 20px;
    font-weight: 700;
    color: var(--secondary);
    letter-spacing: 0;
  }

  .kpi-exact {
    font-size: 13px;
    font-weight: 500;
    color: var(--muted);
    line-height: 1.3;
    min-height: 18px;
    margin-bottom: 2px;
  }

  .kpi-delta {
    margin-top: auto;
    padding-top: 10px;
    border-top: 1px dashed var(--divider);
    display: flex;
    flex-direction: column;
    gap: 3px;
  }

  .delta-main {
    font-size: 16px;
    font-weight: 800;
    color: var(--accent);
  }

  .delta-sub {
    font-size: 13px;
    font-weight: 500;
    color: var(--muted);
  }

  .primary .kpi-label-row { color: var(--primary-label); }
  .primary .kpi-tag { color: var(--accent); background: var(--primary-tag); }
  .primary .kpi-value { color: var(--accent); }
  .primary .kpi-unit { color: var(--primary-unit); }
  .primary .kpi-exact { color: var(--primary-detail); }
  .primary .kpi-delta { border-top-color: var(--past); }

  .summary-bar {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px;
    padding: 10px 16px;
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 10px;
  }

  .summary-item {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .summary-item + .summary-item {
    border-left: 1px solid var(--border);
    padding-left: 16px;
  }

  .summary-label {
    font-size: 13px;
    font-weight: 600;
    color: var(--muted);
  }

  .summary-val {
    font-size: 18px;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
  }

  .devices {
    width: 100%;
    table-layout: fixed;
    border-collapse: collapse;
    text-align: right;
    font-size: 14px;
    font-variant-numeric: tabular-nums;
  }

  .devices th, .devices td {
    padding: 6px 10px;
    border-bottom: 1px solid var(--border);
  }

  .devices th { color: var(--secondary); font-weight: 600; }
  .devices th:first-child { width: 28%; }
  .devices :is(th, td):first-child { text-align: left; }
  .devices :is(th, td):last-child { width: 15%; color: var(--secondary); }

  .footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    font-size: 13px;
    color: var(--muted);
    font-weight: 500;
    padding-top: 2px;
  }

  .footer-note { color: var(--secondary); }
  .disclaimer { flex-shrink: 0; }
</style>
</head>
<body>
<main>
  <header class="header">
    <h1>OMP 用量日报</h1>
    <div class="meta-right">
      <div class="date-line">{{ d.date }}</div>
      <div class="scope-line">{{ d.zone }} · {{ d.scope }}</div>
    </div>
  </header>

  {% if d.notice %}
  <aside class="notice">{{ d.notice }}</aside>
  {% endif %}

  <section class="kpi-grid" aria-label="核心指标">
    {% for metric in d.metrics %}
    <article class="kpi-card{% if loop.first %} primary{% endif %}">
      <div class="kpi-label-row">
        <span>{{ metric.label }}</span>
        <span class="kpi-tag">{{ metric.tag }}</span>
      </div>
      <div class="kpi-value" style="--chars: {{ metric.value|length + metric.unit|length }}">
        <span>{{ metric.value }}</span>
        {% if metric.unit %}<span class="kpi-unit">{{ metric.unit }}</span>{% endif %}
      </div>
      {% if metric.detail %}<div class="kpi-exact">{{ metric.detail }}</div>{% endif %}
      <div class="kpi-delta">
        <span class="delta-main">{{ metric.delta }}</span>
        <span class="delta-sub">{{ metric.previous }}</span>
      </div>
    </article>
    {% endfor %}
  </section>
"""
    + CHART_TEMPLATE
    + """\
  <section class="summary-bar" aria-label="补充统计">
    <div class="summary-item">
      <span class="summary-label">{{ d.week_label }}</span>
      <span class="summary-val">{{ d.week_total }}</span>
    </div>
    <div class="summary-item">
      <span class="summary-label">单次请求均耗</span>
      <span class="summary-val">{{ d.average }}</span>
    </div>
  </section>

  {% if d.devices %}
  <table class="devices" aria-label="分设备用量">
    <thead>
      <tr><th>设备</th><th>请求次数</th><th>Token 总量</th><th>估算费用</th><th>状态</th></tr>
    </thead>
    <tbody>
      {% for device in d.devices %}
      <tr>
        <th scope="row">{{ device.name }}</th>
        <td>{{ device.requests }}</td>
        <td>{{ device.tokens }}</td>
        <td>{{ device.cost }}</td>
        <td>{{ device.state }}</td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
  {% endif %}

  <footer class="footer">
    <div>
      <div class="footer-note">统计范围：{{ d.date }} 00:00–24:00（{{ d.zone }}）· {{ d.scope }}</div>
      {% if d.freshness %}<div>{{ d.freshness }}</div>{% endif %}
    </div>
    <span class="disclaimer">估算费用仅供参考，非实际账单</span>
  </footer>
</main>
</body>
</html>
{% endautoescape %}
"""
)
