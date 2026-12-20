"""服务端自然语音合成（听力原文朗读）。

## 为什么不用浏览器自带的 Web Speech

Web Speech API 依赖操作系统的合成器音色：
* Windows 上的 "Microsoft David" 是老式拼接合成器，语调平直、停顿突兀，
  学生一听就知道是"机器人在念"；
* 音色表本身还是异步加载的，首次 getVoices() 往往返回空数组，
  拿不到音色就只能用系统默认音色，也就是最难听的那个；
* 用户换台电脑、换个浏览器，音色就变了，同一份卷子不同人讲出来不一样。

所以改成：**服务端合成音频，浏览器只负责播放**。
这样音色由服务端统一指定，Windows / Mac / 手机 / 平板听下来完全一致。

## 用哪个 TTS

微软 Edge 的神经网络音色（edge-tts）音质最好，但它的语音端点
（speech.platform.bing.com）在很多网络环境下不可达，且强依赖 aiohttp。
因此这里用 Google 翻译的公开 TTS 接口：
* 纯标准库 urllib 实现，不新增依赖，部署到任何沙箱都能跑；
* 音色自然，接近真人朗读；
* 单次请求上限约 200 字符，超过会被 400 拒绝，所以要按句切分。

接口不稳定（偶发 502），所以：**重试 + 本地缓存 + 前端自动回退浏览器朗读**。
缓存命中后同一个句子第二次就不用联网了，课堂重复播放完全流畅。

## 缓存

音频按文本哈希落盘到 data/tts_cache/，同名文件直接复用。
一份卷子的听力原文通常就几十句，缓存一次之后终身可用。
"""

from __future__ import annotations

import hashlib
import os
import random
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 缓存目录跟随运行时数据目录（EE_DATA_DIR），与 exams.db 放一起；未设置时回退项目根 data
CACHE_DIR = Path(os.environ.get("EE_DATA_DIR", str(ROOT / "data"))) / "tts_cache"

# Google 翻译 TTS 单次请求的字符上限，官方上限是 200，留一点余量
_CHUNK_LIMIT = 180

# 支持的目标音色（Google 的 en 系列）
_LANGS = {
    "en-US": "en",
    "en-GB": "en-GB",
    "en-AU": "en-AU",
    "en-IN": "en-IN",
    "en": "en",
}

_UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

# 同一句话并发请求时只让一个线程去下载，其余等待结果
_inflight: dict[str, "threading.Event"] = {}
_inflight_lock = threading.Lock()

# 最近一次合成失败的原因（供 API 返回，便于排查线上出网问题）
LAST_ERROR: Exception | None = None

# 单次合成请求的总时间预算（秒）。
#
# 这是**必须有的**：不同部署环境的出网能力差异极大，线上沙箱里 Google 的
# TTS 端点是"连得上但永远不返回"（连接不报错、读取一直挂着），
# 于是 /api/tts 会挂住 70 秒以上，前端整条朗读链路跟着卡死。
# 有了总预算，任何后端挂死都在预算内放弃，接口快速返回 503，
# 前端自动回退到浏览器朗读，绝不出现"点了没反应"。
_TOTAL_BUDGET = 20.0

# 单个后端的尝试上限（秒）
_PER_BACKEND_TIMEOUT = 7.0

# 全部候选后端（顺序即优先级）。
# bing 放最前：微软 Edge 神经网络音色，音质最好，线上沙箱可达。
# 有道 dictvoice 放最后：对整句经常返回 500，但短单词偶尔可用，
# 作为最后一道保险（它在国内网络里几乎总是可达）。
_BACKENDS = [
    ("edge-tts", "", False),
    ("bing", "", False),
    ("google", "", True),
    ("google-tw", "", True),
    ("google-chrome", "", True),
    ("youdao", "", False),
]
# 第一次成功的后端（记住它，后续合成不再重试不可用的端点）
_WORKING_BACKEND: str | None = None

# ---- 后端熔断 ----
#
# 某些部署环境下某个后端是**稳定不可用**的（本地开发机被代理掐断 Bing 的
# WebSocket 通道 → 每次握手都 403，然后耗掉 7 秒预算；线上沙箱里 Google
# 的端点"连得上但永远不返回"）。如果不熔断，每一次请求都会先在这些
# 死路上白等好几秒，接口变得很慢，前端还容易触发超时。
#
# 熔断策略：某后端连续失败 _BREAK_FAILS 次 → 冷却 _BREAK_COOLDOWN 秒，
# 冷却期内直接跳过（不浪费任何时间）；冷却结束后放一个"试探请求"，
# 成功就恢复正常，失败则继续冷却。
_BREAK_FAILS = 2
_BREAK_COOLDOWN = 300.0
_backend_fails: dict[str, int] = {}
_backend_blocked_until: dict[str, float] = {}
_break_lock = threading.Lock()


