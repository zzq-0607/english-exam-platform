"""句子朗读模式专项：开启后点击单词应真正朗读该句，而不是只做标记高亮。

背景 bug：window.onSentenceClick 曾被两处定义，后面的「标记模式」版覆盖了
前面的「朗读」版；单词 span 又带 stopPropagation，点击走不到 box.onclick 的
readSentence，于是开启句子朗读后点击单词只出现高亮、没有声音。
"""
import sys, json, time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, "C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform")
import e2e_browser as E

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
EXAM = sys.argv[2] if len(sys.argv) > 2 else "a3675d8ae18b4a23a944ab707b3bcb09"
url = f"{BASE}/review.html?examId={EXAM}&qid=41&reveal=1"

c = E.CDP(url)
ok = fail = 0

def chk(name, cond, extra=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"[PASS] {name} {extra}")
    else:
        fail += 1
        print(f"[FAIL] {name} {extra}")

try:
    c.send("Runtime.enable")
    c.send("Page.enable")
    time.sleep(3.5)

    chk("句子朗读按钮存在", c.eval("!!document.getElementById('speakSentBtn')") in (True, "true"))
    chk("readSentence 为全局函数", c.eval("typeof window.readSentence === 'function'") in (True, "true"))

    # 注入探针
    c.eval("""(() => {
      window.__readCalls=0; window.__speakCalls=0; window.__playCalls=0;
      const origRead = window.readSentence;
      window.readSentence = function(){ window.__readCalls++; return origRead.apply(this, arguments); };
      if (window.speechSynthesis && !window.__speakHooked) {
        const s = window.speechSynthesis.speak.bind(window.speechSynthesis);
        window.speechSynthesis.speak = function(){ window.__speakCalls++; return s.apply(this, arguments); };
        window.__speakHooked = true;
      }
      if (!window.__playHooked) {
        const p = HTMLMediaElement.prototype.play;
        HTMLMediaElement.prototype.play = function(){ window.__playCalls++; return Promise.resolve(); };
        window.__playHooked = true;
      }
    })()""")

    evi_before = int(c.eval("document.querySelectorAll('#passageBox .passage-sentence.evidence').length"))

    # 开启句子朗读
    c.eval("document.getElementById('speakSentBtn').click()")
    time.sleep(0.35)
    mode = json.loads(c.eval("JSON.stringify({on:WordClick.getSpeakSentMode(),btn:document.getElementById('speakSentBtn').classList.contains('on')})"))
    chk("朗读模式已开启", mode.get("on") is True and mode.get("btn") is True, str(mode))

    # 点击原文单词
    clicked = c.eval("(function(){var w=document.querySelector('#passageBox .clickable-word'); if(!w) return 'no-word'; w.click(); return 'clicked';})()")
    chk("找到并点击单词", clicked == "clicked", str(clicked))
    time.sleep(1.4)

    res = json.loads(c.eval("JSON.stringify({read:window.__readCalls,speak:window.__speakCalls,play:window.__playCalls,evi:document.querySelectorAll('#passageBox .passage-sentence.evidence').length})"))
    chk("点击触发 readSentence", res.get("read", 0) > 0, str(res))
    chk("产生音频播放", (res.get("speak", 0) + res.get("play", 0)) > 0, str(res))
    chk("未新增标记高亮", res.get("evi", 0) == evi_before, f"before={evi_before} after={res.get('evi')}")

    # 标记依据按钮已彻底移除
    chk("标记依据按钮已移除", c.eval("!document.getElementById('markBtn')") in (True, "true"))
    chk("WordClick 无 setMarkMode", c.eval("typeof (window.WordClick&&window.WordClick.setMarkMode) === 'undefined'") in (True, "true"))
    # 关闭朗读后，点单词恢复查译（不再弹朗读）
    c.eval("document.getElementById('speakSentBtn').click()")
    time.sleep(0.2)
    chk("朗读模式已关闭", c.eval("WordClick.getSpeakSentMode()") in (False, "false"))

    errs = c.eval("JSON.stringify(window.__errors||[])")
    errs = json.loads(errs) if isinstance(errs, str) else (errs or [])
    chk("无 JS 错误", len(errs) == 0, str(errs)[:120])
finally:
    c.close()

print(f"\n通过 {ok} 项，失败 {fail} 项")
sys.exit(1 if fail else 0)
