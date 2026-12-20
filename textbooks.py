"""广东教材库：本地 PDF 目录 + 官方页跳转。

数据来源：用户提供的 84 本广东小学/初中英语电子教材，按
「学段-地区-版本-年级册次.pdf」命名，索引见 data/textbooks.json。
平台只维护索引并打开本地 PDF，不下载、不转载教材正文。

国家中小学智慧教育平台的教材页 https://basic.smartedu.cn/tchMaterial
动态渲染且需登录，没有公开 API，因此不做爬取；每条记录保留官方页链接备用。

每个「年级 + 册次 + 版本」组合在本批数据中唯一，所以页面只暴露这三个筛选；
地区、学段仍保留在数据里供检索与展示，但不再作为筛选条件。
"""
from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

ROOT = Path(__file__).parent
DATA = Path(os.environ.get("EE_DATA_DIR", str(ROOT / "data")))
TEXTBOOKS_FILE = DATA / "textbooks.json"
SETTINGS_FILE = DATA / "settings.json"
OFFICIAL_URL = "https://basic.smartedu.cn/tchMaterial"

router = APIRouter()

FIELDS = ("city", "stage", "grade", "volume", "subject", "edition",
          "publisher", "year", "sourceUrl", "note", "fileName", "localPath",
          "pages", "sizeMB")
SOURCE_DIR = None  # 运行时从数据文件读取，便于用户换目录


