# 英语试卷讲评平台 —— 容器镜像
# 用于部署到一台 7×24 在线的云服务器/容器平台；本地电脑关机后无法访问本机起的服务。
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    EE_DATA_DIR=/app/data

WORKDIR /app

# tesseract-ocr：图片试卷 OCR（可选，不装则图片解析静默返回空，与当前本机行为一致）
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

RUN mkdir -p /app/data/uploads /app/data/tts_cache

EXPOSE 8000

# 端口也可用 PORT 环境变量覆盖；必须监听 0.0.0.0
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
