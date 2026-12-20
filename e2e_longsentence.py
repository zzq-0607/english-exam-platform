"""长难句拆解专项验证：数据层 + 规则层 + 浏览器渲染。"""
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).parent
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  [PASS] {name}  {detail}")
    else:
        failed += 1
        print(f"  [FAIL] {name}  {detail}")


# ---------------------------------------------------------------- 1. 数据层
print("=== 1. 数据层：长难句分析完整性 ===")
d = json.loads((ROOT / "data" / "exams.json").read_text(encoding="utf-8"))
all_q = []
for eid, e in d.items():
    all_q.extend(e.get("questions", []))
with_ls = [q for q in all_q if (q.get("longSentence") or "").strip()]
check("有长难句的题数", len(with_ls) >= 40, f"{len(with_ls)} 题")
check("写作题无长难句", all(not (q.get("longSentence") or "").strip()
                          for q in all_q if q.get("type") == "writing"))

need = ["找主干", "剔修饰", "理功能"]
bad = [q for q in with_ls if not all(k in q["longSentence"] for k in need)]
check("全部含四步结构", not bad, f"缺结构 {len(bad)} 题")
no_trans = [q for q in with_ls if "译文参考" not in q["longSentence"]]
check("全部含译文参考", not no_trans, f"缺译文 {len(no_trans)} 题")
check("原文无 220 字符截断", all("…" not in (q["longSentence"].split("\n")[1] if len(q["longSentence"].split("\n")) > 1 else "")
                              for q in with_ls))
check("无英文原文充当大意式摆设", all("【长难句讲评" in q["longSentence"] for q in with_ls))

# 第41题（用户截图那道）
q41 = next((q for q in all_q if str(q.get("questionId")) == "41" and "【长难句" in (q.get("longSentence") or "")), None)
check("第41题有分析", q41 is not None)
if q41:
    ls = q41["longSentence"]
    check("第41题主干已精简", "We counted the days" in ls and len(ls.split("\n")[3]) < 160,
          ls.split("\n")[3][:100])
    check("第41题有并列谓语标注", "并列谓语" in ls)
    check("第41题有定语从句/插入语拆解", "插入语" in ls)

# ---------------------------------------------------------------- 2. 规则层
print("\n=== 2. 规则层：典型句式拆解 ===")
from parsers import syntax
s1 = "At about 1/7 of an acre, this Manhattan pocket park is built around a 25-foot waterfall that blocks out the traffic noise."
a1 = syntax.analyze(s1)
check("定语从句被识别", "定语从句" in a1 and "修饰 waterfall" in a1)
check("主干剥离介词短语", "is built around a waterfall" in a1)
check("面积短语不误判为时间", "时间状语" not in a1)
check("面积短语有译文", "译文参考" in a1)

s3 = "Earlier this year, Jenny announced that she'd let anybody make a song using her AI voice as long as they were entitled and shared their profits with her."
a3 = syntax.analyze(s3)
check("宾语从句完整保留", "宾语从句" in a3 and "shared their profits with her" in a3)
check("主干为 Jenny announced", "Jenny announced" in a3.split("\n")[3])

s4 = "The book which I bought yesterday is so interesting that I can't put it down."
a4 = syntax.analyze(s4)
check("which 定语从句可拆解", "which" in a4 and "定语从句" in a4)

# ---------------------------------------------------------------- 3. 前端渲染
print("\n=== 3. 浏览器端：长难句 tab 渲染 ===")
try:
    import e2e_browser as E
    exam = next(iter(d.keys()))
    url = f"{BASE}/review.html?examId={exam}&qid=41&reveal=1"
    cdp = E.CDP(url)
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        import time
        time.sleep(3.5)
        probe = """(() => {
          const tabs = [...document.querySelectorAll('.dim-tab')].map(e=>e.textContent.trim());
          const idx = tabs.indexOf('长难句');
          if (idx >= 0) { const t=document.querySelectorAll('.dim-tab')[idx]; t.click(); }
          const txt = document.getElementById('dimContent')?.innerText || '';
          return JSON.stringify({tabs, hasTitle: txt.includes('长难句讲评'),
            hasCore: txt.includes('找主干'), hasMod: txt.includes('剔修饰'),
            hasFunc: txt.includes('理功能'), hasTrans: txt.includes('译文参考'),
            lsRows: document.querySelectorAll('.ls-row').length,
            coreRow: document.querySelectorAll('.ls-row.ls-core').length,
            modRow: document.querySelectorAll('.ls-row.ls-mod').length});
        })()"""
        r = cdp.eval(probe)
        data = json.loads(r) if isinstance(r, str) else (r or {})
        check("长难句 tab 存在", "长难句" in data.get("tabs", []), str(data.get("tabs")))
        check("标题渲染", data.get("hasTitle"))
        check("找主干渲染", data.get("hasCore"))
        check("剔修饰渲染", data.get("hasMod"))
        check("理功能渲染", data.get("hasFunc"))
        check("译文参考渲染", data.get("hasTrans"))
        check("四步卡片分行", data.get("lsRows", 0) >= 4, f"{data.get('lsRows')} 行")
        check("主干卡片高亮", data.get("coreRow", 0) >= 1)
        check("修饰卡片高亮", data.get("modRow", 0) >= 1)
        errs = cdp.eval("JSON.stringify(window.__errors||[])")
        n = len(json.loads(errs) if isinstance(errs, str) else (errs or []))
        check("无 JS 运行时错误", n == 0, f"{n} 个")
    finally:
        cdp.close()
except Exception as ex:
    check("浏览器渲染", False, str(ex)[:200])

print(f"\n=== 总结：通过 {passed} 项，失败 {failed} 项 ===")
sys.exit(1 if failed else 0)
