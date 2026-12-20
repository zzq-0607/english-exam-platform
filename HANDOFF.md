# 英语阅卷讲评系统 · 完整交接说明

> 面向对象：接手继续建设的 AI（Trae）与开发者。
> 生成时间：2026-12-13。
> 原则：本文所有路径、数量、字段、状态均来自实际文件与运行中的代码核对，不凭记忆描述。

---

## 0. 交接摘要

**一句话定位**：面向中小学英语教师的讲评备课工具——上传试卷与答案，自动拆题、补依据句与解析，生成可直接上课的讲评材料；同时提供学生端作答、交卷后解锁答案、反复重做，并以「班级」连接教师与学生。

**当前状态**：平台可运行、功能骨架完整，已落地老师 13 条建议中的 6 条；剩余集中在界面商业化重排、分层标注、自动出题与听说适配。

**交付目标**：让接手方无需重新摸索，直接定位资源、启动服务、理解架构、避开已知的坑，并按优先级继续建设。

---

## 1. 快速启动

### 1.1 启动服务

```bash
# 项目根目录（Windows / Git Bash）
cd "C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform"

# 使用已装好依赖的虚拟环境（Python 3.13.14）
./.venv/Scripts/python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

也可 `python app.py`（内部 `uvicorn.run`，端口读环境变量 `PORT`，默认 8000）。

### 1.2 访问入口

| 地址 | 作用 |
|---|---|
| `http://127.0.0.1:8000/login.html` | **统一登录入口**，选「我是老师 / 我是学生」 |
| `http://127.0.0.1:8000/` | 教师首页（上传与解析入口） |
| `http://127.0.0.1:8000/upload.html` | 上传与解析 |
| `http://127.0.0.1:8000/review.html` | 讲评页 |
| `http://127.0.0.1:8000/students_admin.html` | 教师端：班级与学生管理 |
| `http://127.0.0.1:8000/student.html` | 学生端：作答与订正 |
| `http://127.0.0.1:8000/textbooks.html` | 教材库 |
| `http://127.0.0.1:8000/docs` | FastAPI 自动生成接口文档 |

> 服务是会话级进程，会话结束后会被回收，重新访问前需按上面命令重启。当前交接时刻服务正在监听 `127.0.0.1:8000`（HTTP 200）。

### 1.3 首次使用链路

1. 打开 `/login.html` → 「我是老师」注册（工号 + 密码）→ 自动登录并拿到双票据（`wb_teacher`、`wb_access`）
2. 进入 `/students_admin.html` → 「我的班级」建班，可设班级码（留空则学生选班即入）
3. 学生用另一浏览器或无痕窗口 → `/login.html` → 「我是学生」注册 → 选择班级 → 作答
4. 教师端可批量建号直接拉进本班，也可收编未分班学生

---

## 2. 全部资源位置总表

### 2.1 项目根目录

根路径：`C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/english-exam-platform`

**核心业务代码**

| 文件 | 行数 | 职责 |
|---|---:|---|
| `app.py` | 725 | 主服务：访问码、上传/解析、试卷 CRUD、答案、批改、讲评、重生成、词汇、TTS、AI 配置、导出、静态挂载 |
| `teacher.py` | 369 | 教师注册/登录、班级 CRUD、班级码、公开班级列表 |
| `student.py` | 759 | 学生注册/登录、作答、交卷解锁、重做、历史、教师管理端、学情统计 |
| `textbooks.py` | 224 | 教材索引查询、筛选项、导入、打开/定位本地 PDF |
| `ai.py` | 266 | AI 客户端（可插拔，当前未配置） |
| `exporter.py` | 415 | 离线 HTML / PPTX / PDF 三种导出 |

**解析器 `parsers/`（共 12 个文件）**

| 文件 | 行数 | 职责 |
|---|---:|---|
| `__init__.py` | 1130 | 文本抽取、文件头嗅探、答案文档解析、试卷结构化 |
| `commentary.py` | 917 | 解析撰写、依据句、错因、变式 |
| `tts.py` | 962 | 语音合成多后端（bing / edge-tts / 本地 fallback）、按轮次分音色 |
| `dictionary.py` | 690 | 本地词库查词 |
| `syntax.py` | 315 | 长难句四步分析 |
| `transcript_align.py` | 267 | 听力原文对齐 |
| `reflow.py` | 235 | 文本重排与清洗 |
| `translate.py` | 212 | 翻译与缓存 |
| `online_dict.py` | 140 | 在线词典兜底 |
| `build_lexicon.py` | 151 | 词库构建脚本 |
| `lexicon.json` | 810 KB | 本地词典数据 |
| `wordlist_basic.txt` | 11 KB | 基础词表 |

