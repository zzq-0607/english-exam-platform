"""占位符渲染专项验证（浏览器端）。

背景：解析层把空号写成占位符 "␞41␞"，前端渲染成可见空格。
曾出现两个真实缺陷：
  1. 占位符替换在前、下划线替换在后 → 生成的双层 span（数量翻倍）；
  2. 前端靠"数字是否在空号表里"猜空格 → 正文里恰好等于空号的数字被误伤。

这两条都由本脚本守住。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import e2e_browser as E  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}  {detail}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


PROBE = """(() => {
  const box = document.getElementById('passageBox');
  const marks = box.querySelectorAll('.blank-mark');
  // 统计嵌套层数：双层包裹是之前出过的 bug
  let nested = 0;
  marks.forEach(m => { if (m.querySelector('.blank-mark')) nested++; });
  const txt = box.textContent;
  const nums = [...txt.matchAll(/(?<![\\d.])(\\d{1,3})(?![\\d])/g)].map(m => m[1]);
  return {
    count: marks.length,
    nested: nested,
    leftover: nums,
    doubleSpan: /<span class="blank-mark"><span/.test(box.innerHTML)
  };
})()"""


def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    exam = sys.argv[2] if len(sys.argv) > 2 else ""
    # (题号, 题型, 期望空格数, 允许保留的正文数字)
    cases = [
        (41, "完形填空", 15, {"130"}),
        (36, "七选五", 5, set()),
        (56, "语法填空", 10, {"202", "220"}),
    ]

    print("=== 占位符渲染验证 ===")
    for qid, label, expect, allowed in cases:
        cdp = E.CDP(f"{base}/review.html?examId={exam}&qid={qid}")
        try:
            cdp.send("Runtime.enable")
            cdp.send("Page.enable")
            cdp.eval("location.href")
            time.sleep(3.5)
            r = cdp.eval(PROBE)
            check(f"{label} 空格数量正确", r["count"] == expect,
                  f"实际 {r['count']} / 期望 {expect}")
            check(f"{label} 无双层 span", not r["doubleSpan"] and r["nested"] == 0,
                  f"嵌套 {r['nested']} 处")
            stray = [n for n in r["leftover"] if n not in allowed]
            check(f"{label} 正文数字未被误伤", not stray,
                  f"残留 {r['leftover']}，允许 {sorted(allowed)}")
            # 空格必须真的可见（有宽度），不能是 0 宽的隐藏元素
            w = cdp.eval("""(() => {
              const m = document.querySelector('#passageBox .blank-mark');
              if (!m) return -1;
              const r = m.getBoundingClientRect();
              return Math.round(r.width);
            })()""")
            check(f"{label} 空格可见", (w or 0) > 10, f"宽度 {w}px")
        finally:
            cdp.close()

    print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
