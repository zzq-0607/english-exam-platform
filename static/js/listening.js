/**
 * 听力模块六个答题组件（指令七 ⑧）
 * 用法：ListeningRender.render(container, question, {mode:'exam'|'practice'|'review'})
 *
 * 不依赖 AI、不要求后端音频文件就绪；audio.url 为空时用占位 UI。
 */
(function () {
  // 内联样式：一份文件就能跑，不用改 style.css
  var css = [
    '.audio-bar{display:flex;align-items:center;gap:12px;padding:10px 14px;background:rgba(30,58,138,0.04);border-radius:6px;margin-bottom:12px;font-size:13px}',
    '.audio-bar .play-btn{background:#1E3A8A;color:#fff;border:none;padding:6px 14px;border-radius:6px;cursor:pointer;font-size:13px;font-weight:600}',
    '.audio-bar .play-btn:disabled{opacity:.45;cursor:not-allowed}',
    '.audio-bar .plays-info{color:#64748B}',
    '.audio-bar .mode-tag{margin-left:auto;background:#F59E0B;color:#fff;padding:2px 8px;border-radius:4px;font-size:11px}',
    '.audio-bar .seg-info{margin-left:8px;color:#64748B;font-size:12px}',
    '.listening-wrap .stem{font-size:14px;line-height:1.7;margin-bottom:10px;color:#0f172a}',
    '.listening-wrap .opts{display:flex;flex-direction:column;gap:8px}',
    '.listening-wrap .opt-btn{display:block;width:100%;padding:12px 16px;border:1px solid #E2E8F0;background:#fff;border-radius:6px;cursor:pointer;text-align:left;font-size:14px}',
    '.listening-wrap .opt-btn:hover{border-color:#1E3A8A}',
    '.listening-wrap .opt-btn.on{border-color:#1E3A8A;background:rgba(30,58,138,0.06);color:#1E3A8A;font-weight:600}',
    '.listening-wrap .opts-img{display:flex;flex-wrap:wrap;gap:16px}',
    '.listening-wrap .img-opt{display:flex;flex-direction:column;align-items:center;gap:4px;cursor:pointer;padding:6px;border-radius:6px;border:2px solid transparent}',
    '.listening-wrap .img-opt.on{border-color:#1E3A8A;background:rgba(30,58,138,0.06)}',
    '.listening-wrap .img-ph{width:120px;height:90px;background:#E3E8F0;border-radius:6px;display:flex;align-items:center;justify-content:center;color:#64748B;font-size:12px}',
    '.listening-wrap .img-label{font-weight:600;color:#0f172a}',
    '.listening-wrap .order-slots{display:flex;flex-direction:column;gap:8px}',
    '.listening-wrap .order-slot{display:flex;align-items:center;gap:10px}',
    '.listening-wrap .order-slot select{padding:6px 12px;border:1px solid #E2E8F0;border-radius:6px;font-size:14px;min-width:100px}',
    '.listening-wrap .tf-row{display:flex;gap:16px}',
    '.listening-wrap .tf-btn{flex:1;padding:14px;border:1px solid #E2E8F0;background:#fff;border-radius:6px;cursor:pointer;font-size:15px}',
    '.listening-wrap .tf-btn.on{border-color:#1E3A8A;background:rgba(30,58,138,0.06);font-weight:600}',
    '.listening-wrap .dictation{display:flex;flex-direction:column;gap:8px}',
    '.listening-wrap .dict-line{display:flex;align-items:center;gap:8px}',
    '.listening-wrap .dict-line input{flex:1;padding:8px 12px;border:1px solid #E2E8F0;border-radius:6px;font-size:14px}',
    '.listening-wrap .rec-area{display:flex;gap:12px;margin:16px 0;flex-wrap:wrap}',
    '.listening-wrap .rec-btn{padding:10px 16px;border:1px solid #E2E8F0;background:#fff;border-radius:6px;cursor:pointer;font-size:13px;font-weight:600}',
    '.listening-wrap .rec-btn:disabled{opacity:.4;cursor:not-allowed}',
    '.listening-wrap .rec-btn:not(:disabled):hover{border-color:#1E3A8A;color:#1E3A8A}',
    '.listening-wrap .rec-status{color:#64748B;font-size:13px;margin-bottom:6px}',
    '.listening-wrap .timer-bar{height:4px;background:#E2E8F0;border-radius:2px;overflow:hidden;margin-top:8px}',
    '.listening-wrap .timer-fill{height:100%;background:#F59E0B;width:0;transition:width .5s}',
    '.listening-wrap .metric-row{display:flex;align-items:center;gap:12px;margin-bottom:10px;font-size:13px}',
    '.listening-wrap .metric-row .bar{flex:1;height:12px;background:#E2E8F0;border-radius:6px;overflow:hidden}',
    '.listening-wrap .fb-text{color:#64748B;font-size:13px;margin-top:8px}',
    '.listening-wrap .empty{color:#94A3B8;font-size:13px;padding:14px;background:#F1F5F9;border-radius:6px}',
    '.listening-wrap .loading{color:#64748B;font-size:13px;padding:10px}',
    '.listening-wrap .prompt{color:#64748B;font-size:13px}',
    '.listening-wrap .seg-bar{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0 10px}',
    '.listening-wrap .seg-chip{padding:4px 10px;border:1px solid #E2E8F0;border-radius:14px;cursor:pointer;font-size:12px;background:#fff;color:#0f172a}',
    '.listening-wrap .seg-chip.played{background:#DCFCE7;border-color:#16A34A;color:#166534}',
    '.listening-wrap .seg-chip.active{background:#1E3A8A;border-color:#1E3A8A;color:#fff}'
  ].join('\n');
  var style = document.createElement('style');
  style.setAttribute('data-listening-module', 'v1');
  style.textContent = css;
  if (!document.querySelector('style[data-listening-module]')) {
    document.head.appendChild(style);
  }

  // 简单 api 封装（如果页面还没定义）
  function _api(url, opts) {
    if (window.api) return window.api(url, opts);
    var o = opts || {};
    return fetch(url, {
      method: o.method || 'GET',
      headers: Object.assign({ 'Content-Type': 'application/json' }, o.headers || {}),
      body: o.body ? (typeof o.body === 'string' ? o.body : JSON.stringify(o.body)) : null,
      credentials: 'same-origin'
    }).then(function (r) { return r.json(); });
  }

  function _curExamId() {
    if (window.CUR && window.CUR.examId) return window.CUR.examId;
    // fallback：从 URL query
    try {
      var u = new URL(location.href);
      return u.searchParams.get('examId') || u.searchParams.get('exam_id') || '';
    } catch (e) { return ''; }
  }

  function _safe(v, d) { return v == null ? d : v; }

  function _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  // 原文是否有效（省略号 / 纯标点 / 空白都算没有原文）
  function _validText(s) {
    return String(s == null ? '' : s).replace(/[.\s…。，,]/g, '').length > 0;
  }

  // 没有听力原文/对话时的中性兜底：只读题干问题，绝不念出答案字母或选项内容
  function _fallbackTranscript(q) {
    if (!q) return '';
    var stem = String(q.stem || '').trim();
    if (!stem) return '';
    return /[.?！？…]$/.test(stem) ? stem : stem + '.';
  }

  var ListeningRender = {
    /**
     * 主入口。
     * @param {HTMLElement} container 挂载容器（会被 innerHTML 覆盖）
     * @param {object} q 题目对象
     * @param {{mode?:string, examId?:string}} opts mode 可为 'exam'|'practice'|'review'
     */
    render: function (container, q, opts) {
      opts = opts || {};
      var type = (q && q.response && q.response.type) || this._inferType(q);
      var mode = opts.mode || 'exam';
      container.innerHTML = '';
      container.classList.add('listening-wrap');
      // 给容器挂 qid，方便录音组件 submit 时读取
      container.setAttribute('data-qid', (q && q.questionId) || '');
      // 讲评模式：题干和选项由右栏题目区渲染，听力组件只留音频播放栏，不重复显示题目
      if (mode === 'review') {
        container.innerHTML = this._audioBar(q, mode);
        this._refreshPlays(container, q);
        return;
      }
      switch (type) {
        case 'choice_image':
          this._choiceImage(container, q, mode); break;
        case 'order':
          this._order(container, q, mode); break;
        case 'tf':
          this._tf(container, q, mode); break;
        case 'dictation':
          this._dictation(container, q, mode); break;
        case 'spoken':
          this._spoken(container, q, mode); break;
        case 'choice_text':
        default:
          this._choiceText(container, q, mode); break;
      }
      // 异步拉一次 plays_get（不阻塞渲染，失败不影响 UI）
      this._refreshPlays(container, q);
    },

    _inferType: function (q) {
      if (!q) return 'choice_text';
      var t = String(q.type || '').toLowerCase();
      if (t.indexOf('图片') >= 0 || t.indexOf('image') >= 0 || t.indexOf('picture') >= 0) return 'choice_image';
      if (t.indexOf('排序') >= 0 || t.indexOf('order') >= 0 || t.indexOf('arrange') >= 0) return 'order';
      if (t.indexOf('正误') >= 0 || t.indexOf('tf') >= 0 || t.indexOf('truefalse') >= 0 || t.indexOf('判断') >= 0) return 'tf';
      if (t.indexOf('听写') >= 0 || t.indexOf('dictation') >= 0 || t.indexOf('填空') >= 0) return 'dictation';
      if (t.indexOf('口语') >= 0 || t.indexOf('spoken') >= 0 || t.indexOf('speaking') >= 0 || t.indexOf('录音') >= 0) return 'spoken';
      return 'choice_text';
    },

    _audioBar: function (q, mode) {
      var transcript = (q && (q.dialogue || q.transcript) || '').trim();
      // 对话/原文缺失/省略号占位时，用题干拼中性兜底朗读文本（不含答案）
      if (!_validText(transcript)) transcript = _fallbackTranscript(q);
      if (!q || !q.audio) {
        // 无 audio 字段：有朗读文本也给朗读按钮，纯无内容才占位
        if (!transcript) {
          return '<div class="audio-bar"><span class="plays-info">（本题未配置音频）</span></div>';
        }
      }
      var audio = (q && q.audio) || {};
      var playsUsed = _safe(audio.plays_used, 0);
      var playsAllowed = _safe(audio.plays_allowed, 3);
      var url = audio.url || '';
      var maxed = playsUsed >= playsAllowed;
      var segs = audio.segments || [];
      var canPlay = url || transcript;
      var segHtml = segs.length ? ('<div class="seg-bar">' + segs.map(function (s, i) {
        return '<span class="seg-chip" data-seg="' + i + '">段 ' + (i + 1) + '</span>';
      }).join('') + '</div>') : '';
      var label = url ? '▶ 播放' : (transcript ? '▶ 播放（朗读原文）' : '▶ 播放（无音频）');
      return [
        '<div class="audio-bar" data-qid="' + (q.questionId || '') + '">',
          '<button class="play-btn" onclick="ListeningRender._playAudio(this, event)" data-url="' + _esc(url) + '" data-transcript="' + _esc(transcript) + '" data-qid="' + (q.questionId || '') + '" ' + ((mode !== 'review' && maxed) ? 'disabled' : '') + '>',
            label,
          '</button>',
          mode === 'review' ? '' : '<span class="plays-info">已播 <b>' + playsUsed + '</b> / ' + playsAllowed + '</span>',
          mode === 'practice' ? '<span class="mode-tag">练习模式</span>' :
          mode === 'review' ? '<span class="mode-tag" style="background:#64748B">讲评模式</span>' : '',
        '</div>',
        segHtml
      ].join('');
    },

    _refreshPlays: function (container, q) {
      if (!q || !q.questionId) return;
      var examId = _curExamId();
      if (!examId) return;
      var bar = container.querySelector('.audio-bar');
      if (!bar) return;
      var self = this;
      _api('/api/exam/' + examId + '/q/' + q.questionId + '/plays').then(function (d) {
        if (!d) return;
        var playsInfo = bar.querySelector('.plays-info');
        if (playsInfo) {
          playsInfo.innerHTML = '已播 <b>' + (d.played || 0) + '</b> / ' + (d.allowed || 3);
        }
        var btn = bar.querySelector('.play-btn');
        if (btn && d.audio) btn.dataset.url = d.audio.url || '';
      }).catch(function () { /* 静默忽略 */ });
    },

    _playAudio: function (btn, ev) {
      var url = btn.getAttribute('data-url') || '';
      var transcript = btn.getAttribute('data-transcript') || '';
      var qid = btn.getAttribute('data-qid') || '';
      if (!url && !transcript) {
        btn.textContent = '（无音频文件）';
        // 300ms 后恢复
        setTimeout(function () { btn.textContent = '▶ 播放（无音频）'; }, 1200);
        return;
      }
      // 播放 +1（不阻塞播放）
      var examId = _curExamId();
      if (examId && qid) {
        _api('/api/exam/' + examId + '/q/' + qid + '/plays', { method: 'POST' }).catch(function () { });
      }
      // 没有预置音频文件时，用听力原文走服务端 TTS 即时合成（带本地缓存）；
      // TTS 不可用再回退浏览器自带朗读，保证点了有声音。
      var self = this;
      var playUrl = url;
      if (!playUrl && transcript) {
        playUrl = '/api/tts?text=' + encodeURIComponent(transcript) + '&lang=en-US';
      }
      try {
        var a = new Audio(playUrl);
        a.onerror = function () { self._speakFallback(transcript, btn); };
        a.play().catch(function () { self._speakFallback(transcript, btn); });
      } catch (e) {
        this._speakFallback(transcript, btn);
      }
    },

    // TTS 合成失败时的兜底：浏览器自带语音朗读原文
    _speakFallback: function (text, btn) {
      if (!text) {
        if (btn) btn.textContent = '（音频不可用）';
        return;
      }
      try {
        if (!('speechSynthesis' in window)) {
          if (btn) btn.textContent = '（音频不可用）';
          return;
        }
        window.speechSynthesis.cancel();
        var u = new SpeechSynthesisUtterance(text);
        u.lang = 'en-US';
        u.rate = 0.9;
        window.speechSynthesis.speak(u);
      } catch (e) {
        if (btn) btn.textContent = '（音频不可用）';
      }
    },

    // 1. 文本单选
    _choiceText: function (container, q, mode) {
      var opts = (q && q.response && q.response.options) || q && q.options || [];
      var html = this._audioBar(q, mode) +
        (q && q.stem ? '<div class="stem">' + q.stem + '</div>' : '') +
        '<div class="opts">' +
          opts.map(function (o, i) {
            var key = (o && o.key) || String.fromCharCode(65 + i);
            var text = (o && (o.text || o.label)) || (typeof o === 'string' ? o : '');
            return '<button class="opt-btn" data-key="' + key + '">' + key + '. ' + text + '</button>';
          }).join('') +
        '</div>';
      container.innerHTML = html;
      var btns = container.querySelectorAll('.opt-btn');
      btns.forEach(function (b) {
        b.addEventListener('click', function () {
          btns.forEach(function (x) { x.classList.remove('on'); });
          b.classList.add('on');
        });
      });
    },

    // 2. 图片单选（图片用占位符，真实项目接 image_url）
    _choiceImage: function (container, q, mode) {
      var opts = (q && q.response && q.response.options) || q && q.options || [];
      var html = this._audioBar(q, mode) +
        '<div class="opts-img">' +
          opts.map(function (o, i) {
            var key = (o && o.key) || String.fromCharCode(65 + i);
            var imgUrl = (o && (o.image_url || o.imageUrl)) || '';
            return '<div class="img-opt" data-key="' + key + '">' +
              '<div class="img-ph">' + (imgUrl ? '🖼' : '图片占位') + '</div>' +
              '<div class="img-label">' + key + '</div>' +
            '</div>';
          }).join('') +
        '</div>';
      container.innerHTML = html;
      var items = container.querySelectorAll('.img-opt');
      items.forEach(function (b) {
        b.addEventListener('click', function () {
          items.forEach(function (x) { x.classList.remove('on'); });
          b.classList.add('on');
        });
      });
    },

    // 3. 排序填字母
    _order: function (container, q, mode) {
      var opts = (q && q.response && q.response.options) || q && q.options || [];
      var subs = (q && q.response && q.response.sub_items) || [];
      var subCount = subs.length || 3;
      var html = this._audioBar(q, mode) +
        '<div class="stem">' + ((q && q.stem) || '请按听到的顺序给下列图片排序，填字母') + '</div>' +
        '<div class="order-slots">' +
          Array.from({ length: subCount }).map(function (_, i) {
            return '<div class="order-slot">' +
              '<span>第' + (i + 1) + '空：</span>' +
              '<select>' +
                opts.map(function (o, j) {
                  var key = (o && o.key) || String.fromCharCode(65 + j);
                  return '<option value="' + key + '">' + key + '</option>';
                }).join('') +
              '</select>' +
            '</div>';
          }).join('') +
        '</div>';
      container.innerHTML = html;
    },

    // 4. 正误判断
    _tf: function (container, q, mode) {
      var html = this._audioBar(q, mode) +
        '<div class="stem">' + ((q && q.stem) || '') + '</div>' +
        '<div class="tf-row">' +
          '<button class="tf-btn T" data-v="T">✓ 正确</button>' +
          '<button class="tf-btn F" data-v="F">✗ 错误</button>' +
        '</div>';
      container.innerHTML = html;
      var btns = container.querySelectorAll('.tf-btn');
      btns.forEach(function (b) {
        b.addEventListener('click', function () {
          btns.forEach(function (x) { x.classList.remove('on'); });
          b.classList.add('on');
        });
      });
    },

    // 5. 填空听写
    _dictation: function (container, q, mode) {
      var subs = (q && q.response && q.response.sub_items) || [];
      var html = this._audioBar(q, mode) +
        '<div class="stem">' + ((q && q.stem) || '听录音，填写空白处') + '</div>' +
        '<div class="dictation">' +
          (subs.length ? subs.map(function (_, i) {
            return '<div class="dict-line">' +
              '<span>第' + (i + 1) + '空：</span>' +
              '<input type="text" placeholder="输入听到的单词或短语" data-sub="' + i + '">' +
            '</div>';
          }).join('') : '<div class="empty">暂无听写空</div>') +
        '</div>';
      container.innerHTML = html;
    },

    // 6. 录音作答（三项检测 + 三项反馈）
    _spoken: function (container, q, mode) {
      var html = '' +
        '<div class="audio-bar"><span class="prompt">请在 30 秒内回答，录音后系统给三项反馈</span></div>' +
        '<div class="rec-area">' +
          '<button class="rec-btn" data-act="rec">🎙 录音</button>' +
          '<button class="rec-btn" data-act="playBack" disabled>▶ 回放</button>' +
          '<button class="rec-btn" data-act="submitRec" disabled>✓ 提交</button>' +
        '</div>' +
        '<div class="rec-status" data-act="status">未开始</div>' +
        '<div class="timer-bar"><div class="timer-fill" data-act="timer"></div></div>' +
        '<div class="feedback-area" data-act="feed" style="display:none"></div>';
      container.innerHTML = html;

      var statusEl = container.querySelector('[data-act="status"]');
      var timerEl = container.querySelector('[data-act="timer"]');
      var recBtn = container.querySelector('[data-act="rec"]');
      var playBackBtn = container.querySelector('[data-act="playBack"]');
      var submitBtn = container.querySelector('[data-act="submitRec"]');
      var feedEl = container.querySelector('[data-act="feed"]');

      recBtn.addEventListener('click', function () {
        recBtn.disabled = true;
        statusEl.textContent = '正在检测麦克风…';
        setTimeout(function () {
          statusEl.textContent = '麦克风就绪。前 3 秒静音检测…';
          var t = 3;
          var iv = setInterval(function () {
            t--;
            if (t > 0) {
              statusEl.textContent = '静音检测中 ' + t + 's…';
            } else {
              clearInterval(iv);
              statusEl.textContent = '录音中… 30 秒';
              t = 30;
              timerEl.style.width = '100%';
              var iv2 = setInterval(function () {
                t--;
                timerEl.style.width = (t / 30 * 100) + '%';
                if (t <= 0) {
                  clearInterval(iv2);
                  statusEl.textContent = '录音完成（MVP：模拟）';
                  playBackBtn.disabled = false;
                  submitBtn.disabled = false;
                }
              }, 1000);
            }
          }, 1000);
        }, 500);
      });

      playBackBtn.addEventListener('click', function () {
        statusEl.textContent = '回放录音（MVP：静默 3 秒）';
        setTimeout(function () { statusEl.textContent = '回放结束'; }, 3000);
      });

      submitBtn.addEventListener('click', function () {
        feedEl.style.display = 'block';
        feedEl.innerHTML = '<div class="loading">分析中…</div>';
        var examId = _curExamId();
        var qid = container.getAttribute('data-qid') || 'unknown';
        var endpoint = examId ? ('/api/exam/' + examId + '/q/' + qid + '/speaking-submit') : null;
        if (!endpoint) {
          feedEl.innerHTML = '<div class="fb-text">缺少 examId，跳过服务端评分</div>';
          return;
        }
        _api(endpoint, {
          method: 'POST',
          body: { transcript: 'I am a student and I like English very much. I study English every day and it is interesting.' }
        }).then(function (d) {
          ListeningRender._renderFeedback(feedEl, d);
        }).catch(function (e) {
          feedEl.innerHTML = '<div class="fb-text">评分接口不可用：' + (e && e.message ? e.message : '未知错误') + '</div>';
        });
      });
    },

    _renderFeedback: function (feedEl, d) {
      var m = d && d.metrics || {};
      var row = function (label, color, val, grade) {
        return '<div class="metric-row">' +
          '<span style="min-width:48px">' + label + '</span>' +
          '<div class="bar"><div style="width:' + (val || 0) + '%;background:' + color + ';height:100%;border-radius:6px"></div></div>' +
          '<span style="min-width:48px;text-align:right">' + (grade || '-') + '</span>' +
        '</div>';
      };
      feedEl.innerHTML =
        '<div style="margin-top:10px">' +
          row('完整度', '#1E3A8A', m.completeness && m.completeness.score, m.completeness && m.completeness.grade) +
          row('流利度', '#16A34A', m.fluency && m.fluency.score, m.fluency && m.fluency.grade) +
          row('准确度', '#DC2626', m.accuracy && m.accuracy.score, m.accuracy && m.accuracy.grade) +
        '</div>' +
        '<div class="fb-text">' + (d && d.feedback ? d.feedback : '') + '</div>';
    }
  };

  window.ListeningRender = ListeningRender;
})();
