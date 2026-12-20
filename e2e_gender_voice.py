"""第九轮专项回归：范文排版 + M/W 男女音色。

用户反馈（22:24）：
  "这个作文页面的字符之间显示有问题 有很多空格（现在的情况是）。
   此外，听力部分不如上一版的发音正宗，而且现在还是没有做到 M 的发男声，W 发女声。"

三个根因：
  1. 范文是答案 PDF 的**物理折行**，一行一个 <div> → 断在半句话中间、行末大片空白
     （看着像"字符之间有空格"），末尾还混进页码 "10"
  2. 浏览器音色表是**异步加载**的，首次 getVoices() 返回空数组 →
     挑不到音色 → M/W 全用系统默认音色
  3. "female" 里含 "male"，子串匹配把**女声当成男声**
  4. audioPlayer.sentences 存的是**已剥离**说话人标记的文本 →
     sentenceGender() 认不出 M/W；且 PDF 折行造成的续行会丢说话人归属

用法： .venv/Scripts/python.exe e2e_gender_voice.py [base_url] [exam_id]
"""
from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, r"C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform")
import e2e_browser as E  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
EXAM = sys.argv[2] if len(sys.argv) > 2 else "a3675d8ae18b4a23a944ab707b3bcb09"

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


def get_exam() -> dict:
    with urllib.request.urlopen(f"{BASE}/api/exam/{EXAM}", timeout=30) as r:
        d = json.loads(r.read().decode("utf-8"))
    return d.get("exam", d)


# --------------------------------------------------------------------------
print("=== 1. 数据层：范文已重排 ===")
exam = get_exam()
writing = [q for q in exam.get("questions", []) if q.get("type") == "writing"]
check("有写作题", len(writing) >= 1, f"{len(writing)} 道")

for q in writing:
    qid = q["questionId"]
    essay = q.get("referenceEssay") or ""
    paras = [p for p in essay.split("\n\n") if p.strip()]
    check(f"第{qid}题范文有段落结构", len(paras) >= 1, f"{len(paras)} 段 / {len(essay)} 字符")
    check(f"第{qid}题范文无页码残留",
          not essay.strip().endswith(("10", "11", "9", "12")), repr(essay.strip()[-12:]))
    # 段内不应有"断在半句话"的物理折行（行尾不是句末标点、下一行也不是大写开头）
    hard = []
    for p in paras:
        lines = [l for l in p.split("\n") if l.strip()]
        for a, b in zip(lines, lines[1:]):
            if (a.strip()[-1] not in ".!?。！？"
                    and not a.strip().endswith(",;:，；")
                    and b.strip()[:1].islower()):
                hard.append(a.strip()[-28:])
    check(f"第{qid}题范文无物理折行", not hard, str(hard[:2]))
    check(f"第{qid}题范文无多余空格", "  " not in essay, "有连续空格" if "  " in essay else "")

# --------------------------------------------------------------------------
print("\n=== 1b. 服务端：微软自然音色（男女真的不同）===")
import hashlib  # noqa: E402

TTS_TEXT = "Do I need a card to enter the building?"


def tts_bytes(gender: str) -> bytes:
    """取服务端合成的音频字节（失败返回空）。"""
    url = f"{BASE}/api/tts?text={urllib.parse.quote(TTS_TEXT)}&lang=en-US"
    if gender:
        url += f"&gender={gender}"
    try:
        with urllib.request.urlopen(url, timeout=40) as r:
            return r.read()
    except Exception:
        return b""


m_audio = tts_bytes("m")
f_audio = tts_bytes("f")
check("服务端男声合成成功", len(m_audio) > 200, f"{len(m_audio)} 字节")
check("服务端女声合成成功", len(f_audio) > 200, f"{len(f_audio)} 字节")
if m_audio and f_audio:
    check("男女声音频确实不同",
          hashlib.md5(m_audio).hexdigest() != hashlib.md5(f_audio).hexdigest(),
          f"{hashlib.md5(m_audio).hexdigest()[:10]} vs {hashlib.md5(f_audio).hexdigest()[:10]}")
else:
    check("男女声音频确实不同", False, "合成失败，无法比对")

# 服务端后端能力：edge-tts 是性别感知后端
try:
    sys.path.insert(0, r"C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform")
    from parsers import tts as T  # noqa: E402
    check("edge-tts 在后端列表里", "edge-tts" in [b[0] for b in T._BACKENDS],
          str([b[0] for b in T._BACKENDS]))
    check("edge-tts 属于性别感知后端", "edge-tts" in T._GENDER_AWARE_BACKENDS,
          str(T._GENDER_AWARE_BACKENDS))
    check("edge-tts 语音是微软神经网络音色",
          "Neural" in T._bing_voice_for("en-US", "m"), T._bing_voice_for("en-US", "m"))
except Exception as exc:  # noqa: BLE001
    check("edge-tts 后端可用", False, str(exc)[:80])

