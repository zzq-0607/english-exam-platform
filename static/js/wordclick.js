/**
 * 讲评页单词点击交互模块
 * - 自动把英文文本中的单词包装成可点击 span
 * - 点击单词：弹出翻译卡片（释义 + 重点短语搭配），不自动收藏
 * - 只有点击「朗读」按钮才朗读，只有点击「收藏」按钮才加入生词本
 */
(function () {
  const cache = {};          // 单词查询结果缓存
  let popover = null;        // 弹出卡片
  let currentSpan = null;    // 当前选中的单词 span
  let speakSentMode = false; // 句子朗读模式：点击单词改为朗读所在整句

  function ensurePopover() {
    if (popover) return popover;
    popover = document.createElement("div");
    popover.id = "wordPopover";
    popover.style.cssText = `
      position:absolute;z-index:1000;display:none;max-width:320px;min-width:220px;
      background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px 16px;
      box-shadow:0 8px 30px rgba(0,0,0,.15);font-size:14px;line-height:1.6;
    `;
    document.body.appendChild(popover);
    // 点击别处时关闭
    document.addEventListener("mousedown", e => {
      if (popover && !popover.contains(e.target) && !e.target.classList.contains("clickable-word")) {
        closePopover();
      }
    });
    return popover;
  }

  function closePopover() {
    if (popover) popover.style.display = "none";
    if (currentSpan) currentSpan.classList.remove("selected");
    currentSpan = null;
  }

  /* 朗读单词。
   *
   * 优先走服务端的自然语音合成（mp3），因为浏览器自带的 Web Speech
   * 用的是系统音色（Windows 的 "Microsoft David" 语调平直，听着像机器人），
   * 而且音色表异步加载、不同设备音色不一样。
   * 服务端不可用时回退到 Web Speech，保证任何环境都能读。
   */
  function speak(word) {
    const text = String(word || "").trim();
    if (!text) return;
    // 只有点击时才调用，绝不自动朗读
    if (!window.OFFLINE_REVIEW) {
      fetch(`/api/tts?text=${encodeURIComponent(text)}&lang=en-US`)
        .then(res => (res.ok ? res.blob() : Promise.reject(new Error("tts failed"))))
        .then(blob => {
          if (!blob || blob.size < 200) throw new Error("empty audio");
          const url = URL.createObjectURL(blob);
          const a = new Audio(url);
          a.onended = () => URL.revokeObjectURL(url);
          a.play().catch(() => speakFallback(text));
        })
        .catch(() => speakFallback(text));
      return;
    }
    speakFallback(text);
  }

  function speakFallback(text) {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "en-US";
    u.rate = 0.85;
    window.speechSynthesis.speak(u);
  }

  async function query(word) {
    const key = word.toLowerCase();
    if (cache[key]) return cache[key];
    // 离线导出版：注入本地词库查询函数，完全不联网
    if (typeof window.WordLookup === "function") {
      try { cache[key] = await window.WordLookup(word); }
      catch (e) { cache[key] = { word, found: false, meaning: "未收录", phrases: [] }; }
      return cache[key];
    }
    try {
      const res = await fetch("/api/word?word=" + encodeURIComponent(word));
      cache[key] = await res.json();
    } catch (e) {
      cache[key] = { word, found: false, meaning: "查询失败", phrases: [] };
    }
    return cache[key];
  }

  async function isFavorited(word) {
    const key = String(word || "").toLowerCase();
    if (!key) return false;
    if (window.OFFLINE_REVIEW) {
      try {
        const fav = JSON.parse(localStorage.getItem("offlineVocab") || "{}");
        return !!fav[key];
      } catch (e) { return false; }
    }
    try {
      const res = await fetch("/api/vocab");
      const v = await res.json();
      return !!(v.words || {})[key];
    } catch (e) { return false; }
  }

  async function onWordClick(span, word) {
    const p = ensurePopover();
    if (currentSpan && currentSpan !== span) currentSpan.classList.remove("selected");
    currentSpan = span;
    span.classList.add("selected");

    // 定位：显示在单词下方
    const rect = span.getBoundingClientRect();
    p.style.display = "block";
    p.innerHTML = '<div style="color:#64748b">查询中…<span style="font-size:12px">（生词首次查询会联网检索）</span></div>';
    let left = rect.left + window.scrollX;
    let top = rect.bottom + window.scrollY + 8;
    const maxLeft = window.scrollX + document.documentElement.clientWidth - 340;
    if (left > maxLeft) left = maxLeft;
    if (left < 8) left = 8;
    p.style.left = left + "px";
    p.style.top = top + "px";

    const d = await query(word);
    // 防止点击了别的词后旧结果覆盖
    if (currentSpan !== span) return;

    const phrasesHtml = d.phrases && d.phrases.length
      ? `<div style="margin-top:10px;padding-top:10px;border-top:1px solid #e2e8f0">
           <div style="font-size:12px;color:#64748b;margin-bottom:6px;font-weight:600">重点短语搭配</div>
           ${d.phrases.map(ph => `<div style="padding:3px 0;color:#1d4ed8;cursor:pointer" class="phrase-item">${escapeHtmlSafe(ph)}</div>`).join("")}
         </div>`
      : "";

    const phoneticHtml = d.phonetic
      ? `<span style="color:#64748b;font-size:13px;font-weight:400">/${escapeHtmlSafe(d.phonetic)}/</span>` : "";
    const meaningHtml = escapeHtmlSafe(d.meaning).replace(/\n/g, "<br>");
    const found = d.found !== false;
    // 未收录时不要用「正确答案」的绿色，改为灰色说明，并给出替代建议
    const meaningBlock = found
      ? `<div style="color:#16a34a;font-weight:600;line-height:1.7">${meaningHtml}</div>`
      : `<div style="color:#94a3b8;line-height:1.7">暂未查到释义，可结合上下文推测，或加入生词本课后统一讲解。</div>`;
    const sourceHint = d.source === "online"
      ? '<div style="font-size:11px;color:#94a3b8;margin-top:4px">在线词典释义</div>'
      : d.source === "ai"
        ? '<div style="font-size:11px;color:#94a3b8;margin-top:4px">AI 生成释义</div>'
        : d.source === "stem"
          ? '<div style="font-size:11px;color:#94a3b8;margin-top:4px">按词形变化匹配</div>'
          : "";
    p.innerHTML = `
      <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;flex-wrap:wrap">
        <strong style="font-size:17px;color:#1e293b">${escapeHtmlSafe(d.word)}</strong>
        ${phoneticHtml}
        <button id="speakBtn" title="朗读" style="cursor:pointer;border:none;background:#eff6ff;color:#2563eb;
          border-radius:6px;padding:4px 10px;font-size:13px;margin-left:auto">🔊 朗读</button>
        <button id="favBtn" title="收藏到生词本" style="cursor:pointer;border:none;background:#fef3c7;color:#d97706;
          border-radius:6px;padding:4px 10px;font-size:13px">⭐ 收藏</button>
      </div>
      ${meaningBlock}
      ${sourceHint}
      ${phrasesHtml}
    `;
    const favBtn = document.getElementById("favBtn");
    document.getElementById("speakBtn").onclick = e => { e.stopPropagation(); speak(d.word); };
    isFavorited(d.word).then(yes => {
      if (currentSpan === span && favBtn.isConnected) {
        favBtn.dataset.saved = yes ? "1" : "0";
        favBtn.textContent = yes ? "✓ 已收藏" : "⭐ 收藏";
      }
    });
    favBtn.onclick = async e => {
      e.stopPropagation();
      if (favBtn.dataset.saved === "1") {
        favBtn.textContent = "✓ 已收藏";
        return;
      }
      if (window.OFFLINE_REVIEW) {
        // 离线版：只在这里存到浏览器本地，不在点击单词时自动存
        let fav = JSON.parse(localStorage.getItem("offlineVocab") || "{}");
        fav[d.word.toLowerCase()] = { meaning: d.meaning, phonetic: d.phonetic || "", phrases: d.phrases || [] };
        localStorage.setItem("offlineVocab", JSON.stringify(fav));
        favBtn.dataset.saved = "1";
        favBtn.textContent = "✓ 已收藏";
        return;
      }
      try {
        await fetch("/api/vocab/add", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ word: d.word, meaning: d.meaning, phonetic: d.phonetic || "", phrases: d.phrases || [], addedAt: new Date().toISOString() })
        });
        favBtn.dataset.saved = "1";
        favBtn.textContent = "✓ 已收藏";
      } catch (err) { favBtn.textContent = "收藏失败"; }
    };
    p.querySelectorAll(".phrase-item").forEach(el => {
      el.onclick = () => speak(el.textContent.split(" ")[0]);
    });
  }

  function escapeHtmlSafe(s) {
    return String(s ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[c]));
  }

  /**
   * 把容器内的纯文本节点中的英文单词转成可点击 span
   * 保留 HTML 结构，只处理文本节点
   */
  function makeWordsClickable(root) {
    const skipTags = new Set(["SCRIPT", "STYLE", "BUTTON", "SELECT", "INPUT", "TEXTAREA"]);
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        if (node.parentElement && skipTags.has(node.parentElement.tagName)) return NodeFilter.FILTER_REJECT;
        // 只处理含英文的文本
        if (!/[a-zA-Z]/.test(node.nodeValue)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    const textNodes = [];
    while (walker.nextNode()) textNodes.push(walker.currentNode);

    textNodes.forEach(node => {
      const text = node.nodeValue;
      const frag = document.createDocumentFragment();
      // 正则：匹配英文单词（含连字符、撇号），其余原样保留
      const re = /[A-Za-z][A-Za-z'\-]*/g;
      let last = 0, m;
      while ((m = re.exec(text)) !== null) {
        if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
        const word = m[0];  // 用 const 捕获当前单词，避免闭包共享 m 变量
        const span = document.createElement("span");
        span.className = "clickable-word";
        span.textContent = word;
        span.setAttribute("data-word", word);
        // 内边距必须是 0：每加 1px，句号前就会多出一格空隙，
        // 英文看起来像 "A business client ."（PDF 里的空格被放大）。
        span.style.cssText = "cursor:pointer;border-radius:3px;padding:0;transition:background .15s";
        span.onmouseenter = () => { if (!span.classList.contains("selected")) span.style.background = "#fef08a"; };
        span.onmouseleave = () => { if (!span.classList.contains("selected")) span.style.background = "transparent"; };
        span.onclick = e => {
          e.stopPropagation();
          // 句子朗读模式：点击单词不再弹释义，而是朗读所在整句。
          // （早期版本无论什么模式都弹翻译卡，导致"句子朗读"按钮形同虚设）
          if (speakSentMode) {
            const sent = span.closest(".passage-sentence");
            if (sent && typeof window.onSentenceClick === "function") { window.onSentenceClick(sent); return; }
          }
          onWordClick(span, word);
        };
        frag.appendChild(span);
        last = m.index + word.length;
      }
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
      node.parentNode.replaceChild(frag, node);
    });
  }

  // 选中态样式
  const style = document.createElement("style");
  style.textContent = ".clickable-word.selected{background:#fbbf24 !important;color:#1e293b;font-weight:600}";
  document.head.appendChild(style);

  // 暴露全局 API
  window.WordClick = {
    apply: (root) => makeWordsClickable(root || document.body),
    close: closePopover,
    speak: speak,
    setSpeakSentMode: v => {
      speakSentMode = !!v;
      // 切到句子朗读模式时收起释义卡，避免挡住正在朗读的句子
      if (speakSentMode) closePopover();
    },
    // 供调试/测试查询当前模式（闭包变量无法从外部直接读）
    getSpeakSentMode: () => speakSentMode
  };
})();
