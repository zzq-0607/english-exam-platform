"""线上站点端到端验证（真实浏览器 + 真实网络）。

比本地验证多一层：确认线上沙箱里的出网限制、依赖安装、静态资源
都正常工作。线上和本地的差异恰恰是最容易出问题的地方——本机走代理能通的
外部接口，线上沙箱常常直接超时。

用法: .venv/Scripts/python.exe e2e_online.py [base_url] [sharecode]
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


def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "https://english-exam-review-40539.app.workbuddy.host"
    share = sys.argv[2] if len(sys.argv) > 2 else "XIWF2MGXUA"

    print(f"=== 线上端到端验证 ({base}) ===")
    cdp = E.CDP(f"{base}/?sharecode={share}")
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        cdp.eval("location.href")
        time.sleep(6)

        exams = cdp.eval("""(async () => {
          try {
            const r = await fetch('/api/exams', {credentials:'same-origin'});
            const d = await r.json();
            return (d.exams||[]).map(e => ({id:e.examId, name:e.examName, n:e.questionCount}));
          } catch(e){ return 'ERR '+e.message; }
        })()""", await_promise=True)
        check("线上 API 可读取试卷", isinstance(exams, list) and len(exams) > 0, str(exams)[:100])
        if not (isinstance(exams, list) and exams):
            return
        eid = exams[0]["id"]
        print(f"  试卷: {exams[0]['name']} ({exams[0]['n']}题)")

        # ---- 讲评页渲染 ----
        cdp.eval(f"location.href='{base}/review.html?examId={eid}&qid=41&reveal=1'")
        time.sleep(7)
        check("讲评页渲染",
              bool(cdp.eval("document.getElementById('examTitle')?.textContent||''")))
        check("题型分区", (cdp.eval("document.querySelectorAll('#sectionBar .section-card').length") or 0) >= 5)
        marks = cdp.eval("document.querySelectorAll('#passageBox .blank-mark').length")
        check("空格标记渲染", (marks or 0) > 0, f"{marks} 处")
        check("无双层 span",
              (cdp.eval("document.querySelectorAll('#passageBox .blank-mark .blank-mark').length") or 0) == 0)
        check("段落结构", (cdp.eval("document.querySelectorAll('#passageBox p').length") or 0) > 0)
        nl = cdp.eval("""(() => {
          let n=0;
          document.querySelectorAll('#passageBox p').forEach(p=>{ if(/\\n/.test(p.textContent)) n++; });
          return n; })()""")
        check("段落无换行残留", (nl or 0) == 0, f"{nl} 段异常")
        check("依据句高亮唯一",
              (cdp.eval("document.querySelectorAll('#passageBox .passage-sentence.evidence').length") or 0) <= 1)

        # ---- 听力朗读（服务端 TTS）----
        cdp.eval(f"location.href='{base}/review.html?examId={eid}&qid=1'")
        time.sleep(7)
        bar = cdp.eval("getComputedStyle(document.getElementById('audioBar')).display")
        check("听力题显示播放栏", bar != "none", f"display={bar}")
        cdp.eval("""(() => {
          window.__tts=[]; window.__sp=[]; window.__aud=[];
          const of=window.fetch;
          window.fetch=function(u,o){ window.__tts.push(String(u)); return of.apply(this,arguments); };
          const os=window.speechSynthesis.speak.bind(window.speechSynthesis);
          window.speechSynthesis.speak=function(u){ window.__sp.push(u.text); return os(u); };
          const OA=window.Audio;
          window.Audio=function(u){ window.__aud.push(String(u)); return new OA(u); };
          return true; })()""")
        cdp.eval("document.getElementById('playAudioBtn').click()")
        time.sleep(16)
        tts_hits = cdp.eval("(window.__tts||[]).filter(u=>u.includes('/api/tts'))")
        aud = cdp.eval("window.__aud||[]")
        check("触发服务端 TTS", len(tts_hits) > 0, f"{len(tts_hits)} 次请求")
        check("创建音频播放元素", len(aud) > 0, f"{len(aud)} 个")
        check("朗读有高亮跟随",
              (cdp.eval("document.querySelectorAll('#passageBox .passage-sentence.playing').length") or 0) >= 1)
        check("有播放进度", bool(cdp.eval("document.getElementById('audioProgress')?.textContent||''")))
        sp = cdp.eval("window.__sp||[]")
        if sp:
            check("浏览器回退朗读已剥说话人标记",
                  not any(s.strip().startswith(("M:", "W:")) for s in sp), f"{[s[:14] for s in sp[:2]]}")

        errs = [c for c in cdp.console if c.startswith("ERROR") or c.startswith("EXCEPTION")]
        check("无 JS 运行时错误", not errs, f"{len(errs)}: {errs[:2]}")
    finally:
        cdp.close()

    print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
