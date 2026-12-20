"""本轮修复的专项回归：大意翻译 / 写作题完整呈现 / 句子朗读模式 / M-W 男女音色。

用户反馈的四个问题：
  1. "大意"里显示的是英文原文、而且是错的；所有题目都该有解析
  2. 两个写作题呈现不完整、没有答案
  3. 听力里 W 是女声、M 是男声
  4. 句子朗读按钮形同虚设——该是"点哪句读哪句"，关掉时才是"点单词查翻译"

用法： .venv/Scripts/python.exe e2e_review_fixes.py [base_url] [exam_id]
"""
from __future__ import annotations

import json
import sys
import time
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
print("=== 1. 数据层：大意与解析 ===")
exam = get_exam()
qs = exam.get("questions", [])
check("题目数量正常", len(qs) >= 60, f"{len(qs)} 题")

no_analysis = [q["questionId"] for q in qs if not (q.get("analysis") or "").strip()]
check("每题都有解析", not no_analysis, f"缺失 {no_analysis[:6]}")

no_gist = [q["questionId"] for q in qs if not (q.get("gist") or "").strip()]
check("每题都有大意", not no_gist, f"缺失 {no_gist[:6]}")

# 大意必须是中文（至少对选择题而言）
en_gist = []
for q in qs:
    g = (q.get("gist") or "").strip()
    if not g:
        continue
    # 只看"题目问："这一段：它必须包含中文
    if "题目问：" in g:
        seg = g.split("题目问：", 1)[1].split("\n")[0]
        if seg and not any("\u4e00" <= c <= "\u9fff" for c in seg):
            en_gist.append(q["questionId"])
check("选择题的大意是中文翻译", not en_gist, f"仍是英文 {en_gist[:6]}")

# 大意不能只是英文原文（老 bug：直接取语篇首句）
# 写作题的"大意"就是中文写作要求，本身不是英文原文，单独排除。
raw_gist = []
for q in qs:
    g = (q.get("gist") or "").strip()
    if not g or q.get("type") == "writing":
        continue
    if "题目问：" not in g and "原句：" not in g:
        raw_gist.append(q["questionId"])
check("大意不再是语篇首句（老 bug）", not raw_gist, f"仍为原文 {raw_gist[:6]}")

# 写作题的大意必须是中文写作要求
writing_gist_cn = []
for q in qs:
    if q.get("type") != "writing":
        continue
    g = (q.get("gist") or "").strip()
    if not g or not any("\u4e00" <= c <= "\u9fff" for c in g):
        writing_gist_cn.append(q["questionId"])
check("写作题大意是中文写作要求", not writing_gist_cn, f"非中文 {writing_gist_cn[:6]}")

# 写作题题干不应残留 PDF 物理折行。
# 注意：编号条目（"1.…" "2.…"）之间本来就用单换行分隔，这是正确的；
# 要查的是"半句折行"——上一行没说完，下一行却从小写字母接着写。
writing_fold = []
for q in qs:
    if q.get("type") != "writing":
        continue
    lines = [l for l in (q.get("stem") or "").splitlines() if l.strip()]
    if any(a.strip()[-1] not in ".!?。！？" and not a.strip().endswith(",;:，；")
           and b.strip()[:1].islower()
           for a, b in zip(lines, lines[1:])):
        writing_fold.append(q["questionId"])
check("写作题题干无物理折行", not writing_fold, f"仍折行 {writing_fold[:6]}")

# 解析要讲清"怎么得出这个答案"
weak = [q["questionId"] for q in qs
        if q.get("type") in ("listening", "reading", "cloze", "fill", "seven_choose_five")
        and len((q.get("analysis") or "")) < 60]
check("客观题解析有实质内容", not weak, f"过短 {weak[:6]}")

# 解析逐题不同
analyses = {q["questionId"]: (q.get("analysis") or "") for q in qs}
check("解析逐题不同", len(set(analyses.values())) >= len(qs) * 0.9,
      f"{len(set(analyses.values()))} 种 / {len(qs)} 题")

# --------------------------------------------------------------------------
print("\n=== 2. 数据层：写作题 ===")
writing = [q for q in qs if q.get("type") == "writing"]
check("有 2 道写作题", len(writing) == 2, f"{len(writing)} 道")

for q in writing:
    qid = q["questionId"]
    ana = q.get("analysis") or ""
    check(f"第{qid}题解析含题目分析", "【题目分析】" in ana, ana[:40])
    check(f"第{qid}题解析含写作思路", "【写作思路】" in ana)
    check(f"第{qid}题解析含高级词汇", "【可用高级词汇】" in ana)
    check(f"第{qid}题解析含句型句式", "【可套用句型】" in ana)
    check(f"第{qid}题有参考范文", len((q.get("referenceEssay") or "").strip()) > 100,
          f"{len(q.get('referenceEssay') or '')} 字符")
    check(f"第{qid}题答案已给出", bool((q.get("answer") or "").strip()), q.get("answer", "")[:30])

