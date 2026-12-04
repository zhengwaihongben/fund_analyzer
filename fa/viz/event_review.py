# -*- coding: utf-8 -*-
"""大事回顧 HTML：淨值顯著波動事件與原因。

純渲染模組：只吃分析端產出的 ``report``，不連網、不讀資料庫。視覺語言沿用
:mod:`fa.viz.news`（淺色底、白色卡片、細邊框、12px 上下的字級），但不 import
它的私有函式；只有淨值走勢圖依賴 Plotly CDN。

所有注入的文字都先經 :func:`html.escape`，只有驗證過的 ``http(s)`` 網址才會
變成連結；嵌進 ``<script>`` 的資料另外把 ``<``、``>``、``&`` 轉成 JSON 的
unicode 逃脫序列，避免事件標籤提早關閉 script。
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

__all__ = ["render_event_review_html", "write_event_review"]

PLOTLY_CDN = "https://cdn.plot.ly/plotly-2.35.2.min.js"

_HTTP_PREFIXES = ("http://", "https://")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_CODE_RE = re.compile(r"`([^`]+)`")
_MINUS = "\u2212"

_STATUS_LABELS = {
    "ok": ("已完成", "status"),
    "no_nav": ("無淨值資料", "status warn"),
}

_ATTRIBUTION_LABELS = {
    "attributed": ("已歸因", "tag tag-ok"),
    "no_evidence": ("未找到報導", "tag tag-muted"),
    "historical": ("僅數字", "tag tag-hist"),
}

_NO_EVIDENCE_TEXT = "新聞視窗內未找到明確報導"
_HISTORICAL_NOTE = "僅列出數字（AI 歸因只做最近 12 個月）"
_EMPTY_EVENTS_TEXT = "此區間內沒有超過門檻的波動事件"


# ---------------------------------------------------------------------------
# 文字工具
# ---------------------------------------------------------------------------
def _esc(value: Any) -> str:
    """逐字轉義；空值就是空字串，不補破折號。"""
    return html.escape("" if value is None else str(value), quote=True)


def _attr(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _text(value: Any, default: str = "—") -> str:
    text = str(value or "").strip()
    return _esc(text if text else default)


def _is_clean_url(url: str) -> bool:
    """只允許乾淨的絕對 http(s) 網址，避免把壞連結放進 href。"""
    if not url.startswith(_HTTP_PREFIXES):
        return False
    if not url.isascii() or any(ch.isspace() for ch in url):
        return False
    if "(" in url or ")" in url or '"' in url or "'" in url:
        return False
    host = url.split("://", 1)[1].split("/", 1)[0]
    return bool(host)


def _safe_url(value: Any) -> str:
    url = str(value or "").strip().rstrip(")。，,;；")
    return url if _is_clean_url(url) else ""


def _link(label_html: str, url: Any, *, css: str = "") -> str:
    href = _safe_url(url)
    if not href:
        return label_html
    class_attr = f' class="{_attr(css)}"' if css else ""
    return (f'<a href="{_attr(href)}"{class_attr} target="_blank" '
            f'rel="noopener noreferrer">{label_html}</a>')


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN / inf
        return None
    return number


def _signed_pct(value: Any) -> str:
    """帶正負號的百分比；負號用 U+2212，和事件 label 的寫法一致。"""
    number = _num(value)
    if number is None:
        return "—"
    sign = _MINUS if number < 0 else "+"
    return f"{sign}{abs(number):.2f}%"


def _int_text(value: Any, default: str = "—") -> str:
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return default


def _data_num(value: Any) -> str:
    """``data-*`` 用的純數值：ASCII 負號、不帶百分號，讓 JS 直接 parseFloat。"""
    number = _num(value)
    return f"{number:.4f}" if number is not None else ""


def _direction_of(event: dict) -> int:
    cum = _num(event.get("cum_return"))
    if cum is not None and cum != 0:
        return -1 if cum < 0 else 1
    try:
        return -1 if int(event.get("direction")) < 0 else 1
    except (TypeError, ValueError):
        return -1


def _color_class(event: dict) -> str:
    return "down" if _direction_of(event) < 0 else "up"


def _severity(event: dict) -> float:
    return _num(event.get("severity")) or 0.0


def _event_span(event: dict) -> str:
    start = str(event.get("start") or "").strip()
    end = str(event.get("end") or "").strip()
    if start and end:
        return f"{start} ~ {end}" if start != end else start
    return start or end or "—"


def _threshold_text(detection: dict) -> str:
    z = _num(detection.get("z_threshold"))
    window = _num(detection.get("vol_window"))
    z_text = f"{z:g}" if z is not None else "—"
    if window is None:
        return f"|z| ≥ {z_text}σ"
    return f"|z| ≥ {z_text}σ（{window:g} 日）"


def _json_for_script(value: Any) -> str:
    """JSON 塞進 ``<script>``：轉義 ``<``、``>``、``&`` 與行分隔符。"""
    text = json.dumps(value, ensure_ascii=False)
    return (text.replace("<", "\\u003c")
                .replace(">", "\\u003e")
                .replace("&", "\\u0026")
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029"))


# ---------------------------------------------------------------------------
# Markdown（只支援 ``[文字](網址)``、``**粗體**``、`` `code` ``）
# ---------------------------------------------------------------------------
def _render_inline(text: Any) -> str:
    raw = "" if text is None else str(text)
    placeholders: list[str] = []

    def stash(match: re.Match) -> str:
        placeholders.append(match.group(0))
        return f"\x00{len(placeholders) - 1}\x00"

    masked = _LINK_RE.sub(stash, raw)
    escaped = html.escape(masked, quote=True)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _CODE_RE.sub(r"<code>\1</code>", escaped)

    def restore(match: re.Match) -> str:
        original = placeholders[int(match.group(1))]
        link_match = _LINK_RE.match(original)
        if not link_match:
            return _esc(original)
        label, url = link_match.group(1), link_match.group(2)
        href = _safe_url(url)
        if not href:
            # 不是乾淨的 http(s) 就整段退回純文字，不留下可點的半成品。
            return _esc(original)
        return _link(_esc(label), href)

    return re.sub(r"\x00(\d+)\x00", restore, escaped)


def _bullet_items(event: dict) -> list[str]:
    raw = event.get("bullets")
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item) for item in raw if str(item or "").strip()]


# ---------------------------------------------------------------------------
# 區塊
# ---------------------------------------------------------------------------
def _render_header(report: dict) -> str:
    status = str(report.get("status") or "") or "ok"
    label, css = _STATUS_LABELS.get(status, (status or "未知", "status"))
    return f"""
    <header class="header card">
      <div class="title-row">
        <div>
          <h1>大事回顧</h1>
          <p class="subtitle">淨值顯著波動事件與原因</p>
        </div>
        <span class="{_attr(css)}">{_esc(label)}</span>
      </div>
    </header>"""


def _render_meta(report: dict) -> str:
    detection = report.get("detection")
    if not isinstance(detection, dict):
        detection = {}
    events = [event for event in (report.get("events") or [])
              if isinstance(event, dict)]
    start = report.get("window_start")
    end = report.get("window_end")
    window_text = (f"{start or '—'} ~ {end or '—'}"
                   if (start or end) else "—")
    return f"""
    <div class="meta">
      <div class="meta-item"><span class="label">基金</span>
        <span class="value">{_text(report.get('fund_code'))}</span></div>
      <div class="meta-item"><span class="label">追蹤區間</span>
        <span class="value">{_esc(window_text)}</span></div>
      <div class="meta-item"><span class="label">事件數</span>
        <span class="value">{len(events)}</span></div>
      <div class="meta-item"><span class="label">判定門檻</span>
        <span class="value">{_esc(_threshold_text(detection))}</span></div>
    </div>"""


def _series_points(report: dict) -> list[tuple[str, float]]:
    points: list[tuple[str, float]] = []
    for item in report.get("series") or ():
        if not isinstance(item, dict):
            continue
        date = str(item.get("date") or "").strip()
        nav = _num(item.get("nav"))
        if date and nav is not None:
            points.append((date, nav))
    return points


def _render_chart(report: dict) -> str:
    points = _series_points(report)
    events = [event for event in (report.get("events") or [])
              if isinstance(event, dict)]
    if not points:
        return ""
    dates = [date for date, _nav in points]
    navs = [nav for _date, nav in points]
    score_by_date = {date: nav for date, nav in points}

    shapes: list[dict] = []
    markers: list[dict] = []
    for event in events:
        start = str(event.get("start") or "").strip()
        end = str(event.get("end") or "").strip() or start
        if not start or not end:
            continue
        down = _direction_of(event) < 0
        fill = "rgba(192, 57, 43, 0.10)" if down else "rgba(30, 132, 73, 0.10)"
        shapes.append({
            "type": "rect", "xref": "x", "yref": "paper",
            "x0": start, "x1": end, "y0": 0, "y1": 1,
            "fillcolor": fill, "line": {"width": 0},
            "layer": "below",
        })
        # Plotly 的 shape 不能 hover；在區間中點放一顆幾乎透明的小點，
        # 讓 hovermode="x unified" 能把事件 label 帶出來。
        mid_index = len(dates) // 2
        for index, date in enumerate(dates):
            if start <= date <= end:
                mid_index = index
                break
        else:
            for index, date in enumerate(dates):
                if date >= end:
                    mid_index = index
                    break
        markers.append({
            "x": dates[mid_index],
            "y": score_by_date[dates[mid_index]],
            "label": str(event.get("label") or _event_span(event)),
            "down": down,
        })

    traces: list[dict] = [{
        "type": "scatter",
        "mode": "lines",
        "name": "單位淨值",
        "x": dates,
        "y": navs,
        "line": {"color": "#2f6f8f", "width": 1.6},
        "hovertemplate": "%{y:.4f}<extra></extra>",
    }]
    for marker in markers:
        traces.append({
            "type": "scatter",
            "mode": "markers",
            "x": [marker["x"]],
            "y": [marker["y"]],
            "marker": {
                "size": 11,
                "color": ("rgba(192, 57, 43, 0.02)" if marker["down"]
                          else "rgba(30, 132, 73, 0.02)"),
                "line": {"width": 0},
            },
            "name": marker["label"],
            "hovertext": [marker["label"]],
            "hovertemplate": "%{hovertext}<extra></extra>",
            "showlegend": False,
        })

    layout = {
        # 範圍滑桿會吃掉下緣約 30px，高度補回來，走勢區不被壓扁；
        # 上緣留給 hover 才出現的工具列，不壓到事件色帶。
        "height": 400,
        "margin": {"l": 56, "r": 20, "t": 32, "b": 48},
        "hovermode": "x unified",
        "template": "plotly_white",
        "showlegend": False,
        # 預設拖曳就是平移：符合「拖時間軸」的直覺；要框選縮放時按工具列
        # 的放大鏡鈕切回 zoom（切換後同一顆鈕可再切回平移）。
        "dragmode": "pan",
        "modebar": {
            "bgcolor": "rgba(255, 255, 255, 0.92)",
            "color": "#5b6b78",
            "activecolor": "#2f6f8f",
            "bordercolor": "#e3e8ee",
            "borderwidth": 1,
        },
        "xaxis": {
            "type": "date",
            "rangeslider": {
                "visible": True,
                "thickness": 0.08,
                "bgcolor": "#f7f9fb",
                "bordercolor": "#e3e8ee",
                "borderwidth": 1,
            },
            "showgrid": False,
            "linecolor": "#e3e8ee",
            "tickfont": {"size": 11},
            # 初始 26 個月給 13 格（約兩個月一格），比原本半年一格密；
            # 縮小時間窗後 Plotly 會自動換成週／日的刻度。
            "nticks": 13,
            # 一律用數字格式，避免繁中頁面冒出 Nov 2025 這種英文月份。
            "tickformatstops": [
                {"dtickrange": [None, 604800000], "value": "%Y-%m-%d"},
                {"dtickrange": [604800000, "M1"], "value": "%Y-%m-%d"},
                {"dtickrange": ["M1", "M12"], "value": "%Y-%m"},
                {"dtickrange": ["M12", None], "value": "%Y"},
            ],
            "hoverformat": "%Y-%m-%d",
        },
        "yaxis": {
            "title": {"text": "單位淨值", "font": {"size": 12}},
            "tickfont": {"size": 11},
            "gridcolor": "#eef1f4",
            "zeroline": False,
        },
        "shapes": shapes,
    }
    config = {
        "responsive": True,
        "displayModeBar": "hover",
        "displaylogo": False,
        "doubleClick": "reset",
        # 只留真的會用的：框選縮放／平移、放大縮小、自動縮放、還原、存圖。
        "modeBarButtons": [
            ["zoom2d", "pan2d"],
            ["zoomIn2d", "zoomOut2d", "autoScale2d", "resetScale2d"],
            ["toImage"],
        ],
    }
    data_json = _json_for_script(traces)
    layout_json = _json_for_script(layout)
    config_json = _json_for_script(config)
    return f"""
    <section class="card chart-card">
      <div class="section-head">
        <h2>淨值走勢</h2>
        <span class="legend">
          <span class="legend-item"><i class="swatch down"></i>下跌事件</span>
          <span class="legend-item"><i class="swatch up"></i>上漲事件</span>
        </span>
      </div>
      <div id="nav-chart" class="chart" role="img"
           aria-label="基金淨值走勢與事件區間"></div>
      <noscript><p class="empty">此圖需要 JavaScript 才能顯示。</p></noscript>
      <p class="note">色帶標示事件區間；滑過色帶上的點可看事件說明。拖動下方時間軸可縮放時間窗、拖曳圖面可平移；雙擊圖面或按工具列的還原鈕回到全區間。</p>
    </section>
    <script src="{PLOTLY_CDN}"></script>
    <script>
    (function () {{
      var node = document.getElementById("nav-chart");
      if (!node || typeof Plotly === "undefined") {{ return; }}
      var data = {data_json};
      var layout = {layout_json};
      Plotly.newPlot(node, data, layout, {config_json});
    }})();
    </script>"""


def _render_event(event: dict, index: int) -> str:
    direction_class = _color_class(event)
    attribution = str(event.get("attribution_status") or "")
    tag_label, tag_css = _ATTRIBUTION_LABELS.get(
        attribution, (attribution or "未標示", "tag tag-muted"))
    summary = str(event.get("summary") or "").strip()
    if attribution == "no_evidence":
        # 沒有報導時先講清楚，模型若仍留了一句摘要就接在後面。
        summary_html = f'<p class="event-summary muted">{_NO_EVIDENCE_TEXT}</p>'
        if summary:
            summary_html += (f'<p class="event-summary">'
                             f'{_render_inline(summary)}</p>')
    elif summary:
        summary_html = f'<p class="event-summary">{_render_inline(summary)}</p>'
    else:
        summary_html = ""

    bullets = _bullet_items(event)
    bullets_html = ""
    if bullets:
        items = "".join(f"<li>{_render_inline(item)}</li>" for item in bullets)
        bullets_html = f'<ul class="bullets">{items}</ul>'

    citations_html = _render_citations(event.get("citations"))
    queries_html = _render_queries(event.get("queries"))

    notes: list[str] = []
    if attribution == "historical":
        notes.append(f'<p class="note hist-note">{_HISTORICAL_NOTE}</p>')
    notes_html = "".join(notes)

    collapsed_summary = summary or (
        _NO_EVIDENCE_TEXT if attribution == "no_evidence" else "—")
    return f"""
      <details class="event" data-start="{_attr(event.get('start'))}"
               data-end="{_attr(event.get('end'))}"
               data-cum="{_data_num(event.get('cum_return'))}"
               data-days="{_int_text(event.get('days'), '')}"
               data-severity="{_data_num(event.get('severity'))}">
        <summary class="event-row">
          <span class="col-idx">{index}</span>
          <span class="col-range">{_esc(_event_span(event))}</span>
          <span class="col-return {direction_class}">{_signed_pct(event.get('cum_return'))}</span>
          <span class="col-single">最大單日 {_signed_pct(event.get('max_single'))}</span>
          <span class="col-days">{_int_text(event.get('days'))} 日</span>
          <span class="col-status"><span class="{_attr(tag_css)}">{_esc(tag_label)}</span></span>
          <span class="col-summary">{_render_inline(collapsed_summary)}</span>
        </summary>
        <div class="event-body">
          {summary_html}
          {bullets_html}
          <div class="event-cols">
            {citations_html}
            {queries_html}
          </div>
          {notes_html}
        </div>
      </details>"""


def _render_citations(citations: Any) -> str:
    if not isinstance(citations, (list, tuple)):
        return ""
    rows: list[str] = []
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        title = _text(citation.get("title"), "未命名來源")
        title_html = _link(title, citation.get("url"))
        meta_parts = [_text(citation.get("site_name"), ""),
                      _text(citation.get("date"), "")]
        meta = " · ".join(part for part in meta_parts if part and part != "—")
        meta_html = f'<span class="cite-meta">{meta}</span>' if meta else ""
        rows.append(f"<li>{title_html}{meta_html}</li>")
    if not rows:
        return ""
    return f"""
        <div class="cite-block">
          <h4>當時的報導</h4>
          <ul class="cite-list">{''.join(rows)}</ul>
        </div>"""


def _render_queries(queries: Any) -> str:
    if not isinstance(queries, (list, tuple)):
        return ""
    names = [str(query).strip() for query in queries if str(query or "").strip()]
    if not names:
        return ""
    items = "".join(f"<li><code>{_esc(name)}</code></li>" for name in names)
    return f"""
        <div class="query-block">
          <h4>送出的查詢</h4>
          <ul class="query-list">{items}</ul>
        </div>"""


_SORT_HINT = ("預設依嚴重度排序；點欄頭第一次由小到大（時間由舊到新、"
              "漲跌由跌到漲、天數由短到長），再點一次反向；點列展開歸因。")


def _head_cell(css: str, label: str, *, key: str = "", title: str = "",
               aria_label: str = "", aria_sort: str = "none",
               mark: str = "") -> str:
    """表頭儲存格；帶 ``key`` 的欄頭是可按鈕，其餘是純文字。"""
    if not key:
        return (f'<span class="{_attr(css)} head-cell" role="columnheader">'
                f'{_esc(label)}</span>')
    label_attr = f' aria-label="{_attr(aria_label)}"' if aria_label else ""
    return (
        f'<span class="{_attr(css)} head-cell" role="columnheader" '
        f'aria-sort="{_attr(aria_sort)}">'
        f'<button type="button" class="sort-btn" data-sort-key="{_attr(key)}" '
        f'title="{_attr(title)}"{label_attr}>'
        f'{_esc(label)}'
        f'<span class="sort-mark" aria-hidden="true">{_esc(mark)}</span>'
        f'</button></span>')


# 純前端排序：只搬動既有的 <details> 節點，不重建 DOM，展開狀態因此保留。
_SORT_JS = """
    <script>
    (function () {
      var card = document.querySelector(".events-card");
      if (!card) { return; }
      var list = card.querySelector(".event-list");
      var head = card.querySelector(".event-head");
      if (!list || !head) { return; }
      var rows = Array.prototype.slice.call(
          list.querySelectorAll("details.event"));
      var buttons = Array.prototype.slice.call(
          head.querySelectorAll(".sort-btn"));
      if (!rows.length || !buttons.length) { return; }

      // 預設沿用伺服器端的嚴重度由大到小。
      var state = { key: "severity", dir: -1 };

      function attr(row, key) {
        var value = row.getAttribute("data-" + key);
        return value === null ? "" : value;
      }

      function number(row, key) {
        var raw = attr(row, key);
        if (!raw) { return null; }
        var value = parseFloat(raw);
        return isNaN(value) ? null : value;
      }

      function compare(a, b, key) {
        if (key === "start") {
          var left = attr(a, key);
          var right = attr(b, key);
          if (left === right) { return 0; }
          return left < right ? -1 : 1;
        }
        var x = number(a, key);
        var y = number(b, key);
        if (x === null && y === null) { return 0; }
        if (x === null) { return 1; }
        if (y === null) { return -1; }
        return x - y;
      }

      function renumber(ordered) {
        ordered.forEach(function (row, index) {
          var cell = row.querySelector(".col-idx");
          if (cell) { cell.textContent = String(index + 1); }
        });
      }

      function paint() {
        buttons.forEach(function (button) {
          var active = button.getAttribute("data-sort-key") === state.key;
          var cell = button.parentNode;
          var mark = button.querySelector(".sort-mark");
          if (active) {
            button.classList.add("is-active");
          } else {
            button.classList.remove("is-active");
          }
          cell.setAttribute("aria-sort", !active ? "none" :
              (state.dir === 1 ? "ascending" : "descending"));
          if (mark) {
            mark.textContent = !active ? "" : (state.dir === 1 ? "\\u25B2" : "\\u25BC");
          }
        });
      }

      function sortBy(key) {
        if (key === state.key) {
          state.dir = -state.dir;
        } else {
          state.key = key;
          // 新欄位第一次點：嚴重度沿用由大到小，其餘由小到大。
          state.dir = key === "severity" ? -1 : 1;
        }
        rows.sort(function (a, b) {
          var diff = compare(a, b, state.key) * state.dir;
          if (diff !== 0) { return diff; }
          var tie = compare(a, b, "start");
          return tie !== 0 ? tie : compare(b, a, "severity");
        });
        var fragment = document.createDocumentFragment();
        rows.forEach(function (row) { fragment.appendChild(row); });
        list.appendChild(fragment);
        renumber(rows);
        paint();
      }

      buttons.forEach(function (button) {
        button.addEventListener("click", function () {
          sortBy(button.getAttribute("data-sort-key"));
        });
      });

      paint();
    })();
    </script>"""


def _render_events(report: dict) -> str:
    raw = report.get("events")
    events = [event for event in (raw or []) if isinstance(event, dict)]
    events.sort(key=_severity, reverse=True)
    if not events:
        return f"""
    <section class="card events-card">
      <h2>事件列表</h2>
      <p class="empty">{_EMPTY_EVENTS_TEXT}</p>
    </section>"""
    rows = "\n".join(_render_event(event, index)
                     for index, event in enumerate(events, start=1))
    head = "".join((
        _head_cell("col-idx", "#", key="severity", title="依嚴重度排序",
                   aria_label="依嚴重度排序", aria_sort="descending", mark="\u25BC"),
        _head_cell("col-range", "事件區間", key="start", title="依事件起始日排序"),
        _head_cell("col-return", "期間漲跌", key="cum", title="依期間漲跌排序"),
        _head_cell("col-single", "最大單日"),
        _head_cell("col-days", "持續", key="days", title="依持續天數排序"),
        _head_cell("col-status", "狀態"),
        _head_cell("col-summary", "歸因摘要"),
    ))
    return f"""
    <section class="card events-card">
      <div class="section-head">
        <h2>事件列表</h2>
        <span class="hint">{_SORT_HINT}</span>
      </div>
      <div class="event-head" role="row">{head}</div>
      <div class="event-list">
      {rows}
      </div>
      {_SORT_JS}
    </section>"""


def _render_banner(report: dict) -> str:
    warnings = [str(item).strip() for item in (report.get("warnings") or [])
                if str(item or "").strip()]
    if not warnings:
        return ""
    items = "".join(f"<li>{_esc(item)}</li>" for item in warnings)
    return f"""
    <div class="banner">
      <strong>注意</strong>
      <ul>{items}</ul>
    </div>"""


def _render_cost(report: dict) -> str:
    cost = report.get("cost")
    if not isinstance(cost, dict):
        return ""
    searches = _int_text(cost.get("searches"), "0")
    chats = _int_text(cost.get("chats"), "0")
    elapsed = _num(cost.get("elapsed"))
    elapsed_text = f"{elapsed:.1f}".rstrip("0").rstrip(".") if elapsed is not None else "—"
    return (f'<p class="cost">本次：搜尋 {searches} 次、摘要 {chats} 次、'
            f'耗時 {elapsed_text} 秒</p>')


# ---------------------------------------------------------------------------
# 樣式
# ---------------------------------------------------------------------------
_CSS = """
    :root {
      --accent: #2f6f8f;
      --ink: #1f2933;
      --muted: #66727f;
      --line: #e3e8ee;
      --warn: #a33a2b;
      --warn-bg: #fff4e5;
      /* 漲跌色：報告內唯一的紅綠語意，只用在這兩處 */
      --up: #1e8449;
      --down: #c0392b;
    }
    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
                   Helvetica, Arial, "Noto Sans TC", sans-serif;
      background-color: #f0f2f5;
      color: var(--ink);
      margin: 0;
      padding: 24px 16px 40px;
      line-height: 1.6;
    }
    .container { max-width: 1080px; margin: 0 auto; }
    .card {
      background: #fff;
      border-radius: 10px;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.08);
      padding: 20px 24px;
      margin-bottom: 18px;
    }
    .header { border-left: 5px solid var(--accent); }
    .title-row {
      display: flex; align-items: flex-start; justify-content: space-between;
      gap: 12px; flex-wrap: wrap;
    }
    h1 { font-size: 22px; margin: 0; letter-spacing: 0.2px; }
    .subtitle { font-size: 13px; color: var(--muted); margin: 2px 0 0; }
    h2 { font-size: 18px; margin: 0 0 8px; }
    h4 { font-size: 13px; margin: 0 0 6px; color: var(--muted); }
    .status {
      font-size: 12px; font-weight: 600; color: var(--accent);
      background: #eaf2f7; border-radius: 999px; padding: 4px 12px;
      white-space: nowrap;
    }
    .status.warn { color: var(--warn); background: var(--warn-bg); }
    .meta {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 10px 20px; margin: 0 0 18px;
      background: #fff; border-radius: 10px; padding: 16px 24px;
      box-shadow: 0 4px 12px rgba(0, 0, 0, 0.08);
    }
    .meta-item { display: flex; flex-direction: column; gap: 2px; }
    .label { font-size: 12px; color: var(--muted); }
    .value { font-size: 14px; font-weight: 600; }
    .banner {
      background: var(--warn-bg); border: 1px solid #f0c9a8;
      border-radius: 10px; padding: 14px 20px; margin-bottom: 18px;
      color: #6b3a1f;
    }
    .banner ul { margin: 6px 0 0; padding-left: 20px; }
    .section-head {
      display: flex; align-items: baseline; justify-content: space-between;
      gap: 8px 16px; flex-wrap: wrap; border-bottom: 1px solid var(--line);
      padding-bottom: 8px; margin-bottom: 10px;
    }
    .section-head h2 { margin: 0; }
    .hint { font-size: 12px; color: var(--muted); }
    .legend { display: flex; gap: 14px; font-size: 12px; color: var(--muted); }
    .legend-item { display: inline-flex; align-items: center; gap: 5px; }
    .swatch {
      width: 10px; height: 10px; border-radius: 2px; display: inline-block;
    }
    .swatch.down { background: rgba(192, 57, 43, 0.18); }
    .swatch.up { background: rgba(30, 132, 73, 0.18); }
    .chart { width: 100%; min-height: 360px; }
    .note { color: var(--muted); font-size: 12px; margin: 8px 0 0; }
    .cost {
      color: var(--muted); font-size: 12px; text-align: center;
      margin: 0 0 18px;
    }
    .empty { color: var(--muted); font-size: 13px; margin: 6px 0; }
    /* 事件表：details 當一列，summary 用 grid 對齊表頭 */
    .event-head, .event-row {
      display: grid;
      grid-template-columns: 34px minmax(170px, 1.4fr) 92px 128px
                             62px 92px minmax(150px, 2fr);
      gap: 10px; align-items: center;
    }
    .event-head {
      font-size: 12px; color: var(--muted); padding: 0 6px 8px;
      border-bottom: 1px solid var(--line);
    }
    /* 可排序欄頭：按鈕外觀沿用表頭字級，hover 才給底色，避免搶走列的眼睛 */
    .head-cell { display: flex; align-items: center; min-width: 0; }
    .head-cell .sort-btn {
      font: inherit; color: inherit; letter-spacing: inherit;
      background: none; border: 0; margin: 0 -4px; padding: 2px 4px;
      display: inline-flex; align-items: center; gap: 3px;
      border-radius: 4px; cursor: pointer; white-space: nowrap;
      transition: background-color 120ms ease, color 120ms ease;
    }
    .head-cell .sort-btn:hover { color: var(--accent); background: #eef4f8; }
    .head-cell .sort-btn:focus-visible {
      outline: 2px solid var(--accent); outline-offset: 1px;
    }
    .head-cell[aria-sort="ascending"] .sort-btn,
    .head-cell[aria-sort="descending"] .sort-btn {
      color: var(--ink); font-weight: 700;
    }
    .sort-mark {
      font-size: 9px; line-height: 1; color: var(--accent); opacity: 0.8;
    }
    .sort-btn:not(.is-active) .sort-mark { color: var(--muted); opacity: 0.5; }
    .sort-btn:not(.is-active) .sort-mark::before { content: "⇅"; }
    .sort-btn:hover .sort-mark,
    .sort-btn:focus-visible .sort-mark { opacity: 1; }
    details.event { border-bottom: 1px solid var(--line); }
    details.event:last-of-type { border-bottom: none; }
    details.event > summary.event-row {
      cursor: pointer; list-style: none; padding: 10px 6px;
      font-size: 13px; border-radius: 6px;
    }
    details.event > summary.event-row::-webkit-details-marker { display: none; }
    details.event > summary.event-row:hover { background: #f7f9fb; }
    details.event > summary.event-row:focus-visible {
      outline: 2px solid var(--accent); outline-offset: -2px;
    }
    .col-idx { color: var(--muted); font-variant-numeric: tabular-nums; }
    .col-range { font-weight: 600; font-variant-numeric: tabular-nums; }
    .col-return, .col-single, .col-days {
      font-variant-numeric: tabular-nums; white-space: nowrap;
    }
    .col-single, .col-days { color: #44505c; }
    .col-summary {
      color: #44505c; overflow: hidden; text-overflow: ellipsis;
      white-space: nowrap;
    }
    .down { color: var(--down); }
    .up { color: var(--up); }
    .tag {
      font-size: 11px; font-weight: 700; border-radius: 999px;
      padding: 2px 9px; white-space: nowrap;
    }
    .tag-ok { color: #1e6b46; background: #e8f5ee; }
    .tag-muted { color: var(--muted); background: #f0f2f5; }
    .tag-hist { color: #7a5a1e; background: #fbf3e2; }
    .event-body {
      padding: 4px 6px 16px 40px; font-size: 13px; color: #3b4753;
    }
    .event-summary { margin: 0 0 8px; }
    .event-summary.muted { color: var(--muted); font-size: 12px; }
    .bullets { margin: 0 0 10px; padding-left: 20px; }
    .bullets li { margin: 3px 0; }
    .bullets a, .cite-list a { color: #1b4f6b; }
    .event-cols {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
      gap: 8px 24px;
    }
    .cite-list, .query-list { margin: 0; padding-left: 18px; }
    .cite-list li { margin-bottom: 4px; }
    .cite-meta { color: var(--muted); margin-left: 6px; font-size: 12px; }
    .query-list { list-style: none; padding-left: 0; }
    code {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px; background: #f7f9fb; border: 1px solid var(--line);
      border-radius: 4px; padding: 1px 6px;
      word-break: break-word; overflow-wrap: anywhere;
    }
    .hist-note { color: #7a5a1e; }
    footer {
      max-width: 1080px; margin: 24px auto 0; color: var(--muted);
      font-size: 12px; text-align: center;
    }
    @media (max-width: 760px) {
      .event-head, .event-row {
        grid-template-columns: 28px minmax(120px, 1.6fr) 84px 62px;
      }
      .col-single, .col-status, .col-summary { display: none; }
      .event-body { padding-left: 6px; }
    }
"""


# ---------------------------------------------------------------------------
# 頁面
# ---------------------------------------------------------------------------
def render_event_review_html(report: dict) -> str:
    """把 ``report`` 渲染成單檔 HTML 字串（純函式，不寫檔）。"""
    report = report if isinstance(report, dict) else {}
    fund_code = str(report.get("fund_code") or "").strip()
    title = f"{_esc(fund_code)} · 大事回顧" if fund_code else "大事回顧"
    cost = _render_cost(report)
    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{_CSS}</style>
</head>
<body>
  <div class="container">
    {_render_header(report)}
    {_render_meta(report)}
    {_render_banner(report)}
    {_render_chart(report)}
    {_render_events(report)}
    {cost}
  </div>
  <footer>
    事件由淨值波動自動判定，歸因只根據標示的新聞視窗；不構成投資建議。
  </footer>
</body>
</html>
"""


def write_event_review(path: Path, report: dict) -> Path:
    """把報告寫成 UTF-8 HTML，回傳實際寫入的路徑。"""
    out_path = Path(path)
    if out_path.parent and not out_path.parent.exists():
        out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_event_review_html(report), encoding="utf-8")
    return out_path