**前端 `static/`（13 个文件）**

| 文件 | 大小 | 职责 |
|---|---:|---|
| `login.html` | 10.8 KB | 统一登录/注册（身份切换） |
| `index.html` | 5.4 KB | 教师首页 |
| `upload.html` | 18.7 KB | 上传与解析 |
| `review.html` | 82.2 KB | 讲评页（工具最多、最核心的页面） |
| `students_admin.html` | 21.4 KB | 教师端班级与学生管理 |
| `student.html` | 29.5 KB | 学生端作答与订正 |
| `textbooks.html` | 8.0 KB | 教材库（年级/册次/版本三级筛选） |
| `settings.html` | 6.6 KB | 设置 |
| `demo_controller.html` | 4.8 KB | 演示控制页 |
| `css/style.css` | 21.3 KB | 全局样式（**目前是通用后台风格，尚未商业化重排**） |
| `js/common.js` | 6.4 KB | 公共脚本 |
| `js/wordclick.js` | 12.3 KB | 讲评页点词交互 |
| `favicon.svg` | 298 B | 站点图标 |

**数据 `data/`（60 个文件）**

| 文件/目录 | 大小 | 说明 |
|---|---:|---|
| `exams.json` | 772 KB | 试卷主库：2 份卷，各 67 题（2026 高考全国Ⅰ卷，作压力测试） |
| `exams.json.bak_gist` / `.bak_longsentence` | 758/645 KB | 历史备份，可删 |
| `textbooks.json` | 57.9 KB | 84 本教材索引，含绝对路径、地区、学段、年级、册次、版本、页数 |
| `students.json` | 22 B | 学生账号（当前 0 条，未填数据） |
| `submissions.json` | 25 B | 作答记录（当前 0 条） |
| `settings.json` | 138 B | 访问码开关（当前 `enabled: false`）与签名密钥 `_secret` |
| `ai_config.json` | 75 B | AI 配置（全空、`enabled: false`） |
| `uploads.json` | 1.1 KB | 上传文件登记 |
| `translate_cache.json` | 37.5 KB | 翻译缓存 |
| `word_cache.json` | 538 B | 查词缓存 |
| `tts_cache/` | 约 40 个 mp3 + 同名 .bak | TTS 音频缓存 |
| `server.log` | 0 B | 日志占位 |

> `teachers.json`、`classes.json` 当前不存在：教师/班级注册后才会生成。这不是缺失，是初始状态。

**其他目录**

| 路径 | 说明 |
|---|---|
| `fixtures/` | 4 个测试样本：高考英语试题 PDF、参考答案及听力原文 PDF、`answer_key.txt`、`sample_exam.txt` |
| `uploads/` | 4 个已上传 PDF（试题与答案各两份副本） |
| `.venv/` | Python 3.13.14 虚拟环境，依赖已装齐，**不要删除** |
| `e2e_*.py` / `test_*.py` | 18 个回归测试脚本（见 §9） |
| `sample_exam.txt` / `mock_ai_server.py` / `debug_parse.py` | 样本与调试辅助脚本 |

### 2.2 项目外部资源（关键）

| 资源 | 绝对路径 | 规模 | 与平台关系 |
|---|---|---|---|
| **广东英语教材 PDF** | `C:/Users/zzq/WorkBuddy/2026-12-11-19-34-33/广东英语教材-直接搜索/` | 84 本，1.9 GB | **不在项目目录内**。`textbooks.json` 存绝对路径；平台只存索引与路径，不复制、不转载正文 |
| 教材总清单 | 同目录 `教材总清单.csv` | — | 导入数据源，字段含文件名、页数、大小 |
| 架构梳理文档（Word） | `C:/Users/zzq/Desktop/英语阅卷讲评系统_老师建议与平台架构梳理.docx` | 16.7 KB | 老师建议 13 条 + 架构 + 功能 + 排版差距 + 下一步建议 |
| 平台全方位介绍（Word） | `.../output/plat_intro_20261209/stage3/英语阅卷讲评系统_平台全方位介绍.docx` | 17 KB | 平台能力完整介绍 |
| 架构梳理源稿 | `.../output/plat_review_20261213/` | 3 个阶段文件 | 内容稿、排版 HTML、成品 DOCX |