def _backend_blocked(name: str) -> bool:
    """该后端当前是否处于熔断冷却期。"""
    with _break_lock:
        until = _backend_blocked_until.get(name, 0.0)
        return time.monotonic() < until


def _backend_failed(name: str) -> None:
    """记录一次失败；达到阈值就熔断。"""
    with _break_lock:
        n = _backend_fails.get(name, 0) + 1
        _backend_fails[name] = n
        if n >= _BREAK_FAILS:
            _backend_blocked_until[name] = time.monotonic() + _BREAK_COOLDOWN
            _backend_fails[name] = 0


def _backend_ok(name: str) -> None:
    """成功后清空失败计数与熔断状态。"""
    with _break_lock:
        _backend_fails.pop(name, None)
        _backend_blocked_until.pop(name, None)

# 哪些后端能区分男女音色。
#
# 听力原文里 "M:" 是男声、"W:" 是女声，读出来必须能分辨。
# 微软 Bing 的神经网络音色可以指定（Guy=男 / Aria=女）；
# 而 Google 翻译 TTS、有道 dictvoice 都只有**一种**音色，
# 用它们合成出来的音频，男女听起来完全一样——那等于没实现这个要求。
# 所以：指定了性别、但只有"无性别音色"的后端可用时，
# 不返回音频，让前端改用浏览器的男声/女声音色朗读（见 pickVoiceByGender）。
_GENDER_AWARE_BACKENDS = {"bing", "edge-tts"}

# edge-tts 并发闸门
#
# 实测：并发请求微软语音端点时，代理链路会随机断连
# （ClientConnectorError / SSLEOF），6 并发只有 4 个成功；
# 串行则几乎全通。所以限制同时在跑的合成数，超出的排队等待。
# 前端预取会同时要 4 句音频，没有这个闸门就会大面积失败。
_EDGE_SEMAPHORE = threading.Semaphore(2)
_EDGE_SEM_WAIT = 25.0


# --------------------------------------------------------------------------
# 文本切分
# --------------------------------------------------------------------------

# 句末标点（后面可跟引号/括号）
_SENT_SPLIT = re.compile(r"(?<=[.!?。！？…])\s*(?=[\"'”’)\]】」》]?[A-Z0-9\"'“‘(（\[]|$)")

# 听力原文的说话人标记：朗读时必须去掉，否则合成引擎会把 "M:" 念成 "M"、
# "W:" 念成 "W"，听起来非常突兀。这类标记在各卷写法不一，常见的有：
#   M: / W: / Man: / Woman: / Boy: / Girl: / Ann: / Tom: / Interviewer:
#   【男】/ 【女】/ （记者）  等中文形式
_SPEAKER_TAG = re.compile(
    r"^\s*[\(\[【（]?\s*"
    r"(?:M|W|F|Mr|Mrs|Ms|Man|Woman|Boy|Girl|Ann|Ann(?:a)?|Tom|Bob|David|Sarah|Linda|"
    r"John|Mary|Peter|Jane|Mike|Kate|Lucy|Jack|Emma|Oliver|Sophia|Nancy|Harry|"
    r"Interviewer|Interviewer|Reporter|Host|Speaker|Listener|Student|Teacher|"
    r"Man|Woman|Boy|Girl|旁白|记者|老师|同学|男|女|男声|女声|主持人)"
    r"\s*[\)\]】）]?\s*[:：]\s*",
    re.I,
)


def detect_gender(text: str) -> str:
    """判断一段话是男声还是女声。

    听力原文用 "M:" 表示男声、"W:" 表示女声（题目明确要求区分）。
    返回 "m" / "f" / ""（判断不出时返回空串，由调用方决定默认音色）。
    """
    s = (text or "").strip()
    if not s:
        return ""
    m = re.match(r"^\s*[\(\[【（]?\s*([A-Za-z一-鿿]{1,10})\s*[\)\]】）]?\s*[:：]", s)
    if not m:
        return ""
    tag = m.group(1).strip().lower()
    if tag in ("m", "man", "boy", "男", "男声"):
        return "m"
    if tag in ("w", "f", "woman", "girl", "女", "女声"):
        return "f"
    # 常见人名按性别推断（听力原文里的角色名）
    _MALE = {"tom", "bob", "david", "john", "peter", "mike", "jack", "oliver",
             "harry", "man", "mr", "boy", "interviewer"}
    _FEMALE = {"ann", "anna", "sarah", "linda", "mary", "jane", "kate", "lucy",
               "emma", "sophia", "nancy", "woman", "mrs", "ms", "girl"}
    if tag in _MALE:
        return "m"
    if tag in _FEMALE:
        return "f"
    return ""


