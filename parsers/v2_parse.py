"""v2 严格数据结构组装 + 对外 run_v2_parse() 入口。

流程：PDF → v2_clean → v2_sections → v2_parsers → 合并答案 → 组装 schema → parse_report
"""
from __future__ import annotations
import re
import json
from pathlib import Path
from typing import Optional
from .v2_clean import run_clean, CleanReport
from .v2_sections import run_split, SplitReport, Section
from .v2_parsers import dispatch_parsers, parse_answer_zone, Question


# ---------------------------------------------------------------- 常量

# region 自动识别（从文件名和内容猜）
REGION_MAP = {
    "省卷": "gd_province", "广东": "gd_province", "中考": "gd_province",
    "广州": "guangzhou", "越秀": "guangzhou",
    "深圳": "shenzhen",
    "佛山": "foshan",
    "小学": "primary", "六年级": "primary", "期末": "primary",
}

STAGE_MAP = {
    "小学": "primary", "六年级": "primary", "期末": "primary",
    "中考": "junior", "初中": "junior",
}


# ---------------------------------------------------------------- 组装

def _guess_region_stage(name: str, text_head: str) -> tuple[str, str]:
    blob = name + "\n" + text_head
    region = "gd_province"
    for kw, val in REGION_MAP.items():
        if kw in blob:
            region = val
            break
    stage = "junior"
    for kw, val in STAGE_MAP.items():
        if kw in blob:
            stage = val
            break
    return region, stage


def _guess_grade(section_title: str) -> Optional[int]:
    for m in re.finditer(r"(六|七|八|九|5|6|7|8|9)年级", section_title):
        cn = m.group(1)
        return {"六": 6, "六": 6, "5": 5, "6": 6, "7": 7, "八": 8, "9": 9}.get(cn)
    return None


def _build_modules(sections: list[Section], questions: list[Question]) -> list[dict]:
    """按 section 组装 modules 数组。

    关键：dispatch_parsers 可能因为解析器返回比 section.q_no_list 更多的题
    （如小学卷第二篇阅读 passage 里没有独立题号，但解析器还是按 passage 解析出了 5 题），
    这些额外的题 q_index 是连续的（61-65），q_no=0。
    这里用"按 q_index 范围归属 + 连续块扩展"的策略，确保 dispatch 返回的所有题都归到某 module。
    """
    # 先按 section 声明的范围建 module
    sec_by_q = {}  # q_index → section index
    for si, sec in enumerate(sections):
        for qi in range(sec.q_index_start, sec.q_index_end + 1):
            sec_by_q[qi] = si

    # 扩展：找没归属的题（dispatch 额外解析出来的，如小学卷 61-65）
    if questions:
        max_declared = max((sec.q_index_end for sec in sections if sec.q_index_start <= sec.q_index_end), default=0)
        # 找这些"孤儿题"的归属：和前一个 section 同类型就归前一个
        last_sec_idx = None
        for q in sorted(questions, key=lambda q: q.q_index):
            if q.q_index in sec_by_q:
                last_sec_idx = sec_by_q[q.q_index]
            elif last_sec_idx is not None and q.q_index > max_declared:
                sec_by_q[q.q_index] = last_sec_idx  # 归到最近的 section

    # 按 section 聚合
    sec_groups: dict[int, list[Question]] = {}
    for q in questions:
        si = sec_by_q.get(q.q_index)
        if si is not None:
            sec_groups.setdefault(si, []).append(q)

    # 从 section.body_lines 提取 passage（阅读/完形类 section 的文章正文）
    def _extract_passage(sec) -> str:
        """去掉题号行/选项行/板块标题行，剩下的就是 passage。"""
        import re
        QNUM_LINE = re.compile(r"^\s*\d{1,3}\s*[.．、)）]\s*[A-Z]")  # 选项表行
        OPTION_LINE = re.compile(r"^\s*[A-H][.．、)）]\s*\S")
        SECTION_TITLE = re.compile(r"^[一二三四五六七八九十]+[、.]|本题共|本大題共")
        # 先试：找 passage 正文 = 所有行去掉选项表部分（类似 parse_cloze 的逻辑）
        lines_text = [ln.text for ln in sec.body_lines]
        # 找到第一个选项表行（同时匹配题号 + 后跟 A/B/C/D）
        opts_start = -1
        for i, t in enumerate(lines_text):
            if QNUM_LINE.match(t):
                opts_start = i
                break
        passage_lines = lines_text[:opts_start] if opts_start >= 0 else lines_text
        # 再过滤掉板块声明行
        clean = [t for t in passage_lines if not SECTION_TITLE.match(t) and len(t) > 2]
        return "\n".join(clean).strip()

    modules = []
    for si, sec in enumerate(sections):
        sec_qs = sec_groups.get(si, [])
        if not sec_qs:
            continue
        # 提取 passage
        sec_passage = _extract_passage(sec)
        # 给没 passage 的 Question 补上
        for q in sec_qs:
            if not q.passage and sec_passage:
                q.passage = sec_passage
        q_indices = [q.q_index for q in sec_qs]
        modules.append({
            "module_id": sec.module_id,
            "module_name": sec.module_name,
            "module_type": _type_from_module_id(sec.module_id),
            "q_index_start": min(q_indices),
            "q_index_end": max(q_indices),
            "q_no_label": f"{sec.q_no_list[0]}-{sec.q_no_list[-1]}" if sec.q_no_list else "",
            "question_count": len(sec_qs),
            "layout": "single_column",
            "passage": sec_passage or None,
            "audio": None,
            "options_pool": None,
            "word_bank": None,
            "questions": [_q_to_dict(q) for q in sec_qs],
        })
    return modules


