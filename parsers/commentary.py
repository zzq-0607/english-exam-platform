"""讲评文案生成：依据句定位 + 逐题讲解。

早期版本的「思路点拨」是一句放之四海皆准的模板（"本题考查 XXX 能力。建议先定位题干
关键词…"），全卷几十题一字不差，等于没讲评；「原文依据」更糟——直接截取语篇开头 60
个字符，既不是依据句，还会把"多余的。"这种说明残句一并带进去。

这里改成从题目自身出发：
1. 依据句：听力题到听力原文里找，阅读题到语篇里找，填空题找空号所在句；
2. 思路点拨：把「题型特点 + 题干关键词 + 依据句 + 正确选项」串成一段能直接讲的话；
3. 考点标签：从题型 + 本题实际特征推导，不再只有"语境理解"这种空话。
"""

from __future__ import annotations

import re

TYPE_CN = {
    "listening": "听力",
    "reading": "阅读理解",
    "cloze": "完形填空",
    "seven_choose_five": "七选五",
    "fill": "语法填空",
    "writing": "写作",
    "translation": "翻译",
    "choice": "单项选择",
    "other": "语言运用",
}

# 提问句里高频、不构成定位信息的词
_STOP = {
    "what", "why", "how", "who", "when", "where", "which", "whose", "whom",
    "is", "are", "was", "were", "am", "be", "been", "being", "do", "does",
    "did", "will", "would", "shall", "should", "can", "could", "may",
    "might", "must", "have", "has", "had", "the", "a", "an", "of", "to",
    "in", "on", "at", "for", "with", "and", "or", "but", "that", "this",
    "these", "those", "it", "he", "she", "they", "we", "you", "your",
    "our", "their", "his", "her", "its", "there", "not", "no", "yes", "if",
    "as", "so", "than", "then", "man", "woman", "men", "women", "boy",
    "girl", "person", "people", "speaker", "conversation", "talk",
    "talking", "discuss", "discussed", "ask", "asked", "say", "said",
    "thing", "things", "get", "got", "go", "goes", "went", "make", "makes",
    "made", "take", "takes", "took", "come", "comes", "came", "following",
    "according", "based", "probably", "likely", "mentioned", "happen",
    "happens", "going", "about", "from", "into", "out", "up", "down",
    "off", "over", "under", "also", "more", "most", "much", "many", "some",
    "any", "all", "each", "both", "other", "another", "such", "very",
    "really", "like", "need", "want", "know", "think", "mean", "s",
}

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_SENT_END_RE = re.compile(r"[.!?]+[\"'”’）)\]]*(?=\s|$)")
_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "st", "no", "vs", "etc", "e.g",
    "i.e", "fig", "inc", "ltd", "jr", "sr", "am", "pm", "u.s", "u.k",
    "vol", "pp",
}


def split_sentences(text: str) -> list[str]:
    """按句切分，避开缩写与小数（"A.D.220" 不能当句末）。"""
    out: list[str] = []
    start = 0
    for m in _SENT_END_RE.finditer(text or ""):
        head = text[start:m.start()]
        w = re.search(r"([A-Za-z][A-Za-z.]*)$", head)
        if w and w.group(1).lower().rstrip(".") in _ABBREV:
            continue
        seg = text[start:m.end()].strip()
        if seg:
            out.append(seg)
        start = m.end()
    rest = text[start:].strip()
    if rest:
        out.append(rest)
    return out


def _content_words(text: str) -> list[str]:
    out: list[str] = []
    for t in _WORD_RE.findall(text or ""):
        w = t.lower().strip("'’-")
        if len(w) >= 3 and w not in _STOP and w not in out:
            out.append(w)
    return out


def _trim(s: str, limit: int = 160) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip())
    if len(s) <= limit:
        return s
    return s[:limit].rstrip() + "…"


def _option_text(q: dict, letter: str) -> str:
    """取正确选项的文字（去掉 "A. " 这类前缀）。"""
    opts = q.get("options") or []
    idx = "ABCDEFGH".find((letter or "").strip().upper()[:1])
    if idx < 0 or idx >= len(opts):
        return ""
    return re.sub(r"^\s*[A-H]\s*[.．、)）]\s*", "", str(opts[idx])).strip()


def _answer_letter(q: dict) -> str:
    a = (q.get("answer") or "").strip()
    return a[:1].upper() if a and a[:1].upper() in "ABCDEFGH" else ""


def _word_meaning(word: str) -> str:
    """取一个词的中文释义（本地词典优先，取不到返回空串）。"""
    w = (word or "").strip().lower()
    if not w:
        return ""
    try:
        from .dictionary import LEXICON
    except Exception:
        return ""
    d = LEXICON.get(w)
    if not d:
        return ""
    m = str(d.get("meaning") or "")
    # 只取第一个义项，够用且不冗长
    first = m.split("；")[0].strip()
    return first


