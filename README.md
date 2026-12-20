# 英语阅卷讲评系统 · 项目入口

> 交接说明：本目录是完整可运行的 FastAPI 平台。**先读 [HANDOFF.md](HANDOFF.md)**，里面有全部资源位置、架构、数据结构、已知坑和继续建设建议。

## 30 秒启动

```bash
cd "C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform"
./.venv/Scripts/python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

浏览器打开 <http://127.0.0.1:8000/login.html>（统一登录入口，选老师/学生）。

## 目录速览

| 路径 | 作用 |
|---|---|
| `app.py` | 主服务：上传、解析、讲评、词汇、TTS、导出、静态挂载 |
| `teacher.py` | 教师账号、班级、班级码 |
| `student.py` | 学生账号、作答、答案闸门、学情、管理端 |
| `textbooks.py` | 教材索引查询（84 本广东英语教材） |
| `parsers/` | 解析、OCR、词典、长难句、听力对齐、TTS |
| `static/` | 全部前端页面与 CSS/JS |
| `data/` | 全部 JSON 数据与缓存 |
| `fixtures/` | 测试用试卷与答案 PDF |
| `e2e_*.py` | 回归测试脚本（18 个） |
| `.venv/` | Python 3.13.14 虚拟环境，**依赖已装好，不要删** |

## 重要提醒

- **OCR 不可用**：`pytesseract` 库已装，但系统未安装 `tesseract` 二进制，图片上传会静默返回空串。需要图片解析功能请先补装。
- **教材不在本项目内**：84 本 PDF（1.9G）位于 `C:/Users/zzq/WorkBuddy/2026-12-11-19-34-33/广东英语教材-直接搜索`，`data/textbooks.json` 里存的是绝对路径。迁移平台必须同步迁移教材并更新路径。
- **AI 未配置**：`data/ai_config.json` 为空，AI 补全解析功能当前不可用，可插拔 design 已就位。

详细内容见 [HANDOFF.md](HANDOFF.md)。
