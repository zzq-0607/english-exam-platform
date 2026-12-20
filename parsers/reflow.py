"""PDF 段落重建：把物理折行还原成语义段落。

## 为什么需要

PDF 只记录"字放在哪儿"，不记录"段落"。pdfplumber 的 extract_text 按排版宽度
硬切行，一行可能只有 90 个字符就换行。抽出来的文本长这样：

    Los Angeles is famously known for its sun, surf and celebrities, but the city's rich history in
    sports is the cherry on top. Since its opening in 2020, SoFi Stadium has continued to set the standard
    for the fan experience.

这些 \\n 是**排版折行**，不是段落。前端用 white-space:pre-wrap 原样渲染，
学生看到的就是每行都断在半句话中间、中间还夹着空格子。

## 判据：行宽，而不是句末标点

一开始想用"行尾有没有句号"来判断段尾，但那是错的——排版折行几乎总是断在
句中，行尾多半没有标点；而且以句号结尾的行也可能是段落中间。

真正可靠的信号是**行宽**：

* 排版折行 → 这一行被文字**填满**（长度接近版心宽度）
* 段落/条目结束 → 这一行**没填满**（末尾留白）

所以做法是：先统计这段文本里"满行"的宽度（90 分位数）作为版心宽度参考，
再逐行判断——满行就接行，没满行就断段。

再叠加两条修正：
* 小标题 / 列表项行（"Parking: ..." "2026 World Cup Schedule:"）永远独立成段
* 空行永远是段落边界
"""

import re

# 小标题 / 列表项：这些行即使上一行是满行，也要独立成段
_HEAD_LIKE = re.compile(
    r"^(?:[A-Z][A-Za-z ]{0,28}:\s|"
    r"[•·▪●–—-]\s|"
    r"(?:Parking|Transportation|Hotels|Notes|Tips|Warnings|Conclusion|Introduction|"
    r"Background|Summary|Overview|Paragraph|Section|Part|Example|Question|Schedule)\b)"
)

# 独立的分篇标记（阅读理解的 A/B/C/D 篇）
_SECTION_MARKER = re.compile(r"^[A-H]\s*[.．、]?$")

# 行尾出现但不代表句子结束的缩写
_ABBREV_TAIL = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|vs|etc|eg|ie|e\.g|i\.e|no|fig|approx|"
    r"Inc|Ltd|Co|Corp|Gen|Col|Capt|Lt|Sgt|Rev|Hon|Ave|Blvd|Rd|Pt|Mt|Vol|No|Nos|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
    r"\.)$",
    re.I,
)

# 满行判定：行末是句末标点就可能断段，否则一定是排版折行。
# 行宽只作辅助参考（用于区分"段落结束"和"新句子开始"）。
_FULL_LINE_RATIO = 0.80


def _ends_sentence(line: str) -> bool:
    """这一行是否以一个真正的句子结束符收尾。"""
    s = (line or "").rstrip()
    if not s:
        return False
    m = re.search(r"([.!?。！？])[\"'”’)\]】」》]*\s*$", s)
    if not m:
        return False
    head = s[: m.end(1)]
    if m.group(1) == "." and _ABBREV_TAIL.search(head):
        return False
    if m.group(1) == "." and re.search(r"\d\.$", head):
        return False
    return True


def _is_head_like(line: str) -> bool:
    s = (line or "").strip()
    if not s:
        return False
    if _HEAD_LIKE.match(s):
        return True
    # "2026 World Cup Schedule:" 这类"年份 + 标题 + 冒号"
    if re.match(r"^\d{4}\s+[A-Z].{0,40}:\s*$", s):
        return True
    return False


def _is_pure_head(line: str) -> bool:
    """这一行是不是"只有标题、没有正文"。

    "2026 World Cup Schedule:" 是纯标题（后面跟的是表格行）；
    "Hotels: There are plenty of hotels nearby." 是标题带正文，
    得和后面的折行合并成同一段。
    """
    s = (line or "").strip()
    if not s:
        return False
    # 冒号结尾 → 纯标题
    if re.match(r"^[A-Z][A-Za-z0-9 ,'’\-]{0,40}:\s*$", s):
        return True
    if re.match(r"^\d{4}\s+[A-Z].{0,40}:\s*$", s):
        return True
    return False