def strip_speaker(text: str) -> str:
    """去掉说话人标记。

    真实听力原文是**多轮对话**，标记出现在句中而不仅是句首：
        "M: Do I need a card? W: Yes. You'll get your card this afternoon."
    只剥句首的话，"W:" 会被念出来，所以要**在所有位置**剥。

    但也不能全剥："Grade A: excellent" 这种正文里的用法要保留。
    区分办法是看标记后面跟的是什么——说话人标记后面一定是**内容**，
    而 "Grade A:" 这种后面跟的是评价词。这里用启发式：
    标记出现在句首、或者前面刚结束一个句子（后面跟着句末标点）时才算说话人。
    """
    s = text or ""
    if not s:
        return ""
    out = []
    # 按"句末标点 + 空白"切成小段，每段独立判断是否为说话人开头
    chunks = re.split(r"(?<=[.!?。！？…\"'”’)\]】」》])\s+", s)
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        # 反复剥：有些原文写成 "Interviewer: Mr. Smith: Hello"
        prev = None
        while prev != chunk:
            prev = chunk
            chunk = _SPEAKER_TAG.sub("", chunk, count=1).strip()
        if chunk:
            out.append(chunk)
    return " ".join(out)


def split_sentences(text: str) -> list[str]:
    """把一段文本切成句子（保留原有标点与说话人标记）。

    用于两处：
    1. 音频分片——每句合成一个音频文件，前端逐句播放可以精确高亮跟随；
    2. 超过长度上限的长句再按从句/逗号继续切。

    **说话人标记必须保留在句首**：听力原文要求区分 M（男声）/ W（女声），
    而 "W: Yes. You'll get your card this afternoon." 切句后会变成
    "W: Yes." 和 "You'll get your card this afternoon." 两句——
    第二句如果丢了 "W:"，朗读时就听不出是谁在说话，整段对话变成
    一个人在自言自语。所以这里按说话人把对话分组，组内句子继承该说话人。
    """
    s = (text or "").strip()
    if not s:
        return []

    # 先按说话人把对话分组
    groups: list[tuple[str, list[str]]] = []
    cur_speaker = ""
    cur_buf: list[str] = []
    # 按"句末标点 + 空白"切，但说话人标记作为独立的分隔点
    chunks = re.split(r"(?<=[.!?。！？…\"'”’)\]】」》])\s+", s)
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        m = _SPEAKER_TAG.match(chunk)
        if m:
            # 这一段以说话人标记开头 → 归到新的说话人组
            if cur_buf:
                groups.append((cur_speaker, cur_buf))
            cur_buf = []
            speaker = chunk[: m.end()].strip()
            rest = chunk[m.end():].strip()
            cur_speaker = speaker
            if rest:
                cur_buf.append(rest)
        else:
            cur_buf.append(chunk)
    if cur_buf:
        groups.append((cur_speaker, cur_buf))

    out: list[str] = []
    for speaker, parts in groups:
        joined = " ".join(parts).strip()
        if not joined:
            continue
        # 组内再按句号切分，每句都带上说话人前缀
        pieces = [p.strip() for p in _SENT_SPLIT.split(joined) if p and p.strip()]
        if not pieces:
            pieces = [joined]
        # 合并过短的碎片（"Yes." 单独成句太碎，会让合成和播放都显得跳跃）
        merged: list[str] = []
        for p in pieces:
            if merged and len(merged[-1]) < 12 and len(p) < 12:
                merged[-1] = merged[-1] + " " + p
            else:
                merged.append(p)
        for i, p in enumerate(merged):
            # 只给组内第一句加前缀，其余句子靠 data-gender 属性继承
            out.append(f"{speaker} {p}" if (speaker and i == 0) else p)
    return out


def _split_long(text: str, limit: int = _CHUNK_LIMIT) -> list[str]:
    """把超长的句子按逗号/分号切成小块，每块不超过 limit 字符。

    只在确实超限时才切，正常句子原样保留，避免读出来一顿一顿的。
    """
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    # 先按从句边界切
    pieces = re.split(r"(?<=[,;:—–])\s+", text)
    chunks: list[str] = []
    buf = ""
    for p in pieces:
        if not p:
            continue
        if not buf:
            buf = p
        elif len(buf) + 1 + len(p) <= limit:
            buf = buf + " " + p
        else:
            chunks.append(buf)
            buf = p
        # 单个从句本身就超限 → 按词硬切
        while len(buf) > limit:
            cut = buf.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            chunks.append(buf[:cut].strip())
            buf = buf[cut:].strip()
    if buf:
        chunks.append(buf)
    return [c for c in chunks if c]