def _option_headword(text: str, prefer: set | None = None, avoid: set | None = None) -> str:
    """取选项里的实义词（用于取释义）。

    优先级：
      1. `prefer` 里的词（通常是选项最核心的名词）—— 但要避开 `avoid`（正确项也有）
      2. 不在 `avoid` 里的最后一个实义词
      3. 最后一个实义词
    这样 "A new staff member" vs "A new manager" 会取 staff/member（差异所在），
    而不是两边共有的 new。
    """
    words = _content_words(text)
    if not words:
        return ""
    if prefer:
        hit = [w for w in words if w in prefer and (not avoid or w not in avoid)]
        if hit:
            return hit[-1]
    if avoid:
        diff = [w for w in words if w not in avoid]
        if diff:
            return diff[-1]
    return words[-1]


def _option_reason(q: dict, letter: str, typ: str) -> str:
    """生成**逐选项解析**：每个选项都要说清"为什么选/为什么不选"。

    这是"详细解析"里最缺的一块。以前只有一句"其余选项与原文不符"，
    学生看完仍不知道为什么 B/C/D 错；这里对每个干扰项都指出错在哪，
    并把该词的中文释义一并给出，让学生看到"为什么这个词不对"。
    """
    opts = q.get("options") or []
    if not opts or not letter:
        return ""
    right = _option_text(q, letter)
    right_words = set(_content_words(right))
    # 上下文（用于判断"熟词生义"陷阱）
    context = " ".join(str(q.get(k) or "") for k in ("passage", "evidence", "stem"))

    lines: list[str] = []
    for i, raw in enumerate(opts):
        ch = "ABCDEFGH"[i] if i < 8 else "?"
        text = re.sub(r"^\s*[A-H]\s*[.．、)）]\s*", "", str(raw)).strip()
        if not text:
            continue
        if ch == letter:
            lines.append(f"· {ch}（{_trim(text, 60)}）—— 正确项：{_why_right(text, right_words, typ)}")
        else:
            lines.append(f"· {ch}（{_trim(text, 60)}）—— "
                         f"{_why_wrong(text, right_words, typ, context, q.get('stem') or '')}")
    return "\n".join(lines)


def _why_right(text: str, right_words: set, typ: str) -> str:
    """正确项为什么对（按题型给不同的理由）。"""
    gloss = _word_meaning(_option_headword(text, right_words))
    gloss_txt = f"{gloss}，" if gloss else ""
    if typ in ("cloze", "fill"):
        return (f"{gloss_txt}词义与上下文吻合，词性和句子成分也对得上，"
                "代进去整句通顺、逻辑成立")
    if typ == "seven_choose_five":
        return f"{gloss_txt}语义与上下文衔接，能承上启下"
    if typ == "listening":
        return f"{gloss_txt}录音里说的就是这一项，能听到对应表述"
    if typ == "reading":
        return f"{gloss_txt}原文对应的信息与这一项一致"
    return f"{gloss_txt}与原文/题干要求完全对应"


def _word_pos(word: str) -> str:
    """从词典释义推断词性：n / v / adj / adv（取不到返回空串）。"""
    m = _word_meaning(word)
    if not m:
        return ""
    head = m[:12].lower()
    if head.startswith("n."):
        return "n"
    if head.startswith("v."):
        return "v"
    if head.startswith("adj."):
        return "adj"
    if head.startswith("adv."):
        return "adv"
    return ""


def _blank_needs_pos(stem: str) -> str:
    """判断空格需要什么词性（看空格后面第一个词的词尾）。

    "The ____ that people..." → 后面是 "that"，空格要填名词（作主语）
    "a ____ card" → 后面是名词，空格要填形容词
    "to ____ him" → 后面是代词，空格要填动词
    """
    m = re.search(r"_{2,}\s*(\w+)", stem or "")
    if not m:
        return ""
    nxt = m.group(1).lower()
    if nxt in ("that", "which", "who", "whose", "when", "where"):
        return "n"       # 从句引导词后面跟的是主语/宾语 → 名词性
    if nxt in ("him", "her", "them", "us", "me", "it"):
        return "v"       # 后面跟代词 → 动词（宾语）
    if nxt in ("a", "an", "the", "his", "her", "their", "our", "my"):
        return "adj"     # 冠词/物主代词后面 → 形容词
    return ""