> **迁移提醒**：换机器或换工作区时，必须同步迁移 1.9 GB 教材目录，并批量替换 `data/textbooks.json` 中所有 `localPath` / `sourceDir` 的前缀，否则教材库会显示「文件缺失」。

### 2.3 周边产物（非平台运行依赖）

工作区根目录 `C:/Users/zzq/WorkBuddy/2026-12-08-13-53-54/` 下还有历史汇报与演示材料，平台运行**不依赖**它们，交付时按需取用：

| 路径 | 内容 |
|---|---|
| `平台功能演示_精剪版.mp4` | 58 秒精剪演示视频（13.8 MB） |
| `平台功能全流程演示.mp4` | 原始演示视频（139 KB，早期版本） |
| `2026高考全国Ⅰ卷英语试题_课件_修复版.pptx` | 题库课件 |
| `deck_v2/`、`deck_build/`、`deck_v3_png/` | PPT 构建脚本与逐页渲染图（最新 PPT 脚本为 `deck_v2/build_v3.py`） |
| `clip_work/`、`demo_video/`、`shots/`、`_shots_backup/` | 视频剪辑与截图素材，文件多但非运行依赖 |
| `英语阅卷讲评系统_平台介绍/` | PPT 制作素材与设计文档 `DESIGN.md` |

> 桌面上**没有** PPT 成品文件（v2/v3 已不在原位置），只有上述架构梳理 Word 文档。如需要 PPT，可用 `deck_v2/build_v3.py` 重新生成。用户已明确「现在不用管 PPT，只完成平台」。

---

## 3. 技术栈与依赖

### 3.1 技术栈

- **后端**：Python 3.13.14 + FastAPI 0.165.2 + uvicorn 0.56.0
- **前端**：原生 HTML / CSS / JavaScript（无前端框架、无构建步骤）
- **存储**：JSON 文件（无数据库），按用途分文件
- **解析**：pdfplumber（PDF）、python-docx（DOCX）、Pillow + pytesseract（图片 OCR）、文件头嗅探
- **语音**：edge-tts 7.4.2 / websocket-client 1.9.2（多后端降级，按 M:/W: 轮次分男女音色）
- **导出**：python-pptx、reportlab、离线 HTML
- **认证**：HMAC 签名的无状态 Cookie（`wb_student` / `wb_teacher` / `wb_access`）

### 3.2 依赖清单（`requirements.txt`）

```
fastapi>=0.110          uvicorn>=0.27
python-multipart>=0.0.9 pdfplumber>=0.11
python-docx>=1.1        pillow>=10.0
pytesseract>=0.3        python-pptx>=0.6
reportlab>=4.0          websocket-client>=1.6
edge-tts>=7.0
```

`.venv` 中已全部安装，接手方通常无需重装。若换环境：`./.venv/Scripts/python.exe -m pip install -r requirements.txt`。

### 3.3 环境依赖状态（重要）

| 依赖 | 状态 | 影响 |
|---|---|---|
| `tesseract` 二进制 | ❌ **未安装**（`pytesseract` 库已装，但系统 PATH 中无 `tesseract` 命令） | 图片上传走 OCR 时 `pytesseract.image_to_string` 抛异常被 `except` 吞掉，**静默返回空串**。`parsers/__init__.py` 第 71–77 行。要做图片解析必须先安装 Tesseract-OCR 并配 PATH / `pytesseract.pytesseract.tesseract_cmd` |
| `edge-tts` / `websocket-client` | ✅ 已装 | TTS 正常，联网合成；失败时有本地 fallback |
| AI 服务 | ⚠️ 未配置 | `data/ai_config.json` 全空，`enabled: false`，AI 补全解析不可用；接口 design 已就位 |
| 访问码 | ⚠️ 默认关闭 | `data/settings.json` 中 `access.enabled: false`，教师端原有上传/讲评接口当前不校验访问码；教师登录后自动拿 `wb_access` 票据 |

---

## 4. 系统架构与路由

### 4.1 分层

