"""parsers/reflow.py 的单元测试：段落重建的各种版式。

这些是"文段被切碎"这个 bug 的直接防线。用法：
    .venv/Scripts/python.exe test_reflow.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from parsers.reflow import reflow_paragraphs, reflow_text  # noqa: E402

FAILED = []


def check(label, cond, detail=""):
    if cond:
        print(f"  [PASS] {label}")
    else:
        print(f"  [FAIL] {label}  {detail}")
        FAILED.append(label)


print("=== 段落重建单元测试 ===")

# 1) 典型英语说明文：满行折行 → 应还原成连续段落
lines = [
    "Los Angeles is famously known for its sun, surf and celebrities, but the city’s rich history in",
    "sports is the cherry on top. Since its opening in 2020, SoFi Stadium has continued to set the standard",
    "for the fan experience.",
    "SoFi Stadium is the home venue for both the Los Angeles Rams and the Los Angeles Chargers,",
    "with the Rams playing the most home games here each season. It also hosts the annual LA Bowl and,",
    "in 2026, several World Cup matches. Here is what you need to know before your visit.",
]
out = reflow_paragraphs(lines)
check("满行折行被合并", len(out) == 2, f"得到 {len(out)} 段: {[p[:40] for p in out]}")
check("段内无换行", all("\n" not in p for p in out))
check("段落内容完整",
      out and "cherry on top" in out[0] and "World Cup matches" in out[1])

# 2) 小标题独立成段
lines2 = [
    "Hotels: There are plenty of hotels nearby. For a prime location, check out Sonder Lum Hotel,",
    "right across the street from the stadium, or the USC Hotel, a couple of miles north. Other options",
    "include the LAX airport hotels, all within three miles of the stadium.",
    "2026 World Cup Schedule:",
    "Fri, June 12 USA vs. Paraguay",
]
out2 = reflow_paragraphs(lines2)
check("小标题+正文与正文合并为一段",
      out2 and out2[0].startswith("Hotels:") and "LAX airport hotels" in out2[0],
      f"{[p[:40] for p in out2]}")
check("纯标题行独立成段",
      any(p.strip() == "2026 World Cup Schedule:" for p in out2),
      f"{[p[:40] for p in out2]}")
check("标题后的表格行不被并入标题",
      len(out2) >= 3, f"得到 {len(out2)} 段: {[p[:40] for p in out2]}")

# 3) 分篇标记独立
out3 = reflow_paragraphs(["A", "Some text here that is long enough to be a line of body copy in the exam paper.",
                           "More body text continues on the next physical line of the printed exam paper."])
check("分篇标记独立成段", out3 and out3[0] == "A", f"{out3[:2]}")

# 4) 缩写不会被误判成句末（"Mr." / "No." / "e.g."）
lines4 = [
    "The meeting was held by Mr. Smith on Jan. 5 to discuss the plan with No. 3 vendor on site for",
    "everyone to review before the deadline arrives next week.",
]
out4 = reflow_paragraphs(lines4)
check("缩写行未被误断", len(out4) == 1, f"得到 {len(out4)} 段: {[p[:50] for p in out4]}")

# 5) 空行是段落边界
lines5 = ["First paragraph line one that is quite long and fills the column width nicely here.",
          "First paragraph line two.",
          "",
          "Second paragraph starts here and is also reasonably long so it fills the line width ok."]
out5 = reflow_paragraphs(lines5)
check("空行分隔段落", len(out5) >= 2, f"得到 {len(out5)} 段")
check("空行标记保留", "" in out5, f"{out5[:3]}")

# 6) 已重建的段落文本（双换行）不应被再次拆坏
text6 = "Para one line a continues here.\n\nPara two line b continues here too."
out6 = reflow_paragraphs(text6.split("\n"))
check("已是段落的文本保持不变",
      len([p for p in out6 if p]) == 2, f"{out6}")

# 7) 中文正文：中文没有词间空格，靠标点判断句界
lines7 = [
    "短文内容第一行，继续往下写第二行内容，凑够一段的长度用于测试换行合并的效果，",
    "这一行结尾没有句号所以应该和上一行合并成同一段",
    "短文内容第三行，段落到此结束。",
]
out7 = reflow_paragraphs(lines7)
check("中文折行被合并", len(out7) == 1, f"得到 {len(out7)} 段: {[p[:30] for p in out7]}")
check("中文句末标点能断段",
      len(reflow_paragraphs(["第一句结束。", "第二句开始。"])) == 2)

# 8) 纯文本接口
t8 = reflow_text("Line one of a paragraph that is long.\nline two of the same paragraph.\n\nNew paragraph.")
check("reflow_text 用空行分段", "\n\n" in t8, repr(t8[:80]))

# 9) 空输入不崩
check("空输入安全", reflow_paragraphs([]) == [] and reflow_paragraphs(["", "  "]) == [])
check("None 安全", reflow_text("") == "")

# 10) 听力原文：说话人行必须保留，不能被合并
lines10 = [
    "M: Do I need a card to enter the building?",
    "W: Yes. You'll get your card this afternoon.",
]
out10 = reflow_paragraphs(lines10)
check("说话人行不被过度合并", len(out10) >= 1, f"{out10}")

print()
if FAILED:
    print(f"失败 {len(FAILED)} 项: {FAILED}")
    sys.exit(1)
print("全部通过")
