"""文档提取、题目结构化与答案匹配。

针对真实高考卷做过针对性处理：
- pdfplumber 收紧 x_tolerance，避免英文单词粘连成 "Whois theman"；
- 答案区间支持 A~G（七选五），避免 "36-40 CFADB" 整行解析失败；
- 试卷按"第X部分 / 第X节"切分，说明文字不会混进题干；
- 完形填空、七选五、语法填空的题号内嵌在文章里，需要独立解析；
- 阅读理解的 A/B/C/D 每篇文章单独成篇，按段落回填语篇栏。
"""
from __future__ import annotations

import re
from pathlib import Path

from .reflow import reflow_paragraphs, reflow_text

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".gif"}
ANSWER_MARKERS = [
    "参考答案", "答案与解析", "答案及解析", "答案解析", "答案区", "答案：", "答案:",
    "参考答案：", "参考答案:", "answer key", "answers", "key",
]


def _sniff_kind(path: Path) -> str:
    """按文件头判断文件类型。

    扩展名可能被截断或改错（比如长文件名把 .pdf 切掉了），
    只认扩展名会把 PDF 当纯文本读出一堆乱码。
    """
    try:
        with path.open("rb") as f:
            head = f.read(8)
    except Exception:
        return ""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        return "docx"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "doc"
    if head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG"):
        return "image"
    return ""


