"""访问码透传专项：站内链接与 fetch 都要自动带 sharecode。"""
import json
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
EXAM = sys.argv[2] if len(sys.argv) > 2 else "a3675d8ae18b4a23a944ab707b3bcb09"
CODE = "TESTCODE123"
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  [PASS] {name}  {detail}")
    else:
        failed += 1
        print(f"  [FAIL] {name}  {detail}")


print("=== 访问码透传（浏览器） ===")
try:
    import e2e_browser as E
    # 带 sharecode 进入讲评页
    url = f"{BASE}/review.html?examId={EXAM}&reveal=1&sharecode={CODE}"
    c = E.CDP(url)
    try:
        c.send("Runtime.enable")
        c.send("Page.enable")
        time.sleep(3.5)
        probe = """(() => {
          const links = [...document.querySelectorAll("a[href^='/']")].map(a=>a.getAttribute('href'));
          const badLinks = links.filter(h=>h && !h.startsWith('//') && !h.includes('sharecode='));
          return JSON.stringify({
            hasHelper: typeof window.withShareCode === 'function',
            getCode: typeof window.getShareCode === 'function' ? window.getShareCode() : '',
            allLinks: links,
            badLinks,
            withTest: window.withShareCode ? window.withShareCode('/review.html?examId=X') : '',
            withExternal: window.withShareCode ? window.withShareCode('https://example.com/a') : '',
            withHash: window.withShareCode ? window.withShareCode('/a?x=1') : ''
          });
        })()"""
        r = c.eval(probe)
        d = json.loads(r) if isinstance(r, str) else (r or {})
        check("透传助手已注入", d.get("hasHelper"))
        check("记住当前 sharecode", d.get("getCode") == CODE, d.get("getCode"))
        check("站内链接全部带码", not d.get("badLinks"), str(d.get("badLinks"))[:120])
        check("withShareCode 补码正确", CODE in d.get("withTest", ""), d.get("withTest"))
        check("外部链接不被改写", "sharecode" not in d.get("withExternal", ""), d.get("withExternal"))
        check("已有参数用 & 追加", "&sharecode=" in d.get("withHash", ""), d.get("withHash"))
    finally:
        c.close()
except Exception as ex:
    check("浏览器透传", False, str(ex)[:200])

print(f"\n=== 总结：通过 {passed} 项，失败 {failed} 项 ===")
sys.exit(1 if failed else 0)
