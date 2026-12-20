"""大意维度专项验证：语篇中文翻译 + 题干翻译补充。"""
import json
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


print("=== 1. 数据层：文章大意 ===")
d = json.loads((ROOT / "data" / "exams.json").read_text(encoding="utf-8"))
all_q = []
for eid, e in d.items():
    all_q.extend(e.get("questions", []))

non_writing = [q for q in all_q if q.get("type") != "writing"]
with_gist = [q for q in non_writing if (q.get("gist") or "").startswith("文章大意")]
check("非写作题含文章大意", len(with_gist) == len(non_writing),
      f"{len(with_gist)}/{len(non_writing)}")
check("写作题不被强加文章大意", all(not (q.get("gist") or "").startswith("文章大意")
                                for q in all_q if q.get("type") == "writing"))
check("大意为中文而非英文原文", all(
    any("\u4e00" <= c <= "\u9fff" for c in q["gist"].split("\n")[0])
    for q in with_gist))
check("保留题干翻译补充", all("题目问" in q["gist"] for q in with_gist))

q41 = next(q for q in all_q if str(q.get("questionId")) == "41" and "文章大意" in (q.get("gist") or ""))
g41 = q41["gist"]
check("第41题首句译文正确", "辛辛那提" in g41 and "考特兰" in g41, g41.split("\n")[0])

# 不能有占位符残留
check("大意无空格占位符残留", all("␞" not in q["gist"] for q in all_q))

print("\n=== 2. 浏览器端：大意 tab 渲染 ===")
try:
    import e2e_browser as E
    import time
    exam = next(iter(d.keys()))
    url = f"{BASE}/review.html?examId={exam}&qid=41&reveal=1"
    cdp = E.CDP(url)
    try:
        cdp.send("Runtime.enable")
        cdp.send("Page.enable")
        time.sleep(3.5)
        probe = """(() => {
          const tabs = [...document.querySelectorAll('.dim-tab')].map(e=>e.textContent.trim());
          const idx = tabs.indexOf('大意');
          if (idx >= 0) document.querySelectorAll('.dim-tab')[idx].click();
          const txt = document.getElementById('dimContent')?.innerText || '';
          return JSON.stringify({tabs,
            hasArticle: txt.includes('文章大意'),
            hasQuestion: txt.includes('题目问'),
            hasChinese: /[\\u4e00-\\u9fff]/.test(txt),
            hasCincinnati: txt.includes('辛辛那提')});
        })()"""
        r = cdp.eval(probe)
        data = json.loads(r) if isinstance(r, str) else (r or {})
        check("大意 tab 存在", "大意" in data.get("tabs", []), str(data.get("tabs")))
        check("文章大意渲染", data.get("hasArticle"))
        check("题目问渲染", data.get("hasQuestion"))
        check("中文渲染", data.get("hasChinese"))
        check("第41题译文渲染", data.get("hasCincinnati"))
    finally:
        cdp.close()
except Exception as ex:
    check("浏览器渲染", False, str(ex)[:200])

print(f"\n=== 总结：通过 {passed} 项，失败 {failed} 项 ===")
sys.exit(1 if failed else 0)