# --------------------------------------------------------------------------
# 网络合成
# --------------------------------------------------------------------------

# 候选语音端点：按顺序尝试，第一个可用的就用。
#
# 为什么要有多个：不同部署环境的出网能力不一样。
# * 本机开发：走 HTTP_PROXY 代理，能访问 Google
# * 线上沙箱：直连，Google 的 TTS 端点常常不可达，但有道词典这类
#   国内站点通常可达
# 所以这里每种端点都配了"带代理"和"直连"两种尝试方式，
# 哪种能用就用哪种，接口不可用时前端自动回退浏览器朗读。
_TTS_ENDPOINTS = {
    # 名称: (url 构造, 是否需要 Referer)
    "google": ("https://translate.google.com/translate_tts?ie=UTF-8&client=gtx&tl={tl}&q={q}", True),
    "google-tw": ("https://translate.google.com/translate_tts?ie=UTF-8&client=tw-ob&tl={tl}&q={q}", True),
    "google-chrome": ("https://translate.google.com/translate_tts?ie=UTF-8&client=dict-chrome-ex&tl={tl}&q={q}", True),
}

# 微软 Edge 的在线语音合成端点。
#
# 这是沙箱环境里唯一稳定的自然语音来源（Google 的端点在沙箱内全部超时，
# 有道的 dictvoice 对整句返回 500，只有这个通）。
# 它用的是 WebSocket + 二进制帧协议，比 HTTP 麻烦，但音质是真正的
# 神经网络音色，比浏览器自带的合成器自然得多。
_BING_TOKEN = "6A5AA1D4EAFF4E9FB37E23D68491D6F4"
_BING_VOICE_LIST = (
    "https://speech.platform.bing.com/consumer/speech/synthesize/readaloud/voices/list"
    f"?trustedclienttoken={_BING_TOKEN}"
)
_BING_SYNTH = (
    "https://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1"
    f"?trustedclienttoken={_BING_TOKEN}&SynthesisType=audio"
)

# Edge 音色名 → 微软内部 voice id（en-US 的几个自然音色）
_BING_VOICE_IDS = {
    "en-US": {
        "Aria": "en-US-AriaNeural",
        "Guy": "en-US-GuyNeural",
        "Jenny": "en-US-JennyNeural",
        "Emma": "en-US-EmmaNeural",
        "Andrew": "en-US-AndrewNeural",
        "Brian": "en-US-BrianNeural",
    },
    "en-GB": {
        "Sonia": "en-GB-SoniaNeural",
        "Ryan": "en-GB-RyanNeural",
        "Libby": "en-GB-LibbyNeural",
        "Thomas": "en-GB-ThomasNeural",
    },
    "en-AU": {
        "Natasha": "en-AU-NatashaNeural",
        "William": "en-AU-WilliamNeural",
    },
}
_BING_DEFAULT_VOICE = "en-US-AriaNeural"


def _openers() -> list:
    """构造若干个 opener：默认 opener + 显式走代理 + 显式不走代理。

    线上沙箱没有代理环境变量，本机有；两种都试一遍最省事，
    避免"本地能合成、线上不能"这种环境差异问题。
    """
    ops = []
    try:
        ops.append(("default", urllib.request.build_opener()))
    except Exception:
        pass
    # 显式使用环境里的代理
    try:
        ops.append(("proxy", urllib.request.build_opener(
            urllib.request.ProxyHandler())))
    except Exception:
        pass
    # 显式禁用代理（线上沙箱直连时走这条）
    try:
        ops.append(("direct", urllib.request.build_opener(
            urllib.request.ProxyHandler({}))))
    except Exception:
        pass
    return ops


def _bing_voice_for(lang: str, gender: str = "") -> str:
    """按语言 + 性别挑一个微软神经网络音色。

    听力原文里 "M:" 是男声、"W:" 是女声，读出来要能分辨，
    否则整段对话听上去像一个人在自言自语。
    """
    base = lang.split("-")[0]
    table = _BING_VOICE_IDS.get(lang) or _BING_VOICE_IDS.get(f"{base}-US")
    if not table:
        return _BING_DEFAULT_VOICE

    g = (gender or "").strip().lower()
    if g in ("m", "male", "man"):
        for pref in ("Guy", "Andrew", "Ryan", "Thomas", "William"):
            if pref in table:
                return table[pref]
    elif g in ("f", "female", "woman"):
        for pref in ("Aria", "Jenny", "Emma", "Sonia", "Natasha", "Libby"):
            if pref in table:
                return table[pref]

    # Aria 是微软最自然的女声，适合朗读课文
    for pref in ("Aria", "Sonia", "Natasha", "Jenny", "Emma", "Guy"):
        if pref in table:
            return table[pref]
    return next(iter(table.values()))


