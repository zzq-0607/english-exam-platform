"""在线英汉词典兜底。

本地静态词库（lexicon.json）覆盖基础常用词与真题词汇，但生僻词、
专业术语、专有名词仍会查不到。此时向在线词典请求「词性 + 中文释义 + 音标」，
结果写入本地缓存，之后同样走本地，命中即返回，不再联网。

设计约束：
- 任何网络异常都必须静默吞掉，调用方据此回退到「未收录」；
- 超时短（默认 6 秒），不能拖慢讲评页点词交互；
- 缓存写入用「临时文件 + 原子替换」，避免并发请求写坏 JSON。
"""

from __future__ import annotations

import json
import os
import threading
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_FILE = ROOT / "data" / "word_cache.json"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
_lock = threading.Lock()

# 有道这些词太常见，直接本地命中，不值得走网络
_BLOCKLIST = {"the", "a", "an", "and", "or", "but", "if", "of", "to", "in", "is", "it"}


def _load_cache() -> dict:
    try:
        if CACHE_FILE.exists():
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _save_cache(cache: dict) -> None:
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, CACHE_FILE)
    except Exception:
        pass


def _get_json(url: str, timeout: float) -> dict | list | None:
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "ignore"))
    except Exception:
        return None


def _from_youdao(word: str, timeout: float) -> dict | None:
    d = _get_json(f"https://dict.youdao.com/jsonapi?q={urllib.parse.quote(word)}", timeout)
    if not isinstance(d, dict):
        return None
    meaning = ""
    try:
        for w in d.get("ec", {}).get("word", []):
            for trs in w.get("trs", []):
                for tr in trs.get("tr", []):
                    for line in (tr.get("l") or {}).get("i", []):
                        line = str(line).strip()
                        if line:
                            meaning += ("；" if meaning else "") + line
    except Exception:
        pass
    if not meaning:
        try:
            for e in d.get("web_trans", {}).get("web-translation", []):
                for t in e.get("trans", []):
                    v = str(t.get("value", "")).strip()
                    if v:
                        meaning += ("；" if meaning else "") + v
                if meaning:
                    break
        except Exception:
            pass
    phonetic = ""
    try:
        sw = d.get("simple", {}).get("word", [])
        if sw:
            phonetic = sw[0].get("usphone") or sw[0].get("ukphone") or ""
    except Exception:
        pass
    if not meaning:
        return None
    return {"meaning": meaning[:240], "phonetic": phonetic}


def _from_dictionaryapi(word: str, timeout: float) -> dict | None:
    """备用源：无中文释义时给英文释义 + 发音音频。"""
    d = _get_json(f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(word)}", timeout)
    if not isinstance(d, list) or not d:
        return None
    e = d[0]
    phonetic = e.get("phonetic") or ""
    audio = ""
    parts = []
    for m in e.get("meanings", [])[:3]:
        for de in m.get("definitions", [])[:1]:
            parts.append(f"{m.get('partOfSpeech','')}. {de.get('definition','')}")
    for ph in e.get("phonetics", []):
        if ph.get("audio") and not audio:
            audio = ph["audio"]
    if not parts:
        return None
    return {"meaning": " ".join(parts)[:240], "phonetic": phonetic, "audio": audio}


def lookup(word: str, timeout: float = 6.0) -> dict | None:
    """查在线词典。命中返回 {meaning, phonetic, audio?}，未命中返回 None。"""
    w = (word or "").strip().strip(".,!?;:\"()[]").lower()
    if not w or len(w) > 40 or w in _BLOCKLIST:
        return None

    with _lock:
        cache = _load_cache()
    hit = cache.get(w)
    if hit:
        return hit

    res = _from_youdao(w, timeout)
    if not res:
        res = _from_dictionaryapi(w, timeout)
    if not res:
        return None

    with _lock:
        cache = _load_cache()
        cache[w] = res
        _save_cache(cache)
    return res
