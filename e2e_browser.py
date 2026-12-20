"""用 Chrome DevTools Protocol 驱动真实浏览器验证前端行为。

比无头截图更严格：能拿到控制台错误、网络请求、页面内变量。
用法: .venv/Scripts/python.exe e2e_browser.py <url>
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import websocket

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
if not os.path.exists(CHROME):
    CHROME = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_json(url: str, timeout: float = 25.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                return json.load(r)
        except Exception:
            time.sleep(0.4)
    return None


class CDP:
    def __init__(self, url: str):
        self.port = free_port()
        self.profile = tempfile.mkdtemp(prefix="cdp-")
        self.proc = subprocess.Popen(
            [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--disable-dev-shm-usage", "--hide-scrollbars",
             "--window-size=1680,1050",
             "--autoplay-policy=no-user-gesture-required",
             f"--remote-debugging-port={self.port}",
             f"--user-data-dir={self.profile}", url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        info = wait_json(f"http://127.0.0.1:{self.port}/json/list")
        if not info:
            raise RuntimeError("无法连接 Chrome 调试端口")
        target = next((t for t in info if t.get("type") == "page"), info[0])
        self.ws = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=60)
        self._id = 0
        self.console = []
        self.requests = []
        self.failures = []

    def send(self, method: str, params: dict | None = None, wait: bool = True):
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        if not wait:
            return None
        deadline = time.time() + 45
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("method") == "Runtime.consoleAPICalled":
                args = " ".join(str(a.get("value", a.get("description", "")))
                                for a in msg["params"].get("args", []))
                self.console.append(f"{msg['params'].get('type')}: {args}")
            elif msg.get("method") == "Runtime.exceptionThrown":
                det = msg["params"].get("exceptionDetails", {})
                self.console.append("EXCEPTION: " + str(det.get("text")) + " " +
                                    str((det.get("exception") or {}).get("description", ""))[:300])
            elif msg.get("method") == "Network.requestWillBeSent":
                u = msg["params"]["request"]["url"]
                self.requests.append(u)
            elif msg.get("method") == "Network.loadingFailed":
                self.failures.append(msg["params"].get("errorText"))
            elif msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method} 失败: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(f"{method} 超时")

    def eval(self, expr: str, await_promise: bool = False):
        r = self.send("Runtime.evaluate", {
            "expression": expr, "returnByValue": True,
            "awaitPromise": await_promise, "userGesture": True,
        })
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            raise RuntimeError(str(r["exceptionDetails"])[:400])
        return res.get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass
        try:
            self.proc.terminate()
            self.proc.wait(timeout=8)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        try:
            import shutil
            shutil.rmtree(self.profile, ignore_errors=True)
        except Exception:
            pass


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
    url = f"{base}/review.html?examId={exam}&qid=1&reveal=1"

    print("=== 浏览器端行为验证 (CDP) ===")
    cdp = CDP(url)
    try:
        cdp.send("Runtime.enable")
        cdp.send("Network.enable")
        cdp.send("Page.enable")
        cdp.eval("location.href")
        time.sleep(4)

        # 页面基本渲染
        title = cdp.eval("document.getElementById('examTitle')?.textContent || ''")
        check("讲评页标题渲染", bool(title), title[:40])
        secs = cdp.eval("document.querySelectorAll('#sectionBar .section-card').length")
        check("题型分区卡片存在", (secs or 0) >= 5, f"{secs} 个板块")
        sents = cdp.eval("document.querySelectorAll('#passageBox .passage-sentence').length")
        check("原文句子已切分", (sents or 0) > 0, f"{sents} 句")
        ev = cdp.eval("document.querySelectorAll('#passageBox .passage-sentence.evidence').length")
        check("依据句高亮唯一", (ev or 0) <= 1, f"{ev} 处高亮")

        # 段落完整性：左栏 <p> 数量与每段句数
        para_info = cdp.eval("""(() => {
          const ps = [...document.querySelectorAll('#passageBox p')];
          return ps.map(p => ({
            tag: p.className || 'p',
            len: p.textContent.trim().length,
            hasNewline: /\\n/.test(p.textContent),
            spans: p.querySelectorAll('.passage-sentence').length
          }));
        })()""")
        check("段落均为 <p> 结构", isinstance(para_info, list) and len(para_info) > 0,
              f"{len(para_info or [])} 段")
        bad_nl = [p for p in (para_info or []) if p.get("hasNewline")]
        check("段落内无换行残留", not bad_nl, f"异常 {len(bad_nl)} 段")
        multi = [p for p in (para_info or []) if p.get("spans", 0) > 1]
        check("段落包含完整多句", len(multi) >= 1, f"{len(multi)} 段含多句")

        # 播放按钮
        has_bar = cdp.eval("getComputedStyle(document.getElementById('audioBar')).display !== 'none'")
        check("听力题显示播放栏", bool(has_bar))

        # 点击播放：观察是否请求服务端 TTS
        cdp.eval("""(() => {
          window.__ttsReq = [];
          window.__speakCalls = [];
          const of = window.fetch;
          window.fetch = function(u, o){ window.__ttsReq.push(String(u)); return of.apply(this, arguments); };
          const os = window.speechSynthesis.speak.bind(window.speechSynthesis);
          window.speechSynthesis.speak = function(u){ window.__speakCalls.push(u.text); return os(u); };
          document.getElementById('playAudioBtn').click();
          return true;
        })()""")
        time.sleep(12)
        tts_reqs = cdp.eval("window.__ttsReq || []")
        speak_calls = cdp.eval("window.__speakCalls || []")
        tts_hits = [u for u in (tts_reqs or []) if "/api/tts" in u]
        check("播放触发服务端 TTS 请求", len(tts_hits) >= 1, f"{len(tts_hits)} 次请求")
        playing = cdp.eval("document.querySelectorAll('#passageBox .passage-sentence.playing').length")
        check("朗读时有句子高亮跟随", (playing or 0) >= 1, f"{playing} 句高亮")
        prog = cdp.eval("document.getElementById('audioProgress')?.textContent || ''")
        check("播放进度有显示", bool(prog), prog[:30])

        # 切到阅读题，验证无播放栏
        cdp.eval("""(() => {
          const cards = [...document.querySelectorAll('#sectionBar .section-card')];
          const c = cards.find(x => x.dataset.type === 'reading');
          if (c) c.click();
          return true;
        })()""")
        time.sleep(2.5)
        has_bar2 = cdp.eval("getComputedStyle(document.getElementById('audioBar')).display !== 'none'")
        check("阅读题隐藏播放栏", not has_bar2)

        # 控制台错误
        errs = [c for c in cdp.console if c.startswith("ERROR") or c.startswith("EXCEPTION")]
        check("无 JS 运行时错误", not errs, f"{len(errs)} 个: {errs[:2]}")

        # 静态资源可达（用 Performance API 查，避免 Network.enable 时机问题）
        res = cdp.eval("""(() => {
          const e = performance.getEntriesByType('resource')
            .filter(x => x.name.includes('/static/'))
            .map(x => ({ name: x.name.split('/').pop(), size: x.transferSize }));
          return e;
        })()""")
        check("静态资源已加载", len(res or []) >= 2, f"{len(res or [])} 个: {[r['name'] for r in (res or [])]}")

    finally:
        cdp.close()

    print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