def _bing_synth(text: str, lang: str = "en-US", timeout: float = 20.0,
                gender: str = "") -> bytes | None:
    """用微软 Edge 在线语音合成（WebSocket + 二进制帧协议）。

    这是线上沙箱里唯一稳定可用的自然语音来源：Google 的 TTS 端点全部超时，
    有道的 dictvoice 对整句报 500，只有这个端点通。
    音质是真正的神经网络音色（Aria / Guy / Jenny），比浏览器自带的
    合成器自然得多，接近真人朗读。

    协议要点：
    * 连 wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1
    * 先发一段文本帧（含 voice / rate / pitch 等参数）
    * 服务端回二进制帧：开头 2 字节大端是长度，后面是音频数据
    * 收到 0x00 0x00 表示结束
    """
    try:
        import websocket  # 延迟导入，没装也不影响其它端点
    except Exception:
        return None

    voice = _bing_voice_for(lang, gender)
    base = lang.split("-")[0]
    # rate/pitch 用百分比表示：100 为原声
    ws_url = (
        f"wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1"
        f"?TrustedClientToken={_BING_TOKEN}"
        f"&ConnectionId=00000000-0000-0000-0000-000000000000"
        f"&Sec-MS-GEC={_bing_sec_ms_gec()}"
        f"&Sec-MS-GEC-Version=1-130.0.2849.68"
        f"&Sec-MS-GEC-Token={_bing_gec_token()}"
    )
    ssml = (
        f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' "
        f"xml:lang='{lang}'><voice name='{voice}'>"
        f"<prosody rate='+0%' pitch='+2Hz' volume='+0%'>"
        f"{_xml_escape(text)}</prosody></voice></speak>"
    )
    # 文本帧：头部 8 字节 + SSML
    header = b"\x00\x01\x00\x00\x00\x00\x00\x00"
    frame = b"\x10" + len(ssml.encode("utf-8")).to_bytes(4, "big") + ssml.encode("utf-8")

    out = bytearray()
    try:
        # websocket-client 默认会读 HTTP_PROXY/HTTPS_PROXY 环境变量，
        # 本地开发机靠代理才能连上，沙箱里没有代理就直接连，两种都能用。
        ws = websocket.create_connection(
            ws_url, timeout=timeout, enable_multithread=True,
            suppress_origin=True,
        )
        try:
            ws.send(header, opcode=0x2)
            ws.send(frame, opcode=0x2)
            while True:
                data = ws.recv()
                if not data:
                    break
                if isinstance(data, str):
                    continue
                # 音频帧：2 字节大端长度 + 数据
                if len(data) < 2:
                    continue
                size = int.from_bytes(data[:2], "big")
                body = data[2:]
                if size == 0:
                    break
                if body[:1] == b"\x00":
                    break  # 结束标记
                out.extend(body)
                if len(out) > 8 * 1024 * 1024:
                    break
        finally:
            try:
                ws.close()
            except Exception:
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"[tts] bing 合成失败: {type(exc).__name__}: {exc}", flush=True)
        return None

    return bytes(out) if len(out) > 200 else None