```
入口层    /login.html（老师 / 学生身份切换）
   ↓
页面层    教师端：首页 / 上传解析 / 讲评 / 班级学生 / 教材库 / 设置
          学生端：登录 / 作答 / 交卷 / 订正 / 重做
   ↓
接口层    app.py（28） + teacher.py（11） + student.py（23） + textbooks.py（7） = 69 条路由
   ↓
能力层    解析与 OCR / AI 补全 / 词典与 TTS / 三种导出
   ↓
数据层    exams / teachers / classes / students / submissions / textbooks / settings（+ 缓存）
```

### 4.2 路由分组（共 69 条）

**`app.py`（28 条）**：`/api/access`（3）、`/api/upload`、`/api/parse`、`/api/exams`、`/api/exam/{id}` 系列（CRUD、questions、answer、grade、review、regenerate、export、export/doc）、`/api/parse-answers`、`/api/ocr-answers`、`/api/word`、`/api/tts` 系列（sentences / audio / diag / 主接口）、`/api/vocab` 系列、`/api/ai` 系列（config / test）。

**`teacher.py`（11 条）**：`/api/teacher/config`、`/api/teacher/register`、`/api/teacher/login`、`/api/teacher/logout`、`/api/teacher/me`、`/api/classes/public`、`/api/teacher/classes`（GET/POST）、`/api/teacher/classes/{id}`（PUT）、`/api/teacher/classes/{id}/code`、`/api/teacher/class-list`。

**`student.py`（23 条）**：`/api/student/login`、`/api/student/register/config`、`/api/student/register`、`/api/student/logout`、`/api/student/me`、`/api/student/password`、`/api/student/exams`、`/api/student/exam/{id}`（GET 作答/复盘模式、submit、result、audio）、`/api/student/history`；管理端 `/api/admin/students/config`（GET/PUT）、`/api/admin/students`（GET/POST）、`/{sid}`（reset / toggle / DELETE / join-class）、`/api/admin/unassigned-students`、`/api/admin/exam/{id}/submissions`、`/api/admin/submissions`。

**`textbooks.py`（7 条）**：`/api/textbooks`、`/api/textbooks/facets`、`/api/textbooks/{id}/open`、`/api/textbooks/{id}/locate`、`POST /api/textbooks`、`/api/textbooks/import`、`DELETE /api/textbooks/{id}`。

> 关键约束：`app.py` 第 705 行注释明确——`include_router` 必须在 `app.mount("/", StaticFiles, html=True)` **之前**，否则路由会被静态目录吞掉。新增模块时务必遵守。

---

## 5. 数据模型

### 5.1 试卷 `exams.json`

结构：`{ <examId>: { examName, questionCount, questions: [...], ... } }`（试卷 9 字段）。

题目 24 字段：
`questionId, type, passage, stem, options, answer, answerSource, analysis, evidence, confidence, knowledgePoints, errorCause, errorAdvice, variant, gist, longSentence, vocab, referenceEssay, referenceTranslation, transcript, studentAnswer, isCorrect`

> ⚠️ `studentAnswer` / `isCorrect` 是历史遗留字段，挂在题目上，一份卷只能存一份作答。**真正的学生作答已独立到 `submissions.json`**，不要再用这两个字段做多学生逻辑。
> ⚠️ 题目目前**没有 `difficulty` 字段**——这是老师第 ⑨ 条「分层」建议的落地点。

### 5.2 账号与班级

- `students.json`：`{ students: { <sid>: { sid, name, username, className, classId, salt, pwHash, active, source, createdAt } } }`
- `submissions.json`：`{ submissions: { <subId>: { sid, examId, answers{}, score/correct/total, submittedAt, attempt } } }`
- `teachers.json`（注册后生成）：`{ teachers: { <tid>: { tid, name, username, salt, pwHash, ... } } }`
- `classes.json`（建班后生成）：`{ classes: { <classId>: { classId, name, grade, joinCode, teacherId, ... } } }`

### 5.3 答案闸门实现位置

`student.py` 的 `GET /api/student/exam/{exam_id}?mode=answer|review`：
- `mode=answer`（未交卷 / 重做）：服务端从返回题目中**剔除** `answer / analysis / evidence / transcript` 等字段，`answerUnlocked=false`
- 交卷后 `mode=review`：才带出答案解析
- 已实测：作答模式泄露字段为 `[]`

