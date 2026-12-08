# -*- coding: utf-8 -*-
"""使用者設定檔：存 DeepSeek API key 與「趨勢標注」的兩個路徑。

金鑰來源有兩層，優先序固定：

1. **環境變數** —— 依 :data:`ENV_KEYS` 的順序，取第一個 strip 後非空的值
   （``FA_DEEPSEEK_API_KEY`` 優先於 ``DEEPSEEK_API_KEY``）；
2. **使用者設定檔** —— :func:`config_path` 指到的 JSON，形狀是
   ``{"deepseek": {"api_key": "sk-..."}}``，其他鍵原樣保留。

兩者都沒有時 :func:`resolve_api_key` 回 ``(None, "none")``，要不要報錯由呼叫端
決定（``fa.data.deepseek`` 會拋 ``MissingApiKeyError``）。

設定檔位置：Windows 是 ``%APPDATA%\\FundAnalyzer\\config.json``，其他平台是
``~/.config/fund_analyzer/config.json``。環境變數 ``FA_CONFIG_DIR`` 有值時整個
目錄換成它（測試與可攜式安裝用）。

舊的 ``PROJECT_ROOT/api_key.txt`` **已停用**，本模組不再讀取它：金鑰散在專案目錄
裡既容易被提交進版控，也讓換機器就得重設。:func:`legacy_key_hint` 只回「這個舊檔
還在」的絕對路徑字串，不讀內容，唯一用途是提示使用者用
``python scripts/set_api_key.py --set`` 重新輸入一次。

公開介面：

* :func:`config_dir` / :func:`config_path` —— 設定檔位置；
* :func:`load` / :func:`save` —— 讀寫整個 JSON 物件（``save`` 是原子寫入）；
* :func:`get_api_key` / :func:`set_api_key` / :func:`clear_api_key` —— 只管金鑰，
  其他鍵原樣保留；
* :func:`resolve_api_key` —— 環境變數 → 設定檔，附來源標籤；
* :func:`normalise_api_key` / :func:`validate_api_key` —— 正規化與合法性檢查；
* :func:`masked_key` / :func:`source_label` / :func:`legacy_key_hint` —— 顯示用。

「趨勢標注」（``trends_recogniser`` 子專案）的兩個路徑另存一段
``{"trend_label": {"workspace": "...", "python": "..."}}``：

* :func:`get_trend_label_paths` —— 只讀使用者設定檔（不看環境變數）；
* :func:`set_trend_label_paths` —— 寫入／清空這兩個鍵，其他鍵原樣保留；
* :func:`resolve_trend_label_paths` —— 使用者設定檔 → ``DEFAULT_CONFIG``
  （含 ``FA_TREND_LABEL_WORKSPACE`` / ``FA_TREND_LABEL_PYTHON`` 覆寫），
  附每個值的來源標籤。

路徑本身不是敏感資料，日誌照本模組其他函式用 ``log.debug`` 記路徑。

金鑰只會出現在設定檔與 ``Authorization`` 標頭；本模組的日誌只記路徑與狀態，
永遠不記 key 本身。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from fa.config import PROJECT_ROOT
from fa.utils.logging_setup import get_logger


log = get_logger(__name__)  # 等同 logging.getLogger("fa.config.user_config")

# 設定檔格式版本；目前只有一種，保留給日後的遷移判斷（本模組不寫入也不驗證它）。
CONFIG_VERSION = 1
# 環境變數優先序：前面有值就不再往後找。
ENV_KEYS = ("FA_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY")

_APP_DIR_NAME = "FundAnalyzer"
_CONFIG_FILE_NAME = "config.json"
_LEGACY_KEY_FILE_NAME = "api_key.txt"
_KEY_SECTION = "deepseek"
_KEY_FIELD = "api_key"

# 「趨勢標注」路徑段落：{workspace, python}。空字串代表「沒覆寫」。
_SECTION = "trend_label"
_FIELD_WORKSPACE = "workspace"
_FIELD_PYTHON = "python"
# 這兩個欄位對應的 DEFAULT_CONFIG 鍵（合併後的後備值）。
_DEFAULT_KEYS = {
    _FIELD_WORKSPACE: "trend_label_workspace",
    _FIELD_PYTHON: "trend_label_python",
}

# 使用者貼上金鑰時常見的雜訊：前後空白（含全形空白）、成對引號、零寬字元。
_QUOTE_CHARS = ("'", '"')
_ZERO_WIDTH_CHARS = ("\u200b", "\u200c", "\u200d", "\ufeff")

# 驗證規則（真正的長度／字元集由服務端決定，這裡只攔明顯的貼錯）。
_KEY_PREFIX = "sk-"
_KEY_MIN_CHARS = 20
_KEY_MAX_CHARS = 200

_MASK = "••••••"
_UNSET_LABEL = "（未設定）"


# ---------------------------------------------------------------- 位置 -----

def config_dir() -> Path:
    """設定檔所在目錄。

    ``FA_CONFIG_DIR`` 有值時直接用它（測試與可攜式安裝靠這個隔離）；否則
    Windows 用 ``%APPDATA%\\FundAnalyzer``，其他平台用 ``~/.config/fund_analyzer``。
    """
    override = (os.environ.get("FA_CONFIG_DIR") or "").strip()
    if override:
        return Path(override).expanduser()

    if os.name == "nt":
        appdata = (os.environ.get("APPDATA") or "").strip()
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / _APP_DIR_NAME

    return Path.home() / ".config" / "fund_analyzer"


def config_path() -> Path:
    """設定檔完整路徑（``config_dir()/config.json``）。"""
    return config_dir() / _CONFIG_FILE_NAME


# ---------------------------------------------------------------- 讀寫 -----

def load() -> dict:
    """讀回整個設定檔；任何問題都回 ``{}``，永不拋。

    * 檔案不存在 → 視為「還沒設定過」，只留 debug（第一次啟動時很常見，用
      warning 會讓每次啟動都噴一行噪音）；
    * 讀不到（權限／編碼）、不是合法 JSON、最外層不是物件 → ``log.warning``
      後回 ``{}``，讓呼叫端當成「沒有設定」繼續跑。
    """
    path = config_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        log.debug("使用者設定檔不存在（%s），視為尚未設定", path)
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("無法讀取使用者設定檔 %s（%s），視為尚未設定",
                    path, type(exc).__name__)
        return {}

    try:
        data = json.loads(raw)
    except ValueError as exc:
        # 只記 JSON 的位置訊息，不記檔案內容（裡面可能有金鑰）。
        log.warning("使用者設定檔不是合法 JSON（%s）：%s，視為尚未設定", path, exc)
        return {}

    if not isinstance(data, dict):
        log.warning("使用者設定檔的最外層不是 JSON 物件（%s）：%s，視為尚未設定",
                    path, type(data).__name__)
        return {}
    return data


def save(cfg: dict) -> Path:
    """把 ``cfg`` 原子寫進設定檔，回傳寫入的路徑。

    先寫同目錄的暫存檔再 ``os.replace``，所以中途失敗不會留下半截 JSON，
    讀者也不會看到寫到一半的檔案。POSIX 上把權限收到 ``0o600``（Windows 只
    支援唯讀位，失敗就算了）。其他鍵原樣寫回，``ensure_ascii=False`` 讓中文
    留在檔案裡可讀。
    """
    if not isinstance(cfg, dict):
        raise TypeError(f"設定必須是 dict，收到 {type(cfg).__name__}")

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    handle = None
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{_CONFIG_FILE_NAME}.", suffix=".tmp", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        json.dump(cfg, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None

        try:
            os.chmod(tmp_path, 0o600)
        except OSError as exc:  # Windows：只支援唯讀位，忽略即可
            log.debug("無法調整設定檔權限（%s）：%s", tmp_path, type(exc).__name__)

        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if handle is not None:
            handle.close()
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass

    log.debug("使用者設定檔已寫入：%s", path)
    return path


# ---------------------------------------------------------------- 金鑰 -----

def normalise_api_key(raw: str) -> str:
    """把使用者輸入整理成可以直接送出的金鑰字串。

    依序做三件事：去掉前後空白（含 ``\\r\\n\\t`` 與全形空白 ``\\u3000``）、
    去掉兩端成對的引號（多層也拆，例如先貼進 Shell 再貼進來）、刪掉零寬字元
    （``\\u200b`` / ``\\u200c`` / ``\\u200d`` / ``\\ufeff``，從網頁複製常夾帶）。
    不是字串（``None``、數字）一律回空字串。
    """
    if not isinstance(raw, str):
        return ""

    text = raw.strip()
    for char in _ZERO_WIDTH_CHARS:
        text = text.replace(char, "")
    text = text.strip()

    trimmed = True
    while trimmed:
        trimmed = False
        if len(text) >= 2 and text[0] == text[-1] and text[0] in _QUOTE_CHARS:
            text = text[1:-1].strip()
            trimmed = True
    return text.strip()


def validate_api_key(raw: str) -> str | None:
    """檢查金鑰是否「看起來可用」；合格回 ``None``，否則回繁體中文錯誤訊息。

    驗證前會先 :func:`normalise_api_key`，所以前後空白、成對引號、零寬字元
    都不算錯（那些是貼上時帶進來的）。真正的規則是：

    * 必須以 ``sk-`` 開頭；
    * 長度 20..200 字元；
    * 中間不能有空白（含換行、Tab、全形空白）。
    """
    key = normalise_api_key(raw)
    if not key:
        return "金鑰是空的，請輸入 DeepSeek API key（形如 sk-...）。"
    if not key.startswith(_KEY_PREFIX):
        return f"金鑰必須以 {_KEY_PREFIX} 開頭，請確認沒有貼到別的東西。"
    if len(key) < _KEY_MIN_CHARS:
        return f"金鑰長度只有 {len(key)} 字元，短於 {_KEY_MIN_CHARS} 字元，請確認沒有漏貼。"
    if len(key) > _KEY_MAX_CHARS:
        return f"金鑰長度 {len(key)} 字元，超過上限 {_KEY_MAX_CHARS} 字元，請確認沒有多貼。"
    if any(char.isspace() for char in key):
        return "金鑰中間不能有空白或換行，請確認只貼了金鑰本身。"
    return None


def _api_key_from_config(cfg: dict) -> str:
    """從設定 dict 取出 ``deepseek.api_key`` 並正規化；取不到回空字串。"""
    section = cfg.get(_KEY_SECTION)
    if not isinstance(section, dict):
        return ""
    return normalise_api_key(section.get(_KEY_FIELD))


def get_api_key() -> str | None:
    """只從使用者設定檔取金鑰（不看環境變數）；沒設定或空白回 ``None``。"""
    return _api_key_from_config(load()) or None


def set_api_key(raw: str) -> Path:
    """驗證後把金鑰寫進設定檔，其他鍵原樣保留，回傳設定檔路徑。

    不合格時 :func:`validate_api_key` 的訊息會以 :class:`ValueError` 拋出；
    這裡不寫檔，所以既有設定不會被壞值蓋掉。
    """
    key = normalise_api_key(raw)
    problem = validate_api_key(key)
    if problem:
        raise ValueError(problem)

    cfg = load()
    section = cfg.get(_KEY_SECTION)
    if not isinstance(section, dict):
        section = {}
    section[_KEY_FIELD] = key
    cfg[_KEY_SECTION] = section
    return save(cfg)


def clear_api_key() -> Path:
    """刪掉設定檔裡的金鑰，其他鍵（含 ``deepseek`` 底下的）原樣保留。"""
    cfg = load()
    section = cfg.get(_KEY_SECTION)
    if isinstance(section, dict):
        section.pop(_KEY_FIELD, None)
        if not section:
            cfg.pop(_KEY_SECTION, None)
    return save(cfg)


def resolve_api_key() -> tuple[str | None, str]:
    """實際要用的金鑰與來源：``("sk-...", "env")`` / ``(key, "config")`` / ``(None, "none")``。

    環境變數優先，依 :data:`ENV_KEYS` 的順序找第一個正規化後非空的值；都沒有
    才看設定檔。回傳的 key 一律是正規化過的（可直接放進 ``Authorization``）。
    """
    for name in ENV_KEYS:
        value = normalise_api_key(os.environ.get(name) or "")
        if value:
            return value, "env"

    cfg = load()
    key = _api_key_from_config(cfg)
    if key:
        return key, "config"

    # 新式設定（llm.providers.deepseek.api_key）也接受，讓使用者從新 UI 設定
    # 後舊的 fa.data.deepseek 仍找得到金鑰；舊欄位優先序不變。
    entry = _llm_entry(cfg, _KEY_SECTION)
    if isinstance(entry, dict):
        value = normalise_api_key(entry.get(_LLM_API_KEY))
        if value:
            return value, "config"

    return None, "none"


# ------------------------------------------------------------ 趨勢標注 -----

def _clean_path(raw: object) -> str:
    """把設定檔／參數裡的路徑值整理成字串：只 strip，不展開 ``~``。

    不是字串時：``None`` 與容器（dict/list）視為空字串，其餘（數字、布林）
    轉 ``str`` 再 strip；壞值不該讓整個讀取流程拋例外。
    """
    if isinstance(raw, str):
        return raw.strip()
    if raw is None or isinstance(raw, (dict, list, tuple, set)):
        return ""
    try:
        return str(raw).strip()
    except Exception:  # pragma: no cover - 自訂 __str__ 壞掉才會到這裡
        return ""


def _trend_label_from_config(cfg: dict) -> dict:
    """從設定 dict 取 ``trend_label`` 段，缺鍵／型別錯誤一律換成空字串。"""
    section = cfg.get(_SECTION)
    if not isinstance(section, dict):
        return {_FIELD_WORKSPACE: "", _FIELD_PYTHON: ""}
    return {
        _FIELD_WORKSPACE: _clean_path(section.get(_FIELD_WORKSPACE)),
        _FIELD_PYTHON: _clean_path(section.get(_FIELD_PYTHON)),
    }


def get_trend_label_paths() -> dict:
    """只從使用者設定檔取趨勢標注路徑（不看環境變數、不看 ``DEFAULT_CONFIG``）。

    回 ``{"workspace": str, "python": str}``；缺少的鍵給空字串（不是 ``None``），
    呼叫端可用「空字串 = 沒覆寫」判斷是否要退回預設值。壞檔、最外層不是物件、
    ``trend_label`` 不是物件、值不是字串都不會拋，一律視為沒設定。
    """
    return _trend_label_from_config(load())


def set_trend_label_paths(workspace: str = "", python: str = "") -> Path:
    """寫入 ``trend_label`` 段的兩個路徑並回傳設定檔路徑。

    值只做 ``strip``（不展開 ``~`` 或環境變數，維持使用者原樣輸入）。傳空字串
    等於刪掉該鍵（回到 ``DEFAULT_CONFIG`` 的預設值）；兩個都空、且段落裡沒有
    其他鍵時整個 ``trend_label`` 段一併移除。其他段落（含 ``deepseek``）原樣
    保留，所以先設好的金鑰不會被這裡蓋掉。
    """
    cfg = load()
    section = cfg.get(_SECTION)
    if not isinstance(section, dict):
        section = {}

    values = {
        _FIELD_WORKSPACE: _clean_path(workspace),
        _FIELD_PYTHON: _clean_path(python),
    }
    for field, value in values.items():
        if value:
            section[field] = value
        else:
            section.pop(field, None)

    if section:
        cfg[_SECTION] = section
    else:
        cfg.pop(_SECTION, None)

    path = save(cfg)
    log.debug("趨勢標注路徑已更新（workspace=%r, python=%r）→ %s",
              values[_FIELD_WORKSPACE], values[_FIELD_PYTHON], path)
    return path


def resolve_trend_label_paths() -> dict:
    """合併後的有效趨勢標注路徑。

    優先序：使用者設定檔（非空值）> ``DEFAULT_CONFIG``（已含
    ``FA_TREND_LABEL_WORKSPACE`` / ``FA_TREND_LABEL_PYTHON`` 的 import 時覆寫）。
    回 ``{"workspace": str, "python": str, "source": {"workspace": "config"|"default",
    "python": ...}}``，值一律是字串（預設值被覆寫成空也回空字串）。
    """
    # 延遲 import：模組頂層已經 import fa.config，這裡只是把 merge_config 拉進來，
    # 放在函式內可避免日後 fa.config 反過來 import 本模組時形成循環。
    from fa.config import merge_config

    defaults = merge_config()
    configured = _trend_label_from_config(load())

    resolved: dict = {}
    sources: dict = {}
    for field, default_key in _DEFAULT_KEYS.items():
        value = configured[field]
        if value:
            resolved[field] = value
            sources[field] = "config"
        else:
            resolved[field] = _clean_path(defaults.get(default_key))
            sources[field] = "default"
    resolved["source"] = sources
    return resolved


# ---------------------------------------------------------------- Alpaca -----
# 隔夜報價 provider（P6）的 APCA key。使用者設定檔形狀：
#   {"alpaca": {"key_id": "PK...", "secret": "..."}}
# 環境變數優先序：FA_ALPACA_KEY_ID / FA_ALPACA_SECRET，其次才是設定檔。
# 沒有 key 是合法狀態（opt-in）：resolve 回 ("", "", "none")，呼叫端回
# not-configured，不連網也不報錯。

_ALPACA_SECTION = "alpaca"
_ALPACA_KEY_ID = "key_id"
_ALPACA_SECRET = "secret"
ALPACA_ENV_KEY_ID = "FA_ALPACA_KEY_ID"
ALPACA_ENV_SECRET = "FA_ALPACA_SECRET"
_ALPACA_MIN_CHARS = 10
_ALPACA_MAX_CHARS = 200


def validate_alpaca_value(raw: str, *, label: str = "Alpaca key") -> str | None:
    """檢查單一 Alpaca 憑證字串；合格回 ``None``，否則回繁體中文訊息。

    Alpaca 的 key 不是 ``sk-`` 開頭（paper 帳號常見 ``PK...``），所以這裡不套
    DeepSeek 的前綴規則；只攔「明顯貼錯」：空值、太短/太長、含空白。
    """
    value = normalise_api_key(raw)
    if not value:
        return f"{label} 是空的。"
    if len(value) < _ALPACA_MIN_CHARS:
        return f"{label} 只有 {len(value)} 字元，短於 {_ALPACA_MIN_CHARS}，請確認沒有漏貼。"
    if len(value) > _ALPACA_MAX_CHARS:
        return f"{label} 有 {len(value)} 字元，超過上限 {_ALPACA_MAX_CHARS}。"
    if any(char.isspace() for char in value):
        return f"{label} 中間不能有空白或換行。"
    return None


def _alpaca_from_config(cfg: dict) -> tuple[str, str]:
    section = cfg.get(_ALPACA_SECTION)
    if not isinstance(section, dict):
        return "", ""
    return (normalise_api_key(section.get(_ALPACA_KEY_ID)),
            normalise_api_key(section.get(_ALPACA_SECRET)))


def get_alpaca_credentials() -> tuple[str, str]:
    """只從使用者設定檔取 ``(key_id, secret)``；沒設定回 ``("", "")``。"""
    return _alpaca_from_config(load())


def set_alpaca_credentials(key_id: str, secret: str) -> Path:
    """驗證後寫入 ``alpaca`` 段（其他段落原樣保留），回傳設定檔路徑。

    兩個值都必須合格；任何一個不合格就拋 :class:`ValueError` 且不寫檔。
    """
    key_id_value = normalise_api_key(key_id)
    secret_value = normalise_api_key(secret)
    for value, label in ((key_id_value, "Alpaca Key ID"), (secret_value, "Alpaca Secret")):
        problem = validate_alpaca_value(value, label=label)
        if problem:
            raise ValueError(problem)

    cfg = load()
    section = cfg.get(_ALPACA_SECTION)
    if not isinstance(section, dict):
        section = {}
    section[_ALPACA_KEY_ID] = key_id_value
    section[_ALPACA_SECRET] = secret_value
    cfg[_ALPACA_SECTION] = section
    return save(cfg)


def clear_alpaca_credentials() -> Path:
    """刪掉 ``alpaca`` 段（其他段落與其他鍵原樣保留）。"""
    cfg = load()
    cfg.pop(_ALPACA_SECTION, None)
    return save(cfg)


def resolve_alpaca_credentials() -> tuple[str, str, str]:
    """實際要用的 ``(key_id, secret, source)``，source 為 ``"env"``/``"config"``/``"none"``。

    環境變數優先（兩個都要有值才算），其次使用者設定檔。兩者都沒有回
    ``("", "", "none")``——這是 opt-in 的正常狀態，不是錯誤。
    """
    env_key = normalise_api_key(os.environ.get(ALPACA_ENV_KEY_ID) or "")
    env_secret = normalise_api_key(os.environ.get(ALPACA_ENV_SECRET) or "")
    if env_key and env_secret:
        return env_key, env_secret, "env"

    config_key, config_secret = _alpaca_from_config(load())
    if config_key and config_secret:
        return config_key, config_secret, "config"
    return "", "", "none"


# ---------------------------------------------------------------- LLM -----
# 多供應商 LLM 設定段落：
#   {"llm": {"provider": "deepseek",
#            "providers": {"deepseek": {"api_key": "...", "base_url": "...",
#                                       "model": "deepseek-flash"}}}}
# 舊檔（只有 ``{"deepseek": {"api_key": ...}}``）不必改寫：讀取時由
# :func:`get_llm_settings` 合成 ``llm.provider = "deepseek"`` 並帶入舊金鑰。
# 為了讓既有 ``fa.data.deepseek`` 與 GUI 設定對話框仍看得到金鑰，
# :func:`set_llm_api_key` / :func:`clear_llm_api_key` 對 deepseek 會同步維護舊的
# ``deepseek.api_key``（單向鏡射，讀取時兩邊都吃）。

_LLM_SECTION = "llm"
_LLM_PROVIDER = "provider"
_LLM_PROVIDERS = "providers"
_LLM_API_KEY = "api_key"
_LLM_BASE_URL = "base_url"
_LLM_MODEL = "model"
_LLM_FIELDS = (_LLM_API_KEY, _LLM_BASE_URL, _LLM_MODEL)
_DEFAULT_LLM_PROVIDER = "deepseek"

# 新式金鑰的粗略檢查（真正的規則由服務端決定）。
_LLM_KEY_MIN_CHARS = 8
_LLM_KEY_MAX_CHARS = 400


def _llm_id(provider_id: str) -> str:
    """供應商 id 的正規形式（小寫、去空白）；空值直接拒絕。"""
    key = provider_id.strip().lower() if isinstance(provider_id, str) else ""
    if not key:
        raise ValueError("供應商 id 不能為空")
    return key


def _llm_preset(provider_id: str):
    """延遲載入 preset（避免 fa.config ↔ fa.llm 的 import 循環）。"""
    from fa.llm.registry import get_preset

    return get_preset(provider_id)


def _llm_entry(cfg: dict, provider_id: str) -> dict | None:
    """取 ``llm.providers.<id>`` 這個 dict；不存在或型別不對回 ``None``。"""
    section = cfg.get(_LLM_SECTION)
    if not isinstance(section, dict):
        return None
    providers = section.get(_LLM_PROVIDERS)
    if not isinstance(providers, dict):
        return None
    entry = providers.get(provider_id)
    return entry if isinstance(entry, dict) else None


def _llm_entry_for_write(cfg: dict, provider_id: str) -> dict:
    """取得可寫入的 ``llm.providers.<id>``，必要時把整條路徑補成 dict。"""
    section = cfg.get(_LLM_SECTION)
    if not isinstance(section, dict):
        section = {}
    providers = section.get(_LLM_PROVIDERS)
    if not isinstance(providers, dict):
        providers = {}
    entry = providers.get(provider_id)
    if not isinstance(entry, dict):
        entry = {}
    providers[provider_id] = entry
    section[_LLM_PROVIDERS] = providers
    cfg[_LLM_SECTION] = section
    return entry


def _prune_llm(cfg: dict, provider_id: str) -> None:
    """移除空白的 provider 條目／providers 段；``provider`` 鍵保留。"""
    section = cfg.get(_LLM_SECTION)
    if not isinstance(section, dict):
        return
    providers = section.get(_LLM_PROVIDERS)
    if not isinstance(providers, dict):
        return

    entry = providers.get(provider_id)
    if isinstance(entry, dict):
        for field in _LLM_FIELDS:
            if not _clean_path(entry.get(field)):
                entry.pop(field, None)
        if not entry:
            providers.pop(provider_id, None)

    if not providers:
        section.pop(_LLM_PROVIDERS, None)
    if not section:
        cfg.pop(_LLM_SECTION, None)


def _llm_settings_from_config(cfg: dict) -> dict:
    """把設定 dict 正規化成 ``{provider, providers}``（不改動傳入的 dict）。"""
    section = cfg.get(_LLM_SECTION)
    raw = section if isinstance(section, dict) else {}

    provider = _clean_path(raw.get(_LLM_PROVIDER)).lower() or _DEFAULT_LLM_PROVIDER

    providers: dict[str, dict] = {}
    raw_providers = raw.get(_LLM_PROVIDERS)
    if isinstance(raw_providers, dict):
        for name, entry in raw_providers.items():
            if not isinstance(name, str) or not name.strip():
                continue
            if not isinstance(entry, dict):
                continue
            providers[name.strip().lower()] = {
                _LLM_API_KEY: normalise_api_key(entry.get(_LLM_API_KEY)),
                _LLM_BASE_URL: _clean_path(entry.get(_LLM_BASE_URL)),
                _LLM_MODEL: _clean_path(entry.get(_LLM_MODEL)),
            }

    # 舊檔遷移（只在完全沒有 llm 段時合成，且不寫回檔案）。
    legacy_key = _api_key_from_config(cfg)
    if not raw and legacy_key:
        provider = _DEFAULT_LLM_PROVIDER
        providers.setdefault(
            _DEFAULT_LLM_PROVIDER,
            {_LLM_API_KEY: "", _LLM_BASE_URL: "", _LLM_MODEL: ""},
        )
        providers[_DEFAULT_LLM_PROVIDER][_LLM_API_KEY] = legacy_key

    return {"provider": provider, "providers": providers}


def get_llm_settings() -> dict:
    """目前的多供應商設定：``{"provider": str, "providers": {id: {...}}}``。

    只讀使用者設定檔（不看環境變數；金鑰的環境變數覆寫由
    :func:`resolve_llm_api_key` 負責）。每個 provider 條目固定有
    ``api_key`` / ``base_url`` / ``model`` 三個字串鍵，缺的給空字串。

    舊檔相容：設定檔只有 ``deepseek.api_key`` 而沒有 ``llm`` 段時，這裡在
    **讀取時**合成 ``provider="deepseek"`` 並帶入該金鑰，不寫入檔案。
    """
    return _llm_settings_from_config(load())


def active_llm_provider() -> str:
    """目前選用的供應商 id（``llm.provider``；預設 ``"deepseek"``）。"""
    return get_llm_settings()["provider"]


def set_llm_provider(provider_id: str) -> Path:
    """把 ``llm.provider`` 設成 ``provider_id``（未知 id 拋 :class:`ValueError`）。"""
    key = _llm_id(provider_id)
    _llm_preset(key)  # 未知 id 在這裡拋，不寫壞值

    cfg = load()
    section = cfg.get(_LLM_SECTION)
    if not isinstance(section, dict):
        section = {}
    section[_LLM_PROVIDER] = key
    cfg[_LLM_SECTION] = section
    return save(cfg)


def get_llm_provider_settings(provider_id: str) -> dict:
    """單一供應商的設定：``{"api_key": str, "base_url": str, "model": str}``。

    ``api_key`` 是**明文**（只給內部客戶端用；GUI 請用
    :func:`masked_llm_key`）。deepseek 條目缺金鑰時退回舊的
    ``deepseek.api_key``，讓只升級一半的設定檔仍能運作。
    """
    key = _llm_id(provider_id)
    cfg = load()
    entry = _llm_entry(cfg, key) or {}
    settings = {
        _LLM_API_KEY: normalise_api_key(entry.get(_LLM_API_KEY)),
        _LLM_BASE_URL: _clean_path(entry.get(_LLM_BASE_URL)),
        _LLM_MODEL: _clean_path(entry.get(_LLM_MODEL)),
    }
    if key == _KEY_SECTION and not settings[_LLM_API_KEY]:
        settings[_LLM_API_KEY] = _api_key_from_config(cfg)
    return settings


def masked_llm_key(provider_id: str) -> str:
    """給 GUI 顯示的遮蔽金鑰（含環境變數覆寫）；沒設定回 ``（未設定）``。"""
    key, _source = resolve_llm_api_key(provider_id)
    return masked_key(key)


def set_llm_api_key(provider_id: str, raw: str) -> Path:
    """驗證後寫入 ``llm.providers.<id>.api_key``；deepseek 同步舊欄位。

    不合格時 :func:`validate_llm_api_key` 的訊息以 :class:`ValueError` 拋出，
    且不寫檔（既有設定不會被壞值蓋掉）。
    """
    key = _llm_id(provider_id)
    value = normalise_api_key(raw)
    problem = validate_llm_api_key(key, value)
    if problem:
        raise ValueError(problem)

    cfg = load()
    entry = _llm_entry_for_write(cfg, key)
    entry[_LLM_API_KEY] = value

    if key == _KEY_SECTION:
        section = cfg.get(_KEY_SECTION)
        if not isinstance(section, dict):
            section = {}
        section[_KEY_FIELD] = value
        cfg[_KEY_SECTION] = section
    return save(cfg)


def clear_llm_api_key(provider_id: str) -> Path:
    """刪掉該供應商的金鑰（其他欄位與其他供應商原樣保留）。"""
    key = _llm_id(provider_id)
    cfg = load()
    entry = _llm_entry(cfg, key)
    if entry is not None:
        entry.pop(_LLM_API_KEY, None)

    if key == _KEY_SECTION:
        legacy = cfg.get(_KEY_SECTION)
        if isinstance(legacy, dict):
            legacy.pop(_KEY_FIELD, None)
            if not legacy:
                cfg.pop(_KEY_SECTION, None)

    _prune_llm(cfg, key)
    return save(cfg)


def set_llm_model(provider_id: str, model: str) -> Path:
    """設定 ``llm.providers.<id>.model``；傳空字串等於刪掉該鍵（回到 preset 預設）。"""
    key = _llm_id(provider_id)
    value = _clean_path(model)
    cfg = load()
    entry = _llm_entry_for_write(cfg, key)
    if value:
        entry[_LLM_MODEL] = value
    else:
        entry.pop(_LLM_MODEL, None)
    _prune_llm(cfg, key)
    return save(cfg)


def set_llm_base_url(provider_id: str, url: str) -> Path:
    """設定 ``llm.providers.<id>.base_url``；傳空字串等於刪掉該鍵（回到 preset）。"""
    key = _llm_id(provider_id)
    value = _clean_path(url)
    cfg = load()
    entry = _llm_entry_for_write(cfg, key)
    if value:
        entry[_LLM_BASE_URL] = value
    else:
        entry.pop(_LLM_BASE_URL, None)
    _prune_llm(cfg, key)
    return save(cfg)


def _llm_env_key_name(provider_id: str) -> str:
    """``glm`` → ``FA_GLM_API_KEY``；``foo-bar`` → ``FA_FOO_BAR_API_KEY``。"""
    return f"FA_{provider_id.upper().replace('-', '_')}_API_KEY"


def resolve_llm_api_key(provider_id: str) -> tuple[str | None, str]:
    """實際要用的金鑰與來源：``(key, "env"|"config"|"none")``。

    優先序：``FA_<ID>_API_KEY`` → （僅 deepseek）舊的
    ``FA_DEEPSEEK_API_KEY`` / ``DEEPSEEK_API_KEY`` → 使用者設定檔。
    回傳的 key 一律正規化過，可直接放進 ``Authorization``。
    """
    key = _llm_id(provider_id)

    value = normalise_api_key(os.environ.get(_llm_env_key_name(key)) or "")
    if value:
        return value, "env"

    if key == _KEY_SECTION:
        for name in ENV_KEYS:
            value = normalise_api_key(os.environ.get(name) or "")
            if value:
                return value, "env"

    settings = get_llm_provider_settings(key)
    if settings[_LLM_API_KEY]:
        return settings[_LLM_API_KEY], "config"

    return None, "none"


def validate_llm_api_key(provider_id: str, raw: str) -> str | None:
    """檢查某供應商的金鑰；合格回 ``None``，否則回繁體中文錯誤訊息。

    驗證前先 :func:`normalise_api_key`（前後空白、成對引號、零寬字元不算錯）。
    規則：不可為空、不可含空白、長度 8..400；只有 preset 宣告
    ``key_prefix_ok`` 時才檢查前綴（GLM 與 Gemini 不套 ``sk-`` 規則）。
    未知 id 由 :func:`fa.llm.registry.get_preset` 拋 :class:`ValueError`。
    """
    key = _llm_id(provider_id)
    preset = _llm_preset(key)
    value = normalise_api_key(raw)

    if not value:
        return f"{preset.label} 的 API key 是空的，請輸入金鑰。"
    if any(char.isspace() for char in value):
        return "金鑰中間不能有空白或換行，請確認只貼了金鑰本身。"
    if len(value) < _LLM_KEY_MIN_CHARS:
        return (f"金鑰長度只有 {len(value)} 字元，短於 {_LLM_KEY_MIN_CHARS} 字元，"
                "請確認沒有漏貼。")
    if len(value) > _LLM_KEY_MAX_CHARS:
        return (f"金鑰長度 {len(value)} 字元，超過上限 {_LLM_KEY_MAX_CHARS} 字元，"
                "請確認沒有多貼。")

    prefix = preset.key_prefix_ok
    if prefix and not value.startswith(prefix):
        return f"{preset.label} 的金鑰必須以 {prefix} 開頭，請確認沒有貼到別的東西。"
    return None


# ---------------------------------------------------------------- 顯示 -----

def masked_key(key: str | None) -> str:
    """給人看的遮蔽版本：``前 3 字元 + •••••• + 後 4 字元``。

    沒設定（``None`` / 空字串）回 ``（未設定）``。太短的值（< 7 字元）整段遮掉，
    避免前綴與後綴重疊、反而把整個字串印出來。
    """
    text = normalise_api_key(key) if isinstance(key, str) else ""
    if not text:
        return _UNSET_LABEL
    if len(text) < 7:
        return _MASK
    return f"{text[:3]}{_MASK}{text[-4:]}"


def source_label(source: str) -> str:
    """把 :func:`resolve_api_key` 的來源標籤轉成繁體中文說明。"""
    if source == "env":
        return "環境變數（FA_DEEPSEEK_API_KEY）"
    if source == "config":
        return "使用者設定檔"
    return "未設定"


def legacy_key_hint() -> str | None:
    """舊 ``api_key.txt`` 還在的話回它的絕對路徑字串，否則 ``None``。

    只看檔案在不在，**不會讀內容**：舊格式已經停用，這個路徑純粹是拿來提示
    使用者「請用 ``--set`` 重新輸入一次」。
    """
    path = PROJECT_ROOT / _LEGACY_KEY_FILE_NAME
    try:
        if path.is_file():
            return str(path)
    except OSError as exc:  # 路徑本身有問題就當作沒有
        log.debug("無法檢查舊金鑰檔 %s：%s", path, type(exc).__name__)
    return None


__all__ = [
    "ALPACA_ENV_KEY_ID",
    "ALPACA_ENV_SECRET",
    "CONFIG_VERSION",
    "ENV_KEYS",
    "active_llm_provider",
    "clear_alpaca_credentials",
    "clear_api_key",
    "clear_llm_api_key",
    "config_dir",
    "config_path",
    "get_alpaca_credentials",
    "get_api_key",
    "get_llm_provider_settings",
    "get_llm_settings",
    "get_trend_label_paths",
    "legacy_key_hint",
    "load",
    "masked_key",
    "masked_llm_key",
    "normalise_api_key",
    "resolve_alpaca_credentials",
    "resolve_api_key",
    "resolve_llm_api_key",
    "resolve_trend_label_paths",
    "save",
    "set_alpaca_credentials",
    "set_api_key",
    "set_llm_api_key",
    "set_llm_base_url",
    "set_llm_model",
    "set_llm_provider",
    "set_trend_label_paths",
    "source_label",
    "validate_alpaca_value",
    "validate_api_key",
    "validate_llm_api_key",
]
