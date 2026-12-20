"""英语长难句结构化拆解（规则驱动，零外部依赖）。

教学口径对齐：找主干 → 剔修饰 → 理功能 → 译文参考。
供讲评页「长难句」维度使用，替代原先只贴原句的做法。
"""
from __future__ import annotations

import re

# ---------------- 词表 ----------------
_RELATIVIZERS = {"that", "which", "who", "whom", "whose", "where", "when", "why"}
_SUB_CONJ = {
    "because", "although", "though", "if", "unless", "while", "since",
    "until", "till", "before", "after", "when", "where", "whether",
    "as long as", "even though", "so that", "in order that",
}
_REPORT_VERBS = {
    "announced", "said", "says", "think", "thinks", "thought", "know", "knew",
    "believe", "believed", "found", "find", "showed", "shows", "reported",
    "suggested", "agreed", "decided", "learned", "learnt", "discovered",
    "argued", "claimed", "hoped", "expected", "realized", "explained", "told",
}
_DET = {
    "the", "a", "an", "this", "that", "these", "those", "my", "his", "her",
    "its", "our", "their", "your", "some", "any", "all", "each", "every",
    "no", "one", "two", "three", "four", "five", "several", "many", "other",
    "another", "both", "either", "neither",
}
_PREP = {
    "at", "in", "on", "by", "with", "for", "from", "to", "of", "about",
    "around", "through", "during", "until", "till", "into", "onto", "over",
    "under", "between", "among", "beside", "near", "despite", "within",
    "without", "against", "across", "behind", "beyond", "including", "like",
    "off", "upon", "out", "up", "down", "as",
}
_PREP_TIME = {"at", "in", "on", "during", "until", "till", "by", "before", "after", "since", "for", "throughout"}
_PREP_PLACE = {
    "in", "on", "at", "around", "near", "beside", "between", "among", "over",
    "under", "across", "through", "into", "onto", "behind", "beyond", "within",
    "outside", "inside",
}
_PREP_MANNER = {"by", "with", "through", "like", "as", "via"}
_COORD = {"and", "but", "or", "so", "yet", "nor"}