def _why_wrong(text: str, right_words: set, typ: str, context: str = "",
               stem: str = "") -> str:
    """干扰项错在哪（尽量指出具体问题，不说套话）。"""
    words = set(_content_words(text))
    shared = words & right_words
    # 释义取"能体现差异的那个词"：避开与正确项共有的词，
    # 优先取本项独有的中心词（staff member vs manager）
    head = _option_headword(text, prefer=words - right_words, avoid=right_words)
    if head in right_words:
        head = _option_headword(text, avoid=right_words)
    gloss = _word_meaning(head)
    gloss_txt = f"{gloss}，" if gloss else ""
    if typ in ("cloze", "fill"):
        # 词性不符是最硬的排除理由：先查词性
        need = _blank_needs_pos(stem)
        have = _word_pos(head)
        if need and have and need != have:
            pos_cn = {"n": "名词", "v": "动词", "adj": "形容词", "adv": "副词"}
            return (f"{gloss_txt}是{pos_cn.get(have, have)}，"
                    f"而此处空格需要{pos_cn.get(need, need)}，词性不符，直接排除")
        # 该词在上下文里出现过吗？出现过却仍不对，说明是近义干扰
        if shared:
            return (f"{gloss_txt}词义相关但与此处语境不符"
                    f"（与正确项共享“{'、'.join(list(shared)[:2])}”），代进去读起来别扭")
        # 与正确项完全无关：说清"这个词讲的是另一回事"，不再硬塞词典释义
        return "与本句要表达的意思对不上"
    if typ == "seven_choose_five":
        if shared:
            return (f"{gloss_txt}话题沾边但衔接不上"
                    f"（与正确项都提到“{'、'.join(list(shared)[:2])}”，容易混淆）")
        return "与本段话题无关，或逻辑方向相反"
    if typ == "listening":
        if shared:
            return (f"{gloss_txt}录音里没有这一项"
                    f"（“{'、'.join(list(shared)[:2])}”只是形近词干扰）")
        return "录音里没有出现这一信息，属于凭感觉猜的选项"
    if typ == "reading":
        if shared:
            return (f"{gloss_txt}原文没有这样说"
                    f"（与正确项共享“{'、'.join(list(shared)[:2])}”，属于同义替换干扰）")
        return "原文没有对应信息，属于无中生有"
    return "与原文/题干要求不符"


def _translate(text: str) -> str:
    """把英文译成中文。翻译服务不可用时返回空串（调用方自行降级）。"""
    src = (text or "").strip()
    if not src:
        return ""
    # 已经是中文就不用翻
    if re.search(r"[\u4e00-\u9fff]", src) and not re.search(r"[A-Za-z]{4,}", src):
        return src
    try:
        from parsers import translate as _tr
        out = (_tr.translate(src) or "").strip()
    except Exception:
        out = ""
    # 翻译失败时不要把英文原样返回（那正是用户抱怨的"大意是错的"）
    return out if out and out != src else ""


def prewarm_translations(questions: list[dict], workers: int = 8) -> None:
    """把全卷需要翻译的文本一次性并发翻好。

    逐题串行翻译会让一次解析多花好几分钟（67 题 × 每题 2 次网络请求）。
    这里先把所有待译文本收集起来并发请求，结果进 translate 模块的磁盘缓存，
    之后 build_gist 里的调用都是缓存命中，解析速度回到秒级。
    """
    texts: list[str] = []
    seen: set[str] = set()

    def _add(t: str) -> None:
        s = (t or "").strip()
        if not s or len(s) > 300:
            return
        if re.search(r"[\u4e00-\u9fff]", s) and not re.search(r"[A-Za-z]{4,}", s):
            return
        if s.lower() in seen:
            return
        seen.add(s.lower())
        texts.append(s)

    for q in questions:
        typ = q.get("type") or ""
        if typ == "writing":
            continue
        _add(q.get("stem") or "")
        letter = _answer_letter(q)
        if letter:
            _add(_option_text(q, letter))
        # 长难句的原句与主干也预热，避免解析时逐句串行翻译拖慢速度
        try:
            from parsers import syntax
            for t in syntax.collect_texts(q):
                _add(t)
        except Exception:
            pass
        # 语篇大意的开头句预热（改写为「文章大意」后新增的翻译需求）
        try:
            src = (q.get("passage") or "").strip() or (q.get("transcript") or "").strip()
            if src:
                import re as _re
                clean = _re.sub(r"␞\s*\d+\s*␞", "____", src)
                clean = _re.sub(r"_{3,}", "____", clean)
                ss = split_sentences(clean)
                picked, total = [], 0
                for s in ss:
                    if total and total + len(s) > 260:
                        break
                    picked.append(s)
                    total += len(s)
                    if len(picked) >= 3:
                        break
                if picked:
                    _add(" ".join(picked))
                for s in picked:
                    _add(s)
        except Exception:
            pass

    if not texts:
        return

    try:
        from concurrent.futures import ThreadPoolExecutor
        from parsers import translate as _tr
    except Exception:
        return

    def _one(s: str) -> None:
        try:
            _tr.translate(s)
        except Exception:
            pass

    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            list(pool.map(_one, texts))
    except Exception:
        pass


