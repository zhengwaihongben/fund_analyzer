# -*- coding: utf-8 -*-
"""板塊新聞 HTML 報告（自帶 CSS，不依賴任何 CDN）。

輸出與 :mod:`fa.viz.master` 相同的視覺語言：淺灰底、白色卡片、圓角與陰影。
所有注入的文字都先經 :func:`html.escape`，新聞標題、網站名稱、AI 摘要與引用
都不會被當成 HTML 執行；只有 ``http(s)`` 網址會變成連結。
"""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

__all__ = ["generate_news_report_html"]

LOW_COVERAGE_THRESHOLD = 0.5

_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_DUP_LINK_RE = re.compile(r"(\[[^\]]+\]\([^)]*\))([ \t,;、，]*)\1")
_BARE_URL_RE = re.compile(
    r"(?:https?://)?[A-Za-z0-9_.~%\-]+"
    r"(?:/[A-Za-z0-9_.~%\-]*)*"
    r"\.(?:aspx|ashx|php|html?|shtml)"
    r"\?[^\s)）]*\)?")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_CODE_RE = re.compile(r"`([^`]+)`")
_ANCHOR_RE = re.compile(r"#\d+$")
_TITLE_SUFFIX_RE = re.compile(r"\s*[|｜]\s*[^|｜]{1,40}$")
_HTTP_PREFIXES = ("http://", "https://")

_STATUS_LABELS = {
    "ok": "已完成",
    "unavailable": "無法取得新聞（API 不可用）",
    "no_sectors": "沒有可用的產業分類",
}


