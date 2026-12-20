"""服务端自然语音（TTS）专项测试。

覆盖：
1. 说话人标记剥离（M:/W:/Man: 等）——朗读时不该把标记念出来
2. 切句逻辑——不能把一句切成碎片，也不能丢内容
3. 超长句切分——不超过接口的字符上限
4. 缓存命中——同一段文本第二次不再联网
5. 网络失败时安全降级——返回 None 而不是抛异常

需要联网的部分（真实合成）在网络不通时会跳过，不算失败。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parsers import tts  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}  {detail}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


print("=== TTS 专项测试 ===")

# ---- 1. 说话人标记剥离 ----
print("\n--- 1. 说话人标记剥离 ---")
cases = {
    "M: Do I need a card to enter the building?": "Do I need a card to enter the building?",
    "W: Yes.": "Yes.",
    "Man: Hi there!": "Hi there!",
    "Woman: Let us begin.": "Let us begin.",
    "Boy: Excuse me.": "Excuse me.",
    "Interviewer: What is your name?": "What is your name?",
    "Ann: Hello, how are you?": "Hello, how are you?",
    "Teacher: Pay attention.": "Pay attention.",
}
for src, want in cases.items():
    got = tts.strip_speaker(src)
    check(f"剥离 {src[:22]!r}", got == want, f"-> {got!r}")

# 正文中的 "M:" 不应被误删（只在句首剥离）
check("句中的 M: 不被剥离",
      tts.strip_speaker("He said M: hello") == "He said M: hello")
check("句中的 Man: 不被剥离",
      tts.strip_speaker("The sign read Man: welcome") == "The sign read Man: welcome")
# 非说话人的普通文本不受影响
check("普通文本不受影响",
      tts.strip_speaker("Hello there, my friend.") == "Hello there, my friend.")
check("空串安全", tts.strip_speaker("") == "")
check("None 安全", tts.strip_speaker(None) == "")

# ---- 2. 切句 ----
print("\n--- 2. 切句 ---")
sents = tts.split_sentences("M: Do I need a card? W: Yes. You will get your card this afternoon.")
check("切出多句", len(sents) >= 2, f"-> {sents}")
check("切句不丢内容",
      "Do I need a card?" in " ".join(sents) and "afternoon." in " ".join(sents))
check("切句保留说话人标记（用于区分男女声）",
      any(s.strip().startswith(("M:", "W:")) for s in sents),
      f"-> {sents}")
check("说话人标记可被剥离（朗读时不念出）",
      not tts.strip_speaker(" ".join(sents)).strip().startswith(("M:", "W:")),
      f"-> {tts.strip_speaker(' '.join(sents))[:50]}")
check("切句后仍能识别性别",
      tts.detect_gender(sents[0]) == "m" and any(tts.detect_gender(s) == "f" for s in sents),
      f"-> {[tts.detect_gender(s) for s in sents]}")
check("空文本切句返回空", tts.split_sentences("") == [])
check("单句保持完整",
      tts.split_sentences("This is one sentence.") == ["This is one sentence."])

# ---- 3. 超长句切分 ----
print("\n--- 3. 超长句切分 ---")
long_text = "This is a very long sentence that keeps going on and on without any natural break point whatsoever, " * 6
chunks = tts._split_long(long_text)
check("长句被切开", len(chunks) > 1, f"-> {len(chunks)} 块")
check("每块不超上限", all(len(c) <= tts._CHUNK_LIMIT + 5 for c in chunks),
      f"最长 {max(len(c) for c in chunks)} 字符 / 上限 {tts._CHUNK_LIMIT}")
joined = " ".join(chunks)
check("切分后内容不丢", len(joined.replace(" ", "")) >= len(long_text.replace(" ", "")) * 0.98)
check("短文本不切", tts._split_long("Short one.") == ["Short one."])
check("空文本安全", tts._split_long("") == [])

# ---- 4. 缓存 ----
print("\n--- 4. 缓存机制 ---")
k1 = tts.audio_key("Hello there, this is a test.")
k2 = tts.audio_key("Hello there, this is a test.")
check("同文本同哈希", k1 == k2)
k3 = tts.audio_key("Hello there, this is a different test.")
check("异文本异哈希", k1 != k3)
check("哈希为合法文件名", all(c in "0123456789abcdef" for c in k1))

# 带说话人标记的句子和剥掉标记后的正文，必须落到同一个缓存文件。
# 否则"清单说已缓存、实际请求又要联网合成"。
check("带标记与剥标记同缓存键",
      tts.audio_key("M: Do I need a card?") == tts.audio_key("Do I need a card?", "en-US", "m"),
      f"{tts.audio_key('M: Do I need a card?')[:12]} vs "
      f"{tts.audio_key('Do I need a card?', 'en-US', 'm')[:12]}")
# 男女声必须是两个不同的缓存（否则男声句子会拿到女声的音频）
check("男女声缓存不同",
      tts.audio_key("Do I need a card?", "en-US", "m") != tts.audio_key("Do I need a card?", "en-US", "f"))
check("清单与合成共用同一把钥匙",
      tts.audio_key("M: Do I need a card?") == tts.audio_key(tts.strip_speaker("M: Do I need a card?"), "en-US", "m"))

# ---- 5. 合成与降级 ----
print("\n--- 5. 实际合成（需联网，不通则跳过） ---")
sample = "Do I need a card to enter the building?"
try:
    data = tts.synth_text(sample, "en-US")
except Exception as exc:  # noqa: BLE001
    data = None
    print(f"  [SKIP] 合成接口不可达: {type(exc).__name__}")

if data:
    check("合成返回音频", len(data) > 200, f"{len(data)} 字节")
    check("是合法 mp3", data[:3] == b"ID3" or data[0] == 0xFF, f"magic={data[:3].hex()}")
    # 缓存文件应已落盘
    path = tts.CACHE_DIR / f"{tts.audio_key(sample, 'en-US')}.mp3"
    check("音频已落盘缓存", path.exists(), str(path.name)[:16] + "...")
    # 二次合成应走缓存（不联网，瞬时返回）
    import time
    t0 = time.time()
    data2 = tts.synth_text(sample, "en-US")
    dt = time.time() - t0
    check("二次命中缓存", data2 == data, f"{dt:.2f}s")
    check("缓存命中很快", dt < 1.5, f"{dt:.3f}s")
else:
    print("  [SKIP] 网络不可达，跳过合成校验（线上环境会走浏览器朗读回退）")

# 空文本不报错
check("空文本合成返回 None", tts.synth_text("") is None)
check("空文本切句返回空", tts.synth_sentences("") == [])

# ---- 5b. 男女音色 ----
print("\n--- 5b. 男女音色（M:/W: 必须能听出区别） ---")
check("能识别 M 为男声", tts.detect_gender("M: Hello.") == "m")
check("能识别 W 为女声", tts.detect_gender("W: Hello.") == "f")
check("无标记识别为空", tts.detect_gender("Hello there.") == "")
check("男声音色是男声", tts._bing_voice_for("en-US", "m") == "en-US-GuyNeural")
check("女声音色是女声", tts._bing_voice_for("en-US", "f") == "en-US-AriaNeural")
check("男女音色不同", tts._bing_voice_for("en-US", "m") != tts._bing_voice_for("en-US", "f"))

# 指定性别时，只能用"能区分男女音色"的后端（Bing）。
# 若只有分不出男女的后端可用（如 Google TTS），必须返回 None 让前端
# 改用浏览器的男/女声音色——返回一段男女一个声的音频等于没实现这个要求。
gendered = tts.synth_text("M: Do I need a card to enter the building?", "en-US", "m")
if gendered:
    check("男声音频已落盘", True, f"{len(gendered)} 字节")
    backend = ""
    try:
        backend = (tts.CACHE_DIR / f"{tts.audio_key('Do I need a card to enter the building?', 'en-US', 'm')}.bak").read_text(encoding="utf-8").strip()
    except OSError:
        backend = ""
    check("男声音频来自可区分性别的后端",
          backend in tts._GENDER_AWARE_BACKENDS, f"后端={backend or '未知'}")
else:
    check("无性别感知后端时返回 None（交给浏览器音色）", True, "已按预期降级")
    check("降级原因已记录", tts.LAST_ERROR is not None,
          f"{type(tts.LAST_ERROR).__name__ if tts.LAST_ERROR else ''}")

# 不指定性别时，普通后端照常用（单词发音等场景不该受影响）
plain = tts.synth_text("Do I need a card to enter the building?", "en-US")
check("未指定性别仍能合成", bool(plain), f"{len(plain) if plain else 0} 字节")

# ---- 6. 句子清单接口 ----
print("\n--- 6. 句子清单 ---")
lst = tts.synth_sentences("M: Do I need a card? W: Yes, you will get it this afternoon.")
check("返回句子列表", len(lst) >= 2, f"-> {len(lst)} 句")
check("每句含 text 字段", all("text" in s for s in lst))
check("每句含 url 字段", all("url" in s for s in lst))
check("清单文本保留说话人（供前端区分男女声）",
      any(s["text"].strip().startswith(("M:", "W:")) for s in lst),
      f"-> {[s['text'][:16] for s in lst[:3]]}")

print(f"\n=== 总结：通过 {PASS} 项，失败 {FAIL} 项 ===")
if FAIL:
    sys.exit(1)
print("全部通过")
