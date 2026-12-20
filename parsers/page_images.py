"""按题号裁剪 PDF 页面局部图，兜底扫描件里烧录在背景中的题目配图。

纯文本解析会丢掉图片；扫描件的配图又画在整页背景图里、不是独立图片对象。
流程：
1. 用题号定位每题的纵向区间（题号数字与点号常被拆成两个 span，按行合并再匹配）；
2. 听句子/对话选图的 A/B/C 小图是独立 image 对象，按横向位置分桶挂到 optionImages；
3. 其余题目渲染区间后做像素分析，判断是否真的含配图（大块彩色/非灰区域）；
4. 纯文字题不挂图；有图时只抠出配图块的 bbox，避免把题干/选项文字一并截入。

局限：线稿卡通（纯黑无彩色）可能被误判为无图；跨页大图仍可能缺边。
"""
from __future__ import annotations
import re
from pathlib import Path

QNUM_LINE = re.compile(r"^\s*(\d{1,3})\s*[.．、)）]")
_MARGIN_X = 36
_PAD_PT = 14  # 配图块四周留白（PDF 单位 pt），避免切掉配图边缘
_OPT_PAD_PT = 6  # 选项小图四周留白
# 彩色/非灰像素阈值：文字近黑、饱和度极低；卡通配图（含浅黄/棕色高光）饱和度较高
_SAT_MIN = 16
_BRIGHT_MIN = 48
_COLOR_RATIO_MIN = 0.012  # 彩色像素占比低于此值视为纯文字题，不挂图
# 选项图三列分界（页宽约 595pt，实测 A 列 x0≈86、B 列 x0≈230、C 列 x0≈377）
_COL_A_MAX = 200
_COL_B_MAX = 350


def _render_clip(page, clip, dpi: int):
    return page.get_pixmap(clip=clip, dpi=dpi)


def pymupdf_Rect(*args):
    import pymupdf
    return pymupdf.Rect(*args)


def _collect_qno_locs(doc):
    """返回 {题号: [(page, rect, next_top), ...]}，按行合并 span 定位题号。"""
    qno_locs: dict[int, list] = {}
    for page in doc:
        data = page.get_text("dict")
        hits: list[tuple[int, object]] = []
        for block in data.get("blocks", []):
            for line in block.get("lines", []):
                spans = sorted(line.get("spans", []), key=lambda s: s["bbox"][0])
                if not spans:
                    continue
                text = "".join(s.get("text", "") for s in spans)
                m = QNUM_LINE.match(text)
                if not m:
                    continue
                no = int(m.group(1))
                first = spans[0].get("text", "")
                if re.fullmatch(r"\s*\d{1,3}", first):
                    rect = pymupdf_Rect(spans[0]["bbox"])
                else:
                    rect = pymupdf_Rect(line["bbox"])
                hits.append((no, rect))
        hits.sort(key=lambda h: h[1].y0)
        for i, (no, rect) in enumerate(hits):
            next_top = hits[i + 1][1].y0 if i + 1 < len(hits) else page.rect.height
            qno_locs.setdefault(no, []).append((page, rect, next_top))
    return qno_locs


def _column_index(x0: float) -> int:
    if x0 < _COL_A_MAX:
        return 0
    if x0 < _COL_B_MAX:
        return 1
    return 2


def _is_line_art(rect) -> bool:
    """线条/下划线/分隔线，或整页背景图：不作为配图挂载。"""
    w = rect.x1 - rect.x0
    h = rect.y1 - rect.y0
    if h < 12:  # 细线条
        return True
    if w / h > 5:  # 横向长条（下划线/分隔线）
        return True
    if w > 400 and h > 400:  # 整页背景扫描图
        return True
    return False


