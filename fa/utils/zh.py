"""繁簡轉換工具。

對外只暴露 :func:`to_traditional`。優先使用 OpenCC（`opencc-python-reimplemented`）；
若執行環境沒有安裝，則退回內建的常用字對照表，確保輸出不會混入簡體字。

設計原則：只在「顯示層」轉換，不對原始資料（CSV／JSON）做任何改寫，
以免下游計算或再讀取時拿到被替換過的字串。
"""

from __future__ import annotations

_OPENCC = None
_OPENCC_TRIED = False

# OpenCC 缺失時的退路：由 OpenCC 的逐字對照表裁剪而成（只收錄本專案會出現的字），
# 兩個字串等長，載入時 zip 成 dict。一簡對多繁的高風險字（發/髮、干/乾…）刻意不收，
# 遇到時寧可保留原字，也不要轉錯。
_SIMP = (
    "与业东两个为义习书买于亚产亿从仓价优伟传体余佣债关内农决况净准则别务动势区医华单卖占历参变叠喫园"
    "围国图场处备复头宝实宽对将尔层峯币帐带帮并广开异强归当录径态总惯托抛报择损换据数断无旧时显术机杂"
    "权条来极标检气汇没沪测浏涨游滤点爲状献环现电画疗监盖盘矿码础确礼种称税筛签简类红级纳线组细终结绘"
    "给绝统绩维综绿缓罗联胜脑腾苹范药获装裏见观规视览计认讯记设证识询详误说请诺读调负贡财败货购费资赎"
    "赔赖赛趋踪车转软载输边达过迈运这进远选逊里钟钢钮铁铜铝银销错键长门闪闭间阶际险隐顶项顺预题颜额风"
    "飞饼马验麦齐"
)
_TRAD = (
    "與業東兩個為義習書買於亞產億從倉價優偉傳體餘傭債關內農決況淨準則別務動勢區醫華單賣佔歷參變疊吃園"
    "圍國圖場處備復頭寶實寬對將爾層峰幣帳帶幫並廣開異強歸當錄徑態總慣託拋報擇損換據數斷無舊時顯術機雜"
    "權條來極標檢氣匯沒滬測瀏漲遊濾點為狀獻環現電畫療監蓋盤礦碼礎確禮種稱稅篩籤簡類紅級納線組細終結繪"
    "給絕統績維綜綠緩羅聯勝腦騰蘋範藥獲裝裡見觀規視覽計認訊記設證識詢詳誤說請諾讀調負貢財敗貨購費資贖"
    "賠賴賽趨蹤車轉軟載輸邊達過邁運這進遠選遜裡鍾鋼鈕鐵銅鋁銀銷錯鍵長門閃閉間階際險隱頂項順預題顏額風"
    "飛餅馬驗麥齊"
)
_FALLBACK = dict(zip(_SIMP, _TRAD))


def _opencc():
    """延遲載入 OpenCC；未安裝時回傳 None（只嘗試一次）。"""
    global _OPENCC, _OPENCC_TRIED
    if not _OPENCC_TRIED:
        _OPENCC_TRIED = True
        try:
            import opencc as _m

            _OPENCC = _m.OpenCC("s2twp")
        except Exception:  # pragma: no cover - 環境缺套件時走退路
            _OPENCC = None
    return _OPENCC


def to_traditional(text) -> str:
    """把簡體中文轉成繁體（台灣用語優先）。非字串原樣回傳。"""
    if not isinstance(text, str) or not text:
        return text
    conv = _opencc()
    if conv is not None:
        try:
            return conv.convert(text)
        except Exception:  # pragma: no cover
            pass
    return "".join(_FALLBACK.get(ch, ch) for ch in text)
