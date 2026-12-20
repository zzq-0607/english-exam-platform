"""英语试卷讲评系统 · FastAPI 服务。"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, HTTPException, Request, Response, UploadFile, File
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

import ai
from exporter import export_offline_html, export_pdf, export_pptx
from parsers import (
    clean_text, extract_text, parse_answer_document, parse_answer_text,
    structure_exam, split_answer_section,
)
from parsers import online_dict
from parsers import tts
from parsers.dictionary import lookup as dict_lookup
from parsers.transcript_align import align_transcripts

ROOT = Path(__file__).parent
# 路径优先级：RENDER_VOLUME（Render 持久化磁盘）> EE_DATA_DIR（手动指定）> 默认 data/
_RENDER_VOLUME = os.environ.get("RENDER_VOLUME", "")
if _RENDER_VOLUME:
    DATA = Path(_RENDER_VOLUME)
else:
    DATA = Path(os.environ.get("EE_DATA_DIR", str(ROOT / "data")))
UPLOADS = Path(os.environ.get("EE_UPLOADS_DIR", str(DATA / "uploads")))
STATIC = ROOT / "static"
DATA.mkdir(exist_ok=True)
UPLOADS.mkdir(exist_ok=True)
EXAMS_DB = DATA / "exams.db"
UPLOADS_FILE = DATA / "uploads.json"
VOCAB_FILE = DATA / "vocab.json"
SETTINGS_FILE = DATA / "settings.json"

app = FastAPI(title="英语试卷讲评系统", version="3.0")

# ---------- 数据库抽象层 ----------
import db as _db  # db.py：DATABASE_URL 存在 → PostgreSQL；否则 → SQLite


def _get_db():
    return _db.get_db()


def _migrate_json_to_sqlite():
    """启动时如果旧 exams.json 存在，迁移到数据库后把旧文件改名备份。"""
    old = DATA / "exams.json"
    if not old.exists():
        return
    try:
        content = json.loads(old.read_text(encoding="utf-8"))
        db = _get_db()
        for eid, exam in content.items():
            db.execute(
                "INSERT OR REPLACE INTO exams (exam_id, data, updated_at) VALUES (?, ?, ?)",
                (eid, json.dumps(exam, ensure_ascii=False), datetime.now().isoformat())
            )
        db.commit()
        old.rename(DATA / "exams.json.migrated")
        print(f"[migrate] exams.json -> 数据库 完成（{len(content)} 份试卷）")
    except Exception as e:
        print(f"[migrate] 失败: {e}")


_migrate_json_to_sqlite()


def exams() -> dict:
    """返回 {exam_id: exam_dict} 格式（兼容旧调用方）。"""
    db = _get_db()
    rows = db.query("SELECT exam_id, data FROM exams ORDER BY updated_at DESC")
    return {r["exam_id"]: json.loads(r["data"]) for r in rows}


def save_exams(data: dict):
    """整体覆盖保存（重建所有行）。"""
    db = _get_db()
    db.execute("DELETE FROM exams")
    for eid, exam in data.items():
        db.execute(
            "INSERT INTO exams (exam_id, data, updated_at) VALUES (?, ?, ?)",
            (eid, json.dumps(exam, ensure_ascii=False), datetime.now().isoformat())
        )
    db.commit()


def save_exam(exam_id: str, exam: dict):
    """保存单份试卷（更常用，避免整体重建）。"""
    db = _get_db()
    db.execute(
        "INSERT OR REPLACE INTO exams (exam_id, data, updated_at) VALUES (?, ?, ?)",
        (exam_id, json.dumps(exam, ensure_ascii=False), datetime.now().isoformat())
    )
    db.commit()


def uploads() -> dict:
    return load_json(UPLOADS_FILE, {})


def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _rel_path(path: Path) -> str:
    """存相对路径（相对项目根），部署到别的机器/沙箱后仍然可用。"""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _abs_path(stored: str) -> Path:
    """把上传记录里的路径还原成可读文件路径。

    兼容两种情况：
    1. 相对路径 —— 以项目根为基准（线上沙箱、迁移后的目录都能用）；
    2. 旧的绝对路径 —— 原样使用，但不存在时再退回按文件名到 uploads/ 里找。
    """
    if not stored:
        return Path("")
    p = Path(stored)
    if p.is_absolute():
        if p.exists():
            return p
        p = UPLOADS / p.name
        return p
    return ROOT / p


def get_exam(exam_id: str) -> dict:
    ex = exams().get(exam_id)
    if not ex:
        raise HTTPException(404, "试卷不存在")
    return ex


def safe_filename(name: str) -> str:
    """清洗文件名。

    必须保留扩展名：之前直接 [:120] 会把 ".pdf" 截掉，
    于是 extract_text 走不到 PDF 分支，把二进制当 UTF-8 文本读成乱码。
    """
    name = re.sub(r'[\\/:*?"<>|]+', "_", name or "file")
    stem, dot, ext = name.rpartition(".")
    if not dot:
        return name[:120]
    ext = ext[:16]
    keep = max(1, 120 - len(ext) - 1)
    return f"{stem[:keep]}.{ext}"


# ---------- 访问码 ----------
def settings() -> dict:
    return load_json(SETTINGS_FILE, {"access": {"enabled": False, "code": ""}})


def _access_secret() -> str:
    """本机安装密钥，用于给访问码通过票据签名（防止只在前端校验被绕过）。"""
    s = settings()
    sec = s.get("_secret")
    if not sec:
        sec = secrets.token_hex(24)
        s["_secret"] = sec
        save_json(SETTINGS_FILE, s)
    return sec


def _make_token() -> str:
    ts = str(int(time.time()))
    sig = hmac.new(_access_secret().encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"{ts}.{sig}"


def _token_ok(tok: str) -> bool:
    if not tok or "." not in tok:
        return False
    ts, sig = tok.split(".", 1)
    try:
        age = time.time() - int(ts)
    except ValueError:
        return False
    if age < 0 or age > 7 * 86400:
        return False
    expect = hmac.new(_access_secret().encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return hmac.compare_digest(sig, expect)


def require_access(request: Request):
    """服务端访问码校验。

    之前访问码只在前端拦一道，直接调 /api/exam/... 就能把整份卷子和答案拿走。
    """
    acc = settings().get("access", {})
    if not acc.get("enabled"):
        return
    tok = request.cookies.get("wb_access", "")
    if not _token_ok(tok):
        raise HTTPException(401, "需要访问码")


@app.get("/api/access")
def access_status():
    s = settings().get("access", {})
    return {"enabled": bool(s.get("enabled")), "hasCode": bool(s.get("code"))}


@app.post("/api/access")
async def access_set(request: Request):
    p = await request.json()
    s = settings()
    acc = s.setdefault("access", {"enabled": False, "code": ""})
    # 已开启访问码时，修改设置本身也必须先验证通过
    if acc.get("enabled"):
        require_access(request)
    if "enabled" in p:
        acc["enabled"] = bool(p["enabled"])
    if p.get("code"):
        acc["code"] = str(p["code"]).strip()
    save_json(SETTINGS_FILE, s)
    return {"ok": True}


@app.post("/api/access/verify")
async def access_verify(request: Request, response: Response):
    p = await request.json()
    acc = settings().get("access", {})
    ok = (not acc.get("enabled")) or (str(p.get("code", "")) == str(acc.get("code", "")))
    if ok and acc.get("enabled"):
        response.set_cookie("wb_access", _make_token(), max_age=7 * 86400,
                            httponly=True, samesite="lax")
    return {"ok": ok}


# ---------- 上传与解析 ----------
@app.post("/api/upload", dependencies=[Depends(require_access)])
async def upload(file: UploadFile = File(...)):
    exam_id = uuid.uuid4().hex
    filename = safe_filename(file.filename or "upload")
    path = UPLOADS / f"{exam_id}_{filename}"
    content = await file.read()
    path.write_bytes(content)
    up = uploads()
    up[exam_id] = {"examId": exam_id, "filename": filename, "path": _rel_path(path)}
    save_json(UPLOADS_FILE, up)
    return {"examId": exam_id, "filename": filename}


def _merge_answer_file(exam: dict, answer_exam_id: str) -> int:
    """把答案文件的答案、听力原文、参考范文合并进试卷。"""
    up = uploads().get(answer_exam_id)
    if not up:
        return 0
    text = clean_text(extract_text(_abs_path(up["path"])))
    doc = parse_answer_document(text)
    amap = doc.get("answers", {})
    merged = 0
    for q in exam.get("questions", []):
        key = str(q.get("questionId", ""))
        if key in amap:
            q["answer"] = amap[key].upper() if len(amap[key]) == 1 else amap[key]
            q["answerSource"] = "original"
            q["confidence"] = "high"
            q["analysis"] = ""
            merged += 1

    # 听力原文：按内容匹配分配给听力题。
    # 不能用「题数 ÷ 原文段数」均分——各段对应的题数并不相等（5段各1题、
    # 5段各3题、有的段4题都有），均分会让整卷原文集体错位。
    transcripts = doc.get("transcripts") or []
    listening = [q for q in exam.get("questions", []) if q.get("type") == "listening"]
    if transcripts and listening:
        for q, text in zip(listening, align_transcripts(listening, transcripts)):
            q["transcript"] = text

    # 参考范文：按写作题类型精确对应。
    # 答案卷里"应用文例文"对应应用文题、"读后续写例文"对应续写题，
    # 不能只按顺序 zip——卷面顺序偶尔和答案卷顺序不一致，会张冠李戴。
    essays = doc.get("essays") or {}
    writing = [q for q in exam.get("questions", []) if q.get("type") == "writing"]
    if essays and writing:
        def _essay_for(q: dict) -> str:
            kind = q.get("writingKind") or ""
            # 续写题优先取"读后续写"范文，否则退回"应用文"
            order = (("读后续写", "应用文") if kind == "continuation"
                     else ("应用文", "读后续写"))
            for k in order:
                if (essays.get(k) or "").strip():
                    return essays[k]
            # 答案卷没分标签时按顺序兜底
            return ""

        used = set()
        for i, q in enumerate(writing):
            text = _essay_for(q)
            if not text:
                # 兜底：按顺序取还没用过的范文
                for k, v in essays.items():
                    if k in used or not (v or "").strip():
                        continue
                    text = v
                    used.add(k)
                    break
            else:
                for k in essays:
                    if essays.get(k) == text:
                        used.add(k)
            if not text:
                continue
            q["referenceEssay"] = text
            # 写作题的"参考答案"就是原卷给的范文，不能再显示"待复核"
            if text.strip():
                q["answer"] = "见参考范文（评分以要点齐全、表达准确为准）"
                q["answerSource"] = "original"
                q["confidence"] = "high"

    return merged


# ---------- 后台解析任务 ----------
_parse_tasks: dict[str, dict] = {}
_parse_tasks_lock = threading.Lock()


def _run_parse_task(task_id: str, exam_id: str, name: str, answer_exam_id: str | None, tb_hint: dict | None, meta_hint: dict | None = None):
    try:
        def _upd(**kw):
            with _parse_tasks_lock:
                _parse_tasks[task_id].update(kw)

        # ===== 阶段 1：v2 严格解析（替代旧 structure_exam）=====
        _upd(status="extracting", progress=5, message="正在从 PDF 提取文本...")
        up = uploads().get(exam_id)
        if not up:
            _upd(status="error", message="上传记录不存在"); return

        pdf_path = _abs_path(up["path"])
        raw = extract_text(pdf_path)
        text = clean_text(raw)
        name = (name or Path(up["filename"]).stem).strip()

        _upd(status="structuring", progress=15, message="v2 解析：版面清洗 + 答案区隔离...")
        from parsers.v2_parse import run_v2_parse, to_legacy_schema
        v2_exam = run_v2_parse(pdf_path, title=name)
        exam = to_legacy_schema(v2_exam)

        exam["examId"] = exam_id
        exam["filename"] = up["filename"]
        exam["createdAt"] = datetime.now().isoformat(timespec="seconds")
        exam["rawText"] = text[:20000]
        # 文件名识别出的学段/地区补空（v2 未判到时用 hint，不覆盖已有值）
        if meta_hint:
            for key in ("stage", "region"):
                if meta_hint.get(key) and not exam.get(key):
                    exam[key] = meta_hint[key]
        exam["hasBuiltinAnswers"] = bool(v2_exam.get("answer_key_raw"))

        # 扫描件配图兜底：按题号裁剪页面局部图，挂到题目 images
        from parsers.page_images import render_question_images
        render_question_images(pdf_path, exam["questions"], exam_id, UPLOADS)

        # 补 module_id 和 response.type（前端讲评页依赖）
        for q in exam.get("questions", []):
            typ = q.get("type", "")
            # module_id 保留 v2 原始模块标识（to_legacy_schema 已写入），不要用旧 type 覆盖
            if not q.get("module_id"):
                q["module_id"] = q.get("_module_id") or "other"
            # response.type 作答控件：优先保留 v2 原始类型，缺省再按模块类型兜底
            resp = q.get("response") or {}
            if not resp.get("type"):
                if typ in ("listening", "reading", "choice", "seven_choose_five"):
                    resp["type"] = "choice_text"
                elif typ in ("cloze", "fill"):
                    resp["type"] = "blank"
                elif typ == "writing":
                    resp["type"] = "essay"
                else:
                    resp["type"] = "text"
            q["response"] = resp
            q.setdefault("audio", None)
            q.setdefault("passage", "")
            q.setdefault("vocab", "")
            if q["module_id"].startswith("listening") and not q.get("audio"):
                q["audio"] = {"url": None, "plays_allowed": 3}

        _upd(status="merging_answers", progress=50, message="合并答案...")
        merged_inline = 0
        # v2 已经从答案区抓了答案；transcript/范文再从试卷全文兜底抽一次
        # （听力材料常附在卷末，单独答案文件走 _merge_answer_file 再覆盖）
        material_doc = parse_answer_document(text)
        answer_doc = {
            "answers": v2_exam.get("answer_key_raw", {}),
            "transcripts": material_doc.get("transcripts", []),
            "essays": v2_exam.get("essays", {}) or material_doc.get("essays", {}),
        }
        exam_has_answer_zone = bool(v2_exam.get("answer_key_raw"))

        if exam_has_answer_zone and answer_doc["answers"]:
            for q in exam.get("questions", []):
                # v2 的 q_index (questionId) 和 answer_key_raw 的 q_no 可能不同，用 q._q_no 匹配
                # 但 to_legacy_schema 里 questionId=q_index，answer_key_raw 是 q_no 索引
                key_q_index = str(q.get("questionId", ""))
                key_q_no = str(q.get("_q_no", 0))
                ans = answer_doc["answers"].get(key_q_no) or answer_doc["answers"].get(key_q_index)
                if ans and not q.get("answer"):
                    q["answer"] = ans.upper() if len(ans) == 1 and ans.isalpha() else ans
                    q["answerSource"] = "original"
                    q["confidence"] = "high"
                    merged_inline += 1
            exam["mergedInlineAnswers"] = merged_inline
            _merge_essays_into_exam(exam, answer_doc.get("essays", {}))
        # 听力原文不依赖答案区是否存在：材料常附在卷末，或由单独答案/材料文件带入
        _merge_transcripts_into_exam(exam, answer_doc.get("transcripts", []))
        if answer_exam_id:
            exam["answerFileMerged"] = _merge_answer_file(exam, answer_exam_id)

        # ===== 阶段 1.5：AI 答案校验（查"填空题被抓成 A/B 选项"这类错位）=====
        _upd(status="ai_verify", progress=55, message="AI 校验答案（查错位）...")
        try:
            ai_fixed = _ai_verify_answers(exam)
            if ai_fixed:
                exam["aiVerifiedCount"] = ai_fixed
        except Exception:
            pass

        # 选择题答案归一化：AI/答案区偶尔把选项整句当答案，统一还原成选项字母；匹配不上则保留
        # 同时拆开被误存成字典字符串的作文答案/范文（如 {'参考答案': "..."}）
        for q in exam.get("questions", []):
            if q.get("options"):
                q["answer"] = ai._norm_choice_answer(q, q.get("answer") or "")
            for fld in ("answer", "referenceEssay"):
                v = q.get(fld)
                if isinstance(v, str) and v.strip().startswith("{"):
                    m = re.search(r"['\"][^'\"]+['\"]\s*:\s*[\"']([\s\S]*?)[\"']\s*}\s*$", v.strip())
                    if m:
                        q[fld] = m.group(1).replace("\\n", "\n").replace('\\"', '"').replace("\\'", "'")

        _upd(status="textbook", progress=60, message="自动匹配教材...")
        guess = _guess_textbook(text, name, tb_hint)
        if guess:
            exam["textbook"] = guess
            exam["textbookMatched"] = True

        # ===== 阶段 2：规则讲评（几秒钟）=====
        _upd(status="rule_enrich", progress=68, message="规则讲评（翻译/知识点/错因模板）...")
        # 规则版 enrich：用本地函数补全大意翻译、知识点列表、模板化错因（不走 AI）
        try:
            _rule_enrich(exam)
        except Exception:
            pass

        # ===== 阶段 3：存库（让前端立即可以讲评）=====
        _upd(status="saving", progress=75, message="保存，前端可以开始讲评...")
        all_exams = exams()
        all_exams[exam_id] = exam
        save_exams(all_exams)
        _guess_units(exam_id)

        # 到这里前端已经能看到题目、答案、教材匹配、单元判定、规则讲评（~10 秒）
        _upd(status="rule_done", progress=80, message="基础解析完成，前端已可讲评", exam=exam)

        # ===== 阶段 4：AI 深化（后台继续跑，不阻塞用户）=====
        try:
            cfg_load = __import__("ai", fromlist=["load_config"]).load_config()
            ai_ready = __import__("ai", fromlist=["is_ready"]).is_ready(cfg_load)
        except Exception:
            ai_ready = False

        if ai_ready:
            _upd(status="ai_enrich_bg", progress=85, message="AI 深化解析在后台跑（不阻塞讲评）...")
            exam2, _ = ai.enrich_exam(exam, max_workers=4)
            # AI enrich 后再存一次（带 analysis/evidence_sentence 等）
            all_exams = exams()
            all_exams[exam_id] = exam2
            save_exams(all_exams)
            _upd(status="done", progress=100, message="AI 深化也完成", exam=exam2,
                 finishedAt=datetime.now().isoformat(timespec="seconds"))
        else:
            _upd(status="done", progress=100, message="完成（AI 未启用，讲评页点重新生成可调 AI）",
                 finishedAt=datetime.now().isoformat(timespec="seconds"))
    except Exception as e:
        import traceback
        with _parse_tasks_lock:
            _parse_tasks[task_id].update(
                status="error", message=str(e),
                error=traceback.format_exc(),
            )


@app.get("/api/guess-meta", dependencies=[Depends(require_access)])
def guess_meta(request: Request):
    """按文件名自动猜学段/年级/地区/版本/册次，上传页回填表单用。"""
    filename = request.query_params.get("filename", "")
    return _guess_meta_from_name(filename)


@app.post("/api/parse", dependencies=[Depends(require_access)])
async def parse_exam(request: Request):
    """异步解析：立即返回 taskId，前端轮询 /api/parse-status/{taskId} 拿真实进度。"""
    p = await request.json()
    exam_id = p.get("examId")
    up = uploads().get(exam_id)
    if not up:
        raise HTTPException(404, "上传记录不存在")

    task_id = f"task_{uuid.uuid4().hex[:16]}"
    with _parse_tasks_lock:
        _parse_tasks[task_id] = {
            "status": "queued", "progress": 0, "message": "排队中...",
            "startedAt": datetime.now().isoformat(timespec="seconds"),
        }
    threading.Thread(
        target=_run_parse_task,
        args=(task_id, exam_id,
              (p.get("examName") or Path(up["filename"]).stem).strip(),
              p.get("answerExamId"),
              p.get("textbook"),
              p.get("meta")),
        daemon=True,
    ).start()
    return {"success": True, "taskId": task_id, "examId": exam_id}


@app.get("/api/parse-status/{task_id}", dependencies=[Depends(require_access)])
def parse_status(task_id: str):
    with _parse_tasks_lock:
        t = _parse_tasks.get(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    result = {k: v for k, v in t.items() if k != "exam"}
    # 基础解析完成(rule_done) / AI 后台深化中(ai_enrich_bg) 就要把 exam 交回前端，
    # 让前端提前进入讲评；不能只在 done 才带 exam，否则会一直卡在"AI 深化"那一步。
    if "exam" in t and t.get("status") in ("done", "rule_done", "ai_enrich_bg"):
        result["exam"] = t["exam"]
    return result


@app.get("/api/exams", dependencies=[Depends(require_access)])
def list_exams():
    items = sorted(exams().values(), key=lambda e: e.get("createdAt", ""), reverse=True)
    return {"exams": [{
        "examId": e.get("examId"), "examName": e.get("examName"),
        "questionCount": e.get("questionCount", len(e.get("questions", []))),
        "gradedCount": sum(1 for q in e.get("questions", []) if q.get("studentAnswer")),
        "createdAt": e.get("createdAt"),
    } for e in items]}


@app.get("/api/exam/{exam_id}", dependencies=[Depends(require_access)])
def read_exam(exam_id: str):
    return get_exam(exam_id)


@app.delete("/api/exam/{exam_id}", dependencies=[Depends(require_access)])
def delete_exam(exam_id: str):
    """删除一份试卷（连同上传的原件）。

    解析过程会产生中间产物，重复上传同一份卷子就会留下一堆同名副本，
    首页的试卷列表越堆越乱，必须能删。
    """
    all_exams = exams()
    ups = uploads()
    if exam_id not in all_exams and exam_id not in ups:
        raise HTTPException(404, "试卷不存在")
    all_exams.pop(exam_id, None)
    save_exams(all_exams)

    rec = ups.pop(exam_id, None)
    if rec:
        try:
            target = _abs_path(rec.get("path", ""))
            if target and Path(target).exists():
                Path(target).unlink()
        except Exception:
            pass  # 原件删不掉不影响试卷记录本身被删除
        save_json(UPLOADS_FILE, ups)
    return {"deleted": exam_id}


@app.put("/api/exam/{exam_id}/questions", dependencies=[Depends(require_access)])
async def update_questions(exam_id: str, request: Request):
    p = await request.json()
    all_exams = exams()
    exam = all_exams.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    exam["questions"] = p.get("questions", exam.get("questions", []))
    exam["questionCount"] = len(exam["questions"])
    save_exams(all_exams)
    return {"ok": True, "questionCount": exam["questionCount"]}


@app.post("/api/exam/{exam_id}/answer", dependencies=[Depends(require_access)])
async def correct_answer(exam_id: str, request: Request):
    p = await request.json()
    all_exams = exams()
    exam = all_exams.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    qid = str(p.get("questionId", ""))
    for q in exam.get("questions", []):
        if str(q.get("questionId")) == qid:
            q["answer"] = p.get("answer", "")
            q["answerSource"] = "manual"
            q["confidence"] = "high"
            break
    else:
        raise HTTPException(404, "题目不存在")
    save_exams(all_exams)
    return {"ok": True}


def _norm_answer(v) -> str:
    s = str(v or "").strip().upper().replace("．", ".").replace("：", ":")
    m = re.match(r"^[A-D]", s)
    return m.group(0) if m else s


@app.post("/api/exam/{exam_id}/grade", dependencies=[Depends(require_access)])
async def grade_exam(exam_id: str, request: Request):
    p = await request.json()
    answers = p.get("answers", {})
    all_exams = exams()
    exam = all_exams.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    scored = 0
    correct = 0
    for q in exam.get("questions", []):
        qid = str(q.get("questionId"))
        if qid not in answers or str(answers[qid]).strip() == "":
            continue
        student = str(answers[qid]).strip()
        q["studentAnswer"] = student
        q["isCorrect"] = _norm_answer(student) == _norm_answer(q.get("answer", ""))
        scored += 1
        if q["isCorrect"]:
            correct += 1
    save_exams(all_exams)
    return {"scored": scored, "totalScore": correct}


@app.get("/api/exam/{exam_id}/review", dependencies=[Depends(require_access)])
def review_data(exam_id: str):
    exam = get_exam(exam_id)
    # 保持原卷题号顺序。讲评是按卷子顺序推进的，
    # 之前在这里按「错题优先」重排，一旦录入学生答案，
    # 上一题/下一题与题号导航的顺序就会全乱（题型分区也会错位）。
    # 错题清单由前端的「学情概览」面板按 isCorrect 自行筛选。
    qs = list(exam.get("questions", []))
    return {
        "examId": exam_id,
        "examName": exam.get("examName", ""),
        "stage": exam.get("stage", ""),
        "region": exam.get("region", ""),
        "grade": (exam.get("textbook") or {}).get("grade", ""),
        "questionCount": len(qs),
        "questions": qs,
        "textbook": exam.get("textbook"),
        "textbookSetAt": exam.get("textbookSetAt"),
    }


@app.post("/api/exam/{exam_id}/regenerate", dependencies=[Depends(require_access)])
async def regenerate(exam_id: str):
    all_exams = exams()
    exam = all_exams.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    exam, changed = ai.enrich_exam(exam)
    save_exams(all_exams)
    return {"regenerated": changed}


# ---------- 答案串与 OCR ----------
@app.post("/api/parse-answers", dependencies=[Depends(require_access)])
async def parse_answers(request: Request):
    p = await request.json()
    return {"answers": parse_answer_text(p.get("text", ""))}


@app.post("/api/ocr-answers", dependencies=[Depends(require_access)])
async def ocr_answers(file: UploadFile = File(...)):
    exam_id = uuid.uuid4().hex
    path = UPLOADS / f"{exam_id}_{safe_filename(file.filename or 'answer.png')}"
    path.write_bytes(await file.read())
    text = clean_text(extract_text(str(path)))
    return {"answers": parse_answer_text(text), "rawText": text[:4000]}


# ---------- 词典与生词本 ----------
@app.get("/api/word")
def word(word: str = "", q: str = ""):
    target = (word or q or "").strip()
    res = dict_lookup(target)
    if res.get("found"):
        return res

    # 本地词库没收录 → 在线英汉词典兜底（结果自动落缓存，之后不再联网）
    hit = online_dict.lookup(target)
    if hit:
        return {
            "word": res.get("word", target),
            "found": True,
            "meaning": hit["meaning"],
            "phonetic": hit.get("phonetic", ""),
            "phrases": [],
            "source": "online",
            "audio": hit.get("audio", ""),
        }

    # 最后交给大模型兜底
    hit = ai.lookup_word(target)
    if hit:
        return {
            "word": res.get("word", target),
            "found": True,
            "meaning": hit["meaning"],
            "phonetic": hit["phonetic"],
            "phrases": hit["phrases"],
            "source": "ai",
        }
    return res


# ---------- 听力朗读：服务端自然语音 ----------
#
# 浏览器自带的 Web Speech 依赖操作系统音色（Windows 的 "Microsoft David"
# 语调平直，听着像机器人），且音色表异步加载、换设备就变声。
# 所以服务端合成 mp3，浏览器只负责播放，音色由服务端统一指定。
# 合成失败时前端自动回退到浏览器朗读，不会卡住。

@app.get("/api/tts/sentences", dependencies=[Depends(require_access)])
def tts_sentences(text: str = "", lang: str = "en-US"):
    """把文本切句并逐句合成，返回每句的音频地址。"""
    target = (text or "").strip()
    if not target:
        return {"sentences": [], "ok": False}
    try:
        return {"sentences": tts.synth_sentences(target, lang), "ok": True}
    except Exception:
        return {"sentences": [], "ok": False}


@app.get("/api/tts/audio/{key}.mp3")
def tts_audio(key: str):
    """返回已缓存的音频文件。"""
    safe = re.sub(r"[^0-9a-f]", "", key or "")
    if not safe:
        raise HTTPException(status_code=404, detail="not found")
    path = tts.CACHE_DIR / f"{safe}.mp3"
    if not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(str(path), media_type="audio/mpeg")


@app.get("/api/tts/diag", dependencies=[Depends(require_access)])
def tts_diag():
    """诊断语音合成链路：各端点、各连接方式分别能不能通。

    部署环境的出网能力差异很大（本地走代理、线上沙箱直连），
    这个端点把实际结果列出来，排查时不用猜。
    """
    import urllib.request as _u
    import urllib.parse as _p

    text = "Hello, this is a speech diagnostic test."
    q = _p.quote(text)
    results = []

    # 候选端点：不同环境的出网策略不同，多备几个总有一个能通
    urls = [
        ("google-gtx", f"https://translate.google.com/translate_tts?ie=UTF-8&client=gtx&tl=en&q={q}", True),
        ("google-twob", f"https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl=en&q={q}", True),
        ("google-chrome", f"https://translate.google.com/translate_tts?ie=UTF-8&client=dict-chrome-ex&tl=en&q={q}", True),
        ("youdao-voice", "https://dict.youdao.com/dictvoice?audio=hello&type=1", False),
        ("bing-voices", "https://speech.platform.bing.com/consumer/speech/synthesize/readaloud/voices/list?trustedclienttoken=6A5AA1D4EAFF4E9FB37E23D68491D6F4", False),
        ("dictapi", "https://api.dictionaryapi.dev/api/v2/entries/en/hello", False),
        ("wikipedia", "https://en.wikipedia.org/wiki/Main_Page", False),
    ]
    for name, tmpl, ref in urls:
        url = tmpl.format(q=q) if "{q}" in tmpl else tmpl
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        if ref:
            headers["Referer"] = "https://translate.google.com/"
        row = {"endpoint": name}
        for mode, opener in (
            ("default", _u.build_opener()),
            ("direct", _u.build_opener(_u.ProxyHandler({}))),
        ):
            try:
                req = _u.Request(url, headers=headers)
                with opener.open(req, timeout=10) as resp:
                    data = resp.read()
                row[mode] = f"OK {len(data)}B"
            except Exception as exc:  # noqa: BLE001
                row[mode] = f"{type(exc).__name__}: {str(exc)[:60]}"
        # curl 通道（有些环境里只有它能通）
        try:
            data = tts._fetch_curl(url, ref, timeout=10)
            row["curl"] = f"OK {len(data)}B" if data else "空响应"
        except Exception as exc:  # noqa: BLE001
            row["curl"] = f"{type(exc).__name__}: {str(exc)[:60]}"
        results.append(row)

    return {"results": results, "last_error": str(tts.LAST_ERROR) if tts.LAST_ERROR else None}


@app.get("/api/tts", dependencies=[Depends(require_access)])
def tts_get(text: str = "", lang: str = "en-US", gender: str = ""):
    """把一段文本合成为 mp3（单词发音、零散朗读用）。

    `gender` 传 "m"/"f" 可指定男女音色；不传则从文本里的 "M:"/"W:"
    说话人标记自动判断。
    """
    target = (text or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="text required")
    g = (gender or "").strip().lower()
    if g not in ("m", "f"):
        g = tts.detect_gender(target)

    # 多轮对话（M:/W: 交替）：按发言轮次逐句合成，男声/女声分别取对应音色，
    # 避免整段对话一个声音；单句/单词仍走原来的单段合成。
    turns = len(re.findall(r"\b[MW]\s*:", target))
    if turns >= 2:
        parts: list[bytes] = []
        for sent in tts.split_sentences(target):
            sg = tts.detect_gender(sent) or g
            chunk = tts.synth_text(sent, lang, gender=sg)
            if chunk:
                parts.append(chunk)
        if not parts:
            raise HTTPException(status_code=503, detail="tts unavailable: empty audio")
        data = b"".join(parts)
    else:
        data = tts.synth_text(target, lang, gender=g)
    if not data:
        # 把真实原因带回去，线上沙箱出网受限时才能定位
        err = tts.LAST_ERROR
        detail = f"tts unavailable: {type(err).__name__}: {err}" if err else "tts unavailable"
        raise HTTPException(status_code=503, detail=detail)
    return Response(content=data, media_type="audio/mpeg",
                    headers={"Cache-Control": "public, max-age=604800"})


@app.get("/api/vocab")
def vocab_list():
    return {"words": load_json(VOCAB_FILE, {})}


@app.post("/api/vocab/add")
async def vocab_add(request: Request):
    p = await request.json()
    words = load_json(VOCAB_FILE, {})
    key = str(p.get("word", "")).strip().lower()
    if key:
        words[key] = {
            "meaning": p.get("meaning", ""), "phonetic": p.get("phonetic", ""),
            "phrases": p.get("phrases", []), "addedAt": p.get("addedAt") or datetime.now().isoformat(timespec="seconds"),
        }
    save_json(VOCAB_FILE, words)
    return {"ok": True}


@app.delete("/api/vocab/{word}")
def vocab_delete(word: str):
    words = load_json(VOCAB_FILE, {})
    words.pop(word.lower(), None)
    save_json(VOCAB_FILE, words)
    return {"ok": True}


# ---------- AI 配置 ----------
@app.get("/api/ai/config")
def ai_config():
    return ai.public_config()


@app.post("/api/ai/config", dependencies=[Depends(require_access)])
async def ai_config_save(request: Request):
    p = await request.json()
    return ai.save_config(p)


@app.post("/api/ai/test", dependencies=[Depends(require_access)])
async def ai_test(request: Request):
    try:
        p = await request.json()
    except Exception:
        p = None
    return ai.test_connection(p)


# ---------- 导出 ----------
def dl_response(content: bytes, filename: str, media_type: str):
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/api/exam/{exam_id}/export", dependencies=[Depends(require_access)])
def export_html(exam_id: str):
    exam = get_exam(exam_id)
    name = (exam.get("examName") or "讲评课件") + "_离线版.html"
    return dl_response(export_offline_html(exam), name, "text/html; charset=utf-8")


@app.get("/api/exam/{exam_id}/export/doc", dependencies=[Depends(require_access)])
def export_doc(exam_id: str, fmt: str = "pptx"):
    exam = get_exam(exam_id)
    name = exam.get("examName") or "讲评"
    if fmt == "pdf":
        return dl_response(export_pdf(exam), name + "_讲义.pdf", "application/pdf")
    return dl_response(export_pptx(exam), name + "_课件.pptx",
                       "application/vnd.openxmlformats-officedocument.presentationml.presentation")


# ---------- 静态页面（必须放在 API 路由之后） ----------
# /static/* 指向项目内的 static 目录（css、js），页面自身位于同一目录根部


class NoCacheStaticFiles(StaticFiles):
    """静态资源不缓存。

    之前用默认的 StaticFiles，浏览器会把 review.html / wordclick.js
    按 ETag 缓存住 —— 改完代码刷新页面，用户看到的**还是旧版本**，
    表现为"我明明改了却没效果"，非常难排查。
    这里统一加 no-store，保证任何改动刷新即生效。
    （音频接口 /api/tts 另有自己的长期缓存，不受影响）
    """

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
        return resp


# ---------- 分层（指令 3 · 难度自动判级 + 分位校正） ----------

TYPE_DIFF_SCORE = {
    # 阅读推断 / 主旨 / 七选五 / 语法填空 / 书面表达 → +2
    "阅读推断": 2, "主旨大意": 2, "七选五": 2, "语法填空": 2, "书面表达": 2,
    "任务型阅读": 2, "读后续写": 2,
    # 完形 / 阅读细节 / 听力对话 → +1
    "完形填空": 1, "阅读细节": 1, "听力对话": 1, "听力独白": 1,
    "阅读理解": 1, "完形": 1,
    # 单选 / 判断 / 单词拼写 → 0
    "单项选择": 0, "单选题": 0, "判断正误": 0, "单词拼写": 0,
    "选词填空": 0,
}


def _auto_difficulty(item: dict) -> tuple[int, str, str]:
    """按指令 3.2 打分表自动判级，返回 (原始分, 依据说明, source)"""
    score = 0
    reasons = []

    # 1. 题型加分
    qtype = item.get("type", "")
    tscore = TYPE_DIFF_SCORE.get(qtype, 0)
    if tscore:
        score += tscore
        reasons.append(f"题型「{qtype}」+{tscore}")

    # 2. 依据句词数 > 25
    evidence = item.get("evidence", "") or ""
    if evidence and len(evidence.split()) > 25:
        score += 1
        reasons.append("依据句较长（>25词）+1")

    # 3. 选项中有干扰项（多个近义或形近项占位简化）
    options = item.get("options", []) or []
    if len(options) >= 4:
        score += 1
        reasons.append(f"{len(options)}个选项 +1")

    reason_str = "; ".join(reasons) if reasons else "基础题，自动判 0 分"
    return score, reason_str, "auto"


def _apply_percentile(items: list[dict]) -> None:
    """按指令 3.3 分位校正：前30%拔尖、中间45%提高、后25%基础"""
    if not items:
        return

    n = len(items)
    # 按原始分降序
    scored = [(it.get("_raw_score", 0), i, it) for i, it in enumerate(items)]
    scored.sort(key=lambda x: -x[0])

    n_high = max(3, round(n * 0.30))  # 前 30% → 3 拔尖
    n_mid = max(3, round(n * 0.45))   # 中间 45% → 2 提高
    n_low = n - n_high - n_mid         # 剩下 → 1 基础

    if n_low < 3:
        # 某层不足 3 题，合并到相邻层
        if n_high > n_mid and n_high > n_low:
            n_high -= (3 - n_low); n_mid += (3 - n_low); n_low = 3
        else:
            n_mid -= (3 - n_low); n_high += (3 - n_low); n_low = 3

    level_map = {}
    for idx, (raw, orig_idx, it) in enumerate(scored):
        if idx < n_high:
            level_map[orig_idx] = 3
        elif idx < n_high + n_mid:
            level_map[orig_idx] = 2
        else:
            level_map[orig_idx] = 1

    for i, it in enumerate(items):
        dl = level_map.get(i, 1)
        it["difficulty"] = dl
        it["level_tag"] = {1: "基础", 2: "提高", 3: "拔尖"}[dl]


@app.post("/api/exam/{exam_id}/difficulty-auto", dependencies=[Depends(require_access)])
def auto_difficulty(exam_id: str, overwrite_manual: bool = False):
    """对指定试卷所有题目自动判级 + 分位校正。
    overwrite_manual=false 时只覆盖 difficulty_source=auto 的记录，手动标注的保留。
    """
    exams_data = exams()
    if exam_id not in exams_data:
        raise HTTPException(404, "试卷不存在")
    exam = exams_data[exam_id]
    questions = exam.get("questions", [])

    for it in questions:
        # 禁止直接访问 item["difficulty"]，用 get 保证旧卷不崩
        if not overwrite_manual and it.get("difficulty_source") == "manual":
            # 手动标注的保留原值，只补 level_tag
            if not it.get("level_tag"):
                it["level_tag"] = {1: "基础", 2: "提高", 3: "拔尖"}.get(
                    it.get("difficulty", 1), "基础")
            continue
        raw, reason, source = _auto_difficulty(it)
        it["_raw_score"] = raw
        it["difficulty_source"] = source
        it["difficulty_reason"] = reason

    _apply_percentile(questions)

    # 清理临时字段
    for it in questions:
        it.pop("_raw_score", None)

    save_exams(exams_data)

    # 返回三档统计
    counts = {1: 0, 2: 0, 3: 0}
    for it in questions:
        dl = it.get("difficulty", 1)
        counts[dl] = counts.get(dl, 0) + 1

    return {
        "ok": True, "total": len(questions),
        "counts": {"基础": counts[1], "提高": counts[2], "拔尖": counts[3]},
        "merged_tip": None if min(counts.values()) >= 3 else "本卷某层不足 3 题，已做合并校正",
    }


@app.post("/api/exam/{exam_id}/difficulty/{qid}", dependencies=[Depends(require_access)])
def set_difficulty(exam_id: str, qid: str, payload: dict):
    """手动设置某道题的难度（教师手工标注入口）"""
    exams_data = exams()
    if exam_id not in exams_data:
        raise HTTPException(404, "试卷不存在")
    for it in exams_data[exam_id].get("questions", []):
        if it.get("questionId") == qid:
            dl = int(payload.get("difficulty", 1))
            it["difficulty"] = max(1, min(3, dl))
            it["level_tag"] = {1: "基础", 2: "提高", 3: "拔尖"}[dl]
            it["difficulty_source"] = "manual"
            it["difficulty_reason"] = payload.get("reason", "教师手动标注")
            save_exams(exams_data)
            return {"ok": True}
    raise HTTPException(404, "题目不存在")


# ---------- 功能 A：分层作业导出（指令 3.6） ----------
LEVEL_TAG = {1: "基础", 2: "提高", 3: "拔尖"}


@app.get("/api/exam/{exam_id}/export/level/{level}", dependencies=[Depends(require_access)])
def export_level(exam_id: str, level: int):
    if level not in (1, 2, 3):
        raise HTTPException(400, "level 必须是 1/2/3")
    exam = get_exam(exam_id)
    level_tag = LEVEL_TAG[level]
    filtered = [q for q in exam.get("questions", []) if q.get("difficulty", 1) == level]
    reduced = {k: v for k, v in exam.items()}
    reduced["questions"] = filtered
    reduced["examName"] = f'{exam.get("examName", "试卷")}·{level_tag}层作业'
    html_bytes = export_offline_html(reduced)
    today = datetime.now().strftime("%Y%m%d")
    fname = f'{exam.get("examName", "试卷")}_{level_tag}层作业_{today}.html'
    return dl_response(html_bytes, fname, "text/html; charset=utf-8")


# ---------- 功能 B：自动出题后端（指令 4） ----------

def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度（空间 O(min(len(a),len(b)))）"""
    if not a or not b:
        return 0
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    cur = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
            else:
                cur[j] = max(prev[j], cur[j - 1])
        prev, cur = cur, prev
        cur[:] = [0] * (len(b) + 1)
    return prev[-1]