def _type_from_module_id(mid: str) -> str:
    mapping = {
        "listening_a": "听说应用A", "listening_b": "听说应用B",
        "listening_c": "听说应用C", "listening_d": "听说应用D", "listening_e": "听说应用E",
        "grammar_choice": "语法选择", "cloze": "完形填空",
        "reading_a": "阅读理解A", "reading_b": "阅读理解B", "reading_c": "阅读理解C",
        "short_text_fill": "短文填空",
        "reading_answer": "回答问题", "writing": "书面表达",
        "single_choice": "单项选择", "word_form": "单词适当形式",
        "sentence_complete": "完成句子", "reading_tf": "阅读判断",
    }
    return mapping.get(mid, "其他")


# 听力题串扰进题干的引导句，如「听第五段对话，回答第 10 小题。」
_LISTEN_PROMPT_RE = re.compile(
    r"听[第一二三四五六七八九十百\d]+[段个][^。？?\n]*[，,][^。？?\n]*回答第\s*\d+(?:\s*至\s*\d+)?\s*小题\s*[。.！!]?|"
    r"听[一句对话短文段][^。？?\n]*[，,]\s*(?:选择|选出|听)[^。？?\n]*[。.！!]?"
)


def _strip_listening_prompt(stem: str) -> str:
    """剥掉题干尾部混入的、属于下一段听力的引导句。"""
    if not stem:
        return stem
    prev = None
    while prev != stem:
        prev = stem
        stem = _LISTEN_PROMPT_RE.sub("", stem).strip(" 。.！!？?\n")
    return stem


# 阅读/判断引导句，如「阅读下面的短文，并根据短文内容判断句子正(T/F)。」
_READ_PROMPT_RE = re.compile(
    r"阅读下面的(?:短文|短文材料|材料|文章)[^。？?\n]*[。？?]?|"
    r"根据短文内容判断句子(?:正[（(]?[Tt]/?[Ff]?[)）]?|正误)[^。？?\n]*[。？?]?|"
    r"根据(?:表格|材料|短文|短文内容)[^。？?\n]*(?:选择正确答案|判断正误|判断句子[^。？?\n]*)[。？?]?|"
    r"阅读下列短文[^。？?\n]*[。？?]?|"
    r"阅读\s+[^。？?\n]*?(?:安排表|活动表|日程表|计划表|时间表|短文|材料|文章)\s*"
)
# 行首题号前缀，如「41．」「42.」「3、」
_LEAD_NO_RE = re.compile(r"^\s*\d{1,3}\s*[．.、:：]\s*")
# 纯空格占位括号（选择题题干尾部的 (   )）
_BLANK_PAREN_RE = re.compile(r"[（(]\s*[）)]\s*")

