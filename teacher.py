"""教师账号与班级体系。

教师端不再只靠一个共享访问码：每位老师有自己的账号，登录后只能管理自己班的学生。
学生注册时选班级（必要时输入班级码），自动落到该老师名下。

兼容：app.py 原有的 access 访问码继续有效，未登录教师但持有效访问码时按“旧版管理员”
处理，可管理全部班级，避免既有 e2e 脚本和本地流程失效。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import string
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("EE_DATA_DIR", str(ROOT / "data")))
TEACHERS_FILE = DATA / "teachers.json"
CLASSES_FILE = DATA / "classes.json"
SETTINGS_FILE = DATA / "settings.json"

router = APIRouter()


# ---------- 持久化（与 student.py 保持同样风格） ----------
def _load(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _teachers() -> dict:
    d = _load(TEACHERS_FILE, {"teachers": {}})
    d.setdefault("teachers", {})
    return d


def _classes() -> dict:
    d = _load(CLASSES_FILE, {"classes": {}})
    d.setdefault("classes", {})
    return d


def _secret() -> str:
    s = _load(SETTINGS_FILE, {})
    return str(s.get("_secret") or "wb-teacher-fallback-secret")


# ---------- 密码与票据 ----------
def _hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()


def _sign(payload: str) -> str:
    return hmac.new(_secret().encode("utf-8"),
                    ("teacher:" + payload).encode("utf-8"), hashlib.sha256).hexdigest()[:40]


def _issue_token(tid: str) -> str:
    exp = str(int(time.time()) + 7 * 86400)
    payload = f"{tid}.{exp}"
    return f"{payload}.{_sign(payload)}"


def _access_token() -> str:
    """与 app.py _make_token 同规则：教师登录后同时放行原有教师端接口。"""
    ts = str(int(time.time()))
    sig = hmac.new(_secret().encode("utf-8"), ts.encode("utf-8"),
                   hashlib.sha256).hexdigest()[:32]
    return f"{ts}.{sig}"


def _set_session(response: Response, tid: str):
    response.set_cookie("wb_teacher", _issue_token(tid),
                        max_age=7 * 86400, httponly=True, samesite="lax")
    response.set_cookie("wb_access", _access_token(),
                        max_age=7 * 86400, httponly=True, samesite="lax")


def _read_token(tok: str) -> str | None:
    if not tok or tok.count(".") != 2:
        return None
    tid, exp, sig = tok.split(".")
    if not hmac.compare_digest(sig, _sign(f"{tid}.{exp}")):
        return None
    try:
        if time.time() > int(exp):
            return None
    except ValueError:
        return None
    return tid


def _current_teacher(request: Request) -> dict:
    tid = _read_token(request.cookies.get("wb_teacher", ""))
    if not tid:
        raise HTTPException(401, "请先以教师身份登录")
    t = _teachers()["teachers"].get(tid)
    if not t or not t.get("active", True):
        raise HTTPException(401, "教师账号不可用")
    return t


def teacher_scope(request: Request) -> set[str] | None:
    """返回该教师可管理的班级 ID 集合；None 表示旧版管理员（管理全部）。

    优先教师票据；没有教师票据时回退到 access 访问码，保持旧流程可用。
    """
    try:
        t = _current_teacher(request)
    except HTTPException as e:
        if e.status_code != 401:
            raise
        # 旧版访问码：未启用访问码时等同管理员；启用时必须验证通过
        acc = _load(SETTINGS_FILE, {}).get("access", {})
        if acc.get("enabled"):
            tok = request.cookies.get("wb_access", "")
            if not tok or "." not in tok:
                raise HTTPException(401, "请先登录或输入访问码")
            ts, sig = tok.split(".", 1)
            try:
                if abs(time.time() - int(ts)) > 7 * 86400:
                    raise HTTPException(401, "访问码已过期")
            except ValueError:
                raise HTTPException(401, "访问码无效")
            expect = hmac.new(_secret().encode("utf-8"), ts.encode("utf-8"),
                              hashlib.sha256).hexdigest()[:32]
            if not hmac.compare_digest(sig, expect):
                raise HTTPException(401, "访问码无效")
        return None
    return {cid for cid, c in _classes()["classes"].items()
            if c.get("teacherId") == t["tid"]}


def _class_brief(c: dict, teacher_name: str = "") -> dict:
    return {
        "classId": c.get("classId", ""),
        "name": c.get("name", ""),
        "grade": c.get("grade", ""),
        "needCode": bool(c.get("joinCode")),
        "studentCount": 0,
        "teacherName": teacher_name,
        "createdAt": c.get("createdAt", ""),
    }


def _count_students() -> dict[str, int]:
    from student import _students
    out: dict[str, int] = {}
    for s in _students()["students"].values():
        cid = s.get("classId")
        if cid:
            out[cid] = out.get(cid, 0) + 1
    return out


def _gen_code(length: int = 6) -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


# ---------- 教师账号 ----------
@router.get("/api/teacher/config")
def teacher_config():
    """登录页据此决定是否显示教师注册、是否要求邀请码。"""
    acc = _load(SETTINGS_FILE, {}).get("access", {})
    return {"allowRegister": True, "needInvite": bool(acc.get("enabled") and acc.get("code"))}


@router.post("/api/teacher/register")
async def teacher_register(request: Request, response: Response):
    p = await request.json()
    name = str(p.get("name", "")).strip()
    username = str(p.get("username", "")).strip()
    password = str(p.get("password", ""))
    confirm = str(p.get("confirm", ""))
    invite = str(p.get("inviteCode", "")).strip()

    acc = _load(SETTINGS_FILE, {}).get("access", {})
    if acc.get("enabled") and acc.get("code") and not hmac.compare_digest(invite, str(acc["code"])):
        raise HTTPException(403, "邀请码不正确，请向管理员索取")
    if not name:
        raise HTTPException(400, "请填写姓名")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        raise HTTPException(400, "工号 / 账号需为 3–32 位字母、数字或 _ . -")
    if len(password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    if password != confirm:
        raise HTTPException(400, "两次输入的密码不一致")

    store = _teachers()["teachers"]
    if any(t.get("username") == username for t in store.values()):
        raise HTTPException(409, "该工号已注册，请直接登录")

    salt = secrets.token_hex(16)
    tid = "tea_" + secrets.token_hex(6)
    rec = {
        "tid": tid, "name": name, "username": username,
        "salt": salt, "pwHash": _hash_pw(password, salt),
        "active": True, "createdAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    store[tid] = rec
    _save(TEACHERS_FILE, {"teachers": store})
    _set_session(response, tid)
    return {"ok": True, "teacher": {"tid": tid, "name": name, "username": username}}


@router.post("/api/teacher/login")
async def teacher_login(request: Request, response: Response):
    p = await request.json()
    username = str(p.get("username", "")).strip()
    password = str(p.get("password", ""))
    hit = next((t for t in _teachers()["teachers"].values()
                if t.get("username") == username), None)
    if not hit or not hmac.compare_digest(_hash_pw(password, hit["salt"]), hit["pwHash"]):
        raise HTTPException(401, "工号或密码不正确")
    if not hit.get("active", True):
        raise HTTPException(403, "账号已停用")
    _set_session(response, hit["tid"])
    return {"ok": True, "teacher": {"tid": hit["tid"], "name": hit.get("name"),
                                    "username": hit["username"]}}


@router.post("/api/teacher/logout")
def teacher_logout(response: Response):
    response.delete_cookie("wb_teacher")
    response.delete_cookie("wb_access")
    return {"ok": True}


@router.get("/api/teacher/me")
def teacher_me(request: Request):
    t = _current_teacher(request)
    return {"tid": t["tid"], "name": t.get("name"), "username": t.get("username")}


# ---------- 班级 ----------
@router.get("/api/classes/public")
def public_classes():
    """学生注册页选班级用，只暴露班级名和老师姓，不暴露班级码。"""
    teachers = _teachers()["teachers"]
    counts = _count_students()
    out = []
    for c in _classes()["classes"].values():
        t = teachers.get(c.get("teacherId"), {})
        b = _class_brief(c, t.get("name", ""))
        b["studentCount"] = counts.get(c.get("classId"), 0)
        out.append(b)
    out.sort(key=lambda x: (x.get("grade") or "", x.get("name") or ""))
    return {"classes": out}


@router.get("/api/teacher/classes")
def teacher_classes(request: Request):
    scope = teacher_scope(request)
    teachers = _teachers()["teachers"]
    counts = _count_students()
    out = []
    for c in _classes()["classes"].values():
        if scope is not None and c.get("classId") not in scope:
            continue
        t = teachers.get(c.get("teacherId"), {})
        b = _class_brief(c, t.get("name", ""))
        b["studentCount"] = counts.get(c.get("classId"), 0)
        b["joinCode"] = c.get("joinCode", "")  # 教师本人可见班级码
        out.append(b)
    return {"classes": out, "allClasses": scope is None}


@router.post("/api/teacher/classes")
async def teacher_create_class(request: Request):
    scope = teacher_scope(request)
    p = await request.json()
    name = str(p.get("name", "")).strip()
    grade = str(p.get("grade", "")).strip()
    code = str(p.get("joinCode", "")).strip().upper()
    if not name:
        raise HTTPException(400, "请填写班级名称")
    if len(name) > 40:
        raise HTTPException(400, "班级名称过长")

    # 旧版管理员可指定归属教师；普通教师只能建自己的班
    teacher_id = None
    if scope is None and p.get("teacherId"):
        teacher_id = str(p["teacherId"])
        if teacher_id not in _teachers()["teachers"]:
            raise HTTPException(404, "指定的教师不存在")
    else:
        try:
            teacher_id = _current_teacher(request)["tid"]
        except HTTPException:
            raise HTTPException(400, "请先以教师身份登录后再建班")

    if code and len(code) > 16:
        raise HTTPException(400, "班级码不能超过 16 位")
    classes = _classes()
    cid = "cls_" + secrets.token_hex(5)
    rec = {
        "classId": cid, "name": name, "grade": grade, "teacherId": teacher_id,
        "joinCode": code, "createdAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    classes["classes"][cid] = rec
    _save(CLASSES_FILE, classes)
    return {"class": _class_brief(rec, _teachers()["teachers"].get(teacher_id, {}).get("name", "")),
            "joinCode": code}


@router.put("/api/teacher/classes/{class_id}")
async def teacher_update_class(class_id: str, request: Request):
    scope = teacher_scope(request)
    classes = _classes()
    rec = classes["classes"].get(class_id)
    if not rec:
        raise HTTPException(404, "班级不存在")
    if scope is not None and class_id not in scope:
        raise HTTPException(403, "只能修改自己管理的班级")
    p = await request.json()
    if "name" in p:
        name = str(p["name"]).strip()
        if not name:
            raise HTTPException(400, "班级名称不能为空")
        rec["name"] = name
    if "grade" in p:
        rec["grade"] = str(p["grade"]).strip()
    if "joinCode" in p:
        code = str(p["joinCode"]).strip().upper()
        if len(code) > 16:
            raise HTTPException(400, "班级码不能超过 16 位")
        rec["joinCode"] = code
    _save(CLASSES_FILE, classes)
    return {"ok": True, "joinCode": rec.get("joinCode", "")}


@router.post("/api/teacher/classes/{class_id}/code")
def teacher_new_code(class_id: str, request: Request):
    scope = teacher_scope(request)
    classes = _classes()
    rec = classes["classes"].get(class_id)
    if not rec:
        raise HTTPException(404, "班级不存在")
    if scope is not None and class_id not in scope:
        raise HTTPException(403, "只能修改自己管理的班级")
    rec["joinCode"] = _gen_code()
    _save(CLASSES_FILE, classes)
    return {"ok": True, "joinCode": rec["joinCode"]}


@router.get("/api/teacher/class-list")
def teacher_class_list(request: Request):
    """教师端建号时选择班级：普通教师只列出自己的班。"""
    scope = teacher_scope(request)
    return {"classes": [{"classId": c["classId"], "name": c.get("name", "")}
                        for c in _classes()["classes"].values()
                        if scope is None or c["classId"] in scope]}