# --------------------------------------------------------------------------
print("\n=== 2. 浏览器层：范文渲染 ===")
cdp = E.CDP(f"{BASE}/review.html?examId={EXAM}&qid=67&reveal=1")
try:
    cdp.send("Runtime.enable")
    cdp.send("Page.enable")
    cdp.eval("location.href")
    time.sleep(7)

    ps = cdp.eval("document.querySelectorAll('.wp-essay-body p').length")
    check("范文按段落渲染（<p>）", (ps or 0) >= 1, f"{ps} 段")
    check("不再是一行一个 <div>",
          (cdp.eval("document.querySelectorAll('.wp-essay-body > div').length") or 0) == 0,
          f"{cdp.eval('document.querySelectorAll(\".wp-essay-body > div\").length')} 个 div")
    # 每段的渲染行数应该接近自然折行（不会出现只剩两三个词的短行）
    lh = cdp.eval("""(()=>{const p=document.querySelector('.wp-essay-body p');
      if(!p) return 0; const lh=parseFloat(getComputedStyle(p).lineHeight)||20;
      return Math.round(p.getBoundingClientRect().height/lh);})()""")
    check("段落按自然行宽折行", (lh or 0) >= 5, f"首段渲染 {lh} 行")
    tail = cdp.eval("document.querySelector('.wp-essay-body')?.textContent?.trim().slice(-24)")
    check("范文末尾没有孤立页码", not str(tail).strip().endswith("10"), repr(tail))

    # ---- 音色表 ----
    print("\n=== 3. 浏览器层：M/W 男女音色 ===")
    # 音色表是异步加载的：ensureVoices() 有缓存，但 __voices 未必已回填，
    # 这里显式等一次 loadVoices() 再取，避免偶发的 null（测试不稳定）
    cdp.eval("ensureVoices().then(v => { window.__voices = v.length ? v : window.__voices; })",
             await_promise=True)
    n = cdp.eval("(window.__voices || []).length")
    check("音色表已加载", (n or 0) > 0, f"{n} 个音色")

    male = cdp.eval("(()=>{const p=pickVoicePlan('m');return p.voice?p.voice.name:null})()")
    female = cdp.eval("(()=>{const p=pickVoicePlan('f');return p.voice?p.voice.name:null})()")
    # Chrome 只有美式中性音色（Google US English）+ 英式男女声；
    # Edge 有微软美式自然男女声。两种浏览器都必须"能分出男女"，
    # 判据：音色不同 **或** 音高不同（见下方 pickVoicePlan 断言）。
    check("男声有可用音色", bool(male), str(male))
    check("女声有可用音色", bool(female), str(female))

    # 'female' 里含 'male'：不能因为子串匹配把女声判成男声
    fake = cdp.eval("""(()=>{
      const voices=[{name:'Google UK English Female',lang:'en-GB',localService:false},
                    {name:'Microsoft Zira',lang:'en-US',localService:true}];
      const old=window.__voices; window.__voices=voices;
      const m=pickVoicePlan('m'), f=pickVoicePlan('f');
      window.__voices=old;
      return {m:m.voice&&m.voice.name, f:f.voice&&f.voice.name,
              mp:m.pitch, fp:f.pitch};})()""")
    check("'female' 不被误判成男声",
          (fake or {}).get("m") != "Google UK English Female", str(fake))
    # 女声要么挑中 female 音色，要么靠音高区分
    check("女声能挑中 female 或靠音高区分",
          (fake or {}).get("f") == "Google UK English Female" or
          abs((fake or {}).get("mp", 1) - (fake or {}).get("fp", 1)) >= 0.15, str(fake))

    # ---- 听力：每句的说话人归属与音色 ----
    cdp.eval(f"location.href='{BASE}/review.html?examId={EXAM}&qid=1'")
    time.sleep(7)
    sents = cdp.eval("""[...document.querySelectorAll('#passageBox .passage-sentence')]
        .map(n=>({g:n.dataset.gender||'', t:n.textContent.trim()}))""")
    check("听力原文切成多句", len(sents or []) >= 3, f"{len(sents or [])} 句")
    gs = [s["g"] for s in (sents or [])]
    check("句子带性别标记", gs and all(g in ("m", "f") for g in gs), str(gs))
    check("男女都有", "m" in gs and "f" in gs, str(gs))
    # 续行（PDF 折行造成、没有 "W:" 前缀的行）必须继承上一个说话人的性别
    first_f = next((i for i, g in enumerate(gs) if g == "f"), None)
    if first_f is not None:
        cont_ok = all(gs[i] == "f" for i in range(first_f, len(gs)))
        check("续行继承说话人性别", cont_ok,
              str([s["t"][:26] for s in (sents or [])[first_f:first_f + 2]]))

    picked = cdp.eval("""(()=>{const out=[];
      document.querySelectorAll('#passageBox .passage-sentence').forEach(n=>{
        const p=pickVoicePlan(n.dataset.gender||'');
        out.push((n.dataset.gender||'')+'->'+(p.voice?p.voice.name:'无')+'@'+p.pitch);});
      return out;})()""")
    check("每句都能挑到音色", picked and all("->无" not in p for p in picked), str(picked))

    # 男女区分方式有两种：
    #   a) 挑到不同的音色（Edge：微软美式男声/女声）
    #   b) 同一个音色 + 不同音高（Chrome：只有美式中性音色时）
    # 两种都算通过，但必须能区分开
    plans = cdp.eval("""(()=>{const m=pickVoicePlan('m'), f=pickVoicePlan('f');
      return {mv:m.voice&&m.voice.name, ml:m.voice&&m.voice.lang, mp:m.pitch,
              fv:f.voice&&f.voice.name, fl:f.voice&&f.voice.lang, fp:f.pitch};})()""")
    diff_by_voice = (plans or {}).get("mv") != (plans or {}).get("fv")
    diff_by_pitch = abs((plans or {}).get("mp", 1) - (plans or {}).get("fp", 1)) >= 0.15
    check("男女可区分（音色不同或音高不同）",
          diff_by_voice or diff_by_pitch, str(plans))

    # 发音正宗：优先美式（高考听力录音是美式），英式只作兜底
    check("优先美式音色（en-US）",
          (plans or {}).get("ml") == "en-US" or (plans or {}).get("fl") == "en-US", str(plans))

    errs = [c for c in cdp.console if c.startswith("ERROR") or c.startswith("EXCEPTION")]
    check("无 JS 运行时错误", not errs, str(errs[:2]))
finally:
    cdp.close()

print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
sys.exit(1 if FAIL else 0)