# 题型引导句关键词：只用于识别混入语篇的中文引导行，不碰写作/翻译题的中文题干本体
_PROMPT_KEYWORDS = (
    "阅读", "通读", "听到", "听两", "涂黑", "对话", "短文", "选项", "配对",
    "填空", "信息卡", "左栏", "右栏", "方框", "广告卡", "材料", "根据",
    "选出", "最佳", "小题", "通知", "广告", "信息", "答题", "答案", "表格",
)
_CJK_RE = re.compile(r"[\u4e00-\u9fa5]")
# 题干行首混入的中文引导碎片，剥到其后第一个英文字母处（纯中文题干不会匹配）
_LEAD_PROMPT_FRAG_RE = re.compile(r"^.*?(?=[A-Za-z])")


def _is_prompt_line(line: str) -> bool:
    if len(_CJK_RE.findall(line)) < 2:
        return False
    return any(k in line for k in _PROMPT_KEYWORDS)


def _is_wordbank_line(line: str) -> bool:
    """选词填空开头的备选词框行：多个短词用宽空格隔开、无句读标点、无中文。"""
    if _CJK_RE.search(line):
        return False
    if re.search(r"[.!?。！？,，;:；：]", line):
        return False
    body = re.sub(r"␞\s*\d+\s*␞|_{2,}", " ", line)
    body = re.sub(r"\(\s*[^)]{0,20}\)", " ", body)
    tokens = [t for t in re.split(r"\s{2,}", body.strip()) if t]
    if len(tokens) < 3:
        return False
    return all(re.fullmatch(r"[A-Za-z][A-Za-z'\-]{0,11}", t) for t in tokens)


def _strip_stem_noise(text: str) -> str:
    """剥掉题干/语篇里残留的题号前缀、阅读引导句和空占位括号。"""
    if not text:
        return text
    out_lines = []
    for line in text.splitlines():
        line = _READ_PROMPT_RE.sub("", line).strip()
        line = _LEAD_NO_RE.sub("", line).strip()
        line = line.lstrip("，,、 　").strip()
        line = _BLANK_PAREN_RE.sub("", line).strip(" 。.！!？?\n")
        if line:
            out_lines.append(line)
    return "\n".join(out_lines).strip()


def _clean_stem(stem: str) -> str:
    out = []
    for line in _strip_listening_prompt(stem).splitlines():
        m = _LEAD_PROMPT_FRAG_RE.match(line)
        if m and any(k in m.group(0) for k in _PROMPT_KEYWORDS):
            line = line[m.end():].lstrip()
        line = _strip_stem_noise(line)
        if line:
            out.append(line)
    return "\n".join(out).strip()


def _clean_passage(passage: str) -> str:
    out = []
    for line in _strip_listening_prompt(passage or "").splitlines():
        if _is_prompt_line(line) or _is_wordbank_line(line):
            continue
        line = _strip_stem_noise(line)
        if line:
            out.append(line)
    return "\n".join(out).strip()


def _q_to_dict(q: Question) -> dict:
    return {
        "q_index": q.q_index,
        "q_no": q.q_no,
        "stem": _clean_stem(q.stem),
        "passage": _clean_passage(q.passage or ""),
        "response": q.response,
        "sub_items": q.sub_items,
        "source_page": q.source_page,
        "source_line": q.source_line,
        "status": q.status,
        "failed_reason": q.failed_reason,
    }


