"""英译中翻译（用于讲评页的"大意/题意"维度）。

为什么需要它：
老师讲评时，学生看到的是英文题干。"大意"这一栏如果给英文原文等于没讲，
必须给中文。系统里没有配置 AI，所以这里走**免费在线翻译 + 本地缓存**，
并用本地词库做逐词降级，保证任何网络状况下都有中文输出。

翻译源按顺序尝试：
    1. MyMemory（免费、无需 key、返回质量好）
    2. Bing 网页翻译（备用）
    3. 本地词库逐词直译（完全离线兜底）

所有结果都落盘缓存，同一句话只翻译一次。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

DATA_DIR = Path(os.environ.get("EE_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data")))
CACHE_FILE = DATA_DIR / "translate_cache.json"

_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}

_lock = threading.Lock()
_cache: dict[str, str] = {}
_loaded = False

# 单词最长多少字符就放弃整句翻译（长文本翻译质量差且慢）
_MAX_LEN = 400


def _load_cache() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        if CACHE_FILE.exists():
            data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _cache.update({k: v for k, v in data.items() if isinstance(v, str) and v})
    except Exception:
        pass


def _save_cache() -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_cache, ensure_ascii=False, indent=0), encoding="utf-8")
        tmp.replace(CACHE_FILE)
    except Exception:
        pass


def _key(text: str) -> str:
    return " ".join(text.split()).lower()


# --------------------------------------------------------------------------
# 在线翻译
# --------------------------------------------------------------------------
def _mymemory(text: str, timeout: float = 12.0) -> str | None:
    try:
        url = (
            "https://api.mymemory.translated.net/get?q="
            + urllib.parse.quote(text)
            + "&langpair=en|zh-CN"
        )
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        if data.get("quotaFinished"):
            return None
        out = (data.get("responseData") or {}).get("translatedText") or ""
        out = out.strip()
        if not out or "MYMEMORY WARNING" in out.upper():
            return None
        return out
    except Exception:
        return None


def _bing(text: str, timeout: float = 12.0) -> str | None:
    """Bing 网页翻译的 GET 接口（备用源）。"""
    try:
        url = (
            "https://www.bing.com/ttranslatev3?isVertical=1&IG=ABC"
            "&toLang=zh-Hans&fromLang=en&text=" + urllib.parse.quote(text)
        )
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "ignore")
        m = re.search(r'"toLanguageText":"(.*?)"', body)
        if not m:
            return None
        out = m.group(1).encode("utf-8").decode("unicode_escape").strip()
        return out or None
    except Exception:
        return None


# --------------------------------------------------------------------------
# 本地词典逐词降级
# --------------------------------------------------------------------------
_POS_PREFIX = re.compile(
    r"^(n|v|vt|vi|adj|adv|prep|conj|pron|num|art|int|abbr|link)\s*\.?\s*", re.I
)


def _fallback(text: str) -> str:
    """完全离线时的兜底：逐词查本地词库拼出中文。

    质量不如整句翻译，但至少保证"大意"这一栏是中文而不是英文原文。
    """
    try:
        from parsers.dictionary import lookup as dict_lookup
    except Exception:
        return text

    parts = re.findall(r"[A-Za-z][A-Za-z'\-]*|\s+|[^\sA-Za-z]", text)
    out: list[str] = []
    for p in parts:
        if re.fullmatch(r"[A-Za-z][A-Za-z'\-]*", p):
            try:
                d = dict_lookup(p) or {}
            except Exception:
                d = {}
            meaning = (d.get("meaning") or "").strip()
            if meaning:
                # 只取第一个释义并去掉词性前缀，避免"名词：xxx；动词：yyy"太长
                meaning = re.split(r"[；;\n]", meaning)[0].strip()
                meaning = _POS_PREFIX.sub("", meaning).strip()
                if len(meaning) > 18:
                    meaning = meaning[:18]
                out.append(meaning or p)
            else:
                out.append(p)
        else:
            out.append(p)
    s = "".join(out)
    # 中文之间不留空格，英文与数字之间补一个空格
    s = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s or text


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------
def translate(text: str, force: bool = False) -> str:
    """把一段英文译成中文。失败时降级为本地词库直译。"""
    src = (text or "").strip()
    if not src:
        return ""
    if len(src) > _MAX_LEN:
        src = src[:_MAX_LEN]

    _load_cache()
    k = _key(src)
    if not force:
        with _lock:
            hit = _cache.get(k)
        if hit:
            return hit

    result = None
    for fn in (_mymemory, _bing):
        try:
            result = fn(src)
        except Exception:
            result = None
        if result:
            break
    if not result:
        result = _fallback(src)

    with _lock:
        _cache[k] = result
        if len(_cache) % 20 == 0:
            _save_cache()
    _save_cache()
    return result


def translate_many(texts: list[str]) -> list[str]:
    """批量翻译，逐条失败不影响其他条目。"""
    return [translate(t) for t in texts]


def cache_stats() -> dict:
    _load_cache()
    with _lock:
        return {"entries": len(_cache)}


if __name__ == "__main__":  # 手动自测
    for t in [
        "Who is the man?",
        "A new staff member.",
        "What does the woman want to know?",
        "Do I need a card to enter the building?",
    ]:
        print(f"{t}\n  -> {translate(t)}")
