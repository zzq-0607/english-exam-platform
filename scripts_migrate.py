"""可重复执行的迁移脚本。

用法：
    python scripts_migrate.py --textbooks   # 给 textbooks.json 里每本书补 units 字段
    python scripts_migrate.py --exams       # 给 exams.json 里每道题补 audio/response/judge/module_id/explanation_source
    python scripts_migrate.py --all         # 跑上面两个
    python scripts_migrate.py               # 不带参数 = --all

约束：
    - 幂等：已存在的字段不覆盖，只补缺失的
    - 所有文件都写在 EE_DATA_DIR（未设则 ROOT/data）
    - 人教版七年级上册硬编码前 5 单元骨架，其他单元/其他教材先空着
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from datetime import datetime

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("EE_DATA_DIR", str(ROOT / "data")))

TEXTBOOKS_FILE = DATA / "textbooks.json"
EXAMS_FILE = DATA / "exams.json"

# ------------------------------------------------------------------
# 人教版七年级上册：前 5 单元骨架（真实单元名/词汇/语法点）
# ------------------------------------------------------------------
RENJIAO_7A_UNITS = [
    {
        "unit_no": 1, "title": "Making friends",
        "page_start": 1, "page_end": 12,
        "words": ["hello", "hi", "morning", "afternoon", "evening",
                  "name", "nice", "meet", "you", "what", "is", "my", "good", "bye"],
        "grammar": ["Be 动词（am/is/are）基本用法", "人称代词主格 I / you / he / she / it"],
    },
    {
        "unit_no": 2, "title": "This is my sister",
        "page_start": 13, "page_end": 24,
        "words": ["sister", "brother", "family", "father", "mother",
                  "grandfather", "grandmother", "those", "these", "who", "she", "he"],
        "grammar": ["指示代词 this / that / these / those", "人称代词与形容词性物主代词"],
    },
    {
        "unit_no": 3, "title": "Is this your pencil?",
        "page_start": 25, "page_end": 36,
        "words": ["pencil", "eraser", "desk", "book", "ruler", "schoolbag",
                  "dictionary", "backpack", "pencil box", "pen"],
        "grammar": ["一般疑问句 Is this / Are these ... 及简略答语 Yes/No", "名词所有格及 我的/你的 表达"],
    },
    {
        "unit_no": 4, "title": "Where's my schoolbag?",
        "page_start": 37, "page_end": 48,
        "words": ["where", "table", "bed", "sofa", "chair", "desk",
                  "bookcase", "under", "on", "in", "behind", "come", "here"],
        "grammar": ["特殊疑问句 Where is / are ...", "方位介词 in / on / under / behind"],
    },
    {
        "unit_no": 5, "title": "Do you have a soccer ball?",
        "page_start": 49, "page_end": 60,
        "words": ["have", "soccer", "ball", "tennis", "basketball", "volleyball",
                  "baseball", "sport", "let", "us", "go", "play", "well", "too"],
        "grammar": ["实义动词 have 的一般现在时", "Do you ...? / Does he ...? 一般疑问句及答语"],
    },
]


def migrate_textbooks() -> int:
    """给 textbooks.json 每本书补 units 字段；人教版七上额外填前 5 单元。"""
    if not TEXTBOOKS_FILE.exists():
        print(f"[textbooks] 不存在 {TEXTBOOKS_FILE}，跳过")
        return 0
    db = json.loads(TEXTBOOKS_FILE.read_text(encoding="utf-8"))
    books = db.setdefault("books", [])
    patched = 0
    renjiao7a_match = 0
    for b in books:
        if "units" not in b:
            b["units"] = []
            patched += 1
        edition = b.get("edition", "")
        grade = b.get("grade", "")
        volume = b.get("volume", "")
        # 人教版（含人教版吴欣 / 人教版苗兴伟 / 人教大同版 等）七年级上册 → 填骨架
        is_renjiao = edition.startswith("人教")
        is_7a = (grade == "七年级" and volume == "上册")
        if is_renjiao and is_7a and not b["units"]:
            b["units"] = [dict(u) for u in RENJIAO_7A_UNITS]
            renjiao7a_match += 1
    TEXTBOOKS_FILE.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[textbooks] 共 {len(books)} 本，补 units 字段 {patched} 本，人教版七年级上册骨架填入 {renjiao7a_match} 本")
    return patched


def _infer_module(qtype: str, stem_or_type: str) -> str:
    t = (qtype or "").lower()
    full = (qtype or "") + " " + (stem_or_type or "")
    if t.startswith("listen") or "听力" in full:
        return "listening"
    if "read" in t or "阅读" in full:
        return "reading"
    if "cloze" in t or "完型" in full:
        return "cloze"
    if "seven_choose_five" in t or "七选五" in full:
        return "reading"
    if "grammar" in t or "语法" in full or "填空" in full or "单句改错" in full:
        return "grammar"
    if "translate" in t or "翻译" in full:
        return "writing"
    if "write" in t or "写作" in full or "应用文" in full or "续写" in full:
        return "writing"
    return "other"


def migrate_exams() -> int:
    """给 exams.json 每道题补 audio / response / judge / module_id / explanation_source / manual_unit_source（幂等）。"""
    if not EXAMS_FILE.exists():
        print(f"[exams] 不存在 {EXAMS_FILE}，跳过")
        return 0
    exams = json.loads(EXAMS_FILE.read_text(encoding="utf-8"))
    q_patched = 0
    for eid, exam in exams.items():
        for q in exam.get("questions", []):
            before = set(q.keys())
            if "audio" not in q:
                q["audio"] = {"url": None, "duration": None, "plays_allowed": 3, "plays_used": 0, "segments": []}
            if "response" not in q:
                q["response"] = {"type": None, "options": [], "answer": None, "sub_items": []}
            if "judge" not in q:
                q["judge"] = {"mode": "exact", "rubric": []}
            if "module_id" not in q:
                q["module_id"] = _infer_module(q.get("type", ""), q.get("type", ""))
            if "explanation_source" not in q:
                q["explanation_source"] = "paper" if q.get("analysis") else "ai"
            if "manual_unit_source" not in q:
                q["manual_unit_source"] = False
            if set(q.keys()) != before:
                q_patched += 1
    EXAMS_FILE.write_text(json.dumps(exams, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[exams] {len(exams)} 份试卷，补字段题数 {q_patched}")
    return q_patched


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--textbooks", action="store_true", help="只跑 textbooks 迁移")
    ap.add_argument("--exams", action="store_true", help="只跑 exams 迁移")
    ap.add_argument("--all", action="store_true", help="全跑（默认）")
    args = ap.parse_args()

    DATA.mkdir(exist_ok=True)
    run_all = (not args.textbooks and not args.exams) or args.all

    print(f"DATA = {DATA}")
    if run_all or args.textbooks:
        migrate_textbooks()
    if run_all or args.exams:
        migrate_exams()
    print("完成 ✓")


if __name__ == "__main__":
    main()