# ---------------------------------------------------------------- 入口

def _align_continuous_blanks(questions, answer_key):
    """连续题号填空模块的空位对齐兜底。

    语篇内嵌空号有时被抽取成错乱顺序（如短文填空第一空被认成 69），
    答案按错误题号就会错位。若模块内题号集合本身是一段连续整数、且答案表
    覆盖整段，就按空位出现顺序重新对齐到连续题号 lo+i。
    题号本来就正确的模块，这一步是幂等的，结果不变。
    """
    by_mod: dict[str, list[Question]] = {}
    for q in questions:
        by_mod.setdefault(q.module_id, []).append(q)
    for mid, qs in by_mod.items():
        if len(qs) < 2:
            continue
        nos = [q.q_no for q in qs]
        if any(n <= 0 for n in nos):
            continue
        s = set(nos)
        lo, hi = min(s), max(s)
        if s != set(range(lo, hi + 1)) or len(s) != len(qs):
            continue
        if not all(str(n) in answer_key for n in range(lo, hi + 1)):
            continue
        for i, q in enumerate(qs):
            q.q_no = lo + i


def run_v2_parse(pdf_path: str | Path, title: str = "") -> dict:
    """完整 v2 解析入口，返回严格结构的 dict + parse_report。"""
    pdf_path = Path(pdf_path)
    if not title:
        title = pdf_path.stem

    # 1) 清洗 + 划答案区
    body_lines, answer_lines, clean_report = run_clean(pdf_path)

    # 2) 切 section
    sections, split_report = run_split(body_lines)

    # 3) 7 种解析器分发生成 Question
    questions = dispatch_parsers(sections)

    # 4) 答案区 → answer_key_raw
    answer_key_raw, dirty_report = parse_answer_zone(answer_lines)

    # 4.5) 连续题号模块空位对齐兜底（修正语篇空号抽取错乱导致的答案错位）
    _align_continuous_blanks(questions, answer_key_raw)

    # 5) 把答案 merge 进 question.response.answer，详解 merge 进 response.analysis
    explanations = dirty_report.get("explanations", {})
    essays = dirty_report.get("essays", {})
    for q in questions:
        a = answer_key_raw.get(str(q.q_no))
        if a and "待复核" not in str(a):
            q.response["answer"] = a
            q.response["answer_source"] = "paper"
        expl = explanations.get(str(q.q_no))
        if expl:
            q.response["analysis"] = expl
            q.response["analysis_source"] = "paper"

    # 写作范文（答案区抽取），按写作题顺序挂到题目 response.reference_essay
    if essays:
        writing_qs = [q for q in questions if q.module_id == "writing"]
        essay_items = list(essays.values())
        for i, q in enumerate(writing_qs):
            if i < len(essay_items):
                q.response["reference_essay"] = essay_items[i]

    # 6) 组装 modules
    modules = _build_modules(sections, questions)

    # 7) parse_report
    report = _build_report(clean_report, split_report, questions, answer_key_raw, dirty_report)

    # 8) region / stage / grade 猜测
    region, stage = _guess_region_stage(title, "\n".join(ln.text for ln in body_lines[:50]))
    max_q_no = max((q.q_no for q in questions), default=0)

    exam = {
        "exam_id": "",    # 调用方填
        "title": title,
        "filename": pdf_path.name,
        "region": region,
        "stage": stage,
        "grade": _guess_grade(title) or 6 if stage == "primary" else 9,
        "total_questions": len(questions),
        "max_q_no": max_q_no,
        "duration": 90,
        "modules": modules,
        "essays": essays,
        "answer_key_raw": answer_key_raw,
        "parse_report": report,
    }
    return exam