def _lcs_similarity(a: str, b: str) -> float:
    a = (a or "").strip()
    b = (b or "").strip()
    if not a and not b:
        return 0.0
    denom = max(len(a), len(b), 1)
    return _lcs_len(a, b) / denom


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def _build_variant_prompt(q: dict, level_tag: str) -> list[dict]:
    passage = q.get("passage", "") or ""
    stem = q.get("stem", "") or ""
    options_raw = q.get("options", []) or []
    options_str = "\n".join(f"{chr(65 + i)}. {o}" for i, o in enumerate(options_raw))
    answer = str(q.get("answer", "") or "")
    evidence = q.get("evidence", "") or ""
    kp_list = q.get("knowledgePoints", []) or []
    kp_str = ", ".join(str(x) for x in kp_list) if kp_list else ""

    user_content = f"""请基于原题生成一道同考点、同难度，但题干、选项和依据句均不同的英语选择题变式题。

严格要求：
1. 输出 JSON 对象，禁止额外文字；
2. 字段必须包含：stem, options（数组 3-4 项）, answer（A/B/C/D）, evidence_sentence, knowledge_point, explanation；
3. 答案必须唯一对应选项字母；
4. evidence_sentence 必须是给定 passage 中的严格子串；
5. 难度层级={level_tag}（基础/提高/拔尖）。

[原文段落 passage]
{passage}

[原题题干]
{stem}

[原题选项]
{options_str}

[原题答案]
{answer}

[原题依据句]
{evidence}

[原题知识点]
{kp_str}
"""
    return [
        {"role": "system",
         "content": "你是资深英语命题专家，擅长同考点多角度变式。严格只输出一个 JSON 对象。"},
        {"role": "user", "content": user_content},
    ]