def _edge_tts_synth(text: str, lang: str = "en-US", timeout: float = 15.0,
                    gender: str = "") -> bytes | None:
    """用 `edge-tts` 库合成（微软官方维护的实现）。

    这是**首选后端**：微软的神经网络音色（Aria / Guy）音质最好，
    而且能真正区分男声女声——听力原文里"M:"必须男声、"W:"必须女声。

    为什么不用手写的 WebSocket（`_bing_synth`）：Edge 的握手参数
    （Sec-MS-GEC 版本号）会随服务端更新而变化，手写的版本一旦过期
    就会 403 / SSLEOF。`edge-tts` 每次都会带上当前正确的参数，
    所以它比手写实现稳得多（实测本机代理环境下手写 403、库调用正常）。

    注意：库是同步阻塞的，放在线程池里跑，并遵守总预算。
    """
    try:
        import asyncio
        import edge_tts
    except Exception:
        return None

    voice = _bing_voice_for(lang, gender)

    async def _run() -> bytes:
        comm = edge_tts.Communicate(text, voice)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                buf.extend(chunk.get("data", b""))
                if len(buf) > 8 * 1024 * 1024:
                    break
        return bytes(buf)

    try:
        # asyncio.run 不能在已有事件循环里跑，这里用独立线程兜底
        try:
            asyncio.get_running_loop()
            running = True
        except RuntimeError:
            running = False

        def _call() -> bytes:
            # 并发闸门：代理链路扛不住太多并发握手
            if not _EDGE_SEMAPHORE.acquire(timeout=_EDGE_SEM_WAIT):
                raise RuntimeError("等待合成槽位超时")
            try:
                if running:
                    import concurrent.futures
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                        fut = pool.submit(lambda: asyncio.run(_run()))
                        return fut.result(timeout=timeout)
                return asyncio.run(asyncio.wait_for(_run(), timeout=timeout))
            finally:
                _EDGE_SEMAPHORE.release()

        # 代理链路偶发断连（ClientConnectorError / SSLEOF），重试多次
        last_exc: Exception | None = None
        for i in range(5):
            try:
                data = _call()
                if len(data) > 200:
                    return data
                last_exc = RuntimeError("返回空音频")
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
            if i < 4:
                # 指数退避 + 抖动，避免多个线程同时重试又撞上代理
                time.sleep(min(0.5 * (2 ** i), 3.0) * (0.7 + 0.3 * random.random()))
        raise last_exc or RuntimeError("合成失败")
    except Exception as exc:  # noqa: BLE001
        print(f"[tts] edge-tts 合成失败: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
        return None


def _xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;").replace("'", "&apos;"))


def _bing_sec_ms_gec() -> str:
    """Edge 语音接口要求的 GEC 参数（时间戳派生）。"""
    import base64
    ticks = int(time.time() * 1000)
    str_ticks = f"{ticks:,}".replace(",", "")
    return base64.b64encode(
        (str_ticks + "6A5AA1D4EAFF4E9FB37E23D68491D6F4").encode("utf-8")
    ).decode("ascii")


def _bing_gec_token() -> str:
    """Edge 语音接口要求的 GEC token。"""
    import base64
    import hashlib
    ticks = int(time.time() * 30000)
    str_ticks = f"{ticks:,}".replace(",", "")
    digest = hashlib.sha256(
        (str_ticks + "6A5AA1D4EAFF4E9FB37E23D68491D6F4").encode("utf-8")
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def _fetch_curl(url: str, referer: bool, timeout: float = 15.0) -> bytes | None:
    """用 curl 作为传输通道（urllib 的备用方案）。

    为什么要这条：有些部署环境（比如线上沙箱）里，curl 能走通而
    Python 的 urllib 不行——沙箱的出网代理是配在 curl/HTTP 客户端层面的，
    urllib 不走那条路径就会超时。有了这条回退，同一份代码在不同环境
    都能合成出声音，而不是在某个环境里静默失败。
    """
    try:
        cmd = [
            "curl", "-sS", "--compressed",
            "--max-time", str(int(timeout) + 3),
            "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        ]
        if referer:
            cmd += ["-H", "Referer: https://translate.google.com/"]
        cmd.append(url)
        r = subprocess.run(cmd, capture_output=True, timeout=timeout + 6)
        data = r.stdout or b""
        if len(data) > 200:
            return data
    except Exception:
        pass
    return None


def _fetch(url: str, referer: bool, timeout: float = 15.0,
           deadline: float | None = None) -> bytes | None:
    """按 opener 依次尝试，最后再用 curl 兜底。

    `deadline` 是**绝对截止时间**（time.monotonic 基准）。
    必须传，否则一次 `_fetch` 最坏要花 3 × timeout + curl 的时间，
    单个后端的预算就被 opener 数量撑爆了——这正是"接口整体挂住"的来源。
    """
    headers = dict(_UA)
    if referer:
        headers["Referer"] = "https://translate.google.com/"
    req = urllib.request.Request(url, headers=headers)
    for _name, opener in _openers():
        left = timeout
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0.3:
                break
            left = min(left, timeout)
        try:
            with opener.open(req, timeout=left) as resp:
                data = resp.read()
            if data and len(data) > 200:
                return data
        except Exception:
            continue
    # urllib 全挂 → 换 curl 再试一次
    if deadline is not None:
        left = deadline - time.monotonic()
        if left <= 0.5:
            return None
        return _fetch_curl(url, referer, timeout=left)
    return _fetch_curl(url, referer, timeout=timeout)


def _youdao_synth(text: str, lang: str = "en-US", timeout: float = 5.0) -> bytes | None:
    """有道词典发音接口（最后一道保险）。

    它对整句经常返回 500，但对短句偶尔可用；国内网络里几乎总是可达，
    值得一试。返回的也是 mp3。
    """
    try:
        url = ("https://dict.youdao.com/dictvoice?audio="
               + urllib.parse.quote(text) + "&type=1")
        req = urllib.request.Request(url, headers={"User-Agent": _UA["User-Agent"]})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if data and len(data) > 200 and data[:2] not in (b"{}", b"[]"):
            return data
    except Exception:
        pass
    return None


def _download(text: str, lang: str, retries: int = 1, gender: str = "") -> tuple[bytes, str]:
    """合成一段文本的音频。

    返回 (音频数据, 用的后端名)。后端名要带出来：调用方需要知道这段音频
    是不是**带男女音色**的（只有 Bing 能区分），否则宁可不返回、
    让前端用浏览器的男/女声音色兜底。

    端点顺序很重要：**微软 Bing 优先**。线上沙箱里 Google 的 TTS 端点
    全部超时、有道的 dictvoice 对整句报 500，只有 Bing 的 Edge 语音服务
    稳定可达；而在本地开发机上 Bing 又常常被代理拦住、Google 反而通。
    所以两个都试，谁通用谁。

    **整个过程受 `_TOTAL_BUDGET` 总预算约束**：任何后端挂死都不会让请求
    无限期挂住（这正是之前 /api/tts 卡死 70 秒的原因）。

    第一次成功的端点会被记下来（_WORKING_BACKEND），后续合成直接用它，
    避免每次都把不可用的端点重试一遍。
    """
    global _WORKING_BACKEND
    tl = _LANGS.get(lang, "en")
    q = urllib.parse.quote(text)
    g = (gender or "").strip().lower()
    last: Exception | None = None
    deadline = time.monotonic() + _TOTAL_BUDGET

    def _remaining() -> float:
        return deadline - time.monotonic()

    def _attempt(name: str) -> bytes | None:
        # 单后端超时不能超过剩余预算
        budget = max(0.5, min(_PER_BACKEND_TIMEOUT, _remaining()))
        if name == "edge-tts":
            return _edge_tts_synth(text, lang, timeout=budget, gender=gender)
        if name == "bing":
            return _bing_synth(text, lang, timeout=budget, gender=gender)
        if name == "youdao":
            return _youdao_synth(text, lang, timeout=budget)
        spec = _TTS_ENDPOINTS.get(name)
        if not spec:
            return None
        tmpl, ref = spec
        url = tmpl.format(tl=urllib.parse.quote(tl), q=q)
        try:
            # 把截止时间传进去：这个后端（含它的多个 opener 尝试）
            # 必须在预算内结束，不能自己撑成 3 倍超时。
            return _fetch(url, ref, timeout=budget,
                          deadline=time.monotonic() + budget)
        except Exception:
            return None

    # 已经验证可用的后端先试（熔断中的除外）
    if _WORKING_BACKEND and _remaining() > 0.5 and not _backend_blocked(_WORKING_BACKEND):
        if not g or _WORKING_BACKEND in _GENDER_AWARE_BACKENDS:
            data = _attempt(_WORKING_BACKEND)
            if data:
                return data, _WORKING_BACKEND
            _backend_failed(_WORKING_BACKEND)

    for attempt in range(max(1, retries)):
        if _remaining() <= 0.5:
            break
        for name, _tmpl, _ref in _BACKENDS:
            # 指定了性别就只用"能区分男女音色"的后端：
            # 拿一个分不出男女的音频回来，等于没实现 M/W 区分，
            # 还白白多花一次网络往返。不如直接失败，让前端用浏览器音色兜底。
            if g and name not in _GENDER_AWARE_BACKENDS:
                continue
            # 熔断中的后端直接跳过，不浪费预算
            if _backend_blocked(name):
                continue
            if _remaining() <= 0.5:
                break
            try:
                data = _attempt(name)
            except Exception as exc:  # noqa: BLE001
                last = exc
                _backend_failed(name)
                continue
            if data:
                _WORKING_BACKEND = name
                _backend_ok(name)
                return data, name
            last = RuntimeError(f"{name} 返回空音频")
            _backend_failed(name)
        if _remaining() > 0.5:
            time.sleep(min(0.3 * (attempt + 1), max(0.0, _remaining() - 0.5)))
    raise RuntimeError(f"TTS 合成失败: {last}")


def _try_backend(name: str, text: str, tl: str, q: str, lang: str) -> bytes | None:
    """按后端名尝试合成一次。"""
    if name == "bing":
        return _bing_synth(text, lang)
    spec = _TTS_ENDPOINTS.get(name)
    if not spec:
        return None
    tmpl, ref = spec
    url = tmpl.format(tl=urllib.parse.quote(tl), q=q)
    try:
        return _fetch(url, ref)
    except Exception:
        return None


def _cache_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.mp3"


def _cache_meta_path(key: str) -> Path:
    """缓存的后端标记：这个音频是哪个后端合成的。

    必须记下来：指定了性别时，只接受"能区分男女音色"的后端（目前只有 Bing）。
    没有标记的旧缓存一律按"分不出男女"处理，宁可重新合成。
    """
    return CACHE_DIR / f"{key}.bak"


def audio_key(text: str, lang: str = "en-US", gender: str = "") -> str:
    """音频缓存键。

    统一在这里算，`synth_text` / `synth_sentences` / `/api/tts/audio/{key}`
    三处都用同一个函数——之前各算各的，同一句话会落到两个文件，
    "清单说已缓存、实际请求又得联网合成"。
    """
    s = strip_speaker(text) or (text or "").strip()
    g = (gender or "").strip().lower()
    if not g:
        # 带 "M:"/"W:" 的句子自动认性别，保证不同来源算到同一个键
        g = detect_gender(text)
    return hashlib.sha1(f"v2|{lang}|{g}|{s}".encode("utf-8")).hexdigest()


def synth_text(text: str, lang: str = "en-US", gender: str = "") -> bytes | None:
    """把一段文本合成为 mp3 字节流。失败返回 None（调用方负责回退）。

    `gender` 为 "m"/"f" 时会挑对应的男女音色（听力原文 M:/W: 用）。
    指定了性别、但只有"分不出男女"的后端可用时，这里返回 None——
    前端会改用浏览器自带的男/女声音色朗读，比男女一个声强。
    """
    global LAST_ERROR
    s = strip_speaker(text)
    if not s:
        return None

    g = (gender or "").strip().lower()
    if not g:
        g = detect_gender(text)

    key = audio_key(s, lang, g)
    path = _cache_path(key)
    meta = _cache_meta_path(key)
    try:
        if path.exists() and path.stat().st_size > 200:
            # 带性别的缓存必须确认是"能区分男女"的后端合成的
            backend = ""
            try:
                backend = meta.read_text(encoding="utf-8").strip()
            except OSError:
                backend = ""
            if not g or backend in _GENDER_AWARE_BACKENDS:
                return path.read_bytes()
    except OSError:
        pass

    # 并发去重：同一句话同时被请求时只下载一次
    with _inflight_lock:
        ev = _inflight.get(key)
        leader = ev is None
        if leader:
            ev = threading.Event()
            _inflight[key] = ev
    assert ev is not None

    if not leader:
        ev.wait(timeout=45)
        try:
            if path.exists() and path.stat().st_size > 200:
                return path.read_bytes()
        except OSError:
            pass
        return None

    try:
        chunks = _split_long(s)
        if not chunks:
            return None
        parts: list[bytes] = []
        backend = ""
        for c in chunks:
            data, be = _download(c, lang, gender=g)
            if not data:
                raise RuntimeError("合成后端返回空音频")
            backend = be
            parts.append(data)
        audio = b"".join(parts)
        if g and backend not in _GENDER_AWARE_BACKENDS:
            # 这段音频分不出男女声 → 交给前端用浏览器音色朗读
            raise RuntimeError(f"后端 {backend} 不支持男女音色，改用浏览器朗读")
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(audio)
            os.replace(tmp, path)
            meta.write_text(backend, encoding="utf-8")
        except OSError:
            pass  # 缓存失败不影响返回
        return audio
    except Exception as exc:  # noqa: BLE001
        # 记录原因：线上沙箱出网受限等问题只有看日志才能定位
        LAST_ERROR = exc
        print(f"[tts] 合成失败: {type(exc).__name__}: {exc}", flush=True)
        return None
    finally:
        with _inflight_lock:
            _inflight.pop(key, None)
        ev.set()


def synth_sentences(text: str, lang: str = "en-US") -> list[dict]:
    """把文本切成句子并逐句合成。

    返回 [{"text": 句子, "url": 音频地址, "cached": bool}, ...]
    前端拿到后按顺序播放，可以精确地做"读到哪句高亮哪句"。
    某句合成失败时该句 url 为 None，前端用浏览器朗读兜底。
    """
    out: list[dict] = []
    for s in split_sentences(text):
        key = audio_key(s, lang)
        path = _cache_path(key)
        cached = False
        try:
            cached = path.exists() and path.stat().st_size > 200
        except OSError:
            cached = False
        out.append({
            "text": s,
            "url": f"/api/tts/audio/{key}.mp3" if cached else None,
            "cached": cached,
        })
    return out
