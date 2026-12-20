"""听力原文与题目的对齐。

一段听力原文对应几道题，并不是固定比例：全国卷第一节「5 段对话各 1 题」，
第二节「5 段对话各 3 题」，有的卷子一段对应 4 题。早期版本用「听力题数 ÷ 原文段数」
均分，一旦各段题数不等，整卷听力原文就会集体错位——学生点播放听到的是别的题的音频，
而且错得没有任何提示，极难自查。

这里改成内容匹配：
1. 从题干和选项里抽取「定位信息」：专有名词（人名、地名、专有词）权重最高，
   实词次之；提问句里的 the/who/what 之类一律不算。
2. 再用动态规划，在「每段原文对应一段连续题目」这个天然约束下找全局最优切分，
   这样即使某道题一个定位词都没有（如 "Where does the conversation take place?"），
   也能被前后有锚点的段落夹逼到正确位置。
3. 完全找不到任何内容关联时，退回均分，保证不会比原来更差。
"""

from __future__ import annotations

import re

# 提问句里的高频词：出现再多也不构成定位信息
_STOP = {
    "what", "why", "how", "who", "when", "where", "which", "whose", "whom",
    "is", "are", "was", "were", "am", "be", "been", "being", "do", "does",
    "did", "will", "would", "shall", "should", "can", "could", "may",
    "might", "must", "have", "has", "had",
    "the", "a", "an", "of", "to", "in", "on", "at", "for", "with", "and",
    "or", "but", "that", "this", "these", "those", "it", "he", "she",
    "they", "we", "you", "your", "our", "their", "his", "her", "its",
    "there", "here", "not", "no", "yes", "if", "as", "so", "than", "then",
    "man", "woman", "men", "women", "boy", "girl", "person", "people",
    "speaker", "conversation", "talk", "talking", "discuss", "discussed",
    "ask", "asked", "say", "said", "thing", "things", "get", "got", "go",
    "goes", "went", "make", "makes", "made", "take", "takes", "took",
    "come", "comes", "came", "following", "according", "based",
    "probably", "likely", "mentioned", "happen", "happens", "going",
    "about", "from", "into", "out", "up", "down", "off", "over", "under",
    "also", "more", "most", "much", "many", "some", "any", "all", "each",
    "both", "other", "another", "such", "very", "really", "would", "like",
    "need", "want", "know", "think", "mean", "mean", "happen",
    "m", "w", "mr", "mrs", "ms", "dr", "text", "english", "chinese",
}

# 句首大写但不是专有名词的常见词
_NAME_STOP = {
    "text", "m", "w", "i", "a", "the", "english", "chinese", "listening",
    "sorry", "excuse", "okay", "ok", "hello", "hi", "yes", "no", "well",
    "oh", "look", "listen", "dear", "what", "how", "why", "who", "when",
    "where", "thanks", "thank", "good", "great", "right", "well", "now",
    "and", "but", "so", "then", "actually", "alright", "hmm",
}

# 不可逆的词形变化，单靠后缀规则处理不了
_IRREGULAR = {
    "men": "man", "women": "woman", "children": "child", "feet": "foot",
    "teeth": "tooth", "geese": "goose", "mice": "mouse", "people": "person",
    "knives": "knife", "wives": "wife", "leaves": "leaf", "shelves": "shelf",
    "lives": "life", "halves": "half", "wolves": "wolf", "thieves": "thief",
    "meeting": "meet", "medical": "medicine", "cooking": "cook",
    "fishing": "fish", "reading": "read", "writing": "write",
    "speaking": "speak", "listening": "listen", "training": "train",
    "making": "make", "taking": "take", "giving": "give", "saying": "say",
    "known": "know", "thought": "think", "made": "make", "said": "say",
    "took": "take", "came": "come", "saw": "see", "gave": "give",
    "told": "tell", "got": "get", "felt": "feel", "left": "leave",
    "found": "find", "heard": "hear", "held": "hold", "kept": "keep",
    "sent": "send", "spent": "spend", "lost": "lose", "won": "win",
    "began": "begin", "ran": "run", "wrote": "write", "built": "build",
    "bought": "buy", "brought": "bring", "taught": "teach",
    "caught": "catch", "worn": "wear", "wrote": "write", "sent": "send",
    "found": "find", "sold": "sell", "paid": "pay", "held": "hold",
    "understood": "understand", "put": "put", "read": "read",
    "speak": "speak", "spread": "spread", "shut": "shut",
}

# 说话人标签（听力原文每行开头）
_SPEAKER_RE = re.compile(
    r"^\s*(?:[MW]|Man|Woman|Boy|Girl|Speaker\s*\d?|Mr\.|Mrs\.|Ms\.|"
    r"Teacher|Student|Host)\s*[:：]\s*",
    re.I,
)
# 句子切分：避免把 Mr. / A.D. 之类切开
_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "st", "no", "vs", "etc", "e.g",
    "i.e", "fig", "inc", "ltd", "jr", "sr", "am", "pm", "u.s", "u.k",
    "vol", "pp", "approx",
}
_SENT_END_RE = re.compile(r"[.!?]+[\"'”’）)\]]*(?=\s|$)")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")


