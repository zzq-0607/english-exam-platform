"""从在线词典批量构建静态中文词库。

背景：本地手写词库只有 540 条，「be/to/of/with/see/year」这类最基础的词都查不到，
属于不能接受的缺陷。手写词表永远追不上英文常用词，因此改为：
  1. 准备一份高频词表（基础高频词 + 真卷实际出现的词）；
  2. 批量向在线英汉词典拉取「词性 + 中文释义 + 音标」；
  3. 生成静态词库文件随项目一起发布，运行时零联网也能查。

构建结果写入 parsers/lexicon.json。脚本可重复运行，支持断点续传。
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import time
from pathlib import Path

import urllib.error
import urllib.parse
import urllib.request

BASE = Path(__file__).resolve().parent
LEXICON = BASE / "lexicon.json"
BASIC_LIST = BASE / "wordlist_basic.txt"
CACHE = BASE / ".lexicon_cache.json"

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def _get(url: str, timeout: float = 12.0) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def fetch_youdao(word: str) -> dict | None:
    """拉取有道英汉词典：词性释义 + 音标。"""
    try:
        d = _get(f"https://dict.youdao.com/jsonapi?q={urllib.parse.quote(word)}")
    except Exception:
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
    return {"meaning": meaning[:220], "phonetic": phonetic}


def fetch_dictionaryapi(word: str) -> dict | None:
    """备用源：dictionaryapi.dev（英文释义 + 发音音频）。"""
    try:
        d = _get(f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(word)}")
    except Exception:
        return None
    if not isinstance(d, list) or not d:
        return None
    e = d[0]
    phonetic = e.get("phonetic") or ""
    audio = ""
    meanings = []
    for m in e.get("meanings", [])[:3]:
        for de in m.get("definitions", [])[:1]:
            meanings.append(f"{m.get('partOfSpeech','')}. {de.get('definition','')}")
    for ph in e.get("phonetics", []):
        if ph.get("audio") and not audio:
            audio = ph["audio"]
    if not meanings:
        return None
    return {"meaning": " ".join(meanings)[:220], "phonetic": phonetic, "audio": audio}


def build(words: list[str], workers: int = 6) -> dict:
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo = [w for w in words if w not in cache]
    print(f"待构建 {len(todo)} 词（已有缓存 {len(cache)}）", flush=True)
    done = 0
    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(fetch_youdao, w): w for w in todo}
            for fut in concurrent.futures.as_completed(futs):
                w = futs[fut]
                try:
                    r = fut.result()
                except Exception:
                    r = None
                if r:
                    cache[w] = r
                done += 1
                if done % 50 == 0:
                    print(f"  {done}/{len(todo)} 已处理，成功 {len(cache)}", flush=True)
                    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
                time.sleep(0.02)
    CACHE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return cache


def main():
    words = set()
    if BASIC_LIST.exists():
        words.update(x.strip().lower() for x in BASIC_LIST.read_text(encoding="utf-8").split() if x.strip())
    extra = BASE.parent / "fixtures"
    if extra.exists():
        sys.path.insert(0, str(BASE.parent))
        try:
            from parsers import clean_text, extract_text
            for pdf in extra.glob("*.pdf"):
                t = clean_text(extract_text(pdf))
                for w in re.findall(r"[A-Za-z][A-Za-z'-]{1,}", t):
                    words.add(w.lower())
        except Exception as e:
            print("真题取词失败（可忽略）:", e)
    words = sorted(words)
    print(f"总词数 {len(words)}")
    cache = build(words)
    out = {w: v for w, v in cache.items() if v.get("meaning")}
    LEXICON.write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"完成：{len(out)} 词写入 {LEXICON.name}")


if __name__ == "__main__":
    main()