def _validate_variant(variant: dict, passage: str, existing_stem: str) -> tuple[bool, str]:
    """三道校验：依据句∈原文、答案∈选项字母、新题干相似度<0.85"""
    ev = _norm_ws(variant.get("evidence_sentence", ""))
    psg = _norm_ws(passage)
    if not ev or ev not in psg:
        return False, "依据句不在原文中"

    opts = variant.get("options", []) or []
    ans = str(variant.get("answer", "") or "").strip().upper()
    if not (3 <= len(opts) <= 4):
        return False, "选项数不在 3-4 之间"
    valid_letters = {chr(65 + i) for i in range(len(opts))}
    if not ans or ans not in valid_letters:
        return False, f"答案不在选项字母集合内"

    new_stem = variant.get("stem", "") or ""
    sim = _lcs_similarity(new_stem, existing_stem)
    if sim >= 0.85:
        return False, f"新题干与原题干过于相似（{sim:.2f}）"

    return True, ""


@app.post("/api/exam/{exam_id}/question/{qid}/generate-variant", dependencies=[Depends(require_access)])
async def generate_variant(exam_id: str, qid: str, request: Request):
    # 离线降级先判断
    if not ai.is_ready():
        return {"ok": False, "reason": "离线模式下不可用，请先配置 AI 服务"}

    all_exams = exams()
    exam = all_exams.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    target = None
    for q in exam.get("questions", []):
        if str(q.get("questionId")) == qid:
            target = q
            break
    if not target:
        raise HTTPException(404, "题目不存在")

    level_tag = LEVEL_TAG.get(target.get("difficulty", 1), "基础")
    passage = target.get("passage", "") or ""
    existing_stem = target.get("stem", "") or ""

    last_reason = ""
    for attempt in range(3):  # 最多 1 次首轮 + 2 次重生成
        try:
            msgs = _build_variant_prompt(target, level_tag)
            raw = ai.chat(msgs, max_tokens=800, temperature=0.8)
            data = ai._parse_json_object(raw)
            if not data:
                last_reason = "AI 未返回有效 JSON"
                continue

            ok, reason = _validate_variant(data, passage, existing_stem)
            if not ok:
                last_reason = reason
                continue

            gen_id = f"gen-{uuid.uuid4().hex[:8]}"
            variant_out = {
                "gen_id": gen_id,
                "stem": data.get("stem", ""),
                "options": data.get("options", []),
                "answer": str(data.get("answer", "")).strip().upper(),
                "evidence_sentence": data.get("evidence_sentence", ""),
                "knowledge_point": data.get("knowledge_point", ""),
                "difficulty": target.get("difficulty", 1),
                "explanation": data.get("explanation", ""),
                "generated_at": "draft",
            }
            return {"ok": True, "variant": variant_out}
        except RuntimeError as e:
            # AI 运行时异常（通常是未配置）——直接走离线降级
            return {"ok": False, "reason": "离线模式下不可用，请先配置 AI 服务"}
        except Exception as e:  # noqa: BLE001
            last_reason = f"{type(e).__name__}: {e}"
            continue

    return {"ok": False, "reason": f"本次生成不可用，请重试（{last_reason}）"}


