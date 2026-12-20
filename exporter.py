"""离线 HTML / PPT / PDF 导出。"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

from parsers.dictionary import lookup as dict_lookup

ROOT = Path(__file__).parent
STATIC = ROOT / "static"


def _offline_dict(exam: dict) -> dict:
    """离线版内置词典：卷内出现的词优先，再补基础高频词，保证点任何常见词都有释义。"""
    text = " ".join(
        [exam.get("examName", "")]
        + [str(q.get(k, "")) for q in exam.get("questions", []) for k in ("passage", "stem", "analysis", "longSentence", "vocab")]
        + [str(o) for q in exam.get("questions", []) for o in q.get("options", [])]
    )
    words = re.findall(r"\b[A-Za-z][A-Za-z'-]{1,}\b", text)
    result = {}
    for w in dict.fromkeys(x.lower() for x in words):
        r = dict_lookup(w)
        if r.get("found"):
            result[w] = r
    # 补齐静态词库中的基础常用词（离线时点到的未必只在卷内出现）
    from parsers.dictionary import LEXICON
    for w, d in LEXICON.items():
        if w not in result:
            result[w] = {"word": w, "found": True, "meaning": d.get("meaning", ""),
                         "phonetic": d.get("phonetic", ""), "phrases": [], "source": "local"}
    return result


def export_offline_html(exam: dict) -> bytes:
    page = (STATIC / "review.html").read_text(encoding="utf-8")
    css = (STATIC / "css" / "style.css").read_text(encoding="utf-8")
    common = (STATIC / "js" / "common.js").read_text(encoding="utf-8")
    wordclick = (STATIC / "js" / "wordclick.js").read_text(encoding="utf-8")

    page = page.replace('<link rel="stylesheet" href="/static/css/style.css">', f"<style>\n{css}\n</style>")
    page = page.replace('<script src="/static/js/common.js"></script>', f"<script>\n{common}\n</script>")
    page = page.replace('<script src="/static/js/wordclick.js"></script>', f"<script>\n{wordclick}\n</script>")

    data_json = json.dumps(exam, ensure_ascii=False).replace("</", "<\\/")
    dict_json = json.dumps(_offline_dict(exam), ensure_ascii=False).replace("</", "<\\/")
    inject = (
        "<script>\n"
        f"window.OFFLINE_REVIEW = {data_json};\n"
        f"window.__OFFLINE_DICT__ = {dict_json};\n"
        "window.WordLookup = function(w){ return Promise.resolve(window.__OFFLINE_DICT__[String(w).toLowerCase()] "
        "|| {word:w, found:false, meaning:'本地词库未收录', phonetic:'', phrases:[]}); };\n"
        "</script>\n"
    )
    page = page.replace("<head>", "<head>\n" + inject, 1)
    # 离线文件不导航到线上页面
    page = page.replace("</style>", ".nav-links{display:none!important}\n</style>", 1)
    return page.encode("utf-8")


# ---- PPT 导出：动态测高 + 自动分页 + 分色块卡片 ----
# 旧实现把所有内容塞进固定高度的文本框并按固定 top 累加，
# 内容一多就溢出重叠（"答案糊在一起"），且 passage[:1400]/analysis[:500]
# 等硬截断让讲评内容残缺（"大意断在半句、长难句断在 to prac"）。
# 新实现：按字符宽度估算每个块真实高度，放不下自动续页，内容一律完整保留。

_PPT_NAVY = (30, 58, 138)
_PPT_BLUE = (37, 99, 235)
_PPT_INK = (30, 41, 59)
_PPT_MUTED = (100, 116, 139)
_PPT_GREEN = (22, 101, 52)
_PPT_WHITE = (255, 255, 255)
# 各讲评卡片的 (底色, 标签色, 正文色)
_PPT_CARDS = {
    "passage": ((239, 246, 255), (30, 64, 175), _PPT_INK),
    "stem": ((255, 255, 255), (71, 85, 105), _PPT_INK),
    "options": ((248, 250, 252), (71, 85, 105), (51, 65, 85)),
    "answer": ((220, 252, 231), (22, 101, 52), (20, 83, 45)),
    "analysis": ((219, 234, 254), (30, 64, 175), (30, 58, 138)),
    "option_analysis": ((241, 245, 249), (71, 85, 105), (51, 65, 85)),
    "gist": ((254, 249, 195), (133, 77, 14), (69, 45, 12)),
    "long": ((243, 232, 255), (107, 33, 168), (76, 29, 149)),
    "writing": ((255, 247, 237), (194, 65, 12), (124, 45, 18)),
    "extra": ((245, 243, 255), (91, 33, 182), (76, 29, 149)),
}


def _ppt_visual_units(text: str) -> float:
    """按全角/半角估算一行文本的显示宽度（以'全角字符'为单位）。"""
    units = 0.0
    for ch in str(text):
        o = ord(ch)
        if o < 128:
            units += 0.5 if ch.isalpha() or ch.isdigit() else 0.32
        elif 0x2E80 <= o <= 0x9FFF or 0xFF00 <= o <= 0xFFEF:  # 中日韩 / 全角
            units += 1.0
        else:
            units += 0.6
    return units


def _ppt_wrap_lines(text: str, width_in: float, size_pt: float) -> list[str]:
    """把长文本按文本框宽度折成若干行（含显式换行），供测高与逐行渲染。"""
    # 一个全角字符宽度约等于字号(pt)，A4 横版每英寸 72pt；
    # 留出左右内边距 0.3 inch 的余量。
    capacity = max(4.0, (width_in - 0.36) * 72 / size_pt)
    out: list[str] = []
    for raw in str(text or "").split("\n"):
        if not raw.strip():
            out.append("")
            continue
        cur = ""
        cur_units = 0.0
        for ch in raw:
            u = _ppt_visual_units(ch)
            if cur_units + u > capacity and cur:
                out.append(cur)
                cur = ""
                cur_units = 0.0
            cur += ch
            cur_units += u
        if cur:
            out.append(cur)
    return out or [""]


def export_pptx(exam: dict) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN
    import io

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    SW, SH = 13.333, 7.5          # 幻灯片尺寸（英寸）
    MARGIN_X = 0.62               # 左右页边距
    CARD_W = SW - MARGIN_X * 2    # 卡片宽度
    TOP_LIMIT = 1.12              # 页眉下方的起始位置
    BOTTOM_LIMIT = 7.12           # 页脚上方的内容底线
    GAP = 0.12                    # 卡片间距

    def new_slide(title: str, subtitle: str = "") -> object:
        """新建一页，绘制统一页眉，返回 slide 与当前可用 top。"""
        slide = prs.slides.add_slide(blank)
        # 页眉：左侧色条 + 标题
        bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(SW), Inches(0.78)
        )
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor(*_PPT_NAVY)
        bar.line.fill.background()
        tf = bar.text_frame
        tf.word_wrap = True
        tf.margin_left = Inches(MARGIN_X)
        tf.margin_top = Inches(0.1)
        p = tf.paragraphs[0]
        p.text = title
        p.font.size = Pt(20)
        p.font.bold = True
        p.font.name = "Microsoft YaHei"
        p.font.color.rgb = RGBColor(*_PPT_WHITE)
        if subtitle:
            p2 = tf.add_paragraph()
            p2.text = subtitle
            p2.font.size = Pt(11)
            p2.font.name = "Microsoft YaHei"
            p2.font.color.rgb = RGBColor(191, 219, 254)
        return slide

    def add_card(slide, label: str, body: str, top: float, kind: str,
                 size: float = 14) -> float:
        """添加一张自适应高度的讲评卡片，返回它结束后的 top 坐标。"""
        lines = _ppt_wrap_lines(body, CARD_W - 0.4, size)
        line_h = size * 1.32 / 72          # 行高（含行距），英寸
        label_h = 0.34 if label else 0
        pad_v = 0.2
        height = pad_v * 2 + label_h + line_h * len(lines)
        bg, label_color, text_color = _PPT_CARDS.get(kind, _PPT_CARDS["extra"])

        card = slide.shapes.add_shape(
            MSO_SHAPE.ROUNDED_RECTANGLE,
            Inches(MARGIN_X), Inches(top), Inches(CARD_W), Inches(height),
        )
        card.fill.solid()
        card.fill.fore_color.rgb = RGBColor(*bg)
        card.line.color.rgb = RGBColor(226, 232, 240)

        tf = card.text_frame
        tf.word_wrap = True
        tf.margin_left = Inches(0.24)
        tf.margin_right = Inches(0.2)
        tf.margin_top = Inches(0.12)
        tf.margin_bottom = Inches(0.1)
        tf.clear()
        first = True
        if label:
            p = tf.paragraphs[0]
            p.text = label
            p.font.size = Pt(size + 0.5)
            p.font.bold = True
            p.font.name = "Microsoft YaHei"
            p.font.color.rgb = RGBColor(*label_color)
            p.space_after = Pt(4)
            first = False
        for ln in lines:
            p = tf.paragraphs[0] if first else tf.add_paragraph()
            first = False
            p.text = ln if ln else " "
            p.font.size = Pt(size)
            p.font.name = "Microsoft YaHei"
            p.font.color.rgb = RGBColor(*text_color)
            p.space_after = Pt(0)
        return top + height + GAP

    # 预计算每张卡片所需高度（用于分页判断）
    def card_height(body: str, label: str, size: float) -> float:
        lines = _ppt_wrap_lines(body, CARD_W - 0.4, size)
        return 0.4 + (0.34 if label else 0) + size * 1.32 / 72 * len(lines) + GAP

    # ---- 封面 ----
    cover = prs.slides.add_slide(blank)
    band = cover.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(0), Inches(2.3), Inches(SW), Inches(2.4)
    )
    band.fill.solid()
    band.fill.fore_color.rgb = RGBColor(*_PPT_NAVY)
    band.line.fill.background()
    tf = band.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(1.0)
    tf.margin_top = Inches(0.52)
    p = tf.paragraphs[0]
    p.text = exam.get("examName", "英语讲评课件")
    p.font.size = Pt(38)
    p.font.bold = True
    p.font.name = "Microsoft YaHei"
    p.font.color.rgb = RGBColor(*_PPT_WHITE)
    p2 = tf.add_paragraph()
    p2.text = f"共 {exam.get('questionCount', len(exam.get('questions', [])))} 题 · 英语试卷讲评系统"
    p2.font.size = Pt(18)
    p2.font.name = "Microsoft YaHei"
    p2.font.color.rgb = RGBColor(191, 219, 254)

    TYPE_NAMES = {
        "listening": "听力", "reading": "阅读理解", "cloze": "完形填空",
        "fill": "语法填空", "seven_choose_five": "七选五", "writing": "写作",
        "translation": "翻译",
    }

    def split_analysis(analysis: str) -> tuple[str, str]:
        """把思路点拨里的【选项解析】段拆出来单独成卡。"""
        text = str(analysis or "")
        m = re.search(r"【选项解析】", text)
        if not m:
            return text.strip(), ""
        return text[:m.start()].strip(), text[m.start():].strip()

    # ---- 逐题生成 ----
    questions = exam.get("questions", [])
    for i, q in enumerate(questions, 1):
        qid = q.get("questionId", i)
        qtype = str(q.get("type", ""))
        tname = TYPE_NAMES.get(qtype, qtype)
        head = f"第 {qid} 题 · {tname}"

        # 组装本题所有卡片：(标签, 正文, 类型, 字号)，内容一律不截断
        blocks: list[tuple[str, str, str, float]] = []
        if q.get("passage"):
            blocks.append(("语篇原文", str(q["passage"]).strip(), "passage", 12.5))
        if q.get("stem"):
            blocks.append(("题干", str(q["stem"]).strip(), "stem", 15))
        if q.get("options"):
            opts = "\n".join(str(o) for o in q["options"])
            blocks.append(("选项", opts, "options", 14))
        if q.get("answer"):
            ans = "参考答案：" + str(q["answer"])
            if q.get("referenceEssay"):
                ans += "\n（写作题范文见下方「优秀范文」）"
            blocks.append(("", ans, "answer", 17))
        if q.get("analysis"):
            think, opt_ana = split_analysis(q["analysis"])
            if think:
                blocks.append(("思路点拨", think, "analysis", 13.5))
            if opt_ana:
                blocks.append(("", opt_ana, "option_analysis", 12.5))
        if q.get("gist"):
            blocks.append(("大意", str(q["gist"]).strip(), "gist", 12.5))
        if q.get("longSentence"):
            blocks.append(("长难句讲评", str(q["longSentence"]).strip(), "long", 12.5))
        if q.get("referenceEssay"):
            blocks.append(("优秀范文（参考答案）", str(q["referenceEssay"]).strip(), "writing", 12.5))
        # 错因/建议/变式/考点 合为一张"教学提示"卡，减少碎片
        extras = []
        if q.get("knowledgePoints"):
            kp = q["knowledgePoints"]
            extras.append("考查点：" + ("、".join(kp) if isinstance(kp, list) else str(kp)))
        if q.get("errorCause"):
            extras.append(str(q["errorCause"]))
        if q.get("errorAdvice"):
            extras.append(str(q["errorAdvice"]))
        if q.get("variant"):
            extras.append(str(q["variant"]))
        if extras:
            blocks.append(("教学提示", "\n".join(extras), "extra", 12))

        # 分页填充：当前页放不下就续页
        slide = None
        top = TOP_LIMIT
        part = 1
        for label, body, kind, size in blocks:
            need = card_height(body, label, size)
            if slide is None or top + need > BOTTOM_LIMIT:
                part = 1 if slide is None else part + 1
                title = head if part == 1 else f"{head}（续 {part}）"
                slide = new_slide(title)
                top = TOP_LIMIT
            # 极端情况：单块比整页还高（超长语篇），按行切成多段续页
            page_cap = BOTTOM_LIMIT - TOP_LIMIT
            if need > page_cap:
                lines = _ppt_wrap_lines(body, CARD_W - 0.4, size)
                line_h = size * 1.32 / 72
                per_page = max(1, int((page_cap - 0.4 - 0.34) / line_h))
                for pos in range(0, len(lines), per_page):
                    chunk = "\n".join(lines[pos:pos + per_page])
                    cneed = card_height(chunk, label if pos == 0 else "", size)
                    if top + cneed > BOTTOM_LIMIT:
                        part += 1
                        slide = new_slide(f"{head}（续 {part}）")
                        top = TOP_LIMIT
                    top = add_card(slide, label if pos == 0 else "", chunk, top, kind, size)
            else:
                top = add_card(slide, label, body, top, kind, size)

    import io
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def export_pdf(exam: dict) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak

    font = "Helvetica"
    # 依次找 Windows / macOS / Linux 上的中文字体，找不到才退回 Helvetica
    for path in (
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ):
        if Path(path).exists():
            try:
                pdfmetrics.registerFont(TTFont("CJK", path))
                font = "CJK"
                break
            except Exception:
                pass
    if font == "Helvetica":
        # 沙箱里往往一个中文字体都没有。reportlab 自带 CID 字体，
        # 不需要字体文件就能正常输出中文，比退回 Helvetica 变成方块强。
        try:
            from reportlab.pdfbase.cidfonts import UnicodeCIDFont

            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            font = "STSong-Light"
        except Exception:
            pass

    styles = {
        "title": ParagraphStyle("title", fontName=font, fontSize=22, leading=30, spaceAfter=12),
        "h": ParagraphStyle("h", fontName=font, fontSize=14, leading=20, textColor="#2563eb", spaceAfter=6),
        "body": ParagraphStyle("body", fontName=font, fontSize=10.5, leading=16, spaceAfter=4),
        "ans": ParagraphStyle("ans", fontName=font, fontSize=11, leading=17, textColor="#16a34a", spaceAfter=4),
    }

    def esc(s) -> str:
        return html.escape(str(s or "")).replace("\n", "<br/>")

    story = [Paragraph(esc(exam.get("examName", "英语讲评讲义")), styles["title"])]
    for i, q in enumerate(exam.get("questions", []), 1):
        story.append(Paragraph(esc(f"第 {q.get('questionId', i)} 题 · {q.get('type', '')}"), styles["h"]))
        if q.get("passage"):
            story.append(Paragraph(esc(q["passage"][:1800]), styles["body"]))
        story.append(Paragraph(esc(q.get("stem", "")), styles["body"]))
        if q.get("options"):
            story.append(Paragraph(esc("　".join(q["options"])), styles["body"]))
        story.append(Paragraph(esc("参考答案：" + str(q.get("answer", ""))), styles["ans"]))
        for label, key in (("思路点拨", "analysis"), ("文段大意", "gist"), ("长难句", "longSentence"), ("重点词汇", "vocab"), ("错因提醒", "errorCause"), ("变式练习", "variant")):
            if q.get(key):
                story.append(Paragraph(esc(f"{label}：{q[key]}"), styles["body"]))
        story.append(Spacer(1, 4 * mm))
        story.append(PageBreak())

    import io
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    doc.build(story)
    return buf.getvalue()