def _load(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _db() -> dict:
    d = _load(TEXTBOOKS_FILE, {})
    d.setdefault("books", [])
    d.setdefault("updatedAt", "")
    return d


def _require_access(request: Request):
    acc = _load(SETTINGS_FILE, {}).get("access", {})
    if not acc.get("enabled"):
        return
    tok = request.cookies.get("wb_access", "")
    if not tok or "." not in tok:
        raise HTTPException(401, "需要访问码")
    import hashlib
    import hmac
    import time
    ts, sig = tok.split(".", 1)
    try:
        if time.time() - int(ts) > 7 * 86400:
            raise HTTPException(401, "需要访问码")
    except ValueError:
        raise HTTPException(401, "需要访问码")
    sec = str(_load(SETTINGS_FILE, {}).get("_secret") or "wb-student-fallback-secret")
    expect = hmac.new(sec.encode("utf-8"), ts.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expect):
        raise HTTPException(401, "需要访问码")


def _row(r: dict) -> dict:
    out = {"id": r.get("id", "")}
    for k in FIELDS:
        out[k] = r.get(k, "")
    return out


@router.get("/api/textbooks")
def textbooks(request: Request, city: str = "", stage: str = "", grade: str = "",
              volume: str = "", subject: str = "", edition: str = "", q: str = ""):
    """多条件筛选 + 文件名/版本关键词搜索；不传条件时返回全部。"""
    db = _db()
    filters = {"city": city, "stage": stage, "grade": grade,
               "volume": volume, "subject": subject, "edition": edition}
    rows = []
    for r in db["books"]:
        if not all(not v or str(r.get(k, "")) == v for k, v in filters.items()):
            continue
        if q and q.lower() not in (str(r.get("fileName", "")) + str(r.get("edition", ""))
                                   + str(r.get("note", ""))).lower():
            continue
        row = _row(r)
        row["exists"] = bool(r.get("localPath")) and Path(r["localPath"]).exists()
        rows.append(row)
    order = {"小学": 0, "初中": 1}
    rows.sort(key=lambda x: (order.get(x.get("stage", ""), 9), x.get("city", ""),
                             x.get("grade", ""), x.get("volume", ""), x.get("edition", "")))
    return {
        "books": rows,
        "total": len(rows),
        "updatedAt": db.get("updatedAt", ""),
        "officialUrl": OFFICIAL_URL,
        "sourceDir": db.get("sourceDir", ""),
        "notice": f"教材 PDF 共 {len(db['books'])} 本，保存在本机教材文件夹；点「打开教材」用系统阅读器查看。教材来源：国家中小学智慧教育平台，版权归各出版社所有。",
    }


@router.get("/api/textbooks/facets")
def textbook_facets(request: Request):
    """返回各筛选项的去重值，供下拉框使用。"""
    db = _db()
    keys = ("city", "stage", "grade", "volume", "subject", "edition", "publisher")
    out = {k: sorted({str(r.get(k, "")).strip() for r in db["books"] if r.get(k)}) for k in keys}
    for k in ("grade",):
        out[k] = sorted(out.get(k, []), key=lambda s: (
            {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
            .get(s[0], 9) if s else 9, s))
    return out


@router.get("/api/textbooks/{book_id}/open")
def textbook_open(book_id: str, request: Request):
    """在本机用系统默认阅读器打开教材 PDF。"""
    db = _db()
    rec = next((r for r in db["books"] if r.get("id") == book_id), None)
    if not rec:
        raise HTTPException(404, "教材不存在")
    path = Path(rec.get("localPath") or "")
    if not path.exists() or path.suffix.lower() != ".pdf":
        raise HTTPException(404, "教材文件不存在或已被移动，请检查教材文件夹")
    import os
    import subprocess
    import sys
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except Exception as e:
        raise HTTPException(500, f"打开失败：{e}")
    return {"ok": True, "file": rec.get("fileName", ""), "path": str(path)}


@router.get("/api/textbooks/{book_id}/locate")
def textbook_locate(book_id: str, request: Request):
    """返回文件绝对路径，供复制或手动定位。"""
    db = _db()
    rec = next((r for r in db["books"] if r.get("id") == book_id), None)
    if not rec:
        raise HTTPException(404, "教材不存在")
    return {"ok": True, "path": rec.get("localPath", ""), "fileName": rec.get("fileName", "")}


@router.post("/api/textbooks", dependencies=[])
async def textbook_add(request: Request):
    """教师补录一条教材。"""
    _require_access(request)
    p = await request.json()
    rec = {k: str(p.get(k, "") or "").strip() for k in FIELDS}
    if not rec["city"] or not rec["grade"] or not rec["edition"]:
        raise HTTPException(400, "地市、年级、版本为必填")
    if not rec["sourceUrl"]:
        rec["sourceUrl"] = OFFICIAL_URL
    rec["id"] = "tb_" + secrets.token_hex(6)
    db = _db()
    db["books"].append(rec)
    db["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _save(TEXTBOOKS_FILE, db)
    return {"ok": True, "book": _row(rec)}


@router.post("/api/textbooks/import")
async def textbook_import(request: Request):
    """批量导入，支持 CSV/制表符文本，每行：
    地市,学段,年级,册次,学科,版本,出版社,年份,官方链接,备注
    前 6 列必填，其余可空。"""
    _require_access(request)
    p = await request.json()
    text = str(p.get("text", "") or "")
    if not text.strip():
        raise HTTPException(400, "内容为空")
    db = _db()
    added, skipped = [], []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or ln.startswith("地市"):
            continue
        parts = [x.strip() for x in re.split(r"[,，\t]", ln)]
        if len(parts) < 6 or not all(parts[:6]):
            skipped.append(ln)
            continue
        rec = {k: (parts[i] if i < len(parts) else "") for i, k in enumerate(FIELDS)}
        if not rec["sourceUrl"]:
            rec["sourceUrl"] = OFFICIAL_URL
        rec["id"] = "tb_" + secrets.token_hex(6)
        db["books"].append(rec)
        added.append(_row(rec))
    db["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _save(TEXTBOOKS_FILE, db)
    return {"added": len(added), "skipped": len(skipped),
            "books": added[:50], "badLines": skipped[:20]}


@router.delete("/api/textbooks/{book_id}")
def textbook_delete(book_id: str, request: Request):
    _require_access(request)
    db = _db()
    before = len(db["books"])
    db["books"] = [r for r in db["books"] if r.get("id") != book_id]
    if len(db["books"]) == before:
        raise HTTPException(404, "教材不存在")
    db["updatedAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _save(TEXTBOOKS_FILE, db)
    return {"ok": True}