def _blank_parts(stem: str) -> tuple[str, str]:
    """把题干按空格切成前后两段。"""
    m = re.search(r"_{2,}|_{2,}\s*\([^)]{0,24}\)", stem or "")
    if not m:
        return "", ""
    return stem[: m.start()].strip(), stem[m.end():].strip()


def _hint_word(stem: str) -> str:
    """取语法填空中括号里的提示词，如 "(hold)"。"""
    m = re.search(r"\(\s*([A-Za-z][A-Za-z\- ]{1,24}?)\s*\)", stem or "")
    return m.group(1).strip() if m else ""


def _evidence_candidates(q: dict) -> tuple[list[str], list[str]]:
    """返回 (强特征词, 弱特征词)。

    强特征词来自正确答案选项——选项里的名词（"staff member"、"baby"）几乎
    一定在原文里出现过，是最可靠的定位锚点。
    弱特征词来自题干——但 "Who is the man?" 这类问句的实词在原文里
    通常根本不出现，只能当辅助，否则会把依据句引到不相干的句子。
    """
    strong = set(_content_words(_option_text(q, _answer_letter(q))))
    weak = set(_content_words(q.get("stem") or ""))
    # 题干里的疑问词、代词没有任何定位价值
    weak -= {"who", "what", "where", "when", "which", "whose", "why", "how",
             "man", "woman", "person", "thing", "does", "is", "are", "was",
             "were", "do", "did", "the", "and", "that", "this", "it"}
    return strong, weak


def find_evidence(q: dict) -> str:
    """找出这道题的原文依据句。"""
    typ = q.get("type") or ""
    qid = str(q.get("questionId") or "")

    if typ in ("cloze", "fill", "seven_choose_five"):
        passage = q.get("passage") or ""
        if passage and qid:
            # 解析层已把空号写成占位符 "␞41␞"，直接按占位符定位；
            # 兼容旧数据（裸题号）再退回正则。
            token = f"␞{qid}␞"
            pat = re.compile(rf"(?<![\d.]){re.escape(qid)}(?![\d])")
            sents = split_sentences(passage)
            for idx, s in enumerate(sents):
                has_token = token in s
                has_num = (not has_token) and bool(pat.search(s))
                if has_token or has_num:
                    if typ == "seven_choose_five":
                        # 七选五的空号夹在两句之间，取上句 + 下句作为依据
                        prev = sents[idx - 1].strip() if idx > 0 else ""
                        nxt = sents[idx + 1].strip() if idx + 1 < len(sents) else ""
                        mid = s.replace(token, "____")
                        if not has_token:
                            mid = pat.sub("____", mid)
                        mid = mid.strip()
                        parts = [p for p in (prev, mid, nxt) if p]
                        return _trim(" ".join(parts), 260)
                    # 完形/语法填空：把空号还原成空格，依据句就是学生要填的那句
                    body = s.replace(token, "____")
                    if not has_token:
                        body = pat.sub("____", body)
                    return _trim(body.strip(), 220)
        return _trim(q.get("stem") or "", 200)

    # 阅读 / 听力：按关键词在语篇里找最相关的一句
    src = (q.get("transcript") or "").strip() or (q.get("passage") or "").strip()
    if not src:
        return ""
    sents = split_sentences(src)
    if not sents:
        return ""

    strong, weak = _evidence_candidates(q)
    # 干扰项也是话题相关词，但只在强特征找不到时才启用
    distract = set()
    for o in q.get("options") or []:
        distract |= set(_content_words(re.sub(r"^\s*[A-H]\s*[.．、)）]\s*", "", str(o))))
    distract -= strong

    if not strong:
        strong = distract or weak
    else:
        strong = strong | (weak & distract)

    best, best_score = "", -1.0
    for s in sents:
        words = set(_content_words(s))
        if not words:
            continue
        # 强特征权重更高；命中强特征时，弱特征只作微调
        hit_s = len(strong & words)
        hit_w = len(weak & words)
        score = hit_s * 2.0 + hit_w * 0.5
        # 覆盖度修正：句子太短时不该赢
        score = score / (1.0 + 0.02 * max(0, len(words) - 30))
        if score > best_score:
            best, best_score = s, score

    if not best:
        return ""
    return _trim(best, 200)


