"""v2 大题切分 + q_index 分配。

核心规则：
- 切分锚点 = 大题标题 + "本大题共 X 小题" 声明（只认声明，不认题号数字）
- 同一 section 内部 q_index 严格递增 1，断了就终止该 section
- q_index 全局唯一连续 1..N，q_no 允许重复
- 覆盖校验：所有 section 的 q_index 拼起来必须正好是 1..N，无重叠无空洞
- 模块区间存 (q_index_start, q_index_end) 两个整数，不许存字符串
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from .v2_clean import Line


# ---------------------------------------------------------------- 常量

# 主大题标题：中文序号 + 大题名（括号里的声明交给 _extract_count 单独提取）
MAIN_SECTION_RE = re.compile(
    r"^([一二三四五六七八九十百]+)[、.]\s*"
    r"(.+?)"
    r"\s*$"
)

# embed 题号：passage 中间被下划线包着，如 "____ 41 ____"（完形/短文填空格式）
EMBED_QNUM_RE = re.compile(r"_{2,}\s*(\d{1,3})\s*_{2,}")
# 短文填空 / 语法填空 / 听填信息的纯空格包围数字
# 前缀：行首或至少 1 空格；后缀：要么行尾（数字直接结尾），要么 4+ 空格后接字母/标点
# 这样能覆盖："        66        to his hometown" 和 "make sure they are        25"（行尾）两种情况
SPACE_QNUM_RE = re.compile(r"(?:(?<=^)|(?<=\s))(\d{1,3})(?=$|\s{4,}(?:[A-Za-z.,:;!?\"'）)]))")

# 独立题号行：行首 "数字." 格式
QNUM_RE = re.compile(
    r"^\s*(\d{1,3})\s*[.．、)）]\s+"
    r"(?![A-G][.．、)）](?:\s|$))"   # 负向前瞻：不能是选项行
    r"(.+)$"
)

# module_id 固定 key 表（指令六③）
MODULE_ID_MAP = {
    # 听说应用
    "听句子": "listening_a", "听对话": "listening_b",
    "听短文": "listening_c", "听填信息": "listening_d", "情景对话": "listening_e",
    # 语法选择 / 完形 / 阅读
    "语法选择": "grammar_choice",
    "完形填空": "cloze",
    "阅读理解A": "reading_a", "阅读理解B": "reading_b", "阅读理解C": "reading_c",
    # 短文填空
    "短文填空": "short_text_fill", "方框选词": "short_text_fill",
    # 读写综合
    "回答问题": "reading_answer", "书面表达": "writing",
    # 小学卷
    "单项选择": "single_choice", "用单词的适当形式填空": "word_form",
    "完成句子": "sentence_complete",
    "阅读判断": "reading_tf",
    # 阅读理解（小学卷两篇印刷都叫"阅读理解"，靠位置分 1/2）
    "阅读理解": "reading_1",
}


# ---------------------------------------------------------------- 数据结构

@dataclass
class Section:
    """一个 section = 一个大题或子大题，对应连续一段行。"""
    section_no: int = 0          # 全局 section 序号 1..M
    title_cn: str = ""           # 原始标题文本："一、听说应用（本大题共30小题..."
    section_kind: str = "main"   # main / sub
    sub_letter: str = ""         # A / B / C / ...（sub section 有值）
    declared_count: int = 0      # 标题声明的题数（如"共 10 小题"）
    lines: list[Line] = field(default_factory=list)
    body_lines: list[Line] = field(default_factory=list)  # 去掉说明行后的正文
    q_index_start: int = 0
    q_index_end: int = 0
    q_no_list: list[int] = field(default_factory=list)    # 卷面题号（允许重复）
    module_id: str = ""          # 归一化 key
    module_name: str = ""        # 显示名
    parent_title: str = ""       # 父大题（sub section 有值）


@dataclass
class SplitReport:
    sections: list[Section] = field(default_factory=list)
    total_questions: int = 0
    q_index_ok: bool = True       # 覆盖校验是否通过
    q_index_gaps: list[int] = field(default_factory=list)
    q_index_overlaps: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- 大题切分

def split_sections(lines: list[Line]) -> list[Section]:
    """按大题标题 + 声明题数，把清洗后的行切成 Section 列表。"""
    sections: list[Section] = []
    cur_main: Section | None = None
    cur_sub: Section | None = None
    sec_counter = 0

    # 子大题标题识别：A．听句子（本题共5小题...  /  A．回答问题（本题共5小题...
    SUB_SECTION_RE = re.compile(
        r"^([A-G])[．.．]\s*(.+?)"
        r"[（(].+?(\d+)\s*[小題题分]"
        r".*$"
    )

    for ln in lines:
        if not ln.text:
            continue
        text = ln.text

        # 1) 主大题标题（一、听说应用 / 二、语法选择 / 六、阅读理解）
        m = MAIN_SECTION_RE.match(text)
        if m:
            sec_counter += 1
            count = _extract_count(text)   # 从整行里提声明题数
            cur_main = Section(
                section_no=sec_counter,
                title_cn=text,
                section_kind="main",
                declared_count=count,
                parent_title="",
            )
            sections.append(cur_main)
            cur_sub = None
            continue

        # 2) 子大题标题（省卷 A．听句子 等，必须有声明）
        m_sub = SUB_SECTION_RE.match(text)
        if m_sub and cur_main is not None:
            letter = m_sub.group(1)
            count = _extract_count(text)
            sec_counter += 1
            cur_sub = Section(
                section_no=sec_counter,
                title_cn=text,
                section_kind="sub",
                sub_letter=letter,
                declared_count=count,
                parent_title=cur_main.title_cn,
            )
            sections.append(cur_sub)
            continue

        # 3) 普通行：加到当前 section（优先 sub，否则 main）
        target = cur_sub if cur_sub else cur_main
        if target is not None:
            target.lines.append(ln)

    return sections


def _extract_count(text: str) -> int:
    """从子大题标题里提声明题数。"""
    m = re.search(r"共\s*(\d+)\s*小题", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*小题", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*分", text)
    if m:
        return int(m.group(1))
    return 0


# ---------------------------------------------------------------- 行过滤：去掉 section 内的说明行

_INSTRUCTION_PATTERNS = [
    r"^请根据", r"^请从", r"^请阅读", r"^选择符合题意", r"^选择一个最佳",
    r"^从方框内", r"^从短文后", r"^选项中有", r"^每段对话", r"^听每段",
    r"^回答有关", r"^在空白处", r"^用适当的", r"^括号内", r"^填入空格",
    r"^将答案", r"^答题", r"^标出", r"^根据短文", r"^每小题",
    r"^要求", r"^评分", r"^词数", r"^不少于", r"^左右",
]

def _is_instruction_line(text: str) -> bool:
    for pat in _INSTRUCTION_PATTERNS:
        if re.search(pat, text):
            return True
    if "答题卡" in text and len(text) < 60:
        return True
    return False


# 写作注意事项残句（被板块边界误划进阅读/完形等非写作 section 的尾巴行）
_WRITING_TAIL_KEYWORDS = [
    "答题位置", "切题", "照抄原文", "真实校名", "真实姓名", "语句连贯",
    "开头和结尾已经给出", "信息完整", "语法正确", "不计入总词数", "总词数",
]

# 卷头考试标题 / 孤立年份残行
_EXAM_TITLE_RE = re.compile(r"年广东省|学业水平考试|年广州市|年初中毕业|年高中阶段")
_YEAR_ONLY_RE = re.compile(r"^\s*\d{4}\s*$")


def _is_writing_tail_line(text: str) -> bool:
    return any(kw in text for kw in _WRITING_TAIL_KEYWORDS)


def _is_volume_header_line(text: str) -> bool:
    if _YEAR_ONLY_RE.match(text):
        return True
    return bool(_EXAM_TITLE_RE.search(text))


def filter_section_lines(sections: list[Section]) -> None:
    for sec in sections:
        kept: list[Line] = []
        for ln in sec.lines:
            if _is_instruction_line(ln.text):
                continue
            # 写作注意事项残句只从非写作 section 剔除；写作 section 内部保留要求
            if "书面表达" not in sec.title_cn and _is_writing_tail_line(ln.text):
                continue
            # 卷头考试标题 / 孤立年份残行一律剔除
            if _is_volume_header_line(ln.text):
                continue
            kept.append(ln)
        sec.body_lines = kept


# ---------------------------------------------------------------- 阅读分篇：A/B/C 三篇切开

# 独立单字母标号行（阅读篇章号 A / B / C 独占一行）
_LETTER_PART_RE = re.compile(r"^\s*([A-G])\s*$")


def split_reading_parts(sections: list[Section]) -> None:
    """把阅读主 section 按独立单字母标号行 A/B/C 拆成子篇。

    广东中考阅读理解三篇之间没有带声明题数的子标题，三篇被并进同一个 main section；
    这里按独占一行的篇章标号 A/B/C 切开，每篇独立成 sub section，题号与语篇各归各篇。
    """
    out: list[Section] = []
    for sec in sections:
        if sec.section_kind != "main" or "阅读理解" not in sec.title_cn:
            out.append(sec)
            continue

        marks: list[tuple[str, int]] = []
        for i, ln in enumerate(sec.body_lines):
            m = _LETTER_PART_RE.match(ln.text)
            if m:
                marks.append((m.group(1), i))

        if len(marks) < 2:
            out.append(sec)
            continue

        parts: list[tuple[str, list[Line]]] = []
        for k, (letter, idx) in enumerate(marks):
            start = idx + 1
            end = marks[k + 1][1] if k + 1 < len(marks) else len(sec.body_lines)
            parts.append((letter, sec.body_lines[start:end]))

        for k, (letter, body) in enumerate(parts):
            sub = Section(
                section_no=sec.section_no * 10 + k,
                title_cn=f"阅读理解{letter}",
                section_kind="sub",
                sub_letter=letter,
                declared_count=0,
                parent_title=sec.title_cn,
                lines=body,
                body_lines=body,
            )
            out.append(sub)

    sections[:] = out


# ---------------------------------------------------------------- q_index 分配

# 题号行识别：必须有"数字."且后面跟非空白（避免卷首说明里的"1.答卷前"被当题）
QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]\s*(\S.*)$")

def assign_q_index(sections: list[Section]) -> SplitReport:
    """给每个 section 内部的题号分配 q_index。

    题号来源：
    ① 独立行首题号（QNUM_RE）——正常题目
    ② passage 中间 embed 题号（EMBED_QNUM_RE）——完形/短文填空的 ____ 41 ____ 格式
    ③ 纯空格包围的 embed 题号（SPACE_QNUM_RE）——省卷短文填空格式 "        66        "
    清洗规则：
    - 去重 passage 里和选项行里都出现的题号（如 cloze 的 45）
    - 超过 declared_count 的只取前 N 个（按卷面题号升序）
    兜底规则：
    - 只给没有子大题的 main section 兜底（小学卷没有子大题，主大题直接有题）
    - 省卷主大题（一/六等有子大题的容器）不兜底，让子大题覆盖
    """
    report = SplitReport()
    global_q = 0

    # 先标记哪些 main section 有子大题
    main_has_sub: dict[int, bool] = {}  # section_no → 是否有 sub
    for i, sec in enumerate(sections):
        if sec.section_kind == "main":
            main_has_sub[sec.section_no] = False
        elif sec.section_kind == "sub":
            for j in range(i - 1, -1, -1):
                if sections[j].section_kind == "main":
                    main_has_sub[sections[j].section_no] = True
                    break

    for sec in sections:
        sec.q_no_list = []

        # ① 独立题号行
        for ln in sec.body_lines:
            m = QNUM_RE.match(ln.text)
            if m:
                sec.q_no_list.append(int(m.group(1)))

        # ② passage embed 题号（下划线包数字）
        embed_nos = []
        for ln in sec.body_lines:
            for m in EMBED_QNUM_RE.finditer(ln.text):
                n = int(m.group(1))
                if n not in sec.q_no_list and n not in embed_nos:
                    embed_nos.append(n)

        # ③ 纯空格包围的 embed 题号（省卷短文填空等）
        space_nos = []
        for ln in sec.body_lines:
            for m in SPACE_QNUM_RE.finditer(ln.text):
                n = int(m.group(1))
                if n not in sec.q_no_list and n not in embed_nos and n not in space_nos:
                    space_nos.append(n)

        sec.q_no_list.extend(embed_nos)
        sec.q_no_list.extend(space_nos)

        # ④ 去重（cloze 的 45 既在 passage 里又在选项行里）
        seen = set()
        deduped = []
        for n in sec.q_no_list:
            if n not in seen:
                seen.add(n)
                deduped.append(n)
        sec.q_no_list = deduped

        # ⑤ 超过 declared_count 的截断（按升序取前 N 个）
        if sec.declared_count > 0 and len(sec.q_no_list) > sec.declared_count:
            sec.q_no_list = sorted(sec.q_no_list)[:sec.declared_count]

        # ⑥ 兜底：没有子大题的 main section + 还没题号
        has_sub = main_has_sub.get(sec.section_no, False) if sec.section_kind == "main" else False
        if not sec.q_no_list and sec.declared_count > 0 and not has_sub:
            sec.q_no_list = list(range(1, sec.declared_count + 1))

        # q_index_start / end
        if sec.q_no_list:
            sec.q_index_start = global_q + 1
            sec.q_index_end = global_q + len(sec.q_no_list)
            global_q = sec.q_index_end
        else:
            sec.q_index_start = global_q + 1
            sec.q_index_end = global_q

    report.total_questions = global_q

    # ----- 覆盖校验 -----
    expected = set(range(1, global_q + 1))
    covered: set[int] = set()
    for sec in sections:
        if sec.q_index_end >= sec.q_index_start:
            covered.update(range(sec.q_index_start, sec.q_index_end + 1))

    report.q_index_gaps = sorted(expected - covered)
    report.q_index_overlaps = sorted([i for i in covered if list(range(1, global_q + 1)).count(i) > 1])
    report.q_index_ok = (not report.q_index_gaps) and (not report.q_index_overlaps)

    if report.q_index_gaps:
        report.warnings.append(f"q_index 空洞: {report.q_index_gaps}")
    if report.q_index_overlaps:
        report.warnings.append(f"q_index 重叠: {report.q_index_overlaps}")

    # ----- 声明题数 vs 实际题号 -----
    for sec in sections:
        if sec.declared_count and sec.q_no_list and len(sec.q_no_list) != sec.declared_count:
            report.warnings.append(
                f"Section '{sec.title_cn[:30]}' 声明 {sec.declared_count} 题, 实际题号 {len(sec.q_no_list)} 个"
            )

    return report


# ---------------------------------------------------------------- module_id 归一化

def normalize_module_ids(sections: list[Section]) -> None:
    """按标题给每个 section 分配固定 key 的 module_id。

    子大题（A．/B．…）不一律归听力：先按标题关键词匹配板块（回答问题→reading_answer、
    书面表达→writing 等），命中就用对应板块；只有标题看不出板块时才回退 listening_<letter>。
    """
    reading_counter = {"a": 0}  # 阅读理解 A/B/C 计数

    for sec in sections:
        title = sec.title_cn

        # 先按关键词匹配（覆盖子大题，避免 A．回答问题/B．书面表达 被误判成听力）
        matched = None
        for kw, mid in MODULE_ID_MAP.items():
            if kw in title:
                matched = mid
                break

        if matched == "reading_1":
            reading_counter["a"] += 1
            if reading_counter["a"] == 1:
                sec.module_id = "reading_a"
                sec.module_name = "阅读理解A"
            elif reading_counter["a"] == 2:
                sec.module_id = "reading_b"
                sec.module_name = "阅读理解B"
            elif reading_counter["a"] == 3:
                sec.module_id = "reading_c"
                sec.module_name = "阅读理解C"
            else:
                # 小学卷第二篇印刷也叫"阅读理解"
                sec.module_id = f"reading_{reading_counter['a']}"
                sec.module_name = f"阅读理解{reading_counter['a']}"
        elif matched:
            sec.module_id = matched
            sec.module_name = sec.title_cn[:40]
        elif sec.sub_letter:
            # 标题看不出板块的子大题，按字母回退到听力子项
            key = f"listening_{sec.sub_letter.lower()}"
            sec.module_id = key
            sec.module_name = sec.title_cn[:40]
        else:
            sec.module_id = "other"
            sec.module_name = sec.title_cn[:40]


# ---------------------------------------------------------------- 对外入口

def run_split(body_lines: list[Line]) -> tuple[list[Section], SplitReport]:
    sections = split_sections(body_lines)
    filter_section_lines(sections)
    split_reading_parts(sections)
    report = assign_q_index(sections)
    normalize_module_ids(sections)
    return sections, report
