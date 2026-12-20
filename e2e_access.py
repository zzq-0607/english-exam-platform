"""访问码安全回归：验证服务端真的拦得住，而不只是前端拦一道。"""
import json
import sys
import urllib.error
import urllib.request

API = "http://127.0.0.1:8000"
CODE = "class2026"


def req(path, method="GET", body=None, cookie=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    r = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, resp.headers.get("Set-Cookie"), resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Set-Cookie"), e.read().decode("utf-8", "ignore")


def check(label, cond, detail=""):
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}" + (f"  {detail}" if detail else ""))
    return bool(cond)


ok = True
print("===== 访问码服务端校验 =====")
# 关闭访问码时一切照常
st, _, _ = req("/api/access", "POST", {"enabled": False})
ok &= check("关闭访问码", st == 200)
st, _, _ = req("/api/exams")
ok &= check("未开访问码可访问", st == 200, f"status={st}")

# 开启访问码
st, _, _ = req("/api/access", "POST", {"enabled": True, "code": CODE})
ok &= check("开启访问码", st == 200)

st, _, _ = req("/api/exams")
ok &= check("无票据直接调 API 被拒", st == 401, f"status={st}")
st, _, _ = req("/api/exam/whatever/review")
ok &= check("直接取讲评数据被拒", st == 401, f"status={st}")
st, _, _ = req("/api/exam/whatever/export")
ok &= check("直接导出被拒", st == 401, f"status={st}")
st, _, _ = req("/api/access", "POST", {"code": "hacked"})
ok &= check("未验码不能改访问码", st == 401, f"status={st}")

# 错误码
st, _, body = req("/api/access/verify", "POST", {"code": "wrong"})
ok &= check("错误访问码不通过", st == 200 and json.loads(body).get("ok") is False)

# 正确码 -> 发票据
st, cookie, body = req("/api/access/verify", "POST", {"code": CODE})
ok &= check("正确访问码通过并下发票据", st == 200 and json.loads(body).get("ok") and cookie and "wb_access" in cookie,
            (cookie or "")[:60])
ck = (cookie or "").split(";")[0]
st, _, _ = req("/api/exams", cookie=ck)
ok &= check("带票据可访问", st == 200, f"status={st}")

# 复原
req("/api/access", "POST", {"enabled": False}, cookie=ck)
st, _, _ = req("/api/exams")
ok &= check("关闭后恢复开放", st == 200, f"status={st}")
print("\n结果:", "全部通过" if ok else "存在失败项")
sys.exit(0 if ok else 1)
