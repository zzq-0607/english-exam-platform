"""端到端回归：上传 -> 解析 -> 判分 -> 词典 -> 导出，覆盖高考卷与样例卷。"""
import json
import mimetypes
import re
import sys
import urllib.request
import uuid
from pathlib import Path

BASE = Path(__file__).parent
FIXTURES = BASE / "fixtures"
API = "http://127.0.0.1:8000"


def post_json(path, payload):
    req = urllib.request.Request(
        API + path, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode("utf-8"))


def get_json(path):
    with urllib.request.urlopen(API + path, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def upload(path: Path):
    name = path.name
    data = path.read_bytes()
    boundary = "----wb" + uuid.uuid4().hex
    body = b""
    for field, fname, content, ctype in [
        ("file", name, data, mimetypes.guess_type(name)[0] or "application/octet-stream")
    ]:
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{field}"; filename="{fname}"\r\n'.encode("utf-8")
        body += f"Content-Type: {ctype}\r\n\r\n".encode()
        body += content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        API + "/api/upload", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        info = json.loads(r.read().decode("utf-8"))
    CREATED.append(info["examId"])
    return info


CREATED: list[str] = []


def cleanup():
    """删掉本脚本上传的临时试卷，别在用户的试卷列表里留垃圾。"""
    for exam_id in CREATED:
        try:
            req = urllib.request.Request(f"{API}/api/exam/{exam_id}", method="DELETE")
            with urllib.request.urlopen(req, timeout=30):
                pass
        except Exception as e:
            print(f"  (清理失败 {exam_id}: {e})")
    CREATED.clear()


def latest(pattern):
    return sorted(FIXTURES.glob(pattern), key=lambda p: p.stat().st_mtime)[-1]


def check(label, cond, detail=""):
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {label}" + (f"  {detail}" if detail else ""))
    return bool(cond)


def run_gaokao():
    print("===== 高考卷 =====")
    exam_pdf = latest("*2026高考全国Ⅰ卷英语试题.pdf")
    ans_pdf = latest("*参考答案及听力原文.pdf")
    e1 = upload(exam_pdf)
    e2 = upload(ans_pdf)
    res = post_json("/api/parse", {"examId": e1["examId"], "answerExamId": e2["examId"],
                                   "examName": "2026高考全国Ⅰ卷英语试题"})
    exam = res["exam"]
    qs = exam["questions"]
    ok = True
    ok &= check("题数 = 67", len(qs) == 67, f"实际 {len(qs)}")
    from collections import Counter
    dist = Counter(q["type"] for q in qs)
    ok &= check("题型分布", dict(dist) == {"listening": 20, "reading": 15, "seven_choose_five": 5,
                                           "cloze": 15, "fill": 10, "writing": 2}, str(dict(dist)))
    ids = [q["questionId"] for q in qs]
    expect = [str(i) for i in range(1, 66)] + ["66", "67"]
    ok &= check("题号连续无重复", ids == expect, f"首尾 {ids[:3]}..{ids[-3:]}")
    real_ans = [q for q in qs if q.get("answerSource") == "original" and q["answer"] != "待复核（请人工填写或配置 AI 生成）"]
    ok &= check("原卷答案命中 >= 65", len(real_ans) >= 65, f"实际 {len(real_ans)}")
    tr = [q for q in qs if q.get("transcript")]
    ok &= check("听力原文覆盖 20 题", len(tr) == 20, f"实际 {len(tr)}")
    es = [q for q in qs if q.get("referenceEssay")]
    ok &= check("参考范文 2 篇", len(es) == 2, f"实际 {len(es)}")
    pg = [q for q in qs if q["type"] == "reading" and q.get("passage")]
    lens = sorted(len(q["passage"]) for q in pg)
    ok &= check("阅读语篇分篇（4 篇）", len(set(lens)) == 4, f"长度 {lens}")
    # 题干不得含试卷说明。
    # 注意：读后续写题的题干**必须**包含"阅读下面材料…"这句要求——
    # 它是给学生看的写作指令，不是要剔除的噪声，所以这类题排除在外。
    bad = [q["questionId"] for q in qs if q["type"] != "writing" and any(k in q["stem"] for k in
           ("听下面", "阅读下面材料", "从短文后的选项中", "共 5 小题", "满分"))]
    ok &= check("题干不含试卷说明", not bad, f"异常题号 {bad}")
    # 七选五题干必须含前后句
    s7 = [q for q in qs if q["type"] == "seven_choose_five"]
    ok &= check("七选五题干含 ____", all("____" in q["stem"] for q in s7))
    ok &= check("七选五题干不过短", all(len(q["stem"]) > 60 for q in s7),
                f"最短 {min(len(q['stem']) for q in s7)}")
    # 语法填空题干不得被截断在缩写处
    fl = {q["questionId"]: q["stem"] for q in qs if q["type"] == "fill"}
    ok &= check("58 题不被缩写截断", "A.D.220" in fl.get("58", ""), fl.get("58", "")[-40:])
    ok &= check("59/60 题干不同", fl.get("59") != fl.get("60"))
    ok &= check("62/63 题干不同", fl.get("62") != fl.get("63"))
    # 完形：多空同句时靠空格位置区分
    cl = {q["questionId"]: q["stem"] for q in qs if q["type"] == "cloze"}
    ok &= check("51/52 题干不同", cl.get("51") != cl.get("52"))
    ok &= check("54/55 题干不同", cl.get("54") != cl.get("55"))
    # 选项完整性
    cl_opts = [q for q in qs if q["type"] == "cloze"]
    ok &= check("完形每题 4 个选项", all(len(q["options"]) == 4 for q in cl_opts),
                f"异常 {[q['questionId'] for q in cl_opts if len(q['options']) != 4]}")
    rd_opts = [q for q in qs if q["type"] == "reading"]
    ok &= check("阅读每题 4 个选项", all(len(q["options"]) == 4 for q in rd_opts),
                f"异常 {[q['questionId'] for q in rd_opts if len(q['options']) != 4]}")
    ls_opts = [q for q in qs if q["type"] == "listening"]
    ok &= check("听力每题 3-4 个选项", all(len(q["options"]) >= 3 for q in ls_opts),
                f"异常 {[q['questionId'] for q in ls_opts if len(q['options']) < 3]}")
    # 英文空格
    joined = " ".join(q["stem"] for q in qs)
    ok &= check("英文单词未粘连", "Whois" not in joined and "theman" not in joined)
    # ---- 听力原文与题目的对应关系（曾因"均分法"整卷错位）----
    lis = [q for q in qs if q["type"] == "listening"]
    tr_map = {q["questionId"]: q.get("transcript", "") for q in lis}
    # 命题人给的原文分段标记（按内容定位，与标准答案一一对应）
    expect = {**{str(i): i for i in range(1, 6)},
              "6": 6, "7": 6, "8": 7, "9": 7, "10": 7,
              "11": 8, "12": 8, "13": 8, "14": 9, "15": 9, "16": 9,
              "17": 10, "18": 10, "19": 10, "20": 10}

    def text_no(txt):
        return re.sub(r"\s+", " ", txt).strip()

    # 用"某段原文的第一个关键词"作为该段的指纹，校验题号 → 原文段的映射
    fingerprints = {
        1: "card to enter the building", 2: "roast beef", 3: "fishermen fishing",
        4: "travel blog", 5: "Sarah Jones", 6: "Copenhagen", 7: "Garden hotel",
        8: "Jenny", 9: "Babylonia", 10: "lab rules",
    }
    wrong = []
    for qid, seg in expect.items():
        got = text_no(tr_map.get(qid, ""))
        fp = fingerprints.get(seg, "")
        if fp and fp.lower() not in got.lower():
            wrong.append(f"Q{qid}→Text{seg}")
    ok &= check("听力原文与题目逐题对应", not wrong, f"错位 {wrong}")

    # ---- 讲评质量：依据句要真实存在，讲解不能全卷一个模板 ----
    no_ev = [q["questionId"] for q in qs
             if q["type"] != "writing" and not (q.get("evidence") or "").strip()]
    ok &= check("每题都有依据句", not no_ev, f"缺依据句 {no_ev[:8]}")
    dirty = [q["questionId"] for q in qs
             if (q.get("evidence") or "").startswith("多余的")]
    ok &= check("依据句不含说明残句", not dirty, f"异常 {dirty}")
    analyses = {q["questionId"]: q.get("analysis", "") for q in qs}
    ok &= check("讲解逐题不同", len(set(analyses.values())) >= len(qs) * 0.9,
                f"仅 {len(set(analyses.values()))} 种 / {len(qs)} 题")
    ok &= check("讲解不暴露英文题型名",
                not any(re.search(r"本题考查[a-z_]+能力", a) for a in analyses.values()))

    # ---- PDF 段落重建（曾出现"每行断在半句话中间 + 中间空一堆格子"）----
    # 判据：语篇里不该再残留"上一行以非句末标点结尾、下一行却以小写开头"的物理折行。
    # 写作题的材料（读后续写原文）本来就是连续一整篇，
    # 段落重建对它不适用，单独排除。
    hard_wrap = []
    for q in qs:
        p = q.get("passage") or ""
        if not p.strip() or q["type"] == "writing":
            continue
        lines = p.split("\n")
        for i in range(len(lines) - 1):
            a, b = lines[i].strip(), lines[i + 1].strip()
            if a and b and a[-1] not in ".!?" and not a.endswith(",;:") and b[:1].islower():
                hard_wrap.append(q["questionId"])
                break
    ok &= check("语篇无物理折行残留", not hard_wrap, f"异常题号 {hard_wrap[:8]}")
    # 段落必须被真正分开。阅读/七选五/完形是多段文章，
    # 语法填空常常是一整篇连续文章（本来就只有一段），不能一概而论。
    multi_p = [q["questionId"] for q in qs
               if q.get("passage") and "\n\n" not in q["passage"]
               and q["type"] in ("reading", "seven_choose_five", "cloze")]
    ok &= check("多段语篇保留段落分隔", not multi_p, f"无段落 {multi_p[:8]}")
    # 段落内不能有换行残留（段落之间用 \n\n，段内必须是连续的一行）
    inner_break = []
    for q in qs:
        if q["type"] == "writing":
            continue
        for blk in (q.get("passage") or "").split("\n\n"):
            if "\n" in blk:
                inner_break.append(q["questionId"])
                break
    ok &= check("段落内部无换行残留", not inner_break, f"异常 {inner_break[:8]}")

    # ---- 依据句高亮必须唯一（曾用前 12 字符匹配，"SoFi Stadium" 同时命中两句）----
    # 这里直接复现前端的新算法：按词重合度打分取最高分，且必须 >= 0.5 才算命中
    def _best_sentence(src, ev):
        ev_w = {w for w in re.split(r"[^A-Za-z0-9']+", ev.lower()) if len(w) > 2}
        if not ev_w:
            return -1
        sents = [s for s in re.split(r"[.!?。！？]+", src) if s.strip()]
        best, best_score = -1, 0.0
        for i, s in enumerate(sents):
            if ev.lower() in s.lower():
                return i
            words = {w for w in re.split(r"[^A-Za-z0-9']+", s.lower()) if len(w) > 2}
            score = len(ev_w & words) / len(ev_w)
            if score > best_score:
                best, best_score = i, score
        return best if best_score >= 0.5 else -1

    bad_hl = []
    for q in qs:
        ev = (q.get("evidence") or "").strip()
        src = (q.get("transcript") or "").strip() or (q.get("passage") or "")
        if not ev or not src:
            continue
        sents = [s for s in re.split(r"[.!?。！？]+", src) if s.strip()]
        idx = _best_sentence(src, ev)
        # 新算法必须能定位到依据句
        if idx < 0:
            bad_hl.append(f"{q['questionId']}:定位失败")
            continue
        # 定位到的句子必须与依据句足够相关（词重合度高）
        words = {w for w in re.split(r"[^A-Za-z0-9']+", sents[idx].lower()) if len(w) > 2}
        ev_w = {w for w in re.split(r"[^A-Za-z0-9']+", ev.lower()) if len(w) > 2}
        if ev_w and len(ev_w & words) / len(ev_w) < 0.5:
            bad_hl.append(f"{q['questionId']}:命中句不相关")
    ok &= check("依据句唯一且能正确定位", not bad_hl, f"异常 {bad_hl[:6]}")
    # 判分
    sid = e1["examId"]
    answers = {}
    for q in qs:
        if q["type"] in ("listening", "reading", "seven_choose_five", "cloze"):
            answers[q["questionId"]] = q.get("answer", "")
    res2 = post_json(f"/api/exam/{sid}/grade", {"answers": answers})
    ok &= check("判分接口可用", res2.get("scored", 0) >= 50 and res2.get("totalScore", 0) >= 50,
                json.dumps(res2, ensure_ascii=False)[:120])
    # 导出
    for path, label in [(f"/api/exam/{sid}/export", "导出 HTML"),
                        (f"/api/exam/{sid}/export/doc?fmt=pptx", "导出 PPTX"),
                        (f"/api/exam/{sid}/export/doc?fmt=pdf", "导出 PDF")]:
        try:
            with urllib.request.urlopen(API + path, timeout=180) as r:
                size = len(r.read())
            ok &= check(label, size > 800, f"{size} bytes")
        except Exception as e:
            ok &= check(label, False, str(e)[:80])
    # 词典
    for w, label in [("significant", "词典命中真题词"), ("museum", "词典命中主题词"),
                     ("gallery", "词典命中主题词"), ("zzzznotaword", "未收录词不报错")]:
        try:
            r = get_json("/api/word?word=" + w)
            if w == "zzzznotaword":
                ok &= check(label, r.get("found") is False, json.dumps(r, ensure_ascii=False)[:60])
            else:
                ok &= check(label, bool(r.get("found")), json.dumps(r, ensure_ascii=False)[:60])
        except Exception as e:
            ok &= check(label, False, str(e)[:80])
    return ok


def run_sample():
    print("===== 样例卷 =====")
    sample = FIXTURES / "sample_exam.txt"
    e1 = upload(sample)
    payload = {"examId": e1["examId"], "examName": "回归样例"}
    res = post_json("/api/parse", payload)
    qs = res["exam"]["questions"]
    ok = True
    ok &= check("题数 = 4", len(qs) == 4, f"实际 {len(qs)}")
    types = [q["type"] for q in qs]
    ok &= check("题型 reading/cloze/choice", types[:3] == ["reading", "reading", "cloze"], str(types))
    ok &= check("完形题干完整", qs[2]["stem"].startswith("He ____") and "up early" in qs[2]["stem"],
                qs[2]["stem"])
    ok &= check("完形选项 4 个", len(qs[2]["options"]) == 4, str(qs[2]["options"]))
    ok &= check("答案解析到 1-4", all(q["answer"] in "ABCD" for q in qs), str([q["answer"] for q in qs]))
    ok &= check("阅读题有语篇", all(q["passage"] for q in qs[:2]))
    return ok


if __name__ == "__main__":
    a = run_gaokao()
    b = run_sample()
    cleanup()
    print("\n======== 总结 ========")
    print("高考卷:", "全部通过" if a else "存在失败项")
    print("样例卷:", "全部通过" if b else "存在失败项")
    sys.exit(0 if (a and b) else 1)
