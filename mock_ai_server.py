"""本地 OpenAI 兼容模拟接口，仅用于验证 AI 链路。"""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

REPLY = {
    "answer": "B",
    "analysis": "根据第二段首句可定位答案，注意排除偷换概念的干扰项。",
    "evidence": "Tom wanted to go boating, but his sister Lucy wanted to see the birds first.",
    "knowledgePoints": ["细节定位", "转折连词 but"],
    "gist": "文章讲述 Tom 一家在公园游玩的经历。",
    "longSentence": "主干：Tom wanted to go boating；but 引导并列转折分句。",
    "vocab": "park, boat, bird, enough",
    "errorCause": "忽略了 but 后的信息",
    "errorAdvice": "先划出转折词，再比较选项。",
    "variant": "Where did the family go? A. Park B. Museum",
    "confidence": "high",
}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        content = json.dumps({"choices": [{"message": {"content": json.dumps(REPLY, ensure_ascii=False)}}]})
        data = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 9000), Handler).serve_forever()
