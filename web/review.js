/* 人工审核页：待签发队列 / 详情 / 通过·驳回 / 审计链校验 */
(() => {
  const { $, $$, api, esc, md, toast, initShell } = OA;
  const state = { status: 'pending', items: [], current: null, stats: null };

  const RISK_KIND = { L0: 'ok', L1: 'warn', L2: 'danger' };
  const STATUS_KIND = { pending: ['warn', '待签发'], approved: ['ok', '已通过'], rejected: ['danger', '已驳回'] };

  const when = (s) => (s ? new Date(s * 1000).toLocaleString('zh-CN', { hour12: false }) : '—');
  const riskBadge = (r) => `<span class="badge ${RISK_KIND[r] || 'line'}">${esc(r || 'L1')}</span>`;
  const statusBadge = (s) => {
    const [kind, label] = STATUS_KIND[s] || ['line', s || '—'];
    return `<span class="badge ${kind}">${esc(label)}</span>`;
  };

  async function loadQueue() {
    const q = state.status ? `?status=${state.status}` : '';
    const data = await api(`/api/review${q}`);
    state.items = data.items || [];
    state.stats = data.stats || null;
    if (!state.current || !state.items.some((x) => x.id === state.current.id)) {
      state.current = state.items[0] || null;
    }
    renderQueue();
    renderDetail();
  }

  function renderQueue() {
    const box = $('#queue');
    const s = state.stats;
    $('#queueNote').textContent = s ? `待签发 ${s.pending} · 已通过 ${s.approved} · 已驳回 ${s.rejected}` : '';
    if (!state.items.length) {
      box.innerHTML = '<div class="section-note">这个筛选下没有审核单。到问答页对需要签发的答复点「提交 PMC 审核」。</div>';
      return;
    }
    box.innerHTML = state.items
      .map((it) => {
        const active = state.current && state.current.id === it.id;
        return `<button class="review-item${active ? ' active' : ''}" data-id="${esc(it.id)}" type="button">
          <div class="row" style="gap:6px">
            <span class="mono">${esc(it.id)}</span>
            ${statusBadge(it.status)} ${riskBadge(it.risk)}
            <span class="spacer grow"></span>
            <span class="muted" style="font-size:11.5px">${esc(when(it.createdAt))}</span>
          </div>
          <div class="q">${esc((it.question || '').slice(0, 90))}</div>
          <div class="muted" style="font-size:11.5px">${esc(it.intentLabel || it.intent || '')}${
            it.reviewer ? ` · 审核人 ${esc(it.reviewer)}` : ''
          }</div>
        </button>`;
      })
      .join('');
    $$('.review-item', box).forEach((btn) =>
      btn.addEventListener('click', () => {
        state.current = state.items.find((x) => x.id === btn.dataset.id) || null;
        renderQueue();
        renderDetail();
      })
    );
  }

  function renderDetail() {
    const box = $('#detail');
    const it = state.current;
    if (!it) {
      box.innerHTML = '<div class="section-note">从左侧选一张单子。</div>';
      return;
    }
    const violations = it.violations || [];
    const evidence = (it.evidence || []).map((e) => `<span class="badge line">${esc(e.id)} · ${esc(e.title || '')}</span>`).join('');
    const decided = it.status !== 'pending';
    box.innerHTML = `
      <div class="row" style="gap:6px;flex-wrap:wrap">
        <span class="mono">${esc(it.id)}</span>${statusBadge(it.status)}${riskBadge(it.risk)}
        <span class="spacer grow"></span>
        <span class="muted" style="font-size:11.5px">${esc(when(it.createdAt))}</span>
      </div>
      <div class="section-note" style="margin-top:8px">意图：${esc(it.intentLabel || '—')}（${esc(it.intent || '—')}）· 会话：<span class="mono">${esc(it.sessionId || '—')}</span></div>

      <h3 style="margin:14px 0 4px;font-size:13px">问题</h3>
      <div class="section-note" style="color:var(--text)">${esc(it.question || '—')}</div>

      <h3 style="margin:14px 0 4px;font-size:13px">待签发答复</h3>
      <div class="bubble md" style="max-height:30vh;overflow:auto">${md(it.answer || '')}</div>

      ${violations.length ? `<h3 style="margin:14px 0 4px;font-size:13px">护栏告警</h3><ul class="list-mini">${violations
        .map((v) => `<li><span class="badge ${v.severity === 'high' ? 'danger' : 'warn'}">${esc(v.type)}</span>${esc(v.detail || '')}</li>`)
        .join('')}</ul>` : '<div class="section-note" style="margin-top:10px">护栏无告警（措辞与编码引用均已通过检查）。</div>'}
      ${evidence ? `<div class="row" style="margin-top:10px;gap:5px">${evidence}</div>` : ''}

      <h3 style="margin:16px 0 6px;font-size:13px">签发</h3>
      ${
        decided
          ? `<div class="section-note">审核人：<b>${esc(it.reviewer || '—')}</b> · ${esc(when(it.decidedAt))}<br>意见：${esc(it.reviewNote || '—')}</div>`
          : `<div class="row" style="gap:8px">
              <input class="input" id="reviewer" placeholder="审核人（如 PMC-张）" value="" />
              <input class="input grow" id="reviewNote" placeholder="意见（可选）" />
            </div>
            <div class="row" style="margin-top:10px;gap:8px">
              <button class="btn primary small" id="approve">通过并签发</button>
              <button class="btn small" id="reject">驳回</button>
              <span class="section-note">通过后仍不代表已对客户承诺，对外发送需按公司流程归档。</span>
            </div>`
      }`;
    if (!decided) {
      $('#approve').addEventListener('click', () => decide(true));
      $('#reject').addEventListener('click', () => decide(false));
    }
  }

  async function decide(approve) {
    const it = state.current;
    if (!it) return;
    const reviewer = ($('#reviewer').value || '').trim();
    if (!reviewer) {
      toast('请填写审核人（签发需署名）', 'err');
      return;
    }
    const note = ($('#reviewNote').value || '').trim();
    try {
      await api(`/api/review/${encodeURIComponent(it.id)}/decide`, {
        method: 'POST',
        body: JSON.stringify({ approve, reviewer, note }),
      });
      toast(approve ? `${it.id} 已通过并签发` : `${it.id} 已驳回`, approve ? 'ok' : '');
    } catch (e) {
      toast(e.message, 'err');
    }
    await loadQueue();
    await loadAudit();
  }

  async function loadAudit() {
    try {
      const data = await api('/api/audit?limit=12');
      const v = data.verify || {};
      $('#auditChip').className = `chip ${v.ok ? 'ok' : 'warn'}`;
      $('#auditChip').innerHTML = `<b>审计链</b> ${v.ok ? '完整' : '校验失败'} · ${OA.fmt(v.checked)} 条`;
      const rows = (data.items || []).map(
        (r) => `<tr><td class="mono">${esc(r.seq)}</td><td>${esc(when(r.ts))}</td><td>${esc(r.event)}</td>
          <td class="mono">${esc((r.session || '').slice(0, 12))}</td>
          <td class="mono">${esc(JSON.stringify(r.payload || {}).slice(0, 90))}</td></tr>`
      );
      $('#auditTable').innerHTML =
        '<thead><tr><th>#</th><th>时间</th><th>事件</th><th>会话</th><th>载荷</th></tr></thead>' +
        `<tbody>${rows.join('') || '<tr><td colspan="5" class="muted">暂无记录</td></tr>'}</tbody>`;
    } catch (e) {
      $('#auditChip').textContent = '审计链读取失败';
    }
  }

  $$('[data-status]').forEach((btn) =>
    btn.addEventListener('click', () => {
      state.status = btn.dataset.status;
      $$('[data-status]').forEach((b) => b.classList.toggle('primary', b === btn));
      loadQueue().catch((e) => toast(e.message, 'err'));
    })
  );
  $('#reload').addEventListener('click', () => {
    loadQueue().catch((e) => toast(e.message, 'err'));
    loadAudit();
  });

  $$('[data-status]').forEach((b) => b.classList.toggle('primary', b.dataset.status === state.status));
  loadQueue().catch((e) => toast(e.message, 'err'));
  loadAudit();
  initShell('review');
})();
