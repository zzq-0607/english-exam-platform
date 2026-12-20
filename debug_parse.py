"""调试脚本：把高考卷/样例卷的解析结果按章节 dump 出来，便于定位串题、丢题。"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from parsers import (  # noqa: E402
    clean_text, extract_text, parse_answer_document, structure_exam, _split_sections, _classify,
)

BASE = Path(__file__).parent
UPLOADS = BASE / "uploads"


def latest(pattern: str) -> Path:
    hits = sorted(UPLOADS.glob(pattern), key=lambda p: p.stat().st_mtime)
    return hits[-1]


def dump(exam_pdf: Path, ans_pdf: Path | None, tag: str):
    text = clean_text(extract_text(exam_pdf))
    answer_doc = {"answers": {}, "transcripts": [], "essays": {}}
    if ans_pdf:
        answer_doc = parse_answer_document(clean_text(extract_text(ans_pdf)))
    known = {int(k) for k in answer_doc["answers"] if k.isdigit()}
    exam = structure_exam(text, exam_pdf.name, known_numbers=known)

    print(f"===== {tag} =====")
    print("题数:", exam["questionCount"], " 已知答案:", len(answer_doc["answers"]))
    lines = _strip_dbg(text)
    for sec in _split_sections(lines):
        typ = _classify(sec["part"], sec["sub"], sec["lines"])
        print(f"  -- 章节 [{typ}] part={sec['part'][:40]!r} sub={sec['sub'][:40]!r} lines={len(sec['lines'])}")

    for q in exam["questions"]:
        if q["type"] in {"cloze", "seven_choose_five", "fill"}:
            print(f"  [{q['questionId']}|{q['type']}] ans={q['answer']!r} opts={len(q['options'])}")
            print(f"      stem={q['stem'][:180]!r}")
    return exam


def _strip_dbg(text):
    from parsers import _strip_page_numbers
    return _strip_page_numbers(text.splitlines())


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "gaokao"
    if which == "gaokao":
        dump(latest("*2026高考全国Ⅰ卷英语试题.pdf"), latest("*参考答案及听力原文.pdf"), "高考卷")
    else:
        sample = BASE / "sample_exam.txt"
        exam = structure_exam(clean_text(sample.read_text(encoding="utf-8")), "样例卷")
        print("===== 样例卷 =====", exam["questionCount"])
        for q in exam["questions"]:
            print(f"  [{q['questionId']}|{q['type']}] ans={q['answer']!r} opts={q['options']}")
            print(f"      stem={q['stem'][:200]!r}")
            print(f"      passage={q['passage'][:120]!r}")