_PREP_ALT = "|".join(sorted(_PREP, key=len, reverse=True))
_ALL_CONJ_ALT = "|".join(sorted(_RELATIVIZERS | _SUB_CONJ, key=len, reverse=True))


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _words(s: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z’'-]*", s or "")


def _nearest_noun(before: str) -> str:
    """关系词前最近的名词（跳过限定词/介词/连词），作为从句修饰对象。"""
    skip = _DET | _PREP | _COORD
    for w in reversed(_words(before)):
        lw = w.lower().strip("'’-")
        if lw in skip or len(lw) < 3:
            continue
        return w.strip("'’-")
    return ""


def _clause_end(sent: str, pos: int) -> int:
    """从 pos 起找从句结束位置：顶层逗号/句号/分号/并列连词。"""
    depth = 0
    i = pos
    while i < len(sent):
        c = sent[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth <= 0:
            if c in ",;.":
                return i
            if re.match(r"\b(?:and|but|or|so|yet)\b", sent[i:], re.I):
                # 并列连词处切分；但 and 后若直接接动词（无主语），多为并列谓语，
                # 属于同一分句，不应在此截断从句。
                after = re.match(r"\b(?:and|but|or|so|yet)\s+(\w+)", sent[i:], re.I)
                nxt = (after.group(1).lower() if after else "")
                if nxt in _DET or nxt in _words("I you he she it we they this that there") or nxt in _ALL_CONJ_ALT.split("|"):
                    return i
        i += 1
    return len(sent)


def _extract_insertions(sent: str) -> list[dict]:
    out: list[dict] = []
    for m in re.finditer(r"\([^)]*\)", sent):
        out.append({"start": m.start(), "end": m.end(),
                    "text": m.group(0).strip(), "type": "插入语", "target": ""})
    for m in re.finditer(r"[—–][^—–]+[—–]", sent):
        out.append({"start": m.start(), "end": m.end(),
                    "text": m.group(0).strip(), "type": "补充说明", "target": ""})
    return out


def _extract_clauses(sent: str) -> list[dict]:
    """识别定语从句 / 宾语从句 / 状语从句。"""
    out: list[dict] = []
    pat = re.compile(r"\b(" + _ALL_CONJ_ALT + r")\b", re.I)
    for m in pat.finditer(sent):
        start = m.start()
        end = _clause_end(sent, m.end())
        seg = _norm(sent[start:end])
        if len(seg) < 6:
            continue
        w = m.group(1).lower()
        before = sent[:start]
        if w in _RELATIVIZERS:
            if re.search(r"\b(?:" + "|".join(_REPORT_VERBS) + r")\b", before, re.I):
                typ, target = "宾语从句", ""
            else:
                typ, target = "定语从句", _nearest_noun(before)
        else:
            typ, target = "状语从句", ""
        out.append({"start": start, "end": end, "text": seg,
                    "type": typ, "target": target})
    return out


def _extract_preps(sent: str) -> list[dict]:
    """只把句首/句末的介词短语当状语剥离；句中的介词短语留在主干里。"""
    out: list[dict] = []
    m = re.match(r"\b(?:" + _PREP_ALT + r")\b[^,;.]*", sent, re.I)
    if m and len(m.group(0).strip()) >= 4:
        head = re.match(r"\b(\w+)\b", m.group(0)).group(1).lower()
        seg_s = m.group(0).lower()
        # "At about 1/7 of an acre" 这类面积/比例短语不是时间
        area = bool(re.search(r"\b(acre|acreage|mile|kilomet|metre|meter|foot|feet|inch|hectare|square|percent|%|\d+/\d+)\b", seg_s))
        typ = ("状语" if area else
               "时间状语" if head in _PREP_TIME else
               "地点/范围状语" if head in _PREP_PLACE else
               "方式状语" if head in _PREP_MANNER else "状语")
        out.append({"start": m.start(), "end": m.end(),
                    "text": _norm(m.group(0)), "type": typ, "target": ""})
    m2 = re.search(r",\s*(\b(?:" + _PREP_ALT + r")\b[^,;.]*)$", sent, re.I)
    if m2 and len(m2.group(1).strip()) >= 4:
        head = re.match(r"\b(\w+)\b", m2.group(1)).group(1).lower()
        typ = ("施动者/方式状语" if head == "by" else
               "伴随状语" if head == "with" else
               "时间状语" if head in _PREP_TIME else "状语")
        out.append({"start": m2.start(1), "end": m2.end(1),
                    "text": _norm(m2.group(1)), "type": typ, "target": ""})
    return out


def _extract_participles(sent: str, occupied: list[dict]) -> list[dict]:
    """识别逗号后的现在分词短语作状语（避免把并列谓语误判）。"""
    out: list[dict] = []
    for m in re.finditer(r",\s+(\w+ing)\b[^,;.]*", sent, re.I):
        if any(m.start(1) < s["end"] and m.end() > s["start"] for s in occupied):
            continue
        seg = _norm(m.group(1) + sent[m.end(1):m.end()])
        if len(seg) < 6:
            continue
        out.append({"start": m.start(1), "end": m.end(),
                    "text": seg, "type": "现在分词短语作状语", "target": ""})
    return out


def _dedupe(spans: list[dict]) -> list[dict]:
    """去重叠：位置冲突时保留更长、更具体的成分。"""
    spans = sorted(spans, key=lambda s: (s["start"], -(s["end"] - s["start"])))
    out: list[dict] = []
    for s in spans:
        if any(s["start"] < o["end"] and s["end"] > o["start"] for o in out):
            continue
        out.append(s)
    return out


def _build_core(sent: str, spans: list[dict]) -> str:
    """剥离修饰成分，保留主谓骨架；顺带去掉明显的复合形容词前置定语。"""
    core = sent
    for s in sorted(spans, key=lambda x: x["start"], reverse=True):
        core = core[:s["start"]] + " " + core[s["end"]:]
    core = _norm(core)
    # 去掉剥离后残留的悬空标点（逗号、句号、括号）
    core = re.sub(r"^[\s,;:.]+|[\s,;:.]+$", "", core)
    # 去掉句首残留的并列连词（and/but），保持主干独立
    core = re.sub(r"^(?:and|but|or|so)\s+", "", core, flags=re.I)
    # 复合形容词前置定语（25-foot、burnt-out）在主干里简化掉
    core = re.sub(r"\b\w+-\w+\s+(?=[a-z])", "", core)
    # 去掉连续重复空格
    return _norm(core)


def _zh(text: str) -> str:
    """调用已有翻译缓存/服务；失败返回空串，不把英文原样塞回去。"""
    s = (text or "").strip()
    if not s:
        return ""
    if re.search(r"[\u4e00-\u9fff]", s) and not re.search(r"[A-Za-z]{4,}", s):
        return s
    try:
        from parsers.translate import translate as _tr
        out = (_tr(s) or "").strip()
    except Exception:
        out = ""
    return out if out and out != s else ""


def _function_note(q: dict | None, mods: list[dict], core: str) -> str:
    """说明修饰成分与本题答案的关联，给出可执行的解题动作。"""
    if not q:
        return "先抓主干确认句子框架，再逐层剥离修饰定位细节信息。"
    letter = ""
    opt = ""
    try:
        from parsers.commentary import _answer_letter, _option_text
        letter = _answer_letter(q)
        opt = _option_text(q, letter)
    except Exception:
        pass
    # 正确选项关键词是否落在某个从句/修饰里
    hit = None
    if opt:
        keys = [w.lower().strip(".,") for w in _words(opt) if len(w) >= 4]
        for m in mods:
            low = m["text"].lower()
            if any(k in low for k in keys):
                hit = m
                break
    if hit:
        return (f"「{hit['text']}」正是本题考查的细节（{hit['type']}"
                f"{'，修饰 ' + hit['target'] if hit['target'] else ''}）——"
                f"从句/修饰修饰谁，答案就落在谁身上，定位到这一层即可锁定 {letter}。")
    clause = next((m for m in mods if m["type"] in ("定语从句", "宾语从句")), None)
    if clause:
        return (f"先抓主干「{core}」定框架，再看「{clause['text']}」"
                f"（{clause['type']}{'，修饰 ' + clause['target'] if clause['target'] else ''}）"
                f"补充的细节；本题答案 {letter}"
                + (f"（{opt}）" if opt else "")
                + " 对应这层信息。")
    return (f"本句以并列/多层修饰为主：主干「{core}」承载核心动作，"
            f"各状语补充时间、地点、方式等细节。本题答案 {letter}"
            + (f"（{opt}）" if opt else "")
            + " 需回到对应细节处比对，而非只看主干。")


def pick_sentence(text: str) -> str:
    """从语篇/听力原文里挑出最长、最适合做长难句分析的一句（不截断）。"""
    src = (text or "").strip()
    if not src:
        return ""
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", src) if s.strip()]
    if not sents:
        return ""
    # 优先选 90~400 字符、含从句/分句标记的长句
    def score(s: str) -> tuple[int, int]:
        bonus = 2 if re.search(r"\b(?:that|which|who|because|although|while|until|as)\b", s, re.I) else 0
        bonus += 1 if re.search(r",", s) else 0
        return (min(len(s), 400) + bonus * 40, len(s))
    best = max(sents, key=score)
    return _norm(best)


def analyze(sent: str, q: dict | None = None) -> str:
    """把英文长句拆成：找主干 / 剔修饰 / 理功能 / 译文参考。"""
    sent = _norm(sent)
    if not sent:
        return ""
    insertions = _extract_insertions(sent)
    clauses = _extract_clauses(sent)
    preps = _extract_preps(sent)
    parts = _dedupe(insertions + clauses + preps)
    parts = _dedupe(parts + _extract_participles(sent, parts))
    core = _build_core(sent, parts)
    if not core or len(core) < 8:
        core = sent

    mods: list[str] = []
    for m in parts:
        tail = f"，修饰 {m['target']}" if m["target"] else ""
        mods.append(f"{m['text']}（{m['type']}{tail}）")

    # 并列句优化：主干过长时只保留第一组主谓，其余并列谓语移入「剔修饰」
    shown_core = core
    if len(core) > 110 and re.search(r",\s*(?:and\s+)?\w+\s+(?:\w+\s+){0,2}(?:[a-z]+ing|\w+ed|\w+s\b)", core):
        first = re.split(r",\s*", core)[0].strip()
        if len(first) >= 12 and len(first) < len(core):
            shown_core = first
            rest = core[len(first):].strip(" ,")
            if rest:
                mods.append(f"{rest}（并列谓语/并列成分，与主干并列）")

    core_zh = _zh(shown_core)
    full_zh = _zh(sent)
    lines = [
        "【长难句讲评 · 找主干 → 剔修饰 → 理逻辑】",
        sent,
        "",
        f"· 找主干：{shown_core}" + (f"（{core_zh}）" if core_zh else ""),
        "· 剔修饰：" + ("；".join(mods) if mods else "本句无明显剥离成分，主干即全句"),
        f"· 理功能：{_function_note(q, parts, shown_core)}",
    ]
    if full_zh:
        lines.append(f"· 译文参考：{full_zh}")
    return "\n".join(lines)


def collect_texts(q: dict) -> list[str]:
    """预翻译用：本句与主干，供并发预热缓存。"""
    sent = pick_sentence((q.get("passage") or "").strip() or (q.get("transcript") or "").strip())
    if not sent:
        return []
    parts = _dedupe(_extract_insertions(sent) + _extract_clauses(sent) + _extract_preps(sent))
    core = _build_core(sent, parts)
    return [t for t in (sent, core) if t and len(t) <= 300]