@app.post("/api/exam/{exam_id}/question/{qid}/approve-variant", dependencies=[Depends(require_access)])
async def approve_variant(exam_id: str, qid: str, request: Request):
    try:
        p = await request.json()
    except Exception:
        p = {}
    variant_input = p.get("variant") or p.get("variants")
    if isinstance(variant_input, list):
        # 前端也可能直接传一个已生成的数组
        items = variant_input
    elif isinstance(variant_input, dict):
        items = [variant_input]
    else:
        raise HTTPException(400, "缺少 variant 字段")

    all_exams = exams()
    exam = all_exams.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    target = None
    for q in exam.get("questions", []):
        if str(q.get("questionId")) == qid:
            target = q
            break
    if not target:
        raise HTTPException(404, "题目不存在")

    variants = target.setdefault("variants", [])
    now = datetime.now().isoformat(timespec="seconds")
    added = []
    for v in items:
        gen_id = str(v.get("gen_id") or f"gen-{uuid.uuid4().hex[:8]}")
        verified = {
            "gen_id": gen_id,
            "stem": v.get("stem", ""),
            "options": v.get("options", []),
            "answer": str(v.get("answer", "")).strip().upper(),
            "evidence_sentence": v.get("evidence_sentence", ""),
            "knowledge_point": v.get("knowledge_point", ""),
            "difficulty": v.get("difficulty", target.get("difficulty", 1)),
            "explanation": v.get("explanation", ""),
            "source": "gen",
            "generated_from": qid,
            "status": "verified",
            "verified_at": now,
            "model": v.get("model", "unknown"),
            "verified_by": p.get("verified_by", "teacher"),
        }
        # 去重：同 gen_id 覆盖
        existed = None
        for i, x in enumerate(variants):
            if x.get("gen_id") == gen_id:
                existed = i
                break
        if existed is not None:
            variants[existed] = verified
        else:
            variants.append(verified)
        added.append(gen_id)

    save_exams(all_exams)
    return {"ok": True, "saved": added}


# ---------- 功能 C：听说适配后端（指令 5 · 第二步"说"评分） ----------

