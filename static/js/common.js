/* 访问码透传：部署平台按 URL 上的 sharecode 参数做外层校验。
 * 首页点「进入讲评」等站内跳转原先只带 examId，把 sharecode 丢了，
 * 结果讲评页被拦成 403「链接不完整」，表现为"系统打不开 / 看不到更新"。
 * 这里统一：进入任意页面时记住 sharecode，并给站内链接与所有 fetch 自动补上。 */
(function () {
  const q = new URLSearchParams(location.search);
  const code = q.get("sharecode");
  if (code) {
    try { sessionStorage.setItem("sharecode", code); } catch (e) {}
  }
  function getCode() {
    if (code) return code;
    try { return sessionStorage.getItem("sharecode") || ""; } catch (e) { return ""; }
  }
  window.getShareCode = getCode;
  // 给站内相对地址补 sharecode（幂等）
  window.withShareCode = function (url) {
    const c = getCode();
    if (!c || typeof url !== "string") return url;
    if (/(^|&)sharecode=/.test(url)) return url;
    // 只处理站内路径，绝不改写外部链接
    if (!/^\/(?!\/)/.test(url)) return url;
    return url + (url.includes("?") ? "&" : "?") + "sharecode=" + encodeURIComponent(c);
  };
  // 页面加载后重写所有站内 <a href>（含动态生成前先挂钩 MutationObserver）
  function patchLinks(root) {
    root.querySelectorAll("a[href^='/']").forEach(a => {
      const h = a.getAttribute("href");
      if (h && !h.startsWith("//")) a.setAttribute("href", window.withShareCode(h));
    });
  }
  document.addEventListener("DOMContentLoaded", () => patchLinks(document));
  if (window.MutationObserver) {
    new MutationObserver(muts => {
      muts.forEach(m => m.addedNodes && m.addedNodes.forEach(n => {
        if (n.nodeType === 1) {
          if (n.matches && n.matches("a[href^='/']")) patchLinks(n.parentNode || document);
          else if (n.querySelectorAll) patchLinks(n);
        }
      }));
    }).observe(document.documentElement, { childList: true, subtree: true });
  }
  // 自动给所有 fetch 的地址补 sharecode
  const _fetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    let target = input;
    if (typeof input === "string") {
      target = window.withShareCode(input);
    } else if (input && typeof input.url === "string" && /^\/(?!\/)/.test(input.url)) {
      target = new Request(window.withShareCode(input.url), input);
    }
    return _fetch(target, init);
  };
})();

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    ...options,
  });
  if (res.status === 401) {
    // 服务端访问码校验失败：回到首页重新输入访问码
    sessionStorage.removeItem("accessOk");
    if (!/index\.html$/.test(location.pathname)) {
      location.href = window.withShareCode("/index.html?need=1");
      return new Promise(() => {});
    }
    const gate = document.getElementById("accessGate");
    if (gate) gate.style.display = "flex";
    throw new Error("需要访问码");
  }
  if (!res.ok) {
    let msg = res.statusText;
    try { const d = await res.json(); msg = d.detail || msg; } catch (e) {}
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

function toast(msg) {
  let el = document.getElementById("toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "toast";
    el.className = "toast";
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove("show"), 2200);
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

// 题干里的空格（____）高亮显示，学生一眼能看到要填的位置
// 占位符（␞41␞）放在最后替换，避免被下划线规则二次包裹
function stemHtml(s) {
  let html = escapeHtml(s).replace(/_{3,}/g, '<span class="blank-mark">____</span>');
  html = html.replace(/␞(\d{1,3})␞/g, '<span class="blank-mark">____</span>');
  return html;
}

/* 语篇里的待填空位。
 *
 * 解析层已经把每个空号精确定位并写成占位符 "␞41␞"，前端直接照着渲染。
 *
 * 为什么要占位符而不是猜数字：原来的做法是"语篇里出现某个数字，
 * 且该数字在空号表里 → 画成空格"。可要是正文里有个数字恰好等于某个
 * 空号（比如完形第 50 空，正文提到 "50 years"），那个数字就会被误画成
 * 空格。现在解析层直接给出空号位置，正文里的数字一律原样显示，
 * 不会再有"数字变空格"的误伤。
 *
 * 兼容旧数据：语篇里没有占位符时，才退回按题号表匹配（老卷子仍能看）。
 */
function passageHtml(text, type, blankNums) {
  const raw = String(text);
  let html = escapeHtml(raw);
  // 下划线形式的空号（语法填空原文里就是下划线）
  html = html.replace(/_{3,}/g, '<span class="blank-mark">____</span>');
  // 旧数据兜底：没有占位符时才按题号表匹配
  if (!/␞\d{1,3}␞/.test(raw)) {
    const fillTypes = ["cloze", "seven_choose_five", "fill", "short_text_fill", "listening_d", "fill_blank"];
    if (fillTypes.indexOf(type) >= 0) {
      const nums = (blankNums && blankNums.length) ? blankNums : null;
      html = html.replace(/(?<![\d.])(\d{1,3})(?![\d])/g, (m, num) => {
        if (nums && !nums.includes(Number(num))) return m;
        return `<span class="blank-mark" data-blank="${num}"><span class="blank-no">${num}</span>____</span>`;
      });
    }
  }
  html = html.replace(/␞(\d{1,3})␞/g, '<span class="blank-mark" data-blank="$1"><span class="blank-no">$1</span>____</span>');
  return html;
}

function typeName(t) {
  return {
    reading: "阅读理解", cloze: "完形填空", seven_choose_five: "七选五",
    listening: "听力", writing: "写作", translation: "翻译",
    fill: "填空", choice: "单选", other: "其他", tf: "阅读判断",
    grammar_choice: "语法选择", sentence_complete: "完成句子",
    word_form: "词形变化", reading_tf: "阅读判断",
    short_text_fill: "短文填空", reading_answer: "回答问题",
  }[t] || "其他";
}
// 去掉板块标题里的括号说明与行首中文序号：如「A．听句子（本题共 5 小题…）」「五、阅读判断」
function cleanSectionTitle(name) {
  if (!name) return "";
  return String(name)
    .replace(/^[一二三四五六七八九十百]+[、.]\s*/, "")
    .replace(/^[A-Z][．.、]\s*/, "")
    .replace(/[（(][^（）()]*[）)]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}
// 听力板块（听句子/听对话/听短文/听填信息/情景对话）归入「听力应用」大板块
var _LISTENING_PARTS = ["listening_a", "listening_b", "listening_c", "listening_d", "listening_e"];
// 读写综合：回答问题 + 书面表达 归入同一大板块
var _READWRITE_PARTS = ["reading_answer", "writing"];
// 阅读理解各篇（A/B/C/判断）归入「阅读理解」大板块
var _READING_PARTS = ["reading_a", "reading_b", "reading_c", "reading_tf"];
var _CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"];
function parentSection(q) {
  var mid = (q && (q.module_id || q._module_id)) || "";
  if (_LISTENING_PARTS.indexOf(mid) >= 0) return "听力应用";
  if (_READWRITE_PARTS.indexOf(mid) >= 0) return "读写综合";
  if (_READING_PARTS.indexOf(mid) >= 0) return "阅读理解";
  return cleanSectionTitle(sectionName(q));
}
// 大板块显示名：严格按卷面出现顺序顺延贴中文序号（order 为 0 起的下标），
// 不按题型写死序号，避免不同学段题型顺序不同导致序号重复/错位。
function parentLabel(parent, order) {
  // 先剥掉后端标题自带的中文序号前缀，避免序号重复（如"二、二、语法选择"）
  var base = String(parent).replace(/^[一二三四五六七八九十百]+[、.]\s*/, "").replace(/^[A-Z][．.、]\s*/, "");
  var num = _CN_NUM[order] || (order + 1);
  return num + "、" + base;
}
function subSection(q) {
  return cleanSectionTitle(sectionName(q));
}
// 板块显示名：优先用试卷实际大题标题（去括号说明），兜底用 typeName
function sectionName(q) {
  if (q && q.section_title && q.section_title.trim()) return cleanSectionTitle(q.section_title);
  return typeName(q && q.type);
}

function sourceTag(src) {
  if (src === "original" || src === "paper") return '<span class="tag tag-original">原卷答案</span>';
  if (src === "bank") return '<span class="tag tag-original">题库解析</span>';
  if (src === "ai_verified") return '<span class="tag tag-original">已校验</span>';
  if (src === "manual") return '<span class="tag tag-manual">人工修正</span>';
  return '<span class="tag tag-ai">AI生成·待复核</span>';
}
