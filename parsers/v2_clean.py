"""v2 版面清洗 + 答案区隔离。

顺序严格：先划答案区（从 marker 起后面全丢），再切正文，再去页眉页脚。
划区在题号扫描之前，否则答案区里的题号会被当成新题。
"""
from __future__ import annotations
import re
from pathlib import Path
import pdfplumber


# ---------------------------------------------------------------- 常量

# 答案区 marker（四个，按出现顺序取第一个命中）
ANSWER_MARKERS = [
    "【参考答案】", "参考答案", "答案与解析", "Keys",
]

# 必须整行剔除的关键词（命中任何一个 → 该行进 KF 桶）
KF_KEYWORDS = [
    "机密", "启用前", "绝密", "本试卷共", "注意事项",
    "答题卡", "条形码", "考场号", "座位号",
    "英语试题 第",  # 省卷页码："英语试题 第N页（共16页）"
]

# 卷面说明行（含这些词的短行，长度 ≤ 80）
HEADER_INFO_KEYWORDS = [
    "本试卷共", "满分", "考试用时", "注意事项",
]

# 阅读文章里混入的网页导航词（网站页眉横排菜单，英语试卷正文不会出现）
WEB_NAV_WORDS = (
    "HOME", "ARTICLES", "VIDEOS", "WRITE FOR US", "BOOK TO RECOMMEND",
    "ABOUT", "CONTACT", "SEARCH", "LOGIN", "REGISTER", "SUBSCRIBE",
)

# PDF 页面比例常量（按版面区域切页眉页脚）
HEADER_TOP_RATIO = 0.08    # 页面顶部 8% 区域 → 页眉
FOOTER_BOTTOM_RATIO = 0.08  # 页面底部 8% 区域 → 页脚

# 页眉页脚字号阈值（pt）
SMALL_FONT_THRESHOLD = 9.0


# ---------------------------------------------------------------- 结构

class Line:
    """单行数据：来自 pdfplumber extract_words 按 y 分组成的行。"""
    __slots__ = ("page", "line_no", "y", "h", "text", "bbox")

    def __init__(self, page: int, line_no: int, y: float, h: float, text: str, bbox: tuple):
        self.page = page        # 1-based
        self.line_no = line_no  # 页面内行号 1-based
        self.y = y              # 顶部 y 坐标
        self.h = h              # 行高 ≈ 字号
        self.text = text.strip()
        self.bbox = bbox

    def __repr__(self) -> str:
        return f"L{self.page}.{self.line_no} y={self.y:.0f} h={self.h:.1f} {self.text[:40]!r}"


class CleanReport:
    """清洗日志：每次解析产出一份，老师可倒查。"""
    def __init__(self):
        self.kf_removed: list[dict] = []    # 关键词剔除
        self.hf_removed: list[dict] = []   # 页眉页脚剔除
        self.page_numbers: list[dict] = []  # 纯页码剔除
        self.answer_marker: str = ""        # 命中的 marker
        self.answer_marker_page: int = 0
        self.answer_marker_line: int = 0
        self.answer_cut_at: int = 0         # 答案区起始行索引
        self.total_lines: int = 0
        self.kept_lines: int = 0

    def to_dict(self) -> dict:
        return {
            "kf_removed": self.kf_removed,
            "hf_removed": self.hf_removed,
            "page_numbers": self.page_numbers,
            "answer_marker": self.answer_marker,
            "answer_marker_page": self.answer_marker_page,
            "answer_marker_line": self.answer_marker_line,
            "total_lines": self.total_lines,
            "kept_lines": self.kept_lines,
        }


# ---------------------------------------------------------------- 核心入口

def extract_lines(pdf_path: str | Path) -> list[Line]:
    """把 PDF 每页按 y 坐标分组成 Line 列表。"""
    path = Path(pdf_path)
    lines: list[Line] = []
    with pdfplumber.open(str(path)) as doc:
        for pi, page in enumerate(doc.pages, 1):
            words = page.extract_words(keep_blank_chars=True, x_tolerance=1.2)
            if not words:
                continue
            # 按 y 坐标分组成行（y 差 < 2 视为同一行）
            groups: dict[float, list] = {}
            for w in words:
                y_key = round(w["top"], 1)
                # 找已有的近似 y 组
                found = None
                for gy in groups:
                    if abs(gy - y_key) < 2.5:
                        found = gy
                        break
                if found is not None:
                    groups[found].append(w)
                else:
                    groups[y_key] = [w]
            for li, (y, ws) in enumerate(sorted(groups.items()), 1):
                text = " ".join(w["text"] for w in ws).strip()
                if not text:
                    continue
                h = round(max(w["bottom"] - w["top"] for w in ws), 1)
                top = min(w["top"] for w in ws)
                bottom = max(w["bottom"] for w in ws)
                left = min(w["x0"] for w in ws)
                right = max(w["x1"] for w in ws)
                lines.append(Line(pi, li, top, h, text, (left, top, right, bottom)))
    return lines


def split_answer_zone(lines: list[Line]) -> tuple[list[Line], list[Line], CleanReport]:
    """在全量行里找第一个答案区 marker，切分正文 / 答案区。"""
    report = CleanReport()
    report.total_lines = len(lines)
    cut_idx = len(lines)  # 默认不切

    for i, ln in enumerate(lines):
        if not ln.text:
            continue
        for marker in ANSWER_MARKERS:
            if marker in ln.text:
                report.answer_marker = marker
                report.answer_marker_page = ln.page
                report.answer_marker_line = ln.line_no
                cut_idx = i
                report.answer_cut_at = i
                break
        if report.answer_marker:
            break

    body_lines = lines[:cut_idx]
    answer_lines = lines[cut_idx:]
    return body_lines, answer_lines, report