def _edit_distance(a: str, b: str) -> int:
    """Levenshtein 编辑距离"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _accuracy_level(score_ratio: float) -> tuple[str, int]:
    """返回 (等级文字, 1-5 分数)。score_ratio 越高越准确"""
    if score_ratio >= 0.9:
        return "优秀", 5
    if score_ratio >= 0.75:
        return "基本准确", 4
    if score_ratio >= 0.6:
        return "部分准确", 3
    if score_ratio >= 0.4:
        return "较多错误", 2
    return "偏差较大", 1


@app.post("/api/exam/{exam_id}/question/{qid}/speaking-submit", dependencies=[Depends(require_access)])
async def speaking_submit(exam_id: str, qid: str, request: Request):
    """听说"说"环节评分。

    不强制前端必须上传录音：
    - 前端可直接把 ASR 结果以 transcript 字段传入（推荐）；
    - 也可以传录音 file（本项目未启用 ASR 引擎，录音暂存后让学生手填 transcript）。
    """
    exam = get_exam(exam_id)
    target = None
    for q in exam.get("questions", []):
        if str(q.get("questionId")) == qid:
            target = q
            break
    if not target:
        raise HTTPException(404, "题目不存在")

    try:
        body = await request.json()
    except Exception:
        body = {}
    transcript = str(body.get("transcript", "") or "").strip()
    duration_seconds = float(body.get("duration_seconds", 0) or 0)
    keywords_in = body.get("keywords", "")
    reference_answer = str(body.get("reference_answer", "") or "")

    # 解析 keywords（前端可传 JSON 数组或逗号分隔字符串）
    kw_list = []
    raw_kw = keywords_in or target.get("keywords", []) or []
    if isinstance(raw_kw, str):
        try:
            kw_list = json.loads(raw_kw)
        except Exception:
            kw_list = [k.strip() for k in raw_kw.split(",") if k.strip()]
    elif isinstance(raw_kw, list):
        kw_list = [str(x).strip() for x in raw_kw if str(x).strip()]
    kw_list = kw_list or []

    # 完整度：关键词命中率
    hit = []
    miss = []
    if transcript and kw_list:
        low_trans = transcript.lower()
        for kw in kw_list:
            if kw.lower() in low_trans:
                hit.append(kw)
            else:
                miss.append(kw)
    completeness_score = len(hit)
    completeness_max = len(kw_list)
    completeness_ratio = (completeness_score / completeness_max) if completeness_max else 1.0

    # 流利度：词数 / 时长（wpm），停顿数按标点分句简化
    words = re.findall(r"[A-Za-z'-]+", transcript)
    word_count = len(words)
    duration = float(duration_seconds or 0)
    wpm = round((word_count / duration) * 60, 1) if duration > 0 else 0.0
    # 停顿：按句号、问号、感叹号、逗号、分号分句——句数 - 1 ≈ 停顿数
    sentences = re.split(r"[.!?；;\n]+", transcript) if transcript else []
    sentences = [s.strip() for s in sentences if s.strip()]
    pauses = max(0, len(sentences) - 1)

    # 准确度：编辑距离 / max 长度
    ref = (reference_answer or target.get("referenceEssay", "") or target.get("answer", "") or "").strip()
    if transcript and ref:
        dist = _edit_distance(transcript.lower(), ref.lower())
        denom = max(len(transcript), len(ref), 1)
        ratio = 1 - dist / denom
    else:
        ratio = 0.0 if transcript else 0.0
    acc_level, acc_score = _accuracy_level(max(0.0, min(1.0, ratio)))

    return {
        "ok": True,
        "completeness": {
            "score": completeness_score,
            "max": completeness_max,
            "hit": hit,
            "miss": miss,
        },
        "fluency": {
            "words": word_count,
            "duration_seconds": duration,
            "wpm": wpm,
            "pauses": pauses,
        },
        "accuracy": {
            "level": acc_level,
            "score": acc_score,   # 1-5
            "ratio": round(max(0.0, min(1.0, ratio)), 3),
        },
        "needs_transcript": not bool(transcript),
        "message": ("请提供 ASR transcript 或手动输入文本" if not transcript
                    else "评分完成"),
    }


# ---------- 教材定位与单元判定 ----------
TEXTBOOKS_FILE = DATA / "textbooks.json"
LESSON_BASKET_FILE = DATA / "lesson_basket.json"


def _load_textbooks_db() -> list[dict]:
    """从 textbooks.json 读出 books 列表（幂等、容错）。"""
    if not TEXTBOOKS_FILE.exists():
        return []
    try:
        db = json.loads(TEXTBOOKS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    return db.get("books", []) if isinstance(db, dict) else []


def _match_book(tb_edition: str, tb_grade: str, tb_volume: str, book_id: str | None = None) -> dict | None:
    """按 edition+grade+volume（或显式 book_id）匹配一本教材。

    textbooks.json 里教材用 "id" 字段，但我们也兼容 "book_id" 字段（未来可能改名）。
    """
    books = _load_textbooks_db()
    if book_id:
        return next((b for b in books
                     if b.get("id") == book_id or b.get("book_id") == book_id), None)
    for b in books:
        if (b.get("edition") == tb_edition
                and b.get("grade") == tb_grade
                and b.get("volume") == tb_volume):
            return b
    return None


# ---------- 地区/学段/年级 → 教材自动匹配 ----------
# 一个地区一个主流版本（默认人教版），广东默认外研社+人教版
_REGION_EDITION = {
    "广州": ["人教版", "沪外教版"],
    "深圳": ["沪外教版", "人教版"],
    "佛山": ["人教版", "外研社版"],
    "全省通用": ["人教版", "外研社版"],
    "茂名": ["人教版"],
}
_REGION_ALIASES = {
    "广州": ["广州", "广州市", "广州地区", "广州市属", "越秀", "荔湾", "海珠", "天河", "番禺", "花都", "增城", "从化", "南沙"],
    "深圳": ["深圳", "深圳市", "深圳地区"],
    "佛山": ["佛山", "禅城", "南海", "顺德", "三水", "高明"],
    "茂名": ["茂名", "茂名市"],
    "全省通用": ["广东省", "广东", "中考", "全省", "省卷", "广东省卷", "2026年广东省", "2025年广东省"],
}
_STAGE_WORDS = {
    "小学": ["小学", "小升初", "五年级", "六年级", "四年级", "三年级"],
    "初中": ["初中", "初三", "中考", "七年级", "八年级", "九年级"],
    "高中": ["高中", "高一", "高二", "高三", "高考", "全国Ⅰ卷", "全国II卷", "全国甲卷", "全国乙卷"],
}
_GRADE_WORDS = {
    "三年级": ["三年级", "3年级"],
    "四年级": ["四年级", "4年级"],
    "五年级": ["五年级", "5年级"],
    "六年级": ["六年级", "6年级"],
    "七年级": ["七年级", "7年级", "初一"],
    "八年级": ["八年级", "8年级", "初二"],
    "九年级": ["九年级", "9年级", "初三"],
}


# 上传页版本下拉枚举（与 upload.html 保持一致），长词排在前避免被短词抢先命中
_FORM_EDITIONS = [
    "人教版吴欣", "人教版苗兴伟", "人教大同版",
    "外研社版孙有中", "外研社版张祖春", "外研社版刘兆义", "外研社版苗兴伟", "外研社版龚亚夫",
    "教科版龚亚夫", "牛津广州版", "北师大版", "冀教版", "译林版", "沪教版", "沪外教版",
    "外研版", "人教版",
]

_STAGE_TO_CODE = {"小学": "primary", "初中": "junior", "高中": "senior"}


def _guess_meta_from_name(filename: str) -> dict:
    """仅根据文件名猜学段/年级/地区/版本/册次，供上传页自动回填。

    不依赖本地教材库，命中不到的字段返回空串，留给用户手选或后端再判。
    """
    name = (filename or "").strip()
    meta = {"stage": "", "grade": "", "region": "", "edition": "", "volume": ""}
    if not name:
        return meta

    for st, words in _STAGE_WORDS.items():
        if any(w in name for w in words):
            meta["stage"] = _STAGE_TO_CODE[st]
            break
    for g, words in _GRADE_WORDS.items():
        if any(w in name for w in words):
            meta["grade"] = g
            break
    for r, aliases in _REGION_ALIASES.items():
        if any(a in name for a in aliases):
            meta["region"] = r
            break
    for ed in _FORM_EDITIONS:
        if ed in name:
            meta["edition"] = ed
            break
    if "上册" in name:
        meta["volume"] = "上册"
    elif "下册" in name:
        meta["volume"] = "下册"
    return meta


def _guess_textbook(text: str, name: str, hint: dict | None = None) -> dict | None:
    """从卷面标题 + 全文关键字自动猜教材版本/年级/册次。

    匹配优先级：显式 hint > 卷面中明确出现"人教版/外研社版/沪外教版" > 地区词 + 默认版本 > 年级词。
    """
    books = _load_textbooks_db()
    if not books:
        return None
    blob = (name or "") + "\n" + (text[:5000] or "")

    # 1) 显式 hint 优先（上传页下拉已经给了就用）
    hint = hint or {}
    h_edition = (hint.get("edition") or "").strip()
    h_grade = (hint.get("grade") or "").strip()
    h_volume = (hint.get("volume") or "").strip()

    # 2) 卷面中抓 edition 词
    edition_from_text = ""
    for b in books:
        e = b.get("edition", "")
        if e and e in blob:
            edition_from_text = e
            break

    # 3) 卷面中抓 region 词 → 得到默认 edition 列表
    detected_region = ""
    for region, aliases in _REGION_ALIASES.items():
        for a in aliases:
            if a in blob:
                detected_region = region
                break
        if detected_region:
            break
    region_default_editions = _REGION_EDITION.get(detected_region, ["人教版"]) if detected_region else ["人教版"]

    # 4) 卷面中抓 stage + grade
    stage = ""
    for st, words in _STAGE_WORDS.items():
        if any(w in blob for w in words):
            stage = st
            break
    grade = ""
    for g, words in _GRADE_WORDS.items():
        if any(w in blob for w in words):
            grade = g
            break

    # 高中卷直接标 is_external（textbooks.json 目前只有小学+初中）
    if stage == "高中":
        return {
            "book_id": None,
            "edition": None,
            "grade": None,
            "volume": None,
            "is_external": True,
            "guess_reason": "高中卷，教材库暂无",
            "matched_from_text": True,
        }

    # 5) edition 综合排序：hint > text > region_default
    edition_candidates = []
    if h_edition:
        edition_candidates.append(h_edition)
    if edition_from_text and edition_from_text not in edition_candidates:
        edition_candidates.append(edition_from_text)
    for r in region_default_editions:
        if r not in edition_candidates:
            edition_candidates.append(r)

    grade_to_use = h_grade or grade
    volume_to_use = h_volume or ""

    # 6) 在 textbooks.json 里找最佳匹配
    for ed in edition_candidates:
        candidates = [b for b in books if b.get("edition", "") == ed]
        if not candidates:
            continue
        if grade_to_use:
            grade_hit = [b for b in candidates if b.get("grade") == grade_to_use]
            if volume_to_use and grade_hit:
                exact = [b for b in grade_hit if b.get("volume") == volume_to_use]
                if exact:
                    return _tb_dict(exact[0], guess_reason=f"edition={ed}, grade={grade_to_use}, volume={volume_to_use}")
            if grade_hit:
                return _tb_dict(grade_hit[0], guess_reason=f"edition={ed}, grade={grade_to_use}")
            # edition 对了但 grade 对不上 → 返回 external=True，不塞错年级
            return {
                "book_id": None,
                "edition": ed,
                "grade": grade_to_use,
                "volume": volume_to_use or None,
                "is_external": True,
                "guess_reason": f"edition={ed} 匹配但 grade={grade_to_use} 不在本地教材库",
                "matched_from_text": True,
            }
        # 没有年级词 → 用 edition 匹配的第一个
        return _tb_dict(candidates[0], guess_reason=f"edition={ed}")

    # edition 都对不上 → 用 hint 的 edition/grade/volume，标 external
    if h_edition or h_grade or h_volume:
        return {
            "book_id": None,
            "edition": h_edition or None,
            "grade": h_grade or None,
            "volume": h_volume or None,
            "is_external": True,
            "guess_reason": "不在教材库（外校卷/真题卷）",
            "matched_from_text": False,
        }
    return None


def _tb_dict(book: dict, guess_reason: str = "") -> dict:
    return {
        "book_id": book.get("id") or book.get("book_id"),
        "edition": book.get("edition"),
        "grade": book.get("grade"),
        "volume": book.get("volume"),
        "is_external": False,
        "guess_reason": guess_reason,
        "matched_from_text": True,
    }


def _merge_transcripts_into_exam(exam: dict, transcripts: list) -> int:
    """合一试卷/答案文件的听力原文：对齐回填到每道听力题的 transcript，并存 exam 级列表。"""
    if not transcripts:
        return 0
    listening = [q for q in exam.get("questions", []) if q.get("type") == "listening"]
    texts = [t.get("text", "") if isinstance(t, dict) else str(t) for t in transcripts]
    if listening and texts:
        aligned = align_transcripts(listening, transcripts)
        for q, text in zip(listening, aligned):
            q["transcript"] = text
    exam.setdefault("transcripts", [])
    exam["transcripts"].extend(texts)
    return len(texts)


def _merge_essays_into_exam(exam: dict, essays: dict) -> int:
    """合一试卷/答案文件的参考范文 → 合并到写作题。"""
    if not essays:
        return 0
    merged = 0
    for q in exam.get("questions", []):
        key = str(q.get("questionId", ""))
        if key in essays:
            essay = (essays[key] or "").strip()
            q.setdefault("referenceEssay", essay)
            if essay:
                # 写作题参考答案就是范文；原卷已给范文，不再标 AI 待复核
                if not (q.get("answer") or "").strip():
                    q["answer"] = "见参考范文（评分以要点齐全、表达准确为准）"
                q["answerSource"] = "original"
            merged += 1
    return merged


# AI 答案校验：修"填空题答案被抓成 A/B/C 选项"这类脏数据
# 场景：PDF 答案区排版错位 → 解析器把下一道选择题的选项字母抄给了上一道 word_form 题
# 启发式目标：type in (fill, blank, dictation, word_form, sentence_complete) 且 answer 像 [A-H]{1,3}
def _ai_verify_answers(exam: dict) -> int:
    """扫描每道题，疑似答案错配时调 AI 推断正确答案。返回修正数。"""
    try:
        cfg = ai.load_config()
        if not ai.is_ready(cfg):
            return 0
    except Exception:
        return 0

    import re
    QUESTION_TYPES_NEEDING_VERIFY = {"fill", "blank", "dictation", "word_form", "sentence_complete", "cloze_fill"}
    LETTER_ONLY = re.compile(r"^[A-Ha-h]{1,3}$")  # 纯字母串 = 疑似选项
    fixed = 0
    for q in exam.get("questions", []):
        q_type = q.get("type", "")
        ans = (q.get("answer") or "").strip()
        # 带选项的选择题：答案就是 A/B/C/D 字母，属正常，禁止 AI 改写
        if q.get("options"):
            continue
        if q_type not in QUESTION_TYPES_NEEDING_VERIFY:
            continue
        if not LETTER_ONLY.match(ans):
            continue  # 已经是 bought/bigger 这种正确词形，跳过

        # 疑似错配 → 调 AI
        stem = q.get("stem", "") or ""
        passage = q.get("passage", "") or ""
        hint_words = re.findall(r"\(([A-Za-z][A-Za-z\-/ ]{1,20})\)", stem)  # 括号里的提示词 (buy)
        prompt = (
            f"你是英语考试答案校验专家。以下是一道**英语填空题**，不是选择题！"
            f"PDF 答案区解析出的答案是 [{ans}]（可能是选择题选项错位污染）。\n\n"
            f"题干：{stem[:300]}\n"
            f"文章段落：{passage[:400]}\n"
            f"括号里的提示词：{hint_words}\n\n"
            f"请根据语法时态、比较级、名词单复数、副词词形等规则，推断每一个空应该填的词或短语。"
            f"只输出答案本身（不要解释、不要引号、不要字母选项），多空用空格分隔。"
            f"如果题干里的字母 [{ans}] 确实就是正确答案（罕见情况），就原样输出 [{ans}]。"
        )
        try:
            reply = ai.chat(
                [
                    {"role": "system", "content": "你是严谨的英语答案校验者，只输出推断出的正确答案词形本身。"},
                    {"role": "user", "content": prompt},
                ],
                cfg=cfg, max_tokens=80, temperature=0.1,
            )
            cleaned = reply.strip().strip("。.!！?？\"'（）()[]【】")
            # 去掉 AI 偶尔会输出的括号提示  bought (buy) → bought
            import re as _re_ai
            cleaned = _re_ai.sub(r"\s*\([^)]*\)", "", cleaned).strip()
            if cleaned and cleaned != ans and len(cleaned) <= 60:
                q["answer"] = cleaned
                q["answerSource"] = "ai_verified"
                fixed += 1
        except Exception:
            pass  # AI 调用失败就保留原答案，不阻塞

    return fixed


def _rule_enrich(exam: dict) -> int:
    """本地规则版 enrich（不走 AI，< 3 秒跑完 67 题）。

    补全：大意翻译、知识点列表、依据句、长难句、词汇短语、模板化错因。
    AI 未启用时这就是讲评页展示的解析来源；AI 启用后会被 AI 解析覆盖。
    """
    from parsers.commentary import enrich as _commentary_enrich
    changed = 0
    for q in exam.get("questions", []):
        before = json.dumps(q, ensure_ascii=False, sort_keys=True)
        try:
            _commentary_enrich(q)
        except Exception:
            pass
        after = json.dumps(q, ensure_ascii=False, sort_keys=True)
        if before != after:
            changed += 1
    return changed


def _guess_units(exam_id: str) -> None:
    """解析完成后自动跑：按教材词汇表粗匹配每题单元。

    - 没有 textbook 或标记为 external → 跳过
    - 词汇覆盖率 >= 15% 判定命中；置信度存到 unit_confidence
    - 题目已显式设置 manual_unit_source=True → 不覆盖
    """
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        return
    tb = exam.get("textbook")
    if not tb or tb.get("is_external"):
        save_exams(exams_data)
        return
    match = _match_book(
        tb.get("edition", ""), tb.get("grade", ""), tb.get("volume", ""),
        tb.get("book_id"),
    )
    if not match:
        save_exams(exams_data)
        return
    units = match.get("units") or []
    if not units:
        save_exams(exams_data)
        return
    for q in exam.get("questions", []):
        if q.get("manual_unit_source"):
            continue
        words = set(re.findall(r"[A-Za-z]+",
                               (q.get("stem", "") + " " + q.get("passage", "") + " " +
                                q.get("transcript", "") + " " + q.get("analysis", "")).lower()))
        best = None
        best_ratio = 0.0
        threshold = 0.15
        for u in units:
            kw = set((u.get("words") or []))
            if not kw:
                continue
            hit = words & kw
            ratio = len(hit) / max(len(kw), 1)
            if ratio > best_ratio:
                best_ratio = ratio
                best = u
        if best and best_ratio >= threshold:
            q["unit_no"] = best["unit_no"]
            q["unit_confidence"] = round(best_ratio, 2)
            q["unit_source"] = "auto"
            q["unit_title"] = best.get("title", "")
            q["unit_page_start"] = best.get("page_start")
            q["unit_page_end"] = best.get("page_end")
        else:
            q["unit_no"] = None
            q["unit_confidence"] = 0
            q["unit_source"] = "auto"
    save_exams(exams_data)


# ---------- 试卷绑定教材 ----------
@app.post("/api/exam/{exam_id}/textbook", dependencies=[Depends(require_access)])
async def set_textbook(exam_id: str, request: Request):
    payload = await request.json()
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")

    tb_edition = (payload.get("edition") or "").strip()
    tb_grade = (payload.get("grade") or "").strip()
    tb_volume = (payload.get("volume") or "").strip()

    book_id = None
    if tb_edition and tb_grade and tb_volume:
        match = _match_book(tb_edition, tb_grade, tb_volume)
        if match:
            book_id = match.get("id") or match.get("book_id")

    tb = {
        "book_id": book_id,
        "edition": tb_edition or None,
        "grade": tb_grade or None,
        "volume": tb_volume or None,
        "is_external": not book_id,  # 没匹配到 → 外校卷/真题卷/非本教材
    }
    exam["textbook"] = tb
    exam["textbookSetAt"] = datetime.now().isoformat(timespec="seconds")
    save_exams(exams_data)

    # 绑定教材后，立刻跑一次单元判定（幂等）
    _guess_units(exam_id)
    return {"ok": True, "textbook": tb}


# ---------- 巩固单（Lesson Basket） ----------
def _current_teacher_tid(request: Request) -> str:
    """从 cookie 解析教师 tid。

    优先 wb_teacher（正式登录），没有则回退用 "anonymous_teacher"（匿名兜底）。
    这样即使老师没正式登录也能试用巩固单，不会 401。
    """
    tok = request.cookies.get("wb_teacher", "")
    if tok and "." in tok:
        import hashlib as _h
        import hmac as _hm
        import time as _t
        from pathlib import Path as _P
        _secret_path = DATA / "settings.json"
        if _secret_path.exists():
            _secret_j = json.loads(_secret_path.read_text(encoding="utf-8"))
            sec = str(_secret_j.get("_secret") or "wb-teacher-fallback-secret")
            tid_exp_sig = tok.split(".")
            if len(tid_exp_sig) >= 3:
                tid, exp, sig = tid_exp_sig[0], tid_exp_sig[1], tid_exp_sig[2]
                expected = _hm.new(sec.encode("utf-8"),
                                   ("teacher:" + f"{tid}.{exp}").encode("utf-8"),
                                   _h.sha256).hexdigest()[:40]
                if _hm.compare_digest(expected, sig):
                    try:
                        if _t.time() < int(exp):
                            return tid
                    except ValueError:
                        pass
    # 匿名兜底：按访问码 cookie 或浏览器 user-agent 生成一个稳定 tid
    anon = request.cookies.get("wb_access") or request.headers.get("user-agent") or "anon"
    return "anon_" + hashlib.sha256(anon.encode("utf-8")).hexdigest()[:12]


def _load_baskets() -> dict:
    if not LESSON_BASKET_FILE.exists():
        return {}
    try:
        return json.loads(LESSON_BASKET_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_baskets(data: dict) -> None:
    LESSON_BASKET_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                  encoding="utf-8")


@app.post("/api/lesson-basket/{exam_id}/add", dependencies=[Depends(require_access)])
async def basket_add(exam_id: str, request: Request):
    tid = _current_teacher_tid(request)
    payload = await request.json()
    exams_data = exams()
    if exam_id not in exams_data:
        raise HTTPException(404, "试卷不存在")

    baskets = _load_baskets()
    key = f"{tid}_{exam_id}"
    baskets.setdefault(key, {"teacher_id": tid, "exam_id": exam_id, "items": [],
                              "updated_at": datetime.now().isoformat(timespec="seconds")})
    items = baskets[key]["items"]
    qid = str(payload.get("question_id") or payload.get("questionId") or "")
    if not qid:
        raise HTTPException(400, "缺少 question_id")
    # 去重：同题号只保留最新一条
    items = [i for i in items if str(i.get("question_id")) != qid]
    items.append({
        "question_id": qid,
        "unit_no": payload.get("unit_no"),
        "difficulty": payload.get("difficulty"),
        "reason": payload.get("reason"),
        "added_at": datetime.now().isoformat(timespec="seconds"),
    })
    baskets[key]["items"] = items
    baskets[key]["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save_baskets(baskets)
    return {"ok": True, "count": len(items)}


@app.get("/api/lesson-basket/{exam_id}", dependencies=[Depends(require_access)])
def basket_get(exam_id: str, request: Request):
    tid = _current_teacher_tid(request)
    baskets = _load_baskets()
    key = f"{tid}_{exam_id}"
    return baskets.get(key, {"teacher_id": tid, "exam_id": exam_id, "items": []})


@app.delete("/api/lesson-basket/{exam_id}/item/{qid}", dependencies=[Depends(require_access)])
def basket_remove(exam_id: str, qid: str, request: Request):
    tid = _current_teacher_tid(request)
    baskets = _load_baskets()
    key = f"{tid}_{exam_id}"
    b = baskets.get(key)
    if not b:
        raise HTTPException(404, "巩固单不存在")
    before = len(b["items"])
    b["items"] = [i for i in b["items"] if str(i.get("question_id")) != qid]
    b["updated_at"] = datetime.now().isoformat(timespec="seconds")
    if len(b["items"]) == before:
        raise HTTPException(404, "巩固单里没有这道题")
    _save_baskets(baskets)
    return {"ok": True, "count": len(b["items"])}


@app.get("/api/lesson-basket/{exam_id}/export", dependencies=[Depends(require_access)])
def basket_export(exam_id: str, request: Request):
    """导出巩固单 HTML（答案收起版，点开 reveal 按钮才显答案）。"""
    tid = _current_teacher_tid(request)
    baskets = _load_baskets()
    key = f"{tid}_{exam_id}"
    basket = baskets.get(key, {"items": []})
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")

    items = basket.get("items", [])
    qmap = {str(q.get("questionId")): q for q in exam.get("questions", [])}
    books = _load_textbooks_db()

    parts = [f"""<!doctype html><html><head><meta charset="utf-8"><title>巩固单 {exam.get("examName","")}</title>
