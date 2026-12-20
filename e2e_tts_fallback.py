"""TTS 失败回退验证：服务端不可用时，前端必须自动退回浏览器朗读。

这是"发音"功能的兜底保障——课堂现场网络出问题不能导致老师点播放没声音。
"""

from __future__ import annotations

import os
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


def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    exam = sys.argv[2] if len(sys.argv) > 2 else ""
    url = f"{base}/review.html?examId={exam}&qid=1"

    print("=== TTS 失败回退验证 ===")
    cdp = E.CDP(url)
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        cdp.eval("location.href")
        time.sleep(4)

        # 把 /api/tts 全部改成失败，模拟服务端不可用
        cdp.eval("""(() => {
          window.__speakCalls = [];
          const os = window.speechSynthesis.speak.bind(window.speechSynthesis);
          window.speechSynthesis.speak = function(u){ window.__speakCalls.push(u.text); return os(u); };
          const of = window.fetch;
          window.fetch = function(u, o){
            if (String(u).includes('/api/tts')) return Promise.reject(new Error('simulated TTS outage'));
            return of.apply(this, arguments);
          };
          return true;
        })()""")
        cdp.eval("document.getElementById('playAudioBtn').click()")
        time.sleep(9)

        speaks = cdp.eval("window.__speakCalls || []")
        check("TTS 失败时回退到浏览器朗读", len(speaks) >= 1,
              f"调用 {len(speaks)} 次, 首句: {(speaks[0] if speaks else '')[:50]}")
        check("回退朗读不含说话人标记",
              not any(s.strip().startswith(("M:", "W:", "Man:")) for s in speaks),
              f"{[s[:14] for s in speaks[:3]]}")
        playing = cdp.eval("document.querySelectorAll('#passageBox .passage-sentence.playing').length")
        check("回退模式仍有高亮跟随", (playing or 0) >= 1, f"{playing} 句")
        prog = cdp.eval("document.getElementById('audioProgress')?.textContent || ''")
        check("回退模式有进度显示", bool(prog), prog[:24])
        errs = [c for c in cdp.console if c.startswith("EXCEPTION")]
        check("回退无 JS 异常", not errs, str(errs[:1]))
    finally:
        cdp.close()

    print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
