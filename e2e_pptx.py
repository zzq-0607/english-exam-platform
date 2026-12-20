"""PPT 导出专项：验证不溢出/不重叠/不截断，且内容完整。

背景 bug：旧 export_pptx 用固定高度文本框 + 固定 top 累加，
文字溢出重叠（"答案糊在一起"），且 passage[:1400]/analysis[:500]/
gist[:300]/longSentence[:400] 硬截断（"大意断在半句、长难句断在 to prac"）。
"""
import io
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform")
from exporter import export_pptx
from pptx import Presentation

ROOT = Path("C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform")
ok = fail = 0


def chk(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"[PASS] {name} {extra}")
    else:
        fail += 1
        print(f"[FAIL] {name} {extra}")


def norm(s):
    return re.sub(r"\s+", "", str(s or ""))


d = json.loads((ROOT / "data" / "exams.json").read_text(encoding="utf-8"))
exam = list(d.values())[0]
questions = exam.get("questions", [])

data = export_pptx(exam)
chk("导出产生非空文件", len(data) > 10000, f"{len(data)} bytes")

prs = Presentation(io.BytesIO(data))
SW, SH = prs.slide_width, prs.slide_height
E = 914400.0
chk("幻灯片数合理", len(prs.slides) >= len(questions), f"{len(prs.slides)} 页 / {len(questions)} 题")

# 1) 越界检查
oob = []
for si, slide in enumerate(prs.slides, 1):
    for sh in slide.shapes:
        l, t, w, h = sh.left, sh.top, sh.width, sh.height
        if l < 0 or t < 0 or l + w > SW + E * 0.02 or t + h > SH + E * 0.02:
            oob.append((si, (sh.text_frame.text[:16] if sh.has_text_frame else "")))
chk("无文本框越出页面", len(oob) == 0, str(oob[:3]))

# 2) 卡片重叠检查（页眉色条 t≈0 排除）
overlap = []
for si, slide in enumerate(prs.slides, 1):
    cards = []
    for sh in slide.shapes:
        if not sh.has_text_frame or not sh.text_frame.text.strip():
            continue
        t = sh.top / E
        h = sh.height / E
        if t > 1.0:
            cards.append((t, t + h, sh.text_frame.text[:14]))
    cards.sort()
    for a in range(len(cards) - 1):
        if cards[a][1] > cards[a + 1][0] + 0.02:
            overlap.append((si, cards[a][2], cards[a + 1][2]))
chk("同页卡片无重叠", len(overlap) == 0, str(overlap[:3]))

# 3) 全文完整性：把所有页面文字拼起来
alltext = ""
for slide in prs.slides:
    for sh in slide.shapes:
        if sh.has_text_frame:
            alltext += "\n" + sh.text_frame.text
nt = norm(alltext)

# 逐题校验：analysis/gist/longSentence/passage 的结尾 24 字都应出现在 PPT 中
missing = []
for q in questions:
    qid = q.get("questionId")
    for fld in ("analysis", "gist", "longSentence", "passage"):
        v = str(q.get(fld, "") or "").strip()
        if len(v) < 24:
            continue
        if norm(v[-24:]) not in nt:
            missing.append((qid, fld, v[-24:]))
chk("所有题目长字段结尾完整（无硬截断）", len(missing) == 0, str(missing[:4]))

# 4) 写作题优秀范文应完整呈现
writing = [q for q in questions if q.get("type") == "writing" and q.get("referenceEssay")]
essay_ok = all(norm(str(q["referenceEssay"])[-24:]) in nt for q in writing)
chk("写作题优秀范文完整呈现", essay_ok and len(writing) > 0, f"{len(writing)} 篇")

# 5) 视觉分层：应包含多种卡片标签
labels = ["思路点拨", "大意", "长难句讲评", "参考答案", "选项", "教学提示"]
present = [lbl for lbl in labels if lbl in alltext]
chk("讲评分色块标签齐全", len(present) >= 5, str(present))

# 6) 每页标题带题型
chk("页眉含题型中文名", ("阅读理解" in alltext and "完形填空" in alltext))

print(f"\n通过 {ok} 项，失败 {fail} 项")
sys.exit(1 if fail else 0)