def _norm(word: str) -> str:
    """把单词归一化：统一小写、去后缀、还原不规则变化。"""
    w = word.lower().strip("'’-")
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("ses"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    if len(w) > 5 and w.endswith("ing"):
        return w[:-3]
    return w


def _sentences(text: str) -> list[str]:
    """按句切分，避开常见缩写与小数。"""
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


def _strip_speakers(text: str) -> str:
    return "\n".join(_SPEAKER_RE.sub("", l).strip() for l in (text or "").splitlines())


def _content_words(text: str) -> set[str]:
    out: set[str] = set()
    for t in _WORD_RE.findall(text or ""):
        w = _norm(t)
        if len(w) >= 3 and w not in _STOP:
            out.add(w)
    return out


def _proper_nouns(text: str) -> set[str]:
    """句中大写的词才算专有名词（句首大写不算，"Okay/Yes/Hello" 之类要排除）。"""
    out: set[str] = set()
    for sent in _sentences(text):
        toks = _WORD_RE.findall(sent)
        for i, t in enumerate(toks):
            if i == 0 or not t[0].isupper():
                continue
            w = _norm(t)
            if len(w) < 3 or w in _NAME_STOP:
                continue
            out.add(w)
    return out


def _ctx(text: str) -> dict:
    clean = _strip_speakers(text)
    return {
        "words": _content_words(clean),
        "names": _proper_nouns(clean),
    }


def _score(qc: dict, tc: dict) -> float:
    """题目与原文段的匹配得分。"""
    s = 3.0 * len(qc["names"] & tc["names"])
    s += 1.0 * len(qc["words"] & tc["words"])
    return s


def _question_text(q: dict) -> str:
    parts = [q.get("stem") or ""]
    parts.extend(q.get("options") or [])
    return " ".join(p for p in parts if p)


def align_transcripts(questions: list[dict], transcripts: list[dict]) -> list[str]:
    """给每道听力题返回它对应的听力原文。

    questions  : 按卷面顺序排列的听力题
    transcripts: [{"title": "Text 1", "text": "..."}, ...]
    """
    n, m = len(questions), len(transcripts)
    if not n or not m:
        return ["" for _ in questions]

    texts = [t.get("text", "") if isinstance(t, dict) else str(t) for t in transcripts]
    # 原文不是英文（译文中译原文）时内容匹配无效，直接走均分
    ascii_ratio = [sum(c.isascii() and c.isalpha() for c in t) / max(1, len(t)) for t in texts]
    if sum(ascii_ratio) / len(ascii_ratio) < 0.5:
        return _uniform(questions, texts)

    qctx = [_ctx(_question_text(q)) for q in questions]
    tctx = [_ctx(t) for t in texts]

    # pair[i][j] = 第 i 题与第 j 段原文的匹配得分
    pair = [[_score(qctx[i], tctx[j]) for j in range(m)] for i in range(n)]

    if m > n:
        # 原文段比题目还多（答案卷里多给了材料）：每题各取最佳段落
        best = [max(range(m), key=lambda j: pair[i][j]) for i in range(n)]
        return [texts[best[i]] for i in range(n)]

    NEG = float("-inf")
    SKIP_PENALTY = 1.0        # 跳过一段原文的代价：宁可让某段只对应一道题
    # dp[j][i]：用前 j 段原文覆盖前 i 题的最大得分
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    back: list[list[tuple | None]] = [[None] * (n + 1) for _ in range(m + 1)]
    dp[0][0] = 0.0

    for j in range(1, m + 1):
        col_prefix = [0.0] * (n + 1)
        for i in range(n):
            col_prefix[i + 1] = col_prefix[i] + pair[i][j - 1]
        for i in range(n + 1):
            # 跳过第 j 段
            if dp[j - 1][i] > NEG:
                dp[j][i] = dp[j - 1][i] - SKIP_PENALTY
                back[j][i] = (j - 1, i, -1)
            # 第 j 段覆盖 questions[i0:i]
            for i0 in range(i):
                if dp[j - 1][i0] <= NEG:
                    continue
                val = dp[j - 1][i0] + (col_prefix[i] - col_prefix[i0])
                if val > dp[j][i]:
                    dp[j][i] = val
                    back[j][i] = (j - 1, i0, i)

    if dp[m][n] <= NEG:
        return _uniform(questions, texts)

    # 回溯出每段原文覆盖的题号区间
    groups: list[tuple[int, int]] = []
    j, i = m, n
    while j > 0:
        step = back[j][i]
        if step is None:
            break
        j2, i0, i1 = step
        if i1 >= 0:
            groups.append((j2, i0, i1))
        j, i = j2, i0
    groups.reverse()

    # 内容信号太弱（整卷几乎没匹配上）时退回均分，避免把对的改成错的
    matched = sum(pair[i][g[0]] for g in groups for i in range(g[1], g[2]))
    if matched < 0.5 * n:
        return _uniform(questions, texts)

    result = [""] * n
    for j, i0, i1 in groups:
        for i in range(i0, i1):
            result[i] = texts[j]
    # 没被覆盖到的题兜底
    for i in range(n):
        if not result[i]:
            result[i] = texts[min(m - 1, i * m // max(1, n))]
    return result


def _uniform(questions: list[dict], texts: list[str]) -> list[str]:
    """均分兜底：题数 ÷ 段数。"""
    n, m = len(questions), len(texts)
    per = max(1, n // m)
    out = []
    for i in range(n):
        out.append(texts[min(m - 1, i // per)])
    return out