def generate_news_report_html(fund_code: str, save_dir: Path,
                              report: dict) -> Path:
    """把 ``report`` 寫成自帶樣式的 HTML，回傳檔案路徑。"""
    out_dir = Path(save_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{fund_code}_news_report.html"
    out_path.write_text(_render_page(fund_code, report), encoding="utf-8")
    return out_path


# ---------------------------------------------------------------------------
# 文字工具
# ---------------------------------------------------------------------------
def _text(value: Any, default: str = "—") -> str:
    text = str(value or "").strip()
    return html.escape(text if text else default, quote=True)


def _attr(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _is_clean_url(url: str) -> bool:
    """只允許乾淨的絕對 http(s) 網址，避免把模型寫壞的連結放進 href。"""
    if not url.startswith(_HTTP_PREFIXES):
        return False
    if not url.isascii() or any(ch.isspace() for ch in url):
        return False
    # 未編碼的括號幾乎都是壞連結（例如 AASTOCKS 的 session token 網址），
    # 寧可退成純文字，也不要輸出一個點不開的 href。
    if "(" in url or ")" in url:
        return False
    host = url.split("://", 1)[1].split("/", 1)[0]
    return bool(host)


def _safe_url(value: Any) -> str:
    """清理並驗證網址；不合格時回傳空字串（呼叫端會退成純文字）。"""
    url = str(value or "").strip().rstrip(")。，,;；")
    for _ in range(3):
        changed = False
        if url.endswith(")"):
            url = url[:-1].rstrip()
            changed = True
        stripped = _ANCHOR_RE.sub("", url)
        if stripped != url:
            url = stripped.rstrip()
            changed = True
        if not changed:
            break
    if _is_clean_url(url):
        return url
    if "(" in url or ")" in url:
        return ""
    if "/" in url:
        prefix = url.rsplit("/", 1)[0]
        if not prefix.endswith("/") and _is_clean_url(prefix):
            return prefix
    return ""


def _display_date(report: dict) -> str:
    """頁首/頁尾日期：優先持倉日期，退回報告日，兩者都沒有才顯示破折號。"""
    for key in ("holdings_date", "as_of"):
        value = str(report.get(key) or "").strip()
        if value:
            return value
    return "—"


def _coverage_text(value: Any) -> str:
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        return "—"
    if ratio != ratio:  # NaN
        return "—"
    return f"{max(min(ratio, 1.0), 0.0) * 100:.1f}%"


def _weight_text(value: Any) -> str:
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return "—"
    if weight != weight:
        return "—"
    return f"{weight * 100:.2f}%"


def _link(label_html: str, url: str, *, css: str = "") -> str:
    href = _safe_url(url)
    if not href:
        return label_html
    class_attr = f' class="{css}"' if css else ""
    return (f'<a href="{_attr(href)}"{class_attr} target="_blank" '
            f'rel="noopener noreferrer">{label_html}</a>')


# ---------------------------------------------------------------------------
# Markdown（只支援本模組產出的最小子集）
# ---------------------------------------------------------------------------
def _render_inline(text: str) -> str:
    text = _DUP_LINK_RE.sub(r"\1", text)
    placeholders: list[str] = []

    def stash(match: re.Match) -> str:
        placeholders.append(match.group(0))
        return f"\x00{len(placeholders) - 1}\x00"

    masked = _LINK_RE.sub(stash, text)
    # 模型偶爾把壞掉的裸網址（含 ``#1)`` 這類殘尾）寫進摘要本文，直接丟掉。
    masked = _BARE_URL_RE.sub("", masked)
    escaped = html.escape(masked, quote=True)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _CODE_RE.sub(r"<code>\1</code>", escaped)

    def restore(match: re.Match) -> str:
        original = placeholders[int(match.group(1))]
        link_match = _LINK_RE.match(original)
        if not link_match:
            return html.escape(original, quote=True)
        return _link(html.escape(link_match.group(1), quote=True),
                     link_match.group(2))

    return re.sub(r"\x00(\d+)\x00", restore, escaped)


def _render_markdown(text: Any) -> str:
    """把摘要 Markdown 轉成安全的 HTML；不支援原始 HTML。"""
    lines = str(text or "").splitlines()
    parts: list[str] = []
    in_list = False
    for raw in lines:
        line = raw.rstrip()
        stripped = line.lstrip()
        if not stripped:
            if in_list:
                parts.append("</ul>")
                in_list = False
            continue
        if stripped.startswith(("- ", "* ")):
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{_render_inline(stripped[2:])}</li>")
            continue
        if in_list:
            parts.append("</ul>")
            in_list = False
        if stripped.startswith("### "):
            parts.append(f"<h4>{_render_inline(stripped[4:])}</h4>")
        elif stripped.startswith("## "):
            parts.append(f"<h3>{_render_inline(stripped[3:])}</h3>")
        elif stripped.startswith("# "):
            parts.append(f"<h3>{_render_inline(stripped[2:])}</h3>")
        else:
            parts.append(f"<p>{_render_inline(stripped)}</p>")
    if in_list:
        parts.append("</ul>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 區塊
# ---------------------------------------------------------------------------
def _render_header(fund_code: str, report: dict) -> str:
    coverage = _coverage_text(report.get("coverage_ratio"))
    low = report.get("status") != "ok" or _is_low_coverage(report.get("coverage_ratio"))
    coverage_class = " value warn" if low else " value"
    status = str(report.get("status") or "")
    status_label = _STATUS_LABELS.get(status, status or "未知")
    return f"""
    <header class="header card">
      <div class="title-row">
        <h1>{_text(fund_code)} · 板塊新聞報告</h1>
        <span class="status">{_text(status_label)}</span>
      </div>
      <div class="meta">
        <div class="meta-item"><span class="label">持倉日期</span>
          <span class="value">{_text(_display_date(report))}</span></div>
        <div class="meta-item"><span class="label">新聞視窗</span>
          <span class="value">{_text(report.get('window_start'))} ~
          {_text(report.get('window_end'))}</span></div>
        <div class="meta-item"><span class="label">產業覆蓋率</span>
          <span class="{coverage_class.strip()}">{coverage}</span></div>
        <div class="meta-item"><span class="label">模型</span>
          <span class="value">{_text(report.get('model'))}</span></div>
      </div>
    </header>"""


def _is_low_coverage(value: Any) -> bool:
    try:
        return float(value) < LOW_COVERAGE_THRESHOLD
    except (TypeError, ValueError):
        return True


def _render_banner(report: dict) -> str:
    warnings = [str(w) for w in (report.get("warnings") or []) if str(w).strip()]
    low = _is_low_coverage(report.get("coverage_ratio"))
    if report.get("status") == "ok" and not warnings and not low:
        return ""
    items = "".join(f"<li>{_text(w)}</li>" for w in warnings)
    if low and not any("覆蓋率" in w for w in warnings):
        items += "<li>產業分類覆蓋率低於 50%，新聞只涵蓋部分持倉。</li>"
    return f"""
    <div class="banner">
      <strong>注意</strong>
      <ul>{items}</ul>
    </div>"""


def _render_item(item: dict) -> str:
    title = _text(item.get("title"), "（未標題）")
    title_html = _link(title, str(item.get("url") or ""))
    meta_parts = [_text(item.get("site_name"), ""), _text(item.get("date"), "")]
    meta = " · ".join(part for part in meta_parts if part and part != "—")
    snippet = str(item.get("snippet") or "").strip()
    snippet_html = (f'<p class="snippet">{_text(snippet)}</p>'
                    if snippet else "")
    return f"""
        <li class="news-item">
          <div class="news-title">{title_html}</div>
          <div class="news-meta">{meta or '來源未提供'}</div>
          {snippet_html}
        </li>"""


def _citation_title_key(title: str) -> str:
    """引用標題的正規化鍵：去掉站名後綴，讓同標題不同來源算同一則。"""
    normalized = re.sub(r"\s+", " ", str(title or "")).strip()
    normalized = _TITLE_SUFFIX_RE.sub("", normalized).strip()
    return normalized.casefold()


def _dedupe_citations(citations: list) -> list[dict]:
    """同一板塊內相同標題的引用只保留第一條。"""
    output: list[dict] = []
    seen: set[str] = set()
    for citation in citations or ():
        if not isinstance(citation, dict):
            continue
        key = _citation_title_key(citation.get("title")) or _safe_url(
            citation.get("url"))
        if not key or key in seen:
            continue
        seen.add(key)
        output.append(citation)
    return output


def _render_citations(citations: list) -> str:
    citations = _dedupe_citations(citations)
    if not citations:
        return ""
    rows: list[str] = []
    for citation in citations:
        if not isinstance(citation, dict):
            continue
        title = _text(citation.get("title"), "未命名來源")
        url = str(citation.get("url") or "")
        cited = str(citation.get("cited_text") or "").strip()
        cited_html = (f'<span class="cited-text">{_text(cited)}</span>'
                      if cited else "")
        rows.append(f"<li>{_link(title, url)}{cited_html}</li>")
    if not rows:
        return ""
    return f"""
      <div class="citations">
        <h4>引用來源</h4>
        <ul>{''.join(rows)}</ul>
      </div>"""


def _render_sector(sector: dict) -> str:
    tickers = [str(t) for t in (sector.get("tickers") or []) if str(t).strip()]
    ticker_text = "、".join(tickers[:12]) or "未提供"
    items = [item for item in (sector.get("items") or []) if isinstance(item, dict)]
    items_html = "".join(_render_item(item) for item in items)
    if items_html:
        items_block = f'<ul class="news-list">{items_html}</ul>'
    else:
        items_block = '<p class="empty">此板塊在新聞視窗內沒有可用報導。</p>'
    summary_html = _render_markdown(sector.get("summary_markdown"))
    citations_html = _render_citations(list(sector.get("citations") or []))
    return f"""
    <section class="card sector">
      <div class="sector-head">
        <h2>{_text(sector.get('sector'), '未命名板塊')}</h2>
        <span class="weight-pill">權重 {_weight_text(sector.get('weight'))}</span>
      </div>
      <div class="sector-meta">產業來源：{_text(sector.get('sector_source'), '未知')} ·
        持股：{_text(ticker_text)}</div>
      {items_block}
      <div class="ai-summary">
        <h4>AI 摘要（僅根據上方新聞）</h4>
        {summary_html or '<p class="empty">沒有摘要。</p>'}
      </div>
      {citations_html}
    </section>"""


def _render_overall(report: dict) -> str:
    summary = str(report.get("summary_markdown") or "").strip()
    if not summary:
        return ""
    return f"""
    <section class="card overall">
      <h2>整體摘要</h2>
      <div class="ai-summary">{_render_markdown(summary)}</div>
      <p class="note">新聞視窗：{_text(report.get('window_start'))} 至
        {_text(report.get('window_end'))}；日期
        {_text(_display_date(report))} 為持倉揭露日（沒有揭露資料時以報告日代替），
        不是新聞日期。</p>
    </section>"""


# ---------------------------------------------------------------------------
# 本次調用 Prompt（逐字顯示實際送進模型的 messages）
# ---------------------------------------------------------------------------
def _esc(value: Any) -> str:
    """逐字轉義：prompt 是原稿，空值就是空字串，不補破折號。"""
    return html.escape("" if value is None else str(value), quote=True)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _num_text(value: Any) -> str:
    """把 temperature 這類數字寫成 ``0.2``；不是數字就退回破折號。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number != number:  # NaN
        return "—"
    return f"{number:g}"


def _thinking_text(value: Any) -> str:
    if value is None or str(value).strip() == "":
        return "未指定"
    text = str(value).strip().lower()
    if text in ("disabled", "disable", "off", "false", "0"):
        return "關閉"
    if text in ("enabled", "enable", "on", "true", "1"):
        return "開啟"
    return _esc(value)


def _prompt_call_name(label: str) -> str:
    """把 ``sector_chat:Healthcare`` 翻成可讀標籤，未知標籤原樣顯示。"""
    raw = str(label or "").strip()
    if raw.startswith("sector_chat:"):
        sector = raw.split(":", 1)[1].strip()
        return f"板塊摘要呼叫 · {sector}" if sector else "板塊摘要呼叫"
    if raw in ("overall_chat", "overall"):
        return "整體摘要呼叫"
    return raw or "未命名呼叫"


def _render_prompt_messages(messages: Any) -> str:
    parts: list[str] = []
    if isinstance(messages, (list, tuple)):
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "user").strip() or "user"
            content = message.get("content")
            if isinstance(content, str):
                text = content
            elif content is None:
                text = "（空白內容）"
            else:
                text = str(content)
            parts.append(
                f'<div class="prompt-part">'
                f'<span class="prompt-role">{_esc(role)}</span>'
                f'<pre class="prompt-text">{_esc(text)}</pre></div>')
    if not parts:
        return '<p class="empty">這次呼叫沒有留下 messages。</p>'
    return "".join(parts)


def _render_prompt_call(call: dict) -> str:
    label = str(call.get("label") or "").strip()
    max_tokens = call.get("max_tokens")
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    total = _int_or_none(usage.get("total_tokens"))
    tokens_html = (f'<span class="prompt-tokens">{total:,} tokens</span>'
                   if total is not None else "")
    prompt_tokens = _int_or_none(usage.get("prompt_tokens"))
    completion_tokens = _int_or_none(usage.get("completion_tokens"))
    usage_bits = " · ".join([
        f"prompt {prompt_tokens:,}" if prompt_tokens is not None else "prompt —",
        ("completion {:,}".format(completion_tokens)
         if completion_tokens is not None else "completion —"),
        f"total {total:,}" if total is not None else "total —",
    ])
    meta_bits = [
        f'<span class="prompt-key">{_esc(label)}</span>' if label else "",
        f"模型 {_esc(call.get('model') or '—')}",
        f"max_tokens {_esc('—' if max_tokens is None else max_tokens)}",
        f"temperature {_num_text(call.get('temperature'))}",
        f"思考 {_thinking_text(call.get('thinking'))}",
        f"{usage_bits} tokens",
    ]
    meta = " · ".join(bit for bit in meta_bits if bit)
    return f"""
      <details class="prompt-call">
        <summary>
          <span class="prompt-name">{_esc(_prompt_call_name(label))}</span>
          {tokens_html}
        </summary>
        <div class="prompt-body">
          <div class="prompt-meta">{meta}</div>
          {_render_prompt_messages(call.get('messages'))}
        </div>
      </details>"""


def _render_prompt_queries(queries: Any) -> str:
    groups: list[str] = []
    for entry in queries if isinstance(queries, (list, tuple)) else ():
        if not isinstance(entry, dict):
            continue
        sector = str(entry.get("sector") or "").strip() or "未命名板塊"
        raw_names = entry.get("queries")
        if not isinstance(raw_names, (list, tuple)):
            raw_names = ()
        names = [str(query) for query in raw_names if str(query).strip()]
        if names:
            items = "".join(
                f'<li><code class="query">{_esc(name)}</code></li>'
                for name in names)
            list_html = f'<ul class="query-list">{items}</ul>'
        else:
            list_html = '<p class="empty">這個板塊沒有送出查詢。</p>'
        groups.append(
            f'<div class="query-group">'
            f'<div class="query-head">{_esc(sector)}'
            f'<span class="query-weight">權重 {_weight_text(entry.get("weight"))}'
            f'</span></div>{list_html}</div>')
    if not groups:
        return ""
    return f"""
      <div class="prompt-queries">
        <h3>各板塊送出的搜尋查詢</h3>
        {''.join(groups)}
      </div>"""


def _render_prompts(report: dict) -> str:
    """有 ``prompts`` 且有呼叫紀錄才出現；否則整塊（含標題）都不輸出。"""
    prompts = report.get("prompts")
    if prompts is None:
        return ""
    if not isinstance(prompts, dict):
        as_dict = getattr(prompts, "as_dict", None)
        if not callable(as_dict):
            return ""
        try:
            prompts = as_dict()
        except Exception:  # noqa: BLE001 - 除錯區塊壞掉不該拖垮整份報告
            return ""
    if not isinstance(prompts, dict):
        return ""
    calls = [call for call in (prompts.get("calls") or [])
             if isinstance(call, dict)]
    if not calls:
        return ""
    stamp_bits = [str(prompts.get("model") or "").strip(),
                  str(prompts.get("created_at") or "").strip()]
    stamp_text = " · ".join(bit for bit in stamp_bits if bit)
    stamp = (f'<span class="prompt-stamp">{_esc(stamp_text)}</span>'
             if stamp_text else "")
    calls_html = "".join(_render_prompt_call(call) for call in calls)
    return f"""
    <section class="card prompts">
      <div class="prompt-head">
        <h2>本次調用 Prompt</h2>
        {stamp}
      </div>
      <p class="prompt-hint">本次報告實際送進模型的原文，預設收起；展開可逐字閱讀。</p>
      {calls_html}
      {_render_prompt_queries(prompts.get('queries'))}
    </section>"""


# ---------------------------------------------------------------------------
# 頁面
# ---------------------------------------------------------------------------
_CSS = """
    :root {
      --accent: #2f6f8f;
      --ink: #1f2933;
      --muted: #66727f;
      --line: #e3e8ee;
      --warn: #a33a2b;
      --warn-bg: #fff4e5;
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
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; flex-wrap: wrap;
    }
    h1 { font-size: 22px; margin: 0; letter-spacing: 0.2px; }
    h2 { font-size: 18px; margin: 0 0 8px; }
    h3 { font-size: 16px; margin: 12px 0 6px; }
    h4 { font-size: 14px; margin: 0 0 8px; color: var(--muted); }
    .status {
      font-size: 12px; font-weight: 600; color: var(--accent);
      background: #eaf2f7; border-radius: 999px; padding: 4px 12px;
      white-space: nowrap;
    }
    .meta {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 10px 20px; margin-top: 16px;
    }
    .meta-item { display: flex; flex-direction: column; gap: 2px; }
    .label { font-size: 12px; color: var(--muted); }
    .value { font-size: 14px; font-weight: 600; }
    .value.warn { color: var(--warn); }
    .banner {
      background: var(--warn-bg); border: 1px solid #f0c9a8;
      border-radius: 10px; padding: 14px 20px; margin-bottom: 18px;
      color: #6b3a1f;
    }
    .banner ul { margin: 6px 0 0; padding-left: 20px; }
    .sector-head {
      display: flex; align-items: baseline; justify-content: space-between;
      gap: 12px; flex-wrap: wrap; border-bottom: 1px solid var(--line);
      padding-bottom: 8px;
    }
    .weight-pill {
      font-size: 12px; font-weight: 700; color: var(--accent);
      background: #eaf2f7; border-radius: 999px; padding: 3px 10px;
    }
    .sector-meta { font-size: 12px; color: var(--muted); margin: 8px 0 12px; }
    .news-list { list-style: none; margin: 0; padding: 0; }
    .news-item {
      border-top: 1px dashed var(--line); padding: 10px 0;
    }
    .news-item:first-child { border-top: none; }
    .news-title { font-size: 15px; font-weight: 600; }
    .news-title a { color: #1b4f6b; text-decoration: none; }
    .news-title a:hover { text-decoration: underline; }
    .news-meta { font-size: 12px; color: var(--muted); margin-top: 2px; }
    .snippet { font-size: 13px; color: #44505c; margin: 6px 0 0; }
    .ai-summary {
      background: #fafbfc; border-left: 3px solid var(--accent);
      border-radius: 0 8px 8px 0; padding: 12px 16px; margin-top: 14px;
    }
    .ai-summary p { margin: 0 0 8px; }
    .ai-summary ul { margin: 6px 0; padding-left: 22px; }
    .ai-summary a { color: #1b4f6b; }
    .citations { margin-top: 12px; }
    .citations ul { margin: 0; padding-left: 20px; font-size: 13px; }
    .citations li { margin-bottom: 4px; }
    .citations a { color: #1b4f6b; }
    .cited-text { color: var(--muted); margin-left: 6px; }
    .empty { color: var(--muted); font-size: 13px; margin: 6px 0; }
    .note { color: var(--muted); font-size: 12px; margin: 10px 0 0; }
    /* 呼叫紀錄折疊區：預設全部收起，展開才顯示原文 */
    .prompts { border-left: 5px solid var(--line); }
    .prompt-head {
      display: flex; align-items: baseline; justify-content: space-between;
      gap: 8px 16px; flex-wrap: wrap;
    }
    .prompt-head h2 { margin: 0; }
    .prompt-stamp {
      font-size: 12px; color: var(--muted);
      font-variant-numeric: tabular-nums;
    }
    .prompt-hint { font-size: 12px; color: var(--muted); margin: 6px 0 12px; }
    details.prompt-call {
      border: 1px solid var(--line); border-radius: 8px;
      margin-top: 8px; overflow: hidden;
    }
    details.prompt-call > summary {
      display: flex; align-items: baseline; gap: 8px;
      cursor: pointer; list-style: none;
      padding: 10px 14px; font-size: 13px; font-weight: 600;
      background: #f7f9fb;
    }
    details.prompt-call > summary::-webkit-details-marker { display: none; }
    details.prompt-call > summary::before {
      content: ""; align-self: center; flex: 0 0 auto;
      width: 0; height: 0;
      border-top: 5px solid transparent;
      border-bottom: 5px solid transparent;
      border-left: 6px solid var(--muted);
      transition: transform 0.18s ease;
    }
    details.prompt-call[open] > summary::before { transform: rotate(90deg); }
    details.prompt-call > summary:hover { background: #eef3f7; }
    details.prompt-call > summary:focus-visible {
      outline: 2px solid var(--accent); outline-offset: -2px;
    }
    .prompt-name { flex: 1 1 auto; }
    .prompt-tokens {
      font-size: 12px; font-weight: 600; color: var(--accent);
      font-variant-numeric: tabular-nums; white-space: nowrap;
    }
    .prompt-body { padding: 12px 14px 14px; border-top: 1px solid var(--line); }
    .prompt-meta {
      font-size: 12px; color: var(--muted); line-height: 1.7;
      font-variant-numeric: tabular-nums;
    }
    .prompt-key {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 11px; color: #44505c; background: #eef3f7;
      border-radius: 4px; padding: 1px 6px; margin-right: 6px;
    }
    .prompt-part { margin-top: 10px; }
    .prompt-role {
      display: inline-block; font-size: 11px; font-weight: 700;
      letter-spacing: 0.04em; color: var(--accent); background: #eaf2f7;
      border-radius: 999px; padding: 2px 9px; margin-bottom: 5px;
    }
    pre.prompt-text {
      margin: 0; padding: 12px 14px;
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px; line-height: 1.6; color: #2b3a45;
      background: #f7f9fb; border: 1px solid var(--line);
      border-radius: 8px;
      white-space: pre-wrap; word-break: break-word;
      overflow-wrap: anywhere;
    }
    .prompt-queries {
      margin-top: 16px; border-top: 1px solid var(--line); padding-top: 12px;
    }
    .prompt-queries h3 { margin: 0 0 6px; }
    .query-group { padding: 8px 0; }
    .query-group + .query-group { border-top: 1px dashed var(--line); }
    .query-head { font-size: 13px; font-weight: 600; }
    .query-weight {
      font-size: 12px; font-weight: 400; color: var(--muted);
      margin-left: 6px; font-variant-numeric: tabular-nums;
    }
    .query-list { list-style: none; margin: 4px 0 0; padding: 0; }
    .query-list li { margin: 3px 0; }
    code.query {
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 12px; background: #f7f9fb;
      border: 1px solid var(--line); border-radius: 4px;
      padding: 1px 6px; word-break: break-word; overflow-wrap: anywhere;
    }
    footer {
      max-width: 1080px; margin: 24px auto 0; color: var(--muted);
      font-size: 12px; text-align: center;
    }
"""


def _render_page(fund_code: str, report: dict) -> str:
    sectors = [s for s in (report.get("sectors") or []) if isinstance(s, dict)]
    sectors_html = "\n".join(_render_sector(sector) for sector in sectors)
    if not sectors_html:
        sectors_html = '<div class="card"><p class="empty">沒有可顯示的板塊。</p></div>'
    warnings = _render_banner(report)
    prompts = _render_prompts(report)
    overall = _render_overall(report)
    title = f"{html.escape(str(fund_code or ''))} · 板塊新聞報告"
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
    {_render_header(fund_code, report)}
    {prompts}
    {warnings}
    {overall}
    {sectors_html}
  </div>
  <footer>
    本報告只整理指定新聞視窗內的公開報導，不構成任何投資建議。<br>
    新聞日期與持倉揭露日期不同，請勿把舊聞視為當前事件。
  </footer>
</body>
</html>
"""
