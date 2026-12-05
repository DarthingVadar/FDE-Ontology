/* 问答页：对话、工具轨迹、出处与结构化结果 */
(() => {
  const { $, esc, md, fmt, toast, initShell } = OA;
  const KEY = 'oa.session';
  const state = { sessionId: sessionStorage.getItem(KEY) || null, busy: false };

  const examples = [
    'PR000005 现在最多可供多少套？',
    'PR000005 理论上还能生产多少套？',
    'PR000005 要 50 套、2027-02-05 交付，缺哪些料、缺口多少？',
    '哪些外购物料还没下采购 PO？',
    'MT000569 现在是什么状态？',
    'MT000569 被哪些产品使用？',
    'PR000005 的 50 套需求齐套了吗？',
    '这个本体有哪些类？',
  ];

  function el(tag, cls, html) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (html !== undefined) node.innerHTML = html;
    return node;
  }

  function scrollBottom() {
    const box = $('#messages');
    box.scrollTop = box.scrollHeight;
  }

  function appendUser(text) {
    const node = el('div', 'msg user');
    node.innerHTML = `<div class="who"><span>你</span></div><div class="bubble">${esc(text)}</div>`;
    $('#messages').appendChild(node);
    scrollBottom();
  }

  function appendLoading() {
    const node = el('div', 'msg bot');
    node.innerHTML = `<div class="who"><span>助手</span><span class="badge teal">规划中</span></div>
      <div class="bubble"><div class="loading-line"><span class="spinner"></span><span>识别意图 → 调用本体工具 → 合成结论…</span></div></div>`;
    $('#messages').appendChild(node);
    scrollBottom();
    return node;
  }

  function evidenceHtml(r) {
    if (!r.evidence || !r.evidence.length) return '';
    return `<div class="row">${r.evidence
      .map((e) => `<span class="badge line" title="${esc(e.title)}">${esc(e.id)} · ${esc(e.title)}</span>`)
      .join('')}</div>`;
  }

  function renderBot(node, r) {
    node.innerHTML = '';
    const who = el('div', 'who');
    who.innerHTML =
      `<span>助手</span>` +
      `<span class="badge teal">${esc(r.intentLabel)}</span>` +
      (r.llm && r.llm.narrated ? '<span class="badge" title="LLM 润色，数字已与模板逐项核对">LLM 润色</span>' : '') +
      (r.ok ? '' : '<span class="badge danger">未完成</span>') +
      `<span class="muted">${fmt(r.elapsedMs)} ms</span>`;
    const bubble = el('div', `bubble md ${r.ok ? '' : 'err'}`, md(r.answer));
    node.appendChild(who);
    node.appendChild(bubble);

    const ev = evidenceHtml(r);
    if (ev) {
      const box = el('div', 'msg-actions', ev);
      node.appendChild(box);
    }

    if (r.followups && r.followups.length) {
      const acts = el('div', 'msg-actions');
      r.followups.forEach((text) => {
        const btn = el('button', 'followup', esc(text));
        btn.type = 'button';
        btn.addEventListener('click', () => submit(text));
        acts.appendChild(btn);
      });
      node.appendChild(acts);
    }

    if (r.review && r.review.required) {
      const acts = el('div', 'msg-actions');
      acts.appendChild(el('span', `badge ${r.review.risk === 'L2' ? 'danger' : 'warn'}`, `待 PMC 签发 ${esc(r.review.risk || 'L1')}`));
      const btn = el('button', 'btn small', '提交 PMC 审核');
      btn.type = 'button';
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        btn.textContent = '提交中…';
        try {
          const item = await OA.api('/api/review', {
            method: 'POST',
            body: JSON.stringify({ sessionId: r.sessionId, question: r.question }),
          });
          btn.textContent = `已送审 ${item.id}`;
          toast(`已进入 PMC 审核队列：${item.id}`, 'ok');
        } catch (e) {
          btn.disabled = false;
          btn.textContent = '提交 PMC 审核';
          toast(e.message, 'err');
        }
      });
      acts.appendChild(btn);
      node.appendChild(acts);
    }

    if (r.answerTemplate && r.answerTemplate !== r.answer) {
      const raw = el('details', 'data-box');
      raw.innerHTML = `<summary>查看模板结论（未经润色，数字以此为唯一口径）</summary><div class="md">${md(r.answerTemplate)}</div>`;
      node.appendChild(raw);
    }

    const detail = el('details', 'data-box');
    detail.innerHTML = `<summary>查看结构化结果</summary><pre>${esc(JSON.stringify(r.data || {}, null, 2))}</pre>`;
    node.appendChild(detail);
    scrollBottom();
  }

  function renderSide(r) {
    const trace = (r.trace || [])
      .map(
        (t) => `<li class="${t.ok ? '' : 'fail'}">
          <div class="st">${esc(t.step)}</div>
          <div class="meta"><span class="badge line">${esc(t.tool || 'plan')}</span>${t.ms ? `<span>${t.ms} ms</span>` : ''}</div>
          ${t.summary ? `<div class="sum">${esc(t.summary)}</div>` : ''}
        </li>`
      )
      .join('');
    $('#tracePanel').innerHTML = `<ol class="trace">${trace}</ol>`;
    const ev = (r.evidence || [])
      .map((e) => `<div class="evidence-item"><span class="id">${esc(e.id)}</span><span>${esc(e.title)}</span></div>`)
      .join('');
    $('#guardPanel').innerHTML =
      (ev ? `<div class="side-head" style="padding:14px 0 6px;border:0"><h2>出处</h2></div><div class="evidence-list">${ev}</div>` : '') +
      `<div class="guard-note">${esc(r.guardrails ? r.guardrails.disclaimer : '')}<br /><br />会话：<span class="mono">${esc(r.sessionId || '')}</span> · 引擎：${esc(r.engine || '')}</div>`;
  }

  async function submit(text) {
    const question = (text || '').trim();
    if (!question || state.busy) return;
    state.busy = true;
    $('#send').disabled = true;
    $('#question').value = '';
    if ($('#emptyState')) $('#emptyState').remove();
    $('#examples').classList.add('hidden');
    appendUser(question);
    const loading = appendLoading();
    try {
      const r = await OA.api('/api/ask', {
        method: 'POST',
        body: JSON.stringify({ question, sessionId: state.sessionId }),
      });
      state.sessionId = r.sessionId;
      sessionStorage.setItem(KEY, state.sessionId);
      renderBot(loading, r);
      renderSide(r);
      if (!r.ok) toast(r.error || '回答未完成', 'err');
    } catch (e) {
      loading.innerHTML = `<div class="who"><span>助手</span><span class="badge danger">请求失败</span></div>
        <div class="bubble err">${esc(e.message)}</div>`;
      toast(e.message, 'err');
    } finally {
      state.busy = false;
      $('#send').disabled = false;
      $('#question').focus();
    }
  }

  function renderExamples() {
    const box = $('#examples');
    examples.forEach((q) => {
      const btn = el('button', 'followup', esc(q));
      btn.type = 'button';
      btn.addEventListener('click', () => submit(q));
      box.appendChild(btn);
    });
  }

  $('#send').addEventListener('click', () => submit($('#question').value));
  $('#question').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit($('#question').value);
    }
  });
  $('#clearSession').addEventListener('click', async () => {
    if (state.sessionId) {
      try { await OA.api(`/api/session/${encodeURIComponent(state.sessionId)}`, { method: 'DELETE' }); }
      catch (e) { /* 会话可能已过期 */ }
    }
    state.sessionId = null;
    sessionStorage.removeItem(KEY);
    $('#messages').innerHTML =
      `<div class="empty-state" id="emptyState"><div class="big">问一个能落到物料与数量上的问题</div>
       <p>我会先识别意图，再调用本体工具，最后按口径 A 组织结论，并把工具轨迹与出处一并给出。</p></div>`;
    $('#examples').classList.remove('hidden');
    $('#tracePanel').textContent = '发送问题后，这里会显示工具调用轨迹、耗时与出处。';
    $('#guardPanel').innerHTML = '';
  });

  renderExamples();
  initShell('ask');

  const initial = new URLSearchParams(location.search).get('q');
  if (initial) submit(initial);
})();