def build_analysis(q: dict) -> str:
    """生成这一题的思路点拨——**每题都必须有**，且要讲清"怎么得出这个答案"。

    早期版本的问题：
      * 写作题/翻译题只有一句"审题时先圈出题眼"这种空话，等于没讲；
      * 听力题把依据句直接塞进去，但没说清"听到什么词就能锁定答案"；
      * 依据句为空时整段解析变成残句；
      * 只说"其余选项不符"，学生仍不知道为什么 B/C/D 错。
    现在按题型分别组织，每段都包含「怎么定位 → 怎么排除 → 为什么是这个答案」，
    并且**统一追加逐选项解析**（每个选项为什么对/为什么错）。
    """
    return _build_analysis_body(q) + _append_option_reason(q)


def _append_option_reason(q: dict) -> str:
    """把逐选项解析拼到解析末尾（没有选项的题型返回空串）。"""
    letter = _answer_letter(q)
    if not letter:
        return ""
    reason = _option_reason(q, letter, q.get("type") or "")
    if not reason:
        return ""
    return "\n\n【选项解析】\n" + reason


def _build_analysis_body(q: dict) -> str:
    """生成这一题的思路点拨——**每题都必须有**，且要讲清"怎么得出这个答案"。

    早期版本的问题：
      * 写作题/翻译题只有一句"审题时先圈出题眼"这种空话，等于没讲；
      * 听力题把依据句直接塞进去，但没说清"听到什么词就能锁定答案"；
      * 依据句为空时整段解析变成残句。
    现在按题型分别组织，每段都包含「怎么定位 → 怎么排除 → 为什么是这个答案」。
    """
    typ = q.get("type") or ""
    cn = TYPE_CN.get(typ, "语言运用")
    qid = str(q.get("questionId") or "")
    letter = _answer_letter(q)
    opt = _option_text(q, letter) if letter else ""
    ev = (q.get("evidence") or "").strip()
    stem = q.get("stem") or ""
    before, after = _blank_parts(stem)
    keys = _content_words(stem)[:4]
    key_txt = "、".join(keys) if keys else ""

    # ---------------- 写作：给出完整的写作思路 ----------------
    if typ == "writing":
        return _writing_analysis(q)

    # ---------------- 翻译 ----------------
    if typ == "translation":
        cn_text = _translate(stem)
        return (
            f"本题为{cn}题。翻译时先切分意群再逐句翻译，保留原句关键信息，"
            f"注意时态与主谓一致。\n"
            f"本题原句：{_trim(stem, 180)}\n"
            f"参考译文：{cn_text if cn_text else '（待翻译，可对照下方参考译文自查漏译误译）'}\n"
            f"评分看四点：关键信息是否译全、是否漏译、时态是否正确、是否通顺。"
        )

    # ---------------- 听力 ----------------
    if typ == "listening":
        strong = _content_words(_option_text(q, letter))
        kw = f"题干关键词：{key_txt}。" if key_txt else ""
        cue = ""
        if strong:
            cue = f"听到包含“{'、'.join(list(strong)[:3])}”的表述时即可锁定答案。"
        else:
            cue = "听到与选项用词高度相似的表述时即可锁定答案。"
        ev_txt = f"定位到「{_trim(ev, 90)}」即可得到答案。" if ev else "对照听力原文逐句比对即可得到答案。"
        opt_txt = f"正确答案是 {letter}（{opt}）" if letter and opt else (f"正确答案是 {letter}" if letter else "")
        others = "其余选项与原文信息不符" if letter else ""
        return (
            f"本题为听力细节题。{kw}"
            f"听录音时{ev_txt}{cue}"
            f"{opt_txt}，{others}。"
        )

    # ---------------- 阅读 ----------------
    if typ == "reading":
        strong = _content_words(_option_text(q, letter))
        kw = f"题干关键词：{key_txt}。" if key_txt else ""
        cue = ""
        if strong:
            cue = f"原文出现“{'、'.join(list(strong)[:3])}”处即为定位点。"
        else:
            cue = "回原文按题干关键词逐句扫读。"
        ev_txt = f"定位到「{_trim(ev, 110)}」" if ev else "回原文按关键词定位"
        opt_txt = f"故正确答案为 {letter}（{opt}）" if letter and opt else (f"故正确答案为 {letter}" if letter else "")
        warn = "注意选项常把原文的同义表达换掉，遇到换个说法的选项要特别小心。"
        return (
            f"本题为阅读细节题。{kw}"
            f"{ev_txt}，该句与题干问的是同一信息；{cue}"
            f"{opt_txt}。{warn}"
        )

    # ---------------- 七选五 ----------------
    if typ == "seven_choose_five":
        up = _trim(before, 90)
        down = _trim(after, 90)
        opt_txt = f"因此空格处应填能承担这一衔接功能的 {letter}（{opt}）。" if letter and opt else ""
        return (
            f"本题为七选五。第 {qid} 空要填一句承上启下的话。\n"
            f"定位方法：先读空缺处上一句「{up}」和下一句「{down}」，"
            f"确定这一段在讲什么话题、逻辑朝哪个方向走；再回选项里找语义和衔接词都对得上的那一个。\n"
            f"常见干扰项：与话题无关的选项、逻辑方向相反的选项（前后出现转折但选项无转折）。\n"
            f"{opt_txt}"
        )

    # ---------------- 完形 ----------------
    if typ == "cloze":
        hint = "、".join(_content_words(after)[:4]) or "前后文的逻辑关系"
        ev_txt = f"第 {qid} 空所在句：「{_trim(ev, 110)}」。" if ev else f"第 {qid} 空所在句需回原文定位。"
        opt_txt = f"四个选项中只有 {letter}（{opt}）在词义和搭配上都成立，故选 {letter}。" if letter and opt else ""
        return (
            f"本题为完形填空。{ev_txt}\n"
            f"判断依据：空格后的「{hint}」提示此处要填与上下文语义吻合的词；"
            f"同时要检查所填词的词性是否与句子成分吻合、是否与主谓一致。\n"
            f"{opt_txt}"
        )

    # ---------------- 语法填空 ----------------
    if typ == "fill":
        hint = _hint_word(stem)
        ev_txt = f"结合所在句「{_trim(ev, 100)}」" if ev else "结合所在句的语境与句子成分"
        ans = q.get("answer") or "（待填写）"
        if hint:
            return (
                f"本题为语法填空。第 {qid} 空的提示词是「{hint}」，考查它的词形变化与句子成分的搭配。\n"
                f"判断步骤：①看提示词判断所需词性；②{ev_txt}确定主谓关系；"
                f"③代入验证时态、语态与非谓语形式是否成立。\n"
                f"此处应填 {ans}。"
            )
        return (
            f"本题为语法填空。第 {qid} 空要{ev_txt}判断应填的词形。\n"
            f"判断步骤：①判断句子缺主语/谓语/宾语还是定语状语；②确定词性与时态；③代入检查语法是否通顺。\n"
            f"此处应填 {ans}。"
        )

    # ---------------- 单选 ----------------
    if typ == "choice":
        kw = f"题干关键词：{key_txt}。" if key_txt else ""
        ev_txt = f"判断依据见「{_trim(ev, 90)}」" if ev else "结合语法结构与固定搭配判断"
        opt_txt = f"正确答案为 {letter}（{opt}）。" if letter and opt else ""
        return (
            f"本题为单选。{kw}{ev_txt}，"
            f"逐项代入检验：主谓是否一致、时态是否呼应、搭配是否固定，"
            f"排除掉能明显读不通的选项。{opt_txt}"
        )

    # ---------------- 兜底 ----------------
    base = f"本题为{cn}题。"
    if key_txt:
        base += f"题干关键词：{key_txt}，"
    if ev:
        base += f"依据句「{_trim(ev, 100)}」，"
    ans_txt = letter or q.get("answer") or "（待填写）"
    base += f"正确答案为 {ans_txt}" + (f"（{opt}）" if opt else "") + "。"
    return base
