# 部署与公网访问说明

## 一、先说清楚一个硬前提

**跑在你这台 Windows 电脑上的服务，电脑一关、一断网，网站就打不开，这是物理事实，改代码改变不了。**

浏览器里的 `http://127.0.0.1:8000` 和局域网地址 `http://10.43.149.117:8000`，流量都从你这台电脑出去。要做到「**电脑关机了别人也能打开**」，必须把整套后端搬到一台 **7×24 小时在线、有公网入口**的外部机器上（云服务器/常驻容器平台）。

这个系统是**有状态的后端**：要存试卷数据库（SQLite）、上传的图片、音频缓存、师生账号，不能丢成纯静态网页丢到免费静态托管上。

---

## 二、三种访问方式对照

| 方式 | 本机关机后还能访问？ | 说明 |
|---|---|---|
| 本机 `127.0.0.1:8000` | ❌ 不能 | 只有这台电脑自己能开 |
| 局域网 `10.43.149.117:8000` | ❌ 不能 | 同一个 WiFi 下的同学能开，你电脑一关就断；换 WiFi 地址还会变 |
| **云服务器 / 常驻容器** | ✅ 能 | 服务跑在别人维护的 24 小时机器上，给一个公网 IP 或域名，关机不影响 |
| 内网穿透（ngrok/cpolar/frp） | ❌ 不能 | 流量还是从本机出去，本机一关照样断，只适合临时演示 |

> 结论：要永久、关机可访问，只有「云服务器 / 常驻容器」这条路。

---

## 三、需要迁移到外部机器的数据

本地数据目录（环境变量 `EE_DATA_DIR` 指向）：

```
C:\Users\zzq\Documents\Trae-CN\temp_20261213_02\data
```

上线时整个目录一起带上（至少）：

- `exams.db`：全部试卷与题目（核心，必带）
- `uploads/`：题目/选项裁剪图片（必带）
- `ai_config.json`：AI 接口地址、模型、API Key（必带，否则 AI 解析/对话不可用）
- `settings.json`、`students.json`、`teachers.json`、`classes.json`、`profiles.json`、`submissions.json`、`uploads.json`：账号与状态（必带）
- `tts_cache/`、`audio/`、`translate_cache.json`、`word_cache.json`：缓存，可不带，系统会重新生成
- `textbooks.json`：教材索引；配套的 1.9G 教材 PDF 在另一块本地目录，线上不带，教材预览功能会缺，不影响讲评主流程

---

## 四、方式 A：Docker 部署（推荐，拷到服务器起容器即可）

仓库根目录已带 `Dockerfile` 和 `.dockerignore`。

```bash
# 1. 把代码目录传到服务器（或 git clone）
# 2. 在代码目录构建镜像
docker build -t english-exam-platform .

# 3. 把本地 data 目录放到服务器某路径，例如 /opt/exam-data，再用卷挂载持久化
docker run -d \
  --name exam-platform \
  --restart unless-stopped \
  -p 8000:8000 \
  -e EE_DATA_DIR=/app/data \
  -v /opt/exam-data:/app/data \
  english-exam-platform
```

- 浏览器访问 `http://服务器公网IP:8000`。
- 想用 80/443 端口或绑域名，在服务器上再加一层 Nginx 反向代理。
- `--restart unless-stopped` 保证机器重启后服务自动拉起。

## 五、方式 B：直接 Python 部署（不用 Docker）

在一台 Linux（或 Windows 常开）服务器上：

```bash
python3 -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export EE_DATA_DIR=/opt/exam-data      # 指向迁过去的数据目录
export PORT=8000
uvicorn app:app --host 0.0.0.0 --port 8000
```

用 systemd / pm2 守护进程，保证开机自启、崩溃重启。

### 出网要求（服务器必须能访问）

- AI 接口：`https://open.bigmodel.cn`（配置里的 GLM 地址，可在设置页改）
- 语音合成：edge-tts 的 WebSocket 出口（`speech.platform.bing.com` 等）

若服务器在国内，注意放行对应出网；听不见声音先查这里。

---

## 六、可选：免费/低价托管的局限（先看再选）

- **Render / Railway / 瓦工等免费档**：后端长期不用会休眠，第一次打开要等几十秒唤醒；持久化卷空间小，上传图片/数据库要额外挂卷。
- **纯静态托管（GitHub Pages / Vercel 静态站）**：跑不了 FastAPI 后端，这个系统**用不了**。
- **学生云服务器**：阿里云/腾讯云常有学生优惠机，一台最低配 1 核 1G 就能跑，是「关机可访问」最稳的选择。

---

## 七、待你确认的事项

真正上线需要外部机器，本地代码无法凭空生成公网链接。请确认：

1. 是否已有一台云服务器（或愿意开一台学生机）？有的话给我登录方式/控制台，我可以直接帮你把代码和数据部署上去、配好自启和公网访问。
2. 还是只想先在同一 WiFi 下给同学演示（保持局域网方式即可，不满足关机可访问）？
