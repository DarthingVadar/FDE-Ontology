/* 共享工具：请求、转义、数字格式化、轻量 Markdown、外壳（导航 / 状态 / 提示） */
const OA = (() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
    });
    const text = await res.text();
    let body = null;
    if (text) { try { body = JSON.parse(text); } catch { body = text; } }
    if (!res.ok) {
      const detail = body && typeof body === 'object' ? body.detail : body;
      throw new Error(detail ? String(detail) : `HTTP ${res.status}`);
    }
    return body;
  }

  function esc(s) {
    return String(s === null || s === undefined ? '' : s).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  function fmt(n) {
    if (n === null || n === undefined || n === '') return '—';
    const v = Number(n);
    if (!Number.isFinite(v)) return esc(n);
    return Math.abs(v) >= 10000 ? v.toLocaleString('zh-CN') : String(v);
  }

  function inline(s) {
    let t = esc(s);
    t = t.replace(/`([^`]+)`/g, '<code>$1</code>');
    t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
    return t;
  }

  function md(text) {
    const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
    const out = [];
    let i = 0;
    const tableSep = (l) => /^\|?[\s:|-]+\|[\s:|-]*$/.test(l) && l.includes('|') && l.includes('-');
    const splitRow = (l) => {
      const cells = l.split('|').map((s) => s.trim());
      if (cells[0] === '') cells.shift();
      if (cells[cells.length - 1] === '') cells.pop();
      return cells;
    };
    while (i < lines.length) {
      const line = lines[i];
      if (/^```/.test(line)) {
        const buf = [];
        i += 1;
        while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
        i += 1;
        out.push(`<pre class="code"><code>${esc(buf.join('\n'))}</code></pre>`);
        continue;
      }
      if (!line.trim()) { i += 1; continue; }
      if (/^#{1,5}\s+/.test(line)) {
        const m = line.match(/^(#{1,5})\s+(.*)$/);
        const level = Math.min(m[1].length + 1, 5);
        out.push(`<h${level}>${inline(m[2])}</h${level}>`);
        i += 1;
        continue;
      }
      if (/^>\s?/.test(line)) {
        const buf = [];
        while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ''));
        out.push(`<blockquote>${buf.map(inline).join('<br>')}</blockquote>`);
        continue;
      }
      if (/^([-*]|\d+\.)\s+/.test(line)) {
        const ordered = /^\d+\./.test(line);
        const items = [];
        while (i < lines.length && /^([-*]|\d+\.)\s+/.test(lines[i])) {
          items.push(lines[i++].replace(/^([-*]|\d+\.)\s+/, ''));
        }
        const tag = ordered ? 'ol' : 'ul';
        out.push(`<${tag}>${items.map((x) => `<li>${inline(x)}</li>`).join('')}</${tag}>`);
        continue;
      }
      if (/^---+$/.test(line.trim())) { out.push('<hr>'); i += 1; continue; }
      if (line.trim().startsWith('|') && i + 1 < lines.length && tableSep(lines[i + 1])) {
        const head = splitRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim().startsWith('|')) rows.push(splitRow(lines[i++]));
        out.push(
          `<table><thead><tr>${head.map((h) => `<th>${inline(h)}</th>`).join('')}</tr></thead>` +
          `<tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join('')}</tr>`).join('')}</tbody></table>`
        );
        continue;
      }
      const buf = [line];
      i += 1;
      while (i < lines.length && lines[i].trim() && !/^(#{1,5}\s|>\s?|```|\||([-*]|\d+\.)\s|---)/.test(lines[i])) {
        buf.push(lines[i++]);
      }
      out.push(`<p>${buf.map(inline).join('<br>')}</p>`);
    }
    return out.join('\n');
  }

  function toast(message, kind = '') {
    let wrap = $('.toast-wrap');
    if (!wrap) {
      wrap = document.createElement('div');
      wrap.className = 'toast-wrap';
      document.body.appendChild(wrap);
    }
    const node = document.createElement('div');
    node.className = `toast ${kind}`;
    node.textContent = message;
    wrap.appendChild(node);
    setTimeout(() => node.remove(), 4800);
  }

  function badge(text, kind = '') {
    return `<span class="badge ${kind}">${esc(text)}</span>`;
  }

  function shaclChipHtml(s) {
    if (!s) return '<span class="chip warn" id="shaclChip"><b>SHACL</b> 待校验</span>';
    if (s.running) return '<span class="chip warn" id="shaclChip"><b>SHACL</b> 校验中…</span>';
    if (s.cached && s.conforms === true) return '<span class="chip ok" id="shaclChip"><b>SHACL</b> 合规</span>';
    if (s.cached && s.conforms === false) return '<span class="chip warn" id="shaclChip"><b>SHACL</b> 不合规</span>';
    return '<span class="chip warn" id="shaclChip"><b>SHACL</b> 待校验</span>';
  }

  async function initShell(page) {
    $$('.nav a').forEach((a) => a.classList.toggle('active', a.dataset.page === page));
    const toggle = $('#navToggle');
    if (toggle) toggle.addEventListener('click', () => document.body.classList.toggle('nav-open'));
    $$('.nav a').forEach((a) => a.addEventListener('click', () => document.body.classList.remove('nav-open')));

    try {
      const h = await api('/healthz');
      const chips = $('#statusChips');
      if (chips) {
        const l = h.llm || {};
        const llmChip = l.enabled
          ? `<span class="chip ok" title="规划模式：${esc(l.plannerMode)}；密钥来源：${esc(l.keySource || '—')}"><b>LLM</b> ${esc(l.model)}</span>`
          : '<span class="chip" title="未配置 DEEPSEEK_API_KEY，按规则模式运行"><b>LLM</b> 未配置</span>';
        chips.innerHTML =
          `<span class="chip"><b>${fmt(h.triples)}</b> 三元组</span>` +
          `<span class="chip"><b>${fmt(h.materials)}</b> 物料</span>` +
          llmChip +
          shaclChipHtml(h.shacl);
      }
      const side = $('#sideStatus');
      if (side) side.textContent = `v${h.version} · 口径 A · ${h.tools} 个工具`;
    } catch (e) {
      const side = $('#sideStatus');
      if (side) side.textContent = '服务未连接';
    }
  }

  return { $, $$, api, esc, fmt, md, badge, toast, initShell };
})();