_WRITING_ADV = {
    # 应用文（ Opinion 栏目、书信、演讲稿等）
    "opinion": {
        "outline": (
            "开头段（点题）：一句话说明本文将就三个要素排出重要性并给出理由；\n"
            "主体段（分层论证）：按重要性从高到低分别展开，每个要素配一个具体理由"
            "（如对学习效率、身体状态、社交网络的影响），可用具体例子支撑；\n"
            "结尾段（总结重申）：明确自己的排序并呼应开头。"
        ),
        "words": [
            ("prioritize", "确定优先次序；把…置于优先位置"),
            ("rank", "给…排名次"),
            ("essential", "必不可少的；极其重要的"),
            ("crucial", "至关重要的"),
            ("significant", "重要的；有重大意义的"),
            ("benefit", "好处；使受益"),
            ("enhance", "提高；增强"),
            ("foster", "培养；促进"),
            ("maintain", "维持；保持"),
            ("balance", "使平衡；平衡"),
            ("contribute to", "有助于；促成"),
            ("account for", "解释；占（比例）"),
        ],
        "patterns": [
            "There is no doubt that … among the three factors.（毫无疑问…是三者之一）",
            "What matters most to us is …（对我们而言最重要的是…）",
            "It is widely accepted that …（人们普遍认为…）",
            "Not only does … contribute to …, but it also …（不仅…而且…）",
            "That is why I would rank … as the most important.（这就是我把…排在首位的原因）",
            "Only by … can we …（只有通过…我们才能…）",
        ],
    },
    "continuation": {
        "outline": (
            "整体要求：与所给材料与段落开头语保持情节、时态、人称一致，续写两段。\n"
            "第一段：承接开头语，把情节向前推进——交代人物的下一步行动与遇到的状况；\n"
            "第二段：完成情节转折或收束——写出结果与人物感受，照应开头语。\n"
            "注意：不要复述原文材料，只写材料之后发生的事。"
        ),
        "words": [
            ("nevertheless", "然而；尽管如此"),
            ("unexpectedly", "出人意料地"),
            ("confidently", "自信地"),
            ("anxious", "焦虑的；渴望的"),
            ("relief", "宽慰； relieved 的名词形式"),
            ("grateful", "感激的"),
            ("overcome", "克服"),
            ("set out", "出发；开始做"),
            ("make up for", "弥补"),
            ("be trapped in", "被困在"),
            ("in the midst of", "在…之中"),
            ("be filled with", "充满"),
        ],
        "patterns": [
            "Hardly had … when …（…刚…就…，过去完成倒装）",
            "It was not until … that …（直到…才…，强调句）",
            "No sooner had … than …（一…就…）",
            "Little did … know that …（…并不知道…，部分倒装）",
            "With … in the darkness, …（介词with复合结构）",
            "What struck … most was …（给…印象最深的是…）",
        ],
    },
}


