"""v2 7 种作答方式独立解析器 + 答案区解析。

核心：每种作答方式一个函数，输入一个 Section，输出 question 对象列表。
不再是一个函数管全卷。
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Optional
from .v2_clean import Line
from .v2_sections import Section


# ---------------------------------------------------------------- 数据结构

@dataclass
class Question:
    q_index: int = 0
    q_no: int = 0
    stem: str = ""
    stem_span: tuple[int, int] = (0, 0)
    passage: str = ""
    passage_span: tuple[int, int] = (0, 0)
    response: dict = field(default_factory=dict)   # {type, options, answer, answer_source, hint}
    sub_items: list = field(default_factory=list)  # 填空族：一个空一个 item
    explanation: dict = field(default_factory=dict)  # 后阶段填
    judge: dict = field(default_factory=lambda: {"mode": "exact"})
    difficulty: int = 2
    level_tag: str = "中等"
    unit_no: Optional[int] = None
    unit_confidence: Optional[float] = None
    status: str = "ok"          # ok / failed / low_confidence
    source_page: int = 0
    source_line: int = 0
    failed_reason: str = ""


# ---------------------------------------------------------------- 选项抽取

OPT_RE = re.compile(r"^\s*([A-G])\s*[.．、)）]\s*(.+)$")

def _extract_options(lines: list[Line]) -> list[dict]:
    """从 section body 里抽所有独立选项行。"""
    opts: list[dict] = []
    for ln in lines:
        m = OPT_RE.match(ln.text)
        if m:
            opts.append({
                "key": m.group(1).upper(),
                "text": m.group(2).strip().rstrip(".。!！?？").strip(),
                "source_page": ln.page,
                "source_line": ln.line_no,
            })
    return opts


def _extract_inline_options(text: str) -> list[dict]:
    """从同一行多选项切分：'A. Xxx B. Yyy C. Zzz'。"""
    parts = re.split(r"(?=(?:^|\s)(?=[A-G]\s*[.．、)）]\s+\S))", text)
    opts = []
    for p in parts:
        m = OPT_RE.match(p.strip())
        if m:
            opts.append({
                "key": m.group(1).upper(),
                "text": m.group(2).strip().rstrip(".。!！?？").strip(),
            })
    return opts


# ---------------------------------------------------------------- 选项抽取（同时支持独立行 + 行内多选项）

def _parse_options_from_line(line_text: str, page: int = 0, line_no: int = 0) -> list[dict]:
    """从一行里抽所有选项，不管是独立一个还是行内多个（A．x B．y C．z）。"""
    # 按 A-G 选项标记切分，每段一个选项
    # 例："A．a few  B．a little  C．any" → ["A．a few  ", "B．a little  ", "C．any"]
    parts = [p.strip() for p in re.split(r"(?=[A-G][.．、)）])", line_text) if p.strip()]
    opts = []
    for p in parts:
        m = OPT_RE.match(p)
        if m:
            opts.append({
                "key": m.group(1).upper(),
                "text": m.group(2).strip().rstrip(".。!！?？").strip(),
                "source_page": page,
                "source_line": line_no,
            })
    return opts


# ---------------------------------------------------------------- 1. 单选解析器

def parse_single_choice(sec: Section, q_index_start: int) -> list[Question]:
    """单选（listening_b/c, grammar_choice, cloze, single_choice 等）。

    规则：
    - 每个题号行开始一道题
    - 非题号非选项的行 → 题干续行（合并到 stem）
    - 选项行可以是独立行或行内多选项（A．x B．y C．z）
    - 共享 passage 的 section（完形/阅读）由外层预先切好 passage
    """
    QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]\s*(?![A-G][.．、)）](?:\s|$))(.+)$")
    # stem 截断点：挖空 "(    )" 或行内第一个选项字母 A．/A./B． 之后都不算题干
    STEM_TRUNC = re.compile(r"[（(]\s*[)）]\s*[A-H][.．、)]|_{2,}\s*[A-H][.．、)]|[A-H][.．、)]")

    questions: list[Question] = []
    cur_q: Optional[Question] = None

    for ln in sec.body_lines:
        text = ln.text
        m_q = QNUM_RE.match(text)
        if m_q:
            # 新题开始 → 先收尾上一题
            if cur_q is not None:
                questions.append(cur_q)
            q_no = int(m_q.group(1))
            stem_text = m_q.group(2).strip()
            # stem 截断：挖到选项字母就停
            # 优先找 "(    )" 之后的 A./A．，或者直接的 A./A．
            cut = -1
            m_trunc = STEM_TRUNC.search(stem_text)
            if m_trunc:
                cut = m_trunc.start()
            # 也找 "(    )" 或 "(   )" 挖空标记
            blanks = list(re.finditer(r"[（(]\s*[)）]", stem_text))
            if blanks:
                last_blank = blanks[-1].end()
                # 挖空后面到行尾如果只有选项字母，就截断
                tail = stem_text[last_blank:].strip()
                if re.match(r"^[A-H][.．、)]", tail):
                    cut = last_blank if cut < 0 else min(cut, last_blank)
            if cut > 0:
                # 把截断掉的那段拿去解析选项（如果有的话）
                chopped = m_q.group(2)[cut:].strip()
                stem_text = stem_text[:cut].rstrip("。.!！?？(（（  ")

            cur_q = Question(
                q_index=q_index_start + len(questions),
                q_no=q_no,
                stem=stem_text,
                source_page=ln.page,
                source_line=ln.line_no,
                response={
                    "type": "choice_text",
                    "options": [],
                    "answer": None,
                    "answer_source": None,
                },
            )
            # 解析本行截断掉的选项（如 "A．in the classroom  B．at the Football"）
            if cut > 0:
                opts = _parse_options_from_line(chopped, ln.page, ln.line_no)
                cur_q.response["options"].extend(opts)
            continue

        # 选项行：独立一个 或 行内多个
        if cur_q is not None:
            opts = _parse_options_from_line(text, ln.page, ln.line_no)
            if opts:
                cur_q.response["options"].extend(opts)
                continue

            # 既不是题号也不是选项 → 看有没有选项碎片
            # 如果已经有选项了，这行可能是选项续行（如 "Club  C．... D．..."）
            if cur_q.response["options"]:
                # 尝试把这行当选项续行再解析一次
                opts2 = _parse_options_from_line(text, ln.page, ln.line_no)
                if opts2:
                    cur_q.response["options"].extend(opts2)
                    continue
                # 不是选项续行 → 跳过（passage 正文或下一题边界）
                continue
            cur_q.stem = (cur_q.stem + " " + text.strip()).strip()

    if cur_q is not None:
        questions.append(cur_q)

    return questions


# ---------------------------------------------------------------- 1.5 完形填空专用解析器
# ---------------------------------------------------------------- 完形题干按句子边界截取
_SENT_END_CLOZE = re.compile(r"[.!?。！？]+[\"'”’）)\]]*(?=\s|$)")
_CLOZE_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "st", "no", "vs", "etc", "e.g", "i.e",
    "fig", "inc", "ltd", "jr", "sr", "am", "pm", "vol", "pp",
}


def _sentence_ends_cloze(text: str) -> list[int]:
    ends: list[int] = []
    for m in _SENT_END_CLOZE.finditer(text):
        head = text[:m.start()]
        w = re.search(r"([A-Za-z][A-Za-z.]*)$", head)
        if w and w.group(1).lower().rstrip(".") in _CLOZE_ABBREV:
            continue
        ends.append(m.end())
    return ends


def _cloze_sentence_stem(passage: str, es: int, ee: int, q_no: int) -> str:
    """取空号所在完整句子作为题干；目标空号替换成 ____，不在词中间截断。"""
    ends = _sentence_ends_cloze(passage)
    start = 0
    for e in ends:
        if e <= es:
            start = e
        else:
            break
    end = next((e for e in ends if e > ee), len(passage))
    seg = passage[start:end].replace("\n", " ")
    off_es = max(0, es - start)
    off_ee = min(len(seg), ee - start)
    seg = seg[:off_es] + " ____ " + seg[off_ee:]
    # 同句其它 embed 空号（多空格包围的裸题号 / 下划线包围）一并还原成 ____
    seg = re.sub(r"\s{2,}\d{1,3}\s{2,}", " ____ ", seg)
    seg = re.sub(r"_{2,}\s*\d{1,3}\s*_{2,}", " ____ ", seg)
    seg = re.sub(r"[ \t]+", " ", seg).strip(" 。.！!？?，,")
    return seg


def parse_cloze(sec: Section, q_index_start: int) -> list[Question]:
    """完形填空：一篇文章 + 多个 embed 题号 + 独立选项表。

    body_lines 结构：
      B00-Bxx: passage 正文（含 "____ 41 ____" / "        41        " embed 题号）
      Bxx+1-Bend: 选项表 "41．A. clearing    B. hiding    C. collecting    D. protecting"

    策略：
      1. 先用选项表宽松 QNUM 切出每题选项（绕过负向前瞻）
      2. 把前面的 passage 正文整体作为 passage 字段
      3. 每题 stem = passage 中对应 embed 题号的那一段上下文
    """
    # 宽松 QNUM：允许题号后直接跟选项
    CLOZE_QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]\s*(.+)")

    # 1) 找选项表起点（第一个能匹配 CLOZE_QNUM_RE 且后面紧跟选项的行）
    opts_start = -1
    for i, ln in enumerate(sec.body_lines):
        m = CLOZE_QNUM_RE.match(ln.text)
        if m and _parse_options_from_line(m.group(2), ln.page, ln.line_no):
            opts_start = i
            break

    if opts_start >= 0:
        passage_lines = sec.body_lines[:opts_start]
        options_lines = sec.body_lines[opts_start:]
    else:
        # 无独立选项表 → 全部 body_lines 都是 passage
        passage_lines = sec.body_lines
        options_lines = []
    passage_text = "\n".join(ln.text for ln in passage_lines)

    # 2) 从 passage 里抽每个 embed 题号对应的句子
    EMBED_RE = re.compile(r"(?:_{2,}\s*(\d{1,3})\s*_{2,}|(?<=\s)(\d{1,3})(?=\s{4,}))")
    embed_positions = []  # [(q_no, start_idx, end_idx)]
    seen_qnos = set()
    for m in EMBED_RE.finditer(passage_text):
        q_no = int(m.group(1) or m.group(2))
        if q_no in seen_qnos:
            continue
        seen_qnos.add(q_no)
        embed_positions.append((q_no, m.start(), m.end()))

    # 3) 优先用 section.q_no_list 排序（更可靠）
    # 但 q_no_list 可能乱序，这里按 passage 中出现顺序来
    questions: list[Question] = []

    # 3a) 先处理独立选项表（如果有）
    if options_lines:
        cur_q = None
        for ln in options_lines:
            text = ln.text
            m = CLOZE_QNUM_RE.match(text)
            if m:
                if cur_q is not None:
                    questions.append(cur_q)
                q_no = int(m.group(1))
                stem_for_this = ""
                for eq_no, es, ee in embed_positions:
                    if eq_no == q_no:
                        stem_for_this = _cloze_sentence_stem(passage_text, es, ee, q_no)
                        break
                cur_q = Question(
                    q_index=q_index_start + len(questions),
                    q_no=q_no,
                    stem=stem_for_this,
                    source_page=ln.page,
                    source_line=ln.line_no,
                    passage=passage_text,
                    response={"type": "choice_text", "options": [], "answer": None, "answer_source": None},
                )
                opts = _parse_options_from_line(m.group(2).strip(), ln.page, ln.line_no)
                cur_q.response["options"].extend(opts)
                continue
            if cur_q is not None:
                opts = _parse_options_from_line(text, ln.page, ln.line_no)
                if opts:
                    cur_q.response["options"].extend(opts)
        if cur_q is not None:
            questions.append(cur_q)

    # 3b) 没有独立选项表 → 直接按 embed_positions 生成题目
    if not options_lines and embed_positions:
        # 找所有可能的选项（独立 A/B/C/D/E/F 行）
        all_opts = []
        for ln in sec.body_lines:
            opts = _parse_options_from_line(ln.text, ln.page, ln.line_no)
            if opts:
                all_opts.extend(opts)

        for q_no, es, ee in embed_positions:
            stem_for_this = _cloze_sentence_stem(passage_text, es, ee, q_no)
            q = Question(
                q_index=q_index_start + len(questions),
                q_no=q_no,
                stem=stem_for_this,
                source_page=0,
                source_line=0,
                passage=passage_text,
                response={"type": "blank", "options": all_opts, "answer": None, "answer_source": None},
            )
            questions.append(q)

    return questions


# ---------------------------------------------------------------- 2. 匹配解析器

def parse_matching(sec: Section, q_index_start: int) -> list[Question]:
    """匹配题：情景对话（6选5）、配对阅读（7选5）。

    规则：
    - 选项池 = section 里所有独立选项行（多余项也算，不能丢）
    - 选项池大小 = section 里声明的题数 + 多余数（可从声明行解析）
    - 每题只一个 key（匹配型，不是多选项型）
    """
    opts_all = _extract_options(sec.body_lines)
    question_count = sec.declared_count or len(sec.q_no_list) or 5
    extra = max(len(opts_all) - question_count, 0)

    options_pool = []
    for o in opts_all:
        options_pool.append({
            "key": o["key"],
            "text": o["text"],
        })

    questions = parse_single_choice(sec, q_index_start)
    for q in questions:
        q.response["type"] = "choice_text"
        # 选项池是共享的，不是每题独立的
        q.response["options"] = options_pool
        q.response["pool_size"] = len(options_pool)
        q.response["extra_count"] = extra
    return questions


# ---------------------------------------------------------------- 3. 填空解析器（听填信息 / 用单词适当形式 / 完成句子）

def parse_blank(sec: Section, q_index_start: int) -> list[Question]:
    """填空解析器。

    规则：
    - 每个题号行起始一道题
    - 下一题题号之前的所有非题号行 → 并进上一题的 stem（续行合并）
    - 题干里的 ___ / ␞n␞ 就是 sub_item（一个空一个 item）
    - hint 类型：none / first_letter / chinese / root_word（response.hint 字段）
    """
    QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]\s*(?![A-G][.．、)）](?:\s|$))(.+)$")

    questions: list[Question] = []
    cur_q = None
    for ln in sec.body_lines:
        m = QNUM_RE.match(ln.text)
        if m:
            if cur_q is not None:
                questions.append(cur_q)
            q_no = int(m.group(1))
            stem_raw = m.group(2).strip()
            cur_q = Question(
                q_index=q_index_start + len(questions),
                q_no=q_no,
                stem=stem_raw,
                sub_items=[],
                source_page=ln.page,
                source_line=ln.line_no,
                response={
                    "type": "dictation",
                    "hint": _detect_hint(stem_raw),
                    "answer": None,
                    "answer_source": None,
                },
            )
            continue
        # 非题号行 → 并进上一题 stem（续行合并）
        if cur_q is not None:
            cur_q.stem = (cur_q.stem + " " + ln.text.strip()).strip()

    if cur_q is not None:
        questions.append(cur_q)

    # 补 sub_items 和 hint（基于最终 stem）
    for q in questions:
        for sub_m in re.finditer(r"␞(\d+)␞|_{3,}", q.stem):
            q.sub_items.append({
                "blank_id": sub_m.group(1) or f"blank_{len(q.sub_items)+1}",
                "hint": _detect_hint(q.stem),
            })
        q.response["hint"] = _detect_hint(q.stem)

    return questions


def _detect_hint(text: str) -> str:
    """检测填空提示类型。"""
    if re.search(r"\([A-Za-z]+\)", text) and len(re.search(r"\([A-Za-z]+\)", text).group()) <= 8:
        return "root_word"   # (hold) / (go) → 词根提示
    if re.search(r"[\u4e00-\u9fff].*[___␞]", text):
        return "chinese"     # 中文提示
    if re.search(r"首字母|first\s*letter", text, re.I):
        return "first_letter"
    return "none"


# ---------------------------------------------------------------- 4. 方框选词解析器

def parse_word_bank(sec: Section, q_index_start: int) -> list[Question]:
    """方框选词：短文填空 / 选词填空。

    规则：
    - 词库 = section 里以 A/B/C... 开头的所有独立选项行
    - 词库大小 ≥ 声明题数（一般多 2 个多余词）
    - sub_items = 文章里的 ___ / ␞n␞
    """
    questions = parse_blank(sec, q_index_start)

    opts_all = _extract_options(sec.body_lines)
    words = [o["text"] for o in opts_all if o["text"]]
    declared = sec.declared_count or len(sec.q_no_list) or 10
    extra = max(len(words) - declared, 0)

    for q in questions:
        q.response["type"] = "dictation"
        q.response["hint"] = "word_bank"
        q.response["word_bank"] = words
        q.response["extra_count"] = extra

    return questions


# ---------------------------------------------------------------- 5. 判断题解析器

def parse_tf(sec: Section, q_index_start: int) -> list[Question]:
    """阅读判断 T/F。"""
    questions = parse_single_choice(sec, q_index_start)
    for q in questions:
        q.response["type"] = "tf"
        q.response["options"] = [
            {"key": "T", "text": "正确", "is_true": True},
            {"key": "F", "text": "错误", "is_true": False},
        ]
        q.response["answer"] = None
    return questions


# ---------------------------------------------------------------- 6. 简答解析器

def parse_answer_questions(sec: Section, q_index_start: int) -> list[Question]:
    """回答问题（省卷 76-80）。

    规则：response.type = order（简答，按要点给分）
    答案走 rubric 判定，不存完整答案值，存评分要点。
    """
    QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]\s*(?![A-G][.．、)）](?:\s|$))(.+)$")

    questions: list[Question] = []
    for ln in sec.body_lines:
        m = QNUM_RE.match(ln.text)
        if not m:
            continue
        q_no = int(m.group(1))
        stem = m.group(2).strip()
        questions.append(Question(
            q_index=q_index_start + len(questions),
            q_no=q_no,
            stem=stem,
            source_page=ln.page,
            source_line=ln.line_no,
            response={
                "type": "order",
                "rubric": [],       # 后阶段填评分要点
                "answer": None,
                "answer_source": None,
            },
            judge={"mode": "rubric", "rubric_points": []},
        ))

    return questions


# ---------------------------------------------------------------- 7. 写作解析器

# 写作题里属于范文/套句/落款/卷头残留的行（不应进题干要求）
_WRITING_MAT_LINE = re.compile(
    r"^(Dear\s+\w+,|Looking forward|Best,|Li Ming|年.*考试|20\d{2})\s*$"
)


def _split_writing(blob: str) -> tuple[str, str]:
    """把写作题的题干要求(中文) 与 范文/套句/落款/卷头残留 分开。返回 (stem, material)。"""
    req: list[str] = []
    mat: list[str] = []
    started_mat = False
    for ln in (x.strip() for x in blob.splitlines()):
        if not ln:
            continue
        is_mat = started_mat or bool(_WRITING_MAT_LINE.match(ln)) or bool(re.fullmatch(r"_{5,}", ln))
        if is_mat:
            started_mat = True
            mat.append(ln)
        else:
            req.append(ln)
    stem = "\n".join(req).strip(" 。.！!？?，,")
    # 剥掉尾部折行断掉的残缺半句（如"…，也不"）
    stem = re.sub(r"[，,]\s*也不?\s*$", "", stem)
    return stem, "\n".join(mat).strip()


def parse_writing(sec: Section, q_index_start: int) -> list[Question]:
    """书面表达（省卷 81 / 小学卷可能没）。

    规则：response.type = essay，只存评分要点、参考范文、字数要求。
    """
    text_blob = "\n".join(ln.text for ln in sec.body_lines)

    # 拆写作要求（中文）+ 范文/套句（英文）；范文另由答案区 essays 回填
    stem, material = _split_writing(text_blob)

    word_limit = ""
    m = re.search(r"(\d+)\s*[词字]", text_blob)
    if m:
        word_limit = m.group(1) + " 词左右"

    return [Question(
        q_index=q_index_start,
        q_no=max(sec.q_no_list, default=sec.declared_count or 81),
        stem=stem,
        passage=material,
        source_page=sec.body_lines[0].page if sec.body_lines else 0,
        source_line=sec.body_lines[0].line_no if sec.body_lines else 0,
        response={
            "type": "essay",
            "word_limit": word_limit,
            "material": material,
            "rubric": [],
        },
        judge={"mode": "rubric", "rubric_points": []},
    )]


# ---------------------------------------------------------------- 分发

def dispatch_parsers(sections: list[Section]) -> list[Question]:
    """按 module_id 分发到对应解析器，分配 q_index。
    
    关键：解析器返回的题数可能 < len(sec.q_no_list)（有些题号格式特殊没被抓到）。
    处理：q_index / q_no 直接从 section.q_no_list 取，解析器只负责填充题干/选项/填空。
    """
    all_q: list[Question] = []

    for sec in sections:
        if not sec.q_no_list:
            continue   # 空 section 跳过
        mid = sec.module_id
        start = sec.q_index_start

        # 先让解析器尝试解析
        try:
            if mid in ("cloze", "grammar_choice", "short_text_fill",
                      "listening_d", "listening_e"):
                parsed = parse_cloze(sec, 1)
            elif mid in ("single_choice", "grammar_choice",
                       "reading_a", "reading_b", "reading_c",
                       "listening_b", "listening_c"):
                parsed = parse_single_choice(sec, 1)  # 内部从 1 开始，后面重新编号
            elif mid in ("listening_e",):
                parsed = parse_matching(sec, 1)
            elif mid in ("listening_a",):
                parsed = parse_single_choice(sec, 1)
                for q in parsed:
                    q.response["options"] = []
            elif mid in ("listening_d", "sentence_complete", "word_form"):
                parsed = parse_blank(sec, 1)
            elif mid in ("short_text_fill",):
                parsed = parse_word_bank(sec, 1)
            elif mid in ("reading_tf",):
                parsed = parse_tf(sec, 1)
            elif mid in ("reading_answer",):
                parsed = parse_answer_questions(sec, 1)
            elif mid in ("writing",):
                parsed = parse_writing(sec, 1)
            else:
                parsed = parse_single_choice(sec, 1)
        except Exception:
            parsed = []

        # 对齐：用 section.q_no_list 做骨架，把解析结果填进去
        q_nos = sec.q_no_list
        n = max(len(q_nos), len(parsed))
        
        for i in range(n):
            q_no = q_nos[i] if i < len(q_nos) else 0
            if i < len(parsed):
                pq = parsed[i]
                pq.q_index = start + i
                pq.q_no = q_no
                pq.module_id = mid
                pq.module_name = sec.module_name
                all_q.append(pq)
            else:
                # 解析器没抓到，但 q_no 列表有——建一个空骨架
                q = Question(
                    q_index=start + i,
                    q_no=q_no,
                    source_page=sec.body_lines[0].page if sec.body_lines else 0,
                    source_line=sec.body_lines[0].line_no if sec.body_lines else 0,
                    status="ok",
                    response={"type": "choice_text", "options": [], "answer": None, "answer_source": None},
                )
                q.module_id = mid
                q.module_name = sec.module_name
                all_q.append(q)

    return all_q


# ---------------------------------------------------------------- 答案区解析

def _strip_parenthetical_optional(text: str) -> str:
    """剥离答案里的语境补全括号：括号外还有主干答案时删掉括号段；
    括号本身即答案（如语法填空提示词 (hold)）则原样保留。"""
    paren = re.compile(r"[（(][^（）()]*[）)]")
    prev = None
    while prev != text:
        prev = text
        m = paren.search(text)
        if not m:
            break
        stripped = (text[:m.start()] + text[m.end():]).strip(" 　,，、")
        if stripped:
            text = stripped
        else:
            break
    return text


def parse_answer_zone(answer_lines: list[Line]) -> tuple[dict[str, str], dict]:
    """答案区 → {q_index: answer} 映射表 + 脏答案日志。

    顺序：
    1. 表格格式："题号 1 2 3 4 5 / 答案 B A C B A"
    2. 独立行格式："1. B" / "2、C" / "3：A"
    3. 范围格式："26-30 DF CBA"
    4. 纯字母串行："ABBCA" 按顺序补
    """
    text = "\n".join(ln.text for ln in answer_lines)
    answers: dict[str, str] = {}
    dirty: list[dict] = []

    # 1) 表格两行格式（省卷 13-14 页）
    lines_text = [ln.text.strip() for ln in answer_lines]
    for i in range(len(lines_text) - 1):
        ln = lines_text[i]
        m_nums = re.match(r"^题号\s*[:：]?\s*(\d[\d\s]*)$", ln)
        if not m_nums:
            continue
        nums = re.findall(r"\d{1,3}", m_nums.group(1))
        if len(nums) < 2:
            continue
        ans_line = lines_text[i + 1]
        m_ans = re.match(r"^答案\s*[:：]?\s*(.+)$", ans_line)
        if not m_ans:
            continue
        ans_items = m_ans.group(1).strip().split()
        if len(ans_items) != len(nums):
            dirty.append({"reason": "count_mismatch", "nums": nums, "answers": ans_items[:10]})
            continue
        for n, a in zip(nums, ans_items):
            val = a.upper() if re.fullmatch(r"[A-Ha-h]{1,4}", a) else a
            if n in answers and answers[n] != val:
                dirty.append({"reason": "conflict", "q": n, "old": answers[n], "new": val})
                continue
            answers[n] = val

    # 2) 独立行格式
    # 先收集所有候选答案行（严格以 "数字．" 开头，且后续不跟详解标记）
    INDEP_RE_STRICT = re.compile(r"^\s*(\d{1,3})\s*[.．、:：]\s*([^【\[]+?)\s*$")
    LETTER_ONLY = re.compile(r"^[A-Ha-h]{1,4}$")
    DETAIL_STARTS = ("【详解】", "解析：", "解析:", "【解析】", "答案为", "故答案")

    # 用更宽松的匹配先扫，再过滤掉含详解标记的
    INDEP_RE_LOOSE = re.compile(r"^\s*(\d{1,3})\s*[.．、:：]\s*(.+)$")
    for ln in lines_text:
        m = INDEP_RE_LOOSE.match(ln)
        if not m:
            continue
        n = m.group(1)
        v_raw = m.group(2).strip()
        # 如果答案行里直接出现详解标记 → 这不是答案行，跳过
        if any(s in v_raw for s in DETAIL_STARTS):
            continue
        # 额外过滤：答案文本包含"句意"/"根据文中"/"故选" 典型详解特征 → 跳过
        if any(s in v_raw for s in ("句意：", "句意:", "根据文中", "故选", "所以", "因此")) and not LETTER_ONLY.match(v_raw.replace(" ", "")):
            continue
        # 清理 PDF OCR 噪声：##ere → ere；先剥语境补全括号
        v_raw = _strip_parenthetical_optional(v_raw)
        parts = [re.sub(r"##\w+", "", p).strip() for p in v_raw.split()]
        # 过滤掉噪声（太短的、或纯标点/括号）
        parts = [p for p in parts if len(p) >= 2 or p.upper() in ("T", "F") or LETTER_ONLY.match(p)]
        parts = [re.sub(r"^[（(]\s*[)）]?\s*$", "", p) for p in parts]  # 清理 "(    )"
        parts = [p for p in parts if p]
        if not parts:
            continue
        # 选项题：全是纯字母 → 第一个（或拼接）
        if all(LETTER_ONLY.match(p) for p in parts):
            v = parts[0].upper() if len(parts) == 1 else "".join(p.upper() for p in parts)
        else:
            # 填空题：多个词空格拼接
            v = " ".join(parts)
        if n in answers and answers[n] != v:
            dirty.append({"reason": "conflict", "q": n, "old": answers[n], "new": v})
            continue
        answers[n] = v

    # 3) 范围格式
    RANGE_RE = re.compile(r"(\d{1,3})\s*[-—~至]\s*(\d{1,3})\s*[.．:：]?\s*([A-Ha-h]{2,})")
    for m in RANGE_RE.finditer(text):
        start, end = int(m.group(1)), int(m.group(2))
        letters = list(m.group(3))
        if end - start + 1 != len(letters):
            continue
        for i, l in enumerate(letters):
            n = str(start + i)
            if n in answers and answers[n] != l.upper():
                dirty.append({"reason": "conflict", "q": n})
                continue
            answers[n] = l.upper()

    # 4) 详解抓取：每道答案行下面紧跟的【详解】块 → explanations[题号]
    # 规律：答案行 "21．thin" 之后，到下一题答案行之前，所有含 "详解"/"解析"/"答案为" 的行合并
    EXPLANATION_MARKERS = ("【详解】", "解析：", "解析:", "【解析】", "【答案】", "答案：", "答案为")
    STOP_PATTERNS = (
        re.compile(r"^\s*\d{1,3}\s*[.．、:：]\s*[A-Za-z]"),  # 下一题答案行
        re.compile(r"^\s*[一二三四五六七八九十]+[、.．]"),    # 板块标题
        re.compile(r"^\s*[A-H][．.．]\s*(回答问题|书面表达|阅读|完形|短文|语法|听)"),  # 字母序号子板块标题
    )
    explanations: dict[str, str] = {}
    lines_text = [ln.text.strip() for ln in answer_lines]

    # 先找所有答案行的索引（独立行格式 + 范围格式）
    INDEP_RE_check = re.compile(r"^\s*(\d{1,3})\s*[.．、:：]")
    answer_line_indices = []
    for i, ln in enumerate(lines_text):
        if INDEP_RE_check.match(ln):
            answer_line_indices.append(i)

    # 遍历每题的 "答案行 → 下一题答案行" 区间，抓详解
    for idx_pos, ans_line_i in enumerate(answer_line_indices):
        m = INDEP_RE_check.match(lines_text[ans_line_i])
        if not m:
            continue
        q_no = m.group(1)
        end_i = answer_line_indices[idx_pos + 1] if idx_pos + 1 < len(answer_line_indices) else len(lines_text)
        expl_lines = []
        for j in range(ans_line_i + 1, end_i):
            t = lines_text[j]
            if not t:
                continue
            # 板块标题停止
            if any(p.match(t) for p in STOP_PATTERNS) and not any(t.startswith(mk) for mk in EXPLANATION_MARKERS):
                break
            expl_lines.append(t)
        if expl_lines:
            # 拼接：去掉开头的 "【详解】" 标记，保留正文
            merged = " ".join(expl_lines)
            for mk in EXPLANATION_MARKERS:
                merged = merged.replace(mk, "")
            # 去掉【点睛】【解析】等尾部杂质
            merged = re.sub(r"【[^】]*】", "", merged)
            merged = re.sub(r"^[A-H]\s*", "", merged)  # 开头多冒的 "A " "B " 等字母
            merged = merged.strip(" 。.!！?？")
            # "略" 或太短的丢掉，让模板兜底
            if merged and not merged.startswith("略") and len(merged) >= 8:
                explanations[q_no] = merged

    # 4.5) 详解块内「51、T」「52、F」形式，补回填主答案区漏掉的题号答案（纯字母 T/F/A-H）
    DETAIL_LETTER_RE = re.compile(r"(\d{1,3})\s*[、,，]\s*([A-Ha-hTtFf]{1,4})(?=\s|$|[。.．、])")
    for ln in lines_text:
        for m in DETAIL_LETTER_RE.finditer(ln):
            n, v = m.group(1), m.group(2).upper()
            if n not in answers:
                answers[n] = v

    # 5) 范文抽取：书面表达/写作标题后，到评分参考/页码/下一大题之前的连续英文段落
    essays: dict[str, str] = {}
    essay_start = None
    for i, ln in enumerate(lines_text):
        if re.search(r"书面表达|写作|参考范文|例文|参考作文", ln) and not re.match(r"^\s*\d", ln):
            essay_start = i + 1
            break
    if essay_start is not None:
        buf = []
        stop_re = re.compile(r"主观题评分|评分参考|评分原则|评分标准|第\s*\d+\s*页|^[一二三四五六七八九十]+[、.．]|^[A-G][．.．]\s*(回答问题|书面表达|听)")
        for j in range(essay_start, len(lines_text)):
            t = lines_text[j]
            if stop_re.search(t):
                break
            buf.append(t)
        essay_text = "\n".join(b for b in buf if b).strip()
        # 至少含足够英文词句才算范文，避免把评分要点误当范文
        en_words = re.findall(r"[A-Za-z]+", essay_text)
        if essay_text and len(en_words) >= 20 and len(essay_text) >= 30:
            essays["应用文"] = essay_text

    return answers, {"dirty": dirty, "total": len(answers), "explanations": explanations, "essays": essays}