<style>
body{{font-family:"Microsoft YaHei",sans-serif;margin:48px auto;max-width:880px;padding:0 24px;line-height:1.7;color:#0F172A}}
h1{{font-size:24px;color:#142A5C;margin-bottom:8px}}
.sub{{color:#64748B;font-size:13px;margin-bottom:40px}}
.item{{border:1px solid #E3E8F0;border-radius:10px;padding:20px;margin-bottom:16px;background:#fff}}
.item-head{{display:flex;gap:8px;align-items:center;margin-bottom:8px;font-size:13px;color:#64748B;flex-wrap:wrap}}
.q{{font-size:15px;margin-bottom:8px;white-space:pre-wrap}}
.ans{{background:#F8FAFC;border-radius:6px;padding:12px;font-size:13px;color:#64748B;border:1px dashed #CBD5E1}}
.reveal{{background:#1E3A8A;color:#fff;border:none;padding:8px 16px;border-radius:6px;cursor:pointer;font-family:inherit;font-size:13px;margin-top:8px}}
.practice-loc{{font-size:12px;color:#1E3A8A;background:#EFF6FF;padding:6px 10px;border-radius:6px;margin-bottom:10px;display:inline-block}}
</style></head><body>
<h1>巩固单 {exam.get("examName","")}</h1>
<div class="sub">共 {len(items)} 题 · 生成于 {basket.get("updated_at","")}</div>"""]

    for it in items:
        qid = str(it.get("question_id"))
        q = qmap.get(qid)
        if not q:
            continue
        # 教材定位
        tb = exam.get("textbook") or {}
        loc_html = ""
        if tb.get("book_id") and q.get("unit_no"):
            # 找教材里对应 unit 的页码
            book = next((b for b in books
                        if b.get("id") == tb["book_id"] or b.get("book_id") == tb["book_id"]), None)
            if book:
                unit = next((u for u in (book.get("units") or [])
                            if u.get("unit_no") == q.get("unit_no")), None)
                if unit:
                    loc_html = (f'<div class="practice-loc">📚 '
                                f'{tb.get("edition","")} {tb.get("grade","")}{tb.get("volume","")} · '
                                f'Unit {q["unit_no"]} {unit.get("title","")} · P.{unit.get("page_start")}-{unit.get("page_end")}</div>')
                else:
                    loc_html = (f'<div class="practice-loc">📚 '
                                f'{tb.get("edition","")} {tb.get("grade","")}{tb.get("volume","")} · '
                                f'Unit {q["unit_no"]}</div>')
        diff = q.get("difficulty", 1) or 1
        diff_label = ["", "基础", "基础", "提高", "提高", "拔尖"][min(int(diff), 5)]
        reason_html = f' <span style="color:#64748B">· {it.get("reason")}</span>' if it.get("reason") else ""

        parts.append(f"""<div class="item">
  <div class="item-head">
    <span>第 {qid} 题</span>
    <span>·</span>
    <span>{diff_label}</span>
    <span>·</span>
    <span>{q.get('type','')}</span>{reason_html}
  </div>
  {loc_html}
  <div class="q">{q.get('stem','')}</div>
  <div class="ans">答案隐藏 <button class="reveal" onclick="this.parentElement.innerHTML='答案：{str(q.get('answer','')).replace(chr(39), chr(34))}'">点此查看</button></div>
</div>""")

    parts.append("</body></html>")
    html = "\n".join(parts)
    # 文件名里去掉所有非 ASCII 字符（HTTP header 要求 latin-1）
    import re as _re
    raw_name = (exam.get("examName") or "exam").strip()
    # 先把非 ASCII 字符替换成 _，再压缩多余下划线
    base = _re.sub(r"[^\x00-\x7F]", "_", raw_name)
    base = _re.sub(r"[^A-Za-z0-9_\-]+", "_", base).strip("_")[:40] or "exam"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname_ascii = f"lesson_basket_{base}_{ts}.html"
    fname_utf8 = quote(f"巩固单_{base}_{ts}.html")
    cd = (f'attachment; filename="{fname_ascii}"; '
          f"filename*=UTF-8''{fname_utf8}")
    return Response(content=html, media_type="text/html",
                    headers={"Content-Disposition": cd})


# ---------- 答案与解析三级来源 + AI 解析 + 后台队列 + 主观题评分要点（指令八） ----------

AI_ENABLED = ai.is_ready()
QUEUE_FILE = DATA / "explanation_queue.json"
_queue_lock = threading.Lock()


def _explanation_source_order(q: dict) -> tuple[str, str, str]:
    """三级来源优先级：paper→bank→ai，manual 始终最高优先级（教师手动编辑不覆盖）。

    返回 (source, analysis, answer)。只有 paper 和 bank 都空才调 AI。
    """
    src = q.get("explanation_source")
    if src == "manual" and q.get("analysis"):
        return ("manual", q.get("analysis", ""), q.get("answer", ""))
    if src == "paper" and q.get("analysis"):
        return ("paper", q.get("analysis", ""), q.get("answer", ""))
    if src == "bank" and q.get("analysis"):
        return ("bank", q.get("analysis", ""), q.get("answer", ""))
    return ("ai", q.get("analysis", ""), q.get("answer", ""))


# ---------- ③ 答案与解析独立上传路由 ----------
@app.post("/api/exam/{exam_id}/upload-answer-file", dependencies=[Depends(require_access)])
async def upload_answer_file(exam_id: str, file: UploadFile):
    """上传独立的答案文件（PDF/DOCX/图片/纯文本），抽取题号→答案映射"""
    exams_data = exams()
    if exam_id not in exams_data:
        raise HTTPException(404, "试卷不存在")
    exam = exams_data[exam_id]
    # 保存文件
    upload_dir = Path(os.environ.get("EE_UPLOADS_DIR", str(DATA / "uploads")))
    upload_dir.mkdir(exist_ok=True)
    fname = f"answer_{exam_id}_{int(time.time())}_{Path(file.filename or '').name}"
    fpath = upload_dir / fname
    content = await file.read()
    fpath.write_bytes(content)
    # 纯文本直接解析，其他格式先存原文件名让用户在讲评页手动拖
    qmap = {q["questionId"]: q for q in exam["questions"]}
    unmatched = []
    if fpath.suffix.lower() in ('.txt', '.md'):
        text = content.decode('utf-8', errors='ignore')
        # 正则抽题号→答案
        pattern = re.compile(
            r'(?:第?\s*(\d+)\s*题|Q\s*(\d+)|(\d+)\s*[\.、])\s*[:：]?\s*([A-D][\.]?|[\u4e00-\u9fff]+)',
            re.IGNORECASE,
        )
        for m in pattern.finditer(text):
            num = m.group(1) or m.group(2) or m.group(3)
            ans = m.group(4).strip()
            if num:
                qid = f"Q{int(num)}"
                if qid in qmap:
                    qmap[qid]["answer"] = ans
                    qmap[qid]["explanation_source"] = "paper"
                else:
                    unmatched.append({"num": num, "ans": ans, "reason": "题号不在本卷范围内"})
    # 其他格式：存 unmatched，让教师拖拽匹配
    exam.setdefault("answer_files", []).append({
        "filename": fname,
        "path": str(fpath),
        "time": str(datetime.now()),
        "matched_count": len(qmap) - len(unmatched),
    })
    exam.setdefault("unmatched_answers", []).extend(unmatched)
    save_exams(exams_data)
    return {"ok": True, "matched": len(qmap), "unmatched": len(unmatched)}


# ---------- ④ 未匹配清单 ----------
@app.get("/api/exam/{exam_id}/unmatched", dependencies=[Depends(require_access)])
def get_unmatched(exam_id: str):
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    return {"exam": exam.get("examName"), "unmatched": exam.get("unmatched_answers", [])}


@app.post("/api/exam/{exam_id}/q/{qid}/assign-answer", dependencies=[Depends(require_access)])
def assign_answer(exam_id: str, qid: str, payload: dict):
    """教师手动把未匹配答案拖到某题"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    qmap = {q["questionId"]: q for q in exam["questions"]}
    if qid not in qmap:
        raise HTTPException(404, "题目不存在")
    ans = payload.get("answer", "")
    exp = payload.get("explanation", "")
    qmap[qid]["answer"] = ans
    if exp:
        qmap[qid]["analysis"] = exp
        qmap[qid]["explanation_source"] = "manual"
    # 从 unmatched 里删掉
    exam["unmatched_answers"] = [
        u for u in exam.get("unmatched_answers", [])
        if u.get("num") != payload.get("num")
    ]
    save_exams(exams_data)
    return {"ok": True}


# ---------- ⑤ 三条校验 ----------
@app.get("/api/exam/{exam_id}/validations", dependencies=[Depends(require_access)])
def get_validations(exam_id: str):
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    qs = exam.get("questions", [])
    # 1. 题号连续不重不漏
    qids = [q["questionId"] for q in qs]
    qids_num = sorted([int(re.sub(r'\D', '', qid) or '0') for qid in qids])
    gaps = []
    if qids_num:
        for i in range(qids_num[0], qids_num[-1] + 1):
            if i not in qids_num:
                gaps.append(i)
    # 2. 答案数
    ans_count = sum(1 for q in qs if q.get("answer"))
    # 3. 模块题数
    from collections import Counter as _Counter
    mod_count = dict(_Counter(q.get("module_id", "other") for q in qs))
    return {
        "q_count": len(qs),
        "qid_gaps": gaps,  # 空数组=通过
        "ans_filled": ans_count,
        "ans_missing": len(qs) - ans_count,
        "module_counts": mod_count,
        "ok": len(gaps) == 0 and ans_count >= len(qs) * 0.8,  # 80% 即可
    }


# ---------- ⑫⑬⑭ 重新生成 + 编辑 ----------
@app.post("/api/exam/{exam_id}/q/{qid}/regenerate-explanation", dependencies=[Depends(require_access)])
def regenerate_explanation(exam_id: str, qid: str, request: Request):
    """重新生成 AI 解析（跳过 manual）"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    qmap = {q["questionId"]: q for q in exam["questions"]}
    if qid not in qmap:
        raise HTTPException(404, "题目不存在")
    q = qmap[qid]
    if q.get("explanation_source") == "manual":
        return {"ok": False, "note": "手动编辑过的题目不会被 AI 覆盖，如需重新生成请先编辑清除手动标记"}
    if q.get("explanation_source") == "paper" and q.get("analysis"):
        return {"ok": False, "note": "本解析来自原卷，不会被 AI 覆盖"}
    if not AI_ENABLED:
        # AI 未配置，返回提示（HTTP 200）
        return {"ok": False, "analysis": None, "note": "AI 未启用，请在 data/ai_config.json 配置"}
    # 调 AI，走 ai.py 的 generate_analysis 函数
    try:
        result = ai.generate_analysis(
            q.get("stem", ""),
            q.get("passage", ""),
            q.get("options", []),
            q.get("answer", ""),
        )
        # evidence_sentence 严格校验：必须是 passage 的严格子串
        passage = q.get("passage", "") or q.get("stem", "")
        ev = (result.get("evidence_sentence") or "").strip()
        if ev and ev in passage and len(ev) >= 5:
            # 通过
            q["analysis"] = result.get("analysis", "")
            q["evidence_sentence"] = ev
            q["explanation_source"] = "ai"
            q["explanation_status"] = "已完成"
            q["explanation_regenerated_at"] = str(datetime.now())
            # 顺带写入 knowledge_points / error_cause / error_advice（如果有）
            if result.get("knowledge_points"):
                q["knowledgePoints"] = result["knowledge_points"]
            if result.get("error_cause"):
                q["errorCause"] = result["error_cause"]
            if result.get("error_advice"):
                q["errorAdvice"] = result["error_advice"]
        else:
            q["analysis"] = None
            q["evidence_sentence"] = None
            q["explanation_source"] = "ai"
            q["explanation_status"] = "暂无解析"
    except Exception as e:
        q["explanation_status"] = "失败可重试"
        q["explanation_error"] = str(e)[:200]
    save_exams(exams_data)
    return {
        "ok": True,
        "explanation_source": q.get("explanation_source"),
        "explanation_status": q.get("explanation_status"),
        "analysis": q.get("analysis"),
    }


@app.post("/api/exam/{exam_id}/q/{qid}/edit-explanation", dependencies=[Depends(require_access)])
def edit_explanation(exam_id: str, qid: str, payload: dict):
    """教师手动编辑解析"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    qmap = {q["questionId"]: q for q in exam["questions"]}
    if qid not in qmap:
        raise HTTPException(404, "题目不存在")
    q = qmap[qid]
    q["analysis"] = payload.get("analysis", q.get("analysis"))
    q["explanation_source"] = "manual"
    q["explanation_status"] = "已完成"
    q["manual_edited_at"] = str(datetime.now())
    save_exams(exams_data)
    return {"ok": True}


# ---------- ⑱ 后台队列 ----------
@app.post("/api/exam/{exam_id}/queue-generate-all", dependencies=[Depends(require_access)])
def queue_generate_all(exam_id: str, request: Request):
    """把整份试卷需 AI 解析的题目入队"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    # 哪些题需要 AI 生成？paper 和 bank 都空的
    need_ai = [
        q for q in exam["questions"]
        if q.get("explanation_source") not in ("paper", "bank") and not q.get("analysis")
    ]
    # 入队（容忍写入失败：某些环境 data/ 目录只读）
    queue_saved = False
    with _queue_lock:
        queue = {}
        if QUEUE_FILE.exists():
            try:
                queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
            except Exception:
                queue = {}
        queue[exam_id] = {
            "exam_name": exam.get("examName"),
            "total": len(need_ai),
            "completed": 0,
            "status": "生成中" if AI_ENABLED else "AI 未启用",
            "started_at": str(datetime.now()),
            "items": [{"qid": q["questionId"], "status": "waiting"} for q in need_ai],
        }
        try:
            QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
            queue_saved = True
        except (OSError, PermissionError) as e:
            return {"ok": False, "note": f"队列文件写入失败：{str(e)[:120]}", "queued": len(need_ai)}
    # 启动后台线程（单次，不重复启动）
    if AI_ENABLED and queue_saved:
        threading.Thread(target=_run_queue, args=(exam_id,), daemon=True).start()
    return {"ok": True, "queued": len(need_ai)}


def _run_queue(exam_id: str):
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        return
    qmap = {q["questionId"]: q for q in exam["questions"]}
    with _queue_lock:
        queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    for item in queue[exam_id]["items"]:
        qid = item["qid"]
        q = qmap.get(qid)
        if not q:
            continue
        if q.get("explanation_source") in ("paper", "bank") and q.get("analysis"):
            item["status"] = "skipped"
            queue[exam_id]["completed"] += 1
            continue
        item["status"] = "generating"
        try:
            result = ai.generate_analysis(
                q.get("stem", ""),
                q.get("passage", ""),
                q.get("options", []),
                q.get("answer", ""),
            )
            passage = q.get("passage", "") or q.get("stem", "")
            ev = (result.get("evidence_sentence") or "").strip()
            if ev and ev in passage and len(ev) >= 5:
                q["analysis"] = result.get("analysis", "")
                q["evidence_sentence"] = ev
                q["explanation_source"] = "ai"
                q["explanation_status"] = "已完成"
                item["status"] = "done"
                # 顺带写入附加字段
                if result.get("knowledge_points"):
                    q["knowledgePoints"] = result["knowledge_points"]
                if result.get("error_cause"):
                    q["errorCause"] = result["error_cause"]
                if result.get("error_advice"):
                    q["errorAdvice"] = result["error_advice"]
            else:
                q["explanation_status"] = "暂无解析"
                item["status"] = "no_evidence"
        except Exception as e:
            q["explanation_status"] = "失败可重试"
            q["explanation_error"] = str(e)[:200]
            item["status"] = "failed"
        queue[exam_id]["completed"] += 1
        save_exams(exams_data)
        with _queue_lock:
            QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
    queue[exam_id]["status"] = "已完成"
    queue[exam_id]["finished_at"] = str(datetime.now())
    with _queue_lock:
        QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")


@app.get("/api/exam/{exam_id}/queue-status", dependencies=[Depends(require_access)])
def queue_status(exam_id: str):
    if not QUEUE_FILE.exists():
        return {"exists": False, "total": 0, "completed": 0, "status": "无队列"}
    try:
        queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"exists": False, "total": 0, "completed": 0, "status": "无队列"}
    return queue.get(exam_id, {"exists": True, "total": 0, "completed": 0, "status": "无队列"})


@app.post("/api/exam/{exam_id}/queue-cancel", dependencies=[Depends(require_access)])
def queue_cancel(exam_id: str):
    if QUEUE_FILE.exists():
        try:
            queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
            if exam_id in queue:
                queue[exam_id]["status"] = "已中断"
                QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    return {"ok": True}


# ---------- ⑳ 主观题评分要点 + 参考范文 ----------
@app.post("/api/exam/{exam_id}/q/{qid}/generate-writing-scoring", dependencies=[Depends(require_access)])
def generate_writing_scoring(exam_id: str, qid: str):
    """主观题：生成评分要点 + 一篇参考范文（AI 未启用时返回骨架）"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    qmap = {q["questionId"]: q for q in exam["questions"]}
    if qid not in qmap:
        raise HTTPException(404, "题目不存在")
    q = qmap[qid]
    if q.get("module_id") != "writing" and "写作" not in q.get("type", ""):
        return {"ok": False, "note": "仅写作题支持此功能"}
    scoring = q.get("scoring_points")
    reference = q.get("reference_essay")
    if scoring and reference:
        return {
            "ok": True,
            "note": "已有评分要点与参考范文",
            "scoring_points": scoring,
            "reference_essay": reference,
            "source": "paper",
        }
    if not AI_ENABLED:
        return {
            "ok": True,
            "source": "ai",
            "note": "AI 未启用，返回骨架评分要点，实际内容请人工补充",
            "scoring_points": [
                {"point": "内容完整（覆盖题目要点）", "weight": 30},
                {"point": "语言准确（时态/主谓一致/搭配）", "weight": 30},
                {"point": "结构清晰（总分总/过渡词）", "weight": 20},
                {"point": "高级表达（复合句/高级词汇）", "weight": 20},
            ],
            "reference_essay": "（AI 未启用，无参考范文，请人工提供）",
            "essay_label": "AI 参考范文",
        }
    # AI 启用：调 ai.generate_writing_scoring()
    try:
        result = ai.generate_writing_scoring(q.get("stem", ""))
        q["scoring_points"] = result.get("scoring_points", [])
        q["reference_essay"] = result.get("reference_essay", "")
        q["reference_essay_source"] = "ai"
        save_exams(exams_data)
        return {"ok": True, **result}
    except Exception as e:
        return {"ok": False, "note": f"AI 生成失败：{str(e)[:100]}"}


# ---------- 静态资源挂载（必须在最后） ----------

from student import router as student_router  # noqa: E402
from textbooks import router as textbooks_router  # noqa: E402
from teacher import router as teacher_router  # noqa: E402

app.include_router(student_router)
app.include_router(textbooks_router)
app.include_router(teacher_router)


# ---------- 听力模块后端骨架 ----------
# 从 student.py 延迟 import，避免循环（app.py 已在上面 import 过 router）
try:
    from student import _current_student as _student_current  # noqa: E402
except Exception:
    _student_current = None


@app.get("/api/exam/{exam_id}/q/{qid}/plays", dependencies=[Depends(require_access)])
def plays_get(exam_id: str, qid: str, request: Request):
    """查询某题已播放次数和允许次数。

    plays_used 存在 submissions.json 里（按 exam_id + student_id 分组）。
    学生未登录时返回 0，不抛 401（讲评页、教师页也能看）。
    """
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    all_qids = [str(q.get("questionId", "")) for q in exam.get("questions", [])]
    if qid not in all_qids:
        raise HTTPException(404, "题目不存在")

    student_id = None
    if _student_current is not None:
        try:
            student_id = _student_current(request).get("sid")
        except Exception:
            student_id = None

    played = 0
    subs_path = DATA / "submissions.json"
    if student_id and subs_path.exists():
        try:
            subs = json.loads(subs_path.read_text(encoding="utf-8"))
        except Exception:
            subs = {}
        key = f"{exam_id}_{student_id}"
        sub = subs.get(key) or {}
        played = (sub.get("plays_used") or {}).get(qid, 0)

    question = next(q for q in exam["questions"] if str(q.get("questionId", "")) == qid)
    audio_cfg = question.get("audio") or {}
    allowed = audio_cfg.get("plays_allowed", 3)
    # 返回给前端的 audio 字段附加 plays_used，方便渲染
    audio_out = dict(audio_cfg)
    audio_out["plays_used"] = played
    audio_out["plays_allowed"] = allowed
    return {"played": played, "allowed": allowed, "audio": audio_out}


@app.post("/api/exam/{exam_id}/q/{qid}/plays", dependencies=[Depends(require_access)])
async def plays_inc(exam_id: str, qid: str, request: Request):
    """播放一次计数 +1。仅限已登录学生。"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    if _student_current is None:
        raise HTTPException(500, "学生鉴权模块未加载")
    try:
        student_id = _student_current(request).get("sid")
    except Exception:
        raise HTTPException(401, "未登录")
    if not student_id:
        raise HTTPException(401, "未登录")

    subs_path = DATA / "submissions.json"
    if subs_path.exists():
        try:
            subs = json.loads(subs_path.read_text(encoding="utf-8"))
        except Exception:
            subs = {}
    else:
        subs = {}
    key = f"{exam_id}_{student_id}"
    sub = subs.setdefault(key, {"answers": {}, "plays_used": {}, "audio_segments_played": {}})
    sub["plays_used"] = sub.get("plays_used") or {}
    sub["audio_segments_played"] = sub.get("audio_segments_played") or {}
    sub["plays_used"][qid] = sub["plays_used"].get(qid, 0) + 1
    try:
        subs_path.write_text(json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        raise HTTPException(500, f"保存失败: {e}")
    return {"ok": True, "played": sub["plays_used"][qid]}


@app.post("/api/exam/{exam_id}/q/{qid}/speaking-submit", dependencies=[Depends(require_access)])
async def listening_speaking_submit(exam_id: str, qid: str, request: Request):
    """听说"说"环节评分——规则版，不依赖 AI。

    三项指标：完整度（关键词命中率）、流利度（wpm 简化）、准确度（SequenceMatcher 相似度）。
    无 AI 配置也能跑，始终返回 HTTP 200 + 评分 JSON。
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    import difflib
    import re as _re

    transcript = str(body.get("transcript") or "").strip()
    expected = str(body.get("expected") or body.get("reference_answer") or "").strip()
    duration_sec = float(body.get("duration_sec") or body.get("duration_seconds") or 10)

    if not transcript or not expected:
        empty_metrics = {
            "completeness": {"score": 0, "grade": "待努力", "label": "完整度"},
            "fluency": {"score": 0, "grade": "待努力", "label": "流利度"},
            "accuracy": {"score": 0, "grade": "待努力", "label": "准确度"},
        }
        return {"ok": True, "metrics": empty_metrics, "feedback": "请先录音并提交", "note": "三项进度条，不给总分"}

    # 完整度：expected 里的实词在 transcript 里的命中率
    expected_words = set(_re.findall(r"[a-zA-Z]+", expected.lower()))
    transcript_words = set(_re.findall(r"[a-zA-Z]+", transcript.lower()))
    content_words = {w for w in expected_words if len(w) > 3} or expected_words
    hit = content_words & transcript_words
    completeness = round(len(hit) / max(len(content_words), 1) * 100, 1)

    # 流利度：按词数 / 时长估算（简化版）
    word_count = len(_re.findall(r"[a-zA-Z]+", transcript))
    duration = max(duration_sec, 1)
    fluency_raw = (word_count / duration) * 10  # 归一化，约 30 词 / 30 秒 → 100
    fluency = round(min(100, fluency_raw), 1)

    # 准确度：编辑距离相似度
    accuracy = round(difflib.SequenceMatcher(None, expected.lower(), transcript.lower()).ratio() * 100, 1)

    def grade(v: float) -> str:
        if v >= 85:
            return "优秀"
        if v >= 70:
            return "良好"
        if v >= 55:
            return "合格"
        return "待努力"

    metrics = {
        "completeness": {"score": completeness, "grade": grade(completeness), "label": "完整度"},
        "fluency": {"score": fluency, "grade": grade(fluency), "label": "流利度"},
        "accuracy": {"score": accuracy, "grade": grade(accuracy), "label": "准确度"},
    }
    feedback = (
        f"完整度 {completeness:.0f}%（{grade(completeness)}） · "
        f"流利度 {fluency:.0f}%（{grade(fluency)}） · "
        f"准确度 {accuracy:.0f}%（{grade(accuracy)}）"
    )
    return {"ok": True, "metrics": metrics, "feedback": feedback, "note": "三项进度条，不给总分"}


@app.post("/api/exam/{exam_id}/q/{qid}/segment-played", dependencies=[Depends(require_access)])
async def segment_played(exam_id: str, qid: str, request: Request):
    """记录学生播放的音频段（多段听力逐段计数）。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    seg_idx = body.get("seg_idx", 0)

    if _student_current is None:
        raise HTTPException(500, "学生鉴权模块未加载")
    try:
        student_id = _student_current(request).get("sid")
    except Exception:
        raise HTTPException(401, "未登录")
    if not student_id:
        raise HTTPException(401, "未登录")

    subs_path = DATA / "submissions.json"
    if subs_path.exists():
        try:
            subs = json.loads(subs_path.read_text(encoding="utf-8"))
        except Exception:
            subs = {}
    else:
        subs = {}
    key = f"{exam_id}_{student_id}"
    sub = subs.setdefault(key, {"audio_segments_played": {}})
    sub["audio_segments_played"] = sub.get("audio_segments_played") or {}
    seg_key = f"{qid}_{seg_idx}"
    sub["audio_segments_played"][seg_key] = True
    try:
        subs_path.write_text(json.dumps(subs, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        raise HTTPException(500, f"保存失败: {e}")
    return {"ok": True}


@app.get("/api/exam/{exam_id}/review/listening", dependencies=[Depends(require_access)])
def review_listening(exam_id: str, request: Request):
    """讲评页辅助：返回带听力渲染数据的试卷视图。"""
    exams_data = exams()
    exam = exams_data.get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    questions = exam.get("questions", [])
    listening_qs = [
        q for q in questions
        if q.get("module_id") == "listening" or q.get("audio")
    ]
    return {
        "exam_name": exam.get("examName"),
        "stage": exam.get("stage", "junior"),
        "listening_enabled": exam.get("listening_enabled", True),
        "listening_count": len(listening_qs),
        "questions": listening_qs,
        "has_profiles": (DATA / "profiles.json").exists(),
    }


# --- 中间件：路由层鉴权 ---
_PUBLIC_PATHS = {
    "/login.html", "/favicon.ico",
    "/api/teacher/config", "/api/student/register/config", "/api/classes/public",
    "/api/teacher/login", "/api/teacher/register", "/api/student/login",
    "/api/student/register",
}
_TEACHER_HTML_PATHS = {"/upload.html", "/review.html", "/students_admin.html",
                       "/textbooks.html", "/settings.html", "/index.html"}
# 公开的 HTML 页面（讲评查看不需要登录）
_PUBLIC_HTML_PATHS = {"/upload.html", "/review.html", "/settings.html", "/index.html"}
_STUDENT_HTML_PATHS = {"/student.html"}


def _has_teacher(request: Request) -> bool:
    tok = request.cookies.get("wb_teacher", "")
    if not tok:
        return False
    # 复用 teacher._read_token 的真实 HMAC 校验逻辑
    try:
        from teacher import _read_token as _teacher_read  # noqa: E402
        return _teacher_read(tok) is not None
    except Exception:
        return False


def _has_student(request: Request) -> bool:
    tok = request.cookies.get("wb_student", "")
    if not tok:
        return False
    try:
        from student import _read_token as _student_read  # noqa: E402
        return _student_read(tok) is not None
    except Exception:
        return False


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    # 🔧 调试：给 upload/review 加 header 看走了哪个分支
    resp = await call_next(request)
    if path == "/upload.html" or path.startswith("/review.html"):
        resp.headers["X-Debug-Path"] = path
        resp.headers["X-Debug-InPublicHTML"] = str(path in _PUBLIC_HTML_PATHS)
    return resp

# 原 auth middleware 已暂时禁用（公开访问模式）
@app.middleware("http")
async def auth_skipped(request: Request, call_next):
    return await call_next(request)


# --- 显式路由替代 mount ---

@app.get("/uploads/imgs/{fname}")
def serve_upload_img(fname: str):
    """题目局部裁剪图（扫描件配图兜底）。只取文件名，禁止目录穿越。"""
    safe = Path(fname).name
    # 兼容历史双 examId 前缀：A_A_qN.png -> A_qN.png
    m = re.match(r"^([0-9a-f]{32})_\1_(q\d+\.png)$", safe)
    if m:
        safe = f"{m.group(1)}_{m.group(2)}"
    p = UPLOADS / "imgs" / safe
    if not p.exists() or not p.is_file():
        raise HTTPException(404, "图片不存在")
    return FileResponse(str(p))


@app.get("/")
def root(request: Request):
    return FileResponse(str(STATIC / "login.html"))


@app.get("/teacher/home")
def teacher_home(request: Request):
    return FileResponse(str(STATIC / "index.html"))


@app.get("/student/home")
def student_home(request: Request):
    return FileResponse(str(STATIC / "student_home.html"))


@app.exception_handler(404)
async def not_found_fallback(request: Request, exc):
    """如果路径在 STATIC 目录下有同名 html 文件，返回它（兼容旧路径 login.html/upload.html 等）"""
    p = request.url.path.lstrip("/")
    # 防止无限循环 / FileResponse 404 又进 handler
    if p.startswith("static") or p.startswith("api"):
        from fastapi.responses import HTMLResponse
        return HTMLResponse("404 Not Found", status_code=404)
    candidate = STATIC / p
    if candidate.exists() and candidate.is_file():
        return FileResponse(str(candidate))
    # 尝试补 .html
    candidate2 = STATIC / f"{p}.html"
    if candidate2.exists() and candidate2.is_file():
        return FileResponse(str(candidate2))
    from fastapi.responses import HTMLResponse
    return HTMLResponse("404 Not Found", status_code=404)


# --- 静态资源 mount（仅保留这一行） ---
app.mount("/static", NoCacheStaticFiles(directory=str(STATIC)), name="assets")


if __name__ == "__main__":
    # 部署环境通过 PORT 环境变量指定端口，且必须监听 0.0.0.0
    import os

    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