def _detect_image_block(pix, clip, zoom, page_rect):
    """返回配图块的 PDF Rect；判定无配图返回 None。"""
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return None
    try:
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        arr = np.asarray(img).astype(np.int16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        mx = arr.max(2)
        mn = arr.min(2)
        sat = mx - mn
        # 剔除蓝色题号/蓝色引导文字（B 明显高于 R），保留暖色调卡通配图
        blue_text = (b > r + 20)
        color_mask = (sat > _SAT_MIN) & (mx > _BRIGHT_MIN) & (~blue_text)
        if color_mask.mean() < _COLOR_RATIO_MIN:
            return None
        ys, xs = np.where(color_mask)
        if len(xs) == 0:
            return None
        x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
        # 像素坐标 → PDF 坐标
        bx0 = clip.x0 + x0 / zoom
        bx1 = clip.x0 + (x1 + 1) / zoom
        by0 = clip.y0 + y0 / zoom
        by1 = clip.y0 + (y1 + 1) / zoom
        return pymupdf_Rect(
            max(0, bx0 - _PAD_PT),
            max(0, by0 - _PAD_PT),
            min(page_rect.width, bx1 + _PAD_PT),
            min(page_rect.height, by1 + _PAD_PT),
        )
    except Exception:
        return None


def render_question_images(pdf_path, questions: list, exam_id: str, out_dir: str | Path, dpi: int = 150) -> None:
    """为含配图的题目生成局部截图并写入 q['images']；选项小图写入 q['optionImages']。

    失败静默跳过，不阻断解析。
    """
    try:
        import pymupdf
    except Exception:
        return

    pdf_path = Path(pdf_path)
    if not pdf_path.exists() or not questions:
        return

    out_dir = Path(out_dir) / "imgs"
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception:
        return

    zoom = dpi / 72.0
    qno_locs = _collect_qno_locs(doc)

    # 收集页面上的独立 image 对象（选项小图 / 内嵌配图多为独立对象）
    page_images: list[tuple[int, object]] = []
    for page in doc:
        for im in page.get_images(full=True):
            for r in page.get_image_rects(im[0]):
                page_images.append((page.number, pymupdf_Rect(r)))

    prefix = "/uploads/imgs/"
    _ROW_TOL = 18  # 同行图片 y 中心容差（pt）

    for q in questions:
        raw_no = q.get("_q_no") or q.get("questionId")
        try:
            qno = int(raw_no)
        except (TypeError, ValueError):
            continue
        locs = qno_locs.get(qno)
        if not locs:
            continue

        # 收集本题区间内的独立图：(page, rect, cy)
        cand: list[tuple[object, object, float]] = []
        for page, rect, next_top in locs:
            for pno, irect in page_images:
                if pno != page.number:
                    continue
                if _is_line_art(irect):
                    continue
                cy = (irect.y0 + irect.y1) / 2
                if rect.y0 <= cy < next_top:
                    cand.append((page, irect, cy))

        # 按 y 中心聚类成行：同一行 ≥2 张为选项图（A/B/C 并排）；单张为内嵌整题配图
        cand.sort(key=lambda c: c[2])
        groups: list[list] = []
        for item in cand:
            if groups and abs(item[2] - groups[-1][0][2]) <= _ROW_TOL:
                groups[-1].append(item)
            else:
                groups.append([item])

        opt_urls: list[str] = ["", "", ""]
        standalone: list[tuple[object, object, float]] = []
        for g in groups:
            if len(g) >= 2:
                for page, irect, _cy in g:
                    col = _column_index(irect.x0)
                    try:
                        pad = _OPT_PAD_PT
                        opt_clip = pymupdf_Rect(
                            max(0, irect.x0 - pad),
                            max(0, irect.y0 - pad),
                            min(page.rect.width, irect.x1 + pad),
                            min(page.rect.height, irect.y1 + pad),
                        )
                        pix = _render_clip(page, opt_clip, dpi)
                        letter = "ABC"[col]
                        fname = f"{exam_id}_q{qno}_opt{letter}.png"
                        pix.save(str(out_dir / fname))
                        opt_urls[col] = prefix + fname
                    except Exception:
                        continue
            else:
                standalone.append(g[0])

        if any(opt_urls):
            q["optionImages"] = opt_urls

        # 单张独立图：过内容像素检测，纯文字/答案解析块跳过
        for page, irect, _cy in standalone:
            try:
                pad = _OPT_PAD_PT
                clip = pymupdf_Rect(
                    max(0, irect.x0 - pad),
                    max(0, irect.y0 - pad),
                    min(page.rect.width, irect.x1 + pad),
                    min(page.rect.height, irect.y1 + pad),
                )
                pix = _render_clip(page, clip, dpi)
                img_rect = _detect_image_block(pix, clip, zoom, page.rect)
                if img_rect is None:
                    continue
                pix2 = _render_clip(page, img_rect, dpi)
                fname = f"{exam_id}_q{qno}.png"
                pix2.save(str(out_dir / fname))
                q.setdefault("images", []).append(prefix + fname)
            except Exception:
                continue

        # 背景扫描件配图：无独立 image 对象时走像素分析
        if cand:
            continue
        for page, rect, next_top in locs:
            clip = pymupdf_Rect(
                _MARGIN_X,
                max(0, rect.y0 - 44),
                page.rect.width - _MARGIN_X,
                min(page.rect.height, next_top - 4),
            )
            try:
                pix = _render_clip(page, clip, dpi)
                img_rect = _detect_image_block(pix, clip, zoom, page.rect)
                if img_rect is None:
                    continue
                # 归属判定：配图块中心落在本题区间下半（过了中线），视为下一题的图，跳过
                mid_y = (rect.y0 + next_top) / 2
                center_y = (img_rect.y0 + img_rect.y1) / 2
                if center_y > mid_y:
                    continue
                pix2 = _render_clip(page, img_rect, dpi)
                fname = f"{exam_id}_q{qno}.png"
                pix2.save(str(out_dir / fname))
                q.setdefault("images", []).append(prefix + fname)
            except Exception:
                continue

    doc.close()