def _column_width(lines: list[str]) -> int:
    """推断版心宽度。

    取行长的高分位数。不用最大值——最长行可能来自表格或小标题，
    会把阈值抬得过高，让真正的段落结束行也变成"满行"而被接上。
    """
    lens = [len(l.strip()) for l in lines if l.strip()]
    if not lens:
        return 0
    lens.sort()
    idx = min(len(lens) - 1, int(len(lens) * 0.9))
    return lens[idx]


def reflow_paragraphs(lines, keep_blank: bool = True) -> list[str]:
    """把物理折行重组成语义段落。

    参数
    ----
    lines      : 原始行列表（通常是 PDF 抽出来的行）
    keep_blank : 是否保留空行作为段落分隔标记

    返回
    ----
    段落列表。每个元素是一整段（内部用空格连接，不再有硬换行）；
    段落之间用空字符串 "" 隔开，表示原本有空行。
    """
    raw = [(l or "").rstrip() for l in lines]
    while raw and not raw[0].strip():
        raw.pop(0)
    while raw and not raw[-1].strip():
        raw.pop()

    col = _column_width(raw)
    full_at = col * _FULL_LINE_RATIO if col else 0

    paragraphs: list[str] = []
    buf: list[str] = []

    def flush():
        if buf:
            text = " ".join(x.strip() for x in buf if x.strip())
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                paragraphs.append(text)
            buf.clear()

    for line in raw:
        s = line.strip()
        if not s:
            flush()
            if keep_blank and paragraphs:
                paragraphs.append("")
            continue

        # 分篇标记（阅读理解的 A/B/C/D）单独成行
        if _SECTION_MARKER.match(s):
            flush()
            paragraphs.append(s)
            continue

        if not buf:
            buf.append(s)
            continue

        prev = buf[-1]
        prev_ends = _ends_sentence(prev)
        prev_len = len(prev)
        prev_is_full = bool(full_at) and prev_len >= full_at

        # ---- 判定：这一行和下一行之间要不要断开 ----
        #
        # 1) 上一行没以句末标点收尾 → 句子还悬着，一定是排版折行，接行。
        #    这条是主力判据：排版折行几乎总是断在句中。
        # 2) 上一行以句末标点收尾 → 可能是段落边界。
        #    此时再看下一行：下一行明显是新话题（小标题/列表项）→ 断开；
        #    下一行以小写开头（说明是被引号或括号拆开的续行）→ 接行。
        # 3) 行宽只用来兜底：上一行既没满行、下一行又另起一句，
        #    说明上一行确实是个短段落（如 "…soda debate..."）。
        #
        # 注意：当前行是小标题时要优先断开——像 "2026 World Cup Schedule:"
        # 后面跟的是表格行，若接上就会把整张赛程表并进上一段。
        if _is_head_like(s):
            # 纯标题行（只有标题、没有正文）自成一段，
            # 后面紧跟的表格行/列表项不能被并进来。
            if _is_pure_head(s):
                flush()
                paragraphs.append(s)
                buf.clear()
                continue
            flush()
            buf.append(s)
            continue

        if not prev_ends:
            # 句子没结束 → 一定是排版折行，接行
            buf.append(s)
            continue

        first = s[0] if s else ""
        if first.islower() or first in "\"'“‘(（[":
            # 小写/引号开头：被拆开的续行
            buf.append(s)
            continue
        if first.isdigit() and not re.match(r"^\d+[.．]\s", s):
            # 数字开头："in 2026, several World Cup matches." 这类续行
            buf.append(s)
            continue

        # 上一行以句末标点结尾，下一行以大写开头 → 大概率是新段落
        flush()
        buf.append(s)

    flush()

    # 合并连续空行标记
    cleaned: list[str] = []
    for p in paragraphs:
        if p == "" and (not cleaned or cleaned[-1] == ""):
            continue
        cleaned.append(p)
    while cleaned and cleaned[-1] == "":
        cleaned.pop()
    return cleaned


def reflow_text(text: str) -> str:
    """对整段文本做段落重建，返回用空行分隔的字符串。"""
    paragraphs = reflow_paragraphs((text or "").splitlines())
    return "\n\n".join(p for p in paragraphs if p != "")
