"""Composite HTML report that embeds the core charts."""

from html import escape
from pathlib import Path


def _report_label(fund_code: str, fund_name: str | None = None) -> str:
    """報告標題用的「代碼 名稱」；沒有名稱時只回代碼。"""
    name = str(fund_name).strip() if fund_name else ""
    return f"{fund_code} {name}".strip()


def generate_master_report(fund_code: str, save_dir: Path,
                           fund_name: str | None = None) -> Path:
        """生成一個包含核心圖表的綜合 HTML 報告。

        fund_name 有值時標題顯示「代碼 名稱」；為 None 時輸出與舊版逐位元相同。
        """
        charts = [
            f"{fund_code}_holdings_pie.html",
            f"{fund_code}_nav_sma_boll.html",
            f"{fund_code}_risk_metrics.html"
        ]
        
        # 過濾出實際存在的檔案，生成 iframe 程式碼
        iframes = ""
        for chart in charts:
            if (save_dir / chart).exists():
                iframes += f'<iframe src="{chart}" style="width:100%; height:750px; border:none; margin-bottom:20px; box-shadow:0 4px 12px rgba(0,0,0,0.1); border-radius:8px; background:white;"></iframe>\n'

        # 板塊新聞報告是選配區塊：只有在檔案存在時才嵌入，沒有新聞時
        # 輸出的 HTML 與舊版逐位元相同。
        news_file = f"{fund_code}_news_report.html"
        if (save_dir / news_file).exists():
            iframes += (
                '<h2 style="color:#333; margin:24px 0 12px;">板塊新聞與 AI 摘要</h2>\n'
                f'<iframe src="{news_file}" style="width:100%; height:900px; '
                'border:none; margin-bottom:20px; box-shadow:0 4px 12px '
                'rgba(0,0,0,0.1); border-radius:8px; background:white;">'
                '</iframe>\n'
            )

        # 名稱直接進 HTML，先轉義；沒有名稱時 label 就是純代碼，輸出與舊版相同。
        label = escape(_report_label(fund_code, fund_name))

        html_content = f"""<!DOCTYPE html>
        <html>
        <head>
            <meta charset="utf-8">
            <title>{label} · 綜合分析報告</title>
            <style>
                body {{
                    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
                    background-color: #f0f2f5;
                    margin: 0;
                    padding: 20px;
                }}
                .header {{
                    text-align: center;
                    margin-bottom: 30px;
                    color: #333;
                }}
                .container {{
                    max-width: 1200px;
                    margin: 0 auto;
                }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h1>{label} · 基金分析報告</h1>
                </div>
                {iframes}
            </div>
        </body>
        </html>"""

        out_path = save_dir / f"{fund_code}_master_report.html"
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        
        return out_path
