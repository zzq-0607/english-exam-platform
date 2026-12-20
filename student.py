"""学生端：账号登录、在线作答、答案闸门、重做，以及教师侧的账号与学情管理。

设计要点（这一层的存在理由）：

1. **答案物理隔离**。作答阶段服务端返回的题目对象里不含 answer / analysis /
   evidence 等任何字段，不是前端藏起来。学生按 F12 也拿不到。
2. **作答独立存储**。app.py 原来的 /grade 把 studentAnswer 直接写在题目对象上，
   一份试卷只能存一份作答，第二个学生会覆盖第一个。这里改成 submissions 独立表，
   一个学生一份卷子可以有多条记录（重做）。
3. **答案在提交后才给**。POST submit 的返回体里才带答案与解析。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import ast
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

ROOT = Path(__file__).parent
_RENDER_VOLUME = os.environ.get("RENDER_VOLUME", "")
if _RENDER_VOLUME:
    DATA = Path(_RENDER_VOLUME)
else:
    DATA = Path(os.environ.get("EE_DATA_DIR", str(ROOT / "data")))
EXAMS_FILE = DATA / "exams.json"
EXAMS_DB = DATA / "exams.db"
STUDENTS_FILE = DATA / "students.json"
SUBMISSIONS_FILE = DATA / "submissions.json"
SETTINGS_FILE = DATA / "settings.json"

router = APIRouter()

# 作答阶段必须从返回体里剔除的字段：任何一个漏掉，答案闸门就形同虚设
HIDDEN_IN_ANSWER = {
    "answer", "answerSource", "analysis", "evidence", "confidence",
    "knowledgePoints", "errorCause", "errorAdvice", "variant", "gist",
    "longSentence", "referenceTranslation", "referenceEssay", "transcript",
    "vocab", "studentAnswer", "isCorrect",
}

TYPE_LABEL = {
    "listening": "听力", "reading": "阅读", "cloze": "完形",
    "fill": "语法填空", "seven_choose_five": "七选五", "writing": "写作",
    "choice": "单选", "tf": "判断", "choice_image": "图片选择",
}
SUBJECTIVE = {"writing"}


# ---------- 持久化 ----------
def _load(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _exams() -> dict:
    """取卷：优先数据库（与讲评端同源），旧 json 文件兜底。"""
    try:
        import db as _db
        rows = _db.get_db().query(
            "SELECT exam_id, data FROM exams ORDER BY updated_at DESC"
        )
        return {r["exam_id"]: json.loads(r["data"]) for r in rows}
    except Exception:
        pass
    return _load(EXAMS_FILE, {})


def _students() -> dict:
    d = _load(STUDENTS_FILE, {"students": {}})
    d.setdefault("students", {})
    return d


def _submissions() -> dict:
    d = _load(SUBMISSIONS_FILE, {"submissions": {}})
    d.setdefault("submissions", {})
    return d


def _classes() -> dict:
    d = _load(DATA / "classes.json", {"classes": {}})
    d.setdefault("classes", {})
    return d


def _class_of(cid: str) -> dict:
    return _classes()["classes"].get(cid, {})


def _scope(request: Request):
    """教师可管理的班级集合；None = 旧版管理员可管理全部。"""
    import teacher as teacher_mod
    return teacher_mod.teacher_scope(request)


def _secret() -> str:
    s = _load(SETTINGS_FILE, {})
    return str(s.get("_secret") or "wb-student-fallback-secret")


def _student_cfg() -> dict:
    """学生端注册配置。默认开放，班级码默认为空（不设门槛）。"""
    cfg = (_load(SETTINGS_FILE, {}).get("student") or {})
    return {
        "allowSelfRegister": bool(cfg.get("allowSelfRegister", True)),
        "classCode": str(cfg.get("classCode") or ""),
    }


def _save_student_cfg(cfg: dict):
    data = _load(SETTINGS_FILE, {})
    old = data.get("student") or {}
    old["allowSelfRegister"] = bool(cfg.get("allowSelfRegister", True))
    old["classCode"] = str(cfg.get("classCode") or "").strip()
    data["student"] = old
    _save(SETTINGS_FILE, data)


# ---------- 密码与票据 ----------
def _hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()


def _sign(payload: str) -> str:
    return hmac.new(
        _secret().encode("utf-8"), ("student:" + payload).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:40]


def _issue_token(sid: str) -> str:
    exp = str(int(time.time()) + 7 * 86400)
    payload = f"{sid}.{exp}"
    return f"{payload}.{_sign(payload)}"


def _read_token(tok: str) -> str | None:
    if not tok or tok.count(".") != 2:
        return None
    sid, exp, sig = tok.split(".")
    if not hmac.compare_digest(sig, _sign(f"{sid}.{exp}")):
        return None
    try:
        if time.time() > int(exp):
            return None
    except ValueError:
        return None
    return sid


def _current_student(request: Request) -> dict:
    sid = _read_token(request.cookies.get("wb_student", ""))
    if sid:
        stu = _students()["students"].get(sid)
        if stu and stu.get("active", True):
            return stu
    # 公开访问模式：无有效登录态时自动以游客身份进入，不强制注册登录
    return {"sid": "guest", "name": "游客", "username": "guest",
            "className": "", "active": True}


def _require_access(request: Request):
    """与 app.require_access 同规则，独立实现以避开循环导入。"""
    acc = _load(SETTINGS_FILE, {}).get("access", {})
    if not acc.get("enabled"):
        return
    tok = request.cookies.get("wb_access", "")
    if not tok or "." not in tok:
        raise HTTPException(401, "需要访问码")
    ts, sig = tok.split(".", 1)
    try:
        if time.time() - int(ts) > 7 * 86400:
            raise HTTPException(401, "需要访问码")
    except ValueError:
        raise HTTPException(401, "需要访问码")
    expect = hmac.new(
        _secret().encode("utf-8"), ts.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]
    if not hmac.compare_digest(sig, expect):
        raise HTTPException(401, "需要访问码")


# ---------- 题目整形 ----------
def _parse_options(raw) -> list[dict]:
    """options 在数据里是字符串形式的 list，也可能是真 list。"""
    items = raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            items = json.loads(s.replace("'", '"'))
        except Exception:
            items = re.findall(r"[A-G][.、．]\s*[^\[\]',]+", s)
    out = []
    for i, opt in enumerate(items or []):
        t = str(opt).strip().strip("'\"")
        m = re.match(r"^([A-GT])\s*[.、．:：]\s*(.+)$", t)
        if m:
            out.append({"key": m.group(1), "text": m.group(2).strip()})
        else:
            out.append({"key": "ABCDEFG"[i] if i < 7 else str(i + 1), "text": t})
    return out


def _clean_text(v) -> str:
    """把 None / "None" / "null" 这类脏值归一为空串。"""
    s = str(v or "").strip()
    if s.lower() in ("none", "null", "nil", "n/a", "na", "undefined"):
        return ""
    return s


def _clean_long(v) -> str:
    """长难句字段可能存成 {'structure':..., 'translation':...} 的字典串，拆开展示。"""
    s = _clean_text(v)
    if not s:
        return ""
    if s.startswith("{"):
        try:
            d = ast.literal_eval(s)
            if isinstance(d, dict):
                parts = [str(d.get(k) or "").strip()
                         for k in ("structure", "translation") if str(d.get(k) or "").strip()]
                if parts:
                    return " ｜ ".join(parts)
        except Exception:
            pass
    return s


def _img_list(v) -> list[str]:
    """图片字段兼容字符串 list 与真 list，剔空项。"""
    if not v:
        return []
    if isinstance(v, str):
        try:
            v = json.loads(v.replace("'", '"'))
        except Exception:
            return []
    if not isinstance(v, list):
        return []
    return [str(x) for x in v if str(x).strip()]


def _public_question(q: dict, with_answer: bool) -> dict:
    base = {
        "questionId": str(q.get("questionId", "")),
        "type": q.get("type", ""),
        "typeLabel": TYPE_LABEL.get(q.get("type", ""), q.get("type", "")),
        "stem": _clean_text(q.get("stem")),
        "options": _parse_options(q.get("options")),
        "optionImages": _img_list(q.get("optionImages")),
        "images": _img_list(q.get("images")),
        "passage": _clean_text(q.get("passage")),
    }
    if with_answer:
        for k in ("answer", "analysis", "evidence", "gist",
                  "knowledgePoints", "errorCause", "errorAdvice", "variant",
                  "referenceTranslation", "referenceEssay", "transcript", "dialogue", "vocab"):
            base[k] = _clean_text(q.get(k))
        base["longSentence"] = _clean_long(q.get("longSentence"))
    return base


def _norm(v) -> str:
    s = str(v or "").strip().upper()
    s = s.replace("．", ".").replace("，", ",").replace("；", ";")
    s = re.sub(r"\s+", " ", s)
    return s


def _answer_ok(student: str, correct: str) -> bool:
    s, c = _norm(student), _norm(correct)
    if not s or not c:
        return False
    if s == c:
        return True
    # 填空/短答：正确答案可能写成 "to go / going"，学生命中任一即可
    variants = [v.strip() for v in re.split(r"[/;；、,，]", c) if v.strip()]
    if variants and s in variants:
        return True
    # 选择题只取首字母比较（学生可能传 "C. xxx"）；判断题 T/F 同理
    ms, mc = re.match(r"^[A-GT]", s), re.match(r"^[A-GT]", c)
    if ms and mc:
        return ms.group(0) == mc.group(0)
    return False


def _objective_questions(exam: dict) -> list[dict]:
    return [q for q in exam.get("questions", []) if q.get("type") not in SUBJECTIVE]


def _my_submissions(sid: str, exam_id: str | None = None) -> list[dict]:
    subs = [s for s in _submissions()["submissions"].values() if s.get("sid") == sid]
    if exam_id:
        subs = [s for s in subs if s.get("examId") == exam_id]
    return sorted(subs, key=lambda s: s.get("submittedAt", ""))


# ---------- 学生端：登录 ----------
@router.post("/api/student/login")
async def student_login(request: Request, response: Response):
    p = await request.json()
    username = str(p.get("username", "")).strip()
    password = str(p.get("password", ""))
    if not username or not password:
        raise HTTPException(400, "请填写账号和密码")
    store = _students()["students"]
    hit = next((s for s in store.values() if s.get("username") == username), None)
    if not hit:
        raise HTTPException(401, "账号或密码不正确")
    if not hit.get("active", True):
        raise HTTPException(403, "账号已停用，请联系老师")
    if not hmac.compare_digest(_hash_pw(password, hit["salt"]), hit["pwHash"]):
        raise HTTPException(401, "账号或密码不正确")
    response.set_cookie("wb_student", _issue_token(hit["sid"]),
                        max_age=7 * 86400, httponly=True, samesite="lax")
    return {"ok": True, "student": {"sid": hit["sid"], "name": hit.get("name"),
                                    "username": hit.get("username"),
                                    "className": hit.get("className", "")}}


@router.get("/api/student/register/config")
def student_register_config():
    """登录页据此决定是否显示注册入口与班级码输入框，不暴露班级码明文。"""
    cfg = _student_cfg()
    return {"allowed": cfg["allowSelfRegister"], "needClassCode": bool(cfg["classCode"])}


@router.post("/api/student/register")
async def student_register(request: Request, response: Response):
    """自助注册：姓名 + 学号 + 自设密码；教师可设班级码限制进入。"""
    cfg = _student_cfg()
    if not cfg["allowSelfRegister"]:
        raise HTTPException(403, "老师已关闭自助注册，请联系老师建号")
    p = await request.json()
    name = str(p.get("name", "")).strip()
    username = str(p.get("username", "")).strip()
    class_name = str(p.get("className", "")).strip()
    password = str(p.get("password", ""))
    confirm = str(p.get("confirm", ""))
    class_id = str(p.get("classId", "")).strip()
    class_code = str(p.get("classCode", "")).strip().upper()

    if not name:
        raise HTTPException(400, "请填写姓名")
    if len(name) > 40:
        raise HTTPException(400, "姓名不能超过 40 个字")
    if not username:
        raise HTTPException(400, "请填写学号 / 账号")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{4,32}", username):
        raise HTTPException(400, "学号 / 账号需为 4–32 位字母、数字或 _ . -")
    if len(password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    if password != confirm:
        raise HTTPException(400, "两次输入的密码不一致")
    cls = None
    if class_id:
        cls = _class_of(class_id)
        if not cls:
            raise HTTPException(404, "所选班级不存在，请刷新页面重新选择")
        if cls.get("joinCode") and not hmac.compare_digest(class_code, str(cls["joinCode"]).upper()):
            raise HTTPException(403, "班级码不正确，请向该班老师索取")
        class_name = cls.get("name", class_name)
    elif cfg["classCode"] and not hmac.compare_digest(class_code, cfg["classCode"]):
        # 兼容旧的全局班级码模式
        raise HTTPException(403, "班级码不正确，请向老师索取")

    data = _students()
    store = data["students"]
    if any(s.get("username") == username for s in store.values()):
        raise HTTPException(409, "该学号已注册，直接登录即可；忘记密码请找老师重置")

    salt = secrets.token_hex(16)
    sid = "stu_" + secrets.token_hex(6)
    rec = {
        "sid": sid, "name": name, "username": username, "className": class_name,
        "classId": class_id, "teacherId": cls.get("teacherId", "") if cls else "",
        "salt": salt, "pwHash": _hash_pw(password, salt),
        "active": True, "source": "self",
        "createdAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    store[sid] = rec
    _save(STUDENTS_FILE, data)
    response.set_cookie("wb_student", _issue_token(sid),
                        max_age=7 * 86400, httponly=True, samesite="lax")
    return {"ok": True, "student": {k: rec[k] for k in ("sid", "name", "username", "className")}}


@router.post("/api/student/logout")
def student_logout(response: Response):
    response.delete_cookie("wb_student")
    response.delete_cookie("wb_access")
    return {"ok": True}


@router.get("/api/student/me")
def student_me(request: Request):
    stu = _current_student(request)
    return {"sid": stu["sid"], "name": stu.get("name"), "username": stu.get("username"),
            "className": stu.get("className", "")}


@router.post("/api/student/password")
async def student_change_password(request: Request):
    stu = _current_student(request)
    p = await request.json()
    old, new = str(p.get("old", "")), str(p.get("new", ""))
    if len(new) < 6:
        raise HTTPException(400, "新密码至少 6 位")
    data = _students()
    rec = data["students"][stu["sid"]]
    if not hmac.compare_digest(_hash_pw(old, rec["salt"]), rec["pwHash"]):
        raise HTTPException(403, "原密码不正确")
    rec["salt"] = secrets.token_hex(16)
    rec["pwHash"] = _hash_pw(new, rec["salt"])
    _save(STUDENTS_FILE, data)
    return {"ok": True}


# ---------- 学生端：试卷与作答 ----------
@router.get("/api/student/exams")
def student_exams(request: Request):
    stu = _current_student(request)
    mine = _my_submissions(stu["sid"])
    out = []
    for _key, e in _exams().items():
        qs = _objective_questions(e)
        attempt = [s for s in mine if s.get("examId") == _key]
        best = max((s.get("correct", 0) for s in attempt), default=0)
        out.append({
            "examId": _key,
            "examName": e.get("examName", ""),
            "questionCount": len(qs),
            "attempts": len(attempt),
            "bestCorrect": best,
            "lastAt": attempt[-1].get("submittedAt") if attempt else "",
        })
    out.sort(key=lambda x: x.get("lastAt") or "", reverse=True)
    return {"exams": out}


@router.get("/api/student/exam/{exam_id}")
def student_exam(exam_id: str, request: Request, mode: str = "answer"):
    """mode=answer 不给答案；mode=review 仅在该生已提交过时给答案。"""
    stu = _current_student(request)
    exam = _exams().get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")

    subs = _my_submissions(stu["sid"], exam_id)
    unlocked = len(subs) > 0
    with_answer = (mode == "review") and unlocked
    if mode == "review" and not unlocked:
        raise HTTPException(403, "本次作答尚未提交，暂不能查看答案")

    qs = list(exam.get("questions", []))
    return {
        "examId": exam_id,
        "examName": exam.get("examName", ""),
        "mode": "review" if with_answer else "answer",
        "answerUnlocked": unlocked,
        "attempts": len(subs),
        "questions": [_public_question(q, with_answer) for q in qs],
        "lastSubmission": ({"submissionId": subs[-1]["submissionId"],
                            "correct": subs[-1].get("correct", 0),
                            "total": subs[-1].get("total", 0),
                            "attempt": subs[-1].get("attempt", 1)}
                           if subs else None),
    }


@router.post("/api/student/exam/{exam_id}/submit")
async def student_submit(exam_id: str, request: Request):
    stu = _current_student(request)
    exam = _exams().get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    p = await request.json()
    answers = p.get("answers", {}) or {}
    seconds = int(p.get("seconds", 0) or 0)

    # 前端新增时间字段（指令六 ⑭⑮⑯）
    start_at = p.get("start_at")
    submit_at_client = p.get("submit_at")
    elapsed = p.get("elapsed")
    timeout_flag = bool(p.get("timeout", False))

    obj = _objective_questions(exam)
    # 参考答案缺失的题不计入判分（源数据解析漏答案），避免拉低正确率、误判学生
    graded = [q for q in obj if str(q.get("answer", "") or "").strip()]
    correct = 0
    for q in graded:
        qid = str(q.get("questionId"))
        if _answer_ok(answers.get(qid, ""), q.get("answer", "")):
            correct += 1

    store = _submissions()
    prev = _my_submissions(stu["sid"], exam_id)
    rec = {
        "submissionId": "sub_" + secrets.token_hex(8),
        "examId": exam_id,
        "examName": exam.get("examName", ""),
        "sid": stu["sid"],
        "name": stu.get("name", ""),
        "username": stu.get("username", ""),
        "className": stu.get("className", ""),
        "attempt": len(prev) + 1,
        "answers": {str(k): str(v) for k, v in answers.items()},
        "correct": correct,
        "total": len(graded),
        "answered": sum(1 for q in obj if str(answers.get(str(q.get("questionId")), "")).strip()),
        "seconds": seconds,
        "submittedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        # 新增时间追踪字段
        "start_at": start_at,
        "submit_at_client": submit_at_client,
        "elapsed": int(elapsed) if elapsed else None,
        "timeout": timeout_flag,
    }
    store["submissions"][rec["submissionId"]] = rec
    _save(SUBMISSIONS_FILE, store)

    # 提交之后才把答案与解析一并返回 —— 这就是「做完再出答案」
    return {
        "ok": True,
        "submission": {k: rec[k] for k in ("submissionId", "examId", "attempt", "correct", "total",
                                           "answered", "seconds", "submittedAt",
                                           "start_at", "elapsed", "timeout")},
        "questions": [_public_question(q, True) for q in exam.get("questions", [])],
        "answers": rec["answers"],
    }


@router.get("/api/student/exam/{exam_id}/result")
def student_result(exam_id: str, request: Request, attempt: int = 0):
    stu = _current_student(request)
    exam = _exams().get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    subs = _my_submissions(stu["sid"], exam_id)
    if not subs:
        raise HTTPException(404, "还没有提交过这份试卷")
    rec = subs[-1] if not attempt else next(
        (s for s in subs if int(s.get("attempt", 0)) == attempt), subs[-1])
    return {
        "submission": rec,
        "questions": [_public_question(q, True) for q in exam.get("questions", [])],
        "history": [{"attempt": s.get("attempt"), "correct": s.get("correct"),
                     "total": s.get("total"), "submittedAt": s.get("submittedAt"),
                     "seconds": s.get("seconds")} for s in subs],
    }


@router.get("/api/student/history")
def student_history(request: Request):
    stu = _current_student(request)
    subs = _my_submissions(stu["sid"])
    return {"items": sorted(
        [{"examId": s["examId"], "examName": s.get("examName"), "attempt": s.get("attempt"),
          "correct": s.get("correct"), "total": s.get("total"),
          "submittedAt": s.get("submittedAt"), "seconds": s.get("seconds")} for s in subs],
        key=lambda x: x.get("submittedAt", ""), reverse=True)}


@router.get("/api/student/exam/{exam_id}/audio/{qid}")
def student_audio(exam_id: str, qid: str, request: Request):
    """听力音频：服务端用原文合成 mp3，只回音频不回文本。"""
    _current_student(request)
    exam = _exams().get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    q = next((x for x in exam.get("questions", [])
              if str(x.get("questionId")) == str(qid)), None)
    if not q:
        raise HTTPException(404, "题目不存在")
    text = _clean_text(q.get("dialogue")) or _clean_text(q.get("transcript"))
    if not text:
        # 仍无内容：只念题干问题作中性兜底，绝不拼答案字母或选项（保持答案隔离）
        text = _clean_text(q.get("stem"))
    if not text:
        raise HTTPException(404, "本题没有可朗读内容")
    from parsers import tts as tts_mod
    # 按发言轮次逐句合成，M:/W: 分别走男/女声音色，避免整段一个声
    parts: list[bytes] = []
    for sent in tts_mod.split_sentences(text):
        g = tts_mod.detect_gender(sent)
        data = tts_mod.synth_text(sent, "en-US", gender=g)
        if data:
            parts.append(data)
    if not parts:
        raise HTTPException(503, "语音合成暂不可用")
    data = b"".join(parts)
    return Response(content=data, media_type="audio/mpeg",
                    headers={"Cache-Control": "public, max-age=604800"})


# ---------- 教师端：学生账号管理 ----------
@router.get("/api/admin/students/config")
def admin_students_config(request: Request):
    _scope(request)
    return _student_cfg()


@router.put("/api/admin/students/config")
async def admin_update_students_config(request: Request):
    _scope(request)
    p = await request.json()
    if "classCode" in p and len(str(p.get("classCode") or "")) > 32:
        raise HTTPException(400, "班级码不能超过 32 位")
    cfg = {
        "allowSelfRegister": bool(p.get("allowSelfRegister", True)),
        "classCode": str(p.get("classCode") or ""),
    }
    _save_student_cfg(cfg)
    return cfg


@router.get("/api/admin/students")
def admin_list_students(request: Request):
    scope = _scope(request)
    store = _students()["students"]
    subs = _submissions()["submissions"].values()
    rows = []
    for s in store.values():
        if scope is not None and s.get("classId") not in scope:
            continue
        mine = [x for x in subs if x.get("sid") == s["sid"]]
        rows.append({
            "sid": s["sid"], "name": s.get("name"), "username": s.get("username"),
            "className": s.get("className", ""), "classId": s.get("classId", ""),
            "active": s.get("active", True),
            "source": s.get("source", "teacher"),
            "createdAt": s.get("createdAt", ""),
            "attempts": len(mine),
            "lastAt": max((x.get("submittedAt", "") for x in mine), default=""),
        })
    rows.sort(key=lambda x: (x.get("className") or "", x.get("username") or ""))
    return {"students": rows}


@router.post("/api/admin/students")
async def admin_create_students(request: Request):
    """单个或批量建号，直接拉进指定班级（默认该教师第一个班）。"""
    scope = _scope(request)
    p = await request.json()
    data = _students()
    store = data["students"]
    used = {s.get("username") for s in store.values()}
    created, skipped = [], []

    # 目标班级：必须在自己可管理范围内
    target_id = str(p.get("classId", "")).strip()
    if target_id and scope is not None and target_id not in scope:
        raise HTTPException(403, "不能把学生拉进别人的班级")
    if not target_id and scope:
        target_id = sorted(scope)[0]
    target = _class_of(target_id) if target_id else {}
    class_name = target.get("name", "")

    def add(name: str, username: str, cls: str, password: str | None):
        username = username.strip()
        if not username:
            return
        if username in used:
            skipped.append({"username": username, "reason": "账号已存在"})
            return
        pw = password or (username[-6:] if len(username) >= 6 else "123456")
        salt = secrets.token_hex(16)
        sid = "stu_" + secrets.token_hex(6)
        store[sid] = {
            "sid": sid, "name": name.strip() or username, "username": username,
            "className": class_name or cls.strip(), "classId": target_id,
            "teacherId": target.get("teacherId", ""),
            "salt": salt, "pwHash": _hash_pw(pw, salt),
            "active": True, "source": "teacher",
            "createdAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        used.add(username)
        created.append({"username": username, "name": store[sid]["name"], "initPassword": pw})

    if p.get("items"):
        for it in p["items"]:
            add(str(it.get("name", "")), str(it.get("username", "")),
                str(it.get("className", "")), it.get("password"))
    else:
        add(str(p.get("name", "")), str(p.get("username", "")),
            str(p.get("className", "")), p.get("password"))

    _save(STUDENTS_FILE, data)
    return {"created": created, "skipped": skipped, "classId": target_id, "className": class_name}


@router.post("/api/admin/students/{sid}/reset")
async def admin_reset_password(sid: str, request: Request):
    scope = _scope(request)
    p = await request.json()
    data = _students()
    rec = data["students"].get(sid)
    if not rec:
        raise HTTPException(404, "学生不存在")
    if scope is not None and rec.get("classId") not in scope:
        raise HTTPException(403, "不能管理其他班的学生")
    pw = str(p.get("password") or "").strip() or rec["username"][-6:]
    rec["salt"] = secrets.token_hex(16)
    rec["pwHash"] = _hash_pw(pw, rec["salt"])
    _save(STUDENTS_FILE, data)
    return {"ok": True, "initPassword": pw}


@router.post("/api/admin/students/{sid}/toggle")
async def admin_toggle_student(sid: str, request: Request):
    scope = _scope(request)
    data = _students()
    rec = data["students"].get(sid)
    if not rec:
        raise HTTPException(404, "学生不存在")
    if scope is not None and rec.get("classId") not in scope:
        raise HTTPException(403, "不能管理其他班的学生")
    rec["active"] = not rec.get("active", True)
    _save(STUDENTS_FILE, data)
    return {"ok": True, "active": rec["active"]}


@router.delete("/api/admin/students/{sid}")
def admin_delete_student(sid: str, request: Request):
    scope = _scope(request)
    data = _students()
    if sid not in data["students"]:
        raise HTTPException(404, "学生不存在")
    if scope is not None and data["students"][sid].get("classId") not in scope:
        raise HTTPException(403, "不能管理其他班的学生")
    data["students"].pop(sid)
    _save(STUDENTS_FILE, data)
    return {"ok": True}


@router.post("/api/admin/students/{sid}/join-class")
async def admin_join_class(sid: str, request: Request):
    """把已有学生拉进自己管理的班级（未分班、自助注册的学生也能收编）。"""
    scope = _scope(request)
    p = await request.json()
    cid = str(p.get("classId", "")).strip()
    if not cid:
        raise HTTPException(400, "请选择班级")
    if scope is not None and cid not in scope:
        raise HTTPException(403, "不能把学生拉进别人的班级")
    cls = _class_of(cid)
    if not cls:
        raise HTTPException(404, "班级不存在")
    data = _students()
    rec = data["students"].get(sid)
    if not rec:
        raise HTTPException(404, "学生不存在")
    if rec.get("classId") and scope is not None and rec.get("classId") not in scope:
        raise HTTPException(403, "该学生属于其他老师的班级")
    rec["classId"] = cid
    rec["className"] = cls.get("name", "")
    rec["teacherId"] = cls.get("teacherId", "")
    _save(STUDENTS_FILE, data)
    return {"ok": True, "classId": cid, "className": cls.get("name", "")}


@router.get("/api/admin/unassigned-students")
def admin_unassigned_students(request: Request):
    """列出未分班学生，供教师收编。"""
    _scope(request)
    return {"students": [
        {"sid": s["sid"], "name": s.get("name"), "username": s.get("username"),
         "source": s.get("source", "teacher"), "createdAt": s.get("createdAt", "")}
        for s in _students()["students"].values() if not s.get("classId")
    ]}


@router.get("/api/admin/exam/{exam_id}/submissions")
def admin_exam_submissions(exam_id: str, request: Request):
    """全班作答：按学生取最好一次，并给出每题正确率，供讲评时定位重点题。"""
    scope = _scope(request)
    exam = _exams().get(exam_id)
    if not exam:
        raise HTTPException(404, "试卷不存在")
    allowed_sids = None
    if scope is not None:
        allowed_sids = {s["sid"] for s in _students()["students"].values()
                        if s.get("classId") in scope}
    subs = [s for s in _submissions()["submissions"].values()
            if s.get("examId") == exam_id
            and (allowed_sids is None or s.get("sid") in allowed_sids)]

    best: dict[str, dict] = {}
    for s in subs:
        cur = best.get(s["sid"])
        if not cur or s.get("correct", 0) > cur.get("correct", 0):
            best[s["sid"]] = s

    obj = _objective_questions(exam)
    per_q = []
    for q in obj:
        qid = str(q.get("questionId"))
        hit = sum(1 for s in best.values()
                  if _answer_ok((s.get("answers") or {}).get(qid, ""), q.get("answer", "")))
        n = len(best)
        per_q.append({"questionId": qid, "type": q.get("type", ""),
                      "correctRate": round(hit / n, 3) if n else 0,
                      "correct": hit, "total": n})

    rows = [{"sid": s["sid"], "name": s.get("name"), "username": s.get("username"),
             "className": s.get("className", ""),
             "attempts": sum(1 for x in subs if x["sid"] == s["sid"]),
             "correct": s.get("correct", 0), "total": s.get("total", 0),
             "submittedAt": s.get("submittedAt", "")} for s in best.values()]
    rows.sort(key=lambda x: -(x.get("correct") or 0))
    return {"students": rows, "perQuestion": per_q,
            "summary": {"submitted": len(best), "totalObjective": len(obj)}}


@router.get("/api/admin/submissions")
def admin_all_submissions(request: Request, limit: int = 200):
    scope = _scope(request)
    subs = list(_submissions()["submissions"].values())
    if scope is not None:
        allowed_sids = {s["sid"] for s in _students()["students"].values()
                        if s.get("classId") in scope}
        subs = [s for s in subs if s.get("sid") in allowed_sids]
    subs.sort(key=lambda s: s.get("submittedAt", ""), reverse=True)
    return {"items": subs[:limit], "count": len(subs)}