def _writing_kind(q: dict) -> str:
    """判断是应用文还是读后续写。"""
    stem = (q.get("stem") or "") + (q.get("passage") or "")
    if re.search(r"续写|开头语|续写两段", stem):
        return "continuation"
    if re.search(r" Opinion|栏目|书信|邮件|演讲|倡议|海报|通知|申请信|推荐信", stem):
        return "opinion"
    # 有大段英文材料 → 读后续写
    if len(q.get("passage") or "") > 400:
        return "continuation"
    return "opinion"


def _writing_analysis(q: dict) -> str:
    """写作题的思路点拨：题目分析 + 写作思路 + 可用素材。"""
    stem = (q.get("stem") or "").strip()
    kind = _writing_kind(q)
    prof = _WRITING_ADV[kind]

    # 词数要求
    words_req = ""
    m = re.search(r"(\d{2,3})\s*词|词数[^\d]{0,6}(\d{2,3})|(\d{2,3})\s*words", stem)
    if m:
        n = next((g for g in m.groups() if g), "")
        if n:
            words_req = f"词数要求约 {n} 词。"

    # 应用文识别核心任务
    task = ""
    if kind == "opinion":
        topics = re.findall(r"[（(]([a-zA-Z]{3,})[）)]", stem)
        if topics:
            task = (
                f"核心任务：就 {('、'.join(topics))} 这几个要素**按重要性排序并说明理由**。"
                f"评分看三点——排序是否讲清、每条理由是否具体、是否达到词数要求。"
            )
        else:
            task = "核心任务：按题目要求完成一篇应用文，内容要点齐全、格式正确。"
    else:
        task = (
            "核心任务：读后续写两段。评分看三点——情节是否与材料及开头语衔接、"
            "是否写出材料之后的新内容、时态人称是否一致。"
        )

    return (
        f"【题目分析】{task}{words_req}\n"
        f"【写作思路】\n{prof['outline']}\n"
        f"【可用高级词汇】\n" + "\n".join(f"· {w} — {m_}" for w, m_ in prof["words"]) +
        f"\n【可套用句型】\n" + "\n".join(f"· {p}" for p in prof["patterns"])
    )


def build_knowledge_points(q: dict) -> list[str]:
    """按题型 + 本题特征给考点标签。"""
    typ = q.get("type") or ""
    letter = _answer_letter(q)
    opt = _option_text(q, letter)
    base = {
        "listening": ["听音定位", "同义替换"],
        "reading": ["细节定位", "同义替换"],
        "cloze": ["上下文逻辑", "词义辨析"],
        "seven_choose_five": ["篇章衔接", "指代关系"],
        "fill": ["词汇派生", "语法时态"],
        "writing": ["篇章结构", "语言表达"],
        "translation": ["句式转换", "重点短语"],
        "choice": ["语法判断", "固定搭配"],
    }.get(typ, ["语境理解", "信息定位"])
    out = list(base)
    if typ == "fill":
        hint = _hint_word(q.get("stem") or "")
        if hint:
            out[0] = f"{hint} 的词形变化"
    elif opt:
        out.append(f"选项辨析（{opt[:14]}）")
    return out