def _build_report(clean: CleanReport, split: SplitReport,
                  questions: list[Question], answer_key: dict,
                  dirty: dict) -> dict:
    failed = [q for q in questions if q.status != "ok"]
    has_answer = [q for q in questions if q.response.get("answer")]
    no_answer = [q.q_index for q in questions if not q.response.get("answer")]

    return {
        "modules_found": len(split.sections),
        "questions_found": len(questions),
        "questions_with_answer": len(has_answer),
        "questions_without_answer": no_answer,
        "answer_key_count": len(answer_key),
        "answer_zone_marker": clean.answer_marker,
        "answer_zone_page": clean.answer_marker_page,
        "clean_lines_total": clean.total_lines,
        "clean_lines_kept": clean.kept_lines,
        "split_q_index_ok": split.q_index_ok,
        "split_q_index_gaps": split.q_index_gaps,
        "split_q_index_overlaps": split.q_index_overlaps,
        "split_warnings": split.warnings,
        "dirty_answer_conflicts": dirty.get("dirty", []),
        "failed": [{"q_index": q.q_index, "q_no": q.q_no, "reason": q.failed_reason} for q in failed],
        "warnings": split.warnings,
    }


# ---------------------------------------------------------------- 旧 schema adapter（前端兼容）

MODULE_TYPE_TO_OLD = {
    "listening_a": "listening", "listening_b": "listening", "listening_c": "listening",
    "listening_d": "listening", "listening_e": "seven_choose_five",
    "grammar_choice": "choice", "cloze": "cloze",
    "reading_a": "reading", "reading_b": "reading", "reading_c": "reading",
    "short_text_fill": "fill", "reading_answer": "reading", "writing": "writing",
    "single_choice": "choice", "word_form": "fill", "sentence_complete": "fill",
    "reading_tf": "tf",
}


def _resp_type_to_old(rtype: str) -> str:
    """v2 response.type → 旧 type。"""
    m = {
        "choice_text": "choice", "choice_image": "choice",
        "order": "seven_choose_five", "tf": "tf",
        "dictation": "fill", "spoken": "listening",
    }
    return m.get(rtype, "other")


def _info_card_stem(passage: str, q_no) -> str:
    """听填信息（信息卡）：题号嵌在各行里，题干只取本题所在那一行，
    不要把整张信息卡（别的空）都并进题干。找不到行时返回空串。"""
    if not passage or q_no is None:
        return ""
    n = str(q_no)
    for ln in passage.splitlines():
        if re.search(rf"(?<=\s){n}(?=\s)", ln) or re.search(rf"\b{n}\b", ln):
            ln = ln.replace("\uf0b7", " ").replace("·", " ")
            ln = re.sub(rf"(?<=\s){n}(?=\s|,|，|\.)", "____", ln)
            ln = re.sub(rf"\b{n}\b", "____", ln)
            ln = re.sub(r"\s+", " ", ln).strip(" ，,.:：")
            return ln
    return ""