> 任何新增「学生可见题目」的接口，都必须沿用这套字段剔除逻辑，否则闸门失效。

---

## 6. 已实现功能清单

| 模块 | 能力 |
|---|---|
| 上传与解析 | PDF / DOCX / TXT / MD / 图片；图片 OCR（**当前环境不可用，见 §3.3**）；文件头嗅探；PDF 收紧字距；答案可随卷、单独文档、OCR 截图或 AI 补全并标注 `answerSource` |
| 题目录入与校正 | 67 题全流程跑通；每题 20+ 字段；支持人工校正与整卷重生成 |
| 讲评页 | 隐藏答案、模糊原文、字号缩放、全屏投屏、画笔圈画、句子朗读、全卷速查、题型导航跳讲、错题分布、答题卡、长难句四步、生词本、三种导出 |
| 词汇与朗读 | 本地词库 + 在线词典兜底缓存；TTS 按发言轮次分音色、可调语速、单句点读 |
| 学生端 | 自助注册/登录、选班级加入教师、逐题作答（草稿本地保存）、交卷前服务端剔除答案、交卷后解锁解析、反复重做单独计分、个人历史 |
| 教师端班级 | 教师注册登录、建班与班级码、批量建号拉进本班、收编未分班学生、跨班数据隔离、每题正确率统计 |
| 教材库 | 84 本广东英语教材，年级/册次/版本三级筛选，打开本地 PDF，智慧中小学官方页跳转 |

---

## 7. 老师建议落地状态（13 条）

依据 2026-12-10 汇报录音 52:10–1:03:21。详细版见桌面 Word 文档。

| # | 建议 | 状态 |
|---|---|---|
| ① | 名称误导（"我以为你是批改系统"） | 部分：PPT 改了口径，平台名未改 |
| ② | 说不清讲评还是阅卷 | 部分 |
| ③ | 主用户不清（"都可以"） | ✅ 已落地：教师主、学生配套 |
| ④ | 讲太快 | 演示层面，待改 |
| ⑤ | 学段下移（小学初中优先） | ✅ 已落地：副标题与教材库按此 |
| ⑥ | 区域+教材聚焦（广东、智慧平台） | ✅ 已落地：84 本教材入库 |
| ⑦ | 答案闸门（做完才出答案） | ✅ 已落地：服务端字段剔除 |
| ⑧ | 自动出题 | ❌ 未做（路线图阶段） |
| ⑨ | 分层（基础/提高/拔尖） | ⚠️ 部分：有知识点，无 difficulty 标签 |
| ⑩ | 听说适配（广东人机对话） | ❌ 未做：听力仍是音频+原文 |
| ⑪ | 大气商业化 | ⚠️ PPT 已重排，**平台界面未动** |
| ⑫ | 向书记汇报 | 听众变化，材料需能对外讲 |
| ⑬ | 带学生去中小学/教育局 | 渠道信号，非功能 |

**核心判断**：老师认可产品（"很值得做下去"），否定的是讲述方式和目标市场。13 条已落地 6 条，剩余集中在 3 个功能 + 2 个表达问题。

---

## 8. 继续建设的优先建议

| 优先级 | 事项 | 落点 | 说明 |
|---|---|---|---|
| **P0** | 界面按商业化重排 | `static/css/style.css` + 各 HTML | 老师第 ⑪ 条，唯一明确提了但平台没兑现的大项。参数：深蓝 `#1E3A8A` + 辅蓝 `#DBEAFE` + 暖金 `#F59E0B`；页边距 64px；标题放大；统一微软雅黑；截图加边框投影 |
| **P0** | 名称与一句话价值主张 | `index.html`、`login.html`、页面 `<title>` | 不用动代码逻辑。价值主张原文见 §0 |
| **P1** | 分层标注 | `data/exams.json` 加 `difficulty` 字段；`student.html` 加三档筛选 | 成本很低，先人工/按正确率反推打标，不做自动出题 |
| **P1** | 补装 Tesseract | 系统环境 + `tesseract_cmd` 配置 | 否则图片试卷解析一直是空 |
| **P2** | 自动出题 | 新模块 + 教材库联动 | 依赖教材单元对齐，排在教材库之后，别先做 |
| **P2** | 听说适配 | 听力模块改造 | 广东是人机对话听说，现有音频+原文模式不匹配 |
| **P2** | AI 补全接入 | `data/ai_config.json` 填 baseUrl/apiKey/model | 可插拔设计已就位，配置后启用 |

