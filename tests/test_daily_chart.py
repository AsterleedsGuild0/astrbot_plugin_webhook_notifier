from datetime import date, timedelta
from xml.etree import ElementTree as ET

import pytest

from core.daily_chart import CHART_TEMPLATE, build_chart
from core.renderer import render_html_template


def _week(*tokens):
    return [
        {"date": (date(2026, 12, 26) + timedelta(days=i)).isoformat(),
         "tokens": value, "partial": value is None, "pending": False}
        for i, value in enumerate(tokens)
    ]


def _render(days):
    html = render_html_template(
        "{% set d = event.daily %}" + CHART_TEMPLATE, {"daily": {"chart": build_chart(days)}}
    )
    section = ET.fromstring(html[html.index("<section"):])
    return "".join(section.itertext()), section.find("{*}svg")


def test_daily_chart_plots_raw_values_and_keeps_average_clear_of_labels():
    values = (1_264_953_949, 469_804_669, 369_613_375, 320_263_174, 104_249_770, 97_457_644, 435_539_842)
    text, svg = _render(_week(*values))
    assert "12/26 – 01/01" in text
    assert "12.65亿" in text and "0.97亿" in text and "4.36亿" in text
    bars = svg.findall("{*}rect[@width='50']")
    heights = [float(bar.get("height")) for bar in bars]
    assert heights == pytest.approx([176 * value / 1_300_000_000 for value in values])
    average = svg.find(".//{*}line[@stroke-dasharray]/..")
    assert average.find("{*}text").text == "7日均值 4.37亿"
    y = float(average.get("transform").removeprefix("translate(0 ").removesuffix(")"))
    assert y == pytest.approx(204 - sum(heights) / 7)
    badge = average.find("{*}rect")
    left = float(badge.get("x"))
    right = left + float(badge.get("width"))
    for label in svg.findall(".//{*}text[@class='chart-value']"):
        if left - 40 < float(label.get("x")) < right + 40:
            assert float(label.get("y")) - 15 > y + 11.5


@pytest.mark.parametrize("flags, expected", [
    ({"partial": True}, "部分缺报"),
    ({"pending": True}, "未结算"),
    ({"partial": True, "pending": True}, "缺报·未结算"),
])
def test_incomplete_history_keeps_subtotal_but_never_draws_average(flags, expected):
    days = _week(0, 3, 6, 9, 0, 6, 1)
    days[3].update(flags)
    text, svg = _render(days)
    assert expected in text and "均值" not in text
    assert svg.find(".//{*}line[@stroke-dasharray]") is None
    assert [v.text for v in svg.findall(".//{*}text[@class='chart-value']")] == ["0", "3", "6", "9", "0", "6", "1"]


@pytest.mark.parametrize("known, missing", [(None, 7), (0, 6)])
def test_missing_days_have_no_bar_and_are_not_zero_usage(known, missing):
    text, svg = _render(_week(None, None, known, None, None, None, None))
    assert text.count("无数据") == missing and "均值" not in text
    assert "部分缺报" not in text
    assert svg.find("{*}rect[@width='50']") is None
    labels = [v.text for v in svg.findall(".//{*}text[@class='chart-value']")]
    assert labels.count("0") == 7 - missing


@pytest.mark.parametrize("value", [0, 1, 16 * (2**53 - 1)])
def test_flat_or_nearly_flat_weeks_move_average_into_legend(value):
    days = _week(value, value, value, value, value, value, max(0, value - 1))
    text, svg = _render(days)
    assert "7 日均值 " in text
    assert svg.find(".//{*}line[@stroke-dasharray]") is not None
    assert svg.find(".//{*}line[@stroke-dasharray]/../{*}rect") is None
    labels = [v.text for v in svg.findall(".//{*}text[@class='chart-value']")]
    if value == 0:
        assert "7 日均值 0" in text and labels == ["0"] * 7
    elif value == 1:
        assert "7 日均值 0.86" in text and labels[-1] == "0"
    else:
        assert "7 日均值 14.41亿亿" in text and labels == ["14.41亿亿"] * 7