def to_legacy_schema(v2_exam: dict) -> dict:
    """把 run_v2_parse 输出转换成旧 structure_exam 的 schema（前端零改动）。

    注意：旧 schema 的 `type` 表示题目归属模块（听力/阅读/完形/写作…），
    必须由 v2 的模块标识 module_id 映射；response.type 只描述作答控件，
    不能反过来覆盖模块类型，否则听力/阅读/完形/写作标签会全丢。
    """
    questions: list[dict] = []
    for mod in v2_exam["modules"]:
        old_type = MODULE_TYPE_TO_OLD.get(mod["module_id"], "other")
        section_title = mod["module_name"]  # v2 module_name 已经是"单项选择"/"完形填空"

        for q in mod["questions"]:
            resp = q.get("response", {}) or {}
            opts = resp.get("options", []) or []
            # 旧 schema 选项 = ["A.text", "B.text"]
            old_opts = [f"{o['key']}.{o['text']}" for o in opts]

            passage_raw = _clean_passage(q.get("passage") or mod.get("passage") or "")
            stem_raw = _clean_stem(q.get("stem") or "")
            # 听填信息：题干只取本题所在信息卡行，避免整卡别的空串进来
            if mod["module_id"] == "listening_d":
                ds = _info_card_stem(passage_raw, q.get("q_no"))
                if ds:
                    stem_raw = ds

            old_q = {
                "questionId": str(q["q_index"]),           # 用全局唯一 q_index（卷面题号允许重复）
                "type": old_type,                          # ★ 模块归属类型，不被 response.type 覆盖
                "module_id": mod["module_id"],             # ★ v2 原始模块标识，前后端统一
                "passage": passage_raw,
                "stem": stem_raw,
                "options": old_opts,
                "answer": resp.get("answer") or "",
                "answerSource": resp.get("answer_source") or (
                    "paper" if resp.get("answer") else "ai"),
                "analysis": resp.get("analysis") or "",
                "analysisSource": resp.get("analysis_source") or "",
                "evidence": "",
                "confidence": "high",
                "knowledgePoints": [],
                "errorCause": "",
                "errorAdvice": "",
                "variant": "",
                "gist": "",
                "longSentence": "",
                "vocab": "",
                "referenceEssay": resp.get("reference_essay") or "",
                "referenceTranslation": "",
                "transcript": "",
                "studentAnswer": "",
                "isCorrect": None,
                "section_title": section_title,         # ★ 试卷实际大题名
                "response": {"type": resp.get("type", "")},  # 保留原始作答控件类型
                "_q_index": q["q_index"],               # 内部连续索引
                "_q_no": q["q_no"],                     # 卷面题号（重复合法）
                "_module_id": mod["module_id"],
                "_module_name": mod["module_name"],
            }
            questions.append(old_q)

    # 全局按 q_index 排序（v2 已经是连续的，保险）
    questions.sort(key=lambda q: q.get("_q_index", 0))

    return {
        "examName": v2_exam["title"],
        "questionCount": len(questions),
        "hasAnswerKey": bool(v2_exam.get("answer_key_raw")),
        "questions": questions,
        "rawText": "",
        "parseReport": v2_exam["parse_report"],        # ★ 带给后端/前端用
        "region": v2_exam.get("region"),
        "stage": v2_exam.get("stage"),
    }


# ---------------------------------------------------------------- 测试入口

if __name__ == "__main__":
    import sys, json, os
    EE = "C:/Users/zzq/Documents/Trae-CN/temp_20261213_02/data"
    fixtures = os.path.join(EE, "fixtures")

    def test(pdf_name, label):
        pdf = os.path.join(fixtures, pdf_name)
        print(f"\n{'='*60}")
        print(f"📄 {label}")
        print(f"{'='*60}")
        exam = run_v2_parse(pdf, title=label)
        r = exam["parse_report"]
        print(f"总题数: {exam['total_questions']}  max_q_no: {exam['max_q_no']}")
        print(f"module 数: {r['modules_found']}")
        print(f"q_index 覆盖: {'✅' if r['split_q_index_ok'] else '❌'}")
        print(f"  gaps: {r['split_q_index_gaps']}")
        print(f"  overlaps: {r['split_q_index_overlaps']}")
        print(f"有答案: {r['questions_with_answer']}/无: {len(r['questions_without_answer'])}")
        print(f"答案区 marker: '{r['answer_zone_marker']}' @ P{r['answer_zone_page']}")
        print(f"清洗保留: {r['clean_lines_kept']}/{r['clean_lines_total']}")
        print(f"脏答案冲突: {len(r['dirty_answer_conflicts'])}")
        print(f"警告: {r['split_warnings']}")
        print(f"\nModules:")
        for m in exam["modules"]:
            print(f"  [{m['module_id']:16s}] {m['module_name']:20s} "
                  f"q_idx {m['q_index_start']:>3}-{m['q_index_end']:<3} "
                  f"q_no {m['q_no_label']:>8} "
                  f"{m['question_count']:>2} 题")

    test("2026广东中考英语合一卷.pdf", "广东省卷 2026 中考")
    test("广州朝天小学六年级英语卷.pdf", "广州朝天小学六年级")
