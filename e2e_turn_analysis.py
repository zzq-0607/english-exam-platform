"""第十轮专项回归：发言轮次音色 + 逐选项详细解析。

用户反馈（23:17）：
  "这里有个bug就是现在是用句号来划分的音色。但是实际上是W之后是女声一直到碰到M都是同一个声音，
   到了M之后就是男声，一直到碰到W之前都是男声。"
  "另外每一道题下面我都希望有一个如图解释的详细解析而不是一个潦草的翻译。"

两个根因：
  1. 音色被"句号"划分 —— 早期版本按行切句、靠 curGender 临时继承性别，
     遇到 PDF 折行（续行）就丢归属；而且一句一合成，每句单独挑音色，
     听感上同一轮对话里音色在跳。
     → 改成**发言轮次模型**：一个轮次 = 一个音色 = 一个音频。
  2. 解析只有一段"思路点拨"，没说清每个选项为什么对/为什么错
     → 后端新增【选项解析】段落，逐项给出中文释义与判断依据。

用法： .venv/Scripts/python.exe e2e_turn_analysis.py [base_url] [exam_id]
"""
from __future__ import annotations

import json
import re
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
print("=== 1. 数据层：每题都有详细解析（含逐选项解析）===")
exam = get_exam()
qs = exam.get("questions", [])
check("题数正常", len(qs) > 0, f"{len(qs)} 题")

no_analysis = [q["questionId"] for q in qs if not (q.get("analysis") or "").strip()]
check("每题都有解析", not no_analysis, f"缺 {no_analysis[:6]}")

# 有选项的题必须带【选项解析】
choice_types = {"listening", "reading", "cloze", "fill", "seven_choose_five", "choice"}
with_opts = [q for q in qs if q.get("options") and q.get("type") in choice_types]
no_opt_reason = [q["questionId"] for q in with_opts
                 if "【选项解析】" not in (q.get("analysis") or "")]
check("有选项的题都有【选项解析】", not no_opt_reason,
      f"{len(with_opts)} 题中缺 {len(no_opt_reason)}: {no_opt_reason[:6]}")

# 逐选项解析要逐项覆盖所有选项
bad_cover = []
for q in with_opts:
    a = q.get("analysis") or ""
    tail = a.split("【选项解析】")[-1]
    for i, opt in enumerate(q.get("options") or []):
        ch = "ABCDEFGH"[i]
        if not re.search(rf"·\s*{ch}\b", tail):
            bad_cover.append(f"{q['questionId']}{ch}")
check("逐项覆盖所有选项", not bad_cover, f"漏 {bad_cover[:6]}")

# 干扰项理由要带中文释义（不是空话）
vague = []
for q in with_opts:
    tail = (q.get("analysis") or "").split("【选项解析】")[-1]
    for line in tail.split("\n"):
        m = re.match(r"·\s*([A-H])\b.*?——\s*(.+)$", line)
        if not m:
            continue
        letter, reason = m.group(1), m.group(2)
        # 干扰项（非正确项）必须给出具体理由
        if letter != (q.get("answer") or "")[:1].upper() and len(reason) < 12:
            vague.append(f"{q['questionId']}{letter}")
check("干扰项都有具体理由", not vague, f"过于笼统 {vague[:6]}")

# 解析内容不能只是翻译（要有解题思路）
no_method = []
for q in qs:
    a = q.get("analysis") or ""
    if q.get("type") == "writing":
        continue
    if not re.search(r"(定位|判断依据|依据|考查|评分|时态|语法|搭配|衔接)", a):
        no_method.append(q["questionId"])
check("解析含解题方法（不是只有翻译）", not no_method, f"缺 {no_method[:6]}")