def _passage_gist(q: dict) -> str:
    """取语篇（文章/听力原文）开头若干句，译成中文作为「文章大意」。

    「大意」这一维度要回答的是"这篇文章/这段录音讲了什么"，而不是"题目问什么"。
    参考样式：语篇首句原文 → 中文翻译，让老师一眼看懂语境。
    """
    src = (q.get("passage") or "").strip() or (q.get("transcript") or "").strip()
    if not src:
        return ""
    # 去掉完形填空的空格占位符 ␞41␞ 等，恢复可读文本
    clean = re.sub(r"␞\s*\d+\s*␞", "____", src)
    clean = re.sub(r"_{3,}", "____", clean)
    sents = split_sentences(clean)
    if not sents:
        return ""
    # 选能概括语境的开头 1~3 句（约 260 字符内），不截断到半句
    picked: list[str] = []
    total = 0
    for s in sents:
        if total and total + len(s) > 260:
            break
        picked.append(s)
        total += len(s)
        if len(picked) >= 3:
            break
    en = " ".join(picked)
    cn = _translate(en)
    if not cn:
        # 整段翻译失败时退而求其次：逐句翻译
        cn_parts = [_translate(s) for s in picked]
        cn = " ".join(p for p in cn_parts if p)
    if not cn:
        return ""
    return cn


def build_gist(q: dict) -> str:
    """「大意」= 题干的中文翻译。只翻译题干本身，不加题号、不加"题目问"前缀。

    小学卷和初中卷的讲评页统一：点击"显示答案"后展示的大意栏 = 这道题问的是什么（中文）。
    没有语篇内容（如单项选择、语法填空）就只给题干翻译；有语篇的阅读/完形等，
    题干翻译后面再跟一句语篇的简要翻译。
    """
    typ = q.get("type") or ""
    stem = (q.get("stem") or "").strip()

    # 写作题的题干通常已经是中文要求，直接返回
    if typ == "writing":
        return _trim(stem, 300)

    # 翻译题：题干就是待译的原句，不需要再加"大意"
    if typ == "translation":
        if not stem:
            return ""
        cn = _translate(stem)
        return cn or _trim(stem, 200)

    # 题干翻译（核心）
    parts: list[str] = []
    if stem:
        cn_stem = _translate(stem)
        if cn_stem:
            parts.append(cn_stem)

    # 有语篇（阅读/完形/七选五/语法填空）才补充语篇大意
    if typ in ("reading", "cloze", "seven_choose_five", "fill"):
        gist = _passage_gist(q)
        if gist:
            parts.append(f"（文章：{gist}）")

    return "\n".join(parts) if parts else ""


def build_long_sentence(q: dict) -> str:
    """挑出语篇里最适合分析的句子，做「找主干→剔修饰→理功能→译文」拆解。"""
    from parsers import syntax
    src = (q.get("passage") or "").strip() or (q.get("transcript") or "").strip()
    if not src:
        return ""
    sent = syntax.pick_sentence(src)
    if len(sent) < 60:
        return ""
    return syntax.analyze(sent, q)


def build_vocab(q: dict) -> str:
    """取本篇语篇里的实词，作为本段的词汇任务。"""
    src = (q.get("passage") or "").strip() or (q.get("transcript") or "").strip()
    if not src:
        return ""
    words = [w.lower() for w in re.findall(r"\b[A-Za-z]{5,}\b", src)]
    seen: list[str] = []
    for w in words:
        if w not in seen:
            seen.append(w)
        if len(seen) >= 8:
            break
    return "、".join(seen)


def build_variant(q: dict) -> str:
    """变式练习提示：没有真实变式题时，给老师一条可直接执行的练习指令。"""
    typ = q.get("type") or ""
    cn = TYPE_CN.get(typ, "语言运用")
    letter = _answer_letter(q)
    opt = _option_text(q, letter)
    focus = f"（本题正确选项为 {letter}：{opt}）" if letter else ""
    return (
        f"变式练习：另找一道同考点的{cn}题{focus}，"
        "用与本题相同的定位方法作答，并要求学生写出自己的依据句。"
    )


def enrich(q: dict) -> dict:
    """补齐讲评字段（不覆盖已有的 AI 成果）。"""
    if not q.get("evidence"):
        q["evidence"] = find_evidence(q)
    if not q.get("analysis"):
        q["analysis"] = build_analysis(q)
        q["analysisSource"] = "rule"
    if not q.get("knowledgePoints"):
        q["knowledgePoints"] = build_knowledge_points(q)
    if not q.get("gist"):
        q["gist"] = build_gist(q)
    if not q.get("longSentence"):
        q["longSentence"] = build_long_sentence(q)
    if not q.get("vocab"):
        q["vocab"] = build_vocab(q)
    if not q.get("variant"):
        q["variant"] = build_variant(q)
    return q
