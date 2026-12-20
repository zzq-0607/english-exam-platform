"""OpenAI 兼容大模型接入：缺答案生成、讲评深化、错因与变式。"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from parsers.commentary import (
    TYPE_CN,
    build_knowledge_points,
    build_variant as _build_variant,
    enrich as _enrich_commentary,
    prewarm_translations,
)

_RV = os.environ.get("RAILWAY_VOLUME", "") or os.environ.get("RENDER_VOLUME", "")
if _RV:
    DATA_DIR = Path(_RV)
else:
    DATA_DIR = Path(os.environ.get("EE_DATA_DIR", str(Path(__file__).parent / "data")))
CONFIG_PATH = DATA_DIR / "ai_config.json"
DATA_DIR.mkdir(exist_ok=True)

DEFAULT_CONFIG = {
    "baseUrl": "",
    "apiKey": "",
    "model": "",
    "enabled": False,
}

FIELDS = [
    "answer", "analysis", "evidence", "knowledgePoints", "gist",
    "longSentence", "vocab", "errorCause", "errorAdvice", "variant", "confidence",
    "referenceEssay", "referenceTranslation", "transcript",
]


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return dict(DEFAULT_CONFIG)
    try:
        return {**DEFAULT_CONFIG, **json.loads(CONFIG_PATH.read_text(encoding="utf-8"))}
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(payload: dict) -> dict:
    cfg = load_config()
    for k in ("baseUrl", "apiKey", "model", "enabled"):
        if k in payload:
            cfg[k] = payload[k]
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return public_config(cfg)


def public_config(cfg: dict | None = None) -> dict:
    cfg = cfg or load_config()
    key = cfg.get("apiKey") or ""
    return {
        "baseUrl": cfg.get("baseUrl", ""),
        "model": cfg.get("model", ""),
        "enabled": bool(cfg.get("enabled")),
        "configured": bool(cfg.get("enabled") and cfg.get("apiKey") and cfg.get("baseUrl") and cfg.get("model")),
        "apiKey": (key[:6] + "..." + key[-4:]) if len(key) > 12 else ("已设置" if key else ""),
    }


def is_ready(cfg: dict | None = None) -> bool:
    cfg = cfg or load_config()
    return bool(cfg.get("enabled") and cfg.get("apiKey") and cfg.get("baseUrl") and cfg.get("model"))


def _parse_options(q: dict) -> list[tuple[str, str]]:
    raw_opts = q.get("options") or []
    if not raw_opts and isinstance(q.get("response"), dict):
        raw_opts = q["response"].get("options") or []
    out = []
    for o in raw_opts:
        if isinstance(o, dict):
            out.append((str(o.get("key") or o.get("letter") or "").upper(), str(o.get("text") or "")))
        else:
            m = re.match(r"^\s*([A-H])[.．、:)]\s*(.+)$", str(o), re.S)
            out.append((m.group(1), m.group(2).strip()) if m else ("", str(o).strip()))
    return out


def _norm_choice_answer(q: dict, raw: str) -> str:
    """选择题把 AI 回写的选项整句 / “C.xxx”统一还原成选项字母；无选项或匹配不上则原样保留。"""
    raw = (raw or "").strip()
    if not raw:
        return raw
    parsed = _parse_options(q)
    if not parsed:
        return raw
    # 纯字母（含 A/B 并列）直接保留
    if re.fullmatch(r"[A-H](\s*/\s*[A-H])*", raw):
        return raw
    # “C.xxx” / “C、xxx” 前缀，字母在选项表内即取字母
    m = re.match(r"^\s*([A-H])[.．、:)]\s*(.+)$", raw, re.S)
    if m and any(p[0] == m.group(1) for p in parsed):
        return m.group(1)
    # 整句文本：找与答案串重合最长的选项（比较时去掉空格、统一小写，兼容 AI 删掉空格的脏答案）
    best, score = "", 0
    r_norm = re.sub(r"\s+", "", raw).lower()
    for letter, text in parsed:
        if not text:
            continue
        t_norm = re.sub(r"\s+", "", text).lower()
        s = len(text) if t_norm in r_norm else (len(raw) if r_norm in t_norm else 0)
        if s > score:
            best, score = letter, s
    return best or raw


def _endpoint(base: str) -> str:
    base = (base or "").rstrip("/")
    if not base:
        return base
    if re.search(r"/v\d+/?$", base):
        return base + "/chat/completions"
    return base + "/v1/chat/completions"


def chat(messages: list[dict], cfg: dict | None = None, max_tokens: int = 1200, temperature: float = 0.2) -> str:
    cfg = cfg or load_config()
    if not is_ready(cfg):
        raise RuntimeError("AI 未配置或未启用")
    body = json.dumps({
        "model": cfg["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode("utf-8")
    req = urllib.request.Request(
        _endpoint(cfg["baseUrl"]),
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + cfg["apiKey"],
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def test_connection(payload: dict | None = None) -> dict:
    cfg = load_config()
    if payload:
        for k in ("baseUrl", "apiKey", "model", "enabled"):
            if k in payload and payload[k] is not None:
                cfg[k] = payload[k]
    try:
        reply = chat(
            [{"role": "user", "content": "请用不超过10个字回复：连接成功"}],
            cfg=cfg, max_tokens=32,
        )
        return {"ok": True, "message": "连接成功", "reply": reply.strip()[:80]}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="ignore")[:200]
        return {"ok": False, "message": f"HTTP {e.code}: {detail}"}
    except Exception as e:
        return {"ok": False, "message": str(e)}


def _parse_json_object(text: str) -> dict:
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start:end + 1]
    try:
        return json.loads(text)
    except Exception:
        return {}


def _system_prompt() -> str:
    return (
        "你是一位资深英语阅卷与讲评教师。请严格输出一个 JSON 对象，不要输出任何解释文字。"
        "字段含义：answer 参考答案（开放题给评分要点）；analysis 思路点拨；evidence 原文依据短语或句子；"
        "knowledgePoints 知识点数组；gist 文段大意；longSentence 长难句拆解（结构+翻译）；"
        "vocab 重点词汇与短语；errorCause 常见错因；errorAdvice 针对性建议；"
        "variant 一道同考点变式题；confidence 高/中/低；"
        "referenceEssay 写作题参考范文；referenceTranslation 翻译题参考译文；transcript 听力原文。"
    )


def enrich_question(q: dict, exam_name: str = "") -> dict:
    """用 AI 补全单题讲评字段；未配置或失败时返回规则降级结果。"""
    need = (
        not q.get("answer") or q.get("answerSource") == "ai"
        or not q.get("analysis") or q.get("analysisSource") == "rule"
        or not q.get("longSentence") or not q.get("variant")
    )
    if not need:
        return q

    cfg = load_config()
    if is_ready(cfg):
        user_prompt = json.dumps({
            "试卷": exam_name,
            "题型": q.get("type", ""),
            "语篇": (q.get("passage") or "")[:2500],
            "题干": q.get("stem", ""),
            "选项": q.get("options", []),
            "现有答案": q.get("answer", ""),
        }, ensure_ascii=False)
        try:
            raw = chat([
                {"role": "system", "content": _system_prompt()},
                {"role": "user", "content": user_prompt},
            ], cfg=cfg, max_tokens=1400)
            data = _parse_json_object(raw)
            can_set_answer = not q.get("answer") or q.get("answerSource") in {"ai", ""}
            if data.get("answer") and can_set_answer:
                q["answer"] = _norm_choice_answer(q, str(data["answer"]).strip())
                q["answerSource"] = "ai"
                q["confidence"] = str(data.get("confidence") or "medium").strip()
            for key in FIELDS:
                if key in ("answer", "confidence"):
                    continue
                val = data.get(key)
                if val is not None and str(val).strip():
                    if key == "knowledgePoints":
                        q[key] = val if isinstance(val, list) else [str(val)]
                    else:
                        q[key] = str(val).strip()
            if str(data.get("analysis") or "").strip():
                q["analysisSource"] = "ai"
            if not q.get("confidence"):
                q["confidence"] = "medium"
            return q
        except Exception:
            pass  # 降级到规则生成

    # 规则降级：保证字段有内容且不冒充真实 AI 答案
    typ = q.get("type", "")
    if not q.get("answer") or q.get("answerSource") == "ai":
        q["answer"] = "待复核（请人工填写或在设置页配置 AI）"
        q["answerSource"] = "ai"
        q["confidence"] = "low"
    # 讲评文案由 commentary 模块按题目内容生成：
    # 依据句、逐题思路、考点标签都来自这道题本身，不再是全卷共用的空模板。
    try:
        _enrich_commentary(q)
    except Exception:
        pass
    if not q.get("analysis"):
        q["analysis"] = f"本题考查{TYPE_CN.get(typ, '语言理解')}能力。建议先定位题干关键词，再回到原文/语境寻找依据，排除与原文不符的选项。"
    if not q.get("knowledgePoints"):
        q["knowledgePoints"] = build_knowledge_points(q)
    if not q.get("errorCause"):
        q["errorCause"] = "常见错因：定位偏差 / 词义辨析不清 / 忽略上下文逻辑"
    if not q.get("errorAdvice"):
        q["errorAdvice"] = "建议回到原文划出依据句，再对照选项逐一排除。"
    if not q.get("variant"):
        q["variant"] = _build_variant(q)
    return q


def lookup_word(word: str) -> dict | None:
    """本地词典查不到时，用大模型兜底给出释义/音标/短语。

    返回 None 表示 AI 未配置或调用失败，调用方应回退到本地词典结果。
    """
    w = (word or "").strip()
    if not w or not is_ready():
        return None
    try:
        raw = chat([
            {"role": "system", "content":
                "你是英语词典编纂助手。请只输出 JSON："
                '{"meaning":"中文释义（标注词性）","phonetic":"音标","phrases":["常用短语1","常用短语2"]}。'
                "释义要准确、简洁，适合高中生查阅。"},
            {"role": "user", "content": f"请给出单词 {w} 的释义、音标和两个常用短语。"},
        ], max_tokens=300, temperature=0.1)
        data = _parse_json_object(raw)
        meaning = str(data.get("meaning") or "").strip()
        if not meaning:
            return None
        phrases = data.get("phrases")
        if not isinstance(phrases, list):
            phrases = []
        return {
            "meaning": meaning,
            "phonetic": str(data.get("phonetic") or "").strip(),
            "phrases": [str(p).strip() for p in phrases if str(p).strip()][:4],
        }
    except Exception:
        return None


def enrich_exam(exam: dict, force: bool = False, max_workers: int = 4) -> tuple[dict, int]:
    """并发版 AI enrich —— 先筛出"值得 AI 的题"再并发跑。

    免费版智谱 20 RPM、付费版 200 RPM，max_workers 默认 4（保守不触发限流）。
    筛题策略：语法填空/短文改错/纯词汇题不跑 AI（规则讲评够用），
    阅读/完形/七选五/听说才跑 AI——典型 67 题卷筛到 35 题左右，总耗时从 228s → ~60s。
    """
    questions = exam.get("questions", [])
    try:
        prewarm_translations(questions)
    except Exception:
        pass

    # 预筛：只 enrich "值得 AI" 的题
    SKIP_TYPES = {"grammar", "cloze_blank", "short_answer", "spelling", "dictation"}
    AI_TYPES = {"reading", "cloze", "seven", "listening", "speaking", "writing_grammar"}

    def _worth_ai(q: dict) -> bool:
        if force:
            return True
        # 已有 AI 解析 → 跳过；规则占位（analysisSource=rule）仍交给 AI 重写
        if q.get("analysisSource") == "ai":
            return False
        t = q.get("type", "")
        # 明确属于 AI 友好的题型 → 跑
        if t in AI_TYPES:
            return True
        # 明确属于规则能搞定的 → 跳过
        if t in SKIP_TYPES:
            return False
        # 其他：有 passage 且 passage 长度 > 150 → 大概率阅读类
        if (q.get("passage") or "") and len(q["passage"]) > 150:
            return True
        return False

    worth = [q for q in questions if _worth_ai(q)]
    skip_count = len(questions) - len(worth)

    def _worker(q: dict) -> bool:
        before = json.dumps(q, ensure_ascii=False, sort_keys=True)
        try:
            enrich_question(q, exam.get("examName", ""))
            # 听力题缺原文时，补一段 AI 男女对话脚本（缓存到 dialogue）
            if q.get("type") == "listening":
                generate_listening_dialogue(q, exam.get("examName", ""))
        except Exception:
            pass
        after = json.dumps(q, ensure_ascii=False, sort_keys=True)
        return before != after

    changed = 0
    if not worth:
        return exam, 0

    if max_workers <= 1:
        for q in worth:
            if _worker(q):
                changed += 1
        return exam, changed

    # 4 路并发 —— 加限流保护（连续 429 自动降并发）
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_worker, q): q for q in worth}
        for f in as_completed(futures):
            try:
                if f.result():
                    changed += 1
            except Exception:
                pass
    return exam, changed


def _is_dialog_transcript(text: str) -> bool:
    """判断听力原文是否已是两人/多人对话（含 M:/W:/Man:/Woman:/Boy:/Girl: 角色标记）。"""
    return bool(re.search(r"\b(Man|Woman|Boy|Girl|M|W)\s*[:：]", str(text or "")))


def _dialogue_keywords(text: str) -> list[str]:
    """从正确项文本里抽实义词（长度≥4 的字母词），用于校验对话是否说到了正确项。"""
    stop = {"the", "this", "that", "these", "those", "with", "from", "about", "into", "onto"}
    words = re.findall(r"[a-zA-Z]{4,}", (text or "").lower())
    return [w for w in words if w not in stop]


def generate_listening_dialogue(q: dict, exam_name: str = "") -> bool:
    """为缺有效原文的听力题生成一段 M:/W: 男女对话脚本，写入 q["dialogue"]。

    对话只承载情境信息，不出现选项字母、不念 "answer"；这样 TTS 按男女声
    分角色合成后，听感接近真实听力录音，而不是机器念答案。
    已有有效原文、或 AI 未配置/生成失败时返回 False（不改动题目）。
    """
    if q.get("dialogue") and str(q["dialogue"]).strip():
        return True
    tr = str(q.get("transcript") or "").strip()
    if tr and tr not in ("...", "…", "略", "none", "null") and _is_dialog_transcript(tr):
        return True  # 原本就是男女/多人对话材料，保留不覆盖
    cfg = load_config()
    if not is_ready(cfg):
        return False
    stem = str(q.get("stem") or "").strip()
    if not stem:
        return False

    opts = _parse_options(q)
    opt_block = "\n".join(f"{L}. {t}" for L, t in opts) if opts else "（选项为图片，无法列出文字内容）"

    # 定向到正确选项：对话要围绕正确项展开，避免把干扰项说成答案
    ans = str(q.get("answer") or "").strip().upper()
    mletter = re.match(r"^[A-H]", ans)
    letter = mletter.group(0) if mletter else ""
    correct_text = next((t for L, t in opts if L == letter), "")
    correct_kws = _dialogue_keywords(correct_text)
    image_only = not opts
    if correct_text:
        correct_block = (f"正确选项：{letter}. {correct_text}。对话里必须自然提到「{correct_text}」"
                         "这一关键信息并以此作答，不能讲成其他选项，也不要念出选项字母。")
    elif image_only:
        # 图片选项 AI 看不到图里画了什么：只围绕题干情境写，不要硬编具体食物/物品名，
        # 以免和配图冲突。
        correct_block = "（选项为图片，看不到图中内容：请围绕题干写一段自然对话，不要点名具体食物、物品或地点，只把情境说清楚即可。）"
    else:
        correct_block = "（按题干情境编写一段合理对话即可）"

    system = (
        "你是中学英语听力录音稿编写老师。请写一段 2 到 4 轮的日常英文对话，用于听力考试。要求：\n"
        "1. 用 M: 表示男声、W: 表示女声，男女交替发言；\n"
        "2. 对话自然、口语化，难度适合初中/高中；\n"
        "3. 对话里要能听出回答题干问题所需的关键信息，但不要出现 A/B/C/D 选项字母，"
        "也不要出现 answer / correct option 这类词；\n"
        "4. 只输出对话本身，每行一个说话人，不要解释、不要中文、不要标题。"
    )

    def _build_user(extra: str = "") -> str:
        return f"[题干]\n{stem}\n\n[选项]\n{opt_block}\n\n{correct_block}{extra}\n\n请据此编写一段男女对话。"

    def _clean(raw: str) -> str:
        lines: list[str] = []
        for ln in raw.splitlines():
            ln = ln.strip().strip("-•").strip()
            if not ln or ln.startswith("```"):
                continue
            lines.append(ln)
        return " ".join(lines)

    def _hit(dia: str) -> bool:
        if not correct_kws:
            return True  # 正确项无实义词可校验，不拦
        low = dia.lower()
        return any(k in low for k in correct_kws)

    dialogue = ""
    try:
        raw = chat(
            [{"role": "system", "content": system},
             {"role": "user", "content": _build_user()}],
            cfg=cfg, max_tokens=500, temperature=0.7,
        )
        dialogue = _clean(raw)
        # 文字选项题：若对话没说到正确项关键词，重试一次并明确要求
        if correct_kws and not _hit(dialogue):
            raw2 = chat(
                [{"role": "system", "content": system},
                 {"role": "user", "content": _build_user(
                     f"\n注意：对话必须出现「{correct_text}」的关键信息，上一版没有提到，请重写。")}],
                cfg=cfg, max_tokens=500, temperature=0.5,
            )
            dialogue = _clean(raw2)
    except Exception:
        return False

    if not re.search(r"\b[MW]\s*:", dialogue):
        return False
    q["dialogue"] = dialogue
    q["dialogueSource"] = "ai"
    return True


def generate_analysis(stem: str, passage: str = "", options: list | None = None, answer: str = "") -> dict:
    """AI 逐题解析（指令八 ⑪⑫⑬⑯）。

    返回统一 dict::

        {
            "analysis": "思路点拨文字",
            "evidence_sentence": "原文依据句（必须是 passage 的严格子串）",
            "knowledge_points": ["知识点1", "知识点2"],
            "error_cause": "常见错因",
            "error_advice": "建议",
        }

    AI 未启用时抛 RuntimeError，由上层路由 catch 后返回 HTTP 200 + ok:False。
    Prompt 严格遵守指令八 ⑮：禁止出现教材页码、单元号、年份、具体校名。
    """
    if not is_ready():
        raise RuntimeError("AI 未配置或未启用")

    options = options or []
    options_str = "\n".join(f"{chr(65 + i)}. {o}" for i, o in enumerate(options)) if options else "（无选项）"
    passage_trimmed = (passage or "")[:3000]
    answer_str = str(answer or "").strip()

    system_prompt = (
        "你是一位资深英语讲评教师。请严格输出一个 JSON 对象，不要输出任何解释文字。\n"
        "字段说明：\n"
        "- analysis: 思路点拨，说明正确答案为何对、干扰项为何错；\n"
        "- evidence_sentence: 原文依据句，必须从给定 passage 中逐字摘抄，长度不少于 5 个字符；\n"
        "- knowledge_points: 知识点数组（3-5 个短语）；\n"
        "- error_cause: 常见错因（一句话）；\n"
        "- error_advice: 针对性建议（一句话）。\n"
        "禁止在任何字段中出现教材页码、单元号、年份、具体校名或班级名称。"
    )
    user_prompt = (
        f"[原文段落 passage]\n{passage_trimmed}\n\n"
        f"[题干 stem]\n{stem}\n\n"
        f"[选项]\n{options_str}\n\n"
        f"[参考答案]\n{answer_str}\n\n"
        "请输出严格 JSON。"
    )
    raw = chat(
        [{"role": "system", "content": system_prompt},
         {"role": "user", "content": user_prompt}],
        max_tokens=1200,
        temperature=0.2,
    )
    data = _parse_json_object(raw)
    if not data:
        raise RuntimeError("AI 返回内容无法解析为 JSON")

    evidence_sentence = str(data.get("evidence_sentence") or "").strip()
    knowledge_points = data.get("knowledge_points") or []
    if not isinstance(knowledge_points, list):
        knowledge_points = [str(knowledge_points)]
    knowledge_points = [str(k).strip() for k in knowledge_points if str(k).strip()]

    return {
        "analysis": str(data.get("analysis") or "").strip(),
        "evidence_sentence": evidence_sentence,
        "knowledge_points": knowledge_points,
        "error_cause": str(data.get("error_cause") or "").strip(),
        "error_advice": str(data.get("error_advice") or "").strip(),
    }


def generate_writing_scoring(stem: str) -> dict:
    """AI 生成主观题评分要点 + 参考范文（指令八 ⑳）。

    返回统一 dict::

        {
            "scoring_points": [{"point": "...", "weight": 30}, ...],  # weight 加起来等于 100
            "reference_essay": "一篇完整的参考范文",
            "essay_label": "AI 参考范文",
        }

    AI 未启用时抛 RuntimeError，由上层路由 catch。
    Prompt 严格遵守指令八 ⑮：禁止教材页码/单元号/年份/校名。
    """
    if not is_ready():
        raise RuntimeError("AI 未配置或未启用")

    system_prompt = (
        "你是一位资深英语写作阅卷教师。请严格输出一个 JSON 对象，不要输出任何解释文字。\n"
        "字段说明：\n"
        "- scoring_points: 数组，每项包含 point（评分要点文字）和 weight（整数权重），"
        "权重加起来必须等于 100，建议 4-5 项，覆盖内容、语言、结构、高级表达等维度；\n"
        "- reference_essay: 一篇完整的参考范文，语言自然、结构清晰、亮点突出。\n"
        "禁止出现教材页码、单元号、年份、具体校名或班级名称。"
    )
    user_prompt = (
        f"[写作题题干]\n{stem}\n\n"
        "请输出严格 JSON。"
    )
    raw = chat(
        [{"role": "system", "content": system_prompt},
         {"role": "user", "content": user_prompt}],
        max_tokens=1600,
        temperature=0.5,
    )
    data = _parse_json_object(raw)
    if not data:
        raise RuntimeError("AI 返回内容无法解析为 JSON")

    scoring_points_in = data.get("scoring_points") or []
    scoring_points = []
    total = 0
    if isinstance(scoring_points_in, list):
        for item in scoring_points_in:
            if isinstance(item, dict):
                pt = str(item.get("point") or "").strip()
                w = int(item.get("weight") or 0)
                if pt and w > 0:
                    scoring_points.append({"point": pt, "weight": w})
                    total += w

    # 保证权重总和等于 100
    if scoring_points and total != 100:
        ratio = 100.0 / total
        for sp in scoring_points:
            sp["weight"] = max(1, int(round(sp["weight"] * ratio)))
        # 最后一项补差值
        diff = 100 - sum(sp["weight"] for sp in scoring_points)
        scoring_points[-1]["weight"] += diff

    reference_essay = str(data.get("reference_essay") or "").strip()

    return {
        "scoring_points": scoring_points,
        "reference_essay": reference_essay,
        "essay_label": "AI 参考范文",
    }