# --------------------------------------------------------------------------
print("\n=== 2. 浏览器层：发言轮次模型 ===")
cdp = E.CDP(f"{BASE}/review.html?examId={EXAM}&qid=1&reveal=1")
try:
    cdp.send("Runtime.enable")
    cdp.send("Page.enable")
    cdp.eval("location.href")
    time.sleep(8)

    sents = cdp.eval("""[...document.querySelectorAll('#passageBox .passage-sentence')]
        .map(n => ({i: n.dataset.i, turn: n.dataset.turn, g: n.dataset.gender || '',
                    t: n.textContent.trim()}))""")
    check("听力原文切成多句", len(sents or []) >= 3, f"{len(sents or [])} 句")

    # 轮次必须是连续的：同一轮内的句子 turn 相同
    turns = [s["turn"] for s in (sents or [])]
    check("每句都有轮次编号", all(t not in (None, "") for t in turns), str(turns))

    # 轮次不能被拆散（同一轮连续出现）
    seen = []
    for t in turns:
        if not seen or seen[-1] != t:
            seen.append(t)
    check("轮次连续不交叉", len(seen) == len(set(seen)), f"轮次序列 {seen}")

    # 同一轮内性别必须一致
    by_turn: dict[str, set] = {}
    for s in (sents or []):
        by_turn.setdefault(s["turn"], set()).add(s["g"])
    bad = {t: sorted(v) for t, v in by_turn.items() if len(v) > 1}
    check("同一轮次性别一致", not bad, str(bad))

    # 徽标数 = 轮次数（每轮一个徽标，不是每句一个）
    badges = cdp.eval("""[...document.querySelectorAll('#passageBox .spk')].map(s => s.textContent)""")
    check("徽标数 = 轮次数", len(badges or []) == len(seen),
          f"{len(badges or [])} 个徽标 / {len(seen)} 轮")

    # 男女轮次都有
    gs = {s["g"] for s in (sents or [])}
    check("存在男声轮次", "m" in gs, str(sorted(gs)))
    check("存在女声轮次", "f" in gs, str(sorted(gs)))

    # ---- 朗读时按轮次合成 ----
    cdp.eval("""
    (() => {
      window.__req = [];
      const of = window.fetch;
      window.fetch = function (u, o) {
        const s = String(u);
        if (s.indexOf('/api/tts') >= 0) window.__req.push(s);
        return of.apply(this, arguments);
      };
      const nodes = [...document.querySelectorAll('#passageBox .passage-sentence')];
      audioPlayer.nodes = nodes;
      audioPlayer.sentences = nodes.map(n => stripSpeakerTag(n.textContent.trim()) || n.textContent.trim());
      audioPlayer.genders = nodes.map(n => (n.dataset && n.dataset.gender) || '');
      audioPlayer.on = true;
      audioPlayer.server = true;
      return true;
    })()
    """)

    # 找一个"轮次内有 ≥2 句"的轮次，从其中第一句播放
    target = None
    for t in seen:
        idxs = [i for i, s in enumerate(sents or []) if s["turn"] == t]
        if len(idxs) >= 2:
            target = (t, idxs[0], idxs[-1])
            break
    check("存在多句轮次（可验证整轮合成）", target is not None,
          str(target))

    if target:
        t, first, last = target
        cdp.eval(f"window.__req = []; playServerSentence({first})")
        time.sleep(22)
        reqs = cdp.eval("window.__req || []")
        check("整轮只发一次请求", len(reqs or []) == 1, f"{len(reqs or [])} 次")
        if reqs:
            url = reqs[0]
            check("请求带性别参数", "gender=" in url, url[-30:])
            # 请求文本应包含该轮的全部句子（去掉说话人徽标后比对实词）
            from urllib.parse import unquote
            turn_words = " ".join(
                re.sub(r"[MW]:", "", sents[i]["t"]) for i in range(first, last + 1)
            )
            key = re.search(r"text=([^&]+)", url)
            if key:
                sent_text = unquote(key.group(1)).lower()
                probe = [w for w in re.findall(r"[A-Za-z']{4,}", turn_words)][:6]
                check("合成文本包含整轮所有句子",
                      all(w.lower() in sent_text for w in probe),
                      f"{len(sent_text)} 字符 / 探测 {probe[:3]}")
            else:
                check("合成文本包含整轮所有句子", False, "URL 里没有 text 参数")

    # 句子朗读模式：点某句 → 只发 1 次请求，且性别取自该轮
    cdp.eval('document.getElementById("speakSentBtn").click()')
    time.sleep(0.8)
    cdp.eval("window.__req = []")
    cdp.eval("document.querySelectorAll('#passageBox .passage-sentence')[0].click()")
    time.sleep(22)
    reqs2 = cdp.eval("window.__req || []")
    check("句子朗读只发一次请求", len(reqs2 or []) == 1, f"{len(reqs2 or [])} 次")
    if reqs2:
        want = (sents or [])[0]["g"]
        check("句子朗读带上正确性别", f"gender={want}" in reqs2[0],
              f"期望 gender={want} → {reqs2[0][-24:]}")

    errs = [c for c in cdp.console if c.startswith("ERROR") or c.startswith("EXCEPTION")]
    check("无 JS 运行时错误", not errs, str(errs[:2]))
finally:
    cdp.close()

print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
sys.exit(1 if FAIL else 0)
