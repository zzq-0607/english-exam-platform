"""讲评区色块区分 + 思路点拨模块专项验证。"""
import json
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
EXAM = sys.argv[2] if len(sys.argv) > 2 else "a3675d8ae18b4a23a944ab707b3bcb09"
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  [PASS] {name}  {detail}")
    else:
        failed += 1
        print(f"  [FAIL] {name}  {detail}")


print("=== 讲评区色块与思路点拨（浏览器） ===")
try:
    import e2e_browser as E
    url = f"{BASE}/review.html?examId={EXAM}&qid=41&reveal=1"
    c = E.CDP(url)
    try:
        c.send("Runtime.enable")
        c.send("Page.enable")
        time.sleep(3.5)
        probe = """(() => {
          const ans=document.querySelector('.answer-box');
          const think=document.querySelector('.think-box');
          const opt=document.querySelector('.option-box');
          const evi=document.querySelector('.evi-line');
          const bg=e=>e?getComputedStyle(e).backgroundColor:'';
          return JSON.stringify({
            hasAnswer:!!ans, ansBorder:ans?getComputedStyle(ans).borderLeftWidth:'',
            hasEvidence:!!evi, eviText:evi?.innerText||'',
            hasVal:!!document.querySelector('.ans-val'),
            hasThink:!!think,
            thinkLabel:think?.querySelector('.box-label')?.innerText||'',
            thinkText:think?.querySelector('.box-body')?.innerText||'',
            hasOption:!!opt,
            optionLabel:opt?.querySelector('.box-label')?.innerText||'',
            optionText:opt?.querySelector('.box-body')?.innerText||'',
            ansBg:bg(ans), thinkBg:bg(think), optBg:bg(opt),
            hasOptionHeading:!!opt?.querySelector('.ana-head')
          });
        })()"""
        r = c.eval(probe)
        d = json.loads(r) if isinstance(r, str) else (r or {})
        check("参考答案块存在", d.get("hasAnswer"))
        check("答案有左侧色条", d.get("ansBorder") not in ("", "0px"), d.get("ansBorder"))
        check("答案字母高亮块", d.get("hasVal"))
        check("依据行存在", d.get("hasEvidence"), d.get("eviText", "")[:30])
        check("思路点拨模块存在", d.get("hasThink"))
        check("思路点拨标题正确", d.get("thinkLabel") == "思路点拨", d.get("thinkLabel"))
        check("思路点拨有正文", "完形填空" in d.get("thinkText", ""), d.get("thinkText", "")[:30])
        check("思路点拨不含选项解析", "A（fantasy）" not in d.get("thinkText", ""))
        check("选项解析独立成块", d.get("hasOption"))
        check("选项解析标题正确", d.get("optionLabel") == "选项解析", d.get("optionLabel"))
        check("选项解析有内容", "fantasy" in d.get("optionText", ""))
        check("三块颜色互不相同",
              len({d.get("ansBg"), d.get("thinkBg"), d.get("optBg")}) == 3,
              f"{d.get('ansBg')} / {d.get('thinkBg')} / {d.get('optBg')}")
        errs = c.eval("JSON.stringify(window.__errors||[])")
        n = len(json.loads(errs) if isinstance(errs, str) else (errs or []))
        check("无 JS 运行时错误", n == 0, f"{n} 个")
    finally:
        c.close()
except Exception as ex:
    check("浏览器渲染", False, str(ex)[:200])

print(f"\n=== 总结：通过 {passed} 项，失败 {failed} 项 ===")
sys.exit(1 if failed else 0)