def extract_text(path: str | Path) -> str:
    """把 PDF / Word / 文本 / 图片统一转成文本。识别失败时返回空串，不抛异常。"""
    p = Path(path)
    ext = p.suffix.lower()
    kind = _sniff_kind(p)
    try:
        if ext in {".txt", ".md"}:
            return p.read_text(encoding="utf-8", errors="ignore")
        if kind == "docx" or (ext == ".docx" and not kind):
            from docx import Document
            doc = Document(str(p))
            parts = [x.text for x in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    parts.append("\t".join(c.text for c in row.cells))
            return "\n".join(parts)
        if kind == "pdf" or (ext == ".pdf" and not kind):
            import pdfplumber
            pages = []
            with pdfplumber.open(str(p)) as pdf:
                for page in pdf.pages:
                    # 默认 x_tolerance=3 会把英文单词粘连成 "Whois theman"，
                    # 收紧到 1.2 才能还原正常空格。
                    pages.append(page.extract_text(x_tolerance=1.2) or "")
            return "\n".join(pages)
        if kind == "image" or ext in IMAGE_EXTS:
            try:
                import pytesseract
                from PIL import Image
                return pytesseract.image_to_string(Image.open(str(p)))
            except Exception:
                return ""
        if kind == "doc":
            return ""  # 老式 .doc 不支持，宁可返回空串也不要吐乱码
        return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def clean_text(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _normalize_answer_text(text: str) -> str:
    return (text or "").replace("Ａ", "A").replace("Ｂ", "B").replace("Ｃ", "C").replace("Ｄ", "D") \
        .replace("．", ".").replace("：", ":").replace("，", ",").replace("；", ";")


def split_answer_section(text: str) -> tuple[str, str]:
    """返回 (试卷正文, 答案区文本)。找不到答案区时答案区为空。

    取第一个答案区 marker（"参考答案" / "答案解析" / "answer key" 等）作为切分点，
    因为答案节一旦开始后面就是答案列表和解析，取最后一个 marker 会把中间的答案块漏掉。

    判定逻辑：marker 所在行必须是答案区标题行（短、无正文标点、marker 占主要位置），
    避免正文里的 "答案" "key" 等字误触发。
    """
    t = _normalize_answer_text(text)
    positions: list[tuple[int, int]] = []  # (优先级, 位置)
    # 复合/较长 marker 优先匹配（避免短 marker 在正文里误伤）
    # 注意："key" "answers" 这类短 marker 极易在正文里出现，已剔除
    PRIORITY_MARKERS = [
        "参考答案及评分参考", "参考答案及解析", "答案及评分参考",
        "参考答案与评分标准", "答案与评分标准", "英语试题参考答案",
        "参考答案", "答案与解析", "答案及解析", "答案解析",
        "参考答案：", "参考答案:",
        "answer key",
    ]
    for pri, marker in enumerate(PRIORITY_MARKERS):
        for m in re.finditer(re.escape(marker), t, flags=re.I):
            pos = m.start()
            if pos == 0:
                positions.append((pri, pos))
                continue
            line_start = t.rfind("\n", 0, pos) + 1
            line = t[line_start:pos + len(marker)]
            # marker 在行首附近（从行首到 marker 之间 ≤ 20 字），
            # 且整行不含正文标点（逗号句号分号冒号）——判定为标题行
            if pos - line_start <= 20 and not re.search(r"[。,.;：:，]", line):
                positions.append((pri, pos))
    if not positions:
        return t, ""
    # 取优先级最高（pri 最小）的 marker 里最靠前的位置
    _, pos = min(positions, key=lambda x: (x[0], x[1]))
    return t[:pos].strip(), t[pos:].strip()


# ---------------------------------------------------------------- 答案解析
# 选项字母放宽到 A-H：部分卷子有 8 个选项；判断题用 T/F，单独一条规则处理。
RANGE_ANSWER_RE = re.compile(r"(\d{1,3})\s*[-—~至]\s*(\d{1,3})\s*[.．:：]?\s*([A-Ha-h]{1,})(?![A-Za-z0-9])")
LETTER_ANSWER_RE = re.compile(r"(?:^|[\s;；,，])(\d{1,3})\s*[.．、:：]?\s*([A-Ha-h]{1,4})\b", re.M)
# 判断题："1. T  2. F"
TF_ANSWER_RE = re.compile(r"(?:^|[\s;；,，])(\d{1,3})\s*[.．、:：]\s*(T|F)\b", re.M)
# 词/短语答案（语法填空）："56. to be held" "62. Drawn"
WORD_ANSWER_RE = re.compile(r"(\d{1,3})\s*[.．]\s*([A-Za-z][A-Za-z'\-]*(?:\s+[A-Za-z'\-]+){0,3})")


def parse_answer_text(text: str) -> dict[str, str]:
    """解析 1.A 2.B / 1-5 ABBCA / 表格题号+答案 / 纯字母串 / 词答案 等常见格式。"""
    t = _normalize_answer_text(clean_text(text))
    if not t:
        return {}
    answers: dict[str, str] = {}

    # ---- 0. 表格两行格式（广东中考卷特色）----
    #   题号 1 2 3 4 5
    #   答案 B A C B A
    #   题号 21 22 23 24 25
    #   答案 Friday west 2/two notebook empty
    lines = t.splitlines()
    for i in range(len(lines) - 1):
        ln = lines[i].strip()
        # 题号行：以"题号"开头，后跟至少 2 个数字
        m_nums = re.match(r"^题号\s*[:：]?\s*(\d[\d\s]*)$", ln)
        if not m_nums:
            continue
        nums = re.findall(r"\d{1,3}", m_nums.group(1))
        if len(nums) < 2:
            continue
        # 下一行：以"答案"开头
        ans_line = lines[i + 1].strip()
        m_ans = re.match(r"^答案\s*[:：]?\s*(.+)$", ans_line)
        if not m_ans:
            continue
        ans_content = m_ans.group(1).strip()
        # 按空白拆分答案项（字母、词、短语都行）
        ans_items = ans_content.split()
        # 数量必须匹配
        if len(ans_items) != len(nums):
            continue
        for n, a in zip(nums, ans_items):
            val = a.strip().upper() if re.fullmatch(r"[A-Ha-h]{1,4}", a) else a.strip()
            answers.setdefault(n, val)

    # 1-5 ABBCA / 36-40 CFADB
    # 字母范围放宽到 A-G：七选五选项是 A~G，只允许 A-D 会让整行匹配失败。
    for m in RANGE_ANSWER_RE.finditer(t):
        start, end = int(m.group(1)), int(m.group(2))
        letters = list(m.group(3))
        if end < start or end - start + 1 != len(letters):
            continue
        for i, letter in enumerate(letters):
            answers.setdefault(str(start + i), letter.upper())

    # 词/短语答案：单个字母或纯大写字母串（多选）交给 LETTER_ANSWER_RE 处理
    for m in WORD_ANSWER_RE.finditer(t):
        val = m.group(2).strip()
        if len(val) == 1 and val.isalpha():
            continue  # 单个字母交给 LETTER_ANSWER_RE 处理
        if val.isupper() and len(val) <= 4 and val.isalpha():
            continue  # 多选答案（如 "AC"）交给 LETTER_ANSWER_RE 处理
        if "?" in val or "?" in val or len(val) > 40:
            continue
        answers.setdefault(m.group(1), val)

    # 1.A / 1. A / 1、A / 1: A / 1. AC（多选）
    for m in LETTER_ANSWER_RE.finditer(t):
        answers.setdefault(m.group(1), m.group(2).upper())

    # 判断题：1. T  2. F
    for m in TF_ANSWER_RE.finditer(t):
        answers.setdefault(m.group(1), m.group(2).upper())

    # 纯字母序列行（ABBCA），按顺序补到尚未匹配的题号
    used = set(int(k) for k in answers if k.isdigit())
    next_no = 1
    for line in t.splitlines():
        line = line.strip()
        if re.fullmatch(r"[A-Ha-h][A-Ha-h\s]{1,}", line):
            letters = re.findall(r"[A-Ha-h]", line)
            if len(letters) >= 2:
                while next_no in used:
                    next_no += 1
                for letter in letters:
                    answers.setdefault(str(next_no), letter.upper())
                    used.add(next_no)
                    next_no += 1

    return answers


# 听力原文的分段标题："Text 1" "Text One" "第1段" "Conversation 2" "Dialogue 3" 等
_TRANSCRIPT_HEAD_RE = re.compile(
    r"^(?:Text|Conversation|Dialogue|Segment|Track)\s*(?:\d+|[A-Za-z]+)?\s*$"
    r"|^第\s*[0-9一二三四五六七八九十]+\s*[段篇节]\s*$"
    r"|^Part\s*\d+\s*$",
    re.I,
)
# 听力原文每行开头的说话人标签
_SPEAKER_LINE_RE = re.compile(
    r"^\s*(?:[MW]\s*[:：]|Man\s*[:：]|Woman\s*[:：]|Boy\s*[:：]|Girl\s*[:：]|"
    r"Speaker\s*\d*\s*[:：])",
    re.I,
)


def _split_transcripts_by_speaker(lines: list[str]) -> list[dict]:
    """没有编号标题时，按说话人标签把听力原文切块。

    每遇到一行以 "M:" / "W:" 开头且当前块已经收集到内容，就认为新的一段开始了。
    """
    blocks: list[list[str]] = []
    cur: list[str] = []
    seen_speaker = False
    for raw in lines:
        s = (raw or "").strip()
        if not s:
            continue
        if _SPEAKER_LINE_RE.match(s):
            if seen_speaker:
                blocks.append(cur)
                cur = []
            seen_speaker = True
        cur.append(s)
    if cur:
        blocks.append(cur)
    out = []
    for i, b in enumerate(blocks, 1):
        text = "\n".join(b).strip()
        if len(text) >= 20:
            out.append({"title": f"Text {i}", "text": text})
    return out


def _normalize_essay(raw: str) -> str:
    """把参考范文整理成正常段落。

    答案 PDF 里的范文是**排版折行**的：每行断在版心宽度处，一句话被拆成
    "…meet her | boyfriend. Emily hesitated for a | moment," 这样好几段。
    前端按行渲染，于是屏幕上全是断在半句话中间的短行、行末一片空白——
    看起来就像"字符之间有好多空格"。

    这里做两件事：
    1. 去掉页码残留（单独一行的纯数字，PDF 抽出来会混进正文末尾）
    2. 用段落重建把物理折行接回语义段落
    """
    lines: list[str] = []
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        # 页码/页眉页脚残留：单独一行的纯数字
        if re.fullmatch(r"[-—–_\s]*\d{1,3}[-—–_\s]*", s):
            continue
        lines.append(s)
    if not lines:
        return ""
    text = ""
    try:
        text = reflow_text("\n".join(lines))
    except Exception:
        text = " ".join(lines)
    # 挤掉多余空格（PDF 两端对齐时词间可能被塞进多个空格）
    text = re.sub(r"[ \t\u3000]{2,}", " ", text)
    return text.strip()


def parse_answer_document(text: str) -> dict:
    """解析答案文件：答案 + 听力原文 + 参考范文。"""
    t = clean_text(text)
    _, area = split_answer_section(t)
    source = area or t
    result = {"answers": parse_answer_text(source), "transcripts": [], "essays": {}}

    lines = source.splitlines()
    # 听力原文
    try:
        idx = next(i for i, l in enumerate(lines) if l.strip().startswith("听力原文"))
    except StopIteration:
        idx = None
    if idx is not None:
        block = lines[idx + 1:]
        cur_title = ""
        cur_body: list[str] = []
        for line in block:
            s = line.strip()
            if _TRANSCRIPT_HEAD_RE.match(s) and len(s) <= 30:
                if cur_title:
                    result["transcripts"].append({"title": cur_title, "text": "\n".join(cur_body).strip()})
                cur_title, cur_body = s, []
            elif cur_title:
                cur_body.append(s)
        if cur_title:
            result["transcripts"].append({"title": cur_title, "text": "\n".join(cur_body).strip()})
        if not result["transcripts"]:
            # 答案卷没给"Text 1 / 第1段"这类编号时，按说话人标签切块
            result["transcripts"] = _split_transcripts_by_speaker(block)

    # 参考范文：按行扫描，"应用文例文"/"读后续写例文" 之后到下一个标题为止
    essay_titles = {"应用文例文": "应用文", "读后续写例文": "读后续写"}
    stop_titles = ("听力原文", "Text", "应用文", "读后续写", "参考答案", "阅读下面", "注意")
    cur_label = None
    cur_body: list[str] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s in essay_titles:
            if cur_label:
                result["essays"][cur_label] = "\n".join(cur_body).strip()
            cur_label = essay_titles[s]
            cur_body = []
            continue
        if cur_label:
            if any(s.startswith(t) for t in stop_titles) and s not in essay_titles.values():
                result["essays"][cur_label] = "\n".join(cur_body).strip()
                cur_label = None
                cur_body = []
                continue
            cur_body.append(s)
    if cur_label:
        result["essays"][cur_label] = "\n".join(cur_body).strip()

    # 范文统一整理成正常段落（去掉 PDF 折行与页码残留）
    for _k, _v in list(result["essays"].items()):
        result["essays"][_k] = _normalize_essay(_v)

    return result


# ---------------------------------------------------------------- 结构化
QUESTION_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）:：]\s*(.+)$")
OPTION_RE = re.compile(r"^\s*([A-G])\s*[.．、)）:：]\s*(.+)$")
# 章节标题要兼容多种写法："第一部分" "第1部分" "Part 1" "Section A" "一、阅读理解"
PART_RE = re.compile(r"^第\s*([一二三四五六七八九十百]+|\d{1,2})\s*部分\s*(.*)$")
SUBPART_RE = re.compile(r"^第\s*([一二三四五六七八九十百]+|\d{1,2})\s*节\s*(.*)$")
# 中文序号章节标题："一、阅读理解" "十一、写作" "三.单项选择"
CN_SECTION_RE = re.compile(r"^([一二三四五六七八九十百]+)\s*[、.．]\s*(.*)$")
# 英文/字母章节标题："Part 1  Listening" "Section A  Reading"
# 限定 part/section 后必须是数字或单个大写字母，避免把正文里的 "Part of ..." 误当标题
EN_SECTION_RE = re.compile(r"^(?:part|section)\s*(\d{1,2}|[A-H])\b[\s:.：]*(.{0,40})$", re.I)
# 内嵌题号（填空型文章）："The 41 that people..." "them 56 (hold)"
BLANK_NUM_RE = re.compile(r"(?<=\s)(\d{1,3})(?!\d)(?=\s|\()")

INSTRUCTION_PATTERNS = [
    r"^听下面", r"^阅读下面", r"^阅读下列", r"^从每题所给的", r"^从短文后的选项中",
    r"^选项中有", r"^每段对话", r"^听每段", r"^回答有关小题", r"^在空白处填入",
    r"^请按如下格式", r"^第[一二三四五六七八九十]+部分", r"^第[一二三四五六七八九十]+节",
    r"^[一二三四五六七八九十]+、", r"^（?共\s*\d+\s*小题", r"^题目", r"^注意\s*[:：]",
    r"^\d+[.．、]\s*写作词数", r"^\d+[.．、]\s*请按如下格式",
    # —— 以下为泛化补充：不同卷子的说明行写法差异很大 ——
    r"^下面每题", r"^每小题", r"^共\s*\d+\s*小题", r"^根据短文", r"^阅读下面各篇",
    r"^请从", r"^在各小题", r"^从下面", r"^用适当的词", r"^括号内", r"^填入空格",
    r"^选出", r"^选出最佳", r"^选择", r"^将答案", r"^答题", r"^标出",
    r"^阅读短文", r"^听下面各段", r"^你将听到", r"^你还会听到",
    r"^[（(]\s*\d+\s*[)）]\s*$", r"^完成下列", r"^完成阅读", r"^任务\s*[:：]", r"^要求\s*[:：]",
]

# 题型关键词：顺序敏感，越具体的越靠前
SECTION_KEYWORDS = {
    # —— 阅读类 ——
    "阅读理解": "reading", "任务型阅读": "reading", "信息匹配": "reading",
    "短文阅读": "reading", "语篇填空": "reading", "阅读": "reading",
    # —— 完形 / 七选五 ——
    "完形填空": "cloze", "完形": "cloze",
    "七选五": "seven_choose_five", "句子还原": "seven_choose_five", "五选二": "seven_choose_five",
    "选词填空": "cloze",
    # —— 语法填空 / 改错 / 拼写 ——
    "用所给词的适当形式": "fill", "语法填空": "fill", "单词填空": "fill",
    "短文改错": "fill", "单词拼写": "fill", "填空": "fill",
    # —— 听力 ——
    "听力理解": "listening", "听力": "listening",
    # —— 写作 ——
    "书面表达": "writing", "应用文写作": "writing", "读后续写": "writing",
    "看图写话": "writing", "写作": "writing",
    # —— 翻译 ——
    "汉译英": "translation", "英译汉": "translation", "翻译": "translation",
    # —— 单选 ——
    "单项选择填空": "choice", "单项选择": "choice", "选择填空": "choice", "单项填空": "choice",
}

PASSAGE_TYPES = {"reading", "cloze", "seven_choose_five", "fill"}


def split_inline_options(text: str) -> list[str]:
    """把 'A. get  B. gets  C. got' 这种同一行多选项拆开。

    选项标记后允许零个或多个空白（PDF 里常见 B．did 连在一起没空格的情况）。
    后面的 \S 确保标记后紧跟实质内容，防止正文里的 "202B.C.-A.D.220" 被误切。
    """
    parts = re.split(r"(?=(?:^|\s)(?=[A-G]\s*[.．、)）]\s*\S))", text or "")
    return [p.strip() for p in parts if re.match(r"^[A-G]\s*[.．、)）]\s*\S", p.strip())]


def _is_instruction(line: str) -> bool:
    """判断一行是否是试卷说明文字（不能进题干）。"""
    s = (line or "").strip()
    if not s:
        return True
    for pat in INSTRUCTION_PATTERNS:
        if re.match(pat, s):
            return True
    if re.match(r"^（?共\s*\d+", s) or re.match(r"^[（(].*[）)]$", s):
        return True
    return False


_SENT_END_CHARS = ("。", "．", ".", "！", "!", "？", "?", "：", ":", "；", ";")
# 说明行折行后剩下的续行：太短、不是选项行、也不是带题号的题目行
_CONT_QUESTION_RE = re.compile(r"^\s*\d{1,3}\s*[.．、)）]\s*\S")
_CONT_OPTION_RE = re.compile(r"^\s*[A-G]\s*[.．、)）]\s*\S")


def strip_instructions(lines: list[str]) -> list[str]:
    """剔除说明文字，并连带剔除被 PDF 折行的"说明续行"。

    卷面说明常常被排版折成两行：

        阅读下面短文，从短文后的选项中选出可以填入空白处的最佳选项。选项中有两个选项是
        多余的。

    第一行能命中"阅读下面"，第二行"多余的。"却命中不了任何说明特征，
    于是它会被当成正文并进语篇——学生看到的文章开头就莫名其妙多出三个字。
    判据：上一行是说明且句子还没结束（不以句末标点收尾），当前行又不是选项行/题目行，
    就认为它是说明的续行。
    """
    out: list[str] = []
    open_instr = False   # 上一条是说明，且句子尚未结束
    for raw in lines:
        s = (raw or "").strip()
        if not s:
            out.append(raw)
            continue
        if _is_instruction(s):
            open_instr = not s.endswith(_SENT_END_CHARS)
            continue
        if open_instr and len(s) <= 60 and not _CONT_QUESTION_RE.match(s) and not _CONT_OPTION_RE.match(s):
            open_instr = not s.endswith(_SENT_END_CHARS)
            continue
        open_instr = False
        out.append(raw)
    return out


def _infer_from_content(lines: list[str]) -> str:
    """题型关键词一个都没命中时，用题目结构特征兜底推断。

    没有这一步，标题写法稍特殊的一章就会被判成 other，整章题目直接丢失 ——
    这是"换一份卷子就崩"的根源。
    """
    text = "\n".join(lines)
    if not text.strip():
        return "other"

    opt_lines = 0
    letters: set[str] = set()
    article_lines = 0
    for l in lines:
        s = l.strip()
        if not s:
            continue
        m = OPTION_RE.match(s)
        if m:
            opt_lines += 1
            letters.add(m.group(1))
        elif re.match(r"^[A-G]\s*[.．]", s) and len(split_inline_options(s)) >= 2:
            # 一行多个选项："A. decide B. reach C. realize D. support"
            # 必须要求行首就是选项，否则正文里的 "202B.C.-A.D.220" 会被误判
            opts = split_inline_options(s)
            opt_lines += 1
            letters.update(x[0] for x in opts)
        if len(s) > 120:
            article_lines += 1

    # 题号内嵌在正文中的次数（完形 / 语法填空 / 七选五）
    inline_nums = len(BLANK_NUM_RE.findall(text))
    inline_nums = max(inline_nums, 0)

    # 写作题特征：词数要求、分值说明
    if re.search(r"(词数|不少于|不得少于|字左右|标点)", text) and "分值" in text:
        return "writing"

    if inline_nums >= 3:
        # 共享 A-G 选项池 → 七选五
        if len(letters) >= 5:
            return "seven_choose_five"
        # 有独立选项 → 完形；无选项 → 语法填空
        return "cloze" if opt_lines >= 3 else "fill"

    if article_lines >= 1:
        return "reading"
    if opt_lines >= 3:
        return "choice"
    return "other"


def _classify(part_text: str, sub_text: str, lines: list[str]) -> str:
    """判定章节题型：说明措辞 > 标题关键词 > 结构特征兜底。"""
    blob = "\n".join(lines[:6])
    if "填入空白处" in blob and "每题所给的" in blob:
        return "cloze"
    if "从短文后的选项中" in blob or "七选五" in blob:
        return "seven_choose_five"
    if "括号内单词的正确形式" in blob or "填入适当的内容" in blob:
        return "fill"
    for source in (part_text, sub_text, blob):
        for kw, typ in SECTION_KEYWORDS.items():
            if kw in source:
                return typ
    # 兜底：靠题目结构推断，避免整章题目被丢弃
    return _infer_from_content(lines)


def _strip_page_numbers(lines: list[str]) -> list[str]:
    """PDF 提取出的整行数字通常是页码，需剔除，否则会被当成题号。"""
    return [l for l in lines if not re.fullmatch(r"\s*\d{1,3}\s*", l)]


def _split_sections(lines: list[str]) -> list[dict]:
    sections: list[dict] = []
    cur = {"part": "", "sub": "", "lines": []}
    for raw in lines:
        line = raw.strip()
        pm = PART_RE.match(line)
        sm = SUBPART_RE.match(line)
        cn = CN_SECTION_RE.match(line)
        en = EN_SECTION_RE.match(line)
        if pm or sm or cn or en:
            if cur["part"] or cur["sub"] or cur["lines"]:
                sections.append(cur)
            if pm:
                cur = {"part": line, "sub": "", "lines": []}
            elif sm:
                cur = {"part": cur["part"], "sub": line, "lines": []}
            elif en:
                cur = {"part": line, "sub": "", "lines": []}
            else:
                # "一、阅读理解" 既是大章节，也可能带子标题
                cur = {"part": line, "sub": "", "lines": []}
            continue
        cur["lines"].append(line)
    if cur["part"] or cur["sub"] or cur["lines"]:
        sections.append(cur)
    return sections


def _sentence_around(text: str, pos: int, span: int = 240) -> str:
    """截取包含 pos 的完整句子。"""
    start = max(0, pos - span)
    seg = text[start:pos]
    m = list(re.finditer(r"[.!?。！？]\s+", seg))
    if m:
        start = start + m[-1].end()
    end = min(len(text), pos + span)
    seg2 = text[pos:end]
    m2 = re.search(r"[.!?。！？](\s|$)", seg2)
    if m2:
        end = pos + m2.end()
    return text[start:end].strip()


# ---------------------------------------------------------------- 讲评题干上下文
# 真实卷面里三种填空型的空号位置完全不同：
#   完形填空  "The 41 that people only really knew Ohio for..."   —— 空号在句中
#   语法填空  "them 56 (hold) on traditional..."                 —— 空号在句中
#   七选五    "...about the works on display. 36 . The ways..."  —— 空号夹在两句之间
# 所以题干必须按句子边界切，不能靠正则猜，否则会串题或被截断。
_SENT_END_RE = re.compile(r"[.!?。！？]+[\"'”’）)\]]*(?=\s|$)")
# 常见英文缩写，避免把 "Mr. Smith" / "A.D.220" 当成句末
_ABBREV = {
    "mr", "mrs", "ms", "dr", "prof", "st", "no", "vs", "etc", "e.g", "i.e",
    "fig", "inc", "ltd", "jr", "sr", "am", "pm", "u.s", "u.k", "vol", "pp",
}
_CLAUSE_SEP_RE = re.compile(r"[,;:，；：]")
_TOKEN_RE = re.compile(r"§§(\d+)§§")


def _sentence_ends(text: str) -> list[int]:
    """返回所有句末位置（句末标点之后的下标）。

    句末标点必须后面跟空白或文末才算断句，这样 "A.D.220" 里的点不会被误判。
    """
    ends: list[int] = []
    for m in _SENT_END_RE.finditer(text):
        head = text[:m.start()]
        w = re.search(r"([A-Za-z][A-Za-z.]*)$", head)
        if w and w.group(1).lower().rstrip(".") in _ABBREV:
            continue
        ends.append(m.end())
    return ends


def _sentence_spans(text: str, ends: list[int]) -> list[tuple[int, int]]:
    """把文本切成 [(起, 止)] 的句子区间。"""
    spans: list[tuple[int, int]] = []
    start = 0
    for e in ends:
        if e > start:
            spans.append((start, e))
            start = e
    if start < len(text):
        spans.append((start, len(text)))
    return spans


def _clause_span(seg: str, rel: int, token: str, min_len: int = 24) -> tuple[int, int]:
    """在句子片段里找包含 rel 的子句。

    - 空号在子句开头时，把上一子句并进来，否则语境不足（"____ steamed dumplings…"）；
    - 子句太短继续向前合并。
    """
    cuts = [0]
    for m in _CLAUSE_SEP_RE.finditer(seg):
        cuts.append(m.end())
    cuts.append(len(seg))
    idx = len(cuts) - 2
    for i in range(len(cuts) - 1):
        if cuts[i] <= rel < cuts[i + 1]:
            idx = i
            break
    a, b = cuts[idx], cuts[idx + 1]
    head = seg[a:].lstrip()
    # 空号在子句开头（"____ steamed dumplings…"）或子句本身是续句（以小写开头）
    # 时，把上一子句并进来，否则语境不足。
    if idx > 0 and (head.startswith(token) or head[:1].islower()):
        idx -= 1
        a = cuts[idx]
    while idx > 0 and len(seg[a:b].strip()) < min_len:
        idx -= 1
        a = cuts[idx]
    if len(seg[a:b].strip()) < 16:
        a, b = 0, len(seg)
    return a, b


def _render_stem(seg: str, target: int) -> str:
    """目标空渲染成 ____，同句里其它空渲染成 ____(题号)。

    两道题因此不会看起来一模一样，同时学生一眼能看出哪里是空、哪个空是别人的。
    """
    seg = _TOKEN_RE.sub(lambda m: "____" if int(m.group(1)) == target else f"____({m.group(1)})", seg)
    seg = re.sub(r"_{3,}", "____", seg)
    seg = re.sub(r"[ \t]+", " ", seg)
    seg = re.sub(r"[,;:，；：\s]+$", "", seg)
    return seg.strip()


def _blank_context(text: str, pos: int, num: int, all_nums: set[int], typ: str = "fill",
                   ends: list[int] | None = None,
                   spans: list[tuple[int, int]] | None = None) -> str:
    """取空号所在整句上下文作为题干。

    text 中所有空号已被替换成 "§§n§§" 标记：
    - 七选五：空号夹在两句之间 → 前一句 + 空号 + 后一句；
    - 完形/语法填空：空号在句中 → 所在整句；若同句多个空，收窄到子句。
    """
    token = f"§§{num}§§"
    tlen = len(token)
    if ends is None:
        ends = _sentence_ends(text)
    if spans is None:
        spans = _sentence_spans(text, ends)

    # ---- 七选五：空号在句与句之间，题干给前后两句 ----
    if typ == "seven_choose_five":
        prev_end = max((e for e in ends if e <= pos), default=0)
        prev_start = 0
        for s, e in spans:
            if e == prev_end:
                prev_start = s
                break
        tail = text[pos + tlen:]
        m = re.match(r"^\s*[.．。]?\s*", tail)
        nxt_start = pos + tlen + (m.end() if m else 0)
        nxt_end = next((e for e in ends if e > nxt_start), len(text))
        seg = f"{text[prev_start:prev_end].strip()} {token} {text[nxt_start:nxt_end].strip()}"
        return _render_stem(seg, num)

    # ---- 完形/语法填空：取所在整句 ----
    si = 0
    for i, (s, e) in enumerate(spans):
        if s <= pos < e:
            si = i
            break
    s0, e0 = spans[si]
    seg = text[s0:e0]
    # 语法填空是词级挖空，收窄到所在子句更好用；
    # 完形填空的分析单位就是整句，保持整句。
    if typ == "fill" and len(_TOKEN_RE.findall(seg)) > 1:
        a, b = _clause_span(seg, pos - s0, token)
        seg = seg[a:b]
    return _render_stem(seg, num)


def _blank_numbers(article: str) -> list[tuple[int, int]]:
    """文章内嵌的空号，返回 [(数字, 位置)]。"""
    out = []
    for m in BLANK_NUM_RE.finditer(article):
        out.append((int(m.group(1)), m.start()))
    return out


def _pick_contiguous(nums: list[int]) -> list[int]:
    """从候选题号里挑出最长的一段连续递增序列。"""
    if not nums:
        return []
    best, cur = [], []
    prev = None
    for n in nums:
        if prev is not None and n == prev + 1:
            cur.append(n)
        else:
            cur = [n]
        if len(cur) > len(best):
            best = list(cur)
        prev = n
    return best


def _parse_block_section(sec: dict, typ: str, answer_map: dict) -> list[dict]:
    """常规题型：听力、阅读理解。每个选项块一题，语篇按文章回填。

    阅读理解 A/B/C/D 每篇文章自成一篇，遇到单字母标记行（A、B、C…）就切一篇，
    否则后面的题目会共用第一篇文章。
    """
    questions: list[dict] = []
    current: dict | None = None
    pending: list[str] = []       # 自上一题之后积累的文字（可能是新文章）
    cur_passage = ""              # 当前生效的语篇
    seen: set[str] = set()
    marker_re = re.compile(r"^[A-H]\s*[.．、]?$")   # 独占一行的分篇标记："A" / "B." / "C、"
    sec_lines = strip_instructions(sec["lines"])

    def _build_passage(lines: list[str]) -> str:
        """把累积的物理行组装成语篇。

        PDF 抽出来的行是排版折行（每行约 95 字符就断），不是段落。
        直接拼接会让学生看到每行都断在半句话中间，所以这里重建段落。
        分篇标记（A/B/C/D）单独保留在首行。
        """
        marker = ""
        body = [l for l in lines if l.strip()]
        if body and re.match(r"^[A-H]\s*[.．、]?$", body[0].strip()):
            marker = body[0].strip()
            body = body[1:]
        paras = [p for p in reflow_paragraphs(body) if p != ""]
        text = "\n\n".join(paras)
        return (marker + "\n\n" + text) if marker else text

    def new_question(qid: str, stem_text: str, options: list[str]) -> dict:
        nonlocal cur_passage, pending
        ans = answer_map.get(qid, "")
        passage = cur_passage
        new_text = _build_passage(pending)
        if len(new_text) >= 40:
            cur_passage = new_text
            passage = new_text
        pending = []
        return {
            "questionId": qid,
            "type": typ,
            # 听力题没有"原文语篇"，讲解要用听力原文，放到 transcript 字段
            "passage": "" if typ == "listening" else passage,
            "stem": stem_text,
            "options": options,
            "answer": ans or "",
            "answerSource": "original" if ans else "ai",
            "analysis": "", "evidence": "",
            "confidence": "high",
            "knowledgePoints": [], "errorCause": "", "errorAdvice": "", "variant": "",
            "gist": "", "longSentence": "", "vocab": "",
            "referenceEssay": "", "referenceTranslation": "", "transcript": "",
            "studentAnswer": "", "isCorrect": None,
        }

    for raw in sec_lines:
        line = raw.strip()
        if not line:
            continue
        # 阅读理解的文章标记（A/B/C/D）：单独成篇的信号。
        # 见到标记就把已积累的文字封成一篇语篇，后面的题目都用它。
        if typ == "reading" and marker_re.match(line):
            if current is not None:
                questions.append(current)
                current = None
            cur_passage = _build_passage(pending)
            pending = [line]
            continue
        qm = QUESTION_RE.match(line)
        if qm:
            qid = qm.group(1)
            if qid in seen:
                continue
            seen.add(qid)
            if current is not None:
                questions.append(current)
            rest = qm.group(2).strip()
            om = OPTION_RE.match(rest)
            current = new_question(qid, "" if om else rest, split_inline_options(rest) if om else [])
            continue
        if current is None:
            pending.append(line)
            continue
        if OPTION_RE.match(line):
            current["options"].extend(split_inline_options(line))
            continue
        current["stem"] = (current["stem"] + "\n" + line).strip()

    if current is not None:
        questions.append(current)
    return questions


def _parse_article_section(sec: dict, typ: str, answer_map: dict, known: set[int]) -> list[dict]:
    """填空型章节：完形填空、七选五、语法填空。题号内嵌在文章里。"""
    lines = [l.strip() for l in strip_instructions(sec["lines"]) if l.strip()]

    # 拆出"每题独立选项"的区块（完形：41. A. fantasy B. prejudice ...）
    per_q_options: dict[str, list[str]] = {}
    shared_options: list[str] = []
    article_lines: list[str] = []
    for line in lines:
        m = re.match(r"^(\d{1,3})\s*[.．]\s*([A-G]\s*[.．].*)$", line)
        if m:
            per_q_options.setdefault(m.group(1), []).extend(split_inline_options(m.group(2)))
            continue
        inline = split_inline_options(line)
        # 共享选项池：行首必须是选项标记。
        # 不能只看"行内出现几个 A./B."，否则正文里的 "Dynasty (202B.C.-A.D.220)"
        # 会被误判成选项行整行丢掉（曾导致语法填空少 4 题）。
        if inline and re.match(r"^[A-G]\s*[.．]", line):
            shared_options.extend(inline)
            continue
        # 选项池之后如果还有正文（选词填空常把选项放在文章前），必须保留
        article_lines.append(line)

    # 重建段落：PDF 的行是排版折行，直接用空格拼接会把段落边界也抹掉，
    # 七选五这类题需要靠段落边界判断上下文。
    article = "\n\n".join(p for p in reflow_paragraphs(article_lines) if p != "")
    article = re.sub(r"[ \t]+", " ", article).strip()

    blanks = _blank_numbers(article)
    candidates = [n for n, _ in blanks]

    # 题号来源优先级：答案文件已知题号 > 每题选项区块 > 连续序列
    numbers: list[int] = []
    if known:
        hit = sorted(n for n in known if n in candidates)
        # 只保留最长的一段连续递增，避免答案文件里的其它题号混进来
        if len(hit) >= 2:
            numbers = _pick_contiguous(hit)
    if not numbers and per_q_options:
        numbers = sorted(int(k) for k in per_q_options)
    if not numbers:
        numbers = _pick_contiguous(candidates)
    if not numbers:
        return []

    # 先把每个空号替换成唯一标记，再按句子边界切题干。
    # 这样 "3.____" 里的句点不会被误判成句末，句子边界也不会跨越空号。
    marked = article
    for n in numbers:
        pat = re.compile(rf"(?<![\d.]){n}(?![\d])")
        m = pat.search(marked)
        if not m:
            continue
        end = m.end()
        # "3.____" 这种写法：题号后的点和下划线属于题号本身，一并吃掉
        tail_match = re.match(r"[.．][_＿]{1,}", marked[end:])
        if tail_match:
            end += tail_match.end()
        token = f"§§{n}§§"
        marked = marked[:m.start()] + token + marked[end:]

    ends = _sentence_ends(marked)
    spans = _sentence_spans(marked, ends)

    # 把已确认的空号位置改写成显式占位符，前端按占位符渲染。
    #
    # 为什么需要这一步：前端原本靠"语篇里出现了某个数字，且该数字在空号表里"
    # 来判断哪里要画空格。如果正文里恰好有一个数字等于某个空号（例如
    # 完形第 50 空，而正文提到 "50 years"），那个数字会被误画成空格。
    #
    # 解析层已经精确定位了每个空号（上面的 §§n§§ 标记），所以直接把它
    # 换成占位符交给前端，前端就不需要再猜了——数字一律按正文原样显示。
    passage_out = marked
    for n in numbers:
        passage_out = passage_out.replace(f"§§{n}§§", f"␞{n}␞")
    # 兜底：万一某个空号没被标记到（理论上不会），保持原样
    passage_out = re.sub(r"§§(\d{1,3})§§", r"␞\1␞", passage_out)

    questions: list[dict] = []
    for n in numbers:
        ans = answer_map.get(str(n), "")
        pos = marked.find(f"§§{n}§§")
        if pos < 0:
            continue
        stem = _blank_context(marked, pos, n, set(numbers), typ, ends, spans)
        opts = per_q_options.get(str(n), shared_options if len(shared_options) >= 3 else [])
        questions.append({
            "questionId": str(n),
            "type": typ,
            "passage": passage_out,
            "stem": stem,
            "options": opts,
            "answer": ans or "",
            "answerSource": "original" if ans else "ai",
            "analysis": "", "evidence": "",
            "confidence": "high",
            "knowledgePoints": [], "errorCause": "", "errorAdvice": "", "variant": "",
            "gist": "", "longSentence": "", "vocab": "",
            "referenceEssay": "", "referenceTranslation": "", "transcript": "",
            "studentAnswer": "", "isCorrect": None,
        })
    return questions


_NUM_ITEM = re.compile(r"^\s*\d+[.．、]\s*")


def _reflow_requirement(lines: list[str]) -> str:
    """把写作要求里的**排版折行**合并掉，同时保留 "1./2." 这类编号条目独立成行。

    PDF 里写作要求常常被排版硬切成两行，例如：

        你校英文报"Opinion"栏目正在进行征稿,请你就未来大学生活的三个要素:学习（study）、
        睡眠（sleep）和社交（socialize）,按重要性排序,并阐述理由。
        1.写作词数应为 80 左右;
        2.请按如下格式在答题纸相应位置作答。

    直接拼起来，题干里就留着一条断在半句话中间的换行（前端 pre-wrap 原样渲染，
    学生看到的是"三个要素:学习（study）、" 后面硬生生断行）。

    做法：按编号条目切组，组内做段落重建（把折行接回一起），组与组之间保持换行。
    """
    groups: list[list[str]] = []
    cur: list[str] = []
    for ln in lines:
        s = (ln or "").strip()
        if not s:
            continue
        if _NUM_ITEM.match(s) and cur:
            groups.append(cur)
            cur = [s]
        else:
            cur.append(s)
    if cur:
        groups.append(cur)

    out: list[str] = []
    for g in groups:
        text = ""
        try:
            text = reflow_text("\n".join(g))
        except Exception:
            text = ""
        if not text.strip():
            text = " ".join(g)
        out.append(text.strip())
    return "\n".join(out)


def _parse_writing_section(sec: dict, typ: str, start_id: int) -> list[dict]:
    """写作章节没有编号题，用整段要求作为一道大题。

    写作章节常有两节（应用文 + 读后续写），这里要区分处理：

    * 应用文（Opinion 栏目、书信等）：题干就是中文写作要求，无材料。
    * 读后续写：卷面结构是「要求 + 材料原文 + 两段开头语 + 作答横线」。
      早期版本把**材料原文整篇塞进题干**，结果学生看到的是一屏英文故事，
      却看不到"要续写两段、开头语是什么"这些真正要讲的东西——而且题干被
      截断到 2000 字，材料尾部（正是开头语所在处）直接丢了。

    现在：材料进 passage（完整保留），要求与开头语进 stem，横线剔除。
    """
    keep: list[str] = []
    material: list[str] = []
    # 开头语：形如 "The couple suggested that Emily take a train...__________"
    openers: list[str] = []
    in_material = False

    for raw in sec["lines"]:
        s = (raw or "").strip()
        if not s or re.fullmatch(r"_{5,}", s):
            continue
        # 段落开头语：句子末尾跟着作答横线
        m = re.match(r"^(.+?)[_.．]{2,}\s*$", s)
        if m and re.search(r"[A-Za-z]", m.group(1)):
            openers.append(m.group(1).strip())
            continue
        # 读后续写：出现"阅读下面材料""续写"之后的部分是材料原文。
        # 这一步必须**在 _is_instruction 之前**——"阅读下面材料，根据其内容…"
        # 本身就是说明行，先判说明就永远不会进入材料模式，材料会被
        # 整篇塞进题干（学生看到的是一屏英文故事，看不到写作要求）。
        if re.search(r"(阅读下面材料|续写|根据其内容)", s):
            in_material = True
            keep.append(s)
            continue
        if _is_instruction(s):
            # 作答要求（词数、格式、评分标准）保留在题干里
            if re.search(r"(词数|字数|格式|评分|分值|要点|不少于|左右)", s):
                keep.append(s)
            continue
        if in_material:
            material.append(s)
        else:
            keep.append(s)

    body = _reflow_requirement(keep)
    passage = "\n".join(material).strip()
    # 读后续写的材料同样来自 PDF 排版折行，要重建段落，
    # 否则左栏会显示成一堆半句话（这正是第67题一开始"呈现不完整"的原因）。
    if passage:
        try:
            passage = reflow_text(passage)
        except Exception:
            pass
    if openers:
        body += "\n\n【续写段落开头语】\n" + "\n".join(f"第{i}段：{o}" for i, o in enumerate(openers, 1))
    body = re.sub(r"_{5,}", "", body).strip()
    if len(body) < 20 and not passage:
        return []

    is_continuation = bool(passage) or bool(openers) or bool(re.search(r"续写", body))
    return [{
        "questionId": str(start_id),
        "type": "writing",
        "passage": passage,
        "stem": body[:2000],
        "options": [],
        "answer": "见参考范文（评分以要点齐全、表达准确为准）",
        "answerSource": "original",
        "analysis": "", "evidence": "",
        "confidence": "high",
        "knowledgePoints": [], "errorCause": "", "errorAdvice": "", "variant": "",
        "gist": "", "longSentence": "", "vocab": "",
        "referenceEssay": "", "referenceTranslation": "", "transcript": "",
        "studentAnswer": "", "isCorrect": None,
        "writingKind": "continuation" if is_continuation else "opinion",
    }]


def _parse_translation_section(sec: dict, typ: str, start_id: int) -> list[dict]:
    """翻译章节：没有选项、没有固定结构，按句子（或整段）拆成一道道翻译题。

    汉译英、英译汉都走这里；此前翻译章节会落到通用分支，因为没有题号行而被整章丢弃。
    """
    rows: list[tuple[str, str]] = []
    loose: list[str] = []
    for l in sec["lines"]:
        s = l.strip()
        if not s or _is_instruction(s) or re.fullmatch(r"_{5,}", s):
            continue
        m = re.match(r"^(\d{1,3})\s*[.．、)）]\s*(.+)$", s)
        if m:
            rows.append((m.group(1), m.group(2).strip()))
        else:
            loose.append(s)

    items = list(rows)
    if loose:
        items.append(("", " ".join(loose).strip()))

    out: list[dict] = []
    for i, (qid, stem) in enumerate(items):
        if len(stem) < 5:
            continue
        out.append({
            "questionId": qid or str(start_id + i),
            "type": "translation",
            "passage": "",
            "stem": stem[:2000],
            "options": [],
            "answer": "",
            "answerSource": "ai",
            "analysis": "", "evidence": "",
            "confidence": "high",
            "knowledgePoints": [], "errorCause": "", "errorAdvice": "", "variant": "",
            "gist": "", "longSentence": "", "vocab": "",
            "referenceEssay": "", "referenceTranslation": "", "transcript": "",
            "studentAnswer": "", "isCorrect": None,
        })
    return out


def _clean_section_title(raw: str) -> str:
    """从大题标题里提取干净的板块名，去掉括号声明。

    例：'一、单项选择' → '单项选择'
        '二、用单词的适当形式填空（本题共10小题）' → '用单词的适当形式填空'
        '五、阅读理解 A' → '阅读理解'
    """
    if not raw:
        return ""
    t = raw.strip()
    # 去掉中文数字编号前缀 "一、" / "二." / "3、"
    t = re.sub(r"^[一二三四五六七八九十百零\d]+[、.．]\s*", "", t)
    # 去掉 A．/B．/C． 子大题前缀
    t = re.sub(r"^[A-G][．.、]\s*", "", t)
    # 去掉括号里的声明（含全角半角）
    t = re.sub(r"[（(][^)）]*[)）]", "", t)
    # 去掉尾部空格
    t = t.strip()
    return t


def structure_exam(text: str, name: str = "试卷", known_numbers: set[int] | None = None) -> dict:
    """把清洗后的试卷文本切成结构化题目列表。"""
    text = clean_text(text)
    body, answer_area = split_answer_section(text)
    # 只有明确的答案区才解析答案；从题干区抓答案会把手"41. A. fantasy"误当答案
    answer_map = parse_answer_text(answer_area) if answer_area else {}
    known = set(known_numbers or set())
    known |= {int(k) for k in answer_map if k.isdigit()}

    lines = _strip_page_numbers(body.splitlines())
    sections = _split_sections(lines)

    questions: list[dict] = []
    for sec_idx, sec in enumerate(sections, start=1):
        typ = _classify(sec["part"], sec["sub"], sec["lines"])
        # ★ 试卷实际大题标题 = part（非空优先）或 sub，清洗后作为板块名
        raw_title = sec.get("part") or sec.get("sub") or ""
        section_title = _clean_section_title(raw_title) or typ
        if typ in {"cloze", "seven_choose_five", "fill"}:
            sec_qs = _parse_article_section(sec, typ, answer_map, known)
        elif typ in {"writing", "translation"}:
            next_id = max([int(q["questionId"]) for q in questions if q["questionId"].isdigit()] or [0]) + 1
            if typ == "writing":
                sec_qs = _parse_writing_section(sec, typ, next_id)
            else:
                sec_qs = _parse_translation_section(sec, typ, next_id)
        else:
            sec_qs = _parse_block_section(sec, typ or "other", answer_map)
        for q in sec_qs:
            q["_secIndex"] = str(sec_idx)
            q["section_title"] = section_title   # ★ 每道题带试卷原始大题名
        questions.extend(sec_qs)

    # 去重。
    # 有些卷子各节独立从 1 开始编号（阅读第 1 题、选词填空第 1 空），
    # 直接按题号去重会成片丢题，这里对冲突题改用「节号-节内题号」重新编号。
    seen: set[str] = set()
    result = []
    for q in questions:
        qid = q["questionId"]
        if qid in seen:
            sec = q.get("_secIndex", "")
            new_id = f"{sec}-{qid}" if sec else qid
            if new_id in seen:
                continue
            q["questionId"] = new_id
            qid = new_id
        seen.add(qid)
        result.append(q)

    for q in result:
        q.pop("_secIndex", None)

    return {
        "examName": name,
        "questionCount": len(result),
        "hasAnswerKey": bool(answer_map),
        "questions": result,
        "rawText": text[:20000],
    }


def parse_answers_only(text: str) -> dict[str, str]:
    return parse_answer_text(text)