> 建议顺序：先做 P0 两项（界面 + 名称口径），这两条最影响「给书记和中小学看」的第一印象，且不动功能逻辑。再做 P1。

---

## 9. 验收与回归测试

项目根目录有 18 个测试脚本，覆盖解析重排、TTS、性别音色、轮次分析、长难句、PPTX 导出、分享码、访问码、浏览器流程等：

```
e2e_access.py        e2e_blank_render.py  e2e_browser.py
e2e_colorblocks.py   e2e_gender_voice.py  e2e_generalize.py
e2e_gist.py          e2e_longsentence.py  e2e_online.py
e2e_pptx.py          e2e_regress.py       e2e_review_fixes.py
e2e_sentence_read.py e2e_sharecode.py     e2e_tts_fallback.py
e2e_turn_analysis.py test_reflow.py       test_tts.py
```

运行方式（示例）：

```bash
./.venv/Scripts/python.exe e2e_regress.py
```

**手动验收清单**（改完任意功能后建议跑一遍）：

1. `/login.html` 老师注册登录 → 建班（设班级码）→ 批量建号进本班
2. 无痕窗口学生注册选班（班级码错误应 403、正确应 200）→ 作答
3. 作答态抓包：返回题目中**不得出现** `answer / analysis / evidence / transcript`
4. 交卷 → 复盘态出现答案解析；重做 → 又回到作答态且不泄露
5. 教师端学情：正确率 <60% 的题标红；跨班教师看不到别班学生
6. `/textbooks.html` 选「七年级 / 上册 / 沪教版」→ 精确定位 1 本，点「打开教材」能开本地 PDF

---

## 10. 已知坑与注意事项（必读）

1. **OCR 静默失败**：tesseract 二进制未安装，图片上传返回空串且不报错（见 §3.3）。别误判为「解析逻辑坏了」。
2. **教材 1.9G 在项目外**：迁移时必须同步迁移并改 `textbooks.json` 的 `localPath` / `sourceDir`。
3. **静态挂载顺序**：`include_router` 必须在 `app.mount("/", ...)` 之前（见 §4.2）。
4. **答案闸门是服务端字段剔除**：新增学生可见题目接口必须沿用，否则泄露答案。
5. **`studentAnswer` / `isCorrect` 是遗留字段**：多学生作答必须走 `submissions.json`，不要复用题目上的字段。
6. **数据文件当前基本为空**：`students.json` / `submissions.json` 为 0 条，`teachers.json` / `classes.json` 尚不存在；`exams.json` 有 2 份 67 题试卷。`data/*.bak_*` 是历史备份，可清理但不必。
7. **服务是会话级进程**：会话结束后端口释放，重启命令见 §1。
8. **AI 与访问码默认关闭**：`ai_config.json` 全空；`settings.json` 的 `access.enabled=false`。教师登录会签 `wb_access` 票据，所以教师端接口仍可用。
9. **平台名与定位不一致**：仍叫「英语阅卷讲评系统」，老师三次误解为批改系统；建议改口径或补一张「阅卷数据接入 → 讲评材料产出」闭环图。
10. **前端无构建步骤**：直接改 `static/*.html` 与 `static/css/style.css` 即可生效；改完刷新浏览器（静态文件挂载已禁用缓存，见 `NoCacheStaticFiles`）。

---

## 11. 交付物清单（一句话索引）

- **可运行平台**：`english-exam-platform/`（本目录，含 `.venv`）
- **教材资源**：`C:/Users/zzq/WorkBuddy/2026-12-11-19-34-33/广东英语教材-直接搜索/`（84 本 / 1.9G）
- **老师建议与架构梳理**：`C:/Users/zzq/Desktop/英语阅卷讲评系统_老师建议与平台架构梳理.docx`
- **平台全方位介绍**：`output/plat_intro_20261209/stage3/英语阅卷讲评系统_平台全方位介绍.docx`
- **演示视频**：工作区根目录 `平台功能演示_精剪版.mp4`
- **本交接文档**：`README.md`（入口）+ `HANDOFF.md`（全文）

> 接手第一步：按 §1 启动服务，打开 `/login.html` 走一遍 §9 的手动验收清单，再按 §8 从 P0 开始建设。
