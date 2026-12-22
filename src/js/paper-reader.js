/**
 * Paper Reader augmentation layer.
 *
 * Adds in-page translation (Original <-> target language) and an LLM insight panel
 * to pdf2htmlEX-generated paper HTML pages without altering the underlying HTML files.
 */

(function () {
  if (document.getElementById('paper-reader-toolbar')) return;

  var paperId = (function () {
    var script = document.currentScript;
    if (script && script.dataset.paperId) return script.dataset.paperId;
    // Inline modules have document.currentScript === null; find the script by its data attribute.
    var scripts = document.querySelectorAll('script[data-paper-id]');
    if (scripts.length) return scripts[scripts.length - 1].dataset.paperId;
    var m = window.location.pathname.match(/\/papers\/(sha256_[0-9a-f]{64})\.html$/);
    return m ? m[1] : null;
  })();

  if (!paperId) {
    console.warn('[paper-reader] Could not determine paper_id');
    return;
  }

  const STORAGE_KEY = `paperReader:${paperId}`;
  const ORIGINAL_LANG = 'original';

  let currentLang = ORIGINAL_LANG;
  let targetLang = 'zh';
  let translationsCache = null;
  let insightsCache = { en: null, zh: null };
  let agentMessages = [];
  let agentActiveTab = 'chat';
  let agentStreaming = false;

  // ---------- Helpers ----------

  function getTextSpans() {
    return Array.from(document.querySelectorAll('.t'));
  }

  function detectOriginalLanguage() {
    const spans = getTextSpans();
    let sample = '';
    for (let i = 0; i < spans.length && sample.length < 2000; i++) {
      sample += ' ' + (spans[i].textContent || '');
    }
    if (!sample) return 'en';
    const chineseChars = (sample.match(/[\u4e00-\u9fa5]/g) || []).length;
    return chineseChars / sample.length > 0.25 ? 'zh' : 'en';
  }

  function loadSession(keySuffix) {
    try {
      const raw = sessionStorage.getItem(`${STORAGE_KEY}:${keySuffix}`);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  function saveSession(keySuffix, value) {
    try {
      sessionStorage.setItem(`${STORAGE_KEY}:${keySuffix}`, JSON.stringify(value));
    } catch (e) {
      // Ignore quota errors
    }
  }

  function escapeHtml(str) {
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#039;');
  }

  function setLoading(isLoading, message) {
    const toolbar = document.getElementById('paper-reader-toolbar');
    const status = document.getElementById('paper-reader-status');
    if (!toolbar) return;
    toolbar.classList.toggle('loading', isLoading);
    const menuBtn = document.getElementById('paper-reader-menu-btn');
    if (menuBtn) menuBtn.disabled = isLoading;
    if (status) status.textContent = message || '';
  }

  function showStatus(message) {
    const status = document.getElementById('paper-reader-status');
    if (status) status.textContent = message || '';
  }

  // ---------- UI construction ----------

  // Single round download button (FAB) fixed at the bottom-right corner.
  function buildToolbar() {
    const existing = document.getElementById('paper-reader-toolbar');
    if (existing) return;

    const container = document.createElement('div');
    container.id = 'paper-reader-toolbar';

    const downloadBtn = document.createElement('button');
    downloadBtn.id = 'paper-reader-menu-btn';
    downloadBtn.type = 'button';
    downloadBtn.innerHTML = `<span id="paper-reader-spinner"></span><span class="pr-fab-icon">下载PDF</span>`;
    downloadBtn.title = '下载PDF';

    const status = document.createElement('span');
    status.id = 'paper-reader-status';
    status.className = 'pr-status';

    container.appendChild(status);
    container.appendChild(downloadBtn);
    document.body.appendChild(container);

    downloadBtn.addEventListener('click', () => {
      handleDownload();
    });
  }

  // ---------- Agent panel ----------

  function loadAgentMessages() {
    const cached = loadSession('agent-chat');
    if (cached && Array.isArray(cached.messages)) {
      agentMessages = cached.messages;
    } else {
      agentMessages = [];
    }
  }

  function saveAgentMessages() {
    saveSession('agent-chat', { messages: agentMessages });
  }

  function buildPanel() {
    if (document.getElementById('paper-reader-panel')) return;

    const panel = document.createElement('div');
    panel.id = 'paper-reader-panel';
    panel.innerHTML = `
      <header>
        <h2>Paper Agent / 论文助手</h2>
        <button type="button" id="paper-reader-close" aria-label="Close">&times;</button>
      </header>
      <div class="pr-tabs">
        <button type="button" class="pr-tab ${agentActiveTab === 'chat' ? 'active' : ''}" data-tab="chat">Ask / 问答</button>
        <button type="button" class="pr-tab ${agentActiveTab === 'insights' ? 'active' : ''}" data-tab="insights">Insights / 洞察</button>
      </div>
      <div class="pr-panel-body" id="paper-reader-panel-body"></div>
    `;

    document.body.appendChild(panel);

    document.getElementById('paper-reader-close').addEventListener('click', closePanel);

    panel.querySelector('.pr-tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-tab]');
      if (!btn) return;
      agentActiveTab = btn.dataset.tab;
      updateTabStyles();
      renderPanelBody();
    });

    // Close when clicking outside the panel (but not on the toolbar/menu).
    document.addEventListener('click', (e) => {
      const panelEl = document.getElementById('paper-reader-panel');
      if (!panelEl || !panelEl.classList.contains('open')) return;
      if (panelEl.contains(e.target)) return;
      const toolbar = document.getElementById('paper-reader-toolbar');
      if (toolbar && toolbar.contains(e.target)) return;
      closePanel();
    });

    // Close on Escape.
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closePanel();
    });
  }

  function updateTabStyles() {
    const panel = document.getElementById('paper-reader-panel');
    if (!panel) return;
    panel.querySelectorAll('.pr-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.tab === agentActiveTab);
    });
  }

  function renderPanelBody() {
    const body = document.getElementById('paper-reader-panel-body');
    if (!body) return;
    body.innerHTML = '';
    if (agentActiveTab === 'chat') {
      renderChat(body);
    } else {
      renderInsights(body);
    }
  }

  function renderChat(body) {
    const messagesId = 'pr-chat-messages';
    const inputId = 'pr-chat-input';
    body.innerHTML = `
      <div class="pr-chat-messages" id="${messagesId}"></div>
      <div class="pr-chat-input-area">
        <textarea id="${inputId}" rows="2" placeholder="Ask about this paper... / 询问论文内容..."></textarea>
        <button type="button" id="pr-chat-send" class="pr-send-btn">Send / 发送</button>
      </div>
    `;

    const messagesEl = document.getElementById(messagesId);
    agentMessages.forEach((msg) => appendMessageElement(messagesEl, msg.role, msg.content));

    const textarea = document.getElementById(inputId);
    const sendBtn = document.getElementById('pr-chat-send');

    function doSend() {
      const text = textarea.value.trim();
      if (!text || agentStreaming) return;
      textarea.value = '';
      sendAgentMessage(text);
    }

    sendBtn.addEventListener('click', doSend);
    textarea.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        doSend();
      }
    });

    scrollChatToBottom();
  }

  function appendMessageElement(container, role, content, isStreaming = false) {
    const div = document.createElement('div');
    div.className = `pr-message pr-message-${role}`;
    div.dataset.role = role;
    if (isStreaming) div.classList.add('streaming');
    div.innerHTML = `<div class="pr-message-content">${formatAgentText(content)}</div>`;
    container.appendChild(div);
    scrollChatToBottom();
    return div;
  }

  function renderMarkdown(text) {
    if (!text) return '';

    var html = escapeHtml(text);
    var protectedBlocks = [];
    function protect(replacement) {
      protectedBlocks.push(replacement);
      return '\uE000' + (protectedBlocks.length - 1) + '\uE001';
    }

    // Protect block math $$...$$
    html = html.replace(/\$\$([\s\S]*?)\$\$/g, function (m, math) {
      return protect('<div class="math-block">' + math.trim() + '</div>');
    });

    // Protect inline math $...$
    html = html.replace(/\$([^$\n]+?)\$/g, function (m, math) {
      return protect('<span class="math-inline">' + math.trim() + '</span>');
    });

    // Protect fenced code blocks
    html = html.replace(/```([\s\S]*?)```/g, function (m, code) {
      var content = code.replace(/^[\s\S]*?\n/, '').trimEnd();
      return protect('<pre><code>' + content + '</code></pre>');
    });

    // Protect inline code
    html = html.replace(/`([^`\n]+?)`/g, function (m, code) {
      return protect('<code>' + code + '</code>');
    });

    // Tables (GFM)
    html = html.replace(
      /^((?:\|[^\n|]*?)+\|)\n\|\s*[-:]+\s*(?:\|\s*[-:]+\s*)*\|?\n((?:(?:\|[^\n|]*?)+\|(?:\n|$))+)/gm,
      function (m, headerLine, bodyLines) {
        function cells(line) {
          return line
            .trim()
            .replace(/^\|/, '')
            .replace(/\|$/, '')
            .split('|')
            .map(function (c) { return '<td>' + c.trim() + '</td>'; })
            .join('');
        }
        var headerCells = headerLine
          .trim()
          .replace(/^\|/, '')
          .replace(/\|$/, '')
          .split('|')
          .map(function (c) { return '<th>' + c.trim() + '</th>'; })
          .join('');
        var bodyRows = bodyLines
          .trim()
          .split('\n')
          .map(function (line) { return '<tr>' + cells(line) + '</tr>'; })
          .join('');
        return protect('<table><thead><tr>' + headerCells + '</tr></thead><tbody>' + bodyRows + '</tbody></table>');
      }
    );

    // Headers
    html = html.replace(/^######\s+(.+)$/gm, '<h6>$1</h6>');
    html = html.replace(/^#####\s+(.+)$/gm, '<h5>$1</h5>');
    html = html.replace(/^####\s+(.+)$/gm, '<h4>$1</h4>');
    html = html.replace(/^###\s+(.+)$/gm, '<h3>$1</h3>');
    html = html.replace(/^##\s+(.+)$/gm, '<h2>$1</h2>');
    html = html.replace(/^#\s+(.+)$/gm, '<h1>$1</h1>');

    // Bold + italic
    html = html.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
    html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
    html = html.replace(/\*(.+?)\*/g, '<em>$1</em>');
    html = html.replace(/___(.+?)___/g, '<strong><em>$1</em></strong>');
    html = html.replace(/__(.+?)__/g, '<strong>$1</strong>');
    html = html.replace(/_(.+?)_/g, '<em>$1</em>');

    // Strikethrough
    html = html.replace(/~~(.+?)~~/g, '<del>$1</del>');

    // Links
    html = html.replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');

    // Images
    html = html.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, '<img src="$2" alt="$1" loading="lazy">');

    // Horizontal rules
    html = html.replace(/^(?:---+|___+|\*\*\*)$/gm, '<hr>');

    // Blockquotes (match both raw > and HTML-escaped &gt;)
    html = html.replace(/^(?:>|&gt;)\s+(.+)$/gm, '<blockquote>$1</blockquote>');

    // Lists
    function renderLists(src) {
      var lines = src.split('\n');
      var out = [];
      var inUl = false;
      var inOl = false;
      for (var i = 0; i < lines.length; i++) {
        var line = lines[i];
        var ulMatch = line.match(/^(\s*)[-*+]\s+(.+)$/);
        var olMatch = line.match(/^(\s*)\d+\.\s+(.+)$/);
        if (ulMatch) {
          if (inOl) {
            out.push('</ol>');
            inOl = false;
          }
          if (!inUl) {
            out.push('<ul>');
            inUl = true;
          }
          out.push('<li>' + ulMatch[2] + '</li>');
        } else if (olMatch) {
          if (inUl) {
            out.push('</ul>');
            inUl = false;
          }
          if (!inOl) {
            out.push('<ol>');
            inOl = true;
          }
          out.push('<li>' + olMatch[2] + '</li>');
        } else {
          if (inUl) {
            out.push('</ul>');
            inUl = false;
          }
          if (inOl) {
            out.push('</ol>');
            inOl = false;
          }
          out.push(line);
        }
      }
      if (inUl) out.push('</ul>');
      if (inOl) out.push('</ol>');
      return out.join('\n');
    }
    html = renderLists(html);

    // Restore protected blocks
    html = html.replace(/\uE000(\d+)\uE001/g, function (m, i) { return protectedBlocks[parseInt(i, 10)]; });

    // Wrap consecutive non-block lines in paragraphs
    var blocks = html.split('\n\n');
    var wrapped = blocks.map(function (block) {
      var trimmed = block.trim();
      if (!trimmed) return '';
      if (/^<(h[1-6]|ul|ol|blockquote|pre|table|hr|div|p)\b/.test(trimmed)) return block;
      if (trimmed.includes('\n')) {
        return trimmed.split('\n').map(function (line) { return line.trim() ? '<p>' + line + '</p>' : ''; }).join('');
      }
      return '<p>' + trimmed + '</p>';
    });

    return wrapped.join('\n');
  }

  function formatAgentText(text) {
    return renderMarkdown(text);
  }

  function scrollChatToBottom() {
    const messagesEl = document.getElementById('pr-chat-messages');
    if (messagesEl) messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  async function sendAgentMessage(text) {
    loadAgentMessages();
    agentMessages.push({ role: 'user', content: text });
    saveAgentMessages();

    const messagesEl = document.getElementById('pr-chat-messages');
    if (messagesEl) {
      appendMessageElement(messagesEl, 'user', text);
    }

    agentStreaming = true;
    setLoading(true, 'Agent is reading the paper...');

    const assistantMsg = { role: 'assistant', content: '' };
    agentMessages.push(assistantMsg);
    let assistantEl = null;
    if (messagesEl) {
      assistantEl = appendMessageElement(messagesEl, 'assistant', '', true);
    }

    const lang = currentLang === ORIGINAL_LANG ? targetLang : currentLang;
    try {
      const resp = await fetch(`/api/papers/${encodeURIComponent(paperId)}/agent-chat`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ messages: agentMessages.slice(0, -1), lang }),
      });
      if (!resp.ok) {
        const err = await resp.text();
        throw new Error(`HTTP ${resp.status}: ${err}`);
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let doneReceived = false;

      while (!doneReceived) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop(); // keep incomplete line
        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed.startsWith('data: ')) continue;
          const payload = trimmed.slice(6);
          if (payload === '[DONE]') {
            doneReceived = true;
            break;
          }
          try {
            const data = JSON.parse(payload);
            if (data.error) {
              throw new Error(data.error);
            }
            if (data.delta) {
              assistantMsg.content += data.delta;
              if (assistantEl) {
                assistantEl.querySelector('.pr-message-content').innerHTML = formatAgentText(assistantMsg.content);
              }
              scrollChatToBottom();
            }
            if (data.done && data.full) {
              assistantMsg.content = data.full;
              if (assistantEl) {
                assistantEl.querySelector('.pr-message-content').innerHTML = formatAgentText(assistantMsg.content);
              }
              doneReceived = true;
            }
          } catch (e) {
            // Ignore malformed SSE lines
          }
        }
      }

      if (assistantEl) assistantEl.classList.remove('streaming');
    } catch (err) {
      console.error('[paper-reader] agent chat error:', err);
      assistantMsg.content = `Error: ${err.message}`;
      if (assistantEl) {
        assistantEl.classList.remove('streaming');
        assistantEl.querySelector('.pr-message-content').innerHTML = formatAgentText(assistantMsg.content);
      }
    } finally {
      agentStreaming = false;
      setLoading(false);
      saveAgentMessages();
      scrollChatToBottom();
    }
  }

  function renderInsights(body) {
    body.innerHTML = '<div class="pr-empty">Loading insights…</div>';
    const lang = currentLang === ORIGINAL_LANG ? targetLang : currentLang;
    ensureInsights(lang)
      .then((data) => {
        const sections = data.sections || {};
        const order = ['summary', 'key_findings', 'methods', 'clinical_implications', 'limitations'];
        const titles = {
          summary: lang === 'zh' ? '摘要' : 'Summary',
          key_findings: lang === 'zh' ? '主要发现' : 'Key Findings',
          methods: lang === 'zh' ? '研究方法' : 'Methods',
          clinical_implications: lang === 'zh' ? '临床意义' : 'Clinical Implications',
          limitations: lang === 'zh' ? '局限性' : 'Limitations',
        };
        const html = order
          .filter((key) => sections[key])
          .map((key) => renderSectionHtml(titles[key], sections[key]))
          .join('');
        body.innerHTML = html || '<div class="pr-empty">No insights returned.</div>';
      })
      .catch((err) => {
        console.error('[paper-reader] insights error:', err);
        body.innerHTML = `<div class="pr-error">Failed to load insights: ${escapeHtml(err.message)}</div>`;
      });
  }

  function openPanel() {
    buildPanel();
    loadAgentMessages();
    document.getElementById('paper-reader-panel').classList.add('open');
    renderPanelBody();
  }

  function closePanel() {
    const panel = document.getElementById('paper-reader-panel');
    if (panel) panel.classList.remove('open');
  }

  // ---------- Translation ----------

  const BATCH_SIZE = 40;

  function assignTextIndices() {
    const spans = getTextSpans();
    for (let i = 0; i < spans.length; i++) {
      const el = spans[i];
      if (!el.hasAttribute('data-pr-idx')) {
        el.setAttribute('data-pr-idx', String(i));
        // Store original text once
        if (!el.hasAttribute('data-pr-orig')) {
          el.setAttribute('data-pr-orig', el.textContent || '');
        }
      }
    }
  }

  function loadTranslationsCache() {
    const cached = loadSession(`translations:${targetLang}`);
    return cached && cached.translations ? new Map(cached.translations.map((t) => [String(t.idx), t.text])) : new Map();
  }

  function saveTranslationsCache(map) {
    const arr = Array.from(map.entries()).map(([idx, text]) => ({ idx: Number(idx), text }));
    saveSession(`translations:${targetLang}`, { paper_id: paperId, lang: targetLang, translations: arr });
  }

  async function translateBatch(batchSpans, batchNum, totalBatches) {
    const label = targetLang === 'zh' ? '中文' : 'English';
    setLoading(true, `Translating batch ${batchNum}/${totalBatches} to ${label}…`);
    const resp = await fetch(`/api/papers/${encodeURIComponent(paperId)}/translate-batch`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ lang: targetLang, spans: batchSpans }),
    });
    if (!resp.ok) {
      const err = await resp.text();
      throw new Error(`Batch ${batchNum} failed: HTTP ${resp.status} ${err}`);
    }
    const data = await resp.json();
    return data.translations || [];
  }

  async function applyTranslations() {
    assignTextIndices();
    const spans = getTextSpans();
    const cache = loadTranslationsCache();
    const missing = [];
    for (const el of spans) {
      const idx = el.getAttribute('data-pr-idx');
      if (!cache.has(idx)) {
        missing.push({ idx: Number(idx), text: el.getAttribute('data-pr-orig') || el.textContent || '' });
      }
    }

    if (missing.length === 0) {
      // All cached, just apply
      applyTranslationMap(cache);
      currentLang = targetLang;
      updateLangButton();
      setLoading(false);
      showStatus(`Showing ${targetLang === 'zh' ? '中文' : 'English'} (${spans.length.toLocaleString()} spans)`);
      return;
    }

    // Translate missing spans in batches
    const totalBatches = Math.ceil(missing.length / BATCH_SIZE);
    for (let i = 0; i < missing.length; i += BATCH_SIZE) {
      const batch = missing.slice(i, i + BATCH_SIZE);
      const batchNum = Math.floor(i / BATCH_SIZE) + 1;
      try {
        const translated = await translateBatch(batch, batchNum, totalBatches);
        for (const t of translated) {
          cache.set(String(t.idx), t.text);
        }
        saveTranslationsCache(cache);
        applyTranslationMap(cache);
      } catch (err) {
        console.error('[paper-reader] translation batch error:', err);
        showStatus('Translation error: ' + err.message);
        setLoading(false);
        return;
      }
    }

    currentLang = targetLang;
    updateLangButton();
    showStatus(`Translated ${spans.length.toLocaleString()} text spans`);
    setLoading(false);
  }

  function applyTranslationMap(map) {
    const spans = getTextSpans();
    for (const el of spans) {
      const idx = el.getAttribute('data-pr-idx');
      if (map.has(idx)) {
        el.textContent = map.get(idx);
      }
    }
  }

  function restoreOriginal() {
    const spans = getTextSpans();
    for (const el of spans) {
      const orig = el.getAttribute('data-pr-orig');
      if (orig !== null) {
        el.textContent = orig;
      }
    }
    currentLang = ORIGINAL_LANG;
    updateLangButton();
    showStatus('Showing original');
  }

  async function toggleLanguage() {
    if (currentLang === ORIGINAL_LANG) {
      await applyTranslations();
    } else {
      restoreOriginal();
    }
  }

  function updateLangButton() {
    const menu = document.getElementById('paper-reader-menu');
    if (!menu) return;
    const btn = menu.querySelector('button[data-action="translate"]');
    if (!btn) return;
    const label = btn.querySelector('.pr-label');
    const isOriginal = currentLang === ORIGINAL_LANG;
    if (label) {
      label.textContent = isOriginal
        ? (targetLang === 'zh' ? '中文' : 'English')
        : 'Original / 原文';
    }
    btn.title = isOriginal
      ? (targetLang === 'zh' ? 'Translate to Chinese' : 'Translate to English')
      : 'Show original language';
  }

  // ---------- Download ----------

  function sanitizeFilename(name) {
    let safe = name.replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').trim();
    if (!safe) return paperId;
    const encoder = new TextEncoder();
    let encoded = encoder.encode(safe);
    if (encoded.length > 240) {
      encoded = encoded.slice(0, 240);
      safe = new TextDecoder('utf-8', { fatal: false }).decode(encoded).trim();
    }
    return `${safe}.pdf`;
  }

  // ---------- WeChat miniapp detection ----------

  function isWechatMiniapp() {
    return /miniProgram/i.test(navigator.userAgent || '');
  }

  let jweixinPromise = null;
  function ensureJweixin() {
    if (window.wx && window.wx.miniProgram) return Promise.resolve();
    if (!jweixinPromise) {
      jweixinPromise = new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = 'https://res.wx.qq.com/open/js/jweixin-1.6.0.js';
        s.onload = () => resolve();
        s.onerror = () => reject(new Error('Failed to load WeChat JS-SDK'));
        document.head.appendChild(s);
      });
    }
    return jweixinPromise;
  }

  async function handleDownload() {
    const menu = document.getElementById('paper-reader-menu');
    const downloadBtn = menu ? menu.querySelector('button[data-action="download"]') : null;
    const originalLabel = downloadBtn ? downloadBtn.querySelector('.pr-label').textContent : 'PDF';
    if (downloadBtn) downloadBtn.querySelector('.pr-label').textContent = '…';
    setLoading(true, 'Preparing PDF download…');
    try {
      const metaResp = await fetch(`/api/paper?paper_id=${encodeURIComponent(paperId)}&_t=${Date.now()}`, {
        credentials: 'same-origin',
      });
      if (!metaResp.ok) {
        throw new Error(`Failed to fetch paper metadata: ${metaResp.status}`);
      }
      const paper = await metaResp.json();
      if (!paper || !paper.file_path) {
        throw new Error('Paper metadata does not contain a file_path');
      }
      const pdfUrl = `/archive/_unsorted/Library/${paper.file_path}`;
      const filename = sanitizeFilename(paper.title || paperId);

      // Inside a WeChat miniapp web-view, programmatic blob downloads are blocked.
      // Hand off to the miniapp's native download page instead.
      if (isWechatMiniapp()) {
        await ensureJweixin();
        const fullUrl = window.location.origin + pdfUrl;
        window.wx.miniProgram.navigateTo({
          url: `/pages/download/download?url=${encodeURIComponent(fullUrl)}&filename=${encodeURIComponent(filename)}`,
          success: () => showStatus('Opening download page…'),
          fail: (err) => {
            console.error('[paper-reader] miniProgram.navigateTo failed:', err);
            showStatus('Download failed: ' + (err && err.errMsg ? err.errMsg : 'cannot open miniapp download page'));
          },
        });
        return;
      }

      const resp = await fetch(pdfUrl, { credentials: 'same-origin' });
      if (!resp.ok) {
        throw new Error(`Failed to fetch PDF: ${resp.status} ${resp.statusText}`);
      }
      const blob = await resp.blob();
      const objectUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = objectUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
      showStatus('PDF downloaded');
    } catch (err) {
      console.error('[paper-reader] download error:', err);
      showStatus('Download failed: ' + err.message);
    } finally {
      setLoading(false);
      if (downloadBtn) downloadBtn.querySelector('.pr-label').textContent = originalLabel;
    }
  }

  // ---------- Insights ----------

  async function ensureInsights(lang) {
    if (insightsCache[lang]) return insightsCache[lang];
    const cached = loadSession(`insights:${lang}`);
    if (cached && cached.sections) {
      insightsCache[lang] = cached;
      return cached;
    }
    setLoading(true, lang === 'zh' ? 'Generating Chinese insights…' : 'Generating English insights…');
    try {
      const resp = await fetch(`/api/papers/${encodeURIComponent(paperId)}/insights?lang=${lang}`, {
        credentials: 'same-origin',
      });
      if (!resp.ok) {
        const err = await resp.text();
        throw new Error(`HTTP ${resp.status}: ${err}`);
      }
      const data = await resp.json();
      insightsCache[lang] = data;
      saveSession(`insights:${lang}`, data);
      return data;
    } finally {
      setLoading(false);
    }
  }

  function renderSectionHtml(title, content) {
    if (Array.isArray(content)) {
      content = content.join('\n\n');
    }
    const paragraphs = String(content || '')
      .split(/\n\n+/)
      .map((p) => `<p>${escapeHtml(p.trim()).replace(/\n/g, '<br>')}</p>`)
      .join('');
    return `
      <div class="pr-section">
        <h3>${escapeHtml(title)}</h3>
        ${paragraphs || '<p class="pr-empty">No content</p>'}
      </div>
    `;
  }

  async function renderInsights() {
    const body = document.getElementById('paper-reader-panel-body');
    if (!body) return;

    const lang = currentLang === ORIGINAL_LANG ? targetLang : currentLang;
    body.innerHTML = '<div class="pr-empty">Loading insights…</div>';

    try {
      const data = await ensureInsights(lang);
      const sections = data.sections || {};
      const order = ['summary', 'key_findings', 'methods', 'clinical_implications', 'limitations'];
      const titles = {
        summary: lang === 'zh' ? '摘要' : 'Summary',
        key_findings: lang === 'zh' ? '主要发现' : 'Key Findings',
        methods: lang === 'zh' ? '研究方法' : 'Methods',
        clinical_implications: lang === 'zh' ? '临床意义' : 'Clinical Implications',
        limitations: lang === 'zh' ? '局限性' : 'Limitations',
      };
      const html = order
        .filter((key) => sections[key])
        .map((key) => renderSectionHtml(titles[key], sections[key]))
        .join('');
      body.innerHTML = html || '<div class="pr-empty">No insights returned.</div>';
    } catch (err) {
      console.error('[paper-reader] insights error:', err);
      body.innerHTML = `<div class="pr-error">Failed to load insights: ${escapeHtml(err.message)}</div>`;
    }
  }

  // ---------- Init ----------

  function init() {
    const originalLang = detectOriginalLanguage();
    targetLang = originalLang === 'zh' ? 'en' : 'zh';
    buildToolbar();
    buildPanel();
    updateLangButton();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