# 读后续写题：材料与开头语必须分离
cont = [q for q in writing if q.get("writingKind") == "continuation"]
check("识别出读后续写题", len(cont) == 1, f"{len(cont)} 道")
if cont:
    c = cont[0]
    check("续写材料完整保留", len(c.get("passage") or "") > 800, f"{len(c.get('passage') or '')} 字符")
    check("题干含段落开头语", "开头语" in (c.get("stem") or ""), (c.get("stem") or "")[:50])
    paras = [p for p in (c.get("passage") or "").split("\n\n") if p.strip()]
    bad_para = [i for i, p in enumerate(paras) if "\n" in p]
    check("材料做了段落重建（无物理折行）", not bad_para,
          f"第{bad_para}段内含单换行" if bad_para else f"{len(paras)} 段")
    lines = [l for l in (c.get("passage") or "").split("\n") if l.strip()]
    hard = any(a.strip() and b.strip() and a.strip()[-1] not in ".!?"
               and not a.strip().endswith(",;:") and b.strip()[:1].islower()
               for a, b in zip(lines, lines[1:]))
    check("材料无半句折行", not hard, "存在折行" if hard else "")

# --------------------------------------------------------------------------
print("\n=== 3. 浏览器层：写作面板与句子朗读 ===")
cdp = E.CDP(f"{BASE}/review.html?examId={EXAM}&qid=66&reveal=1")
try:
    cdp.send("Runtime.enable")
    cdp.send("Page.enable")
    cdp.eval("location.href")
    time.sleep(5)

    check("写作题有专项面板", (cdp.eval("document.querySelectorAll('.writing-panel').length") or 0) >= 1)
    secs = cdp.eval("[...document.querySelectorAll('.wp-sec-t')].map(e=>e.textContent.trim())")
    joined = " ".join(secs or [])
    check("面板含题目分析", "题目分析" in joined, str(secs))
    check("面板含写作思路", "写作思路" in joined)
    check("面板含高级词汇", "高级词汇" in joined)
    check("面板含优秀范文", "范文" in joined)
    essay_len = cdp.eval("document.querySelector('.wp-essay-body')?.textContent?.length||0")
    check("范文正文非空", (essay_len or 0) > 100, f"{essay_len} 字符")

    # 大意显示中文
    gist_cn = cdp.eval("""(() => {
      const t = document.getElementById('dimContent')?.textContent||'';
      return /[\\u4e00-\\u9fff]/.test(t);
    })()""")
    check("页面大意为中文", bool(gist_cn))

    # ---- 句子朗读模式 ----
    cdp.eval(f"location.href='{BASE}/review.html?examId={EXAM}&qid=1'")
    time.sleep(5)
    cdp.eval("""(() => {
      window.__tts=[]; window.__sp=[];
      const of=window.fetch;
      window.fetch=function(u,o){ window.__tts.push(String(u)); return of.apply(this,arguments); };
      const os=window.speechSynthesis.speak.bind(window.speechSynthesis);
      window.speechSynthesis.speak=function(u){ window.__sp.push(u.text); return os(u); };
      return true; })()""")

    # 未开启：点单词弹释义、不朗读
    cdp.eval("""(() => { const w=document.querySelector('#passageBox .clickable-word');
      if(w) w.click(); return true; })()""")
    time.sleep(1.2)
    pop = cdp.eval("document.getElementById('wordPopover')?.style.display||''")
    check("未开朗读模式：点单词出释义", pop == "block", f"display={pop}")
    check("未开朗读模式：点单词不朗读", len(cdp.eval("window.__sp||[]")) == 0)

    # 开启后：点句子只读这一句
    cdp.eval("document.getElementById('speakSentBtn').click()")
    time.sleep(0.6)
    check("朗读模式已开启", bool(cdp.eval("document.getElementById('speakSentBtn').classList.contains('on')")))
    cdp.eval("""(() => {
      const nodes=[...document.querySelectorAll('#passageBox .passage-sentence')];
      if(nodes.length>2) nodes[2].click();
      return true; })()""")
    time.sleep(10)
    tts = cdp.eval("(window.__tts||[]).filter(u=>u.includes('/api/tts'))")
    check("句子朗读触发了音频请求", len(tts) > 0, f"{len(tts)} 次")
    check("只朗读被点击的那一句（不连续播放）", len(tts) <= 2, f"{len(tts)} 次请求")
    if tts:
        check("音频请求带性别参数", "gender=" in tts[0], tts[0][-40:])

    # M/W 标签渲染
    spk = cdp.eval("document.querySelectorAll('#passageBox .spk').length")
    check("听力原文显示说话人标签", (spk or 0) >= 2, f"{spk} 个")
    genders = cdp.eval("""(() => {
      const g={};
      document.querySelectorAll('#passageBox .passage-sentence').forEach(n=>{
        const d=n.dataset.gender; if(d) g[d]=(g[d]||0)+1; });
      return g; })()""")
    check("句子带性别标记（区分男女声）",
          bool(genders and (genders.get("m") or genders.get("f"))), str(genders))

    errs = [c for c in cdp.console if c.startswith("ERROR") or c.startswith("EXCEPTION")]
    check("无 JS 运行时错误", not errs, str(errs[:2]))
finally:
    cdp.close()

print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
sys.exit(1 if FAIL else 0)