def _is_pure_page_number(text: str) -> bool:
    """纯页码行：卷末单独一行数字，如小学卷页脚。"""
    s = text.strip()
    if not s:
        return False
    # 允许："- 1 -" / "1" / "— 1 —" / "· 1 ·"
    return bool(re.fullmatch(r"[-—–·\s]*\d{1,3}[-—–·\s]*", s))


def _is_choice_placeholder(text: str) -> bool:
    """整行只有 A/B/C… 单字母占位（听句子选图选项上方的 "A B C" 行），不含连词/单词。"""
    s = text.strip()
    return bool(re.fullmatch(r"[A-H](?:\s+[A-H]){1,}", s))


def _is_page_header_footer(ln: Line, page_height: float) -> bool:
    """按位置和字号判页眉页脚。
    
    规则：
    - 页眉页脚必须**同时满足**：在页面上下 8% 区域 **且** 字号 ≤ 10pt
    - 大题标题字号 ≥ 13pt，永远不归为页眉页脚
    - 这样 "D．听填信息（本题共5小题" 虽然 y 刚好在 8% 边界，但 h=13.8 > 10，不会被误判
    """
    # 大题标题字号永远不是页眉页脚
    if ln.h >= 13.0:
        return False
    # 选项行（A. xxx B. xxx C. xxx）和题号行即使贴在页底边缘，也是正文，
    # 不能按位置当页脚裁掉（否则页底最后一道选择题的选项会整行丢失）
    if re.search(r"[A-G]\s*[.．、)）]\s*\S", ln.text) or re.match(r"^\s*\d{1,3}\s*[.．、)）]", ln.text):
        return False
    # 位置判定：必须在上下边缘区域
    if ln.y < page_height * HEADER_TOP_RATIO:
        return True
    if ln.y + ln.h > page_height * (1 - FOOTER_BOTTOM_RATIO):
        return True
    # 小字号兜底（≤ 9pt 不管位置）
    if ln.h < SMALL_FONT_THRESHOLD:
        return True
    return False


def _is_kf_line(text: str) -> bool:
    """关键词判定：命中任何一个 KF_KEYWORDS 就剔除。"""
    for kw in KF_KEYWORDS:
        if kw in text:
            return True
    return False


def _is_volume_info(text: str) -> bool:
    """卷首说明行：含 '共 X 页'、'满分 X 分' 等，长度 ≤ 80。"""
    if len(text) > 80:
        return False
    hits = sum(1 for k in HEADER_INFO_KEYWORDS if k in text)
    return hits >= 1


def _is_web_nav_line(text: str) -> bool:
    """网页导航菜单行：一行命中 ≥2 个网站导航词、无句读标点（混进阅读语篇的页眉菜单）。"""
    s = text.strip()
    if not s or len(s) > 120:
        return False
    if re.search(r"[。.！!？?，,]", s):
        return False
    hits = sum(1 for w in WEB_NAV_WORDS if re.search(rf"\b{re.escape(w)}\b", s))
    return hits >= 2


def clean_lines(body_lines: list[Line], report: CleanReport,
                page_heights: dict[int, float]) -> list[Line]:
    """按顺序剔除：①纯页码 ②页眉页脚 ③关键词行 ④卷首说明行。"""
    kept: list[Line] = []
    seen_pages = set()

    for ln in body_lines:
        if not ln.text:
            continue
        seen_pages.add(ln.page)

        # ① 纯页码
        if _is_pure_page_number(ln.text):
            report.page_numbers.append({"page": ln.page, "line": ln.line_no, "text": ln.text[:30]})
            continue

        # ② 页眉页脚（按坐标+字号）
        h = page_heights.get(ln.page, 850.0)
        if _is_page_header_footer(ln, h):
            # 但大题标题不能被当成页眉页脚（标题字号大，h≥13）
            if ln.h >= 13.0 and re.match(r"^[一二三四五六七八九十]+[、.]", ln.text):
                kept.append(ln)
                continue
            report.hf_removed.append({"page": ln.page, "line": ln.line_no, "text": ln.text[:40]})
            continue

        # ③ 关键词行
        if _is_kf_line(ln.text):
            report.kf_removed.append({"page": ln.page, "line": ln.line_no, "text": ln.text[:50]})
            continue

        # ③b 选项占位行（整行 A B C，选图题上方）
        if _is_choice_placeholder(ln.text):
            report.kf_removed.append({"page": ln.page, "line": ln.line_no, "text": ln.text[:50]})
            continue

        # ③c 网页导航菜单行（混进阅读语篇的网站页眉）
        if _is_web_nav_line(ln.text):
            report.kf_removed.append({"page": ln.page, "line": ln.line_no, "text": ln.text[:50]})
            continue

        # ④ 卷首说明行
        if _is_volume_info(ln.text):
            report.kf_removed.append({"page": ln.page, "line": ln.line_no, "text": ln.text[:50]})
            continue

        kept.append(ln)

    report.kept_lines = len(kept)
    return kept


def get_page_heights(pdf_path: str | Path) -> dict[int, float]:
    """每页高度，用于页眉页脚位置判定。"""
    heights = {}
    with pdfplumber.open(str(pdf_path)) as doc:
        for i, page in enumerate(doc.pages, 1):
            heights[i] = float(page.height)
    return heights


def run_clean(pdf_path: str | Path) -> tuple[list[Line], list[Line], CleanReport]:
    """完整流程：抽行 → 划答案区 → 清洗正文。"""
    page_heights = get_page_heights(pdf_path)
    all_lines = extract_lines(pdf_path)
    body, answer, report = split_answer_zone(all_lines)
    body_clean = clean_lines(body, report, page_heights)
    return body_clean, answer, report
